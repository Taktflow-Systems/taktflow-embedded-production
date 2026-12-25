# Engine `lockstep`

Runs unmodified Linux programs that use SocketCAN in simulated time. A preload library (`shim.c`) serves each
program; a kernel in C (`kernel.c`) owns the time, the bus and the faults. Equal inputs give equal runs, bit for bit.

Linux only. Needs gcc, make and `nm`. The two libraries are built on first use into
`~/.cache/xil/lockstep/<hash of the sources>/` (or under `$XDG_CACHE_HOME`).

## Use

    make -C xil/engine/lockstep ecus          # the seven ECU programs into build/xil/<ecu>/
    make -C xil/engine/lockstep all OUT=dir   # only the two libraries
    make -C xil/engine/lockstep ecus-edges    # the programs with code edges into build/xil-edges/<ecu>/

In a world manifest:

    engine: {kind: lockstep, options: {bitrate: 500000}}
    nodes:
      cvc:
        binding: software
        buses: {vcan0: can0}                  # interface the program opens: bus name
        options:
          program: "{ecus}/cvc"               # relative paths start at the manifest folder
          env: {SPI_PEDAL_UDP_PORT: "9100"}
          udp: [9100]                         # ports Engine.datagram may address

A program that names a folder `x` means `x/x_posix`. A program sees only `PATH`, its `env` and the engine's own
`XIL_*` variables; nothing of the caller's environment (so the ICU has no `TERM` and stays headless).

| Engine option | Default | Meaning |
|---|---|---|
| `bitrate` | 500000 | bit rate of every bus |
| `ecus` | `$XIL_ECUS`, else `build/xil` | the folder `{ecus}` stands for |
| `cpu` | a free one | the one CPU of the world: kernel thread and programs |
| `keep` | 64 | most worlds kept at once by `snapshot` |
| `stall_s` | 10 | host seconds a program may stay silent before the run ends with an error |
| `start_offset_us` | 0 | each program boots a drawn 0 to this many microseconds after time 0 (at most 1 000 000) |
| `wake_jitter_us` | 0 | each wake-up of a program is a drawn 0 to this many microseconds late (at most 1 000 000) |
| `jitter_seed` | seed of the run | seed of both draws |

A free CPU is found with lock files in the temporary folder, so parallel worlds spread out: one thread of each core
first, CPU 0 last. The calling thread is pinned only inside `start` and `advance`.

## Time and bus

* A program runs until it sleeps or waits for a timer; then the kernel wakes the program with the earliest time.
  At one instant: kernel timers, then completed frames, then programs in the order of the manifest.
* A program that only asks (clock reads, empty receives) moves to the next millisecond after 40 of them in a row;
  data that arrives, a frame it sends or a sleep starts the count again.
* Computation takes no time. Monotonic time starts at 1000 s, real time at 1 700 000 000 s.
* A frame takes `47 + 8 * length` bit times, an extended one 20 more, a remote one none for data; the lowest
  identifier wins. No stuff bits (a full frame on a wire takes up to about 24 bit times more), no error frames, no
  bus-off.
* Frames of one node that wait together leave by identifier, not in the order written: as from a controller that
  sends from several buffers by priority, not as from a first-in first-out send queue.
* A record shows the identifier as SocketCAN writes it where needed: `0x40000000` for a remote frame (no data), and
  `0x80000000` for an extended frame with an identifier up to `0x7FF`.
* A sender has at most 64 frames waiting for one bus; the next `write` fails with `ENOBUFS`. A frame that finds no
  room in the kernel (only the test side can get there) is an `Event(kind="log", data={"state": "lost", ...})`.
* A `bus.inject` with a period has one waiting frame per identifier, as a mailbox of a controller: newer data replaces
  it. When that frame gets out, an `Event(kind="log", data={"state": "replaced", "count": n, ...})` says how many
  never left. Without this a flood left thousands of injected frames queued, which then held the bus after its end
  and filled the room of all nodes.
* A frame reaches the other CAN sockets of its sender too, not the socket that sent it.
* `SO_RXQ_OVFL` tells with the next frame how many a full socket lost. A program that slept is told the number for all
  of its sockets, whatever their filters.
* A socket holds 1024 frames or 32 datagrams; `SO_RCVBUF` is accepted and ignored, so a slow program loses fewer
  frames than with a default Linux socket.
* `send` and `bus.inject` have the sender `test`. `send(..., to=[...])` delivers at once, takes no bus time and
  is not in the returned frames.
