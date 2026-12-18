from __future__ import annotations

import json
import logging
import os
import platform
import re
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from colorama import Fore, Style, just_fix_windows_console

from money4band.core.loader import load_json_config
from money4band.network import http_client
from money4band.network.http_client import get_client

logger = logging.getLogger(__name__)

# Runtime paths anchor at the install root (executable dir when frozen).
from money4band.core.paths import install_dir

parent_dir = str(install_dir())

# ---------------------------------------------------------------------------
# Update cache - avoids hitting GitHub API more than once per 15 minutes
# ---------------------------------------------------------------------------

_CACHE_TTL = 900  # seconds (15 minutes)


def _cache_path() -> Path:
    """Return path to the update-check cache file.

    Lives in the per-user M4B data dir (0700, same place as master.key) -
    a fixed world-shared /tmp path let any local user pre-create the file
    and poison the trusted "latest" field indefinitely.
    """
    from money4band.core.paths import get_m4b_data_dir

    return get_m4b_data_dir() / "update_cache.json"


def _read_cache() -> dict[str, Any] | None:
    """Read the cached update check result if still valid and well-formed."""
    path = _cache_path()
    if not path.is_file():
        return None
    try:
        data: dict[str, Any] = json.loads(path.read_text())
        # Validate the shape before trusting it - fall back to a live
        # check on anything unexpected.
        if not isinstance(data, dict):
            return None
        ts = data.get("ts")
        latest = data.get("latest")
        if not isinstance(ts, (int, float)):
            return None
        if not isinstance(latest, str):
            return None
        if time.time() - ts < _CACHE_TTL:
            return data
    except (json.JSONDecodeError, OSError):
        pass
    return None


def _write_cache(latest_version: str, current_version: str) -> None:
    """Persist the update check result with a timestamp."""
    payload = {
        "ts": time.time(),
        "latest": latest_version,
        "current": current_version,
    }
    try:
        _cache_path().write_text(json.dumps(payload))
    except OSError:
        pass


class Version:
    """
    A class to represent a version number in the format major.minor.patch.
    Supports comparison operators (==, !=, <, >, <=, >=) and can be created from a string or individual components.
    """

    version_regex = re.compile(
        r"(?:(?:v|version)?\s*)?(\d+)\.(\d+)\.(\d+)", re.IGNORECASE
    )

    @staticmethod
    def from_string(version_str: str) -> Version:
        """
        Create a Version object by extracting version numbers from a string.
        """
        version_str = version_str.strip()
        match = Version.version_regex.search(version_str)
        if not match:
            raise ValueError(f"Invalid version string format: '{version_str}'")
        major, minor, patch = match.groups()
        return Version(int(major), int(minor), int(patch))

    def __init__(self, major: int, minor: int, patch: int):
        self.major = major
        self.minor = minor
        self.patch = patch

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"

    def __repr__(self) -> str:
        return str(self)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return False
        return (
            self.major == other.major
            and self.minor == other.minor
            and self.patch == other.patch
        )

    def __hash__(self) -> int:
        return hash((self.major, self.minor, self.patch))

    def __lt__(self, other: Version) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        if self.major < other.major:
            return True
        elif self.major > other.major:
            return False
        elif self.minor < other.minor:
            return True
        elif self.minor > other.minor:
            return False
        else:  # minor is equal
            return self.patch < other.patch

    def __gt__(self, other: Version) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return not self.__lt__(other) and not self.__eq__(other)

    def __le__(self, other: Version) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self.__lt__(other) or self.__eq__(other)

    def __ge__(self, other: Version) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return not self.__lt__(other)

    def __ne__(self, other: object) -> bool:
        return not self.__eq__(other)


