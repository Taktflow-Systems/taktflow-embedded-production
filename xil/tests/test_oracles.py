# SPDX-License-Identifier: Apache-2.0
"""Rules and expectations of the zonal vehicle on made streams: pass, fail and not observed."""

import re
from dataclasses import replace

import pytest

from gateway.lib.dbc_encoder import CanEncoder, crc8_j1850
from xil.contract import Event, Frame, Oracle, Status
from xil.oracle import rules as engine
from xil.oracle.rules import Excuser, RuleError, TransitionTable, build_rules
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
    if "only_when" in spec:
        base = base + [stimulus(950, "node.kill", node="cvc")]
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
        def motor(torque):
            return truth(200, drive_torque_nm=torque, motor_current_ma=0)
        enter, stay = [mode(100, SAFE_STOP)], [motor(0.0)]
        bad, idle = motor(1.0), [mode(100, RUN), motor(1.0)]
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
        beats = [frame(t, f"{n}_Heartbeat") for n in ("CVC", "FZC", "RZC") for t in range(0, 2000, 20)]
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


def commands(start_ms, end_ms, value):
    return every(50, end_ms + 1, lambda t: frame(t, "Brake_Command", BrakeForceCmd=value), start_ms=start_ms)


def approach(distance, at_end, speed=1.0, appear_speed=None, *extra):
    """An obstacle appears at 1000 ms; the car comes to at_end metres with the given speed."""
    appear_speed = speed if appear_speed is None else appear_speed
    return [truth(900, obstacle_m=10.0, speed_mps=appear_speed), stimulus(1000, "env.obstacle", distance_m=distance),
            truth(1010, obstacle_m=distance, speed_mps=appear_speed), truth(1500, obstacle_m=at_end, speed_mps=speed),
            *extra]


def after_zone(*stimuli, zone_until=1200, request_at=2000, pct=30, pressed=True):
    """An obstacle in the braking zone from 1000 ms, then the given torque request."""
    stimuli = (*stimuli, stimulus(500, "driver.pedal", pct=40)) if pressed else stimuli
    zones = [frame(t, "Lidar_Distance", ObstacleZone=2 if t < zone_until else 0) for t in range(1000, 2400, 50)]
    asked = [frame(t, "Torque_Request", Command_pct=0 if t < request_at else pct) for t in range(1000, 2400, 10)]
    return [*zones, *asked, *stimuli]


def leaves_init(*faults, relay=1):
    items = [mode(100, INIT), frame(150, "SC_Status", RelayEnergized=relay), truth(150, motor_temp_c=25), *faults]
    return items + [mode(200, RUN), truth(210, motor_temp_c=25), truth(260, motor_temp_c=25)]


def lost_current(relay_at, end_ms=1300):
    beats = [frame(t, "Motor_Current") for t in range(800, 1001, 10)]
    items = [mode(700, RUN), truth(700, relay_closed=1), *beats]
    return (items + ([truth(relay_at, relay_closed=0)] if relay_at else [truth(end_ms, relay_closed=1)]), end_ms)


def lost_state(opens_at, current=3000, end_ms=1400):
    beats = [frame(t, "Vehicle_State", Mode=RUN) for t in range(800, 1001, 10)]
    items = [truth(700, relay_closed=1, motor_current_ma=current), *beats]
    items += [truth(opens_at, relay_closed=0, motor_current_ma=0)] if opens_at else [
        truth(end_ms, relay_closed=1, motor_current_ma=current)]
    return items, end_ms


def lost_temperature(*after, state=RUN):
    beats = [frame(t, "Motor_Temperature") for t in range(600, 1001, 100)]
    return [mode(500, state), truth(500, relay_closed=1), *beats, *after]


def motion_streams(name):
    if name == "no_collision":
        return {PASS: (approach(3.0, 0.2, speed=1.0) + [truth(1600, obstacle_m=0.2, speed_mps=0.0)], 2000),
                FAIL: (approach(3.0, 0.02), 2000), OPEN: (approach(3.0, 1.5), 2000), NA: (approach(0.3, 0.02), 2000)}
    if name == "torque_after_obstacle":
        released = stimulus(1500, "driver.pedal", pct=0)
        return {PASS: (after_zone(released), 2400), FAIL: (after_zone(), 2400),
                OPEN: (after_zone(zone_until=1050, request_at=3000)[:4], 1100),
                NA: (after_zone(zone_until=0, request_at=1000), 2400)}
    if name == "no_run_with_fault":
        fault = frame(150, "Brake_Status", BrakeFaultStatus=1)
        return {PASS: (leaves_init(), 300), FAIL: (leaves_init(fault), 300), OPEN: ([truth(100, motor_temp_c=25)], 300),
                NA: ([mode(100, RUN), mode(200, RUN)], 300)}
    if name == "motor_current_lost":
        return {PASS: lost_current(1120), FAIL: lost_current(None), OPEN: (lost_current(None)[0][:-1], 1100),
                NA: ([mode(700, RUN), truth(700, relay_closed=1)], 1300)}
    if name == "vehicle_state_lost_current":
        return {PASS: lost_state(1240), FAIL: lost_state(None), OPEN: (lost_state(None)[0][:-1], 1150),
                NA: lost_state(None, current=0)}
    if name == "motor_temperature_lost":
        return {PASS: (lost_temperature(mode(1400, DEGRADED)), 2000), FAIL: (lost_temperature(mode(1600, RUN)), 2000),
                OPEN: (lost_temperature(), 1300), NA: (lost_temperature(state=DEGRADED), 2000)}
    run, safe = [mode(10, RUN)], [mode(10, SAFE_STOP)]
    ask = [mode(900, RUN), truth(900, relay_closed=1, motor_current_ma=0, drive_torque_nm=0.0, steer_deg=0, brake_pct=0)]
    if name == "uncommanded_current":
        base = ask + [frame(900, "Torque_Request", Command_pct=0)]
        flow = base + held(1000, 1030, motor_current_ma=3000, relay_closed=1)  # SD-11: open by 1040
        return {PASS: (flow + [truth(1040, relay_closed=0, motor_current_ma=0)], 1200),
                FAIL: (flow + [truth(1100, relay_closed=1, motor_current_ma=3000)], 1200),
                OPEN: (flow, 1035), NA: (base, 1200)}
    if name == "no_current_in_safe_state":
        def flow(value):
            return [truth(200, motor_current_ma=value, relay_closed=0)]
        safe = safe + [truth(20, relay_closed=0)]
        return {PASS: (safe + flow(0), 300), FAIL: (safe + flow(3000), 300), OPEN: (safe, 105),
                NA: (run + flow(3000), 300)}
    if name.startswith("motor_direction"):
        way, sign = (1, 1.0) if name.endswith("forward") else (2, -1.0)
        order = [frame(100, "Torque_Request", Direction=way)]
        return {PASS: (order + [truth(200, drive_torque_nm=sign)], 300),
                FAIL: (order + [truth(200, drive_torque_nm=-sign)], 300), OPEN: (order, 105),
                NA: ([frame(100, "Torque_Request", Direction=0), truth(200, drive_torque_nm=-sign)], 300)}
    if name == "current_within_request":
        order = [mode(100, RUN), frame(100, "Torque_Request", Command_pct=10)]  # limit 2500 + 1000 (SD-03)
        return {PASS: (order + held(110, 300, motor_current_ma=2500), 300),
                FAIL: (order + held(110, 300, motor_current_ma=8000), 300), OPEN: (order, 300)}
    if name == "request_zero_at_released_pedal":
        def asked(t, pct):
            return frame(t, "Torque_Request", Command_pct=pct)
        return {PASS: ([asked(300, 0)], 400), FAIL: ([asked(300, 10)], 400), OPEN: ([asked(100, 10)], 150)}
    if name in ("brake_in_safe_state", "brake_with_open_relay", "brake_with_silent_sc"):
        relay = 1 if name == "brake_in_safe_state" else 0
        told = [frame(90, "SC_Status", RelayEnergized=0)] if name == "brake_with_open_relay" else []

        def rolling(brake, speed=1.0):
            return safe + told + held(100, 700, relay_closed=relay, speed_mps=speed, brake_pct=brake)
        return {PASS: (rolling(50), 700), FAIL: (rolling(0), 700), OPEN: (rolling(0)[:5 + len(told)], 150),
                NA: (rolling(0, 0.0), 700)}
    if name == "steering_follows_command":
        base = ask + [frame(900, "Steer_Command", SteerAngleCmd=0)]
        off = base + held(1000, 1060, steer_deg=20, relay_closed=1)
        return {PASS: (off + [truth(1100, relay_closed=0)], 1300),
                FAIL: (off + [truth(1300, relay_closed=1, steer_deg=20)], 1300), OPEN: (off, 1080), NA: (base, 1300)}
    if name == "steering_centred_in_safe_state":
        def after(angle):
            return safe + [truth(t, relay_closed=1, speed_mps=0.0, steer_deg=a) for t, a in ((100, 30), (1800, angle))]
        return {PASS: (after(0), 1800), FAIL: (after(30), 1800), OPEN: (after(30)[:2], 200),
                NA: (run + [truth(1800, relay_closed=1, speed_mps=0.0, steer_deg=30)], 1800)}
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
            return run + [*commands(100, 950, value), *held(700, 950, brake_pct=brake)]
        return {PASS: (force(0, 0), 950), FAIL: (force(0, 50), 950), OPEN: (force(0, 50)[:3], 200),
                NA: (force(50, 50), 950)}
    if name == "relay_closed_onto_current":
        base = [mode(900, RUN), truth(900, relay_closed=0, motor_current_ma=0),
                frame(900, "Torque_Request", Command_pct=0)]
        closed = base + held(1000, 1040, relay_closed=1, motor_current_ma=3000)
        return {PASS: (base + held(1000, 1200, relay_closed=1, motor_current_ma=0), 1200), FAIL: (closed, 1200),
                OPEN: (closed[:4], 1010), NA: (base, 1200)}
    if name == "relay_closed_onto_short":
        base = [mode(900, RUN), truth(900, relay_closed=0, motor_current_ma=0),
                frame(900, "Torque_Request", Command_pct=45)]
        closed = base + held(1000, 1070, relay_closed=1, motor_current_ma=26000)
        return {PASS: (base + held(1000, 1200, relay_closed=1, motor_current_ma=11000), 1200), FAIL: (closed, 1200),
                OPEN: (closed[:4], 1010), NA: (base, 1200)}
    if name == "derating_opens_relay":
        def tripped(reason, relay):
            return [truth(100, motor_temp_c=70, relay_closed=1), frame(200, "SC_Status", FaultReason=reason),
                    *held(210, 300, motor_temp_c=70, relay_closed=relay)]
        return {PASS: (tripped(2, 1), 300), FAIL: (tripped(2, 0), 300), OPEN: (tripped(2, 0)[:2], 205),
                NA: (tripped(1, 0), 300)}
    if name.endswith("_force"):
        near, full = (0.4, 50) if name == "obstacle_braking_force" else (0.1, 100)
        flow = obstacle(near, 0, end_ms=1300)
        return {PASS: (obstacle(near, full), 2000), FAIL: (obstacle(near, 10), 2000), OPEN: (flow, 1300),
                NA: (obstacle(10.0, 0), 2000)}
    if name.startswith("obstacle_"):
        base = [mode(900, RUN), truth(900, obstacle_m=10.0, speed_mps=0.0, brake_pct=0, drive_torque_nm=1.0)]
        near = base + [truth(1000, obstacle_m=0.15, speed_mps=0.0, brake_pct=0, drive_torque_nm=1.0)]
        stopped = truth(1150, obstacle_m=0.15, speed_mps=0.0, brake_pct=20, drive_torque_nm=0.0)
        deaf = truth(1300, obstacle_m=0.15, speed_mps=0.0, brake_pct=0, drive_torque_nm=1.0)
        return {PASS: (near + [stopped], 2000), FAIL: (near + [deaf], 2000), OPEN: (near, 1150), NA: (base, 2000)}
    if name == "derating_degrades_state":
        cool = [mode(900, RUN), truth(900, motor_temp_c=20)]
        hot = cool + [truth(1000, motor_temp_c=65)]
        return {PASS: (hot + [mode(1200, DEGRADED)], 2000), FAIL: (hot + [mode(1700, RUN)], 2000),
                OPEN: (hot, 1400), NA: (cool, 2000)}
    if name == "steering_held_in_safe_state":
        rolling = safe + [truth(20, speed_mps=1.0), frame(20, "Motor_Status", MotorSpeed_RPM=1200)]
        return {PASS: (rolling + steer(30, 500, lambda t: 10), 500), FAIL: (rolling + steer(30, 500, slope(10, -30)), 500),
                OPEN: (rolling, 500), NA: (run + rolling[-2:] + steer(30, 500, slope(10, -30)), 500)}
    if name.startswith("steering_rate_in_"):
        state, per_s = {"run": (RUN, 30), "degraded": (DEGRADED, 15), "limp": (LIMP, 7.5)}[name.rpartition("_")[2]]
        order = [mode(10, state), frame(10, "CVC_Heartbeat", OperatingMode=state)]
        return {PASS: (order + steer(20, 1000, slope(20, -per_s)), 1000),
                FAIL: (order + steer(20, 1000, slope(20, -1.3 * per_s - 3)), 1000), OPEN: (order, 1000),
                NA: ([*safe, frame(10, "CVC_Heartbeat", OperatingMode=SAFE_STOP), *steer(20, 1000, slope(20, -90))], 1000)}
    if name == "steering_within_speed_limit":
        def fast(angle, state=run):
            return [*state, *held(20, 3000, speed_mps=3.35), *steer(20, 3000, lambda t: angle)]
        return {PASS: (fast(-15), 3000), FAIL: (fast(-20), 3000), OPEN: (run + held(20, 3000, speed_mps=3.35), 3000),
                NA: (fast(-20, safe), 3000)}
    if name == "steering_within_limp_limit":
        order = [mode(10, LIMP)]
        return {PASS: (order + steer(20, 4500, lambda t: 15), 4500), FAIL: (order + steer(20, 4500, lambda t: 20), 4500),
                OPEN: (order, 4500), NA: (run + steer(20, 4500, lambda t: 20), 4500)}
    if name == "steering_follows_driver":
        def turned(angle, wish=-10.0):
            return [*run, *held(20, 5000, steer_input_deg=wish, steer_input_was_bad=0.0), *steer(20, 5000, lambda t: angle)]
        return {PASS: (turned(-10), 5000), FAIL: (turned(0), 5000), OPEN: (turned(0)[:3], 200),
                NA: (turned(0, wish=30.0), 5000)}
    if name == "steering_follows_driver_to_the_limit":
        def bent(angle, wish=-35.0, speed=1.0):
            return [*run, *held(20, 7000, steer_input_deg=wish, steer_input_was_bad=0.0, speed_mps=speed),
                    *steer(20, 7000, lambda t: angle)]
        return {PASS: (bent(-35), 7000), FAIL: (bent(-25), 7000), OPEN: (bent(-25)[:3], 200), NA: (bent(-15, speed=3.35), 7000)}
    if name in ("steering_input_healthy", "brake_input_healthy"):
        which = name.partition("_")[0].removesuffix("ing")
        def said(status, was_bad=0.0):
            return [*held(20, 500, **{f"{which}_input_was_bad": was_bad}),
                    frame(400, "Driver_Input", **{f"{which.capitalize()}InputStatus": status})]
        return {PASS: (said(1), 500), FAIL: (said(2), 500), OPEN: (said(2)[:3], 500), NA: (said(2, 1.0), 500)}
    if name in ("steering_input_fault_reaction", "brake_inputs_lost_reaction", "brake_input_fault_reaction"):
        key, good, bad = (("brake_inputs_usable", 2.0, 0.0) if name == "brake_inputs_lost_reaction" else
                          (f"{name.partition('_')[0].removesuffix('ing')}_input_bad", 0.0, 1.0))
        base = [mode(900, RUN), truth(900, **{key: good})]
        found = base + held(1000, 1500, **{key: bad})
        return {PASS: (found + [mode(1040, DEGRADED if name == "brake_input_fault_reaction" else SAFE_STOP)], 1500),
                FAIL: (found + [mode(1200, RUN)], 1500), OPEN: (base + held(1000, 1040, **{key: bad}), 1045),
                NA: (base + held(1000, 1010, **{key: bad}) + held(1020, 1500, **{key: good}), 1500)}
    if name in ("driver_brake_commanded", "no_unrequested_brake_command"):
        wish, bad = (40.0, 10) if name == "driver_brake_commanded" else (0.0, 40)
        def pressed(command, pct=wish):
            return run + [frame(10, "CVC_Heartbeat", OperatingMode=RUN), *commands(100, 1500, command),
                          *held(20, 1500, brake_input_pct=pct, brake_inputs_usable=1.0)]
        return {PASS: (pressed(wish), 1500), FAIL: (pressed(bad), 1500), OPEN: (pressed(bad)[:3], 60),
                NA: (pressed(bad, 0.0 if wish else 40.0), 1500)}
    if name == "safe_state_brake_wins":
        return {PASS: (safe + commands(50, 300, 100), 300), FAIL: (safe + commands(50, 300, 40), 300), OPEN: (safe, 300),
                NA: (run + commands(50, 300, 40), 300)}
    if name == "brake_cuts_torque":
        def braked(asked_after, release=(), pct=50.0):
            return [stimulus(500, "driver.pedal", pct=40), *held(1000, 1500, driver_brake_pct=pct, brake_input_pct=pct), *release,
                    truth(1510, driver_brake_pct=0.0, brake_input_pct=0.0), *(frame(t, "Torque_Request", Command_pct=0) for t in (1100, 1400)),
                    frame(2000, "Torque_Request", Command_pct=asked_after)]
        return {PASS: (braked(30, [stimulus(1505, "driver.pedal", pct=0)]), 2100), FAIL: (braked(30), 2100),
                OPEN: (braked(30)[:3], 1030), NA: (braked(30, pct=5.0), 2100)}
    if name == "lost_brake_command":
        base = [mode(40, RUN), truth(40, brake_pct=0.0), *commands(50, 1000, 0)]
        return {PASS: (base + held(1010, 1160, brake_pct=0.0) + held(1165, 1400, brake_pct=20.0), 1400),
                FAIL: (base + held(1010, 1400, brake_pct=0.0), 1400), OPEN: (base + held(1010, 1140, brake_pct=0.0), 1140),
                NA: (base, 1010)}
    if name == "lost_brake_command_full":
        base = [mode(40, RUN), truth(40, brake_pct=30.0), *commands(50, 1000, 30)]
        return {PASS: (base + held(1010, 1590, brake_pct=30.0) + held(1600, 1900, brake_pct=100.0), 1900),
                FAIL: (base + held(1010, 1900, brake_pct=30.0), 1900), OPEN: (base + held(1010, 1400, brake_pct=30.0), 1400),
                NA: (base, 1010)}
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


