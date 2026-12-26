# Driver steering and service brake: tests, reaction times and campaign (XP51-08)

The driver steers and brakes through the ECUs in every software world. This report has the test layers of
`docs/plans/plan-driver-steer-brake.md`, the measured reaction times and the first campaign with the new inputs. All
layers pass, all reaction times are inside their limits, and the campaign found no defect in the firmware.

## Test layers

| Layer | What runs | Result |
|---|---|---|
| 1 unit | CVC: 20 programs, 465 tests; FZC: 15 programs, 350 tests (`Makefile.posix TARGET=cvc test`, `TARGET=fzc test`) | all pass |
| 1 planted faults | 38 small faults in `Swc_DriverInput`, `Swc_CvcCom`, `Swc_Pedal`, `Swc_VehicleState` and the brake test, one at a time | 36 found; the other two change nothing that can be seen |
| 2 module | `test_int_DriverInput_asild`: `Swc_DriverInput` with the real `IoHwAb` over a stubbed SPI bus, one sensor behind each chip select | 3 pass (part of the 465) |
| 3 BSW integration | `test/framework`: 11 programs with the real `Com`, `PduR`, `CanIf`, `E2E`, `Rte`, `Dem`, `WdgM` | 60 pass |
| 4 one ECU | `xil/tests/test_driver_input.py`: the CVC program alone gets sensor values and tells them on 0x104 | 2 pass |
| 5 two ECUs | the same file: CVC and FZC, the command reaches the servo, each lost command is a fault of the FZC | 2 pass |
| 6 full system | all seven programs in lockstep: 24 scenarios of `scenarios/basic` | all pass |
| all | `xil/tests` on Linux with all programs: 1195 pass, 15 skipped | 9 of the skipped need Godot and pass on Windows (37 tests of `test_godot_plant.py`), 4 need Renode, 2 the programs with edge counters in their default folder |
| 6 full system, Godot | the driver scenarios with the Godot car: drive, turn and brake, brake against the accelerator, input faults, lost command, emergency stop in a turn, wheel up to the limit | 9 pass; the car turns to both sides and stops |

- Layer 3 did not build before this work: `CanIf` calls `CanSM` and the old make file did not know it. It is part of the CI now.
- Layer 3 has the real modules with a test configuration, not the configuration of the CVC and the FZC. Frames 0x102 and
  0x103 with their real configuration are covered by layers 5 and 6.
- The Docker SIL of layer 6 was not run.

## Reaction times

60 runs for each row with all seven programs. The moment of the fault and the start of each ECU inside its 10 ms cycle were
random. The time counts from the fault at the sensor to the frame on the bus, or to the brake at the wheel.

| Event | Reaction | Smallest | Median | Largest | Limit |
|---|---|---|---|---|---|
| one steering sensor silent | SAFE_STOP | 10.7 ms | 15.1 ms | 20.5 ms | 100 ms (TSR-054) |
| | brake command 100 percent | 21.3 ms | 25.6 ms | 31.1 ms | |
| | torque request 0 | 20.9 ms | 25.1 ms | 30.7 ms | |
| steering sensors 10 degrees apart | SAFE_STOP | 10.4 ms | 15.6 ms | 20.5 ms | 100 ms (TSR-054) |
| steering sensor silent in every second cycle | SAFE_STOP | 40.6 ms | 45.2 ms | 49.8 ms | 50 ms to confirm, then 100 ms |
| one brake sensor silent | DEGRADED | 10.6 ms | 15.4 ms | 20.2 ms | 50 ms (TSR-055) |
| both brake sensors silent | SAFE_STOP | 10.7 ms | 15.6 ms | 20.5 ms | 50 ms (TSR-055) |
| | brake command 100 percent | 21.3 ms | 26.4 ms | 31.0 ms | |
| driver brakes from 0 to 60 percent | brake command 60 percent | 11.2 ms | 16.8 ms | 21.2 ms | 50 ms (SG-004) |
| | torque request 0 | 0.7 ms | 6.2 ms | 10.6 ms | 50 ms |
| | 59 percent at the wheel | 306 ms | 317 ms | 327 ms | way of the servo, 200 percent a second |
| `Brake_Command` lost at 30 percent, from the last frame | brake rises | 82 ms | 92 ms | 106 ms | 110 ms (TSR-017) |
| | 99 percent at the wheel | 422 ms | 432 ms | 446 ms | 110 ms and the way of the servo |

