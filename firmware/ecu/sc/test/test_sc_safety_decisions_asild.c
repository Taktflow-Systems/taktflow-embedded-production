/**
 * @file    test_sc_safety_decisions_asild.c
 * @brief   Heartbeat and current checks of the SC with production timing (SD-02, SD-03, SD-04, SD-06, SD-11, SD-16)
 * @date    2026-12-25
 *
 * @verifies SWR-SC-030, SWR-SC-004, SWR-SC-007, SWR-SC-008, SWR-SC-023, SWR-SC-027, SWR-SC-028
 *
 * @details Real CAN, E2E, heartbeat, plausibility and relay code, fed with frames; one cycle is one main loop turn.
 *          The numbers are those of design 3.2, 3.3 and 3.8 on purpose, not the macros of the code.
 *
 * @copyright Taktflow Systems 2026
 */
#include "unity.h"
#undef PLATFORM_HIL
#include "../../../platform/tms570/include/Sc_Cfg_Platform.h"
#include "../src/sc_e2e.c"
#include "../src/sc_can.c"
#include "../src/sc_heartbeat.c"
#include "../src/sc_plausibility.c"
#include "../src/sc_relay.c"
#include "../src/sc_monitoring.c"

#define REASON_HB_TIMEOUT    1u
#define REASON_PLAUSIBILITY  2u
#define REASON_CREEP         10u
#define REASON_CURRENT_LOST  12u

static uint8   mb_data[SC_MB_COUNT][SC_CAN_DLC];
static boolean mb_new[SC_MB_COUNT];
static uint8   mb_alive[SC_MB_COUNT];
static uint8   relay_pin;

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
static uint32 status_frames;
static uint8  status_frame[4];
void dcan1_transmit(uint8 mbIndex, const uint8* data, uint8 dlc)
{
    (void)dlc;
    if (mbIndex == SC_MB_TX_STATUS) {
        (void)memcpy(status_frame, data, sizeof(status_frame));
        status_frames++;
    }
}
uint8 SC_State_Get(void) { return SC_STATE_MONITORING; }
boolean dcan1_get_diag_request(uint8* data, uint8* dlc) { (void)data; (void)dlc; return FALSE; }
void gioSetBit(uint8 port, uint8 pin, uint8 value)
{
    if ((port == SC_GIO_PORT_A) && (pin == SC_PIN_RELAY)) {
        relay_pin = value;
    }
}
uint8 gioGetBit(uint8 port, uint8 pin) { (void)port; (void)pin; return relay_pin; }
boolean SC_SelfTest_IsHealthy(void) { return TRUE; }
boolean SC_ESM_IsErrorActive(void) { return FALSE; }

/* What the peers send; a negative value means the message is not sent */
static int     torque;
static long    current;
static boolean current_bad_crc;
static boolean current_repeats;
static uint8   hb_mask;
static uint8   hb_faults_byte;
static uint32  tick;

static void send(uint8 mb, uint8 data_id, const uint8* payload, boolean bad_crc, boolean repeat)
{
    uint8 input[7];
    uint8 i;

    if (repeat == FALSE) {
        mb_alive[mb] = (uint8)((mb_alive[mb] + 1u) & 0x0Fu);
    }
    for (i = 0u; i < 6u; i++) {
        input[i] = payload[i];
        mb_data[mb][2u + i] = payload[i];
    }
    input[6] = data_id;
    mb_data[mb][0] = (uint8)((mb_alive[mb] << 4u) | data_id);
    mb_data[mb][1] = SC_E2E_ComputeCRC8(input, 7u);
    if (bad_crc == TRUE) {
        mb_data[mb][1] ^= 0x55u;
    }
    mb_new[mb] = TRUE;
}

