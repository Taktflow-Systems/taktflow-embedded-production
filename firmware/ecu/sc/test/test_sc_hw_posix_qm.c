/**
 * @file    test_sc_hw_posix_qm.c
 * @brief   Unit tests for the POSIX SC hardware layer: RTI tick clock and UDS mailbox
 *
 * @safety_req N/A — SIL simulation only, not for production
 * @copyright Taktflow Systems 2026
 */

#define PLATFORM_HIL            /* the UDS mailboxes exist only in HIL builds */

#include <sys/socket.h>

#include "unity.h"
#include "../../../platform/posix/src/sc_hw_posix.c"

/* ---- Mock: SIL time service with a virtual clock under test control ---- */

static uint32 mock_now_us;
static uint32 mock_slept_us;
static int    mock_init_calls;

void Sil_Time_Init(void) { mock_init_calls++; }
uint32 Sil_Time_GetTickUs(void) { return mock_now_us; }
void Sil_Time_Sleep(uint32 period_us) { mock_slept_us += period_us; }
uint32 Sil_Time_GetScale(void) { return 10u; }

/* ---- Bus: a datagram socket pair stands in for the CAN socket ---- */

static int peer_fd = -1;

static void bus_send(uint32 id, uint8 first_byte)
{
    struct can_frame frame;
    memset(&frame, 0, sizeof(frame));
    frame.can_id  = id;
    frame.can_dlc = 8u;
    frame.data[0] = first_byte;
    TEST_ASSERT_EQUAL_INT((int)sizeof(frame), (int)write(peer_fd, &frame, sizeof(frame)));
}

/* One tick of the SC receive path: reset the drain flag, then poll a mailbox */
static void bus_drain(void)
{
    uint8 data[8];
    uint8 dlc;
    rtiClearTick();
    (void)dcan1_get_mailbox_data(SC_MB_IDX_ESTOP, data, &dlc);
}

void setUp(void)
{
    int fds[2];
    TEST_ASSERT_EQUAL_INT(0, socketpair(AF_UNIX, SOCK_DGRAM, 0, fds));
    dcan_fd = fds[0];
    peer_fd = fds[1];
    mock_now_us = 0u;
    mock_slept_us = 0u;
    mock_init_calls = 0;
    rtiInit();
    rtiStartCounter();
}

void tearDown(void)
{
    (void)close(dcan_fd);
    (void)close(peer_fd);
    dcan_fd = -1;
}

void test_rti_init_starts_the_time_service(void)
{
    TEST_ASSERT_EQUAL_INT(1, mock_init_calls);
}

void test_tick_is_due_after_one_virtual_period(void)
{
    mock_now_us = 9999u;
    TEST_ASSERT_FALSE(rtiIsTickPending());
    mock_now_us = 10000u;
    TEST_ASSERT_TRUE(rtiIsTickPending());
}

void test_no_tick_due_sleeps_for_the_rest_of_the_period(void)
{
    mock_now_us = 4000u;
    TEST_ASSERT_FALSE(rtiIsTickPending());
    TEST_ASSERT_EQUAL_UINT32(6000u, mock_slept_us);
}

void test_due_tick_does_not_sleep(void)
{
    mock_now_us = 10000u;
    TEST_ASSERT_TRUE(rtiIsTickPending());
    TEST_ASSERT_EQUAL_UINT32(0u, mock_slept_us);
}

void test_late_clear_does_not_shift_the_next_tick(void)
{
    mock_now_us = 10700u;
    rtiClearTick();
    mock_now_us = 20000u;
    TEST_ASSERT_TRUE(rtiIsTickPending());
}

void test_long_stall_gives_one_pending_tick_and_keeps_the_phase(void)
{
    mock_now_us = 55000u;
    TEST_ASSERT_TRUE(rtiIsTickPending());
    rtiClearTick();
    TEST_ASSERT_FALSE(rtiIsTickPending());
    mock_now_us = 60000u;
    TEST_ASSERT_TRUE(rtiIsTickPending());
}

void test_tick_survives_the_clock_wrap(void)
{
    mock_now_us = 0xFFFFF000u;
    rtiStartCounter();
    mock_now_us = 0xFFFFF000u + 10000u;
    TEST_ASSERT_TRUE(rtiIsTickPending());
}

/* A late simulated SC gets the frames of one mailbox in order, as a target that polls between them */
void test_two_frames_of_one_mailbox_are_read_in_order(void)
{
    uint8 data[8] = {0u};
    uint8 dlc = 0u;

    bus_send(SC_CAN_ID_ESTOP, 0x11u);
    bus_send(SC_CAN_ID_ESTOP, 0x21u);
    TEST_ASSERT_TRUE(dcan1_get_mailbox_data(SC_MB_IDX_ESTOP, data, &dlc));
    TEST_ASSERT_EQUAL_HEX8(0x11u, data[0]);
    TEST_ASSERT_TRUE(dcan1_get_mailbox_data(SC_MB_IDX_ESTOP, data, &dlc));
    TEST_ASSERT_EQUAL_HEX8(0x21u, data[0]);
    TEST_ASSERT_FALSE(dcan1_get_mailbox_data(SC_MB_IDX_ESTOP, data, &dlc));
}

void test_frame_sent_after_a_read_is_seen_in_the_same_tick(void)
{
    uint8 data[8] = {0u};
    uint8 dlc = 0u;

    TEST_ASSERT_FALSE(dcan1_get_mailbox_data(SC_MB_IDX_ESTOP, data, &dlc));
    bus_send(SC_CAN_ID_ESTOP, 0x31u);
    TEST_ASSERT_TRUE(dcan1_get_mailbox_data(SC_MB_IDX_ESTOP, data, &dlc));
    TEST_ASSERT_EQUAL_HEX8(0x31u, data[0]);
}

