/* SPDX-License-Identifier: Apache-2.0 */
/* Owns the time of a world: wake-up order, bus arbitration and frame time, faults, and the log of frames and exits. */
#define _GNU_SOURCE
#include <errno.h>
#include <linux/can.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#include "protocol.h"

#define NODES 32
#define BUSES XP_BUSES
#define LOST 64
#define TEST_SIDE 255 /* sender of frames from the test side */
#define PENDING 4096
#define FAULTS 64
#define NEVER UINT64_MAX
#define ENDED 3

enum status { DONE = 0, MORE = 1, RESTART = 2, REFUSED = -1, STALLED = -2 };
enum record_kind { FRAME = 0, EXIT = 1, LOSS = 2, REPLACED = 3 };
enum fault_kind { DROP = 0, DELAY = 1, CORRUPT = 2, REPLAY = 3 };

/* what the Python side reads; binding.py declares the same layout */
struct xk_record {
    uint64_t t_us;
    uint32_t id;
    uint8_t kind, src, bus, len;
    uint8_t data[8];
};

struct node {
    int fd, alive;
    uint32_t buses;                    /* bit per bus the node is attached to */
    uint64_t wake;                     /* on the clock of the node */
    uint64_t frozen_until, restart_at; /* kernel time; restart_at NEVER when none */
    uint64_t clock_g, clock_l, clock_until;
    int64_t ppm;
    uint32_t nframes, ndgrams, npokes, nprobes, missed;
    uint32_t jitter; /* most microseconds a wake-up may be late; 0: never */
    uint64_t rng;
    struct xp_frame frames[XP_FRAMES];
    struct xp_dgram dgrams[XP_DGRAMS];
    struct xp_poke pokes[XP_POKES];
    unsigned char probes[XP_PROBE_BYTES];
};

struct pending {
    uint64_t ready, seq;
    uint8_t src, periodic; /* periodic: from a repeating injector */
    uint32_t replaced;
    struct xp_frame f;
};

struct fault {
    int kind, src, byte, xorv, held; /* src -1: any sender */
    uint32_t id;
    uint64_t delay, until;
    uint8_t dlc, data[8]; /* replay: the payload that stands still */
};

struct source {
    int flood;
    struct xp_frame f;
    uint64_t next, period, until; /* flood: next is its start */
};

struct last {
    uint32_t id;
    uint8_t seen, dlc, data[8];
};

struct xk {
    uint32_t bitrate, nnodes, nbus, npend, nfaults, nsources, stall_ms, nlost;
    struct xk_record lost[LOST]; /* frames that found no room, until the next run reports them */
    uint64_t now, seq, busfree[BUSES];
    struct node nodes[NODES];
    struct pending pend[PENDING];
    struct fault faults[FAULTS];
    struct source sources[FAULTS];
    struct last last[BUSES][2048];
    char error[XP_TEXT];
    unsigned char buf[XP_MAX];
};

struct xk *xk_new(uint32_t bitrate, uint32_t nnodes, uint32_t nbus)
{
    struct xk *k = nnodes <= NODES && nbus <= BUSES ? calloc(1, sizeof *k) : NULL;
    if (!k) return NULL;
    k->bitrate = bitrate;
    k->nnodes = nnodes;
    k->nbus = nbus;
    for (uint32_t i = 0; i < nnodes; i++) {
        k->nodes[i].fd = -1;
        k->nodes[i].restart_at = NEVER;
        k->nodes[i].clock_until = NEVER;
    }
    return k;
}

static void node_off(struct xk *k, int i)
{
    struct node *n = &k->nodes[i];
    if (n->fd >= 0) close(n->fd);
    n->fd = -1;
    n->alive = 0;
    n->nframes = n->ndgrams = n->npokes = n->missed = 0;
}

void xk_free(struct xk *k)
{
    if (!k) return;
    for (uint32_t i = 0; i < k->nnodes; i++) node_off(k, (int)i);
    free(k);
}

