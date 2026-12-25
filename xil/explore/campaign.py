# SPDX-License-Identifier: Apache-2.0
"""A campaign: generate, run in parallel worlds, keep what is new, triage what fails. State layout: README.md."""

from __future__ import annotations

import json
import random
import signal
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from xil.explore.corpus import Corpus, read_folder
from xil.explore.coverage import Coverage
from xil.explore.files import write_json
from xil.explore.findings import Findings
from xil.explore.mutate import Mutator
from xil.explore.pool import Pool, PoolError, cpu_numbers
from xil.explore.seam import recorder_sinks
from xil.explore.worker import differs
from xil.scenario import Scenario, from_dict
from xil.world import World, load_manifest

STATUS_SCHEMA = "xil.status/1"
CAMPAIGN_SCHEMA = "xil.campaign/1"
STOP_WAIT_S = 30.0
SHRINK_GRACE_S = 300.0
MAX_ENGINE_FAILURES_IN_A_ROW = 20
COUNTS = ("pass", "fail", "inconclusive", "not_applicable", "unconfirmed", "engine")


class CampaignError(RuntimeError):
    """The campaign cannot go on; the message says why."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Campaign:
    """minutes and runs bound this session; with neither the campaign runs until stopped."""

    def __init__(self, manifest_path: str | Path, state: str | Path, workers: int | None = None, seed: int = 1,
                 minutes: float | None = None, runs: int | None = None, settle_ms: int | None = None,
                 window_ms: int = 5000, seeds: str | Path | None = None, run_timeout_s: float = 120.0,
                 status_s: float = 3.0, max_shrink_runs: int = 200,
                 on_run: Callable[[Scenario, dict[str, Any]], None] | None = None,
                 on_status: Callable[[dict[str, Any]], None] | None = None, record: bool = True):
        self.manifest_path, self.state = Path(manifest_path), Path(state)
        self.workers = workers or len(cpu_numbers())
        self.minutes, self.runs, self.status_s = minutes, runs, status_s
        self.on_run, self.on_status = on_run, on_status
        self.record = record
        self.seed, self.run_timeout_s, self.max_shrink_runs = seed, run_timeout_s, max_shrink_runs
        self.state.mkdir(parents=True, exist_ok=True)
        self.store = self.state / "store"
        self.space, default_settle, self.world_name = self._look_at_world()
        self.settle_ms = default_settle if settle_ms is None else settle_ms
        self.rng = random.Random(seed)
        self.mutator = Mutator(self.space, self.rng, self.settle_ms, window_ms)
        self.coverage = Coverage.load(self.state / "coverage.json")
        self.corpus = Corpus(self.state / "corpus")
        self.findings = Findings(self.state / "findings", self.manifest_path)
        self.counts = dict.fromkeys(COUNTS, 0)
        self.total_runs = self.simulated_us = 0
        self.queue: deque[Scenario] = deque()
        self.seeded: set[str] = set()
        self._resume()
        self._queue_seeds(seeds)
        self.shrinks: deque[tuple[str, Scenario]] = deque(self.findings.unshrunk())
        self._stopping = self._abort = self._hard = False
        self._engine_streak = 0

    def _look_at_world(self) -> tuple[dict[str, Any], int, str]:
        """The actions this world can really do, the profile's start-up time and the world's name."""
        world = World(load_manifest(self.manifest_path))
        try:
            able = world.capabilities
            space = {name: spec for name, spec in world.profile.action_space().items() if name in able}
            return space, int(getattr(world.profile, "settle_ms", 0)), world.manifest.name
        finally:
            world.close()

    def _resume(self) -> None:
        path = self.state / "campaign.json"
        if not path.exists():
            return
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.total_runs, self.simulated_us = raw["runs"], raw["simulated_us"]
        self.counts.update(raw["counts"])
        self.seeded = set(raw["seeded"])
        self.queue.extend(from_dict(row) for row in raw["pending"])
        if raw["seed"] == self.seed:
            version, internal, gauss = raw["rng"]
            self.rng.setstate((version, tuple(internal), gauss))

    def _queue_seeds(self, folder: str | Path | None) -> None:
        """A seed file runs once per campaign; a corpus file without measured features runs again."""
        queued = {scenario.id for scenario in self.queue}
        fresh = [s for s in (read_folder(Path(folder)) if folder else []) if s.id not in self.seeded]
        for scenario in [*self.corpus.unmeasured(), *fresh]:
            if scenario.id not in queued:
                queued.add(scenario.id)
                self.queue.append(scenario)
        self.seeded.update(scenario.id for scenario in fresh)

    def request_stop(self, abort: bool = False) -> None:
        """No new scenarios. With abort, shrinking ends too and runs in flight get STOP_WAIT_S."""
        self._stopping = True
        self._abort = self._abort or abort

    def run(self) -> dict[str, Any]:
        """Run until the budget is used or a stop is asked; returns the last status."""
        self._started = time.monotonic()
        self._started_text = _now()
        self._session_runs = self._session_us = 0
        self._recording = self.record and bool(recorder_sinks(self.store))
        pool = Pool(self.workers, str(self.manifest_path), str(self.store) if self.record else "", self.run_timeout_s)
        try:
            with self._signals():
                self._loop(pool)
        except PoolError as exc:
            raise CampaignError(str(exc)) from exc
        finally:
            given_up = [from_dict(job["scenario"]) for job in pool.kill_busy() if job["kind"] == "run"]
            self.queue.extendleft(reversed(given_up))
            pool.close()
            status = self._save(pool, "stopped")
        return status

    @contextmanager
    def _signals(self) -> Iterator[None]:
        """The first Ctrl-C or SIGTERM stops cleanly, the second one does not wait for runs in flight."""
        if threading.current_thread() is not threading.main_thread():
            yield
            return

        def handler(*_args: Any) -> None:
            self._hard = self._abort
            self.request_stop(abort=True)

        old = {number: signal.signal(number, handler) for number in (signal.SIGINT, signal.SIGTERM)}
        try:
            yield
        finally:
            for number, previous in old.items():
                signal.signal(number, previous)

    def _scenarios_wanted(self) -> bool:
        if self._stopping or (self.minutes is not None and time.monotonic() - self._started >= self.minutes * 60):
            return False
        return self.runs is None or self._session_runs < self.runs

    def _overdue(self) -> bool:
        """A timed session also bounds the shrinking that follows it."""
        return self.minutes is not None and time.monotonic() - self._started >= self.minutes * 60 + SHRINK_GRACE_S

    def _work_left(self) -> bool:
        return self._scenarios_wanted() or (bool(self.shrinks) and not self._abort)

    def _loop(self, pool: Pool) -> None:
        written = 0.0
        give_up: float | None = None
        while True:
            if self._overdue():
                self.request_stop(abort=True)
            if self._abort:
                pool.stop.set()
                give_up = give_up or time.monotonic() + STOP_WAIT_S
                if self._hard or time.monotonic() > give_up:
                    return
            if self._work_left():
                self._dispatch(pool)
            elif not pool.busy():
                return
            for event in pool.poll(0.2):
                self._handle(*event)
            if time.monotonic() - written >= self.status_s:
                written = time.monotonic()
                self._save(pool, "stopping" if self._stopping else "running")

    def _dispatch(self, pool: Pool) -> None:
        """Give idle workers work; shrinking goes first."""
        for slot in pool.idle():
            if self.shrinks and not self._abort:
                signature, scenario = self.shrinks.popleft()
                pool.send(slot, {"kind": "shrink", "signature": signature, "scenario": scenario.to_dict(),
                                 "scenario_id": scenario.id, "space": self.space,
                                 "max_runs": self.max_shrink_runs, "settle_ms": self.settle_ms})
            elif self._scenarios_wanted():
                pool.send(slot, {"kind": "run", "scenario": self._next().to_dict()})
                self._session_runs += 1

    def _next(self) -> Scenario:
        if self.queue:
            return self.queue.popleft()
        if len(self.corpus) and self.rng.random() < 0.85:
            parent = self.corpus.pick(self.rng, self.coverage)
            other = self.corpus.pick(self.rng, self.coverage) if len(self.corpus) > 1 else None
            return self.mutator.mutate(parent, other)
        return self.mutator.random()

    def _handle(self, kind: str, job: dict[str, Any], payload: dict[str, Any]) -> None:
        scenario = from_dict(job["scenario"])
        if kind != "done":
            self._engine_failure(job, scenario, payload)
            return
        self._engine_streak = 0
        if job["kind"] == "shrink":
            self._add_time(payload["simulated_us"])
            self.findings.set_shrunk(job["signature"], from_dict(payload["scenario"]), payload["runs"],
                                     payload["complete"])
        else:
            self._judged(scenario, payload)

    def _judged(self, scenario: Scenario, outcome: dict[str, Any]) -> None:
        self.total_runs += 1
        second = outcome.get("second")
        self._add_time(outcome["simulated_us"] + (second["simulated_us"] if second else 0))
        self.counts[outcome["status"]] += 1
        new = self.coverage.add(outcome["features"], self.total_runs, self.simulated_us)
        if scenario.id in self.corpus.entries:
            self.corpus.add(scenario, outcome["features"], self.total_runs)
        elif new:
            self.corpus.add(scenario, new, self.total_runs)
        if second:
            self._triage(scenario, outcome, second)
        if self.on_run:
            self.on_run(scenario, outcome)

    def _add_time(self, simulated_us: int) -> None:
        self.simulated_us += simulated_us
        self._session_us += simulated_us

    def _triage(self, scenario: Scenario, first: dict[str, Any], second: dict[str, Any]) -> None:
        common = {"world": self.world_name, "bindings": first["bindings"], "trace_hash": first["trace_hash"]}
        repeated = {row["signature"] for row in second["failures"]}
        confirmed = [row for row in first["failures"] if row["signature"] in repeated]
        if first["reproducible"] and differs(first, second):
            names = ",".join(row["signature"] for row in first["failures"])
            self.findings.record(f"not_reproducible:{names}", "not_reproducible", scenario, self.total_runs,
                                 {**common, "message": "a second run of the same scenario gave another result",
                                  "second_trace_hash": second["trace_hash"]})
        elif not confirmed:
            self.counts["unconfirmed"] += 1
            self._keep_unconfirmed(scenario)
        for row in confirmed:
            details = {**common, **{key: row[key] for key in ("oracle", "message", "requirement", "t_us")}}
            if self.findings.record(row["signature"], "failure", scenario, self.total_runs, details):
                self.shrinks.append((row["signature"], scenario))

    def _keep_unconfirmed(self, scenario: Scenario) -> None:
        folder = self.state / "unconfirmed"
        folder.mkdir(exist_ok=True)
        write_json(folder / f"{scenario.id}.json", scenario.to_dict())

    def _engine_failure(self, job: dict[str, Any], scenario: Scenario, payload: dict[str, Any]) -> None:
        """A hang, a dead worker or an exception of the world. The scenario is kept, never dropped."""
        if self._abort and payload["type"] == "died":
            if job["kind"] == "run":
                self.queue.append(scenario)
            return
        if job["kind"] == "run":
            self.total_runs += 1
            self.counts["engine"] += 1
        self.findings.record(f"engine:{payload['type']}", "engine", scenario, self.total_runs,
                             {"world": self.world_name, "message": payload["detail"]})
        self._engine_streak += 1
        if self._engine_streak >= MAX_ENGINE_FAILURES_IN_A_ROW:
            raise CampaignError(f"{self._engine_streak} engine failures in a row, last: {payload['detail']}")

    def _status(self, pool: Pool, state: str) -> dict[str, Any]:
        now = time.monotonic()
        elapsed = max(now - self._started, 1e-6)
        workers = [{"id": slot.number, "pid": slot.process.pid if slot.process else None, "cpu": slot.cpu,
                    "state": slot.state, "scenario": slot.job["scenario"]["name"] if slot.job else "",
                    "since_s": round(now - slot.since, 1) if slot.job else 0.0, "runs": slot.runs}
                   for slot in pool.slots]
        coverage = {"features": len(self.coverage), "groups": self.coverage.groups(),
                    "growth": self.coverage.growth[-200:]}
        return {"schema": STATUS_SCHEMA, "state": state, "world": self.world_name, "seed": self.seed,
                "manifest": self.manifest_path.as_posix(), "started": self._started_text, "updated": _now(),
                "runs": self.total_runs, "runs_per_minute": round(self._session_runs * 60 / elapsed, 1),
                "simulated_hours": round(self.simulated_us / 3.6e9, 6),
                "speed": round(self._session_us / 1e6 / elapsed, 2), "recording": self._recording,
                "counts": dict(self.counts), "workers": workers, "coverage": coverage, "corpus": len(self.corpus),
                "findings": self.findings.summary()}

    def _save(self, pool: Pool, state: str) -> dict[str, Any]:
        self.coverage.save(self.state / "coverage.json")
        self.corpus.save()
        self.findings.save()
        pending = [slot.job["scenario"] for slot in pool.busy() if slot.job["kind"] == "run"]
        pending += [scenario.to_dict() for scenario in self.queue]
        write_json(self.state / "campaign.json", {
            "schema": CAMPAIGN_SCHEMA, "seed": self.seed, "runs": self.total_runs, "simulated_us": self.simulated_us,
            "counts": self.counts, "seeded": sorted(self.seeded), "pending": pending, "rng": self.rng.getstate()})
        status = self._status(pool, state)
        write_json(self.state / "status.json", status)
        row = {key: status[key] for key in ("updated", "runs", "runs_per_minute", "simulated_hours", "speed",
                                            "corpus")}
        row.update(features=len(self.coverage), findings=len(self.findings.rows))
        with (self.state / "history.jsonl").open("a", encoding="utf-8") as history:
            history.write(json.dumps(row) + "\n")
        if self.on_status:
            self.on_status(status)
        return status
