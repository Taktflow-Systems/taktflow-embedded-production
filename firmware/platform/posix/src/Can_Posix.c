/**
 * @file    Can_Posix.c
 * @brief   POSIX SocketCAN backend — implements Can_Hw_* externs from Can.h
 * @date    2026-02-23
 *
 * @details Uses Linux SocketCAN (AF_CAN, RAW sockets) to provide CAN 2.0B
 *          communication for simulated ECUs. Binds to the interface specified
 *          by CAN_INTERFACE env var (default: "vcan0").
 *
 *          All socket syscalls go through function pointer indirection to
 *          enable unit testing with mock syscalls.
 *
 * @safety_req SWR-BSW-001: CAN initialization
 * @safety_req SWR-BSW-002: CAN transmit
 * @safety_req SWR-BSW-003: CAN receive processing
 * @safety_req SWR-BSW-004: Bus-off recovery
 * @safety_req SWR-BSW-005: Error reporting
 * @traces_to  TSR-022, TSR-023, TSR-024, TSR-038, TSR-039
 *
 * @copyright Taktflow Systems 2026
 */

#include "Platform_Types.h"
#include "Std_Types.h"
#include "ComStack_Types.h"

/* ---- Platform headers (real or mocked) ---- */
#ifndef CAN_POSIX_SOCKET_FN
/* Real platform includes — only when not under test */
#include <sys/socket.h>
#include <sys/ioctl.h>
#include <net/if.h>
#include <linux/can.h>
#include <linux/can/raw.h>
#include <unistd.h>
#include <fcntl.h>
#include <string.h>
#include <stdlib.h>
#include <errno.h>
#include <stdio.h>

/* Use real syscalls */
#define CAN_POSIX_SOCKET_FN     socket
#define CAN_POSIX_BIND_FN       bind
#define CAN_POSIX_CLOSE_FN      close
#define CAN_POSIX_SENDTO_FN     sendto
#define CAN_POSIX_RECV_FN       can_posix_recvmsg
#define CAN_POSIX_IOCTL_FN      ioctl
#define CAN_POSIX_SETSOCKOPT_FN setsockopt
#define CAN_POSIX_FCNTL_FN      fcntl
#define CAN_POSIX_GETENV_FN     getenv

/* One frame; own: this socket sent it (the transmit confirmation of SocketCAN); lost: frames the full socket dropped
 * since it was opened, unchanged when the kernel does not say */
static ssize_t can_posix_recvmsg(int fd, struct can_frame* frame, boolean* own, uint32* lost)
{
    struct iovec io = { frame, sizeof(*frame) };
    _Alignas(struct cmsghdr) char control[CMSG_SPACE(sizeof(uint32))];
    struct msghdr msg;
    memset(&msg, 0, sizeof(msg));
    msg.msg_iov    = &io;
    msg.msg_iovlen = 1;
    msg.msg_control    = control;
    msg.msg_controllen = sizeof(control);
    ssize_t got = recvmsg(fd, &msg, MSG_DONTWAIT);
    *own = ((got > 0) && ((msg.msg_flags & MSG_CONFIRM) != 0)) ? TRUE : FALSE;
    const struct cmsghdr* info = (got > 0) ? CMSG_FIRSTHDR(&msg) : NULL;
    if ((info != NULL) && (info->cmsg_level == SOL_SOCKET) && (info->cmsg_type == SO_RXQ_OVFL)) {
        memcpy(lost, CMSG_DATA(info), sizeof(*lost));
    }
    return got;
}
#endif /* CAN_POSIX_SOCKET_FN */

/* ---- Module state ---- */

static int     can_posix_fd      = -1;     /**< SocketCAN file descriptor */
static boolean can_posix_bus_off = FALSE;  /**< Bus-off flag              */
static boolean can_posix_stopped = FALSE;  /**< Closed by Can_Hw_Stop     */

/* ---- Default CAN interface ---- */

#define CAN_POSIX_DEFAULT_IFACE "vcan0"

/* The kernel queue of the socket is not a board: it takes one frame of every identifier */
#define CAN_POSIX_TX_PLACES   32u
#define CAN_POSIX_DONE_SIZE   64u
#define CAN_POSIX_RX_SIZE     256u
#define CAN_POSIX_DRAIN_MAX   4096u  /**< frames read in one search for confirmations */

