# SPDX-License-Identifier: Apache-2.0
"""What the replay and the live page show: a run's stream sorted into time lines and series of recorded values."""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Mapping
from typing import Any

from xil.contract import Event, Frame

_STATE_SIGNAL = (re.compile(r"vehicle.*\.(state|mode)$", re.I), re.compile(r"(\.|_)(state|mode)$", re.I))
Points = list[tuple[int, float]]


def state_signal(names: list[str]) -> str | None:
    """The signal whose changes are shown on the time line."""
    for pattern in _STATE_SIGNAL:
        found = [name for name in sorted(names) if pattern.search(name)]
        if found:
            return found[0]
    return None


def thin(points: Points, limit: int) -> Points:
    """At most about `limit` points; each kept point is a recorded one (first, lowest, highest, last per slot)."""
    if len(points) <= limit:
        return points
    start, span = points[0][0], max(1, points[-1][0] - points[0][0])
    slots = max(1, limit // 4)
    buckets: dict[int, Points] = {}
    for point in points:
        buckets.setdefault((point[0] - start) * slots // (span + 1), []).append(point)
    out: Points = []
    for bucket in buckets.values():
        keep = {bucket[0], min(bucket, key=lambda p: p[1]), max(bucket, key=lambda p: p[1]), bucket[-1]}
        out.extend(sorted(keep))
    return out


def _add(series: dict[str, Points], name: str, t_us: int, value: float) -> None:
    points = series.setdefault(name, [])
    if not points or points[-1][1] != value:
        points.append((t_us, value))


def _cut(points: Points, before_us: int) -> None:
    """Drop old points but keep the one that still holds at before_us."""
    index = bisect_left(points, (before_us,)) - 1
    if index > 0:
        points[:] = points[index:]


class Collector:
    """Series keep a point only where the value changes: a value holds until the next point."""

    def __init__(self) -> None:
        self.signals: dict[str, Points] = {}
        self.truth: dict[str, Points] = {}
        self.stimuli: list[dict[str, Any]] = []
        self.verdicts: list[dict[str, Any]] = []
        self.notes: list[dict[str, Any]] = []
        self.first_us: int | None = None
        self.end_us = 0
        self.frames = 0
        self._timing: dict[str, Any] | None = None

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None:
        self.first_us = item.t_us if self.first_us is None else self.first_us
        self.end_us = max(self.end_us, item.t_us)
        if isinstance(item, Frame):
            self.frames += 1
            for name, value in (signals or {}).items():
                _add(self.signals, name, item.t_us, value)
        elif item.kind == "truth":
            for name, value in item.data.items():
                if isinstance(value, (int, float)):
                    _add(self.truth, name, item.t_us, float(value))
        elif item.kind == "stimulus":
            self.stimuli.append({"t_us": item.t_us, **item.data})
        elif item.kind == "verdict":
            self.verdicts.append({"t_us": item.t_us, "oracle": item.source, **item.data})
        else:
            note = {"t_us": item.t_us, "kind": item.kind, "source": item.source, "data": dict(item.data)}
            # The wall-clock engine repeats its summary; only the newest is worth a line.
            if "timing" in item.data:
                if self._timing in self.notes:
                    self.notes.remove(self._timing)
                self._timing = note
            self.notes.append(note)

    def prune(self, before_us: int) -> None:
        for points in (*self.signals.values(), *self.truth.values()):
            _cut(points, before_us)
        for rows in (self.stimuli, self.verdicts, self.notes):
            rows[:] = [row for row in rows if row["t_us"] >= before_us]
        self.first_us = max(before_us, self.first_us or 0)

    def view(self, wanted: list[str] | None = None, limit: int = 2000) -> dict[str, Any]:
        """Everything a page needs; signal series only for the wanted names."""
        state = state_signal(list(self.signals))
        changes = self.signals.get(state, []) if state else []
        return {
            "start_us": self.first_us or 0, "end_us": self.end_us, "frames": self.frames,
            "signal_names": sorted(self.signals), "state_signal": state,
            "states": [{"t_us": t, "value": v} for t, v in changes[:limit]],
            "signals": {name: thin(self.signals[name], limit) for name in wanted or [] if name in self.signals},
            "truth": {name: thin(points, limit) for name, points in self.truth.items()},
            "stimuli": self.stimuli[:limit], "verdicts": self.verdicts[:limit], "notes": self.notes[-200:],
        }
