from __future__ import annotations

"""Setup wizard facade -- orchestrates app configuration, notifications, dashboard,
watchtower, and multiproxy setup.

This module delegates to focused sub-modules and re-exports their public API
for backward compatibility. New code should import from the sub-modules directly.
"""

import json
import logging
import platform
from collections.abc import Callable
from pathlib import Path
from typing import Any

from colorama import Fore, Style

from money4band.apps.configurator import (  # noqa: F401
    _configure_apps,
    configure_apikey,
    configure_apps,
    configure_cid,
    configure_code,
    configure_email,
    configure_manual,
    configure_password,
    configure_token,
    configure_userid,
    configure_uuid,
    flag_function_mapper,
)
from money4band.core import loader
from money4band.core.dumper import write_json
from money4band.core.progress import (
    clear_progress,
    is_step_done,
    load_progress,
    save_progress,
)
from money4band.docker.generator import (
    assemble_docker_compose,  # noqa: F401
    generate_device_name,
    generate_env_file,  # noqa: F401
)
from money4band.docker.watchtower import setup_watchtower  # noqa: F401
from money4band.network.multiproxy import (  # noqa: F401
    calculate_subnet,
    cleanup_multiproxy_instances_dir,
    int_to_ipv4,
    ipv4_to_int,
    regenerate_uuids_for_apps,
    remove_readonly,
    safe_rmtree,
    setup_multiproxy_instances,
)
from money4band.network.networker import validate_proxy_list

# -- Re-exports for backward compatibility ------------------------------------
# External code may import these from money4band.fn_setupApps; keep them available.
from money4band.network.port_manager import (  # noqa: F401
    DEFAULT_PORT_BASE,
    PORT_OFFSET_PER_APP,
    PORT_OFFSET_PER_INSTANCE,
    assign_app_ports,
    collect_assigned_ports,
)
from money4band.network.proxy_policy import (
    ProxyPolicyError,
    assess_proxy_app,
    proxy_deployment_decision,
    proxy_plan,
    require_proxy_app,
)
from money4band.ui.notification_setup import (  # noqa: F401
    SUPPORTED_NOTIFICATION_SERVICES,
    setup_notifications,
    validate_notification_url,
)
from money4band.ui.prompt import ask_question_yn, pause
from money4band.ui.summary import generate_setup_summary

logger = logging.getLogger(__name__)

TOTAL_SETUP_STEPS = 6


def _print_step(step: int, description: str) -> None:
    """Display a 'Step X of N' progress indicator to the user."""
    print(
        f"\n{Fore.CYAN}[Step {step}/{TOTAL_SETUP_STEPS}]{Style.RESET_ALL} {description}"
    )


def collect_user_info(user_config: dict[str, Any], m4b_config: dict[str, Any]) -> None:
    """
    Collect user information and update the user configuration.

    Args:
        user_config (dict): The user configuration dictionary.
        m4b_config (dict): The m4b configuration dictionary.
    """
    from money4band.ui.banner import ensure_nickname

    # Resolve nickname from OS account (replaces placeholder if needed).
    ensure_nickname(user_config)

    # Refresh detected OS/arch (the template ships a placeholder).
    try:
        from money4band.system import detector

        system_info = {
            **detector.detect_os(m4b_config),
            **detector.detect_architecture(m4b_config),
        }
        device_info = user_config.setdefault("device_info", {})
        device_info["os_type"] = system_info.get("os_type")
        device_info["detected_architecture"] = system_info.get("arch")
        device_info["detected_docker_arch"] = system_info.get("dkarch")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not refresh detected system info: %s", exc)

    # Fetch the existing device name from the configuration, use 'yourDeviceName' as placeholder
    device_name = user_config["device_info"].get("device_name", "yourDeviceName")

    # If the device name is 'yourDeviceName', try using the system's hostname, otherwise generate a random name
    if device_name.lower() == ("yourDeviceName").lower():
        try:
            device_name = platform.node()  # Default to system hostname
        except Exception:
            logger.warning("Unable to retrieve hostname for device name.")
            device_name = generate_device_name(  # Generate random name if hostname is not available
                m4b_config["word_lists"]["adjectives"],
                m4b_config["word_lists"]["animals"],
                use_uuid_suffix=False,
            )

    # Ask the user if they want to keep the current device name or change it
    if ask_question_yn(
        f'The current device name is "{device_name}". Do you want to change it?'
    ):
        # Prompt for new device name or leave blank to auto-generate
        new_device_name = input(
            "Enter your new device name (or leave blank to generate one randomly): "
        ).strip()

        # Generate the device name based on input or generate randomly
        device_name = generate_device_name(
            m4b_config["word_lists"]["adjectives"],
            m4b_config["word_lists"]["animals"],
            device_name=new_device_name,
            use_uuid_suffix=False,
        )

    # Set the final device name in the user configuration
    user_config["device_info"]["device_name"] = device_name
    logger.info(f"Device name set to: {device_name}")


