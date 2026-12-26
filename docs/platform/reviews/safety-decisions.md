# Independent review of the safety decisions (SDP-10, GX-3)

Two reviewers who had written none of it read the change `origin/main..6b0a7dae` on 2026-12-25. Each finding has an
answer. The answers are in the commits after that one.

## Review A: Safety Controller and CVC

Scope: `git diff origin/main..HEAD` (head 6b0a7dae) for `firmware/ecu/sc`, `firmware/ecu/cvc`,
`firmware/platform/tms570`, `model/ecu_sidecar.yaml`, `gateway/taktflow_vehicle.dbc`.
"Proven" means a unit test or a scenario in a private copy showed it. "Read" means from the code or text only.
Paths below are under `firmware/ecu/` unless written otherwise.

### Findings

| Id | Severity | File:line | Finding | Proof | Answer |
|---|---|---|---|---|---|
| A1 | high | `sc/src/sc_relay.c:122`, `sc/src/sc_main.c:262-272` | SWR-SC-027 says a zone that reports DEGRADED or LIMP for more than 5 s must open the relay. No relay trigger looks at the content fault, so the relay stays closed. The gap is older than this change, but the change rewrote this requirement text. Building it as written would open the relay after 5 s of LIMP, while SD-13 keeps LIMP until a restart, so the two also contradict each other. | Proven: unit test, CVC heartbeat in DEGRADED for 20 s, content fault set, relay not killed. | Decided (SD-40): the reaction is withdrawn from SWR-SC-027. DEGRADED and LIMP are states in which the vehicle may drive; the content fault stays visible in `SC_Status`. Marked for the safety owner. |
| A2 | medium | `sc/src/sc_heartbeat.c:111`, `:160-175` | The confirmation count is only cleared after 3 good heartbeats. "2 lost, 1 good" three times in a row opens the relay, although no gap is longer than the allowed two. SSR-SC-005 says a heartbeat in the confirmation time cancels the timer and clears the timeout. On a lossy bus this is loss of drive, then full brake and no steering. | Proven: unit test, relay killed at the third double loss. | Fixed: a heartbeat clears the confirmation at once. Test `test_HB_every_third_heartbeat_keeps_the_relay`, red before. |
| A3 | low | `sc/src/sc_heartbeat.c:160`, `sc/src/sc_main.c:270` | Two lost heartbeats, which SD-02 calls tolerated, already set "timed out". The SC state goes to FAULT and has no way back, so `SC_Status` reports FAULT until power off with the relay closed. The real margin is about 10 ms, not the "20 ms late" of design 3.2, because the timeout fires 50 ms after the cycle of the last frame. | Proven for "timed out" after 2 lost frames (unit test). FAULT state and margin: read. | Fixed: an unconfirmed timeout no longer sets the state FAULT. Design 3.2 gives the real margin now. |
| A4 | high (design) | `sc/src/sc_plausibility.c:123-138`, design 3.3, `xil/profiles/zonal_vehicle/plant.py:5-7` | Both current checks assume that motor current follows the torque request. The bridge is a BTS7960 driven by PWM, and no current loop is described. On a real motor the current follows the load. At 30 % request, less than 1750 mA for 500 ms (downhill, rolling, wheels off the ground) opens the relay. A start or stall current more than 1000 mA (or 20 %) above the table for 50 ms also opens it. The hazard is loss of drive with full brake and no steering in normal use. | Read. The simulated plant makes current equal to duty, so no scenario can show it. Measure on the motor, or add a current loop, before a vehicle. | Accepted as open: design 3.3 asks for a measured table or a current loop before a vehicle drives, new row in section 5. |
| A5 | medium (design) | `sc/src/sc_plausibility.c:284`, design 3.3 | Design 3.3 says the measured current is up to 40 ms old, but "request 0 and more than 500 mA" allows only 30 ms. A pedal released in one step, or an obstacle stop at high torque, can open the relay while the old value or the decaying current is still seen. That would remove steering during an obstacle stop. | Read. Not seen in the simulation: sharp release and obstacle stop at full pedal both passed, there the current follows at once. | Not seen in the simulation: 400 pedal releases with shifted starts, the relay stayed closed in all of them (`docs/platform/reports/campaign-002.md`). On the motor it belongs to A4 and is measured together with it. |
| A6 | low | `cvc/cfg/Com_Cfg_Cvc.c:630` | The CVC does not check E2E on `SC_Status`, although the SC sends a CRC. SD-31 and the new INIT guard now rely on its alive counter and relay bit. The configuration is older than this change. | Read. | Accepted, new row in section 5 of the design. |
| A7 | low | `cvc/src/Swc_CvcCom.c:101`, `cvc/src/Swc_VehicleState.c:989`, `sc/src/sc_plausibility.c:217` | Three lines can be broken and all unit tests still pass: the latch of the silent SC, the steering fault that keeps DEGRADED from going to RUN, and the reset of the current debounces when a value is missing. | Proven: mutations M14, M12, M3 below. | Fixed: a test for each of the three lines. |
| A8 | low | `cvc/src/Swc_Pedal.c:510`, `:553` | SD-19 and SD-34 ask for a released pedal after an obstacle, a cutoff and at RUN, but not after a pedal fault. When the fault latch clears with the pedal held, torque comes back by itself (by the ramp). | Read. | Fixed: a pedal fault asks for a released pedal too. Test `test_Torque_needs_release_after_pedal_fault`, red before. |
| A9 | low | `firmware/platform/posix/include/Sc_Cfg_Platform.h`, `cvc/src/Swc_VehicleState.c` | The POSIX timing set keeps very long SC times (heartbeat 1.5 s plus 0.2 s, creep 0.8 s, lost current 1.5 s), which design 3.2 and 3.3 do not mention. HIL builds compile out the SD-14 guard, drive lost, lost temperature and `SC_KILL`, and the HIL relay never opens. Results from these builds say nothing about the new decisions. | Read. | Written into design 3.2. |

