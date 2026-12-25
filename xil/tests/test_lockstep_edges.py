# SPDX-License-Identifier: Apache-2.0
"""Executed code edges of the lockstep engine: programs built with -fsanitize-coverage=trace-pc and edge.c."""

import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

from xil.contract import Stimulus
from xil.tests.test_lockstep import ECUS, REPO, STUB, drive, ecu_nodes, frames, node, started

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("gcc"),
                                reason="the lockstep engine needs Linux and gcc")

ENGINE = REPO / "xil" / "engine" / "lockstep"


@pytest.fixture(scope="module")
def programs(tmp_path_factory) -> dict[str, Path]:
    """The stub program of the engine tests, plain and with edges."""
    folder = tmp_path_factory.mktemp("edges")
    (folder / "stub.c").write_text(STUB, encoding="utf-8")
    subprocess.run(["gcc", "-O2", "-Wall", "-c", "-o", str(folder / "edge.o"), str(ENGINE / "edge.c")], check=True)
    for name, extra in (("plain", []), ("edged", ["-fsanitize-coverage=trace-pc", str(folder / "edge.o")])):
        subprocess.run(["gcc", "-O2", "-pthread", "-o", str(folder / name), str(folder / "stub.c"), *extra], check=True)
    return {name: folder / name for name in ("plain", "edged")}


def run(program: Path, send_at: int = 0) -> tuple[list, dict[str, bytes]]:
    """100 ms; with send_at a frame the program answers goes to it, which takes another branch of its code."""
    engine = started([node(program)])
    items = engine.advance((send_at or 50) * 1000)
    if send_at:
        engine.send("can0", 0x200, b"\x01")
    items += engine.advance(100_000)
    maps = engine.edges()
    engine.close()
    return [(f.t_us, f.id, f.data) for f in frames(items)], maps


def test_programs_without_edges_work_as_before(programs):
    engine = started([node(programs["plain"])])
    engine.advance(50_000)
    assert "edges" not in engine.capabilities and engine.edges() == {}
    engine.close()


def test_equal_runs_give_equal_maps_and_the_frames_do_not_change(programs):
    plain, _ = run(programs["plain"])
    first, maps = run(programs["edged"])
    second, again = run(programs["edged"])
    assert first == second == plain and maps == again
    assert set(maps) == {"a"} and len(maps["a"]) == 65536 and any(maps["a"])
    engine = started([node(programs["edged"])])
    assert "edges" in engine.capabilities
    engine.close()


def test_other_behaviour_shows_other_edges(programs):
    from xil.engine.lockstep.edges import features

    quiet, spoken = features(run(programs["edged"])[1]), features(run(programs["edged"], 50)[1])
    assert spoken - quiet and all(name.startswith("edge:a:") for name in quiet)


def test_hit_counts_become_classes():
    from xil.engine.lockstep.edges import features

    counts = bytearray(65536)
    for index, hits in enumerate((1, 2, 3, 4, 7, 8, 16, 32, 127, 255)):
        counts[index] = hits
    assert features({"n": bytes(counts)}) == {f"edge:n:{index}:{low}"
                                              for index, low in enumerate((1, 2, 3, 4, 4, 8, 16, 32, 32, 128))}


def test_the_maps_are_branched_with_the_world(programs):
    whole = run(programs["edged"], 50)[1]
    quiet = run(programs["edged"])[1]
    engine = started([node(programs["edged"])])
    engine.advance(50_000)
    kept = engine.snapshot()
    at_the_snapshot = engine.edges()
    engine.send("can0", 0x200, b"\x01")
    engine.advance(100_000)
    assert engine.edges() == whole
    engine.restore(kept)
    assert engine.edges() == at_the_snapshot
    engine.advance(100_000)
    assert engine.edges() == quiet
    engine.close()


def test_the_edges_of_a_restarted_node_add_to_those_before(programs):
    engine = started([node(programs["edged"])])
    engine.advance(50_000)
    before = engine.edges()["a"]
    engine.apply(Stimulus("node.restart", {"node": "a"}))
    engine.advance(100_000)
    after = engine.edges()["a"]
    engine.close()
    assert all(new >= old for new, old in zip(after, before)) and sum(after) > sum(before)


# ---- the seven ECU programs ----

def edged_ecus() -> Path:
    built = Path(os.environ.get("XIL_EDGES_ECUS") or REPO / "build" / "xil-edges")
    if not all((built / e / f"{e}_posix").is_file() or (built / e).is_file() for e in ECUS):
        pytest.skip("no ECU programs with edges: build them with 'make -C xil/engine/lockstep ecus-edges'")
    return built


def ecu_run(folder: Path, seconds: float) -> tuple[dict[str, bytes], list, float]:
    engine = started(ecu_nodes(), ecus=folder)
    began = time.perf_counter()
    items = drive(engine, seconds)
    wall = time.perf_counter() - began
    maps = engine.edges()
    engine.close()
    return maps, [(f.t_us, f.id, f.src, f.data) for f in frames(items)], wall


def test_the_edge_maps_of_seven_ecus_are_equal_in_equal_runs():
    built = edged_ecus()
    maps, sent, _ = ecu_run(built, 10)
    again, resent, _ = ecu_run(built, 10)
    taken = {name: sum(1 for hits in counts if hits) for name, counts in maps.items()}
    print(f"\nedges of 10 s per node: {taken}")
    assert maps == again and sent == resent
    assert set(maps) == set(ECUS) and all(count > 50 for count in taken.values())


def test_the_cost_of_edges_is_reported():
    built = edged_ecus()
    named = os.environ.get("XIL_ECUS")
    if not named:
        pytest.skip("set XIL_ECUS to the programs without edges to compare with")
    plain = statistics.median(ecu_run(Path(named), 10)[2] for _ in range(3))
    edged = statistics.median(ecu_run(built, 10)[2] for _ in range(3))
    print(f"\n10 s of seven ECUs: {plain:.2f} s without edges, {edged:.2f} s with, {edged / plain:.2f} times as long")
    assert edged < 3 * plain
