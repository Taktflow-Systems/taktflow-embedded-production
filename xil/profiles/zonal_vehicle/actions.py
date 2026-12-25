# SPDX-License-Identifier: Apache-2.0
"""What a test can do to the vehicle: the driver, the environment, plant faults and the engine's faults.

The driver reaches the CVC as its two byte UDP command on port 9100 (Spi_Posix.c, as sent by
gateway/fault_inject/pedal_udp.py): a 14 bit pedal angle, 0xE500 to press the emergency stop, 0xE5FF to
release it. A for_ms ends a pedal value with pedal 0 and a pressed stop with its release.
env.obstacle reaches the FZC lidar through FZC_Virtual_Sensors. The CVC has no steering or brake input.
"""

from __future__ import annotations

import struct
from typing import Any

from gateway.fault_inject.pedal_udp import ESTOP_ACTIVATE, ESTOP_CLEAR, PEDAL_NEUTRAL_ANGLE, pedal_pct_to_angle
from xil.contract import Engine, Stimulus, Unsupported
from xil.profiles.zonal_vehicle.codec import SENSOR_MESSAGES, database
from xil.profiles.zonal_vehicle.plant import SENSORS

NODES = ("bcm", "cvc", "fzc", "icu", "rzc", "sc", "tcu")
PEDAL_PORT = 9100
DRIVER_ACTIONS = frozenset({"driver.pedal", "driver.estop"})


def _range(low: float, high: float, step: float) -> dict[str, float]:
    return {"min": low, "max": high, "step": step}


def action_space() -> dict[str, dict[str, Any]]:
    """action -> argument -> range or choices; for_ms 0 means until the end of the run.

    The bus and node arguments are those of the lockstep engine (xil/engine/lockstep/faults.py)."""
    # The virtual sensor frames are the simulation's sensor wires; the vehicle has none, so no bus fault on them.
    ids = {"choices": sorted(m.frame_id for m in database().messages if m.name not in SENSOR_MESSAGES)}
    node = {"choices": list(NODES)}
    for_ms = _range(0, 5000, 50)
    space: dict[str, dict[str, Any]] = {
        "driver.pedal": {"pct": _range(0, 100, 5)},
        "driver.estop": {"active": {"choices": [True, False]}},
        "env.grade": {"pct": _range(-20, 20, 1)},
        "env.obstacle": {"distance_m": _range(0.02, 12.0, 0.02)},  # the range of the TFMini-S, TSR-020
        "plant.overcurrent": {"current_ma": _range(26000, 40000, 500)},
        "plant.creep_current": {"current_ma": _range(100, 3000, 100)},
        "plant.stall": {},
        "plant.motor_temp": {"temp_c": _range(20, 150, 5)},
        "plant.battery": {"mv": _range(6000, 18000, 250)},
        "plant.steer_stuck": {"deg": _range(-45, 45, 5)},
        "plant.brake_stuck": {"pct": _range(0, 100, 5)},
        "plant.brake_supply": {"on": {"choices": [False]}},  # the brake servo's own fuse (SD-01)
        "plant.sensor_bias": {"sensor": {"choices": list(SENSORS)}, "offset": _range(-3000, 3000, 50)},
        "bus.drop": {"id": ids}, "bus.delay": {"id": ids, "ms": _range(1, 500, 1)},
        "bus.corrupt": {"id": ids, "byte": _range(0, 7, 1), "xor": _range(1, 255, 1)}, "bus.replay": {"id": ids},
        "bus.inject": {"id": ids, "data": {"choices": ["00" * 8, "ff" * 8]}, "period_ms": _range(1, 100, 1)},
        "bus.flood": {"id": ids}, "node.kill": {"node": node}, "node.freeze": {"node": node},
        "node.clock": {"node": node, "ppm": _range(-50000, 50000, 1000)},
    }
    space = {action: {**arguments, "for_ms": for_ms} for action, arguments in space.items()}
    space["node.restart"] = {"node": node, "off_ms": _range(0, 5000, 50)}  # says its own duration, takes no for_ms
    return space


class Driver:
    """Pedal and emergency stop button, with the releases that for_ms asks for."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._now_us = 0
        self._releases: dict[str, tuple[int, int]] = {}

    def apply(self, engine: Engine, stimulus: Stimulus) -> None:
        action, args = stimulus.action, dict(stimulus.args)
        if action == "driver.pedal":
            pct = args.get("pct")
            if set(args) != {"pct"} or not isinstance(pct, (int, float)) or not 0 <= pct <= 100:
                raise ValueError(f"driver.pedal takes pct from 0 to 100, not {args}")
            command = pedal_pct_to_angle(pct) if pct > 0 else PEDAL_NEUTRAL_ANGLE
            release = PEDAL_NEUTRAL_ANGLE
        elif action == "driver.estop":
            if set(args) != {"active"} or not isinstance(args["active"], bool):
                raise ValueError(f"driver.estop takes active true or false, not {args}")
            command = ESTOP_ACTIVATE if args["active"] else ESTOP_CLEAR
            release = ESTOP_CLEAR
        else:
            raise Unsupported(action)
        self._send(engine, command)
        self._releases.pop(action, None)
        if stimulus.for_ms and command != release:
            self._releases[action] = (self._now_us + stimulus.for_ms * 1000, release)

    def tick(self, engine: Engine, t_us: int) -> None:
        """Called once per plant period: releases what is over."""
        if t_us == 0:
            self.reset()
        self._now_us = t_us
        for action, (end, release) in list(self._releases.items()):
            if t_us >= end:
                del self._releases[action]
                self._send(engine, release)

    @staticmethod
    def _send(engine: Engine, command: int) -> None:
        engine.datagram("cvc", PEDAL_PORT, struct.pack("<H", command))
