# SPDX-License-Identifier: Apache-2.0
"""The lockstep engine against the findings E1 to E18 of docs/platform/reviews/lockstep-engine.md, on small programs."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from xil.contract import Event
from xil.tests.test_lockstep import _children, frames, node, started

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("gcc"),
                                reason="the lockstep engine needs Linux and gcc")

HEAD = r"""
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/can.h>
#include <linux/can/raw.h>
#include <net/if.h>
#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/timerfd.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

static int can_open(void)
{
    int fd = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    struct ifreq ifr = {0};
    struct sockaddr_can addr = {.can_family = AF_CAN};
    strcpy(ifr.ifr_name, "vcan0");
    if (ioctl(fd, SIOCGIFINDEX, &ifr) < 0) exit(9);
    addr.can_ifindex = ifr.ifr_ifindex;
    bind(fd, (struct sockaddr *)&addr, sizeof addr);
    return fd;
}

static int put(int fd, uint32_t id, const void *data, int len)
{
    struct can_frame f = {.can_id = id, .can_dlc = len};
    memcpy(f.data, data, len);
    return write(fd, &f, sizeof f) == sizeof f ? 0 : errno;
}

static void rest(void)
{
    for (;;) usleep(1000000);
}
"""

PROGRAMS = {
    "nametoindex": r"""
int main(void)
{
    int fd = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    struct sockaddr_can addr = {.can_family = AF_CAN, .can_ifindex = (int)if_nametoindex("vcan0")};
    uint8_t n = (uint8_t)addr.can_ifindex;
    bind(fd, (struct sockaddr *)&addr, sizeof addr);
    usleep(10000);
    put(fd, 0x100, &n, 1);
    rest();
}""",
    "badindex": r"""
int main(void)
{
    int fd = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    struct sockaddr_can addr = {.can_family = AF_CAN, .can_ifindex = atoi(getenv("INDEX"))};
    struct can_frame f = {.can_id = 1, .can_dlc = 1};
    if (getenv("SENDTO")) {
        fd = can_open();
        usleep(10000);
        sendto(fd, &f, sizeof f, 0, (struct sockaddr *)&addr, sizeof addr);
    } else {
        usleep(10000);
        bind(fd, (struct sockaddr *)&addr, sizeof addr);
        put(fd, 1, "x", 1);
    }
    rest();
}""",
    "fortify": r"""
int main(int argc, char **argv)
{
    int fd = can_open();
    volatile size_t len = sizeof(struct can_frame);
    char buf[sizeof(struct can_frame)];
    int8_t got[3];
    (void)argv;
    len += (size_t)argc - 1;
    usleep(10000);
    fcntl(fd, F_SETFL, O_NONBLOCK);
    got[0] = recv(fd, buf, len, MSG_DONTWAIT) < 0 && errno == EAGAIN;
    got[1] = read(fd, buf, len) < 0 && errno == EAGAIN;
    got[2] = recvfrom(fd, buf, len, MSG_DONTWAIT, NULL, NULL) < 0 && errno == EAGAIN;
    put(fd, 0x100, got, 3);
    rest();
}""",
    "files": r"""
int main(void)
{
    int can = can_open(), here = 0;
    char name[] = "/tmp/xil_review_mk_XXXXXX";
    uint8_t out[3];
    struct dirent *e;
    out[0] = openat64(AT_FDCWD, "/tmp/xil_review_at64", O_CREAT | O_WRONLY, 0600) >= 0;
    out[1] = mkstemp(name) >= 0;
    DIR *d = opendir("/tmp");
    while (d && (e = readdir(d))) here += e->d_name[0] != '.';
    out[2] = (uint8_t)here;
    usleep(10000);
    put(can, 0x100, out, 3);
    rest();
}""",
    "getpid": r"""
int main(void) { int fd = can_open(); uint32_t p = (uint32_t)getpid(); put(fd, 1, &p, 4); rest(); }""",
    "writev": r"""
int main(void) { struct iovec v = {"x", 1}; if (writev(can_open(), &v, 1) < 0) return 3; rest(); }""",
    "urandom": r"""
int main(void)
{
    can_open();
    usleep(10000);
    if (open("/dev/urandom", O_RDONLY) < 0) return 3;
    rest();
}""",
    "mtime": r"""
