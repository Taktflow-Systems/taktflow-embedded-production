# SPDX-License-Identifier: Apache-2.0
"""Oracles that hold for every system: they need no profile."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from xil.contract import Event, Frame, Status, Verdict


class NodeAlive:
    """No node may end by itself. A node the scenario kills, restarts or freezes is excused from that instant on."""

    name = "node_alive"
    _EXCUSING = {"node.kill", "node.restart", "node.freeze"}

    def __init__(self, scenario=None):
        self._excused: set[str] = set()
        self._failures: list[Verdict] = []

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None:
        if not isinstance(item, Event):
            return
        if item.kind == "stimulus" and item.data.get("action") in self._EXCUSING:
            self._excused.add(str(item.data.get("args", {}).get("node", "")))
        elif item.kind == "node" and item.data.get("state") == "exited" and item.source not in self._excused:
            code = item.data.get("code")
            self._failures.append(Verdict(self.name, Status.FAIL, item.t_us, f"{item.source} ended with code {code}",
                                          f"{self.name}:{item.source}:{code}", evidence=dict(item.data)))

    def finish(self, t_us: int) -> Sequence[Verdict]:
        return self._failures or [Verdict(self.name, Status.PASS, t_us, "every node kept running")]
