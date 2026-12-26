# SPDX-License-Identifier: Apache-2.0
"""The wall-clock engine: on python-can's virtual bus everywhere, with the seven programs on Linux."""

from __future__ import annotations

import functools
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import can
import pytest

from xil import targets
from xil.contract import Binding, Engine, Event, Frame, NodeSpec, Probe, Status, Stimulus, Unsupported
from xil.engine.realtime import RealtimeEngine, nodes
from xil.tests.test_lockstep import Brake
from xil.world import load_manifest

REPO = Path(__file__).resolve().parents[2]
DBC = REPO / "gateway" / "taktflow_vehicle.dbc"
WORLDS = REPO / "xil" / "profiles" / "zonal_vehicle" / "worlds"
SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture
def channel():
    return f"xil-{uuid.uuid4().hex}"


@pytest.fixture
def engine(channel):
    made = []

    def make(**options):
        made.append(RealtimeEngine(interface="virtual", buses={"can0": {"channel": channel}}, **options))
        return made[-1]

    yield make
    for item in made:
        item.close()


@pytest.fixture
def peer(channel):
    bus = can.Bus(interface="virtual", channel=channel)
    yield bus
    bus.shutdown()


def software(name, command=SLEEPER):
    return NodeSpec(name, Binding.SOFTWARE, {"can": "can0"}, {"program": command})


def frames(items, can_id=None):
    return [item for item in items if isinstance(item, Frame) and can_id in (None, item.id)]


def states(items):
    return [item.data["state"] for item in items if isinstance(item, Event) and item.kind == "node"]


def stimulus(action, for_ms=0, **args):
    return Stimulus(action, args, for_ms)


def test_it_is_an_engine_on_the_wall_clock(engine):
    made = engine()
    assert isinstance(made, Engine)
    assert "clock.wall" in made.capabilities and "clock.virtual" not in made.capabilities


def test_advance_takes_wall_time_and_received_frames_are_stamped_and_named(engine, peer):
    made = engine(senders={0x10: "CVC"})
    began = time.monotonic()
    made.start([software("cvc")], [], 1)
    peer.send(can.Message(arbitration_id=0x10, data=b"\x01", is_extended_id=False))
    peer.send(can.Message(arbitration_id=0x99, data=b"\x02", is_extended_id=False))
    items = made.advance(200_000)
    assert 0.19 <= time.monotonic() - began < 2.0
    assert [(f.id, f.src, f.data, f.bus) for f in frames(items)] == [(0x10, "cvc", b"\x01", "can0"),
                                                                    (0x99, "", b"\x02", "can0")]
    assert all(0 <= item.t_us <= 200_000 for item in items)
    assert [item.t_us for item in items] == sorted(item.t_us for item in items)


def test_the_sender_map_can_come_from_a_dbc(engine, peer):
    made = engine(senders=str(DBC))
    made.start([software("fzc")], [], 1)
    peer.send(can.Message(arbitration_id=0x11, data=bytes(4), is_extended_id=False))
    assert [f.src for f in frames(made.advance(100_000))] == ["fzc"]


def test_send_reaches_the_bus_and_the_stream_whatever_to_says(engine, peer):
    made = engine()
    made.start([software("cvc")], [], 1)
    made.send("can0", 0x123, b"\x05", to=["cvc"])
    assert peer.recv(1.0).data == bytearray(b"\x05")
    # The window also holds the start of the program, which takes several milliseconds on Windows.
    assert [(f.id, f.src) for f in frames(made.advance(100_000))] == [(0x123, "test")]


def test_inject_repeats_for_its_time_and_flood_loads_the_bus(engine):
    made = engine()
    made.start([software("cvc")], [], 1)
    made.apply(stimulus("bus.inject", for_ms=100, id=0x200, data="0102", period_ms=10))
    with pytest.raises(ValueError, match="unknown argument 'rate'"):
        made.apply(stimulus("bus.flood", id=0, rate=1))
    made.apply(stimulus("bus.flood", for_ms=50, id=0))
    items = made.advance(250_000)
    assert 8 <= len(frames(items, 0x200)) <= 10
    assert len(frames(items, 0)) > 20
    assert max(f.t_us for f in frames(items)) < 150_000