static void cycle(void)
{
    static const uint8 hb_id[3] = { SC_E2E_CVC_HB_DATA_ID, SC_E2E_FZC_HB_DATA_ID, SC_E2E_RZC_HB_DATA_ID };
    uint8 p[6];
    uint8 i;

    /* Heartbeats every 20 ms (SD-02) */
    for (i = 0u; i < 3u; i++) {
        if (((hb_mask & (1u << i)) != 0u) && ((tick % 2u) == 0u)) {
            (void)memset(p, 0, sizeof(p));
            p[1] = hb_faults_byte;
            send((uint8)(SC_MB_IDX_CVC_HB + i), hb_id[i], p, FALSE, FALSE);
        }
    }
    if (torque >= 0) {
        (void)memset(p, 0, sizeof(p));
        p[2] = (uint8)torque;                       /* frame byte 4 */
        send(SC_MB_IDX_VEHICLE_STATE, SC_E2E_VEHSTATE_DATA_ID, p, FALSE, FALSE);
    }
    if (current >= 0) {
        (void)memset(p, 0, sizeof(p));
        p[0] = (uint8)((uint32)current & 0xFFu);    /* frame bytes 2 and 3 */
        p[1] = (uint8)((uint32)current >> 8u);
        send(SC_MB_IDX_MOTOR_CURRENT, SC_E2E_MOTORCUR_DATA_ID, p, current_bad_crc, current_repeats);
    }
    tick++;
    SC_CAN_Receive();
    SC_Heartbeat_Monitor();
    SC_Plausibility_Check();
    SC_CreepGuard_Check();
    SC_Relay_CheckTriggers();
    SC_Relay_TryEnergize();
    SC_Monitoring_Update();
    SC_CAN_MonitorBus();
}

static void cycles(uint32 n)
{
    uint32 i;
    for (i = 0u; i < n; i++) {
        cycle();
    }
}

static void power_on(void)
{
    (void)memset(mb_new, 0, sizeof(mb_new));
    (void)memset(mb_alive, 0, sizeof(mb_alive));
    relay_killed = FALSE;
    relay_pin = 0u;
    tick = 0u;
    torque = 0;
    current = 0;
    current_bad_crc = FALSE;
    current_repeats = FALSE;
    hb_mask = 0x07u;
    hb_faults_byte = 0u;
    SC_E2E_Init();
    SC_CAN_Init();
    SC_Heartbeat_Init();
    SC_Plausibility_Init();
    SC_Relay_Init();
    SC_Monitoring_Init();
    status_frames = 0u;
}

/* Closed relay, steady at the given point */
static void drive(int torque_pct, long current_ma)
{
    cycle();
    TEST_ASSERT_EQUAL_UINT8(1u, relay_pin);
    torque = torque_pct;
    current = current_ma;
}

static void assert_closed(void)
{
    TEST_ASSERT_EQUAL_UINT8(1u, relay_pin);
    TEST_ASSERT_FALSE(SC_Relay_IsKilled());
}

static void assert_open(uint8 reason)
{
    TEST_ASSERT_EQUAL_UINT8(0u, relay_pin);
    TEST_ASSERT_TRUE(SC_Relay_IsKilled());
    TEST_ASSERT_EQUAL_UINT8(reason, SC_Relay_GetKillReason());
}

/* The relay opens in cycle number n of the condition, not one earlier */
static void assert_opens_after(uint32 n, uint8 reason)
{
    cycles(n - 1u);
    assert_closed();
    cycle();
    assert_open(reason);
}

void setUp(void) { power_on(); }
void tearDown(void) { }

/* ---- Heartbeats (SD-02) and start-up (SD-16) ---- */

void test_relay_opens_70ms_after_the_cycle_of_the_last_heartbeat(void)
{
    drive(0, 0);
    cycles(10u);                       /* last heartbeats in the cycle with tick 10 */
    hb_mask = 0u;
    assert_opens_after(7u, REASON_HB_TIMEOUT);
}

void test_two_lost_heartbeats_in_a_row_are_tolerated(void)
{
    drive(0, 0);
    cycles(10u);
    hb_mask = 0u;
    cycles(4u);                        /* two heartbeats missing */
    hb_mask = 0x07u;
    cycles(100u);
    assert_closed();
}

void test_missing_heartbeat_is_judged_after_2s(void)
{
    hb_mask = 0x03u;
    cycles(200u);
    TEST_ASSERT_FALSE(SC_Heartbeat_IsTimedOut(SC_ECU_RZC));
    cycles(6u);
    TEST_ASSERT_TRUE(SC_Heartbeat_IsTimedOut(SC_ECU_RZC));
}

