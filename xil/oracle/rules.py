# SPDX-License-Identifier: Apache-2.0
"""Rule engine: judges built from data. It knows frames, signals and time, but no system under test.

A signal is "Message.Signal" from a frame, or "truth.<key>" from a truth event of the plant."""

from __future__ import annotations

import operator
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from xil.contract import Event, Frame, Status, Verdict

TRUTH = "truth."
TEST_SOURCE = "test"
_FOREVER = 1 << 62
_POWER_CYCLES = ("node.kill", "node.restart")


class RuleError(ValueError):
    """A rule or an expectation is wrong; the message names the rule and the key."""


@dataclass(frozen=True)
class MessageInfo:
    name: str
    id: int
    sender: str
    period_ms: int = 0
    cyclic: bool = False
    e2e_id: int | None = None


@dataclass(frozen=True)
class TransitionTable:
    labels: Mapping[int, str]
    edges: frozenset[tuple[int, int]]


@dataclass(frozen=True)
class Context:
    """What the rules may refer to. labels: signal -> {value name: value}."""

    messages: Mapping[str, MessageInfo]
    signals: frozenset[str]
    labels: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    tables: Mapping[str, TransitionTable] = field(default_factory=dict)
    boot_ms: int = 1000  # from power on to the first frame of a node
    settle_ms: int = 100  # for the queued frames of a flooded bus to get out

    def signal(self, name: Any, where: str) -> str:
        if name not in self.signals:
            raise RuleError(f"{where}: unknown signal {name!r}")
        return name

    def message(self, name: Any, where: str) -> MessageInfo:
        if name not in self.messages:
            raise RuleError(f"{where}: unknown message {name!r}")
        return self.messages[name]

    def value(self, signal: str, raw: Any, where: str) -> float:
        if isinstance(raw, str):
            if raw not in self.labels.get(signal, {}):
                raise RuleError(f"{where}: {signal} has no value named {raw!r}")
            return self.labels[signal][raw]
        if not isinstance(raw, (int, float)):
            raise RuleError(f"{where}: {raw!r} is not a number")
        return raw


def check_keys(table: Any, required: set[str], optional: set[str], where: str) -> Mapping[str, Any]:
    """Strict reading: a missing or unknown key is an error."""
    if not isinstance(table, Mapping):
        raise RuleError(f"{where} must be a table")
    unknown, missing = sorted(set(table) - required - optional), sorted(required - set(table))
    if unknown or missing:
        raise RuleError(f"{where}: unknown key(s) {unknown}, missing key(s) {missing}")
    return table


def sample(item: Frame | Event, signals: Mapping[str, float] | None, keys: Sequence[str],
           values: dict[str, float]) -> bool:
    """Copy the watched signals of this item into values; True when at least one was there.

    A frame of the test side is never what a node says: rules about the frames themselves read them directly."""
    if from_test(item):
        return False
    if isinstance(item, Frame):
        source, prefix = signals, 0
    elif item.kind == "truth":
        source, prefix = item.data, len(TRUTH)
    else:
        return False
    hit = False
    for key in keys:
        if prefix and not key.startswith(TRUTH):
            continue
        value = source.get(key[prefix:]) if source else None
        if value is not None:
            values[key] = value
            hit = True
    return hit


def from_test(item: Frame | Event) -> bool:
    return isinstance(item, Frame) and item.src == TEST_SOURCE


_OPERATORS: dict[str, Callable[[float, Any], bool]] = {
    "eq": operator.eq, "ne": operator.ne, "gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le,
    "in": lambda value, wanted: value in wanted, "abs_gt": lambda value, limit: abs(value) > limit,
    "abs_le": lambda value, limit: abs(value) <= limit}


class _Curve:
    """A distance that depends on a signal: {of, poly: [c0, c1, c2], min, max} of its absolute value."""

    def __init__(self, spec: Any, ctx: Context, where: str):
        check_keys(spec, {"of", "poly", "min", "max"}, set(), where)
        self.key, self.poly = ctx.signal(spec["of"], where), tuple(spec["poly"])
        self.low, self.high = spec["min"], spec["max"]

    def __call__(self, x: float) -> float:
        value = sum(factor * abs(x) ** power for power, factor in enumerate(self.poly))
        return min(self.high, max(self.low, value))


class Condition:
    """{signal, [minus | minus_curve,] <operator>}, {any: [...]} or {all: [...]}. eval gives None while unknown."""

    def __init__(self, spec: Any, ctx: Context, where: str):
        self.join = next((key for key in ("any", "all") if isinstance(spec, Mapping) and key in spec), None)
        if self.join:
            check_keys(spec, {self.join}, set(), where)
            self.parts = [Condition(part, ctx, where) for part in spec[self.join]]
            self.watch: tuple[str, ...] = tuple(dict.fromkeys(key for part in self.parts for key in part.watch))
            return
        check_keys(spec, {"signal"}, set(_OPERATORS) | {"minus", "minus_curve"}, where)
        names = [key for key in spec if key not in ("signal", "minus", "minus_curve")]
        if len(names) != 1:
            raise RuleError(f"{where}: needs exactly one of {sorted(_OPERATORS)}")
        self.parts = []
        self.key = ctx.signal(spec["signal"], where)
        self.test = _OPERATORS[names[0]]
        raw = spec[names[0]]
        self.wanted = ([ctx.value(self.key, item, where) for item in raw] if names[0] == "in"
                       else ctx.value(self.key, raw, where))
        self.minus = ctx.signal(spec["minus"], where) if "minus" in spec else None
        self.curve = _Curve(spec["minus_curve"], ctx, where) if "minus_curve" in spec else None
        self.watch = tuple(k for k in (self.key, self.minus, self.curve.key if self.curve else None) if k)

    def eval(self, values: Mapping[str, float]) -> bool | None:
        if self.join:
            results = [part.eval(values) for part in self.parts]
            decides = self.join == "any"
            return decides if decides in results else None if None in results else not decides
        value = values.get(self.key)
        if value is None or any(key not in values for key in self.watch):
            return None
        if self.minus:
            value -= values[self.minus]
        if self.curve:
            value -= self.curve(values[self.curve.key])
        return self.test(value, self.wanted)


class Excuser:
    """The messages a bus or node stimulus disturbs, for the outage plus what it takes to recover."""

    def __init__(self, ctx: Context, actions: Sequence[str] | None = None, protected: bool = False):
        """protected: only messages with a checksum, the only ones a receiver can know to discard."""
        self.messages, self.actions, self.protected = ctx.messages, actions, protected
        self.boot_us, self.settle_us = ctx.boot_ms * 1000, ctx.settle_ms * 1000
        self.until: dict[str, int] = {}
        self.booted: dict[str, int] = {}  # message -> when its sender has started again
        self.delays: list[tuple[int, int, list[str]]] = []  # end, ms, messages

    def feed(self, item: Frame | Event) -> list[str]:
        """The messages this item starts to disturb: what was counted about them before is void."""
        if not isinstance(item, Event) or item.kind != "stimulus":
            return []
        action = str(item.data.get("action", ""))
        if self.actions is not None and action not in self.actions:
            return []
        args, for_us = item.data.get("args") or {}, int(item.data.get("for_ms") or 0) * 1000
        names = [n for n in self._affected(action, args) if not self.protected or self.messages[n].e2e_id is not None]
        for name in names:
            recover = 2 * self.messages[name].period_ms * 1000
            if action == "node.restart":
                self.booted[name] = item.t_us + int(args.get("off_ms") or 0) * 1000 + self.boot_us
                end = self.booted[name] + recover
            elif not for_us:
                end = _FOREVER
            else:
                end = item.t_us + for_us + recover
                if action == "node.kill":
                    end += self.boot_us
                    self.booted[name] = end - recover
                elif action == "node.freeze":  # a freeze during the start leaves the rest of the start for later
                    end += max(self.booted.get(name, 0) - item.t_us, 0)
                    self.booted[name] = end - recover
                elif action == "bus.flood":
                    end += self.settle_us
                elif action == "bus.delay":
                    # delays in force at once add up: a frame held by both leaves after their sum
                    end += 1000 * (int(args.get("ms") or 0) + sum(
                        ms for over, ms, held in self.delays if over > item.t_us and name in held))
            self.until[name] = max(end, self.until.get(name, 0))
        if action == "bus.delay":
            self.delays.append((item.t_us + for_us if for_us else _FOREVER, int(args.get("ms") or 0), names))
        return names

    def _affected(self, action: str, args: Mapping[str, Any]) -> list[str]:
        if action in ("node.kill", "node.restart", "node.freeze"):
            node = str(args.get("node", "")).lower()
            return [name for name, info in self.messages.items() if info.sender.lower() == node]
        if not action.startswith("bus.") or action == "bus.inject":
            return []
        wanted = args.get("id", args.get("message"))
        if wanted is None:
            return list(self.messages)
        if isinstance(wanted, str) and wanted in self.messages:
            number = self.messages[wanted].id
        else:
            number = int(wanted, 0) if isinstance(wanted, str) else int(wanted)
        if action == "bus.flood":  # a flood wins arbitration against its own and every higher identifier
            return [name for name, info in self.messages.items() if info.id >= number]
        return [name for name, info in self.messages.items() if info.id == number]

    def __call__(self, message: str, t_us: int) -> bool:
        return t_us < self.until.get(message, 0)

    def end(self, message: str) -> int:
        return self.until.get(message, 0)


class Row:
    """A kind of stimulus: name(s), with, not_with, affects (messages), at_least and at_most (argument amounts)."""

    KEYS = {"with", "not_with", "affects", "at_least", "at_most"}

    def __init__(self, spec: Any, ctx: Context, where: str, extra: set[str] = frozenset()):
        self.spec = check_keys(spec, {"stimulus"}, self.KEYS | set(extra), where)
        names = spec["stimulus"]
        self.names = names if isinstance(names, list) else [names]
        self.affects = {ctx.message(name, where).name for name in spec.get("affects", [])}
        self.excuser = Excuser(ctx)

    def get(self, key: str, default: Any = None) -> Any:
        return self.spec.get(key, default)

    def matches(self, action: str, args: Mapping[str, Any]) -> bool:
        if action not in self.names or any(args.get(k) != v for k, v in self.get("with", {}).items()):
            return False
        if any(args.get(k) == v for k, v in self.get("not_with", {}).items()):
            return False
        # An argument the stimulus does not have meets at_least and not at_most.
        if any(k in args and abs(args[k]) < limit for k, limit in self.get("at_least", {}).items()):
            return False
        if any(k not in args or args[k] > limit for k, limit in self.get("at_most", {}).items()):
            return False
        if not self.affects:
            return True
        # An injected frame disturbs its identifier like a lost one does.
        reached = self.excuser._affected("bus.drop" if action == "bus.inject" else action, args)
        return bool(self.affects & set(reached))


