"""Tests for money4band.docker.start - stack start logic."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from money4band.docker.start import (
    _extract_app_names_from_compose,
    get_container_names_from_env,
    get_device_name_from_env,
    start_all_stacks,
    start_stack,
    validate_env_files,
)


@pytest.fixture(autouse=True)
def claim_refresh(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr("money4band.apps.claim_instructions.refresh_claim_keys", mock)
    return mock


@pytest.fixture(autouse=True)
def isolated_app_state(monkeypatch):
    monkeypatch.setattr(
        "money4band.docker.app_state._legacy_containers", lambda *a, **kw: ()
    )


class TestGetDeviceNameFromEnv:
    def test_reads_device_name(self, tmp_path: Path) -> None:
        env = tmp_path / ".env"
        env.write_text("OTHER=val\nDEVICE_NAME=happy_cat\nMORE=x\n")
        assert get_device_name_from_env(str(env)) == "happy_cat"

    def test_missing_key_returns_none(self, tmp_path: Path) -> None:
        env = tmp_path / ".env"
        env.write_text("OTHER=val\n")
        assert get_device_name_from_env(str(env)) is None

    def test_missing_file_returns_none(self, tmp_path: Path) -> None:
        assert get_device_name_from_env(str(tmp_path / "no.env")) is None

    def test_equals_in_value(self, tmp_path: Path) -> None:
        env = tmp_path / ".env"
        env.write_text("DEVICE_NAME=name=with=equals\n")
        assert get_device_name_from_env(str(env)) == "name=with=equals"

    def test_falls_back_to_env_meta(self, tmp_path: Path) -> None:
        """When .env is deleted, get_device_name_from_env reads .env.meta instead."""
        # .env does NOT exist, but .env.meta does
        meta = tmp_path / ".env.meta"
        meta.write_text("DEVICE_NAME=from_meta\nCOMPOSE_PROJECT_NAME=m4b\n")
        assert get_device_name_from_env(str(tmp_path / ".env")) == "from_meta"

    def test_prefers_env_over_meta(self, tmp_path: Path) -> None:
        """When both .env and .env.meta exist, .env takes priority."""
        env = tmp_path / ".env"
        env.write_text("DEVICE_NAME=from_env\n")
        meta = tmp_path / ".env.meta"
        meta.write_text("DEVICE_NAME=from_meta\n")
        assert get_device_name_from_env(str(env)) == "from_env"


class TestStartStack:
    """Tests for start_stack() using real .env files on disk."""

    @patch("money4band.docker.start._notify_event")
    @patch("money4band.docker.start.run_docker_command", return_value=0)
    @patch("money4band.docker.start.get_compose_project_name", return_value="m4b")
    @patch("money4band.docker.start.show_spinner")
    @patch("money4band.docker.start.is_user_root", return_value=True)
    def test_successful_start(
        self, _root, _spin, _proj, mock_run, _notify, tmp_path, claim_refresh
    ) -> None:
        env = tmp_path / ".env"
        env.write_text("DEVICE_NAME=test\nCOMPOSE_PROJECT_NAME=m4b\n")
        result = start_stack(
            compose_file="docker-compose.yaml",
            env_file=str(env),
            instance_name="money4band",
            skip_questions=True,
        )
        assert result is True
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert "up" in cmd
        assert "-d" in cmd
        assert "--env-file" in cmd
        claim_refresh.assert_called_once_with(
            str(Path("docker-compose.yaml").resolve().parent), use_sudo=False
        )

    @patch("money4band.docker.start._notify_event")
    @patch("money4band.docker.start.run_docker_command", return_value=1)
    @patch("money4band.docker.start.get_compose_project_name", return_value="m4b")
    @patch("money4band.docker.start.show_spinner")
    @patch("money4band.docker.start.is_user_root", return_value=True)
    @patch("builtins.input", return_value="")
    def test_failed_start_returns_false(
        self, _inp, _root, _spin, _proj, mock_run, _notify, tmp_path
    ) -> None:
        env = tmp_path / ".env"
        env.write_text("DEVICE_NAME=test\n")
        result = start_stack(
            compose_file="docker-compose.yaml",
            env_file=str(env),
            skip_questions=True,
        )
        assert result is False

    @patch("money4band.docker.start.ask_question_yn", return_value=False)
    @patch("builtins.input", return_value="")
    def test_user_cancels(self, _inp, _ask) -> None:
        result = start_stack(
            compose_file="docker-compose.yaml",
            env_file=".env",
            skip_questions=False,
        )
        assert result is False

    @patch("builtins.input", return_value="")
    def test_missing_env_returns_false(self, _inp, tmp_path, capsys) -> None:
        """When .env doesn't exist, start_stack must return False with a clear error."""
        missing = str(tmp_path / ".env")
        result = start_stack(
            compose_file="docker-compose.yaml",
            env_file=missing,
            skip_questions=True,
        )
        assert result is False
        captured = capsys.readouterr()
        assert "Environment file not found" in captured.out
        assert "m4b generate" in captured.out

    @patch("money4band.docker.start._notify_event")
    @patch(
        "money4band.docker.start.run_docker_command",
        side_effect=RuntimeError("docker not found"),
    )
    @patch("money4band.docker.start.get_compose_project_name", return_value=None)
    @patch("money4band.docker.start.show_spinner")
    @patch("money4band.docker.start.is_user_root", return_value=True)
    @patch("builtins.input", return_value="")
    def test_exception_returns_false(
        self, _inp, _root, _spin, _proj, _run, _notify, tmp_path
    ) -> None:
        env = tmp_path / ".env"
        env.write_text("DEVICE_NAME=test\n")
        result = start_stack(
            compose_file="docker-compose.yaml",
            env_file=str(env),
            skip_questions=True,
        )
        assert result is False

    @patch("money4band.docker.start._notify_event")
    @patch("money4band.docker.start.run_docker_command", return_value=0)
    @patch("money4band.docker.start.get_compose_project_name", return_value="m4b")
    @patch("money4band.docker.start.show_spinner")
    @patch("money4band.docker.start.is_user_root", return_value=True)
    def test_multi_compose_files(
        self, _root, _spin, _proj, mock_run, _notify, tmp_path
    ) -> None:
        env = tmp_path / ".env"
        env.write_text("DEVICE_NAME=test\n")
        result = start_stack(
            compose_file=["compose.yml", "compose.service.yml"],
            env_file=str(env),
            skip_questions=True,
        )
        assert result is True
        cmd = mock_run.call_args[0][0]
        assert cmd.count("-f") == 2

    @patch("money4band.docker.start._notify_event")
    @patch("money4band.docker.start.run_docker_command", return_value=0)
    @patch("money4band.docker.start.get_compose_project_name", return_value="m4b")
    @patch("money4band.docker.start.show_spinner")
    @patch("money4band.docker.start.is_user_root", return_value=True)
    def test_passes_profiles(
        self, _root, _spin, _proj, mock_run, _notify, tmp_path
    ) -> None:
        env = tmp_path / ".env"
        env.write_text("DEVICE_NAME=test\n")
        result = start_stack(
            compose_file="compose.yml",
            env_file=str(env),
            skip_questions=True,
            profiles=("monitoring", "dashboard"),
        )
        assert result is True
        cmd = mock_run.call_args[0][0]
        assert "--profile" in cmd
        idx = cmd.index("--profile")
        assert cmd[idx + 1] == "monitoring"


