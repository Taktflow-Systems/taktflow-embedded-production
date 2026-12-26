# SPDX-License-Identifier: Apache-2.0
"""The lockstep engine: served calls on a small test program, then the seven ECU programs in simulated time."""

import hashlib
import json
import multiprocessing
import os
import shutil
import struct
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

from xil.contract import Binding, Engine, Event, Frame, NodeSpec, Probe, Stimulus

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("gcc"),
                                reason="the lockstep engine needs Linux and gcc")

REPO = Path(__file__).resolve().parents[2]
ECUS = ("cvc", "fzc", "rzc", "sc", "bcm", "icu", "tcu")
PEDAL_PORT = 9100

# Every 10 ms: frame 0x100+id [ticks, boots, knob, datagram, ms low, ms high, frames received, table[1]].
STUB = r"""
#include <fcntl.h>
#include <linux/can.h>
#include <net/if.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/timerfd.h>
#include <time.h>
#include <unistd.h>

static volatile uint8_t knob;
static volatile uint16_t table[4] = {1, 2, 3, 4};
const volatile uint8_t fixed = 3;

static int can_open(const char *name)
{
    int fd = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    struct ifreq ifr = {0};
    struct sockaddr_can addr = {0};
    strncpy(ifr.ifr_name, name, IFNAMSIZ - 1);
    if (ioctl(fd, SIOCGIFINDEX, &ifr) < 0) exit(9);
    addr.can_family = AF_CAN;
    addr.can_ifindex = ifr.ifr_ifindex;
    bind(fd, (struct sockaddr *)&addr, sizeof addr);
    return fd;
}

static void put(int fd, uint32_t id, const uint8_t *data, int len)
{
    struct can_frame f = {.can_id = id, .can_dlc = len};
    memcpy(f.data, data, len);
    if (write(fd, &f, sizeof f) != sizeof f) exit(10);
}

static void tick(void)
{
    struct itimerspec ts = {0};
    uint64_t expired;
    int t = timerfd_create(CLOCK_MONOTONIC, 0);
    ts.it_value.tv_nsec = 10000000;
    timerfd_settime(t, 0, &ts, NULL);
    if (read(t, &expired, sizeof expired) != sizeof expired) exit(11);
    close(t);
}

static uint8_t boots(void)
{
    uint8_t n = 0;
    int fd = open("/tmp/nvm_block_1.bin", O_RDONLY);
    if (fd >= 0) {
        if (read(fd, &n, 1) != 1) exit(12);
        close(fd);
    }
    n++;
    fd = open("/tmp/nvm_block_1.bin", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0 || write(fd, &n, 1) != 1) exit(13);
    close(fd);
    return n;
}

static void *nothing(void *p) { return p; }

static void forbidden(const char *what)
{
    pthread_t thread;
    if (!strcmp(what, "poll")) poll(NULL, 0, 1);
    if (!strcmp(what, "time")) time(NULL);
    if (!strcmp(what, "fork")) fork();
    if (!strcmp(what, "pthread_create")) pthread_create(&thread, NULL, nothing, NULL);
    if (!strcmp(what, "exit")) exit(7);
    if (!strcmp(what, "spin")) for (;;) {}
}

int main(void)
{
    const char *iface = getenv("CAN_INTERFACE"), *port = getenv("STUB_UDP"), *call = getenv("STUB_CALL");
    uint32_t who = atoi(getenv("STUB_ID"));
    int can = can_open(iface ? iface : "vcan0"), udp = -1;
    uint8_t data[8] = {0}, received = 0, pedal = 0;
    if (port) {
        struct sockaddr_in addr = {.sin_family = AF_INET, .sin_port = htons(atoi(port))};
        udp = socket(AF_INET, SOCK_DGRAM | SOCK_NONBLOCK, 0);
        bind(udp, (struct sockaddr *)&addr, sizeof addr);
    }
    data[1] = boots();
    for (uint8_t n = 1;; n++) {
        struct can_frame f;
        struct timespec now;
        uint32_t ms;
        tick();
        if (n == 3 && call) forbidden(call);
        while (udp >= 0 && recv(udp, &pedal, 1, MSG_DONTWAIT) == 1) {}
        while (recvfrom(can, &f, sizeof f, MSG_DONTWAIT, NULL, NULL) > 0) {
            received++;
            if (f.can_id == 0x200) put(can, 0x201 + who, f.data, f.can_dlc);
        }
        clock_gettime(CLOCK_MONOTONIC, &now);
        ms = (uint32_t)((now.tv_sec - 1000) * 1000 + now.tv_nsec / 1000000);
        data[0] = n;
        data[2] = knob;
        data[3] = pedal;
        data[4] = ms & 0xFF;
        data[5] = (ms >> 8) & 0xFF;
        data[6] = received;
        data[7] = (uint8_t)table[1];
        put(can, 0x100 + who, data, 8);
    }
}
"""


