# SPDX-License-Identifier: Apache-2.0
"""Own frames as Linux SocketCAN returns them (CAN_RAW_RECV_OWN_MSGS, CAN_RAW_LOOPBACK, msg_flags), and the reset cause."""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

from xil.contract import Binding, NodeSpec, Stimulus

from .test_lockstep import frames, run, started

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("gcc"),
                                reason="the lockstep engine needs Linux and gcc")

# Sends 0x100 every 10 ms on socket a, then reports each received frame of a and b as 0x600+socket [id low, flags, reset].
STUB = r"""
#include <linux/can.h>
#include <linux/can/raw.h>
#include <net/if.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/timerfd.h>
#include <time.h>
#include <unistd.h>

static int can_open(void)
{
    int fd = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    struct sockaddr_can addr = {.can_family = AF_CAN, .can_ifindex = (int)if_nametoindex("vcan0")};
    bind(fd, (struct sockaddr *)&addr, sizeof addr);
    return fd;
}

static void put(int fd, uint32_t id, const uint8_t *data, int len)
{
    struct can_frame f = {.can_id = id, .can_dlc = len};
    memcpy(f.data, data, len);
    if (write(fd, &f, sizeof f) != sizeof f) exit(10);
}

int main(void)
{
    int a = can_open(), b = can_open(), report = can_open(), off = 0, on = 1;
    int own = getenv("STUB_OWN") != NULL, loop = getenv("STUB_NOLOOP") == NULL;
    const char *cause = getenv("STUB_CAUSE");
    struct itimerspec ts = {.it_value = {0, 10000000}, .it_interval = {0, 10000000}};
    int t = timerfd_create(CLOCK_MONOTONIC, 0);
    uint64_t expired;
    if (own && setsockopt(a, SOL_CAN_RAW, CAN_RAW_RECV_OWN_MSGS, &on, sizeof on)) exit(11);
    if (getenv("STUB_SLEEPY")) { /* reads its socket only once, late: how many frames came, how many were lost */
        uint32_t lost = 0, got = 0;
        struct timespec nap = {1, 0};
        char control[CMSG_SPACE(sizeof lost)];
        struct can_frame f;
        struct iovec io = {&f, sizeof f};
        if (setsockopt(a, SOL_SOCKET, SO_RXQ_OVFL, &on, sizeof on)) exit(14);
        for (int round = 0; round < 2; round++) {
            uint16_t told[2];
            nanosleep(&nap, NULL);
            for (;;) {
                struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = control,
                                     .msg_controllen = sizeof control};
                if (recvmsg(a, &msg, MSG_DONTWAIT) != sizeof f) break;
                got++;
                if (CMSG_FIRSTHDR(&msg)) memcpy(&lost, CMSG_DATA(CMSG_FIRSTHDR(&msg)), sizeof lost);
            }
            told[0] = (uint16_t)got;
            told[1] = (uint16_t)lost;
            put(report, 0x602, (uint8_t *)told, sizeof told);
        }
    }
    if (!loop && setsockopt(a, SOL_CAN_RAW, CAN_RAW_LOOPBACK, &off, sizeof off)) exit(12);
    timerfd_settime(t, 0, &ts, NULL);
    for (;;) {
        if (read(t, &expired, sizeof expired) != sizeof expired) exit(13);
        for (int which = 0; which < 2; which++) {
            struct can_frame f;
            struct iovec io = {&f, sizeof f};
            struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1};
            while (recvmsg(which ? b : a, &msg, MSG_DONTWAIT) == sizeof f) {
                uint8_t data[3] = {(uint8_t)f.can_id,
                                   (uint8_t)(!!(msg.msg_flags & MSG_CONFIRM) | 2 * !!(msg.msg_flags & MSG_DONTROUTE)), 0};
                if (f.can_id >= 0x600) continue;
                data[2] = cause ? (uint8_t)cause[0] : 0;
                put(report, 0x600 + which, data, 3);
            }
        }
        {
            uint8_t data[1] = {cause ? (uint8_t)cause[0] : 0};
            put(a, 0x100, data, 1);
        }
    }
}
"""


@pytest.fixture(scope="module")
def stub(tmp_path_factory):
    folder = tmp_path_factory.mktemp("confirm")
    (folder / "stub.c").write_text(STUB, encoding="utf-8")
    subprocess.run(["gcc", "-O2", "-o", str(folder / "stub"), str(folder / "stub.c")], check=True)
    return folder / "stub"


