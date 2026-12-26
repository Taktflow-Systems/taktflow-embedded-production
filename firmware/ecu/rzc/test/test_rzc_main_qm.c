/** @file test_rzc_main_qm.c -- main() of the RZC runs with stubs until its main loop: drivers and supervision
 *  @verifies SWR-RZC-001, SWR-RZC-015, SWR-BSW-021 */
#include <setjmp.h>
#include <stdio.h>
#include "unity.h"

#include "Dio.h"
#include "Pwm.h"

#define main rzc_main
#include "../src/main.c"
#undef main
#include "../cfg/Rte_Cfg_Rzc.c"

static Std_ReturnType fail_Acs723ZeroCalTest;
static Std_ReturnType fail_Bts7960GpioTest;
static Std_ReturnType fail_CanLoopbackTest;
static Std_ReturnType fail_EncoderStuckTest;
static Std_ReturnType fail_MpuVerifyTest;
static Std_ReturnType fail_NtcRangeTest;
static Std_ReturnType fail_RamPatternTest;
static jmp_buf main_loop_reached;
/* Fake time: each wake-up of the main loop runs the script, which moves the tick or ends the loop */
static uint32 mock_tick_us;
static uint32 mock_rte_calls;
static uint32 mock_wdgm_calls;
static uint8 (*mock_script)(void);

static const WdgM_ConfigType* mock_wdgm_config;
static const Pwm_ConfigType*    mock_pwm_config;
static const IoHwAb_ConfigType* mock_iohwab_config;
static boolean mock_dio_initialised;
static boolean mock_drivers_ready_at_iohwab;

static boolean drivers_ready(void)
{
    return ((mock_pwm_config != NULL_PTR) && (mock_dio_initialised == TRUE)) ? TRUE : FALSE;
}

/** @verifies SWR-RZC-001 -- PWM and DIO drivers are initialised before anything drives an output */
void test_output_drivers_are_initialised_first(void)
{
    TEST_ASSERT_NOT_NULL(mock_pwm_config);
    TEST_ASSERT_TRUE(mock_dio_initialised);
    TEST_ASSERT_TRUE(mock_drivers_ready_at_iohwab);
}

/** @verifies SWR-RZC-001 -- the motor PWM channel exists and runs at 20 kHz */
void test_motor_pwm_channel_is_configured(void)
{
    TEST_ASSERT_NOT_NULL(mock_pwm_config);
    TEST_ASSERT_TRUE(mock_iohwab_config->MotorPwmChannel < mock_pwm_config->numChannels);
    TEST_ASSERT_EQUAL_UINT32(20000u,
        mock_pwm_config->channels[mock_iohwab_config->MotorPwmChannel].frequency);
}

/** @verifies SWR-RZC-015 -- forward and reverse are different outputs, used for nothing else */
void test_direction_outputs_are_distinct(void)
{
    const IoHwAb_ConfigType* c = mock_iohwab_config;
    const uint8 used[] = { c->EStopDioChannel, c->WdiDioChannel, c->MotorREnChannel,
                           c->MotorLEnChannel };
    uint8 i;

    TEST_ASSERT_TRUE(c->MotorDirAChannel != c->MotorDirBChannel);
    for (i = 0u; i < (uint8)sizeof(used); i++) {
        TEST_ASSERT_TRUE(used[i] != c->MotorDirAChannel);
        TEST_ASSERT_TRUE(used[i] != c->MotorDirBChannel);
    }
}

/** @verifies SWR-RZC-024 -- the safety monitor counts CAN silence in 10 ms cycles, so it runs every 10 ms */
void test_safety_monitor_runs_every_10ms(void)
{
    uint8 r;
    uint16 period = 0u;

    for (r = 0u; r < rzc_rte_config.runnableCount; r++) {
        if (rzc_rte_config.runnableConfig[r].func == Swc_RzcSafety_MainFunction) {
            period = rzc_rte_config.runnableConfig[r].periodMs;
        }
    }
    TEST_ASSERT_EQUAL_UINT16(10u, period);
}

