/**
 * @file    tcu_main.c
 * @brief   TCU main entry point -- BSW init, SWC init, 10ms main loop
 * @date    2026-02-23
 *
 * @safety_req SWR-TCU-001: TCU initialization and cyclic execution
 * @safety_req SWR-TCU-015: Graceful shutdown on SIGINT/SIGTERM
 * @traces_to  TSR-035, TSR-038, TSR-039, TSR-040, TSR-046, TSR-047
 *
 * @standard AUTOSAR BSW init sequence, ISO 26262 Part 6
 * @copyright Taktflow Systems 2026
 */

#include <signal.h>
#include <unistd.h>
#include <stdio.h>

#include "Main_Tick.h"
#include "Std_Types.h"
#include "Sil_Time.h"
#include "Can.h"
#include "CanIf.h"
#include "PduR.h"
#include "Com.h"
#include "Dcm.h"
#include "Dem.h"
#include "CanTp.h"
#include "Swc_DtcStore.h"
#include <string.h>
#include "Rte.h"

#include "Swc_UdsServer.h"
#include "Swc_DtcStore.h"
#include "Swc_Obd2Pids.h"
#include "Tcu_Cfg.h"

/* ---- External Configuration ---- */

/* cppcheck-suppress-begin misra-c2012-8.4 ; extern declarations of generated
 * config objects (definitions live in generated cfg sources) — these are
 * declarations, not definitions */
extern const Rte_ConfigType  tcu_rte_config;
extern const Com_ConfigType  tcu_com_config;
extern const Dcm_ConfigType  tcu_dcm_config;
/* cppcheck-suppress-end misra-c2012-8.4 */

/* CanIf config — use GENERATED routing table from CanIf_Cfg_Tcu.c
 * DO NOT hand-write CAN ID routing here. All routing is generated from
 * DBC → ARXML → codegen. */
/* cppcheck-suppress misra-c2012-8.4 ; extern declaration of generated config object — not a definition */
extern const CanIf_ConfigType tcu_canif_config;
#define canif_config tcu_canif_config

/* PduR config — use GENERATED routing table from PduR_Cfg_Tcu.c
 * DO NOT hand-write routing tables here. All routing is generated from
 * DBC → ARXML → codegen. The generated config routes UDS_Phys_Req_TCU
 * through CanTp for ISO-TP segmentation. */
/* cppcheck-suppress misra-c2012-8.4 ; extern declaration of generated config object — not a definition */
extern const PduR_ConfigType tcu_pdur_config;

/** CanTp configuration — single channel for UDS diagnostics */
static const CanTp_ConfigType tcu_cantp_config = {
    .rxPduId      = TCU_COM_RX_UDS_PHYS,   /* physical request; CanTp gets any other id as functional */
    .txPduId      = TCU_COM_TX_UDS_RSP,    /* TX frames → CanIf PDU (0x644)    */
    .fcTxPduId    = TCU_COM_TX_UDS_RSP,    /* FC frames → same CAN ID          */
    .upperRxPduId = 0u,                    /* Dcm RX PDU ID                     */
};

/* OBD-II services 01, 03, 04 and 09 (SWR-TCU-011); 0 = positive response, else the NRC */
static uint8 Tcu_ObdRequest(const uint8* req, PduLengthType len, uint8* rsp, PduLengthType* rspLen)
{
    uint8 data[(2u * DTC_STORE_MAX_ENTRIES) + 1u];
    uint16 dataLen = 0u;
    PduLengthType head = 1u;
    uint8 mode = req[0];
    uint8 pid = 0u;
    boolean hasPid = ((mode == 0x01u) || (mode == 0x09u)) ? TRUE : FALSE;
    PduLengthType wanted = (hasPid == TRUE) ? 2u : 1u;

    if ((mode != 0x01u) && (mode != 0x03u) && (mode != 0x04u) && (mode != 0x09u)) {
        return DCM_NRC_SERVICE_NOT_SUPPORTED;
    }
    if (len < wanted) {
        return DCM_NRC_INCORRECT_MSG_LENGTH;
    }
    if (len > wanted) {
        return DCM_NRC_REQUEST_OUT_OF_RANGE;  /* several PIDs in one request: not supported, silent if functional */
    }
    if (hasPid == TRUE) {
        pid = req[1];
    }
    if (Swc_Obd2Pids_HandleRequest(mode, pid, data, &dataLen) != E_OK) {
        return DCM_NRC_REQUEST_OUT_OF_RANGE;
    }

    rsp[0] = (uint8)(mode + 0x40u);
    if (hasPid == TRUE) {
        rsp[head] = pid;
        head++;
    }
    if (mode == 0x09u) {
        rsp[head] = 1u;  /* number of data items */
        head++;
    }
    if ((uint32)head + dataLen > DCM_TX_BUF_SIZE) {
        return DCM_NRC_REQUEST_OUT_OF_RANGE;
    }
    (void)memcpy(&rsp[head], data, dataLen);
    *rspLen = (PduLengthType)(head + dataLen);
    return 0u;
}

