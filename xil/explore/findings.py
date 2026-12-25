# SPDX-License-Identifier: Apache-2.0
"""One folder per kind of failure: finding.json, the scenario that shows it, the original and the command."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from xil.explore.files import write_json
from xil.scenario import Scenario, dump, load

SCHEMA = "xil.finding/1"


def folder_name(signature: str) -> str:
    return hashlib.sha256(signature.encode()).hexdigest()[:16]


def _argument(path: Path) -> str:
    text = path.as_posix()
    return f'"{text}"' if " " in text else text


class Findings:
    def __init__(self, folder: Path, manifest_path: Path):
        self.folder, self.manifest_path = folder, manifest_path
        folder.mkdir(parents=True, exist_ok=True)
        self.rows: dict[str, dict[str, Any]] = {}
        for path in sorted(folder.glob("*/finding.json")):
            row = json.loads(path.read_text(encoding="utf-8"))
            self.rows[row["signature"]] = row

    def command(self, signature: str) -> str:
        scenario = self.folder / folder_name(signature) / "scenario.yaml"
        return f"python -m xil run {_argument(scenario)} --world {_argument(self.manifest_path)}"

    def record(self, signature: str, kind: str, scenario: Scenario, run: int,
               details: Mapping[str, Any]) -> bool:
        """Count one occurrence; True when the signature is new and its folder was written."""
        row = self.rows.get(signature)
        if row is not None:
            row["count"] += 1
            return False
        row = {"schema": SCHEMA, "id": folder_name(signature), "signature": signature, "kind": kind, "count": 1,
               "first_run": run, "first_seen": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "original_id": scenario.id, "scenario_id": scenario.id, "shrunk": False, "shrink_runs": 0,
               "steps": len(scenario.steps), "command": self.command(signature), **details}
        target = self.folder / row["id"]
        target.mkdir(exist_ok=True)
        dump(scenario, target / "original.yaml")
        dump(scenario, target / "scenario.yaml")
        write_json(target / "finding.json", row)
        self.rows[signature] = row
        return True

    def set_shrunk(self, signature: str, scenario: Scenario, runs: int, complete: bool) -> None:
        row = self.rows[signature]
        row.update(shrunk=complete, shrink_runs=row["shrink_runs"] + runs, scenario_id=scenario.id,
                   steps=len(scenario.steps))
        dump(scenario, self.folder / row["id"] / "scenario.yaml")
        write_json(self.folder / row["id"] / "finding.json", row)

    def unshrunk(self) -> list[tuple[str, Scenario]]:
        """Failures whose shrinking was never finished."""
        return [(signature, load(self.folder / row["id"] / "scenario.yaml"))
                for signature, row in self.rows.items() if row["kind"] == "failure" and not row["shrunk"]]

    def traced(self) -> dict[str, str]:
        """Signature to the id of the scenario that shows it: what a trimmed run store has to keep."""
        return {signature: row["scenario_id"] for signature, row in self.rows.items() if row["kind"] != "engine"}

    def summary(self) -> list[dict[str, Any]]:
        keys = ("id", "signature", "kind", "count", "first_run", "shrunk", "steps")
        return [{key: row[key] for key in keys} for row in self.rows.values()]

    def save(self) -> None:
        for row in self.rows.values():
            write_json(self.folder / row["id"] / "finding.json", row)
