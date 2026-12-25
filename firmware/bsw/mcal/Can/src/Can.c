/**
 * @file    Can.c
 * @brief   CAN MCAL driver implementation
 * @date    2026-02-21
 *
 * @details Platform-independent CAN driver logic. Hardware access is
 *          abstracted through Can_Hw_* functions (implemented per platform).
 *
 * @safety_req SWR-BSW-001, SWR-BSW-002, SWR-BSW-003, SWR-BSW-004, SWR-BSW-005
 * @traces_to  TSR-022, TSR-023, TSR-024, TSR-038, TSR-039
 *
 * @standard AUTOSAR_SWS_CANDriver, ISO 26262 Part 6
 * @copyright Taktflow Systems 2026
 */
#include "Can.h"
#include "SchM.h"
#include "Det.h"

/* ---- Internal State ---- */

static Can_StateType can_state = CAN_CS_UNINIT;
static uint8         can_controller_id = 0u;
static boolean       can_bus_off_active = FALSE;

/** Debug: total CAN RX frame counter (accessible from application) */
volatile uint32 g_can_rx_count = 0u;
/** Debug: last received CAN ID (for diagnostics) */
volatile uint32 g_can_rx_last_id = 0xFFFFFFFFu;
/** Debug: CAN TX busy (FIFO full) counter */
volatile uint32 g_can_tx_busy_count = 0u;
/** Debug: TX queue high watermark */
volatile uint32 g_can_tx_queue_hwm = 0u;

/* ---- Transmit path: what waits in software, what the hardware holds ---- */

#define CAN_TX_SLOTS  32u  /**< identifiers that can wait, and places that are followed */
#define CAN_TX_QUEUE  32u  /**< frames of CAN_HTH_QUEUED that can wait */
#define CAN_TX_PER_ID 16u  /**< of one identifier, so that one kind of answer cannot fill the queue */
#define CAN_TX_ORDERED_PLACES 4u  /**< places of one identifier where the hardware keeps the order */

typedef struct {
    Can_IdType id;
    uint8      data[CAN_MAX_DLC];
    uint8      dlc;
    uint8      hth;
    boolean    used;
    boolean    aborting;   /**< only for a place: an abort was asked */
} Can_TxFrame;

static Can_TxFrame can_tx_latest[CAN_TX_SLOTS];  /* one per identifier, newest data wins */
static Can_TxFrame can_tx_queue[CAN_TX_QUEUE];   /* answers and events, oldest first; the order holds per identifier */
static uint8       can_tx_queue_count = 0u;
static Can_TxFrame can_tx_place[CAN_TX_SLOTS];   /* copy of each frame the hardware holds */

/** Debug: CAN RX counter for specific ID 0x012 (heartbeat trace) */
volatile uint32 g_can_rx_012_count = 0u;
/** Debug: CAN RX counter for specific ID 0x011 (FZC heartbeat trace) */
volatile uint32 g_can_rx_011_count = 0u;

/* ---- Transmit path helpers (caller holds the exclusive area) ---- */

static Can_TxFrame* can_tx_find(Can_TxFrame* table, Can_IdType id)
{
    uint8 i;
    for (i = 0u; i < CAN_TX_SLOTS; i++) {
        if ((table[i].used == TRUE) && (table[i].id == id)) {
            return &table[i];
        }
    }
    return NULL_PTR;
}

static Can_TxFrame* can_tx_free(Can_TxFrame* table)
{
    uint8 i;
    for (i = 0u; i < CAN_TX_SLOTS; i++) {
        if (table[i].used == FALSE) {
            return &table[i];
        }
    }
    return NULL_PTR;
}

static void can_tx_clear(Can_TxFrame* table)
{
    uint8 i;
    for (i = 0u; i < CAN_TX_SLOTS; i++) {
        table[i].used = FALSE;
    }
}

static uint8 can_tx_queued(Can_IdType id)
{
    uint8 i;
    uint8 n = 0u;
    for (i = 0u; i < can_tx_queue_count; i++) {
        n += (can_tx_queue[i].id == id) ? 1u : 0u;
    }
    return n;
}

static uint8 can_tx_placed(Can_IdType id)
{
    uint8 i;
    uint8 n = 0u;
    for (i = 0u; i < CAN_TX_SLOTS; i++) {
        n += ((can_tx_place[i].used == TRUE) && (can_tx_place[i].id == id)) ? 1u : 0u;
    }
    return n;
}

