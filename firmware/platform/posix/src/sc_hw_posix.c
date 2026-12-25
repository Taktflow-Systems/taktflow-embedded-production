/**
 * @file    sc_hw_posix.c
 * @brief   POSIX hardware stubs for SC (Safety Controller) SIL simulation
 * @date    2026-02-23
 *
 * @details Implements all hardware externs used across SC source files:
 *          - HALCoGen system/GIO/RTI stubs (from sc_main.c)
 *          - DCAN1 register stubs with SocketCAN backend (from sc_can.c)
 *          - Self-test hardware stubs (from sc_selftest.c)
 *          - ESM error signaling stubs (from sc_esm.c)
 *
 *          The SC is a TMS570 bare-metal controller — no AUTOSAR BSW.
 *          It uses its own sc_types.h for type definitions.
 *
 *          The DCAN1 mailbox→CAN ID mapping enables the SC to receive
 *          CAN frames from vcan0 via SocketCAN, filtered to match the
 *          6 mailboxes defined in Sc_Hw_Cfg.h.
 *
 * @safety_req N/A — SIL simulation only, not for production
 * @copyright Taktflow Systems 2026
 */

#include "sc_types.h"
#include "Sc_Hw_Cfg.h"

#ifndef PLATFORM_POSIX_TEST
#include <sys/socket.h>
#include <sys/ioctl.h>
#include <net/if.h>
#ifndef PLATFORM_QNX
#include <linux/can.h>
#include <linux/can/raw.h>
#endif
#include <unistd.h>
#include <fcntl.h>
#include <string.h>
#include <stdlib.h>
#include <time.h>
#include <stdio.h>

/* SIL time service (Sil_Time.c). Sil_Time.h cannot be included: Platform_Types.h clashes with sc_types.h */
extern void   Sil_Time_Init(void);
extern void   Sil_Time_Sleep(uint32 period_us);
extern uint32 Sil_Time_GetTickUs(void);
#endif

/* ==================================================================
 * Module state
 * ================================================================== */

/** GIO pin state array (2 ports x 8 pins) */
static uint8 gio_pin_state[2u][8u];
static uint8 gio_pin_dir[2u][8u];

/** RTI tick period in virtual microseconds (SIL_TIME_SCALE aware) */
#define SC_RTI_PERIOD_US  10000u

/** RTI tick tracking: virtual time of the last tick boundary */
#ifndef PLATFORM_POSIX_TEST
static uint32 rti_last_tick_us;
#endif
static boolean rti_running = FALSE;

/** SocketCAN file descriptor for DCAN1 simulation */
static int dcan_fd = -1;

/** DCAN init tracking */
static boolean dcan_initialized = FALSE;

/** Mailbox → CAN ID mapping (SC receives on these 6 IDs) */
static const uint32 mb_can_id[6u] = {
    SC_CAN_ID_ESTOP,           /* MB0 = 0x001 */
    SC_CAN_ID_CVC_HB,          /* MB1 = 0x010 */
    SC_CAN_ID_FZC_HB,          /* MB2 = 0x011 */
    SC_CAN_ID_RZC_HB,          /* MB3 = 0x012 */
    SC_CAN_ID_VEHICLE_STATE,   /* MB4 = 0x100 */
    SC_CAN_ID_MOTOR_CURRENT    /* MB5 = 0x301 */
};

#ifndef PLATFORM_POSIX_TEST
/* Frames kept per mailbox: a late simulated SC gets them in order, as a target that polls between them */
#define SC_RX_FIFO_DEPTH  4u

/** One received frame waiting to be read */
typedef struct {
    uint8 data[8];
    uint8 dlc;
    boolean valid;
} sc_rx_slot_t;

/** Per-mailbox RX buffer, oldest first */
static sc_rx_slot_t rx_fifo[6u][SC_RX_FIFO_DEPTH];

#ifdef PLATFORM_HIL
/** UDS request mailbox: newest frame, kept until read */
static sc_rx_slot_t diag_slot;
#endif
#endif

/* ==================================================================
 * HALCoGen system stubs (from sc_main.c:35-56)
 * ================================================================== */

/**
 * @brief  Initialize system clocks (PLL to 300 MHz) — no-op on POSIX
 */
void systemInit(void)
{
    /* POSIX: no PLL configuration needed */
}

/**
 * @brief  Initialize GIO module — zero all pin states
 */
void gioInit(void)
{
    uint8 p;
    uint8 i;
    for (p = 0u; p < 2u; p++) {
        for (i = 0u; i < 8u; i++) {
            gio_pin_state[p][i] = 0u;
            gio_pin_dir[p][i]   = 0u;
        }
    }
}

