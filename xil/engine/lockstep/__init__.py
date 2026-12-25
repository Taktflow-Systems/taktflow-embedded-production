# SPDX-License-Identifier: Apache-2.0
"""Engine "lockstep": unmodified Linux programs in simulated time, under a preload library and a kernel in C."""

from __future__ import annotations

import ctypes as ct
import os
import shutil
import sys
import tempfile
import weakref
from collections.abc import Sequence
from pathlib import Path

from xil.contract import Event, Frame, NodeSpec, Probe, Stimulus
from xil.engine.lockstep import faults, native
from xil.engine.lockstep.programs import ECUS_DEFAULT, Program, claim_cpu, fixed_addresses, pinned, program_hash
from xil.engine.lockstep.symbols import find, layout

__all__ = ["LockstepEngine", "LockstepError"]

_RECORDS = 4096
_MAX_NODES, _MAX_BUSES = 32, 8


class LockstepError(RuntimeError):
    """The engine cannot go on: a call it does not serve, or a program that does not answer. Names the node."""


def _release(programs: list[Program], kernel, world, folder: Path, lock: int | None) -> None:
    for program in programs:
        program.stop()
    kernel.xk_free(world)
    shutil.rmtree(folder, ignore_errors=True)
    if lock is not None:
        os.close(lock)