### What was checked, in order, and what was found

1. Decisions and requirements against behaviour.
   - SC relay, heartbeat, CAN age, plausibility and creep code: A1, A2, A3. Lost `Motor_Current` opens after 100 ms,
     a lost `Vehicle_State` counts as 0, the relay does not close on an old current, the kill latch holds.
     No counter wrap with an effect was seen. A wrong CRC and a repeated alive counter count as lost.
   - CVC state table and `MainFunction`: no new way out of SAFE_STOP except SHUTDOWN in the production timing set.
     INIT waits for the listed faults and for a fresh `SC_Status` with a closed relay. LIMP has no way back.
     The silent SC gives SHUTDOWN. No path into RUN with a listed fault was found.
   - CVC pedal release, torque zero in the safe state, DTC report count, heartbeat debounce (14 cycles): as designed,
     except A8.
2. Design tables against constants. Target values of 3.2, 3.3 and 3.5 match the code (6 and 2 ticks, 250 and 50,
   20 %, 1000 mA, 5, 50 and 3 cycles, 10 and 20 cycles, 35 cycles, 5 %, 5 cycles, 30 rpm, 1 s). Pedal limits of the
   CVC in DEGRADED and LIMP (75 %, 30 %) match the RZC mode limits. Differences: A3, A9.
3. Unsafe or contradicting design: A1 (SWR-SC-027 against SD-13), A4, A5, A3 (text of 3.2).
4. Mutations. Each was run with all unit tests of the unit (SC 311 tests, CVC 409 tests).

