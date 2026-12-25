# SPDX-License-Identifier: Apache-2.0
"""Read-only access to the campaign's run store; frames are decoded by the run's profile."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from xil import registry
from xil.contract import Frame
from xil.monitor.state import read_json, safe_child
from xil.monitor.view import Collector
from xil.record.store import RUN_FILE, STREAM_FILE, RunError, load_run

MAX_LISTED = 500


def profile_name(record: Mapping[str, Any], fallback: str) -> str:
    """The profile the run names, else the toy for toy worlds, else the fallback."""
    for table in (record, record.get("manifest"), record.get("result", {}).get("info")):
        if isinstance(table, Mapping) and isinstance(table.get("profile"), str):
            return table["profile"]
    return "toy" if str(record.get("world", "")).startswith("toy") else fallback


class Runs:
    def __init__(self, store: str | Path, profile: str = "zonal_vehicle"):
        self.folder = Path(store) / "runs"
        self.profile = profile
        self._cache: tuple[tuple[str, int], dict[str, Any], Collector] | None = None

    def list(self) -> list[dict[str, Any]]:
        """Newest first; a folder without a readable run.json is left out."""
        try:
            folders = sorted((path for path in self.folder.iterdir() if not path.name.startswith(".")), reverse=True)
        except OSError:
            return []
        rows = []
        for folder in folders:
            if row := self._row(folder):
                rows.append(row)
            if len(rows) >= MAX_LISTED:
                break
        return rows

    @staticmethod
    def _row(folder: Path) -> dict[str, Any] | None:
        record = read_json(folder / RUN_FILE)
        try:
            result = record["result"]
            return {
                "run_id": folder.name, "world": record["world"], "scenario_id": record["scenario_id"],
                "name": record["scenario"].get("name", ""), "status": result["status"],
                "simulated_s": result["simulated_us"] / 1e6, "started": record.get("times", {}).get("started"),
                "kept": (folder / STREAM_FILE).is_file(),
                "signatures": sorted({v["signature"] for v in result["verdicts"] if v["status"] == "fail"}),
            }
        except (KeyError, TypeError, AttributeError):
            return None

    def load(self, run_id: str) -> tuple[dict[str, Any], Collector] | None:
        """(description, collected stream) of one run, or None when there is no such run."""
        folder = safe_child(self.folder, run_id)
        if folder is None or not (folder / RUN_FILE).is_file():
            return None
        key = (run_id, (folder / RUN_FILE).stat().st_mtime_ns)
        if self._cache is None or self._cache[0] != key:
            self._cache = (key, *self._collect(folder))
        return self._cache[1], self._cache[2]

    def _collect(self, folder: Path) -> tuple[dict[str, Any], Collector]:
        collector = Collector()
        info: dict[str, Any] = {"run_id": folder.name, "problems": []}
        try:
            run = load_run(folder)
        except RunError as exc:
            info["problems"].append(str(exc))
            return info, collector
        result = run.record["result"]
        info.update(self._row(folder) or {}, verdicts=result["verdicts"], scenario=run.record["scenario"],
                    trace_hash=result["trace_hash"], reproducible=result["reproducible"])
        self._feed(run, collector, info)
        return info, collector

    def _feed(self, run: Any, collector: Collector, info: dict[str, Any]) -> None:
        name = profile_name(run.record, self.profile)
        decode = None
        try:
            decode = registry.create("profile", name).decode
        except Exception as exc:  # noqa: BLE001 - a missing or broken profile must not hide the recorded events
            info["problems"].append(f"signals are not decoded, profile {name!r} is not usable: {exc}")
        info["profile"] = name
        try:
            items = run.items()
        except RunError as exc:
            info["problems"].append(str(exc))
            return
        for item in items:
            signals = decode(item) if decode and isinstance(item, Frame) else None
            collector.feed(item, signals)
