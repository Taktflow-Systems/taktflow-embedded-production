/**
 * @file    Swc_DriverInput.c
 * @brief   Steering wheel and service brake of the driver: plausibility and steering limits
 *
 * @safety_req SWR-CVC-036 to SWR-CVC-038
 * @traces_to  SSR-CVC-036 to SSR-CVC-038, TSR-053 to TSR-057
 *
 * @details  1. Reads two sensors for each input (TSR-053)
 *           2. Range, stuck and difference check, two samples in a row confirm a fault
 *           3. Steering: a fault holds the last valid angle (TSR-054)
 *              Brake: the higher plausible value counts (TSR-055)
 *           4. Steering: angle limit from speed and state, then rate limit (TSR-056, TSR-057)
 *
 *           Confirmed faults stay until a restart. All variables are static, no dynamic memory.
 *
 * @copyright Taktflow Systems 2026
 */
#include "Swc_DriverInput.h"
#include "Cvc_Cfg.h"
#include "IoHwAb.h"
#include "Rte.h"
#include "Com.h"
#include "Dem.h"

/* ---- Calibration of the sensors, 14 bit raw values ---- */

/** Steering: 150 counts per degree around the middle; valid is 45 deg and a margin of 100 counts */
#define STEER_RAW_MID           8192
#define STEER_RAW_PER_DEG       150
#define STEER_RAW_MIN           1342u
#define STEER_RAW_MAX           15042u
#define STEER_DIFF_MAX          750u    /* 5 deg */

/** Brake: 100 counts per percent from 1000 on; valid is 0 to 100 percent and a margin of 100 counts */
#define BRAKE_RAW_ZERO          1000u
#define BRAKE_RAW_PER_PCT       100u
#define BRAKE_RAW_MIN           900u
#define BRAKE_RAW_MAX           11100u
#define BRAKE_DIFF_MAX          500u    /* 5 percent */

/** Samples in a row that confirm a fault */
#define INPUT_FAULT_SAMPLES     2u

/** Stuck: not more than the noise band for 1 s while the other sensor moves by five bands (as SSR-CVC-004) */
#define INPUT_STUCK_BAND        10u
#define INPUT_STUCK_MOVE        50u
#define INPUT_STUCK_CYCLES      100u

/* ---- Limits of the steering command, 0.001 deg so that 7.5 deg/s has a whole step ---- */

#define STEER_LIMIT_SLOW        43000
#define STEER_LIMIT_FAST        15000
#define STEER_SLOW_CM_S         100u
#define STEER_FAST_CM_S         335u
#define STEER_STEP_RUN          300
#define STEER_STEP_DEGRADED     150
#define STEER_STEP_LIMP         75

/** Same as Swc_VehicleState: below this the vehicle stands */
#define STEER_STANDSTILL_RPM    30u

/** Gear 10 and a wheel of 0.08 m: 0.0838 cm/s per rpm, rounded up */
#define RPM_TO_CM_S(rpm)        (((rpm) * 84u) / 1000u)

/* ---- State ---- */

typedef struct {
    uint16 ref;
    uint16 otherRef;
    uint16 count;
    uint8  ready;
} Input_StuckType;

typedef struct {
    uint16 raw[2];
    uint8  good[2];
    uint8  agree;
} Input_SampleType;

typedef Std_ReturnType (*Input_ReadType)(uint8 SensorId, uint16* Angle);

static uint8           Input_Initialized;
static uint8           Input_Fitted;

static Input_StuckType Steer_Stuck[2];
static Input_StuckType Brake_Stuck[2];

static uint8           Steer_BadSamples;
static uint8           Steer_Status;
static sint32          Steer_Request;     /* 0.001 deg, last valid */
static sint32          Steer_Out;         /* 0.001 deg, after the limits */

static uint8           Brake_BadSamples;
static uint8           Brake_LostSamples;
static uint8           Brake_Status;
static uint8           Brake_Request;     /* percent, last valid */

/* ---- Plausibility ---- */

static uint16 Input_Diff(uint16 a, uint16 b)
{
    return (a >= b) ? (uint16)(a - b) : (uint16)(b - a);
}

/** TRUE once the sensor has stood still for INPUT_STUCK_CYCLES while the other one had moved */
static uint8 Input_IsStuck(Input_StuckType* s, uint16 own, uint16 other)
{
    if ((s->ready == FALSE) || (Input_Diff(own, s->ref) > INPUT_STUCK_BAND)) {
        s->ref      = own;
        s->otherRef = other;
        s->count    = 0u;
        s->ready    = TRUE;
        return FALSE;
    }
    if (Input_Diff(other, s->otherRef) <= INPUT_STUCK_MOVE) {
        s->count = 0u;
        return FALSE;
    }
    if (s->count < INPUT_STUCK_CYCLES) {
        s->count++;
    }
    return (uint8)((s->count >= INPUT_STUCK_CYCLES) ? TRUE : FALSE);
}

