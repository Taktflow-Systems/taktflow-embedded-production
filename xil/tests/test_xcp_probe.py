# SPDX-License-Identifier: Apache-2.0
"""Probes over XCP: against a simulated slave everywhere, against the programs' own Xcp.c on Linux."""

from __future__ import annotations

import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import can
import pytest

from xil.contract import Binding, NodeSpec, Probe
from xil.engine.realtime import RealtimeEngine, elf, xcp

REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / "firmware" / "bsw" / "services" / "Xcp" / "src" / "Xcp.c"
BASE = 0x20000100


def build_elf(path: Path, symbols: dict[str, tuple[int, int]], wide: bool = False, order: str = "<",
              kind: int = 2) -> Path:
    """The smallest ELF with a symbol table: null, symtab and strtab sections."""
    names, entries = b"\0", [bytes(24 if wide else 16)]
    for name, (address, size) in symbols.items():
        if wide:
            entries.append(struct.pack(order + "IBBHQQ", len(names), 1, 0, 1, address, size))
        else:
            entries.append(struct.pack(order + "IIIBBH", len(names), address, size, 1, 0, 1))
        names += name.encode() + b"\0"
    table = b"".join(entries)
    head_size, section = (64, "IIQQQQIIQQ") if wide else (52, "IIIIIIIIII")
    offset = head_size + len(table) + len(names)
    head = b"\x7fELF" + bytes([2 if wide else 1, 1 if order == "<" else 2, 1]) + bytes(9)
    head += struct.pack(order + ("HHIQQQIHHHHHH" if wide else "HHIIIIIHHHHHH"), kind, 40, 1, 0, 0, offset, 0,
                        head_size, 0, 0, struct.calcsize(order + section), 3, 0)
    sections = bytes(struct.calcsize(order + section))
    sections += struct.pack(order + section, 0, 2, 0, 0, head_size, len(table), 2, 1, 4, 24 if wide else 16)
    sections += struct.pack(order + section, 0, 3, 0, 0, head_size + len(table), len(names), 0, 0, 1, 0)
    path.write_bytes(head + table + names + sections)
    return path


class Slave:
    """Behaves as Xcp.c does for connect, seed and key, and short upload, over one memory block at BASE."""

    def __init__(self, channel: str, request: int, response: int):
        self.memory = bytearray(64)
        self.request, self.response = request, response
        self.unlocked, self.seed, self.commands = False, 0, []
        self.bus = can.Bus(interface="virtual", channel=channel)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run)
        self.thread.start()

    def answer(self, data: bytes) -> bytes:
        command = data[0]
        self.commands.append(command)
        if command == 0xFF:
            self.unlocked = False
            return bytes([0xFF, 1, 0, 8, 8, 0, 1, 1])
        if command == 0xF8:
            self.seed = 0x1234ABCD
            return bytes([0xFF, 4]) + self.seed.to_bytes(4, "big")
        if command == 0xF7:
            self.unlocked = int.from_bytes(data[2:6], "big") == xcp.key_for(self.seed)
            return bytes([0xFF, 1]) if self.unlocked else bytes([0xFE, 0x25])
        if command == 0xF4 and self.unlocked:
            start = int.from_bytes(data[4:8], "big") - BASE
            return b"\xff" + bytes(self.memory[start:start + data[1]])
        return bytes([0xFE, 0x24 if command == 0xF4 else 0x20])

    def _run(self) -> None:
        while not self.stop.is_set():
            message = self.bus.recv(0.01)
            if message is not None and message.arbitration_id == self.request:
                self.bus.send(can.Message(arbitration_id=self.response, data=self.answer(bytes(message.data)),
                                          is_extended_id=False))

    def close(self) -> None:
        self.stop.set()
        self.thread.join()
        self.bus.shutdown()


def test_the_key_is_the_one_of_the_slave_source():
    text = SOURCE.read_text(encoding="utf-8")
    body = text[text.index("static uint32 xcp_compute_key"):text.index("/* ---- Command Handlers")]
    first, second = (int(value, 16) for value in re.findall(r"0x([0-9A-F]{8})u", body))
    left = int(re.search(r"key << (\d+)u", body).group(1))
    for seed in (1, 0xDEADBEEF, 0xFFFFFFFF):
        key = seed ^ first
        key = ((key << left) | (key >> (32 - left))) & 0xFFFFFFFF
        assert xcp.key_for(seed) == key ^ second


@pytest.mark.parametrize("wide, order", [(False, "<"), (False, ">"), (True, "<")])
def test_symbol_addresses_come_from_the_elf_table(tmp_path, wide, order):
    image = elf.read(build_elf(tmp_path / "f.elf", {"speed": (BASE, 2), "state": (BASE + 2, 1)}, wide, order))
    assert not image.pie and image.little == (order == "<")
    assert image.lookup("speed") == (BASE, 2) and image.lookup("state") == (BASE + 2, 1)
    with pytest.raises(ValueError, match="no data symbol 'torque'"):
        image.lookup("torque")


