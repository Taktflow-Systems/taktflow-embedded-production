# SPDX-License-Identifier: Apache-2.0
"""The exploration loop on the toy system: generator, shrinker, campaign, stop and continue, broken engines."""

import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

from xil import registry
from xil.contract import RunResult, Status, Verdict
from xil.explore import worker
from xil.explore.campaign import Campaign, CampaignError
from xil.explore.coverage import Coverage
from xil.explore.findings import Findings
from xil.explore.mutate import Mutator
from xil.explore.report import Accepted, known_as, known_findings, need
from xil.explore.report import main as report
from xil.explore.seam import commit_id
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


def test_a_duration_brings_the_arguments_that_it_needs():
    """Campaign c003-edges: a hand-written single frame got a duration without a period, which the engine refuses."""
    space = {"bus.inject": {"id": {"choices": [1]}, "period_ms": {"min": 1, "max": 9}, "for_ms": {"min": 0, "max": 50}}}
    single = from_dict({**FAILING, "steps": [{"at_ms": 400, "do": "bus.inject", "with": {"id": 1, "data": "02"}}]})
    held = 0
    for seed in range(100):
        for step in Mutator(space, random.Random(seed), settle_ms=300, window_ms=2000).mutate(single).steps:
            held += step.stimulus.for_ms > 0 and "data" in step.stimulus.args
            assert not step.stimulus.for_ms or "period_ms" in step.stimulus.args
    assert held > 5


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


@pytest.mark.parametrize("engine, signature", [("hang", "engine:hang"), ("die", "engine:died:exit code 9"),
                                               ("raise", "engine:RuntimeError:engine broke")])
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


# ---- findings of the review docs/platform/reviews/explorer-console-targets.md ----


class WallEngine(ToyEngine):
    capabilities = (ToyEngine.capabilities - {"clock.virtual", "branch"}) | {"clock.wall"}


class NamedRaiseEngine(ToyEngine):
    """Two causes of one exception type; the numbers and the path differ from run to run."""

    def start(self, nodes, probes, seed):
        if seed in (666, 667):
            raise RuntimeError(f"ctl: read() failed after {seed} ms at /tmp/run-{seed}/ctl\nlog {seed}")
        if seed == 668:
            raise RuntimeError("mon: poll() gave no answer")
        super().start(nodes, probes, seed)


class SometimesEngine(WallEngine):
    """On wall-clock time: the defect shows in the first of two runs only."""

    def start(self, nodes, probes, seed):
        self.bug = not self.bug
        super().start(nodes, probes, seed)


class HashedEngine(ToyEngine):
    program_hashes = {"ctl": "ab" * 32}


def seeded(folder, *scenarios):
    seeds = folder / "seeds"
    seeds.mkdir()
    for index, scenario in enumerate(scenarios):
        dump(scenario, seeds / f"{index}.yaml")
    return seeds


def finding(folder, signature):
    for path in (folder / "state" / "findings").glob("*/finding.json"):
        if read(path)["signature"] == signature:
            return path.parent, read(path)
    raise AssertionError(f"no finding {signature}")


def by_signature(status):
    return {row["signature"]: row for row in status["findings"]}


def test_wall_clock_needs_the_option_and_one_worker(tmp_path):
    registry.register("engine", "wall", "xil.tests.test_explore:WallEngine")
    with pytest.raises(CampaignError, match="allow-wall-clock"):
        campaign(tmp_path, engine="wall", runs=1)
    with pytest.raises(CampaignError, match="one worker"):
        campaign(tmp_path, engine="wall", runs=1, workers=2, allow_wall_clock=True)
    search = campaign(tmp_path, engine="wall", runs=1, workers=None, allow_wall_clock=True)
    assert search.workers == 1
    assert search.run()["runs"] == 1


def test_a_world_with_a_real_node_needs_the_hardware_option_too(tmp_path):
    registry.register("engine", "wall", "xil.tests.test_explore:WallEngine")
    raw = toy_manifest()
    raw["engine"]["kind"] = "wall"
    raw["nodes"]["ctl"]["binding"] = "real"
    path = tmp_path / "real.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(CampaignError, match="allow-hardware"):
        Campaign(path, tmp_path / "state", runs=1, allow_wall_clock=True)
    with pytest.raises(CampaignError, match="allow-wall-clock"):
        Campaign(path, tmp_path / "state", runs=1, allow_hardware=True)
    assert Campaign(path, tmp_path / "state", runs=1, allow_wall_clock=True, allow_hardware=True).workers == 1


