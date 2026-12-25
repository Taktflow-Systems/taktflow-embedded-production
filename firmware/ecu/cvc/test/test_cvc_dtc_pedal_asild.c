/** @file test_cvc_dtc_pedal_asild.c -- a latched pedal fault reaches 0x500 through the real Dem.c
 *  @verifies SSR-CVC-006, SWR-CVC-005 */
#include "unity.h"
#include "Std_Types.h"
#include "Swc_Pedal.h"
#include "Cvc_Cfg.h"
#include "IoHwAb.h"
#include "Rte.h"
#include "Com.h"

#include "cvc_dem_bus.h"
#include "../src/Swc_Pedal.c"

static uint16 angle[2];
static Std_ReturnType result[2];

Std_ReturnType IoHwAb_ReadPedalAngle(uint8 id, uint16* a) { *a = angle[id]; return result[id]; }
Std_ReturnType Rte_Read(Rte_SignalIdType id, uint32* p)
{
    *p = (id == CVC_SIG_VEHICLE_STATE) ? CVC_STATE_RUN : 0u;
    return E_OK;
}
Std_ReturnType Rte_Write(Rte_SignalIdType id, uint32 v) { (void)id; (void)v; return E_OK; }
Com_SignalQualityType Com_GetRxPduQuality(PduIdType id) { (void)id; return COM_SIGNAL_QUALITY_FRESH; }

static const Swc_Pedal_ConfigType cfg = {
    .plausThreshold = CVC_PEDAL_PLAUS_THRESHOLD, .plausDebounce = CVC_PEDAL_PLAUS_DEBOUNCE,
    .stuckThreshold = CVC_PEDAL_STUCK_THRESHOLD, .stuckCycles = CVC_PEDAL_STUCK_CYCLES,
    .latchClearCycles = CVC_PEDAL_LATCH_CLEAR_CYCLES,
};

static void run(uint16 cycles)
{
    uint16 i;
    for (i = 0u; i < cycles; i++) {
        Swc_Pedal_MainFunction();
    }
}

void setUp(void)
{
    angle[0] = 1000u;
    angle[1] = 1000u;
    result[0] = E_OK;
    result[1] = E_OK;
    bus_init();
    Dem_SetDtcCode(CVC_DTC_PEDAL_SENSOR1_FAIL, 0xC00200u);
    Dem_SetDtcCode(CVC_DTC_PEDAL_SENSOR2_FAIL, 0xC00300u);
    Swc_Pedal_Init(&cfg);
    run(20u);   /* healthy for a while: Dem stands at its pass limit */
}

void tearDown(void) {}

static void one_spi_failure(uint8 sensor, uint32 code)
{
    result[sensor] = E_NOT_OK;
    run(1u);
    result[sensor] = E_OK;
    run(20u);
    TEST_ASSERT_TRUE(bus_has(code));
}

void test_Sensor1_failure_is_broadcast(void) { one_spi_failure(0u, 0xC00200u); }
void test_Sensor2_failure_is_broadcast(void) { one_spi_failure(1u, 0xC00300u); }

void test_Short_plausibility_fault_is_broadcast(void)
{
    angle[1] = (uint16)(1000u + CVC_PEDAL_PLAUS_THRESHOLD);
    run(CVC_PEDAL_PLAUS_DEBOUNCE);
    angle[1] = 1000u;
    run(20u);
    TEST_ASSERT_TRUE(bus_has(0xC00100u));
}

/** A healed fault is passed again, so a new one counts as a new occurrence */
void test_New_fault_after_the_latch_is_a_new_occurrence(void)
{
    uint32 count = 0u;
    one_spi_failure(0u, 0xC00200u);
    run(CVC_PEDAL_LATCH_CLEAR_CYCLES + 20u);
    one_spi_failure(0u, 0xC00200u);
    (void)Dem_GetOccurrenceCounter(CVC_DTC_PEDAL_SENSOR1_FAIL, &count);
    TEST_ASSERT_EQUAL_UINT32(2u, count);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Sensor1_failure_is_broadcast);
    RUN_TEST(test_Sensor2_failure_is_broadcast);
    RUN_TEST(test_Short_plausibility_fault_is_broadcast);
    RUN_TEST(test_New_fault_after_the_latch_is_a_new_occurrence);
    return UNITY_END();
}
