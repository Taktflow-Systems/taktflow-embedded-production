# SPDX-License-Identifier: Apache-2.0
"""Boards as data: what is in the repository, what comes from the local file, and when flashing is refused."""

from __future__ import annotations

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
    assert host[1] == ["bash", "scripts/hil/flash_tms570.sh", "--flash-only"]


@pytest.mark.parametrize("name, image, message", [
    ("fzc-g474", "build/stm32/fzc.bin", "holds chip 0x463, not 0x469"),
    ("rzc-g474", "build/stm32/rzc.bin", "no serial"),
    ("cvc-g474", "build/stm32/fzc.bin", "writes build/stm32/cvc.bin"),
    ("rzc-f413", "build/stm32f4/rzc_f4.elf", "attach only this board"),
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
