/**
 * @file    test_sc_timing_target_asild.c
 * @brief   SC with the target timing header: the reactions of the real controller
 * @date    2026-12-25
 *
 * @verifies SWR-SC-002, SWR-SC-003, SWR-SC-023
 *
 * @details Same include order as TIMING=target: the TMS570 platform header
 *          shadows the POSIX one, the platform macro stays as the build set it.
 *
 * @copyright Taktflow Systems 2026
 */
#include "unity.h"
#include "../../../platform/tms570/include/Sc_Cfg_Platform.h"
#include "../src/sc_e2e.c"
#include "../src/sc_can.c"

static uint8   mb_data[SC_MB_COUNT][SC_CAN_DLC];
static boolean mb_new[SC_MB_COUNT];
static uint8   hb_count;

boolean dcan1_get_mailbox_data(uint8 mbIndex, uint8* data, uint8* dlc)
{
    uint8 i;
    if (mb_new[mbIndex] == FALSE) {
        return FALSE;
    }
    for (i = 0u; i < SC_CAN_DLC; i++) {
        data[i] = mb_data[mbIndex][i];
    }
    *dlc = SC_CAN_DLC;
    mb_new[mbIndex] = FALSE;
    return TRUE;
}

uint32 dcan1_reg_read(uint32 offset) { (void)offset; return 0u; }
void dcan1_reg_write(uint32 offset, uint32 value) { (void)offset; (void)value; }
void dcan1_setup_mailboxes(void) { }
void canInit(void) { }
void dcan1_transmit(uint8 mbIndex, const uint8* data, uint8 dlc) { (void)mbIndex; (void)data; (void)dlc; }
boolean dcan1_get_diag_request(uint8* data, uint8* dlc) { (void)data; (void)dlc; return FALSE; }
void SC_Heartbeat_NotifyRx(uint8 ecuIndex) { (void)ecuIndex; hb_count++; }
void SC_Heartbeat_ValidateContent(uint8 ecuIndex, const uint8* payload) { (void)ecuIndex; (void)payload; }

/* One CVC heartbeat through the real E2E check; a bad one has a wrong CRC */
static void rx_cvc_heartbeat(uint8 alive, boolean good)
{
    uint8 input[7] = {0u, 0u, 0u, 0u, 0u, 0u, SC_E2E_CVC_HB_DATA_ID};
    uint8* frame = mb_data[SC_MB_IDX_CVC_HB];

    frame[0] = (uint8)((alive << 4u) | SC_E2E_CVC_HB_DATA_ID);
    frame[1] = SC_E2E_ComputeCRC8(input, 7u);
    if (good == FALSE) {
        frame[1] ^= 0x55u;
    }
    mb_new[SC_MB_IDX_CVC_HB] = TRUE;
    SC_CAN_Receive();
}

static void pass_grace(void)
{
    uint16 i;
    for (i = 0u; i < 5u; i++) {
        (void)SC_E2E_IsAnyCriticalFailed();
    }
}

void setUp(void)
{
    uint8 i;
    for (i = 0u; i < SC_MB_COUNT; i++) {
        mb_new[i] = FALSE;
    }
    hb_count = 0u;
    SC_E2E_Init();
    SC_CAN_Init();
}

void tearDown(void) { }

void test_Target_values_are_selected(void)
{
    TEST_ASSERT_EQUAL_UINT(20u, SC_BUS_SILENCE_TICKS);
    TEST_ASSERT_EQUAL_UINT(3u, SC_E2E_MAX_CONSEC_FAIL);
    TEST_ASSERT_EQUAL_UINT(3u, SC_CREEP_DEBOUNCE_CYCLES);   /* SD-11, was 2 */
    TEST_ASSERT_EQUAL_UINT(6u, SC_HB_TIMEOUT_TICKS);        /* SD-02 */
    TEST_ASSERT_EQUAL_UINT(2u, SC_HB_CONFIRM_TICKS);        /* SD-02 */
    TEST_ASSERT_EQUAL_UINT(200u, SC_HB_STARTUP_GRACE_TICKS);  /* SD-16 */
    TEST_ASSERT_EQUAL_UINT(10u, SC_MOTORCUR_LOST_TICKS);    /* SD-06 */
    TEST_ASSERT_EQUAL_UINT(20u, SC_VEHSTATE_LOST_TICKS);    /* SD-06 */
    TEST_ASSERT_EQUAL_UINT(5u, SC_E2E_GRACE_TICKS);
}

