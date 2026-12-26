# Drive chain: why the vehicle stopped 0.3 s after the pedal (XP-05)

With production timing the unmodified ECU programs lost the safety relay at 7.5 s, left RUN at 8.0 s and never moved.
With the fixes below the vehicle drives. One reaction rule still fails for a true reason (O2).

## Result with the set round3 (target timing in all seven ECUs, SC included)

One run per scenario, platform copy `src-002`, world `sil.yaml`.

| Scenario | Set round3 | Failing rules |
|---|---|---|
| start-and-idle | pass `4ce4b09a84` | none |
| drive-and-coast | fail `d2fd67b6ec` | SC creep guard opens the relay at 12.1 s, while the motor runs down (R2): `state_kept`, `brake_with_open_relay`, trouble code 53505. Passes with the 800 ms creep debounce. |
| estop-while-driving | fail `8c2a73dd42` | `brake_with_open_relay` |
| fzc-heartbeat-loss | fail `5859ad54e8` | `fzc_heartbeat_loss` 129.5 ms (O2), `brake_with_open_relay` |
| motor-overcurrent | fail `0892ce2cf1` | `current_within_request`, `brake_with_open_relay` |

The times of the failing rules in the last three rows are the same as with the set round2. In the campaign finding
"flood of 0x210", FZC and RZC now send again after the flood; during it, frames are lost and the heartbeat rules fail.

## Result in the simulated world (first fixes)

| Scenario | Before | After |
|---|---|---|
| start-and-idle | pass `9f81f493c8` | pass `0b6ca04f62` |
| drive-and-coast | fail `5bd7ec8025` | fail `21981cc36b`: relay opens 0.1 s after pedal release; pass `a0d221022b` with O1 closed |
| estop-while-driving | fail `21e6ca4339` | pass `aed2c7d425` |
| fzc-heartbeat-loss | fail `57c17bf65e` | fail `a243ef2639`: only the 100 ms rule (O2) |
| motor-overcurrent | fail `3ae1c9844a` | pass `9f2aa1e6a5` |

