# SPDX-License-Identifier: Apache-2.0
"""Processes of a world and the ways to read their values: process memory or XCP."""

from __future__ import annotations

import contextlib
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from xil.contract import Probe
from xil.engine.realtime import elf, winjob, xcp

REPO = Path(__file__).resolve().parents[3]
_LAUNCH = Path(__file__).with_name("launch.py")
CAN_FREEZE = hasattr(signal, "SIGSTOP")


def ecus_folder() -> Path:
    return Path(os.environ.get("XIL_ECUS") or REPO / "build" / "xil")


def expand(text: str) -> str:
    return str(text).replace("{ecus}", str(ecus_folder()))


def find_program(text: str, folder: Path) -> str:
    """A command name, a path relative to the world file, or {ecus}/<ecu> in either folder layout."""
    path = Path(expand(text))
    if len(path.parts) == 1 and shutil.which(str(path)):
        return shutil.which(str(path))
    path = folder / path
    built = path / f"{path.name}_posix"
    for candidate in (path, built):
        if candidate.is_file():
            return str(candidate.resolve())
    raise FileNotFoundError(f"program {text!r} not found: looked for {path} and {built}")


_SPAWNERS: dict[int, queue.Queue] = {}
_SPAWNERS_LOCK = threading.Lock()


def _spawn_forever(jobs: queue.Queue) -> None:
    while True:
        done, command, options = jobs.get()
        try:
            done.set_result(subprocess.Popen(command, **options))
        except BaseException as exc:  # noqa: BLE001 - the caller gets it
            done.set_exception(exc)


def _spawn(command: Sequence[str], **options: Any) -> subprocess.Popen:
    """Start from one thread that lives as long as this process: Linux ties the death signal to the starting thread."""
    if not sys.platform.startswith("linux"):
        return subprocess.Popen(command, **options)
    with _SPAWNERS_LOCK:
        jobs = _SPAWNERS.get(os.getpid())  # by process: a forked child has no thread of its parent
        if jobs is None:
            jobs = _SPAWNERS[os.getpid()] = queue.Queue()
            threading.Thread(target=_spawn_forever, args=(jobs,), daemon=True, name="xil-spawner").start()
    done: Future = Future()
    jobs.put((done, command, options))
    return done.result()


def can_isolate(folder: Path) -> bool:
    """Whether this user may give a process its own /tmp."""
    if not sys.platform.startswith("linux"):
        return False
    done = subprocess.run([sys.executable, "-I", str(_LAUNCH), str(folder), "--check"],
                          capture_output=True, timeout=20)
    return done.returncode == 0


class Program:
    """A process the engine owns, with a private working folder and, when allowed, a private /tmp."""

    def __init__(self, name: str, command: Sequence[str], env: Mapping[str, str], folder: Path, isolate: bool,
                 restart_env: Mapping[str, Mapping[str, str]] | None = None):
        self.name, self.command, self.folder, self.isolate = name, list(command), folder, isolate
        self.restart_env = dict(restart_env or {})  # reset cause -> environment
        self.reset_env: dict[str, str] = {}  # of the reset the next start follows
        self.env = {**os.environ, **env}
        self.env.pop("TERM", None)
        self.process: subprocess.Popen | None = None
        self.reported = False
        folder.mkdir(parents=True, exist_ok=True)

    @property
    def pid(self) -> int:
        return self.process.pid

    def start(self) -> None:
        command = self.command
        if sys.platform.startswith("linux"):
            private = self.folder / "tmp"
            if self.isolate:
                private.mkdir(exist_ok=True)
            command = [sys.executable, "-I", str(_LAUNCH), str(os.getpid()), str(private) if self.isolate else "-",
                       *command]
        with open(self.folder / "output.log", "ab") as log:
            env = {**self.env, **self.reset_env}
            self.process = _spawn(command, cwd=self.folder, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                  stderr=subprocess.STDOUT, start_new_session=sys.platform.startswith("linux"))
        winjob.end_with_this_process(self.process)
        self.reported = False

    def exit_code(self) -> int | None:
        return None if self.process is None else self.process.poll()

    def _signal_group(self, number: int) -> None:
        """To the program and what it started: it leads its own process group."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.process.pid, number)

    def kill(self) -> None:
        if self.process is None:
            return
        if sys.platform.startswith("linux"):
            self._signal_group(signal.SIGKILL)  # also after the program ended: a child of it may still run
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=10)

    def freeze(self) -> None:
        if sys.platform.startswith("linux"):
            self._signal_group(signal.SIGSTOP)
        else:
            self.process.send_signal(signal.SIGSTOP)

    def resume(self) -> None:
        if self.process.poll() is None:
            if sys.platform.startswith("linux"):
                self._signal_group(signal.SIGCONT)
            else:
                self.process.send_signal(signal.SIGCONT)


class MemoryProbes:
    """Reads a program's variables from /proc/<pid>/mem: symbol address, plus the load base when relocatable."""

    def __init__(self, program: Program, image: elf.Image, probes: Sequence[Probe]):
        if not sys.platform.startswith("linux"):
            raise ValueError("probes of a program need /proc: Linux only")
        self.program, self.image = program, image
        self.places = {probe.key: (probe, image.lookup(probe.symbol)[0]) for probe in probes}
        self.values: dict[str, tuple[float, ...]] = {}
        self.errors = 0
        self._base: tuple[int, int] | None = None

    def _load_base(self) -> int:
        pid = self.program.pid
        if self._base is None or self._base[0] != pid:
            wanted = str(self.image.path.resolve())
            with open(f"/proc/{pid}/maps", encoding="utf-8") as maps:
                starts = [int(row.split("-", 1)[0], 16) for row in maps if row.rstrip("\n").endswith(wanted)]
            if not starts:
                raise OSError(f"{wanted} is not loaded yet")
            self._base = (pid, min(starts))
        return self._base[1]

    def read(self, key: str) -> tuple[float, ...]:
        probe, address = self.places[key]
        try:
            base = self._load_base() if self.image.pie else 0
            with open(f"/proc/{self.program.pid}/mem", "rb", buffering=0) as memory:
                memory.seek(base + address)
                self.values[key] = xcp.decode(probe, memory.read(xcp.size_of(probe)), self.image.little)
        except (OSError, ValueError):
            self.errors += 1
        return self.values.get(key, (0.0,) * probe.count)


class XcpProbes:
    """Reads a node's variables over XCP; the poller owns the values."""

    def __init__(self, master: xcp.XcpMaster, image: elf.Image, probes: Sequence[Probe], period_s: float):
        if image.pie:
            raise ValueError(f"{image.path.name} is position independent: its addresses do not fit XCP's 32 bits;"
                             " build it with -no-pie or read its memory")
        self.places = {probe.key: (probe, image.lookup(probe.symbol)[0]) for probe in probes}
        self.poller = xcp.Poller(master, list(self.places.values()), image.little, period_s)

    @property
    def values(self) -> Mapping[str, tuple[float, ...]]:
        return self.poller.values

    def read(self, key: str) -> tuple[float, ...]:
        """Zeros before the first reading and when the node stopped answering: a silent node drives nothing."""
        zeros = (0.0,) * self.places[key][0].count
        return zeros if self.poller.stale(key) else self.poller.values.get(key, zeros)

    def silent(self) -> bool:
        return any(self.poller.stale(key) for key in self.places)