int main(void)
{
    int can = can_open(), fd = open("/tmp/f", O_CREAT | O_WRONLY, 0600);
    struct stat a, b;
    uint32_t t[2];
    stat("/tmp/f", &a);
    fstat(fd, &b);
    t[0] = (uint32_t)a.st_mtime;
    t[1] = (uint32_t)b.st_mtime;
    usleep(10000);
    put(can, 0x100, t, 8);
    rest();
}""",
    "polling": r"""
int main(void)
{
    int can = can_open();
    struct timespec now;
    struct can_frame f;
    for (;;) {
        recv(can, &f, sizeof f, MSG_DONTWAIT);
        clock_gettime(CLOCK_MONOTONIC, &now);
        if (now.tv_sec > 1000 || now.tv_nsec >= 50000000) break;
    }
    put(can, 0x100, "x", 1);
    rest();
}""",
    "loopback": r"""
int main(void)
{
    int tx = can_open(), rx = can_open();
    struct can_frame f;
    uint8_t got[2] = {0, 0};
    put(tx, 0x123, "x", 1);
    usleep(10000);
    while (recv(rx, &f, sizeof f, MSG_DONTWAIT) > 0) got[0] += f.can_id == 0x123;
    while (recv(tx, &f, sizeof f, MSG_DONTWAIT) > 0) got[1] += f.can_id == 0x123;
    put(tx, 0x100, got, 2);
    rest();
}""",
    "flood": r"""
int main(void)
{
    int can = can_open();
    uint8_t out[3] = {0, 0, 0};
    for (int i = 0; i < 200; i++) {
        int e = put(can, 0x200, "x", 1);
        if (!e) out[0]++;
        else if (e == ENOBUFS) out[1]++;
    }
    usleep(100000);
    out[2] = !put(can, 0x200, "x", 1);
    usleep(10000);
    put(can, 0x100, out, 3);
    rest();
}""",
    "abstime": r"""
int main(void)
{
    int can = can_open(), t = timerfd_create(atoi(getenv("CLOCK")), 0);
    struct itimerspec ts = {0};
    uint64_t expired;
    ts.it_value.tv_sec = atol(getenv("AT_S"));
    ts.it_value.tv_nsec = atol(getenv("AT_NS"));
    usleep(10000);
    timerfd_settime(t, TFD_TIMER_ABSTIME, &ts, NULL);
    if (read(t, &expired, sizeof expired) != sizeof expired) return 3;
    put(can, 0x100, "x", 1);
    rest();
}""",
    "sockets": r"""
int main(void)
{
    int can = can_open(), any = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    struct sockaddr_can all = {.can_family = AF_CAN}, from;
    socklen_t len = sizeof from;
    struct can_frame f;
    uint8_t out[5] = {0};
    bind(any, (struct sockaddr *)&all, sizeof all);
    usleep(20000);
    memset(&from, 0xAA, sizeof from);
    out[0] = recv(can, &f, sizeof f, MSG_DONTWAIT | MSG_PEEK) == sizeof f;
    out[1] = recvfrom(can, &f, sizeof f, MSG_DONTWAIT, (struct sockaddr *)&from, &len) == sizeof f;
    out[2] = (uint8_t)from.can_ifindex;
    out[3] = from.can_family == AF_CAN && len == sizeof from;
    out[4] = recv(any, &f, sizeof f, MSG_DONTWAIT) == sizeof f;
    put(can, 0x100, out, 5);
    rest();
}""",
    "stackaddr": r"""
int main(void)
{
    int can = can_open();
    volatile char local = 0;
    uint64_t at = (uint64_t)(uintptr_t)&local;
    usleep(10000);
    put(can, 0x100, &at, 8);
    rest();
}""",
    "badmessage": r"""
