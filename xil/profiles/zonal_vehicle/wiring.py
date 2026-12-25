# SPDX-License-Identifier: Apache-2.0
"""Which internal values of RZC, FZC and SC drive the motor, the two servos and the relay.

RZC (Swc_Motor.c, IoHwAb_Posix.c): PWM channel 0 (IoHwAb MotorPwmChannel is left at 0) with a duty of
0..10000 = 0..100 %; enable pins R_EN = DIO 5 and L_EN = DIO 6, both high to drive; direction Motor_Direction
0 forward, 1 reverse, 2 stop. The direction pins of IoHwAb are both left at channel 0, so they are not read.
FZC: PWM channel 1 holds the steering pulse width in microseconds (Swc_Steering.c: 1000, 1500, 2000 are
-45, 0, +45 deg), channel 2 the brake position in percent (Swc_Brake.c). The disable pins 10 and 11 are only
ever written low, so they say nothing.
SC: relay is GIO port A pin 0 of sc.gio_pin_state (2 ports x 8 pins), 1 = energised.

While a driver is not initialised (pwm_num_channels, dio_initialized), the values the software component hands
to that driver are read instead: Motor_DutyPct with Motor_FaultLatched, Steering_PrevAngle10 with
Steering_PwmDisableLevel, Brake_PrevBrakeCmd with Brake_FaultLatched. An FZC that is not running (no PWM and
all of these 0) sends no servo command: the two servo keys are absent.
"""

from __future__ import annotations

from collections.abc import Mapping

from xil.contract import Engine, Probe, Stimulus

R_EN, L_EN = 5, 6
RELAY_PIN, WDI_PIN = 0, 5
WATCHDOG_US = 1_600_000  # TPS3823, FSR-017 and SM-020
STEER_CHANNEL, BRAKE_CHANNEL, MOTOR_CHANNEL = 1, 2, 0
_NO_BRAKE_COMMAND = 0xFFFFFFFF

PROBES = (
    Probe("rzc", "pwm_num_channels"), Probe("rzc", "pwm_duty", "u16", 8), Probe("rzc", "dio_initialized"),
    Probe("rzc", "dio_channel_state", "u8", 8), Probe("rzc", "Motor_Direction"), Probe("rzc", "Motor_DutyPct"),
    Probe("rzc", "Motor_FaultLatched"),
    Probe("fzc", "pwm_num_channels"), Probe("fzc", "pwm_duty", "u16", 8), Probe("fzc", "Steering_PrevAngle10", "i16"),
    Probe("fzc", "Steering_PwmDisableLevel"), Probe("fzc", "Brake_PrevBrakeCmd", "u32"),
    Probe("fzc", "Brake_FaultLatched"),
    Probe("sc", "gio_pin_state", "u8", 16),
)


def _one(engine: Engine, key: str) -> float:
    return engine.probe(key)[0]


def _motor(engine: Engine) -> dict[str, float]:
    direction = {0: 1.0, 1: -1.0}.get(int(_one(engine, "rzc.Motor_Direction")), 0.0)
    if _one(engine, "rzc.pwm_num_channels") > MOTOR_CHANNEL:
        duty = engine.probe("rzc.pwm_duty")[MOTOR_CHANNEL] / 100.0
    else:
        duty = float(_one(engine, "rzc.Motor_DutyPct"))
    if _one(engine, "rzc.dio_initialized"):
        pins = engine.probe("rzc.dio_channel_state")
        enabled = bool(pins[R_EN] and pins[L_EN])
    else:
        enabled = bool(direction and duty > 0 and not _one(engine, "rzc.Motor_FaultLatched"))
    return {"motor_duty_pct": duty, "motor_direction": direction, "motor_enabled": float(enabled)}


def _servos(engine: Engine) -> dict[str, float]:
    channels = _one(engine, "fzc.pwm_num_channels")
    duty = engine.probe("fzc.pwm_duty")
    fallbacks = ("Steering_PrevAngle10", "Steering_PwmDisableLevel", "Brake_PrevBrakeCmd", "Brake_FaultLatched")
    if not channels and not any(_one(engine, f"fzc.{name}") for name in fallbacks):
        return {}
    if channels > STEER_CHANNEL:
        steer = (duty[STEER_CHANNEL] - 1500.0) * 45.0 / 500.0 if duty[STEER_CHANNEL] else 0.0
    elif _one(engine, "fzc.Steering_PwmDisableLevel"):
        steer = 0.0
    else:
        steer = _one(engine, "fzc.Steering_PrevAngle10") / 10.0
    if channels > BRAKE_CHANNEL:
        brake = float(duty[BRAKE_CHANNEL])
    elif _one(engine, "fzc.Brake_FaultLatched"):
        brake = 100.0
    else:
        command = _one(engine, "fzc.Brake_PrevBrakeCmd")
        brake = 0.0 if command == _NO_BRAKE_COMMAND else min(float(command), 100.0)
    return {"steer_cmd_deg": steer, "brake_cmd_pct": brake}


class Watchdog:
    """The external watchdog of the SC: with the relay closed and WDI still for its time, the SC is reset.

    On a world that can restart a program it comes back with the reset cause, elsewhere only the relay drops."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._level, self._changed_us, self.tripped = None, 0, False

    def tick(self, engine: Engine, t_us: int) -> None:
        pins = engine.probe("sc.gio_pin_state")
        level = bool(pins[WDI_PIN])
        if not pins[RELAY_PIN]:
            self.tripped = False  # a restarted SC begins with the pin low
        if level != self._level or not pins[RELAY_PIN]:
            self._level, self._changed_us = level, t_us
        elif t_us - self._changed_us >= WATCHDOG_US and not self.tripped:
            self.tripped = True
            if {"clock.virtual", "node.restart"} <= engine.capabilities:
                engine.apply(Stimulus("node.restart", {"node": "sc", "reset": "watchdog"}))


def actuators(engine: Engine) -> Mapping[str, float]:
    relay = float(bool(engine.probe("sc.gio_pin_state")[RELAY_PIN]))
    return {**_motor(engine), "relay_closed": relay, **_servos(engine)}
