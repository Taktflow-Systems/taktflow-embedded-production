# SPDX-License-Identifier: Apache-2.0
"""Contracts of the exploration platform. Domain-free: nothing here knows a vehicle, a DBC or an ECU name."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable

CONTRACT_VERSION = 1


class Unsupported(Exception):
    """This binding cannot do what was asked. A run that needs it is not applicable, never passed."""

    def __init__(self, capability: str, detail: str = ""):
        super().__init__(f"{capability}{': ' + detail if detail else ''}")
        self.capability = capability


class Binding(str, Enum):
    """What stands behind a node."""

    MODEL = "model"
    SOFTWARE = "software"
    EMULATED = "emulated"
    REAL = "real"


@dataclass(frozen=True)
class Frame:
    """One bus frame at the instant it was complete on the bus. src is "" when the bus cannot tell the sender."""

    t_us: int
    bus: str
    id: int
    data: bytes
    src: str = ""


@dataclass(frozen=True)
class Event:
    """Everything in a run that is not a frame. kind: truth, probe, stimulus, node, verdict or log."""

    t_us: int
    kind: str
    source: str
    data: Mapping[str, Any]


@dataclass(frozen=True)
class Stimulus:
    """One action on the system. The prefix routes it: bus., node. and probe. to the engine, all others to the profile."""

    action: str
    args: Mapping[str, Any] = field(default_factory=dict)
    for_ms: int = 0


@dataclass(frozen=True)
class Probe:
    """An internal value of a node, by symbol name. type: u8, u16, u32, i8, i16, i32 or f32."""

    node: str
    symbol: str
    type: str = "u8"
    count: int = 1

    @property
    def key(self) -> str:
        return f"{self.node}.{self.symbol}"


@dataclass(frozen=True)
class NodeSpec:
    """One node of a world and what it is bound to. options belong to the engine that serves the binding."""

    name: str
    binding: Binding
    buses: Mapping[str, str] = field(default_factory=dict)
    options: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class Engine(Protocol):
    """Runs the nodes and the buses on one clock. Time is integer microseconds from the start of the run.

    Optional, asked with getattr after start():
    reproducible: False when equal runs can differ; without it a virtual clock means reproducible.
    stand_ins: names of nodes whose frames no program of this run produces.
    stated: keys of probes that answer with a stated value instead of a measured one.
    verdicts(t_us): the engine's own verdicts on the run.
    """

    capabilities: frozenset[str]

    def start(self, nodes: Sequence[NodeSpec], probes: Sequence[Probe], seed: int) -> None: ...

    def advance(self, until_us: int) -> list[Frame | Event]:
        """Run to until_us; returns what happened since the last call, ordered by time."""
        ...

    def send(self, bus: str, can_id: int, data: bytes, *, to: Sequence[str] = ()) -> None:
        """A frame from the test side. With `to` it reaches only those nodes and takes no bus time."""
        ...

    def datagram(self, node: str, port: int, payload: bytes) -> None: ...

    def probe(self, key: str) -> tuple[float, ...]:
        """Last value of a subscribed probe."""
        ...

    def apply(self, stimulus: Stimulus) -> None:
        """Bus and node faults. Raises Unsupported when the binding has no such means."""
        ...

    def close(self) -> None: ...


@runtime_checkable
class BranchingEngine(Protocol):
    """An engine with capability "branch": a whole world can be kept and continued many times."""

    def snapshot(self) -> int: ...

    def restore(self, snapshot: int) -> None: ...

    def discard(self, snapshot: int) -> None: ...


@runtime_checkable
class Plant(Protocol):
    """The physical world, stepped with a fixed period. Same seed and same inputs give the same outputs."""

    capabilities: frozenset[str]
    period_us: int

    def reset(self, seed: int) -> None: ...

    def step(self, t_us: int, actuators: Mapping[str, float]) -> Mapping[str, float]:
        """Advance one period under these actuator values; returns the sensor values."""
        ...

    def truth(self) -> Mapping[str, float]:
        """The real state, which no node may see."""
        ...

    def apply(self, stimulus: Stimulus) -> None: ...

    def close(self) -> None: ...


@runtime_checkable
class Profile(Protocol):
    """Everything domain specific about one system under test: names, codecs, wiring, rules."""

    name: str

    def probes(self) -> Sequence[Probe]: ...

    def actuators(self, engine: Engine) -> Mapping[str, float]:
        """Read what the nodes drive, from their outputs and never from another node's request."""
        ...

    def sensors(self, engine: Engine, t_us: int, values: Mapping[str, float]) -> None:
        """Present sensor values to the nodes. Must not send a frame that a node owns."""
        ...

    def truth(self) -> Mapping[str, float]:
        """What the people in the system really do; joins the truth of the plant. No node may see it."""
        ...

    def apply(self, engine: Engine, plant: Plant, stimulus: Stimulus) -> None: ...

    def capabilities(self, engine: Engine, plant: Plant) -> frozenset[str]: ...

    def decode(self, frame: Frame) -> Mapping[str, float] | None:
        """Signal values as "Message.Signal", or None for an unknown frame."""
        ...

    def oracles(self, expectations: Sequence[Mapping[str, Any]]) -> Sequence["Oracle"]: ...

    def features(self) -> "FeatureExtractor": ...

    def action_space(self) -> Mapping[str, Mapping[str, Any]]:
        """Stimuli a generator may use: action -> argument name -> {min, max, step} or {choices}."""
        ...


class Status(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True)
class Verdict:
    """signature names the kind of failure without times or counters: equal signatures are one finding."""

    oracle: str
    status: Status
    t_us: int
    message: str
    signature: str = ""
    requirement: str = ""
    evidence: Mapping[str, Any] = field(default_factory=dict)
    reason: str = ""  # stable code within one signature; empty: the message without its numbers


@runtime_checkable
class Oracle(Protocol):
    """Judges a stream. An oracle that never saw what it needs returns inconclusive, never pass."""

    name: str

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None: ...

    def finish(self, t_us: int) -> Sequence[Verdict]: ...


@runtime_checkable
class FeatureExtractor(Protocol):
    """Turns a stream into behaviour features; a run is new when it shows a feature no run showed before."""

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None: ...

    def finish(self) -> frozenset[str]: ...


@runtime_checkable
class Sink(Protocol):
    """Receives the stream of a run while it happens: recorder, live view, message broker."""

    def begin(self, info: Mapping[str, Any]) -> None: ...

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None: ...

    def end(self, result: "RunResult") -> None: ...


@dataclass(frozen=True)
class RunResult:
    """trace_hash covers every frame with its time and sender: equal hashes mean the same run."""

    scenario_id: str
    world: str
    status: Status
    verdicts: tuple[Verdict, ...]
    features: frozenset[str]
    trace_hash: str
    simulated_us: int
    wall_s: float
    reproducible: bool
    info: Mapping[str, Any] = field(default_factory=dict)
