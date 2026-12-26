/**
 * @file    test_rzc_canloss_latch_asild.c
 * @brief   Swc_RzcSafety and Swc_Motor together: the CAN-loss latch holds the motor off
 * @author  Taktflow Systems
 * @date    2026-12-25
 *
 * @verifies SWR-RZC-024, TSR-038, SWR-RZC-016
 */
#include "unity.h"
#include "Rzc_Cfg.h"
#include "Rzc_App.h"

#include "../src/Swc_Motor.c"
#include "../src/Swc_RzcSafety.c"
#include "../cfg/Com_Cfg_Rzc.c"

#define SLOTS  512u

static uint32  rte[SLOTS];
static boolean frames;
static uint8   dio[32];
static uint16  pwm_duty;
static uint8   pwm_dir;

Std_ReturnType Rte_Read(uint16 id, uint32* v) { *v = rte[id]; return E_OK; }
Std_ReturnType Rte_Write(uint16 id, uint32 v) { rte[id] = v; return E_OK; }

Com_SignalQualityType Com_GetRxPduQuality(PduIdType pdu)
{
    (void)pdu;
    return (frames != FALSE) ? COM_SIGNAL_QUALITY_FRESH : COM_SIGNAL_QUALITY_TIMED_OUT;
}

Std_ReturnType Com_SendSignal(Com_SignalIdType id, const void* p) { (void)id; (void)p; return E_OK; }
void Dio_WriteChannel(uint8 ch, uint8 level) { dio[ch] = level; }
uint8 Dio_ReadChannel(uint8 ch) { return dio[ch]; }
Std_ReturnType IoHwAb_SetMotorPWM(uint8 dir, uint16 duty) { pwm_dir = dir; pwm_duty = duty; return E_OK; }
void Dem_ReportErrorStatus(Dem_EventIdType e, Dem_EventStatusType s) { (void)e; (void)s; }
Std_ReturnType Can_GetControllerErrorState(uint8 c, uint8* s) { (void)c; *s = 0u; return E_OK; }
void WdgM_SetTriggerCondition(boolean allowed) { (void)allowed; }

static void run(uint16 cycles)
{
    uint16 i;
    for (i = 0u; i < cycles; i++) {
        if (frames != FALSE) {
            rte[RZC_SIG_TORQUE_REQUEST_E_2_E_ALIVE_COUNTER] =
                (rte[RZC_SIG_TORQUE_REQUEST_E_2_E_ALIVE_COUNTER] + 1u) & 0x0Fu;
        }
        Swc_Motor_MainFunction();
        Swc_RzcSafety_MainFunction();
    }
}

void setUp(void)
{
    uint16 i;
    for (i = 0u; i < SLOTS; i++) { rte[i] = 0u; }
    for (i = 0u; i < 32u; i++) { dio[i] = 0u; }
    rte[RZC_SIG_VEHICLE_STATE]    = RZC_STATE_RUN;
    rte[RZC_SIG_DERATING_PCT]     = 100u;
    rte[RZC_SIG_TORQUE_CMD]       = 50u;
    rte[RZC_SIG_SELF_TEST_RESULT] = RZC_SELF_TEST_PASS;
    rte[RZC_SIG_BATTERY_STATUS]   = RZC_BATT_STATUS_NORMAL;
    frames = TRUE;
    Swc_Motor_Init();
    Swc_RzcSafety_Init();
}

void tearDown(void) { }

/** @verifies SWR-RZC-024 -- enable, PWM and direction stay off until a power cycle */
void test_Canloss_latch_keeps_motor_off_when_commands_return(void)
{
    uint16 i;
    run(20u);
    TEST_ASSERT_TRUE(pwm_duty > 0u);

    frames = FALSE;
    run(300u);
    frames = TRUE;
    for (i = 0u; i < 200u; i++) {
        run(1u);
        TEST_ASSERT_EQUAL_UINT8(0u, dio[RZC_MOTOR_R_EN_CHANNEL]);
        TEST_ASSERT_EQUAL_UINT8(0u, dio[RZC_MOTOR_L_EN_CHANNEL]);
        TEST_ASSERT_EQUAL_UINT16(0u, pwm_duty);
        TEST_ASSERT_EQUAL_UINT8(RZC_DIR_STOP, pwm_dir);
    }
}

/** @verifies SWR-RZC-024 -- one writer per slot */
void test_Internal_values_have_their_own_slots(void)
{
    TEST_ASSERT_TRUE(RZC_SIG_FAULT_MASK != RZC_SIG_VEHICLE_STATE_FAULT_MASK);
    TEST_ASSERT_TRUE(RZC_SIG_SELF_TEST_RESULT != RZC_SIG_RZC_HEARTBEAT_FAULT_STATUS);
    TEST_ASSERT_TRUE(RZC_SIG_SAFETY_STATUS != RZC_SIG_SC_STATUS_RELAY_ENERGIZED);
}

/** @verifies SWR-RZC-016 -- Swc_Motor's cycle count matches the generated deadline */
void test_Motor_deadline_constant_matches_generated_config(void)
{
    uint8  i;
    uint16 ms = 0u;
    for (i = 0u; i < rzc_com_config.rxPduCount; i++) {
        if (rzc_com_config.rxPduConfig[i].PduId == RZC_COM_RX_TORQUE_REQUEST) {
            ms = rzc_com_config.rxPduConfig[i].TimeoutMs;
        }
    }
    TEST_ASSERT_EQUAL_UINT16(MOTOR_CMD_COM_DEADLINE_CYCLES * 10u, ms);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Canloss_latch_keeps_motor_off_when_commands_return);
    RUN_TEST(test_Internal_values_have_their_own_slots);
    RUN_TEST(test_Motor_deadline_constant_matches_generated_config);
    return UNITY_END();
}
