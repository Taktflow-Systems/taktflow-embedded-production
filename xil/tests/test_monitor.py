# SPDX-License-Identifier: Apache-2.0
"""Console, live world and telemetry, on a state folder written by the campaign's own classes and the toy world."""

import builtins
import http.client
import io
import json
import os
import re
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from xil.contract import Event, Frame
from xil.explore.coverage import Coverage
from xil.explore.findings import Findings
from xil.monitor import mqtt, server
from xil.monitor.live import LiveSession
from xil.monitor.runs import Runs
from xil.monitor.state import StateDir, coverage_view, feature_counts
from xil.monitor.view import Collector, state_signal, thin
from xil.record.recorder import Recorder
from xil.record.store import RunStore
from xil.scenario import from_dict
from xil.testing.toy import toy_manifest
from xil.world import World, manifest_from_dict

FAILING = {"schema": "xil.scenario/1", "name": "loss at high duty", "duration_ms": 1000,
           "steps": [{"at_ms": 200, "do": "driver.pedal", "with": {"pct": 90}},
                     {"at_ms": 400, "do": "bus.drop", "with": {"id": 0x20}}]}
SIGNATURE = "safe_on_loss:RUN"


def write_state(folder: Path) -> str:
    """A campaign state folder with one finding and its recorded run; returns the run id."""
    store = RunStore(folder / "store")
    manifest = manifest_from_dict(toy_manifest(bug=True))
    recorder = Recorder(store, keep="all")
    scenario = from_dict(FAILING)
    with World(manifest, sinks=[recorder]) as world:
        result = world.run(scenario)
    coverage = Coverage()
    coverage.add(result.features, 1, result.simulated_us)
    coverage.save(folder / "coverage.json")
    findings = Findings(folder / "findings", folder / "toy.yaml")
    findings.record(SIGNATURE, "failure", scenario, 1, {"world": "toy", "requirement": "TOY-1", "message": "still RUN"})
    (folder / "corpus").mkdir()
    (folder / "corpus" / f"{scenario.id}.yaml").write_text("x", encoding="utf-8")
    status = {"schema": "xil.status/1", "state": "running", "world": "toy", "runs": 12, "runs_per_minute": 40.0,
              "simulated_hours": 0.01, "speed": 8.0, "corpus": 1, "counts": {"pass": 11, "fail": 1},
              "workers": [{"id": 0, "state": "running", "scenario": "s", "since_s": 1.0, "runs": 12, "cpu": 0}]}
    (folder / "status.json").write_text(json.dumps(status), encoding="utf-8")
    row = json.dumps({"updated": "2026-01-01T10:00:00+00:00", "features": 3, "findings": 0})
    (folder / "history.jsonl").write_text(row + "\n" + row.replace(":00+", ":30+") + "\n{half", encoding="utf-8")
    return recorder.run_id


@pytest.fixture(scope="module")
def campaign(tmp_path_factory):
    folder = tmp_path_factory.mktemp("campaign")
    return folder, write_state(folder)


@pytest.fixture()
def serve():
    started = []

    def start(state, **options):
        made = server.make_server(state, port=0, **options)
        threading.Thread(target=made.serve_forever, daemon=True).start()
        started.append(made)
        return made

    yield start
    for made in started:
        made.shutdown()
        made.server_close()


