# Drive chain: why the vehicle stopped 0.3 s after the pedal (XP-05)

With production timing the unmodified ECU programs lost the safety relay at 7.5 s, left RUN at 8.0 s and never moved.
With the fixes below the vehicle drives. One scenario still fails on a generator input (see "Open"), and one
reaction rule still fails for a true reason.

## Result in the simulated world

| Scenario | Before | After |
|---|---|---|
| start-and-idle | pass `9f81f493c8` | pass `0b6ca04f62` |
| drive-and-coast | fail `5bd7ec8025` | fail `21981cc36b`: relay opens 0.1 s after pedal release (O1) |
| estop-while-driving | fail `21e6ca4339` | pass `aed2c7d425` |
| fzc-heartbeat-loss | fail `57c17bf65e` | fail `a243ef2639`: only the 100 ms rule (O2) |
| motor-overcurrent | fail `3ae1c9844a` | pass `9f2aa1e6a5` |

Two runs after the change gave the same hashes. With `Motor_Current` sent every 10 ms in a throw-away copy of the
generated configuration, drive-and-coast had no failure except the cycle-time rule, which reads the same DBC value.

## Fixed

"Real boards": the STM32 `Dio` and `Pwm` port functions are still stubs, so no change here drives a pin on a board.

| Defect | Requirement | Cause (before) | Fix | Test | Effect in the world | Real boards |
|---|---|---|---|---|---|---|
| FZC and RZC drivers never initialised | SWR-RZC-001, SWR-FZC-009 | `rzc/src/main.c:428`, `fzc/src/main.c:511`: no `Pwm_Init`, `Dio_Init` | initialise both before `IoHwAb_Init` | `test_rzc_main_qm`, `test_fzc_main_qm` | enable pins and duty reach the plant | yes, but the port stubs still block the pins |
| Both RZC direction outputs on channel 0 | SWR-RZC-015 | `rzc/src/main.c:144`: fields left at 0 | logical channels 1 and 2 | `test_rzc_main_qm` | none (the world reads the direction variable) | see O6 |
| Torque byte of 0x100 always 0; SC opens the relay | SWR-CVC-011, SWR-SC-007 | `Swc_CvcCom.c:141`: `Com` reloads each signal from its RTE slot, which nobody writes | write the slot | `test_Swc_CvcCom_asild` | relay stays closed while driving | yes |
| Safe-state brake command never sent (also E-stop source, ECU id, steering) | SWR-CVC-017, -019, -020 | `Swc_CvcCom.c:166`, `:178`: same cause | write the slots | `test_Swc_CvcCom_asild` | the FZC receives brake 100 in SAFE_STOP and SHUTDOWN | yes |
| A steady pedal counted as a lost command | SWR-RZC-016 | `Swc_Motor.c:301`: judged by a change of value | `Com` reception status of `Torque_Request` and its E2E alive counter; 100 ms; five consecutive valid commands to recover | `test_Swc_Motor_asild` | torque held | yes |
| RZC latches "CAN lost" with a healthy bus | SWR-RZC-024 | `Swc_RzcSafety.c:195`: counter reset only by `Swc_RzcCom_Receive`, which is never scheduled | reset while a periodic message is inside its deadline | `test_Swc_RzcSafety_asild` | enable pins stay on, watchdog fed | yes |
| Alive supervision expires at 0.4 s on CVC, FZC, RZC (trouble code 0x0100) | SWR-BSW-021 | `wdgm_se_config` in the three `main.c`: exactly one checkpoint per 100 ms, a 10 ms runnable gives ten | window from the runnable period | `test_cvc_main_qm`, `test_fzc_main_qm`, `test_rzc_main_qm` | no code at start | yes: without the fix the watchdog is no longer fed |
| `SC_Status` says "energised" after the relay opened | SWR-SC-030, SG-008 | `sc_relay.c:206`: POSIX and HIL builds hid every kill except E-stop and creep, also from the SC state machine | report the latch on every platform | `test_sc_relay_status_asild` | status agrees; the CVC goes to SHUTDOWN after any SC kill | no (target build never had it) |
| CAN filter: three identifiers passed as 24 bytes | SWR-BCM-001 | `Swc_BcmCan.c:232`: read past the array | three identifier and mask pairs | `test_Swc_BcmCan_qm` | BCM receives only its three identifiers | POSIX program only |

