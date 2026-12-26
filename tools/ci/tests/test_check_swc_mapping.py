from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

import cantools
import pytest

from tools.arxml.swc_mapping import load_swc_mapping
from tools.ci.check_swc_mapping import (
    InventoryError,
    build_inventory,
    compare_parity_snapshots,
    render_inventory,
)


ROOT = Path(__file__).resolve().parents[3]
CHECKER = ROOT / "tools" / "ci" / "check_swc_mapping.py"
DBC = ROOT / "gateway" / "taktflow_vehicle.dbc"
SWC_MODEL = ROOT / "arxml_v2" / "swc_model.json"
ARXML = ROOT / "arxml" / "TaktflowSystem.arxml"
MAPPING = ROOT / "model" / "ecu_sidecar.yaml"
STRICT_GOLDEN = (
    ROOT
    / "tools"
    / "arxml"
    / "test"
    / "golden"
    / "swc_mapping"
    / "strict_parity.json"
)


def test_inventory_is_repeatable_and_path_scrubbed():
    first = render_inventory(build_inventory(DBC, SWC_MODEL, ARXML))
    second = render_inventory(build_inventory(DBC, SWC_MODEL, ARXML))

    assert first == second
    raw = first.decode("utf-8")
    inventory = json.loads(raw)
    assert list(inventory["ecus"]) == ["BCM", "CVC", "FZC", "ICU", "RZC", "SC", "TCU"]
    assert inventory["summary"] == {
        "arxml_events": 73,
        "arxml_ports": 865,
        "arxml_runnables": 73,
        "arxml_swcs": 49,
        "arxml_interfaces": 187,
        "dbc_required_routes": 399,
        "dbc_provided_routes": 178,
        "extracted_functions": 142,
        "extracted_swcs": 49,
    }
    assert inventory["ecus"]["SC"]["unmapped_counts"] == {
        "provided": 8,
        "required": 67,
    }
    assert inventory["ecus"]["ICU"]["unmapped_counts"] == {
        "provided": 5,
        "required": 101,
    }
    assert inventory["ecus"]["TCU"]["unmapped_counts"] == {
        "provided": 5,
        "required": 3,
    }
    assert str(ROOT) not in raw
    assert "\\\\" not in raw


def test_inventory_fails_on_unmapped_baseline_drift(tmp_path):
    tree = ET.parse(ARXML)
    root = tree.getroot()
    namespace = root.tag.split("}", 1)[0].removeprefix("{")
    ns = {"a": namespace}
    icu = next(
        swc
        for swc in root.findall(".//a:APPLICATION-SW-COMPONENT-TYPE", ns)
        if (swc.findtext("a:SHORT-NAME", namespaces=ns) or "").startswith("ICU_")
        and swc.find("a:PORTS/a:R-PORT-PROTOTYPE", ns) is not None
    )
    ports = icu.find("a:PORTS", ns)
    assert ports is not None
    required = ports.find("a:R-PORT-PROTOTYPE", ns)
    assert required is not None
    ports.remove(required)
    mutated = tmp_path / "mutated.arxml"
    tree.write(mutated, encoding="utf-8", xml_declaration=True)

    with pytest.raises(InventoryError) as failure:
        build_inventory(DBC, SWC_MODEL, mutated)

    assert str(failure.value) == (
        "legacy inventory drift: ICU unmapped required routes: expected 101, actual 102"
    )


def test_mapping_parity_reports_four_exact_differences_deterministically():
    legacy = {
        "swcs": {"cvc/Swc_Pedal": "CVC_Swc_Pedal"},
        "ports": {
            "cvc/Swc_Pedal/provided/Torque_Request/PedalPosition": "PP_PedalPosition"
        },
        "interfaces": {
            "cvc/Swc_Pedal/provided/Torque_Request/PedalPosition": "SRI_PedalPosition"
        },
        "runnables": {
            "cvc/Swc_Pedal/Swc_Pedal_Init": "Swc_Pedal_Init"
        },
        "events": {
            "cvc/Swc_Pedal/Swc_Pedal_Init": {
                "name": "IE_Swc_Pedal_Init",
                "type": "init",
            }
        },
    }
    explicit = {
        "swcs": {"cvc/Swc_Pedal": "CVC_Swc_Pedal"},
        "ports": {
            "cvc/Swc_Pedal/provided/Torque_Request/PedalPosition": "PP_Changed"
        },
        "interfaces": {
            "cvc/Swc_Pedal/provided/Torque_Request/PedalPosition": "SRI_Changed"
        },
        "runnables": {},
        "events": {
            "cvc/Swc_Pedal/Swc_Pedal_Init": {
                "name": "TE_Swc_Pedal_Init_10ms",
                "period_seconds": "0.01",
                "type": "timing",
            }
        },
    }

    first = compare_parity_snapshots(legacy, explicit)
    second = compare_parity_snapshots(legacy, explicit)

    assert first == second == (
        {
            "category": "event",
            "object": "cvc/Swc_Pedal/Swc_Pedal_Init",
            "legacy": {"name": "IE_Swc_Pedal_Init", "type": "init"},
            "explicit": {
                "name": "TE_Swc_Pedal_Init_10ms",
                "period_seconds": "0.01",
                "type": "timing",
            },
        },
        {
            "category": "interface",
            "object": "cvc/Swc_Pedal/provided/Torque_Request/PedalPosition",
            "legacy": "SRI_PedalPosition",
            "explicit": "SRI_Changed",
        },
        {
            "category": "port",
            "object": "cvc/Swc_Pedal/provided/Torque_Request/PedalPosition",
            "legacy": "PP_PedalPosition",
            "explicit": "PP_Changed",
        },
        {
            "category": "runnable",
            "object": "cvc/Swc_Pedal/Swc_Pedal_Init",
            "legacy": "Swc_Pedal_Init",
            "explicit": None,
        },
    )


