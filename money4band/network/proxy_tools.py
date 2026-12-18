from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

from colorama import Fore, Style, just_fix_windows_console

from money4band.core.dumper import write_json
from money4band.core.loader import load_json_config
from money4band.core.mutation import InstallationBusyError, installation_mutation
from money4band.docker.helper import (
    UnsafeDeploymentPathError,
    get_active_profiles,
    local_proxy_directories,
)
from money4band.docker.stack_files import prepare_stack_files
from money4band.docker.start import start_all_stacks
from money4band.network.networker import validate_proxy_list
from money4band.ui.cls import cls
from money4band.ui.prompt import ask_question_yn

logger = logging.getLogger(__name__)


def toggle_install_limits(
    user_config_path: str = "./config/user-config.json",
    **_kwargs: Any,
) -> None:
    """Toggle the enforce_install_limits flag in user-config.json.

    When enabled, proxy setup respects the per-app install_limit values.
    When disabled, all apps are allowed on every proxy instance regardless
    of the limits defined in the catalog.
    """
    user_config = load_json_config(user_config_path)
    settings = user_config.setdefault("settings", {})
    current = settings.get("enforce_install_limits", True)
    new_value = not current
    settings["enforce_install_limits"] = new_value
    write_json(user_config, user_config_path)

    state_label = (
        f"{Fore.GREEN}ENABLED{Style.RESET_ALL}"
        if new_value
        else f"{Fore.YELLOW}DISABLED{Style.RESET_ALL}"
    )
    print(f"Install-limit enforcement is now {state_label}.")
    if not new_value:
        print(
            f"{Fore.YELLOW}Warning: apps will no longer be capped per instance. "
            f"Some providers may ban accounts that exceed their proxy limits."
            f"{Style.RESET_ALL}"
        )
    logger.info("enforce_install_limits toggled to %s", new_value)
    input(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")


def update_multiproxy_instances(
    proxies_file: str = "proxies.txt",
    instances_dir: str = "m4b_proxy_instances",
    user_config_path: str = "./config/user-config.json",
    m4b_config_path: str = "./config/m4b-config.json",
    app_config_path: str = "./config/m4b-config.json",
    sleep_time: int = 3,
) -> None:
    """
    Update multiproxy instances with new proxies from the proxies.txt file.

    Args:
        proxies_file (str): Path to the file containing the list of proxies.
        instances_dir (str): Directory containing the multiproxy instances.
        user_config_path (str): Path to the main user-config file.
        m4b_config_path (str): Path to the main m4b-config file.
        app_config_path (str): Path to the config file holding the folded
            catalog envelope - this aliases the m4b-config file; the
            argument is kept for call-site clarity.
        sleep_time (int): Time to wait between operations.
    """

    # Ask for confirmation using prompt_helper
    if not ask_question_yn(
        "This will update all multiproxy instances with new proxies. Do you want to proceed?",
        default=False,
    ):
        print("Operation canceled.")
        logger.info("User canceled the update of multiproxy instances.")
        input(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
        return

    # Ensure proxies.txt exists
    if not os.path.isfile(proxies_file):
        logger.error(f"Proxies file '{proxies_file}' not found.")
        print(
            f"{Fore.RED}Proxies file '{proxies_file}' not found. Please create it and add proxies.{Style.RESET_ALL}"
        )
        return

    # Load proxies from file
    with open(proxies_file, encoding="utf-8-sig") as file:
        proxies = [line.strip() for line in file if line.strip()]

    if not proxies:
        logger.error("No proxies found in proxies file.")
        print(
            f"{Fore.RED}No proxies found in proxies file. Please add proxies.{Style.RESET_ALL}"
        )
        return
    # Tell the user how many proxies where found.
    logger.info(f"Found {len(proxies)} proxies in '{proxies_file}'.")
    print(
        f"{Fore.GREEN}Found {len(proxies)} proxies in '{proxies_file}'.{Style.RESET_ALL}"
    )

    # Validate proxy URLs before proceeding
    validation = validate_proxy_list(proxies, check_connectivity=True, timeout=5.0)
    invalid = [(i, r) for i, r in enumerate(validation, 1) if not r["valid"]]
    unreachable = [
        (i, r)
        for i, r in enumerate(validation, 1)
        if r["valid"] and r["reachable"] is False
    ]
    if invalid:
        print(f"\n{Fore.RED}Invalid proxy URLs:{Style.RESET_ALL}")
        for index, r in invalid:
            print(f"  {Fore.RED}X{Style.RESET_ALL} Entry {index} - {r['reason']}")
        print(
            f"\n{Fore.RED}Fix the invalid proxies before proceeding.{Style.RESET_ALL}"
        )
        return
    if unreachable:
        print(f"\n{Fore.YELLOW}Unreachable proxies:{Style.RESET_ALL}")
        for index, r in unreachable:
            print(f"  {Fore.YELLOW}!{Style.RESET_ALL} Entry {index} - {r['reason']}")
        if not ask_question_yn(
            "Some proxies are unreachable. Continue anyway?", default=False
        ):
            print("Operation canceled.")
            return

    from money4band.core.loader import load_app_config_with_overlays
    from money4band.network.proxy_policy import (
        ProxyPolicyError,
        proxy_plan,
        require_proxy_app,
    )

    user_config = load_json_config(user_config_path)
    app_config = load_app_config_with_overlays(
        app_config_path, user_config_path=user_config_path
    )
    user_config.setdefault("proxies", {})["enabled"] = True
    try:
        require_proxy_app(proxy_plan(app_config, user_config))
    except ProxyPolicyError as exc:
        print(exc)
        return

    configured_instances = user_config["proxies"].get("instance_projects")
    instance_directory = Path(instances_dir).absolute()
    if instance_directory.parent.resolve() != Path.cwd().resolve():
        print("The proxy instance folder must be in this Money4Band installation.")
        return
    try:
        found_instances = [path.name for path in local_proxy_directories(instances_dir)]
    except (OSError, UnsafeDeploymentPathError) as exc:
        print(f"Could not inspect proxy instances: {exc}")
        return
    instances = (
        found_instances
        if configured_instances is None
        else [name for name in configured_instances if name in found_instances]
    )
    primary = proxies[0]
    active_urls = []
    for index, name in enumerate(instances, 1):
        path = os.path.join(instances_dir, name, "user-config.json")
        if not os.path.isfile(path):
            continue
        instance_config = load_json_config(path)
        instance_config.setdefault("proxies", {})["enabled"] = True
        try:
            require_proxy_app(proxy_plan(app_config, instance_config))
        except ProxyPolicyError as exc:
            print(f"{name}: {exc}")
            return
        old_url = instance_config["proxies"].get("url")
        if index < len(proxies):
            active_urls.append(proxies[index])
        elif old_url:
            active_urls.append(old_url)

    if len(proxies) < 1 + len(instances):
        print("Remaining proxy instances will keep their saved addresses.")

    try:
        project = load_json_config(m4b_config_path)
        project.setdefault("system", {}).setdefault("sleep_time", sleep_time)
        user_config["proxies"]["url"] = primary
        user_config["proxies"]["urls"] = [*active_urls, primary]
        prepare_stack_files(
            project, app_config, user_config, instances_folder=instance_directory.name
        )
        write_json(user_config, user_config_path, encrypt=True)
    except (OSError, ValueError) as exc:
        logger.error("Could not prepare replacement proxies: %s", exc)
        print(f"Could not prepare replacement proxies: {exc}")
        return

    profiles = tuple(get_active_profiles(user_config, app_config))
    if not start_all_stacks(
        instances_dir=instances_dir,
        skip_questions=True,
        profiles=profiles,
        instance_projects=user_config["proxies"].get("instance_projects"),
        user_config_path=user_config_path,
    ):
        print("The new proxies were saved, but stack startup failed.")


def _install_limits_status_label(user_config_path: str) -> str:
    """Return a coloured ON/OFF label for the current enforce_install_limits state."""
    try:
        cfg = load_json_config(user_config_path)
        enabled = cfg.get("settings", {}).get("enforce_install_limits", True)
    except Exception:
        enabled = True
    if enabled:
        return f"{Fore.GREEN}ON{Style.RESET_ALL}"
    return f"{Fore.YELLOW}OFF{Style.RESET_ALL}"


def submenu_multiproxy_tools(
    user_config_path: str = "./config/user-config.json",
) -> list[dict[str, str]]:
    status = _install_limits_status_label(user_config_path)
    return [
        {
            "label": "Update Proxies for Multiproxy Instances",
            "function": "update_multiproxy_instances",
        },
        {
            "label": f"Toggle Install-Limit Enforcement [{status}]",
            "function": "toggle_install_limits",
        },
    ]


def main(app_config_path: str, m4b_config_path: str, user_config_path: str) -> None:
    """
    Multiproxy tools function to handle operations like updating multiproxy instances.

    Args:
        app_config_path (str): Path to the app-config file.
        m4b_config_path (str): Path to the m4b-config file.
        user_config_path (str): Path to the user-config file.
    """
    logger.info("Starting multiproxy tools...")
    just_fix_windows_console()

    # Load sleep time from configuration
    m4b_config = load_json_config(m4b_config_path)
    sleep_time = m4b_config.get("system", {}).get("sleep_time", 3)

    while True:
        menu_options = submenu_multiproxy_tools(user_config_path)
        cls()
        print(f"{Fore.YELLOW}\nMultiproxy Tools Menu:{Style.RESET_ALL}")
        print(
            f"{Fore.YELLOW}----------------------------------------------{Style.RESET_ALL}"
        )

        for i, option in enumerate(menu_options, start=1):
            print(f"{i}. {option['label']}")
        print(f"\n  {Fore.CYAN}b{Style.RESET_ALL} Back")

        choice = input("Select: ").strip().lower()

        if choice == "b":
            break

        try:
            choice_index = int(choice)
        except ValueError:
            print(
                f"{Fore.YELLOW}Invalid selection. Choose 1-{len(menu_options)} or a shortcut.{Style.RESET_ALL}"
            )
            time.sleep(sleep_time)
            continue

        if 1 <= choice_index <= len(menu_options):
            selected_option = menu_options[choice_index - 1]
            logger.info(f"User selected menu option: {selected_option['label']}")

            try:
                with installation_mutation(user_config_path):
                    globals()[selected_option["function"]](
                        app_config_path=app_config_path,
                        m4b_config_path=m4b_config_path,
                        user_config_path=user_config_path,
                    )
            except InstallationBusyError as exc:
                print(exc)
        else:
            print(
                f"{Fore.YELLOW}Invalid selection. Choose 1-{len(menu_options)} or a shortcut.{Style.RESET_ALL}"
            )
            time.sleep(sleep_time)

    logger.info("Multiproxy tools completed.")