| Id | Broken line | Result |
|---|---|---|
| M1 | relay opens on lost `Motor_Current` | caught (3 fail) |
| M2 | `Vehicle_State` becomes lost | caught (1) |
| M3 | debounces reset when a value is missing | NOT caught |
| M4 | lost request counts as 0 after the relay closed | caught (1) |
| M5 | INIT guard: relay open | caught |
| M6 | INIT guard: pedal fault | caught |
| M7 | INIT guard: motor cutoff | caught |
| M8 | INIT guard: derating 0 | caught |
| M9 | drive lost needs a fresh `Motor_Current` | caught |
| M10 | SHUTDOWN needs a fresh speed | caught |
| M11 | DEGRADED stays while temperature is lost | caught |
| M12 | DEGRADED stays with a steering fault | NOT caught |
| M13 | heartbeat brake bit merged in the state machine | caught |
| M14 | silent SC stays latched | NOT caught |
| M15 | torque zeroed with the safe state | caught |
| M16 | no torque with a pedal pressed at RUN | caught |
| M17 | a rail reading is no released pedal | caught |
| M18 | lost temperature is seen | caught |
| M19 | relay change is told at once | caught |
| M20 | state machine overrules a late relay bit of a silent SC | caught |

Scenarios run in the simulation with firmware built from this head (target timing): full pedal released in one step
and pressed again, and an obstacle at full pedal. Both passed.

### Not checked

- No board, no target build for TMS570 or STM32, no disassembly. The startup assembly change was only read.
- No MISRA, coverage or static analysis run. No full xil test suite and no campaign.
- RZC and FZC code only where the SC or CVC depends on it. BSW (`Com`, `Dem`, E2E) only at single points.
- The generated CVC configuration, the DBC and the sidecar were not checked signal by signal, and the generator was
  not run again. The 24 bit trouble codes and the new UDS address were not tested.
- The safety documents other than the design were read only around the findings.
- Uncommitted changes in `xil/` appeared in the work tree during the review (not made by this review). The scenario
  copy includes them.

## Review B: front and rear zone, BSW, tools, rules and requirements

Reviewed: `git diff origin/main..6b0a7dae`, limited to the folders in the brief. During the review the branch moved to
1fecc490. That commit changes only CI, generated tests and pipeline tools, none of them in the reviewed folders.

"Proven" means a run in a changed copy of the tree (simulated world, programs built from this commit) or a call of the
real Python code. "Read" means found by reading only. No board was used.

### Findings