/* A second world in the same state; its nodes have no connection until xk_join gives each the one of its copy. */
struct xk *xk_copy(const struct xk *k)
{
    struct xk *copy = malloc(sizeof *copy);
    if (!copy) return NULL;
    memcpy(copy, k, sizeof *copy);
    for (uint32_t i = 0; i < copy->nnodes; i++) copy->nodes[i].fd = -1;
    return copy;
}

/* The connection to the program of a node; -1 when the node has no program. */
int xk_fd(const struct xk *k, int i) { return k->nodes[i].fd; }

static int limit_answer(int fd, uint32_t stall_ms)
{
    struct timeval limit = { stall_ms / 1000, (stall_ms % 1000) * 1000 };
    return setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
}

int xk_join(struct xk *k, int i, int fd, uint32_t stall_ms)
{
    k->nodes[i].fd = fd;
    k->stall_ms = stall_ms;
    return limit_answer(fd, stall_ms);
}

const char *xk_error(struct xk *k) { return k->error; }

uint64_t xk_now(struct xk *k) { return k->now; }

/* ---- the clock of a node: it runs ppm parts per million fast ---- */

static uint64_t to_local(const struct node *n, uint64_t g)
{
    return n->clock_l + (uint64_t)((unsigned __int128)(g - n->clock_g) * (uint64_t)(1000000 + n->ppm) / 1000000u);
}

static uint64_t to_global(const struct node *n, uint64_t l)
{
    uint64_t rate = (uint64_t)(1000000 + n->ppm);
    if (l <= n->clock_l) return n->clock_g;
    return n->clock_g + (uint64_t)(((unsigned __int128)(l - n->clock_l) * 1000000u + rate - 1) / rate);
}

static void set_rate(struct xk *k, struct node *n, int64_t ppm, uint64_t until)
{
    n->clock_l = to_local(n, k->now);
    n->clock_g = k->now;
    n->ppm = ppm;
    n->clock_until = until;
}

uint64_t xk_local(struct xk *k, int i) { return to_local(&k->nodes[i], k->now); }

void xk_jitter(struct xk *k, int i, uint32_t max_us, uint64_t seed)
{
    k->nodes[i].jitter = max_us;
    k->nodes[i].rng = seed;
}

static uint64_t next_random(uint64_t *state) /* splitmix64 */
{
    uint64_t z = (*state += 0x9E3779B97F4A7C15ull);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
    return z ^ (z >> 31);
}

/* ---- the connection to one program ---- */

static int send_grant(struct xk *k, struct node *n)
{
    uint64_t late = to_local(n, k->now);
    int thawed = n->frozen_until != 0;
    struct xp_head head = { XP_GRANT, n->nframes, thawed && late > n->wake ? late : n->wake, n->ndgrams, n->npokes,
                            n->missed, 0 };
    uint8_t queued[BUSES] = { 0 };
    unsigned char *p = k->buf + sizeof head;
    ssize_t sent;
    n->frozen_until = 0;
    for (uint32_t i = 0; i < k->npend; i++)
        if (k->pend[i].src == n - k->nodes && queued[k->pend[i].f.bus] < XP_QUEUE)
            queued[k->pend[i].f.bus]++;
    memcpy(k->buf, &head, sizeof head);
    memcpy(p, queued, sizeof queued);
    p += sizeof queued;
    memcpy(p, n->frames, n->nframes * sizeof *n->frames);
    p += n->nframes * sizeof *n->frames;
    memcpy(p, n->dgrams, n->ndgrams * sizeof *n->dgrams);
    p += n->ndgrams * sizeof *n->dgrams;
    memcpy(p, n->pokes, n->npokes * sizeof *n->pokes);
    p += n->npokes * sizeof *n->pokes;
    n->nframes = n->ndgrams = n->npokes = n->missed = 0;
    do sent = send(n->fd, k->buf, (size_t)(p - k->buf), MSG_NOSIGNAL);
    while (sent < 0 && errno == EINTR);
    return sent == (ssize_t)(p - k->buf) ? 0 : -1;
}

struct choice {
    uint64_t end;
    int pending, source; /* one of them is -1 */
};

static void submit(struct xk *k, uint8_t src, const struct xp_frame *in, int periodic);
static void deliver(struct xk *k, uint32_t to, uint8_t src, const struct xp_frame *f);

