/** @file test_fzc_dtc_asild.c -- a runtime fault of the FZC, just long enough to be detected, reaches 0x500
 *  @verifies SWR-BSW-017, SWR-BSW-018 */
#include "unity.h"
#include "Std_Types.h"
#include "Fzc_Cfg.h"
#include "Swc_Brake.h"
#include "Swc_Steering.h"
#include "Swc_Lidar.h"
#include "Swc_FzcSafety.h"
#include "Swc_FzcCanMonitor.h"
#include "Com.h"
#include "Rte.h"
#include "IoHwAb.h"
#include "Pwm.h"
#include "Dio.h"
#include "Uart.h"
#include "Can.h"
#include "WdgM.h"

#include "../../cvc/test/cvc_dem_bus.h"

#include "../src/Swc_Brake.c"
#include "../src/Swc_Steering.c"
#include "../src/Swc_Lidar.c"
#include "../src/Swc_FzcSafety.c"
#include "../src/Swc_FzcCanMonitor.c"

static uint32 sig[256];
static Com_SignalQualityType quality;
static uint16 pwm_duty[8];
static sint32 brake_stuck_at;       /* -1: the servo follows the command */
static Std_ReturnType spi_result;
static sint16 angle_offset_deg;
static uint8 frame[9];
static uint8 frame_left;
static uint8 can_tec;

Std_ReturnType Rte_Read(Rte_SignalIdType id, uint32* p)
{
    if ((id == FZC_SIG_BRAKE_COMMAND_E_2_E_ALIVE_COUNTER) || (id == FZC_SIG_STEER_COMMAND_E_2_E_ALIVE_COUNTER)) {
        sig[id] = (sig[id] + 1u) & 0x0Fu;
    }
    *p = sig[id];
    return E_OK;
}
Std_ReturnType Rte_Write(Rte_SignalIdType id, uint32 v) { sig[id] = v; return E_OK; }
Com_SignalQualityType Com_GetRxPduQuality(PduIdType id) { (void)id; return quality; }
void Pwm_SetDutyCycle(uint8 ch, uint16 duty) { pwm_duty[ch & 7u] = duty; }
void Dio_WriteChannel(uint8 ch, uint8 level) { (void)ch; (void)level; }
Std_ReturnType IoHwAb_ReadBrakePosition(uint16* p)
{
    *p = (brake_stuck_at < 0) ? (uint16)(pwm_duty[2] * 10u) : (uint16)brake_stuck_at;
    return E_OK;
}
Std_ReturnType IoHwAb_ReadSteeringAngle(uint16* p)
{
    sint16 deg = 0;
    (void)Swc_Steering_GetAngle(&deg);
    *p = (uint16)((((sint32)deg + angle_offset_deg + 45) * 16383) / 90);
    return spi_result;
}
Std_ReturnType Uart_ReadRxData(uint8* buf, uint8 len, uint8* got)
{
    uint8 i;
    uint8 n = (len < frame_left) ? len : frame_left;
    for (i = 0u; i < n; i++) {
        buf[i] = frame[(9u - frame_left) + i];
    }
    frame_left = (uint8)(frame_left - n);
    *got = n;
    return E_OK;
}
void WdgM_SetTriggerCondition(boolean c) { (void)c; }
Can_StateType Can_GetControllerMode(uint8 c) { (void)c; return CAN_CS_STARTED; }
Std_ReturnType Can_GetErrorCounters(uint8 c, uint8* tec, uint8* rec) { (void)c; *tec = can_tec; *rec = 0u; return E_OK; }

static const Swc_Brake_ConfigType brake_cfg = {
    .autoTimeoutMs = FZC_BRAKE_AUTO_TIMEOUT_MS, .pwmFaultThreshold = FZC_BRAKE_PWM_FAULT_THRESH,
    .faultDebounce = FZC_BRAKE_FAULT_DEBOUNCE, .latchClearCycles = FZC_BRAKE_LATCH_CLEAR_CYCLES,
    .cutoffRepeatCount = FZC_BRAKE_CUTOFF_REPEAT_COUNT };
