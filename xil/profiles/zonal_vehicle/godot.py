# SPDX-License-Identifier: Apache-2.0
"""The drive model of the zonal vehicle for the Godot plant (xil.plant.godot): everything but the motion of the body."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from xil.contract import Stimulus
from xil.profiles.zonal_vehicle.plant import GRAVITY, VehiclePlant


class GodotVehicle:
    """The Python vehicle plant with its motion replaced by the rigid body of the scene.

    Its names, stimuli, sensors and truth stay; obstacle_m is what the scene's ray cast sees.
    """

    range_m = 100.0

    def __init__(self, **parameters: float):
        self._car = VehiclePlant(**parameters)
        self.capabilities = self._car.capabilities
        self.period_us = self._car.period_us
        self.mass_kg = self._car.parameters.mass_kg
        self._place: dict[str, float | None] | None = None
        self._placed = False

    def reset(self, seed: int) -> None:
        self._car.reset(seed)
        self._place, self._placed = None, False

    def apply(self, stimulus: Stimulus) -> None:
        self._car.apply(stimulus)
        if stimulus.action == "env.obstacle":
            self._place, self._placed = {"distance_m": self._car.obstacle_m}, True

    def command(self, t_us: int, actuators: Mapping[str, float]) -> Mapping[str, Any]:
        """Forces for this tick: motor and servos from the plant, resistances from its parameters."""
        car = self._car
        car.advance(t_us)
        drive = car.actuate(actuators)
        slope, resist, brake = car.road_forces()
        if car.has_effect("plant.stall"):
            drive, brake = 0.0, 4.0 * self.mass_kg * GRAVITY
        out = {"drive_force_n": drive, "brake_force_n": brake, "resist_force_n": resist, "slope_force_n": slope,
               "steer_deg": car.steer_deg}
        if self._placed and not car.has_effect("env.obstacle"):
            self._place, self._placed = {"distance_m": None}, False
        if self._place is not None:
            out["obstacle"], self._place = self._place, None
        return out

    def observe(self, t_us: int, body: Mapping[str, float], truth: Mapping[str, float]) -> Mapping[str, float]:
        seen = body["obstacle_m"] if body["obstacle_m"] < self.range_m else None
        self._car.follow(body["speed_mps"], truth["position_m"], seen)
        return self._car.sense()

    def truth(self) -> Mapping[str, float]:
        return self._car.truth()
