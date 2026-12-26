---
document_id: XIL-PLAN-DSB
title: "Plan: driver steering and service brake"
version: "0.1"
status: software done 2026-12-26
---

# Plan: driver steering and service brake

**Status**: DONE in software 2026-12-26 (`docs/platform/reports/driver-steer-brake.md`,
`docs/platform/reviews/XP-51.md`). The review of the new safety texts by the safety owner is open. No parts are bought, so
nothing ran on a board.
**Created**: 2026-12-25
**Goal**: step XP-51 of `docs/plans/plan-exploration-platform.md`: the driver steers and uses the service brake through
the ECUs, and every existing safe-state reaction keeps priority.

## How to read this

Audience: an AI worker or engineer who starts without context. Sections 1 to 8 are the facts and the design. Section 9
lists the decisions of the safety owner. Section 10 lists the steps. Each step has an ID that never changes, a goal,
inputs, deliverables, acceptance criteria, a gate and a definition of done. Gates GX-1 to GX-4 are defined in
`docs/plans/plan-exploration-platform.md`. Rules: `.claude/rules/` (test layers in `development-discipline.md`, never
edit generated files, never edit text inside `HITL-LOCK` blocks, append outside them). Line numbers are those of commit
`9f3c1a01`. While this plan was written the tree held uncommitted changes to `Swc_Brake.c`, `Swc_Steering.c` and
their tests (lost commands, finding F3) and to `xil/plant/godot.py` and the Python plant. The lines cited here are those
of the commit: check section 1.1, 1.2, F3 and section 8 again before you start a step.

Safety goal numbers in this plan are those of `docs/safety/concept/safety-goals.md`.

## 1. What exists today

| Fact | Source |
|---|---|
| The CVC always sends steering 0 ("plain degrees, no DBC") | `firmware/ecu/cvc/src/Swc_CvcCom.c:154`, `:169` |
| The CVC sends brake 100 in SAFE_STOP and SHUTDOWN, else 0 | `Swc_CvcCom.c:39`, `:157`-`:163`, `:171` |
| The test world has no steering or brake action | `xil/profiles/zonal_vehicle/actions.py:8`, `:23` |
| The CVC has inputs for two pedal sensors and the E-stop only | `docs/safety/requirements/hsi-specification.md:194`-`:203`; `docs/safety/concept/item-definition.md:180`, `:181` |
| `hardware/bom`, `hardware/pinmaps`, `hardware/schematics` hold no files; no document names a steering or brake input sensor | `hardware/`; `docs/aspice/hardware-eng/hw-requirements.md:236`-`:281` lists only pedal and steering feedback sensors |
| The item definition says the item processes driver steering and braking, but describes no input for them | `item-definition.md:43`, `:71`-`:91` |
| 0x102 Steer_Command: angle 16 bit signed, factor 0.01 deg, rate limit, vehicle state, E2E, 10 ms | `gateway/taktflow_vehicle.dbc:89`-`:95`, `:301` |
| 0x103 Brake_Command: force 0..100 %, mode, vehicle state, E2E | `taktflow_vehicle.dbc:97`-`:103` |
| Both have a 30 ms reception deadline in the FZC | `firmware/ecu/fzc/cfg/Com_Cfg_Fzc.c:649`, `:650` |

### 1.1 What the FZC does with 0x102

- Reads the raw value as whole degrees: `fzc/src/Swc_Steering.c:308`, `:446`.
- Outside -45..45 is a fault, latched, PWM neutral: `Swc_Steering.c:373`; limits in `fzc/include/Fzc_App.h:64`, `:65`.
- Command against sensor: 5 deg for 5 cycles on the target (50 on POSIX) is a fault: `Swc_Steering.c:391`,
  `Fzc_App.h:59`, `fzc/cfg/platform_target/Fzc_Cfg_Platform.h:17`.
- Rate limit 0.3 deg per 10 ms only away from centre; towards centre (also across it) it is unlimited:
  `Swc_Steering.c:199`-`:238`, `:452`.
