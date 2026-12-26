/**
 * @file    Swc_CvcCom.c
 * @brief   CVC CAN communication — E2E protect/check, RX routing, TX scheduling
 * @date    2026-02-24
 *
 * @safety_req SWR-CVC-014, SWR-CVC-015, SWR-CVC-016, SWR-CVC-017
 * @traces_to  SSR-CVC-014, SSR-CVC-015, SSR-CVC-016, SSR-CVC-017,
 *             TSR-022, TSR-023, TSR-024
 *
 * @details  E2E Protect: CRC-8 0x1D, alive counter, Data ID per message
 *           E2E Check: CRC verify, alive counter verify, 3-fail safe default
 *           RX Routing: CAN ID table from FZC/RZC with E2E check
 *           TX Scheduling: CAN ID table with configurable periods
 *
 *           All variables are static file-scope. No dynamic memory.
 *
 * @standard AUTOSAR Com/E2E integration, ISO 26262 Part 6
 * @copyright Taktflow Systems 2026
 */

#include "Swc_CvcCom.h"
#include "Cvc_Cfg.h"
#include "Com.h"
#include "Rte.h"
#include "Swc_VehicleState.h"
/* NOTE: PduR.h and E2E.h intentionally NOT included here.
 * SWCs access CAN only through Com_SendSignal/Com_ReceiveSignal.
 * E2E protection is applied by Com_MainFunction_Tx (Phase 2).
 * Direct PduR_Transmit/E2E_Protect calls from SWCs are forbidden. */

/* SIL diagnostic logging — compile with -DSIL_DIAG to enable */
#ifdef SIL_DIAG
#include <stdio.h>
#define CVCCOM_DIAG(fmt, ...) (void)fprintf(stderr, "[CVC_COM] " fmt "\n", ##__VA_ARGS__)
#else
#define CVCCOM_DIAG(fmt, ...) ((void)0)
#endif

#define CVC_SAFE_BRAKE_CMD   100u   /**< Max brake for safe-state TX */
#define CVC_BRAKE_RELEASE_STEP  2u  /**< Percent per 10 ms: the speed of the servo, 200 %/s */

/* Brake_Command.BrakeMode */
#define CVC_BRAKE_MODE_NONE      0u
#define CVC_BRAKE_MODE_DRIVER    1u
#define CVC_BRAKE_MODE_SAFE      2u

/* Steer_Command.SteerRateLimit, 0.2 deg/s: 30, 15 and 7.4 deg/s (TSR-057) */
#define CVC_STEER_RATE_RUN     150u
#define CVC_STEER_RATE_DEGRADED 75u
#define CVC_STEER_RATE_LIMP     37u

/* ==================================================================
 * Module State
 *
 * NOTE: Legacy TX/RX tables and E2E state arrays removed (Phase 2).
 * E2E protection is now handled by Com_MainFunction_Tx/Rx.
 * TX scheduling uses Com_SendSignal + PERIODIC mode in Com.
 * ================================================================== */

static uint8   CvcCom_Initialized;

/* SD-31: SC_Status every 100 ms. 35 cycles of 10 ms: two lost ones end at 300 ms, the next may still come in time */
#define CVC_SC_SILENT_CYCLES  35u
static uint8   CvcCom_ScSeen;
static uint8   CvcCom_ScAlive;
static uint8   CvcCom_ScStill;
static uint8   CvcCom_ScSilent;

/** Brake command on the bus. Starts at full brake, as INIT asks for it (SD-41) */
static uint8   CvcCom_BrakeOut;

/* ==================================================================
 * API: Swc_CvcCom_Init
 * ================================================================== */

void Swc_CvcCom_Init(void)
{
    CvcCom_Initialized = TRUE;
    CvcCom_BrakeOut    = CVC_SAFE_BRAKE_CMD;
    CvcCom_ScSeen      = FALSE;
    CvcCom_ScAlive     = 0u;
    CvcCom_ScStill     = 0u;
    CvcCom_ScSilent    = FALSE;
}

uint8 Swc_CvcCom_IsScSilent(void)
{
    return CvcCom_ScSilent;
}

