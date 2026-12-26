/**
 * @file    test_Swc_FzcCanMonitor_hil_asilc.c
 * @brief   The CAN-loss latch of the HIL build also holds until a power cycle
 * @date    2026-12-25
 *
 * @verifies SWR-FZC-024
 */
#define PLATFORM_HIL
#include "unity.h"

/* ==================================================================
 * Local type definitions (avoid BSW header mock conflicts)
 * ================================================================== */

typedef unsigned char   uint8;
typedef unsigned short  uint16;
typedef unsigned int   uint32;
typedef signed short    sint16;
typedef uint8           Std_ReturnType;

#define E_OK        0u
#define E_NOT_OK    1u
#define TRUE        1u
#define FALSE       0u
#define NULL_PTR    ((void*)0)

/* Prevent BSW headers from redefining types */
#define PLATFORM_TYPES_H
#define STD_TYPES_H
#define SWC_FZC_CAN_MONITOR_H
#define FZC_CFG_H
#define RTE_H
#define CAN_H
#define DEM_H

/* ==================================================================
 * FZC Config Constants
 * ================================================================== */

#define FZC_SIG_STEER_CMD          16u
#define FZC_SIG_CAN_LOSS           60u
#define FZC_SIG_BRAKE_CMD          19u
#define FZC_SIG_BUZZER_PATTERN     28u
#define FZC_SIG_COUNT              36u

#define FZC_BUZZER_CONTINUOUS       4u
#define FZC_DTC_CAN_BUS_OFF        12u

#define FZC_CAN_OK                  0u
#define FZC_CAN_BUS_OFF             1u
#define FZC_CAN_SILENCE             2u
#define FZC_CAN_ERROR_WARNING       3u
#define FZC_CAN_SILENCE_CYCLES     20u
#define FZC_CAN_ERR_WARN_CYCLES    50u

/* Can controller state (mirrors Can_StateType from Can.h) */
typedef enum {
    CAN_CS_UNINIT  = 0u,
    CAN_CS_STOPPED = 1u,
    CAN_CS_STARTED = 2u,
    CAN_CS_SLEEP   = 3u
} Can_StateType;

/* CanIf controller modes (legacy aliases used in test setup helpers) */
#define CANIF_CS_STARTED            CAN_CS_STARTED
#define CANIF_CS_STOPPED            CAN_CS_STOPPED
#define CANIF_CS_ERROR_WARNING      2u

/* DEM event status */
#define DEM_EVENT_STATUS_PASSED     0u
#define DEM_EVENT_STATUS_FAILED     1u

/* ==================================================================
 * Swc_FzcCanMonitor API declarations
 * ================================================================== */

extern void  Swc_FzcCanMonitor_Init(void);
extern void  Swc_FzcCanMonitor_Check(void);
extern uint8 Swc_FzcCanMonitor_GetStatus(void);
extern void  Swc_FzcCanMonitor_NotifyRx(void);

/* ==================================================================
 * Mock: Can_GetControllerMode
 * ================================================================== */

static Can_StateType  mock_canif_mode;

Can_StateType Can_GetControllerMode(uint8 Controller)
{
    (void)Controller;
    return mock_canif_mode;
}

/* ==================================================================
 * Mock: Can_GetErrorCounters
 * ================================================================== */

static uint8 mock_can_tec;
static uint8 mock_can_rec;

Std_ReturnType Can_GetErrorCounters(uint8 Controller, uint8* tec, uint8* rec)
{
    (void)Controller;
    if ((tec == NULL_PTR) || (rec == NULL_PTR)) {
        return E_NOT_OK;
    }
    *tec = mock_can_tec;
    *rec = mock_can_rec;
    return E_OK;
}

/* ==================================================================
 * Mock: Rte_Write
 * ================================================================== */

#define MOCK_RTE_MAX_SIGNALS  64u

static uint32  mock_rte_signals[MOCK_RTE_MAX_SIGNALS];
static uint8   mock_rte_write_count;

Std_ReturnType Rte_Write(uint16 SignalId, uint32 Data)
{
    mock_rte_write_count++;
    if (SignalId < MOCK_RTE_MAX_SIGNALS) {
        mock_rte_signals[SignalId] = Data;
        return E_OK;
    }
    return E_NOT_OK;
}

/* ==================================================================
 * Mock: Dem_ReportErrorStatus
 * ================================================================== */

static uint8 mock_dem_last_event_id;
static uint8 mock_dem_last_status;
static uint8 mock_dem_call_count;

void Dem_ReportErrorStatus(uint8 EventId, uint8 EventStatus)
{
    mock_dem_call_count++;
    mock_dem_last_event_id = EventId;
    mock_dem_last_status   = EventStatus;
}

/* ==================================================================
 * Include SWC under test (source inclusion for test build)
 * ================================================================== */

#include "../src/Swc_FzcCanMonitor.c"

/* ==================================================================
 * Test Configuration
 * ================================================================== */

void setUp(void)
{
    uint8 i;

    mock_canif_mode        = CAN_CS_STARTED;
    mock_can_tec           = 0u;
    mock_can_rec           = 0u;
    mock_rte_write_count   = 0u;
    mock_dem_call_count    = 0u;
    mock_dem_last_event_id = 0xFFu;
    mock_dem_last_status   = 0xFFu;

    for (i = 0u; i < MOCK_RTE_MAX_SIGNALS; i++) {
        mock_rte_signals[i] = 0u;
    }

    Swc_FzcCanMonitor_Init();
}

void tearDown(void) { }

/** @verifies SWR-FZC-024 -- controller back and clean counters do not release the latch */
void test_Hil_latch_holds_after_the_controller_is_back(void)
{
    Swc_FzcCanMonitor_NotifyRx();
    mock_canif_mode = CAN_CS_STOPPED;
    Swc_FzcCanMonitor_Check();
    mock_canif_mode = CAN_CS_STARTED;
    Swc_FzcCanMonitor_NotifyRx();
    Swc_FzcCanMonitor_Check();

    TEST_ASSERT_EQUAL_UINT8(FZC_CAN_BUS_OFF, Swc_FzcCanMonitor_GetStatus());
    TEST_ASSERT_EQUAL_UINT32(1u, mock_rte_signals[FZC_SIG_CAN_LOSS]);
}

/** @verifies SWR-FZC-024 -- SD-16: HIL builds keep 10 s */
void test_Hil_start_up_time_10s(void)
{
    uint16 i;
    for (i = 0u; i < 1000u + FZC_CAN_SILENCE_CYCLES - 1u; i++) {
        Swc_FzcCanMonitor_Check();
    }
    TEST_ASSERT_EQUAL_UINT8(FZC_CAN_OK, Swc_FzcCanMonitor_GetStatus());
    Swc_FzcCanMonitor_Check();
    TEST_ASSERT_EQUAL_UINT8(FZC_CAN_SILENCE, Swc_FzcCanMonitor_GetStatus());
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Hil_latch_holds_after_the_controller_is_back);
    RUN_TEST(test_Hil_start_up_time_10s);
    return UNITY_END();
}
