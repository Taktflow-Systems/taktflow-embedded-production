# SPDX-License-Identifier: Apache-2.0
"""Rules and expectations of the zonal vehicle on made streams: pass, fail and not observed."""

import re
from dataclasses import replace

import pytest

from gateway.lib.dbc_encoder import CanEncoder, crc8_j1850
from xil.contract import Event, Frame, Oracle, Status
from xil.oracle import rules as engine
from xil.oracle.rules import RuleError, TransitionTable, build_rules
from xil.profiles.zonal_vehicle import oracles
from xil.profiles.zonal_vehicle.vsm import REPO, SOURCE, StateMachineError, read_state_machine

CTX = oracles.context()
SPECS = {spec["id"]: spec for spec in oracles.document()["rules"]}
PASS, FAIL, OPEN, NA = Status.PASS, Status.FAIL, Status.INCONCLUSIVE, Status.NOT_APPLICABLE
INIT, RUN, DEGRADED, LIMP, SAFE_STOP, SHUTDOWN = range(6)


def frame(t_ms, message, src=None, data=b"", **values):
    info = CTX.messages[message]
    source = info.sender.lower() if src is None else src
    return Frame(int(t_ms * 1000), "can0", info.id, data, source), {f"{message}.{k}": v for k, v in values.items()}


def truth(t_ms, **values):
    return Event(int(t_ms * 1000), "truth", "plant", values), None


def stimulus(t_ms, action, for_ms=0, **args):
    return Event(int(t_ms * 1000), "stimulus", "scenario", {"action": action, "args": args, "for_ms": for_ms}), None


def mode(t_ms, value, **kwargs):
    return frame(t_ms, "Vehicle_State", Mode=value, **kwargs)


def play(judge, items, end_ms):
    for item, signals in sorted(items, key=lambda pair: pair[0].t_us):
        judge.feed(item, signals)
    return judge.finish(int(end_ms * 1000))


def rule(name, items, end_ms, ctx=CTX):
    verdicts = play(build_rules([SPECS[name]], ctx)[0], items, end_ms)
    statuses = {verdict.status for verdict in verdicts}
    return FAIL if FAIL in statuses else OPEN if OPEN in statuses else PASS if PASS in statuses else NA


def expect(row, items, end_ms):
    judge = oracles.build([row])[-1]
    assert isinstance(judge, Oracle)
    return play(judge, items, end_ms)[0].status


def every(step_ms, end_ms, make, start_ms=0):
    return [make(t) for t in range(start_ms, end_ms, step_ms)]


ENCODER = CanEncoder(str(oracles.DBC))


def protected(message, count, step_ms=10, src=None, start_ms=0):
    ENCODER._alive_counters.clear()
    names = [s.name for s in ENCODER.db.get_message_by_name(message).signals if "E2E_" not in s.name]
    out = []
    for index in range(count):
        data = ENCODER.encode(message, {name: 0 for name in names})
        out.append(frame(start_ms + index * step_ms, message, src=src, data=data))
    return out


CYCLIC = [info for name, info in CTX.messages.items()
          if info.cyclic and info.period_ms and name not in SPECS["cycle_time"].get("ignore", [])]


def all_cyclic(end_ms, without=(), start_ms=0):
    """Every cyclic message of the vehicle on its own period."""
    return [frame(t, info.name) for info in CYCLIC if info.name not in without
            for t in range(start_ms, end_ms, info.period_ms)]