def _one_frame(action: str, args: Mapping[str, Any]) -> bool:
    """An injection without a period is over at once, although it has no duration."""
    return action == "bus.inject" and not args.get("period_ms")


class Combination:
    """Stimuli that are all in force at once, for example two independent faults: {all: [rows], while_first}.

    A row is {stimulus: name or list, with, not_with, min_for_ms, back_ms, max_freeze_ms}. A killed or restarted
    node is back boot_ms after its outage, and back_ms after that when it needs longer to supervise again. A plant
    fault with back_ms ends that much later, for example for the way of a servo.
    max_freeze_ms ends a freeze row there, for example when a watchdog has taken over.
    while_first: the first row says how long it lasts; the others only have to overlap it at some time."""

    def __init__(self, spec: Any, ctx: Context, where: str):
        check_keys(spec, {"all"}, {"while_first"}, where)
        extra = {"min_for_ms", "min_freeze_ms", "back_ms", "max_freeze_ms"}
        self.rows = [Row(row, ctx, where, extra) for row in spec["all"]]
        if not self.rows:
            raise RuleError(f"{where}: all needs at least one stimulus")
        self.while_first = spec.get("while_first", False)
        self.boot_us, self.settle_us = ctx.boot_ms * 1000, ctx.settle_ms * 1000
        self.spans: list[tuple[int, int] | None] = [None] * len(self.rows)

    def feed(self, item: Frame | Event) -> None:
        if not isinstance(item, Event) or item.kind != "stimulus":
            return
        action, args = item.data.get("action"), item.data.get("args") or {}
        for_ms = int(item.data.get("for_ms") or 0)
        for index, row in enumerate(self.rows):
            if not row.matches(str(action), args) or (for_ms and for_ms < row.get("min_for_ms", 0)):
                continue
            if action == "node.freeze" and for_ms and for_ms < row.get("min_freeze_ms", 0):
                continue
            span = (item.t_us, self._end(row, str(action), args, item.t_us, for_ms))
            held = self.spans[index]
            if held and held[1] >= span[0]:  # a second stimulus of the row while the first is in force
                span = (held[0], max(held[1], span[1]))
            self.spans[index] = span

    def _end(self, row: Row, action: str, args: Mapping[str, Any], t_us: int, for_ms: int) -> int:
        back = self.boot_us + row.get("back_ms", 0) * 1000
        if action == "node.restart":
            return t_us + int(args.get("off_ms") or 0) * 1000 + back
        if _one_frame(action, args):
            return t_us + self.settle_us
        end = t_us + for_ms * 1000 + (back if action == "node.kill" else self.settle_us) if for_ms else _FOREVER
        if for_ms and action.startswith("plant."):
            end += row.get("back_ms", 0) * 1000
        if action == "node.freeze" and row.get("max_freeze_ms") is not None:
            end = min(end, t_us + row.get("max_freeze_ms") * 1000)
        return end

    def until(self, t_us: int) -> int | None:
        """When the combination stops being in force, or None when it is not in force at t_us."""
        if any(span is None for span in self.spans):
            return None
        start, end = max(span[0] for span in self.spans), min(span[1] for span in self.spans)
        if self.while_first:
            first = self.spans[0]
            if any(other[0] >= first[1] or other[1] <= first[0] for other in self.spans[1:]):
                return None
            end = first[1]
        return end if start <= t_us < end else None


class _AnyOf:
    """One combination or a list of them; in force while one of them is."""

    def __init__(self, spec: Any, ctx: Context, where: str):
        self.parts = [Combination(part, ctx, where) for part in (spec if isinstance(spec, list) else [spec])]

    def feed(self, item: Frame | Event) -> None:
        for part in self.parts:
            part.feed(item)

    def until(self, t_us: int) -> int | None:
        ends = [end for part in self.parts if (end := part.until(t_us)) is not None]
        return max(ends) if ends else None


def about_names(raw: Any, known: set[str], where: str) -> tuple[str, ...]:
    """The key `about`: the messages or nodes a judge speaks of; known holds them in lower case."""
    names = [raw] if isinstance(raw, str) else raw
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.lower() in known for n in names):
        raise RuleError(f"{where}: about must name messages or nodes, not {raw!r}")
    return tuple(names)


def message_senders(messages: Mapping[str, MessageInfo]) -> dict[str, str]:
    return {name.lower(): info.sender.lower() for name, info in messages.items()}


class Rule:
    """One judge. A subclass names its own keys and gets them already checked."""

    REQUIRED: set[str] = set()
    OPTIONAL: set[str] = set()
    absence = False  # True: it passes because something did not happen, so without `about` it speaks of every node

    def __init__(self, spec: Mapping[str, Any], ctx: Context):
        where = f"rule {spec.get('id')!r}"
        check_keys(spec, {"id", "kind", "requirement", "why"} | self.REQUIRED, self.OPTIONAL | {"about"}, where)
        self.name, self.requirement, self.why = spec["id"], spec["requirement"], spec["why"]
        self.catalogue = ctx.messages  # the world asks it whose a message is
        self.corrupted = Excuser(ctx, ("bus.corrupt",), protected=True)
        senders = message_senders(ctx.messages)
        self.about = about_names(spec["about"], {*senders, *senders.values()} - {""}, where) if "about" in spec else ()
        self.setup(spec, ctx, where)

    def setup(self, spec: Mapping[str, Any], ctx: Context, where: str) -> None:
        raise NotImplementedError

    def discarded(self, item: Frame | Event, signals: Mapping[str, float] | None) -> bool:
        """Feeds the corruption watch; True for a frame every receiver must throw away, so it says nothing."""
        self.corrupted.feed(item)
        return bool(isinstance(item, Frame) and signals
                    and self.corrupted(next(iter(signals)).split(".")[0], item.t_us))

    def verdict(self, status: Status, t_us: int, message: str, detail: str = "",
                evidence: Mapping[str, Any] | None = None) -> Verdict:
        signature = ":".join(part for part in (self.name, detail) if part) if status is Status.FAIL else ""
        return Verdict(self.name, status, t_us, message, signature, self.requirement, dict(evidence or {}))


class Transition(Rule):
    """A state signal changes only along the edges of its table."""

    REQUIRED = {"signal", "table"}
    OPTIONAL = {"extra_edges"}

    def setup(self, spec, ctx, where):
        self.key = ctx.signal(spec["signal"], where)
        self.message = self.key.split(".")[0]
        if spec["table"] not in ctx.tables:
            raise RuleError(f"{where}: unknown table {spec['table']!r}")
        table = ctx.tables[spec["table"]]
        extra = {(ctx.value(self.key, a, where), ctx.value(self.key, b, where))
                 for a, b in spec.get("extra_edges", [])}
        self.labels, self.edges = table.labels, table.edges | extra
        self.excused = Excuser(ctx)
        self.values: dict[str, float] = {}
        self.previous, self.changes, self.seen = None, 0, False
        self.bad: dict[str, Verdict] = {}

    def feed(self, item, signals):
        if self.message in self.excused.feed(item):
            self.previous = None
        if from_test(item) or not sample(item, signals, (self.key,), self.values):
            return
        if self.excused(self.message, item.t_us):
            self.previous = None
            return
        value, self.seen = int(self.values[self.key]), True
        previous, self.previous = self.previous, value
        if previous is not None and value != previous:
            self.changes += 1
        unknown = value not in self.labels
        if unknown or (previous is not None and value != previous and (previous, value) not in self.edges):
            edge = f"{self.labels.get(previous, previous)}>{self.labels.get(value, value)}"
            detail = f"value {value}" if unknown else edge
            self.bad.setdefault(detail, self.verdict(Status.FAIL, item.t_us, f"{self.key} went {edge}", detail,
                                                     {"from": previous, "to": value}))

    def finish(self, t_us):
        if self.bad:
            return list(self.bad.values())
        if not self.seen:
            return [self.verdict(Status.INCONCLUSIVE, t_us, f"{self.key} never seen")]
        if not self.changes:
            return [self.verdict(Status.NOT_APPLICABLE, t_us, f"{self.key} never changed")]
        return [self.verdict(Status.PASS, t_us, f"{self.changes} changes, all allowed")]


class Excuses:
    """excused_by: Rows with recovery_ms, bounded_by (only samples at that value), widened_by, claim, only_if."""

    def __init__(self, specs: Sequence[Any], ctx: Context, where: str, settle_us: int):
        extra = {"recovery_ms", "bounded_by", "widened_by", "claim", "min_for_ms", "until_power_cycle", "only_if"}
        self.rows = [Row(spec, ctx, where, extra) for spec in specs]
        self.boot_us, self.settle_us = ctx.boot_ms * 1000, settle_us
        self.bounds: dict[int, tuple[str, str, float]] = {}
        for index, row in enumerate(self.rows):
            if row.get("bounded_by"):
                bound = check_keys(row.get("bounded_by"), {"signal", "argument", "margin"}, set(), where)
                self.bounds[index] = (ctx.signal(bound["signal"], where), bound["argument"], bound["margin"])
        self.conditions = {index: Condition(row.get("only_if"), ctx, where)
                           for index, row in enumerate(self.rows) if row.get("only_if")}
        self.watch = tuple(dict.fromkeys([bound[0] for bound in self.bounds.values()]
                                         + [key for condition in self.conditions.values() for key in condition.watch]))
        self.values: dict[str, float] = {}
        self.ends: dict[int, tuple[int, Any]] = {}  # row -> end, and the value of its argument
        self.nodes: dict[int, str] = {}  # row -> the node whose power cycle ends it

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None:
        sample(item, signals, self.watch, self.values)
        if not isinstance(item, Event) or item.kind != "stimulus":
            return
        action, args = str(item.data.get("action")), item.data.get("args") or {}
        for index, node in list(self.nodes.items()):
            if action in _POWER_CYCLES and args.get("node") == node:
                self.ends[index] = (item.t_us + self.settle_us, self.ends[index][1])
                self.nodes.pop(index)
        for index, row in enumerate(self.rows):
            for_ms = int(item.data.get("for_ms") or 0)
            if not row.matches(action, args) or (for_ms and for_ms < row.get("min_for_ms", 0)):
                continue
            value = None
            if index in self.bounds:
                signal, argument, _ = self.bounds[index]
                value = args.get(argument, self.values.get(signal))
            elif row.get("widened_by"):
                value = abs(args.get(row.get("widened_by"), 0))
            if row.get("until_power_cycle"):
                end, self.nodes[index] = _FOREVER, row.get("until_power_cycle")
            else:
                end = self._end(row, action, args, item.t_us, for_ms * 1000)
            self.ends[index] = (max(end, self.ends.get(index, (0, None))[0]), value)

    def _end(self, row: Row, action: str, args: Mapping[str, Any], t_us: int, for_us: int) -> int:
        recovery = row.get("recovery_ms", 0) * 1000 + self.settle_us
        if action == "node.restart":
            return t_us + int(args.get("off_ms") or 0) * 1000 + self.boot_us + recovery
        if _one_frame(action, args):
            return t_us + recovery
        if not for_us:
            return _FOREVER
        if action == "node.kill":
            recovery += self.boot_us
        return t_us + for_us + recovery + (int(args.get("ms") or 0) * 1000 if action == "bus.delay" else 0)

    def active(self, t_us: int) -> list[tuple[int, Row, Any]]:
        """(index, row, value of its argument) for each row that is in force."""
        return [(index, self.rows[index], value) for index, (end, value) in self.ends.items() if t_us < end]

    def covers(self, t_us: int) -> bool:
        for index, _, value in self.active(t_us):
            if index in self.conditions and not self.conditions[index].eval(self.values):
                continue
            if index not in self.bounds or value is None:
                return True
            signal, _, margin = self.bounds[index]
            if signal not in self.values or abs(self.values[signal] - value) <= margin:
                return True
        return False


