# Third independent review (XP-70, GX-3): drive chain firmware

Reviewed: `git diff 9f5529ea^ 4328ceca` for `firmware`, `model`, the DBC and the generators, against `docs/safety` and
`docs/aspice/software/sw-requirements`. All line numbers are those of `4328ceca`. The work tree had later changes of
other writers during the review; they were not reviewed.

## Verdicts

| Part | Verdict |
|---|---|
| (a) Transmit path | **Not accepted.** The FDCAN driver can lose a completion and then never send that identifier again, heartbeats included (T1). |
| (b) Relay interlock and reset latch | **Accept in the simulation, not on the target.** No way found to close a latched relay. By reading, a TMS570 reads every power-on as a reset and never closes it (T2). |
| (c) Obstacle braking | **Not accepted.** During a lidar stop a stuck brake servo can stay unnoticed without limit (T3). A mostly failing lidar raises no reaction (T4). |
| (d) Pedal, derating, E-stop default, stall | **Accept with fixes** (T5, T6, T12). |

## Findings

| Id | Severity | Where | Concrete failure | Proposed fix | Answer |
|---|---|---|---|---|---|
| T1 | critical | `firmware/platform/stm32/src/Can_Hw_STM32.c:225-235` | The FDCAN may finish a buffer after `can_tx_reap` and before the next add. The add takes that free buffer (M_CAN puts the put index on the lowest free one) and overwrites `can_hw_tx_id`, and `TXBTO` is cleared. The old completion is never reported, so `Can` keeps the old identifier "in the hardware" for ever (limit 1 per identifier) and loses one of three places. Harness with the real `Can.c` and `Can_Hw_STM32.c` on the fake HAL, one such event: heartbeat 0x010 written 1001 times, reached the hardware once. The bxCAN driver has the needed guard (`can_hw_tx_busy`), FDCAN has not. | Never overwrite a buffer whose completion is not reported: when the new buffer is already marked busy, keep the old identifier in a "done, sent" slot for `Can_Hw_TxDone`. Test: completion inside the add. | |
| T2 | critical (fails closed) | `firmware/platform/tms570/src/sc_hw_tms570.c:878`; `ecu/sc/halcogen/source/HL_sys_startup.c:113`, `HL_system.c:477` | `sc_startup.S` goes to `_c_int00`, and `Makefile.tms570` links the HALCoGen startup. `getResetSource()` writes `SYSESR = 0xFFFF` on a power-on, before `main`. `hw_reset_is_power_on()` then reads `PORST = 0`, so `SC_Relay_LatchAfterReset` runs on every power-on: relay open, reason 11, no drive. R18 asks to check that nothing reads `SYSESR` first; the startup does. By reading, not run on a board. | Keep the cause the startup read (user code section, in a register or a no-init section: `_memInit_` clears RAM) and ask that. Test on a board: power-on, watchdog reset. | |
| T3 | critical | `firmware/ecu/fzc/src/Swc_Brake.c:396-401`, `157-160` | Each change of the applied command during a lidar episode restarts 10 cycles without any feedback check and clears the debounce. Servo stuck at 0, braking zone, driver command 60/61 changing every 100 ms: no fault in 3000 cycles (30 s), brake force never arrives. Without the lidar zone the same input faults at cycle 2. The episode also stays open after the obstacle is gone while the command is not 0: after one stop, 60 s of changing command, no fault. SSR-FZC-008 asks 30 ms; R22 claims 200 ms. | Do not restart the dead time while the model is already travelling; give the whole episode one deadline; end the episode when model and command meet. Tests: moving command, stuck servo. | |
| T4 | major | `firmware/ecu/fzc/src/Swc_Lidar.c:410-416`, `429-433` | One good frame resets the fault confirmation and the 2 s degradation counter. Pattern two weak-signal frames, one good far frame, for 10 s: zone stays CLEAR, no brake, no degradation request, while the published distance is 0 and the status is "fault". SSR-FZC-014 asks for 0 cm and the emergency reaction on any lidar fault. A sensor that is bad two thirds of the time is trusted. | Count faults in a window (up on a fault, slowly down on a good frame) instead of "consecutive", for both counters. Record the 3-call delay in SSR-FZC-014. | |
| T5 | major | `firmware/ecu/cvc/src/Swc_Pedal.c:275`, `512` | A stuck sensor is reported once (`StuckFired`), so the zero-torque latch clears after 50 cycles while the sensor is still stuck. Sensor 1 frozen at 8000, sensor 2 eased to 7300: torque 0 at cycle 100, torque 47 again at cycle 149, and it stays. SWR-CVC-006 and SSR-CVC-006 keep zero torque while the fault is present. The one-shot is older than this change; the rewrite keeps it. | Keep the fault active while the stuck condition holds; end it only when the stuck sensor moves. | |
| T6 | minor | `firmware/ecu/cvc/src/Swc_Pedal.c:263-283` | "Other sensor moved" and "own sensor did not move" use the same 10 counts. A pedal nudged so that sensor 1 moves 10 and sensor 2 moves 11 (0.07 % of travel), then held: STUCK after 1 s, zero torque. | Ask for clearly more movement of the other sensor (for example several times the noise band) before counting. | |
| T7 | major (tests) | `firmware/bsw/test/test_Can_TxPath_asild.c`, `test_Can_asild.c` | Nine `Can.c` mutations pass the three `Can` test files. Among them: the lowest identifier no longer goes first (`:best` choice), an aborted old frame overwrites newer waiting data, a queued frame may overtake an older one of its identifier (`Can.c:190` removed), abort may take the place of a higher priority frame or of a safety frame when a place is free, the queue limit of 32 removed. | One test per item. | |
| T8 | major (tests) | `firmware/ecu/fzc/test/test_Swc_Lidar_asilc.c` | Eight `Swc_Lidar` mutations pass. The median can be the last reading or follow one low spike (`Swc_Lidar.c:235`, `return c`), so "one bad reading never brakes" (SG-005) is unguarded; also no hysteresis, release counter not reset by a near reading or by a new fault, fault counter not reset by a good frame. | Tests: one near spike, one far spike while near, noisy release, fault during release. | |
| T9 | major (tests) | `firmware/ecu/sc/src/sc_relay.c:86`, `sc_heartbeat.c:199-201` | The relay closes in the tests with the motor current check removed, and with `hb_timed_out` or `hb_content_fault` removed from `SC_Heartbeat_IsAllAlive`. These are conditions of the start interlock. | Test: current above 500 mA keeps the relay open; content fault keeps it open. | |
| T10 | major (tests) | `firmware/bsw/services/Com/src/Com.c:811` | The alive counter reuse on the cyclic send path can be removed; `test_Com_E2eReuse_asild` and `test/unit/bsw/test_Com_asild.c` (38 of 38) pass. | Test `Com_MainFunction_Tx` with a waiting frame. | |
| T11 | minor | `firmware/bsw/test/test_Can_asild.c:343` | `test_Can_Write_tx_full_returns_busy` fails at `4328ceca` (33 tests, 1 failure: expected `CAN_BUSY`, got `CAN_OK`). The new driver keeps the frame; the test was not updated. | Update the test to the new contract (accepted, sent later). | |
| T12 | minor | `firmware/ecu/cvc/src/Swc_VehicleState.c:557`, `891` | A lost `Motor_Temperature` is read as 100 % derating. A CVC that is DEGRADED for 75 % then clears to RUN and asks full torque while the RZC still derates (the false relay kill of R17). By reading. | Hold the last derating over a timeout. | |

