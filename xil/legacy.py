# SPDX-License-Identifier: Apache-2.0
"""Import the old SIL, HIL and PIL scenario files as xil.scenario/1 files and report what could not be carried over.

Time: the first action is at 6000 ms (the vehicle reaches RUN after about 5 s); the old waits set the distances.
A check without a deadline of its own starts where the old runner judged it: after the last wait.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import cantools
import yaml

from xil import scenario
from xil.contract import Stimulus

ROOT = Path(__file__).resolve().parent.parent
START_MS = 6000
BOOT_MS = 6000
PRESENT_MS = 1000
DTC_WITHIN_MS = 5000
ZONES = ("fzc", "rzc", "bcm", "icu", "tcu", "sc")

# What each named fault scenario of the old fault service did: (offset_ms, action, args), and how long it ran.
FAULTS: dict[str, tuple[list[tuple[int, str, dict]], int]] = {
    "normal_drive": ([(0, "driver.pedal", {"pct": 50})], 250),
    "estop": ([(0, "driver.estop", {"active": True})], 0),
    "overcurrent": ([(0, "driver.pedal", {"pct": 95}), (500, "plant.overcurrent", {"current_ma": 28000})], 1500),
    "steer_fault": ([(0, "plant.steer_stuck", {"deg": 45})], 500),
    "motor_overtemp": ([(i * 500, "plant.motor_temp", {"temp_c": temp}) for i, temp in
                        enumerate((25.0, 40.0, 55.0, 70.0, 85.0, 91.2, 97.5, 103.8, 110.0))], 4000),
    "battery_low": ([(i * 500, "plant.battery", {"mv": mv}) for i, mv in
                     enumerate((12600, 11867, 11133, 10400, 10229, 10057, 9886, 9714, 9543, 9371, 9200,
                                8760, 8320, 7880, 7440, 7000))], 9500),
}
FAULT_REMARKS = {
    "normal_drive": "the single neutral steer and brake frames of normal_drive are not sent (the CVC overwrites them)",
    "motor_overtemp": "the temperature ramp is sampled every 500 ms",
    "battery_low": "the voltage ramp is sampled every 500 ms",
}
FAULT_LOSSES = {"battery_low": "the state of charge forced along with the voltage (plant.battery has none)"}

# Keys of the old value checks and the signal each one means.
FIELDS = {"estop_active": "Active", "torque_request": "Command_pct", "steer_angle": "SteerAngleCmd",
          "battery_voltage_mv": "BatteryVoltage_mV", "steer_fault_status": "SteerFaultStatus",
          "motor_temp": "WindingTemp1_C", "rpm": "MotorSpeed_RPM"}
MAIN_SIGNAL = {0x301: "Phase_mA", 0x302: "WindingTemp1_C"}
NO_COUNTERPART = {
    "alive_counter_wrap": "number of alive counter wraps; only the standing end-to-end rule judges the counters",
    "can_timing_jitter": "heartbeat jitter limit; only the standing rules judge it: 10 percent for CVC, FZC and RZC, "
                         "looser (20 percent and 2 ms) for the others",
    "battery_soc_monotonic": "battery charge only falls; Battery_Status carries no charge signal",
    "no_stuck_signals": "no more than 200 identical frames in a row",
    "fault_priority": "neither fault masks the other; only the two separate DTC checks remain",
    "mqtt_message": "an MQTT alert of the gateway; the gateway is not part of a world",
    "mqtt_payload_field": "a field of an MQTT alert of the gateway; the gateway is not part of a world",
}

# What a description demands and the old keys did not check, per old id.
EXTRA_CHECKS: dict[str, list[dict[str, Any]]] = {
    "SIL-002": [{"check": "signal_range", "signal": "Motor_Status.MotorSpeed_RPM", "min": 1, "from_ms": 56250}],
    "SIL-003": [{"check": "state_kept", "state": ["SAFE_STOP", "SHUTDOWN"], "from_ms": 13250}],
    "SIL-006": [{"check": "state_reached", "state": "DEGRADED", "after_ms": START_MS, "within_ms": 9500}],
    "HIL-024": [{"check": "frame_seen", "message": "UDS_Resp_TCU", "after_ms": START_MS, "within_ms": 2000}],
    "HIL-025": [{"check": "frame_seen", "message": "UDS_Resp_TCU", "after_ms": START_MS, "within_ms": 2000}],
    "HIL-030": [{"check": "dtc_seen", "number": 0xE301, "within_ms": 11000}],
    "HIL-031": [{"check": "dtc_seen", "number": 0xD001, "within_ms": 11000}],
    "HIL-032": [{"check": "dtc_seen", "number": 0xE202, "within_ms": 11000}],
    "HIL-034": [{"check": "dtc_seen", "number": 0xE302, "within_ms": 11000}],
    "HIL-062": [{"check": "no_dtc"}],
    "HIL-064": [{"check": "no_dtc"}],
}
REMARKS: dict[str, str] = {
    "SIL-002": "the description demands a turning motor, which the old file did not check",
    "SIL-003": "the description demands that SAFE_STOP latches; it is checked as the state being kept",
    "SIL-006": "the description demands DEGRADED before SAFE_STOP, which the old file did not check",
    "HIL-013": "the description names frame 0x360, the check 0x016; 0x016 (BCM_Heartbeat) is in the DBC and is used",
    "HIL-022": "the description says a 100 ms period, the check 500 ms",
    "HIL-024": "the old check waived the TCU response the description demands; it is checked here",
    "HIL-025": "the old check waived the TCU response the description demands; it is checked here",
    "HIL-030": "the description allows DEGRADED or SAFE_STOP and not RUN; the state range also admits LIMP",
    "HIL-031": "the description demands SAFE_STOP and the DTC; RUN is not accepted",
    "HIL-032": "the description demands SAFE_STOP and the DTC; RUN is not accepted. The old brake_fault set a "
               "flag in the old plant; here the brake servo sticks at 50 percent",
    "HIL-034": "the description demands the DTC, which the old file did not check",
    "HIL-064": "no_dtc is stricter than the description, which only rules out the watchdog DTC",
}
EXTRA_LOSSES: dict[str, list[str]] = {
    "SIL-005": ["SAFE_STOP after the loss of the CVC (the CVC that reports the state is stopped)"],
    "SIL-010": ["power derating above 80 degC (in the description, never checked)"],
    "SIL-013": ["fault counts kept across the reset (in the description, never checked)"],
    "HIL-021": ["that the indicator follows the command (only the presence of Indicator_State is checked)"],
    "HIL-061": ["that the two heartbeats do not collide on the bus"],
    "HIL-064": ["no heartbeat gap above 125 ms"],
    "SIL-015": ["DTCs still readable after the power cycle (in the description, never checked)"],
    "HIL-004": ["the steering angle follows the command, and virtual sensor frame 0x600 (description only)"],
    "HIL-005": ["the brake position follows the command, and virtual sensor frame 0x600 (description only)"],
    "HIL-050": ["the response bytes 0x7E 0x00 (only the presence of the response is checked)"],
    "HIL-051": ["the response bytes 0x62 F1 90 (only the presence of the response is checked)"],
    "HIL-052": ["the VIN content and its multi-frame transfer (only the first response frame is checked)"],
    "HIL-053": ["the response bytes and the current value (only the presence of the response is checked)"],
    "HIL-055": ["the negative response 0x7F 0x22 0x31 (any response passes)"],
}


class NotConvertible(Exception):
    """The file holds an action without a counterpart."""


@dataclass
class Result:
    source: str
    scenario: scenario.Scenario | None = None
    lost: list[str] = field(default_factory=list)
    remarks: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.scenario is None:
            return "not possible"
        return "partly" if self.lost else "full"


@cache
def _dbc():
    return cantools.database.load_file(str(ROOT / "gateway" / "taktflow_vehicle.dbc"))


def _number(value: Any) -> int:
    return int(value, 0) if isinstance(value, str) else int(value)


def _message(can_id: Any):
    return _dbc().get_message_by_frame_id(_number(can_id))


def _signal(can_id: Any, short: str) -> tuple[str, Any]:
    message = _message(can_id)
    return f"{message.name}.{short}", message.get_signal_by_name(f"{message.name}_{short}")


def _first(table: dict, *keys: str, default: Any = None) -> Any:
    """The value of the first key that is there: old and repaired spellings."""
    return next((table[key] for key in keys if key in table), default)


class _Timeline:
    """Turns the old setup and steps into absolute times."""

    def __init__(self, result: Result):
        self.result = result
        self.t = START_MS
        self.steps: list[scenario.Step] = []
        self.checks: list[dict[str, Any]] = []
        self.marks: dict[str, int] = {}
        self.last_action: int | None = None
        self.first_action: int | None = None

    def add(self, action: str, args: dict, at_ms: int | None = None) -> None:
        at_ms = self.t if at_ms is None else at_ms
        self.steps.append(scenario.Step(at_ms, Stimulus(action, args)))
        self.first_action = at_ms if self.first_action is None else self.first_action
        self.last_action = at_ms if self.last_action is None else max(self.last_action, at_ms)

    @property
    def trigger(self) -> int:
        return START_MS if self.last_action is None else self.last_action

    def run(self, rows: list[dict], in_setup: bool) -> None:
        for row in rows:
            action = row.get("action", "")
            handler = getattr(self, f"_do_{action}", None)
            if handler is None:
                raise NotConvertible(f"step action {action!r} has no counterpart")
            handler(row, in_setup)

    def _do_wait(self, row: dict, in_setup: bool) -> None:
        if not (in_setup and self.last_action is None):
            self.t += round(float(row.get("seconds", 1)) * 1000)

    _do_poll = _do_wait

    def _do_wait_state(self, row: dict, in_setup: bool) -> None:
        check = {"check": "state_reached", "state": row.get("state", "RUN")}
        if self.last_action is None:
            check["within_ms"] = START_MS if in_setup else round(float(row.get("timeout", 20)) * 1000)
        else:
            check.update(after_ms=self.t, within_ms=round(float(row.get("timeout", 20)) * 1000))
            self.t += BOOT_MS
        self.checks.append(check)

    def _do_reset(self, row: dict, in_setup: bool) -> None:
        if in_setup:
            return  # every run starts from a fresh world
        if "CubeProgrammer" not in str(row.get("description", "")):
            raise NotConvertible("a fault reset in the middle of a run")
        self.add("node.restart", {"node": "cvc"})
        self.marks["restart"] = self.t
        self.result.remarks.append("the old runner reset only the plant; the description demands a CVC reset")

    def _do_reset_faults(self, row: dict, in_setup: bool) -> None:
        raise NotConvertible("clearing all injected faults in the middle of a run")

    def _do_verify_heartbeat(self, row: dict, in_setup: bool) -> None:
        self.checks.append({"check": "frame_seen", "message": _message(row["can_id"]).name,
                            "after_ms": self.t - PRESENT_MS, "within_ms": PRESENT_MS})

    def _do_record_baseline(self, row: dict, in_setup: bool) -> None:
        self.result.remarks.append(f"baseline {row.get('metric')} is not recorded; no check compares against it")

    def _do_docker_stop(self, row: dict, in_setup: bool) -> None:
        self.add("node.kill", {"node": row["container"]})
        self.marks["kill"] = self.t

    def _do_docker_start(self, row: dict, in_setup: bool) -> None:
        self.add("node.restart", {"node": row["container"]})
        self.marks["restart"] = self.t

    def _do_docker_restart(self, row: dict, in_setup: bool) -> None:
        for node in row["containers"]:
            self.add("node.restart", {"node": node})
        self.marks["restart"] = self.t

    def _do_exclude_ecu(self, row: dict, in_setup: bool) -> None:
        ecu = row["ecu"].lower()
        heartbeat = _dbc().get_message_by_name(f"{row['ecu'].upper()}_Heartbeat")
        self.add("bus.drop", {"id": heartbeat.frame_id, "src": ecu})

    def _do_inject_scenario(self, row: dict, in_setup: bool) -> None:
        self._fault(row["name"])

    def _do_inject_fault(self, row: dict, in_setup: bool) -> None:
        self._fault(row.get("type", ""))

    def _fault(self, name: str) -> None:
        if name == "reset":
            self._power_cycle()
            return
        if name not in FAULTS:
            raise NotConvertible(f"fault scenario {name!r} is unknown")
        actions, length = FAULTS[name]
        for offset, action, args in actions:
            self.add(action, dict(args), self.t + offset)
        self.marks.setdefault(name, self.t)
        self.t += length
        if name in FAULT_REMARKS:
            self.result.remarks.append(FAULT_REMARKS[name])
        if name in FAULT_LOSSES:
            self.result.lost.append(FAULT_LOSSES[name])

    def _power_cycle(self) -> None:
        """The old reset: clear the driver inputs and the plant faults, restart every ECU, the CVC last."""
        self.steps = [self._ended(step) for step in self.steps]
        actions = {step.stimulus.action for step in self.steps}
        if "driver.estop" in actions:
            self.add("driver.estop", {"active": False})
        if "driver.pedal" in actions:
            self.add("driver.pedal", {"pct": 0})
        for node in ZONES:
            self.add("node.restart", {"node": node, "off_ms": 3000})
        self.add("node.restart", {"node": "cvc", "off_ms": 6000})
        self.marks["reset"] = self.t
        self.t += BOOT_MS

    def _ended(self, step: scenario.Step) -> scenario.Step:
        stimulus = step.stimulus
        if not stimulus.action.startswith("plant.") or stimulus.for_ms:
            return step
        return scenario.Step(step.at_ms, Stimulus(stimulus.action, stimulus.args, self.t - step.at_ms))

    def _do_inject_raw_can(self, row: dict, in_setup: bool) -> None:
        self.marks.setdefault("inject", self.t)
        self.add("bus.inject", {"id": _number(row["can_id"]), "data": bytes(row["data"]).hex()})

    def _do_inject_can(self, row: dict, in_setup: bool) -> None:
        name = _message(row["can_id"]).name if _number(row["can_id"]) < 0x700 else ""
        if name == "Torque_Request":
            self.add("driver.pedal", {"pct": int(row["data"][2])})
            self.result.remarks.append("the injected torque frame had no valid end-to-end protection; "
                                       "imported as the pedal position the description asks for")
            return
        self._do_inject_raw_can(row, in_setup)
        if name in ("Steer_Command", "Brake_Command"):
            self.result.lost.append(f"the effect of the injected {name}: it has no valid end-to-end protection "
                                    "and the CVC sends its own command")

    def _do_inject_mqtt(self, row: dict, in_setup: bool) -> None:
        payload = row.get("payload", {})
        payload = json.loads(payload) if isinstance(payload, str) else payload
        kind = _first(payload, "type", "fault")
        if kind == "overcurrent":
            self.add("plant.overcurrent", {"current_ma": payload.get("current_ma", 28000)})
        elif kind == "steer_fault":
            self.add("plant.steer_stuck", {"deg": 45})
        elif kind == "brake_fault":
            self.add("plant.brake_stuck", {"pct": 50})
        elif kind == "voltage":
            self.add("plant.battery", {"mv": _first(payload, "mV", "voltage_mv")})
            if _first(payload, "soc", "soc_pct") is not None:
                self.result.lost.append(FAULT_LOSSES["battery_low"])
        elif kind in ("overtemp", "inject_temp"):
            self.add("plant.motor_temp", {"temp_c": payload["temp_c"]})
        else:
            raise NotConvertible(f"plant injection {kind!r} is unknown")


class _Judge:
    """Turns the old verdicts into checks, on the timeline of the converted steps."""

    def __init__(self, timeline: _Timeline, old_id: str):
        self.line, self.old_id, self.end = timeline, old_id, timeline.t
        self.result = timeline.result
        self.checks = timeline.checks

    def judge(self, index: int, verdict: dict) -> None:
        kind = verdict.get("type", "")
        label = f"check {index + 1} ({kind})"
        if kind in NO_COUNTERPART:
            self.result.lost.append(f"{label}: {NO_COUNTERPART[kind]}")
            return
        handler = getattr(self, f"_on_{kind}", None)
        if handler is None:
            self.result.lost.append(f"{label}: unknown check type")
            return
        handler(verdict, label)

    def _trigger(self, verdict: dict) -> int:
        phase = str(verdict.get("phase", "")).removeprefix("after_")
        if self.old_id == "SIL-012" and verdict.get("within_ms") == 3000:
            return self.line.marks["overcurrent"]
        return self.line.marks.get(phase, self.line.trigger)

    def _seen(self, message: str, after_ms: int, within_ms: int) -> None:
        self.checks.append({"check": "frame_seen", "message": message, "after_ms": after_ms, "within_ms": within_ms})

    def _still_there(self, message: str) -> None:
        after = max(self.line.trigger, self.end - PRESENT_MS)
        self._seen(message, after, PRESENT_MS)

    def _range(self, signal: str, from_ms: int, low: float | None = None, high: float | None = None) -> None:
        row: dict[str, Any] = {"check": "signal_range", "signal": signal}
        row.update({key: value for key, value in (("min", low), ("max", high)) if value is not None})
        row["from_ms"] = from_ms
        self.checks.append(row)

    def _from(self, verdict: dict) -> int:
        within = _first(verdict, "within_ms", "timeout_ms")
        return self.end if within is None else self._trigger(verdict) + int(within)

    def _on_vehicle_state(self, verdict: dict, label: str) -> None:
        states = _first(verdict, "expected", "expected_state", default="RUN")
        states = states if isinstance(states, list) else [states]
        states = [state for state in states if state != "RUN"] or states
        if "SAFE_STOP" in states and "SHUTDOWN" not in states:
            states = [*states, "SHUTDOWN"]  # the stronger safe state (SSR-CVC-016, SC override)
        wanted = states[0] if len(states) == 1 else states
        within = int(_first(verdict, "within_ms", "timeout_ms", default=10000))
        after = 0 if self.line.last_action is None else self._trigger(verdict)
        if verdict.get("continuous") or self.old_id == "SIL-002":
            self.checks.append({"check": "state_kept", "state": wanted, "from_ms": START_MS})
        elif self.old_id == "SIL-012" and "remains" in str(verdict.get("description", "")):
            self.checks.append({"check": "state_kept", "state": wanted, "from_ms": after + within})
        else:
            if self.old_id == "SIL-009":
                after = self.line.marks["restart"]
                self.result.lost.append(f"{label}: RUN during the corruption; the CVC that reports it is stopped")
            row = {"check": "state_reached", "state": wanted, "within_ms": within}
            if after:
                row["after_ms"] = after
            self.checks.append(row)

    def _on_can_message(self, verdict: dict, label: str) -> None:
        message = _message(verdict["can_id"]).name
        name = verdict.get("field")
        if name is not None and name.startswith(f"{message}_"):
            self._value(verdict, message, *_signal(verdict["can_id"], name.removeprefix(f"{message}_")))
        elif name is None:
            self._presence(message, verdict)
        elif name not in FIELDS:
            self._presence(message, verdict)
            why = "has no threshold" if name == "motor_current" else "is not a signal of the DBC"
            self.result.lost.append(f"{label}: the value of {name} {why}; only presence is checked")
        else:
            self._value(verdict, message, *_signal(verdict["can_id"], FIELDS[name]))

    def _presence(self, message: str, verdict: dict) -> None:
        within = _first(verdict, "within_ms", "timeout_ms")
        if within is None and "timeout_sec" in verdict:
            within = round(float(verdict["timeout_sec"]) * 1000)
        if message.startswith("UDS_Resp"):
            self._seen(message, self.line.trigger, int(within or max(PRESENT_MS, self.end - self.line.trigger)))
        elif within is not None and self.line.last_action is not None:
            self._seen(message, self._trigger(verdict), int(within))
        else:
            self._still_there(message)

    def _value(self, verdict: dict, message: str, signal: str, dbc_signal: Any) -> None:
        low = high = _first(verdict, "expected")
        low, high = _first(verdict, "min", "min_value", default=low), _first(verdict, "max", "max_value", default=high)
        if "expected_above" in verdict:
            low = round(verdict["expected_above"] + dbc_signal.scale, 3)
        if "expected_below" in verdict:
            high = round(verdict["expected_below"] - dbc_signal.scale, 3)
        if verdict.get("match") == "any":
            row = {"check": "signal_seen", "signal": signal, "min": low, "max": high, "after_ms": self._trigger(verdict),
                   "within_ms": int(verdict.get("within_ms", PRESENT_MS))}
            self.checks.append({key: value for key, value in row.items() if value is not None})
            return
        from_ms = self._from(verdict)
        if self.old_id == "SIL-014":
            from_ms = START_MS + 2 * PRESENT_MS
        if self.old_id == "SIL-013" and low == 0:
            self._range(signal, self.line.marks["reset"], low, high)
            return  # the CVC sends this frame only while the E-Stop is active
        self._seen(message, from_ms, PRESENT_MS)
        self._range(signal, from_ms, low, high)

    def _on_signal_range(self, verdict: dict, label: str) -> None:
        message = _message(verdict["can_id"])
        low, high = _first(verdict, "min_value", "min"), _first(verdict, "max_value", "max")
        if "field" in verdict:  # the repaired spelling names the signal and gives physical values
            dbc_signal, physical = message.get_signal_by_name(verdict["field"]), [low, high]
        else:
            dbc_signal = self._raw_signal(message, 8 * int(verdict.get("byte_offset", 0)))
            physical = [None if raw is None else round(raw * dbc_signal.scale + dbc_signal.offset, 3)
                        for raw in (low, high)]
        self._seen(message.name, self.end, PRESENT_MS)
        self._range(f"{message.name}.{dbc_signal.name.removeprefix(message.name + '_')}", self.end, *physical)

    @staticmethod
    def _raw_signal(message: Any, start: int) -> Any:
        found = next((s for s in message.signals if s.start == start and "E2E" not in s.name), None)
        return found or message.get_signal_by_name(f"{message.name}_{MAIN_SIGNAL[message.frame_id]}")

    def _on_motor_shutdown(self, verdict: dict, label: str) -> None:
        from_ms = self._trigger(verdict) + int(verdict.get("within_ms", 5000))
        self._seen("Motor_Status", from_ms, PRESENT_MS)
        self._range("Motor_Status.MotorSpeed_RPM", from_ms, high=0)

    def _on_motor_rpm_unchanged(self, verdict: dict, label: str) -> None:
        self._range("Motor_Status.MotorSpeed_RPM", self.line.marks["inject"], 0, int(verdict.get("tolerance", 1)))

    def _on_motor_temp_stable(self, verdict: dict, label: str) -> None:
        self._seen("Motor_Temperature", START_MS, PRESENT_MS)
        self._range("Motor_Temperature.WindingTemp1_C", START_MS, high=verdict["max_temp_c"])

    def _on_dtc_broadcast(self, verdict: dict, label: str) -> None:
        if "dtc_code" not in verdict:
            self.result.lost.append(f"{label}: any DTC, without a number")
            return
        within = int(verdict.get("within_ms", DTC_WITHIN_MS))
        self.checks.append({"check": "dtc_seen", "number": _number(verdict["dtc_code"]),
                            "within_ms": max(self.end, self.line.trigger + within)})
        if verdict.get("ecu_source") is not None:
            self.result.lost.append(f"{label}: the sending ECU (source {verdict['ecu_source']}) is not checked")

    def _on_heartbeat_loss(self, verdict: dict, label: str) -> None:
        from_ms = self.line.trigger + int(verdict.get("within_ms", 200))
        self.checks.append({"check": "frame_absent", "message": _message(verdict["can_id"]).name, "from_ms": from_ms})
        self._seen("SC_Status", from_ms, PRESENT_MS)
        self._range("SC_Status.RelayEnergized", from_ms, high=0)
        self.result.remarks.append("detection by the Safety Controller is checked as its relay being open")

    def _on_can_message_absent(self, verdict: dict, label: str) -> None:
        self.checks.append({"check": "frame_absent", "message": _message(verdict["can_id"]).name,
                            "from_ms": self.line.trigger})

    _on_can_absence = _on_can_message_absent

    def _on_all_heartbeats_active(self, verdict: dict, label: str) -> None:
        for can_id in verdict["can_ids"]:
            self._still_there(_message(can_id).name)
        self.result.lost.append(f"{label}: periodic sending; only the standing cycle time rule judges it")

    def _on_heartbeat(self, verdict: dict, label: str) -> None:
        self._still_there(_message(verdict["can_id"]).name)
        self.result.lost.append(f"{label}: period {verdict.get('period_ms')} ms within {verdict.get('tolerance_pct')} "
                                "percent; only the standing cycle time rule judges it")

    _on_timing = _on_heartbeat

    def _on_e2e(self, verdict: dict, label: str) -> None:
        self._still_there(_message(verdict["can_id"]).name)
        self.result.lost.append(f"{label}: checksum and alive counter of {_message(verdict['can_id']).name}; "
                                "only the standing end-to-end rule judges them")

    _on_e2e_alive_increment = _on_e2e

    def _on_state_transition(self, verdict: dict, label: str) -> None:
        self.checks.append({"check": "state_reached", "state": verdict["to"], "after_ms": self.line.trigger,
                            "within_ms": int(verdict.get("within_ms", 10000))})


def _unique(rows: list) -> list:
    return [row for index, row in enumerate(rows) if row not in rows[:index]]


def _duration(end: int, steps: list[scenario.Step], checks: list[dict]) -> int:
    ends = [end, *(step.at_ms for step in steps)]
    for row in checks:
        ends.append(row.get("after_ms", 0) + row.get("within_ms", 0))
        if "from_ms" in row:
            ends.append(row["from_ms"] + PRESENT_MS)
    return max(ends)


def _build(raw: dict, result: Result, name: str) -> None:
    old_id = str(raw.get("id", name))
    line = _Timeline(result)
    line.run(raw.get("setup") or [], in_setup=True)
    line.run(raw.get("steps") or [], in_setup=False)
    judge = _Judge(line, old_id)
    for index, verdict in enumerate(raw.get("verdicts") or []):
        judge.judge(index, verdict)
    if not judge.checks or not raw.get("verdicts") or all(
            v.get("type") in NO_COUNTERPART for v in raw["verdicts"]):
        return
    checks = _unique(judge.checks + EXTRA_CHECKS.get(old_id, []))
    result.lost.extend(EXTRA_LOSSES.get(old_id, []))
    if old_id in REMARKS:
        result.remarks.append(REMARKS[old_id])
    result.lost[:] = _unique(result.lost)
    result.remarks[:] = _unique(result.remarks)
    notes = [f"Imported from {result.source}, old id {old_id}."]
    notes += [f"Lost: {text}." for text in result.lost] + [f"Note: {text}." for text in result.remarks]
    steps = tuple(sorted(line.steps, key=lambda step: step.at_ms))
    result.scenario = scenario.Scenario(
        name, _duration(line.t, line.steps, checks), steps, tuple(checks),
        verifies=tuple(str(item) for item in raw.get("verifies") or []), notes="\n".join(notes))


def _source(path: Path) -> str:
    parts = path.resolve().parts
    return "/".join(parts[-4:]) if len(parts) >= 4 and parts[-4] == "test" else path.name


def convert(path: str | Path) -> Result:
    """One old file as a scenario, or the reason why there is none."""
    path = Path(path)
    result = Result(_source(path))
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        _build(raw, result, "legacy-" + path.stem.replace("_", "-"))
    except NotConvertible as exc:
        result.lost = [str(exc)]
    result.lost = _unique(result.lost)
    return result


def report(results: list[Result]) -> str:
    counts = {status: sum(r.status == status for r in results) for status in ("full", "partly", "not possible")}
    lines = [
        "# Import of the old scenarios", "",
        "Generated by `python -m xil import`; do not edit.", "",
        f"{len(results)} files: {counts['full']} full, {counts['partly']} partly, "
        f"{counts['not possible']} not possible.", "",
        "For all files:", "",
        "- The teardown steps and the fault reset before a run are not carried over: every run starts fresh.",
        "- Waits for boot before the first action are replaced by the start time of 6000 ms.",
        "- Run time limits, ASPICE and ASIL labels and the MQTT requirement flag are not carried over.",
        "- SHUTDOWN, the stronger safe state, is accepted for SAFE_STOP. A state the old SIL runner accepted because "
        "it had been seen at any time is not.",
        "- Value checks under keys that the old runners ignored are checked here as the keys say.", "",
        "| File | Result | Lost | Notes |", "|---|---|---|---|",
    ]
    for r in results:
        lost, remarks = ("; ".join(items).replace("|", "/") for items in (r.lost, r.remarks))
        lines.append(f"| {r.source} | {r.status} | {lost} | {remarks} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m xil import", description="Import old scenario files.")
    parser.add_argument("sources", nargs="+", type=Path, help="files or folders")
    parser.add_argument("--out", required=True, type=Path, help="folder for the scenario files")
    parser.add_argument("--report", type=Path, help="Markdown file for the result table")
    args = parser.parse_args(argv)
    files = [f for source in args.sources for f in (sorted(source.glob("*.yaml")) if source.is_dir() else [source])]
    args.out.mkdir(parents=True, exist_ok=True)
    results = [convert(path) for path in files]
    for result in results:
        if result.scenario is not None:
            scenario.dump(result.scenario, args.out / f"{result.scenario.name}.yaml")
    if args.report:
        args.report.write_text(report(results), encoding="utf-8")
    for result in results:
        print(f"{result.status:12} {result.source}")
    return 0
