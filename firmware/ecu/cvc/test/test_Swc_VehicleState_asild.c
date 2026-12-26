/**
 * @file    test_Swc_VehicleState.c
 * @brief   Unit tests for Vehicle State Machine SWC
 * @date    2026-02-21
 *
 * @verifies SSR-CVC-010, SSR-CVC-011, SSR-CVC-012, SSR-CVC-013, SSR-CVC-018, SSR-CVC-020, SSR-CVC-021, SSR-CVC-022, SSR-CVC-023, SSR-CVC-024, SSR-CVC-025, SSR-CVC-026, SSR-CVC-027, SSR-CVC-028, SWR-CVC-009, SWR-CVC-010, SWR-CVC-011, SWR-CVC-012, SWR-CVC-013
 *
 * Tests state machine transitions (INIT -> RUN -> DEGRADED -> LIMP ->
 * SAFE_STOP -> SHUTDOWN), fault signal monitoring, BswM mode requests,
 * DTC reporting for motor/brake/steering faults, and defensive checks.
 */
#include "unity.h"

/* ==================================================================
 * Local type definitions (mirror AUTOSAR / Platform_Types)
 * ================================================================== */

typedef unsigned char  uint8;
typedef unsigned short uint16;
typedef unsigned int  uint32;
typedef uint8 Std_ReturnType;

#define E_OK        0u
#define E_NOT_OK    1u
#define TRUE        1u
#define FALSE       0u
#define NULL_PTR    ((void*)0)

/* ==================================================================
 * Signal IDs (from Cvc_Cfg.h)
 * ================================================================== */

#define CVC_SIG_PEDAL_FAULT       19u
#define CVC_SIG_VEHICLE_STATE     20u
#define CVC_SIG_TORQUE_REQUEST    21u
#define CVC_SIG_ESTOP_ACTIVE      22u
#define CVC_SIG_FZC_COMM_STATUS   23u
#define CVC_SIG_RZC_COMM_STATUS   24u
#define CVC_SIG_MOTOR_CUTOFF      28u
#define CVC_SIG_STEERING_FAULT    29u
#define CVC_SIG_BRAKE_FAULT       30u
#define CVC_SIG_SC_RELAY_KILL     31u
#define CVC_SIG_BATTERY_STATUS    32u
#define CVC_SIG_MOTOR_FAULT_RZC   33u
#define CVC_SIG_MOTOR_TEMPERATURE_DERATING_PERCENT  34u
#define CVC_COM_RX_MOTOR_TEMPERATURE  13u   /* CAN 0x302 */
#define CVC_SIG_LIDAR_DISTANCE_SENSOR_STATUS  35u
#define CVC_COM_RX_LIDAR_DISTANCE     10u   /* CAN 0x220 */
#define CVC_LIDAR_STATUS_DEGRADE      2u
#define CVC_SIG_PEDAL_POSITION    18u
#define CVC_SIG_MOTOR_SPEED       25u
/* Heartbeat OperatingMode mirror written each cycle (from Cvc_Cfg.h) */
#define CVC_SIG_CVC_HEARTBEAT_OPERATING_MODE   56u

/* ==================================================================
 * Vehicle State / Event / Comm definitions (from Cvc_Cfg.h)
 * ================================================================== */

#define CVC_STATE_INIT          0u
#define CVC_STATE_RUN           1u
#define CVC_STATE_DEGRADED      2u
#define CVC_STATE_LIMP          3u
#define CVC_STATE_SAFE_STOP     4u
#define CVC_STATE_SHUTDOWN      5u
#define CVC_STATE_COUNT         6u
#define CVC_STATE_INVALID       0xFFu

#define CVC_EVT_SELF_TEST_PASS      0u
#define CVC_EVT_SELF_TEST_FAIL      1u
#define CVC_EVT_PEDAL_FAULT_SINGLE  2u
#define CVC_EVT_PEDAL_FAULT_DUAL    3u
#define CVC_EVT_CAN_TIMEOUT_SINGLE  4u
#define CVC_EVT_CAN_TIMEOUT_DUAL    5u
#define CVC_EVT_ESTOP               6u
#define CVC_EVT_SC_KILL             7u
#define CVC_EVT_FAULT_CLEARED       8u
#define CVC_EVT_CAN_RESTORED        9u
#define CVC_EVT_VEHICLE_STOPPED    10u
#define CVC_EVT_MOTOR_CUTOFF       11u
#define CVC_EVT_BRAKE_FAULT        12u
#define CVC_EVT_STEERING_FAULT     13u
#define CVC_EVT_BATTERY_WARN      14u
#define CVC_EVT_BATTERY_CRIT      15u
#define CVC_EVT_CREEP_FAULT       16u
#define CVC_EVT_THERMAL_WARN      17u
#define CVC_EVT_THERMAL_LIMP      18u
#define CVC_EVT_THERMAL_STOP      19u
#define CVC_EVT_LIDAR_FAULT       20u
#define CVC_EVT_DRIVE_LOST        21u
#define CVC_EVT_INPUT_DEGRADED    22u
#define CVC_EVT_INPUT_FAULT       23u
#define CVC_EVT_COUNT             24u

/* SDP-03: inputs of the drive-lost check, the relay guard and the zone fault bits */
#define CVC_SIG_MOTOR_CURRENT_MOTOR_ENABLE  36u
#define CVC_SIG_DRIVER_INPUT_STEER_INPUT_STATUS  37u
#define CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS  38u
#define DRIVERINPUT_OK            0u
#define DRIVERINPUT_UNCONFIRMED   1u
#define DRIVERINPUT_ONE_CHANNEL   2u
#define DRIVERINPUT_FAULT         3u
#define CVC_COM_RX_FZC_HEARTBEAT      0u
#define CVC_COM_RX_SC_STATUS          2u
#define CVC_COM_RX_MOTOR_CURRENT     12u
#define CVC_COM_SIG_FZC_HEARTBEAT_FAULT_STATUS          64u
#define CVC_COM_SIG_STEERING_STATUS_STEER_FAULT_STATUS  98u
#define CVC_DTC_DRIVE_LOST           28u
#define CVC_FZC_HB_FAULT_STEER     0x01u
#define CVC_FZC_HB_FAULT_BRAKE     0x02u

#define CVC_COMM_OK                 0u
#define CVC_COMM_TIMEOUT            1u

/* INIT hold time — must match Cvc_Cfg.h */
#define CVC_INIT_HOLD_CYCLES      500u

/* Post-INIT grace period — platform-equivalent (0 on bare metal) */
#ifndef CVC_POST_INIT_GRACE_CYCLES
  #define CVC_POST_INIT_GRACE_CYCLES  300u
#endif

/* Phase 1: SAFE_STOP fault latching */
#define CVC_SAFE_STOP_RECOVERY_CYCLES   200u
#define CVC_FAULT_UNLATCH_CYCLES        300u
#define CVC_LATCH_IDX_ESTOP             0u
#define CVC_LATCH_IDX_SC_KILL           1u
#define CVC_LATCH_IDX_MOTOR_CUTOFF      2u
#define CVC_LATCH_IDX_BRAKE             3u
#define CVC_LATCH_IDX_STEERING          4u
#define CVC_LATCH_IDX_PEDAL_DUAL        5u
#define CVC_LATCH_IDX_CAN_DUAL          6u
#define CVC_LATCH_IDX_BATTERY_CRIT      7u
#define CVC_LATCH_IDX_CREEP             8u
#define CVC_LATCH_IDX_THERMAL           9u
#define CVC_LATCH_IDX_DRIVE_LOST       10u
#define CVC_LATCH_COUNT                11u

/* ECU IDs (from Cvc_Cfg.h) */
#define CVC_ECU_ID_CVC              0x01u

/* Pedal fault values */
#define CVC_PEDAL_NO_FAULT          0u
#define CVC_PEDAL_PLAUSIBILITY      1u
#define CVC_PEDAL_STUCK             2u

/* DTC Event IDs */
#define CVC_DTC_MOTOR_CUTOFF_RX     9u
#define CVC_DTC_BRAKE_FAULT_RX     10u
#define CVC_DTC_STEERING_FAULT_RX  11u
#define CVC_DTC_BATT_UNDERVOLT    13u
#define CVC_DTC_MOTOR_OVERCURRENT  7u
#define CVC_DTC_CREEP_FAULT       18u

/* Com Signal IDs used by Swc_VehicleState.c (mirrors Cvc_Cfg.h) */
#define CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS  106u
#define CVC_COM_SIG_BRAKE_FAULT_FAULT_TYPE           111u
#define CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE    117u
#define CVC_COM_SIG_MOTOR_STATUS_MOTOR_FAULT_STATUS  133u

/* Com RX PDU IDs / quality codes (mirrors Cvc_Cfg.h / Com.h) */
#define CVC_COM_RX_MOTOR_STATUS   11u   /* CAN 0x300 */

typedef uint16 PduIdType;

typedef enum {
    COM_SIGNAL_QUALITY_FRESH     = 0u,  /**< Last frame valid and unpacked    */
    COM_SIGNAL_QUALITY_E2E_FAIL  = 1u,  /**< Last frame discarded (CRC/DataID) */
    COM_SIGNAL_QUALITY_TIMED_OUT = 2u   /**< No frame within timeout window   */
} Com_SignalQualityType;

/* Creep guard constants — must match Cvc_Cfg.h */
#define CVC_CREEP_SPEED_THRESH     50u
#define CVC_CREEP_TORQUE_THRESH    50u
#define CVC_CREEP_DEBOUNCE_TICKS 20u   /* Use target value — tests are platform-neutral */

/* DEM event status */
#define DEM_EVENT_STATUS_FAILED     1u

/* BswM mode values */
#define BSWM_STARTUP    0u
#define BSWM_RUN        1u
#define BSWM_DEGRADED   2u
#define BSWM_SAFE_STOP  3u
#define BSWM_SHUTDOWN   4u

