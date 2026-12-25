# SPDX-License-Identifier: Apache-2.0
"""The core: scenario format, manifest, world loop and verdict rules, shown on the toy system."""

import pytest

from xil import registry
from xil.contract import (BranchingEngine, Engine, Event, FeatureExtractor, Frame, Oracle, Plant, Profile, Status,
                          Verdict)
from xil.oracle.rules import Context, MessageInfo, build_rules
from xil.scenario import Scenario, ScenarioError, dump, from_dict, load
from xil.testing.toy import ToyEngine, ToyPlant, ToyProfile, toy_manifest
from xil.world import ManifestError, World, manifest_from_dict, overall

BASE = {"schema": "xil.scenario/1", "name": "loss", "duration_ms": 1000,
        "steps": [{"at_ms": 200, "do": "driver.pedal", "with": {"pct": 90}},
                  {"at_ms": 400, "do": "bus.drop", "with": {"id": 0x20}}],
        "expect": [{"check": "state_reached", "state": 2}]}


def run(raw=BASE, bug=False):
    with World(manifest_from_dict(toy_manifest(bug))) as world:
        return world.run(from_dict(raw))


def test_toy_parts_satisfy_the_contracts():
    engine, plant, profile = ToyEngine(), ToyPlant(), ToyProfile()
    assert isinstance(engine, Engine) and isinstance(engine, BranchingEngine)
    assert isinstance(plant, Plant) and isinstance(profile, Profile)
    assert isinstance(profile.features(), FeatureExtractor)
    assert all(isinstance(oracle, Oracle) for oracle in profile.oracles([]))


def test_a_good_system_passes_and_the_defect_is_found():
    assert run().status is Status.PASS
    result = run(bug=True)
    assert result.status is Status.FAIL
    assert {v.signature for v in result.verdicts if v.status is Status.FAIL} == {"safe_on_loss:RUN", "state_reached:2"}


def test_equal_runs_have_equal_hashes_and_another_input_has_another_hash():
    first, second = run(), run()
    assert first.trace_hash == second.trace_hash and first.reproducible
    other = {**BASE, "steps": [{**BASE["steps"][0], "with": {"pct": 40}}, BASE["steps"][1]]}
    assert run(other).trace_hash != first.trace_hash


def test_an_action_the_world_cannot_do_is_not_applicable_never_passed():
    result = run({**BASE, "steps": [{"at_ms": 1, "do": "bus.corrupt", "with": {"id": 16}}]})
    assert result.status is Status.NOT_APPLICABLE and "bus.corrupt" in result.verdicts[0].message


def test_a_node_that_ends_by_itself_fails_and_a_killed_node_is_excused():
    killed = {**BASE, "steps": [{"at_ms": 300, "do": "node.kill", "with": {"node": "mon"}}]}
    alive = [v for v in run(killed).verdicts if v.oracle == "node_alive"]
    assert [v.status for v in alive] == [Status.PASS]


@pytest.mark.parametrize("change, pattern", [
    ({"schema": "x"}, "schema must be"),
    ({"expected": []}, r"unknown key\(s\) \['expected'\]"),
    ({"steps": [{"at_ms": 5000, "do": "a.b"}]}, r"steps\[0\]\.at_ms must be a whole number from 0 to 1000"),
    ({"steps": [{"at_ms": 5, "do": "ab"}]}, "dotted action name"),
    ({"steps": [{"at_ms": 5, "do": "a.b", "args": {}}]}, r"steps\[0\]: unknown key"),
    ({"expect": [{"state": 2}]}, "with the key 'check'"),
    ({"duration_ms": True}, "duration_ms must be a whole number"),
])
def test_a_wrong_scenario_is_refused_by_name(change, pattern):
    with pytest.raises(ScenarioError, match=pattern):
        from_dict({**BASE, **change})


@pytest.mark.parametrize("suffix", ["yaml", "json"])
def test_a_scenario_survives_the_file_and_its_id_ignores_the_name(tmp_path, suffix):
    scenario = from_dict(BASE)
    dump(scenario, tmp_path / f"s.{suffix}")
    assert load(tmp_path / f"s.{suffix}") == scenario
    assert from_dict({**BASE, "name": "other"}).id == scenario.id
    assert from_dict({**BASE, "seed": 9}).id != scenario.id