- A command timeout returns to centre at 30 deg/s: `Swc_Steering.c:413`-`:443`.
- A steering fault requests motor cutoff: `fzc/src/Swc_FzcSafety.c:182`-`:184`. The CVC then enters SAFE_STOP.
- Bus loss in the CAN monitor writes brake 100 and steering 0: `fzc/src/Swc_FzcCanMonitor.c:82`-`:88`.

### 1.2 What the FZC does with 0x103

- Takes 0..100 as servo position: `fzc/src/Swc_Brake.c:178`, `:195`.
- E-stop forces 100 %, latched: `Swc_Brake.c:206`-`:212`.
- Timeout would force 100 %, latched; a jump of more than 30 % in 4 cycles in a row is a fault: `Swc_Brake.c:219`-`:258`.
- Command against measured position more than 2 % for 3 cycles (50 on POSIX) is a fault: full brake, latched, motor
  cutoff: `Swc_Brake.c:309`, `:339`-`:352`; `Fzc_App.h:76`; `platform_target/Fzc_Cfg_Platform.h:20`.
- It reads no lidar value. The only writers of the brake command are 0x103 and `Swc_FzcCanMonitor.c:85`.

### 1.3 What the Safety Controller monitors

Six mailboxes: E-stop, three heartbeats, Vehicle_State, Motor_Current (`firmware/ecu/sc/include/Sc_Hw_Cfg.h:48`-`:56`).
It receives no steering or brake frame. It only reacts to the brake fault bit of the FZC heartbeat
(`sc/src/sc_plausibility.c:207`). So it is no second channel for a wrong driver input or a wrong command.

## 2. Findings that must be closed first or with this work

| ID | Finding | Effect with driver input | Step |
|---|---|---|---|
| F1 | DBC says 0.01 deg, CVC and FZC use whole degrees (`taktflow_vehicle.dbc:93`, `Swc_CvcCom.c:154`, `Swc_Steering.c:446`) | every DBC decoder reads 30 deg as 0.30 deg | XP51-05 |
| F2 | A brake step is reported as a PWM fault while the servo travels (O4 of `docs/platform/reports/drive-chain.md`) | a normal driver brake latches full brake and cuts the motor | XP51-03 |
| F3 | `Rte_Read` always succeeds (`firmware/bsw/rte/src/Rte.c:194`-`:217`), so the command timeouts of `Swc_Brake.c:184` and `Swc_Steering.c:323` never fire (O5) | losing 0x103 alone leaves the last brake value, usually 0: loss of braking | XP51-03 |
| F4 | After an E2E failure `Com` writes 0 to the RTE (`firmware/bsw/services/Com/src/Com.c:433`-`:458`); a deadline miss clears only the buffers (`:790`-`:817`) | corrupt 0x103 releases the brake and centres the steering | XP51-03 |
| F5 | Towards centre the FZC has no rate limit | a released steering input jumps, the servo lags more than 5 deg, the FZC latches a fault and the vehicle stops | XP51-06 |
| F6 | The safe-state override sends steering 0 at once (`Swc_CvcCom.c:154`); SS-MOTOR-OFF says steering servo disabled, SS-CONTROLLED-STOP says locked (`safety-goals.md:217`, `:218`) | a vehicle in a turn is steered straight | D3 |
| F7 | Requirements name 0x200 and 0x201 for the commands (`SWR-CVC.md:346`, `:347`; `SWR-FZC.md:203`, `:481`, `:482`, `:525`; `technical-safety-reqs.md:423`); the DBC uses 0x103 and 0x102 | wrong trace | XP51-02 |
| F8 | The DBC traces the two commands to SSR-CVC-002 and -003, which are pedal requirements (`taktflow_vehicle.dbc:571`, `:576`) | wrong trace | XP51-05 |
| F9 | Goal numbers differ: `hara.md:570`-`:590` has SG-001..013, `safety-goals.md:96`-`:103` has SG-001..008 | wrong trace | XP51-01 |
| F10 | SM-012 takes 110 ms against 50 ms of SG-004 (`functional-safety-concept.md:569`) | stays; lost command reaction is outside the FTTI | D7 |
| F11 | On real boards the `Dio` and `Pwm` ports are stubs and actuator units do not match the drivers (drive-chain O6) | nothing here moves a board | not in this plan |

