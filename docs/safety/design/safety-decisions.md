---
document_id: SAFETY-DECISIONS-001
title: "Design: decisions on the open safety questions"
version: "1.0"
status: active
---

# Design: decisions on the open safety questions

The exploration platform found defects and 35 open questions (`docs/platform/reports/drive-chain.md`, rows O, R and
S). This document gives the answer to each question, the reason, and the design that carries it out.

- **Approval**: the safety owner ordered on 2026-12-25 that the proposed answers are documented and carried out.
- **Still to do by the safety owner**: the review of the changed requirement texts. The old review comments in the
  requirement documents (`HITL-LOCK` blocks) speak about the old texts.
- **Not approved**: buying parts. Decisions that need a new part say what holds until then.
- **Not proven**: every number here is judged in the simulated world. No board has run it.
- Carried out by `docs/plans/plan-safety-decisions.md`.

## 1. Overview

| Id | Question | Decision | Rows |
|---|---|---|---|
| SD-01 | What brakes when the kill relay opens | The brake servo gets its own fused supply; the relay cuts motor and steering | TSR-029 |
| SD-02 | Lost heartbeat takes 130 ms, SG-008 gives 100 ms | Heartbeats every 20 ms; the SC opens the relay 80 ms after the last one | O2 |
| SD-03 | Shorted switch at low torque is not seen | Too much current: 20 %, at least 1000 mA, 50 ms | R37 |
| SD-04 | A hot motor opens the relay | Derating is a cap, as TSR-009 says; too little current is judged after 500 ms | R17 |
| SD-05 | Lidar reads too far inside its range | Accepted for the demonstrator; needs a second sensor | R36 |
| SD-06 | Lost `Motor_Current` or `Vehicle_State` at the SC | A lost `Motor_Current` opens the relay after 100 ms; a lost `Vehicle_State` counts as torque 0 | R23 |
| SD-07 | The RZC switches the motor off and the CVC does not know | The CVC reads `Motor_Current.MotorEnable`: torque asked and motor off for 50 ms gives SAFE_STOP | R32, R33 |
| SD-08 | Lost `Motor_Temperature` | DEGRADED | R34 |
| SD-09 | Lost `Steering_Status` or `Brake_Status` | The CVC also reads the fault bits of `FZC_Heartbeat` | R35 |
| SD-10 | One bad steering reading disables the servo | Three readings in a row (30 ms) or two of three, then the latch | R30 |
| SD-11 | Creep guard has no margin | 30 ms instead of 20 ms | R2 |
| SD-12 | The CVC leaves SAFE_STOP by itself | Never back to INIT; the way out is a power cycle | R31 |
| SD-13 | RUN to LIMP, LIMP after cooling | Only over DEGRADED; LIMP holds until a restart | R13 |
| SD-14 | RUN with an active fault | A fault that is present blocks INIT to RUN | R8 |
| SD-15 | Bus-off "no recovery" | The controller may send again; motor and brake stay latched | R6 |
| SD-16 | Start-up times of 1, 2 and 5 s | 2 s everywhere | S12, R1, F6 |
| SD-17 | Conditions to close the relay | Approved as built, written into the requirements | R18 |
| SD-18 | Too fast to stop for an obstacle | The braking distance follows the speed | R21 |
| SD-19 | The vehicle drives on by itself after an obstacle | The pedal has to be released first | R20 |
| SD-20 | Slower check of a stuck brake in a lidar stop | Approved: no torque is asked for in that stop, SS-MOTOR-OFF holds already | R22 |
| SD-21 | Brake step reported as a fault while the servo travels | The travel model of the lidar stop applies to every brake step | O4 |
| SD-22 | Lidar one in three, 2 s recovery, servo allowances, event windows of 3 | Approved as built | R20, R22, R27 |
| SD-23 | Meaning of byte 4 of 0x100 | It is the torque request | O3 |
| SD-24 | Derating told within 10 ms | 200 ms, a motor heats over seconds | R14 |
| SD-25 | Documents with different time limits | `safety-goals.md` wins; for the codes of 0x211 the DBC wins | conflicts in `rules.yaml` |
| SD-26 | Diagnostic addresses and trouble codes | TCU 0x7E3 and 0x7EB; 24 bit codes; cleared counters are stored | R24, R25 |
| SD-27 | Range of the motor current sensor | A sensor of 40 A or more, at its own supply, with a divider | R3 |
| SD-28 | Watchdog wiring of the SC | Its reset must not look like a power-on | R18 |
| SD-29 | Driver steering and braking, D1 to D9 | All nine proposals accepted | XP-51 |
| SD-30 | An RZC with an overcurrent stops feeding its watchdog | It keeps feeding; new row R38, found while writing this | R38 |
| SD-31 | The Safety Controller itself fails: the relay drops and nobody brakes | The CVC watches `SC_Status`: silent for 350 ms counts as relay open; new row R39 | R39 |
| SD-32 | Watchdog of FZC and RZC at bus-off | It is fed: a reset would clear the brake and motor latches | review of SDP-04, SDP-05 |
| SD-33 | Lost zone heartbeat in LIMP | SAFE_STOP, as in RUN and DEGRADED | review of SDP-03 |
| SD-34 | Pedal already pressed when RUN begins | No torque until the pedal was in its dead zone once | review of SDP-03 |
| SD-35 | Stored SAFE_STOP keeps the CVC in INIT after a restart (SWR-CVC-013) | Not built; a fault that is still present blocks the start (SD-14) | review of SDP-03 |
| SD-36 | Motor back on after an overcurrent "by a CVC reset command" | Only a power cycle; that command does not exist | review of SDP-04 |
| SD-37 | Motor back on after a stall, a wrong direction or an overtemperature | Only a power cycle | independent review, B5 |
| SD-38 | A motor speed that is wrong shortens the braking distance | The closing speed of the lidar checks it | independent review, B1 |
| SD-39 | One bad temperature reading ends the drive | Three in a row (300 ms), then motor off | independent review, B8 |
| SD-40 | A zone that reports DEGRADED or LIMP for 5 s opens the relay (SWR-SC-027) | Withdrawn, it is only reported | independent review, A1 |
| SD-41 | A CVC that restarts while the vehicle rolls asks for brake 0 in INIT and takes back the brake of the FZC | The CVC asks for full brake in INIT, only RUN, DEGRADED and LIMP release it | campaign c007 |
| SD-42 | An FZC that restarts while no brake command comes through leaves the brake open | Full brake from its start until the first valid command, without a fault | replay of campaign c003 |
| SD-43 | `Lidar_Distance` is lost on the bus: the FZC brakes for an obstacle, the CVC does not know and keeps the torque | The CVC takes a brake above its own command as the braking zone; without `Brake_Status` too it asks for no torque | campaign c008 |

