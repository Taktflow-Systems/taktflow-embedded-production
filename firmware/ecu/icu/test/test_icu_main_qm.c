/** @file test_icu_main_qm.c -- main() of the ICU runs with stubs for two heartbeats of its loop
 *  @verifies SWR-ICU-001 */
#include <setjmp.h>
#include <stdlib.h>
#include "unity.h"

#define main icu_main
#include "../src/icu_main.c"
#undef main

#define PERIOD_MS     50u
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
static uint32  mock_last_tick_us;

/** @verifies SWR-ICU-001 -- a heartbeat every 500 ms with alive counter and ECU id */
void test_heartbeat_every_500_ms(void)
{
    TEST_ASSERT_EQUAL_UINT32(4u, mock_sends);
    TEST_ASSERT_EQUAL_UINT8(1u, mock_signal[3]);
    TEST_ASSERT_EQUAL_UINT8(4u, mock_signal[4]);
}

/** @verifies SWR-ICU-001 -- the 1 ms scheduler gets every millisecond of the loop */
void test_scheduler_runs_once_per_millisecond(void)
{
    TEST_ASSERT_EQUAL_UINT32((uint32)TICKS_TO_RUN * PERIOD_MS, mock_rte_calls);
}

/** @verifies SWR-ICU-001 -- the loop keeps its period and pumps the transmit path every tick */
void test_loop_period_and_transmit_pump(void)
{
    TEST_ASSERT_EQUAL_UINT32((uint32)(TICKS_TO_RUN - 1u) * PERIOD_MS * 1000u, mock_last_tick_us - mock_first_tick_us);
    TEST_ASSERT_EQUAL_UINT32((uint32)TICKS_TO_RUN - 1u, mock_can_writes);
}

void setUp(void) { }
void tearDown(void) { }

int main(void)
{
    (void)unsetenv("TERM");  /* headless */
    if (setjmp(loop_left) == 0) {
        (void)icu_main();
    }

    UNITY_BEGIN();
    RUN_TEST(test_heartbeat_every_500_ms);
    RUN_TEST(test_scheduler_runs_once_per_millisecond);
    RUN_TEST(test_loop_period_and_transmit_pump);
    return UNITY_END();
}

/* ---- Stubs of everything icu_main.c links to ---- */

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

const Rte_ConfigType icu_rte_config;
const Com_ConfigType icu_com_config;
void Can_Init(const Can_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void CanIf_Init(const CanIf_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void PduR_Init(const PduR_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void Com_Init(const Com_ConfigType* ConfigPtr) { (void)ConfigPtr; }
void Rte_Init(const Rte_ConfigType* ConfigPtr) { (void)ConfigPtr; }
Std_ReturnType Can_SetControllerMode(uint8 Controller, Can_StateType Mode) { (void)Controller; (void)Mode; return E_OK; }
void Can_MainFunction_BusOff(void) { }
void Swc_Dashboard_Init(void) { }
void Swc_DtcDisplay_Init(void) { }
WINDOW* initscr(void) { return NULL; }
int endwin(void) { return 0; }
int cbreak(void) { return 0; }
int noecho(void) { return 0; }
int start_color(void) { return 0; }
int curs_set(int v) { (void)v; return 0; }
int init_pair(short a, short b, short c) { (void)a; (void)b; (void)c; return 0; }
