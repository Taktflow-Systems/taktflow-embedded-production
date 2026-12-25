# SPDX-License-Identifier: Apache-2.0
"""Engine on wall-clock time: programs, external nodes and boards on python-can buses.

Not reproducible: every run records how late its steps and frames were and marks itself when it was disturbed.
"""

from __future__ import annotations

import hashlib
import heapq
import importlib
import os
import itertools
import math
import queue
import socket
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import can

from xil import targets
from xil.contract import Binding, Event, Frame, NodeSpec, Probe, Status, Stimulus, Unsupported, Verdict
from xil.engine.realtime import elf, faults, nodes, winjob, xcp
from xil.engine.realtime.bus import Port
from xil.engine.realtime.inline import InlineDevice
from xil.engine.restart import environment_after, restart_environments

_ALWAYS = {"clock.wall", "bus.inject", "bus.flood"}
_NODE_ACTIONS = {"node.kill", "node.restart"} | ({"node.freeze"} if nodes.CAN_FREEZE else set())
_LINE_ACTIONS = {"bus.drop", "bus.delay", "bus.corrupt"}
_SETTLE_US = 500
# A run that breaks off gets no closing call, so the summary is repeated often; the last one stands for the run.
_SUMMARY_US = 100_000
_LATE_LIMIT_US = 10_000


