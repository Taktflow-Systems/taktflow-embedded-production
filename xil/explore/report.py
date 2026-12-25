# SPDX-License-Identifier: Apache-2.0
"""Summary of a campaign state; fails only for findings that the known list does not name.

python -m xil.explore.report --state <dir> [--known <file>] [--summary <file>]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, NamedTuple

SCHEMA = "xil.known-findings/1"


class Accepted(NamedTuple):
    """One row: the actions it accepts, None for any, and those of which each occurrence must have at least one."""

    actions: frozenset[str] | None = None
    needs: frozenset[str] = frozenset()


Known = dict[str, list[Accepted]]
NEW_CAUSE = "known signature, new cause"
# How the vehicle is driven is in nearly every scenario: sharing it does not make two causes the same.
DRIVING = frozenset({"driver.pedal", "env.grade"})


def known_findings(path: Path) -> Known:
    """Signature to its rows. Strict: signature, reason, maybe with_actions and needs_one_of."""
    import yaml

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA or set(raw) - {"schema", "findings"}:
        raise ValueError(f"{path}: expected the keys schema ({SCHEMA}) and findings")
    rows = raw.get("findings") or []
    required, allowed = {"signature", "reason"}, {"signature", "reason", "with_actions", "needs_one_of"}
    if not all(isinstance(row, dict) and required <= set(row) <= allowed for row in rows):
        raise ValueError(f"{path}: every finding needs the keys signature and reason, and may have "
                         "with_actions and needs_one_of")
    out: Known = {}
    for row in rows:
        actions = row.get("with_actions")
        if "with_actions" in row and not (isinstance(actions, list) and all(isinstance(a, str) for a in actions)):
            raise ValueError(f"{path}: with_actions must be a list of action names")
        needs = row.get("needs_one_of", [])
        if "needs_one_of" in row and not (isinstance(needs, list) and needs and actions and set(needs) <= set(actions)):
            raise ValueError(f"{path}: needs_one_of must name some of the with_actions")
        out.setdefault(str(row["signature"]), []).append(
            Accepted(None if actions is None else frozenset(actions), frozenset(needs)))
    return out


def _explains(row: Accepted, actions: set[str], shrunk: bool) -> bool:
    """The shrunk scenario is the cause. A further, unshrunk one that shares no causing action must be another."""
    if row.actions is None or not (shrunk or actions):
        return True
    if row.needs and not actions & row.needs:
        return False
    causes = row.actions - DRIVING
    return actions <= row.actions if shrunk or not causes else bool(actions & causes)


def known_as(row: dict[str, Any], known: Known) -> str:
    """yes, NO, or a known signature whose actions are not the accepted ones."""
    accepted = known.get(row["signature"])
    if accepted is None:
        return "NO"
    seen = [(set(row.get("actions", [])), True), *((set(more), False) for more in row.get("more_actions", []))]
    known_all = all(any(_explains(one, actions, shrunk) for one in accepted) for actions, shrunk in seen)
    return "yes" if known_all else NEW_CAUSE


def summary(status: dict[str, Any], known: Known) -> str:
    counts = ", ".join(f"{name} {value}" for name, value in status["counts"].items())
    lines = [f"## Exploration of `{status['world']}`", "",
             f"- runs: {status['runs']} ({counts})",
             f"- simulated hours: {status['simulated_hours']}, speed against real time: {status['speed']}",
             f"- coverage features: {status['coverage']['features']}, corpus: {status['corpus']}", ""]
    if status["findings"]:
        lines += ["| Finding | Signature | Kind | Count | Steps | Known |", "|---|---|---|---|---|---|"]
        lines += [f"| {row['id']} | `{row['signature'].replace('|', '/')}` | {row['kind']} | {row['count']} | "
                  f"{row['steps']} | {known_as(row, known)} |" for row in status["findings"]]
    else:
        lines.append("No findings.")
    if status.get("unconfirmed_signatures"):
        lines += ["", "Failures that did not repeat (not findings, scenarios in `unconfirmed/`):", ""]
        lines += [f"- `{signature}`: {count}" for signature, count in sorted(status["unconfirmed_signatures"].items())]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """0 when every finding is known, 1 otherwise, 2 when a file cannot be read."""
    parser = argparse.ArgumentParser(prog="xil.explore.report")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--known", type=Path)
    parser.add_argument("--summary", type=Path, help="append the summary to this file instead of printing it")
    args = parser.parse_args(argv)
    try:
        status = json.loads((args.state / "status.json").read_text(encoding="utf-8"))
        known = known_findings(args.known) if args.known else {}
    except (OSError, ValueError) as exc:
        print(f"report: {exc}")
        return 2
    text = summary(status, known)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as handle:
            handle.write(text)
    else:
        print(text, end="")
    return 1 if any(known_as(row, known) != "yes" for row in status["findings"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
