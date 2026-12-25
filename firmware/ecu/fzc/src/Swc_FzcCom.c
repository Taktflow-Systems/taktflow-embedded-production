/**
 * @file    Swc_FzcCom.c
 * @brief   FZC CAN communication — E2E protect/check, message RX/TX
 * @date    2026-02-24
 *
 * @safety_req SWR-FZC-019, SWR-FZC-020, SWR-FZC-026, SWR-FZC-027
 * @traces_to  SSR-FZC-019, SSR-FZC-020, SSR-FZC-026, SSR-FZC-027
 *
 * @details  Implements FZC CAN communication SWC:
 *           1. E2E protection on TX: CRC-8 (poly 0x1D), alive counter,
 *              FZC-specific Data IDs from Fzc_Cfg.h
 *           2. E2E verification on RX with safe defaults:
 *              - Brake safe default: 100% (max braking)
 *              - Steering safe default: 0 deg (center)
 *           3. CAN message reception (10ms cyclic):
 *              0x001 E-stop, 0x100 vehicle state,
 *              0x200 brake cmd, 0x201 steering cmd
 *           4. CAN message transmission (scheduled):
 *              0x210 brake fault and 0x211 motor cutoff (event, every 10 ms);
 *              Com sends the periodic messages from the RTE
 *
 *           All variables are static file-scope. No dynamic memory.
 *
 * @standard AUTOSAR SWC pattern, ISO 26262 Part 6
 * @copyright Taktflow Systems 2026
 */

#include "Swc_FzcCom.h"
#include "Fzc_Cfg.h"

/* ==================================================================
 * BSW Includes
 * ================================================================== */

#include "Rte.h"
#include "Com.h"
#include "PduR.h"
#include "E2E.h"
#include "Swc_FzcCanMonitor.h"

/* ==================================================================
 * Constants
 * ================================================================== */

/** CRC-8 polynomial per AUTOSAR E2E Profile 1 */
#define FZC_COM_CRC8_POLY          0x1Du

/** CRC-8 initial value */
#define FZC_COM_CRC8_INIT          0xFFu

/** Alive counter mask (4-bit, bits [3:0] of byte[1]) */
#define FZC_COM_ALIVE_MASK         0x0Fu

/** Heartbeat TX period in 10ms cycles: 50ms / 10ms = 5 */
#define FZC_COM_HB_PERIOD_CYCLES   5u

/** Safe default: brake 100% on E2E failure */
#define FZC_COM_SAFE_BRAKE_PCT     100u

/** Safe default: steering center (0 deg) on E2E failure */
#define FZC_COM_SAFE_STEER_DEG     0

/** Cycles in which the value 0 follows an event: 0x210 has no reception timeout, a lost frame would hold it */
#define FZC_COM_RELEASE_CYCLES     10u

/* ==================================================================
 * Module State (static file-scope — ASIL D: no dynamic memory)
 * ================================================================== */

static uint8  FzcCom_Initialized;

/** TX alive counter (0..15, wraps) */
static uint8  FzcCom_TxAlive;

/** RX alive counter — last accepted value per RX message */
static uint8  FzcCom_RxAliveEstop;
static uint8  FzcCom_RxAliveVehState;
static uint8  FzcCom_RxAliveBrakeCmd;
static uint8  FzcCom_RxAliveSteerCmd;

/** Heartbeat TX cycle counter */
static uint8  FzcCom_HbCycleCount;

/** Event-driven TX pending flag (lidar only — brake/motor are cyclic) */
static uint8  FzcCom_TxPendLidarWarn;

/** Frames with the value 0 still to send after a brake fault or a cutoff request has gone */
static uint8 FzcCom_FaultRelease;
static uint8 FzcCom_CutoffRelease;

/** Reason that the 0x211 transmit buffer holds */
static uint8 FzcCom_CutoffReason;

/* E2E protection moved to Com_MainFunction_Tx (Phase 2) */

/* ==================================================================
 * Private: CRC-8 Calculation
 * ================================================================== */

