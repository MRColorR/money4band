"""Release metadata and publication permissions."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]
_WORKFLOW = _ROOT / ".github/workflows/release-on-tag.yml"


def test_release_only_grants_repository_write_to_publisher():
    workflow = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    assert workflow["permissions"].get("contents") == "read"
    for job, definition in workflow["jobs"].items():
        if job != "release":
            assert definition.get("permissions", {}).get("contents") != "write"
        for step in definition["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
    assert workflow["jobs"]["release"]["permissions"]["contents"] == "write"


def test_release_test_job_verifies_version():
    workflow = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    assert any(
        "scripts/check_release_version.py" in step.get("run", "")
        for step in workflow["jobs"]["test"]["steps"]
    )


def test_dependency_gate_uses_lock_and_audits_fresh_exports():
    pr = yaml.safe_load(
        (_ROOT / ".github/workflows/pr-checks.yml").read_text(encoding="utf-8")
    )
    release = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    lint_commands = [step.get("run", "") for step in pr["jobs"]["lint"]["steps"]]
    release_commands = [
        step.get("run", "") for step in release["jobs"]["test"]["steps"]
    ]
    assert "uv lock --check" in lint_commands
    assert "uv lock --check" in release_commands
    assert not any(
        "sync_requirements.py --check" in cmd
        for cmd in lint_commands + release_commands
    )
    export_index = release_commands.index(
        "uv run --locked python scripts/sync_requirements.py"
    )
    audit_index = next(
        i
        for i, cmd in enumerate(release_commands)
        if "pip-audit" in cmd and "-r requirements.txt" in cmd
    )
    assert export_index < audit_index


def test_release_linux_assets_use_the_debian_12_builder():
    workflow = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    build = workflow["jobs"]["build"]
    declared_linux_targets = {
        row["docker_platform"]
        for row in build["strategy"]["matrix"]["include"]
        if row["asset"].startswith("Money4Band-linux-")
    }
    assert declared_linux_targets == {"linux/amd64", "linux/arm64", "linux/arm/v7"}
    commands = "\n".join(step.get("run", "") for step in build["steps"])
    assert "--file workflow-linux.dockerfile" in commands
    assert "debian:bookworm-slim" in commands
    assert 'TMPDIR="$work/extraction"' in commands
    assert 'test ! -e "$1"' in commands
    recipe = (_ROOT / "workflow-linux.dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.13-bookworm" in recipe.splitlines()
    assert '"$TARGETARCH/$TARGETVARIANT" = "arm/v7"' in recipe
    assert "-D_FILE_OFFSET_BITS=64 -D_TIME_BITS=64" in recipe
    assert "uv sync --frozen --no-binary-package pyinstaller" in recipe


@pytest.mark.skipif(
    sys.version_info < (3, 11), reason="Release workflow uses Python 3.13."
)
@pytest.mark.parametrize(
    ("configuration", "metadata", "tag", "valid"),
    [
        ("5.2.0", "5.2.0", "5.2.0", True),
        ("5.2.0", "5.2.0", "v5.2.0", True),
        ("5.2.0", "5.2.0", "", True),
        ("5.2.0", "5.2.1", "5.2.0", False),
        ("5.2.0", "5.2.0", "5.2.1", False),
        ("5.2.0", "5.2.0", "snapshot.5.2.0", False),
    ],
)
def test_release_requires_matching_declared_versions(
    tmp_path, configuration, metadata, tag, valid
):
    from scripts.check_release_version import validate_release_version

    (tmp_path / "config").mkdir()
    (tmp_path / "config/m4b-config.json").write_text(
        f'{{"project": {{"project_version": "{configuration}"}}}}', encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nversion = "{metadata}"\n', encoding="utf-8"
    )
    if valid:
        assert validate_release_version(tmp_path, tag) == configuration
    else:
        with pytest.raises(ValueError):
            validate_release_version(tmp_path, tag)


def _git(path: Path, *args: str) -> bytes:
    executable = shutil.which("git")
    assert executable
    return subprocess.check_output([executable, *args], cwd=path)  # noqa: S603


def test_tracked_secret_scan_on_clean_checkout(tmp_path):
    scanner = _ROOT / "scripts/check-secrets.py"
    fake_token = "ghp_" + "A" * 36
    (tmp_path / "fixture.py").write_text(f"value = '{fake_token}'", encoding="utf-8")
    (tmp_path / "legitimate.py").write_text("token = make_token()", encoding="utf-8")

    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "add", "fixture.py", "legitimate.py")
    _git(
        tmp_path,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "Fixture",
    )
    assert not _git(tmp_path, "status", "--porcelain")
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(scanner), "--all-tracked"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "fixture.py:1" in result.stdout
    assert "GitHub token format" in result.stdout
    assert "legitimate.py" not in result.stdout
    assert fake_token not in (result.stdout + result.stderr)


def test_staged_secret_scan_does_not_print_values(tmp_path):
    scanner = _ROOT / "scripts/check-secrets.py"
    fake_token = "example-test-password"
    (tmp_path / "fixture.py").write_text(f"password = '{fake_token}'", encoding="utf-8")
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "add", "fixture.py")
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(scanner)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "fixture.py:1" in result.stdout
    assert fake_token not in (result.stdout + result.stderr)
