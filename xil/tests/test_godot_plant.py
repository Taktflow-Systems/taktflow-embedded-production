# SPDX-License-Identifier: Apache-2.0
"""GodotPlant: the lockstep protocol against a fake simulator (runs everywhere) and against a real headless Godot."""

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from xil import registry
from xil.contract import Plant, Stimulus, Unsupported
from xil.plant import godot as link
from xil.plant.godot import PROTOCOL, GodotPlant, PlantLinkError
from xil.profiles.zonal_vehicle.godot import GodotVehicle

VEHICLE = "xil.profiles.zonal_vehicle.godot:GodotVehicle"

HELLO = {"type": "hello", "protocol": PROTOCOL, "physics_ticks_per_second": 100, "car": 0, "seed": 5,
         "traffic": False}


class Model:
    """The smallest drive model: one actuator becomes a force, one body value becomes a sensor."""

    capabilities = frozenset({"env.test"})
    period_us = 10_000
    mass_kg = 1000.0
    range_m = 12.0

    def reset(self, seed):
        self.speed, self.extra = 0.0, {}

    def command(self, t_us, actuators):
        out = {"drive_force_n": 10.0 * actuators.get("motor_duty", 0.0), "brake_force_n": 0.0,
               "resist_force_n": 0.0, "steer_deg": 0.0, **self.extra}
        self.extra = {}
        return out

    def observe(self, t_us, body, truth):
        self.speed = body["speed_mps"]
        return {"speed_mps": self.speed}

    def truth(self):
        return {"speed_mps": self.speed}

    def apply(self, stimulus):
        if stimulus.action != "env.test":
            raise Unsupported(stimulus.action)
        self.extra = {"obstacle": {"distance_m": 3.0}}


def answer(step, speed, ticks):
    return {"type": "state", "seq": step["seq"], "t_us": step["t_us"], "physics_steps": ticks,
            "sensors": {"speed_mps": speed}, "truth": {"speed_mps": speed, "x": 1.0}}


class FakeGodot(threading.Thread):
    """Connects like the simulator and answers each step through `reply(step, ticks)`; None closes."""

    def __init__(self, port, hello=None, reply=None, host="127.0.0.1"):
        super().__init__(daemon=True)
        self.port, self.hello, self.host = port, hello or HELLO, host
        self.reply = reply or (lambda step, ticks: answer(step, ticks * 0.5, ticks))
        self.received: list[dict] = []
        self.start()

    def run(self):
        with socket.create_connection((self.host, self.port), timeout=10) as link, link.makefile("rwb") as stream:
            self._send(stream, self.hello)
            welcome = self._read(stream)
            if welcome is None or welcome["type"] != "welcome":
                return
            self._send(stream, {"type": "ready", "physics_steps": 0})
            ticks = 0
            while (message := self._read(stream)) and message["type"] == "step":
                ticks += 1
                reply = self.reply(message, ticks)
                if reply is None:
                    return
                self._send(stream, reply)

    def _send(self, stream, message):
        stream.write((json.dumps(message) + "\n").encode())
        stream.flush()

    def _read(self, stream):
        try:
            line = stream.readline()
        except OSError:
            return None
        if not line:
            return None
        self.received.append(json.loads(line))
        return self.received[-1]


@pytest.fixture
def linked():
    """Makes a plant whose simulator is a FakeGodot; closes everything afterwards."""
    made = []

    def make(timeout_s=2.0, **fake):
        clients = []
        plant = GodotPlant(model=Model(), start=False, timeout_s=timeout_s, connect_timeout_s=10.0,
                           announce=lambda text: clients.append(FakeGodot(plant.port, **fake)))
        made.append(plant)
        plant.reset(5)
        return plant, clients[0]

    yield make
    for plant in made:
        plant.close()


def test_it_is_a_plant_with_the_names_of_its_model(linked):
    plant, _ = linked()
    assert isinstance(plant, Plant) and plant.period_us == 10_000 and plant.capabilities == {"env.test"}


def test_each_step_sends_the_next_number_and_returns_the_answer_to_it(linked):
    plant, fake = linked()
    values = [plant.step(index * 10_000, {"motor_duty": 1.0})["speed_mps"] for index in range(3)]
    assert values == [0.5, 1.0, 1.5]
    steps = [message for message in fake.received if message["type"] == "step"]
    assert [step["seq"] for step in steps] == [1, 2, 3]
    assert [step["t_us"] for step in steps] == [0, 10_000, 20_000]
    assert steps[0]["actuators"]["drive_force_n"] == 10.0
    assert plant.truth()["x"] == 1.0 and plant.truth()["speed_mps"] == 1.5


