# SPDX-License-Identifier: Apache-2.0
"""The vehicle profile: codec, wiring, actions, features, world file and basic scenarios, on a fake engine."""

import importlib.util
import struct
import sys
import types
from pathlib import Path

import pytest

from xil import registry
from xil.contract import Engine, Event, Frame, Profile, Stimulus, Unsupported
from xil.profiles.zonal_vehicle import ZonalVehicle
from xil.profiles.zonal_vehicle.codec import Codec
from xil.profiles.zonal_vehicle.plant import VehiclePlant
from xil.scenario import load
from xil.world import World, load_manifest, manifest_from_dict

FOLDER = Path(__file__).resolve().parents[1] / "profiles" / "zonal_vehicle"
NODES = ("bcm", "cvc", "fzc", "icu", "rzc", "sc", "tcu")
if importlib.util.find_spec("xil.profiles.zonal_vehicle.oracles") is None:
    stand_in = types.ModuleType("xil.profiles.zonal_vehicle.oracles")
    stand_in.build = lambda expectations=(): []
    sys.modules[stand_in.__name__] = stand_in


class FakeEngine:
    capabilities = frozenset({"clock.virtual", "bus.drop", "node.kill"})

    def __init__(self, folder=None):
        self.values, self.sent, self.datagrams, self.frames, self.now = {}, [], [], [], 0

    def start(self, nodes, probes, seed):
        self.counts = {probe.key: probe.count for probe in probes}

    def advance(self, until_us):
        due = [frame for frame in self.frames if self.now < frame.t_us <= until_us]
        self.now = until_us
        return due

    def send(self, bus, can_id, data, *, to=()):
        self.sent.append((bus, can_id, data, tuple(to)))

    def datagram(self, node, port, payload):
        self.datagrams.append((node, port, payload))

    def probe(self, key):
        return tuple(self.values.get(key, (0.0,) * 16))

    def apply(self, stimulus):
        raise Unsupported(stimulus.action)

    def close(self):
        """Nothing to close."""


def angle(payload: bytes) -> int:
    return struct.unpack("<H", payload)[0]


def outputs(**values):
    engine = FakeEngine()
    gio = [0.0] * 16
    gio[0] = values.pop("relay", 1.0)
    engine.values["sc.gio_pin_state"] = gio
    for key, value in values.items():
        engine.values[key.replace("__", ".")] = value if isinstance(value, list) else [value]
    return ZonalVehicle().actuators(engine)


def test_the_profile_and_the_fake_satisfy_the_contracts():
    assert isinstance(ZonalVehicle(), Profile) and isinstance(FakeEngine(), Engine)
    assert registry.create("profile", "zonal_vehicle").name == "zonal_vehicle"


def test_actuators_are_read_from_fzc_rzc_and_sc_only():
    assert {probe.node for probe in ZonalVehicle().probes()} == {"fzc", "rzc", "sc"}


def test_with_initialised_drivers_the_registers_and_pins_are_what_drives():
    pins = [0.0] * 8
    pins[5] = pins[6] = 1.0
    got = outputs(rzc__pwm_num_channels=4, rzc__pwm_duty=[9500, 0, 0, 0, 0, 0, 0, 0], rzc__dio_initialized=1,
                  rzc__dio_channel_state=pins, rzc__Motor_Direction=1, fzc__pwm_num_channels=4,
                  fzc__pwm_duty=[0, 2000, 40, 0, 0, 0, 0, 0])
    assert got == {"motor_duty_pct": 95.0, "motor_direction": -1.0, "motor_enabled": 1.0, "relay_closed": 1.0,
                   "steer_cmd_deg": 45.0, "brake_cmd_pct": 40.0}
    assert outputs(rzc__pwm_num_channels=4, rzc__dio_initialized=1, rzc__Motor_Direction=0)["motor_enabled"] == 0.0