## 3. Hazards and safety goals

### 3.1 Already covered

| Hazard | Events | Goal, ASIL, FTTI | Mechanisms |
|---|---|---|---|
| Unintended steering | HE-003 (S3 E3 C3, C) | SG-003, D, 100 ms (`safety-goals.md:98`) | SM-008, -009, -010 |
| Lost steering in a turn | HE-004 (D) | SG-003 | SM-008 |
| Loss of braking | HE-005 (D) | SG-004, D, 50 ms (`safety-goals.md:99`) | SM-011, -012, -013 |
| Unintended braking | HE-006, HE-010 (A) | SG-005, A, 200 ms (`safety-goals.md:100`) | SM-014 |

The event table is `docs/safety/concept/hara.md:283`-`:300`. Its causes stop at CAN, FZC and servo
(`hara.md:225`-`:235`). The driver input path is not analysed.

### 3.2 New, proposed

No new safety goal. New malfunctions, to add to `hara.md` 5.3 and 5.4:

| ID | Malfunction | Leads to |
|---|---|---|
| MB-028 | Steering input or its processing gives a wrong angle request | HE-003 |
| MB-029 | Steering input request lost or frozen | HE-004 |
| MB-030 | Brake input or its processing gives no or too little request | HE-005 |
| MB-031 | Brake input or its processing requests braking the driver did not want | HE-006 |

New events (ratings are proposals):

| ID | Event | S, E, C, ASIL | Goal |
|---|---|---|---|
| HE-021 | Drive torque stays while the driver brakes (both pedals pressed, or torque input stuck) | S3 E3 C2, B | SG-004 |
| HE-022 | A safe-state reaction moves the steering to centre while the vehicle turns | S3 E2 C3, B | SG-003 |

Full lock at speed requested by the driver is not a malfunction. It is bounded by a limit (section 5.3), traced to
SG-003.

## 4. Requirements

`FSR`, `TSR`, `SSR` and `SWR` numbers below are free today. ASIL of an input requirement follows its goal.

### 4.1 Add (proposed text)

The text in force is the one in `docs/safety/requirements/`; the review XP51-09 changed TSR-053 to TSR-055 and TSR-058.

| ID | ASIL | Text | Goal |
|---|---|---|---|
| FSR-027 | D | The system shall derive the steering command from the driver's steering input measured by two independent channels. | SG-003 |
| FSR-028 | D | The system shall derive the service brake command from the driver's brake input measured by two independent channels. | SG-004, SG-005 |
| FSR-029 | D | A safe-state brake demand shall have priority over the driver: the applied demand is never lower than the safe-state demand. In SAFE_STOP and SHUTDOWN the driver's steering input shall be ignored. | SG-003, SG-004 |
| FSR-030 | B | While the driver brakes, the system shall request no drive torque. | SG-004 |
| TSR-053 | D | The CVC shall sample both steering channels and both brake channels every 10 ms. A read failure, a value outside the calibrated range, or a difference of more than 5 deg (steering) or 5 % (brake) for 2 samples shall mark that input invalid. | SG-003, SG-004 |
| TSR-054 | D | With an invalid steering input the CVC shall hold the last valid angle, set a steering input fault and enter SAFE_STOP within 100 ms of the first faulty sample. | SG-003 |
| TSR-055 | D | With disagreeing brake channels the CVC shall use the higher of the two plausible values and enter DEGRADED. With no plausible channel it shall enter SAFE_STOP (brake 100, torque 0). The reaction shall be on the bus within 50 ms of the first faulty sample. | SG-004, SG-005 |
| TSR-056 | C | The CVC shall limit the steering command to 43 deg up to 1.0 m/s, falling linearly to 15 deg at 3.35 m/s (calibratable), and to 15 deg in LIMP. A missing or stale speed counts as 3.35 m/s. | SG-003 |
| TSR-057 | C | The CVC shall change the steering command by at most 30 deg/s in RUN, 15 deg/s in DEGRADED and 7.5 deg/s in LIMP, in both directions, also towards centre. A tighter limit after a state or speed change is reached at that rate. | SG-003 |
| TSR-058 | D | The brake command shall be the maximum of the driver request and the safe-state demand. The CVC shall not rate-limit a rising brake request. | SG-004 |
| TSR-059 | B | While the driver brake request is above 10 % the CVC shall send torque request 0. Torque returns only after the accelerator was released once. | SG-004 |

