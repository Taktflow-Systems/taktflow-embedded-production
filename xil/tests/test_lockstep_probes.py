# SPDX-License-Identifier: Apache-2.0
"""Probes of the lockstep engine: read and write values of a running program by symbol name."""

import pytest

from xil.contract import Probe, Stimulus
from xil.tests.test_lockstep import (compile_stub, ecu_world, frames, node, pytestmark, run,  # noqa: F401
                                     started)


@pytest.fixture(scope="module")
def stub(tmp_path_factory):
    return compile_stub(tmp_path_factory.mktemp("stub"))


def test_static_values_are_read_without_a_frame(stub):
    engine = started([node(stub)], [Probe("a", "table", "u16", 4), Probe("a", "fixed")])
    run(engine, 15)
    assert engine.probe("a.table") == (1.0, 2.0, 3.0, 4.0)
    assert engine.probe("a.fixed") == (3.0,)
    with pytest.raises(KeyError, match="a.knob"):
        engine.probe("a.knob")
    engine.close()


def test_poke_writes_a_value_and_one_element(stub):
    engine = started([node(stub)], [Probe("a", "table", "u16", 4)])
    run(engine, 15)
    engine.apply(Stimulus("probe.poke", {"node": "a", "symbol": "knob", "value": 200}))
    engine.apply(Stimulus("probe.poke", {"node": "a", "symbol": "table", "index": 1, "value": 9}))
    got = frames(run(engine, 25), 0x100)
    assert (got[0].data[2], got[0].data[7]) == (200, 9)
    assert engine.probe("a.table") == (1.0, 9.0, 3.0, 4.0)
    engine.close()


@pytest.mark.parametrize("probe, pattern", [
    (Probe("a", "no_such_value"), "no_such_value"),
    (Probe("a", "table", "u16", 5), "table.*8 bytes"),
    (Probe("a", "table", "u64"), "u64"),
    (Probe("zz", "knob"), "zz"),
])
def test_a_wrong_probe_is_refused_before_the_run_starts(stub, probe, pattern):
    from xil.engine.lockstep import LockstepEngine

    engine = LockstepEngine()
    with pytest.raises(ValueError, match=pattern):
        engine.start([node(stub)], [probe], 1)
    assert engine.pids == {}
    engine.close()


@pytest.mark.parametrize("args, pattern", [
    ({"node": "a", "symbol": "nothing", "value": 1}, "nothing"),
    ({"node": "a", "symbol": "fixed", "value": 1}, "fixed.*read only"),
    ({"node": "a", "symbol": "knob", "value": 256}, "'value'"),
    ({"node": "a", "symbol": "table", "value": 1}, "table"),
    ({"node": "a", "symbol": "knob", "index": 1, "value": 1}, "'index'"),
])
def test_a_wrong_poke_is_named(stub, args, pattern):
    engine = started([node(stub)])
    with pytest.raises(ValueError, match=pattern):
        engine.apply(Stimulus("probe.poke", args))
    engine.close()


def test_the_values_of_three_ecus_are_read_in_a_running_world():
    probes = [Probe("rzc", "pwm_duty", "u16", 8), Probe("cvc", "current_state"), Probe("sc", "gio_pin_state", "u8", 16)]
    engine, _ = ecu_world(7, probes)
    duty, state, pins = (engine.probe(p.key) for p in probes)
    engine.apply(Stimulus("probe.poke", {"node": "rzc", "symbol": "pwm_duty", "index": 7, "value": 1234}))
    engine.advance(7_100_000)
    poked = engine.probe("rzc.pwm_duty")[7]
    engine.close()
    assert len(duty) == 8 and len(pins) == 16
    assert state == (1.0,) and 1.0 in pins and poked == 1234.0
