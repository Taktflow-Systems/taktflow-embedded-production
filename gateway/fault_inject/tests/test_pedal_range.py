"""Every simulated pedal angle is a plausible sensor value (SSR-CVC-005: 0x0000 and 0x3FFF are faults)."""

from gateway.fault_inject import pedal_udp


def test_released_and_full_pedal_stay_off_the_rails():
    spread = 40  # oscillation of the POSIX stub above the target
    assert 0 < pedal_udp.PEDAL_NEUTRAL_ANGLE < pedal_udp.PEDAL_NEUTRAL_ANGLE + spread < 16383
    assert pedal_udp.pedal_pct_to_angle(100) + spread < 16383


def test_released_pedal_gives_no_torque():
    assert pedal_udp.PEDAL_NEUTRAL_ANGLE * 1000 // 16383 < 67
