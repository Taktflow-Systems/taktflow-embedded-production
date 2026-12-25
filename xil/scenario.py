# SPDX-License-Identifier: Apache-2.0
"""Scenario xil.scenario/1: one test description for every world, from pure software to the bench."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from xil.contract import Stimulus
from xil.explore.files import write_text

SCHEMA = "xil.scenario/1"
MAX_DURATION_MS = 600_000
_TOP = {"schema", "name", "seed", "duration_ms", "steps", "expect", "verifies", "notes"}
_STEP = {"at_ms", "do", "with", "for_ms"}
_EXPECT_REQUIRED = {"check"}


class ScenarioError(ValueError):
    """The text is not a valid scenario; the message names the key."""


@dataclass(frozen=True)
class Step:
    at_ms: int
    stimulus: Stimulus


@dataclass(frozen=True)
class Scenario:
    name: str
    duration_ms: int
    steps: tuple[Step, ...] = ()
    expect: tuple[Mapping[str, Any], ...] = ()
    seed: int = 1
    verifies: tuple[str, ...] = ()
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        steps = []
        for step in self.steps:
            row: dict[str, Any] = {"at_ms": step.at_ms, "do": step.stimulus.action}
            if step.stimulus.args:
                row["with"] = dict(step.stimulus.args)
            if step.stimulus.for_ms:
                row["for_ms"] = step.stimulus.for_ms
            steps.append(row)
        out: dict[str, Any] = {"schema": SCHEMA, "name": self.name, "seed": self.seed,
                               "duration_ms": self.duration_ms, "steps": steps,
                               "expect": [dict(row) for row in self.expect]}
        if self.verifies:
            out["verifies"] = list(self.verifies)
        if self.notes:
            out["notes"] = self.notes
        return out

    @property
    def id(self) -> str:
        """Hash of what the run does. Name, notes and requirement tags do not change it."""
        body = {key: value for key, value in self.to_dict().items() if key not in ("name", "notes", "verifies")}
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]

    @property
    def actions(self) -> frozenset[str]:
        return frozenset(step.stimulus.action for step in self.steps)

    def with_steps(self, steps) -> "Scenario":
        return replace(self, steps=tuple(sorted(steps, key=lambda step: step.at_ms)))


def _whole(value: Any, where: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ScenarioError(f"{where} must be a whole number from {low} to {high}, not {value!r}")
    return value


def _known(table: Any, allowed: set[str], where: str) -> Mapping[str, Any]:
    if not isinstance(table, Mapping):
        raise ScenarioError(f"{where} must be a table")
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ScenarioError(f"{where}: unknown key(s) {unknown}")
    return table


def from_dict(raw: Mapping[str, Any]) -> Scenario:
    """Strict reader: an unknown key is an error, so a misspelt check can never pass silently."""
    _known(raw, _TOP, "scenario")
    if raw.get("schema") != SCHEMA:
        raise ScenarioError(f"schema must be {SCHEMA!r}, not {raw.get('schema')!r}")
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise ScenarioError("name must be a non-empty text")
    duration = _whole(raw.get("duration_ms"), "duration_ms", 1, MAX_DURATION_MS)
    steps = []
    for index, row in enumerate(raw.get("steps") or []):
        where = f"steps[{index}]"
        _known(row, _STEP, where)
        action = row.get("do")
        if not isinstance(action, str) or "." not in action:
            raise ScenarioError(f"{where}.do must be a dotted action name, not {action!r}")
        args = row.get("with") or {}
        if not isinstance(args, Mapping):
            raise ScenarioError(f"{where}.with must be a table")
        at_ms = _whole(row.get("at_ms"), f"{where}.at_ms", 0, duration)
        for_ms = _whole(row.get("for_ms", 0), f"{where}.for_ms", 0, MAX_DURATION_MS)
        steps.append(Step(at_ms, Stimulus(action, dict(args), for_ms)))
    expect = []
    for index, row in enumerate(raw.get("expect") or []):
        if not isinstance(row, Mapping) or not _EXPECT_REQUIRED <= set(row):
            raise ScenarioError(f"expect[{index}] must be a table with the key 'check'")
        expect.append(dict(row))
    verifies = raw.get("verifies") or []
    if not isinstance(verifies, list) or not all(isinstance(item, str) for item in verifies):
        raise ScenarioError("verifies must be a list of requirement ids")
    return Scenario(name, duration, tuple(sorted(steps, key=lambda step: step.at_ms)), tuple(expect),
                    _whole(raw.get("seed", 1), "seed", 0, 2**32 - 1), tuple(verifies), str(raw.get("notes", "")))


def load(path: str | Path) -> Scenario:
    import yaml

    text = Path(path).read_text(encoding="utf-8")
    raw = json.loads(text) if str(path).endswith(".json") else yaml.safe_load(text)
    try:
        return from_dict(raw)
    except ScenarioError as exc:
        raise ScenarioError(f"{path}: {exc}") from exc


def dump(scenario: Scenario, path: str | Path) -> None:
    import yaml

    data = scenario.to_dict()
    text = json.dumps(data, indent=2) if str(path).endswith(".json") else yaml.safe_dump(data, sort_keys=False)
    write_text(Path(path), text)  # atomic: a killed campaign must not leave half a scenario