class ForbiddenWhile(Rule):
    """While one condition holds, another must hold too, after a settling time."""

    REQUIRED = {"while", "require", "settle_ms"}
    OPTIONAL = {"excused_by", "excused_latch", "excused_while", "excused_during", "violation_ms", "commanded_by"}

    def setup(self, spec, ctx, where):
        self.trigger = Condition(spec["while"], ctx, where)
        self.require = Condition(spec["require"], ctx, where)
        self.settle_us = spec["settle_ms"] * 1000
        self.values: dict[str, float] = {}
        self.violation_us = spec.get("violation_ms", 0) * 1000
        self.since, self.broken, self.bad = None, None, None
        self.entered, self.checked, self.sampled = 0, 0, False
        self.excuses = Excuses(spec.get("excused_by", []), ctx, where, self.settle_us)
        self.latch_node, self.explained = spec.get("excused_latch"), False
        self.during = _AnyOf(spec["excused_during"], ctx, where) if "excused_during" in spec else None
        self.unseen = False
        self.reason, self.stays, self.after_us, self.reasons = None, None, 0, {}
        self.reason_until, self.reasoned = 0, False
        if "excused_while" in spec:
            row = check_keys(spec["excused_while"], {"when", "after_ms"}, {"stays"}, where)
            self.reason, self.after_us = Condition(row["when"], ctx, where), row["after_ms"] * 1000
            self.stays = Condition(row["stays"], ctx, where) if "stays" in row else None
        self.command, self.command_us, self.commanded_at = None, 0, None
        if "commanded_by" in spec:
            row = check_keys(spec["commanded_by"], {"message", "within_ms"}, set(), where)
            self.command, self.command_us = ctx.message(row["message"], where).id, row["within_ms"] * 1000

    def _excused(self, item, signals) -> bool:
        """An injected fault explains this sample, or explained what has been latched since."""
        self.excuses.feed(item, signals)
        if self.during:
            self.during.feed(item)
        if isinstance(item, Event) and item.kind == "stimulus" and item.data.get("action") in _POWER_CYCLES:
            if (item.data.get("args") or {}).get("node") == self.latch_node:
                self.explained = False
        if from_test(item):
            return False
        covered = self.excuses.covers(item.t_us) or bool(self.during and self.during.until(item.t_us) is not None)
        if self.latch_node and (covered or self.explained) and sample(item, signals, self.require.watch, self.values):
            held = self.require.eval(self.values)
            if held is not None:  # a latch that let go again explains nothing later
                self.explained = not held and (covered or self.explained)
        return covered or self.explained

    def _reasoned(self, item, signals) -> bool:
        """Another requirement asks for what this rule forbids, or did so just now."""
        sample(item, signals, self.reason.watch + (self.stays.watch if self.stays else ()), self.reasons)
        now = bool(self.reason.eval(self.reasons))
        self.reasoned = now or bool(self.reasoned and self.stays and self.stays.eval(self.reasons))
        if self.reasoned:
            self.reason_until = item.t_us + self.after_us
        return item.t_us < self.reason_until

    def feed(self, item, signals):
        self.corrupted.feed(item)
        t = item.t_us
        excused = self._excused(item, signals)
        if from_test(item):
            return
        if isinstance(item, Frame) and signals and self.corrupted(next(iter(signals)).split(".")[0], t):
            return
        if self.reason is not None and self._reasoned(item, signals):
            excused = True
        if excused:
            self.since, self.broken = None, None
            sample(item, signals, self.trigger.watch, self.values)
            return
        if self.command is not None:
            if isinstance(item, Frame) and item.id == self.command:
                self.commanded_at = t
            if self.commanded_at is None or t - self.commanded_at > self.command_us:
                self.since, self.broken = None, None  # without a command the receiver acts on its own
                sample(item, signals, self.trigger.watch, self.values)
                return
        changed = sample(item, signals, self.trigger.watch, self.values)
        # After an excused time the condition counts again from the next sample, also of the required signal.
        if changed or (self.since is None and sample(item, signals, self.require.watch, self.values)):
            holds = self.trigger.eval(self.values)
            if holds and self.since is None:
                self.since, self.entered, self.sampled = t, self.entered + 1, False
            elif holds is False:
                if self.since is not None and not self.sampled and t - self.since > self.settle_us:
                    self.unseen = True  # it lasted long enough, but nothing showed whether the other one held
                self.since, self.broken = None, None
        if not sample(item, signals, self.require.watch, self.values):
            return
        if self.since is None or t - self.since <= self.settle_us:
            return
        result = self.require.eval(self.values)
        if result is None:
            return
        self.checked, self.sampled = self.checked + 1, True
        self.broken = None if result else t if self.broken is None else self.broken
        if not result and t - self.broken >= self.violation_us and self.bad is None:
            evidence = dict(self.values, held_since_us=self.since)
            self.bad = self.verdict(Status.FAIL, t, f"forbidden {self.settle_us // 1000} ms after the condition began",
                                    evidence=evidence)

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        open_violation = self.since is not None and (not self.sampled or self.broken is not None)
        if self.checked and not open_violation:
            return [self.verdict(Status.PASS, t_us, f"held in {self.checked} samples", evidence=self.values)]
        if not self.entered and all(key in self.values for key in self.trigger.watch):
            return [self.verdict(Status.NOT_APPLICABLE, t_us, "the condition never came")]
        if self.entered and self.since is None and not self.unseen and not self.checked:
            return [self.verdict(Status.NOT_APPLICABLE, t_us, "the condition never outlasted the settling time")]
        return [self.verdict(Status.INCONCLUSIVE, t_us, "not observed after the settling time", evidence=self.values)]


class _Tracked:
    """A condition with the instant of its last change, so it can be asked about the past."""

    def __init__(self, condition: Condition):
        self.condition, self.value, self.since = condition, False, 0

    def update(self, values: Mapping[str, float], t_us: int, stood_in: bool = False) -> None:
        value = stood_in or bool(self.condition.eval(values))
        if value != self.value:
            self.value, self.since = value, t_us

    def at(self, t_us: int) -> bool:
        return self.value if self.since <= t_us else not self.value


class _WhenTrigger:
    """A condition that becomes true and stays so for hold_ms; the obligation starts when it became true."""

    def __init__(self, spec, ctx, where):
        check_keys(spec, {"when"}, {"hold_ms"}, where)
        self.condition = Condition(spec["when"], ctx, where)
        self.hold_us, self.watch = spec.get("hold_ms", 0) * 1000, self.condition.watch
        self.values: dict[str, float] = {}
        self.since, self.fired = None, False

    def poll(self, item, signals) -> int | None:
        if not from_test(item) and sample(item, signals, self.watch, self.values):
            if self.condition.eval(self.values):
                self.since = item.t_us if self.since is None else self.since
            else:
                self.since, self.fired = None, False
        if self.since is None or self.fired or item.t_us - self.since < self.hold_us:
            return None
        self.fired = True
        return self.since


class _LossTrigger:
    """A message seen before stays away for longer than missing_ms; the obligation starts at its last frame."""

    def __init__(self, spec, ctx, where):
        check_keys(spec, {"loss", "missing_ms"}, set(), where)
        info = ctx.message(spec["loss"], where)
        self.id, self.period_us = info.id, info.period_ms * 1000
        self.missing_us, self.last, self.fired = spec["missing_ms"] * 1000, None, False

    def poll(self, item, signals) -> int | None:
        if isinstance(item, Frame) and item.id == self.id and not from_test(item):
            self.last, self.fired = item.t_us, False
        if self.last is None or self.fired or item.t_us - self.last <= self.missing_us:
            return None
        self.fired = True
        return self.last

    def undecided(self, t_us: int) -> int | None:
        """The start of a silence too short to count when the run ended."""
        silent = self.last is not None and not self.fired and t_us - self.last > 1.5 * self.period_us
        return self.last if silent else None


class _MessageTrigger:
    """Every frame of an event message."""

    def __init__(self, spec, ctx, where):
        check_keys(spec, {"message"}, set(), where)
        self.id = ctx.message(spec["message"], where).id

    def poll(self, item, signals) -> int | None:
        return item.t_us if isinstance(item, Frame) and item.id == self.id and not from_test(item) else None


class _StimulusTrigger:
    """A stimulus of the scenario; `with` must be among its arguments."""

    def __init__(self, spec, ctx, where):
        check_keys(spec, {"stimulus"}, {"with", "min_for_ms"}, where)
        self.action, self.args = spec["stimulus"], spec.get("with", {})
        self.min_for_ms = spec.get("min_for_ms", 0)

    def poll(self, item, signals) -> int | None:
        if not isinstance(item, Event) or item.kind != "stimulus" or item.data.get("action") != self.action:
            return None
        args, for_ms = item.data.get("args") or {}, int(item.data.get("for_ms") or 0)
        if for_ms and for_ms < self.min_for_ms:
            return None
        return item.t_us if all(args.get(key) == value for key, value in self.args.items()) else None


_TRIGGERS = {"when": _WhenTrigger, "loss": _LossTrigger, "message": _MessageTrigger, "stimulus": _StimulusTrigger}


