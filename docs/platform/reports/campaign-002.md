# Campaign 002: the vehicle after the safety decisions (SDP-09)

Four campaigns (c006 to c009) on 2026-12-25 and 2026-12-26 with the firmware, the rules and the vehicle model of
`docs/safety/design/safety-decisions.md`. The campaigns and the replay of old scenarios found four more defects in the
firmware, ten places where a rule judged wrongly and two accepted risks that the design had not named. All are fixed or
written down. The last one, c009, found no defect in the firmware: four of its five signatures were rules, the fifth is
an accepted risk.

## Runs

| Campaign | World | Commit | Runs | Simulated hours | Speed | Signatures | Coverage at the end |
|---|---|---|---|---|---|---|---|
| c006-sil | `sil.yaml`, 12 min | `6b0a7dae` | 1086 | 5.0 | 22 x | 5 | 554 |
| c006-edges | `sil.yaml`, code edges, 8 futures, 10 min | `6b0a7dae` | 2276 | 4.3 | 23 x | 5 | 22448 |
| c006-races | `sil-races.yaml` (shifted starts), 8 min | `6b0a7dae` | 1019 | 3.9 | 29 x | 3 | 506 |
| c007-sil | `sil.yaml`, seed 701, 12 min | `46e06d0e` | 1820 | 6.0 | 29 x | 2 | 720 |
| c007-edges | `sil.yaml`, code edges, 8 futures, seed 702, 10 min | `46e06d0e` | 2524 | 4.3 | 24 x | 1 | 22837 |
| c007-races | `sil-races.yaml`, seed 703, 8 min | `46e06d0e` | 1194 | 3.9 | 28 x | 1 | 541 |
| c008-sil | `sil.yaml`, 12 min | `97ebadc8` | 1219 | 4.6 | 22 x | 4 | 622 |
| c008-edges | `sil.yaml`, code edges, 8 futures | `97ebadc8` | 1979 | 3.1 | 25 x | 1 | 21102 |
| c009-sil | `sil.yaml`, seed 901, 10 min | `7a809d59` | 1350 | 4.8 | 26 x | 2 | 625 |
| c009-edges | `sil.yaml`, code edges, 8 futures, seed 902, 8 min | `7a809d59` | 2396 | 4.4 | 22 x | 2 | 22092 |
| c009-races | `sil-races.yaml`, seed 903, 6 min | `7a809d59` | 933 | 3.7 | 36 x | 1 | 600 |

- 20 workers on a computer with 24 threads. The commands are those of `campaign-001.md`.
- c008-races was stopped early, because SD-43 had changed the programs.
- About a tenth of the runs is inconclusive: the scenario ends before a rule can judge.

## Firmware: fixed

| Signatures | Cause | Fix | Scenario or test |
|---|---|---|---|
| `brake_with_open_relay`, `brake_with_silent_sc` (c007) | The CVC restarts while the vehicle rolls. The FZC had braked for the lost command; the CVC asked for brake 0 from INIT and the FZC let go. The relay was open, so INIT never ended. | SD-41, R45: the CVC asks for full brake in INIT | `brake-released-by-a-restarted-cvc` |
| `brake_with_open_relay` (replay of c003) | The FZC restarts while a flood keeps every `Brake_Command` off the bus. Its timeout began only with the first command, so it never braked. | SD-42, R46: full brake from its start until the first valid command | `brake-open-until-the-first-command` |
| `no_collision` (c008) | `Lidar_Distance` is lost on the bus. The FZC brakes for the obstacle, the CVC does not know and keeps the torque: collision at 1.6 m/s. | SD-43: the CVC takes a brake above its own command as the braking zone. The vehicle now stops 13 to 51 cm in front of the obstacle. | `obstacle-behind-a-lost-lidar-message` |
| `state_transitions:RUN>LIMP` (c006) | With two causes in one cycle DEGRADED and LIMP came in the same frame, so nobody saw DEGRADED. | LIMP needs a cycle that told DEGRADED (SD-13) | unit test |

Two independent reviews found more, among them a wrong motor speed that shortens the braking distance and a steering
sensor that fails two of three readings: `docs/platform/reviews/safety-decisions.md`.

## Rules: corrected

| Signatures | What was wrong |
|---|---|
| `uncommanded_current` (c006, c007) | The limit of 40 ms, later 45 ms, counted from the first cycle that sees the current. That cycle comes up to 10 ms after the current. The limit is the 50 ms of SG-001 now. Measured over 384 combinations of moment, start and clock: 30 to 50 ms, never more. |
| `torque_after_obstacle` (c006) | A pedal nobody had pressed counted as not released. |
| `no_collision`, `obstacle_braking_force`, `obstacle_emergency_force` (c006) | A brake that had no supply for a while explains a collision that comes up to 1.5 s later. |
| `brake_with_open_relay`, `brake_with_silent_sc` (c006) | An FZC that is down cannot brake (accepted risk). It is set aside only while it is down, and judged again 200 ms after its start. |