/**
 * @brief  Initialize RTI timer for 10ms tick — record start time
 */
void rtiInit(void)
{
#ifndef PLATFORM_POSIX_TEST
    Sil_Time_Init();
    rti_last_tick_us = Sil_Time_GetTickUs();
#endif
}

/**
 * @brief  Start RTI counter
 */
void rtiStartCounter(void)
{
    rti_running = TRUE;
#ifndef PLATFORM_POSIX_TEST
    rti_last_tick_us = Sil_Time_GetTickUs();
#endif
}

/**
 * @brief  Check if RTI tick flag is set (10ms of virtual time elapsed)
 *
 * Sleeps until the next tick boundary when none is due, so the main loop
 * does not burn a CPU core by polling.
 *
 * @return TRUE if 10ms has elapsed since the last tick boundary
 */
boolean rtiIsTickPending(void)
{
    if (rti_running == FALSE) {
        return FALSE;
    }

#ifndef PLATFORM_POSIX_TEST
    uint32 elapsed_us = Sil_Time_GetTickUs() - rti_last_tick_us;

    if (elapsed_us >= SC_RTI_PERIOD_US) {
        return TRUE;
    }
    Sil_Time_Sleep(SC_RTI_PERIOD_US - elapsed_us);
#endif

    return FALSE;
}

/**
 * @brief  Clear RTI tick flag — advance by whole periods so the tick does not drift
 * @note   As on the RTI compare unit, missed periods leave one pending flag, not a burst.
 */
void rtiClearTick(void)
{
#ifndef PLATFORM_POSIX_TEST
    uint32 elapsed_us = Sil_Time_GetTickUs() - rti_last_tick_us;

    rti_last_tick_us += elapsed_us - (elapsed_us % SC_RTI_PERIOD_US);
#endif
}

/**
 * @brief  Set GIO pin direction
 * @param  port       Port number (0=A, 1=B)
 * @param  pin        Pin number within port
 * @param  direction  0=input, 1=output
 */
void gioSetDirection(uint8 port, uint8 pin, uint8 direction)
{
    if ((port < 2u) && (pin < 8u)) {
        gio_pin_dir[port][pin] = direction;
    }
}

/**
 * @brief  Set GIO pin value
 * @param  port   Port number (0=A, 1=B)
 * @param  pin    Pin number within port
 * @param  value  0=low, 1=high
 */
void gioSetBit(uint8 port, uint8 pin, uint8 value)
{
    if ((port < 2u) && (pin < 8u)) {
        gio_pin_state[port][pin] = value;
    }
}

/**
 * @brief  Get GIO pin value (readback)
 * @param  port  Port number (0=A, 1=B)
 * @param  pin   Pin number within port
 * @return Pin value (0 or 1)
 */
uint8 gioGetBit(uint8 port, uint8 pin)
{
    if ((port < 2u) && (pin < 8u)) {
        return gio_pin_state[port][pin];
    }
    return 0u;
}

/* ==================================================================
 * DCAN1 register stubs with SocketCAN backend (from sc_can.c:20-22)
 * ================================================================== */

/**
 * @brief  Helper: initialize SocketCAN socket for SC
 */
static void sc_posix_can_init(void)
{
#ifndef PLATFORM_POSIX_TEST
    if (dcan_fd >= 0) {
        return; /* Already initialized */
    }

    const char* iface = getenv("CAN_INTERFACE");
    if (iface == NULL) {
        iface = "vcan0";
    }

    int fd = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    if (fd < 0) {
        return;
    }

    struct ifreq ifr;
    memset(&ifr, 0, sizeof(ifr));
    strncpy(ifr.ifr_name, iface, sizeof(ifr.ifr_name) - 1u);
    ifr.ifr_name[sizeof(ifr.ifr_name) - 1u] = '\0';

    if (ioctl(fd, SIOCGIFINDEX, &ifr) < 0) {
        close(fd);
        return;
    }

    struct sockaddr_can addr;
    memset(&addr, 0, sizeof(addr));
    addr.can_family  = AF_CAN;
    addr.can_ifindex = ifr.ifr_ifindex;

    if (bind(fd, (struct sockaddr*)&addr, sizeof(addr)) < 0) {
        close(fd);
        return;
    }

    /* Set non-blocking mode */
    int flags = fcntl(fd, F_GETFL, 0);
    fcntl(fd, F_SETFL, flags | O_NONBLOCK);

    /* Increase receive buffer to 4MB — default ~32KB overflows at 1400 msg/s,
     * causing heartbeat frames (20/s) to be dropped. */
    {
        int rcvbuf = 4194304;  /* 4MB */
        setsockopt(fd, SOL_SOCKET, SO_RCVBUFFORCE, &rcvbuf, sizeof(rcvbuf));
    }

    dcan_fd = fd;
#endif
}

