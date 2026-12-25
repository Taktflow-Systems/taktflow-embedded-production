# SPDX-License-Identifier: Apache-2.0
"""Run store: one folder per run (run.json and, when kept, the stream) and an SQLite index rebuilt from the folders."""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import secrets
import shutil
import sqlite3
import time
import zlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from xil.contract import Event, Frame, RunResult, Status, Verdict
from xil.scenario import Scenario, from_dict

RUN_SCHEMA = "xil.run/1"
STREAM_SCHEMA = "xil.stream/1"
RUN_FILE = "run.json"
STREAM_FILE = "stream.jsonl.gz"
INDEX_FILE = "index.sqlite"
BUSY_S = 30.0
STALE_S = 3600.0
_COLUMNS = ("run_id", "scenario_id", "world", "status", "signatures", "trace_hash", "started", "simulated_ms", "kept")
_TABLE = (f"CREATE TABLE IF NOT EXISTS runs ({_COLUMNS[0]} TEXT PRIMARY KEY, scenario_id TEXT, world TEXT, status TEXT, "
          "signatures TEXT, trace_hash TEXT, started REAL, simulated_ms INTEGER, kept INTEGER)")
_INSERT = f"INSERT OR REPLACE INTO runs ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))})"
_DAMAGE = (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError)


class RunError(Exception):
    """A run folder is missing, damaged or has no stream; the message says which."""


def _plain(value: Any) -> Any:
    """What json cannot write by itself."""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"cannot store a {type(value).__name__}")


_compact = json.JSONEncoder(separators=(",", ":"), default=_plain).encode
_name = lru_cache(maxsize=1024)(json.dumps)


def _line(item: Frame | Event) -> str:
    if isinstance(item, Frame):
        # most of a stream is frames: written by hand, three times faster than the encoder
        return f'["f",{item.t_us},{_name(item.bus)},{item.id},"{item.data.hex()}",{_name(item.src)}]'
    return _compact(["e", item.t_us, item.kind, item.source, item.data])


def _item(line: str) -> Frame | Event:
    row = json.loads(line)
    if row[0] == "f":
        _, t_us, bus, can_id, data, src = row
        return Frame(t_us, bus, can_id, bytes.fromhex(data), src)
    _, t_us, kind, source, data = row
    return Event(t_us, kind, source, data)


def write_stream(path: Path, items: Iterable[Frame | Event]) -> None:
    lines = [_compact({"schema": STREAM_SCHEMA}), *map(_line, items), ""]
    path.write_bytes(gzip.compress("\n".join(lines).encode(), compresslevel=1))


def _stream_lines(path: Path) -> Iterator[str]:
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        header = json.loads(stream.readline())
        if header.get("schema") != STREAM_SCHEMA:
            raise ValueError(f"stream schema is {header.get('schema')!r}, not {STREAM_SCHEMA!r}")
        yield from stream