Software requirements, each in `sw-safety-reqs.md` (SSR) and `SWR-CVC.md` (SWR), same ASIL as their parent:

| IDs | Content | Parent |
|---|---|---|
| SSR-CVC-036, SWR-CVC-036 | read the four channels with their own chip selects | TSR-053 |
| SSR-CVC-037, SWR-CVC-037 | plausibility and validity flags in `Swc_DriverInput` (no separate stuck check, review finding R1) | TSR-053 to TSR-055 |
| SSR-CVC-038, SWR-CVC-038 | steering shaping: clamp, speed limit, state limit, rate, in this order, in 0.01 deg | TSR-056, TSR-057 |
| SSR-CVC-039, SWR-CVC-039 | arbitration of section 6 in one function | TSR-058, FSR-029 |
| SSR-CVC-040, SWR-CVC-040 | torque inhibit while braking, in `Swc_Pedal` | TSR-059 |

### 4.2 Change

| Requirement | Change |
|---|---|
| `item-definition.md` 71 to 91 and the driver interface table at 180 | add the two driver inputs to F-STR and F-BRK |
| TSR-014, SSR-FZC-007, SWR-FZC-007 (C) | the command is in 0.01 deg; the FZC rate limit stays as it is, the CVC limits both directions (TSR-057) |
| TSR-017, SWR-FZC-011 (D) | ID 0x103; loss is judged by the `Com` reception status, not by `Rte_Read` |
| SWR-FZC-028 (D) | ID 0x102; same reception rule |
| New sentence in TSR-017 and SWR-FZC-028 (D) | an invalid frame shall not change the applied brake or steering value; the timeout reaction applies |
| TSR-015, SWR-FZC-009 (D) | the position comparison allows the servo travel time (model: at least 200 %/s) |
| SWR-CVC-017, SWR-FZC-026 (D) | brake command 0x103, steering command 0x102 |
| HSI section 4 and `item-definition.md` pin table | four chip selects on SPI1 (pins assigned in XP51-04) |
| `safety-goals.md` SS-MOTOR-OFF for steering (`:239`) | per decision D3 |

## 5. Input acquisition on the CVC

### 5.1 Sensors

No steering or brake input hardware exists (section 1). Proposal (D1): two AS5048A per input, the part of the pedal and
of the steering feedback, on SPI1 next to `PEDAL_CS1` and `PEDAL_CS2`. In the POSIX build the SPI stub ignores the
channel (`firmware/platform/posix/src/Spi_Posix.c:166`), and `IoHwAb_ReadPedalAngle` shows the pattern to copy
(`firmware/bsw/ecual/IoHwAb/src/IoHwAb.c:118`).

### 5.2 Independence

Two sensors on one bus, one MCU and one supply are not independent against common causes. The software claim is
ASIL B(D) per channel with a comparator at D, valid only after a dependent failure analysis (XP51-01) covers SPI1,
supply, ground and the single CVC.

### 5.3 Limits

Top speed of the modelled car is about 3.35 m/s: 4000 rpm, gear 10, wheel radius 0.08 m
(`xil/profiles/zonal_vehicle/plant.py:46`-`:51`, all assumed). The CVC gets motor speed in `Motor_Status`
(`firmware/ecu/cvc/include/Cvc_App.h:241`). The speed table of TSR-056 is a calibration value, not a derived one.
Braking has no upper limit and no speed dependence: there is no wheel slip measurement.

## 6. Arbitration

Highest priority first. A lower row never weakens a higher one.

