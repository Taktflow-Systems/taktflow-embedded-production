#!/usr/bin/env python3
"""
@file       verdict_checker.py
@brief      SIL verdict checker — executes scenario YAML files against the
            Docker-based SIL platform and evaluates pass/fail verdicts
@aspice     SWE.5 — SW Component Verification & Integration
@iso        ISO 26262 Part 6, Section 10 — Software Integration & Testing
@date       2026-02-24

This module implements a TUV-grade SIL test verdict checker for the
taktflow-embedded platform.  It reads scenario definitions from YAML files,
orchestrates fault injection via the REST API, monitors CAN bus and MQTT
telemetry for expected responses, and produces JUnit XML reports with
full ISO 26262 traceability.

Observation channels:
    1. CAN bus (python-can on vcan0) — primary real-time observation
    2. MQTT (paho-mqtt)              — secondary telemetry observation
    3. Fault Injection REST API      — scenario control

Vehicle states (from plant_sim/simulator.py):
    0=INIT, 1=RUN, 2=DEGRADED, 3=LIMP, 4=SAFE_STOP, 5=SHUTDOWN
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Any, Optional

import uuid

import can
import cantools
import paho.mqtt.client as paho_mqtt
import requests
from junit_xml import TestCase, TestSuite

_SIL_DIR = str(Path(__file__).resolve().parent)
if _SIL_DIR not in sys.path:
    sys.path.insert(0, _SIL_DIR)
import scenario_checks

# ---------------------------------------------------------------------------
# Compose file discovery
# ---------------------------------------------------------------------------

def _find_compose_file() -> Path:
    """Find the docker-compose file, preferring dev layout."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    for name in ("docker-compose.dev.yml", "docker-compose.yml"):
        p = repo_root / "docker" / name
        if p.exists():
            return p
    return repo_root / "docker" / "docker-compose.dev.yml"


# ---------------------------------------------------------------------------
# DBC database (single load, used for all CAN signal decoding)
# ---------------------------------------------------------------------------
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_DBC = cantools.database.load_file(str(_REPO_ROOT / "gateway" / "taktflow_vehicle.dbc"))


def _dbc_decode(can_id: int, data: bytes) -> dict[str, Any]:
    """Decode a CAN frame using the DBC. Returns signal dict."""
    return _DBC.decode_message(can_id, data, decode_choices=False)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [VERDICT] %(levelname)-5s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("verdict_checker")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# ANSI color codes for terminal output
RED = "\033[0;31m"
GREEN = "\033[0;32m"
YELLOW = "\033[1;33m"
CYAN = "\033[0;36m"
BOLD = "\033[1m"
NC = "\033[0m"  # No Color


class VehicleState(IntEnum):
    """Vehicle state codes — must match plant_sim/simulator.py."""
    INIT = 0
    RUN = 1
    DEGRADED = 2
    LIMP = 3
    SAFE_STOP = 4
    SHUTDOWN = 5


# Human-readable name mapping
VEHICLE_STATE_NAMES: dict[str, int] = {
    "INIT": VehicleState.INIT,
    "RUN": VehicleState.RUN,
    "DEGRADED": VehicleState.DEGRADED,
    "LIMP": VehicleState.LIMP,
    "SAFE_STOP": VehicleState.SAFE_STOP,
    "SHUTDOWN": VehicleState.SHUTDOWN,
}

# CAN IDs for monitoring (from plant_sim/simulator.py)
CAN_VEHICLE_STATE = 0x100
CAN_STEERING_STATUS = 0x200
CAN_BRAKE_STATUS = 0x201
CAN_MOTOR_STATUS = 0x300
CAN_MOTOR_CURRENT = 0x301
CAN_MOTOR_TEMP = 0x302
CAN_BATTERY_STATUS = 0x303
CAN_DTC_BROADCAST = 0x500

# Default CAN channel
DEFAULT_CAN_CHANNEL = "vcan0"

# SIL time acceleration — scale all wall-clock waits and timeouts
_SIL_SCALE = max(1, min(100, int(os.environ.get("SIL_TIME_SCALE", "1"))))

# Default timeouts (virtual seconds — divided by SIL_TIME_SCALE for wall clock)
DEFAULT_SCENARIO_TIMEOUT_SEC = 60
DEFAULT_STATE_WAIT_TIMEOUT_SEC = 10
# A heartbeat is "active" when its newest frame is at most this many periods old
HEARTBEAT_MAX_MISSED = 5

# Motor RPM is decoded from DBC signal Motor_Status_MotorSpeed_RPM


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class VerdictEvidence:
    """Evidence collected during verdict evaluation."""
    description: str
    expected: str
    observed: str
    passed: bool
    timestamp: float = 0.0
    details: str = ""


@dataclass
class ScenarioResult:
    """Result of a single scenario execution."""
    scenario_id: str
    scenario_name: str
    description: str
    verifies: list[str]
    aspice: str
    passed: bool
    duration_sec: float
    verdicts: list[VerdictEvidence] = field(default_factory=list)
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# CAN Bus Monitor
# ---------------------------------------------------------------------------

class CANBusMonitor:
    """Threaded CAN bus monitor that captures messages and tracks state.

    Runs a background listener on vcan0 and maintains:
      - Current vehicle state (from 0x100)
      - Latest CAN messages by arbitration ID
      - History of state transitions with timestamps
      - Motor RPM tracking
    """

    def __init__(self, channel: str = DEFAULT_CAN_CHANNEL) -> None:
        self.channel = channel
        self._bus: Optional[can.Bus] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._lock = threading.Lock()

        # Monitored state
        self._vehicle_state: int = VehicleState.INIT
        self._state_transitions: list[tuple[float, int]] = []
        self._latest_messages: dict[int, tuple[float, can.Message]] = {}
        self._message_history: dict[int, list[tuple[float, can.Message]]] = {}
        self._motor_rpm: int = 0
        self._can_ids_seen: set[int] = set()

    def newest_frame_time(self) -> float:
        """Receive time of the newest frame of any ID since the last reset."""
        with self._lock:
            return max((ts for ts, _ in self._latest_messages.values()), default=0.0)

    def start(self) -> None:
        """Start the CAN bus listener thread."""
        if self._running:
            return
        try:
            self._bus = can.interface.Bus(
                channel=self.channel,
                interface="socketcan",
            )
        except Exception as exc:
            log.error("Failed to open CAN bus '%s': %s", self.channel, exc)
            raise
        self._running = True
        self._thread = threading.Thread(
            target=self._listener_loop,
            daemon=True,
            name="can-monitor",
        )
        self._thread.start()
        log.info("CAN bus monitor started on %s", self.channel)

    def stop(self) -> None:
        """Stop the CAN bus listener thread."""
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        if self._bus is not None:
            self._bus.shutdown()
            self._bus = None
        log.info("CAN bus monitor stopped")

    def reset(self) -> None:
        """Clear all captured state for a new scenario."""
        with self._lock:
            self._state_transitions.clear()
            self._latest_messages.clear()
            self._message_history.clear()
            self._motor_rpm = 0
            self._can_ids_seen.clear()
            self._vehicle_state = VehicleState.INIT

    @property
    def vehicle_state(self) -> int:
        """Current vehicle state (thread-safe read)."""
        with self._lock:
            return self._vehicle_state

    @property
    def motor_rpm(self) -> int:
        """Current motor RPM (thread-safe read)."""
        with self._lock:
            return self._motor_rpm

    @property
    def state_transitions(self) -> list[tuple[float, int]]:
        """Copy of state transition history [(timestamp, state), ...]."""
        with self._lock:
            return list(self._state_transitions)

    def get_latest_message(self, can_id: int) -> Optional[tuple[float, can.Message]]:
        """Get the most recent message for a CAN ID, or None."""
        with self._lock:
            return self._latest_messages.get(can_id)

    def get_message_history(self, can_id: int) -> list[tuple[float, can.Message]]:
        """Get all captured messages for a CAN ID."""
        with self._lock:
            return list(self._message_history.get(can_id, []))

    def has_seen_can_id(self, can_id: int) -> bool:
        """Check if a specific CAN ID has been observed."""
        with self._lock:
            return can_id in self._can_ids_seen

    def wait_for_state(
        self,
        target_state: int,
        timeout_sec: float = DEFAULT_STATE_WAIT_TIMEOUT_SEC,
    ) -> bool:
        """Block until vehicle reaches the target state or timeout.

        Args:
            target_state: The VehicleState value to wait for.
            timeout_sec: Maximum seconds to wait.

        Returns:
            True if target state was reached, False on timeout.
        """
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if self.vehicle_state == target_state:
                return True
            # Also check state transition history (catches transient states)
            with self._lock:
                if any(s == target_state for _, s in self._state_transitions):
                    return True
            time.sleep(0.01)  # 10ms polling for fast state transitions
        return False

    def wait_for_can_message(
        self,
        can_id: int,
        timeout_sec: float = 5.0,
    ) -> Optional[tuple[float, can.Message]]:
        """Wait until a specific CAN ID is received or timeout.

        Args:
            can_id: The CAN arbitration ID to wait for.
            timeout_sec: Maximum seconds to wait.

        Returns:
            (timestamp, message) tuple or None on timeout.
        """
        # Record the current message count for this ID
        with self._lock:
            initial_count = len(self._message_history.get(can_id, []))

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            with self._lock:
                history = self._message_history.get(can_id, [])
                if len(history) > initial_count:
                    return history[-1]
            time.sleep(0.05)
        return None

    def _listener_loop(self) -> None:
        """Background loop that reads CAN messages."""
        assert self._bus is not None
        while self._running:
            try:
                msg = self._bus.recv(timeout=0.1)
            except can.CanError:
                continue
            if msg is None:
                continue

            ts = time.monotonic()
            arb_id = msg.arbitration_id

            with self._lock:
                self._can_ids_seen.add(arb_id)
                self._latest_messages[arb_id] = (ts, msg)

                # Capped only against runaway: time windows are judged from this history
                if arb_id not in self._message_history:
                    self._message_history[arb_id] = []
                hist = self._message_history[arb_id]
                hist.append((ts, msg))
                if len(hist) > 100_000:
                    hist[:] = hist[-50_000:]

                # Track vehicle state from 0x100
                if arb_id == CAN_VEHICLE_STATE and len(msg.data) >= 3:
                    decoded = _dbc_decode(arb_id, msg.data)
                    new_state = int(decoded.get("Vehicle_State_Mode", 0))
                    if new_state != self._vehicle_state:
                        self._state_transitions.append((ts, new_state))
                        log.debug(
                            "Vehicle state: %s -> %s",
                            _state_name(self._vehicle_state),
                            _state_name(new_state),
                        )
                    self._vehicle_state = new_state

                # Track motor RPM from 0x300
                if arb_id == CAN_MOTOR_STATUS and len(msg.data) >= 5:
                    decoded = _dbc_decode(arb_id, msg.data)
                    self._motor_rpm = int(decoded.get(
                        "Motor_Status_MotorSpeed_RPM", 0
                    ))


# ---------------------------------------------------------------------------
# MQTT Monitor
# ---------------------------------------------------------------------------

