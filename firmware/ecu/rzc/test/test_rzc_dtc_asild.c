/** @file test_rzc_dtc_asild.c -- a runtime fault of the RZC, just long enough to be detected, reaches 0x500
 *  @verifies SWR-BSW-017, SWR-BSW-018 */
#include "unity.h"
#include "Std_Types.h"
#include "Rzc_Cfg.h"
#include "Rzc_App.h"
#include "Swc_Motor.h"
#include "Swc_CurrentMonitor.h"
#include "Swc_Encoder.h"
#include "Swc_TempMonitor.h"
#include "Swc_Battery.h"
#include "Swc_RzcCom.h"
#include "Swc_RzcSafety.h"
#include "Com.h"
#include "E2E.h"
#include "Rte.h"
#include "IoHwAb.h"
#include "Pwm.h"
#include "Dio.h"
#include "Can.h"
#include "WdgM.h"

#include "../../cvc/test/cvc_dem_bus.h"

#include "../src/Swc_Motor.c"
#include "../src/Swc_CurrentMonitor.c"
#include "../src/Swc_Encoder.c"
#include "../src/Swc_TempMonitor.c"
#include "../src/Swc_Battery.c"
#include "../src/Swc_RzcCom.c"
#include "../src/Swc_RzcSafety.c"

static uint32 sig[256];
static Com_SignalQualityType quality;
static uint16 current_mA;
static uint16 batt_mV;
static uint16 temp_dC;
static Std_ReturnType temp_result;
static uint32 enc_count;
static uint8 enc_dir;
static E2E_CheckStatusType e2e_status;

Std_ReturnType Rte_Read(Rte_SignalIdType id, uint32* p)
{
    if (id == RZC_SIG_TORQUE_REQUEST_E_2_E_ALIVE_COUNTER) {
        sig[id] = (sig[id] + 1u) & 0x0Fu;
    }
    *p = sig[id];
    return E_OK;
}
Std_ReturnType Rte_Write(Rte_SignalIdType id, uint32 v) { sig[id] = v; return E_OK; }
Com_SignalQualityType Com_GetRxPduQuality(PduIdType id) { (void)id; return quality; }
Std_ReturnType Com_SendSignal(Com_SignalIdType id, const void* p) { (void)id; (void)p; return E_OK; }
Std_ReturnType Com_ReceiveSignal(Com_SignalIdType id, void* p) { (void)id; (void)p; return E_OK; }
Std_ReturnType E2E_Protect(const E2E_ConfigType* c, E2E_StateType* s, uint8* d, uint16 n)
{
    (void)c; (void)s; (void)d; (void)n;
    return E_OK;
}
E2E_CheckStatusType E2E_Check(const E2E_ConfigType* c, E2E_StateType* s, const uint8* d, uint16 n)
{
    (void)c; (void)s; (void)d; (void)n;
    return e2e_status;
}
void Pwm_SetDutyCycle(uint8 ch, uint16 duty) { (void)ch; (void)duty; }
void Dio_WriteChannel(uint8 ch, uint8 level) { (void)ch; (void)level; }
uint8 Dio_ReadChannel(uint8 ch) { (void)ch; return STD_LOW; }
Std_ReturnType IoHwAb_ReadMotorCurrent(uint16* p) { *p = current_mA; return E_OK; }
Std_ReturnType IoHwAb_ReadMotorCurrentRaw(uint16* p) { *p = RZC_CURRENT_ZEROCAL_CENTER; return E_OK; }
void IoHwAb_SetMotorCurrentZero(uint16 z) { (void)z; }
Std_ReturnType IoHwAb_ReadBatteryVoltage(uint16* p) { *p = batt_mV; return E_OK; }
Std_ReturnType IoHwAb_ReadMotorTemp(uint16* p) { *p = temp_dC; return temp_result; }
Std_ReturnType IoHwAb_ReadMotorTemp2(uint16* p) { *p = temp_dC; return E_OK; }
Std_ReturnType IoHwAb_ReadEncoderCount(uint32* p) { *p = enc_count; return E_OK; }
Std_ReturnType IoHwAb_ReadEncoderDirection(uint8* p) { *p = enc_dir; return E_OK; }
void WdgM_SetTriggerCondition(boolean c) { (void)c; }
Std_ReturnType IoHwAb_SetMotorPWM(uint8 dir, uint16 duty) { (void)dir; (void)duty; return E_OK; }
Std_ReturnType Can_GetControllerErrorState(uint8 c, uint8* s) { (void)c; *s = 0u; return E_OK; }