/** @verifies SWR-BSW-021 -- every supervised entity accepts the checkpoints its runnables give */
void test_wdgm_window_matches_the_runnable_periods(void)
{
    uint8 se;

    TEST_ASSERT_NOT_NULL(mock_wdgm_config);
    for (se = 0u; se < mock_wdgm_config->seCount; se++) {
        const WdgM_SupervisedEntityConfigType* cfg = &mock_wdgm_config->seConfig[se];
        uint16 period = 0u;
        uint16 expected;
        uint8  r;
        char   msg[32];

        for (r = 0u; r < rzc_rte_config.runnableCount; r++) {
            const Rte_RunnableConfigType* run = &rzc_rte_config.runnableConfig[r];
            if ((run->seId == se) && ((period == 0u) || (run->periodMs < period))) {
                period = run->periodMs;
            }
        }
        (void)snprintf(msg, sizeof(msg), "supervised entity %u", (unsigned)se);
        TEST_ASSERT_TRUE_MESSAGE(period > 0u, msg);
        /* Rte_MainFunction reports one checkpoint per dispatch; WdgM_MainFunction runs every 100 ms */
        expected = (uint16)(100u / period);
        TEST_ASSERT_TRUE_MESSAGE(cfg->ExpectedAliveMin >= 1u, msg);
        TEST_ASSERT_TRUE_MESSAGE(cfg->ExpectedAliveMin <= expected, msg);
        TEST_ASSERT_TRUE_MESSAGE(cfg->ExpectedAliveMax >= expected, msg);
        TEST_ASSERT_TRUE_MESSAGE(cfg->ExpectedAliveMax <= (expected + (expected / 10u) + 1u), msg);
    }
}

/** @verifies SWR-BSW-021 -- an expired supervision is stored as this ECU's watchdog trouble code */
void test_wdgm_expiry_event_is_the_watchdog_event(void)
{
    TEST_ASSERT_NOT_NULL(mock_wdgm_config);
    TEST_ASSERT_EQUAL_UINT8(RZC_DTC_WATCHDOG_FAIL, mock_wdgm_config->expiredDemEventId);
}

static void run_loop(uint8 (*script)(void))
{
    mock_tick_us    = 0u;
    mock_rte_calls  = 0u;
    mock_wdgm_calls = 0u;
    mock_script     = script;
    if (setjmp(main_loop_reached) == 0) {
        (void)rzc_main();
    }
    mock_script = NULL_PTR;
}

static uint32 rte_before;
static uint32 rte_after;
static uint32 wdgm_before;
static uint32 wdgm_after;

/* 1 ms wake-ups up to 300 ms, one stall of 600 ms, then ten more wake-ups */
static uint8 script_stall(void)
{
    if (mock_tick_us == 300000u) {
        wdgm_before = mock_wdgm_calls;
        mock_tick_us += 600000u;
        return 1u;
    }
    if (mock_tick_us >= 910000u) {
        wdgm_after = mock_wdgm_calls;
        return 0u;
    }
    mock_tick_us += 1000u;
    return 1u;
}

/** @verifies SWR-BSW-021 -- after a stall the supervision runs once, not once per lost period */
void test_stall_does_not_replay_supervision_cycles(void)
{
    run_loop(script_stall);
    TEST_ASSERT_EQUAL_UINT32(3u, wdgm_before);
    TEST_ASSERT_EQUAL_UINT32(1u, wdgm_after - wdgm_before);
}

/* 1 ms wake-ups up to 20 ms, then one wake-up 5 ms later */
static uint8 script_late_wake(void)
{
    if (mock_tick_us == 20000u) {
        rte_before = mock_rte_calls;
        mock_tick_us = 25000u;
        return 1u;
    }
    if (mock_tick_us == 25000u) {
        rte_after = mock_rte_calls;
        return 0u;
    }
    mock_tick_us += 1000u;
    return 1u;
}

/** @verifies SWR-BSW-026 -- a late wake-up gives the scheduler every lost millisecond */
void test_late_wake_catches_up_the_1ms_task(void)
{
    run_loop(script_late_wake);
    TEST_ASSERT_EQUAL_UINT32(5u, rte_after - rte_before);
}

/* 3 ms wake-ups for 6 s: 100 ms is not a multiple of the step, the first run is at 102 ms */
static uint8 script_coarse(void)
{
    if (mock_tick_us >= 6000000u) {
        return 0u;
    }
    mock_tick_us += 3000u;
    return 1u;
}

/** @verifies SWR-BSW-021 -- late wake-ups do not lengthen the supervision period */
void test_supervision_period_does_not_drift(void)
{
    run_loop(script_coarse);
    TEST_ASSERT_EQUAL_UINT32(59u, mock_wdgm_calls);
}

#include "../../../bsw/services/Dem/src/Dem.c"

static uint32 bus_codes[64];
static uint8  bus_count;
Std_ReturnType PduR_Transmit(PduIdType TxPduId, const PduInfoType* PduInfoPtr)
{
    const uint8* d = PduInfoPtr->SduDataPtr;
    (void)TxPduId;
    if (bus_count < 64u) {
        bus_codes[bus_count++] = ((uint32)d[0] << 16u) | ((uint32)d[1] << 8u) | (uint32)d[2];
    }
    return E_OK;
}
void SchM_Enter_Exclusive(void) {}
void SchM_Exit_Exclusive(void) {}
Std_ReturnType NvM_ReadBlock(NvM_BlockIdType b, void* p) { (void)b; (void)p; return E_OK; }
Std_ReturnType NvM_WriteBlock(NvM_BlockIdType b, const void* p) { (void)b; (void)p; return E_OK; }
void Det_ReportError(uint16 m, uint8 i, uint8 a, uint8 e) { (void)m; (void)i; (void)a; (void)e; }

