# Closing independent review (XP-70, GX-3)

Reviewed: the committed state `62d20ca4`. Part 1: `git diff 4328ceca 62d20ca4` for `firmware`, `tools/arxmlgen`, `model`
and `gateway`, against `docs/safety` and `docs/aspice/software/sw-requirements`. Part 2: XP-03 (`52b8bc98`) as it
stands at `62d20ca4`. Part 3: `xil/oracle/rules.py` and `xil/profiles/zonal_vehicle/rules.yaml` from `29ce7246`. Line
numbers are those of `62d20ca4`. Later changes in the work tree were not reviewed.

## Verdicts

| Part | Verdict |
|---|---|
| 1a FZC (brake check, lidar score, event messages) | **Accept.** No failure found in the three changes by reading. The new event messages open one stale value at the CVC (V7). |
| 1b CVC (obstacle, lidar loss, stuck pedal, derating) | **Not accepted.** A Lidar_Distance that fails the E2E check leaves the CVC in RUN with a clear zone and full torque (V1). |
| 1c Safety Controller | **Accept** by reading. Nothing ran on a board. |
| 1d CAN driver, Dem, CanTp, Dcm | **Accept with a fix** (V6). |
| 2 XP-03 | **Not accepted.** Both runners ignore a key that every scenario file has, and some checks cannot fail on a silent node (V3 to V5). |
| 3 Oracle rules | **Not accepted.** `excused_latch` can switch a rule off for the rest of a run (V2). |

## Findings

| Id | Severity | Where | Concrete failure | Proposed fix | Answer |
|---|---|---|---|---|---|
| V1 | major | `firmware/ecu/cvc/src/Swc_VehicleState.c:570-573`; `firmware/bsw/services/Com/src/Com.c:527-545`; `model/ecu_sidecar.yaml` (`com_e2e_safe_values`) | After 3 failed checks Com writes 0 to every signal of 0x220 (zone clear, status ok) and sets the quality `E2E_FAIL`. That quality stays also when the frames then stop, so it never becomes `TIMED_OUT`. `lidar_lost` asks only for `TIMED_OUT`, so there is no DEGRADED, and `Swc_Pedal` gives torque again. Harness with the real `Com.c`, `E2E.c` and `Com_Cfg_Cvc.c`: zone 2 for 20 cycles, then bad frames, then silence: zone 0, status 0, quality `E2E_FAIL` at cycles 23, 29 and 39. In the braking zone the FZC brakes while the CVC drives against it (TSR-019, TSR-021, SWR-CVC-016 safe default). `test_Lidar_one_bad_frame_changes_nothing` calls `E2E_FAIL` one bad frame; Com sets it only after 3. | Give ObstacleZone the safe value 4 and SensorStatus the safe value 2, and count `E2E_FAIL` as lidar lost. Test through Com with bad frames, then silence. | Fixed: any quality but fresh gives DEGRADED, and the pedal keeps the last valid zone, so torque stays away (`test_Lidar_message_corrupted_is_degraded`, `test_Obstacle_zone_survives_a_lost_message`). |
| V2 | major | `xil/oracle/rules.py:490-501` (`ForbiddenWhile._excused`); `rules.yaml` rule `derating_opens_relay` (`excused_latch: sc`) | `explained` is set by any sample with the relay open during any excuse, whatever opened it and whether or not the rule's condition holds. Only a later power cycle of the SC clears it, not a relay that closes again. Run through the rule: an R17 trip (warm motor, FaultReason 2, relay open) at 8 s is FAIL alone. It is NOT_APPLICABLE after an SC restart at 0.5 s whose relay closed again at 1.5 s, and NOT_APPLICABLE after a 100 ms `bus.drop` of Motor_Current before the relay first closed. | Clear `explained` when the required signal holds again outside an excuse. Test: excuse, relay closes again, second trip fails. | Fixed: a relay that closed again ends the excuse (`test_a_relay_that_closed_again_does_not_excuse_a_later_derating_trip`). |
| V3 | major | `test/sil/verdict_checker.py:331-345`, `1419`, `1783`, `2272-2295`; `test/hil/hil_runner.py:787-795` | `motor_rpm` is 0 after `reset()`, so `motor_shutdown` passes when no Motor_Status is ever received (SIL and HIL). `no_stuck_signals` logs "insufficient samples" and passes. `no_active_faults` passes with no frame. Run on monitors that received nothing: all pass. A dead RZC or a dead bus satisfies "motor stopped". | Fail a value check that has no sample: ask for at least one Motor_Status after the observation start, two frames per listed id, one live bus frame for `no_active_faults`. | Fixed. Every verdict of both runners was checked. A verdict without evidence now fails: vehicle state and fault priority (no `Vehicle_State`), motor stopped, tracking and unchanged RPM (no `Motor_Status`), no active faults (no live frame), stuck signals, alive counter, jitter and heartbeats (empty list or too few frames), HIL heartbeat (under half of the due frames), MQTT and HTTP (named field missing), file (no path), analysis steps that analysed nothing, a scenario without verdicts. `can_absence`, `can_message_absent` and `heartbeat_loss` expect silence and need no frame. HIL fault injection never published (`os` not imported); fixed, and a failed publish fails the step. |
| V4 | minor (XP-03 definition of done) | `test/sil/verdict_checker.py:776` (`scenario_timeout` unused); `test/hil/hil_runner.py:556` (`timeout_sec` unused) | All 16 SIL and 37 HIL files have `timeout_sec`. It is logged and passed to `_execute_step`, which never reads it. A scenario of 600 s with `timeout_sec: 30` passes. | Enforce a deadline over steps and verdicts, or remove the key from the files and the strict readers. | Applied. `timeout_sec` is a wall-clock deadline over setup, steps and verdicts in both runners: waits are cut to it, the scenario fails with `Scenario timeout`, teardown still runs. A blocking call without a bound of its own is judged when it returns. No scenario file changed. |
| V5 | minor | `test/sil/verdict_checker.py:1397-1402` (`_find_frame`) | With the default `match`, any frame since the observation start is judged and `within_ms` is not applied. An E-stop frame 30 s after the start passes `within_ms: 100`. Used by `sil_003` and `sil_015`. | Judge only frames inside the limit, counted from the stimulus or the observation start, or drop the key for `can_message`. | Applied. A given `within_ms` (HIL `can_message`: `timeout_sec`) limits the evidence. It is counted from the last stimulus step, else from the observation start, for `can_message`, vehicle state, fault priority, motor stopped and tracking, DTC, heartbeat loss, steering and MQTT; HTTP applies it to the request. Not run against the SIL stack or the HIL bench, so a limit in a file may now prove too tight there. |
| V6 | minor | `firmware/bsw/services/Dcm/src/Dcm.c:492-495` | New with functional addressing: one request buffer. A tester sends `22 F1 90` physically and then the usual `3E 80` functionally. Both arrive in the same 10 ms CAN read, before `Dcm_MainFunction`. The second overwrites the first, and the physical request is never answered. By reading. | Do not take a functional request while a request is pending (or keep its own buffer). Test with both calls before one `Dcm_MainFunction`. | Fixed: a functional request does not displace a waiting one (`test_Dcm_functional_does_not_displace_a_waiting_request`). |
| V7 | minor (fails safe) | `firmware/ecu/fzc/src/Swc_FzcCom.c:292-298`; `firmware/ecu/cvc/cfg/Com_Cfg_Cvc.c:636` (0x210 has no timeout); `Swc_CvcCom.c:282` | The FZC resets (watchdog) while a brake fault is on 0x210. After the restart it has no fault and no release count, so it sends nothing on 0x210. The CVC keeps the old fault type, which wins over the 0x201 status, and cannot leave DEGRADED or SAFE_STOP until its own power cycle. Before `0c6e165a` 0x210 was not sent. By reading. | Start `FzcCom_FaultRelease` at its full value in `Init`, so a restart sends 10 frames with 0, or give 0x210 a timeout with a fail-safe rule. | Fixed: ten frames without a fault after every start (`test_FzcCom_reset_clears_the_fault_of_before`). |