def test_each_run_records_how_late_its_steps_and_frames_were(engine):
    made = engine()
    made.start([software("cvc")], [], 1)
    made.apply(stimulus("bus.inject", id=0x200, data="01", period_ms=50))
    items = []
    for until_us in range(100_000, 1_100_001, 100_000):
        items += made.advance(until_us)
    logs = [item for item in items if isinstance(item, Event) and item.kind == "log" and "timing" in item.data]
    assert {log.source for log in logs} == {"engine"} and logs[-1].t_us >= 1_000_000
    for kind, count in (("advance", 10), ("send", 20)):
        row = logs[-1].data["timing"][kind]
        assert row["count"] >= count and 0 <= row["median_us"] <= row["p99_us"] <= row["max_us"]


def _may_schedule_realtime() -> bool:
    if not hasattr(os, "sched_setscheduler"):
        return False
    probe = subprocess.run([sys.executable, "-c",
                            "import os; os.sched_setscheduler(0, os.SCHED_RR, os.sched_param(1))"],
                           capture_output=True)
    return probe.returncode == 0


@pytest.mark.skipif(not _may_schedule_realtime(), reason="real-time scheduling is not permitted here")
def test_a_priority_puts_the_engine_and_its_programs_on_real_time_scheduling_until_close(engine):
    before = os.sched_getscheduler(0)
    made = engine(priority=5)
    made.start([software("cvc")], [], 1)
    pid = made._programs["cvc"].pid
    assert os.sched_getscheduler(0) == os.SCHED_RR and os.sched_getscheduler(pid) == os.SCHED_RR
    assert os.sched_getparam(pid).sched_priority == 5 and made.timing()["priority"] == 5
    made.close()
    assert os.sched_getscheduler(0) == before


@pytest.mark.skipif(not _may_schedule_realtime(), reason="real-time scheduling is not permitted here")
@pytest.mark.parametrize("first, second", [(20, 0), (0, 20)])
def test_every_start_of_a_program_gets_the_priority_of_its_own_world(engine, monkeypatch, first, second):
    monkeypatch.setattr(nodes, "_SPAWNERS", {})  # the thread that starts programs is made by the first world here
    wanted = {0: (os.SCHED_OTHER, 0), 20: (os.SCHED_RR, 20)}

    def policy(made):
        pid = made._programs["cvc"].pid
        return os.sched_getscheduler(pid), os.sched_getparam(pid).sched_priority

    for priority in (first, second):
        made = engine(priority=priority)
        made.start([software("cvc")], [], 1)
        assert policy(made) == wanted[priority], f"first start in the world with priority {priority}"
        made.apply(stimulus("node.restart", node="cvc"))
        made.advance(200_000)
        assert policy(made) == wanted[priority], f"restart in the world with priority {priority}"
        assert made.timing()["priority"] == priority
        made.close()


def test_a_priority_that_is_not_given_is_logged_and_the_run_goes_on(engine, monkeypatch):
    def refuse(*_args):
        raise PermissionError("not permitted")

    monkeypatch.setattr(os, "sched_setscheduler", refuse, raising=False)
    made = engine(priority=5)
    made.start([software("cvc")], [], 1)
    items = made.advance(10_000)
    assert made.timing()["priority"] == 0
    assert any("priority" in item.data.get("warning", "") for item in items
               if isinstance(item, Event) and item.kind == "log")


class Recorder:
    def __init__(self):
        self.calls = []

    def drop(self, bus, can_id, for_us):
        self.calls.append(("drop", bus, can_id, for_us))

    def delay(self, bus, can_id, delay_us, for_us):
        self.calls.append(("delay", bus, can_id, delay_us, for_us))

    def corrupt(self, bus, can_id, byte, xor, for_us):
        self.calls.append(("corrupt", bus, can_id, byte, xor, for_us))