/* ==================================================================
 * Mock: RTE signal store
 * ================================================================== */

static uint32 mock_rte_signals[64];
static Std_ReturnType mock_rte_read_return;
static Std_ReturnType mock_rte_write_return;

/* Track what was written */
static uint16 mock_rte_write_last_id;
static uint32 mock_rte_write_last_value;
static uint8  mock_rte_write_call_count;

/* Dedicated captures for the two per-cycle state writes */
static uint32 mock_rte_written_vehicle_state;
static uint32 mock_rte_written_hb_mode;

Std_ReturnType Rte_Read(uint16 SignalId, uint32* DataPtr)
{
    if ((DataPtr == NULL_PTR) || (SignalId >= 64u))
    {
        return E_NOT_OK;
    }
    *DataPtr = mock_rte_signals[SignalId];
    return mock_rte_read_return;
}

Std_ReturnType Rte_Write(uint16 SignalId, uint32 Data)
{
    if (SignalId >= 64u)
    {
        return E_NOT_OK;
    }
    mock_rte_write_last_id    = SignalId;
    mock_rte_write_last_value = Data;
    mock_rte_write_call_count++;
    if (SignalId == CVC_SIG_VEHICLE_STATE)
    {
        mock_rte_written_vehicle_state = Data;
    }
    if (SignalId == CVC_SIG_CVC_HEARTBEAT_OPERATING_MODE)
    {
        mock_rte_written_hb_mode = Data;
    }
    return mock_rte_write_return;
}

/* ==================================================================
 * Mock: BswM
 * ================================================================== */

static uint8  mock_bswm_requester_id;
static uint8  mock_bswm_requested_mode;
static uint8  mock_bswm_call_count;
static Std_ReturnType mock_bswm_return;

Std_ReturnType BswM_RequestMode(uint8 RequesterId, uint8 RequestedMode)
{
    mock_bswm_requester_id   = RequesterId;
    mock_bswm_requested_mode = RequestedMode;
    mock_bswm_call_count++;
    return mock_bswm_return;
}

/* ==================================================================
 * Mock: Dem
 * ================================================================== */

static uint8 mock_dem_event_id;
static uint8 mock_dem_event_status;
static uint8 mock_dem_call_count;

void Dem_ReportErrorStatus(uint8 EventId, uint8 EventStatus)
{
    mock_dem_event_id     = EventId;
    mock_dem_event_status = EventStatus;
    mock_dem_call_count++;
}

/* ==================================================================
 * Mock: Com_SendSignal (Swc_VehicleState publishes state to Com)
 * ================================================================== */

static uint16  mock_com_last_signal_id;
static uint8   mock_com_send_count;

Std_ReturnType Com_SendSignal(uint16 SignalId, const void* SignalDataPtr)
{
    mock_com_last_signal_id = SignalId;
    mock_com_send_count++;
    (void)SignalDataPtr;
    return E_OK;
}

/* ==================================================================
 * Mock: Com_ReceiveSignal (confirmation read from Com shadow buffer)
 * ================================================================== */

typedef uint8 Com_SignalIdType;

/* Full Com_SignalIdType (uint8) range — generated IDs reach 181 */
static uint8 mock_com_rx_values[256];

Std_ReturnType Com_ReceiveSignal(Com_SignalIdType SignalId, void* SignalDataPtr)
{
    *((uint8*)SignalDataPtr) = mock_com_rx_values[SignalId];
    return E_OK;
}

/* ==================================================================
 * Mock: Com_GetRxPduQuality (per-PDU RX quality from Com E2E SM)
 * ================================================================== */

#define MOCK_COM_MAX_RX_PDUS  33u

static Com_SignalQualityType mock_com_rx_pdu_quality[MOCK_COM_MAX_RX_PDUS];

Com_SignalQualityType Com_GetRxPduQuality(PduIdType RxPduId)
{
    if (RxPduId < MOCK_COM_MAX_RX_PDUS)
    {
        return mock_com_rx_pdu_quality[RxPduId];
    }
    return COM_SIGNAL_QUALITY_FRESH;
}

/* SD-31: the CvcCom report that the SC fell silent */
static uint8 mock_sc_silent;
uint8 Swc_CvcCom_IsScSilent(void) { return mock_sc_silent; }

/* Stub: Swc_Heartbeat_ResetCommStatus (called by VSM on recovery) */
void Swc_Heartbeat_ResetCommStatus(void) {}

/* ==================================================================
 * SWC Under Test — declarations
 * ================================================================== */

extern void  Swc_VehicleState_Init(void);
extern void  Swc_VehicleState_MainFunction(void);
extern uint8 Swc_VehicleState_GetState(void);
extern void  Swc_VehicleState_OnEvent(uint8 event);

/* ==================================================================
 * setUp / tearDown
 * ================================================================== */

void setUp(void)
{
    uint16 i;

    /* Clear RTE signal store */
    for (i = 0u; i < 64u; i++)
    {
        mock_rte_signals[i] = 0u;
    }
    /* Battery status 0 = DISABLE_LOW (critical).  Default to NORMAL(2)
     * so battery-fault logic does not interfere with unrelated tests. */
    mock_rte_signals[CVC_SIG_BATTERY_STATUS] = 2u;
    mock_rte_signals[CVC_SIG_MOTOR_TEMPERATURE_DERATING_PERCENT] = 100u;
    /* SC relay: 1=energized (OK), 0=killed.  Default to OK so relay-kill
     * logic does not interfere with unrelated tests. */
    mock_rte_signals[CVC_SIG_SC_RELAY_KILL] = 1u;
    mock_rte_signals[CVC_SIG_MOTOR_CURRENT_MOTOR_ENABLE] = 1u;
    mock_sc_silent          = 0u;
    mock_rte_read_return    = E_OK;
    mock_rte_write_return   = E_OK;
    mock_rte_write_last_id  = 0u;
    mock_rte_write_last_value = 0u;
    mock_rte_write_call_count = 0u;
    mock_rte_written_vehicle_state = 0xFFFFFFFFu;
    mock_rte_written_hb_mode       = 0xFFFFFFFFu;

    /* Clear BswM mock */
    mock_bswm_requester_id   = 0xFFu;
    mock_bswm_requested_mode = 0xFFu;
    mock_bswm_call_count     = 0u;
    mock_bswm_return         = E_OK;

    /* Clear Com send mock */
    mock_com_last_signal_id = 0u;
    mock_com_send_count     = 0u;

    /* Clear Com receive mock (confirmation reads) */
    for (i = 0u; i < 256u; i++)
    {
        mock_com_rx_values[i] = 0u;
    }

    /* Com RX PDU quality: default FRESH so timeout handling does not
     * interfere with unrelated tests */
    for (i = 0u; i < MOCK_COM_MAX_RX_PDUS; i++)
    {
        mock_com_rx_pdu_quality[i] = COM_SIGNAL_QUALITY_FRESH;
    }

    /* Clear Dem mock */
    mock_dem_event_id     = 0xFFu;
    mock_dem_event_status = 0xFFu;
    mock_dem_call_count   = 0u;

    /* Initialize the SWC */
    Swc_VehicleState_Init();
}

void tearDown(void) { }

/* ==================================================================
 * Helper: transition from INIT -> RUN (respecting hold time)
 * ================================================================== */

static void get_to_run(void)
{
    uint16 i;
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_OK;
    mock_rte_signals[CVC_SIG_RZC_COMM_STATUS] = CVC_COMM_OK;
    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_PASS);
    for (i = 0u; i <= CVC_INIT_HOLD_CYCLES; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    /* Drain post-INIT grace period (0 on bare metal = no-op) so fault
     * confirmation tests work immediately after get_to_run(). */
    for (i = 0u; i < CVC_POST_INIT_GRACE_CYCLES; i++)
    {
        Swc_VehicleState_MainFunction();
    }
}

/* ------------------------------------------------------------------
 * TSR-009: vehicle state follows the motor derating reported by the RZC
 * ------------------------------------------------------------------ */

static void run_derating(uint32 percent, uint16 cycles)
{
    uint16 i;
    mock_rte_signals[CVC_SIG_MOTOR_TEMPERATURE_DERATING_PERCENT] = percent;
    for (i = 0u; i < cycles; i++) {
        Swc_VehicleState_MainFunction();
    }
}