static uint8             can_posix_tx_open = 0u;  /**< sent, not confirmed */
static Can_IdType        can_posix_open_ids[CAN_POSIX_TX_PLACES];  /**< their identifiers, oldest first */
static uint32            can_posix_lost = 0u;     /**< frames the socket has dropped so far */
static Can_IdType        can_posix_done[CAN_POSIX_DONE_SIZE];
static uint8             can_posix_done_first = 0u;
static uint8             can_posix_done_count = 0u;
static struct can_frame  can_posix_rx[CAN_POSIX_RX_SIZE];  /**< read while looking for confirmations */
static uint16            can_posix_rx_first = 0u;
static uint16            can_posix_rx_count = 0u;

static boolean can_posix_is_own_tx(Can_IdType id);

static void can_posix_confirm(Can_IdType id)
{
    uint8 i = 0u;

    if (can_posix_done_count < CAN_POSIX_DONE_SIZE) {
        can_posix_done[(can_posix_done_first + can_posix_done_count) % CAN_POSIX_DONE_SIZE] = id;
        can_posix_done_count++;
    }
    while ((i < can_posix_tx_open) && (can_posix_open_ids[i] != id)) {
        i++;
    }
    if (i < can_posix_tx_open) {
        can_posix_tx_open--;
        for (; i < can_posix_tx_open; i++) {
            can_posix_open_ids[i] = can_posix_open_ids[i + 1u];
        }
    }
}

/* Read one frame of the socket; FALSE when there is none */
static boolean can_posix_poll(void)
{
    struct can_frame frame;
    boolean own = FALSE;
    uint32 lost = can_posix_lost;

    memset(&frame, 0, sizeof(frame));
    if (CAN_POSIX_RECV_FN(can_posix_fd, &frame, &own, &lost) <= 0) {
        return FALSE;
    }
    if (lost != can_posix_lost) {
        /* A confirmation may be among the lost frames: waiting for it would keep its identifier silent for good */
        can_posix_lost = lost;
        while (can_posix_tx_open > 0u) {
            can_posix_confirm(can_posix_open_ids[0]);
        }
    }
    if (own == TRUE) {
        can_posix_confirm((Can_IdType)frame.can_id);
    } else if (can_posix_is_own_tx((Can_IdType)frame.can_id) == FALSE) {
        if (can_posix_rx_count < CAN_POSIX_RX_SIZE) {  /* else lost, as in a full socket */
            can_posix_rx[(can_posix_rx_first + can_posix_rx_count) % CAN_POSIX_RX_SIZE] = frame;
            can_posix_rx_count++;
        }
    } else {
        /* a frame with an identifier of ours from another socket */
    }
    return TRUE;
}

/* ---- Can_Hw_* implementations ---- */

/**
 * @brief  Initialize SocketCAN — create RAW socket, bind to interface
 * @param  baudrate  Baudrate (informational for vcan, real for physical CAN)
 * @return E_OK on success, E_NOT_OK on failure
 */
