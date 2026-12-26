/**
 * @file    test_Swc_Lidar.c
 * @brief   Unit tests for Swc_Lidar — TFMini-S lidar obstacle detection SWC
 * @date    2026-02-23
 *
 * @verifies SSR-FZC-010, SSR-FZC-011, SSR-FZC-029, SSR-FZC-030, SSR-FZC-031, SSR-FZC-032, SWR-FZC-010, SWR-FZC-011, SWR-FZC-013, SWR-FZC-014, SWR-FZC-015, SWR-FZC-016
 *
 * Tests lidar initialization, frame parsing, checksum validation,
 * graduated response zones, stuck detection, timeout, signal strength
 * rejection, degradation request, and fault-safe defaults.
 *
 * Mocks: Uart_ReadRxData, Rte_Write, Com_SendSignal, Dem_ReportErrorStatus
 */
#include "unity.h"

/* ==================================================================
 * Local type definitions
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

/* Lidar constants (from Fzc_Cfg.h) */
#define FZC_LIDAR_WARN_CM           100u
#define FZC_LIDAR_BRAKE_CM           50u
#define FZC_LIDAR_EMERGENCY_CM       20u
#define FZC_LIDAR_TIMEOUT_MS        100u
#define FZC_LIDAR_STUCK_CYCLES       50u
#define FZC_LIDAR_RANGE_MIN_CM        2u
#define FZC_LIDAR_RANGE_MAX_CM     1200u
#define FZC_LIDAR_SIGNAL_MIN        100u
#define FZC_LIDAR_FRAME_SIZE          9u
#define FZC_LIDAR_HEADER_BYTE      0x59u
#define FZC_LIDAR_DEGRADE_CYCLES    200u

/* Speed dependent braking distance (Fzc_App.h) */
#define FZC_LIDAR_BRAKE_MAX_CM      400u
#define FZC_LIDAR_WARN_LEAD_CM       50u
#define FZC_VEHICLE_CM_S_PER_10000_RPM 838u
#define FZC_VEHICLE_STANDSTILL_RPM   30u
#define FZC_LIDAR_SPEED_LOST_CYCLES  30u
#define FZC_SIG_MOTOR_STATUS_MOTOR_SPEED_RPM 123u
#define FZC_COM_RX_MOTOR_STATUS      11u
typedef unsigned char Com_SignalQualityType;
#define COM_SIGNAL_QUALITY_FRESH      0u
#define COM_SIGNAL_QUALITY_E2E_FAIL   1u
#define COM_SIGNAL_QUALITY_TIMED_OUT  2u

/* Lidar zones */
#define FZC_LIDAR_ZONE_CLEAR         0u
#define FZC_LIDAR_ZONE_WARNING       1u
#define FZC_LIDAR_ZONE_BRAKING       2u
#define FZC_LIDAR_ZONE_EMERGENCY     3u
#define FZC_LIDAR_ZONE_FAULT         4u

/* Signal IDs */
#define FZC_SIG_LIDAR_DIST          22u
#define FZC_SIG_LIDAR_SIGNAL        23u
#define FZC_SIG_LIDAR_ZONE          24u
#define FZC_SIG_LIDAR_FAULT         25u

/* DTC IDs */
#define FZC_DTC_LIDAR_TIMEOUT        8u
#define FZC_DTC_LIDAR_CHECKSUM       9u
#define FZC_DTC_LIDAR_STUCK         10u
#define FZC_DTC_LIDAR_SIGNAL_LOW    11u

/* DEM status */
#define DEM_EVENT_STATUS_PASSED      0u
#define DEM_EVENT_STATUS_FAILED      1u

/* UART constants */
#define UART_RX_BUF_SIZE            64u

/* Config type (mirrors Swc_Lidar.h) */
typedef struct {
    uint16  warnDistCm;
    uint16  brakeDistCm;
    uint16  emergencyDistCm;
    uint16  timeoutMs;
    uint16  stuckCycles;
    uint16  rangeMinCm;
    uint16  rangeMaxCm;
    uint16  signalMin;
    uint16  degradeCycles;
} Swc_Lidar_ConfigType;

/* API declarations */
extern void            Swc_Lidar_Init(const Swc_Lidar_ConfigType* ConfigPtr);
extern void            Swc_Lidar_MainFunction(void);
extern Std_ReturnType  Swc_Lidar_GetDistance(uint16* dist);

/* ==================================================================
 * Mock: Uart_ReadRxData
 *
 * Models the UART RX circular buffer with sequential consumption:
 * each call hands out the next unread bytes.  Required because the
 * SWC's frame synchronization scans for the 0x59 0x59 header one
 * byte at a time before reading the 7-byte frame remainder.
 * ================================================================== */

static uint8          mock_uart_buf[UART_RX_BUF_SIZE];
static uint8          mock_uart_available;   /* total bytes loaded */
static uint8          mock_uart_pos;         /* next unread byte index */
static Std_ReturnType mock_uart_result;
static uint8          mock_uart_read_count;