static uint64_t host_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000u + (uint64_t)t.tv_nsec / 1000000u;
}

/* A signal in the engine's process interrupts recv; the program did not end, so ask again within stall_ms. */
static ssize_t answer(struct xk *k, int fd)
{
    uint64_t began = host_ms();
    for (;;) {
        ssize_t got = recv(fd, k->buf, sizeof k->buf, MSG_TRUNC);
        if (got >= 0 || errno != EINTR) return got;
        if (host_ms() - began >= k->stall_ms) {
            errno = EAGAIN;
            return -1;
        }
    }
}

/* The program's memory holds the shim, so nothing it says is trusted. */
static int sound(const struct xk *k, const struct xp_head *head, size_t got)
{
    const struct xp_frame *sent = (const void *)(k->buf + sizeof *head);
    if (got > sizeof k->buf) return 0;
    if (head->type == XP_REFUSE) return head->extra <= got - sizeof *head;
    if (head->type != XP_WAIT || head->nframes > XP_TX_FRAMES || head->extra > XP_PROBE_BYTES) return 0;
    if (got != sizeof *head + head->nframes * sizeof *sent + head->extra) return 0;
    for (uint32_t j = 0; j < head->nframes; j++)
        if (sent[j].bus >= k->nbus || sent[j].dlc > 8) return 0;
    return 1;
}

/* Read what a program did until it blocked. Returns DONE, REFUSED, STALLED, or ENDED. */
static int receive(struct xk *k, int i)
{
    struct node *n = &k->nodes[i];
    struct xp_head head;
    ssize_t got = answer(k, n->fd);
    if (got == 0 || (got < 0 && errno == ECONNRESET)) return ENDED;
    if (got < 0) {
        snprintf(k->error, sizeof k->error, "no answer: the program hangs or does not run under the shim");
        return STALLED;
    }
    memset(&head, 0, sizeof head);
    memcpy(&head, k->buf, (size_t)got < sizeof head ? (size_t)got : sizeof head);
    if ((size_t)got < sizeof head || !sound(k, &head, (size_t)got)) {
        snprintf(k->error, sizeof k->error, "bad message from the program: its memory is damaged");
        return REFUSED;
    }
    if (head.type == XP_REFUSE) {
        snprintf(k->error, sizeof k->error, "%.*s", (int)head.extra, (const char *)k->buf + sizeof head);
        return REFUSED;
    }
    const struct xp_frame *sent = (const void *)(k->buf + sizeof head);
    n->wake = head.time_us;
    if (n->jitter) n->wake += next_random(&n->rng) % (n->jitter + 1u);
    n->nprobes = head.extra;
    memcpy(n->probes, sent + head.nframes, head.extra);
    for (uint32_t j = 0; j < head.nframes; j++) submit(k, (uint8_t)i, &sent[j], 0);
    return DONE;
}

int xk_attach(struct xk *k, int i, int fd, uint32_t buses, uint32_t stall_ms)
{
    struct node *n = &k->nodes[i];
    node_off(k, i);
    n->fd = fd;
    n->buses = buses;
    n->alive = 1;
    n->wake = to_local(n, k->now);
    n->restart_at = NEVER;
    n->frozen_until = 0;
    n->nprobes = 0;
    memset(n->probes, 0, sizeof n->probes);
    k->stall_ms = stall_ms;
    return limit_answer(fd, stall_ms);
}

static int ended(struct xk *k, int i, struct xk_record *out)
{
    *out = (struct xk_record){ .t_us = k->now, .kind = EXIT, .src = (uint8_t)i };
    node_off(k, i);
    return DONE;
}

/* The first message of a new program. */
int xk_boot(struct xk *k, int i, struct xk_record *out, uint32_t *nout)
{
    int rc = receive(k, i);
    *nout = 0;
    if (rc != ENDED) return rc;
    *nout = 1;
    return ended(k, i, out);
}

/* ---- the bus ---- */

static int matches(const struct fault *f, uint64_t now, uint8_t src, uint32_t id)
{
    return f->id == id && now < f->until && (f->src < 0 || f->src == src);
}

