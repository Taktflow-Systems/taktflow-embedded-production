---
document_id: SDP-PLAN
title: "Plan: carry out the safety decisions"
version: "1.0"
status: active
---

# Plan: carry out the safety decisions

**Status**: DONE 2026-12-26 (pull request 33)
**Created**: 2026-12-25
**Goal**: every answer of `docs/safety/design/safety-decisions.md` is in the firmware, the simulation and the safety documents.

## How to read this

Audience: an AI worker or engineer who starts without context. Read `docs/safety/design/safety-decisions.md` first; its
SD numbers are used here. Each step has an ID that never changes, a goal, inputs, deliverables, acceptance criteria, a
gate and one sentence that says when it is done. The gates GX-1 to GX-4 are defined in
`docs/plans/plan-exploration-platform.md`. SDP-02 to SDP-08 touch different files and can run at the same time.

## Overview

| Step | Goal | Status |
|---|---|---|
| SDP-01 | Give every slice the messages and signals it needs. | DONE: signals and messages generated from the DBC, codegen gate of the CI green |
| SDP-02 | Safety Controller: SD-02, SD-03, SD-04, SD-06, SD-11, SD-16. | DONE: SC unit tests; decisions SD-02 to SD-16 |
| SDP-03 | CVC: SD-07 to SD-09, SD-12 to SD-14, SD-16, SD-19. | DONE: CVC unit tests (419); SD-41 and SD-43 added |
| SDP-04 | RZC: SD-04, SD-16, SD-24, SD-30. | DONE: RZC unit tests; SD-37 and SD-39 added |
| SDP-05 | FZC: SD-10, SD-16, SD-18, SD-21 and its watchdog. | DONE: FZC unit tests (346); SD-38 and SD-42 added |
| SDP-06 | Diagnostics and the tests that failed before this work. | DONE: 110 tests of `tools/arxml` and 666 tests of `firmware/bsw` pass |
| SDP-07 | Bring the simulated world and its rules to the decisions. | DONE: `xil/tests`, rules corrected in ten places |
| SDP-08 | Write the decisions into the safety documents. | DONE: texts marked "Changed", their review by the safety owner is open |
| SDP-09 | Prove the whole on the simulated vehicle. | DONE: `docs/platform/reports/campaign-002.md` |
| SDP-10 | Have the changes reviewed by someone who did not write them, and land them. | DONE: `docs/platform/reviews/safety-decisions.md`, pull request 33 |

Not in this plan: driver steering and braking (`plan-driver-steer-brake.md`), actuator units of the STM32 `Pwm` port (row
O6, needs the board), and everything that needs a bought part (design 3.10).

## Steps

### SDP-01

- **Goal**: Give every slice the messages and signals it needs.
- **Inputs**: `docs/safety/design/safety-decisions.md`
- **Deliverables**:
  - `gateway/taktflow_vehicle.dbc`: 0x010 to 0x012 every 20 ms; FZC receives `Motor_Status`; `Vehicle_State_TorqueRequest`; `DTC_Broadcast_Number` 24 bit; `UDS_Resp_TCU` on 0x7EB
  - `model/ecu_sidecar.yaml`: RTE slots of their own for the two heartbeat link states of the CVC (SD-09)
  - regenerated `arxml/`, `arxml_v2/`, `firmware/ecu/*/cfg/`, generated headers; hand-written users of renamed names
- **Acceptance criteria**:
  - all seven programs compile
  - generating twice gives no difference
  - tests of the DBC and generator tools: no failure that `main` does not have
- **Gate**: GX-4
- **Definition of done**: The generated files on the branch come from the changed sources.

### SDP-02

- **Goal**: Safety Controller: SD-02, SD-03, SD-04, SD-06, SD-11, SD-16.
- **Inputs**: SDP-01
- **Deliverables**:
  - `firmware/platform/tms570/include/Sc_Cfg_Platform.h`, `firmware/ecu/sc/include/Sc_Hw_Cfg.h`: times and limits of design 3.2, 3.3, 3.8
  - `firmware/ecu/sc/src/sc_plausibility.c`, `sc_heartbeat.c`, `sc_can.c`, `sc_relay.c`
  - `firmware/ecu/sc/test/`: a test for each row of the table in design 3.3, at the limit and one step below
- **Acceptance criteria**:
  - each new test fails on the old code
  - all SC unit tests pass with target timing
- **Gate**: GX-4
- **Definition of done**: The table of design 3.3 is the behaviour of the unit tests.

### SDP-03

- **Goal**: CVC: SD-07 to SD-09, SD-12 to SD-14, SD-16, SD-19.
- **Inputs**: SDP-01
- **Deliverables**:
  - `firmware/ecu/cvc/src/Swc_VehicleState.c`, `Swc_CvcCom.c`, `Swc_Pedal.c`, `Swc_CanMonitor.c`
  - `firmware/ecu/cvc/cfg/platform_*/Cvc_Cfg_Platform.h`: `CVC_SAFE_STOP_AUTO_RECOVERY`
  - `firmware/ecu/cvc/test/`
- **Acceptance criteria**:
  - each new test fails on the old code
  - all CVC unit tests pass
  - no table entry leads out of SAFE_STOP except to SHUTDOWN
