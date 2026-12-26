/**
 * @file    Swc_Lidar.c
 * @brief   TFMini-S lidar obstacle detection — frame parse, zones, fault handling
 * @date    2026-02-23
 *
 * @safety_req SWR-FZC-013 to SWR-FZC-016
 * @traces_to  SSR-FZC-013 to SSR-FZC-016, TSR-030, TSR-031
 *
 * @details  Implements the lidar processing SWC for the FZC:
 *           1. Reads TFMini-S UART frames via UART MCAL driver
 *           2. Validates 9-byte frame: header (0x59 0x59), checksum
 *           3. Extracts distance (cm) and signal strength
 *           4. Plausibility: range (2-1200cm), signal (>=100), stuck detect
 *           5. Classifies into graduated response zones (median of 3, release hysteresis)
 *           6. Fault safe: 0cm on any fault, zone = FAULT once the fault is confirmed
 *           7. Reports DTCs and writes signals to RTE
 *
 *           All variables are static file-scope. No dynamic memory.
 *
 * @standard AUTOSAR SWC pattern, ISO 26262 Part 6
 * @copyright Taktflow Systems 2026
 */

#include "Swc_Lidar.h"
#include "Fzc_Cfg.h"

/* ==================================================================
 * BSW Includes
 * ================================================================== */

#include "Uart.h"
#include "Rte.h"
#include "Com.h"
#include "Dem.h"

/* ==================================================================
 * Constants
 * ================================================================== */

/** SSR-FZC-012: emergency < braking < warning, a wrong order does not compile */
typedef char Lidar_AssertThresholdOrder[((FZC_LIDAR_EMERGENCY_CM < FZC_LIDAR_BRAKE_CM) &&
                                         (FZC_LIDAR_BRAKE_CM < FZC_LIDAR_WARN_CM)) ? 1 : -1];

/** MainFunction period, converts the configured timeout into calls */
#define LIDAR_CYCLE_MS             10u

/** Readings of the median filter: one bad reading never brakes (SG-005) */
#define LIDAR_FILTER_LEN            3u

/** A zone is left only beyond its threshold plus this margin, about 6 sigma of the sensor noise */
#define LIDAR_HYSTERESIS_CM        10u

/** Consecutive readings beyond the margin before the reaction is reduced (500 ms) */
#define LIDAR_RELEASE_CYCLES       50u

/** Leaky fault score, +2 faulty, -1 good: 3 faults in a row or over 1/3 bad confirm (SG-005, SSR-FZC-014) */
#define LIDAR_FAULT_WEIGHT          2u
#define LIDAR_FAULT_CONFIRM         6u

/* Dem counts from -3 after healthy reports and confirms at +3 */
#define LIDAR_DTC_REPORTS           6u

/** SD-38: the closing speed is the way of the last 20 good readings, one per 10 ms: 200 ms */
#define LIDAR_CLOSING_LEN          20u
#define LIDAR_CLOSING_CM_S_PER_CM  (1000u / (LIDAR_CLOSING_LEN * LIDAR_CYCLE_MS))

/** SD-38: a larger step between two readings is another obstacle, faster than the vehicle can be */
#define LIDAR_CLOSING_JUMP_CM       8u

/** SD-38: the closing speed wins above 1.25 x motor speed + this, so that noise does not count */
#define LIDAR_CLOSING_MARGIN_CM_S  20u

/** Sensor status on 0x220: fault, and fault for degradeCycles (SSR-FZC-014 degradation request) */
#define LIDAR_STATUS_FAULT          1u
#define LIDAR_STATUS_DEGRADE        2u

/* ==================================================================
 * Module State (all static file-scope — ASIL C: no dynamic memory)
 * ================================================================== */

static uint8                          Lidar_Initialized;
static const Swc_Lidar_ConfigType*    Lidar_CfgPtr;

/* Parsed values */
static uint16  Lidar_Distance;
static uint16  Lidar_Signal;
static uint8   Lidar_Zone;
static uint8   Lidar_Fault;