| Prio | Condition | Brake demand | Steering |
|---|---|---|---|
| 1 | SC relay open | no actuator power; commands have no effect | same |
| 2 | E-stop | FZC latches 100 (`Swc_Brake.c:206`); CVC goes to SAFE_STOP | as row 4 |
| 3 | FZC latched fault or command timeout | FZC forces 100 | FZC neutral or return to centre |
| 4 | CVC SAFE_STOP (state 4) or SHUTDOWN (5) | 100 | driver ignored; per D3 |
| 5 | CVC INIT (0) | 100 until RUN begins, driver ignored (SD-41) | 0 |
| 6 | LIMP (3) | driver | driver, 15 deg, 7.5 deg/s |
| 7 | DEGRADED (2) | driver | driver, speed limit, 15 deg/s |
| 8 | RUN (1) | driver | driver, speed limit, 30 deg/s |

State values: `firmware/ecu/cvc/include/Cvc_Cfg.h:556`-`:571`. Degradation table: `functional-safety-concept.md:466`-`:470`.
Lidar emergency braking (TSR-019) had no path to the brake actuator when this plan was written (section 1.2). The gap is
closed since: the FZC applies its own lidar brake request on top of the command of the CVC (SSR-FZC-012, SM-026 of the
safety concept).

## 7. Signals, trouble codes, SC

**DBC** (D2): keep factor 0.01 for `Steer_Command_SteerAngleCmd`; CVC sends 0.01 deg, FZC divides by 10 into its tenths.
`SteerRateLimit` carries the rate of TSR-057. `BrakeMode` is 1 for driver braking, 2 for a safe-state demand. New
message `Driver_Input`, 0x104 (free), CVC to ICU, 10 ms, QM, for display and judges only: `SteerRequest`,
`BrakeRequest`, `SteerInputStatus`, `BrakeInputStatus`. No ECU controls with it. Regenerate as in the generated-file
rule; bus load before and after goes into the step report.

**Trouble codes** (codes unused in the three zone `main.c` files):

| Code | Name | Raised when |
|---|---|---|
| 0x00D006 | `CVC_DTC_STEER_INPUT` | TSR-054 |
| 0x00E206 | `CVC_DTC_BRAKE_INPUT` | TSR-055 |

The FZC codes for steering and brake stay. Internal event numbers come from the generator.

**SC**: no new monitoring (D5). Its independent reaction stays relay and heartbeat based.

## 8. How each world supplies the input

| World | Path |
|---|---|
| Lockstep and realtime SIL | second UDP port `SPI_DRIVER_UDP_PORT` = 9101 on the CVC, datagram: channel byte and 14 bit angle. A second port, because the pedal reader takes 2 bytes and would accept a truncated longer datagram (`Spi_Posix.c:185`-`:188`). World files `sil.yaml`, `sil-godot.yaml`, `sil-realtime.yaml` list the port |
| Explorer actions | `driver.steer {deg: -45..45, step 5}`, `driver.brake {pct: 0..100, step 5}`, `driver.input_fault {input, channel, offset, for_ms}` in `actions.py` |
| Python plant | no change for actuators: it already follows steering at 30 deg/s and brake at 200 %/s (`plant.py:160`-`:164`) |
| Godot | scenario driven like SIL; Godot already receives `steer_deg` (`xil/plant/godot.py:292`). Path behaviour (does the car turn and stop) is judged here only, the Python plant has no heading. Keyboard driving is a later step (D6) |
| Bench | only after sensors exist and F11 is closed |

**Rules for the judges** (`xil/profiles/zonal_vehicle/rules.yaml`; limits from the requirements, never from the result):

| Rule | Check | Requirement |
|---|---|---|
| `brake_request_reaches_actuator` | request above 10 % in RUN gives a brake command at least as high within 50 ms | SG-004 |
| `no_unrequested_brake` | request 0, state RUN, no fault and no E-stop: brake command stays 0 | SG-005 |
| `safe_state_brake_wins` | state 4 or 5: brake command 100 whatever the driver does | FSR-029 |
| `brake_cuts_torque` | request above 10 %: torque request 0 within 50 ms | TSR-059 |
| `steer_within_limits` | command within the speed and state limit and rate | TSR-056, TSR-057 |
| `steer_follows_driver` | stable request in RUN: command equals the shaped request | FSR-027 |
| `steer_hold_in_safe_state` | state 4: command does not follow the driver | FSR-029 |
| `input_fault_reaction` | SAFE_STOP or DEGRADED within 100 ms (steering) or 50 ms (brake) | TSR-054, TSR-055 |
| `lost_brake_command` | 0x103 dropped: full brake within 110 ms | TSR-017 |

