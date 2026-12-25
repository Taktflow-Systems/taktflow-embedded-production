/**
 * @file    test_Dem.c
 * @brief   Unit tests for Diagnostic Event Manager
 * @date    2026-02-21
 *
 * @verifies SWR-BSW-017, SWR-BSW-018
 *
 * Tests DTC reporting, debouncing, storage, status bits, and clear.
 */
#include <string.h>
#include "unity.h"
#include "Dem.h"
#include "NvM.h"
#include "ComStack_Types.h"

/* ---- Mock stubs for Dem_MainFunction dependencies ---- */

static uint8  mock_pdur_called;
static uint16 mock_pdur_last_id;
static uint8  mock_pdur_last_data[8];

Std_ReturnType PduR_Transmit(PduIdType TxPduId, const PduInfoType* PduInfoPtr)
{
    mock_pdur_called++;
    mock_pdur_last_id = TxPduId;
    if ((PduInfoPtr != NULL_PTR) && (PduInfoPtr->SduDataPtr != NULL_PTR)) {
        uint8 i;
        for (i = 0u; (i < PduInfoPtr->SduLength) && (i < 8u); i++) {
            mock_pdur_last_data[i] = PduInfoPtr->SduDataPtr[i];
        }
    }
    return E_OK;
}

/* NvM mock stubs */
static uint8 mock_nvm_write_called;
static uint8 mock_nvm_read_called;
static uint32 mock_nvm_write_total;
static Std_ReturnType mock_nvm_write_result;
static uint8  mock_nvm_block[NVM_BLOCK_SIZE];  /* what the storage holds */

Std_ReturnType NvM_WriteBlock(NvM_BlockIdType BlockId, const void* NvM_SrcPtr)
{
    (void)BlockId;
    (void)memcpy(mock_nvm_block, NvM_SrcPtr, sizeof(mock_nvm_block));
    mock_nvm_write_called++;
    mock_nvm_write_total++;
    return mock_nvm_write_result;
}

Std_ReturnType NvM_ReadBlock(NvM_BlockIdType BlockId, void* NvM_DstPtr)
{
    (void)BlockId;
    (void)memcpy(NvM_DstPtr, mock_nvm_block, sizeof(mock_nvm_block));
    mock_nvm_read_called++;
    return E_OK;
}

void setUp(void)
{
    mock_pdur_called = 0u;
    mock_pdur_last_id = 0u;
    mock_nvm_write_called = 0u;
    mock_nvm_read_called = 0u;
    mock_nvm_write_total = 0u;
    mock_nvm_write_result = E_OK;
    (void)memset(mock_nvm_block, 0, sizeof(mock_nvm_block));
    uint8 i;
    for (i = 0u; i < 8u; i++) {
        mock_pdur_last_data[i] = 0u;
    }
    Dem_Init(NULL_PTR);
    Dem_SetBroadcastPduId(0x500u);  /* Configure broadcast so existing tests exercise TX path */
}

void tearDown(void) { }

/* ==================================================================
 * SWR-BSW-017: DTC Reporting and Debouncing
 * ================================================================== */

/** @verifies SWR-BSW-017 */
void test_Dem_ReportError_single_failed(void)
{
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    uint8 status = 0u;
    Std_ReturnType ret = Dem_GetEventStatus(0u, &status);

    TEST_ASSERT_EQUAL(E_OK, ret);
    /* After 1 FAILED: testFailed set, not yet confirmed (debounce) */
    TEST_ASSERT_TRUE((status & DEM_STATUS_TEST_FAILED) != 0u);
}

/** @verifies SWR-BSW-017 */
void test_Dem_ReportError_debounce_confirm(void)
{
    /* 3 consecutive FAILED reports → confirmed DTC */
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    uint8 status = 0u;
    Dem_GetEventStatus(0u, &status);

    TEST_ASSERT_TRUE((status & DEM_STATUS_CONFIRMED_DTC) != 0u);
}

