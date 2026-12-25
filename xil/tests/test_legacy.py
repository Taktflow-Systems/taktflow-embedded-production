# SPDX-License-Identifier: Apache-2.0
"""The importer of the old SIL, HIL and PIL scenario files."""

from __future__ import annotations

from pathlib import Path

import cantools
import pytest
import yaml

from xil import legacy, scenario

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [ROOT / "test" / kind / "scenarios" for kind in ("sil", "hil", "pil")]
COMMITTED = ROOT / "xil" / "profiles" / "zonal_vehicle" / "scenarios" / "legacy"
REPORT = ROOT / "docs" / "platform" / "legacy-import.md"

ACTIONS = {
    "driver.pedal", "driver.estop", "env.grade", "env.obstacle", "plant.overcurrent", "plant.creep_current",
    "plant.stall", "plant.motor_temp", "plant.battery", "plant.steer_stuck", "plant.brake_stuck", "plant.sensor_bias",
    "bus.drop", "bus.delay", "bus.corrupt", "bus.replay", "bus.inject", "bus.flood", "node.kill", "node.restart",
    "node.freeze", "node.clock",
}
CHECKS = {"state_reached", "state_kept", "signal_range", "signal_seen", "frame_seen", "frame_absent", "dtc_seen", "no_dtc"}
NODES = {"cvc", "fzc", "rzc", "sc", "bcm", "icu", "tcu"}


@pytest.fixture(scope="module")
def fresh(tmp_path_factory) -> tuple[Path, Path]:
    out = tmp_path_factory.mktemp("import")
    report = out / "report.md"
    assert legacy.main([*map(str, SOURCES), "--out", str(out / "scenarios"), "--report", str(report)]) == 0
    return out / "scenarios", report


def _rows(report: Path) -> dict[str, str]:
    cells = [line.split("|") for line in report.read_text(encoding="utf-8").splitlines() if line.startswith("| test/")]
    return {row[1].strip(): row[2].strip() for row in cells}


def _loaded(folder: Path) -> list[scenario.Scenario]:
    return [scenario.load(path) for path in sorted(folder.glob("*.yaml"))]


def test_every_file_is_accounted_for(fresh):
    sources = {path.relative_to(ROOT).as_posix() for folder in SOURCES for path in folder.glob("*.yaml")}
    rows = _rows(fresh[1])
    assert len(sources) == 58
    assert set(rows) == sources
    assert set(rows.values()) <= {"full", "partly", "not possible"}
    assert len(_loaded(fresh[0])) == sum(result != "not possible" for result in rows.values())


def test_names_exist_in_the_vocabulary_or_the_dbc(fresh):
    dbc = cantools.database.load_file(str(ROOT / "gateway" / "taktflow_vehicle.dbc"))
    messages = {message.name for message in dbc.messages}
    signals = {f"{m.name}.{s.name.removeprefix(m.name + '_')}" for m in dbc.messages for s in m.signals}
    mode = dbc.get_message_by_name("Vehicle_State").get_signal_by_name("Vehicle_State_Mode")
    states = {str(name) for name in mode.choices.values()}
    for item in _loaded(fresh[0]):
        assert item.name.startswith("legacy-") and "old id" in item.notes and item.expect
        assert item.actions <= ACTIONS, item.name
        for step in item.steps:
            assert step.stimulus.args.get("node", "cvc") in NODES
        for row in item.expect:
            assert row["check"] in CHECKS
            wanted = row.get("state", "RUN")
            assert set([wanted] if isinstance(wanted, str) else wanted) <= states
            assert row.get("message", "CVC_Heartbeat") in messages
            assert row.get("signal", "Vehicle_State.Mode") in signals


def test_checks_fit_into_the_run(fresh):
    for item in _loaded(fresh[0]):
        for row in item.expect:
            end = row.get("after_ms", 0) + row.get("within_ms", 0)
            assert max(end, row.get("from_ms", -1) + 1) <= item.duration_ms, (item.name, row)


def test_committed_output_equals_a_fresh_import(fresh):
    new = {path.name: path.read_text(encoding="utf-8") for path in fresh[0].glob("*.yaml")}
    old = {path.name: path.read_text(encoding="utf-8") for path in COMMITTED.glob("*.yaml")}
    assert old == new
    assert REPORT.read_text(encoding="utf-8") == fresh[1].read_text(encoding="utf-8")


def _convert(tmp_path: Path, raw: dict) -> legacy.Result:
    path = tmp_path / "hil_999_sample.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return legacy.convert(path)


def test_old_and_repaired_spelling_give_the_same_scenario(tmp_path):
    def sample(key: str, states: str, within: str, low: str) -> dict:
        return {"id": "HIL-999", "steps": [
            {"action": "inject_mqtt", "payload": f'{{"{key}":"overcurrent","current_ma":28000}}'},
            {"action": "wait", "seconds": 5}],
            "verdicts": [{"type": "vehicle_state", states: ["SAFE_STOP"], within: 5000},
                         {"type": "signal_range", "can_id": 0x302, "byte_offset": 2, low: 250}]}

    old = _convert(tmp_path, sample("fault", "expected_state", "timeout_ms", "min"))
    new = _convert(tmp_path, sample("type", "expected", "within_ms", "min_value"))
    assert old.scenario == new.scenario
    assert {"check": "state_reached", "state": ["SAFE_STOP", "SHUTDOWN"], "after_ms": 6000, "within_ms": 5000} in old.scenario.expect
    assert old.scenario.expect[-1]["min"] == 25.0


def test_an_action_or_check_without_a_counterpart_is_named(tmp_path):
    result = _convert(tmp_path, {"id": "HIL-999", "steps": [{"action": "wait", "seconds": 1}],
                                 "verdicts": [{"type": "mqtt_message"}, {"type": "can_message", "can_id": 0x100}]})
    assert result.status == "partly" and "mqtt_message" in result.lost[0]
    unknown = _convert(tmp_path, {"id": "HIL-999", "steps": [{"action": "solder"}], "verdicts": []})
    assert unknown.status == "not possible" and unknown.scenario is None and "solder" in unknown.lost[0]


def test_distances_are_kept_and_a_reset_ends_the_faults(tmp_path):
    result = _convert(tmp_path, {"id": "HIL-999", "steps": [
        {"action": "inject_scenario", "name": "overcurrent"}, {"action": "wait", "seconds": 3},
        {"action": "inject_scenario", "name": "reset"}],
        "verdicts": [{"type": "can_message", "can_id": 0x100}]})
    steps = {(s.at_ms, s.stimulus.action): s.stimulus for s in result.scenario.steps}
    assert steps[(6000, "driver.pedal")].args == {"pct": 95}
    assert steps[(6500, "plant.overcurrent")].for_ms == 10500 - 6500
    assert steps[(10500, "node.restart")].args["off_ms"] in (3000, 6000)


def test_the_limits_of_a_value_check_are_read_from_min_and_max(tmp_path):
    result = _convert(tmp_path, {"id": "HIL-999", "steps": [{"action": "wait", "seconds": 1}],
                                 "verdicts": [{"type": "can_message", "can_id": 0x302,
                                               "field": "Motor_Temperature_WindingTemp1_C", "min": 100.0}]})
    assert result.scenario.expect[-1]["min"] == 100.0
