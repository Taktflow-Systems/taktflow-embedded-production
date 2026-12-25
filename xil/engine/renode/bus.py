# SPDX-License-Identifier: Apache-2.0
"""One CAN bus in simulated time: frame times and arbitration as in the lockstep kernel, no stuff bits, no errors."""

from __future__ import annotations

from xil.contract import Frame


def frame_us(can_id: int, length: int, bitrate: int) -> int:
    bits = 47 + (20 if can_id > 0x7FF else 0) + 8 * length
    return (bits * 1_000_000 + bitrate - 1) // bitrate


def on_grid(t_us: int, grid_us: int) -> int:
    """The next instant k * grid + grid / 2, at or after t_us: half a grid off the millisecond ticks of the images."""
    half = grid_us // 2
    return (t_us - half + grid_us - 1) // grid_us * grid_us + half


class CanBus:
    def __init__(self, bitrate: int, name: str = "can0"):
        self.name, self.bitrate = name, bitrate
        self._pending: list[tuple[int, int, int, bytes, str]] = []  # (ready, id, order, data, src)
        self._free = 0
        self._order = 0

    def submit(self, t_us: int, can_id: int, data: bytes, src: str) -> None:
        self._order += 1
        self._pending.append((t_us, can_id, self._order, data, src))

    def run(self, until_us: int) -> list[Frame]:
        """Frames complete by until_us. Everything submitted for a time up to until_us must be in already."""
        done: list[Frame] = []
        while self._pending:
            start = max(self._free, min(row[0] for row in self._pending))
            won = min((row for row in self._pending if row[0] <= start), key=lambda row: (row[1], row[2]))
            end = start + frame_us(won[1], len(won[3]), self.bitrate)
            if end > until_us:
                break
            self._pending.remove(won)
            self._free = end
            done.append(Frame(end, self.name, won[1], won[3], won[4]))
        return done
