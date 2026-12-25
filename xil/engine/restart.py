# SPDX-License-Identifier: Apache-2.0
"""Restart with a reset cause, for every engine that starts programs: the node option `restart_env`.

It maps a cause to the environment the program is started with. The engines know no cause names."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def restart_environments(options: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    return {str(cause): {str(key): str(value) for key, value in dict(env).items()}
            for cause, env in dict(options.get("restart_env") or {}).items()}


def environment_after(node: str, environments: Mapping[str, Mapping[str, str]], cause: str | None) -> dict[str, str]:
    """The extra environment of the next start; no cause is a power cycle, an unknown one is refused."""
    if cause is None:
        return {}
    if cause not in environments:
        raise ValueError(f"argument 'reset': node {node} has no 'restart_env' for {cause!r}")
    return dict(environments[cause])
