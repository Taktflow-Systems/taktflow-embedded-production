# SPDX-License-Identifier: Apache-2.0
"""Run store, recorder, replay, comparison and export, shown on the toy system."""

import csv
import dataclasses
import gzip
import json
import os
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

import pytest

from xil import registry
from xil.contract import Engine, Event, Frame, Sink, Status, Verdict
from xil.engine.replay import ReplayEngine, differences, judge,replay_manifest, replay_scenario
from xil.record.compare import Tolerances, compare
from xil.testing.toy import ToyProfile
from xil.record.export import to_asc, to_csv
from xil.record.recorder import Recorder
from xil.record.store import RunError, RunStore, load_run
from xil.scenario import from_dict
from xil.testing.toy import ToyEngine, toy_manifest
from xil.world import World, manifest_from_dict

SCENARIO = {"schema": "xil.scenario/1", "name": "loss", "duration_ms": 1000,
            "steps": [{"at_ms": 200, "do": "driver.pedal", "with": {"pct": 90}},
                      {"at_ms": 400, "do": "bus.drop", "with": {"id": 0x20}}],
            "expect": [{"check": "state_reached", "state": 2}]}
STATES = Tolerances(states=("Ctl.State",), default=1000.0)


class WallToy(ToyEngine):
    """The toy without virtual time; every item of it arrives 3 ms later."""

    capabilities = ToyEngine.capabilities - {"clock.virtual"}

    def advance(self, until_us):
        return [dataclasses.replace(item, t_us=item.t_us + 3000) for item in super().advance(until_us)]


registry.register("engine", "toy_wall", WallToy)


def record(store, *, bug=False, engine="toy", keep="failures", raw=SCENARIO):
    """One recorded run; returns its result and its folder."""
    manifest = toy_manifest(bug)
    manifest["engine"]["kind"] = engine
    manifest = manifest_from_dict(manifest)
    recorder = Recorder(store, keep, commit="abc123")
    with World(manifest, [recorder]) as world:
        result = world.run(from_dict(raw))
    return result, store.folder / recorder.run_id


@pytest.fixture
def store(tmp_path):
    return RunStore(tmp_path / "store")


def test_the_recorder_and_the_replay_engine_satisfy_the_contracts(store):
    _, folder = record(store, bug=True)
    assert isinstance(Recorder(store), Sink) and isinstance(ReplayEngine(run=folder), Engine)
    assert ReplayEngine.capabilities == {"replay"}
    with pytest.raises(ValueError, match="keep must be one of"):
        Recorder(store, "some")


@pytest.mark.parametrize("keep, engine, bug, kept", [
    ("failures", "toy", False, False), ("failures", "toy", True, True), ("all", "toy", False, True),
    ("none", "toy", True, False), ("failures", "toy_wall", False, True), ("none", "toy_wall", False, True),
])
def test_which_runs_keep_their_stream(store, keep, engine, bug, kept):
    result, folder = record(store, bug=bug, engine=engine, keep=keep)
    assert load_run(folder).kept is kept
    assert result.status is (Status.FAIL if bug else Status.PASS)


def test_a_run_folder_holds_scenario_manifest_and_result(store):
    result, folder = record(store, bug=True)
    run = store.get(folder.name)
    assert run.scenario == from_dict(SCENARIO) and run.record["commit"] == "abc123"
    assert run.result() == result
    [row] = store.list(status="fail", signature="safe_on_loss:RUN", world="toy", kept=True)
    assert row["run_id"] == folder.name and row["scenario_id"] == result.scenario_id
    assert (row["trace_hash"], row["simulated_ms"]) == (result.trace_hash, 1000)
    assert store.list(signature="other") == [] and store.list(status=Status.PASS) == []
    with gzip.open(folder / "stream.jsonl.gz", "rt", encoding="utf-8") as stream:
        assert json.loads(stream.readline()) == {"schema": "xil.stream/1"}


