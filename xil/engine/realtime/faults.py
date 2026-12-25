# SPDX-License-Identifier: Apache-2.0
"""The bus and node actions on wall-clock time. Their names and arguments are those of the lockstep engine."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from xil.contract import Stimulus, Unsupported

_FLOOD_PERIOD_US = 250
ACTIONS: dict[str, tuple[Callable[..., None], tuple[str, ...], tuple[str, ...]]] = {}


def _action(name: str, required: str, optional: str = ""):
    def register(function):
        ACTIONS[name] = (function, tuple(required.split()), tuple(optional.split()))
        return function

    return register


def apply(engine: Any, stimulus: Stimulus) -> None:
    function, required, optional = ACTIONS[stimulus.action]
    args = dict(stimulus.args)
    missing = [name for name in required if name not in args]
    unknown = sorted(set(args) - set(required) - set(optional))
    if missing:
        raise ValueError(f"{stimulus.action}: missing argument {missing[0]!r}")
    if unknown:
        raise ValueError(f"{stimulus.action}: unknown argument {unknown[0]!r}")
    function(engine, args, stimulus.for_ms)


def _bus(engine: Any, args: dict[str, Any]) -> str:
    return str(args.get("bus") or next(iter(engine.buses)))


def _repeat(engine: Any, args: dict[str, Any], data: bytes, period_us: int, for_ms: int) -> None:
    bus, can_id = _bus(engine, args), int(args["id"])
    end_us = engine.planned_us + for_ms * 1000 if for_ms else None

    def once(planned_us: int) -> None:
        engine.transmit(bus, can_id, data, planned_us)
        following = planned_us + period_us
        if period_us and (end_us is None or following < end_us):
            # Instants missed by more than 10 ms are skipped, not sent in one burst.
            following = max(following, engine.now_us() - 10_000)
            engine.at(following, lambda: once(following))

    once(engine.planned_us)


@_action("bus.inject", "id data", "period_ms bus")
def _inject(engine: Any, args: dict[str, Any], for_ms: int) -> None:
    data = bytes.fromhex(args["data"])
    if len(data) > 8:
        raise ValueError(f"bus.inject: argument 'data' must be up to 8 bytes as hex text, not {args['data']!r}")
    if for_ms and not args.get("period_ms"):
        raise ValueError("bus.inject: for_ms needs the argument 'period_ms': one frame has no duration")
    _repeat(engine, args, data, int(args.get("period_ms") or 0) * 1000, for_ms)


@_action("bus.flood", "id", "bus")
def _flood(engine: Any, args: dict[str, Any], for_ms: int) -> None:
    _repeat(engine, args, bytes(8), _FLOOD_PERIOD_US, for_ms)


@_action("bus.drop", "id", "src")
def _drop(engine: Any, args: dict[str, Any], for_ms: int) -> None:
    if args.get("src") is not None:
        raise Unsupported("bus.drop", "a device in the line cannot tell the sender of a frame")
    engine.inline.drop(_bus(engine, args), int(args["id"]), for_ms * 1000)


@_action("bus.delay", "id ms")
def _delay(engine: Any, args: dict[str, Any], for_ms: int) -> None:
    engine.inline.delay(_bus(engine, args), int(args["id"]), int(args["ms"]) * 1000, for_ms * 1000)


@_action("bus.corrupt", "id byte xor")
def _corrupt(engine: Any, args: dict[str, Any], for_ms: int) -> None:
    engine.inline.corrupt(_bus(engine, args), int(args["id"]), int(args["byte"]), int(args["xor"]), for_ms * 1000)


@_action("node.kill", "node")
def _kill(engine: Any, args: dict[str, Any], for_ms: int) -> None:
    engine.stop_node("node.kill", str(args["node"]))
    if for_ms:
        engine.at(engine.planned_us + for_ms * 1000, lambda: engine.start_node(str(args["node"])))


@_action("node.restart", "node", "off_ms reset")
def _restart(engine: Any, args: dict[str, Any], for_ms: int) -> None:
    if for_ms:
        raise ValueError("node.restart: for_ms has no meaning; the argument 'off_ms' says how long the node is off")
    name, off_ms = str(args["node"]), int(args.get("off_ms", 0))
    cause = None if args.get("reset") is None else str(args["reset"])
    if cause is None and engine.reset_board(name):  # a board takes no cause: it is no process of the engine
        if off_ms:
            raise Unsupported("node.restart", f"board {name} can be reset, not held off")
        return
    engine.stop_node("node.restart", name, cause)
    if off_ms:
        engine.at(engine.planned_us + off_ms * 1000, lambda: engine.start_node(name))
    else:
        engine.start_node(name)


@_action("node.freeze", "node")
def _freeze(engine: Any, args: dict[str, Any], for_ms: int) -> None:
    name = str(args["node"])
    engine.freeze_node(name)
    if for_ms:
        engine.at(engine.planned_us + for_ms * 1000, lambda: engine.resume_node(name))
