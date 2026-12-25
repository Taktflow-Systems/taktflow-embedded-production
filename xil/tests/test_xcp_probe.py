# SPDX-License-Identifier: Apache-2.0
"""Probes over XCP: against a simulated slave everywhere, against the programs' own Xcp.c on Linux."""

from __future__ import annotations

import hashlib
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
FLASH = 0x08000000
BUILD_ID = bytes(range(100, 120))
NOTE = FLASH + 0x1000 + 16  # where the identifier lies: after the note's head and name


def build_elf(path: Path, symbols: dict[str, tuple[int, int]], wide: bool = False, order: str = "<",
              kind: int = 2, build_id: bytes = b"") -> Path:
    """The smallest ELF with a symbol table: null, symtab and strtab sections.

    build_id adds a loaded GNU build-id note at FLASH + 0x1000."""
    names, entries = b"\0", [bytes(24 if wide else 16)]
    for name, (address, size) in symbols.items():
        if wide:
            entries.append(struct.pack(order + "IBBHQQ", len(names), 1, 0, 1, address, size))
        else:
            entries.append(struct.pack(order + "IIIBBH", len(names), address, size, 1, 0, 1))
        names += name.encode() + b"\0"
    table = b"".join(entries)
    head_size, section = (64, "IIQQQQIIQQ") if wide else (52, "IIIIIIIIII")
    note = struct.pack(order + "III", 4, len(build_id), 3) + b"GNU\0" + build_id if build_id else b""
    loaded = [(7, FLASH + 0x1000, note)] if note else []
    offset = head_size + len(table) + len(names) + sum(len(part) for _, _, part in loaded)
    head = b"\x7fELF" + bytes([2 if wide else 1, 1 if order == "<" else 2, 1]) + bytes(9)
    head += struct.pack(order + ("HHIQQQIHHHHHH" if wide else "HHIIIIIHHHHHH"), kind, 40, 1, 0, 0, offset, 0,
                        head_size, 0, 0, struct.calcsize(order + section), 3 + len(loaded), 0)
    sections = bytes(struct.calcsize(order + section))
    sections += struct.pack(order + section, 0, 2, 0, 0, head_size, len(table), 2, 1, 4, 24 if wide else 16)
    sections += struct.pack(order + section, 0, 3, 0, 0, head_size + len(table), len(names), 0, 0, 1, 0)
    at = head_size + len(table) + len(names)
    for kind_of, address, part in loaded:
        sections += struct.pack(order + section, 0, kind_of, 2, address, at, len(part), 0, 0, 4, 0)
        at += len(part)
    path.write_bytes(head + table + names + b"".join(part for _, _, part in loaded) + sections)
    return path


class Slave:
    """Behaves as Xcp.c does for connect, seed and key, and short upload, over one memory block at BASE."""

    def __init__(self, channel: str, request: int, response: int):
        self.memory = bytearray(64)
        self.flash: dict[int, bytes] = {NOTE: BUILD_ID}
        self.reads: list[int] = []
        self.silent = False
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
            address = int.from_bytes(data[4:8], "big")
            self.reads.append(address)
            for base, part in self.flash.items():
                if base <= address < base + len(part):
                    return b"\xff" + part[address - base:address - base + data[1]]
            start = address - BASE
            return b"\xff" + bytes(self.memory[start:start + data[1]])
        return bytes([0xFE, 0x24 if command == 0xF4 else 0x20])

    def _run(self) -> None:
        while not self.stop.is_set():
            message = self.bus.recv(0.01)
            if message is not None and message.arbitration_id == self.request and not self.silent:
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


def stalling(delays: list[float]):
    """A slave that answers each request after the next of the delays; its reply tells the address that was asked."""
    replies = queue.Queue()

    def send(request):
        delay = delays.pop(0) if delays else 0.0
        reply = b"\xff" + request[4:8] + bytes(3)
        if delay:
            threading.Timer(delay, replies.put, (reply,)).start()
        else:
            replies.put(reply)

    return send, replies


def test_a_slave_that_stalls_for_a_moment_is_no_error():
    """A program on a loaded host answers late: 150 ms must not count as a lost request."""
    send, replies = stalling([0.0, 0.15])
    master = xcp.XcpMaster(send, replies)
    master.upload(0x11223344, 4)
    assert master.upload(0x55667788, 4) == bytes.fromhex("55667788")


def test_a_reply_that_comes_after_the_deadline_is_not_the_answer_to_the_next_request():
    send, replies = stalling([0.15, 0.08])  # in order, as a slave answers
    master = xcp.XcpMaster(send, replies, timeout_s=0.1)
    with pytest.raises(xcp.XcpError, match="no answer"):
        master.upload(0x11111111, 4)
    assert master.upload(0x22222222, 4) == bytes.fromhex("22222222")


def test_the_engine_polls_a_node_over_xcp_and_keeps_the_frames_out_of_the_trace(tmp_path):
    channel = f"xil-{uuid.uuid4().hex}"
    image = build_elf(tmp_path / "board.elf", {"speed": (BASE, 2), "temps": (BASE + 2, 12)}, build_id=BUILD_ID)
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
def test_the_same_probe_gives_the_same_value_over_xcp_and_from_memory(fixed_address_fzc, tmp_path):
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
    # In this test, not in its own: both talk to an FZC on one interface and must not run side by side.
    check_the_real_slave(fixed_address_fzc, tmp_path)


# ---- review findings R2, R3 and R4 ----

