# SPDX-License-Identifier: Apache-2.0
"""What one world consists of, and a copy of it: the kernel's state, one new process per program and private folders."""

from __future__ import annotations

import os
import select
import shutil
import signal
import socket
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from xil.contract import Event

_HEAD = struct.Struct("<IIQIIII")  # struct xp_head of protocol.h
_FORK, _FORKED, _CLONED = 4, 5, 6


class Process(Protocol):
    """What the engine needs of a program's process; subprocess.Popen is one."""

    pid: int

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


class Sibling:
    """A copy made by a program: a child of this process that no Popen knows."""

    def __init__(self, pid: int):
        self.pid = pid
        self.returncode: int | None = None

    def kill(self) -> None:
        if self.returncode is None:
            os.kill(self.pid, signal.SIGKILL)

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            if timeout is not None:
                _await_end(self.pid, timeout)
            self.returncode = os.waitstatus_to_exitcode(os.waitpid(self.pid, 0)[1])
        return self.returncode


def _await_end(pid: int, timeout: float) -> None:
    handle = os.pidfd_open(pid)
    try:
        watch = select.poll()
        watch.register(handle, select.POLLIN)
        if not watch.poll(timeout * 1000):
            raise subprocess.TimeoutExpired(f"process {pid}", timeout)
    finally:
        os.close(handle)


@dataclass
class State:
    """One world, running or kept. A node without a program has no process; edges holds the shared maps' files."""

    kernel: Any
    world: int
    folder: Path
    processes: list[Process | None]
    edges: list[int | None]
    now_us: int = 0
    news: list[Event] = field(default_factory=list)
    causes: dict[int, str] = field(default_factory=dict)  # node -> reset cause of its next start; none: power-on

    def stop(self, index: int) -> None:
        process, self.processes[index] = self.processes[index], None
        if process is not None:
            process.kill()
            process.wait()

    def ended(self, index: int) -> int:
        """Exit code of a program that closed its connection."""
        process, self.processes[index] = self.processes[index], None
        try:
            return process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            return process.wait()

    def destroy(self) -> None:
        for index in range(len(self.processes)):
            self.stop(index)
        self.kernel.xk_free(self.world)
        for handle in self.edges:
            if handle is not None:
                os.close(handle)
        self.edges = []
        shutil.rmtree(self.folder, ignore_errors=True)


def edge_map(size: int, content: bytes = b"") -> int:
    """A file in memory that a program and the engine both see."""
    handle = os.memfd_create("xil-edges")
    os.ftruncate(handle, size)
    if content:
        os.pwrite(handle, content, 0)
    return handle


def copy(source: State, folder: Path, names: list[str], stall_s: float) -> State:
    """A second world equal to source, which stays as it is. Raises RuntimeError naming the node that failed."""
    world = source.kernel.xk_copy(source.world)
    if not world:
        raise MemoryError("no memory for a copy of the world")
    made = State(source.kernel, world, folder, [None] * len(names), [None] * len(names), source.now_us,
                 list(source.news), dict(source.causes))
    try:
        folder.mkdir()
        for index, name in enumerate(names):
            _copy_node(source, made, index, name, stall_s)
    except BaseException:
        made.destroy()
        raise
    return made


def _copy_node(source: State, made: State, index: int, name: str, stall_s: float) -> None:
    if (source.folder / name).is_dir():
        shutil.copytree(source.folder / name, made.folder / name, symlinks=True)
    shared = source.edges[index]
    if shared is not None:
        size = os.fstat(shared).st_size
        made.edges[index] = edge_map(size, os.pread(shared, size, 0))
    if source.kernel.xk_fd(source.world, index) >= 0:
        _fork(source, made, index, name, stall_s)


def _copied(mine: socket.socket, name: str) -> Sibling:
    """Wait for the source to name its clone and for the clone to be ready, in either order."""
    copy_of, ready, named = None, False, False
    while not (ready and named):
        try:
            answer = mine.recv(_HEAD.size)
        except TimeoutError:
            answer = b""
        kind, pid = _HEAD.unpack(answer)[0:3:2] if len(answer) == _HEAD.size else (0, 0)
        if kind not in (_FORKED, _CLONED):
            break
        copy_of = copy_of or Sibling(pid)
        ready, named = ready or kind == _FORKED, named or kind == _CLONED
    if ready and named:
        return copy_of
    if copy_of is not None:
        copy_of.kill()
        copy_of.wait()
    raise RuntimeError(f"{name}: the program could not be copied")


def _fork(source: State, made: State, index: int, name: str, stall_s: float) -> None:
    """Ask the node's program for a copy of itself and connect the copy to the new world."""
    mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    path = os.fsencode(made.folder / name)
    given = [theirs.fileno()] + ([] if made.edges[index] is None else [made.edges[index]])
    with mine, theirs:
        with socket.socket(fileno=os.dup(source.kernel.xk_fd(source.world, index))) as program:
            socket.send_fds(program, [_HEAD.pack(_FORK, 0, 0, len(path), 0, 0, 0) + path], given)
        theirs.close()
        mine.settimeout(stall_s)
        made.processes[index] = _copied(mine, name)
        mine.settimeout(None)
        source.kernel.xk_join(made.world, index, mine.detach(), int(stall_s * 1000))