Two runs after the change gave the same hashes. The hashes of the other scenarios changed again when `Motor_Current`
went to 10 ms; their verdicts did not.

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
| O1 | `Motor_Current` (0x301) is sent every 100 ms. SWR-RZC-007, TSR-007 and the message matrix require 10 ms. The SC compares a 10 ms torque with a 100 ms old current and trips 50 ms after pedal release. | Closed: 10 ms in `gateway/taktflow_vehicle.dbc`, ARXML and `Com_Cfg_*.c` generated again. Bus load 14.2 % to 16.2 %. |
| O2 | FZC heartbeat loss: no safe state within 100 ms. The SC needs 100 ms plus 30 ms confirmation; SWR-CVC-022 gives the CVC 200 ms and asks for DEGRADED. | Decided (SD-02), carried out by plan-safety-decisions.md. Before: 129.5 ms with the set round3, unchanged by the target SC values. The rule stays. |
| O3 | Byte 4 of 0x100: SWR-CVC-008/-009/-011 call it a torque limit (100 % in RUN), SWR-SC-007 reads it as the torque request. The CVC sends the request, which the SC needs. | Decided (SD-23), carried out by plan-safety-decisions.md. The signal is renamed to torque request. |
| O4 | FZC brake: a step to 100 % is reported as a PWM fault after 30 ms, while the servo still travels. SWR-FZC-009 asks to measure the output pulse; the code compares with the lever position. | Decided (SD-21), carried out by plan-safety-decisions.md. A travel model in the comparison. Appears in the world after SHUTDOWN. |
| O5 | FZC steering and brake command timeout could never expire: `Rte_Read` always succeeds. | Closed (SWR-FZC-011, -028): timeout follows `Com` reception status, 100 ms; release needs 5 valid commands with sequential alive counters; the brake holds the last command during a gap. Same change fixes review F2: `Swc_FzcCom` reports bus life only on a received frame, and the first frame arms `Swc_FzcCanMonitor` (SWR-FZC-024). Unit tests. |
| O6 | Actuator units do not match the drivers: brake 0..100 and steering in microseconds are written as duty (full scale 0x8000); motor duty is scaled to 10000. The motor bridge has two PWM inputs (PA8, PA9), `IoHwAb` models one PWM and two direction pins, so "reverse" would drive the forward input. | Open. Matters as soon as the STM32 `Pwm` port is written. Needs `IoHwAb`, the FZC components and the world wiring together. |
| O7 | Zero-current calibration expected ADC counts and got a converted value; no motor lock on failure. | Closed (SWR-RZC-008): `IoHwAb_ReadMotorCurrentRaw`; 64 raw samples with the motor disabled; on failure the motor stays off (overcurrent flag held) and the DTC is stored. Unit tests. Not done: the 64 samples are not spread over 64 ms. The target conversion returned about 1650 at 0 A; it now takes the calibrated offset at 100 mV/A (`test_rzc_current_chain_asila`, see R3). |
| O8 | `Motor_Current` direction and enable and the `Motor_Status` torque echo stayed 0; `Swc_RzcSafety` ran every 100 ms but counted for 10 ms. | Closed: `Swc_Motor` writes the slots `Com` sends. `Swc_RzcCom_Receive` stays unscheduled (it would reset the silence counter every cycle and write the torque command a second time); `Swc_RzcCom_TransmitSchedule` stays unscheduled (`Com` overwrites its values from the slots). `Swc_RzcSafety` runs every 10 ms (sidecar, WdgM window); silence is judged from the first frame or 1 s after start (review F6; the 1 s: Decided (SD-16), 2 s, carried out by plan-safety-decisions.md). Review F1 is closed (`test_rzc_canloss_latch_asild`). |
| O9 | Speed limit of 0x100, FZC fault type of 0x210, BCM heartbeat id and alive counter were sent as 0. | Closed: slots written (SWR-CVC-009: RUN 100, DEGRADED 50, LIMP 20, else 0; SWR-FZC-010; SWR-BCM-012). Unit tests. Still 0: commanded and measured brake of 0x210. |
| O10 | `WdgM` reported its expiry as event 15, which each ECU maps to another meaning. | Closed (SWR-BSW-021): the `WdgM` configuration names the event; CVC, FZC and RZC set their watchdog event. A configuration without one still uses 15. |
| O11 | `xil/tests/test_lockstep.py::test_fault_memory_of_one_run_is_invisible_to_the_next` now fails: the only faults it stored were the 0x0100 codes of the supervision defect. | State not checked again (XIL test, not firmware). The test needs a real fault, for example a lost sensor. |
| O12 | Legacy SIL scenarios that expect SAFE_STOP after an SC kill may now see SHUTDOWN, as the target does. Not run here. | Open, still not run. Review with the legacy scenarios. |

After O5 and O7 to O10 (programs `o5to10`): 47 unit test programs of CVC, FZC, RZC and BCM, 784 tests, no failure.
In the five basic scenarios every verdict is the same as with the previous programs on the same XIL tree. Two rules
added after this report (`brake_with_open_relay`, `current_within_request`) fail with both sets.

## Found while closing the findings (round3)

