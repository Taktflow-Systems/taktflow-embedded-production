# SPDX-License-Identifier: Apache-2.0
"""A kept world and the explorer's futures from it, on the toy system: equal to plain runs, reported, verified."""

import json
import random

import pytest

from xil import registry
from xil.engine.lockstep import edges
from xil.contract import Event, Status, Unsupported
from xil.explore.campaign import Campaign
from xil.explore.mutate import Mutator
from xil.scenario import dump, from_dict, load
from xil.testing.toy import ToyEngine, ToyProfile, toy_manifest
from xil.world import World, load_manifest, manifest_from_dict

from xil.tests.test_explore import DEFECT, FAILING, world_file


class PlainEngine(ToyEngine):
    capabilities = ToyEngine.capabilities - {"branch"}


class LeakyEngine(ToyEngine):
    """A wrong copy: the duty of the last future survives the restore."""

    def restore(self, snapshot):
        duty = self.s["duty"]
        super().restore(snapshot)
        self.s["duty"] = max(duty, self.s["duty"])


class NoCopyEngine(ToyEngine):
    def snapshot(self):
        raise RuntimeError("no copy today")


class EdgedEngine(ToyEngine):
    """Offers code edges: one edge per duty value seen."""

    capabilities = ToyEngine.capabilities | {"edges"}

    def edges(self):
        counts = bytearray(256)
        counts[self.s["duty"]] = 1
        return {"ctl": bytes(counts)}

    def edge_features(self):
        return edges.features(self.edges())


def scenario(*steps, duration_ms=1000, seed=1, expect=()):
    rows = [{"at_ms": at, "do": action, "with": args} for at, action, args in steps]
    return from_dict({"schema": "xil.scenario/1", "name": "s", "duration_ms": duration_ms, "seed": seed,
                      "steps": rows, "expect": list(expect)})


FIRST = (200, "driver.pedal", {"pct": 90})
FUTURES = [scenario(FIRST, (400, "bus.drop", {"id": 0x20})), scenario(FIRST),
           scenario(FIRST, (300, "plant.stall", {}), (600, "node.kill", {"node": "mon"}), duration_ms=1500),
           scenario(FIRST, (305, "driver.pedal", {"pct": 10}), (400, "bus.drop", {"id": 0x20}))]


def same(first, second):
    for key in ("status", "verdicts", "features", "trace_hash", "simulated_us", "scenario_id"):
        assert getattr(first, key) == getattr(second, key), key


def toy(bug=True, engine="toy"):
    raw = toy_manifest(bug)
    raw["engine"]["kind"] = engine
    return manifest_from_dict(raw)


@pytest.mark.parametrize("at_ms", [200, 201, 300])
def test_a_branched_run_equals_the_plain_run(at_ms):
    futures = [s for s in FUTURES if [x for x in s.steps if x.at_ms < at_ms] == [x for x in FUTURES[0].steps
                                                                             if x.at_ms < at_ms]]
    with World(toy()) as world:
        plain = [world.run(s) for s in futures]
        assert Status.FAIL in [result.status for result in plain]
        kept = world.keep(futures[0], at_ms)
        for _ in range(2):
            for s, expected in zip(futures, plain):
                same(world.run_from(kept, s), expected)
        world.discard(kept)
        for s, expected in zip(futures, plain):
            same(world.run(s), expected)


@pytest.mark.parametrize("other", [scenario((250, "driver.pedal", {"pct": 90})), scenario(FIRST, seed=2),
                                   scenario(FIRST, expect=[{"check": "state_reached", "state": 2}]),
                                   scenario(FIRST, duration_ms=250), scenario()])
def test_a_scenario_with_another_start_is_refused(other):
    with World(toy()) as world:
        kept = world.keep(FUTURES[0], 300)
        with pytest.raises(ValueError, match="start"):
            world.run_from(kept, other)


def test_keeping_needs_an_engine_that_branches_and_no_sinks():
    registry.register("engine", "toy_plain", "xil.tests.test_branch:PlainEngine")
    with World(toy(engine="toy_plain")) as world:
        with pytest.raises(Unsupported):
            world.keep(FUTURES[0], 300)

    class Sink:
        def begin(self, info): pass
        def feed(self, item, signals): pass
        def end(self, result): pass

    with World(toy(), [Sink()]) as world, pytest.raises(ValueError, match="sink"):
        world.keep(FUTURES[0], 300)