Unit tests of CVC, FZC, RZC, SC and BCM: before, 980 tests in 58 programs, no failure; the new tests failed against
the unchanged code; after, 999 tests in 62 programs, no failure. In `test_Swc_Motor_asild` the four timeout tests
simulated a lost command by an unchanged value; they now stop the reception. STM32: `main.c`, `Pwm`, `Dio` and the two
changed RZC components compile without warnings; a link was not possible (HAL sources are not in the repository).

## Open

| Id | Finding | Where the decision or fix belongs |
|---|---|---|
| O1 | `Motor_Current` (0x301) is sent every 100 ms. SWR-RZC-007, TSR-007 and the message matrix require 10 ms. The SC compares a 10 ms torque with a 100 ms old current and trips 50 ms after pedal release. | `gateway/taktflow_vehicle.dbc:446` `GenMsgCycleTime` 100 (its own comment says 10 ms), generated into `Com_Cfg_Rzc.c:623`. Correct the DBC and generate again. |
| O2 | FZC heartbeat loss: no safe state within 100 ms. The SC needs 100 ms plus 30 ms confirmation; SWR-CVC-022 gives the CVC 200 ms and asks for DEGRADED. | Safety owner: shorten the SC or CVC detection, or change the fault-tolerant time of SG-008. The rule stays. |
| O3 | Byte 4 of 0x100: SWR-CVC-008/-009/-011 call it a torque limit (100 % in RUN), SWR-SC-007 reads it as the torque request. The CVC sends the request, which the SC needs. | Safety owner: rename the signal, or give the SC the request from 0x101. |
| O4 | FZC brake: a step to 100 % is reported as a PWM fault after 30 ms, while the servo still travels. SWR-FZC-009 asks to measure the output pulse; the code compares with the lever position. | Safety owner: pulse capture, or a travel model in the comparison. Appears in the world after SHUTDOWN. |
| O5 | FZC steering and brake command timeout can never expire: `Rte_Read` always succeeds (`Swc_Brake.c:184`, same pattern in `Swc_Steering.c`). | Product fix with the reception status (SWR-FZC-011); not needed to drive, not changed here. |
| O6 | Actuator units do not match the drivers: brake 0..100 and steering in microseconds are written as duty (full scale 0x8000); motor duty is scaled to 10000. The motor bridge has two PWM inputs (PA8, PA9), `IoHwAb` models one PWM and two direction pins, so "reverse" would drive the forward input. | Matters as soon as the STM32 `Pwm` port is written. Needs `IoHwAb`, the FZC components and the world wiring together. |
| O7 | Zero-current calibration expects ADC counts (2048 ± 200) and gets a converted value, so it fails at every start; the required motor lock on failure is not implemented (SWR-RZC-008). | `IoHwAb` needs a raw read; then implement the lock. |
| O8 | `Swc_RzcCom_Receive` and `Swc_RzcCom_TransmitSchedule` are not in the generated runnable table; `Motor_Current` direction and enable and the `Motor_Status` torque echo stay 0. `Swc_RzcSafety` runs every 100 ms but counts for 10 ms, so CAN silence takes about 2 s, not 200 ms. | Generator input (runnable list and period). |
| O9 | Also lost like the torque byte: speed limit of 0x100 (never computed), FZC fault type of 0x210, BCM heartbeat id and alive counter. | Product fixes, not needed to drive. |
| O10 | `WdgM` reports its expiry as event 15, which each ECU maps to another meaning. | BSW and configuration. |
| O11 | `xil/tests/test_lockstep.py::test_fault_memory_of_one_run_is_invisible_to_the_next` now fails: the only faults it stored were the 0x0100 codes of the supervision defect. | The test needs a real fault, for example a lost sensor. |
| O12 | Legacy SIL scenarios that expect SAFE_STOP after an SC kill may now see SHUTDOWN, as the target does. Not run here. | Review with the legacy scenarios. |
