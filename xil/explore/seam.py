# SPDX-License-Identifier: Apache-2.0
"""How to record and what was run, so that exploring also works without the run store."""

from __future__ import annotations

import functools
import hashlib
import os
import subprocess
import sys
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


def dirty_flag() -> bool | None:
    """Whether tracked files differ from the commit; None when git cannot say."""
    try:
        found = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True,
                               text=True, timeout=60, cwd=Path(__file__).parent,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return bool(found.stdout.strip()) if found.returncode == 0 else None


def profile_hashes(profile: Any, manifest_path: Path) -> dict[str, str]:
    """SHA-256 of the world file, the files beside the profile and the files its modules name (rules, DBC)."""
    module = sys.modules[type(profile).__module__]
    folder = Path(module.__file__).resolve().parent
    paths = {Path(manifest_path).resolve()}
    paths.update(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    package = module.__package__ or module.__name__
    for name, loaded in list(sys.modules.items()):
        if name == package or name.startswith(package + "."):
            paths.update(v.resolve() for v in list(vars(loaded).values()) if isinstance(v, Path) and v.is_file())
    repo = Path(__file__).resolve().parents[2]
    # Names relative to the repository or bare: a finding must not carry paths of this computer.
    return {(path.relative_to(repo).as_posix() if path.is_relative_to(repo) else path.name):
            hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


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
