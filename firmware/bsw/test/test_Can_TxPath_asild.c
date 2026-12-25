/**
 * @file    test_Can_TxPath_asild.c
 * @brief   Transmit path of the CAN driver: one frame per identifier, places, abort, queued messages
 * @verifies SWR-BSW-002
 *
 * Build: gcc -DUNIT_TEST Can.c SchM.c Det.c unity.c test_Can_TxPath_asild.c
 */
#include <string.h>
#include "unity.h"
#include "Can.h"

#define MAX_HW 8u

static uint8      hw_places = 3u;
static struct { boolean used; Can_IdType id; uint8 data0; boolean abort; } hw[MAX_HW];
static struct { Can_IdType id; boolean sent; } done[32];
static uint8      done_count;
static Can_IdType sent_ids[64];
static uint8      sent_data[64];
static uint8      sent_count;

Std_ReturnType Can_Hw_Init(uint32 baudrate) { (void)baudrate; return E_OK; }
void Can_Hw_Start(void) {}
void Can_Hw_Stop(void) {}
boolean Can_Hw_IsBusOff(void) { return FALSE; }
boolean Can_Hw_Receive(Can_IdType* id, uint8* data, uint8* dlc) { (void)id; (void)data; (void)dlc; return FALSE; }
void Can_Hw_GetErrorCounters(uint8* tec, uint8* rec) { *tec = 0u; *rec = 0u; }
void CanIf_RxIndication(Can_IdType canId, const uint8* sduPtr, uint8 dlc) { (void)canId; (void)sduPtr; (void)dlc; }
void CanIf_ControllerBusOff(uint8 controllerId) { (void)controllerId; }
uint8 Can_Hw_TxPlaces(void) { return hw_places; }
static boolean    hw_keeps_order;
boolean Can_Hw_TxKeepsOrder(void) { return hw_keeps_order; }

Std_ReturnType Can_Hw_Transmit(Can_IdType id, const uint8* data, uint8 dlc)
{
    uint8 i;
    (void)dlc;
    for (i = 0u; i < hw_places; i++) {
        if (hw[i].used == FALSE) {
            hw[i].used = TRUE;
            hw[i].id = id;
            hw[i].data0 = data[0];
            hw[i].abort = FALSE;
            return E_OK;
        }
    }
    return E_NOT_OK;
}

boolean Can_Hw_TxDone(Can_IdType* id, boolean* sent)
{
    if (done_count == 0u) {
        return FALSE;
    }
    *id = done[0].id;
    *sent = done[0].sent;
    done_count--;
    (void)memmove(&done[0], &done[1], done_count * sizeof done[0]);
    return TRUE;
}

void Can_Hw_TxAbort(Can_IdType id)
{
    uint8 i;
    for (i = 0u; i < MAX_HW; i++) {
        if ((hw[i].used == TRUE) && (hw[i].id == id)) {
            hw[i].abort = TRUE;
        }
    }
}

/* The bus: aborted places end unsent; then the lowest identifier below limit leaves. */
static void bus_step(Can_IdType limit)
{
    uint8 i;
    sint16 best = -1;
    for (i = 0u; i < MAX_HW; i++) {
        if ((hw[i].used == TRUE) && (hw[i].abort == TRUE)) {
            hw[i].used = FALSE;
            done[done_count].id = hw[i].id;
            done[done_count++].sent = FALSE;
        }
    }
    for (i = 0u; i < MAX_HW; i++) {
        if ((hw[i].used == TRUE) && (hw[i].id < limit) && ((best < 0) || (hw[i].id < hw[best].id))) {
            best = (sint16)i;
        }
    }
    if (best >= 0) {
        hw[best].used = FALSE;
        sent_ids[sent_count] = hw[best].id;
        sent_data[sent_count++] = hw[best].data0;
        done[done_count].id = hw[best].id;
        done[done_count++].sent = TRUE;
    }
}

static void run_bus(Can_IdType limit)
{
    uint8 i;
    for (i = 0u; i < 24u; i++) {
        bus_step(limit);
        Can_MainFunction_Write();
    }
}

static Can_ReturnType send(uint8 hth, Can_IdType id, uint8 value)
{
    uint8 data[8] = { 0 };
    Can_PduType pdu = { id, 8u, data };
    data[0] = value;
    return Can_Write(hth, &pdu);
}

