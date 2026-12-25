# SPDX-License-Identifier: Apache-2.0
"""Which behaviour features were seen, when first and how often."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from xil.explore.files import write_json

SCHEMA = "xil.coverage/1"


class Coverage:
    def __init__(self) -> None:
        self.first: dict[str, int] = {}
        self.count: dict[str, int] = {}
        self.growth: list[dict[str, Any]] = []

    def __len__(self) -> int:
        return len(self.first)

    def add(self, features: Iterable[str], run: int, simulated_us: int) -> frozenset[str]:
        """Count the features of one run; returns those never seen before. simulated_us is the campaign total."""
        new = []
        for feature in sorted(features):
            self.count[feature] = self.count.get(feature, 0) + 1
            if feature not in self.first:
                self.first[feature] = run
                new.append(feature)
        if new:
            self.growth.append({"run": run, "simulated_h": round(simulated_us / 3.6e9, 6), "features": len(self.first)})
        return frozenset(new)

    def groups(self) -> dict[str, int]:
        """Number of features by prefix, the text before the first colon."""
        out: dict[str, int] = {}
        for feature in self.first:
            prefix = feature.split(":", 1)[0]
            out[prefix] = out.get(prefix, 0) + 1
        return dict(sorted(out.items()))

    def save(self, path: Path) -> None:
        features = {name: {"first_run": self.first[name], "count": self.count[name]} for name in sorted(self.first)}
        write_json(path, {"schema": SCHEMA, "features": features, "groups": self.groups(), "growth": self.growth})

    @classmethod
    def load(cls, path: Path) -> "Coverage":
        coverage = cls()
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            coverage.first = {name: row["first_run"] for name, row in raw["features"].items()}
            coverage.count = {name: row["count"] for name, row in raw["features"].items()}
            coverage.growth = list(raw["growth"])
        return coverage