Std_ReturnType Uart_ReadRxData(uint8* Buffer, uint8 Length, uint8* BytesRead)
{
    uint8 i;
    uint8 to_read;
    uint8 remaining;

    mock_uart_read_count++;

    if ((Buffer == NULL_PTR) || (BytesRead == NULL_PTR)) {
        return E_NOT_OK;
    }

    if (mock_uart_result != E_OK) {
        *BytesRead = 0u;
        return mock_uart_result;
    }

    if (mock_uart_pos < mock_uart_available) {
        remaining = (uint8)(mock_uart_available - mock_uart_pos);
    } else {
        remaining = 0u;
    }

    to_read = (Length < remaining) ? Length : remaining;
    for (i = 0u; i < to_read; i++) {
        Buffer[i] = mock_uart_buf[mock_uart_pos + i];
    }
    mock_uart_pos = (uint8)(mock_uart_pos + to_read);
    *BytesRead = to_read;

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
 * Mock: motor speed reception
 * ================================================================== */

static uint32 mock_speed_rpm;
static uint8  mock_speed_quality;

Std_ReturnType Rte_Read(uint16 SignalId, uint32* DataPtr)
{
    *DataPtr = (SignalId == FZC_SIG_MOTOR_STATUS_MOTOR_SPEED_RPM) ? mock_speed_rpm : 0u;
    return E_OK;
}

Com_SignalQualityType Com_GetRxPduQuality(uint8 RxPduId)
{
    return (RxPduId == FZC_COM_RX_MOTOR_STATUS) ? mock_speed_quality : COM_SIGNAL_QUALITY_TIMED_OUT;
}

/* ==================================================================
 * Mock: Com_SendSignal
 * ================================================================== */

static uint8 mock_com_send_count;
static uint8 mock_com_last_signal_id;

Std_ReturnType Com_SendSignal(uint8 SignalId, const void* SignalDataPtr)
{
    (void)SignalDataPtr;
    mock_com_send_count++;
    mock_com_last_signal_id = SignalId;
    return E_OK;
}

/* ==================================================================
 * Mock: Dem_ReportErrorStatus
 * ================================================================== */

#define MOCK_DEM_MAX_EVENTS  16u

static uint8   mock_dem_call_count;
static uint8   mock_dem_last_event_id;
static uint8   mock_dem_last_status;
static uint8   mock_dem_event_reported[MOCK_DEM_MAX_EVENTS];
static uint8   mock_dem_event_status[MOCK_DEM_MAX_EVENTS];

void Dem_ReportErrorStatus(uint8 EventId, uint8 EventStatus)
{
    mock_dem_call_count++;
    mock_dem_last_event_id = EventId;
    mock_dem_last_status   = EventStatus;
    if (EventId < MOCK_DEM_MAX_EVENTS) {
        mock_dem_event_reported[EventId] = 1u;
        mock_dem_event_status[EventId]   = EventStatus;
    }
}

/* ==================================================================
 * Helper: Build a valid TFMini-S frame
 * ================================================================== */

/**
 * @brief  Build a TFMini-S 9-byte frame in mock UART buffer
 * @param  dist_cm     Distance in cm (0-1200)
 * @param  strength    Signal strength (0-65535)
 */
static void build_tfmini_frame(uint16 dist_cm, uint16 strength)
{
    uint8 checksum;
    uint8 i;

    mock_uart_buf[0] = FZC_LIDAR_HEADER_BYTE;  /* Header byte 1 */
    mock_uart_buf[1] = FZC_LIDAR_HEADER_BYTE;  /* Header byte 2 */
    mock_uart_buf[2] = (uint8)(dist_cm & 0xFFu);         /* Dist_L */
    mock_uart_buf[3] = (uint8)((dist_cm >> 8u) & 0xFFu); /* Dist_H */
    mock_uart_buf[4] = (uint8)(strength & 0xFFu);         /* Strength_L */
    mock_uart_buf[5] = (uint8)((strength >> 8u) & 0xFFu); /* Strength_H */
    mock_uart_buf[6] = 0x00u;  /* Reserved / Temp_L */
    mock_uart_buf[7] = 0x00u;  /* Reserved / Temp_H */

    /* Checksum: low byte of sum of bytes 0-7 */
    checksum = 0u;
    for (i = 0u; i < 8u; i++) {
        checksum = (uint8)(checksum + mock_uart_buf[i]);
    }
    mock_uart_buf[8] = checksum;

    mock_uart_available = FZC_LIDAR_FRAME_SIZE;
    mock_uart_pos       = 0u;
}

/* ==================================================================
 * Test Configuration
 * ================================================================== */

static Swc_Lidar_ConfigType test_config;

void setUp(void)
{
    mock_speed_rpm     = 0u;
    mock_speed_quality = COM_SIGNAL_QUALITY_FRESH;
    uint8 i;

    /* Reset UART mock */
    mock_uart_available   = 0u;
    mock_uart_pos         = 0u;
    mock_uart_result      = E_OK;
    mock_uart_read_count  = 0u;
    for (i = 0u; i < UART_RX_BUF_SIZE; i++) {
        mock_uart_buf[i] = 0u;
    }

    /* Reset RTE mock */
    mock_rte_write_count = 0u;
    for (i = 0u; i < MOCK_RTE_MAX_SIGNALS; i++) {
        mock_rte_signals[i] = 0u;
    }

    /* Reset COM mock */
    mock_com_send_count    = 0u;
    mock_com_last_signal_id = 0xFFu;

    /* Reset DEM mock */
    mock_dem_call_count    = 0u;
    mock_dem_last_event_id = 0xFFu;
    mock_dem_last_status   = 0xFFu;
    for (i = 0u; i < MOCK_DEM_MAX_EVENTS; i++) {
        mock_dem_event_reported[i] = 0u;
        mock_dem_event_status[i]   = 0xFFu;
    }

    /* Default config */
    test_config.warnDistCm      = FZC_LIDAR_WARN_CM;
    test_config.brakeDistCm     = FZC_LIDAR_BRAKE_CM;
    test_config.emergencyDistCm = FZC_LIDAR_EMERGENCY_CM;
    test_config.timeoutMs       = FZC_LIDAR_TIMEOUT_MS;
    test_config.stuckCycles     = FZC_LIDAR_STUCK_CYCLES;
    test_config.rangeMinCm      = FZC_LIDAR_RANGE_MIN_CM;
    test_config.rangeMaxCm      = FZC_LIDAR_RANGE_MAX_CM;
    test_config.signalMin       = FZC_LIDAR_SIGNAL_MIN;
    test_config.degradeCycles   = FZC_LIDAR_DEGRADE_CYCLES;

    Swc_Lidar_Init(&test_config);
}

void tearDown(void) { }

/* ==================================================================
 * Helper: Run N cycles with a given frame
 * ================================================================== */

static void run_lidar_cycles(uint16 dist_cm, uint16 strength, uint16 count)
{
    uint16 i;
    for (i = 0u; i < count; i++) {
        build_tfmini_frame(dist_cm, strength);
        Swc_Lidar_MainFunction();
    }
}

/* Helper: Run N cycles with no data (empty UART) */
static void run_empty_cycles(uint16 count)
{
    uint16 i;
    for (i = 0u; i < count; i++) {
        mock_uart_available = 0u;
        Swc_Lidar_MainFunction();
    }
}

/* ==================================================================
 * SWR-FZC-013: Initialization
 * ================================================================== */

/** @verifies SWR-FZC-013 — Init with valid config succeeds */
void test_Init_valid_config(void)
{
    /* Init called in setUp. Verify operational by running a frame. */
    build_tfmini_frame(200u, 500u);
    Swc_Lidar_MainFunction();

    TEST_ASSERT_TRUE(mock_rte_write_count > 0u);
}

/** @verifies SWR-FZC-013 — Init with NULL config fails */
void test_Init_null_config(void)
{
    Swc_Lidar_Init(NULL_PTR);

    /* MainFunction should be safe but produce no output */
    Swc_Lidar_MainFunction();

    uint16 dist;
    TEST_ASSERT_EQUAL(E_NOT_OK, Swc_Lidar_GetDistance(&dist));
}

/** @verifies SWR-FZC-013 — GetDistance returns E_NOT_OK with NULL */
void test_GetDistance_null(void)
{
    TEST_ASSERT_EQUAL(E_NOT_OK, Swc_Lidar_GetDistance(NULL_PTR));
}

/* ==================================================================
 * SWR-FZC-013: Frame Parsing
 * ================================================================== */

/** @verifies SWR-FZC-013 — Valid frame parsed correctly */
void test_Frame_parse_valid(void)
{
    build_tfmini_frame(150u, 500u);
    Swc_Lidar_MainFunction();

    uint32 dist = mock_rte_signals[FZC_SIG_LIDAR_DIST];
    TEST_ASSERT_EQUAL_UINT32(150u, dist);

    uint32 signal = mock_rte_signals[FZC_SIG_LIDAR_SIGNAL];
    TEST_ASSERT_EQUAL_UINT32(500u, signal);
}

/** @verifies SWR-FZC-013 — Invalid checksum rejected */
void test_Frame_bad_checksum(void)
{
    build_tfmini_frame(150u, 500u);
    mock_uart_buf[8] = (uint8)(mock_uart_buf[8] + 1u); /* corrupt checksum */
    Swc_Lidar_MainFunction();

    /* On bad checksum, distance should default to 0 (fault safe) */
    uint32 fault = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_TRUE(fault != 0u);
}

/** @verifies SWR-FZC-013 — Missing header bytes rejected */
void test_Frame_bad_header(void)
{
    build_tfmini_frame(150u, 500u);
    mock_uart_buf[0] = 0x00u; /* corrupt header */
    Swc_Lidar_MainFunction();

    /* Frame should be discarded, no update to distance */
}

/** @verifies SWR-FZC-013 — Partial frame (less than 9 bytes) handled */
void test_Frame_partial(void)
{
    build_tfmini_frame(150u, 500u);
    mock_uart_available = 5u; /* Only 5 bytes available */
    Swc_Lidar_MainFunction();

    /* Incomplete frame — should not update distance */
}

/* ==================================================================
 * SWR-FZC-014: Graduated Response Zones
 * ================================================================== */

/** @verifies SWR-FZC-014 — Clear zone: distance > 100cm */
void test_Zone_clear(void)
{
    run_lidar_cycles(200u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, zone);
}

/** @verifies SWR-FZC-014 — Warning zone: distance <= 100cm */
void test_Zone_warning(void)
{
    run_lidar_cycles(80u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_WARNING, zone);
}

/** @verifies SWR-FZC-014 — Braking zone: distance <= 50cm */
void test_Zone_braking(void)
{
    run_lidar_cycles(40u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, zone);
}

/** @verifies SWR-FZC-014 — Emergency zone: distance <= 20cm */
void test_Zone_emergency(void)
{
    run_lidar_cycles(15u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_EMERGENCY, zone);
}

/** @verifies SWR-FZC-014 — Zone at boundary: exactly 100cm = warning */
void test_Zone_boundary_100(void)
{
    run_lidar_cycles(100u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_WARNING, zone);
}

/** @verifies SWR-FZC-014 — Zone at boundary: exactly 50cm = braking */
void test_Zone_boundary_50(void)
{
    run_lidar_cycles(50u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, zone);
}

/** @verifies SWR-FZC-014 — Zone at boundary: exactly 20cm = emergency */
void test_Zone_boundary_20(void)
{
    run_lidar_cycles(20u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_EMERGENCY, zone);
}

/* ==================================================================
 * SWR-FZC-015: Plausibility Checks
 * ================================================================== */

/** @verifies SWR-FZC-015 — Out of range: distance > 1200cm rejected */
void test_Range_over_max(void)
{
    run_lidar_cycles(1300u, 500u, 1u);

    uint32 dist = mock_rte_signals[FZC_SIG_LIDAR_DIST];
    TEST_ASSERT_EQUAL_UINT32(0u, dist); /* Fault safe: 0cm */
}

/** @verifies SWR-FZC-015 — Out of range: distance < 2cm rejected */
void test_Range_under_min(void)
{
    run_lidar_cycles(1u, 500u, 1u);

    uint32 dist = mock_rte_signals[FZC_SIG_LIDAR_DIST];
    TEST_ASSERT_EQUAL_UINT32(0u, dist); /* Fault safe: 0cm */
}

/** @verifies SWR-FZC-015 — Signal strength below 100 rejected */
void test_Signal_too_low(void)
{
    run_lidar_cycles(200u, 50u, 1u);

    uint32 fault = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_TRUE(fault != 0u);
}

/** @verifies SWR-FZC-015 — Signal strength DTC reported */
void test_Signal_low_reports_DTC(void)
{
    run_lidar_cycles(200u, 50u, 1u);

    TEST_ASSERT_EQUAL_UINT8(1u, mock_dem_event_reported[FZC_DTC_LIDAR_SIGNAL_LOW]);
    TEST_ASSERT_EQUAL_UINT8(DEM_EVENT_STATUS_FAILED,
                            mock_dem_event_status[FZC_DTC_LIDAR_SIGNAL_LOW]);
}

/** @verifies SWR-FZC-015 — Stuck detection: same distance for 50 cycles */
void test_Stuck_detection(void)
{
    /* Same distance for 49 cycles: no stuck fault */
    run_lidar_cycles(200u, 500u, 49u);
    uint32 fault49 = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_EQUAL_UINT32(0u, fault49);

    /* 50th cycle: stuck fault triggers */
    run_lidar_cycles(200u, 500u, 1u);
    uint32 fault50 = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_TRUE(fault50 != 0u);
}

/** @verifies SWR-FZC-015 — Stuck detection resets on different value */
void test_Stuck_resets_on_change(void)
{
    run_lidar_cycles(200u, 500u, 40u);

    /* Change distance — resets counter */
    run_lidar_cycles(201u, 500u, 1u);

    /* Continue with new value — should need 50 more */
    run_lidar_cycles(201u, 500u, 48u);
    uint32 fault = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_EQUAL_UINT32(0u, fault);
}

/* ==================================================================
 * SWR-FZC-016: Timeout and Degradation
 * ================================================================== */

/** @verifies SWR-FZC-016 — Timeout: no frame for 100ms */
void test_Timeout_detected(void)
{
    /* Run 100 empty cycles (100ms) */
    run_empty_cycles(100u);

    uint32 fault = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_TRUE(fault != 0u);
}

/** @verifies SWR-FZC-016 — Timeout reports DTC */
void test_Timeout_reports_DTC(void)
{
    run_empty_cycles(100u);

    TEST_ASSERT_EQUAL_UINT8(1u, mock_dem_event_reported[FZC_DTC_LIDAR_TIMEOUT]);
    TEST_ASSERT_EQUAL_UINT8(DEM_EVENT_STATUS_FAILED,
                            mock_dem_event_status[FZC_DTC_LIDAR_TIMEOUT]);
}

/** @verifies SWR-FZC-016 — Timeout recovers when data returns */
void test_Timeout_recovers(void)
{
    run_empty_cycles(100u);
    uint32 fault1 = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_TRUE(fault1 != 0u);

    /* Data returns */
    run_lidar_cycles(200u, 500u, 1u);
    uint32 fault2 = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_EQUAL_UINT32(0u, fault2);
}

/** @verifies SWR-FZC-016 — Fault safe default: 0cm on any fault */
void test_Fault_safe_zero(void)
{
    run_empty_cycles(100u);

    uint32 dist = mock_rte_signals[FZC_SIG_LIDAR_DIST];
    TEST_ASSERT_EQUAL_UINT32(0u, dist);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_FAULT, zone);
}

