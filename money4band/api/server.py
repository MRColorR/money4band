"""FastAPI backend for the M4B web dashboard.

Provides REST endpoints for container status, resource stats, health
indicators, quick actions (start/stop/restart), and full M4B control
via modular API routers.

Run standalone:  ``m4b dashboard [--port 8088]``
"""

from __future__ import annotations

import asyncio
import collections
import hashlib
import hmac
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from money4band.api._config_lock import config_write_lock
from money4band.api._deps import (
    ConfigPaths,
    can_manage_installation,
    configure_paths,
    get_paths,
    is_direct_loopback,
    load_m4b_config,
    load_user_config,
)
from money4band.api.router_apps import router as apps_router
from money4band.api.router_backups import router as backups_router
from money4band.api.router_catalog import router as catalog_router
from money4band.api.router_config import router as config_router
from money4band.api.router_earnings import router as earnings_router
from money4band.api.router_import import router as import_router
from money4band.api.router_ip import router as ip_router
from money4band.api.router_monitor import router as monitor_router
from money4band.api.router_notifications import router as notifications_router
from money4band.api.router_profiles import router as profiles_router
from money4band.api.router_security import router as security_router
from money4band.api.router_setup import router as setup_router
from money4band.api.router_stack import router as stack_router
from money4band.api.router_system import router as system_router
from money4band.api.router_update import router as update_router
from money4band.core.paths import install_dir
from money4band.docker.helper import (
    UnsafeDeploymentPathError,
    get_compose_project_name,
    local_proxy_directories,
)
from money4band.network.proxy_policy import ProxyPolicyError

logger = logging.getLogger(__name__)

# OpenAPI security scheme - shows the "Authorize" padlock in Swagger UI.
_bearer_scheme = {
    "BearerAuth": {
        "type": "http",
        "scheme": "bearer",
        "description": (
            "Paste the API key shown at dashboard startup "
            "(or via `m4b dashboard show-key`)."
        ),
    }
}

app = FastAPI(
    title="M4B Dashboard API",
    version="2.0.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    swagger_ui_init_oauth={},
    openapi_tags=None,
)

# Inject the security scheme into the generated OpenAPI spec so Swagger
# renders an "Authorize" button where users can enter their Bearer token.
_original_openapi = app.openapi


def _custom_openapi():  # type: ignore[no-untyped-def]
    if app.openapi_schema:
        return app.openapi_schema
    schema = _original_openapi()
    schema.setdefault("components", {}).setdefault("securitySchemes", {}).update(
        _bearer_scheme
    )
    # Apply globally - every endpoint requires it (middleware handles actual auth).
    schema["security"] = [{"BearerAuth": []}]
    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi  # type: ignore[method-assign]

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """Apply baseline hardening headers on every response.

    - ``X-Content-Type-Options: nosniff`` blocks MIME-type sniffing.
    - ``X-Frame-Options: DENY`` blocks clickjacking on the dashboard.
    - ``Referrer-Policy: no-referrer`` prevents credential leakage in Referer.
    - ``Cache-Control: no-store`` on ``/api/*`` keeps sensitive responses
      out of browser/proxy caches.
    - ``Content-Security-Policy`` limits the dashboard to same-origin
      resources (``'unsafe-inline'`` only for the anti-flash theme script
      and inline styles).
    """
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    csp = (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'self'; "
        "form-action 'self'; frame-ancestors 'none'"
    )
    if request.url.path == "/api/docs":
        # FastAPI's Swagger UI loads its JS/CSS bundle from the jsDelivr
        # CDN and its favicon from fastapi.tiangolo.com; the strict
        # same-origin policy above would leave /api/docs blank. Allow
        # only those two origins, only on the docs page itself.
        csp = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "img-src 'self' data: https://fastapi.tiangolo.com; "
            "font-src 'self' data: https://cdn.jsdelivr.net; "
            "connect-src 'self'; object-src 'none'; base-uri 'self'; "
            "form-action 'self'; frame-ancestors 'none'"
        )
    response.headers.setdefault("Content-Security-Policy", csp)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


# ---------------------------------------------------------------------------
# Rate limiting - per-IP sliding window, 60 requests / minute.
# ---------------------------------------------------------------------------

_RATE_LIMIT = 60  # max requests per window
_RATE_WINDOW = 60.0  # window size in seconds
_RATE_LOG_MAX_CLIENTS = 1024  # sweep threshold for stale per-IP entries
_rate_log: dict[str, collections.deque[float]] = {}