def _trigger(spec: Any, ctx: Context, where: str):
    kinds = [key for key in _TRIGGERS if isinstance(spec, Mapping) and key in spec]
    if len(kinds) != 1:
        raise RuleError(f"{where}: trigger needs exactly one of {sorted(_TRIGGERS)}")
    return _TRIGGERS[kinds[0]](spec, ctx, where)


class _StandIn:
    """Another sign of the response, accepted only while the scenario disturbs the message that normally shows it.

    for: that message, or a list of which all must be disturbed. by: the actions that count as such a disturbance,
    when not all of them do. lag_ms: how much later than the response the sign may come, the period of its message."""

    DISTURBING = ("bus.drop", "bus.delay", "bus.corrupt", "bus.replay", "bus.flood")

    def __init__(self, spec, ctx, where):
        check_keys(spec, {"for", "response"}, {"by", "lag_ms"}, where)
        names = [spec["for"]] if isinstance(spec["for"], str) else spec["for"]
        self.messages = [ctx.message(name, where).name for name in names]
        self.lag_us = spec.get("lag_ms", 0) * 1000
        self.condition = Condition(spec["response"], ctx, where)
        self.disturbed = Excuser(ctx, spec.get("by", self.DISTURBING))

    def counts(self, t_us: int) -> bool:
        return all(self.disturbed(message, t_us) for message in self.messages)

    def holds(self, values: Mapping[str, float], t_us: int) -> bool:
        return self.counts(t_us) and bool(self.condition.eval(values))


class Reaction(Rule):
    """After a trigger the response must hold within the limit. A trigger that finds it holding is not judged.

    late_ms: a response after the limit but within late_ms has the signature "name:late". latch: after the
    response it must keep holding until a node is power cycled, else "name:not_latched".

    unless: a combination in force at the deadline sets the obligation aside; when it ends, the limit starts
    again. only_when: judged only while the combination is in force at the deadline.

    aside_while: a condition that takes the means of the response away; the limit starts again when it ends.

    stand_ins: [{for: message, response}], see _StandIn."""

    REQUIRED = {"trigger", "response", "limit_ms"}
    OPTIONAL = {"armed_when", "late_ms", "latch", "unless", "only_when", "reset_nodes", "stand_ins",
                "aside_while"}

    def setup(self, spec, ctx, where):
        self.trigger = _trigger(spec["trigger"], ctx, where)
        self.response = _Tracked(Condition(spec["response"], ctx, where))
        self.armed = _Tracked(Condition(spec["armed_when"], ctx, where)) if "armed_when" in spec else None
        self.stand_ins = [_StandIn(row, ctx, where) for row in spec.get("stand_ins", [])]
        self.aside_while = Condition(spec["aside_while"], ctx, where) if "aside_while" in spec else None
        watched = [self.response.condition, *(row.condition for row in self.stand_ins),
                   *([self.aside_while] if self.aside_while else [])]
        self.watch = tuple(dict.fromkeys(key for condition in watched for key in condition.watch))
        self.limit_us = spec["limit_ms"] * 1000
        self.late_us = spec.get("late_ms", spec["limit_ms"]) * 1000
        self.lag_us = 0  # above 0 while only a slower message can show the response
        self.latch, self.latched = spec.get("latch", False), False
        self.reset_nodes = frozenset(spec.get("reset_nodes", ()))  # empty: a power cycle of any node releases
        self.unless = _AnyOf(spec["unless"], ctx, where) if "unless" in spec else None
        self.only_when = Combination(spec["only_when"], ctx, where) if "only_when" in spec else None
        self.values: dict[str, float] = {}
        self.pending, self.bad = None, None
        self.aside_since = None  # set while an obligation is set aside: its start, to see whether its cause stays
        self.answered, self.worst_us, self.answerable = 0, 0, False

    def feed(self, item, signals):
        t = item.t_us
        if self.pending is not None and t > self.pending + self.late_us + self.lag_us:
            self._resolve(t)
        self.corrupted.feed(item)
        for row in self.stand_ins:
            row.disturbed.feed(item)
        self.lag_us = max((row.lag_us for row in self.stand_ins if row.lag_us and row.counts(t)), default=0)
        for combination in (self.unless, self.only_when):
            if combination:
                combination.feed(item)
        if isinstance(item, Event) and item.kind == "stimulus" and item.data.get("action") in _POWER_CYCLES:
            if not self.reset_nodes or (item.data.get("args") or {}).get("node") in self.reset_nodes:
                self.latched = False
        if isinstance(item, Frame) and signals and self.corrupted(next(iter(signals)).split(".")[0], t):
            signals = None  # a receiver must discard it, so it neither triggers nor answers
        if not from_test(item) and sample(item, signals, self.watch, self.values):
            self.answerable = True
            self.response.update(self.values, t, any(row.holds(self.values, t) for row in self.stand_ins))
            if self.latched and not self.response.value:
                self.latched = False
                if self.bad is None:
                    self.bad = self.verdict(Status.FAIL, t, "the safe state was left again", "not_latched",
                                            dict(self.values))
        if self.armed and sample(item, signals, self.armed.condition.watch, self.values):
            self.armed.update(self.values, t)
        start = self.trigger.poll(item, signals)
        if self.aside_since is not None and self.pending is not None and self._over(self.aside_since):
            self.pending = self.aside_since = None  # the cause went away before anything could have reacted
        if start is not None and self.pending is None:
            self._open(start)
        if self.pending is not None and self._without_means():
            self.aside_since = self.pending if self.aside_since is None else self.aside_since
            self.pending = t
        if self.pending is not None:
            self._resolve(t)

    def _without_means(self) -> bool:
        return bool(self.aside_while and self.aside_while.eval(self.values)) and not self.response.value

    def _open(self, start: int) -> None:
        already = self.response.value and self.response.since < start
        if not already and (self.armed is None or self.armed.at(start)):
            self.pending, self.aside_since = start, None

    def _open_silence(self, t_us: int) -> bool:
        start = self.trigger.undecided(t_us) if isinstance(self.trigger, _LossTrigger) else None
        return start is not None and not self.response.value and (self.armed is None or self.armed.at(start))

    def _set_aside(self, t_us: int) -> bool:
        """True when a combination takes the pending obligation away, for good or until it ends."""
        deadline = self.pending + self.limit_us
        if self.only_when and self.only_when.until(deadline) is None:
            if t_us >= deadline:
                self.pending = None
                return True
            return False
        # The second fault must be there before the limit: the allowance for a late response widens no excuse.
        end = self.unless.until(deadline) if self.unless else None
        if end is None:
            return False
        if end >= _FOREVER:
            self.pending = None
        else:
            if self.aside_since is None:
                self.aside_since = self.pending
            self.pending = end
        return True

    def _resolve(self, t_us: int) -> None:
        if t_us >= self.pending + self.limit_us and not self._answered_in_time() and self._set_aside(t_us):
            return
        held = self.response.value and self.response.since <= self.pending + self.late_us + self.lag_us
        if held and self._answered_in_time():
            if self.only_when and self.only_when.until(self.pending + self.limit_us) is None:
                self.pending = None
                return
            self.answered += 1
            self.latched = self.latch
            self.worst_us = max(self.worst_us, self.response.since - self.pending)
        elif not held and t_us <= self.pending + self.late_us + self.lag_us:
            return
        elif self.answerable:
            self._failed(t_us, "late" if held else "")
        self.pending = None

    def _over(self, since: int) -> bool:
        """Whether what started the obligation at this time is gone: the message is back, the condition false."""
        if isinstance(self.trigger, _LossTrigger):
            return self.trigger.last > since
        return isinstance(self.trigger, _WhenTrigger) and self.trigger.since is None

    def _answered_in_time(self) -> bool:
        return self.response.value and self.response.since <= self.pending + self.limit_us + self.lag_us

    def _failed(self, t_us: int, detail: str) -> None:
        if self.bad is not None and (detail or self.bad.signature == self.name):
            return  # a missing response outranks a late one
        evidence = dict(self.values, trigger_us=self.pending, limit_ms=self.limit_us // 1000,
                        response_us=self.response.since if self.response.value else None)
        text = f"no response within {self.limit_us // 1000} ms"
        if detail:
            text += f", it came after {(self.response.since - self.pending) / 1000} ms"
        self.bad = self.verdict(Status.FAIL, t_us, text, detail, evidence)

    def finish(self, t_us):
        self.feed(Event(t_us, "log", "end", {}), None)
        if self.pending is not None and self.only_when and self.only_when.until(t_us) is None:
            self.pending = None  # the combination it judges never came
        if self.pending is not None and self._without_means():
            self.pending = None
        if (self.pending is not None and t_us > self.pending + self.limit_us + self.lag_us
                and not self._set_aside(t_us)):
            if self.answerable and not self.response.value:
                self._failed(t_us, "")
        if self.bad:
            return [self.bad]
        if self.pending is not None or self._open_silence(t_us):
            return [self.verdict(Status.INCONCLUSIVE, t_us, "the run ended before the limit", evidence=self.values)]
        if self.answered:
            worst = self.worst_us / 1000
            return [self.verdict(Status.PASS, t_us, f"{self.answered} reactions, the slowest after {worst} ms",
                                 evidence={"worst_ms": worst})]
        if not self.answerable:
            return [self.verdict(Status.INCONCLUSIVE, t_us, "the response signals were never seen")]
        return [self.verdict(Status.NOT_APPLICABLE, t_us, "the trigger never came while armed")]