## What held

- Brake during a lidar stop, by reading: a servo stuck at the start or in mid travel falls behind the range by 1 percent
  per cycle; a new command does not extend the time; a held brake keeps the range check; a moving command after the
  obstacle ends the episode after 120 cycles.
- Lidar: the release needs 50 good calls and the score drains in 6, so a distrusted sensor is not released early.
  A sensor that stops reaches the fault zone.
- Event messages: `Swc_FzcCom_TransmitSchedule` runs after Brake and Safety in the task body; 0x211 has a 150 ms
  timeout at the CVC.
- FDCAN: the store of finished buffers cannot overflow (checked before each add); a buffer that ends inside the add is
  kept; the abort mark belongs to the current frame.
- SC: an E-stop frame is not hidden by a later frame of the same cycle; `SYSESR` is kept before `_c_int00`, carried
  over `_memInit_` and used once.
- CanTp: functional requests are single frames only and never break a physical reception; all four ECUs with a channel
  have the physical PDU id as `rxPduId`.
- `test/tools/test_scenario_checks.py`: 95 passed. `xil/tests/test_oracles.py`: 302 passed. All 53 SIL and HIL files
  load under the strict readers; `iso_reference` is read by neither runner and is taken as metadata.

## Not checked

- No `xil` world, campaign or scenario ran, no ECU program was built, nothing ran on a board or a HIL bench.
- No firmware unit test ran and no mutation run was made (another measuring campaign used the computer). Parts 1a, 1c
  and 1d rest on reading.
- `sc_hw_posix.c`, `sc_startup.S` and the linker file were read, not built.
- `tools/arxmlgen`, the ARXML and the generated configs were read only where a finding led there.
  `gateway/plant_sim_py` and `ws_bridge` changes were not judged. No MISRA or WCET.
- XP-03: the MQTT payload arguments were compared with the plant simulator, not run against it.
- Oracle: `Row`, `Combination`, `Excuses`, the cycle time change and `reset_nodes` were read; only `excused_latch` was
  attacked with runs. `bounded_by` keeps the value of the last stimulus of a row, as the plant does.
- Harnesses are outside the repository.