class UpdateCheckError(RuntimeError):
    """The release server could not provide an update result."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Could not check for updates. {reason}")


def get_latest_releases(count: int = 5) -> list[dict[str, Any]]:
    owner = "MRColorR"
    repo = "money4band"
    url = f"https://api.github.com/repos/{owner}/{repo}/releases"
    client = get_client()
    try:
        response = client.get(url, timeout=http_client.REQUEST_TIMEOUT)
        response.raise_for_status()
        releases = response.json()
        stripped_releases = []
        for release in releases:
            if release["prerelease"] or release["draft"]:
                continue
            name = release["name"] or release["tag_name"]
            if not name:
                continue
            try:
                version = Version.from_string(name)
            except ValueError:
                logger.warning("Skipping release with unparseable version: '%s'", name)
                continue
            published_at = datetime.strptime(
                release["published_at"], "%Y-%m-%dT%H:%M:%SZ"
            )
            stripped_releases.append(
                {
                    "name": name,
                    "version": version,
                    "url": release["html_url"],
                    "published_at": published_at,
                }
            )
        stripped_releases.sort(key=lambda x: x["version"], reverse=True)
        return stripped_releases[:count]
    except httpx.TimeoutException as exc:
        raise UpdateCheckError(
            f"GitHub API timed out after {http_client.REQUEST_TIMEOUT}s."
        ) from exc
    except httpx.RequestError as exc:
        raise UpdateCheckError("Cannot reach GitHub API. Try again later.") from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 429 or (
            status == 403 and exc.response.headers.get("X-RateLimit-Remaining") == "0"
        ):
            raise UpdateCheckError(
                "GitHub API rate limit reached. Try again later."
            ) from exc
        raise UpdateCheckError(
            f"GitHub API HTTP error {status}. Try again later."
        ) from exc
    except json.JSONDecodeError as exc:
        raise UpdateCheckError("Failed to parse GitHub API response.") from exc


def check_update_available(m4b_config_path_or_dict: str | dict[str, Any]) -> None:
    just_fix_windows_console()
    m4b_config = load_json_config(m4b_config_path_or_dict)
    try:
        current_version_str = m4b_config.get("project", {}).get(
            "project_version", "0.0.0"
        )
        current_version = Version.from_string(current_version_str)
        latest_releases = get_latest_releases()
        if not latest_releases:
            print(f"{Fore.YELLOW}No releases found.")
            return
        latest_release = latest_releases[0]
        if current_version < latest_release["version"]:
            print(
                f"{Fore.YELLOW}New version available: {latest_release['version']}, published at {latest_release['published_at']}"
            )
            print(f"Download URL: {Style.RESET_ALL}{latest_release['url']}")
    except Exception as e:
        logger.error(e)
        print(f"Error checking for updates: {e}")


# ---------------------------------------------------------------------------
# Update detection and application
# ---------------------------------------------------------------------------

# Files that MUST be preserved across updates (never overwritten).
_PRESERVED_FILES = frozenset(
    {
        "user-config.json",
        ".env",
        "proxies.txt",
        os.path.join(".m4b", "master.key"),
        os.path.join(".m4b", "session.salt"),
    }
)

_OWNER = "MRColorR"
_REPO = "money4band"


def is_git_install() -> bool:
    """Return True if the current installation is a git clone."""
    git_dir = os.path.join(parent_dir, ".git")
    return os.path.isdir(git_dir)


def check_for_update(
    m4b_config: dict[str, Any], *, raise_on_error: bool = False
) -> str | None:
    """Check for a newer version and cache successful lookups.

    Callers that report a check result can request an UpdateCheckError on failure.
    Background checks can continue silently.
    """
    current_str = m4b_config.get("project", {}).get("project_version", "0.0.0")
    current = Version.from_string(current_str)

    cached = _read_cache()
    if cached is not None:
        latest_str: str = cached["latest"]
        try:
            return latest_str if current < Version.from_string(latest_str) else None
        except ValueError:
            pass

    try:
        releases = get_latest_releases(count=1)
    except UpdateCheckError:
        if raise_on_error:
            raise
        return None

    if not releases:
        return None

    latest = releases[0]["version"]
    _write_cache(str(latest), str(current))

    if current < latest:
        return str(latest)
    return None


def show_update_banner(m4b_config: dict[str, Any]) -> None:
    """Print a one-line banner if an update is available (called at startup)."""
    new_version = check_for_update(m4b_config)
    if new_version:
        just_fix_windows_console()
        print(
            f"{Fore.YELLOW}M4B v{new_version} available! "
            f"Run 'm4b update' to upgrade.{Style.RESET_ALL}"
        )
        _notify_update_available(new_version)


def _notify_update_available(version: str) -> None:
    """Fire-and-forget notification about an available update."""
    try:
        user_cfg_path = os.path.join(parent_dir, "config", "user-config.json")
        if not os.path.isfile(user_cfg_path):
            return
        user_config = load_json_config(user_cfg_path)
        from money4band.notifier import notify

        notify(
            user_config,
            "update_available",
            f"M4B v{version} is available! Run 'm4b update' to upgrade.",
        )
    except Exception:
        logger.debug("Update notification failed (non-critical).", exc_info=True)


# ---------------------------------------------------------------------------
# Update preservation policy:
#
# config/m4b-config.json is *not* preserved across updates - it is a
# shipped-defaults file owned by the release. User-mutable catalog state
# (source enable/disable, custom remote sources, category toggles) lives
# in user-config.json under catalog_overrides (see
# money4band.core.catalog_overrides) and rides along on user-config
# preservation below.
# ---------------------------------------------------------------------------

_M4B_CONFIG_RELPATH = os.path.join("config", "m4b-config.json")


def _backup_preserved_files(base_dir: str) -> dict[str, tuple[bytes, int]]:
    """Read preserved files and their permissions into memory before a destructive update."""
    saved: dict[str, tuple[bytes, int]] = {}
    for name in _PRESERVED_FILES:
        path = os.path.join(base_dir, name)
        if os.path.isfile(path):
            mode = stat.S_IMODE(os.stat(path).st_mode)
            with open(path, "rb") as f:
                saved[name] = (f.read(), mode)
    # Also backup config/ directory files EXCEPT m4b-config.json which is
    # release-owned and must reflect the newly shipped defaults.
    config_dir = os.path.join(base_dir, "config")
    if os.path.isdir(config_dir):
        for fname in os.listdir(config_dir):
            fpath = os.path.join(config_dir, fname)
            if not os.path.isfile(fpath):
                continue
            key = os.path.join("config", fname)
            if key == _M4B_CONFIG_RELPATH:
                continue
            mode = stat.S_IMODE(os.stat(fpath).st_mode)
            with open(fpath, "rb") as f:
                saved[key] = (f.read(), mode)
    return saved


def _restore_preserved_files(
    base_dir: str, saved: dict[str, tuple[bytes, int]]
) -> None:
    """Restore preserved files after an update, preserving original permissions."""
    for rel_path, (content, mode) in saved.items():
        full_path = Path(base_dir, rel_path)
        try:
            if full_path.read_bytes() == content:
                if stat.S_IMODE(full_path.stat().st_mode) != mode:
                    full_path.chmod(mode)
                continue
        except FileNotFoundError:
            pass

        full_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=full_path.parent, suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(content)
            tmp_path.chmod(mode)
            os.replace(tmp_path, full_path)
        finally:
            tmp_path.unlink(missing_ok=True)


def _release_tags(target_version: str) -> tuple[str, str]:
    version = target_version.removeprefix("v")
    return f"v{version}", version


def _apply_git_update(target_version: str) -> bool:
    """Update via git fetch + checkout for git clone installs."""

    for tag in _release_tags(target_version):
        ref = f"refs/tags/{tag}"
        try:
            subprocess.run(
                ["git", "fetch", "--depth=1", "origin", f"+{ref}:{ref}"],
                cwd=parent_dir,
                check=True,
                capture_output=True,
                text=True,
            )  # noqa: S603
        except subprocess.CalledProcessError as exc:
            logger.debug("Could not fetch %s: %s", ref, exc.stderr)
        except OSError as exc:
            logger.error("Could not run Git to fetch the release: %s", exc)
            return False
        else:
            break
    else:
        logger.error("Could not fetch a release tag for %s", target_version)
        return False

    try:
        saved = _backup_preserved_files(parent_dir)
    except OSError as exc:
        logger.error("Could not back up local configuration before the update: %s", exc)
        return False

    checked_out = False
    try:
        subprocess.run(
            ["git", "checkout", "--detach", "--no-overwrite-ignore", ref],
            cwd=parent_dir,
            check=True,
            capture_output=True,
            text=True,
        )  # noqa: S603
        checked_out = True
    except subprocess.CalledProcessError as exc:
        logger.error("Git update failed: %s", exc.stderr)
    except OSError as exc:
        logger.error("Could not run Git to install the release: %s", exc)

    try:
        _restore_preserved_files(parent_dir, saved)
    except OSError as exc:
        logger.error("Could not restore local configuration after checkout: %s", exc)
        return False
    return checked_out


def _get_binary_asset_name() -> str | None:
    """Determine the release asset name for this platform, or None.

    MUST match the assets published by the release workflow
    (.github/workflows/release-on-tag.yml): single-file PyInstaller
    binaries named ``Money4Band-<os>-<arch>[.exe]``. Platform/arch combos
    the workflow does not build (e.g. Windows on ARM) return ``None`` so
    callers can say "unsupported" instead of 404ing on a guessed URL.
    """
    system = platform.system().lower()
    machine = platform.machine().lower()

    arch_map = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
        "armv7l": "armv7",
        "armv6l": "armv7",  # closest published build; no separate v6 asset
    }
    arch = arch_map.get(machine)
    if arch is None:
        return None

    # Keep in sync with the workflow's build matrix.
    published = {
        "windows": {"amd64"},
        "darwin": {"amd64", "arm64"},
        "linux": {"amd64", "arm64", "armv7"},
    }
    os_key = system if system in published else "linux"
    if arch not in published[os_key]:
        return None

    if os_key == "windows":
        return f"Money4Band-windows-{arch}.exe"
    if os_key == "darwin":
        return f"Money4Band-macos-{arch}"
    return f"Money4Band-linux-{arch}"


def _apply_binary_update(target_version: str) -> bool:
    """Download and replace the running binary for frozen installs.

    Verifies the download against a SHA-256 checksum file published
    alongside each release (``checksums.sha256``).
    """
    asset_name = _get_binary_asset_name()
    if asset_name is None:
        logger.error(
            "No release binary is published for %s/%s - update manually from "
            "https://github.com/%s/%s/releases",
            platform.system(),
            platform.machine(),
            _OWNER,
            _REPO,
        )
        return False
    client = get_client()
    preferred_tag, alternate_tag = _release_tags(target_version)
    releases_url = f"https://github.com/{_OWNER}/{_REPO}/releases/download"
    try:
        tag = preferred_tag
        resp = client.get(
            f"{releases_url}/{tag}/{asset_name}", timeout=http_client.REQUEST_TIMEOUT
        )
        if resp.status_code == httpx.codes.NOT_FOUND:
            tag = alternate_tag
            resp = client.get(
                f"{releases_url}/{tag}/{asset_name}",
                timeout=http_client.REQUEST_TIMEOUT,
            )
        resp.raise_for_status()
    except httpx.HTTPError as e:
        logger.error("Binary download failed: %s", e)
        return False

    checksum_url = f"{releases_url}/{tag}/checksums.sha256"
    expected_hash: str | None = None
    try:
        cs_resp = client.get(checksum_url, timeout=http_client.REQUEST_TIMEOUT)
        if cs_resp.status_code == 200:
            for line in cs_resp.text.strip().splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].lstrip("*") == asset_name:
                    expected_hash = parts[0].lower()
                    break
    except httpx.HTTPError as exc:
        logger.error("Could not fetch checksums.sha256: %s", exc)
        return False
    if not expected_hash or not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
        logger.error("No valid release checksum for %s", asset_name)
        return False

    current_exe = sys.executable
    backup_exe = current_exe + ".bak"

    tmp_path: str | None = None
    moved_current = False
    try:
        import hashlib

        fd, tmp_path = tempfile.mkstemp(
            suffix=os.path.splitext(current_exe)[1],
            dir=os.path.dirname(current_exe),
        )
        sha256 = hashlib.sha256()
        with os.fdopen(fd, "wb") as f:
            for chunk in resp.iter_bytes(chunk_size=8192):
                f.write(chunk)
                sha256.update(chunk)

        actual_hash = sha256.hexdigest()
        if actual_hash != expected_hash:
            logger.error(
                "Checksum mismatch! expected=%s actual=%s",
                expected_hash,
                actual_hash,
            )
            return False
        logger.info("Checksum verified: %s", actual_hash)

        # Make executable on Unix (owner-only - this replaces our own binary)
        if platform.system() != "Windows":
            os.chmod(tmp_path, 0o700)

        # Rename current -> backup, new -> current
        os.replace(current_exe, backup_exe)
        moved_current = True
        os.replace(tmp_path, current_exe)
        return True
    except OSError as e:
        logger.error("Binary replacement failed: %s", e)
        if moved_current:
            try:
                os.replace(backup_exe, current_exe)
            except OSError as rollback_error:
                logger.error(
                    "Restore the executable from %s: %s", backup_exe, rollback_error
                )
        return False
    finally:
        if tmp_path:
            try:
                Path(tmp_path).unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not remove temporary update file: %s", exc)


def apply_update(target_version: str) -> bool:
    """Apply an update - dispatches to git or binary strategy."""
    if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", target_version):
        logger.error("Invalid release version. Use a version such as 5.0.3.")
        return False
    if is_git_install():
        return _apply_git_update(target_version)
    elif getattr(sys, "frozen", False):
        return _apply_binary_update(target_version)
    else:
        # Script install without git - can't auto-update
        just_fix_windows_console()
        print(
            f"{Fore.YELLOW}Auto-update not supported for this install type. "
            f"Please download v{target_version} manually from "
            f"https://github.com/{_OWNER}/{_REPO}/releases{Style.RESET_ALL}"
        )
        return False
