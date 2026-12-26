/** @file test_cvc_dtc_devices_asilb.c -- E-stop, display and self-test faults reach 0x500 through the real Dem.c
 *  @verifies SWR-CVC-018, SWR-CVC-029 */
#include "unity.h"
#include "Std_Types.h"
#include "Swc_EStop.h"
#include "Swc_Dashboard.h"
#include "Swc_SelfTest.h"
#include "Cvc_Cfg.h"
#include "IoHwAb.h"
#include "Rte.h"
#include "Ssd1306.h"

#include "cvc_dem_bus.h"

/* both units name their state alike */
#define initialized estop_initialized
#include "../src/Swc_EStop.c"
#undef initialized
#include "../src/Swc_Dashboard.c"
#include "../src/Swc_SelfTest.c"

static uint8 estop_pin;
static Std_ReturnType display_result;
static Std_ReturnType spi_result;

Std_ReturnType IoHwAb_ReadEStop(uint8* s) { *s = estop_pin; return E_OK; }
Std_ReturnType Rte_Read(Rte_SignalIdType id, uint32* p) { (void)id; *p = 0u; return E_OK; }
Std_ReturnType Rte_Write(Rte_SignalIdType id, uint32 v) { (void)id; (void)v; return E_OK; }
Std_ReturnType Ssd1306_Init(void) { return E_OK; }
void Ssd1306_Clear(void) {}
void Ssd1306_SetCursor(uint8 page, uint8 col) { (void)page; (void)col; }
Std_ReturnType Ssd1306_WriteString(const char* str) { (void)str; return display_result; }
Std_ReturnType SelfTest_Hw_SpiLoopback(void) { return spi_result; }
Std_ReturnType SelfTest_Hw_CanLoopback(void) { return E_OK; }
Std_ReturnType SelfTest_Hw_NvmCheck(void) { return E_OK; }
Std_ReturnType SelfTest_Hw_OledAck(void) { return E_OK; }
Std_ReturnType SelfTest_Hw_MpuVerify(void) { return E_OK; }
Std_ReturnType SelfTest_Hw_CanaryCheck(void) { return E_OK; }
Std_ReturnType SelfTest_Hw_RamPattern(void) { return E_OK; }

void setUp(void)
{
    estop_pin = STD_LOW;
    display_result = E_OK;
    spi_result = E_OK;
    bus_init();
    Dem_SetDtcCode(CVC_DTC_ESTOP_ACTIVATED, 0x00E101u);
    Dem_SetDtcCode(CVC_DTC_DISPLAY_COMM, 0xC70100u);
}

void tearDown(void) {}

void test_EStop_is_broadcast(void)
{
    uint8 i;
    Swc_EStop_Init();
    estop_pin = STD_HIGH;
    for (i = 0u; i < 3u; i++) {
        Swc_EStop_MainFunction();
    }
    TEST_ASSERT_TRUE(bus_has(0x00E101u));
}

void test_Dead_display_is_broadcast(void)
{
    uint16 i;
    Swc_Dashboard_Init();
    display_result = E_NOT_OK;
    for (i = 0u; i < 200u; i++) {   /* 2 s */
        Swc_Dashboard_MainFunction();
    }
    TEST_ASSERT_TRUE(bus_has(0xC70100u));
}

void test_Failed_self_test_is_broadcast(void)
{
    spi_result = E_NOT_OK;
    TEST_ASSERT_EQUAL_UINT8(SELF_TEST_FAILED, Swc_SelfTest_Startup());
    TEST_ASSERT_TRUE(bus_has(0xC60200u));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_EStop_is_broadcast);
    RUN_TEST(test_Dead_display_is_broadcast);
    RUN_TEST(test_Failed_self_test_is_broadcast);
    return UNITY_END();
}