def test_without_initialised_drivers_the_values_the_software_hands_to_them_drive():
    got = outputs(rzc__Motor_DutyPct=47, rzc__Motor_Direction=0, fzc__Steering_PrevAngle10=-125,
                  fzc__Brake_PrevBrakeCmd=30, relay=0.0)
    assert got == {"motor_duty_pct": 47.0, "motor_direction": 1.0, "motor_enabled": 1.0, "relay_closed": 0.0,
                   "steer_cmd_deg": -12.5, "brake_cmd_pct": 30.0}
    assert outputs(rzc__Motor_DutyPct=47, rzc__Motor_FaultLatched=1)["motor_enabled"] == 0.0
    assert outputs(rzc__Motor_DutyPct=47, rzc__Motor_Direction=2)["motor_enabled"] == 0.0
    assert outputs(fzc__Brake_PrevBrakeCmd=0xFFFFFFFF)["brake_cmd_pct"] == 0.0, "no command received yet"
    assert outputs(fzc__Brake_PrevBrakeCmd=30, fzc__Brake_FaultLatched=1)["brake_cmd_pct"] == 100.0
    assert outputs(fzc__Steering_PrevAngle10=200, fzc__Steering_PwmDisableLevel=1)["steer_cmd_deg"] == 0.0


def test_sensors_are_the_two_virtual_frames_encoded_by_the_dbc_and_sent_only_to_their_node():
    engine = FakeEngine()
    plant = VehiclePlant()
    values = plant.step(0, {})
    ZonalVehicle().sensors(engine, 0, values)
    assert [(bus, can_id, to) for bus, can_id, _, to in engine.sent] == [("can0", 0x600, ("fzc",)),
                                                                         ("can0", 0x601, ("rzc",))]
    got = Codec().decode(Frame(0, "can0", 0x601, engine.sent[1][2]))
    assert got["RZC_Virtual_Sensors.BattVoltage_mV"] == values["battery_mv"]
    assert got["RZC_Virtual_Sensors.MotorTemp_dC"] == values["motor_temp_dc"]
    assert Codec().decode(Frame(0, "can0", 0x600, engine.sent[0][2]))[
        "FZC_Virtual_Sensors.SteerAngle_Raw"] == values["steer_raw"]


def test_decoding_names_signals_by_message_and_signal_and_ignores_the_unknown():
    codec = Codec()
    got = codec.decode(Frame(0, "can0", 0x100, bytes([0, 0, 4, 0x01, 30, 0])))
    assert got["Vehicle_State.Mode"] == 4 and got["Vehicle_State.TorqueRequest"] == 30
    assert codec.decode(Frame(0, "can0", 0x7FF, b"\x00")) is None
    assert codec.decode(Frame(0, "can0", 0x100, b"\x00")) is None


def test_the_pedal_and_the_estop_are_datagrams_to_the_cvc_and_end_after_for_ms():
    profile, engine, plant = ZonalVehicle(), FakeEngine(), VehiclePlant()
    profile.sensors(engine, 0, plant.step(0, {}))
    profile.apply(engine, plant, Stimulus("driver.pedal", {"pct": 50}, for_ms=30))
    profile.apply(engine, plant, Stimulus("driver.estop", {"active": True}, for_ms=20))
    assert [(node, port, angle(p)) for node, port, p in engine.datagrams] == [("cvc", 9100, 8191),
                                                                             ("cvc", 9100, 0xE500)]
    for t_us in (10_000, 20_000, 30_000, 40_000, 50_000):
        profile.sensors(engine, t_us, plant.step(t_us, {}))
    assert [angle(payload) for _, _, payload in engine.datagrams[2:]] == [0xE5FF, 410]


@pytest.mark.parametrize("pct, expected", [(0, 410), (1, 1114), (95, 15563), (100, 15973)])
def test_the_pedal_angle_is_the_one_of_the_fault_injector(pct, expected):
    # 0 and 16383 are the rails of the sensor: a pedal there is a sensor fault (SSR-CVC-005)
    engine = FakeEngine()
    ZonalVehicle().apply(engine, VehiclePlant(), Stimulus("driver.pedal", {"pct": pct}))
    assert angle(engine.datagrams[0][2]) == expected


def test_a_new_pedal_value_replaces_a_pending_release():
    profile, engine, plant = ZonalVehicle(), FakeEngine(), VehiclePlant()
    profile.apply(engine, plant, Stimulus("driver.pedal", {"pct": 50}, for_ms=10))
    profile.apply(engine, plant, Stimulus("driver.pedal", {"pct": 30}))
    profile.sensors(engine, 50_000, plant.step(50_000, {}))
    assert len(engine.datagrams) == 2