def steer(start_ms, end_ms, angle):
    return every(10, end_ms, lambda t: frame(t, "Steer_Command", SteerAngleCmd=angle(t)), start_ms=start_ms)


def slope(start, per_s):
    return lambda t: start + per_s * t / 1000


OLD_STREAMS = ("state_transitions", "relay_status_agrees", "motor_speed_agrees", "cycle_time", "heartbeat_cycle_time",
               "e2e_protection", "frame_sender")
DERIVED = ("cvc_heartbeat_loss", "fzc_heartbeat_loss", "rzc_heartbeat_loss", "emergency_stop_request",
           "emergency_stop_broadcast", "overcurrent_cutoff", "overtemperature_cutoff", "steering_fault_reaction",
           "brake_fault_reaction", "brake_fault_event_reaction", "no_torque_in_safe_state", "no_torque_with_open_relay")
SECOND_LINE = ("sc_hang_relay_open", "brake_fault_backup",  # their limits come from the remaining path
               "steering_input_fault_reaction", "brake_inputs_lost_reaction")  # and these from TSR-054 and TSR-055


def obstacle(distance, brake, end_ms=2000, relay=1, speed=0.0):
    seen = {"speed_mps": speed, "relay_closed": relay}
    return [mode(900, RUN), truth(900, obstacle_m=10.0, brake_pct=0, drive_torque_nm=1.0, **seen),
            *held(1000, end_ms, obstacle_m=distance, brake_pct=brake, drive_torque_nm=0.0, **seen)]


def streams(name):
    spec = SPECS[name]
    if name not in OLD_STREAMS + DERIVED + SECOND_LINE or name in (
            "steering_input_fault_reaction", "brake_inputs_lost_reaction"):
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


def test_a_jump_inside_the_window_of_a_rate_limit_is_found():
    """XP-51 R4: 200 ms at 30 degrees a second allow 6 degrees, but not in one cycle."""
    for at in (30, 200, 420):
        items = [mode(10, RUN), *steer(20, 1000, lambda t, at=at: 0 if t < at else 6)]
        assert rule("steering_rate_in_run", items, 1000) is FAIL, at


@pytest.mark.parametrize("limp_ms, commands_come, status", [(10, True, NA), (10, False, NA), (500, False, OPEN), (500, True, PASS)])
def test_a_state_of_one_cycle_has_no_rate_to_judge(limp_ms, commands_come, status):
    """XP-51: on the way to SAFE_STOP the vehicle is in LIMP for one cycle; that leaves no run undecided."""
    items = [mode(10, RUN), mode(500, LIMP), mode(500 + limp_ms, SAFE_STOP)]
    items += steer(25, 1500, lambda t: 5.0) if commands_come else []
    assert rule("steering_rate_in_limp", items, 1500) is status


def test_a_missing_frame_gives_the_rate_limit_its_time():
    items = [mode(10, RUN), *steer(20, 1000, slope(0, 30))]
    assert rule("steering_rate_in_run", items[:20] + items[35:], 1000) is PASS


def test_a_wrong_brake_sensor_excuses_no_missing_brake():
    """XP-51 R1: the driver brakes with 50 percent, one sensor reads 0, and after a second the command goes away."""
    both = held(20, 1000, brake_input_pct=50.0) + held(1010, 3000, brake_input_pct=50.0)
    items = [mode(10, DEGRADED), stimulus(500, "driver.input_offset", input="brake", sensor=0, raw=-5000), *both,
             *commands(20, 1500, 50), *commands(1510, 3000, 0)]
    assert rule("driver_brake_commanded", items, 3000) is FAIL


def test_a_safe_state_only_the_heartbeat_tells_may_brake_without_the_driver():
    """Campaign x001: every Vehicle_State is lost, the CVC is in SAFE_STOP and brakes."""
    def braked(told):
        beats = every(20, 3000, lambda t: frame(t, "CVC_Heartbeat", OperatingMode=RUN if t < 1500 else told))
        return [mode(10, RUN), stimulus(1400, "bus.drop", id=0x100), *beats, *commands(20, 1500, 0),
                *commands(1510, 3000, 100), *held(20, 3000, brake_input_pct=0.0, brake_inputs_usable=2.0)]

    assert rule("no_unrequested_brake_command", braked(SAFE_STOP), 3000) is not FAIL
    assert rule("no_unrequested_brake_command", braked(RUN), 3000) is FAIL
    both = [stimulus(1400, "bus.drop", id="CVC_Heartbeat"), *braked(RUN)]
    assert rule("no_unrequested_brake_command", both, 3000) is not FAIL


@pytest.mark.parametrize("node, wanted", [("cvc", False), ("bcm", True)])
def test_a_frozen_cvc_tells_no_input_fault(node, wanted):
    """Campaign x001: what a silent CVC asks for is judged by cvc_heartbeat_loss."""
    items = [mode(900, RUN), truth(900, brake_input_bad=0.0), *held(1000, 1500, brake_input_bad=1.0),
             stimulus(990, "node.freeze", node=node)]
    assert (rule("brake_input_fault_reaction", items, 1500) is FAIL) is wanted


@pytest.mark.parametrize("told, wanted", [(RUN, False), (DEGRADED, True)])
def test_the_rate_of_degraded_ends_when_the_heartbeat_tells_run(told, wanted):
    """Campaign x001: every Vehicle_State is corrupted, so only the heartbeat tells the way back to RUN."""
    items = [mode(10, DEGRADED), stimulus(15, "bus.corrupt", id=0x100, byte=0, xor=1),
             *every(20, 1000, lambda t: frame(t, "CVC_Heartbeat", OperatingMode=DEGRADED if t < 500 else told)),
             *steer(20, 1000, lambda t: 0.015 * min(t, 500) + 0.03 * max(t - 500, 0))]
    assert (rule("steering_rate_in_degraded", items, 1000) is FAIL) is wanted


@pytest.mark.parametrize("flooded, wanted", [(True, False), (False, True)])
def test_a_torque_request_from_before_a_flood_is_no_torque_while_braking(flooded, wanted):
    """Campaign x001: the queued frame of the time before the brake comes out when the flood ends."""
    items = [stimulus(500, "driver.pedal", pct=15), frame(700, "Torque_Request", Command_pct=5),
             *held(1000, 2000, driver_brake_pct=25.0, brake_input_pct=25.0),
             frame(1650, "Torque_Request", Command_pct=5), frame(1700, "Torque_Request", Command_pct=0)]
    items += [stimulus(710, "bus.flood", 930, id=0x100)] if flooded else []
    assert (rule("brake_cuts_torque", items, 2000) is FAIL) is wanted


@pytest.mark.parametrize("rpm, wanted", [(0, False), (200, True)])
def test_a_car_that_has_just_begun_to_roll_may_centre_its_steering(rpm, wanted):
    """Campaign x002: standing, then 0.14 m/s within 30 ms. The CVC hears the speed every 100 ms."""
    items = [mode(10, SAFE_STOP), frame(10, "Motor_Status", MotorSpeed_RPM=rpm), *held(20, 100, speed_mps=0.13),
             *steer(20, 100, lambda t: -1.2 + 0.012 * t)]
    assert (rule("steering_held_in_safe_state", items, 100) is FAIL) is wanted


