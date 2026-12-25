# SPDX-License-Identifier: Apache-2.0
"""Scenario files load strictly, every repaired check can fail, and the SIL nightly is consistent.

No CAN bus, broker or container is needed.
"""

import importlib.util
import re
import sys
import time
import types
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SIL_SCENARIOS = sorted((ROOT / "test" / "sil" / "scenarios").glob("*.yaml"))
HIL_SCENARIOS = sorted((ROOT / "test" / "hil" / "scenarios").glob("*.yaml"))
sys.path[:0] = [str(ROOT / "test" / "sil"), str(ROOT / "test" / "hil")]


def _stub_when_missing(name: str, **attributes: object) -> None:
    """The runners import report and HTTP libraries that no check here calls."""
    try:
        importlib.import_module(name)
    except ImportError:
        module = types.ModuleType(name)
        vars(module).update(attributes)
        sys.modules[name] = module


_stub_when_missing("junit_xml", TestCase=object, TestSuite=object)
_stub_when_missing("requests", RequestException=OSError)

import hil_runner  # noqa: E402
import hil_schema  # noqa: E402
import scenario_checks  # noqa: E402
import verdict_checker  # noqa: E402

DBC = scenario_checks.DBC


class _Message:
    def __init__(self, can_id: int, **signals: float) -> None:
        message = DBC.get_message_by_frame_id(can_id)
        values = {s.name: (s.minimum or 0) for s in message.signals}
        for short, value in signals.items():
            values[f"{message.name}_{short}"] = value
        self.arbitration_id = can_id
        self.data = bytearray(message.encode(values))


class _Bus:
    """Answers the questions the verdicts ask a CAN monitor, from fixed frames."""

    def __init__(self, *frames: _Message, states: tuple[int, ...] = ()) -> None:
        self.frames = [(time.monotonic(), frame) for frame in frames]
        self.states = states

    def get_message_history(self, can_id: int) -> list:
        return [entry for entry in self.frames if entry[1].arbitration_id == can_id]

    def get_latest_message(self, can_id: int):
        history = self.get_message_history(can_id)
        return history[-1] if history else None

    def wait_for_can_message(self, can_id: int, timeout_sec: float = 0.0):
        latest = self.get_latest_message(can_id)
        return latest[1] if latest and self.hil else latest

    def wait_for_state(self, target: int, timeout_sec: float = 0.0) -> bool:
        return target in self.states

    @property
    def vehicle_state(self) -> int:
        return self.states[-1] if self.states else 0

    @property
    def state_transitions(self) -> list:
        return [(0.0, state) for state in self.states]

    hil = False


def _sil(verdict: dict, bus: _Bus) -> bool:
    executor = verdict_checker.ScenarioExecutor(bus, None)
    return executor._evaluate_verdict(verdict, observation_start=0.001, timeout_sec=1).passed


def _hil(verdict: dict, bus: _Bus) -> bool:
    bus.hil = True
    executor = hil_runner.ScenarioExecutor(bus, None)
    return executor._evaluate_verdict(verdict, observation_start=0.0).passed


def _file_verdicts(paths: list[Path], keys: tuple[str, ...]) -> list:
    return [pytest.param(verdict, id=f"{path.stem}-{index}")
            for path in paths
            for index, verdict in enumerate(yaml.safe_load(path.read_text("utf-8"))["verdicts"])
            if any(key in verdict for key in keys)]


def _signal_values(verdict: dict) -> tuple[float, float]:
    """A value that meets the verdict and one that does not."""
    if "expected" in verdict:
        return verdict["expected"], abs(verdict["expected"] - 1)
    if "expected_above" in verdict:
        return verdict["expected_above"] + 1, verdict["expected_above"]
    if "expected_below" in verdict:
        return verdict["expected_below"] - 1, verdict["expected_below"]
    return verdict["min"], 0


def _frame(verdict: dict, value: float) -> _Message:
    can_id = verdict["can_id"]
    name = DBC.get_message_by_frame_id(can_id).name
    return _Message(can_id, **{verdict["field"].removeprefix(f"{name}_"): value})


