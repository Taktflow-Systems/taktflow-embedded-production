# SPDX-License-Identifier: Apache-2.0
"""Godot as a plant, protocol xil.plant/1: the simulator connects here and runs one physics tick per message.

The link knows no vehicle. The `model` turns actuator values into forces on the body and body state into sensor
values; it offers reset, command, observe, truth, apply, capabilities, period_us, mass_kg and range_m. The default
model, GodotVehicle, takes motor, servos, heat and battery from the Python vehicle plant: one version of them.
"""

from __future__ import annotations

import importlib
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from xil.contract import Stimulus

PROTOCOL = "xil.plant/1"
PROGRAM_VARIABLE = "XIL_GODOT"
PROJECT_VARIABLE = "XIL_GODOT_PROJECT"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class PlantLinkError(RuntimeError):
    """The simulator is missing, does not match, answers wrongly or late. The run ends; no old value is used."""


class Link:
    """One connected simulator: newline-delimited JSON with a deadline on every message."""

    def __init__(self, sock: socket.socket, timeout_s: float):
        sock.settimeout(timeout_s)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock, self._timeout_s = sock, timeout_s
        self._stream = sock.makefile("rwb")

    def send(self, message: Mapping[str, Any]) -> None:
        try:
            self._stream.write((json.dumps(message, separators=(",", ":")) + "\n").encode())
            self._stream.flush()
        except OSError as exc:
            raise PlantLinkError(f"the simulator closed the connection: {exc}") from exc

    def receive(self, kind: str) -> Mapping[str, Any]:
        try:
            line = self._stream.readline()
        except TimeoutError as exc:
            raise PlantLinkError(f"the simulator gave no answer within {self._timeout_s:g} s") from exc
        except OSError as exc:
            raise PlantLinkError(f"the simulator closed the connection: {exc}") from exc
        if not line.endswith(b"\n"):
            raise PlantLinkError("the simulator closed the connection")
        try:
            message = json.loads(line)
        except ValueError as exc:
            raise PlantLinkError(f"the simulator sent no JSON: {line[:80]!r}") from exc
        if message.get("type") == "error":
            raise PlantLinkError(f"the simulator reports: {message.get('reason')}")
        if message.get("type") != kind:
            raise PlantLinkError(f"expected a {kind} message, got {message.get('type')!r}")
        return message

    def close(self) -> None:
        for end in (self._stream, self._sock):
            try:
                end.close()
            except OSError:
                pass  # the other side is already gone


