# SPDX-License-Identifier: Apache-2.0
"""One CAN bus through python-can: a receive thread that stamps frames, and a send that several threads may use."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

import can

_STAMP_TRUST_S = 5.0


class Port:
    """arrived(bus, id, data, age_s) is called for every data frame; frames with an id in replies go there instead."""

    def __init__(self, name: str, options: Mapping[str, Any], arrived: Callable[[str, int, bytes, float], None]):
        self.name, self.arrived = name, arrived
        self.replies: dict[int, queue.Queue[bytes]] = {}
        self.bus = can.Bus(**options)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._receive, daemon=True)
        self._thread.start()

    def send(self, can_id: int, data: bytes) -> None:
        message = can.Message(arbitration_id=can_id, data=data, is_extended_id=can_id > 0x7FF)
        with self._lock:
            self.bus.send(message, timeout=0.05)

    def _receive(self) -> None:
        while not self._stop.is_set():
            message = self.bus.recv(0.02)
            if message is None or message.is_error_frame or message.is_remote_frame:
                continue
            # The interface's own stamp is used when it is on the host clock; some devices count from power-on.
            age = time.time() - message.timestamp
            age = age if 0 <= age < _STAMP_TRUST_S else 0.0
            waiting = self.replies.get(message.arbitration_id)
            if waiting is not None:
                waiting.put(bytes(message.data))
            else:
                self.arrived(self.name, message.arbitration_id, bytes(message.data), age)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self.bus.shutdown()