def test_a_passing_run_is_reproduced_from_its_folder_alone(store):
    result, folder = record(store)
    run = load_run(folder)
    with World(manifest_from_dict(run.record["manifest"])) as world:
        assert world.run(run.scenario).trace_hash == result.trace_hash
    with pytest.raises(RunError, match="no stream kept"):
        judge(folder, "toy")


@pytest.mark.parametrize("engine, bug", [("toy", False), ("toy", True), ("toy_wall", True)])
def test_a_replay_gives_the_same_verdicts_features_and_hash(store, engine, bug):
    result, folder = record(store, bug=bug, engine=engine, keep="all")
    again = judge(folder, "toy")
    assert (again.status, again.verdicts, again.features) == (result.status, result.verdicts, result.features)
    assert (again.trace_hash, again.simulated_us, again.scenario_id) == (
        result.trace_hash, result.simulated_us, result.scenario_id)
    assert again.reproducible is result.reproducible and again.info == result.info


def test_a_world_with_the_replay_engine_judges_old_data_and_adds_no_stimulus(store):
    result, folder = record(store, bug=True)
    run = load_run(folder)
    copy = Recorder(store, "all")
    with World(replay_manifest(run, "toy"), [copy]) as world:
        again = world.run(replay_scenario(run))
    assert again.verdicts == result.verdicts and again.trace_hash == result.trace_hash
    replayed = load_run(store.folder / copy.run_id).items()
    assert replayed == run.items()


def test_a_run_the_world_could_not_do_keeps_its_verdicts(store):
    raw = {**SCENARIO, "steps": [{"at_ms": 300, "do": "node.kill", "with": {"node": "ctl"}}]}
    result, folder = record(store, raw=raw)
    assert [v.status for v in result.verdicts] == [Status.NOT_APPLICABLE] and not load_run(folder).kept
    assert judge(folder, "toy") == result


def test_a_world_that_breaks_in_the_middle_leaves_its_trace(store, monkeypatch):
    real = ToyEngine.advance

    def breaks(self, until_us):
        if until_us > 300_000:
            raise RuntimeError("lost the bus")
        return real(self, until_us)

    monkeypatch.setattr(ToyEngine, "advance", breaks)
    with pytest.raises(RuntimeError, match="lost the bus"):
        record(store)
    [row] = store.list(status="fail", signature="world:RuntimeError", kept=True)
    assert load_run(store.folder / row["run_id"]).items()[-1].t_us == 300_000


def _save_many(root):
    store = RunStore(root)
    return [record(store)[1].name for _ in range(20)]


def test_two_processes_save_at_once(store):
    with ProcessPoolExecutor(2, mp_context=get_context("spawn")) as pool:
        saved = [name for names in pool.map(_save_many, [store.root] * 2, timeout=40) for name in names]
    assert len(set(saved)) == 40 and {row["run_id"] for row in store.list()} == set(saved)


def test_rebuild_skips_and_reports_damaged_folders(store):
    good = record(store, bug=True)[1]
    bad_json, cut, lost = (record(store, bug=True)[1] for _ in range(3))
    (bad_json / "run.json").write_text("{", encoding="utf-8")
    stream = cut / "stream.jsonl.gz"
    stream.write_bytes(stream.read_bytes()[:40])
    (lost / "stream.jsonl.gz").unlink()
    (store.folder / ".tmp-half-written").mkdir()
    (store.root / "index.sqlite").unlink()
    fresh = RunStore(store.root)
    damaged = dict(fresh.rebuild())
    assert set(damaged) == {bad_json.name, cut.name, lost.name}
    assert "damaged" in damaged[bad_json.name] and "no stream" in damaged[lost.name]
    assert [row["run_id"] for row in fresh.list()] == [good.name]


def test_prune_takes_only_streams_of_passing_reproducible_runs(store):
    failing = record(store, bug=True, keep="all")[1]
    wall = record(store, engine="toy_wall")[1]
    old, new = (record(store, keep="all")[1] for _ in range(2))
    assert store.prune(store.size()) == []
    assert store.prune(store.size() - 1) == [old.name]
    assert store.prune(0) == [new.name]
    assert load_run(failing).kept and load_run(wall).kept and not load_run(old).kept
    assert {row["run_id"] for row in store.list(kept=True)} == {failing.name, wall.name}
    assert store.rebuild() == []