def compile_stub(folder: Path) -> Path:
    (folder / "stub.c").write_text(STUB, encoding="utf-8")
    subprocess.run(["gcc", "-O2", "-pthread", "-o", str(folder / "stub"), str(folder / "stub.c")], check=True)
    return folder / "stub"


@pytest.fixture(scope="module")
def stub(tmp_path_factory) -> Path:
    return compile_stub(tmp_path_factory.mktemp("stub"))


def node(stub: Path, name: str = "a", ident: int = 0, udp=(), **env) -> NodeSpec:
    env = {"STUB_ID": str(ident), **({"STUB_UDP": str(udp[0])} if udp else {}), **env}
    return NodeSpec(name, Binding.SOFTWARE, {"vcan0": "can0"}, {"program": str(stub), "env": env, "udp": list(udp)})


def started(nodes, probes=(), **options):
    from xil.engine.lockstep import LockstepEngine

    engine = LockstepEngine(**options)
    engine.start(nodes, list(probes), 1)
    return engine


def frames(items, can_id=None):
    return [item for item in items if isinstance(item, Frame) and (can_id is None or item.id == can_id)]


def run(engine, ms: int):
    return engine.advance(ms * 1000)


# ---- served calls, on the test program ----

def test_frames_have_sender_time_and_arbitration_order(stub):
    engine = started([node(stub, "b", 1), node(stub, "a", 0)])
    assert isinstance(engine, Engine) and "clock.virtual" in engine.capabilities
    got = run(engine, 25)
    engine.close()
    assert [(f.t_us, f.bus, f.id, f.src) for f in got] == [
        (10222, "can0", 0x100, "a"), (10444, "can0", 0x101, "b"),
        (20222, "can0", 0x100, "a"), (20444, "can0", 0x101, "b")]
    assert got[0].data == bytes([1, 1, 0, 0, 10, 0, 0, 2])


def test_a_frame_of_the_test_takes_bus_time_and_one_sent_to_a_node_does_not(stub):
    engine = started([node(stub, "a", 0), node(stub, "b", 1)])
    run(engine, 5)
    engine.send("can0", 0x200, b"\x01\x02")
    on_bus = run(engine, 15)
    engine.send("can0", 0x200, b"\x03", to=["b"])
    direct = run(engine, 25)
    engine.close()
    assert [(f.t_us, f.src, f.data) for f in frames(on_bus, 0x200)] == [(5126, "test", b"\x01\x02")]
    assert [f.data for f in frames(on_bus, 0x201)] == [b"\x01\x02"]
    assert not frames(direct, 0x200) and not frames(direct, 0x201)
    assert [f.data for f in frames(direct, 0x202)] == [b"\x03"]


def test_a_datagram_reaches_its_node_in_simulated_time(stub):
    engine = started([node(stub, "a", 0, udp=[9000])])
    run(engine, 15)
    engine.datagram("a", 9000, b"\x55")
    got = frames(run(engine, 35), 0x100)
    with pytest.raises(ValueError, match="9001"):
        engine.datagram("a", 9001, b"\x00")
    engine.close()
    assert [f.data[3] for f in got] == [0x55, 0x55]


def test_every_run_and_every_node_has_its_own_files(stub):
    shared = Path("/tmp/nvm_block_1.bin")
    before = shared.stat().st_mtime_ns if shared.exists() else None
    for _ in range(2):
        engine = started([node(stub, "a", 0), node(stub, "b", 1)])
        got = frames(run(engine, 15))
        engine.close()
        assert [f.data[1] for f in got] == [1, 1]
    assert (shared.stat().st_mtime_ns if shared.exists() else None) == before