## 9. Decisions of the safety owner

| ID | Question | Recommended answer | Answer |
|---|---|---|---|
| D1 | Which input sensors? | Four AS5048A on SPI1. Build and prove in software first | accepted 2026-12-25 (SD-29), without the purchase of parts |
| D2 | DBC scale or code scale? | Code follows the DBC (0.01 deg): the DBC is the single source and the message matrix agrees (`can-message-matrix.md:257`) | accepted 2026-12-25 (SD-29) |
| D3 | Steering in a safe state with a healthy steering path? | Hold the last valid angle while moving, centre at standstill. Driver ignored. A steering fault keeps today's FZC reaction. This changes the present centre override | accepted 2026-12-25 (SD-29) |
| D4 | Disagreeing brake channels: higher or lower value? | Higher: loss of braking is D, unintended braking is A | accepted 2026-12-25 (SD-29) |
| D5 | Should the SC check driver brake against the FZC? | Not in this step. Record in the dependent failure analysis that braking has no independent monitor | accepted 2026-12-25 (SD-29) |
| D6 | Keyboard driving in Godot? | Later, outside judged runs: it is not reproducible | accepted 2026-12-25 (SD-29) |
| D7 | Accept 110 ms for a lost brake command against 50 ms of SG-004? | Accept for the bench platform as today (note 2 of the concept), recorded again for driver braking | accepted 2026-12-25 (SD-29) |
| D8 | Are the ratings of HE-021 and HE-022 and the split of ASIL in 5.2 right? | Yes, subject to the dependent failure analysis | accepted 2026-12-25 (SD-29) |
| D9 | Must the accelerator be released after braking? | Yes: no surprise start when the brake is released | accepted 2026-12-25 (SD-29) |

## 10. Steps

Order: 01, 02, then 03, 04, 05 side by side, then 06, 07, 08, 09. No firmware change before XP51-01 and XP51-02 are
approved.

### XP51-01

- **Goal**: Complete the hazard analysis and safety concept for driver steering and braking.
- **Inputs**: this plan with answers to D1, D3, D4, D5, D8; `docs/safety/concept/`; `docs/safety/analysis/dfa.md`
- **Deliverables**:
  - `docs/safety/concept/item-definition.md`: inputs of F-STR and F-BRK
  - `docs/safety/concept/hara.md`: MB-028 to MB-031, HE-021, HE-022, note on the two goal numberings (F9)
  - `docs/safety/concept/safety-goals.md`: new events listed under SG-003 and SG-004, steering safe state per D3
  - `docs/safety/concept/functional-safety-concept.md`: mechanisms SM-025 (input plausibility), SM-026 (arbitration), SM-027 (torque inhibit)
  - `docs/safety/analysis/dfa.md`: SPI1, supply and CVC common causes
  - `docs/safety/analysis/fmea.md`: rows for both inputs
- **Acceptance criteria**:
  - every new malfunction leads to an event, a goal and a mechanism
  - no text inside a `HITL-LOCK` block differs in the diff
  - the lidar brake path gap of section 6 has a named owner
- **Gate**: GX-3, review by the safety owner
- **Definition of done**: The safety owner has recorded approval of the concept changes.

### XP51-02

- **Goal**: Write the technical and software requirements with their trace.
- **Inputs**: XP51-01; answers to D2, D7, D9
- **Deliverables**:
  - `docs/safety/requirements/functional-safety-reqs.md`: FSR-027 to FSR-030
  - `docs/safety/requirements/technical-safety-reqs.md`: TSR-053 to TSR-059; changes of section 4.2
  - `docs/safety/requirements/sw-safety-reqs.md`: SSR-CVC-036 to SSR-CVC-040
  - `docs/aspice/software/sw-requirements/SWR-CVC.md`: SWR-CVC-036 to SWR-CVC-040, fix of SWR-CVC-017
  - `docs/aspice/software/sw-requirements/SWR-FZC.md`: changes to SWR-FZC-007, -009, -011, -026, -028
  - `docs/aspice/system/system-requirements.md`: one system requirement each for driver steering and brake input (next free SYS numbers)
  - `docs/aspice/traceability/traceability-matrix.md`: rows for all new IDs