| Id | Finding | State |
|---|---|---|
| R1 | With the target value of 200 ms the SC took the silence before the first frame as bus loss (peers send after 500 ms) and opened the relay at start. SWR-SC-023. | Fixed: silence never heard counts after the heartbeat grace of 5 s (`test_sc_timing_target_asild`). Decided (SD-16), carried out by plan-safety-decisions.md: 2 s. |
| R2 | The target creep guard (500 mA at zero torque for 20 ms) opens the relay when the pedal is released. Traced: the motor current is 0 within 20 ms, but the reported value (0x301) is older. SSR-SC-018, TSR-052. | Half fixed: 10 ms of the delay came from the simulated sensor path, now 1 ms like the ADC of SWR-RZC-005 (`test_Swc_RzcSensorFeeder_qm`); `drive-and-coast` passes. The rest is real: with shifted start times 7 of 40 runs still trip, because the average of four samples can hold one old value and two SC cycles leave no margin. Decided (SD-11), carried out by plan-safety-decisions.md: 3 cycles, 30 ms plus 5 ms for the relay stays inside the 50 ms of SG-001. |
| R3 | ACS723LLCTR-20AB is a 5 V part (Allegro); the hardware design feeds it 3.3 V and clamps near 16.5 A, below the 25 A threshold of SWR-RZC-006. | Software reports an end reading as 30000 mA, so it trips. Decided (SD-27), carried out by plan-safety-decisions.md. The sensor of 40 A or more is not bought. |
| R4 | SWR-RZC-018 asks to disable the motor at critical voltage; nothing did, and normal status (2) was reported as a battery fault. | Fixed (`test_Battery_critical_disables_motor`, `test_Battery_status_enum`). |
| R5 | A full send queue was taken as bus-off; on POSIX a stopped controller could not start again. | Fixed (`test_Can_Posix_asild`). Queued frames of FZC and RZC are never drained (`Can_MainFunction_Write` not scheduled); left so, they would be stale. |
| R6 | FZC could miss a real bus-off: `CanSM` restarted the controller before the monitor saw it stopped. | Fixed: bus-off detection runs before the monitor (generator test). A board restarts the controller and sends again, the latch keeps brake and motor safe. SWR-FZC-024 and SWR-RZC-024 say "no recovery" while SWR-BSW-004 asks for it. Decided (SD-15), carried out by plan-safety-decisions.md. |
| R7 | Debug frame `DE AD BE EF` on 0x012 at RZC start. | Removed (STM32, STM32F4, POSIX). |
| R8 | CVC enters RUN with a fault latched in INIT and leaves it within 10 ms. FSR-019 and SSR-CVC-016 allow it: INIT to RUN needs the self-test only, and SWR-CVC bars RUN only for a persisted safe state. | Decided (SD-14), carried out by plan-safety-decisions.md. A present fault blocks RUN. |
| R9 | FaultMask 32 during INIT: pedal stuck detection fired on a resting pedal. The POSIX stub swept the pedal by 7 counts per read (below the 10 of the stuck check) and the released pedal of the gateway was 0x0000. | Fixed. CVC: stuck only when one sensor is frozen while the other moved (SWR-CVC-004); 0x0000 or 0x3FFF for 3 cycles is a sensor fault (SSR-CVC-005, `test_Swc_Pedal_asild`). Simulation: a released pedal reads 410 and full travel ends at 15973. No document gives a rest angle: the offset is a choice. A full pedal now maps to position 975. |
| R10 | The SC compared the alive counter with the last accepted frame, not with the last received one (SWR-SC-003, TSR-024). After one lost frame every further frame failed, three failures opened the relay for good. Found with shifted start times. | Fixed (`test_e2e_one_lost_frame_does_not_kill`). The E2E library of the other ECUs was right. |
| R11 | The SC reads its mailboxes every 10 ms and 0x001 comes every 10 ms. With jitter two frames fall into one cycle, the first is overwritten, and three such cycles count as three failures in a row: 1 of 40 starts with 0.1 ms jitter lost the relay at 0.6 s. | Fixed, the step stays exactly 1 (TSR-024): the main loop copies the mailboxes while it waits for the tick (`SC_CAN_Poll`, 3 frames per mailbox), and the 10 ms cycle judges each frame in order (`test_sc_main_poll_asild`, `test_sc_can_asild`, `test_sc_timing_target_asild`). An active E-Stop frame counts even if a later one of the cycle is inactive. The POSIX layer keeps 4 frames per mailbox. Wall clock, private vcan: sg7 failed 2 of 9 starts (reason 9 seen), the new SC passed 10 of 10. Not run on a board. |
| R12 | TSR-009: at 60 to 79 degC the CVC stayed in RUN while the RZC derated to 75 %. `Motor_Temperature.DeratingPercent` reached the CVC and nothing read it. | Fixed: 75 % gives DEGRADED, 50 % LIMP (from RUN over DEGRADED, FSR-019 rule 1), 0 % SAFE_STOP (`test_Swc_VehicleState_asild`, rule `derating_degrades_state`). |
| R13 | TSR-009 and FSR-019 disagree after cooling: the temperature table would give DEGRADED or RUN again, FSR-019 has no way back from LIMP. | Decided (SD-13), carried out by plan-safety-decisions.md. LIMP is held. |
| R14 | SSR-RZC-007 and TSR-009 ask for the state change at the CVC within 10 ms; `Motor_Temperature` is sent every 100 ms and the RZC monitors at 100 ms. | Decided (SD-24), carried out by plan-safety-decisions.md. 200 ms. |
| R15 | TSR-009 gives 0 % on a temperature sensor fault; `Swc_TempMonitor` returned before it wrote the derating, so the last value stayed on the bus. | Fixed: both fault paths write 0 % (`test_Swc_TempMonitor_asila`). The CVC then goes to SAFE_STOP. |
| R16 | XP-02: the old plant sent `Lidar_Distance` and a brake `DTC_Broadcast` in the name of the FZC. The FZC sent 0x220 from a value the POSIX build invented (500 cm, +-2). | Fixed in firmware: `FZC_Virtual_Sensors_LidarDistance_cm` (bytes 6 and 7, 0 = no sensor frame yet), `Swc_FzcSensorFeeder` hands it to `Uart_Posix.c`, which builds TFMini-S frames; the invented value is removed (`test_fzc_lidar_standin_qm`). The stand-in adds no noise: the world must, or 50 equal readings are a stuck sensor. No brake fault DTC exists in the FZC. |
| S12 | Arming the CAN monitor without any frame takes 1 s on the RZC, 2 s on the CVC and 5 s on the FZC; peers send after 500 ms, so an RZC that boots about 0.5 s before all peers latches the motor off until power cycle. No requirement gives these times. | Decided (SD-16), carried out by plan-safety-decisions.md: 2 s everywhere. |
| R17 | A motor derating under load opens the relay: from 70 degC at 40 % pedal the RZC lowers the current to 75 %, the CVC still asks for 40 %, and the SC plausibility check trips about 50 ms after the change, before the CVC can react (SHUTDOWN instead of DEGRADED). Same with the set round4b. The cause: the derating multiplied the request where TSR-009 asks for a maximum, a defect. | Decided (SD-04), carried out by plan-safety-decisions.md. |
| R18 | A restarted Safety Controller closed the relay at once and its plausibility and creep guards were blind for the start-up grace; with a shorted bridge 26 A flowed again (finding 3cc7e817). SSR-SC-006, -007, -018. | Fixed, see below (`test_sc_start_interlock_asild`, `test_sc_hw_posix_qm`); the finding passes. |
| R19 | A node whose low priority frames lose arbitration fills its transmit path (64 frames in the simulation), then its heartbeat is refused too (findings c440ea52, 2ef6743c, 12fbd9a9). | Fixed, see below; the three findings pass with the set round7. |
| R20 | SSR-FZC-012, SG-007: the FZC classified the obstacle zones and did not react; the vehicle drove into the obstacle. | Fixed, see "R20" below (`obstacle-ahead`, `emergency-zone`, `lidar-message-lost`; unit tests of FZC and CVC). |
| R21 | From 60 % pedal (1.77 m/s) the vehicle hits the obstacle: 50 cm allow a stop from about 1.4 m/s, 100 cm from about 2.2 m/s (calculated from the plant parameters). | Decided (SD-18), carried out by plan-safety-decisions.md. The braking distance follows the speed. |
| R22 | During a lidar stop the brake feedback check allows what a healthy servo can do (up to 50 ms behind the command, at least 1 % per cycle), so a stuck servo is found within 200 ms instead of 30 ms (ASIL D), also under a moving command. It needs commands that leave the stuck position for 100 ms or longer; a servo stuck where the command returns within 50 ms is not told apart. O4 stays for all other brake steps. | Decided (SD-20, SD-21, SD-22), carried out by plan-safety-decisions.md. Approved; the travel model covers every brake step. |
| R23 | A bus flood from identifier 0x300 on keeps `Motor_Current` (0x301) from the SC, while the heartbeats pass. A shorted bridge then drives 26 A and the relay stays closed: SSR-SC-018 asks not to judge a value older than 100 ms, and no other check asks for the message. | Decided (SD-06), carried out by plan-safety-decisions.md: a lost 0x301 opens the relay after 100 ms. The same decision covers an RZC that is down (the relay opens after about 130 ms for its heartbeat, TSR-052 asks 25 ms) and a current sensor that reads low: there is no second measurement. |
| R24 | `Dem` counted every report of a lasting fault as a new occurrence, broadcast it and wrote NvM every 100 ms; the FZC in a wall-clock world ran at a third of its rate. SWR-BSW-018. | Fixed: one occurrence per change from healed to failed, at most 255 (`test_Dem_asilb`). Decided (SD-26), carried out by plan-safety-decisions.md: cleared state written to NvM, 24 bit codes in the DBC. |
| R25 | No ECU answered diagnostic requests on the functional address 0x7DF (SWR-CVC-033, SWR-FZC-030, SWR-TCU-012), and nothing served OBD. | Fixed: CVC, FZC, RZC and TCU, single frames, negative answers only 0x12 and 0x13; OBD modes 01, 03, 04 and 09 in the TCU. Decided (SD-26), carried out by plan-safety-decisions.md: TCU request 0x7E3, response 0x7EB. |
| R26 | `_memInit_` in `sc_startup.S` changes r4 to r6 and r11 without restoring them; by reading, the power-on path initializes the RAM twice. | Open, harmless for the kept reset cause. Not run on a board. |
| R27 | A brake fault took 59 ms from the event 0x210 to SAFE_STOP; SG-004 gives 50 ms. The CVC confirmed only against 0x201, which comes every 50 ms, and the E2E windows of event messages were generated as 0, so every second good frame was thrown away. SG-004, TSR-016, TSR-022. | Fixed: 0x210 confirms too (`test_Swc_VehicleState_asild`), windows 3 and 3 (`test_committed_cfg.py`). The window size is a choice: no document gives it for event messages. |
| R28 | After a restart the SC closed the relay with three valid heartbeats and then ignored a lost one for the rest of its 5 s start-up grace. With the RZC gone and a creep current the relay stayed closed. SWR-SC-004, SG-008. | Fixed: the grace ends when the relay closes, the age of each heartbeat counts on (`test_sc_start_interlock_asild`). |
| R29 | Simulation only: after a freeze during a bus flood an ECU sent nothing but its heartbeat. The receive socket had overflowed, the send confirmations were lost and `Can` waited for them for good (the open point of R19). | Fixed: `SO_RXQ_OVFL` reports the loss and open frames count as sent (`test_Can_Posix_asild`, `test_lockstep_confirm.py`). |
| R30 | A steering fault disables the servo until a restart (TSR-013), but the FZC reported "no fault" after 50 good cycles. The CVC could go back to RUN and drive without steering. | Fixed, fail-safe choice: the fault stays reported while the servo is off, its trouble code too (`test_Swc_Steering_asild`). The FZC also stopped feeding its watchdog for a steering or brake fault; the reset after 1.6 s would have cleared both latches and switched the servo on again. SWR-FZC-023 does not ask for it: removed (`test_Swc_FzcSafety_asild`). Decided (SD-10), carried out by plan-safety-decisions.md: three readings in a row latch. The bus-off condition of SWR-FZC-023 is added to the code and SHUTDOWN taken out. |
| R31 | The CVC leaves SAFE_STOP for INIT and RUN about 5 s after the faults are gone. FSR-019 and TSR-035 allow only SHUTDOWN, `vsm-state-machine.md` decision 4 asks for INIT. | Decided (SD-12), carried out by plan-safety-decisions.md. Never back to INIT. |
| R32 | With an invalid, forged or lost `Vehicle_State` the RZC switches the motor off (SWR-RZC-016) and the CVC is not told: it stays in RUN, asks for torque and does not brake. SG-002 asks for a controlled stop within 200 ms. | Decided (SD-07), carried out by plan-safety-decisions.md. The CVC reads `MotorEnable`. |
| R33 | At critical voltage the RZC stops the motor at once (R4). The CVC learns it only from `Battery_Status`, sent every 1000 ms, and brakes up to 1 s later. | Decided (SD-07), carried out by plan-safety-decisions.md. Drive lost is seen from `Motor_Current`. |
| R34 | With `Motor_Temperature` (0x302) lost the CVC keeps the last derating and stays in RUN while the RZC derates. | Decided (SD-08), carried out by plan-safety-decisions.md: DEGRADED. |
| R35 | The CVC does not react to the loss of `Steering_Status` or `Brake_Status` while the heartbeats pass (the FZC brakes on its own only when `Brake_Command` is lost too). `FZC_Heartbeat` (0x011) carries the steering and brake fault bits and the CVC does not read them: reading them would close the gap. The CVC never writes the field `VehicleState` of `Brake_Command` and `Steer_Command`. | Decided (SD-09), carried out by plan-safety-decisions.md. The second needs a reader before it matters. |
| R36 | A lidar that reads too far but inside its range, for example 3.5 m, hides the obstacle: the FZC does not brake and the vehicle hits it. TSR-020 checks range, signal strength and a stuck value, and nothing else measures the distance. SG-007 (ASIL C). A reading beyond 12 m brakes after three readings. Comparing the closing speed with the wheel speed does not find a constant offset. | Decided (SD-05), carried out by plan-safety-decisions.md. Accepted for the demonstrator; needs a second sensor. |
| R37 | A shorted switch at a low request is not seen: at 5 % (1.25 A expected) 3 A flow and the relay stays closed. `sc_plausibility.c` never compares by less than 2000 mA, so up to 40 % request the check is wider than 20 %. FSR-022 and TSR-041 ask for 20 %, SSR-SC-011 allows 2000 mA only for an expected value near zero. With the pedal released the creep guard (500 mA) opens the relay. | Decided (SD-03), carried out by plan-safety-decisions.md. |
| R38 | The RZC stopped feeding its watchdog for an overcurrent; the reset after 1.6 s would clear the latch and the motor could start again. SWR-RZC-023 asks for four conditions only. | Decided (SD-30), carried out by plan-safety-decisions.md. |
| R39 | When the Safety Controller itself fails, the relay drops and no `SC_Status` says so. The CVC keeps the last "energised" and stays in RUN, so nothing brakes (FSR-018, SG-008). Found by the scenario `relay-open-brakes`; the review point F12 had left it open. | Decided (SD-31), carried out by plan-safety-decisions.md. |
| R40 | A failed self-test of the FZC had no effect: the flag that enables its two checks was never set. The unit reported "no fault" and kept its watchdog fed (SWR-FZC-023, SWR-FZC-025). A lidar that does not answer also failed the whole test, which SWR-FZC-025 item 3 does not want. | Fixed: a failed test stops the feed. The unit restarts every 1.6 s, so the CVC never sees the 5 s of heartbeats it needs for RUN. The self-tests themselves are placeholders on every platform (`TODO:HARDWARE`). |
| R41 | Many faults never reached the bus as a trouble code: `Dem` confirms after three reports, and the sites reported once (boot tests, creep, battery, cutoff, pedal, display). Some CVC events had no code or the code of a neighbour. SWR-CVC-034. | Fixed: a latched fault is reported as long as it lasts, a boot test three times; the codes follow `sw-architecture.md`. |
| R42 | The runtime check against both half bridges being on (SSR-RZC-016) did not exist, its latch was never set. | Built: both direction outputs are read back before and after each write; both on switches the motor off until a power cycle. Not effective on the STM32 yet: `Dio_Hw_ReadPin` there always returns low (`TODO:HARDWARE`), and the 10 us dead time in the timer needs the board. |
| R43 | A brake command that jumps faster than every 100 ms can hide a stuck brake servo, because the travel model of design 3.6 starts again with each jump (calculated, not run). Commands that jump every 100 ms are covered by a unit test. | Accepted: the CVC changes the brake command only with its state, the FZC adds only the obstacle zone, and no command of a driver existed then. Closed 2026-12-26 with XP-51: the CVC releases the brake by at most 200 percent a second (TSR-058), the speed of the servo, so a pumped pedal no longer starts the travel check again (unit test of `Swc_Brake` with a pumped brake). |
| R44 | Independent review of the safety decisions: 21 points, among them a braking distance that trusted one speed value, a steering sensor that fails two of three readings and is never reported, and a relay that opened after three double losses of heartbeats. | See `docs/platform/reviews/safety-decisions.md`: fixed or decided (SD-37 to SD-40), four new rows in the accepted risks. |
| R45 | A CVC that restarts while the vehicle rolls asked for brake 0 in INIT. The FZC had braked for the lost command and let go after the first valid commands; the relay was open, so the CVC stayed in INIT and the vehicle rolled away (campaign c007, slope of 20 percent). | Fixed (SD-41): the CVC asks for full brake in INIT. Scenario `brake-released-by-a-restarted-cvc`, red before. |
| R46 | An FZC that restarts while a flood keeps every `Brake_Command` off the bus did not brake: its timeout began only with the first command (replay of campaign c003, slope of 20 percent). The same gap was open for one cycle after a brake latch was released. | Fixed (SD-42): full brake without a fault until a valid command comes. Scenario `brake-open-until-the-first-command` and three unit tests, red before. |
| R47 | `Lidar_Distance` is lost on the bus while an obstacle is near: the FZC brakes on its own, the CVC keeps up to 75 percent torque and the car reaches the obstacle at 1.6 m/s (campaign c008). | Fixed (SD-43): without that message the CVC reads the brake position, a brake above its own command takes the torque away. Scenario `obstacle-behind-a-lost-lidar-message` and three unit tests, two of them red before. |
| R48 | On wall-clock time about one start in ten stayed in INIT, also on a quiet host. When the FZC stored its first trouble codes, `NvM_WriteBlock` of the POSIX build waited for the disk (up to 40 ms per block, several blocks in a row). The main loop stood still for up to 118 ms, the SC saw the heartbeat time out and opened the relay. SWR-BSW-020. Simulated time cannot show it: a file call takes no time there. | Fixed: the write no longer waits for the disk; the data of a killed program stays with the kernel. Test `test_NvM_asilb.c`; 90 of 90 starts reach RUN. The flash driver of the boards does not exist yet; SWR-BSW-020 now says that a write must not hold up the cyclic task. |