@pytest.mark.parametrize("stimulus, error", [
    (Stimulus("driver.pedal", {"percent": 5}), ValueError),
    (Stimulus("driver.pedal", {"pct": 101}), ValueError),
    (Stimulus("driver.estop"), ValueError),
    (Stimulus("driver.horn"), Unsupported),
    (Stimulus("env.obstacle", {"distance": 1}), ValueError),
])
def test_a_wrong_or_impossible_action_is_refused(stimulus, error):
    with pytest.raises(error):
        ZonalVehicle().apply(FakeEngine(), VehiclePlant(), stimulus)


def test_the_obstacle_reaches_the_fzc_in_its_virtual_sensor_frame():
    profile, engine, plant = ZonalVehicle(), FakeEngine(), VehiclePlant()
    assert {"env.obstacle", "driver.pedal", "plant.stall"} <= profile.capabilities(engine, plant)
    profile.apply(engine, plant, Stimulus("env.obstacle", {"distance_m": 3.0}))
    profile.sensors(engine, 0, plant.step(0, {}))
    got = Codec().decode(Frame(0, "can0", 0x600, engine.sent[0][2]))
    assert got["FZC_Virtual_Sensors.LidarDistance_cm"] == pytest.approx(300, abs=6)


def test_every_action_of_the_action_space_has_a_range_or_a_choice_list():
    space = ZonalVehicle().action_space()
    for action, arguments in space.items():
        for name, spec in arguments.items():
            assert spec.get("choices") or spec["min"] < spec["max"] and spec["step"] > 0, (action, name)
    assert set(space["node.kill"]["node"]["choices"]) == set(NODES)
    assert 0x011 in space["bus.drop"]["id"]["choices"]
    own = ZonalVehicle().capabilities(FakeEngine(), VehiclePlant())
    assert own == {action for action in space if not action.startswith(("bus.", "node."))}


def test_the_bus_and_node_actions_take_the_arguments_of_the_lockstep_engine():
    faults = pytest.importorskip("xil.engine.lockstep.faults", exc_type=ImportError)
    space = ZonalVehicle().action_space()
    offered = {action: set(arguments) - {"for_ms"} for action, arguments in space.items()
               if action.startswith(("bus.", "node."))}
    assert set(offered) == {action for action in faults.ACTIONS if action.startswith(("bus.", "node."))}
    for action, arguments in offered.items():
        _, required, optional = faults.ACTIONS[action]
        assert set(required) <= arguments <= set(required) | set(optional), action


def test_every_boundary_of_the_action_space_is_accepted():
    profile, engine, plant = ZonalVehicle(), FakeEngine(), VehiclePlant()
    for action, arguments in profile.action_space().items():
        if action.startswith(("bus.", "node.")):
            continue
        for index in (0, -1):
            args = {name: spec["choices"][index] if "choices" in spec else spec["min" if index == 0 else "max"]
                    for name, spec in arguments.items() if name != "for_ms"}
            profile.apply(engine, plant, Stimulus(action, args))


def frame(t_ms: int, can_id: int) -> Frame:
    return Frame(t_ms * 1000, "can0", can_id, b"")


