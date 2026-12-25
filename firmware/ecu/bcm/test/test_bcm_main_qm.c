/** @file test_bcm_main_qm.c -- main() of the BCM runs with stubs until its first heartbeat
 *  @verifies SWR-BCM-012 */
#include <setjmp.h>
#include "unity.h"

#define main bcm_main
#include "../src/bcm_main.c"
#undef main

#define HB_TICKS      (500u / BCM_RTE_PERIOD_MS)
#define TICKS_TO_RUN  ((2u * HB_TICKS) + 1u)  /* two heartbeats, then one more tick */

static jmp_buf loop_left;
static uint32  mock_slots[256];
static uint16  mock_ticks;
static uint32  mock_rte_calls;

/** @verifies SWR-BCM-012 -- alive counter and ECU id are in the slots Com sends */
void test_heartbeat_reaches_the_signals_com_sends(void)
{
    TEST_ASSERT_EQUAL_UINT32(6u, mock_slots[BCM_SIG_BCM_HEARTBEAT_ECU_ID]);
    TEST_ASSERT_EQUAL_UINT32(1u, mock_slots[BCM_SIG_BCM_HEARTBEAT_ALIVE_COUNTER]);
}

/** @verifies SWR-BCM-012 -- the 1 ms scheduler gets every millisecond of the 10 ms loop */
void test_scheduler_runs_once_per_millisecond(void)
{
    TEST_ASSERT_EQUAL_UINT32((uint32)TICKS_TO_RUN * BCM_RTE_PERIOD_MS, mock_rte_calls);
}

void setUp(void) { }
void tearDown(void) { }

int main(void)
{
    if (setjmp(loop_left) == 0) {
        (void)bcm_main();
    }

    UNITY_BEGIN();
    RUN_TEST(test_heartbeat_reaches_the_signals_com_sends);
    RUN_TEST(test_scheduler_runs_once_per_millisecond);
    return UNITY_END();
}

/* ---- Stubs of everything bcm_main.c links to ---- */

const Rte_ConfigType bcm_rte_config;
const Com_ConfigType bcm_com_config;

void Can_Init(const Can_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void CanIf_Init(const CanIf_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void PduR_Init(const PduR_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void Com_Init(const Com_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void Dem_Init(const void* ConfigPtr) { (void)ConfigPtr; }
void Rte_Init(const Rte_ConfigType* ConfigPtr) { (void)ConfigPtr; }
Std_ReturnType BCM_CAN_Init(void) { return E_OK; }
void Swc_Lights_Init(void) { }
void Swc_Indicators_Init(void) { }
void Swc_DoorLock_Init(void) { }
Std_ReturnType Can_SetControllerMode(uint8 Controller, Can_StateType Mode)
{
    (void)Controller;
    (void)Mode;
    return E_OK;
}
static uint32 mock_now_us;
void Sil_Time_Sleep(uint32 us) { mock_now_us += us; }
uint32 Sil_Time_GetTickUs(void) { return mock_now_us; }
void Can_MainFunction_Read(void) { }
void Com_MainFunction_Rx(void) { }
void Rte_MainFunction(void) { mock_rte_calls++; }
void Can_MainFunction_Write(void) { }

void Com_MainFunction_Tx(void)
{
    mock_ticks++;
    if (mock_ticks >= TICKS_TO_RUN) {
        longjmp(loop_left, 1);
    }
}

Std_ReturnType Com_SendSignal(Com_SignalIdType SignalId, const void* SignalDataPtr)
{
    (void)SignalId;
    (void)SignalDataPtr;
    return E_OK;
}

Std_ReturnType Rte_Read(Rte_SignalIdType SignalId, uint32* DataPtr)
{
    *DataPtr = mock_slots[SignalId % 256u];
    return E_OK;
}

Std_ReturnType Rte_Write(Rte_SignalIdType SignalId, uint32 Data)
{
    mock_slots[SignalId % 256u] = Data;
    return E_OK;
}
