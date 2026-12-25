# SPDX-License-Identifier: Apache-2.0
"""The command line on the toy system: commands, exit codes, clear messages, stop by signal."""

import json
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from xil import registry
from xil.__main__ import main
from xil.scenario import from_dict, load
from xil.testing.toy import toy_manifest

REPO = Path(__file__).resolve().parents[2]
FAILING = {"schema": "xil.scenario/1", "name": "loss", "duration_ms": 1000,
           "steps": [{"at_ms": 100, "do": "plant.stall"}, {"at_ms": 200, "do": "driver.pedal", "with": {"pct": 90}},
                     {"at_ms": 400, "do": "bus.drop", "with": {"id": 0x20}}],
           "expect": []}


@pytest.fixture
def files(tmp_path):
    def write(name, data):
        path = tmp_path / name
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return str(path)

    return {"good": write("good.yaml", toy_manifest()), "bad": write("bad.yaml", toy_manifest(bug=True)),
            "scenario": write("loss.yaml", FAILING),
            "foreign": write("foreign.yaml", {**FAILING, "steps": [{"at_ms": 1, "do": "bus.corrupt"}]}),
            "wrong": write("wrong.yaml", {**FAILING, "expected": []})}


def test_run_exits_with_the_verdict(files, capsys):
    assert main(["run", files["scenario"], "--world", files["good"]]) == 0
    assert main(["run", files["scenario"], "--world", files["bad"]]) == 1
    assert "safe_on_loss" in capsys.readouterr().out
    assert main(["run", files["foreign"], "--world", files["good"]]) == 3
    assert main(["run", files["foreign"], files["scenario"], "--world", files["bad"]]) == 1


def test_run_writes_json(files, capsys):
    assert main(["run", files["scenario"], "--world", files["bad"], "--json"]) == 1
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["status"] == "fail" and rows[0]["scenario_id"] == from_dict(FAILING).id


@pytest.mark.parametrize("argv", [[], ["nothing"], ["run", "--world", "x.yaml"],
                                  ["explore", "--world", "w", "--state", "s"],
                                  ["explore", "--world", "w", "--state", "s", "--runs", "0"]])
def test_a_wrong_command_line_is_a_usage_error(argv, capsys):
    assert main(argv) == 2
    assert capsys.readouterr().err


def test_a_wrong_file_is_named_without_a_traceback(files, capsys):
    assert main(["run", files["wrong"], "--world", files["good"]]) == 2
    error = capsys.readouterr().err
    assert "expected" in error and "Traceback" not in error
    assert main(["run", files["scenario"], "--world", "no-such-world.yaml"]) == 2


def test_a_missing_part_gives_a_clear_message(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "xil.legacy", None)
    assert main(["import", "old.yaml", "--out", "x"]) == 2
    assert "xil.legacy" in capsys.readouterr().err


def test_explore_then_replay_and_compare_the_stored_run(files, tmp_path, capsys):
    state = tmp_path / "state"
    args = ["explore", "--world", files["bad"], "--state", str(state), "--workers", "1", "--window-ms", "1500"]
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    (seeds / "loss.yaml").write_text(yaml.safe_dump(FAILING), encoding="utf-8")
    assert main([*args, "--runs", "1", "--seeds", str(seeds)]) == 1
    assert "safe_on_loss:RUN" in capsys.readouterr().out
    pytest.importorskip("xil.record.store")
    runs = sorted((state / "store" / "runs").iterdir())
    failing = [run for run in runs if (run / "stream.jsonl.gz").exists()] or runs
    assert main(["replay", str(failing[0])]) == 1
    assert "equals the stored one: yes" in capsys.readouterr().out
    assert main(["compare", str(failing[0]), str(failing[0])]) == 0


def test_explore_of_the_good_system_exits_zero(files, tmp_path):
    assert main(["explore", "--world", files["good"], "--state", str(tmp_path / "s"), "--runs", "20",
                 "--workers", "2", "--window-ms", "1000"]) == 0


