# SPDX-License-Identifier: Apache-2.0
"""Read-only access to the campaign's run store; frames are decoded by the run's profile."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from xil import registry
from xil.contract import Frame
from xil.monitor.state import SAFE_ID, read_json, safe_child
from xil.monitor.view import Collector
from xil.record.store import INDEX_FILE, RUN_FILE, STREAM_FILE, RunError, load_run

MAX_LISTED = 500
INDEX_WAIT_S = 5.0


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

    def list(self, status: str = "", kept: bool = False, offset: int = 0,
             limit: int = MAX_LISTED) -> list[dict[str, Any]]:
        """One page, newest first, of the runs that pass the filters; a folder without a readable run.json is left out."""
        where, values = [], []
        if status:
            where, values = ["status = ?"], [status]
        if kept:
            where.append("kept = 1")
        rows: list[dict[str, Any]] = []
        names, offset = self._ids(where, values, offset=offset)
        for run_id in names:
            if len(rows) >= limit:
                break
            row = self._row(self.folder / run_id)
            if not row or (status and row["status"] != status) or (kept and not row["kept"]):
                continue
            if offset:
                offset -= 1
            else:
                rows.append(row)
        return rows

    def find(self, signature: str, scenario_id: str) -> str | None:
        """The newest kept run with this signature, of this scenario if there is one. Every run is searched."""
        # The index keeps the signatures as JSON text, so the quoted name is what to look for.
        where = ["kept = 1", "instr(signatures, ?) > 0"]
        fallback = None
        for run_id in self._ids(where, [json.dumps(signature)], first=scenario_id)[0]:
            row = self._row(self.folder / run_id)
            if not row or not row["kept"] or signature not in row["signatures"]:
                continue
            if row["scenario_id"] == scenario_id:
                return run_id
            fallback = fallback or run_id
        return fallback

    def _ids(self, where: list[str], values: list[Any], first: str = "",
             offset: int = 0) -> tuple[Iterator[str], int]:
        """Run ids from the store's index, newest first; from the folders when the index cannot be read.

        The index applies the offset itself; the second value is what is left for the caller to skip."""
        index = self.folder.parent / INDEX_FILE
        order = "started DESC, run_id DESC"
        if first:
            order, values = "scenario_id = ? DESC, " + order, [*values, first]
        clause = " WHERE " + " AND ".join(where) if where else ""
        if offset:
            clause += " ORDER BY " + order + " LIMIT -1 OFFSET ?"
            values = [*values, offset]
        else:
            clause += " ORDER BY " + order
        try:
            if not index.is_file():
                raise sqlite3.OperationalError("no index")
            with closing(sqlite3.connect(f"{index.resolve().as_uri()}?mode=ro", uri=True, timeout=INDEX_WAIT_S)) as db:
                found = db.execute(f"SELECT run_id FROM runs{clause}", values).fetchall()
            names, offset = [str(row[0]) for row in found], 0
        except (sqlite3.Error, OSError, ValueError):
            try:
                names = sorted((path.name for path in self.folder.iterdir()), reverse=True)
            except OSError:
                names = []
        return (name for name in names if SAFE_ID.fullmatch(name)), offset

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