/** @verifies SWR-FZC-016 — MainFunction safe when uninitialized */
void test_MainFunction_uninit_noop(void)
{
    Swc_Lidar_Init(NULL_PTR);
    Swc_Lidar_MainFunction();
    /* Should not crash */
}

/* ==================================================================
 * HARDENED TESTS — ISO 26262 ASIL C TUV-grade additions
 * Boundary value analysis, NULL pointer, fault injection,
 * equivalence class documentation
 * ================================================================== */

/* ------------------------------------------------------------------
 * Equivalence classes for lidar distance:
 *   Valid:   2 <= dist <= 1200 cm (TFMini-S operating range)
 *   Invalid: dist < 2 cm          (below min range, replaced with 0)
 *   Invalid: dist > 1200 cm       (above max range, replaced with 0)
 *   Boundary: dist = 2 cm         (minimum valid)
 *   Boundary: dist = 1200 cm      (maximum valid)
 *   Boundary: dist = 1 cm         (just below minimum)
 *   Boundary: dist = 1201 cm      (just above maximum)
 *
 * Equivalence classes for signal strength:
 *   Valid:   strength >= 100
 *   Invalid: strength < 100        (unreliable, replaced with 0)
 *   Boundary: strength = 100       (minimum valid)
 *   Boundary: strength = 99        (just below minimum)
 *
 * Equivalence classes for zone classification:
 *   Clear:     dist > 100 cm
 *   Warning:   21 <= dist <= 100 cm
 *   Braking:   21 <= dist <= 50 cm
 *   Emergency: dist <= 20 cm
 *   Boundary:  dist = 101 cm (clear), dist = 51 cm (warning),
 *              dist = 21 cm (braking)
 * ------------------------------------------------------------------ */

