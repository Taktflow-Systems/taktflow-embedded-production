# SPDX-License-Identifier: Apache-2.0
"""The bus, node and probe actions: their arguments, checked by name, and what each does to the kernel."""

from __future__ import annotations

import struct
from collections.abc import Callable
from typing import Any

from xil.contract import Stimulus, Unsupported
from xil.engine.lockstep import native
from xil.engine.lockstep.symbols import TYPES, find

_MAX_ID = 0x1FFFFFFF
_MAX_MS = 10**9
ACTIONS: dict[str, tuple[Callable[..., None], tuple[str, ...], tuple[str, ...]]] = {}


def action(name: str, required: str, optional: str = ""):
    def register(function):
        ACTIONS[name] = (function, tuple(required.split()), tuple(optional.split()))
        return function

    return register


def apply(engine: Any, stimulus: Stimulus) -> None:
    if stimulus.action not in ACTIONS:
        raise Unsupported(stimulus.action, "the lockstep engine has no such action")
    function, required, optional = ACTIONS[stimulus.action]
    args = dict(stimulus.args)
    for name in required:
        if name not in args:
            raise ValueError(f"{stimulus.action}: missing argument {name!r}")
    unknown = sorted(set(args) - set(required) - set(optional))
    if unknown:
        raise ValueError(f"{stimulus.action}: unknown argument {unknown[0]!r}")
    try:
        function(engine, args, stimulus.for_ms)
    except ValueError as exc:
        raise ValueError(f"{stimulus.action}: {exc}") from None


def whole(name: str, value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"argument {name!r} must be a whole number from {low} to {high}, not {value!r}")
    return value


def _end(engine: Any, for_ms: int) -> int:
    return engine.now_us + for_ms * 1000 if for_ms else native.NEVER


def _identifier(args: dict[str, Any]) -> int:
    return whole("id", args["id"], 0, _MAX_ID)


def _fault(engine: Any, kind: int, args: dict[str, Any], for_ms: int, *, src: int = -1, delay_us: int = 0,
           byte: int = 0, xor: int = 0) -> None:
    if engine.kernel.xk_fault(engine.world, kind, _identifier(args), src, delay_us, byte, xor, _end(engine, for_ms)):
        raise ValueError("too many bus faults at once")


@action("bus.drop", "id", "src")
def _drop(engine, args, for_ms):
    src = -1
    if args.get("src") is not None:
        src = native.TEST_SIDE if args["src"] == "test" else engine.node_index("src", args["src"])
    _fault(engine, native.DROP, args, for_ms, src=src)


@action("bus.delay", "id ms")
def _delay(engine, args, for_ms):
    _fault(engine, native.DELAY, args, for_ms, delay_us=whole("ms", args["ms"], 1, _MAX_MS) * 1000)


@action("bus.corrupt", "id byte xor")
def _corrupt(engine, args, for_ms):
    _fault(engine, native.CORRUPT, args, for_ms, byte=whole("byte", args["byte"], 0, 7),
           xor=whole("xor", args["xor"], 1, 255))


@action("bus.replay", "id")
def _replay(engine, args, for_ms):
    _fault(engine, native.REPLAY, args, for_ms)


def _source(engine: Any, flood: bool, args: dict[str, Any], data: bytes, period_us: int, until: int) -> None:
    bus = engine.bus_index("bus", args.get("bus"))
    if engine.kernel.xk_source(engine.world, flood, bus, _identifier(args), len(data), data, period_us, until):
        raise ValueError("too many injected frames at once")


@action("bus.inject", "id data", "period_ms bus")
def _inject(engine, args, for_ms):
    try:
        data = bytes.fromhex(args["data"])
    except (TypeError, ValueError):
        data = None
    if data is None or len(data) > 8:
        raise ValueError(f"argument 'data' must be up to 8 bytes as hex text, not {args['data']!r}")
    if args.get("period_ms") is not None:
        period_us = whole("period_ms", args["period_ms"], 1, _MAX_MS) * 1000
        _source(engine, False, args, data, period_us, _end(engine, for_ms))
    elif for_ms:
        raise ValueError("for_ms needs the argument 'period_ms': one frame has no duration")
    else:
        engine.kernel.xk_send(engine.world, engine.bus_index("bus", args.get("bus")), _identifier(args), len(data),
                              data, 0)


@action("bus.flood", "id", "bus")
def _flood(engine, args, for_ms):
    _source(engine, True, args, bytes(8), 0, _end(engine, for_ms))


@action("node.kill", "node")
def _kill(engine, args, for_ms):
    engine.switch_off(engine.node_index("node", args["node"]), _end(engine, for_ms))


@action("node.restart", "node", "off_ms reset")
def _restart(engine, args, for_ms):
    if for_ms:
        raise ValueError("for_ms has no meaning here; the argument 'off_ms' says how long the node is off")
    off_ms = whole("off_ms", args.get("off_ms", 0), 0, _MAX_MS)
    cause = None if args.get("reset") is None else str(args["reset"])
    engine.switch_off(engine.node_index("node", args["node"]), engine.now_us + off_ms * 1000, cause)


@action("node.freeze", "node")
def _freeze(engine, args, for_ms):
    engine.kernel.xk_freeze(engine.world, engine.node_index("node", args["node"]), _end(engine, for_ms))


@action("node.clock", "node ppm")
def _clock(engine, args, for_ms):
    index = engine.node_index("node", args["node"])
    engine.kernel.xk_clock(engine.world, index, whole("ppm", args["ppm"], -500_000, 500_000), _end(engine, for_ms))


def _element(engine: Any, args: dict[str, Any], size: int) -> str:
    """The type of the value to write: that of the probe on this symbol, else the whole symbol as an integer."""
    probe = engine.probe_of(f"{args['node']}.{args['symbol']}")
    if probe is not None:
        return probe.type
    if size not in (1, 2, 4):
        raise ValueError(f"{args['symbol']!r} has {size} bytes; subscribe a probe on it to give its element type")
    signed = isinstance(args["value"], int) and args["value"] < 0
    return f"{'i' if signed else 'u'}{size * 8}"


def _encoded(kind: str, value: Any) -> bytes:
    good = isinstance(value, (int, float) if kind == "f32" else int) and not isinstance(value, bool)
    if good:
        try:
            return struct.pack("<" + TYPES[kind], value)
        except (struct.error, OverflowError):
            pass
    raise ValueError(f"argument 'value' must be a {kind}, not {value!r}")


@action("probe.poke", "node symbol value", "index")
def _poke(engine, args, _for_ms):
    index = engine.node_index("node", args["node"])
    program = engine.programs[index]
    symbol = find(str(program.path), program.path.stat().st_mtime_ns, str(args["symbol"]))
    if not symbol.writable:
        raise ValueError(f"{args['symbol']!r} is read only")
    kind = _element(engine, args, symbol.size)
    width = struct.calcsize(TYPES[kind])
    element = whole("index", args.get("index", 0), 0, symbol.size // width - 1)
    data = _encoded(kind, args["value"])
    if engine.kernel.xk_poke(engine.world, index, symbol.offset + element * width, width, data):
        raise ValueError("too many pokes before the node runs again")