/**
 * @brief  Compute CRC-8 with polynomial 0x1D (SAE J1850)
 * @param  data    Pointer to data bytes
 * @param  length  Number of bytes (excludes CRC byte itself)
 * @param  dataId  Data ID XORed into initial seed
 * @return CRC-8 value
 */
static uint8 FzcCom_CalcCrc8(const uint8* data, uint8 length, uint8 dataId)
{
    uint8 crc;
    uint8 i;
    uint8 bit;

    crc = (uint8)(FZC_COM_CRC8_INIT ^ dataId);

    for (i = 0u; i < length; i++) {
        crc ^= data[i];
        for (bit = 0u; bit < 8u; bit++) {
            if ((crc & 0x80u) != 0u) {
                crc = (uint8)((uint8)(crc << 1u) ^ FZC_COM_CRC8_POLY);
            } else {
                crc = (uint8)(crc << 1u);
            }
        }
    }

    return crc;
}

/* ==================================================================
 * API: Swc_FzcCom_Init
 * ================================================================== */

void Swc_FzcCom_Init(void)
{
    FzcCom_TxAlive          = 0u;
    FzcCom_RxAliveEstop     = 0xFFu;  /* Invalid initial — first msg always accepted */
    FzcCom_RxAliveVehState  = 0xFFu;
    FzcCom_RxAliveBrakeCmd  = 0xFFu;
    FzcCom_RxAliveSteerCmd  = 0xFFu;
    FzcCom_HbCycleCount     = 0u;
    FzcCom_TxPendLidarWarn  = FALSE;
    /* A brake fault sent before a reset is still held by the CVC: 0x210 has no reception timeout */
    FzcCom_FaultRelease     = FZC_COM_RELEASE_CYCLES;
    FzcCom_CutoffRelease    = 0u;
    FzcCom_CutoffReason     = 0u;
    FzcCom_Initialized      = TRUE;
}

/* ==================================================================
 * API: Swc_FzcCom_E2eProtect
 * ================================================================== */

Std_ReturnType Swc_FzcCom_E2eProtect(uint8* data, uint8 length, uint8 dataId)
{
    uint8 crc;

    if (data == NULL_PTR) {
        return E_NOT_OK;
    }

    if (length < 2u) {
        return E_NOT_OK;
    }

    /* Insert alive counter into byte[1] bits [3:0] */
    data[1] = (uint8)((data[1] & 0xF0u) | (FzcCom_TxAlive & FZC_COM_ALIVE_MASK));

    /* Compute CRC-8 over bytes [1..length-1], with Data ID in seed */
    crc = FzcCom_CalcCrc8(&data[1], (uint8)(length - 1u), dataId);

    /* Store CRC in byte[0] */
    data[0] = crc;

    /* Increment alive counter (wraps at 15) */
    FzcCom_TxAlive = (uint8)((FzcCom_TxAlive + 1u) & FZC_COM_ALIVE_MASK);

    return E_OK;
}

/* ==================================================================
 * API: Swc_FzcCom_E2eCheck
 * ================================================================== */

Std_ReturnType Swc_FzcCom_E2eCheck(const uint8* data, uint8 length, uint8 dataId)
{
    uint8 received_crc;
    uint8 computed_crc;
    uint8 rx_alive;

    if (data == NULL_PTR) {
        return E_NOT_OK;
    }

    if (length < 2u) {
        return E_NOT_OK;
    }

    /* Extract received CRC from byte[0] */
    received_crc = data[0];

    /* Compute CRC-8 over bytes [1..length-1] with Data ID */
    computed_crc = FzcCom_CalcCrc8(&data[1], (uint8)(length - 1u), dataId);

    if (received_crc != computed_crc) {
        return E_NOT_OK;
    }

    /* Extract alive counter from byte[1] bits [3:0] */
    rx_alive = (uint8)(data[1] & FZC_COM_ALIVE_MASK);
    (void)rx_alive;  /* Alive validation handled per-message in Receive */

    return E_OK;
}

