# SPDX-License-Identifier: Apache-2.0
"""Tolerant, read-only reader of a campaign's state folder. Absent or half-written files are never an error."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

STALE_AFTER_S = 15.0
SAFE_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_EDGE = re.compile(r"(?:vsm|edge|state|transition|vehicle_state):(?P<a>[^>@:]+)>(?P<b>[^>@:]+)")
_MET = re.compile(r"(?:stim|stimulus):(?P<stimulus>[^@]+)@(?P<state>.+)")
_NO_STATE = {"None", "NONE"}


def safe_child(folder: Path, name: str) -> Path | None:
    """The entry `name` directly below folder, or None when the name could leave the folder."""
    if not SAFE_ID.fullmatch(name):
        return None
    try:
        # Only a listed name: Windows takes CON, NUL or "x." for a device or another file.
        if name not in os.listdir(folder):
            return None
    except OSError:
        return None
    path = folder / name
    return path if path.resolve().parent == folder.resolve() else None


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_text(path: Path, limit: int = 200_000) -> str | None:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except OSError:
        return None


def feature_counts(raw: Any) -> dict[str, int]:
    """Features with how often each was met, from a list of names or a table of names to counts or rows."""
    if isinstance(raw, Mapping) and "features" in raw:
        raw = raw["features"]
    if isinstance(raw, list):
        return {name: 1 for name in raw if isinstance(name, str)}
    if not isinstance(raw, Mapping):
        return {}
    out = {}
    for name, value in raw.items():
        if isinstance(value, Mapping):
            value = value.get("count", value.get("runs", 1))
        out[str(name)] = value if isinstance(value, int) else 1
    return out


def coverage_view(features: Mapping[str, int], allowed: list[tuple[str, str]],
                  names: Mapping[str, str] | None = None, actions: Iterable[str] = ()) -> dict[str, Any]:
    """Features by group, the state graph and the matrix of stimulus against state.

    names turns state values into names; every known state and action gets a column or row, met or not."""
    names = names or {}
    groups: dict[str, list[dict[str, Any]]] = {}
    seen: dict[tuple[str, str], int] = {}
    met: dict[tuple[str, str], int] = {}
    applied: set[str] = set()
    for name, count in sorted(features.items()):
        groups.setdefault(name.partition(":")[0] if ":" in name else "other", []).append(
            {"name": name, "count": count})
        if edge := _EDGE.fullmatch(name):
            seen[names.get(edge["a"], edge["a"]), names.get(edge["b"], edge["b"])] = count
        if pair := _MET.fullmatch(name):
            applied.add(pair["stimulus"])
            met[pair["stimulus"], names.get(pair["state"], pair["state"])] = count
    met = {pair: count for pair, count in met.items() if pair[1] not in _NO_STATE}
    states = {state for edge in (*seen, *allowed) for state in edge} | {state for _, state in met} | set(names.values())
    states -= _NO_STATE
    return {
        "total": len(features),
        "groups": groups,
        "states": sorted(states, key=_by_value(names)),
        "edges": [{"from": a, "to": b, "count": seen.get((a, b), 0),
                   "allowed": (a, b) in allowed if allowed else None}
                  for a, b in sorted(set(seen) | set(allowed)) if a not in _NO_STATE],
        "has_allowed": bool(allowed),
        "stimuli": sorted(applied | set(actions)),
        "matrix": [{"stimulus": s, "state": state, "count": count} for (s, state), count in sorted(met.items())],
    }


def _by_value(names: Mapping[str, str]):
    """States in the order of their values; a name without a known value comes last, by name."""
    value = {name: int(number) for number, name in names.items()}

    def key(state: str) -> tuple[int, int, str]:
        number = value.get(state, int(state) if state.isdigit() else None)
        return (1, 0, state) if number is None else (0, number, state)

    return key


class StateDir:
    def __init__(self, root: str | Path, clock=time.time):
        self.root = Path(root)
        self._clock = clock
        self._status: tuple[dict[str, Any], float] | None = None

    def status(self) -> tuple[dict[str, Any] | None, float | None]:
        """The last readable status and its age in seconds; a half-written file keeps the previous one."""
        path = self.root / "status.json"
        raw = read_json(path)
        if isinstance(raw, dict):
            try:
                self._status = (raw, path.stat().st_mtime)
            except OSError:
                pass
        elif not path.exists():
            self._status = None
        if self._status is None:
            return None, None
        return self._status[0], max(0.0, self._clock() - self._status[1])

    def history(self, limit: int = 600) -> list[dict[str, Any]]:
        rows = []
        try:
            with (self.root / "history.jsonl").open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        rows.append(row)
        except OSError:
            return []
        if len(rows) <= limit:
            return rows
        step = len(rows) / (limit - 1)
        return [rows[int(index * step)] for index in range(limit - 1)] + [rows[-1]]

    def features(self) -> dict[str, int]:
        return feature_counts(read_json(self.root / "coverage.json"))

    def corpus_size(self) -> int:
        return sum(1 for _ in (self.root / "corpus").glob("*.yaml"))

    def findings(self) -> list[dict[str, Any]]:
        try:
            folders = [path for path in (self.root / "findings").iterdir() if path.is_dir()]
        except OSError:
            return []
        rows = [row for folder in folders if (row := self._finding_row(folder)) is not None]
        return sorted(rows, key=lambda row: str(row.get("first_seen", "")), reverse=True)

    def finding(self, key: str) -> dict[str, Any] | None:
        folder = safe_child(self.root / "findings", key)
        if folder is None or (row := self._finding_row(folder)) is None:
            return None
        row["scenario"] = read_text(folder / "scenario.yaml")
        row["original"] = read_text(folder / "original.yaml")
        row["scenario_file"] = str(folder / "scenario.yaml")
        return row

    @staticmethod
    def _finding_row(folder: Path) -> dict[str, Any] | None:
        raw = read_json(folder / "finding.json")
        if not isinstance(raw, dict):
            return None
        return {**raw, "key": folder.name}
