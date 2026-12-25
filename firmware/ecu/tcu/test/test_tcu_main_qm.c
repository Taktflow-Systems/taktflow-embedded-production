/** @file test_tcu_main_qm.c -- main() of the TCU runs with stubs for two heartbeats of its loop
 *  @verifies SWR-TCU-001 */
#include <setjmp.h>
#include <stdlib.h>
#include "unity.h"

#define main tcu_main
#include "../src/tcu_main.c"
#undef main

#define PERIOD_MS     TCU_RTE_PERIOD_MS
#define HB_TICKS      (500u / PERIOD_MS)
#define TICKS_TO_RUN  ((2u * HB_TICKS) + 1u)  /* two heartbeats, then one more tick */

static jmp_buf loop_left;
static uint8   mock_signal[16];
static uint32  mock_sends;
static uint32  mock_ticks;
static uint32  mock_rte_calls;
static uint32  mock_can_writes;
static uint32  mock_now_us;
static uint32  mock_first_tick_us;
static CanTp_ConfigType mock_cantp_cfg;
static Dcm_ObdFuncType mock_obd_handler;
static uint32  mock_last_tick_us;

/** @verifies SWR-TCU-001 -- a heartbeat every 500 ms with alive counter and ECU id */
void test_heartbeat_every_500_ms(void)
{
    TEST_ASSERT_EQUAL_UINT32(4u, mock_sends);
    TEST_ASSERT_EQUAL_UINT8(1u, mock_signal[3]);
    TEST_ASSERT_EQUAL_UINT8(7u, mock_signal[4]);
}

/** @verifies SWR-TCU-001 -- the 1 ms scheduler gets every millisecond of the loop */
void test_scheduler_runs_once_per_millisecond(void)
{
    TEST_ASSERT_EQUAL_UINT32((uint32)TICKS_TO_RUN * PERIOD_MS, mock_rte_calls);
}

/** @verifies SWR-TCU-001 -- the loop keeps its period and pumps the transmit path every tick */
void test_loop_period_and_transmit_pump(void)
{
    TEST_ASSERT_EQUAL_UINT32((uint32)(TICKS_TO_RUN - 1u) * PERIOD_MS * 1000u, mock_last_tick_us - mock_first_tick_us);
    TEST_ASSERT_EQUAL_UINT32((uint32)TICKS_TO_RUN - 1u, mock_can_writes);
}

/** @verifies SWR-TCU-012 -- CanTp knows which PDU is the physical one; every other id is functional */
void test_cantp_channel_names_the_physical_request(void)
{
    TEST_ASSERT_EQUAL_UINT16(TCU_COM_RX_UDS_PHYS_REQ_TCU, mock_cantp_cfg.rxPduId);
}

/** @verifies SWR-TCU-011 -- the OBD handler frames mode, PID and data */
void test_obd_handler_is_registered_and_frames_the_answer(void)
{
    const uint8 rpm[] = { 0x01u, 0x0Cu };
    uint8 rsp[DCM_TX_BUF_SIZE];
    PduLengthType n = 0u;
    TEST_ASSERT_NOT_NULL(mock_obd_handler);
    TEST_ASSERT_EQUAL_HEX8(0u, mock_obd_handler(rpm, 2u, rsp, &n));
    TEST_ASSERT_EQUAL_UINT16(4u, n);
    TEST_ASSERT_EQUAL_HEX8(0x41u, rsp[0]);
    TEST_ASSERT_EQUAL_HEX8(0x0Cu, rsp[1]);
    TEST_ASSERT_EQUAL_HEX8(0xABu, rsp[3]);
    TEST_ASSERT_EQUAL_HEX8(0x13u, mock_obd_handler(rpm, 1u, rsp, &n));
}

void setUp(void) { }
void tearDown(void) { }

int main(void)
{
    (void)unsetenv("TERM");  /* headless */
    if (setjmp(loop_left) == 0) {
        (void)tcu_main();
    }

    UNITY_BEGIN();
    RUN_TEST(test_heartbeat_every_500_ms);
    RUN_TEST(test_scheduler_runs_once_per_millisecond);
    RUN_TEST(test_loop_period_and_transmit_pump);
    RUN_TEST(test_cantp_channel_names_the_physical_request);
    RUN_TEST(test_obd_handler_is_registered_and_frames_the_answer);
    return UNITY_END();
}

/* ---- Stubs of everything tcu_main.c links to ---- */

void Sil_Time_Sleep(uint32 us) { mock_now_us += us; }
uint32 Sil_Time_GetTickUs(void) { return mock_now_us; }
void Rte_MainFunction(void) { mock_rte_calls++; }
void Can_MainFunction_Read(void) { }
void Com_MainFunction_Rx(void) { }
void Can_MainFunction_Write(void) { mock_can_writes++; }

/* Called once per tick; leaves the loop in the last one, before its Can_MainFunction_Write */
void Com_MainFunction_Tx(void)
{
    if (mock_ticks == 0u) {
        mock_first_tick_us = mock_now_us;
    }
    mock_last_tick_us = mock_now_us;
    mock_ticks++;
    if (mock_ticks >= TICKS_TO_RUN) {
        longjmp(loop_left, 1);
    }
}

Std_ReturnType Com_SendSignal(Com_SignalIdType SignalId, const void* SignalDataPtr)
{
    mock_signal[SignalId % 16u] = *(const uint8*)SignalDataPtr;
    mock_sends++;
    return E_OK;
}

const Rte_ConfigType tcu_rte_config;
const Com_ConfigType tcu_com_config;
void Can_Init(const Can_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void CanIf_Init(const CanIf_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void PduR_Init(const PduR_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void Com_Init(const Com_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void Rte_Init(const Rte_ConfigType* ConfigPtr) { (void)ConfigPtr; }
Std_ReturnType Can_SetControllerMode(uint8 Controller, Can_StateType Mode) { (void)Controller; (void)Mode; return E_OK; }
void Can_MainFunction_BusOff(void) { }
const CanIf_ConfigType tcu_canif_config;
const PduR_ConfigType tcu_pdur_config;
const Dcm_ConfigType tcu_dcm_config;
void CanTp_Init(const CanTp_ConfigType* ConfigPtr) { mock_cantp_cfg = *ConfigPtr; }
void Dcm_Init(const Dcm_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void Dem_Init(const void* ConfigPtr) { (void)ConfigPtr; }
void Swc_UdsServer_Init(void) { }
void Swc_DtcStore_Init(void) { }
void Swc_Obd2Pids_Init(void) { }
void Dcm_SetObdHandler(Dcm_ObdFuncType Handler) { mock_obd_handler = Handler; }
Std_ReturnType Swc_Obd2Pids_HandleRequest(uint8 mode, uint8 pid, uint8* response, uint16* len)
{
    (void)mode;
    (void)pid;
    response[0] = 0x12u;
    response[1] = 0xABu;
    *len = 2u;
    return E_OK;
}
void Swc_DtcStore_10ms(void) { }
void CanTp_MainFunction(void) { }
void Dcm_MainFunction(void) { }
