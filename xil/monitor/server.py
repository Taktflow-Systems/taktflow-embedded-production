# SPDX-License-Identifier: Apache-2.0
"""Web console of the exploration platform: campaign, coverage, findings, replay and a live world.

It only reads the campaign's state folder. The one thing it can change is a live world that it runs itself."""

from __future__ import annotations

import argparse
import json
import os
import threading
from collections.abc import Mapping
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from xil import registry
from xil.monitor.live import LiveSession
from xil.monitor.rules import allowed_edges
from xil.monitor.runs import MAX_LISTED, Runs
from xil.monitor.state import STALE_AFTER_S, StateDir, coverage_view
from xil.world import Manifest, load_manifest, manifest_from_dict

PACKAGE = Path(__file__).resolve().parent
STATIC = PACKAGE / "static"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
CAMPAIGN_PERIOD_S = 1.0
LIVE_PERIOD_S = 0.25
MAX_BODY = 10_000
CSP = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


def worlds() -> dict[str, Path | None]:
    """Worlds the live page may start: the built-in toy and the manifests of the profiles. None marks the toy."""
    found: dict[str, Path | None] = {"toy": None}
    for path in sorted((PACKAGE.parent / "profiles").glob("*/worlds/*.yaml")):
        found[f"{path.parent.parent.name}/{path.stem}"] = path
    return found


def _manifest(path: Path | None) -> Manifest:
    if path is None:
        from xil.testing.toy import toy_manifest

        return manifest_from_dict(toy_manifest())
    return load_manifest(path)


def _actions(profile: str) -> list[str]:
    """The profile's action space, so that a stimulus no run ever applied still shows as a hole."""
    try:
        return sorted(registry.create("profile", profile).action_space())
    except Exception:  # noqa: BLE001 - without a usable profile the applied stimuli are all that is known
        return []


def _count(query: Mapping[str, list[str]], name: str, default: int) -> int:
    """A number of the request between 0 and the longest list; anything else is the default."""
    try:
        value = int(query.get(name, [""])[0])
    except ValueError:
        return default
    return min(value, 1_000_000 if name == "offset" else MAX_LISTED) if value >= 0 else default


class Console:
    """What the request handlers share."""

    def __init__(self, state: str | Path, live: bool = True, profile: str = "zonal_vehicle"):
        self.state = StateDir(state)
        self.runs = Runs(Path(state) / "store", profile)
        self.profile = profile
        self.live_allowed = live
        self.session: LiveSession | None = None
        self.stopping = threading.Event()
        self.lock = threading.Lock()

    def campaign(self) -> dict[str, Any]:
        status, age = self.state.status()
        return {"present": status is not None, "status": status, "age_s": age, "stale_after_s": STALE_AFTER_S,
                "stale": age is None or age > STALE_AFTER_S, "history": self.state.history(),
                "findings": len(self.state.findings()), "features": len(self.state.features()),
                "corpus": self.state.corpus_size(), "folder_exists": self.state.root.is_dir()}

    def coverage(self) -> dict[str, Any]:
        features = self.state.features()
        profile = "toy" if str((self.state.status()[0] or {}).get("world", "")).startswith("toy") else self.profile
        allowed, names, source = allowed_edges(profile)
        return {**coverage_view(features, allowed, names, _actions(profile)), "allowed_source": source}

    def finding(self, key: str) -> dict[str, Any] | None:
        row = self.state.finding(key)
        if row is None:
            return None
        if not row.get("command"):
            world = row.get("world") or (self.state.status()[0] or {}).get("world") or "<world>"
            row["command"] = f"python -m xil run {Path(row['scenario_file']).as_posix()} --world {world}"
        run_id = row.get("run_id") or self._run_of(row)
        row["run_id"] = run_id
        row["verdicts"] = self._verdicts_of(run_id, row.get("signature"))
        return row

    def _run_of(self, finding: Mapping[str, Any]) -> str | None:
        """The newest kept run of the finding's scenario, else the newest with its signature."""
        return self.runs.find(str(finding.get("signature")), str(finding.get("scenario_id")))

    def _verdicts_of(self, run_id: str | None, signature: str | None) -> list[dict[str, Any]]:
        """The verdicts with their evidence, as the replayed run recorded them."""
        with self.lock:
            loaded = self.runs.load(run_id) if run_id else None
        if loaded is None:
            return []
        return [v for v in loaded[0].get("verdicts", []) if v.get("signature") == signature]

    def run(self, run_id: str, wanted: list[str]) -> dict[str, Any] | None:
        with self.lock:
            loaded = self.runs.load(run_id)
            if loaded is None:
                return None
            info, collector = loaded
            view = collector.view(wanted)
        view["verdicts"] = view["verdicts"] or info.get("verdicts", [])
        return {**info, "view": view, "state_names": allowed_edges(info.get("profile", self.profile))[1]}

    def live(self, wanted: list[str]) -> dict[str, Any]:
        base = {"allowed": self.live_allowed, "worlds": sorted(worlds()), "state": "off"}
        session = self.session
        if session is None:
            return base
        names = allowed_edges(session.manifest.profile)[1]
        return {**base, **session.snapshot(wanted), "state_names": names}

    def start_live(self, name: str) -> str:
        table = worlds()
        if name not in table:
            return f"unknown world {name!r}"
        with self.lock:
            if self.session and self.session.state in ("starting", "running"):
                return "a live world is already running; stop it first"
            try:
                manifest = _manifest(table[name])
            except Exception as exc:  # noqa: BLE001 - a broken manifest is an answer to the request
                return f"{type(exc).__name__}: {exc}"
            self.session = LiveSession(manifest)
        return ""

    def stop_live(self) -> str:
        if self.session is None:
            return "no live world is running"
        self.session.stop()
        return ""

    def close(self) -> None:
        self.stopping.set()
        if self.session:
            self.session.stop()