* A datagram or a frame reaches a program when it next wakes.
* A program that ends gives `Event(kind="node", source=<node>, data={"state": "exited", "code": <code>})`.
* Fault memory: files below `/tmp` are in a folder of the node, empty at each start, kept over `node.restart`.

## Races between programs (`start_offset_us`, `wake_jitter_us`)

With both at 0, all programs start at the same instant, computation takes no time and no wake-up is late. A real
system has none of these properties: races between periodic tasks of different nodes then cannot show, and a pass in
lockstep says nothing about them. With an option on, the delays are drawn per node from the seed: equal options and
seed give equal runs, and a kept world continues with the same sequence. The options are part of the world manifest
and the seed part of the scenario, so a run record holds both. A campaign with `--futures` should set `jitter_seed`,
because a kept world was started with the seed of another scenario.

The model is still narrow. It draws uniformly, delays only wake-ups (not computation, not the bus), and a restart
has no offset. It can find a race; it cannot show that there is none, and it says nothing about how often a race
happens on hardware.

A program that counts its sleeps instead of reading the clock runs slower by half the jitter on every sleep, so keep
the jitter small against the tick. Seven ECU programs over 10 s, offsets up to 20 ms, four seeds: with 100 us of
jitter they send about 4 percent fewer frames than without and reach RUN at 5.2 s instead of 5.0 s; with 1000 us
about 26 percent fewer, RUN at 7.4 to 7.5 s.

## Actions

`for_ms` ends an effect; 0 means until the end of the run.

| Action | Arguments | Effect |
|---|---|---|
| `bus.drop` | `id`, `src?` | frames are not transmitted |
| `bus.delay` | `id`, `ms` | frames wait `ms` before they ask for the bus |
| `bus.corrupt` | `id`, `byte`, `xor` | one byte is changed |
| `bus.replay` | `id` | frames repeat the last payload sent before, so counters stand still |
| `bus.inject` | `id`, `data` (hex), `period_ms?`, `bus?` | a frame from `test`, once or by period |
| `bus.flood` | `id`, `bus?` | a frame of 8 zero bytes always waits for the bus |
| `node.kill` | `node` | the program is gone; with `for_ms` it boots again afterwards |
| `node.restart` | `node`, `off_ms?` | kill, then boot after `off_ms` (no `for_ms`) |
| `node.freeze` | `node` | the program does not run; what arrives waits (up to 1024 frames) |
| `node.clock` | `node`, `ppm` | the node's clock runs fast (negative: slow) |
| `probe.poke` | `node`, `symbol`, `index?`, `value` | a value is written before the program runs on |

`bus` defaults to the first bus of the manifest.

## Probes

`Probe(node, symbol, type, count)` names a data symbol, static ones too; it is checked before anything starts. Values
are copied in each message the program sends when it goes to sleep, so reading costs no extra round trip. A killed
node reads as zero. `probe.poke` takes the element type from a probe on the symbol; without one the symbol must be
1, 2 or 4 bytes long and is written as one integer. Read-only symbols are refused.

## Branching (capability `branch`)

    kept = engine.snapshot()    # between two advance calls; the running world goes on
    engine.restore(kept)        # continue from there; the kept world stays and can be restored again
    engine.discard(kept)

A world is the kernel's state (time, wake-ups, waiting frames, faults, probe values), one process per program,
the private folders and the edge maps. A copy of a world copies all four; the source is not touched.

* Programs: every program stands in the shim between two steps. The shim clones it with `CLONE_PARENT` and takes a
  new connection passed over the old one (`SCM_RIGHTS`). Every copy is therefore a child of the engine's Python:
  it dies with it, it is reaped by it and its exit code is read as before. Affinity and addresses are inherited.
* Private folders: the folder of each node is copied (a few small files). The copy then reopens every file it has
  open below that folder as the same file of its own folder, at the same read position; a file already deleted
  becomes a nameless copy. Unwritten stdio buffers are memory and are copied with the program.
* Cost, seven ECU programs after 7 s on a shared 24-thread host: snapshot about 25 ms, restore about 25 ms
  (median of 20), about 1.6 MiB of memory per kept world. A kept world holds one stopped process per program.
* Plant, judges, features and trace hash live in Python: the caller copies them.

## Code edges (capability `edges`)

A program built with `-fsanitize-coverage=trace-pc` and linked with `edge.c` reports each basic block to the shim,
which counts edges (previous block and this one) in 64 KiB per node, shared with the engine. The capability is
listed after `start` when a program of the world carries it; other programs run as before.

    maps = engine.edges()                                  # {node: 65536 hit counts, at most 255}
    from xil.engine.lockstep.edges import features
    features(maps)                                         # {"edge:<node>:<index>:<class>", ...}

