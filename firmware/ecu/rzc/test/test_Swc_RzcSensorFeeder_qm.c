/** @file test_Swc_RzcSensorFeeder_qm.c -- simulated sensors reach the ADC stand-in within 1 ms, as on the ECU
 *  @verifies SWR-RZC-005 */
#include "unity.h"
#include "../src/Swc_RzcSensorFeeder.c"

static uint32 mock_current;
static uint32 mock_rpm;
static uint16 fed_current;
static uint32 fed_encoder;

Std_ReturnType Rte_Read(Rte_SignalIdType id, uint32* value)
{
    if (id == RZC_SIG_RZC_VIRTUAL_SENSORS_MOTOR_CURRENT_M_A) { *value = mock_current; }
    if (id == RZC_SIG_RZC_VIRTUAL_SENSORS_BATT_VOLTAGE_M_V)  { *value = 12600u; }
    if (id == RZC_SIG_RZC_VIRTUAL_SENSORS_MOTOR_SPEED_RPM)   { *value = mock_rpm; }
    return E_OK;
}

void IoHwAb_Inject_SetSensorValue(uint8 channel, uint16 value)
{
    if (channel == IOHWAB_INJECT_MOTOR_CURRENT) { fed_current = value; }
}

void IoHwAb_Inject_SetEncoderValue(uint8 channel, uint32 count, uint8 direction)
{
    (void)channel; (void)direction;
    fed_encoder = count;
}

void setUp(void)
{
    mock_current = 0u; mock_rpm = 0u; fed_current = 0u; fed_encoder = 0u;
    Swc_RzcSensorFeeder_Init();
}

void tearDown(void) { }

/** @verifies SWR-RZC-005 -- a new current is visible after one call, a 1 kHz conversion has no 10 ms delay */
void test_a_new_current_is_fed_by_the_next_call(void)
{
    mock_current = 9500u;
    Swc_RzcSensorFeeder_MainFunction();
    TEST_ASSERT_EQUAL_UINT16(9500u, fed_current);
    mock_current = 0u;
    Swc_RzcSensorFeeder_MainFunction();
    TEST_ASSERT_EQUAL_UINT16(0u, fed_current);
}

/** @verifies SWR-RZC-005 -- the encoder still counts for the real time: ten calls of 1 ms are 10 ms */
void test_encoder_counts_follow_time_and_not_calls(void)
{
    uint8 i;

    mock_rpm = 6000u;   /* one turn in 10 ms */
    for (i = 0u; i < 100u; i++) {
        Swc_RzcSensorFeeder_MainFunction();
    }
    TEST_ASSERT_EQUAL_UINT32(10u * RZC_ENCODER_PPR, fed_encoder);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_a_new_current_is_fed_by_the_next_call);
    RUN_TEST(test_encoder_counts_follow_time_and_not_calls);
    return UNITY_END();
}
