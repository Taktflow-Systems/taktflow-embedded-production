"""Contract between the connector and the self-hosted cloud stack (docker/cloud-local)."""

import re
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
COMPOSE = REPO / "docker" / "docker-compose.cloud-local.yml"
TELEGRAF = REPO / "docker" / "cloud-local" / "telegraf.conf"
ACL = REPO / "docker" / "cloud-local" / "mosquitto.acl"
SETUP = REPO / "scripts" / "cloud-local-setup.sh"
BRIDGE = REPO / "gateway" / "cloud_connector" / "bridge.py"
EDGE_ACL = REPO / "gateway" / "mosquitto" / "acl"
XIL_DASHBOARD = REPO / "docker" / "cloud-local" / "grafana" / "dashboards" / "09-exploration.json"
XIL_FILTER = "taktflow/xil/#"

sys.path.insert(0, str(REPO))
from xil.monitor import mqtt as xil_mqtt  # noqa: E402 - the publisher is the source of the topic names


def _compose_default(var: str) -> str:
    match = re.search(r"\$\{" + var + r":-([^}]*)\}", COMPOSE.read_text(encoding="utf-8"))
    assert match, f"{var} default not found in {COMPOSE.name}"
    return match.group(1)


def _covered(topic: str, mqtt_filter: str) -> bool:
    """True when every topic matching `topic` (may hold + wildcards) also matches `mqtt_filter`."""
    t, f = topic.split("/"), mqtt_filter.split("/")
    for i, part in enumerate(f):
        if part == "#":
            return True
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(t) == len(f)


def _telegraf_topics() -> list[str]:
    conf = tomllib.loads(TELEGRAF.read_text(encoding="utf-8"))
    return [t for plugin in conf["inputs"]["mqtt_consumer"] for t in plugin["topics"]]


def _cloud_root(topic: str) -> str:
    return topic.split("/")[0]


@pytest.mark.parametrize("topic", _telegraf_topics())
def test_every_ingested_topic_is_forwarded(topic):
    forwarded = _compose_default("CLOUD_FORWARD_TOPICS").split(",")
    if topic == "taktflow/can/+/+":
        # Signals are forwarded per CAN message; at least one message must be.
        assert any(f.startswith("taktflow/can/") for f in forwarded)
        return
    if _covered(topic, XIL_FILTER):
        # The campaign publishes to the cloud broker itself (mutual TLS), so the connector does not carry it.
        assert topic.startswith("taktflow/xil/") and f"topic write {XIL_FILTER}" in _acl_block(ACL, "taktflow-xil")
        return
    assert any(_covered(topic, f) for f in forwarded), f"{topic} is ingested but never forwarded"