/**
 * @brief  Highest of the safe state demand and the driver (TSR-058, FSR-029)
 * @note   A rising demand is sent at once. The release is as fast as the servo and not faster: a pedal that is
 *         pumped would otherwise start the servo check of the FZC again and again and hide a stuck servo (R43).
 */
static uint8 CvcCom_ArbitrateBrake(uint8 state, uint32 driver, uint8* mode)
{
    uint8 safe   = ((state >= CVC_STATE_SAFE_STOP) || (state == CVC_STATE_INIT)) ? CVC_SAFE_BRAKE_CMD : 0u;
    uint8 asked  = (driver > CVC_SAFE_BRAKE_CMD) ? CVC_SAFE_BRAKE_CMD : (uint8)driver;
    uint8 demand = (safe > asked) ? safe : asked;

    if (((uint32)demand + CVC_BRAKE_RELEASE_STEP) < CvcCom_BrakeOut) {
        demand = (uint8)(CvcCom_BrakeOut - CVC_BRAKE_RELEASE_STEP);
    }
    CvcCom_BrakeOut = demand;

    *mode = (asked != 0u) ? CVC_BRAKE_MODE_DRIVER : CVC_BRAKE_MODE_NONE;
    *mode = (safe != 0u) ? CVC_BRAKE_MODE_SAFE : *mode;
    return demand;
}

/* SD-31: a dead or frozen SC cannot say that the relay dropped. Latched: a late frame must not count */
static void CvcCom_WatchSc(void)
{
    uint8 alive = 0u;

    if (Com_GetRxPduQuality(CVC_COM_RX_SC_STATUS) != COM_SIGNAL_QUALITY_FRESH) {
        if (CvcCom_ScSeen == FALSE) {
            return;   /* no SC_Status yet: the relay stays "not reported" */
        }
        alive = CvcCom_ScAlive;
    } else {
        (void)Com_ReceiveSignal(CVC_COM_SIG_SC_STATUS_ALIVE_COUNTER, &alive);
    }

    if ((CvcCom_ScSeen == FALSE) || (alive != CvcCom_ScAlive)) {
        CvcCom_ScSeen  = TRUE;
        CvcCom_ScAlive = alive;
        CvcCom_ScStill = 0u;
    } else if (CvcCom_ScStill < CVC_SC_SILENT_CYCLES) {
        CvcCom_ScStill++;
    } else {
        /* already at the limit (MISRA 15.7) */
    }

    if (CvcCom_ScStill >= CVC_SC_SILENT_CYCLES) {
        CvcCom_ScSilent = TRUE;
    }
}

/* ==================================================================
 * NOTE: Swc_CvcCom_E2eProtect, E2eCheck, Receive removed (Phase 2).
 * E2E is now in Com_MainFunction_Tx/Rx. SWCs use Com_SendSignal only.
 * ================================================================== */

/* ==================================================================
 * API: Swc_CvcCom_TransmitSchedule
 * ================================================================== */

/**
 * @safety_req SWR-CVC-017
 */