static const Swc_Steering_ConfigType steer_cfg = {
    .plausThreshold = FZC_STEER_PLAUS_THRESHOLD_DEG, .plausDebounce = FZC_STEER_PLAUS_DEBOUNCE,
    .rateLimitDeg10ms = FZC_STEER_RATE_LIMIT_DEG_10MS, .cmdTimeoutMs = FZC_STEER_CMD_TIMEOUT_MS,
    .rtcRateDegS = FZC_STEER_RTC_RATE_DEG_S, .latchClearCycles = FZC_STEER_LATCH_CLEAR_CYCLES };
static const Swc_Lidar_ConfigType lidar_cfg = {
    .warnDistCm = FZC_LIDAR_WARN_CM, .brakeDistCm = FZC_LIDAR_BRAKE_CM, .emergencyDistCm = FZC_LIDAR_EMERGENCY_CM,
    .timeoutMs = FZC_LIDAR_TIMEOUT_MS, .stuckCycles = FZC_LIDAR_STUCK_CYCLES, .rangeMinCm = FZC_LIDAR_RANGE_MIN_CM,
    .rangeMaxCm = FZC_LIDAR_RANGE_MAX_CM, .signalMin = FZC_LIDAR_SIGNAL_MIN,
    .degradeCycles = FZC_LIDAR_DEGRADE_CYCLES };

void setUp(void)
{
    uint16 i;
    for (i = 0u; i < 256u; i++) {
        sig[i] = 0u;
    }
    quality = COM_SIGNAL_QUALITY_FRESH;
    brake_stuck_at = -1;
    spi_result = E_OK;
    angle_offset_deg = 0;
    frame_left = 0u;
    can_tec = 0u;
    bus_init();
    Dem_SetDtcCode(FZC_DTC_STEER_PLAUSIBILITY, 0x00D001u);
    Dem_SetDtcCode(FZC_DTC_STEER_RANGE, 0x00D002u);
    Dem_SetDtcCode(FZC_DTC_STEER_TIMEOUT, 0x00D004u);
    Dem_SetDtcCode(FZC_DTC_STEER_SPI_FAIL, 0x00D005u);
    Dem_SetDtcCode(FZC_DTC_BRAKE_FAULT, 0x00D101u);
    Dem_SetDtcCode(FZC_DTC_BRAKE_TIMEOUT, 0x00D102u);
    Dem_SetDtcCode(FZC_DTC_BRAKE_PWM_FAIL, 0x00D103u);
    Dem_SetDtcCode(FZC_DTC_BRAKE_OSCILLATION, 0x00D104u);
    Dem_SetDtcCode(FZC_DTC_LIDAR_TIMEOUT, 0x00D201u);
    Dem_SetDtcCode(FZC_DTC_LIDAR_CHECKSUM, 0x00D202u);
    Dem_SetDtcCode(FZC_DTC_LIDAR_STUCK, 0x00D203u);
    Dem_SetDtcCode(FZC_DTC_LIDAR_SIGNAL_LOW, 0x00D204u);
    Dem_SetDtcCode(FZC_DTC_CAN_BUS_OFF, 0x00D301u);
    Dem_SetDtcCode(FZC_DTC_WATCHDOG_FAIL, 0x00D402u);
    Swc_Brake_Init(&brake_cfg);
    Swc_Steering_Init(&steer_cfg);
    Swc_Lidar_Init(&lidar_cfg);
}
void tearDown(void) {}

/* ---- Brake: each run starts healthy, so that Dem has the PASSED history of the product ---- */
static void brake(uint32 cmd, uint16 n)
{
    uint16 i;
    for (i = 0u; i < n; i++) {
        sig[FZC_SIG_BRAKE_CMD] = cmd;
        Swc_Brake_MainFunction();
    }
}

void test_Brake_feedback_fault_is_broadcast(void)
{
    uint16 i;
    brake(0u, 50u);
    brake_stuck_at = 0;
    for (i = 0u; (i < 100u) && (sig[FZC_SIG_BRAKE_FAULT] == FZC_BRAKE_NO_FAULT); i++) {
        brake(60u, 1u);
    }
    TEST_ASSERT_EQUAL_UINT32(FZC_BRAKE_PWM_DEVIATION, sig[FZC_SIG_BRAKE_FAULT]);
    brake_stuck_at = -1;
    brake(60u, 200u);
    TEST_ASSERT_TRUE(bus_has(0x00D103u));
    TEST_ASSERT_TRUE(bus_has(0x00D101u));
}