## 2. Corrections to the first answers

Reading the code for this design changed three answers:

- **SD-04**: the first answer was that the CVC lowers its request by the derating. The RZC would then derate the lower
  request again. TSR-009 and SSR-RZC-007 ask for a *maximum* current of 75 or 50 percent of the rated 25 A. The code
  multiplied the request instead. That is a defect: a request of 40 percent is below the cap and must not change.
- **SD-08**: the first answer said 300 ms. `Com` reports the loss with its own receive deadline, so the CVC uses that
  report and needs no second timer.
- **SD-09**: `CVC_SIG_FZC_COMM_STATUS` and `FZC_Heartbeat.FaultStatus` share one RTE slot (`Cvc_App.h`, sidecar). `Com`
  writes the lost-message flag over the fault bits, and a steering fault (bit 0) reads as "message lost". The two get
  slots of their own. `RZC_Heartbeat` has the same defect.

## 3. Design

### 3.1 Supply and relay (SD-01, SD-17, SD-28)

```
12 V --+-- fuse -- kill relay -- motor bridge (BTS7960), steering servo
       +-- fuse ---------------- brake servo
       +-- regulators ---------- ECUs
```

- With the relay open the SC still removes motor torque and steering without help of another unit.
- The brake is applied by the FZC: on the command of the CVC (SHUTDOWN after `SC_Status`), on a lost `Brake_Command`
  within 100 ms, and on an E-stop.
- **What the SC loses**: it can no longer release a brake that is applied by mistake. SG-005 is ASIL A, SG-004 is ASIL D:
  braking wins.