| id | severity | file:line | finding and failure scenario | proof | Answer |
|---|---|---|---|---|---|
| B1 | high | firmware/ecu/fzc/src/Swc_Lidar.c:202, :221 (SD-18) | The braking distance trusts one speed value that no unit checks. An encoder that reads low (lost pulses, wrong channel) passes E2E and the deadline, the FZC brakes too late and the car reaches the obstacle. This is not in the accepted risks. | Proven: RZC copy that reports a quarter of the speed, obstacle-at-full-speed: `no_collision` fails at 11.87 s. Only the test oracle `motor_speed_agrees` notices the wrong speed, no ECU does. | Fixed (SD-38): the closing speed of the lidar replaces a motor speed that is too low. |
| B2 | high | xil/profiles/zonal_vehicle/rules.yaml:560, known-findings.yaml:16 | The excuse for the far lidar (SD-05) starts at an offset of 1 cm. Any scenario with such a bias has `no_collision` passed, and all obstacle findings count as known. A 1 cm error cannot explain a crash, so a real brake defect passes. | Proven: FZC copy with 8 % lidar brake, lidar offset +1 cm, full speed: the car hits (obstacle_m below 0.05), `no_collision` does not fail. `known_as` says "yes" for `obstacle_braking` and `no_collision`. | Fixed: a collision is explained from 25 cm on, a late braking from 5 cm on. Tests for 24 and 25 cm. |
| B3 | medium | xil/profiles/zonal_vehicle/known-findings.yaml:32-61 | The accepted risk is "while the FZC is down" (1.6 s and its start). The rows only ask that the scenario holds a kill, freeze or restart of the FZC, at any time and of any length. An FZC that does not brake again after its restart would count as known. | Proven: `known_as` says "yes" for `obstacle_braking`, `obstacle_emergency_force`, `brake_with_open_relay`, `brake_with_silent_sc` with one FZC restart in the steps. No time is looked at. | Fixed: the rows are gone from the known list. The rules set the FZC aside only while it is down, and judge it again 200 ms after its start. |
| B4 | medium | firmware/ecu/fzc/src/Swc_Brake.c:69 (SD-21) | A servo at half the nominal rate (1 % per cycle) is healthy for the travel model, now for every brake step. It needs 500 ms to 50 % instead of 250 ms, the SD-18 distance assumes 250 ms, and no fault or code is reported. This is not in the accepted risks. | Proven: plant brake rate 101 %/s: `obstacle_braking_force` fails (43 % at 450 ms), Brake_Status reports no fault. No collision in this one run. | Accepted, new row in section 5 of the design; design 3.6 names the longer way. |
| B5 | medium | firmware/ecu/rzc/src/Swc_Motor.c:181 | Stall and direction faults are now latched until a power cycle. SD-36 decides this for overcurrent only, SWR-RZC-013 and -014 ask no latch. A blocked wheel for 500 ms (a kerb, a steep start) ends the drive until the key is cycled. | Read. | Decided (SD-37): the CVC goes to SAFE_STOP for these faults, and only a power cycle ends that. The latch takes nothing away. |
| B6 | medium | firmware/ecu/fzc/src/Swc_Steering.c:422-444 (SD-10) | A sensor that fails 2 of every 3 readings never reaches "three in a row": no fault and no trouble code, for any length of time. The plausibility check then runs every third cycle, so a stuck servo is found after 150 ms instead of 50 ms (SG-003 gives 100 ms). | Proven: FZC copy with 2 of 3 SPI reads failing, then steer stuck: fault at 10.151 s for a stuck start at 10.000 s, `steering_follows_command` fails. "Never reported" is read. | Fixed: a score instead of a counter (design 3.6), and the plausibility check goes on through a missing reading. |
| B7 | medium | docs/safety/design/safety-decisions.md section 3.6, 5; rules.yaml:559 (SD-18) | The braking distance assumes flat ground. On a downhill road the car may not stop before the obstacle. The rule excuses slopes of 6 % and more, but the table of accepted risks does not name this hazard, so no person has accepted it. | Read. The limit of 6 % was not checked by a run. | Accepted, new row in section 5 of the design. |
| B8 | low | firmware/ecu/rzc/src/Swc_TempMonitor.c:200 | `TM_TempFault` is only cleared at init. Before, the watchdog reset cleared it. Now one failed temperature read leaves MotorFaultStatus = overtemperature until a power cycle, also when derating is back at 100 %, and the CVC treats a motor fault as a reason to stop or to stay in INIT. | Read. | Fixed (SD-39): three bad readings in a row, until then the last derating holds. |
| B9 | low | docs/safety/requirements/technical-safety-reqs.md:775 (TSR-031) | The changed list says FZC and RZC feed the watchdog at bus-off. The unchanged rationale below still says "A CAN failure will prevent the watchdog feed and cause a hardware reset". | Read. | Fixed. |
| B10 | low | docs/safety/requirements/technical-safety-reqs.md:281 | It still says: a SPI failure is retried once, then a steering sensor fault is declared. The text changed for SD-10 (same file) and the code wait for three bad cycles; the code has no retry. | Read. | Fixed. |
| B11 | low | gateway/taktflow_vehicle.dbc:352 | The signal comment still says "16-bit UDS DTC number", the signal is 24 bit (SD-26). | Read. | Fixed. |
| B12 | low | xil/profiles/zonal_vehicle/rules.yaml:372 | `early_on_change` allows every frame with a changed RelayEnergized to come at any earlier time. A relay bit that toggles in every frame would pass `cycle_time`, however fast the frames come. | Read. | Fixed: two early frames in a row fail. Test with a relay bit that toggles. |