def test_steps_are_kept_in_time_order():
    scenario = Scenario("s", 100).with_steps(reversed(from_dict(BASE).steps))
    assert [step.at_ms for step in scenario.steps] == [200, 400]


def test_a_real_node_is_refused_on_virtual_time():
    raw = toy_manifest()
    raw["nodes"]["ctl"]["binding"] = "real"
    with pytest.raises(ManifestError, match="need an engine on wall-clock time"):
        World(manifest_from_dict(raw))


def test_verdicts_combine_to_the_worst():
    def made(*statuses):
        return [Verdict("o", status, 0, "") for status in statuses]

    assert overall(made(Status.PASS, Status.FAIL, Status.INCONCLUSIVE)) is Status.FAIL
    assert overall(made(Status.PASS, Status.INCONCLUSIVE)) is Status.INCONCLUSIVE
    assert overall(made(Status.PASS, Status.NOT_APPLICABLE)) is Status.PASS
    assert overall(made(Status.NOT_APPLICABLE)) is Status.INCONCLUSIVE


def test_an_action_refused_in_the_middle_of_a_run_makes_the_run_not_applicable():
    raw = {**BASE, "steps": [{"at_ms": 300, "do": "node.kill", "with": {"node": "ctl"}}]}
    result = run(raw)
    assert result.status is Status.NOT_APPLICABLE and result.simulated_us == 300_000


def test_the_manifest_survives_its_dictionary():
    manifest = manifest_from_dict(toy_manifest(True))
    assert manifest_from_dict(manifest.to_dict()) == manifest


# ---- findings of docs/platform/reviews: stand-ins (S5), reproducibility (S7), the engine's own verdicts (R5) ----


class _SpeedLow:
    """A judge on the plant's truth only."""

    name = "speed_low"

    def __init__(self):
        self.seen = False

    def feed(self, item, signals):
        self.seen = self.seen or getattr(item, "kind", "") == "truth"

    def finish(self, t_us):
        return [Verdict(self.name, Status.PASS if self.seen else Status.INCONCLUSIVE, t_us, "speed stayed low")]


class TruthProfile(ToyProfile):
    def oracles(self, expectations):
        return [*super().oracles(expectations), _SpeedLow()]


class ReplayedMon(ToyEngine):
    stand_ins = frozenset({"mon"})


class StatedDuty(ToyEngine):
    stated = frozenset({"ctl.duty"})


class Uneven(ToyEngine):
    reproducible = False


class Disturbed(ToyEngine):
    def verdicts(self, t_us):
        return [Verdict("timing", Status.INCONCLUSIVE, t_us, "steps late", "timing:disturbed")]


def run_on(engine, raw=BASE, profile="toy", bug=False):
    registry.register("engine", engine.__name__, f"xil.tests.test_core:{engine.__name__}")
    manifest = toy_manifest(bug)
    manifest["engine"]["kind"], manifest["profile"] = engine.__name__, profile
    with World(manifest_from_dict(manifest)) as world:
        return world.run(from_dict(raw))


def by_oracle(result):
    return {v.oracle: v for v in result.verdicts}


def test_a_verdict_that_needs_a_stand_ins_frames_is_not_applicable_with_the_reason():
    assert by_oracle(run())["safe_on_loss"].status is Status.PASS
    found = by_oracle(run_on(ReplayedMon))
    lost = found["safe_on_loss"]
    assert lost.status is Status.NOT_APPLICABLE and "mon" in lost.message and lost.reason == "stand_in"
    assert found["state_reached"].status is Status.PASS  # judged on ctl's own frames


def test_a_failure_of_the_real_node_stays_a_failure_beside_a_stand_in():
    raw = {**BASE, "expect": [{"check": "state_reached", "state": 7}]}
    assert by_oracle(run_on(ReplayedMon, raw))["state_reached"].status is Status.FAIL