def test_engine_failures_are_grouped_by_cause_and_keep_their_scenarios(tmp_path):
    registry.register("engine", "named", "xil.tests.test_explore:NamedRaiseEngine")
    bad = [from_dict({**FAILING, "seed": seed}) for seed in (666, 667, 668)]
    status = campaign(tmp_path, engine="named", seeds=seeded(tmp_path, *bad), runs=3).run()
    found = by_signature(status)
    first = "engine:RuntimeError:ctl: read() failed after N ms at <path>"
    assert set(found) == {first, "engine:RuntimeError:mon: poll() gave no answer"}
    assert found[first]["count"] == 2
    folder, row = finding(tmp_path, first)
    assert [load(folder / "more" / f"{key}.yaml").id for key in row["more"]] == [bad[1].id]


def test_only_a_few_further_scenarios_are_kept(tmp_path):
    findings = Findings(tmp_path / "findings", tmp_path / "w.yaml")
    for seed in range(1, 12):
        for _ in range(2):
            findings.record("x:y", "failure", from_dict({**FAILING, "seed": seed}), seed, {})
    row = findings.rows["x:y"]
    assert row["count"] == 22 and len(row["more"]) == 5 and len(set(row["more"])) == 5
    assert row["original_id"] not in row["more"] and row["more_actions"][0] == ["bus.drop", "driver.pedal"]


def test_a_new_set_of_actions_is_kept_after_the_first_few_scenarios(tmp_path):
    findings = Findings(tmp_path / "findings", tmp_path / "w.yaml")
    for seed in range(1, 12):
        findings.record("x:y", "failure", from_dict({**FAILING, "seed": seed}), seed, {})
    other = {**FAILING, "steps": [{"at_ms": 10, "do": "node.kill", "with": {"node": "a"}}]}
    for seed in range(20, 23):
        findings.record("x:y", "failure", from_dict({**other, "seed": seed}), seed, {})
    row = findings.rows["x:y"]
    assert len(row["more"]) == 6 and row["more_actions"][-1] == ["node.kill"]


def test_a_trim_is_told_to_keep_the_trace_of_each_engine_finding(tmp_path):
    findings = Findings(tmp_path / "findings", tmp_path / "w.yaml")
    other = {**FAILING, "seed": 2}
    findings.record("engine:RuntimeError:a", "engine", from_dict(FAILING), 1, {})
    findings.record("engine:RuntimeError:b", "engine", from_dict(other), 2, {})
    assert sorted(findings.traced()) == sorted(("world:RuntimeError", from_dict(raw).id) for raw in (FAILING, other))


def test_shrinking_keeps_the_kind_of_failure():
    class Fake:
        sinks: list = []

        def run(self, scenario):
            actions = [step.stimulus.action for step in scenario.steps]
            message = "stopped, silent for 1378 ms" if "driver.pedal" in actions else "never seen in 2000 ms"
            found = (Verdict("cycle_time", Status.FAIL, len(actions), message, "cycle_time:M"),)
            return RunResult(scenario.id, "w", Status.FAIL, found if "bus.drop" in actions else (), frozenset(),
                             f"hash-{len(actions)}", 1, 0.0, True)

    scenario = noisy()
    [row] = worker.failures(Fake().run(scenario))
    assert row["reason"] == "stopped, silent for N ms"
    job = {"signature": "cycle_time:M", "reason": row["reason"], "scenario": scenario.to_dict(),
           "scenario_id": scenario.id, "space": SPACE, "max_runs": 200, "settle_ms": 0}
    out = worker._shrink(Fake(), job, lambda: None, threading.Event())
    assert [step["do"] for step in out["scenario"]["steps"]] == ["driver.pedal", "bus.drop"]
    assert out["shown"]["trace_hash"] == "hash-2" and out["shown"]["t_us"] == 2


def test_a_reason_code_of_the_judge_goes_before_the_message():
    verdict = Verdict("o", Status.FAIL, 0, "text 5", "o:x", reason="stopped")
    result = RunResult("s", "w", Status.FAIL, (verdict,), frozenset(), "", 0, 0.0, True)
    assert worker.failures(result)[0]["reason"] == "stopped"