/* An aborted frame waits again, unless newer data for its identifier already does */
static void can_tx_put_back(const Can_TxFrame* frame)
{
    if (frame->hth == CAN_HTH_QUEUED) {
        if (can_tx_queue_count < CAN_TX_QUEUE) {
            uint8 i;
            for (i = can_tx_queue_count; i > 0u; i--) {
                can_tx_queue[i] = can_tx_queue[i - 1u];
            }
            can_tx_queue[0] = *frame;  /* the oldest of its identifier */
            can_tx_queue_count++;
        } else {
            g_can_tx_busy_count++;
        }
    } else if (can_tx_find(can_tx_latest, frame->id) == NULL_PTR) {
        Can_TxFrame* slot = can_tx_free(can_tx_latest);
        if (slot != NULL_PTR) {
            *slot = *frame;
            slot->used = TRUE;  /* frame is a freed place */
        } else {
            g_can_tx_busy_count++;
        }
    } else {
        /* newer data waits */
    }
}

static void can_tx_reap(void)
{
    Can_IdType id;
    boolean sent;

    while (Can_Hw_TxDone(&id, &sent) == TRUE) {
        Can_TxFrame* place = can_tx_find(can_tx_place, id);
        if (place != NULL_PTR) {
            place->used = FALSE;
            if (sent == FALSE) {
                can_tx_put_back(place);
            }
        }
    }
}

/* One place is kept for safety frames */
static boolean can_tx_room(uint8 hth, uint8 busy, uint8 busy_other)
{
    uint8 places = Can_Hw_TxPlaces();
    return ((busy < places) && ((hth == CAN_HTH_SAFETY) || (busy_other < (uint8)(places - 1u)))) ? TRUE : FALSE;
}

/* A queued frame is next only if no older one of its identifier waits */
static boolean can_tx_oldest(uint8 index)
{
    uint8 i;
    for (i = 0u; i < index; i++) {
        if (can_tx_queue[i].id == can_tx_queue[index].id) {
            return FALSE;
        }
    }
    return TRUE;
}

/* The waiting frame with the lowest identifier that may go; with_room: only one that fits */
static Can_TxFrame* can_tx_next(boolean with_room, uint8 busy, uint8 busy_other)
{
    Can_TxFrame* best = NULL_PTR;
    uint8 i;

    for (i = 0u; i < (uint8)(CAN_TX_SLOTS + can_tx_queue_count); i++) {
        Can_TxFrame* frame;
        uint8 limit = 1u;  /* one frame per identifier in the hardware keeps their order */
        if (i < CAN_TX_SLOTS) {
            frame = &can_tx_latest[i];
            if (frame->used == FALSE) {
                continue;
            }
        } else {
            frame = &can_tx_queue[i - CAN_TX_SLOTS];
            if (can_tx_oldest((uint8)(i - CAN_TX_SLOTS)) == FALSE) {
                continue;
            }
            if (Can_Hw_TxKeepsOrder() == TRUE) {
                limit = CAN_TX_ORDERED_PLACES;
            }
        }
        if ((can_tx_placed(frame->id) >= limit) ||
            ((with_room == TRUE) && (can_tx_room(frame->hth, busy, busy_other) == FALSE))) {
            continue;
        }
        if ((best == NULL_PTR) || (frame->id < best->id)) {
            best = frame;
        }
    }
    return best;
}

/* A frame that waits and outranks one in a full hardware takes its place, as the bus would want it */
static void can_tx_abort_for(const Can_TxFrame* frame, uint8 busy)
{
    Can_TxFrame* worst = NULL_PTR;
    boolean other_only = (busy < Can_Hw_TxPlaces()) ? TRUE : FALSE;
    uint8 i;

    for (i = 0u; i < CAN_TX_SLOTS; i++) {
        Can_TxFrame* place = &can_tx_place[i];
        if (place->used == FALSE) {
            continue;
        }
        if (place->aborting == TRUE) {
            return;  /* one at a time */
        }
        if (((other_only == FALSE) || (place->hth != CAN_HTH_SAFETY)) && (place->id > frame->id) &&
            ((worst == NULL_PTR) || (place->id > worst->id))) {
            worst = place;
        }
    }
    if (worst != NULL_PTR) {
        worst->aborting = TRUE;
        Can_Hw_TxAbort(worst->id);
    }
}