def test_the_world_tells_its_judges_which_nodes_it_has():
    seen = []

    class Sink:
        def begin(self, info): pass
        def feed(self, item, signals):
            if isinstance(item, Event) and item.kind == "world":
                seen.append(item)
        def end(self, result): pass

    with World(toy(), [Sink()]) as world:
        world.run(FUTURES[1])
    assert [(e.t_us, list(e.data["nodes"])) for e in seen] == [(0, ["ctl", "mon"])]


def test_code_edges_of_the_engine_are_features():
    registry.register("engine", "toy_edged", "xil.tests.test_branch:EdgedEngine")
    with World(toy(engine="toy_edged")) as world:
        plain = world.run(FUTURES[1])
        assert "edge:ctl:90:1" in plain.features
        kept = world.keep(FUTURES[1], 300)
        same(world.run_from(kept, FUTURES[1]), plain)


def test_a_future_keeps_the_start_of_its_parent():
    space = ToyProfile().action_space()
    mutator = Mutator(space, random.Random(5), settle_ms=300, window_ms=2000)
    parent = scenario((300, "driver.pedal", {"pct": 90}), (900, "plant.stall", {}), (1500, "driver.pedal", {"pct": 5}),
                      duration_ms=2000)
    made = [mutator.future(parent, 1000) for _ in range(100)]
    for child in made:
        assert [s for s in child.steps if s.at_ms < 1000] == list(parent.steps[:2])
        assert child.seed == parent.seed and not child.expect and from_dict(child.to_dict()) == child
    assert len({child.id for child in made}) > 50
    for child in (mutator.future(None, 700) for _ in range(20)):
        assert child.steps and all(s.at_ms >= 700 for s in child.steps)


def campaign(folder, engine="toy", bug=True, **options):
    options = {"workers": 1, "window_ms": 1500, "futures": 8, **options}
    return Campaign(world_file(folder, bug, engine), folder / "state", **options)


def test_a_campaign_reports_runs_from_a_kept_state_and_its_findings_run_from_zero(tmp_path):
    status = campaign(tmp_path, runs=400).run()
    assert status["runs"] == 400
    branching = status["branching"]
    assert branching["futures"] == 8 and branching["branched_runs"] > 300 and branching["kept_states"] >= 40
    assert branching["mismatches"] == 0 and branching["failures"] == 0 and branching["verified"] > 0
    found = {row["signature"]: row for row in status["findings"]}
    assert not [row for row in status["findings"] if row["kind"] != "failure"]
    folder = tmp_path / "state" / "findings" / found[DEFECT]["id"]
    with World(load_manifest(world_file(tmp_path, True))) as world:
        for name in ("original.yaml", "scenario.yaml"):
            assert DEFECT in [v.signature for v in world.run(load(folder / name)).verdicts if v.status is Status.FAIL]
    saved = json.loads((tmp_path / "state" / "campaign.json").read_text(encoding="utf-8"))
    assert saved["branched"] == branching["branched_runs"]
    again = campaign(tmp_path, runs=10).run()
    assert again["runs"] == 410 and again["branching"]["branched_runs"] > branching["branched_runs"]


def test_a_world_that_cannot_branch_runs_every_scenario_from_zero(tmp_path):
    registry.register("engine", "toy_plain", "xil.tests.test_branch:PlainEngine")
    status = campaign(tmp_path, engine="toy_plain", runs=30).run()
    assert status["runs"] == 30 and status["branching"]["branched_runs"] == 0 and status["branching"]["off"]


def test_a_copy_that_is_not_equal_is_reported(tmp_path):
    registry.register("engine", "toy_leaky", "xil.tests.test_branch:LeakyEngine")
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    dump(from_dict(FAILING), seeds / "a.yaml")
    status = campaign(tmp_path, engine="toy_leaky", seeds=seeds, runs=300).run()
    assert status["branching"]["mismatches"] > 0
    assert "not_reproducible" in {row["kind"] for row in status["findings"]}


def test_a_failing_copy_loses_no_scenario_and_ends_branching(tmp_path):
    registry.register("engine", "toy_nocopy", "xil.tests.test_branch:NoCopyEngine")
    ran = []
    status = campaign(tmp_path, engine="toy_nocopy", bug=False, runs=200,
                      on_run=lambda s, _: ran.append(s.id)).run()
    branching = status["branching"]
    assert branching["branched_runs"] == 0 and branching["failures"] >= 5 and "no copy today" in branching["off"]
    assert status["counts"]["pass"] == len(ran) == status["runs"] >= 200
