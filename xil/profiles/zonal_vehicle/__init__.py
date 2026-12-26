# SPDX-License-Identifier: Apache-2.0
"""Profile of the zonal vehicle: seven ECUs, one CAN bus, and the bindings between them and the physics.

Actuators: wiring.py. Frames: codec.py. What a test can do: actions.py. Coverage: features.py.
Physics: plant.py. Judges: oracles.py with rules.yaml.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from xil.contract import Engine, Frame, Oracle, Plant, Probe, Stimulus
from xil.profiles.zonal_vehicle import actions, wiring
from xil.profiles.zonal_vehicle.codec import Codec
from xil.profiles.zonal_vehicle.features import Features
from xil.record.compare import Tolerances

BUS = "can0"


class ZonalVehicle:
    name = "zonal_vehicle"

    def __init__(self) -> None:
        self._codec = Codec()
        self._driver = actions.Driver()
        self._watchdog = wiring.Watchdog()

    def probes(self) -> Sequence[Probe]:
        return list(wiring.PROBES)

    def actuators(self, engine: Engine) -> Mapping[str, float]:
        values = wiring.actuators(engine)
        return {**values, "relay_closed": 0.0} if self._watchdog.tripped else values

    def sensors(self, engine: Engine, t_us: int, values: Mapping[str, float]) -> None:
        """Once per plant period; the driver's for_ms ends here too, as this is the profile's only clock."""
        self._driver.tick(engine, t_us)
        if t_us == 0:
            self._watchdog.reset()
        self._watchdog.tick(engine, t_us)
        for can_id, data, node in self._codec.sensor_frames(values):
            engine.send(BUS, can_id, data, to=(node,))

    def truth(self) -> Mapping[str, float]:
        return self._driver.truth()

    def apply(self, engine: Engine, plant: Plant, stimulus: Stimulus) -> None:
        if stimulus.action.startswith("driver."):
            self._driver.apply(engine, stimulus)
        else:
            plant.apply(stimulus)

    def capabilities(self, engine: Engine, plant: Plant) -> frozenset[str]:
        return actions.DRIVER_ACTIONS | (frozenset(plant.capabilities))

    def decode(self, frame: Frame) -> Mapping[str, float] | None:
        return self._codec.decode(frame)

    def oracles(self, expectations: Sequence[Mapping[str, Any]]) -> Sequence[Oracle]:
        from xil.profiles.zonal_vehicle.oracles import build

        return build(expectations)

    def features(self) -> Features:
        return Features()

    def tolerances(self) -> Tolerances:
        """For two runs in different worlds: counters and check bytes follow the phase of the sender, not behaviour."""
        noise = {"Battery_Status.BatteryVoltage_mV": 60, "Lidar_Distance.Range_cm": 6, "Lidar_Distance.SignalStrength": 100,
                 "Motor_Temperature.WindingTemp1_C": 1, "Motor_Temperature.WindingTemp2_C": 1}
        return Tolerances(states=("Vehicle_State.Mode", "SC_Status.RelayEnergized"), state_time_ms=60, signals=noise,
                          ignore=("*.E2E_*", "*AliveCounter", "*CRC8"))

    def action_space(self) -> Mapping[str, Mapping[str, Any]]:
        return actions.action_space()