def test_a_finding_says_what_was_run_and_is_brought_up_to_date_by_shrinking(tmp_path):
    registry.register("engine", "hashed", "xil.tests.test_explore:HashedEngine")
    campaign(tmp_path, bug=True, engine="hashed", seeds=seeded(tmp_path, noisy()), runs=1).run()
    folder, row = finding(tmp_path, DEFECT)
    assert row["programs"] == {"ctl": "ab" * 32} and row["commit"] == commit_id()
    assert row["dirty"] in (True, False, None)
    assert any(name.endswith("toy.py") and len(digest) == 64 for name, digest in row["profile_files"].items())
    assert not [name for name in row["profile_files"] if name.startswith(("/", "\\")) or ":" in name]
    assert row["shrunk"] and row["actions"] == ["bus.drop", "driver.pedal"]
    with World(manifest_from_dict(toy_manifest(bug=True))) as world:
        again = world.run(load(folder / "scenario.yaml"))
    [verdict] = [v for v in again.verdicts if v.signature == DEFECT]
    assert (row["trace_hash"], row["t_us"], row["message"]) == (again.trace_hash, verdict.t_us, verdict.message)


def test_a_known_signature_with_other_actions_is_a_new_cause(tmp_path, capsys):
    campaign(tmp_path, bug=True, seeds=seeded(tmp_path, from_dict(FAILING)), runs=1).run()
    known = tmp_path / "known.yaml"
    args = ["--state", str(tmp_path / "state"), "--known", str(known)]

    def write(actions):
        known.write_text(yaml.safe_dump({"schema": "xil.known-findings/1", "findings": [
            {"signature": DEFECT, "reason": "r", "with_actions": actions}]}), encoding="utf-8")

    write(["driver.pedal", "bus.drop", "plant.stall"])
    assert report(args) == 0
    write(["driver.pedal"])
    assert report(args) == 1 and "known signature, new cause" in capsys.readouterr().out
    write("driver.pedal")
    assert report(args) == 2


def test_a_further_occurrence_without_any_known_action_is_a_new_cause():
    row = {"signature": "s", "actions": ["a.x"], "more_actions": [["b.y"]]}
    accepted = Accepted(frozenset({"a.x"}))
    assert known_as(row, {"s": [accepted]}) == "known signature, new cause"
    assert known_as({**row, "more_actions": [["a.x", "b.y"]]}, {"s": [accepted]}) == "yes"
    assert known_as(row, {"s": [Accepted()]}) == "yes"
    assert known_as(row, {}) == "NO"
    assert known_as(row, {"s": [accepted, Accepted(frozenset({"b.y"}))]}) == "yes"  # each has a row of its own


def test_a_row_can_ask_for_the_action_that_makes_the_cause():
    lost = Accepted(frozenset({"bus.drop", "bus.flood", "plant.short"}), (need("bus.drop"), need("bus.flood")))
    row = {"signature": "s", "actions": ["bus.drop", "plant.short"]}
    assert known_as(row, {"s": [lost]}) == "yes"
    assert known_as({**row, "actions": ["plant.short"]}, {"s": [lost]}) == "known signature, new cause"
    assert known_as({**row, "more_actions": [["plant.short", "x.y"]]}, {"s": [lost]}) == "known signature, new cause"


def test_a_row_can_name_the_arguments_of_the_causing_action():
    lost = Accepted(frozenset({"bus.drop", "bus.flood", "plant.short"}),
                    (need({"do": "bus.drop", "with": {"id": 0x301}}), need({"do": ["bus.flood"], "at_most": {"id": 0x301}})))

    def judged(action, **args):
        short = ("plant.short", {})
        row = {"signature": "s", "stimuli": [[(action, args), short], [(action, args), short, ("x.y", {})]]}
        return known_as(row, {"s": [lost]})

    assert judged("bus.drop", id=0x301) == judged("bus.flood", id=0x100) == "yes"
    assert judged("bus.drop", id=0x400) == judged("bus.flood", id=0x302) == "known signature, new cause"
    far = Accepted(frozenset({"plant.sensor_bias"}),
                   (need({"do": "plant.sensor_bias", "at_least": {"offset": 1}, "at_most": {"offset": 1150}}),))
    assert [known_as({"signature": "s", "stimuli": [[("plant.sensor_bias", {"offset": offset})]]}, {"s": [far]}) == "yes"
            for offset in (-50, 50, 1150, 1200)] == [False, True, True, False]
    # A status without arguments cannot prove the cause.
    assert known_as({"signature": "s", "actions": ["bus.drop", "plant.short"]}, {"s": [lost]}) != "yes"


