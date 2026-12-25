# Review of the vehicle profile (XP-70, profile part; steps XP-20 to XP-23)

Reviewed commit: 5c330a35. Line numbers refer to that commit. Reviewer did not write the code.

## Verdict

**Not yet usable as evidence in either direction.** The binding and the standing checks run, but:

- **A pass can hide a violation.** The motor ran backwards for a whole run and every judge passed. The brake was forced off after an emergency stop, the vehicle kept rolling, and every judge passed. With the kill relay open the plant still moves the brake and steering servos.
- **A fail can be caused by the test itself.** A sensor offset, a corrupted status frame, a node restart or an injected frame makes rules fail although the software is right.
- **The imported expectations are partly broken.** A trouble code that never comes cannot fail in 9 imported files, and a later step forgets a trouble code or a state already seen.

## How the claims were tried

- World `worlds/sil.yaml`, seven ECU programs of set `current10`, at most 4 runs at once. All runs listed here were repeated on a clean export of 5c330a35 with the same verdicts.
- "Mutation" means: the value read from an ECU was overwritten before the plant saw it. It stands for a defect in the software output or the actuator.

## Findings

| Id | Severity | File:line | Concrete failure | Proposed fix | Answer |
|---|---|---|---|---|---|
| VP-01 | blocker | `xil/profiles/zonal_vehicle/plant.py:158-163` | The servos ignore the relay. TSR-029 says the relay feeds the motor driver **and the servo circuits**. In the emergency stop run the relay opened at 9.101 s and the brake still went to 100 %, which stopped the vehicle. The real vehicle would coast unbraked. Every shutdown in which the FZC commands the brake looks braked. | With the relay open the servos get no power: hold position, no new command (state what the real servo does without supply). Then decide with the safety concept which stop is required. | Fixed. No document says what the servo does without supply (hw-design.md: 6 V rail behind the relay), so the plant takes no holding torque and no new command: steering stays, brake releases. **Owner decision:** what stops the vehicle after the relay opened. |
| VP-02 | blocker | `xil/profiles/zonal_vehicle/rules.yaml:35-49` | No rule judges direction, torque against command, current with zero command, or brake in the safe state. Mutation "direction = reverse from 7 s" while the CVC asks forward: all pass. Mutation "brake command 0 after emergency stop": vehicle still at 0.67 m/s after 3 s, all pass. Mutation "motor disabled while the pedal is pressed": all rules pass. | Add the rules R1 to R6 below. | Fixed. Rules R1 to R7 added (see the missing rules). |
| VP-03 | blocker | `xil/legacy.py:459`, `xil/oracle/rules.py:692-694` | `dtc_seen` gets an absolute end time as `within_ms`, but the judge counts it from the last step. The run ends first, so a missing code gives "inconclusive", never "fail". Affects HIL-030, 031, 032, 034 and SIL-006, 007, 008, 011, 012. Also, every later step clears the hit: the code 0xE301 was on the bus at 6.104 s, a harmless `env.grade` step at 10 s followed, verdict "1: could not be observed". | A check with no `after_ms` counts from 0 and keeps its hit. The importer writes `after_ms` and a relative `within_ms`. | Fixed. A check without `after_ms` counts from 0 and keeps its hit. |
| VP-04 | major | `xil/oracle/rules.py:692-694`, `xil/legacy.py:188`, `xil/legacy.py:374` | The same reset hits `state_reached` without `after_ms` (36 of 57 imported files have one plus steps). "RUN within 6000" seen at 5 s is thrown away by a step at 6 s. With emergency stop at 6 s and a second step at 8 s the check could not be observed, although RUN was reached. With one step it passes only because one RUN frame still arrives after the step. | As VP-03. | Fixed as VP-03. |
| VP-05 | major | `xil/oracle/rules.py:472-491` (`rules.yaml:154-175`) | `Agreement` excuses no injected fault. `plant.sensor_bias` motor_rpm +600, `bus.corrupt` of Motor_Status (768) and `bus.corrupt` of SC_Status (19) each fail `motor_speed_agrees` or `relay_status_agrees`. The explorer uses all three actions. | Use the `Excuser` for the claim message. Excuse `motor_speed_agrees` while a `motor_rpm` bias is active. | Fixed. The claim message is excused for bus and node faults, `motor_speed_agrees` for a `motor_rpm` bias. |
| VP-06 | major | `xil/oracle/rules.py:153-154` | The excuse after `node.restart` lasts 1 s and ignores `off_ms` (action range up to 5000 ms). A restart of FZC, TCU or BCM (kill for 500 ms) fails `cycle_time`, and FZC also `e2e_protection` (counter starts again), with no software defect. | Excuse until restart time plus boot time plus one period, and drop the stored counter and last time. | Fixed. Excuse lasts off time plus 600 ms boot (measured 511 ms) plus two periods; counters are dropped, the next frame after the excuse is still timed. |
| VP-07 | major | `xil/oracle/rules.py:317-326`, `:359-360` | `when` and `message` triggers accept frames sent by the test. `bus.inject` of Brake_Fault (528, zeros, no valid E2E) fails `brake_fault_event_reaction`: "no response within 50 ms". The CVC is right to reject it. | Skip `from_test` frames in every trigger. Also do not trigger on a frame under a `bus.corrupt` fault. | Fixed. No trigger accepts a test frame or a message under `bus.corrupt`. |
| VP-08 | major | `xil/profiles/zonal_vehicle/plant.py:149-150` | `plant.creep_current` and `plant.overcurrent` draw current but make no torque. The vehicle cannot move by a motor fault (HE-017, HE-019 cannot be produced) and every torque rule is blind. Relay forced closed with 3000 mA standing current in SHUTDOWN: `no_torque_in_safe_state` passes (only `relay_status_agrees` noticed). `overcurrent_cutoff` passes when the bridge is off while 28 A still flows. | Fault current that stands for a shorted switch gives torque. Judge `truth.motor_current_ma` in safe states. | Fixed. Fault current gives torque until the relay opens; `no_current_in_safe_state` and `uncommanded_current` judge the current. |
| VP-09 | major | `xil/profiles/zonal_vehicle/rules.yaml:123-152` | Steering and brake rules start only when the FZC reports the fault. If the FZC never detects a stuck servo, the result is "not applicable", not "fail". Detection time, the larger part of the 100 ms and 50 ms, is never judged. | Trigger on truth: servo position far from command for N ms (needs the command as truth), response safe state. | Fixed. `steering_follows_command` and `brake_follows_command` judge true position against the command frame. |
| VP-10 | major | `xil/oracle/rules.py:426-438` | A reaction counts as done at the first sample where the response holds. Torque zero for one 10 ms step and then drive again passes overcurrent, overtemperature and emergency stop. FSR-003 and FSR-018 require a latch. | Add `hold_ms` or "until restart" to the response and use it for the latched safe states. | Fixed for emergency stop (FSR-018) and overcurrent (SSR-RZC-004): the response must hold until a node is power cycled. |
| VP-11 | major | `xil/profiles/zonal_vehicle/vsm.py:53-68`, `rules.yaml:27-33` | The table of allowed changes is read from the code under test, so a wrong table entry can never fail. It allows LIMP to RUN and LIMP to DEGRADED, which FSR-019 forbids (only reverse change: DEGRADED to RUN). `extra_edges` adds SAFE_STOP to INIT, against the FSR-018 and safe state exit rule "power cycle". | Write the table from FSR-019 and SSR-CVC-016 in `rules.yaml`. If the code differs on purpose, change the requirement first. | Fixed. The table is in `rules.yaml` from FSR-019 and SSR-CVC-016. |
| VP-12 | major | `xil/profiles/zonal_vehicle/rules.yaml:177-186` | `cycle_time` cites FSR-014 (50 ms +/- 5 ms) but allows 38 to 62 ms. A heartbeat every 60 ms passes. The import report says the old 10 % and 15 % jitter checks are still judged "by the standing cycle time rule", which is looser. | Own heartbeat rule with +/- 5 ms; say "looser" in the import report. | Fixed. `heartbeat_cycle_time` holds CVC, FZC, RZC to 50 ms +/- 5 ms; the import report says the other periods are looser. |
| VP-13 | major | `xil/legacy.py:67`, `:361` | Two imported checks fail on the current set because the state is SHUTDOWN. SIL-003: added `state_kept SAFE_STOP` (the SC opens the relay on emergency stop, SSR-CVC-016 allows SHUTDOWN, the profile's own rules call it safe). HIL-030: the old "reached within 5 s" became "Mode 2 to 4 held from 11 s". | Accept SHUTDOWN as a stronger safe state; keep "reached within" as `state_reached`. | Fixed. SHUTDOWN is accepted for SAFE_STOP; "reached within" stays a `state_reached`. |
| VP-14 | major | `xil/profiles/zonal_vehicle/plant.py:176`, `firmware/ecu/rzc/src/Swc_RzcSensorFeeder.c:140-149` | The speed sensor has no direction (`abs(speed)`), and the feeder reports "forward" for any rpm above 0. Rolling back or running reverse reads as forward, which the real quadrature encoder would not do. FSR-021 and TSR-040 cannot be exercised. | Signed direction in the virtual sensor frame (DBC change), or state the gap as a limit of the world. | Recorded as a limit of the world (`plant.py`). **Owner decision:** a signed direction needs a DBC and firmware change. |
| VP-15 | minor | `xil/profiles/zonal_vehicle/rules.yaml:65-85` | The heartbeat limit counts from the last frame, not from the fault. Two lost FZC frames (`bus.drop` 120 ms) fail the rule, although TSR-027/028 define 150 ms plus 50 ms. SG-008 and the requirements conflict; the `why` text records part of it, `conflicts` does not name TSR-027/028. | Decide the requirement. Until then report it as one known conflict, not as a new finding in each run. | **Owner decision.** A relay that opens by 205 ms (TSR-027/028) has the one signature `<ecu>_heartbeat_loss:late`, listed in `known-findings.yaml`; a gap under 150 ms is not judged. |
| VP-16 | minor | `xil/profiles/zonal_vehicle/rules.yaml:58-63` | Response "Mode in SAFE_STOP or SHUTDOWN" is enough. SG-008 and FSR-015/016 require the relay open; a CVC that only claims SAFE_STOP passes the FZC and RZC loss rules. | Require relay open for SG-008, or cite the requirement that allows SAFE_STOP. | Fixed. Heartbeat loss asks for the open relay (FSR-016). Emergency stop keeps SAFE_STOP or SHUTDOWN (FSR-018). |
| VP-17 | minor | `xil/oracle/rules.py:577` | `cycle_time` passes when a cyclic message never appears (only listed as not judged). An uncommitted change in the tree addresses this; it was not reviewed. | Review and commit that change. | Fixed in commit 3a2ac0bd; kept. |
| VP-18 | minor | `xil/profiles/zonal_vehicle/wiring.py:58-74` (code reading) | A killed FZC has zeroed probes, which read as "steer 0 deg, brake 0 %". The plant moves both servos; a dead ECU sends no command. | Hold the last actuator value, or model loss of PWM. | Fixed. An FZC that does not run sends no servo command. |
| VP-19 | minor | `xil/profiles/zonal_vehicle/wiring.py:12-15` | The text says FZC and RZC call neither `Pwm_Init` nor `Dio_Init`. Both do now (`rzc/src/main.c:443`, `fzc/src/main.c:526`), so the fallback path is dead and untested by the world. | Remove the fallback or test it; correct the text. | Fixed text. The fallback is kept, `test_profile.py` tests it. |
| VP-20 | minor | `xil/legacy.py:300` | Old `brake_fault` set a fault flag in the old plant; the import uses `plant.brake_stuck 50`. HIL-032 does not name the change. | Add a remark. | Fixed. HIL-032 names the change. |
| VP-21 | minor | `xil/profiles/zonal_vehicle/rules.yaml:164-175` | `motor_speed_agrees` is tagged SG-002, so SG-002 looks covered. It does not detect loss of drive torque. | Tag it with the software requirement it checks. | Fixed. Tagged SSR-RZC-015. |

## Answers to the other two tables (2026-12-25)

Excuses: done as the table asks, with these differences. `node.clock` is not excused (the tolerance of the cycle time
rules covers the drift). A `bus.flood` excuses its own and every higher identifier, not lower ones: `CVC_Heartbeat`
(0x010) still stops during a flood of 0x011 because starved frames fill the CVC's transmit queue, and stays a finding.
A stuck actuator is excused from the rules about centring and unwanted or missing brake force while it is held.

Missing rules: R1 `uncommanded_current`; R2 `motor_direction_forward` and `_reverse`; R3 `current_within_request` and
`request_zero_at_released_pedal`; R4 `brake_in_safe_state` and `brake_with_open_relay`; R5 `steering_follows_command`,
`brake_follows_command`, `steering_centred_in_safe_state` (the steering rate is a plant property and is not judged);
R6 `drive_torque_lost`; R7 `no_brake_without_command`; R8 the latch of VP-10 and `relay_stays_open`; R9 the three
`invalid_*_ignored` rules. R10 and R11 are not done.

## Injected faults and what each rule must excuse

| Rule | Must excuse | Must not excuse | Today |
|---|---|---|---|
| state_transitions | bus faults on Vehicle_State, kill or restart of CVC | plant faults, faults on other nodes | ok, except VP-06 for long restarts |
| no_torque_in_safe_state | a corrupted or replayed Vehicle_State frame | every plant and node fault | no excuse; not reached in a try |
| no_torque_with_open_relay | nothing | everything | cannot fail: `plant.py` sets torque 0 whenever the relay is open |
| cvc, fzc, rzc heartbeat loss | a `bus.drop` or delay shorter than the tolerated gap | kill, freeze, long drop of that node | VP-15 |
| emergency_stop_request | nothing (a dead CVC must still end with relay open) | all | ok |
| emergency_stop_broadcast | test frames, corrupted 0x001 | node faults | VP-07 by code. An injected 0x001 with Active = 1 and no valid E2E was followed by the safe state (next section) |
| overcurrent_cutoff, overtemperature_cutoff | nothing | all, including node.kill of RZC | ok, weak by VP-08 and VP-10 |
| steering_fault_reaction, brake_fault_reaction | test or corrupted status frames | plant faults | VP-07. A corrupted Brake_Status made the CVC go to SAFE_STOP (next section) |
| brake_fault_event_reaction | test or corrupted Brake_Fault | plant faults | VP-07, shown |
| relay_status_agrees | bus faults on SC_Status, freeze or clock of SC | relay faults | VP-05, shown |
| motor_speed_agrees | bus faults on Motor_Status, `motor_rpm` bias, freeze of RZC | other plant faults | VP-05, shown |
| cycle_time, e2e_protection | bus and node faults on the sender for the whole outage | plant faults | VP-06 |
| frame_sender | `bus.replay` of that identifier | everything else | not tried |
| node_alive | kill, restart, freeze of that node | all other actions | ok |

## Observed software behaviour that no rule reports

With `bus.corrupt` on Brake_Status (513, byte 6, xor 1, 200 ms) the CVC went to SAFE_STOP 80 ms later on a frame with a wrong checksum. TSR-024 says the receiver discards such a frame. Every judge passed. This is one run; the CVC receive code was not read to confirm the cause. In a second run an injected 0x001 (Active = 1, no counter or checksum) was followed by the safe state and `emergency_stop_broadcast` passed; which node reacted was not examined.

## Missing rules, most valuable first

| Rank | Rule | Source | Shown |
|---|---|---|---|
| R1 | Torque request 0 (or safe state) and motor current above 500 mA for 20 ms: relay open within 25 ms | SG-001, FSR-026, TSR-052, HE-017/019 | VP-08 |
| R2 | Direction of torque and motion equals the commanded direction within 50 ms, else motor off | SG-008 (HE-014, HE-018), FSR-021 | VP-02 |
| R3 | Torque and current stay within tolerance of the request, and the request is 0 when the pedal is 0 | SG-001, FSR-022, TSR-041 | only the SC judges this today |
| R4 | In SAFE_STOP or SHUTDOWN the brake is applied (or the vehicle stops within a stated distance) | SS-MOTOR-OFF, FSR-018, TSR-034 | VP-01, VP-02 |
| R5 | Servo position follows its command; steering rate and return to centre | SG-003, FSR-006 to 008 | VP-09 |
| R6 | Drive torque lost while requested: controlled stop within 200 ms | SG-002 | VP-02 |
| R7 | No brake force without a brake command (truth) | SG-005 | no |
| R8 | A safe state stays until power cycle | FSR-003, FSR-018, SSR-CVC-015 | VP-10 |
| R9 | A receiver does not act on a frame that fails E2E | FSR-013, TSR-024 | previous section |
| R10 | Battery under or over voltage: limit or stop; temperature derating at 60 and 80 degC | SG-006, TSR-009 | no |
| R11 | Loss of the Safety Controller is noticed | SG-008 (HE-012) | no |

SG-007 (obstacle) cannot be judged: the POSIX build has no lidar input, which `actions.py` states.

## Legacy import: 10 files compared

Random sample: HIL-007, 010, 011, 012, 030, 032, 052, 053, SIL-002, 003. All 10 were also run: 8 pass, HIL-030 and SIL-003 fail (VP-13).

| File | Lost or changed meaning |
|---|---|
| HIL-007 | none; RUN and frame presence kept (10 s window from the old default) |
| HIL-010, 011, 012 | period 50 ms +/- 15 % replaced by presence in the last second; declared, but the standing rule is looser (VP-12) |
| HIL-030 | "DEGRADED or SAFE_STOP within 5 s" became "Mode 2 to 4 from 11 s on" (VP-13); code 0xE301 added, cannot fail (VP-03) |
| HIL-032 | other injection (VP-20); added code 0xE202 cannot fail (VP-03) |
| HIL-052 | request bytes and identifier correct; VIN content lost, declared |
| HIL-053 | request bytes correct; positive response 0x62 and value lost, declared |
| SIL-002 | "RUN within 15 s" became "RUN kept from 6 s on" (stricter, not declared); added rpm check |
| SIL-003 | emergency stop steps and seven checks kept; added `state_kept SAFE_STOP` fails on SHUTDOWN (VP-13) |

Seen outside the sample while checking VP-03: SIL-012 describes rapid steering oscillation and 100 % brake with the overcurrent; the import has a steering servo stuck at 45 deg and no brake.

## Not checked

- Worlds `bench`, `bench-mixed`, `sil-godot`, `sil-realtime`; the Godot plant; boards and XCP.
- `features.py` (coverage, not a judge) beyond reading; `known-findings.yaml` is empty.
- The other 47 imported files line by line; the old runners' code beyond the points named above.
- `frame_sender` and `state_transitions` mutations; VP-10, VP-11 and VP-18 come from reading the code, not from a run.
- Plant parameter values against hardware data sheets. Gravity, rolling, brake and heat signs were read; no energy balance was computed. Current does not depend on speed or battery voltage (documented as current regulation).
- Codec: virtual sensor names, scales (all 1) and ranges match the DBC, and motor PWM scale 0..10000 matches; the steering pulse and brake duty units on real timer hardware were not checked.
- Unit tests of the profile were not run. Uncommitted changes made by others during the review (`xil/oracle/rules.py`, `plant.py`, `world.py`, Godot, firmware) are not reviewed.
