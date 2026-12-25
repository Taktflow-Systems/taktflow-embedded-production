/**
 * @file    Com.c
 * @brief   Communication module implementation
 * @date    2026-02-21
 *
 * @safety_req SWR-BSW-015, SWR-BSW-016
 * @traces_to  TSR-022, TSR-023, TSR-024
 *
 * @standard AUTOSAR_SWS_COMModule, ISO 26262 Part 6
 * @copyright Taktflow Systems 2026
 */
#include "Com.h"
#include "E2E.h"
#include "Dem.h"
#include "Rte.h"
#include "SchM.h"
#include "SchM_Timing.h"
#include "Det.h"


/* ---- Internal State ---- */

static const Com_ConfigType*  com_config = NULL_PTR;
static boolean                com_initialized = FALSE;

/* TX PDU buffers (non-static in UNIT_TEST for test access) */
#ifdef UNIT_TEST
uint8  com_tx_pdu_buf[COM_MAX_PDUS][COM_PDU_SIZE];
#else
static uint8  com_tx_pdu_buf[COM_MAX_PDUS][COM_PDU_SIZE];
#endif
static boolean com_tx_pending[COM_MAX_PDUS];

/* TX cycle counters (ms elapsed since last send per PDU) */
static uint16 com_tx_cycle_cnt[COM_MAX_PDUS];

/* Per-PDU E2E runtime state (alive counters for TX and RX) */
static E2E_StateType com_e2e_tx_state[COM_MAX_PDUS];
static E2E_StateType com_e2e_rx_state[COM_MAX_PDUS];

/* E2E supervision state machines (per RX PDU) */
static E2E_SMType com_e2e_rx_sm[COM_MAX_PDUS];

/* Debug: per-PDU TX send count (read from UART debug) */
volatile uint32 com_tx_send_count[COM_MAX_PDUS];
volatile uint32 g_dbg_com_tx_skip[COM_MAX_PDUS];
volatile uint32 g_dbg_com_tx_calls = 0u;

/** Com_MainFunction_Tx call period — runtime from config, fallback 10ms */
#define COM_TX_MAIN_PERIOD_MS_DEFAULT  10u
static uint8 com_main_period_ms = COM_TX_MAIN_PERIOD_MS_DEFAULT;

/* TX confirmation monitoring: cycles since last successful TX per PDU */
static uint16 com_tx_confirm_cnt[COM_MAX_PDUS];
#define COM_TX_CONFIRM_TIMEOUT_MS  100u  /**< TX stuck detection threshold */
volatile uint32 g_dbg_com_tx_stuck[COM_MAX_PDUS];

/* TX startup delay: suppress TX for first N ms after init (override per ECU in Cfg.h) */
static uint16 com_startup_delay_cnt;
#ifndef COM_STARTUP_DELAY_MS
#define COM_STARTUP_DELAY_MS  500u  /**< Default 500ms — must exceed RX deadline timeout */
#endif
/* Startup delay computed at init time from runtime period */
static uint16 com_startup_delay_cycles;

/* TX previous PDU snapshot for change detection */
static uint8 com_tx_prev_buf[COM_MAX_PDUS][COM_PDU_SIZE];
static boolean com_tx_ever_sent[COM_MAX_PDUS];

/* TX PDU config index: PduId → config array index (0xFF = not configured) */
static uint8 com_tx_pdu_index[COM_MAX_PDUS];

/* RX PDU buffers */
#ifdef UNIT_TEST
uint8  com_rx_pdu_buf[COM_MAX_PDUS][COM_PDU_SIZE];
#else
static uint8  com_rx_pdu_buf[COM_MAX_PDUS][COM_PDU_SIZE];
#endif

/* RX deadline monitoring: cycles since last Com_RxIndication per PDU */
static uint16 com_rx_timeout_cnt[COM_MAX_PDUS];

/* RX signal quality per PDU */
static Com_SignalQualityType com_rx_pdu_quality[COM_MAX_PDUS];

/* TSR-024: failed receptions in a row before the safe default replaces the last valid value */
#define COM_E2E_FAIL_LIMIT  3u
static uint8   com_e2e_fail_run[COM_MAX_PDUS];
static boolean com_e2e_rx_synced[COM_MAX_PDUS];
/* A PDU that arrived once is deadline-monitored also inside the start-up delay */
static boolean com_rx_seen[COM_MAX_PDUS];

/* Debug: E2E RX failure count per PDU */
volatile uint32 g_dbg_com_e2e_rx_fail[COM_MAX_PDUS];

/* E2E SM previous state — for INVALID→VALID recovery detection */
static E2E_SMStateType com_e2e_prev_sm[COM_MAX_PDUS];

/* RX deadline monitoring period: 10ms per cycle (matches RTE scheduler) */
/* COM_RX_CYCLE_MS removed — uses com_main_period_ms (per-ECU from config) */

/* ---- Private Helpers ---- */

static uint8 com_get_byte_offset(uint8 bitPosition)
{
    return bitPosition / 8u;
}

