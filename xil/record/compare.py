# SPDX-License-Identifier: Apache-2.0
"""Compare two stored runs: state changes, signal distances, message counts and cycle times, verdicts."""

from __future__ import annotations

import fnmatch
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from xil import registry
from xil.contract import Frame
from xil.record.store import RunError, StoredRun, load_run

Series = list[tuple[int, float]]


@dataclass(frozen=True)
class Tolerances:
    """states: signals compared as a sequence of changes. All other signals are compared by distance.

    signals gives the largest allowed distance per signal, default for the rest; ignore holds name patterns.
    align None shifts run b onto run a by their first common state change when either ran on wall-clock time.
    Frame counts per identifier may differ: a cyclic message by message_slack or message_share of the count,
    any other by event_slack; sent in one run only is always a difference. Cyclic is what kept a steady cycle."""

    states: tuple[str, ...] = ()
    state_time_ms: float = 20.0
    signals: Mapping[str, float] = field(default_factory=dict)
    default: float = 0.0
    align: bool | None = None
    ignore: tuple[str, ...] = ()
    message_slack: int = 3
    message_share: float = 0.05
    event_slack: int = 1


@dataclass(frozen=True)
class Comparison:
    """Times are milliseconds from the start of run a; offset_ms was taken from run b's times."""

    offset_ms: float
    state_differences: list[dict[str, Any]]
    state_time_ms: dict[str, float]
    signals: dict[str, dict[str, Any]]
    only_in_a: list[str]
    only_in_b: list[str]
    messages: dict[str, dict[str, Any]]
    verdicts: list[dict[str, Any]]
    frames_compared: bool
    first_frame: dict[str, Any] | None

    @property
    def first_state_difference(self) -> dict[str, Any] | None:
        return self.state_differences[0] if self.state_differences else None

    @property
    def outside(self) -> list[str]:
        return sorted(name for name, row in self.signals.items() if not row["ok"])

    @property
    def outside_messages(self) -> list[str]:
        return sorted(key for key, row in self.messages.items() if not row["ok"])

    @property
    def same(self) -> bool:
        found = self.state_differences or self.outside or self.only_in_a or self.only_in_b or self.verdicts
        return not (found or self.outside_messages or self.first_frame)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "first_state_difference": self.first_state_difference, "outside": self.outside,
                "outside_messages": self.outside_messages, "same": self.same}

    def text(self) -> str:
        lines = [f"same: {'yes' if self.same else 'no'} (b shifted by {self.offset_ms:g} ms)"]
        first = self.first_state_difference
        if first:
            lines.append(f"first state difference: {first['signal']} change {first['index']}: {first['kind']}, "
                         f"a {first['a']} b {first['b']}")
        for name in self.outside:
            row = self.signals[name]
            lines.append(f"outside tolerance: {name} largest {row['largest']:g} mean {row['mean']:g} "
                         f"allowed {row['tolerance']:g}")
        for key in self.outside_messages:
            row = self.messages[key]
            lines.append(f"message outside tolerance: {key} frames {row['frames'][0]}/{row['frames'][1]} "
                         f"allowed difference {row['allowed']}")
        for label, names in (("a", self.only_in_a), ("b", self.only_in_b)):
            if names:
                lines.append(f"signals only in {label}: {', '.join(names)}")
        for row in self.verdicts:
            lines.append(f"verdict {row['oracle']}: a {row['a']} b {row['b']}")
        for key, row in self.messages.items():
            lines.append(f"message {key}: frames {row['frames'][0]}/{row['frames'][1]}, "
                         f"cycle ms a {_cycle_text(row['cycle_ms'][0])} b {_cycle_text(row['cycle_ms'][1])}")
        if self.first_frame:
            lines.append(f"first differing frame {self.first_frame['index']}: a {self.first_frame['a']} "
                         f"b {self.first_frame['b']}")
        return "\n".join(lines)


def _cycle_text(cycle: Mapping[str, float] | None) -> str:
    return f"{cycle['min']:g}..{cycle['max']:g} mean {cycle['mean']:g}" if cycle else "-"