def reaction_streams(spec):
    """Pass, fail and open streams of a reaction rule, derived from its trigger."""
    trigger, limit = spec["trigger"], spec["limit_ms"]
    base = [mode(900, RUN), truth(900, relay_closed=1, drive_torque_nm=5.0, motor_current_ma=0, motor_temp_c=20)]
    start, end_open = 1000, 1000 + limit - 5
    if "loss" in trigger:
        start_items = [frame(t, trigger["loss"]) for t in (900, 950, 1000)]
        end_open = 1090
    elif "stimulus" in trigger:
        start_items = [stimulus(start, trigger["stimulus"], **trigger.get("with", {}))]
    elif "message" in trigger:
        start_items = [frame(start, trigger["message"])]
    else:
        when = trigger["when"]
        key, value = when["signal"], when.get("eq", when.get("ge", when.get("gt", 0) + 1))
        value = 2 if "ne" in when else value
        hold = trigger.get("hold_ms", 0)
        if key.startswith("truth."):
            start_items = [truth(start + t, **{key[6:]: value}) for t in (0, hold)]
        else:
            start_items = [frame(start, key.split(".")[0], **{key.split(".")[1]: value})]
    response = truth(start + limit - 10, relay_closed=0, drive_torque_nm=0.0)
    return {PASS: (base + start_items + [response], 2000),
            FAIL: (base + start_items + [truth(start + limit + 100, relay_closed=1, drive_torque_nm=5.0)], 2000),
            OPEN: (base + start_items, end_open),
            NA: (base, 960)}


def forbidden_streams(spec):
    if spec["id"] == "no_torque_with_open_relay":
        enter, stay = [truth(100, relay_closed=0, drive_torque_nm=0.0)], [truth(200, relay_closed=0,
                                                                                drive_torque_nm=0.0)]
        bad, idle = truth(200, relay_closed=0, drive_torque_nm=1.0), [truth(100, relay_closed=1, drive_torque_nm=1.0)]
    else:
        enter, stay = [mode(100, SAFE_STOP)], [truth(200, drive_torque_nm=0.0)]
        bad, idle = truth(200, drive_torque_nm=1.0), [mode(100, RUN), truth(200, drive_torque_nm=1.0)]
    return {PASS: (enter + stay, 300), FAIL: (enter + [bad], 300), OPEN: (enter, 105), NA: (idle, 300)}


def other_streams(name):
    relay = [truth(t, relay_closed=1, motor_rpm=1500) for t in range(1000, 1300, 10)]
    if name == "state_transitions":
        return {PASS: ([mode(0, INIT), mode(10, RUN)], 20), FAIL: ([mode(0, INIT), mode(10, LIMP)], 20),
                OPEN: ([], 20), NA: ([mode(0, RUN), mode(10, RUN)], 20)}
    if name == "relay_status_agrees":
        def status(value):
            return relay + [frame(1200, "SC_Status", RelayEnergized=value)]
        return {PASS: (status(1), 1300), FAIL: (status(0), 1300), OPEN: (relay, 1300)}
    if name == "motor_speed_agrees":
        def speed(rows, value):
            return rows + [frame(1200, "Motor_Status", MotorSpeed_RPM=value)]
        still = [truth(t, motor_rpm=0) for t in range(1000, 1300, 10)]
        return {PASS: (speed(relay, 1450), 1300), FAIL: (speed(relay, 0), 1300), OPEN: (relay, 1300),
                NA: (speed(still, 0), 1300)}
    if name == "cycle_time":
        beat = every(50, 2000, lambda t: frame(t, "CVC_Heartbeat"))
        rest = all_cyclic(2000, without=("CVC_Heartbeat",))
        gap = beat[:30] + beat[32:]
        return {PASS: (rest + beat, 2000), FAIL: (rest + gap, 2000), OPEN: (beat[:5], 250)}
    if name == "e2e_protection":
        good = protected("Vehicle_State", 20)
        return {PASS: (good, 200), FAIL: (good[:5] + good[6:], 200), OPEN: ([], 200)}
    assert name == "frame_sender"
    return {PASS: ([mode(0, RUN)], 10), FAIL: ([mode(0, RUN, src="fzc")], 10), OPEN: ([], 10),
            NA: ([mode(0, RUN, src="")], 10)}