int main(void)
{
    static unsigned char msg[8192];
    struct { uint32_t type, nframes; uint64_t time_us; uint32_t extra, npoke; } head = {2, 0, 20000, 0, 0};
    int fd = atoi(getenv("XIL_FD")), bytes = sizeof head;
    const char *kind = getenv("KIND");
    can_open();
    if (!strcmp(kind, "extra")) head.extra = 4000, bytes += 4000;
    if (!strcmp(kind, "nframes")) head.nframes = 100000;
    if (!strcmp(kind, "bus")) head.nframes = 1, bytes += 16, msg[sizeof head] = 200;
    if (!strcmp(kind, "short")) bytes = 5;
    if (!strcmp(kind, "text")) head.type = 3, head.extra = 100000;
    memcpy(msg, &head, sizeof head);
    send(fd, msg, (size_t)bytes, 0);
    sleep(100);
    return 0;
}""",
    "extended": r"""
int main(void)
{
    int can = can_open();
    usleep(10000);
    put(can, 0x123 | CAN_EFF_FLAG, "12345678", 8);
    usleep(10000);
    put(can, 0x124 | CAN_RTR_FLAG, "12345678", 8);
    usleep(10000);
    put(can, 0x125, "12345678", 8);
    rest();
}""",
    "zombie": r"""
int main(void)
{
    char name[64];
    int fd;
    can_open();
    fd = open("/tmp/gone", O_CREAT | O_RDWR, 0600);
    unlink("/tmp/gone");
    snprintf(name, sizeof name, "/tmp/.xil-deleted-%d", fd);
    close(open(name, O_CREAT | O_WRONLY, 0600));
    rest();
}""",
    "ticker": r"""
