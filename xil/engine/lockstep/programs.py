# SPDX-License-Identifier: Apache-2.0
"""One program per node: its options, its folder, its process and the CPU the world runs on."""

from __future__ import annotations

import contextlib
import ctypes as ct
import hashlib
import os
import queue
import socket
import subprocess
import tempfile
import threading
from collections.abc import Callable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from xil.contract import NodeSpec

_OPTIONS = {"program", "env", "udp", "restart_env"}
ECUS_DEFAULT = Path(__file__).resolve().parents[3] / "build" / "xil"
_ADDR_NO_RANDOMIZE = 0x0040000
_STACK_BLOCK = 32768  # environment and program path are padded to this, so that stack addresses do not move
_spawners: dict[int, queue.SimpleQueue] = {}
_spawners_lock = threading.Lock()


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
        # reset cause -> environment the program is started with after such a reset
        self.restart_env = {str(cause): {str(k): str(v) for k, v in dict(env).items()}
                            for cause, env in dict(spec.options.get("restart_env") or {}).items()}

    def spawn(self, folder: Path, log_path: Path, shim_env: Mapping[str, str],
              edges: int | None = None) -> tuple[int, subprocess.Popen]:
        """Start the process; returns the kernel's end of its connection, which the caller owns, and the process."""
        mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        folder.mkdir(exist_ok=True)
        # numbers of fixed width, so that the size of the environment does not depend on them
        env = {"PATH": os.defpath, **self.env, **shim_env, "XIL_DIR": str(folder), "XIL_FD": f"{theirs.fileno():06d}",
               "XIL_PARENT": f"{os.getpid():010d}"}
        kept = [theirs.fileno()]
        if edges is not None:
            env["XIL_EDGE_FD"] = f"{edges:06d}"
            kept.append(edges)
        used = sum(len(os.fsencode(k)) + len(os.fsencode(v)) + 2 for k, v in env.items())
        used += 2 * (len(os.fsencode(self.path)) + 1) + len("XIL_PAD=") + 1
        env["XIL_PAD"] = "x" * (-used % _STACK_BLOCK)
        with theirs, open(log_path, "ab") as log:
            process = _from_the_spawner(lambda: subprocess.Popen(
                [str(self.path)], env=env, cwd=folder, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                pass_fds=kept, start_new_session=True))
        return mine.detach(), process


def _serve(jobs: queue.SimpleQueue) -> None:
    while True:
        job, done = jobs.get()
        try:
            done.put((job(), None))
        except BaseException as exc:
            done.put((None, exc))


def _from_the_spawner(job: Callable[[], subprocess.Popen]) -> subprocess.Popen:
    """Start a program from a thread that lives as long as this process: a program ends with the thread it came from."""
    with _spawners_lock:
        jobs = _spawners.get(os.getpid())
        if jobs is None:
            jobs = _spawners[os.getpid()] = queue.SimpleQueue()
            threading.Thread(target=_serve, args=(jobs,), daemon=True, name="xil-spawner").start()
    cpus, personality = os.sched_getaffinity(0), ct.CDLL(None).personality
    persona = personality(0xFFFFFFFF)

    def as_the_caller() -> subprocess.Popen:
        os.sched_setaffinity(0, cpus)
        personality(persona)
        return job()

    done: queue.SimpleQueue = queue.SimpleQueue()
    jobs.put((as_the_caller, done))
    process, error = done.get()
    if error is not None:
        raise error
    return process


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