## What held under test

- Unit tests at `4328ceca`, target timing: Lidar 48, lidar stand-in 4, Brake 58, FzcSafety 23, Buzzer 21, FZC main 7,
  SC start interlock 6, relay 25, relay status 3, SC POSIX 13, Pedal 46, VehicleState 64, Can TxPath 10, Can POSIX 33,
  Can STM32 3, Com E2E reuse 3, Com (`test/unit/bsw`) 38: all pass. Can: 32 of 33 (T11).
- 57 mutations, 31 noticed, 26 not (`Can` 9, `Com` 1, relay and heartbeat 5, lidar 8, pedal 2, vehicle state 1; T7 to
  T10). Two of the 5 SC survivors (killed latch and self-test in `SC_Relay_TryEnergize`) are covered a second time by
  other code, so no failure follows from them.
- Noticed: safety place kept, abort on a full hardware, put-back of an aborted frame, per-identifier queue limit,
  buffers cleared at restart, counter reuse on the triggered path, safe value over the deadline, kill reason 11,
  heartbeat age, plausibility armed at the close, higher of the two brake requests, fault zone brakes and cuts off,
  travel model, rail detection, stuck check of sensor 2, thermal latch.
- Relay: every kill trigger runs before `SC_Relay_TryEnergize` in the same cycle and latches, so no way was found to
  close after a kill. The heartbeat monitor still waiting for its own grace (5 s on the target) after the close is as
  R18 states it and is not listed again.
- Lidar: frames that stop give the fault zone after 120 ms. No arithmetic overflow found that changes a reaction.
- Brake: a steady command with a stuck servo in a lidar stop is found (cycle 14, target debounce).
- E-stop safe value: the E-stop deadline is 30 ms, so it may clear the slot for one cycle before the third bad frame
  sets the safe value 1. No effect found, the brake latch holds.

## Not checked

- No `xil` world or scenario was run and no FZC program was built; part (c) rests on unit harnesses.
- Nothing ran on a board. T1 assumes the M_CAN put index rule; T2 is by reading only.
- `Can_Hw_STM32F4.c` and `Can_Qnx.c` were read, not tested; no concurrency test with real interrupts on bxCAN.
- Waiting frames that survive a bus-off (kept as before this change) were not traced to a failure.
- `firmware/bsw/test/test_Com_asild.c` does not build with `firmware/bsw/Makefile` (warnings, then missing link
  inputs); whether that is older than this change was not checked. The CI copy was used.
- Generators, ARXML, DBC, `Main_TickSupervision`, `Swc_TempMonitor` and the RZC side were read in part or not at all.
  No MISRA or WCET.
- Harnesses and the mutation script are outside the repository (`~/.cache/xil/review70b`).
