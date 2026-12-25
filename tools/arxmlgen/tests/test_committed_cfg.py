"""The routing and E2E tables in cfg/ must be what the generator writes, with no second copy."""

import os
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
