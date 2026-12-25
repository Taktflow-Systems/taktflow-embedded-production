/** @file test_sc_relay_status_asild.c -- relay report of the POSIX build; test_sc_relay_asild.c drops the platform defines
 *  @verifies SWR-SC-010, SWR-SC-030 */
#include "unity.h"
#include "../src/sc_relay.c"

/* Start interlock inputs: not under test here, see test_sc_start_interlock_asild */
boolean SC_Heartbeat_IsAllAlive(void) { return FALSE; }
boolean SC_CAN_GetMessage(uint8 mbIndex, uint8* data, uint8* dlc)
{ (void)mbIndex; (void)data; (void)dlc; return TRUE; }  /* a present current, SD-06 */
void SC_Plausibility_EndStartupGrace(void) {}
void SC_Heartbeat_EndStartupGrace(void) {}

static uint8 mock_relay_pin;

void gioSetBit(uint8 port, uint8 pin, uint8 value)
{
    if ((port == SC_GIO_PORT_A) && (pin == SC_PIN_RELAY)) {
        mock_relay_pin = value;
    }
}

uint8 gioGetBit(uint8 port, uint8 pin)
{
    (void)port;
    (void)pin;
    return mock_relay_pin;
}

static boolean mock_heartbeat_confirmed;
static boolean mock_plausibility_faulted;

boolean SC_Heartbeat_IsAnyConfirmed(void)     { return mock_heartbeat_confirmed; }
boolean SC_Plausibility_IsFaulted(void)       { return mock_plausibility_faulted; }
boolean SC_Plausibility_IsCreepFaulted(void)  { return FALSE; }
boolean SC_SelfTest_IsHealthy(void)           { return TRUE; }
boolean SC_SelfTest_IsStartupPassed(void)     { return TRUE; }
boolean SC_ESM_IsErrorActive(void)            { return FALSE; }
boolean SC_CAN_IsEStopActive(void)            { return FALSE; }
boolean SC_CAN_IsBusOff(void)                 { return FALSE; }
boolean SC_CAN_IsBusSilent(void)              { return FALSE; }
boolean SC_E2E_IsAnyCriticalFailed(void)      { return FALSE; }

void setUp(void)
{
    mock_relay_pin            = 0u;
    mock_heartbeat_confirmed  = FALSE;
    mock_plausibility_faulted = FALSE;
    SC_Relay_Init();
    SC_Relay_Energize();
}

void tearDown(void) { }

static void assert_reported_open(void)
{
    SC_Relay_CheckTriggers();
    TEST_ASSERT_EQUAL_UINT8(0u, mock_relay_pin);
    TEST_ASSERT_TRUE(SC_Relay_IsKilled());
}

/** @verifies SWR-SC-030 -- an energised relay is not reported as killed */
void test_energised_relay_is_reported_energised(void)
{
    SC_Relay_CheckTriggers();
    TEST_ASSERT_EQUAL_UINT8(1u, mock_relay_pin);
    TEST_ASSERT_FALSE(SC_Relay_IsKilled());
}

/** @verifies SWR-SC-030 -- a relay opened on a heartbeat timeout is reported open */
void test_heartbeat_kill_is_reported(void)
{
    mock_heartbeat_confirmed = TRUE;
    assert_reported_open();
}

/** @verifies SWR-SC-030 -- a relay opened on a plausibility fault is reported open */
void test_plausibility_kill_is_reported(void)
{
    mock_plausibility_faulted = TRUE;
    assert_reported_open();
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_energised_relay_is_reported_energised);
    RUN_TEST(test_heartbeat_kill_is_reported);
    RUN_TEST(test_plausibility_kill_is_reported);
    return UNITY_END();
}
