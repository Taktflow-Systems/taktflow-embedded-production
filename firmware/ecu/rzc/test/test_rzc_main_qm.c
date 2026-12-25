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

static jmp_buf main_loop_reached;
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
void Dem_Init(const void *a0) { (void)a0; }
void Dem_MainFunction(void) {  }
void Dem_ReportErrorStatus(Dem_EventIdType a0, Dem_EventStatusType a1) { (void)a0; (void)a1; }
void Dem_SetBroadcastPduId(PduIdType a0) { (void)a0; }
void Dem_SetDtcCode(Dem_EventIdType a0, uint32 a1) { (void)a0; (void)a1; }
void Dem_SetEcuId(uint8 a0) { (void)a0; }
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
Std_ReturnType Main_Hw_Acs723ZeroCalTest(void) { return (Std_ReturnType)0; }
Std_ReturnType Main_Hw_Bts7960GpioTest(void) { return (Std_ReturnType)0; }
Std_ReturnType Main_Hw_CanLoopbackTest(void) { return (Std_ReturnType)0; }
void Main_Hw_CanTxDiagTest(void) {  }
void Main_Hw_DebugPrintStatus(uint32 a0) { (void)a0; }
Std_ReturnType Main_Hw_EncoderStuckTest(void) { return (Std_ReturnType)0; }
uint32 Main_Hw_GetTick(void) { return (uint32)0; }
void Main_Hw_MpuConfig(void) {  }
Std_ReturnType Main_Hw_MpuVerifyTest(void) { return (Std_ReturnType)0; }
Std_ReturnType Main_Hw_NtcRangeTest(void) { return (Std_ReturnType)0; }
void Main_Hw_PlantStackCanary(void) {  }
Std_ReturnType Main_Hw_RamPatternTest(void) { return (Std_ReturnType)0; }
void Main_Hw_SysTickInit(uint32 a0) { (void)a0; }
void Main_Hw_SystemClockInit(void) {  }
void Main_Hw_Wfi(void) { longjmp(main_loop_reached, 1); }
void PduR_Init(const PduR_ConfigType *a0) { (void)a0; }
void Pwm_Init(const Pwm_ConfigType *a0) { (void)a0; mock_pwm_config = a0; }
void Rte_Init(const Rte_ConfigType *a0) { (void)a0; }
void Rte_MainFunction(void) {  }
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
void WdgM_MainFunction(void) {  }
void Xcp_Init(const Xcp_ConfigType *a0) { (void)a0; }