def test_line_faults_need_a_device_in_the_line(engine):
    bare = engine()
    for action in ("bus.drop", "bus.delay", "bus.corrupt"):
        assert action not in bare.capabilities
    with pytest.raises(Unsupported, match="bus.drop"):
        bare.apply(stimulus("bus.drop", id=1))
    device = Recorder()
    made = engine(inline=device)
    made.apply(stimulus("bus.drop", for_ms=5, id=1))
    made.apply(stimulus("bus.delay", id=2, ms=3))
    made.apply(stimulus("bus.corrupt", id=3, byte=1, xor=0x80))
    assert device.calls == [("drop", "can0", 1, 5000), ("delay", "can0", 2, 3000, 0),
                            ("corrupt", "can0", 3, 1, 0x80, 0)]
    with pytest.raises(Unsupported, match="sender"):
        made.apply(stimulus("bus.drop", id=1, src="cvc"))
    with pytest.raises(Unsupported):
        made.apply(stimulus("bus.replay", id=1))


def test_a_datagram_goes_to_this_host(engine):
    made = engine()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind(("127.0.0.1", 0))
        server.settimeout(2)
        made.datagram("cvc", server.getsockname()[1], b"\x34\x12")
        assert server.recv(8) == b"\x34\x12"


def test_programs_can_be_killed_restarted_and_are_ended_by_close(engine):
    made = engine()
    made.start([software("a"), software("b")], [], 1)
    assert {"node.kill", "node.restart"} <= made.capabilities
    first = made._programs["a"].process
    made.apply(stimulus("node.kill", for_ms=50, node="a"))
    assert first.poll() is not None
    items = made.advance(150_000)
    assert states(items) == ["exited", "started"]
    second = made._programs["a"].process
    assert second.pid != first.pid and second.poll() is None
    made.apply(stimulus("node.restart", node="a", off_ms=20))
    assert second.poll() is not None
    assert states(made.advance(250_000)) == ["exited", "started"]
    third = made._programs["a"].process
    other = made._programs["b"].process
    made.close()
    assert third.poll() is not None and other.poll() is not None


SAYS_ITS_CAUSE = [sys.executable, "-c", "import os, time\n"
                  "with open('causes', 'a') as f:\n    print(os.environ.get('STUB_CAUSE', '-'), file=f)\n"
                  "time.sleep(60)"]


def causes(made, count, until_us):
    """The reset cause each start of node a saw, once there are `count` of them."""
    path = made._programs["a"].folder / "causes"
    deadline = time.monotonic() + 10
    made.advance(until_us)
    while time.monotonic() < deadline:
        said = path.read_text().split() if path.exists() else []
        if len(said) >= count:
            return said
        time.sleep(0.01)
    raise AssertionError(f"node a did not start {count} times")


def test_a_restart_with_a_reset_cause_means_what_it_means_in_the_lockstep_engine(engine):
    made = engine()
    spec = software("a", SAYS_ITS_CAUSE)
    made.start([NodeSpec("a", spec.binding, spec.buses,
                         {**spec.options, "restart_env": {"watchdog": {"STUB_CAUSE": "watchdog"}}})], [], 1)
    assert causes(made, 1, 10_000) == ["-"]
    made.apply(stimulus("node.restart", node="a", reset="watchdog"))
    assert causes(made, 2, 20_000) == ["-", "watchdog"]
    made.apply(stimulus("node.restart", node="a"))  # without a cause it is a power cycle again
    assert causes(made, 3, 30_000)[2] == "-"
    made.apply(stimulus("node.restart", node="a", reset="watchdog", off_ms=20))
    assert causes(made, 4, 100_000)[3] == "watchdog"
    made.apply(stimulus("node.kill", for_ms=20, node="a"))  # and so is a kill
    assert causes(made, 5, 200_000)[4] == "-"


def test_an_unknown_reset_cause_is_refused_and_the_node_keeps_running(engine):
    made = engine()
    made.start([software("a")], [], 1)
    running = made._programs["a"].process
    with pytest.raises(ValueError, match="'reset'.*'brownout'"):
        made.apply(stimulus("node.restart", node="a", reset="brownout"))
    assert running.poll() is None


@pytest.mark.skipif(not nodes.CAN_FREEZE, reason="this host has no SIGSTOP")
def test_a_frozen_program_resumes_after_its_time(engine):
    made = engine()
    made.start([software("a")], [], 1)
    made.apply(stimulus("node.freeze", for_ms=50, node="a"))
    assert states(made.advance(150_000)) == ["frozen", "resumed"]