Std_ReturnType Can_Hw_Init(uint32 baudrate)
{
    (void)baudrate; /* vcan ignores baudrate */

    const char* iface = CAN_POSIX_GETENV_FN("CAN_INTERFACE");
    if (iface == NULL_PTR) {
        iface = CAN_POSIX_DEFAULT_IFACE;
    }

    /* Create RAW CAN socket */
    int fd = CAN_POSIX_SOCKET_FN(PF_CAN, SOCK_RAW, CAN_RAW);
    if (fd < 0) {
        fprintf(stderr, "[CAN] socket(PF_CAN, SOCK_RAW) failed: %s\n",
                strerror(errno));
        can_posix_fd = -1;
        return E_NOT_OK;
    }

    /* Resolve interface name to index */
    struct ifreq ifr;
    memset(&ifr, 0, sizeof(ifr));
    strncpy(ifr.ifr_name, iface, sizeof(ifr.ifr_name) - 1u);
    ifr.ifr_name[sizeof(ifr.ifr_name) - 1u] = '\0';

    if (CAN_POSIX_IOCTL_FN(fd, SIOCGIFINDEX, &ifr) < 0) {
        fprintf(stderr, "[CAN] ioctl(SIOCGIFINDEX, \"%s\") failed: %s\n",
                iface, strerror(errno));
        CAN_POSIX_CLOSE_FN(fd);
        can_posix_fd = -1;
        return E_NOT_OK;
    }

    /* Bind to CAN interface */
    struct sockaddr_can addr;
    memset(&addr, 0, sizeof(addr));
    addr.can_family  = AF_CAN;
    addr.can_ifindex = ifr.ifr_ifindex;

    if (CAN_POSIX_BIND_FN(fd, (struct sockaddr *)&addr, (uint32)sizeof(addr)) < 0) {
        fprintf(stderr, "[CAN] bind(\"%s\") failed: %s\n",
                iface, strerror(errno));
        CAN_POSIX_CLOSE_FN(fd);
        can_posix_fd = -1;
        return E_NOT_OK;
    }

    /* Own frames come back marked MSG_CONFIRM once they left: without them no frame is ever confirmed */
    int recv_own = 1;
    if (CAN_POSIX_SETSOCKOPT_FN(fd, SOL_CAN_RAW, CAN_RAW_RECV_OWN_MSGS,
                                &recv_own, (uint32)sizeof(recv_own)) < 0) {
        fprintf(stderr, "[CAN] CAN_RAW_RECV_OWN_MSGS failed: %s\n", strerror(errno));
        CAN_POSIX_CLOSE_FN(fd);
        can_posix_fd = -1;
        return E_NOT_OK;
    }

    /* Optional: the number of frames a full socket lost, see can_posix_poll */
    (void)CAN_POSIX_SETSOCKOPT_FN(fd, SOL_SOCKET, SO_RXQ_OVFL, &recv_own, (uint32)sizeof(recv_own));

    /* Set non-blocking mode */
    CAN_POSIX_FCNTL_FN(fd, 4, MSG_DONTWAIT); /* F_SETFL = 4 */

    /* Drain stale frames from socket buffer.
     * After Docker container restart, vcan0 persists at the kernel level.
     * Other ECUs that restarted earlier may have sent frames before this
     * ECU's socket was bound.  Discard them to prevent reading stale
     * fault signals from a previous scenario. */
    {
        struct can_frame drain;
        boolean own;
        ssize_t drain_n;
        can_posix_lost = 0u;
        do {
            drain_n = CAN_POSIX_RECV_FN(fd, &drain, &own, &can_posix_lost);
        } while (drain_n > 0);
    }

    can_posix_tx_open    = 0u;
    can_posix_done_count = 0u;
    can_posix_rx_count   = 0u;
    can_posix_fd      = fd;
    can_posix_bus_off  = FALSE;

    return E_OK;
}

/**
 * @brief  Start CAN — no-op for SocketCAN (active after bind)
 */
void Can_Hw_Start(void)
{
    /* Active after bind; after Can_Hw_Stop (bus-off recovery) the socket is opened again */
    if (can_posix_stopped == TRUE) {
        if (Can_Hw_Init(0u) == E_OK) {
            can_posix_stopped = FALSE;
        } else {
            can_posix_bus_off = TRUE;
        }
    }
}

/**
 * @brief  Stop CAN — close the socket
 */
void Can_Hw_Stop(void)
{
    if (can_posix_fd >= 0) {
        CAN_POSIX_CLOSE_FN(can_posix_fd);
        can_posix_fd = -1;
        can_posix_stopped = TRUE;
    }
}

/* Forward declaration for loopback filter */
static void Can_Posix_TrackTx(Can_IdType id);

/**
 * @brief  Transmit a CAN frame via SocketCAN
 * @param  id    CAN identifier (11-bit standard)
 * @param  data  Pointer to payload data
 * @param  dlc   Data length (0..8)
 * @return E_OK on success, E_NOT_OK on failure
 */
Std_ReturnType Can_Hw_Transmit(Can_IdType id, const uint8* data, uint8 dlc)
{
    Can_Posix_TrackTx(id);  /* Track for loopback filtering */

#ifdef SIL_DIAG
    if (id == 0x500u) {
        fprintf(stderr, "[CAN_TX] id=0x%03X dlc=%u fd=%d\n",
                (unsigned)id, (unsigned)dlc, can_posix_fd);
    }
#endif

    if (can_posix_fd < 0) {
        return E_NOT_OK;
    }
    if (data == NULL_PTR) {
        return E_NOT_OK;
    }
    if (dlc > 8u) {
        dlc = 8u;
    }
    if (can_posix_tx_open >= CAN_POSIX_TX_PLACES) {
        return E_NOT_OK;
    }

    struct can_frame frame;
    memset(&frame, 0, sizeof(frame));
    frame.can_id  = (uint32)id;
    frame.can_dlc = dlc;
    memcpy(frame.data, data, dlc);

    ssize_t nbytes = CAN_POSIX_SENDTO_FN(
        can_posix_fd, &frame, sizeof(frame), 0, NULL_PTR, 0u);

    if (nbytes < 0) {
        /* A full send queue (lost arbitration) is busy: the caller retries */
        if ((errno != ENOBUFS) && (errno != EAGAIN) && (errno != EWOULDBLOCK) && (errno != EINTR)) {
            can_posix_bus_off = TRUE;
        }
        return E_NOT_OK;
    }

    can_posix_open_ids[can_posix_tx_open] = id;
    can_posix_tx_open++;
    return E_OK;
}

