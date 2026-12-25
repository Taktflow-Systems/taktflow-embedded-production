# SPDX-License-Identifier: Apache-2.0
"""Scenarios that showed something new, kept as files so that a campaign continues after a stop."""

from __future__ import annotations

import json
import random
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from xil.explore.coverage import Coverage
from xil.explore.files import write_json
from xil.scenario import Scenario, dump, load

SCHEMA = "xil.corpus/1"


@dataclass
class Entry:
    scenario: Scenario
    features: tuple[str, ...] = ()
    run: int = 0
    picks: int = 0


def read_folder(folder: Path, skip_damaged: bool = False) -> list[Scenario]:
    """Every scenario file in a folder, in name order. Seed files are strict; own files may be passed over."""
    paths = sorted(path for pattern in ("*.yaml", "*.yml", "*.json") for path in folder.glob(pattern))
    out = []
    for path in paths:
        try:
            out.append(load(path))
        except Exception as exc:
            if not skip_damaged:
                raise
            print(f"xil: skipped damaged scenario {path}: {type(exc).__name__}", file=sys.stderr)
    return out


class Corpus:
    def __init__(self, folder: Path):
        self.folder = folder
        self.index = folder.parent / "corpus.json"
        folder.mkdir(parents=True, exist_ok=True)
        self.entries: dict[str, Entry] = {}
        self._load()

    def __len__(self) -> int:
        return len(self.entries)

    def _load(self) -> None:
        """Indexed entries first, in their order; files without an index row have no features yet."""
        found = {scenario.id: scenario for scenario in read_folder(self.folder, skip_damaged=True)}
        rows = json.loads(self.index.read_text(encoding="utf-8"))["entries"] if self.index.exists() else []
        for row in rows:
            if row["id"] in found:
                scenario = found.pop(row["id"])
                self.entries[row["id"]] = Entry(scenario, tuple(row["features"]), row["run"], row["picks"])
        for key, scenario in found.items():
            self.entries[key] = Entry(scenario)

    def unmeasured(self) -> list[Scenario]:
        """Entries known only as files: they have to run once before their features count."""
        return [entry.scenario for entry in self.entries.values() if not entry.features]

    def add(self, scenario: Scenario, features: Iterable[str], run: int) -> None:
        """Keep the scenario with the features it brought; the file is written once."""
        entry = self.entries.get(scenario.id)
        if entry is None:
            dump(scenario, self.folder / f"{scenario.id}.yaml")
            entry = self.entries[scenario.id] = Entry(scenario, run=run)
        entry.features = tuple(sorted(set(entry.features) | set(features)))

    def pick(self, rng: random.Random, coverage: Coverage) -> Scenario:
        """Recent entries and entries with rare features are chosen more often; each choice lowers the weight."""
        entries = list(self.entries.values())
        weights = [self._energy(entry, index / len(entries), coverage) for index, entry in enumerate(entries)]
        entry = rng.choices(entries, weights)[0]
        entry.picks += 1
        return entry.scenario

    @staticmethod
    def _energy(entry: Entry, age_rank: float, coverage: Coverage) -> float:
        rarity = sum(1.0 / coverage.count.get(feature, 1) for feature in entry.features)
        return (rarity + 0.05) * (1.0 + 2.0 * age_rank) / (1.0 + entry.picks) ** 0.5

    def save(self) -> None:
        rows = [{"id": key, "features": list(e.features), "run": e.run, "picks": e.picks}
                for key, e in self.entries.items()]
        write_json(self.index, {"schema": SCHEMA, "entries": rows})
