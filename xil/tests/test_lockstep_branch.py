# SPDX-License-Identifier: Apache-2.0
"""Branching of the lockstep engine: a kept world continues as the world it was taken from, many times over."""

import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

from xil.contract import BranchingEngine, Event, Probe, Stimulus
from xil.tests.test_lockstep import (
    ECUS,
    PEDAL_PORT,
    REPO,
    _children,
    compile_stub,
    drive,
    ecu_folder,
    ecu_nodes,
    frames,
    node,
    started,
)

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("gcc"),
                                reason="the lockstep engine needs Linux and gcc")

PORT = 9200

# Every 10 ms the last datagram byte goes into files held open; frame 0x300 says what the program reads back.
KEEPER = r"""
#include <fcntl.h>
#include <linux/can.h>
#include <net/if.h>
#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

static long size_of(const char *path)
{
    struct stat info;
    return stat(path, &info) ? -1 : (long)info.st_size;
}

int main(void)
{
    struct ifreq ifr = {0};
    struct sockaddr_can can_addr = {.can_family = AF_CAN};
    struct sockaddr_in udp_addr = {.sin_family = AF_INET, .sin_port = htons(9200)};
    int can = socket(PF_CAN, SOCK_RAW, CAN_RAW), udp = socket(AF_INET, SOCK_DGRAM | SOCK_NONBLOCK, 0);
    int writer, reader, gone;
    FILE *stream;
    uint8_t command = 'a', past = 0, mine = 0;
    strcpy(ifr.ifr_name, "vcan0");
    if (ioctl(can, SIOCGIFINDEX, &ifr) < 0) exit(9);
    can_addr.can_ifindex = ifr.ifr_ifindex;
    bind(can, (struct sockaddr *)&can_addr, sizeof can_addr);
    bind(udp, (struct sockaddr *)&udp_addr, sizeof udp_addr);
    mkdir("/tmp/deep", 0755);
    writer = open("/tmp/deep/history.bin", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    reader = open("/tmp/deep/history.bin", O_RDONLY);
    stream = fopen("/tmp/stream.txt", "w+");
    gone = open("/tmp/gone.bin", O_RDWR | O_CREAT, 0644);
    unlink("/tmp/gone.bin");
    if (writer < 0 || reader < 0 || gone < 0 || !stream) exit(10);
    for (uint8_t n = 1;; n++) {
        struct can_frame f = {.can_id = 0x300, .can_dlc = 8};
        usleep(10000);
        while (recv(udp, &command, 1, MSG_DONTWAIT) == 1) {}
        if (command == 'X') exit(7);
        if (command == 'A') abort();
        if (write(writer, &command, 1) != 1 || read(reader, &past, 1) != 1) exit(11);
        if (write(gone, &command, 1) != 1 || lseek(gone, -1, SEEK_CUR) < 0 || read(gone, &mine, 1) != 1) exit(12);
        fputc(command, stream);
        if (n % 3 == 0) fflush(stream);
        f.data[0] = n;
        f.data[1] = past;
        f.data[2] = (uint8_t)size_of("/tmp/deep/history.bin");
        f.data[3] = (uint8_t)size_of("/tmp/stream.txt");
        f.data[4] = (uint8_t)lseek(gone, 0, SEEK_CUR);
        f.data[5] = mine;
        f.data[6] = command;
        f.data[7] = (uint8_t)ftell(stream);
        if (write(can, &f, sizeof f) != sizeof f) exit(13);
    }
}
"""


@pytest.fixture(scope="module")
def stub(tmp_path_factory) -> Path:
    return compile_stub(tmp_path_factory.mktemp("stub"))


