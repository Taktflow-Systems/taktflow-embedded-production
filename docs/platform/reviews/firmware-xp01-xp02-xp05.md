# Independent review: firmware changes XP-01, XP-02, XP-05 and Motor_Current 10 ms (XP-70)

Reviewed state: commit `5c330a35`. The working tree had uncommitted firmware edits by others during the review.
They are not reviewed, and some may already address findings below. Line numbers are those of `5c330a35`.

## Verdict

| Commit | Subject | Verdict |
|---|---|---|
| `c56adc6c` | SC builds for POSIX, scaled time | Accept with fixes (F5) |
| `b041b4cf` | Motor speed in Motor_Status | Accept |
| `c30c64f1` | Vehicle drives with production timing | **Reject** until F1 is fixed; then accept with fixes (F3, F4) |
| `6ed847f0` | Motor_Current every 10 ms | Accept with fixes (F11, F16) |
| `5c330a35` | Regenerated configuration | Accept |

F1 is older logic, but `c30c64f1` makes it effective: before, `Dio` and `Pwm` were not initialised. F2 is not
caused by these commits, but it removes a safe reaction and should be handled first together with F1.
The STM32 `Dio` and `Pwm` port functions are still stubs, so no finding was observed on a board.

## What was run

- Unit tests from a clean export of `5c330a35`: CVC, FZC, RZC, SC, BCM, 62 programs, 999 tests, 0 failures.
- A review harness (not committed): real `Com.c`, `E2E.c`, `Com_Cfg_Rzc.c`, `Swc_Motor.c`, `Swc_RzcSafety.c`,
  stubbed hardware, one step per 10 ms. Results are quoted as "harness".
- 14 mutations of the fixes against the matching test program. 13 were caught, 1 was not (F11).

Harness results that are as required: with silence the motor is off after 90 ms; with a repeated (frozen) frame
after 100 ms (by the E2E reaction in `Com`, which zeroes the torque).

## Findings

