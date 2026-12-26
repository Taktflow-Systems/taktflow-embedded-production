/** @file test_cvc_main_qm.c -- main() of the CVC runs with stubs until its main loop: alive supervision
 *  @verifies SWR-BSW-021, SWR-CVC-023, SWR-CVC-029 */
#include <setjmp.h>
#include <stdio.h>
#include "unity.h"

#include "Dio.h"
#include "Pwm.h"

#define main cvc_main
#include "../src/main.c"
#undef main
/* the RTE table declares these without their arguments; it does not call them */
#define Swc_Pedal_Init Rte_Unused_Swc_Pedal_Init
#define Swc_DriverInput_Init Rte_Unused_Swc_DriverInput_Init
#include "../cfg/Rte_Cfg_Cvc.c"
#undef Swc_Pedal_Init
#undef Swc_DriverInput_Init
#include "cvc_dem_bus.h"

static jmp_buf main_loop_reached;
/* Fake time: each wake-up of the main loop runs the script, which moves the tick or ends the loop */
static uint32 mock_tick_us;
static uint32 mock_rte_calls;
static uint32 mock_wdgm_calls;
static uint8 (*mock_script)(void);
static Std_ReturnType mock_spi_result;

static const WdgM_ConfigType* mock_wdgm_config;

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

        for (r = 0u; r < cvc_rte_config.runnableCount; r++) {
            const Rte_RunnableConfigType* run = &cvc_rte_config.runnableConfig[r];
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
    TEST_ASSERT_EQUAL_UINT8(CVC_DTC_WATCHDOG_FAULT, mock_wdgm_config->expiredDemEventId);
}

