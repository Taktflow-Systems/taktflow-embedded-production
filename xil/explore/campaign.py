# SPDX-License-Identifier: Apache-2.0
"""A campaign: generate, run in parallel worlds, keep what is new, triage what fails. State layout: README.md."""

from __future__ import annotations

import json
import random
import signal
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from xil.contract import Binding
from xil.explore.corpus import Corpus, read_folder
from xil.explore.coverage import Coverage
from xil.explore import limit
from xil.explore.files import Locked, acquire, write_json
from xil.explore.findings import Findings
from xil.explore.mutate import Mutator
from xil.explore.pool import Pool, PoolError, cpu_numbers, unfinished
from xil.explore.seam import commit_id, dirty_flag, profile_hashes, recorder_sinks
from xil.explore.worker import differs, normalise
from xil.scenario import Scenario, from_dict
from xil.world import World, load_manifest

STATUS_SCHEMA = "xil.status/1"
CAMPAIGN_SCHEMA = "xil.campaign/1"
STOP_WAIT_S = 30.0
SHRINK_GRACE_S = 300.0
MAX_ENGINE_FAILURES_IN_A_ROW = 20
MAX_BRANCH_FAILURES_IN_A_ROW = 5
VERIFY_EVERY = 5  # one passing future of every so many kept worlds is checked by a plain run
NEW_SHARE = 0.15
RUNS_BETWEEN_SHRINKS = 20  # one worker: shrinking may not take every free moment
TRIM_S = 30.0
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
                 on_status: Callable[[dict[str, Any]], None] | None = None, record: bool = True,
                 futures: int = 0, max_state_mb: float | None = None, allow_wall_clock: bool = False,
                 allow_hardware: bool = False):
        """futures: scenarios continued from one kept world; 0 runs every scenario from zero."""
        # On wall-clock time: only with allow_wall_clock and one worker; real boards need allow_hardware too.
        self.manifest_path, self.state = Path(manifest_path), Path(state)
        self.workers = workers or len(cpu_numbers())
        real = [node.name for node in load_manifest(self.manifest_path).nodes if node.binding is Binding.REAL]
        if real and not (allow_wall_clock and allow_hardware):
            missing = [name for name, given in (("--allow-wall-clock", allow_wall_clock),
                                                ("--allow-hardware", allow_hardware)) if not given]
            raise CampaignError(f"nodes {real} are real boards that a campaign drives and resets: "
                                f"give {' and '.join(missing)}")
        self.minutes, self.runs, self.status_s = minutes, runs, status_s
        self.on_run, self.on_status = on_run, on_status
        self.record = record
        self.futures, self.max_state_mb = futures, max_state_mb
        self.branching_off = "" if futures else "not asked for"
        self.kept_states = self.branched = self.verified = self.mismatches = self.branch_failures = 0
        self._branch_streak = self._state_bytes = 0
        self._trimmed = 0.0
        self.seed, self.run_timeout_s, self.max_shrink_runs = seed, run_timeout_s, max_shrink_runs
        self.space, default_settle, self.world_name, branches, virtual, files = self._look_at_world()
        if not virtual:
            if not allow_wall_clock:
                raise CampaignError("this world runs on wall-clock time, on a bus other runs can reach: "
                                    "give --allow-wall-clock")
            if workers and workers > 1:
                raise CampaignError("a world on wall-clock time runs with one worker only")
            self.workers = 1
        self.build = {"commit": commit_id(), "dirty": dirty_flag(), "profile_files": files}
        if not self.build["commit"]:
            print("xil: the commit under test is unknown, findings will not name it: set XIL_COMMIT", file=sys.stderr)
        self.programs: dict[str, str] = {}
        self.state.mkdir(parents=True, exist_ok=True)
        self.store = self.state / "store"
        try:
            self._lock: Path | None = acquire(self.state)
        except Locked as exc:
            raise CampaignError(str(exc)) from exc
        try:
            self._load(seed, window_ms, settle_ms, default_settle, branches, seeds)
        except BaseException:
            self._release()
            raise

    def _load(self, seed: int, window_ms: int, settle_ms: int | None, default_settle: int, branches: bool,
              seeds: str | Path | None) -> None:
        """Everything that reads the state folder; the lock is held."""
        if self.futures and not branches:
            self.branching_off = "this world cannot be kept: its engine has no capability branch"
        self.settle_ms = default_settle if settle_ms is None else settle_ms
        self.rng = random.Random(seed)
        self.mutator = Mutator(self.space, self.rng, self.settle_ms, window_ms)
        self.coverage = Coverage.load(self.state / "coverage.json")
        self.corpus = Corpus(self.state / "corpus")
        self.findings = Findings(self.state / "findings", self.manifest_path)
        self.counts = dict.fromkeys(COUNTS, 0)
        self.total_runs = self.simulated_us = 0
        self.unconfirmed: dict[str, int] = {}
        self._shrink_after = 0
        self.queue: deque[Scenario] = deque()
        self.seeded: set[str] = set()
        self._resume()
        self._queue_seeds(seeds)
        self.shrinks: deque[tuple[str, Scenario]] = deque(self.findings.unshrunk())
        self.retries: deque[dict[str, Any]] = deque()  # jobs after their first engine failure
        self._stopping = self._abort = self._hard = False
        self._engine_streak = 0

    def _release(self) -> None:
        if self._lock:
            self._lock.unlink(missing_ok=True)
            self._lock = None

    def _look_at_world(self) -> tuple[dict[str, Any], int, str, bool, bool, dict[str, str]]:
        """What this world can do, its start-up time and name, whether time is virtual, hashes of its files."""
        world = World(load_manifest(self.manifest_path))
        try:
            able = world.capabilities
            space = {name: spec for name, spec in world.profile.action_space().items() if name in able}
            return (space, int(getattr(world.profile, "settle_ms", 0)), world.manifest.name, "branch" in able,
                    "clock.virtual" in able, profile_hashes(world.profile, self.manifest_path))
        finally:
            world.close()

    def _resume(self) -> None:
        path = self.state / "campaign.json"
        if not path.exists():
            return
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.total_runs, self.simulated_us = raw["runs"], raw["simulated_us"]
        self.counts.update(raw["counts"])
        branching = raw.get("branching", {})
        self.kept_states, self.verified = branching.get("kept_states", 0), branching.get("verified", 0)
        self.branched, self.mismatches = raw.get("branched", 0), branching.get("mismatches", 0)
        self.branch_failures = branching.get("failures", 0)
        self.seeded = set(raw["seeded"])
        self.unconfirmed = dict(raw.get("unconfirmed_signatures", {}))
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
        if self._lock is None:
            try:
                self._lock = acquire(self.state)
            except Locked as exc:
                raise CampaignError(str(exc)) from exc
        pool = Pool(self.workers, str(self.manifest_path), str(self.store) if self.record else "", self.run_timeout_s)
        state, error = "failed", ""
        try:
            with self._signals():
                self._loop(pool)
            state = "stopped"
        except PoolError as exc:
            error = str(exc)
            raise CampaignError(error) from exc
        except BaseException as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            try:
                given_up = [from_dict(row) for job in pool.kill_busy() for row in unfinished(job)]
                self.queue.extendleft(reversed(given_up))
                pool.close()
                self._trim(force=True)
                status = self._save(pool, state, error)
            finally:
                self._release()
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
        return self._scenarios_wanted() or (bool(self.shrinks or self.retries) and not self._abort)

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
            self._trim()
            if time.monotonic() - written >= self.status_s:
                written = time.monotonic()
                self._save(pool, "stopping" if self._stopping else "running")

    def _may_shrink(self, pool: Pool) -> bool:
        """While scenarios are wanted, shrinking has half of the workers, or with one worker a turn now and then."""
        if not self._scenarios_wanted():
            return True
        if self.workers == 1:
            return self._session_runs >= self._shrink_after
        return sum(slot.job["kind"] == "shrink" for slot in pool.busy()) < self.workers // 2

    def _dispatch(self, pool: Pool) -> None:
        """Give idle workers work; a shrink goes first when it has its turn."""
        for slot in pool.idle():
            if self.retries and not self._abort:  # also when no new scenario is wanted: a first failure says nothing
                pool.send(slot, self.retries.popleft())
            elif self.shrinks and not self._abort and self._may_shrink(pool):
                signature, scenario = self.shrinks.popleft()
                self._shrink_after = self._session_runs + RUNS_BETWEEN_SHRINKS
                row = self.findings.rows.get(signature, {})
                reason = row.get("reason") or (normalise(row["message"]) if "message" in row else None)
                pool.send(slot, {"kind": "shrink", "signature": signature, "reason": reason,
                                 "scenario": scenario.to_dict(), "scenario_id": scenario.id, "space": self.space,
                                 "max_runs": self.max_shrink_runs, "settle_ms": self.settle_ms})
            elif self._scenarios_wanted():
                if self.queue or self.branching_off:
                    pool.send(slot, {"kind": "run", "scenario": self._next().to_dict()})
                    self._session_runs += 1
                else:
                    pool.send(slot, self._batch())

    def _next(self) -> Scenario:
        if self.queue:
            return self.queue.popleft()
        if len(self.corpus) and self.rng.random() < 0.85:
            parent = self.corpus.pick(self.rng, self.coverage)
            other = self.corpus.pick(self.rng, self.coverage) if len(self.corpus) > 1 else None
            return self.mutator.mutate(parent, other)
        return self.mutator.random()

    def _batch(self) -> dict[str, Any]:
        """Futures of one kept world: a parent's start up to a random instant, or just the started-up system."""
        count = self.futures if self.runs is None else min(self.futures, self.runs - self._session_runs)
        parent, at_ms = None, self.mutator.settle_ms
        if len(self.corpus) and self.rng.random() >= NEW_SHARE:
            parent = self.corpus.pick(self.rng, self.coverage)
            if self.rng.random() < 0.5:
                at_ms = self.mutator.branch_point()
        rows = [self.mutator.future(parent, at_ms).to_dict() for _ in range(count)]
        self._session_runs += count
        self.kept_states += 1
        return {"kind": "branch", "scenario": rows[0], "scenarios": rows, "at_ms": at_ms, "finished": set(),
                "known": sorted(self.findings.rows),
                "verify": self.kept_states % VERIFY_EVERY == 1}

    def _handle(self, kind: str, job: dict[str, Any], payload: dict[str, Any]) -> None:
        if kind == "rest":
            self._give_back(job)
            return
        if job["kind"] == "branch":
            self._branch_failed(job, payload)
            return
        scenario = from_dict(job["scenario"])
        if kind != "done":
            self._engine_failure(job, scenario, payload)
            return
        self._engine_streak = 0
        if "failed_once" in job:
            self._unconfirmed(job.pop("failed_once"), scenario)
        if job["kind"] == "shrink":
            self._add_time(payload["simulated_us"])
            shown = dict(payload["shown"] or {})
            if shown:  # the row now describes a run of this session, so it names this build
                shown.update(self.build, programs=shown["programs"] or self.programs)
            self.findings.set_shrunk(job["signature"], from_dict(payload["scenario"]), payload["runs"],
                                     payload["complete"], shown)
        else:
            if job.get("branched"):
                self.branched += 1
                self._branch_streak = 0
            self._judged(scenario, payload, job.get("branched", False), job.get("repeated_us", 0))

    def _give_back(self, job: dict[str, Any]) -> None:
        """Scenarios of a batch without a result run later, plain."""
        rows = unfinished(job)
        self.queue.extend(from_dict(row) for row in rows)
        self._session_runs -= len(rows)

    def _branch_failed(self, job: dict[str, Any], payload: dict[str, Any]) -> None:
        """No scenario is lost and none is blamed: what gave no result runs again, plain."""
        self._give_back(job)
        if self._abort:
            return
        self.branch_failures += 1
        self._branch_streak += 1
        if self._branch_streak >= MAX_BRANCH_FAILURES_IN_A_ROW:
            last = payload["detail"].strip().splitlines()[-1]
            self.branching_off = f"{self._branch_streak} kept worlds failed in a row, last: {last}"

    def _judged(self, scenario: Scenario, outcome: dict[str, Any], branched: bool = False,
                repeated_us: int = 0) -> None:
        self.total_runs += 1
        second = outcome.get("second")
        self._add_time(outcome["simulated_us"] - repeated_us + (second["simulated_us"] if second else 0))
        self.counts[outcome["status"]] += 1
        new = self.coverage.add(outcome["features"], self.total_runs, self.simulated_us)
        if scenario.id in self.corpus.entries:
            self.corpus.add(scenario, outcome["features"], self.total_runs)
        elif new:
            self.corpus.add(scenario, new, self.total_runs)
        if second:
            self._triage(scenario, outcome, second, branched)
        elif branched:  # only failures that are findings already come without a plain run
            for row in outcome["failures"]:
                if row["signature"] in self.findings.rows:
                    self.findings.record(row["signature"], "failure", scenario, self.total_runs, {})
                else:
                    self.queue.append(scenario)  # never a finding without a run from zero
        if self.on_run:
            self.on_run(scenario, outcome)

    def _add_time(self, simulated_us: int) -> None:
        self.simulated_us += simulated_us
        self._session_us += simulated_us

    def _triage(self, scenario: Scenario, first: dict[str, Any], second: dict[str, Any],
                branched: bool = False) -> None:
        """second is a plain run of the same scenario; first may have been started from a kept world."""
        self.programs = first["programs"] or self.programs
        common = {"world": self.world_name, "bindings": first["bindings"], "trace_hash": first["trace_hash"],
                  **self.build, "programs": self.programs}
        repeated = {row["signature"] for row in second["failures"]}
        confirmed = [row for row in first["failures"] if row["signature"] in repeated]
        unequal = first["reproducible"] and (differs(first, second)
                                             or (branched and first["features"] != second["features"]))
        if branched:
            self.verified += 1
            self.mismatches += unequal
        if unequal:
            names = ",".join(row["signature"] for row in first["failures"] or second["failures"])
            how = "a plain run and a run from a kept world" if branched else "two runs of the same scenario"
            self.findings.record(f"not_reproducible:{names}", "not_reproducible", scenario, self.total_runs,
                                 {**common, "message": f"{how} gave different results",
                                  "second_trace_hash": second["trace_hash"]})
        else:
            once = {row["signature"] for row in first["failures"]} ^ repeated
            if once:
                self.counts["unconfirmed"] += 1
                for signature in sorted(once):
                    self.unconfirmed[signature] = self.unconfirmed.get(signature, 0) + 1
                self._keep_unconfirmed(scenario)
        for row in confirmed:
            details = {**common, **{key: row[key] for key in ("oracle", "message", "requirement", "t_us", "reason")}}
            if self.findings.record(row["signature"], "failure", scenario, self.total_runs, details):
                self.shrinks.append((row["signature"], scenario))

    def _keep_unconfirmed(self, scenario: Scenario) -> None:
        folder = self.state / "unconfirmed"
        folder.mkdir(exist_ok=True)
        write_json(folder / f"{scenario.id}.json", scenario.to_dict())

    def _unconfirmed(self, signature: str, scenario: Scenario) -> None:
        self.counts["unconfirmed"] += 1
        self.unconfirmed[signature] = self.unconfirmed.get(signature, 0) + 1
        self._keep_unconfirmed(scenario)

    def _engine_failure(self, job: dict[str, Any], scenario: Scenario, payload: dict[str, Any]) -> None:
        """A hang, a dead worker or an exception of the world counts when the same job fails so twice.

        The first time it runs once more: a host that stalls is not the system. The scenario is never dropped."""
        if self._abort and payload["type"] == "died":
            if job["kind"] == "run":
                self.queue.append(scenario)
            return
        signature = ":".join(part for part in ("engine", payload["type"], payload.get("cause", "")) if part)
        first = job.get("failed_once")
        if first is None:
            self.retries.append({**job, "failed_once": signature})
            return
        if job["kind"] == "run":
            self.total_runs += 1
        self._engine_streak += 1
        if first == signature:
            if job["kind"] == "run":
                self.counts["engine"] += 1
            self._record_engine(signature, scenario, payload)
        else:  # two different failures: neither has repeated
            self.unconfirmed[first] = self.unconfirmed.get(first, 0) + 1
            self._unconfirmed(signature, scenario)
        if self._engine_streak >= MAX_ENGINE_FAILURES_IN_A_ROW:
            raise CampaignError(f"{self._engine_streak} engine failures in a row, last: {payload['detail']}")

    def _record_engine(self, signature: str, scenario: Scenario, payload: dict[str, Any]) -> None:
        self.findings.record(signature, "engine", scenario, self.total_runs,
                             {"world": self.world_name, "message": payload["detail"], **self.build,
                              "programs": self.programs})

    def _branching(self) -> dict[str, Any]:
        return {"futures": self.futures, "off": self.branching_off, "kept_states": self.kept_states,
                "branched_runs": self.branched, "verified": self.verified, "mismatches": self.mismatches,
                "failures": self.branch_failures}

    def _trim(self, force: bool = False) -> None:
        if self.max_state_mb is None or (not force and time.monotonic() - self._trimmed < TRIM_S):
            return
        self.findings.save()
        self._state_bytes = limit.enforce(self.state, int(self.max_state_mb * 2**20), self.findings.traced())
        self._trimmed = time.monotonic()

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
                "counts": dict(self.counts), "branching": self._branching(), "workers": workers,
                "unconfirmed_signatures": dict(self.unconfirmed),
                "state_limit_mb": self.max_state_mb, "state_mb": round(self._state_bytes / 2**20, 3),
                "state_over_limit": bool(self.max_state_mb) and self._state_bytes > self.max_state_mb * 2**20, "coverage": coverage, "corpus": len(self.corpus),
                "findings": self.findings.summary()}

    def _save(self, pool: Pool, state: str, error: str = "") -> dict[str, Any]:
        self.coverage.save(self.state / "coverage.json")
        self.corpus.save()
        self.findings.save()
        pending = [row for slot in pool.busy() for row in unfinished(slot.job)]
        pending += [job["scenario"] for job in self.retries if job["kind"] == "run"]
        pending += [scenario.to_dict() for scenario in self.queue]
        write_json(self.state / "campaign.json", {
            "schema": CAMPAIGN_SCHEMA, "seed": self.seed, "runs": self.total_runs, "simulated_us": self.simulated_us,
            "counts": self.counts, "branched": self.branched, "branching": self._branching(), "seeded": sorted(self.seeded),
            "unconfirmed_signatures": self.unconfirmed, "pending": pending, "rng": self.rng.getstate()})
        status = {**self._status(pool, state), "error": error}
        write_json(self.state / "status.json", status)
        row = {key: status[key] for key in ("updated", "runs", "runs_per_minute", "simulated_hours", "speed",
                                            "corpus")}
        row.update(features=len(self.coverage), findings=len(self.findings.rows))
        with (self.state / "history.jsonl").open("a", encoding="utf-8") as history:
            history.write(json.dumps(row) + "\n")
        if self.on_status:
            self.on_status(status)
        return status