def test_a_program_that_ends_by_itself_is_reported(engine):
    made = engine()
    made.start([software("a", [sys.executable, "-c", "raise SystemExit(3)"])], [], 1)
    items = []
    for until_us in range(100_000, 3_000_001, 100_000):
        items += made.advance(until_us)
        if states(items):
            break
    assert [(e.source, e.data["code"]) for e in items if isinstance(e, Event) and e.kind == "node"] == [("a", 3)]


def test_a_node_that_is_no_process_refuses_node_faults(engine):
    made = engine()
    made.start([NodeSpec("x", Binding.EMULATED, {"can": "can0"}, {"external": True})], [], 1)
    assert "node.kill" not in made.capabilities
    with pytest.raises(Unsupported):
        made.apply(stimulus("node.kill", node="x"))


def test_a_model_node_and_an_unknown_probe_are_refused(engine):
    with pytest.raises(ValueError, match="simulated time"):
        engine().start([NodeSpec("m", Binding.MODEL)], [], 1)
    made = engine()
    made.start([software("a")], [], 1)
    with pytest.raises(Unsupported, match="a.speed"):
        made.probe("a.speed")


def board_node():
    return NodeSpec("cvc", Binding.REAL, {"can": "can0"}, {"board": "cvc-g474", "elf": "", "probe_via": None})


def test_a_silent_board_stops_the_start(engine):
    spec = NodeSpec("cvc", Binding.REAL, {"can": "can0"},
                    {"board": "cvc-g474", "heartbeat": {"id": 0x10, "timeout_ms": 100}})
    with pytest.raises(RuntimeError, match="0x010"):
        engine().start([spec], [], 1)


def test_a_board_with_a_heartbeat_can_be_reset_but_not_stopped(engine, peer, monkeypatch):
    done = []
    monkeypatch.setattr(targets, "reset", lambda name, local=None: done.append(name))
    stop = threading.Event()

    def beat():
        while not stop.wait(0.01):
            peer.send(can.Message(arbitration_id=0x10, data=bytes(4), is_extended_id=False))

    thread = threading.Thread(target=beat)
    thread.start()
    try:
        made = engine()
        made.start([board_node()], [], 1)
        assert "node.restart" in made.capabilities and "node.kill" not in made.capabilities
        made.apply(stimulus("node.restart", node="cvc"))
        assert done == ["cvc-g474"]
        with pytest.raises(Unsupported):  # a board takes no reset cause, and is not reset without it
            made.apply(stimulus("node.restart", node="cvc", reset="watchdog"))
        assert done == ["cvc-g474"]
    finally:
        stop.set()
        thread.join()


@pytest.mark.parametrize("name, real", [("sil-realtime", set()), ("bench-mixed", {"cvc", "fzc", "rzc"}),
                                        ("bench", {"cvc", "fzc", "rzc", "sc"})])
def test_the_wall_clock_worlds_name_their_bindings(name, real):
    manifest = load_manifest(WORLDS / f"{name}.yaml")
    assert manifest.engine == "realtime" and len(manifest.nodes) == 7
    assert {node.name for node in manifest.nodes if node.binding is Binding.REAL} == real
    assert all(node.binding is Binding.SOFTWARE for node in manifest.nodes if node.name not in real)


def _vcan() -> str:
    return os.environ.get("XIL_VCAN", "vcan0")


def _missing() -> str:
    if not sys.platform.startswith("linux"):
        return "needs Linux"
    if not Path(f"/sys/class/net/{_vcan()}").exists():
        return f"no interface {_vcan()} (set XIL_VCAN)"
    manifest = load_manifest(WORLDS / "sil-realtime.yaml")
    for node in manifest.nodes:
        try:
            nodes.find_program(node.options["program"], manifest.folder)
        except FileNotFoundError as exc:
            return str(exc)
    return ""


wallclock = pytest.mark.skipif(bool(_missing()), reason=f"wallclock: {_missing()}")


@functools.cache
def _database():
    import cantools

    return cantools.database.load_file(DBC)