def test_the_needed_actions_of_a_row_are_among_its_accepted_ones(tmp_path):
    def write(**keys):
        path = tmp_path / "known.yaml"
        path.write_text(yaml.safe_dump({"schema": "xil.known-findings/1", "findings": [
            {"signature": "s", "reason": "r", **keys}]}), encoding="utf-8")
        return known_findings(path)

    assert write(with_actions=["a.x", "b.y"], needs_one_of=["a.x"]) == {
        "s": [Accepted(frozenset({"a.x", "b.y"}), (need("a.x"),))]}
    for keys in ({"needs_one_of": ["a.x"]}, {"with_actions": ["b.y"], "needs_one_of": ["a.x"]},
                 {"with_actions": ["b.y"], "needs_one_of": []}, {"with_actions": ["b.y"], "needs_one_of": [{"with": {}}]}):
        with pytest.raises(ValueError):
            write(**keys)


def test_a_second_campaign_on_the_same_folder_is_refused_and_a_dead_one_replaced(tmp_path):
    first = campaign(tmp_path, runs=1)
    with pytest.raises(CampaignError, match=f"process {os.getpid()}"):
        campaign(tmp_path, runs=1)
    lock = tmp_path / "state" / "lock.json"
    assert read(lock)["pid"] == os.getpid() and read(lock)["started"]
    first.run()
    assert not lock.exists()
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    lock.write_text(json.dumps({"pid": gone.pid, "started": "1"}), encoding="utf-8")
    assert campaign(tmp_path, runs=1).run()["runs"] == 2
    lock.write_text(json.dumps({"pid": os.getpid(), "started": "another process had this number"}), encoding="utf-8")
    assert campaign(tmp_path, runs=1).run()["runs"] == 3


def test_a_failure_that_only_one_run_showed_is_not_taken_as_known():
    """Kept world X, plain Y: the next future with Y still needs its plain run."""
    def made(signature):
        verdicts = (Verdict("o", Status.FAIL, 0, "m", signature),)
        return RunResult("s", "w", Status.FAIL, verdicts, frozenset(), signature, 1, 0.0, True)

    class Fake:
        sinks: list = []
        branched = iter(["o:x", "o:y"])

        def keep(self, scenario, at_ms):
            return None

        def run_from(self, kept, scenario):
            return made(next(self.branched))

        def discard(self, kept):
            pass

        def run(self, scenario):
            return made("o:y")

    sent = []
    rows = [from_dict({**FAILING, "seed": seed}).to_dict() for seed in (1, 2)]
    worker._branch(Fake(), {"scenarios": rows, "at_ms": 0, "known": [], "verify": False}, sent.append,
                   threading.Event())
    parts = [payload[1] for kind, payload in sent if kind == "part"]
    assert len(parts) == 2 and all("second" in part for part in parts)


def test_every_unconfirmed_signature_is_counted_and_listed(tmp_path, capsys):
    registry.register("engine", "sometimes", "xil.tests.test_explore:SometimesEngine")
    status = campaign(tmp_path, engine="sometimes", seeds=seeded(tmp_path, from_dict(FAILING)), runs=1,
                      allow_wall_clock=True).run()
    assert status["unconfirmed_signatures"] == {DEFECT: 1} and status["counts"]["unconfirmed"] == 1
    again = campaign(tmp_path, engine="sometimes", runs=1, allow_wall_clock=True).run()
    assert again["unconfirmed_signatures"][DEFECT] >= 1
    report(["--state", str(tmp_path / "state")])
    assert DEFECT in capsys.readouterr().out


def test_unconfirmed_signatures_beside_a_confirmed_one_are_counted(tmp_path):
    search = campaign(tmp_path, runs=1)

    def outcome(*signatures):
        rows = [{"signature": s, "oracle": "o", "message": "m", "requirement": "", "t_us": 0, "reason": "m"}
                for s in signatures]
        return {"status": "fail", "failures": rows, "features": [], "trace_hash": "h", "simulated_us": 1,
                "reproducible": False, "bindings": {}, "programs": {}}

    search._triage(from_dict(FAILING), outcome("o:p", "o:q"), outcome("o:p"))
    assert search.counts["unconfirmed"] == 1 and search.unconfirmed == {"o:q": 1}
    assert list(search.findings.rows) == ["o:p"]