/* Motorola bit order: down from the start bit inside a byte, then bit 7 of the next byte */
static void com_pack_msb_first(const Com_SignalConfigType* sig, uint8* pdu, uint32 value)
{
    uint8 start = sig->BitPosition & (uint8)~COM_BITPOS_MSB_FIRST;
    uint8 byte = start / 8u;
    uint8 bit  = start % 8u;
    uint8 left = sig->BitSize;

    while ((left > 0u) && (byte < COM_PDU_SIZE)) {
        left--;
        if (((value >> left) & 1u) != 0u) {
            pdu[byte] |= (uint8)(1u << bit);
        } else {
            pdu[byte] &= (uint8)~(1u << bit);
        }
        if (bit == 0u) {
            bit = 7u;
            byte++;
        } else {
            bit--;
        }
    }
}

static uint32 com_unpack_msb_first(const Com_SignalConfigType* sig, const uint8* pdu)
{
    uint8 start = sig->BitPosition & (uint8)~COM_BITPOS_MSB_FIRST;
    uint8 byte = start / 8u;
    uint8 bit  = start % 8u;
    uint8 left = sig->BitSize;
    uint32 value = 0u;

    while ((left > 0u) && (byte < COM_PDU_SIZE)) {
        left--;
        value = (value << 1u) | (uint32)((pdu[byte] >> bit) & 1u);
        if (bit == 0u) {
            bit = 7u;
            byte++;
        } else {
            bit--;
        }
    }
    return value;
}

/**
 * @brief  Pack a 32-bit value into a TX PDU buffer at the signal's bit position
 * @param  sig     Signal config (bit position, size, PDU ID)
 * @param  value   Value to pack (truncated to bit_size)
 */
static void com_pack_signal_to_pdu(const Com_SignalConfigType* sig, uint32 value)
{
    uint8 byte_offset = com_get_byte_offset(sig->BitPosition);
    uint8 shift = sig->BitPosition % 8u;
    PduIdType pdu_id = sig->PduId;

    if (pdu_id >= COM_MAX_PDUS) {
        return;
    }

    if ((sig->BitPosition & COM_BITPOS_MSB_FIRST) != 0u) {
        com_pack_msb_first(sig, com_tx_pdu_buf[pdu_id], value);
    } else if ((sig->BitSize == 8u) && (shift == 0u)) {
        com_tx_pdu_buf[pdu_id][byte_offset] = (uint8)value;
    } else if ((sig->BitSize + shift) <= 8u) {
        uint8 mask = (uint8)((1u << sig->BitSize) - 1u);
        uint8 val  = (uint8)value & mask;
        com_tx_pdu_buf[pdu_id][byte_offset] =
            (com_tx_pdu_buf[pdu_id][byte_offset] & (uint8)~(mask << shift))
            | (uint8)(val << shift);
    } else if ((byte_offset + 1u) < COM_PDU_SIZE) {
        uint16 mask16 = (uint16)((1uL << sig->BitSize) - 1u);
        uint16 val16  = (uint16)value & mask16;
        uint16 raw16  = (uint16)com_tx_pdu_buf[pdu_id][byte_offset]
                      | ((uint16)com_tx_pdu_buf[pdu_id][byte_offset + 1u] << 8u);
        raw16 = (raw16 & ~(mask16 << shift)) | (val16 << shift);
        com_tx_pdu_buf[pdu_id][byte_offset]       = (uint8)(raw16 & 0xFFu);
        com_tx_pdu_buf[pdu_id][byte_offset + 1u]  = (uint8)(raw16 >> 8u);
    } else {
        /* Signal would overrun the PDU buffer — no write (MISRA 15.7) */
    }
}

static void com_clear_signal(const Com_SignalConfigType* sig)
{
    if (sig->ShadowBuffer == NULL_PTR) {
        return;
    }
    switch (sig->Type) {
    case COM_UINT8:
    case COM_BOOL:
        *((uint8*)sig->ShadowBuffer) = 0u;
        break;
    case COM_UINT16:
        *((uint16*)sig->ShadowBuffer) = 0u;
        break;
    case COM_SINT16:
        *((sint16*)sig->ShadowBuffer) = 0;
        break;
    case COM_UINT32:
        *((uint32*)sig->ShadowBuffer) = 0u;
        break;
    default:
        break;
    }
}

/* Value of a signal while its PDU fails E2E: the configured safe value, else 0 */
static uint32 com_safe_value(const Com_SignalConfigType* sig)
{
    uint8 i;
    if (com_config->rxSafeValues != NULL_PTR) {
        for (i = 0u; i < com_config->rxSafeValueCount; i++) {
            if (com_config->rxSafeValues[i].RteSignalId == sig->RteSignalId) {
                return com_config->rxSafeValues[i].Value;
            }
        }
    }
    return 0u;
}

static void com_store_shadow(const Com_SignalConfigType* sig, uint32 value)
{
    if (sig->ShadowBuffer == NULL_PTR) {
        return;
    }
    switch (sig->Type) {
    case COM_UINT8:
    case COM_BOOL:
        *((uint8*)sig->ShadowBuffer) = (uint8)value;
        break;
    case COM_UINT16:
        *((uint16*)sig->ShadowBuffer) = (uint16)value;
        break;
    case COM_SINT16:
        *((sint16*)sig->ShadowBuffer) = (sint16)value;
        break;
    case COM_UINT32:
        *((uint32*)sig->ShadowBuffer) = value;
        break;
    default:
        break;
    }
}

static void com_apply_safe_value(const Com_SignalConfigType* sig)
{
    com_store_shadow(sig, com_safe_value(sig));
}

/* ---- API Implementation ---- */

