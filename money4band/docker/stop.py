from __future__ import annotations

import json
import logging
import os
import platform
import re
import threading
from pathlib import Path

from colorama import Fore, Style, just_fix_windows_console

from money4band.core import loader
from money4band.docker.app_state import run_with_state
from money4band.docker.helper import (
    UnsafeDeploymentPathError,
    check_deployment_project,
    check_required_files,
    compose_project_conflicts,
    create_docker_group_if_needed,
    get_compose_project_name,
    is_user_in_docker_group,
    is_user_root,
    local_proxy_directories,
    run_docker_command,
    show_spinner,
)
from money4band.ui.cls import cls
from money4band.ui.prompt import ask_question_yn, pause

logger = logging.getLogger(__name__)

from money4band.notifier import fire_event as _notify_event


def stop_stack(
    compose_file: str | list[str] = "./docker-compose.yaml",
    instance_name: str = "money4band",
    skip_questions: bool = False,
    *,
    user_config_path: str | None = None,
) -> bool:
    """
    Stop the Docker Compose stack using the provided compose file(s).

    Args:
        compose_file (str | list[str]): Path(s) to the Docker Compose file(s).
        instance_name (str): The name of the instance.
        skip_questions (bool): Whether to skip the confirmation question.
        user_config_path: Source of the lifecycle notification settings.

    Returns:
        bool: True if the stack stopped successfully, False otherwise.
    """
    compose_files = (
        [compose_file] if isinstance(compose_file, str) else list(compose_file)
    )
    logger.info(
        f"Stopping stack for '{instance_name}' instance with compose file(s): {compose_files}"
    )
    just_fix_windows_console()

    if not skip_questions and not ask_question_yn(
        f"This will stop all the apps for '{instance_name}' instance and delete the docker stack previously created using the configured docker-compose.yaml file. Do you wish to proceed?"
    ):
        print(
            f"{Fore.BLUE}Docker stack removal for '{instance_name}' instance canceled.{Style.RESET_ALL}"
        )
        pause(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
        return False

    event = threading.Event()
    spinner_thread = threading.Thread(
        target=show_spinner, args=(f"Stopping stack for '{instance_name}'...", event)
    )
    spinner_thread.start()

    use_sudo = not is_user_root() and platform.system().lower() == "linux"
    try:
        # Get the env file path based on the compose file directory
        compose_dir = os.path.dirname(compose_files[0])
        if compose_dir == "":
            compose_dir = "."
        env_file = os.path.join(compose_dir, ".env")

        # Older or incomplete deployments may have lost both generated env files.
        # Keep Compose scoped to the selected installation even in that case.
        project_name = get_compose_project_name(env_file) or instance_name
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project_name):
            print("Cannot stop the stack without a valid Compose project name.")
            return False
        if compose_project_conflicts(project_name, compose_dir, use_sudo=use_sudo):
            print(f"Docker project '{project_name}' belongs to another installation.")
            return False
        command = ["docker", "compose", "-p", project_name]

        if not os.path.isfile(env_file):
            # The successful start securely wiped .env (credentials must
            # not persist on disk). Loading the compose file now would
            # fail interpolation on ${APP_*} vars, so run `down` by
            # project name alone - it removes every container labeled
            # with the project, profiles included, without a model.
            logger.info(
                "No .env for '%s' - stopping by project name only", instance_name
            )
        else:
            for cf in compose_files:
                command.extend(["-f", cf])

            # Activate every known profile (infra + app tiers) so ALL profiled
            # services are part of the model for `down` - otherwise tier-gated
            # app containers survive the shutdown as orphans.  Docker Compose
            # ignores profile flags that match no service.
            from money4band.apps.schema import _VALID_PROFILES

            for profile in ("monitoring", "proxy", *sorted(_VALID_PROFILES)):
                command.extend(["--profile", profile])

        command.extend(["down"])

        result = run_with_state(
            project_name, Path(compose_dir), run_docker_command, command, use_sudo
        )
        if result == 0:
            print(
                f"{Fore.GREEN}All Apps for '{instance_name}' instance stopped and stack deleted.{Style.RESET_ALL}"
            )
            logger.info(f"Stack for '{instance_name}' stopped successfully.")
            _notify_event(
                "stack_stop",
                f"Stack '{instance_name}' stopped successfully.",
                user_config_path=user_config_path,
            )
        else:
            print(
                f"{Fore.RED}Error stopping and deleting Docker stack for '{instance_name}' instance. Please check the configuration and try again.{Style.RESET_ALL}"
            )
            logger.error(
                f"Stack for '{instance_name}' failed to stop with exit code {result}."
            )
            _notify_event(
                "stack_error",
                f"Stack '{instance_name}' failed to stop (exit {result}).",
                user_config_path=user_config_path,
            )
        return result == 0
    except Exception as e:
        print(
            f"{Fore.RED}An unexpected error occurred while stopping the stack for '{instance_name}' instance.{Style.RESET_ALL}"
        )
        logger.error(f"Unexpected error: {str(e)}")
        _notify_event(
            "stack_error",
            f"Stack '{instance_name}' error: {e}",
            user_config_path=user_config_path,
        )
    finally:
        event.set()
        spinner_thread.join()
    return False


