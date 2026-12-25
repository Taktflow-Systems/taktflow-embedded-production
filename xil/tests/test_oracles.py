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
        beat = every(10, 2000, lambda t: frame(t, "Torque_Request"))
        rest = all_cyclic(2000, without=("Torque_Request",))
        gap = beat[:150] + beat[152:]
        return {PASS: (rest + beat, 2000), FAIL: (rest + gap, 2000), OPEN: (beat[:5], 250)}
    if name == "heartbeat_cycle_time":
        beats = [frame(t, f"{n}_Heartbeat") for n in ("CVC", "FZC", "RZC") for t in range(0, 2000, 50)]
        slow = [pair for pair in beats if pair[0].id != CTX.messages["CVC_Heartbeat"].id]
        slow += every(60, 2000, lambda t: frame(t, "CVC_Heartbeat"))
        return {PASS: (beats, 2000), FAIL: (slow, 2000), OPEN: (beats[:5], 250)}
    if name == "e2e_protection":
        good = protected("Vehicle_State", 20)
        return {PASS: (good, 200), FAIL: (good[:5] + good[6:], 200), OPEN: ([], 200)}
    assert name == "frame_sender"
    return {PASS: ([mode(0, RUN)], 10), FAIL: ([mode(0, RUN, src="fzc")], 10), OPEN: ([], 10),
            NA: ([mode(0, RUN, src="")], 10)}


def held(start_ms, end_ms, **values):
    return [truth(t, **values) for t in range(start_ms, end_ms + 1, 10)]


