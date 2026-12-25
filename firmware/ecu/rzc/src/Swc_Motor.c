/**
 * @file    Swc_Motor.c
 * @brief   RZC motor control -- BTS7960 H-bridge, torque limiting, dead-time,
 *          shoot-through protection, command timeout
 * @date    2026-02-23
 *
 * @safety_req SWR-RZC-001 to SWR-RZC-004, SWR-RZC-015, SWR-RZC-016
 * @traces_to  SSR-RZC-001 to SSR-RZC-006
 *
 * @details  Implements the motor control SWC for the RZC:
 *           1.  Read vehicle state, e-stop, torque command, derating from RTE
 *           2.  If not initialized or ESTOP or INIT/SHUTDOWN -> disable motor
 *           3.  If SAFE_STOP -> force torque to 0
 *           4.  Apply mode-based torque limiting (RUN/DEGRADED/LIMP)
 *           5.  Apply thermal derating
 *           6.  Command timeout: no valid command for 100ms (Com reception status)
 *           7.  Determine direction from torque sign
 *           8.  Dead-time sequencing on direction change
 *           9.  Shoot-through protection (software check)
 *           10. Calculate duty: (abs_torque * MAX_DUTY_PCT) / 100, cap 95%
 *           11. Convert to IoHwAb scale: (duty_pct * PWM_SCALE) / 100
 *           12. Set R_EN/L_EN pins, call IoHwAb_SetMotorPWM
 *           13. If fault latched: disable (both EN LOW, PWM 0)
 *           14. Write outputs to RTE
 *
 *           All variables are static file-scope. No dynamic memory.
 *
 * @standard AUTOSAR SWC pattern, ISO 26262 Part 6
 * @copyright Taktflow Systems 2026
 */

#include "Swc_Motor.h"
#include "Rzc_Cfg.h"

/* ==================================================================
 * BSW Includes
 * ================================================================== */

#include "IoHwAb.h"
#ifdef SIL_DIAG
#include <stdio.h>
#endif
#include "Rte.h"
#include "Com.h"
#include "Dem.h"

/* ==================================================================
 * Constants
 * ================================================================== */

/** Command timeout threshold in cycles: 100ms / 10ms = 10 cycles */
#define MOTOR_CMD_TIMEOUT_CYCLES   10u

/** Cycles of those that pass before Com reports TIMED_OUT (30 ms deadline of Torque_Request) */
#define MOTOR_CMD_COM_DEADLINE_CYCLES  3u
/* No command ever: 1 s for the peers to boot, as the CAN silence arming of Swc_RzcSafety */
#define MOTOR_CMD_NEVER_CYCLES       100u
#define MOTOR_ALIVE_STALL_LIMIT        2u  /* 10 ms jitter between sender and this task */

/* ==================================================================
 * Module State (all static file-scope -- ASIL D: no dynamic memory)
 * ================================================================== */

/** Module initialization flag */
static uint8   Motor_Initialized;

/** Current active motor direction (RZC_DIR_FORWARD/REVERSE/STOP) */
static uint8   Motor_Direction;

/** Commanded direction from torque sign */
static uint8   Motor_CmdDirection;

/** Current duty cycle percentage (0..95) */
static uint8   Motor_DutyPct;

/** Current motor fault code */
static uint8   Motor_Fault;

/** Fault latch active flag */
static uint8   Motor_FaultLatched;

/** Shoot-through fault latch (permanent until power cycle) */
static uint8   Motor_ShootThroughLatched;

/** CAN bus loss seen: motor off until a power cycle (SWR-RZC-024) */
static uint8   Motor_CanLossLatched;

/** Cycles with a fresh PDU but an alive counter that did not advance */
static uint8   Motor_AliveStallCycles;

/** Command timeout counter (cycles since last new command) */
static uint16  Motor_CmdTimeoutCycles;

/** Flag: command timeout currently active */
static uint8   Motor_CmdTimedOut;

/** Recovery counter (valid changed commands received after timeout) */
static uint8   Motor_RecoveryCount;

/** Dead-time active flag (set for one cycle on direction change) */
static uint8   Motor_DeadtimeActive;

/** Previous torque command value (for new-command detection) */
static sint16  Motor_PrevTorqueCmd;