def _choose_connection(
    catalog: dict[str, Any], saved: dict[str, Any]
) -> tuple[list[str], str, str] | None:
    exit_types = {"r": "residential", "d": "datacenter", "m": "mixed"}
    step = 0
    proxies: list[str] = []
    exit_type = saved.get("exit_ip_type", "mixed")
    while True:
        if step == 0:
            default = "p" if saved.get("enabled") else "d"
            option = (
                input(
                    f"Connection: [D]irect, [P]roxy, or /back (default: {default.upper()}): "
                )
                .strip()
                .lower()
                or default
            )
            if option == "/back":
                return None
            if option in {"d", "direct", "n", "no"}:
                return [], "mixed", "all"
            if option in {"p", "proxy", "y", "yes"}:
                step += 1
        elif step == 1:
            saved_urls = saved.get("urls")
            option = (
                input(
                    "Press Enter to keep saved proxies or use proxies.txt, "
                    "L to load proxies.txt, or /back to change connection: "
                )
                .strip()
                .lower()
            )
            if option == "/back":
                step -= 1
                continue
            if option not in {"", "l"}:
                continue
            path = Path("proxies.txt")
            try:
                if saved_urls and option != "l":
                    proxies = saved_urls[:]
                elif path.is_file():
                    proxies = [
                        line.strip()
                        for line in path.read_text(encoding="utf-8-sig").splitlines()
                        if line.strip()
                    ]
                else:
                    proxies = [saved["url"]] if saved.get("url") else []
            except OSError:
                print("Could not read proxies.txt.")
                continue
            if not proxies:
                print("Add at least one proxy before continuing.")
                continue
            results = validate_proxy_list(proxies, check_connectivity=True, timeout=5.0)
            invalid = [
                str(index) for index, item in enumerate(results, 1) if not item["valid"]
            ]
            if invalid:
                print("Invalid proxy URL at line(s): " + ", ".join(invalid))
                continue
            if any(
                item.get("reachable") is False for item in results
            ) and not ask_question_yn("Some proxies are unreachable. Continue anyway?"):
                continue
            step += 1
        elif step == 2:
            option = (
                input(
                    f"Proxy exit IPs: [R]esidential, [D]atacenter, [M]ixed / not sure, "
                    f"or /back (default: {exit_type}): "
                )
                .strip()
                .lower()
            )
            if option == "/back":
                step -= 1
            elif not option or option in exit_types:
                exit_type = exit_types.get(option, exit_type)
                step += 1
        else:
            default = "h"
            saved_filter = saved.get("app_filter")
            if saved.get("enabled") and isinstance(saved_filter, str):
                default = {"verified": "v", "include_restricted": "i"}.get(
                    saved_filter, "h"
                )
            option = (
                input(
                    "Apps: [H]ide restricted apps, [I]nclude all apps, "
                    f"or /back (default: {default.upper()}): "
                )
                .strip()
                .lower()
                or default
            )
            if option == "/back":
                step -= 1
            elif option in {"h", "a"}:
                return proxies, exit_type, "all"
            elif option in {"i", "all"}:
                print(
                    "All apps includes provider-restricted apps. Review their warnings before saving."
                )
                return proxies, exit_type, "include_restricted"
            elif option == "v":
                if any(
                    assess_proxy_app(app, exit_type).status == "verified"
                    for category in loader.get_active_app_categories(catalog)
                    for app in loader.get_category_entries(catalog, category)
                ):
                    return proxies, exit_type, "verified"
                print(
                    "No apps have verified proxy permission for this exit IP type. Choose All apps or go back."
                )