/* A frame of this PDU that still waits is replaced: it never left, so its alive counter is used again */
static void com_e2e_reuse_counter(PduIdType pdu_id)
{
    if (PduR_CancelTransmit(pdu_id) == E_OK) {
        com_e2e_tx_state[pdu_id].Counter = (uint8)((com_e2e_tx_state[pdu_id].Counter + 15u) & 0x0Fu);
    }
}

void Com_Init(const Com_ConfigType* ConfigPtr)
{
    uint8 i;
    uint8 j;

    if (ConfigPtr == NULL_PTR) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_INIT, DET_E_PARAM_POINTER);
        com_initialized = FALSE;
        com_config = NULL_PTR;
        return;
    }

    com_config = ConfigPtr;

    /* Set MainFunction call period from config (0 = use default 10ms) */
    com_main_period_ms = (ConfigPtr->mainFunctionPeriodMs != 0u)
                       ? ConfigPtr->mainFunctionPeriodMs
                       : COM_TX_MAIN_PERIOD_MS_DEFAULT;
    com_startup_delay_cycles = (COM_STARTUP_DELAY_MS + com_main_period_ms - 1u)
                             / com_main_period_ms;

    /* Clear PDU buffers and E2E state */
    for (i = 0u; i < COM_MAX_PDUS; i++) {
        for (j = 0u; j < COM_PDU_SIZE; j++) {
            com_tx_pdu_buf[i][j] = 0u;
            com_rx_pdu_buf[i][j] = 0u;
        }
        com_tx_pending[i] = FALSE;
        com_rx_timeout_cnt[i] = 0u;
        com_tx_cycle_cnt[i] = 0u;
        com_e2e_tx_state[i].Counter = 0u;
        com_e2e_rx_state[i].Counter = 0u;
        E2E_SMInit(&com_e2e_rx_sm[i]);
        com_e2e_fail_run[i]  = 0u;
        com_e2e_rx_synced[i] = FALSE;
        com_rx_seen[i]       = FALSE;
        com_rx_pdu_quality[i] = COM_SIGNAL_QUALITY_TIMED_OUT;
        g_dbg_com_e2e_rx_fail[i] = 0u;
        com_tx_confirm_cnt[i] = 0u;
        g_dbg_com_tx_stuck[i] = 0u;
        com_tx_ever_sent[i] = FALSE;
        for (j = 0u; j < COM_PDU_SIZE; j++) {
            com_tx_prev_buf[i][j] = 0u;
        }
    }

    com_startup_delay_cnt = 0u;

    /* Build TX PDU index for O(1) lookup */
    for (i = 0u; i < COM_MAX_PDUS; i++) {
        com_tx_pdu_index[i] = 0xFFu;
    }
    for (i = 0u; i < ConfigPtr->txPduCount; i++) {
        PduIdType pid = ConfigPtr->txPduConfig[i].PduId;
        if (pid < COM_MAX_PDUS) {
            com_tx_pdu_index[pid] = i;
        }
    }

    /* Initialize comm status signals to OK — deadline monitor will
     * override with TIMEOUT after the startup delay if no frames arrive.
     * Prevents false TIMEOUT during boot before heartbeats stabilize. */
    for (i = 0u; i < ConfigPtr->rxPduCount; i++) {
        if (ConfigPtr->rxPduConfig[i].CommStatusRteSignalId != COM_RTE_SIGNAL_NONE) {
            (void)Rte_Write(
                (Rte_SignalIdType)ConfigPtr->rxPduConfig[i].CommStatusRteSignalId,
                (uint32)COM_COMM_STATUS_OK);
        }
    }

    com_initialized = TRUE;
}