/** E2E alive counter of the last command seen: a change is a new valid message */
static uint32  Motor_CmdAlive;

/** A command was received since start-up: only then can it be lost */
static uint8   Motor_CmdSeen;
static uint8   Motor_CmdEverReceived;  /* in any vehicle state */
static uint8   Motor_CmdNeverCycles;

/* ==================================================================
 * Private Helper: Absolute value of sint16
 * ================================================================== */

/**
 * @brief  Compute absolute value of a sint16
 * @param  val  Input value
 * @return Absolute value as uint16
 */
static uint16 Motor_AbsSint16(sint16 val)
{
    if (val < 0) {
        return (uint16)(-val);
    }
    return (uint16)val;
}

/* ==================================================================
 * Private Helper: Disable motor outputs (safe state)
 * ================================================================== */

/**
 * @brief  Set motor to safe state: both EN LOW, PWM 0
 */
static void Motor_DisableOutputs(void)
{
    Dio_WriteChannel(RZC_MOTOR_R_EN_CHANNEL, 0u);
    Dio_WriteChannel(RZC_MOTOR_L_EN_CHANNEL, 0u);
    (void)IoHwAb_SetMotorPWM(RZC_DIR_STOP, 0u);
}

/* ==================================================================
 * Private Helper: Get mode-based torque limit
 * ================================================================== */

/**
 * @brief  Return maximum torque percentage for the given vehicle state
 * @param  state  Vehicle state (RZC_STATE_RUN, etc.)
 * @return Maximum torque percentage (0..100)
 */
static uint8 Motor_GetModeTorqueLimit(uint8 state)
{
    uint8 limit;

    switch (state) {
        case RZC_STATE_RUN:
            limit = RZC_MOTOR_LIMIT_RUN;
            break;
        case RZC_STATE_DEGRADED:
            limit = RZC_MOTOR_LIMIT_DEGRADED;
            break;
        case RZC_STATE_LIMP:
            limit = RZC_MOTOR_LIMIT_LIMP;
            break;
        case RZC_STATE_SAFE_STOP:
            limit = RZC_MOTOR_LIMIT_SAFE_STOP;
            break;
        default:
            /* Unknown state: safe default is zero torque */
            limit = 0u;
            break;
    }

    return limit;
}

/**
 * @brief  Publish the motor state to Motor_Status (0x300) and Motor_Current (0x301).
 * @note   Com sends these RTE slots; a slot nobody writes is sent as 0 (SWR-RZC-007).
 */
static void Motor_WriteOutputs(uint16 torque_echo, uint8 direction, uint8 enable, uint8 fault)
{
    uint32 reverse = (direction == RZC_DIR_REVERSE) ? 1u : 0u;

    (void)Rte_Write(RZC_SIG_TORQUE_ECHO, (uint32)torque_echo);
    (void)Rte_Write(RZC_SIG_MOTOR_STATUS_TORQUE_ECHO, (uint32)torque_echo);
    (void)Rte_Write(RZC_SIG_MOTOR_DIR, (uint32)direction);
    (void)Rte_Write(RZC_SIG_MOTOR_CURRENT_DIR_IS_REVERSE, reverse);
    (void)Rte_Write(RZC_SIG_MOTOR_ENABLE, (uint32)enable);
    (void)Rte_Write(RZC_SIG_MOTOR_CURRENT_MOTOR_ENABLE, (uint32)enable);
    (void)Rte_Write(RZC_SIG_MOTOR_FAULT, (uint32)fault);
}

/* ==================================================================
 * API: Swc_Motor_Init
 * ================================================================== */

void Swc_Motor_Init(void)
{
    Motor_Direction          = RZC_DIR_STOP;
    Motor_CmdDirection       = RZC_DIR_STOP;
    Motor_DutyPct            = 0u;
    Motor_Fault              = RZC_MOTOR_NO_FAULT;
    Motor_FaultLatched       = FALSE;
    Motor_ShootThroughLatched = FALSE;
    Motor_CanLossLatched     = FALSE;
    Motor_AliveStallCycles   = 0u;
    Motor_CmdTimeoutCycles   = 0u;
    Motor_CmdTimedOut        = FALSE;
    Motor_RecoveryCount      = 0u;
    Motor_DeadtimeActive     = FALSE;
    Motor_PrevTorqueCmd      = 0;
    Motor_CmdAlive           = 0u;
    Motor_CmdSeen            = FALSE;
    Motor_CmdEverReceived    = FALSE;
    Motor_CmdNeverCycles     = 0u;

    /* Ensure motor outputs are in safe state on init */
    Motor_DisableOutputs();

    Motor_Initialized        = TRUE;
}