#ifndef PLATFORM_POSIX_TEST
static void sc_slot_store(sc_rx_slot_t* slot, const struct can_frame* frame)
{
    uint8 j;
    uint8 rx_dlc = frame->can_dlc;

    if (rx_dlc > 8u) {
        rx_dlc = 8u;
    }
    for (j = 0u; j < rx_dlc; j++) {
        slot->data[j] = frame->data[j];
    }
    slot->dlc   = rx_dlc;
    slot->valid = TRUE;
}

static boolean sc_slot_take(sc_rx_slot_t* slot, uint8* data, uint8* dlc)
{
    uint8 i;

    if (slot->valid == FALSE) {
        return FALSE;
    }
    for (i = 0u; i < slot->dlc; i++) {
        data[i] = slot->data[i];
    }
    *dlc = slot->dlc;
    slot->valid = FALSE;
    return TRUE;
}

/* Append to a mailbox; when it is full the oldest frame goes, the newest data survives */
static void sc_fifo_store(sc_rx_slot_t* fifo, const struct can_frame* frame)
{
    uint8 i = 0u;

    while ((i < SC_RX_FIFO_DEPTH) && (fifo[i].valid == TRUE)) {
        i++;
    }
    if (i == SC_RX_FIFO_DEPTH) {
        for (i = 1u; i < SC_RX_FIFO_DEPTH; i++) {
            fifo[i - 1u] = fifo[i];
        }
        i = SC_RX_FIFO_DEPTH - 1u;
    }
    sc_slot_store(&fifo[i], frame);
}

static boolean sc_fifo_take(sc_rx_slot_t* fifo, uint8* data, uint8* dlc)
{
    uint8 i;

    if (sc_slot_take(&fifo[0], data, dlc) == FALSE) {
        return FALSE;
    }
    for (i = 1u; i < SC_RX_FIFO_DEPTH; i++) {
        fifo[i - 1u] = fifo[i];
    }
    fifo[SC_RX_FIFO_DEPTH - 1u].valid = FALSE;
    return TRUE;
}
#endif

/**
 * @brief  Read DCAN1 register (POSIX: return simulated values)
 * @param  offset  Register offset
 * @return Register value (0 = no errors for error status)
 */
uint32 dcan1_reg_read(uint32 offset)
{
    /* DCAN_ES_OFFSET: return 0 = no errors, no bus-off */
    (void)offset;
    return 0u;
}

/**
 * @brief  Write DCAN1 register (POSIX: track init state)
 * @param  offset  Register offset
 * @param  value   Value to write
 */
void dcan1_reg_write(uint32 offset, uint32 value)
{
    (void)offset;
    (void)value;

    /* On exit-init (CTL offset write with Init bit cleared), open SocketCAN */
    if ((offset == 0x00u) && ((value & 0x01u) == 0u)) {
        dcan_initialized = TRUE;
        sc_posix_can_init();
    }
}

/**
 * @brief  Configure DCAN1 mailboxes (POSIX: no-op, filtering done in SW)
 */
void dcan1_setup_mailboxes(void)
{
    /* SocketCAN filtering is done in dcan1_get_mailbox_data */
}

/**
 * @brief  Read CAN data from mailbox (POSIX: SocketCAN non-blocking read)
 *
 * Reads frames from SocketCAN, filters by CAN ID using the SC mailbox
 * mapping. If the received CAN ID matches the requested mailbox, copies
 * data and returns TRUE.
 *
 * @param  mbIndex  Mailbox index (0-based, 0-5)
 * @param  data     Output buffer (minimum 8 bytes)
 * @param  dlc      Output: data length code
 * @return TRUE if valid data available for this mailbox, FALSE otherwise
 */
