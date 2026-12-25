# SPDX-License-Identifier: Apache-2.0
"""Engine "renode": real microcontroller images in an emulator that runs only the virtual time it is granted.

Every machine runs for one grant, then the frames they sent go through the bus model here. The emulator's send
instants vary by some 50 us between equal runs, so each is rounded up to a fixed grid of one grant.
"""

from __future__ import annotations

import hashlib
import os
import struct
import weakref
from collections.abc import Sequence
from pathlib import Path

from xil.contract import Binding, Event, Frame, NodeSpec, Probe, Stimulus, Unsupported
from xil.engine.realtime import elf
from xil.engine.renode.bus import CanBus, frame_us, on_grid
from xil.engine.renode.link import TARGET, Link, RenodeError
from xil.engine.renode.nodes import expand, plan

__all__ = ["RenodeEngine", "RenodeError"]

_TYPES = {"u8": "B", "u16": "H", "u32": "I", "i8": "b", "i16": "h", "i32": "i", "f32": "f"}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class RenodeEngine:
    """Options: renode, standin_run (default XIL_RENODE, XIL_STANDIN_RUN), grant_us, timeout_s, link (tests)."""

    capabilities = frozenset({"clock.virtual"})
    virtual_bindings = frozenset({Binding.EMULATED, Binding.MODEL})

    def __init__(self, folder: str | Path | None = None, bitrate: int = 500_000, *, renode: str | None = None,
                 standin_run: str | None = None, grant_us: int = 1000, timeout_s: float = 60.0, link=Link):
        self.folder = Path(folder or ".")
        self.bitrate, self.grant_us, self.timeout_s = int(bitrate), int(grant_us), float(timeout_s)
        if self.grant_us < 1:
            raise ValueError("grant_us must be at least 1")
        self._renode, self._standin_run, self._link_type = renode, standin_run, link
        self._link = self._finalizer = None
        self.program_hashes: dict[str, str] = {}

    # ---- start and end ----

    def start(self, nodes: Sequence[NodeSpec], probes: Sequence[Probe], seed: int) -> None:
        """Start every image at time 0. The engine is deterministic, so the seed changes nothing."""
        self.close()
        planned = plan(nodes, self.folder)
        buses = list(dict.fromkeys(bus for spec in nodes for bus in spec.buses.values()))
        if len(buses) != 1:
            raise ValueError(f"this engine serves exactly one bus, not {buses}")
        self._names = [node.name for node in planned]
        self._images = [node.name for node in planned if node.image is not None]
        self._bus = CanBus(self.bitrate, buses[0])
        self._now = 0
        self.program_hashes = {}
        self._recorded, self._news = self._stand_ins([n.name for n in planned if n.image is None])
        self._subscribe(planned, probes)
        for node in planned:
            if node.image is not None:
                self.program_hashes[node.name] = _sha(node.image)
        if self._link_type is Link:
            self.program_hashes["fdcan-model"] = _sha(TARGET / "STM32_FDCAN_Loopback.cs")
        renode = self._renode or os.environ.get("XIL_RENODE", "")
        self._link = self._link_type(renode, [(n.name, n.image) for n in planned if n.image is not None],
                                     self.timeout_s)
        self._finalizer = weakref.finalize(self, self._link.close)

    def _stand_ins(self, names: list[str]) -> tuple[list[Frame], list[Event]]:
        """The frames of the missing ECUs from a recorded run, and one event per stand-in that says so."""
        if not names:
            return [], []
        where = self._standin_run
        if where is None:
            where = os.environ.get("XIL_STANDIN_RUN", "")
        if not where:
            raise ValueError("stand-ins need a recorded run: set option standin_run or XIL_STANDIN_RUN")
        from xil.record.store import load_run

        stored = load_run(self.folder / expand(where))
        frames = [item for item in stored.items() if isinstance(item, Frame) and item.src in names]
        silent = sorted(set(names) - {frame.src for frame in frames})
        digest = hashlib.sha256(repr([(f.t_us, f.id, f.data, f.src) for f in frames]).encode()).hexdigest()
        self.program_hashes.update({name: f"stand-in replay {digest}" for name in names})
        events = [Event(0, "log", name, {"stand_in": "replay", "world": stored.record.get("world", ""),
                                         "frames": sum(f.src == name for f in frames), "silent": name in silent})
                  for name in names]
        return sorted(frames, key=lambda f: f.t_us, reverse=True), events

    def _subscribe(self, planned, probes: Sequence[Probe]) -> None:
        """Find every probe before anything runs: a constant the world states, or a symbol of the image."""
        by_name = {node.name: node for node in planned}
        images = {node.name: elf.read(node.image) for node in planned if node.image is not None}
        self._probes: dict[str, tuple] = {}
        for probe in probes:
            node = by_name.get(probe.node)
            if node is None:
                raise ValueError(f"probe {probe.key}: there is no node {probe.node!r}")
            if probe.symbol in node.constants:
                self._probes[probe.key] = (None, (float(node.constants[probe.symbol]),) * probe.count)
                continue
            if node.image is None:
                raise ValueError(f"probe {probe.key}: the stand-in states no constant for {probe.symbol!r}")
            address, size = images[node.name].lookup(probe.symbol)
            shape = struct.Struct(f"<{probe.count}{_TYPES[probe.type]}")
            if shape.size > size:
                raise ValueError(f"probe {probe.key}: {probe.count} x {probe.type} does not fit {size} bytes")
            self._probes[probe.key] = (node.name, (address, shape))

    def close(self) -> None:
        if self._finalizer is not None:
            self._finalizer()
        self._finalizer = self._link = None

    # ---- time ----

    def advance(self, until_us: int) -> list[Frame | Event]:
        self._running()
        items: list[Frame | Event] = list(self._news)
        self._news = []
        while self._now < until_us:
            end = min(until_us, on_grid(self._now + 1, self.grant_us))
            for node, t_us, can_id, data in self._link.run(end - self._now):
                self._bus.submit(on_grid(t_us, self.grant_us), can_id, data, node)
            self._replay(end)
            self._now = end
            for frame in self._bus.run(end):
                items.append(frame)
                for name in self._images:
                    if name != frame.src:
                        self._link.send(name, frame.id, frame.data)
        return items

    def _replay(self, until_us: int) -> None:
        """A recorded time is the end of the frame, so it is submitted one frame time earlier."""
        while self._recorded:
            frame = self._recorded[-1]
            start = max(0, frame.t_us - frame_us(frame.id, len(frame.data), self.bitrate))
            if start > until_us:
                return
            self._recorded.pop()
            self._bus.submit(start, frame.id, frame.data, frame.src)

    # ---- what the test side does ----

    def send(self, bus: str, can_id: int, data: bytes, *, to: Sequence[str] = ()) -> None:
        self._running()
        if bus != self._bus.name:
            raise ValueError(f"send: there is no bus {bus!r}")
        if len(data) > 8 or not 0 <= can_id <= 0x1FFFFFFF:
            raise ValueError(f"send: a frame has an identifier up to 29 bits and up to 8 bytes, not {can_id:#x} {data!r}")
        unknown = sorted(set(to) - set(self._names))
        if unknown:
            raise ValueError(f"send: there is no node {unknown[0]!r}")
        if not to:
            self._bus.submit(self._now, can_id, bytes(data), "test")
        for name in to:
            if name in self._images:
                self._link.send(name, can_id, bytes(data))

    def datagram(self, node: str, port: int, payload: bytes) -> None:
        raise Unsupported("datagram", "a microcontroller image has no UDP port")

    def probe(self, key: str) -> tuple[float, ...]:
        self._running()
        if key not in self._probes:
            raise KeyError(f"no probe {key!r} was subscribed at the start")
        node, what = self._probes[key]
        if node is None:
            return what
        address, shape = what
        return tuple(float(v) for v in shape.unpack(self._link.read(node, address, shape.size)))

    def apply(self, stimulus: Stimulus) -> None:
        raise Unsupported(stimulus.action, "the renode engine has no bus or node faults yet")

    def _running(self) -> None:
        if self._link is None:
            raise RenodeError("the engine is not started")
