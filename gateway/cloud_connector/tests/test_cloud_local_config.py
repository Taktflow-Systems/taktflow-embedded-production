"""Contract between the connector and the self-hosted cloud stack (docker/cloud-local)."""

import re
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
COMPOSE = REPO / "docker" / "docker-compose.cloud-local.yml"
TELEGRAF = REPO / "docker" / "cloud-local" / "telegraf.conf"
ACL = REPO / "docker" / "cloud-local" / "mosquitto.acl"
SETUP = REPO / "scripts" / "cloud-local-setup.sh"
BRIDGE = REPO / "gateway" / "cloud_connector" / "bridge.py"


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
    assert any(_covered(topic, f) for f in forwarded), f"{topic} is ingested but never forwarded"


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