boolean dcan1_get_mailbox_data(uint8 mbIndex, uint8* data, uint8* dlc)
{
#ifndef PLATFORM_POSIX_TEST
    if (dcan_fd < 0) {
        return FALSE;
    }
    if (mbIndex >= 6u) {
        return FALSE;
    }
    if ((data == NULL) || (dlc == NULL)) {
        return FALSE;
    }

    /* Drain the socket into the mailbox buffers: frames of other mailboxes are kept, not discarded */
    {
        struct can_frame frame;
        uint8 s;
        int max_reads = 4096;  /* drain aggressively — 1400 msg/s × 10ms = ~14 frames, but buffer backlog can be thousands */

        while (max_reads > 0) {
            max_reads--;
            ssize_t nbytes = recv(dcan_fd, &frame, sizeof(frame), MSG_DONTWAIT);
            if (nbytes <= 0) {
                break;
            }

            uint32 rx_id = frame.can_id & 0x7FFu;

#ifdef PLATFORM_HIL
            if (rx_id == SC_CAN_ID_UDS_REQUEST) {
                sc_slot_store(&diag_slot, &frame);
                continue;
            }
#endif

            /* Software filter — skip IDs not in our mailbox list.
             * This is critical on busy buses (1400 msg/s) where
             * heartbeats (20/s) would be drowned out. */
            boolean id_match = FALSE;
            for (s = 0u; s < 6u; s++) {
                if (rx_id == mb_can_id[s]) {
                    id_match = TRUE;
                    break;
                }
            }
            if (id_match == FALSE) {
                continue;  /* Skip irrelevant frame */
            }

#ifdef SIL_DIAG
            {
                static uint32 sc_rx_count = 0u;
                sc_rx_count++;
                if (sc_rx_count <= 10u || (sc_rx_count % 1000u == 0u)) {
                    fprintf(stderr, "[SC_CAN] rx_id=0x%03X fd=%d cnt=%u\n",
                            (unsigned)rx_id, dcan_fd, (unsigned)sc_rx_count);
                }
            }
#endif
            for (s = 0u; s < 6u; s++) {
                if (rx_id == mb_can_id[s]) {
                    sc_fifo_store(rx_fifo[s], &frame);
                    break;
                }
            }
        }
    }

    return sc_fifo_take(rx_fifo[mbIndex], data, dlc);
#else
    (void)mbIndex;
    (void)data;
    (void)dlc;
    return FALSE;
#endif
}

/**
 * @brief  Read the UDS request mailbox (mailbox 8, configured in HIL builds only)
 * @param  data  Output buffer (minimum 8 bytes)
 * @param  dlc   Output: data length code
 * @return TRUE once for the newest unread request frame
 */
boolean dcan1_get_diag_request(uint8* data, uint8* dlc)
{
#if defined(PLATFORM_HIL) && !defined(PLATFORM_POSIX_TEST)
    if ((data == NULL) || (dlc == NULL)) {
        return FALSE;
    }
    return sc_slot_take(&diag_slot, data, dlc);
#else
    (void)data;
    (void)dlc;
    return FALSE;
#endif
}

/* ==================================================================
 * CAN TX — send a frame on SocketCAN (SIL relay broadcast)
 * ================================================================== */

/**
 * @brief  Send a CAN frame on SocketCAN
 * @param  can_id  11-bit standard CAN ID
 * @param  data    Payload buffer
 * @param  dlc     Data length code (0-8)
 */
void sc_posix_can_send(uint32 can_id, const uint8 *data, uint8 dlc)
{
#ifndef PLATFORM_POSIX_TEST
    struct can_frame frame;
    uint8 i;

    if (dcan_fd < 0) {
        sc_posix_can_init();
        if (dcan_fd < 0) {
            return;
        }
    }
    if ((data == NULL) || (dlc > 8u)) {
        return;
    }

    memset(&frame, 0, sizeof(frame));
    frame.can_id  = can_id & 0x7FFu;
    frame.can_dlc = dlc;
    for (i = 0u; i < dlc; i++) {
        frame.data[i] = data[i];
    }

    if (write(dcan_fd, &frame, sizeof(frame)) < 0) {
        /* Best-effort SIL broadcast — log failure but don't abort */
    }
#else
    (void)can_id;
    (void)data;
    (void)dlc;
#endif
}

/**
 * @brief  Transmit a CAN frame on DCAN1 via SocketCAN
 *
 * Mailbox SC_MB_TX_STATUS sends SC_Status (0x013); in HIL builds
 * SC_MB_TX_UDS_RESPONSE sends the diagnostic response (0x7EB).
 *
 * @param  mbIndex  TX mailbox index
 * @param  data     Payload bytes (non-NULL, length >= dlc)
 * @param  dlc      Data length code (0-8)
 * @note   SWR-SC-030: SC_Status broadcast (SIL implementation).
 */
void dcan1_transmit(uint8 mbIndex, const uint8* data, uint8 dlc)
{
    if (mbIndex == SC_MB_TX_STATUS) {
        sc_posix_can_send(SC_CAN_ID_RELAY_STATUS, data, dlc);
    }
#ifdef PLATFORM_HIL
    if (mbIndex == SC_MB_TX_UDS_RESPONSE) {
        sc_posix_can_send(SC_CAN_ID_UDS_RESPONSE, data, dlc);
    }
#endif
}