@app.middleware("http")
async def _rate_limit_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Enforce a per-IP rate limit on API endpoints.

    Loopback clients are exempt - the threat model targets remote access.
    """
    path = request.url.path
    if not path.startswith("/api/"):
        return await call_next(request)

    client_ip = request.client.host if request.client else "unknown"
    # Rate limit only applies when the server is exposed to the network.
    # On localhost-only binding, brute-force from remote IPs is impossible.
    if not _exposed or client_ip in _LOOPBACK:
        return await call_next(request)
    now = time.monotonic()

    # Global sweep: without it, one-shot clients (a new IP per request)
    # leave their deque behind forever - only returning IPs self-cleaned.
    if len(_rate_log) > _RATE_LOG_MAX_CLIENTS:
        stale = [
            ip
            for ip, stamps in _rate_log.items()
            if not stamps or stamps[-1] < now - _RATE_WINDOW
        ]
        for ip in stale:
            del _rate_log[ip]

    timestamps = _rate_log.setdefault(client_ip, collections.deque())

    # Evict entries outside the sliding window.
    while timestamps and timestamps[0] < now - _RATE_WINDOW:
        timestamps.popleft()

    if len(timestamps) >= _RATE_LIMIT:
        return JSONResponse(
            status_code=429,
            content={"detail": "Rate limit exceeded. Try again later."},
        )

    timestamps.append(now)
    return await call_next(request)


# ---------------------------------------------------------------------------
# API-key auth - auto-generated, stored in user-config, localhost exempt.
# ---------------------------------------------------------------------------

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
_LOOPBACK_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", re.I)
_PUBLIC_API_PATHS = frozenset({"/api/docs", "/api/openapi.json", "/api/auth/login"})
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Populated by configure() from user-config or freshly generated.
_api_key: str = ""
_bootstrap_session_salt: bytes | None = None

# True when the server is bound to a non-loopback address (0.0.0.0, LAN IP, ...).
# When exposed, the auth middleware NEVER skips auth even if no key is set
# it will reject all non-localhost requests with 401.
_exposed: bool = False


def _get_session_salt() -> bytes:
    """Return a per-installation random salt, creating it if needed.

    Stored as ``session.salt`` (32 bytes, hex-encoded on disk) inside the
    M4B data directory resolved by ``money4band.core.paths.get_m4b_data_dir``.
    This ensures session tokens are unique per M4B installation.
    """
    if _bootstrap_session_salt is not None:
        return _bootstrap_session_salt

    from money4band.core.paths import get_m4b_data_dir

    salt_path = str(get_m4b_data_dir() / "session.salt")
    try:
        with open(salt_path, "rb") as f:
            return bytes.fromhex(f.read().decode().strip())
    except (OSError, ValueError):
        pass
    salt = os.urandom(32)
    os.makedirs(os.path.dirname(salt_path), exist_ok=True)
    fd = os.open(salt_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, salt.hex().encode())
    finally:
        os.close(fd)
    return salt


def _derive_session_token(api_key: str) -> str:
    """Derive a one-way session token from the API key.

    Uses a per-installation random salt so tokens are not predictable
    across installations.  Includes an epoch-hour component so tokens
    roll every 24 hours even if the cookie ``max_age`` is bypassed.
    """
    salt = _get_session_salt()
    epoch_day = str(int(time.time()) // 86400)
    payload = f"{api_key}:{epoch_day}".encode()
    return hmac.new(salt, payload, hashlib.sha256).hexdigest()


def _derive_session_token_previous(api_key: str) -> str:
    """Derive session token for the *previous* epoch-day (grace window)."""
    salt = _get_session_salt()
    epoch_day = str(int(time.time()) // 86400 - 1)
    payload = f"{api_key}:{epoch_day}".encode()
    return hmac.new(salt, payload, hashlib.sha256).hexdigest()


def is_exposed() -> bool:
    """Return True when the server is bound to a non-loopback address."""
    return _exposed


@app.middleware("http")
async def _auth_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Require ``Authorization: Bearer <key>`` for non-localhost API calls."""
    path = request.url.path

    if not path.startswith("/api/"):
        return await call_next(request)

    local = not _exposed and is_direct_loopback(request, _LOOPBACK)
    host = request.headers.get("host", "")
    if local and not _LOOPBACK_HOST.fullmatch(host):
        return JSONResponse(status_code=400, content={"detail": "Invalid local Host"})

    # Cross-origin browser requests must not use a local or cookie session
    # to change the stack. Non-browser callers can omit Origin.
    origin = request.headers.get("origin")
    if (
        origin is not None
        and request.method not in _SAFE_METHODS
        and origin.lower() != f"{request.url.scheme}://{host}".lower()
    ):
        return JSONResponse(status_code=403, content={"detail": "Origin not allowed"})

    if local:
        request.state.installation_access = True
    if path in _PUBLIC_API_PATHS or local:
        return await call_next(request)

    if not _api_key:
        return JSONResponse(status_code=401, content={"detail": "API key required"})

    # All callers must supply a valid token (header or cookie).
    auth = request.headers.get("authorization", "")
    if hmac.compare_digest(auth, f"Bearer {_api_key}"):
        request.state.installation_access = True
        return await call_next(request)

    cookie_token = request.cookies.get("m4b_token", "")
    expected_session = _derive_session_token(_api_key)
    if hmac.compare_digest(cookie_token, expected_session):
        request.state.installation_access = True
        return await call_next(request)
    # Grace window: accept tokens from the previous epoch-day so users
    # aren't force-logged-out at the exact day boundary.
    expected_prev = _derive_session_token_previous(_api_key)
    if hmac.compare_digest(cookie_token, expected_prev):
        request.state.installation_access = True
        return await call_next(request)

    return JSONResponse(status_code=401, content={"detail": "Unauthorized"})


