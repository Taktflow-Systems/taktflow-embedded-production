# SPDX-License-Identifier: Apache-2.0
"""Absence checks about stand-ins: a pass about a node that does not run is not_applicable."""

import pytest

from xil import registry
from xil.contract import Frame, Status
from xil.oracle.rules import Context, Held, MessageInfo, RuleError, build_rules
from xil.scenario import from_dict
from xil.testing.toy import CTL, MON, ToyEngine, ToyProfile, toy_manifest
from xil.world import World, manifest_from_dict

CONTEXT = Context({"Control": MessageInfo("Control", CTL, "CTL", 10), "Heartbeat": MessageInfo("Heartbeat", MON, "MON", 50),
                   "Alarm": MessageInfo("Alarm", 0x30, "MON"), "Fault": MessageInfo("Fault", 0x31, "CTL")},
                  frozenset({"Ctl.State", "Ctl.Duty"}))
IDLE = {"id": "rest", "kind": "idle_input", "requirement": "TOY-2", "why": "test", "stimulus": "driver.pedal",
        "argument": "pct", "signal": "Ctl.Duty", "settle_ms": 10}


def _absent(row):
    banned = CONTEXT.message(row["message"], "expect").id
    return Held("frame_absent", row["message"],
                lambda item, signals: (item.id != banned, item.id) if isinstance(item, Frame) else None)


def _quiet(row):
    return Held("no_dtc", "trouble codes", lambda item, signals: (True, None) if isinstance(item, Frame) else None)


class AbsenceProfile(ToyProfile):
    rules = [IDLE]

    def oracles(self, expectations):
        build = {"frame_absent": _absent, "no_dtc": _quiet}
        for row in expectations:
            assert "about" not in row, "the world takes this key itself"
        return [*super().oracles([]), *build_rules(self.rules, CONTEXT),
                *(build[row["check"]](row) for row in expectations)]


class AboutProfile(AbsenceProfile):
    rules = [{**IDLE, "about": ["mon"]}]


class ReplayedMon(ToyEngine):
    stand_ins = frozenset({"mon"})


def run(expect, engine=ReplayedMon, profile=AbsenceProfile):
    registry.register("engine", engine.__name__, f"xil.tests.test_stand_ins:{engine.__name__}")
    registry.register("profile", profile.__name__, f"xil.tests.test_stand_ins:{profile.__name__}")
    manifest = toy_manifest()
    manifest["engine"]["kind"], manifest["profile"] = engine.__name__, profile.__name__
    scenario = from_dict({"schema": "xil.scenario/1", "name": "quiet", "duration_ms": 500, "steps": [], "expect": expect})
    with World(manifest_from_dict(manifest)) as world:
        result = world.run(scenario)
        assert world.run_from(world.keep(scenario, 200), scenario).verdicts == result.verdicts
        return result


def found(result, oracle):
    return [v for v in result.verdicts if v.oracle == oracle]


@pytest.mark.parametrize(("row", "status"), [
    ({"check": "frame_absent", "message": "Alarm"}, Status.NOT_APPLICABLE),
    ({"check": "frame_absent", "message": "Fault"}, Status.PASS),
    ({"check": "frame_absent", "message": "Fault", "about": ["mon"]}, Status.NOT_APPLICABLE),
    ({"check": "no_dtc"}, Status.NOT_APPLICABLE),
    ({"check": "no_dtc", "about": ["CTL"]}, Status.PASS),
    ({"check": "no_dtc", "about": ["ctl", "mon"]}, Status.NOT_APPLICABLE),
    ({"check": "no_dtc", "about": ["Fault"]}, Status.PASS),
    ({"check": "no_dtc", "about": "Alarm"}, Status.NOT_APPLICABLE),
])
def test_an_absence_about_a_stand_in_is_not_applicable(row, status):
    [verdict] = found(run([row]), row["check"])
    assert verdict.status is status
    if status is Status.NOT_APPLICABLE:
        assert verdict.reason == "stand_in" and "mon" in verdict.message


def test_without_stand_ins_an_absence_check_passes():
    result = run([{"check": "no_dtc"}, {"check": "frame_absent", "message": "Alarm", "about": ["mon"]}], ToyEngine)
    assert [v.status for v in found(result, "no_dtc") + found(result, "frame_absent")] == [Status.PASS] * 2
    assert found(result, "node_alive")[0].message == "every node kept running"


def test_a_standing_rule_can_name_what_it_is_about():
    assert found(run([]), "rest")[0].status is Status.PASS
    [verdict] = found(run([], profile=AboutProfile), "rest")
    assert verdict.status is Status.NOT_APPLICABLE and verdict.reason == "stand_in" and "mon" in verdict.message
    assert found(run([], ToyEngine, AboutProfile), "rest")[0].status is Status.PASS


def test_node_alive_says_that_it_did_not_judge_the_stand_ins():
    [verdict] = found(run([]), "node_alive")
    assert verdict.status is Status.PASS and "not judged" in verdict.message and "mon" in verdict.message


@pytest.mark.parametrize("about", [["nobody"], [], 3])
def test_a_wrong_name_is_refused_before_the_run(about):
    with pytest.raises(RuleError, match="about"):
        run([{"check": "no_dtc", "about": about}])


def test_a_standing_rule_refuses_an_unknown_name():
    with pytest.raises(RuleError, match="about"):
        build_rules([{**IDLE, "about": ["nobody"]}], CONTEXT)
