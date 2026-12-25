/**
 * @file    Swc_Brake.c
 * @brief   Brake servo control — PWM output, feedback, auto-brake, motor cutoff
 * @date    2026-02-23
 *
 * @safety_req SWR-FZC-009 to SWR-FZC-012
 * @traces_to  SSR-FZC-009 to SSR-FZC-012
 *
 * @details  Implements the brake servo control SWC for the FZC:
 *           1. Reads brake command from RTE (0-100 %)
 *           2. Reads E-stop flag — immediate 100 % brake if active
 *           2b. Lidar zone: 50 % or 100 % brake, the higher force wins (SSR-FZC-012)
 *           3. Monitors command timeout (100 ms default) — auto-brake + latch
 *           4. Drives brake servo PWM (channel 2, TIM2_CH2)
 *           5. Feedback verification: commanded vs actual, debounce 3 cycles
 *           6. On brake fault: force 100 % brake, start motor cutoff sequence
 *           7. Motor cutoff: Com_SendSignal repeated 10 times at 10 ms interval
 *           8. Writes RTE signals: position, fault, motor cutoff, PWM disable
 *           9. Reports DTCs via Dem on fault transitions
 *
 *           All variables are static file-scope.  No dynamic memory.
 *
 * @standard AUTOSAR SWC pattern, ISO 26262 Part 6
 * @copyright Taktflow Systems 2026
 */

#include "Swc_Brake.h"
#include "Fzc_Cfg.h"

/* ==================================================================
 * BSW Includes
 * ================================================================== */

#include "IoHwAb.h"
#include "Rte.h"
#include "Com.h"
#include "Dem.h"

/* SIL diagnostic logging — compile with -DSIL_DIAG to enable */
#ifdef SIL_DIAG
#include <stdio.h>
#define BRAKE_DIAG(fmt, ...) (void)fprintf(stderr, "[BRAKE] " fmt "\n", ##__VA_ARGS__)
#else
#define BRAKE_DIAG(fmt, ...) ((void)0)
#endif

/* ==================================================================
 * Constants
 * ================================================================== */

/** Brake servo PWM channel (TIM2_CH2) */
#define BRAKE_PWM_CHANNEL          2u

/** SWR-FZC-011: 100 ms without a valid command; Com reports the loss 30 ms after the last frame */
#define BRAKE_TIMEOUT_CYCLES       10u
#define BRAKE_COM_DEADLINE_CYCLES   3u

/** Consecutive valid commands with sequential alive counters that end a timeout */
#define BRAKE_RECOVERY_CMDS         5u

/** Maximum brake command value */
#define BRAKE_CMD_MAX              100u

/** SSR-FZC-012: brake force of the lidar zones */
#define BRAKE_LIDAR_PARTIAL_PCT     50u

/** Lidar stop: slowest healthy servo, 50 ms behind the command, half the nominal 2 % per cycle */
#define BRAKE_TRAVEL_LAG_CYCLES      5u
#define BRAKE_TRAVEL_STEP_PCT        1u

/** Obstacle gone and the command still moving: lag, full travel and margin, then the plain check again */
#define BRAKE_RELEASE_CYCLES       120u

/* ==================================================================
 * Module State (all static file-scope — ASIL D: no dynamic memory)
 * ================================================================== */

static uint8                          Brake_Initialized;
static const Swc_Brake_ConfigType*    Brake_CfgPtr;

/** Current brake position 0-100 percent */
static uint8   Brake_Position;

/** Current brake fault code */
static uint8   Brake_Fault;

/** Cycles since Com last reported a valid brake command */
static uint16  Brake_CmdTimeoutCounter;

/** Fault latch flag (TRUE = brake locked at 100%) */
static uint8   Brake_FaultLatched;

/** Fault-free cycle counter for latch clearing */
static uint8   Brake_LatchCounter;

/** Feedback deviation debounce counter */
static uint8   Brake_FaultDebounceCounter;

/** Auto-brake active flag */
static uint8   Brake_AutoBrakeActive;

/** Motor cutoff message repetition counter */
static uint8   Brake_CutoffCounter;

/** Motor cutoff sending flag (TRUE while sending sequence) */
static uint8   Brake_CutoffSending;