| `brake_in_safe_state` (c008) | An FZC that is down cannot brake (accepted risk); this rule did not know it yet. |
| `torque_after_obstacle` (c008) | A replayed `Torque_Request` says nothing about the CVC. That the RZC does not follow it is judged by `no_torque_in_safe_state`. |
| `overtemperature_cutoff` (c009) | A creep of 800 mA is stopped by the Safety Controller only. With that one frozen, too, there are two faults: its watchdog opens the relay, 10 ms after the limit of the rule. |
| `node_outage:CVC` (c009) | A CVC that is frozen while it starts needs the rest of its start afterwards. Only the freeze was counted. |
| `no_brake_without_command` (c009) | The vehicle stood 62 cm in front of the obstacle, 2 cm behind the line where the FZC lets go. The noise of the lidar held the brake for one more second. The rule allows 4 cm of noise now. |
| `obstacle_braking_force` (c009) | The servo had no supply for 300 ms and reached 48 instead of 49 percent in time. It gets the time of its way after the supply is back. |

Nine runs of c006-sil stopped because the database of the explorer was locked. They are no findings and did not come again.

## Accepted risks that showed

- `no_brake_without_command` (c007-races): a lidar that reads 8 m too near brakes for an obstacle that is not there. New row
  in section 5 of the design and on the known list, scenario `lidar-reads-too-near`. The vehicle stops, which is the safe side.
- `derating_degrades_state` (c008-edges): both motor temperature sensors read too low, so nobody sees the heat. New row in
  section 5 and on the known list, scenario `temperature-sensors-read-too-low`.
- `uncommanded_current` with a current sensor that reads low, and the obstacle rules with a lidar that reads too far: as in
  section 5 of the design.

## Replay of old scenarios

All 2816 kept scenarios of c001 to c008 ran again on the final programs (commit `7a809d59`): 2362 pass, 427 are
inconclusive, 20 fail and 7 are refused. No failure is new. The 28 kept scenarios of c009 ran
again with the corrected rules; only `derating_degrades_state` (6, accepted risk) is left.


| Signature | Runs | Why |
|---|---|---|
| `uncommanded_current` | 10 | current sensor reads low, accepted risk |
| `obstacle_braking` and the three rules that follow from it | 3 | lidar reads too far, accepted risk |
| `no_brake_without_command` | 1 | lidar reads too near, accepted risk |
| `derating_degrades_state` | 1 | both motor temperature sensors read too low, accepted risk |
| `signal_range:truth.speed_mps` | 5 | the scenario's own expectation does not fit any more after shrinking |
| refused before the run | 7 | `bus.inject` with a duration and no period, not accepted since c003 |

Before SD-42 `brake_with_open_relay` failed in 1 of them, before SD-41 in 14 and `brake_with_silent_sc` in 11.

## Distance left in front of an obstacle

The design accepts a brake servo at half its speed and a slope below 6 percent. This was run for four speeds each; the
obstacle appears 8 m ahead.

| Case | Distance left | Rule that fails |
|---|---|---|
| healthy servo, flat | 0.45 to 2.32 m | none |
| servo at half speed, flat | 0.28 to 2.32 m | `obstacle_braking_force` from 1.8 m/s on: the force comes too late |
| healthy servo, 3 percent downhill | 0.32 to 0.48 m | none |
| healthy servo, 5.9 percent downhill | 0.12 to 0.18 m | none |

The vehicle never touched the obstacle. The text of section 5 holds: a slow servo costs distance, and from 6 percent on
nothing is promised.

## Shifted starts and pedal releases

- 80 shifted starts (`drive-and-coast`, start offset up to 10 ms, 40 of them with 0.1 ms jitter): no failure, the relay stays
  closed.
- 400 pedal releases (`drive-and-coast`, start offset up to 10 ms, 0.1 ms jitter): no failure. The current check never opened
  the relay on a sharp release (answer A5 of the review).

## Legacy scenarios

Six old scenarios fail by decision. They failed with the firmware before the decisions too.

| Scenario | What it asks | Why it does not get it |
|---|---|---|
| `legacy-pil-004-cvc-heartbeat-loss` | DEGRADED | SAFE_STOP (SG-008) |
| `legacy-sil-004-can-busoff-fzc` | `Brake_Status` of an FZC that was stopped | the FZC is off |
| `legacy-hil-062-selftest-startup` | RUN after a restart of the CVC alone | the relay stays open until all units had a power cycle (SD-12, SD-17) |
| `legacy-sil-009-e2e-corruption` | RUN again | as above |
| `legacy-sil-013-recovery-from-safe` | RUN again | as above |
| `legacy-sil-015-power-cycle` | RUN after a restart of single units | as above |

`legacy-sil-005-watchdog-timeout-cvc` is inconclusive: its rules find nothing to judge.

## Limits

- Simulated time on a PC. No board, no real bus, no STM32 or TMS570 build, no MISRA run, no Docker SIL.
- The motor current of the model follows the request at once. What a real motor does to the current checks of the Safety
  Controller is not shown here (design 3.3).
- On the STM32 the check against shoot-through does nothing yet, its port cannot read outputs.
- Coverage still grows slowly at the end of each campaign. The nightly run goes on.