# ---------------------------------------------------------------------------
# Cookie-based auth for the web frontend
# ---------------------------------------------------------------------------


class _LoginPayload(BaseModel):
    token: str


@app.post("/api/auth/login", tags=["auth"])
async def login(payload: _LoginPayload, request: Request) -> JSONResponse:
    """Validate the API key and set an ``m4b_token`` session cookie."""
    if not _api_key or not hmac.compare_digest(payload.token, _api_key):
        return JSONResponse(status_code=401, content={"detail": "Invalid API key"})
    response = JSONResponse(content={"status": "ok"})
    response.set_cookie(
        key="m4b_token",
        value=_derive_session_token(_api_key),
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        max_age=86400,
        path="/",
    )
    return response


@app.post("/api/auth/logout", tags=["auth"])
async def logout() -> JSONResponse:
    """Clear the ``m4b_token`` session cookie."""
    response = JSONResponse(content={"status": "ok"})
    response.delete_cookie(key="m4b_token", path="/")
    return response


# Register modular API routers
app.include_router(stack_router)
app.include_router(setup_router)
app.include_router(import_router)
app.include_router(config_router)
app.include_router(apps_router)
app.include_router(system_router)
app.include_router(monitor_router)
app.include_router(backups_router)
app.include_router(profiles_router)
app.include_router(earnings_router)
app.include_router(ip_router)
app.include_router(notifications_router)
app.include_router(update_router)
app.include_router(security_router)
app.include_router(catalog_router)

# Config directory - set at startup via configure()
_config_dir: str = ""
_ALLOWED_ACTIONS = {"start", "stop", "restart"}


def configure(
    config_dir: str,
    base_dir: str | None = None,
    *,
    user_file: str = "user-config.json",
    m4b_file: str = "m4b-config.json",
) -> None:
    """Set config directory for the dashboard API and all routers."""
    global _config_dir, _api_key, _bootstrap_session_salt
    _config_dir = config_dir
    if base_dir is None:
        base_dir = str(install_dir())
    configure_paths(
        config_dir=config_dir, base_dir=base_dir, user_file=user_file, m4b_file=m4b_file
    )

    # Load API key from user-config if present (do NOT generate here).
    user_cfg_path = get_paths().user_config
    _bootstrap_session_salt = None if Path(user_cfg_path).is_file() else os.urandom(32)
    try:
        from money4band.core.loader import load_json_config

        cfg = load_json_config(user_cfg_path)
        _api_key = cfg.get("m4b_dashboard", {}).get("api_key", "")
    except Exception:  # noqa: BLE001
        _api_key = ""


def ensure_api_key(config_dir: str) -> str:
    """Generate and persist an API key if one doesn't exist yet.

    Delegates to ``dashboard_setup.ensure_api_key_on_disk`` and syncs
    the module-level ``_api_key`` used by the auth middleware.
    """
    global _api_key
    if _api_key:
        return _api_key

    from money4band.dashboard.setup import ensure_api_key_on_disk

    key = ensure_api_key_on_disk(
        config_dir, user_file=os.path.abspath(get_paths().user_config)
    )
    _api_key = key
    return key


