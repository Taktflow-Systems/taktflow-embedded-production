# SPDX-License-Identifier: Apache-2.0
"""Summary of a campaign state; fails only for findings that the known list does not name.

python -m xil.explore.report --state <dir> [--known <file>] [--summary <file>]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

SCHEMA = "xil.known-findings/1"


def known_signatures(path: Path) -> set[str]:
    """The list is strict: every row has a signature and a reason."""
    import yaml

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA or set(raw) - {"schema", "findings"}:
        raise ValueError(f"{path}: expected the keys schema ({SCHEMA}) and findings")
    rows = raw.get("findings") or []
    if not all(isinstance(row, dict) and set(row) == {"signature", "reason"} for row in rows):
        raise ValueError(f"{path}: every finding needs exactly the keys signature and reason")
    return {str(row["signature"]) for row in rows}


def summary(status: dict[str, Any], known: set[str]) -> str:
    counts = ", ".join(f"{name} {value}" for name, value in status["counts"].items())
    lines = [f"## Exploration of `{status['world']}`", "",
             f"- runs: {status['runs']} ({counts})",
             f"- simulated hours: {status['simulated_hours']}, speed against real time: {status['speed']}",
             f"- coverage features: {status['coverage']['features']}, corpus: {status['corpus']}", ""]
    if status["findings"]:
        lines += ["| Finding | Signature | Kind | Count | Steps | Known |", "|---|---|---|---|---|---|"]
        lines += [f"| {row['id']} | `{row['signature']}` | {row['kind']} | {row['count']} | {row['steps']} | "
                  f"{'yes' if row['signature'] in known else 'NO'} |" for row in status["findings"]]
    else:
        lines.append("No findings.")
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
        known = known_signatures(args.known) if args.known else set()
    except (OSError, ValueError) as exc:
        print(f"report: {exc}")
        return 2
    text = summary(status, known)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as handle:
            handle.write(text)
    else:
        print(text, end="")
    return 1 if any(row["signature"] not in known for row in status["findings"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
