/**
 * @file    test_Can_Hw_STM32_asild.c
 * @brief   Transmit buffers of the FDCAN driver in queue mode, against a fake HAL (no board)
 * @verifies SWR-BSW-002
 */
#include <string.h>
#include "unity.h"
#include "../../platform/stm32/src/Can_Hw_STM32.c"

FDCAN_GlobalTypeDef fake_fdcan1;
static uint32_t fake_pending;
static uint32_t fake_latest;
static uint32_t fake_mode;
static uint32_t fake_finish_in_add;   /* buffers the controller finishes while the driver adds */
static uint32_t fake_cancel_in_add;   /* the same, ended by a cancellation */
static boolean  fake_abort_deferred;  /* the frame is on the bus: an abort only takes effect later */

static void fake_finish(uint32_t mask)
{
    fake_fdcan1.TXBTO |= (mask & fake_pending);
    fake_pending &= ~mask;
}

static void fake_cancel(uint32_t mask) { fake_pending &= ~mask; }

HAL_StatusTypeDef HAL_RCCEx_PeriphCLKConfig(RCC_PeriphCLKInitTypeDef* p) { (void)p; return HAL_OK; }
HAL_StatusTypeDef HAL_FDCAN_Init(FDCAN_HandleTypeDef* h) { fake_mode = h->Init.TxFifoQueueMode; return HAL_OK; }
HAL_StatusTypeDef HAL_FDCAN_ConfigFilter(FDCAN_HandleTypeDef* h, FDCAN_FilterTypeDef* f) { (void)h; (void)f; return HAL_OK; }
HAL_StatusTypeDef HAL_FDCAN_ConfigGlobalFilter(FDCAN_HandleTypeDef* h, uint32_t a, uint32_t b, uint32_t c, uint32_t d)
{ (void)h; (void)a; (void)b; (void)c; (void)d; return HAL_OK; }
HAL_StatusTypeDef HAL_FDCAN_Start(FDCAN_HandleTypeDef* h) { (void)h; return HAL_OK; }
HAL_StatusTypeDef HAL_FDCAN_Stop(FDCAN_HandleTypeDef* h) { (void)h; return HAL_OK; }
HAL_StatusTypeDef HAL_FDCAN_DeInit(FDCAN_HandleTypeDef* h) { (void)h; return HAL_OK; }
uint32_t HAL_FDCAN_GetState(FDCAN_HandleTypeDef* h) { (void)h; return 1u; }
uint32_t HAL_GetTick(void) { static uint32_t t = 0u; return t++; }
HAL_StatusTypeDef HAL_FDCAN_AddMessageToTxFifoQ(FDCAN_HandleTypeDef* h, FDCAN_TxHeaderTypeDef* t, uint8_t* data)
{
    uint32_t bit;
    (void)h; (void)t; (void)data;
    fake_finish(fake_finish_in_add);
    fake_cancel(fake_cancel_in_add);
    fake_finish_in_add = 0u;
    fake_cancel_in_add = 0u;
    for (bit = 1u; bit <= 4u; bit <<= 1) {
        if ((fake_pending & bit) == 0u) {
            fake_pending |= bit;
            fake_latest = bit;
            fake_fdcan1.TXBTO &= ~bit;
            return HAL_OK;
        }
    }
    return HAL_ERROR;
}
uint32_t HAL_FDCAN_GetLatestTxFifoQRequestBuffer(FDCAN_HandleTypeDef* h) { (void)h; return fake_latest; }
uint32_t HAL_FDCAN_IsTxBufferMessagePending(FDCAN_HandleTypeDef* h, uint32_t b) { (void)h; return ((fake_pending & b) != 0u) ? 1u : 0u; }
HAL_StatusTypeDef HAL_FDCAN_AbortTxRequest(FDCAN_HandleTypeDef* h, uint32_t b) { (void)h; if (fake_abort_deferred == FALSE) { fake_cancel(b); } return HAL_OK; }
uint32_t HAL_FDCAN_GetRxFifoFillLevel(FDCAN_HandleTypeDef* h, uint32_t f) { (void)h; (void)f; return 0u; }
HAL_StatusTypeDef HAL_FDCAN_GetRxMessage(FDCAN_HandleTypeDef* h, uint32_t f, FDCAN_RxHeaderTypeDef* r, uint8_t* d)
{ (void)h; (void)f; (void)r; (void)d; return HAL_ERROR; }
HAL_StatusTypeDef HAL_FDCAN_GetProtocolStatus(FDCAN_HandleTypeDef* h, FDCAN_ProtocolStatusTypeDef* s)
{ (void)h; s->BusOff = 0u; return HAL_OK; }
HAL_StatusTypeDef HAL_FDCAN_GetErrorCounters(FDCAN_HandleTypeDef* h, FDCAN_ErrorCountersTypeDef* c)
{ (void)h; c->TxErrorCnt = 0u; c->RxErrorCnt = 0u; return HAL_OK; }

