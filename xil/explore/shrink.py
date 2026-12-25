# SPDX-License-Identifier: Apache-2.0
"""Delta debugging: the smallest scenario that still fails with the same signature."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from xil.contract import Stimulus
from xil.scenario import Scenario, Step


class _Out(Exception):
    """The run budget is used up or a stop was asked."""


class _Search:
    def __init__(self, scenario: Scenario, fails: Callable[[Scenario], bool], max_runs: int,
                 stop: Callable[[], bool]):
        self.best, self.fails, self.max_runs, self.stop = scenario, fails, max_runs, stop
        self.runs = 0
        self.tried = {scenario.id}

    def attempt(self, candidate: Scenario) -> bool:
        """Keep the candidate when it still fails. A candidate is run once only."""
        if candidate.id in self.tried:
            return False
        if self.runs >= self.max_runs or self.stop():
            raise _Out
        self.tried.add(candidate.id)
        self.runs += 1
        if not self.fails(candidate):
            return False
        self.best = candidate
        return True

    def steps(self) -> None:
        """ddmin: take out ever smaller blocks of actions until no single action can go."""
        size = max(1, len(self.best.steps) // 2)
        while self.best.steps:
            smaller = False
            start = 0
            while start < len(self.best.steps):
                rest = self.best.steps[:start] + self.best.steps[start + size:]
                if self.attempt(self.best.with_steps(rest)):
                    smaller = True
                else:
                    start += size
            if size == 1 and not smaller:
                return
            size = max(1, size // 2)

    def step_to(self, index: int, step: Step) -> bool:
        steps = self.best.steps[:index] + (step,) + self.best.steps[index + 1:]
        return self.attempt(self.best.with_steps(steps))


def _lower(spec: Mapping[str, Any], value: Any) -> list[Any]:
    """Simpler values to try, simplest first: the minimum, then points between it and the value."""
    if "min" not in spec or not isinstance(value, (int, float)) or value <= spec["min"]:
        return []
    step = spec.get("step", 1)
    count = int((value - spec["min"]) / step)
    marks = sorted({0, count // 2, count * 3 // 4, max(count - 1, 0)})
    out = [spec["min"] + mark * step for mark in marks]
    return [v if isinstance(v, int) else round(v, 6) for v in out if v < value]


def _values(search: _Search, space: Mapping[str, Mapping[str, Any]]) -> None:
    for index in range(len(search.best.steps)):
        # A new value never moves a step: the order is by time, which stays.
        spec = space.get(search.best.steps[index].stimulus.action, {})
        for name in sorted(search.best.steps[index].stimulus.args):
            old = search.best.steps[index]
            for value in _lower(spec.get(name, {}), old.stimulus.args[name]):
                args = {**old.stimulus.args, name: value}
                if search.step_to(index, Step(old.at_ms, Stimulus(old.stimulus.action, args, old.stimulus.for_ms))):
                    break
        old = search.best.steps[index]
        for value in _lower(spec.get("for_ms", {}), old.stimulus.for_ms):
            if search.step_to(index, Step(old.at_ms, Stimulus(old.stimulus.action, old.stimulus.args, int(value)))):
                break


def _times(search: _Search, settle_ms: int) -> None:
    """Earlier actions and a shorter run."""
    for index in range(len(search.best.steps)):
        step = search.best.steps[index]
        for at_ms in (settle_ms, (settle_ms + step.at_ms) // 20 * 10):
            if settle_ms <= at_ms < step.at_ms and search.step_to(index, Step(at_ms, step.stimulus)):
                break
    last = max((step.at_ms for step in search.best.steps), default=settle_ms)
    held = max((step.at_ms + step.stimulus.for_ms for step in search.best.steps), default=last)
    for duration in sorted({end + tail for end in (last, held) for tail in (100, 300, 500, 1000, 2000)}):
        if duration >= search.best.duration_ms or search.attempt(replace(search.best, duration_ms=duration)):
            return


def shrink(scenario: Scenario, fails: Callable[[Scenario], bool], space: Mapping[str, Mapping[str, Any]],
           max_runs: int = 200, settle_ms: int = 0,
           stop: Callable[[], bool] = lambda: False) -> tuple[Scenario, int]:
    """Returns the smallest failing scenario found and the number of runs used. `scenario` must fail."""
    search = _Search(scenario, fails, max_runs, stop)
    try:
        search.steps()
        _values(search, space)
        _times(search, settle_ms)
        search.steps()
    except _Out:
        pass
    return search.best, search.runs