class TestStartAllStacks:
    def test_linux_root_starts_without_docker_group_setup(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text("DEVICE_NAME=test\n")
        with (
            patch("money4band.docker.start.platform.system", return_value="Linux"),
            patch("money4band.docker.start.is_user_root", return_value=True),
            patch(
                "money4band.docker.start.is_user_in_docker_group", return_value=False
            ),
            patch(
                "money4band.docker.start.create_docker_group_if_needed"
            ) as group_setup,
            patch("money4band.docker.start.start_stack", return_value=True) as start,
            patch("money4band.docker.start.generate_container_url_list"),
            patch("subprocess.run", return_value=MagicMock(stdout="", returncode=0)),
        ):
            assert start_all_stacks(
                main_env_file=str(env_file),
                instances_dir=str(tmp_path / "instances"),
                skip_questions=True,
            )
        start.assert_called_once()
        group_setup.assert_not_called()

    @patch("money4band.docker.start.generate_container_url_list")
    @patch("money4band.docker.start.start_stack", return_value=True)
    @patch("money4band.docker.start.is_user_in_docker_group", return_value=True)
    @patch("money4band.docker.start.ask_question_yn", return_value=True)
    @patch("subprocess.run")
    @patch("builtins.input", return_value="")
    @patch("time.sleep")
    def test_starts_main_stack(
        self,
        _sleep,
        _inp,
        mock_sub_run,
        _ask,
        _group,
        mock_start,
        _dashurls,
        tmp_path,
    ):
        mock_sub_run.return_value = MagicMock(stdout="", returncode=0)
        env_file = tmp_path / ".env"
        env_file.write_text("DEVICE_NAME=test\n")

        start_all_stacks(
            main_compose_file="compose.yml",
            main_env_file=str(env_file),
            skip_questions=True,
        )
        mock_start.assert_called()

    @patch("money4band.docker.start.generate_container_url_list")
    @patch("money4band.docker.start.start_stack", return_value=True)
    @patch("money4band.docker.start.is_user_in_docker_group", return_value=True)
    @patch("subprocess.run")
    @patch("builtins.input", return_value="")
    @patch("time.sleep")
    def test_starts_proxy_instances(
        self, _sleep, _inp, mock_sub_run, _group, mock_start, _dashurls, tmp_path
    ):
        mock_sub_run.return_value = MagicMock(stdout="", returncode=0)

        # Create instances dir with one instance
        inst_dir = tmp_path / "instances" / "inst1"
        inst_dir.mkdir(parents=True)
        (inst_dir / ".env").write_text("DEVICE_NAME=test1\n")
        (inst_dir / "docker-compose.yaml").write_text("version: '3'\nservices: {}\n")

        # Create main env
        main_env = tmp_path / ".env"
        main_env.write_text("DEVICE_NAME=main_dev\n")

        start_all_stacks(
            main_compose_file="compose.yml",
            main_env_file=str(main_env),
            instances_dir=str(tmp_path / "instances"),
            skip_questions=True,
        )
        # Main + 1 instance = at least 2 calls
        assert mock_start.call_count >= 2

    @patch("money4band.ui.prompt.pause")
    @patch("money4band.docker.start.generate_container_url_list")
    @patch("money4band.docker.start.start_stack", return_value=True)
    @patch("money4band.docker.start.is_user_in_docker_group", return_value=True)
    @patch("subprocess.run")
    @patch("time.sleep")
    def test_skip_questions_never_pauses(
        self, _sleep, mock_sub_run, _group, _start, _dashurls, mock_pause, tmp_path
    ):
        """Regression: skip_questions=True (the API path) must not hit the
        'press b to go back' pause. pause() only skips on a non-tty stdin, so
        when the server runs from a real terminal it blocked forever and hung
        the /api/stack/start request."""
        mock_sub_run.return_value = MagicMock(stdout="", returncode=0)
        main_env = tmp_path / ".env"
        main_env.write_text("DEVICE_NAME=main_dev\n")

        start_all_stacks(
            main_compose_file="compose.yml",
            main_env_file=str(main_env),
            skip_questions=True,
        )
        mock_pause.assert_not_called()

    @patch("money4band.docker.start.ask_question_yn", return_value=False)
    @patch("builtins.input", return_value="")
    def test_user_cancels(self, _inp, _ask):
        start_all_stacks(skip_questions=False)
        # Should return without error

    @patch("money4band.docker.start.generate_container_url_list")
    @patch("money4band.docker.start.start_stack", return_value=True)
    @patch("money4band.docker.start.is_user_in_docker_group", return_value=True)
    @patch("subprocess.run")
    @patch("builtins.input", return_value="")
    @patch("time.sleep")
    def test_reads_device_name_from_env_meta(
        self, _sleep, _inp, mock_sub_run, _group, mock_start, _dashurls, tmp_path
    ):
        """After .env is wiped, start_all_stacks reads DEVICE_NAME from .env.meta."""
        mock_sub_run.return_value = MagicMock(stdout="", returncode=0)

        # Main .env is missing, but .env.meta exists
        main_meta = tmp_path / ".env.meta"
        main_meta.write_text("DEVICE_NAME=meta_device\nCOMPOSE_PROJECT_NAME=m4b\n")

        # Create an instance with only .env.meta
        inst_dir = tmp_path / "instances" / "inst1"
        inst_dir.mkdir(parents=True)
        (inst_dir / ".env.meta").write_text("DEVICE_NAME=proxy_meta\n")
        (inst_dir / "docker-compose.yaml").write_text("version: '3'\nservices: {}\n")

        start_all_stacks(
            main_compose_file="compose.yml",
            main_env_file=str(tmp_path / ".env"),
            instances_dir=str(tmp_path / "instances"),
            skip_questions=True,
        )
        # Main stack should still be attempted
        mock_start.assert_called()


class TestGetContainerNamesFromEnv:
    def test_extracts_names(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("DEVICE_NAME=mydev\n")

        compose = tmp_path / "docker-compose.yaml"
        compose.write_text("version: '3'\nservices:\n  app1: {}\n  app2: {}\n")

        names = get_container_names_from_env(str(env))
        assert "mydev_app1" in names
        assert "mydev_app2" in names

    def test_missing_device_name(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("OTHER=val\n")
        assert get_container_names_from_env(str(env)) == []


class TestExtractAppNamesFromCompose:
    def test_returns_service_names(self, tmp_path):
        compose = tmp_path / "docker-compose.yaml"
        compose.write_text("version: '3'\nservices:\n  web: {}\n  db: {}\n")
        names = _extract_app_names_from_compose(str(compose))
        assert "web" in names
        assert "db" in names

    def test_missing_file_returns_infra_fallback(self):
        names = _extract_app_names_from_compose("/nonexistent/compose.yaml")
        assert "watchtower" in names
        assert "tun2socks" in names
        assert "m4bwebdashboard" not in names

    def test_multi_file_merges_services(self, tmp_path):
        c1 = tmp_path / "a.yaml"
        c1.write_text("version: '3'\nservices:\n  alpha: {}\n")
        c2 = tmp_path / "b.yaml"
        c2.write_text("version: '3'\nservices:\n  beta: {}\n")
        names = _extract_app_names_from_compose([str(c1), str(c2)])
        assert "alpha" in names
        assert "beta" in names


class TestStartAllStacksForceClean:
    @patch("money4band.docker.start.generate_container_url_list")
    @patch("money4band.docker.start.start_stack", return_value=True)
    @patch("money4band.docker.start.is_user_in_docker_group", return_value=True)
    @patch("subprocess.run")
    @patch("builtins.input", return_value="")
    @patch("time.sleep")
    def test_force_clean_stops_containers_first(
        self, _sleep, _inp, mock_sub_run, _group, mock_start, _dashurls, tmp_path
    ):
        """force_clean=True should run 'docker ps -q' then 'docker stop' before starting."""
        main_env = tmp_path / ".env"
        main_env.write_text("DEVICE_NAME=dev1\n")

        # First ps call returns container IDs, second ps returns running names
        mock_sub_run.side_effect = [
            MagicMock(stdout="abc123\ndef456\n", returncode=0),  # docker ps -q
            MagicMock(returncode=0),  # docker stop abc123 def456
            MagicMock(stdout="", returncode=0),  # docker ps --format
        ]
        start_all_stacks(
            main_compose_file="compose.yml",
            main_env_file=str(main_env),
            skip_questions=True,
            force_clean=True,
        )
        # Verify docker stop was called with the container IDs
        stop_call = mock_sub_run.call_args_list[1]
        assert "stop" in stop_call[0][0]
        assert "abc123" in stop_call[0][0]


class TestStartAllStacksConflictDetection:
    @patch("money4band.docker.start.generate_container_url_list")
    @patch("money4band.docker.start.start_stack", return_value=True)
    @patch("money4band.docker.start.is_user_in_docker_group", return_value=True)
    @patch("subprocess.run")
    @patch("builtins.input", return_value="")
    @patch("time.sleep")
    def test_duplicate_device_names_detected(
        self,
        _sleep,
        _inp,
        mock_sub_run,
        _group,
        mock_start,
        _dashurls,
        tmp_path,
        capsys,
    ):
        """Two instances with the same DEVICE_NAME should trigger a conflict warning."""
        mock_sub_run.return_value = MagicMock(stdout="", returncode=0)

        main_env = tmp_path / ".env"
        main_env.write_text("DEVICE_NAME=same_name\n")
        (tmp_path / "docker-compose.yaml").write_text(
            "version: '3'\nservices:\n  app1: {}\n"
        )

        # Create an instance with the same device name
        inst = tmp_path / "instances" / "inst1"
        inst.mkdir(parents=True)
        (inst / ".env").write_text("DEVICE_NAME=same_name\n")
        (inst / "docker-compose.yaml").write_text(
            "version: '3'\nservices:\n  app1: {}\n"
        )

        start_all_stacks(
            main_compose_file="compose.yml",
            main_env_file=str(main_env),
            instances_dir=str(tmp_path / "instances"),
            skip_questions=True,
        )
        captured = capsys.readouterr()
        assert "Duplicate" in captured.out or "conflict" in captured.out.lower()


class TestStartAllStacksRunningContainerWarning:
    @patch("money4band.docker.start.generate_container_url_list")
    @patch("money4band.docker.start.start_stack", return_value=True)
    @patch("money4band.docker.start.is_user_in_docker_group", return_value=True)
    @patch("subprocess.run")
    @patch("builtins.input", return_value="")
    @patch("time.sleep")
    def test_warns_about_existing_containers(
        self,
        _sleep,
        _inp,
        mock_sub_run,
        _group,
        mock_start,
        _dashurls,
        tmp_path,
        capsys,
    ):
        """Running containers should produce a warning listing their names."""
        main_env = tmp_path / ".env"
        main_env.write_text("DEVICE_NAME=mydev\n")

        mock_sub_run.return_value = MagicMock(
            stdout="existing_container_1\nexisting_container_2\n", returncode=0
        )
        start_all_stacks(
            main_compose_file="compose.yml",
            main_env_file=str(main_env),
            skip_questions=True,
        )
        captured = capsys.readouterr()
        assert "existing_container_1" not in captured.out
        assert "2 running containers" in captured.out


class TestStartStackMain:
    @patch("money4band.docker.start.start_all_stacks")
    @patch("money4band.docker.start.loader.load_json_config")
    @patch(
        "money4band.docker.compose_builder.get_compose_files",
        return_value=["compose.yml"],
    )
    @patch("money4band.docker.start.cls")
    @patch("money4band.docker.start.check_saved_proxy_stacks")
    @patch("os.path.isfile", return_value=True)
    def test_main_delegates_to_start_all_stacks(
        self, _isfile, _policy, _cls, _get_cf, mock_load, mock_start_all
    ):
        from money4band.docker.start import main

        mock_load.side_effect = [
            {"project": {"compose_project_name": "m4b"}},  # m4b_config
            {"apps": {}},  # user_config
        ]
        with patch(
            "money4band.docker.helper.get_active_profiles", return_value=["monitoring"]
        ):
            main("app.json", "m4b.json", "user.json")
        mock_start_all.assert_called_once()
        call_kwargs = mock_start_all.call_args
        assert call_kwargs[1].get("profiles") == (
            "monitoring",
        ) or "monitoring" in call_kwargs[1].get("profiles", ())

    @patch("money4band.docker.start.loader.load_json_config")
    @patch("money4band.docker.compose_builder.get_compose_files", return_value=[])
    @patch("money4band.docker.start.cls")
    @patch("os.path.isfile", return_value=False)
    @patch("builtins.input", return_value="")
    def test_main_missing_files_warns(
        self, _inp, _isfile, _cls, _get_cf, mock_load, capsys
    ):
        from money4band.docker.start import main

        mock_load.return_value = {"project": {"compose_project_name": "m4b"}}
        main("app.json", "m4b.json", "user.json")
        captured = capsys.readouterr()
        assert "Cannot start" in captured.out or "missing" in captured.out.lower()

    def test_missing_file(self, tmp_path):
        assert get_container_names_from_env(str(tmp_path / "no.env")) == []


class TestValidateEnvFiles:
    def test_unique_names_pass(self, tmp_path):
        main_env = tmp_path / ".env"
        main_env.write_text("DEVICE_NAME=main_dev\n")

        inst_dir = tmp_path / "instances" / "inst1"
        inst_dir.mkdir(parents=True)
        (inst_dir / ".env").write_text("DEVICE_NAME=inst1_dev\n")

        assert validate_env_files(str(main_env), str(tmp_path / "instances")) is True

    def test_duplicate_names_fail(self, tmp_path):
        main_env = tmp_path / ".env"
        main_env.write_text("DEVICE_NAME=same_dev\n")

        inst_dir = tmp_path / "instances" / "inst1"
        inst_dir.mkdir(parents=True)
        (inst_dir / ".env").write_text("DEVICE_NAME=same_dev\n")

        assert validate_env_files(str(main_env), str(tmp_path / "instances")) is False
