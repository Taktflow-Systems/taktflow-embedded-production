"""The routing and E2E tables in cfg/ must be what the generator writes, with no second copy."""

import os
import re
from pathlib import Path

import pytest

from arxmlgen.config import load_config
from arxmlgen.engine import TemplateEngine
from arxmlgen.generators.canif_cfg import CanIfCfgGenerator
from arxmlgen.generators.e2e_cfg import E2ECfgGenerator
from arxmlgen.generators.pdur_cfg import PduRCfgGenerator
from arxmlgen.reader import ArxmlReader

ROOT = Path(__file__).resolve().parents[3]
TABLES = {"CanIf": CanIfCfgGenerator, "PduR": PduRCfgGenerator, "E2E": E2ECfgGenerator}


@pytest.fixture(scope="module")
def project():
    previous = os.getcwd()
    os.chdir(ROOT)
    try:
        config = load_config("project.yaml")
        model = ArxmlReader(config).read()
    finally:
        os.chdir(previous)
    return config, model


@pytest.mark.parametrize("ecu", ["bcm", "icu"])
@pytest.mark.parametrize("table", sorted(TABLES))
def test_committed_table_is_the_generated_one(project, ecu, table):
    config, model = project
    rendered = TABLES[table]().render(model.ecus[ecu], config.generators.get(table.lower()), TemplateEngine(config))
    path = ROOT / "firmware" / "ecu" / ecu / "cfg" / f"{table}_Cfg_{ecu.capitalize()}.c"
    assert list(rendered.values())[0].splitlines() == path.read_text(encoding="utf-8").splitlines()


def test_no_unused_copy_of_generated_files():
    assert sorted(str(p.relative_to(ROOT)) for p in ROOT.glob("firmware/ecu/*/cfg/generated_unused/*")) == []


def test_no_misra_suppression_for_unused_copies():
    assert "generated_unused" not in (ROOT / "tools" / "misra" / "suppressions.txt").read_text(encoding="utf-8")


def test_every_checked_rx_message_has_e2e_window_sizes():
    """A window of 0 errors makes the state machine drop every second good frame, also of event messages (TSR-022)."""
    row = re.compile(r"_COM_RX_\w+,\s*\d+u,\s*\d+u,\s*TRUE ?,\s*\d+u,\s*\d+u,\s*\w+,\s*(\d+)u,\s*(\d+)u,")
    bad = []
    for path in sorted((Path(__file__).resolve().parents[3] / "firmware" / "ecu").glob("*/cfg/Com_Cfg_*.c")):
        bad += [f"{path.name}: {line.strip()[:40]}" for line in path.read_text().splitlines()
                if (found := row.search(line)) and "0" in found.groups()]
    assert not bad


def test_a_lost_heartbeat_is_not_written_over_the_fault_bits_of_its_sender():
    """SD-09: bit 0 of FaultStatus is a steering fault, a lost message is another thing."""
    header = (ROOT / "firmware/ecu/cvc/include/Cvc_Cfg.h").read_text(encoding="utf-8")
    config = (ROOT / "firmware/ecu/cvc/cfg/Com_Cfg_Cvc.c").read_text(encoding="utf-8")

    def number(name):
        return re.search(rf"#define {name}\s+(\d+)u", header).group(1)

    for zone in ("FZC", "RZC"):
        row = re.search(rf"\{{ CVC_COM_RX_{zone}_HEARTBEAT,.*?(\w+) \}}", config).group(1)
        assert row.rstrip("u") == number(f"CVC_SIG_{zone}_COMM_STATUS")
        assert row.rstrip("u") != number(f"CVC_SIG_{zone}_HEARTBEAT_FAULT_STATUS")