def _visible_catalog(
    catalog: dict[str, Any], exit_type: str | None, app_filter: str
) -> dict[str, Any]:
    return {
        **catalog,
        **{
            category: {
                **catalog[category],
                "entries": [
                    app
                    for app in loader.get_category_entries(
                        catalog, category, runnable_only=True
                    )
                    if exit_type is None
                    or proxy_deployment_decision(app, exit_type, app_filter).status
                    != "blocked"
                ],
            }
            for category in loader.get_active_app_categories(catalog)
        },
    }


def _review_apps(
    user_config: dict, catalog: dict, visible_catalog: dict, m4b_config: dict
) -> str:
    apps = {
        app["name"].lower(): app
        for category in loader.get_active_app_categories(visible_catalog)
        for app in loader.get_category_entries(visible_catalog, category)
    }
    while True:
        enabled = [
            name for name, cfg in user_config["apps"].items() if cfg.get("enabled")
        ]
        print("Selected apps: " + (", ".join(enabled) or "None"))
        plan = proxy_plan(catalog, user_config)
        for name, decision in plan.items():
            if decision.status != "verified":
                print(f"{name} ({decision.status}): {decision.reason}")
                if decision.source:
                    print(f"  Provider source: {decision.source}")
        choice = (
            input(
                "Press Enter to save, type an app name to edit, /back to change connection, "
                "or /cancel to leave without saving: "
            )
            .strip()
            .lower()
        )
        if not choice:
            try:
                require_proxy_app(plan)
            except ProxyPolicyError as exc:
                print(exc)
                continue
            return "save"
        if choice in {"/back", "/cancel"}:
            return choice
        if choice in apps:
            _configure_apps(user_config, [apps[choice]], m4b_config, app_config=catalog)
        else:
            print("Choose an app from the current view.")