- **What stays open**: with the whole 12 V supply lost nothing brakes. The dependent failure analysis records it.
- The plant model gives the brake servo its own supply. `plant.brake_supply` switches it off, so that the loss of this
  supply can be explored too.
- The relay closes only when the self-test has passed, each of the three heartbeats was valid within its timeout and
  the motor current is at or below the creep threshold. A start that is not a power-on keeps it open (reason 11).
- The watchdog of the SC must reset it through `nRST`, not `nPORRST`. On a board: a watchdog reset has to give reason 11.

### 3.2 Heartbeats (SD-02)

| Quantity | Old | New |
|---|---|---|
| Period of 0x010, 0x011, 0x012 | 50 ms | 20 ms |
| SC timeout | 10 cycles of 10 ms | 6 cycles |
| SC confirmation | 3 cycles | 2 cycles |
| Last heartbeat to relay command | 130 ms | 80 ms |
| Relay | 5 ms | 5 ms |
| Lost heartbeats tolerated in a row | 1 | 2 |

- After two lost heartbeats the third may come up to 20 ms late: the timeout of 60 ms has begun then, the heartbeat cancels
  its confirmation (SSR-SC-005). "Two lost, one good" for ever does not open the relay. The lost ones show as a flag
  in `SC_Status`; its state FAULT is kept for faults that stay.
- Bus load: three messages, 30 more frames a second each, about 130 bits: 12 kbit/s, 2.4 percent of 500 kbit/s.
- The SC counts receptions for "stuck in DEGRADED" and "two fault bits": 100 becomes 250 and 20 becomes 50, so that the
  times stay 5 s and 1 s.
- HIL builds keep their long timeouts, leave out the reactions of section 3.5 and never open the relay; the build for the
  demonstration on a PC without target timing has long timeouts too. Results of these two builds say nothing about the
  decisions here.
- A zone that stays in DEGRADED or LIMP (SD-40) shows as a content fault in `SC_Status`. SWR-SC-027 wanted the relay to
  open after 5 s. It was never built, and it contradicts SD-13: LIMP can be driven until the next restart.

### 3.3 Current check of the Safety Controller (SD-03, SD-04, SD-06, SD-11)

| Check | Condition | Time | Reaction |
|---|---|---|---|
| Too much current | measured > expected + max(20 % of expected, 1000 mA) | 5 cycles, 50 ms | relay open |
| Too little current | measured < half of expected - 2000 mA | 50 cycles, 500 ms | relay open |
| Current without request | request 0 and more than 500 mA | 3 cycles, 30 ms | relay open |
| `Motor_Current` lost | relay closed, no valid frame for 100 ms | 10 cycles | relay open, reason 12 |
| `Vehicle_State` lost | no valid frame for 200 ms | 20 cycles | the request counts as 0, so the third check judges |

- **Why two sides**: too much current is unintended torque (SG-001, 50 ms). Too little is lost torque (SG-002) or a
  sensor that reads low. Opening the relay at once is the wrong answer to a motor that protects itself.
- **Why half**: the lowest derating that still drives is 50 percent.
- **Why 1000 mA**: the noise of the measurement is about 100 mA, a ramp step of the pedal is 0.5 percent a cycle (125 mA),
  and the measured value is up to 40 ms old. 500 mA of delay plus noise leaves a factor of two.
- **Not covered**: a current sensor that reads low together with a shorted switch. That needs a second sensor.
- **To be measured before a vehicle drives**: the checks take the current as proportional to the request, and the simulated
  motor does exactly that. A PWM bridge without a current loop does not: little load gives too little current, a start or
  a blocked wheel gives more. The 30 ms of the third check also have to cover the time the current needs to fall and the
  age of the measurement. Measure the table on the motor, or give the RZC a current loop.
- "Expected value near zero" in SSR-SC-011 is replaced by this table.

### 3.4 Motor protection of the RZC (SD-04, SD-24, SD-30)

- `Swc_Motor`: torque = min(request, mode limit, derating percent). The derating no longer multiplies.
- The derating is told to the CVC with `Motor_Temperature` every 100 ms; the requirement becomes 200 ms.
- **Watchdog**: three conditions stay: main loop complete, stack canary, RAM test. The code also stopped feeding for
  overcurrent, overtemperature, a direction fault and SHUTDOWN. The reset after 1.6 s clears the overcurrent latch and
  the motor may start again. The extra conditions go away, as in the FZC (R30).
