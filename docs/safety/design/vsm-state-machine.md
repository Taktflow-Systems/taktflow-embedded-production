# Vehicle State Machine — Design Specification

**Document ID:** VSM-DESIGN-001
**Version:** 3.0 (safety decisions, design section 3.5)
**Date:** 2026-12-25
**ASIL:** D
**Traces to:** TSR-035, SSR-CVC-010 through SSR-CVC-013

**Changed 2026-12-25 (SD-07, SD-08, SD-09, SD-12, SD-13, SD-14, SD-19)**: diagram, transition table and decision 4
follow `safety-decisions.md` 3.5. Review of the new text by the safety owner is open.

---

## State Diagram

```
INIT (0)  --SELF_TEST_PASS, 5 s hold, both heartbeats, no active fault, relay closed-->  RUN (1)
INIT      --SELF_TEST_FAIL-->                                                           SAFE_STOP (4)
RUN       --minor fault, battery warning, derating, lidar fault, temperature lost-->    DEGRADED (2)
DEGRADED  --all faults cleared-->                                                       RUN
DEGRADED  --battery critical, derating 50-->                                            LIMP (3)
RUN, DEGRADED, LIMP  --critical fault, E-stop, drive lost-->                            SAFE_STOP
SAFE_STOP --vehicle below 30 rpm for 1 s-->                                             SHUTDOWN (5)
any state --SC_KILL-->                                                                  SHUTDOWN (terminal)

No way back: LIMP holds until a restart. SAFE_STOP never returns to INIT. The way out is a power cycle.
```

## States

| State | Value | Description | Entry Actions | Safe State? |
|-------|-------|-------------|---------------|-------------|
| **INIT** | 0 | Boot, self-test, waiting for heartbeats | Run self-test, OLED "INIT", torque 0%, brake 100% (SD-41) | No (transitional) |
| **RUN** | 1 | Nominal operation | Enable all actuators, torque limit 100% | No (operational) |
| **DEGRADED** | 2 | Minor fault, reduced capability | Torque limit 75%, warn driver | Yes (reduced) |
| **LIMP** | 3 | Battery/thermal issue, very limited | Torque limit 30%, speed limit 20 km/h | Yes (reduced) |
| **SAFE_STOP** | 4 | Critical fault, stopping vehicle | Torque 0%, motor cutoff, auto-brake, OLED "FAULT" | Yes (active stop) |
| **SHUTDOWN** | 5 | Terminal state, all safe defaults | All actuators off, NVM write, wait for power-off | Yes (terminal) |

## Events and Transitions

| Event | ID | From → To | ASIL | HARA Mapping |
|-------|-----|-----------|------|-------------|
| SELF_TEST_PASS | 0 | INIT → RUN (guarded, see below) | D | — |
| SELF_TEST_FAIL | 1 | INIT → SAFE_STOP | D | — |
| PEDAL_FAULT_SINGLE | 2 | RUN → DEGRADED | D | HE-001 (SG-001) |
| PEDAL_FAULT_DUAL | 3 | RUN/DEGRADED/LIMP → SAFE_STOP | D | HE-001 (SG-001) |
| CAN_TIMEOUT_SINGLE | 4 | RUN/DEGRADED/LIMP → SAFE_STOP | D | HE-012 (SG-008) |
| CAN_TIMEOUT_DUAL | 5 | RUN/DEGRADED/LIMP → SAFE_STOP | D | HE-012 (SG-008) |
| ESTOP | 6 | RUN/DEGRADED/LIMP → SAFE_STOP | B | HE-020 (SG-008) |
| **SC_KILL** | 7 | **ANY → SHUTDOWN** | D | HE-012 (SG-008) |
| FAULT_CLEARED | 8 | DEGRADED → RUN | D | — |
| CAN_RESTORED | 9 | none (removed from LIMP) | D | — |
| VEHICLE_STOPPED | 10 | SAFE_STOP → SHUTDOWN (speed below 30 rpm for 1 s) | D | — |
| MOTOR_CUTOFF | 11 | RUN → DEGRADED (fail-silent); DEGRADED/LIMP → SAFE_STOP | B | HE-002 (SG-001) |
| BRAKE_FAULT | 12 | RUN/DEGRADED/LIMP → SAFE_STOP | D | HE-005 (SG-004) |
| STEERING_FAULT | 13 | RUN/DEGRADED/LIMP → SAFE_STOP | D | HE-004 (SG-003) |
| BATTERY_WARN | 14 | RUN → DEGRADED | A | HE-010 (SG-006) |
| BATTERY_CRIT | 15 | RUN → DEGRADED, next cycle LIMP; DEGRADED → LIMP; LIMP → SAFE_STOP | A | HE-010 (SG-006) |
| CREEP_FAULT | 16 | RUN/DEGRADED/LIMP → SAFE_STOP | D | HE-017 (SG-001) |
| THERMAL_WARN | 17 | RUN → DEGRADED | A | SG-006 |
| THERMAL_LIMP | 18 | RUN → DEGRADED; DEGRADED → LIMP | A | SG-006 |
| THERMAL_STOP | 19 | RUN/DEGRADED/LIMP → SAFE_STOP | A | SG-006 |
| LIDAR_FAULT | 20 | RUN → DEGRADED | C | SG-007 |
| DRIVE_LOST (`CVC_EVT_DRIVE_LOST`) | 21 | RUN/DEGRADED/LIMP → SAFE_STOP | B | SG-002 |
| `Motor_Temperature` lost | none | RUN → DEGRADED | A | SG-006 |

