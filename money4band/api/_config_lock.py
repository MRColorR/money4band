"""Translate install lock failures into HTTP responses for guarded mutations."""

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException

from money4band.core.mutation import InstallationBusyError, installation_mutation


@contextmanager
def config_write_lock(user_config_path: str) -> Iterator[None]:
    try:
        with installation_mutation(user_config_path):
            yield
    except InstallationBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