With the set round5 (platform copy of the commit 9ec14dd2 plus this pedal gateway and rule file, world `sil.yaml`):
`start-and-idle` and `drive-and-coast` pass; `estop-while-driving` and `motor-overcurrent` fail
`brake_with_open_relay`; `fzc-heartbeat-loss` fails `fzc_heartbeat_loss` (129.5 ms, O2) and
`brake_with_open_relay`. FaultMask stays 0 during INIT. At standstill a rise to 70 and 85 degC gives DEGRADED and LIMP.

## R18: relay start interlock

- The relay closes only after the self-test passed, each of the three heartbeats was valid within its timeout and
  the reported motor current is at or below the creep threshold. `SC_Status` says "energised" only then.
- Plausibility and creep checks are armed at that moment, not after the start-up grace. With a shorted bridge the
  relay still closes once after a power-on (no current can be seen while it is open) and the creep guard opens it.
- A start that is not a power-on (TMS570 `SYSESR` without `PORST`) latches the relay open, reason 11 in
  `SC_Status`. POSIX: `SC_RESET_CAUSE` or a file named by `SC_RESET_CAUSE_FILE`; nothing said means power-on.
  `node.restart` with `reset: <cause>` starts the program with the environment of its option `restart_env`; without
  `reset` it is a power cycle. The profile does not use it yet.