- **Bus-off** (SD-32) was the fourth condition of SWR-RZC-023 and goes away for the same reason: the motor is latched off at
  bus-off, a reset forgets it.
- **Overcurrent** (SD-36), **stall, wrong direction, overtemperature** (SD-37): the motor stays off until a power cycle.
  The CVC goes to SAFE_STOP for each of them, and that ends only with a power cycle too (SD-12).
- **Temperature sensor** (SD-39): a bad reading holds the last derating; a score of +2 for a bad and -1 for a good reading,
  one every 100 ms, reaches the fault at 6. SG-006 gives 500 ms.
- **Shoot-through** (SSR-RZC-016): both direction outputs are read back before and after each write. Both on: motor off
  until a power cycle. The STM32 port cannot read its outputs yet.

### 3.5 Vehicle state machine of the CVC (SD-07 to SD-09, SD-12 to SD-14, SD-19)

| From | Event | To | Change |
|---|---|---|---|
| INIT | self-test passed, 5 s hold, both heartbeats, **no active fault, relay reported closed** | RUN | new guard |
| RUN | battery critical | DEGRADED, next cycle LIMP | was LIMP at once |
| LIMP | faults cleared, messages back | none | both ways removed |
| RUN, DEGRADED, LIMP | **torque asked, motor off for 50 ms** | SAFE_STOP | new event `CVC_EVT_DRIVE_LOST` |
| RUN | `Motor_Temperature` lost | DEGRADED | new |
| SAFE_STOP | faults cleared | none | was INIT |
| SAFE_STOP | vehicle stopped | SHUTDOWN | exists in the table; raised when the speed is below 30 rpm for 1 s |

- **Active fault** for the new guard: E-stop, pedal, brake, steering or motor fault, motor cutoff, critical battery,
  derating 0. INIT waits; it does not become SAFE_STOP.
- **Drive lost**: request of at least 5 percent sent, `Motor_Current` valid, `MotorEnable` 0, 5 cycles in a row. It
  covers a distrusted `Vehicle_State`, a critical battery and every other reason of the RZC.
- **Battery that stays critical**: DEGRADED, LIMP and SAFE_STOP follow each other within 30 ms. LIMP cannot be driven then:
  the RZC has switched the motor off (SWR-RZC-018), and SAFE_STOP applies the brake.
- **Silent Safety Controller** (SD-31): a dead SC lets the relay drop and cannot say so. When the alive counter of `SC_Status`
  (every 100 ms) stands still for 350 ms the CVC takes the relay as open: SHUTDOWN and full brake. Two lost messages in a
  row end exactly at 300 ms and must not stop the vehicle. Counted from the first received `SC_Status` on. A frozen SC is found in the same way, before its watchdog resets it after 1.6 s.
- **Fault bits**: a steering or brake fault is present when the status message or the heartbeat of the FZC says so. A
  lost heartbeat keeps its own reaction.
- **No way back**: `safety-goals.md` 6.2 names the ignition cycle as the only exit of SS-MOTOR-OFF, and FSR-019 allows only
  SHUTDOWN. Decision 4 of `vsm-state-machine.md` is withdrawn. The demonstration build without production timing keeps the
  automatic recovery (`CVC_SAFE_STOP_AUTO_RECOVERY` in its platform header), because nobody can cycle its ignition. A
  target build that sets it does not compile.
- **After an obstacle or a cutoff request**: the torque stays 0 until the pedal was in its dead zone once. The same
  holds when RUN begins (SD-34): a pedal that is already pressed must not set the vehicle off.
- **Lost `Lidar_Distance`** (SD-43): the state is DEGRADED (TSR-021) and the vehicle may drive on, because the FZC still
  brakes on its own. The CVC did not see that and the motor pushed with up to 75 percent against half brake: a car that
  met an obstacle 1.78 m ahead reached it at 1.6 m/s. Now `Brake_Status` shows it. A measured brake more than 10 percent
  above the command of the CVC counts as the braking zone, with the same release rule as above. It comes up to 100 ms
  later than the zone would, 50 ms for the servo and 50 ms for the message; the emergency zone makes up for it. When
  `Brake_Status` is missing too, nothing would show the brake and the torque is 0.