class Handler(BaseHTTPRequestHandler):
    server: "ConsoleServer"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        """Requests are not logged: the console polls all the time."""

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._safety_headers()
        self.end_headers()
        self.wfile.write(body)

    def _safety_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def _json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        self._send(status, json.dumps(data, default=str).encode(), "application/json")

    def _refuse(self, status: int, message: str) -> None:
        self.close_connection = True
        self._json({"error": message}, status)

    def _host_allowed(self) -> bool:
        """On a loopback address only loopback names are served, so no other web page can reach the console."""
        if self.server.server_address[0] not in LOOPBACK:
            return True
        return urlsplit(f"//{self.headers.get('Host', '')}").hostname in LOOPBACK

    def do_GET(self) -> None:  # noqa: N802 - name set by http.server
        if not self._host_allowed():
            return self._refuse(HTTPStatus.FORBIDDEN, "unknown host name")
        url = urlsplit(self.path)
        path = unquote(url.path)
        query = parse_qs(url.query)
        wanted = query.get("signal", [])[:12]
        if path.startswith("/api/"):
            return self._api(path.removeprefix("/api/").split("/"), wanted, query)
        return self._static("index.html" if path == "/" else path.removeprefix("/static/"))

    def _static(self, name: str) -> None:
        # The request's text reaches no file call: a UNC name alone would open a share and send the user's login hash.
        file = next((path for path in STATIC.iterdir() if path.name == name and path.suffix in TYPES), None)
        if file is None or not file.is_file():
            return self._refuse(HTTPStatus.NOT_FOUND, "not found")
        self._send(HTTPStatus.OK, file.read_bytes(), TYPES[file.suffix])

    def _api(self, parts: list[str], wanted: list[str], query: Mapping[str, list[str]]) -> None:
        console = self.server.console
        match parts:
            case ["campaign"]:
                data = console.campaign()
            case ["coverage"]:
                data = console.coverage()
            case ["findings"]:
                data = console.state.findings()
            case ["findings", key]:
                data = console.finding(key)
            case ["runs"]:
                data = console.runs.list(query.get("status", [""])[0], query.get("kept") == ["1"],
                                         _count(query, "offset", 0), _count(query, "limit", MAX_LISTED))
            case ["runs", run_id]:
                data = console.run(run_id, wanted)
            case ["live"]:
                data = console.live(wanted)
            case ["events"]:
                return self._stream(console.campaign, CAMPAIGN_PERIOD_S)
            case ["live", "events"]:
                return self._stream(lambda: console.live(wanted), LIVE_PERIOD_S)
            case _:
                data = None
        if data is None:
            return self._refuse(HTTPStatus.NOT_FOUND, "not found")
        return self._json(data)

    def _stream(self, produce: Any, period_s: float) -> None:
        """Server-sent events until the page leaves or the server stops."""
        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self._safety_headers()
        self.end_headers()
        stopping = self.server.console.stopping
        try:
            while not stopping.is_set():
                self.wfile.write(f"data: {json.dumps(produce(), default=str)}\n\n".encode())
                self.wfile.flush()
                stopping.wait(period_s)
        except OSError:
            return

    def do_POST(self) -> None:  # noqa: N802 - name set by http.server
        console = self.server.console
        if not self._host_allowed() or self.headers.get("X-Xil-Console") != "1":
            return self._refuse(HTTPStatus.FORBIDDEN, "not a request of the console")
        if not console.live_allowed:
            return self._refuse(HTTPStatus.FORBIDDEN, "the console was started read-only (--no-live)")
        body = self._body()
        if body is None:
            return self._refuse(HTTPStatus.BAD_REQUEST, "the body must be a small JSON object")
        match urlsplit(self.path).path:
            case "/api/live/start":
                error = console.start_live(str(body.get("world", "")))
            case "/api/live/stop":
                error = console.stop_live()
            case "/api/live/stimulus":
                args = body.get("args") or {}
                if console.session is None or not isinstance(args, dict):
                    error = "no live world is running, or args is not a table"
                else:
                    error = console.session.apply(str(body.get("action", "")), args)
            case _:
                return self._refuse(HTTPStatus.NOT_FOUND, "not found")
        return self._json({"error": error}, HTTPStatus.CONFLICT if error else HTTPStatus.OK)

    def _body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= MAX_BODY:
                return None
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True
    # Without this a second console on the same port would silently share it on Windows.
    allow_reuse_address = os.name != "nt"

    def __init__(self, address: tuple[str, int], console: Console):
        super().__init__(address, Handler)
        self.console = console

    def server_close(self) -> None:
        self.console.close()
        super().server_close()


def make_server(state: str | Path, host: str = "127.0.0.1", port: int = 8765, live: bool = True,
                profile: str = "zonal_vehicle") -> ConsoleServer:
    return ConsoleServer((host, port), Console(state, live, profile))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m xil console", description=__doc__.splitlines()[0])
    parser.add_argument("--state", required=True, help="state folder of the campaign")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1", help="listen address; anything but the default opens it up")
    parser.add_argument("--profile", default="zonal_vehicle", help="profile for runs that name none")
    parser.add_argument("--no-live", action="store_true", help="read-only: no live world can be started")
    args = parser.parse_args(argv)
    server = make_server(args.state, args.host, args.port, not args.no_live, args.profile)
    print(f"console on http://{args.host}:{server.server_address[1]}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