- HIL keeps the immediate close: there the relay also powers the CAN transceivers.
- With the set round6 the CVC starts as before (`start-and-idle`, `drive-and-coast` pass). No other ECU reads
  the relay state.
- Decided (SD-17), carried out by plan-safety-decisions.md: SSR-SC-006 and SSR-SC-016 asked only for the self-test
  before the close; the heartbeat and current conditions and reason 11 are now written into them. The heartbeat monitor is armed with the close too
  (R28).
- TMS570: the HALCoGen startup clears `SYSESR` before `main` (finding T2). `sc_startup.S` keeps the value from
  the reset vector in a no-init word, used once; a start that skips the vector (debugger) has no cause and stays
  open. On a board, check: power-on closes; watchdog, pin and software reset do not. Also check how the TPS3823
  is wired: on `nPORRST` its reset would look like a power-on. Not run on a board. Decided (SD-28): `nRST`.

## R20: obstacle chain

- FZC: 50 % brake up to 50 cm, 100 % up to 20 cm or on a lidar fault; the higher of CVC command and lidar request
  wins; median of 3 readings; release after 500 ms and 10 cm. At 30 % pedal (0.72 m/s) it stops 0.27 m short.
- Lidar faults are counted leaky (+2 faulty, -1 good, fault at 6): more than one bad frame in three brakes. The
  degradation request comes after 2 s of a distrusted sensor and ends after 2 s of good frames.
