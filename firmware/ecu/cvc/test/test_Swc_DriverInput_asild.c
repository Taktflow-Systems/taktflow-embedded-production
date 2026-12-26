/** @file test_Swc_DriverInput_asild.c -- steering wheel and service brake of the driver
 *  @verifies SWR-CVC-036, SWR-CVC-037, SWR-CVC-038, TSR-053 to TSR-057 */
#include "unity.h"

#include "Std_Types.h"
#include "Cvc_Cfg.h"
#include "Com.h"
#include "Dem.h"
#include "IoHwAb.h"
#include "Rte.h"

/* ---- Mocks ---- */

static uint16 raw_steer[2];
static uint16 raw_brake[2];
static uint8  steer_dead[2];
static uint8  brake_dead[2];
static uint32 rte[CVC_SIG_COUNT];
static uint8  dem_failed[256];
static Com_SignalQualityType speed_quality;

Std_ReturnType IoHwAb_ReadDriverSteer(uint8 SensorId, uint16* Angle)
{
    *Angle = raw_steer[SensorId];
    return (steer_dead[SensorId] != 0u) ? E_NOT_OK : E_OK;
}

Std_ReturnType IoHwAb_ReadDriverBrake(uint8 SensorId, uint16* Angle)
{
    *Angle = raw_brake[SensorId];
    return (brake_dead[SensorId] != 0u) ? E_NOT_OK : E_OK;
}

Std_ReturnType Rte_Read(Rte_SignalIdType SignalId, uint32* DataPtr)
{
    *DataPtr = rte[SignalId];
    return E_OK;
}

Std_ReturnType Rte_Write(Rte_SignalIdType SignalId, uint32 Data)
{
    rte[SignalId] = Data;
    return E_OK;
}

Com_SignalQualityType Com_GetRxPduQuality(PduIdType RxPduId)
{
    TEST_ASSERT_EQUAL_UINT16(CVC_COM_RX_MOTOR_STATUS, RxPduId);
    return speed_quality;
}

void Dem_ReportErrorStatus(Dem_EventIdType EventId, Dem_EventStatusType EventStatus)
{
    if (EventStatus == DEM_EVENT_STATUS_FAILED) {
        dem_failed[EventId]++;
    }
}

#include "../src/Swc_DriverInput.c"

/* ---- Helpers ---- */

/* The limits as SSR-CVC-037 has them, written out here: a limit taken from the source would follow a wrong one */
#define WHEEL_MID        8192
#define WHEEL_PER_DEG    150
#define WHEEL_MIN        1342u    /* -45 deg and 100 counts */
#define WHEEL_MAX        15042u
#define WHEEL_DIFF       750u     /* 5 deg */
#define PEDAL_ZERO       1000u
#define PEDAL_PER_PCT    100u
#define PEDAL_MIN        900u     /* 0 percent and 100 counts */
#define PEDAL_MAX        11100u
#define PEDAL_DIFF       500u     /* 5 percent */
#define STANDSTILL_RPM   30u

#define STEER_STATUS  rte[CVC_SIG_DRIVER_INPUT_STEER_INPUT_STATUS]
#define BRAKE_STATUS  rte[CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS]
#define BRAKE_REQUEST rte[CVC_SIG_DRIVER_INPUT_BRAKE_REQUEST]

static const Swc_DriverInput_ConfigType fitted     = { .fitted = TRUE };
static const Swc_DriverInput_ConfigType not_fitted = { .fitted = FALSE };

static void wheel(sint32 deg)
{
    raw_steer[0] = (uint16)(WHEEL_MID + (deg * WHEEL_PER_DEG));
    raw_steer[1] = raw_steer[0];
}

static void brake(uint16 pct)
{
    raw_brake[0] = (uint16)(PEDAL_ZERO + (pct * PEDAL_PER_PCT));
    raw_brake[1] = raw_brake[0];
}

static void run(uint16 cycles)
{
    uint16 i;
    for (i = 0u; i < cycles; i++) {
        Swc_DriverInput_MainFunction();
    }
}