/** @verifies TSR-009 — 75 % (60..79 degC) is DEGRADED and stays DEGRADED */
void test_Derating_75_is_degraded(void)
{
    get_to_run();
    run_derating(75u, 1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    run_derating(75u, 50u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    run_derating(100u, 1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies FSR-019, SD-13 — critical battery and 50 % derating in one cycle: DEGRADED is told before LIMP */
void test_Two_limp_causes_in_one_cycle_give_one_step(void)
{
    get_to_run();
    mock_rte_signals[CVC_SIG_BATTERY_STATUS] = 0u;
    run_derating(50u, 1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    run_derating(50u, 1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());
}

/** @verifies TSR-009, FSR-019 — 50 % (80..99 degC) is LIMP, one step at a time, with no way back */
void test_Derating_50_is_limp(void)
{
    get_to_run();
    run_derating(50u, 1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    run_derating(50u, 1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());
    run_derating(100u, 20u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());
}

/** @verifies TSR-009 — 0 % (100 degC or sensor fault) is SAFE_STOP */
void test_Derating_0_is_safe_stop(void)
{
    get_to_run();
    mock_rte_signals[CVC_SIG_MOTOR_SPEED] = 500u;   /* SD-12: a standstill would give SHUTDOWN */
    run_derating(0u, 1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
    run_derating(0u, 500u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies TSR-009 - a value of a timed out message is not judged; SD-08: the loss itself is DEGRADED */
void test_Derating_ignored_when_message_timed_out(void)
{
    get_to_run();
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_TEMPERATURE] = COM_SIGNAL_QUALITY_TIMED_OUT;
    run_derating(0u, 20u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
}

/** @verifies TSR-009 — a lost Motor_Temperature keeps the last derating, the state does not improve */
void test_Derating_held_when_message_lost(void)
{
    get_to_run();
    run_derating(75u, 1u);
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_TEMPERATURE] = COM_SIGNAL_QUALITY_TIMED_OUT;
    run_derating(0u, 100u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_TEMPERATURE] = COM_SIGNAL_QUALITY_FRESH;
    run_derating(100u, 1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies TSR-009 — a discarded Motor_Temperature frame is no report either */
void test_Derating_held_when_frame_discarded(void)
{
    get_to_run();
    run_derating(75u, 1u);
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_TEMPERATURE] = COM_SIGNAL_QUALITY_E2E_FAIL;
    run_derating(100u, 100u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
}

/** @verifies TSR-009 — cooling does not end a DEGRADED state that another fault holds */
void test_Derating_cleared_keeps_other_fault(void)
{
    get_to_run();
    run_derating(75u, 1u);
    mock_rte_signals[CVC_SIG_BATTERY_STATUS] = 1u;
    run_derating(100u, 5u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
}

static void run_vsm(uint16 cycles)
{
    uint16 i;
    for (i = 0u; i < cycles; i++) {
        Swc_VehicleState_MainFunction();
    }
}

/** @verifies TSR-021, SSR-FZC-014 — the request of the FZC gives DEGRADED, its end gives RUN again */
void test_Lidar_degrade_request_is_degraded(void)
{
    get_to_run();
    mock_rte_signals[CVC_SIG_LIDAR_DISTANCE_SENSOR_STATUS] = 1u;
    run_vsm(10u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
    mock_rte_signals[CVC_SIG_LIDAR_DISTANCE_SENSOR_STATUS] = 2u;
    run_vsm(200u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    mock_rte_signals[CVC_SIG_LIDAR_DISTANCE_SENSOR_STATUS] = 0u;
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies TSR-021, SG-007 — a lost Lidar_Distance message leaves the CVC without obstacle data */
void test_Lidar_message_lost_is_degraded(void)
{
    get_to_run();
    mock_com_rx_pdu_quality[CVC_COM_RX_LIDAR_DISTANCE] = COM_SIGNAL_QUALITY_TIMED_OUT;
    run_vsm(50u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
}

/** @verifies TSR-024, TSR-021 — Com reports E2E_FAIL after three failed checks and keeps it when the frames stop */
void test_Lidar_message_corrupted_is_degraded(void)
{
    get_to_run();
    mock_com_rx_pdu_quality[CVC_COM_RX_LIDAR_DISTANCE] = COM_SIGNAL_QUALITY_E2E_FAIL;
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
}

/** @verifies TSR-019, SG-007 — the cutoff request of the emergency zone leads over DEGRADED to SAFE_STOP */
void test_Cutoff_request_held_is_safe_stop(void)
{
    get_to_run();
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;
    run_vsm(3u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    run_vsm(3u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-009: Initialization and INIT State Transitions
 * ================================================================== */

/** @verifies SWR-CVC-009 — Init starts in INIT state */
void test_Init_starts_in_INIT_state(void)
{
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-009 — INIT -> RUN on self-test pass + heartbeats OK + hold time */
void test_INIT_to_RUN_on_self_test_pass_heartbeats_ok(void)
{
    get_to_run();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-009
 *  INIT hold time: transition blocked during hold period even with heartbeats OK */
void test_INIT_hold_blocks_early_transition(void)
{
    uint16 i;
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_OK;
    mock_rte_signals[CVC_SIG_RZC_COMM_STATUS] = CVC_COMM_OK;
    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_PASS);

    /* Run half the hold time — should still be INIT */
    for (i = 0u; i < (CVC_INIT_HOLD_CYCLES / 2u); i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-009
 *  INIT hold time: transition allowed after hold period completes */
void test_INIT_to_RUN_after_hold_period(void)
{
    uint16 i;
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_OK;
    mock_rte_signals[CVC_SIG_RZC_COMM_STATUS] = CVC_COMM_OK;
    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_PASS);

    /* Run exactly the hold time — should transition on the last cycle */
    for (i = 0u; i <= CVC_INIT_HOLD_CYCLES; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-009 — INIT -> SAFE_STOP on self-test fail */
void test_INIT_to_SAFE_STOP_on_self_test_fail(void)
{
    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_FAIL);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-010: RUN State Transitions
 * ================================================================== */

/** @verifies SWR-CVC-010 — RUN -> DEGRADED on single pedal fault */
void test_RUN_to_DEGRADED_on_single_pedal_fault(void)
{
    /* Get to RUN state first */
    get_to_run();

    /* Now inject single pedal fault */
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — RUN -> SAFE_STOP on single CAN timeout
 *  (HARA: losing one zone means no backup zone — full stop, not LIMP) */
void test_RUN_to_SAFE_STOP_on_single_CAN_timeout(void)
{
    /* Get to RUN */
    get_to_run();

    /* Single CAN timeout */
    Swc_VehicleState_OnEvent(CVC_EVT_CAN_TIMEOUT_SINGLE);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — RUN -> SAFE_STOP on dual pedal fault */
void test_RUN_to_SAFE_STOP_on_dual_pedal_fault(void)
{
    /* Get to RUN */
    get_to_run();

    /* Dual pedal fault */
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_DUAL);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — RUN -> SAFE_STOP on E-stop */
void test_RUN_to_SAFE_STOP_on_estop(void)
{
    /* Get to RUN */
    get_to_run();

    /* E-stop */
    Swc_VehicleState_OnEvent(CVC_EVT_ESTOP);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-011: DEGRADED State Transitions
 * ================================================================== */

/** @verifies SWR-CVC-011 — DEGRADED -> RUN on fault cleared */
void test_DEGRADED_to_RUN_on_fault_cleared(void)
{
    /* Get to RUN, then DEGRADED */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());

    /* Fault cleared */
    Swc_VehicleState_OnEvent(CVC_EVT_FAULT_CLEARED);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-011 — FAULT_CLEARED blocked when motor_cutoff active */
void test_FAULT_CLEARED_blocked_by_motor_cutoff(void)
{
    /* Get to DEGRADED via motor cutoff confirmation */
    get_to_run();
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());

    /* pedal_fault = 0, but motor_cutoff = 1 → must NOT clear to RUN */
    mock_rte_signals[CVC_SIG_PEDAL_FAULT] = 0u;
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;
    Swc_VehicleState_MainFunction();

    /* Still DEGRADED (or escalated to SAFE_STOP) — NOT RUN */
    TEST_ASSERT_TRUE(Swc_VehicleState_GetState() != CVC_STATE_RUN);
}

/** @verifies SWR-CVC-011 — FAULT_CLEARED blocked when brake_fault active */
void test_FAULT_CLEARED_blocked_by_brake_fault(void)
{
    /* Get to DEGRADED via pedal fault, then set brake_fault active */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());

    /* pedal_fault = 0, brake_fault = 1 (not yet confirmed) → must NOT clear */
    mock_rte_signals[CVC_SIG_PEDAL_FAULT] = 0u;
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 1u;  /* 0x201 status shadow */
    Swc_VehicleState_MainFunction();

    /* Should NOT bounce to RUN with brake_fault pending */
    TEST_ASSERT_TRUE(Swc_VehicleState_GetState() != CVC_STATE_RUN);
}

/** @verifies SWR-CVC-011 — FAULT_CLEARED blocked when steering_fault active */
void test_FAULT_CLEARED_blocked_by_steering_fault(void)
{
    /* Get to DEGRADED via pedal fault, then set steering_fault active */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());

    /* pedal_fault = 0, steering_fault = 1 (not yet confirmed) → must NOT clear */
    mock_rte_signals[CVC_SIG_PEDAL_FAULT] = 0u;
    mock_rte_signals[CVC_SIG_STEERING_FAULT] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 1u;  /* 0x201 status shadow */
    Swc_VehicleState_MainFunction();

    /* Should NOT bounce to RUN with steering_fault pending */
    TEST_ASSERT_TRUE(Swc_VehicleState_GetState() != CVC_STATE_RUN);
}

/** @verifies SWR-CVC-011 — FAULT_CLEARED fires when all DEGRADED faults zero */
void test_FAULT_CLEARED_when_all_faults_zero(void)
{
    /* Get to DEGRADED via pedal fault */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());

    /* All faults zero → FAULT_CLEARED → RUN */
    mock_rte_signals[CVC_SIG_PEDAL_FAULT] = 0u;
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 0u;
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 0u;
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-011 — DEGRADED -> SAFE_STOP on E-stop */
void test_DEGRADED_to_SAFE_STOP_on_estop(void)
{
    /* Get to DEGRADED */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);

    /* E-stop */
    Swc_VehicleState_OnEvent(CVC_EVT_ESTOP);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-011 — DEGRADED -> SAFE_STOP on CAN timeout
 *  (HARA: no backup zone — timeout escalates to full stop) */
void test_DEGRADED_to_SAFE_STOP_on_CAN_timeout(void)
{
    /* Get to DEGRADED */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);

    /* Single CAN timeout */
    Swc_VehicleState_OnEvent(CVC_EVT_CAN_TIMEOUT_SINGLE);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-012: LIMP State Transitions
 * ================================================================== */

/** @verifies SWR-CVC-012 — LIMP -> SAFE_STOP on E-stop */
void test_LIMP_to_SAFE_STOP_on_estop(void)
{
    /* Get to LIMP: RUN -> BATTERY_CRIT (CAN timeout now goes SAFE_STOP) */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_BATTERY_CRIT);
    Swc_VehicleState_OnEvent(CVC_EVT_BATTERY_CRIT);   /* SD-13: over DEGRADED */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());

    /* E-stop */
    Swc_VehicleState_OnEvent(CVC_EVT_ESTOP);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-012 - SD-13: LIMP holds until a restart, neither event leads out */
void test_LIMP_has_no_way_back(void)
{
    get_to_run();
    run_derating(50u, 2u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());

    Swc_VehicleState_OnEvent(CVC_EVT_CAN_RESTORED);
    Swc_VehicleState_OnEvent(CVC_EVT_FAULT_CLEARED);
    run_derating(100u, 500u);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-013: SAFE_STOP and Universal Transitions
 * ================================================================== */

/** @verifies SWR-CVC-013 — SAFE_STOP -> SHUTDOWN on vehicle stopped */
void test_SAFE_STOP_to_SHUTDOWN_on_vehicle_stopped(void)
{
    /* Get to SAFE_STOP */
    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_FAIL);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());

    /* Vehicle stopped */
    Swc_VehicleState_OnEvent(CVC_EVT_VEHICLE_STOPPED);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SHUTDOWN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-013 — Any -> SAFE_STOP on SC kill signal */
void test_Any_to_SAFE_STOP_on_SC_kill(void)
{
    /* From RUN */
    get_to_run();

    /* SC kill → SHUTDOWN (external override, bypasses SAFE_STOP per TSR-035) */
    Swc_VehicleState_OnEvent(CVC_EVT_SC_KILL);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SHUTDOWN, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-009: Invalid Transition Rejected
 * ================================================================== */

/** @verifies SWR-CVC-009 — Invalid transition rejected (RUN -> INIT) */
void test_Invalid_transition_rejected(void)
{
    /* Get to RUN */
    get_to_run();

    /* Try to inject VEHICLE_STOPPED — not valid from RUN */
    mock_bswm_call_count = 0u;
    Swc_VehicleState_OnEvent(CVC_EVT_VEHICLE_STOPPED);

    /* State should remain RUN */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
    /* BswM should NOT have been called */
    TEST_ASSERT_EQUAL_UINT8(0u, mock_bswm_call_count);
}

/* ==================================================================
 * SWR-CVC-010: BswM Called on Valid Transitions
 * ================================================================== */

/** @verifies SWR-CVC-010 — BswM_RequestMode called on each valid transition */
void test_BswM_called_on_valid_transition(void)
{
    /* INIT -> SAFE_STOP — a valid transition */
    mock_bswm_call_count = 0u;
    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_FAIL);

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
    TEST_ASSERT_TRUE(mock_bswm_call_count > 0u);
    TEST_ASSERT_EQUAL_UINT8(BSWM_SAFE_STOP, mock_bswm_requested_mode);
}

/* ==================================================================
 * SWR-CVC-009: State Written to RTE Each Cycle
 * ================================================================== */

/** @verifies SWR-CVC-009 — State written to RTE each cycle (both the
 *  Vehicle_State.Mode slot and the CVC_Heartbeat.OperatingMode mirror
 *  auto-pulled by Com_MainFunction_Tx) */
void test_State_written_to_RTE_each_cycle(void)
{
    mock_rte_write_call_count = 0u;

    Swc_VehicleState_MainFunction();

    /* State should be written via Rte_Write */
    TEST_ASSERT_TRUE(mock_rte_write_call_count > 0u);
    TEST_ASSERT_EQUAL_UINT32((uint32)CVC_STATE_INIT, mock_rte_written_vehicle_state);
    /* Heartbeat OperatingMode mirror carries the same state */
    TEST_ASSERT_EQUAL_UINT32((uint32)CVC_STATE_INIT, mock_rte_written_hb_mode);
}

/* ==================================================================
 * SWR-CVC-010: DTC Reporting for Fault Signals
 * ================================================================== */

/** @verifies SWR-CVC-010 — Motor cutoff confirmed -> report DTC */
void test_Motor_cutoff_reports_DTC(void)
{
    /* Get to RUN */
    get_to_run();

    /* Set motor cutoff signal active + Com confirms */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;
    mock_dem_call_count = 0u;

    /* DTC reported after 3-cycle confirmation */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_TRUE(mock_dem_call_count > 0u);
}

/** @verifies SWR-CVC-010 — Brake fault confirmed -> report DTC */
void test_Brake_fault_reports_DTC(void)
{
    /* Get to RUN */
    get_to_run();

    /* Set brake fault signal active + Com confirms + E2E OK */
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 1u;
    mock_dem_call_count = 0u;

    /* DTC reported after 3-cycle confirmation */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_TRUE(mock_dem_call_count > 0u);
}

/** @verifies SWR-CVC-010 — Steering fault confirmed -> report DTC */
void test_Steering_fault_reports_DTC(void)
{
    /* Get to RUN */
    get_to_run();

    /* Set steering fault signal active (debounce only, no Com) */
    mock_rte_signals[CVC_SIG_STEERING_FAULT] = 1u;
    /* SD-09: the confirmation reads Com fresh */
    mock_com_rx_values[CVC_COM_SIG_STEERING_STATUS_STEER_FAULT_STATUS] = 1u;
    mock_dem_call_count = 0u;

    /* DTC reported after 3-cycle debounce */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_TRUE(mock_dem_call_count > 0u);
}

/* ==================================================================
 * HARDENED TESTS — Boundary Value, Fault Injection, Defensive Checks
 * ================================================================== */

/* ------------------------------------------------------------------
 * SWR-CVC-009: Event boundary — out-of-range event IDs
 * ------------------------------------------------------------------ */

/** @verifies SWR-CVC-009
 *  Equivalence class: INVALID — event ID at boundary (CVC_EVT_COUNT)
 *  Boundary: event = CVC_EVT_COUNT (first invalid) */
void test_OnEvent_boundary_event_at_count(void)
{
    /* Get to RUN */
    get_to_run();

    /* Fire event with ID = CVC_EVT_COUNT (14) — out of range */
    Swc_VehicleState_OnEvent(CVC_EVT_COUNT);

    /* State should remain RUN */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-009
 *  Equivalence class: INVALID — event ID = 0xFF (max uint8)
 *  Boundary: maximum possible uint8 value */
void test_OnEvent_boundary_event_max_uint8(void)
{
    Swc_VehicleState_OnEvent(0xFFu);

    /* State should remain INIT (no transition) */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

/* ------------------------------------------------------------------
 * SWR-CVC-009: E-stop override from every state
 * ------------------------------------------------------------------ */

/** @verifies SWR-CVC-009
 *  Equivalence class: VALID — E-stop from INIT state (via signal in MainFunction)
 *  Fault injection: E-stop while still in INIT */
void test_Estop_from_INIT_via_signal(void)
{
    /* Set E-stop active signal, run MainFunction */
    mock_rte_signals[CVC_SIG_ESTOP_ACTIVE] = 1u;
    Swc_VehicleState_MainFunction();

    /* INIT does not have EVT_ESTOP as valid transition in the table,
     * so the state should remain INIT (per transition table design) */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-009
 *  Equivalence class: VALID — E-stop from LIMP (direct OnEvent call)
 *  Fault injection: critical E-stop from degraded operational mode */
void test_Estop_from_LIMP_via_OnEvent(void)
{
    /* Get to LIMP via battery-critical */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_BATTERY_CRIT);
    Swc_VehicleState_OnEvent(CVC_EVT_BATTERY_CRIT);   /* SD-13: over DEGRADED */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());

    /* E-stop */
    Swc_VehicleState_OnEvent(CVC_EVT_ESTOP);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/* ------------------------------------------------------------------
 * SWR-CVC-009: SC_KILL from every relevant state
 * ------------------------------------------------------------------ */

/** @verifies SWR-CVC-009
 *  Equivalence class: VALID — SC_KILL from DEGRADED
 *  Fault injection: safety controller kill from DEGRADED */
void test_SC_KILL_from_DEGRADED(void)
{
    /* Get to DEGRADED */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());

    Swc_VehicleState_OnEvent(CVC_EVT_SC_KILL);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SHUTDOWN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-009
 *  Equivalence class: VALID — SC_KILL from LIMP
 *  Fault injection: safety controller kill from LIMP mode */
void test_SC_KILL_from_LIMP(void)
{
    /* Get to LIMP via battery-critical */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_BATTERY_CRIT);
    Swc_VehicleState_OnEvent(CVC_EVT_BATTERY_CRIT);   /* SD-13: over DEGRADED */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());

    Swc_VehicleState_OnEvent(CVC_EVT_SC_KILL);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SHUTDOWN, Swc_VehicleState_GetState());
}

/* ------------------------------------------------------------------
 * SWR-CVC-009: SHUTDOWN is a terminal state — all events rejected
 * ------------------------------------------------------------------ */

/** @verifies SWR-CVC-009
 *  Equivalence class: INVALID — no transitions from SHUTDOWN
 *  Boundary: terminal state, all events should be rejected */
void test_SHUTDOWN_rejects_all_events(void)
{
    uint8 evt;

    /* Get to SHUTDOWN: INIT -> SAFE_STOP -> SHUTDOWN */
    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_FAIL);
    Swc_VehicleState_OnEvent(CVC_EVT_VEHICLE_STOPPED);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SHUTDOWN, Swc_VehicleState_GetState());

    /* Try every event — state should remain SHUTDOWN */
    for (evt = 0u; evt < CVC_EVT_COUNT; evt++) {
        Swc_VehicleState_OnEvent(evt);
        TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SHUTDOWN, Swc_VehicleState_GetState());
    }
}

/* ------------------------------------------------------------------
 * SWR-CVC-009: INIT -> RUN blocked when heartbeats not OK
 * ------------------------------------------------------------------ */

/** @verifies SWR-CVC-009
 *  Equivalence class: INVALID — self-test pass but FZC heartbeat missing
 *  Fault injection: FZC timeout prevents transition to RUN */
void test_INIT_to_RUN_blocked_when_fzc_timeout(void)
{
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_TIMEOUT;
    mock_rte_signals[CVC_SIG_RZC_COMM_STATUS] = CVC_COMM_OK;

    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_PASS);
    Swc_VehicleState_MainFunction();

    /* Should remain in INIT — FZC heartbeat not OK */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-009
 *  Equivalence class: INVALID — self-test pass but RZC heartbeat missing
 *  Fault injection: RZC timeout prevents transition to RUN */
void test_INIT_to_RUN_blocked_when_rzc_timeout(void)
{
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_OK;
    mock_rte_signals[CVC_SIG_RZC_COMM_STATUS] = CVC_COMM_TIMEOUT;

    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_PASS);
    Swc_VehicleState_MainFunction();

    /* Should remain in INIT — RZC heartbeat not OK */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

/* ------------------------------------------------------------------
 * SWR-CVC-010: RTE read failure — MainFunction defensive behavior
 * ------------------------------------------------------------------ */

/** @verifies SWR-CVC-010
 *  Equivalence class: FAULT — RTE read returns failure
 *  Fault injection: Rte_Read returns E_NOT_OK */
void test_MainFunction_rte_read_failure_no_crash(void)
{
    mock_rte_read_return = E_NOT_OK;

    /* Should not crash, state remains INIT */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

/* ------------------------------------------------------------------
 * SWR-CVC-010: Dual CAN timeout from RUN goes to SAFE_STOP
 * ------------------------------------------------------------------ */

/** @verifies SWR-CVC-010
 *  Equivalence class: VALID — dual CAN timeout from RUN = SAFE_STOP
 *  Boundary: both comm channels fail simultaneously */
void test_RUN_to_SAFE_STOP_on_dual_CAN_timeout(void)
{
    /* Get to RUN */
    get_to_run();

    /* Dual CAN timeout */
    Swc_VehicleState_OnEvent(CVC_EVT_CAN_TIMEOUT_DUAL);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-010: Subsystem Fault State Transitions (Motor/Brake/Steering)
 * ================================================================== */

/** @verifies SWR-CVC-010 — RUN -> DEGRADED on motor cutoff signal (confirmed) */
void test_RUN_to_DEGRADED_on_motor_cutoff(void)
{
    /* Get to RUN */
    get_to_run();

    /* Motor cutoff in RTE + Com confirms, 3 cycles */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;  /* 0x211 request shadow */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — RUN -> SAFE_STOP on brake fault signal (confirmed) */
void test_RUN_to_SAFE_STOP_on_brake_fault(void)
{
    /* Get to RUN */
    get_to_run();

    /* Brake fault in RTE + Com confirms + E2E OK, 3 cycles for confirmation */
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 1u;  /* 0x201 status shadow */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — RUN -> SAFE_STOP on steering fault signal
 *  (confirmed, debounce only — ASIL D reaction) */
void test_RUN_to_SAFE_STOP_on_steering_fault(void)
{
    /* Get to RUN */
    get_to_run();

    /* Steering fault: debounce only (no Com, no E2E), 3 cycles */
    mock_rte_signals[CVC_SIG_STEERING_FAULT] = 1u;
    /* SD-09: the confirmation reads Com fresh */
    mock_com_rx_values[CVC_COM_SIG_STEERING_STATUS_STEER_FAULT_STATUS] = 1u;
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-011 — DEGRADED -> SAFE_STOP on motor cutoff (escalation, confirmed) */
void test_DEGRADED_to_SAFE_STOP_on_motor_cutoff(void)
{
    /* Get to DEGRADED via pedal fault */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());

    /* Motor cutoff in DEGRADED -> escalate to SAFE_STOP (3-cycle confirmation).
     * motor_cutoff=1 blocks FAULT_CLEARED by itself (no pedal workaround needed). */
    mock_rte_signals[CVC_SIG_PEDAL_FAULT] = 1u;  /* Redundant with fix but doesn't hurt */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;  /* 0x211 request shadow */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-013: SAFE_STOP Recovery
 * ================================================================== */

#ifdef CVC_SAFE_STOP_AUTO_RECOVERY
/** @verifies SWR-CVC-013 — SAFE_STOP recovery after all faults clear for 50 cycles */
void test_SAFE_STOP_recovery_when_all_faults_clear(void)
{
    uint16 i;

    /* Get to SAFE_STOP via dual CAN timeout */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_CAN_TIMEOUT_DUAL);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());

    /* All faults clear, heartbeats restored */
    mock_rte_signals[CVC_SIG_ESTOP_ACTIVE]    = 0u;
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF]    = 0u;
    mock_rte_signals[CVC_SIG_BRAKE_FAULT]     = 0u;
    mock_rte_signals[CVC_SIG_STEERING_FAULT]  = 0u;
    mock_rte_signals[CVC_SIG_PEDAL_FAULT]     = 0u;
    mock_rte_signals[CVC_SIG_SC_RELAY_KILL]   = 1u;  /* 1=energized (OK) */
    mock_rte_signals[CVC_SIG_BATTERY_STATUS]  = 2u;  /* NORMAL */
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_OK;
    mock_rte_signals[CVC_SIG_RZC_COMM_STATUS] = CVC_COMM_OK;

    /* Unlatch fires on cycle 299 (count 0→300), which also starts
     * safe_stop_clear_count at 1.  Recovery needs count=200, so fires
     * on cycle 299+199 = 498.  Run 498 cycles (0-497) → NOT yet. */
    for (i = 0u; i < 498u; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());

    /* 499th cycle (index 498) — recovery triggers, transitions to INIT */
    Swc_VehicleState_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());

    /* Need full INIT hold before INIT->RUN (init_hold_counter reset to 0) */
    for (i = 0u; i <= CVC_INIT_HOLD_CYCLES; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    for (i = 0u; i < CVC_POST_INIT_GRACE_CYCLES; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-013 — SAFE_STOP NO recovery when fault persists */
void test_SAFE_STOP_no_recovery_when_fault_persists(void)
{
    uint16 i;

    /* Get to SAFE_STOP */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_CAN_TIMEOUT_DUAL);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());

    /* Motor cutoff still active — recovery blocked */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_rte_signals[CVC_SIG_SC_RELAY_KILL]   = 1u;  /* 1=energized (OK) */
    mock_rte_signals[CVC_SIG_BATTERY_STATUS]  = 2u;
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_OK;
    mock_rte_signals[CVC_SIG_RZC_COMM_STATUS] = CVC_COMM_OK;

    /* Run 600 cycles — should NOT recover */
    for (i = 0u; i < 600u; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-013 — SAFE_STOP recovery counter resets on intermittent fault */
void test_SAFE_STOP_recovery_counter_resets_on_fault(void)
{
    uint16 i;

    /* Get to SAFE_STOP */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_CAN_TIMEOUT_DUAL);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());

    /* All clear — set signals */
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_OK;
    mock_rte_signals[CVC_SIG_RZC_COMM_STATUS] = CVC_COMM_OK;
    mock_rte_signals[CVC_SIG_SC_RELAY_KILL]   = 1u;  /* 1=energized (OK) */
    mock_rte_signals[CVC_SIG_BATTERY_STATUS]  = 2u;

    /* Unlatch phase: 300 cycles clears CAN_DUAL latch */
    for (i = 0u; i < 300u; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());

    /* Recovery hold: 100 cycles (half of 200) */
    for (i = 0u; i < 100u; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());

    /* Fault appears briefly — resets recovery hold counter */
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 1u;
    Swc_VehicleState_MainFunction();
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 0u;

    /* Need another 200 recovery hold cycles from scratch (brake latch not set
     * because brake didn't trigger the SAFE_STOP entry — only instantaneous
     * guard resets the recovery counter) */
    for (i = 0u; i < 199u; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());

    /* 200th cycle — NOW it recovers */
    Swc_VehicleState_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

#endif /* CVC_SAFE_STOP_AUTO_RECOVERY */

/* ==================================================================
 * SWR-CVC-010: Confirmation-Read Pattern Tests (ISO 26262)
 * ================================================================== */

/** @verifies SWR-CVC-010 — Brake fault: no immediate SAFE_STOP (1 cycle) */
void test_brake_fault_no_immediate_safe_stop(void)
{
    /* Get to RUN */
    get_to_run();

    /* Brake fault in RTE for only 1 cycle — should NOT transition */
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 1u;
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — Brake fault confirmed after 3 cycles */
void test_brake_fault_confirmed_after_threshold(void)
{
    /* Get to RUN */
    get_to_run();

    /* Brake fault in RTE + Com(13)=1, 3 cycles */
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 1u;
    Swc_VehicleState_MainFunction();  /* count=1 */
    Swc_VehicleState_MainFunction();  /* count=2 */
    Swc_VehicleState_MainFunction();  /* count=3 -> confirmed */

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — Brake fault clears before threshold: stays RUN */
void test_brake_fault_clears_before_threshold(void)
{
    /* Get to RUN */
    get_to_run();

    /* Brake fault for 2 cycles, then clears */
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 1u;
    Swc_VehicleState_MainFunction();  /* count=1 */
    Swc_VehicleState_MainFunction();  /* count=2 */

    /* Clear the fault */
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 0u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 0u;
    Swc_VehicleState_MainFunction();  /* count reset to 0 */

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — Brake fault: Com disagrees -> no transition (stale RTE) */
void test_brake_fault_com_disagrees_no_transition(void)
{
    /* Get to RUN */
    get_to_run();

    /* RTE says brake_fault=1 but Com(13)=0 — stale RTE data */
    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 0u;  /* Com disagrees */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    /* Should NOT transition — Com confirmation failed */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — The 0x210 event confirms the fault before the 50 ms status 0x201 shows it (SG-004) */
void test_brake_fault_confirms_against_0x210_event(void)
{
    get_to_run();

    mock_rte_signals[CVC_SIG_BRAKE_FAULT] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_FAULT_FAULT_TYPE] = 1u;
    mock_com_rx_values[CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS] = 0u;
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — Motor_Status RX timeout treated as motor fault:
 *  Com zeroes the shadow on PDU timeout, so quality TIMED_OUT must force
 *  motor_fault_rzc=1 (fail-closed) and block FAULT_CLEARED recovery */
void test_motor_status_timeout_blocks_fault_clear(void)
{
    /* Get to DEGRADED via pedal fault */
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_PEDAL_FAULT_SINGLE);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());

    /* All RTE faults clear, but Motor_Status PDU timed out — the zeroed
     * shadow must be treated as FAULT, not "OK" */
    mock_rte_signals[CVC_SIG_PEDAL_FAULT] = 0u;
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_STATUS] = COM_SIGNAL_QUALITY_TIMED_OUT;
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_TRUE(Swc_VehicleState_GetState() != CVC_STATE_RUN);

    /* Quality restored FRESH -> fault-clear path resumes -> RUN */
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_STATUS] = COM_SIGNAL_QUALITY_FRESH;
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — Motor cutoff confirmed after 3 cycles */
void test_motor_cutoff_confirmed_after_threshold(void)
{
    /* Get to RUN */
    get_to_run();

    /* Motor cutoff in RTE + Com(14)=1, 3 cycles */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    /* Motor cutoff from RUN -> DEGRADED (per transition table) */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — Motor cutoff: Com disagrees -> no transition */
void test_motor_cutoff_com_disagrees_no_transition(void)
{
    /* Get to RUN */
    get_to_run();

    /* RTE says motor_cutoff=1 but Com(14)=0 */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 0u;  /* Com disagrees */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — Steering fault: debounce only (3 cycles, no Com/E2E) */
void test_steering_fault_debounce_only(void)
{
    /* Get to RUN */
    get_to_run();

    /* Steering fault: no Com, no E2E — debounce only */
    mock_rte_signals[CVC_SIG_STEERING_FAULT] = 1u;
    /* SD-09: the confirmation reads Com fresh */
    mock_com_rx_values[CVC_COM_SIG_STEERING_STATUS_STEER_FAULT_STATUS] = 1u;
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();

    /* Confirmed on cycle 3 — ASIL D reaction: SAFE_STOP */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-010 — E-stop: immediate, no debounce (ASIL D) */
void test_estop_immediate_no_debounce(void)
{
    /* Get to RUN */
    get_to_run();

    /* E-stop: 1 cycle, immediate transition — no debounce */
    mock_rte_signals[CVC_SIG_ESTOP_ACTIVE] = 1u;
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-013: SC relay kill via signal (MainFunction path)
 * ================================================================== */

/** @verifies SWR-CVC-013 — SC relay kill signal triggers SAFE_STOP from RUN */
void test_SC_kill_signal_triggers_shutdown(void)
{
    /* Get to RUN */
    get_to_run();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());

    /* SC relay kill: 0=killed (de-energized), triggers SHUTDOWN (TSR-035) */
    mock_rte_signals[CVC_SIG_SC_RELAY_KILL] = 0u;
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SHUTDOWN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-013 — SC relay kill ignored during INIT (boot transient) */
void test_SC_kill_signal_ignored_in_INIT(void)
{
    /* Still in INIT — SC relay kill (0=killed) should be absorbed */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
    mock_rte_signals[CVC_SIG_SC_RELAY_KILL] = 0u;
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-013 — SC relay energized (1) does NOT trigger transition */
void test_SC_kill_signal_zero_stays_run(void)
{
    /* Get to RUN */
    get_to_run();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());

    /* SC relay 1=energized (OK) — no transition */
    mock_rte_signals[CVC_SIG_SC_RELAY_KILL] = 1u;
    Swc_VehicleState_MainFunction();

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/* ==================================================================
 * SWR-CVC-009: INIT Isolation — ConfirmFault suppressed during INIT
 * ================================================================== */

/** @verifies SWR-CVC-009
 *  ConfirmFault suppressed during INIT: motor_cutoff=1 for 100 cycles
 *  should NOT fire EVT_MOTOR_CUTOFF, state stays INIT.
 *  Validates: zone-controller fault signals are absorbed during boot. */
void test_ConfirmFault_suppressed_during_INIT(void)
{
    uint16 i;

    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());

    /* motor_cutoff=1 via RTE + Com confirms — would fire in RUN after 3 cycles */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;
    mock_dem_call_count = 0u;

    /* Run 100 cycles — well past any confirmation threshold */
    for (i = 0u; i < 100u; i++)
    {
        Swc_VehicleState_MainFunction();
    }

    /* Must remain INIT — ConfirmFault should not have fired */
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());

    /* No DTC should have been reported during INIT */
    TEST_ASSERT_EQUAL_UINT8(0u, mock_dem_call_count);
}

/** @verifies SWR-CVC-009
 *  Fault counters reset on INIT->RUN: motor_cutoff=1 during INIT,
 *  then cleared before transition — no lingering counter from INIT. */
void test_INIT_to_RUN_resets_fault_counters(void)
{
    uint16 i;

    /* Phase 1: motor_cutoff=1 during INIT for 50 cycles */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;
    for (i = 0u; i < 50u; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());

    /* Phase 2: Clear fault, set up transition to RUN */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 0u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 0u;
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_OK;
    mock_rte_signals[CVC_SIG_RZC_COMM_STATUS] = CVC_COMM_OK;
    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_PASS);

    /* Complete INIT hold time */
    for (i = 0u; i <= CVC_INIT_HOLD_CYCLES; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());

    /* Phase 3: Run a few cycles with motor_cutoff=0 — must stay in RUN.
     * If counters were not reset, lingering count from INIT could
     * combine with noise to cause premature fault confirmation. */
    mock_dem_call_count = 0u;
    for (i = 0u; i < 10u; i++)
    {
        Swc_VehicleState_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
    TEST_ASSERT_EQUAL_UINT8(0u, mock_dem_call_count);
}

/** @verifies SWR-CVC-010
 *  Real fault detection after RUN: motor_cutoff=1 after INIT->RUN
 *  completes fresh 3-cycle confirmation → DEGRADED.
 *  Validates: ConfirmFault works correctly once INIT is exited. */
void test_real_fault_after_RUN_fresh_confirmation(void)
{
    /* Get to RUN */
    get_to_run();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());

    /* Set motor_cutoff=1 + Com confirms */
    mock_rte_signals[CVC_SIG_MOTOR_CUTOFF] = 1u;
    mock_com_rx_values[CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE] = 1u;
    mock_dem_call_count = 0u;

    /* 2 cycles — not yet confirmed */
    Swc_VehicleState_MainFunction();
    Swc_VehicleState_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());

    /* 3rd cycle — confirmed, fires EVT_MOTOR_CUTOFF → DEGRADED */
    Swc_VehicleState_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    TEST_ASSERT_TRUE(mock_dem_call_count > 0u);
}

/* ==================================================================
 * SDP-03: safety decisions SD-07 to SD-09, SD-12 to SD-14
 * ================================================================== */

#ifndef CVC_SAFE_STOP_AUTO_RECOVERY
/** @verifies SD-12 - all faults gone, SAFE_STOP is never left towards INIT */
void test_SAFE_STOP_never_returns_to_INIT(void)
{
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_CAN_TIMEOUT_DUAL);
    mock_rte_signals[CVC_SIG_MOTOR_SPEED] = 500u;
    run_vsm(2000u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SD-12 - below 30 rpm for 1 s in SAFE_STOP gives SHUTDOWN */
void test_SAFE_STOP_to_SHUTDOWN_when_stopped_1s(void)
{
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_ESTOP);
    mock_rte_signals[CVC_SIG_MOTOR_SPEED] = 29u;
    run_vsm(99u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SHUTDOWN, Swc_VehicleState_GetState());
}

/** @verifies SD-12 - 30 rpm, or no valid Motor_Status, is not a standstill */
void test_SAFE_STOP_stays_while_turning_or_speed_unknown(void)
{
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_ESTOP);
    mock_rte_signals[CVC_SIG_MOTOR_SPEED] = 30u;
    run_vsm(300u);
    mock_rte_signals[CVC_SIG_MOTOR_SPEED] = 0u;
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_STATUS] = COM_SIGNAL_QUALITY_TIMED_OUT;
    run_vsm(300u);
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_STATUS] = COM_SIGNAL_QUALITY_FRESH;
    run_vsm(60u);
    mock_rte_signals[CVC_SIG_MOTOR_SPEED] = 100u;
    run_vsm(1u);
    mock_rte_signals[CVC_SIG_MOTOR_SPEED] = 0u;
    run_vsm(60u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}
#endif

#ifdef CVC_SAFE_STOP_AUTO_RECOVERY
/** @verifies TSR-054, TSR-055 - the demonstration build does not go back to INIT with a faulty driver input */
void test_SAFE_STOP_no_recovery_with_a_faulty_driver_input(void)
{
    const uint16 input[2] = { CVC_SIG_DRIVER_INPUT_STEER_INPUT_STATUS, CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS };
    uint8 i;

    for (i = 0u; i < 2u; i++) {
        setUp();
        get_to_run();
        mock_rte_signals[CVC_SIG_SC_RELAY_KILL]  = 1u;
        mock_rte_signals[CVC_SIG_BATTERY_STATUS] = 2u;
        mock_rte_signals[input[i]] = DRIVERINPUT_FAULT;
        run_vsm(2000u);
        TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
        mock_rte_signals[input[i]] = DRIVERINPUT_OK;
        run_vsm(200u);
        TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
    }
}
#endif

/** @verifies SD-13 - a critical battery goes over DEGRADED, LIMP one cycle later */
void test_Battery_critical_from_RUN_is_DEGRADED_first(void)
{
    get_to_run();
    Swc_VehicleState_OnEvent(CVC_EVT_BATTERY_CRIT);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    Swc_VehicleState_OnEvent(CVC_EVT_BATTERY_CRIT);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());
}

/** @verifies SD-02, SD-13 - a lost FZC or RZC heartbeat in LIMP gives SAFE_STOP */
void test_Heartbeat_loss_in_LIMP_is_SAFE_STOP(void)
{
    const uint16 comm[2] = { CVC_SIG_FZC_COMM_STATUS, CVC_SIG_RZC_COMM_STATUS };
    uint8 i;

    for (i = 0u; i < 2u; i++) {
        setUp();
        get_to_run();
        run_derating(50u, 2u);
        TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());
        mock_rte_signals[comm[i]] = CVC_COMM_TIMEOUT;
        run_vsm(13u);
        TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());
        run_vsm(1u);
        TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
    }
}

/** @verifies TSR-054, TSR-055 - no usable input gives SAFE_STOP in the same cycle, from every driving state */
void test_Driver_input_fault_is_SAFE_STOP(void)
{
    const uint16 input[2] = { CVC_SIG_DRIVER_INPUT_STEER_INPUT_STATUS, CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS };
    uint8 i;
    uint8 from;

    for (i = 0u; i < 2u; i++) {
        for (from = CVC_STATE_RUN; from <= CVC_STATE_LIMP; from++) {
            setUp();
            get_to_run();
            if (from != CVC_STATE_RUN) {
                run_derating((from == CVC_STATE_LIMP) ? 50u : 75u, 2u);
            }
            TEST_ASSERT_EQUAL_UINT8(from, Swc_VehicleState_GetState());
            mock_rte_signals[input[i]] = DRIVERINPUT_UNCONFIRMED;
            run_vsm(1u);
            TEST_ASSERT_EQUAL_UINT8(from, Swc_VehicleState_GetState());
            mock_rte_signals[input[i]] = DRIVERINPUT_FAULT;
            run_vsm(1u);
            TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
        }
    }
}

/** @verifies TSR-055 - one lost brake sensor gives DEGRADED and holds it */
void test_One_brake_sensor_lost_is_DEGRADED(void)
{
    get_to_run();
    mock_rte_signals[CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS] = DRIVERINPUT_ONE_CHANNEL;
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    run_vsm(1000u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
}

/** @verifies SD-14, TSR-053 - a faulty input blocks the start */
void test_INIT_waits_for_the_driver_input(void)
{
    const uint16 input[2] = { CVC_SIG_DRIVER_INPUT_STEER_INPUT_STATUS, CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS };
    uint8 i;

    for (i = 0u; i < 2u; i++) {
        setUp();
        mock_rte_signals[input[i]] = DRIVERINPUT_ONE_CHANNEL;
        Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_PASS);
        run_vsm(CVC_INIT_HOLD_CYCLES + 100u);
        TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
        mock_rte_signals[input[i]] = DRIVERINPUT_OK;
        run_vsm(2u);
        TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
    }
}

/* Torque asked and the RZC reports the motor off */
static void set_drive_lost(uint32 request)
{
    mock_rte_signals[CVC_SIG_TORQUE_REQUEST] = request;
    mock_rte_signals[CVC_SIG_PEDAL_POSITION] = 500u;
    mock_rte_signals[CVC_SIG_MOTOR_CURRENT_MOTOR_ENABLE] = 0u;
}

/** @verifies SD-07 - 5 cycles of torque asked and motor off give SAFE_STOP and a trouble code */
void test_Drive_lost_after_5_cycles(void)
{
    get_to_run();
    set_drive_lost(5u);
    run_vsm(4u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
    TEST_ASSERT_EQUAL_UINT8(CVC_DTC_DRIVE_LOST, mock_dem_event_id);
}

/** @verifies SD-07 - also from DEGRADED and LIMP */
void test_Drive_lost_from_DEGRADED_and_LIMP(void)
{
    get_to_run();
    run_derating(75u, 1u);
    set_drive_lost(40u);
    run_vsm(5u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());

    setUp();
    get_to_run();
    run_derating(50u, 2u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());
    set_drive_lost(30u);
    run_vsm(5u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SD-07 - a small request, an interrupted run or a stale Motor_Current is no drive loss */
void test_Drive_lost_needs_request_run_and_fresh_message(void)
{
    uint16 i;
    get_to_run();
    set_drive_lost(4u);
    run_vsm(50u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());

    set_drive_lost(50u);
    for (i = 0u; i < 10u; i++) {
        run_vsm(4u);
        mock_rte_signals[CVC_SIG_MOTOR_CURRENT_MOTOR_ENABLE] = 1u;
        run_vsm(1u);
        mock_rte_signals[CVC_SIG_MOTOR_CURRENT_MOTOR_ENABLE] = 0u;
    }
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_CURRENT] = COM_SIGNAL_QUALITY_TIMED_OUT;
    run_vsm(50u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SD-07 - cycles of the state before do not count */
void test_Drive_lost_counts_anew_after_a_state_change(void)
{
    get_to_run();
    set_drive_lost(50u);
    run_vsm(4u);
    run_derating(75u, 1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    run_vsm(3u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    run_vsm(2u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}

/** @verifies SD-08 - a lost Motor_Temperature is DEGRADED and holds it while lost */
void test_Temperature_lost_is_degraded(void)
{
    get_to_run();
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_TEMPERATURE] = COM_SIGNAL_QUALITY_TIMED_OUT;
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    run_vsm(100u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_DEGRADED, Swc_VehicleState_GetState());
    mock_com_rx_pdu_quality[CVC_COM_RX_MOTOR_TEMPERATURE] = COM_SIGNAL_QUALITY_FRESH;
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/* Self-test passed, hold over and heartbeats OK, but one blocking input is set */
static void expect_init_waits(uint16 rte_id, uint32 bad, uint32 good)
{
    setUp();
    mock_rte_signals[rte_id] = bad;
    get_to_run();
    run_vsm(400u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
    mock_rte_signals[rte_id] = good;
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SD-14 - an active fault holds INIT, it does not become SAFE_STOP */
void test_INIT_waits_while_a_fault_is_active(void)
{
    expect_init_waits(CVC_SIG_ESTOP_ACTIVE, 1u, 0u);
    expect_init_waits(CVC_SIG_PEDAL_FAULT, 1u, 0u);
    expect_init_waits(CVC_SIG_BRAKE_FAULT, 1u, 0u);
    expect_init_waits(CVC_SIG_STEERING_FAULT, 1u, 0u);
    expect_init_waits(CVC_SIG_MOTOR_FAULT_RZC, 1u, 0u);
    expect_init_waits(CVC_SIG_MOTOR_CUTOFF, 1u, 0u);
    expect_init_waits(CVC_SIG_BATTERY_STATUS, 0u, 2u);
    expect_init_waits(CVC_SIG_BATTERY_STATUS, 4u, 2u);
    expect_init_waits(CVC_SIG_MOTOR_TEMPERATURE_DERATING_PERCENT, 0u, 100u);
    expect_init_waits(CVC_SIG_SC_RELAY_KILL, 0u, 1u);
}

/** @verifies SD-14 - the relay counts as closed only from a received SC_Status */
void test_INIT_waits_for_a_received_SC_Status(void)
{
    mock_com_rx_pdu_quality[CVC_COM_RX_SC_STATUS] = COM_SIGNAL_QUALITY_TIMED_OUT;
    get_to_run();
    run_vsm(400u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
    mock_com_rx_pdu_quality[CVC_COM_RX_SC_STATUS] = COM_SIGNAL_QUALITY_FRESH;
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SD-14 - a zone fault bit of the FZC heartbeat also holds INIT */
void test_INIT_waits_for_the_heartbeat_fault_bits(void)
{
    mock_com_rx_values[CVC_COM_SIG_FZC_HEARTBEAT_FAULT_STATUS] = 2u;
    get_to_run();
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
    mock_com_rx_values[CVC_COM_SIG_FZC_HEARTBEAT_FAULT_STATUS] = 0u;
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SD-31 - a silent SC is SHUTDOWN in RUN, and a later "energised" does not open INIT */
void test_Silent_SC(void)
{
    get_to_run();
    mock_sc_silent = 1u;
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SHUTDOWN, Swc_VehicleState_GetState());

    setUp();
    mock_sc_silent = 1u;
    get_to_run();
    run_vsm(400u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_INIT, Swc_VehicleState_GetState());
}

static void expect_heartbeat_bit_stops(uint8 bits, uint8 dtc)
{
    setUp();
    get_to_run();
    mock_com_rx_values[CVC_COM_SIG_FZC_HEARTBEAT_FAULT_STATUS] = bits;
    run_vsm(2u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
    TEST_ASSERT_EQUAL_UINT8(dtc, mock_dem_event_id);
}

/** @verifies SD-09 - steering bit 0 and brake bit 1 count like the status message */
void test_Heartbeat_fault_bits_give_SAFE_STOP(void)
{
    expect_heartbeat_bit_stops(1u, CVC_DTC_STEERING_FAULT_RX);
    expect_heartbeat_bit_stops(2u, CVC_DTC_BRAKE_FAULT_RX);
}

/** @verifies SD-09 - the bits of a lost heartbeat are not read */
void test_Heartbeat_fault_bits_ignored_when_stale(void)
{
    get_to_run();
    mock_com_rx_pdu_quality[CVC_COM_RX_FZC_HEARTBEAT] = COM_SIGNAL_QUALITY_TIMED_OUT;
    mock_com_rx_values[CVC_COM_SIG_FZC_HEARTBEAT_FAULT_STATUS] = 3u;
    run_vsm(20u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

/** @verifies SWR-CVC-022 - one lost zone heartbeat: Com 60 ms plus 14 cycles make 200 ms */
void test_Heartbeat_loss_total_200ms(void)
{
    get_to_run();
    mock_rte_signals[CVC_SIG_FZC_COMM_STATUS] = CVC_COMM_TIMEOUT;
    run_vsm(13u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
    run_vsm(1u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
}


/* ==================================================================
 * Test runner
 * ================================================================== */

int main(void)
{
    UNITY_BEGIN();

    /* SWR-CVC-009: Init, INIT state, and INIT hold time */
    RUN_TEST(test_Init_starts_in_INIT_state);
    RUN_TEST(test_INIT_to_RUN_on_self_test_pass_heartbeats_ok);
    RUN_TEST(test_INIT_hold_blocks_early_transition);
    RUN_TEST(test_INIT_to_RUN_after_hold_period);
    RUN_TEST(test_INIT_to_SAFE_STOP_on_self_test_fail);

    /* SWR-CVC-010: RUN transitions */
    RUN_TEST(test_RUN_to_DEGRADED_on_single_pedal_fault);
    RUN_TEST(test_RUN_to_SAFE_STOP_on_single_CAN_timeout);
    RUN_TEST(test_RUN_to_SAFE_STOP_on_dual_pedal_fault);
    RUN_TEST(test_RUN_to_SAFE_STOP_on_estop);

    /* SWR-CVC-011: DEGRADED transitions */
    RUN_TEST(test_DEGRADED_to_RUN_on_fault_cleared);
    RUN_TEST(test_FAULT_CLEARED_blocked_by_motor_cutoff);
    RUN_TEST(test_FAULT_CLEARED_blocked_by_brake_fault);
    RUN_TEST(test_FAULT_CLEARED_blocked_by_steering_fault);
    RUN_TEST(test_FAULT_CLEARED_when_all_faults_zero);
    RUN_TEST(test_DEGRADED_to_SAFE_STOP_on_estop);
    RUN_TEST(test_DEGRADED_to_SAFE_STOP_on_CAN_timeout);

    /* SWR-CVC-012: LIMP transitions */
    RUN_TEST(test_LIMP_to_SAFE_STOP_on_estop);
    RUN_TEST(test_LIMP_has_no_way_back);

    /* SWR-CVC-013: SAFE_STOP and universal */
    RUN_TEST(test_SAFE_STOP_to_SHUTDOWN_on_vehicle_stopped);
    RUN_TEST(test_Any_to_SAFE_STOP_on_SC_kill);

    /* SWR-CVC-009: Defensive checks */
    RUN_TEST(test_Invalid_transition_rejected);

    /* SWR-CVC-010: BswM integration */
    RUN_TEST(test_BswM_called_on_valid_transition);

    /* SWR-CVC-009: RTE output */
    RUN_TEST(test_State_written_to_RTE_each_cycle);

    /* SWR-CVC-010: DTC reporting */
    RUN_TEST(test_Motor_cutoff_reports_DTC);
    RUN_TEST(test_Brake_fault_reports_DTC);
    RUN_TEST(test_Steering_fault_reports_DTC);

    /* --- HARDENED TESTS --- */

    /* SWR-CVC-009: Event boundary — out-of-range */
    RUN_TEST(test_OnEvent_boundary_event_at_count);
    RUN_TEST(test_OnEvent_boundary_event_max_uint8);

    /* SWR-CVC-009: E-stop override from various states */
    RUN_TEST(test_Estop_from_INIT_via_signal);
    RUN_TEST(test_Estop_from_LIMP_via_OnEvent);

    /* SWR-CVC-009: SC_KILL from various states */
    RUN_TEST(test_SC_KILL_from_DEGRADED);
    RUN_TEST(test_SC_KILL_from_LIMP);

    /* SWR-CVC-013: SC relay kill via MainFunction signal path */
    RUN_TEST(test_SC_kill_signal_triggers_shutdown);
    RUN_TEST(test_SC_kill_signal_zero_stays_run);
    RUN_TEST(test_SC_kill_signal_ignored_in_INIT);

    /* SWR-CVC-009: Terminal state — SHUTDOWN rejects all events */
    RUN_TEST(test_SHUTDOWN_rejects_all_events);

    /* SWR-CVC-009: Heartbeat guard on INIT->RUN transition */
    RUN_TEST(test_INIT_to_RUN_blocked_when_fzc_timeout);
    RUN_TEST(test_INIT_to_RUN_blocked_when_rzc_timeout);

    /* SWR-CVC-010: RTE failure and dual CAN timeout */
    RUN_TEST(test_MainFunction_rte_read_failure_no_crash);
    RUN_TEST(test_RUN_to_SAFE_STOP_on_dual_CAN_timeout);

    /* SWR-CVC-010/011: Subsystem fault state transitions */
    RUN_TEST(test_RUN_to_DEGRADED_on_motor_cutoff);
    RUN_TEST(test_RUN_to_SAFE_STOP_on_brake_fault);
    RUN_TEST(test_RUN_to_SAFE_STOP_on_steering_fault);
    RUN_TEST(test_DEGRADED_to_SAFE_STOP_on_motor_cutoff);

    /* SWR-CVC-013: SAFE_STOP recovery */
#ifdef CVC_SAFE_STOP_AUTO_RECOVERY
    RUN_TEST(test_SAFE_STOP_recovery_when_all_faults_clear);
    RUN_TEST(test_SAFE_STOP_no_recovery_when_fault_persists);
    RUN_TEST(test_SAFE_STOP_no_recovery_with_a_faulty_driver_input);
    RUN_TEST(test_SAFE_STOP_recovery_counter_resets_on_fault);
#else
    RUN_TEST(test_SAFE_STOP_never_returns_to_INIT);
    RUN_TEST(test_SAFE_STOP_to_SHUTDOWN_when_stopped_1s);
    RUN_TEST(test_SAFE_STOP_stays_while_turning_or_speed_unknown);
#endif

    /* SWR-CVC-010: Confirmation-read pattern (ISO 26262) */
    RUN_TEST(test_brake_fault_no_immediate_safe_stop);
    RUN_TEST(test_brake_fault_confirmed_after_threshold);
    RUN_TEST(test_brake_fault_clears_before_threshold);
    RUN_TEST(test_brake_fault_com_disagrees_no_transition);
    RUN_TEST(test_brake_fault_confirms_against_0x210_event);
    RUN_TEST(test_motor_status_timeout_blocks_fault_clear);
    RUN_TEST(test_motor_cutoff_confirmed_after_threshold);
    RUN_TEST(test_motor_cutoff_com_disagrees_no_transition);
    RUN_TEST(test_steering_fault_debounce_only);
    RUN_TEST(test_estop_immediate_no_debounce);

    /* SWR-CVC-009: INIT isolation — ConfirmFault suppressed during INIT */
    RUN_TEST(test_ConfirmFault_suppressed_during_INIT);
    RUN_TEST(test_INIT_to_RUN_resets_fault_counters);
    RUN_TEST(test_real_fault_after_RUN_fresh_confirmation);

    /* TSR-009: motor derating */
    RUN_TEST(test_Derating_75_is_degraded);
    RUN_TEST(test_Two_limp_causes_in_one_cycle_give_one_step);
    RUN_TEST(test_Derating_50_is_limp);
    RUN_TEST(test_Derating_0_is_safe_stop);
    RUN_TEST(test_Derating_ignored_when_message_timed_out);
    RUN_TEST(test_Derating_held_when_message_lost);
    RUN_TEST(test_Derating_held_when_frame_discarded);
    RUN_TEST(test_Derating_cleared_keeps_other_fault);

    /* SG-007: obstacle and lidar fault */
    RUN_TEST(test_Lidar_degrade_request_is_degraded);
    RUN_TEST(test_Lidar_message_lost_is_degraded);
    RUN_TEST(test_Lidar_message_corrupted_is_degraded);
    RUN_TEST(test_Cutoff_request_held_is_safe_stop);

    /* SDP-03 */
    RUN_TEST(test_Battery_critical_from_RUN_is_DEGRADED_first);
    RUN_TEST(test_Drive_lost_after_5_cycles);
    RUN_TEST(test_Drive_lost_from_DEGRADED_and_LIMP);
    RUN_TEST(test_Drive_lost_needs_request_run_and_fresh_message);
    RUN_TEST(test_Drive_lost_counts_anew_after_a_state_change);
    RUN_TEST(test_Temperature_lost_is_degraded);
    RUN_TEST(test_INIT_waits_while_a_fault_is_active);
    RUN_TEST(test_INIT_waits_for_a_received_SC_Status);
    RUN_TEST(test_INIT_waits_for_the_heartbeat_fault_bits);
    RUN_TEST(test_Heartbeat_fault_bits_give_SAFE_STOP);
    RUN_TEST(test_Heartbeat_fault_bits_ignored_when_stale);
    RUN_TEST(test_Heartbeat_loss_total_200ms);
    RUN_TEST(test_Heartbeat_loss_in_LIMP_is_SAFE_STOP);
    RUN_TEST(test_Driver_input_fault_is_SAFE_STOP);
    RUN_TEST(test_One_brake_sensor_lost_is_DEGRADED);
    RUN_TEST(test_INIT_waits_for_the_driver_input);
    RUN_TEST(test_Silent_SC);

    return UNITY_END();
}

/* ==================================================================
 * Source inclusion — link SWC under test directly into test binary
 * ================================================================== */

/* Prevent BSW headers from redefining types when source is included */
#define PLATFORM_TYPES_H
#define STD_TYPES_H
#define SWC_VEHICLESTATE_H
#define SWC_CVCCOM_H
#define SWC_DRIVERINPUT_H
#define CVC_CFG_H
#define RTE_H
#define BSWM_H
#define DEM_H
#define COM_H

#include "../src/Swc_VehicleState.c"
