/**
 * @file    test_Com_E2eReuse_asild.c
 * @brief   The alive counter of a frame that is replaced before it left does not jump
 * @verifies SWR-BSW-016
 */
#include "unity.h"
#include "Com.h"

static boolean frame_waits;
static uint8   last_counter;

Std_ReturnType PduR_Transmit(PduIdType TxPduId, const PduInfoType* PduInfoPtr)
{
    (void)TxPduId;
    last_counter = (uint8)(PduInfoPtr->SduDataPtr[0] >> 4u);
    return E_OK;
}

Std_ReturnType PduR_CancelTransmit(PduIdType TxPduId)
{
    (void)TxPduId;
    return (frame_waits == TRUE) ? E_OK : E_NOT_OK;
}

static const Com_TxPduConfigType tx_pdu[] = {
    { 0u, 8u, 10u, COM_TX_MODE_PERIODIC, TRUE, 3u, 4u, 8u },
};

static const Com_ConfigType config = { .txPduConfig = tx_pdu, .txPduCount = 1u, .mainFunctionPeriodMs = 10u };

void setUp(void)
{
    frame_waits = FALSE;
    last_counter = 0u;
    Com_Init(&config);
}

void tearDown(void) {}

static uint8 send(void)
{
    TEST_ASSERT_EQUAL(E_OK, Com_TriggerIPDUSend(0u));
    return last_counter;
}

/** @verifies SWR-BSW-016 */
void test_counter_steps_by_one_for_frames_that_left(void)
{
    TEST_ASSERT_EQUAL_UINT8(1u, send());
    TEST_ASSERT_EQUAL_UINT8(2u, send());
}

/** @verifies SWR-BSW-016 */
void test_replaced_frame_keeps_its_counter(void)
{
    (void)send();
    (void)send();
    frame_waits = TRUE;
    TEST_ASSERT_EQUAL_UINT8(2u, send());
    TEST_ASSERT_EQUAL_UINT8(2u, send());
    frame_waits = FALSE;
    TEST_ASSERT_EQUAL_UINT8(3u, send());
}

/** @verifies SWR-BSW-016 */
void test_counter_wraps_backwards(void)
{
    uint8 i;
    for (i = 0u; i < 16u; i++) {
        (void)send();
    }
    frame_waits = TRUE;
    TEST_ASSERT_EQUAL_UINT8(0u, send());
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_counter_steps_by_one_for_frames_that_left);
    RUN_TEST(test_replaced_frame_keeps_its_counter);
    RUN_TEST(test_counter_wraps_backwards);
    return UNITY_END();
}
