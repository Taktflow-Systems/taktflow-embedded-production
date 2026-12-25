/**
 * @file    test_rzc_current_chain_asila.c
 * @brief   ADC counts to milliamps and overcurrent: real IoHwAb and Swc_CurrentMonitor
 * @author  Taktflow Systems
 * @date    2026-12-25
 *
 * @verifies SWR-RZC-005, SWR-RZC-006, SWR-RZC-008
 */
#include "unity.h"
#include "Rzc_Cfg.h"
#include "Rzc_App.h"

#include "../../../bsw/ecual/IoHwAb/src/IoHwAb.c"
#include "../src/Swc_CurrentMonitor.c"

static uint16 adc_counts;
static uint32 rte_current;
static uint32 rte_oc;

Std_ReturnType Adc_StartGroupConversion(uint8 g) { (void)g; return E_OK; }
Std_ReturnType Adc_ReadGroup(uint8 g, uint16* d) { (void)g; *d = adc_counts; return E_OK; }
Std_ReturnType Spi_WriteIB(uint8 c, const uint16* d) { (void)c; (void)d; return E_OK; }
Std_ReturnType Spi_ReadIB(uint8 c, uint16* d) { (void)c; *d = 0u; return E_OK; }
Std_ReturnType Spi_SyncTransmit(uint8 s) { (void)s; return E_OK; }
void Pwm_SetDutyCycle(uint8 c, uint16 d) { (void)c; (void)d; }
void Pwm_SetOutputToIdle(uint8 c) { (void)c; }
uint8 Dio_ReadChannel(uint8 c) { (void)c; return 0u; }
void Dio_WriteChannel(uint8 c, uint8 l) { (void)c; (void)l; }
uint8 Dio_FlipChannel(uint8 c) { (void)c; return 0u; }
void Det_ReportError(uint16 m, uint8 i, uint8 a, uint8 e) { (void)m; (void)i; (void)a; (void)e; }
void Dem_ReportErrorStatus(Dem_EventIdType e, Dem_EventStatusType s) { (void)e; (void)s; }
Std_ReturnType Rte_Read(uint16 id, uint32* v) { (void)id; (void)v; return E_OK; }

Std_ReturnType Rte_Write(uint16 id, uint32 v)
{
    if (id == RZC_SIG_CURRENT_MA) { rte_current = v; }
    if (id == RZC_SIG_OVERCURRENT) { rte_oc = v; }
    return E_OK;
}

static const IoHwAb_ConfigType cfg;

/* 100 mV/A around mid rail: counts for a current in mA */
static uint16 counts_for(sint32 ma)
{
    return (uint16)(2048 + ((ma * 4096) / 33000));
}

static void start(uint16 zero_counts)
{
    adc_counts = zero_counts;
    IoHwAb_Init(&cfg);
    Swc_CurrentMonitor_Init();
}

static void run(uint16 cycles)
{
    uint16 i;
    for (i = 0u; i < cycles; i++) {
        Swc_CurrentMonitor_MainFunction();
    }
}

void setUp(void) { rte_current = 0xFFFFu; rte_oc = 0xFFu; }
void tearDown(void) { }

void test_No_current_reads_zero(void)
{
    start(2048u);
    run(20u);
    TEST_ASSERT_EQUAL_UINT32(0u, rte_current);
    TEST_ASSERT_EQUAL_UINT32(0u, rte_oc);
}

void test_Ten_amps_in_both_directions(void)
{
    start(2048u);
    adc_counts = counts_for(10000);
    run(20u);
    TEST_ASSERT_UINT_WITHIN(20u, 10000u, rte_current);
    adc_counts = counts_for(-10000);
    run(20u);
    TEST_ASSERT_UINT_WITHIN(20u, 10000u, rte_current);
    TEST_ASSERT_EQUAL_UINT32(0u, rte_oc);
}

/* SWR-RZC-008: the calibrated offset is the zero of the conversion */
void test_Calibrated_offset_is_used(void)
{
    start(2148u);
    run(20u);
    TEST_ASSERT_EQUAL_UINT32(0u, rte_current);
}

/* The sensor ends near 16.5 A, below the 25 A threshold: an end reading must trip */
void test_Saturated_sensor_trips_overcurrent(void)
{
    start(2048u);
    adc_counts = 4095u;
    run(20u);
    TEST_ASSERT_TRUE(rte_current > RZC_CURRENT_OC_THRESH_MA);
    TEST_ASSERT_EQUAL_UINT32(1u, rte_oc);
}

void test_Output_at_ground_trips_overcurrent(void)
{
    start(2048u);
    adc_counts = 0u;
    run(20u);
    TEST_ASSERT_EQUAL_UINT32(1u, rte_oc);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_No_current_reads_zero);
    RUN_TEST(test_Ten_amps_in_both_directions);
    RUN_TEST(test_Calibrated_offset_is_used);
    RUN_TEST(test_Saturated_sensor_trips_overcurrent);
    RUN_TEST(test_Output_at_ground_trips_overcurrent);
    return UNITY_END();
}