def test_equal_runs_compare_as_same(store):
    folders = [record(store, keep="all")[1] for _ in range(2)]
    found = compare(*folders, Tolerances(states=("Ctl.State",)))
    assert found.same and found.frames_compared and found.first_frame is None
    assert found.messages["can0:0x10"]["frames"] == [100, 100]
    assert found.messages["can0:0x10"]["cycle_ms"][0] == {"min": 10.0, "mean": 10.0, "max": 10.0}


def test_ignored_signals_and_the_tolerances_of_the_profile(store, monkeypatch):
    good, bad = record(store, keep="all")[1], record(store, bug=True)[1]
    assert compare(good, bad, Tolerances(states=("Ctl.State",), ignore=("*.Duty",))).outside == []
    monkeypatch.setattr(ToyProfile, "tolerances", lambda self: Tolerances(default=1000.0), raising=False)
    assert compare(good, bad).outside == []


def test_a_defect_shows_as_state_difference_signal_distance_verdict_and_first_frame(store):
    good = record(store, keep="all")[1]
    bad = record(store, bug=True)[1]
    found = compare(good, bad, Tolerances(states=("Ctl.State",)))
    first = found.first_state_difference
    assert (first["signal"], first["index"], first["kind"]) == ("Ctl.State", 2, "sequence")
    assert first["a"][1] == 2.0 and first["b"] is None
    assert found.outside == ["Ctl.Duty"] and found.signals["Ctl.Duty"]["largest"] == 90.0
    assert 0 < found.signals["Ctl.Duty"]["mean"] < 90.0
    assert {row["oracle"] for row in found.verdicts} == {"safe_on_loss", "state_reached"}
    assert found.first_frame["a"]["t_us"] == first["a"][0] * 1000
    text = found.text()
    assert "first state difference: Ctl.State" in text and "outside tolerance: Ctl.Duty" in text
    assert json.loads(json.dumps(found.to_dict()))["same"] is False


def test_a_wall_clock_run_is_aligned_on_its_first_state_change(store):
    sim = record(store, keep="all")[1]
    wall = record(store, engine="toy_wall")[1]
    found = compare(sim, wall, STATES)
    assert found.offset_ms == 3.0 and not found.frames_compared and found.first_frame is None
    assert found.first_state_difference is None and found.state_time_ms["Ctl.State"] == 0.0
    unaligned = compare(sim, wall, dataclasses.replace(STATES, align=False, state_time_ms=2.0))
    assert unaligned.first_state_difference["kind"] == "time"
    assert unaligned.state_time_ms["Ctl.State"] == 3.0


def test_the_asc_export_reads_back_as_the_same_frames(store, tmp_path):
    can = pytest.importorskip("can")
    _, folder = record(store, bug=True, engine="toy_wall")
    frames = [item for item in load_run(folder).items() if isinstance(item, Frame)]
    assert to_asc(folder, tmp_path / "run.asc") == {"can0": 0}
    read = list(can.ASCReader(tmp_path / "run.asc"))
    assert [(round(m.timestamp * 1e6), m.channel, m.arbitration_id, bytes(m.data), m.is_extended_id) for m in read] \
        == [(f.t_us, 0, f.id, f.data, False) for f in frames]


def test_the_csv_export_holds_the_chosen_signals(store, tmp_path):
    _, folder = record(store, bug=True)
    to_csv(folder, tmp_path / "run.csv", ["Ctl.State", "Ctl.Duty"])
    with open(tmp_path / "run.csv", newline="", encoding="utf-8") as stream:
        rows = list(csv.reader(stream))
    assert rows[0] == ["t_ms", "Ctl.State", "Ctl.Duty"] and len(rows) == 101
    assert rows[1] == ["10.0", "0.0", "0.0"] and rows[-1] == ["1000.0", "1.0", "90.0"]