class MQTTMonitor:
    """MQTT subscriber that captures telemetry messages for verdict checking.

    Subscribes to taktflow/# and stores the latest message per topic.
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 1883,
    ) -> None:
        self._host = host
        self._port = port
        self._client: Optional[paho_mqtt.Client] = None
        self._lock = threading.Lock()
        self._messages: dict[str, tuple[float, dict[str, Any]]] = {}
        self._history: dict[str, list[tuple[float, dict[str, Any]]]] = {}
        self._connected = False

    def start(self) -> None:
        """Connect to MQTT broker and start listening."""
        self._client = paho_mqtt.Client(
            paho_mqtt.CallbackAPIVersion.VERSION2,
            client_id="taktflow-sil-verdict-checker",
        )
        # Broker runs with allow_anonymous=false (hardened since 1bf6c48);
        # authenticate with the shared service credentials like every other
        # SIL component (see sil_test_lib.py).
        mqtt_user = os.environ.get("MQTT_USER", "taktflow")
        mqtt_pass = os.environ.get("MQTT_PASSWORD", "taktflow-dev")
        if mqtt_user:
            self._client.username_pw_set(mqtt_user, mqtt_pass)
        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message
        try:
            self._client.connect(self._host, self._port, keepalive=30)
            self._client.loop_start()
            log.info(
                "MQTT monitor connecting to %s:%d", self._host, self._port
            )
        except Exception as exc:
            log.warning("MQTT monitor failed to connect: %s", exc)

    def stop(self) -> None:
        """Disconnect from MQTT broker."""
        if self._client is not None:
            self._client.loop_stop()
            self._client.disconnect()
            self._client = None
        log.info("MQTT monitor stopped")

    def reset(self) -> None:
        """Clear all captured messages for a new scenario."""
        with self._lock:
            self._messages.clear()
            self._history.clear()

    def get_history(self, topic: str) -> list[tuple[float, dict[str, Any]]]:
        with self._lock:
            return list(self._history.get(topic, []))

    def get_latest(self, topic: str) -> Optional[dict[str, Any]]:
        """Get the latest parsed JSON message for a topic, or None."""
        with self._lock:
            entry = self._messages.get(topic)
            return entry[1] if entry is not None else None

    def wait_for_message(
        self,
        topic: str,
        timeout_sec: float = 5.0,
    ) -> Optional[dict[str, Any]]:
        """Wait for a message on a specific topic.

        Args:
            topic: MQTT topic to wait for.
            timeout_sec: Maximum seconds to wait.

        Returns:
            Parsed JSON dict or None on timeout.
        """
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            with self._lock:
                entry = self._messages.get(topic)
                if entry is not None:
                    return entry[1]
            time.sleep(0.1)
        return None

    def _on_connect(
        self,
        client: paho_mqtt.Client,
        userdata: Any,
        flags: Any,
        rc: Any,
        properties: Any = None,
    ) -> None:
        """MQTT on_connect callback."""
        if hasattr(rc, 'value'):
            rc_val = rc.value
        else:
            rc_val = rc
        if rc_val == 0:
            self._connected = True
            client.subscribe("taktflow/#", qos=0)
            client.subscribe("vehicle/#", qos=0)
            log.info("MQTT monitor connected and subscribed to taktflow/# and vehicle/#")
        else:
            log.warning("MQTT connect failed with rc=%s", rc)

    def _on_message(
        self,
        client: paho_mqtt.Client,
        userdata: Any,
        msg: paho_mqtt.MQTTMessage,
    ) -> None:
        """MQTT on_message callback."""
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            payload = {"raw": msg.payload.hex()}

        with self._lock:
            self._messages[msg.topic] = (time.monotonic(), payload)
            self._history.setdefault(msg.topic, []).append((time.monotonic(), payload))


# ---------------------------------------------------------------------------
# Scenario Executor
# ---------------------------------------------------------------------------

class ScenarioExecutor:
    """Executes scenario steps and evaluates verdicts.

    Reads scenario YAML definitions and orchestrates:
      1. Setup (reset, wait for RUN state)
      2. Step execution (fault injection, docker commands, waits)
      3. Verdict evaluation (CAN state, messages, motor shutdown, MQTT)
      4. Teardown (reset, restart containers)
    """

    def __init__(
        self,
        can_monitor: CANBusMonitor,
        mqtt_monitor: MQTTMonitor,
        fault_api_url: str = "http://localhost:8091",
        default_timeout_sec: int = DEFAULT_SCENARIO_TIMEOUT_SEC,
    ) -> None:
        self._can = can_monitor
        self._mqtt = mqtt_monitor
        self._fault_api_url = fault_api_url
        self._default_timeout_sec = default_timeout_sec

        # Unique client ID for fault API control lock
        self._client_id = str(uuid.uuid4())

        # Baseline storage for record_baseline / comparison verdicts
        self._baseline_motor_rpm: Optional[int] = None
        self._baseline_battery_soc: Optional[int] = None
        self._baseline_alive_counters: dict[int, int] = {}

        # Analysis results storage for build/static_analysis step actions
        self._analysis_results: dict[str, dict[str, Any]] = {}

        self._deadline = scenario_checks.Deadline()
        self._stimulus: Optional[scenario_checks.Stimulus] = None
        self._observation_start = 0.0

    def acquire_control_lock(self) -> None:
        """Acquire the fault API control lock at suite start."""
        try:
            resp = self._fault_api_call(
                "POST",
                f"{self._fault_api_url}/api/fault/lock",
            )
            log.info("Acquired fault API control lock: %s", self._client_id)
        except Exception as exc:
            log.warning("Could not acquire control lock: %s", exc)

    def release_control_lock(self) -> None:
        """Release the fault API control lock at suite end."""
        try:
            resp = requests.delete(
                f"{self._fault_api_url}/api/fault/lock",
                headers={"X-Client-Id": self._client_id},
                timeout=10,
            )
            log.info("Released fault API control lock")
        except Exception as exc:
            log.warning("Could not release control lock: %s", exc)

    def _fault_api_call(
        self, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        """Call fault API with retry for post-restart resilience.

        Sends X-Client-Id header on all calls and retries on connection
        errors, timeouts, and HTTP 403/503 (lock conflict / service restart).
        """
        max_retries = 10
        backoff_sec = 5
        timeout = kwargs.pop("timeout", 60)
        headers = kwargs.pop("headers", {})
        headers["X-Client-Id"] = self._client_id
        for attempt in range(max_retries):
            try:
                self._deadline.check()
                resp = requests.request(
                    method, url, timeout=max(0.1, self._deadline.bound(timeout)),
                    headers=headers, **kwargs,
                )
                resp.raise_for_status()
                return resp
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else 0
                if status in (403, 503) and attempt < max_retries - 1:
                    log.warning(
                        "  Fault API attempt %d/%d HTTP %d: %s — retrying in %ds",
                        attempt + 1, max_retries, status, exc, backoff_sec,
                    )
                    time.sleep(self._deadline.bound(backoff_sec))
                else:
                    raise
            except (requests.ConnectionError, requests.Timeout) as exc:
                if attempt < max_retries - 1:
                    log.warning(
                        "  Fault API attempt %d/%d failed: %s — retrying in %ds",
                        attempt + 1, max_retries, exc, backoff_sec,
                    )
                    time.sleep(self._deadline.bound(backoff_sec))
                else:
                    raise

    def execute_scenario(self, scenario_path: Path) -> ScenarioResult:
        """Execute a single scenario YAML file and return the result.

        Args:
            scenario_path: Path to the scenario YAML file.

        Returns:
            ScenarioResult with pass/fail verdicts and evidence.
        """
        # Load scenario YAML, refusing anything this runner would ignore
        try:
            scenario = scenario_checks.load_scenario(scenario_path)
        except scenario_checks.ScenarioError as exc:
            log.error("Scenario refused: %s", exc)
            return ScenarioResult(
                scenario_id=scenario_path.stem,
                scenario_name=scenario_path.stem,
                description="",
                verifies=[],
                aspice="SWE.5",
                passed=False,
                duration_sec=0.0,
                error=str(exc),
            )

        scenario_id = scenario.get("id", scenario_path.stem)
        scenario_name = scenario.get("name", scenario_path.stem)
        description = scenario.get("description", "")
        verifies = scenario.get("verifies", [])
        aspice = scenario.get("aspice", "SWE.5")
        timeout_sec = scenario.get(
            "timeout_sec", self._default_timeout_sec
        )

        log.info(
            "%s--- Scenario: %s (%s) ---%s",
            BOLD, scenario_name, scenario_id, NC,
        )
        log.info("  Description: %s", description)
        log.info("  Verifies: %s", ", ".join(verifies))
        log.info("  Timeout: %ds", timeout_sec)

        start_time = time.monotonic()
        self._deadline = scenario_checks.Deadline(timeout_sec)
        self._stimulus = None

        # Reset monitors and baselines for fresh observation
        self._can.reset()
        self._mqtt.reset()
        self._baseline_motor_rpm = None
        self._baseline_battery_soc = None
        self._baseline_alive_counters.clear()
        self._analysis_results.clear()

        verdict_results: list[VerdictEvidence] = []
        error: Optional[str] = None
        phase = "Setup failed"
        try:
            for step in scenario.get("setup", []):
                self._run_step(step)

            # Reset monitors again after setup to capture only scenario events
            self._can.reset()
            self._mqtt.reset()
            self._stimulus = None

            # Re-synchronize vehicle state from live CAN before starting steps.
            # CVC broadcasts 0x100 at 100Hz — wait for the first frame to arrive
            # so _vehicle_state reflects reality, not the default INIT from reset().
            self._can.wait_for_can_message(0x100, timeout_sec=self._deadline.bound(3.0))

            # Record the observation start time
            observation_start = time.monotonic()

            phase = "Step execution failed"
            for step in scenario.get("steps", []):
                self._run_step(step)

            phase = "Verdict evaluation failed"
            for vdef in scenario.get("verdicts", []):
                verdict_results.append(self._evaluate_verdict(vdef, observation_start))
                self._deadline.check()
        except scenario_checks.ScenarioTimeout as exc:
            error = str(exc)
        except Exception as exc:
            error = f"{phase}: {exc}"
            if self._deadline.expired:
                error = f"{self._deadline.message} ({error})"
        finally:
            # Teardown restores the platform, so the deadline does not apply to it
            self._deadline = scenario_checks.Deadline()
            for step in scenario.get("teardown", []):
                try:
                    self._execute_step(step)
                except Exception as exc:
                    log.warning("Teardown step failed (non-fatal): %s", exc)

        if error:
            log.error("  %s", error)

        duration = time.monotonic() - start_time
        all_passed = (error is None and bool(verdict_results)
                      and all(v.passed for v in verdict_results))

        # Log verdict summary
        for v in verdict_results:
            status = f"{GREEN}PASS{NC}" if v.passed else f"{RED}FAIL{NC}"
            log.info(
                "  [%s] %s: expected=%s, observed=%s",
                status, v.description, v.expected, v.observed,
            )
            if v.details:
                log.info("         %s", v.details)

        overall = f"{GREEN}PASS{NC}" if all_passed else f"{RED}FAIL{NC}"
        log.info(
            "  Result: [%s] %s (%.1fs)\n",
            overall, scenario_name, duration,
        )

        return ScenarioResult(
            scenario_id=scenario_id,
            scenario_name=scenario_name,
            description=description,
            verifies=verifies,
            aspice=aspice,
            passed=all_passed,
            duration_sec=duration,
            verdicts=verdict_results,
            error=error,
        )

    # -- Step execution ---

    def _run_step(self, step: dict[str, Any]) -> None:
        """One setup or scenario step under the deadline; remembers the last stimulus."""
        began = time.monotonic()
        self._execute_step(step)
        stimulus = scenario_checks.stimulus_of(step.get("action", ""), began)
        self._stimulus = stimulus or self._stimulus
        self._deadline.check()

    def _execute_step(self, step: dict[str, Any]) -> None:
        """Execute a single scenario step.

        Supported actions:
            reset              — POST /api/fault/reset
            inject_scenario    — POST /api/fault/scenario/{name}
            wait               — sleep for N seconds
            wait_state         — wait for vehicle to reach a state
            docker_stop        — docker stop <container>
            docker_start       — docker start <container>
            verify_heartbeat   — confirm a heartbeat CAN ID is present
        """
        action = step.get("action", "")
        log.debug("  Step: %s %s", action, step)

        if action == "reset":
            resp = self._fault_api_call(
                "POST",
                f"{self._fault_api_url}/api/fault/reset",
            )
            log.info("  [STEP] Reset: %s", resp.json())
            # Clear stale CAN/MQTT data from the previous lifecycle so
            # subsequent wait_state checks use fresh post-reset frames.
            self._can.reset()
            self._mqtt.reset()

        elif action == "inject_scenario":
            name = step["name"]
            resp = self._fault_api_call(
                "POST",
                f"{self._fault_api_url}/api/fault/scenario/{name}",
            )
            log.info("  [STEP] Injected scenario: %s", name)

        elif action == "wait":
            seconds = float(step.get("seconds", 1))
            wall_sec = seconds / _SIL_SCALE
            log.info("  [STEP] Waiting %.1fs virtual (%.1fs wall)...",
                     seconds, wall_sec)
            time.sleep(self._deadline.bound(wall_sec))

        elif action == "wait_state":
            state_name = step.get("state", "RUN")
            target = VEHICLE_STATE_NAMES.get(state_name, VehicleState.RUN)
            # wait_state uses wall-clock timeout — not scaled, because it
            # waits for real infrastructure events (container boot, ECU init)
            timeout = float(step.get("timeout", DEFAULT_STATE_WAIT_TIMEOUT_SEC))
            log.info(
                "  [STEP] Waiting for vehicle state %s (timeout: %.0fs wall)...",
                state_name, timeout,
            )
            reached = self._can.wait_for_state(target, timeout_sec=self._deadline.bound(timeout))
            if not reached:
                raise TimeoutError(
                    f"Vehicle did not reach state {state_name} "
                    f"within {timeout}s (current: "
                    f"{_state_name(self._can.vehicle_state)})"
                )
            log.info("  [STEP] Vehicle reached state %s", state_name)

        elif action == "docker_stop":
            container = step["container"]
            log.info("  [STEP] Stopping container: %s", container)
            compose_file = _find_compose_file()
            subprocess.run(
                [
                    "docker", "compose",
                    "-f", str(compose_file),
                    "stop", container,
                ],
                timeout=max(0.1, self._deadline.bound(30)),
                check=True,
                capture_output=True,
            )

        elif action == "docker_start":
            container = step["container"]
            log.info("  [STEP] Starting container: %s", container)
            compose_file = _find_compose_file()
            subprocess.run(
                [
                    "docker", "compose",
                    "-f", str(compose_file),
                    "start", container,
                ],
                timeout=max(0.1, self._deadline.bound(30)),
                check=True,
                capture_output=True,
            )

        elif action == "verify_heartbeat":
            can_id = _parse_int(step.get("can_id", 0))
            ecu = step.get("ecu", "unknown")
            log.info(
                "  [STEP] Verifying heartbeat for %s (0x%03X)...",
                ecu, can_id,
            )
            result = self._can.wait_for_can_message(
                can_id, timeout_sec=self._deadline.bound(3.0))
            if result is None:
                raise TimeoutError(
                    f"Heartbeat 0x{can_id:03X} ({ecu}) not detected "
                    f"within 3s"
                )
            log.info("  [STEP] Heartbeat confirmed for %s", ecu)

        elif action == "record_baseline":
            metric = step.get("metric", "")
            if metric == "motor_rpm":
                self._baseline_motor_rpm = self._can.motor_rpm
                log.info(
                    "  [STEP] Recorded baseline motor_rpm = %d",
                    self._baseline_motor_rpm,
                )
            elif metric == "battery_soc":
                latest = self._can.get_latest_message(CAN_BATTERY_STATUS)
                if latest is not None and len(latest[1].data) >= 5:
                    decoded = _dbc_decode(CAN_BATTERY_STATUS, latest[1].data)
                    self._baseline_battery_soc = int(decoded.get(
                        "Battery_Status_Level", 0
                    ))
                else:
                    self._baseline_battery_soc = None
                log.info(
                    "  [STEP] Recorded baseline battery_soc = %s",
                    self._baseline_battery_soc,
                )
            elif metric == "alive_counters":
                self._baseline_alive_counters.clear()
                for can_id_val in [
                    CAN_VEHICLE_STATE, CAN_MOTOR_STATUS, CAN_BATTERY_STATUS,
                ]:
                    latest = self._can.get_latest_message(can_id_val)
                    if latest is not None and len(latest[1].data) >= 1:
                        decoded = _dbc_decode(can_id_val, latest[1].data)
                        # E2E AliveCounter signal name varies per message
                        for key, val in decoded.items():
                            if "AliveCounter" in key:
                                counter = int(val) & 0x0F
                                self._baseline_alive_counters[can_id_val] = counter
                                break
                log.info(
                    "  [STEP] Recorded baseline alive_counters: %s",
                    {f"0x{k:03X}": v
                     for k, v in self._baseline_alive_counters.items()},
                )
            else:
                log.warning(
                    "  [STEP] Unknown baseline metric: %s", metric
                )

        elif action == "inject_raw_can":
            can_id = _parse_int(step.get("can_id", 0))
            data_list = step.get("data", [])
            data_bytes = bytes(data_list)
            log.info(
                "  [STEP] Injecting raw CAN frame: "
                "ID=0x%03X, data=%s (%d bytes)",
                can_id, data_bytes.hex(), len(data_bytes),
            )
            bus = can.interface.Bus(
                channel=self._can.channel,
                interface="socketcan",
            )
            try:
                msg = can.Message(
                    arbitration_id=can_id,
                    data=data_bytes,
                    is_extended_id=False,
                )
                bus.send(msg)
                log.info("  [STEP] Raw CAN frame sent")
            finally:
                bus.shutdown()

        elif action == "docker_restart":
            containers = step.get("containers", [])
            if isinstance(containers, str):
                containers = [containers]
            log.info(
                "  [STEP] Restarting containers: %s",
                ", ".join(containers),
            )
            # Use docker compose restart (service names, not container names)
            compose_file = _find_compose_file()
            for ctr in containers:
                subprocess.run(
                    [
                        "docker", "compose",
                        "-f", str(compose_file),
                        "restart", ctr,
                    ],
                    timeout=max(0.1, self._deadline.bound(60)),
                    check=True,
                    capture_output=True,
                )
                log.info("  [STEP] Restarted container: %s", ctr)

        elif action == "inject_fault":
            fault_type = step.get("type", "")
            value = step.get("value")
            log.info(
                "  [STEP] Injecting fault: type=%s, value=%s",
                fault_type, value,
            )
            payload: dict[str, Any] = {}
            if value is not None:
                payload["value"] = value
            resp = self._fault_api_call(
                "POST",
                f"{self._fault_api_url}/api/fault/scenario/{fault_type}",
                json=payload if payload else None,
            )
            log.info("  [STEP] Fault injected: %s", resp.json())

        elif action == "build":
            target = step.get("target", "all")
            build_dir = (
                Path(__file__).resolve().parent.parent.parent
            )
            cmd = step.get("command", f"make build-{target}")
            log.info("  [STEP] Building: %s (in %s)", cmd, build_dir)
            result = subprocess.run(
                cmd.split(),
                cwd=str(build_dir),
                timeout=max(0.1, self._deadline.bound(300)),
                capture_output=True,
                text=True,
            )
            self._analysis_results["build"] = {
                "exit_code": result.returncode,
                "output": result.stdout + result.stderr,
            }
            log.info(
                "  [STEP] Build completed: exit_code=%d",
                result.returncode,
            )

        elif action == "static_analysis":
            tool = step.get("tool", "cppcheck")
            target_path = step.get("path", "firmware/")
            build_dir = (
                Path(__file__).resolve().parent.parent.parent
            )
            if tool == "cppcheck":
                cmd = [
                    "cppcheck",
                    "--addon=misra",
                    "--error-exitcode=1",
                    "--quiet",
                    str(build_dir / target_path),
                ]
            else:
                cmd = step.get("command", tool).split()
            log.info("  [STEP] Static analysis: %s", " ".join(cmd))
            result = subprocess.run(
                cmd,
                cwd=str(build_dir),
                timeout=max(0.1, self._deadline.bound(300)),
                capture_output=True,
                text=True,
            )
            self._analysis_results["static_analysis"] = {
                "exit_code": result.returncode,
                "output": result.stdout + result.stderr,
            }
            # Alias: verdict looks up by tool name (e.g. "cppcheck")
            if tool:
                self._analysis_results[tool] = self._analysis_results["static_analysis"]
            log.info(
                "  [STEP] Static analysis completed: exit_code=%d",
                result.returncode,
            )

        elif action == "grep_absent":
            pattern = step.get("pattern", "")
            search_path = step.get("path", "firmware/")
            build_dir = (
                Path(__file__).resolve().parent.parent.parent
            )
            log.info(
                "  [STEP] Checking pattern absent: '%s' in %s",
                pattern, search_path,
            )
            result = subprocess.run(
                ["grep", "-r", pattern, str(build_dir / search_path)],
                timeout=max(0.1, self._deadline.bound(60)),
                capture_output=True,
                text=True,
            )
            # grep returns 0 if found, 1 if not found — we want NOT found
            # 1 means not found; 2 means grep could not search, which proves nothing
            absent = result.returncode == 1
            self._analysis_results["grep_absent"] = {
                "exit_code": 0 if absent else 1,
                "output": (
                    "Pattern not found (good)"
                    if absent
                    else f"Pattern found or not searched:\n{(result.stdout + result.stderr)[:1000]}"
                ),
            }
            # Alias for verdict lookup by tool name
            self._analysis_results["grep"] = self._analysis_results["grep_absent"]
            log.info(
                "  [STEP] grep_absent: pattern '%s' %s",
                pattern,
                "absent (PASS)" if absent else "FOUND (FAIL)",
            )

        elif action == "linker_map_check":
            map_file = step.get("map_file", "")
            max_flash_pct = float(step.get("max_flash_percent", 90))
            build_dir = (
                Path(__file__).resolve().parent.parent.parent
            )
            map_path = build_dir / map_file
            log.info(
                "  [STEP] Checking linker map: %s (max %s%%)",
                map_path, max_flash_pct,
            )
            if not map_path.exists():
                self._analysis_results["linker_map_check"] = {
                    "exit_code": 1,
                    "output": f"Map file not found: {map_path}",
                }
                self._analysis_results["linker"] = self._analysis_results["linker_map_check"]
                log.warning("  [STEP] Map file not found: %s", map_path)
            else:
                map_content = map_path.read_text(encoding="utf-8",
                                                  errors="replace")
                self._analysis_results["linker_map_check"] = {
                    "exit_code": 1,
                    "output": (
                        f"Map file found ({len(map_content)} bytes), "
                        f"max_flash_percent={max_flash_pct} is not evaluated"
                    ),
                }
                # Alias for verdict lookup by tool name
                self._analysis_results["linker"] = self._analysis_results["linker_map_check"]
                log.info("  [STEP] Linker map check done")

        elif action == "timing_analysis":
            deadline_ms = float(step.get("deadline_ms", 10))
            target = step.get("target", "all_runnables")
            log.info(
                "  [STEP] Timing analysis: target=%s, deadline=%sms",
                target, deadline_ms,
            )
            # Timing analysis is typically done offline with tools like
            # AbsInt aiT or Rapita — for SIL we check the RTE config
            # periods are within deadline
            self._analysis_results["timing_analysis"] = {
                "exit_code": 1,
                "output": (
                    f"Timing analysis not performed: "
                    f"target={target}, deadline={deadline_ms}ms. "
                    f"Full WCET analysis requires target hardware."
                ),
            }
            # Alias for verdict lookup by tool name
            self._analysis_results["timing"] = self._analysis_results["timing_analysis"]
            log.info("  [STEP] Timing analysis recorded")

        else:
            raise ValueError(f"Unknown step action: {action}")

    # -- Verdict evaluation ---

    def _evaluate_verdict(
        self,
        vdef: dict[str, Any],
        observation_start: float,
    ) -> VerdictEvidence:
        """Evaluate a single verdict definition against observed data.

        Supported verdict types:
            vehicle_state       — check current vehicle state
            can_message         — check for a CAN message (presence + field checks)
            can_message_absent  — check that a CAN ID was NOT received
            motor_shutdown      — check that motor RPM drops to 0
            mqtt_message        — check for an MQTT message field value
            dtc_broadcast       — check for a specific DTC on 0x500
            heartbeat_loss      — verify a heartbeat CAN ID stopped arriving
            motor_rpm_unchanged — verify motor RPM did not change (rejected cmd)
            motor_tracking      — verify motor RPM is tracking (non-zero)
            e2e_error_count     — verify E2E errors were counted (MQTT)
            steering_rate_limit — verify steering rate was limited
            no_active_faults    — verify no active DTCs on bus
            dtc_preserved       — verify a DTC from earlier is still in history
            fault_priority      — verify highest-severity fault is active state
            power_derating      — verify motor power was reduced (derating)
        """
        vtype = vdef.get("type", "")
        description = vdef.get("description", vtype)
        within_ms = float(vdef.get("within_ms", 5000))
        self._observation_start = observation_start

        if vtype == "vehicle_state":
            return self._verdict_vehicle_state(vdef, description, within_ms)

        elif vtype == "can_message":
            return self._verdict_can_message(
                vdef, description, within_ms, observation_start
            )

        elif vtype == "can_message_absent":
            return self._verdict_can_message_absent(
                vdef, description, within_ms
            )

        elif vtype == "motor_shutdown":
            return self._verdict_motor_shutdown(vdef, description, within_ms)

        elif vtype == "mqtt_message":
            return self._verdict_mqtt_message(vdef, description, within_ms)

        elif vtype == "dtc_broadcast":
            return self._verdict_dtc_broadcast(vdef, description, within_ms)

        elif vtype == "heartbeat_loss":
            return self._verdict_heartbeat_loss(vdef, description, within_ms)

        elif vtype == "motor_rpm_unchanged":
            return self._verdict_motor_rpm_unchanged(
                vdef, description, within_ms
            )

        elif vtype == "motor_tracking":
            return self._verdict_motor_tracking(
                vdef, description, within_ms, observation_start
            )

        elif vtype == "e2e_error_count":
            return self._verdict_e2e_error_count(
                vdef, description, within_ms
            )

        elif vtype == "steering_rate_limit":
            return self._verdict_steering_rate_limit(
                vdef, description, within_ms
            )

        elif vtype == "no_active_faults":
            return self._verdict_no_active_faults(
                vdef, description, within_ms
            )

        elif vtype == "dtc_preserved":
            return self._verdict_dtc_preserved(vdef, description, within_ms)

        elif vtype == "fault_priority":
            return self._verdict_fault_priority(vdef, description, within_ms)

        elif vtype == "power_derating":
            return self._verdict_power_derating(vdef, description, within_ms)

        elif vtype == "alive_counter_wrap":
            return self._verdict_alive_counter_wrap(
                vdef, description, within_ms
            )

        elif vtype == "all_heartbeats_active":
            return self._verdict_all_heartbeats_active(
                vdef, description, within_ms
            )

        elif vtype == "battery_soc_monotonic":
            return self._verdict_battery_soc_monotonic(
                vdef, description, within_ms
            )

        elif vtype == "can_timing_jitter":
            return self._verdict_can_timing_jitter(
                vdef, description, within_ms
            )

        elif vtype == "motor_temp_stable":
            return self._verdict_motor_temp_stable(
                vdef, description, within_ms
            )

        elif vtype == "no_stuck_signals":
            return self._verdict_no_stuck_signals(
                vdef, description, within_ms
            )

        elif vtype == "mqtt_payload_field":
            return self._verdict_mqtt_payload_field(
                vdef, description, within_ms
            )

        elif vtype == "http_request":
            return self._verdict_http_request(vdef, description, within_ms)

        elif vtype == "file_exists":
            return self._verdict_file_exists(vdef, description, within_ms)

        elif vtype == "analysis_result":
            return self._verdict_analysis_result(
                vdef, description, within_ms
            )

        else:
            return VerdictEvidence(
                description=f"Unknown verdict type: {vtype}",
                expected="N/A",
                observed="N/A",
                passed=False,
                timestamp=time.monotonic(),
                details=f"Verdict type '{vtype}' is not supported",
            )

    def _limit_base(self) -> scenario_checks.Stimulus:
        """What within_ms is counted from: the last stimulus, else the observation start."""
        start = self._observation_start
        return self._stimulus or scenario_checks.Stimulus(start, start, False)

    def _window(
        self, vdef: dict[str, Any], default_sec: float = 5.0, state: bool = False,
    ) -> tuple[float, float]:
        """Time span whose evidence counts for one verdict."""
        if "within_ms" not in vdef:
            opens, closes = self._observation_start, time.monotonic() + default_sec / _SIL_SCALE
        else:
            base = self._limit_base()
            opens = base.began if state else base.frames_from
            closes = base.ended + float(vdef["within_ms"]) / 1000.0 / _SIL_SCALE
        return opens, min(closes, self._deadline.end)

    def _wait_sec(self, vdef: dict[str, Any], default_sec: float) -> float:
        """How long a verdict watches; within_ms replaces the default."""
        if "within_ms" in vdef:
            default_sec = float(vdef["within_ms"]) / 1000.0
        return self._deadline.bound(default_sec / _SIL_SCALE)

    def _motor_rpm_frames(self, opens: float, closes: float) -> list[tuple[float, int]]:
        frames = scenario_checks.between(
            self._can.get_message_history(CAN_MOTOR_STATUS), opens, closes)
        return [(ts, int(_dbc_decode(CAN_MOTOR_STATUS, msg.data)["Motor_Status_MotorSpeed_RPM"]))
                for ts, msg in frames if len(msg.data) >= 5]

    def _mqtt_message(
        self, vdef: dict[str, Any], topic: str, within_ms: float,
    ) -> Optional[dict[str, Any]]:
        if "within_ms" not in vdef:
            return self._mqtt.wait_for_message(
                topic, timeout_sec=self._deadline.bound(within_ms / 1000.0 / _SIL_SCALE))
        opens, closes = self._window(vdef, state=True)
        found = scenario_checks.until(closes, lambda: scenario_checks.between(
            self._mqtt.get_history(topic), opens, closes) or None)
        return found[-1][1] if found else None

    def _verdict_vehicle_state(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify the vehicle reached an expected state.

        Checks:
            1. Whether the expected state was observed in the state
               transition history.
            2. Whether the current state matches.
        """
        expected_name = vdef.get("expected", "RUN")
        expected_val = VEHICLE_STATE_NAMES.get(expected_name, -1)

        # Accept SHUTDOWN as equivalent to SAFE_STOP — SHUTDOWN is a
        # more conservative safe state.  In SIL, Docker container
        # restart/kill escalates SAFE_STOP → SHUTDOWN via SC relay kill.
        safe_states = {expected_val}
        if expected_val == VehicleState.SAFE_STOP:
            safe_states.add(VehicleState.SHUTDOWN)

        def states(opens: float, closes: float) -> list[int]:
            return scenario_checks.vehicle_states(
                self._can.get_message_history(CAN_VEHICLE_STATE), opens, closes)

        if vdef.get("continuous"):
            # Held for the whole observation: no other state in any frame
            _, closes = self._window(vdef, state=True)
            scenario_checks.until(closes, lambda: states(self._observation_start, closes) or None)
            seen = states(self._observation_start, time.monotonic())
            passed = bool(seen) and all(s in safe_states for s in seen)
        else:
            opens, closes = self._window(vdef, state=True)
            passed = scenario_checks.until(
                closes, lambda: safe_states.intersection(states(opens, closes)) or None) is not None
            seen = states(opens, closes)

        changes = [_state_name(s) for i, s in enumerate(seen) if i == 0 or s != seen[i - 1]]
        return VerdictEvidence(
            description=description or f"Vehicle state = {expected_name}",
            expected=expected_name,
            observed=_state_name(seen[-1]) if seen else "No Vehicle_State (0x100) received",
            passed=passed,
            timestamp=time.monotonic(),
            details=f"States observed: {changes}",
        )

    def _verdict_can_message(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
        observation_start: float = 0.0,
    ) -> VerdictEvidence:
        """Verify a specific CAN message was received with expected values.

        Checks:
            1. A CAN message with the specified ID was received (since
               observation_start OR as a new frame within within_ms).
            2. The signal named by ``field`` meets expected / expected_above /
               expected_below, on the newest frame or (match: any) on any frame.
            3. Raw ``field_checks`` (byte/mask/expected) all pass.
        """
        can_id = _parse_int(vdef.get("can_id", 0))
        result = self._find_frame(vdef, can_id, within_ms, observation_start)

        if result is None:
            return VerdictEvidence(
                description=description
                or f"CAN message 0x{can_id:03X} received",
                expected=f"CAN 0x{can_id:03X} within {within_ms:.0f}ms",
                observed=f"No CAN 0x{can_id:03X} message received in time",
                passed=False,
                timestamp=time.monotonic(),
            )

        data = result[1].data
        all_checks_pass, check_details = _check_bytes(vdef.get("field_checks", []), data)
        if "field" in vdef:
            matched, detail = scenario_checks.value_matches(vdef, bytes(data))
            all_checks_pass = all_checks_pass and matched
            check_details.append(detail)

        return VerdictEvidence(
            description=description
            or f"CAN message 0x{can_id:03X} field checks",
            expected=f"CAN 0x{can_id:03X} with matching fields",
            observed=f"CAN 0x{can_id:03X} data={data.hex()}",
            passed=all_checks_pass,
            timestamp=time.monotonic(),
            details="; ".join(check_details),
        )

    def _find_frame(
        self,
        vdef: dict[str, Any],
        can_id: int,
        within_ms: float,
        observation_start: float,
    ) -> Optional[tuple[float, can.Message]]:
        """Frame to judge in the window: the newest one, or with match: any one that fits."""
        opens, closes = self._window(vdef, within_ms / 1000.0)

        def frames() -> list[tuple[float, can.Message]]:
            return scenario_checks.between(self._can.get_message_history(can_id), opens, closes)

        def usable() -> Optional[tuple[float, can.Message]]:
            found = frames()
            if vdef.get("match") == "any":
                found = [e for e in found
                         if scenario_checks.value_matches(vdef, bytes(e[1].data))[0]]
            return found[-1] if found else None

        result = scenario_checks.until(closes, usable)
        # A frame that does not fit is still the evidence to report
        seen = frames()
        return result if result is not None else (seen[-1] if seen else None)

    def _verdict_motor_shutdown(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify that Motor_Status is received and reports 0 RPM."""
        opens, closes = self._window(vdef)

        def stopped() -> Optional[bool]:
            frames = self._motor_rpm_frames(opens, closes)
            return True if frames and frames[-1][1] == 0 else None

        passed = scenario_checks.until(closes, stopped) is not None
        frames = self._motor_rpm_frames(opens, closes)

        return VerdictEvidence(
            description=description or "Motor RPM = 0",
            expected="RPM = 0",
            observed=(f"RPM = {frames[-1][1]}" if frames
                      else "No Motor_Status (0x300) received in time"),
            passed=passed,
            timestamp=time.monotonic(),
            details=f"Limit {within_ms:.0f}ms for motor shutdown",
        )

    def _verdict_mqtt_message(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify an MQTT message was received with an expected field value."""
        topic = vdef.get("topic", "")
        field_name = vdef.get("field", "")
        expected_raw = vdef.get("expected")

        msg = self._mqtt_message(vdef, topic, within_ms)

        if msg is None:
            return VerdictEvidence(
                description=description
                or f"MQTT {topic}.{field_name}",
                expected=f"{field_name}={expected_raw}",
                observed="No MQTT message received",
                passed=False,
                timestamp=time.monotonic(),
            )

        # Navigate nested fields (e.g., "motor.overcurrent")
        actual = msg
        for part in field_name.split("."):
            if isinstance(actual, dict):
                actual = actual.get(part)
            else:
                actual = None
                break

        # Type-aware comparison; a message without the field is no evidence
        passed = False
        if actual is None:
            passed = False
        elif isinstance(expected_raw, bool):
            passed = actual is True if expected_raw else actual is False
        elif isinstance(expected_raw, (int, float)):
            passed = actual == expected_raw
        elif isinstance(expected_raw, str):
            passed = str(actual) == expected_raw
        else:
            passed = actual == expected_raw

        return VerdictEvidence(
            description=description
            or f"MQTT {topic}.{field_name} = {expected_raw}",
            expected=f"{field_name}={expected_raw}",
            observed=f"{field_name}={actual}",
            passed=passed,
            timestamp=time.monotonic(),
            details=f"Topic: {topic}, Full message keys: {list(msg.keys()) if isinstance(msg, dict) else 'N/A'}",
        )

    def _verdict_dtc_broadcast(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify a specific DTC was broadcast on CAN 0x500.

        DTC_Broadcast frame layout (from Dem.c):
            [0]    DTC_Number high  (24-bit UDS DTC, big-endian)
            [1]    DTC_Number mid
            [2]    DTC_Number low
            [3]    DTC_Status       (ISO 14229 status byte)
            [4]    ECU_Source        (0x01=CVC, 0x02=FZC, 0x03=RZC, 0x04=SC)
            [5]    OccurrenceCount
            [6..7] Reserved
        """
        can_id = _parse_int(vdef.get("can_id", CAN_DTC_BROADCAST))
        expected_dtc = _parse_int(vdef.get("dtc_code", 0))
        expected_source = vdef.get("ecu_source")
        opens, closes = self._window(vdef, within_ms / 1000.0, state=True)

        def frames() -> list[tuple[float, can.Message]]:
            return scenario_checks.between(self._can.get_message_history(can_id), opens, closes)

        def wanted() -> Optional[bool]:
            for _, msg in frames():
                if len(msg.data) >= 5:
                    decoded = _dbc_decode(can_id, msg.data)
                    source = int(decoded["DTC_Broadcast_ECU_Source"])
                    if (int(decoded["DTC_Broadcast_Number"]) == expected_dtc
                            and expected_source in (None, source)):
                        return True
            return None

        scenario_checks.until(closes, wanted)
        history = frames()

        # Search history for matching DTC
        for ts, msg in history:
            if len(msg.data) < 5:
                continue
            decoded = _dbc_decode(can_id, msg.data)
            dtc_num = int(decoded.get("DTC_Broadcast_Number", 0))
            source = int(decoded.get("DTC_Broadcast_ECU_Source", 0))
            if dtc_num == expected_dtc:
                source_match = (
                    expected_source is None or source == expected_source
                )
                if source_match:
                    return VerdictEvidence(
                        description=description
                        or f"DTC 0x{expected_dtc:06X} broadcast",
                        expected=(
                            f"DTC=0x{expected_dtc:06X}"
                            + (
                                f", source={expected_source}"
                                if expected_source is not None
                                else ""
                            )
                        ),
                        observed=(
                            f"DTC=0x{dtc_num:06X}, "
                            f"status=0x{int(decoded.get('DTC_Broadcast_Status', 0)):02X}, "
                            f"source={source}"
                        ),
                        passed=True,
                        timestamp=time.monotonic(),
                        details=f"Found in {len(history)} DTC messages",
                    )

        # Not found
        dtcs_seen = []
        for _, msg in history:
            if len(msg.data) >= 5:
                d = _dbc_decode(can_id, msg.data)
                dtc_num = int(d.get("DTC_Broadcast_Number", 0))
                dtcs_seen.append(f"0x{dtc_num:06X}")

        return VerdictEvidence(
            description=description
            or f"DTC 0x{expected_dtc:06X} broadcast",
            expected=f"DTC=0x{expected_dtc:06X}",
            observed=f"DTCs seen: {dtcs_seen}" if dtcs_seen else "No DTC messages",
            passed=False,
            timestamp=time.monotonic(),
            details=f"Searched {len(history)} DTC frames on 0x{can_id:03X}",
        )

    def _verdict_heartbeat_loss(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify that a heartbeat CAN ID stopped arriving.

        A heartbeat loss is confirmed if no new messages arrive on the
        specified CAN ID within the given time window. This means the
        ECU has stopped broadcasting (container stopped, bus-off, etc.).
        """
        can_id = _parse_int(vdef.get("can_id", 0))
        wait_sec = within_ms / 1000.0 / _SIL_SCALE

        # Silence must begin by the limit and hold for one more limit
        closes = time.monotonic()
        if "within_ms" in vdef:
            closes = self._limit_base().ended + wait_sec
        time.sleep(self._deadline.bound(max(closes - time.monotonic(), 0.0) + wait_sec))

        late = [ts for ts, _ in self._can.get_message_history(can_id) if ts > closes]

        return VerdictEvidence(
            description=description
            or f"Heartbeat loss on 0x{can_id:03X}",
            expected=f"0x{can_id:03X} silent {within_ms:.0f}ms after the stimulus",
            observed=f"{len(late)} messages on 0x{can_id:03X} after the limit",
            passed=not late,
            timestamp=time.monotonic(),
        )

    def _verdict_motor_rpm_unchanged(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify motor RPM did not change (corrupted command was rejected).

        Captures RPM before and after the observation window and checks
        that the values are identical or within a small tolerance.
        """
        start = time.monotonic()
        time.sleep(self._wait_sec(vdef, 5.0))
        earlier = self._motor_rpm_frames(0.0, start)[-1:]
        during = [f for f in self._motor_rpm_frames(start, float("inf")) if f not in earlier]
        frames = earlier + during

        # Allow small jitter (1 RPM) from physics simulation noise
        tolerance = int(vdef.get("tolerance", 1))
        if during and len(frames) >= 2:
            delta = abs(frames[-1][1] - frames[0][1])
            passed = delta <= tolerance
            observed = f"RPM: {frames[0][1]} -> {frames[-1][1]} (delta={delta})"
        else:
            passed, observed = False, "No Motor_Status (0x300) received during the observation"

        return VerdictEvidence(
            description=description or "Motor RPM unchanged",
            expected=f"RPM change <= {tolerance}",
            observed=observed,
            passed=passed,
            timestamp=time.monotonic(),
        )

    def _verdict_motor_tracking(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
        observation_start: float = 0.0,
    ) -> VerdictEvidence:
        """Verify motor RPM is non-zero (motor is tracking commands).

        Checks Motor_Status (0x300) history since observation_start for any
        frame with RPM > 0.  Falls back to live polling if no history match.
        """
        opens, closes = self._window(vdef)

        def turning() -> Optional[tuple[float, int]]:
            return next((f for f in self._motor_rpm_frames(opens, closes) if f[1] > 0), None)

        found = scenario_checks.until(closes, turning)
        frames = self._motor_rpm_frames(opens, closes)
        if found:
            observed = f"RPM = {found[1]}"
        elif frames:
            observed = f"RPM = {frames[-1][1]}"
        else:
            observed = "No Motor_Status (0x300) received in time"

        return VerdictEvidence(
            description=description or "Motor RPM tracking",
            expected="RPM > 0",
            observed=observed,
            passed=found is not None,
            timestamp=time.monotonic(),
            details=f"Limit {within_ms:.0f}ms",
        )

    def _verdict_e2e_error_count(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify E2E error count increased (via MQTT telemetry).

        Checks the MQTT topic taktflow/telemetry/e2e (or configured topic)
        for an error_count field that is greater than 0.
        """
        topic = vdef.get("topic", "taktflow/telemetry/e2e")
        field_name = vdef.get("field", "error_count")
        min_errors = int(vdef.get("min_errors", 1))

        msg = self._mqtt_message(vdef, topic, within_ms)

        if msg is None:
            return VerdictEvidence(
                description=description or "E2E error count",
                expected=f"{field_name} >= {min_errors}",
                observed="No MQTT message received",
                passed=False,
                timestamp=time.monotonic(),
                details=f"Topic: {topic}",
            )

        actual = msg.get(field_name, 0)
        passed = isinstance(actual, (int, float)) and actual >= min_errors

        return VerdictEvidence(
            description=description or "E2E error count",
            expected=f"{field_name} >= {min_errors}",
            observed=f"{field_name} = {actual}",
            passed=passed,
            timestamp=time.monotonic(),
            details=f"Topic: {topic}",
        )

    def _verdict_steering_rate_limit(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify steering rate was limited (fault detected).

        Checks Steering_Status (0x200) for a fault flag indicating
        the steering rate limit was violated.
        """
        if "within_ms" in vdef:
            opens, closes = self._window(vdef)

            def frames() -> list[tuple[float, can.Message]]:
                return scenario_checks.between(
                    self._can.get_message_history(CAN_STEERING_STATUS), opens, closes)

            def faulted() -> Optional[tuple[float, can.Message]]:
                return next((e for e in frames() if _dbc_decode(
                    CAN_STEERING_STATUS, e[1].data)["Steering_Status_SteerFaultStatus"]), None)

            result = scenario_checks.until(closes, faulted) or (frames() or [None])[-1]
        else:
            result = self._can.wait_for_can_message(
                CAN_STEERING_STATUS,
                timeout_sec=self._deadline.bound(within_ms / 1000.0 / _SIL_SCALE))

        if result is None:
            return VerdictEvidence(
                description=description or "Steering rate limit active",
                expected="Steering fault flag set",
                observed="No Steering_Status message",
                passed=False,
                timestamp=time.monotonic(),
            )

        _, msg = result
        decoded = _dbc_decode(CAN_STEERING_STATUS, msg.data)
        fault_status = int(decoded.get("Steering_Status_SteerFaultStatus", 0))
        has_fault = fault_status != 0

        return VerdictEvidence(
            description=description or "Steering rate limit active",
            expected="Steering fault flag != 0",
            observed=f"SteerFaultStatus = {fault_status}",
            passed=has_fault,
            timestamp=time.monotonic(),
            details=f"Steering_Status data: {msg.data.hex()}",
        )

    def _verdict_no_active_faults(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify no active DTCs are on the bus.

        Checks DTC_Broadcast (0x500) history for any message with
        DTC_Status == 0x01 (active). If none found, the verdict passes.
        """
        window_start = time.monotonic()
        time.sleep(self._wait_sec(vdef, 1.0))  # Brief observation window
        # Without a live bus, the absence of a DTC says nothing
        live = self._can.newest_frame_time() >= window_start

        history = self._can.get_message_history(CAN_DTC_BROADCAST)
        active_dtcs: list[str] = []

        for _, msg in history:
            if len(msg.data) < 5:
                continue
            decoded = _dbc_decode(CAN_DTC_BROADCAST, msg.data)
            status = int(decoded.get("DTC_Broadcast_Status", 0))
            if status & 0x01:  # bit 0 = test_failed
                dtc_num = int(decoded.get("DTC_Broadcast_Number", 0))
                active_dtcs.append(f"0x{dtc_num:06X}")

        passed = live and len(active_dtcs) == 0

        return VerdictEvidence(
            description=description or "No active faults",
            expected="0 active DTCs",
            observed=(f"{len(active_dtcs)} active DTCs: {active_dtcs}" if live
                      else "No CAN frame received during the observation"),
            passed=passed,
            timestamp=time.monotonic(),
            details=f"Checked {len(history)} DTC frames",
        )

    def _verdict_dtc_preserved(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify a DTC from a previous phase is still in the DTC history.

        This checks that fault memory is preserved across state transitions
        (e.g., the DTC from the fault phase is still accessible after
        recovery to RUN state).
        """
        expected_dtc = _parse_int(vdef.get("dtc_code", 0))
        # Wait for any DTC messages
        time.sleep(self._wait_sec(vdef, 2.0))
        history = self._can.get_message_history(CAN_DTC_BROADCAST)

        for _, msg in history:
            if len(msg.data) >= 3:
                decoded = _dbc_decode(CAN_DTC_BROADCAST, msg.data)
                dtc_num = int(decoded.get("DTC_Broadcast_Number", 0))
                if dtc_num == expected_dtc:
                    return VerdictEvidence(
                        description=description
                        or f"DTC 0x{expected_dtc:06X} preserved",
                        expected=f"DTC 0x{expected_dtc:06X} in history",
                        observed=f"Found DTC 0x{dtc_num:06X}",
                        passed=True,
                        timestamp=time.monotonic(),
                    )

        return VerdictEvidence(
            description=description
            or f"DTC 0x{expected_dtc:06X} preserved",
            expected=f"DTC 0x{expected_dtc:06X} in history",
            observed=f"Not found in {len(history)} DTC messages",
            passed=False,
            timestamp=time.monotonic(),
        )

    def _verdict_fault_priority(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify the highest-severity fault determines the vehicle state.

        When multiple faults are active, the vehicle state should reflect
        the most critical one. SAFE_STOP > LIMP > DEGRADED > RUN.
        """
        expected_name = vdef.get("expected_state", "SAFE_STOP")
        expected_val = VEHICLE_STATE_NAMES.get(expected_name, -1)
        opens, closes = self._window(vdef, state=True)

        def states() -> list[int]:
            return scenario_checks.vehicle_states(
                self._can.get_message_history(CAN_VEHICLE_STATE), opens, closes)

        # Severity order: RUN(1) < DEGRADED(2) < LIMP(3) < SAFE_STOP(4)
        passed = scenario_checks.until(
            closes, lambda: True if any(s >= expected_val for s in states()) else None) is not None
        seen = states()

        return VerdictEvidence(
            description=description
            or f"Fault priority -> {expected_name}",
            expected=f"State >= {expected_name} ({expected_val})",
            observed=(f"State = {_state_name(seen[-1])} ({seen[-1]})" if seen
                      else "No Vehicle_State (0x100) received"),
            passed=passed,
            timestamp=time.monotonic(),
        )

    def _verdict_power_derating(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify motor power was reduced (derating due to overtemp/fault).

        Checks that motor RPM decreased from a previous level, indicating
        the power output was limited. Compares the current RPM against the
        maximum observed RPM in the history.
        """
        time.sleep(self._wait_sec(vdef, 2.0))

        history = self._can.get_message_history(CAN_MOTOR_STATUS)
        if not history:
            return VerdictEvidence(
                description=description or "Power derating",
                expected="RPM decreased (derating)",
                observed="No Motor_Status messages",
                passed=False,
                timestamp=time.monotonic(),
            )

        # Extract RPM values from history
        rpms: list[int] = []
        for _, msg in history:
            if len(msg.data) >= 5:
                decoded = _dbc_decode(CAN_MOTOR_STATUS, msg.data)
                rpm = int(decoded.get("Motor_Status_MotorSpeed_RPM", 0))
                rpms.append(rpm)

        if not rpms:
            return VerdictEvidence(
                description=description or "Power derating",
                expected="RPM decreased (derating)",
                observed="No valid RPM data",
                passed=False,
                timestamp=time.monotonic(),
            )

        max_rpm = max(rpms)
        current_rpm = rpms[-1]
        # Derating means the latest RPM is lower than the peak
        passed = max_rpm > 0 and current_rpm < max_rpm

        return VerdictEvidence(
            description=description or "Power derating",
            expected=f"Current RPM < peak RPM (derating)",
            observed=f"Peak RPM={max_rpm}, current RPM={current_rpm}",
            passed=passed,
            timestamp=time.monotonic(),
            details=f"RPM samples: {len(rpms)}, range: {min(rpms)}-{max_rpm}",
        )

    def _verdict_can_message_absent(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify that a specific CAN ID was NOT received.

        Used to confirm that a corrupted/invalid command was rejected
        and not forwarded onto the bus.
        """
        can_id = _parse_int(vdef.get("can_id", 0))
        wait_sec = within_ms / 1000.0 / _SIL_SCALE

        # Wait the observation period
        time.sleep(self._deadline.bound(wait_sec))

        # Check if the message was seen
        seen = self._can.has_seen_can_id(can_id)

        return VerdictEvidence(
            description=description
            or f"CAN 0x{can_id:03X} absent",
            expected=f"CAN 0x{can_id:03X} NOT received",
            observed=(
                f"CAN 0x{can_id:03X} WAS received"
                if seen
                else f"CAN 0x{can_id:03X} correctly absent"
            ),
            passed=not seen,
            timestamp=time.monotonic(),
        )

    def _verdict_alive_counter_wrap(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify E2E alive counters wrap correctly over the observation period.

        Checks that the 4-bit alive counter in byte 0 (upper nibble) of
        E2E-protected messages wraps properly and shows the expected
        minimum number of wrap-arounds.
        """
        can_ids = [_parse_int(x) for x in vdef.get("can_ids", [])]
        counter_bits = int(vdef.get("counter_bits", 4))
        counter_max = (1 << counter_bits) - 1
        expected_wraps_min = int(vdef.get("expected_wraps_min", 1))

        results: list[str] = [] if can_ids else ["no CAN ID listed"]
        all_passed = bool(can_ids)

        for can_id in can_ids:
            history = self._can.get_message_history(can_id)
            if len(history) < 2:
                results.append(
                    f"0x{can_id:03X}: fewer than two messages"
                )
                all_passed = False
                continue

            # Extract alive counter values via DBC decode
            counters: list[int] = []
            for _, msg in history:
                if len(msg.data) >= 1:
                    decoded = _dbc_decode(can_id, msg.data)
                    # Find the AliveCounter signal (name varies per message)
                    for key, val in decoded.items():
                        if "AliveCounter" in key:
                            counters.append(int(val) & counter_max)
                            break

            # Count wraps: a wrap occurs when the counter value decreases
            # (e.g. 15 -> 0 for a 4-bit counter).
            wraps = 0
            for i in range(1, len(counters)):
                if counters[i] < counters[i - 1]:
                    wraps += 1

            ok = len(counters) >= 2 and wraps >= expected_wraps_min
            if not ok:
                all_passed = False
            results.append(
                f"0x{can_id:03X}: {wraps} wraps "
                f"({'OK' if ok else 'LOW'})"
            )

        return VerdictEvidence(
            description=description or "Alive counter wraps",
            expected=f">= {expected_wraps_min} wraps per CAN ID",
            observed="; ".join(results),
            passed=all_passed,
            timestamp=time.monotonic(),
        )

    def _verdict_all_heartbeats_active(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify all specified heartbeat CAN IDs are actively broadcasting.

        Checks that each listed CAN ID has been received recently.
        """
        can_ids = [_parse_int(x) for x in vdef.get("can_ids", [])]
        interval_ms = float(vdef.get("interval_ms", 50))

        max_age = HEARTBEAT_MAX_MISSED * interval_ms / 1000.0 / _SIL_SCALE

        # Wait briefly to collect messages
        time.sleep(self._wait_sec(vdef, 1.0))

        results: list[str] = [] if can_ids else ["no CAN ID listed"]
        all_active = bool(can_ids)

        for can_id in can_ids:
            result = self._can.get_latest_message(can_id)
            if result is None:
                results.append(f"0x{can_id:03X}: NOT received")
                all_active = False
            elif time.monotonic() - result[0] > max_age:
                results.append(f"0x{can_id:03X}: stopped")
                all_active = False
            else:
                results.append(f"0x{can_id:03X}: active")

        return VerdictEvidence(
            description=description or "All heartbeats active",
            expected=f"All {len(can_ids)} heartbeats present",
            observed="; ".join(results),
            passed=all_active,
            timestamp=time.monotonic(),
        )

    def _verdict_battery_soc_monotonic(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify battery SOC changes monotonically (decreasing during drive).

        Checks Battery_Status (0x303) byte 2 (SOC percentage) values
        are monotonically decreasing (or non-increasing).
        """
        can_id = _parse_int(vdef.get("can_id", CAN_BATTERY_STATUS))
        direction = vdef.get("direction", "decreasing")
        field_name = vdef.get("field", "Battery_Status_Level")

        history = self._can.get_message_history(can_id)
        if not history:
            return VerdictEvidence(
                description=description or "Battery SOC monotonic",
                expected=f"SOC monotonically {direction}",
                observed="No Battery_Status messages",
                passed=False,
                timestamp=time.monotonic(),
            )

        # Extract SOC (Battery_Status_Level) from Battery_Status (0x303)
        soc_values: list[int] = []
        for _, msg in history:
            if len(msg.data) >= 5:
                decoded = _dbc_decode(CAN_BATTERY_STATUS, msg.data)
                raw = int(decoded.get(field_name, 0))
                if raw <= 100:
                    soc_values.append(raw)

        if len(soc_values) < 2:
            return VerdictEvidence(
                description=description or "Battery SOC monotonic",
                expected=f"SOC monotonically {direction}",
                observed=f"Only {len(soc_values)} SOC sample(s)",
                passed=False,
                timestamp=time.monotonic(),
            )

        # Check monotonicity
        violations = 0
        for i in range(1, len(soc_values)):
            if direction == "decreasing":
                if soc_values[i] > soc_values[i - 1]:
                    violations += 1
            else:  # increasing
                if soc_values[i] < soc_values[i - 1]:
                    violations += 1

        passed = violations == 0

        return VerdictEvidence(
            description=description or "Battery SOC monotonic",
            expected=f"SOC monotonically {direction} (0 violations)",
            observed=(
                f"SOC range: {soc_values[0]}% -> {soc_values[-1]}%, "
                f"{violations} violations in {len(soc_values)} samples"
            ),
            passed=passed,
            timestamp=time.monotonic(),
        )

    def _verdict_can_timing_jitter(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify CAN message timing jitter is within bounds.

        Checks that the interval between consecutive messages on each
        CAN ID does not deviate more than max_jitter_ms from the
        nominal interval.
        """
        can_ids = [_parse_int(x) for x in vdef.get("can_ids", [])]
        # Scale nominal interval by SIL_TIME_SCALE: wall-clock intervals
        # are shorter by the acceleration factor.
        nominal_ms = float(vdef.get("nominal_interval_ms", 50)) / _SIL_SCALE
        # Do NOT scale max_jitter_ms — Docker scheduling jitter is absolute
        # wall-clock (~2-5 ms) regardless of time acceleration factor.
        max_jitter_ms = float(vdef.get("max_jitter_ms", 10))

        results: list[str] = [] if can_ids else ["no CAN ID listed"]
        all_passed = bool(can_ids)

        for can_id in can_ids:
            history = self._can.get_message_history(can_id)
            if len(history) < 2:
                results.append(f"0x{can_id:03X}: insufficient samples")
                all_passed = False
                continue

            # Calculate intervals
            intervals_ms: list[float] = []
            for i in range(1, len(history)):
                dt = (history[i][0] - history[i - 1][0]) * 1000.0
                intervals_ms.append(dt)

            max_deviation = max(
                abs(dt - nominal_ms) for dt in intervals_ms
            )
            ok = max_deviation <= max_jitter_ms
            if not ok:
                all_passed = False

            avg_interval = sum(intervals_ms) / len(intervals_ms)
            results.append(
                f"0x{can_id:03X}: avg={avg_interval:.1f}ms, "
                f"max_dev={max_deviation:.1f}ms "
                f"({'OK' if ok else 'JITTER'})"
            )

        return VerdictEvidence(
            description=description or "CAN timing jitter",
            expected=f"Jitter <= {max_jitter_ms}ms from {nominal_ms}ms nominal",
            observed="; ".join(results),
            passed=all_passed,
            timestamp=time.monotonic(),
        )

    def _verdict_motor_temp_stable(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify motor temperature stays below a threshold.

        Checks Motor_Temp (0x302) for temperature values. The temperature
        encoding is platform-specific; we read the raw 16-bit value from
        bytes 2-3 and apply the DBC scale.
        """
        can_id = _parse_int(vdef.get("can_id", CAN_MOTOR_TEMP))
        max_temp_c = float(vdef.get("max_temp_c", 90))

        history = self._can.get_message_history(can_id)
        if not history:
            return VerdictEvidence(
                description=description or "Motor temp stable",
                expected=f"Temp < {max_temp_c}C",
                observed="No Motor_Temp messages",
                passed=False,
                timestamp=time.monotonic(),
            )

        # Extract temperature values via DBC (scale 0.1C applied by cantools)
        temps: list[float] = []
        for _, msg in history:
            if len(msg.data) >= 5:
                decoded = _dbc_decode(CAN_MOTOR_TEMP, msg.data)
                temp_c = float(decoded.get(
                    "Motor_Temperature_WindingTemp1_C", 0
                ))
                temps.append(temp_c)

        if not temps:
            return VerdictEvidence(
                description=description or "Motor temp stable",
                expected=f"Temp < {max_temp_c}C",
                observed="No valid temperature data",
                passed=False,
                timestamp=time.monotonic(),
            )

        peak_temp = max(temps)
        passed = peak_temp < max_temp_c

        return VerdictEvidence(
            description=description or "Motor temp stable",
            expected=f"Temp < {max_temp_c}C",
            observed=f"Peak={peak_temp:.1f}C, latest={temps[-1]:.1f}C",
            passed=passed,
            timestamp=time.monotonic(),
            details=f"{len(temps)} samples, range: {min(temps):.1f}-{peak_temp:.1f}C",
        )

    def _verdict_no_stuck_signals(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify no CAN signal is stuck (repeated identical frames).

        Checks that no CAN ID produces more than max_identical_frames
        consecutive identical data payloads, which would indicate a
        stuck sensor or frozen output.
        """
        can_ids = [_parse_int(x) for x in vdef.get("can_ids", [])]
        max_identical = int(vdef.get("max_identical_frames", 50))

        results: list[str] = [] if can_ids else ["no CAN ID listed"]
        all_passed = bool(can_ids)

        for can_id in can_ids:
            history = self._can.get_message_history(can_id)
            if len(history) < 2:
                results.append(f"0x{can_id:03X}: fewer than two messages")
                all_passed = False
                continue

            # Count max consecutive identical frames
            max_run = 1
            current_run = 1
            for i in range(1, len(history)):
                if history[i][1].data == history[i - 1][1].data:
                    current_run += 1
                    max_run = max(max_run, current_run)
                else:
                    current_run = 1

            ok = max_run <= max_identical
            if not ok:
                all_passed = False

            results.append(
                f"0x{can_id:03X}: max_run={max_run} "
                f"({'OK' if ok else 'STUCK'})"
            )

        return VerdictEvidence(
            description=description or "No stuck signals",
            expected=f"Max consecutive identical <= {max_identical}",
            observed="; ".join(results),
            passed=all_passed,
            timestamp=time.monotonic(),
        )

    def _verdict_mqtt_payload_field(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify a specific field value in an MQTT JSON payload.

        Similar to mqtt_message but supports richer comparison operators
        (gt, lt, gte, lte, contains, exists) and nested field paths.
        """
        topic = vdef.get("topic", "")
        field_name = vdef.get("field", "")
        operator = vdef.get("operator", "eq")
        expected_raw = vdef.get("expected")

        msg = self._mqtt_message(vdef, topic, within_ms)

        if msg is None:
            return VerdictEvidence(
                description=description
                or f"MQTT payload {topic}.{field_name}",
                expected=f"{field_name} {operator} {expected_raw}",
                observed="No MQTT message received",
                passed=False,
                timestamp=time.monotonic(),
                details=f"Topic: {topic}",
            )

        # Navigate nested fields (e.g., "motor.overcurrent")
        actual = msg
        for part in field_name.split("."):
            if isinstance(actual, dict):
                actual = actual.get(part)
            else:
                actual = None
                break

        # Evaluate operator
        passed = False
        if operator == "exists":
            passed = actual is not None
        elif operator == "not_exists":
            passed = actual is None
        elif actual is None:
            passed = False
        elif operator == "eq":
            passed = actual == expected_raw
        elif operator == "neq":
            passed = actual != expected_raw
        elif operator == "gt":
            passed = float(actual) > float(expected_raw)
        elif operator == "gte":
            passed = float(actual) >= float(expected_raw)
        elif operator == "lt":
            passed = float(actual) < float(expected_raw)
        elif operator == "lte":
            passed = float(actual) <= float(expected_raw)
        elif operator == "contains":
            passed = str(expected_raw) in str(actual)
        elif operator == "type":
            type_map = {
                "string": str, "int": int, "float": float,
                "bool": bool, "list": list, "dict": dict,
            }
            passed = isinstance(actual, type_map.get(str(expected_raw), object))
        else:
            passed = actual == expected_raw

        return VerdictEvidence(
            description=description
            or f"MQTT payload {topic}.{field_name} {operator} {expected_raw}",
            expected=f"{field_name} {operator} {expected_raw}",
            observed=f"{field_name} = {actual}",
            passed=passed,
            timestamp=time.monotonic(),
            details=f"Topic: {topic}",
        )

    def _verdict_http_request(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify an HTTP endpoint responds with expected status/content.

        Sends a GET or POST to the specified URL and checks the response
        status code and optionally a JSON field value.
        """
        url = vdef.get("url", "")
        method = vdef.get("method", "GET").upper()
        expected_status = int(vdef.get("expected_status", 200))
        check_field = vdef.get("response_field", "")
        expected_value = vdef.get("expected_value")
        body = vdef.get("body")
        limit = within_ms / 1000.0 if "within_ms" in vdef else 5.0
        timeout = max(0.1, self._deadline.bound(limit))

        try:
            if method == "POST":
                resp = requests.post(
                    url, json=body, timeout=timeout
                )
            else:
                resp = requests.get(url, timeout=timeout)

            status_ok = resp.status_code == expected_status

            # Optional field check in JSON response
            field_ok = True
            field_actual = None
            if check_field and status_ok:
                try:
                    resp_json = resp.json()
                    field_actual = resp_json
                    for part in check_field.split("."):
                        if isinstance(field_actual, dict):
                            field_actual = field_actual.get(part)
                        else:
                            field_actual = None
                            break
                    field_ok = field_actual is not None
                    if expected_value is not None:
                        field_ok = field_actual == expected_value
                except (ValueError, KeyError):
                    field_ok = False

            passed = status_ok and field_ok
            observed = f"HTTP {resp.status_code}"
            if check_field:
                observed += f", {check_field}={field_actual}"

            return VerdictEvidence(
                description=description
                or f"HTTP {method} {url}",
                expected=(
                    f"HTTP {expected_status}"
                    + (f", {check_field}={expected_value}"
                       if check_field else "")
                ),
                observed=observed,
                passed=passed,
                timestamp=time.monotonic(),
            )
        except requests.RequestException as exc:
            return VerdictEvidence(
                description=description
                or f"HTTP {method} {url}",
                expected=f"HTTP {expected_status}",
                observed=f"Request failed: {exc}",
                passed=False,
                timestamp=time.monotonic(),
            )

    def _verdict_file_exists(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify a file exists at the specified path (or glob pattern)."""
        file_path = vdef.get("path", "")
        use_glob = vdef.get("glob", False)

        import glob as glob_mod

        if not file_path:
            found, observed = False, "No path given"
        elif use_glob:
            matches = glob_mod.glob(file_path)
            found = len(matches) > 0
            observed = (
                f"Found {len(matches)} matches: {matches[:3]}"
                if found
                else "No matches"
            )
        else:
            found = Path(file_path).exists()
            observed = "File exists" if found else "File not found"

        return VerdictEvidence(
            description=description or f"File exists: {file_path}",
            expected=f"File at {file_path}",
            observed=observed,
            passed=found,
            timestamp=time.monotonic(),
        )

    def _verdict_analysis_result(
        self,
        vdef: dict[str, Any],
        description: str,
        within_ms: float,
    ) -> VerdictEvidence:
        """Verify a build/analysis tool produced expected results.

        Checks the exit code and optionally output content from a
        previously executed step action (build, static_analysis, etc.).
        The result is stored in self._analysis_results by the step action.
        """
        tool = vdef.get("tool", "")
        expected_exit = int(vdef.get("expected_exit_code", 0))
        expected_output = vdef.get("expected_output")
        absent_pattern = vdef.get("absent_pattern")

        result = getattr(self, "_analysis_results", {}).get(tool)
        if result is None:
            return VerdictEvidence(
                description=description
                or f"Analysis result: {tool}",
                expected=f"exit_code={expected_exit}",
                observed=f"No result for tool '{tool}'",
                passed=False,
                timestamp=time.monotonic(),
                details="Step action may not have been executed",
            )

        exit_code = result.get("exit_code", -1)
        output = result.get("output", "")

        exit_ok = exit_code == expected_exit

        output_ok = True
        if expected_output is not None:
            output_ok = expected_output in output
        if absent_pattern is not None:
            output_ok = output_ok and absent_pattern not in output

        passed = exit_ok and output_ok

        return VerdictEvidence(
            description=description
            or f"Analysis result: {tool}",
            expected=(
                f"exit_code={expected_exit}"
                + (f", output contains '{expected_output}'"
                   if expected_output else "")
                + (f", output lacks '{absent_pattern}'"
                   if absent_pattern else "")
            ),
            observed=f"exit_code={exit_code}, output_len={len(output)}",
            passed=passed,
            timestamp=time.monotonic(),
            details=output[:500] if not passed else "",
        )


def _check_bytes(field_checks: list[dict[str, Any]], data: bytes) -> tuple[bool, list[str]]:
    """Evaluate raw byte/mask/expected checks against one frame."""
    passed = True
    details: list[str] = []
    for check in field_checks:
        byte_idx = check.get("byte", 0)
        mask = _parse_int(check.get("mask", 0xFF))
        expected = _parse_int(check.get("expected", 0))
        if byte_idx >= len(data):
            passed = False
            details.append(f"byte[{byte_idx}]: out of range (message has {len(data)} bytes)")
            continue
        actual = data[byte_idx] & mask
        passed = passed and actual == expected
        details.append(f"byte[{byte_idx}] & 0x{mask:02X}: expected=0x{expected:02X}, "
                       f"got=0x{actual:02X}")
    return passed, details


# ---------------------------------------------------------------------------
# Report generation
# ---------------------------------------------------------------------------

def generate_junit_xml(
    results: list[ScenarioResult],
    output_path: Path,
) -> None:
    """Generate a JUnit XML report from scenario results.

    Args:
        results: List of ScenarioResult objects.
        output_path: Path to write the XML file.
    """
    test_cases: list[TestCase] = []

    for result in results:
        tc = TestCase(
            name=f"{result.scenario_id}: {result.scenario_name}",
            classname="sil.verdict_checker",
            elapsed_sec=result.duration_sec,
        )

        if result.error:
            tc.add_error_info(
                message=result.error,
                output=result.error,
            )
        elif not result.passed:
            # Collect failure details from verdicts
            failures = [
                f"  [{v.description}] expected={v.expected}, "
                f"observed={v.observed}"
                + (f" ({v.details})" if v.details else "")
                for v in result.verdicts
                if not v.passed
            ]
            failure_msg = "\n".join(failures)
            tc.add_failure_info(
                message=f"Scenario {result.scenario_id} failed",
                output=failure_msg,
            )

        # Add stdout with full evidence for traceability
        stdout_lines = [
            f"Scenario: {result.scenario_name} ({result.scenario_id})",
            f"Description: {result.description}",
            f"Verifies: {', '.join(result.verifies)}",
            f"ASPICE: {result.aspice}",
            f"Duration: {result.duration_sec:.2f}s",
            f"Result: {'PASS' if result.passed else 'FAIL'}",
            "",
            "Verdicts:",
        ]
        for v in result.verdicts:
            status = "PASS" if v.passed else "FAIL"
            stdout_lines.append(
                f"  [{status}] {v.description}: "
                f"expected={v.expected}, observed={v.observed}"
            )
            if v.details:
                stdout_lines.append(f"         {v.details}")

        tc.stdout = "\n".join(stdout_lines)

        test_cases.append(tc)

    suite = TestSuite(
        name="Taktflow SIL Tests",
        test_cases=test_cases,
        timestamp=time.strftime("%Y-%m-%dT%H:%M:%S"),
    )

    with open(output_path, "w", encoding="utf-8") as fh:
        TestSuite.to_file(fh, [suite], prettyprint=True)

    log.info("JUnit XML report written to %s", output_path)


def generate_summary(
    results: list[ScenarioResult],
    output_path: Path,
) -> None:
    """Generate a human-readable summary text file.

    Args:
        results: List of ScenarioResult objects.
        output_path: Path to write the summary file.
    """
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    failed = total - passed

    lines = [
        "=" * 60,
        "  Taktflow SIL Test Summary",
        f"  Date: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "=" * 60,
        "",
        f"  Total scenarios:  {total}",
        f"  Passed:           {passed}",
        f"  Failed:           {failed}",
        f"  Pass rate:        {(passed/total*100) if total else 0:.1f}%",
        "",
        "-" * 60,
    ]

    for r in results:
        status = "PASS" if r.passed else "FAIL"
        lines.append(
            f"  [{status}] {r.scenario_id}: {r.scenario_name} "
            f"({r.duration_sec:.1f}s)"
        )
        if r.error:
            lines.append(f"         ERROR: {r.error}")
        for v in r.verdicts:
            v_status = "PASS" if v.passed else "FAIL"
            lines.append(
                f"    [{v_status}] {v.description}: "
                f"expected={v.expected}, observed={v.observed}"
            )

    lines.extend([
        "",
        "-" * 60,
        f"  Requirement coverage: "
        f"{', '.join(sorted(set(r for res in results for r in res.verifies)))}",
        "=" * 60,
    ])

    text = "\n".join(lines) + "\n"

    with open(output_path, "w", encoding="utf-8") as fh:
        fh.write(text)

    # Also print to stdout
    print(text)
    log.info("Summary written to %s", output_path)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _state_name(state_val: int) -> str:
    """Convert a numeric vehicle state to its name."""
    for name, val in VEHICLE_STATE_NAMES.items():
        if val == state_val:
            return name
    return f"UNKNOWN({state_val})"


def _parse_int(value: Any) -> int:
    """Parse an integer from a YAML value (supports hex strings like 0x500)."""
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value, 0)  # auto-detect base (0x prefix -> hex)
    return int(value)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def main() -> int:
    """Main entry point for the SIL verdict checker.

    Returns:
        Exit code: 0 if all pass, 1 if any fail.
    """
    parser = argparse.ArgumentParser(
        description="Taktflow SIL Verdict Checker — executes scenario YAML "
        "files and evaluates pass/fail verdicts against the SIL platform.",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        required=True,
        help="Path to a scenario YAML file (can be repeated)",
    )
    parser.add_argument(
        "--results-dir",
        type=str,
        default="./results",
        help="Directory to write result files (default: ./results)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_SCENARIO_TIMEOUT_SEC,
        help=f"Default per-scenario timeout in seconds "
        f"(default: {DEFAULT_SCENARIO_TIMEOUT_SEC})",
    )
    parser.add_argument(
        "--fault-api-url",
        type=str,
        default="http://localhost:8091",
        help="Fault injection API base URL (default: http://localhost:8091)",
    )
    parser.add_argument(
        "--mqtt-host",
        type=str,
        default="localhost",
        help="MQTT broker host (default: localhost)",
    )
    parser.add_argument(
        "--mqtt-port",
        type=int,
        default=1883,
        help="MQTT broker port (default: 1883)",
    )
    parser.add_argument(
        "--can-channel",
        type=str,
        default=DEFAULT_CAN_CHANNEL,
        help=f"CAN bus channel (default: {DEFAULT_CAN_CHANNEL})",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable verbose (DEBUG) logging",
    )
    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)

    # Validate scenario files exist
    scenario_paths: list[Path] = []
    for sp in args.scenario:
        p = Path(sp)
        if not p.exists():
            log.error("Scenario file not found: %s", p)
            return 1
        scenario_paths.append(p)

    log.info(
        "%s=== Taktflow SIL Verdict Checker ===%s", BOLD, NC,
    )
    log.info("Scenarios: %d", len(scenario_paths))
    log.info("Results dir: %s", results_dir)
    log.info("Fault API: %s", args.fault_api_url)
    log.info("MQTT: %s:%d", args.mqtt_host, args.mqtt_port)
    log.info("CAN channel: %s", args.can_channel)
    log.info("Default timeout: %ds", args.timeout)
    log.info("")

    # Initialize monitors
    can_monitor = CANBusMonitor(channel=args.can_channel)
    mqtt_monitor = MQTTMonitor(
        host=args.mqtt_host,
        port=args.mqtt_port,
    )

    try:
        can_monitor.start()
    except Exception as exc:
        log.error(
            "Cannot start CAN monitor on %s: %s", args.can_channel, exc,
        )
        log.error(
            "Ensure vcan0 is up: "
            "sudo modprobe vcan && sudo ip link add vcan0 type vcan "
            "&& sudo ip link set vcan0 up"
        )
        return 1

    mqtt_monitor.start()

    # Brief pause for monitors to connect
    time.sleep(1.0 / _SIL_SCALE)

    executor = ScenarioExecutor(
        can_monitor=can_monitor,
        mqtt_monitor=mqtt_monitor,
        fault_api_url=args.fault_api_url,
        default_timeout_sec=args.timeout,
    )

    # Acquire fault API control lock for the entire test suite
    executor.acquire_control_lock()

    # Execute all scenarios
    results: list[ScenarioResult] = []
    try:
        for scenario_path in scenario_paths:
            try:
                result = executor.execute_scenario(scenario_path)
                results.append(result)
            except Exception as exc:
                log.error(
                    "Unhandled exception in scenario %s: %s",
                    scenario_path.name, exc,
                )
                results.append(
                    ScenarioResult(
                        scenario_id=scenario_path.stem,
                        scenario_name=scenario_path.stem,
                        description="",
                        verifies=[],
                        aspice="SWE.5",
                        passed=False,
                        duration_sec=0.0,
                        error=f"Unhandled exception: {exc}",
                    )
                )
    finally:
        # Release control lock and stop monitors
        executor.release_control_lock()
        can_monitor.stop()
        mqtt_monitor.stop()

    # Generate reports
    junit_path = results_dir / "sil_results.xml"
    summary_path = results_dir / "summary.txt"

    generate_junit_xml(results, junit_path)
    generate_summary(results, summary_path)

    # Return exit code
    all_passed = all(r.passed for r in results)
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
