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

import can_helpers  # noqa: E402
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
        frames += tuple(_Message(0x100, Mode=state) for state in states)
        now = time.monotonic()
        self.frames = [(now, frame) for frame in frames]
        self.states = states
        self.start = now - 0.001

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

    def newest_frame_time(self) -> float:
        return max((ts for ts, _ in self.frames), default=0.0)

    def reset(self) -> None:
        pass

    hil = False


def _sil(verdict: dict, bus: _Bus) -> bool:
    executor = verdict_checker.ScenarioExecutor(bus, None)
    return executor._evaluate_verdict(verdict, observation_start=bus.start).passed


def _hil(verdict: dict, bus: _Bus) -> bool:
    bus.hil = True
    executor = hil_runner.ScenarioExecutor(bus, None)
    return executor._evaluate_verdict(verdict, observation_start=bus.start).passed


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


# --- A verdict that saw no evidence fails -----------------------------------

_SIL_NEEDS_EVIDENCE = [
    {"type": "vehicle_state", "expected": "INIT", "within_ms": 10},
    {"type": "vehicle_state", "expected": "INIT", "continuous": True, "within_ms": 10},
    {"type": "fault_priority", "expected_state": "INIT", "within_ms": 10},
    {"type": "motor_shutdown", "within_ms": 10},
    {"type": "motor_rpm_unchanged", "within_ms": 10},
    {"type": "no_active_faults", "within_ms": 10},
    {"type": "no_stuck_signals", "can_ids": [0x300]},
    {"type": "no_stuck_signals", "can_ids": []},
    {"type": "can_timing_jitter", "can_ids": []},
    {"type": "alive_counter_wrap", "can_ids": []},
    {"type": "alive_counter_wrap", "can_ids": [0x300], "expected_wraps_min": 0},
    {"type": "all_heartbeats_active", "can_ids": [], "within_ms": 10},
    {"type": "file_exists"},
]


@pytest.mark.parametrize("verdict", _SIL_NEEDS_EVIDENCE, ids=lambda v: v["type"])
def test_sil_verdict_without_evidence_fails(verdict: dict) -> None:
    assert not _sil(verdict, _Bus())


def test_sil_no_stuck_signals_needs_two_frames_of_every_listed_id() -> None:
    check = {"type": "no_stuck_signals", "can_ids": [0x300, 0x301]}
    motor = (_Message(0x300, MotorSpeed_RPM=1), _Message(0x300, MotorSpeed_RPM=2))
    assert not _sil(check, _Bus(*motor, _Message(0x301)))
    assert _sil(check, _Bus(*motor, _Message(0x301), _Message(0x301)))


def test_sil_no_active_faults_needs_a_live_bus() -> None:
    check = {"type": "no_active_faults", "within_ms": 10}
    bus = _Bus(_Message(0x10))
    bus.newest_frame_time = lambda: time.monotonic()
    assert _sil(check, bus)
    silent = _Bus(_Message(0x10))
    silent.frames = [(time.monotonic() - 5.0, silent.frames[0][1])]
    assert not _sil(check, silent)


@pytest.mark.parametrize("run", [_sil, _hil], ids=["sil", "hil"])
def test_motor_shutdown_needs_a_motor_status_after_the_start(run) -> None:
    check = {"type": "motor_shutdown", "within_ms": 10}
    assert not run(check, _Bus())
    assert run(check, _Bus(_Message(0x300, MotorSpeed_RPM=0)))
    assert not run(check, _Bus(_Message(0x300, MotorSpeed_RPM=900)))
    stale = _Bus(_Message(0x300, MotorSpeed_RPM=0))
    stale.start += 1.0
    assert not run(check, stale)


def test_hil_state_check_needs_a_vehicle_state_frame() -> None:
    assert not _hil({"type": "vehicle_state", "expected": "INIT", "within_ms": 10}, _Bus())


def test_sil_mqtt_verdict_needs_the_named_field() -> None:
    class Telemetry:
        def wait_for_message(self, topic: str, timeout_sec: float = 0.0) -> dict:
            return {"other": 1}

    executor = verdict_checker.ScenarioExecutor(_Bus(), Telemetry())
    check = {"type": "mqtt_message", "topic": "t", "field": "score"}
    assert not executor._evaluate_verdict(check, observation_start=0.0).passed


@pytest.mark.parametrize("count, duration, passed", [(0, 0.3, False), (2, 0.3, False),
                                                     (6, 0.3, True)])
def test_hil_heartbeat_that_is_mostly_silent_fails(count: int, duration: float,
                                                   passed: bool) -> None:
    class Sparse:
        def __init__(self) -> None:
            self.left = count

        def recv(self, timeout: float = 0.0):
            time.sleep(0.05 if self.left else timeout)
            if not self.left:
                return None
            self.left -= 1
            return types.SimpleNamespace(arbitration_id=16)

    assert can_helpers.check_heartbeat(Sparse(), 16, 50, 60.0, duration)["passed"] is passed