The times are those of simulated programs. A real SPI transfer, the sensor filter and a loaded processor come on top.

## Campaign

Three runs of the explorer on 2026-12-26 with commit `2334fccb` and 20 workers. Its action space has the wheel, the brake
pedal and the three sensor faults of both inputs.

| Campaign | World | Runs | Simulated hours | Signatures | Coverage at the end |
|---|---|---|---|---|---|
| x001-sil | `sil.yaml`, seed 511, 14 min | 1670 | 6.5 | 4 | 646 |
| x001-edges | `sil.yaml`, code edges, 8 futures, seed 512, 9 min | 1968 | 4.0 | 3 | 19892 |
| x001-races | `sil-races.yaml`, seed 513, 7 min | 933 | 3.9 | 4 | 547 |

4571 runs, 14.4 simulated hours, no defect in the firmware. `obstacle_braking` and `obstacle_braking_force` are the accepted
risk of a lidar that reads too far. The five other signatures were rules. Each has a test that failed before:

| Signature | What was wrong |
|---|---|
| `no_unrequested_brake_command` | Every `Vehicle_State` was lost and the CVC braked in SAFE_STOP. The rule still saw RUN. Both messages with the mode count now. |
| `brake_input_fault_reaction` | The CVC was stopped at the moment of the sensor fault. What a silent CVC asks for is judged by `cvc_heartbeat_loss`. |
| `steering_rate_in_degraded` | Every `Vehicle_State` was corrupted, which hid the way back to RUN, where the wheel may turn faster. |
| `brake_cuts_torque` | A `Torque_Request` from before the braking left the queue at the end of a bus flood. |
| `cycle_time:SC_Status` | A Safety Controller that starts again closes the relay, finds the fault and opens it 40 ms later. It tells each change at once (SD-01). The Exploration Nightly on `main` of the same day failed for this reason, too. |

The rate limits of the steering also left many runs undecided, because the vehicle is in DEGRADED and LIMP for one cycle on
its way to SAFE_STOP. They have nothing to judge there now.

**Replay**: all 2894 kept scenarios of c001 to x001 ran again with the final programs and rules: 2327 pass, 532 are
inconclusive, 28 fail and 7 are refused. 23 of the failures are accepted risks on the known list: a current sensor that
reads low (10), motor temperature sensors that read low (7), a lidar that reads too far (5) or too near (1). The other 5
(`signal_range`) are scenarios whose own expectation no longer fits after shrinking, and the refused ones are injections
without a period; both are explained in `campaign-002.md`.

### Two more campaigns after the merge

The Exploration Nightly on `main` failed again on 2026-12-26, on `derating_degrades_state`: 60 ms of heat, which falls
between two readings of the RZC (every 100 ms). Campaigns x002 (commit `8fdc0f97`, seeds 621 and 622) and x003 (seeds
731 to 733) then looked for more of this kind.

| Campaign | Runs | Simulated hours | New signatures |
|---|---|---|---|
| x002-sil, x002-races | 2449 | 8.8 | 2 |
| x003-sil, x003-races, x003-edges | 3149 | 8.8 | 1 |

No defect in the firmware. All were rules, and each has a test that failed before:

- `derating_degrades_state`, `overtemperature_cutoff`: the heat has to last 100 ms. Measured with 30 runs for each duration:
  from there on it is always seen, and the state follows within 209 ms.
- `steering_held_in_safe_state`: the car had just jerked from standstill, and the CVC hears the speed every 100 ms. The rule
  counts from the speed it was told. A CVC built to centre the steering of a rolling car still fails it.
- `lost_brake_command_full` and the force rules for obstacles: a servo that was stuck or had no supply needs its stroke
  afterwards.

## Limits

- No board, no HIL, no STM32 or TMS570 build, no MISRA run. The four sensors are not bought (D1), and target builds have
  `CVC_DRIVER_INPUT_FITTED` FALSE.
- Two sensors that are wrong in the same way are not found, and the Safety Controller does not watch the driver input
  (accepted, SD-29, D5, DFA CCF-007).
- One bad sample in three or fewer is not reported (TSR-053).
- The stuck check of the accelerator (SSR-CVC-004) can take the torque away for a small drift at a steady pedal. This is the
  safe side and approved text, so it was left (`docs/platform/reviews/XP-51.md`).
