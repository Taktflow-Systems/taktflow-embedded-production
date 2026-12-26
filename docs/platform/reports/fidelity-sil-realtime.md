# Distance between `sil` and `sil-realtime` (XP-60, XP-63)

`sil` runs the seven ECU programs in simulated time, `sil-realtime` runs the same programs against the wall clock on a
virtual CAN bus. Question: how far can results from simulated time be trusted.

Measured on 2026-12-25, commit `7674106c`, ECU set `final2` (firmware of commit `e1de2c85`). All 66 basic and legacy
scenarios once in `sil` and three times in `sil-realtime`, plus ten times `start-and-idle`. Three runs at a time, each
in its own network namespace with its own `vcan0` and 8 CPUs, on an otherwise idle computer with 24 threads (Linux
virtual machine on Windows), programs and engine on `SCHED_RR` priority 20 (needs root).

## Result

| Step | Result |
|---|---|
| XP-60: `start-and-idle` in `sil-realtime` | **10 of 10 pass** |
| XP-63: runs that count (engine did not mark them disturbed) | **198 of 198** |
| Same verdicts as in `sil`, without the rules on message periods | **185 of 198** |
| Same verdicts, all rules | 158 of 198 |
| Same sequence and time (within 60 ms) of vehicle state and relay | 163 of 189 compared |

The 13 runs with other verdicts:

| Runs | Scenario | Why |
|---|---|---|
| 6 | `fzc-heartbeat-loss`, `legacy-pil-004` | Not a comparison: they drop a frame, which a real bus cannot do without a device in the line. |
| 3 | `legacy-sil-013` | E-stop release and restart of all nodes in the same millisecond. In real time one last E-stop frame still leaves 2 to 9 ms later. |
| 2 | `legacy-hil-062` | A CVC restart: in real time the other trouble code comes first. |
| 1 | `drive-and-coast` | The creep guard of the SC opened the relay at 12.0 s: finding R2 of `drive-chain.md`. Shifted starts in `sil` show it too (8 of 80). |
| 1 | `legacy-hil-064` | The host stopped the RZC program for 219 ms at 59 s. The SC opened the relay, as it must. |

Other state sequences with the same verdicts (21 runs, not counting the ones above):

- **Relay or state up to 100 ms earlier**: `SC_Status` and `Motor_Temperature` are sent every 100 ms, their phase
  against the fault differs from run to run.
- **DEGRADED for one or two messages before SAFE_STOP or SHUTDOWN** (brake fault, overcurrent, sensor disagreement):
  the fault reaches the CVC by two messages, and which one is first depends on the phase. Both orders end in the same
  state.
- **One short visit to DEGRADED** (`obstacle-ahead`, one run): the host stopped the FZC for 64 ms, longer than the
  30 ms the CVC waits for a lidar message.

## Reaction times

| Reaction | `sil` | `sil-realtime` |
|---|---|---|
| Relay opens after the loss of the CVC heartbeat | 129.7 ms | 122.8 to 134.2 ms (9 runs) |
| after the loss of the FZC heartbeat | 129.5 ms | 121.1 to 136.0 ms (3 runs) |

The spread of 15 ms is the phase between the 50 ms heartbeat and the 10 ms cycle of the SC. `sil` gives one point of
that range; `sil-races.yaml` shifts the starts and covers it.

## Message periods

`start-and-idle`, ten runs, after the first 2 s:

| Message | Period | Median in `sil` | Median in real time | Largest interval, `sil` | Largest interval, real time |
|---|---|---|---|---|---|
| `Vehicle_State` | 10 ms | 10.0 | 9.8 to 10.4 | 10.8 | 11.0 |
| `Lidar_Distance` | 10 ms | 10.0 | 9.8 to 10.4 | 11.2 | 11.1 |
| `CVC_Heartbeat` | 50 ms | 50.0 | 49.8 to 50.1 | 50.0 | 51.0 |
| `Steering_Status` | 50 ms | 50.0 | 49.7 to 50.0 | 50.5 | 51.2 |
| `Motor_Status` | 100 ms | 100.0 | 99.9 to 100.2 | 100.3 | 101.0 |

- A lasting brake fault does not slow the FZC any more (`Lidar_Distance` median 10.4 ms, largest 11.6 ms). Before the
  `Dem` fix (R24) it ran at a third of its rate.
- In 34 of the 198 longer runs one program was stopped by the host for 23 to 219 ms. Only the period rules report it.
  The engine does not see it: it measures its own lateness, not that of the programs.

## What was wrong before

- **Host load.** An earlier try on a busy host had 240 of 240 runs disturbed. This measurement needs a quiet computer.
- **Clock steps.** Frame times came from the wall clock of the host. The clock of the virtual machine is set in steps
  of more than a second (one was seen within 40 s of watching). Frames under way were then dated 1.3 s wrong, 7 of 198 runs showed
  negative intervals. The age of a frame is now counted on the clock it was stamped with (`StampAge` in
  `xil/engine/realtime/bus.py`). In the first measurement of the day, before the fix, 173 runs counted and
  `start-and-idle` passed 7 of 10.
- **Late intervals.** `sil-realtime.yaml` lets the period rules forgive a message two intervals or 0.5 percent of up to
  100 ms (`late_intervals`). The rules for simulated time have no such allowance.

## For which questions is simulated time a valid stand-in?

| Question | Stand-in? | Basis |
|---|---|---|
| Which states a scenario goes through and where it ends | Yes | 185 of 192 comparable runs, the other 7 explained above |
| Time until RUN and message periods | Yes, within 40 ms and 4 percent | idle runs |
| Reaction times to a fault | Yes, within about 10 ms; one value of a range | 12 runs with a measured reaction |
| Which of two messages of one fault comes first | Only with shifted starts (`sil-races.yaml`) | brake fault, overcurrent |
| Behaviour when a computer stalls | No | `sil` has no computation time |
| Timing of the real boards | No | both worlds run programs built for a PC |

## Open

- The engine marks a run only by its own p99 lateness. A program that is stopped for 200 ms goes unmarked; the period
  rules show it.
- Not compared: `bus.drop`, `bus.delay` and `bus.corrupt` (they need a device in the line), and the scenarios in
  `found/`.
- The FZC (watchdog feed, trouble codes) and some rules changed after this measurement (review answers W3 to W13). The seven programs
  were started 26 more times with the final set and reached RUN each time; the comparison was not repeated.
- Start-up on wall-clock time failed about once in ten until 2026-12-26, because the FZC waited for the disk when it stored
  trouble codes (R48 in `drive-chain.md`). After the fix 90 of 90 starts reach RUN.