def _replace_text(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


@dataclass(frozen=True)
class StoredRun:
    folder: Path
    record: Mapping[str, Any]

    @property
    def run_id(self) -> str:
        return self.folder.name

    @property
    def scenario(self) -> Scenario:
        return from_dict(self.record["scenario"])

    @property
    def kept(self) -> bool:
        return (self.folder / STREAM_FILE).is_file()

    def items(self) -> list[Frame | Event]:
        """Frames and events in the order the run produced them."""
        if not self.kept:
            raise RunError(f"{self.folder}: no stream kept; run its scenario again in its world")
        try:
            return [_item(line) for line in _stream_lines(self.folder / STREAM_FILE)]
        except _DAMAGE as exc:
            raise RunError(f"{self.folder}: damaged stream: {exc}") from exc

    def result(self) -> RunResult:
        stored = self.record["result"]
        verdicts = tuple(Verdict(**{**row, "status": Status(row["status"])}) for row in stored["verdicts"])
        return RunResult(self.record["scenario_id"], self.record["world"], Status(stored["status"]), verdicts,
                         frozenset(stored["features"]), stored["trace_hash"], stored["simulated_us"],
                         stored["wall_s"], stored["reproducible"], stored["info"])


def load_run(folder: str | Path) -> StoredRun:
    run = StoredRun(Path(folder), {})
    try:
        record = json.loads((run.folder / RUN_FILE).read_text(encoding="utf-8"))
        if record["schema"] != RUN_SCHEMA:
            raise ValueError(f"schema is {record['schema']!r}, not {RUN_SCHEMA!r}")
        run = StoredRun(run.folder, record)
        run.result()
        _row(run.run_id, record)
        from_dict(record["scenario"])
    except _DAMAGE as exc:
        raise RunError(f"{run.folder}: damaged run: {type(exc).__name__}: {exc}") from exc
    return run


def _row(run_id: str, record: Mapping[str, Any]) -> tuple[Any, ...]:
    result = record["result"]
    signatures = sorted({row["signature"] for row in result["verdicts"] if row["status"] == Status.FAIL.value})
    return (run_id, record["scenario_id"], record["world"], result["status"], json.dumps(signatures),
            result["trace_hash"], record["times"]["started"], result["simulated_us"] // 1000, int(record["kept"]))


class RunStore:
    """Several processes may write at once: each run has its own folder and the index waits for its lock."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.folder = self.root / "runs"
        self.folder.mkdir(parents=True, exist_ok=True)
        with self._index() as db:
            db.execute(_TABLE)

    def _index(self):
        return _Transaction(self.root / INDEX_FILE)

    def save(self, record: Mapping[str, Any], items: Sequence[Frame | Event] | None) -> str:
        """Keep one run; items None keeps no stream. Returns the run id."""
        started = record["times"]["started"]
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(started))
        run_id = f"{stamp}-{record['scenario_id']}-{secrets.token_hex(4)}"
        record = {**record, "schema": RUN_SCHEMA, "kept": items is not None}
        temporary = self.folder / f".tmp-{run_id}"
        temporary.mkdir()
        if items is not None:
            write_stream(temporary / STREAM_FILE, items)
        (temporary / RUN_FILE).write_text(json.dumps(record, indent=1, default=_plain), encoding="utf-8")
        os.replace(temporary, self.folder / run_id)
        with self._index() as db:
            db.execute(_INSERT, _row(run_id, record))
        return run_id

    def get(self, run_id: str) -> StoredRun:
        return load_run(self.folder / run_id)

    def list(self, *, world: str | None = None, status: Status | str | None = None, scenario_id: str | None = None,
             trace_hash: str | None = None, signature: str | None = None,
             kept: bool | None = None) -> list[dict[str, Any]]:
        """Index rows, oldest first; every given filter must match."""
        wanted = {"world": world, "status": status.value if isinstance(status, Status) else status,
                  "scenario_id": scenario_id, "trace_hash": trace_hash, "kept": None if kept is None else int(kept)}
        wanted = {key: value for key, value in wanted.items() if value is not None}
        where = " WHERE " + " AND ".join(f"{key} = ?" for key in wanted) if wanted else ""
        with self._index() as db:
            found = db.execute(f"SELECT {', '.join(_COLUMNS)} FROM runs{where} ORDER BY started, run_id",
                               tuple(wanted.values())).fetchall()
        rows = [dict(zip(_COLUMNS, row)) for row in found]
        for row in rows:
            row["signatures"], row["kept"] = json.loads(row["signatures"]), bool(row["kept"])
        return [row for row in rows if signature is None or signature in row["signatures"]]

    def rebuild(self) -> list[tuple[str, str]]:
        """Make the index again from the folders. Returns (folder name, reason) of every run it had to skip."""
        damaged = []
        with self._index() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM runs")
            for folder in sorted(self.folder.iterdir()):
                if folder.name.startswith(".") or not folder.is_dir():
                    continue
                try:
                    run = load_run(folder)
                    if run.record["kept"]:
                        run.items()
                    db.execute(_INSERT, _row(run.run_id, run.record))
                except RunError as exc:
                    damaged.append((folder.name, str(exc)))
        return damaged

    def size(self) -> int:
        """Bytes of every file in the store."""
        total = 0
        for path in self.root.rglob("*"):
            try:
                total += path.stat().st_size if path.is_file() else 0
            except FileNotFoundError:
                continue
        return total

    def prune(self, keep_bytes: int) -> list[str]:
        """Drop streams of passing reproducible runs, oldest first, until the store fits. Returns their run ids."""
        excess = self.size() - keep_bytes
        pruned = []
        for row in self.list(status=Status.PASS):
            if excess <= 0:
                break
            freed = self._drop_stream(row["run_id"])
            if freed:
                excess -= freed
                pruned.append(row["run_id"])
        return pruned

    def trim(self, keep_bytes: int, findings: Mapping[str, str] | Iterable[tuple[str, str]]) -> list[str]:
        """Remove runs, streamless first, then oldest. Each finding (signature, scenario id) keeps a trace."""
        self._drop_stale()
        self._index_orphans()
        excess = self.size() - keep_bytes
        if excess <= 0:
            return []
        rows = self.list()
        kept = [row for row in rows if row["kept"]]
        needed = set()
        for signature, scenario_id in findings.items() if isinstance(findings, Mapping) else findings:
            named = [row for row in kept if signature in row["signatures"]]
            own = [row for row in named or kept if row["scenario_id"] == scenario_id]
            needed.update(rows_of[-1]["run_id"] for rows_of in (own, named) if rows_of)
        removed = []
        for row in [row for row in rows if not row["kept"]] + [row for row in kept if row["run_id"] not in needed]:
            if excess <= 0:
                break
            excess -= _remove_run(self.folder / row["run_id"])
            removed.append(row["run_id"])
        if removed:
            with self._index() as db:
                db.executemany("DELETE FROM runs WHERE run_id = ?", [(run_id,) for run_id in removed])
            with closing(sqlite3.connect(self.root / INDEX_FILE, timeout=BUSY_S)) as db:
                db.execute("VACUUM")
        return removed

    def _drop_stale(self) -> None:
        """Half written folders of writers that were killed."""
        for folder in self.folder.glob(".tmp-*"):
            try:
                if time.time() - folder.stat().st_mtime > STALE_S:
                    shutil.rmtree(folder, ignore_errors=True)
            except FileNotFoundError:
                continue

    def _index_orphans(self) -> None:
        """A writer killed between rename and index row left a run that only this can find; a damaged one goes."""
        with self._index() as db:
            indexed = {row[0] for row in db.execute("SELECT run_id FROM runs")}
        for folder in self.folder.iterdir():
            if folder.name in indexed or folder.name.startswith(".") or not folder.is_dir():
                continue
            try:
                run = load_run(folder)
                row = _row(run.run_id, run.record)
            except RunError:
                with contextlib.suppress(FileNotFoundError):
                    if time.time() - folder.stat().st_mtime > STALE_S:
                        _remove_run(folder)
                continue
            with self._index() as db:
                db.execute(_INSERT, row)

    def _drop_stream(self, run_id: str) -> int:
        """run.json is the authority, not the index: only a passing reproducible run loses its stream."""
        try:
            run = self.get(run_id)
            result = run.result()
            if result.status is not Status.PASS or not result.reproducible or not run.kept:
                return 0
            size = (run.folder / STREAM_FILE).stat().st_size
            record = {**run.record, "kept": False}
            _replace_text(run.folder / RUN_FILE, json.dumps(record, indent=1))
            (run.folder / STREAM_FILE).unlink(missing_ok=True)
        except (RunError, OSError):
            return 0
        with self._index() as db:
            db.execute(_INSERT, _row(run_id, record))
        return size


def _remove_run(folder: Path) -> int:
    """Bytes freed."""
    try:
        size = sum(path.stat().st_size for path in folder.iterdir())
    except FileNotFoundError:
        return 0
    shutil.rmtree(folder, ignore_errors=True)
    return size


class _Transaction:
    """One connection for one transaction, closed afterwards so that no file stays open."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self) -> sqlite3.Connection:
        self._closing = closing(sqlite3.connect(self.path, timeout=BUSY_S))
        self._db = self._closing.__enter__()
        return self._db

    def __exit__(self, kind: Any, value: Any, trace: Any) -> None:
        try:
            self._db.__exit__(kind, value, trace)
        finally:
            self._closing.__exit__(kind, value, trace)
