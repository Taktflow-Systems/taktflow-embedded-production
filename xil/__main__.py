# SPDX-License-Identifier: Apache-2.0
"""Command line: python -m xil <command>. Exit codes: 0 pass, 1 fail, 2 usage error, 3 inconclusive or n/a."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from xil.contract import RunResult, Status

PASS, FAIL, USAGE, UNDECIDED = 0, 1, 2, 3
DELEGATED = {"import": ("xil.legacy", "import old scenario files: <files> --out <dir>"),
             "console": ("xil.monitor.server", "web console: --state <dir> [--port n]")}
PACKAGES = {"PyYAML": "yaml", "cantools": "cantools", "python-can": "can", "pytest": "pytest"}


class UsageError(Exception):
    """What was asked cannot be done; the message says why."""


def _part(module: str) -> Any:
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as exc:
        raise UsageError(f"this needs the module {exc.name}, which is not installed") from exc


def _exit_code(statuses: list[Status]) -> int:
    if Status.FAIL in statuses:
        return FAIL
    return PASS if statuses and all(status is Status.PASS for status in statuses) else UNDECIDED


def _result_row(result: RunResult) -> dict[str, Any]:
    verdicts = [{"oracle": v.oracle, "status": v.status.value, "t_us": v.t_us, "message": v.message,
                 "signature": v.signature, "requirement": v.requirement} for v in result.verdicts]
    return {"scenario_id": result.scenario_id, "name": result.info.get("name", ""), "world": result.world,
            "status": result.status.value, "verdicts": verdicts, "trace_hash": result.trace_hash,
            "simulated_us": result.simulated_us, "wall_s": round(result.wall_s, 3),
            "features": sorted(result.features)}


def _show(result: RunResult) -> None:
    print(f"{result.status.value.upper():<14} {result.info.get('name', result.scenario_id)}  "
          f"{result.simulated_us / 1e6:g} s simulated, trace {result.trace_hash or '-'}")
    for verdict in result.verdicts:
        if verdict.status is not Status.PASS:
            print(f"  {verdict.status.value}: {verdict.oracle} at {verdict.t_us / 1e6:g} s: {verdict.message}")


def cmd_run(args: argparse.Namespace) -> int:
    from xil.explore.seam import recorder_sinks
    from xil.scenario import load
    from xil.world import World, load_manifest

    scenarios = [load(path) for path in args.scenario]
    manifest = load_manifest(args.world)
    sinks = recorder_sinks(args.store, keep="all") if args.store else []
    if args.store and not sinks:
        raise UsageError("this needs the module xil.record, which is not installed")
    with World(manifest, sinks) as world:
        try:
            results = [world.run(scenario) for scenario in scenarios]
        except Exception as exc:  # the world itself failed: that is a failed run, not a usage error
            print(f"xil: the world failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return FAIL
    if args.json:
        print(json.dumps([_result_row(result) for result in results], indent=1))
    else:
        for result in results:
            _show(result)
    return _exit_code([result.status for result in results])


def _progress() -> Any:
    """One line a minute, for the log of a long campaign."""
    last = [0.0]

    def show(status: dict[str, Any]) -> None:
        if time.monotonic() - last[0] >= 60 or status["state"] in ("stopped", "failed"):
            last[0] = time.monotonic()
            print(f"{status['updated']} {status['state']}: {status['runs']} runs, {status['simulated_hours']} h "
                  f"simulated, {status['coverage']['features']} features, {len(status['findings'])} findings",
                  flush=True)

    return show


def cmd_explore(args: argparse.Namespace) -> int:
    from xil.explore.campaign import Campaign, CampaignError

    try:
        campaign = Campaign(args.world, args.state, workers=args.workers, seed=args.seed, minutes=args.minutes,
                            runs=args.runs, settle_ms=args.settle_ms, window_ms=args.window_ms, seeds=args.seeds,
                            futures=args.futures, max_state_mb=args.max_state_mb, on_status=_progress(),
                            allow_wall_clock=args.allow_wall_clock, allow_hardware=args.allow_hardware)
        status = campaign.run()
    except CampaignError as exc:
        raise UsageError(str(exc)) from exc
    for row in status["findings"]:
        print(f"finding {row['id']} {row['signature']} ({row['count']}x, {row['steps']} actions)")
    if status["findings"]:
        return FAIL
    return PASS if status["counts"]["pass"] else UNDECIDED


def cmd_replay(args: argparse.Namespace) -> int:
    replay = _part("xil.engine.replay")
    store = _part("xil.record.store")
    try:
        stored = store.load_run(args.run)
        profile = args.profile or stored.record["manifest"].get("profile", "")
        if not profile:
            raise UsageError("the run does not name its profile; give --profile")
        result = replay.judge(args.run, profile)
    except store.RunError as exc:
        raise UsageError(str(exc)) from exc
    _show(result)
    old = stored.result()
    print(f"trace hash equals the stored one: {'yes' if result.trace_hash == old.trace_hash else 'no'}")
    changed = replay.differences(old, result)
    if not changed:
        return _exit_code([result.status])
    print(f"the replay differs from the stored run (stored at commit {stored.record.get('commit') or 'unknown'}, "
          f"now {_part('xil.explore.seam').commit_id() or 'unknown'}):")
    for line in changed:
        print(f"  {line}")
    return FAIL


def cmd_compare(args: argparse.Namespace) -> int:
    compare = _part("xil.record.compare")
    store = _part("xil.record.store")
    try:
        comparison = compare.compare(args.run_a, args.run_b, profile=args.profile)
    except store.RunError as exc:
        raise UsageError(str(exc)) from exc
    print(comparison.text())
    return PASS if comparison.same else FAIL


def cmd_shrink(args: argparse.Namespace) -> int:
    from xil.explore.shrink import shrink
    from xil.explore.worker import failures
    from xil.scenario import Scenario, dump, load
    from xil.world import World, load_manifest

    scenario = load(args.scenario)
    out = Path(args.out) if args.out else Path(args.scenario).with_suffix(".min.yaml")
    with World(load_manifest(args.world)) as world:
        first = world.run(scenario)
        found = failures(first)
        if not found:
            _show(first)
            print("nothing to shrink: the scenario does not fail")
            return _exit_code([first.status])
        signature, reason = found[0]["signature"], found[0]["reason"]

        def fails(candidate: Scenario) -> bool:
            return any(f["signature"] == signature and f["reason"] == reason for f in failures(world.run(candidate)))

        best, runs = shrink(scenario, fails, world.profile.action_space(), args.max_runs,
                            int(getattr(world.profile, "settle_ms", 0)))
    dump(best, out)
    print(f"{signature}: {len(scenario.steps)} actions to {len(best.steps)} in {runs} runs, written to {out}")
    return FAIL


def _checks() -> list[tuple[str, bool, str]]:
    """What the platform itself needs on this computer."""
    rows = [("python >= 3.11", sys.version_info >= (3, 11), sys.version.split()[0])]
    for package, module in PACKAGES.items():
        found = importlib.util.find_spec(module) is not None
        rows.append((f"package {package}", found, "" if found else "pip install -r xil/requirements.txt"))
    compiler = shutil.which("gcc") or shutil.which("cc") or shutil.which("clang")
    rows.append(("C compiler", bool(compiler), compiler or "needed to build the lockstep engine"))
    make = shutil.which("make")
    rows.append(("make", bool(make), make or "needed to build the lockstep engine"))
    folders = [Path(os.environ["XIL_ECUS"])] if os.environ.get("XIL_ECUS") else []
    programs = [path for folder in folders for path in folder.iterdir() if path.is_file()] if all(
        folder.is_dir() for folder in folders) else []
    programs += list(Path("build/xil").glob("*/*_posix"))
    rows.append(("ECU programs", bool(programs), f"{len(programs)} found" if programs else
                 "build them: make -f xil/engine/lockstep/Makefile all ecus"))
    return rows


def cmd_doctor(_args: argparse.Namespace) -> int:
    rows = _checks()
    try:
        rows += _part("xil.targets").doctor()
    except UsageError as exc:
        rows.append(("targets", False, str(exc)))
    for name, ok, detail in rows:
        print(f"{'ok' if ok else 'MISSING':<8} {name}  {detail}".rstrip())
    return PASS if all(ok for _, ok, _ in rows) else FAIL


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _natural(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be at least 0")
    return value


def _size(text: str) -> float:
    value = float(text)
    if not value > 0:
        raise argparse.ArgumentTypeError("must be above 0")
    return value


def _explore_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--world", required=True)
    sub.add_argument("--state", required=True, help="folder of the campaign; a second call continues it")
    budget = sub.add_mutually_exclusive_group(required=True)
    budget.add_argument("--minutes", type=float)
    budget.add_argument("--runs", type=_positive)
    budget.add_argument("--forever", action="store_true")
    sub.add_argument("--workers", type=_positive, help="default: one per CPU")
    sub.add_argument("--seed", type=int, default=1)
    sub.add_argument("--seeds", help="folder of scenario files to start from")
    sub.add_argument("--settle-ms", type=int, help="no action before this time; default: what the profile says")
    sub.add_argument("--window-ms", type=_positive, default=5000, help="time after settle in which actions happen")
    sub.add_argument("--futures", type=_natural, default=0,
                     help="scenarios continued from one kept world; 0 (default): every scenario from zero")
    sub.add_argument("--max-state-mb", type=_size, help="size limit of the state folder; default: none")
    sub.add_argument("--allow-wall-clock", action="store_true",
                     help="explore a world without virtual time, with one worker")
    sub.add_argument("--allow-hardware", action="store_true",
                     help="with --allow-wall-clock: a world with real boards may be driven and reset")


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="python -m xil", description=__doc__)
    commands = top.add_subparsers(dest="command", required=True)

    def add(name: str, handler: Any, text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(handler=handler)
        return sub

    sub = add("run", cmd_run, "run scenario files in a world")
    sub.add_argument("scenario", nargs="+")
    sub.add_argument("--world", required=True)
    sub.add_argument("--store", help="keep the runs in this run store")
    sub.add_argument("--json", action="store_true")
    _explore_arguments(add("explore", cmd_explore, "search for failures"))
    sub = add("replay", cmd_replay, "judge a stored run again")
    sub.add_argument("run", help="run folder")
    sub.add_argument("--profile", default="")
    sub = add("compare", cmd_compare, "compare two stored runs")
    sub.add_argument("run_a")
    sub.add_argument("run_b")
    sub.add_argument("--profile", default="")
    sub = add("shrink", cmd_shrink, "make a failing scenario as small as possible")
    sub.add_argument("scenario")
    sub.add_argument("--world", required=True)
    sub.add_argument("--out", help="default: <scenario>.min.yaml")
    sub.add_argument("--max-runs", type=_positive, default=200)
    for name, (_, text) in DELEGATED.items():
        add(name, None, text)
    add("doctor", cmd_doctor, "check what this computer can do")
    return top


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv and argv[0] in DELEGATED:
            return _part(DELEGATED[argv[0]][0]).main(argv[1:])
        args = parser().parse_args(argv)
        return args.handler(args)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else USAGE
    except ModuleNotFoundError as exc:
        print(f"xil: this needs the module {exc.name}, which is not installed", file=sys.stderr)
    except (UsageError, OSError, ValueError, KeyError) as exc:
        print(f"xil: {exc}", file=sys.stderr)
    return USAGE


if __name__ == "__main__":
    raise SystemExit(main())