static void can_tx_pump(void)
{
    for (;;) {
        uint8 busy = 0u;
        uint8 busy_other = 0u;
        uint8 i;
        Can_TxFrame* next;
        Can_TxFrame* place;

        can_tx_reap();
        for (i = 0u; i < CAN_TX_SLOTS; i++) {
            if (can_tx_place[i].used == TRUE) {
                busy++;
                if (can_tx_place[i].hth != CAN_HTH_SAFETY) {
                    busy_other++;
                }
            }
        }

        next = can_tx_next(TRUE, busy, busy_other);
        place = can_tx_free(can_tx_place);
        if ((next == NULL_PTR) || (place == NULL_PTR)) {
            next = can_tx_next(FALSE, busy, busy_other);
            if (next != NULL_PTR) {
                can_tx_abort_for(next, busy);
            }
            return;
        }
        if (Can_Hw_Transmit(next->id, next->data, next->dlc) != E_OK) {
            return;  /* try again next call */
        }
        *place = *next;
        place->used = TRUE;
        place->aborting = FALSE;
        if (next->hth == CAN_HTH_QUEUED) {
            for (i = (uint8)(next - can_tx_queue); (uint8)(i + 1u) < can_tx_queue_count; i++) {
                can_tx_queue[i] = can_tx_queue[i + 1u];
            }
            can_tx_queue_count--;
        } else {
            next->used = FALSE;
        }
    }
}

/* ---- API Implementation ---- */

void Can_Init(const Can_ConfigType* ConfigPtr)
{
    if (ConfigPtr == NULL_PTR) {
        Det_ReportError(DET_MODULE_CAN, 0u, CAN_API_INIT, DET_E_PARAM_POINTER);
        can_state = CAN_CS_UNINIT;
        return;
    }

    can_controller_id = ConfigPtr->controllerId;

    if (Can_Hw_Init(ConfigPtr->baudrate) != E_OK) {
        can_state = CAN_CS_UNINIT;
        return;
    }

    can_tx_clear(can_tx_latest);
    can_tx_clear(can_tx_place);
    can_tx_queue_count = 0u;
    can_bus_off_active = FALSE;
    can_state = CAN_CS_STOPPED;
}

void Can_DeInit(void)
{
    Can_Hw_Stop();

    SchM_Enter_Can_CAN_EXCLUSIVE_AREA_0();
    can_state = CAN_CS_UNINIT;
    can_bus_off_active = FALSE;
    SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
}

Std_ReturnType Can_SetControllerMode(uint8 Controller, Can_StateType Mode)
{
    (void)Controller;

    if (can_state == CAN_CS_UNINIT) {
        Det_ReportError(DET_MODULE_CAN, 0u, CAN_API_SET_CONTROLLER_MODE, DET_E_UNINIT);
        return E_NOT_OK;
    }

    SchM_Enter_Can_CAN_EXCLUSIVE_AREA_0();

    switch (Mode) {
    case CAN_CS_STARTED:
        if (can_state == CAN_CS_STOPPED) {
            Can_Hw_Start();
            can_tx_clear(can_tx_place);  /* a stopped controller holds nothing */
            can_state = CAN_CS_STARTED;
            can_bus_off_active = FALSE;  /* a further bus-off is reported again */
            SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
            return E_OK;
        }
        break;

    case CAN_CS_STOPPED:
        if (can_state == CAN_CS_STARTED) {
            Can_Hw_Stop();
            can_state = CAN_CS_STOPPED;
            SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
            return E_OK;
        }
        break;

    default:
        break;
    }

    SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
    return E_NOT_OK;
}

Can_StateType Can_GetControllerMode(uint8 Controller)
{
    (void)Controller;
    return can_state;
}

Can_ReturnType Can_Write(uint8 Hth, const Can_PduType* PduInfo)
{
    /* Must be in STARTED mode */
    if (can_state != CAN_CS_STARTED) {
        Det_ReportError(DET_MODULE_CAN, 0u, CAN_API_WRITE, DET_E_UNINIT);
        return CAN_NOT_OK;
    }

    /* Validate parameters */
    if (PduInfo == NULL_PTR) {
        Det_ReportError(DET_MODULE_CAN, 0u, CAN_API_WRITE, DET_E_PARAM_POINTER);
        return CAN_NOT_OK;
    }

    if (PduInfo->length > CAN_MAX_DLC) {
        Det_ReportError(DET_MODULE_CAN, 0u, CAN_API_WRITE, DET_E_PARAM_VALUE);
        return CAN_NOT_OK;
    }

    if ((PduInfo->sdu == NULL_PTR) && (PduInfo->length > 0u)) {
        Det_ReportError(DET_MODULE_CAN, 0u, CAN_API_WRITE, DET_E_PARAM_POINTER);
        return CAN_NOT_OK;
    }

    Can_ReturnType result = CAN_OK;
    Can_TxFrame* slot = NULL_PTR;
    uint8 j;

    SchM_Enter_Can_CAN_EXCLUSIVE_AREA_0();

    if (Hth == CAN_HTH_QUEUED) {
        if ((can_tx_queue_count < CAN_TX_QUEUE) && (can_tx_queued(PduInfo->id) < CAN_TX_PER_ID)) {
            slot = &can_tx_queue[can_tx_queue_count];
            can_tx_queue_count++;
            if (can_tx_queue_count > g_can_tx_queue_hwm) {
                g_can_tx_queue_hwm = can_tx_queue_count;
            }
        }
    } else {
        slot = can_tx_find(can_tx_latest, PduInfo->id);
        if (slot == NULL_PTR) {
            slot = can_tx_free(can_tx_latest);
        }
    }

    if (slot == NULL_PTR) {
        g_can_tx_busy_count++;
        result = CAN_BUSY;
    } else {
        slot->id   = PduInfo->id;
        slot->dlc  = PduInfo->length;
        slot->hth  = Hth;
        slot->used = TRUE;
        for (j = 0u; j < PduInfo->length; j++) {
            slot->data[j] = PduInfo->sdu[j];
        }
        can_tx_pump();
    }

    SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
    return result;
}