@dataclass
class _Side:
    run: StoredRun
    frames: list[Frame]
    series: dict[str, Series]
    end_us: int


def _side(run: str | Path | StoredRun, profile: Any) -> _Side:
    stored = run if isinstance(run, StoredRun) else load_run(run)
    frames = [item for item in stored.items() if isinstance(item, Frame)]
    series: dict[str, Series] = {}
    for frame in frames:
        for name, value in (profile.decode(frame) or {}).items():
            series.setdefault(name, []).append((frame.t_us, value))
    return _Side(stored, frames, series, stored.record["result"]["simulated_us"])


def _profile(run: str | Path | StoredRun, name: str) -> Any:
    stored = run if isinstance(run, StoredRun) else load_run(run)
    name = name or stored.record["manifest"].get("profile", "")
    if not name:
        raise RunError(f"{stored.folder}: the run does not name its profile; give it")
    return registry.create("profile", name)


def _changes(series: Series) -> Series:
    return [point for index, point in enumerate(series) if index == 0 or point[1] != series[index - 1][1]]


def _offset_us(a: _Side, b: _Side, states: tuple[str, ...]) -> int:
    for name in states:
        ours = _changes(a.series.get(name, []))
        theirs = _changes(b.series.get(name, []))
        for index in range(1, len(ours)):
            for other in range(1, len(theirs)):
                if (ours[index - 1][1], ours[index][1]) == (theirs[other - 1][1], theirs[other][1]):
                    return theirs[other][0] - ours[index][0]
    return 0


def _point(changes: Series, index: int) -> list[float] | None:
    return [changes[index][0] / 1000, changes[index][1]] if index < len(changes) else None


def _state(name: str, ours: Series, theirs: Series, limit_ms: float) -> tuple[dict[str, Any] | None, float]:
    """The first difference of one state signal and the largest time distance of its matching changes."""
    largest = 0.0
    for index in range(max(len(ours), len(theirs))):
        a, b = _point(ours, index), _point(theirs, index)
        kind = "sequence" if a is None or b is None or a[1] != b[1] else ""
        if not kind:
            # the first value is when the signal first appeared, not a change
            distance = abs(b[0] - a[0]) if index else 0.0
            largest = max(largest, distance)
            kind = "time" if distance > limit_ms else ""
        if kind:
            return {"signal": name, "index": index, "kind": kind, "a": a, "b": b}, largest
    return None, largest


def _held(series: Series, times: list[int], t_us: int) -> float:
    return series[bisect_right(times, t_us) - 1][1]


def _distance(ours: Series, theirs: Series, end_us: int) -> tuple[float, float]:
    """Largest and time-weighted mean distance, each value held until the next, over the time both have."""
    start = max(ours[0][0], theirs[0][0])
    end = max(start, end_us)
    ta, tb = [t for t, _ in ours], [t for t, _ in theirs]
    times = sorted({start, end, *(t for t in ta + tb if start < t < end)})
    gaps = [abs(_held(ours, ta, t) - _held(theirs, tb, t)) for t in times]
    if end == start:
        return gaps[0], gaps[0]
    area = sum(gap * (after - before) for gap, before, after in zip(gaps, times, times[1:]))
    return max(gaps[:-1]), area / (end - start)


def _cycle(times: list[int]) -> dict[str, float] | None:
    gaps = [(after - before) / 1000 for before, after in zip(times, times[1:])]
    return {"min": min(gaps), "mean": round(sum(gaps) / len(gaps), 3), "max": max(gaps)} if gaps else None