def motion_streams(name):
    run, safe = [mode(10, RUN)], [mode(10, SAFE_STOP)]
    ask = [mode(900, RUN), truth(900, relay_closed=1, motor_current_ma=0, drive_torque_nm=0.0, steer_deg=0, brake_pct=0)]
    if name == "uncommanded_current":
        base = ask + [frame(900, "Torque_Request", Command_pct=0)]
        flow = base + held(1000, 1030, motor_current_ma=3000, relay_closed=1)
        return {PASS: (flow + [truth(1040, relay_closed=0, motor_current_ma=0)], 1200),
                FAIL: (flow + [truth(1100, relay_closed=1, motor_current_ma=3000)], 1200),
                OPEN: (flow, 1035), NA: (base, 1200)}
    if name == "no_current_in_safe_state":
        return {PASS: (safe + [truth(200, motor_current_ma=0)], 300),
                FAIL: (safe + [truth(200, motor_current_ma=3000)], 300),
                OPEN: (safe, 105), NA: (run + [truth(200, motor_current_ma=3000)], 300)}
    if name.startswith("motor_direction"):
        way, sign = (1, 1.0) if name.endswith("forward") else (2, -1.0)
        order = [frame(100, "Torque_Request", Direction=way)]
        return {PASS: (order + [truth(200, drive_torque_nm=sign)], 300),
                FAIL: (order + [truth(200, drive_torque_nm=-sign)], 300), OPEN: (order, 105),
                NA: ([frame(100, "Torque_Request", Direction=0), truth(200, drive_torque_nm=-sign)], 300)}
    if name == "current_within_request":
        order = [frame(100, "Torque_Request", Command_pct=10)]
        return {PASS: (order + held(110, 300, motor_current_ma=2500), 300),
                FAIL: (order + held(110, 300, motor_current_ma=8000), 300), OPEN: (order, 300)}
    if name == "request_zero_at_released_pedal":
        def asked(t, pct):
            return frame(t, "Torque_Request", Command_pct=pct)
        return {PASS: ([asked(300, 0)], 400), FAIL: ([asked(300, 10)], 400), OPEN: ([asked(100, 10)], 150)}
    if name in ("brake_in_safe_state", "brake_with_open_relay"):
        relay = 1 if name == "brake_in_safe_state" else 0

        def rolling(brake, speed=1.0):
            return safe + held(100, 700, relay_closed=relay, speed_mps=speed, brake_pct=brake)
        return {PASS: (rolling(50), 700), FAIL: (rolling(0), 700), OPEN: (rolling(0)[:5], 150),
                NA: (rolling(0, 0.0), 700)}
    if name == "steering_follows_command":
        base = ask + [frame(900, "Steer_Command", SteerAngleCmd=0)]
        off = base + held(1000, 1060, steer_deg=20, relay_closed=1)
        return {PASS: (off + [truth(1100, relay_closed=0)], 1300),
                FAIL: (off + [truth(1300, relay_closed=1, steer_deg=20)], 1300), OPEN: (off, 1080), NA: (base, 1300)}
    if name == "steering_centred_in_safe_state":
        def after(angle):
            return safe + [truth(100, relay_closed=1, steer_deg=30), truth(1800, relay_closed=1, steer_deg=angle)]
        return {PASS: (after(0), 1800), FAIL: (after(30), 1800), OPEN: (after(30)[:2], 200),
                NA: (run + [truth(1800, relay_closed=1, steer_deg=30)], 1800)}
    if name == "brake_follows_command":
        base = ask[:1] + [frame(900, "Brake_Command", BrakeForceCmd=100), truth(900, relay_closed=1, brake_pct=100)]
        short = base + held(1000, 1530, brake_pct=0, relay_closed=1)
        return {PASS: (short + [truth(1550, relay_closed=0)], 1800),
                FAIL: (short + [truth(1700, relay_closed=1, brake_pct=0)], 1800), OPEN: (short, 1540), NA: (base, 1800)}
    if name == "drive_torque_lost":
        base = ask + [frame(900, "Torque_Request", Command_pct=0)]
        lost = base + [frame(1000, "Torque_Request", Command_pct=20)] + held(1000, 1060, drive_torque_nm=0.0)
        return {PASS: (lost + [truth(1100, brake_pct=10)], 1400),
                FAIL: (lost + [truth(1300, drive_torque_nm=0.0)], 1400), OPEN: (lost, 1100), NA: (base, 1400)}
    if name == "no_brake_without_command":
        def force(value, brake):
            return run + [frame(100, "Brake_Command", BrakeForceCmd=value), truth(700, brake_pct=brake)]
        return {PASS: (force(0, 0), 700), FAIL: (force(0, 50), 700), OPEN: (force(0, 50)[:2], 200),
                NA: (force(50, 50), 700)}
    if name == "relay_stays_open":
        def relay(*values):
            return [truth(100 * n, relay_closed=v) for n, v in enumerate(values)]
        return {PASS: (relay(1, 0, 0), 300), FAIL: (relay(1, 0, 1), 300), OPEN: (relay(0, 0), 300),
                NA: (relay(1, 1), 300)}
    message = SPECS[name]["message"]
    signal = SPECS[name]["claim"]["signal"].split(".")[1]
    claim = [mode(10, RUN), frame(100, message, data=bytes(8), **{signal: 1})]
    return {PASS: (claim + [mode(400, RUN)], 500), FAIL: (claim + [mode(150, SAFE_STOP)], 500),
            OPEN: (claim, 150), NA: ([mode(10, RUN), mode(400, RUN)], 500)}


OLD_STREAMS = ("state_transitions", "relay_status_agrees", "motor_speed_agrees", "cycle_time", "heartbeat_cycle_time",
               "e2e_protection", "frame_sender")
DERIVED = ("cvc_heartbeat_loss", "fzc_heartbeat_loss", "rzc_heartbeat_loss", "emergency_stop_request",
           "emergency_stop_broadcast", "overcurrent_cutoff", "overtemperature_cutoff", "steering_fault_reaction",
           "brake_fault_reaction", "brake_fault_event_reaction", "no_torque_in_safe_state", "no_torque_with_open_relay")


def streams(name):
    spec = SPECS[name]
    if name not in OLD_STREAMS + DERIVED:
        return motion_streams(name)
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
    ({"check": "state_reached", "state": "RUN", "after_ms": 100, "within_ms": 100},
     {PASS: ([mode(150, RUN), stimulus(160, "a.b")], 300), FAIL: ([mode(250, RUN)], 300),
      OPEN: ([mode(50, RUN)], 180)}),
    ({"check": "state_reached", "state": ["SAFE_STOP", "SHUTDOWN"]},
     {PASS: ([mode(10, SHUTDOWN), stimulus(15, "a.b")], 20), FAIL: ([mode(10, RUN), mode(20, DEGRADED)], 30),
      OPEN: ([stimulus(15, "a.b")], 30)}),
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
        if spec["kind"] == "reaction" and spec["id"] in DERIVED:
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