Std_ReturnType Com_SendSignal(Com_SignalIdType SignalId, const void* SignalDataPtr)
{
    if ((com_initialized == FALSE) || (com_config == NULL_PTR)) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_SEND_SIGNAL, DET_E_UNINIT);
        return E_NOT_OK;
    }

    if (SignalId >= com_config->signalCount) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_SEND_SIGNAL, DET_E_PARAM_VALUE);
        return E_NOT_OK;
    }

    if (SignalDataPtr == NULL_PTR) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_SEND_SIGNAL, DET_E_PARAM_POINTER);
        return E_NOT_OK;
    }

    const Com_SignalConfigType* sig = &com_config->signalConfig[SignalId];

    SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();

    /* Copy signal value to shadow buffer */
    switch (sig->Type) {
    case COM_UINT8:
    case COM_BOOL:
        *((uint8*)sig->ShadowBuffer) = *((const uint8*)SignalDataPtr);
        break;
    case COM_UINT16:
        *((uint16*)sig->ShadowBuffer) = *((const uint16*)SignalDataPtr);
        break;
    case COM_SINT16:
        *((sint16*)sig->ShadowBuffer) = *((const sint16*)SignalDataPtr);
        break;
    case COM_UINT32:
        *((uint32*)sig->ShadowBuffer) = *((const uint32*)SignalDataPtr);
        break;
    default:
        SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();
        return E_NOT_OK;
    }

    /* Pack signal into TX PDU buffer */
    if (sig->PduId < COM_MAX_PDUS) {
        uint8 byte_offset = com_get_byte_offset(sig->BitPosition);

        {
            uint8 shift = sig->BitPosition % 8u;

            if ((sig->BitPosition & COM_BITPOS_MSB_FIRST) != 0u) {
                uint32 value;
                if (sig->Type == COM_UINT32) {
                    value = *((const uint32*)SignalDataPtr);
                } else if ((sig->Type == COM_UINT16) || (sig->Type == COM_SINT16)) {
                    value = *((const uint16*)SignalDataPtr);
                } else {
                    value = *((const uint8*)SignalDataPtr);
                }
                com_pack_msb_first(sig, com_tx_pdu_buf[sig->PduId], value);
            } else if ((sig->BitSize == 8u) && (shift == 0u)) {
                /* Byte-aligned 8-bit signal: direct write */
                com_tx_pdu_buf[sig->PduId][byte_offset] = *((const uint8*)SignalDataPtr);
            } else if ((sig->BitSize + shift) <= 8u) {
                /* Signal fits within one byte: mask-and-shift */
                uint8 mask  = (uint8)((1u << sig->BitSize) - 1u);
                uint8 val   = *((const uint8*)SignalDataPtr) & mask;
                com_tx_pdu_buf[sig->PduId][byte_offset] =
                    (com_tx_pdu_buf[sig->PduId][byte_offset] & (uint8)~(mask << shift))
                    | (uint8)(val << shift);
            } else if ((byte_offset + 1u) < COM_PDU_SIZE) {
                /* Signal spans two bytes: multi-byte mask-and-shift */
                uint16 raw16 = (sig->BitSize <= 8u)
                    ? (uint16)(*((const uint8*)SignalDataPtr))
                    : *((const uint16*)SignalDataPtr);
                uint16 mask = (uint16)((1uL << sig->BitSize) - 1u);
                uint16 shifted_val  = (uint16)((raw16 & mask) << shift);
                uint16 shifted_mask = (uint16)(mask << shift);
                com_tx_pdu_buf[sig->PduId][byte_offset] =
                    (com_tx_pdu_buf[sig->PduId][byte_offset] & (uint8)~(shifted_mask & 0xFFu))
                    | (uint8)(shifted_val & 0xFFu);
                com_tx_pdu_buf[sig->PduId][byte_offset + 1u] =
                    (com_tx_pdu_buf[sig->PduId][byte_offset + 1u] & (uint8)~((shifted_mask >> 8u) & 0xFFu))
                    | (uint8)((shifted_val >> 8u) & 0xFFu);
            } else {
                /* BitSize > 16 not supported — no action */
            }
        }

        com_tx_pending[sig->PduId] = TRUE;

        /* Set update bit if configured */
        if (sig->UpdateBitPos != COM_NO_UPDATE_BIT) {
            uint8 ub_byte = sig->UpdateBitPos / 8u;
            uint8 ub_bit  = sig->UpdateBitPos % 8u;
            if (ub_byte < COM_PDU_SIZE) {
                com_tx_pdu_buf[sig->PduId][ub_byte] |= (uint8)(1u << ub_bit);
            }
        }
    }

    SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();

    /* DIRECT/MIXED mode: trigger immediate TX (O(1) index lookup) */
    if (sig->PduId < COM_MAX_PDUS) {
        uint8 tx_idx = com_tx_pdu_index[sig->PduId];
        if (tx_idx != 0xFFu) {
            Com_TxModeType mode = com_config->txPduConfig[tx_idx].TxMode;
            if ((mode == COM_TX_MODE_DIRECT) || (mode == COM_TX_MODE_MIXED)) {
                (void)Com_TriggerIPDUSend(sig->PduId);
            }
        }
    }

    return E_OK;
}

Std_ReturnType Com_ReceiveSignal(Com_SignalIdType SignalId, void* SignalDataPtr)
{
    if ((com_initialized == FALSE) || (com_config == NULL_PTR)) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_RECEIVE_SIGNAL, DET_E_UNINIT);
        return E_NOT_OK;
    }

    if (SignalId >= com_config->signalCount) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_RECEIVE_SIGNAL, DET_E_PARAM_VALUE);
        return E_NOT_OK;
    }

    if (SignalDataPtr == NULL_PTR) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_RECEIVE_SIGNAL, DET_E_PARAM_POINTER);
        return E_NOT_OK;
    }

    const Com_SignalConfigType* sig = &com_config->signalConfig[SignalId];

    SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();

    /* Copy from shadow buffer to caller */
    switch (sig->Type) {
    case COM_UINT8:
    case COM_BOOL:
        *((uint8*)SignalDataPtr) = *((const uint8*)sig->ShadowBuffer);
        break;
    case COM_UINT16:
        *((uint16*)SignalDataPtr) = *((const uint16*)sig->ShadowBuffer);
        break;
    case COM_SINT16:
        *((sint16*)SignalDataPtr) = *((const sint16*)sig->ShadowBuffer);
        break;
    case COM_UINT32:
        *((uint32*)SignalDataPtr) = *((const uint32*)sig->ShadowBuffer);
        break;
    default:
        SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();
        return E_NOT_OK;
    }

    SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();
    return E_OK;
}