@pytest.mark.parametrize("seed", range(5))
def test_a_full_parent_is_still_changed(seed):
    mutator = Mutator(SPACE, random.Random(seed), settle_ms=300, window_ms=5000)
    steps = [{"at_ms": 300 + 100 * n, "do": "driver.pedal", "with": {"pct": 50}} for n in range(12)]
    parent = from_dict({**FAILING, "duration_ms": 5300, "steps": steps})
    for make in (lambda: mutator.mutate(parent), lambda: mutator.future(parent, 300)):
        made = [make() for _ in range(600)]
        assert sum(child.steps == parent.steps for child in made) < 30
        assert all(len(child.steps) <= 12 for child in made)


def test_shrinking_leaves_one_worker_time_to_explore(tmp_path):
    class Slot:
        number = 0

    class Pool:
        def __init__(self):
            self.sent = []

        def idle(self):
            return [Slot()]

        def send(self, slot, job):
            self.sent.append(job["kind"])

    search = campaign(tmp_path, runs=1000)
    search._started, search._session_runs = time.monotonic(), 0
    search.shrinks.extend((f"o:{n}", from_dict(FAILING)) for n in range(3))
    pool = Pool()
    for _ in range(45):
        search._dispatch(pool)
    assert pool.sent.count("shrink") == 3 and pool.sent[0] == "shrink"
    assert pool.sent[1:21] == ["run"] * 20


def test_damaged_scenario_files_are_skipped_and_named(tmp_path, capsys):
    campaign(tmp_path, bug=True, seeds=seeded(tmp_path, from_dict(FAILING)), runs=1).run()
    state = tmp_path / "state"
    (state / "corpus" / "broken.yaml").write_text("schema: xil.scen", encoding="utf-8")
    (state / "corpus" / "empty.yaml").write_text("", encoding="utf-8")
    folder, row = finding(tmp_path, DEFECT)
    (folder / "scenario.yaml").write_text("", encoding="utf-8")
    (folder / "finding.json").write_text(json.dumps({**row, "shrunk": False}), encoding="utf-8")
    other = state / "findings" / "0000"
    other.mkdir()
    (other / "finding.json").write_text("{", encoding="utf-8")
    status = campaign(tmp_path, bug=True, runs=1).run()
    assert by_signature(status)[DEFECT]["shrunk"]
    error = capsys.readouterr().err
    assert "broken.yaml" in error and "empty.yaml" in error and "0000" in error


def test_a_campaign_that_dies_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr("xil.explore.campaign.MAX_ENGINE_FAILURES_IN_A_ROW", 1)
    registry.register("engine", "raise", "xil.tests.test_explore:RaiseEngine")
    search = campaign(tmp_path, engine="raise", seeds=seeded(tmp_path, from_dict({**FAILING, "seed": 666})), runs=5)
    with pytest.raises(CampaignError):
        search.run()
    status = read(tmp_path / "state" / "status.json")
    assert status["state"] == "failed" and "engine broke" in status["error"]


class UnevenEngine(FlakyEngine):
    """Says itself that two equal runs can differ."""

    reproducible = False


def test_an_engine_that_says_it_is_not_reproducible_gives_no_such_finding(tmp_path):
    registry.register("engine", "uneven", "xil.tests.test_explore:UnevenEngine")
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    dump(from_dict(FAILING), seeds / "a.yaml")
    status = campaign(tmp_path, engine="uneven", seeds=seeds, runs=1).run()
    assert [row["kind"] for row in status["findings"]] == [] and status["counts"]["unconfirmed"] == 1


# ---- an engine failure counts when it repeats: a host that stalls once must not make a finding ----


class OnceEngine(ToyEngine):
    """The first start of each seed from 600 on fails: the host, not the system. A file remembers it across workers."""

    def __init__(self, folder=None, bug=False):
        super().__init__(folder, bug)
        self.folder = folder

    def start(self, nodes, probes, seed):
        if seed >= 600:
            marker = self.folder / f"started-{seed}"
            first = not marker.exists()
            with marker.open("a") as file:
                file.write("x")
            if first:
                self.fail()
        super().start(nodes, probes, seed)


class HangOnceEngine(OnceEngine):
    def fail(self):
        time.sleep(60)


class RaiseOnceEngine(OnceEngine):
    def fail(self):
        raise RuntimeError("no answer: the program hangs")


