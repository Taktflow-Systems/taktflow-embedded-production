# SPDX-License-Identifier: Apache-2.0
"""No physics: for worlds in which the real hardware is the plant, and for replays."""

from __future__ import annotations

from collections.abc import Mapping

from xil.contract import Stimulus, Unsupported


class NoPlant:
    capabilities: frozenset[str] = frozenset()

    def __init__(self, folder=None, period_us: int = 10_000):
        self.period_us = period_us

    def reset(self, seed: int) -> None:
        """Nothing to reset."""

    def step(self, t_us: int, actuators: Mapping[str, float]) -> Mapping[str, float]:
        return {}

    def truth(self) -> Mapping[str, float]:
        return {}

    def apply(self, stimulus: Stimulus) -> None:
        raise Unsupported(stimulus.action, "this world has no simulated plant")

    def close(self) -> None:
        """Nothing to close."""