void setUp(void)
{
    uint16 i;
    for (i = 0u; i < 256u; i++) {
        sig[i] = 0u;
    }
    quality = COM_SIGNAL_QUALITY_FRESH;
    current_mA = 0u;
    batt_mV = RZC_BATT_NOMINAL_MV;
    temp_dC = 250u;
    temp_result = E_OK;
    enc_count = 0u;
    enc_dir = RZC_DIR_FORWARD;
    e2e_status = E2E_STATUS_OK;
    bus_init();
    Dem_SetDtcCode(RZC_DTC_OVERCURRENT, 0x00E301u);
    Dem_SetDtcCode(RZC_DTC_OVERTEMP, 0x00E302u);
    Dem_SetDtcCode(RZC_DTC_STALL, 0x00E303u);
    Dem_SetDtcCode(RZC_DTC_DIRECTION, 0x00E304u);
    Dem_SetDtcCode(RZC_DTC_BATTERY, 0x00E401u);
    Dem_SetDtcCode(RZC_DTC_CAN_BUS_OFF, 0x00E601u);
    Dem_SetDtcCode(RZC_DTC_CMD_TIMEOUT, 0x00E602u);
    Dem_SetDtcCode(RZC_DTC_WATCHDOG_FAIL, 0x00E802u);
}
void tearDown(void) {}

void test_Overcurrent_is_broadcast(void)
{
    uint16 i;
    Swc_CurrentMonitor_Init();
    current_mA = (uint16)(RZC_CURRENT_OC_THRESH_MA + 1000u);
    for (i = 0u; (i < 100u) && (sig[RZC_SIG_OVERCURRENT] == 0u); i++) {
        Swc_CurrentMonitor_MainFunction();
    }
    current_mA = 0u;   /* the motor is off at once */
    for (i = 0u; i < 1000u; i++) {
        Swc_CurrentMonitor_MainFunction();
    }
    TEST_ASSERT_TRUE(bus_has(0x00E301u));
}

static void temp(uint16 n)
{
    uint16 i;
    for (i = 0u; i < n; i++) {
        Swc_TempMonitor_MainFunction();
    }
}

void test_Overtemperature_is_broadcast(void)
{
    Swc_TempMonitor_Init();
    temp(5u);
    temp_dC = 1100u;
    temp(1u);
    temp_dC = 250u;
    temp(20u);
    TEST_ASSERT_TRUE(bus_has(0x00E302u));
}

void test_Temperature_sensor_fault_is_broadcast(void)
{
    Swc_TempMonitor_Init();
    temp(5u);
    temp_result = E_NOT_OK;
    temp(3u);   /* SD-39: the fault needs three bad readings */
    temp_result = E_OK;
    temp(20u);
    TEST_ASSERT_TRUE(bus_has(0x00E302u));
}

static void encoder(uint16 n, uint32 step)
{
    uint16 i;
    for (i = 0u; i < n; i++) {
        enc_count += step;
        Swc_Encoder_MainFunction();
    }
}

void test_Stall_is_broadcast(void)
{
    uint16 i;
    Swc_Encoder_Init();
    sig[RZC_SIG_TORQUE_ECHO] = 50u;
    sig[RZC_SIG_MOTOR_DIR] = RZC_DIR_FORWARD;
    encoder(50u, 10u);
    for (i = 0u; (i < 500u) && (sig[RZC_SIG_ENCODER_STALL] == 0u); i++) {
        encoder(1u, 0u);
    }
    sig[RZC_SIG_TORQUE_ECHO] = 0u;
    encoder(100u, 0u);
    TEST_ASSERT_TRUE(bus_has(0x00E303u));
}

