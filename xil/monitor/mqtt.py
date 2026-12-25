# SPDX-License-Identifier: Apache-2.0
"""Publishes a campaign's state folder to an MQTT broker as taktflow/xil/<world>/status, /coverage and /finding.

The world is in the topic, so data from software and from the bench stay apart. Needs paho-mqtt, which is optional."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Any

from xil.monitor.state import STALE_AFTER_S, StateDir

ROOT = "taktflow/xil"
KINDS = ("status", "coverage", "finding")
RETAINED = {"status"}
COUNTS = ("pass", "fail", "inconclusive", "not_applicable", "unconfirmed", "engine")


def topic(world: str, kind: str) -> str:
    """The world is one topic level: characters that would add a level or a wildcard are replaced."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, not {kind!r}")
    return f"{ROOT}/{re.sub(r'[^A-Za-z0-9_.-]', '_', world) or 'unknown'}/{kind}"


def _status(status: dict[str, Any], age_s: float, now: float) -> dict[str, Any]:
    counts = status.get("counts") or {}
    workers = status.get("workers") or []
    return {
        "ts": now, "state": "stale" if age_s > STALE_AFTER_S else str(status.get("state", "unknown")),
        "age_s": round(age_s, 1), **{key: status[key] for key in
                                     ("runs", "runs_per_minute", "simulated_hours", "speed", "corpus") if key in status},
        "workers": sum(1 for w in workers if w.get("state") in ("running", "shrinking")),
        **{key: counts[key] for key in COUNTS if key in counts},
    }


class Publisher:
    """client needs publish(topic, payload, qos, retain), as a paho client has."""

    def __init__(self, state: StateDir, client: Any, world: str | None = None, clock=time.time):
        self.state, self.client, self.world, self.clock = state, client, world, clock
        self._findings: dict[str, int] = {}

    def publish_once(self) -> int:
        """Publish what the folder holds now; returns the number of messages. A finding goes out when it changed."""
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
        if self._findings.get(row["key"]) == count:
            return 0
        self._findings[row["key"]] = count
        self._send(world, "finding", {
            "ts": now, "hash": row["key"], "signature": str(row.get("signature", row["key"])),
            "requirement": str(row.get("requirement") or "none"),
            "class": str(row.get("class") or row.get("kind") or "failure"), "count": count,
            "message": str(row.get("message", ""))})
        return 1

    def _send(self, world: str, kind: str, payload: dict[str, Any]) -> None:
        self.client.publish(topic(world, kind), json.dumps(payload), 1, kind in RETAINED)


def _connect(args: argparse.Namespace) -> Any:
    from paho.mqtt import client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2) if hasattr(mqtt, "CallbackAPIVersion") else mqtt.Client()
    if args.cafile:
        client.tls_set(ca_certs=args.cafile, certfile=args.cert, keyfile=args.key)
    if args.username:
        client.username_pw_set(args.username, os.environ.get("XIL_MQTT_PASSWORD"))
    client.connect(args.broker, args.port or (8883 if args.cafile else 1883), keepalive=60)
    client.loop_start()
    return client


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
    try:
        client = _connect(args)
    except ImportError:
        print("paho-mqtt is not installed: nothing is published (pip install paho-mqtt)", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"cannot connect to the broker: {exc}", file=sys.stderr)
        return 1
    publisher = Publisher(StateDir(args.state), client, args.world)
    try:
        while True:
            publisher.publish_once()
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    finally:
        time.sleep(0.2)
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    raise SystemExit(main())
