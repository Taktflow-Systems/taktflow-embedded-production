# SPDX-License-Identifier: Apache-2.0
"""A two-node system in pure Python with one switchable defect: the platform's own test object."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from xil.contract import Event, Frame, NodeSpec, Probe, Status, Stimulus, Unsupported, Verdict

OFF, RUN, SAFE = 0, 1, 2
CTL, MON = 0x10, 0x20


class ToyEngine:
    """ctl sends its state every 10 ms, mon a heartbeat every 50 ms; ctl goes SAFE 150 ms after the last heartbeat.

    With bug=True ctl misses the loss when its duty is above 80 at that moment."""

    capabilities = frozenset({"clock.virtual", "bus.drop", "node.kill", "branch"})

    def __init__(self, folder=None, bug: bool = False):
        self.bug = bug
        self._kept: dict[int, dict[str, Any]] = {}

    def start(self, nodes: Sequence[NodeSpec], probes: Sequence[Probe], seed: int) -> None:
        self.s: dict[str, Any] = {"t": 0, "state": OFF, "duty": 0, "count": 0, "heard": 0, "drop": {},
                                  "dead": False, "news": []}

    def advance(self, until_us: int) -> list[Frame | Event]:
        s = self.s
        out, s["news"] = list(s["news"]), []
        while s["t"] + 1000 <= until_us:
            s["t"] += 1000
            t = s["t"]
            if t % 50_000 == 0 and not s["dead"] and s["drop"].get(MON, 0) <= t:
                out.append(Frame(t, "can0", MON, b"\x01", "mon"))
                s["heard"] = t
            if s["state"] == OFF and t >= 100_000:
                s["state"] = RUN
            if s["state"] == RUN and t - s["heard"] > 150_000 and not (self.bug and s["duty"] > 80):
                s["state"] = SAFE
            if t % 10_000 == 0:
                s["count"] = (s["count"] + 1) & 0xFF
                out.append(Frame(t, "can0", CTL, bytes([s["state"], self._duty(), s["count"]]), "ctl"))
        return out

    def _duty(self) -> int:
        return self.s["duty"] if self.s["state"] == RUN else 0

    def send(self, bus: str, can_id: int, data: bytes, *, to: Sequence[str] = ()) -> None:
        """The toy nodes listen to nothing."""

    def datagram(self, node: str, port: int, payload: bytes) -> None:
        self.s["duty"] = payload[0]

    def probe(self, key: str) -> tuple[float, ...]:
        return (float({"ctl.duty": self._duty(), "ctl.state": self.s["state"]}[key]),)

    def apply(self, stimulus: Stimulus) -> None:
        s = self.s
        if stimulus.action == "bus.drop":
            s["drop"][int(stimulus.args["id"])] = s["t"] + stimulus.for_ms * 1000 if stimulus.for_ms else 1 << 62
        elif stimulus.action == "node.kill" and stimulus.args.get("node") == "mon":
            s["dead"] = True
            s["news"].append(Event(s["t"], "node", "mon", {"state": "exited", "code": -9}))
        else:
            raise Unsupported(stimulus.action, str(dict(stimulus.args)))

    def snapshot(self) -> int:
        import copy

        key = len(self._kept) + 1
        self._kept[key] = copy.deepcopy(self.s)
        return key

    def restore(self, snapshot: int) -> None:
        import copy

        self.s = copy.deepcopy(self._kept[snapshot])

    def discard(self, snapshot: int) -> None:
        self._kept.pop(snapshot, None)

    def close(self) -> None:
        self._kept.clear()


class ToyPlant:
    capabilities = frozenset({"plant.stall"})
    period_us = 10_000

    def __init__(self, folder=None):
        self.reset(1)

    def reset(self, seed: int) -> None:
        self.speed, self.stalled = 0.0, False

    def step(self, t_us: int, actuators: Mapping[str, float]) -> Mapping[str, float]:
        target = 0.0 if self.stalled else actuators.get("duty", 0.0)
        self.speed += (target - self.speed) * 0.05
        return {"speed": self.speed}

    def truth(self) -> Mapping[str, float]:
        return {"speed": round(self.speed, 3)}

    def apply(self, stimulus: Stimulus) -> None:
        if stimulus.action != "plant.stall":
            raise Unsupported(stimulus.action)
        self.stalled = True

    def close(self) -> None:
        """Nothing to close."""


class _SafeOnLoss:
    name = "safe_on_loss"

    def __init__(self, limit_us: int = 200_000):
        self.limit_us, self.heard, self.bad, self.seen = limit_us, None, None, False

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None:
        if not isinstance(item, Frame):
            return
        if item.id == MON:
            self.heard = item.t_us
        elif self.heard is not None and item.t_us - self.heard > self.limit_us:
            self.seen = True
            if item.data[0] == RUN and self.bad is None:
                self.bad = Verdict(self.name, Status.FAIL, item.t_us, "ctl still in RUN after the heartbeat was lost",
                                   f"{self.name}:RUN", "TOY-1")

    def finish(self, t_us: int) -> Sequence[Verdict]:
        if self.bad:
            return [self.bad]
        status = Status.PASS if self.seen else Status.NOT_APPLICABLE
        return [Verdict(self.name, status, t_us, "loss handled" if self.seen else "no loss happened")]


class _StateReached:
    def __init__(self, wanted: int):
        self.name, self.wanted, self.hit, self.any = "state_reached", wanted, False, False

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None:
        if isinstance(item, Frame) and item.id == CTL:
            self.any = True
            self.hit = self.hit or item.data[0] == self.wanted

    def finish(self, t_us: int) -> Sequence[Verdict]:
        status = Status.PASS if self.hit else Status.FAIL if self.any else Status.INCONCLUSIVE
        return [Verdict(self.name, status, t_us, f"state {self.wanted}", f"{self.name}:{self.wanted}")]


class _ToyFeatures:
    def __init__(self):
        self.last, self.found = None, set()

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None:
        if isinstance(item, Frame) and item.id == CTL:
            state, duty = item.data[0], item.data[1]
            if state != self.last:
                self.found.add(f"edge:{self.last}>{state}")
                self.last = state
            self.found.add(f"duty:{duty // 20}")
        elif isinstance(item, Event) and item.kind == "stimulus":
            self.found.add(f"stimulus:{item.data['action']}@{self.last}")

    def finish(self) -> frozenset[str]:
        return frozenset(self.found)


class ToyProfile:
    name = "toy"

    def probes(self) -> Sequence[Probe]:
        return [Probe("ctl", "duty"), Probe("ctl", "state")]

    def actuators(self, engine) -> Mapping[str, float]:
        return {"duty": engine.probe("ctl.duty")[0]}

    def sensors(self, engine, t_us: int, values: Mapping[str, float]) -> None:
        """The toy nodes have no sensors."""

    def capabilities(self, engine, plant) -> frozenset[str]:
        return frozenset({"driver.pedal"}) | plant.capabilities

    def apply(self, engine, plant, stimulus: Stimulus) -> None:
        if stimulus.action == "driver.pedal":
            engine.datagram("ctl", 1, bytes([int(stimulus.args["pct"])]))
        else:
            plant.apply(stimulus)

    def decode(self, frame: Frame) -> Mapping[str, float] | None:
        if frame.id != CTL:
            return None
        return {"Ctl.State": float(frame.data[0]), "Ctl.Duty": float(frame.data[1])}

    def oracles(self, expectations: Sequence[Mapping[str, Any]]):
        extra = []
        for row in expectations:
            if row["check"] != "state_reached":
                raise ValueError(f"unknown check {row['check']!r}")
            extra.append(_StateReached(int(row["state"])))
        return [_SafeOnLoss(), *extra]

    def features(self) -> _ToyFeatures:
        return _ToyFeatures()

    def truth(self) -> Mapping[str, float]:
        return {}

    def action_space(self) -> Mapping[str, Mapping[str, Any]]:
        return {"driver.pedal": {"pct": {"min": 0, "max": 100, "step": 5}},
                "bus.drop": {"id": {"choices": [MON]}, "for_ms": {"min": 50, "max": 1000, "step": 50}},
                "node.kill": {"node": {"choices": ["mon"]}},
                "plant.stall": {}}


def toy_manifest(bug: bool = False) -> dict[str, Any]:
    return {"schema": "xil.world/1", "name": "toy", "profile": "toy",
            "engine": {"kind": "toy", "options": {"bug": bug}}, "plant": {"kind": "toy"},
            "nodes": {"ctl": {"binding": "model"}, "mon": {"binding": "model"}}}
