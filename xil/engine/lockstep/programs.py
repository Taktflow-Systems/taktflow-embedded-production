# SPDX-License-Identifier: Apache-2.0
"""One program per node: its options, its folder, its process and the CPU the world runs on."""

from __future__ import annotations

import contextlib
import ctypes as ct
import hashlib
import os
import socket
import subprocess
import tempfile
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from xil.contract import NodeSpec

_OPTIONS = {"program", "env", "udp"}
ECUS_DEFAULT = Path(__file__).resolve().parents[3] / "build" / "xil"
_ADDR_NO_RANDOMIZE = 0x0040000


@lru_cache(maxsize=64)
def program_hash(path: str, mtime_ns: int) -> str:
    """SHA-256 of a program file; the time stamp keeps the cache honest."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Program:
    """A node's program. It is started under the shim and may be started again with the same folder."""

    def __init__(self, spec: NodeSpec, folder: Path, ecus: Path):
        unknown = sorted(set(spec.options) - _OPTIONS)
        if unknown:
            raise ValueError(f"node {spec.name}: unknown option(s) {unknown}")
        self.name = spec.name
        self.path = _program(spec, folder, ecus)
        self.env = {str(k): str(v) for k, v in dict(spec.options.get("env") or {}).items()}
        self.udp = tuple(int(port) for port in spec.options.get("udp") or ())
        self.process: subprocess.Popen | None = None

    def spawn(self, folder: Path, shim_env: Mapping[str, str]) -> int:
        """Start the process; returns the kernel's end of its connection, which the caller owns."""
        mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        folder.mkdir(exist_ok=True)
        env = {"PATH": os.defpath, **self.env, **shim_env, "XIL_DIR": str(folder), "XIL_FD": str(theirs.fileno()),
               "XIL_PARENT": str(os.getpid())}
        with theirs, open(folder.parent / f"{self.name}.log", "ab") as log:
            self.process = subprocess.Popen([str(self.path)], env=env, cwd=folder, stdin=subprocess.DEVNULL,
                                            stdout=log, stderr=log, pass_fds=[theirs.fileno()],
                                            start_new_session=True)
        return mine.detach()

    def stop(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            self.process = None

    def ended(self) -> int:
        """Exit code of a program that closed its connection."""
        process, self.process = self.process, None
        try:
            return process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            return process.wait()


def _program(spec: NodeSpec, folder: Path, ecus: Path) -> Path:
    named: Any = spec.options.get("program")
    if not isinstance(named, str):
        raise ValueError(f"node {spec.name}: option 'program' must be a path")
    path = (folder / named.replace("{ecus}", str(ecus.resolve()))).resolve()
    if path.is_dir():
        path = path / f"{path.name}_posix"
    if not path.is_file():
        raise ValueError(f"node {spec.name}: there is no program {path}")
    return path


@contextlib.contextmanager
def pinned(cpu: int):
    """This thread, and every program it starts meanwhile, runs on the world's one CPU."""
    before = os.sched_getaffinity(0)
    os.sched_setaffinity(0, {cpu})
    try:
        yield
    finally:
        os.sched_setaffinity(0, before)


@contextlib.contextmanager
def fixed_addresses():
    """Programs started meanwhile are loaded at the same addresses every time, where the host allows it."""
    personality = ct.CDLL(None).personality
    kept = personality(0xFFFFFFFF)
    personality(kept | _ADDR_NO_RANDOMIZE)
    try:
        yield
    finally:
        personality(kept)


def _preference(cpu: int) -> tuple[bool, bool, int]:
    """One thread of every core before a second one, and CPU 0, which serves interrupts, last."""
    try:
        siblings = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()
        second = cpu != int(siblings.replace("-", ",").split(",")[0])
    except (OSError, ValueError):
        second = False
    return cpu == 0, second, cpu


def claim_cpu(wanted: int | None) -> tuple[int, int | None]:
    """The CPU for one world, and the lock that keeps other worlds off it while it is open."""
    import fcntl

    allowed = sorted(os.sched_getaffinity(0), key=_preference)
    if wanted is not None and wanted not in allowed:
        raise ValueError(f"option 'cpu': {wanted} is not one of the allowed CPUs {allowed}")
    folder = Path(tempfile.gettempdir()) / f"xil-lockstep-cpus-{os.getuid()}"
    folder.mkdir(exist_ok=True)
    for cpu in [wanted] if wanted is not None else allowed:
        lock = os.open(folder / str(cpu), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return cpu, lock
        except BlockingIOError:
            os.close(lock)
    return (wanted if wanted is not None else allowed[os.getpid() % len(allowed)]), None
