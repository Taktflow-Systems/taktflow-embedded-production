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

A free CPU is found with lock files in the temporary folder, so parallel worlds spread out: one thread of each core
first, CPU 0 last. The calling thread is pinned only inside `start` and `advance`.

## Time and bus

* A program runs until it sleeps or waits for a timer; then the kernel wakes the program with the earliest time.
  At one instant: kernel timers, then completed frames, then programs in the order of the manifest.
* A program that only reads the clock moves to the next millisecond after 40 reads without another call.
* Computation takes no time. Monotonic time starts at 1000 s, real time at 1 700 000 000 s.
* A frame takes `(47 + 8 * length)` bit times; the lowest identifier wins. No stuff bits, no errors.
* A sender has at most 64 frames waiting for one bus; more are lost.
* `send` and `bus.inject` have the sender `test`. `send(..., to=[...])` delivers at once, takes no bus time and
  is not in the returned frames.
* A datagram or a frame reaches a program when it next wakes.
* A program that ends gives `Event(kind="node", source=<node>, data={"state": "exited", "code": <code>})`.
* Fault memory: files below `/tmp` are in a folder of the node, empty at each start, kept over `node.restart`.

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

## Served and refused

Served: `clock_gettime` (monotonic and real time), `usleep`, `nanosleep`, `clock_nanosleep`, `sleep`,
`timerfd_create/settime`, `socket` (CAN raw, UDP), `bind`, `ioctl(SIOCGIFINDEX)`, `setsockopt` (receive buffer,
`CAN_RAW_FILTER` with up to 16 filters, own messages off), `fcntl` flags, `read`, `write`, `send`, `sendto`, `recv`,
`recvfrom` (UDP: receive only), `close`, and the file calls `open`, `openat`, `creat`, `fopen`, `stat`, `lstat`,
`access`, `mkdir`, `unlink`, `remove`, `rename` for paths below `/tmp`.

Refused (`refuse.c`, and unsupported arguments of served calls): other time and timer calls, `select`, `poll`,
`epoll`, blocking receive, threads, processes, `syscall`, other sockets and socket calls. A refused call ends the run:
`LockstepError("<node>: refused call: <name>")`.

## Limits

* The shim sees only calls that go through the dynamic C library. A static program is reported as not answering;
  time read by inline instructions or through `dlsym` is not noticed.
* Calls not listed in either group (for example `getpid`, `getrandom`) reach the host.
* Programs start at fixed addresses (`ADDR_NO_RANDOMIZE`). A container that forbids this still runs, but a program
  that reads memory it never wrote may then differ between runs.
* Engines of one process may not be used from several threads at once.
* Each run has a folder `xil-lockstep-*` in the temporary folder, removed by `close`. A Python that is killed leaves
  its folder behind; its programs end with it.
* A copy of a world does not carry: what two descriptors of one program share after `dup` (each gets its own
  position), memory a program maps from a private file with `mmap`, and files outside the private folder.
* A program's process id differs between a world and its copy.