def regenerate_api_key(config_dir: str) -> str:
    """Force-regenerate the API key and update the auth middleware."""
    global _api_key
    from money4band.dashboard.setup import regenerate_api_key_on_disk

    key = regenerate_api_key_on_disk(
        config_dir, user_file=os.path.abspath(get_paths().user_config)
    )
    if key:
        _api_key = key
    return key


def _run_docker_sync(*args: str) -> subprocess.CompletedProcess[str]:
    """Run a docker command and return the result (blocking)."""
    cmd = ["docker"] + list(args)
    return subprocess.run(  # noqa: S603
        cmd, capture_output=True, encoding="utf-8", timeout=30
    )


async def _run_docker(*args: str) -> subprocess.CompletedProcess[str]:
    """Run a docker command off the event loop."""
    import asyncio

    return await asyncio.to_thread(_run_docker_sync, *args)


_PROJECT_LABEL = "com.docker.compose.project"
_CONTAINER_FORMAT = (
    "{{.ID}}\t{{.Names}}\t{{.Status}}\t{{.State}}\t{{.Ports}}\t"
    '{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.service"}}\t'
    '{{.Label "com.docker.compose.project.working_dir"}}'
)


def _compose_projects(paths: ConfigPaths) -> dict[str, Path]:
    base = Path(paths.base_dir or install_dir()).resolve()
    project = get_compose_project_name(str(base / ".env"))
    if not project and Path(paths.m4b_config).is_file():
        try:
            project = load_m4b_config().get("project", {}).get("compose_project_name")
        except (OSError, ValueError):
            logger.warning("Could not read the configured Compose project name")
    if not isinstance(project, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]*", project
    ):
        project = "money4band"
    projects = {project: base}
    try:
        instances = local_proxy_directories(base / "m4b_proxy_instances")
    except UnsafeDeploymentPathError:
        return projects
    for instance in instances:
        if not (instance / "docker-compose.yaml").is_file():
            continue
        name = get_compose_project_name(str(instance / ".env"))
        if name:
            projects.setdefault(name, instance)
    return projects


_CONTAINER_QUERY = (
    "ps",
    "-a",
    "--no-trunc",
    "--filter",
    f"label={_PROJECT_LABEL}",
    "--format",
    _CONTAINER_FORMAT,
)


async def _scoped_containers(
    projects: dict[str, Path],
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, str]], bool]:
    result = await _run_docker(*_CONTAINER_QUERY)
    containers, ownership_unverified = _parse_scoped_containers(result, projects)
    return result, containers, ownership_unverified


def _working_dir_matches(label: str, directory: Path) -> bool:
    working_dir = Path(label)
    if not working_dir.is_absolute():
        return False
    try:
        return working_dir.resolve(strict=True) == directory
    except (OSError, RuntimeError, ValueError):
        return False


def _parse_scoped_containers(
    result: subprocess.CompletedProcess[str], projects: dict[str, Path]
) -> tuple[list[dict[str, str]], bool]:
    containers: list[dict[str, str]] = []
    ownership_unverified = False
    if result.returncode:
        return containers, ownership_unverified

    for line in result.stdout.splitlines():
        items = line.split("\t")
        if len(items) != 8:
            continue
        container_id, name, status, state, ports, project, service, work_dir = items
        if project not in projects or not re.fullmatch(r"[a-f0-9]{64}", container_id):
            continue
        if not _working_dir_matches(work_dir, projects[project]):
            ownership_unverified = True
            continue
        containers.append(
            {
                "id": container_id,
                "name": name,
                "status": status,
                "state": state,
                "ports": ports,
                "project": project,
                "service": service,
            }
        )

    main, *instances = projects
    routes = {project: f"Proxy {i}" for i, project in enumerate(instances, start=1)}
    main_uses_proxy = any(
        item["project"] == main and item["service"] == "proxy" for item in containers
    )
    routes[main] = f"Proxy {len(instances) + 1}" if main_uses_proxy else "Direct"
    for item in containers:
        item["route"] = routes[item["project"]]
    return containers, ownership_unverified