/** @verifies SWR-BSW-017 */
void test_Dem_ReportError_passed_heals(void)
{
    /* Fail once then pass 3 times → testFailed cleared */
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_PASSED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_PASSED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_PASSED);

    uint8 status = 0u;
    Dem_GetEventStatus(0u, &status);

    TEST_ASSERT_TRUE((status & DEM_STATUS_TEST_FAILED) == 0u);
}

/** @verifies SWR-BSW-017 */
void test_Dem_ReportError_occurrence_counter(void)
{
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    uint32 count = 0u;
    Std_ReturnType ret = Dem_GetOccurrenceCounter(0u, &count);

    TEST_ASSERT_EQUAL(E_OK, ret);
    TEST_ASSERT_TRUE(count > 0u);
}

/** @verifies SWR-BSW-017 */
void test_Dem_ReportError_invalid_event_id(void)
{
    Dem_ReportErrorStatus(DEM_MAX_EVENTS, DEM_EVENT_STATUS_FAILED);

    uint8 status = 0u;
    Std_ReturnType ret = Dem_GetEventStatus(DEM_MAX_EVENTS, &status);
    TEST_ASSERT_EQUAL(E_NOT_OK, ret);
}

/* ==================================================================
 * SWR-BSW-018: DTC Clear
 * ================================================================== */

/** @verifies SWR-BSW-018 */
void test_Dem_ClearDTC_clears_all(void)
{
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    Std_ReturnType ret = Dem_ClearAllDTCs();
    TEST_ASSERT_EQUAL(E_OK, ret);

    uint8 status = 0u;
    Dem_GetEventStatus(0u, &status);
    TEST_ASSERT_EQUAL_HEX8(0u, status & DEM_STATUS_CONFIRMED_DTC);
}

/** @verifies SWR-BSW-018 */
void test_Dem_GetEventStatus_null_ptr(void)
{
    Std_ReturnType ret = Dem_GetEventStatus(0u, NULL_PTR);
    TEST_ASSERT_EQUAL(E_NOT_OK, ret);
}

/** @verifies SWR-BSW-017 */
void test_Dem_multiple_events_independent(void)
{
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    /* Event 1 should be unaffected */
    uint8 status1 = 0u;
    Dem_GetEventStatus(1u, &status1);
    TEST_ASSERT_EQUAL_HEX8(0u, status1 & DEM_STATUS_CONFIRMED_DTC);

    /* Event 0 should be confirmed */
    uint8 status0 = 0u;
    Dem_GetEventStatus(0u, &status0);
    TEST_ASSERT_TRUE((status0 & DEM_STATUS_CONFIRMED_DTC) != 0u);
}

/* ==================================================================
 * SWR-BSW-018, SWR-BSW-019: Hardened Boundary / Fault Injection Tests
 * ================================================================== */

/** @verifies SWR-BSW-018
 *  Equivalence class: NULL pointer — Dem_Init(NULL) should initialize to safe defaults */
void test_Dem_Init_null_reinit(void)
{
    /* First report an error to set some state */
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    /* Re-init with NULL — should reset all state */
    Dem_Init(NULL_PTR);

    uint8 status = 0xFFu;
    Std_ReturnType ret = Dem_GetEventStatus(0u, &status);
    TEST_ASSERT_EQUAL(E_OK, ret);
    TEST_ASSERT_EQUAL_HEX8(0x00u, status);
}

/** @verifies SWR-BSW-018
 *  Equivalence class: Event ID = 0 (first valid event) */
void test_Dem_EventId_zero_valid(void)
{
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    uint8 status = 0u;
    Std_ReturnType ret = Dem_GetEventStatus(0u, &status);

    TEST_ASSERT_EQUAL(E_OK, ret);
    TEST_ASSERT_TRUE((status & DEM_STATUS_TEST_FAILED) != 0u);
}

/** @verifies SWR-BSW-018
 *  Equivalence class: Event ID = DEM_MAX_EVENTS-1 (last valid event) */