- **Lost zone heartbeat in LIMP** (SD-33): SAFE_STOP. LIMP holds until a restart, so it needs every reaction RUN has.
- **After a restart** (SD-35): the vehicle state is not stored. INIT waits for a self-test, both heartbeats, a closed relay
  and no active fault. What is lost: a fault that is not present any more is not remembered, only its trouble code is.
- **Brake in INIT** (SD-41): the CVC sends a brake command of 100 percent in INIT. When the CVC restarts, the FZC brakes for
  the lost command and the relay stays open. The old CVC then sent brake 0 from INIT, and after its valid commands the FZC
  let go: on a slope the vehicle rolled away with nobody able to stop it. It could not leave INIT either, because the relay
  was open. Now the brake holds until RUN begins. At a normal start the vehicle stands braked for the 5 s of INIT and
  the servo needs 0.5 s to release. SD-34 asks for a released pedal at RUN, so no torque works against the brake.
  A brake that does not move is now found at every start: the FZC reports it and INIT does not end (SD-14).

### 3.6 Front zone: steering, brake, obstacle (SD-10, SD-18, SD-20 to SD-22)

- **Steering**: a failed SPI reading or a command out of range counts: +2 for a bad cycle, -1 for a good one, at 6 the
  servo is disabled for good. That is three in a row (30 ms) or two of three (60 ms); one of three is tolerated.
  Meanwhile the last angle is held. The plausibility check keeps its own 50 ms; a cycle without a reading does not stop it.
- **Brake feedback**: the expected position follows a slow healthy servo, up to 50 ms behind the command and at least 1
  percent a cycle, for every command and not only in a lidar stop. A servo at half its speed is healthy in this check. It
  needs 125 ms more to half brake, which uses up a part of the 20 cm, see section 5. The start of a stuck servo is found within 200 ms, a
  position that moves away without a command within 30 ms.
- **Obstacle**: the braking zone starts at a distance that depends on the speed *v* in cm/s:

  `d = max(50, 20 + v/4 + v*v/500)` cm, at most 400 cm

  - 20 cm: the emergency zone stays free. `v/4`: 125 ms mean delay of the servo to 50 percent, 100 ms age of the speed,
    25 ms processing. `v*v/500`: 2.5 m/s2, half brake of the simulated vehicle.
  - 0.72 m/s gives 50 cm, 1.4 m/s 94 cm, 1.77 m/s 127 cm, 3.35 m/s (top speed) 328 cm.
  - The warning zone starts 50 cm earlier, at 100 cm or more. The emergency zone stays 20 cm.
  - The speed is `Motor_Status.MotorSpeed_RPM`; the FZC becomes a receiver. Lost for 300 ms: 400 cm.
  - A wrong speed (SD-38): the lidar gives a second one, the distance lost in 200 ms. When it is higher than 1.25 times the
    motor speed plus 20 cm/s it is used instead. It is no fault, a person who walks towards the vehicle looks the same.
  - Mass, brake force, wheel and gear are assumptions of the simulation. They have to be measured on the vehicle.
- **Watchdog**: SHUTDOWN is taken out of the conditions (SWR-FZC-023), and bus-off too (SD-32): the brake is latched on at
  bus-off, and a reset would lose that latch. SG-004 is ASIL D.
- **Brake before the first command** (SD-42): the timeout of the brake command was armed by the first command, so an FZC
  that restarted on a flooded or dead bus never braked and the vehicle rolled on a slope. Now it brakes fully from its
  first cycle until a valid command arrives. This is no fault: nothing is latched, no trouble code is stored and the first
  valid command ends it. The same holds after a latch was released: when the commands end in that cycle, the brake is
  applied and not held at the last value. At a normal start nothing changes, the CVC asks for the brake in INIT (SD-41).
- **Self-test**: a failed one stops the feed. The unit restarts every 1.6 s and the CVC never reaches RUN. A lidar that does
  not answer is not a failed self-test (SWR-FZC-025 item 3): its own fault stops the vehicle.

### 3.7 Lidar that reads too far (SD-05)