| Id | Severity | Where | What goes wrong | Requirement | Proposed fix | Answer |
|---|---|---|---|---|---|---|
| F1 | blocker | `rzc/src/Swc_RzcSafety.c:245`, `rzc/src/Swc_Motor.c` (step 12) | The CAN-loss latch only writes R_EN and L_EN low every 100 ms. `Swc_Motor` never reads the latch or safety status and writes them high again every 10 ms. Harness: 3 s silence latches CAN loss, then valid 50 % commands return: fault mask stays `0x18`, motor enabled in 176 of 200 samples. PWM is never set to 0 by the latch. The simulated world does not show this, because it reads motor variables, not the enable pins. | SWR-RZC-024 (disabled until power cycle), TSR-038 | `Swc_Motor` treats the latched CAN fault (through the RTE fault mask) as a disable condition, like E-stop. Add a test that runs both components. | Fixed: Swc_Motor latches the CAN fault bit; test_rzc_canloss_latch_asild (both components). Internal values have own slots. |
| F2 | blocker (not introduced here) | `fzc/src/Swc_FzcCom.c:221` | Same defect family as the RZC one, mirrored: `Swc_FzcCom_Receive` calls `Swc_FzcCanMonitor_NotifyRx()` on every 10 ms cycle, with or without a received frame. The FZC silence counter never reaches its limit. With O5 (brake command timeout never expires, `Swc_Brake.c:184`) a dead bus gives no auto-brake. | TSR-038 (FZC: auto-brake on CAN loss) | Reset the counter only on reception status of a periodic PDU, with a start-up arming rule (see F6). Test: no frames, brake applied within 200 ms. | Fixed in dbb715d5. Mirrored latch gap now fixed: test_Canloss_holds_full_brake_against_fresh_commands, test_Canloss_holds_centre_against_fresh_commands. The HIL build no longer releases the latch (SWR-FZC-024): test_Hil_latch_holds_after_the_controller_is_back. |
| F3 | major | `rzc/src/main.c:189` with `Swc_RzcSafety.c:296`; `fzc/src/main.c:244` with `Swc_FzcSafety.c:236` | Two writers drive the same watchdog pin, live since `Dio_Init` was added. If a supervised entity expires, `WdgM` stops but the safety component keeps toggling. If the safety component stops (brake or steering fault, CAN loss, SHUTDOWN), `WdgM` still flips the pin every 100 ms. In both cases the TPS3823 is fed and never resets. | SWR-BSW-021 | One owner of the pin. The safety conditions become an input of the `WdgM` gate, or the reverse. Note: once this works, a CAN-loss reset clears the F1 latch, so decide how the latch survives a reset. | Fixed: WdgM is the only WDI writer, safety result is its gate; test_WdgM_trigger_condition_gates_feed. RZC CAN silence no longer stops the feed (not a condition of SWR-RZC-023). Open, safety owner: a bus-off reset clears the latch. |
| F4 | major (older `Com` behaviour, relied on by the new logic) | `bsw/services/Com/src/Com.c:423`, `:524`; `Swc_Motor.c:307` | `Com` discards a frame only when the E2E state machine is INVALID (10 consecutive errors for 0x101). Before that, a frame with a wrong CRC is unpacked and marked FRESH. Harness: CRC-broken frames carrying 100 % are applied at 100 % for about 90 ms. After a command timeout, the motor recovers on the 5th CRC-broken frame and drives 80 %. 9 bad frames then 1 good one, repeated, is never detected (by reading). | SWR-RZC-016 (valid command passing E2E), TSR-024 | Do not unpack, mark FRESH or restart the deadline for a frame whose E2E status is not OK. This changes shared BSW: test all ECUs. | Fixed: test_Com_E2E_bad_frame_is_not_unpacked, _three_bad_frames_give_safe_default, _bad_frames_do_not_restart_deadline, test_E2E_fail_status_stops_at_once. 1 or 2 bad frames keep the last value (TSR-024). Explains the SAFE_STOP on a corrupted Brake_Status (byte 6 is the fault field), by reading. |
| F5 | major | `sc/src/sc_e2e.c:185`, `sc/src/sc_can.c:161`, `sc/include/Sc_Hw_Cfg.h:97,135,216`, `sc_e2e.c:30` | `TIMING=target` changes only the headers it swaps. On POSIX the SC still never reports an E2E failure, uses creep debounce 800 ms (target 20 ms), bus silence 2 s (target 200 ms), 100 E2E failures (target 3) and 10 s E2E grace. A "production timing" result for the SC is not evidence for these reactions. | SG-001, SG-008 FTTI; platform rule "no POSIX conditions outside the platform layer" | Let `TIMING` select these values too, or list them in the XIL report and verdicts as not covered. | Fixed: all SC timing and E2E values come from Sc_Cfg_Platform.h, and TIMING=target takes the TMS570 one: test_sc_timing_target_asild. HIL values are unchanged. |
| F6 | major (O8, still open) | `rzc/src/Swc_RzcSafety.c:68,214` | Silence is now detected, but after about 1.9 s (harness), not 200 ms. The error-warning limit is 5 s, not 500 ms, because the component runs every 100 ms. Warning for the fix: running it every 10 ms without arming will latch at every power-up, since the peers send nothing for 500 ms (`Com` TX start delay). | SWR-RZC-024, TSR-038 | Run at 10 ms and arm the silence check at the first reception or after a defined start-up time. Test both start-up orders. | Fixed in dbb715d5. |
| F7 | major (not introduced here) | `cvc/src/Swc_CanMonitor.c:67` | `Swc_CanMonitor_Check` has no caller; only `Init` is used. The CVC has no bus-off, silence or error-warning reaction from this component. | SWR-CVC-024, TSR-038 (CVC: SAFE_STOP) | Schedule it and feed it from reception status. | Fixed: Swc_CanMonitor_MainFunction every 10 ms; test_CanMonitor_runnable_reports_silence, _waits_for_peers. Silence is seen after about 230 ms (30 ms deadline plus 200 ms). No OLED CAN FAULT text (open). |
| F8 | minor | `Com.c:767`, `Swc_Motor.c:307` | Deadline monitoring is off for the first 500 ms. After an RZC reset while driving, if the CVC stops inside that window, the status stays FRESH and the last torque is held for up to about 600 ms. By reading. | SWR-RZC-016 (100 ms) | Delay only the DTC or comm status at start-up, not the deadline of a PDU already received. | Fixed: start-up delay applies only to PDUs never received; test_Com_E2E_bad_frames_do_not_restart_deadline runs inside it. |
| F9 | minor | `Swc_Motor.c:316,335` | "Five consecutive valid commands" is not strict: the count is not reset by repeated or short gaps inside the 30 ms deadline, and it survives E-stop, INIT and SHUTDOWN cycles. A CVC that never sends gives no timeout DTC (`Motor_CmdSeen`); torque stays 0. | SWR-RZC-016 | Reset the count when the alive counter does not advance in time and on the early return. Set the DTC after a start-up limit. | Partly fixed: count resets on a standing counter and on the early return; test_Repeated_frames_do_not_recover. A CVC that never sends now gives the command timeout code after 1 s (the value of the CAN silence arming; safety owner to confirm), and the code is reported each cycle so Dem confirms it (it needed 3 reports and got 1): test_Never_commanded_reports_DTC, test_Cmd_timeout_DTC_reaches_confirmation. |
| F10 | minor (same defect, missed) | `cvc/src/Swc_CvcCom.c:90`, `Swc_Heartbeat.c:47,166` | Heartbeat operating mode goes only to `Com_SendSignal`, so the sent value is the RTE slot. `Swc_Heartbeat` writes it every 5th call of a 50 ms runnable: 0x010 can carry the old mode for 250 ms. | SWR-CVC-017; comment at `Swc_CvcCom.c:84` | `Rte_Write` the mode beside the ECU id; test it. | Fixed: test_Heartbeat_mode_goes_through_the_rte. |
| F11 | minor | `rzc/test/test_Swc_Motor_asild.c` | Replacing the alive-counter comparison (`Swc_Motor.c:310`) by `TRUE` passes all 43 tests: nothing checks that repeated frames do not count towards recovery. `6ed847f0` adds no test for the 10 ms period or the 30 ms deadline. | SWR-RZC-016, SWR-RZC-007 | Add a repeated-counter recovery test and a generated-config or world check for 10 ms. | Fixed: test_Repeated_frames_do_not_recover. No 10 ms world check added (open). |
| F12 | minor | `cvc/src/Swc_CvcCom.c:281`, `cvc/cfg/Com_Cfg_Cvc.c:627` | The comment says a lost SC_Status reads as "relay killed". The PDU deadline is 0, so a silent SC keeps the last "energised" value forever. Kill reporting itself is now correct, with up to 500 ms delay. | SG-008, SWR-SC-030 | Give SC_Status a deadline, or correct the comment and record the gap. | Comment corrected. Recorded, not changed: SWR-SC-029 says zone ECUs are not required to act on SC_Status, and SWR-SC-030 gives halt detection to ICU and gateway. A Com deadline would zero RelayEnergized and send the CVC to its final state, which no requirement asks for. |
| F13 | minor | `sc/src/sc_relay.c` (`SC_Relay_IsKilled`) | The change is right. It also means an E-stop kill now reaches the CVC on POSIX and HIL, which goes to SHUTDOWN, as on target. SWR-CVC-019 asks for SAFE_STOP. | SWR-CVC-019, TSR-035 | Safety owner decides the state after an E-stop; record it. | Owner decision: state after an E-stop kill, SHUTDOWN (today) or SAFE_STOP (SWR-CVC-019). |
| F14 | minor (by reading, not tried) | `sc_plausibility.c`, `Swc_Motor.c` (step 5) | SC compares current with byte 4 (the request). With thermal derating of 50 % and a high request, the current is far below the expected value and the relay opens. Belongs to O3. | SWR-SC-008 | Decide in O3 which value the SC gets. | Owner decision: which current value the SC compares under thermal derating (O3). |
| F15 | minor (latent) | `rzc/src/Swc_RzcSafety.c:164` | `ENCODER_DIR` is read as a fault flag, but it holds the direction (0 forward, 1 reverse, 2 stop). Reverse would be a critical fault. Hidden today because `IoHwAb_ReadEncoderDirection` always returns forward. | SWR-RZC-024 area, direction monitoring | Publish a direction fault flag from `Swc_Encoder` and read that. | Fixed: ENCODER_DIR_FAULT signal; test_Reverse_is_not_a_fault. |
| F16 | minor | `icu/cfg/Com_Cfg_Icu.c:650,696` (same for TCU, BCM) | These have `mainFunctionPeriodMs` 50 and now a 30 ms Motor_Current deadline: it expires on the first `Com_MainFunction_Rx` after every frame. BCM configures 50 ms but its loop calls every 10 ms. No effect on Motor_Current readers found today. | SG-006 monitoring | Generator: deadline at least two receiver periods; fix the BCM period. | Fixed: the generator gives at least two receiver periods (ICU 100 ms); BCM and TCU loop at 10 ms as SWR-BCM-012 and SWR-TCU-015 ask; BCM, TCU and ICU now call the 1 ms RTE tick once per elapsed millisecond (their runnables ran 10 to 50 times too slowly). |
| F17 | minor | `Swc_Motor.c:55`, `:307`; `Swc_RzcSafety.c:97` | Application components call `Com` directly, past the RTE. The 100 ms timeout depends on a hand-written "3 cycles" that must match the generated 30 ms deadline; a DBC change silently changes the timeout. | Architecture; MISRA-style maintainability | Provide the status through the RTE and derive the constant from the generated deadline, or assert it in a test. | Partly: test_Motor_deadline_constant_matches_generated_config. Open: the direct Com calls stay. |

