# SPDX-License-Identifier: Apache-2.0
"""One worker process: one world, one scenario at a time, driven over a pipe."""

from __future__ import annotations

import dataclasses
import os
import re
import signal
import traceback
from collections.abc import Callable, Mapping
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from xil import registry
from xil.contract import RunResult, Status, Verdict
from xil.explore.seam import recorder_sinks
from xil.explore.shrink import shrink
from xil.scenario import from_dict
from xil.world import World, load_manifest


_PATHS = re.compile(r"(?:[A-Za-z]:)?(?:[/\\][\w.~+-]+){2,}[/\\]?")
_NUMBERS = re.compile(r"(?<![A-Za-z0-9_])[-+]?(?:0x[0-9a-fA-F]+|\d+(?:\.\d+)?)")


def normalise(message: str) -> str:
    """The first line without paths and numbers: equal for two occurrences of one cause."""
    first = next((line.strip() for line in message.splitlines() if line.strip()), "")
    return _NUMBERS.sub("N", _PATHS.sub("<path>", first))[:160]


def reason_of(verdict: Verdict) -> str:
    """The kind of failure inside one signature: "never seen" and "stopped" are not the same failure."""
    return verdict.reason or normalise(verdict.message)


def failures(result: RunResult) -> list[dict[str, Any]]:
    """The failing verdicts, one per signature."""
    out: dict[str, dict[str, Any]] = {}
    for verdict in result.verdicts:
        if verdict.status is Status.FAIL:
            signature = verdict.signature or f"{verdict.oracle}:"
            out.setdefault(signature, {"signature": signature, "oracle": verdict.oracle, "message": verdict.message,
                                       "requirement": verdict.requirement, "t_us": verdict.t_us,
                                       "reason": reason_of(verdict)})
    return [out[key] for key in sorted(out)]


def _programs(world: Any) -> dict[str, str]:
    return dict(getattr(getattr(world, "engine", None), "program_hashes", {}))


def outcome(result: RunResult, world: Any = None) -> dict[str, Any]:
    return {"status": result.status.value, "failures": failures(result), "features": sorted(result.features),
            "trace_hash": result.trace_hash, "simulated_us": result.simulated_us,
            "reproducible": result.reproducible, "bindings": dict(result.info.get("bindings", {})),
            "programs": _programs(world)}