void Swc_CvcCom_TransmitSchedule(uint32 currentTimeMs)
{
    (void)currentTimeMs;  /* Timing now handled by Com PERIODIC mode */

    if (CvcCom_Initialized != TRUE)
    {
        return;
    }

    /* ---- TX: Heartbeat signals → Com (50ms cycle enforced by Com config) ---- */
    {
        uint8 ecu_id = CVC_ECU_ID_CVC;
        /* Read state directly from VSM — avoids RTE signal latency that
         * could cause heartbeat to report stale state (e.g. INIT after
         * VSM already transitioned to DEGRADED in the same 10ms cycle). */
        uint8 mode = Swc_VehicleState_GetState();
        (void)Com_SendSignal(CVC_COM_SIG_CVC_HEARTBEAT_ECU_ID, &ecu_id);
        (void)Rte_Write(CVC_SIG_CVC_HEARTBEAT_ECU_ID, (uint32)ecu_id);
        (void)Com_SendSignal(CVC_COM_SIG_CVC_HEARTBEAT_OPERATING_MODE, &mode);
        (void)Rte_Write(CVC_SIG_CVC_HEARTBEAT_OPERATING_MODE, (uint32)mode);
    }

    /* Com reloads every TX signal from its RTE slot: a value passed only to Com_SendSignal is lost. */

    /* ---- TX: 0x100 Vehicle State (E2E protected, cyclic) ---- */
    {
        uint8  txBuf[8];
        uint8  j;
        uint32 faultSig;
        uint16 faultMask = 0u;  /* 12-bit signal → must be uint16 for Com_SendSignal */

        for (j = 0u; j < 8u; j++) { txBuf[j] = 0u; }

        /* Byte 2: Vehicle state */
        txBuf[2] = Swc_VehicleState_GetState();

        /* Byte 3: Fault mask (composed from individual RTE signals) */
        (void)Rte_Read(CVC_SIG_ESTOP_ACTIVE, &faultSig);
        if (faultSig != 0u) { faultMask |= 0x01u; }
        (void)Rte_Read(CVC_SIG_SC_RELAY_KILL, &faultSig);
        if (faultSig == 0u) { faultMask |= 0x02u; }  /* 0=relay killed */
        (void)Rte_Read(CVC_SIG_MOTOR_CUTOFF, &faultSig);
        if (faultSig != 0u) { faultMask |= 0x04u; }
        (void)Rte_Read(CVC_SIG_BRAKE_FAULT, &faultSig);
        if (faultSig != 0u) { faultMask |= 0x08u; }
        (void)Rte_Read(CVC_SIG_STEERING_FAULT, &faultSig);
        if (faultSig != 0u) { faultMask |= 0x10u; }
        (void)Rte_Read(CVC_SIG_PEDAL_FAULT, &faultSig);
        if (faultSig != 0u) { faultMask |= 0x20u; }
        (void)Rte_Read(CVC_SIG_FZC_COMM_STATUS, &faultSig);
        if (faultSig == CVC_COMM_TIMEOUT) { faultMask |= 0x40u; }
        (void)Rte_Read(CVC_SIG_RZC_COMM_STATUS, &faultSig);
        if (faultSig == CVC_COMM_TIMEOUT) { faultMask |= 0x80u; }
        txBuf[3] = faultMask;

        /* Byte 4: Torque limit (0-100% direct — Swc_Pedal now scales
         * CVC_SIG_TORQUE_REQUEST to the 8-bit percentage before writing). */
        {
            uint32 torque = 0u;
            /* The pedal ran before the change to the safe state: take its request out of the slot Com sends */
            if (txBuf[2] >= (uint8)CVC_STATE_SAFE_STOP) {
                (void)Rte_Write(CVC_SIG_TORQUE_REQUEST, 0u);
            }
            (void)Rte_Read(CVC_SIG_TORQUE_REQUEST, &torque);
            if (torque > 100u) { torque = 100u; }
            txBuf[4] = (uint8)torque;
        }

        /* Write FaultMask to RTE for other consumers */
        (void)Rte_Write(CVC_SIG_FAULT_MASK, (uint32)faultMask);

        /* Pack Vehicle_State signals via Com (E2E applied by Com_MainFunction_Tx) */
        {
            uint8 vs_mode = Swc_VehicleState_GetState();
            uint8 tl8     = txBuf[4];
            (void)Com_SendSignal(CVC_COM_SIG_VEHICLE_STATE_MODE, &vs_mode);
            (void)Com_SendSignal(CVC_COM_SIG_VEHICLE_STATE_FAULT_MASK, &faultMask);
            (void)Com_SendSignal(CVC_COM_SIG_VEHICLE_STATE_TORQUE_REQUEST, &tl8);
            (void)Rte_Write(CVC_SIG_VEHICLE_STATE_TORQUE_REQUEST, (uint32)tl8);

            /* SWR-CVC-009 entry actions: speed limit per state; nothing may move elsewhere */
            {
                uint8 speed_limit = 0u;

                if (vs_mode == CVC_STATE_RUN) {
                    speed_limit = 100u;
                } else if (vs_mode == CVC_STATE_DEGRADED) {
                    speed_limit = 50u;
                } else if (vs_mode == CVC_STATE_LIMP) {
                    speed_limit = 20u;
                } else {
                    speed_limit = 0u;
                }
                (void)Com_SendSignal(CVC_COM_SIG_VEHICLE_STATE_SPEED_LIMIT, &speed_limit);
                (void)Rte_Write(CVC_SIG_VEHICLE_STATE_SPEED_LIMIT, (uint32)speed_limit);
            }
        }
    }

    /* Steering as Swc_DriverInput limited it; it holds the angle in the safe state (D3) */
    {
        uint32 shaped   = 0u;
        uint32 driver   = 0u;
        uint8  vs       = Swc_VehicleState_GetState();
        uint8  tx_brake;
        uint8  tx_mode;
        uint8  tx_rate;
        sint16 tx_steer;

        (void)Rte_Read(CVC_SIG_DRIVER_STEER_SHAPED, &shaped);
        (void)Rte_Read(CVC_SIG_DRIVER_INPUT_BRAKE_REQUEST, &driver);
        tx_steer = (sint16)(uint16)shaped;
        tx_brake = CvcCom_ArbitrateBrake(vs, driver, &tx_mode);
        tx_rate  = (vs == CVC_STATE_DEGRADED) ? CVC_STEER_RATE_DEGRADED : CVC_STEER_RATE_RUN;
        tx_rate  = (vs == CVC_STATE_LIMP) ? CVC_STEER_RATE_LIMP : tx_rate;

        if (tx_brake != 0u) {
            CVCCOM_DIAG("TX brake=%u vs=%u", (unsigned)tx_brake, (unsigned)vs);
        }
        (void)Com_SendSignal(CVC_COM_SIG_STEER_COMMAND_STEER_ANGLE_CMD, &tx_steer);
        (void)Rte_Write(CVC_SIG_STEER_COMMAND_STEER_ANGLE_CMD, (uint32)(uint16)tx_steer);
        (void)Com_SendSignal(CVC_COM_SIG_STEER_COMMAND_STEER_RATE_LIMIT, &tx_rate);
        (void)Rte_Write(CVC_SIG_STEER_COMMAND_STEER_RATE_LIMIT, (uint32)tx_rate);
        (void)Com_SendSignal(CVC_COM_SIG_BRAKE_COMMAND_BRAKE_FORCE_CMD, &tx_brake);
        (void)Rte_Write(CVC_SIG_BRAKE_COMMAND_BRAKE_FORCE_CMD, (uint32)tx_brake);
        (void)Com_SendSignal(CVC_COM_SIG_BRAKE_COMMAND_BRAKE_MODE, &tx_mode);
        (void)Rte_Write(CVC_SIG_BRAKE_COMMAND_BRAKE_MODE, (uint32)tx_mode);
    }

    /* Bridge E-Stop broadcast — always update signals (PERIODIC PDU).
     * Com_MainFunction_Tx sends 0x001 on timer regardless of pending. */
    {
        uint32 estop_val = 0u;
        uint8  estop_active;
        uint8  estop_source = 1u;  /* CVC = source 1 */
        (void)Rte_Read(CVC_SIG_ESTOP_ACTIVE, &estop_val);
        estop_active = (estop_val != 0u) ? 1u : 0u;
        (void)Com_SendSignal(CVC_COM_SIG_ESTOP_BROADCAST_ACTIVE, &estop_active);
        (void)Com_SendSignal(CVC_COM_SIG_ESTOP_BROADCAST_SOURCE, &estop_source);
        (void)Rte_Write(CVC_SIG_ESTOP_BROADCAST_SOURCE, (uint32)estop_source);
    }

    /* Bridge Body_Control_Cmd (0x350, PERIODIC 100ms, QM)
     * Signals populated from RTE body control state.
     * Com_MainFunction_Tx handles timing — just keep signals fresh. */
    {
        uint8 headlight  = 0u;
        uint8 taillight  = 0u;
        uint8 hazard     = 0u;
        uint8 turn_sig   = 0u;
        uint8 door_lock  = 0u;
        /* TODO:POST-BETA — read actual body control state from RTE */
        (void)Com_SendSignal(CVC_COM_SIG_BODY_CONTROL_CMD_HEADLIGHT_CMD, &headlight);
        (void)Com_SendSignal(CVC_COM_SIG_BODY_CONTROL_CMD_TAIL_LIGHT_ON, &taillight);
        (void)Com_SendSignal(CVC_COM_SIG_BODY_CONTROL_CMD_HAZARD_ACTIVE, &hazard);
        (void)Com_SendSignal(CVC_COM_SIG_BODY_CONTROL_CMD_TURN_SIGNAL_CMD, &turn_sig);
        (void)Com_SendSignal(CVC_COM_SIG_BODY_CONTROL_CMD_DOOR_LOCK_CMD, &door_lock);
    }

    /* Bridge Torque Request — read from RTE, send via Com.
     * Swc_Pedal already writes the scaled 0..100 percentage to the RTE
     * slot, and Com auto-pulls from that slot on TX, so we just forward
     * the value explicitly as a belt-and-suspenders for cycles where
     * the auto-pull might run before Rte_Write in the same tick. */
    {
        uint32 torque_val = 0u;
        uint8  tx_torque_pct;
        (void)Rte_Read(CVC_SIG_TORQUE_REQUEST, &torque_val);
        if (torque_val > 100u) {
            torque_val = 100u;
        }
        tx_torque_pct = (uint8)torque_val;
        (void)Com_SendSignal(CVC_COM_SIG_TORQUE_REQUEST_COMMAND_PCT, &tx_torque_pct);
    }
}

