/**
 * @file    test_fzc_lidar_standin_qm.c
 * @brief   SIL lidar path: feeder hands the CAN distance to the UART stand-in (R16)
 * @author  Taktflow
 * @date    2026-12-25
 */
#include "unity.h"
#include "../../../platform/posix/src/Uart_Posix.c"
#include "../src/Swc_FzcSensorFeeder.c"

static uint32 mock_distance;

Std_ReturnType Rte_Read(Rte_SignalIdType SignalId, uint32* DataPtr)
{
    *DataPtr = (SignalId == FZC_SIG_FZC_VIRTUAL_SENSORS_LIDAR_DISTANCE_CM) ? mock_distance : 0u;
    return E_OK;
}

void IoHwAb_Inject_SetSensorValue(uint8 SensorId, uint16 Value)
{
    (void)SensorId;
    (void)Value;
}

void setUp(void)
{
    mock_distance = 0u;
    TEST_ASSERT_EQUAL_UINT8(E_OK, Uart_Hw_Init(115200u));
}

void tearDown(void) {}

static uint8 read_all(uint8* out)
{
    uint8 got = 0u;
    (void)Uart_Hw_ReadRx(out, 32u, &got);
    return got;
}

void test_no_sensor_frame_yet_gives_no_uart_bytes(void)
{
    uint8 buf[32];
    Swc_FzcSensorFeeder_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(0u, Uart_Hw_GetRxCount());
    TEST_ASSERT_EQUAL_UINT8(0u, read_all(buf));
}

void test_distance_arrives_as_one_tfmini_frame_per_cycle(void)
{
    uint8 buf[32];
    uint8 sum = 0u;
    uint8 i;

    mock_distance = 0x0123u;
    Swc_FzcSensorFeeder_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(9u, Uart_Hw_GetRxCount());
    TEST_ASSERT_EQUAL_UINT8(9u, read_all(buf));
    TEST_ASSERT_EQUAL_HEX8(0x59u, buf[0]);
    TEST_ASSERT_EQUAL_HEX8(0x59u, buf[1]);
    TEST_ASSERT_EQUAL_UINT16(0x0123u, (uint16)(buf[2] | (buf[3] << 8u)));
    TEST_ASSERT_TRUE((uint16)(buf[4] | (buf[5] << 8u)) >= 100u);
    for (i = 0u; i < 8u; i++) {
        sum = (uint8)(sum + buf[i]);
    }
    TEST_ASSERT_EQUAL_HEX8(sum, buf[8]);
}

void test_unread_frames_do_not_pile_up(void)
{
    uint8 buf[32];

    mock_distance = 100u;
    Swc_FzcSensorFeeder_MainFunction();
    mock_distance = 200u;
    Swc_FzcSensorFeeder_MainFunction();
    TEST_ASSERT_EQUAL_UINT8(9u, read_all(buf));
    TEST_ASSERT_EQUAL_UINT8(200u, buf[2]);
}

void test_partial_reads_continue_the_frame(void)
{
    uint8 buf[32];
    uint8 got = 0u;

    mock_distance = 300u;
    Swc_FzcSensorFeeder_MainFunction();
    (void)Uart_Hw_ReadRx(buf, 2u, &got);
    TEST_ASSERT_EQUAL_UINT8(2u, got);
    TEST_ASSERT_EQUAL_UINT8(7u, Uart_Hw_GetRxCount());
    TEST_ASSERT_EQUAL_UINT8(7u, read_all(buf));
    TEST_ASSERT_EQUAL_UINT8(300u & 0xFFu, buf[0]);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_no_sensor_frame_yet_gives_no_uart_bytes);
    RUN_TEST(test_distance_arrives_as_one_tfmini_frame_per_cycle);
    RUN_TEST(test_unread_frames_do_not_pile_up);
    RUN_TEST(test_partial_reads_continue_the_frame);
    return UNITY_END();
}