static void stand_still(struct fault *f, const struct last *last, struct xp_frame *frame)
{
    if (!f->held) {
        int known = last->seen && last->id == f->id;
        f->dlc = known ? last->dlc : frame->dlc;
        memcpy(f->data, known ? last->data : frame->data, 8);
        f->held = 1;
    }
    frame->dlc = f->dlc;
    memcpy(frame->data, f->data, 8);
}

static uint64_t start_on(const struct xk *k, uint8_t bus);
static struct choice next_on(const struct xk *k, uint8_t bus);

/* A repeating injector has one mailbox per identifier, as a controller: newer data replaces the waiting frame.
 * Returns 1 when the frame went into that mailbox. */
static int replace_waiting(struct xk *k, const struct xp_frame *f, uint64_t ready)
{
    uint32_t kept = PENDING, i = 0;
    /* The frame that is on the bus now cannot be changed any more. */
    uint32_t sending = start_on(k, f->bus) < k->now ? (uint32_t)next_on(k, f->bus).pending : PENDING;
    while (i < k->npend) {
        struct pending *p = &k->pend[i];
        if (i == sending || !p->periodic || p->f.bus != f->bus || p->f.id != f->id || p->ready > k->now) {
            i++;
        } else if (kept == PENDING) {
            kept = i++;
        } else { /* a delayed injector: of the frames that are due, only the newest stays */
            struct pending *held = &k->pend[kept];
            uint32_t lost = held->replaced + p->replaced + 1;
            if (p->seq > held->seq) *held = *p;
            held->replaced = lost;
            *p = k->pend[--k->npend];
            if (sending == k->npend) sending = i;
        }
    }
    if (kept == PENDING || ready > k->now) return 0;
    k->pend[kept].f = *f;
    k->pend[kept].replaced++;
    return 1;
}

/* A frame a sender hands to its controller: the faults act here, then it waits for the bus. */
static void submit(struct xk *k, uint8_t src, const struct xp_frame *in, int periodic)
{
    struct xp_frame frame = *in;
    uint32_t id = frame.id & CAN_EFF_MASK, mine = 0;
    uint64_t ready = k->now;
    struct last *last = &k->last[frame.bus][id & 2047];
    int stuck = 0;
    for (uint32_t i = 0; i < k->nfaults; i++) {
        struct fault *f = &k->faults[i];
        if (!matches(f, k->now, src, id)) continue;
        if (f->kind == DROP) {
            /* lost for the receivers: the sender's controller still saw it leave, which only its own socket is told */
            if (src != TEST_SIDE && frame.from) {
                frame.from |= 0x80;
                deliver(k, 1u << src, src, &frame);
            }
            return;
        }
        if (f->kind == DELAY) ready += f->delay;
        if (f->kind == CORRUPT && f->byte < frame.dlc) frame.data[f->byte] ^= (uint8_t)f->xorv;
        if (f->kind == REPLAY) {
            stand_still(f, last, &frame);
            stuck = 1;
        }
    }
    if (!stuck) {
        *last = (struct last){ .id = id, .seen = 1, .dlc = frame.dlc };
        memcpy(last->data, frame.data, 8);
    }
    if (periodic && replace_waiting(k, &frame, ready)) return;
    for (uint32_t i = 0; i < k->npend; i++) mine += k->pend[i].src == src && k->pend[i].f.bus == frame.bus;
    if (k->npend == PENDING || (src != TEST_SIDE && mine >= XP_QUEUE)) {
        if (k->nlost < LOST)
            k->lost[k->nlost++] = (struct xk_record){ .t_us = k->now, .id = id, .kind = LOSS, .src = src,
                                                      .bus = frame.bus };
        return;
    }
    k->pend[k->npend++] = (struct pending){ .ready = ready, .seq = k->seq++, .src = src, .periodic = (uint8_t)periodic,
                                            .f = frame };
}

/* The order in which identifiers win: the lower arbitration field first, standard before extended. */
static uint32_t rank(uint32_t id)
{
    if (id & CAN_EFF_FLAG) return ((id & CAN_EFF_MASK) >> 18) << 19 | 1u << 18 | (id & 0x3FFFFu);
    return (id & CAN_SFF_MASK) << 19;
}