/** Command in 0.01 deg as Swc_CvcCom takes it from the slot */
static sint32 shaped(void)
{
    return (sint32)(sint16)(uint16)rte[CVC_SIG_DRIVER_STEER_SHAPED];
}

static sint32 request(void)
{
    return (sint32)(sint16)(uint16)rte[CVC_SIG_DRIVER_INPUT_STEER_REQUEST];
}

void setUp(void)
{
    uint16 i;
    for (i = 0u; i < CVC_SIG_COUNT; i++) {
        rte[i] = 0u;
    }
    for (i = 0u; i < 256u; i++) {
        dem_failed[i] = 0u;
    }
    for (i = 0u; i < 2u; i++) {
        steer_dead[i] = 0u;
        brake_dead[i] = 0u;
    }
    speed_quality = COM_SIGNAL_QUALITY_FRESH;
    rte[CVC_SIG_VEHICLE_STATE] = CVC_STATE_RUN;
    wheel(0);
    brake(0u);
    Swc_DriverInput_Init(&fitted);
}

void tearDown(void) { }

/* ---- Start ---- */

/** @verifies SWR-CVC-037 -- a centred wheel and a released brake raise nothing */
void test_Start_values_are_no_fault(void)
{
    run(300u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, BRAKE_STATUS);
    TEST_ASSERT_EQUAL_INT32(0, shaped());
    TEST_ASSERT_EQUAL_UINT32(0u, BRAKE_REQUEST);
    TEST_ASSERT_EQUAL_UINT8(0u, dem_failed[CVC_DTC_STEER_INPUT]);
    TEST_ASSERT_EQUAL_UINT8(0u, dem_failed[CVC_DTC_BRAKE_INPUT]);
}

/** @verifies SWR-CVC-037 -- without a configuration both inputs are faulty, never silently healthy */
void test_No_configuration_is_a_fault(void)
{
    Swc_DriverInput_Init(NULL_PTR);
    run(1u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_FAULT, STEER_STATUS);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_FAULT, BRAKE_STATUS);
}

/** @verifies SWR-CVC-036 -- hardware without the sensors: centred, released, no fault, whatever the SPI reads */
void test_Not_fitted_reads_nothing(void)
{
    Swc_DriverInput_Init(&not_fitted);
    raw_steer[0] = 0u;
    raw_brake[1] = 0x3FFFu;
    steer_dead[1] = 1u;
    run(10u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, BRAKE_STATUS);
    TEST_ASSERT_EQUAL_INT32(0, shaped());
    TEST_ASSERT_EQUAL_UINT32(0u, BRAKE_REQUEST);
}

void test_Not_initialised_writes_nothing(void)
{
    Input_Initialized = FALSE;
    brake(50u);
    run(2u);
    TEST_ASSERT_EQUAL_UINT32(0u, BRAKE_REQUEST);
}

/* ---- Values ---- */

/** @verifies SWR-CVC-036 -- signed 0.01 deg over the whole range */
void test_Steer_request_scale(void)
{
    sint32 deg;
    for (deg = -45; deg <= 45; deg += 5) {
        wheel(deg);
        run(1u);
        TEST_ASSERT_EQUAL_INT32(deg * 100, request());
        TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
    }
}

/** @verifies SWR-CVC-036 -- 0 to 100 percent, the margin at both ends is clamped */
void test_Brake_request_scale(void)
{
    uint16 pct;
    for (pct = 0u; pct <= 100u; pct += 5u) {
        brake(pct);
        run(1u);
        TEST_ASSERT_EQUAL_UINT32(pct, BRAKE_REQUEST);
    }
    raw_brake[0] = PEDAL_MAX;
    raw_brake[1] = PEDAL_MAX;
    run(1u);
    TEST_ASSERT_EQUAL_UINT32(100u, BRAKE_REQUEST);
    raw_brake[0] = PEDAL_MIN;
    raw_brake[1] = PEDAL_MIN;
    run(1u);
    TEST_ASSERT_EQUAL_UINT32(0u, BRAKE_REQUEST);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, BRAKE_STATUS);
}