void test_Direction_mismatch_is_broadcast(void)
{
    uint16 i;
    Swc_Encoder_Init();
    sig[RZC_SIG_MOTOR_DIR] = RZC_DIR_FORWARD;
    encoder(50u, 10u);
    enc_dir = RZC_DIR_REVERSE;
    for (i = 0u; (i < 500u) && (sig[RZC_SIG_ENCODER_DIR_FAULT] == 0u); i++) {
        encoder(1u, 10u);
    }
    sig[RZC_SIG_MOTOR_DIR] = RZC_DIR_STOP;
    encoder(100u, 0u);
    TEST_ASSERT_TRUE(bus_has(0x00E304u));
}

void test_Short_battery_sag_is_broadcast(void)
{
    uint16 i;
    Swc_Battery_Init();
    batt_mV = 0u;
    for (i = 0u; (i < 10u) && (sig[RZC_SIG_BATTERY_STATUS] != RZC_BATT_STATUS_DISABLE_LOW); i++) {
        Swc_Battery_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT32(RZC_BATT_STATUS_DISABLE_LOW, sig[RZC_SIG_BATTERY_STATUS]);
    batt_mV = 14000u;
    for (i = 0u; i < 20u; i++) {
        Swc_Battery_MainFunction();
    }
    TEST_ASSERT_TRUE(bus_has(0x00E401u));
}

/* Three failed E2E checks, then the next cycle sees them once before a good frame ends them */
void test_Torque_e2e_failure_is_broadcast(void)
{
    const uint8 data[8] = { 0u };
    uint8 i;
    Swc_RzcCom_Init();
    e2e_status = E2E_STATUS_ERROR;
    for (i = 0u; i < 3u; i++) {
        (void)Swc_RzcCom_E2eCheck(RZC_COM_RX_VEHICLE_TORQUE, data, 8u);
    }
    Swc_RzcCom_Receive();
    e2e_status = E2E_STATUS_OK;
    (void)Swc_RzcCom_E2eCheck(RZC_COM_RX_VEHICLE_TORQUE, data, 8u);
    Swc_RzcCom_Receive();
    TEST_ASSERT_TRUE(bus_has(0x00E601u));
}

void test_Command_timeout_is_broadcast(void)
{
    uint16 i;
    Swc_Motor_Init();
    sig[RZC_SIG_VEHICLE_STATE] = RZC_STATE_RUN;
    sig[RZC_SIG_BATTERY_STATUS] = RZC_BATT_STATUS_NORMAL;
    sig[RZC_SIG_DERATING_PCT] = 100u;
    for (i = 0u; i < 20u; i++) {
        Swc_Motor_MainFunction();
    }
    quality = COM_SIGNAL_QUALITY_TIMED_OUT;
    for (i = 0u; (i < 50u) && (Motor_CmdTimedOut == FALSE); i++) {
        Swc_Motor_MainFunction();
    }
    quality = COM_SIGNAL_QUALITY_FRESH;
    for (i = 0u; i < 50u; i++) {
        Swc_Motor_MainFunction();
    }
    TEST_ASSERT_TRUE(Motor_CmdTimedOut == FALSE);
    TEST_ASSERT_TRUE(bus_has(0x00E602u));
}

void test_Watchdog_fail_is_broadcast(void)
{
    uint8 i;
    Swc_RzcSafety_Init();
    sig[RZC_SIG_SELF_TEST_RESULT] = RZC_SELF_TEST_FAIL;
    for (i = 0u; i < 10u; i++) {
        Swc_RzcSafety_MainFunction();
    }
    TEST_ASSERT_TRUE(bus_has(0x00E802u));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Overcurrent_is_broadcast);
    RUN_TEST(test_Overtemperature_is_broadcast);
    RUN_TEST(test_Temperature_sensor_fault_is_broadcast);
    RUN_TEST(test_Stall_is_broadcast);
    RUN_TEST(test_Direction_mismatch_is_broadcast);
    RUN_TEST(test_Short_battery_sag_is_broadcast);
    RUN_TEST(test_Torque_e2e_failure_is_broadcast);
    RUN_TEST(test_Command_timeout_is_broadcast);
    RUN_TEST(test_Watchdog_fail_is_broadcast);
    return UNITY_END();
}