static void Input_Sample(Input_ReadType read, uint16 low, uint16 high, uint16 diffMax, Input_StuckType* stuck,
                         Input_SampleType* s)
{
    uint8 i;

    for (i = 0u; i < 2u; i++) {
        s->raw[i]  = 0u;
        s->good[i] = (uint8)((read(i, &s->raw[i]) == E_OK) ? TRUE : FALSE);
        if ((s->raw[i] < low) || (s->raw[i] > high)) {
            s->good[i] = FALSE;
        }
    }
    if ((s->good[0] == TRUE) && (s->good[1] == TRUE)) {
        uint8 stuck0 = Input_IsStuck(&stuck[0], s->raw[0], s->raw[1]);
        uint8 stuck1 = Input_IsStuck(&stuck[1], s->raw[1], s->raw[0]);

        s->good[0] = (uint8)((stuck0 == TRUE) ? FALSE : TRUE);
        s->good[1] = (uint8)((stuck1 == TRUE) ? FALSE : TRUE);
    }
    s->agree = (uint8)(((s->good[0] == TRUE) && (s->good[1] == TRUE) &&
                        (Input_Diff(s->raw[0], s->raw[1]) <= diffMax)) ? TRUE : FALSE);
}

/* ---- Steering ---- */

static void Steer_Read(void)
{
    Input_SampleType s;

    Input_Sample(IoHwAb_ReadDriverSteer, STEER_RAW_MIN, STEER_RAW_MAX, STEER_DIFF_MAX, Steer_Stuck, &s);

    if (Steer_Status == DRIVERINPUT_FAULT) {
        return;
    }
    if (s.agree == TRUE) {
        sint32 sum = ((sint32)s.raw[0] + (sint32)s.raw[1]) - (2 * STEER_RAW_MID);

        Steer_Request    = (sum * 1000) / (2 * STEER_RAW_PER_DEG);
        Steer_BadSamples = 0u;
        Steer_Status     = DRIVERINPUT_OK;
        return;
    }
    Steer_BadSamples++;
    Steer_Status = (Steer_BadSamples >= INPUT_FAULT_SAMPLES) ? DRIVERINPUT_FAULT : DRIVERINPUT_UNCONFIRMED;
}

/** TSR-056. A speed that is not known counts as top speed */
static sint32 Steer_Limit(uint32 state, uint32 speedCmS)
{
    if ((state == CVC_STATE_LIMP) || (speedCmS >= STEER_FAST_CM_S)) {
        return STEER_LIMIT_FAST;
    }
    if (speedCmS <= STEER_SLOW_CM_S) {
        return STEER_LIMIT_SLOW;
    }
    return STEER_LIMIT_SLOW - (((sint32)(speedCmS - STEER_SLOW_CM_S) * (STEER_LIMIT_SLOW - STEER_LIMIT_FAST)) /
                               (sint32)(STEER_FAST_CM_S - STEER_SLOW_CM_S));
}

static void Steer_Shape(void)
{
    uint32 state = CVC_STATE_INIT;
    uint32 rpm   = 0u;
    sint32 step  = STEER_STEP_RUN;
    sint32 target;
    uint8  speed_known;

    (void)Rte_Read(CVC_SIG_VEHICLE_STATE, &state);
    (void)Rte_Read(CVC_SIG_MOTOR_SPEED, &rpm);
    speed_known = (uint8)((Com_GetRxPduQuality(CVC_COM_RX_MOTOR_STATUS) == COM_SIGNAL_QUALITY_FRESH) ? TRUE : FALSE);

    if ((state == CVC_STATE_RUN) || (state == CVC_STATE_DEGRADED) || (state == CVC_STATE_LIMP)) {
        sint32 limit = Steer_Limit(state, (speed_known == TRUE) ? RPM_TO_CM_S(rpm) : STEER_FAST_CM_S);

        target = Steer_Request;
        target = (target > limit) ? limit : target;
        target = (target < -limit) ? -limit : target;
        step   = (state == CVC_STATE_DEGRADED) ? STEER_STEP_DEGRADED : step;
        step   = (state == CVC_STATE_LIMP) ? STEER_STEP_LIMP : step;
    } else if ((state == CVC_STATE_INIT) || ((speed_known == TRUE) && (rpm < STEER_STANDSTILL_RPM))) {
        target = 0;
    } else {
        /* Safe state while the vehicle moves: hold the angle, a vehicle in a turn must not go straight on (D3) */
        target = Steer_Out;
    }

    /* The rate holds towards the centre too: a jump leaves the servo behind and reads as a steering fault */
    if (target > (Steer_Out + step)) {
        Steer_Out += step;
    } else if (target < (Steer_Out - step)) {
        Steer_Out -= step;
    } else {
        Steer_Out = target;
    }
}