def streams(name):
    spec = SPECS[name]
    if spec["kind"] == "reaction":
        return reaction_streams(spec)
    return forbidden_streams(spec) if spec["kind"] == "forbidden_while" else other_streams(name)


CASES = [(name, status) for name in SPECS for status in streams(name)]


@pytest.mark.parametrize("name, status", CASES, ids=[f"{n}-{s.value}" for n, s in CASES])
def test_every_vehicle_rule_judges_its_streams(name, status):
    items, end_ms = streams(name)[status]
    assert rule(name, items, end_ms) is status


def test_every_rule_can_pass_fail_and_stay_unjudged():
    for name in SPECS:
        assert {PASS, FAIL, OPEN} <= set(streams(name)), name


def test_a_failure_names_the_rule_and_carries_no_time():
    for start in (1000, 3000):
        judge = build_rules([SPECS["state_transitions"]], CTX)[0]
        verdict = play(judge, [mode(start, INIT), mode(start + 10, LIMP)], start + 20)[0]
        assert verdict.signature == "state_transitions:INIT>LIMP" and verdict.requirement == "SSR-CVC-016"
        assert verdict.evidence == {"from": INIT, "to": LIMP}


def test_a_late_response_fails_and_an_early_one_is_measured():
    base = [mode(900, RUN), stimulus(1000, "driver.estop", active=True)]
    judge = build_rules([SPECS["emergency_stop_request"]], CTX)[0]
    assert play(judge, base + [mode(1040, SAFE_STOP)], 1200)[0].evidence == {"worst_ms": 40}
    assert rule("emergency_stop_request", base + [mode(1150, SAFE_STOP)], 1200) is FAIL


def test_a_fault_while_already_safe_is_not_judged():
    items = [mode(900, RUN), truth(900, relay_closed=0), stimulus(1000, "driver.estop", active=True)]
    assert rule("emergency_stop_request", items, 2000) is NA


def test_one_lost_heartbeat_is_not_a_loss_but_a_silence_is_judged_from_the_last_frame():
    base = [mode(0, RUN), truth(0, relay_closed=1)]
    beats = [frame(t, "FZC_Heartbeat") for t in (50, 100, 200, 250)]
    assert rule("fzc_heartbeat_loss", base + beats, 260) is NA
    silent = base + beats[:2] + [truth(230, relay_closed=0)]
    assert rule("fzc_heartbeat_loss", silent, 400) is FAIL


def test_releasing_the_emergency_stop_asks_for_no_safe_state():
    items = [mode(900, RUN), stimulus(1000, "driver.estop", active=False), mode(1500, RUN)]
    assert rule("emergency_stop_request", items, 2000) is NA


def test_a_test_frame_answers_nothing_and_is_not_judged():
    items = [mode(900, RUN), stimulus(1000, "driver.estop", active=True), mode(1010, SAFE_STOP, src="test")]
    assert rule("emergency_stop_request", items, 2000) is FAIL
    assert rule("state_transitions", [mode(0, INIT), mode(10, LIMP, src="test")], 20) is NA


@pytest.mark.parametrize("action, args", [("bus.drop", {"id": 0x100}), ("bus.corrupt", {"id": "0x100"}),
                                          ("node.restart", {"node": "cvc"}), ("node.freeze", {"node": "cvc"})])
def test_frames_a_stimulus_disturbs_are_excused(action, args):
    good = protected("Vehicle_State", 20)
    holed = good[:5] + good[8:]
    assert rule("e2e_protection", holed, 200) is FAIL
    assert rule("e2e_protection", holed + [stimulus(45, action, for_ms=40, **args)], 200) is PASS
    until_kill = [pair for pair in all_cyclic(2000) if pair[0].t_us < 1_400_000 or pair[0].src != "cvc"]
    assert rule("cycle_time", until_kill + [stimulus(1400, "node.kill", node="cvc")], 2000) is not FAIL


def test_a_message_that_stops_fails_the_cycle_time():
    assert rule("cycle_time", every(50, 1500, lambda t: frame(t, "CVC_Heartbeat")), 2000) is FAIL


