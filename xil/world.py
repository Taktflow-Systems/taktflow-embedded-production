# SPDX-License-Identifier: Apache-2.0
"""World xil.world/1: an engine, a plant and a profile on one clock, driven by one scenario."""

from __future__ import annotations

import copy
import hashlib
import struct
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from xil import registry
from xil.contract import Binding, Event, Frame, NodeSpec, RunResult, Sink, Status, Stimulus, Unsupported, Verdict
from xil.oracle.core import NodeAlive
from xil.oracle.rules import RuleError, about_names, message_senders
from xil.scenario import Scenario

SCHEMA = "xil.world/1"
ENGINE_PREFIXES = ("bus.", "node.", "probe.")
VIRTUAL_BINDINGS = {Binding.MODEL, Binding.SOFTWARE}
_TOP = {"schema", "name", "profile", "engine", "plant", "nodes", "notes"}
_PART = {"kind", "options"}
_NODE = {"binding", "buses", "options"}


class ManifestError(ValueError):
    """The world manifest is wrong; the message names the key."""


@dataclass(frozen=True)
class Manifest:
    name: str
    profile: str
    engine: str
    plant: str
    nodes: tuple[NodeSpec, ...]
    engine_options: Mapping[str, Any] = field(default_factory=dict)
    plant_options: Mapping[str, Any] = field(default_factory=dict)
    folder: Path = Path(".")

    @property
    def bindings(self) -> dict[str, str]:
        return {node.name: node.binding.value for node in self.nodes}

    def to_dict(self) -> dict[str, Any]:
        """The manifest as its file would say it, without the folder it came from."""
        nodes = {node.name: {"binding": node.binding.value, "buses": dict(node.buses), "options": dict(node.options)}
                 for node in self.nodes}
        return {"schema": SCHEMA, "name": self.name, "profile": self.profile,
                "engine": {"kind": self.engine, "options": dict(self.engine_options)},
                "plant": {"kind": self.plant, "options": dict(self.plant_options)}, "nodes": nodes}