boolean Can_CancelPending(Can_IdType CanId)
{
    boolean removed = FALSE;
    Can_TxFrame* slot;

    SchM_Enter_Can_CAN_EXCLUSIVE_AREA_0();
    slot = can_tx_find(can_tx_latest, CanId);
    if (slot != NULL_PTR) {
        slot->used = FALSE;
        removed = TRUE;
    }
    SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
    return removed;
}

void Can_MainFunction_Write(void)
{
    if (can_state != CAN_CS_STARTED) {
        return;
    }

    SchM_Enter_Can_CAN_EXCLUSIVE_AREA_0();
    can_tx_pump();
    SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
}

void Can_MainFunction_Read(void)
{
    Can_IdType rx_id;
    uint8      rx_data[CAN_MAX_DLC];
    uint8      rx_dlc;
    uint16     msg_count = 0u;

    if (can_state != CAN_CS_STARTED) {
        return;
    }

    /* Process all pending messages, up to CAN_MAX_RX_PER_CALL */
    while (msg_count < CAN_MAX_RX_PER_CALL) {
        SchM_Enter_Can_CAN_EXCLUSIVE_AREA_0();
        boolean received = Can_Hw_Receive(&rx_id, rx_data, &rx_dlc);
        SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();

        if (received != TRUE) {
            break;
        }
        g_can_rx_count++;
        g_can_rx_last_id = (uint32)rx_id;
        if (rx_id == (Can_IdType)0x012u) { g_can_rx_012_count++; }
        if (rx_id == (Can_IdType)0x011u) { g_can_rx_011_count++; }
        CanIf_RxIndication(rx_id, rx_data, rx_dlc);
        msg_count++;
    }
}

void Can_MainFunction_BusOff(void)
{
    if (can_state != CAN_CS_STARTED) {
        return;
    }

    if (Can_Hw_IsBusOff() == TRUE) {
        SchM_Enter_Can_CAN_EXCLUSIVE_AREA_0();
        if (can_bus_off_active == FALSE) {
            can_bus_off_active = TRUE;
            SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
            CanIf_ControllerBusOff(can_controller_id);
        } else {
            SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
        }
    } else {
        SchM_Enter_Can_CAN_EXCLUSIVE_AREA_0();
        if (can_bus_off_active == TRUE) {
            can_bus_off_active = FALSE;
            /* Recovery complete — controller remains in STARTED */
        }
        SchM_Exit_Can_CAN_EXCLUSIVE_AREA_0();
    }
}

Std_ReturnType Can_GetErrorCounters(uint8 Controller, uint8* tec, uint8* rec)
{
    (void)Controller;

    if ((tec == NULL_PTR) || (rec == NULL_PTR)) {
        Det_ReportError(DET_MODULE_CAN, 0u, CAN_API_GET_ERROR_COUNTERS, DET_E_PARAM_POINTER);
        return E_NOT_OK;
    }

    Can_Hw_GetErrorCounters(tec, rec);
    return E_OK;
}

Std_ReturnType Can_GetControllerErrorState(uint8 ControllerId, uint8* ErrorStatePtr)
{
    (void)ControllerId;

    if (ErrorStatePtr == NULL_PTR) {
        Det_ReportError(DET_MODULE_CAN, 0u, CAN_API_GET_ERROR_STATE, DET_E_PARAM_POINTER);
        return E_NOT_OK;
    }

    /* 0 = CAN_ERRORSTATE_ACTIVE (normal operation) */
    *ErrorStatePtr = Can_Hw_IsBusOff() ? 2u : 0u;
    return E_OK;
}