/* Timeout monitoring */
static uint16  Lidar_TimeoutCounter;

/* Stuck detection */
static uint16  Lidar_PrevDistance;
static uint16  Lidar_StuckCounter;

/* Persistent fault: calls with a faulty or distrusted sensor, drained by good ones */
static uint16  Lidar_PersistentFaultCounter;
static uint8   Lidar_Degraded;

/* Checksum error flag — set by ParseFrame, consumed by MainFunction */
static uint8   Lidar_ChecksumError;

/* Zone confirmation: filter history, release window, fault confirmation */
static uint16  Lidar_History[LIDAR_FILTER_LEN];
static uint8   Lidar_HistoryNext;
static uint8   Lidar_HaveZone;
static uint8   Lidar_ReleaseCount;
static uint8   Lidar_ReleaseZone;
static uint8   Lidar_FaultScore;
static uint8   Lidar_Distrusted;

/* SD-18: motor speed, and the braking distance in force */
static uint16  Lidar_SpeedRpm;
static uint8   Lidar_SpeedKnown;
static uint8   Lidar_SpeedFailCount;
static uint16  Lidar_BrakeCm;

/* SD-38: ring of the filtered distances, the second speed source */
static uint16  Lidar_Ring[LIDAR_CLOSING_LEN];
static uint8   Lidar_RingNext;
static uint8   Lidar_RingCount;
static uint16  Lidar_ClosingCmS;

/* Frame buffer */
static uint8   Lidar_FrameBuf[FZC_LIDAR_FRAME_SIZE];

/* ==================================================================
 * Private Helper: Validate and Parse TFMini-S Frame
 * ================================================================== */

/**
 * @brief  Attempt to read and parse a TFMini-S frame from UART
 * @param  dist_out      Output: distance in cm
 * @param  strength_out  Output: signal strength
 * @return E_OK if valid frame parsed, E_NOT_OK otherwise
 */
static Std_ReturnType Lidar_ParseFrame(uint16* dist_out, uint16* strength_out)
{
    uint8 bytes_read;
    uint8 checksum;
    uint8 i;
    Std_ReturnType ret;

    if ((dist_out == NULL_PTR) || (strength_out == NULL_PTR)) {
        return E_NOT_OK;
    }

    /* Frame synchronization: TFMini-S sends 9-byte frames continuously.
     * The UART circular buffer has no frame alignment — we must scan for
     * the 0x59 0x59 header, then read the remaining 7 bytes.
     * Drain bytes until we find the header or run out of data. */
    {
        uint8 sync_byte;
        uint8 sync_count = 0u;
        uint8 max_scan = 32u;  /* Don't scan more than 32 bytes per call */

        /* Find first 0x59 */
        while (max_scan > 0u) {
            bytes_read = 0u;
            ret = Uart_ReadRxData(&sync_byte, 1u, &bytes_read);
            if ((ret != E_OK) || (bytes_read == 0u)) {
                return E_NOT_OK;
            }
            max_scan--;
            if (sync_byte == FZC_LIDAR_HEADER_BYTE) {
                sync_count++;
                if (sync_count >= 2u) {
                    break;  /* Found 0x59 0x59 */
                }
            } else {
                sync_count = 0u;
            }
        }

        if (sync_count < 2u) {
            return E_NOT_OK;  /* Header not found */
        }

        /* Header found — read remaining 7 bytes */
        Lidar_FrameBuf[0] = FZC_LIDAR_HEADER_BYTE;
        Lidar_FrameBuf[1] = FZC_LIDAR_HEADER_BYTE;
        bytes_read = 0u;
        ret = Uart_ReadRxData(&Lidar_FrameBuf[2], 7u, &bytes_read);
        if ((ret != E_OK) || (bytes_read < 7u)) {
            return E_NOT_OK;  /* Incomplete frame */
        }
    }

    /* Validate checksum: low byte of sum of bytes 0-7 */
    checksum = 0u;
    for (i = 0u; i < 8u; i++) {
        checksum = (uint8)(checksum + Lidar_FrameBuf[i]);
    }

    if (checksum != Lidar_FrameBuf[8]) {
        Lidar_ChecksumError = TRUE;
        Dem_ReportErrorStatus(FZC_DTC_LIDAR_CHECKSUM, DEM_EVENT_STATUS_FAILED);
        return E_NOT_OK;
    }

    /* Extract distance (little-endian, bytes 2-3) */
    *dist_out = (uint16)((uint16)Lidar_FrameBuf[2] |
                         ((uint16)Lidar_FrameBuf[3] << 8u));

    /* Extract signal strength (little-endian, bytes 4-5) */
    *strength_out = (uint16)((uint16)Lidar_FrameBuf[4] |
                             ((uint16)Lidar_FrameBuf[5] << 8u));

    return E_OK;
}

