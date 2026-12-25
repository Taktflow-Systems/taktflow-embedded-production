# SPDX-License-Identifier: Apache-2.0
"""Bus and node faults of the lockstep engine: each action's effect on the bus and its end after for_ms."""

import pytest

from xil.contract import Event, Stimulus, Unsupported
from xil.tests.test_lockstep import compile_stub, frames, node, pytestmark, run, started, trace_hash  # noqa: F401


@pytest.fixture(scope="module")
def stub(tmp_path_factory):
    return compile_stub(tmp_path_factory.mktemp("stub"))


def world(stub, faults=(), until_ms=100, **options):
    """Two nodes; each (at_ms, action, args, for_ms) is applied at its time."""
    engine = started([node(stub, "a", 0), node(stub, "b", 1)], **options)
    items = []
    for at_ms, action, args, for_ms in faults:
        items += run(engine, at_ms)
        engine.apply(Stimulus(action, args, for_ms))
    items += run(engine, until_ms)
    engine.close()
    return items


def ticks(items, can_id):
    """The millisecond in which each frame of this identifier was complete."""
    return [f.t_us // 1000 for f in frames(items, can_id)]


EVERY_TICK = list(range(10, 100, 10))


def test_drop_removes_the_frame_and_ends(stub):
    got = world(stub, [(15, "bus.drop", {"id": 0x100}, 30)])
    assert ticks(got, 0x100) == [10, 50, 60, 70, 80, 90]
    assert ticks(got, 0x101) == EVERY_TICK


def test_drop_can_name_the_sender(stub):
    got = world(stub, [(15, "bus.drop", {"id": 0x200, "src": "a"}, 0),
                       (16, "bus.inject", {"id": 0x200, "data": "07"}, 0)])
    assert [f.src for f in frames(got, 0x200)] == ["test"]


def test_delay_holds_the_frame_back_and_ends(stub):
    got = world(stub, [(15, "bus.delay", {"id": 0x100, "ms": 4}, 20)])
    assert ticks(got, 0x100) == [10, 24, 34, 40, 50, 60, 70, 80, 90]


def test_corrupt_changes_one_byte_and_ends(stub):
    got = world(stub, [(15, "bus.corrupt", {"id": 0x100, "byte": 1, "xor": 0xF0}, 20)])
    assert [f.data[1] for f in frames(got, 0x100)] == [1, 0xF1, 0xF1, 1, 1, 1, 1, 1, 1]


def test_replay_makes_the_counter_stand_still_and_ends(stub):
    got = world(stub, [(25, "bus.replay", {"id": 0x100}, 30)])
    assert [f.data[0] for f in frames(got, 0x100)] == [1, 2, 2, 2, 2, 6, 7, 8, 9]
    assert [f.data[0] for f in frames(got, 0x101)] == list(range(1, 10))


def test_inject_adds_frames_by_period_and_ends(stub):
    got = world(stub, [(15, "bus.inject", {"id": 0x200, "data": "a1b2", "period_ms": 10}, 30)])
    assert [(f.t_us, f.src, f.data.hex()) for f in frames(got, 0x200)] == [
        (15126, "test", "a1b2"), (25126, "test", "a1b2"), (35126, "test", "a1b2")]
    assert [f.data.hex() for f in frames(got, 0x201)] == ["a1b2"] * 3


def test_inject_without_a_period_sends_once(stub):
    got = world(stub, [(15, "bus.inject", {"id": 0x200, "data": ""}, 0)])
    assert ticks(got, 0x200) == [15]


def test_flood_takes_the_bus_and_ends(stub):
    got = world(stub, [(15, "bus.flood", {"id": 0x001}, 20)])
    flood = frames(got, 0x001)
    assert 85 <= len(flood) <= 91 and flood[-1].t_us <= 35000 + 222
    assert ticks(got, 0x100)[0] == 10 and not [t for t in ticks(got, 0x100) if 16 <= t <= 34]
    assert ticks(got, 0x100)[-5:] == [50, 60, 70, 80, 90]


def test_a_periodic_injector_keeps_one_waiting_frame_and_counts_the_replaced_ones(stub):
    got = world(stub, [(15, "bus.inject", {"id": 0x200, "data": "a1b2", "period_ms": 1}, 40),
                       (16, "bus.flood", {"id": 0x001}, 20)])
    injected = [f.t_us for f in frames(got, 0x200) if f.src == "test"]
    free = frames(got, 0x001)[-1].t_us  # the flood is over
    assert not [t for t in injected if 17000 < t < free]
    assert 1 <= len([t for t in injected if free < t <= free + 2000]) <= 3  # not the 20 it was offered during the flood
    replaced = [e.data for e in got if isinstance(e, Event) and e.data.get("state") == "replaced"]
    assert [(r["id"], 19 <= r["count"] <= 22) for r in replaced] == [(0x200, True)]


def test_an_injected_frame_on_the_bus_is_not_replaced_any_more(stub):
    """At 100 kbit/s a frame takes 1.1 ms: the second injector comes while the first frame is being sent."""
    first, second = {"id": 0x200, "data": "01" * 8, "period_ms": 100}, {"id": 0x200, "data": "11" * 8, "period_ms": 100}
    got = world(stub, [(15, "bus.inject", first, 40), (16, "bus.inject", second, 40)], bitrate=100_000)
    assert [bytes(f.data)[0] for f in frames(got, 0x200) if f.src == "test"] == [0x01, 0x11]


def test_a_delayed_injector_does_not_pile_up_behind_a_flood(stub):
    got = world(stub, [(15, "bus.delay", {"id": 0x200, "ms": 3}, 40),
                       (15, "bus.inject", {"id": 0x200, "data": "01", "period_ms": 1}, 40),
                       (20, "bus.flood", {"id": 0x001}, 20)])
    injected = [f.t_us for f in frames(got, 0x200) if f.src == "test"]
    free = frames(got, 0x001)[-1].t_us
    assert len([t for t in injected if free < t <= free + 2000]) <= 4 and len(injected) >= 15


def test_kill_stops_a_node_and_restart_after_for_ms(stub):
    got = world(stub, [(15, "node.kill", {"node": "a"}, 0)])
    assert ticks(got, 0x100) == [10] and ticks(got, 0x101) == EVERY_TICK
    assert not [item for item in got if isinstance(item, Event)]
    again = world(stub, [(15, "node.kill", {"node": "a"}, 20)])
    assert ticks(again, 0x100) == [10, 45, 55, 65, 75, 85, 95]


def test_restart_boots_anew_and_keeps_the_fault_memory(stub):
    got = world(stub, [(25, "node.restart", {"node": "a", "off_ms": 30}, 0)])
    assert ticks(got, 0x100) == [10, 20, 65, 75, 85, 95]
    assert [(f.data[0], f.data[1]) for f in frames(got, 0x100)][-4:] == [(1, 2), (2, 2), (3, 2), (4, 2)]
    at_once = world(stub, [(25, "node.restart", {"node": "a"}, 0)])
    assert ticks(at_once, 0x100)[:3] == [10, 20, 35]


def test_freeze_stops_a_node_and_it_goes_on_after_for_ms(stub):
    got = world(stub, [(15, "node.freeze", {"node": "a"}, 30)])
    assert ticks(got, 0x100) == [10, 45, 55, 65, 75, 85, 95]
    assert [f.data[0] for f in frames(got, 0x100)][:3] == [1, 2, 3]
    assert [f.data[4] for f in frames(got, 0x100)][1] == 45
    forever = world(stub, [(15, "node.freeze", {"node": "a"}, 0)])
    assert ticks(forever, 0x100) == [10]


def test_a_fast_clock_shortens_the_period_and_ends(stub):
    got = world(stub, [(10, "node.clock", {"node": "a", "ppm": 100000}, 50)])
    times = [f.t_us for f in frames(got, 0x100)]
    steps = [b - a for a, b in zip(times, times[1:])]
    assert set(steps[1:4]) <= {9090, 9091, 9092}
    assert steps[-2:] == [10000, 10000]
    assert ticks(got, 0x101) == EVERY_TICK


def test_runs_with_faults_are_bit_identical(stub):
    faults = [(15, "bus.flood", {"id": 0x001}, 10), (30, "bus.delay", {"id": 0x101, "ms": 3}, 20),
              (40, "node.restart", {"node": "a", "off_ms": 5}, 0), (60, "node.clock", {"node": "b", "ppm": -30000}, 0)]
    assert len({trace_hash(world(stub, faults, 150)) for _ in range(5)}) == 1


@pytest.mark.parametrize("action, args, for_ms, pattern", [
    ("bus.drop", {}, 0, "bus.drop: missing argument 'id'"),
    ("bus.drop", {"id": 1, "ids": 2}, 0, "unknown argument 'ids'"),
    ("bus.drop", {"id": 1, "src": "zz"}, 0, "'src'.*zz"),
    ("bus.delay", {"id": 1, "ms": 0}, 0, "'ms'"),
    ("bus.corrupt", {"id": 1, "byte": 8, "xor": 1}, 0, "'byte'"),
    ("bus.inject", {"id": 1, "data": "xy"}, 0, "'data'"),
    ("bus.inject", {"id": 1, "data": "01"}, 5, "period_ms"),
    ("bus.flood", {"id": 1, "bus": "can9"}, 0, "'bus'.*can9"),
    ("node.kill", {"node": "zz"}, 0, "'node'.*zz"),
    ("node.restart", {"node": "a"}, 5, "for_ms"),
    ("node.clock", {"node": "a", "ppm": "fast"}, 0, "'ppm'"),
])
def test_a_wrong_argument_is_named(stub, action, args, for_ms, pattern):
    engine = started([node(stub)])
    with pytest.raises(ValueError, match=pattern):
        engine.apply(Stimulus(action, args, for_ms))
    engine.close()


def test_an_action_the_engine_does_not_have_is_unsupported(stub):
    engine = started([node(stub)])
    with pytest.raises(Unsupported):
        engine.apply(Stimulus("bus.short", {}))
    engine.close()