@pytest.mark.parametrize("call", ["poll", "time", "fork", "pthread_create"])
def test_a_call_that_is_not_served_ends_the_run_and_is_named(stub, call):
    from xil.engine.lockstep import LockstepError

    engine = started([node(stub, "a", STUB_CALL=call)])
    with pytest.raises(LockstepError, match=f"a: refused call: {call}"):
        run(engine, 100)
    engine.close()


def test_an_interface_without_a_bus_is_named(stub):
    from xil.engine.lockstep import LockstepError

    with pytest.raises(LockstepError, match='"can7", which the manifest gives no bus'):
        started([node(stub, CAN_INTERFACE="can7")])


def test_a_program_that_hangs_is_reported(stub):
    from xil.engine.lockstep import LockstepError

    engine = started([node(stub, STUB_CALL="spin")], stall_s=0.5)
    with pytest.raises(LockstepError, match="a: no answer"):
        run(engine, 100)
    engine.close()


def test_a_program_that_ends_gives_a_node_event(stub):
    engine = started([node(stub, STUB_CALL="exit"), node(stub, "b", 1)])
    got = run(engine, 60)
    engine.close()
    events = [item for item in got if isinstance(item, Event)]
    assert [(e.t_us, e.kind, e.source, dict(e.data)) for e in events] == [
        (30000, "node", "a", {"state": "exited", "code": 7})]
    assert len(frames(got, 0x101)) == 5 and len(frames(got, 0x100)) == 2
    assert [item.t_us for item in got] == sorted(item.t_us for item in got)


@pytest.mark.parametrize("change, pattern", [
    ({"program": "nowhere"}, "nowhere"),
    ({"programm": "x"}, r"unknown option\(s\) \['programm'\]"),
])
def test_a_wrong_node_option_is_named(stub, change, pattern):
    spec = NodeSpec("a", Binding.SOFTWARE, {"vcan0": "can0"}, change)
    with pytest.raises(ValueError, match=pattern):
        started([spec])


def test_an_unknown_engine_option_is_refused():
    from xil.engine.lockstep import LockstepEngine

    with pytest.raises(TypeError, match="speed"):
        LockstepEngine(speed=2)


def _children(pid: int) -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1]) == pid:
                found.append(int(entry.name))
        except (OSError, IndexError):
            continue
    return found


def test_close_leaves_no_process_and_no_folder(stub):
    engine = started([node(stub, "a", 0), node(stub, "b", 1)])
    run(engine, 15)
    folder = engine.folder_of_run
    assert len(_children(os.getpid())) >= 2 and folder.is_dir()
    engine.close()
    engine.close()
    assert not folder.exists()
    assert not [pid for pid in _children(os.getpid()) if _program_of(pid) == str(stub)]


