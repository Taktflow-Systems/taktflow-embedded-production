# SPDX-License-Identifier: Apache-2.0
"""Export a stored run: all frames as an ASC trace, chosen signals as CSV."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from pathlib import Path

from xil import registry
from xil.contract import Frame
from xil.record.store import load_run


def to_asc(run: str | Path, path: str | Path) -> dict[str, int]:
    """Write the frames with times from the start of the run. Returns bus name -> channel as python-can reads it."""
    import can

    frames = [item for item in load_run(run).items() if isinstance(item, Frame)]
    channels = {bus: number for number, bus in enumerate(sorted({frame.bus for frame in frames}))}
    writer = can.ASCWriter(str(path))
    try:
        # the first entry fixes time zero of the file; without it the first frame would become time zero
        writer.log_event("Start of run", 0.0)
        for frame in frames:
            writer.on_message_received(can.Message(
                timestamp=frame.t_us / 1e6, arbitration_id=frame.id, data=frame.data, channel=channels[frame.bus],
                is_extended_id=frame.id > 0x7FF, is_fd=len(frame.data) > 8, is_rx=True))
    finally:
        writer.stop()
    return channels


def to_csv(run: str | Path, path: str | Path, signals: Sequence[str], profile: str = "") -> None:
    """One row per frame that carries a chosen signal; the other columns hold their last value."""
    stored = load_run(run)
    decoder = registry.create("profile", profile or stored.record["manifest"]["profile"])
    held: dict[str, float | str] = dict.fromkeys(signals, "")
    with open(path, "w", newline="", encoding="utf-8") as stream:
        out = csv.writer(stream)
        out.writerow(["t_ms", *signals])
        for item in stored.items():
            values = decoder.decode(item) if isinstance(item, Frame) else None
            found = {name: values[name] for name in signals if name in values} if values else {}
            if found:
                held.update(found)
                out.writerow([item.t_us / 1000, *held.values()])