boolean Can_Hw_TxKeepsOrder(void)
{
    return TRUE;
}

uint8 Can_Hw_TxPlaces(void)
{
    return CAN_POSIX_TX_PLACES;
}

boolean Can_Hw_TxDone(Can_IdType* id, boolean* sent)
{
    if ((can_posix_fd < 0) || (id == NULL_PTR) || (sent == NULL_PTR)) {
        return FALSE;
    }
    /* Empty the whole socket: a confirmation behind a backlog must not be lost when the socket overflows */
    if ((can_posix_done_count == 0u) && (can_posix_tx_open > 0u)) {
        uint16 n = 0u;
        while ((n < CAN_POSIX_DRAIN_MAX) && (can_posix_poll() == TRUE)) {
            n++;
        }
    }
    if (can_posix_done_count == 0u) {
        return FALSE;
    }
    *id = can_posix_done[can_posix_done_first];
    *sent = TRUE;
    can_posix_done_first = (uint8)((can_posix_done_first + 1u) % CAN_POSIX_DONE_SIZE);
    can_posix_done_count--;
    return TRUE;
}

void Can_Hw_TxAbort(Can_IdType id)
{
    (void)id;  /* a frame given to the socket cannot be taken back */
}

/**
 * @brief  Non-blocking receive of a CAN frame
 * @param  id    Output: received CAN identifier
 * @param  data  Output: received payload (min 8 bytes)
 * @param  dlc   Output: data length
 * @return TRUE if a frame was received, FALSE otherwise
 */
/** TX identifiers of this ECU: an unmarked frame with one of them is not taken as received. */
#define CAN_POSIX_TX_TRACK_SIZE 32u
static Can_IdType can_posix_tx_ids[CAN_POSIX_TX_TRACK_SIZE];
static uint8      can_posix_tx_count = 0u;

static void Can_Posix_TrackTx(Can_IdType id)
{
    uint8 i;
    for (i = 0u; i < can_posix_tx_count; i++) {
        if (can_posix_tx_ids[i] == id) return;  /* Already tracked */
    }
    if (can_posix_tx_count < CAN_POSIX_TX_TRACK_SIZE) {
        can_posix_tx_ids[can_posix_tx_count++] = id;
    }
}

static boolean can_posix_is_own_tx(Can_IdType id)
{
    uint8 i;
    for (i = 0u; i < can_posix_tx_count; i++) {
        if (can_posix_tx_ids[i] == id) return TRUE;
    }
    return FALSE;
}

boolean Can_Hw_Receive(Can_IdType* id, uint8* data, uint8* dlc)
{
    if (can_posix_fd < 0) {
        return FALSE;
    }
    if ((id == NULL_PTR) || (data == NULL_PTR) || (dlc == NULL_PTR)) {
        return FALSE;
    }

    struct can_frame frame;

    while (can_posix_rx_count == 0u) {
        if (can_posix_poll() == FALSE) {
            return FALSE;  /* No more frames in socket buffer */
        }
    }
    frame = can_posix_rx[can_posix_rx_first];
    can_posix_rx_first = (uint16)((can_posix_rx_first + 1u) % CAN_POSIX_RX_SIZE);
    can_posix_rx_count--;

    *id  = (Can_IdType)frame.can_id;
    *dlc = frame.can_dlc;
    if ((uint32)frame.can_dlc > 8u) {
        *dlc = 8u;
    }
    memcpy(data, frame.data, *dlc);

    /* Successful RX clears bus-off flag */
    can_posix_bus_off = FALSE;

    return TRUE;
}

/**
 * @brief  Check if CAN bus is in bus-off state
 * @return TRUE if bus-off, FALSE otherwise
 */
boolean Can_Hw_IsBusOff(void)
{
    return can_posix_bus_off;
}

/**
 * @brief  Get CAN error counters (SocketCAN: always 0)
 * @param  tec  Output: transmit error counter
 * @param  rec  Output: receive error counter
 */
void Can_Hw_GetErrorCounters(uint8* tec, uint8* rec)
{
    if (tec != NULL_PTR) {
        *tec = 0u;
    }
    if (rec != NULL_PTR) {
        *rec = 0u;
    }
}

/**
 * @brief  Get the SocketCAN file descriptor
 * @return Socket fd, or -1 if not initialized
 */
int Can_Posix_GetFd(void)
{
    return can_posix_fd;
}