/* ==================================================================
 * Private Helpers: speed dependent braking distance (SD-18)
 * ================================================================== */

static uint32 Lidar_MotorCmS(uint16 rpm)
{
    return ((uint32)rpm * FZC_VEHICLE_CM_S_PER_10000_RPM) / 10000u;
}

/** d = max(50, 20 + v/4 + v*v/500) cm, at most 400, v in cm/s */
static uint16 Lidar_BrakeDistanceAt(uint32 v)
{
    uint32 d = 20u + (((v * (v + 125u)) + 250u) / 500u);

    if (d < Lidar_CfgPtr->brakeDistCm) {
        d = Lidar_CfgPtr->brakeDistCm;
    }
    return (d > FZC_LIDAR_BRAKE_MAX_CM) ? (uint16)FZC_LIDAR_BRAKE_MAX_CM : (uint16)d;
}

static uint16 Lidar_BrakeDistance(uint16 rpm)
{
    return Lidar_BrakeDistanceAt(Lidar_MotorCmS(rpm));
}

static void Lidar_ResetClosing(void)
{
    Lidar_RingNext   = 0u;
    Lidar_RingCount  = 0u;
    Lidar_ClosingCmS = 0u;
}

/** SD-38: one filtered distance per good reading; the speed counts once 200 ms lie between */
static void Lidar_UpdateClosing(uint16 distance)
{
    if (Lidar_RingCount > 0u) {
        uint16 last = Lidar_Ring[(Lidar_RingNext + LIDAR_CLOSING_LEN - 1u) % LIDAR_CLOSING_LEN];
        uint16 step = (distance > last) ? (uint16)(distance - last) : (uint16)(last - distance);

        if (step > LIDAR_CLOSING_JUMP_CM) {
            Lidar_ResetClosing();
        }
    }

    Lidar_ClosingCmS = 0u;
    if (Lidar_RingCount >= LIDAR_CLOSING_LEN) {
        uint16 oldest = Lidar_Ring[Lidar_RingNext];

        if (oldest > distance) {
            Lidar_ClosingCmS = (uint16)((oldest - distance) * LIDAR_CLOSING_CM_S_PER_CM);
        }
    } else {
        Lidar_RingCount++;
    }

    Lidar_Ring[Lidar_RingNext] = distance;
    Lidar_RingNext = (uint8)((Lidar_RingNext + 1u) % LIDAR_CLOSING_LEN);
}

static uint16 Lidar_WarnDistance(uint16 brakeCm)
{
    uint16 warn = (uint16)(brakeCm + FZC_LIDAR_WARN_LEAD_CM);

    return (warn > Lidar_CfgPtr->warnDistCm) ? warn : Lidar_CfgPtr->warnDistCm;
}

