# SPDX-License-Identifier: Apache-2.0
"""The vehicle physics: launch, coast, brake, stall, obstacle, faults and repeatability."""

import pytest

from xil.contract import Plant, Stimulus, Unsupported
from xil.profiles.zonal_vehicle.plant import VehicleParameters, VehiclePlant

IDLE = {"motor_duty_pct": 0.0, "motor_direction": 0.0, "motor_enabled": 0.0, "relay_closed": 1.0,
        "steer_cmd_deg": 0.0, "brake_cmd_pct": 0.0}
DRIVE = {**IDLE, "motor_duty_pct": 50.0, "motor_direction": 1.0, "motor_enabled": 1.0}


class Run:
    def __init__(self, plant: VehiclePlant):
        self.plant, self.t, self.sensors = plant, 0, {}

    def go(self, seconds: float, actuators=IDLE) -> dict:
        for _ in range(round(seconds * 100)):
            self.sensors = dict(self.plant.step(self.t, actuators))
            self.t += self.plant.period_us
        return dict(self.plant.truth())


def fresh(seed: int = 1, **parameters) -> Run:
    plant = VehiclePlant(**parameters)
    plant.reset(seed)
    return Run(plant)


def test_the_plant_satisfies_the_contract():
    assert isinstance(VehiclePlant(), Plant)
    assert VehiclePlant().period_us == 10_000


def test_launch_drives_the_car_and_draws_the_current_the_safety_controller_expects():
    truth = fresh().go(3.0, DRIVE)
    assert truth["speed_mps"] > 1.0 and truth["position_m"] > 1.0 and truth["drive_torque_nm"] == pytest.approx(0.02865 * 12.5, abs=0.001)
    assert truth["motor_current_ma"] == pytest.approx(12_500, rel=0.01)
    assert truth["motor_rpm"] > 1000


def test_full_duty_of_the_controller_stays_below_its_overcurrent_limit():
    truth = fresh().go(5.0, {**DRIVE, "motor_duty_pct": 95.0})
    assert 20_000 < truth["motor_current_ma"] < 25_000
    assert truth["speed_mps"] < 3.4


@pytest.mark.parametrize("cut", [{"relay_closed": 0.0}, {"motor_enabled": 0.0}, {"motor_direction": 0.0}])
def test_an_open_relay_or_a_disabled_bridge_removes_drive_power_whatever_the_duty(cut):
    run = fresh()
    moving = run.go(3.0, DRIVE)
    truth = run.go(1.0, {**DRIVE, **cut})
    assert truth["drive_torque_nm"] == 0.0 and truth["motor_current_ma"] == 0.0
    assert truth["speed_mps"] < moving["speed_mps"]
    assert fresh().go(2.0, {**DRIVE, **cut})["speed_mps"] == 0.0


@pytest.mark.parametrize("grade", [0, 5])
def test_with_no_drive_and_the_brake_free_the_speed_falls_and_never_rises_from_nothing(grade):
    run = fresh()
    run.go(3.0, DRIVE)
    if grade == 0:
        speeds = [run.go(0.5)["speed_mps"] for _ in range(60)]
        assert all(after <= before for before, after in zip(speeds, speeds[1:], strict=False))
        assert speeds[-1] == 0.0
    else:
        run.plant.apply(Stimulus("env.grade", {"pct": grade}))
        assert run.go(8.0)["speed_mps"] < 0.0, "uphill without drive or brake the car rolls back"


def test_the_brake_stops_the_car_sooner_than_coasting_and_holds_it_on_a_grade():
    coast, brake = fresh(), fresh()
    coast.go(3.0, DRIVE)
    brake.go(3.0, DRIVE)
    braked = brake.go(1.5, {**IDLE, "brake_cmd_pct": 100.0})
    assert braked["speed_mps"] == 0.0 and braked["brake_pct"] == 100.0
    assert coast.go(1.5)["speed_mps"] > 0.0
    brake.plant.apply(Stimulus("env.grade", {"pct": 10}))
    assert brake.go(2.0, {**IDLE, "brake_cmd_pct": 100.0})["speed_mps"] == 0.0


def test_the_brake_servo_moves_at_its_rate():
    run = fresh()
    assert run.go(0.1, {**IDLE, "brake_cmd_pct": 100.0})["brake_pct"] == pytest.approx(20.0)


def test_steering_follows_the_servo_command_at_30_degrees_a_second_within_its_stops():
    run = fresh()
    assert run.go(0.5, {**IDLE, "steer_cmd_deg": 90.0})["steer_deg"] == pytest.approx(15.0)
    assert run.go(3.0, {**IDLE, "steer_cmd_deg": 90.0})["steer_deg"] == 45.0