static boolean in_hw(Can_IdType id)
{
    uint8 i;
    for (i = 0u; i < MAX_HW; i++) {
        if ((hw[i].used == TRUE) && (hw[i].id == id)) {
            return TRUE;
        }
    }
    return FALSE;
}

static uint8 times_sent(Can_IdType id)
{
    uint8 i;
    uint8 n = 0u;
    for (i = 0u; i < sent_count; i++) {
        n += (sent_ids[i] == id) ? 1u : 0u;
    }
    return n;
}

void setUp(void)
{
    static const Can_ConfigType cfg = { 500000u, 0u };
    (void)memset(hw, 0, sizeof hw);
    done_count = 0u;
    sent_count = 0u;
    hw_places = 3u;
    hw_keeps_order = FALSE;
    Can_Init(&cfg);
    (void)Can_SetControllerMode(0u, CAN_CS_STARTED);
}

void tearDown(void) {}

/** @verifies SWR-BSW-002 : a waiting frame takes the newest data and is sent once */
void test_newest_data_wins_per_identifier(void)
{
    (void)send(CAN_HTH_NORMAL, 0x300u, 1u);
    (void)send(CAN_HTH_NORMAL, 0x300u, 2u);
    (void)send(CAN_HTH_NORMAL, 0x300u, 3u);
    run_bus(0x7FFu);
    TEST_ASSERT_EQUAL_UINT8(2u, sent_count);
    TEST_ASSERT_EQUAL_UINT8(1u, sent_data[0]);
    TEST_ASSERT_EQUAL_UINT8(3u, sent_data[1]);
}

/** @verifies SWR-BSW-002 : low priority frames that never win do not stop the safety frame */
void test_safety_frame_leaves_while_others_lose_arbitration(void)
{
    uint8 i;
    for (i = 0u; i < 40u; i++) {
        (void)send(CAN_HTH_NORMAL, 0x600u, i);
        (void)send(CAN_HTH_NORMAL, 0x601u, i);
        (void)send(CAN_HTH_NORMAL, 0x500u, i);
        TEST_ASSERT_EQUAL(CAN_OK, send(CAN_HTH_SAFETY, 0x012u, i));
        bus_step(0x210u);
        Can_MainFunction_Write();
    }
    TEST_ASSERT_EQUAL_UINT8(40u, times_sent(0x012u));
}

/** @verifies SWR-BSW-002 : one place stays for safety frames */
void test_one_place_is_kept_for_safety(void)
{
    (void)send(CAN_HTH_NORMAL, 0x300u, 0u);
    (void)send(CAN_HTH_NORMAL, 0x301u, 0u);
    (void)send(CAN_HTH_NORMAL, 0x302u, 0u);
    TEST_ASSERT_FALSE(in_hw(0x302u));
    (void)send(CAN_HTH_SAFETY, 0x303u, 0u);
    TEST_ASSERT_TRUE(in_hw(0x303u));
}

/** @verifies SWR-BSW-002 : a higher priority frame takes the place of the lowest one, which is sent later */
void test_higher_priority_frame_aborts_the_lowest(void)
{
    (void)send(CAN_HTH_NORMAL, 0x600u, 6u);
    (void)send(CAN_HTH_NORMAL, 0x601u, 7u);
    (void)send(CAN_HTH_NORMAL, 0x101u, 1u);
    run_bus(0x210u);
    TEST_ASSERT_EQUAL_UINT8(1u, times_sent(0x101u));
    run_bus(0x7FFu);
    TEST_ASSERT_EQUAL_UINT8(1u, times_sent(0x600u));
    TEST_ASSERT_EQUAL_UINT8(1u, times_sent(0x601u));
}

/** @verifies SWR-BSW-002 : diagnostic answers and events keep every frame and their order */
void test_queued_frames_are_not_merged(void)
{
    uint8 i;
    for (i = 0u; i < 5u; i++) {
        TEST_ASSERT_EQUAL(CAN_OK, send(CAN_HTH_QUEUED, 0x7E8u, i));
    }
    run_bus(0x7FFu);
    TEST_ASSERT_EQUAL_UINT8(5u, sent_count);
    for (i = 0u; i < 5u; i++) {
        TEST_ASSERT_EQUAL_UINT8(i, sent_data[i]);
    }
}

