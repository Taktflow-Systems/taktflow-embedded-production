# SPDX-License-Identifier: Apache-2.0
"""Strict reader for HIL scenario files: what the runner would ignore is an error that names it."""

import sys
from pathlib import Path
from typing import Any

import yaml

_SIL_DIR = str(Path(__file__).resolve().parents[1] / "sil")
if _SIL_DIR not in sys.path:
    sys.path.append(_SIL_DIR)
from scenario_checks import DBC, STATE_NAMES, ScenarioError, signal_value  # noqa: E402

__all__ = ["DBC", "ScenarioError", "load_scenario", "value_in_range"]

PLANT_TOPIC = "taktflow/command/plant_inject"

_TOP_KEYS = {"id", "name", "description", "verifies", "asil", "aspice", "iso_reference",
             "timeout_sec", "requires_mqtt", "setup", "steps", "teardown", "verdicts"}

_STEP_KEYS = {
    "wait": {"seconds"},
    "wait_state": {"state", "timeout"},
    "inject_can": {"can_id", "data"},
    "inject_mqtt": {"topic", "payload"},
    "reset_faults": set(),
    "reset": set(),
}

# Payload keys read by the plant simulator, per command type
_PLANT_COMMANDS = {
    "overcurrent": set(),
    "creep_current": {"current_ma"},
    "stall": set(),
    "voltage": {"mV", "soc"},
    "inject_temp": {"temp_c"},
    "clear_temp_override": set(),
    "steer_fault": set(),
    "brake_fault": set(),
    "reset": set(),
}

_VERDICT_KEYS = {
    "vehicle_state": {"expected", "within_ms"},
    "can_message": {"can_id", "timeout_sec", "field", "min", "max"},
    "can_absence": {"can_id", "window_sec"},
    "heartbeat": {"can_id", "period_ms", "tolerance_pct", "duration_sec"},
    "e2e": {"can_id"},
    "signal_range": {"can_id", "field", "min", "max"},
    "motor_shutdown": {"within_ms"},
    "dtc_broadcast": {"dtc_code", "within_ms", "ecu_source"},
    "timing": {"can_id", "period_ms", "tolerance_pct"},
}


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
    if action == "inject_mqtt":
        problems += _check_payload(step, where)
    return problems


def _check_payload(step: dict[str, Any], where: str) -> list[str]:
    payload = step.get("payload")
    if not isinstance(payload, dict):
        return [f"{where}: 'payload' must be a mapping, not text"]
    if step.get("topic", PLANT_TOPIC) != PLANT_TOPIC:
        return []
    command = payload.get("type")
    if command not in _PLANT_COMMANDS:
        return [f"{where}.payload: unknown command type '{command}'"]
    return _unknown(payload, _PLANT_COMMANDS[command] | {"type"}, f"{where}.payload")


def _check_verdict(verdict: dict[str, Any], where: str) -> list[str]:
    kind = verdict.get("type")
    if kind not in _VERDICT_KEYS:
        return [f"{where}: unknown verdict type '{kind}'"]
    problems = _unknown(verdict, _VERDICT_KEYS[kind] | {"type", "description"}, where)
    if kind == "vehicle_state":
        expected = verdict.get("expected")
        names = expected if isinstance(expected, list) else [expected]
        problems += [f"{where}: unknown state '{name}'" for name in names
                     if name not in STATE_NAMES]
    if kind in ("can_message", "signal_range"):
        problems += _check_signal(verdict, where)
    return problems


def _check_signal(verdict: dict[str, Any], where: str) -> list[str]:
    bounded = "min" in verdict or "max" in verdict
    if "field" not in verdict:
        if bounded or verdict["type"] == "signal_range":
            return [f"{where}: a value check needs 'field'"]
        return []
    if not bounded:
        return [f"{where}: 'field' needs 'min' or 'max'"]
    try:
        message = DBC.get_message_by_frame_id(int(verdict.get("can_id", 0)))
    except KeyError:
        return [f"{where}: can_id {verdict.get('can_id')} is not in the DBC"]
    if verdict["field"] not in [signal.name for signal in message.signals]:
        return [f"{where}: '{verdict['field']}' is not a signal of {message.name}"]
    return []


def value_in_range(verdict: dict[str, Any], data: bytes) -> tuple[bool, str]:
    """Whether the named signal of one frame is inside [min, max]."""
    value = signal_value(int(verdict["can_id"]), data, verdict["field"])
    low = verdict.get("min", float("-inf"))
    high = verdict.get("max", float("inf"))
    return low <= value <= high, f"{verdict['field']}={value:g}"