class GodotPlant:
    """A Plant whose body moves in Godot; every reset starts a new simulator. start=False waits for a hand start."""

    def __init__(self, folder: Path | None = None, command: Sequence[str] = (), project: str = "",
                 host: str = "127.0.0.1", port: int = 0, window: bool = False, timeout_s: float = 10.0,
                 start: bool = True, connect_timeout_s: float | None = None, car: int = 0, traffic: bool = False,
                 model: Any = None, model_options: Mapping[str, Any] | None = None,
                 announce: Callable[[str], None] | None = None):
        self._model = _model(model, model_options or {})
        self.capabilities = frozenset(self._model.capabilities)
        self.period_us = self._model.period_us
        self._command, self._start, self._window = list(command), start, window
        project = os.environ.get(PROJECT_VARIABLE) or project
        self._project = str(Path(folder or ".") / project) if project else ""
        self._host, self.port, self._asked_port = host, port, port
        self._timeout_s = timeout_s
        self._connect_timeout_s = connect_timeout_s or (60.0 if start else 600.0)
        self._car, self._traffic = car, traffic
        self._announce = announce or (lambda text: print(text, file=sys.stderr, flush=True))
        self._link: Link | None = None
        self._process: subprocess.Popen | None = None
        self._log: Any = None
        self.hello: Mapping[str, Any] = {}

    def arguments(self, port: int, seed: int) -> list[str]:
        """The simulator command line after the program."""
        out = [] if self._window else ["--headless"]
        address = "127.0.0.1" if self._host == "0.0.0.0" else self._host
        project = self._project if self._start else "<vehicle-sim>/godot"
        out += ["--path", project, "--fixed-fps", str(1_000_000 // self.period_us),
                "--", f"--xil={address}:{port}", f"--seed={seed}", f"--car={self._car}"]
        return out if self._traffic else [*out, "--no-traffic"]

    def _program(self) -> list[str]:
        program = self._command or ([os.environ[PROGRAM_VARIABLE]] if os.environ.get(PROGRAM_VARIABLE) else [])
        if not program:
            raise PlantLinkError(f"no Godot program: set the option command or the variable {PROGRAM_VARIABLE}")
        if not self._project:
            raise PlantLinkError(f"no Godot project: set the option project or the variable {PROJECT_VARIABLE}")
        return program

    def reset(self, seed: int) -> None:
        self.close()
        self._model.reset(seed)
        self._seq = 0
        self._ticks = 0
        self._truth: Mapping[str, float] = {}
        program = self._program() if self._start else []
        try:
            sock = self._accept(program, seed)
            self._link = Link(sock, self._timeout_s)
            self._handshake(seed)
        except PlantLinkError as exc:
            said = self._said()
            self.close()
            raise PlantLinkError(f"{exc}{said}") from exc

    def _accept(self, program: list[str], seed: int) -> socket.socket:
        with socket.socket() as server:
            if os.name == "posix":  # a fixed port must serve the next run at once
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((self._host, self._asked_port))
            server.listen(1)
            server.settimeout(self._connect_timeout_s)
            self.port = server.getsockname()[1]
            if self._start:
                self._launch(program + self.arguments(self.port, seed))
            else:
                self._announce("start the simulator: <godot> " + " ".join(self.arguments(self.port, seed)))
            try:
                return server.accept()[0]
            except TimeoutError as exc:
                raise PlantLinkError(f"no simulator connected within {self._connect_timeout_s:g} s") from exc

    def _launch(self, line: list[str]) -> None:
        self._log = tempfile.TemporaryFile()
        try:
            self._process = subprocess.Popen(line, stdin=subprocess.DEVNULL, stdout=self._log,
                                             stderr=subprocess.STDOUT, creationflags=_NO_WINDOW)
        except OSError as exc:
            raise PlantLinkError(f"cannot start {line[0]}: {exc}") from exc

    def _said(self) -> str:
        if self._log is None:
            return ""
        self._log.seek(0)
        lines = self._log.read().decode(errors="replace").strip().splitlines()
        return "\nsimulator output:\n" + "\n".join(lines[-10:]) if lines else ""

    def _handshake(self, seed: int) -> None:
        hello = self._link.receive("hello")
        wanted = {"protocol": PROTOCOL, "physics_ticks_per_second": 1_000_000 // self.period_us, "car": self._car,
                  "seed": seed, "traffic": self._traffic}
        for key, value in wanted.items():
            if hello.get(key) != value:
                reason = f"{key.replace('_', ' ')} is {hello.get(key)!r}, this run needs {value!r}"
                self._link.send({"type": "error", "reason": reason})
                raise PlantLinkError(reason)
        self.hello = hello
        self._link.send({"type": "welcome", "protocol": PROTOCOL, "period_us": self.period_us,
                         "mass_kg": self._model.mass_kg, "range_m": self._model.range_m})
        self._ticks = self._link.receive("ready")["physics_steps"]

    def step(self, t_us: int, actuators: Mapping[str, float]) -> Mapping[str, float]:
        if self._link is None:
            raise PlantLinkError("the simulator is not connected: reset the plant first")
        command = dict(self._model.command(t_us, actuators))
        obstacle = command.pop("obstacle", None)
        self._seq += 1
        message = {"type": "step", "seq": self._seq, "t_us": t_us, "actuators": command}
        if obstacle is not None:
            message["obstacle"] = obstacle
        try:
            self._link.send(message)
            state = self._checked(self._link.receive("state"), t_us)
        except PlantLinkError as exc:
            said = self._said()
            self.close()
            raise PlantLinkError(f"step {self._seq}: {exc}{said}") from exc
        sensors = self._model.observe(t_us, state["sensors"], state["truth"])
        self._truth = state["truth"]
        return sensors

    def _checked(self, state: Mapping[str, Any], t_us: int) -> Mapping[str, Any]:
        if state.get("seq") != self._seq or state.get("t_us") != t_us:
            raise PlantLinkError(f"wrong sequence: answer {state.get('seq')!r} to step {self._seq}")
        ticks = state.get("physics_steps")
        if ticks != self._ticks + 1:
            raise PlantLinkError(f"one physics tick per step expected, counter went from {self._ticks} to {ticks}")
        self._ticks = ticks
        return state

    def truth(self) -> Mapping[str, float]:
        body = self._truth if self._link is not None else {}
        return {**body, **self._model.truth()}

    def apply(self, stimulus: Stimulus) -> None:
        self._model.apply(stimulus)

    def close(self) -> None:
        if self._link is not None:
            try:
                self._link.send({"type": "bye"})
            except PlantLinkError:
                pass  # nothing left to tell
            self._link.close()
            self._link = None
        if self._process is not None:
            try:
                self._process.wait(timeout=self._timeout_s)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
            self._process = None
        if self._log is not None:
            self._log.close()
            self._log = None


def _model(model: Any, options: Mapping[str, Any]) -> Any:
    """A model object, "module:Class" as a world manifest names it, or the vehicle."""
    if model is None:
        return GodotVehicle(**options)
    if not isinstance(model, str):
        return model
    module, _, name = model.partition(":")
    return getattr(importlib.import_module(module), name)(**options)


class GodotVehicle:
    """The Python vehicle plant with its motion replaced by the rigid body of the scene.

    Its names, stimuli, sensors and truth stay; obstacle_m is what the scene's ray cast sees.
    """

    range_m = 100.0

    def __init__(self, **parameters: float):
        from xil.profiles.zonal_vehicle.plant import VehiclePlant

        self._car = VehiclePlant(**parameters)
        self.capabilities = self._car.capabilities
        self.period_us = self._car.period_us
        self.mass_kg = self._car.parameters.mass_kg
        self._dt = self.period_us / 1e6
        self._place: dict[str, float | None] | None = None
        self._placed = False

    def reset(self, seed: int) -> None:
        self._car.reset(seed)
        self._place, self._placed = None, False

    def apply(self, stimulus: Stimulus) -> None:
        self._car.apply(stimulus)
        if stimulus.action == "env.obstacle":
            self._place, self._placed = {"distance_m": self._car.obstacle_m}, True

    def command(self, t_us: int, actuators: Mapping[str, float]) -> Mapping[str, Any]:
        """Forces for this tick: motor and servos from the plant, resistances from its parameters."""
        from xil.profiles.zonal_vehicle.plant import GRAVITY

        car, p = self._car, self._car.parameters
        car._t_us = t_us
        car._expire()
        drive = car._motor(actuators)
        car._servos(actuators, self._dt)
        angle = math.atan(car._value("env.grade", 0.0) / 100.0)
        weight = p.mass_kg * GRAVITY
        resist = (weight * math.cos(angle) * p.rolling_coefficient + p.drag_n_per_mps2 * car.speed ** 2
                  + p.viscous_n_per_mps * abs(car.speed))
        brake = p.brake_force_n * car.brake_pct / 100.0
        if "plant.stall" in car._effects:
            drive, brake = 0.0, 4.0 * weight
        out = {"drive_force_n": drive, "brake_force_n": brake, "resist_force_n": resist,
               "slope_force_n": weight * math.sin(angle), "steer_deg": car.steer_deg}
        if self._placed and "env.obstacle" not in car._effects:
            self._place, self._placed = {"distance_m": None}, False
        if self._place is not None:
            out["obstacle"], self._place = self._place, None
        return out

    def observe(self, t_us: int, body: Mapping[str, float], truth: Mapping[str, float]) -> Mapping[str, float]:
        car, p = self._car, self._car.parameters
        car.speed, car.position = body["speed_mps"], truth["position_m"]
        car.rpm = abs(car.speed) / p.wheel_radius_m * p.gear_ratio * 60.0 / (2.0 * math.pi)
        car.obstacle_m = body["obstacle_m"] if body["obstacle_m"] < self.range_m else None
        car._heat_and_battery(self._dt)
        return car._sensors()

    def truth(self) -> Mapping[str, float]:
        return self._car.truth()
