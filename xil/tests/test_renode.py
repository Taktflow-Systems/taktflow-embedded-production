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
    assert [(at, node) for at, node, *_ in engine._link.sent] == [(1250, "b")]  # 2000 is not a grid instant
    engine.advance(2250)
    assert [(at, node) for at, node, *_ in engine._link.sent] == [(1250, "b"), (2250, "b")]
    engine.close()


def test_frames_reach_an_image_at_grid_instants_wherever_the_harness_stops(tmp_path):
    whole, broken = _engine(tmp_path, grant_us=1000), _engine(tmp_path, grant_us=1000)
    whole.advance(6500)
    for t in (700, 1000, 1800, 2000, 3700, 5000, 6500):
        broken.advance(t)
    assert broken._link.sent == whole._link.sent
    assert {at % 1000 for at, *_ in whole._link.sent} == {500}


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
    assert ("test", 0x7E0) in [(f.src, f.id) for f in frames if isinstance(f, Frame)]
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


# ---- findings of docs/platform/reviews/second-pass.md ----

def test_the_engine_says_that_its_runs_are_not_reproducible():
    assert RenodeEngine.reproducible is False


def _recorded(store, simulated_us=2000):
    """A stored run in which "sc" sent one frame at 1000 us."""
    from xil.contract import RunResult, Status
    from xil.record.recorder import Recorder
    from xil.record.store import RunStore

    recorder = Recorder(RunStore(store), "all")
    recorder.begin({"scenario": {"schema": "xil.scenario/1", "name": "x", "duration_ms": 2}, "scenario_id": "x",
                    "world": "w", "manifest": {}, "programs": {}, "reproducible": True})
    recorder.feed(Frame(1000, "can0", 0x13, b"", "sc"), None)
    recorder.end(RunResult("x", "w", Status.PASS, (), frozenset(), "00", simulated_us, 0.0, True, {}))
    return RunStore(store).folder / recorder.run_id


def test_a_run_longer_than_the_recording_says_when_the_stand_ins_stop(tmp_path):
    image = tmp_path / "a.elf"
    image.write_bytes(_elf())
    engine = RenodeEngine(tmp_path, link=FakeLink, standin_run=str(_recorded(tmp_path / "store")))
    engine.start([_spec("a", image=str(image)), _spec("sc", Binding.MODEL, stand_in="replay", constants={"pin": 1})],
                 [Probe("sc", "pin")], 1)
    assert engine.stand_ins == {"sc"} and engine.stated == {"sc.pin"}
    def ended(items):
        return [(i.t_us, i.source) for i in items if isinstance(i, Event) and i.data.get("stand_in") == "ended"]

    assert ended(engine.advance(2000)) == []
    items = engine.advance(5000)
    assert ended(items) == [(2000, "sc")] and ended(engine.advance(6000)) == []
    assert [i.t_us for i in items] == sorted(i.t_us for i in items)


def test_no_path_reaches_the_monitor_with_a_space(tmp_path):
    from xil.engine.renode.link import Link

    folder, images = tmp_path / "temp folder", tmp_path / "my images"
    folder.mkdir()
    images.mkdir()
    (images / "a.elf").write_bytes(_elf())
    link = object.__new__(Link)
    link.folder = folder
    text = link._script([("a", images / "a.elf")]).read_text("utf-8")
    at = [word for line in text.splitlines() for word in line.split("@")[1:]]
    assert at and all((folder / word.split()[0]).is_file() for word in at if not word.startswith("a.uart"))
    assert str(tmp_path) not in text and tmp_path.as_posix() not in text
    assert f'"{(folder / "rcc.py").as_posix()}"' in (folder / "board.repl").read_text("utf-8")  # quoted


def test_the_license_the_copied_model_points_to_is_there():
    root = Path(__file__).resolve().parents[2]
    header = (root / "xil/targets/stm32g474/STM32_FDCAN_Loopback.cs").read_text(encoding="utf-8")[:600]
    assert "licenses/MIT.txt" in header
    text = (root / "licenses/MIT.txt").read_text(encoding="utf-8")
    assert "Permission is hereby granted" in text and "Antmicro" in text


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
def test_images_and_temp_folder_with_spaces_in_their_paths_start(tmp_path, monkeypatch):
    import shutil
    import tempfile

    folder = tmp_path / "a user name"
    (folder / "temp").mkdir(parents=True)
    shutil.copy(Path(os.environ["XIL_IMAGES"]) / "cvc.elf", folder / "cvc.elf")
    monkeypatch.setattr(tempfile, "tempdir", str(folder / "temp"))
    engine = RenodeEngine(timeout_s=40)
    engine.start([_spec("cvc", image=str(folder / "cvc.elf"))], [], 1)
    try:
        assert _times(engine.advance(1_000_000), 0x010)
    finally:
        engine.close()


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
        print(verdict.status.value, verdict.oracle, "|", verdict.message)
    found = {(v.oracle, v.message.split()[0]): v.status.value for v in result.verdicts}
    assert not [v for v in result.verdicts if v.oracle in ("frame_seen", "signal_range") and v.status.value == "pass"]
    assert ("heartbeat_cycle_time", "3") in found and result.reproducible is False
    said = {i.source for i in seen if isinstance(i, Event) and i.data.get("stand_in") == "replay"}
    assert said == {"sc", "bcm", "icu", "tcu"}
    assert result.simulated_us == 12_000_000 and result.trace_hash
    assert result.status.value != "not_applicable"