# --- Strict loading ---------------------------------------------------------

@pytest.mark.parametrize("path", SIL_SCENARIOS, ids=lambda p: p.stem)
def test_sil_scenario_loads_strictly(path: Path) -> None:
    scenario_checks.load_scenario(path)


@pytest.mark.parametrize("path", HIL_SCENARIOS, ids=lambda p: p.stem)
def test_hil_scenario_loads_strictly(path: Path) -> None:
    hil_schema.load_scenario(path)


@pytest.mark.parametrize("loader, text, named", [
    (scenario_checks, "verdicts: [{type: motor_shutdown, within: 5}]", "'within'"),
    (scenario_checks, "steps: [{action: wait, secnds: 5}]", "'secnds'"),
    (scenario_checks, "steps: [{action: nap}]", "'nap'"),
    (scenario_checks, "verdicts: [{type: can_message, can_id: 1, field: estop, expected: 1}]",
     "'estop'"),
    (scenario_checks, "verdicts: [{type: can_message, can_id: 1, expected: 1}]", "'field'"),
    (hil_schema, "verdicts: [{type: vehicle_state, expected_state: [RUN]}]", "'expected_state'"),
    (hil_schema, "verdicts: [{type: signal_range, can_id: 769, min: 1}]", "'field'"),
    (hil_schema, "steps: [{action: inject_mqtt, payload: '{\"type\":\"reset\"}'}]", "mapping"),
    (hil_schema, "steps: [{action: inject_mqtt, payload: {fault: overcurrent}}]",
     "command type"),
    (hil_schema, "steps: [{action: inject_mqtt, payload: {type: voltage, soc_pct: 5}}]",
     "'soc_pct'"),
])
def test_ignored_content_is_refused_by_name(loader, text: str, named: str, tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(scenario_checks.ScenarioError, match=re.escape(named)):
        loader.load_scenario(path)


# --- Value checks by signal name, as written in the files -------------------

@pytest.mark.parametrize("verdict", _file_verdicts(SIL_SCENARIOS, ("expected_above",
                                                                   "expected_below",
                                                                   "field_checks"))
                         + [p for p in _file_verdicts(SIL_SCENARIOS, ("field",))
                            if p.values[0]["type"] == "can_message"
                            and "expected" in p.values[0]])
def test_sil_value_check_passes_and_fails(verdict: dict) -> None:
    good, bad = _signal_values(verdict)
    assert _sil(verdict, _Bus(_frame(verdict, good)))
    assert not _sil({**verdict, "within_ms": 10}, _Bus(_frame(verdict, bad)))


def test_sil_match_latest_judges_the_newest_frame_and_any_judges_all() -> None:
    check = {"type": "can_message", "can_id": 1, "field": "EStop_Broadcast_Active",
             "expected": 1, "within_ms": 10}
    bus = _Bus(_Message(1, Active=1), _Message(1, Active=0))
    assert not _sil(check, bus)
    assert _sil({**check, "match": "any"}, bus)


def test_sil_raw_byte_check_fails_on_a_wrong_byte() -> None:
    frame = _Message(1, Active=1)
    check = {"type": "can_message", "can_id": 1, "within_ms": 10,
             "field_checks": [{"byte": 2, "expected": frame.data[2]}]}
    assert _sil(check, _Bus(frame))
    check["field_checks"] = [{"byte": 2, "expected": frame.data[2] ^ 0xFF}]
    assert not _sil(check, _Bus(frame))


def test_sil_continuous_state_fails_after_a_departure() -> None:
    check = {"type": "vehicle_state", "expected": "RUN", "continuous": True, "within_ms": 10}
    assert _sil(check, _Bus(states=(1,)))
    assert not _sil(check, _Bus(states=(1, 2, 1)))


def test_sil_heartbeat_that_stopped_is_not_active() -> None:
    check = {"type": "all_heartbeats_active", "can_ids": [16], "interval_ms": 50, "within_ms": 10}
    bus = _Bus(_Message(16))
    assert _sil(check, bus)
    bus.frames = [(time.monotonic() - 5.0, bus.frames[0][1])]
    assert not _sil(check, bus)


def test_sil_soc_check_reads_the_named_signal() -> None:
    check = {"type": "battery_soc_monotonic", "can_id": 0x303, "field": "Battery_Status_Level"}
    assert _sil(check, _Bus(_Message(0x303, Level=2), _Message(0x303, Level=1)))
    assert not _sil(check, _Bus(_Message(0x303, Level=1), _Message(0x303, Level=2)))


# --- HIL checks, as written in the files ------------------------------------

@pytest.mark.parametrize("verdict", _file_verdicts(HIL_SCENARIOS, ("field",)))
def test_hil_signal_check_passes_and_fails(verdict: dict) -> None:
    good, bad = _signal_values(verdict)
    assert _hil(verdict, _Bus(_frame(verdict, good)))
    assert not _hil(verdict, _Bus(_frame(verdict, bad)))


@pytest.mark.parametrize("verdict", [
    p for p in _file_verdicts(HIL_SCENARIOS, ("expected",)) if p.values[0]["type"] == "vehicle_state"
])
def test_hil_state_check_passes_and_fails(verdict: dict) -> None:
    names = verdict["expected"] if isinstance(verdict["expected"], list) else [verdict["expected"]]
    states = [scenario_checks.STATE_NAMES.index(name) for name in names]
    wrong = next(i for i in range(6) if i not in states)
    assert _hil(verdict, _Bus(states=(states[0],)))
    assert not _hil({**verdict, "within_ms": 10}, _Bus(states=(wrong,)))


@pytest.mark.parametrize("number", ["030", "031", "032"])
def test_hil_fault_injection_does_not_accept_run(number: str) -> None:
    path = next(p for p in HIL_SCENARIOS if p.name.startswith(f"hil_{number}"))
    verdict = hil_schema.load_scenario(path)["verdicts"][0]
    assert not _hil({**verdict, "within_ms": 10}, _Bus(states=(1,)))


def test_hil_dtc_check_reads_number_and_source_from_the_dbc() -> None:
    check = {"type": "dtc_broadcast", "dtc_code": 0xE302, "ecu_source": 3, "within_ms": 50}
    assert _hil(check, _Bus(_Message(0x500, Number=0xE302, ECU_Source=3)))
    assert not _hil(check, _Bus(_Message(0x500, Number=0xE301, ECU_Source=3)))
    assert not _hil(check, _Bus(_Message(0x500, Number=0xE302, ECU_Source=2)))


# --- SIL nightly workflow ---------------------------------------------------

def test_nightly_runs_only_existing_scenarios_with_accepted_options() -> None:
    text = (ROOT / ".github" / "workflows" / "sil-nightly.yml").read_text("utf-8")
    matrix = yaml.safe_load(text)["jobs"]["sil-tests"]["strategy"]["matrix"]["include"]
    assert sorted(entry["scenario"] for entry in matrix) == [p.stem for p in SIL_SCENARIOS]

    script = (ROOT / "test" / "sil" / "run_sil.sh").read_text("utf-8")
    passed = set(re.findall(r'ARGS[ +]*="(?:\$ARGS )?(--[a-z-]+)', text)
                 + re.findall(r" (--[a-z-]+)=\$\{\{", text))
    accepted = set(re.findall(r"^\s+(--[a-z-]+)[=)|]", script, flags=re.MULTILINE))
    assert passed and passed <= accepted, passed - accepted


def test_nightly_builds_the_compose_file_the_script_starts() -> None:
    text = (ROOT / ".github" / "workflows" / "sil-nightly.yml").read_text("utf-8")
    built = re.findall(r"docker compose -f (\S+) build", text)
    started = "docker-compose.yml"
    if not (ROOT / "docker" / started).exists():
        started = "docker-compose.dev.yml"
    assert built == [f"docker/{started}"]
