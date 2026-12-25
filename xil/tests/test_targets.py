# SPDX-License-Identifier: Apache-2.0
"""Boards as data: what is in the repository, what comes from the local file, and when flashing is refused."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from xil import targets

REPO = Path(__file__).resolve().parents[2]
PROBE = """Found 2 stlink programmers
 1.
  version:    V3J13
  serial:     AAAA0001
  flash:      524288 (pagesize: 2048)
  chipid:     0x469
  dev-type:   STM32G47x_G48x
 2.
  version:    V2J40
  serial:     BBBB0002
  chipid:     0x463
  dev-type:   STM32F413_F423
"""
XDS = "<<<< Device 0 >>>>\nVID: 0x0451    PID: 0xbef3\nSerial Num:   CCCC0003\n"
TWO_XDS = XDS + "<<<< Device 1 >>>>\nSerial Num:   DDDD0004\n"


@pytest.fixture
def local(tmp_path):
    path = tmp_path / "boards.local.yaml"
    path.write_text("boards:\n  cvc-g474: {serial: AAAA0001}\n  fzc-g474: {serial: BBBB0002}\n"
                    "  rzc-f413: {serial: BBBB0002}\n  sc-tms570: {serial: CCCC0003}\n", encoding="utf-8")
    return path


@pytest.fixture
def host(monkeypatch):
    """A host with two ST-Links and one XDS110; records what would have been run."""
    ran = []
    monkeypatch.setattr(targets, "_output", lambda command: XDS if command[0] == "xdsdfu" else PROBE)
    monkeypatch.setattr(targets, "_run", ran.append)
    return ran


def test_every_board_type_of_the_makefiles_has_an_entry():
    boards = targets.load("no-such-file")
    makefiles = {path.relative_to(REPO).as_posix() for path in (REPO / "firmware" / "platform").glob("*/Makefile.*")
                 if path.suffix not in (".posix", ".diag")}
    assert {board["makefile"] for board in boards.values()} == makefiles
    assert {board.get("ecu") for board in boards.values()} >= {"cvc", "fzc", "rzc", "sc"}


def test_the_repository_file_holds_no_serial_or_port():
    for name, board in targets.load("no-such-file").items():
        assert not {"serial", "port"} & set(board), name


def test_commands_are_lists_that_call_files_of_the_repository():
    for board in targets.load("no-such-file").values():
        for action in ("flash", "reset"):
            command = board.get(action, [])
            assert isinstance(command, list)
            for part in command:
                if "/" in part:
                    assert (REPO / part).is_file(), part


def test_the_local_file_adds_serials_and_may_add_nothing_else(tmp_path, local, monkeypatch):
    monkeypatch.setenv("XIL_BOARDS_LOCAL", str(local))
    assert targets.load()["cvc-g474"]["serial"] == "AAAA0001"
    for text, message in (("boards: {x: {serial: a}}", "unknown board 'x'"),
                          ("boards: {cvc-g474: {flash: [rm]}}", r"unknown key\(s\) \['flash'\]")):
        bad = tmp_path / "bad.yaml"
        bad.write_text(text, encoding="utf-8")
        with pytest.raises(targets.TargetError, match=message):
            targets.load(bad)


def test_flash_runs_the_script_for_the_identified_board(local, host):
    targets.flash("cvc-g474", "build/stm32/cvc.bin", local)
    assert host == [["bash", "scripts/hil/flash_stm32.sh", "cvc", "--flash-only", "--serial", "AAAA0001"]]
    targets.flash("sc-tms570", REPO / "build" / "tms570" / "sc.elf", local)
    assert host[1] == ["bash", "scripts/hil/flash_tms570.sh", "--flash-only", "--serial", "CCCC0003"]


@pytest.mark.parametrize("name, image, message", [
    ("fzc-g474", "build/stm32/fzc.bin", "holds chip 0x463, not 0x469"),
    ("rzc-g474", "build/stm32/rzc.bin", "no serial"),
    ("cvc-g474", "build/stm32/fzc.bin", "writes build/stm32/cvc.bin"),
    ("l552", "x", "no flash command"),
    ("nothing", "x", "no board 'nothing'"),
])
def test_flash_is_refused(local, host, name, image, message):
    with pytest.raises(targets.TargetError, match=message):
        targets.flash(name, image, local)
    assert host == []


def test_a_probe_that_is_not_attached_is_refused(tmp_path, host):
    local = tmp_path / "l.yaml"
    local.write_text("boards: {cvc-g474: {serial: ZZZZ}}", encoding="utf-8")
    with pytest.raises(targets.TargetError, match="not attached"):
        targets.reset("cvc-g474", local)
    assert host == []


def test_reset_goes_to_one_board(local, host):
    targets.reset("cvc-g474", local)
    assert host == [["st-flash", "--serial", "AAAA0001", "reset"]]


def test_doctor_lists_what_is_there_and_what_is_missing_and_runs_no_change(local, host):
    rows = {what: (ok, detail) for what, ok, detail in targets.doctor(local)}
    assert {"gcc", "arm-none-eabi-gcc", "tiarmclang", "st-flash", "openocd"} <= set(rows)
    assert any(what.startswith("CAN") for what in rows)
    assert rows["board cvc-g474"] == (True, "attached and identified")
    assert rows["board fzc-g474"][0] is False and "0x463" in rows["board fzc-g474"][1]
    assert host == []


# ---- review findings B1 to B3 ----

def test_every_flash_and_reset_command_names_the_board_by_its_serial():
    for name, board in targets.load("no-such-file").items():
        for action in ("flash", "reset"):
            if action in board:
                assert "{serial}" in board[action], (name, action)


def test_the_f413_is_flashed_by_serial_with_a_second_stlink_attached(local, host):
    targets.flash("rzc-f413", "build/stm32f4/rzc_f4.bin", local)
    assert host == [["st-flash", "--serial", "BBBB0002", "--reset", "write", "build/stm32f4/rzc_f4.bin",
                     "0x08000000"]]


def test_two_xds110_probes_refuse_a_flash(local, host, monkeypatch):
    monkeypatch.setattr(targets, "_output", lambda command: TWO_XDS)
    with pytest.raises(targets.TargetError, match="only this board"):
        targets.flash("sc-tms570", "build/tms570/sc.elf", local)
    assert host == []


def test_two_probes_with_one_serial_are_refused(local, host, monkeypatch):
    monkeypatch.setattr(targets, "_output", lambda command: PROBE.replace("BBBB0002", "AAAA0001"))
    with pytest.raises(targets.TargetError, match="same serial"):
        targets.reset("cvc-g474", local)
    assert host == []


def test_a_command_that_cannot_name_the_board_is_refused(local, host, monkeypatch):
    boards = targets.load(local)
    boards["cvc-g474"]["reset"] = ["st-flash", "reset"]
    monkeypatch.setattr(targets, "load", lambda local=None: boards)
    with pytest.raises(targets.TargetError, match="serial"):
        targets.reset("cvc-g474", local)
    assert host == []


def test_the_local_file_cannot_change_which_file_is_flashed(tmp_path):
    path = tmp_path / "l.yaml"
    path.write_text("boards: {cvc-g474: {image: other.bin}}", encoding="utf-8")
    with pytest.raises(targets.TargetError, match=r"unknown key\(s\) \['image'\]"):
        targets.load(path)


# The scripts run with fake tools only, from a copy of their own, and only on Linux: "bash" on Windows may be WSL's.
on_linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the flash scripts run on Linux")


def script(tmp_path: Path, name: str, args: list[str], stlinks: str = PROBE, xds: str = XDS,
           uniflash: bool = True, env: dict[str, str] | None = None) -> tuple[int, list[str], str]:
    """(exit code, what the fake flash tools were called with, output) of one script of scripts/hil."""
    root, fake = tmp_path / "repo", tmp_path / "bin"
    log = tmp_path / "flashed.log"
    for folder in (root / "scripts" / "hil", root / "build" / "stm32", root / "build" / "tms570", fake,
                   root / "firmware" / "ecu" / "sc"):
        folder.mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "hil" / name).write_bytes((REPO / "scripts" / "hil" / name).read_bytes())
    ccxml = "firmware/ecu/sc/TMS570LC43xx_XDS110.ccxml"
    (root / ccxml).write_bytes((REPO / ccxml).read_bytes())
    (root / "build" / "stm32" / "cvc.elf").write_text("CVC Boot [abcdef12]\n")
    (root / "build" / "tms570" / "sc.elf").write_text("SC Boot [abcdef12]\n")
    tools = {"git": "echo abcdef12", "strings": 'exec cat "$1"',
             "st-info": f"cat <<'END'\n{stlinks}END", "xdsdfu": f"cat <<'END'\n{xds}END",
             "st-flash": f'echo "st-flash $*" >> "{log}"',
             "dslite": f'echo "dslite $*" >> "{log}"\nfor a in "$@"; do case "$a" in --config=*) '
                       f'cp "${{a#--config=}}" "{tmp_path}/used.ccxml";; esac; done'}
    for tool, body in tools.items():
        (fake / tool).write_text(f"#!/bin/bash\n{body}\n")
        (fake / tool).chmod(0o755)
    environment = {"PATH": f"{fake}:/usr/bin:/bin", "UNIFLASH_PATH": str(fake / ("dslite" if uniflash else "none")),
                   **(env or {})}
    for tool in ("st-flash", "st-info", "xdsdfu"):
        found = shutil.which(tool, path=environment["PATH"])
        assert found == str(fake / tool), f"{tool} would be the real one: {found}"
    done = subprocess.run(["bash", str(root / "scripts" / "hil" / name), *args], env=environment, cwd=root,
                          capture_output=True, text=True, timeout=30)
    calls = log.read_text().splitlines() if log.exists() else []
    return done.returncode, calls, done.stdout + done.stderr


@on_linux
def test_the_tms570_script_writes_the_serial_into_the_target_configuration(tmp_path):
    code, calls, out = script(tmp_path, "flash_tms570.sh", ["--flash-only", "--serial", "CCCC0003"])
    assert code == 0 and len(calls) == 1, out
    used = (tmp_path / "used.ccxml").read_text()
    assert 'id="Debug Probe Selection"' in used and 'Value="CCCC0003" id="-- Enter the serial number"' in used
    assert used.index("Debug Probe Selection") < used.index("<platform ")


@on_linux
@pytest.mark.parametrize("args, xds", [
    (["--flash-only"], TWO_XDS), (["--flash-only", "--serial", "CCCC0003"], TWO_XDS),
    (["--flash-only", "--serial", "EEEE0005"], XDS), (["--flash-only"], ""),
    (["--flash-only", "--serial", 'x"/><y'], XDS),
])
def test_the_tms570_script_refuses_what_is_not_exactly_one_named_probe(tmp_path, args, xds):
    code, calls, out = script(tmp_path, "flash_tms570.sh", args, xds=xds)
    assert code != 0 and calls == [], out


@on_linux
def test_the_tms570_script_fails_without_uniflash(tmp_path):
    code, calls, out = script(tmp_path, "flash_tms570.sh", ["--flash-only"], uniflash=False)
    assert code != 0 and calls == [] and "UniFlash" in out


@on_linux
def test_the_stm32_script_refuses_to_choose_among_probes(tmp_path):
    code, calls, out = script(tmp_path, "flash_stm32.sh", ["cvc", "--flash-only"])
    assert code != 0 and calls == [] and "serial" in out


@on_linux
def test_the_stm32_script_names_the_probe_it_writes_through(tmp_path):
    one = " 1.\n  serial:     AAAA0001\n  chipid:     0x469\n"
    for args, stlinks, env in ((["cvc", "--flash-only"], one, None),
                               (["cvc", "--flash-only", "--serial", "AAAA0001"], PROBE, None),
                               (["cvc", "--flash-only"], PROBE, {"STLINK_CVC": "AAAA0001"})):
        code, calls, out = script(tmp_path, "flash_stm32.sh", args, stlinks=stlinks, env=env)
        assert code == 0 and calls[-1].startswith("st-flash --serial AAAA0001 write "), out