## Conditions

- **INIT to RUN**: self-test passed, 5 s hold, both zone heartbeats, no active fault and the relay reported closed.
  Active fault: E-stop, pedal, brake, steering or motor fault, motor cutoff, critical battery, derating 0.
  INIT waits; it does not become SAFE_STOP.
- **Drive lost**: a torque request of at least 5 percent is sent, `Motor_Current` is valid and `MotorEnable` is 0,
  5 cycles (50 ms) in a row.
- **Fault bits**: a steering or brake fault is present when the status message or the FZC heartbeat says so. A lost
  heartbeat keeps its own reaction.
- **After an obstacle or a cutoff request**: the torque stays 0 until the pedal was in its dead zone once. The same
  holds when RUN begins (SD-34).

## Key Design Decisions

### 1. SC_KILL → SHUTDOWN (not SAFE_STOP)

**Decision:** SC_KILL transitions directly to SHUTDOWN from any state.
**Rationale:** The Safety Controller kills the power relay when the main ECU has failed to reach safe state. This is an external override — the main ECU is no longer in control. ISO 26262-4 Clause 7.4.4.5: independent safety mechanism operates independently. Waymo/Cruise: SC kills = instant power loss = SHUTDOWN.
**Implication:** SHUTDOWN entry actions must execute quickly (NVM write + actuator safe defaults).

### 2. MOTOR_CUTOFF → DEGRADED (not SAFE_STOP)

**Decision:** Loss of motor torque is a DEGRADED transition, not SAFE_STOP.
**Rationale:** Loss of torque is fail-silent (ASIL B). The vehicle can still brake and steer. Bosch 3-level degradation model: Level 1 (performance limitation). ISO 26262 allows DEGRADED as safe state for loss-of-function faults.
**Contrast:** CREEP_FAULT (unintended torque) is fail-active (ASIL D) → SAFE_STOP. Drive lost (torque asked, motor
off) is SAFE_STOP (SD-07).

### 3. Fault Confirmation (30ms / 3 cycles)

**Decision:** Motor/brake/steering faults require 3 consecutive 10ms confirmations.
**Rationale:** Industry standard 20-50ms debounce. Infineon AURIX reference: 3 cycles at 10ms. Within ASIL D FTTI budget (50-100ms).
**Source:** Bosch SAE 2016-01-0127, Infineon AP32393.

### 4. SAFE_STOP Recovery (withdrawn)

**Withdrawn 2026-12-25 (SD-12).** The former decision sent SAFE_STOP back to INIT after a 5 s clear window.
`safety-goals.md` 6.2 names the ignition cycle as the only exit of SS-MOTOR-OFF and FSR-019 allows only SHUTDOWN.
The demonstration build without production timing keeps the automatic recovery
(`CVC_SAFE_STOP_AUTO_RECOVERY` in its platform header), because nobody can cycle its ignition. A target build that
sets it does not compile.

### 5. NVM State Persistence (NOT YET IMPLEMENTED)

**Decision:** Deferred. SSR-CVC-019 requires NVM persistence to prevent reset-washing.
**Status:** Dem module stores DTCs. NvM backing for vehicle state not implemented.
**Risk:** Power cycle clears fault state. Acceptable for bench, not for production.

## Timing Budget

| Path | Detection | Confirmation | Reaction | Total | FTTI |
|------|-----------|-------------|----------|-------|------|
| Pedal dual fault → SAFE_STOP | 10ms | 30ms | 5ms | 45ms | 50ms (SG-001) |
| Creep fault → SAFE_STOP | 10ms | 30ms | 5ms | 45ms | 50ms (SG-001) |
| Brake fault → SAFE_STOP | 10ms | 30ms | 5ms | 45ms | 50ms (SG-004) |
| Steering fault → SAFE_STOP | 10ms | 30ms | 5ms | 45ms | 100ms (SG-003) |
| Drive lost → SAFE_STOP | 10ms | 50ms | 5ms | 65ms | 200ms (SG-002) |
| CAN timeout → SAFE_STOP | 500ms | — | 10ms | 510ms | — |
| SC_KILL → SHUTDOWN | — | — | <5ms | <5ms | 100ms (SG-008) |

## Implementation Reference

**Source file:** `firmware/ecu/cvc/src/Swc_VehicleState.c`
**Transition table:** `transition_table` (6 states by events)
**Event derivation:** `Swc_VehicleState_MainFunction` (10ms cyclic)
**Fault confirmation:** `Swc_VehicleState_ConfirmFault`

## Known Issues

1. **16 pre-existing test failures** in `test_Swc_VehicleState_asild.c` — stale mock signal IDs and CAN_TIMEOUT severity expectation mismatch. Need investigation.
2. **NVM persistence not implemented** — SSR-CVC-019 deferred. A fault that is still present blocks the start (SD-35).
3. **CAN_TIMEOUT_SINGLE goes to SAFE_STOP** — some tests expect LIMP. Need to verify against HARA whether single-zone CAN loss is minor (LIMP) or critical (SAFE_STOP).