def test_an_obstacle_of_the_model_travels_once_beside_the_actuators(linked):
    plant, fake = linked()
    plant.apply(Stimulus("env.test"))
    plant.step(0, {})
    plant.step(10_000, {})
    steps = [message for message in fake.received if message["type"] == "step"]
    assert steps[0]["obstacle"] == {"distance_m": 3.0} and "obstacle" not in steps[1]
    assert "obstacle" not in steps[0]["actuators"]


@pytest.mark.parametrize("reply, pattern", [
    (lambda step, ticks: {**answer(step, 0.0, ticks), "seq": step["seq"] + 1}, "sequence"),
    (lambda step, ticks: {**answer(step, 0.0, ticks), "seq": step["seq"] - 1}, "sequence"),
    (lambda step, ticks: {key: value for key, value in answer(step, 0.0, ticks).items() if key != "seq"}, "sequence"),
    (lambda step, ticks: answer(step, 0.0, 2 * ticks), "physics tick"),
    (lambda step, ticks: {"type": "error", "reason": "scene broke"}, "scene broke"),
    (lambda step, ticks: None, "closed"),
])
def test_a_wrong_answer_ends_the_run_by_name(linked, reply, pattern):
    plant, _ = linked(reply=reply)
    with pytest.raises(PlantLinkError, match=pattern):
        plant.step(0, {})
        plant.step(10_000, {})
    with pytest.raises(PlantLinkError, match="not connected"):
        plant.step(20_000, {})


def test_a_late_answer_is_an_error_and_not_an_old_value(linked):
    silent = threading.Event()

    def reply(step, ticks):
        if ticks == 2:
            silent.wait(5)
        return answer(step, 1.0, ticks)

    plant, _ = linked(timeout_s=0.3, reply=reply)
    plant.step(0, {})
    with pytest.raises(PlantLinkError, match="no answer within 0.3 s"):
        plant.step(10_000, {})
    silent.set()


@pytest.mark.parametrize("change, pattern", [
    ({"protocol": "xil.plant/2"}, "xil.plant/2"),
    ({"physics_ticks_per_second": 60}, "ticks per second"),
    ({"seed": 6}, "seed"),
    ({"car": 1}, "car"),
    ({"traffic": True}, "traffic"),
    ({"type": "state"}, "hello"),
])
def test_a_simulator_that_does_not_match_is_refused(linked, change, pattern):
    with pytest.raises(PlantLinkError, match=pattern):
        linked(hello={**HELLO, **change})


def test_no_simulator_at_all_is_an_error_after_the_deadline():
    said = []
    plant = GodotPlant(model=Model(), start=False, connect_timeout_s=0.2, announce=said.append)
    with pytest.raises(PlantLinkError, match="no simulator connected"):
        plant.reset(5)
    assert "--xil=127.0.0.1:" in said[0] and "--seed=5" in said[0]


def test_a_fixed_port_serves_the_next_run_at_once():
    clients = []
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    plant = GodotPlant(model=Model(), start=False, port=port, timeout_s=2.0, connect_timeout_s=10.0,
                       announce=lambda text: clients.append(FakeGodot(port)))
    try:
        for _ in range(2):
            plant.reset(5)
            assert plant.step(0, {})["speed_mps"] == 0.5
    finally:
        plant.close()


def test_a_step_before_reset_and_a_stimulus_the_model_refuses():
    plant = GodotPlant(model=Model(), start=False)
    with pytest.raises(PlantLinkError, match="not connected"):
        plant.step(0, {})
    with pytest.raises(Unsupported):
        plant.apply(Stimulus("plant.unknown"))


def test_starting_needs_a_program(monkeypatch):
    monkeypatch.delenv("XIL_GODOT", raising=False)
    with pytest.raises(PlantLinkError, match="XIL_GODOT"):
        GodotPlant(model=Model()).reset(1)


def test_the_plant_knows_no_vehicle_and_needs_a_model():
    assert "profiles" not in Path(link.__file__).read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="model"):
        registry.create("plant", "godot")
    plant = registry.create("plant", "godot", model=VEHICLE)
    assert plant.period_us == 10_000 and "env.obstacle" in plant.capabilities


