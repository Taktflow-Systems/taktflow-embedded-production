# SPDX-License-Identifier: Apache-2.0
"""Data symbols of a program, static ones too, and the types of the values read from them."""

from __future__ import annotations

import functools
import struct
import subprocess
from dataclasses import dataclass

from xil.contract import Probe

TYPES = {"u8": "B", "u16": "H", "u32": "I", "i8": "b", "i16": "h", "i32": "i", "f32": "f"}
_WRITABLE, _READ_ONLY = "bBdDgGsS", "rR"


@dataclass(frozen=True)
class Symbol:
    """offset is from the load base of the program; it is the address of a program with a fixed base."""

    offset: int
    size: int
    writable: bool


@functools.cache
def _table(program: str, changed_ns: int) -> dict[str, list[Symbol]]:
    listed = subprocess.run(["nm", "-S", "--defined-only", program], capture_output=True, text=True, timeout=60,
                            check=True).stdout
    table: dict[str, list[Symbol]] = {}
    for line in listed.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[2] in _WRITABLE + _READ_ONLY:
            table.setdefault(parts[3], []).append(Symbol(int(parts[0], 16), int(parts[1], 16), parts[2] in _WRITABLE))
    return table


def find(program: str, changed_ns: int, name: str) -> Symbol:
    found = _table(program, changed_ns).get(name, [])
    if len(found) != 1:
        why = "has no data symbol" if not found else f"has {len(found)} data symbols"
        raise ValueError(f"{program} {why} {name!r}")
    return found[0]


def layout(probe: Probe, symbol: Symbol) -> struct.Struct:
    """How the probe's bytes are read; refuses a type or a count the symbol cannot hold."""
    if probe.type not in TYPES:
        raise ValueError(f"probe {probe.key}: unknown type {probe.type!r}; known: {sorted(TYPES)}")
    shape = struct.Struct(f"<{probe.count}{TYPES[probe.type]}")
    if probe.count < 1 or shape.size > symbol.size:
        raise ValueError(f"probe {probe.key}: {probe.count} x {probe.type} does not fit {symbol.size} bytes")
    return shape
