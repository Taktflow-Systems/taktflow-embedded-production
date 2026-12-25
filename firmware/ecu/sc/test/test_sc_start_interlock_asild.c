/**
 * @file    test_sc_start_interlock_asild.c
 * @brief   Relay start interlock and reset latch (SSR-SC-006, -007, -018, finding R18)
 * @author  Taktflow
 * @date    2026-12-25
 */
#include "unity.h"
#include "../src/sc_relay.c"
#include "../src/sc_heartbeat.c"
#include "../src/sc_plausibility.c"

static uint8 mock_relay_pin;
static boolean mock_relay_ever_closed;
static boolean mock_current_seen;
static uint16 mock_current_ma;

void gioSetBit(uint8 port, uint8 pin, uint8 value)
{
    if ((port == SC_GIO_PORT_A) && (pin == SC_PIN_RELAY)) {
        mock_relay_pin = value;
        if (value != 0u) {
            mock_relay_ever_closed = TRUE;
        }
    }
}
uint8 gioGetBit(uint8 port, uint8 pin) { (void)port; (void)pin; return mock_relay_pin; }

boolean SC_CAN_GetMessage(uint8 mbIndex, uint8* data, uint8* dlc)
{
    uint8 i;
    for (i = 0u; i < SC_CAN_DLC; i++) {
        data[i] = 0u;
    }
    *dlc = SC_CAN_DLC;
    if (mbIndex == SC_MB_IDX_MOTOR_CURRENT) {
        data[2] = (uint8)(mock_current_ma & 0xFFu);
        data[3] = (uint8)(mock_current_ma >> 8u);
        return mock_current_seen;
    }
    return TRUE;
}
boolean SC_CAN_IsEStopActive(void) { return FALSE; }
boolean SC_CAN_IsBusSilent(void) { return FALSE; }
boolean SC_CAN_IsBusOff(void) { return FALSE; }
boolean SC_E2E_IsAnyCriticalFailed(void) { return FALSE; }
boolean SC_SelfTest_IsHealthy(void) { return TRUE; }
boolean SC_ESM_IsErrorActive(void) { return FALSE; }

/* One 10 ms cycle in the order of the main loop; alive is a bit mask of the ECUs that send */
static void cycle(uint8 alive)
{
    uint8 i;
    for (i = 0u; i < SC_ECU_COUNT; i++) {
        if ((alive & (1u << i)) != 0u) {
            SC_Heartbeat_NotifyRx(i);
        }
    }
    SC_Heartbeat_Monitor();
    SC_Plausibility_Check();
    SC_CreepGuard_Check();
    SC_Relay_CheckTriggers();
    SC_Relay_TryEnergize();
}

static void cycles(uint16 n, uint8 alive)
{
    uint16 i;
    for (i = 0u; i < n; i++) {
        cycle(alive);
    }
}

void setUp(void)
{
    relay_killed = FALSE;
    mock_relay_pin = 0u;
    mock_relay_ever_closed = FALSE;
    mock_current_seen = TRUE;
    mock_current_ma = 0u;
    SC_Heartbeat_Init();
    SC_Plausibility_Init();
    SC_Relay_Init();
}

void tearDown(void) {}

void test_relay_stays_open_until_all_three_heartbeats(void)
{
    cycles(10u, 0x03u);
    TEST_ASSERT_EQUAL_UINT8(0u, mock_relay_pin);
    TEST_ASSERT_FALSE(SC_Relay_IsEnergized());
    cycle(0x07u);
    TEST_ASSERT_EQUAL_UINT8(1u, mock_relay_pin);
    TEST_ASSERT_TRUE(SC_Relay_IsEnergized());
}

void test_stale_heartbeat_does_not_count(void)
{
    cycle(0x01u);
    cycles(SC_HB_TIMEOUT_TICKS, 0x00u);
    cycle(0x06u);
    TEST_ASSERT_EQUAL_UINT8(0u, mock_relay_pin);
}

void test_relay_stays_open_without_motor_current_report(void)
{
    mock_current_seen = FALSE;
    cycles(3u, 0x07u);
    TEST_ASSERT_EQUAL_UINT8(0u, mock_relay_pin);
}

void test_relay_stays_open_while_current_flows(void)
{
    mock_current_ma = (uint16)(SC_CREEP_CURRENT_THRESH + 1u);
    cycles(3u, 0x07u);
    TEST_ASSERT_EQUAL_UINT8(0u, mock_relay_pin);
    /* Never closed: the creep guard must not be what opens it again */
    TEST_ASSERT_FALSE(mock_relay_ever_closed);
    TEST_ASSERT_FALSE(SC_Relay_IsKilled());
}