/* ---- Brake ---- */

static uint8 Brake_Percent(uint16 raw)
{
    uint16 pct = (raw > BRAKE_RAW_ZERO) ? (uint16)((raw - BRAKE_RAW_ZERO) / BRAKE_RAW_PER_PCT) : 0u;

    return (pct > 100u) ? 100u : (uint8)pct;
}

static void Brake_Read(void)
{
    Input_SampleType s;
    uint8 best = 0u;
    uint8 i;

    Input_Sample(IoHwAb_ReadDriverBrake, BRAKE_RAW_MIN, BRAKE_RAW_MAX, BRAKE_DIFF_MAX, Brake_Stuck, &s);

    if (Brake_Status == DRIVERINPUT_FAULT) {
        return;
    }
    if ((s.good[0] == FALSE) && (s.good[1] == FALSE)) {
        Brake_BadSamples++;
        if (Brake_BadSamples >= INPUT_FAULT_SAMPLES) {
            Brake_Status = DRIVERINPUT_FAULT;
        } else if (Brake_Status == DRIVERINPUT_OK) {
            Brake_Status = DRIVERINPUT_UNCONFIRMED;
        } else {
            /* keeps ONE_CHANNEL */
        }
        return;
    }
    Brake_BadSamples = 0u;

    if (Brake_Status != DRIVERINPUT_ONE_CHANNEL) {
        if (s.agree == TRUE) {
            Brake_LostSamples = 0u;
            Brake_Status      = DRIVERINPUT_OK;
        } else {
            Brake_LostSamples++;
            Brake_Status = (Brake_LostSamples >= INPUT_FAULT_SAMPLES) ? DRIVERINPUT_ONE_CHANNEL
                                                                     : DRIVERINPUT_UNCONFIRMED;
        }
    }
    /* Two good sensors that differ for one sample: hold, a single wrong sample must not brake */
    if ((Brake_Status == DRIVERINPUT_UNCONFIRMED) && (s.good[0] == TRUE) && (s.good[1] == TRUE)) {
        return;
    }

    /* Losing the brake is ASIL D, braking too much is ASIL A: the higher value counts (D4) */
    for (i = 0u; i < 2u; i++) {
        if ((s.good[i] == TRUE) && (Brake_Percent(s.raw[i]) > best)) {
            best = Brake_Percent(s.raw[i]);
        }
    }
    Brake_Request = best;
}

/* ---- API ---- */

void Swc_DriverInput_Init(const Swc_DriverInput_ConfigType* ConfigPtr)
{
    uint8 i;

    for (i = 0u; i < 2u; i++) {
        Steer_Stuck[i].ready = FALSE;
        Steer_Stuck[i].count = 0u;
        Brake_Stuck[i].ready = FALSE;
        Brake_Stuck[i].count = 0u;
    }
    Steer_BadSamples  = 0u;
    Steer_Request     = 0;
    Steer_Out         = 0;
    Brake_BadSamples  = 0u;
    Brake_LostSamples = 0u;
    Brake_Request     = 0u;
    Input_Fitted      = (ConfigPtr != NULL_PTR) ? ConfigPtr->fitted : TRUE;
    Steer_Status      = (ConfigPtr != NULL_PTR) ? DRIVERINPUT_OK : DRIVERINPUT_FAULT;
    Brake_Status      = Steer_Status;
    Input_Initialized = TRUE;
}

void Swc_DriverInput_MainFunction(void)
{
    if (Input_Initialized != TRUE) {
        return;
    }
    if (Input_Fitted == TRUE) {
        Steer_Read();
        Brake_Read();
    }
    Steer_Shape();

    /* Dem confirms after three reports, so a fault is reported for as long as it lasts */
    if (Steer_Status == DRIVERINPUT_FAULT) {
        Dem_ReportErrorStatus(CVC_DTC_STEER_INPUT, DEM_EVENT_STATUS_FAILED);
    }
    if (Brake_Status >= DRIVERINPUT_ONE_CHANNEL) {
        Dem_ReportErrorStatus(CVC_DTC_BRAKE_INPUT, DEM_EVENT_STATUS_FAILED);
    }

    (void)Rte_Write(CVC_SIG_DRIVER_INPUT_STEER_REQUEST, (uint32)(Steer_Request / 10));
    (void)Rte_Write(CVC_SIG_DRIVER_INPUT_BRAKE_REQUEST, (uint32)Brake_Request);
    (void)Rte_Write(CVC_SIG_DRIVER_INPUT_STEER_INPUT_STATUS, (uint32)Steer_Status);
    (void)Rte_Write(CVC_SIG_DRIVER_INPUT_BRAKE_INPUT_STATUS, (uint32)Brake_Status);
    (void)Rte_Write(CVC_SIG_DRIVER_STEER_SHAPED, (uint32)(Steer_Out / 10));
}