def _table(raw: Any, allowed: set[str], where: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise ManifestError(f"{where} must be a table")
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ManifestError(f"{where}: unknown key(s) {unknown}")
    return raw


def _part(raw: Any, where: str) -> tuple[str, dict[str, Any]]:
    table = _table(raw, _PART, where)
    if not isinstance(table.get("kind"), str):
        raise ManifestError(f"{where}.kind must name a part")
    return table["kind"], dict(table.get("options") or {})


def manifest_from_dict(raw: Mapping[str, Any], folder: Path = Path(".")) -> Manifest:
    _table(raw, _TOP, "world")
    if raw.get("schema") != SCHEMA:
        raise ManifestError(f"schema must be {SCHEMA!r}, not {raw.get('schema')!r}")
    engine, engine_options = _part(raw.get("engine"), "engine")
    plant, plant_options = _part(raw.get("plant") or {"kind": "none"}, "plant")
    nodes = []
    for name, row in _table(raw.get("nodes") or {}, set(raw.get("nodes") or {}), "nodes").items():
        table = _table(row, _NODE, f"nodes.{name}")
        try:
            binding = Binding(table.get("binding"))
        except ValueError as exc:
            raise ManifestError(f"nodes.{name}.binding must be one of {[item.value for item in Binding]}") from exc
        nodes.append(NodeSpec(name, binding, dict(table.get("buses") or {}), dict(table.get("options") or {})))
    if not nodes and engine != "replay":
        raise ManifestError("nodes must name at least one node")
    return Manifest(str(raw.get("name") or "world"), str(raw.get("profile") or ""), engine, plant, tuple(nodes),
                    engine_options, plant_options, folder)


def load_manifest(path: str | Path) -> Manifest:
    import yaml

    path = Path(path)
    try:
        return manifest_from_dict(yaml.safe_load(path.read_text(encoding="utf-8")), path.resolve().parent)
    except ManifestError as exc:
        raise ManifestError(f"{path}: {exc}") from exc


@dataclass(frozen=True)
class Kept:
    """A world kept at at_ms: the engine's number for it and a copy of everything the world itself holds."""

    engine: int
    at_ms: int
    scenario: Scenario
    state: tuple[Any, ...]

    def refusal(self, scenario: Scenario) -> str:
        """Why this scenario cannot go on from here; empty when it can."""
        def before(item: Scenario) -> list[Any]:
            return [step for step in item.steps if step.at_ms < self.at_ms]

        if scenario.seed != self.scenario.seed or list(scenario.expect) != list(self.scenario.expect):
            return "its start has another seed or other expectations"
        if before(scenario) != before(self.scenario) or scenario.duration_ms < self.at_ms:
            return f"its start differs before {self.at_ms} ms"
        return ""


def overall(verdicts: Iterable[Verdict]) -> Status:
    """fail beats inconclusive beats pass; a run in which nothing was judged is inconclusive."""
    seen = {verdict.status for verdict in verdicts}
    for status in (Status.FAIL, Status.INCONCLUSIVE, Status.PASS):
        if status in seen:
            return status
    return Status.INCONCLUSIVE


def without_stand_ins(found: Iterable[Verdict], clean: Iterable[Verdict], why: str) -> list[Verdict]:
    """A judge's verdicts, held against those of its twin that saw nothing a stand-in or a stated value made.

    A pass stands as far as the twin passes too, with the twin's words; a failure stands when the twin fails alike."""
    clean, out = list(clean), []
    for verdict in found:
        twins = [other for other in clean if (other.oracle, other.status) == (verdict.oracle, verdict.status)]
        if verdict.status is Status.PASS:
            kept = twins[0] if twins else None
        elif verdict.status is Status.FAIL:
            kept = verdict if any(other.signature == verdict.signature for other in twins) else None
        else:
            kept = verdict
        out.append(kept or replace(verdict, status=Status.NOT_APPLICABLE, message=f"{why}: {verdict.message}",
                                   signature="", reason="stand_in"))
    return out


def about_stand_ins(judge: Any, found: list[Verdict], stand_ins: Iterable[str], senders: Mapping[str, str],
                    nodes: set[str], why: str) -> list[Verdict]:
    """A pass about a stand-in is none: an absence passes there because nothing ever runs.

    A judge speaks of judge.about (messages or nodes); an absence without it speaks of every node."""
    made = {name.lower(): name for name in stand_ins}
    if not made:
        return found
    about = getattr(judge, "about", ())
    if isinstance(judge, NodeAlive):
        if nodes and nodes <= set(made):
            text = f"{why}: no node of this world runs a program"
        else:
            text = f"every node with a program kept running; not judged: stand-ins {', '.join(sorted(made.values()))}"
            return [replace(v, message=text) if v.status is Status.PASS else v for v in found]
    elif about:
        owners = {name: senders.get(name.lower()) or (name.lower() if name.lower() in nodes else "") for name in about}
        hit = [name for name, owner in owners.items() if not owner or owner in made]  # unknown owner: no pass either
        if not hit:
            return found
        text = f"{why}: it is about {', '.join(hit)}"
    elif getattr(judge, "absence", False):
        text = f"{why}: it is about every node, name its messages or nodes with about"
    else:
        return found
    return [replace(v, status=Status.NOT_APPLICABLE, message=f"{text}: {v.message}", reason="stand_in")
            if v.status is Status.PASS else v for v in found]


class World:
    """One system under test. `run` executes a scenario; `open`, `advance`, `apply` and `finish` are its parts."""

    def __init__(self, manifest: Manifest, sinks: Iterable[Sink] = ()):
        self.manifest = manifest
        self.sinks = list(sinks)
        self.profile = registry.create("profile", manifest.profile)
        self.engine = registry.create("engine", manifest.engine, folder=manifest.folder, **manifest.engine_options)
        self.plant = registry.create("plant", manifest.plant, folder=manifest.folder, **manifest.plant_options)
        self._own = (self.plant, self.profile)  # a branched run works on copies of these
        self._check_clock()
        self.now_us = 0
        self._next_plant_us = 0
        self._judges: list[Any] = []
        self._twins: list[Any] = []  # the same judges, fed without what stand-ins and stated values made
        self._stand_ins: frozenset[str] = frozenset()
        self._why, self._truth_made_up = "", False
        self._senders: dict[str, str] = {}  # message -> sending node, lower case
        self._nodes: set[str] = set()

    def _check_clock(self) -> None:
        if "clock.virtual" in self.engine.capabilities:
            allowed = getattr(self.engine, "virtual_bindings", VIRTUAL_BINDINGS)  # an emulator that takes time grants
            bad = [node.name for node in self.manifest.nodes if node.binding not in allowed]
            if bad:
                raise ManifestError(f"nodes {bad} are emulated or real: they need an engine on wall-clock time")

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset(self.engine.capabilities) | self.profile.capabilities(self.engine, self.plant)

    def missing(self, scenario: Scenario) -> list[str]:
        return sorted(scenario.actions - self.capabilities)

    def open(self, scenario: Scenario) -> None:
        self.plant, self.profile = self._own
        self.now_us = self._next_plant_us = 0
        self._hash = hashlib.sha256()
        self._features = self.profile.features()
        self._judges = self._make_judges(scenario)
        self._started = time.perf_counter()
        self.plant.reset(scenario.seed)
        probes = list(self.profile.probes())
        self.engine.start(self.manifest.nodes, probes, scenario.seed)
        self._find_stand_ins(scenario, probes)
        info = {"scenario": scenario.to_dict(), "scenario_id": scenario.id, "world": self.manifest.name,
                "manifest": self.manifest.to_dict(), "programs": dict(getattr(self.engine, "program_hashes", {})),
                "reproducible": self._reproducible()}
        for sink in self.sinks:
            sink.begin(info)
        if self.manifest.nodes and self.manifest.engine != "replay":  # a replayed stream already says it
            nodes = [node.name for node in self.manifest.nodes]
            late = getattr(self.engine, "late_intervals", None)
            data = {"nodes": nodes, "late_intervals": dict(late)} if late else {"nodes": nodes}
            self._emit([Event(0, "world", self.manifest.name, data)])

    def _make_judges(self, scenario: Scenario) -> list[Any]:
        """The standing judges and one per expectation, in that order. The key `about` of a row is the world's."""
        rows = [{key: value for key, value in row.items() if key != "about"} for row in scenario.expect]
        judges = [NodeAlive(scenario), *self.profile.oracles(rows)]
        self._senders = {}
        for judge in judges:
            self._senders.update(message_senders(getattr(judge, "catalogue", {})))
        self._nodes = {node.name.lower() for node in self.manifest.nodes}
        known = {*self._senders, *self._senders.values(), *self._nodes} - {""}
        for index, row in enumerate(scenario.expect):
            if "about" in row:
                if len(judges) <= len(rows):
                    raise RuleError(f"profile {self.manifest.profile!r} gives no judge per expectation, about has none")
                judges[index - len(rows)].about = about_names(row["about"], known, f"expect[{index}] {row['check']}")
        return judges

    def _find_stand_ins(self, scenario: Scenario, probes: list[Any]) -> None:
        self._stand_ins = frozenset(getattr(self.engine, "stand_ins", ()))
        stated = sorted(getattr(self.engine, "stated", ()))
        # the plant is driven by what the probes say, so one made up value makes its whole truth made up
        self._truth_made_up = bool(stated) or any(probe.node in self._stand_ins for probe in probes)
        parts = [f"{what} {', '.join(names)}" for what, names in
                 (("stand-ins", sorted(self._stand_ins)), ("stated values", stated)) if names]
        self._why = f"depends on {' and '.join(parts)}" if parts else ""
        self._twins = self._make_judges(scenario) if parts else []

    def _reproducible(self) -> bool:
        return bool(getattr(self.engine, "reproducible", "clock.virtual" in self.engine.capabilities))

    def _real(self, item: Frame | Event) -> Frame | Event | None:
        """The item as the twins see it: None when no program or plant of this run made it."""
        if isinstance(item, Frame):
            return None if item.src in self._stand_ins else item
        if item.kind == "truth" and self._truth_made_up:
            return None
        if item.kind == "world":
            nodes = [node for node in item.data.get("nodes", ()) if node not in self._stand_ins]
            return replace(item, data={**item.data, "nodes": nodes})
        return item

    def _emit(self, items: Iterable[Frame | Event]) -> None:
        for item in items:
            signals = None
            if isinstance(item, Frame):
                self._hash.update(struct.pack("<QI", item.t_us, item.id) + item.bus.encode() + b"\0"
                                  + item.src.encode() + b"\0" + bytes([len(item.data)]) + item.data)
                signals = self.profile.decode(item)
            for listener in (*self._judges, self._features, *self.sinks):
                listener.feed(item, signals)
            if self._twins and (real := self._real(item)) is not None:
                for twin in self._twins:
                    twin.feed(real, signals)

    def apply(self, stimulus: Stimulus) -> None:
        if stimulus.action.startswith(ENGINE_PREFIXES):
            self.engine.apply(stimulus)
        else:
            self.profile.apply(self.engine, self.plant, stimulus)
        self._emit([Event(self.now_us, "stimulus", "scenario",
                          {"action": stimulus.action, "args": dict(stimulus.args), "for_ms": stimulus.for_ms})])

    def advance(self, until_us: int) -> None:
        """Run to until_us. The plant steps on its own period, always after the nodes reached that instant."""
        while self.now_us < until_us or self._next_plant_us <= self.now_us:
            if self._next_plant_us <= self.now_us:
                values = self.plant.step(self.now_us, self.profile.actuators(self.engine))
                self.profile.sensors(self.engine, self.now_us, values)
                truth = dict(self.plant.truth())
                if truth:
                    truth.update(self.profile.truth())
                    self._emit([Event(self.now_us, "truth", "plant", truth)])
                self._next_plant_us += self.plant.period_us
                continue
            target = min(until_us, self._next_plant_us)
            self._emit(self.engine.advance(target))
            self.now_us = target

    def finish(self, scenario: Scenario) -> RunResult:
        verdicts: list[Verdict] = []
        closing = getattr(self.engine, "closing_events", None)
        if closing:  # what the engine can only say once the run is over
            self._emit(closing())
        for index, judge in enumerate(self._judges):
            found = judge.finish(self.now_us)
            if self._twins:
                found = without_stand_ins(found, self._twins[index].finish(self.now_us), self._why)
                found = about_stand_ins(judge, found, self._stand_ins, self._senders, self._nodes, self._why)
            verdicts.extend(found)
        own = getattr(self.engine, "verdicts", None)
        if own:  # marked, so that a replay of this run can say them again
            verdicts += [replace(v, evidence={**v.evidence, "by": "engine"}) for v in own(self.now_us)]
        return self._result(scenario, verdicts, overall(verdicts))

    def _edge_features(self) -> frozenset[str]:
        """Code edges, where the programs of the running world carry them."""
        if "edges" not in self.engine.capabilities:
            return frozenset()

        try:
            return self.engine.edge_features()
        except RuntimeError:  # the engine has ended itself: a failed world has no edges to show
            return frozenset()

    def _result(self, scenario: Scenario, verdicts: list[Verdict], status: Status) -> RunResult:
        result = RunResult(scenario.id, self.manifest.name, status, tuple(verdicts),
                           self._features.finish() | self._edge_features(), self._hash.hexdigest()[:32], self.now_us,
                           time.perf_counter() - self._started, self._reproducible(),
                           {"name": scenario.name, "bindings": self.manifest.bindings})
        for sink in self.sinks:
            sink.end(result)
        return result

    def run(self, scenario: Scenario) -> RunResult:
        missing = self.missing(scenario)
        if missing:
            verdict = Verdict("capability", Status.NOT_APPLICABLE, 0, f"this world cannot do {missing}")
            return RunResult(scenario.id, self.manifest.name, Status.NOT_APPLICABLE, (verdict,), frozenset(), "", 0,
                             0.0, False, {"name": scenario.name, "bindings": self.manifest.bindings})
        self.open(scenario)
        return self._play(scenario, scenario.steps)

    def keep(self, scenario: Scenario, at_ms: int) -> Kept:
        """Run the scenario up to at_ms, without its actions from then on, and keep the whole world there."""
        if "branch" not in self.engine.capabilities:
            raise Unsupported("branch", "this engine cannot keep a world")
        if self.sinks:
            raise ValueError("a world with sinks cannot be kept: a branched run has no stream from zero for a sink")
        if not 0 <= at_ms <= scenario.duration_ms:
            raise ValueError(f"at_ms {at_ms} is not inside the scenario")
        self.open(scenario)
        for step in scenario.steps:
            if step.at_ms < at_ms:
                self.advance(step.at_ms * 1000)
                self.apply(step.stimulus)
        self.advance(at_ms * 1000)
        state = self._copy_state((self._hash, self._features, self._judges, self._twins, self.plant, self.profile,
                                  self.now_us, self._next_plant_us))
        return Kept(self.engine.snapshot(), at_ms, scenario, state)

    def run_from(self, kept: Kept, scenario: Scenario) -> RunResult:
        """The result `run` would give for this scenario, started from a kept world that shares its start."""
        refusal = kept.refusal(scenario)
        if refusal:
            raise ValueError(f"scenario {scenario.name!r} cannot start here: {refusal}")
        self.engine.restore(kept.engine)
        (self._hash, self._features, self._judges, self._twins, self.plant, self.profile,
         self.now_us, self._next_plant_us) = self._copy_state(kept.state)
        self._started = time.perf_counter()
        return self._play(scenario, [step for step in scenario.steps if step.at_ms >= kept.at_ms])

    def discard(self, kept: Kept) -> None:
        self.engine.discard(kept.engine)

    @staticmethod
    def _copy_state(state: tuple[Any, ...]) -> tuple[Any, ...]:
        digest, *rest = state
        try:
            return (digest.copy(), *copy.deepcopy(rest))
        except (TypeError, copy.Error) as exc:
            raise Unsupported("branch", f"the plant, the profile or a judge cannot be copied: {exc}") from exc

    def _play(self, scenario: Scenario, steps: Iterable[Any]) -> RunResult:
        try:
            for step in steps:
                self.advance(step.at_ms * 1000)
                self.apply(step.stimulus)
            self.advance(scenario.duration_ms * 1000)
        except Unsupported as exc:
            verdict = Verdict("capability", Status.NOT_APPLICABLE, self.now_us, str(exc))
            return self._result(scenario, [verdict], Status.NOT_APPLICABLE)
        except Exception as exc:
            text = f"{type(exc).__name__}: {exc}"
            verdict = Verdict("world", Status.FAIL, self.now_us, text, f"world:{type(exc).__name__}")
            self._result(scenario, [verdict], Status.FAIL)  # the sinks keep what was seen, the caller gets the error
            raise
        return self.finish(scenario)

    def close(self) -> None:
        self.engine.close()
        self.plant.close()

    def __enter__(self) -> "World":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
