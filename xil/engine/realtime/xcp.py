# SPDX-License-Identifier: Apache-2.0
"""XCP on CAN master for the slave in firmware/bsw/services/Xcp: seed and key, short uploads, a polling thread."""

from __future__ import annotations

import contextlib
import queue
import struct
import threading
import time
from collections.abc import Callable, Sequence

from xil.contract import Probe
from xil.engine.realtime import elf

_CONNECT, _DISCONNECT, _GET_SEED, _UNLOCK, _SHORT_UPLOAD = 0xFF, 0xFE, 0xF8, 0xF7, 0xF4
_OK = 0xFF
_CAL = 0x01
MAX_UPLOAD = 7
STALE_MIN_S = 0.25
_BOOT_S = 3.0
# A program on a loaded host can stall for some 100 ms; a silent node shows as stale values long before this ends.
_REPLY_S = 0.5
_UNHEARD_S = 0.1  # a node that is still booting drops requests: ask again soon
_TRIES = 3
TYPES = {"u8": "B", "u16": "H", "u32": "I", "i8": "b", "i16": "h", "i32": "i", "f32": "f"}


class XcpError(Exception):
    """The slave did not answer, or refused."""


def key_for(seed: int) -> int:
    """The key function of Xcp.c (xcp_compute_key)."""
    key = seed ^ 0x54414B54
    key = ((key << 13) | (key >> 19)) & 0xFFFFFFFF
    return key ^ 0x464C4F57


def decode(probe: Probe, raw: bytes, little: bool = True) -> tuple[float, ...]:
    layout = ("<" if little else ">") + TYPES[probe.type] * probe.count
    return tuple(float(value) for value in struct.unpack(layout, raw))


def size_of(probe: Probe) -> int:
    return struct.calcsize("<" + TYPES[probe.type] * probe.count)


class XcpMaster:
    """One session with one slave. send puts a request on the bus; replies receives the slave's answers."""

    def __init__(self, send: Callable[[bytes], None], replies: "queue.Queue[bytes]", timeout_s: float = _REPLY_S):
        self.send, self.replies, self.timeout_s = send, replies, timeout_s
        self._heard = False  # the last request was answered
        self._owed = 0.0  # a request was given up: how long to wait for its answer, which may still come

    def _ask(self, *request: int) -> bytes:
        if self._owed:  # replies carry no number: a late one would be taken as the answer to this request
            with contextlib.suppress(queue.Empty):
                self.replies.get(timeout=self._owed)
            self._owed = 0.0
        while not self.replies.empty():
            self.replies.get_nowait()
        self.send(bytes(request).ljust(8, b"\0"))
        wait = self.timeout_s if self._heard else min(_UNHEARD_S, self.timeout_s)
        try:
            reply = self.replies.get(timeout=wait)
            self._heard = True
        except queue.Empty:
            self._owed, self._heard = wait, False
            raise XcpError(f"no answer to command 0x{request[0]:02X}") from None
        if len(reply) < 1 or reply[0] != _OK:
            raise XcpError(f"command 0x{request[0]:02X} refused: {reply.hex()}")
        return reply

    def open(self) -> None:
        """Connect and unlock; the slave locks again on every connect."""
        self._ask(_CONNECT, 0)
        reply = self._ask(_GET_SEED, 0, _CAL)
        if len(reply) < 2 or (reply[1] and len(reply) < 6):
            raise XcpError(f"seed reply too short: {reply.hex()}")
        if reply[1]:
            key = key_for(int.from_bytes(reply[2:6], "big"))
            self._ask(_UNLOCK, 4, *key.to_bytes(4, "big"))

    def close(self) -> None:
        self._ask(_DISCONNECT)

    def upload(self, address: int, length: int) -> bytes:
        if not 0 < address <= 0xFFFFFFFF - length:
            raise XcpError(f"address 0x{address:X} does not fit the 32 bits of XCP")
        out = b""
        while len(out) < length:
            step = min(MAX_UPLOAD, length - len(out))
            reply = self._ask(_SHORT_UPLOAD, step, 0, 0, *(address + len(out)).to_bytes(4, "big"))
            if len(reply) < 1 + step:
                raise XcpError(f"reply too short for {step} bytes: {reply.hex()}")
            out += reply[1:1 + step]
        return out


def check_image(master: XcpMaster, image: elf.Image) -> str:
    """Raise unless the node holds the program of this ELF file, told by the build identifier both carry."""
    if not image.build_id:
        raise XcpError(f"{image.path.name} carries no build identifier to compare: link the firmware with"
                       " -Wl,--build-id and keep .note.gnu.build-id in memory that XCP can read")
    address, wanted = image.build_id
    deadline = time.monotonic() + _BOOT_S
    while True:
        try:
            master.open()
            break
        except XcpError:
            if time.monotonic() > deadline:
                raise
    for at in range(0, len(wanted), MAX_UPLOAD):
        part = wanted[at:at + MAX_UPLOAD]
        if _read(master, address + at, len(part)) != part:
            raise XcpError(f"{image.path.name} is not the program on the node (another build identifier):"
                           " flash it, or name the ELF file that was flashed")
    return "build id"


def _read(master: XcpMaster, address: int, length: int) -> bytes:
    for attempt in range(1, _TRIES + 1):
        try:
            return master.upload(address, length)
        except XcpError:
            if attempt == _TRIES:
                raise
            master.open()
    raise AssertionError("unreachable")


class Poller:
    """Reads one node's probes over XCP with a fixed period in its own thread and keeps the last values."""

    def __init__(self, master: XcpMaster, items: Sequence[tuple[Probe, int]], little: bool, period_s: float):
        self.master, self.items, self.little, self.period_s = master, list(items), little, period_s
        self.values: dict[str, tuple[float, ...]] = {}
        self.stamps: dict[str, float] = {}
        self._round_s = 0.0
        self.errors = 0  # failures after the first full round; a node that is still booting does not answer
        self.last_error = ""
        self._open = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def read_once(self) -> None:
        began = time.monotonic()
        try:
            if not self._open:
                self.master.open()
                self._open = True
            for probe, address in self.items:
                self.values[probe.key] = decode(probe, self.master.upload(address, size_of(probe)), self.little)
                self.stamps[probe.key] = time.monotonic()
            self._round_s = time.monotonic() - began
        except Exception as exc:  # noqa: BLE001 - no error may end the thread: its values would stay for ever
            self._open = False
            self.errors += len(self.values) == len(self.items)
            self.last_error = str(exc)

    def stale(self, key: str) -> bool:
        """True when the value was read once and not again for several periods: the node does not answer."""
        limit = max(STALE_MIN_S, 5 * self.period_s, 3 * self._round_s)
        stamp = self.stamps.get(key)
        return stamp is not None and time.monotonic() - stamp > limit

    def _run(self) -> None:
        while not self._stop.is_set():
            began = time.monotonic()
            self.read_once()
            self._stop.wait(max(0.0, self.period_s - (time.monotonic() - began)))

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)
        if self._open:
            self._open = False
            try:
                self.master.close()
            except Exception as exc:  # noqa: BLE001 - closing must go on whatever the bus does
                self.last_error = str(exc)