def test_the_vehicle_model_turns_actuators_into_forces_and_body_state_into_sensors():
    model = GodotVehicle()
    model.reset(3)
    model.apply(Stimulus("env.obstacle", {"distance_m": 8.0}))
    out = model.command(0, DRIVE)
    assert out["drive_force_n"] > 0 and out["brake_force_n"] == 0 and out["obstacle"] == {"distance_m": 8.0}
    sensors = model.observe(0, {"speed_mps": 1.0, "obstacle_m": 7.5}, {"position_m": 0.5})
    assert sensors["motor_rpm"] > 1000 and model.truth()["obstacle_m"] == 7.5 and model.truth()["position_m"] == 0.5
    model.apply(Stimulus("plant.stall"))
    out = model.command(10_000, DRIVE)
    assert out["drive_force_n"] == 0 and out["brake_force_n"] == pytest.approx(4.0 * model.mass_kg * 9.81)
    assert "obstacle" not in out


# ---- the platform in WSL, the simulator a Windows program ----


class Ended:
    """A started program that has already ended, or one that runs on."""

    def __init__(self, code):
        self.returncode = code

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass


@pytest.fixture
def wsl(monkeypatch):
    monkeypatch.setattr(link, "_in_wsl", lambda: True)
    monkeypatch.setattr(link, "_wslpath", lambda flag, path: f"{flag}({path})")
    monkeypatch.setattr(link, "_own_address", lambda: "127.0.0.2")
    monkeypatch.delenv("XIL_GODOT_PROJECT", raising=False)


@pytest.mark.parametrize("program, started", [
    ("C:/tools/godot_console.exe", "-u(C:/tools/godot_console.exe)"),
    ("/mnt/c/tools/godot_console.exe", "/mnt/c/tools/godot_console.exe"),
])
def test_in_wsl_the_windows_program_gets_windows_paths(wsl, program, started):
    plant = GodotPlant(model=Model(), command=[program], project="/mnt/h/sim/godot")
    line = plant.line(1234, 5, "127.0.0.1")
    assert line[0] == started and line[1] == "--headless"
    assert line[line.index("--path") + 1] == f"-w({Path('/mnt/h/sim/godot')})" and "--xil=127.0.0.1:1234" in line


def test_in_wsl_a_windows_project_path_is_passed_as_it_is(wsl, tmp_path):
    plant = GodotPlant(folder=tmp_path, model=Model(), command=["g.exe"], project="H:/sim/godot")
    line = plant.line(1234, 5, "127.0.0.1")
    assert line[line.index("--path") + 1] == "H:/sim/godot"


def test_in_wsl_a_linux_program_gets_linux_paths(wsl):
    plant = GodotPlant(model=Model(), command=["/usr/bin/godot"], project="/opt/sim/godot")
    line = plant.line(1234, 5, "127.0.0.1")
    assert line[0] == "/usr/bin/godot" and line[line.index("--path") + 1] == str(Path("/opt/sim/godot"))


def test_in_wsl_the_address_that_answers_is_found_and_kept(wsl, monkeypatch):
    tried, clients = [], []

    def launch(self, line):
        address = next(part for part in line if part.startswith("--xil=")).partition("=")[2]
        host, _, port = address.rpartition(":")
        tried.append(host)
        self._process = Ended(1 if host == "127.0.0.1" else None)
        if host != "127.0.0.1":
            clients.append(FakeGodot(int(port), host=host))

    monkeypatch.setattr(GodotPlant, "_launch", launch)
    plant = GodotPlant(model=Model(), command=["g.exe"], project="/mnt/h/sim", timeout_s=2.0, connect_timeout_s=5.0)
    try:
        for _ in range(2):
            plant.reset(5)
            assert plant.step(0, {})["speed_mps"] == 0.5
    finally:
        plant.close()
    assert tried == ["127.0.0.1", "127.0.0.2", "127.0.0.2"]


def test_a_program_that_ends_before_it_connects_is_named_at_once():
    plant = GodotPlant(model=Model(), command=[sys.executable, "-c", "raise SystemExit(7)"], project="x")
    plant.arguments = lambda *args: []
    started = time.perf_counter()
    with pytest.raises(PlantLinkError, match="ended with code 7 before it connected"):
        plant.reset(1)
    assert time.perf_counter() - started < 20


# ---- a real headless Godot: XIL_GODOT names the console program, XIL_GODOT_PROJECT the folder godot/ ----

real = pytest.mark.skipif(not (os.environ.get("XIL_GODOT") and os.environ.get("XIL_GODOT_PROJECT")),
                          reason="set XIL_GODOT and XIL_GODOT_PROJECT to run against a headless Godot")