The classes are 1, 2, 3, 4, 8, 16, 32 and 128 hits or more. Counts start at zero with `start`, go on over
`node.restart`, and are branched with the world. Equal runs give equal maps. Ten seconds of the seven ECU programs
take 443 (tcu) to 1191 (cvc) edges per node and 1.05 to 1.36 times as long as without edges.
The indices are those of one build; maps of different builds cannot be compared. Two edges may share an index.

## Own frames

As Linux SocketCAN: a frame goes to the node's other sockets of the bus when it has left the bus, unless the
sending socket cleared `CAN_RAW_LOOPBACK`. The sending socket gets it only with `CAN_RAW_RECV_OWN_MSGS`.
`recvmsg` marks a frame of the same node `MSG_DONTROUTE`, and one the socket sent itself `MSG_CONFIRM`. A frame that
loses arbitration is not confirmed until it wins. A frame removed by `bus.drop` is lost for the receivers only: the
sending socket still gets its confirmation, at once.

## Restart with a reset cause

`node.restart` is a power cycle. With `reset: <cause>` the program starts again with the environment the node's
option `restart_env` gives that cause, for example `restart_env: {watchdog: {MY_RESET_CAUSE: watchdog}}`. The
engine knows no cause names. A kill, or a restart without `reset`, is a power cycle again. An unknown cause is
refused. The wall-clock engine means the same (`xil/engine/restart.py`).

## Served and refused

`start` checks the program file first. It refuses a static program (nothing would be served), and it refuses, by
name, every symbol the program takes from the C library that is neither served, nor refused at the call, nor on the
list of harmless ones in `image.py` (for example `getpid`, `getrandom`, `writev`, `dup`, `dlsym`,
`pthread_cond_clockwait`). Symbols of other shared libraries are not checked.

Served: `clock_gettime` (monotonic and real time), `usleep`, `nanosleep`, `clock_nanosleep`, `sleep`,
`timerfd_create/settime`, `socket` (CAN raw, UDP), `bind` (also to index 0, all interfaces of the node),
`if_nametoindex`, `ioctl(SIOCGIFINDEX)`, `setsockopt` (receive buffer,
`CAN_RAW_FILTER` with up to 16 filters, `CAN_RAW_RECV_OWN_MSGS`, `CAN_RAW_LOOPBACK`), `recvmsg`, `fcntl` flags, `read`, `write`, `send`, `sendto`, `recv`,
`recvfrom` (UDP: receive only; flags `MSG_DONTWAIT` and `MSG_PEEK`; the forms of `_FORTIFY_SOURCE` too), `close`,
and for `/tmp` and paths below it: the `open`, `fopen`, `freopen`, `stat`, `rename`, `unlink`, `mkdir`, `truncate`
families, `mkstemp`, `mkdtemp` (names are counted, not random), `opendir`, `rmdir`, `remove`, `access`, `chdir`.
Every `stat` shows the start of simulated real time as the file's times. Opening `/dev/urandom`, `/dev/random` or a
file below `/proc` is refused.

Refused (`refuse.c`, and unsupported arguments of served calls): other time and timer calls, `select`, `poll`,
`epoll`, a CAN interface index the engine did not give out, blocking receive, threads, processes, `syscall`, other sockets and socket calls. A refused call ends the run:
`LockstepError("<node>: refused call: <name>")`.

## Limits

* The shim sees only calls that go through the dynamic C library. Time read by inline instructions or through the
  vDSO is not noticed; calls made inside other shared libraries are served or refused only if the shim defines them.
* `//tmp` and `/./tmp` are moved like `/tmp`. A relative path, `..` or a symbolic link that leads there is not.
* Programs start at fixed addresses (`ADDR_NO_RANDOMIZE`). A container that forbids this still runs, but a program
  that reads memory it never wrote may then differ between runs.
* Engines of one process may not be used from several threads at once.
* Each run has a folder `xil-lockstep-*` with the node folders and program logs, removed by `close`. It is in
  `/dev/shm` (memory) when that has 512 MiB free and the temporary folder is `/tmp`, else in the temporary folder, so
  that a stalling disk does not make a program look hung; `TMPDIR` set to another folder keeps it there. A Python
  that is killed leaves its folder behind (in memory until the next restart); its programs end with it.
* A copy of a world does not carry: what two descriptors of one program share after `dup` (each gets its own
  position), memory a program maps from a private file with `mmap`, and files outside the private folder.
* A program's process id differs between a world and its copy.