/* ---- Steering faults (TSR-054) ---- */

/** Two bad samples of this kind latch the fault and hold the angle; one does not */
static void steer_fault_case(uint8 kind, uint8 sensor)
{
    char msg[24] = "kind 0 sensor 0";
    msg[5]  = (char)('0' + kind);
    msg[14] = (char)('0' + sensor);

    setUp();
    wheel(10);
    run(50u);
    TEST_ASSERT_EQUAL_INT32(1000, shaped());
    switch (kind) {
    case 0u:  steer_dead[sensor] = 1u;                                                break;
    case 1u:  raw_steer[sensor]  = (uint16)(WHEEL_MIN - 1u);                      break;
    case 2u:  raw_steer[sensor]  = (uint16)(WHEEL_MAX + 1u);                      break;
    default:  raw_steer[sensor]  = (uint16)(raw_steer[sensor] + WHEEL_DIFF + 1u); break;
    }
    run(1u);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(DRIVERINPUT_UNCONFIRMED, STEER_STATUS, msg);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(1000u, (uint32)shaped(), msg);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(0u, dem_failed[CVC_DTC_STEER_INPUT], msg);
    run(1u);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(DRIVERINPUT_FAULT, STEER_STATUS, msg);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(1000u, (uint32)shaped(), msg);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(1u, dem_failed[CVC_DTC_STEER_INPUT], msg);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(DRIVERINPUT_OK, BRAKE_STATUS, msg);

    /* it stays, and reports on so that Dem confirms it */
    steer_dead[sensor] = 0u;
    wheel(-20);
    run(200u);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(DRIVERINPUT_FAULT, STEER_STATUS, msg);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(1000u, (uint32)shaped(), msg);
    TEST_ASSERT_TRUE_MESSAGE(dem_failed[CVC_DTC_STEER_INPUT] >= 3u, msg);
}

/** @verifies SWR-CVC-037 -- read failure, below and above the range, disagreement, on either sensor */
void test_Steer_faults(void)
{
    uint8 kind;
    for (kind = 0u; kind < 4u; kind++) {
        steer_fault_case(kind, 0u);
        steer_fault_case(kind, 1u);
    }
}

/** @verifies SWR-CVC-037 -- the limits themselves are valid */
void test_Steer_limits_of_the_checks(void)
{
    raw_steer[0] = WHEEL_MIN;
    raw_steer[1] = (uint16)(WHEEL_MIN + WHEEL_DIFF);
    run(5u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
    raw_steer[0] = WHEEL_MAX;
    raw_steer[1] = (uint16)(WHEEL_MAX - WHEEL_DIFF);
    run(5u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
}

/** @verifies SWR-CVC-037 -- one wrong sample in ten never confirms */
void test_Steer_single_samples_do_not_add_up(void)
{
    uint8 i;
    for (i = 0u; i < 20u; i++) {
        steer_dead[0] = 1u;
        run(1u);
        steer_dead[0] = 0u;
        run(9u);
    }
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
}

/** @verifies SWR-CVC-037 -- a fault in every second sample is confirmed with the third bad one, after 50 ms */
void test_Steer_alternating_fault(void)
{
    uint8 i;
    for (i = 0u; i < 5u; i++) {
        TEST_ASSERT_TRUE(STEER_STATUS != DRIVERINPUT_FAULT);
        steer_dead[0] = (uint8)(1u - (i & 1u));
        run(1u);
    }
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_FAULT, STEER_STATUS);
    TEST_ASSERT_EQUAL_UINT8(1u, dem_failed[CVC_DTC_STEER_INPUT]);
}

/** @verifies SWR-CVC-037 -- a sensor that stands still while the wheel turns is found at the 5 deg limit */
void test_Steer_stuck_sensor(void)
{
    uint8 sensor;
    for (sensor = 0u; sensor < 2u; sensor++) {
        setUp();
        run(1u);
        raw_steer[sensor] = (uint16)(WHEEL_MID + WHEEL_DIFF);
        run(500u);
        TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
        raw_steer[sensor]++;
        run(2u);
        TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_FAULT, STEER_STATUS);
    }
}

