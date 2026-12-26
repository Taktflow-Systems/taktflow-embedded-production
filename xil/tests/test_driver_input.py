# SPDX-License-Identifier: Apache-2.0
"""Driver steering and brake on one and on two ECU programs (plan-driver-steer-brake.md, layers 4 and 5).

The CVC gets its sensors as on the vehicle's simulated SPI, one datagram each. Without an RZC and a Safety Controller it
stays in INIT, where the driver has no effect (SD-41) and what he asks for is still told on 0x104."""

import struct

import pytest

from xil.contract import Binding, NodeSpec, Stimulus
from xil.profiles.zonal_vehicle.codec import Codec
from xil.tests.test_lockstep import drive, ecu_folder, frames, pytestmark, run, started  # noqa: F401

INPUT_PORT = 9101
CVC = {"program": "{ecus}/cvc", "env": {"SPI_PEDAL_UDP_PORT": "9100", "SPI_DRIVER_UDP_PORT": str(INPUT_PORT)},
       "udp": [9100, INPUT_PORT]}


def world(*names):
    if ecu_folder() is None:
        pytest.skip("no ECU programs")
    return started([NodeSpec(name, Binding.SOFTWARE, {"vcan0": "can0"}, CVC if name == "cvc" else {"program": "{ecus}/" + name})
                    for name in names], ecus=ecu_folder())


def sensors(engine, steer=(8192, 8192), brake=(1000, 1000)):
    for channel, raw in enumerate((*steer, *brake)):
        engine.datagram("cvc", INPUT_PORT, struct.pack("<BH", channel, raw))


def last(items, can_id):
    return {key.partition(".")[2]: value for key, value in Codec().decode(frames(items, can_id)[-1]).items()}


def test_the_cvc_alone_tells_what_the_driver_asks_for_and_keeps_the_vehicle_braked():
    engine = world("cvc")
    run(engine, 1000)
    sensors(engine, steer=(8192 - 1500, 8192 - 1500), brake=(5000, 5000))
    items = run(engine, 1200)
    engine.close()
    told = last(items, 0x104)
    assert (told["SteerRequest"], told["BrakeRequest"]) == (-10.0, 40.0)
    assert (told["SteerInputStatus"], told["BrakeInputStatus"]) == (0, 0)
    assert last(items, 0x103)["BrakeForceCmd"] == 100 and last(items, 0x102)["SteerAngleCmd"] == 0


def test_the_cvc_alone_tells_which_input_is_faulty():
    engine = world("cvc")
    run(engine, 1000)
    sensors(engine, steer=(8192, 9192), brake=(5000, 0xFFFF))
    items = run(engine, 1200)
    engine.close()
    told = last(items, 0x104)
    assert (told["SteerInputStatus"], told["BrakeInputStatus"], told["BrakeRequest"]) == (3, 2, 40.0)


@pytest.mark.parametrize("lost, status, fault", [(0x103, 0x201, "BrakeFaultStatus"), (0x102, 0x200, "SteerFaultStatus")])
def test_cvc_and_fzc_the_command_arrives_and_its_loss_is_seen(lost, status, fault):
    """The brake of INIT reaches the servo and stays on without 0x103. Each lost command is a fault the FZC tells."""
    engine = world("cvc", "fzc")
    before = drive(engine, 3)
    engine.apply(Stimulus("bus.drop", {"id": lost}))
    after = drive(engine, 1, start_ms=3000)
    engine.close()
    assert not last(before, status)[fault] and last(after, status)[fault]
    assert last(before, 0x201)["BrakePosition"] >= 99 and last(after, 0x201)["BrakePosition"] >= 99
