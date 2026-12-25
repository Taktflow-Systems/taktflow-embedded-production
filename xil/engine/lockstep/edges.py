# SPDX-License-Identifier: Apache-2.0
"""Executed code edges: which programs carry them, and the behaviour features a set of edge maps shows."""

from __future__ import annotations

import functools
import re
import subprocess
from collections.abc import Mapping

SIZE = 65536  # XP_EDGES of protocol.h
_HOOK = "__sanitizer_cov_trace_pc"
_CLASSES = (128, 32, 16, 8, 4, 3, 2, 1)  # a count belongs to the highest class it reaches


@functools.cache
def carried(program: str, changed_ns: int) -> bool:
    """Whether a program was built with -fsanitize-coverage=trace-pc and edge.c."""
    listed = subprocess.run(["nm", "--defined-only", program], capture_output=True, text=True, timeout=60,
                            check=True).stdout
    return any(line.endswith(f" {_HOOK}") for line in listed.splitlines())


def features(maps: Mapping[str, bytes]) -> frozenset[str]:
    """"edge:<node>:<index>:<class>" per edge taken; the class is the highest of 1,2,3,4,8,16,32,128 hits reached."""
    found = set()
    for node, counts in maps.items():
        for taken in re.finditer(rb"[^\x00]", counts):
            hits = taken.group()[0]
            found.add(f"edge:{node}:{taken.start()}:{next(low for low in _CLASSES if hits >= low)}")
    return frozenset(found)
