# SPDX-License-Identifier: Apache-2.0
"""Linux: run a program with its own /tmp. Usage: launch.py FOLDER PROGRAM [ARG...], or launch.py FOLDER --check."""

from __future__ import annotations

import ctypes
import os
import sys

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


def main(argv: list[str]) -> None:
    folder, program = argv[0], argv[1]
    if program == "--check":
        private_tmp(folder)
        return
    # Opened before the mount: the program itself may lie under /tmp.
    handle = os.open(program, os.O_RDONLY)
    os.set_inheritable(handle, True)
    private_tmp(folder)
    os.execve(handle, argv[1:], os.environ)


if __name__ == "__main__":
    main(sys.argv[1:])