DRIVE = {"motor_duty_pct": 60.0, "motor_direction": 1.0, "motor_enabled": 1.0, "relay_closed": 1.0}
IDLE = {**DRIVE, "motor_duty_pct": 0.0}
BRAKE = {**IDLE, "brake_cmd_pct": 100.0}
RELAY_OPEN = {**DRIVE, "relay_closed": 0.0}
LEGS = (("accelerate", 400, DRIVE), ("coast", 200, IDLE), ("brake", 100, BRAKE), ("relay_open", 200, RELAY_OPEN))


def drive(plant, legs=LEGS, seed=3):
    """Sensor and truth values of every step, and the truth at the end of each leg."""
    plant.reset(seed)
    trace, ends = [], {}
    for name, steps, actuators in legs:
        for _ in range(steps):
            trace.append((dict(plant.step(len(trace) * plant.period_us, actuators)), dict(plant.truth())))
        ends[name] = trace[-1][1]
    return trace, ends


@pytest.fixture
def godot():
    plant = GodotPlant(model=VEHICLE)
    yield plant
    plant.close()


@real
def test_the_car_accelerates_coasts_brakes_and_loses_drive_with_the_relay(godot):
    started = time.perf_counter()
    trace, ends = drive(godot)
    ratio = len(trace) * godot.period_us / 1e6 / (time.perf_counter() - started)
    print(f"\n{ratio:.1f} simulated seconds per second, start included")
    top = ends["accelerate"]["speed_mps"]
    assert top > 1.5 and trace[150][0]["motor_current_ma"] > 14000
    assert 0.5 * top < ends["coast"]["speed_mps"] < top
    assert ends["brake"]["speed_mps"] == pytest.approx(0.0, abs=0.01)
    assert ends["relay_open"]["speed_mps"] == pytest.approx(0.0, abs=0.01) and ends["relay_open"]["drive_torque_nm"] == 0
    assert ends["relay_open"]["position_m"] == pytest.approx(ends["brake"]["position_m"], abs=0.01)
    assert godot.hello["protocol"] == PROTOCOL


@real
def test_the_body_moves_as_the_python_plant_computes_it(godot):
    from xil.profiles.zonal_vehicle.plant import VehiclePlant

    ours, python = drive(godot)[1], drive(VehiclePlant())[1]
    for leg in ("accelerate", "coast"):
        assert ours[leg]["speed_mps"] == pytest.approx(python[leg]["speed_mps"], abs=0.02)
        assert ours[leg]["position_m"] == pytest.approx(python[leg]["position_m"], abs=0.05)


@real
@pytest.mark.parametrize("traffic", [False, True])
def test_two_runs_with_equal_inputs_give_equal_values(traffic):
    plant = GodotPlant(model=VEHICLE, traffic=traffic)
    try:
        first, second = drive(plant)[0], drive(plant)[0]
    finally:
        plant.close()
    assert first == second


@real
def test_the_ray_cast_sees_a_placed_obstacle_and_steering_turns_the_car(godot):
    godot.reset(3)
    godot.apply(Stimulus("env.obstacle", {"distance_m": 8.0}))
    godot.step(0, {})
    assert godot.truth()["obstacle_m"] == pytest.approx(8.0, abs=0.05)
    for index in range(1, 250):
        godot.step(index * 10_000, {**DRIVE, "steer_cmd_deg": 10.0 if index > 150 else 0.0})
        if index == 150:
            assert godot.truth()["obstacle_m"] == pytest.approx(8.0 - godot.truth()["position_m"], abs=0.05)
    assert godot.truth()["yaw"] > 0.05 and godot.truth()["steer_deg"] == pytest.approx(10.0)


@real
@pytest.mark.parametrize("distance_m, duty", [(0.6, 60.0), (0.6, 100.0), (3.0, 100.0)])
def test_a_car_driven_into_the_block_never_reads_clear(godot, distance_m, duty):
    """The ray starts on the front face of the car: at the impact that point is in or on the block."""
    godot.reset(3)
    godot.apply(Stimulus("env.obstacle", {"distance_m": distance_m}))
    seen = []
    for index in range(500):
        godot.step(index * 10_000, {**DRIVE, "motor_duty_pct": duty})
        seen.append(godot.truth()["obstacle_m"])
    touched = next(index for index, value in enumerate(seen) if value < 0.1)
    assert max(seen[touched:]) < 0.3, f"at step {touched} and after: {[v for v in seen[touched:] if v >= 0.3][:5]}"


@real
def test_the_simulator_refuses_a_step_out_of_order(godot):
    godot.reset(3)
    godot.step(0, {})
    godot._seq += 1
    with pytest.raises(PlantLinkError, match="expected step 2, got 3"):
        godot.step(10_000, {})
