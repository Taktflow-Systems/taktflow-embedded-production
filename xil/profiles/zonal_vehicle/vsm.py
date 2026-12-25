# SPDX-License-Identifier: Apache-2.0
"""Reads the vehicle state machine out of the CVC C sources, so a change there changes the rule."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SOURCE = REPO / "firmware/ecu/cvc/src/Swc_VehicleState.c"
APP_HEADER = REPO / "firmware/ecu/cvc/include/Cvc_App.h"
CFG_HEADER = REPO / "firmware/ecu/cvc/include/Cvc_Cfg.h"
INVALID = "CVC_STATE_INVALID"


class StateMachineError(ValueError):
    """The C sources do not have the expected form."""


@dataclass(frozen=True)
class StateMachine:
    """states: name without the CVC_STATE_ prefix -> value. edges: (from value, to value) pairs of the table."""

    states: dict[str, int]
    edges: frozenset[tuple[int, int]]


def _strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/|//[^\n]*", " ", text, flags=re.S)


def _defines(text: str, prefix: str) -> dict[str, int]:
    pattern = rf"^\s*#\s*define\s+{prefix}(\w+)\s+(0x[0-9A-Fa-f]+|\d+)[uU]?\s*$"
    found = re.findall(pattern, _strip_comments(text), flags=re.M)
    return {name: int(value, 0) for name, value in found if name not in ("COUNT", "INVALID")}


def _table_rows(source: str) -> list[list[str]]:
    code = _strip_comments(source)
    match = re.search(r"\btransition_table\s*\[[^\]]*\]\s*\[[^\]]*\]\s*=\s*\{(.*?)\}\s*;", code, flags=re.S)
    if not match:
        raise StateMachineError("no transition_table initialiser found")
    rows = re.findall(r"\{([^{}]*)\}", match.group(1))
    return [[cell.strip() for cell in row.split(",") if cell.strip()] for row in rows]


def read_state_machine(source: Path = SOURCE, app_header: Path = APP_HEADER,
                       cfg_header: Path = CFG_HEADER) -> StateMachine:
    """Rows are states and columns are events, both in the order of their values."""
    states = _defines(Path(cfg_header).read_text(encoding="utf-8"), "CVC_STATE_")
    events = _defines(Path(app_header).read_text(encoding="utf-8"), "CVC_EVT_")
    rows = _table_rows(Path(source).read_text(encoding="utf-8"))
    if sorted(states.values()) != list(range(len(states))):
        raise StateMachineError(f"state values are not 0..n-1: {states}")
    if len(rows) != len(states) or any(len(row) != len(events) for row in rows):
        raise StateMachineError(f"transition_table is not {len(states)} rows of {len(events)} entries")
    edges = set()
    for origin, row in enumerate(rows):
        for cell in row:
            if cell == INVALID:
                continue
            name = cell.removeprefix("CVC_STATE_")
            if name not in states:
                raise StateMachineError(f"unknown entry {cell!r} in transition_table")
            if states[name] != origin:
                edges.add((origin, states[name]))
    return StateMachine(states, frozenset(edges))
