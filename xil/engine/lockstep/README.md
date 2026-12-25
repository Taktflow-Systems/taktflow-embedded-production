# Engine `lockstep`

Runs unmodified Linux programs that use SocketCAN in simulated time. A preload library (`shim.c`) serves each
program; a kernel in C (`kernel.c`) owns the time, the bus and the faults. Equal inputs give equal runs, bit for bit.

Linux only. Needs gcc, make and `nm`. The two libraries are built on first use into
`~/.cache/xil/lockstep/<hash of the sources>/` (or under `$XDG_CACHE_HOME`).

## Use

    make -C xil/engine/lockstep ecus          # the seven ECU programs into build/xil/<ecu>/
    make -C xil/engine/lockstep all OUT=dir   # only the two libraries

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
* The shim keeps its state in one object and has one connection per program, so that a later step can fork a world.