def _cyclic(times: list[int]) -> bool:
    """At least 5 frames, and 8 of 10 gaps within half of the middle gap."""
    gaps = sorted(after - before for before, after in zip(times, times[1:]))
    if len(gaps) < 4:
        return False
    middle = gaps[len(gaps) // 2]
    return sum(abs(gap - middle) <= middle / 2 for gap in gaps) >= 0.8 * len(gaps)


def _count_row(x: list[int], y: list[int], tolerances: Tolerances) -> dict[str, Any]:
    if _cyclic(x) and _cyclic(y):
        allowed = max(tolerances.message_slack, int(tolerances.message_share * max(len(x), len(y))))
    else:
        allowed = tolerances.event_slack if x and y else 0
    return {"frames": [len(x), len(y)], "cycle_ms": [_cycle(x), _cycle(y)], "allowed": allowed,
            "ok": abs(len(x) - len(y)) <= allowed}


def _messages(a: _Side, b: _Side, tolerances: Tolerances) -> dict[str, dict[str, Any]]:
    seen: dict[tuple[str, int], tuple[list[int], list[int]]] = {}
    for which, side in enumerate((a, b)):
        for frame in side.frames:
            seen.setdefault((frame.bus, frame.id), ([], []))[which].append(frame.t_us)
    return {f"{bus}:0x{can_id:X}": _count_row(x, y, tolerances)
            for (bus, can_id), (x, y) in sorted(seen.items())}


def _verdicts(a: _Side, b: _Side) -> list[dict[str, Any]]:
    tables = []
    for side in (a, b):
        table: dict[str, list[str]] = {}
        for row in side.run.record["result"]["verdicts"]:
            table.setdefault(row["oracle"], []).append(f"{row['status']} {row['signature']}".strip())
        tables.append({oracle: sorted(rows) for oracle, rows in table.items()})
    return [{"oracle": oracle, "a": tables[0].get(oracle), "b": tables[1].get(oracle)}
            for oracle in sorted({*tables[0], *tables[1]}) if tables[0].get(oracle) != tables[1].get(oracle)]


def _first_frame(a: list[Frame], b: list[Frame]) -> dict[str, Any] | None:
    for index in range(max(len(a), len(b))):
        x, y = (side[index] if index < len(side) else None for side in (a, b))
        if x != y:
            return {"index": index, **{key: None if f is None else {**asdict(f), "data": f.data.hex()}
                                       for key, f in (("a", x), ("b", y))}}
    return None


def compare(run_a: str | Path | StoredRun, run_b: str | Path | StoredRun, tolerances: Tolerances | None = None,
            profile: str = "") -> Comparison:
    """Both runs need their stream. profile defaults to the one the manifest of run a names.

    Without tolerances the ones of the profile hold (its method tolerances), else none."""
    decoder = _profile(run_a, profile)
    if tolerances is None:
        tolerances = decoder.tolerances() if hasattr(decoder, "tolerances") else Tolerances()
    a, b = _side(run_a, decoder), _side(run_b, decoder)
    reproducible = all(side.run.record["result"]["reproducible"] for side in (a, b))
    align = not reproducible if tolerances.align is None else tolerances.align
    offset = _offset_us(a, b, tolerances.states) if align else 0
    shifted = {name: [(t - offset, value) for t, value in series] for name, series in b.series.items()}
    differences, times, signals = [], {}, {}
    for name in sorted(set(a.series) & set(shifted)):
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in tolerances.ignore):
            continue
        if name in tolerances.states:
            found, times[name] = _state(name, _changes(a.series[name]), _changes(shifted[name]),
                                        tolerances.state_time_ms)
            differences += [found] if found else []
        else:
            largest, mean = _distance(a.series[name], shifted[name], min(a.end_us, b.end_us - offset))
            allowed = tolerances.signals.get(name, tolerances.default)
            signals[name] = {"largest": largest, "mean": mean, "tolerance": allowed, "ok": largest <= allowed}
    differences.sort(key=lambda row: min(point[0] for point in (row["a"], row["b"]) if point))
    return Comparison(offset / 1000, differences, times, signals, sorted(set(a.series) - set(b.series)),
                      sorted(set(b.series) - set(a.series)), _messages(a, b, tolerances), _verdicts(a, b), reproducible,
                      _first_frame(a.frames, b.frames) if reproducible else None)
