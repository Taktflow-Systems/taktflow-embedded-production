/**
 * @file    test_IoHwAb_current_raw_asila.c
 * @brief   Raw motor current read of the POSIX IoHwAb (SWR-RZC-008)
 * @author  Taktflow Embedded
 * @date    2026
 */
#include "unity.h"

#include "../../../bsw/ecual/IoHwAb/src/IoHwAb_Posix.c"

void Det_ReportError(uint16 ModuleId, uint8 InstanceId, uint8 ApiId, uint8 ErrorId)
{
    (void)ModuleId;
    (void)InstanceId;
    (void)ApiId;
    (void)ErrorId;
}

void Dio_WriteChannel(uint8 Channel, uint8 Level)
{
    (void)Channel;
    (void)Level;
}

void Pwm_SetDutyCycle(uint8 ChannelNumber, uint16 DutyCycle)
{
    (void)ChannelNumber;
    (void)DutyCycle;
}

void Pwm_SetOutputToIdle(uint8 ChannelNumber)
{
    (void)ChannelNumber;
}

static const IoHwAb_ConfigType test_config;

void setUp(void)
{
    IoHwAb_Init(&test_config);
}

void tearDown(void) { }

/** @verifies SWR-RZC-008 -- no current reads as mid-rail counts, not milliamps */
void test_Raw_zero_current_is_mid_rail(void)
{
    uint16 counts = 0u;
    TEST_ASSERT_EQUAL_UINT8(E_OK, IoHwAb_ReadMotorCurrentRaw(&counts));
    TEST_ASSERT_EQUAL_UINT16(2048u, counts);
}

/** @verifies SWR-RZC-008 -- counts follow the ACS723 100 mV/A and stop at full scale */
void test_Raw_follows_injected_current(void)
{
    uint16 counts = 0u;
    IoHwAb_Posix_SetSensorValue(IOHWAB_SENSOR_MOTOR_CURRENT, 10000u);
    (void)IoHwAb_ReadMotorCurrentRaw(&counts);
    TEST_ASSERT_EQUAL_UINT16(3289u, counts);
    IoHwAb_Posix_SetSensorValue(IOHWAB_SENSOR_MOTOR_CURRENT, 40000u);
    (void)IoHwAb_ReadMotorCurrentRaw(&counts);
    TEST_ASSERT_EQUAL_UINT16(4095u, counts);
}

void test_Raw_null_pointer(void)
{
    TEST_ASSERT_EQUAL_UINT8(E_NOT_OK, IoHwAb_ReadMotorCurrentRaw(NULL_PTR));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Raw_zero_current_is_mid_rail);
    RUN_TEST(test_Raw_follows_injected_current);
    RUN_TEST(test_Raw_null_pointer);
    return UNITY_END();
}
