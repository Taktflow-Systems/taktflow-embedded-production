# SPDX-License-Identifier: Apache-2.0
"""Engine "renode": the pure parts run everywhere; the emulated images need XIL_RENODE, XIL_IMAGES and a recorded run."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from xil import registry
from xil.contract import Binding, Engine, Event, Frame, NodeSpec, Probe, Stimulus, Unsupported
from xil.engine.renode import RenodeEngine, RenodeError
from xil.engine.renode.bus import CanBus, frame_us, on_grid
from xil.engine.renode.link import parse_frame, send_line
from xil.engine.renode.nodes import expand, plan

WORLD = Path(__file__).resolve().parents[1] / "profiles" / "zonal_vehicle" / "worlds" / "target-image.yaml"


# ---- bus model ----

def test_frame_time_is_that_of_the_lockstep_bus():
    assert frame_us(0x100, 8, 500_000) == 222  # 47 + 64 bits
    assert frame_us(0x100, 0, 500_000) == 94
    assert frame_us(0x18DA0000, 8, 500_000) == 262  # 20 bits more


def test_bus_arbitrates_by_identifier_and_keeps_the_bus_busy():
    bus = CanBus(500_000)
    bus.submit(1000, 0x300, b"\x01" * 8, "a")
    bus.submit(1000, 0x100, b"\x02" * 8, "b")
    assert bus.run(1221) == []
    assert [(f.t_us, f.id, f.src) for f in bus.run(2000)] == [(1222, 0x100, "b"), (1444, 0x300, "a")]


def test_bus_does_not_let_a_later_frame_win_an_earlier_start():
    bus = CanBus(500_000)
    bus.submit(0, 0x300, b"", "a")
    bus.submit(10, 0x100, b"", "b")
    assert [f.id for f in bus.run(1000)] == [0x300, 0x100]


def test_bus_result_does_not_depend_on_the_steps():
    whole, parts = CanBus(500_000), CanBus(500_000)
    for bus in (whole, parts):
        for i in range(5):
            bus.submit(i * 50, 0x200 - i, b"\x00" * 8, "a")
    stepped = [f for t in range(0, 3000, 100) for f in parts.run(t)]
    assert stepped == whole.run(2900)


# ---- protocol and options ----

def test_frame_lines():
    assert parse_frame("F cvc 1500 16 0A0B") == ("cvc", 1500, 16, b"\x0a\x0b")
    assert parse_frame("F cvc 1500 16 -") == ("cvc", 1500, 16, b"")
    assert send_line("fzc", 0x10, b"\x01\xff") == "S fzc 16 01FF"
    assert send_line("fzc", 0x10, b"") == "S fzc 16 -"


def test_expand_takes_environment_variables_and_names_the_missing_one(monkeypatch):
    monkeypatch.setenv("XIL_IMAGES", "/img")
    assert expand("{env:XIL_IMAGES}/cvc.elf") == "/img/cvc.elf"
    monkeypatch.delenv("XIL_IMAGES")
    with pytest.raises(ValueError, match="XIL_IMAGES"):
        expand("{env:XIL_IMAGES}/cvc.elf")


def _spec(name, binding=Binding.EMULATED, **options):
    return NodeSpec(name, binding, {"v": "can0"}, options)


@pytest.mark.parametrize("spec, text", [
    (_spec("a"), "image"),
    (_spec("a", image="x.elf", colour=1), "colour"),
    (_spec("a", Binding.SOFTWARE, image="x.elf"), "emulated"),
    (_spec("a", Binding.MODEL), "stand_in"),
    (_spec("a", Binding.MODEL, stand_in="magic"), "stand_in"),
])
def test_node_options_are_checked(spec, text):
    with pytest.raises(ValueError, match=text):
        plan([spec], Path("."))


def test_a_stand_in_needs_a_recorded_run():
    with pytest.raises(ValueError, match="standin_run"):
        RenodeEngine(standin_run="", link=FakeLink).start([_spec("sc", Binding.MODEL, stand_in="replay")], [], 1)


# ---- time bookkeeping, with a fake emulator ----

class FakeLink:
    """Node "a" sends identifier 0x10 every 1000 us, 300 us after the grid."""

    def __init__(self, *_args):
        self.now, self.runs, self.sent = 0, [], []

    def run(self, us):
        first, self.now = self.now, self.now + us
        self.runs.append(us)
        return [("a", t, 0x10, b"\x01") for t in range(300, self.now + 1, 1000) if first < t]

    def send(self, node, can_id, data):
        self.sent.append((self.now, node, can_id, data))

    def read(self, node, address, size):
        return bytes(size)

    def close(self):
        pass


def _engine(tmp_path, **options):
    image = tmp_path / "a.elf"
    image.write_bytes(_elf())
    engine = RenodeEngine(tmp_path, link=FakeLink, **options)
    engine.start([_spec("a", image=str(image), constants={"gone": 7}), _spec("b", image=str(image))],
                 [Probe("a", "gone", "u16", 2)], 1)
    return engine


def _elf():
    import struct
    return b"\x7fELF\x01\x01\x01" + bytes(9) + struct.pack("<HHIIIIIHHHHHH", 2, 40, 1, 0, 0, 52, 0, 52, 0, 0, 40, 0, 0)


def test_engine_is_an_engine_and_registered():
    assert isinstance(registry.create("engine", "renode"), Engine)
    assert "clock.virtual" in RenodeEngine.capabilities and Binding.EMULATED in RenodeEngine.virtual_bindings


def test_send_instants_go_up_to_a_grid_half_a_grant_off_the_ticks():
    assert [on_grid(t, 1000) for t in (0, 500, 501, 9936, 9987, 10040, 10500)] == [500, 500, 1500, 10500, 10500, 10500, 10500]


def test_grants_and_frames_lie_on_the_grid_and_arrive_after_their_bus_time(tmp_path):
    engine = _engine(tmp_path, grant_us=500)
    assert [i for i in engine.advance(700) if isinstance(i, Frame)] == []
    assert engine._link.runs == [250, 450]
    frames = engine.advance(2000)
    assert [(f.t_us, f.id, f.src, f.bus) for f in frames] == [(750 + 110, 0x10, "a", "can0"), (1860, 0x10, "a", "can0")]
    assert engine._link.runs == [250, 450, 50, 500, 500, 250]
    assert [(at, node) for at, node, *_ in engine._link.sent] == [(1250, "b"), (2000, "b")]
    engine.close()


def test_the_same_run_in_other_steps_gives_the_same_frames(tmp_path):
    one, other = _engine(tmp_path, grant_us=1000), _engine(tmp_path, grant_us=1000)
    stepped = [f for t in range(1000, 6000, 1000) for f in other.advance(t)]
    assert one.advance(5000) == stepped


def test_test_side_frames_and_probe_constants(tmp_path):
    engine = _engine(tmp_path)
    engine.send("can0", 0x600, b"\x01", to=("a",))
    assert engine._link.sent == [(0, "a", 0x600, b"\x01")]
    engine.send("can0", 0x7E0, b"\x02")
    frames = engine.advance(1000)
    assert ("test", 0x7E0) in [(f.src, f.id) for f in frames]
    assert engine.probe("a.gone") == (7.0, 7.0)
    with pytest.raises(Unsupported):
        engine.apply(Stimulus("node.kill", {"node": "a"}))
    with pytest.raises(Unsupported):
        engine.datagram("a", 1, b"")


def test_a_probe_the_image_does_not_have_is_an_error_unless_stated(tmp_path):
    image = tmp_path / "a.elf"
    image.write_bytes(_elf())
    with pytest.raises(ValueError, match="gone"):
        RenodeEngine(tmp_path, link=FakeLink).start([_spec("a", image=str(image))], [Probe("a", "gone")], 1)


# ---- the emulated images ----

def _missing() -> str:
    for name in ("XIL_RENODE", "XIL_IMAGES"):
        if not os.environ.get(name) or not Path(os.environ[name]).exists():
            return f"{name} is not set or does not exist"
    images = [Path(os.environ["XIL_IMAGES"]) / f"{n}.elf" for n in ("cvc", "fzc", "rzc")]
    return "" if all(p.is_file() for p in images) else "XIL_IMAGES has no cvc.elf, fzc.elf and rzc.elf"


emulator = pytest.mark.skipif(bool(_missing()), reason=_missing())


def _images(*names):
    engine = RenodeEngine()
    engine.start([_spec(n, image="{env:XIL_IMAGES}/%s.elf" % n) for n in names], [], 1)
    return engine


def _times(items, can_id):
    return [f.t_us for f in items if isinstance(f, Frame) and f.id == can_id]


@emulator
def test_cvc_passes_its_loopback_self_test_without_an_echo():
    engine = _images("cvc")
    try:
        items = engine.advance(2_000_000)
    finally:
        engine.close()
    assert _times(items, 0x7FF) == [], "the self test frame reached the bus"
    states = [f.data for f in items if isinstance(f, Frame) and f.id == 0x100]
    assert states and all(data[2] & 0x0F != 5 for data in states), "CVC went to SHUTDOWN: self test failed"


@emulator
def test_three_images_keep_their_heartbeat_periods_and_two_runs_are_equal():
    runs = []
    for _ in range(2):
        engine = _images("cvc", "fzc", "rzc")
        try:
            runs.append(engine.advance(3_000_000))
        finally:
            engine.close()
    assert runs[0] == runs[1]
    for can_id in (0x010, 0x011, 0x012):
        times = _times(runs[0], can_id)
        gaps = [b - a for a, b in zip(times, times[1:]) if a >= 1_000_000]
        assert gaps and all(abs(gap - 50_000) <= 5_000 for gap in gaps), (hex(can_id), sorted(set(gaps))[-3:])


@emulator
@pytest.mark.skipif(not os.environ.get("XIL_STANDIN_RUN"), reason="XIL_STANDIN_RUN names no recorded sil run")
def test_start_and_idle_runs_in_the_target_image_world():
    from xil.scenario import load
    from xil.world import World, load_manifest

    seen: list = []

    class Keep:
        def begin(self, info):
            seen.append(info)

        def feed(self, item, signals):
            seen.append(item)

        def end(self, result):
            pass

    scenario = load(WORLD.parent.parent / "scenarios" / "basic" / "start-and-idle.yaml")
    with World(load_manifest(WORLD), [Keep()]) as world:
        result = world.run(scenario)
    print(result.status.value, result.trace_hash, round(result.wall_s, 1))
    for verdict in result.verdicts:
        if verdict.status.value != "pass":
            print(verdict.oracle, verdict.status.value, verdict.t_us, verdict.message)
    said = {i.source for i in seen if isinstance(i, Event) and i.data.get("stand_in") == "replay"}
    assert said == {"sc", "bcm", "icu", "tcu"}
    assert result.simulated_us == 12_000_000 and result.trace_hash
    assert result.status.value != "not_applicable"