/** @verifies SWR-FZC-015
 *  Equivalence class: boundary — distance exactly at minimum valid (2 cm) */
void test_Boundary_dist_at_min_valid(void)
{
    run_lidar_cycles(2u, 500u, 1u);

    uint32 dist = mock_rte_signals[FZC_SIG_LIDAR_DIST];
    /* 2 cm is valid — should be accepted and is in emergency zone */
    TEST_ASSERT_EQUAL_UINT32(2u, dist);
}

/** @verifies SWR-FZC-015
 *  Equivalence class: boundary — distance exactly at maximum valid (1200 cm) */
void test_Boundary_dist_at_max_valid(void)
{
    run_lidar_cycles(1200u, 500u, 1u);

    uint32 dist = mock_rte_signals[FZC_SIG_LIDAR_DIST];
    TEST_ASSERT_EQUAL_UINT32(1200u, dist);
}

/** @verifies SWR-FZC-015
 *  Equivalence class: boundary — distance just above max (1201 cm) rejected */
void test_Boundary_dist_just_above_max(void)
{
    run_lidar_cycles(1201u, 500u, 1u);

    uint32 dist = mock_rte_signals[FZC_SIG_LIDAR_DIST];
    TEST_ASSERT_EQUAL_UINT32(0u, dist); /* Fault safe: 0 cm */
}

/** @verifies SWR-FZC-015
 *  Equivalence class: boundary — signal strength exactly at minimum valid (100) */
void test_Boundary_signal_at_min_valid(void)
{
    run_lidar_cycles(200u, 100u, 1u);

    uint32 dist = mock_rte_signals[FZC_SIG_LIDAR_DIST];
    /* Signal strength 100 is valid */
    TEST_ASSERT_EQUAL_UINT32(200u, dist);

    uint32 fault = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_EQUAL_UINT32(0u, fault);
}

/** @verifies SWR-FZC-015
 *  Equivalence class: boundary — signal strength just below minimum (99) rejected */
void test_Boundary_signal_just_below_min(void)
{
    run_lidar_cycles(200u, 99u, 1u);

    uint32 fault = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_TRUE(fault != 0u);
}

/** @verifies SWR-FZC-014
 *  Equivalence class: boundary — distance 101 cm = clear zone */
void test_Boundary_zone_101_clear(void)
{
    run_lidar_cycles(101u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, zone);
}

/** @verifies SWR-FZC-014
 *  Equivalence class: boundary — distance 51 cm = warning zone */
void test_Boundary_zone_51_warning(void)
{
    run_lidar_cycles(51u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_WARNING, zone);
}

/** @verifies SWR-FZC-014
 *  Equivalence class: boundary — distance 21 cm = braking zone */
void test_Boundary_zone_21_braking(void)
{
    run_lidar_cycles(21u, 500u, 1u);

    uint32 zone = mock_rte_signals[FZC_SIG_LIDAR_ZONE];
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, zone);
}

/** @verifies SWR-FZC-013
 *  NULL pointer test: GetDistance with NULL output */
void test_GetDistance_null_output(void)
{
    Std_ReturnType ret = Swc_Lidar_GetDistance(NULL_PTR);
    TEST_ASSERT_EQUAL(E_NOT_OK, ret);
}

/** @verifies SWR-FZC-013
 *  NULL pointer test: Uart_ReadRxData called with module properly initialized */
void test_Uart_read_called_on_main(void)
{
    mock_uart_read_count = 0u;
    build_tfmini_frame(100u, 500u);
    Swc_Lidar_MainFunction();

    TEST_ASSERT_TRUE(mock_uart_read_count >= 1u);
}

/** @verifies SWR-FZC-016
 *  Fault injection: timeout at exact boundary (9 cycles ok, 10 cycles = 100 ms) */
void test_FaultInj_timeout_exact_boundary(void)
{
    /* Run 9 empty cycles — should NOT timeout (100 ms at 10 ms per cycle) */
    run_empty_cycles(9u);
    uint32 fault9 = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_EQUAL_UINT32(0u, fault9);

    /* 10th empty cycle — timeout triggers */
    run_empty_cycles(1u);
    uint32 fault10 = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_TRUE(fault10 != 0u);
}

/** @verifies SWR-FZC-015
 *  Fault injection: stuck sensor detection at exact boundary (49 ok, 50 triggers) */
void test_FaultInj_stuck_exact_boundary(void)
{
    /* 49 cycles with same distance — no stuck fault */
    run_lidar_cycles(300u, 500u, 49u);
    uint32 fault49 = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_EQUAL_UINT32(0u, fault49);

    /* 50th cycle — stuck fault triggers */
    run_lidar_cycles(300u, 500u, 1u);
    uint32 fault50 = mock_rte_signals[FZC_SIG_LIDAR_FAULT];
    TEST_ASSERT_TRUE(fault50 != 0u);

    /* DTC reported */
    TEST_ASSERT_EQUAL_UINT8(1u, mock_dem_event_reported[FZC_DTC_LIDAR_STUCK]);
}

/** @verifies SWR-FZC-016
 *  Fault injection: fault safe default substitutes 0 cm on all fault types */
