# SPDX-License-Identifier: Apache-2.0
"""A device in the bus line: the only way to lose, delay or change frames of a real bus. No implementation here."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class InlineDevice(Protocol):
    """for_us 0 means until the run ends."""

    def drop(self, bus: str, can_id: int, for_us: int) -> None: ...

    def delay(self, bus: str, can_id: int, delay_us: int, for_us: int) -> None: ...

    def corrupt(self, bus: str, can_id: int, byte: int, xor: int, for_us: int) -> None: ...