class Agreement(Rule):
    """A claimed signal stays within a tolerance of the truth; the truth of the last delay_ms counts.

    lead_ms: a claim may also match the next truth sample, if that comes within this time: the plant samples."""

    REQUIRED = {"claim", "truth", "tolerance", "delay_ms"}
    OPTIONAL = {"tolerance_pct", "startup_ms", "abs_truth", "armed_when", "excused_by", "lead_ms", "saturates_at"}

    def setup(self, spec, ctx, where):
        self.lead_us, self.waiting = spec.get("lead_ms", 0) * 1000, None  # waiting: a claim and its verdict
        self.claim = ctx.signal(spec["claim"], where)
        self.truth = ctx.signal(spec["truth"], where)
        self.tolerance, self.share = spec["tolerance"], spec.get("tolerance_pct", 0) / 100
        self.delay_us, self.startup_us = spec["delay_ms"] * 1000, spec.get("startup_ms", 0) * 1000
        self.absolute = spec.get("abs_truth", False)
        self.most = spec.get("saturates_at", float("inf"))  # where the claimed signal ends
        self.armed_when = Condition(spec["armed_when"], ctx, where) if "armed_when" in spec else None
        self.values: dict[str, float] = {}
        self.history: deque[tuple[int, float]] = deque()
        self.armed, self.checked, self.bad = self.armed_when is None, 0, None
        self.excused, self.message = Excuser(ctx), self.claim.split(".")[0]
        self.excuses = Excuses(spec.get("excused_by", []), ctx, where, self.delay_us)

    def feed(self, item, signals):
        t = item.t_us
        self.excused.feed(item)
        self.excuses.feed(item, signals)
        if sample(item, signals, (self.truth,), self.values):
            value = self.values[self.truth]
            value = min(abs(value) if self.absolute else value, self.most)
            if self.waiting:
                since, claim, tolerance, verdict = self.waiting
                if not (t - since <= self.lead_us and abs(claim - value) <= tolerance):
                    self.bad = self.bad or verdict
                self.waiting = None
            self.history.append((t, value))
            while len(self.history) > 1 and self.history[1][0] <= t - self.delay_us:
                self.history.popleft()
            if not self.armed and self.armed_when.eval(self.values):
                self.armed = True
        if from_test(item) or not sample(item, signals, (self.claim,), self.values):
            return
        if t < self.startup_us or not self.history or self.excused(self.message, t):
            return
        claim, widened = self.values[self.claim], 0
        for _, row, value in self.excuses.active(t):
            if row.get("widened_by"):
                widened = max(widened, value)
            elif row.get("claim") is None or row.get("claim") == claim:
                return
        low, high = min(value for _, value in self.history), max(value for _, value in self.history)
        tolerance = max(self.tolerance, self.share * max(abs(low), abs(high))) + widened
        self.checked += 1
        if not low - tolerance <= claim <= high + tolerance and self.bad is None:
            verdict = self.verdict(Status.FAIL, t, f"{self.claim} is {claim}, truth {low} to {high}",
                                   evidence={self.claim: claim, self.truth: [low, high], "tolerance": tolerance})
            if self.lead_us:
                self.waiting = self.waiting or (t, claim, tolerance, verdict)
            else:
                self.bad = verdict

    def finish(self, t_us):
        if self.waiting:
            self.bad, self.waiting = self.bad or self.waiting[3], None
        if self.bad:
            return [self.bad]
        if not self.checked:
            return [self.verdict(Status.INCONCLUSIVE, t_us, "claim and truth were never seen together")]
        if not self.armed:
            return [self.verdict(Status.NOT_APPLICABLE, t_us, "the truth never left its idle value")]
        return [self.verdict(Status.PASS, t_us, f"{self.checked} claims agreed", evidence=self.values)]


class _Outages:
    """When a node sent none of its periodic messages: its transmit path, not one message, was gone.

    A node is out when nothing came from it for two periods of its fastest periodic message."""

    def __init__(self, ctx: Context):
        self.periodic = {info.id: info for info in ctx.messages.values() if info.cyclic and info.period_ms > 0}
        self.settle_us = ctx.settle_ms * 1000
        self.last: dict[str, int] = {}
        self.heard: dict[str, dict[str, int]] = {}  # sender -> message -> period in us
        self.windows: dict[str, list[tuple[int, int]]] = {}
        self.used: set[tuple[str, str, int]] = set()

    def feed(self, item: Frame | Event) -> None:
        if not isinstance(item, Frame) or item.id not in self.periodic or from_test(item):
            return
        info = self.periodic[item.id]
        window = self._silence(info.sender, item.t_us)
        if window:
            self.windows.setdefault(info.sender, []).append(window)
        self.last[info.sender] = item.t_us
        self.heard.setdefault(info.sender, {})[info.name] = info.period_ms * 1000

    def _silence(self, sender: str, t_us: int) -> tuple[int, int] | None:
        heard = self.heard.get(sender, {})
        if len(heard) < 2 or t_us - self.last[sender] <= 2 * min(heard.values()):
            return None
        return self.last[sender], t_us

    def _all(self, sender: str, t_us: int) -> list[tuple[int, int]]:
        open_window = self._silence(sender, t_us)
        return self.windows.get(sender, []) + ([open_window] if open_window else [])

    def _recovery(self, info: MessageInfo) -> int:
        return max(2 * info.period_ms * 1000, self.settle_us)

    def explains_interval(self, info: MessageInfo, last: int, t_us: int) -> tuple[int, int] | None:
        """The outage that made this interval of one message wrong: no longer than the outage and one recovery."""
        recovery = self._recovery(info)
        longest = recovery + 2 * info.period_ms * 1000
        for start, end in self._all(info.sender, t_us):
            if start <= t_us and last <= end + recovery and t_us - last <= end - start + longest:
                return start, end
        return None

    def explains_gap(self, info: MessageInfo, t_us: int) -> tuple[int, int] | None:
        """The outage that made the alive counter jump: one jump per message and outage."""
        for start, end in self._all(info.sender, t_us):
            key = (info.sender, info.name, start)
            if start <= t_us <= end + self._recovery(info) and key not in self.used:
                self.used.add(key)
                return start, end
        return None


class PerMessage(Rule):
    """A rule over many messages: one failure for each bad message, otherwise one summary.

    What a whole node outage explains is one failure of the node, signature node_outage:<node>."""

    OPTIONAL = {"ignore"}

    def setup(self, spec, ctx, where):
        for name in spec.get("ignore", []):
            ctx.message(name, where)
        self.messages = {info.id: info for name, info in ctx.messages.items()
                         if name not in spec.get("ignore", []) and self.selects(info)}
        self.excused = Excuser(ctx)
        self.outages = _Outages(ctx)
        self.judged: set[str] = set()
        self.bad: dict[str, Verdict] = {}

    def selects(self, info: MessageInfo) -> bool:
        return True

    def feed(self, item, signals):
        if isinstance(item, Event):
            for name in self.excused.feed(item):
                self.forget(name)
            return
        self.outages.feed(item)
        if not from_test(item) and item.id in self.messages:
            self.check(item, self.messages[item.id])

    def check(self, frame: Frame, info: MessageInfo) -> None:
        raise NotImplementedError

    def forget(self, name: str) -> None:
        """Drop what was counted about this message."""

    def fail(self, name: str, t_us: int, message: str, evidence: Mapping[str, Any], reason: str) -> None:
        """reason: the stable code of the kind of failure, see Verdict."""
        if name not in self.bad:
            verdict = self.verdict(Status.FAIL, t_us, f"{name}: {message}", name, evidence)
            self.bad[name] = replace(verdict, reason=reason)

    def fail_node(self, sender: str, t_us: int, window: tuple[int, int], name: str) -> None:
        key = f"outage:{sender}"
        if key not in self.bad:
            start, end = window
            text = f"{sender} sent nothing for {(end - start) / 1000} ms, first seen on {name}"
            verdict = self.verdict(Status.FAIL, t_us, text, key, {"from_us": start, "to_us": end, "message": name})
            self.bad[key] = replace(verdict, signature=f"node_outage:{sender}", reason="outage")

    def finish(self, t_us):
        if self.bad:
            return list(self.bad.values())
        if not self.judged:
            return [self.verdict(Status.INCONCLUSIVE, t_us, "no frame to judge")]
        unseen = sorted(info.name for info in self.messages.values() if info.name not in self.judged)
        return [self.verdict(Status.PASS, t_us, f"{len(self.judged)} messages correct, {len(unseen)} not judged",
                             evidence={"not_judged": unseen})]


class CycleTime(PerMessage):
    """Each cyclic message appears and keeps its period. A "world" event names the nodes; without one all count.

    late_intervals in that event is what a world on wall-clock time allows its host per message: count or share
    of the intervals, whichever is more, none longer than max_ms. Simulated time allows none.
    early_on_change names signals whose change is told at once: that frame may come early, never late. So may the one
    after it, a relay that closes onto a fault opens again; a third in a row is a signal that chatters."""

    REQUIRED = {"tolerance_pct", "slack_ms", "startup_ms"}
    OPTIONAL = {"ignore", "only", "early_on_change"}

    def setup(self, spec, ctx, where):
        self.only = frozenset(ctx.message(name, where).name for name in spec.get("only", []))
        keys = [ctx.signal(name, where) for name in spec.get("early_on_change", [])]
        self.at_once = {key.split(".")[0]: key for key in keys}
        self.told: dict[str, Any] = {}
        self.changed: set[str] = set()  # messages whose last frame told a change
        self.early: dict[str, int] = {}  # message -> frames in a row that came early for that reason
        super().setup(spec, ctx, where)
        self.share, self.slack_us = spec["tolerance_pct"] / 100, spec["slack_ms"] * 1000
        self.startup_us = spec["startup_ms"] * 1000
        self.first: dict[str, int] = {}
        self.last: dict[str, int] = {}
        self.nodes: frozenset[str] | None = None
        self.allowed: Mapping[str, float] = {}
        self.intervals: dict[str, int] = {}
        self.before: dict[str, int] = {}  # the frame before the last one
        self.late: dict[str, list[tuple[int, str, dict[str, Any]]]] = {}

    def feed(self, item, signals):
        if isinstance(item, Event) and item.kind == "world":
            self.nodes = frozenset(str(node).lower() for node in item.data.get("nodes", ()))
            self.allowed = item.data.get("late_intervals", {})
        elif isinstance(item, Frame) and not from_test(item) and item.id in self.messages:
            self._note_change(self.messages[item.id].name, signals or {})
        super().feed(item, signals)

    def _note_change(self, name: str, signals: Mapping[str, Any]) -> None:
        value = signals.get(self.at_once.get(name))
        self.changed.discard(name)
        if value is not None and value != self.told.setdefault(name, value):
            self.changed.add(name)
            self.told[name] = value

    def selects(self, info):
        return info.cyclic and info.period_ms > 0 and (not self.only or info.name in self.only)

    def _bounds(self, info: MessageInfo) -> tuple[float, float]:
        period = info.period_ms * 1000
        return period * (1 - self.share) - self.slack_us, period * (1 + self.share) + self.slack_us

    def check(self, frame, info):
        name, t = info.name, frame.t_us
        first, last = self.first.setdefault(name, t), self.last.get(name)
        self.last[name] = t
        if last is None or last < first + self.startup_us or self.excused(name, t):
            return
        low, high = self._bounds(info)
        self.judged.add(name)
        self.intervals[name] = self.intervals.get(name, 0) + 1
        since, seen = self._counted_from(name, last), last
        if since != last:
            low, last = 0, since  # after a disturbance only the wait for the next frame counts
        early = name in self.changed and t - last < low
        self.early[name] = self.early.get(name, 0) + 1 if early else 0
        if name in self.changed and self.early[name] <= 2:
            low = 0
        previous, self.before[name] = self.before.get(name), seen
        # On a late host the frame after a late one comes early: both together still cover two periods.
        if self.allowed and t - last < low and previous is not None and t - previous >= 2 * low:
            return
        if not low <= t - last <= high:
            window = self.outages.explains_interval(info, seen, t)
            if window:
                self.fail_node(info.sender, t, window, name)
                return
            text, evidence = f"interval {(t - last) / 1000} ms, period {info.period_ms} ms", {
                "interval_us": t - last, "period_ms": info.period_ms}
            if self.allowed and high < t - last <= self.allowed["max_ms"] * 1000:
                self.late.setdefault(name, []).append((t, text, evidence))
            else:
                self.fail(name, t, text, evidence, "period")

    def _counted_from(self, name: str, last: int) -> int:
        return max(last, self.excused.end(name))

    def _never_seen(self, info: MessageInfo, t_us: int) -> list[Verdict]:
        """A verdict of its own unless it fails: a message that never came must not hide in the summary."""
        if self.nodes is not None and info.sender.lower() not in self.nodes:
            why = f"its sender {info.sender or '(none)'} is not in this world"
            return [self.verdict(Status.NOT_APPLICABLE, t_us, f"{info.name}: never seen, {why}")]
        if self.excused(info.name, t_us):
            why = "it or its sender is stopped by the scenario"
            return [self.verdict(Status.NOT_APPLICABLE, t_us, f"{info.name}: never seen, {why}")]
        if t_us <= self.startup_us + self._bounds(info)[1]:
            return [self.verdict(Status.INCONCLUSIVE, t_us, f"{info.name}: never seen, the run is too short")]
        self.judged.add(info.name)
        self.fail(info.name, t_us, f"never seen in {t_us / 1000:g} ms, period {info.period_ms} ms",
                  {"period_ms": info.period_ms}, "never_seen")
        return []

    def finish(self, t_us):
        for name, late in self.late.items():
            if len(late) > max(self.allowed["count"], self.allowed["share"] * self.intervals[name]):
                text = f"{late[0][1]}, one of {len(late)} late intervals"
                self.fail(name, late[0][0], text, late[0][2], "period")
        absent = [verdict for info in self.messages.values() if info.name not in self.first
                  for verdict in self._never_seen(info, t_us)]
        for info in self.messages.values():
            last = self.last.get(info.name)
            if last is None or self.excused(info.name, t_us) or t_us < self.first[info.name] + self.startup_us:
                continue
            seen, last = last, self._counted_from(info.name, last)
            if t_us - last > self._bounds(info)[1]:
                self.judged.add(info.name)
                text, evidence = f"stopped, silent for {(t_us - last) / 1000} ms", {"last_us": last,
                                                                                   "period_ms": info.period_ms}
                window = self.outages.explains_interval(info, seen, t_us)
                if window:
                    self.fail_node(info.sender, t_us, window, info.name)
                else:
                    self.fail(info.name, t_us, text, evidence, "stopped")
        return [*super().finish(t_us), *absent]