/** @verifies SWR-CVC-037 -- a drift inside the 5 deg while the wheel is held is no fault, however long it lasts */
void test_Steer_small_drift_is_no_fault(void)
{
    wheel(10);
    run(50u);
    raw_steer[0] = (uint16)(raw_steer[0] + 250u);
    run(1000u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
    TEST_ASSERT_EQUAL_INT32(1083, request());
}

/** @verifies SWR-CVC-037 -- a wheel that is held, with noise, is not stuck */
void test_Steer_held_wheel_is_not_stuck(void)
{
    uint16 i;
    wheel(20);
    for (i = 0u; i < 1000u; i++) {
        raw_steer[i & 1u] = (uint16)(11192u + (i % 7u));
        run(1u);
        TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
    }
}

/* ---- Brake faults (TSR-055) ---- */

/** @verifies SWR-CVC-037 -- one lost sensor: the other one counts from the first sample on, DEGRADED after two */
void test_Brake_one_sensor_lost(void)
{
    uint8 sensor;
    uint8 kind;
    for (sensor = 0u; sensor < 2u; sensor++) {
        for (kind = 0u; kind < 3u; kind++) {
            setUp();
            brake(40u);
            run(3u);
            if (kind == 0u) {
                brake_dead[sensor] = 1u;
            } else {
                raw_brake[sensor] = (kind == 1u) ? (uint16)(PEDAL_MIN - 1u) : (uint16)(PEDAL_MAX + 1u);
            }
            run(1u);
            TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_UNCONFIRMED, BRAKE_STATUS);
            TEST_ASSERT_EQUAL_UINT32(40u, BRAKE_REQUEST);
            run(1u);
            TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_ONE_CHANNEL, BRAKE_STATUS);
            TEST_ASSERT_EQUAL_UINT8(1u, dem_failed[CVC_DTC_BRAKE_INPUT]);
            raw_brake[1u - sensor] = 9000u;
            run(1u);
            TEST_ASSERT_EQUAL_UINT32(80u, BRAKE_REQUEST);

            /* the lost sensor back does not clear it; losing both is the fault */
            brake_dead[sensor] = 0u;
            brake(20u);
            run(200u);
            TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_ONE_CHANNEL, BRAKE_STATUS);
            TEST_ASSERT_EQUAL_UINT32(20u, BRAKE_REQUEST);
            brake_dead[0] = 1u;
            brake_dead[1] = 1u;
            run(1u);
            TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_ONE_CHANNEL, BRAKE_STATUS);
            run(1u);
            TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_FAULT, BRAKE_STATUS);
        }
    }
}

/** @verifies SWR-CVC-037 -- two plausible values that differ: hold for one sample, then the higher one (D4) */
void test_Brake_disagreement_takes_the_higher(void)
{
    uint8 high;
    for (high = 0u; high < 2u; high++) {
        setUp();
        brake(10u);
        run(3u);
        raw_brake[high] = 7000u;
        run(1u);
        TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_UNCONFIRMED, BRAKE_STATUS);
        TEST_ASSERT_EQUAL_UINT32(10u, BRAKE_REQUEST);
        run(1u);
        TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_ONE_CHANNEL, BRAKE_STATUS);
        TEST_ASSERT_EQUAL_UINT32(60u, BRAKE_REQUEST);
    }
}

/** @verifies SWR-CVC-037 -- one wrong sample brakes nobody, a difference of 5 percent is allowed */
void test_Brake_one_wrong_sample(void)
{
    run(3u);
    raw_brake[1] = 9000u;
    run(1u);
    TEST_ASSERT_EQUAL_UINT32(0u, BRAKE_REQUEST);
    brake(0u);
    run(1u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, BRAKE_STATUS);
    raw_brake[1] = (uint16)(raw_brake[0] + PEDAL_DIFF);
    run(5u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, BRAKE_STATUS);
    TEST_ASSERT_EQUAL_UINT32(5u, BRAKE_REQUEST);
}