def test_a_master_reads_long_values_in_pieces_and_reports_a_silent_slave():
    sent, replies = [], queue.Queue()

    def send(request):
        sent.append(request)
        replies.put(b"\xff" + bytes(range(request[1])))

    master = xcp.XcpMaster(send, replies)
    assert len(master.upload(BASE, 10)) == 10
    assert [(r[1], int.from_bytes(r[4:8], "big")) for r in sent] == [(7, BASE), (3, BASE + 7)]
    with pytest.raises(xcp.XcpError, match="no answer"):
        xcp.XcpMaster(lambda _request: None, queue.Queue(), timeout_s=0.05).open()
    with pytest.raises(xcp.XcpError, match="32 bits"):
        master.upload(0x5555_0000_0000, 1)


def test_the_engine_polls_a_node_over_xcp_and_keeps_the_frames_out_of_the_trace(tmp_path):
    channel = f"xil-{uuid.uuid4().hex}"
    image = build_elf(tmp_path / "board.elf", {"speed": (BASE, 2), "temps": (BASE + 2, 12)})
    slave = Slave(channel, 0x552, 0x553)
    slave.memory[0:2] = (1234).to_bytes(2, "little")
    slave.memory[2:14] = struct.pack("<3f", 1.5, -2.0, 4.0)
    engine = RealtimeEngine(interface="virtual", buses={"can0": {"channel": channel}}, probe_period_ms=10)
    spec = NodeSpec("fzc", Binding.EMULATED, {"can": "can0"},
                    {"external": True, "elf": str(image), "xcp": {"request": 0x552, "response": 0x553}})
    try:
        engine.start([spec], [Probe("fzc", "speed", "u16"), Probe("fzc", "temps", "f32", 3)], 1)
        items = engine.advance(200_000)
        assert engine.probe("fzc.speed") == (1234.0,)
        assert engine.probe("fzc.temps") == (1.5, -2.0, 4.0)
        slave.memory[0:2] = (7).to_bytes(2, "little")
        items += engine.advance(400_000)
        assert engine.probe("fzc.speed") == (7.0,)
        assert not [item for item in items if getattr(item, "id", None) == 0x553]
        assert engine.timing()["probes"] == {"fzc": "xcp"} and not engine.timing()["xcp_errors"]
    finally:
        engine.close()
        slave.close()
    assert slave.commands[-1] == 0xFE


def test_xcp_cannot_address_a_relocatable_program(tmp_path):
    image = build_elf(tmp_path / "pie.elf", {"speed": (0x4000, 2)}, wide=True, kind=3)
    engine = RealtimeEngine(interface="virtual", buses={"can0": {"channel": f"xil-{uuid.uuid4().hex}"}})
    spec = NodeSpec("fzc", Binding.EMULATED, {"can": "can0"},
                    {"external": True, "elf": str(image), "probe_via": "xcp",
                     "xcp": {"request": 0x552, "response": 0x553}})
    try:
        with pytest.raises(ValueError, match="-no-pie"):
            engine.start([spec], [Probe("fzc", "speed", "u16")], 1)
    finally:
        engine.close()


def _vcan() -> str:
    return os.environ.get("XIL_VCAN", "vcan0")


def _missing() -> str:
    if not sys.platform.startswith("linux"):
        return "needs Linux"
    if not Path(f"/sys/class/net/{_vcan()}").exists():
        return f"no interface {_vcan()} (set XIL_VCAN)"
    return "" if shutil.which("gcc") and shutil.which("make") else "needs gcc and make"


wallclock = pytest.mark.skipif(bool(_missing()), reason=f"wallclock: {_missing()}")


@pytest.fixture(scope="module")
def fixed_address_fzc(tmp_path_factory) -> Path:
    """The unchanged FZC sources, linked at fixed low addresses so XCP can reach their variables.

    XIL_FZC_FIXED names such a program that is already built."""
    if os.environ.get("XIL_FZC_FIXED"):
        return Path(os.environ["XIL_FZC_FIXED"])
    build = tmp_path_factory.mktemp("fzc-no-pie")
    subprocess.run(["make", "-s", "-j8", "-f", "firmware/platform/posix/Makefile.posix", "TARGET=fzc",
                    f"BUILD={build}", "CC=gcc -no-pie -fno-pie", str(build / "fzc_posix")],
                   cwd=REPO, check=True, timeout=200, capture_output=True)
    return build / "fzc_posix"


@wallclock
def test_the_same_probe_gives_the_same_value_over_xcp_and_from_memory(fixed_address_fzc):
    probes = [Probe("fzc", "g_dbg_xcp_rx_count", "u32"), Probe("fzc", "pwm_duty", "u16")]
    values = {}
    for via in ("xcp", "memory"):
        engine = RealtimeEngine(buses={"can0": {"channel": _vcan()}}, probe_period_ms=10)
        spec = NodeSpec("fzc", Binding.SOFTWARE, {"can": "can0"},
                        {"program": str(fixed_address_fzc), "probe_via": via,
                         "xcp": {"request": 0x552, "response": 0x553}})
        try:
            engine.start([spec], probes, 1)
            engine.advance(1_000_000)
            if via == "xcp":
                assert not engine.timing()["xcp_errors"]
                first = engine.probe("fzc.g_dbg_xcp_rx_count")[0]
                time.sleep(0.2)
                assert engine.probe("fzc.g_dbg_xcp_rx_count")[0] > first > 0
            else:
                assert engine.probe("fzc.g_dbg_xcp_rx_count") == (0.0,)
            values[via] = engine.probe("fzc.pwm_duty")
        finally:
            engine.close()
    assert values["xcp"] == values["memory"]