void Com_RxIndication(PduIdType ComRxPduId, const PduInfoType* PduInfoPtr)
{
    uint8 i;

    if ((com_initialized == FALSE) || (com_config == NULL_PTR)) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_RX_INDICATION, DET_E_UNINIT);
        return;
    }

    if ((PduInfoPtr == NULL_PTR) || (PduInfoPtr->SduDataPtr == NULL_PTR)) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_RX_INDICATION, DET_E_PARAM_POINTER);
        return;
    }

    if (PduInfoPtr->SduLength == 0u) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_RX_INDICATION, DET_E_PARAM_VALUE);
        return;
    }

    if (ComRxPduId >= COM_MAX_PDUS) {
        Det_ReportError(DET_MODULE_COM, 0u, COM_API_RX_INDICATION, DET_E_PARAM_VALUE);
        return;
    }

    /* ---- Short critical section: copy PDU only ---- */
    SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();
    for (i = 0u; (i < PduInfoPtr->SduLength) && (i < COM_PDU_SIZE); i++) {
        com_rx_pdu_buf[ComRxPduId][i] = PduInfoPtr->SduDataPtr[i];
    }
    SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();


    /* ---- E2E RX check with supervision state machine ---- */
    {
        uint8 rx_idx;
        for (rx_idx = 0u; rx_idx < com_config->rxPduCount; rx_idx++) {
            if (com_config->rxPduConfig[rx_idx].PduId == ComRxPduId) {
                if (com_config->rxPduConfig[rx_idx].E2eProtected == TRUE) {
                    E2E_ConfigType e2e_cfg;
                    E2E_CheckStatusType e2e_status;
                    E2E_SMStateType sm_state;

                    e2e_cfg.DataId          = com_config->rxPduConfig[rx_idx].E2eDataId;
                    e2e_cfg.MaxDeltaCounter = com_config->rxPduConfig[rx_idx].E2eMaxDelta;
                    e2e_cfg.DataLength      = (uint16)PduInfoPtr->SduLength;

                    e2e_status = E2E_Check(&e2e_cfg, &com_e2e_rx_state[ComRxPduId],
                                           com_rx_pdu_buf[ComRxPduId],
                                           PduInfoPtr->SduLength);

                    /* The first intact frame only synchronises the counter */
                    if ((com_e2e_rx_synced[ComRxPduId] == FALSE) && (e2e_status != E2E_STATUS_ERROR)) {
                        com_e2e_rx_synced[ComRxPduId] = TRUE;
                        e2e_status = E2E_STATUS_OK;
                    }

                    if (e2e_status == E2E_STATUS_OK) {
                        com_e2e_fail_run[ComRxPduId] = 0u;
                    } else if (com_e2e_fail_run[ComRxPduId] < 0xFFu) {
                        com_e2e_fail_run[ComRxPduId]++;
                    } else {
                        /* saturated */
                    }

                    /* SM params from generated config (computed from cycle time) */
                    {
                        E2E_SMConfigType sm_cfg;
                        sm_cfg.WindowSizeValid   = com_config->rxPduConfig[rx_idx].E2eSmWindowValid;
                        sm_cfg.WindowSizeInvalid = com_config->rxPduConfig[rx_idx].E2eSmWindowInvalid;
                        sm_cfg.WindowSizeInit    = 1u;

                        sm_state = E2E_SMCheck(&sm_cfg,
                                               &com_e2e_rx_sm[ComRxPduId],
                                               e2e_status);
                    }

                    /* TSR-024: no frame that failed the check is unpacked or restarts the deadline */
                    if ((e2e_status != E2E_STATUS_OK) || (sm_state == E2E_SM_INVALID)) {
                        g_dbg_com_e2e_rx_fail[ComRxPduId]++;
                        if (sm_state == E2E_SM_INVALID) {
                            if (com_config->rxPduConfig[rx_idx].E2eDemEventId != COM_DEM_EVENT_NONE) {
                                Dem_ReportErrorStatus(
                                    (Dem_EventIdType)com_config->rxPduConfig[rx_idx].E2eDemEventId,
                                    DEM_EVENT_STATUS_FAILED);
                            }
                        }
                        com_e2e_prev_sm[ComRxPduId] = sm_state;

                        /* Safe default for SWCs: the configured value per signal, else zero */
                        if ((sm_state == E2E_SM_INVALID) ||
                            (com_e2e_fail_run[ComRxPduId] >= COM_E2E_FAIL_LIMIT)) {
                            const Com_SignalConfigType* sig_table =
                                (com_config->rxSignalConfig != NULL_PTR)
                                ? com_config->rxSignalConfig : com_config->signalConfig;
                            uint16 sig_count =
                                (com_config->rxSignalConfig != NULL_PTR)
                                ? com_config->rxSignalCount : (uint16)com_config->signalCount;
                            uint16 k;
                            com_rx_pdu_quality[ComRxPduId] = COM_SIGNAL_QUALITY_E2E_FAIL;
                            for (k = 0u; k < sig_count; k++) {
                                if (sig_table[k].PduId == ComRxPduId) {
                                    com_apply_safe_value(&sig_table[k]);
                                    if (sig_table[k].RteSignalId != COM_RTE_SIGNAL_NONE) {
                                        (void)Rte_Write((Rte_SignalIdType)sig_table[k].RteSignalId,
                                                        com_safe_value(&sig_table[k]));
                                    }
                                }
                            }
                        }
                        return;
                    }

                    /* Recovery: INVALID → VALID — clear DTC */
                    if ((com_e2e_prev_sm[ComRxPduId] == E2E_SM_INVALID) &&
                        (sm_state == E2E_SM_VALID)) {
                        if (com_config->rxPduConfig[rx_idx].E2eDemEventId != COM_DEM_EVENT_NONE) {
                            Dem_ReportErrorStatus(
                                (Dem_EventIdType)com_config->rxPduConfig[rx_idx].E2eDemEventId,
                                DEM_EVENT_STATUS_PASSED);
                        }
                        com_rx_pdu_quality[ComRxPduId] = COM_SIGNAL_QUALITY_FRESH;
                    }
                    com_e2e_prev_sm[ComRxPduId] = sm_state;
                }
                break;
            }
        }
    }

    /* Short lock: unpack RX signals into shadow buffers + push to RTE.
     * Uses rxSignalConfig[] — only RX signals, no TX collision. */
    SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();
    com_rx_timeout_cnt[ComRxPduId] = 0u;
    com_rx_seen[ComRxPduId] = TRUE;
    {
        const Com_SignalConfigType* sig_table = (com_config->rxSignalConfig != NULL_PTR)
            ? com_config->rxSignalConfig : com_config->signalConfig;
        uint16 sig_count = (com_config->rxSignalConfig != NULL_PTR)
            ? com_config->rxSignalCount : (uint16)com_config->signalCount;

    for (i = 0u; i < sig_count; i++) {
        const Com_SignalConfigType* sig = &sig_table[i];

        if (sig->PduId == ComRxPduId) {
            uint8 byte_offset = com_get_byte_offset(sig->BitPosition);
            uint32 rte_val = 0u;

            if ((sig->BitPosition & COM_BITPOS_MSB_FIRST) != 0u) {
                rte_val = com_unpack_msb_first(sig, com_rx_pdu_buf[ComRxPduId]);
                com_store_shadow(sig, rte_val);
            } else if (sig->BitSize <= 8u) {
                uint8 raw = com_rx_pdu_buf[ComRxPduId][byte_offset];
                uint8 v;
                if (sig->BitSize == 8u) {
                    v = raw;
                } else {
                    /* Sub-byte signal: shift and mask */
                    uint8 shift = sig->BitPosition % 8u;
                    uint8 mask  = (uint8)((1u << sig->BitSize) - 1u);
                    v = (raw >> shift) & mask;
                }
                *((uint8*)sig->ShadowBuffer) = v;
                rte_val = (uint32)v;
            } else if ((sig->BitSize <= 16u) && ((byte_offset + 1u) < COM_PDU_SIZE)) {
                uint16 raw16 = (uint16)com_rx_pdu_buf[ComRxPduId][byte_offset] |
                               ((uint16)com_rx_pdu_buf[ComRxPduId][byte_offset + 1u] << 8u);
                uint8  shift16 = sig->BitPosition % 8u;
                uint16 mask16  = (uint16)((1uL << sig->BitSize) - 1u);
                uint16 v = (raw16 >> shift16) & mask16;
                *((uint16*)sig->ShadowBuffer) = v;
                rte_val = (uint32)v;
            } else {
                /* BitSize > 16 not supported — no action */
            }

            /* Auto-push to RTE if binding configured */
            if (sig->RteSignalId != COM_RTE_SIGNAL_NONE) {
                (void)Rte_Write((Rte_SignalIdType)sig->RteSignalId, rte_val);
            }
        }
    }
    } /* end sig_table block */

    /* All signals unpacked — mark PDU quality as fresh */
    com_rx_pdu_quality[ComRxPduId] = COM_SIGNAL_QUALITY_FRESH;

    SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();
}