/** Com reports a lost Motor_Status after 300 ms; frames failing E2E get the same time here */
static void Lidar_UpdateSpeed(void)
{
    Com_SignalQualityType quality = Com_GetRxPduQuality(FZC_COM_RX_MOTOR_STATUS);

    if (quality == COM_SIGNAL_QUALITY_FRESH) {
        uint32 rpm = 0u;

        (void)Rte_Read(FZC_SIG_MOTOR_STATUS_MOTOR_SPEED_RPM, &rpm);
        Lidar_SpeedRpm       = (uint16)rpm;
        Lidar_SpeedKnown     = TRUE;
        Lidar_SpeedFailCount = 0u;
    } else if (quality == COM_SIGNAL_QUALITY_TIMED_OUT) {
        Lidar_SpeedKnown = FALSE;
    } else if (Lidar_SpeedFailCount < FZC_LIDAR_SPEED_LOST_CYCLES) {
        Lidar_SpeedFailCount++;
    } else {
        Lidar_SpeedKnown = FALSE;
    }
    if (Lidar_SpeedFailCount >= FZC_LIDAR_SPEED_LOST_CYCLES) {
        Lidar_SpeedKnown = FALSE;
    }
}

/** A stop that has begun keeps its distance until the vehicle stands: a shrinking one would release the brake */
static void Lidar_UpdateThreshold(void)
{
    uint16 distance = (uint16)FZC_LIDAR_BRAKE_MAX_CM;
    uint8  standing = FALSE;

    if (Lidar_SpeedKnown == TRUE) {
        uint32 motor = Lidar_MotorCmS(Lidar_SpeedRpm);

        distance = Lidar_BrakeDistance(Lidar_SpeedRpm);
        standing = (Lidar_SpeedRpm < FZC_VEHICLE_STANDSTILL_RPM) ? TRUE : FALSE;

        /* SD-38: the motor speed may read low and no unit checks it. No fault: a moving obstacle looks the same */
        if (Lidar_ClosingCmS > (((motor * 5u) / 4u) + LIDAR_CLOSING_MARGIN_CM_S)) {
            distance = Lidar_BrakeDistanceAt(Lidar_ClosingCmS);
            standing = FALSE;
        }
    }
    if ((Lidar_Zone >= FZC_LIDAR_ZONE_BRAKING) && (standing == FALSE) && (Lidar_BrakeCm > distance)) {
        distance = Lidar_BrakeCm;
    }
    Lidar_BrakeCm = distance;
}

/* ==================================================================
 * Private Helper: Classify Distance into Zone
 * ================================================================== */

static uint8 Lidar_ClassifyZone(uint16 distance)
{
    if (Lidar_CfgPtr == NULL_PTR) {
        return FZC_LIDAR_ZONE_FAULT;
    }

    if (distance <= Lidar_CfgPtr->emergencyDistCm) {
        return FZC_LIDAR_ZONE_EMERGENCY;
    }

    if (distance <= Lidar_BrakeCm) {
        return FZC_LIDAR_ZONE_BRAKING;
    }

    if (distance <= Lidar_WarnDistance(Lidar_BrakeCm)) {
        return FZC_LIDAR_ZONE_WARNING;
    }

    return FZC_LIDAR_ZONE_CLEAR;
}

/* ==================================================================
 * Private Helpers: Zone confirmation (SSR-FZC-012, SG-005, SG-007)
 * ================================================================== */

static void Lidar_FillHistory(uint16 distance)
{
    uint8 i;

    for (i = 0u; i < LIDAR_FILTER_LEN; i++) {
        Lidar_History[i] = distance;
    }
    Lidar_HistoryNext = 0u;
}

static uint16 Lidar_Median(void)
{
    uint16 a = Lidar_History[0];
    uint16 b = Lidar_History[1];
    uint16 c = Lidar_History[2];
    uint16 low  = (a < b) ? a : b;
    uint16 high = (a < b) ? b : a;

    if (c < low) {
        return low;
    }
    return (c > high) ? high : c;
}