def test_trim_keeps_one_full_trace_per_finding_and_fits_the_limit(store):
    signature = "safe_on_loss:RUN"
    other = {**SCENARIO, "duration_ms": 900}
    first, again = (record(store, bug=True)[1] for _ in range(2))
    shrunk = record(store, bug=True, raw=other)[1]
    newest = record(store, bug=True)[1]
    passing = [record(store)[1] for _ in range(3)]
    (store.folder / ".tmp-running").mkdir()
    findings = {signature: from_dict(other).id}
    assert store.trim(store.size(), findings) == []
    removed = store.trim(store.size() - 1, findings)
    assert removed == [passing[0].name]
    assert set(store.trim(0, findings)) == {passing[1].name, passing[2].name, first.name, again.name}
    assert {row["run_id"] for row in store.list()} == {shrunk.name, newest.name}
    assert load_run(shrunk).items() and load_run(newest).items() and not first.exists()
    assert (store.folder / ".tmp-running").is_dir() and store.rebuild() == []


def test_trim_keeps_the_trace_of_a_finding_no_verdict_names(store):
    runs = [record(store, keep="all")[1] for _ in range(3)]
    store.trim(0, {"not_reproducible:x": from_dict(SCENARIO).id})
    assert [row["run_id"] for row in store.list()] == [runs[-1].name]


def test_trim_takes_two_findings_under_one_signature(store):
    other = {**SCENARIO, "duration_ms": 900}
    first = record(store, bug=True)[1]
    second = record(store, bug=True, raw=other)[1]
    record(store, bug=True, raw={**SCENARIO, "duration_ms": 800})
    pairs = [("safe_on_loss:RUN", from_dict(raw).id) for raw in (SCENARIO, other)]
    store.trim(0, pairs)
    assert first.exists() and second.exists()


def test_a_run_that_ended_with_a_world_exception_replays_as_that(store, monkeypatch):
    real = ToyEngine.advance

    def breaks(self, until_us):
        if until_us > 600_000:
            raise RuntimeError("the engine broke")
        return real(self, until_us)

    monkeypatch.setattr(ToyEngine, "advance", breaks)
    recorder = Recorder(store)
    with World(manifest_from_dict(toy_manifest()), [recorder]) as world, pytest.raises(RuntimeError):
        world.run(from_dict(SCENARIO))
    monkeypatch.undo()
    stored = load_run(store.folder / recorder.run_id).result()
    again = judge(store.folder / recorder.run_id, "toy")
    assert [v.signature for v in stored.verdicts] == ["world:RuntimeError"]
    assert (again.status, again.verdicts, again.trace_hash) == (stored.status, stored.verdicts, stored.trace_hash)
    assert differences(stored, again) == []


def test_differences_name_the_verdicts_and_the_hash(store):
    result, _ = record(store, bug=True)
    other = dataclasses.replace(result, verdicts=result.verdicts[:1], status=Status.PASS, trace_hash="0")
    text = "\n".join(differences(result, other))
    assert "trace hash" in text and "status" in text and "state_reached" in text


def test_a_reason_code_survives_the_store(store):
    _, folder = record(store, bug=True)
    run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    assert all("reason" in row for row in run["result"]["verdicts"])
    del run["result"]["verdicts"][0]["reason"]
    (folder / "run.json").write_text(json.dumps(run), encoding="utf-8")
    assert load_run(folder).result().verdicts[0].reason == ""


class ReplayedMon(ToyEngine):
    """mon is only replayed, and the engine can only say so after its start."""

    def start(self, nodes, probes, seed):
        super().start(nodes, probes, seed)
        self.stand_ins = frozenset({"mon"})
        self.s["news"].append(Event(0, "log", "mon", {"stand_in": "replay"}))


class Late(ToyEngine):
    def verdicts(self, t_us):
        return [Verdict("timing", Status.INCONCLUSIVE, t_us, "steps late", "timing:disturbed")]


