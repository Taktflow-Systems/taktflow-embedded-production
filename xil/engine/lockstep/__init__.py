# SPDX-License-Identifier: Apache-2.0
"""Engine "lockstep": unmodified Linux programs in simulated time, under a preload library and a kernel in C."""

from __future__ import annotations

import ctypes as ct
import os
import random
import shutil
import sys
import tempfile
import weakref
from collections.abc import Sequence
from pathlib import Path

from xil.contract import Event, Frame, NodeSpec, Probe, Stimulus
from xil.engine.lockstep import branch, edges, faults, image, native
from xil.engine.lockstep.programs import ECUS_DEFAULT, Program, claim_cpu, fixed_addresses, pinned, program_hash
from xil.engine.lockstep.symbols import find, layout
from xil.engine.restart import environment_after

__all__ = ["LockstepEngine", "LockstepError"]

_RECORDS = 4096
_MAX_NODES, _MAX_BUSES = 32, 8
_MAX_LATE_US = 1_000_000


class LockstepError(RuntimeError):
    """The engine cannot go on: a call it does not serve, or a program that does not answer. Names the node."""


MEMORY = Path("/dev/shm")
MEMORY_ROOM = 512 << 20  # free bytes: the program logs of many parallel worlds must fit


def run_root() -> str | None:
    """Where run folders go: into memory, as a stalling disk must not look like a hung program; else None.

    A temporary folder other than /tmp was chosen by somebody and is kept."""
    if tempfile.gettempdir() != "/tmp":
        return None
    try:
        if os.access(MEMORY, os.W_OK) and shutil.disk_usage(MEMORY).free >= MEMORY_ROOM:
            return str(MEMORY)
    except OSError:
        pass
    return None


def _release(states: dict[int, branch.State], folder: Path, lock: int | None) -> None:
    for state in states.values():
        state.destroy()
    states.clear()
    shutil.rmtree(folder, ignore_errors=True)
    if lock is not None:
        os.close(lock)