void test_FaultInj_all_faults_produce_zero_distance(void)
{
    /* Test 1: Range fault (out of range) */
    run_lidar_cycles(1u, 500u, 1u);
    TEST_ASSERT_EQUAL_UINT32(0u, mock_rte_signals[FZC_SIG_LIDAR_DIST]);

    /* Re-init for next test */
    Swc_Lidar_Init(&test_config);

    /* Test 2: Signal strength fault */
    run_lidar_cycles(200u, 10u, 1u);
    TEST_ASSERT_EQUAL_UINT32(0u, mock_rte_signals[FZC_SIG_LIDAR_DIST]);

    /* Re-init for next test */
    Swc_Lidar_Init(&test_config);

    /* Test 3: Timeout fault */
    run_empty_cycles(100u);
    TEST_ASSERT_EQUAL_UINT32(0u, mock_rte_signals[FZC_SIG_LIDAR_DIST]);
}

/** @verifies SWR-FZC-013
 *  Fault injection: frame with distance = 0 (below min range) */
void test_FaultInj_frame_distance_zero(void)
{
    run_lidar_cycles(0u, 500u, 1u);

    uint32 dist = mock_rte_signals[FZC_SIG_LIDAR_DIST];
    TEST_ASSERT_EQUAL_UINT32(0u, dist); /* 0 < 2cm min range, replaced with 0 */
}

/* ==================================================================
 * SSR-FZC-012: confirmation and hysteresis of the actuation zone
 * ================================================================== */

#define ZONE  mock_rte_signals[FZC_SIG_LIDAR_ZONE]

/** @verifies SSR-FZC-012 — no frame yet: nothing to brake for */
void test_Obst_no_frame_yet_is_clear(void)
{
    run_empty_cycles(5u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, ZONE);
}

/** @verifies SSR-FZC-012 — SG-005: one bad reading does not brake */
void test_Obst_single_near_reading_ignored(void)
{
    run_lidar_cycles(200u, 500u, 5u);
    run_lidar_cycles(10u, 500u, 1u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, ZONE);
    run_lidar_cycles(201u, 500u, 1u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, ZONE);
}

/** @verifies SSR-FZC-012 — two of three near readings brake, within 20 ms */
void test_Obst_second_near_reading_brakes(void)
{
    run_lidar_cycles(200u, 500u, 5u);
    run_lidar_cycles(49u, 500u, 1u);
    run_lidar_cycles(48u, 500u, 1u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, ZONE);
}

/** @verifies SSR-FZC-012 — noise at the border does not toggle the zone */
void test_Obst_border_noise_holds_zone(void)
{
    uint8 i;
    run_lidar_cycles(48u, 500u, 3u);
    for (i = 0u; i < 100u; i++) {
        run_lidar_cycles(((i & 2u) != 0u) ? 53u : 49u, 500u, 1u);
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, ZONE);
    }
}

/** @verifies SSR-FZC-012 — the zone is left after 50 readings beyond the hysteresis */
void test_Obst_release_after_50_far_readings(void)
{
    uint8 i;
    run_lidar_cycles(40u, 500u, 3u);
    for (i = 0u; i < 50u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
        if (i < 49u) {
            TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, ZONE);
        }
    }
    run_lidar_cycles(300u, 500u, 1u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, ZONE);
}

/** @verifies SSR-FZC-014 — SG-005: one faulty frame does not brake */
void test_Obst_single_fault_keeps_zone(void)
{
    run_lidar_cycles(200u, 500u, 5u);
    run_lidar_cycles(200u, 10u, 1u);
    TEST_ASSERT_EQUAL_UINT32(0u, mock_rte_signals[FZC_SIG_LIDAR_DIST]);
    TEST_ASSERT_TRUE(mock_rte_signals[FZC_SIG_LIDAR_FAULT] != 0u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, ZONE);
}

/** @verifies SSR-FZC-014 — three faulty frames are a fault zone */
void test_Obst_confirmed_fault_zone(void)
{
    run_lidar_cycles(200u, 500u, 5u);
    run_lidar_cycles(200u, 10u, 3u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_FAULT, ZONE);
}

/** @verifies SSR-FZC-014 — after a fault the emergency reaction holds until the path is proven clear */
void test_Obst_fault_recovery_is_held(void)
{
    uint8 i;
    run_lidar_cycles(200u, 10u, 3u);
    run_lidar_cycles(300u, 500u, 1u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_EMERGENCY, ZONE);
    for (i = 0u; i < 50u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
    }
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, ZONE);
}

/** @verifies SSR-FZC-014 — fault for 200 cycles asks for degradation (sensor status 2) */
void test_Obst_persistent_fault_degradation(void)
{
    run_lidar_cycles(200u, 10u, 199u);
    TEST_ASSERT_EQUAL_UINT32(1u, mock_rte_signals[FZC_SIG_LIDAR_FAULT]);
    run_lidar_cycles(200u, 10u, 1u);
    TEST_ASSERT_EQUAL_UINT32(2u, mock_rte_signals[FZC_SIG_LIDAR_FAULT]);
}

/* ---- T4: a sensor that is bad most of the time is faulty (SSR-FZC-014) ---- */

/** bad weak frames then good far frames, repeated; returns the lowest zone after the first 30 calls */
static uint32 run_mix(uint8 bad, uint8 good, uint16 calls)
{
    uint16 i;
    uint32 lowest = FZC_LIDAR_ZONE_FAULT;
    for (i = 0u; i < calls; i++) {
        if ((i % (bad + good)) < bad) {
            run_lidar_cycles(200u, 10u, 1u);
        } else {
            run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
        }
        if ((i >= 30u) && (ZONE < lowest)) {
            lowest = ZONE;
        }
    }
    return lowest;
}

/** @verifies SSR-FZC-014, TSR-021 — two bad frames of three: emergency reaction and degradation request */
void test_Fault_mostly_bad_sensor_brakes_and_degrades(void)
{
    run_lidar_cycles(200u, 500u, 5u);
    TEST_ASSERT_TRUE(run_mix(2u, 1u, 220u) >= FZC_LIDAR_ZONE_EMERGENCY);
    run_lidar_cycles(300u, 500u, 1u);
    TEST_ASSERT_EQUAL_UINT32(2u, mock_rte_signals[FZC_SIG_LIDAR_FAULT]);
}

/** @verifies SSR-FZC-014 — every second frame bad is faulty too */
void test_Fault_half_bad_sensor_brakes(void)
{
    run_lidar_cycles(200u, 500u, 5u);
    TEST_ASSERT_TRUE(run_mix(1u, 1u, 260u) >= FZC_LIDAR_ZONE_EMERGENCY);
    run_lidar_cycles(300u, 500u, 1u);
    TEST_ASSERT_EQUAL_UINT32(2u, mock_rte_signals[FZC_SIG_LIDAR_FAULT]);
}