/** Zones are ordered by severity: clear 0 to emergency 3 */
static void Lidar_UpdateZone(uint16 distance)
{
    uint16 median;
    uint8  seen;
    uint8  held;

    if (Lidar_HaveZone == FALSE) {
        /* First reading after start: the vehicle stands, take it as it is */
        Lidar_FillHistory(distance);
        Lidar_UpdateClosing(distance);
        Lidar_UpdateThreshold();
        Lidar_Zone     = Lidar_ClassifyZone(distance);
        Lidar_HaveZone = TRUE;
        return;
    }

    if (Lidar_Zone == FZC_LIDAR_ZONE_FAULT) {
        /* Fail closed: after a fault the full reaction holds until the release window has passed */
        Lidar_FillHistory(distance);
        Lidar_Zone = FZC_LIDAR_ZONE_EMERGENCY;
    }

    Lidar_History[Lidar_HistoryNext] = distance;
    Lidar_HistoryNext = (uint8)((Lidar_HistoryNext + 1u) % LIDAR_FILTER_LEN);
    median = Lidar_Median();
    Lidar_UpdateClosing(median);
    Lidar_UpdateThreshold();

    seen = Lidar_ClassifyZone(median);
    held = Lidar_ClassifyZone((median > LIDAR_HYSTERESIS_CM) ? (uint16)(median - LIDAR_HYSTERESIS_CM) : 0u);

    if (seen > Lidar_Zone) {
        Lidar_Zone         = seen;
        Lidar_ReleaseCount = 0u;
    } else if (held < Lidar_Zone) {
        if ((Lidar_ReleaseCount == 0u) || (held > Lidar_ReleaseZone)) {
            Lidar_ReleaseZone = held;
        }
        Lidar_ReleaseCount++;
        if (Lidar_ReleaseCount >= LIDAR_RELEASE_CYCLES) {
            Lidar_Zone         = Lidar_ReleaseZone;
            Lidar_ReleaseCount = 0u;
        }
    } else {
        Lidar_ReleaseCount = 0u;
    }
}

/* The fault is debounced or confirmed here and may end at once: report until Dem confirms */
static void Lidar_ReportFault(uint8 event)
{
    uint8 r;

    for (r = 0u; r < LIDAR_DTC_REPORTS; r++) {
        Dem_ReportErrorStatus(event, DEM_EVENT_STATUS_FAILED);
    }
}

/* ==================================================================
 * API: Swc_Lidar_Init
 * ================================================================== */

void Swc_Lidar_Init(const Swc_Lidar_ConfigType* ConfigPtr)
{
    if (ConfigPtr == NULL_PTR) {
        Lidar_Initialized = FALSE;
        Lidar_CfgPtr      = NULL_PTR;
        return;
    }

    Lidar_CfgPtr               = ConfigPtr;
    Lidar_Distance             = 0u;
    Lidar_Signal               = 0u;
    Lidar_Zone                 = FZC_LIDAR_ZONE_CLEAR;
    Lidar_Fault                = 0u;
    Lidar_TimeoutCounter       = 0u;
    Lidar_PrevDistance          = 0u;
    Lidar_StuckCounter         = 0u;
    Lidar_PersistentFaultCounter = 0u;
    Lidar_ChecksumError          = FALSE;
    Lidar_HaveZone               = FALSE;
    Lidar_ReleaseCount           = 0u;
    Lidar_ReleaseZone            = FZC_LIDAR_ZONE_CLEAR;
    Lidar_FaultScore             = 0u;
    Lidar_Distrusted             = FALSE;
    Lidar_Degraded               = FALSE;
    Lidar_SpeedRpm               = 0u;
    Lidar_SpeedKnown             = FALSE;
    Lidar_SpeedFailCount         = 0u;
    Lidar_BrakeCm                = ConfigPtr->brakeDistCm;
    Lidar_FillHistory(0u);
    Lidar_ResetClosing();

    Lidar_Initialized          = TRUE;
}

/* ==================================================================
 * API: Swc_Lidar_MainFunction (10ms cyclic)
 * ================================================================== */