def test_features_name_state_edges_faults_reactions_and_losses():
    features = ZonalVehicle().features()

    def state(mode, mask=0):
        return {"Vehicle_State.Mode": mode, "Vehicle_State.FaultMask": mask}

    features.feed(frame(10, 0x100), state(0))
    features.feed(frame(20, 0x011), {"FZC_Heartbeat.FaultStatus": 0})
    features.feed(frame(30, 0x100), state(1))
    features.feed(Event(40_000, "stimulus", "scenario", {"action": "bus.drop", "args": {}, "for_ms": 0}), None)
    features.feed(frame(300, 0x100), state(4, mask=0x40))
    features.feed(frame(310, 0x013), {"SC_Status.Mode": 3, "SC_Status.FaultReason": 1, "SC_Status.RelayEnergized": 0})
    features.feed(frame(320, 0x500), {"DTC_Broadcast.Number": 0xE301, "DTC_Broadcast.ECU_Source": 3})
    features.feed(Event(330_000, "truth", "plant", {"speed_mps": 2.5, "motor_current_ma": 12_000,
                                                    "motor_temp_c": 30, "battery_mv": 9000}), None)
    features.feed(Event(340_000, "node", "rzc", {"state": "exited"}), None)
    got = features.finish()
    assert {"vsm:INIT>RUN", "vsm:RUN>SAFE_STOP", "stim:bus.drop@RUN", "react:bus.drop>SAFE_STOP:<500ms",
            "fault:SAFE_STOP:fzc_comm", "loss:FZC_Heartbeat@RUN", "sc:mode:SAFE_STOP", "sc:reason:HB_TIMEOUT",
            "sc:relay:open@SAFE_STOP", "dtc:3:00E301", "speed:fast@SAFE_STOP", "current:high", "temp:normal",
            "voltage:uv_warn", "node:rzc:exited"} <= got
    assert all(name.count(":") >= 1 for name in got) and len(got) < 40


def inputs_at(times, *stimuli):
    """What the CVC gets on the driver input port at these times (ms): sensor -> raw value, per time."""
    profile, plant, engine, out = ZonalVehicle(), VehiclePlant(), FakeEngine(), []
    for t in times:
        engine.datagrams.clear()
        profile.sensors(engine, t * 1000, plant.step(t * 1000, {}))
        for at, stimulus in stimuli:
            if at == t:
                profile.apply(engine, plant, stimulus)
        out.append({p[0]: int.from_bytes(p[1:], "little") for _, port, p in engine.datagrams if port == 9101})
    return out, profile.truth()


def test_wheel_and_brake_reach_their_two_sensors_each_and_go_back_after_their_time():
    out, wish = inputs_at((0, 10, 20, 30, 40), (10, Stimulus("driver.steer", {"deg": -10}, for_ms=20)),
                          (20, Stimulus("driver.brake", {"pct": 30})))
    assert out == [{}, {0: 6692, 1: 6692}, {2: 4000, 3: 4000}, {0: 8192, 1: 8192}, {}]
    assert wish == {"driver_steer_deg": 0.0, "driver_brake_pct": 30.0, "steer_input_deg": 0.0, "steer_input_bad": 0.0,
                    "steer_input_was_bad": 0.0, "brake_input_pct": 30.0, "brake_inputs_usable": 2.0,
                    "brake_input_bad": 0.0, "brake_input_was_bad": 0.0}


def test_what_is_not_at_rest_is_said_again_for_a_cvc_that_restarted():
    out, _ = inputs_at((0, 10, 50, 100, 110, 200), (10, Stimulus("driver.brake", {"pct": 100})))
    assert out == [{}, {2: 11000, 3: 11000}, {}, {2: 11000, 3: 11000}, {}, {2: 11000, 3: 11000}]


def test_a_faulty_input_sensor_leaves_the_other_one_and_the_truth_alone():
    out, wish = inputs_at((0, 10, 20, 30, 40), (10, Stimulus("driver.input_silent", {"input": "steer", "sensor": 1}, for_ms=10)),
                          (10, Stimulus("driver.input_stuck", {"input": "brake", "sensor": 0})),
                          (30, Stimulus("driver.brake", {"pct": 20})),
                          (40, Stimulus("driver.input_offset", {"input": "steer", "sensor": 0, "raw": -12000})))
    assert out == [{}, {1: 0xFFFF}, {1: 8192}, {3: 3000}, {0: 0}]
    assert wish["driver_brake_pct"] == 20.0


@pytest.mark.parametrize("stimuli, wanted", [
    ([("driver.steer", {"deg": 10}), ("driver.input_offset", {"input": "steer", "sensor": 0, "raw": 750})],
     {"steer_input_deg": 12.5, "steer_input_bad": 0, "steer_input_was_bad": 0}),
    ([("driver.input_offset", {"input": "steer", "sensor": 0, "raw": 751})], {"steer_input_bad": 1, "steer_input_was_bad": 1}),
    ([("driver.input_silent", {"input": "steer", "sensor": 1}), ("driver.steer", {"deg": -20})],
     {"steer_input_deg": -20, "steer_input_bad": 1}),
    ([("driver.input_stuck", {"input": "brake", "sensor": 1}), ("driver.brake", {"pct": 50})],
     {"brake_input_pct": 50, "brake_inputs_usable": 2, "brake_input_bad": 1}),
    ([("driver.brake", {"pct": 50}), ("driver.input_offset", {"input": "brake", "sensor": 0, "raw": 12000})],
     {"brake_input_pct": 50, "brake_inputs_usable": 1, "brake_input_bad": 1}),
    ([("driver.input_silent", {"input": "brake", "sensor": n}) for n in (0, 1)],
     {"brake_input_pct": 0, "brake_inputs_usable": 0, "brake_input_bad": 1})])