/* When the bus starts its next frame: when it is free and something is ready; NEVER when nothing waits. */
static uint64_t start_on(const struct xk *k, uint8_t bus)
{
    uint64_t first = NEVER;
    for (uint32_t i = 0; i < k->npend; i++)
        if (k->pend[i].f.bus == bus && k->pend[i].ready < first) first = k->pend[i].ready;
    for (uint32_t i = 0; i < k->nsources; i++) {
        const struct source *s = &k->sources[i];
        if (s->flood && s->f.bus == bus && s->next < first && s->until > k->busfree[bus]) first = s->next;
    }
    return first == NEVER || first > k->busfree[bus] ? first : k->busfree[bus];
}

/* Without stuff bits: an extended identifier takes 20 bits more, a remote frame carries no data. */
static uint32_t bits(const struct xp_frame *f)
{
    return 47u + (f->id & CAN_EFF_FLAG ? 20u : 0u) + (f->id & CAN_RTR_FLAG ? 0u : 8u * f->dlc);
}

/* The frame that wins the bus at start, and when it is complete. */
static struct choice next_on(const struct xk *k, uint8_t bus)
{
    struct choice c = { NEVER, -1, -1 };
    uint64_t start = start_on(k, bus);
    const struct xp_frame *won = NULL;
    uint32_t best = 0;
    if (start == NEVER) return c;
    for (uint32_t i = 0; i < k->npend; i++) {
        const struct pending *p = &k->pend[i];
        if (p->f.bus != bus || p->ready > start) continue;
        if (!won || rank(p->f.id) < best || (rank(p->f.id) == best && p->seq < k->pend[c.pending].seq)) {
            won = &p->f;
            best = rank(p->f.id);
            c.pending = (int)i;
        }
    }
    for (uint32_t i = 0; i < k->nsources; i++) {
        const struct source *s = &k->sources[i];
        if (!s->flood || s->f.bus != bus || s->next > start || s->until <= start) continue;
        if (!won || rank(s->f.id) < best) {
            won = &s->f;
            best = rank(s->f.id);
            c.pending = -1;
            c.source = (int)i;
        }
    }
    if (won) c.end = start + (bits(won) * 1000000ull + k->bitrate - 1) / k->bitrate;
    return c;
}

static void deliver(struct xk *k, uint32_t to, uint8_t src, const struct xp_frame *f)
{
    for (uint32_t i = 0; i < k->nnodes; i++) {
        struct node *n = &k->nodes[i];
        if (!(to >> i & 1u) || !n->alive) continue;
        if (n->nframes == XP_FRAMES) {
            n->missed++;
            continue;
        }
        n->frames[n->nframes] = *f;
        if (i != src) n->frames[n->nframes].from = 0;
        n->nframes++;
    }
}

static void transmit(struct xk *k, struct choice c, struct xk_record *out)
{
    struct xp_frame f = c.pending >= 0 ? k->pend[c.pending].f : k->sources[c.source].f;
    uint8_t src = c.pending >= 0 ? k->pend[c.pending].src : TEST_SIDE;
    uint32_t to = 0, replaced = c.pending >= 0 ? k->pend[c.pending].replaced : 0;
    if (c.pending >= 0) k->pend[c.pending] = k->pend[--k->npend];
    k->busfree[f.bus] = c.end;
    for (uint32_t i = 0; i < k->nnodes; i++)
        if (k->nodes[i].buses >> f.bus & 1u) to |= 1u << i;
    deliver(k, to, src, &f);
    /* the identifier as SocketCAN writes it: the remote flag, and the extended one where the number does not show it */
    uint32_t id = f.id & (CAN_EFF_MASK | CAN_RTR_FLAG);
    if ((f.id & CAN_EFF_FLAG) && (f.id & CAN_EFF_MASK) <= CAN_SFF_MASK) id |= CAN_EFF_FLAG;
    *out = (struct xk_record){ .t_us = c.end, .id = id, .kind = FRAME, .src = src, .bus = f.bus,
                               .len = f.id & CAN_RTR_FLAG ? 0 : f.dlc };
    memcpy(out->data, f.data, out->len);
    if (replaced && k->nlost < LOST) { /* reported when the mailbox gets out again, with the number */
        struct xk_record *r = &k->lost[k->nlost++];
        *r = (struct xk_record){ .t_us = c.end, .id = id, .kind = REPLACED, .src = src, .bus = f.bus };
        memcpy(r->data, &replaced, sizeof replaced);
    }
}