void test_Brake_command_timeout_is_broadcast(void)
{
    uint16 i;
    brake(0u, 50u);
    quality = COM_SIGNAL_QUALITY_TIMED_OUT;
    for (i = 0u; (i < 100u) && (sig[FZC_SIG_BRAKE_FAULT] == FZC_BRAKE_NO_FAULT); i++) {
        brake(0u, 1u);
    }
    quality = COM_SIGNAL_QUALITY_FRESH;
    brake(0u, 200u);
    TEST_ASSERT_TRUE(bus_has(0x00D102u));
}

void test_Brake_oscillation_is_broadcast(void)
{
    uint16 i;
    brake(0u, 50u);
    for (i = 0u; (i < 20u) && (sig[FZC_SIG_BRAKE_FAULT] == FZC_BRAKE_NO_FAULT); i++) {
        brake(((i & 1u) == 0u) ? 80u : 0u, 1u);
    }
    brake(0u, 200u);
    TEST_ASSERT_TRUE(bus_has(0x00D104u));
}

/* ---- Steering ---- */
static void steer(uint16 n)
{
    uint16 i;
    for (i = 0u; i < n; i++) {
        Swc_Steering_MainFunction();
    }
}

static void steer_until_fault(void)
{
    uint16 i;
    for (i = 0u; (i < 50u) && (sig[FZC_SIG_STEER_FAULT] == FZC_STEER_NO_FAULT); i++) {
        steer(1u);
    }
}

void test_Steering_plausibility_fault_is_broadcast(void)
{
    steer(50u);
    angle_offset_deg = 20;
    steer_until_fault();
    angle_offset_deg = 0;
    steer(100u);
    TEST_ASSERT_TRUE(bus_has(0x00D001u));
}

void test_Steering_range_fault_is_broadcast(void)
{
    steer(50u);
    sig[FZC_SIG_STEER_CMD] = 6000u;
    steer_until_fault();
    sig[FZC_SIG_STEER_CMD] = 0u;
    steer(100u);
    TEST_ASSERT_TRUE(bus_has(0x00D002u));
}

void test_Steering_spi_fault_is_broadcast(void)
{
    steer(50u);
    spi_result = E_NOT_OK;
    steer_until_fault();
    spi_result = E_OK;
    steer(100u);
    TEST_ASSERT_TRUE(bus_has(0x00D005u));
}

void test_Steering_command_timeout_is_broadcast(void)
{
    steer(50u);
    quality = COM_SIGNAL_QUALITY_TIMED_OUT;
    steer_until_fault();
    quality = COM_SIGNAL_QUALITY_FRESH;
    steer(100u);
    TEST_ASSERT_TRUE(bus_has(0x00D004u));
}

/* ---- Lidar ---- */
static void lidar_frame(uint16 dist, uint16 strength, uint8 checksum_error)
{
    uint8 i;
    uint8 sum = 0u;
    frame[0] = 0x59u;
    frame[1] = 0x59u;
    frame[2] = (uint8)dist;
    frame[3] = (uint8)(dist >> 8u);
    frame[4] = (uint8)strength;
    frame[5] = (uint8)(strength >> 8u);
    frame[6] = 0u;
    frame[7] = 0u;
    for (i = 0u; i < 8u; i++) {
        sum = (uint8)(sum + frame[i]);
    }
    frame[8] = (uint8)(sum + checksum_error);
    frame_left = 9u;
    Swc_Lidar_MainFunction();
}

static void lidar_good(uint16 n)
{
    uint16 i;
    for (i = 0u; i < n; i++) {
        lidar_frame((uint16)(500u + (i & 1u)), 1000u, 0u);
    }
}

void test_Lidar_timeout_is_broadcast(void)
{
    uint16 i;
    lidar_good(50u);
    for (i = 0u; (i < 50u) && (sig[FZC_SIG_LIDAR_FAULT] == 0u); i++) {
        Swc_Lidar_MainFunction();
    }
    lidar_good(100u);
    TEST_ASSERT_TRUE(bus_has(0x00D201u));
}