def test_hil_fault_injection_reaches_the_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = []
    publish = types.ModuleType("paho.mqtt.publish")
    publish.single = lambda topic, **kwargs: sent.append(topic)
    for name in ("paho", "paho.mqtt"):
        _stub_when_missing(name)
    monkeypatch.setitem(sys.modules, "paho.mqtt.publish", publish)
    monkeypatch.setattr(sys.modules["paho.mqtt"], "publish", publish, raising=False)
    assert can_helpers.reset_mqtt_faults("broker") and sent


def test_sil_rpm_unchanged_needs_frames_during_the_observation() -> None:
    check = {"type": "motor_rpm_unchanged", "within_ms": 10}
    bus = _Bus(_Message(0x300, MotorSpeed_RPM=5))
    assert not _sil(check, bus)
    bus.frames.append((time.monotonic() + 0.005, _Message(0x300, MotorSpeed_RPM=5)))
    assert _sil(check, bus)


@pytest.mark.parametrize("action, step", [
    ("timing_analysis", {}),
    ("linker_map_check", {"map_file": "README.md"}),
    ("grep_absent", {"pattern": "x", "path": "no/such/folder"}),
])
def test_sil_step_that_analysed_nothing_cannot_pass(action: str, step: dict,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    # grep reports 2 when it could not search
    monkeypatch.setattr(verdict_checker.subprocess, "run", lambda *a, **k: types.SimpleNamespace(
        returncode=2, stdout="", stderr="no such folder"))
    executor = verdict_checker.ScenarioExecutor(_Bus(), None)
    executor._execute_step({"action": action, **step})
    tool = {"timing_analysis": "timing", "linker_map_check": "linker"}.get(action, "grep")
    check = {"type": "analysis_result", "tool": tool}
    assert not executor._evaluate_verdict(check, observation_start=0.0).passed


def test_sil_http_response_without_the_named_field_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = types.SimpleNamespace(status_code=200, json=lambda: {"other": 1})
    monkeypatch.setattr(verdict_checker.requests, "get", lambda *a, **k: answer, raising=False)
    check = {"type": "http_request", "url": "u", "response_field": "status"}
    assert not _sil(check, _Bus())
    assert _sil({**check, "response_field": "other"}, _Bus())


def test_sil_mqtt_message_after_the_limit_does_not_count() -> None:
    class Telemetry:
        def __init__(self, at: float) -> None:
            self.at = at

        def get_history(self, topic: str) -> list:
            return [(self.at, {"score": 1})]

        def wait_for_message(self, topic: str, timeout_sec: float = 0.0) -> dict:
            return {"score": 1}

    check = {"type": "mqtt_message", "topic": "t", "field": "score", "expected": 1,
             "within_ms": 100}
    start = time.monotonic() - 60.0
    for late, passed in ((0.05, True), (30.0, False)):
        executor = verdict_checker.ScenarioExecutor(_Bus(), Telemetry(start + late))
        assert executor._evaluate_verdict(check, observation_start=start).passed is passed


def test_hil_step_fails_when_the_fault_was_not_published(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hil_runner, "inject_mqtt_fault", lambda *a: False)
    executor = hil_runner.ScenarioExecutor(_Bus(), None)
    with pytest.raises(RuntimeError, match="not published"):
        executor._execute_step({"action": "inject_mqtt", "payload": {"type": "stall"}})


@pytest.mark.parametrize("module", [verdict_checker, hil_runner], ids=["sil", "hil"])
def test_teardown_still_runs_after_a_timeout(module, tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    done = []
    real = module.ScenarioExecutor._execute_step

    def record(self, step: dict) -> None:
        done.append(step.get("description"))
        real(self, step)

    monkeypatch.setattr(module.ScenarioExecutor, "_execute_step", record)
    _run_file(module, "timeout_sec: 0.1\nsteps: [{action: wait, seconds: 5}]\n"
              "teardown: [{action: wait, seconds: 0, description: restore}]", tmp_path)
    assert "restore" in done


# --- within_ms is a limit, counted from the stimulus ------------------------

def _timed(run, verdict: dict, frame: _Message, late: float,
           stimulus: float | None = None) -> bool:
    """Judge one frame that arrived ``late`` seconds after an observation start 60 s ago."""
    bus = _Bus(frame)
    bus.hil = run is _hil
    bus.start = time.monotonic() - 60.0
    bus.frames = [(bus.start + late, frame)]
    module = hil_runner if bus.hil else verdict_checker
    executor = module.ScenarioExecutor(bus, None)
    if stimulus is not None:
        at = bus.start + stimulus
        executor._stimulus = scenario_checks.Stimulus(at, at, False)
    return executor._evaluate_verdict(verdict, observation_start=bus.start).passed


_ESTOP = {"type": "can_message", "can_id": 1, "field": "EStop_Broadcast_Active",
          "expected": 1, "within_ms": 100}


@pytest.mark.parametrize("run, verdict, frame", [
    (_sil, _ESTOP, _Message(1, Active=1)),
    (_sil, {**_ESTOP, "match": "any"}, _Message(1, Active=1)),
    (_sil, {"type": "can_message", "can_id": 1, "within_ms": 100}, _Message(1)),
    (_sil, {"type": "vehicle_state", "expected": "LIMP", "within_ms": 100},
     _Message(0x100, Mode=3)),
    (_sil, {"type": "fault_priority", "expected_state": "LIMP", "within_ms": 100},
     _Message(0x100, Mode=3)),
    (_sil, {"type": "motor_shutdown", "within_ms": 100}, _Message(0x300, MotorSpeed_RPM=0)),
    (_sil, {"type": "motor_tracking", "within_ms": 100}, _Message(0x300, MotorSpeed_RPM=9)),
    (_sil, {"type": "dtc_broadcast", "dtc_code": 7, "within_ms": 100},
     _Message(0x500, Number=7)),
    (_sil, {"type": "steering_rate_limit", "within_ms": 100},
     _Message(0x200, SteerFaultStatus=1)),
    (_hil, {"type": "vehicle_state", "expected": "LIMP", "within_ms": 100},
     _Message(0x100, Mode=3)),
    (_hil, {"type": "motor_shutdown", "within_ms": 100}, _Message(0x300, MotorSpeed_RPM=0)),
    (_hil, {"type": "dtc_broadcast", "dtc_code": 7, "within_ms": 100},
     _Message(0x500, Number=7)),
    (_hil, {"type": "can_message", "can_id": 1, "timeout_sec": 0.1}, _Message(1)),
], ids=lambda value: getattr(value, "__name__", None) or (
    value.get("type") if isinstance(value, dict) else ""))
def test_evidence_after_the_time_limit_does_not_count(run, verdict: dict,
                                                      frame: _Message) -> None:
    assert _timed(run, verdict, frame, late=0.05)
    assert not _timed(run, verdict, frame, late=30.0)
    assert _timed(run, verdict, frame, late=30.05, stimulus=30.0)


def test_sil_frame_from_before_the_stimulus_does_not_count() -> None:
    assert not _timed(_sil, _ESTOP, _Message(1, Active=1), late=1.0, stimulus=30.0)


def test_sil_heartbeat_loss_must_begin_within_the_limit() -> None:
    check = {"type": "heartbeat_loss", "can_id": 16, "within_ms": 100}
    assert _timed(_sil, check, _Message(16), late=0.05)
    assert not _timed(_sil, check, _Message(16), late=30.0)


# --- timeout_sec ends a scenario --------------------------------------------

def _run_file(module, text: str, tmp_path: Path):
    class Quiet:
        available = False

        def reset(self) -> None:
            pass

    path = tmp_path / "slow.yaml"
    path.write_text(text, encoding="utf-8")
    bus = _Bus(states=(1,))
    bus.hil = module is hil_runner
    began = time.monotonic()
    result = module.ScenarioExecutor(bus, Quiet()).execute_scenario(path)
    return result, time.monotonic() - began


@pytest.mark.parametrize("module", [verdict_checker, hil_runner], ids=["sil", "hil"])
@pytest.mark.parametrize("body", [
    "steps: [{action: wait, seconds: 30}]\nverdicts: [{type: vehicle_state, expected: RUN}]",
    "setup: [{action: wait, seconds: 30}]\nverdicts: [{type: vehicle_state, expected: RUN}]",
    "verdicts: [{type: vehicle_state, expected: LIMP, within_ms: 30000}]",
], ids=["steps", "setup", "verdicts"])
def test_timeout_sec_ends_and_fails_the_scenario(module, body: str, tmp_path: Path) -> None:
    result, took = _run_file(module, "timeout_sec: 0.2\n" + body, tmp_path)
    assert not result.passed and "timeout_sec" in (result.error or "")
    assert took < 3.0


@pytest.mark.parametrize("module", [verdict_checker, hil_runner], ids=["sil", "hil"])
def test_scenario_inside_its_timeout_passes(module, tmp_path: Path) -> None:
    text = "timeout_sec: 20\nverdicts: [{type: vehicle_state, expected: RUN}]"
    result, _ = _run_file(module, text, tmp_path)
    assert result.passed, result.error


@pytest.mark.parametrize("module", [verdict_checker, hil_runner], ids=["sil", "hil"])
def test_scenario_that_judges_nothing_fails(module, tmp_path: Path) -> None:
    result, _ = _run_file(module, "timeout_sec: 20\n", tmp_path)
    assert not result.passed


@pytest.mark.parametrize("path", SIL_SCENARIOS + HIL_SCENARIOS, ids=lambda p: p.stem)
def test_fixed_waits_fit_into_the_timeout(path: Path) -> None:
    scenario = yaml.safe_load(path.read_text("utf-8"))
    waits = sum(step["seconds"] for part in ("setup", "steps")
                for step in scenario.get(part) or [] if step["action"] == "wait")
    watched = sum(v.get("duration_sec", 0) + v.get("window_sec", 0)
                  for v in scenario["verdicts"])
    assert waits + watched < scenario["timeout_sec"]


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