- **Acceptance criteria**:
  - each new requirement has ASIL, parent, allocation and verification method
  - no requirement names 0x200 or 0x201 as a command
- **Gate**: GX-3
- **Definition of done**: Every new ID traces from hazard to test case name.

### XP51-03

- **Goal**: Make the FZC safe for a changing command (F2, F3, F4).
- **Inputs**: XP51-02; drive-chain O4 and O5; the state of the lost command fix named in "How to read this"
- **Deliverables**:
  - `firmware/ecu/fzc/src/Swc_Brake.c`: `Swc_Brake_MainFunction` (reception status, travel model in the comparison)
  - `firmware/ecu/fzc/src/Swc_Steering.c`: `Swc_Steering_MainFunction` (reception status)
  - `firmware/bsw/services/Com/src/Com.c`: an invalid frame of 0x102 or 0x103 leaves the applied value (per message configuration, other receivers unchanged)
  - `firmware/ecu/fzc/test/test_Swc_Brake_asild.c`, `test_Swc_Steering_asild.c`
- **Acceptance criteria**:
  - tests first, failing on the old code
  - brake 0 to 100 in one step with a servo of 200 %/s raises no fault; a stuck servo still does
  - stopping only 0x103 gives full brake within 110 ms; five valid frames are needed to recover
  - stopping only 0x102 starts return to centre within 110 ms
  - a corrupt 0x103 while braking does not release the brake
- **Gate**: GX-4, GX-3
- **Definition of done**: The FZC unit tests and both loss scenarios pass in SIL.

### XP51-04

- **Goal**: Read the four input channels in the CVC and inject them in SIL.
- **Inputs**: XP51-02; D1
- **Deliverables**:
  - `docs/safety/requirements/hsi-specification.md`: four chip selects with pins
  - `model/ecu_sidecar.yaml`: `Swc_DriverInput` runnable, signals and two trouble codes; files regenerated
  - `firmware/bsw/ecual/IoHwAb/src/IoHwAb.c`: read functions for steering and brake input
  - `firmware/platform/posix/src/Spi_Posix.c`: channel aware values and `SPI_DRIVER_UDP_PORT`
  - `firmware/ecu/cvc/src/Swc_DriverInput.c`, `firmware/ecu/cvc/include/Swc_DriverInput.h`
  - `firmware/ecu/cvc/test/test_Swc_DriverInput_asild.c`
- **Acceptance criteria**:
  - unit tests cover range, stuck, disagreement, read failure, debounce and recovery
  - without the new port the pedal behaves as before (pedal tests unchanged)
  - a centred wheel and a released brake are the start values and raise no fault
- **Gate**: GX-4
- **Definition of done**: The CVC reports validity and value of both inputs in unit tests and in SIL.

### XP51-05

- **Goal**: Make the DBC carry the real scale and the driver input.
- **Inputs**: XP51-02; D2
- **Deliverables**:
  - `gateway/taktflow_vehicle.dbc`: `Driver_Input` 0x104, `Satisfies` attributes of 0x102 and 0x103; ARXML and `cfg` files regenerated, in their own commit
  - `firmware/ecu/fzc/src/Swc_Steering.c`: command read in 0.01 deg
  - `docs/aspice/system/can-message-matrix.md`: the new message
- **Acceptance criteria**:
  - a CVC command of 30 deg decodes as 30.00 with `cantools` and moves the FZC output to 30 deg
  - signed values from -45 to 45 pass unit tests in CVC and FZC
  - CAN matrix integration test passes
- **Gate**: GX-4
- **Definition of done**: One scale for 0x102 in DBC, CVC and FZC.

### XP51-06