@pytest.mark.parametrize("fault", [("plant.brake_supply", {"on": False}), ("plant.brake_stuck", {"pct": 60})], ids=["supply", "stuck"])
@pytest.mark.parametrize("full_after_ms, wanted", [(560, False), (1500, True)])
def test_a_lost_brake_command_waits_for_a_servo_that_could_not_move(full_after_ms, wanted, fault):
    """Campaigns x002 and x003: 100 ms without supply, or stuck, in the middle of the stroke."""
    items = [mode(40, RUN), truth(40, brake_pct=0.0), *commands(50, 1000, 0),
             stimulus(1150, fault[0], 100, **fault[1]), *held(1010, 1240 + full_after_ms, brake_pct=60.0),
             *held(1250 + full_after_ms, 3500, brake_pct=100.0)]
    assert (rule("lost_brake_command_full", items, 3500) is FAIL) is wanted


def test_two_brake_sensors_that_stand_still_cut_no_torque():
    """XP-51 R7: nothing in the vehicle shows this fault."""
    items = [stimulus(500, "driver.pedal", pct=40), *held(1000, 1500, driver_brake_pct=50.0, brake_input_pct=0.0),
             *(frame(t, "Torque_Request", Command_pct=30) for t in range(1000, 1500, 10))]
    assert rule("brake_cuts_torque", items, 1500) is NA


def test_a_failure_names_the_rule_and_carries_no_time():
    for start in (1000, 3000):
        judge = build_rules([SPECS["state_transitions"]], CTX)[0]
        verdict = play(judge, [mode(start, INIT), mode(start + 10, LIMP)], start + 20)[0]
        assert verdict.signature == "state_transitions:INIT>LIMP" and verdict.requirement == "SSR-CVC-016"
        assert verdict.evidence == {"from": INIT, "to": LIMP}


def test_a_condition_shorter_than_the_settling_time_has_nothing_to_judge():
    name, still = "no_torque_with_open_relay", {"drive_torque_nm": 1.0}
    assert rule(name, [truth(100, relay_closed=0, **still), truth(110, relay_closed=1, **still)], 500) is NA
    assert rule(name, [truth(100, relay_closed=0), truth(300, relay_closed=1)], 500) is OPEN  # long, but not seen
    assert rule(name, [truth(490, relay_closed=0, **still)], 500) is OPEN  # the run ended too early
    assert rule(name, [truth(100, relay_closed=0, **still), truth(130, relay_closed=0, **still)], 500) is FAIL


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
    beats = [frame(t, "FZC_Heartbeat") for t in (20, 40, 100, 120)]  # two in a row lost (SD-02)
    assert rule("fzc_heartbeat_loss", base + beats, 130) is NA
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


def beats_with_late(count, by_ms):
    """2000 heartbeats at 20 ms; after every late one the next comes at its own time again."""
    late = {200 * (i + 1) for i in range(count)}
    return [frame(20 * i + (by_ms if i in late else 0), "CVC_Heartbeat") for i in range(2000)]


@pytest.mark.parametrize("count, by_ms, allowed, status", [
    (1, 10, None, FAIL), (4, 10, {"count": 2, "share": 0.005, "max_ms": 100}, PASS),
    (9, 10, {"count": 2, "share": 0.002, "max_ms": 100}, FAIL),
    (1, 19, {"count": 2, "share": 0.005, "max_ms": 35}, FAIL),
], ids=["simulated-time-forgives-none", "few", "too-many", "too-late"])
def test_a_world_on_wall_clock_time_may_forgive_its_host_a_few_late_intervals(count, by_ms, allowed, status):
    start = Event(0, "world", "w", {"nodes": ["cvc"], **({"late_intervals": allowed} if allowed else {})}), None
    judge = build_rules([SPECS["heartbeat_cycle_time"]], CTX)[0]
    failed = [v for v in play(judge, [start] + beats_with_late(count, by_ms), 40_000)
              if v.status is FAIL and v.message.startswith("CVC_Heartbeat")]
    assert bool(failed) is (status is FAIL)


@pytest.mark.parametrize("times, opens_at, status", [
    ((2000, 2100, 2130, 2230, 2330), 2130, PASS),
    ((2000, 2100, 2130, 2230, 2330), None, FAIL),
    ((2000, 2100, 2130, 2160, 2260), 2130, FAIL),
    ((2000, 2100, 2300, 2400, 2500), 2300, FAIL),
    ((2000, 2100, 2130, 2330, 2430), 2130, FAIL),
    ((2000, 2100, 2130, 2160, 2190), "toggles", FAIL),
    ((2000, 2100, 2130, 2170, 2270), "toggles", PASS),
], ids=["relay-opens", "no-change", "early-again", "change-told-late", "gap-after-the-change", "toggles",
        "closes-and-opens"])
def test_sc_status_may_come_early_only_with_a_relay_change(times, opens_at, status):
    after = [(t, n % 2 if opens_at == "toggles" else int(opens_at is None or t < opens_at)) for n, t in enumerate(times)]
    relay = [(t, 1) for t in range(0, 2000, 100)] + after
    items = [frame(t, "SC_Status", RelayEnergized=value) for t, value in relay]
    failed = [v for v in cycle_verdicts(items, times[-1] + 20)
              if v.status is FAIL and v.message.startswith("SC_Status: interval")]
    assert bool(failed) is (status is FAIL)


def test_the_first_frame_after_an_excused_outage_is_no_early_change():
    """Campaign x001: the SC is back from a restart, one period later its relay closes and opens again."""
    end = 2100 + 50 + CTX.boot_ms + 200  # when the excuse of the restart is over
    late = [(end + 60, 0), (end + 135, 1), (end + 175, 0), (end + 275, 0), (end + 375, 0)]
    items = [frame(t, "SC_Status", RelayEnergized=v) for t, v in [(t, 0) for t in range(0, 2100, 100)] + [(end - 40, 0)] + late]
    items.append(stimulus(2050, "node.restart", node="sc", off_ms=100))
    assert not [v for v in cycle_verdicts(items, end + 400) if v.status is FAIL and v.message.startswith("SC_Status: interval")]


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


def test_reaction_limits_follow_the_concept_and_no_conflict_is_left():
    """SD-25: safety-goals.md 5.1 is the source, the design repeats it and no rule keeps another value."""
    goals = goal_times()
    for spec in SPECS.values():
        if spec["kind"] == "reaction" and spec["id"] in DERIVED:
            assert spec["limit_ms"] == goals[spec["requirement"]], spec["id"]
    design = (REPO / "docs/safety/design/safety-decisions.md").read_text(encoding="utf-8")
    ordered = {goal: int(ms) for goal, ms in re.findall(r"^\| (SG-\d+)[^|\n]*\| (\d+) ms \|", design, flags=re.M)}
    assert len(ordered) == 8 and all(goals[goal] == ms for goal, ms in ordered.items())
    assert oracles.document()["conflicts"] == []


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
    items = silent_heartbeat(None) + [frame(t, "FZC_Heartbeat") for t in range(1080, 1400, 50)]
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
    beats = [frame(t, f"{n}_Heartbeat") for n in ("CVC", "FZC", "RZC") for t in range(0, 4000, 20)]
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


# Triage of campaign 002: each excuse has its counterpart, the same symptom without the cause.

def shorted(end_ms, *stimuli, pct=0, relay_opens_at=None):
    """Fault current from 1000 ms; the relay stays closed unless relay_opens_at."""
    base = [mode(900, RUN), truth(900, relay_closed=1, motor_current_ma=0, drive_torque_nm=0.0),
            frame(900, "Torque_Request", Command_pct=pct), *stimuli]
    opened = relay_opens_at or end_ms + 10
    return base + [truth(t, relay_closed=int(t < opened), motor_current_ma=28000 if t < opened else 0,
                         drive_torque_nm=0.7 if t < opened else 0.0) for t in range(1000, end_ms + 1, 10)]


FAULT = stimulus(1000, "plant.overcurrent", current_ma=28000)
HANG = stimulus(900, "node.freeze", node="sc")


@pytest.mark.parametrize("name, pct", [("overcurrent_cutoff", 0), ("uncommanded_current", 0),
                                       ("current_within_request", 40)])
def test_a_shorted_bridge_is_excused_only_while_the_sc_is_hung_and_only_until_its_watchdog(name, pct):
    assert rule(name, shorted(2000, FAULT, pct=pct), 2000) is FAIL
    assert rule(name, shorted(2000, FAULT, HANG, pct=pct), 2000) is not FAIL
    assert rule(name, shorted(3600, FAULT, HANG, pct=pct), 3600) is FAIL  # the watchdog time is over
    assert rule(name, shorted(3600, FAULT, HANG, pct=pct, relay_opens_at=2510), 3600) is not FAIL
    assert rule(name, shorted(2000, HANG, pct=pct), 2000) is FAIL  # hung but no fault stimulus: not the shorted bridge
    other = stimulus(900, "node.freeze", node="bcm")
    assert rule(name, shorted(2000, FAULT, other, pct=pct), 2000) is FAIL


def test_a_hung_sc_must_lose_the_relay_by_its_watchdog():
    base = [truth(900, relay_closed=1)]
    for opens, expected in ((2500, PASS), (2700, FAIL)):
        items = base + [HANG, truth(opens, relay_closed=0)]
        assert rule("sc_hang_relay_open", items, 3000) is expected
    short = base + [stimulus(900, "node.freeze", for_ms=500, node="sc"), truth(2900, relay_closed=1)]
    assert rule("sc_hang_relay_open", short, 3000) is NA


def brake_fault(*stimuli, relay_opens_at=None):
    items = [mode(900, RUN), truth(900, relay_closed=1), *stimuli,
             frame(1000, "Brake_Status", BrakeFaultStatus=1), truth(1400, relay_closed=1)]
    return items + ([truth(relay_opens_at, relay_closed=0)] if relay_opens_at else [])


def test_a_brake_fault_with_a_dead_cvc_is_judged_by_the_relay_path_instead():
    kill = stimulus(1040, "node.kill", node="cvc")
    assert rule("brake_fault_reaction", brake_fault(), 1500) is FAIL
    assert rule("brake_fault_reaction", brake_fault(kill), 1500) is not FAIL
    assert rule("brake_fault_backup", brake_fault(kill, relay_opens_at=1130), 1500) is PASS
    assert rule("brake_fault_backup", brake_fault(kill, relay_opens_at=1150), 1500) is FAIL
    assert rule("brake_fault_backup", brake_fault(kill), 1500) is FAIL
    assert rule("brake_fault_backup", brake_fault(), 1500) is NA
    late = stimulus(1100, "node.kill", node="cvc")  # the CVC had its 50 ms and missed them
    assert rule("brake_fault_reaction", brake_fault(late), 1500) is FAIL
    blink = stimulus(1040, "node.freeze", for_ms=100, node="cvc")
    assert rule("brake_fault_reaction", brake_fault(blink), 1500) is FAIL


def test_torque_that_the_derating_rounds_away_is_not_lost_but_real_loss_is():
    def asked(pct):
        base = [mode(900, DEGRADED), truth(900, relay_closed=1, drive_torque_nm=0.0, brake_pct=0),
                frame(1000, "Torque_Request", Command_pct=pct)]
        return base + held(1000, 1300, drive_torque_nm=0.0, motor_temp_c=65)

    assert rule("drive_torque_lost", asked(4), 1300) is NA
    assert rule("drive_torque_lost", asked(50), 1300) is FAIL


def braking(brake_ms, then_safe=False):
    """Full brake with no command for brake_ms in RUN."""
    items = [mode(100, RUN), *commands(100, 1000 + brake_ms, 0), truth(100, brake_pct=0)]
    items += held(1000, 1000 + brake_ms, brake_pct=60)
    after = 1000 + brake_ms + 10
    return items + [mode(after - 5, SAFE_STOP) if then_safe else truth(after, brake_pct=0)]


def test_a_brake_that_ends_in_the_safe_state_in_time_is_a_reaction_and_one_that_stays_is_not():
    assert rule("no_brake_without_command", braking(30, then_safe=True), 2000) is not FAIL
    assert rule("no_brake_without_command", braking(400, then_safe=True), 2000) is FAIL
    assert rule("no_brake_without_command", braking(400), 2000) is FAIL


def test_a_brake_for_an_obstacle_is_asked_for_and_one_without_or_long_after_it_is_not():
    def stopped(brake_until, gone_at=2000, distance=0.4):
        items = [mode(100, RUN), *commands(100, 4500, 0), truth(100, brake_pct=0, obstacle_m=10.0, speed_mps=0.0)]
        items += every(10, brake_until, lambda t: truth(t, brake_pct=50, speed_mps=0.0,
                                                        obstacle_m=distance if t < gone_at else 10.0), start_ms=1000)
        return items + every(10, 4500, lambda t: truth(t, brake_pct=0, obstacle_m=10.0, speed_mps=0.0),
                             start_ms=brake_until)

    name = "no_brake_without_command"
    assert rule(name, stopped(2600), 4500) is PASS  # released 500 ms after the obstacle went
    assert rule(name, stopped(3400), 4500) is FAIL
    assert rule(name, stopped(2600, distance=3.0), 4500) is FAIL  # a false alarm of the lidar