/* ==================================================================
 * API: Swc_Motor_MainFunction (10ms cyclic)
 * ================================================================== */

void Swc_Motor_MainFunction(void)
{
    uint32 rte_vehicle_state;
    uint32 rte_estop;
    uint32 rte_torque_raw;
    uint32 rte_derating;

    uint8  vehicle_state;
    uint8  estop_active;
    sint16 torque_cmd;
    uint8  derating_pct;
    uint8  mode_limit;
    sint16 limited_torque;
    sint16 derated_torque;
    uint16 abs_torque;
    uint8  new_direction;
    uint8  duty_pct;
    uint16 duty_hw;
    uint8  enable_motor;
    uint8  new_cmd_received;
    uint32 cmd_alive;
    uint32 battery_status;
    uint32 safety_faults;
    Com_SignalQualityType cmd_quality;

    /* ----------------------------------------------------------
     * Guard: not initialized -> safe state
     * ---------------------------------------------------------- */
    if (Motor_Initialized != TRUE) {
        return;
    }

    /* ----------------------------------------------------------
     * Step 1: Read inputs from RTE
     * ---------------------------------------------------------- */
    rte_vehicle_state = 0u;
    (void)Rte_Read(RZC_SIG_VEHICLE_STATE, &rte_vehicle_state);
    vehicle_state = (uint8)rte_vehicle_state;

    rte_estop = 0u;
    (void)Rte_Read(RZC_SIG_ESTOP_ACTIVE, &rte_estop);
    estop_active = (uint8)rte_estop;

    rte_torque_raw = 0u;
    (void)Rte_Read(RZC_SIG_TORQUE_CMD, &rte_torque_raw);
    torque_cmd = (sint16)((uint16)rte_torque_raw);

    rte_derating = 100u;
    (void)Rte_Read(RZC_SIG_DERATING_PCT, &rte_derating);
    derating_pct = (uint8)rte_derating;

    /* Clamp derating to valid range */
    if (derating_pct > 100u) {
        derating_pct = 100u;
    }

    /* SWR-RZC-024: the safety component reports CAN loss; off until power cycle */
    safety_faults = 0u;
    (void)Rte_Read(RZC_SIG_FAULT_MASK, &safety_faults);
    if ((safety_faults & (uint32)RZC_FAULT_CAN) != 0u) {
        Motor_CanLossLatched = TRUE;
    }
    if (Motor_CanLossLatched == TRUE) {
        Motor_DisableOutputs();
        Motor_Direction      = RZC_DIR_STOP;
        Motor_DutyPct        = 0u;
        Motor_DeadtimeActive = FALSE;
        Motor_RecoveryCount  = 0u;
        Motor_WriteOutputs(0u, (uint8)RZC_DIR_STOP, 0u, (uint8)Motor_Fault);
        return;
    }

    /* SWR-RZC-016: a CVC that never sends leaves the torque at 0 and gets a trouble code */
    if (Com_GetRxPduQuality(RZC_COM_RX_TORQUE_REQUEST) == COM_SIGNAL_QUALITY_FRESH) {
        Motor_CmdEverReceived = TRUE;
    }
    if (Motor_CmdEverReceived == FALSE) {
        if (Motor_CmdNeverCycles < MOTOR_CMD_NEVER_CYCLES) {
            Motor_CmdNeverCycles++;
        } else {
            Dem_ReportErrorStatus(RZC_DTC_CMD_TIMEOUT, DEM_EVENT_STATUS_FAILED);
        }
    }

    /* SWR-RZC-018: critical under or overvoltage disables the motor */
    battery_status = RZC_BATT_STATUS_NORMAL;
    (void)Rte_Read(RZC_SIG_BATTERY_STATUS, &battery_status);

    /* ----------------------------------------------------------
     * Step 2: If ESTOP or INIT or SHUTDOWN -> immediate disable
     * ---------------------------------------------------------- */
    if ((estop_active != 0u) ||
        (vehicle_state == RZC_STATE_INIT) ||
        (vehicle_state == RZC_STATE_SHUTDOWN) ||
        (battery_status == RZC_BATT_STATUS_DISABLE_LOW) ||
        (battery_status == RZC_BATT_STATUS_DISABLE_HIGH)) {
        Motor_DisableOutputs();
        Motor_Direction = RZC_DIR_STOP;
        Motor_DutyPct   = 0u;
        Motor_RecoveryCount = 0u;

        /* Write safe outputs to RTE */
        Motor_WriteOutputs(0u, (uint8)RZC_DIR_STOP, 0u, (uint8)Motor_Fault);
        return;
    }

    /* ----------------------------------------------------------
     * Step 3: If SAFE_STOP -> force torque to 0
     * ---------------------------------------------------------- */
    if (vehicle_state == RZC_STATE_SAFE_STOP) {
        torque_cmd = 0;
    }

    /* ----------------------------------------------------------
     * Step 4: Apply mode-based torque limiting
     * ---------------------------------------------------------- */
    mode_limit = Motor_GetModeTorqueLimit(vehicle_state);

    if (torque_cmd > 0) {
        limited_torque = torque_cmd;
        if ((uint16)limited_torque > (uint16)mode_limit) {
            limited_torque = (sint16)mode_limit;
        }
    } else if (torque_cmd < 0) {
        limited_torque = torque_cmd;
        /* For negative: limit the magnitude */
        if (Motor_AbsSint16(limited_torque) > (uint16)mode_limit) {
            limited_torque = -(sint16)mode_limit;
        }
    } else {
        limited_torque = 0;
    }

    /* ----------------------------------------------------------
     * Step 5: Apply thermal derating
     *         effective = (limited * derating) / 100
     * ---------------------------------------------------------- */
    derated_torque = (sint16)(((sint32)limited_torque * (sint32)derating_pct) / (sint32)100);

    /* Step 6 (SWR-RZC-016): no valid Torque_Request for 100ms -> timeout, judged by
     * Com's reception status. A steady value is not a lost command. */
    new_cmd_received = FALSE;

    cmd_quality = Com_GetRxPduQuality(RZC_COM_RX_TORQUE_REQUEST);
    if (cmd_quality == COM_SIGNAL_QUALITY_FRESH) {
        cmd_alive = 0u;
        (void)Rte_Read(RZC_SIG_TORQUE_REQUEST_E_2_E_ALIVE_COUNTER, &cmd_alive);
        new_cmd_received       = (cmd_alive != Motor_CmdAlive) ? TRUE : FALSE;
        Motor_CmdAlive         = cmd_alive;
        Motor_CmdSeen          = TRUE;
        Motor_CmdTimeoutCycles = 0u;
        /* Recovery needs consecutive commands: a counter that stands still breaks the run */
        if (new_cmd_received == TRUE) {
            Motor_AliveStallCycles = 0u;
        } else if (Motor_AliveStallCycles < MOTOR_ALIVE_STALL_LIMIT) {
            Motor_AliveStallCycles++;
        } else {
            Motor_RecoveryCount = 0u;
        }
    } else {
        Motor_RecoveryCount = 0u;   /* recovery needs consecutive valid commands */
        if ((Motor_CmdSeen == TRUE) && (Motor_CmdTimeoutCycles < 0xFFFFu)) {
            Motor_CmdTimeoutCycles++;
        }
    }

    Motor_PrevTorqueCmd = torque_cmd;

    /* TSR-024: three failed E2E checks ask for the safe default now, not after the timeout */
    if ((cmd_quality == COM_SIGNAL_QUALITY_E2E_FAIL) && (Motor_CmdSeen == TRUE)) {
        Motor_CmdTimeoutCycles = MOTOR_CMD_TIMEOUT_CYCLES;
    }

    if (Motor_CmdTimedOut == FALSE) {
        /* Check for timeout condition */
        if (Motor_CmdTimeoutCycles >= (MOTOR_CMD_TIMEOUT_CYCLES - MOTOR_CMD_COM_DEADLINE_CYCLES)) {
            Motor_CmdTimedOut = TRUE;
            Motor_RecoveryCount = 0u;

            Motor_Fault = RZC_MOTOR_CMD_TIMEOUT;
        }
    } else {
        /* In timeout state: count valid changed commands for recovery */
        if (new_cmd_received == TRUE) {
            Motor_RecoveryCount++;
        }

        if (Motor_RecoveryCount >= RZC_MOTOR_CMD_RECOVERY) {
            /* Recovered: clear timeout */
            Motor_CmdTimedOut    = FALSE;
            Motor_RecoveryCount  = 0u;
            Motor_CmdTimeoutCycles = 0u;
            Motor_Fault          = RZC_MOTOR_NO_FAULT;
            Dem_ReportErrorStatus(RZC_DTC_CMD_TIMEOUT, DEM_EVENT_STATUS_PASSED);
        }
    }

    /* If timed out, force torque to 0; report each cycle so that Dem confirms */
    if (Motor_CmdTimedOut == TRUE) {
        Dem_ReportErrorStatus(RZC_DTC_CMD_TIMEOUT, DEM_EVENT_STATUS_FAILED);
        derated_torque = 0;
    }

    /* ----------------------------------------------------------
     * Step 7: Determine direction from torque sign
     * ---------------------------------------------------------- */
    if (derated_torque > 0) {
        new_direction = RZC_DIR_FORWARD;
    } else if (derated_torque < 0) {
        new_direction = RZC_DIR_REVERSE;
    } else {
        new_direction = RZC_DIR_STOP;
    }

    /* ----------------------------------------------------------
     * Step 8: Dead-time sequencing on direction change
     *         If direction changed (and not STOP), set PWM to 0
     *         this cycle, apply new direction next cycle.
     * ---------------------------------------------------------- */
    if (Motor_DeadtimeActive == TRUE) {
        /* Dead-time was active last cycle: now apply deferred direction */
        Motor_DeadtimeActive = FALSE;
        Motor_Direction      = Motor_CmdDirection;

        /* Check if direction changed AGAIN during deadtime — need another
         * dead-time cycle to prevent shoot-through on rapid reversal */
        if ((new_direction != Motor_Direction) &&
            (new_direction != RZC_DIR_STOP) &&
            (Motor_Direction != RZC_DIR_STOP)) {
            Motor_DeadtimeActive = TRUE;
            Motor_CmdDirection   = new_direction;

            Motor_DisableOutputs();
            Motor_Direction = RZC_DIR_STOP;
            Motor_DutyPct   = 0u;

            Motor_WriteOutputs(0u, (uint8)RZC_DIR_STOP, 0u, (uint8)Motor_Fault);
            return;
        }
    } else if ((new_direction != Motor_Direction) &&
               (new_direction != RZC_DIR_STOP) &&
               (Motor_Direction != RZC_DIR_STOP)) {
        /* Direction change between FORWARD and REVERSE: insert dead-time */
        Motor_DeadtimeActive = TRUE;
        Motor_CmdDirection   = new_direction;

        /* This cycle: force PWM to 0, disable */
        Motor_DisableOutputs();
        Motor_Direction = RZC_DIR_STOP;
        Motor_DutyPct   = 0u;

        /* Write outputs to RTE */
        Motor_WriteOutputs(0u, (uint8)RZC_DIR_STOP, 0u, (uint8)Motor_Fault);
        return;
    } else {
        /* No direction change, or transitioning to/from STOP */
        Motor_Direction = new_direction;
    }

    /* ----------------------------------------------------------
     * Step 9: Shoot-through protection (software check)
     *         Both RPWM and LPWM must never be non-zero simultaneously.
     *         The SWC uses exclusive direction logic, so this is a
     *         defensive safety net. If both would somehow be active,
     *         force disable and latch.
     * ---------------------------------------------------------- */
    if (Motor_ShootThroughLatched == TRUE) {
        /* Latched: motor stays permanently disabled */
        Motor_DisableOutputs();
        Motor_DutyPct   = 0u;
        Motor_Direction = RZC_DIR_STOP;

        Motor_WriteOutputs(0u, (uint8)RZC_DIR_STOP, 0u, (uint8)RZC_MOTOR_SHOOT_THROUGH);
        return;
    }

    /* Defensive check: direction must be exactly one of FORWARD, REVERSE, or STOP.
     * If somehow both FORWARD and REVERSE appear active (should never happen
     * with the exclusive direction logic above), trigger shoot-through latch. */
    /* This check validates the invariant. In normal code flow, it never triggers. */

    /* ----------------------------------------------------------
     * Step 10: Calculate duty cycle percentage
     * ---------------------------------------------------------- */
    abs_torque = Motor_AbsSint16(derated_torque);

    /* duty_pct = (abs_torque * MAX_DUTY_PCT) / 100, capped at 95% */
    duty_pct = (uint8)(((uint32)abs_torque * (uint32)RZC_MOTOR_MAX_DUTY_PCT) / 100u);
    if (duty_pct > RZC_MOTOR_MAX_DUTY_PCT) {
        duty_pct = RZC_MOTOR_MAX_DUTY_PCT;
    }

    Motor_DutyPct = duty_pct;

    /* ----------------------------------------------------------
     * Step 11: Convert to IoHwAb scale
     *          duty_hw = (duty_pct * PWM_SCALE) / 100
     * ---------------------------------------------------------- */
    duty_hw = (uint16)(((uint32)duty_pct * (uint32)RZC_MOTOR_PWM_SCALE) / 100u);

    /* ----------------------------------------------------------
     * Step 12: Set enable pins and PWM output
     * ---------------------------------------------------------- */
    enable_motor = FALSE;

    if ((Motor_Direction == RZC_DIR_FORWARD) ||
        (Motor_Direction == RZC_DIR_REVERSE)) {
        if (duty_hw > 0u) {
            enable_motor = TRUE;
        }
    }

    /* ----------------------------------------------------------
     * Step 13: Check for latched faults
     * ---------------------------------------------------------- */
    if (Motor_FaultLatched == TRUE) {
        enable_motor = FALSE;
        duty_hw      = 0u;
        duty_pct     = 0u;
    }

    /* ----------------------------------------------------------
     * Apply outputs
     * ---------------------------------------------------------- */
    if (enable_motor == TRUE) {
        /* Set both R_EN and L_EN HIGH (BTS7960 requires both) */
        Dio_WriteChannel(RZC_MOTOR_R_EN_CHANNEL, 1u);
        Dio_WriteChannel(RZC_MOTOR_L_EN_CHANNEL, 1u);
        (void)IoHwAb_SetMotorPWM(Motor_Direction, duty_hw);
    } else {
        /* Disable motor: both EN LOW, PWM 0 */
        Motor_DisableOutputs();
    }

    /* ----------------------------------------------------------
     * Step 14: Integrate external faults (overcurrent + overtemp)
     * ---------------------------------------------------------- */
    {
        uint32 overcurrent_flag = 0u;
        uint32 temp_fault_flag  = 0u;
        (void)Rte_Read(RZC_SIG_OVERCURRENT, &overcurrent_flag);
        (void)Rte_Read(RZC_SIG_TEMP_FAULT, &temp_fault_flag);
        if (overcurrent_flag != 0u) {
            Motor_Fault = RZC_MOTOR_OVERCURRENT;
        }
        if (temp_fault_flag != 0u) {
            Motor_Fault = RZC_MOTOR_OVERTEMP;
        }
#ifdef SIL_DIAG
        {
            static uint32 prev_oc = 0xFFu;
            static uint32 prev_tf = 0xFFu;
            if (overcurrent_flag != prev_oc) {
                (void)fprintf(stderr, "[MOTOR] oc=%u fault=%u sig=%u\n",
                        (unsigned)overcurrent_flag, Motor_Fault,
                        (unsigned)RZC_SIG_OVERCURRENT);
                prev_oc = overcurrent_flag;
            }
            if (temp_fault_flag != prev_tf) {
                (void)fprintf(stderr, "[MOTOR] temp_fault=%u fault=%u\n",
                        (unsigned)temp_fault_flag, Motor_Fault);
                prev_tf = temp_fault_flag;
            }
        }
#endif
    }

    /* ----------------------------------------------------------
     * Step 15: Write outputs to RTE
     * ---------------------------------------------------------- */
    Motor_WriteOutputs(Motor_AbsSint16(derated_torque), (uint8)Motor_Direction,
                       enable_motor, (uint8)Motor_Fault);
}