/* ==================================================================
 * Self-test hardware stubs (from sc_selftest.c:20-30)
 * ================================================================== */

/**
 * @brief  Lockstep CPU BIST — always passes in SIL
 * @return TRUE
 */
/* The simulation states a reset that is no power cycle; nothing said means power-on */
static boolean sc_posix_is_power_on_text(const char* text)
{
    return ((text[0] == '\0') || (strncmp(text, "power-on", 8u) == 0)) ? TRUE : FALSE;
}

boolean hw_reset_is_power_on(void)
{
    const char* cause = getenv("SC_RESET_CAUSE");
    const char* path  = getenv("SC_RESET_CAUSE_FILE");
    char line[32] = { 0 };
    FILE* file;

    if (cause != NULL) {
        return sc_posix_is_power_on_text(cause);
    }
    file = (path != NULL) ? fopen(path, "r") : NULL;
    if (file != NULL) {
        if (fgets(line, (int)sizeof(line), file) == NULL) {
            line[0] = '\0';
        }
        (void)fclose(file);
    }
    return sc_posix_is_power_on_text(line);
}

boolean hw_lockstep_bist(void)
{
    return TRUE;
}

/**
 * @brief  RAM pattern BIST — always passes in SIL
 * @return TRUE
 */
boolean hw_ram_pbist(void)
{
    return TRUE;
}

/**
 * @brief  Flash CRC integrity check — always passes in SIL
 * @return TRUE
 */
boolean hw_flash_crc_check(void)
{
    return TRUE;
}

/**
 * @brief  DCAN loopback test — always passes in SIL
 * @return TRUE
 */
boolean hw_dcan_loopback_test(void)
{
    return TRUE;
}

/**
 * @brief  GPIO readback test — always passes in SIL
 * @return TRUE
 */
boolean hw_gpio_readback_test(void)
{
    return TRUE;
}

/**
 * @brief  LED lamp test — always passes in SIL
 * @return TRUE
 */
boolean hw_lamp_test(void)
{
    return TRUE;
}

/**
 * @brief  Watchdog test — always passes in SIL
 * @return TRUE
 */
boolean hw_watchdog_test(void)
{
    return TRUE;
}

/**
 * @brief  Flash CRC incremental (runtime) — always passes in SIL
 * @return TRUE
 */
boolean hw_flash_crc_incremental(void)
{
    return TRUE;
}

/**
 * @brief  DCAN error check (runtime) — always passes in SIL
 * @return TRUE
 */
boolean hw_dcan_error_check(void)
{
    return TRUE;
}

/* ==================================================================
 * ESM (Error Signaling Module) stubs (from sc_esm.c:25-27)
 * ================================================================== */

/**
 * @brief  Enable ESM group 1 channel — no-op on POSIX
 * @param  channel  ESM channel number
 */
void esm_enable_group1_channel(uint8 channel)
{
    (void)channel;
}

/**
 * @brief  Clear ESM flag — no-op on POSIX
 * @param  group    ESM group (1 or 2)
 * @param  channel  ESM channel
 */
void esm_clear_flag(uint8 group, uint8 channel)
{
    (void)group;
    (void)channel;
}

/**
 * @brief  Check if ESM flag is set — always FALSE in SIL (no errors)
 * @param  group    ESM group (1 or 2)
 * @param  channel  ESM channel
 * @return FALSE (no ESM errors in simulation)
 */
boolean esm_is_flag_set(uint8 group, uint8 channel)
{
    (void)group;
    (void)channel;
    return FALSE;
}

/* ==================================================================
 * Debug stubs — no-op on POSIX (no UART, no user LEDs, no MMIO)
 * ================================================================== */

void canInit(void) { }

void sc_sci_init(void) { }

void sc_sci_puts(const char* str) { (void)str; }

void sc_sci_put_uint(uint32 val) { (void)val; }

void sc_sci_put_hex32(uint32 val) { (void)val; }

void sc_ccm_debug_get(uint32 *out)
{
    uint8 i;
    for (i = 0u; i < 9u; i++) { out[i] = 0u; }
}

void sc_het_led_on(void) { }

void sc_het_led_off(void) { }

void sc_het_led_set(uint8 led2, uint8 led3) { (void)led2; (void)led3; }

void sc_hw_debug_boot_dump(void) { }

void sc_hw_debug_periodic(void) { }
