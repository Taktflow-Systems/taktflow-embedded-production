# SPDX-License-Identifier: Apache-2.0
"""Windows: a job object that the system closes with this process, so no program in it survives its parent."""

from __future__ import annotations

import os
import subprocess

_KILL_ON_JOB_CLOSE = 0x2000
_EXTENDED_LIMITS = 9
_jobs: dict[int, int] = {}


def _make_job() -> int:
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("minimum_set", ctypes.c_size_t), ("maximum_set", ctypes.c_size_t),
                    ("processes", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                    ("scheduling", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    job = kernel.CreateJobObjectW(None, None)
    limits = Extended()
    limits.basic.flags = _KILL_ON_JOB_CLOSE
    if not job or not kernel.SetInformationJobObject(job, _EXTENDED_LIMITS, ctypes.byref(limits),
                                                     ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def prepare() -> None:
    """Make the job ahead of the first program: the first time takes tens of milliseconds, which a run would see."""
    if os.name == "nt" and os.getpid() not in _jobs:
        _jobs[os.getpid()] = _make_job()


def end_with_this_process(process: subprocess.Popen) -> None:
    """Does nothing on other systems. The handle stays open on purpose: the system closes it when we end."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    prepare()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    if not kernel.AssignProcessToJobObject(_jobs[os.getpid()], int(process._handle)):
        error = ctypes.get_last_error()
        if process.poll() is None:  # a program that already ended cannot be assigned
            process.kill()
            raise ctypes.WinError(error)