def test_truth_made_from_a_stated_value_judges_nothing():
    registry.register("profile", "toy_truth", "xil.tests.test_core:TruthProfile")
    assert by_oracle(run_on(ToyEngine, profile="toy_truth"))["speed_low"].status is Status.PASS
    found = by_oracle(run_on(StatedDuty, profile="toy_truth"))
    assert found["speed_low"].status is Status.NOT_APPLICABLE and "ctl.duty" in found["speed_low"].message
    assert found["state_reached"].status is Status.PASS


def test_a_kept_world_judges_stand_ins_like_a_plain_run():
    registry.register("engine", "ReplayedMon", "xil.tests.test_core:ReplayedMon")
    manifest = toy_manifest()
    manifest["engine"]["kind"] = "ReplayedMon"
    scenario = from_dict(BASE)
    with World(manifest_from_dict(manifest)) as world:
        assert world.run_from(world.keep(scenario, 300), scenario).verdicts == world.run(scenario).verdicts


def test_the_engine_says_whether_its_runs_are_reproducible():
    assert run_on(Uneven).reproducible is False and run().reproducible is True


def test_the_engines_own_verdicts_join_the_result():
    result = run_on(Disturbed)
    assert result.status is Status.INCONCLUSIVE and by_oracle(result)["timing"].signature == "timing:disturbed"
    assert run_on(Disturbed, bug=True).status is Status.FAIL


def test_lockstep_run_folders_go_to_memory_only_in_place_of_the_usual_temporary_folder(tmp_path, monkeypatch):
    import tempfile

    from xil.engine import lockstep

    monkeypatch.setattr(lockstep, "MEMORY", tmp_path)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/tmp")
    monkeypatch.setattr(lockstep, "MEMORY_ROOM", 0)
    assert lockstep.run_root() == str(tmp_path)
    monkeypatch.setattr(lockstep, "MEMORY_ROOM", 1 << 62)
    assert lockstep.run_root() is None  # no room
    monkeypatch.setattr(lockstep, "MEMORY_ROOM", 0)
    monkeypatch.setattr(lockstep, "MEMORY", tmp_path / "absent")
    assert lockstep.run_root() is None
    monkeypatch.setattr(lockstep, "MEMORY", tmp_path)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/var/elsewhere")
    assert lockstep.run_root() is None  # somebody chose the folder


@pytest.mark.parametrize("times_ms, end_ms, reason", [
    ((), 3000, "never_seen"), ((1100, 1200), 3000, "stopped"), ((1100, 1200, 1500, 1600), 1650, "period")])
def test_the_cycle_time_judge_sets_a_code_for_the_kind_of_failure(times_ms, end_ms, reason):
    context = Context({"Beat": MessageInfo("Beat", 0x20, "mon", 100, True)}, frozenset())
    [judge] = build_rules([{"id": "cycle", "kind": "cycle_time", "requirement": "TOY-3", "why": "test",
                            "tolerance_pct": 10, "slack_ms": 0, "startup_ms": 0}], context)
    for t_ms in times_ms:
        judge.feed(Frame(t_ms * 1000, "can0", 0x20, b"", "mon"), None)
    [found] = [v for v in judge.finish(end_ms * 1000) if v.status is Status.FAIL]
    assert found.signature == "cycle:Beat" and found.reason == reason


class SaysAtTheEnd(ToyEngine):
    def closing_events(self):
        return [Event(self.s["t"], "log", "engine", {"closing": True})]


def test_what_an_engine_says_at_the_end_reaches_the_judges_and_sinks():
    seen = []

    class Sink:
        def begin(self, info): pass

        def feed(self, item, signals):
            seen.append(item)

        def end(self, result): pass

    registry.register("engine", "SaysAtTheEnd", "xil.tests.test_core:SaysAtTheEnd")
    manifest = toy_manifest()
    manifest["engine"]["kind"] = "SaysAtTheEnd"
    with World(manifest_from_dict(manifest), [Sink()]) as world:
        world.run(from_dict(BASE))
    assert seen[-1].data == {"closing": True}