def sensor_frames(lidar_cm=1000, brake_adc=0):
    database = _database()
    fzc = {"SteerAngle_Raw": 8191, "BrakePos_ADC": brake_adc, "BrakeCurrent_mA": 0, "LidarDistance_cm": lidar_cm}
    rzc = {"MotorCurrent_mA": 0, "MotorTemp_dC": 250, "BattVoltage_mV": 12600, "MotorSpeed_RPM": 0}
    out = []
    for can_id, prefix, values in ((0x600, "FZC_Virtual_Sensors_", fzc), (0x601, "RZC_Virtual_Sensors_", rzc)):
        message = database.get_message_by_frame_id(can_id)
        out.append((can_id, message.encode({prefix + key: value for key, value in values.items()})))
    return out


@wallclock
def test_the_seven_programs_reach_run_and_the_loss_of_fzc_is_seen():
    """A run the engine itself calls disturbed is not judged, here as everywhere; a calm one has to pass."""
    for _ in range(3):
        reasons = _seven_programs()
        if not reasons:
            return
    pytest.skip(f"the host was too busy three times: {reasons}")


def _seven_programs():
    """Returns why the run cannot be judged, empty when it passed."""
    manifest = load_manifest(WORLDS / "sil-realtime.yaml")
    options = {**manifest.engine_options, "buses": {"can0": {"channel": _vcan()}}}
    made = RealtimeEngine(manifest.folder, **options)
    try:
        made.start(manifest.nodes, [Probe("cvc", "current_state")], 1)
        now, state, reached, brake = 10_000, None, None, Brake()
        made.advance(now)
        while now < 20_000_000 and (reached is None or now < reached + 2_000_000):
            now += 10_000
            new = made.advance(now)
            # The brake follows its command (SD-41). A lidar that says the same 50 times is a stuck one (SSR-FZC-013),
            # so its value stays for 30 ms: a late host that sends two frames together still shows both values.
            for can_id, data in sensor_frames(1000 + now // 30_000 % 2 * 2, brake.follow(new)):
                made.send("can0", can_id, data)
            for frame in frames(new, 0x100):
                state = frame.data[2] & 0x0F
                reached = reached or (now if state == 1 else None)
        assert reached, f"RUN not reached, last state {state}"
        assert made.probe("cvc.current_state")[0] in (1.0, 2.0)
        made.apply(stimulus("node.kill", node="fzc"))
        stopped, after = now, []
        while now < stopped + 2_000_000:
            now += 10_000
            after += made.advance(now)
            for can_id, data in sensor_frames(1000 + now // 30_000 % 2 * 2):
                made.send("can0", can_id, data)
        assert states(after) == ["exited"]
        assert not [f for f in frames(after, 0x11) if f.t_us > stopped + 20_000]
        assert frames(after, 0x100)[-1].data[2] & 0x0F not in (1, 0)
        timing = made.timing()
        print(f"RUN after {reached / 1e6:.2f} s, state after the loss {frames(after, 0x100)[-1].data[2] & 0x0F},"
              f" jitter {timing['advance']} {timing['send']}")
        return []
    except AssertionError:
        if not made.disturbed():
            raise
        return made.disturbed()
    finally:
        made.close()


# ---- review findings R1 and R5 ----

# Owns an engine with one program, says the program's pid and then only waits to be ended from outside.
OWNER = r"""
import sys, threading, time
from xil.contract import Binding, NodeSpec
from xil.engine.realtime import RealtimeEngine

engine = RealtimeEngine(interface="virtual", buses={"can0": {"channel": sys.argv[1]}})
spec = NodeSpec("a", Binding[sys.argv[2]], {"can": "can0"},
                {"program" if sys.argv[2] == "SOFTWARE" else "command": [sys.executable, "-c", "import time; time.sleep(60)"]})
starter = threading.Thread(target=engine.start, args=([spec], [], 1))
starter.start()
starter.join()
time.sleep(0.5)
print(engine._programs["a"].pid, engine._programs["a"].exit_code(), flush=True)
time.sleep(60)
"""


def alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(handle, 0) == 0x102
        finally:
            kernel.CloseHandle(handle)
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] not in "ZX"
    except OSError:
        return False


@pytest.mark.skipif(not (os.name == "nt" or sys.platform.startswith("linux")), reason="Linux and Windows only")
@pytest.mark.parametrize("binding", ["SOFTWARE", "EMULATED"])
@pytest.mark.parametrize("how", ["terminate", "kill"])
def test_a_program_never_survives_the_process_that_owns_the_engine(channel, binding, how):
    owner = subprocess.Popen([sys.executable, "-c", OWNER, channel, binding], cwd=REPO, stdout=subprocess.PIPE,
                             text=True)
    watchdog = threading.Timer(30, owner.kill)
    watchdog.start()
    pid = None
    try:
        words = owner.stdout.readline().split()
        pid, code = int(words[0]), words[1]
        # The thread that started it has ended: that alone must not end the program.
        assert code == "None" and alive(pid)
        getattr(owner, how)()
        owner.wait(timeout=10)
        end = time.monotonic() + 5
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.02)
        assert not alive(pid)
    finally:
        watchdog.cancel()
        owner.kill()
        owner.wait(timeout=10)
        if pid and alive(pid):
            os.kill(pid, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)