def world(*nodes):
    return Event(0, "world", "w", {"nodes": list(nodes)}), None


NODES = sorted({info.sender.lower() for info in CYCLIC})


def cycle_verdicts(items, end_ms):
    return play(build_rules([SPECS["cycle_time"]], CTX)[0], items, end_ms)


@pytest.mark.parametrize("known", [[], [world(*NODES)]], ids=["nodes-unknown", "nodes-known"])
def test_a_cyclic_message_that_never_appears_fails_and_is_named(known):
    items = known + all_cyclic(4000, without=("Motor_Current",))
    verdicts = cycle_verdicts(items, 4000)
    assert [(v.status, v.signature) for v in verdicts] == [(FAIL, "cycle_time:Motor_Current")]
    assert "never seen" in verdicts[0].message


@pytest.mark.parametrize("extra", [[world(*[n for n in NODES if n != "rzc"])],
                                   [world(*NODES), stimulus(0, "node.kill", node="rzc")]], ids=["absent", "killed"])
def test_a_sender_that_is_absent_or_killed_is_not_applicable_and_named(extra):
    silent = [info.name for info in CYCLIC if info.sender.lower() == "rzc"]
    verdicts = cycle_verdicts(extra + all_cyclic(4000, without=silent), 4000)
    assert {v.status for v in verdicts} == {PASS, NA}
    named = " ".join(v.message for v in verdicts if v.status is NA)
    assert all(name in named for name in silent)


def test_a_run_too_short_to_see_a_message_stays_open_and_names_it():
    verdicts = cycle_verdicts(all_cyclic(1001, without=("Motor_Current",)) + [world(*NODES)], 1001)
    assert FAIL not in {v.status for v in verdicts}
    assert any(v.status is OPEN and "Motor_Current" in v.message for v in verdicts)


def test_a_message_only_the_test_side_sends_has_not_appeared():
    items = all_cyclic(4000, without=("Motor_Current",)) + [frame(10, "Motor_Current", src="test")]
    assert rule("cycle_time", items, 4000) is FAIL


def test_the_checksum_is_the_one_of_the_encoder_and_the_safety_controller():
    table = engine._crc_table(0x1D)
    for data in (b"", b"\x00", bytes(range(8)), b"\xff" * 6):
        assert engine.crc8(data, table, 0xFF, 0xFF) == crc8_j1850(data)
    # SC_Status as sc_monitoring.c packs it: counter in the high nibble, data id 0, CRC over bytes 2, 3 and the id
    frames = [frame(100 * n, "SC_Status", data=bytes([(n % 16) << 4, crc8_j1850(b"\x01\x87\x00"), 1, 0x87]))
              for n in range(20)]
    assert rule("e2e_protection", frames, 2000) is PASS


def test_a_wrong_checksum_and_a_wrong_data_id_fail_per_message():
    good = protected("Vehicle_State", 3)
    for change in (lambda d: bytes([d[0], d[1] ^ 1]) + d[2:], lambda d: bytes([d[0] ^ 1]) + d[1:]):
        bad = good[:2] + [(replace(good[2][0], data=change(good[2][0].data)), good[2][1])]
        judge = build_rules([SPECS["e2e_protection"]], CTX)[0]
        assert [v.signature for v in play(judge, bad, 100)] == ["e2e_protection:Vehicle_State"]


