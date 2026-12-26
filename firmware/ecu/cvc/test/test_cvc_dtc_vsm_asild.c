/** @file test_cvc_dtc_vsm_asild.c -- faults the vehicle state machine confirms reach 0x500 through the real Dem.c
 *  @verifies SWR-CVC-009, SD-07, SD-13 */
#include "unity.h"
#include "Std_Types.h"
#include "Swc_VehicleState.h"
#include "Cvc_Cfg.h"
#include "Rte.h"
#include "BswM.h"
#include "Com.h"

#include "cvc_dem_bus.h"
#include "../src/Swc_VehicleState.c"

static uint32 rte[256];
static uint8  com_rx[256];

Std_ReturnType Rte_Read(Rte_SignalIdType id, uint32* p) { *p = rte[id]; return E_OK; }
Std_ReturnType Rte_Write(Rte_SignalIdType id, uint32 v) { rte[id] = v; return E_OK; }
Std_ReturnType BswM_RequestMode(BswM_RequesterIdType r, BswM_ModeType m) { (void)r; (void)m; return E_OK; }
Std_ReturnType Com_ReceiveSignal(Com_SignalIdType id, void* p) { *(uint8*)p = com_rx[id]; return E_OK; }
Com_SignalQualityType Com_GetRxPduQuality(PduIdType id) { (void)id; return COM_SIGNAL_QUALITY_FRESH; }
uint8 Swc_CvcCom_IsScSilent(void) { return FALSE; }
void Swc_Heartbeat_ResetCommStatus(void) {}

static void run(uint16 cycles)
{
    uint16 i;
    for (i = 0u; i < cycles; i++) {
        Swc_VehicleState_MainFunction();
    }
}

void setUp(void)
{
    uint16 i;
    for (i = 0u; i < 256u; i++) {
        rte[i] = 0u;
        com_rx[i] = 0u;
    }
    rte[CVC_SIG_BATTERY_STATUS] = 2u;
    rte[CVC_SIG_MOTOR_TEMPERATURE_DERATING_PERCENT] = 100u;
    rte[CVC_SIG_SC_RELAY_KILL] = 1u;
    rte[CVC_SIG_MOTOR_CURRENT_MOTOR_ENABLE] = 1u;
    bus_init();
    Dem_SetDtcCode(CVC_DTC_BRAKE_FAULT_RX, 0x00E202u);
    Dem_SetDtcCode(CVC_DTC_MOTOR_CUTOFF_RX, 0x00E203u);
    Dem_SetDtcCode(CVC_DTC_STEERING_FAULT_RX, 0x00D002u);
    Dem_SetDtcCode(CVC_DTC_BATT_UNDERVOLT, 0x00E401u);
    Dem_SetDtcCode(CVC_DTC_CREEP_FAULT, 0x00E204u);
    Dem_SetDtcCode(CVC_DTC_DRIVE_LOST, 0x00E205u);
    Swc_VehicleState_Init();
    Swc_VehicleState_OnEvent(CVC_EVT_SELF_TEST_PASS);
    run(CVC_INIT_HOLD_CYCLES + 1u + CVC_POST_INIT_GRACE_CYCLES);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_RUN, Swc_VehicleState_GetState());
}

void tearDown(void) {}

/* A fault that stays just long enough to be confirmed and to stop the vehicle */
static void confirmed_once(uint16 rte_id, uint16 com_id, uint32 code)
{
    rte[rte_id] = 1u;
    com_rx[com_id] = 1u;
    run(3u);
    rte[rte_id] = 0u;
    com_rx[com_id] = 0u;
    run(20u);
    TEST_ASSERT_TRUE(bus_has(code));
}

void test_Brake_fault_is_broadcast(void)
{
    confirmed_once(CVC_SIG_BRAKE_FAULT, CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS, 0x00E202u);
}

void test_Motor_cutoff_is_broadcast(void)
{
    confirmed_once(CVC_SIG_MOTOR_CUTOFF, CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE, 0x00E203u);
}

void test_Steering_fault_is_broadcast(void)
{
    confirmed_once(CVC_SIG_STEERING_FAULT, CVC_COM_SIG_STEERING_STATUS_STEER_FAULT_STATUS, 0x00D002u);
}

void test_Battery_critical_in_LIMP_is_broadcast(void)
{
    rte[CVC_SIG_MOTOR_TEMPERATURE_DERATING_PERCENT] = 50u;
    run(2u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_LIMP, Swc_VehicleState_GetState());
    rte[CVC_SIG_BATTERY_STATUS] = 0u;
    run(20u);
    TEST_ASSERT_TRUE(bus_has(0x00E401u));
}

void test_Creep_fault_is_broadcast(void)
{
    rte[CVC_SIG_TORQUE_REQUEST] = CVC_CREEP_TORQUE_THRESH + 1u;
    run(CVC_CREEP_DEBOUNCE_TICKS + 20u);
    TEST_ASSERT_EQUAL_UINT8(CVC_STATE_SAFE_STOP, Swc_VehicleState_GetState());
    TEST_ASSERT_TRUE(bus_has(0x00E204u));
}

void test_Drive_lost_is_broadcast(void)
{
    rte[CVC_SIG_TORQUE_REQUEST] = 30u;
    rte[CVC_SIG_PEDAL_POSITION] = 500u;
    rte[CVC_SIG_MOTOR_CURRENT_MOTOR_ENABLE] = 0u;
    run(5u);
    TEST_ASSERT_TRUE(bus_has(0x00E205u));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Brake_fault_is_broadcast);
    RUN_TEST(test_Motor_cutoff_is_broadcast);
    RUN_TEST(test_Steering_fault_is_broadcast);
    RUN_TEST(test_Battery_critical_in_LIMP_is_broadcast);
    RUN_TEST(test_Creep_fault_is_broadcast);
    RUN_TEST(test_Drive_lost_is_broadcast);
    return UNITY_END();
}