def test_explore_keeps_its_state_folder_under_the_limit(files, tmp_path):
    pytest.importorskip("xil.record.store")
    state = tmp_path / "s"
    args = ["explore", "--world", files["bad"], "--state", str(state), "--workers", "1", "--window-ms", "1500",
            "--runs", "150"]
    assert main([*args, "--max-state-mb", "0.3", "--futures", "4"]) == 1
    status = json.loads((state / "status.json").read_text(encoding="utf-8"))
    size = sum(path.stat().st_size for path in state.rglob("*") if path.is_file())
    assert size <= 0.3 * 2**20 and status["state_limit_mb"] == 0.3 and not status["state_over_limit"]
    assert status["branching"]["branched_runs"] > 0
    traced = [json.loads((run / "run.json").read_text(encoding="utf-8")) for run in (state / "store" / "runs").iterdir()
              if (run / "stream.jsonl.gz").exists()]
    named = {v["signature"] for row in traced for v in row["result"]["verdicts"] if v["status"] == "fail"}
    assert {row["signature"] for row in status["findings"] if row["kind"] == "failure"} <= named


def test_shrink_writes_the_smallest_scenario(files, tmp_path):
    out = tmp_path / "small.yaml"
    assert main(["shrink", files["scenario"], "--world", files["bad"], "--out", str(out)]) == 1
    assert [step.stimulus.action for step in load(out).steps] == ["driver.pedal", "bus.drop"]
    assert main(["shrink", files["scenario"], "--world", files["good"]]) == 0


def test_doctor_names_every_check(capsys):
    assert main(["doctor"]) in (0, 1)
    output = capsys.readouterr().out
    assert "package PyYAML" in output and "C compiler" in output


@pytest.mark.skipif(sys.platform == "win32", reason="a signal cannot be sent to a process without a console")
@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_an_endless_campaign_stops_cleanly_and_continues(files, tmp_path, number):
    state = tmp_path / "state"
    command = [sys.executable, "-m", "xil", "explore", "--world", files["good"], "--state", str(state),
               "--forever", "--workers", "2", "--window-ms", "1000"]

    def status():
        path = state / "status.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"runs": 0}

    def session(more_than):
        process = subprocess.Popen(command, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 30
            while status()["runs"] <= more_than and time.monotonic() < deadline:
                assert process.poll() is None, process.stdout.read()
                time.sleep(0.1)
            process.send_signal(number)
            output = process.communicate(timeout=30)[0].decode()
        finally:
            process.kill()
        assert process.returncode == 0 and "Traceback" not in output, output
        return status()

    first = session(0)
    assert first["state"] == "stopped" and first["runs"] > 0 and first["counts"]["engine"] == 0
    second = session(first["runs"])
    assert second["runs"] > first["runs"] and second["findings"] == []


def test_replay_compares_the_verdicts_and_names_the_commits(files, tmp_path, capsys):
    pytest.importorskip("xil.record.store")
    store = tmp_path / "store"
    assert main(["run", files["scenario"], "--world", files["good"], "--store", str(store)]) == 0
    [folder] = (store / "runs").iterdir()
    assert main(["replay", str(folder)]) == 0
    record = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    record["commit"] = "0123abc"
    record["result"]["status"] = "fail"
    record["result"]["verdicts"].append({"oracle": "cycle_time", "status": "fail", "t_us": 1, "message": "late",
                                         "signature": "cycle_time:SC_Status", "requirement": "", "evidence": {}})
    (folder / "run.json").write_text(json.dumps(record), encoding="utf-8")
    capsys.readouterr()
    assert main(["replay", str(folder)]) == 1
    output = capsys.readouterr().out
    assert "cycle_time:SC_Status" in output and "0123abc" in output and "equals the stored one: yes" in output


def test_explore_on_wall_clock_is_refused_without_the_option(files, tmp_path, capsys):
    registry.register("engine", "wall", "xil.tests.test_explore:WallEngine")
    raw = toy_manifest()
    raw["engine"]["kind"] = "wall"
    world = tmp_path / "wall.yaml"
    world.write_text(yaml.safe_dump(raw), encoding="utf-8")
    args = ["explore", "--world", str(world), "--state", str(tmp_path / "s"), "--runs", "1"]
    assert main(args) == 2
    assert "--allow-wall-clock" in capsys.readouterr().err
    assert main([*args, "--allow-wall-clock"]) == 0
