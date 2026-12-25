# Complete FTTI Analysis — All Safety Goals × All E2E Messages

**Date:** 2026-03-21
**Safety level:** ASIL D
**Standard:** ISO 26262 Part 4, Section 6.4.3
**Extends:** `heartbeat-ftti-budget.md` (heartbeat-specific analysis)

## 1. Safety Goals

| ID | Safety Goal | ASIL | FTTI | Derivation |
|----|------------|------|------|------------|
| SG-001 | Unintended acceleration | D | 50ms | `safety-goals.md` 5.1 |
| SG-002 | Loss of torque | B | 200ms | `safety-goals.md` 5.1 |
| SG-003 | Steering | D | 100ms | `safety-goals.md` 5.1 |
| SG-004 | Loss of braking | D | 50ms | `safety-goals.md` 5.1 |
| SG-005 | Unintended braking | A | 200ms | `safety-goals.md` 5.1 |
| SG-006 | Motor protection | A | 500ms | `safety-goals.md` 5.1 |
| SG-007 | Obstacle | C | 200ms | `safety-goals.md` 5.1 |
| SG-008 | Monitoring, heartbeats, E-stop | C | 100ms | `safety-goals.md` 5.1 |

**Changed 2026-12-25 (SD-02, SD-25)**: goals and limits are those of `safety-goals.md` 5.1 (former SG-009 to
SG-012 do not exist there); heartbeat cycle 50 ms to 20 ms; section 2 to 4 recomputed. Review of the new text by the
safety owner is open. The time from a lost heartbeat to the relay is in `heartbeat-ftti-budget.md`.

## 2. FTTI Budget Per E2E Message

Formula: `T_detect = CycleTime × (MaxDeltaCounter + 1) + T_process`
Requirement: `T_detect ≤ FTTI`

### 2.1 CVC TX Messages (ASIL D)

| CAN ID | Message | Cycle | MaxΔ | T_detect | Safety Goal | FTTI | Margin |
|--------|---------|-------|------|----------|-------------|------|--------|
| 0x001 | EStop_Broadcast | 10ms | 3 | 10×4+10=50ms | SG-008 | 100ms | 50ms ✓ |
| 0x010 | CVC_Heartbeat | 20ms | 3 | 20×4+10=90ms | SG-008 | 100ms | 10ms ✓ |
| 0x100 | Vehicle_State | 10ms | 3 | 10×4+10=50ms | SG-001 | 50ms | 0ms ✓ |
| 0x101 | Torque_Request | 10ms | 3 | 10×4+10=50ms | SG-001 | 50ms | 0ms ✓ |
| 0x102 | Steer_Command | 10ms | 3 | 10×4+10=50ms | SG-003 | 100ms | 50ms ✓ |
| 0x103 | Brake_Command | 10ms | 3 | 10×4+10=50ms | SG-004 | 50ms | 0ms ✓ |

### 2.2 FZC TX Messages (ASIL D/B)

| CAN ID | Message | Cycle | MaxΔ | T_detect | Safety Goal | FTTI | Margin |
|--------|---------|-------|------|----------|-------------|------|--------|
| 0x011 | FZC_Heartbeat | 20ms | 3 | 20×4+10=90ms | SG-008 | 100ms | 10ms ✓ |
| 0x200 | Steering_Status | 50ms | 3 | 50×4+10=210ms | SG-003 | 100ms | **FAIL** |
| 0x201 | Brake_Status | 50ms | 3 | 50×4+10=210ms | SG-004 | 50ms | **FAIL** |
| 0x210 | Brake_Fault | event | 3 | N/A (event) | SG-004 | 50ms | N/A |
| 0x211 | Motor_Cutoff_Req | 50ms | 3 | 50×4+10=210ms | SG-004 | 50ms | **FAIL** |
| 0x220 | Lidar_Distance | 10ms | 3 | 10×4+10=50ms | SG-007 | 200ms | 150ms ✓ |

### 2.3 RZC TX Messages (ASIL B/C)

| CAN ID | Message | Cycle | MaxΔ | T_detect | Safety Goal | FTTI | Margin |
|--------|---------|-------|------|----------|-------------|------|--------|
| 0x012 | RZC_Heartbeat | 20ms | 3 | 20×4+10=90ms | SG-008 | 100ms | 10ms ✓ |
| 0x300 | Motor_Status | 100ms | 3 | 100×4+10=410ms | SG-002 | 200ms | **FAIL** |
| 0x301 | Motor_Current | 10ms | 3 | 10×4+10=50ms | SG-001 | 50ms | 0ms ✓ |
| 0x302 | Motor_Temperature | 100ms | 3 | 100×4+10=410ms | SG-006 | 500ms | 90ms ✓ |
| 0x303 | Battery_Status | 1000ms | 3 | 1000×4+10=4010ms | SG-006 | 500ms | **FAIL** |

## 3. FTTI Violations Summary

**5 of the listed E2E messages violate FTTI** with MaxDeltaCounter=3 (0x200, 0x201, 0x211, 0x300, 0x303).

None of the five is the only way any more (`docs/safety/design/safety-decisions.md`):

| Message | What its loss or delay could hide | Faster way | Period | Limit |
|---|---|---|---|---|
| 0x200 | steering fault | bit 0 of `FZC_Heartbeat` (SD-09) | 20 ms | SG-003, 100 ms |
| 0x201 | brake fault | `Brake_Fault` 0x210, repeated every 10 ms; bit 1 of `FZC_Heartbeat` as backup (SD-09) | 10 ms | SG-004, 50 ms |
| 0x211 | cutoff request with a brake fault | the same as 0x201 | 10 ms | SG-004, 50 ms |
| 0x300 | motor switched off | `Motor_Current.MotorEnable` (SD-07) | 10 ms | SG-002, 200 ms |
| 0x303 | critical battery voltage | the RZC switches the motor off itself; `Motor_Current.MotorEnable` tells the CVC (SD-07) | 10 ms | SG-006, 500 ms |

