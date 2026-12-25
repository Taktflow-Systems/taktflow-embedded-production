# SPDX-License-Identifier: Apache-2.0
"""Strict reader for SIL scenario files and value checks by DBC signal name.

A key, action, verdict type or signal name that the runner would ignore is an error that names it.
"""

import math
import time
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional

import cantools
import yaml

DBC = cantools.database.load_file(
    str(Path(__file__).resolve().parents[2] / "gateway" / "taktflow_vehicle.dbc"))

STATE_NAMES = ("INIT", "RUN", "DEGRADED", "LIMP", "SAFE_STOP", "SHUTDOWN")
BASELINE_METRICS = ("motor_rpm", "battery_soc", "alive_counters")

_TOP_KEYS = {"id", "name", "description", "verifies", "aspice", "iso_reference",
             "timeout_sec", "setup", "steps", "teardown", "verdicts"}

_STEP_KEYS = {
    "reset": set(),
    "inject_scenario": {"name"},
    "wait": {"seconds"},
    "wait_state": {"state", "timeout"},
    "docker_stop": {"container"},
    "docker_start": {"container"},
    "docker_restart": {"containers"},
    "verify_heartbeat": {"can_id", "ecu"},
    "record_baseline": {"metric"},
    "inject_raw_can": {"can_id", "data"},
    "inject_fault": {"type", "value"},
    "build": {"target", "command"},
    "static_analysis": {"tool", "path", "command"},
    "grep_absent": {"pattern", "path"},
    "linker_map_check": {"map_file", "max_flash_percent"},
    "timing_analysis": {"deadline_ms", "target"},
}

_W = "within_ms"
_VERDICT_KEYS = {
    "vehicle_state": {_W, "expected", "continuous"},
    "can_message": {_W, "can_id", "field_checks", "field", "expected",
                    "expected_above", "expected_below", "match"},
    "can_message_absent": {_W, "can_id"},
    "motor_shutdown": {_W},
    "mqtt_message": {_W, "topic", "field", "expected"},
    "mqtt_payload_field": {_W, "topic", "field", "operator", "expected"},
    "dtc_broadcast": {_W, "can_id", "dtc_code", "ecu_source"},
    "heartbeat_loss": {_W, "can_id"},
    "motor_rpm_unchanged": {_W, "tolerance"},
    "motor_tracking": {_W},
    "e2e_error_count": {_W, "topic", "field", "min_errors"},
    "steering_rate_limit": {_W},
    "no_active_faults": {_W},
    "dtc_preserved": {_W, "dtc_code"},
    "fault_priority": {_W, "expected_state"},
    "power_derating": {_W},
    "alive_counter_wrap": {"can_ids", "counter_bits", "expected_wraps_min"},
    "all_heartbeats_active": {_W, "can_ids", "interval_ms"},
    "battery_soc_monotonic": {"can_id", "field", "direction"},
    "can_timing_jitter": {"can_ids", "nominal_interval_ms", "max_jitter_ms"},
    "motor_temp_stable": {"can_id", "max_temp_c"},
    "no_stuck_signals": {"can_ids", "max_identical_frames"},
    "http_request": {_W, "url", "method", "expected_status", "response_field",
                     "expected_value", "body"},
    "file_exists": {"path", "glob"},
    "analysis_result": {"tool", "expected_exit_code", "expected_output", "absent_pattern"},
}

_CONDITIONS = ("expected", "expected_above", "expected_below")


class ScenarioError(ValueError):
    """A scenario file says something its runner does not do."""


class ScenarioTimeout(Exception):
    """The scenario took longer than its timeout_sec."""


class Deadline:
    """Wall-clock end of one scenario; every wait of a runner is bounded by it."""

    def __init__(self, seconds: float = math.inf) -> None:
        self.seconds = seconds
        self.end = time.monotonic() + seconds

    def bound(self, seconds: float) -> float:
        return max(0.0, min(seconds, self.end - time.monotonic()))

    @property
    def expired(self) -> bool:
        # A sleep cut to the deadline may wake one clock tick early
        return time.monotonic() >= self.end - 0.02

    @property
    def message(self) -> str:
        return f"Scenario timeout: took longer than timeout_sec={self.seconds}"

    def check(self) -> None:
        if self.expired:
            raise ScenarioTimeout(self.message)


# Steps that change the system under test; within_ms is counted from the last one
_STIMULI = {"inject_scenario", "inject_fault", "inject_raw_can", "inject_can", "inject_mqtt",
            "docker_stop", "docker_start", "docker_restart", "reset", "reset_faults"}
_RESUMING = {"docker_start", "docker_restart", "reset"}


class Stimulus(NamedTuple):
    began: float
    ended: float
    resumes: bool

    @property
    def frames_from(self) -> float:
        """Frames of a node sent while it was still being restarted prove nothing."""
        return self.ended if self.resumes else self.began


def stimulus_of(action: str, began: float) -> Optional[Stimulus]:
    """The stimulus one finished step was, if it was one."""
    if action not in _STIMULI:
        return None
    return Stimulus(began, time.monotonic(), action in _RESUMING)


