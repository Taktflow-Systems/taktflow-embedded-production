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
HAL_StatusTypeDef HAL_FDCAN_AbortTxRequest(FDCAN_HandleTypeDef* h, uint32_t b) { (void)h; fake_pending &= ~b; return HAL_OK; }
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

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_queue_mode);
    RUN_TEST(test_sent_buffer_is_reported);
    RUN_TEST(test_aborted_buffer_is_not_sent);
    return UNITY_END();
}