/* a boot fault: the product's own code numbers, one Dem cycle, what is on 0x500 */
static boolean boot_fault_broadcast(uint32 code)
{
    uint8 i;
    bus_count = 0u;
    Dem_Init(NULL_PTR);
    Dem_SetBroadcastPduId(1u);
    (void)Main_RunSelfTest();
    Dem_MainFunction();
    for (i = 0u; i < bus_count; i++) {
        if (bus_codes[i] == code) {
            return TRUE;
        }
    }
    return FALSE;
}

/* every event of the ECU has its own number of this ECU's range, none twice */
static void assert_own_codes(uint8 events, uint8 range)
{
    uint8 i;
    uint8 j;
    for (i = 0u; i < events; i++) {
        TEST_ASSERT_EQUAL_HEX8(range, (uint8)(dem_dtc_codes[i] >> 12u));
        for (j = 0u; j < i; j++) {
            TEST_ASSERT_TRUE(dem_dtc_codes[i] != dem_dtc_codes[j]);
        }
    }
}

/** @verifies SWR-BSW-017 -- a failed boot test is on the bus after one run */
void test_boot_faults_are_broadcast(void)
{
    fail_Bts7960GpioTest = E_NOT_OK;
    TEST_ASSERT_TRUE(boot_fault_broadcast(0x00E801u));
    fail_Bts7960GpioTest = E_OK;
    fail_Acs723ZeroCalTest = E_NOT_OK;
    TEST_ASSERT_TRUE(boot_fault_broadcast(0x00E502u));
    fail_Acs723ZeroCalTest = E_OK;
    fail_NtcRangeTest = E_NOT_OK;
    TEST_ASSERT_TRUE(boot_fault_broadcast(0x00E801u));
    fail_NtcRangeTest = E_OK;
    fail_EncoderStuckTest = E_NOT_OK;
    TEST_ASSERT_TRUE(boot_fault_broadcast(0x00E501u));
    fail_EncoderStuckTest = E_OK;
    fail_CanLoopbackTest = E_NOT_OK;
    TEST_ASSERT_TRUE(boot_fault_broadcast(0x00E601u));
    fail_CanLoopbackTest = E_OK;
    fail_MpuVerifyTest = E_NOT_OK;
    TEST_ASSERT_TRUE(boot_fault_broadcast(0x00E801u));
    fail_MpuVerifyTest = E_OK;
    fail_RamPatternTest = E_NOT_OK;
    TEST_ASSERT_TRUE(boot_fault_broadcast(0x00E801u));
    fail_RamPatternTest = E_OK;
}

/** @verifies SWR-BSW-017 -- no event falls back to the code of another ECU */
void test_dtc_codes_are_own_and_unique(void)
{
    assert_own_codes(12u, 0x0Eu);
}

void setUp(void) { }
void tearDown(void) { }

int main(void)
{
    if (setjmp(main_loop_reached) == 0) {
        (void)rzc_main();
    }

    UNITY_BEGIN();
    RUN_TEST(test_output_drivers_are_initialised_first);
    RUN_TEST(test_motor_pwm_channel_is_configured);
    RUN_TEST(test_direction_outputs_are_distinct);
    RUN_TEST(test_wdgm_window_matches_the_runnable_periods);
    RUN_TEST(test_safety_monitor_runs_every_10ms);
    RUN_TEST(test_wdgm_expiry_event_is_the_watchdog_event);
    RUN_TEST(test_stall_does_not_replay_supervision_cycles);
    RUN_TEST(test_late_wake_catches_up_the_1ms_task);
    RUN_TEST(test_supervision_period_does_not_drift);
    RUN_TEST(test_boot_faults_are_broadcast);
    RUN_TEST(test_dtc_codes_are_own_and_unique);
    return UNITY_END();
}

/* ---- Stubs of everything main.c and the RTE table link to ---- */

const CanIf_ConfigType rzc_canif_config;
const CanTp_ConfigType rzc_cantp_config;
const Com_ConfigType rzc_com_config;
const Dcm_ConfigType rzc_dcm_config;
const PduR_ConfigType rzc_pdur_config;