Com_SignalQualityType Com_GetRxPduQuality(PduIdType RxPduId)
{
    if (RxPduId >= COM_MAX_PDUS) {
        return COM_SIGNAL_QUALITY_TIMED_OUT;
    }
    return com_rx_pdu_quality[RxPduId];
}

Std_ReturnType Com_FlushTxPdu(PduIdType PduId)
{
    if ((com_initialized == FALSE) || (com_config == NULL_PTR)) {
        return E_NOT_OK;
    }
    if (PduId >= COM_MAX_PDUS) {
        return E_NOT_OK;
    }

    SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();
    com_tx_pending[PduId] = TRUE;
    SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();

    return E_OK;
}

Std_ReturnType Com_TriggerIPDUSend(PduIdType PduId)
{
    uint8 i;
    PduInfoType pdu_info;

    if ((com_initialized == FALSE) || (com_config == NULL_PTR)) {
        return E_NOT_OK;
    }
    if (PduId >= COM_MAX_PDUS) {
        return E_NOT_OK;
    }

    /* Find TX PDU config entry */
    for (i = 0u; i < com_config->txPduCount; i++) {
        if (com_config->txPduConfig[i].PduId == PduId) {
            SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();

            pdu_info.SduDataPtr = com_tx_pdu_buf[PduId];
            pdu_info.SduLength  = com_config->txPduConfig[i].Dlc;

            /* Apply E2E protection */
            if (com_config->txPduConfig[i].E2eProtected == TRUE) {
                E2E_ConfigType e2e_cfg;
                e2e_cfg.DataId          = com_config->txPduConfig[i].E2eDataId;
                e2e_cfg.MaxDeltaCounter = 15u;
                e2e_cfg.DataLength      = (uint16)com_config->txPduConfig[i].Dlc;
                com_e2e_reuse_counter(PduId);
                (void)E2E_Protect(&e2e_cfg, &com_e2e_tx_state[PduId],
                                  pdu_info.SduDataPtr, pdu_info.SduLength);
            }

            SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();

            if (PduR_Transmit(PduId, &pdu_info) == E_OK) {
                SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();
                com_tx_pending[PduId] = FALSE;
                com_tx_send_count[PduId]++;
                com_tx_confirm_cnt[PduId] = 0u;
                com_tx_ever_sent[PduId] = TRUE;
                {
                    uint8 k;
                    for (k = 0u; k < com_config->txPduConfig[i].Dlc; k++) {
                        com_tx_prev_buf[PduId][k] = com_tx_pdu_buf[PduId][k];
                    }
                }
                SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();
                return E_OK;
            }
            return E_NOT_OK;
        }
    }
    return E_NOT_OK;
}

