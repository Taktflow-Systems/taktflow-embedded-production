# SPDX-License-Identifier: Apache-2.0
"""Physics of the vehicle: what the motor bridge, the relay and the two servos drive, and what the sensors see.

No policy: the plant holds no vehicle state, raises no fault codes and protects nothing; that is the ECUs' work.
Drive power needs an enabled motor bridge with a direction and a duty AND a closed safety relay. The motor
current is regulated by the inverter (current proportional to duty), which is what the thresholds of the
ECUs expect. A fault current (overcurrent, creep) stands for a shorted switch: it gives torque whatever the
bridge is told (forwards without a direction) and only the relay stops it.
The relay supplies the steering servo; the brake servo has its own fused supply (SD-01), which
plant.brake_supply takes away with on false. Without supply, or without a command (the key is absent), a servo has
no holding torque and takes no new command: the steering stays where it is (no load is modelled) and the brake
releases. The speed sensor has no direction, a limit of this world.

Actuators read: motor_duty_pct, motor_direction (1, -1, 0), motor_enabled, relay_closed, steer_cmd_deg,
brake_cmd_pct. Sensors returned, in the units of the virtual sensor frames: motor_current_ma, motor_temp_dc,
motor_rpm, battery_mv, steer_raw (14 bit, -45..45 deg), brake_adc (0..1000), brake_current_ma, lidar_distance_cm.
The lidar reads the obstacle of env.obstacle, which comes closer by the distance driven, else a far wall.
A sensor_bias offset is in those units.
Truth "drive_torque_nm" is the signed torque bridge or fault apply at the motor shaft before the speed
limit of the motor takes it away: it is exactly 0 whenever nothing drives. Noise comes from one generator seeded by reset(); no host time.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from xil.contract import Stimulus, Unsupported

GRAVITY = 9.81
STEER_RAW_MAX = 16383
_SENSOR_LIMITS = {"motor_current_ma": (0, 65535), "motor_temp_dc": (0, 2000), "motor_rpm": (0, 10000),
                  "battery_mv": (0, 20000), "steer_raw": (1, STEER_RAW_MAX), "brake_adc": (0, 1000),
                  "brake_current_ma": (0, 3000), "lidar_distance_cm": (0, 65535)}  # a lidar beyond 12 m says so
SENSORS = tuple(sorted(_SENSOR_LIMITS))
_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "env.grade": ("pct",), "env.obstacle": ("distance_m",), "plant.overcurrent": ("current_ma",),
    "plant.creep_current": ("current_ma",), "plant.stall": (), "plant.motor_temp": ("temp_c",),
    "plant.battery": ("mv",), "plant.steer_stuck": ("deg",), "plant.brake_stuck": ("pct",),
    "plant.sensor_bias": ("sensor", "offset"), "plant.brake_supply": ("on",)}
_OPTIONAL = {"plant.steer_stuck", "plant.brake_stuck"}


@dataclass(frozen=True)
class VehicleParameters:
    """"old plant" is gateway/plant_sim_py; "assumed" is a small 12 V demonstrator chosen for this platform."""

    mass_kg: float = 20.0                  # assumed
    wheel_radius_m: float = 0.08           # assumed
    gear_ratio: float = 10.0               # assumed: motor turns per wheel turn
    gear_efficiency: float = 0.8           # assumed
    motor_constant_nm_a: float = 0.02865   # 12 V over the no-load speed, old plant motor_model.py
    no_load_rpm: float = 4000.0            # old plant motor_model.py
    rated_current_ma: float = 25000.0      # at 100 % duty, old plant motor_model.py and the table of sc_plausibility.c
    speed_taper: float = 0.2               # assumed: torque falls to 0 over this last part of the speed range
    rolling_coefficient: float = 0.015     # assumed
    drag_n_per_mps2: float = 0.07          # assumed: 0.5 * 1.2 kg/m3 * Cd 0.8 * 0.15 m2
    viscous_n_per_mps: float = 0.5         # assumed: bearing and gear friction
    brake_force_n: float = 100.0           # assumed, at 100 % brake position
    ambient_c: float = 25.0                # old plant motor_model.py
    heat_c_per_s_per_a2: float = 0.001     # old plant motor_model.py R_THERMAL
    cooling_time_s: float = 80.0           # old plant motor_model.py R_COOL
    battery_nominal_mv: float = 12600.0    # old plant battery_model.py
    battery_resistance_mohm: float = 50.0  # old plant battery_model.py
    steer_rate_deg_s: float = 30.0         # old plant steering_model.py and FZC_STEER_RTC_RATE_DEG_S
    steer_limit_deg: float = 45.0          # old plant steering_model.py
    steer_current_ma_per_deg: float = 20.0  # old plant steering_model.py
    brake_rate_pct_s: float = 200.0        # old plant brake_model.py
    brake_current_ma_per_pct: float = 15.0  # old plant brake_model.py
    # Without supply or PWM: no holding torque, the linkage releases the brake (assumed, no data sheet or document).
    unpowered_brake_release_pct_s: float = 200.0
    current_noise_ma: float = 30.0         # assumed, one standard deviation, only while current flows
    temp_noise_dc: float = 1.5             # assumed
    rpm_noise: float = 2.0                 # assumed, only while turning
    voltage_noise_mv: float = 20.0         # assumed
    steer_noise_raw: float = 8.0           # assumed; 8 counts are 0.04 deg, the FZC limit is 5 deg
    brake_noise_adc: float = 2.0           # assumed; the FZC limit is 2 % = 20 counts
    lidar_clear_cm: float = 1000.0         # assumed: what the lidar sees with no obstacle, inside 12 m (TSR-020)
    lidar_noise_cm: float = 1.5            # assumed; 50 equal readings are a stuck sensor (FSR-012)


def _approach(value: float, target: float, step: float) -> float:
    return target if abs(target - value) <= step else value + math.copysign(step, target - value)


class VehiclePlant:
    capabilities = frozenset(_ARGUMENTS)
    period_us = 10_000

    def __init__(self, folder: Any = None, **parameters: float):
        self.parameters = VehicleParameters(**parameters)
        self.reset(1)

    def reset(self, seed: int) -> None:
        p = self.parameters
        self._random = random.Random(seed)
        self._lidar_random = random.Random(f"lidar {seed}")  # its own, the other sensors keep their noise
        self._t_us = 0
        self._effects: dict[str, tuple[Any, int | None]] = {}
        self.speed = self.position = self.rpm = self.current_ma = 0.0
        self.temp_c, self.battery_mv = p.ambient_c, p.battery_nominal_mv
        self.steer_deg = self.brake_pct = 0.0
        self.obstacle_m: float | None = None
        self.drive_torque_nm = 0.0
        self._relay = False
        self._steer_error = self._brake_error = 0.0

    def apply(self, stimulus: Stimulus) -> None:
        action, args = stimulus.action, dict(stimulus.args)
        if action not in _ARGUMENTS:
            raise Unsupported(action)
        wanted = set(_ARGUMENTS[action])
        if set(args) - wanted or (action not in _OPTIONAL and wanted - set(args)):
            raise ValueError(f"{action} takes {sorted(wanted)}, not {sorted(args)}")
        end = self._t_us + stimulus.for_ms * 1000 if stimulus.for_ms else None
        if action == "plant.sensor_bias":
            if args["sensor"] not in _SENSOR_LIMITS:
                raise ValueError(f"{action}: sensor must be one of {list(SENSORS)}")
            self._effects[f"{action}:{args['sensor']}"] = (float(args["offset"]), end)
            return
        value = float(args[_ARGUMENTS[action][0]]) if args else None
        if action in _OPTIONAL and value is None:
            value = self.steer_deg if action == "plant.steer_stuck" else self.brake_pct
        if action == "env.obstacle":
            self.obstacle_m = max(0.0, value)
        self._effects[action] = (value, end)

    def _expire(self) -> None:
        for name, (_, end) in list(self._effects.items()):
            if end is not None and self._t_us > end:
                del self._effects[name]
                if name == "env.obstacle":
                    self.obstacle_m = None

    def _value(self, name: str, otherwise: Any = None) -> Any:
        return self._effects[name][0] if name in self._effects else otherwise

    def step(self, t_us: int, actuators: Mapping[str, float]) -> Mapping[str, float]:
        self.advance(t_us)
        self._move(self.actuate(actuators), self.period_us / 1e6)
        return self.sense()

    def advance(self, t_us: int) -> None:
        """Start of a period: the time of the stimuli, and the end of those that are over."""
        self._t_us = t_us
        self._expire()

    def actuate(self, actuators: Mapping[str, float]) -> float:
        """Motor and servos for one period; returns the force at the wheels, positive forwards."""
        force = self._motor(actuators)
        self._servos(actuators, self.period_us / 1e6)
        return force

    def road_forces(self) -> tuple[float, float, float]:
        """Forces along the road: slope (positive against forwards), resistance and brake (both against the motion)."""
        p = self.parameters
        angle = math.atan(self._value("env.grade", 0.0) / 100.0)
        weight = p.mass_kg * GRAVITY
        resist = (weight * math.cos(angle) * p.rolling_coefficient + p.drag_n_per_mps2 * self.speed ** 2
                  + p.viscous_n_per_mps * abs(self.speed))
        return weight * math.sin(angle), resist, p.brake_force_n * self.brake_pct / 100.0

    def has_effect(self, action: str) -> bool:
        """Whether a stimulus of this name is still active."""
        return action in self._effects

    def follow(self, speed_mps: float, position_m: float, obstacle_m: float | None) -> None:
        """Takes the motion of a body that something else moved, in place of the motion equation."""
        self.speed, self.position, self.obstacle_m = speed_mps, position_m, obstacle_m
        self._turn()

    def sense(self) -> dict[str, int]:
        """End of a period: heat and battery, then the sensor values."""
        self._heat_and_battery(self.period_us / 1e6)
        return self._sensors()

    def _turn(self) -> None:
        p = self.parameters
        self.rpm = abs(self.speed) / p.wheel_radius_m * p.gear_ratio * 60.0 / (2.0 * math.pi)

    def _motor(self, actuators: Mapping[str, float]) -> float:
        """Sets the current and returns the force at the wheels, positive forwards."""
        p = self.parameters
        self._relay = actuators.get("relay_closed", 0.0) > 0.5
        duty = max(0.0, min(100.0, actuators.get("motor_duty_pct", 0.0))) / 100.0
        direction = math.copysign(1.0, actuators.get("motor_direction", 0.0)) if actuators.get("motor_direction") else 0.0
        powered = bool(self._relay and actuators.get("motor_enabled", 0.0) > 0.5 and direction and duty > 0.0)
        driven = p.rated_current_ma * duty if powered else 0.0
        fault = max(self._value("plant.overcurrent", 0.0), self._value("plant.creep_current", 0.0))
        self.current_ma = max(driven, fault) if self._relay else 0.0
        if not powered:
            direction = direction or 1.0
        self.drive_torque_nm = direction * p.motor_constant_nm_a * self.current_ma / 1000.0 if self.current_ma else 0.0
        if not self.current_ma:
            return 0.0
        if fault > driven:
            duty = 1.0  # a short puts the whole supply on the motor
        target = p.no_load_rpm * duty * self.battery_mv / p.battery_nominal_mv
        turning = self.speed * direction / p.wheel_radius_m * p.gear_ratio * 60.0 / (2.0 * math.pi)
        share = max(0.0, min(1.0, (target - turning) / (p.speed_taper * target))) if target > 0 else 0.0
        return self.drive_torque_nm * share * p.gear_ratio * p.gear_efficiency / p.wheel_radius_m

    def _servos(self, actuators: Mapping[str, float], dt: float) -> None:
        p = self.parameters
        steer_on = actuators.get("relay_closed", 0.0) > 0.5 and "steer_cmd_deg" in actuators
        brake_on = bool(self._value("plant.brake_supply", 1.0)) and "brake_cmd_pct" in actuators
        limit = p.steer_limit_deg
        steer = max(-limit, min(limit, actuators["steer_cmd_deg"])) if steer_on else self.steer_deg
        brake = max(0.0, min(100.0, actuators["brake_cmd_pct"])) if brake_on else 0.0
        rate = p.brake_rate_pct_s if brake_on else p.unpowered_brake_release_pct_s
        self.steer_deg = self._value("plant.steer_stuck", _approach(self.steer_deg, steer, p.steer_rate_deg_s * dt))
        self.brake_pct = self._value("plant.brake_stuck", _approach(self.brake_pct, brake, rate * dt))
        self._steer_error = abs(steer - self.steer_deg) if steer_on else 0.0
        self._brake_error = abs(brake - self.brake_pct) if brake_on else 0.0

    def _move(self, drive_force: float, dt: float) -> None:
        p = self.parameters
        slope, resist, brake = self.road_forces()
        free = self.speed + (drive_force - slope) / p.mass_kg * dt
        left = abs(free) - (resist + brake) / p.mass_kg * dt
        self.speed = math.copysign(left, free) if left > 0.0 and "plant.stall" not in self._effects else 0.0
        self.position += self.speed * dt
        self._turn()
        if self.obstacle_m is not None:
            self.obstacle_m = max(0.0, self.obstacle_m - self.speed * dt)

    def _heat_and_battery(self, dt: float) -> None:
        p = self.parameters
        amps = self.current_ma / 1000.0
        self.temp_c += (amps ** 2 * p.heat_c_per_s_per_a2 - (self.temp_c - p.ambient_c) / p.cooling_time_s) * dt
        self.temp_c = self._value("plant.motor_temp", self.temp_c)
        self.battery_mv = self._value("plant.battery", p.battery_nominal_mv - amps * p.battery_resistance_mohm)

    def _sensors(self) -> dict[str, int]:
        p = self.parameters
        steer_raw = (self.steer_deg + p.steer_limit_deg) / (2.0 * p.steer_limit_deg) * STEER_RAW_MAX
        exact = {
            "motor_current_ma": (self.current_ma, p.current_noise_ma if self.current_ma else 0.0),
            "motor_temp_dc": (self.temp_c * 10.0, p.temp_noise_dc),
            "motor_rpm": (self.rpm, p.rpm_noise if self.rpm else 0.0),
            "battery_mv": (self.battery_mv, p.voltage_noise_mv),
            "steer_raw": (steer_raw, p.steer_noise_raw),
            "brake_adc": (self.brake_pct * 10.0, p.brake_noise_adc),
            "brake_current_ma": (self._brake_error * p.brake_current_ma_per_pct, 0.0)}
        seen_cm = p.lidar_clear_cm if self.obstacle_m is None else self.obstacle_m * 100.0
        exact["lidar_distance_cm"] = (seen_cm, 0.0)
        out = {}
        for name, (value, sigma) in exact.items():
            low, high = _SENSOR_LIMITS[name]
            if name == "lidar_distance_cm":
                value += self._lidar_random.gauss(0.0, p.lidar_noise_cm)
            noisy = value + self._value(f"plant.sensor_bias:{name}", 0.0) + (self._random.gauss(0.0, sigma) if sigma else 0.0)
            out[name] = max(low, min(high, round(noisy)))
        return out

    def truth(self) -> Mapping[str, float]:
        state = {"speed_mps": self.speed, "position_m": self.position, "motor_rpm": self.rpm,
                 "motor_current_ma": self.current_ma, "motor_temp_c": self.temp_c, "battery_mv": self.battery_mv,
                 "steer_deg": self.steer_deg, "brake_pct": self.brake_pct, "relay_closed": float(self._relay),
                 "drive_torque_nm": self.drive_torque_nm}
        clear = self.parameters.lidar_clear_cm / 100.0  # no obstacle: the far wall, so that a rule sees it go
        state["obstacle_m"] = clear if self.obstacle_m is None else self.obstacle_m
        return {key: round(value, 3) for key, value in state.items()}

    def close(self) -> None:
        """Nothing to close."""
