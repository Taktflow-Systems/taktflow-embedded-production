# SPDX-License-Identifier: Apache-2.0
"""Keeps the state folder of an endless campaign under a size: old runs go, one full trace per finding stays."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

SHARE = 10  # history and unconfirmed scenarios may each use a tenth of the limit
ROOM = 0.9  # trim below the limit, so that not every check has to trim again


def size(folder: Path) -> int:
    total = 0
    for root, _, names in os.walk(folder):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except FileNotFoundError:
                continue
    return total


def _thin_history(path: Path, most: int) -> None:
    """Every second row of the older half goes, until the file is small enough."""
    if not path.exists() or path.stat().st_size <= most:
        return
    rows = path.read_text(encoding="utf-8").splitlines(keepends=True)
    while len(rows) > 2 and sum(map(len, rows)) > most:
        half = (len(rows) + 1) // 2
        rows = rows[:half:2] + rows[half:]
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text("".join(rows), encoding="utf-8")
    os.replace(temporary, path)


def _drop_oldest(folder: Path, most: int) -> None:
    if not folder.is_dir():
        return
    files = sorted(folder.iterdir(), key=lambda path: path.stat().st_mtime_ns)
    total = sum(path.stat().st_size for path in files)
    for path in files:
        if total <= most:
            return
        total -= path.stat().st_size
        path.unlink(missing_ok=True)


def enforce(state: Path, limit: int, findings: Mapping[str, str]) -> int:
    """Trim towards limit bytes and return the size. Corpus, coverage and findings are never removed."""
    total = size(state)
    if total <= limit:
        return total
    _thin_history(state / "history.jsonl", limit // SHARE)
    _drop_oldest(state / "unconfirmed", limit // SHARE)
    store = state / "store"
    if store.is_dir():
        from xil.record.store import RunStore

        over = size(state) - int(limit * ROOM)
        if over > 0:
            RunStore(store).trim(size(store) - over, findings)
    return size(state)