void test_silent_bus_is_judged_after_2s(void)
{
    hb_mask = 0u;
    torque = -1;
    current = -1;
    cycles(199u);
    TEST_ASSERT_FALSE(SC_CAN_IsBusSilent());
    cycle();
    TEST_ASSERT_TRUE(SC_CAN_IsBusSilent());
}

static void content(uint8 byte3, uint16 receptions)
{
    const uint8 payload[SC_CAN_DLC] = { 0u, 0u, 0u, byte3, 0u, 0u, 0u, 0u };
    uint16 i;
    for (i = 0u; i < receptions; i++) {
        SC_Heartbeat_ValidateContent(SC_ECU_CVC, payload);
    }
}

void test_stuck_degraded_is_a_fault_after_250_heartbeats(void)
{
    content(0x02u, 249u);
    TEST_ASSERT_FALSE(SC_Heartbeat_IsContentFault(SC_ECU_CVC));
    content(0x02u, 1u);
    TEST_ASSERT_TRUE(SC_Heartbeat_IsContentFault(SC_ECU_CVC));
}

void test_two_fault_bits_are_a_fault_after_50_heartbeats(void)
{
    content(0x30u, 49u);
    TEST_ASSERT_FALSE(SC_Heartbeat_IsContentFault(SC_ECU_CVC));
    content(0x30u, 1u);
    TEST_ASSERT_TRUE(SC_Heartbeat_IsContentFault(SC_ECU_CVC));
}

/* ---- Too much current (SD-03): 20 percent, at least 1000 mA, 5 cycles ---- */

void test_too_much_current_at_the_20_percent_limit_is_accepted(void)
{
    drive(40, 12000);                  /* expected 10000 mA */
    cycles(100u);
    assert_closed();
}

void test_too_much_current_above_20_percent_opens_in_50ms(void)
{
    drive(40, 12001);
    assert_opens_after(5u, REASON_PLAUSIBILITY);
}

void test_too_much_current_at_the_floor_is_accepted(void)
{
    drive(7, 2750);                    /* expected 1750 mA */
    cycles(100u);
    assert_closed();
}

void test_shorted_switch_at_low_torque_opens(void)
{
    drive(7, 2751);
    assert_opens_after(5u, REASON_PLAUSIBILITY);
}

void test_one_good_cycle_restarts_the_time_of_too_much_current(void)
{
    drive(40, 13000);
    cycles(4u);
    current = 10000;
    cycle();
    current = 13000;
    cycles(4u);
    assert_closed();
    cycle();
    assert_open(REASON_PLAUSIBILITY);
}

/* ---- Too little current (SD-04): below half of expected minus 2000 mA, 500 ms ---- */

void test_too_little_current_at_the_limit_is_accepted(void)
{
    drive(100, 10500);                 /* 25000 / 2 - 2000 */
    cycles(200u);
    assert_closed();
}

void test_too_little_current_opens_after_500ms(void)
{
    drive(100, 10499);
    assert_opens_after(50u, REASON_PLAUSIBILITY);
}

void test_one_good_cycle_restarts_the_time_of_too_little_current(void)
{
    drive(100, 0);
    cycles(49u);
    current = 25000;
    cycle();
    current = 0;
    cycles(49u);
    assert_closed();
    cycle();
    assert_open(REASON_PLAUSIBILITY);
}

void test_derating_to_half_is_accepted(void)
{
    drive(100, 12500);
    cycles(200u);
    assert_closed();
}

void test_too_little_has_no_underflow_at_low_torque(void)
{
    drive(13, 0);                      /* half of 3250 mA is below the margin */
    cycles(200u);
    assert_closed();
    torque = 20;
    current = 500;                     /* 5000 / 2 - 2000 */
    cycles(200u);
    assert_closed();
    current = 499;
    assert_opens_after(50u, REASON_PLAUSIBILITY);
}

/* ---- Current without request (SD-11): above 500 mA, 30 ms ---- */

void test_500mA_without_request_is_accepted(void)
{
    drive(0, 500);
    cycles(100u);
    assert_closed();
}