def _sha(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _quantiles(samples: list[int]) -> dict[str, int]:
    if not samples:
        return {"count": 0}
    ordered = sorted(samples)

    def at(share: float) -> int:
        return ordered[max(0, math.ceil(share * len(ordered)) - 1)]

    return {"count": len(ordered), "median_us": at(0.5), "p99_us": at(0.99), "max_us": ordered[-1]}


class RealtimeEngine:
    """Time zero is set in `start`, when the programs are started. `advance` returns when the wall clock has reached the asked instant.

    A real bus cannot address one node: `send(..., to=...)` sends to every node on the bus."""

    def __init__(self, folder: str | Path | None = None, interface: str = "socketcan",
                 buses: Mapping[str, Mapping[str, Any]] | None = None,
                 senders: Mapping[int, str] | str | None = None, probe_period_ms: int = 20,
                 inline: InlineDevice | str | None = None, boards: str | Path | None = None,
                 late_limit_us: int = _LATE_LIMIT_US, priority: int = 0,
                 late_intervals: Mapping[str, float] | None = None):
        if late_intervals is not None and set(late_intervals) != {"count", "share", "max_ms"}:
            raise ValueError("late_intervals needs count, share and max_ms")
        self.late_intervals = dict(late_intervals or {})  # what the judges may forgive the host, see CycleTime
        self.priority = int(priority)
        self._scheduled: tuple[int, Any] | None = None  # policy before start, given back by close
        self.folder = Path(folder or ".")
        self.buses = {name: {"interface": interface, **options}
                      for name, options in (buses or {"can0": {"channel": "vcan0"}}).items()}
        self.senders = self._sender_map(senders)
        self.period_s = probe_period_ms / 1000
        self.inline = self._device(inline)
        self.boards_file = boards
        self.late_limit_us = int(late_limit_us)
        self.capabilities = frozenset(_ALWAYS | _NODE_ACTIONS | (_LINE_ACTIONS if self.inline else set()))
        self._reset()

    def _reset(self) -> None:
        self._ports: dict[str, Port] = {}
        self._programs: dict[str, nodes.Program] = {}
        self._boards: dict[str, str] = {}
        self._probes: dict[str, Any] = {}
        self._due: list[tuple[int, int, Callable[[], None]]] = []
        self._order = itertools.count()
        self._items: list[Frame | Event] = []
        self._lock = threading.Lock()
        self._zero: float | None = None
        self.planned_us = 0
        self._summary_us = 0
        self.program_hashes: dict[str, str] = {}
        self._images: dict[str, str] = {}  # node -> how its probe addresses are known to fit
        self._unchecked: list[tuple[str, nodes.XcpProbes, elf.Image]] = []
        self._ready_us = 0
        self._settled: tuple[list[int], list[int]] = ([], [])  # lateness after the start: the catch-up does not count
        self._silent: set[str] = set()
        self._was_silent: set[str] = set()
        self._late_step: list[int] = []
        self._late_send: list[int] = []
        self._send_errors = 0
        self._udp: socket.socket | None = None
        self._scratch: tempfile.TemporaryDirectory | None = None

    def _sender_map(self, senders: Mapping[int, str] | str | None) -> dict[int, str]:
        """A table id -> node, or a DBC file whose first sender of each message is taken."""
        if isinstance(senders, str):
            import cantools

            database = cantools.database.load_file(self.folder / senders)
            return {message.frame_id: message.senders[0] for message in database.messages if message.senders}
        return dict(senders or {})

    @staticmethod
    def _device(inline: InlineDevice | str | None) -> InlineDevice | None:
        if isinstance(inline, str):
            module, _, factory = inline.partition(":")
            return getattr(importlib.import_module(module), factory)()
        return inline

    def now_us(self) -> int:
        return int((time.monotonic() - self._zero) * 1_000_000) if self._zero is not None else 0

    # ---- start and close ----

    def start(self, nodes_: Sequence[NodeSpec], probes: Sequence[Probe], seed: int) -> None:
        """The seed has no effect: wall-clock runs are not repeatable."""
        self.close()
        try:
            self._start(nodes_, probes)
        except BaseException:
            self.close()
            raise

    def _start(self, specs: Sequence[NodeSpec], probes: Sequence[Probe]) -> None:
        refused = self._schedule()  # before any thread or program exists, so that they inherit it
        self._scratch = tempfile.TemporaryDirectory(prefix="xil-realtime-")
        self._names = {spec.name.lower(): spec.name for spec in specs}
        for name, options in self.buses.items():
            self._ports[name] = Port(name, options, self._arrived)
        scratch = Path(self._scratch.name)
        isolate = any(spec.binding is Binding.SOFTWARE for spec in specs) and nodes.can_isolate(scratch)
        catalogue = targets.load(self.boards_file) if any(spec.binding is Binding.REAL for spec in specs) else {}
        waiting = []
        for spec in specs:
            options = self._node_options(spec, catalogue)
            if options.get("heartbeat"):
                waiting.append((spec, options["heartbeat"]))
            program = self._program(spec, options, scratch, isolate)
            if program:
                self._programs[spec.name] = program
                self.program_hashes[spec.name] = _sha(program.command[0])
            self._attach_probes(spec, options, [p for p in probes if p.node == spec.name])
        if self._programs:
            winjob.prepare()
        # What already runs is checked first; what the engine starts is checked once it runs.
        self._restart_clock()
        self._check_alive([(spec, beat) for spec, beat in waiting if spec.name not in self._programs])
        self._restart_clock()
        for program in self._programs.values():
            program.start()
            self._set_policy(program.pid)
        if refused:
            self._log({"warning": f"real-time priority {self.priority} not given: {refused}"})
        self._check_alive([(spec, beat) for spec, beat in waiting if spec.name in self._programs])
        self._check_images()
        self._ready_us = self.now_us()
        if self._images:
            self._log({"images": dict(self._images)})
        if not isolate and self._programs:
            self._log({"warning": "nodes share /tmp: fault memory of earlier runs is visible"})
        for source in self._probes.values():
            if isinstance(source, nodes.XcpProbes):
                source.poller.start()
        self._narrow()

    def _schedule(self) -> str:
        """Round-robin real-time policy for this thread and what it starts; the reason when it is not given."""
        if not self.priority:
            return ""
        try:
            before = os.sched_getscheduler(0), os.sched_getparam(0)
            os.sched_setscheduler(0, os.SCHED_RR, os.sched_param(self.priority))
        except (OSError, AttributeError) as exc:
            return str(exc)
        self._scheduled = before
        return ""

    def _set_policy(self, pid: int) -> None:
        """After every start: the thread that starts programs has the policy of the world that made it."""
        if self._scheduled:
            os.sched_setscheduler(pid, os.SCHED_RR, os.sched_param(self.priority))
        elif hasattr(os, "sched_getscheduler") and os.sched_getscheduler(pid) == os.SCHED_RR:
            os.sched_setscheduler(pid, os.SCHED_OTHER, os.sched_param(0))

    def _unschedule(self) -> None:
        if self._scheduled:
            os.sched_setscheduler(0, *self._scheduled)
            self._scheduled = None

    def _node_options(self, spec: NodeSpec, catalogue: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        options = dict(spec.options)
        if spec.binding is Binding.MODEL:
            raise ValueError(f"node {spec.name}: a model needs an engine on simulated time")
        if spec.binding is not Binding.REAL:
            return options
        board = options.get("board")
        if board not in catalogue:
            raise ValueError(f"node {spec.name}: board must be one of {sorted(catalogue)}, not {board!r}")
        known = {key: catalogue[board].get(key) for key in ("heartbeat", "xcp", "elf", "reset")}
        if known["elf"]:
            known["elf"] = str(targets.REPO / known["elf"])
        self._boards[spec.name] = board
        options = {**{key: value for key, value in known.items() if value}, **options}
        if not options.get("heartbeat"):
            raise ValueError(f"node {spec.name}: board {board} has no heartbeat, so it cannot be checked")
        return options

    def _program(self, spec: NodeSpec, options: Mapping[str, Any], scratch: Path,
                 isolate: bool) -> nodes.Program | None:
        if spec.binding is Binding.REAL or options.get("external"):
            return None
        key = "program" if spec.binding is Binding.SOFTWARE else "command"
        command = options.get(key)
        if not command:
            raise ValueError(f"node {spec.name}: {spec.binding.value} needs the option {key!r} or external: true")
        command = [command] if isinstance(command, str) else [nodes.expand(part) for part in command]
        command[0] = nodes.find_program(command[0], self.folder)
        env = {name: nodes.expand(value) for name, value in (options.get("env") or {}).items()}
        channels = [self.buses[bus]["channel"] for bus in spec.buses.values()] or \
                   [next(iter(self.buses.values()))["channel"]]
        env["CAN_INTERFACE"] = str(channels[0])
        return nodes.Program(spec.name, command, env, scratch / spec.name,
                             isolate and spec.binding is Binding.SOFTWARE, restart_environments(options))

    def _attach_probes(self, spec: NodeSpec, options: Mapping[str, Any], probes: Sequence[Probe]) -> None:
        program = self._programs.get(spec.name)
        path = options.get("elf") or (program.command[0] if program and spec.binding is Binding.SOFTWARE else None)
        if not probes or not path:
            return
        path = self.folder / nodes.expand(path)
        if not path.is_file():
            raise FileNotFoundError(f"node {spec.name}: no image {path} to take probe addresses from")
        image = elf.read(path)
        own = (program is not None and spec.binding is Binding.SOFTWARE
               and os.path.samefile(path, program.command[0]))
        digest = _sha(path)
        if digest != self.program_hashes.setdefault(spec.name, digest):
            self.program_hashes[f"{spec.name}.elf"] = digest
        link = options.get("xcp")
        memory = program is not None and spec.binding is Binding.SOFTWARE
        via = options.get("probe_via") or ("xcp" if link and not (memory and image.pie) else "memory")
        if via == "xcp" and link:
            source = self._probes[spec.name] = nodes.XcpProbes(self._master(spec, link), image, probes, self.period_s)
            if own:
                self._images[spec.name] = "started from this file"
            else:
                self._unchecked.append((spec.name, source, image))
        elif via == "memory" and memory:
            if not own:
                raise ValueError(f"node {spec.name}: {path.name} is not the file the program was started from,"
                                 " so its addresses cannot be trusted")
            self._probes[spec.name] = nodes.MemoryProbes(program, image, probes)
            self._images[spec.name] = "started from this file"
        elif options.get("probe_via"):
            raise ValueError(f"node {spec.name}: probe_via {via!r} needs an xcp entry or a program of this engine")

    def _master(self, spec: NodeSpec, link: Mapping[str, Any]) -> xcp.XcpMaster:
        bus = link.get("bus") or next(iter(spec.buses.values()), next(iter(self.buses)))
        port = self._ports[bus]
        replies = port.replies.setdefault(int(link["response"]), queue.Queue())
        request = int(link["request"])

        def send(data: bytes) -> None:
            try:
                port.send(request, data)
            except can.CanError as exc:
                raise xcp.XcpError(f"request not sent: {exc}") from exc

        return xcp.XcpMaster(send, replies)

    def _check_images(self) -> None:
        """Before the first probe is read: a node that holds another program would drive the plant with wrong values."""
        for name, source, image in self._unchecked:
            try:
                self._images[name] = xcp.check_image(source.poller.master, image)
            except xcp.XcpError as exc:
                raise RuntimeError(f"node {name}: probe addresses cannot be trusted: {exc}") from exc
        if self._unchecked:
            self._restart_clock()  # comparing takes time that no node is late by

    def _check_alive(self, waiting: Sequence[tuple[NodeSpec, Mapping[str, Any]]]) -> None:
        """Every node with a heartbeat must be heard before the run starts."""
        for spec, beat in waiting:
            can_id, deadline = int(beat["id"]), time.monotonic() + beat.get("timeout_ms", 3000) / 1000
            while True:
                with self._lock:
                    if any(isinstance(item, Frame) and item.id == can_id for item in self._items):
                        break
                if time.monotonic() > deadline:
                    raise RuntimeError(f"node {spec.name} is not alive: no heartbeat 0x{can_id:03X} on the bus")
                time.sleep(0.005)

    def _restart_clock(self) -> None:
        with self._lock:
            self._items.clear()
            self._zero = time.monotonic()

    def _narrow(self) -> None:
        """Keep only the node actions that at least one configured node can do."""
        able: set[str] = set()
        if self._programs:
            able |= _NODE_ACTIONS
        if any(self._reset_command(name) for name in self._boards):
            able.add("node.restart")
        self.capabilities = frozenset(_ALWAYS | able | (_LINE_ACTIONS if self.inline else set()))

    def close(self) -> None:
        for source in self._probes.values():
            if isinstance(source, nodes.XcpProbes):
                source.poller.stop()
        for program in self._programs.values():
            program.kill()
        for port in self._ports.values():
            port.close()
        if self._udp:
            self._udp.close()
        if self._scratch:
            self._scratch.cleanup()
        self._unschedule()
        self._reset()

    # ---- the stream ----

    def _arrived(self, bus: str, can_id: int, data: bytes, age_s: float) -> None:
        sender = self.senders.get(can_id, "")
        with self._lock:
            t_us = max(0, self.now_us() - int(age_s * 1_000_000))
            self._items.append(Frame(t_us, bus, can_id, data, self._names.get(sender.lower(), "")))

    def _event(self, kind: str, source: str, data: Mapping[str, Any]) -> None:
        with self._lock:
            self._items.append(Event(min(self.now_us(), self.planned_us), kind, source, data))

    def _log(self, data: Mapping[str, Any]) -> None:
        self._event("log", "engine", data)

    def timing(self) -> dict[str, Any]:
        """How late steps and sent frames were against their planned instants, and what failed."""
        xcp_errors = {name: source.poller.errors for name, source in self._probes.items()
                      if isinstance(source, nodes.XcpProbes) and source.poller.errors}
        unread = sorted(key for source in self._probes.values() if isinstance(source, nodes.XcpProbes)
                        for key in source.places if key not in source.values)
        return {"unread_probes": unread, "advance": _quantiles(self._late_step), "send": _quantiles(self._late_send),
                "disturbed": self.disturbed(), "priority": self.priority if self._scheduled else 0,
                "send_errors": self._send_errors, "xcp_errors": xcp_errors,
                "probes": {name: "xcp" if isinstance(source, nodes.XcpProbes) else "memory"
                           for name, source in self._probes.items()}}

    def closing_events(self) -> list[Event]:
        """The last summary: the repeated one can be up to 100 ms old when the run ends."""
        return [Event(self.planned_us, "log", "engine", {"timing": self.timing()})]

    def disturbed(self) -> list[str]:
        """Why this run is not to be trusted; empty when the limits held."""
        reasons = []
        for name, samples in zip(("steps", "sent frames"), self._settled):
            late = _quantiles(samples).get("p99_us", 0)
            if late > self.late_limit_us:
                reasons.append(f"{name} late: p99 {late} us, limit {self.late_limit_us} us")
        if self._send_errors:
            reasons.append(f"{self._send_errors} frames not sent")
        reasons += [f"node {name} stopped answering XCP" for name in sorted(self._was_silent)]
        return reasons

    def verdicts(self, t_us: int) -> list[Verdict]:
        """The engine's own verdict on the run, for whoever judges it."""
        reasons = self.disturbed()
        if not reasons:
            return []
        return [Verdict("timing", Status.INCONCLUSIVE, t_us, "; ".join(reasons), "timing:disturbed")]

    def advance(self, until_us: int) -> list[Frame | Event]:
        self.planned_us = until_us
        while True:
            self._run_due(min(self.now_us(), until_us))
            now = self.now_us()
            if now >= until_us + _SETTLE_US:
                break
            next_us = min(until_us + _SETTLE_US, self._due[0][0] if self._due else until_us + _SETTLE_US)
            time.sleep(min(0.005, max(0, next_us - now) / 1_000_000))
        late = self.now_us() - until_us
        self._late_step.append(late)
        if until_us > self._ready_us:
            self._settled[0].append(late)
        self._watch()
        if until_us >= self._summary_us:
            self._summary_us = (until_us // _SUMMARY_US + 1) * _SUMMARY_US
            self._log({"timing": self.timing()})
        with self._lock:
            ready = [item for item in self._items if item.t_us <= until_us]
            self._items = [item for item in self._items if item.t_us > until_us]
        return sorted(ready, key=lambda item: item.t_us)

    def _run_due(self, until_us: int) -> None:
        while self._due and self._due[0][0] <= until_us:
            heapq.heappop(self._due)[2]()

    def at(self, t_us: int, action: Callable[[], None]) -> None:
        heapq.heappush(self._due, (t_us, next(self._order), action))

    def _watch(self) -> None:
        for name, source in self._probes.items():
            if not isinstance(source, nodes.XcpProbes):
                continue
            if not source.silent():
                self._silent.discard(name)
            elif name not in self._silent:
                self._silent.add(name)
                self._was_silent.add(name)
                self._log({"xcp_lost": name})
        for name, program in self._programs.items():
            code = program.exit_code()
            if code is not None and not program.reported:
                program.reported = True
                self._event("node", name, {"state": "exited", "code": code})

    # ---- from the test side ----

    def send(self, bus: str, can_id: int, data: bytes, *, to: Sequence[str] = ()) -> None:
        """`to` has no effect: a real bus carries every frame to every node."""
        self.transmit(bus, can_id, data, self.planned_us)

    def transmit(self, bus: str, can_id: int, data: bytes, planned_us: int) -> None:
        try:
            self._ports[bus].send(can_id, data)
        except can.CanError:
            self._send_errors += 1
            return
        with self._lock:
            now = self.now_us()
            self._late_send.append(now - planned_us)
            if planned_us > self._ready_us:
                self._settled[1].append(now - planned_us)
            self._items.append(Frame(now, bus, can_id, bytes(data), "test"))

    def datagram(self, node: str, port: int, payload: bytes) -> None:
        """UDP to this host: the programs of one world share it, so the port picks the node."""
        if self._udp is None:
            self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp.sendto(payload, ("127.0.0.1", port))

    def probe(self, key: str) -> tuple[float, ...]:
        """Zeros before the first reading and for a node that is not running: a dead node drives nothing."""
        name = key.partition(".")[0]
        source = self._probes.get(name)
        if source is None or key not in source.places:
            raise Unsupported("probe", f"{key}: not subscribed, or no image or XCP link for node {name!r}")
        program = self._programs.get(name)
        if program and program.exit_code() is not None:
            return (0.0,) * source.places[key][0].count
        return source.read(key)

    # ---- faults ----

    def apply(self, stimulus: Stimulus) -> None:
        if stimulus.action not in self.capabilities or stimulus.action not in faults.ACTIONS:
            raise Unsupported(stimulus.action, "not configured in this world")
        faults.apply(self, stimulus)

    def _program_of(self, action: str, name: str) -> nodes.Program:
        if name not in self._programs:
            raise Unsupported(action, f"node {name!r} is not a process of this engine")
        return self._programs[name]

    def stop_node(self, action: str, name: str, cause: str | None = None) -> None:
        """End the node's program. cause: its next start is that reset, else a power cycle."""
        program = self._program_of(action, name)
        reset_env = environment_after(name, program.restart_env, cause)  # refuses before anything ends
        program.kill()
        program.reset_env = {key: nodes.expand(value) for key, value in reset_env.items()}
        self._watch()

    def start_node(self, name: str) -> None:
        self._programs[name].kill()
        if name in self._probes and _sha(self._programs[name].command[0]) != self.program_hashes[name]:
            raise RuntimeError(f"node {name}: its program file changed during the run: probe addresses no longer fit")
        self._programs[name].start()
        self._set_policy(self._programs[name].pid)
        self._event("node", name, {"state": "started"})

    def freeze_node(self, name: str) -> None:
        self._program_of("node.freeze", name).freeze()
        self._event("node", name, {"state": "frozen"})

    def resume_node(self, name: str) -> None:
        self._programs[name].resume()
        self._event("node", name, {"state": "resumed"})

    def _reset_command(self, name: str) -> list[str] | None:
        return targets.load(self.boards_file)[self._boards[name]].get("reset")

    def reset_board(self, name: str) -> bool:
        """Reset a board through its target entry; False when the node is no board with a reset command."""
        if name not in self._boards or not self._reset_command(name):
            return False
        targets.reset(self._boards[name], self.boards_file)
        return True