def verdicts(name, items, end_ms):
    return play(build_rules([SPECS[name]], CTX)[0], items, end_ms)


def signatures(name, items, end_ms):
    return [v.signature for v in verdicts(name, items, end_ms) if v.status is FAIL]


def silent_heartbeat(relay_at_ms):
    items = [mode(900, RUN), truth(900, relay_closed=1)] + [frame(t, "FZC_Heartbeat") for t in (900, 950, 1000)]
    return items + ([truth(relay_at_ms, relay_closed=0)] if relay_at_ms else [])


def test_a_late_relay_and_no_relay_have_different_signatures():
    assert signatures("fzc_heartbeat_loss", silent_heartbeat(1130), 2000) == ["fzc_heartbeat_loss:late"]
    assert signatures("fzc_heartbeat_loss", silent_heartbeat(None), 2000) == ["fzc_heartbeat_loss"]
    assert signatures("fzc_heartbeat_loss", silent_heartbeat(1500), 2000) == ["fzc_heartbeat_loss"]
    claimed = silent_heartbeat(None) + [mode(1050, SAFE_STOP)]
    assert signatures("fzc_heartbeat_loss", claimed, 2000) == ["fzc_heartbeat_loss"], "only the open relay counts"


def test_a_gap_shorter_than_the_tolerated_one_is_not_judged():
    items = silent_heartbeat(None) + [frame(t, "FZC_Heartbeat") for t in range(1140, 1400, 50)]
    assert rule("fzc_heartbeat_loss", items, 1400) is NA


def test_an_emergency_stop_reaction_that_is_dropped_again_fails_until_a_power_cycle():
    base = [mode(900, RUN), truth(900, relay_closed=1), stimulus(1000, "driver.estop", active=True)]
    safe = base + [mode(1040, SAFE_STOP)]
    assert signatures("emergency_stop_request", safe + [mode(1100, RUN)], 1200) == ["emergency_stop_request:not_latched"]
    reset = safe + [stimulus(1060, "node.restart", node="cvc"), mode(1100, RUN)]
    assert rule("emergency_stop_request", reset, 1200) is PASS


def test_neither_a_test_frame_nor_a_corrupted_one_triggers_a_reaction():
    base = [mode(900, RUN), truth(900, relay_closed=1)]
    injected = base + [frame(1000, "Brake_Fault", src="test"), mode(1200, RUN)]
    assert rule("brake_fault_event_reaction", injected, 1300) is NA
    broken = base + [frame(1000, "Brake_Status", BrakeFaultStatus=1), mode(1200, RUN)]
    assert rule("brake_fault_reaction", broken, 1300) is FAIL
    corrupt = stimulus(990, "bus.corrupt", for_ms=100, id=0x201, byte=6, xor=1)
    assert rule("brake_fault_reaction", broken + [corrupt], 1300) is NA


def test_an_invalid_claim_is_not_blamed_when_a_valid_one_or_another_fault_came():
    claim = [mode(10, RUN), frame(100, "Brake_Status", data=bytes(8), BrakeFaultStatus=1), mode(150, SAFE_STOP)]
    name = "invalid_brake_status_ignored"
    assert rule(name, claim, 500) is FAIL
    assert rule(name, claim + [stimulus(50, "plant.brake_stuck")], 500) is NA


def heartbeat_gap(until_ms, start_ms=1500):
    beats = [frame(t, f"{n}_Heartbeat") for n in ("CVC", "FZC", "RZC") for t in range(0, 4000, 50)]
    rzc = CTX.messages["RZC_Heartbeat"].id
    return [pair for pair in beats if pair[0].id != rzc or not start_ms < pair[0].t_us / 1000 < until_ms]