/* As in a hardware mailbox the newest data survives when nobody reads */
void test_unread_mailbox_drops_the_oldest_frame(void)
{
    uint8 data[8] = {0u};
    uint8 dlc = 0u;
    uint8 i;

    for (i = 1u; i <= 6u; i++) {
        bus_send(SC_CAN_ID_ESTOP, i);
    }
    for (i = 3u; i <= 6u; i++) {
        TEST_ASSERT_TRUE(dcan1_get_mailbox_data(SC_MB_IDX_ESTOP, data, &dlc));
        TEST_ASSERT_EQUAL_HEX8(i, data[0]);
    }
    TEST_ASSERT_FALSE(dcan1_get_mailbox_data(SC_MB_IDX_ESTOP, data, &dlc));
}

void test_diag_request_returns_the_newest_frame_once(void)
{
    uint8 data[8] = {0u};
    uint8 dlc = 0u;
    bus_send(SC_CAN_ID_UDS_REQUEST, 0x11u);
    bus_send(SC_CAN_ID_UDS_REQUEST, 0x22u);
    bus_drain();
    TEST_ASSERT_TRUE(dcan1_get_diag_request(data, &dlc));
    TEST_ASSERT_EQUAL_HEX8(0x22u, data[0]);
    TEST_ASSERT_EQUAL_UINT8(8u, dlc);
    TEST_ASSERT_FALSE(dcan1_get_diag_request(data, &dlc));
}

void test_diag_request_is_kept_until_read(void)
{
    uint8 data[8] = {0u};
    uint8 dlc = 0u;
    bus_send(SC_CAN_ID_UDS_REQUEST, 0x33u);
    bus_drain();
    bus_drain();
    TEST_ASSERT_TRUE(dcan1_get_diag_request(data, &dlc));
}

void test_diag_request_ignores_other_frames_and_null(void)
{
    uint8 data[8] = {0u};
    uint8 dlc = 0u;
    bus_send(SC_CAN_ID_CVC_HB, 0x44u);
    bus_drain();
    TEST_ASSERT_FALSE(dcan1_get_diag_request(data, &dlc));
    TEST_ASSERT_FALSE(dcan1_get_diag_request(NULL_PTR, &dlc));
}

void test_uds_response_mailbox_sends_the_response_id(void)
{
    const uint8 payload[8] = {0x02u, 0x7Eu, 0u, 0u, 0u, 0u, 0u, 0u};
    struct can_frame frame;
    dcan1_transmit(SC_MB_TX_UDS_RESPONSE, payload, 8u);
    TEST_ASSERT_EQUAL_INT((int)sizeof(frame),
                          (int)recv(peer_fd, &frame, sizeof(frame), MSG_DONTWAIT));
    TEST_ASSERT_EQUAL_HEX32(SC_CAN_ID_UDS_RESPONSE, frame.can_id);
    TEST_ASSERT_EQUAL_HEX8(0x7Eu, frame.data[1]);
}

void test_reset_cause_is_power_on_unless_the_simulation_says_otherwise(void)
{
    (void)unsetenv("SC_RESET_CAUSE");
    (void)unsetenv("SC_RESET_CAUSE_FILE");
    TEST_ASSERT_TRUE(hw_reset_is_power_on());
    (void)setenv("SC_RESET_CAUSE", "power-on", 1);
    TEST_ASSERT_TRUE(hw_reset_is_power_on());
    (void)setenv("SC_RESET_CAUSE", "watchdog", 1);
    TEST_ASSERT_FALSE(hw_reset_is_power_on());
    (void)unsetenv("SC_RESET_CAUSE");
}

void test_reset_cause_can_come_from_a_file(void)
{
    char path[] = "/tmp/sc_reset_cause_XXXXXX";
    int fd = mkstemp(path);

    TEST_ASSERT_TRUE(fd >= 0);
    (void)setenv("SC_RESET_CAUSE_FILE", path, 1);
    TEST_ASSERT_TRUE(hw_reset_is_power_on());     /* empty file: nothing said */
    TEST_ASSERT_EQUAL_INT(9, (int)write(fd, "watchdog\n", 9u));
    TEST_ASSERT_FALSE(hw_reset_is_power_on());
    (void)close(fd);
    (void)unlink(path);
    (void)unsetenv("SC_RESET_CAUSE_FILE");
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_reset_cause_is_power_on_unless_the_simulation_says_otherwise);
    RUN_TEST(test_reset_cause_can_come_from_a_file);
    RUN_TEST(test_two_frames_of_one_mailbox_are_read_in_order);
    RUN_TEST(test_frame_sent_after_a_read_is_seen_in_the_same_tick);
    RUN_TEST(test_unread_mailbox_drops_the_oldest_frame);
    RUN_TEST(test_rti_init_starts_the_time_service);
    RUN_TEST(test_tick_is_due_after_one_virtual_period);
    RUN_TEST(test_no_tick_due_sleeps_for_the_rest_of_the_period);
    RUN_TEST(test_due_tick_does_not_sleep);
    RUN_TEST(test_late_clear_does_not_shift_the_next_tick);
    RUN_TEST(test_long_stall_gives_one_pending_tick_and_keeps_the_phase);
    RUN_TEST(test_tick_survives_the_clock_wrap);
    RUN_TEST(test_diag_request_returns_the_newest_frame_once);
    RUN_TEST(test_diag_request_is_kept_until_read);
    RUN_TEST(test_diag_request_ignores_other_frames_and_null);
    RUN_TEST(test_uds_response_mailbox_sends_the_response_id);
    return UNITY_END();
}