void test_Lidar_stuck_is_broadcast(void)
{
    uint16 i;
    lidar_good(50u);
    for (i = 0u; (i < 100u) && (sig[FZC_SIG_LIDAR_FAULT] == 0u); i++) {
        lidar_frame(300u, 1000u, 0u);
    }
    lidar_good(100u);
    TEST_ASSERT_TRUE(bus_has(0x00D203u));
}

/* The lidar tolerates single bad frames and distrusts the sensor at the third */
void test_Lidar_confirmed_checksum_fault_is_broadcast(void)
{
    uint8 i;
    lidar_good(50u);
    for (i = 0u; i < 3u; i++) {
        lidar_frame(500u, 1000u, 1u);
    }
    lidar_good(100u);
    TEST_ASSERT_TRUE(bus_has(0x00D202u));
}

void test_Lidar_confirmed_low_signal_is_broadcast(void)
{
    uint8 i;
    lidar_good(50u);
    for (i = 0u; i < 3u; i++) {
        lidar_frame(500u, 10u, 0u);
    }
    lidar_good(100u);
    TEST_ASSERT_TRUE(bus_has(0x00D204u));
}

void test_Lidar_single_bad_frame_is_not_a_code(void)
{
    lidar_good(50u);
    lidar_frame(500u, 1000u, 1u);
    lidar_good(100u);
    TEST_ASSERT_FALSE(bus_has(0x00D202u));
}

/* A flickering sensor stays distrusted: one occurrence, one frame on the bus */
void test_Lidar_flickering_fault_does_not_flood(void)
{
    uint16 i;
    uint32 count = 0u;
    lidar_good(50u);
    for (i = 0u; i < 100u; i++) {
        lidar_frame(500u, 1000u, 1u);
        lidar_frame((uint16)(500u + (i & 1u)), 1000u, 0u);
        Dem_MainFunction();
    }
    TEST_ASSERT_EQUAL(E_OK, Dem_GetOccurrenceCounter(FZC_DTC_LIDAR_CHECKSUM, &count));
    TEST_ASSERT_EQUAL_UINT32(1u, count);
}

/* ---- CAN monitor and safety monitor: present faults, reported each cycle ---- */
void test_Can_loss_is_broadcast(void)
{
    uint16 i;
    Swc_FzcCanMonitor_Init();
    Swc_FzcCanMonitor_NotifyRx();
    for (i = 0u; (i < 500u) && (Swc_FzcCanMonitor_GetStatus() == FZC_CAN_OK); i++) {
        Swc_FzcCanMonitor_Check();
    }
    Swc_FzcCanMonitor_Check();
    Swc_FzcCanMonitor_Check();
    TEST_ASSERT_TRUE(bus_has(0x00D301u));
}

void test_Watchdog_fail_is_broadcast(void)
{
    uint8 i;
    Swc_FzcSafety_Init();
    sig[FZC_SIG_SELF_TEST_RESULT] = FZC_SELF_TEST_FAIL;
    for (i = 0u; i < 3u; i++) {
        Swc_FzcSafety_MainFunction();
    }
    TEST_ASSERT_TRUE(bus_has(0x00D402u));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Brake_feedback_fault_is_broadcast);
    RUN_TEST(test_Brake_command_timeout_is_broadcast);
    RUN_TEST(test_Brake_oscillation_is_broadcast);
    RUN_TEST(test_Steering_plausibility_fault_is_broadcast);
    RUN_TEST(test_Steering_range_fault_is_broadcast);
    RUN_TEST(test_Steering_spi_fault_is_broadcast);
    RUN_TEST(test_Steering_command_timeout_is_broadcast);
    RUN_TEST(test_Lidar_timeout_is_broadcast);
    RUN_TEST(test_Lidar_stuck_is_broadcast);
    RUN_TEST(test_Lidar_confirmed_checksum_fault_is_broadcast);
    RUN_TEST(test_Lidar_confirmed_low_signal_is_broadcast);
    RUN_TEST(test_Lidar_single_bad_frame_is_not_a_code);
    RUN_TEST(test_Lidar_flickering_fault_does_not_flood);
    RUN_TEST(test_Can_loss_is_broadcast);
    RUN_TEST(test_Watchdog_fail_is_broadcast);
    return UNITY_END();
}