- **Gate**: GX-4
- **Definition of done**: The table of design 3.5 is the transition table of the code.

### SDP-04

- **Goal**: RZC: SD-04, SD-16, SD-24, SD-30.
- **Inputs**: SDP-01
- **Deliverables**:
  - `firmware/ecu/rzc/src/Swc_Motor.c`, `Swc_RzcSafety.c`
  - `firmware/ecu/rzc/test/`
- **Acceptance criteria**:
  - 40 percent request at 70 degC gives 40 percent
  - an overcurrent keeps the motor off and the watchdog fed
  - all RZC unit tests pass
- **Gate**: GX-4
- **Definition of done**: The derating is a cap in the code.

### SDP-05

- **Goal**: FZC: SD-10, SD-16, SD-18, SD-21 and its watchdog.
- **Inputs**: SDP-01
- **Deliverables**:
  - `firmware/ecu/fzc/src/Swc_Steering.c`, `Swc_Brake.c`, `Swc_Lidar.c`, `Swc_FzcSafety.c`, `Swc_FzcCanMonitor.c`
  - `firmware/ecu/fzc/test/`
- **Acceptance criteria**:
  - two bad steering readings change nothing, three disable the servo
  - a full brake step reports no fault, a stuck servo does within 200 ms
  - the braking zone follows the formula of design 3.6 at 0, 72, 140, 177 and 335 cm/s
  - all FZC unit tests pass
- **Gate**: GX-4
- **Definition of done**: The behaviour of design 3.6 is covered by unit tests.

### SDP-06

- **Goal**: Diagnostics and the tests that failed before this work.
- **Inputs**: SDP-01
- **Deliverables**:
  - `firmware/bsw/services/src/Dem.c`, its tests and the TCU: SD-26
  - `tools/arxml/`: the 9 failing tests of `test_fail_closed_diagnostics.py`
  - `firmware/bsw`: `test_PduR_asild` links
  - `firmware/ecu/sc/src/sc_startup.S`: `_memInit_` keeps r4 to r6 and r11 (R26)
- **Acceptance criteria**:
  - the named tests pass without a weaker expectation
  - all unit tests of `firmware/bsw` pass
- **Gate**: GX-4
- **Definition of done**: No known failing test is left in `tools/arxml` and `firmware/bsw`.

### SDP-07

- **Goal**: Bring the simulated world and its rules to the decisions.
- **Inputs**: `docs/safety/design/safety-decisions.md`
- **Deliverables**:
  - `xil/profiles/zonal_vehicle/plant.py`, `actions.py`: own supply of the brake servo, `plant.brake_supply`
  - `xil/profiles/zonal_vehicle/rules.yaml`, `oracles.py`: limits of the design, a rule for a collision with an obstacle that could be seen in time
  - `xil/tests/`
- **Acceptance criteria**:
  - each changed rule has a test that a real defect still fails
  - `xil/tests` pass with the old programs except for findings the new rules are meant to show
- **Gate**: GX-1
- **Definition of done**: The rules judge the decided behaviour.

### SDP-08

- **Goal**: Write the decisions into the safety documents.
- **Inputs**: `docs/safety/design/safety-decisions.md`
- **Deliverables**:
  - `docs/safety/requirements/*.md`, `docs/safety/concept/functional-safety-concept.md`, `docs/safety/design/vsm-state-machine.md`
  - `docs/safety/analysis/heartbeat-ftti-budget.md`, `ftti-complete.md`, `dfa.md`
  - `docs/aspice/software/sw-requirements/SWR-{CVC,FZC,RZC,SC,TCU,BSW}.md`, `docs/aspice/system/can-message-matrix.md`
  - `docs/plans/plan-driver-steer-brake.md`: D1 to D9 answered
- **Acceptance criteria**:
  - each changed requirement names its SD number and the date
  - no text inside a `HITL-LOCK` block changed: `git diff` shows none
- **Gate**: review by the safety owner
- **Definition of done**: No requirement contradicts the design document.

### SDP-09

- **Goal**: Prove the whole on the simulated vehicle.
- **Inputs**: SDP-02 to SDP-07
- **Deliverables**:
  - `docs/platform/reports/campaign-002.md`
  - `xil/profiles/zonal_vehicle/known-findings.yaml` without the rows that are solved
  - solved scenarios moved out of `scenarios/found/open/`
- **Acceptance criteria**:
  - `start-and-idle`, `drive-and-coast` pass in `sil` and in 80 shifted starts
  - replay of all kept scenarios and a new campaign (sil, edges, races) show only findings that the list names
  - `xil/tests` pass
- **Gate**: GX-1, GX-2
- **Definition of done**: The known list holds only accepted risks of design section 5 and what this plan names as open.

### SDP-10

- **Goal**: Have the changes reviewed by someone who did not write them, and land them.
- **Inputs**: SDP-08, SDP-09
- **Deliverables**:
  - `docs/platform/reviews/safety-decisions.md`, each finding answered
  - merge into `main`
- **Acceptance criteria**:
  - CI is green
  - Exploration Nightly passes on `main`
- **Gate**: GX-3
- **Definition of done**: The branch is merged.
