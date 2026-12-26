# SPDX-License-Identifier: Apache-2.0
"""Behaviour of one run as a few hundred possible features, each "group:detail".

vsm (state changes), fault (state with a bit of the CVC fault mask; FZC and RZC fault status), dtc (source and
number), sc (mode, kill reason, relay), loss (heartbeat silent for 200 ms), hb (heartbeat fault status), speed,
current, temp, voltage (coarse classes of the physical truth), stim (action and the state it met), react (time
class from the last action to the next state change), node (a program ended).
"""

from __future__ import annotations

from collections.abc import Mapping

from xil.contract import Event, Frame

STATES = ("INIT", "RUN", "DEGRADED", "LIMP", "SAFE_STOP", "SHUTDOWN")
FAULT_BITS = ("estop", "sc_relay", "motor_cutoff", "brake", "steering", "pedal", "fzc_comm", "rzc_comm")
SC_MODES = ("INIT", "MONITORING", "FAULT_DETECTED", "SAFE_STOP")
SC_REASONS = ("NONE", "HB_TIMEOUT", "PLAUSIBILITY", "SELFTEST", "ESM", "BUSOFF", "READBACK", "ESTOP",
              "BUS_SILENCE", "E2E_FAIL", "CREEP_GUARD", "RESET", "CURRENT_LOST")
_HEARTBEATS = {f"{ecu}_Heartbeat" for ecu in ("CVC", "FZC", "RZC", "ICU", "TCU", "BCM")} | {"SC_Status"}
_LOSS_US = 200_000
_FAULT_SIGNALS = {"Steering_Status.SteerFaultStatus": "steer", "Brake_Status.BrakeFaultStatus": "brake",
                  "Motor_Status.MotorFaultStatus": "motor", "Driver_Input.SteerInputStatus": "steer_input",
                  "Driver_Input.BrakeInputStatus": "brake_input"}
# class bounds: the first whose bound is above the value
_TRUTH = {
    "speed_mps": ("speed", ((0.01, "still"), (0.5, "slow"), (2.0, "mid"), (float("inf"), "fast"))),
    "motor_current_ma": ("current", ((500, "none"), (10000, "low"), (25000, "high"), (float("inf"), "over"))),
    "motor_temp_c": ("temp", ((60, "normal"), (80, "warm"), (100, "hot"), (float("inf"), "over"))),
    "battery_mv": ("voltage", ((8000, "uv_critical"), (10500, "uv_warn"), (15000, "normal"), (17000, "ov_warn"),
                               (float("inf"), "ov_critical"))),
}
_REACTIONS = ((50, "<50ms"), (100, "<100ms"), (200, "<200ms"), (500, "<500ms"), (1000, "<1s"), (5000, "<5s"))


def _named(names: tuple[str, ...], value: float) -> str:
    index = int(value)
    return names[index] if 0 <= index < len(names) else str(index)


class Features:
    def __init__(self) -> None:
        self._found: set[str] = set()
        self._state = "NONE"
        self._pending: tuple[int, str] | None = None
        self._beats: dict[str, int] = {}

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None:
        if isinstance(item, Frame):
            self._losses(item.t_us)
            if signals:
                self._frame(item.t_us, signals)
        elif item.kind == "stimulus":
            action = item.data["action"]
            self._found.add(f"stim:{action}@{self._state}")
            self._pending = (item.t_us, action)
        elif item.kind == "truth":
            self._truth(item.data)
        elif item.kind == "node" and item.data.get("state") == "exited":
            self._found.add(f"node:{item.source}:exited")

    def _losses(self, t_us: int) -> None:
        for name, last in list(self._beats.items()):
            if t_us - last > _LOSS_US:
                self._found.add(f"loss:{name}@{self._state}")
                del self._beats[name]

    def _frame(self, t_us: int, signals: Mapping[str, float]) -> None:
        message = next(iter(signals)).partition(".")[0]
        if message in _HEARTBEATS:
            self._beats[message] = t_us
            status = signals.get(f"{message}.FaultStatus")
            if status:
                self._found.add(f"hb:{message}:fault{int(status)}")
        if message == "Vehicle_State":
            self._vehicle(t_us, signals)
        elif message == "SC_Status":
            self._safety_controller(signals)
        elif message == "DTC_Broadcast":
            self._found.add(f"dtc:{int(signals['DTC_Broadcast.ECU_Source'])}:{int(signals['DTC_Broadcast.Number']):06X}")
        for signal, name in _FAULT_SIGNALS.items():
            if signals.get(signal):
                self._found.add(f"fault:{name}:{int(signals[signal])}")

    def _vehicle(self, t_us: int, signals: Mapping[str, float]) -> None:
        state = _named(STATES, signals["Vehicle_State.Mode"])
        if state != self._state:
            if self._state != "NONE":
                self._found.add(f"vsm:{self._state}>{state}")
                self._reaction(t_us, state)
            self._state = state
        mask = int(signals.get("Vehicle_State.FaultMask", 0))
        self._found.update(f"fault:{state}:{name}" for bit, name in enumerate(FAULT_BITS) if mask & 1 << bit)

    def _reaction(self, t_us: int, state: str) -> None:
        if self._pending is None:
            return
        since, action = self._pending
        self._pending = None
        for bound_ms, label in _REACTIONS:
            if t_us - since < bound_ms * 1000:
                self._found.add(f"react:{action}>{state}:{label}")
                return

    def _safety_controller(self, signals: Mapping[str, float]) -> None:
        self._found.add(f"sc:mode:{_named(SC_MODES, signals['SC_Status.Mode'])}")
        self._found.add(f"sc:reason:{_named(SC_REASONS, signals['SC_Status.FaultReason'])}")
        relay = "closed" if signals["SC_Status.RelayEnergized"] else "open"
        self._found.add(f"sc:relay:{relay}@{self._state}")

    def _truth(self, truth: Mapping[str, float]) -> None:
        for key, (group, classes) in _TRUTH.items():
            value = abs(truth[key])
            label = next(label for bound, label in classes if value < bound)
            self._found.add(f"{group}:{label}@{self._state}" if key == "speed_mps" else f"{group}:{label}")

    def finish(self) -> frozenset[str]:
        return frozenset(self._found)
