# SPDX-License-Identifier: Apache-2.0
"""Wall-clock tests run real programs on a CAN interface; a second test process on it answers in their place."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest


def _ip(*args: str) -> bool:
    return subprocess.run(["ip", "link", *args], capture_output=True, timeout=20).returncode == 0


@pytest.fixture(scope="session", autouse=True)
def own_vcan():
    """An interface for this test process alone, where it may make one; XIL_VCAN, when set, stays."""
    name = f"xt{os.getpid()}"
    may = sys.platform.startswith("linux") and shutil.which("ip") and "XIL_VCAN" not in os.environ
    if not may or not _ip("add", "dev", name, "type", "vcan"):
        yield
        return
    try:
        if _ip("set", name, "up"):
            os.environ["XIL_VCAN"] = name
        yield
    finally:
        os.environ.pop("XIL_VCAN", None)
        _ip("delete", name)