def node(stub, name="a", restart_env=None, **env):
    options = {"program": str(stub), "env": env}
    if restart_env:
        options["restart_env"] = restart_env
    return NodeSpec(name, Binding.SOFTWARE, {"vcan0": "can0"}, options)


def reports(items, socket):
    return [(f.data[0], f.data[1]) for f in frames(items, 0x600 + socket)]


def test_without_the_option_the_sender_gets_nothing_and_its_other_socket_a_local_frame(stub):
    engine = started([node(stub)])
    got = run(engine, 45)
    engine.close()
    assert reports(got, 0) == [] and set(reports(got, 1)) == {(0, 2)}


def test_own_frames_come_back_confirmed_after_they_left_the_bus(stub):
    engine = started([node(stub, STUB_OWN="1")])
    got = run(engine, 45)
    engine.close()
    assert set(reports(got, 0)) == {(0, 3)} and set(reports(got, 1)) == {(0, 2)}


def test_a_full_socket_tells_with_the_next_frame_how_many_it_lost(stub):
    engine = started([node(stub, STUB_SLEEPY="1")])
    engine.apply(Stimulus("bus.inject", {"id": 0x321, "data": "01", "period_ms": 1}, 0))
    got = run(engine, 2050)
    engine.close()
    first, second = (tuple(int.from_bytes(f.data[i:i + 2], "little") for i in (0, 2)) for f in frames(got, 0x602))
    assert first == (999, 0) or first == (1000, 0)
    assert second[1] == 0

    engine = started([node(stub, STUB_SLEEPY="1")])
    engine.apply(Stimulus("bus.flood", {"id": 0x7FF}, 0))
    got = run(engine, 2050)
    engine.close()
    first, second = (tuple(int.from_bytes(f.data[i:i + 2], "little") for i in (0, 2)) for f in frames(got, 0x602))
    assert first == (1024, 0)  # the loss came after the last frame that waited: nothing tells it yet
    assert second[0] == 2048 and second[1] > 1000


def test_without_loopback_no_socket_of_the_node_gets_the_frame(stub):
    engine = started([node(stub, "a", STUB_OWN="1", STUB_NOLOOP="1"), node(stub, "b")])
    got = run(engine, 45)
    engine.close()
    assert not [f for f in frames(got, 0x600) + frames(got, 0x601) if f.src == "a" and f.data[1]]
    assert any(f.src == "b" for f in frames(got, 0x601)), "the other node still receives it"


def confirmations(items):
    return [f for f in frames(items, 0x600) if f.src == "a" and f.data[0] == 0]


def test_a_frame_that_waits_is_not_confirmed_before_it_left(stub):
    engine = started([node(stub, "a", STUB_OWN="1")])
    engine.apply(Stimulus("bus.delay", {"id": 0x100, "ms": 30}, 40))
    waiting = run(engine, 40)
    later = run(engine, 65)
    engine.close()
    assert not confirmations(waiting) and confirmations(later)


def test_a_dropped_frame_is_confirmed_only_to_its_sender(stub):
    engine = started([node(stub, "a", STUB_OWN="1"), node(stub, "b")])
    run(engine, 25)
    engine.apply(Stimulus("bus.drop", {"id": 0x100}, 80))
    run(engine, 45)
    dropped = run(engine, 80)
    engine.close()
    assert not [f for f in frames(dropped, 0x100) if f.src == "a"]
    assert confirmations(dropped), "the controller of the sender saw its frame leave"
    assert not [f for f in frames(dropped, 0x600) if f.src == "b" and f.data[0] == 0 and f.data[1] == 0]


@pytest.mark.parametrize("args, expected", [({}, 0), ({"reset": "watchdog"}, ord("w"))])
def test_a_restart_is_a_power_cycle_unless_a_reset_cause_is_named(stub, args, expected):
    engine = started([node(stub, restart_env={"watchdog": {"STUB_CAUSE": "watchdog"}})])
    run(engine, 25)
    engine.apply(Stimulus("node.restart", {"node": "a", **args}))
    after = run(engine, 60)
    engine.apply(Stimulus("node.restart", {"node": "a"}))
    again = run(engine, 90)
    engine.close()
    assert frames(after, 0x100)[-1].data[0] == expected
    assert frames(again, 0x100)[-1].data[0] == 0


def test_an_unknown_reset_cause_is_named(stub):
    engine = started([node(stub)])
    with pytest.raises(ValueError, match="brownout"):
        engine.apply(Stimulus("node.restart", {"node": "a", "reset": "brownout"}))
    engine.close()