/** @verifies SWR-CVC-037 -- both sensors gone: the last value holds, the second sample is the fault, and it stays */
void test_Brake_both_sensors_lost(void)
{
    brake(30u);
    run(3u);
    brake_dead[0] = 1u;
    brake_dead[1] = 1u;
    run(1u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_UNCONFIRMED, BRAKE_STATUS);
    TEST_ASSERT_EQUAL_UINT32(30u, BRAKE_REQUEST);
    run(1u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_FAULT, BRAKE_STATUS);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, STEER_STATUS);
    brake_dead[0] = 0u;
    brake_dead[1] = 0u;
    run(200u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_FAULT, BRAKE_STATUS);
    TEST_ASSERT_TRUE(dem_failed[CVC_DTC_BRAKE_INPUT] >= 3u);
}

/** @verifies SWR-CVC-037 -- single cycles without any brake sensor never add up to the fault */
void test_Brake_single_dropouts_do_not_add_up(void)
{
    uint8 i;
    brake(30u);
    for (i = 0u; i < 20u; i++) {
        brake_dead[0] = 1u;
        brake_dead[1] = 1u;
        run(1u);
        brake_dead[0] = 0u;
        brake_dead[1] = 0u;
        run(3u);
    }
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, BRAKE_STATUS);
    TEST_ASSERT_EQUAL_UINT32(30u, BRAKE_REQUEST);
}

/** @verifies SWR-CVC-037 -- the limits of the brake check themselves are valid */
void test_Brake_limits_of_the_checks(void)
{
    raw_brake[0] = PEDAL_MIN;
    raw_brake[1] = (uint16)(PEDAL_MIN + PEDAL_DIFF);
    run(5u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, BRAKE_STATUS);
    raw_brake[0] = PEDAL_MAX;
    raw_brake[1] = (uint16)(PEDAL_MAX - PEDAL_DIFF);
    run(5u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, BRAKE_STATUS);
    raw_brake[1] = (uint16)(PEDAL_MAX - PEDAL_DIFF - 1u);
    run(2u);
    TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_ONE_CHANNEL, BRAKE_STATUS);
}

/** @verifies SWR-CVC-037, TSR-055 -- the faulty sensor never takes the healthy one out, however long the pedal rests */
void test_Brake_steady_pedal_keeps_the_healthy_sensor(void)
{
    uint8 bad;
    for (bad = 0u; bad < 2u; bad++) {
        setUp();
        brake(50u);
        run(50u);
        raw_brake[bad] = PEDAL_ZERO;
        run(1000u);
        TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_ONE_CHANNEL, BRAKE_STATUS);
        TEST_ASSERT_EQUAL_UINT32(50u, BRAKE_REQUEST);
    }
}

/** @verifies SWR-CVC-037, TSR-055 -- a sensor that stands still costs no brake, whichever of the two it is */
void test_Brake_stuck_sensor(void)
{
    uint8 stuck;
    for (stuck = 0u; stuck < 2u; stuck++) {
        setUp();
        run(1u);
        raw_brake[1u - stuck] = (uint16)(PEDAL_ZERO + 400u);
        run(1000u);
        TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_OK, BRAKE_STATUS);
        TEST_ASSERT_EQUAL_UINT32(4u, BRAKE_REQUEST);
        raw_brake[1u - stuck] = (uint16)(PEDAL_ZERO + 6000u);
        run(1000u);
        TEST_ASSERT_EQUAL_UINT32(DRIVERINPUT_ONE_CHANNEL, BRAKE_STATUS);
        TEST_ASSERT_EQUAL_UINT32(60u, BRAKE_REQUEST);
    }
}