void Com_MainFunction_Tx(void)
{
    uint8 i;

    SchM_TimingStart(TIMING_ID_COM_MAIN_TX);

    if ((com_initialized == FALSE) || (com_config == NULL_PTR)) {
        SchM_TimingStop(TIMING_ID_COM_MAIN_TX);
        return;
    }

    /* Startup delay: suppress all TX until delay expired */
    if (com_startup_delay_cnt < com_startup_delay_cycles) {
        com_startup_delay_cnt++;
        SchM_TimingStop(TIMING_ID_COM_MAIN_TX);
        return;
    }

    g_dbg_com_tx_calls++;

    for (i = 0u; i < com_config->txPduCount; i++) {
        PduIdType pdu_id = com_config->txPduConfig[i].PduId;
        uint16 cycle_ms = com_config->txPduConfig[i].CycleTimeMs;
        Com_TxModeType tx_mode = com_config->txPduConfig[i].TxMode;

        if (pdu_id >= COM_MAX_PDUS) {
            continue;
        }

        /* DIRECT-only and NONE PDUs are not handled by MainFunction */
        if ((tx_mode == COM_TX_MODE_DIRECT) || (tx_mode == COM_TX_MODE_NONE)) {
            continue;
        }

        /* Increment cycle counter */
        com_tx_cycle_cnt[pdu_id] += com_main_period_ms;

        SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();

        boolean should_send = FALSE;

        if (cycle_ms == 0u) {
            /* Event-triggered (CycleTimeMs=0): send when pending */
            should_send = com_tx_pending[pdu_id];
        } else if (tx_mode == COM_TX_MODE_PERIODIC) {
            /* PERIODIC: send when cycle time elapsed — no pending required.
             * AUTOSAR: PERIODIC PDUs transmit on timer unconditionally. */
            if (com_tx_cycle_cnt[pdu_id] >= cycle_ms)
            {
                should_send = TRUE;
                com_tx_cycle_cnt[pdu_id] = 0u;
            }
        } else {
            /* MIXED: send when cycle time elapsed AND data pending */
            if ((com_tx_cycle_cnt[pdu_id] >= cycle_ms) &&
                (com_tx_pending[pdu_id] == TRUE))
            {
                should_send = TRUE;
                com_tx_cycle_cnt[pdu_id] = 0u;
            }
        }

        /* TRIGGERED_ON_CHANGE: skip TX if payload unchanged since last send */
        if ((should_send == TRUE) && (com_tx_ever_sent[pdu_id] == TRUE)) {
            boolean changed = FALSE;
            uint8 k;
            uint8 dlc = com_config->txPduConfig[i].Dlc;
            /* Compare payload bytes (skip E2E header bytes 0-1) */
            uint8 start = (com_config->txPduConfig[i].E2eProtected == TRUE) ? 2u : 0u;
            for (k = start; k < dlc; k++) {
                if (com_tx_pdu_buf[pdu_id][k] != com_tx_prev_buf[pdu_id][k]) {
                    changed = TRUE;
                    break;
                }
            }
            /* For cyclic PDUs: always send (keep-alive). For event: skip if unchanged */
            if ((cycle_ms == 0u) && (changed == FALSE)) {
                should_send = FALSE;
                com_tx_pending[pdu_id] = FALSE;  /* Consume pending, nothing new */
            }
        }

        if (should_send == TRUE) {
            PduInfoType pdu_info;

            /* Auto-pull TX signals from RTE buffer.
             * Uses txSignalConfig[] — only TX signals, no RX collision.
             * E2E fields have rteSignalId = NONE and are skipped. */
            if (com_config->txSignalConfig != NULL_PTR) {
                uint16 j;
                for (j = 0u; j < com_config->txSignalCount; j++) {
                    const Com_SignalConfigType* sig = &com_config->txSignalConfig[j];
                    if ((sig->PduId == pdu_id) &&
                        (sig->RteSignalId != COM_RTE_SIGNAL_NONE)) {
                        uint32 rte_val = 0u;
                        (void)Rte_Read((Rte_SignalIdType)sig->RteSignalId, &rte_val);
                        com_pack_signal_to_pdu(sig, rte_val);
                    }
                }
            }

            pdu_info.SduDataPtr = com_tx_pdu_buf[pdu_id];
            pdu_info.SduLength  = com_config->txPduConfig[i].Dlc;

            /* Apply E2E protection before TX if configured */
            if (com_config->txPduConfig[i].E2eProtected == TRUE) {
                E2E_ConfigType e2e_cfg;
                e2e_cfg.DataId          = com_config->txPduConfig[i].E2eDataId;
                e2e_cfg.MaxDeltaCounter = 15u;
                e2e_cfg.DataLength      = (uint16)com_config->txPduConfig[i].Dlc;
                com_e2e_reuse_counter(pdu_id);
                (void)E2E_Protect(&e2e_cfg, &com_e2e_tx_state[pdu_id],
                                  pdu_info.SduDataPtr, pdu_info.SduLength);
            }

            SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();

            if (PduR_Transmit(pdu_id, &pdu_info) == E_OK) {
                SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();
                com_tx_pending[pdu_id] = FALSE;
                com_tx_send_count[pdu_id]++;
                com_tx_confirm_cnt[pdu_id] = 0u;  /* Reset TX confirmation counter */
                com_tx_ever_sent[pdu_id] = TRUE;
                /* Snapshot payload for change detection */
                {
                    uint8 k;
                    for (k = 0u; k < com_config->txPduConfig[i].Dlc; k++) {
                        com_tx_prev_buf[pdu_id][k] = com_tx_pdu_buf[pdu_id][k];
                    }
                }
                SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();
            } else {
                /* PduR_Transmit returned E_NOT_OK — could be FIFO full (transient)
                 * or driver stuck (persistent). Only flag as stuck after sustained failure. */
                com_tx_confirm_cnt[pdu_id] += com_main_period_ms;
                if (com_tx_confirm_cnt[pdu_id] >= COM_TX_CONFIRM_TIMEOUT_MS) {
                    g_dbg_com_tx_stuck[pdu_id]++;
                    com_tx_confirm_cnt[pdu_id] = 0u;  /* Reset to prevent counter overflow */
                }
            }
        } else {
            if (com_tx_pending[pdu_id] == TRUE) {
                g_dbg_com_tx_skip[pdu_id]++;  /* throttled — pending but not time yet */
            }
            SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();
        }
    }

    SchM_TimingStop(TIMING_ID_COM_MAIN_TX);
}