def main(
    app_config_path: str,
    m4b_config_path: str,
    user_config_path: str,
    *,
    resume: bool = False,
) -> None:
    """
    Main function for setting up user configurations.

    Args:
        app_config_path (str): Path to the app configuration file.
        m4b_config_path (str): Path to the m4b configuration file.
        user_config_path (str): Path to the user configuration file.
        resume (bool): If True, skip steps that were completed in a previous run.
    """
    try:
        # app_config_path aliases m4b-config.json where the catalog is folded
        # under the ``catalog`` key. Use the overlay loader so categories and
        # entries are aggregated to top level; a plain load yields no apps.
        app_config = loader.load_app_config_with_overlays(
            app_config_path, user_config_path=user_config_path
        )
        user_config = loader.load_json_config(user_config_path)
        m4b_config = loader.load_json_config(m4b_config_path)
        logger.info("Setup apps started")

        # Display M4B header banner
        from colorama import just_fix_windows_console

        from money4band.ui.banner import ensure_nickname, print_banner
        from money4band.ui.cls import cls

        just_fix_windows_console()
        cls()
        nickname = ensure_nickname(user_config)
        print_banner(
            loader.with_installed_version(m4b_config),
            nickname=nickname,
            greeting=(
                f"It seems this is your first time running Money4Band. "
                f"Let's get you set up!"
                f"\n\n{Fore.CYAN}=== Setup Wizard ==={Style.RESET_ALL}"
            ),
        )

        progress = load_progress() if resume else {}
        # Earlier steps were formerly recorded before the config was saved.
        if isinstance(progress.get("draft"), dict):
            user_config = progress["draft"]
        elif not is_step_done(progress, 5):
            progress = {}
        completed: list[int] = list(progress.get("completed_steps", []))

        connection = _choose_connection(app_config, user_config.get("proxies", {}))
        if connection is None:
            return
        proxy_urls, exit_type, app_filter = connection
        proxy_settings = user_config.setdefault("proxies", {})
        proxy_settings["enabled"] = bool(proxy_urls)
        if proxy_urls:
            proxy_settings["exit_ip_type"] = exit_type
            proxy_settings["app_filter"] = app_filter
            proxy_settings["urls"] = proxy_urls
            proxy_settings["url"] = proxy_urls[-1]
        visible_catalog = _visible_catalog(
            app_config, exit_type if proxy_urls else None, app_filter
        )

        if resume and completed:
            print(
                f"{Fore.YELLOW}Resuming setup - skipping already-completed "
                f"steps: {completed}{Style.RESET_ALL}"
            )

        def _run_step(
            step: int,
            description: str,
            func: Callable[..., Any],
            *args: Any,
            **kwargs: Any,
        ) -> None:
            """Execute *func* for *step* unless already completed."""
            if is_step_done(progress, step):
                print(
                    f"{Fore.YELLOW}[Step {step}/{TOTAL_SETUP_STEPS}] "
                    f"{description} - skipped (already done){Style.RESET_ALL}"
                )
                return
            _print_step(step, description)
            func(*args, **kwargs)
            completed.append(step)
            save_progress(completed, draft=user_config)

        # Step 1: Collect user information
        _run_step(
            1, "Collecting user information", collect_user_info, user_config, m4b_config
        )
        # Step 2: Configure apps
        _run_step(
            2,
            "Configuring apps",
            configure_apps,
            user_config,
            visible_catalog,
            m4b_config,
        )
        # Step 3: Set up Watchtower auto-updates
        _run_step(
            3, "Setting up Watchtower auto-updates", setup_watchtower, user_config
        )
        # Step 4: Set up notifications
        if not is_step_done(progress, 4):
            _print_step(4, "Setting up notifications")
            if user_config.get("watchtower", {}).get("enabled", True):
                setup_notifications(user_config)
            else:
                user_config.setdefault("notifications", {})["enabled"] = False
                logger.info("Skipping notification setup: Watchtower is disabled.")
            completed.append(4)
            save_progress(completed, draft=user_config)
        else:
            print(
                f"{Fore.YELLOW}[Step 4/{TOTAL_SETUP_STEPS}] "
                f"Setting up notifications - skipped (already done){Style.RESET_ALL}"
            )
        while True:
            action = _review_apps(user_config, app_config, visible_catalog, m4b_config)
            if action == "/cancel":
                clear_progress()
                return
            if action == "save":
                break
            connection = _choose_connection(app_config, proxy_settings)
            if connection is None:
                continue
            proxy_urls, exit_type, app_filter = connection
            proxy_settings["enabled"] = bool(proxy_urls)
            if proxy_urls:
                proxy_settings["exit_ip_type"] = exit_type
                proxy_settings["app_filter"] = app_filter
                proxy_settings["urls"] = proxy_urls
                proxy_settings["url"] = proxy_urls[-1]
            visible_catalog = _visible_catalog(
                app_config, exit_type if proxy_urls else None, app_filter
            )

        _print_step(5, "Generating deployment files")
        if proxy_urls:
            proxy_settings["urls"] = proxy_urls
            proxy_settings["url"] = proxy_urls[-1]
        save_progress(completed, draft=user_config)
        from money4band.docker.stack_files import prepare_stack_files

        prepare_stack_files(m4b_config, app_config, user_config)

        _print_step(6, "Saving user configuration")
        user_config.setdefault("settings", {})["setup_completed"] = True
        write_json(user_config, user_config_path, encrypt=True)
        clear_progress()

        # Generate and display post-setup summary
        generate_setup_summary(user_config, app_config)
        logger.info("Setup completed")
        pause(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")

    except FileNotFoundError as e:
        logger.error(f"File not found: {str(e)}")
        raise
    except json.JSONDecodeError as e:
        logger.error(f"Error decoding JSON: {str(e)}")
        raise
    except Exception as e:
        logger.error(f"An error occurred in main setup apps process: {str(e)}")
        raise
