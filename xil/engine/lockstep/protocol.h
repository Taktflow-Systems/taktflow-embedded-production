/* SPDX-License-Identifier: Apache-2.0 */
/* Messages between the preload library (shim.c) and the kernel (kernel.c): one SOCK_SEQPACKET connection per program. */
#ifndef XIL_LOCKSTEP_PROTOCOL_H
#define XIL_LOCKSTEP_PROTOCOL_H

#include <stdint.h>

#define XP_GRANT 1u  /* kernel to program: it is now time_us, here is what arrived */
#define XP_WAIT 2u   /* program to kernel: wake me at time_us, here is what I sent */
#define XP_REFUSE 3u /* program to kernel: it made a call the engine does not serve */
#define XP_FORK 4u   /* engine to program: make a copy; with it the copy's connection (and edge map), then its folder */
#define XP_FORKED 5u /* copy to engine: it is ready; time_us holds its process id */
#define XP_CLONED 6u /* source to engine: the copy exists; time_us holds its process id */

#define XP_FRAMES 1024
#define XP_TX_FRAMES 256
#define XP_BUSES 8
#define XP_QUEUE 64 /* frames of one sender that may wait for one bus, as in a send queue */
#define XP_DGRAMS 32
#define XP_DGRAM_LEN 256
#define XP_POKES 32
#define XP_PROBE_BYTES 1024
#define XP_TEXT 256
#define XP_DIR 512
#define XP_EDGES 65536 /* bytes of the edge map of one node */

struct xp_head {
    uint32_t type, nframes;
    uint64_t time_us; /* on the clock of the node */
    uint32_t extra;   /* GRANT: datagrams; WAIT: probe bytes; REFUSE, FORK: text bytes */
    uint32_t npoke;
    uint32_t missed, pad; /* GRANT: frames that found no room while the program slept */
};

/* a GRANT carries after its head one byte per bus: how many frames of the node still wait for it */
struct xp_frame {
    uint8_t bus, dlc, from, pad; /* from: socket slot of the sender plus 1, so that only that one is skipped */
    uint32_t id; /* as in struct can_frame, flags included */
    uint8_t data[8];
};

struct xp_dgram {
    uint16_t port, len;
    uint8_t data[XP_DGRAM_LEN];
};

struct xp_poke {
    uint64_t offset; /* from the load base of the program */
    uint32_t len;
    uint8_t data[4];
};

#define XP_MAX (sizeof(struct xp_head) + XP_BUSES + XP_FRAMES * sizeof(struct xp_frame) + XP_DGRAMS * sizeof(struct xp_dgram) \
                + XP_POKES * sizeof(struct xp_poke))

#endif
