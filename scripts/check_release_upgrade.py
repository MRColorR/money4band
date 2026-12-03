"""Smoke-test bundled catalogs and encrypted config across packaged upgrades."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.fernet import Fernet

SYNTHETIC_PASSWORD = "fixture-password-example"  # noqa: S105 - synthetic fixture
SYNTHETIC_UUID = "2c437c7e-d615-4e51-95d8-6b69e89c78eb"
SYNTHETIC_PROXY = "socks5://proxy.example.invalid:1080"
DEVICE_NAME = "m4b-upgrade-fixture"


def _seed_runtime(installation: Path, *, proxy: bool) -> dict[str, bytes]:
    user_config = {
        "device_info": {"device_name": DEVICE_NAME},
        "settings": {"setup_completed": True},
        "apps": {
            "bitping": {
                "enabled": True,
                "email": "fixture@example.invalid",
                "password": SYNTHETIC_PASSWORD,
            },
            "proxyrack": {"enabled": True, "uuid": SYNTHETIC_UUID},
        },
        "proxies": {"enabled": proxy, "url": SYNTHETIC_PROXY if proxy else ""},
    }
    key = Fernet.generate_key()
    ciphertext = Fernet(key).encrypt(json.dumps(user_config).encode("utf-8"))
    instance = "m4b_proxy_instances/m4b-fixture/" if proxy else ""
    files = {
        "config/user-config.json": b"M4B_ENCRYPTED:" + ciphertext,
        ".m4b/master.key": key,
        ".m4b/session.salt": os.urandom(32),
        f"{instance}.env.meta": f"DEVICE_NAME={DEVICE_NAME}\n".encode(),
        f"{instance}.data/fixture-volume/data": b"synthetic volume payload",
    }
    if proxy:
        files["proxies.txt"] = f"{SYNTHETIC_PROXY}\n".encode()
    for name, content in files.items():
        path = installation / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return files


def _check_config_view(output: str, *, proxy: bool) -> None:
    _, separator, body = output.partition("\n{")
    if not separator:
        raise RuntimeError("The packaged command did not read the encrypted config")
    view = json.loads("{" + body)
    if (
        view["device_info"]["device_name"] != DEVICE_NAME
        or view["settings"]["setup_completed"] is not True
        or view["proxies"]["enabled"] != proxy
        or view["apps"]["bitping"].get("password") != "fi****le"
        or view["apps"]["proxyrack"].get("uuid") != "2c****eb"
    ):
        raise RuntimeError("The packaged command did not recover saved setup state")
    if SYNTHETIC_PASSWORD in output or SYNTHETIC_UUID in output:
        raise RuntimeError("The packaged command exposed a complete credential")


def _run(binary: Path, command: list[str], env: dict[str, str]) -> str:
    result = subprocess.run(  # noqa: S603 - supplied local test executable
        [str(binary), *command],
        cwd=binary.parent,
        env=env,
        stdin=subprocess.DEVNULL,
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    )
    return result.stdout


def _check_runtime(
    installation: Path, files: dict[str, bytes], output: str, *, proxy: bool
) -> None:
    _check_config_view(output, proxy=proxy)
    for name, content in files.items():
        if (installation / name).read_bytes() != content:
            raise RuntimeError(
                f"{installation.name}: existing runtime file changed: {name}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument(
        "--previous", type=Path, help="5.1.2 executable for upgrade and rollback"
    )
    args = parser.parse_args()
    executable = args.executable.resolve(strict=True)
    previous = args.previous.resolve(strict=True) if args.previous else None
    root = Path(__file__).resolve().parent.parent
    bundled_entry = root / "config/catalog/supported/NETYIELD.json"
    current_config = json.loads(
        (root / "config/m4b-config.json").read_text(encoding="utf-8")
    )
    with TemporaryDirectory(prefix="m4b-release-upgrade-") as directory:
        for scenario in ("fresh", "existing-direct", "existing-proxy", "moved"):
            installation = Path(directory) / scenario
            installation.mkdir()
            binary = installation / executable.name
            config = installation / "config"
            previous_entry = config / "catalog/newcomers/NETYIELD.json"
            proxy = scenario == "existing-proxy"
            files: dict[str, bytes] = {}
            if scenario != "fresh":
                config.mkdir()
                old_config = deepcopy(current_config)
                old_config["project"]["project_version"] = (
                    "5.0.7" if scenario == "moved" else "5.1.2"
                )
                (config / "m4b-config.json").write_text(
                    json.dumps(old_config), encoding="utf-8"
                )
                files = _seed_runtime(installation, proxy=proxy)
            if scenario == "moved":
                previous_entry.parent.mkdir(parents=True)
                entry = json.loads(bundled_entry.read_text(encoding="utf-8"))
                entry["test_marker"] = "preserve-entry-edit"
                previous_entry.write_text(json.dumps(entry), encoding="utf-8")

            home = installation / "fixture-home"
            home.mkdir()
            env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
            env.pop("M4B_DATA_DIR", None)
            command = ["--help"] if scenario == "fresh" else ["config", "view"]
            previous_for_scenario = (
                previous if scenario.startswith("existing-") else None
            )
            if previous_for_scenario is not None:
                shutil.copy2(previous_for_scenario, binary)
                output = _run(binary, command, env)
                _check_runtime(installation, files, output, proxy=proxy)

            shutil.copy2(executable, binary)
            output = _run(binary, command, env)
            target = config / "catalog/supported/NETYIELD.json"
            entry = json.loads(target.read_text(encoding="utf-8"))
            if entry.get("name") != "NETYIELD":
                raise RuntimeError(f"{scenario}: NetYield missing from the catalog")
            installed = json.loads(
                (config / "m4b-config.json").read_text(encoding="utf-8")
            )
            if (
                installed["project"]["project_version"]
                != current_config["project"]["project_version"]
            ):
                raise RuntimeError(
                    f"{scenario}: the installed project version was not updated"
                )
            if scenario == "fresh":
                if (config / "user-config.json").exists():
                    raise RuntimeError(
                        "The packaged executable contained a user config"
                    )
            else:
                _check_runtime(installation, files, output, proxy=proxy)
            if scenario == "moved" and (
                previous_entry.exists()
                or entry.get("test_marker") != "preserve-entry-edit"
            ):
                raise RuntimeError(
                    "Category migration failed to preserve the existing entry"
                )
            if previous_for_scenario is not None:
                shutil.copy2(previous_for_scenario, binary)
                output = _run(binary, command, env)
                _check_runtime(installation, files, output, proxy=proxy)
                print(f"Previous executable and rollback verified for {scenario}")
            print(f"Packaged startup verified for {scenario} installation")


if __name__ == "__main__":
    main()