/* ---- the run loop ---- */

static uint64_t node_time(const struct xk *k, const struct node *n)
{
    uint64_t t;
    if (!n->alive || n->frozen_until == NEVER) return NEVER;
    t = to_global(n, n->wake);
    if (t < n->frozen_until) t = n->frozen_until;
    return t > k->now ? t : k->now;
}

static uint64_t timer_time(const struct xk *k)
{
    uint64_t t = NEVER;
    for (uint32_t i = 0; i < k->nnodes; i++) {
        if (k->nodes[i].restart_at < t) t = k->nodes[i].restart_at;
        if (k->nodes[i].clock_until < t) t = k->nodes[i].clock_until;
    }
    for (uint32_t i = 0; i < k->nsources; i++) {
        const struct source *s = &k->sources[i];
        if (!s->flood && s->next < s->until && s->next < t) t = s->next;
    }
    return t;
}

/* Everything the kernel itself has to do at k->now; returns a node to restart or -1. */
static int fire_timers(struct xk *k)
{
    for (uint32_t i = 0; i < k->nsources; i++) {
        struct source *s = &k->sources[i];
        if (s->flood || s->next > k->now || s->next >= s->until) continue;
        submit(k, TEST_SIDE, &s->f, 1);
        s->next += s->period;
    }
    for (uint32_t i = 0; i < k->nnodes; i++)
        if (k->nodes[i].clock_until <= k->now) set_rate(k, &k->nodes[i], 0, NEVER);
    for (uint32_t i = 0; i < k->nnodes; i++) {
        if (k->nodes[i].restart_at > k->now) continue;
        k->nodes[i].restart_at = NEVER;
        return (int)i;
    }
    return -1;
}

/* Wake one program and take what it did; records its end if it has ended. */
static int wake(struct xk *k, int i, struct xk_record *out, uint32_t *nout)
{
    int rc = send_grant(k, &k->nodes[i]) ? ENDED : receive(k, i);
    if (rc != ENDED) return rc;
    return ended(k, i, &out[(*nout)++]);
}

static struct choice next_frame(const struct xk *k)
{
    struct choice first = { NEVER, -1, -1 };
    for (uint32_t b = 0; b < k->nbus; b++) {
        struct choice c = next_on(k, (uint8_t)b);
        if (c.end < first.end) first = c;
    }
    return first;
}

static int next_node(const struct xk *k, uint64_t *when)
{
    int node = -1;
    *when = NEVER;
    for (uint32_t i = 0; i < k->nnodes; i++) {
        uint64_t t = node_time(k, &k->nodes[i]);
        if (t < *when) {
            *when = t;
            node = (int)i;
        }
    }
    return node;
}

/* Run to until. At one instant: the kernel's own timers, then frames that are complete, then nodes by index. */
int xk_run(struct xk *k, uint64_t until, struct xk_record *out, uint32_t cap, uint32_t *nout, int *who)
{
    *nout = 0;
    *who = -1;
    while (*nout < cap) {
        if (k->nlost) {
            out[(*nout)++] = k->lost[0];
            memmove(k->lost, k->lost + 1, --k->nlost * sizeof *k->lost);
            continue;
        }
        struct choice bus = next_frame(k);
        uint64_t tn, tt = timer_time(k);
        int node = next_node(k, &tn);
        if (tt <= bus.end && tt <= tn && tt <= until) {
            k->now = tt > k->now ? tt : k->now;
            *who = fire_timers(k);
            if (*who >= 0) return RESTART;
        } else if (bus.end <= tn && bus.end <= until) {
            k->now = bus.end;
            transmit(k, bus, &out[(*nout)++]);
        } else if (node >= 0 && tn <= until) {
            int rc;
            k->now = tn;
            rc = wake(k, node, out, nout);
            if (rc != DONE) {
                *who = node;
                return rc;
            }
        } else {
            k->now = until > k->now ? until : k->now;
            return DONE;
        }
    }
    return MORE;
}