- A constant offset inside the range passes every check. Comparing the closing speed with the wheel speed does not help: a
  constant offset does not change the closing speed.
- Only a second distance sensor finds it. Until then the risk is accepted for the demonstrator: closed area, a person at
  the E-stop. The hazard stays on the list of open points of SG-007.

### 3.8 Start-up (SD-16)

One value, 2 s: silence of the bus and missing heartbeats are judged 2 s after the start of the unit, or from the first
frame on. Peers send after about 500 ms. HIL builds keep 10 s.

### 3.9 Diagnostics (SD-23, SD-25, SD-26)

- `Vehicle_State_TorqueLimit` becomes `Vehicle_State_TorqueRequest`. Layout and values stay.
- `DTC_Broadcast_Number` uses bytes 0 to 2 (24 bit); byte 2 was free. Receivers take the full code.
- The TCU answers on 0x7EB instead of 0x644 and SWR-TCU names 0x7E3 as its request.
- `Dem_ClearAllDTCs` writes the cleared state to NvM.

### 3.10 Hardware (SD-01, SD-05, SD-27, SD-28)

Nothing is bought by this document.

| Need | Requirement |
|---|---|
| Supply of the brake servo | own fuse, not behind the kill relay |
| Motor current sensor | linear to 40 A or more, supplied inside its data sheet range, output divided to 3.3 V |
| Second current sensor for the SC | open point of SG-001 |
| Second distance sensor | range 0.1 to 4 m, other principle than the lidar |
| SC watchdog | reset output to `nRST` |

- **Reports to `Dem`**: it confirms after three reports. A fault is reported as long as it is present or latched, a boot
  test three times. Every event has a code of its own from `sw-architecture.md`.

## 4. Order of time limits (SD-25)

`docs/safety/concept/safety-goals.md` section 5.1 is the source. `ftti-complete.md` and the DBC check of the pipeline follow it:

| Goal | Limit |
|---|---|
| SG-001 unintended acceleration | 50 ms |
| SG-002 loss of torque | 200 ms |
| SG-003 steering | 100 ms |
| SG-004 loss of braking | 50 ms |
| SG-005 unintended braking | 200 ms |
| SG-006 motor protection | 500 ms |
| SG-007 obstacle | 200 ms |
| SG-008 monitoring, heartbeats, E-stop | 100 ms |

## 5. Accepted risks

| Risk | Goal | Why accepted | Ends with |
|---|---|---|---|
| Lidar reads too far inside its range | SG-007, C | demonstrator, closed area, person at the E-stop | second distance sensor |
| Lidar reads too near inside its range: brakes for an obstacle that is not there | SG-005, A | the vehicle stops, which is the safe side | second distance sensor |
| Current sensor reads low and a switch is shorted | SG-001, D | two faults | second current sensor |
| Both temperature sensors of the motor read too low by the same amount, so no derating and no cutoff | SG-006, A | two faults, the RZC compares the two | sensors of two types |
| The FZC itself fails: nobody drives the brake servo until its watchdog has reset it (1.6 s and its start) | SG-004, D | the SC removes the motor torque within 85 ms | second brake channel |
| A brake command that jumps faster than every 100 ms hides a stuck servo | SG-004, D | no unit sends such a command | review with XP-51 |
| Downhill: the braking distance assumes flat ground. From 6 percent on the vehicle may reach an obstacle | SG-007, C | demonstrator, flat closed area, person at the E-stop | slope sensor or a longer distance |
| A brake servo at half its speed is not reported | SG-004, D | the vehicle still stops before the obstacle, with less distance left | measurement of the servo on the vehicle |
| Motor current that does not follow the request opens the relay in normal driving: full brake, no steering | SG-002, SG-003 | nothing drives yet, section 3.3 asks for the measurement first | measured table or current loop |
| The CVC does not check the checksum of `SC_Status`, only its counter | SG-008, C | the CAN checksum covers the way on the bus; a wrong relay bit lasts one message | E2E check of 0x013 in `Com` |
| No brake without any 12 V supply | SG-004, D | motor torque is gone too | brake that holds without supply |
| Lost brake command reacts after 110 ms | SG-004, D | note 2 of the functional safety concept | faster timeout with the brake input of XP-51 |
