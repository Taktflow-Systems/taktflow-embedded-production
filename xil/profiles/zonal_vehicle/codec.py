# SPDX-License-Identifier: Apache-2.0
"""Frames of the vehicle through gateway/taktflow_vehicle.dbc: decoding, and the two virtual sensor frames.

A signal is named "Message.Signal", the signal name of the DBC without its "Message_" prefix.
FZC_Virtual_Sensors (0x600) and RZC_Virtual_Sensors (0x601) are what the sensor feeders of FZC and RZC read
in place of SPI and ADC; no ECU owns them, so the test side may send them. They carry no E2E protection.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from xil.contract import Frame

DBC = Path(__file__).resolve().parents[3] / "gateway" / "taktflow_vehicle.dbc"
# sensor frame -> (node that reads it, signal -> value of the plant)
_SENSOR_FRAMES = {
    "FZC_Virtual_Sensors": ("fzc", {"SteerAngle_Raw": "steer_raw", "BrakePos_ADC": "brake_adc",
                                    "BrakeCurrent_mA": "brake_current_ma",
                                    "LidarDistance_cm": "lidar_distance_cm"}),
    "RZC_Virtual_Sensors": ("rzc", {"MotorCurrent_mA": "motor_current_ma", "MotorTemp_dC": "motor_temp_dc",
                                    "BattVoltage_mV": "battery_mv", "MotorSpeed_RPM": "motor_rpm"}),
}


@lru_cache(maxsize=None)
def database() -> Any:
    import cantools

    return cantools.database.load_file(str(DBC))


SENSOR_MESSAGES = frozenset(_SENSOR_FRAMES)


class Codec:
    def __init__(self) -> None:
        self._messages = {message.frame_id: (message, {signal.name: f"{message.name}.{_short(message, signal)}"
                                                       for signal in message.signals})
                          for message in database().messages}

    def __deepcopy__(self, memo: dict[int, Any]) -> "Codec":
        return self  # nothing here changes after the start, and a copy takes 45 ms

    def decode(self, frame: Frame) -> Mapping[str, float] | None:
        """None for an identifier the DBC does not have and for data too short for its signals."""
        entry = self._messages.get(frame.id)
        if entry is None:
            return None
        message, names = entry
        if len(frame.data) < message.length:
            return None
        values = message.decode(frame.data, decode_choices=False)
        return {names[name]: value for name, value in values.items()}

    def sensor_frames(self, values: Mapping[str, float]) -> list[tuple[int, bytes, str]]:
        """(identifier, data, reading node) of each virtual sensor frame."""
        out = []
        for name, (node, signals) in _SENSOR_FRAMES.items():
            message = database().get_message_by_name(name)
            data = message.encode({f"{name}_{signal}": values[key] for signal, key in signals.items()})
            out.append((message.frame_id, data, node))
        return out


def _short(message: Any, signal: Any) -> str:
    return signal.name.removeprefix(message.name + "_")