int main(void)
{
    int can = can_open();
    uint8_t n = 0;
    for (;;) {
        usleep(10000);
        n++;
        put(can, 0x100 + atoi(getenv("STUB_ID")), &n, 1);
    }
}""",
}
FLAGS = {"fortify": ["-D_FORTIFY_SOURCE=2"], "static": ["-static"]}


@pytest.fixture(scope="module")
def build(tmp_path_factory):
    folder = tmp_path_factory.mktemp("review")

    def made(name: str, flags=()) -> Path:
        out = folder / (name + "".join(flags))
        if not out.exists():
            source = folder / f"{name}.c"
            source.write_text(HEAD + PROGRAMS[name], encoding="utf-8")
            subprocess.run(["gcc", "-O2", *FLAGS.get(name, []), *flags, "-o", str(out), str(source)], check=True,
                           capture_output=True)
        return out

    return made


def world(program: Path, ms: int = 100, names=("a",), options=None, **env):
    """Start the program on every named node, run, close; returns the items."""
    nodes = [node(program, name, index, **env) for index, name in enumerate(names)]
    engine = started(nodes, **(options or {}))
    try:
        return engine.advance(ms * 1000)
    finally:
        engine.close()


def data(items, can_id=0x100) -> bytes:
    found = frames(items, can_id)
    assert found, items
    return found[0].data


def refusal(match: str, program: Path, **env):
    from xil.engine.lockstep import LockstepError

    with pytest.raises(LockstepError, match=match):
        world(program, **env)


PROGRAMS["spellings"] = r"""
int main(void)
{
    int can = can_open();
    uint8_t out[3];
    char twice[128], dot[128], plain[2][128];
    const char *tag = getenv("TAG");
    snprintf(twice, sizeof twice, "//tmp/xil_review_%s_twice", tag);
    snprintf(dot, sizeof dot, "/./tmp/xil_review_%s_dot", tag);
    snprintf(plain[0], sizeof plain[0], "/tmp/xil_review_%s_twice", tag);
    snprintf(plain[1], sizeof plain[1], "/tmp/xil_review_%s_dot", tag);
    out[0] = open(twice, O_CREAT | O_WRONLY, 0600) >= 0;
    out[1] = open(dot, O_CREAT | O_WRONLY, 0600) >= 0;
    out[2] = access(plain[0], F_OK) == 0 && access(plain[1], F_OK) == 0;
    usleep(10000);
    put(can, 0x100, out, 3);
    rest();
}"""


def test_e5_other_spellings_of_tmp_stay_in_the_folder_of_the_node(build):
    tag = str(time.time_ns())  # a file left by an earlier run must not decide
    assert data(world(build("spellings"), TAG=tag)) == bytes([1, 1, 1])
    assert not [name for name in os.listdir("/tmp") if tag in name]


# E1, E2, E3, E14: crashes and false "node exited"

def test_e1_if_nametoindex_gives_the_index_of_the_bus(build):
    assert data(world(build("nametoindex"))) == bytes([1])


@pytest.mark.parametrize("index, sendto", [("21", False), ("200", False), ("21", True), ("-3", True)])
def test_e1_an_index_the_engine_did_not_give_is_refused(build, index, sendto):
    env = {"INDEX": index, **({"SENDTO": "1"} if sendto else {})}
    refusal(f"CAN interface index {index}", build("badindex"), **env)


def test_e2_a_signal_in_the_engines_python_ends_no_program(build):
    before = signal.signal(signal.SIGALRM, lambda *_: None)
    signal.setitimer(signal.ITIMER_REAL, 0.001, 0.001)
    try:
        got = world(build("ticker"), 3000, ("a", "b"))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
    assert not [item for item in got if isinstance(item, Event)]
    assert len(frames(got)) == 2 * 299


def test_e3_programs_outlive_the_thread_that_started_them(build):
    made = []
    thread = threading.Thread(target=lambda: made.append(started([node(build("ticker"), "a", 0)])))
    thread.start()
    thread.join()
    engine = made[0]
    got = engine.advance(100_000)
    kept = threading.Thread(target=lambda: made.append(engine.snapshot()))
    kept.start()
    kept.join()
    engine.restore(made[1])
    got += engine.advance(200_000)
    engine.close()
    assert not [item for item in got if isinstance(item, Event)] and len(frames(got)) == 19


@pytest.mark.parametrize("kind", ["extra", "nframes", "bus", "short", "text"])
def test_e14_a_damaged_message_ends_the_run_and_names_the_node(build, kind):
    refusal("a: bad message", build("badmessage"), KIND=kind)


# E6, E18: refused at start

@pytest.mark.parametrize("name", ["getpid", "writev"])
def test_e6_an_imported_symbol_that_is_not_served_is_refused_at_start(build, name):
    from xil.engine.lockstep import LockstepError

    with pytest.raises(LockstepError, match=f"a: refused symbol.*{name}"):
        started([node(build(name), "a")])


def test_e6_the_random_device_is_refused(build):
    refusal("refused call: open of /dev/urandom", build("urandom"))


def test_e6_file_times_do_not_come_from_the_host(build):
    got = data(world(build("mtime")))
    assert [int.from_bytes(got[i:i + 4], "little") for i in (0, 4)] == [1_700_000_000] * 2


def test_e18_a_static_program_is_refused_at_start(build):
    from xil.engine.lockstep import LockstepError

    with pytest.raises(LockstepError, match="a: .*static"):
        started([node(build("ticker", ["-static"]), "a")], stall_s=1)


# E4, E5, E7, E8, E10 to E13

def test_e4_a_fortified_program_is_served(build):
    got = data(world(build("fortify")))
    assert got == bytes([1, 1, 1])


def test_e5_files_and_listings_stay_in_the_folder_of_the_node(build):
    before = set(os.listdir("/tmp"))
    got = data(world(build("files")))
    assert got == bytes([1, 1, 2])
    assert not [name for name in set(os.listdir("/tmp")) - before if name.startswith("xil_review")]


def test_e7_a_loop_of_empty_receives_and_clock_reads_moves_time(build):
    got = frames(world(build("polling"), 200, options={"stall_s": 3}), 0x100)
    assert got and 50_000 <= got[0].t_us < 60_000


def test_e8_another_socket_of_the_sender_receives_the_frame(build):
    assert data(world(build("loopback"))) == bytes([1, 0])


def test_e10_a_full_send_queue_gives_enobufs_and_loses_nothing(build):
    got = world(build("flood"), 300)
    assert data(got) == bytes([64, 136, 1])
    assert len(frames(got, 0x200)) == 65


def test_e10_a_lost_frame_is_an_event(build):
    engine = started([node(build("ticker"), "a", 0)])
    for _ in range(4100):
        engine.send("can0", 0x300, b"")
    got = engine.advance(2000)
    engine.close()
    lost = [item for item in got if isinstance(item, Event)]
    assert len(lost) == 4 and dict(lost[0].data) == {"state": "lost", "bus": "can0", "id": 0x300}
    assert lost[0].kind == "log" and lost[0].source == "test"


@pytest.mark.parametrize("clock, at_s, at_ns", [(1, 0, 1), (1, 999, 0), (0, 1_700_000_000, 50_000_000), (0, 0, 1),
                                               (1, 1000, 50_000_000)])
def test_e11_a_timer_at_an_absolute_time_fires(build, clock, at_s, at_ns):
    got = frames(world(build("abstime"), 200, CLOCK=str(clock), AT_S=str(at_s), AT_NS=str(at_ns)), 0x100)
    due = 50_000 if at_ns == 50_000_000 else 10_000
    assert got and due <= got[0].t_us < due + 1000


def test_e12_peek_sender_address_and_binding_to_all_interfaces(build):
    engine = started([node(build("sockets"), "a", 0)])
    engine.advance(5000)
    engine.send("can0", 0x200, b"q")
    got = engine.advance(100_000)
    engine.close()
    assert data(got) == bytes([1, 1, 1, 1, 1])


def test_e13_stack_addresses_do_not_depend_on_the_temporary_folder(build, tmp_path, monkeypatch):
    program = build("stackaddr")
    short = data(world(program))
    long = tmp_path / ("d" * 97)
    long.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(long))
    assert data(world(program)) == short


# E15, E17

def test_e15_extended_and_remote_frames_are_marked_and_timed(build):
    got = frames(world(build("extended")))
    assert [(f.id, len(f.data), f.t_us - (i + 1) * 10_000) for i, f in enumerate(got)] == [
        (0x80000123, 8, 262), (0x40000124, 0, 94), (0x125, 8, 222)]


def test_e17_a_copy_that_dies_after_the_clone_leaves_no_zombie(build):
    from xil.engine.lockstep import LockstepError

    before = set(_children(os.getpid()))
    engine = started([node(build("zombie"), "a", 0)], stall_s=3)
    engine.advance(10_000)
    for _ in range(3):
        with pytest.raises(LockstepError, match="cannot be copied"):
            engine.snapshot()
    assert len(set(_children(os.getpid())) - before) == 1
    engine.close()
    assert set(_children(os.getpid())) == before


# E9: seeded start offsets and wake-up jitter

def jittered(program: Path, seed: int, **options):
    from xil.engine.lockstep import LockstepEngine

    engine = LockstepEngine(**options)
    engine.start([node(program, "a", 0), node(program, "b", 1)], [], seed)
    return engine


def rows(items):
    return [(f.t_us, f.id, f.data) for f in frames(items)]


def test_e9_offsets_and_jitter_are_off_by_default_seeded_and_bounded(build):
    program = build("ticker")

    def run(seed, **options):
        engine = jittered(program, seed, **options)
        got = rows(engine.advance(300_000))
        engine.close()
        return got

    plain = run(1)
    assert plain == run(2) == run(2, start_offset_us=0, wake_jitter_us=0)
    noisy = run(1, start_offset_us=5000, wake_jitter_us=300)
    assert noisy == run(1, start_offset_us=5000, wake_jitter_us=300) != plain
    assert noisy != run(2, start_offset_us=5000, wake_jitter_us=300)
    assert noisy == run(2, start_offset_us=5000, wake_jitter_us=300, jitter_seed=1)
    for ident in (0x100, 0x101):
        times = [t for t, can_id, _ in noisy if can_id == ident]
        assert 10_000 <= times[0] <= 10_000 + 5000 + 300 + 300
        gaps = [b - a for a, b in zip(times, times[1:])]
        assert all(9700 <= gap <= 10_700 for gap in gaps) and len(set(gaps)) > 3


def test_e9_a_branch_keeps_the_jitter_sequence(build):
    engine = jittered(build("ticker"), 7, start_offset_us=2000, wake_jitter_us=300)
    engine.advance(50_000)
    kept = engine.snapshot()
    straight = rows(engine.advance(200_000))
    engine.restore(kept)
    again = rows(engine.advance(200_000))
    engine.close()
    assert straight == again and straight


@pytest.mark.parametrize("option", [{"start_offset_us": -1}, {"wake_jitter_us": 2_000_000}])
def test_e9_an_offset_or_jitter_out_of_bounds_is_refused(option):
    from xil.engine.lockstep import LockstepEngine

    with pytest.raises(ValueError, match=next(iter(option))):
        LockstepEngine(**option)