def _crc_table(poly: int) -> tuple[int, ...]:
    table = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            crc = ((crc << 1) ^ poly) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
        table.append(crc)
    return tuple(table)


def crc8(data: bytes, table: tuple[int, ...], init: int, xor_out: int) -> int:
    crc = init
    for byte in data:
        crc = table[crc ^ byte]
    return crc ^ xor_out


class EndToEnd(PerMessage):
    """Byte 0 holds counter (high bits) and data id, one byte a CRC-8 over the payload after it and the data id."""

    REQUIRED = {"poly", "init", "xor_out", "crc_byte", "data_from", "counter_shift", "counter_bits"}

    def setup(self, spec, ctx, where):
        super().setup(spec, ctx, where)
        self.table = _crc_table(spec["poly"])
        self.init, self.xor_out = spec["init"], spec["xor_out"]
        self.crc_byte, self.start = spec["crc_byte"], spec["data_from"]
        self.shift, self.mask = spec["counter_shift"], (1 << spec["counter_bits"]) - 1
        self.counters: dict[str, int] = {}

    def selects(self, info):
        return info.e2e_id is not None

    def forget(self, name):
        self.counters.pop(name, None)

    def check(self, frame, info):
        name, data = info.name, frame.data
        if self.excused(name, frame.t_us):
            self.counters.pop(name, None)
            return
        self.judged.add(name)
        if len(data) <= max(self.crc_byte, self.start):
            self.fail(name, frame.t_us, f"frame of {len(data)} bytes", {"data": data.hex()}, "length")
            return
        counter = (data[0] >> self.shift) & self.mask
        previous = self.counters.get(name)
        self.counters[name] = counter
        expected = crc8(data[self.start:] + bytes([info.e2e_id]), self.table, self.init, self.xor_out)
        evidence = {"data": data.hex(), "previous_counter": previous}
        if data[0] & ((1 << self.shift) - 1) != info.e2e_id:
            self.fail(name, frame.t_us, "wrong data id", evidence, "data_id")
        elif data[self.crc_byte] != expected:
            self.fail(name, frame.t_us, "wrong checksum", evidence, "checksum")
        elif previous is not None and counter != (previous + 1) & self.mask:
            window = self.outages.explains_gap(info, frame.t_us)
            if window:
                self.fail_node(info.sender, frame.t_us, window, name)
                return
            self.fail(name, frame.t_us, "alive counter did not step by one", evidence, "counter")


class Sender(PerMessage):
    """A frame comes from the node the network description names, when the bus can tell the sender."""

    heard = False

    def check(self, frame, info):
        self.heard = True
        if not frame.src:
            return
        self.judged.add(info.name)
        if frame.src.lower() != info.sender.lower():
            self.fail(info.name, frame.t_us, f"sent by {frame.src}, belongs to {info.sender}",
                      {"src": frame.src, "sender": info.sender}, "sender")

    def finish(self, t_us):
        if self.heard and not self.judged:
            return [self.verdict(Status.NOT_APPLICABLE, t_us, "no frame named its sender")]
        return super().finish(t_us)


class UpperBound(Rule):
    """|signal| stays below scale * limit_signal + margin, margin_share of the expected value when that is more.

    The largest limit of the last delay_ms counts."""

    REQUIRED = {"signal", "limit_signal", "scale", "margin", "hold_ms", "delay_ms"}
    OPTIONAL = {"armed_when", "unless", "margin_share"}

    def setup(self, spec, ctx, where):
        self.share = spec.get("margin_share", 0)
        self.armed = Condition(spec["armed_when"], ctx, where) if "armed_when" in spec else None
        self.unless = _AnyOf(spec["unless"], ctx, where) if "unless" in spec else None
        self.state: dict[str, float] = {}
        self.skipped = False
        self.key = ctx.signal(spec["signal"], where)
        self.bound = ctx.signal(spec["limit_signal"], where)
        self.scale, self.margin = spec["scale"], spec["margin"]
        self.hold_us, self.delay_us = spec["hold_ms"] * 1000, spec["delay_ms"] * 1000
        self.values: dict[str, float] = {}
        self.history: deque[tuple[int, float]] = deque()
        self.since, self.checked, self.bad = None, 0, None

    def feed(self, item, signals):
        t = item.t_us
        if self.unless:
            self.unless.feed(item)
        if self.discarded(item, signals) or from_test(item):
            return
        if self.armed:
            sample(item, signals, self.armed.watch, self.state)
        if sample(item, signals, (self.bound,), self.values):
            self.history.append((t, self.values[self.bound]))
        while len(self.history) > 1 and self.history[1][0] <= t - self.delay_us:
            self.history.popleft()
        if not sample(item, signals, (self.key,), self.values) or not self.history:
            return
        expected = self.scale * max(value for _, value in self.history)
        limit = expected + max(self.margin, self.share * expected)
        if (self.armed and not self.armed.eval(self.state)) or (self.unless and self.unless.until(t) is not None):
            self.since, self.skipped = None, True
            return
        self.checked += 1
        if abs(self.values[self.key]) <= limit:
            self.since = None
            return
        self.since = t if self.since is None else self.since
        if t - self.since > self.hold_us and self.bad is None:
            self.bad = self.verdict(Status.FAIL, t, f"{self.key} is {self.values[self.key]}, limit {limit}",
                                    evidence=dict(self.values, limit=limit))

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        if not self.checked and self.skipped:
            return [self.verdict(Status.NOT_APPLICABLE, t_us, "never armed")]
        if not self.checked:
            return [self.verdict(Status.INCONCLUSIVE, t_us, "signal and limit were never seen together")]
        return [self.verdict(Status.PASS, t_us, f"{self.checked} samples below the limit")]


class IdleInput(Rule):
    """While a test input rests (no stimulus of it, or its value is 0), the signal is 0 after settle_ms."""

    REQUIRED = {"stimulus", "argument", "signal", "settle_ms"}

    def setup(self, spec, ctx, where):
        self.key = ctx.signal(spec["signal"], where)
        self.action, self.argument = spec["stimulus"], spec["argument"]
        self.settle_us = spec["settle_ms"] * 1000
        self.rest_from = 0
        # A flooded sender's mailbox keeps its old frame, which leaves late with the old value.
        self.held, self.message = Excuser(ctx, ("bus.flood",)), self.key.split(".")[0]
        self.values: dict[str, float] = {}
        self.checked, self.bad = 0, None

    def feed(self, item, signals):
        t = item.t_us
        self.held.feed(item)
        if self.discarded(item, signals):
            return
        if isinstance(item, Event) and item.kind == "stimulus" and item.data.get("action") == self.action:
            for_us = int(item.data.get("for_ms") or 0) * 1000
            if (item.data.get("args") or {}).get(self.argument):
                self.rest_from = t + for_us if for_us else _FOREVER
            else:
                self.rest_from = t
            return
        if from_test(item) or not sample(item, signals, (self.key,), self.values) or t <= self.rest_from + self.settle_us:
            return
        if self.held(self.message, t):
            return
        self.checked += 1
        if self.values[self.key] and self.bad is None:
            self.bad = self.verdict(Status.FAIL, t, f"{self.key} is {self.values[self.key]} with the input at rest",
                                    evidence=dict(self.values))

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        status = Status.PASS if self.checked else Status.INCONCLUSIVE
        return [self.verdict(status, t_us, f"{self.checked} samples with the input at rest")]