### What I checked, in order

1. FZC and RZC behaviour
   - Braking distance: the code matches `max(50, 20 + v/4 + v*v/500)`, at most 400 cm. No overflow for any 16 bit rpm.
     Unit of rpm to cm/s matches the stated wheel and gear. Lost speed: Motor_Status has a 300 ms deadline on the FZC,
     the start value is "timed out", so the distance is 400 cm until a speed arrives. See B1 for a wrong speed.
   - A stop keeps its distance until the car stands. Downhill run at 5 % with an obstacle: no rule failed.
   - Brake travel model: stuck in mid travel is seen; slow servo see B4. A latched fault now forces 100 %.
   - Steering latch: three in a row, held output, then latch and repeated codes. See B6.
   - Watchdog after SD-30 and SD-32: FZC feeds unless the self test failed, RZC likewise. Overcurrent, stall, direction,
     CAN loss and temperature each still have their own motor-off path. I found no fault without a reaction.
     The "RAM test" condition is the boot self test result, not a test per loop as TSR-031 words it.
   - Derating is a cap for both signs. Shoot-through guard reads both outputs before and after; the STM32 port cannot
     read them yet (stated in the design). Overcurrent latch: in the motor component, power cycle only.
   - Repeated trouble codes: Dem counts one occurrence per failed episode, broadcasts and writes NvM once per
     occurrence, and stops at 255. No flood from the per-cycle reports.
   - Com Motorola signals: pack and unpack walk the sawtooth order correctly, bounded at 8 bytes, 32 bit shadow and
     safe value handled. Only the 24 bit DTC number uses it. Read only, no new test of other lengths.
   - Dem clear and store: cleared counts are written; a write happens only when a count was not zero.
2. Rules, broken on purpose in a copy. These 12 failed as they should:

   | rule | what was broken |
   |---|---|
   | obstacle_braking | FZC brakes from a fixed 50 cm |
   | obstacle_braking_force | FZC brakes with 8 % |
   | no_collision | both of the above |
   | torque_after_obstacle | CVC does not ask for a released pedal |
   | brake_with_silent_sc | CVC does not notice a silent SC |
   | brake_with_open_relay | CVC state machine ignores the relay report |
   | motor_current_lost | SC does not watch for a lost Motor_Current |
   | fzc_heartbeat_loss | SC heartbeat timeout three times longer |
   | uncommanded_current | SC creep check never trips |
   | vehicle_state_lost_current | SC creep check never trips |
   | motor_temperature_lost | CVC ignores a lost Motor_Temperature |
   | steering_follows_command | FZC plausibility check off |

   `no_run_with_fault` was not shown either way: with the INIT guard removed, an e-stop or a hot motor at start still
   led to SAFE_STOP without passing RUN, by another path of the state machine.
   Stand-ins with lag only count while the named message is disturbed. `brake_with_open_relay` now needs the SC to
   report the open relay; `brake_with_silent_sc` still covers a relay the SC reports as closed, with 450 ms.
3. Requirement texts: watchdog, heartbeat periods, braking zones, steering fault, stall (B5, B9 to B11). Text inside
   HITL-LOCK blocks was not judged.
4. Design decisions: unsafe or not covered are B1, B4 and B7. B6 is a gap inside SD-10.

### What I did not check

- ICU, TCU and the generated configuration files line by line; `tools/arxml` and `tools/arxmlgen` beyond the changed
  lines of the reader, the converter and the Com template; no regeneration run.
- The unit tests of the changed components and the platform tests were not run.
- `xil/tests` was not reviewed for weak assertions.
- Rules not broken on purpose: all heartbeat rules except FZC, cycle times, start-up rules, diagnostic rules,
  `obstacle_emergency` and its force rule, `brake_fault_backup`, the relay-closing rules.
- CVC and SC firmware only as far as needed to break a rule.
- Real time runs, HIL timing and the STM32 and TMS570 ports.
