"""Container monitoring API - health, stats, restart-loop detection."""

from __future__ import annotations

import json
import subprocess
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from money4band.api._deps import ConfigPaths, get_paths
from money4band.api.schemas import ContainerHealth, RestartLoop
from money4band.docker.monitor import HealthStatus, check_container_health

router = APIRouter(prefix="/api/monitor", tags=["monitor"])
_UNAVAILABLE = "Docker container monitoring is unavailable."
_HEALTH_FORMAT = (
    '{"Id":{{json .Id}},"State":{{json .State}},'
    '"Config":{"Image":{{json .Config.Image}}},"RestartCount":{{json .RestartCount}}}'
)


async def _scoped_health(
    paths: ConfigPaths, project: str | None = None
) -> list[HealthStatus]:
    from money4band.api.server import _compose_projects, _run_docker, _scoped_containers

    try:
        projects = _compose_projects(paths)
        if project is not None:
            if project not in projects:
                return []
            projects = {project: projects[project]}
        listed, containers, ownership_unverified = await _scoped_containers(projects)
        if listed.returncode or (ownership_unverified and not containers):
            raise HTTPException(503, _UNAVAILABLE)
        names = {
            container["id"]: container["name"]
            for container in containers
            if container["state"] in {"running", "paused", "restarting"}
        }
        if not names:
            return []
        inspected = await _run_docker(
            "inspect", "--type", "container", "--format", _HEALTH_FORMAT, *names
        )
        if inspected.returncode:
            raise HTTPException(503, _UNAVAILABLE)
        details = {
            entry["Id"]: entry
            for entry in (json.loads(line) for line in inspected.stdout.splitlines())
        }
        if not names.keys() <= details.keys():
            raise HTTPException(503, _UNAVAILABLE)
        return [
            check_container_health(name, info=details[container_id])
            for container_id, name in names.items()
        ]
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        TypeError,
        KeyError,
    ) as exc:
        raise HTTPException(503, _UNAVAILABLE) from exc


@router.get("/health", response_model=list[ContainerHealth])
async def stack_health(
    project: str | None = Query(None, description="Docker Compose project filter"),
    paths: ConfigPaths = Depends(get_paths),
) -> list[dict[str, Any]]:
    """Return rich health status for all stack containers."""
    statuses = await _scoped_health(paths, project)
    return [
        {
            "name": s.name,
            "running": s.running,
            "health": s.health,
            "restart_count": s.restart_count,
            "last_started": s.last_started,
            "last_error": s.last_error,
            "image": s.image,
        }
        for s in statuses
    ]


@router.get("/restart-loops", response_model=list[RestartLoop])
async def restart_loops(
    threshold: int = Query(5, ge=1, description="Restart count threshold"),
    paths: ConfigPaths = Depends(get_paths),
) -> list[dict[str, Any]]:
    """Detect containers stuck in restart loops."""
    statuses = await _scoped_health(paths)
    loops: list[dict[str, Any]] = []
    for s in statuses:
        if s.restart_count >= threshold:
            loops.append(
                {
                    "name": s.name,
                    "restart_count": s.restart_count,
                    "last_error": s.last_error,
                    "image": s.image,
                }
            )
    return loops