/* ==================================================================
 * API: Swc_CvcCom_BridgeRxToRte
 *
 * Bridges Com RX fault signals to RTE so VehicleState can read them.
 * Called periodically from the main 10ms task.
 * ================================================================== */

void Swc_CvcCom_BridgeRxToRte(void)
{
    uint8  brake_fault_val  = 0u;
    uint8  motor_cutoff_val = 0u;

    if (CvcCom_Initialized != TRUE)
    {
        return;
    }

    uint8  sc_relay_byte3 = 0x80u;   /* Default: bit7=1 (energized) */

    uint8  battery_status_val = 2u;  /* Default NORMAL if read fails */

    uint8  steering_fault_val = 0u;

    uint8  motor_fault_rzc_val = 0u;

    /* Read fault signals from Com shadow buffers.
     *
     * Brake fault: read BOTH sources and OR them together.
     *   - Brake_Status.BrakeFaultStatus (0x201, PERIODIC) — FZC's normal path,
     *     populated by Com auto-pull on every RX.
     *   - Brake_Fault.FaultType (0x210, DIRECT) — emergency event frame.
     *     In SIL, 0x210 is never TXed, so this shadow stays 0.
     * Taking the max preserves a non-zero fault from whichever path fires it
     * instead of letting the always-zero 0x210 path overwrite the valid
     * 0x201 value every 10ms (which caused CVC to see brake_fault flicker
     * 1->0->1 and spuriously fire FAULT_CLEARED from DEGRADED to RUN).
     */
    {
        uint8 bf_event = 0u;   /* from 0x210 (event frame) */
        uint8 bf_status = 0u;  /* from 0x201 (periodic status) */
        (void)Com_ReceiveSignal(CVC_COM_SIG_BRAKE_FAULT_FAULT_TYPE, &bf_event);
        (void)Com_ReceiveSignal(CVC_COM_SIG_BRAKE_STATUS_BRAKE_FAULT_STATUS, &bf_status);
        brake_fault_val = (bf_event != 0u) ? bf_event : bf_status;
    }
    (void)Com_ReceiveSignal(CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE, &motor_cutoff_val);
#ifdef SIL_DIAG
    {
        static uint8 prev_mc = 0xFFu;
        if (motor_cutoff_val != prev_mc) {
            (void)fprintf(stderr, "[BRIDGE] mc=%u bf=%u sig=%u\n",
                    motor_cutoff_val, brake_fault_val,
                    (unsigned)CVC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE);
            prev_mc = motor_cutoff_val;
        }
    }
#endif
    (void)Com_ReceiveSignal(CVC_COM_SIG_SC_STATUS_RELAY_ENERGIZED, &sc_relay_byte3);
    /* Com extracts the 1-bit RelayState signal as 0 or 1.
     * 1=energized (OK), 0=de-energized (killed).
     * SC_Status has no RX deadline in Com: SD-31 watches its alive counter here instead. */
    CvcCom_WatchSc();
    if (CvcCom_ScSilent == TRUE) {
        sc_relay_byte3 = 0u;
    }
    {
        (void)Rte_Write(CVC_SIG_SC_RELAY_KILL, (uint32)sc_relay_byte3);
    }
    (void)Com_ReceiveSignal(CVC_COM_SIG_BATTERY_STATUS_LEVEL, &battery_status_val);
    (void)Com_ReceiveSignal(CVC_COM_SIG_STEERING_STATUS_STEER_FAULT_STATUS, &steering_fault_val);
    (void)Com_ReceiveSignal(CVC_COM_SIG_MOTOR_STATUS_MOTOR_FAULT_STATUS, &motor_fault_rzc_val);

    /* SD-09: a lost status message must not hide a fault the FZC still reports in its heartbeat */
    if (Com_GetRxPduQuality(CVC_COM_RX_FZC_HEARTBEAT) == COM_SIGNAL_QUALITY_FRESH) {
        uint8 zone_bits = 0u;
        (void)Com_ReceiveSignal(CVC_COM_SIG_FZC_HEARTBEAT_FAULT_STATUS, &zone_bits);
        if (((zone_bits & CVC_FZC_HB_FAULT_BRAKE) != 0u) && (brake_fault_val == 0u)) {
            brake_fault_val = 1u;
        }
        if (((zone_bits & CVC_FZC_HB_FAULT_STEER) != 0u) && (steering_fault_val == 0u)) {
            steering_fault_val = 1u;
        }
    }

    /* Bridge heartbeat alive counters to RTE for Swc_Heartbeat to poll.
     * Heartbeat comm STATUS is owned by Swc_Heartbeat — only bridge
     * the raw alive counter values, not the comm status. */
    {
        uint8 fzc_alive = 0u;
        uint8 rzc_alive = 0u;
        (void)Com_ReceiveSignal(CVC_COM_SIG_FZC_HEARTBEAT_E_2_E_ALIVE_COUNTER, &fzc_alive);
        (void)Com_ReceiveSignal(CVC_COM_SIG_RZC_HEARTBEAT_E_2_E_ALIVE_COUNTER, &rzc_alive);
        (void)Rte_Write(CVC_SIG_FZC_HEARTBEAT_E_2_E_ALIVE_COUNTER, (uint32)fzc_alive);
        (void)Rte_Write(CVC_SIG_RZC_HEARTBEAT_E_2_E_ALIVE_COUNTER, (uint32)rzc_alive);
    }

    /* Bridge fault signals to RTE for VehicleState to consume.
     * Heartbeat comm status is owned exclusively by Swc_Heartbeat.c
     * — do NOT write CVC_SIG_FZC/RZC_COMM_STATUS here. */
    (void)Rte_Write(CVC_SIG_BRAKE_FAULT,    (uint32)brake_fault_val);
    (void)Rte_Write(CVC_SIG_MOTOR_CUTOFF,   (uint32)motor_cutoff_val);
    /* SC_RELAY_KILL already written above after bit extraction */
    (void)Rte_Write(CVC_SIG_BATTERY_STATUS, (uint32)battery_status_val);
    (void)Rte_Write(CVC_SIG_STEERING_FAULT, (uint32)steering_fault_val);
    (void)Rte_Write(CVC_SIG_MOTOR_FAULT_RZC, (uint32)motor_fault_rzc_val);

    /* E-Stop injection: handled by Spi_Hw_PollUdp -> IoHwAb DIO ch 5.
     * Previous CAN-based injection (Com signal 19u) was resetting DIO5
     * to LOW every cycle because the signal ID was stale. Removed. */
}

/* GetRxStatus removed — RX status now tracked by Com E2E SM (Com_GetRxPduQuality). */