class CountedHangEngine(OnceEngine):
    def fail(self):
        """Never once only: see start."""

    def start(self, nodes, probes, seed):
        if seed >= 600:
            with (self.folder / f"started-{seed}").open("a") as file:
                file.write("x")
            time.sleep(60)
        ToyEngine.start(self, nodes, probes, seed)


def once(tmp_path, engine, seeds, **options):
    registry.register("engine", engine.__name__, f"xil.tests.test_explore:{engine.__name__}")
    scenarios = [from_dict({**FAILING, "seed": seed}) for seed in seeds]
    search = campaign(tmp_path, engine=engine.__name__, seeds=seeded(tmp_path, *scenarios), **options)
    return search.run(), scenarios


@pytest.mark.parametrize("engine, signature", [(HangOnceEngine, "engine:hang"),
                                               (RaiseOnceEngine, "engine:RuntimeError:no answer: the program hangs")])
def test_an_engine_failure_that_does_not_repeat_is_unconfirmed_and_its_scenario_kept(tmp_path, engine, signature):
    status, [scenario] = once(tmp_path, engine, [666], runs=1, run_timeout_s=3)
    assert status["findings"] == [] and status["runs"] == 1
    assert status["counts"]["engine"] == 0 and status["counts"]["unconfirmed"] == 1 and status["counts"]["pass"] == 1
    assert status["unconfirmed_signatures"] == {signature: 1}
    assert load(tmp_path / "state" / "unconfirmed" / f"{scenario.id}.json").id == scenario.id


def test_a_program_that_hangs_again_is_a_finding_after_two_runs(tmp_path):
    status, [scenario] = once(tmp_path, CountedHangEngine, [666], runs=1, run_timeout_s=3)
    assert [(row["signature"], row["count"]) for row in status["findings"]] == [("engine:hang", 1)]
    assert status["runs"] == 1 and status["counts"]["engine"] == 1
    assert (tmp_path / "started-666").read_text() == "xx"


def test_many_stalls_at_once_do_not_end_the_campaign(tmp_path, monkeypatch):
    monkeypatch.setattr("xil.explore.campaign.MAX_ENGINE_FAILURES_IN_A_ROW", 2)
    status, _ = once(tmp_path, RaiseOnceEngine, [666, 667, 668, 669], runs=4)
    assert status["state"] == "stopped" and status["findings"] == [] and status["counts"]["unconfirmed"] == 4


def test_driving_the_vehicle_is_no_shared_cause_of_a_further_occurrence():
    known = {"s": [Accepted(frozenset({"driver.pedal", "env.grade", "plant.motor_temp"}))]}
    row = {"signature": "s", "actions": ["driver.pedal", "plant.motor_temp"]}
    for more in (["driver.pedal", "plant.stall"], ["driver.pedal", "env.grade", "node.kill"], ["driver.pedal"]):
        assert known_as({**row, "more_actions": [more]}, known) == "known signature, new cause", more
    assert known_as({**row, "more_actions": [["driver.pedal", "node.kill", "plant.motor_temp"]]}, known) == "yes"
    assert known_as({"signature": "s", "actions": ["driver.pedal"], "more_actions": [["driver.pedal"]]},
                    {"s": [Accepted(frozenset({"driver.pedal"}))]}) == "yes"


def test_the_shared_start_of_kept_worlds_is_counted_once(tmp_path):
    seen, batches = [], []
    search = campaign(tmp_path, futures=4, runs=8, on_run=lambda scenario, outcome: seen.append(outcome))
    made = search._batch
    search._batch = lambda: batches.append(made()) or batches[-1]
    status = search.run()
    assert status["branching"]["branched_runs"] == 8 and len(batches) == 2
    plain = sum(o["second"]["simulated_us"] for o in seen if "second" in o)
    repeated = sum(3 * batch["at_ms"] * 1000 for batch in batches)
    assert repeated and search.simulated_us == sum(o["simulated_us"] for o in seen) + plain - repeated


def test_a_command_names_files_of_the_repository_relative_to_it(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    findings = Findings(tmp_path / "findings", repo / "xil" / "profiles" / "zonal_vehicle" / "worlds" / "sil.yaml")
    command = findings.command("o:x")
    assert command.endswith("--world xil/profiles/zonal_vehicle/worlds/sil.yaml")
    assert (tmp_path / "findings").as_posix() in command


def test_a_campaign_with_an_unknown_commit_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("xil.explore.campaign.commit_id", lambda: "")
    campaign(tmp_path, runs=1).run()
    assert "XIL_COMMIT" in capsys.readouterr().err