def test_the_truth_says_what_the_input_sensors_say(stimuli, wanted):
    _, got = inputs_at((0, 10, 20), *((10, Stimulus(action, args)) for action, args in stimuli))
    assert {key: got[key] for key in wanted} == wanted


@pytest.mark.parametrize("faults, was_bad", [
    ([(10, 10)], 0), ([(10, 20)], 1), ([(10, 10), (30, 10)], 1), ([(10, 10), (60, 10)], 1), ([(10, 10), (80, 10)], 0)],
    ids=["one-sample", "two-samples", "every-second", "40-ms-later", "far-apart"])
def test_an_input_fault_that_is_over_was_there_unless_it_hit_one_sample_only(faults, was_bad):
    """XP-51 V1: the CVC forgives one bad sample, so its judges must go on after it."""
    stimuli = [(at, Stimulus("driver.input_silent", {"input": "brake", "sensor": 0}, for_ms=ms)) for at, ms in faults]
    _, soon = inputs_at(range(0, faults[-1][0] + 30, 10), *stimuli)
    _, got = inputs_at(range(0, 300, 10), *stimuli)
    assert soon["brake_input_was_bad"] == 1
    assert (got["brake_input_bad"], got["brake_input_was_bad"], got["steer_input_was_bad"]) == (0, was_bad, 0)


@pytest.mark.parametrize("action, args", [
    ("driver.steer", {"deg": 46}), ("driver.steer", {"pct": 5}), ("driver.brake", {"pct": -1}), ("driver.brake", {}),
    ("driver.input_silent", {"input": "pedal", "sensor": 0}), ("driver.input_stuck", {"input": "steer", "sensor": 2}),
    ("driver.input_offset", {"input": "steer", "sensor": 0})])
def test_a_wrong_driver_input_is_refused(action, args):
    with pytest.raises(ValueError):
        ZonalVehicle().apply(FakeEngine(), VehiclePlant(), Stimulus(action, args))


@pytest.mark.parametrize("path", sorted((FOLDER / "worlds").glob("*.yaml")), ids=lambda p: p.stem)
def test_every_world_file_is_a_valid_manifest(path):
    assert load_manifest(path).name == path.stem


def test_the_race_world_is_the_software_world_with_shifted_starts():
    base, races = (load_manifest(FOLDER / "worlds" / f"{name}.yaml") for name in ("sil", "sil-races"))
    assert races.nodes == base.nodes and races.plant == base.plant
    assert races.engine_options == {"start_offset_us": 10000}


def test_the_world_file_names_seven_software_nodes_on_one_bus():
    manifest = load_manifest(FOLDER / "worlds" / "sil.yaml")
    assert manifest.engine == "lockstep" and manifest.plant == "vehicle"
    assert sorted(manifest.bindings) == list(NODES) and set(manifest.bindings.values()) == {"software"}
    for node in manifest.nodes:
        assert node.buses == {"vcan0": "can0"} and node.options["program"] == "{ecus}/" + node.name
        assert node.options["env"]["CAN_INTERFACE"] == "vcan0"
    cvc = {node.name: node for node in manifest.nodes}["cvc"]
    assert cvc.options["env"]["SPI_PEDAL_UDP_PORT"] == "9100" and cvc.options["udp"] == [9100, 9101]
    assert cvc.options["env"]["SPI_DRIVER_UDP_PORT"] == "9101"