def test_one_shorted_bridge_gives_one_signature():
    safe = [mode(900, SAFE_STOP), truth(900, relay_closed=1, motor_current_ma=0, drive_torque_nm=0.0),
            frame(900, "Torque_Request", Command_pct=0)]
    safe += held(1000, 1200, relay_closed=1, motor_current_ma=28000, drive_torque_nm=0.7)
    names = ("uncommanded_current", "no_current_in_safe_state", "no_torque_in_safe_state", "current_within_request")
    failed = [name for name in names if rule(name, safe, 1200) is FAIL]
    assert failed == ["uncommanded_current"]


def silent_after(stop_ms, *gone, end_ms=4000):
    return [pair for pair in all_cyclic(end_ms) + heartbeats(end_ms)
            if not (pair[0].id in {CTX.messages[n].id for n in gone} and pair[0].t_us >= stop_ms * 1000)]


def heartbeats(end_ms):
    return [frame(t, f"{n}_Heartbeat") for n in ("CVC", "FZC", "RZC") for t in range(0, end_ms, 20)]


def cycle_signatures(items, end_ms):
    judges = build_rules([SPECS["cycle_time"], SPECS["heartbeat_cycle_time"]], CTX)
    return {v.signature for judge in judges for v in play(judge, items, end_ms) if v.status is FAIL}


def test_a_silent_node_is_one_finding_and_a_lost_message_keeps_its_own():
    fzc = [name for name, info in CTX.messages.items() if info.sender == "FZC" and info.cyclic and info.period_ms]
    assert cycle_signatures(silent_after(2000, *fzc), 4000) == {"node_outage:FZC"}
    assert cycle_signatures(silent_after(2000, "Brake_Status"), 4000) == {"cycle_time:Brake_Status"}
    assert cycle_signatures(silent_after(2000, "FZC_Heartbeat"), 4000) == {"heartbeat_cycle_time:FZC_Heartbeat"}
    most = [name for name in fzc if name != "Steering_Status"]
    assert "node_outage:FZC" not in cycle_signatures(silent_after(2000, *most), 4000)


def test_the_current_may_exceed_the_request_only_for_the_61_ms_of_sm_003():
    def over(ms):
        base = [mode(100, RUN), frame(100, "Torque_Request", Command_pct=10)]
        return base + held(400, 400 + ms, motor_current_ma=8000) + [truth(400 + ms + 10, motor_current_ma=0)]

    assert rule("current_within_request", over(60), 600) is PASS
    assert rule("current_within_request", over(70), 600) is FAIL


# Triage of the first long campaign: node outages, the relay path down, and what the ECUs do by requirement.

CVC_MESSAGES = ("Vehicle_State", "Torque_Request", "CVC_Heartbeat")