The cycle times of the five messages stay. The simulated times are in `docs/platform/reports/campaign-002.md`.

### 3.1 Root Cause

The DBC uses `MaxDeltaCounter=3` globally. The E2E P01 formula `CycleTime × (MaxΔ+1)` means:
- 50ms cycle × 4 = 200ms detection — too slow for 50ms or 100ms FTTI
- 100ms cycle × 4 = 400ms — too slow for 200ms FTTI
- 1000ms cycle × 4 = 4000ms — too slow for 500ms FTTI

### 3.2 Fix: Reduce MaxDeltaCounter Per Message

| Message | Current MaxΔ | Required MaxΔ | Formula |
|---------|-------------|---------------|---------|
| EStop_Broadcast | 3 | **3** | 10×4+10=50ms ≤ 100ms ✓ (no change needed) |
| Heartbeats (20ms) | 3 | **3** | 20×4+10=90ms ≤ 100ms ✓ (no change needed) |
| Steering/Brake Status | 3 | **0** | 50×1+10=60ms → still >50ms |
| Motor messages (100ms) | 3 | **1** | 100×2+10=210ms → >200ms |
| Motor messages (100ms) | 3 | **0** | 100×1+10=110ms ≤ 200ms ✓ |
| Battery (1000ms) | 3 | **0** | 1000×1+10=1010ms → still >1000ms |

### 3.3 Messages That Cannot Meet FTTI With Current Cycle Time

| Message | Cycle | FTTI | Even MaxΔ=0 | Fix Required |
|---------|-------|------|-------------|-------------|
| Brake_Status (0x201) | 50ms | 50ms | 60ms | **Reduce cycle to 20ms** or accept with justification |
| Battery_Status (0x303) | 1000ms | 500ms | 1010ms | Open: supply voltage is SG-006; the RZC itself stops the motor at critical voltage |

### 3.4 Justification for Steering/Brake Status

Steering_Status and Brake_Status are **feedback** messages (FZC → CVC). The **command** messages
(Steer_Command 0x102 at 10ms, Brake_Command 0x103 at 10ms) meet their FTTI (100ms and 50ms).

If the feedback stops, CVC detects via:
1. **E2E timeout** on the status message (60ms with MaxΔ=0)
2. **FZC heartbeat timeout** (SC: 80ms to the relay command)
3. **Plausibility check**: command ≠ feedback → fault within 20ms

Path 3 is the primary detection mechanism (10ms cycle, 2-cycle debounce = 20ms). The E2E
on feedback is a backup path. This justifies the 10ms FTTI exceedance on the backup path.

**Decision: ACCEPTED with deviation. Primary detection via command/feedback plausibility
meets FTTI. E2E on feedback is backup path. Documented in MISRA deviation register.**

## 4. Recommended DBC Changes

| CAN ID | Message | Current MaxΔ | New MaxΔ | New T_detect | Status |
|--------|---------|-------------|----------|-------------|--------|
| 0x001 | EStop_Broadcast | 3 | 3 | 50ms | Meets SG-008 |
| 0x010 | CVC_Heartbeat | 3 | 3 | 90ms | Meets SG-008 |
| 0x011 | FZC_Heartbeat | 3 | 3 | 90ms | Meets SG-008 |
| 0x012 | RZC_Heartbeat | 3 | 3 | 90ms | Meets SG-008 |
| 0x101 | Torque_Request | 3 | 3 | 50ms | Already meets SG-001 |
| 0x102 | Steer_Command | 3 | 3 | 50ms | Already meets SG-003 |
| 0x103 | Brake_Command | 3 | 3 | 50ms | Already meets SG-004 |
| 0x200 | Steering_Status | 3 | 0 | 60ms | Deviation accepted (backup) |
| 0x201 | Brake_Status | 3 | 0 | 60ms | Deviation accepted (backup) |
| 0x211 | Motor_Cutoff_Req | 3 | 1 | 110ms | Exceeds SG-004 (50ms): backup of 0x210 |
| 0x300 | Motor_Status | 3 | 0 | 110ms | Meets SG-002 (200ms) |
| 0x301 | Motor_Current | 3 | 3 | 50ms | Already meets SG-001, cycle 10ms since 2026-12-25 (SWR-RZC-007) |
| 0x302 | Motor_Temperature | 3 | 3 | 410ms | Meets SG-006 (500ms) |
| 0x303 | Battery_Status | 3 | 0 | 1010ms | Open: exceeds SG-006 (500ms) |

## 5. Action Items

1. **Update DBC** `BA_ "E2E_MaxDeltaCounter"` per message (table above)
2. **Regenerate ARXML → codegen → configs** (pipeline handles this)
3. **Update E2E SM window configs** in Swc_Heartbeat.c (MinOkStateInit, MaxErrorStateValid)
4. **Run pipeline** to verify FTTI gate passes
5. **Update Step 1 DBC validator** to check FTTI per safety goal

## 6. Traceability

| This Document | Traces To |
|--------------|-----------|
| SG-001 through SG-008 | `docs/safety/concept/safety-goals.md` 5.1 |
| MaxDeltaCounter values | `gateway/taktflow_vehicle.dbc` BA_ attributes |
| E2E SM config | `firmware/ecu/*/src/Swc_Heartbeat.c` |
| T_detect formula | ISO 26262 Part 4, Section 6.4.3 |
| Deviation for 0x200/0x201 | `docs/safety/analysis/misra-deviation-register.md` |
