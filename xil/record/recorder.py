# SPDX-License-Identifier: Apache-2.0
"""Recorder: a sink that puts each run into a RunStore. Nothing is encoded or compressed while the world runs."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from xil.contract import Event, Frame, RunResult, Status
from xil.record.store import RunStore

KEEP = ("failures", "all", "none")


class Recorder:
    """keep: which reproducible runs keep their stream. A run on wall-clock time always keeps it.

    The stream stays in memory until the run ends, so a passing run that drops it costs almost nothing."""

    def __init__(self, store: RunStore, keep: str = "failures", *, commit: str = ""):
        if keep not in KEEP:
            raise ValueError(f"keep must be one of {KEEP}, not {keep!r}")
        self.store, self.keep, self.commit = store, keep, commit
        self.run_id = ""
        self._info: dict[str, Any] = {}
        self._items: list[Frame | Event] = []
        self._started = 0.0

    def begin(self, info: Mapping[str, Any]) -> None:
        self._info, self._items, self._started = dict(info), [], time.time()

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None:
        self._items.append(item)

    def end(self, result: RunResult) -> None:
        wanted = self.keep == "all" or (self.keep == "failures" and result.status is Status.FAIL)
        items = self._items if wanted or not result.reproducible else None
        self.run_id = self.store.save(self._record(result), items)
        self._items = []

    def _record(self, result: RunResult) -> dict[str, Any]:
        info = self._info
        verdicts = [{"oracle": v.oracle, "status": v.status.value, "t_us": v.t_us, "message": v.message,
                     "signature": v.signature, "requirement": v.requirement, "evidence": dict(v.evidence), "reason": v.reason}
                    for v in result.verdicts]
        return {"scenario": info["scenario"], "scenario_id": result.scenario_id, "world": result.world,
                "manifest": info["manifest"], "commit": self.commit, "programs": info.get("programs", {}),
                "result": {"status": result.status.value, "verdicts": verdicts,
                           "features": sorted(result.features), "trace_hash": result.trace_hash,
                           "simulated_us": result.simulated_us, "wall_s": result.wall_s,
                           "reproducible": result.reproducible, "info": dict(result.info)},
                "times": {"started": self._started, "ended": time.time()}}
