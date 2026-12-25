/** @file test_fzc_main_qm.c -- main() of the FZC runs with stubs until its main loop: drivers and supervision
 *  @verifies SWR-FZC-008, SWR-FZC-009, SWR-BSW-021 */
#include <setjmp.h>
#include <stdio.h>
#include "unity.h"

#include "Dio.h"
#include "Pwm.h"

#define main fzc_main
#include "../src/main.c"
#undef main
/* the RTE table declares these without their arguments; it does not call them */
#define Swc_Brake_Init Rte_Unused_Swc_Brake_Init
#define Swc_Lidar_Init Rte_Unused_Swc_Lidar_Init
#define Swc_Steering_Init Rte_Unused_Swc_Steering_Init
#include "../cfg/Rte_Cfg_Fzc.c"
#undef Swc_Brake_Init
#undef Swc_Lidar_Init
#undef Swc_Steering_Init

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

/** @verifies SWR-FZC-009 -- PWM and DIO drivers are initialised before anything drives an output */
void test_output_drivers_are_initialised_first(void)
{
    TEST_ASSERT_NOT_NULL(mock_pwm_config);
    TEST_ASSERT_TRUE(mock_dio_initialised);
    TEST_ASSERT_TRUE(mock_drivers_ready_at_iohwab);
}

/** @verifies SWR-FZC-008, SWR-FZC-009 -- steering (channel 1) and brake (channel 2) run at 50 Hz */
void test_servo_pwm_channels_are_configured(void)
{
    TEST_ASSERT_NOT_NULL(mock_pwm_config);
    TEST_ASSERT_TRUE(mock_pwm_config->numChannels >= 3u);
    TEST_ASSERT_EQUAL_UINT32(50u, mock_pwm_config->channels[1].frequency);
    TEST_ASSERT_EQUAL_UINT32(50u, mock_pwm_config->channels[2].frequency);
    TEST_ASSERT_EQUAL_UINT8(1u, mock_iohwab_config->SteeringServoPwmCh);
    TEST_ASSERT_EQUAL_UINT8(2u, mock_iohwab_config->BrakeServoPwmCh);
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

        for (r = 0u; r < fzc_rte_config.runnableCount; r++) {
            const Rte_RunnableConfigType* run = &fzc_rte_config.runnableConfig[r];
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
    TEST_ASSERT_EQUAL_UINT8(FZC_DTC_WATCHDOG_FAIL, mock_wdgm_config->expiredDemEventId);
}

void setUp(void) { }
void tearDown(void) { }

int main(void)
{
    if (setjmp(main_loop_reached) == 0) {
        (void)fzc_main();
    }

    UNITY_BEGIN();
    RUN_TEST(test_output_drivers_are_initialised_first);
    RUN_TEST(test_servo_pwm_channels_are_configured);
    RUN_TEST(test_wdgm_window_matches_the_runnable_periods);
    RUN_TEST(test_wdgm_expiry_event_is_the_watchdog_event);
    return UNITY_END();
}

/* ---- Stubs of everything main.c and the RTE table link to ---- */

const CanIf_ConfigType fzc_canif_config;
const CanTp_ConfigType fzc_cantp_config;
const Com_ConfigType fzc_com_config;
const Dcm_ConfigType fzc_dcm_config;
const PduR_ConfigType fzc_pdur_config;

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
Std_ReturnType Main_Hw_CanLoopbackTest(void) { return (Std_ReturnType)0; }
void Main_Hw_DebugPrintStatus(uint32 a0) { (void)a0; }
uint32 Main_Hw_GetTick(void) { return (uint32)0; }
void Main_Hw_MpuConfig(void) {  }
Std_ReturnType Main_Hw_MpuVerifyTest(void) { return (Std_ReturnType)0; }
void Main_Hw_PlantStackCanary(void) {  }
Std_ReturnType Main_Hw_RamPatternTest(void) { return (Std_ReturnType)0; }
Std_ReturnType Main_Hw_ServoNeutralTest(void) { return (Std_ReturnType)0; }
Std_ReturnType Main_Hw_SpiSensorTest(void) { return (Std_ReturnType)0; }
void Main_Hw_SysTickInit(uint32 a0) { (void)a0; }
void Main_Hw_SystemClockInit(void) {  }
Std_ReturnType Main_Hw_UartLidarTest(void) { return (Std_ReturnType)0; }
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
void Spi_Init(const Spi_ConfigType *a0) { (void)a0; }
void Swc_Brake_Init(const Swc_Brake_ConfigType *a0) { (void)a0; }
void Swc_Brake_MainFunction(void) {  }
void Swc_Buzzer_Init(void) {  }
void Swc_Buzzer_MainFunction(void) {  }
void Swc_FzcCanMonitor_Check(void) {  }
void Swc_FzcCanMonitor_Init(void) {  }
void Swc_FzcCom_Init(void) {  }
void Swc_FzcCom_Receive(void) {  }
void Swc_FzcSafety_Init(void) {  }
void Swc_FzcSafety_MainFunction(void) {  }
void Swc_FzcSensorFeeder_Init(void) {  }
void Swc_FzcSensorFeeder_MainFunction(void) {  }
void Swc_Heartbeat_Init(void) {  }
void Swc_Heartbeat_MainFunction(void) {  }
void Swc_Lidar_Init(const Swc_Lidar_ConfigType *a0) { (void)a0; }
void Swc_Lidar_MainFunction(void) {  }
void Swc_Steering_Init(const Swc_Steering_ConfigType *a0) { (void)a0; }
void Swc_Steering_MainFunction(void) {  }
void Uart_Init(const Uart_ConfigType *a0) { (void)a0; }
void Uart_MainFunction(void) {  }
void WdgM_Init(const WdgM_ConfigType *a0) { (void)a0; mock_wdgm_config = a0; }
void WdgM_MainFunction(void) {  }
void Xcp_Init(const Xcp_ConfigType *a0) { (void)a0; }
