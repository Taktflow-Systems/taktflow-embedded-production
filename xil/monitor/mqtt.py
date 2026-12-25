# SPDX-License-Identifier: Apache-2.0
"""Publishes a campaign's state folder to an MQTT broker as taktflow/xil/<world>/status, /coverage and /finding.

The world is in the topic, so data from software and from the bench stay apart. Needs paho-mqtt, which is optional.
It only reads the folder: a broker that is away or refuses never touches the campaign."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from typing import Any

from xil.monitor.state import STALE_AFTER_S, StateDir

ROOT = "taktflow/xil"
KINDS = ("status", "coverage", "finding")
RETAINED = {"status"}
COUNTS = ("pass", "fail", "inconclusive", "not_applicable", "unconfirmed", "engine")
CONNECT_S = 15.0
RESEND_S = 60.0  # findings go out again: a restarted broker or reader has no memory of them


def topic(world: str, kind: str) -> str:
    """The world is one topic level: characters that would add a level or a wildcard are replaced."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, not {kind!r}")
    return f"{ROOT}/{re.sub(r'[^A-Za-z0-9_.-]', '_', world) or 'unknown'}/{kind}"


def _status(status: dict[str, Any], age_s: float, now: float) -> dict[str, Any]:
    counts = status.get("counts") or {}
    workers = status.get("workers") or []
    state = str(status.get("state", "unknown"))
    return {
        "ts": now, "state": "stale" if age_s > STALE_AFTER_S and state in ("running", "stopping") else state,
        "age_s": round(age_s, 1), **{key: status[key] for key in
                                     ("runs", "runs_per_minute", "simulated_hours", "speed", "corpus") if key in status},
        "workers": sum(1 for w in workers if w.get("state") in ("running", "shrinking")),
        **{key: counts[key] for key in COUNTS if key in counts},
        **({"error": str(status.get("error", ""))} if state == "failed" else {}),
    }


class Publisher:
    """client needs publish(topic, payload, qos, retain), as a paho client has."""

    def __init__(self, state: StateDir, client: Any, world: str | None = None, clock=time.time):
        self.state, self.client, self.world, self.clock = state, client, world, clock
        self._findings: dict[str, tuple[int, float]] = {}
        self.pending: list[Any] = []  # what the client returned for the last publication

    def publish_once(self) -> int:
        """Publish what the folder holds now; returns the number of messages. A finding goes out when new, changed or due."""
        self.pending = []
        status, age_s = self.state.status()
        if status is None:
            return 0
        world = self.world or str(status.get("world") or "unknown")
        now = self.clock()
        features = self.state.features()
        findings = self.state.findings()
        groups: dict[str, int] = {}
        for name in features:
            group = name.partition(":")[0]
            groups[group] = groups.get(group, 0) + 1
        self._send(world, "status", _status(status, age_s or 0.0, now))
        self._send(world, "coverage", {"ts": now, "features": len(features), "findings": len(findings),
                                       "corpus": self.state.corpus_size(), "group": groups})
        return 2 + sum(self._finding(world, row, now) for row in findings)

    def _finding(self, world: str, row: dict[str, Any], now: float) -> int:
        count = int(row.get("count", 1))
        last = self._findings.get(row["key"])
        if last and last[0] == count and now - last[1] < RESEND_S:
            return 0
        self._findings[row["key"]] = count, now
        self._send(world, "finding", {
            "ts": now, "hash": row["key"], "signature": str(row.get("signature", row["key"])),
            "requirement": str(row.get("requirement") or "none"),
            "class": str(row.get("class") or row.get("kind") or "failure"), "count": count,
            "message": str(row.get("message", ""))})
        return 1

    def _send(self, world: str, kind: str, payload: dict[str, Any]) -> None:
        self.pending.append(self.client.publish(topic(world, kind), json.dumps(payload), 1, kind in RETAINED))


