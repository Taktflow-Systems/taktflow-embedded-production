/** @file test_int_DriverInput_asild.c -- driver input from the SPI pins to the RTE, module level
 *  @verifies SWR-CVC-036, SWR-CVC-037, TSR-053, TSR-055
 *
 *  Swc_DriverInput and IoHwAb are the real ones. The bus is a stub with one AS5048A behind each chip select: a sensor
 *  answers only while its own chip select is the only one that is low. */
#include "unity.h"

#include "Std_Types.h"
#include "Cvc_Cfg.h"
#include "Com.h"
#include "Dem.h"
#include "Rte.h"

#define PIN_COUNT   16u
#define CS_PEDAL_0  0u
#define CS_STEER_0  6u
#define CS_BRAKE_0  8u

static uint8  pin[PIN_COUNT];
static uint16 sensor[PIN_COUNT];    /* raw value behind this chip select */
static uint8  broken[PIN_COUNT];    /* the transfer of this sensor fails */
static uint16 on_the_bus;
static uint32 rte[CVC_SIG_COUNT];

static uint8 selected(void)
{
    uint8 i;
    uint8 found = PIN_COUNT;
    for (i = 0u; i < PIN_COUNT; i++) {
        if (pin[i] == STD_LOW) {
            TEST_ASSERT_EQUAL_UINT8_MESSAGE(PIN_COUNT, found, "two chip selects at once");
            found = i;
        }
    }
    return found;
}

void Dio_WriteChannel(uint8 ChannelId, uint8 Level) { pin[ChannelId] = Level; }
uint8 Dio_ReadChannel(uint8 ChannelId) { return pin[ChannelId]; }

Std_ReturnType Spi_WriteIB(uint8 Channel, const uint16* DataBufferPtr)
{
    (void)Channel;
    (void)DataBufferPtr;
    return E_OK;
}

Std_ReturnType Spi_SyncTransmit(uint8 Sequence)
{
    uint8 cs = selected();
    (void)Sequence;
    TEST_ASSERT_TRUE_MESSAGE(cs < PIN_COUNT, "no chip select");
    on_the_bus = sensor[cs];
    return (broken[cs] != 0u) ? E_NOT_OK : E_OK;
}

Std_ReturnType Spi_ReadIB(uint8 Channel, uint16* DataBufferPtr)
{
    (void)Channel;
    DataBufferPtr[0] = on_the_bus;
    return E_OK;
}

Std_ReturnType Adc_StartGroupConversion(uint8 Group) { (void)Group; return E_NOT_OK; }
Std_ReturnType Adc_ReadGroup(uint8 Group, uint16* DataBufferPtr) { (void)Group; *DataBufferPtr = 0u; return E_NOT_OK; }
void Pwm_SetDutyCycle(uint8 ChannelNumber, uint16 DutyCycle) { (void)ChannelNumber; (void)DutyCycle; }
void Pwm_SetOutputToIdle(uint8 ChannelNumber) { (void)ChannelNumber; }
void Det_ReportError(uint16 ModuleId, uint8 InstanceId, uint8 ApiId, uint8 ErrorId)
{
    (void)ModuleId; (void)InstanceId; (void)ApiId; (void)ErrorId;
    TEST_FAIL_MESSAGE("development error");
}
Com_SignalQualityType Com_GetRxPduQuality(PduIdType RxPduId) { (void)RxPduId; return COM_SIGNAL_QUALITY_FRESH; }
void Dem_ReportErrorStatus(Dem_EventIdType EventId, Dem_EventStatusType EventStatus) { (void)EventId; (void)EventStatus; }
Std_ReturnType Rte_Read(Rte_SignalIdType SignalId, uint32* DataPtr) { *DataPtr = rte[SignalId]; return E_OK; }
Std_ReturnType Rte_Write(Rte_SignalIdType SignalId, uint32 Data) { rte[SignalId] = Data; return E_OK; }

#include "../../../bsw/ecual/IoHwAb/src/IoHwAb.c"
#include "../src/Swc_DriverInput.c"