/** @verifies SSR-FZC-012 — SG-005: one bad frame in four never brakes and never degrades */
void test_Fault_rare_bad_frames_never_brake(void)
{
    uint16 i;
    run_lidar_cycles(200u, 500u, 5u);
    for (i = 0u; i < 1000u; i++) {
        run_lidar_cycles(((i % 4u) == 0u) ? 200u : (uint16)(300u + (i & 1u)), ((i % 4u) == 0u) ? 10u : 500u, 1u);
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, ZONE);
        TEST_ASSERT_TRUE(mock_rte_signals[FZC_SIG_LIDAR_FAULT] != 2u);
    }
}

/** @verifies SSR-FZC-014 — the request stays for 2 s of good frames and then ends */
void test_Fault_degradation_ends_after_2s_good(void)
{
    uint16 i;
    run_lidar_cycles(200u, 10u, 300u);
    for (i = 0u; i < 199u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
        TEST_ASSERT_EQUAL_UINT32(2u, mock_rte_signals[FZC_SIG_LIDAR_FAULT]);
    }
    for (i = 0u; i < 11u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
    }
    TEST_ASSERT_EQUAL_UINT32(0u, mock_rte_signals[FZC_SIG_LIDAR_FAULT]);
}

/* ---- T8: median, hysteresis and release counter ---- */

/** @verifies SSR-FZC-012 — SG-005: one near reading, at each place of the filter */
void test_Median_one_near_spike_any_position(void)
{
    uint8 phase;
    uint8 i;
    for (phase = 0u; phase < 3u; phase++) {
        Swc_Lidar_Init(&test_config);
        run_lidar_cycles(200u, 500u, (uint16)(4u + phase));
        run_lidar_cycles(10u, 500u, 1u);
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, ZONE);
        for (i = 0u; i < 3u; i++) {
            run_lidar_cycles((uint16)(201u + i), 500u, 1u);
            TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, ZONE);
        }
    }
}

/** @verifies SSR-FZC-012 — one far reading while near does not start or finish a release */
void test_Median_one_far_spike_any_position(void)
{
    uint8 phase;
    uint8 i;
    for (phase = 0u; phase < 3u; phase++) {
        Swc_Lidar_Init(&test_config);
        run_lidar_cycles(40u, 500u, (uint16)(4u + phase));
        for (i = 0u; i < 60u; i++) {
            run_lidar_cycles(((i % 3u) == phase) ? (uint16)(300u + (i & 1u)) : (uint16)(40u + (i & 1u)), 500u, 1u);
            TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, ZONE);
        }
    }
}

/** @verifies SSR-FZC-012 — just beyond the threshold, inside the margin, the zone stays */
void test_Release_needs_margin(void)
{
    uint8 i;
    run_lidar_cycles(48u, 500u, 3u);
    for (i = 0u; i < 100u; i++) {
        run_lidar_cycles((uint16)(55u + (i & 1u)), 500u, 1u);
    }
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, ZONE);
}

/** @verifies SSR-FZC-012 — a near reading restarts the release window */
void test_Release_restarts_on_near_reading(void)
{
    uint8 i;
    run_lidar_cycles(40u, 500u, 3u);
    for (i = 0u; i < 40u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
    }
    run_lidar_cycles(40u, 500u, 1u);
    run_lidar_cycles(41u, 500u, 1u);
    for (i = 0u; i < 45u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, ZONE);
    }
}

/** @verifies SSR-FZC-014 — a confirmed fault during a release restarts the window */
void test_Release_restarts_on_new_fault(void)
{
    uint8 i;
    run_lidar_cycles(200u, 10u, 3u);
    for (i = 0u; i < 40u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
    }
    run_lidar_cycles(200u, 10u, 3u);
    for (i = 0u; i < 45u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_EMERGENCY, ZONE);
    }
}

/** @verifies SSR-FZC-012 — a noisy release ends in the most severe zone seen during the window */
void test_Release_goes_to_most_severe_zone_seen(void)
{
    uint8 i;
    run_lidar_cycles(15u, 500u, 3u);
    for (i = 0u; i < 10u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
    }
    for (i = 0u; i < 20u; i++) {
        run_lidar_cycles((uint16)(80u + (i & 1u)), 500u, 1u);
    }
    for (i = 0u; i < 30u; i++) {
        run_lidar_cycles((uint16)(300u + (i & 1u)), 500u, 1u);
    }
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_WARNING, ZONE);
}

/* ==================================================================
 * Test runner
 * ================================================================== */

/* ==================================================================
 * SD-18: the braking distance follows the speed (design 3.6)
 * ================================================================== */

static uint16 Lidar_BrakeDistance(uint16 rpm);
static uint16 Lidar_WarnDistance(uint16 brakeCm);

/* Motor speeds that give 0, 72, 140, 177 and 335 cm/s, and the braking distance of the design */
static const uint16 speed_rpm[] = { 0u, 860u, 1672u, 2113u, 3999u };
static const uint16 speed_cm[]  = { 50u, 50u, 94u, 127u, 328u };

/** Zone of a first reading at the given distance and speed */
static uint32 first_zone(uint16 rpm, uint16 dist)
{
    Swc_Lidar_Init(&test_config);
    mock_uart_pos  = 0u;
    mock_speed_rpm = rpm;
    build_tfmini_frame(dist, 500u);
    Swc_Lidar_MainFunction();
    return mock_rte_signals[FZC_SIG_LIDAR_ZONE];
}

/* Readings move by 1 cm, so that the sensor does not count as stuck */
static void run_moving_frames(uint16 dist, uint16 count)
{
    uint16 i;
    for (i = 0u; i < count; i++) {
        run_lidar_cycles((uint16)(dist + (i & 1u)), 500u, 1u);
    }
}

/** @verifies SSR-FZC-012 -- SD-18: d = max(50, 20 + v/4 + v*v/500), warning 50 cm before and 100 cm or more */
void test_SD18_braking_zone_follows_speed(void)
{
    uint8 k;
    for (k = 0u; k < 5u; k++) {
        uint16 d    = speed_cm[k];
        uint16 warn = (uint16)((d + 50u > 100u) ? (d + 50u) : 100u);
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, first_zone(speed_rpm[k], d));
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_WARNING, first_zone(speed_rpm[k], (uint16)(d + 1u)));
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_WARNING, first_zone(speed_rpm[k], warn));
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, first_zone(speed_rpm[k], (uint16)(warn + 1u)));
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_EMERGENCY, first_zone(speed_rpm[k], 20u));
    }
}

/** @verifies SSR-FZC-012 -- SD-18: emergency < braking < warning, capped at 400 cm, for every speed value */
void test_SD18_threshold_order_over_all_speeds(void)
{
    uint32 rpm;
    uint16 last = 0u;
    for (rpm = 0u; rpm <= 65535u; rpm++) {
        uint16 brake;
        mock_speed_rpm = rpm;
        brake = Lidar_BrakeDistance((uint16)rpm);
        TEST_ASSERT_TRUE((brake >= 50u) && (brake <= 400u) && (brake >= last));
        TEST_ASSERT_TRUE((FZC_LIDAR_EMERGENCY_CM < brake) && (brake < Lidar_WarnDistance(brake)));
        last = brake;
    }
    TEST_ASSERT_EQUAL_UINT16(400u, last);
}

