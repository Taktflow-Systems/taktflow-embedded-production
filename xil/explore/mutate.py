# SPDX-License-Identifier: Apache-2.0
"""Random and mutated scenarios from a profile's action space. All choices come from one random.Random."""

from __future__ import annotations

import random
from collections.abc import Mapping
from typing import Any

from xil.contract import Stimulus
from xil.scenario import MAX_DURATION_MS, Scenario, Step

GRID_MS = 10
FOR_MS = "for_ms"


def _number(spec: Mapping[str, Any], index: int) -> float | int:
    value = min(spec["min"] + index * spec.get("step", 1), spec["max"])
    return value if isinstance(value, int) else round(value, 6)


def _steps_in(spec: Mapping[str, Any]) -> int:
    span = (spec["max"] - spec["min"]) / spec.get("step", 1)
    return int(span) if span == int(span) else int(span) + 1


def draw(spec: Mapping[str, Any], rng: random.Random) -> Any:
    if "choices" in spec:
        return rng.choice(list(spec["choices"]))
    return _number(spec, rng.randint(0, _steps_in(spec)))


def nudge(spec: Mapping[str, Any], value: Any, rng: random.Random) -> Any:
    """Another value: a boundary, a small step from the old one, or (choices) a different choice."""
    if "choices" in spec:
        others = [choice for choice in spec["choices"] if choice != value]
        return rng.choice(others) if others else value
    if rng.random() < 0.4 or not isinstance(value, (int, float)):
        return rng.choice([spec["min"], spec["max"]])
    moved = value + rng.choice([-2, -1, 1, 2]) * spec.get("step", 1)
    moved = min(max(moved, spec["min"]), spec["max"])
    return moved if isinstance(moved, int) else round(moved, 6)


class Mutator:
    """Actions happen from settle_ms on, inside a window of window_ms."""

    def __init__(self, space: Mapping[str, Mapping[str, Any]], rng: random.Random, settle_ms: int = 0,
                 window_ms: int = 5000, max_steps: int = 12):
        if not space:
            raise ValueError("the action space is empty: nothing can be explored")
        self.space = {action: space[action] for action in sorted(space)}
        self.rng = rng
        self.settle_ms = settle_ms
        self.duration_ms = min(settle_ms + window_ms, MAX_DURATION_MS)
        self.max_steps = max_steps

    def _time(self, floor_ms: int = 0) -> int:
        return self.rng.randrange(max(self.settle_ms, floor_ms), self.duration_ms + 1, GRID_MS)

    def _step(self, floor_ms: int = 0) -> Step:
        action = self.rng.choice(list(self.space))
        spec = self.space[action]
        args = {name: draw(spec[name], self.rng) for name in sorted(spec) if name != FOR_MS}
        for_ms = int(draw(spec[FOR_MS], self.rng)) if FOR_MS in spec else 0
        return Step(self._time(floor_ms), Stimulus(action, args, for_ms))

    def _scenario(self, steps: list[Step], duration_ms: int, seed: int = 1) -> Scenario:
        kept = tuple(sorted(steps[: self.max_steps], key=lambda step: step.at_ms))
        duration = max([duration_ms, *(step.at_ms for step in kept)])
        name = f"explore-{Scenario('explore', duration, kept, seed=seed).id}"
        return Scenario(name, duration, kept, seed=seed)

    def random(self) -> Scenario:
        count = self.rng.randint(1, min(5, self.max_steps))
        return self._scenario([self._step() for _ in range(count)], self.duration_ms)

    def mutate(self, parent: Scenario, other: Scenario | None = None) -> Scenario:
        """A child without expectations: they belong to the parent's exact actions."""
        steps = list(parent.steps)
        if other is not None and self.rng.random() < 0.2:
            steps = self._splice(steps, list(other.steps))
        self._cut(steps, self.max_steps)  # a splice may be too long
        for _ in range(self.rng.randint(1, 3)):
            self._change(steps)
        if not steps:
            steps = [self._step()]
        return self._scenario(steps, max(parent.duration_ms, self.duration_ms), parent.seed)

    def branch_point(self) -> int:
        """An instant of the first three quarters of the window, so that a future has room to act."""
        return self.rng.randrange(self.settle_ms, self.settle_ms + (self.duration_ms - self.settle_ms) * 3 // 4 + 1,
                                  GRID_MS)

    def future(self, parent: Scenario | None, at_ms: int) -> Scenario:
        """A scenario that equals the parent before at_ms and is new from there on."""
        steps = list(parent.steps) if parent else []
        start = [step for step in steps if step.at_ms < at_ms][: self.max_steps - 1]
        tail = [step for step in steps if step.at_ms >= at_ms]
        if parent is None:
            tail = [self._step(at_ms) for _ in range(self.rng.randint(1, min(5, self.max_steps)))]
        else:
            self._cut(tail, self.max_steps - len(start))
            for _ in range(self.rng.randint(1, 3)):
                self._change(tail, at_ms, self.max_steps - len(start))
        duration = max(self.duration_ms, parent.duration_ms if parent else 0)
        return self._scenario(start + tail, duration, parent.seed if parent else 1)

    def _splice(self, first: list[Step], second: list[Step]) -> list[Step]:
        cut = self._time()
        return [s for s in first if s.at_ms < cut] + [s for s in second if s.at_ms >= cut]

    def _cut(self, steps: list[Step], most: int) -> None:
        while len(steps) > most:
            steps.pop(self.rng.randrange(len(steps)))

    def _change(self, steps: list[Step], floor_ms: int = 0, room: int | None = None) -> None:
        if not steps:
            steps.append(self._step(floor_ms))
            return
        kinds = ["move", "add", "add", "drop", "duplicate", "value", "value", "for_ms"]
        if len(steps) >= (self.max_steps if room is None else room):  # an added step would be cut off again
            kinds = [kind for kind in kinds if kind not in ("add", "duplicate")]
        kind = self.rng.choice(kinds)
        index = self.rng.randrange(len(steps))
        step = steps[index]
        if kind == "add":
            steps.append(self._step(floor_ms))
        elif kind == "drop" and len(steps) > 1:
            steps.pop(index)
        elif kind == "duplicate":
            steps.append(Step(self._time(floor_ms), step.stimulus))
        elif kind == "value" and self._revalue(steps, index):
            return
        elif kind == "for_ms" and FOR_MS in self.space.get(step.stimulus.action, {}):
            spec = self.space[step.stimulus.action]
            value = int(nudge(spec[FOR_MS], step.stimulus.for_ms, self.rng))
            # A step written by hand may lack an argument that a duration needs, like the period of an injector.
            missing = {name: draw(spec[name], self.rng) for name in sorted(spec)
                       if name != FOR_MS and name not in step.stimulus.args}
            steps[index] = Step(step.at_ms, Stimulus(step.stimulus.action, {**step.stimulus.args, **missing}, value))
        else:
            steps[index] = Step(self._time(floor_ms), step.stimulus)

    def _revalue(self, steps: list[Step], index: int) -> bool:
        step = steps[index]
        spec = self.space.get(step.stimulus.action, {})
        names = [name for name in sorted(step.stimulus.args) if name in spec]
        if not names:
            return False
        name = self.rng.choice(names)
        args = {**step.stimulus.args, name: nudge(spec[name], step.stimulus.args[name], self.rng)}
        steps[index] = Step(step.at_ms, Stimulus(step.stimulus.action, args, step.stimulus.for_ms))
        return True