def call(made, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", made.server_address[1], timeout=10)
    try:
        method = "GET" if body is None else "POST"
        connection.request(method, path, body=None if body is None else json.dumps(body), headers=headers or {})
        reply = connection.getresponse()
        data = reply.read()
        if reply.getheader("Content-Type") == "application/json":
            data = json.loads(data)
        return reply.status, data
    finally:
        connection.close()


CONSOLE = {"X-Xil-Console": "1", "Content-Type": "application/json"}


def test_an_absent_state_folder_is_empty_not_an_error(tmp_path, serve):
    made = serve(tmp_path / "nothing")
    status, data = call(made, "/api/campaign")
    assert status == 200 and data["present"] is False and data["stale"] is True and data["history"] == []
    for path in ("/api/coverage", "/api/findings", "/api/runs"):
        assert call(made, path)[0] == 200


def test_a_half_written_status_keeps_the_last_one_and_old_data_is_stale(tmp_path, serve):
    path = tmp_path / "status.json"
    path.write_text('{"state": "running"}', encoding="utf-8")
    reader = StateDir(tmp_path)
    assert reader.status()[0] == {"state": "running"} and reader.status()[1] < 15
    path.write_text('{"state": "ru', encoding="utf-8")
    assert reader.status()[0] == {"state": "running"}
    path.write_text('{"state": "running"}', encoding="utf-8")
    os.utime(path, (time.time() - 60, time.time() - 60))
    data = call(serve(tmp_path), "/api/campaign")[1]
    assert data["stale"] is True and 55 < data["age_s"] < 90


def test_coverage_shows_seen_unseen_and_forbidden_edges_by_name():
    features = feature_counts({"features": {"edge:None>0": {"count": 4}, "edge:0>1": {"count": 3},
                                            "edge:1>0": {"count": 1}, "stimulus:driver.pedal@1": {"count": 2}}})
    view = coverage_view(features, [("INIT", "RUN"), ("RUN", "SAFE")], {"0": "INIT", "1": "RUN", "2": "SAFE"})
    edges = {(e["from"], e["to"]): (e["count"], e["allowed"]) for e in view["edges"]}
    assert edges == {("INIT", "RUN"): (3, True), ("RUN", "SAFE"): (0, True), ("RUN", "INIT"): (1, False)}
    assert view["matrix"] == [{"stimulus": "driver.pedal", "state": "RUN", "count": 2}]
    assert set(view["groups"]) == {"edge", "stimulus"} and view["total"] == 4


def test_vehicle_features_fill_the_graph_and_every_stimulus_and_state_has_a_cell():
    features = feature_counts({"features": {"vsm:INIT>RUN": {"count": 2}, "stim:driver.estop@RUN": {"count": 1},
                                            "stim:env.grade@NONE": {"count": 1}, "react:x>RUN:1s": {"count": 1}}})
    view = coverage_view(features, [("INIT", "RUN")], {"0": "INIT", "1": "RUN", "2": "LIMP"},
                         ["driver.estop", "plant.stall"])
    assert [(e["from"], e["to"], e["count"]) for e in view["edges"]] == [("INIT", "RUN", 2)]
    assert view["stimuli"] == ["driver.estop", "env.grade", "plant.stall"]
    assert view["states"] == ["INIT", "RUN", "LIMP"]
    assert view["matrix"] == [{"stimulus": "driver.estop", "state": "RUN", "count": 1}]


def test_series_keep_changes_only_and_thinning_keeps_recorded_points():
    collector = Collector()
    for t in range(0, 100_000, 10):
        collector.feed(Frame(t, "can0", 1, b"", ""), {"A.Mode": float(t // 1000), "A.Noise": float(t % 7)})
    collector.feed(Event(100_000, "truth", "plant", {"speed_mps": 2.0, "note": "text"}), None)
    assert len(collector.signals["A.Mode"]) == 100 and collector.truth == {"speed_mps": [(100_000, 2.0)]}
    noise = collector.signals["A.Noise"]
    thinned = thin(noise, 200)
    assert len(thinned) <= 200 and set(thinned) <= set(noise) and thinned == sorted(thinned)
    collector.prune(50_500)
    assert collector.signals["A.Mode"][0] == (50_000, 50.0) and collector.signals["A.Mode"][1] == (51_000, 51.0)


def test_the_vehicle_mode_is_the_state_signal():
    names = ["Brake_Status.BrakeMode", "Vehicle_State.FaultMask", "Vehicle_State.Mode"]
    assert state_signal(names) == "Vehicle_State.Mode" and state_signal(["Ctl.Duty", "Ctl.State"]) == "Ctl.State"


def test_pages_campaign_and_findings_are_served(campaign, serve):
    folder, run_id = campaign
    made = serve(folder)
    assert made.server_address[0] == "127.0.0.1"
    status, page = call(made, "/")
    assert status == 200 and b"Exploration console" in page
    data = call(made, "/api/campaign")[1]
    assert (data["findings"], data["corpus"], len(data["history"])) == (1, 1, 2) and data["features"] > 0
    rows = call(made, "/api/findings")[1]
    detail = call(made, f"/api/findings/{rows[0]['key']}")[1]
    assert detail["signature"] == SIGNATURE and detail["command"].startswith("python -m xil run ")
    assert "bus.drop" in detail["scenario"] and detail["run_id"] == run_id
    assert detail["verdicts"][0]["status"] == "fail"


def test_a_stored_run_is_replayed_with_decoded_signals(campaign, serve):
    folder, run_id = campaign
    made = serve(folder)
    assert [row["run_id"] for row in call(made, "/api/runs")[1]] == [run_id]
    run = call(made, f"/api/runs/{run_id}?signal=Ctl.Duty&signal=No.Such")[1]
    view = run["view"]
    assert run["profile"] == "toy" and run["problems"] == [] and run["status"] == "fail"
    assert set(view["signals"]) == {"Ctl.Duty"} and 90.0 in [value for _, value in view["signals"]["Ctl.Duty"]]
    assert [s["action"] for s in view["stimuli"]] == ["driver.pedal", "bus.drop"]
    assert view["state_signal"] == "Ctl.State" and view["states"][-1]["value"] == 1.0
    assert "speed" in view["truth"] and {v["oracle"] for v in view["verdicts"]} >= {"safe_on_loss"}


@pytest.mark.parametrize("path", [
    "/static/../server.py", "/static/%2e%2e/server.py", "/static/..%5cserver.py", "/static//etc/passwd",
    "/static/C:%5cWindows%5cwin.ini", "/server.py", "/api/findings/..", "/api/findings/%2e%2e%2f%2e%2e",
    "/api/runs/..", "/api/runs/.hidden", "/api/runs/a%5c..%5cb", "/api/nothing",
])
def test_a_path_outside_is_refused(campaign, serve, path):
    assert call(serve(campaign[0]), path)[0] == 404


def test_foreign_hosts_and_foreign_posts_are_refused(campaign, serve):
    made = serve(campaign[0])
    assert call(made, "/api/campaign", headers={"Host": "attacker.example"})[0] == 403
    assert call(made, "/api/live/start", {"world": "toy"})[0] == 403
    assert call(serve(campaign[0], live=False), "/api/live/start", {"world": "toy"}, CONSOLE)[0] == 403
    assert call(made, "/api/live/start", {"world": "../toy"}, CONSOLE)[0] == 409


def test_events_are_sent_until_the_page_leaves(campaign, serve):
    made = serve(campaign[0])
    connection = http.client.HTTPConnection("127.0.0.1", made.server_address[1], timeout=10)
    connection.request("GET", "/api/events")
    reply = connection.getresponse()
    line = reply.fp.readline()
    connection.close()
    assert reply.getheader("Content-Type") == "text/event-stream" and line.startswith(b"data: {")


def wait_for(condition, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := condition():
            return value
        time.sleep(0.05)
    raise AssertionError("not reached in time")


def test_a_live_world_runs_at_wall_pace_and_takes_stimuli():
    session = LiveSession(manifest_from_dict(toy_manifest()))
    try:
        wait_for(lambda: session.state == "running")
        started = time.monotonic()
        assert session.apply("driver.pedal", {"pct": 80}) == ""
        assert session.apply("no.such", {}) and session.apply("driver.pedal", {})
        duty = wait_for(lambda: 80.0 in [v for _, v in session.snapshot(["Ctl.Duty"])["view"]["signals"].get("Ctl.Duty", [])])
        end_us = session.snapshot([])["view"]["end_us"]
        assert duty and end_us / 1e6 <= time.monotonic() - started + 1.0
    finally:
        session.stop()
    snapshot = session.snapshot([])
    assert snapshot["state"] == "stopped" and {v["oracle"] for v in snapshot["view"]["verdicts"]} >= {"safe_on_loss"}
    assert session.apply("driver.pedal", {"pct": 1}) == "the world is stopped"


def test_the_live_page_starts_and_stops_a_world(campaign, serve):
    made = serve(campaign[0])
    assert call(made, "/api/live")[1]["state"] == "off"
    assert call(made, "/api/live/start", {"world": "toy"}, CONSOLE)[0] == 200
    live = wait_for(lambda: (data := call(made, "/api/live")[1])["state"] == "running" and data)
    assert "driver.pedal" in live["actions"]
    body = {"action": "driver.pedal", "args": {"pct": 10}}
    assert call(made, "/api/live/stimulus", body, CONSOLE) == (200, {"error": ""})
    assert call(made, "/api/live/stop", {}, CONSOLE)[0] == 200
    assert call(made, "/api/live")[1]["state"] == "stopped"


def test_the_pages_name_no_outside_address():
    for path in server.STATIC.iterdir():
        text = path.read_text(encoding="utf-8").replace("http://www.w3.org/2000/svg", "")
        assert not re.search(r"(https?:)?//[\w-]+\.\w", text), path.name
        assert not re.search(r"style(=|: )[\"'`]", text), f"{path.name}: the content security policy blocks inline styles"


class Broker:
    def __init__(self):
        self.sent = []

    def publish(self, topic, payload, qos, retain):
        self.sent.append((topic, json.loads(payload), retain))


def test_telemetry_carries_the_world_in_the_topic_and_repeats_no_finding(campaign):
    broker = Broker()
    publisher = mqtt.Publisher(StateDir(campaign[0]), broker)
    assert publisher.publish_once() == 3 and publisher.publish_once() == 2
    topics = [t for t, _, _ in broker.sent[:3]]
    assert topics == ["taktflow/xil/toy/status", "taktflow/xil/toy/coverage", "taktflow/xil/toy/finding"]
    status, coverage, finding = (payload for _, payload, _ in broker.sent[:3])
    assert [retain for _, _, retain in broker.sent[:3]] == [True, False, False]
    assert status["runs"] == 12 and status["fail"] == 1 and status["workers"] == 1
    assert coverage["features"] > 0 and finding["signature"] == SIGNATURE and finding["requirement"] == "TOY-1"
    assert mqtt.topic("a/b+#", "status") == "taktflow/xil/a_b__/status"


def test_without_paho_the_publisher_says_so(campaign, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "paho.mqtt", None)
    monkeypatch.setitem(sys.modules, "paho", None)
    assert mqtt.main(["--state", str(campaign[0]), "--once"]) == 2
    assert "paho-mqtt is not installed" in capsys.readouterr().err


def test_a_finding_is_sent_again_after_a_while_so_a_restarted_reader_gets_it(campaign):
    now = [1000.0]
    publisher = mqtt.Publisher(StateDir(campaign[0]), Broker(), clock=lambda: now[0])
    assert publisher.publish_once() == 3 and publisher.publish_once() == 2
    now[0] += mqtt.RESEND_S
    assert publisher.publish_once() == 3


@pytest.mark.parametrize("state, age, shown", [("running", 1.0, "running"), ("running", 60.0, "stale"),
                                              ("stopping", 60.0, "stale"), ("stopped", 60.0, "stopped")])
def test_only_a_campaign_that_should_be_writing_goes_stale(state, age, shown):
    assert mqtt._status({"state": state}, age, 0.0)["state"] == shown


class Client:
    """Stands for a paho client; `answer` is what happens to the connection once the loop runs."""

    answer = "accept"

    def __init__(self, *args):
        self.sent, self.connected = [], 0
        Client.last = self

    def username_pw_set(self, user, password):
        self.login = (user, password)

    def connect(self, host, port, keepalive):
        if self.answer == "unreachable":
            raise ConnectionRefusedError("refused")

    def reconnect_delay_set(self, min_delay, max_delay):
        pass

    def loop_start(self):
        if self.answer == "accept":
            self.on_connect(self, None, {}, 0)
        elif self.answer == "wrong password":
            for _ in range(3):
                self.on_connect(self, None, {}, 5)
                self.on_disconnect(self, None, 5)

    def publish(self, topic, payload, qos, retain):
        self.sent.append(topic)
        return types.SimpleNamespace(wait_for_publish=lambda timeout: None, is_published=lambda: True)

    def disconnect(self):
        self.on_disconnect(self, None, 0)

    def loop_stop(self):
        pass


@pytest.fixture()
def paho(monkeypatch):
    module = types.ModuleType("paho.mqtt.client")
    module.Client = Client
    package, parent = types.ModuleType("paho.mqtt"), types.ModuleType("paho")
    package.client, parent.mqtt = module, package
    for name, made in (("paho", parent), ("paho.mqtt", package), ("paho.mqtt.client", module)):
        monkeypatch.setitem(sys.modules, name, made)
    monkeypatch.setattr(mqtt, "CONNECT_S", 0.1)
    monkeypatch.delenv("XIL_MQTT_PASSWORD", raising=False)
    Client.answer = "accept"
    return Client


def publish_once(state, *more):
    return mqtt.main(["--state", str(state), "--once", *more])


def test_publishing_once_succeeds_when_the_broker_takes_the_messages(campaign, paho):
    assert publish_once(campaign[0]) == 0
    assert paho.last.sent[0] == "taktflow/xil/toy/status" and len(paho.last.sent) == 3


def test_ending_is_not_reported_as_a_lost_or_refused_connection(campaign, paho, capsys):
    assert publish_once(campaign[0]) == 0
    assert capsys.readouterr().err == ""


def test_a_wrong_password_is_said_once_and_nothing_counts_as_published(campaign, paho, monkeypatch, capsys):
    paho.answer = "wrong password"
    monkeypatch.setenv("XIL_MQTT_PASSWORD", "wrong")
    assert publish_once(campaign[0], "--username", "xil") == 1
    err = capsys.readouterr().err
    assert err.count("refuses the connection") == 1 and "XIL_MQTT_PASSWORD" in err and "wrong" not in err
    assert paho.last.sent == []


def test_a_missing_password_is_said_before_connecting(campaign, paho, capsys):
    assert publish_once(campaign[0], "--username", "xil") == 1
    assert "XIL_MQTT_PASSWORD" in capsys.readouterr().err


def test_an_unreachable_broker_is_said_with_the_reason(campaign, paho, capsys):
    paho.answer = "unreachable"
    assert publish_once(campaign[0]) == 1
    err = capsys.readouterr().err
    assert "cannot connect to the broker: refused" in err and "nothing is published" in err


def test_a_folder_without_a_campaign_is_said(tmp_path, paho, capsys):
    assert publish_once(tmp_path) == 1
    assert "no status.json" in capsys.readouterr().err


# ---- review findings C1 to C3 ----

HOSTILE = ["/static/%5C%5Cattacker.invalid%5Cshare%5Cx.js", "/static///attacker.invalid/share/x.js",
           "/static/%5C%5C%3F%5CUNC%5Cattacker.invalid%5Cs%5Cx.js", "/static/%5C%5C.%5CPhysicalDrive0.js",
           "/static/Q:attacker.js", "/static/app.js::$DATA", "/static/app.js:attacker", "/static/CON.js",
           "/static/app.js.", "/static/app.js%20", "/static/APP.JS", "/static/NUL", "/static/attacker%00.js",
           "/api/runs/CON", "/api/runs/NUL", "/api/runs/COM1.x", "/api/findings/CON", "/api/findings/NUL",
           "/api/runs/Q:attacker", "/api/findings/abc::$DATA"]
_TOKENS = ("attacker", "physicaldrive", "::$data", ":attacker", os.sep + "con", "/con", os.sep + "nul", "/nul", "com1",
           "app.js.", "app.js ", "app.js:")


@pytest.fixture()
def file_calls(monkeypatch):
    """Every path a file call is given; a hostile one is refused before the call, so nothing leaves this host."""
    seen = []

    def spy(real):
        def call_it(path, *args, **kwargs):
            if isinstance(path, (str, bytes, os.PathLike)):
                text = os.fsdecode(path)
                seen.append(text)
                if any(token in text.lower() for token in _TOKENS) or text.lower().endswith("app.js"):
                    if not text.endswith(os.path.join("static", "app.js")):
                        raise OSError(f"intercepted {text!r}")
            return real(path, *args, **kwargs)

        return call_it

    def start():
        for module, names in ((os, "stat lstat open listdir scandir"), (os.path, "realpath isfile isdir exists"),
                              (io, "open"), (builtins, "open")):
            for name in names.split():
                monkeypatch.setattr(module, name, spy(getattr(module, name)))
        return seen

    return start


@pytest.mark.parametrize("path", HOSTILE)
def test_no_request_makes_a_file_call_outside_the_two_folders(campaign, serve, file_calls, path):
    made = serve(campaign[0])
    seen = file_calls()
    status = call(made, path)[0]
    roots = [os.path.normcase(str(root)) for root in (server.STATIC, campaign[0])]
    outside = [text for text in seen
               if not any(os.path.normcase(text) == root or os.path.normcase(text).startswith(root + os.sep)
                          for root in roots)]
    hostile = [text for text in seen if any(token in text.lower() for token in _TOKENS)]
    assert (status, outside, hostile) == (404, [], [])


def many_runs(folder: Path, count: int) -> None:
    """Passing runs without a stream, all newer than the run of the finding."""
    store = RunStore(folder / "store")
    record = json.loads(next((folder / "store" / "runs").glob("*/run.json")).read_text(encoding="utf-8"))
    record["result"] = {**record["result"], "status": "pass", "verdicts": []}
    for number in range(count):
        store.save({**record, "times": {**record["times"], "started": record["times"]["started"] + number + 1}}, None)


@pytest.fixture(scope="module")
def crowded(tmp_path_factory):
    folder = tmp_path_factory.mktemp("crowded")
    run_id = write_state(folder)
    many_runs(folder, 601)
    return folder, run_id


def test_a_finding_keeps_its_replay_link_however_many_runs_exist(crowded, serve):
    folder, run_id = crowded
    made = serve(folder)
    key = call(made, "/api/findings")[1][0]["key"]
    detail = call(made, f"/api/findings/{key}")[1]
    assert detail["run_id"] == run_id and detail["verdicts"][0]["status"] == "fail"


def test_the_run_list_filters_by_status_and_pages(crowded, serve):
    folder, run_id = crowded
    made = serve(folder)
    assert [row["run_id"] for row in call(made, "/api/runs?status=fail")[1]] == [run_id]
    assert [row["run_id"] for row in call(made, "/api/runs?kept=1")[1]] == [run_id]
    first, second = call(made, "/api/runs")[1], call(made, "/api/runs?offset=500")[1]
    assert (len(first), len(second)) == (500, 102) and second[-1]["run_id"] == run_id
    assert not {row["run_id"] for row in first} & {row["run_id"] for row in second}
    assert len(call(made, "/api/runs?limit=10&offset=600&status=")[1]) == 2
    assert len(call(made, "/api/runs?limit=x&offset=-3")[1]) == 500


def test_without_the_index_the_folders_are_searched(tmp_path, serve):
    run_id = write_state(tmp_path)
    many_runs(tmp_path, 3)
    (tmp_path / "store" / "index.sqlite").write_bytes(b"not a database")
    made = serve(tmp_path)
    key = call(made, "/api/findings")[1][0]["key"]
    assert call(made, f"/api/findings/{key}")[1]["run_id"] == run_id
    assert [row["run_id"] for row in call(made, "/api/runs?status=fail")[1]] == [run_id]
    assert len(call(made, "/api/runs?offset=2")[1]) == 2


def test_a_campaign_that_died_is_said_with_its_reason(tmp_path, serve):
    (tmp_path / "status.json").write_text('{"state": "failed", "error": "20 engine failures"}', encoding="utf-8")
    assert call(serve(tmp_path), "/api/campaign")[1]["status"]["error"] == "20 engine failures"
    broker = Broker()
    mqtt.Publisher(StateDir(tmp_path), broker).publish_once()
    sent = broker.sent[0][1]
    assert (sent["state"], sent["error"]) == ("failed", "20 engine failures")
    assert "error" not in mqtt._status({"state": "running", "error": ""}, 1.0, 0.0)
    for name in ("campaign.js", "app.js"):
        assert "failed" in (server.STATIC / name).read_text(encoding="utf-8")


def test_a_late_page_does_not_read_the_runs_before_it(crowded, serve, monkeypatch):
    """Reading run.json of 9000 earlier runs took more than a minute with 10 000 stored."""
    made = serve(crowded[0])
    read, row = [], Runs._row
    monkeypatch.setattr(Runs, "_row", staticmethod(lambda folder: read.append(folder) or row(folder)))
    assert len(call(made, "/api/runs?offset=590&limit=5")[1]) == 5 and len(read) == 5