class Link:
    """Says on stderr why the broker is not reached; the client keeps the messages and reconnects by itself."""

    def __init__(self):
        self.answered, self.up, self._refused, self._said = threading.Event(), False, False, ""

    def say(self, text: str) -> None:
        if text != self._said:
            print(text, file=sys.stderr, flush=True)
            self._said = text

    def on_connect(self, client: Any, userdata: Any, flags: Any, reason: Any, *_: Any) -> None:
        self._refused = bool(getattr(reason, "is_failure", reason != 0))
        if self._refused:
            self.say(f"the broker refuses the connection: {reason} (check --username and XIL_MQTT_PASSWORD, "
                     "or the client certificate)")
        else:
            self.up = True
            if self._said:
                self.say("connected to the broker")
        self.answered.set()

    def on_disconnect(self, *_: Any) -> None:
        if self.up:
            self.say("the connection to the broker is lost: messages are kept and sent when it is back")
        elif not self._refused:
            self.say("the broker closed the connection before accepting it (check the client certificate)")
        self.up = self._refused = False

    def wait(self, seconds: float) -> bool:
        self.answered.wait(seconds)
        return self.up

    def close(self) -> None:
        self.up, self._refused = False, True  # our own disconnect is not a loss


def _connect(args: argparse.Namespace) -> tuple[Any, Link]:
    from paho.mqtt import client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2) if hasattr(mqtt, "CallbackAPIVersion") else mqtt.Client()
    if args.cafile:
        client.tls_set(ca_certs=args.cafile, certfile=args.cert, keyfile=args.key)
    if args.username:
        client.username_pw_set(args.username, os.environ.get("XIL_MQTT_PASSWORD"))
    link = Link()
    client.on_connect, client.on_disconnect = link.on_connect, link.on_disconnect
    # not at once after an outage: queued messages are lost if the broker's readers are not back yet
    client.reconnect_delay_set(min_delay=5, max_delay=30)
    port = args.port or (8883 if args.cafile else 1883)
    try:
        client.connect(args.broker, port, keepalive=60)
    except OSError as exc:
        link.say(f"cannot connect to the broker: {exc}; trying again")
    client.loop_start()  # also retries a first connection that failed
    return client, link


def _delivered(pending: list[Any]) -> bool:
    try:
        for info in pending:
            info.wait_for_publish(CONNECT_S)
        return all(info.is_published() for info in pending)
    except (RuntimeError, ValueError):
        return False


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m xil.monitor.mqtt", description=__doc__.splitlines()[0])
    parser.add_argument("--state", required=True, help="state folder of the campaign")
    parser.add_argument("--world", help="topic level; default: the world named in status.json")
    parser.add_argument("--broker", default="127.0.0.1")
    parser.add_argument("--port", type=int, help="default 1883, with --cafile 8883")
    parser.add_argument("--cafile", help="CA certificate; turns TLS on")
    parser.add_argument("--cert", help="client certificate")
    parser.add_argument("--key", help="client key")
    parser.add_argument("--username", help="password from the variable XIL_MQTT_PASSWORD")
    parser.add_argument("--interval", type=float, default=5.0, help="seconds between publications")
    parser.add_argument("--once", action="store_true", help="publish once and end")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    if args.username and not os.environ.get("XIL_MQTT_PASSWORD"):
        print("--username needs its password in the variable XIL_MQTT_PASSWORD", file=sys.stderr)
        return 1
    try:
        client, link = _connect(args)
    except ImportError:
        print("paho-mqtt is not installed: nothing is published (pip install paho-mqtt)", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"cannot connect to the broker: {exc}", file=sys.stderr)
        return 1
    publisher = Publisher(StateDir(args.state), client, args.world)
    try:
        if args.once and not link.wait(CONNECT_S):
            print("nothing is published: no connection to the broker", file=sys.stderr)
            return 1
        while True:
            if not publisher.publish_once():
                link.say(f"no status.json in {args.state}: nothing to publish yet")
                if args.once:
                    return 1
            elif args.once:
                if _delivered(publisher.pending):
                    return 0
                print("the broker did not confirm the messages", file=sys.stderr)
                return 1
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    finally:
        time.sleep(0.2)
        link.close()
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    raise SystemExit(main())