void test_Frame_with_wrong_crc_is_dropped(void)
{
    rx_cvc_heartbeat(1u, FALSE);
    TEST_ASSERT_EQUAL_UINT8(0u, hb_count);
}

void test_Good_frame_is_taken(void)
{
    rx_cvc_heartbeat(1u, TRUE);
    TEST_ASSERT_EQUAL_UINT8(1u, hb_count);
}

/* R11: the E-Stop frame comes every 10 ms; jitter puts two of them into one cycle */
void test_Two_frames_in_one_cycle_are_no_alive_jump(void)
{
    uint8 input[7] = {0u, 0u, 0u, 0u, 0u, 0u, SC_E2E_ESTOP_DATA_ID};
    uint8* frame = mb_data[SC_MB_IDX_ESTOP];
    uint8 alive = 0u;
    uint8 cycle;
    uint8 n;

    pass_grace();
    for (cycle = 0u; cycle < 6u; cycle++) {
        for (n = 0u; n < 2u; n++) {
            alive = (uint8)((alive + 1u) & 0x0Fu);
            frame[0] = (uint8)((alive << 4u) | SC_E2E_ESTOP_DATA_ID);
            frame[1] = SC_E2E_ComputeCRC8(input, 7u);
            mb_new[SC_MB_IDX_ESTOP] = TRUE;
            SC_CAN_Poll();
        }
        SC_CAN_Receive();
        TEST_ASSERT_EQUAL_UINT8(0u, e2e_fail_count[SC_MB_IDX_ESTOP]);
    }
    TEST_ASSERT_FALSE(SC_E2E_IsAnyCriticalFailed());
}

void test_Three_bad_frames_report_an_e2e_failure(void)
{
    pass_grace();
    rx_cvc_heartbeat(1u, FALSE);
    rx_cvc_heartbeat(2u, FALSE);
    TEST_ASSERT_FALSE(SC_E2E_IsAnyCriticalFailed());
    rx_cvc_heartbeat(3u, FALSE);
    TEST_ASSERT_TRUE(SC_E2E_IsAnyCriticalFailed());
}

void test_Good_frame_does_not_clear_the_latch(void)
{
    pass_grace();
    rx_cvc_heartbeat(1u, TRUE);
    rx_cvc_heartbeat(2u, FALSE);
    rx_cvc_heartbeat(2u, FALSE);
    rx_cvc_heartbeat(2u, FALSE);
    rx_cvc_heartbeat(2u, TRUE);
    TEST_ASSERT_TRUE(SC_E2E_IsAnyCriticalFailed());
}

void test_Bus_is_silent_after_200ms(void)
{
    uint8 i;
    rx_cvc_heartbeat(1u, TRUE);
    for (i = 0u; i < 19u; i++) {
        SC_CAN_MonitorBus();
    }
    TEST_ASSERT_FALSE(SC_CAN_IsBusSilent());
    SC_CAN_MonitorBus();
    TEST_ASSERT_TRUE(SC_CAN_IsBusSilent());
}

/* The peers send nothing for their first 500 ms: no kill on a silence that is only start-up */
void test_Silence_before_the_first_frame_waits_for_the_startup_grace(void)
{
    uint16 i;
    for (i = 0u; i < (SC_HB_STARTUP_GRACE_TICKS - 1u); i++) {
        SC_CAN_MonitorBus();
    }
    TEST_ASSERT_FALSE(SC_CAN_IsBusSilent());
    SC_CAN_MonitorBus();
    TEST_ASSERT_TRUE(SC_CAN_IsBusSilent());
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Target_values_are_selected);
    RUN_TEST(test_Frame_with_wrong_crc_is_dropped);
    RUN_TEST(test_Good_frame_is_taken);
    RUN_TEST(test_Two_frames_in_one_cycle_are_no_alive_jump);
    RUN_TEST(test_Three_bad_frames_report_an_e2e_failure);
    RUN_TEST(test_Good_frame_does_not_clear_the_latch);
    RUN_TEST(test_Bus_is_silent_after_200ms);
    RUN_TEST(test_Silence_before_the_first_frame_waits_for_the_startup_grace);
    return UNITY_END();
}