def test_reverse_drives_backwards():
    truth = fresh().go(2.0, {**DRIVE, "motor_direction": -1.0})
    assert truth["speed_mps"] < -0.5 and truth["position_m"] < 0.0


def test_a_stall_stops_the_rotor_and_the_car_while_the_current_stays():
    run = fresh()
    run.go(2.0, DRIVE)
    run.plant.apply(Stimulus("plant.stall"))
    truth = run.go(1.0, DRIVE)
    assert truth["motor_rpm"] == 0.0 and truth["speed_mps"] == 0.0 and truth["motor_current_ma"] > 10_000
    assert run.sensors["motor_rpm"] == 0


def test_the_obstacle_comes_nearer_as_the_car_moves_and_never_goes_below_zero():
    run = fresh()
    run.plant.apply(Stimulus("env.obstacle", {"distance_m": 5.0}))
    assert run.go(0.1)["obstacle_m"] == 5.0
    near = run.go(2.0, DRIVE)
    assert near["obstacle_m"] == pytest.approx(5.0 - near["position_m"], abs=0.01)
    assert run.go(10.0, DRIVE)["obstacle_m"] == 0.0


@pytest.mark.parametrize("action", ["plant.overcurrent", "plant.creep_current"])
def test_a_fault_current_flows_without_a_command_but_not_through_an_open_relay(action):
    run = fresh()
    run.plant.apply(Stimulus(action, {"current_ma": 28_000}))
    truth = run.go(0.5)
    assert truth["motor_current_ma"] == 28_000 and truth["speed_mps"] > 0.0 and truth["drive_torque_nm"] > 0.0
    cut = run.go(0.5, {**IDLE, "relay_closed": 0.0})
    assert cut["motor_current_ma"] == 0.0 and cut["drive_torque_nm"] == 0.0


def test_for_ms_ends_an_effect():
    run = fresh()
    run.go(0.1)
    run.plant.apply(Stimulus("plant.creep_current", {"current_ma": 900}, for_ms=100))
    assert run.go(0.1)["motor_current_ma"] == 900
    assert run.go(0.05)["motor_current_ma"] == 0.0


def test_temperature_battery_and_stuck_actuators_can_be_forced():
    run = fresh()
    for stimulus in (Stimulus("plant.motor_temp", {"temp_c": 110}, for_ms=200), Stimulus("plant.battery", {"mv": 9000}),
                     Stimulus("plant.steer_stuck", {"deg": 20}), Stimulus("plant.brake_stuck")):
        run.plant.apply(stimulus)
    truth = run.go(0.2, {**IDLE, "brake_cmd_pct": 100.0})
    assert (truth["motor_temp_c"], truth["battery_mv"]) == (110.0, 9000.0)
    assert (truth["steer_deg"], truth["brake_pct"]) == (20.0, 0.0)
    assert 100.0 < run.go(1.0)["motor_temp_c"] < 110.0, "after the effect the motor cools by itself"


def test_the_battery_sags_under_load():
    assert fresh().go(1.0, DRIVE)["battery_mv"] == pytest.approx(12_600 - 12.5 * 50)


def test_a_sensor_bias_changes_the_sensor_and_not_the_truth():
    run = fresh()
    run.plant.apply(Stimulus("plant.sensor_bias", {"sensor": "battery_mv", "offset": -3000}))
    truth = run.go(0.5)
    assert truth["battery_mv"] == 12_600 and run.sensors["battery_mv"] == pytest.approx(9600, abs=100)


def test_sensors_are_noisy_and_in_the_range_of_their_signals():
    run = fresh()
    seen = []
    for _ in range(100):
        run.go(0.01)
        seen.append(run.sensors)
    for name in ("motor_temp_dc", "battery_mv", "steer_raw"):
        assert len({row[name] for row in seen}) > 3, name
    assert all(row["motor_rpm"] == 0 and row["motor_current_ma"] == 0 for row in seen)
    assert all(0 <= row["brake_adc"] <= 1000 and 1 <= row["steer_raw"] <= 16383 for row in seen)


def test_the_same_seed_and_inputs_give_the_same_outputs():
    def trace(seed):
        run = fresh(seed)
        return [(run.go(0.05, DRIVE), run.sensors) for _ in range(20)]

    assert trace(3) == trace(3)
    assert trace(3) != trace(4)


def test_reset_forgets_faults_and_motion():
    run = fresh()
    run.plant.apply(Stimulus("plant.stall"))
    run.go(1.0, DRIVE)
    run.plant.reset(1)
    run.t = 0
    assert run.go(1.0, DRIVE)["speed_mps"] > 0.5