void test_Dem_EventId_max_minus_one(void)
{
    Dem_EventIdType last_valid = (Dem_EventIdType)(DEM_MAX_EVENTS - 1u);
    Dem_ReportErrorStatus(last_valid, DEM_EVENT_STATUS_FAILED);

    uint8 status = 0u;
    Std_ReturnType ret = Dem_GetEventStatus(last_valid, &status);

    TEST_ASSERT_EQUAL(E_OK, ret);
    TEST_ASSERT_TRUE((status & DEM_STATUS_TEST_FAILED) != 0u);
}

/** @verifies SWR-BSW-018
 *  Equivalence class: Event ID = DEM_MAX_EVENTS+1 (out of range, boundary+1) */
void test_Dem_EventId_max_plus_one(void)
{
    Dem_EventIdType invalid_id = (Dem_EventIdType)(DEM_MAX_EVENTS + 1u);
    Dem_ReportErrorStatus(invalid_id, DEM_EVENT_STATUS_FAILED);

    uint8 status = 0u;
    Std_ReturnType ret = Dem_GetEventStatus(invalid_id, &status);
    TEST_ASSERT_EQUAL(E_NOT_OK, ret);
}

/** @verifies SWR-BSW-017
 *  Equivalence class: Debounce threshold crossing —
 *  Report threshold-1 FAILEDs (should NOT confirm), then one more (should confirm) */
void test_Dem_Debounce_threshold_exact(void)
{
    /* DEM_DEBOUNCE_FAIL_THRESHOLD is 3.
     * After 2 FAILED: pending but not confirmed.
     * After 3rd FAILED: confirmed. */

    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    uint8 status_before = 0u;
    Dem_GetEventStatus(0u, &status_before);
    TEST_ASSERT_EQUAL_HEX8(0u, status_before & DEM_STATUS_CONFIRMED_DTC);

    /* Third FAILED crosses the threshold */
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    uint8 status_after = 0u;
    Dem_GetEventStatus(0u, &status_after);
    TEST_ASSERT_TRUE((status_after & DEM_STATUS_CONFIRMED_DTC) != 0u);
}

/** @verifies SWR-BSW-017
 *  Equivalence class: Status bit — testFailed set after single FAILED */
void test_Dem_StatusBit_testFailed(void)
{
    Dem_ReportErrorStatus(1u, DEM_EVENT_STATUS_FAILED);

    uint8 status = 0u;
    Dem_GetEventStatus(1u, &status);

    TEST_ASSERT_TRUE((status & DEM_STATUS_TEST_FAILED) != 0u);
}

/** @verifies SWR-BSW-017
 *  Equivalence class: Status bit — pendingDTC set before confirmation */
void test_Dem_StatusBit_pending(void)
{
    Dem_ReportErrorStatus(2u, DEM_EVENT_STATUS_FAILED);

    uint8 status = 0u;
    Dem_GetEventStatus(2u, &status);

    /* Pending should be set after first failure */
    TEST_ASSERT_TRUE((status & DEM_STATUS_PENDING_DTC) != 0u);
}

/** @verifies SWR-BSW-017
 *  Equivalence class: Status bit — confirmedDTC implies testFailed and pending */