- **Goal**: Shape and arbitrate the driver requests in the CVC.
- **Inputs**: XP51-03; XP51-04; XP51-05; D3, D9
- **Deliverables**:
  - `firmware/ecu/cvc/src/Swc_CvcCom.c`: `Swc_CvcCom_TransmitSchedule` sends the arbitrated values and `Driver_Input`
  - `firmware/ecu/cvc/src/Swc_DriverInput.c`: shaping and arbitration function
  - `firmware/ecu/cvc/src/Swc_VehicleState.c`: two input fault events in the transition table
  - `firmware/ecu/cvc/src/Swc_Pedal.c`: torque inhibit while braking
  - `firmware/ecu/cvc/test/test_Swc_CvcCom_asild.c`, `test_Swc_VehicleState_asild.c`, `test_Swc_Pedal_asild.c`
- **Acceptance criteria**:
  - one test per row of section 6 and per pair of neighbouring rows
  - the existing safe-state tests pass; the steering expectation changes only as D3 decides
  - `test_int_safe_state_asild.c` and `test_int_signal_routing_asilc.c` pass
- **Gate**: GX-4, GX-3
- **Definition of done**: Layers 1 to 3 pass.

### XP51-07

- **Goal**: Let every software world and the explorer drive with steering and brake.
- **Inputs**: XP51-06
- **Deliverables**:
  - `xil/profiles/zonal_vehicle/actions.py`: `action_space`, `Driver`
  - `xil/profiles/zonal_vehicle/worlds/sil.yaml`, `sil-godot.yaml`, `sil-realtime.yaml`
  - `xil/profiles/zonal_vehicle/rules.yaml`: the rules of section 8
  - `xil/profiles/zonal_vehicle/scenarios/basic/drive-turn-and-brake.yaml`, `brake-while-accelerating.yaml`, `steer-input-fault.yaml`, `brake-input-fault.yaml`, `brake-command-loss.yaml`, `estop-in-turn.yaml`
  - `xil/tests/test_profile.py`, `test_oracles.py`, `test_vehicle_plant.py`, `test_godot_plant.py`
- **Acceptance criteria**:
  - each rule has a test in which it fails
  - 20 parallel runs of `drive-turn-and-brake` have one trace hash
  - in Godot the car changes heading with the steering and stops with the brake
- **Gate**: GX-1, GX-2
- **Definition of done**: The six scenarios have a verdict in `sil`, and every failure is a recorded finding.

### XP51-08

- **Goal**: Run the six test layers and a campaign with the new actions.
- **Inputs**: XP51-07
- **Deliverables**:
  - `docs/platform/reports/driver-steer-brake.md`
- **Acceptance criteria**:
  - layer table below with exact test numbers, each run at most 5 minutes
  - at least 10 simulated hours of exploration with the new actions; findings classed as code, model or rule
  - reaction times measured against the budgets of TSR-054, TSR-055 and TSR-017
- **Gate**: GX-1, GX-3
- **Definition of done**: The report is in the repository with no open finding without an owner.

| Layer | Content for this work |
|---|---|
| 1 unit | `Swc_DriverInput`, shaping, arbitration, FZC brake and steering |
| 2 module | `Swc_DriverInput` with real IoHwAb and stubbed SPI; CVC state machine with the new events |
| 3 BSW integration | real Com, E2E, RTE: CVC send to FZC receive, invalid and missing frames (`test/framework/src/`) |
| 4 single ECU | CVC program with UDP input, frames 0x102, 0x103, 0x104 observed |
| 5 multi ECU | CVC and FZC programs: command to actuator, loss of each command |
| 6 full system | all seven programs in lockstep and the Docker SIL: scenarios of XP51-07 |

### XP51-09

- **Goal**: Independent review of requirements against code and tests.
- **Inputs**: XP51-08
- **Deliverables**:
  - `docs/platform/reviews/XP-51.md`
- **Acceptance criteria**:
  - the reviewer wrote none of the steps
  - trace from HE to test is checked for every new ID; each finding is fixed or recorded
- **Gate**: GX-3
- **Definition of done**: The review record is in the repository and XP-51 is marked done in the platform plan.

## 11. Not covered

- Steering and brake input on real boards (F11, sensor purchase, HIL and PIL).
- Lidar emergency braking in the FZC brake path (done outside this plan, see section 6).
- Anti-lock braking, steering force feedback, speed control.
- A UDS or network source for driver input.
