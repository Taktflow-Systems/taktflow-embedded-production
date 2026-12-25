# Distance between `sil` and `sil-realtime` (XP-60, XP-63)

Measured on 2026-12-25 from a clean export of commit `301a3c27`, ECU program set `round5`, the same seven
programs, plant and scenarios in both worlds. Real time runs used a private network namespace with `vcan0`
and `taskset` with 6 CPUs, inside a Linux virtual machine on a shared Windows host.

## Result

| Step | State |
|---|---|
| XP-60, `start-and-idle` in `sil-realtime` | Passes with real time scheduling on a calm host (9 of 10, 10th inconclusive). With the engine option as shipped: 6 of 10, 9 counted runs, 6 pass. **Not yet reliable.** |
| XP-63, comparison of all scenarios | **Not finished.** Only `start-and-idle` has counted real time runs. All 240 runs of the other scenarios were marked disturbed: the host was at 95 to 100 % CPU from other work. |

A disturbed run (the engine's own mark: p99 lateness of steps or sent frames above 10 ms) is not counted.

## XP-60: why `start-and-idle` failed

Ten runs for each setting, one after the other, calm host (guest load 2 to 8), 12 s each.

| Setting | Counted (not disturbed) | Pass | Inconclusive | Fail | Message intervals over the rule's limit |
|---|---|---|---|---|---|
| Time sharing (as before) | 6 of 10 (all 10 fail) | 0 | 0 | 6 | about 0.36 % |
| `chrt -f 20` around the whole run | 10 | 9 | 1 | 0 | about 0.02 % |
| Engine option `priority: 20` (round robin, shipped) | 9 of 10 | 6 | 0 | 3 | about 0.10 % |

The share of intervals is my own count against limits like those of `cycle_time`, without its excuses and
ignore lists, so it is approximate.

- **Cause: host scheduling.** The same programs and the same judges pass when the processes are not time
  shared. The CVC no longer adds each late wake-up to its period (median 10 ms intervals: 9.8 to 10.3 ms).
- With time sharing, all ECUs stopped together for up to 0.47 s. In two of the ten runs the Safety Controller
  opened the relay (at 0.84 s and 1.67 s) and RUN was not reached. Single interval failures were in all ten.
- With real time scheduling no run left RUN. State sequence INIT, RUN in every counted run.
- The remaining failures are single late intervals (worst in the shipped setting: Vehicle_State 61 ms for a
  period of 10 ms, Motor_Status 155 ms for 100 ms). One run also failed `rzc_heartbeat_loss`: a late
  heartbeat armed a reaction rule although nothing was injected.
- The inconclusive run: `no_torque_with_open_relay`, "not observed after the settling time". Cause not traced.
- Load in the Windows host is not visible in the guest's load average. The engine's jitter record is the only
  reliable sign. Under a saturated host, p99 lateness was 10 to 160 ms even with real time scheduling.

### What was changed

`RealtimeEngine` has a new option `priority` (default 0). It puts the engine, its threads and the programs on
`SCHED_RR` until `close`, records it as `timing.priority`, and logs a warning when the system refuses it.
`sil-realtime.yaml` sets `priority: 20` (needs root or `CAP_SYS_NICE`). The first-in first-out policy of the
9 of 10 measurement was not tried as an engine option; the two settings were measured minutes apart, so the
difference between them may be the host.

### Tolerance for a wall-clock world (proposal, files of another owner)

Wider per-interval tolerances are not the answer: in the time sharing case gaps reach 0.47 s, and a limit that
covers the 61 ms seen with real time scheduling would check nothing for a 10 ms message. With real time
scheduling 99.9 % of the intervals are inside the present limits. So the world should allow a few late
intervals, and the rules for simulated time should stay as they are:

- `sil-realtime.yaml`: a property such as `engine.options.late_intervals: {count: 2, share: 0.005}`.
- `xil/world.py`: pass it to the judges in the `world` event.
- `xil/oracle/rules.py`, `CycleTime`: fail a message only when more than `max(count, share * intervals)` are
  outside the limits. Absent property means zero, as today. Reaction rules armed by a heartbeat gap need the
  same allowance.

The values 2 and 0.005 are a first guess. The judge reports only the first bad interval of a message, so how
many runs would pass with them has to be measured. This was not implemented or run.

## XP-63: comparison

### Counted: `start-and-idle`

| Compared | `sil` | `sil-realtime` (25 counted runs: 6 + 10 + 9) |
|---|---|---|
| Verdict | pass | see the table above |
| State sequence | INIT, RUN | equal with real time scheduling; 1 of 6 time sharing runs went to SHUTDOWN |
| RUN entered | 5001 ms | 5014 to 5040 ms |
| First CVC heartbeat / first SC_Status | 550 / 100 ms | 565 to 610 / 117 to 170 ms (process start) |
| Median periods 10 / 50 / 100 ms | 10.00 / 50.00 / 100.00 | 9.80 to 10.31 / 49.99 to 50.02 / 99.99 to 100.03 |
| Largest interval, real time scheduling (10 ms / 50 ms heartbeat / 100 ms) | 10.8 / 50.0 / 100.5 | 13 to 61 / 51 to 101 / 101 to 155 |
| Reaction times | none in this scenario | none |

`python -m xil compare` of one `sil` and one real time run (no tolerances) reports as outside tolerance:

| Signals | Explanation |
|---|---|
| Alive counters and CRC bytes of almost every message | Phase of the sender against the alignment. Not a behaviour difference. |
| Battery voltage (up to 39 mV), lidar range (3 cm), winding temperatures (0.7 C) | Plant noise is sampled at other instants. |
| `OperatingMode` of the heartbeats (1 step, small mean) | The state change arrives a few ms apart. |

Finding (tool): without per-signal tolerances `xil compare` can never report two worlds as equal. It needs a
profile list that leaves out counters and CRCs and gives noise bands.

### Not counted: all other scenarios under a saturated host

62 scenarios (5 basic, 57 legacy files) ran once in `sil`. 60 of them ran four times in `sil-realtime`
(240 runs, all marked disturbed). `fzc-heartbeat-loss` and `legacy-pil-004-cvc-heartbeat-loss` use
`bus.drop`, which `sil-realtime` cannot do without a device in the line, so only `sil` can run them.
The first 180 runs shared CPUs 0 to 5 between three parallel lanes; the last 60 used two CPUs for each lane.

This is **no measure of the distance between the worlds**. It shows what a loaded host does:

- No scenario had the same verdicts in its four runs as in `sil` (timing rules left out).
- The state sequence matched `sil` in all four runs of no scenario; `legacy-hil-042` matched in 3 of 4.
  Most runs ended in SHUTDOWN (INIT then SHUTDOWN, or INIT, RUN, SHUTDOWN): late heartbeats opened the relay.
- Rules that failed in real time only, by runs: `state_reached` 215, `signal_range` 34, `e2e_protection` 34,
  `state_kept` 16, `dtc_seen` 10, heartbeat loss reactions 22, `no_dtc` 8, `frame_seen` 7.
- Spread between the four runs of one scenario is as large as the difference to `sil` (reaction times from
  0.2 s to 20 s), so no difference can be attributed to the engine, a model or the firmware.

### `sil` side, for the next comparison

47 of 62 pass, 15 fail. These are lockstep results and do not depend on real time:

| Failing rule | Scenarios |
|---|---|
| `brake_with_open_relay` | `estop-while-driving`, `motor-overcurrent`, `fzc-heartbeat-loss`, sil-003, sil-007, sil-012, sil-015 |
| heartbeat loss reaction after 129.5 to 129.7 ms (limit 100 ms) | sil-004, sil-005, sil-009, hil-062, pil-004, `fzc-heartbeat-loss` |
| `state_reached` / `frame_seen` / `signal_range` | sil-003, sil-004, sil-009, sil-013, sil-015, hil-024, hil-025, hil-062, pil-004 |

Reaction times in `sil`, from the first action of a scenario to relay open and to the first state of limp or
worse: `plant.overcurrent` 101 and 110 ms; `bus.drop` of a heartbeat 201 and 210 ms; `node.kill` of FZC 101
and 110 ms; `node.restart` 100 ms to relay open. Real time values: not measured validly.

## For which questions is simulated time a valid stand-in?

| Question | Stand-in? | Basis |
|---|---|---|
| Which states a fault-free start goes through, and when RUN is reached | Yes, within 40 ms | counted runs, real time scheduling |
| Median message periods | Yes, within 3 % | counted runs |
| Which messages are sent and which slow values they carry, at idle | Yes, within noise | one `xil compare`; counters and CRCs excluded |
| Worst-case intervals, jitter, `cycle_time` and heartbeat timing | **No** | real time has single gaps of 13 to 61 ms that `sil` never has |
| Behaviour when the host or a task stalls, races between ECUs | **No** | `sil` has no computation time; a stalled host opens the relay |
| Order and time of start-up of the ECUs | **No** | process start adds 15 to 70 ms |
| Reactions to injected faults (relay, state), reaction times | **Not known** | no counted real time run |
| Driving, long runs, UDS, E2E corruption, restarts | **Not known** | no counted real time run |
| Real target timing | **No** | both worlds are host programs; neither models the board |

## Open

- Repeat the three passes of the 60 scenarios on a host that is otherwise idle. About 20 minutes with three
  lanes. Until then XP-63 stays open.
- Check that three parallel lanes do not disturb each other (compare with one lane).
- Decide on the late-interval property above; try the first-in first-out policy.
- The engine marks a run by p99 only: runs with single gaps of 60 ms are not marked. A second limit on the
  largest lateness would catch part of these, but ECU stalls do not show in the engine's own lateness.
