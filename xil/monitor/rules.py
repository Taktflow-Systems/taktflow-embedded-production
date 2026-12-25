# SPDX-License-Identifier: Apache-2.0
"""The allowed state edges of a profile, read from the same source its rules use. A profile may have none."""

from __future__ import annotations

import importlib


def allowed_edges(profile: str) -> tuple[list[tuple[str, str]], dict[str, str], str]:
    """(allowed edges by state name, state value as text -> name, where they come from or why there are none)."""
    if not profile.isidentifier():
        return [], {}, "no rule file"
    try:
        reader = importlib.import_module(f"xil.profiles.{profile}.vsm")
        machine = reader.read_state_machine()
    except ModuleNotFoundError:
        return [], {}, "this profile has no state rule"
    except (OSError, ValueError) as exc:
        return [], {}, f"the state rule cannot be read: {exc}"
    names = {str(value): name for name, value in machine.states.items()}
    edges = sorted((names[str(a)], names[str(b)]) for a, b in machine.edges)
    return edges, names, reader.SOURCE.name