@pytest.mark.parametrize("path", sorted((FOLDER / "scenarios" / "basic").glob("*.yaml")), ids=lambda p: p.stem)
def test_every_basic_scenario_loads_runs_in_this_world_and_has_known_checks(path):
    faults = pytest.importorskip("xil.engine.lockstep.faults", exc_type=ImportError)
    scenario = load(path)
    profile = ZonalVehicle()
    assert scenario.actions <= frozenset(faults.ACTIONS) | profile.capabilities(FakeEngine(), VehiclePlant())
    assert scenario.expect and profile.oracles(scenario.expect)


def test_the_basic_scenarios_cover_their_cases():
    names = sorted(path.stem for path in (FOLDER / "scenarios" / "basic").glob("*.yaml"))
    assert names == ["brake-command-loss", "brake-input-fault", "brake-input-flicker", "brake-input-wrong-and-steady",
                     "brake-while-accelerating", "derating-at-part-load", "drive-and-coast", "drive-turn-and-brake",
                     "emergency-zone", "estop-in-turn", "estop-while-driving", "fzc-heartbeat-loss",
                     "input-faults-of-one-sample", "lidar-message-lost", "motor-overcurrent", "obstacle-ahead",
                     "obstacle-at-full-speed", "relay-open-brakes", "start-and-idle", "steer-input-drift",
                     "steer-input-fault", "steer-input-flicker", "steer-to-the-limit", "uds-functional"]


def test_the_world_runs_the_vehicle_with_this_profile():
    registry.register("engine", "fake", FakeEngine)
    nodes = {name: {"binding": "software"} for name in NODES}
    manifest = manifest_from_dict({"schema": "xil.world/1", "name": "fake", "profile": "zonal_vehicle",
                                   "engine": {"kind": "fake"}, "plant": {"kind": "vehicle"}, "nodes": nodes})
    with World(manifest) as world:
        result = world.run(load(FOLDER / "scenarios" / "basic" / "drive-and-coast.yaml"))
        assert world.engine.datagrams and len(world.engine.sent) == 2 * (result.simulated_us // 10_000 + 1)


def test_an_fzc_that_is_not_running_sends_no_servo_command():
    assert not {"steer_cmd_deg", "brake_cmd_pct"} & set(outputs(fzc__pwm_num_channels=0, fzc__Brake_PrevBrakeCmd=0,
                                                               fzc__Steering_PrevAngle10=0,
                                                               fzc__Steering_PwmDisableLevel=0,
                                                               fzc__Brake_FaultLatched=0))


def test_the_virtual_sensor_wires_get_no_bus_faults():
    space = ZonalVehicle().action_space()
    for action in ("bus.drop", "bus.delay", "bus.corrupt", "bus.replay", "bus.inject", "bus.flood"):
        assert not {0x600, 0x601} & set(space[action]["id"]["choices"]), action
        assert 0x011 in space[action]["id"]["choices"]


def relay_after(wdi_every_ms, end_ms, closed=1.0):
    """relay_closed as the plant sees it, with WDI toggling every wdi_every_ms (0: never)."""
    profile, engine = ZonalVehicle(), FakeEngine()
    pins = [0.0] * 16
    pins[0] = closed
    values = VehiclePlant().step(0, {})
    for t_ms in range(0, end_ms + 1, 10):
        if wdi_every_ms and t_ms % wdi_every_ms == 0:
            pins[5] = 1.0 - pins[5]
        engine.values["sc.gio_pin_state"] = list(pins)
        profile.sensors(engine, t_ms * 1000, values)
    return profile.actuators(engine)["relay_closed"]


def test_the_sc_watchdog_drops_the_relay_only_when_wdi_stands_still():
    assert relay_after(10, 3000) == 1.0
    assert relay_after(0, 1500) == 1.0
    assert relay_after(0, 1700) == 0.0


def test_the_watchdog_restarts_the_sc_once_with_its_reset_cause(monkeypatch):
    applied = []
    monkeypatch.setattr(FakeEngine, "capabilities", FakeEngine.capabilities | {"node.restart"})
    monkeypatch.setattr(FakeEngine, "apply", lambda self, stimulus: applied.append(stimulus))
    assert relay_after(0, 2500) == 0.0
    assert [(s.action, dict(s.args)) for s in applied] == [("node.restart", {"node": "sc", "reset": "watchdog"})]