void Com_MainFunction_Rx(void)
{
    uint8 i;
    uint8 j;

    if ((com_initialized == FALSE) || (com_config == NULL_PTR)) {
        return;
    }

    /* RX deadline monitoring: for each configured RX PDU with a non-zero
     * timeout, increment the cycle counter. If the counter exceeds the
     * configured timeout, replace shadow buffer signals with initial
     * values (zero) — matches AUTOSAR ComRxDataTimeoutAction = REPLACE. */
    for (i = 0u; i < com_config->rxPduCount; i++) {
        PduIdType pdu_id   = com_config->rxPduConfig[i].PduId;
        uint16    timeout  = com_config->rxPduConfig[i].TimeoutMs;

        if ((pdu_id >= COM_MAX_PDUS) || (timeout == 0u)) {
            continue;
        }

        /* Start-up delay only for PDUs never received: peers may still be booting */
        if ((com_startup_delay_cnt < com_startup_delay_cycles) && (com_rx_seen[pdu_id] == FALSE)) {
            continue;
        }

        SchM_Enter_Com_COM_EXCLUSIVE_AREA_0();

        if (com_rx_timeout_cnt[pdu_id] < 0xFFFFu) {
            com_rx_timeout_cnt[pdu_id]++;
        }

        if ((com_rx_timeout_cnt[pdu_id] * com_main_period_ms) >= timeout) {
            /* Timeout: zero-fill the RX shadow buffers of this PDU (TX PDU ids overlap) */
            const Com_SignalConfigType* sig_table = (com_config->rxSignalConfig != NULL_PTR)
                ? com_config->rxSignalConfig : com_config->signalConfig;
            uint16 sig_count = (com_config->rxSignalConfig != NULL_PTR)
                ? com_config->rxSignalCount : (uint16)com_config->signalCount;
            uint16 k;
            for (k = 0u; k < sig_count; k++) {
                if (sig_table[k].PduId == pdu_id) {
                    if (com_rx_pdu_quality[pdu_id] == COM_SIGNAL_QUALITY_E2E_FAIL) {
                        com_apply_safe_value(&sig_table[k]);
                    } else {
                        com_clear_signal(&sig_table[k]);
                    }
                }
            }

            /* Also clear the PDU buffer */
            for (j = 0u; j < COM_PDU_SIZE; j++) {
                com_rx_pdu_buf[pdu_id][j] = 0u;
            }

            if (com_rx_pdu_quality[pdu_id] != COM_SIGNAL_QUALITY_E2E_FAIL) {
                com_rx_pdu_quality[pdu_id] = COM_SIGNAL_QUALITY_TIMED_OUT;
            }

            /* Write COMM_TIMEOUT to RTE if configured */
            if (com_config->rxPduConfig[i].CommStatusRteSignalId != COM_RTE_SIGNAL_NONE) {
                (void)Rte_Write(
                    (Rte_SignalIdType)com_config->rxPduConfig[i].CommStatusRteSignalId,
                    (uint32)COM_COMM_STATUS_TIMEOUT);
            }
        } else if (com_rx_pdu_quality[pdu_id] == COM_SIGNAL_QUALITY_FRESH) {
            /* Frame recently received — write COMM_OK */
            if (com_config->rxPduConfig[i].CommStatusRteSignalId != COM_RTE_SIGNAL_NONE) {
                (void)Rte_Write(
                    (Rte_SignalIdType)com_config->rxPduConfig[i].CommStatusRteSignalId,
                    (uint32)COM_COMM_STATUS_OK);
            }
        } else {
            /* E2E_FAIL quality — comm status handled by the E2E RX path
             * (MISRA 15.7) */
        }

        SchM_Exit_Com_COM_EXCLUSIVE_AREA_0();
    }
}