void test_current_without_request_opens_in_30ms(void)
{
    drive(0, 501);
    assert_opens_after(3u, REASON_CREEP);
}

void test_one_good_cycle_restarts_the_creep_time(void)
{
    drive(0, 501);
    cycles(2u);
    current = 0;
    cycle();
    current = 501;
    cycles(2u);
    assert_closed();
    cycle();
    assert_open(REASON_CREEP);
}

/* ---- Lost Motor_Current (SD-06): 100 ms after the last valid frame ---- */

void test_lost_motor_current_opens_100ms_after_the_last_frame(void)
{
    drive(0, 0);
    cycles(5u);
    current = -1;
    assert_opens_after(10u, REASON_CURRENT_LOST);
}

void test_motor_current_with_a_wrong_crc_does_not_count(void)
{
    drive(0, 0);
    cycles(5u);
    current_bad_crc = TRUE;
    assert_opens_after(10u, REASON_CURRENT_LOST);
}

void test_motor_current_with_a_repeated_alive_counter_does_not_count(void)
{
    drive(0, 0);
    cycles(5u);
    current_repeats = TRUE;
    assert_opens_after(10u, REASON_CURRENT_LOST);
}

void test_nine_lost_motor_current_frames_are_accepted(void)
{
    drive(0, 0);
    current = -1;
    cycles(9u);
    current = 0;
    cycles(100u);
    assert_closed();
}

/* The first frame after a gap fails the alive check, so the second one ends the loss */
void test_a_gap_in_the_alive_counter_costs_one_frame(void)
{
    drive(0, 0);
    current = -1;
    cycles(3u);
    mb_alive[SC_MB_IDX_MOTOR_CURRENT] = (uint8)((mb_alive[SC_MB_IDX_MOTOR_CURRENT] + 3u) & 0x0Fu);
    current = 0;
    cycles(100u);
    assert_closed();
}

/* ---- Lost Vehicle_State (SD-06): 200 ms, then the request counts as 0 ---- */

void test_lost_vehicle_state_counts_as_request_0_after_200ms(void)
{
    drive(40, 10000);
    cycles(5u);
    torque = -1;
    assert_opens_after(22u, REASON_CREEP);   /* 20 cycles to the loss, then 3 of the creep check */
}

void test_lost_vehicle_state_without_current_keeps_the_relay(void)
{
    drive(100, 400);
    torque = -1;
    cycles(200u);                      /* too little is not judged without a request */
    assert_closed();
}

/* ---- Before the relay has closed ---- */

void test_lost_messages_are_not_judged_before_the_relay_closes(void)
{
    hb_mask = 0x03u;                   /* the relay cannot close */
    torque = -1;
    current = 600;
    cycles(3u);
    current = -1;
    cycles(150u);
    TEST_ASSERT_EQUAL_UINT8(0u, relay_pin);
    TEST_ASSERT_FALSE(SC_Relay_IsKilled());
}

void test_relay_does_not_close_on_an_old_motor_current(void)
{
    hb_mask = 0x03u;
    cycles(3u);
    current = -1;
    cycles(20u);
    hb_mask = 0x07u;
    cycles(3u);
    TEST_ASSERT_EQUAL_UINT8(0u, relay_pin);
    TEST_ASSERT_FALSE(SC_Relay_IsKilled());
}

void test_checks_are_judged_as_soon_as_the_relay_closes(void)
{
    drive(40, 13000);
    assert_opens_after(5u, REASON_PLAUSIBILITY);
}

/* ---- SC_Status (SD-01, SD-31): every 100 ms and at once when the relay changes ---- */

static uint8 status_alive(void) { return (uint8)(status_frame[0] >> 4u); }
static uint8 status_relay(void) { return (uint8)(status_frame[3] >> 7u); }

/* n cycles without a frame, then exactly one with the next alive counter */
static void assert_next_status_after(uint32 n)
{
    uint32 frames = status_frames;
    uint8 alive = status_alive();

    cycles(n);
    TEST_ASSERT_EQUAL_UINT32(frames, status_frames);
    cycle();
    TEST_ASSERT_EQUAL_UINT32(frames + 1u, status_frames);
    TEST_ASSERT_EQUAL_UINT8((uint8)((alive + 1u) & 0x0Fu), status_alive());
}

