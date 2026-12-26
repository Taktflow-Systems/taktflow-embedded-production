# Heartbeat FTTI Budget Analysis

**Date:** 2026-12-25
**Safety level:** ASIL D
**Standard:** ISO 26262 Part 4 — FTTI (Fault Tolerant Time Interval)

**Changed 2026-12-25 (SD-02, SD-16, SD-25)**: new budget from `safety-decisions.md` 3.2: heartbeats every 20 ms, SC
timeout 6 cycles, confirmation 2 cycles. Review of the new text by the safety owner is open. The numbers are judged
in the simulated world only.

## 1. Overview

This document shows that a lost heartbeat opens the kill relay within the FTTI of SG-008 (100 ms,
`safety-goals.md` 5.1). The Safety Controller (SC) path carries this proof. The CVC also monitors the FZC and RZC
heartbeats; that path is not part of the proof.

## 2. Safety Goal FTTI Summary

| ID | Safety Goal | FTTI | Primary Detection | HB Role |
|----|------------|------|-------------------|---------|
| SG-001 | Unintended acceleration | 50ms | Pedal plausibility (CVC, 10ms) | Complementary |
| SG-003 | Unintended steering | 100ms | Steering check (FZC, 10ms) | Complementary |
| SG-004 | Loss of braking | 50ms | Brake fault RX (CVC, 10ms) | Complementary |
| SG-008 | Monitoring, heartbeats, E-stop | 100ms | **Heartbeat (primary)** | **Primary** |

## 3. Budget: last heartbeat to relay contacts (worst case)

| Step | Time | Sum |
|------|------|-----|
| Last heartbeat received, SC counter starts | 0 ms | 0 ms |
| SC timeout, 6 cycles of 10 ms (two lost heartbeats tolerated) | 60 ms | 60 ms |
| Confirmation, 2 cycles | 20 ms | 80 ms |
| Relay command to relay contacts | 5 ms | **85 ms** |

85 ms is inside the 100 ms of SG-008 (margin 15 ms). A relay with a slower dropout (10 ms) gives 90 ms.

## 4. Values

| Quantity | Old | New |
|---|---|---|
| Period of 0x010, 0x011, 0x012 | 50 ms | 20 ms |
| SC timeout | 10 cycles of 10 ms | 6 cycles |
| SC confirmation | 3 cycles | 2 cycles |
| Last heartbeat to relay command | 130 ms | 80 ms |
| Relay | 5 ms | 5 ms |
| Lost heartbeats tolerated in a row | 1 | 2 |

- A heartbeat may come 20 ms late after two lost ones before the timeout of 60 ms.
- Bus load: three messages, 30 more frames a second each, about 130 bits: 12 kbit/s, 2.4 percent of 500 kbit/s.
- The SC counts receptions for "stuck in DEGRADED" (250, 5 s) and "two fault bits" (50, 1 s).
- HIL builds keep their long timeouts.

## 5. CVC Heartbeat Monitoring

The CVC monitors FZC and RZC heartbeats by their reception deadline and the E2E state machine
(`Swc_Heartbeat.c`). Its windows are counted in heartbeat periods, so their times follow the 20 ms period. No
decision fixes a CVC detection time, and SWR-CVC-022 keeps its 200 ms.

## 6. Start-up

One value of 2 s (SD-16): silence of the bus and missing heartbeats are judged 2 s after the start of the unit, or
from the first frame on. Peers send after about 500 ms. HIL builds keep 10 s.

## 7. Traceability

| Requirement | Implementation | Test |
|-------------|---------------|------|
| SWR-CVC-022 | `Swc_Heartbeat.c` (CVC) — E2E SM-based per-ECU monitoring | `test_Heartbeat_SM_FZC_INIT_to_VALID_after_2_OKs` |
| SWR-SC-004, SSR-SC-003 | `sc_heartbeat.c` — 6-cycle timeout | unit tests of `firmware/ecu/sc/test/` |
| SWR-SC-006, SSR-SC-005 | `sc_heartbeat.c` — 2-cycle confirmation | unit tests of `firmware/ecu/sc/test/` |
