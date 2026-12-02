"""Verify catalog seeding through a packaged executable's startup path."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory


def main() -> None:
    executable = Path(sys.argv[1]).resolve(strict=True)
    root = Path(__file__).resolve().parent.parent
    bundled_entry = root / "config/catalog/supported/NETYIELD.json"
    current_config = json.loads(
        (root / "config/m4b-config.json").read_text(encoding="utf-8")
    )
    with TemporaryDirectory(prefix="m4b-release-upgrade-") as directory:
        for scenario in ("fresh", "existing", "moved"):
            installation = Path(directory) / scenario
            installation.mkdir()
            binary = installation / executable.name
            shutil.copy2(executable, binary)
            config = installation / "config"
            credentials = config / "user-config.json"
            previous_entry = config / "catalog/newcomers/NETYIELD.json"
            if scenario != "fresh":
                config.mkdir()
                old_config = deepcopy(current_config)
                old_config["project"]["project_version"] = "5.0.7"
                (config / "m4b-config.json").write_text(
                    json.dumps(old_config), encoding="utf-8"
                )
                credentials.write_text(
                    '{"test_marker": "preserve-me"}', encoding="utf-8"
                )
            if scenario == "moved":
                previous_entry.parent.mkdir(parents=True)
                entry = json.loads(bundled_entry.read_text(encoding="utf-8"))
                entry["test_marker"] = "preserve-entry-edit"
                previous_entry.write_text(json.dumps(entry), encoding="utf-8")

            if scenario == "fresh":
                unconfigured = subprocess.run(
                    [str(binary), "stack", "preflight"],
                    cwd=installation,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if unconfigured.returncode != 1 or config.exists():
                    raise RuntimeError(
                        "Preflight should leave a fresh installation untouched"
                    )

            subprocess.run(
                [str(binary), "--help"],
                cwd=installation,
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )
            target = config / "catalog/supported/NETYIELD.json"
            entry = json.loads(target.read_text(encoding="utf-8"))
            if entry.get("name") != "NETYIELD":
                raise RuntimeError(f"{scenario}: NetYield missing from the catalog")
            if scenario != "fresh" and json.loads(
                credentials.read_text(encoding="utf-8")
            ) != {"test_marker": "preserve-me"}:
                raise RuntimeError(f"{scenario}: existing user configuration changed")
            if scenario == "moved" and (
                previous_entry.exists()
                or entry.get("test_marker") != "preserve-entry-edit"
            ):
                raise RuntimeError(
                    "Category migration failed to preserve the existing entry"
                )
            print(f"Packaged startup verified for {scenario} installation")

            if scenario == "existing":
                old_earnfm = config / "catalog/supported/EARNFM.json"
                old_entry = json.loads(old_earnfm.read_text(encoding="utf-8"))
                old_entry["app_details"]["ip_policy"]["proxy"] = True  # 5.1.1 policy
                old_earnfm.write_text(json.dumps(old_entry), encoding="utf-8")
                saved_entry = old_earnfm.read_bytes()
                credentials.write_text(
                    '{"proxies": {"enabled": true}, "apps": {"earnfm": {"enabled": true}}}',
                    encoding="utf-8",
                )
                before = credentials.read_bytes()
                preflight = subprocess.run(
                    [str(binary), "stack", "preflight"],
                    cwd=installation,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if (
                    preflight.returncode != 1
                    or "EARNFM" not in preflight.stderr
                    or credentials.read_bytes() != before
                    or old_earnfm.read_bytes() != saved_entry
                ):
                    raise RuntimeError(f"Packaged preflight failed: {preflight.stderr}")
                print("Packaged preflight verified with older installed proxy policy")


if __name__ == "__main__":
    main()