void test_status_is_periodic_without_a_change(void)
{
    uint8 i;

    hb_mask = 0x03u;                   /* the relay stays open */
    cycles(10u);
    TEST_ASSERT_EQUAL_UINT32(1u, status_frames);
    for (i = 0u; i < 20u; i++) {
        assert_next_status_after(9u);
    }
}

void test_closing_the_relay_is_told_in_the_same_cycle(void)
{
    cycle();
    TEST_ASSERT_EQUAL_UINT32(1u, status_frames);
    TEST_ASSERT_EQUAL_UINT8(1u, status_relay());
    assert_next_status_after(9u);
}

void test_a_kill_is_told_in_the_same_cycle_and_restarts_the_period(void)
{
    uint32 frames;
    uint8 alive;

    cycle();
    cycles(14u);                       /* between two periodic frames */
    frames = status_frames;
    alive = status_alive();
    current = 501;
    cycles(2u);
    TEST_ASSERT_EQUAL_UINT32(frames, status_frames);
    cycle();
    assert_open(REASON_CREEP);
    TEST_ASSERT_EQUAL_UINT32(frames + 1u, status_frames);
    TEST_ASSERT_EQUAL_UINT8(0u, status_relay());
    TEST_ASSERT_EQUAL_UINT8((uint8)((alive + 1u) & 0x0Fu), status_alive());
    assert_next_status_after(9u);
    assert_next_status_after(9u);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_relay_opens_70ms_after_the_cycle_of_the_last_heartbeat);
    RUN_TEST(test_two_lost_heartbeats_in_a_row_are_tolerated);
    RUN_TEST(test_missing_heartbeat_is_judged_after_2s);
    RUN_TEST(test_silent_bus_is_judged_after_2s);
    RUN_TEST(test_stuck_degraded_is_a_fault_after_250_heartbeats);
    RUN_TEST(test_two_fault_bits_are_a_fault_after_50_heartbeats);
    RUN_TEST(test_too_much_current_at_the_20_percent_limit_is_accepted);
    RUN_TEST(test_too_much_current_above_20_percent_opens_in_50ms);
    RUN_TEST(test_too_much_current_at_the_floor_is_accepted);
    RUN_TEST(test_shorted_switch_at_low_torque_opens);
    RUN_TEST(test_one_good_cycle_restarts_the_time_of_too_much_current);
    RUN_TEST(test_too_little_current_at_the_limit_is_accepted);
    RUN_TEST(test_too_little_current_opens_after_500ms);
    RUN_TEST(test_one_good_cycle_restarts_the_time_of_too_little_current);
    RUN_TEST(test_derating_to_half_is_accepted);
    RUN_TEST(test_too_little_has_no_underflow_at_low_torque);
    RUN_TEST(test_500mA_without_request_is_accepted);
    RUN_TEST(test_current_without_request_opens_in_30ms);
    RUN_TEST(test_one_good_cycle_restarts_the_creep_time);
    RUN_TEST(test_lost_motor_current_opens_100ms_after_the_last_frame);
    RUN_TEST(test_motor_current_with_a_wrong_crc_does_not_count);
    RUN_TEST(test_motor_current_with_a_repeated_alive_counter_does_not_count);
    RUN_TEST(test_nine_lost_motor_current_frames_are_accepted);
    RUN_TEST(test_a_gap_in_the_alive_counter_costs_one_frame);
    RUN_TEST(test_lost_vehicle_state_counts_as_request_0_after_200ms);
    RUN_TEST(test_lost_vehicle_state_without_current_keeps_the_relay);
    RUN_TEST(test_lost_messages_are_not_judged_before_the_relay_closes);
    RUN_TEST(test_relay_does_not_close_on_an_old_motor_current);
    RUN_TEST(test_checks_are_judged_as_soon_as_the_relay_closes);
    RUN_TEST(test_status_is_periodic_without_a_change);
    RUN_TEST(test_closing_the_relay_is_told_in_the_same_cycle);
    RUN_TEST(test_a_kill_is_told_in_the_same_cycle_and_restarts_the_period);
    return UNITY_END();
}
