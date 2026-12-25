# SPDX-License-Identifier: Apache-2.0
"""State files that a reader never sees half written, and the lock that gives a state folder one campaign."""

from __future__ import annotations

import json
import os
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class Locked(RuntimeError):
    """Another live process holds the lock."""


def write_text(path: Path, text: str) -> None:
    # A name of its own: two writers must not take each other's temporary file.
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    temporary.write_text(text, encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            # Windows refuses while a reader has the target open.
            if attempt == 19:
                raise
            time.sleep(0.05)


def write_json(path: Path, data: Any) -> None:
    write_text(path, json.dumps(data, indent=1) + "\n")


def process_started(pid: int) -> str | None:
    """A mark of when the process started, or None when it does not run. A reused number has another mark."""
    if os.name == "nt":
        return _windows_started(pid)
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        if Path("/proc/self/stat").exists():
            return None
        try:  # no /proc: only whether the number is in use
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass
        return "unknown"
    fields = stat.rsplit(")", 1)[1].split()
    return None if fields[0] in ("Z", "X") else f"{boot}:{fields[19]}"


def _windows_started(pid: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return "unknown" if ctypes.get_last_error() == 5 else None  # 5: access denied, so it exists
    try:
        code = wintypes.DWORD()
        times = [wintypes.FILETIME() for _ in range(4)]
        alive = kernel.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code)) and code.value == 259
        if not alive or not kernel.GetProcessTimes(wintypes.HANDLE(handle), *map(ctypes.byref, times)):
            return None
        return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


@contextmanager
def _guarded(path: Path) -> Iterator[None]:
    """Held only while the lock file is read and replaced; the system drops it when a process dies."""
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
            yield


def acquire(folder: Path) -> Path:
    """Write folder/lock.json with this process. A lock of a dead process is replaced."""
    path = folder / "lock.json"
    with _guarded(folder / "lock.guard"):
        try:
            owner = json.loads(path.read_text(encoding="utf-8"))
            pid, started = int(owner["pid"]), str(owner["started"])
        except (OSError, ValueError, KeyError, TypeError):
            pid, started = 0, ""
        if pid > 0:
            now = process_started(pid)
            if now is not None and (now == started or now == "unknown"):
                raise Locked(f"{folder} is used by the campaign of process {pid}; stop it or take another folder")
        write_json(path, {"pid": os.getpid(), "started": process_started(os.getpid())})
    return path