def _acl_block(path: Path, user: str) -> list[str]:
    """The permission lines of one user in a mosquitto ACL file."""
    lines, inside = [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("user "):
            inside = line.split() == ["user", user]
        elif inside and line.startswith("topic "):
            lines.append(line.strip())
    return lines


def _xil_inputs() -> list[dict]:
    conf = tomllib.loads(TELEGRAF.read_text(encoding="utf-8"))
    return [p for p in conf["inputs"]["mqtt_consumer"] if str(p.get("name_override", "")).startswith("xil_")]


@pytest.mark.parametrize("kind", xil_mqtt.KINDS)
def test_each_campaign_topic_is_ingested_with_its_world(kind):
    published = xil_mqtt.topic("sil", kind)
    inputs = [p for p in _xil_inputs() if any(_covered(published, f) for f in p["topics"])]
    assert [p["name_override"] for p in inputs] == [f"xil_{kind}"]
    parsing = inputs[0]["topic_parsing"][0]
    assert parsing["topic"] in inputs[0]["topics"] and parsing["tags"].split("/")[2] == "world"


@pytest.mark.parametrize("path, user", [(ACL, "taktflow-xil"), (EDGE_ACL, "xil")], ids=["cloud", "edge"])
def test_the_campaign_identity_may_only_write_its_own_topics(path, user):
    assert _acl_block(path, user) == [f"topic write {XIL_FILTER}"]


def _may_write(path: Path, mqtt_topic: str) -> set[str]:
    users = re.findall(r"^user (\S+)", path.read_text(encoding="utf-8"), re.M)
    return {user for user in users for line in _acl_block(path, user)
            if line.split()[1] in ("write", "readwrite") and _covered(mqtt_topic, line.split()[2])}


@pytest.mark.parametrize("path, users", [(ACL, {"taktflow-xil", "taktflow-sil-001"}), (EDGE_ACL, {"xil", "taktflow"})],
                         ids=["cloud", "edge"])
def test_only_the_campaign_and_the_platform_identity_can_write_campaign_topics(path, users):
    # The platform identity owns taktflow/# and carries the campaign topics through the connector.
    assert _may_write(path, xil_mqtt.topic("sil", "finding")) == users


def test_campaign_inputs_ask_for_acknowledged_delivery():
    assert [p.get("qos") for p in _xil_inputs()] == [1, 1, 1]


def test_exploration_dashboard_reads_only_ingested_measurements_per_world():
    text = XIL_DASHBOARD.read_text(encoding="utf-8")
    used = set(re.findall(r'r\._measurement == \\"(\w+)\\"', text))
    assert used == {p["name_override"] for p in _xil_inputs()}
    for panel in _dashboard(XIL_DASHBOARD)["panels"]:
        assert all("r.world" in target["query"] for target in panel["targets"]), panel["title"]


def test_acl_device_user_matches_device_id():
    users = re.findall(r"^user (\S+)", ACL.read_text(encoding="utf-8"), re.M)
    assert _compose_default("DEVICE_ID") in users


def test_acl_lets_device_write_and_telegraf_read_every_root():
    acl = ACL.read_text(encoding="utf-8")
    for root in {_cloud_root(t) for t in _telegraf_topics()}:
        assert f"topic write {root}/#" in acl
        assert f"topic read {root}/#" in acl


@pytest.mark.parametrize("name", ["root-CA.pem", "device.cert.pem", "device.private.key"])
def test_setup_creates_the_cert_files_the_connector_loads(name):
    assert name in BRIDGE.read_text(encoding="utf-8")
    assert name in SETUP.read_text(encoding="utf-8")


def test_filter_matching_helper():
    assert _covered("taktflow/cloud/status", "taktflow/cloud/status")
    assert _covered("taktflow/can/Motor_Status/x", "taktflow/can/Motor_Status/#")
    assert not _covered("vehicle/alerts", "vehicle/telemetry")


DASHBOARDS = sorted((REPO / "docker" / "cloud-local" / "grafana" / "dashboards").glob("*.json"))
DATASOURCE = REPO / "docker" / "cloud-local" / "grafana" / "provisioning" / "datasources" / "influxdb.yml"
ALERTS = REPO / "docker" / "cloud-local" / "grafana" / "provisioning" / "alerting" / "taktflow-alerts.yaml"
DBC = REPO / "gateway" / "taktflow_vehicle.dbc"


def _dashboard(path):
    import json
    return json.loads(path.read_text(encoding="utf-8"))


def test_dashboards_exist_with_unique_uids():
    uids = [_dashboard(p)["uid"] for p in DASHBOARDS]
    assert len(uids) >= 8 and len(uids) == len(set(uids))


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.name)
def test_dashboard_uses_only_the_provisioned_datasource(path):
    ds_uid = re.search(r"uid:\s*(\S+)", DATASOURCE.read_text(encoding="utf-8")).group(1)
    text = path.read_text(encoding="utf-8")
    for uid in set(re.findall(r'"type": "influxdb",\s*"uid": "([^"]+)"', text)):
        assert uid == ds_uid


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.name)
def test_dashboard_signals_exist_in_the_dbc(path):
    dbc = set(re.findall(r"^\s*SG_ (\w+)", DBC.read_text(encoding="utf-8"), re.M))
    used = set(re.findall(r'r\.signal == \\"(\w+)\\"', path.read_text(encoding="utf-8")))
    assert used <= dbc, sorted(used - dbc)


def test_alert_rules_reference_the_datasource():
    import json
    text = ALERTS.read_text(encoding="utf-8")
    rules = json.loads(text[text.index("{"):])["groups"][0]["rules"]
    assert len(rules) >= 5
    for r in rules:
        assert r["data"][0]["datasourceUid"] == "taktflow-influx"
        assert r["condition"] in {d["refId"] for d in r["data"]}


def test_home_dashboard_file_exists():
    home = re.search(r"GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=/etc/grafana/dashboards/(\S+)", COMPOSE.read_text(encoding="utf-8")).group(1)
    assert (REPO / "docker" / "cloud-local" / "grafana" / "dashboards" / home).is_file()