def between(history: list, opens: float, closes: float) -> list:
    """Entries (time, ...) that fall inside one window."""
    return [entry for entry in history if opens <= entry[0] <= closes]


def until(closes: float, probe: Callable[[], Any]) -> Any:
    """Probe until it yields something or the window has closed."""
    while True:
        found = probe()
        if found is not None or time.monotonic() >= closes:
            return found
        time.sleep(0.01)


def vehicle_states(history: list, opens: float, closes: float) -> list[int]:
    """States the vehicle was in during the window, including the one held when it opened."""
    held = [entry for entry in history if entry[0] < opens][-1:]
    return [int(signal_value(0x100, bytes(msg.data), "Vehicle_State_Mode"))
            for _, msg in held + between(history, opens, closes)]


def load_scenario(path: Path) -> dict[str, Any]:
    """Read one scenario file and refuse everything the runner would ignore."""
    with open(path, encoding="utf-8") as handle:
        scenario = yaml.safe_load(handle)
    problems = _unknown(scenario, _TOP_KEYS, "scenario")
    for section in ("setup", "steps", "teardown"):
        for index, step in enumerate(scenario.get(section) or []):
            problems += _check_step(step, f"{section}[{index}]")
    for index, verdict in enumerate(scenario.get("verdicts") or []):
        problems += _check_verdict(verdict, f"verdicts[{index}]")
    if problems:
        raise ScenarioError(f"{path.name}: " + "; ".join(problems))
    return scenario


def _unknown(mapping: dict[str, Any], allowed: set[str], where: str) -> list[str]:
    return [f"{where}: unknown key '{key}'" for key in mapping if key not in allowed]


def _check_step(step: dict[str, Any], where: str) -> list[str]:
    action = step.get("action")
    if action not in _STEP_KEYS:
        return [f"{where}: unknown action '{action}'"]
    problems = _unknown(step, _STEP_KEYS[action] | {"action", "description"}, where)
    if action == "wait_state" and step.get("state", "RUN") not in STATE_NAMES:
        problems.append(f"{where}: unknown state '{step['state']}'")
    if action == "record_baseline" and step.get("metric") not in BASELINE_METRICS:
        problems.append(f"{where}: unknown metric '{step.get('metric')}'")
    return problems


def _check_verdict(verdict: dict[str, Any], where: str) -> list[str]:
    kind = verdict.get("type")
    if kind not in _VERDICT_KEYS:
        return [f"{where}: unknown verdict type '{kind}'"]
    problems = _unknown(verdict, _VERDICT_KEYS[kind] | {"type", "description"}, where)
    for key in ("expected_state",) + (("expected",) if kind == "vehicle_state" else ()):
        if key in verdict and verdict[key] not in STATE_NAMES:
            problems.append(f"{where}: unknown state '{verdict[key]}'")
    for check in verdict.get("field_checks") or []:
        problems += _unknown(check, {"byte", "mask", "expected"}, f"{where}.field_checks")
    if kind == "can_message":
        problems += _check_value_keys(verdict, where)
    if kind == "battery_soc_monotonic" and "field" in verdict:
        problems += _check_signal_name(verdict, where)
    return problems


def _check_value_keys(verdict: dict[str, Any], where: str) -> list[str]:
    conditions = [key for key in _CONDITIONS if key in verdict]
    if "field" not in verdict:
        return [f"{where}: '{key}' needs 'field'" for key in conditions + ["match"]
                if key in verdict]
    problems = _check_signal_name(verdict, where)
    if not conditions:
        problems.append(f"{where}: 'field' needs one of {', '.join(_CONDITIONS)}")
    if verdict.get("match", "latest") not in ("latest", "any"):
        problems.append(f"{where}: unknown match '{verdict['match']}'")
    return problems


def _check_signal_name(verdict: dict[str, Any], where: str) -> list[str]:
    try:
        message = DBC.get_message_by_frame_id(int(verdict.get("can_id", 0)))
    except KeyError:
        return [f"{where}: can_id {verdict.get('can_id')} is not in the DBC"]
    if verdict["field"] not in [signal.name for signal in message.signals]:
        return [f"{where}: '{verdict['field']}' is not a signal of {message.name}"]
    return []


def signal_value(can_id: int, data: bytes, field: str) -> float:
    """Physical value of one signal in a received frame."""
    return DBC.decode_message(can_id, data, decode_choices=False)[field]


def value_matches(verdict: dict[str, Any], data: bytes) -> tuple[bool, str]:
    """Whether one frame meets every value condition of a can_message verdict."""
    field = verdict["field"]
    value = signal_value(int(verdict["can_id"]), data, field)
    passed = True
    if "expected" in verdict:
        passed = abs(value - verdict["expected"]) < 1e-6
    if "expected_above" in verdict:
        passed = passed and value > verdict["expected_above"]
    if "expected_below" in verdict:
        passed = passed and value < verdict["expected_below"]
    wanted = ", ".join(f"{key} {verdict[key]}" for key in _CONDITIONS if key in verdict)
    return passed, f"{field}={value:g} (wanted {wanted})"