/* ---- TCU Heartbeat ---- */

static uint8 tcu_hb_alive_counter = 0u;

/**
 * @brief  TCU heartbeat -- sends CAN 0x015 every 500ms
 */
extern void Tcu_Heartbeat_500ms(void);
void Tcu_Heartbeat_500ms(void)
{
    uint8 alive  = tcu_hb_alive_counter;
    uint8 ecu_id = 0x07u;  /* TCU = ECU 7 */
    (void)Com_SendSignal(3u, &alive);   /* signal 3 = heartbeat AliveCounter */
    (void)Com_SendSignal(4u, &ecu_id);  /* signal 4 = heartbeat ECU_ID */
    tcu_hb_alive_counter++;
}

/* ---- Shutdown Flag ---- */

static volatile boolean tcu_shutdown_requested = FALSE;

/**
 * @brief  Signal handler for SIGINT and SIGTERM
 */
static void tcu_signal_handler(int sig)
{
    (void)sig;
    tcu_shutdown_requested = TRUE;
}

/* ---- Main ---- */

int main(void)
{
    /* Install signal handlers for graceful shutdown */
    struct sigaction sa;
    sa.sa_handler = tcu_signal_handler;
    sa.sa_flags   = 0;
    sigemptyset(&sa.sa_mask);
    (void)sigaction(SIGINT,  &sa, NULL_PTR);
    (void)sigaction(SIGTERM, &sa, NULL_PTR);

    (void)printf("[TCU] Telematics Control Unit starting...\n");

    /* ---- BSW Initialization (AUTOSAR order) ---- */

    /* MCAL */
    Can_ConfigType can_cfg = {
        .baudrate     = 500000u,
        .controllerId = 0u,
    };
    Can_Init(&can_cfg);
    (void)Can_SetControllerMode(0u, CAN_CS_STARTED);

    /* ECUAL */
    CanIf_Init(&canif_config);
    PduR_Init(&tcu_pdur_config);
    CanTp_Init(&tcu_cantp_config);

    /* Services */
    Com_Init(&tcu_com_config);
    Dcm_Init(&tcu_dcm_config);
    Dcm_SetObdHandler(Tcu_ObdRequest);
    Dem_Init(NULL_PTR);

    /* RTE */
    Rte_Init(&tcu_rte_config);

    (void)printf("[TCU] BSW stack initialized\n");

    /* ---- SWC Initialization ---- */

    Swc_UdsServer_Init();
    Swc_DtcStore_Init();
    Swc_Obd2Pids_Init();

    (void)printf("[TCU] SWC layer initialized\n");
    (void)printf("[TCU] Entering main loop (10ms tick)\n");

    /* ---- Main Loop: 10ms tick ---- */

    uint8 hb_tick = 0u;

    uint32 next_us = Sil_Time_GetTickUs();
    while (tcu_shutdown_requested == FALSE) {
        /* BSW CAN processing: receive frames from bus */
        Can_MainFunction_Read();
        Com_MainFunction_Rx();

        /* RTE scheduler dispatches all configured runnables */
        Main_TickRunMs(Rte_MainFunction, TCU_RTE_PERIOD_MS);

        /* Periodic SWC functions */
        Swc_DtcStore_10ms();

        /* TCU heartbeat every 500ms — threshold derived from tick period */
        hb_tick++;
        if (hb_tick >= (500u / TCU_RTE_PERIOD_MS)) {
            hb_tick = 0u;
            Tcu_Heartbeat_500ms();
        }

        /* BSW CAN processing: transmit queued frames */
        Com_MainFunction_Tx();
        Can_MainFunction_Write();

        /* CanTp + Dcm for UDS processing */
        CanTp_MainFunction();
        Dcm_MainFunction();

        /* Sleep to the next absolute tick so late wake-ups do not add up */
        next_us += (uint32)TCU_RTE_PERIOD_MS * 1000u;
        if ((sint32)(Sil_Time_GetTickUs() - next_us) > (sint32)(MAIN_TICK_MAX_BACKLOG * (uint32)TCU_RTE_PERIOD_MS * 1000u)) {
            next_us = Sil_Time_GetTickUs();
        }
        if ((sint32)(next_us - Sil_Time_GetTickUs()) > 0) {
            Sil_Time_Sleep(next_us - Sil_Time_GetTickUs());
        }
    }

    /* ---- Shutdown ---- */

    (void)Can_SetControllerMode(0u, CAN_CS_STOPPED);
    (void)printf("[TCU] Shutdown complete\n");

    return 0;
}