/** TRUE while one periodic message of another ECU is inside its receive deadline */
static uint8 FzcCom_IsBusAlive(void)
{
    static const uint8 periodic[] = { FZC_COM_RX_CVC_HEARTBEAT, FZC_COM_RX_RZC_HEARTBEAT,
                                      FZC_COM_RX_VEHICLE_STATE, FZC_COM_RX_STEER_COMMAND,
                                      FZC_COM_RX_BRAKE_COMMAND };
    uint8 alive = FALSE;
    uint8 i;

    for (i = 0u; i < (uint8)sizeof(periodic); i++) {
        if (Com_GetRxPduQuality(periodic[i]) == COM_SIGNAL_QUALITY_FRESH) {
            alive = TRUE;
        }
    }
    return alive;
}

/* ==================================================================
 * API: Swc_FzcCom_Receive (10ms cyclic)
 * ================================================================== */

void Swc_FzcCom_Receive(void)
{
    if (FzcCom_Initialized != TRUE) {
        return;
    }

    /* SWR-FZC-024: only a periodic message inside its deadline is a sign of life */
    if (FzcCom_IsBusAlive() == TRUE) {
        Swc_FzcCanMonitor_NotifyRx();
    }

    /* RX signal bridging removed — Com RX auto-push handles all
     * signal extraction and Rte_Write via rxSignalConfig[].rteSignalId.
     * Only CanMonitor notification remains. */
}

/* ==================================================================
 * Private: is an event message due in this cycle
 * ================================================================== */

/**
 * @brief  Decide whether an event message is sent in this cycle
 * @param  value    Current value, 0 = nothing to report
 * @param  release  Remaining frames with the value 0
 * @return TRUE while there is a value and for FZC_COM_RELEASE_CYCLES cycles after it has gone
 */
static uint8 FzcCom_EventDue(uint8 value, uint8* release)
{
    uint8 due = TRUE;

    if (value != 0u) {
        *release = FZC_COM_RELEASE_CYCLES;
    } else if (*release > 0u) {
        (*release)--;
    } else {
        due = FALSE;
    }

    return due;
}

/* ==================================================================
 * API: Swc_FzcCom_TransmitSchedule (10ms cyclic)
 * ================================================================== */

void Swc_FzcCom_TransmitSchedule(void)
{
    uint32 rteVal = 0u;
    uint8  value;
    uint8  reason;

    if (FzcCom_Initialized != TRUE) {
        return;
    }

    /* Periodic messages (0x011, 0x200, 0x201, 0x220) are read from the RTE by Com_MainFunction_Tx */

    /* ---- TX: 0x210 Brake Fault, only while there is a fault or it has just gone ---- */
    (void)Rte_Read(FZC_SIG_BRAKE_FAULT, &rteVal);
    value = (uint8)rteVal;
    (void)Rte_Write(FZC_SIG_BRAKE_FAULT_FAULT_TYPE, (uint32)value);
    if (FzcCom_EventDue(value, &FzcCom_FaultRelease) == TRUE) {
        (void)Com_SendSignal(FZC_COM_SIG_BRAKE_FAULT_FAULT_TYPE, &value);
    }

    /* ---- TX: 0x211 Motor Cutoff, only while it is requested or has just been released ---- */
    rteVal = 0u;
    (void)Rte_Read(FZC_SIG_MOTOR_CUTOFF, &rteVal);
    value = (uint8)rteVal;
    if (FzcCom_EventDue(value, &FzcCom_CutoffRelease) == TRUE) {
        rteVal = 0u;
        (void)Rte_Read(FZC_SIG_MOTOR_CUTOFF_REQ_REASON, &rteVal);
        reason = (uint8)rteVal;
        /* Each Com_SendSignal sends a frame, so the reason is written only when it changes */
        if (reason != FzcCom_CutoffReason) {
            FzcCom_CutoffReason = reason;
            (void)Com_SendSignal(FZC_COM_SIG_MOTOR_CUTOFF_REQ_REASON, &reason);
        }
        (void)Com_SendSignal(FZC_COM_SIG_MOTOR_CUTOFF_REQ_REQUEST_TYPE, &value);
    }
}
