# SPDX-License-Identifier: Apache-2.0
"""What a test can do to the vehicle: the driver, the environment, plant faults and the engine's faults.

The driver reaches the CVC as its two byte UDP command on port 9100 (Spi_Posix.c, as sent by
gateway/fault_inject/pedal_udp.py): a 14 bit pedal angle, 0xE500 to press the emergency stop, 0xE5FF to
release it. A for_ms ends a pedal value with pedal 0 and a pressed stop with its release.
env.obstacle reaches the FZC lidar through FZC_Virtual_Sensors.
Steering wheel and brake pedal have two sensors each, port 9101: one byte sensor (0, 1 steering, 2, 3 brake), then
its raw value, low byte first; above 14 bits the sensor does not answer. Calibration and the 5 degrees or 5 percent
that two sensors may differ are written out here from SSR-CVC-037, not taken from Swc_DriverInput.c.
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
INPUT_PORT = 9101
DRIVER_ACTIONS = frozenset({"driver.pedal", "driver.estop", "driver.steer", "driver.brake", "driver.input_offset",
                            "driver.input_silent", "driver.input_stuck"})
INPUTS = ("steer", "brake")
_VALID = {"steer": (1342, 15042, 750), "brake": (900, 11100, 500)}  # lowest, highest, largest difference
_FULL_SCALE, _SILENT = 0x3FFF, 0xFFFF
_ONE_SAMPLE_US, _QUIET_US = 10_000, 50_000  # one bad sample is no fault (TSR-053), unless the next one comes soon
_REPEAT_US = 100_000  # a CVC that restarts finds the sensors where they are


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
        "driver.steer": {"deg": _range(-45, 45, 5)},
        "driver.brake": {"pct": _range(0, 100, 5)},
        "driver.input_offset": {"input": {"choices": list(INPUTS)}, "sensor": {"choices": [0, 1]},
                                "raw": _range(-12000, 12000, 250)},
        "driver.input_silent": {"input": {"choices": list(INPUTS)}, "sensor": {"choices": [0, 1]}},
        "driver.input_stuck": {"input": {"choices": list(INPUTS)}, "sensor": {"choices": [0, 1]}},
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


def input_raw(name: str, value: float) -> int:
    """Sensor value of a wheel angle in degrees or a brake pedal in percent."""
    return round(8192 + 150 * value) if name == "steer" else round(1000 + 100 * value)


class Inputs:
    """Steering wheel and brake pedal: what the driver does, and what their four sensors say about it."""

    LIMITS = {"driver.steer": ("deg", -45, 45), "driver.brake": ("pct", 0, 100)}

    def __init__(self) -> None:
        self.wish = {"steer": 0.0, "brake": 0.0}
        self._wish_ends: dict[str, int] = {}
        self._faults: dict[tuple[str, int], tuple[str, float, int | None]] = {}  # sensor -> kind, value, end
        self._sent: dict[int, int] = {}
        self._repeated_us = 0
        self._was_bad = dict.fromkeys(INPUTS, False)  # a fault the CVC may have confirmed, for good
        self._bad_from: dict[str, int] = {}  # a fault that is there now: since when
        self._bad_until: dict[str, int] = {}  # one that was there for a single sample: until when

    def apply(self, stimulus: Stimulus, now_us: int) -> None:
        action, args = stimulus.action, dict(stimulus.args)
        end = now_us + stimulus.for_ms * 1000 if stimulus.for_ms else None
        if action in self.LIMITS:
            argument, low, high = self.LIMITS[action]
            value = args.get(argument)
            if set(args) != {argument} or not isinstance(value, (int, float)) or not low <= value <= high:
                raise ValueError(f"{action} takes {argument} from {low} to {high}, not {args}")
            name = action.partition(".")[2]
            self.wish[name] = float(value)
            self._wish_ends.pop(name, None)
            if end is not None:
                self._wish_ends[name] = end
            return
        kind = action.rpartition("_")[2]
        wanted = {"input", "sensor", "raw"} if kind == "offset" else {"input", "sensor"}
        if set(args) != wanted or args["input"] not in INPUTS or args["sensor"] not in (0, 1):
            raise ValueError(f"{action} takes {sorted(wanted)} with input steer or brake and sensor 0 or 1, not {args}")
        name, sensor = args["input"], int(args["sensor"])
        self._faults[name, sensor] = (kind, args["raw"] if kind == "offset" else input_raw(name, self.wish[name]), end)

    def raw(self, name: str, sensor: int) -> int:
        """What this sensor says now."""
        raw = input_raw(name, self.wish[name])
        kind, value, _ = self._faults.get((name, sensor), ("", 0, None))
        if kind == "silent":
            return _SILENT
        return min(_FULL_SCALE, max(0, round(raw + value if kind == "offset" else value))) if kind else raw

    def usable(self, name: str) -> list[int]:
        low, high, _ = _VALID[name]
        return [raw for raw in (self.raw(name, sensor) for sensor in (0, 1)) if low <= raw <= high]

    def bad(self, name: str) -> bool:
        """A fault the CVC has to find: a sensor without a valid value, or two that differ too much."""
        usable = self.usable(name)
        return len(usable) < 2 or abs(usable[0] - usable[1]) > _VALID[name][2]

    def _note(self, name: str, t_us: int) -> None:
        """One bad sample is forgotten after a quiet time. Two in a row, or the next one within that time, are not."""
        if t_us - self._bad_until.get(name, t_us) > _QUIET_US:
            self._bad_until.pop(name)
        if self.bad(name):
            self._was_bad[name] = self._was_bad[name] or name in self._bad_until
            self._bad_from.setdefault(name, t_us)
        elif name in self._bad_from:
            self._was_bad[name] = self._was_bad[name] or t_us - self._bad_from.pop(name) > _ONE_SAMPLE_US
            self._bad_until[name] = t_us

    def _doubt(self, name: str) -> float:
        return float(self._was_bad[name] or name in self._bad_from or name in self._bad_until)

    def truth(self) -> dict[str, float]:
        steer, brake = self.usable("steer"), self.usable("brake")
        return {"driver_steer_deg": self.wish["steer"], "driver_brake_pct": self.wish["brake"],
                "steer_input_deg": (sum(steer) / len(steer) - 8192) / 150 if steer else 0.0,
                "steer_input_bad": float(self.bad("steer")), "steer_input_was_bad": self._doubt("steer"),
                "brake_input_pct": min(100.0, max(0.0, (max(brake) - 1000) / 100)) if brake else 0.0,
                "brake_inputs_usable": float(len(brake)),
                "brake_input_bad": float(self.bad("brake")), "brake_input_was_bad": self._doubt("brake")}

    def frames(self, t_us: int) -> list[bytes]:
        """The datagrams of this instant: what changed, and every 100 ms all that is not at rest."""
        for name, end in list(self._wish_ends.items()):
            if t_us >= end:
                del self._wish_ends[name]
                self.wish[name] = 0.0
        self._faults = {key: fault for key, fault in self._faults.items() if fault[2] is None or t_us < fault[2]}
        for name in INPUTS:
            self._note(name, t_us)
        repeat = t_us - self._repeated_us >= _REPEAT_US
        if repeat:
            self._repeated_us = t_us
        out = []
        for channel in range(4):
            name, sensor = INPUTS[channel // 2], channel % 2
            raw, rest = self.raw(name, sensor), input_raw(name, 0)
            if raw != self._sent.get(channel, rest) or (repeat and raw != rest):
                self._sent[channel] = raw
                out.append(struct.pack("<BH", channel, raw))
        return out


class Driver:
    """Pedals, steering wheel and emergency stop button, with the releases that for_ms asks for."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._now_us = 0
        self._releases: dict[str, tuple[int, int]] = {}
        self._inputs = Inputs()

    def truth(self) -> dict[str, float]:
        """What the driver really does, and what the sensors say about it, before the CVC judges them."""
        return self._inputs.truth()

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
        elif action in DRIVER_ACTIONS:
            self._inputs.apply(stimulus, self._now_us)
            self._send_inputs(engine)
            return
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
        self._send_inputs(engine)

    def _send_inputs(self, engine: Engine) -> None:
        for payload in self._inputs.frames(self._now_us):
            engine.datagram("cvc", INPUT_PORT, payload)

    @staticmethod
    def _send(engine: Engine, command: int) -> None:
        engine.datagram("cvc", PEDAL_PORT, struct.pack("<H", command))