/** @verifies SWR-CVC-037 -- one or both sensors gone in every second sample: confirmed after 50 ms, the brake stays */
void test_Brake_alternating_fault(void)
{
    uint8 both;
    uint8 i;
    for (both = 0u; both < 2u; both++) {
        setUp();
        brake(30u);
        run(3u);
        for (i = 0u; i < 5u; i++) {
            TEST_ASSERT_TRUE(BRAKE_STATUS < DRIVERINPUT_ONE_CHANNEL);
            brake_dead[0] = (uint8)(1u - (i & 1u));
            brake_dead[1] = (uint8)(brake_dead[0] & both);
            run(1u);
            TEST_ASSERT_EQUAL_UINT32(30u, BRAKE_REQUEST);
        }
        TEST_ASSERT_EQUAL_UINT32((both == 1u) ? DRIVERINPUT_FAULT : DRIVERINPUT_ONE_CHANNEL, BRAKE_STATUS);
    }
}

/* ---- Steering limits (TSR-056) ---- */

static sint32 settled(uint32 state, uint32 rpm)
{
    rte[CVC_SIG_VEHICLE_STATE] = state;
    rte[CVC_SIG_MOTOR_SPEED]   = rpm;
    run(1000u);
    return shaped();
}

/** @verifies SWR-CVC-038 -- 43 deg up to 1.0 m/s, 15 deg from 3.35 m/s on, linear between */
void test_Steer_limit_follows_the_speed(void)
{
    sint32 sign;
    for (sign = -1; sign <= 1; sign += 2) {
        wheel(45 * sign);
        TEST_ASSERT_EQUAL_INT32(4300 * sign, settled(CVC_STATE_RUN, 0u));
        TEST_ASSERT_EQUAL_INT32(4300 * sign, settled(CVC_STATE_RUN, 1191u));   /* 100 cm/s */
        TEST_ASSERT_EQUAL_INT32(3108 * sign, settled(CVC_STATE_RUN, 2381u));   /* 200 cm/s */
        TEST_ASSERT_EQUAL_INT32(1500 * sign, settled(CVC_STATE_RUN, 3989u));   /* 335 cm/s */
        TEST_ASSERT_EQUAL_INT32(1500 * sign, settled(CVC_STATE_RUN, 6000u));
        TEST_ASSERT_EQUAL_INT32(4300 * sign, settled(CVC_STATE_DEGRADED, 0u));
        TEST_ASSERT_EQUAL_INT32(1500 * sign, settled(CVC_STATE_LIMP, 0u));
    }
}

/** @verifies SWR-CVC-038 -- a speed that is not known counts as top speed */
void test_Steer_limit_without_speed(void)
{
    wheel(45);
    speed_quality = COM_SIGNAL_QUALITY_TIMED_OUT;
    TEST_ASSERT_EQUAL_INT32(1500, settled(CVC_STATE_RUN, 0u));
}

/* ---- Steering rate (TSR-057) ---- */

/** @verifies SWR-CVC-038 -- 30, 15 and 7.5 deg/s, away from the centre, across it and back to it */
void test_Steer_rate_in_every_state(void)
{
    static const uint32 state[3] = { CVC_STATE_RUN, CVC_STATE_DEGRADED, CVC_STATE_LIMP };
    static const sint32 per_100ms[3] = { 300, 150, 75 };
    uint8 i;
    for (i = 0u; i < 3u; i++) {
        setUp();
        rte[CVC_SIG_VEHICLE_STATE] = state[i];
        wheel(12);
        run(10u);
        TEST_ASSERT_EQUAL_INT32(per_100ms[i], shaped());
        run(1000u);
        TEST_ASSERT_EQUAL_INT32(1200, shaped());
        wheel(-12);
        run(10u);
        TEST_ASSERT_EQUAL_INT32(1200 - per_100ms[i], shaped());
        run(1000u);
        TEST_ASSERT_EQUAL_INT32(-1200, shaped());
        wheel(0);
        run(10u);
        TEST_ASSERT_EQUAL_INT32(per_100ms[i] - 1200, shaped());
    }
}