- Brake feedback during a stop: see R22. The stop ends when the obstacle is gone and the brake is released, or
  1.2 s after it while the command still moves. A healthy servo more than about 60 ms late would be called faulty.
- Decided (SD-22), carried out by plan-safety-decisions.md: SSR-FZC-014 did not mention the confirmation delay, the
  one in three limit or the 2 s recovery.
- `Swc_FzcCom_TransmitSchedule` is scheduled every 10 ms again and sends only the event messages: 0x210 with a brake
  fault and 0x211 with a cutoff request, every 10 ms while active and ten times with the value 0 afterwards. Before,
  neither message was ever sent.
- CVC: no torque request from the braking zone on, during a lidar fault or during a cutoff request; afterwards the
  torque returns over the ramp. A cutoff request that stays leads over DEGRADED to SAFE_STOP within 60 ms. The
  request of the FZC after 2 s of lidar fault, or 30 ms without a valid 0x220, gives DEGRADED (TSR-021).
- The value tables of the DBC contradicted the firmware (zone 0 was "emergency", request 0 was "motor_cutoff"). They
  now say what is sent.
- Buzzer: its calls come every 10 ms, the pattern times counted 1 ms, so patterns were ten times too slow. Patterns
  follow TSR-044 and SWR-FZC-017 now: warning zone one beep, LIMP slow, SAFE_STOP fast, lidar fault continuous.
