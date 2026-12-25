# Review: lockstep and replay engines (XP-70, engine part)

Independent review, 2026-12-25. Reviewed: `xil/engine/lockstep/*`, `xil/engine/replay/__init__.py`, start commit
5c330a35. The lockstep sources did not change during the review; `xil/world.py` and other files did.

## Verdict

**Fit for the seven ECU programs as they are now. Not yet fit as an engine for "unmodified Linux programs" in general.
XP-10 and XP-13 should not be closed before E1 is fixed.**

- Reproducibility of the seven ECUs holds: 20 parallel runs of start-and-idle gave one trace hash.
- One ordinary SocketCAN idiom (`if_nametoindex`) crashes the host Python process (E1).
- Several unserved calls do not end the run as the README says. They fail silently or reach the host (E5, E6).
- Two host events (a Unix signal, the end of the starting thread) produce false "node exited" results (E2, E3).
- Lockstep cannot show a behaviour that real time shows: RUN and DEGRADED alternating (E9).

"Tried" means a test program or harness reproduced it. "Read" means code reading only.

## Findings

| Id | Severity | Where | Concrete failure | Proposed fix | Basis | Answer |
|---|---|---|---|---|---|---|
| E1 | blocker | shim.c:476 and 598, kernel.c:273 | `bind` takes any `can_ifindex`. `if_nametoindex("vcan0")` is not served and returns the host's index (21 here). The bus number 20 indexes `last[8][2048]`. Two of three runs ended with a segmentation fault of the engine's Python; the third went on with damaged kernel memory. Index 200 also crashed; UBSan reports the index. | Refuse a `bind` or `sendto` index that `bus_of` did not give out. Serve `if_nametoindex`. In `submit`, reject `frame.bus >= nbus`. | tried | Fixed. `if_nametoindex` is served; `bind` and `sendto` refuse an index the engine did not give out; the kernel rejects a frame for a bus it does not have. |
| E2 | major | kernel.c:197-202 | Any `recv` error other than EAGAIN counts as "program ended". A signal in the Python process interrupts `recv` (EINTR, not restarted with a receive timeout). With a 2 ms SIGALRM handler, after 8 signals node a was reported `exited, code 0`. A Ctrl-C during a campaign run can give a false `node_alive` failure. | Retry `recv` and `send` on EINTR. Treat only a 0 byte read and ECONNRESET as the end. | tried (signal); campaign not tried | Fixed. The kernel asks again after EINTR, within `stall_s`; only an empty read or ECONNRESET ends a node. Tried later: a campaign with 4 workers on `sil.yaml`, SIGINT to its process group after 40 s, stopped cleanly after 20 runs without an engine finding. |
| E3 | major | shim.c:121 and 206 | `PR_SET_PDEATHSIG` follows the thread that started the child, not the process. `start` in a thread that then ends: the program is a zombie at once and `advance` reports `exited, code -9`. Kept and restored worlds have the same tie. | Drop PDEATHSIG and rely on the closed connection (the shim already exits on EOF), or start all programs from one long-lived thread. | tried | Fixed. Every program starts from one thread that lives as long as the process; `PR_SET_PDEATHSIG` stays. |
| E4 | major | shim.c:517-527, 570 (no `__read_chk`) | A program built with `_FORTIFY_SOURCE` (Ubuntu's default at -O2) calls `__read_chk`, `__recv_chk`, `__recvfrom_chk` when the length is not a constant. These are not interposed. `recv` and `read` on a served socket return -1 EBADF, with no refusal. The current seven programs do not import them. | Define the three `_chk` entry points, and `__openat_2`, `__openat64_2`. | tried | Fixed. `__read_chk`, `__recv_chk`, `__recvfrom_chk`, `__openat_2`, `__openat64_2` are served; `__ppoll_chk` is refused. |
| E5 | major | shim.c:604-700 | Only some file calls are moved to the node's folder. `openat64` and `mkstemp` created files in the host's `/tmp`; `opendir("/tmp")` listed 186 host entries. `openat64` is what large-file builds use. Also read: no `rmdir`, `unlinkat`, `renameat`, `fstatat`, `statx`, `truncate`, `freopen`, `shm_open`, `mq_open`. Nodes can see each other and earlier runs. | A private mount namespace (as `realtime/launch.py` does), or add the calls and refuse the rest. | tried (three calls) | Fixed for the file calls in the README; any other file call of the program is refused at start. `//tmp` and `/./tmp` are moved too. Relative paths, `..` and symbolic links are documented. |
| E6 | major | refuse.c (list), shim.c:476 | Calls in neither list are not refused although the README says unsupported use ends the run. `writev` and `dup` on a served socket return -1; `getpid` and `signal` reach the host; a file's `mtime` is host time (1798188826, simulated real time is near 1700000000). Read: `getrandom`, `/dev/urandom`, `/proc`, `sem_clockwait`, `pthread_cond_clockwait` (C++ `condition_variable`), `__ppoll_chk`. | Check the program's undefined symbols at `start` against an allow list and refuse the unknown ones by name. | tried (writev, dup, getpid, mtime) | Fixed for the program's own imports: an unknown C library symbol is refused at start by name. `/dev/urandom`, `/proc` and host file times are handled. Calls inside other libraries: documented. |
| E7 | major | shim.c:342, 349, 296 | Every call on a served descriptor resets the clock-read counter. A loop of `recv(MSG_DONTWAIT)` plus `clock_gettime` without a sleep (a common main loop) never moves time. It ends after `stall_s` as "the program hangs". On Linux it finishes in 5 ms. | Count polls (empty receives and clock reads) together and yield after N; reset only when data moved or the program slept. | tried | Fixed. Clock reads and empty receives are counted together; data, a sent frame or a sleep starts again. |
| E8 | major | kernel.c:367 | A frame is never given to another socket of the sending program. Linux does give it (local loopback). A program with one socket to send and one to receive or log sees nothing of its own traffic. | Deliver to the sender node too and let the shim drop it for the sending socket only. | tried | Fixed. The other sockets of the sender receive the frame. |
| E9 | major (model limit) | kernel.c (no run time), README "Time and bus" | All programs start at the same instant, computation takes no time and no wake-up is late. In real time on this host start-and-idle left RUN for DEGRADED twice in each of three runs (FaultMask 32). Lockstep reaches RUN at 5.0 s and stays. Races between periodic tasks of different ECUs cannot be found. | State it in the README and in verdicts. Add seeded per-node start offsets and wake-up jitter, so that the explorer can search this space reproducibly. | tried (difference); cause of DEGRADED not traced | Documented, and two options added, off by default: `start_offset_us`, `wake_jitter_us` (seed `jitter_seed`). Computation and bus delays are still not modelled. The DEGRADED of the real-time run was not reproduced: offsets and jitter of 100 and 1000 us with four seeds reached RUN and stayed for 10 s. |
| E10 | major | kernel.c:19, 291; shim.c:569 | When more than 64 frames of a node wait, more are dropped: `write` succeeds (200 writes, 0 errors, 64 frames on the bus) and there is no record. Linux gives ENOBUFS. Under `bus.flood` an ECU never sees a send error, so its bus-off and error paths cannot be reached. There are also no error frames and no bus-off action. | Report the queue fill in the grant and return ENOBUFS; record each drop as an event. | tried | Fixed: `ENOBUFS` when 64 frames of a node wait, and an event for a lost frame. No error frames, no bus-off: documented. |
| E11 | minor | shim.c:396 | `TFD_TIMER_ABSTIME` with a time before 1000 s (the "fire now" idiom `{0, 1}`) underflows and never fires. An absolute `CLOCK_REALTIME` timer is converted with the monotonic base and never fires. The program then sleeps for ever, silently. | Keep the timer's clock in the slot; use `epoch(clock)` and saturate at 0. | tried (both) | Fixed. The timer keeps its clock; a time before the start fires at once. |
| E12 | minor | shim.c:517-534, 557 | `MSG_PEEK` consumes the datagram (peek 2 bytes, then read gives EAGAIN). `recvfrom` sets the address length to 0, so the sender address is uninitialised. A CAN socket bound to index 0 (all interfaces) receives nothing. | Honour or refuse the flags; fill the address; refuse or serve index 0. | tried (peek); rest read | Fixed. `MSG_PEEK` is served, other receive flags are refused, `recvfrom` fills the address, index 0 receives from all buses. |
| E13 | minor | programs.py:48, 84 | Fixed load addresses do not fix stack addresses. `XIL_DIR` (length of TMPDIR), `XIL_PARENT` (digits of the pid) and the program path are on the stack. A stack address sent by a program was `...eab8` with a short TMPDIR and `...ea58` with a long one. A program that reads uninitialised stack memory can differ between hosts and runs. The ECU trace hash did not change with a long ECU path or TMPDIR. | Pad the environment and `argv[0]` to a fixed total size; pass the folder through the connection, not the environment. | tried | Fixed for the environment and the program path: both are padded to a fixed size. The folder is still passed in the environment; its name can remain in the shim's memory. |
| E14 | minor | kernel.c:202-212 | The kernel trusts counts in a program's message. `extra=4000` overwrote the next node (its `fd` and `wake` became 0x41414141); `nframes=100000` is a heap overflow read (ASan). The shim's state lives inside the program under test, so a memory fault of an ECU can reach this and crash the engine instead of being reported. | Check `got == sizeof head + nframes * frame + extra`, `nframes <= XP_TX_FRAMES`, `extra <= XP_PROBE_BYTES`, `bus < nbus`. | tried | Fixed. Size, counts, bus and length of every message are checked; a bad one ends the run and names the node. |
| E15 | minor | kernel.c:347, 369 | The frame record drops the EFF and RTR flags, so an extended 0x123 looks like a standard 0x123. Extended frames are timed as standard (20 bits short), RTR frames as if they carried data. No stuff bits: a full 8 byte frame is 111 bits here, up to about 135 on a wire. Frames of one node leave by identifier, not in the order written (SocketCAN queues are first in, first out). | Keep the flags in the record; add the 20 bits; document the order, or serve FIFO per node. | read | Fixed: flags are in the record identifier, extended and remote frames have their own bit count. Stuff bits and the order by identifier: documented, unchanged. |
| E16 | minor | shim.c:170, 486 | Each socket holds 1024 frames and `SO_RCVBUF` is ignored. A default Linux socket holds a few hundred, so receive overflow in a slow program does not happen here. | Derive the queue length from `SO_RCVBUF`, or document it. | read | Documented. `SO_RCVBUF` stays ignored. |
| E17 | minor | branch.py:138-154 | If a copy dies or times out after the clone, its pid is never learned, so `destroy` cannot reap it. A zombie stays per failed snapshot in a long campaign. | Have the source report the child pid right after the clone. | read | Fixed. The source reports the clone's process id; the engine reaps it when the copy fails. |
| E18 | minor | `__init__.py`:146-155 | A statically linked program is not preloaded. It runs on the host with the host's clock, `/tmp` and CAN interfaces until `stall_s` ends. | Refuse at `start` an image without a program interpreter. | read | Fixed. A program without a program interpreter is refused at start. |

Answers (not by the reviewer): every finding was reproduced first by a test in `xil/tests/test_lockstep_review.py`
that fails on the reviewed sources, except E16 (read, documented only); none is refuted. On those sources 35 of the 36
cases fail; the one that passes is a control case of E11. The sections below describe the reviewed sources.

## Questions of the brief

### What should be refused

Direct system calls through `syscall()` are refused. Inline system call instructions, `rdtsc`, a vDSO pointer found
with `dlsym` or `getauxval`, and static linking are not seen (README names most of this). A symbol the shim does not
define goes to the host, not to a refusal (E4 to E6). One allow-list check of the imported symbols at `start` closes
most of it.

### Bus model

Read, plus the fuzz harness below. Arbitration is decided when a frame completes, so all frames ready at its start
compete, also from nodes that run later at the same instant. Standard wins over extended with the same base. Equal
identifiers go by submit order. The order at one instant (timers, completed frames, nodes by index) is fixed.
I found no wrong winner. Limits: E10, E15. Load in start-and-idle is about 10 400 frames in 12 s, near 20 percent.

### Reproducibility

Tried: 20 runs of start-and-idle in parallel on 5 CPUs with one more CPU busy, 20 different working folders,
caller environments from 5 to 24 kB, different TMPDIR and LANG: one trace hash, one hash over all items, 10 433
frames, all pass. A further run with the ECUs in a long path gave the same trace hash. The caller's environment does
not reach the programs. Open sources: E6, E13; file times; directory order in `/tmp`.

### Branching

Tried with 7 nodes of a test program: 300 restores, then 64 kept worlds (460 descriptors, 455 processes), one more restore, close.
No zombie, no leaked process, 5 descriptors left. Not tried: the soft limit of 1024 descriptors (this shell has 10 240).
With edges a kept world needs about 14 descriptors, so 64 kept worlds come close to 1024 (read). Shared memory and
`dup` are not copied (README says so). Log files are shared by all worlds, and unflushed stdio output appears once per
copy (read). See E3, E17.

### Memory safety

`kernel.c` with AddressSanitizer and UBSan, 5 nodes on 2 buses, 20 000 random steps with faults, sources, send,
kill, freeze, clock drift and datagrams (108 411 records): no report. With bad messages: E1, E14. A program that does
not return is ended after `stall_s` (seen in E7). The shim was not run under a sanitizer.

### Replay

Read only. The judges get the stored stream, including stimulus and node events, and the scenario keeps `expect`.
I found no defect. A live and replayed verdict were not compared by a run.

## Cross-check with real time

`sil-realtime.yaml` on `vcan0` in a private network namespace, the same seven binaries, programs and Python on 6 CPUs,
start-and-idle. Three runs at host load 10 to 18 (24 CPUs). Three earlier runs at load near 30 are used only where said.
All six real-time runs failed the scenario; lockstep passes.

| Compared | Lockstep | Real time (load 10 to 18) | Explanation |
|---|---|---|---|
| Set of messages | 0x500 DTC_Broadcast never sent | not sent either; sent in all runs at load 30 | At load 30 the CVC reports faults at 0.5 to 0.9 s and later. Caused by late scheduling, which lockstep does not have (E9). |
| 10 ms messages | 10.0 ms median | 10.47 to 10.51 ms (load 30: 10.6 to 15) | `cvc/src/main.c:606-608` sets `last = now` after each period, so every late wake-up adds to the period. Lockstep is never late. Read, for CVC only. |
| 50 ms, 100 ms | 50.0, 100.0 | 52.4 to 52.6, 105.0 to 105.3 | Same cause. SC_Status (100.00) and Light_Status (100.4) stay close. |
| 500 ms, 1 s | 500.0, 1000.0 | 502, 1056 to 1094 | Same cause, smaller on the three 500 ms heartbeats. |
| Door_Lock_Status | 478 frames, bursts (median gap 0.1 ms) | 432 to 434, same bursts | Not the engine: the firmware sends it in pairs. |
| First frames | SC 100 ms, CVC, FZC, RZC 550 ms, BCM 1001 ms | SC 161 to 179, CVC, FZC, RZC 622 to 684, BCM 2061 to 2118 ms | Process start takes time after time zero. The extra second of BCM is not explained. |
| Order of states (CVC) | INIT, RUN at 5.0 s | INIT, RUN at 5.4 to 5.5 s, then DEGRADED twice, each time back to RUN | E9. FaultMask 32 also appears in lockstep once, 1.01 to 1.51 s, during INIT. |
| Slow signals | RZC FaultStatus 4 then 0, SC Mode 1, relay 1, motor direction, E2E data ids | equal | |
| Battery voltage and its CRC | 12 575 to 12 620 mV | same band | Plant noise sampled at other instants. |
| SC at load 30 | relay stays closed | two of three runs opened the relay (SC Mode 3) | Heartbeats too late. Host load, not comparable. |

## What I ran

All in WSL, at most 6 CPUs for each command. Test programs and harnesses are outside the repository. No project test
file was run, since no code changed. No sanitizer build of the shim.

Left behind: the folder `~/.cache/xil-review`, two empty files `/tmp/xil_review_*` in WSL (the delete was refused by a
hook), and some `/tmp/xil-lockstep-*` folders from the runs that crashed on purpose (the folder count also holds other
sessions' folders). A temporary `vcan9` interface was added and removed again.

## Not checked

- `edges.py`, `edge.c` coverage results, and branching with edge maps beyond reading.
- Probe reads and pokes against the real values (`symbols.py`), 32-bit and ARM hosts, containers that forbid
  `personality`.
- The descriptor limit of 1024, pid limits, out of memory during a copy.
- Fault actions against their description on the real ECUs (only the kernel fuzz).
- Replay against a live run, XCP probes in real time, the `inline` device.
- A campaign with many workers, and Ctrl-C during it.
- Real CAN hardware or a second host: the real-time run is still a virtual bus on the same kernel.
