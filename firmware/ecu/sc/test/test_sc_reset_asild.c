/**
 * @file    test_sc_reset_asild.c
 * @brief   Which reset causes may close the relay (SSR-SC-006, -007, finding T2)
 * @date    2026-12-25
 *
 * @copyright Taktflow Systems 2026
 */
#include "unity.h"
#include "../src/sc_reset.c"

void setUp(void) { }
void tearDown(void) { }

void test_power_on_reset_is_power_on(void)
{
    TEST_ASSERT_TRUE(SC_Reset_IsPowerOn(0x8000u));
}

/* The reset pin is driven during a power-on, so its flag can come with PORST */
void test_power_on_reset_with_the_pin_flag_is_power_on(void)
{
    TEST_ASSERT_TRUE(SC_Reset_IsPowerOn(0x8008u));
}

void test_watchdog_and_external_resets_are_no_power_on(void)
{
    TEST_ASSERT_FALSE(SC_Reset_IsPowerOn(0x2000u));   /* watchdog */
    TEST_ASSERT_FALSE(SC_Reset_IsPowerOn(0x1000u));   /* watchdog 2 */
    TEST_ASSERT_FALSE(SC_Reset_IsPowerOn(0x0008u));   /* external pin */
    TEST_ASSERT_FALSE(SC_Reset_IsPowerOn(0x4008u));   /* oscillator failure */
}

void test_software_cpu_and_debug_resets_are_no_power_on(void)
{
    TEST_ASSERT_FALSE(SC_Reset_IsPowerOn(0x0010u));   /* software */
    TEST_ASSERT_FALSE(SC_Reset_IsPowerOn(0x0020u));   /* CPU */
    TEST_ASSERT_FALSE(SC_Reset_IsPowerOn(0x0800u));   /* debug */
}

void test_unknown_cause_is_no_power_on(void)
{
    TEST_ASSERT_FALSE(SC_Reset_IsPowerOn(0u));        /* nothing kept, or already used */
    TEST_ASSERT_FALSE(SC_Reset_IsPowerOn(0x0080u));   /* interconnect */
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_power_on_reset_is_power_on);
    RUN_TEST(test_power_on_reset_with_the_pin_flag_is_power_on);
    RUN_TEST(test_watchdog_and_external_resets_are_no_power_on);
    RUN_TEST(test_software_cpu_and_debug_resets_are_no_power_on);
    RUN_TEST(test_unknown_cause_is_no_power_on);
    return UNITY_END();
}