/** First valid brake command received (timeout armed only after TRUE) */
static uint8   Brake_FirstCmdReceived;

/** Last valid brake command, held while no new one is received */
static uint32  Brake_PrevBrakeCmd;

/** Command timeout active: ends only after BRAKE_RECOVERY_CMDS valid commands */
static uint8   Brake_CmdTimedOut;
static uint8   Brake_RecoveryCount;
static uint32  Brake_CmdAlive;

/** Lidar stop in progress: from the first request until the brake is released again */
static uint8   Brake_LidarEpisode;
static uint8   Brake_ReleaseCycles;
static uint8   Brake_LastApplied;

/** Positions a healthy servo can have, from the commands of the last BRAKE_TRAVEL_LAG_CYCLES + 1 cycles */
static uint8   Brake_CmdHistory[BRAKE_TRAVEL_LAG_CYCLES + 1u];
static uint8   Brake_CmdHistoryNext;
static uint8   Brake_ExpectLow;
static uint8   Brake_ExpectHigh;
static uint8   Brake_PrevPosition;

#ifdef SIL_DIAG
/** Diagnostic tick counter for periodic status dumps */
static uint16  Brake_DiagTick;
#endif

/** Previous clamped brake command for oscillation detection */
static uint8   Brake_OscPrevCmd;

/** Oscillation detection counter (consecutive large-delta cycles) */
static uint8   Brake_OscillationCounter;

/* ==================================================================
 * Private Helpers: lidar request and servo travel
 * ================================================================== */

static uint8 Brake_LidarRequest(void)
{
    uint32 zone = FZC_LIDAR_ZONE_CLEAR;

    (void)Rte_Read(FZC_SIG_LIDAR_ZONE, &zone);

    if ((zone == FZC_LIDAR_ZONE_EMERGENCY) || (zone == FZC_LIDAR_ZONE_FAULT)) {
        return BRAKE_CMD_MAX;
    }
    return (zone == FZC_LIDAR_ZONE_BRAKING) ? BRAKE_LIDAR_PARTIAL_PCT : 0u;
}

/** Start of a lidar stop: the servo is where it is and has followed the previous command */
static void Brake_EpisodeStart(uint8 previousCmd)
{
    uint8 i;

    for (i = 0u; i <= BRAKE_TRAVEL_LAG_CYCLES; i++) {
        Brake_CmdHistory[i] = previousCmd;
    }
    Brake_CmdHistoryNext = 0u;
    Brake_ExpectLow      = Brake_Position;
    Brake_ExpectHigh     = Brake_Position;
    Brake_PrevPosition   = Brake_Position;
    Brake_LidarEpisode   = TRUE;
}

/** A healthy servo moves at least one step towards a command it can have seen; no new command extends that */
static void Brake_EpisodeAdvance(uint8 cmd)
{
    uint8 low  = cmd;
    uint8 high = cmd;
    uint8 from;
    uint8 i;

    Brake_CmdHistory[Brake_CmdHistoryNext] = cmd;
    Brake_CmdHistoryNext = (uint8)((Brake_CmdHistoryNext + 1u) % (BRAKE_TRAVEL_LAG_CYCLES + 1u));
    for (i = 0u; i <= BRAKE_TRAVEL_LAG_CYCLES; i++) {
        low  = (Brake_CmdHistory[i] < low)  ? Brake_CmdHistory[i] : low;
        high = (Brake_CmdHistory[i] > high) ? Brake_CmdHistory[i] : high;
    }

    /* From the measured position if it is ahead: a servo that sticks in mid travel is seen at once */
    from = (Brake_PrevPosition > Brake_ExpectLow) ? Brake_PrevPosition : Brake_ExpectLow;
    from = (uint8)(from + BRAKE_TRAVEL_STEP_PCT);
    Brake_ExpectLow = (from < low) ? from : low;

    from = (Brake_PrevPosition < Brake_ExpectHigh) ? Brake_PrevPosition : Brake_ExpectHigh;
    from = (from > BRAKE_TRAVEL_STEP_PCT) ? (uint8)(from - BRAKE_TRAVEL_STEP_PCT) : 0u;
    Brake_ExpectHigh = (from > high) ? from : high;
}