- Decided (SD-19, SD-25), carried out by plan-safety-decisions.md: after the obstacle has gone, the vehicle drove on
  by itself if the pedal was still pressed; now a released pedal is needed first. The reason codes of 0x211 differed
  between SWR-FZC-012 (brake fault 2) and the DBC (brake fault 0); the DBC wins and the firmware follows it.

## R19: transmit path

- The simulation returns own frames as Linux SocketCAN does: `CAN_RAW_RECV_OWN_MSGS`, `CAN_RAW_LOOPBACK`,
  `recvmsg` with `MSG_CONFIRM` and `MSG_DONTROUTE`. A program that does not ask sees no difference.
- `Can` keeps one waiting frame per identifier (newest data wins) and hands frames over in identifier order. A place
  is free again when the driver reports it (`Can_Hw_TxDone`). One place is kept for safety frames.
- The handle of the CanIf table (`hth`) is generated: 2 queued (no E2E, event or no cycle: DTC, UDS, XCP, door
  lock), 1 safety (E2E or ASIL), 0 normal. Queued frames keep their order per identifier, 16 may wait per
  identifier and 32 together. The hand-written BCM table marks the door lock as queued too.
- A waiting E2E frame that is replaced never left, so `Com` uses its alive counter again (`Can_CancelPending`).
- FDCAN: queue mode, three buffers; a waiting frame with a lower identifier aborts the highest one, which is sent
  later (without this, two stuck frames would hold back frames that win the bus). bxCAN does the same. Unit test
  against a fake HAL only; **not run on a board**. The TMS570 SC does not use `Can`.
