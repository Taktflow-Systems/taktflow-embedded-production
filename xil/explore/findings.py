# SPDX-License-Identifier: Apache-2.0
"""One folder per kind of failure: finding.json, the scenario that shows it, the original and the command."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from xil.explore.files import write_json
from xil.scenario import Scenario, dump, load

SCHEMA = "xil.finding/1"
MORE_SCENARIOS = 5  # further scenarios kept per finding: one signature may have several causes
MORE_CAUSES = 40  # beyond these only a scenario whose set of actions is new is kept, up to this many


def folder_name(signature: str) -> str:
    return hashlib.sha256(signature.encode()).hexdigest()[:16]


REPO = Path(__file__).resolve().parents[2]


def _argument(path: Path) -> str:
    """Relative inside the repository, where the command is run: it then holds on another computer."""
    if path.resolve().is_relative_to(REPO):
        path = path.resolve().relative_to(REPO)
    text = path.as_posix()
    return f'"{text}"' if " " in text else text


def _actions(scenario: Scenario) -> list[str]:
    return sorted(scenario.actions)


def _readable(path: Path) -> Scenario | None:
    """A damaged file is named and passed over: it must not stop every later start."""
    try:
        return load(path)
    except Exception as exc:
        print(f"xil: skipped damaged scenario {path}: {type(exc).__name__}", file=sys.stderr)
        return None


class Findings:
    def __init__(self, folder: Path, manifest_path: Path):
        self.folder, self.manifest_path = folder, manifest_path
        folder.mkdir(parents=True, exist_ok=True)
        self.rows: dict[str, dict[str, Any]] = {}
        for path in sorted(folder.glob("*/finding.json")):
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
                self.rows[row["signature"]] = row
                # A row of an older state: without its actions a with_actions rule would accept it unseen.
                if "actions" not in row and (scenario := _readable(path.parent / "scenario.yaml")):
                    row["actions"] = _actions(scenario)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"xil: skipped damaged finding {path}: {type(exc).__name__}", file=sys.stderr)

    def command(self, signature: str) -> str:
        scenario = self.folder / folder_name(signature) / "scenario.yaml"
        return f"python -m xil run {_argument(scenario)} --world {_argument(self.manifest_path)}"

    def record(self, signature: str, kind: str, scenario: Scenario, run: int,
               details: Mapping[str, Any]) -> bool:
        """Count one occurrence; True when the signature is new and its folder was written."""
        row = self.rows.get(signature)
        if row is not None:
            row["count"] += 1
            self._keep_more(row, scenario)
            return False
        row = {"schema": SCHEMA, "id": folder_name(signature), "signature": signature, "kind": kind, "count": 1,
               "first_run": run, "first_seen": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "original_id": scenario.id, "scenario_id": scenario.id, "shrunk": False, "shrink_runs": 0,
               "steps": len(scenario.steps), "actions": _actions(scenario), "more": [], "more_actions": [],
               "command": self.command(signature), **details}
        target = self.folder / row["id"]
        target.mkdir(exist_ok=True)
        dump(scenario, target / "original.yaml")
        dump(scenario, target / "scenario.yaml")
        write_json(target / "finding.json", row)
        self.rows[signature] = row
        return True

    def _keep_more(self, row: dict[str, Any], scenario: Scenario) -> None:
        more = row.setdefault("more", [])
        seen, actions = row.setdefault("more_actions", []), _actions(scenario)
        if scenario.id in (row["original_id"], row["scenario_id"], *more):
            return
        if len(more) >= MORE_SCENARIOS and (actions in seen or len(more) >= MORE_CAUSES):
            return
        folder = self.folder / row["id"] / "more"
        folder.mkdir(parents=True, exist_ok=True)
        dump(scenario, folder / f"{scenario.id}.yaml")
        more.append(scenario.id)
        seen.append(actions)

    def set_shrunk(self, signature: str, scenario: Scenario, runs: int, complete: bool,
                   shown: Mapping[str, Any] | None = None) -> None:
        """shown: what the run of this scenario showed, so that the row describes scenario.yaml."""
        row = self.rows[signature]
        row.update(shrunk=complete, shrink_runs=row["shrink_runs"] + runs, scenario_id=scenario.id,
                   steps=len(scenario.steps), actions=_actions(scenario), **(shown or {}))
        dump(scenario, self.folder / row["id"] / "scenario.yaml")
        write_json(self.folder / row["id"] / "finding.json", row)

    def unshrunk(self) -> list[tuple[str, Scenario]]:
        """Failures whose shrinking was never finished."""
        out = []
        for signature, row in self.rows.items():
            if row["kind"] != "failure" or row["shrunk"]:
                continue
            folder = self.folder / row["id"]
            scenario = _readable(folder / "scenario.yaml") or _readable(folder / "original.yaml")
            if scenario:
                out.append((signature, scenario))
        return out

    def traced(self) -> list[tuple[str, str]]:
        """(signature in the store, scenario id) of every finding: what a trimmed run store has to keep."""
        out = []
        for signature, row in self.rows.items():
            if row["kind"] == "engine":  # the store knows the exception as the verdict of the world
                signature = "world:" + signature.split(":")[1]
            out.append((signature, row["scenario_id"]))
        return out

    def summary(self) -> list[dict[str, Any]]:
        keys = ("id", "signature", "kind", "count", "first_run", "shrunk", "steps")
        return [{**{key: row[key] for key in keys}, "actions": row.get("actions", []),
                 "more_actions": row.get("more_actions", [])} for row in self.rows.values()]

    def save(self) -> None:
        for row in self.rows.values():
            write_json(self.folder / row["id"] / "finding.json", row)
