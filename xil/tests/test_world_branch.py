# SPDX-License-Identifier: Apache-2.0
"""A kept vehicle world: the seven ECU programs, plant and judges continued from it equal the unbranched run."""

import os
import sys
from pathlib import Path

import pytest

from xil.scenario import from_dict
from xil.world import World, load_manifest

WORLD = Path(__file__).resolve().parents[1] / "profiles" / "zonal_vehicle" / "worlds" / "sil.yaml"
ECUS = os.environ.get("XIL_ECUS", "")

pytestmark = pytest.mark.skipif(not (sys.platform.startswith("linux") and ECUS and Path(ECUS, "cvc").is_file()),
                                reason="needs Linux and XIL_ECUS with the seven ECU programs")

PEDAL = {"at_ms": 6200, "do": "driver.pedal", "with": {"pct": 40}, "for_ms": 1500}
TAILS = [[], [{"at_ms": 7000, "do": "driver.estop", "with": {"active": True}}],
         [{"at_ms": 6600, "do": "node.kill", "with": {"node": "rzc"}}],
         [{"at_ms": 6605, "do": "plant.overcurrent", "with": {"current_ma": 30000}, "for_ms": 500},
          {"at_ms": 7200, "do": "node.restart", "with": {"node": "fzc", "off_ms": 200}}]]


def scenario(tail):
    return from_dict({"schema": "xil.scenario/1", "name": "branch", "duration_ms": 8000, "steps": [PEDAL, *tail]})


@pytest.mark.parametrize("at_ms", [6000, 6500])
def test_a_branched_vehicle_run_equals_the_plain_run(at_ms):
    futures = [scenario(tail) for tail in TAILS]
    with World(load_manifest(WORLD)) as world:
        plain = [world.run(item) for item in futures]
        edged = "edges" in world.engine.capabilities
        kept = world.keep(futures[0], at_ms)
        branched = [world.run_from(kept, item) for item in futures]
        world.discard(kept)
    assert len({result.trace_hash for result in plain}) == len(futures)
    for first, second in zip(plain, branched):
        assert second.trace_hash == first.trace_hash
        assert second.verdicts == first.verdicts and second.status is first.status
        assert second.features == first.features, sorted(second.features ^ first.features)[:20]
    assert any(name.startswith("edge:") for name in plain[0].features) is edged