/** @verifies SWR-CVC-038 -- a tighter limit is reached at the rate, not in one step */
void test_Steer_tighter_limit_is_no_jump(void)
{
    wheel(40);
    TEST_ASSERT_EQUAL_INT32(4000, settled(CVC_STATE_RUN, 0u));
    rte[CVC_SIG_VEHICLE_STATE] = CVC_STATE_LIMP;
    run(10u);
    TEST_ASSERT_EQUAL_INT32(3925, shaped());
}

/* ---- Safe state (D3, FSR-029) ---- */

/** @verifies SWR-CVC-039 -- the driver is ignored; the angle holds while the vehicle moves and centres at standstill */
void test_Steer_holds_in_the_safe_state(void)
{
    static const uint32 state[2] = { CVC_STATE_SAFE_STOP, CVC_STATE_SHUTDOWN };
    uint8 i;
    for (i = 0u; i < 2u; i++) {
        setUp();
        wheel(20);
        TEST_ASSERT_EQUAL_INT32(2000, settled(CVC_STATE_RUN, 500u));
        wheel(-20);
        TEST_ASSERT_EQUAL_INT32(2000, settled(state[i], 500u));
        TEST_ASSERT_EQUAL_INT32(2000, settled(state[i], STANDSTILL_RPM));
        speed_quality = COM_SIGNAL_QUALITY_TIMED_OUT;
        TEST_ASSERT_EQUAL_INT32(2000, settled(state[i], 0u));
        speed_quality = COM_SIGNAL_QUALITY_FRESH;
        rte[CVC_SIG_MOTOR_SPEED] = STANDSTILL_RPM - 1u;
        run(10u);
        TEST_ASSERT_EQUAL_INT32(1700, shaped());
        run(200u);
        TEST_ASSERT_EQUAL_INT32(0, shaped());
    }
}

/** @verifies SWR-CVC-039 -- the wheel moves nothing before RUN */
void test_Steer_ignored_in_init(void)
{
    wheel(30);
    TEST_ASSERT_EQUAL_INT32(0, settled(CVC_STATE_INIT, 0u));
    TEST_ASSERT_EQUAL_INT32(3000, request());
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_Start_values_are_no_fault);
    RUN_TEST(test_No_configuration_is_a_fault);
    RUN_TEST(test_Not_fitted_reads_nothing);
    RUN_TEST(test_Not_initialised_writes_nothing);
    RUN_TEST(test_Steer_request_scale);
    RUN_TEST(test_Brake_request_scale);
    RUN_TEST(test_Steer_faults);
    RUN_TEST(test_Steer_limits_of_the_checks);
    RUN_TEST(test_Steer_single_samples_do_not_add_up);
    RUN_TEST(test_Steer_alternating_fault);
    RUN_TEST(test_Steer_stuck_sensor);
    RUN_TEST(test_Steer_small_drift_is_no_fault);
    RUN_TEST(test_Steer_held_wheel_is_not_stuck);
    RUN_TEST(test_Brake_one_sensor_lost);
    RUN_TEST(test_Brake_disagreement_takes_the_higher);
    RUN_TEST(test_Brake_one_wrong_sample);
    RUN_TEST(test_Brake_both_sensors_lost);
    RUN_TEST(test_Brake_single_dropouts_do_not_add_up);
    RUN_TEST(test_Brake_limits_of_the_checks);
    RUN_TEST(test_Brake_steady_pedal_keeps_the_healthy_sensor);
    RUN_TEST(test_Brake_stuck_sensor);
    RUN_TEST(test_Brake_alternating_fault);
    RUN_TEST(test_Steer_limit_follows_the_speed);
    RUN_TEST(test_Steer_limit_without_speed);
    RUN_TEST(test_Steer_rate_in_every_state);
    RUN_TEST(test_Steer_tighter_limit_is_no_jump);
    RUN_TEST(test_Steer_holds_in_the_safe_state);
    RUN_TEST(test_Steer_ignored_in_init);
    return UNITY_END();
}