ESTOP_DTC = frame(500, "DTC_Broadcast", Number=0x0100)
EXPECTATIONS = [
    ({"check": "state_reached", "state": "RUN", "within_ms": 100},
     {PASS: ([stimulus(100, "a.b"), mode(150, RUN)], 300), FAIL: ([stimulus(100, "a.b"), mode(250, RUN)], 300),
      OPEN: ([stimulus(100, "a.b")], 300)}),
    ({"check": "state_reached", "state": ["SAFE_STOP", "SHUTDOWN"]},
     {PASS: ([mode(10, SHUTDOWN)], 20), FAIL: ([mode(10, SAFE_STOP), stimulus(15, "a.b"), mode(20, RUN)], 30),
      OPEN: ([mode(10, SAFE_STOP), stimulus(15, "a.b")], 30)}),
    ({"check": "state_kept", "state": "RUN", "from_ms": 100, "to_ms": 200},
     {PASS: ([mode(50, INIT), mode(150, RUN), mode(250, LIMP)], 300), FAIL: ([mode(150, LIMP)], 300),
      OPEN: ([mode(150, RUN)], 180)}),
    ({"check": "signal_range", "signal": "truth.speed_mps", "max": 2.0, "from_ms": 100},
     {PASS: ([truth(150, speed_mps=1.0)], 300), FAIL: ([truth(150, speed_mps=3.0)], 300),
      OPEN: ([truth(50, speed_mps=3.0)], 300)}),
    ({"check": "signal_seen", "signal": "truth.speed_mps", "min": 2.0, "after_ms": 100, "within_ms": 100},
     {PASS: ([truth(150, speed_mps=3.0), truth(160, speed_mps=1.0)], 300),
      FAIL: ([truth(50, speed_mps=3.0), truth(150, speed_mps=1.0)], 300), OPEN: ([truth(50, speed_mps=3.0)], 180)}),
    ({"check": "frame_seen", "message": "Brake_Fault", "after_ms": 100, "within_ms": 100},
     {PASS: ([frame(150, "Brake_Fault")], 300), FAIL: ([frame(50, "Brake_Fault"), mode(150, RUN)], 300),
      OPEN: ([mode(150, RUN)], 180)}),
    ({"check": "frame_absent", "message": "Brake_Fault", "from_ms": 100, "to_ms": 200},
     {PASS: ([frame(50, "Brake_Fault"), mode(150, RUN)], 300), FAIL: ([frame(150, "Brake_Fault")], 300),
      OPEN: ([mode(150, RUN)], 180)}),
    ({"check": "dtc_seen", "number": 0x0100, "within_ms": 1000},
     {PASS: ([ESTOP_DTC], 2000), FAIL: ([mode(10, RUN)], 2000), OPEN: ([mode(10, RUN)], 900)}),
    ({"check": "no_dtc"},
     {PASS: ([mode(10, RUN)], 600), FAIL: ([ESTOP_DTC], 600), OPEN: ([], 600)}),
]


@pytest.mark.parametrize("row, cases", EXPECTATIONS, ids=[row["check"] for row, _ in EXPECTATIONS])
def test_every_expectation_passes_fails_and_stays_open(row, cases):
    for status, (items, end_ms) in cases.items():
        assert expect(row, items, end_ms) is status, status


def test_a_trouble_code_is_named_in_the_signature():
    judge = oracles.build([{"check": "no_dtc"}])[-1]
    assert play(judge, [ESTOP_DTC], 600)[0].signature == "no_dtc:256"


@pytest.mark.parametrize("row, pattern", [
    ({"check": "state_seen"}, "unknown check"),
    ({"check": "state_reached", "state": "FAST"}, "no value named 'FAST'"),
    ({"check": "state_reached", "state": "RUN", "withinms": 1}, r"unknown key\(s\) \['withinms'\]"),
    ({"check": "state_kept", "state": "RUN"}, r"missing key\(s\) \['from_ms'\]"),
    ({"check": "signal_range", "signal": "Motor_Status.Speed", "max": 1}, "unknown signal"),
    ({"check": "signal_range", "signal": "truth.speed_mps"}, "needs min or max"),
    ({"check": "frame_seen", "message": "Nothing"}, "unknown message"),
    ({"check": "dtc_seen", "number": "7"}, "whole number"),
])
def test_a_wrong_expectation_is_refused_before_the_run(row, pattern):
    with pytest.raises(RuleError, match=pattern):
        oracles.build([row])