def stop_proxy_instances(
    instances_dir: str = "m4b_proxy_instances",
    *,
    user_config_path: str | None = None,
) -> bool:
    """Stop every multi-proxy instance stack under *instances_dir*.

    Does NOT touch the main stack - callers that only want to clear proxy
    instances (e.g. multiproxy re-setup) must use this rather than
    :func:`stop_all_stacks`, which also tears down the main stack.

    Returns:
        True when every instance stopped (or there were none), False when
        any instance failed to stop.
    """
    try:
        instances = local_proxy_directories(instances_dir)
    except (OSError, UnsafeDeploymentPathError) as exc:
        logger.error("Cannot list proxy instances in '%s': %s", instances_dir, exc)
        return False

    if not instances:
        return True

    from money4band.docker.compose_builder import get_compose_files

    all_ok = True
    print(f"{Fore.YELLOW}Stopping multi-proxy instances...{Style.RESET_ALL}")
    for instance_dir in instances:
        instance = instance_dir.name
        instance_files = get_compose_files(str(instance_dir))
        if not instance_files:
            compose_file = os.path.join(instance_dir, "docker-compose.yaml")
            if os.path.isfile(compose_file):
                instance_files = [compose_file]
        if instance_files:
            try:
                if not stop_stack(
                    instance_files,
                    instance,
                    skip_questions=True,
                    user_config_path=user_config_path,
                ):
                    all_ok = False
            except Exception as e:
                logger.error(f"Failed to stop instance '{instance}': {str(e)}")
                all_ok = False
    print(f"{Fore.GREEN}All multi-proxy instances stopped.{Style.RESET_ALL}")
    return all_ok


def stop_all_stacks(
    main_compose_file: str | list[str] = "./docker-compose.yaml",
    main_instance_name: str = "money4band",
    instances_dir: str = "m4b_proxy_instances",
    skip_questions: bool = False,
    *,
    user_config_path: str | None = None,
) -> bool:
    """
    Stop the main stack and all multi-proxy instances.

    Args:
        main_compose_file (str | list[str]): Path(s) to the main Docker Compose file(s).
        main_instance_name (str): The name of the main instance.
        instances_dir (str): The directory containing the proxy instances.
        user_config_path: Source of the installation notification settings.
        skip_questions (bool): Whether to skip the confirmation question.

    Returns:
        True when the main stack AND every proxy instance stopped (or the
        user declined), False when any of them failed to stop.
    """
    if not skip_questions and not ask_question_yn(
        f"This will stop all the apps for '{main_instance_name}' and any multi-proxy instances and delete the docker stacks previously created. Do you wish to proceed?"
    ):
        print(f"{Fore.BLUE}Docker stack removal canceled.{Style.RESET_ALL}")
        pause(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
        return True

    if (
        platform.system().lower() == "linux"
        and not is_user_root()
        and not is_user_in_docker_group()
    ):
        create_docker_group_if_needed()

    try:
        try:
            local_proxy_directories(instances_dir)
        except (OSError, UnsafeDeploymentPathError) as exc:
            logger.error("Cannot list proxy instances in '%s': %s", instances_dir, exc)
            return False
        stopped = stop_stack(
            main_compose_file,
            main_instance_name,
            skip_questions=True,
            user_config_path=user_config_path,
        )
        instances_ok = stop_proxy_instances(
            instances_dir, user_config_path=user_config_path
        )
        return stopped and instances_ok
    finally:
        if not skip_questions:
            pause(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")


def main(
    app_config_path: str,
    m4b_config_path: str,
    user_config_path: str,
    *,
    skip_questions: bool = False,
) -> bool:
    """Menu/CLI entry - returns False on failure so the CLI can exit 1."""
    cls()
    try:
        m4b_config = loader.load_json_config(m4b_config_path)
        loader.load_json_config(user_config_path)  # validate user config exists
        base_instance_name = m4b_config.get("project", {}).get(
            "compose_project_name", "money4band"
        )

        from money4band.docker.compose_builder import get_compose_files

        compose_files = get_compose_files(".")
        if compose_files and not check_deployment_project("./.env", base_instance_name):
            return False
        if not compose_files:
            missing = check_required_files(
                ["./docker-compose.yaml"],
                error_message="Cannot stop the stack. No compose files found.",
                hint_message="It looks like there is nothing to stop.",
            )
            if missing:
                if not skip_questions:
                    pause(f"\n  Press {Fore.CYAN}Enter{Style.RESET_ALL} to go back...")
                return True

        return stop_all_stacks(
            main_compose_file=compose_files or "./docker-compose.yaml",
            main_instance_name=base_instance_name,
            skip_questions=skip_questions,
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
