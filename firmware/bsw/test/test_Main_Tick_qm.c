/**
 * @file    test_Main_Tick_qm.c
 * @brief   Unit tests of the main loop period bookkeeping
 * @author  Taktflow Systems
 * @date    2026-12-25
 */
#include "unity.h"
#include "Main_Tick.h"

void setUp(void) { }
void tearDown(void) { }

/* A loop that wakes 5 percent late must still run 100 blocks per second */
void test_Late_wakeups_do_not_lengthen_the_period(void)
{
    uint32 last = 0u;
    uint32 runs = 0u;
    uint32 now;

    for (now = 1050u; now <= 1001000u; now += 1050u) {
        if ((now - last) >= 10000u) {
            last = Main_TickAdvance(last, now, 10000u);
            runs++;
        }
    }
    TEST_ASSERT_TRUE((runs >= 99u) && (runs <= 101u));
}

void test_Exact_wakeups_keep_the_time_base(void)
{
    TEST_ASSERT_EQUAL_UINT32(20000u, Main_TickAdvance(10000u, 20000u, 10000u));
}

void test_Long_stall_is_not_replayed(void)
{
    TEST_ASSERT_EQUAL_UINT32(900000u, Main_TickAdvance(10000u, 900000u, 10000u));
}

void test_Timer_wrap(void)
{
    TEST_ASSERT_EQUAL_UINT32(4u, Main_TickAdvance(0xFFFFFFFAu, 8u, 10u));
}

static uint32 rte_calls;
static void count_rte(void) { rte_calls++; }

/* Rte_MainFunction counts milliseconds: a 10 ms loop owes it 10 calls */
void test_Rte_gets_one_call_per_millisecond(void)
{
    rte_calls = 0u;
    Main_TickRunMs(count_rte, 10u);
    TEST_ASSERT_EQUAL_UINT32(10u, rte_calls);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Late_wakeups_do_not_lengthen_the_period);
    RUN_TEST(test_Exact_wakeups_keep_the_time_base);
    RUN_TEST(test_Long_stall_is_not_replayed);
    RUN_TEST(test_Timer_wrap);
    RUN_TEST(test_Rte_gets_one_call_per_millisecond);
    return UNITY_END();
}