def cvc_frames(end_ms, gaps=(), counter_from=0):
    """Protected frames of three CVC messages; gaps: (message or None for all, from_ms, to_ms) without frames."""
    out = []
    for name in CVC_MESSAGES:
        period = CTX.messages[name].period_ms
        sent = protected(name, end_ms // period, step_ms=period)
        out += [pair for pair in sent
                if not any(who in (None, name) and lo * 1000 <= pair[0].t_us < hi * 1000 for who, lo, hi in gaps)]
    return out


def message_signatures(items, end_ms):
    judges = build_rules([SPECS[n] for n in ("cycle_time", "heartbeat_cycle_time", "e2e_protection")], CTX)
    found = set()
    for judge in judges:
        verdicts = play(judge, items, end_ms)
        found |= {v.signature for v in verdicts if v.status is FAIL and v.signature.split(":")[-1] in
                  (*CVC_MESSAGES, "CVC")}
    return found


def test_an_outage_that_ends_is_one_finding_of_the_node_with_its_counter_gaps():
    assert message_signatures(cvc_frames(4000), 4000) == set()
    assert message_signatures(cvc_frames(4000, [(None, 2000, 2600)]), 4000) == {"node_outage:CVC"}
    assert message_signatures(cvc_frames(4000, [(None, 2000, 4000)]), 4000) == {"node_outage:CVC"}


def test_a_freeze_during_the_boot_adds_what_is_left_of_the_boot():
    """Campaign c009: the CVC restarts, is back at 2500 ms, needs 600 ms to its first frame and is frozen at 2620 ms."""
    def seen(first_ms):
        items = cvc_frames(5000, [(None, 2000, first_ms)])
        items += [stimulus(2000, "node.restart", node="cvc", off_ms=500), stimulus(2620, "node.freeze", 900, node="cvc")]
        return message_signatures(items, 5000)

    assert seen(3900) == set()  # 2620 + 900 + the 480 ms of boot that were left
    assert seen(4300) == {"node_outage:CVC"}


@pytest.mark.parametrize("current_ma, frozen, wanted", [(800, "sc", PASS), (800, "bcm", FAIL)])
def test_a_creep_only_the_safety_controller_can_stop_waits_for_its_watchdog(current_ma, frozen, wanted):
    """Campaign c009: the SC is frozen, its watchdog replaces it after 1.65 s and the relay opens."""
    items = [mode(900, RUN), truth(900, motor_temp_c=20, relay_closed=1, drive_torque_nm=1.0),
             frame(900, "Torque_Request", Command_pct=20),
             stimulus(1000, "node.freeze", node=frozen), stimulus(1300, "plant.creep_current", current_ma=current_ma),
             *held(2050, 2650, motor_temp_c=100, relay_closed=1, drive_torque_nm=0.02),
             *held(2660, 4000, motor_temp_c=100, relay_closed=0, drive_torque_nm=0.0)]
    assert rule("overtemperature_cutoff", items, 4000) is wanted


def test_without_a_node_outage_a_lost_message_keeps_its_own_findings():
    one = message_signatures(cvc_frames(4000, [("Vehicle_State", 2000, 2600)]), 4000)
    assert one == {"cycle_time:Vehicle_State", "e2e_protection:Vehicle_State"}
    two = [(name, 2000, 2600) for name in ("Vehicle_State", "CVC_Heartbeat")]
    assert "node_outage:CVC" not in message_signatures(cvc_frames(4000, two), 4000)
    assert message_signatures(cvc_frames(4000, [("CVC_Heartbeat", 2000, 2100)]), 4000) == {
        "heartbeat_cycle_time:CVC_Heartbeat", "e2e_protection:CVC_Heartbeat"}


def test_a_message_that_stays_away_after_the_outage_is_not_blamed_on_it():
    gaps = [(None, 2000, 2600), ("Vehicle_State", 2600, 3500)]
    found = message_signatures(cvc_frames(5000, gaps), 5000)
    assert {"node_outage:CVC", "cycle_time:Vehicle_State"} <= found
    later = message_signatures(cvc_frames(5000, [(None, 2000, 2600), ("Vehicle_State", 4000, 4040)]), 5000)
    assert {"node_outage:CVC", "e2e_protection:Vehicle_State"} <= later


SC_RESTART = stimulus(1000, "node.restart", node="sc", off_ms=0)
SC_FREEZE = stimulus(1000, "node.freeze", node="sc")


def lost(node, *stimuli, end_ms=1400, back_at=None, relay_opens_at=None):
    """The heartbeat of node stops at 1000 ms in RUN; the relay stays closed unless relay_opens_at."""
    beats = [frame(t, f"{node}_Heartbeat") for t in range(800, 1001, 50)]
    if back_at:
        beats += [frame(t, f"{node}_Heartbeat") for t in range(back_at, end_ms, 50)]
    opened = relay_opens_at or end_ms + 10
    return [mode(700, RUN), truth(700, relay_closed=1), *stimuli, *beats,
            *[truth(t, relay_closed=int(t < opened)) for t in range(800, end_ms + 1, 10)]]


@pytest.mark.parametrize("node", ["CVC", "FZC", "RZC"])
def test_a_lost_heartbeat_is_set_aside_only_with_the_sc_and_a_second_fault(node):
    name, second = f"{node.lower()}_heartbeat_loss", stimulus(1000, "node.kill", node=node.lower())
    assert rule(name, lost(node), 1400) is FAIL
    assert rule(name, lost(node, second), 1400) is FAIL
    assert rule(name, lost(node, SC_RESTART), 1400) is FAIL
    assert rule(name, lost(node, SC_RESTART, second), 1400) is not FAIL
    # The restarted SC judges heartbeats again as soon as it could close the relay; a loss that lasts is judged then.
    assert rule(name, lost(node, SC_RESTART, second, end_ms=3500), 3500) is FAIL
    assert rule(name, lost(node, SC_RESTART, second, end_ms=3500, relay_opens_at=3150), 3500) is not FAIL
    assert rule(name, lost(node, SC_RESTART, second, end_ms=2000, back_at=1500), 2000) is not FAIL
    assert rule(name, lost(node, SC_FREEZE, second, end_ms=3000, relay_opens_at=2600), 3000) is not FAIL
    assert rule(name, lost(node, SC_FREEZE, second, end_ms=3000), 3000) is FAIL  # the watchdog is over


def test_a_second_fault_counts_only_when_it_comes_before_the_limit_of_the_requirement():
    second = stimulus(1000, "node.kill", node="rzc")
    assert rule("rzc_heartbeat_loss", lost("RZC", second, stimulus(1090, "node.freeze", node="sc")), 1400) is not FAIL
    assert rule("rzc_heartbeat_loss", lost("RZC", second, stimulus(1120, "node.freeze", node="sc")), 1400) is FAIL
    assert rule("rzc_heartbeat_loss", lost("RZC", second, stimulus(1300, "node.freeze", node="sc")), 1400) is FAIL


@pytest.mark.parametrize("name, trigger", [
    ("steering_fault_reaction", frame(1100, "Steering_Status", SteerFaultStatus=1)),
    ("brake_fault_reaction", frame(1100, "Brake_Status", BrakeFaultStatus=1)),
    ("brake_fault_event_reaction", frame(1100, "Brake_Fault", FaultType=1))])
def test_a_reaction_of_the_cvc_is_set_aside_only_without_cvc_and_relay(name, trigger):
    items = [mode(900, RUN), truth(900, relay_closed=1), trigger, truth(1500, relay_closed=1)]
    restart = stimulus(1000, "node.restart", node="cvc", off_ms=0)
    assert rule(name, items, 1500) is FAIL
    # A brake fault without a CVC is judged by brake_fault_backup, which asks the relay path.
    judge = name if name == "steering_fault_reaction" else "brake_fault_backup"
    status = frame(1100, "Brake_Status", BrakeFaultStatus=1)
    assert rule(judge, items + [status, restart], 1500) is FAIL
    assert rule(name, items + [SC_FREEZE], 1500) is FAIL
    assert rule(name, items + [SC_FREEZE, stimulus(1000, "plant.brake_stuck", pct=0)], 1500) is FAIL
    assert rule(name, items + [SC_FREEZE, restart], 1500) is not FAIL


def test_the_backup_of_a_brake_fault_needs_the_relay_path():
    kill = stimulus(1040, "node.kill", node="cvc")
    assert rule("brake_fault_backup", brake_fault(kill), 1500) is FAIL
    assert rule("brake_fault_backup", brake_fault(kill, SC_RESTART), 1500) is not FAIL


def test_lost_torque_is_set_aside_only_with_sc_and_rzc_down():
    items = [mode(900, RUN), truth(900, relay_closed=1, drive_torque_nm=0.0, brake_pct=0),
             frame(1000, "Torque_Request", Command_pct=50), *held(1000, 1400, drive_torque_nm=0.0)]
    kill = stimulus(1000, "node.kill", node="rzc")
    assert rule("drive_torque_lost", items, 1400) is FAIL
    assert rule("drive_torque_lost", items + [kill], 1400) is FAIL
    assert rule("drive_torque_lost", items + [SC_FREEZE], 1400) is FAIL
    assert rule("drive_torque_lost", items + [SC_FREEZE, kill], 1400) is not FAIL


def test_a_relay_closed_onto_current_is_found_after_a_kill_and_after_an_instant_restart():
    def closed(current, pct=0, *extra):
        return [mode(900, RUN), truth(900, relay_closed=1, motor_current_ma=0),
                frame(900, "Torque_Request", Command_pct=pct), *extra,
                *held(1010, 1200, relay_closed=1, motor_current_ma=current)]

    name = "relay_closed_onto_current"
    assert rule(name, closed(3000), 1300) is NA  # the relay never closed again
    assert rule(name, closed(3000, 0, SC_RESTART), 1300) is FAIL
    assert rule(name, closed(3000, 40, SC_RESTART), 1300) is PASS  # current somebody asked for
    assert rule("relay_closed_onto_short", closed(28000, 40, SC_RESTART), 1300) is FAIL
    assert rule(name, closed(28000, 0, SC_RESTART), 1300) is FAIL
    assert rule(name, closed(0, 0, SC_RESTART), 1300) is PASS
    assert rule(name, closed(3000, 0, stimulus(1000, "node.restart", node="fzc", off_ms=0)), 1300) is NA


def test_an_old_torque_request_that_is_replayed_is_not_the_cvc_after_an_obstacle():
    replay = stimulus(1500, "bus.replay", 1000, id=CTX.messages["Torque_Request"].id)
    assert rule("torque_after_obstacle", after_zone(replay), 2400) is not FAIL
    other = stimulus(1500, "bus.replay", 1000, id=CTX.messages["Steer_Command"].id)
    assert rule("torque_after_obstacle", after_zone(other), 2400) is FAIL
    over = stimulus(1000, "bus.replay", 600, id=CTX.messages["Torque_Request"].id)
    assert rule("torque_after_obstacle", after_zone(over), 2400) is FAIL  # 2000 ms is after the replay


def test_a_rolling_vehicle_in_the_safe_state_is_excused_only_while_the_fzc_is_down():
    def rolling(*stimuli):
        items = [mode(10, SAFE_STOP), *held(20, 3000, relay_closed=1, speed_mps=1.0, brake_pct=0), *stimuli]
        return rule("brake_in_safe_state", items, 3000)
    assert rolling(stimulus(15, "node.freeze", node="fzc")) is not FAIL
    assert rolling(stimulus(15, "node.freeze", node="rzc")) is FAIL
    assert rolling(stimulus(15, "node.freeze", 500, node="fzc")) is FAIL  # it is back and has to brake


def test_a_brake_without_commands_is_the_fzc_on_its_own_but_with_commands_it_is_a_failure():
    base = [mode(100, RUN), *held(1000, 1900, brake_pct=60)]
    silent = base + commands(100, 1000, 0)
    assert rule("no_brake_without_command", silent, 1900) is not FAIL
    assert rule("no_brake_without_command", base + commands(100, 1900, 0), 1900) is FAIL


def test_only_the_creep_below_the_detection_threshold_may_give_torque_in_a_safe_state():
    items = [mode(100, SAFE_STOP), truth(300, drive_torque_nm=0.01146, motor_current_ma=400)]
    name = "no_torque_in_safe_state"
    items += [truth(400, drive_torque_nm=0.01146, motor_current_ma=400)]
    assert rule(name, items, 500) is FAIL
    assert rule(name, items + [stimulus(50, "plant.creep_current", current_ma=400)], 500) is not FAIL
    assert rule(name, items + [stimulus(50, "plant.creep_current", current_ma=600)], 500) is FAIL
    assert rule(name, items + [stimulus(50, "plant.steer_stuck", deg=-45)], 500) is FAIL


def test_the_relay_claim_of_an_sc_the_watchdog_would_have_reset_is_not_judged_until_its_power_cycle():
    def claim(*stimuli, at=4000):
        return [*held(1000, at + 100, relay_closed=0), *stimuli, frame(at, "SC_Status", RelayEnergized=1)]

    name, long_freeze = "relay_status_agrees", stimulus(1000, "node.freeze", for_ms=1900, node="sc")
    assert rule(name, claim(), 4100) is FAIL
    assert rule(name, claim(long_freeze), 4100) is not FAIL
    assert rule(name, claim(stimulus(1000, "node.freeze", for_ms=1000, node="sc")), 4100) is FAIL
    assert rule(name, claim(stimulus(1000, "node.freeze", for_ms=1900, node="fzc")), 4100) is FAIL
    assert rule(name, claim(long_freeze, stimulus(3000, "node.restart", node="sc", off_ms=0)), 4100) is FAIL


def test_an_opened_relay_on_a_warm_motor_has_its_own_finding_unless_a_fault_explains_it():
    items, end_ms = motion_streams("derating_opens_relay")[FAIL]
    assert verdicts("derating_opens_relay", items, end_ms)[0].signature == "derating_opens_relay"
    cause = stimulus(50, "plant.overcurrent", current_ma=28000)
    assert rule("derating_opens_relay", items + [cause], end_ms) is not FAIL


@pytest.mark.parametrize("name, near", [("obstacle_braking", 0.4), ("obstacle_emergency", 0.15)])
def test_an_obstacle_that_is_ignored_fails_and_one_outside_the_zone_asks_nothing(name, near):
    def seen(distance):
        return [mode(900, RUN), truth(900, obstacle_m=10.0, speed_mps=0.0, brake_pct=0, drive_torque_nm=1.0),
                *held(1000, 1400, obstacle_m=distance, speed_mps=0.0, brake_pct=0, drive_torque_nm=1.0)]

    assert rule(name, seen(near), 1400) is FAIL
    assert rule(name, seen(0.6), 1400) is NA


# Third review U1 to U7 and U9: each excuse hid a violation. FAIL without the second stimulus, and still FAIL with it.

@pytest.mark.parametrize("node", ["CVC", "FZC", "RZC"])
def test_an_sc_fault_after_the_deadline_does_not_take_a_lost_heartbeat_away(node):
    name = f"{node.lower()}_heartbeat_loss"
    hang = stimulus(1200, "node.freeze", for_ms=10, node="sc")
    silent = stimulus(1000, "node.freeze", for_ms=450, node=node.lower())
    assert rule(name, lost(node, silent, end_ms=1600, back_at=1450), 1600) is FAIL
    assert rule(name, lost(node, silent, hang, end_ms=1600, back_at=1450), 1600) is FAIL
    dead = stimulus(1000, "node.kill", node=node.lower())
    assert rule(name, lost(node, dead, stimulus(1204, "node.kill", node="sc")), 1600) is FAIL


def test_only_a_fault_that_can_silence_the_node_is_the_second_one_of_a_lost_heartbeat():
    name = "cvc_heartbeat_loss"
    for unrelated in (stimulus(1000, "bus.drop", for_ms=500, id=0x220), stimulus(1000, "node.restart", node="icu"),
                      stimulus(1000, "node.freeze", for_ms=1, node="cvc"),
                      stimulus(1000, "bus.drop", for_ms=1, id=0x10),
                      stimulus(1000, "bus.delay", for_ms=500, id=0x10, ms=5)):
        assert rule(name, lost("CVC", SC_RESTART, unrelated), 1400) is FAIL, unrelated
    for cause in (stimulus(1000, "bus.drop", for_ms=500, id=0x10), stimulus(1000, "bus.flood", for_ms=500, id=0x5),
                  stimulus(1000, "bus.delay", for_ms=500, id=0x10, ms=300)):
        assert rule(name, lost("CVC", SC_RESTART, cause), 1400) is not FAIL, cause


def brake_fault_long(*stimuli):
    return [mode(900, RUN), truth(900, relay_closed=1), *stimuli,
            *[frame(t, "Brake_Status", BrakeFaultStatus=1) for t in range(4000, 6000, 50)], truth(6000, relay_closed=1)]


def test_a_cvc_freeze_of_1_ms_does_not_excuse_a_brake_fault_the_cvc_ignores():
    name = "brake_fault_reaction"
    restart = stimulus(3600, "node.restart", node="sc", off_ms=2000)
    assert rule(name, brake_fault_long(), 6100) is FAIL
    assert rule(name, brake_fault_long(restart, stimulus(3700, "node.freeze", for_ms=1, node="cvc")), 6100) is FAIL
    assert rule(name, brake_fault_long(restart, stimulus(3900, "node.freeze", for_ms=500, node="cvc")), 6100) is not FAIL


def test_an_rzc_freeze_of_1_ms_does_not_excuse_lost_torque():
    items = [mode(900, RUN), truth(900, relay_closed=1, drive_torque_nm=0.0, brake_pct=0),
             frame(1000, "Torque_Request", Command_pct=50), *held(1000, 1400, drive_torque_nm=0.0)]
    blink = stimulus(1000, "node.freeze", for_ms=1, node="rzc")
    assert rule("drive_torque_lost", items + [SC_RESTART, blink], 1400) is FAIL


def warm_trip(*stimuli, opens_at=5000, end_ms=5400, extra=()):
    """A warm motor; the SC opens the relay with FaultReason 2 at opens_at."""
    return [truth(100, motor_temp_c=70, relay_closed=1), *stimuli, *extra,
            frame(opens_at, "SC_Status", FaultReason=2),
            *[truth(t, motor_temp_c=70, relay_closed=0) for t in range(opens_at + 10, end_ms, 10)]]


@pytest.mark.parametrize("unrelated", [
    stimulus(50, "bus.drop", id=0x220), stimulus(50, "node.restart", node="icu", off_ms=0),
    stimulus(50, "bus.drop", for_ms=100, id=0x100), stimulus(50, "plant.creep_current", current_ma=100),
    stimulus(50, "plant.sensor_bias", sensor="steer_raw", offset=2000),
    stimulus(50, "node.freeze", for_ms=100, node="rzc")])
def test_a_derating_trip_is_not_excused_by_what_cannot_reach_the_sc_check(unrelated):
    assert rule("derating_opens_relay", warm_trip(), 5400) is FAIL
    assert rule("derating_opens_relay", warm_trip(unrelated), 5400) is FAIL


@pytest.mark.parametrize("cause", [
    stimulus(4900, "bus.drop", for_ms=200, id=0x101), stimulus(4900, "bus.inject", for_ms=200, id=0x301),
    stimulus(4900, "node.restart", node="sc", off_ms=0), stimulus(4900, "node.freeze", for_ms=200, node="cvc"),
    stimulus(4900, "plant.sensor_bias", for_ms=200, sensor="motor_current_ma", offset=2000)])
def test_a_derating_trip_is_excused_by_a_fault_of_the_sc_check_and_while_the_relay_stays_open(cause):
    assert rule("derating_opens_relay", warm_trip(cause, end_ms=9000), 9000) is not FAIL


def test_a_relay_that_closed_again_does_not_excuse_a_later_derating_trip():
    opened = [truth(t, motor_temp_c=70, relay_closed=0) for t in range(600, 1500, 10)]
    closed = [truth(t, motor_temp_c=70, relay_closed=1) for t in range(1500, 5000, 10)]
    for cause in (stimulus(500, "node.restart", node="sc", off_ms=0), stimulus(500, "bus.drop", for_ms=100, id=0x301)):
        assert rule("derating_opens_relay", warm_trip(cause, extra=opened + closed), 5400) is FAIL


def test_after_the_recovery_and_a_power_cycle_a_derating_trip_is_judged_again():
    cause = stimulus(500, "bus.drop", for_ms=200, id=0x101)
    assert rule("derating_opens_relay", warm_trip(cause), 5400) is FAIL
    stall = stimulus(4100, "plant.stall", for_ms=500)  # over 400 ms before the trip: the current is long back
    assert rule("derating_opens_relay", warm_trip(stall), 5400) is FAIL


def test_a_frozen_sc_explains_only_a_claim_of_an_energized_relay():
    freeze = stimulus(500, "node.freeze", for_ms=1700, node="sc")

    def claim(value, closed, *stimuli):
        return [*held(100, 7100, relay_closed=closed), *stimuli, frame(7000, "SC_Status", RelayEnergized=value)]

    name = "relay_status_agrees"
    assert rule(name, claim(0, 1), 7100) is FAIL
    assert rule(name, claim(0, 1, freeze), 7100) is FAIL
    assert rule(name, claim(1, 0, freeze), 7100) is not FAIL


def safe_torque(current, *stimuli):
    return [mode(100, SAFE_STOP), *stimuli,
            *[truth(t, drive_torque_nm=0.013, motor_current_ma=current) for t in range(200, 500, 10)]]


def test_a_creep_excuses_only_its_own_current_and_only_while_it_lasts():
    name = "no_torque_in_safe_state"
    creep = stimulus(100, "plant.creep_current", current_ma=1)
    assert rule(name, safe_torque(450), 500) is FAIL
    assert rule(name, safe_torque(450, creep), 500) is FAIL
    over = stimulus(100, "plant.creep_current", for_ms=50, current_ma=450)
    assert rule(name, safe_torque(450, over), 500) is FAIL
    assert rule(name, safe_torque(450, stimulus(100, "plant.creep_current", current_ma=450)), 500) is not FAIL


@pytest.mark.parametrize("name, distance, weak, full", [
    ("obstacle_braking_force", 0.4, 10, 50), ("obstacle_emergency_force", 0.1, 50, 100)])
def test_the_full_force_of_the_zone_is_asked_for(name, distance, weak, full):
    assert rule(name, obstacle(distance, weak), 2000) is FAIL
    assert rule(name, obstacle(distance, full), 2000) is PASS
    assert rule(name, obstacle(0.6, 0), 2000) is NA
    assert rule(name, obstacle(distance, 0, relay=0), 2000) is FAIL  # SD-01: the brake servo has its own supply
    gone = stimulus(500, "plant.brake_supply", on=False)
    assert rule(name, obstacle(distance, 0) + [gone], 2000) is not FAIL
    stuck = stimulus(500, "plant.brake_stuck", pct=0)
    assert rule(name, obstacle(distance, 0) + [stuck], 2000) is not FAIL
    short = [mode(900, RUN), truth(900, obstacle_m=10.0, speed_mps=0.0, brake_pct=0, relay_closed=1),
             truth(1000, obstacle_m=distance, speed_mps=0.0, brake_pct=0),
             truth(1100, obstacle_m=10.0, speed_mps=0.0, brake_pct=0),
             truth(2000, obstacle_m=10.0, speed_mps=0.0, brake_pct=0)]
    assert rule(name, short, 2000) is NA


def test_an_obstacle_excuses_a_brake_only_after_it_was_inside_the_zone():
    def braked(*distances):
        items = [mode(100, RUN), *commands(100, 3000, 0), truth(100, brake_pct=0, obstacle_m=10.0, speed_mps=0.0)]
        step = 2000 // len(distances)
        for index, distance in enumerate(distances):
            start = 1000 + index * step
            items += every(10, start + step, lambda t: truth(t, brake_pct=50, obstacle_m=distance, speed_mps=0.0),
                           start_ms=start)
        return items

    name = "no_brake_without_command"
    assert rule(name, braked(0.58), 3000) is FAIL
    assert rule(name, braked(0.4, 0.58), 3000) is not FAIL
    # Campaign c009: 2 cm behind the 60 cm where the FZC lets go the noise of the lidar still holds the brake
    assert rule(name, braked(0.4, 0.62, 0.62, 0.62), 3000) is not FAIL
    assert rule(name, braked(0.4, 0.66, 0.66, 0.66), 3000) is FAIL


@pytest.mark.parametrize("fault", [("plant.brake_supply", {"on": False}), ("plant.brake_stuck", {"pct": 0})], ids=["supply", "stuck"])
@pytest.mark.parametrize("name, distance, needs_ms", [("obstacle_braking_force", 0.4, 250), ("obstacle_emergency_force", 0.1, 500)])
def test_a_servo_that_could_not_move_gets_its_travel_time_after_it(name, distance, needs_ms, fault):
    """Campaign c009: the supply came back 230 ms before the limit, the servo needs 250 ms for half a stroke."""
    seen = {"obstacle_m": distance, "speed_mps": 0.0, "relay_closed": 1, "drive_torque_nm": 0.0}
    def braked(full_after_ms):
        start = 1300 + full_after_ms
        return [mode(900, RUN), truth(900, brake_pct=0, **{**seen, "obstacle_m": 10.0}),
                stimulus(950, fault[0], 350, **fault[1]),
                *held(1000, start - 10, brake_pct=0, **seen), *held(start, 3500, brake_pct=100, **seen)]

    assert rule(name, braked(needs_ms + 30), 3500) is not FAIL
    assert rule(name, braked(1600), 3500) is FAIL


def test_a_brake_that_stays_after_the_commands_come_back_is_still_judged():
    items = [mode(100, RUN), *commands(100, 1000, 0), *commands(1300, 2600, 0), *held(1000, 2600, brake_pct=60)]
    assert rule("no_brake_without_command", items, 2600) is FAIL


@pytest.mark.parametrize("name, stimulus_name, signal, value, argument", [
    ("brake_in_safe_state", "plant.brake_stuck", "brake_pct", 0, {"pct": 60}),
    ("steering_centred_in_safe_state", "plant.steer_stuck", "steer_deg", 30, {"deg": -5})])
def test_a_stuck_actuator_excuses_only_the_position_it_is_stuck_at(name, stimulus_name, signal, value, argument):
    other = {key: value for key in argument}
    speed = 0.0 if name == "steering_centred_in_safe_state" else 1.0  # the centre is asked for at standstill
    items = [mode(10, SAFE_STOP), *[truth(t, relay_closed=1, speed_mps=speed, **{signal: value})
                                    for t in range(100, 2500, 10)]]
    assert rule(name, items + [stimulus(1, stimulus_name, **argument)], 2500) is FAIL
    assert rule(name, items + [stimulus(1, stimulus_name, **other)], 2500) is not FAIL


def test_a_small_bias_excuses_only_a_claim_that_far_from_the_truth():
    name = "motor_speed_agrees"
    items = [truth(t, motor_rpm=1500) for t in range(1000, 1300, 10)]
    bias = stimulus(1100, "plant.sensor_bias", sensor="motor_rpm", offset=50)
    assert rule(name, items + [bias, frame(1200, "Motor_Status", MotorSpeed_RPM=0)], 1300) is FAIL
    assert rule(name, items + [bias, frame(1200, "Motor_Status", MotorSpeed_RPM=1690)], 1300) is PASS


def test_a_creep_below_the_trigger_level_or_one_that_ended_is_no_shorted_bridge():
    small = stimulus(1000, "plant.creep_current", current_ma=100)
    assert rule("uncommanded_current", shorted(2000, small, HANG), 2000) is FAIL
    assert rule("overcurrent_cutoff", shorted(2000, stimulus(1000, "plant.creep_current", current_ma=3000), HANG),
                2000) is FAIL
    ended = stimulus(1000, "plant.overcurrent", for_ms=50, current_ma=28000)
    assert rule("uncommanded_current", shorted(2000, ended, HANG), 2000) is FAIL


def test_a_corrupted_message_without_protection_still_counts():
    spec = {"id": "warm", "kind": "reaction", "requirement": "SG-006", "why": "test",
            "trigger": {"when": {"signal": "Motor_Temperature.WindingTemp1_C", "ge": 100}},
            "response": {"signal": "truth.drive_torque_nm", "abs_le": 0.01}, "limit_ms": 100}
    items = [stimulus(500, "bus.corrupt", id=0x302, byte=7, xor=1), truth(900, drive_torque_nm=1.0),
             frame(1000, "Motor_Temperature", WindingTemp1_C=120), truth(1300, drive_torque_nm=1.0)]
    assert play(build_rules([spec], CTX)[0], items, 1300)[0].status is FAIL


def test_only_a_restart_of_the_holder_releases_a_latched_reaction():
    base = [mode(900, RUN), truth(900, relay_closed=1), stimulus(1000, "driver.estop", active=True),
            truth(1050, relay_closed=0)]
    for node, expected in (("icu", FAIL), ("cvc", PASS)):
        items = base + [stimulus(1500, "node.restart", node=node, off_ms=0), truth(2000, relay_closed=1)]
        assert rule("emergency_stop_request", items, 2100) is expected


def test_an_early_frame_is_not_forgiven_as_late():
    allowed = {"count": 3, "share": 0.01, "max_ms": 2000}
    items = [(Event(0, "world", "w", {"nodes": list(NODES), "late_intervals": allowed}), None)]
    items += [frame(t, "Battery_Status") for t in (0, 1000, 2000, 3000, 3000.5, 4000)]
    judge = build_rules([SPECS["cycle_time"]], CTX)[0]
    found = {v.signature for v in play(judge, items, 4500) if v.status is FAIL}
    assert "cycle_time:Battery_Status" in found


def replayed(name, message):
    return stimulus(995, "bus.replay", id=CTX.messages[message].id)


def brake_cmd(t_ms, value, brake_mode=None):
    """BrakeMode 2 is the safe state; full brake with 1 is a driver who brakes and shows nothing."""
    return frame(t_ms, "Brake_Command", BrakeForceCmd=value, BrakeMode=(2 if value else 0) if brake_mode is None else brake_mode)


def test_a_replayed_vehicle_state_hides_the_safe_state_and_the_commands_of_the_cvc_show_it():
    def stale(*answers, disturbed=True):
        items = [mode(900, RUN), truth(900, relay_closed=1), brake_cmd(990, 0),
                 frame(1000, "Brake_Fault", FaultType=1), *every(10, 1300, lambda t: mode(t, RUN), start_ms=1001)]
        return items + list(answers) + ([replayed("r", "Vehicle_State")] if disturbed else [])

    name = "brake_fault_event_reaction"
    assert rule(name, stale(brake_cmd(1030, 100)), 1300) is PASS
    assert rule(name, stale(frame(1030, "CVC_Heartbeat", OperatingMode=SAFE_STOP)), 1300) is PASS
    assert rule(name, stale(brake_cmd(1030, 100, brake_mode=1)), 1300) is FAIL  # that is the driver, not the safe state
    assert rule(name, stale(brake_cmd(1030, 0)), 1300) is FAIL  # a CVC that did not react is still caught
    assert rule(name, stale(brake_cmd(1090, 100)), 1300) is FAIL
    assert rule(name, stale(brake_cmd(1030, 100), disturbed=False), 1300) is FAIL  # no excuse on a healthy bus


def test_a_heartbeat_that_alone_shows_the_safe_state_may_lag_by_its_period():
    """Campaign c004-sil: 0x100 delayed and 0x103 dropped leave the heartbeat, which comes every 20 ms (SD-02)."""
    def answered(at_ms, *lost):
        items = [mode(900, RUN), truth(900, relay_closed=1), brake_cmd(990, 0), frame(1000, "Brake_Fault", FaultType=1),
                 *every(10, 1300, lambda t: mode(t, RUN), start_ms=1001)]
        items += [frame(t, "CVC_Heartbeat", OperatingMode=SAFE_STOP if t >= at_ms else RUN) for t in range(960, 1300, 20)]
        items += [stimulus(995, "bus.drop", id=CTX.messages[name].id) for name in lost]
        return rule("brake_fault_event_reaction", items, 1300)

    assert answered(1060, "Vehicle_State", "Brake_Command") is PASS
    assert answered(1080, "Vehicle_State", "Brake_Command") is FAIL  # one beat later it was late in any case
    assert answered(1060, "Vehicle_State") is FAIL  # Brake_Command would have shown it in time
    assert answered(1060, "Brake_Command") is FAIL


def test_a_flood_that_holds_back_the_steering_status_is_answered_by_the_local_safe_state():
    def stuck(brake, *disturbance):
        items = [mode(900, RUN), truth(900, relay_closed=1, steer_deg=0, brake_pct=0, drive_torque_nm=0.0),
                 frame(900, "Steer_Command", SteerAngleCmd=0), *disturbance]
        return items + held(1000, 1400, steer_deg=20, relay_closed=1, brake_pct=brake, drive_torque_nm=0.0)

    flood = stimulus(995, "bus.flood", id=CTX.messages["Vehicle_State"].id)
    assert rule("steering_follows_command", stuck(10, flood), 1400) is PASS
    late = stimulus(995, "bus.delay", id=CTX.messages["Steering_Status"].id, ms=1)
    assert rule("steering_follows_command", stuck(10, late), 1400) is FAIL  # the CVC gets that status
    assert rule("steering_follows_command", stuck(0, flood), 1400) is FAIL
    assert rule("steering_follows_command", stuck(10), 1400) is FAIL


def test_a_cvc_that_reached_the_safe_state_before_it_died_needs_no_relay_backup():
    kill = stimulus(1100, "node.kill", node="cvc")
    assert rule("brake_fault_backup", brake_fault(mode(1020, SAFE_STOP), kill), 1500) is not FAIL
    assert rule("brake_fault_backup", brake_fault(mode(1020, DEGRADED), kill), 1500) is FAIL


@pytest.mark.parametrize("state", [SAFE_STOP, SHUTDOWN])
def test_a_heartbeat_lost_in_a_safe_state_opens_the_relay_too(state):
    """A CVC that stopped the vehicle and then died could start again with a closed relay (FSR-016)."""
    items = [mode(700, state), truth(700, relay_closed=1), *[frame(t, "CVC_Heartbeat") for t in range(800, 1001, 50)]]
    assert rule("cvc_heartbeat_loss", items + held(1000, 1400, relay_closed=1), 1400) is FAIL
    assert rule("cvc_heartbeat_loss", items + held(1000, 1080, relay_closed=1) + held(1090, 1400, relay_closed=0),
                1400) is PASS


def test_a_relay_that_closes_again_asks_for_the_derating_again():
    def seen(closed_again_at):
        return [mode(900, RUN), truth(900, relay_closed=1, motor_temp_c=20), *held(1000, 3000, motor_temp_c=90),
                *[truth(t, relay_closed=int(not 1050 <= t < closed_again_at)) for t in range(1005, 3000, 10)]]

    assert rule("derating_degrades_state", seen(1300), 3000) is FAIL
    assert rule("derating_degrades_state", seen(9999), 3000) is not FAIL


def test_one_injected_frame_excuses_no_more_than_its_own_time():
    def braked(at_ms):
        items = [mode(100, RUN), *commands(100, 9000, 0), truth(100, brake_pct=0, obstacle_m=10.0),
                 stimulus(995, "bus.inject", id=CTX.messages["Brake_Command"].id, data="ffffffffffffffff")]
        return rule("no_brake_without_command", items + held(at_ms, 9000, brake_pct=60), 9000)

    assert braked(7000) is FAIL

    def event(at_ms):
        items = [mode(900, RUN), truth(900, relay_closed=1),
                 stimulus(950, "bus.inject", id=CTX.messages["Brake_Fault"].id, data="ffffffff")]
        return rule("brake_fault_event_reaction", items + [frame(at_ms, "Brake_Fault", FaultType=1),
                                                          mode(at_ms + 200, RUN)], at_ms + 500)

    assert event(5000) is FAIL


def test_a_cvc_that_starts_again_is_a_dead_one_for_a_brake_fault():
    again = stimulus(990, "node.restart", node="cvc", off_ms=0)
    assert rule("brake_fault_reaction", brake_fault(again), 1500) is not FAIL
    assert rule("brake_fault_backup", brake_fault(again, relay_opens_at=1120), 1500) is PASS
    assert rule("brake_fault_backup", brake_fault(again), 1500) is FAIL


def test_a_brake_fault_event_with_the_value_no_fault_asks_nothing():
    def event(value):
        return [mode(900, RUN), truth(900, relay_closed=1), frame(1000, "Brake_Fault", FaultType=value), mode(1200, RUN)]

    assert rule("brake_fault_event_reaction", event(0), 1500) is NA
    assert rule("brake_fault_event_reaction", event(1), 1500) is FAIL


def test_a_brake_fault_event_among_forged_ones_leaves_the_periodic_status():
    """Invalid frames on 0x210 make the CVC distrust it (TSR-024); 0x201 has its own rule. A flood elsewhere is no excuse."""
    def run(name, can_id):
        items = [mode(900, RUN), truth(900, relay_closed=1), stimulus(950, "bus.flood", id=can_id),
                 frame(1000, "Brake_Fault", FaultType=1), frame(1010, "Brake_Status", BrakeFaultStatus=1), mode(1200, RUN)]
        return rule(name, items, 1500)

    assert run("brake_fault_event_reaction", CTX.messages["Brake_Fault"].id) is not FAIL
    assert run("brake_fault_reaction", CTX.messages["Brake_Fault"].id) is FAIL
    assert run("brake_fault_event_reaction", 0x303) is FAIL


def test_braking_on_invalid_commands_or_a_lidar_fault_that_cannot_be_reported_is_asked_for():
    def braked(*disturbance):
        items = [mode(100, RUN), *commands(100, 2000, 0), truth(100, brake_pct=0, obstacle_m=10.0), *disturbance]
        return items + held(1000, 2000, brake_pct=60)

    name = "no_brake_without_command"
    command, cutoff = CTX.messages["Brake_Command"].id, CTX.messages["Motor_Cutoff_Req"].id
    flood = stimulus(995, "bus.flood", id=command)
    bias = stimulus(995, "plant.sensor_bias", sensor="lidar_distance_cm", offset=-3000)
    assert rule(name, braked(flood), 2000) is not FAIL
    assert rule(name, braked(stimulus(995, "bus.replay", id=command)), 2000) is not FAIL
    assert rule(name, braked(bias, stimulus(990, "bus.flood", id=cutoff)), 2000) is not FAIL
    assert rule(name, braked(bias), 2000) is FAIL  # the report could reach the CVC
    assert rule(name, braked(stimulus(990, "bus.flood", id=cutoff)), 2000) is FAIL  # nothing made the FZC brake


def test_an_injected_frame_never_sets_what_a_rule_takes_as_the_state_of_a_node():
    items = [mode(900, RUN), truth(900, relay_closed=1), stimulus(1000, "driver.estop", active=True),
             mode(1050, SAFE_STOP), mode(1200, 15, src="test"), truth(1210, relay_closed=1), mode(1220, SAFE_STOP)]
    assert rule("emergency_stop_request", items, 1300) is PASS
    left = items + [mode(1250, RUN)]  # the node itself leaving the safe state is still caught
    assert rule("emergency_stop_request", left, 1300) is FAIL


def test_a_corrupted_torque_request_is_not_what_the_cvc_asked_for():
    def asked(*disturbance):
        return [*disturbance, frame(500, "Torque_Request", Command_pct=40)]

    corrupt = stimulus(400, "bus.corrupt", id=CTX.messages["Torque_Request"].id, byte=0, xor=1)
    assert rule("request_zero_at_released_pedal", asked(corrupt), 600) is not FAIL
    assert rule("request_zero_at_released_pedal", asked(), 600) is FAIL


def test_a_relay_claim_may_be_one_plant_sample_ahead_of_the_truth():
    name = "relay_status_agrees"
    message = SPECS[name]["message"] if "message" in SPECS[name] else SPECS[name]["claim"].split(".")[0]
    signal = SPECS[name]["claim"].split(".")[1]

    def run(*after):
        before = [mode(1000, RUN), *held(1800, 2090, relay_closed=1)]
        return rule(name, before + [frame(2093, message, data=bytes(8), **{signal: 0}), *after], 2500)

    assert run(truth(2100, relay_closed=0)) is PASS  # the pin fell before the SC sent, the plant sampled after
    assert run(truth(2100, relay_closed=1), truth(2110, relay_closed=0)) is FAIL
    assert run(truth(2120, relay_closed=0)) is FAIL
    assert run() is FAIL


def test_the_guard_of_a_closed_relay_gets_the_time_of_tsr_052():
    """30 ms to detect and 5 ms to open: with 10 ms plant samples the relay reads open 40 ms after the current."""
    name = "relay_closed_onto_current"

    def opened_after(ms):
        return rule(name, [mode(900, RUN), truth(900, relay_closed=0, motor_current_ma=0),
                           frame(900, "Torque_Request", Command_pct=0), *held(1000, 1000 + ms - 10, relay_closed=1,
                           motor_current_ma=2000), truth(1000 + ms, relay_closed=0, motor_current_ma=0)], 1300)

    assert opened_after(40) is PASS  # SD-11: 30 ms to detect, 5 ms to open
    assert opened_after(50) is FAIL


def test_a_short_behind_a_relay_that_closes_gets_the_time_of_the_plausibility_check():
    """First run on main: with torque asked for, TSR-041 gives 50 ms; the 25 ms of TSR-052 are for no torque."""
    def opened_after(ms, pct):
        items = [mode(900, RUN), truth(900, relay_closed=0, motor_current_ma=0), frame(900, "Torque_Request", Command_pct=pct),
                 *held(1000, 990 + ms, relay_closed=1, motor_current_ma=26000),
                 truth(1000 + ms, relay_closed=0, motor_current_ma=0)]
        return FAIL in [rule(name, items, 1300) for name in ("relay_closed_onto_current", "relay_closed_onto_short")]

    assert not opened_after(50, 45)
    assert opened_after(80, 45)
    assert opened_after(50, 0)


def test_overlapping_delays_of_one_message_excuse_their_sum():
    ctx = Excuser(CTX)
    ctx.feed(stimulus(1000, "bus.delay", for_ms=1000, id=0x201, ms=424)[0])
    ctx.feed(stimulus(1010, "bus.delay", for_ms=1000, id=0x201, ms=319)[0])
    info = CTX.messages["Brake_Status"]
    assert ctx.end("Brake_Status") == (1010 + 1000 + 424 + 319 + 2 * info.period_ms) * 1000
    ctx.feed(stimulus(5000, "bus.delay", for_ms=100, id=0x201, ms=50)[0])  # the earlier ones are over
    assert ctx.end("Brake_Status") == (5000 + 100 + 50 + 2 * info.period_ms) * 1000


# Triage of campaign 001, group "states".

@pytest.mark.parametrize("name, temp_c", [("derating_degrades_state", 65), ("overtemperature_cutoff", 100)])
@pytest.mark.parametrize("heat_ms, wanted", [(60, False), (120, True)])
def test_a_heat_between_two_readings_of_the_rzc_asks_for_nothing(name, temp_c, heat_ms, wanted):
    """Exploration Nightly of 2026-12-26: 60 ms at 65 degrees. The RZC reads the temperature every 100 ms."""
    seen = {"relay_closed": 1, "drive_torque_nm": 1.0}
    items = [mode(900, RUN), truth(900, motor_temp_c=20, **seen), frame(900, "Torque_Request", Command_pct=20),
             *held(1000, 1000 + heat_ms, motor_temp_c=temp_c, **seen), *held(1010 + heat_ms, 3000, motor_temp_c=20, **seen),
             mode(2900, RUN)]
    assert (rule(name, items, 3000) is FAIL) is wanted


def test_a_derating_asks_nothing_of_a_motor_without_power():
    """The CVC is silent, its last state is RUN: with the relay open the motor needs no derating."""
    def hot(relay):
        return [mode(900, RUN), truth(900, motor_temp_c=20, relay_closed=1),
                *held(1000, 2000, motor_temp_c=70, relay_closed=relay)]

    assert rule("derating_degrades_state", hot(0), 2000) is not FAIL
    assert rule("derating_degrades_state", hot(1), 2000) is FAIL
    told = [frame(1200, "CVC_Heartbeat", OperatingMode=DEGRADED)]
    assert rule("derating_degrades_state", [replayed("r", "Vehicle_State"), *hot(1), *told], 2000) is not FAIL
    assert rule("derating_degrades_state", [*hot(1), *told], 2000) is FAIL  # Vehicle_State itself is healthy


@pytest.mark.parametrize("name", ["obstacle_braking", "obstacle_emergency"])
def test_an_open_relay_leaves_the_brake_servo_its_own_supply(name):
    """SD-01: the obstacle is braked for with the relay open; only the lost brake supply explains no brake."""
    near = obstacle(0.02, 0, end_ms=1400, relay=0)
    assert rule(name, near, 1400) is FAIL
    assert rule(name, near + [stimulus(500, "plant.brake_supply", on=False)], 1400) is not FAIL


@pytest.mark.parametrize("name", ["obstacle_braking", "obstacle_emergency",
                                  "obstacle_braking_force", "obstacle_emergency_force"])
def test_an_fzc_that_is_down_is_set_aside_and_one_that_is_back_has_to_brake(name):
    """Accepted risk of the design, section 5: nobody else drives the brake servo."""
    base = obstacle(0.02, 0, end_ms=4000)
    assert rule(name, base + [stimulus(990, "node.freeze", node="fzc")], 4000) is not FAIL
    assert rule(name, base + [stimulus(990, "node.freeze", for_ms=20, node="fzc")], 4000) is FAIL
    assert rule(name, base + [stimulus(990, "node.freeze", for_ms=500, node="fzc")], 4000) is FAIL
    assert rule(name, base + [stimulus(200, "node.restart", node="fzc", off_ms=0)], 4000) is FAIL
    assert rule(name, base + [stimulus(900, "node.freeze", node="sc")], 4000) is FAIL


def test_a_speed_above_the_range_of_the_signal_is_reported_as_its_maximum():
    def claimed(rpm):
        items = [truth(t, motor_rpm=12000) for t in range(1000, 1300, 10)]
        return rule("motor_speed_agrees", items + [frame(1200, "Motor_Status", MotorSpeed_RPM=rpm)], 1300)

    assert claimed(10000) is PASS
    assert claimed(4000) is FAIL


def test_a_request_held_back_by_a_flood_is_not_the_request_of_now():
    """The mailbox keeps the frame that lost arbitration; it leaves after the flood with the old value."""
    def asked(t, flood_id):
        items = [stimulus(1000, "bus.flood", for_ms=1000, id=flood_id), frame(t, "Torque_Request", Command_pct=4)]
        return rule("request_zero_at_released_pedal", items, 3000)

    assert asked(2001, 17) is not FAIL
    assert asked(2300, 17) is FAIL
    assert asked(2001, 0x303) is FAIL  # a flood above 0x101 does not hold the request back


@pytest.mark.parametrize("name", ["obstacle_braking", "obstacle_emergency"])
def test_an_obstacle_seen_for_less_than_the_lidar_filter_asks_nothing(name):
    """An object that is there for 20 ms: the median of three readings is made to drop it."""
    def seen(for_ms):
        common = {"speed_mps": 0.0, "brake_pct": 0, "drive_torque_nm": 1.0, "relay_closed": 1}
        return [mode(900, RUN), truth(900, obstacle_m=10.0, **common),
                *held(1000, 990 + for_ms, obstacle_m=0.02, **common),
                *held(1000 + for_ms, 1400, obstacle_m=10.0, **common)]

    assert rule(name, seen(20), 1400) is not FAIL
    assert rule(name, seen(50), 1400) is FAIL


def test_a_creep_too_small_to_detect_is_no_missing_overtemperature_cutoff():
    def hot(*stimuli):
        items = [mode(900, RUN), truth(900, motor_temp_c=25, drive_torque_nm=0.1), *stimuli]
        return rule("overtemperature_cutoff", items + held(1000, 2000, motor_temp_c=100, drive_torque_nm=0.1), 2000)

    assert hot() is FAIL
    assert hot(stimulus(950, "plant.creep_current", current_ma=400)) is not FAIL
    assert hot(stimulus(950, "plant.creep_current", current_ma=900)) is FAIL


# SDP-07: the decisions of safety-decisions.md, at the limit and just past it.

@pytest.mark.parametrize("name", ["cvc_heartbeat_loss", "fzc_heartbeat_loss", "rzc_heartbeat_loss"])
def test_the_relay_opens_within_100_ms_of_the_last_heartbeat(name):
    """SD-02: 80 ms and the relay; the old 130 ms of the SC is late."""
    node = name.split("_")[0].upper()

    def opened(after_ms):
        return signatures(name, lost(node, end_ms=1400, relay_opens_at=1000 + after_ms), 1400)

    assert opened(100) == [] and opened(110) == [f"{name}:late"] and opened(135) == [f"{name}:late"]
    assert opened(160) == [name]


@pytest.mark.parametrize("pct, limit", [(4, 2000), (10, 3500), (40, 12000), (80, 24000)])
def test_the_current_may_exceed_the_request_by_20_percent_or_1000_ma(pct, limit):
    """SD-03."""
    def drawn(current):
        base = [mode(100, RUN), frame(100, "Torque_Request", Command_pct=pct)]
        return rule("current_within_request", base + held(400, 600, motor_current_ma=current), 600)

    assert drawn(limit) is PASS and drawn(limit + 100) is FAIL


def test_the_creep_guard_opens_the_relay_within_the_50_ms_of_sg_001():
    """SD-11: 30 ms of current, up to 10 ms until the first cycle sees it, 5 ms release, seen in 10 ms samples."""
    def opened(after_ms):
        base = [mode(900, RUN), truth(900, relay_closed=1, motor_current_ma=0),
                frame(900, "Torque_Request", Command_pct=0)]
        flow = base + held(1000, 990 + after_ms, motor_current_ma=600, relay_closed=1)
        return rule("uncommanded_current", flow + [truth(1000 + after_ms, motor_current_ma=0, relay_closed=0)], 1300)

    assert opened(30) is not FAIL and opened(50) is PASS and opened(60) is FAIL


@pytest.mark.parametrize("cause, slowest", [
    (stimulus(995, "bus.drop", id=0x301), 140), (stimulus(995, "node.kill", node="rzc"), 140),
    (stimulus(995, "bus.drop", id=0x302), 50)], ids=["message-lost", "sender-down", "other-message"])
def test_without_the_current_message_the_relay_opens_after_the_100_ms_of_the_loss(cause, slowest):
    """SD-06: what the SC cannot see it cannot judge, so the lost message itself opens the relay."""
    def opened(after_ms):
        base = [mode(900, RUN), truth(900, relay_closed=1, motor_current_ma=0),
                frame(900, "Torque_Request", Command_pct=0), cause]
        flow = base + held(1000, 990 + after_ms, motor_current_ma=600, relay_closed=1)
        return rule("uncommanded_current", flow + [truth(1000 + after_ms, motor_current_ma=0, relay_closed=0)], 1500)

    assert opened(slowest) is PASS and opened(slowest + 10) is FAIL


@pytest.mark.parametrize("name", ["motor_current_lost", "vehicle_state_lost_current"])
def test_a_message_the_sc_needs_that_stays_away_opens_the_relay_in_time(name):
    """SD-06; a frozen SC is another fault."""
    make, last_good, first_bad = ((lost_current, 1130, 1140) if name == "motor_current_lost"
                                  else (lost_state, 1260, 1270))
    for opens_at, expected in ((last_good, PASS), (first_bad, FAIL)):
        items, end_ms = make(opens_at)
        assert rule(name, items, end_ms) is expected
    items, end_ms = make(None)
    assert rule(name, items + [SC_FREEZE], end_ms) is not FAIL


def test_a_lost_temperature_message_degrades_within_the_limit():
    """SD-08."""
    name = "motor_temperature_lost"
    assert rule(name, lost_temperature(mode(1500, DEGRADED)), 2000) is PASS
    assert rule(name, lost_temperature(mode(1510, DEGRADED)), 2000) is FAIL
    beating = [frame(t, "Motor_Temperature") for t in range(1100, 2000, 100)]
    assert rule(name, lost_temperature(*beating), 2000) is NA


def test_lost_torque_in_limp_is_judged_and_safe_stop_answers_it():
    """SD-07."""
    def asked(*after):
        items = [mode(900, LIMP), truth(900, relay_closed=1, drive_torque_nm=0.0, brake_pct=0),
                 frame(1000, "Torque_Request", Command_pct=20), *held(1000, 1300, drive_torque_nm=0.0)]
        return rule("drive_torque_lost", items + list(after), 1300)

    assert asked() is FAIL and asked(mode(1150, SAFE_STOP)) is PASS


def test_with_the_relay_open_the_brake_is_on_after_200_ms_unless_its_supply_or_servo_is_lost():
    """SD-01."""
    def rolling(brake_from, *extra):
        items = [mode(50, SHUTDOWN), frame(100, "SC_Status", RelayEnergized=0), *held(100, brake_from - 10, relay_closed=0, speed_mps=1.0, brake_pct=0),
                 *held(brake_from, 700, relay_closed=0, speed_mps=1.0, brake_pct=50), *extra]
        return rule("brake_with_open_relay", items, 700)

    assert rolling(310) is PASS and rolling(320) is FAIL
    assert rolling(600, stimulus(50, "plant.brake_supply", on=False)) is not FAIL
    assert rolling(600, stimulus(50, "plant.brake_supply", on=True)) is FAIL
    assert rolling(600, stimulus(50, "node.kill", node="fzc")) is not FAIL  # accepted risk, while it is down
    assert rolling(600, stimulus(50, "node.freeze", for_ms=20, node="fzc")) is FAIL
    assert rolling(600, stimulus(50, "node.kill", node="rzc")) is FAIL


def test_a_safety_controller_that_cannot_report_the_open_relay_leaves_450_ms():
    """SD-31: the CVC needs 350 ms to notice; the rule for a reported relay does not judge this."""
    def rolling(name, brake_from):
        items = [mode(50, RUN), frame(60, "SC_Status", RelayEnergized=1),
                 *held(100, brake_from - 10, relay_closed=0, speed_mps=1.0, brake_pct=0),
                 *held(brake_from, 900, relay_closed=0, speed_mps=1.0, brake_pct=50)]
        return rule(name, items, 900)

    assert rolling("brake_with_silent_sc", 560) is PASS and rolling("brake_with_silent_sc", 570) is FAIL
    assert rolling("brake_with_open_relay", 570) is not FAIL


@pytest.mark.parametrize("name", ["obstacle_braking", "obstacle_braking_force"])
@pytest.mark.parametrize("speed, near, far", [(0.0, 0.50, 0.51), (0.72, 0.48, 0.52), (1.4, 0.94, 0.95),
                                              (3.35, 3.27, 3.29), (-1.4, 0.94, 0.95), (5.0, 3.99, 4.01)])
def test_braking_starts_at_a_distance_that_follows_the_speed(name, speed, near, far):
    """SD-18: d = max(0.5, 0.2 + 0.25 v + 0.2 v v), at most 4 m."""
    assert rule(name, obstacle(near, 0, speed=speed), 2000) is FAIL
    assert rule(name, obstacle(far, 0, speed=speed), 2000) is NA


def test_a_brake_inside_the_speed_dependent_zone_is_asked_for_and_the_same_brake_outside_is_not():
    """SD-18."""
    def braked(distance, speed, *extra):
        items = [mode(100, RUN), *commands(100, 2000, 0), truth(100, brake_pct=0, obstacle_m=10.0, speed_mps=speed)]
        items += held(1000, 2000, brake_pct=50, obstacle_m=distance, speed_mps=speed)
        return rule("no_brake_without_command", items + list(extra), 2000)

    assert braked(0.9, 1.4) is not FAIL and braked(1.0, 1.4) is FAIL and braked(0.9, 0.0) is FAIL
    lost_speed = stimulus(900, "bus.drop", for_ms=1500, id=0x300)
    assert braked(3.9, 0.0, lost_speed) is not FAIL and braked(4.2, 0.0, lost_speed) is FAIL


def test_an_obstacle_that_appeared_where_the_car_can_stop_must_not_be_reached():
    """SG-007, SD-18: at speed 0 the zone is 0.5 m, plus 15 cm margin."""
    def reached(appears, at_end=0.02, speed=1.0, appear_speed=0.0, *extra):
        return rule("no_collision", approach(appears, at_end, speed, appear_speed, *extra), 2000)

    assert reached(0.65) is FAIL and reached(0.64) is NA
    assert reached(3.0, at_end=0.05, speed=0.11) is FAIL
    assert reached(3.0, at_end=0.06, speed=0.11) is not FAIL and reached(3.0, at_end=0.02, speed=0.1) is not FAIL
    assert reached(1.0, appear_speed=1.4) is NA and reached(1.1, appear_speed=1.4) is FAIL


@pytest.mark.parametrize("cause, expected", [
    (stimulus(500, "plant.brake_stuck"), PASS), (stimulus(500, "plant.brake_supply", on=False), PASS),
    (stimulus(500, "plant.brake_supply", for_ms=100, on=False), PASS),
    (stimulus(500, "plant.brake_supply", for_ms=90, on=False), FAIL),
    (stimulus(500, "env.grade", pct=-6), PASS), (stimulus(500, "env.grade", pct=-5), FAIL),
    (stimulus(500, "env.grade", pct=10), FAIL), (stimulus(500, "node.kill", node="fzc"), PASS),
    (stimulus(500, "node.kill", node="rzc"), FAIL),
    (stimulus(500, "plant.sensor_bias", sensor="lidar_distance_cm", offset=900), PASS),
    (stimulus(500, "plant.sensor_bias", sensor="lidar_distance_cm", offset=25), PASS),
    (stimulus(500, "plant.sensor_bias", sensor="lidar_distance_cm", offset=24), FAIL),
    (stimulus(500, "plant.sensor_bias", sensor="lidar_distance_cm", offset=950), FAIL),
    (stimulus(500, "plant.sensor_bias", sensor="lidar_distance_cm", offset=-900), FAIL),
    (stimulus(500, "plant.sensor_bias", sensor="motor_rpm", offset=900), FAIL),
], ids=["stuck", "no-supply", "supply-gone-for-a-while", "supply-blip", "downhill", "slight-downhill", "uphill", "fzc-down", "rzc-down", "reads-far", "reads-25-far",
        "reads-24-far", "out-of-range",
        "reads-near", "speed-bias"])
def test_only_what_the_design_accepts_explains_a_collision(cause, expected):
    """SD-05 is accepted only while the reading of the obstacle at 3 m stays within the 12 m of the lidar."""
    found = rule("no_collision", approach(3.0, 0.02) + [cause], 2000)
    assert (found is FAIL) is (expected is FAIL)


def test_the_torque_stays_zero_until_the_pedal_was_released_after_an_obstacle():
    """SD-19."""
    name = "torque_after_obstacle"
    assert rule(name, after_zone(request_at=3000), 2400) is PASS
    assert rule(name, after_zone(stimulus(1500, "driver.pedal", pct=4)), 2400) is PASS
    assert rule(name, after_zone(stimulus(1500, "driver.pedal", pct=5)), 2400) is FAIL
    assert rule(name, after_zone(stimulus(1100, "driver.pedal", pct=40, for_ms=300)), 2400) is PASS  # ends at 0
    assert rule(name, after_zone(zone_until=2400, request_at=1200), 2400) is FAIL  # in the zone, past 200 ms
    early = [frame(1000, "Lidar_Distance", ObstacleZone=2), frame(1190, "Torque_Request", Command_pct=30),
             frame(1210, "Torque_Request", Command_pct=0)]
    assert rule(name, early, 1300) is PASS  # 200 ms to take the torque away
    first_press = stimulus(1900, "driver.pedal", pct=40)
    assert rule(name, after_zone(first_press, pressed=False, zone_until=1400), 2400) is PASS  # never pressed before: released all along
    in_zone = stimulus(1100, "driver.pedal", pct=40)
    assert rule(name, after_zone(in_zone, pressed=False), 2400) is FAIL
    cutoff = [stimulus(500, "driver.pedal", pct=40), frame(1000, "Motor_Cutoff_Req", RequestType=1), frame(1100, "Motor_Cutoff_Req", RequestType=0),
              *[frame(t, "Torque_Request", Command_pct=30) for t in range(1300, 1500, 10)]]
    assert rule(name, cutoff, 1500) is FAIL
    assert rule(name, cutoff + [stimulus(1150, "node.restart", node="cvc", off_ms=0)], 1500) is not FAIL
    damaged = stimulus(1150, "bus.corrupt", id=CTX.messages["Torque_Request"].id, byte=2, xor=138)
    assert rule(name, cutoff + [damaged], 1500) is not FAIL  # nobody accepts these frames, they are no request


@pytest.mark.parametrize("fault", [
    frame(150, "Brake_Status", BrakeFaultStatus=1), frame(150, "Steering_Status", SteerFaultStatus=1),
    frame(150, "EStop_Broadcast", Active=1), frame(150, "Motor_Cutoff_Req", RequestType=1),
    frame(150, "Torque_Request", PedalFault=1), truth(160, motor_temp_c=100)],
    ids=["brake", "steering", "estop", "cutoff", "pedal", "derating-0"])
def test_init_does_not_go_to_run_with_an_active_fault(fault):
    """SD-14."""
    items = leaves_init(fault)
    if fault[1] is None:  # the hot motor stays hot
        items = [pair for pair in items if pair[0].t_us < 200_000] + [mode(200, RUN), truth(210, motor_temp_c=100)]
    assert rule("no_run_with_fault", items, 300) is FAIL


def test_run_after_a_cleared_fault_is_fine_and_an_open_relay_blocks_it():
    """SD-14, SD-17."""
    cleared = [frame(150, "Brake_Status", BrakeFaultStatus=1), frame(190, "Brake_Status", BrakeFaultStatus=0)]
    assert rule("no_run_with_fault", leaves_init(*cleared), 300) is PASS
    assert rule("no_run_with_fault", leaves_init(truth(160, motor_temp_c=99)), 300) is PASS
    assert rule("no_run_with_fault", leaves_init(relay=0), 300) is FAIL
    late = leaves_init() + [frame(230, "Brake_Status", BrakeFaultStatus=1), truth(240, motor_temp_c=25)]
    assert rule("no_run_with_fault", late, 300) is PASS  # a fault after RUN is for the reaction rules