/** Feedback deviation: against the command, or during a lidar stop against what a healthy servo can do */
static uint8 Brake_Deviation(uint8 cmd)
{
    uint8 low  = (Brake_LidarEpisode == TRUE) ? Brake_ExpectLow : cmd;
    uint8 high = (Brake_LidarEpisode == TRUE) ? Brake_ExpectHigh : cmd;

    if (Brake_Position < low) {
        return (uint8)(low - Brake_Position);
    }
    return (Brake_Position > high) ? (uint8)(Brake_Position - high) : 0u;
}

/* ==================================================================
 * API: Swc_Brake_Init
 * ================================================================== */

void Swc_Brake_Init(const Swc_Brake_ConfigType* ConfigPtr)
{
    if (ConfigPtr == NULL_PTR) {
        Brake_Initialized = FALSE;
        Brake_CfgPtr      = NULL_PTR;
        return;
    }

    Brake_CfgPtr              = ConfigPtr;

    Brake_Position            = 0u;
    Brake_Fault               = FZC_BRAKE_NO_FAULT;
    Brake_CmdTimeoutCounter   = 0u;
    Brake_FaultLatched        = FALSE;
    Brake_LatchCounter        = 0u;
    Brake_FaultDebounceCounter = 0u;
    Brake_AutoBrakeActive     = FALSE;
    Brake_CutoffCounter       = 0u;
    Brake_CutoffSending       = FALSE;
    Brake_FirstCmdReceived    = FALSE;
    Brake_PrevBrakeCmd        = 0u;
    Brake_CmdTimedOut         = FALSE;
    Brake_RecoveryCount       = 0u;
    Brake_CmdAlive            = 0u;
    Brake_OscPrevCmd          = 0u;
    Brake_OscillationCounter  = 0u;
    Brake_LidarEpisode        = FALSE;
    Brake_ReleaseCycles       = 0u;
    Brake_LastApplied         = 0u;
    Brake_CmdHistoryNext      = 0u;
    Brake_ExpectLow           = 0u;
    Brake_ExpectHigh          = 0u;
    Brake_PrevPosition        = 0u;
#ifdef SIL_DIAG
    Brake_DiagTick            = 0u;
#endif

    Brake_Initialized         = TRUE;
}

/* ==================================================================
 * API: Swc_Brake_MainFunction (10ms cyclic)
 * ================================================================== */