## Checked without a finding

- CVC slot writes (torque, brake, steering, ECU id, E-stop source): value and scaling fit the DBC, one writer each.
  Each removed write is caught by a test.
- Watchdog alive windows of CVC, FZC and RZC match the runnable ids and periods in the generated tables.
- FZC PWM channels 1 and 2 now match between `Swc_Steering`, `Swc_Brake` and `IoHwAb`.
- BCM filter: identifier and mask pairs are correct for `CAN_RAW_FILTER`.
- SC keeps sending SC_Status after a kill. SC tick arithmetic is safe across the 32-bit wrap.
- Motor timeout counting with the alive counter has no practical wrap problem (needs exactly 16 lost frames).

## Not checked

- No board, no STM32 or TMS570 build, no stack or WCET analysis, no cppcheck or MISRA run.
- No simulated world scenario was run; the hashes and verdicts in `drive-chain.md` are not reproduced.
- OSEK and ThreadX task timing was read only in part; the legacy super-loop tick drift against the 9 to 11 window
  was not measured.
- Python parts (plant simulator, gateway tests), the Docker SIL and the legacy scenarios (O12).
- Dem debouncing of the single "command timeout" report, and whether that DTC is ever confirmed.
- `ftti-complete.md`, the bus load budget and the message matrix were not audited.
- O2, O4, O6, O7, O9, O10 of `drive-chain.md` were taken as known and not reviewed again.

## Found while answering (not in the findings above)

- `Com` deadline handling cleared TX buffers whose PDU id equals a timed-out RX PDU id. Fixed: `test_Com_RxTimeout_leaves_tx_signals`.
- Main loops added each late wake-up to the period. Fixed with `Main_Tick.h` (`test_Main_Tick_qm`). Two real-time `start-and-idle` runs: 10 ms messages mean 10.00 ms, INIT to RUN, no DEGRADED. They still fail `cycle_time` on host jitter.
- RUN to DEGRADED with FaultMask 32: bit 5 is the CVC pedal fault. Why it rose in real time is not established; it did not recur in those runs. It still shows during INIT.
- Open: `Swc_RzcSafety` treats any non-zero battery status as a fault, so NORMAL (2) gives DEGRADED safety status.
- Open: `IoHwAb_ReadMotorCurrent` on target (about 1650 at 0 A, by reading) was not checked.
- Open: the `Com` deadline path does not write the cleared value to the RTE slot.