@pytest.fixture(scope="module")
def keeper(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("keeper")
    (folder / "keeper.c").write_text(KEEPER, encoding="utf-8")
    subprocess.run(["gcc", "-O2", "-o", str(folder / "keeper"), str(folder / "keeper.c")], check=True,
                   capture_output=True)
    return folder / "keeper"


def kept_world(program: Path, **options):
    return started([node(program, "k", udp=[PORT])], **options)


def script(engine, commands: dict[int, bytes], until_ms: int, start_ms: int = 0) -> list:
    """Run in steps of 10 ms; at the named times a command goes to the keeper."""
    got = []
    for ms in range(start_ms, until_ms, 10):
        if ms in commands:
            engine.datagram("k", PORT, commands[ms])
        got += engine.advance((ms + 10) * 1000)
    return got


def rows(items) -> list:
    return [(item.t_us, item.id, item.src, item.data) for item in frames(items)]


def events(items) -> list:
    return [(item.t_us, item.source, dict(item.data)) for item in items if isinstance(item, Event)]


def alive(pid: int) -> bool:
    """A process that runs; one that ended and waits to be reaped does not."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


COMMANDS = {0: b"b", 30: b"c", 60: b"d", 90: b"e"}


def test_a_branch_with_the_same_future_is_the_run_without_a_branch(keeper):
    plain = kept_world(keeper)
    expected = rows(script(plain, COMMANDS, 150))
    plain.close()
    engine = kept_world(keeper)
    assert isinstance(engine, BranchingEngine) and "branch" in engine.capabilities
    head = rows(script(engine, COMMANDS, 50))
    kept = engine.snapshot()
    straight = rows(script(engine, COMMANDS, 150, 50))
    engine.restore(kept)
    assert engine.now_us == 50_000
    again = rows(script(engine, COMMANDS, 150, 50))
    engine.close()
    assert len(expected) == 14
    assert head + straight == expected and head + again == expected


@pytest.mark.parametrize("order", [(b"p", b"q"), (b"q", b"p")])
def test_two_futures_of_one_snapshot_do_not_see_each_other(keeper, order):
    alone = {}
    for command in order:
        engine = kept_world(keeper)
        script(engine, {}, 40)
        alone[command] = rows(script(engine, {40: command}, 120, 40))
        engine.close()
    engine = kept_world(keeper)
    script(engine, {}, 40)
    kept = engine.snapshot()
    for command in order:
        engine.restore(kept)
        assert rows(script(engine, {40: command}, 120, 40)) == alone[command]
    engine.close()
    assert alone[b"p"] != alone[b"q"]


def test_a_hundred_restores_give_one_result(keeper):
    before = set(_children(os.getpid()))
    engine = kept_world(keeper)
    script(engine, COMMANDS, 50)
    kept = engine.snapshot()
    results = set()
    for _ in range(100):
        engine.restore(kept)
        results.add(tuple(rows(script(engine, COMMANDS, 90, 50))))
    pids = set(_children(os.getpid())) - before
    engine.close()
    assert len(results) == 1 and len(next(iter(results))) == 4
    assert len(pids) == 2  # the running program and the kept one: nothing of the hundred is left


def test_a_restored_world_can_be_kept_again_and_outlives_its_source(keeper):
    engine = kept_world(keeper)
    script(engine, COMMANDS, 30)
    first = engine.snapshot()
    script(engine, COMMANDS, 60, 30)
    engine.restore(first)
    script(engine, {30: b"z"}, 70, 30)
    second = engine.snapshot()
    expected = rows(script(engine, {}, 110, 70))
    engine.discard(first)
    engine.restore(second)
    assert rows(script(engine, {}, 110, 70)) == expected
    with pytest.raises(ValueError, match="no kept world 1"):
        engine.restore(first)
    with pytest.raises(ValueError, match="no kept world 0"):
        engine.discard(0)
    engine.close()


@pytest.mark.parametrize("command,code", [(b"X", 7), (b"A", -6)])
def test_a_copy_ends_with_the_exit_code_of_its_source(keeper, command, code):
    engine = kept_world(keeper)
    script(engine, {}, 30)
    expected = events(script(engine, {30: command}, 60, 30))
    engine.close()
    engine = kept_world(keeper)
    script(engine, {}, 30)
    kept = engine.snapshot()
    engine.restore(kept)
    assert events(script(engine, {30: command}, 60, 30)) == expected
    assert [event[2] for event in expected] == [{"state": "exited", "code": code}]
    engine.restore(kept)
    assert len(rows(script(engine, {}, 60, 30))) == 3
    engine.close()


# ---- faults that are active at the moment of the snapshot ----

FAULTS = [
    Stimulus("bus.delay", {"id": 0x100, "ms": 7}, 60),
    Stimulus("bus.drop", {"id": 0x101, "src": "b"}, 40),
    Stimulus("bus.replay", {"id": 0x100}, 80),
    Stimulus("bus.corrupt", {"id": 0x555, "byte": 0, "xor": 255}, 100),
    Stimulus("bus.inject", {"id": 0x555, "data": "0102", "period_ms": 3}, 90),
    Stimulus("node.freeze", {"node": "c"}, 45),
    Stimulus("node.clock", {"node": "a", "ppm": 200_000}, 70),
    Stimulus("node.kill", {"node": "d"}, 30),
    Stimulus("node.kill", {"node": "e"}),
]


def faulty_world(stub):
    engine = started([node(stub, name, index) for index, name in enumerate("abcde")], [Probe("a", "knob")])
    engine.advance(20_000)
    for stimulus in FAULTS:
        engine.apply(stimulus)
    return engine


def test_faults_and_pending_work_go_on_in_every_copy(stub):
    poke = Stimulus("probe.poke", {"node": "a", "symbol": "knob", "value": 9})
    plain = faulty_world(stub)
    plain.advance(35_000)
    plain.apply(poke)
    expected = plain.advance(200_000)
    plain.close()
    engine = faulty_world(stub)
    engine.advance(35_000)
    engine.apply(poke)
    kept = engine.snapshot()
    first = engine.advance(200_000)
    engine.restore(kept)
    second = engine.advance(200_000)
    value = engine.probe("a.knob")
    engine.close()
    assert rows(first) == rows(expected) == rows(second)
    assert events(first) == events(expected) == events(second)
    assert value == (9.0,) and {f.src for f in frames(second)} == {"a", "b", "c", "d", "test"}


def test_the_fault_memory_of_a_restarted_node_is_that_of_its_world(stub):
    engine = started([node(stub)])
    engine.advance(15_000)
    kept = engine.snapshot()
    boots = []
    for _ in range(2):
        engine.restore(kept)
        for until in (35_000, 55_000):
            engine.apply(Stimulus("node.restart", {"node": "a"}))
            boots.append(frames(engine.advance(until))[-1].data[1])
    engine.close()
    assert boots == [2, 3, 2, 3]


# ---- processes, limits and costs ----

def test_a_copy_that_fails_leaves_the_world_as_it_was_and_no_process(stub):
    from xil.engine.lockstep import LockstepError

    before = set(_children(os.getpid()))
    engine = started([node(stub, "a", 0), node(stub, "b", 1)])
    engine.advance(15_000)
    os.mkfifo(engine.folder_of_run / "0" / "b" / "pipe")
    with pytest.raises(LockstepError, match="cannot be copied"):
        engine.snapshot()
    assert len(set(_children(os.getpid())) - before) == 2 and len(list(engine.folder_of_run.glob("[0-9]*"))) == 1
    assert len(frames(engine.advance(25_000))) == 2
    engine.close()
    assert set(_children(os.getpid())) == before

def test_no_process_and_no_folder_stays_after_discard_and_close(stub):
    before = set(_children(os.getpid()))
    engine = started([node(stub, "a", 0), node(stub, "b", 1)], cpu=None)
    engine.advance(15_000)
    kept = [engine.snapshot() for _ in range(3)]
    engine.restore(kept[0])
    engine.advance(30_000)
    made = set(_children(os.getpid())) - before
    assert len(made) == 8 and all(os.sched_getaffinity(pid) == {engine.cpu} for pid in made)
    engine.discard(kept[0])
    engine.discard(kept[1])
    assert len(set(_children(os.getpid())) - before) == 4
    assert len(list(engine.folder_of_run.glob("[0-9]*"))) == 2
    folder = engine.folder_of_run
    engine.close()
    assert not folder.exists() and set(_children(os.getpid())) == before


def test_more_kept_worlds_than_allowed_are_refused(stub):
    from xil.engine.lockstep import LockstepError

    engine = started([node(stub)], keep=2)
    engine.advance(15_000)
    first = engine.snapshot()
    engine.snapshot()
    with pytest.raises(LockstepError, match="2 worlds are kept"):
        engine.snapshot()
    engine.discard(first)
    assert engine.snapshot() == 3
    assert len(frames(engine.advance(25_000))) == 1
    engine.close()


def test_a_python_that_dies_takes_its_kept_worlds_with_it(stub):
    code = (f"import os, sys\nsys.path.insert(0, {str(REPO)!r})\n"
            "from pathlib import Path\nfrom xil.tests.test_lockstep import node, started, _children\n"
            f"engine = started([node(Path({str(stub)!r}))])\n"
            "engine.advance(15_000)\nkept = engine.snapshot()\nengine.restore(kept)\n"
            "print(*_children(os.getpid()), flush=True)\nos._exit(0)\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, check=True)
    pids, deadline = [int(pid) for pid in out.stdout.split()], time.monotonic() + 5
    assert len(pids) == 2
    while any(alive(pid) for pid in pids):
        assert time.monotonic() < deadline, "a program outlived Python"


# ---- the seven ECU programs ----

def pedal(engine, start_ms: int, until_ms: int, value: int) -> list:
    engine.datagram("cvc", PEDAL_PORT, value.to_bytes(2, "little"))
    return drive(engine, (until_ms - start_ms) / 1000, start_ms)


def ecu_engine():
    if ecu_folder() is None:
        pytest.skip("no ECU programs: set XIL_ECUS or build them with 'make -C xil/engine/lockstep ecus'")
    return started(ecu_nodes(), ecus=ecu_folder())


def test_branches_of_seven_ecus_are_the_unbranched_runs():
    expected = {}
    for value in (100, 9000):
        engine = ecu_engine()
        head = rows(drive(engine, 7))
        expected[value] = head + rows(pedal(engine, 7000, 9000, value))
        engine.close()
    engine = ecu_engine()
    head = rows(drive(engine, 7))
    kept = engine.snapshot()
    for value in (100, 9000, 100):
        engine.restore(kept)
        assert head + rows(pedal(engine, 7000, 9000, value)) == expected[value]
    engine.close()
    assert expected[100] != expected[9000]


def memory_kb(pids) -> int:
    """Proportional set size: pages shared between copies count once in the sum."""
    total = 0
    for pid in pids:
        lines = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
        total += next(int(line.split()[1]) for line in lines if line.startswith("Pss:"))
    return total


def test_a_restore_of_seven_ecus_costs_less_than_50_ms():
    engine = ecu_engine()
    drive(engine, 7)
    began = time.perf_counter()
    kept = engine.snapshot()
    taken = time.perf_counter() - began
    before = memory_kb(_children(os.getpid())) + memory_kb([os.getpid()])
    others = [engine.snapshot() for _ in range(10)]
    grown = (memory_kb(_children(os.getpid())) + memory_kb([os.getpid()]) - before) / len(others)
    costs = []
    for number in range(20):
        began = time.perf_counter()
        engine.restore(kept)
        costs.append(time.perf_counter() - began)
        drive(engine, 0.1, 7000)
    engine.close()
    cost = statistics.median(costs)
    print(f"\n{len(ECUS)} ECUs: snapshot {taken * 1000:.1f} ms, restore {cost * 1000:.1f} ms median, "
          f"{max(costs) * 1000:.1f} ms worst, {grown / 1024:.1f} MiB per kept world")
    assert cost < 0.05