def timings(items):
    return [item.data["timing"] for item in items
            if isinstance(item, Event) and item.kind == "log" and "timing" in item.data]


def test_a_run_shorter_than_a_second_has_its_timing_up_to_its_last_tenth(engine):
    made = engine()
    made.start([software("cvc")], [], 1)
    items = []
    for until_us in range(10_000, 350_001, 10_000):
        items += made.advance(until_us)
    rows = timings(items)
    assert rows and rows[-1]["advance"]["count"] >= 25  # 350 ms in steps of 10, less the last 100 ms at most


def test_a_disturbed_run_is_marked_and_has_a_verdict(engine):
    made = engine(late_limit_us=5_000)
    made.start([software("cvc")], [], 1)
    items = made.advance(20_000)
    assert timings(items)[-1]["disturbed"] == [] and made.verdicts(20_000) == []
    time.sleep(0.2)
    items = []
    for until_us in range(30_000, 130_001, 10_000):
        items += made.advance(until_us)
    assert any("late" in reason for reason in timings(items)[-1]["disturbed"])
    [verdict] = made.verdicts(130_000)
    assert verdict.status is Status.INCONCLUSIVE and verdict.signature == "timing:disturbed"


def test_the_closing_summary_holds_every_step_of_the_run(engine):
    made = engine()
    made.start([software("a")], [], 1)
    for until_us in (10_000, 20_000, 30_000):
        made.advance(until_us)
    [last] = made.closing_events()
    assert last.data["timing"]["advance"]["count"] == 3 and last.t_us == 30_000


STARTS_A_CHILD = [sys.executable, "-c", "import subprocess, sys, time\n"
                  "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                  "print(child.pid, file=open('child', 'w'))\ntime.sleep(60)"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="process groups: Linux")
def test_a_killed_node_takes_the_processes_it_started_along(engine):
    made = engine()
    made.start([software("a", STARTS_A_CHILD)], [], 1)
    path = made._programs["a"].folder / "child"
    deadline = time.monotonic() + 10
    while not (path.exists() and path.read_text().split()) and time.monotonic() < deadline:
        time.sleep(0.01)
    child = int(path.read_text())
    assert alive(child)
    made.apply(stimulus("node.kill", node="a"))
    while alive(child) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not alive(child)


@pytest.mark.parametrize("step", [1.29, -1.29])
def test_a_step_of_the_wall_clock_does_not_move_a_frame_in_time(step):
    from xil.engine.realtime.bus import StampAge

    clock = {"steady": 100.0, "wall": 5000.0}

    def later(seconds):
        clock["steady"] += seconds
        clock["wall"] += seconds

    age = StampAge(lambda: clock["wall"], lambda: clock["steady"])
    stamp = clock["wall"]
    later(0.003)
    assert age(stamp) == pytest.approx(0.003)
    stamp = clock["wall"]
    later(0.001)
    clock["wall"] += step  # set between the stamp and the reading
    assert age(stamp) == pytest.approx(0.001)
    stamp = clock["wall"]
    later(0.002)
    assert age(stamp) == pytest.approx(0.002)  # stamped on the new clock
    assert age(17.0) == 0.0  # a device that counts from power-on
    later(1.5)
    stamp = clock["wall"]
    later(2.0)  # long after the step only one clock is left, also for a frame that waited
    assert age(stamp) == pytest.approx(2.0)