@pytest.mark.parametrize("engine", ["ReplayedMon", "Late"])
def test_a_replay_keeps_what_the_engine_said_about_the_run(store, engine):
    registry.register("engine", engine, f"xil.tests.test_record:{engine}")
    result, folder = record(store, engine=engine, keep="all")
    again = judge(folder, "toy")
    assert (again.status, again.verdicts) == (result.status, result.verdicts)
    assert {v.status for v in result.verdicts} != {Status.PASS}


class Uneven(ToyEngine):
    reproducible = False


def test_compare_aligns_runs_of_an_engine_that_is_not_reproducible(store):
    registry.register("engine", "Uneven", "xil.tests.test_record:Uneven")
    _, folder = record(store, engine="Uneven", keep="all")
    found = compare(folder, folder, STATES, "toy")
    assert found.frames_compared is False


def unindexed(store, count):
    """Run folders as a writer leaves them when it is killed between the rename and the index row."""
    runs = [record(store, keep="all")[1] for _ in range(count)]
    with store._index() as db:
        db.executemany("DELETE FROM runs WHERE run_id = ?", [(run.name,) for run in runs])
    return runs


def test_trim_removes_run_folders_that_have_no_index_row(store):
    runs = unindexed(store, 4)
    store.trim(0, {})
    assert not [run for run in runs if run.exists()] and store.list() == []


def test_trim_keeps_an_unindexed_run_that_a_finding_needs(store):
    runs = unindexed(store, 2)
    store.trim(0, {"not_reproducible:x": from_dict(SCENARIO).id})
    [row] = store.list()
    assert row["run_id"] in {run.name for run in runs}


def test_trim_removes_an_old_damaged_folder_and_leaves_a_young_one(store):
    old, young = (record(store, keep="all")[1] for _ in range(2))
    for run in (old, young):
        (run / "run.json").write_text("{", encoding="utf-8")
        with store._index() as db:
            db.execute("DELETE FROM runs WHERE run_id = ?", (run.name,))
    os.utime(old, (1, 1))
    store.trim(0, {})
    assert not old.exists() and young.exists()


def resaved(store, frames_of):
    """A stored wall-clock run whose frames are what frames_of makes of those of one toy run."""
    folder = record(store, engine="toy_wall", keep="all")[1]
    run = load_run(folder)
    events = [item for item in run.items() if not isinstance(item, Frame)]
    return store.folder / store.save(run.record, [*events, *frames_of])


def counted(store, cyclic, event):
    """A wall-clock run with that many frames on two identifiers, all of equal content, one per millisecond."""
    return resaved(store, [Frame(1000 * (n + 1), "can0", can_id, b"", "a")
                           for can_id, count in ((0x700, cyclic), (0x701, event)) for n in range(count)])


COUNTS = Tolerances(message_share=0.05, message_slack=3, event_slack=1)


@pytest.mark.parametrize("a, b, tolerances, outside", [
    ((100, 1), (100, 200), Tolerances(), ["can0:0x701"]),
    ((100, 1), (100, 200), COUNTS, ["can0:0x701"]),
    ((100, 2), (104, 3), COUNTS, []),
    ((200, 2), (191, 2), COUNTS, []),
    ((100, 2), (80, 2), COUNTS, ["can0:0x700"]),
    ((100, 2), (100, 4), COUNTS, ["can0:0x701"]),
    ((100, 0), (100, 1), COUNTS, ["can0:0x701"]),
])
def test_message_counts_are_part_of_same(store, a, b, tolerances, outside):
    found = compare(counted(store, *a), counted(store, *b), tolerances, "toy")
    assert found.outside_messages == outside and found.same == (not outside)
    assert all(f"message outside tolerance: {name}" in found.text() for name in outside)


def test_many_frames_without_a_steady_cycle_are_events(store):
    def bursts(count):
        times = [1000 * (100 * (n // 4) + n % 4 + 1) for n in range(count)]
        return resaved(store, [Frame(t, "can0", 0x701, b"", "a") for t in times])

    assert compare(bursts(20), bursts(23), COUNTS, "toy").outside_messages == ["can0:0x701"]
