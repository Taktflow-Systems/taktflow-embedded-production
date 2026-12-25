# SPDX-License-Identifier: Apache-2.0
"""The one place that knows how to record, so that exploring also works without the run store."""

from __future__ import annotations

import functools
import os
import subprocess
from pathlib import Path
from typing import Any


@functools.cache
def commit_id() -> str:
    """The commit under test: XIL_COMMIT or GITHUB_SHA, else what git says, else empty."""
    given = os.environ.get("XIL_COMMIT") or os.environ.get("GITHUB_SHA")
    if given:
        return given
    try:
        found = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10,
                               cwd=Path(__file__).parent, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return found.stdout.strip() if found.returncode == 0 else ""


def recorder_sinks(store_root: Path, keep: str = "failures") -> list[Any]:
    """A recorder that writes into the run store at store_root, or nothing when xil.record is not installed."""
    try:
        from xil.record.recorder import Recorder
        from xil.record.store import RunStore
    except ModuleNotFoundError as exc:
        if not str(exc.name).startswith("xil.record"):
            raise
        return []
    return [Recorder(RunStore(store_root), keep=keep, commit=commit_id())]