class LockstepEngine:
    """Options: ecus (folder for "{ecus}"), cpu (default: a free one), stall_s (host time a program may not answer)."""

    capabilities = frozenset({"clock.virtual", *faults.ACTIONS})

    def __init__(self, folder: str | Path | None = None, bitrate: int = 500_000, *, ecus: str | Path | None = None,
                 cpu: int | None = None, stall_s: float = 10.0):
        self.folder = Path(folder or ".")
        self.bitrate = int(bitrate)
        self.ecus = Path(ecus or os.environ.get("XIL_ECUS") or ECUS_DEFAULT)
        self.stall_s = stall_s
        self.cpu = cpu
        self._wanted_cpu = cpu
        self.programs: list[Program] = []
        self.world = None
        self.folder_of_run: Path | None = None
        self._finalizer: weakref.finalize | None = None

    # ---- start and end ----

    def start(self, nodes: Sequence[NodeSpec], probes: Sequence[Probe], seed: int) -> None:
        """Start every program at time 0. The engine is deterministic, so the seed changes nothing."""
        self.close()
        if not sys.platform.startswith("linux"):
            raise LockstepError("the lockstep engine runs on Linux only")
        if not 0 < len(nodes) <= _MAX_NODES:
            raise ValueError(f"a world has 1 to {_MAX_NODES} nodes, not {len(nodes)}")
        self._names = [spec.name for spec in nodes]
        self._buses = list(dict.fromkeys(bus for spec in nodes for bus in spec.buses.values()))
        if len(self._buses) > _MAX_BUSES:
            raise ValueError(f"a world has at most {_MAX_BUSES} buses, not {self._buses}")
        programs = [Program(spec, self.folder, self.ecus) for spec in nodes]
        self._wires = [self._wiring(spec) for spec in nodes]
        self._subscribe(programs, probes)
        self.kernel, self._shim = native.libraries()
        self.cpu, lock = claim_cpu(self._wanted_cpu)
        self.programs = programs
        self.folder_of_run = Path(tempfile.mkdtemp(prefix="xil-lockstep-"))
        self.world = self.kernel.xk_new(self.bitrate, len(nodes), len(self._buses))
        self._finalizer = weakref.finalize(self, _release, programs, self.kernel, self.world, self.folder_of_run, lock)
        self._records = (native.Record * _RECORDS)()
        self._news: list[Event] = []
        self.now_us = 0
        try:
            with pinned(self.cpu):
                for index in range(len(programs)):
                    self._boot(index)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._finalizer is not None:
            self._finalizer()
        self._finalizer = self.world = None
        self.programs = []

    @property
    def program_hashes(self) -> dict[str, str]:
        """SHA-256 of every program of this run, for its record."""
        return {p.name: program_hash(str(p.path), p.path.stat().st_mtime_ns) for p in self.programs}

    @property
    def pids(self) -> dict[str, int]:
        return {p.name: p.process.pid for p in self.programs if p.process is not None}

    def _wiring(self, spec: NodeSpec) -> tuple[str, int]:
        """XIL_IFACES for the shim and the bus mask for the kernel."""
        mask = 0
        for bus in spec.buses.values():
            mask |= 1 << self._buses.index(bus)
        return ",".join(f"{name}={self._buses.index(bus)}" for name, bus in spec.buses.items()), mask

    def _subscribe(self, programs: list[Program], probes: Sequence[Probe]) -> None:
        """Find every probe's symbol before anything runs."""
        self._probes: dict[str, tuple[Probe, int, int, object]] = {}
        self._wanted: list[list[str]] = [[] for _ in programs]
        sizes = [0] * len(programs)
        for probe in {p.key: p for p in probes}.values():
            index = self.node_index("probe node", probe.node)
            path = programs[index].path
            symbol = find(str(path), path.stat().st_mtime_ns, probe.symbol)
            shape = layout(probe, symbol)
            self._probes[probe.key] = (probe, index, sizes[index], shape)
            self._wanted[index].append(f"{symbol.offset}:{shape.size}")
            sizes[index] += shape.size
        if any(size > 1024 for size in sizes):
            raise ValueError("the probes of one node have at most 1024 bytes")
        self._probe_bytes = sizes

    def _boot(self, index: int) -> None:
        ifaces, mask = self._wires[index]
        env = {"XIL_NOW": str(self.kernel.xk_local(self.world, index)), "XIL_IFACES": ifaces,
               "XIL_PROBES": ",".join(self._wanted[index]), "LD_PRELOAD": str(self._shim)}
        with fixed_addresses():
            fd = self.programs[index].spawn(self.folder_of_run / self._names[index], env)
        self.kernel.xk_attach(self.world, index, fd, mask, int(self.stall_s * 1000))
        count = ct.c_uint32()
        status = self.kernel.xk_boot(self.world, index, self._records, ct.byref(count))
        self._check(status, index)
        self._news += self._items(count.value)

    def _check(self, status: int, index: int) -> None:
        if status not in (native.REFUSED, native.STALLED):
            return
        log = self.folder_of_run / f"{self._names[index]}.log"
        said = self.kernel.xk_error(self.world).decode(errors="replace")
        message = f"{self._names[index]}: {said}\n{log.read_text(errors='replace')[-500:]}"
        self.close()
        raise LockstepError(message)

    # ---- time ----

    def advance(self, until_us: int) -> list[Frame | Event]:
        self._running()
        items: list[Frame | Event] = list(self._news)
        self._news = []
        count, who = ct.c_uint32(), ct.c_int()
        with pinned(self.cpu):
            while True:
                status = self.kernel.xk_run(self.world, max(until_us, self.now_us), self._records, _RECORDS,
                                            ct.byref(count), ct.byref(who))
                self.now_us = self.kernel.xk_now(self.world)
                items += self._items(count.value)
                self._check(status, who.value)
                if status == native.DONE:
                    return items
                if status == native.RESTART:
                    self.programs[who.value].stop()
                    self._boot(who.value)
                    items += self._news
                    self._news = []

    def _items(self, count: int) -> list[Frame | Event]:
        items: list[Frame | Event] = []
        for record in self._records[:count]:
            if record.kind == native.EXIT:
                code = self.programs[record.src].ended()
                items.append(Event(record.t_us, "node", self._names[record.src], {"state": "exited", "code": code}))
                continue
            source = "test" if record.src == native.TEST_SIDE else self._names[record.src]
            items.append(Frame(record.t_us, self._buses[record.bus], record.id, bytes(record.data[:record.len]), source))
        return items

    # ---- what the test side does ----

    def send(self, bus: str, can_id: int, data: bytes, *, to: Sequence[str] = ()) -> None:
        self._running()
        if len(data) > 8 or not 0 <= can_id <= 0x1FFFFFFF:
            raise ValueError(f"send: a frame has an identifier up to 29 bits and up to 8 bytes, not {can_id:#x} {data!r}")
        mask = 0
        for name in to:
            mask |= 1 << self.node_index("to", name)
        self.kernel.xk_send(self.world, self.bus_index("bus", bus), can_id, len(data), bytes(data), mask)

    def datagram(self, node: str, port: int, payload: bytes) -> None:
        self._running()
        index = self.node_index("node", node)
        if port not in self.programs[index].udp:
            raise ValueError(f"datagram: node {node} has no UDP port {port}; its 'udp' option lists them")
        if len(payload) > 256:
            raise ValueError(f"datagram: at most 256 bytes, not {len(payload)}")
        self.kernel.xk_datagram(self.world, index, port, len(payload), bytes(payload))

    def probe(self, key: str) -> tuple[float, ...]:
        self._running()
        if key not in self._probes:
            raise KeyError(f"no probe {key!r} was subscribed at the start")
        _, index, at, shape = self._probes[key]
        values = ct.create_string_buffer(self._probe_bytes[index])
        self.kernel.xk_probes(self.world, index, values, len(values))
        return tuple(float(value) for value in shape.unpack_from(values.raw, at))

    def apply(self, stimulus: Stimulus) -> None:
        self._running()
        faults.apply(self, stimulus)

    # ---- used by the actions ----

    def node_index(self, argument: str, name: str) -> int:
        if name not in self._names:
            raise ValueError(f"argument {argument!r}: there is no node {name!r}")
        return self._names.index(name)

    def bus_index(self, argument: str, name: str | None) -> int:
        if name is None:
            return 0
        if name not in self._buses:
            raise ValueError(f"argument {argument!r}: there is no bus {name!r}")
        return self._buses.index(name)

    def probe_of(self, key: str) -> Probe | None:
        return self._probes[key][0] if key in self._probes else None

    def switch_off(self, index: int, restart_at: int) -> None:
        """End the node's program; restart_at native.NEVER leaves it off."""
        self.programs[index].stop()
        self.kernel.xk_off(self.world, index, restart_at)

    def _running(self) -> None:
        if self.world is None:
            raise LockstepError("the engine is not started")
