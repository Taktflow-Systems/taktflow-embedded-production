/**
 * @file    test_sc_main_poll_asild.c
 * @brief   The main loop reads the CAN mailboxes while it waits for the tick (finding R11)
 * @date    2026-12-25
 *
 * @verifies SWR-SC-002, SWR-SC-025
 *
 * @copyright Taktflow Systems 2026
 */
#include <setjmp.h>
#include "unity.h"

#define main sc_app_main
#include "../src/sc_main.c"
#undef main

static jmp_buf loop_exit;
static uint8 pending_calls;
static uint8 polls;
static uint8 polls_before_receive;
static uint8 receives;

boolean rtiIsTickPending(void)
{
    pending_calls++;
    if (pending_calls > 8u) {
        longjmp(loop_exit, 1);
    }
    return (pending_calls == 4u) ? TRUE : FALSE;
}
void SC_CAN_Poll(void) { polls++; }
void SC_CAN_Receive(void) { receives++; polls_before_receive = polls; }

void gioSetDirection(uint8 port, uint8 pin, uint8 direction) { (void)port; (void)pin; (void)direction; }
void gioSetBit(uint8 port, uint8 pin, uint8 value) { (void)port; (void)pin; (void)value; }
void sc_het_led_on(void) { }
void sc_het_led_off(void) { }
void sc_het_led_set(uint8 led2, uint8 led3) { (void)led2; (void)led3; }
void systemInit(void) { }
void gioInit(void) { }
void rtiInit(void) { }
void rtiStartCounter(void) { }
void rtiClearTick(void) { }
void sc_sci_init(void) { }
void sc_sci_puts(const char* str) { (void)str; }
void sc_sci_put_uint(uint32 val) { (void)val; }
void sc_hw_debug_boot_dump(void) { }
void sc_hw_debug_periodic(void) { }
boolean hw_reset_is_power_on(void) { return TRUE; }
void SC_E2E_Init(void) { }
void SC_CAN_Init(void) { }
void SC_Heartbeat_Init(void) { }
void SC_Plausibility_Init(void) { }
void SC_Relay_Init(void) { }
void SC_LED_Init(void) { }
void SC_Watchdog_Init(void) { }
void SC_Monitoring_Init(void) { }
void SC_State_Init(void) { }
void SC_UdsShim_Init(void) { }
void SC_SelfTest_Init(void) { }
void SC_ESM_Init(void) { }
uint8 SC_SelfTest_Startup(void) { return 0u; }
void SC_Relay_Energize(void) { }
void SC_Relay_LatchAfterReset(void) { }
boolean SC_State_Transition(uint8 newState) { (void)newState; return TRUE; }
void SC_UdsShim_Poll(void) { }
void SC_Heartbeat_Monitor(void) { }
void SC_Plausibility_Check(void) { }
void SC_CreepGuard_Check(void) { }
void SC_Relay_CheckTriggers(void) { }
void SC_Relay_TryEnergize(void) { }
boolean SC_Relay_IsKilled(void) { return FALSE; }
boolean SC_Heartbeat_IsTimedOut(uint8 ecuIndex) { (void)ecuIndex; return FALSE; }
boolean SC_Heartbeat_IsContentFault(uint8 ecuIndex) { (void)ecuIndex; return FALSE; }
boolean SC_Plausibility_IsFaulted(void) { return FALSE; }
void SC_Monitoring_Update(void) { }
void SC_LED_Update(void) { }
boolean SC_ESM_IsErrorActive(void) { return FALSE; }
void SC_CAN_MonitorBus(void) { }
void SC_SelfTest_Runtime(void) { }
boolean SC_SelfTest_StackCanaryOk(void) { return TRUE; }
boolean SC_SelfTest_IsHealthy(void) { return TRUE; }
boolean SC_CAN_IsBusOff(void) { return FALSE; }
void SC_Watchdog_Feed(boolean allChecksOk) { (void)allChecksOk; }

void setUp(void) { pending_calls = 0u; polls = 0u; receives = 0u; polls_before_receive = 0u; }
void tearDown(void) { }

void test_mailboxes_are_read_in_every_pass_of_the_wait(void)
{
    if (setjmp(loop_exit) == 0) {
        (void)sc_app_main();
    }
    TEST_ASSERT_EQUAL_UINT8(1u, receives);             /* judged once per tick */
    TEST_ASSERT_EQUAL_UINT8(3u, polls_before_receive); /* three waiting passes */
    TEST_ASSERT_EQUAL_UINT8(7u, polls);                /* and again after the cycle */
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_mailboxes_are_read_in_every_pass_of_the_wait);
    return UNITY_END();
}
