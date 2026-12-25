# SPDX-License-Identifier: Apache-2.0
"""The wall-clock engine: on python-can's virtual bus everywhere, with the seven programs on Linux."""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

import can
import pytest

from xil import targets
from xil.contract import Binding, Engine, Event, Frame, NodeSpec, Probe, Stimulus, Unsupported
from xil.engine.realtime import RealtimeEngine, nodes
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
    assert [(f.id, f.src) for f in frames(made.advance(10_000))] == [(0x123, "test")]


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
    assert [(log.source, log.t_us) for log in logs] == [("engine", 1_000_000)]
    for kind, count in (("advance", 10), ("send", 20)):
        row = logs[0].data["timing"][kind]
        assert row["count"] >= count and 0 <= row["median_us"] <= row["p99_us"] <= row["max_us"]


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


def sensor_frames():
    import cantools

    database = cantools.database.load_file(DBC)
    fzc = {"SteerAngle_Raw": 8191, "BrakePos_ADC": 0, "BrakeCurrent_mA": 0}
    rzc = {"MotorCurrent_mA": 0, "MotorTemp_dC": 250, "BattVoltage_mV": 12600, "MotorSpeed_RPM": 0}
    out = []
    for can_id, prefix, values in ((0x600, "FZC_Virtual_Sensors_", fzc), (0x601, "RZC_Virtual_Sensors_", rzc)):
        message = database.get_message_by_frame_id(can_id)
        out.append((can_id, message.encode({prefix + key: value for key, value in values.items()})))
    return out


@wallclock
def test_the_seven_programs_reach_run_and_the_loss_of_fzc_is_seen():
    manifest = load_manifest(WORLDS / "sil-realtime.yaml")
    options = {**manifest.engine_options, "buses": {"can0": {"channel": _vcan()}}}
    sensors = sensor_frames()
    made = RealtimeEngine(manifest.folder, **options)
    try:
        made.start(manifest.nodes, [Probe("cvc", "current_state")], 1)
        for can_id, data in sensors:
            made.apply(stimulus("bus.inject", id=can_id, data=data.hex(), period_ms=10))
        now, state, reached = 0, None, None
        while now < 20_000_000 and (reached is None or now < reached + 2_000_000):
            now += 10_000
            for frame in frames(made.advance(now), 0x100):
                state = frame.data[2] & 0x0F
                reached = reached or (now if state == 1 else None)
        assert reached, f"RUN not reached, last state {state}"
        assert made.probe("cvc.current_state")[0] in (1.0, 2.0)
        made.apply(stimulus("node.kill", node="fzc"))
        stopped, after = now, []
        while now < stopped + 2_000_000:
            now += 10_000
            after += made.advance(now)
        assert states(after) == ["exited"]
        assert not [f for f in frames(after, 0x11) if f.t_us > stopped + 20_000]
        assert frames(after, 0x100)[-1].data[2] & 0x0F not in (1, 0)
        timing = made.timing()
        print(f"RUN after {reached / 1e6:.2f} s, state after the loss {frames(after, 0x100)[-1].data[2] & 0x0F},"
              f" jitter {timing['advance']} {timing['send']}")
    finally:
        made.close()
