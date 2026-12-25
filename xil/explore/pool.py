# SPDX-License-Identifier: Apache-2.0
"""Spawned worker processes; a worker that hangs or dies is replaced and its job is handed back."""

from __future__ import annotations

import multiprocessing
import os
import signal
import time
from multiprocessing.connection import wait
from typing import Any

from xil import registry
from xil.explore import worker

START_TIMEOUT_S = 120.0
MAX_START_FAILURES = 3

Events = list[tuple[str, dict[str, Any], Any]]


class PoolError(RuntimeError):
    """Workers cannot be started."""


def unfinished(job: dict[str, Any]) -> list[dict[str, Any]]:
    """The scenarios of a job that have not given a result."""
    if job["kind"] == "branch":
        return [row for index, row in enumerate(job["scenarios"]) if index not in job["finished"]]
    return [job["scenario"]] if job["kind"] == "run" else []


def cpu_numbers() -> list[int]:
    if hasattr(os, "sched_getaffinity"):
        return sorted(os.sched_getaffinity(0))
    return list(range(os.cpu_count() or 1))


class Slot:
    def __init__(self, number: int, cpu: int):
        self.number, self.cpu = number, cpu
        self.process: Any = None
        self.pipe: Any = None
        self.ready = False
        self.job: dict[str, Any] | None = None
        self.deadline = 0.0
        self.since = 0.0
        self.runs = 0

    @property
    def state(self) -> str:
        if self.process is None:
            return "stopped"
        if self.job is None:
            return "idle" if self.ready else "starting"
        return "shrinking" if self.job["kind"] == "shrink" else "running"


class Pool:
    def __init__(self, count: int, manifest_path: str, store: str, run_timeout_s: float):
        self.context = multiprocessing.get_context("spawn")
        self.stop = self.context.Event()
        self.manifest_path, self.store, self.run_timeout_s = manifest_path, store, run_timeout_s
        cpus = cpu_numbers()
        self.slots = [Slot(number, cpus[number % len(cpus)]) for number in range(count)]
        self._start_failures = 0

    def _start(self, slot: Slot) -> None:
        slot.pipe, child = self.context.Pipe()
        parts = {kind: dict(table) for kind, table in registry._EXTRA.items() if table}
        slot.process = self.context.Process(
            target=worker.main, args=(child, self.stop, self.manifest_path, slot.cpu, self.store, parts))
        slot.process.start()
        child.close()
        slot.ready, slot.job = False, None
        slot.deadline = time.monotonic() + START_TIMEOUT_S

    def idle(self) -> list[Slot]:
        """Workers that wait for a job; missing workers are started."""
        for slot in self.slots:
            if slot.process is None:
                self._start(slot)
        return [slot for slot in self.slots if slot.ready and slot.job is None]

    def busy(self) -> list[Slot]:
        return [slot for slot in self.slots if slot.job is not None]

    def _limit(self, job: dict[str, Any]) -> float:
        return self.run_timeout_s + 2 * job["scenario"]["duration_ms"] / 1000

    def send(self, slot: Slot, job: dict[str, Any]) -> None:
        slot.job = job
        slot.since = time.monotonic()
        slot.deadline = slot.since + self._limit(job)
        try:
            slot.pipe.send(job)
        except OSError:
            slot.deadline = 0.0  # poll() sees the dead worker and hands the job back

    def poll(self, timeout: float) -> Events:
        """Finished jobs as ("done", job, result) or ("hang" | "died" | "error", job, detail)."""
        live = [slot for slot in self.slots if slot.process is not None]
        if not live:
            return []
        wait([slot.pipe for slot in live] + [slot.process.sentinel for slot in live], timeout)
        events: Events = []
        for slot in live:
            self._read(slot, events)
            if slot.process is None:
                continue
            if not slot.process.is_alive():
                self._lose(slot, "died", f"worker exit code {slot.process.exitcode}", events)
            elif (slot.job is not None or not slot.ready) and time.monotonic() > slot.deadline:
                self._lose(slot, "hang", "no answer within the time limit", events)
        return events

    def _read(self, slot: Slot, events: Events) -> None:
        while slot.process is not None:
            try:
                if not slot.pipe.poll():
                    return
                kind, payload = slot.pipe.recv()
            except (EOFError, OSError):
                slot.process.join(5)
                self._lose(slot, "died", f"worker exit code {slot.process.exitcode}", events)
                return
            if kind == "broken":
                raise PoolError(f"a worker cannot build the world:\n{payload}")
            if kind == "ready":
                slot.ready, self._start_failures = True, 0
            elif kind == "beat":
                slot.deadline = time.monotonic() + self._limit(slot.job)
            elif kind == "part":
                index, result = payload
                slot.job["finished"].add(index)
                slot.runs += 1
                slot.deadline = time.monotonic() + self._limit(slot.job)
                # repeated_us: simulated once for the kept world, so only its first result may count it
                repeated_us = slot.job["at_ms"] * 1000 if len(slot.job["finished"]) > 1 else 0
                events.append(("done", {"kind": "run", "scenario": slot.job["scenarios"][index], "branched": True,
                                        "repeated_us": repeated_us}, result))
            elif kind == "done" and slot.job["kind"] == "branch":
                events.append(("rest", slot.job, {}))  # what a stop left unrun
                slot.job = None
            else:
                events.append((kind, slot.job, payload))
                slot.runs += slot.job["kind"] == "run"
                slot.job = None

    def _lose(self, slot: Slot, kind: str, detail: str, events: Events) -> None:
        if slot.job is not None:
            # how a worker ended tells two crashes apart; a hang shows nothing that could
            cause = detail.removeprefix("worker ") if kind == "died" else ""
            events.append((kind, slot.job, {"type": kind, "detail": detail, "cause": cause}))
        elif not slot.ready:
            self._start_failures += 1
            if self._start_failures >= MAX_START_FAILURES:
                raise PoolError(f"workers do not start: {detail}")
        self._kill(slot)

    def _kill(self, slot: Slot) -> None:
        """End the worker and, where it leads its own process group, the programs it started."""
        if hasattr(os, "killpg"):
            try:
                os.killpg(slot.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        slot.process.kill()
        slot.process.join(10)
        slot.pipe.close()
        slot.process, slot.job, slot.ready = None, None, False

    def kill_busy(self) -> list[dict[str, Any]]:
        """Give up the jobs in flight and hand them back."""
        jobs = []
        for slot in self.busy():
            jobs.append(slot.job)
            self._kill(slot)
        return jobs

    def close(self) -> None:
        self.stop.set()
        for slot in self.slots:
            if slot.process is None:
                continue
            if slot.job is None:
                try:
                    slot.pipe.send(None)
                    slot.process.join(20)
                except OSError:
                    pass
            self._kill(slot)
