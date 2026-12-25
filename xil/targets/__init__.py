# SPDX-License-Identifier: Apache-2.0
"""Boards as data: load them, check what this host has, identify, flash and reset. Nothing here flashes in a run."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
_BOARDS = Path(__file__).with_name("boards.yaml")
_LOCAL = Path(__file__).with_name("boards.local.yaml")
_LOCAL_KEYS = {"serial", "port", "elf"}


class TargetError(RuntimeError):
    """A board is unknown, not the expected one, or a command failed."""


def load(local: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """The boards of the repository, with serials and ports from the local file when there is one."""
    boards = yaml.safe_load(_BOARDS.read_text(encoding="utf-8"))["boards"]
    path = Path(local or os.environ.get("XIL_BOARDS_LOCAL") or _LOCAL)
    if not path.is_file():
        return boards
    extra = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("boards") or {}
    for name, row in extra.items():
        if name not in boards:
            raise TargetError(f"{path}: unknown board {name!r}")
        unknown = sorted(set(row) - _LOCAL_KEYS)
        if unknown:
            raise TargetError(f"{path}: {name}: unknown key(s) {unknown}")
        boards[name].update(row)
    return boards


def _board(name: str, local: str | Path | None) -> dict[str, Any]:
    boards = load(local)
    if name not in boards:
        raise TargetError(f"no board {name!r}; known: {sorted(boards)}")
    return boards[name]


def _output(command: list[str]) -> str:
    """Text of a command that only looks."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TargetError(f"{command[0]}: {exc}") from exc
    return done.stdout + done.stderr


def stlink_probes(text: str) -> dict[str, int]:
    """serial -> chip id from the output of `st-info --probe`."""
    found = {}
    for block in re.split(r"(?m)^\s*\d+\.\s*$", text):
        serial = re.search(r"serial:\s*(\S+)", block)
        chip = re.search(r"chipid:\s*(0x[0-9a-fA-F]+)", block)
        if serial and chip:
            found[serial.group(1)] = int(chip.group(1), 16)
    return found


def xds110_probes(text: str) -> list[str]:
    """Serial numbers from the output of `xdsdfu -e`."""
    return re.findall(r"Serial Num:\s*(\S+)", text)


def identify(name: str, local: str | Path | None = None) -> None:
    """Raise unless the probe named in the local file is attached and, where it can be read, the chip matches."""
    board = _board(name, local)
    serial = str(board.get("serial") or "")
    if not serial:
        raise TargetError(f"{name}: no serial in the local board file, so the board cannot be identified")
    wanted = board["identify"]
    if wanted["probe"] == "xds110":
        probes = xds110_probes(_output(["xdsdfu", "-e"]))
        _only_one(name, serial, probes)
        if serial not in probes:
            raise TargetError(f"{name}: its XDS110 probe is not attached")
        return
    text = _output(["st-info", "--probe"])
    _only_one(name, serial, re.findall(r"serial:\s*(\S+)", text))
    attached = stlink_probes(text)
    if serial not in attached:
        raise TargetError(f"{name}: its ST-Link probe is not attached")
    if attached[serial] != wanted["chipid"]:
        raise TargetError(f"{name}: the probe holds chip 0x{attached[serial]:03X}, not 0x{wanted['chipid']:03X}")


def _only_one(name: str, serial: str, attached: list[str]) -> None:
    if attached.count(serial) > 1:
        raise TargetError(f"{name}: two attached probes have the same serial, so it does not name one board")


def command_for(board: Mapping[str, Any], action: str) -> list[str]:
    template = board.get(action)
    if not template:
        raise TargetError(f"this board has no {action} command")
    values = {key: board.get(key, "") for key in ("serial", "port", "image")}
    return [str(part).format(**values) for part in template]


def _run(command: list[str]) -> None:
    done = subprocess.run(command, cwd=REPO, timeout=280)
    if done.returncode != 0:
        raise TargetError(f"{' '.join(command[:2])} ended with code {done.returncode}")


def flash(target: str, image: str | Path, local: str | Path | None = None) -> None:
    """Flash after the board was identified. The scripts flash the built file, so image must be that file."""
    board = _board(target, local)
    command = command_for(board, "flash")
    if (REPO / board["image"]).resolve() != (REPO / image).resolve():
        raise TargetError(f"{target}: its flash command writes {board['image']}, not {image}")
    _names_the_board(target, board, "flash")
    identify(target, local)
    # DSLite takes the serial from a target configuration the script writes; never tried with two probes attached.
    if board["identify"]["probe"] == "xds110" and len(xds110_probes(_output(["xdsdfu", "-e"]))) != 1:
        raise TargetError(f"{target}: more than one XDS110 is attached: attach only this board")
    _run(command)


def _names_the_board(target: str, board: Mapping[str, Any], action: str) -> None:
    """Without the serial in the call the tool picks a probe by itself, and it may pick another board."""
    if "{serial}" not in board[action]:
        raise TargetError(f"{target}: its {action} command does not pass the probe's serial to the tool")


def reset(target: str, local: str | Path | None = None) -> None:
    board = _board(target, local)
    command = command_for(board, "reset")
    _names_the_board(target, board, "reset")
    identify(target, local)
    _run(command)


def _tool(name: str, path: str | None = None) -> tuple[str, bool, str]:
    found = shutil.which(path or name)
    return name, bool(found), "found" if found else "not found"


def _tools() -> list[tuple[str, bool, str]]:
    cgt, uniflash = os.environ.get("TI_CGT_DIR"), os.environ.get("UNIFLASH_PATH")
    rows = [_tool(name) for name in ("gcc", "arm-none-eabi-gcc")]
    rows.append(_tool("tiarmclang", str(Path(cgt) / "bin" / "tiarmclang") if cgt else None))
    rows += [_tool(name) for name in ("make", "bash", "st-flash", "st-info", "openocd", "xdsdfu")]
    rows.append(_tool("uniflash (dslite)", uniflash or "dslite.sh"))
    return rows


def _can_interfaces() -> list[tuple[str, bool, str]]:
    if sys.platform.startswith("linux"):
        names = [path.parent.name for path in Path("/sys/class/net").glob("*/type")
                 if path.read_text(encoding="ascii").strip() == "280"]
    else:
        import can

        configs = can.detect_available_configs(["pcan", "gs_usb", "slcan"])
        names = [f"{config['interface']}:{config['channel']}" for config in configs]
    if not names:
        return [("CAN interface", False, "none found")]
    return [(f"CAN {name}", True, "present") for name in sorted(names)]


def _named_boards(local: str | Path | None) -> list[tuple[str, bool, str]]:
    named = {name: row for name, row in load(local).items() if row.get("serial")}
    if not named:
        return [("boards", False, "no board has a serial in the local board file")]
    rows = []
    for name in sorted(named):
        try:
            identify(name, local)
            rows.append((f"board {name}", True, "attached and identified"))
        except TargetError as exc:
            rows.append((f"board {name}", False, str(exc)))
    return rows


def doctor(local: str | Path | None = None) -> list[tuple[str, bool, str]]:
    """(what, present, detail) for compilers, flash tools, CAN interfaces and named boards. Changes nothing."""
    return [*_tools(), *_can_interfaces(), *_named_boards(local)]