@app.get("/api/status")
async def get_status(request: Request) -> dict[str, Any]:
    """Return status of the configured Money4Band projects."""
    status: dict[str, Any] = {
        "dashboard_access": "network" if is_exposed() else "local",
        "capabilities": {"portable_backups": can_manage_installation(request)},
        "containers": [],
    }
    try:
        result, containers, ownership_unverified = await _scoped_containers(
            _compose_projects(get_paths())
        )
    except (OSError, subprocess.SubprocessError):
        return {
            **status,
            "docker_available": False,
            "error": "Docker is not reachable",
        }

    if result.returncode != 0:
        logger.error("docker ps failed: %s", result.stderr.strip())
        return {
            **status,
            "docker_available": True,
            "error": "Failed to list containers",
        }

    status.update(docker_available=True, containers=containers)
    status["capabilities"]["remove_stack"] = True
    if ownership_unverified:
        status["ownership_unverified"] = True
        status["warnings"] = [
            "Docker reported a matching project, but Money4Band could not verify "
            "that all its containers belong to this installation. "
            "Containers with unverified ownership are hidden."
        ]
    return status


@app.get("/api/health")
async def get_health() -> list[dict[str, Any]]:
    """Return health status for all M4B containers via docker inspect."""
    _, containers, _ = await _scoped_containers(_compose_projects(get_paths()))
    if not containers:
        return []

    ids = [container["id"] for container in containers]
    inspect_result = await _run_docker(
        "inspect",
        "--format",
        '{"name":"{{.Name}}","running":{{.State.Running}},'
        '"health":"{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",'
        '"restarts":{{.RestartCount}}}',
        *ids,
    )
    if inspect_result.returncode != 0:
        return []

    statuses: list[dict[str, Any]] = []
    for line in inspect_result.stdout.strip().splitlines():
        try:
            data = json.loads(line)
            data["name"] = data["name"].lstrip("/")
            statuses.append(data)
        except json.JSONDecodeError:
            continue
    return statuses


@app.get("/api/stats")
async def get_stats() -> list[dict[str, Any]]:
    """Return CPU and memory stats for running M4B containers."""
    _, containers, _ = await _scoped_containers(_compose_projects(get_paths()))
    ids = [item["id"] for item in containers if item["state"] == "running"]
    if not ids:
        return []
    result = await _run_docker(
        "stats",
        "--no-stream",
        "--format",
        "{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}",
        *ids,
    )
    stats: list[dict[str, Any]] = []
    if result.returncode != 0:
        return stats

    for line in result.stdout.strip().splitlines():
        parts = line.split("\t")
        if len(parts) >= 4:
            stats.append(
                {
                    "name": parts[0],
                    "cpu_percent": parts[1],
                    "mem_usage": parts[2],
                    "mem_percent": parts[3],
                }
            )
    return stats


@app.post("/api/action/{container}/{action}")
def container_action(container: str, action: str) -> dict[str, str]:
    """Start, stop, or restart a specific container."""
    if action not in _ALLOWED_ACTIONS:
        raise HTTPException(status_code=400, detail=f"Invalid action '{action}'")

    if not re.fullmatch(r"[a-zA-Z0-9._-]+", container):
        raise HTTPException(status_code=400, detail="Invalid container name")

    with config_write_lock(get_paths().user_config):
        return _container_action(container, action)