static void run_loop(uint8 (*script)(void))
{
    mock_tick_us    = 0u;
    mock_rte_calls  = 0u;
    mock_wdgm_calls = 0u;
    mock_script     = script;
    if (setjmp(main_loop_reached) == 0) {
        (void)cvc_main();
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

/* 1 ms wake-ups for 200 ms: the Dem cycle runs */
static uint8 script_dem(void)
{
    mock_tick_us += 1000u;
    return (mock_tick_us < 200000u) ? 1u : 0u;
}

/** @verifies SWR-CVC-029 - a failed boot self-test is on the bus, not only counted */
void test_failed_self_test_is_broadcast(void)
{
    bus_count = 0u;
    mock_spi_result = E_NOT_OK;
    run_loop(script_dem);
    mock_spi_result = E_OK;
    TEST_ASSERT_TRUE(bus_has(0xC60200u));
}

/** every trouble code the CVC reports has its own broadcast code */
void test_every_reported_event_has_its_own_code(void)
{
    const uint8 ids[] = {
        CVC_DTC_PEDAL_PLAUSIBILITY, CVC_DTC_PEDAL_STUCK, CVC_DTC_PEDAL_SENSOR1_FAIL, CVC_DTC_PEDAL_SENSOR2_FAIL,
        CVC_DTC_ESTOP_ACTIVATED, CVC_DTC_BATT_UNDERVOLT, CVC_DTC_SELF_TEST_FAIL, CVC_DTC_DISPLAY_COMM,
        CVC_DTC_NVM_CRC_FAIL, CVC_DTC_CREEP_FAULT, CVC_DTC_MOTOR_CUTOFF_RX, CVC_DTC_BRAKE_FAULT_RX,
        CVC_DTC_STEERING_FAULT_RX, CVC_DTC_DRIVE_LOST, CVC_DTC_WATCHDOG_FAULT,
        CVC_DTC_STEER_INPUT, CVC_DTC_BRAKE_INPUT,
        CVC_DTC_COMM_FZC_TIMEOUT, CVC_DTC_COMM_RZC_TIMEOUT
    };
    uint8 i;
    uint8 j;
    uint8 r;

    run_loop(script_dem);
    bus_count = 0u;
    for (i = 0u; i < sizeof(ids); i++) {
        for (r = 0u; r < DEM_DEBOUNCE_FAIL_THRESHOLD; r++) {
            Dem_ReportErrorStatus(ids[i], DEM_EVENT_STATUS_FAILED);
        }
    }
    Dem_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(sizeof(ids), bus_count);
    for (i = 0u; i < bus_count; i++) {
        for (j = (uint8)(i + 1u); j < bus_count; j++) {
            TEST_ASSERT_NOT_EQUAL_UINT(bus_codes[i], bus_codes[j]);
        }
    }
}

void setUp(void) { }
void tearDown(void) { }

int main(void)
{
    if (setjmp(main_loop_reached) == 0) {
        (void)cvc_main();
    }

    UNITY_BEGIN();
    RUN_TEST(test_wdgm_window_matches_the_runnable_periods);
    RUN_TEST(test_wdgm_expiry_event_is_the_watchdog_event);
    RUN_TEST(test_stall_does_not_replay_supervision_cycles);
    RUN_TEST(test_late_wake_catches_up_the_1ms_task);
    RUN_TEST(test_supervision_period_does_not_drift);
    RUN_TEST(test_failed_self_test_is_broadcast);
    RUN_TEST(test_every_reported_event_has_its_own_code);
    return UNITY_END();
}

/* ---- Stubs of everything main.c and the RTE table link to ---- */

const CanIf_ConfigType cvc_canif_config;
const CanTp_ConfigType cvc_cantp_config;
const Com_ConfigType cvc_com_config;
const Dcm_ConfigType cvc_dcm_config;
const PduR_ConfigType cvc_pdur_config;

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
void Dio_Init(void) {  }
void E2E_Init(void) {  }
void FiM_Init(const FiM_ConfigType *a0) { (void)a0; }
void FiM_MainFunction(void) {  }
void IoHwAb_Init(const IoHwAb_ConfigType *a0) { (void)a0; }
Std_ReturnType Main_Hw_CanLoopbackTest(void) { return (Std_ReturnType)0; }
void Main_Hw_DebugPrintStatus(uint32 a0) { (void)a0; }
uint32 Main_Hw_GetTick(void) { return mock_tick_us; }
void Main_Hw_MpuConfig(void) {  }
Std_ReturnType Main_Hw_OledAckTest(void) { return (Std_ReturnType)0; }
void Main_Hw_PlantStackCanary(void) {  }
Std_ReturnType Main_Hw_RamPatternTest(void) { return (Std_ReturnType)0; }
Std_ReturnType Main_Hw_SpiLoopbackTest(void) { return mock_spi_result; }
void Main_Hw_SysTickInit(uint32 a0) { (void)a0; }
void Main_Hw_SystemClockInit(void) {  }
void Main_Hw_Wfi(void)
{
    if ((mock_script == NULL_PTR) || (mock_script() == 0u)) {
        longjmp(main_loop_reached, 1);
    }
}
void PduR_Init(const PduR_ConfigType *a0) { (void)a0; }
void Pwm_Init(const Pwm_ConfigType *a0) { (void)a0; }
void Rte_Init(const Rte_ConfigType *a0) { (void)a0; }
void Rte_MainFunction(void) { mock_rte_calls++; }
void SchM_TimingInit(void) {  }
void Spi_Hw_PollUdp(void) {  }
void Spi_Init(const Spi_ConfigType *a0) { (void)a0; }
Std_ReturnType Ssd1306_Init(void) { return (Std_ReturnType)0; }
void Swc_CanMonitor_MainFunction(void) { }
void Swc_CvcCom_BridgeRxToRte(void) {  }
void Swc_CvcCom_Init(void) {  }
void Swc_CvcCom_TransmitSchedule(uint32 a0) { (void)a0; }
void Swc_CvcDcm_Init(void) {  }
void Swc_CvcDcm_MainFunction(void) {  }
void Swc_Dashboard_Init(void) {  }
void Swc_Dashboard_MainFunction(void) {  }
void Swc_EStop_Init(void) {  }
void Swc_EStop_MainFunction(void) {  }
void Swc_Heartbeat_Init(void) {  }
void Swc_Heartbeat_MainFunction(void) {  }
void Swc_Pedal_Init(const Swc_Pedal_ConfigType *a0) { (void)a0; }
void Swc_Pedal_MainFunction(void) {  }
void Swc_DriverInput_Init(const Swc_DriverInput_ConfigType *a0) { (void)a0; }
void Swc_DriverInput_MainFunction(void) {  }
void Swc_VehicleState_Init(void) {  }
void Swc_VehicleState_MainFunction(void) {  }
void Swc_VehicleState_OnEvent(uint8 a0) { (void)a0; }
void WdgM_Init(const WdgM_ConfigType *a0) { (void)a0; mock_wdgm_config = a0; }
void WdgM_MainFunction(void) { mock_wdgm_calls++; }
void Xcp_Init(const Xcp_ConfigType *a0) { (void)a0; }
