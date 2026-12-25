# SPDX-License-Identifier: Apache-2.0
"""Builds the preload library and the kernel on first use and declares the kernel's functions for ctypes."""

from __future__ import annotations

import ctypes as ct
import functools
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = ("shim.c", "refuse.c", "fork.c", "fork.h", "kernel.c", "protocol.h", "Makefile")
LIBRARIES = ("shim.so", "kernel.so")

DONE, MORE, RESTART, REFUSED, STALLED = 0, 1, 2, -1, -2
FRAME, EXIT, LOSS, REPLACED = 0, 1, 2, 3
DROP, DELAY, CORRUPT, REPLAY = 0, 1, 2, 3
NEVER = 2**64 - 1
TEST_SIDE = 255


class Record(ct.Structure):
    """One frame, program end or lost frame, as struct xk_record in kernel.c."""

    _fields_ = [("t_us", ct.c_uint64), ("id", ct.c_uint32), ("kind", ct.c_uint8), ("src", ct.c_uint8),
                ("bus", ct.c_uint8), ("len", ct.c_uint8), ("data", ct.c_uint8 * 8)]


_U8, _U16, _U32, _U64, _INT, _PTR = ct.c_uint8, ct.c_uint16, ct.c_uint32, ct.c_uint64, ct.c_int, ct.c_void_p
_BYTES, _RECORDS = ct.c_char_p, ct.POINTER(Record)
_FUNCTIONS = {
    "xk_new": (_PTR, (_U32, _U32, _U32)),
    "xk_free": (None, (_PTR,)),
    "xk_copy": (_PTR, (_PTR,)),
    "xk_fd": (_INT, (_PTR, _INT)),
    "xk_join": (_INT, (_PTR, _INT, _INT, _U32)),
    "xk_error": (_BYTES, (_PTR,)),
    "xk_now": (_U64, (_PTR,)),
    "xk_local": (_U64, (_PTR, _INT)),
    "xk_jitter": (None, (_PTR, _INT, _U32, _U64)),
    "xk_attach": (_INT, (_PTR, _INT, _INT, _U32, _U32)),
    "xk_boot": (_INT, (_PTR, _INT, _RECORDS, ct.POINTER(_U32))),
    "xk_run": (_INT, (_PTR, _U64, _RECORDS, _U32, ct.POINTER(_U32), ct.POINTER(_INT))),
    "xk_send": (None, (_PTR, _U8, _U32, _U8, _BYTES, _U32)),
    "xk_datagram": (None, (_PTR, _INT, _U16, _U16, _BYTES)),
    "xk_poke": (_INT, (_PTR, _INT, _U64, _U32, _BYTES)),
    "xk_probes": (None, (_PTR, _INT, _BYTES, _U32)),
    "xk_fault": (_INT, (_PTR, _INT, _U32, _INT, _U64, _INT, _INT, _U64)),
    "xk_source": (_INT, (_PTR, _INT, _U8, _U32, _U8, _BYTES, _U64, _U64)),
    "xk_off": (None, (_PTR, _INT, _U64)),
    "xk_freeze": (None, (_PTR, _INT, _U64)),
    "xk_clock": (None, (_PTR, _INT, ct.c_int64, _U64)),
}


def _cache() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    digest = hashlib.sha256()
    for name in SOURCES:
        digest.update(name.encode() + b"\0" + (HERE / name).read_bytes())
    return Path(base) / "xil" / "lockstep" / digest.hexdigest()[:16]


def build() -> Path:
    """The folder with shim.so and kernel.so of the current sources; safe when many processes ask at once."""
    out = _cache()
    if all((out / name).is_file() for name in LIBRARIES):
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    fresh = Path(tempfile.mkdtemp(prefix="build-", dir=out.parent))
    made = subprocess.run(["make", "-C", str(HERE), f"OUT={fresh}", "all"], capture_output=True, text=True, timeout=120)
    if made.returncode:
        raise RuntimeError(f"the lockstep libraries do not build:\n{made.stderr[-3000:]}")
    try:
        fresh.rename(out)
    except OSError:
        shutil.rmtree(fresh, ignore_errors=True)
    return out


@functools.cache
def libraries() -> tuple[ct.CDLL, Path]:
    """The loaded kernel and the path of the preload library."""
    folder = build()
    kernel = ct.CDLL(str(folder / "kernel.so"))
    for name, (result, arguments) in _FUNCTIONS.items():
        function = getattr(kernel, name)
        function.restype, function.argtypes = result, arguments
    return kernel, folder / "shim.so"