void setUp(void)
{
    fake_pending = 0u;
    fake_fdcan1.TXBTO = 0u;
    fake_finish_in_add = 0u;
    fake_cancel_in_add = 0u;
    fake_abort_deferred = FALSE;
    (void)Can_Hw_Init(500000u);
}

void tearDown(void) {}

/** @verifies SWR-BSW-002 : the controller sends by identifier, not in the order of the calls */
void test_queue_mode(void)
{
    TEST_ASSERT_EQUAL_UINT32(FDCAN_TX_QUEUE_OPERATION, fake_mode);
    TEST_ASSERT_EQUAL_UINT8(3u, Can_Hw_TxPlaces());
}

/** @verifies SWR-BSW-002 : a sent buffer is reported once with its identifier */
void test_sent_buffer_is_reported(void)
{
    uint8 data[8] = { 0 };
    Can_IdType id = 0u;
    boolean sent = FALSE;

    TEST_ASSERT_EQUAL(E_OK, Can_Hw_Transmit(0x300u, data, 8u));
    TEST_ASSERT_EQUAL(E_OK, Can_Hw_Transmit(0x012u, data, 4u));
    TEST_ASSERT_FALSE(Can_Hw_TxDone(&id, &sent));
    fake_pending &= ~2u;
    fake_fdcan1.TXBTO |= 2u;
    TEST_ASSERT_TRUE(Can_Hw_TxDone(&id, &sent));
    TEST_ASSERT_EQUAL_UINT32(0x012u, id);
    TEST_ASSERT_TRUE(sent);
    TEST_ASSERT_FALSE(Can_Hw_TxDone(&id, &sent));
}

/** @verifies SWR-BSW-002 : an aborted buffer is reported as not sent */
void test_aborted_buffer_is_not_sent(void)
{
    uint8 data[8] = { 0 };
    Can_IdType id = 0u;
    boolean sent = TRUE;

    (void)Can_Hw_Transmit(0x600u, data, 8u);
    Can_Hw_TxAbort(0x600u);
    TEST_ASSERT_TRUE(Can_Hw_TxDone(&id, &sent));
    TEST_ASSERT_EQUAL_UINT32(0x600u, id);
    TEST_ASSERT_FALSE(sent);
}

static const uint8 frame[8] = { 0 };

static void add(Can_IdType id) { TEST_ASSERT_EQUAL(E_OK, Can_Hw_Transmit(id, frame, 8u)); }

/* Takes every report; counts them per identifier and remembers the last result */
static uint8 reports[0x800];
static boolean result[0x800];

static uint8 drain(void)
{
    Can_IdType id;
    boolean sent;
    uint8 n = 0u;
    (void)memset(reports, 0, sizeof reports);
    while (Can_Hw_TxDone(&id, &sent) == TRUE) {
        reports[id]++;
        result[id] = sent;
        n++;
    }
    return n;
}

/** @verifies SWR-BSW-002 : a completion that the add itself hides is still reported (T1) */
void test_completion_inside_add_is_reported(void)
{
    add(0x010u); add(0x200u); add(0x300u);
    fake_finish_in_add = 1u;
    add(0x400u);
    TEST_ASSERT_EQUAL_UINT8(1u, drain());
    TEST_ASSERT_EQUAL_UINT8(1u, reports[0x010]);
    TEST_ASSERT_TRUE(result[0x010]);
    fake_finish(7u);
    TEST_ASSERT_EQUAL_UINT8(3u, drain());
    TEST_ASSERT_EQUAL_UINT8(1u, reports[0x400]);
}