/** @verifies SWR-SC-004 -- a closed relay needs all heartbeats, also inside the start-up grace (SG-008) */
void test_a_heartbeat_lost_after_the_close_opens_the_relay_during_the_grace(void)
{
    cycle(0x07u);
    TEST_ASSERT_EQUAL_UINT8(1u, mock_relay_pin);
    cycles((uint16)(SC_HB_TIMEOUT_TICKS + SC_HB_CONFIRM_TICKS + 1u), 0x03u);
    TEST_ASSERT_EQUAL_UINT8(0u, mock_relay_pin);
    TEST_ASSERT_TRUE(SC_Relay_IsKilled());
}

/* The age of a heartbeat at the close counts: the time to the timeout does not start again */
void test_the_age_of_a_heartbeat_at_the_close_counts(void)
{
    cycle(0x04u);
    cycles((uint16)(SC_HB_TIMEOUT_TICKS - 4u), 0x00u);
    cycle(0x03u);
    TEST_ASSERT_EQUAL_UINT8(1u, mock_relay_pin);
    cycles((uint16)(SC_HB_CONFIRM_TICKS + 4u), 0x03u);
    TEST_ASSERT_EQUAL_UINT8(0u, mock_relay_pin);
}

void test_relay_stays_open_while_a_heartbeat_is_timed_out(void)
{
    /* RZC silent through the grace until timed out, then one heartbeat: young, but not recovered */
    cycles((uint16)(SC_HB_STARTUP_GRACE_TICKS + SC_HB_TIMEOUT_TICKS), 0x03u);
    TEST_ASSERT_TRUE(SC_Heartbeat_IsTimedOut(SC_ECU_RZC));
    cycle(0x07u);
    TEST_ASSERT_TRUE(SC_Heartbeat_IsTimedOut(SC_ECU_RZC));
    TEST_ASSERT_FALSE(SC_Relay_IsKilled());
    TEST_ASSERT_FALSE(mock_relay_ever_closed);
}

void test_relay_stays_open_with_a_heartbeat_content_fault(void)
{
    const uint8 two_faults[SC_CAN_DLC] = { 0u, 0u, 0u, 0x31u, 0u, 0u, 0u, 0u };
    uint8 i;

    for (i = 0u; i < SC_HB_FAULT_ESCALATE_MAX; i++) {
        SC_Heartbeat_ValidateContent(SC_ECU_FZC, two_faults);
    }
    cycles(3u, 0x07u);
    TEST_ASSERT_TRUE(SC_Heartbeat_IsContentFault(SC_ECU_FZC));
    TEST_ASSERT_FALSE(mock_relay_ever_closed);
}

void test_creep_guard_acts_as_soon_as_the_relay_is_closed(void)
{
    cycle(0x07u);
    TEST_ASSERT_EQUAL_UINT8(1u, mock_relay_pin);
    mock_current_ma = 26000u;   /* shorted bridge: current flows once the relay is closed */
    cycles(SC_CREEP_DEBOUNCE_CYCLES + 1u, 0x07u);
    TEST_ASSERT_EQUAL_UINT8(0u, mock_relay_pin);
    TEST_ASSERT_TRUE(SC_Relay_IsKilled());
}

void test_reset_without_power_cycle_keeps_the_relay_open(void)
{
    SC_Relay_LatchAfterReset();
    cycles(50u, 0x07u);
    SC_Relay_Energize();
    TEST_ASSERT_EQUAL_UINT8(0u, mock_relay_pin);
    TEST_ASSERT_TRUE(SC_Relay_IsKilled());
    TEST_ASSERT_EQUAL_UINT8(SC_KILL_REASON_RESET, SC_Relay_GetKillReason());
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_relay_stays_open_until_all_three_heartbeats);
    RUN_TEST(test_stale_heartbeat_does_not_count);
    RUN_TEST(test_relay_stays_open_without_motor_current_report);
    RUN_TEST(test_relay_stays_open_while_current_flows);
    RUN_TEST(test_a_heartbeat_lost_after_the_close_opens_the_relay_during_the_grace);
    RUN_TEST(test_the_age_of_a_heartbeat_at_the_close_counts);
    RUN_TEST(test_relay_stays_open_while_a_heartbeat_is_timed_out);
    RUN_TEST(test_relay_stays_open_with_a_heartbeat_content_fault);
    RUN_TEST(test_creep_guard_acts_as_soon_as_the_relay_is_closed);
    RUN_TEST(test_reset_without_power_cycle_keeps_the_relay_open);
    return UNITY_END();
}