void Swc_Lidar_MainFunction(void)
{
    uint16 raw_dist;
    uint16 raw_signal;
    Std_ReturnType parse_result;
    uint8  new_fault;
    uint8  frame_received;

    if (Lidar_Initialized != TRUE) {
        return;
    }

    if (Lidar_CfgPtr == NULL_PTR) {
        return;
    }

    new_fault      = 0u;
    frame_received = FALSE;
    Lidar_ChecksumError = FALSE;
    Lidar_UpdateSpeed();

    /* ----------------------------------------------------------
     * Step 1: Attempt to parse a UART frame
     * ---------------------------------------------------------- */
    raw_dist   = 0u;
    raw_signal = 0u;
    parse_result = Lidar_ParseFrame(&raw_dist, &raw_signal);

    if (parse_result == E_OK) {
        frame_received = TRUE;
        Lidar_TimeoutCounter = 0u;
    } else {
        /* No valid frame — increment timeout */
        Lidar_TimeoutCounter++;

        /* Checksum error is an immediate fault (corrupt data received) */
        if (Lidar_ChecksumError == TRUE) {
            new_fault = 1u;
        }
    }

    /* ----------------------------------------------------------
     * Step 2: Timeout check
     * ---------------------------------------------------------- */
    if (Lidar_TimeoutCounter >= (Lidar_CfgPtr->timeoutMs / LIDAR_CYCLE_MS)) {
        new_fault = 1u;
        Lidar_ReportFault(FZC_DTC_LIDAR_TIMEOUT);
        Lidar_TimeoutCounter = Lidar_CfgPtr->timeoutMs / LIDAR_CYCLE_MS; /* Clamp */
    }

    /* ----------------------------------------------------------
     * Step 3: Plausibility checks (only on valid frame)
     * ---------------------------------------------------------- */
    if ((frame_received == TRUE) && (new_fault == 0u)) {
        /* Range check */
        if ((raw_dist < Lidar_CfgPtr->rangeMinCm) ||
            (raw_dist > Lidar_CfgPtr->rangeMaxCm)) {
            new_fault = 1u;
        }

        /* Signal strength check */
        if (raw_signal < Lidar_CfgPtr->signalMin) {
            new_fault = 1u;
            Dem_ReportErrorStatus(FZC_DTC_LIDAR_SIGNAL_LOW, DEM_EVENT_STATUS_FAILED);
        }

        /* Stuck detection: first cycle establishes baseline, so the
         * counter reaches (stuckCycles - 1) after stuckCycles total
         * identical readings.  Trigger at (stuckCycles - 1). */
        if (new_fault == 0u) {
            if (raw_dist == Lidar_PrevDistance) {
                Lidar_StuckCounter++;
                if (Lidar_StuckCounter >= (Lidar_CfgPtr->stuckCycles - 1u)) {
                    new_fault = 1u;
                    Lidar_ReportFault(FZC_DTC_LIDAR_STUCK);
                }
            } else {
                Lidar_StuckCounter = 0u;
            }
            Lidar_PrevDistance = raw_dist;
        }
    }

    /* ----------------------------------------------------------
     * Step 4: Update outputs based on fault status
     * ---------------------------------------------------------- */
    Lidar_Fault = new_fault;

    if (new_fault != 0u) {
        /* Fault safe default: 0cm; the zone follows once the fault is confirmed */
        Lidar_Distance = 0u;
        Lidar_Signal   = 0u;
        Lidar_ResetClosing();

        Lidar_FaultScore = (Lidar_FaultScore < (LIDAR_FAULT_CONFIRM - LIDAR_FAULT_WEIGHT))
                               ? (uint8)(Lidar_FaultScore + LIDAR_FAULT_WEIGHT) : LIDAR_FAULT_CONFIRM;
        if (Lidar_FaultScore >= LIDAR_FAULT_CONFIRM) {
            Lidar_Distrusted = TRUE;
        }
        /* Distrusted until the score has drained: every further fault brakes and restarts the release */
        if (Lidar_Distrusted == TRUE) {
            Lidar_Zone         = FZC_LIDAR_ZONE_FAULT;
            Lidar_HaveZone     = TRUE;
            Lidar_ReleaseCount = 0u;
            /* A single bad frame is tolerated; the confirmed ones are trouble codes (timeout and stuck above) */
            if (Lidar_ChecksumError == TRUE) {
                Lidar_ReportFault(FZC_DTC_LIDAR_CHECKSUM);
            } else if ((frame_received == TRUE) && (raw_signal < Lidar_CfgPtr->signalMin)) {
                Lidar_ReportFault(FZC_DTC_LIDAR_SIGNAL_LOW);
            } else {
                /* No code of its own here */
            }
        }
    } else if (frame_received == TRUE) {
        /* Valid frame, no fault */
        Lidar_Distance = raw_dist;
        Lidar_Signal   = raw_signal;
        if (Lidar_FaultScore > 0u) {
            Lidar_FaultScore--;
        }
        if (Lidar_FaultScore == 0u) {
            Lidar_Distrusted = FALSE;
        }
        Lidar_UpdateZone(raw_dist);

        /* Clear DTCs; while the sensor is distrusted its fault is not healed */
        if (Lidar_Distrusted == FALSE) {
            Dem_ReportErrorStatus(FZC_DTC_LIDAR_TIMEOUT, DEM_EVENT_STATUS_PASSED);
            Dem_ReportErrorStatus(FZC_DTC_LIDAR_CHECKSUM, DEM_EVENT_STATUS_PASSED);
            Dem_ReportErrorStatus(FZC_DTC_LIDAR_STUCK, DEM_EVENT_STATUS_PASSED);
            Dem_ReportErrorStatus(FZC_DTC_LIDAR_SIGNAL_LOW, DEM_EVENT_STATUS_PASSED);
        }
    } else {
        /* No frame, no fault (yet) — keep previous values, and the 200 ms of the closing speed (SD-38) */
        if (Lidar_RingCount > 0u) {
            Lidar_UpdateClosing(Lidar_Ring[(Lidar_RingNext + LIDAR_CLOSING_LEN - 1u) % LIDAR_CLOSING_LEN]);
        }
    }

    /* Track persistent faults for degradation; a call without a frame or fault is no evidence */
    if ((new_fault != 0u) || ((frame_received == TRUE) && (Lidar_Distrusted == TRUE))) {
        if (Lidar_PersistentFaultCounter < Lidar_CfgPtr->degradeCycles) {
            Lidar_PersistentFaultCounter++;
        }
        if (Lidar_PersistentFaultCounter >= Lidar_CfgPtr->degradeCycles) {
            Lidar_Degraded = TRUE;
        }
    } else if (frame_received == TRUE) {
        if (Lidar_PersistentFaultCounter > 0u) {
            Lidar_PersistentFaultCounter--;
        }
        if (Lidar_PersistentFaultCounter == 0u) {
            Lidar_Degraded = FALSE;
        }
    } else {
        /* No evidence */
    }

    /* The degradation request holds until the counter has drained (2 s of good frames) */
    if (Lidar_Degraded == TRUE) {
        Lidar_Fault = LIDAR_STATUS_DEGRADE;
    } else {
        Lidar_Fault = (new_fault != 0u) ? LIDAR_STATUS_FAULT : 0u;
    }

    /* ----------------------------------------------------------
     * Step 5: Write signals to RTE
     * ---------------------------------------------------------- */
    (void)Rte_Write(FZC_SIG_LIDAR_DIST, (uint32)Lidar_Distance);
    (void)Rte_Write(FZC_SIG_LIDAR_SIGNAL, (uint32)Lidar_Signal);
    (void)Rte_Write(FZC_SIG_LIDAR_ZONE, (uint32)Lidar_Zone);
    (void)Rte_Write(FZC_SIG_LIDAR_FAULT, (uint32)Lidar_Fault);
}

/* ==================================================================
 * API: Swc_Lidar_GetDistance
 * ================================================================== */

Std_ReturnType Swc_Lidar_GetDistance(uint16* dist)
{
    if (Lidar_Initialized != TRUE) {
        return E_NOT_OK;
    }

    if (dist == NULL_PTR) {
        return E_NOT_OK;
    }

    *dist = Lidar_Distance;
    return E_OK;
}