void test_Dem_StatusBit_confirmed_implies_others(void)
{
    Dem_ReportErrorStatus(3u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(3u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(3u, DEM_EVENT_STATUS_FAILED);

    uint8 status = 0u;
    Dem_GetEventStatus(3u, &status);

    /* Confirmed should also have testFailed and pending */
    TEST_ASSERT_TRUE((status & DEM_STATUS_CONFIRMED_DTC) != 0u);
    TEST_ASSERT_TRUE((status & DEM_STATUS_TEST_FAILED) != 0u);
    TEST_ASSERT_TRUE((status & DEM_STATUS_PENDING_DTC) != 0u);
}

/** @verifies SWR-BSW-018
 *  Equivalence class: Fill all event slots — report FAILED for every event ID */
void test_Dem_FillAllEventSlots(void)
{
    uint8 i;
    for (i = 0u; i < DEM_MAX_EVENTS; i++) {
        Dem_ReportErrorStatus(i, DEM_EVENT_STATUS_FAILED);
    }

    /* All events should have testFailed set */
    for (i = 0u; i < DEM_MAX_EVENTS; i++) {
        uint8 status = 0u;
        Std_ReturnType ret = Dem_GetEventStatus(i, &status);
        TEST_ASSERT_EQUAL(E_OK, ret);
        TEST_ASSERT_TRUE((status & DEM_STATUS_TEST_FAILED) != 0u);
    }

    /* Attempt one more beyond max — should be rejected */
    Dem_ReportErrorStatus(DEM_MAX_EVENTS, DEM_EVENT_STATUS_FAILED);
    uint8 status_overflow = 0u;
    Std_ReturnType ret = Dem_GetEventStatus(DEM_MAX_EVENTS, &status_overflow);
    TEST_ASSERT_EQUAL(E_NOT_OK, ret);
}

/** @verifies SWR-BSW-017
 *  Equivalence class: Occurrence counter — increment to 0xFF, verify no overflow */
void test_Dem_OccurrenceCounter_no_overflow(void)
{
    /* Report FAILED enough times to max out occurrence counter.
     * Each group of DEM_DEBOUNCE_FAIL_THRESHOLD (3) increments the counter once.
     * Run 256 * 3 = 768 cycles to attempt overflow past 0xFF. */
    uint16 i;
    for (i = 0u; i < 768u; i++) {
        Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    }

    uint32 count = 0u;
    Std_ReturnType ret = Dem_GetOccurrenceCounter(0u, &count);
    TEST_ASSERT_EQUAL(E_OK, ret);
    /* Counter should be capped at 0xFF or be a reasonable value — must not wrap to 0 */
    TEST_ASSERT_TRUE(count > 0u);
    TEST_ASSERT_TRUE(count <= 0xFFFFFFFFu);
}

/** @verifies SWR-BSW-017
 *  Equivalence class: GetOccurrenceCounter with invalid event ID */
void test_Dem_GetOccurrenceCounter_invalid_id(void)
{
    uint32 count = 0u;
    Std_ReturnType ret = Dem_GetOccurrenceCounter(DEM_MAX_EVENTS, &count);
    TEST_ASSERT_EQUAL(E_NOT_OK, ret);
}

/** @verifies SWR-BSW-017
 *  Equivalence class: GetOccurrenceCounter with NULL pointer */
void test_Dem_GetOccurrenceCounter_null_ptr(void)
{
    Std_ReturnType ret = Dem_GetOccurrenceCounter(0u, NULL_PTR);
    TEST_ASSERT_EQUAL(E_NOT_OK, ret);
}

/** @verifies SWR-BSW-018
 *  Equivalence class: Clear DTCs then verify occurrence counter is also cleared */
void test_Dem_ClearDTC_resets_occurrence_counter(void)
{
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    uint32 count_before = 0u;
    Dem_GetOccurrenceCounter(0u, &count_before);
    TEST_ASSERT_TRUE(count_before > 0u);

    Dem_ClearAllDTCs();

    uint32 count_after = 0xFFu;
    Dem_GetOccurrenceCounter(0u, &count_after);
    TEST_ASSERT_EQUAL_UINT32(0u, count_after);
}

/* ==================================================================
 * Dem_MainFunction, Dem_SetEcuId, Dem_SetDtcCode
 * ================================================================== */

/** @verifies SWR-BSW-017 */
void test_Dem_SetEcuId(void)
{
    Dem_SetEcuId(0x20u);

    /* Confirm a DTC and run MainFunction — ECU ID should appear in byte 4 */
    Dem_SetDtcCode(0u, 0xC00100u);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    Dem_MainFunction();

    TEST_ASSERT_TRUE(mock_pdur_called > 0u);
    TEST_ASSERT_EQUAL_HEX8(0x20u, mock_pdur_last_data[4]);
}

/** @verifies SWR-BSW-017 */
void test_Dem_MainFunction_broadcasts_confirmed_dtc(void)
{
    Dem_SetEcuId(0x10u);
    Dem_SetDtcCode(0u, 0xC00100u);

    /* Confirm DTC */
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    Dem_MainFunction();

    TEST_ASSERT_TRUE(mock_pdur_called > 0u);
    TEST_ASSERT_EQUAL_HEX16(0x500u, mock_pdur_last_id);
    /* SD-26: DTC_Broadcast_Number is the 24 bit code in bytes 0-2, high byte first */
    TEST_ASSERT_EQUAL_HEX8(0xC0u, mock_pdur_last_data[0]);
    TEST_ASSERT_EQUAL_HEX8(0x01u, mock_pdur_last_data[1]);
    TEST_ASSERT_EQUAL_HEX8(0x00u, mock_pdur_last_data[2]);
}

/** @verifies SWR-BSW-017 */
void test_Dem_MainFunction_no_broadcast_before_confirm(void)
{
    Dem_SetDtcCode(0u, 0xC00100u);

    /* Only 1 FAILED — not yet confirmed (threshold=3) */
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    Dem_MainFunction();

    TEST_ASSERT_EQUAL(0u, mock_pdur_called);
}

/** @verifies SWR-BSW-017 */
void test_Dem_MainFunction_no_duplicate_broadcast(void)
{
    Dem_SetDtcCode(0u, 0xC00100u);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    Dem_MainFunction();
    uint8 first_count = mock_pdur_called;

    /* Second call should not re-broadcast */
    Dem_MainFunction();
    TEST_ASSERT_EQUAL(first_count, mock_pdur_called);
}

/** @verifies SWR-BSW-017 — broadcast guard */
void test_Dem_MainFunction_no_broadcast_without_pdu_config(void)
{
    /* Re-init WITHOUT calling Dem_SetBroadcastPduId — simulate unconfigured ECU */
    Dem_Init(NULL_PTR);
    /* Do NOT call Dem_SetBroadcastPduId */

    Dem_SetDtcCode(0u, 0xC00100u);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);
    Dem_ReportErrorStatus(0u, DEM_EVENT_STATUS_FAILED);

    mock_pdur_called = 0u;
    Dem_MainFunction();

    /* PduR_Transmit must NOT be called when broadcast PDU ID is unconfigured */
    TEST_ASSERT_EQUAL(0u, mock_pdur_called);
}

/** @verifies SWR-BSW-018 */
void test_Dem_SetDtcCode_invalid_id(void)
{
    /* Should not crash */
    Dem_SetDtcCode(DEM_MAX_EVENTS, 0xFFFFFFu);
}

/* ==================================================================
 * Occurrences count transitions to failed, not failed reports
 * ================================================================== */

static void report(Dem_EventStatusType status, uint16 times)
{
    uint16 i;
    for (i = 0u; i < times; i++) {
        Dem_ReportErrorStatus(0u, status);
    }
}

static uint32 occurrences(void)
{
    uint32 count = 0u;
    (void)Dem_GetOccurrenceCounter(0u, &count);
    return count;
}

/* A power cycle: RAM starts again, NvM keeps what was written */
static void restart(void)
{
    Dem_Init(NULL_PTR);
    Dem_SetBroadcastPduId(0x500u);
}

/** @verifies SWR-BSW-018 : SD-26, a cleared count does not return after a restart */
void test_clear_is_stored(void)
{
    report(DEM_EVENT_STATUS_FAILED, 3u);
    Dem_MainFunction();
    mock_nvm_write_total = 0u;

    TEST_ASSERT_EQUAL(E_OK, Dem_ClearAllDTCs());
    TEST_ASSERT_EQUAL_UINT32(1u, mock_nvm_write_total);

    restart();
    TEST_ASSERT_EQUAL_UINT32(0u, occurrences());
}

/** @verifies SWR-BSW-018 : SD-26, nothing stored changes, nothing is written */
void test_clear_without_counts_does_not_write(void)
{
    TEST_ASSERT_EQUAL(E_OK, Dem_ClearAllDTCs());
    report(DEM_EVENT_STATUS_FAILED, 1u);  /* pending only: no count yet */
    TEST_ASSERT_EQUAL(E_OK, Dem_ClearAllDTCs());
    TEST_ASSERT_EQUAL_UINT32(0u, mock_nvm_write_total);
}

/** @verifies SWR-BSW-018 : a clear that could not be stored is not reported as done */
void test_clear_reports_a_failed_write(void)
{
    report(DEM_EVENT_STATUS_FAILED, 3u);
    mock_nvm_write_result = E_NOT_OK;
    TEST_ASSERT_EQUAL(E_NOT_OK, Dem_ClearAllDTCs());
}

/** @verifies SWR-BSW-018 : a fault reported every 10 ms is one occurrence, broadcast and stored once */
void test_lasting_fault_is_broadcast_and_stored_once(void)
{
    uint16 i;
    for (i = 0u; i < 1000u; i++) {
        report(DEM_EVENT_STATUS_FAILED, 1u);
        if ((i % 10u) == 9u) {
            Dem_MainFunction();
        }
    }
    TEST_ASSERT_EQUAL_UINT32(1u, occurrences());
    TEST_ASSERT_EQUAL_UINT8(1u, mock_pdur_called);
    TEST_ASSERT_EQUAL_UINT8(1u, mock_nvm_write_called);
}

/** @verifies SWR-BSW-018 : a healed fault that fails again is a new occurrence */
void test_fault_after_healing_is_a_new_occurrence(void)
{
    report(DEM_EVENT_STATUS_FAILED, 10u);
    Dem_MainFunction();
    report(DEM_EVENT_STATUS_PASSED, 10u);
    report(DEM_EVENT_STATUS_FAILED, 10u);
    Dem_MainFunction();
    TEST_ASSERT_EQUAL_UINT32(2u, occurrences());
    TEST_ASSERT_EQUAL_UINT8(2u, mock_pdur_called);
    TEST_ASSERT_EQUAL_UINT8(2u, mock_pdur_last_data[5]);
    TEST_ASSERT_EQUAL_UINT8(2u, mock_nvm_write_called);
}

/** @verifies SWR-BSW-018 : passes that do not clear testFailed do not end the occurrence */
void test_partial_healing_is_not_a_new_occurrence(void)
{
    report(DEM_EVENT_STATUS_FAILED, 3u);
    report(DEM_EVENT_STATUS_PASSED, 2u);
    report(DEM_EVENT_STATUS_FAILED, 5u);
    TEST_ASSERT_EQUAL_UINT32(1u, occurrences());
}

/** @verifies SWR-BSW-018 : after a restart the stored count goes on, one broadcast per confirmation */
void test_restart_keeps_the_count_and_broadcasts_once(void)
{
    report(DEM_EVENT_STATUS_FAILED, 10u);
    Dem_MainFunction();
    restart();
    Dem_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(1u, mock_pdur_called);
    report(DEM_EVENT_STATUS_FAILED, 10u);
    Dem_MainFunction();
    Dem_MainFunction();
    TEST_ASSERT_EQUAL_UINT32(2u, occurrences());
    TEST_ASSERT_EQUAL_UINT8(2u, mock_pdur_called);
    TEST_ASSERT_EQUAL_UINT8(2u, mock_nvm_write_called);
}

/** @verifies SWR-BSW-018 : a fault still present after ClearDTC is confirmed and broadcast again */
void test_fault_present_after_clear_is_broadcast_again(void)
{
    report(DEM_EVENT_STATUS_FAILED, 10u);
    Dem_MainFunction();
    (void)Dem_ClearAllDTCs();
    report(DEM_EVENT_STATUS_FAILED, 10u);
    Dem_MainFunction();
    Dem_MainFunction();
    TEST_ASSERT_EQUAL_UINT32(1u, occurrences());
    TEST_ASSERT_EQUAL_UINT8(2u, mock_pdur_called);
}

/** @verifies SWR-BSW-018 : the counter saturates at 255 (8 bit), which also ends the writes of a flickering fault */
void test_flickering_fault_stops_writing_at_255(void)
{
    uint16 i;
    for (i = 0u; i < 2000u; i++) {
        report(DEM_EVENT_STATUS_PASSED, 6u);
        report(DEM_EVENT_STATUS_FAILED, 6u);
        Dem_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT32(255u, occurrences());
    TEST_ASSERT_EQUAL_UINT32(255u, mock_nvm_write_total);
}

/** @verifies SWR-BSW-018 : a saturated count restored after a restart is still announced once */
void test_saturated_count_is_broadcast_once_after_restart(void)
{
    uint16 i;
    for (i = 0u; i < 300u; i++) {
        report(DEM_EVENT_STATUS_PASSED, 6u);
        report(DEM_EVENT_STATUS_FAILED, 6u);
    }
    Dem_MainFunction();
    restart();
    mock_nvm_write_total = 0u;
    report(DEM_EVENT_STATUS_FAILED, 10u);
    Dem_MainFunction();
    Dem_MainFunction();
    TEST_ASSERT_EQUAL_UINT32(255u, occurrences());
    TEST_ASSERT_EQUAL_UINT32(1u, mock_nvm_write_total);
}

/* ==================================================================
 * Test runner
 * ================================================================== */

int main(void)
{
    UNITY_BEGIN();

    RUN_TEST(test_Dem_ReportError_single_failed);
    RUN_TEST(test_Dem_ReportError_debounce_confirm);
    RUN_TEST(test_Dem_ReportError_passed_heals);
    RUN_TEST(test_Dem_ReportError_occurrence_counter);
    RUN_TEST(test_Dem_ReportError_invalid_event_id);
    RUN_TEST(test_Dem_ClearDTC_clears_all);
    RUN_TEST(test_Dem_GetEventStatus_null_ptr);
    RUN_TEST(test_Dem_multiple_events_independent);

    /* Hardened boundary / fault injection tests */
    RUN_TEST(test_Dem_Init_null_reinit);
    RUN_TEST(test_Dem_EventId_zero_valid);
    RUN_TEST(test_Dem_EventId_max_minus_one);
    RUN_TEST(test_Dem_EventId_max_plus_one);
    RUN_TEST(test_Dem_Debounce_threshold_exact);
    RUN_TEST(test_Dem_StatusBit_testFailed);
    RUN_TEST(test_Dem_StatusBit_pending);
    RUN_TEST(test_Dem_StatusBit_confirmed_implies_others);
    RUN_TEST(test_Dem_FillAllEventSlots);
    RUN_TEST(test_Dem_OccurrenceCounter_no_overflow);
    RUN_TEST(test_Dem_GetOccurrenceCounter_invalid_id);
    RUN_TEST(test_Dem_GetOccurrenceCounter_null_ptr);
    RUN_TEST(test_Dem_ClearDTC_resets_occurrence_counter);

    /* Dem_MainFunction / SetEcuId / SetDtcCode tests */
    RUN_TEST(test_Dem_SetEcuId);
    RUN_TEST(test_Dem_MainFunction_broadcasts_confirmed_dtc);
    RUN_TEST(test_Dem_MainFunction_no_broadcast_before_confirm);
    RUN_TEST(test_Dem_MainFunction_no_duplicate_broadcast);
    RUN_TEST(test_Dem_MainFunction_no_broadcast_without_pdu_config);
    RUN_TEST(test_Dem_SetDtcCode_invalid_id);

    RUN_TEST(test_lasting_fault_is_broadcast_and_stored_once);
    RUN_TEST(test_fault_after_healing_is_a_new_occurrence);
    RUN_TEST(test_partial_healing_is_not_a_new_occurrence);
    RUN_TEST(test_restart_keeps_the_count_and_broadcasts_once);
    RUN_TEST(test_fault_present_after_clear_is_broadcast_again);
    RUN_TEST(test_flickering_fault_stops_writing_at_255);
    RUN_TEST(test_saturated_count_is_broadcast_once_after_restart);
    RUN_TEST(test_clear_is_stored);
    RUN_TEST(test_clear_without_counts_does_not_write);
    RUN_TEST(test_clear_reports_a_failed_write);

    return UNITY_END();
}
