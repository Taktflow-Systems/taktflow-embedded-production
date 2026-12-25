# SPDX-License-Identifier: Apache-2.0
"""The exploration loop on the toy system: generator, shrinker, campaign, stop and continue, broken engines."""

import json
import os
import random
import time

import pytest
import yaml

from xil import registry
from xil.contract import Status
from xil.explore.campaign import Campaign
from xil.explore.coverage import Coverage
from xil.explore.mutate import Mutator
from xil.explore.report import main as report
from xil.explore.shrink import shrink
from xil.scenario import dump, from_dict, load
from xil.testing.toy import ToyEngine, ToyProfile, toy_manifest
from xil.world import World, manifest_from_dict

SPACE = ToyProfile().action_space()
DEFECT = "safe_on_loss:RUN"
FAILING = {"schema": "xil.scenario/1", "name": "failing", "duration_ms": 1000,
           "steps": [{"at_ms": 200, "do": "driver.pedal", "with": {"pct": 90}},
                     {"at_ms": 400, "do": "bus.drop", "with": {"id": 0x20}}]}


class HangEngine(ToyEngine):
    """Never returns from a scenario with seed 666."""

    def start(self, nodes, probes, seed):
        if seed == 666:
            time.sleep(60)
        super().start(nodes, probes, seed)


class DieEngine(ToyEngine):
    def start(self, nodes, probes, seed):
        if seed == 666:
            os._exit(9)
        super().start(nodes, probes, seed)


class RaiseEngine(ToyEngine):
    def start(self, nodes, probes, seed):
        if seed == 666:
            raise RuntimeError("engine broke")
        super().start(nodes, probes, seed)


class FlakyEngine(ToyEngine):
    """Has the defect in every second run only, while claiming simulated time."""

    def start(self, nodes, probes, seed):
        self.bug = not self.bug
        super().start(nodes, probes, seed)