void Swc_Brake_MainFunction(void)
{
    uint32 brake_cmd_raw;
    uint32 estop_active;
    uint32 can_loss;
    uint8  brake_cmd;
    uint8  lidar_cmd;
    uint8  new_fault;
    uint8  deviation;
    uint8  cmd_valid;
    uint8  timeout_began;

    /* ----------------------------------------------------------
     * Guard: not initialized -> safe no-op
     * ---------------------------------------------------------- */
    if (Brake_Initialized != TRUE) {
        return;
    }

    if (Brake_CfgPtr == NULL_PTR) {
        return;
    }

    new_fault     = FZC_BRAKE_NO_FAULT;
    brake_cmd_raw = 0u;
    estop_active  = 0u;
    can_loss      = 0u;

    /* ----------------------------------------------------------
     * Step 1: Read brake command. SWR-FZC-011: freshness is Com's reception
     * status, because Rte_Read succeeds with the last value after a loss.
     * ---------------------------------------------------------- */
    cmd_valid     = FALSE;
    timeout_began = FALSE;
    (void)Rte_Read(FZC_SIG_BRAKE_CMD, &brake_cmd_raw);

    if (Com_GetRxPduQuality(FZC_COM_RX_BRAKE_COMMAND) == COM_SIGNAL_QUALITY_FRESH) {
        uint32 alive = 0u;
        uint32 step;

        (void)Rte_Read(FZC_SIG_BRAKE_COMMAND_E_2_E_ALIVE_COUNTER, &alive);
        step           = (alive - Brake_CmdAlive) & 0x0Fu;
        Brake_CmdAlive = alive;

        cmd_valid               = TRUE;
        Brake_FirstCmdReceived  = TRUE;
        Brake_PrevBrakeCmd      = brake_cmd_raw;
        Brake_CmdTimeoutCounter = 0u;

        if ((Brake_CmdTimedOut == TRUE) && (step != 0u)) {
            Brake_RecoveryCount = ((step == 1u) || (Brake_RecoveryCount == 0u))
                                      ? (uint8)(Brake_RecoveryCount + 1u) : 1u;
            if (Brake_RecoveryCount >= BRAKE_RECOVERY_CMDS) {
                Brake_CmdTimedOut   = FALSE;
                Brake_RecoveryCount = 0u;
            }
        }
    } else {
        /* TSR-024: three failed E2E checks ask for full brake now */
        if ((Brake_FirstCmdReceived == TRUE) &&
            (Com_GetRxPduQuality(FZC_COM_RX_BRAKE_COMMAND) == COM_SIGNAL_QUALITY_E2E_FAIL)) {
            Brake_CmdTimeoutCounter = BRAKE_TIMEOUT_CYCLES;
        }
        /* Com clears the slot on loss: hold the last command; a higher internal request applies */
        if (brake_cmd_raw < Brake_PrevBrakeCmd) {
            brake_cmd_raw = Brake_PrevBrakeCmd;
        }
        Brake_RecoveryCount = 0u;
        if ((Brake_FirstCmdReceived == TRUE) && (Brake_CmdTimeoutCounter < 0xFFFFu)) {
            Brake_CmdTimeoutCounter++;
        }
        if ((Brake_CmdTimedOut == FALSE) &&
            (Brake_CmdTimeoutCounter >= (BRAKE_TIMEOUT_CYCLES - BRAKE_COM_DEADLINE_CYCLES))) {
            Brake_CmdTimedOut = TRUE;
            timeout_began     = TRUE;
        }
    }

    /* Clamp to 0-100 */
    if (brake_cmd_raw > (uint32)BRAKE_CMD_MAX) {
        brake_cmd = BRAKE_CMD_MAX;
    } else {
        brake_cmd = (uint8)brake_cmd_raw;
    }

    /* ----------------------------------------------------------
     * Step 2: Read E-stop flag from RTE
     * ---------------------------------------------------------- */
    (void)Rte_Read(FZC_SIG_ESTOP_ACTIVE, &estop_active);

    /* SWR-FZC-024: after a CAN loss returning commands are ignored until power cycle */
    (void)Rte_Read(FZC_SIG_CAN_LOSS, &can_loss);
    if (can_loss != 0u) {
        brake_cmd             = BRAKE_CMD_MAX;
        Brake_AutoBrakeActive = TRUE;
    }

    if (estop_active != 0u) {
        /* E-stop: immediate 100% brake, latched */
        brake_cmd             = BRAKE_CMD_MAX;
        Brake_AutoBrakeActive = TRUE;
        Brake_FaultLatched    = TRUE;
        Brake_LatchCounter    = 0u;
    }

    /* ----------------------------------------------------------
     * Step 3: Command timeout reaction: maximum braking until recovered
     * ---------------------------------------------------------- */
    if (Brake_CmdTimedOut == TRUE) {
        brake_cmd             = BRAKE_CMD_MAX;
        Brake_AutoBrakeActive = TRUE;
    }

    if (timeout_began == TRUE) {
        new_fault          = FZC_BRAKE_CMD_TIMEOUT;
        Brake_FaultLatched = TRUE;
        Brake_LatchCounter = 0u;
    }

    /* ----------------------------------------------------------
     * Step 3b: Command oscillation detection
     *          Track absolute change between consecutive clamped
     *          commands.  If delta exceeds threshold for N
     *          consecutive cycles, declare oscillation fault.
     *          Gated on no existing fault to avoid interference
     *          with timeout/PWM-deviation detection.
     * ---------------------------------------------------------- */
    if ((new_fault == FZC_BRAKE_NO_FAULT) && (Brake_FaultLatched == FALSE)) {
        uint8 osc_delta;

        if (brake_cmd >= Brake_OscPrevCmd) {
            osc_delta = brake_cmd - Brake_OscPrevCmd;
        } else {
            osc_delta = Brake_OscPrevCmd - brake_cmd;
        }

        if (osc_delta > FZC_BRAKE_OSCILLATION_DELTA_THRESH) {
            if (Brake_OscillationCounter < 0xFFu) {
                Brake_OscillationCounter++;
            }
        } else {
            Brake_OscillationCounter = 0u;
        }

        if (Brake_OscillationCounter >= FZC_BRAKE_OSCILLATION_DEBOUNCE) {
            new_fault = FZC_BRAKE_CMD_OSCILLATION;
        }
    } else {
        Brake_OscillationCounter = 0u;
    }

    Brake_OscPrevCmd = brake_cmd;

    Brake_PrevBrakeCmd = brake_cmd_raw;

    /* ----------------------------------------------------------
     * Step 4: Auto-brake override (latched: cannot be cleared by
     *         new commands alone — requires latch clear cycles)
     * ---------------------------------------------------------- */
    if (Brake_AutoBrakeActive == TRUE) {
        brake_cmd = BRAKE_CMD_MAX;
    }

    /* Step 4b: SSR-FZC-012 lidar request, the higher force wins. No latch: the lidar zone holds and releases it */
    lidar_cmd = Brake_LidarRequest();
    if (lidar_cmd > brake_cmd) {
        brake_cmd = lidar_cmd;
    }
    if ((lidar_cmd > 0u) && (Brake_LidarEpisode == FALSE)) {
        Brake_EpisodeStart(Brake_LastApplied);
    }
    Brake_LastApplied = brake_cmd;

    /* ----------------------------------------------------------
     * Step 5: Drive PWM for brake servo
     *         Command 0-100 maps directly to duty cycle percentage.
     *         0% = no brake, 100% = full brake.
     * ---------------------------------------------------------- */
    Pwm_SetDutyCycle(BRAKE_PWM_CHANNEL, (uint16)brake_cmd);

    /* ----------------------------------------------------------
     * Step 5b: Read actual brake position from sensor (IoHwAb -> ADC).
     *          Must read BEFORE deviation check so comparison uses
     *          current-cycle feedback, not previous cycle's stale value.
     *          In SIL: ADC returns value injected by Swc_FzcSensorFeeder.
     *          On real HW: ADC reads physical potentiometer feedback.
     * ---------------------------------------------------------- */
    {
        uint16 raw_pos = 0u;
        Std_ReturnType pos_ret = IoHwAb_ReadBrakePosition(&raw_pos);
        if (pos_ret == E_OK) {
            /* IoHwAb returns 0-1000 (ADC counts), scale to 0-100% */
            Brake_Position = (uint8)(raw_pos / 10u);
        }
        /* If read fails, keep previous Brake_Position (fail-safe: stale value) */
    }

    /* ----------------------------------------------------------
     * Step 6: Feedback verification
     *         Compare commanded duty vs current sensor position.
     *         If deviation exceeds threshold for N debounce cycles,
     *         declare PWM deviation fault.
     * ---------------------------------------------------------- */
    if (Brake_LidarEpisode == TRUE) {
        Brake_EpisodeAdvance(brake_cmd);
    }

    if ((new_fault == FZC_BRAKE_NO_FAULT) && (Brake_FirstCmdReceived == TRUE)) {
        deviation = Brake_Deviation(brake_cmd);

        if (deviation > Brake_CfgPtr->pwmFaultThreshold) {
            Brake_FaultDebounceCounter++;
            BRAKE_DIAG("DEV cmd=%u pos=%u dev=%u thresh=%u dbc=%u/%u",
                       (unsigned)brake_cmd, (unsigned)Brake_Position,
                       (unsigned)deviation, (unsigned)Brake_CfgPtr->pwmFaultThreshold,
                       (unsigned)Brake_FaultDebounceCounter,
                       (unsigned)Brake_CfgPtr->faultDebounce);
            if (Brake_FaultDebounceCounter >= Brake_CfgPtr->faultDebounce) {
                new_fault = FZC_BRAKE_PWM_DEVIATION;
            }
        } else {
            Brake_FaultDebounceCounter = 0u;
        }
    }

    /* The stop ends with the obstacle gone and the brake released. A held brake keeps the allowance for */
    /* its release (the plain check is the same while it is held); a moving command gets one deadline.    */
    if ((lidar_cmd > 0u) || (Brake_LidarEpisode != TRUE)) {
        Brake_ReleaseCycles = 0u;
    } else if ((Brake_ExpectLow == brake_cmd) && (Brake_ExpectHigh == brake_cmd)) {
        Brake_ReleaseCycles = 0u;
        Brake_LidarEpisode  = (brake_cmd == 0u) ? FALSE : TRUE;
    } else {
        Brake_ReleaseCycles++;
        if (Brake_ReleaseCycles >= BRAKE_RELEASE_CYCLES) {
            Brake_LidarEpisode = FALSE;
        }
    }
    Brake_PrevPosition = Brake_Position;

#ifdef SIL_DIAG
    Brake_DiagTick++;
    /* Log every 1s (100 cycles) to track cmd/pos over time */
    if ((Brake_DiagTick % 100u) == 1u) {
        BRAKE_DIAG("t=%u cmd=%u pos=%u fault=%u latch=%u auto=%u tmo=%u first=%u",
                   (unsigned)Brake_DiagTick, (unsigned)brake_cmd,
                   (unsigned)Brake_Position, (unsigned)Brake_Fault,
                   (unsigned)Brake_FaultLatched, (unsigned)Brake_AutoBrakeActive,
                   (unsigned)Brake_CmdTimeoutCounter,
                   (unsigned)Brake_FirstCmdReceived);
    }
#endif

    /* ----------------------------------------------------------
     * Step 7: Fault handling — force full brake on any fault
     * ---------------------------------------------------------- */
    if (new_fault != FZC_BRAKE_NO_FAULT) {
        Brake_Fault        = new_fault;
        Brake_FaultLatched = TRUE;
        Brake_LatchCounter = 0u;

        /* Force 100% brake */
        Brake_Position = BRAKE_CMD_MAX;
        Pwm_SetDutyCycle(BRAKE_PWM_CHANNEL, (uint16)BRAKE_CMD_MAX);

        /* Start motor cutoff sequence if not already sending */
        if (Brake_CutoffSending == FALSE) {
            Brake_CutoffSending = TRUE;
            Brake_CutoffCounter = 0u;
        }
    } else if (Brake_FaultLatched == TRUE) {
        /* No new fault but latch still active: count fault-free cycles with valid commands */
        if ((cmd_valid == FALSE) && (Brake_FirstCmdReceived == TRUE)) {
            Brake_LatchCounter = 0u;
        } else if (Brake_LatchCounter < 0xFFu) {
            Brake_LatchCounter++;
        } else {
            /* Saturated while a timeout is still active */
        }
        if ((Brake_CmdTimedOut == FALSE) &&
            (Brake_LatchCounter >= Brake_CfgPtr->latchClearCycles)) {
            /* Latch cleared after sufficient fault-free cycles.
             * Reset FirstCmdReceived so timeout and deviation checks
             * stay disarmed until a fresh CVC command arrives.  This
             * prevents the timeout from re-firing immediately (the
             * counter is already above threshold) and deviation from
             * triggering against a stale command reference. */
            Brake_FaultLatched      = FALSE;
            Brake_LatchCounter      = 0u;
            Brake_AutoBrakeActive   = FALSE;
            Brake_Fault             = FZC_BRAKE_NO_FAULT;
            Brake_FirstCmdReceived  = FALSE;
            Brake_CmdTimeoutCounter = 0u;
        } else {
            /* Latch still active: keep fault code and force 100% brake */
            if (Brake_Fault == FZC_BRAKE_NO_FAULT) {
                Brake_Fault = FZC_BRAKE_LATCHED;
            }
            Brake_Position = BRAKE_CMD_MAX;
            Pwm_SetDutyCycle(BRAKE_PWM_CHANNEL, (uint16)BRAKE_CMD_MAX);
        }
    } else {
        /* No fault, no latch — normal operation */
        Brake_Fault = FZC_BRAKE_NO_FAULT;
    }

    /* ----------------------------------------------------------
     * Step 8: Motor cutoff CAN sequence
     *         Write motor cutoff to RTE, repeated N times (one per
     *         10ms cycle). Swc_FzcCom reads RTE and sends via Com.
     * ---------------------------------------------------------- */
    if (Brake_CutoffSending == TRUE) {
        if (Brake_CutoffCounter < Brake_CfgPtr->cutoffRepeatCount) {
            (void)Rte_Write(FZC_SIG_MOTOR_CUTOFF, 1u);
            Brake_CutoffCounter++;
        } else {
            Brake_CutoffSending = FALSE;
        }
    }

    /* ----------------------------------------------------------
     * Step 9: Write RTE signals + send brake fault on CAN 0x210
     * ---------------------------------------------------------- */
#ifdef SIL_DIAG
    if (Brake_Fault != FZC_BRAKE_NO_FAULT) {
        BRAKE_DIAG("cmd=%u pos=%u fault=%u latch=%u estop=%u auto=%u",
                   (unsigned)brake_cmd, (unsigned)Brake_Position,
                   (unsigned)Brake_Fault, (unsigned)Brake_FaultLatched,
                   (unsigned)estop_active, (unsigned)Brake_AutoBrakeActive);
    }
#endif
    (void)Rte_Write(FZC_SIG_BRAKE_POS,   (uint32)Brake_Position);
    (void)Rte_Write(FZC_SIG_BRAKE_FAULT,  (uint32)Brake_Fault);

    /* Brake fault TX is handled by Swc_FzcCom_TransmitSchedule which reads
     * FZC_SIG_BRAKE_FAULT from RTE and sends on 0x210 with E2E protection.
     * Do NOT use Com_SendSignal here — it bypasses E2E and the duplicate
     * frame causes CVC's E2E check to fail. */

    if (Brake_CutoffSending == TRUE) {
        (void)Rte_Write(FZC_SIG_MOTOR_CUTOFF, 1u);
    } else if (Brake_Fault != FZC_BRAKE_NO_FAULT) {
        (void)Rte_Write(FZC_SIG_MOTOR_CUTOFF, 1u);
    } else {
        (void)Rte_Write(FZC_SIG_MOTOR_CUTOFF, 0u);
    }

    /* Write PWM disable flag when faulted */
    if (Brake_FaultLatched == TRUE) {
        (void)Rte_Write(FZC_SIG_BRAKE_PWM_DISABLE, 1u);
    } else {
        (void)Rte_Write(FZC_SIG_BRAKE_PWM_DISABLE, 0u);
    }

    /* ----------------------------------------------------------
     * Step 10: Report DTCs via Dem
     * ---------------------------------------------------------- */
    if (new_fault == FZC_BRAKE_PWM_DEVIATION) {
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_PWM_FAIL, DEM_EVENT_STATUS_FAILED);
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_FAULT, DEM_EVENT_STATUS_FAILED);
    } else if (new_fault == FZC_BRAKE_CMD_TIMEOUT) {
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_TIMEOUT, DEM_EVENT_STATUS_FAILED);
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_FAULT, DEM_EVENT_STATUS_FAILED);
    } else if (new_fault == FZC_BRAKE_CMD_OSCILLATION) {
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_OSCILLATION, DEM_EVENT_STATUS_FAILED);
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_FAULT, DEM_EVENT_STATUS_FAILED);
    } else if (Brake_FaultLatched == FALSE) {
        /* All clear: report PASSED for all brake DTCs */
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_FAULT, DEM_EVENT_STATUS_PASSED);
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_TIMEOUT, DEM_EVENT_STATUS_PASSED);
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_PWM_FAIL, DEM_EVENT_STATUS_PASSED);
        Dem_ReportErrorStatus(FZC_DTC_BRAKE_OSCILLATION, DEM_EVENT_STATUS_PASSED);
    } else {
        /* Latch still active but no new fault — no DTC report change */
    }
}

/* ==================================================================
 * API: Swc_Brake_GetPosition
 * ================================================================== */

Std_ReturnType Swc_Brake_GetPosition(uint8* pos)
{
    if (Brake_Initialized != TRUE) {
        return E_NOT_OK;
    }

    if (pos == NULL_PTR) {
        return E_NOT_OK;
    }

    *pos = Brake_Position;

    return E_OK;
}
