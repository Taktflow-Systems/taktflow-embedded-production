# SPDX-License-Identifier: Apache-2.0
"""Engine "replay": a stored run played back by time, so that judges and views see old data again."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from xil.contract import Event, Frame, NodeSpec, Probe, RunResult, Status, Stimulus, Unsupported, Verdict
from xil.record.store import StoredRun, load_run
from xil.scenario import Scenario
from xil.world import Manifest, World

NEVER_US = 1 << 62


class ReplayEngine:
    """Gives the stored frames and events, truth and stimulus included, in their stored order. It drives nothing."""

    capabilities = frozenset({"replay"})

    def __init__(self, folder=None, run: str | Path = ""):
        self.stored = load_run(Path(folder or ".") / run)
        self._items: list[Frame | Event] = []
        self._next = 0
        self._counts: dict[str, int] = {}
        self.stand_ins: frozenset[str] = frozenset()
        self.stated: frozenset[str] = frozenset()

    def start(self, nodes: Sequence[NodeSpec], probes: Sequence[Probe], seed: int) -> None:
        self._items, self._next = self.stored.items(), 0
        self._counts = {probe.key: probe.count for probe in probes}
        logs = [item for item in self._items if isinstance(item, Event) and item.kind == "log"]
        self.stand_ins = frozenset(item.source for item in logs if "stand_in" in item.data)
        self.stated = frozenset(key for item in logs for key in item.data.get("stated", ()))

    def verdicts(self, t_us: int) -> list[Verdict]:
        """What the engine of the stored run said about it; no judge can see that in the stream."""
        return [v for v in self.stored.result().verdicts if v.evidence.get("by") == "engine"]

    def advance(self, until_us: int) -> list[Frame | Event]:
        first = self._next
        while self._next < len(self._items) and self._items[self._next].t_us <= until_us:
            self._next += 1
        return self._items[first:self._next]

    def send(self, bus: str, can_id: int, data: bytes, *, to: Sequence[str] = ()) -> None:
        """Nobody listens in a replay."""

    def datagram(self, node: str, port: int, payload: bytes) -> None:
        """Nobody listens in a replay."""

    def probe(self, key: str) -> tuple[float, ...]:
        """Zeros: a plain World asks for actuators, and the plant of a replay ignores them."""
        return (0.0,) * self._counts[key]

    def apply(self, stimulus: Stimulus) -> None:
        raise Unsupported(stimulus.action, "a replay cannot change what happened")

    def close(self) -> None:
        self._items = []


def replay_manifest(run: StoredRun, profile: str) -> Manifest:
    """The plant is "none" with a period so long that it steps once, at time 0, with an empty truth."""
    return Manifest(run.record["world"], profile, "replay", "none", (), {"run": str(run.folder.resolve())},
                    {"period_us": NEVER_US})


def replay_scenario(run: StoredRun) -> Scenario:
    """The stored scenario without steps: its stimulus events come from the stream."""
    return replace(run.scenario, steps=())


class _ReplayWorld(World):
    """No plant at all, so the judges see exactly the stored stream."""

    def advance(self, until_us: int) -> None:
        self._emit(self.engine.advance(until_us))
        self.now_us = until_us


def differences(old: RunResult, new: RunResult) -> list[str]:
    """What a replay says differently from the stored run; empty when verdicts and hash are equal."""
    def rows(result: RunResult) -> Counter:
        return Counter((v.oracle, v.status.value, v.signature) for v in result.verdicts)

    out = []
    if old.trace_hash != new.trace_hash:
        out.append(f"trace hash: stored {old.trace_hash or '-'}, now {new.trace_hash or '-'}")
    if old.status is not new.status:
        out.append(f"status: stored {old.status.value}, now {new.status.value}")
    for title, gone in (("only stored", rows(old) - rows(new)), ("only now", rows(new) - rows(old))):
        out.extend(f"{title}: {status} {oracle} {signature}".rstrip() for oracle, status, signature in sorted(gone))
    return out


def judge(run: str | Path, profile: str) -> RunResult:
    """Judge a stored run again. A run the world could not do keeps its verdicts: there is nothing to judge."""
    stored = load_run(run)
    old = stored.result()
    if any(v.oracle == "capability" and v.status is Status.NOT_APPLICABLE for v in old.verdicts):
        return old
    scenario = replay_scenario(stored)
    with _ReplayWorld(replay_manifest(stored, profile)) as world:
        world.open(scenario)
        world.advance(old.simulated_us)
        # on wall-clock time a last item may be stamped after the end
        world._emit(world.engine.advance(NEVER_US))
        result = world.finish(scenario)
    if any(v.oracle == "world" for v in old.verdicts):  # no judge can produce it again
        result = replace(result, status=old.status, verdicts=old.verdicts)
    return replace(result, scenario_id=old.scenario_id, reproducible=old.reproducible, info=old.info)