/** @verifies SWR-BSW-002 : all three buffers finish inside one add */
void test_three_completions_inside_add(void)
{
    add(0x010u); add(0x200u); add(0x300u);
    fake_finish_in_add = 7u;
    add(0x400u);
    TEST_ASSERT_EQUAL_UINT8(3u, drain());
    TEST_ASSERT_EQUAL_UINT8(1u, reports[0x010]);
    TEST_ASSERT_EQUAL_UINT8(1u, reports[0x200]);
    TEST_ASSERT_EQUAL_UINT8(1u, reports[0x300]);
    TEST_ASSERT_TRUE(result[0x010] && result[0x200] && result[0x300]);
    fake_finish(7u);
    TEST_ASSERT_EQUAL_UINT8(1u, drain());
    TEST_ASSERT_EQUAL_UINT8(1u, reports[0x400]);
}

/** @verifies SWR-BSW-002 : the result of a frame that ended before the add is read before the add clears it */
void test_result_is_read_before_the_add_clears_it(void)
{
    add(0x600u); add(0x200u); add(0x300u);
    fake_cancel(1u);  /* ended by the controller, not by our abort */
    add(0x400u);
    TEST_ASSERT_EQUAL_UINT8(1u, drain());
    TEST_ASSERT_FALSE(result[0x600]);
}

/** @verifies SWR-BSW-002 : an abort asked and hidden by the add counts as not sent, so it is sent again */
void test_abort_hidden_by_the_add_is_not_sent(void)
{
    add(0x600u); add(0x200u); add(0x300u);
    fake_abort_deferred = TRUE;
    Can_Hw_TxAbort(0x600u);
    fake_cancel_in_add = 1u;
    add(0x100u);
    TEST_ASSERT_EQUAL_UINT8(1u, drain());
    TEST_ASSERT_FALSE(result[0x600]);
}

/** @verifies SWR-BSW-002 : an abort after the completion does not turn a sent frame into an unsent one */
void test_abort_after_completion_keeps_the_result(void)
{
    add(0x600u); add(0x200u); add(0x300u);
    fake_finish(1u);
    Can_Hw_TxAbort(0x600u);
    fake_abort_deferred = TRUE;
    add(0x100u);
    TEST_ASSERT_EQUAL_UINT8(1u, drain());
    TEST_ASSERT_TRUE(result[0x600]);
}

/** @verifies SWR-BSW-002 : an abort does not stay with the buffer for its next frame */
void test_abort_mark_ends_with_the_frame(void)
{
    add(0x600u); add(0x200u); add(0x300u);
    Can_Hw_TxAbort(0x600u);
    TEST_ASSERT_EQUAL_UINT8(1u, drain());
    add(0x100u);
    fake_finish_in_add = 1u;
    add(0x101u);
    TEST_ASSERT_EQUAL_UINT8(1u, drain());
    TEST_ASSERT_TRUE(result[0x100]);
}

/** @verifies SWR-BSW-002 : reports that nobody takes are kept, and then no further frame is taken */
void test_reports_are_never_overwritten(void)
{
    uint16 i;
    uint8 accepted = 0u;
    for (i = 0u; i < 20u; i++) {
        fake_finish_in_add = 7u;
        accepted += (Can_Hw_Transmit((Can_IdType)(0x100u + i), frame, 8u) == E_OK) ? 1u : 0u;
    }
    TEST_ASSERT_TRUE(accepted < 20u);
    fake_finish_in_add = 0u;
    fake_finish(7u);
    TEST_ASSERT_EQUAL_UINT8(accepted, drain());
    for (i = 0u; i < accepted; i++) {
        TEST_ASSERT_EQUAL_UINT8(1u, reports[0x100u + i]);
    }
    add(0x500u);
}

/** @verifies SWR-BSW-002 : a restart drops the reports of the old run */
void test_init_drops_old_reports(void)
{
    add(0x100u); add(0x101u); add(0x102u);
    fake_finish_in_add = 7u;
    add(0x103u);
    (void)Can_Hw_Init(500000u);
    TEST_ASSERT_EQUAL_UINT8(0u, drain());
}