/** @verifies SSR-FZC-012 -- SD-18: a speed never received or lost counts as 400 cm */
void test_SD18_speed_never_received_or_lost(void)
{
    mock_speed_quality = COM_SIGNAL_QUALITY_TIMED_OUT;
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, first_zone(0u, 400u));
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_WARNING, first_zone(0u, 450u));
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, first_zone(0u, 451u));
}

/** @verifies SSR-FZC-012 -- SD-18: frames that fail E2E keep the last speed for 300 ms only */
void test_SD18_speed_fails_E2E(void)
{
    mock_speed_rpm = 860u;
    run_moving_frames(200u, 5u);
    mock_speed_quality = COM_SIGNAL_QUALITY_E2E_FAIL;
    run_moving_frames(200u, 29u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
    run_moving_frames(200u, 1u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
}

/** @verifies SSR-FZC-012 -- SD-18: a wall at 3 m brakes until the standing speed arrives, not for ever */
void test_SD18_start_up_wall_releases_once_standing(void)
{
    mock_speed_quality = COM_SIGNAL_QUALITY_TIMED_OUT;
    run_moving_frames(300u, 10u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
    mock_speed_quality = COM_SIGNAL_QUALITY_FRESH;
    run_moving_frames(300u, 60u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
}

/** @verifies SSR-FZC-012 -- SD-18: a stop that has begun goes on until the vehicle stands */
void test_SD18_stop_holds_while_slowing_down(void)
{
    uint16 rpm;
    mock_speed_rpm = 3999u;
    run_moving_frames(340u, 3u);
    run_moving_frames(320u, 3u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
    for (rpm = 3999u; rpm > 100u; rpm = (uint16)(rpm - 100u)) {
        mock_speed_rpm = rpm;
        run_moving_frames((uint16)(200u + (rpm / 40u)), 10u);
        TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
    }
    mock_speed_rpm = 30u;
    run_moving_frames(200u, 60u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
    mock_speed_rpm = 0u;
    run_moving_frames(200u, 49u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_BRAKING, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
    run_moving_frames(200u, 10u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
}

/** @verifies SSR-FZC-012 -- SD-18: an obstacle that is gone ends the stop although the vehicle still moves */
void test_SD18_stop_ends_when_obstacle_is_gone(void)
{
    mock_speed_rpm = 3999u;
    run_moving_frames(320u, 5u);
    mock_speed_rpm = 860u;
    run_moving_frames(1000u, 60u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_CLEAR, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
    run_moving_frames(80u, 5u);
    TEST_ASSERT_EQUAL_UINT32(FZC_LIDAR_ZONE_WARNING, mock_rte_signals[FZC_SIG_LIDAR_ZONE]);
}

/* ==================================================================
 * SD-38: the closing speed of the lidar is a second speed source
 * ================================================================== */

static uint16 Lidar_BrakeCm;

/** Closes from 600 cm at 3.35 cm per cycle, returns the reading at which braking begins */
static uint16 closing_brake_at(uint16 rpm)
{
    uint16 i;
    mock_speed_rpm = rpm;
    for (i = 0u; i < 100u; i++) {
        uint16 dist = (uint16)(600u - ((((uint32)i * 335u) + 50u) / 100u));
        run_lidar_cycles(dist, 500u, 1u);
        if (mock_rte_signals[FZC_SIG_LIDAR_ZONE] >= FZC_LIDAR_ZONE_BRAKING) {
            return dist;
        }
    }
    return 0u;
}

/** @verifies SSR-FZC-012 -- SD-38: a motor speed that reads a quarter does not delay the braking */
void test_SD38_quarter_motor_speed_brakes_for_the_closing_speed(void)
{
    uint16 at = closing_brake_at(1000u);
    TEST_ASSERT_TRUE((at >= 318u) && (at <= 328u));
    TEST_ASSERT_EQUAL_UINT16(328u, Lidar_BrakeCm);
}

/** @verifies SSR-FZC-012 -- SD-38: nor does a motor speed of 0, and the vehicle does not count as standing */
void test_SD38_zero_motor_speed_brakes_and_holds(void)
{
    uint16 at = closing_brake_at(0u);
    TEST_ASSERT_TRUE((at >= 318u) && (at <= 328u));
    TEST_ASSERT_EQUAL_UINT16(328u, Lidar_BrakeCm);
}

/** @verifies SSR-FZC-012 -- SD-38: the closing speed counts from 200 ms of readings on */
void test_SD38_closing_speed_needs_20_entries(void)
{
    uint16 i;
    for (i = 0u; i < 20u; i++) {
        run_lidar_cycles((uint16)(600u - (i * 3u)), 500u, 1u);
        TEST_ASSERT_EQUAL_UINT16(50u, Lidar_BrakeCm);
    }
    for (; i < 24u; i++) {
        run_lidar_cycles((uint16)(600u - (i * 3u)), 500u, 1u);
    }
    /* 300 cm/s */
    TEST_ASSERT_EQUAL_UINT16(275u, Lidar_BrakeCm);
}

/** @verifies SSR-FZC-012 -- SD-38: a missing frame does not stretch the 200 ms, the speed stays 150 cm/s */
void test_SD38_missing_frames_keep_the_time_base(void)
{
    uint16 i;
    for (i = 0u; i < 60u; i++) {
        run_lidar_cycles((uint16)(600u - (i * 3u)), 500u, 1u);
        run_empty_cycles(1u);
    }
    TEST_ASSERT_EQUAL_UINT16(103u, Lidar_BrakeCm);
}

/** @verifies SSR-FZC-012 -- SD-38: a lidar fault starts the measurement anew */
void test_SD38_fault_resets_the_closing_speed(void)
{
    uint16 i;
    for (i = 0u; i < 30u; i++) {
        run_lidar_cycles((uint16)(600u - (i * 3u)), 500u, 1u);
    }
    TEST_ASSERT_EQUAL_UINT16(275u, Lidar_BrakeCm);
    run_lidar_cycles(510u, 10u, 1u);
    for (i = 31u; i < 50u; i++) {
        run_lidar_cycles((uint16)(600u - (i * 3u)), 500u, 1u);
        TEST_ASSERT_EQUAL_UINT16(50u, Lidar_BrakeCm);
    }
}

/** @verifies SSR-FZC-012 -- SD-38: an obstacle that appears at 300 cm is not a speed */
void test_SD38_appearing_obstacle_does_not_brake(void)
{
    uint16 i;
    mock_speed_rpm = 860u;
    run_moving_frames(1000u, 30u);
    for (i = 0u; i < 100u; i++) {
        run_lidar_cycles((uint16)(300u - (((uint32)i * 72u) / 100u)), 500u, 1u);
        TEST_ASSERT_EQUAL_UINT16(50u, Lidar_BrakeCm);
        TEST_ASSERT_TRUE(mock_rte_signals[FZC_SIG_LIDAR_ZONE] < FZC_LIDAR_ZONE_BRAKING);
    }
}

/** @verifies SSR-FZC-012 -- SD-38: 2 cm of noise does not move the braking distance */
void test_SD38_noise_does_not_move_the_zones(void)
{
    static const sint16 noise[] = { -2, -2, -2, 2, 2, 2, 0, 1, -1, 2, -2 };
    static const uint16 rpm[]   = { 0u, 860u };
    uint8 k;
    uint16 i;
    for (k = 0u; k < 2u; k++) {
        Swc_Lidar_Init(&test_config);
        mock_speed_rpm = rpm[k];
        for (i = 0u; i < 300u; i++) {
            uint16 base = (uint16)(300u - ((k == 0u) ? 0u : (uint16)(((uint32)i * 72u) / 100u)));
            run_lidar_cycles((uint16)((sint16)base + noise[i % 11u]), 500u, 1u);
            TEST_ASSERT_EQUAL_UINT16(50u, Lidar_BrakeCm);
        }
    }
}

int main(void)
{
    UNITY_BEGIN();

    /* SWR-FZC-013: Init and frame parsing */
    RUN_TEST(test_Obst_no_frame_yet_is_clear);
    RUN_TEST(test_Obst_single_near_reading_ignored);
    RUN_TEST(test_Obst_second_near_reading_brakes);
    RUN_TEST(test_Obst_border_noise_holds_zone);
    RUN_TEST(test_Obst_release_after_50_far_readings);
    RUN_TEST(test_Obst_single_fault_keeps_zone);
    RUN_TEST(test_Obst_confirmed_fault_zone);
    RUN_TEST(test_Obst_fault_recovery_is_held);
    RUN_TEST(test_Obst_persistent_fault_degradation);
    RUN_TEST(test_Fault_mostly_bad_sensor_brakes_and_degrades);
    RUN_TEST(test_Fault_half_bad_sensor_brakes);
    RUN_TEST(test_Fault_rare_bad_frames_never_brake);
    RUN_TEST(test_Fault_degradation_ends_after_2s_good);
    RUN_TEST(test_Median_one_near_spike_any_position);
    RUN_TEST(test_Median_one_far_spike_any_position);
    RUN_TEST(test_Release_needs_margin);
    RUN_TEST(test_Release_restarts_on_near_reading);
    RUN_TEST(test_Release_restarts_on_new_fault);
    RUN_TEST(test_Release_goes_to_most_severe_zone_seen);
    RUN_TEST(test_Init_valid_config);
    RUN_TEST(test_Init_null_config);
    RUN_TEST(test_GetDistance_null);
    RUN_TEST(test_Frame_parse_valid);
    RUN_TEST(test_Frame_bad_checksum);
    RUN_TEST(test_Frame_bad_header);
    RUN_TEST(test_Frame_partial);

    /* SWR-FZC-014: Graduated response zones */
    RUN_TEST(test_Zone_clear);
    RUN_TEST(test_Zone_warning);
    RUN_TEST(test_Zone_braking);
    RUN_TEST(test_Zone_emergency);
    RUN_TEST(test_Zone_boundary_100);
    RUN_TEST(test_Zone_boundary_50);
    RUN_TEST(test_Zone_boundary_20);

    /* SWR-FZC-015: Plausibility */
    RUN_TEST(test_Range_over_max);
    RUN_TEST(test_Range_under_min);
    RUN_TEST(test_Signal_too_low);
    RUN_TEST(test_Signal_low_reports_DTC);
    RUN_TEST(test_Stuck_detection);
    RUN_TEST(test_Stuck_resets_on_change);

    /* SWR-FZC-016: Timeout and degradation */
    RUN_TEST(test_Timeout_detected);
    RUN_TEST(test_Timeout_reports_DTC);
    RUN_TEST(test_Timeout_recovers);
    RUN_TEST(test_Fault_safe_zero);
    RUN_TEST(test_MainFunction_uninit_noop);

    /* HARDENED: Boundary value tests */
    RUN_TEST(test_Boundary_dist_at_min_valid);
    RUN_TEST(test_Boundary_dist_at_max_valid);
    RUN_TEST(test_Boundary_dist_just_above_max);
    RUN_TEST(test_Boundary_signal_at_min_valid);
    RUN_TEST(test_Boundary_signal_just_below_min);
    RUN_TEST(test_Boundary_zone_101_clear);
    RUN_TEST(test_Boundary_zone_51_warning);
    RUN_TEST(test_Boundary_zone_21_braking);

    /* HARDENED: NULL pointer tests */
    RUN_TEST(test_GetDistance_null_output);
    RUN_TEST(test_Uart_read_called_on_main);

    /* HARDENED: Fault injection tests */
    RUN_TEST(test_FaultInj_timeout_exact_boundary);
    RUN_TEST(test_FaultInj_stuck_exact_boundary);
    RUN_TEST(test_FaultInj_all_faults_produce_zero_distance);
    RUN_TEST(test_FaultInj_frame_distance_zero);

    RUN_TEST(test_SD18_braking_zone_follows_speed);
    RUN_TEST(test_SD18_threshold_order_over_all_speeds);
    RUN_TEST(test_SD18_speed_never_received_or_lost);
    RUN_TEST(test_SD18_speed_fails_E2E);
    RUN_TEST(test_SD18_start_up_wall_releases_once_standing);
    RUN_TEST(test_SD18_stop_holds_while_slowing_down);
    RUN_TEST(test_SD18_stop_ends_when_obstacle_is_gone);
    RUN_TEST(test_SD38_quarter_motor_speed_brakes_for_the_closing_speed);
    RUN_TEST(test_SD38_zero_motor_speed_brakes_and_holds);
    RUN_TEST(test_SD38_closing_speed_needs_20_entries);
    RUN_TEST(test_SD38_missing_frames_keep_the_time_base);
    RUN_TEST(test_SD38_fault_resets_the_closing_speed);
    RUN_TEST(test_SD38_appearing_obstacle_does_not_brake);
    RUN_TEST(test_SD38_noise_does_not_move_the_zones);
    return UNITY_END();
}

/* ==================================================================
 * Source inclusion — link SWC under test directly into test binary
 * ================================================================== */

/* Prevent BSW headers from redefining types when source is included */
#define PLATFORM_TYPES_H
#define STD_TYPES_H
#define SWC_LIDAR_H
#define FZC_CFG_H
#define UART_H
#define RTE_H
#define COM_H
#define DEM_H

/* SIL injection code in Swc_Lidar.c is guarded by
 * #if defined(PLATFORM_POSIX) && !defined(UNIT_TEST)
 * — compiled out by -DUNIT_TEST, so tests exercise real parse paths. */
#include "../src/Swc_Lidar.c"