def _container_action(container: str, action: str) -> dict[str, str]:
    paths = get_paths()
    projects = _compose_projects(paths)
    try:
        result = _run_docker_sync(*_CONTAINER_QUERY)
        containers, _ = _parse_scoped_containers(result, projects)
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(status_code=503, detail="Docker is not reachable") from exc
    if result.returncode:
        logger.error("docker ps failed: %s", result.stderr.strip())
        raise HTTPException(status_code=503, detail="Failed to list containers")
    target = next(
        (item for item in containers if container in (item["id"], item["name"])), None
    )
    if target is None:
        raise HTTPException(status_code=404, detail="Money4Band container not found")

    if action in {"start", "restart"}:
        from money4band.api._deps import load_app_config
        from money4band.docker.start import check_saved_proxy_stacks
        from money4band.network.proxy_policy import saved_service_archive_disabled

        try:
            if saved_service_archive_disabled(target["service"], load_app_config()):
                raise ProxyPolicyError(
                    f"{target['service']} is archived. Enable the archive before "
                    "starting it."
                )
            check_saved_proxy_stacks(
                paths.app_config,
                paths.user_config,
                base_dir=paths.base_dir or str(install_dir()),
            )
            uses_proxy = target["route"] != "Direct"
            project_dir = projects[target["project"]]
            if project_dir != next(iter(projects.values())):
                stored = load_user_config().get("proxies", {}).get("instance_projects")
                if stored is not None and project_dir.name not in stored:
                    raise ProxyPolicyError(
                        "This proxy instance is no longer assigned in the configuration."
                    )
            compose = project_dir / "docker-compose.yaml"
            if uses_proxy or compose.is_file():
                with compose.open(encoding="utf-8") as file:
                    document = yaml.safe_load(file)
                if not isinstance(document, dict) or not isinstance(
                    services := document.get("services"), dict
                ):
                    raise ValueError("Invalid Compose services")
                if uses_proxy != ("proxy" in services):
                    raise ProxyPolicyError(
                        "The saved connection differs from this container. "
                        "Start the stack to apply the current configuration."
                    )
                if uses_proxy and target["service"] not in services:
                    raise ProxyPolicyError(
                        f"{target['service']} is absent from the saved proxy stack. "
                        "Start the stack to apply the current configuration."
                    )
        except ProxyPolicyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (OSError, ValueError, yaml.YAMLError) as exc:
            logger.warning("Could not check the saved proxy stack", exc_info=True)
            raise HTTPException(
                status_code=409,
                detail="Could not verify the saved stack. Check the configuration before starting.",
            ) from exc

    result = _run_docker_sync(action, target["id"])
    if result.returncode != 0:
        logger.error(
            "Docker %s %s failed: %s", action, container, result.stderr.strip()
        )
        raise HTTPException(
            status_code=500, detail=f"Failed to {action} container '{container}'"
        )

    return {"status": "ok", "action": action, "container": container}


@app.get("/api/events")
async def event_stream() -> StreamingResponse:
    """SSE endpoint for live container status updates."""

    async def generate():
        while True:
            try:
                _, containers, _ = await _scoped_containers(
                    _compose_projects(get_paths())
                )
            except (OSError, subprocess.SubprocessError):
                containers = []
            data = [
                {"name": item["name"], "state": item["state"]} for item in containers
            ]

            yield f"data: {json.dumps(data)}\n\n"
            await asyncio.sleep(5)

    return StreamingResponse(generate(), media_type="text/event-stream")


def _mount_frontend() -> None:
    """Mount the static web dashboard at ``/``."""
    from money4band.resources import get_path

    www_dir = get_path("www")
    assets_dir = get_path("assets")

    if assets_dir.is_dir():
        app.mount("/.images", StaticFiles(directory=str(assets_dir)), name="assets")
    if www_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(www_dir), html=True), name="frontend")


def find_dashboard_port(preferred: int = 8088, *, host: str = "127.0.0.1") -> int:
    """Return the first port available on the requested dashboard address."""
    from money4band.network.networker import find_next_available_port

    return find_next_available_port(preferred, bind_host=host)


def start_server(
    host: str = "127.0.0.1",
    port: int = 8088,
) -> None:
    """Start the dashboard API server.

    Parameters
    ----------
    host:
        Bind address.  Defaults to ``127.0.0.1`` (localhost only).
        Pass ``0.0.0.0`` to expose on all interfaces (LAN / VPS).
    port:
        Preferred port.  If the port is occupied an alternative is
        chosen automatically and a warning is logged.
    """
    import uvicorn

    # Stack lifecycle resolves docker-compose.yaml, .env and
    # m4b_proxy_instances relative to cwd. Anchor cwd at the install root.
    from money4band.core.paths import install_dir

    os.chdir(str(install_dir()))

    global _exposed
    _exposed = host not in ("127.0.0.1", "::1", "localhost")

    if not get_paths().user_config:
        configure(_config_dir)
    _mount_frontend()

    # Always verify port availability.
    resolved = find_dashboard_port(port, host=host)
    if resolved != port:
        logger.warning("Port %d in use - falling back to %d", port, resolved)
    port = resolved

    # Generate / load API key for remote access.
    key = ensure_api_key(_config_dir)

    if _exposed and not key:
        logger.warning(
            "Server is exposed on %s but no API key is configured - "
            "generating one automatically.",
            host,
        )
        key = regenerate_api_key(_config_dir)

    logger.info("Starting M4B Dashboard API on %s:%d", host, port)
    uvicorn.run(app, host=host, port=port, log_level="info")
