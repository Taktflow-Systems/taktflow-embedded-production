# SPDX-License-Identifier: Apache-2.0
"""A headless Renode and a text protocol with the script inside it, over a loopback socket that Renode opens."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
TARGET = HERE.parents[1] / "targets" / "stm32g474"
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class RenodeError(RuntimeError):
    """The emulator is missing, did not start or stopped answering."""


def parse_frame(line: str) -> tuple[str, int, int, bytes]:
    _, node, t_us, can_id, data = line.split()
    return node, int(t_us), int(can_id), b"" if data == "-" else bytes.fromhex(data)


def send_line(node: str, can_id: int, data: bytes) -> str:
    return f"S {node} {can_id} {data.hex().upper() or '-'}"


def executable(renode: str) -> Path:
    path = Path(renode)
    if path.is_dir():
        path = path / ("renode.exe" if sys.platform == "win32" else "renode")
    if not path.is_file():
        raise RenodeError("no Renode: set XIL_RENODE to its executable or folder")
    return path


class Link:
    """One emulation with one machine per image, all paused between two calls of run."""

    def __init__(self, renode: str, images: Sequence[tuple[str, Path]], timeout_s: float):
        program = executable(renode)
        self.folder = Path(tempfile.mkdtemp(prefix="xil-renode-"))
        self._process = self._connection = None
        server = socket.socket()
        try:
            server.bind(("127.0.0.1", 0))  # loopback only: no firewall question
            server.listen(1)
            server.settimeout(0.5)
            script = self._script(images)
            env = {**os.environ, "XIL_RENODE_PORT": str(server.getsockname()[1]), "DOTNET_PROCESSOR_COUNT": "4"}
            with open(self.folder / "renode.log", "wb") as log:
                self._process = subprocess.Popen(
                    [str(program), "--disable-xwt", "--console", "--plain", "-e", f"include @{script.name}"],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, cwd=self.folder,
                    creationflags=NO_WINDOW)
            self._connection = self._accept(server, timeout_s)
            self._connection.settimeout(timeout_s)
            self._in = self._connection.makefile("r", encoding="ascii", newline="\n")
        except BaseException:
            self.close()
            raise
        finally:
            server.close()

    def _accept(self, server: socket.socket, timeout_s: float) -> socket.socket:
        until = time.monotonic() + timeout_s
        while time.monotonic() < until and self._process.poll() is None:
            try:
                return server.accept()[0]
            except TimeoutError:
                pass
        raise self._dead("did not connect")

    def _script(self, images: Sequence[tuple[str, Path]]) -> Path:
        """All is copied next to the script and the monitor gets bare names, as it ends a path at a space."""
        board = (TARGET / "board.repl").read_text(encoding="utf-8")
        (self.folder / "board.repl").write_text(board.replace("@RCC@", (self.folder / "rcc.py").as_posix()), "utf-8")
        for part in (TARGET / "rcc.py", TARGET / "STM32_FDCAN_Loopback.cs", HERE / "inside.py"):
            shutil.copy(part, self.folder / part.name)
        lines = ["include @STM32_FDCAN_Loopback.cs"]
        for name, image in images:
            shutil.copy(image, self.folder / f"{name}.elf")
            lines += [f'mach create "{name}"', "machine LoadPlatformDescription @board.repl",
                      f"sysbus LoadELF @{name}.elf", "sysbus.cpu PerformanceInMips 170",
                      f"sysbus.usart2 CreateFileBackend @{name}.uart true", "mach clear"]
        lines += ["emulation SetSeed 1", "emulation SetGlobalSerialExecution true", 'emulation SetGlobalQuantum "0.0001"', "emulation SetGlobalAdvanceImmediately true",
                  f'python "XIL_NODES={[name for name, _ in images]!r}"',
                  "include @inside.py", "quit"]
        script = self.folder / "run.resc"
        script.write_text("\n".join(lines) + "\n", "utf-8")
        return script

    def run(self, us: int) -> list[tuple[str, int, int, bytes]]:
        """Run every machine for us; the frames they sent, with the time of the request to send."""
        self._write(f"R {us}")
        frames = []
        while True:
            line = self._line()
            if line.startswith("F "):
                frames.append(parse_frame(line))
            elif line.startswith("OK "):
                return frames

    def send(self, node: str, can_id: int, data: bytes) -> None:
        self._write(send_line(node, can_id, data))

    def read(self, node: str, address: int, size: int) -> bytes:
        self._write(f"P {node} {address} {size}")
        line = self._line()
        return bytes.fromhex(line.split()[1])

    def _write(self, line: str) -> None:
        try:
            self._connection.sendall((line + "\n").encode("ascii"))
        except OSError as exc:
            raise self._dead("does not take commands") from exc

    def _line(self) -> str:
        try:
            line = self._in.readline().rstrip("\n")
        except OSError as exc:
            raise self._dead("does not answer") from exc
        if not line or line.startswith("ERR "):
            raise self._dead(line or "closed the link")
        return line

    def _dead(self, why: str) -> RenodeError:
        log = self.folder / "renode.log"
        said = log.read_text(errors="replace")[-1500:] if log.is_file() else ""
        return RenodeError(f"Renode {why}\n{said}")

    def close(self) -> None:
        if self._connection is not None:
            try:
                self._connection.sendall(b"Q\n")
            except OSError:
                pass
            self._in = None
            self._connection.close()
            self._connection = None
        if self._process is not None:
            try:
                self._process.wait(15)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(15)
            self._process = None
        shutil.rmtree(self.folder, ignore_errors=True)
