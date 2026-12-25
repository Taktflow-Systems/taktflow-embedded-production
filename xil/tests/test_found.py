# SPDX-License-Identifier: Apache-2.0
"""What campaigns found: fixed findings must stay fixed, open ones must be on the list of known findings."""

import os
import sys
from pathlib import Path

import pytest

from xil.contract import Status
from xil.explore.report import known_as, known_findings
from xil.scenario import load
from xil.world import World, load_manifest

PROFILE = Path(__file__).resolve().parents[1] / "profiles" / "zonal_vehicle"
FOUND = PROFILE / "scenarios" / "found"
ECUS = os.environ.get("XIL_ECUS", "")

needs_ecus = pytest.mark.skipif(not (sys.platform.startswith("linux") and ECUS and Path(ECUS, "cvc").is_file()),
                                reason="needs Linux and XIL_ECUS with the seven ECU programs")


def failures(path):
    scenario = load(path)
    with World(load_manifest(PROFILE / "worlds" / "sil.yaml")) as world:
        result = world.run(scenario)
    return scenario, {verdict.signature for verdict in result.verdicts if verdict.status is Status.FAIL}


def is_known(scenario, signature):
    row = {"signature": signature, "actions": sorted(scenario.actions)}
    return known_as(row, known_findings(PROFILE / "known-findings.yaml")) == "yes"


@needs_ecus
@pytest.mark.parametrize("path", sorted(FOUND.glob("*.yaml")), ids=lambda path: path.stem)
def test_a_fixed_finding_shows_nothing_but_known_ones(path):
    _, signatures = failures(path)
    assert signatures <= set(known_findings(PROFILE / "known-findings.yaml"))


@needs_ecus
@pytest.mark.parametrize("path", sorted((FOUND / "open").glob("*.yaml")), ids=lambda path: path.stem)
def test_an_open_finding_still_shows_and_is_known(path):
    """One that passes is solved: move its scenario up and take its row from the list."""
    scenario, signatures = failures(path)
    assert signatures and all(is_known(scenario, signature) for signature in signatures), signatures