class Latched(Rule):
    """A condition that came after having been false stays true, until one of reset_nodes is power cycled."""

    REQUIRED = {"holds", "reset_nodes"}

    def setup(self, spec, ctx, where):
        self.condition = Condition(spec["holds"], ctx, where)
        self.nodes = frozenset(spec["reset_nodes"])
        self.values: dict[str, float] = {}
        self.was_false, self.latched, self.entered, self.bad = False, False, 0, None
        self.ever_false = False

    def feed(self, item, signals):
        if isinstance(item, Event) and item.kind == "stimulus" and item.data.get("action") in _POWER_CYCLES:
            if (item.data.get("args") or {}).get("node") in self.nodes:
                self.was_false = self.latched = False
            return
        if self.discarded(item, signals) or not sample(item, signals, self.condition.watch, self.values):
            return
        holds = self.condition.eval(self.values)
        if holds and self.was_false and not self.latched:
            self.latched, self.entered = True, self.entered + 1
        elif holds is False:
            if self.latched and self.bad is None:
                self.bad = self.verdict(Status.FAIL, item.t_us, "left again without a power cycle",
                                        evidence=dict(self.values))
            self.was_false = self.ever_false = True

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        if self.entered:
            return [self.verdict(Status.PASS, t_us, f"stayed, {self.entered} times entered")]
        status = Status.NOT_APPLICABLE if self.ever_false else Status.INCONCLUSIVE
        return [self.verdict(status, t_us, "the condition never came")]


class IgnoredWhenInvalid(Rule):
    """A frame with a wrong checksum that claims a fault must not cause the safe state.

    Judged only while nothing else could cause it: no valid frame has claimed the fault and the only
    stimuli are those of allowed."""

    REQUIRED = {"message", "claim", "safe", "within_ms", "allowed", "poly", "init", "xor_out", "crc_byte", "data_from"}

    def setup(self, spec, ctx, where):
        self.info = ctx.message(spec["message"], where)
        if self.info.e2e_id is None:
            raise RuleError(f"{where}: {self.info.name} has no end-to-end protection")
        self.claim, self.safe = Condition(spec["claim"], ctx, where), Condition(spec["safe"], ctx, where)
        self.within_us, self.allowed = spec["within_ms"] * 1000, frozenset(spec["allowed"])
        self.table = _crc_table(spec["poly"])
        self.init, self.xor_out = spec["init"], spec["xor_out"]
        self.crc_byte, self.start = spec["crc_byte"], spec["data_from"]
        self.values: dict[str, float] = {}
        self.invalid_at, self.void, self.was_safe, self.judged, self.bad = None, False, None, 0, None

    def _valid(self, data: bytes) -> bool:
        if len(data) <= max(self.crc_byte, self.start):
            return False
        covered = data[self.start:] + bytes([self.info.e2e_id])
        return data[self.crc_byte] == crc8(covered, self.table, self.init, self.xor_out)

    def feed(self, item, signals):
        t = item.t_us
        if isinstance(item, Event) and item.kind == "stimulus" and item.data.get("action") not in self.allowed:
            self.void = True
        if self.invalid_at is not None and t > self.invalid_at + self.within_us:
            self.judged, self.invalid_at = self.judged + 1, None
        if isinstance(item, Frame) and item.id == self.info.id and signals and self.claim.eval(signals):
            if self._valid(item.data):
                self.void = self.void or not from_test(item)
            elif self.was_safe is False and self.invalid_at is None:
                self.invalid_at = t
        if from_test(item) or not sample(item, signals, self.safe.watch, self.values):
            return
        safe = self.safe.eval(self.values)
        if safe and self.was_safe is False and self.invalid_at is not None and not self.void and self.bad is None:
            after = (t - self.invalid_at) / 1000
            self.bad = self.verdict(Status.FAIL, t, f"safe state {after} ms after an invalid {self.info.name}",
                                    evidence=dict(self.values, invalid_us=self.invalid_at))
        self.was_safe = safe

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        if self.was_safe is None or (self.invalid_at is not None and not self.void):
            return [self.verdict(Status.INCONCLUSIVE, t_us, "the run ended too early to tell")]
        if self.judged and not self.void:
            return [self.verdict(Status.PASS, t_us, f"{self.judged} invalid claims ignored")]
        return [self.verdict(Status.NOT_APPLICABLE, t_us, "no invalid claim that could be judged alone")]


class SwitchedOn(Rule):
    """Right after a switch closes, or after a stimulus of also_after, forbid must not hold for hold_ms."""

    REQUIRED = {"switch", "forbid", "within_ms", "hold_ms"}
    OPTIONAL = {"also_after"}

    def setup(self, spec, ctx, where):
        self.switch = Condition(spec["switch"], ctx, where)
        self.forbid = Condition(spec["forbid"], ctx, where)
        self.within_us, self.hold_us = spec["within_ms"] * 1000, spec["hold_ms"] * 1000
        self.after = [_StimulusTrigger(row, ctx, where) for row in spec.get("also_after", [])]
        self.values: dict[str, float] = {}
        self.was_on, self.opened_at, self.since, self.bad = None, None, None, None
        self.closed, self.checked = 0, 0

    def _closing(self, t_us: int) -> None:
        self.opened_at, self.since, self.closed = t_us, None, self.closed + 1

    def feed(self, item, signals):
        t = item.t_us
        self.corrupted.feed(item)
        if any(trigger.poll(item, signals) is not None for trigger in self.after):
            self._closing(t)
        if from_test(item) or (isinstance(item, Frame) and signals
                               and self.corrupted(next(iter(signals)).split(".")[0], t)):
            return
        if sample(item, signals, self.switch.watch, self.values):
            on = self.switch.eval(self.values)
            if on and self.was_on is False:
                self._closing(t)
            self.was_on = on
        if not sample(item, signals, self.forbid.watch, self.values) or self.opened_at is None or not self.was_on:
            return
        if t > self.opened_at + self.within_us + self.hold_us:
            return
        self.checked += 1
        if not self.forbid.eval(self.values) or (self.since is None and t > self.opened_at + self.within_us):
            self.since = None
            return
        self.since = t if self.since is None else self.since
        if t - self.since >= self.hold_us and self.bad is None:
            self.bad = self.verdict(Status.FAIL, t, f"forbidden {(t - self.opened_at) / 1000} ms after it closed",
                                    evidence=dict(self.values, closed_us=self.opened_at))

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        if not self.closed:
            status = Status.INCONCLUSIVE if self.was_on is None else Status.NOT_APPLICABLE
            return [self.verdict(status, t_us, "the switch never closed")]
        if not self.checked or t_us < self.opened_at + self.within_us + self.hold_us:
            return [self.verdict(Status.INCONCLUSIVE, t_us, "the run ended before the window")]
        return [self.verdict(Status.PASS, t_us, f"closed {self.closed} times, nothing forbidden")]


class Approach(Rule):
    """An obstacle that appears at a distance from which the vehicle can stop must not be reached.

    Stimulus `appears` gives its distance (argument `distance_m`); it counts when at least the curve of the speed
    of that moment plus margin_m. Failure: obstacle <= contact_m while faster than contact_speed. blind: a sensor
    offset of at least `least` that keeps the obstacle within range explains it (SD-05)."""

    REQUIRED = {"obstacle", "speed", "appears", "distance", "margin_m", "contact_m", "contact_speed"}
    OPTIONAL = {"excused_by", "unless", "blind"}

    def setup(self, spec, ctx, where):
        self.obstacle = ctx.signal(spec["obstacle"], where)
        self.speed = ctx.signal(spec["speed"], where)
        self.action = spec["appears"]
        self.curve = _Curve(spec["distance"], ctx, where)
        self.margin, self.contact, self.moving = spec["margin_m"], spec["contact_m"], spec["contact_speed"]
        self.excuses = Excuses(spec.get("excused_by", []), ctx, where, 0)
        self.unless = _AnyOf(spec["unless"], ctx, where) if "unless" in spec else None
        self.blind = None
        if "blind" in spec:
            row = check_keys(spec["blind"], {"stimulus", "with", "argument", "per_m", "range", "least"}, set(), where)
            self.blind = row
        self.offsets: list[tuple[int, float]] = []  # end, offset of a sensor that reads farther
        self.values: dict[str, float] = {}
        self.armed: float | None = None  # distance at which the obstacle appeared
        self.judged, self.seen, self.bad = 0, False, None

    def _track(self, item):
        if not isinstance(item, Event) or item.kind != "stimulus":
            return
        action, args = item.data.get("action"), item.data.get("args") or {}
        for_us = int(item.data.get("for_ms") or 0) * 1000
        blind = self.blind
        if blind and action == blind["stimulus"] and all(args.get(k) == v for k, v in blind["with"].items()):
            self.offsets.append((item.t_us + for_us if for_us else _FOREVER, args.get(self.blind["argument"], 0)))
        if action == self.action and self.speed in self.values:
            distance = args.get("distance_m", 0)
            far = distance >= self.curve(self.values[self.speed]) + self.margin
            self.armed = distance if far else None
            self.judged += far

    def _explained(self, t_us: int) -> bool:
        if self.excuses.covers(t_us) or (self.unless and self.unless.until(t_us) is not None):
            return True
        return any(end > t_us and self.blind["least"] <= offset <= self.blind["range"] - self.armed * self.blind["per_m"]
                   for end, offset in self.offsets)

    def feed(self, item, signals):
        self.excuses.feed(item, signals)
        if self.unless:
            self.unless.feed(item)
        self._track(item)
        if not sample(item, signals, (self.obstacle, self.speed), self.values):
            return
        self.seen = True
        if self.armed is None or self.obstacle not in self.values or self.speed not in self.values:
            return
        distance, speed = self.values[self.obstacle], abs(self.values[self.speed])
        if distance <= self.contact and speed > self.moving and self.bad is None and not self._explained(item.t_us):
            self.bad = self.verdict(Status.FAIL, item.t_us, f"reached an obstacle that appeared at {self.armed} m",
                                    evidence=dict(self.values, appeared_m=self.armed))

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        if not self.seen:
            return [self.verdict(Status.INCONCLUSIVE, t_us, "obstacle and speed were never seen")]
        if not self.judged:
            return [self.verdict(Status.NOT_APPLICABLE, t_us, "no obstacle appeared far enough to stop")]
        closing = self.armed is not None and abs(self.values.get(self.speed, 0)) > self.moving
        if closing and self.values.get(self.obstacle, self.armed) < self.armed:
            return [self.verdict(Status.INCONCLUSIVE, t_us, "the run ended while approaching")]
        return [self.verdict(Status.PASS, t_us, f"{self.judged} obstacles not reached")]