def differs(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    def key(item: Mapping[str, Any]) -> tuple:
        return item["status"], [row["signature"] for row in item["failures"]], item["trace_hash"]

    return key(first) != key(second)


def _run(world: World, job: Mapping[str, Any], beat: Callable[[], None]) -> dict[str, Any]:
    """Run once; a failing scenario is run a second time before anybody calls it a finding."""
    scenario = from_dict(job["scenario"])
    first = outcome(world.run(scenario), world)
    if first["status"] == Status.FAIL.value:
        beat()
        first["second"] = outcome(world.run(scenario), world)
    return first


def _branch(world: World, job: Mapping[str, Any], send: Callable[[tuple], None], stop: Any) -> None:
    """Futures of one kept world, without sinks. A new failure is then run plain, from zero, and recorded."""
    scenarios = [from_dict(row) for row in job["scenarios"]]
    known = set(job["known"])
    audited = len(scenarios) - 1 if job["verify"] else -1  # the last one: only it can show what earlier ones left behind
    held = []
    sinks, world.sinks = world.sinks, []
    try:
        send(("beat", None))
        kept = world.keep(scenarios[0], job["at_ms"])
        for index, scenario in enumerate(scenarios):
            if stop.is_set():
                break
            first = outcome(world.run_from(kept, scenario), world)
            if _new(first, known) or (index == audited):
                held.append((index, first))  # the plain run ends the kept world, so it comes last
            else:
                send(("part", (index, first)))
        world.discard(kept)
    finally:
        world.sinks = sinks
    for index, first in held:
        if stop.is_set():
            return
        send(("beat", None))
        if _new(first, known) or (index == audited):
            first["second"] = outcome(world.run(scenarios[index]), world)
            # Only what both runs showed is a finding already; anything else still needs its own plain run.
            repeated = {row["signature"] for row in first["second"]["failures"]}
            known.update(row["signature"] for row in first["failures"] if row["signature"] in repeated)
        send(("part", (index, first)))


def _new(result: Mapping[str, Any], known: set[str]) -> bool:
    return any(row["signature"] not in known for row in result["failures"])


def _shrink(world: World, job: Mapping[str, Any], beat: Callable[[], None], stop: Any) -> dict[str, Any]:
    """The runs of the search are not recorded; the smallest failing scenario is, for replay and the console."""
    simulated = [0]
    shown: dict[str, dict[str, Any]] = {}  # scenario id to what its run showed

    def fails(candidate) -> bool:
        beat()
        try:
            result = world.run(candidate)
        except Exception:  # a candidate the world cannot survive is not this failure
            return False
        simulated[0] += result.simulated_us
        for row in failures(result):
            if row["signature"] == job["signature"] and job.get("reason") in (None, row["reason"]):
                shown[candidate.id] = {"trace_hash": result.trace_hash, "t_us": row["t_us"],
                                       "message": row["message"], "programs": _programs(world)}
                return True
        return False

    sinks, world.sinks = world.sinks, []
    try:
        best, runs = shrink(from_dict(job["scenario"]), fails, job["space"], job["max_runs"], job["settle_ms"],
                            stop.is_set)
    finally:
        world.sinks = sinks
    if sinks and best.id != job["scenario_id"]:
        beat()
        simulated[0] += world.run(best).simulated_us
    return {"scenario": best.to_dict(), "runs": runs, "simulated_us": simulated[0], "complete": not stop.is_set(),
            "shown": shown.get(best.id)}


def _detach() -> None:
    """Ctrl-C and SIGTERM are the parent's business. A handler, not SIG_IGN: child programs must not inherit it."""
    if hasattr(os, "setsid"):
        os.setsid()
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_args: None)


def build_world(manifest_path: str, cpu: int, store: str) -> World:
    manifest = load_manifest(manifest_path)
    if manifest.engine == "lockstep":
        manifest = dataclasses.replace(manifest, engine_options={**manifest.engine_options, "cpu": cpu})
    return World(manifest, recorder_sinks(Path(store)) if store else [])


def _serve(pipe: Connection, stop: Any, build: Callable[[], World]) -> None:
    world = build()
    try:
        pipe.send(("ready", None))
        while (job := pipe.recv()) is not None:
            try:
                if job["kind"] == "run":
                    pipe.send(("done", _run(world, job, lambda: pipe.send(("beat", None)))))
                elif job["kind"] == "branch":
                    _branch(world, job, pipe.send, stop)
                    pipe.send(("done", None))
                else:
                    pipe.send(("done", _shrink(world, job, lambda: pipe.send(("beat", None)), stop)))
            except Exception as exc:  # the scenario must not be lost, whatever the world raised
                pipe.send(("error", {"type": type(exc).__name__, "detail": traceback.format_exc(limit=8),
                                     "cause": normalise(str(exc))}))
                world.close()
                world = build()
    finally:
        world.close()


def main(pipe: Connection, stop: Any, manifest_path: str, cpu: int, store: str, parts: Mapping) -> None:
    """Entry of a spawned worker. parts are the parent's registry additions; an empty store records nothing."""
    _detach()
    try:
        for kind, table in parts.items():
            for name, factory in table.items():
                registry.register(kind, name, factory)
        _serve(pipe, stop, lambda: build_world(manifest_path, cpu, store))
    except (EOFError, BrokenPipeError):
        pass
    except Exception:  # the world cannot be built: the parent has to say so
        pipe.send(("broken", traceback.format_exc(limit=8)))