void Adc_Init(const Adc_ConfigType *a0) { (void)a0; }
void BswM_Init(const BswM_ConfigType *a0) { (void)a0; }
void BswM_MainFunction(void) {  }
Std_ReturnType BswM_RequestMode(BswM_RequesterIdType a0, BswM_ModeType a1)
{
    (void)a0;
    (void)a1;
    return (Std_ReturnType)0;
}
void CanIf_Init(const CanIf_ConfigType *a0) { (void)a0; }
void CanSM_Init(const CanSM_ConfigType *a0) { (void)a0; }
void CanSM_MainFunction(void) {  }
void CanTp_Init(const CanTp_ConfigType *a0) { (void)a0; }
void CanTp_MainFunction(void) {  }
void Can_Init(const Can_ConfigType *a0) { (void)a0; }
void Can_MainFunction_BusOff(void) {  }
void Can_MainFunction_Read(void) {  }
void Can_MainFunction_Write(void) {  }
Std_ReturnType Can_SetControllerMode(uint8 a0, Can_StateType a1)
{
    (void)a0;
    (void)a1;
    return (Std_ReturnType)0;
}
void Com_Init(const Com_ConfigType *a0) { (void)a0; }
void Com_MainFunction_Rx(void) {  }
void Com_MainFunction_Tx(void) {  }
void Dcm_Init(const Dcm_ConfigType *a0) { (void)a0; }
void Dcm_MainFunction(void) {  }
void Det_ReportRuntimeError(uint16 a0, uint8 a1, uint8 a2, uint8 a3)
{
    (void)a0;
    (void)a1;
    (void)a2;
    (void)a3;
}
void Dio_Init(void) { mock_dio_initialised = TRUE; }
void E2E_Init(void) {  }
void IoHwAb_Init(const IoHwAb_ConfigType *a0)
{
    (void)a0;
    mock_iohwab_config = a0;
    mock_drivers_ready_at_iohwab = drivers_ready();
}
Std_ReturnType Main_Hw_Acs723ZeroCalTest(void) { return fail_Acs723ZeroCalTest; }
Std_ReturnType Main_Hw_Bts7960GpioTest(void) { return fail_Bts7960GpioTest; }
Std_ReturnType Main_Hw_CanLoopbackTest(void) { return fail_CanLoopbackTest; }
void Main_Hw_DebugPrintStatus(uint32 a0) { (void)a0; }
Std_ReturnType Main_Hw_EncoderStuckTest(void) { return fail_EncoderStuckTest; }
uint32 Main_Hw_GetTick(void) { return mock_tick_us; }
void Main_Hw_MpuConfig(void) {  }
Std_ReturnType Main_Hw_MpuVerifyTest(void) { return fail_MpuVerifyTest; }
Std_ReturnType Main_Hw_NtcRangeTest(void) { return fail_NtcRangeTest; }
void Main_Hw_PlantStackCanary(void) {  }
Std_ReturnType Main_Hw_RamPatternTest(void) { return fail_RamPatternTest; }
void Main_Hw_SysTickInit(uint32 a0) { (void)a0; }
void Main_Hw_SystemClockInit(void) {  }
void Main_Hw_Wfi(void)
{
    if ((mock_script == NULL_PTR) || (mock_script() == 0u)) {
        longjmp(main_loop_reached, 1);
    }
}
void PduR_Init(const PduR_ConfigType *a0) { (void)a0; }
void Pwm_Init(const Pwm_ConfigType *a0) { (void)a0; mock_pwm_config = a0; }
void Rte_Init(const Rte_ConfigType *a0) { (void)a0; }
void Rte_MainFunction(void) { mock_rte_calls++; }
Std_ReturnType Rte_Write(Rte_SignalIdType a0, uint32 a1)
{
    (void)a0;
    (void)a1;
    return (Std_ReturnType)0;
}
void SchM_TimingInit(void) {  }
void Swc_Battery_Init(void) {  }
void Swc_Battery_MainFunction(void) {  }
void Swc_CurrentMonitor_Init(void) {  }
void Swc_CurrentMonitor_MainFunction(void) {  }
void Swc_Encoder_Init(void) {  }
void Swc_Encoder_MainFunction(void) {  }
void Swc_Heartbeat_Init(void) {  }
void Swc_Heartbeat_MainFunction(void) {  }
void Swc_Motor_Init(void) {  }
void Swc_Motor_MainFunction(void) {  }
void Swc_RzcCom_Init(void) {  }
void Swc_RzcSafety_Init(void) {  }
void Swc_RzcSafety_MainFunction(void) {  }
void Swc_RzcSensorFeeder_Init(void) {  }
void Swc_RzcSensorFeeder_MainFunction(void) {  }
void Swc_TempMonitor_Init(void) {  }
void Swc_TempMonitor_MainFunction(void) {  }
void WdgM_Init(const WdgM_ConfigType *a0) { (void)a0; mock_wdgm_config = a0; }
void WdgM_MainFunction(void) { mock_wdgm_calls++; }
void Xcp_Init(const Xcp_ConfigType *a0) { (void)a0; }