def _program_of(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return ""


def test_a_python_that_dies_takes_its_programs_with_it(stub):
    code = (f"import os, sys\nsys.path.insert(0, {str(REPO)!r})\n"
            "from pathlib import Path\nfrom xil.tests.test_lockstep import node, started\n"
            f"engine = started([node(Path({str(stub)!r}))])\n"
            "print(engine.pids['a'], flush=True)\nos._exit(0)\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, check=True)
    pid, deadline = int(out.stdout.split()[0]), time.monotonic() + 5
    while _program_of(pid) == str(stub):
        assert time.monotonic() < deadline, "the program outlived Python"


# ---- the seven ECU programs ----

def ecu_folder() -> Path | None:
    named = os.environ.get("XIL_ECUS")
    if named:
        return Path(named)
    built = REPO / "build" / "xil"
    return built if all((built / e / f"{e}_posix").is_file() for e in ECUS) else None


def ecu_nodes() -> list[NodeSpec]:
    nodes = []
    for name in ECUS:
        options = {"program": "{ecus}/" + name}
        if name == "cvc":
            options.update(env={"SPI_PEDAL_UDP_PORT": str(PEDAL_PORT)}, udp=[PEDAL_PORT])
        nodes.append(NodeSpec(name, Binding.SOFTWARE, {"vcan0": "can0"}, options))
    return nodes


class Brake:
    """A brake servo that follows Brake_Command by 2 % every 10 ms. One that stands still is a fault, and since SD-41
    the CVC asks for the brake in INIT, so a vehicle without a brake never reaches RUN."""

    def __init__(self):
        self.asked = self.pct = 0

    def follow(self, items) -> int:
        """Position as the FZC reads it, 0 to 1000."""
        for frame in items:
            if isinstance(frame, Frame) and frame.id == 0x103:
                self.asked = frame.data[2]
        self.pct += max(-2, min(2, self.asked - self.pct))
        return self.pct * 10


def drive(engine, seconds: float, start_ms: int = 0, brake=None) -> list:
    """Advance with the two sensor frames a standing vehicle needs, every 10 ms. A lidar that never moves is a fault."""
    got, brake = [], brake or Brake()
    for ms in range(start_ms + 10, start_ms + int(seconds * 1000) + 1, 10):
        new = engine.advance(ms * 1000)
        got += new
        engine.send("can0", 0x600, struct.pack("<HH2xH", 8191, brake.follow(new), 1000 + ms // 10 % 2 * 3))
        engine.send("can0", 0x601, struct.pack("<4H", 0, 250, 12600, 0))
    return got


def trace_hash(items) -> str:
    digest = hashlib.sha256()
    for f in frames(items):
        digest.update(struct.pack("<QI", f.t_us, f.id) + f.src.encode() + b"\0" + f.data)
    for e in items:
        if isinstance(e, Event):
            digest.update(json.dumps([e.t_us, e.source, dict(e.data)]).encode())
    return digest.hexdigest()


def ecu_world(seconds: float, probes=()):
    if ecu_folder() is None:
        pytest.skip("no ECU programs: set XIL_ECUS or build them with 'make -C xil/engine/lockstep ecus'")
    engine = started(ecu_nodes(), probes, ecus=ecu_folder())
    return engine, drive(engine, seconds)


def one_run(seconds: float):
    engine = started(ecu_nodes(), ecus=ecu_folder())
    items = drive(engine, seconds)
    engine.close()
    return trace_hash(items), engine.cpu, len(frames(items))


def test_all_seven_ecus_run_and_the_vehicle_reaches_run():
    engine, items = ecu_world(10, [Probe("cvc", "current_state")])
    state = engine.probe("cvc.current_state")
    engine.close()
    assert not [item for item in items if isinstance(item, Event)]
    assert {f.src for f in frames(items)} >= {"cvc", "fzc", "rzc", "sc", "bcm", "icu", "tcu", "test"}
    assert state == (1.0,)


def test_a_brake_that_does_not_move_keeps_the_vehicle_in_init():
    """SD-41 and SD-14: INIT asks for the brake, so a dead one is found before the vehicle can drive."""
    if ecu_folder() is None:
        pytest.skip("no ECU programs")

    class Dead(Brake):
        def follow(self, items) -> int:
            return 0

    engine = started(ecu_nodes(), [Probe("cvc", "current_state")], ecus=ecu_folder())
    drive(engine, 10, brake=Dead())
    state = engine.probe("cvc.current_state")
    engine.close()
    assert state == (0.0,)


def test_twenty_parallel_runs_have_one_hash():
    if ecu_folder() is None:
        pytest.skip("no ECU programs")
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(20, mp_context=context) as pool:
        results = list(pool.map(one_run, [10] * 20))
    assert len({digest for digest, _, _ in results}) == 1
    assert len({cpu for _, cpu, _ in results}) >= 2
    assert results[0][2] > 5000


def test_one_world_is_at_least_five_times_real_time():
    if ecu_folder() is None:
        pytest.skip("no ECU programs")
    engine = started(ecu_nodes(), ecus=ecu_folder())
    began = time.perf_counter()
    items = drive(engine, 20)
    wall = time.perf_counter() - began
    engine.close()
    print(f"\n20 s simulated in {wall:.2f} s = {20 / wall:.1f} times real time, {len(frames(items))} frames")
    assert 20 / wall >= 5


def test_fault_memory_of_one_run_is_invisible_to_the_next():
    """A run that loses the FZC heartbeat stores a fault; the next run of the same world must still start clean."""
    if ecu_folder() is None:
        pytest.skip("no ECU programs")
    hashes, stored = [], []
    for _ in range(2):
        engine = started(ecu_nodes(), ecus=ecu_folder())
        items = run(engine, 6000)
        engine.apply(Stimulus("bus.drop", {"id": 0x011}))
        hashes.append(trace_hash(items + run(engine, 9000)))
        stored.append(sorted(str(p.relative_to(engine.folder_of_run)) for p in engine.folder_of_run.rglob("nvm_*")))
        engine.close()
    assert stored[0] and stored[0] == stored[1]
    assert hashes[0] == hashes[1]