/* ---- what the test side does ---- */

static struct xp_frame frame_of(uint8_t bus, uint32_t id, uint8_t len, const uint8_t *data)
{
    struct xp_frame f = { .bus = bus, .dlc = len, .id = id > CAN_SFF_MASK ? id | CAN_EFF_FLAG : id };
    if (len) memcpy(f.data, data, len);
    return f;
}

void xk_send(struct xk *k, uint8_t bus, uint32_t id, uint8_t len, const uint8_t *data, uint32_t to)
{
    struct xp_frame f = frame_of(bus, id, len, data);
    if (to) deliver(k, to, TEST_SIDE, &f);
    else submit(k, TEST_SIDE, &f, 0);
}

void xk_datagram(struct xk *k, int i, uint16_t port, uint16_t len, const uint8_t *data)
{
    struct node *n = &k->nodes[i];
    if (!n->alive || n->ndgrams == XP_DGRAMS || len > XP_DGRAM_LEN) return;
    struct xp_dgram *d = &n->dgrams[n->ndgrams++];
    memset(d, 0, sizeof *d);
    d->port = port;
    d->len = len;
    memcpy(d->data, data, len);
}

int xk_poke(struct xk *k, int i, uint64_t offset, uint32_t len, const uint8_t *data)
{
    struct node *n = &k->nodes[i];
    if (!n->alive) return 0;
    if (n->npokes == XP_POKES || len > 4) return -1;
    struct xp_poke *p = &n->pokes[n->npokes++];
    memset(p, 0, sizeof *p);
    p->offset = offset;
    p->len = len;
    memcpy(p->data, data, len);
    return 0;
}

void xk_probes(struct xk *k, int i, uint8_t *out, uint32_t len)
{
    memcpy(out, k->nodes[i].probes, len <= XP_PROBE_BYTES ? len : XP_PROBE_BYTES);
}

int xk_fault(struct xk *k, int kind, uint32_t id, int src, uint64_t delay, int byte, int xorv, uint64_t until)
{
    uint32_t i = 0;
    while (i < k->nfaults && k->faults[i].until > k->now) i++;
    if (i == FAULTS) return -1;
    if (i == k->nfaults) k->nfaults++;
    k->faults[i] = (struct fault){ .kind = kind, .id = id, .src = src, .delay = delay, .byte = byte, .xorv = xorv,
                                   .until = until };
    return 0;
}

/* A frame from the test side that repeats by period, or with flood set one that waits for the bus all the time. */
int xk_source(struct xk *k, int flood, uint8_t bus, uint32_t id, uint8_t len, const uint8_t *data, uint64_t period,
              uint64_t until)
{
    uint32_t i = 0;
    while (i < k->nsources && k->sources[i].until > k->now) i++;
    if (i == FAULTS) return -1;
    if (i == k->nsources) k->nsources++;
    k->sources[i] = (struct source){ .flood = flood, .f = frame_of(bus, id, len, data), .next = k->now,
                                     .period = period, .until = until };
    return 0;
}

/* The program of the node is gone; restart_at NEVER leaves the node off. */
void xk_off(struct xk *k, int i, uint64_t restart_at)
{
    uint32_t kept = 0;
    node_off(k, i);
    memset(k->nodes[i].probes, 0, sizeof k->nodes[i].probes);
    k->nodes[i].restart_at = restart_at;
    for (uint32_t j = 0; j < k->npend; j++)
        if (k->pend[j].src != i) k->pend[kept++] = k->pend[j];
    k->npend = kept;
}

void xk_freeze(struct xk *k, int i, uint64_t until) { k->nodes[i].frozen_until = until; }

void xk_clock(struct xk *k, int i, int64_t ppm, uint64_t until) { set_rate(k, &k->nodes[i], ppm, until); }