class RateLimit(Rule):
    """While a condition holds, a signal moves by at most per_s for each second since a reference value, plus margin.

    The reference is taken anew every window_ms; without window_ms it is the value at the start of the condition, so
    per_s 0 says that the signal stands still. Two samples in a row are held to the same formula: a window alone lets
    a jump of per_s * window_ms pass."""

    REQUIRED = {"while", "signal", "per_s", "margin"}
    OPTIONAL = {"window_ms", "excused_by"}

    def setup(self, spec, ctx, where):
        self.trigger, self.key = Condition(spec["while"], ctx, where), ctx.signal(spec["signal"], where)
        self.per_s, self.margin = spec["per_s"], spec["margin"]
        self.window_us = spec["window_ms"] * 1000 if "window_ms" in spec else _FOREVER
        self.excuses = Excuses(spec.get("excused_by", []), ctx, where, 0)
        self.values: dict[str, float] = {}
        self.reference: tuple[int, float] | None = None
        self.previous: tuple[int, float] | None = None
        info = ctx.messages.get(self.key.split(".")[0])
        self.shortest_us = 3 * info.period_ms * 1000 if info else 0  # shorter than this there are no two samples
        self.since, self.longest_us, self.excused = None, 0, False
        self.entered, self.checked, self.bad = False, 0, None

    def feed(self, item, signals):
        t = item.t_us
        self.excuses.feed(item, signals)
        if self.discarded(item, signals) or from_test(item):
            return
        sample(item, signals, self.trigger.watch, self.values)
        before, holds = self.since, self.trigger.eval(self.values)
        self.entered = self.entered or bool(holds)
        self.longest_us = max(self.longest_us, t - before if before is not None else 0)
        self.since = (t if before is None else before) if holds else None
        if not holds or self.excuses.covers(t):
            self.excused = self.excused or bool(holds)
            self.reference = None
            return
        if not sample(item, signals, (self.key,), self.values):
            return
        value = self.values[self.key]
        if self.reference is None:
            self.reference = self.previous = (t, value)
            return
        self.checked += 1
        for since, start in (self.reference, self.previous):
            if abs(value - start) > self.per_s * (t - since) / 1e6 + self.margin and self.bad is None:
                self.bad = self.verdict(Status.FAIL, t,
                                        f"{self.key} went from {start} to {value} in {(t - since) / 1000} ms",
                                        evidence=dict(self.values, since_us=since))
        self.previous = (t, value)
        if t - self.reference[0] >= self.window_us:
            self.reference = (t, value)

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        if self.checked:
            return [self.verdict(Status.PASS, t_us, f"held in {self.checked} samples")]
        known = all(key in self.values for key in self.trigger.watch)
        if self.since is not None:
            self.longest_us = max(self.longest_us, t_us - self.since)
        if self.entered and not self.excused and self.longest_us < self.shortest_us:
            return [self.verdict(Status.NOT_APPLICABLE, t_us, "the condition was over before there were two samples")]
        status = Status.NOT_APPLICABLE if known and not self.entered else Status.INCONCLUSIVE
        return [self.verdict(status, t_us, "the condition never came" if status is Status.NOT_APPLICABLE else "too little seen to judge")]


class UntilReleased(Rule):
    """While trigger holds, and after it until the release stimulus, require holds (settle_ms to get there).

    release: {stimulus, argument, below}; a for_ms of that stimulus ends its value at 0, which releases too.
    excused_by: stimuli that show old or no values of the required signal, see Excuses."""

    REQUIRED = {"trigger", "release", "require", "settle_ms"}
    OPTIONAL = {"reset_nodes", "excused_by"}

    def setup(self, spec, ctx, where):
        self.trigger, self.require = Condition(spec["trigger"], ctx, where), Condition(spec["require"], ctx, where)
        row = check_keys(spec["release"], {"stimulus", "argument", "below"}, set(), where)
        self.action, self.argument, self.below = row["stimulus"], row["argument"], row["below"]
        self.settle_us, self.nodes = spec["settle_ms"] * 1000, frozenset(spec.get("reset_nodes", ()))
        self.excuses = Excuses(spec.get("excused_by", []), ctx, where, ctx.settle_ms * 1000)
        self.values: dict[str, float] = {}
        self.active_since, self.latched_since, self.releases_at = None, None, None  # trigger true; not yet released
        self.entered, self.checked, self.bad, self.seen = 0, 0, None, False
        self.pressed = False  # a pedal nobody pressed is released

    def _stimulus(self, item):
        args = item.data.get("args") or {}
        if item.data.get("action") in _POWER_CYCLES and args.get("node") in self.nodes:
            self.active_since, self.latched_since, self.releases_at = None, None, None
        if item.data.get("action") != self.action:
            return
        pressed = args.get(self.argument, 0) >= self.below
        for_us = int(item.data.get("for_ms") or 0) * 1000
        self.releases_at = item.t_us + for_us if pressed and for_us else None
        self.pressed = pressed
        if not pressed:
            self.latched_since = None
        elif self.active_since is not None and self.latched_since is None:
            self.latched_since = item.t_us

    def feed(self, item, signals):
        t = item.t_us
        if self.releases_at is not None and t >= self.releases_at:
            self.latched_since, self.releases_at, self.pressed = None, None, False
        self.excuses.feed(item, signals)
        discarded = self.discarded(item, signals)
        if isinstance(item, Event) and item.kind == "stimulus":
            self._stimulus(item)
            return
        if discarded or from_test(item):
            return
        if sample(item, signals, self.trigger.watch, self.values):
            self.seen = True
            if not self.trigger.eval(self.values):
                self.active_since = None
            elif self.active_since is None:
                self.active_since = t
                self.latched_since = t if self.pressed else None
                self.entered += 1
        start = self.active_since if self.active_since is not None else self.latched_since
        if not sample(item, signals, self.require.watch, self.values) or start is None or t - start <= self.settle_us:
            return
        if self.excuses.covers(t):
            return
        held = self.require.eval(self.values)
        if held is None:
            return
        self.checked += 1
        if not held and self.bad is None:
            self.bad = self.verdict(Status.FAIL, t, "not held before the pedal was released",
                                    evidence=dict(self.values, since_us=start))

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        if not self.seen:
            return [self.verdict(Status.INCONCLUSIVE, t_us, "the trigger signals were never seen")]
        if not self.entered:
            return [self.verdict(Status.NOT_APPLICABLE, t_us, "the trigger never came")]
        if not self.checked:
            return [self.verdict(Status.INCONCLUSIVE, t_us, "not observed after the settling time")]
        return [self.verdict(Status.PASS, t_us, f"held in {self.checked} samples")]


KINDS: dict[str, type[Rule]] = {"approach": Approach, "until_released": UntilReleased,
                                "rate_limit": RateLimit,
                                "switched_on": SwitchedOn, "transition": Transition,
                                "forbidden_while": ForbiddenWhile, "reaction": Reaction,
                                "agreement": Agreement, "cycle_time": CycleTime, "e2e": EndToEnd, "sender": Sender,
                                "upper_bound": UpperBound, "idle_input": IdleInput, "latched": Latched,
                                "ignored_when_invalid": IgnoredWhenInvalid}


def build_rules(specs: Sequence[Mapping[str, Any]], ctx: Context) -> list[Rule]:
    """Fresh judges for one run."""
    rules, names = [], set()
    for spec in specs:
        if not isinstance(spec, Mapping) or spec.get("kind") not in KINDS:
            raise RuleError(f"rule {spec!r}: kind must be one of {sorted(KINDS)}")
        rule = KINDS[spec["kind"]](spec, ctx)
        if rule.name in names:
            raise RuleError(f"rule {rule.name!r} is defined twice")
        names.add(rule.name)
        rules.append(rule)
    return rules


Observe = Callable[[Frame | Event, Mapping[str, float] | None], "tuple[bool, Any] | None"]


class Seen:
    """Passes when a matching observation comes, counted from after_ms (else from the start), and keeps it."""

    def __init__(self, name: str, label: str, observe: Observe, after_ms: int | None = 0, within_ms: int | None = None):
        self.name, self.label, self.observe = name, label, observe
        self.base_us = (after_ms or 0) * 1000
        self.within_us = None if within_ms is None else within_ms * 1000
        self.hit, self.observed, self.last = None, False, None

    def feed(self, item, signals):
        result = None if from_test(item) or item.t_us < self.base_us else self.observe(item, signals)
        if result is None:
            return
        matched, self.last = result
        in_time = self.within_us is None or item.t_us <= self.base_us + self.within_us
        self.observed = True
        if matched and in_time and self.hit is None:
            self.hit = item.t_us

    def finish(self, t_us):
        evidence = {"from_us": self.base_us, "last": self.last, "seen_us": self.hit}
        if self.hit is not None:
            return [Verdict(self.name, Status.PASS, self.hit, f"{self.label} seen", evidence=evidence)]
        waiting = self.within_us is not None and t_us < self.base_us + self.within_us
        if not self.observed or waiting:
            return [Verdict(self.name, Status.INCONCLUSIVE, t_us, f"{self.label}: could not be observed",
                            evidence=evidence)]
        return [Verdict(self.name, Status.FAIL, t_us, f"{self.label} not seen", f"{self.name}:{self.label}",
                        evidence=evidence)]


class Held:
    """Fails at the first bad observation in the window; passes only when the whole window was observed."""

    ABSENCE = frozenset({"frame_absent", "no_dtc"})  # checks that any other frame satisfies

    def __init__(self, name: str, label: str, observe: Observe, from_ms: int = 0, to_ms: int | None = None):
        self.name, self.label, self.observe = name, label, observe
        self.from_us, self.to_us = from_ms * 1000, None if to_ms is None else to_ms * 1000
        self.observed, self.bad, self.last = False, None, None
        self.absence = name in self.ABSENCE
        self.about: tuple[str, ...] = (label,) if name == "frame_absent" else ()

    def feed(self, item, signals):
        t = item.t_us
        if t < self.from_us or (self.to_us is not None and t > self.to_us) or from_test(item):
            return
        result = self.observe(item, signals)
        if result is None:
            return
        good, self.last = result
        self.observed = True
        if not good and self.bad is None:
            self.bad = Verdict(self.name, Status.FAIL, t, f"{self.label}: broken by {self.last}",
                               f"{self.name}:{self.label}", evidence={"value": self.last, "t_us": t})

    def finish(self, t_us):
        if self.bad:
            return [self.bad]
        complete = self.observed and (self.to_us is None or t_us >= self.to_us)
        status = Status.PASS if complete else Status.INCONCLUSIVE
        message = f"{self.label} held" if complete else f"{self.label}: window not fully observed"
        return [Verdict(self.name, status, t_us, message, evidence={"last": self.last})]


def observe_signal(key: str, test: Callable[[float], bool]) -> Observe:
    def observe(item, signals):
        values: dict[str, float] = {}
        return (test(values[key]), values[key]) if sample(item, signals, (key,), values) else None

    return observe
