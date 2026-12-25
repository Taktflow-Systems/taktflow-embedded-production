# SPDX-License-Identifier: Apache-2.0
"""Linux: run a program that dies with its parent, with its own /tmp when a folder is given.

Usage: launch.py PARENT_PID FOLDER|- PROGRAM [ARG...], or launch.py FOLDER --check."""

from __future__ import annotations

import ctypes
import os
import signal
import sys

_PR_SET_PDEATHSIG = 1
_CLONE_NEWNS = 0x00020000
_MS_BIND = 0x1000
_MS_PRIVATE_TREE = 0x4000 | (1 << 18)


def private_tmp(folder: str) -> None:
    """A mount namespace of our own in which /tmp is the given folder."""
    libc = ctypes.CDLL(None, use_errno=True)
    steps = (lambda: libc.unshare(_CLONE_NEWNS),
             lambda: libc.mount(None, b"/", None, _MS_PRIVATE_TREE, None),
             lambda: libc.mount(os.fsencode(folder), b"/tmp", None, _MS_BIND, None))
    for step in steps:
        if step() != 0:
            raise OSError(ctypes.get_errno(), "no private /tmp")


def die_with(parent: int) -> None:
    """The kernel kills this process, and the program it becomes, when the parent ends in any way."""
    if ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL) != 0:
        raise OSError(ctypes.get_errno(), "no death signal")
    if os.getppid() != parent:  # it ended before the line above
        os._exit(1)


def main(argv: list[str]) -> None:
    if argv[1] == "--check":
        private_tmp(argv[0])
        return
    parent, folder, command = int(argv[0]), argv[1], argv[2:]
    die_with(parent)
    if folder == "-":
        os.execv(command[0], command)
    # Opened before the mount: the program itself may lie under /tmp.
    handle = os.open(command[0], os.O_RDONLY)
    os.set_inheritable(handle, True)
    private_tmp(folder)
    os.execve(handle, command, os.environ)


if __name__ == "__main__":
    main(sys.argv[1:])