def run_strict_checker(output: Path, check: bool = False):
    command = [
        sys.executable,
        str(CHECKER),
        str(DBC),
        str(SWC_MODEL),
        str(MAPPING),
        str(ARXML),
        "--mode",
        "strict",
    ]
    command.extend(["--check"] if check else ["--output", str(output)])
    return subprocess.run(
        command, cwd=ROOT, text=True, capture_output=True, check=False
    )


def test_project_strict_report_is_repeatable(tmp_path: Path):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"

    first_result = run_strict_checker(first)
    second_result = run_strict_checker(second)
    assert first_result.returncode == second_result.returncode == 0
    assert first.read_bytes() == second.read_bytes() == STRICT_GOLDEN.read_bytes()
    report = json.loads(first.read_text(encoding="utf-8"))
    assert report["mode"] == "strict"
    assert report["summary"]["differences"] == 0


def test_project_strict_report_is_exact_repeatable_and_path_scrubbed(tmp_path: Path):
    first = tmp_path / "first" / "strict.json"
    second = tmp_path / "second" / "strict.json"

    first_result = run_strict_checker(first)
    second_result = run_strict_checker(second)

    assert first_result.returncode == 0, first_result.stderr
    assert second_result.returncode == 0, second_result.stderr
    assert first.read_bytes() == second.read_bytes()
    report = json.loads(first.read_text(encoding="utf-8"))
    assert report["summary"] == {
        "differences": 0,
        "events": 73,
        "interfaces": 187,
        "mapped_signal_identities": 388,
        "ports": 865,
        "runnables": 73,
        "swcs": 49,
        "unmapped_runnables": 69,
        "unmapped_signals": 189,
    }
    raw = first.read_text(encoding="utf-8")
    assert str(ROOT) not in raw
    assert "\\\\" not in raw


def test_project_mapping_has_exact_coverage_and_reviewed_shared_writers():
    mapping = load_swc_mapping(MAPPING)
    database = cantools.database.load_file(str(DBC))
    attributes = {
        (message.name, signal.name): {
            name: value.value if hasattr(value, "value") else value
            for name, value in (
                getattr(getattr(signal, "dbc", None), "attributes", {}) or {}
            ).items()
        }
        for message in database.messages
        for signal in message.signals
    }

    assert len(mapping.ecus) == 7
    assert sum(len(ecu.swcs) for ecu in mapping.ecus) == 49
    assert sum(len(swc.ports) for ecu in mapping.ecus for swc in ecu.swcs) == 865
    assert sum(len(swc.runnables) for ecu in mapping.ecus for swc in ecu.swcs) == 73
    assert sum(len(ecu.unmapped_signals) for ecu in mapping.ecus) == 189
    assert sum(len(ecu.unmapped_runnables) for ecu in mapping.ecus) == 69
    assert not any(ecu.unmapped_signal_sets for ecu in mapping.ecus)

    shared_provided = 0
    for ecu in mapping.ecus:
        bindings = defaultdict(list)
        for swc in ecu.swcs:
            for port in swc.ports:
                bindings[(port.direction, port.identity)].append((swc.name, port))
        for (direction, identity), rows in bindings.items():
            if direction != "provided" or len(rows) < 2:
                continue
            shared_provided += 1
            candidates = [swc for swc, _ in rows]
            domain = [
                swc
                for swc in candidates
                if not any(
                    token in swc.lower() for token in ("com", "canmonitor", "main")
                )
            ]
            signal_attributes = attributes[(identity.message, identity.signal)]
            owner = signal_attributes.get("Owner")
            produced_by = signal_attributes.get("ProducedBy")
            if len(domain) == 1:
                expected = domain[0]
            elif owner in candidates:
                expected = owner
            elif produced_by in candidates:
                expected = produced_by
            else:
                com = [
                    swc
                    for swc in candidates
                    if "com" in swc.lower() and "canmonitor" not in swc.lower()
                ]
                observers = [
                    swc for swc in candidates if "canmonitor" in swc.lower()
                ]
                assert len(com) == 1
                assert len(com) + len(observers) == len(candidates)
                expected = com[0]
            actual = [swc for swc, port in rows if port.write_owner is True]
            assert actual == [expected]
            assert all(port.sharing_group for _, port in rows)

    assert shared_provided == 148


def test_strict_validation_failure_does_not_replace_parity_report(tmp_path: Path):
    invalid = tmp_path / "invalid.yaml"
    text = MAPPING.read_text(encoding="utf-8")
    invalid.write_text(
        text.replace(
            "signal: Body_Control_Cmd_DoorLockCmd", "signal: UnknownSignal", 1
        ),
        encoding="utf-8",
    )
    report = tmp_path / "strict.json"
    report.write_bytes(b"existing-parity\n")

    command = [sys.executable, str(CHECKER), str(DBC), str(SWC_MODEL),
               str(invalid), str(ARXML), "--mode", "strict", "--output", str(report)]
    result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=False)

    assert result.returncode == 1
    assert "SWCMAP008" in result.stderr
    assert report.read_bytes() == b"existing-parity\n"