@pytest.fixture
def rig(tmp_path):
    """An engine and a slave on one virtual bus; start(...) runs one external node with the given image."""
    channel = f"xil-{uuid.uuid4().hex}"
    slave = Slave(channel, 0x552, 0x553)
    slave.memory[0:2] = (1234).to_bytes(2, "little")
    engine = RealtimeEngine(interface="virtual", buses={"can0": {"channel": channel}}, probe_period_ms=10)

    def start(**content):
        image = build_elf(tmp_path / "board.elf", {"speed": (BASE, 2)}, **content)
        spec = NodeSpec("fzc", Binding.EMULATED, {"can": "can0"},
                        {"external": True, "elf": str(image), "xcp": {"request": 0x552, "response": 0x553}})
        engine.start([spec], [Probe("fzc", "speed", "u16")], 1)
        return image

    yield engine, slave, start
    engine.close()
    slave.close()


def test_a_stale_image_is_refused_before_a_probe_is_read(rig):
    _, slave, start = rig
    slave.flash = {NOTE: bytes(20)}
    with pytest.raises(RuntimeError, match="fzc.*not the program"):
        start(build_id=BUILD_ID)
    assert BASE not in slave.reads


def test_the_build_identifier_is_read_before_the_probes(rig):
    engine, slave, start = rig
    image = start(build_id=BUILD_ID)
    assert slave.reads[:3] == [NOTE, NOTE + 7, NOTE + 14]
    items = engine.advance(100_000)
    assert engine.probe("fzc.speed") == (1234.0,)
    assert engine.program_hashes == {"fzc": hashlib.sha256(image.read_bytes()).hexdigest()}
    [images] = [item.data["images"] for item in items if getattr(item, "kind", "") == "log" and "images" in item.data]
    assert images == {"fzc": "build id"}


def test_an_image_with_nothing_to_compare_is_refused(rig):
    _, slave, start = rig
    with pytest.raises(RuntimeError, match="build-id"):
        start()
    assert BASE not in slave.reads


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="memory probes need /proc")
def test_memory_probes_refuse_an_image_the_program_was_not_started_from(tmp_path):
    image = build_elf(tmp_path / "other.elf", {"speed": (BASE, 2)}, wide=True, build_id=BUILD_ID)
    engine = RealtimeEngine(interface="virtual", buses={"can0": {"channel": f"xil-{uuid.uuid4().hex}"}})
    spec = NodeSpec("fzc", Binding.SOFTWARE, {"can": "can0"}, {"program": sys.executable, "elf": str(image)})
    try:
        with pytest.raises(ValueError, match="not the file"):
            engine.start([spec], [Probe("fzc", "speed", "u16")], 1)
    finally:
        engine.close()


def test_values_of_a_node_that_stops_answering_become_zero(rig):
    engine, slave, start = rig
    start(build_id=BUILD_ID)
    engine.advance(100_000)
    assert engine.probe("fzc.speed") == (1234.0,)
    slave.silent = True
    items = engine.advance(800_000)
    assert engine.probe("fzc.speed") == (0.0,)
    lost = [item.data for item in items if getattr(item, "kind", "") == "log" and "xcp_lost" in item.data]
    assert lost == [{"xcp_lost": "fzc"}]
    assert any("fzc" in reason for reason in engine.timing()["disturbed"])
    slave.silent = False
    engine.advance(1_400_000)
    assert engine.probe("fzc.speed") == (1234.0,)


def bounded(reply: bytes):
    """A master whose slave always answers with reply; asking more than 50 times is the endless loop."""
    replies, sent = queue.Queue(), []

    def send(request):
        assert len(sent) < 50, "asks for ever"
        sent.append(request)
        replies.put(reply)

    return xcp.XcpMaster(send, replies)


@pytest.mark.parametrize("reply", [b"\xff", b"\xff\x01"])
def test_a_reply_without_the_asked_bytes_is_an_error(reply):
    with pytest.raises(xcp.XcpError, match="short"):
        bounded(reply).upload(BASE, 4)


@pytest.mark.parametrize("reply", [b"\xff", b"\xff\x04\x01"])
def test_a_short_seed_reply_is_an_error(reply):
    with pytest.raises(xcp.XcpError, match="short"):
        bounded(reply).open()


def test_the_poller_survives_every_error():
    def send(_request):
        raise OSError("adapter gone")

    poller = xcp.Poller(xcp.XcpMaster(send, queue.Queue()), [(Probe("fzc", "speed", "u16"), BASE)], True, 0.01)
    poller.start()
    try:
        time.sleep(0.1)
        assert poller._thread.is_alive() and "adapter gone" in poller.last_error
    finally:
        poller.stop()


def check_the_real_slave(fixed_address_fzc: Path, tmp_path: Path) -> None:
    """The image named for the probes is a copy, so the engine has to ask the running program what it holds."""
    good = tmp_path / "flashed.elf"
    good.write_bytes(fixed_address_fzc.read_bytes())
    _, identifier = elf.read(good).build_id
    other = tmp_path / "rebuilt.elf"
    other.write_bytes(good.read_bytes().replace(identifier, bytes(len(identifier))))
    probes = [Probe("fzc", "g_dbg_xcp_rx_count", "u32")]
    for image, refusal in ((good, ""), (other, "not the program")):
        engine = RealtimeEngine(buses={"can0": {"channel": _vcan()}}, probe_period_ms=10)
        spec = NodeSpec("fzc", Binding.SOFTWARE, {"can": "can0"},
                        {"program": str(fixed_address_fzc), "elf": str(image), "probe_via": "xcp",
                         "xcp": {"request": 0x552, "response": 0x553}})
        try:
            if refusal:
                with pytest.raises(RuntimeError, match=refusal):
                    engine.start([spec], probes, 1)
            else:
                engine.start([spec], probes, 1)
                engine.advance(500_000)
                assert engine.probe("fzc.g_dbg_xcp_rx_count")[0] > 0 and not engine.disturbed()
        finally:
            engine.close()