/** @verifies SWR-BSW-002 : hardware that keeps the order takes queued frames of one identifier at once */
void test_queued_frames_go_together_where_order_is_kept(void)
{
    hw_keeps_order = TRUE;
    (void)send(CAN_HTH_QUEUED, 0x402u, 1u);
    (void)send(CAN_HTH_QUEUED, 0x402u, 2u);
    TEST_ASSERT_TRUE((hw[0].used == TRUE) && (hw[1].used == TRUE));
}

/** @verifies SWR-BSW-002 : the queue of answers has a limit */
void test_queue_has_a_limit(void)
{
    uint8 i;
    Can_ReturnType last = CAN_OK;
    for (i = 0u; i < 30u; i++) {
        last = send(CAN_HTH_QUEUED, 0x500u, i);
    }
    TEST_ASSERT_EQUAL(CAN_BUSY, last);
}

/** @verifies SWR-BSW-002 : answers that never win do not hold back other identifiers */
void test_stuck_answers_do_not_block_others(void)
{
    uint8 i;
    hw_keeps_order = TRUE;
    hw_places = 8u;
    for (i = 0u; i < 30u; i++) {
        (void)send(CAN_HTH_QUEUED, 0x551u, i);
    }
    TEST_ASSERT_EQUAL(CAN_OK, send(CAN_HTH_QUEUED, 0x500u, 1u));
    TEST_ASSERT_EQUAL(CAN_OK, send(CAN_HTH_NORMAL, 0x350u, 1u));
    run_bus(0x550u);
    TEST_ASSERT_EQUAL_UINT8(1u, times_sent(0x500u));
    TEST_ASSERT_EQUAL_UINT8(1u, times_sent(0x350u));
}

/** @verifies SWR-BSW-002 : only a waiting frame can be taken back */
void test_cancel_pending(void)
{
    (void)send(CAN_HTH_NORMAL, 0x300u, 1u);
    TEST_ASSERT_FALSE(Can_CancelPending(0x300u));
    (void)send(CAN_HTH_NORMAL, 0x300u, 2u);
    TEST_ASSERT_TRUE(Can_CancelPending(0x300u));
    run_bus(0x7FFu);
    TEST_ASSERT_EQUAL_UINT8(1u, sent_count);
}

/** @verifies SWR-BSW-004 : a restart of the controller frees the places */
void test_restart_frees_the_places(void)
{
    (void)send(CAN_HTH_SAFETY, 0x012u, 1u);
    (void)Can_SetControllerMode(0u, CAN_CS_STOPPED);
    (void)memset(hw, 0, sizeof hw);
    (void)Can_SetControllerMode(0u, CAN_CS_STARTED);
    (void)send(CAN_HTH_SAFETY, 0x012u, 2u);
    TEST_ASSERT_TRUE(in_hw(0x012u));
}

static uint8 aborts_asked(void)
{
    uint8 i;
    uint8 n = 0u;
    for (i = 0u; i < MAX_HW; i++) {
        n += ((hw[i].used == TRUE) && (hw[i].abort == TRUE)) ? 1u : 0u;
    }
    return n;
}

static boolean abort_asked(Can_IdType id)
{
    uint8 i;
    for (i = 0u; i < MAX_HW; i++) {
        if ((hw[i].used == TRUE) && (hw[i].id == id)) {
            return hw[i].abort;
        }
    }
    return FALSE;
}

static void fill_with_safety(Can_IdType a, Can_IdType b, Can_IdType c)
{
    (void)send(CAN_HTH_SAFETY, a, 0u);
    (void)send(CAN_HTH_SAFETY, b, 0u);
    (void)send(CAN_HTH_SAFETY, c, 0u);
}

/** @verifies SWR-BSW-002 : of the waiting frames the lowest identifier goes first */
void test_lowest_waiting_identifier_goes_first(void)
{
    hw_places = 1u;
    (void)send(CAN_HTH_SAFETY, 0x001u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x300u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x100u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x200u, 0u);
    run_bus(0x7FFu);
    TEST_ASSERT_EQUAL_UINT8(4u, sent_count);
    TEST_ASSERT_EQUAL_UINT32(0x100u, sent_ids[1]);
    TEST_ASSERT_EQUAL_UINT32(0x200u, sent_ids[2]);
    TEST_ASSERT_EQUAL_UINT32(0x300u, sent_ids[3]);
}

