# SPDX-License-Identifier: Apache-2.0
"""A world that runs at wall-clock pace on its own thread; the last seconds of its stream are kept for viewing."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from xil.contract import Event, Frame, RunResult, Stimulus
from xil.monitor.view import Collector
from xil.scenario import MAX_DURATION_MS, Scenario
from xil.world import Manifest, World

TICK_S = 0.02
MAX_CATCH_UP_US = 500_000


class WindowSink:
    """A Sink that keeps the last window_s seconds."""

    def __init__(self, window_s: float):
        self.window_us = int(window_s * 1e6)
        self.lock = threading.Lock()
        self.collector = Collector()
        self._pruned_us = 0

    def begin(self, info: Mapping[str, Any]) -> None:
        with self.lock:
            self.collector = Collector()
            self._pruned_us = 0

    def feed(self, item: Frame | Event, signals: Mapping[str, float] | None) -> None:
        with self.lock:
            self.collector.feed(item, signals)
            if item.t_us - self._pruned_us > 1_000_000 and item.t_us > self.window_us:
                self.collector.prune(item.t_us - self.window_us)
                self._pruned_us = item.t_us

    def end(self, result: RunResult) -> None:
        """The session keeps the result."""

    def view(self, wanted: list[str], limit: int) -> dict[str, Any]:
        with self.lock:
            return self.collector.view(wanted, limit)


@dataclass
class _Command:
    stimulus: Stimulus
    done: threading.Event = field(default_factory=threading.Event)
    error: str = ""


def stimulus_of(action: str, args: Mapping[str, Any]) -> Stimulus:
    """The argument for_ms is the stimulus duration, not an argument of the action."""
    rest = {key: value for key, value in args.items() if key != "for_ms"}
    return Stimulus(action, rest, int(args.get("for_ms", 0)))


class LiveSession:
    """One live world. The thread owns the world; other threads send stimuli through a queue."""

    def __init__(self, manifest: Manifest, window_s: float = 30.0):
        self.manifest = manifest
        self.sink = WindowSink(window_s)
        self.state = "starting"
        self.message = ""
        self.actions: dict[str, Any] = {}
        self.verdicts: list[dict[str, Any]] = []
        self._commands: queue.Queue[_Command] = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="xil-live", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            with World(self.manifest, sinks=[self.sink]) as world:
                self._loop(world)
        except Exception as exc:  # noqa: BLE001 - whatever stops the world is shown on the page
            self.state, self.message = "error", f"{type(exc).__name__}: {exc}"
        finally:
            self._refuse_pending()

    def _loop(self, world: World) -> None:
        scenario = Scenario("live", MAX_DURATION_MS)
        world.open(scenario)
        space = world.profile.action_space()
        self.actions = {name: dict(args) for name, args in space.items() if name in world.capabilities}
        self.state = "running"
        started = time.monotonic()
        while not self._stop.is_set() and world.now_us < MAX_DURATION_MS * 1000:
            self._serve(world)
            due = min(int((time.monotonic() - started) * 1e6), MAX_DURATION_MS * 1000)
            if due > world.now_us:
                world.advance(min(due, world.now_us + MAX_CATCH_UP_US))
            self._stop.wait(TICK_S)
        result = world.finish(scenario)
        self.verdicts = [{"oracle": v.oracle, "status": v.status.value, "t_us": v.t_us, "message": v.message,
                          "requirement": v.requirement} for v in result.verdicts]
        self.state = "stopped"

    def _serve(self, world: World) -> None:
        while not self._commands.empty():
            command = self._commands.get()
            try:
                world.apply(command.stimulus)
            except Exception as exc:  # noqa: BLE001 - a refused stimulus is an answer, the world goes on
                command.error = f"{type(exc).__name__}: {exc}"
            command.done.set()

    def _refuse_pending(self) -> None:
        while not self._commands.empty():
            command = self._commands.get()
            command.error = "the world has stopped"
            command.done.set()

    def apply(self, action: str, args: Mapping[str, Any]) -> str:
        """Apply one stimulus of the action space; returns "" or why it was not applied."""
        if self.state != "running":
            return f"the world is {self.state}"
        if action not in self.actions:
            return f"this world has no action {action!r}"
        try:
            command = _Command(stimulus_of(action, args))
        except (TypeError, ValueError) as exc:
            return str(exc)
        self._commands.put(command)
        if not command.done.wait(5.0):
            return "the world did not answer in 5 s"
        return command.error

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10.0)

    def snapshot(self, wanted: list[str], limit: int = 600) -> dict[str, Any]:
        view = self.sink.view(wanted, limit)
        if self.state == "stopped":
            view["verdicts"] = self.verdicts
        return {"state": self.state, "message": self.message, "world": self.manifest.name, "actions": self.actions,
                "view": view}
