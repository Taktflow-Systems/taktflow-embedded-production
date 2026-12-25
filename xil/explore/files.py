# SPDX-License-Identifier: Apache-2.0
"""Writing state files so that a reader never sees half a file."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def write_text(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            # Windows refuses while a reader has the target open.
            if attempt == 19:
                raise
            time.sleep(0.05)


def write_json(path: Path, data: Any) -> None:
    write_text(path, json.dumps(data, indent=1) + "\n")
