# SPDX-License-Identifier: Apache-2.0
"""Plugin tables. The core finds parts by name and imports them on first use, so a missing part breaks only its user."""

from __future__ import annotations

import importlib
from typing import Any

BUILTIN = {
    "engine": {
        "lockstep": "xil.engine.lockstep:LockstepEngine",
        "realtime": "xil.engine.realtime:RealtimeEngine",
        "renode": "xil.engine.renode:RenodeEngine",
        "replay": "xil.engine.replay:ReplayEngine",
        "toy": "xil.testing.toy:ToyEngine",
    },
    "plant": {
        "vehicle": "xil.profiles.zonal_vehicle.plant:VehiclePlant",
        "godot": "xil.plant.godot:GodotPlant",
        "none": "xil.plant.none:NoPlant",
        "toy": "xil.testing.toy:ToyPlant",
    },
    "profile": {
        "zonal_vehicle": "xil.profiles.zonal_vehicle:ZonalVehicle",
        "toy": "xil.testing.toy:ToyProfile",
    },
}
_EXTRA: dict[str, dict[str, Any]] = {kind: {} for kind in BUILTIN}


def register(kind: str, name: str, factory: Any) -> None:
    """Add or replace a part: a "module:Class" text or a callable."""
    _table(kind)
    _EXTRA[kind][name] = factory


def _table(kind: str) -> dict[str, Any]:
    if kind not in BUILTIN:
        raise KeyError(f"no plugin table {kind!r}; known: {sorted(BUILTIN)}")
    return {**BUILTIN[kind], **_EXTRA[kind]}


def names(kind: str) -> list[str]:
    return sorted(_table(kind))


def create(kind: str, name: str, **options: Any) -> Any:
    table = _table(kind)
    if name not in table:
        raise KeyError(f"no {kind} {name!r}; known: {sorted(table)}")
    target = table[name]
    if isinstance(target, str):
        module, _, attribute = target.partition(":")
        target = getattr(importlib.import_module(module), attribute)
    return target(**options)
