# SPDX-License-Identifier: Apache-2.0
"""The judges of the zonal vehicle: standing rules from rules.yaml and one judge per expectation of a scenario."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from xil.contract import Frame, Oracle
from xil.oracle.rules import (
    TRUTH,
    Context,
    Held,
    MessageInfo,
    RuleError,
    Seen,
    TransitionTable,
    build_rules,
    check_keys,
    observe_signal,
)
from xil.profiles.zonal_vehicle.vsm import REPO, read_state_machine

RULES = Path(__file__).with_name("rules.yaml")
DBC = REPO / "gateway/taktflow_vehicle.dbc"
_TOP = {"schema", "truth", "expectations", "conflicts", "rules", "startup", "tables", "faults"}
_CONFLICT = {"subject", "requirement", "concept_ms", "analysis_ms", "pipeline_ms", "used_ms"}


@lru_cache(maxsize=None)
def document(path: Path = RULES) -> Mapping[str, Any]:
    import yaml

    raw = check_keys(yaml.safe_load(path.read_text(encoding="utf-8")), _TOP, set(), str(path.name))
    if raw["schema"] != "xil.rules/1":
        raise RuleError(f"{path.name}: schema must be 'xil.rules/1'")
    check_keys(raw["expectations"], {"state_signal", "dtc_signal"}, set(), "expectations")
    check_keys(raw["startup"], {"boot_ms", "settle_ms"}, set(), "startup")
    for index, row in enumerate(raw["conflicts"]):
        check_keys(row, _CONFLICT, set(), f"conflicts[{index}]")
    return raw


@lru_cache(maxsize=None)
def context() -> Context:
    """Messages and signals from the DBC, state names from the CVC sources, allowed changes from rules.yaml."""
    import cantools

    messages, signals, labels = {}, {TRUTH + key for key in document()["truth"]}, {}
    for message in cantools.database.load_file(str(DBC)).messages:
        attributes = message.dbc.attributes if message.dbc else {}
        e2e = attributes.get("E2E_DataID")
        send_type = attributes.get("GenMsgSendType")
        messages[message.name] = MessageInfo(
            message.name, message.frame_id, message.senders[0] if message.senders else "", message.cycle_time or 0,
            bool(send_type) and str(send_type.value).lower() == "cyclic", None if e2e is None else int(e2e.value))
        for signal in message.signals:
            name = f"{message.name}.{signal.name.removeprefix(message.name + '_')}"
            signals.add(name)
            if signal.choices:
                labels[name] = {str(label): value for value, label in signal.choices.items()}
    machine = read_state_machine()
    state_signal = document()["expectations"]["state_signal"]
    labels[state_signal] = dict(machine.states)
    edges = frozenset((machine.states[origin], machine.states[target])
                      for origin, targets in document()["tables"]["vehicle_state"].items() for target in targets)
    table = TransitionTable({value: name for name, value in machine.states.items()}, edges)
    startup = document()["startup"]
    return Context(messages, frozenset(signals), labels, {"vehicle_state": table}, startup["boot_ms"],
                   startup["settle_ms"])


def _whole(row: Mapping[str, Any], key: str, where: str, default: int | None = None) -> int | None:
    value = row.get(key, default)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
        raise RuleError(f"{where}.{key} must be a whole number of at least 0, not {value!r}")
    return value


def _number(row: Mapping[str, Any], key: str, where: str) -> float | None:
    value = row.get(key)
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise RuleError(f"{where}.{key} must be a number, not {value!r}")
    return value


def _states(row, ctx: Context, where: str) -> tuple[str, set[float], str]:
    signal = document()["expectations"]["state_signal"]
    names = row["state"] if isinstance(row["state"], list) else [row["state"]]
    if not names or not all(isinstance(name, str) for name in names):
        raise RuleError(f"{where}.state must be a state name or a list of names")
    return signal, {ctx.value(signal, name, where) for name in names}, "|".join(names)


def _state_reached(row, ctx, where):
    signal, wanted, label = _states(row, ctx, where)
    return Seen("state_reached", label, observe_signal(signal, wanted.__contains__),
                _whole(row, "after_ms", where), _whole(row, "within_ms", where))


def _state_kept(row, ctx, where):
    signal, wanted, label = _states(row, ctx, where)
    return Held("state_kept", label, observe_signal(signal, wanted.__contains__),
                _whole(row, "from_ms", where), _whole(row, "to_ms", where))


def _in_range(row, ctx, where):
    signal = ctx.signal(row["signal"], where)
    low, high = _number(row, "min", where), _number(row, "max", where)
    if low is None and high is None:
        raise RuleError(f"{where}: needs min or max")

    def inside(value: float) -> bool:
        return (low is None or value >= low) and (high is None or value <= high)

    return signal, observe_signal(signal, inside)


def _signal_range(row, ctx, where):
    signal, observe = _in_range(row, ctx, where)
    return Held("signal_range", signal, observe, _whole(row, "from_ms", where, 0), _whole(row, "to_ms", where))


def _signal_seen(row, ctx, where):
    signal, observe = _in_range(row, ctx, where)
    return Seen("signal_seen", signal, observe, _whole(row, "after_ms", where), _whole(row, "within_ms", where))


def _frame_seen(row, ctx, where):
    wanted = ctx.message(row["message"], where).id

    def observe(item, signals):
        return (item.id == wanted, item.id) if isinstance(item, Frame) else None

    return Seen("frame_seen", row["message"], observe, _whole(row, "after_ms", where), _whole(row, "within_ms", where))


def _frame_absent(row, ctx, where):
    banned = ctx.message(row["message"], where).id

    def observe(item, signals):
        return (item.id != banned, item.id) if isinstance(item, Frame) else None

    return Held("frame_absent", row["message"], observe,
                _whole(row, "from_ms", where), _whole(row, "to_ms", where))


def _dtc_seen(row, ctx, where):
    signal = ctx.signal(document()["expectations"]["dtc_signal"], where)
    number = _whole(row, "number", where)
    message = ctx.messages[signal.split(".")[0]].id
    within = _whole(row, "within_ms", where)

    def observe(item, signals):
        if not isinstance(item, Frame):
            return None
        found = signals.get(signal) if item.id == message and signals else None
        return found == number, found

    return Seen("dtc_seen", str(number), observe, None if within is not None else 0, within)


class _NoDtc(Held):
    """Fails at the first trouble code and names its number in the signature."""

    def finish(self, t_us):
        verdicts = super().finish(t_us)
        if not self.bad:
            return verdicts
        number = int(self.bad.evidence["value"])
        return [replace(self.bad, message=f"trouble code {number} was broadcast", signature=f"{self.name}:{number}")]


def _no_dtc(row, ctx, where):
    signal = document()["expectations"]["dtc_signal"]
    message = ctx.messages[signal.split(".")[0]].id

    def observe(item, signals):
        if not isinstance(item, Frame):
            return None
        if item.id != message or not signals:
            return True, None
        return False, signals.get(signal, 0)

    return _NoDtc("no_dtc", "trouble codes", observe)


# check name -> (builder, required arguments, optional arguments)
_CHECKS = {
    "state_reached": (_state_reached, {"state"}, {"within_ms", "after_ms"}),
    "state_kept": (_state_kept, {"state", "from_ms"}, {"to_ms"}),
    "signal_range": (_signal_range, {"signal"}, {"min", "max", "from_ms", "to_ms"}),
    "signal_seen": (_signal_seen, {"signal"}, {"min", "max", "within_ms", "after_ms"}),
    "frame_seen": (_frame_seen, {"message"}, {"within_ms", "after_ms"}),
    "frame_absent": (_frame_absent, {"message", "from_ms"}, {"to_ms"}),
    "dtc_seen": (_dtc_seen, {"number"}, {"within_ms"}),
    "no_dtc": (_no_dtc, set(), set()),
}


def _expectation(index: int, row: Mapping[str, Any]) -> Oracle:
    check = row.get("check")
    if check not in _CHECKS:
        raise RuleError(f"expect[{index}]: unknown check {check!r}, known: {sorted(_CHECKS)}")
    builder, required, optional = _CHECKS[check]
    where = f"expect[{index}] {check}"
    check_keys(row, {"check"} | required, optional, where)
    return builder(row, context(), where)


def build(expectations: Sequence[Mapping[str, Any]] = ()) -> list[Oracle]:
    """Fresh judges for one run; a wrong expectation is refused here, before the run."""
    extra = [_expectation(index, row) for index, row in enumerate(expectations)]
    return [*build_rules(document()["rules"], context()), *extra]
