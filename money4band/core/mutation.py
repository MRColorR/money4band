"""Serialize normal Money4Band mutations for a single config across processes."""

from __future__ import annotations

import errno
import sys
from _thread import RLock
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, local

MESSAGE = "Another Money4Band operation is changing this installation. Wait for it to finish, then retry."
_registry_lock = Lock()
_process_locks: dict[Path, RLock] = {}
_held = local()


class InstallationBusyError(OSError):
    """The installation is being changed in another process."""


def _lock_file(file_descriptor: int) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(file_descriptor, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
            raise
        raise InstallationBusyError(MESSAGE) from exc


@contextmanager
def installation_mutation(user_config_path: str | Path) -> Iterator[None]:
    """Take a per-config lock until this thread's outermost mutation finishes."""
    path = Path(user_config_path).resolve()
    marker = path.with_name(f".{path.name}.m4b-lock")
    with _registry_lock:
        if marker not in _process_locks:
            _process_locks[marker] = RLock()
        thread_lock = _process_locks[marker]

    with thread_lock:
        held: set[Path] = getattr(_held, "paths", set())
        if marker in held:
            yield
            return
        marker.parent.mkdir(parents=True, exist_ok=True)
        # Keep the empty marker so every process locks the same inode.
        # Closing the descriptor releases the native lock, including on exit.
        with marker.open("a+b") as lock:
            _lock_file(lock.fileno())
            held.add(marker)
            _held.paths = held
            try:
                yield
            finally:
                held.remove(marker)