@pytest.mark.parametrize("change, pattern", [
    ({"kind": "guess"}, "kind must be one of"),
    ({"limit": 1}, r"unknown key\(s\) \['limit'\]"),
    ({"trigger": {"when": {"signal": "Vehicle_State.Speed", "eq": 1}}}, "unknown signal"),
    ({"trigger": {}}, "exactly one of"),
])
def test_a_wrong_rule_is_refused(change, pattern):
    with pytest.raises(RuleError, match=pattern):
        build_rules([{**SPECS["emergency_stop_request"], **change}], CTX)


def test_all_vehicle_judges_load_and_each_run_gets_fresh_ones():
    first, second = oracles.build(), oracles.build()
    assert [judge.name for judge in first] == list(SPECS)
    assert all(isinstance(judge, Oracle) for judge in first) and first[0] is not second[0]


def test_every_rule_names_a_requirement_the_documents_define():
    text = "".join(path.read_text(encoding="utf-8") for path in (REPO / "docs/safety/requirements").glob("*.md"))
    for spec in SPECS.values():
        assert re.search(rf"\b{spec['requirement']}\b", text) and spec["why"], spec["id"]


def goal_times():
    text = (REPO / "docs/safety/concept/safety-goals.md").read_text(encoding="utf-8")
    return {goal: int(ms) for goal, ms in re.findall(r"^\| (SG-\d+) \|[^\n]*\| ASIL \w \|[^\n]*?\| (\d+) ms \|", text, flags=re.M)}


def test_reaction_limits_and_conflicts_follow_the_concept():
    goals = goal_times()
    for spec in SPECS.values():
        if spec["kind"] == "reaction":
            assert spec["limit_ms"] == goals[spec["requirement"]], spec["id"]
    conflicts = oracles.document()["conflicts"]
    assert conflicts
    for row in conflicts:
        assert row["used_ms"] == row["concept_ms"] == goals[row["requirement"]]
        assert len({row["concept_ms"], row["analysis_ms"], row["pipeline_ms"]}) > 1


def test_the_state_machine_is_read_from_the_c_source():
    machine = read_state_machine()
    assert machine.states == {"INIT": 0, "RUN": 1, "DEGRADED": 2, "LIMP": 3, "SAFE_STOP": 4, "SHUTDOWN": 5}
    assert {(INIT, RUN), (DEGRADED, RUN), (SAFE_STOP, SHUTDOWN)} <= machine.edges
    assert (SAFE_STOP, INIT) not in machine.edges and (RUN, INIT) not in machine.edges
    assert re.search(r"current_state\s*=\s*CVC_STATE_INIT;\s*self_test_pass_pending",
                     SOURCE.read_text(encoding="utf-8")), "the recovery outside the table is gone"


def test_a_change_in_the_c_source_changes_the_rule(tmp_path):
    cell = "CVC_STATE_RUN,         /* EVT_FAULT_CLEARED"
    changed = tmp_path / "Swc_VehicleState.c"
    changed.write_text(SOURCE.read_text(encoding="utf-8").replace(cell, "CVC_STATE_INVALID, /*", 1),
                       encoding="utf-8")
    machine = read_state_machine(source=changed)
    assert read_state_machine().edges - machine.edges == {(DEGRADED, RUN)}
    table = TransitionTable(CTX.tables["vehicle_state"].labels, machine.edges)
    items = [mode(0, DEGRADED), mode(10, RUN)]
    assert rule("state_transitions", items, 20) is PASS
    assert rule("state_transitions", items, 20, replace(CTX, tables={"vehicle_state": table})) is FAIL


def test_a_source_without_the_table_is_refused(tmp_path):
    empty = tmp_path / "x.c"
    empty.write_text("int x;", encoding="utf-8")
    with pytest.raises(StateMachineError, match="no transition_table"):
        read_state_machine(source=empty)