def test_a_restart_is_excused_for_off_time_and_boot_time_and_no_longer():
    name = "heartbeat_cycle_time"
    restart = stimulus(1500, "node.restart", node="rzc", off_ms=500)
    assert rule(name, heartbeat_gap(2600), 4000) is FAIL, "the same gap without the restart"
    assert rule(name, heartbeat_gap(2600) + [restart], 4000) is PASS
    assert rule(name, heartbeat_gap(3200) + [restart], 4000) is FAIL, "a gap longer than the restart explains"
    other = stimulus(1500, "node.restart", node="fzc", off_ms=500)
    assert rule(name, heartbeat_gap(2600) + [other], 4000) is FAIL


def test_a_flood_excuses_only_the_identifiers_it_wins_against_and_only_for_a_while():
    name = "heartbeat_cycle_time"
    flood = stimulus(1500, "bus.flood", for_ms=600, id=0x11)
    assert rule(name, heartbeat_gap(2100) + [flood], 4000) is PASS
    assert rule(name, heartbeat_gap(2600) + [flood], 4000) is FAIL
    higher = stimulus(1500, "bus.flood", for_ms=600, id=0x100)
    assert rule(name, heartbeat_gap(2100) + [higher], 4000) is FAIL


def test_the_state_may_start_again_only_after_the_cvc_was_power_cycled():
    items = [mode(0, RUN), mode(2000, INIT)]
    assert rule("state_transitions", items, 2100) is FAIL
    assert rule("state_transitions", items + [stimulus(500, "node.kill", for_ms=1400, node="cvc")], 2100) is not FAIL
    assert rule("state_transitions", items + [stimulus(500, "node.kill", for_ms=1400, node="fzc")], 2100) is FAIL


def test_a_speed_claim_is_excused_for_a_bias_of_that_sensor_only():
    items = [truth(t, motor_rpm=1500) for t in range(1000, 1300, 10)]
    items.append(frame(1200, "Motor_Status", MotorSpeed_RPM=0))
    name = "motor_speed_agrees"
    assert rule(name, items, 1300) is FAIL
    bias = stimulus(1100, "plant.sensor_bias", sensor="motor_rpm", offset=-3000)
    assert rule(name, items + [bias], 1300) is not FAIL
    other = stimulus(1100, "plant.sensor_bias", sensor="battery_mv", offset=-3000)
    assert rule(name, items + [other], 1300) is FAIL


def test_a_relay_claim_is_excused_while_its_message_is_starved():
    items = [truth(t, relay_closed=0) for t in range(1000, 1700, 10)]
    items.append(frame(1650, "SC_Status", RelayEnergized=1))
    name = "relay_status_agrees"
    assert rule(name, items, 1700) is FAIL
    assert rule(name, items + [stimulus(1000, "bus.flood", for_ms=600, id=0x11)], 1700) is not FAIL
    assert rule(name, items + [stimulus(1000, "bus.flood", for_ms=600, id=0x100)], 1700) is FAIL


def test_a_missing_trouble_code_fails_and_a_seen_one_is_kept_over_later_steps():
    row = {"check": "dtc_seen", "number": 0x0100, "within_ms": 1000}
    assert expect(row, [stimulus(900, "a.b"), mode(1500, RUN)], 1500) is FAIL
    dtc = frame(500, "DTC_Broadcast", Number=0x0100)
    assert expect(row, [dtc, stimulus(900, "a.b")], 1500) is PASS
    reached = {"check": "state_reached", "state": "RUN", "within_ms": 6000}
    assert expect(reached, [mode(5000, RUN), stimulus(6000, "a.b")], 8000) is PASS


@pytest.mark.parametrize("name, action", [("steering_centred_in_safe_state", "plant.steer_stuck"),
                                          ("no_brake_without_command", "plant.brake_stuck"),
                                          ("brake_with_open_relay", "plant.brake_stuck")])
def test_only_the_actuator_the_test_holds_is_excused(name, action):
    items, end_ms = streams(name)[FAIL]
    assert rule(name, items + [stimulus(1, action)], end_ms) is not FAIL
    other = "plant.brake_stuck" if action == "plant.steer_stuck" else "plant.steer_stuck"
    assert rule(name, items + [stimulus(1, other)], end_ms) is FAIL