/** @verifies SWR-BSW-002 : an aborted old frame does not replace newer data that waits */
void test_aborted_frame_does_not_overwrite_newer_data(void)
{
    hw_places = 1u;
    (void)send(CAN_HTH_SAFETY, 0x600u, 1u);
    (void)send(CAN_HTH_SAFETY, 0x600u, 2u);
    (void)send(CAN_HTH_SAFETY, 0x100u, 9u);
    TEST_ASSERT_TRUE(abort_asked(0x600u));
    run_bus(0x7FFu);
    TEST_ASSERT_EQUAL_UINT8(1u, times_sent(0x600u));
    TEST_ASSERT_EQUAL_UINT8(2u, sent_data[1]);
}

/** @verifies SWR-BSW-002 : an aborted queued frame stays ahead of the younger ones of its identifier */
void test_aborted_queued_frame_keeps_its_order(void)
{
    uint8 i;
    hw_places = 2u;
    (void)send(CAN_HTH_QUEUED, 0x600u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x050u, 0u);
    (void)send(CAN_HTH_QUEUED, 0x600u, 1u);
    (void)send(CAN_HTH_QUEUED, 0x600u, 2u);
    (void)send(CAN_HTH_SAFETY, 0x100u, 0u);
    TEST_ASSERT_TRUE(abort_asked(0x600u));
    run_bus(0x7FFu);
    TEST_ASSERT_EQUAL_UINT8(3u, times_sent(0x600u));
    for (i = 0u; i < 3u; i++) {
        TEST_ASSERT_EQUAL_UINT8(i, sent_data[sent_count - 3u + i]);
    }
}

/** @verifies SWR-BSW-002 : no abort for a frame that ranks below everything in the hardware */
void test_abort_never_takes_a_higher_priority_place(void)
{
    fill_with_safety(0x010u, 0x011u, 0x012u);
    (void)send(CAN_HTH_NORMAL, 0x500u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x013u, 0u);
    TEST_ASSERT_EQUAL_UINT8(0u, aborts_asked());
}

/** @verifies SWR-BSW-002 : with a free place (the safety one) only a frame that is not safety may be taken */
void test_abort_with_a_free_place_takes_the_lowest_normal_frame(void)
{
    (void)send(CAN_HTH_NORMAL, 0x600u, 0u);
    (void)send(CAN_HTH_NORMAL, 0x601u, 0u);
    (void)send(CAN_HTH_NORMAL, 0x100u, 0u);
    TEST_ASSERT_TRUE(abort_asked(0x601u));
    TEST_ASSERT_EQUAL_UINT8(1u, aborts_asked());
}

/** @verifies SWR-BSW-002 : in a full hardware a safety frame outranks a safety frame of lower priority */
void test_full_hardware_lets_safety_take_a_safety_place(void)
{
    fill_with_safety(0x300u, 0x302u, 0x301u);
    (void)send(CAN_HTH_SAFETY, 0x100u, 0u);
    TEST_ASSERT_TRUE(abort_asked(0x302u));
    TEST_ASSERT_EQUAL_UINT8(1u, aborts_asked());
}

/** @verifies SWR-BSW-002 : one abort at a time */
void test_one_abort_at_a_time(void)
{
    fill_with_safety(0x300u, 0x301u, 0x302u);
    (void)send(CAN_HTH_SAFETY, 0x100u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x101u, 0u);
    Can_MainFunction_Write();
    TEST_ASSERT_EQUAL_UINT8(1u, aborts_asked());
}

/** @verifies SWR-BSW-002 : the asked abort is remembered when a lower ranking frame reaches the hardware later */
void test_pending_abort_blocks_a_second_one(void)
{
    (void)send(CAN_HTH_NORMAL, 0x200u, 0u);
    (void)send(CAN_HTH_NORMAL, 0x300u, 0u);
    (void)send(CAN_HTH_NORMAL, 0x100u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x700u, 0u);  /* takes the free safety place */
    Can_MainFunction_Write();
    TEST_ASSERT_EQUAL_UINT8(1u, aborts_asked());
    TEST_ASSERT_TRUE(abort_asked(0x300u));
}

/** @verifies SWR-BSW-002 : a frame that was aborted once does not stop later aborts */
void test_abort_works_again_after_an_abort(void)
{
    hw_places = 1u;
    (void)send(CAN_HTH_SAFETY, 0x600u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x100u, 0u);
    bus_step(0u);
    Can_MainFunction_Write();
    bus_step(0x210u);
    Can_MainFunction_Write();
    TEST_ASSERT_TRUE(in_hw(0x600u));
    (void)send(CAN_HTH_SAFETY, 0x200u, 0u);
    TEST_ASSERT_TRUE(abort_asked(0x600u));
}