/* The chip selects as main.c has them */
static const IoHwAb_ConfigType io_config = {
    .PedalCsChannel0      = CS_PEDAL_0,
    .PedalCsChannel1      = CS_PEDAL_0 + 1u,
    .DriverSteerCsChannel = { CS_STEER_0, CS_STEER_0 + 1u },
    .DriverBrakeCsChannel = { CS_BRAKE_0, CS_BRAKE_0 + 1u },
};
static const Swc_DriverInput_ConfigType fitted = { .fitted = TRUE };

static void run(uint8 cycles)
{
    uint8 i;
    for (i = 0u; i < cycles; i++) {
        Swc_DriverInput_MainFunction();
        TEST_ASSERT_EQUAL_UINT8_MESSAGE(PIN_COUNT, selected(), "a chip select stays low");
    }
}

static sint32 steer_request(void)
{
    return (sint32)(sint16)(uint16)rte[CVC_SIG_DRIVER_INPUT_STEER_REQUEST];
}

void setUp(void)
{
    uint8 i;
    for (i = 0u; i < PIN_COUNT; i++) {
        pin[i]    = STD_HIGH;
        sensor[i] = 0u;
        broken[i] = 0u;
    }
    sensor[CS_STEER_0]      = 8192u;
    sensor[CS_STEER_0 + 1u] = 8192u;
    sensor[CS_BRAKE_0]      = 1000u;
    sensor[CS_BRAKE_0 + 1u] = 1000u;
    rte[CVC_SIG_VEHICLE_STATE] = CVC_STATE_RUN;
    IoHwAb_Init(&io_config);
    Swc_DriverInput_Init(&fitted);
}

void tearDown(void) { }

/** @verifies SWR-CVC-036 -- every value comes from its own sensor */
void test_int_values_come_from_their_own_chip_select(void)
{
    sensor[CS_STEER_0]      = 8192u - 1500u;   /* -10 deg */
    sensor[CS_STEER_0 + 1u] = 8192u - 1200u;   /*  -8 deg */
    sensor[CS_BRAKE_0]      = 1000u + 4000u;
    sensor[CS_BRAKE_0 + 1u] = 1000u + 4300u;
    run(3u);
    TEST_ASSERT_EQUAL_INT32(-900, steer_request());
    TEST_ASSERT_EQUAL_UINT32(43u, rte[CVC_SIG_DRIVER_INPUT_BRAKE_REQUEST]);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, rte[CVC_SIG_DRIVER_INPUT_STEER_INPUT_STATUS]);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, rte[CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS]);
}

/** @verifies SWR-CVC-037, TSR-055 -- a failed transfer of any one sensor hits its own input only */
void test_int_failed_transfer_hits_its_own_input(void)
{
    uint8 i;
    for (i = 0u; i < 4u; i++) {
        setUp();
        sensor[CS_BRAKE_0]      = 6000u;
        sensor[CS_BRAKE_0 + 1u] = 6000u;
        run(3u);
        broken[CS_STEER_0 + i] = 1u;
        run(2u);
        TEST_ASSERT_EQUAL_UINT32((i < 2u) ? DRIVERINPUT_FAULT : DRIVERINPUT_OK,
                                 rte[CVC_SIG_DRIVER_INPUT_STEER_INPUT_STATUS]);
        TEST_ASSERT_EQUAL_UINT32((i < 2u) ? DRIVERINPUT_OK : DRIVERINPUT_ONE_CHANNEL,
                                 rte[CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS]);
        TEST_ASSERT_EQUAL_UINT32(50u, rte[CVC_SIG_DRIVER_INPUT_BRAKE_REQUEST]);
    }
}

/** @verifies SWR-CVC-037 -- the whole bus gone: both inputs are faulty after two samples */
void test_int_lost_bus_is_a_fault_of_both(void)
{
    uint8 i;
    run(3u);
    for (i = 0u; i < PIN_COUNT; i++) {
        broken[i] = 1u;
    }
    run(2u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_FAULT, rte[CVC_SIG_DRIVER_INPUT_STEER_INPUT_STATUS]);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_FAULT, rte[CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS]);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_int_values_come_from_their_own_chip_select);
    RUN_TEST(test_int_failed_transfer_hits_its_own_input);
    RUN_TEST(test_int_lost_bus_is_a_fault_of_both);
    return UNITY_END();
}