- POSIX and QNX give 32 places, not 3: a socket cannot take a frame back, and the bus of the simulation already
  picks the lowest identifier of everything a node handed over, which is what three buffers with abort do.
- `Can_MainFunction_Write` now runs every 1 ms on FZC and RZC (FZC gets a 1 ms task).
- A confirmation that is lost with an overflow of the socket no longer leaves its identifier waiting (R29). An aborted
  frame that is replaced by newer data leaves a step of 2 in the alive counter (boards only).

Set round7 against round6 (world `sil.yaml`, profile of the branch): the three findings pass (no heartbeat late);
`start-and-idle`, `drive-and-coast` pass and `estop-while-driving`, `motor-overcurrent`, `fzc-heartbeat-loss` fail
the same rules at the same times. Without a flood the frame counts and bus bits of the two basic runs are equal;
trace hashes may differ.

## R17: two options for the safety owner (no code)

Neither option is needed (SD-04, decided 2026-12-25): the derating is a cap, `min(request, mode limit, derating)`,
as TSR-009 says. A request below the cap does not change, so the current the SC expects stays right.

| Option | Change | For SG-001 (no unintended torque) |
|---|---|---|
| A: the SC knows the derating | The SC reads `Motor_Temperature.DeratingPercent` and compares the current with request times derating. | No false kill. The SC then trusts a value of the RZC, the unit it supervises: a wrong low value hides nothing (expected current falls), a wrong high value gives a kill. Needs a new SC input with E2E and timeout, and changes SSR-SC-010/011. A less independent check. |
| B: the CVC lowers its request first | The RZC announces the derating, the CVC lowers the torque request, the RZC derates after the request fell (or after a fixed time). | The SC stays unchanged and independent. The motor is protected later (tens of ms; thermally small). Needs a time limit in the RZC so that a silent CVC cannot block the derating, and the order must hold under lost frames, else the false kill returns (safe, but loss of drive). |

