from __future__ import annotations

import json
import logging
import os
import platform
import subprocess
import threading
import time
from pathlib import Path

from colorama import Fore, Style, just_fix_windows_console

from money4band.core import loader
from money4band.docker.app_state import run_with_state, storage_files
from money4band.docker.env_builder import secure_delete_env
from money4band.docker.generator import generate_container_url_list
from money4band.docker.helper import (
    UnsafeDeploymentPathError,
    check_deployment_project,
    compose_project_conflicts,
    create_docker_group_if_needed,
    get_compose_project_name,
    is_user_in_docker_group,
    is_user_root,
    local_proxy_directories,
    run_docker_command,
    show_spinner,
)
from money4band.notifier import fire_event as _notify_event
from money4band.ui.cls import cls
from money4band.ui.prompt import ask_question_yn

logger = logging.getLogger(__name__)


def get_device_name_from_env(env_file: str) -> str | None:
    """Extract DEVICE_NAME from an env file (with .env.meta fallback)."""
    from money4band.docker.helper import read_env_var

    return read_env_var(env_file, "DEVICE_NAME")


def _regenerate_instance_env(instance_dir: str, env_file: str) -> bool:
    """Rebuild an instance ``.env`` that was securely deleted post-start.

    Uses the per-instance config trio written at multiproxy setup time.
    Returns True when the file exists afterwards.
    """
    user_cfg = os.path.join(instance_dir, "user-config.json")
    m4b_cfg = os.path.join(instance_dir, "m4b-config.json")
    app_cfg = os.path.join(instance_dir, "app-config.json")
    if not (
        os.path.isfile(user_cfg) and os.path.isfile(m4b_cfg) and os.path.isfile(app_cfg)
    ):
        return False
    try:
        from money4band.docker.env_builder import generate_env_file

        generate_env_file(
            m4b_cfg,
            app_cfg,
            user_cfg,
            env_output_path=env_file,
            is_main_instance=False,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to regenerate %s: %s", env_file, exc)
        return False
    return os.path.isfile(env_file)


def start_stack(
    compose_file: str | list[str] = "./docker-compose.yaml",
    env_file: str = "./.env",
    instance_name: str = "money4band",
    skip_questions: bool = False,
    profiles: tuple[str, ...] = (),
    *,
    user_config_path: str | None = None,
) -> bool:
    """
    Start the Docker Compose stack using the provided compose and env files.

    Args:
        compose_file (str | list[str]): Path(s) to Docker Compose file(s).
        env_file (str): The path to the environment file.
        instance_name (str): The name of the instance.
        skip_questions (bool): Whether to skip the confirmation question.
        profiles: Docker Compose profile names to activate.
        user_config_path: Source of the lifecycle notification settings.

    Returns:
        bool: True if the stack started successfully, False otherwise.
    """
    compose_files = (
        [compose_file] if isinstance(compose_file, str) else list(compose_file)
    )
    logger.info(
        f"Starting stack for '{instance_name}' instance with compose file(s): {compose_files} and env file: {env_file}"
    )
    just_fix_windows_console()

    if not skip_questions and not ask_question_yn(
        f"This will launch all the apps for '{instance_name}' instance using the configured .env file and the docker-compose.yaml file (Docker must be already installed and running). Do you wish to proceed?"
    ):
        print(
            f"{Fore.BLUE}Docker stack startup for '{instance_name}' instance canceled.{Style.RESET_ALL}"
        )
        input(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
        return False

    event = threading.Event()
    spinner_thread = threading.Thread(
        target=show_spinner, args=(f"Starting stack for '{instance_name}'...", event)
    )
    spinner_thread.start()

    use_sudo = not is_user_root() and platform.system().lower() == "linux"

    # Pre-check: .env must exist for docker compose --env-file.
    if not os.path.isfile(env_file):
        event.set()
        spinner_thread.join()
        logger.error(
            "Environment file %s not found. Run 'm4b generate' first.", env_file
        )
        print(
            f"{Fore.RED}Environment file not found: {env_file}\n"
            f"Run 'm4b generate' to regenerate it.{Style.RESET_ALL}"
        )
        if not skip_questions:
            input(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
        return False

    try:
        # Read COMPOSE_PROJECT_NAME from the .env file
        project_name = get_compose_project_name(env_file)
        device_name = get_device_name_from_env(env_file)

        if device_name:
            logger.info(
                f"Using device name '{device_name}' for instance '{instance_name}'"
            )

        # Build the docker compose command, adding -p flag if project_name was found
        command = ["docker", "compose"]

        if project_name and compose_project_conflicts(
            project_name, os.path.dirname(compose_files[0]), use_sudo=use_sudo
        ):
            print(f"Docker project '{project_name}' belongs to another installation.")
            return False
        if project_name:
            command.extend(["-p", project_name])
            logger.info(
                f"Using project name '{project_name}' for instance '{instance_name}'"
            )
        else:
            logger.warning(
                f"COMPOSE_PROJECT_NAME not found in {env_file}, relying on Docker Compose defaults"
            )

        with storage_files(compose_files) as files:
            for cf in files:
                command.extend(["-f", cf])
            command.extend(["--env-file", env_file])
            for profile in profiles:
                command.extend(["--profile", profile])
            command.extend(["up", "-d", "--remove-orphans"])
            result = run_with_state(
                project_name,
                Path(compose_files[0]).parent,
                run_docker_command,
                command,
                use_sudo,
            )
        if result == 0:
            # Securely wipe the .env - credentials should not persist on disk
            # after compose-up bakes them into running containers.
            secure_delete_env(env_file)
            from money4band.apps.claim_instructions import refresh_claim_keys

            refresh_claim_keys(
                os.path.dirname(os.path.abspath(compose_files[0])), use_sudo=use_sudo
            )
            print(
                f"{Fore.GREEN}Stack '{instance_name}' launched. Check app status and complete any provider onboarding.{Style.RESET_ALL}"
            )
            logger.info(f"Stack for '{instance_name}' started successfully.")
            _notify_event(
                "stack_start",
                f"Stack '{instance_name}' started successfully.",
                user_config_path=user_config_path,
            )
        else:
            print(
                f"{Fore.RED}Error starting Docker stack for '{instance_name}' instance. Please check that Docker is running and that the configuration is complete, then try again.{Style.RESET_ALL}"
            )
            logger.error(
                f"Stack for '{instance_name}' failed to start with exit code {result}."
            )
            _notify_event(
                "stack_error",
                f"Stack '{instance_name}' failed to start (exit {result}).",
                user_config_path=user_config_path,
            )
            if not skip_questions:
                input(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
        return result == 0
    except Exception as e:
        print(
            f"{Fore.RED}An unexpected error occurred while starting the stack for '{instance_name}' instance.{Style.RESET_ALL}"
        )
        logger.error(f"Unexpected error: {str(e)}")
        _notify_event(
            "stack_error",
            f"Stack '{instance_name}' error: {e}",
            user_config_path=user_config_path,
        )
        if not skip_questions:
            input(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
    finally:
        event.set()
        spinner_thread.join()
    return False


def start_all_stacks(
    main_compose_file: str | list[str] = "./docker-compose.yaml",
    main_env_file: str = "./.env",
    main_instance_name: str = "money4band",
    instances_dir: str = "m4b_proxy_instances",
    skip_questions: bool = False,
    force_clean: bool = False,
    profiles: tuple[str, ...] = (),
    instance_projects: list[str] | None = None,
    *,
    user_config_path: str | None = None,
) -> bool:
    """
    Start the main stack and all multi-proxy instances.

    Args:
        main_compose_file (str | list[str]): Path(s) to the main Docker Compose file(s).
        main_env_file (str): The path to the main environment file.
        main_instance_name (str): The name of the main instance.
        instances_dir (str): The directory containing the proxy instances.
        skip_questions (bool): Whether to skip the confirmation question.
        force_clean (bool): Whether to stop all containers before starting.
        profiles: Docker Compose profiles to activate for the main stack.
        user_config_path: Source of the installation notification settings.

    Returns:
        True when every stack started (or the user declined), False when
        any stack failed - the CLI maps False to a non-zero exit.
    """
    from money4band.ui.prompt import pause

    try:
        instance_names = [path.name for path in local_proxy_directories(instances_dir)]
    except (OSError, UnsafeDeploymentPathError) as exc:
        logger.error("Cannot list proxy instances in '%s': %s", instances_dir, exc)
        return False
    if instance_projects is not None:
        missing = [
            name
            for name in instance_projects
            if name not in instance_names
            or not os.path.isfile(
                os.path.join(instances_dir, name, "docker-compose.yaml")
            )
        ]
        if missing:
            print(
                "Regenerate the deployment files. Missing proxy stacks: "
                + ", ".join(missing)
            )
            return False
    active_names = [
        name
        for name in instance_names
        if instance_projects is None or name in instance_projects
    ]

    if not skip_questions and not ask_question_yn(
        f"This will launch all the apps for '{main_instance_name}' and any multi-proxy instances using the configured .env files and docker-compose.yaml files. Docker must be already installed and running. Do you wish to proceed?"
    ):
        print(f"{Fore.BLUE}Docker stack startup canceled.{Style.RESET_ALL}")
        pause(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
        return True

    if (
        platform.system().lower() == "linux"
        and not is_user_root()
        and not is_user_in_docker_group()
    ):
        create_docker_group_if_needed()

    # If force_clean is True, stop all containers first
    if force_clean:
        if not skip_questions and not ask_question_yn(
            "This will stop ALL running Docker containers. Continue?"
        ):
            print(f"{Fore.BLUE}Docker stack startup canceled.{Style.RESET_ALL}")
            return True

        print(f"{Fore.YELLOW}Stopping all Docker containers...{Style.RESET_ALL}")
        # Two-step: get container IDs first, then stop them (avoids shell=True)
        ps_result = subprocess.run(
            ["docker", "ps", "-q"],
            check=False,
            capture_output=True,
            text=True,
        )
        container_ids = ps_result.stdout.split()
        if container_ids:
            subprocess.run(["docker", "stop", *container_ids], check=False)
        print(f"{Fore.GREEN}All containers stopped.{Style.RESET_ALL}")

    # Check for any running containers that might conflict
    result = subprocess.run(
        ["docker", "ps", "--format", "{{.Names}}"],
        check=False,
        capture_output=True,
        text=True,
    )
    running_containers = result.stdout.splitlines()

    # Print warning if any containers already exist
    if running_containers:
        print(
            f"{Fore.YELLOW}Warning: Found {len(running_containers)} running containers. Check for conflicts:{Style.RESET_ALL}"
        )
        if not skip_questions:
            for container in running_containers:
                print(f" - {container}")

        if not skip_questions and not ask_question_yn(
            "Continue despite existing containers?"
        ):
            print(f"{Fore.BLUE}Docker stack startup canceled.{Style.RESET_ALL}")
            return True

    try:
        # First verify each instance has unique container names
        container_names = {}
        device_names = set()

        # Check main instance container names
        main_device_name = get_device_name_from_env(main_env_file)
        if main_device_name:
            device_names.add(main_device_name)

        if main_device_name:
            print(
                f"{Fore.CYAN}Main instance device name: {main_device_name}{Style.RESET_ALL}"
            )
            main_containers = get_container_names_from_env(main_env_file)
            for container in main_containers:
                container_names[container] = "main instance"

        # Check proxy instances container names and device names
        has_conflicts = False
        if os.path.isdir(instances_dir):
            for instance in active_names:
                instance_dir = os.path.join(instances_dir, instance)
                env_file = os.path.join(instance_dir, ".env")
                if os.path.isfile(env_file) or os.path.isfile(
                    os.path.join(instance_dir, ".env.meta")
                ):
                    # Get device name from this instance (falls back to .env.meta)
                    instance_device_name = get_device_name_from_env(env_file)

                    if instance_device_name:
                        if instance_device_name in device_names:
                            print(
                                f"{Fore.RED}Duplicate device name detected: '{instance_device_name}' is already used by another instance!{Style.RESET_ALL}"
                            )
                            print(
                                f"{Fore.RED}This will cause container name conflicts. Please run the validator to fix this issue.{Style.RESET_ALL}"
                            )
                            has_conflicts = True
                        else:
                            device_names.add(instance_device_name)
                            print(
                                f"{Fore.GREEN}Instance {instance} device name: {instance_device_name}{Style.RESET_ALL}"
                            )

                    instance_containers = get_container_names_from_env(env_file)
                    for container in instance_containers:
                        if container in container_names:
                            print(
                                f"{Fore.RED}Container name conflict detected: '{container}' is used in both {container_names[container]} and {instance}{Style.RESET_ALL}"
                            )
                            print(
                                f"{Fore.RED}This conflict occurs because your docker-compose.yaml files explicitly name containers using DEVICE_NAME{Style.RESET_ALL}"
                            )
                            print(
                                f"{Fore.RED}For example: container_name: ${{DEVICE_NAME}}_earnapp{Style.RESET_ALL}"
                            )
                            logger.error(
                                f"Container name conflict: '{container}' in {container_names[container]} and {instance}"
                            )
                            has_conflicts = True
                        container_names[container] = instance

        if has_conflicts:
            print(
                f"{Fore.RED}Container name conflicts detected! These must be fixed before starting.{Style.RESET_ALL}"
            )
            print(
                f"{Fore.YELLOW}Please run the validator tool: python -m money4band.validate_instances --fix{Style.RESET_ALL}"
            )
            if not skip_questions and not ask_question_yn(
                "Continue anyway? (Conflicts will cause failures)"
            ):
                return True
            print(
                f"{Fore.YELLOW}Continuing despite container name conflicts. This may lead to unpredictable behavior.{Style.RESET_ALL}"
            )

        # Start main stack
        all_started = start_stack(
            main_compose_file,
            main_env_file,
            main_instance_name,
            skip_questions=True,
            profiles=profiles,
            user_config_path=user_config_path,
        )

        # Wait a moment for main stack to initialize
        time.sleep(3)

        # Start proxy instances
        if all_started and os.path.isdir(instances_dir):
            for instance in active_names:
                instance_dir = os.path.join(instances_dir, instance)
                from money4band.docker.compose_builder import get_compose_files

                instance_files = get_compose_files(instance_dir)
                if not instance_files:
                    legacy = os.path.join(instance_dir, "docker-compose.yaml")
                    if os.path.isfile(legacy):
                        instance_files = [legacy]
                env_file = os.path.join(instance_dir, ".env")
                if instance_files and not os.path.isfile(env_file):
                    # .env was securely deleted after the last compose-up;
                    # regenerate it from the instance configs.
                    regenerated = _regenerate_instance_env(instance_dir, env_file)
                    if not regenerated:
                        all_started = False
                        print(
                            f"{Fore.RED}Cannot start instance '{instance}': "
                            f".env missing and could not be regenerated.{Style.RESET_ALL}"
                        )
                        logger.error(
                            "Instance '%s' skipped: .env missing and not regenerable",
                            instance,
                        )
                        continue
                if instance_files and os.path.isfile(env_file):
                    try:
                        print(
                            f"{Fore.YELLOW}Starting instance: {instance}{Style.RESET_ALL}"
                        )
                        # Older instance folders may lack a saved catalog.
                        proxy_profiles = tuple(dict.fromkeys((*profiles, "proxy")))
                        user_path = os.path.join(instance_dir, "user-config.json")
                        app_path = os.path.join(instance_dir, "app-config.json")
                        if os.path.isfile(user_path) and os.path.isfile(app_path):
                            from money4band.docker.helper import get_active_profiles

                            proxy_profiles = tuple(
                                get_active_profiles(
                                    user_path, loader.load_json_config(app_path)
                                )
                            )
                        instance_started = start_stack(
                            instance_files,
                            env_file,
                            instance,
                            skip_questions=True,
                            profiles=proxy_profiles,
                            user_config_path=user_config_path,
                        )
                        all_started &= instance_started
                        if not instance_started:
                            logger.error(f"Failed to start instance '{instance}'")

                        # Add small delay between instance starts to prevent race conditions
                        time.sleep(2)
                    except Exception as e:
                        all_started = False
                        logger.error(f"Error starting instance '{instance}': {str(e)}")

        if all_started and instance_projects is not None:
            from money4band.docker.stop import stop_stack

            for retired in sorted(set(instance_names) - set(active_names)):
                retired_dir = os.path.join(instances_dir, retired)
                saved_compose = os.path.join(retired_dir, "docker-compose.yaml")
                env_file = os.path.join(retired_dir, ".env")
                if (
                    os.path.isfile(saved_compose)
                    and get_compose_project_name(env_file) == retired
                ):
                    all_started &= stop_stack(
                        saved_compose,
                        retired,
                        skip_questions=True,
                        user_config_path=user_config_path,
                    )

        if all_started:
            generate_container_url_list(None, None, main_env_file)
            print(
                f"{Fore.YELLOW}Use the setup summary and generated dashboard URLs to complete any required provider onboarding or device registration.{Style.RESET_ALL}"
            )
            logger.info("All stacks started.")
        return all_started
    finally:
        if not skip_questions:
            pause(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")


def get_container_names_from_env(env_file: str) -> list[str]:
    """
    Extract the potential container names from an env file by reading the DEVICE_NAME
    and generating the standard container name patterns.

    Derives app names dynamically from the generated docker-compose.yaml alongside
    the env file, falling back to infrastructure service names only.

    Args:
        env_file (str): Path to the .env file

    Returns:
        list: List of predicted container names
    """
    container_names = []
    try:
        # Shared reader: .env.meta fallback (the start flow wipes .env
        # after compose-up) plus decoding of the compose escapes, so a
        # device name with a space or '$' yields the real container name.
        device_name = get_device_name_from_env(env_file)
        if device_name:
            # Derive app names from the generated compose file(s) (always up-to-date)
            compose_dir = os.path.dirname(env_file) or "."
            from money4band.docker.compose_builder import get_compose_files

            compose_files = get_compose_files(compose_dir)
            if not compose_files:
                compose_files = [os.path.join(compose_dir, "docker-compose.yaml")]
            app_names = _extract_app_names_from_compose(compose_files)

            # Generate container names based on pattern
            for app in app_names:
                container_names.append(f"{device_name}_{app}")

            logger.info(
                f"Extracted potential container names for {env_file}: {len(container_names)} names"
            )
        else:
            logger.warning(f"Could not find DEVICE_NAME for {env_file}")
    except Exception as e:
        logger.error(f"Error extracting container names from {env_file}: {str(e)}")

    return container_names


def _extract_app_names_from_compose(compose_file: str | list[str]) -> list[str]:
    """
    Read the generated docker-compose file(s) and extract service names.

    Falls back to infrastructure-only names if no compose file exists.
    """
    infra_fallback = ["watchtower", "tun2socks"]
    compose_files = (
        [compose_file] if isinstance(compose_file, str) else list(compose_file)
    )
    all_services: list[str] = []
    try:
        import yaml

        for cf in compose_files:
            if not os.path.isfile(cf):
                continue
            with open(cf) as f:
                doc = yaml.safe_load(f)
            if doc and "services" in doc:
                all_services.extend(doc["services"].keys())
        return all_services if all_services else infra_fallback
    except Exception:
        logger.warning(
            "Could not parse compose files for container names; "
            "using infrastructure fallback",
            exc_info=True,
        )
        return infra_fallback


def validate_env_files(main_env_file: str, instances_dir: str) -> bool:
    """
    Validate .env files to ensure DEVICE_NAME values are unique.

    Args:
        main_env_file (str): Path to the main .env file
        instances_dir (str): Directory containing proxy instances

    Returns:
        bool: True if all DEVICE_NAME values are unique, False otherwise
    """
    device_names = {}

    # Check main .env file
    main_device_name = get_device_name_from_env(main_env_file)
    if main_device_name:
        device_names[main_device_name] = "main"

    # Check instance .env files
    if os.path.isdir(instances_dir):
        for instance in os.listdir(instances_dir):
            instance_dir = os.path.join(instances_dir, instance)
            env_file = os.path.join(instance_dir, ".env")
            if os.path.isfile(env_file):
                device_name = get_device_name_from_env(env_file)
                if device_name:
                    if device_name in device_names:
                        print(
                            f"{Fore.RED}Duplicate DEVICE_NAME '{device_name}' found in {instance} and {device_names[device_name]}{Style.RESET_ALL}"
                        )
                        return False
                    device_names[device_name] = instance

    return True


def check_saved_proxy_stacks(
    app_config_path: str, user_config_path: str, *, base_dir: str = "."
) -> None:
    from pathlib import Path

    from money4band.network.proxy_policy import check_proxy_compose

    config = loader.load_json_config(user_config_path)
    catalog = loader.load_app_config_with_overlays(
        app_config_path, user_config_path=user_config_path
    )
    paths = [Path(base_dir) / "docker-compose.yaml"]
    stored = config.get("proxies", {}).get("instance_projects")
    instance_dirs = (
        path / "docker-compose.yaml"
        for path in local_proxy_directories(Path(base_dir) / "m4b_proxy_instances")
    )
    paths.extend(
        path for path in instance_dirs if stored is None or path.parent.name in stored
    )
    for path in paths:
        if path.is_file():
            effective = config
            if path.parent != Path(base_dir):
                child_config = path.with_name("user-config.json")
                effective = (
                    loader.load_json_config(str(child_config))
                    if child_config.is_file()
                    else {}
                )
            check_proxy_compose(path, catalog, effective)


def main(
    app_config_path: str,
    m4b_config_path: str,
    user_config_path: str,
    *,
    skip_questions: bool = False,
) -> bool:
    """Menu/CLI entry - returns False on failure so the CLI can exit 1."""
    from money4band.ui.prompt import pause

    cls()
    try:
        m4b_config = loader.load_json_config(m4b_config_path)
        user_config = loader.load_json_config(user_config_path)
        base_instance_name = m4b_config.get("project", {}).get(
            "compose_project_name", "money4band"
        )

        # Check if required files exist before proceeding
        from money4band.docker.compose_builder import get_compose_files

        compose_files = get_compose_files(".")
        if compose_files and not check_deployment_project("./.env", base_instance_name):
            return False
        check_saved_proxy_stacks(app_config_path, user_config_path)
        if compose_files and not os.path.isfile("./.env"):
            # The successful previous start securely deleted .env - rebuild
            # it from the configs so a second start doesn't dead-end the
            # user into "run the setup wizard".
            try:
                from money4band.core.loader import load_app_config_with_overlays
                from money4band.docker.env_builder import generate_env_file

                app_cfg = load_app_config_with_overlays(
                    m4b_config_path, user_config_path=user_config_path
                )
                generate_env_file(
                    m4b_config_path,
                    app_cfg,
                    user_config_path,
                    env_output_path="./.env",
                    is_main_instance=True,
                )
                logger.info("Regenerated ./.env deleted by the previous start")
            except Exception as exc:  # noqa: BLE001
                logger.error("Could not regenerate ./.env: %s", exc)
        if not compose_files or not os.path.isfile("./.env"):
            print("Cannot start the stack. Required compose/env files are missing.")
            print(
                "Please run the setup wizard first to generate the configuration files."
            )
            if not skip_questions:
                pause(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
            return False

        from money4band.docker.helper import get_active_profiles

        profiles = tuple(get_active_profiles(user_config, app_config_path))
        return start_all_stacks(
            main_compose_file=compose_files,
            profiles=profiles,
            main_instance_name=base_instance_name,
            skip_questions=skip_questions,
            instance_projects=user_config.get("proxies", {}).get("instance_projects"),
            user_config_path=user_config_path,
        )
    except FileNotFoundError as e:
        logger.error(f"File not found: {str(e)}")
        print(f"{Fore.RED}File not found: {str(e)}{Style.RESET_ALL}")
    except json.JSONDecodeError as e:
        logger.error(f"Error decoding JSON: {str(e)}")
        print(f"{Fore.RED}Error decoding JSON: {str(e)}{Style.RESET_ALL}")
    except Exception as e:
        logger.error(f"An unexpected error occurred in main function: {str(e)}")
        print(f"{Fore.RED}An unexpected error occurred: {str(e)}{Style.RESET_ALL}")
    return False