class LockstepEngine:
    """Options: ecus (folder for "{ecus}"), cpu (default: a free one), stall_s (host time a program may not answer),
    keep (most worlds that may be kept at once), start_offset_us (each program boots up to that much after time 0),
    wake_jitter_us (each wake-up is up to that much late), jitter_seed (of both; default: the seed of the run)."""

    capabilities = frozenset({"clock.virtual", "branch", *faults.ACTIONS})

    def __init__(self, folder: str | Path | None = None, bitrate: int = 500_000, *, ecus: str | Path | None = None,
                 cpu: int | None = None, stall_s: float = 10.0, keep: int = 64, start_offset_us: int = 0,
                 wake_jitter_us: int = 0, jitter_seed: int | None = None):
        self.start_offset_us, self.wake_jitter_us = int(start_offset_us), int(wake_jitter_us)
        for name, value in (("start_offset_us", self.start_offset_us), ("wake_jitter_us", self.wake_jitter_us)):
            if not 0 <= value <= _MAX_LATE_US:
                raise ValueError(f"option '{name}': 0 to {_MAX_LATE_US} microseconds, not {value}")
        self.jitter_seed = jitter_seed
        self.folder = Path(folder or ".")
        self.bitrate = int(bitrate)
        self.ecus = Path(ecus or os.environ.get("XIL_ECUS") or ECUS_DEFAULT)
        self.stall_s = stall_s
        self.cpu = cpu
        self._wanted_cpu = cpu
        self.keep = int(keep)
        self.programs: list[Program] = []
        self._states: dict[int, branch.State] = {}  # the running world under 0, kept worlds under their number
        self.folder_of_run: Path | None = None
        self._finalizer: weakref.finalize | None = None

    # ---- start and end ----

    def start(self, nodes: Sequence[NodeSpec], probes: Sequence[Probe], seed: int) -> None:
        """Start every program at time 0. The seed only matters when an offset or jitter option is on."""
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
        for program in programs:
            why = image.objection(str(program.path), program.path.stat().st_mtime_ns, str(self._shim))
            if why:
                raise LockstepError(f"{program.name}: {why}")
        self.cpu, lock = claim_cpu(self._wanted_cpu)
        self.programs = programs
        self.folder_of_run = Path(tempfile.mkdtemp(prefix="xil-lockstep-", dir=run_root())).resolve()
        world = self.kernel.xk_new(self.bitrate, len(nodes), len(self._buses))
        live = branch.State(self.kernel, world, self.folder_of_run / "0", [None] * len(nodes), [None] * len(nodes))
        live.folder.mkdir()
        self._states = {0: live}
        self._finalizer = weakref.finalize(self, _release, self._states, self.folder_of_run, lock)
        self._records = (native.Record * _RECORDS)()
        self._taken = self._made = 0
        self._carry = [edges.carried(str(p.path), p.path.stat().st_mtime_ns) for p in programs]
        self.capabilities = type(self).capabilities | ({"edges"} if any(self._carry) else frozenset())
        try:
            with pinned(self.cpu):
                for index in range(len(programs)):
                    self._start_node(index, seed if self.jitter_seed is None else self.jitter_seed)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._finalizer is not None:
            self._finalizer()
        self._finalizer = None
        self._states = {}
        self.programs = []

    @property
    def world(self) -> int | None:
        """The kernel's running world."""
        return self._states[0].world if self._states else None

    @property
    def now_us(self) -> int:
        return self._states[0].now_us

    @property
    def program_hashes(self) -> dict[str, str]:
        """SHA-256 of every program of this run, for its record."""
        return {p.name: program_hash(str(p.path), p.path.stat().st_mtime_ns) for p in self.programs}

    @property
    def pids(self) -> dict[str, int]:
        processes = self._states[0].processes if self._states else []
        return {p.name: process.pid for p, process in zip(self.programs, processes) if process is not None}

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

    def _start_node(self, index: int, seed: int) -> None:
        """Boot at time 0, or give the node its own seeded delays first."""
        drawn = random.Random(f"{seed}:{index}")
        offset = drawn.randint(0, self.start_offset_us)
        if self.wake_jitter_us:
            self.kernel.xk_jitter(self.world, index, self.wake_jitter_us, drawn.getrandbits(64))
        if offset:
            self.kernel.xk_off(self.world, index, offset)
        else:
            self._boot(index)

    def _boot(self, index: int) -> None:
        live, name = self._states[0], self._names[index]
        ifaces, mask = self._wires[index]
        env = {"XIL_NOW": str(self.kernel.xk_local(live.world, index)), "XIL_IFACES": ifaces,
               "XIL_PROBES": ",".join(self._wanted[index]), "LD_PRELOAD": str(self._shim)}
        if index in live.causes:
            env.update(self.programs[index].restart_env[live.causes[index]])
        if self._carry[index] and live.edges[index] is None:
            live.edges[index] = branch.edge_map(edges.SIZE)
        log = self.folder_of_run / f"{name}.log"
        with fixed_addresses():
            fd, live.processes[index] = self.programs[index].spawn(live.folder / name, log, env, live.edges[index])
        self.kernel.xk_attach(live.world, index, fd, mask, int(self.stall_s * 1000))
        count = ct.c_uint32()
        status = self.kernel.xk_boot(live.world, index, self._records, ct.byref(count))
        self._check(status, index)
        live.news += self._items(count.value)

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
        live = self._states[0]
        items: list[Frame | Event] = list(live.news)
        live.news = []
        count, who = ct.c_uint32(), ct.c_int()
        with pinned(self.cpu):
            while True:
                status = self.kernel.xk_run(live.world, max(until_us, live.now_us), self._records, _RECORDS,
                                            ct.byref(count), ct.byref(who))
                live.now_us = self.kernel.xk_now(live.world)
                items += self._items(count.value)
                self._check(status, who.value)
                if status == native.DONE:
                    return items
                if status == native.RESTART:
                    live.stop(who.value)
                    self._boot(who.value)
                    items += live.news
                    live.news = []

    def _items(self, count: int) -> list[Frame | Event]:
        items: list[Frame | Event] = []
        for record in self._records[:count]:
            if record.kind == native.EXIT:
                code = self._states[0].ended(record.src)
                items.append(Event(record.t_us, "node", self._names[record.src], {"state": "exited", "code": code}))
                continue
            source = "test" if record.src == native.TEST_SIDE else self._names[record.src]
            if record.kind == native.LOSS:
                lost = {"state": "lost", "bus": self._buses[record.bus], "id": record.id}
                items.append(Event(record.t_us, "log", source, lost))
                continue
            if record.kind == native.REPLACED:
                gone = {"state": "replaced", "bus": self._buses[record.bus], "id": record.id,
                        "count": int.from_bytes(bytes(record.data[:4]), "little")}
                items.append(Event(record.t_us, "log", source, gone))
                continue
            items.append(Frame(record.t_us, self._buses[record.bus], record.id, bytes(record.data[:record.len]), source))
        return items

    # ---- branching and code edges ----

    def snapshot(self) -> int:
        """Keep the world as it is now; returns the number that restore and discard take."""
        self._running()
        if len(self._states) > self.keep:
            raise LockstepError(f"{self.keep} worlds are kept, the most option 'keep' allows: discard one first")
        kept = self._copy(self._states[0])
        self._taken += 1
        self._states[self._taken] = kept
        return self._taken

    def restore(self, snapshot: int) -> None:
        """Continue from a kept world, which stays kept; the running world is dropped."""
        self._running()
        made = self._copy(self._kept(snapshot))
        self._states[0].destroy()
        self._states[0] = made

    def discard(self, snapshot: int) -> None:
        self._running()
        self._kept(snapshot)
        self._states.pop(snapshot).destroy()

    def edge_features(self) -> frozenset[str]:
        """The code edges as coverage features."""
        return edges.features(self.edges())

    def edges(self) -> dict[str, bytes]:
        """Hit counts (up to 255) of each code edge since the start, per node whose program carries edges."""
        self._running()
        return {name: os.pread(handle, edges.SIZE, 0)
                for name, handle in zip(self._names, self._states[0].edges) if handle is not None}

    def _kept(self, snapshot: int) -> branch.State:
        if snapshot < 1 or snapshot not in self._states:
            raise ValueError(f"there is no kept world {snapshot}")
        return self._states[snapshot]

    def _copy(self, source: branch.State) -> branch.State:
        self._made += 1
        with pinned(self.cpu):
            try:
                return branch.copy(source, self.folder_of_run / str(self._made), self._names, self.stall_s)
            except (RuntimeError, OSError) as exc:
                raise LockstepError(f"the world cannot be copied: {exc}") from exc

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

    def switch_off(self, index: int, restart_at: int, cause: str | None = None) -> None:
        """End the node's program; restart_at native.NEVER leaves it off. cause: a reset, not a power cycle."""
        environment_after(self._names[index], self.programs[index].restart_env, cause)  # refuses before anything ends
        self._states[0].causes.pop(index, None)
        if cause is not None:
            self._states[0].causes[index] = cause
        self._states[0].stop(index)
        self.kernel.xk_off(self.world, index, restart_at)

    def _running(self) -> None:
        if not self._states:
            raise LockstepError("the engine is not started")