/* 32 queued frames of two identifiers, one of each in the hardware */
static void fill_the_queue(uint8 per_id)
{
    uint8 i;
    for (i = 0u; i < per_id; i++) {
        TEST_ASSERT_EQUAL(CAN_OK, send(CAN_HTH_QUEUED, 0x500u, i));
    }
    for (i = 0u; i < per_id; i++) {
        TEST_ASSERT_EQUAL(CAN_OK, send(CAN_HTH_QUEUED, 0x501u, i));
    }
}

/** @verifies SWR-BSW-002 : the queue holds 32 frames over all identifiers */
void test_queue_holds_32_frames(void)
{
    fill_the_queue(17u);  /* one of each leaves for the hardware at once */
    TEST_ASSERT_EQUAL(CAN_BUSY, send(CAN_HTH_QUEUED, 0x502u, 0u));
}

/** @verifies SWR-BSW-002 : an aborted frame that finds the queue full is dropped and counted */
void test_aborted_frame_with_a_full_queue_is_counted(void)
{
    extern volatile uint32 g_can_tx_busy_count;
    uint32 before;
    uint8 i;

    hw_places = 2u;
    (void)send(CAN_HTH_QUEUED, 0x600u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x050u, 0u);
    for (i = 0u; i < 16u; i++) {
        (void)send(CAN_HTH_QUEUED, 0x600u, i);
        (void)send(CAN_HTH_QUEUED, 0x601u, i);
    }
    (void)send(CAN_HTH_SAFETY, 0x010u, 0u);
    before = g_can_tx_busy_count;
    bus_step(0u);
    Can_MainFunction_Write();
    TEST_ASSERT_EQUAL_UINT32(before + 1u, g_can_tx_busy_count);
}

/** @verifies SWR-BSW-001 : a new initialisation forgets what waited */
void test_init_forgets_waiting_frames(void)
{
    static const Can_ConfigType cfg = { 500000u, 0u };
    hw_places = 1u;
    (void)send(CAN_HTH_SAFETY, 0x300u, 0u);
    (void)send(CAN_HTH_SAFETY, 0x301u, 0u);
    (void)send(CAN_HTH_QUEUED, 0x500u, 0u);
    Can_Init(&cfg);
    (void)Can_SetControllerMode(0u, CAN_CS_STARTED);
    (void)memset(hw, 0, sizeof hw);
    hw_places = 3u;
    run_bus(0x7FFu);
    TEST_ASSERT_EQUAL_UINT8(0u, sent_count);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_newest_data_wins_per_identifier);
    RUN_TEST(test_safety_frame_leaves_while_others_lose_arbitration);
    RUN_TEST(test_one_place_is_kept_for_safety);
    RUN_TEST(test_higher_priority_frame_aborts_the_lowest);
    RUN_TEST(test_queued_frames_are_not_merged);
    RUN_TEST(test_queued_frames_go_together_where_order_is_kept);
    RUN_TEST(test_queue_has_a_limit);
    RUN_TEST(test_stuck_answers_do_not_block_others);
    RUN_TEST(test_cancel_pending);
    RUN_TEST(test_restart_frees_the_places);
    RUN_TEST(test_lowest_waiting_identifier_goes_first);
    RUN_TEST(test_aborted_frame_does_not_overwrite_newer_data);
    RUN_TEST(test_aborted_queued_frame_keeps_its_order);
    RUN_TEST(test_abort_never_takes_a_higher_priority_place);
    RUN_TEST(test_abort_with_a_free_place_takes_the_lowest_normal_frame);
    RUN_TEST(test_full_hardware_lets_safety_take_a_safety_place);
    RUN_TEST(test_one_abort_at_a_time);
    RUN_TEST(test_abort_works_again_after_an_abort);
    RUN_TEST(test_pending_abort_blocks_a_second_one);
    RUN_TEST(test_queue_holds_32_frames);
    RUN_TEST(test_aborted_frame_with_a_full_queue_is_counted);
    RUN_TEST(test_init_forgets_waiting_frames);
    return UNITY_END();
}