/** @verifies SWR-BSW-002 : any order of add, take, abort and completion gives one true report per frame */
void test_random_order_loses_nothing(void)
{
    static uint8 added[0x800], reported[0x800], left_bus[0x800];
    Can_IdType held[3] = { 0u, 0u, 0u };  /* what the fake hardware carries */
    uint32_t seed = 1u;
    Can_IdType next = 1u;
    uint32_t step;

    for (step = 0u; (step < 40000u) && (next < 0x7F0u); step++) {
        uint32_t before = fake_pending;
        uint32_t done_mask;
        uint32_t mask;
        uint8 n;
        Can_IdType id;
        boolean sent;

        seed = (seed * 1103515245u) + 12345u;
        mask = (seed >> 8) & 7u;
        switch ((seed >> 16) % 5u) {
        case 0u:
            fake_finish_in_add = mask;
            fake_cancel_in_add = 0u;
            if (Can_Hw_Transmit(next, frame, 8u) == E_OK) {
                done_mask = before & mask;
                for (n = 0u; n < 3u; n++) {
                    if ((done_mask & (1u << n)) != 0u) { left_bus[held[n]] = 1u; }
                    if (fake_latest == (1u << n)) { held[n] = next; }
                }
                added[next] = 1u;
                next++;
            }
            break;
        case 1u:
            done_mask = fake_pending & mask;
            fake_finish(mask);
            for (n = 0u; n < 3u; n++) {
                if ((done_mask & (1u << n)) != 0u) { left_bus[held[n]] = 1u; }
            }
            break;
        case 2u:
            fake_abort_deferred = ((seed & 1u) != 0u) ? TRUE : FALSE;
            Can_Hw_TxAbort(held[(seed >> 4) % 3u]);
            break;
        default:
            if (Can_Hw_TxDone(&id, &sent) == TRUE) {
                TEST_ASSERT_EQUAL_UINT8(1u, added[id]);
                TEST_ASSERT_EQUAL_UINT8_MESSAGE(0u, reported[id], "reported twice");
                reported[id] = 1u;
                if (sent == TRUE) {
                    TEST_ASSERT_EQUAL_UINT8_MESSAGE(1u, left_bus[id], "reported sent, never left");
                }
            }
            break;
        }
    }
    fake_finish_in_add = 0u;
    fake_finish(7u);
    for (;;) {
        Can_IdType id;
        boolean sent;
        if (Can_Hw_TxDone(&id, &sent) != TRUE) { break; }
        TEST_ASSERT_EQUAL_UINT8_MESSAGE(0u, reported[id], "reported twice");
        reported[id] = 1u;
    }
    TEST_ASSERT_TRUE(next > 1000u);
    TEST_ASSERT_EQUAL_MEMORY_MESSAGE(added, reported, sizeof added, "a frame was never reported");
}

/* ---- the real Can driver on top ---- */

void CanIf_RxIndication(Can_IdType canId, const uint8* sduPtr, uint8 dlc) { (void)canId; (void)sduPtr; (void)dlc; }
void CanIf_ControllerBusOff(uint8 controllerId) { (void)controllerId; }

/** @verifies SWR-BSW-002 : one completion inside an add does not block the identifier for ever (T1) */
void test_identifier_is_not_blocked_for_ever(void)
{
    static const Can_ConfigType cfg = { 500000u, 0u };
    uint8 data[8] = { 0 };
    Can_PduType beat = { 0x010u, 8u, data };
    Can_PduType other = { 0x300u, 8u, data };
    uint16 i;
    uint16 left = 0u;
    uint8 n;

    Can_Init(&cfg);
    (void)Can_SetControllerMode(0u, CAN_CS_STARTED);
    (void)Can_Write(CAN_HTH_SAFETY, &beat);
    fake_finish_in_add = 1u;  /* the heartbeat leaves while the next frame is added */
    (void)Can_Write(CAN_HTH_SAFETY, &other);
    for (i = 0u; i < 1000u; i++) {
        (void)Can_Write(CAN_HTH_SAFETY, &beat);
        for (n = 0u; n < 3u; n++) {
            left += (((fake_pending & (1u << n)) != 0u) && (can_hw_tx_id[n] == 0x010u)) ? 1u : 0u;
        }
        fake_finish(7u);
        Can_MainFunction_Write();
    }
    TEST_ASSERT_EQUAL_UINT16(1000u, left);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_queue_mode);
    RUN_TEST(test_sent_buffer_is_reported);
    RUN_TEST(test_aborted_buffer_is_not_sent);
    RUN_TEST(test_completion_inside_add_is_reported);
    RUN_TEST(test_three_completions_inside_add);
    RUN_TEST(test_result_is_read_before_the_add_clears_it);
    RUN_TEST(test_abort_hidden_by_the_add_is_not_sent);
    RUN_TEST(test_abort_after_completion_keeps_the_result);
    RUN_TEST(test_abort_mark_ends_with_the_frame);
    RUN_TEST(test_reports_are_never_overwritten);
    RUN_TEST(test_init_drops_old_reports);
    RUN_TEST(test_random_order_loses_nothing);
    RUN_TEST(test_identifier_is_not_blocked_for_ever);
    return UNITY_END();
}