def test_parameters_are_options_and_an_unknown_one_is_refused():
    assert fresh(mass_kg=40.0).go(0.5, DRIVE)["speed_mps"] < fresh().go(0.5, DRIVE)["speed_mps"]
    assert VehicleParameters().mass_kg > 0
    with pytest.raises(TypeError):
        VehiclePlant(mass=3)


@pytest.mark.parametrize("stimulus, error", [
    (Stimulus("plant.explode"), Unsupported),
    (Stimulus("plant.overcurrent"), ValueError),
    (Stimulus("env.grade", {"percent": 3}), ValueError),
    (Stimulus("plant.sensor_bias", {"sensor": "nose", "offset": 1}), ValueError),
])
def test_a_wrong_action_is_refused(stimulus, error):
    with pytest.raises(error):
        fresh().plant.apply(stimulus)


def test_a_body_moved_elsewhere_uses_the_same_motor_heat_and_sensors():
    """The public steps a second motion model (Godot) is built from give what step() gives."""
    whole, parts = fresh(seed=4), fresh(seed=4).plant
    for tick in range(300):
        parts.advance(tick * parts.period_us)
        force = parts.actuate(DRIVE)
        slope, resist, brake = parts.road_forces()
        assert force >= 0.0 and slope == 0.0 and resist > 0.0 and brake == 0.0
        sensors = whole.go(0.01, DRIVE) and whole.sensors
        parts.follow(whole.plant.speed, whole.plant.position, None)
        assert parts.sense() == sensors
    assert parts.truth() == whole.plant.truth()


def test_an_effect_is_seen_until_it_ends():
    plant = fresh().plant
    plant.apply(Stimulus("plant.stall", for_ms=20))
    assert plant.has_effect("plant.stall")
    plant.advance(30_000)
    assert not plant.has_effect("plant.stall")


def test_a_servo_without_command_holds_the_steering_and_releases_the_brake():
    run = fresh()
    moved = run.go(1.0, {**IDLE, "brake_cmd_pct": 100.0, "steer_cmd_deg": 15.0})
    after = run.go(1.0, {k: v for k, v in IDLE.items() if "cmd" not in k})
    assert moved["brake_pct"] == 100.0 and after["brake_pct"] == 0.0
    assert after["steer_deg"] == moved["steer_deg"] == 15.0


def test_an_open_relay_stops_the_steering_but_not_the_brake():
    """SD-01: the brake servo has its own fused supply."""
    run = fresh()
    run.go(3.0, DRIVE)
    after = run.go(1.0, {**IDLE, "relay_closed": 0.0, "brake_cmd_pct": 100.0, "steer_cmd_deg": -45.0})
    assert after["brake_pct"] == 100.0 and after["steer_deg"] == 0.0 and after["speed_mps"] == 0.0


def test_the_brake_supply_can_be_taken_away_and_given_back():
    """SD-01: only the brake servo loses it; a for_ms gives it back."""
    run, brake = fresh(), {**IDLE, "brake_cmd_pct": 100.0, "steer_cmd_deg": 15.0}
    run.go(1.0, brake)
    run.plant.apply(Stimulus("plant.brake_supply", {"on": False}, for_ms=500))
    off = run.go(0.5, brake)
    assert off["brake_pct"] == 0.0 and off["steer_deg"] == 15.0
    assert run.go(0.6, brake)["brake_pct"] == 100.0
    run.plant.apply(Stimulus("plant.brake_supply", {"on": False}))
    assert run.go(1.0, brake)["brake_pct"] == 0.0
    run.plant.apply(Stimulus("plant.brake_supply", {"on": True}))
    assert run.go(1.0, brake)["brake_pct"] == 100.0
    with pytest.raises(ValueError, match="takes"):
        run.plant.apply(Stimulus("plant.brake_supply"))


def test_the_lidar_reads_the_obstacle_else_a_far_wall_and_never_stands_still():
    plant = VehiclePlant()
    clear = [plant.step(i * 10_000, {})["lidar_distance_cm"] for i in range(200)]
    assert all(990 <= value <= 1010 for value in clear) and plant.truth()["obstacle_m"] == 10.0
    runs = [len(set(clear[i:i + 50])) for i in range(150)]
    assert min(runs) > 1, "50 equal readings would be a stuck sensor (FSR-012)"
    plant.apply(Stimulus("env.obstacle", {"distance_m": 0.3}, for_ms=100))
    assert plant.step(2_000_000, {})["lidar_distance_cm"] == pytest.approx(30, abs=6)
    plant.step(2_200_000, {})
    assert plant.truth()["obstacle_m"] == 10.0