def world_file(folder, bug=False, engine="toy"):
    raw = toy_manifest(bug)
    raw["engine"]["kind"] = engine
    path = folder / f"world-{engine}-{int(bug)}.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def campaign(folder, bug=False, engine="toy", state="state", **options):
    options = {"workers": 1, "window_ms": 1500, **options}
    return Campaign(world_file(folder, bug, engine), folder / state, **options)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def children(seed, count=200):
    mutator = Mutator(SPACE, random.Random(seed), settle_ms=300, window_ms=2000)
    made = [mutator.random()]
    while len(made) < count:
        made.append(mutator.mutate(made[-1], made[len(made) // 2]))
    return made


def test_the_same_seed_gives_the_same_children_and_every_child_is_valid():
    made = children(3)
    assert [s.id for s in made] == [s.id for s in children(3)]
    assert len({s.id for s in made}) > 150
    for scenario in made:
        assert from_dict(scenario.to_dict()) == scenario
        assert scenario.steps and all(step.at_ms >= 300 for step in scenario.steps)
        for step in scenario.steps:
            spec = SPACE[step.stimulus.action]
            assert set(step.stimulus.args) == set(spec) - {"for_ms"}
            for name, value in step.stimulus.args.items():
                limits = spec[name]
                assert value in limits.get("choices", [value])
                assert limits.get("min", value) <= value <= limits.get("max", value)
            if "for_ms" in spec:
                assert spec["for_ms"]["min"] <= step.stimulus.for_ms <= spec["for_ms"]["max"]


def noisy():
    """The failing pair among actions that do not matter."""
    noise = [{"at_ms": 100 * n, "do": "driver.pedal", "with": {"pct": 90}} for n in range(5, 9)]
    noise += [{"at_ms": 50, "do": "plant.stall"}, {"at_ms": 900, "do": "bus.drop", "with": {"id": 0x20}, "for_ms": 50}]
    return from_dict({**FAILING, "duration_ms": 2000, "steps": [*FAILING["steps"], *noise]})


def test_shrinking_keeps_only_what_the_failure_needs():
    scenario = noisy()
    with World(manifest_from_dict(toy_manifest(bug=True))) as world:
        def fails(candidate):
            return DEFECT in [v.signature for v in world.run(candidate).verdicts if v.status is Status.FAIL]

        assert fails(scenario)
        best, runs = shrink(scenario, fails, SPACE, max_runs=200)
        assert fails(best)
        assert [step.stimulus.action for step in best.steps] == ["driver.pedal", "bus.drop"]
        assert best.steps[0].stimulus.args == {"pct": 85}, "the smallest value above 80 that fails"
        assert runs <= 200 and best.duration_ms < scenario.duration_ms
        assert shrink(scenario, fails, SPACE, max_runs=3)[1] == 3


@pytest.mark.parametrize("seed", range(1, 11))
def test_the_defect_is_found_and_shrunk_to_two_actions(tmp_path, seed):
    def stop_at_first(_scenario, outcome):
        if outcome["status"] == "fail":
            search.request_stop()

    search = campaign(tmp_path, bug=True, seed=seed, runs=2000, on_run=stop_at_first)
    status = search.run()
    found = {row["signature"]: row for row in status["findings"]}
    assert status["runs"] <= 2000 and found[DEFECT]["shrunk"] and found[DEFECT]["steps"] == 2
    folder = tmp_path / "state" / "findings" / found[DEFECT]["id"]
    assert len(load(folder / "scenario.yaml").steps) == 2
    assert len(load(folder / "original.yaml").steps) >= 2
    record = read(folder / "finding.json")
    assert record["kind"] == "failure" and record["command"].startswith("python -m xil run ")


def test_two_thousand_runs_of_the_good_system_give_no_finding(tmp_path):
    status = campaign(tmp_path, runs=2000, record=False).run()  # storing 2000 passes takes 30 s
    assert status["runs"] == 2000 and status["findings"] == []
    assert status["counts"]["pass"] == 2000
    assert status["state"] == "stopped" and status["coverage"]["features"] > 5
    assert read(tmp_path / "state" / "status.json") == status
    last = json.loads((tmp_path / "state" / "history.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert last["runs"] == 2000 and last["features"] == status["coverage"]["features"]


def test_stop_and_continue_runs_the_same_scenarios_as_one_go(tmp_path):
    def sequence(state, *budgets):
        ran = []
        for runs in budgets:
            status = campaign(tmp_path, bug=True, state=state, runs=runs, seed=4,
                              on_run=lambda scenario, _: ran.append(scenario.id)).run()
        return ran, status

    whole, one = sequence("whole", 120)
    parts, two = sequence("parts", 50, 70)
    assert parts == whole and len(whole) == 120
    for key in ("runs", "counts", "corpus", "simulated_hours"):
        assert one[key] == two[key], key
    assert Coverage.load(tmp_path / "whole" / "coverage.json").count == \
        Coverage.load(tmp_path / "parts" / "coverage.json").count
    assert [(row["signature"], row["count"]) for row in one["findings"]] == \
        [(row["signature"], row["count"]) for row in two["findings"]]
    assert one["findings"], "the run must include a finding, or the comparison proves too little"


def test_a_stop_that_cuts_shrinking_is_made_up_on_the_next_start(tmp_path):
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    dump(noisy(), seeds / "a.yaml")

    def abort(_scenario, _outcome):
        search.request_stop(abort=True)

    search = campaign(tmp_path, bug=True, seeds=seeds, on_run=abort)
    first = search.run()
    row = next(row for row in first["findings"] if row["signature"] == DEFECT)
    assert first["runs"] == 1 and not row["shrunk"] and row["steps"] > 2
    second = campaign(tmp_path, bug=True, seeds=seeds, runs=1).run()
    row = next(row for row in second["findings"] if row["signature"] == DEFECT)
    assert row["shrunk"] and row["steps"] == 2
    assert second["runs"] == 2, "a seed file runs once per campaign"


def test_a_timed_session_does_not_shrink_for_ever(tmp_path, monkeypatch):
    monkeypatch.setattr("xil.explore.campaign.SHRINK_GRACE_S", 0.0)
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    dump(noisy(), seeds / "a.yaml")

    def use_up_the_time(_scenario, _outcome):
        search.minutes = 0.0

    search = campaign(tmp_path, bug=True, seeds=seeds, minutes=1, on_run=use_up_the_time)
    status = search.run()
    assert status["runs"] == 1 and not status["findings"][0]["shrunk"]


def test_a_corpus_without_its_index_is_measured_again(tmp_path):
    campaign(tmp_path, runs=30).run()
    state = tmp_path / "state"
    kept = sorted(path.name for path in (state / "corpus").glob("*.yaml"))
    fresh = tmp_path / "carried"
    (fresh / "corpus").mkdir(parents=True)
    for name in kept:
        (fresh / "corpus" / name).write_bytes((state / "corpus" / name).read_bytes())
    ran = []
    campaign(tmp_path, state="carried", runs=len(kept), on_run=lambda s, _: ran.append(f"{s.id}.yaml")).run()
    assert sorted(ran) == kept
    assert all(row["features"] for row in read(fresh / "corpus.json")["entries"])


@pytest.mark.parametrize("engine, signature", [("hang", "engine:hang"), ("die", "engine:died"),
                                               ("raise", "engine:RuntimeError")])
def test_a_broken_engine_is_a_finding_and_the_campaign_goes_on(tmp_path, engine, signature):
    registry.register("engine", engine, f"xil.tests.test_explore:{engine.title()}Engine")
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    bad = from_dict({**FAILING, "seed": 666})
    dump(bad, seeds / "a.yaml")
    status = campaign(tmp_path, engine=engine, seeds=seeds, runs=4, run_timeout_s=3).run()
    found = {row["signature"]: row for row in status["findings"]}
    assert status["runs"] == 4 and status["counts"]["engine"] >= 1 and status["counts"]["pass"] >= 1
    assert load(tmp_path / "state" / "findings" / found[signature]["id"] / "original.yaml").id == bad.id


def test_an_outcome_that_changes_between_two_runs_is_a_finding_of_its_own(tmp_path):
    registry.register("engine", "flaky", "xil.tests.test_explore:FlakyEngine")
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    dump(from_dict(FAILING), seeds / "a.yaml")
    status = campaign(tmp_path, engine="flaky", seeds=seeds, runs=1).run()
    assert [(row["kind"], row["signature"]) for row in status["findings"]] == \
        [("not_reproducible", f"not_reproducible:{DEFECT}")]


def test_the_report_fails_only_for_findings_that_are_not_known(tmp_path, capsys):
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    dump(from_dict(FAILING), seeds / "a.yaml")
    campaign(tmp_path, bug=True, seeds=seeds, runs=1).run()
    known = tmp_path / "known.yaml"
    known.write_text("schema: xil.known-findings/1\nfindings: []\n", encoding="utf-8")
    args = ["--state", str(tmp_path / "state"), "--known", str(known)]
    assert report(args) == 1 and DEFECT in capsys.readouterr().out
    known.write_text("schema: xil.known-findings/1\nfindings:\n"
                     f"  - signature: {DEFECT}\n    reason: the toy has it on purpose\n", encoding="utf-8")
    assert report(args) == 0
    known.write_text("schema: xil.known-findings/1\nfindings:\n  - signatur: x\n", encoding="utf-8")
    assert report(args) == 2
