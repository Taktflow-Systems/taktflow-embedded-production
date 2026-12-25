/* SPDX-License-Identifier: Apache-2.0 */
/* LD_PRELOAD library: serves clock, timers, sleeps, CAN and UDP sockets, files below /tmp and probes to one program. */
#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <link.h>
#include <linux/can.h>
#include <linux/can/raw.h>
#include <net/if.h>
#include <netinet/in.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/timerfd.h>
#include <time.h>
#include <unistd.h>

#include "fork.h"
#include "protocol.h"

#define FD_BASE 1000
#define SLOTS 16
#define FILTERS 16
#define CLOCK_READS 40 /* clock reads and empty receives without data or sleep before the program yields to the next ms */
#define ALL_BUSES (-2)
#define MONO_BASE_S 1000
#define REAL_BASE_S 1700000000
#define NEVER UINT64_MAX

void xil_refuse(const char *call);

enum kind { FREE, CAN_SOCKET, UDP_SOCKET, TIMER };

struct slot {
    enum kind kind;
    int flags, bus, port;        /* bus is -1 until bind, ALL_BUSES after a bind to index 0 */
    clockid_t clock;             /* timer */
    uint64_t deadline, interval; /* timer: deadline NEVER when disarmed */
    uint32_t head, count;        /* receive ring */
    int nfilters;                /* -1: every frame */
    int own, no_loop;            /* CAN_RAW_RECV_OWN_MSGS set, CAN_RAW_LOOPBACK cleared */
    uint8_t generation;          /* of the slot, so that a confirmation never reaches a later socket */
    struct can_filter filters[FILTERS];
    struct xp_frame rx[XP_FRAMES];
    int tell_drops;                /* SO_RXQ_OVFL set */
    uint32_t drops, before[XP_FRAMES]; /* frames a full ring lost, and how many before each waiting frame */
    struct xp_dgram *dgrams; /* XP_DGRAMS entries, UDP only */
};

/* all state of the shim: one object, so that a later fork of the world copies it as a whole */
static struct shim {
    int up, fd, polls;
    uint64_t now;
    uintptr_t base;
    const char *ifaces;
    char dir[XP_DIR]; /* the node's private folder; empty: none */
    uint8_t *edges;   /* XP_EDGES hit counts, shared with the engine; NULL: none */
    uint32_t previous; /* the block run before, for the edge index */
    struct slot slots[SLOTS];
    uint32_t ntx, nprobe;
    struct xp_frame tx[XP_TX_FRAMES];
    uint8_t queued[XP_BUSES]; /* own frames that wait for each bus */
    unsigned temps;           /* names given by mkstemp and mkdtemp */
    struct { uint64_t offset; uint32_t len; } probes[XP_PROBE_BYTES];
    unsigned char buf[XP_MAX];
} S;

#define REAL(name) ({ static __typeof__(&name) p_; if (!p_) p_ = (__typeof__(&name))dlsym(RTLD_NEXT, #name); p_; })

static void die(const char *why)
{
    fprintf(stderr, "[lockstep] %s\n", why);
    _exit(98);
}

static int find_base(struct dl_phdr_info *info, size_t size, void *out)
{
    (void)size;
    *(uintptr_t *)out = info->dlpi_addr;
    return 1; /* the first entry is the program itself */
}

static void map_edges(int fd, void *at)
{
    void *map = mmap(at, XP_EDGES, PROT_READ | PROT_WRITE, at ? MAP_SHARED | MAP_FIXED : MAP_SHARED, fd, 0);
    if (map == MAP_FAILED) die("the edge map cannot be mapped");
    S.edges = map;
    REAL(close)(fd);
}

/* Called by every basic block of a program built with edges (edge.c): an edge is the last block and this one. */
void xil_edge(uintptr_t pc);
void xil_edge(uintptr_t pc)
{
    uint32_t here, at;
    if (!S.edges) return;
    here = (uint32_t)((pc - S.base) * 2654435761u) >> 16;
    at = (here ^ S.previous) % XP_EDGES;
    if (S.edges[at] != 255) S.edges[at]++;
    S.previous = here >> 1;
}

static void read_probes(const char *list)
{
    while (list && *list && S.nprobe < XP_PROBE_BYTES) {
        char *end;
        S.probes[S.nprobe].offset = strtoull(list, &end, 10);
        S.probes[S.nprobe].len = (uint32_t)strtoul(end + 1, &end, 10);
        S.nprobe++;
        list = *end == ',' ? end + 1 : end;
    }
}

__attribute__((constructor)) static void boot(void)
{
    const char *fd, *now, *parent;
    if (S.up) return;
    fd = getenv("XIL_FD");
    now = getenv("XIL_NOW");
    parent = getenv("XIL_PARENT");
    if (!fd || !now || !parent) die("this library runs only under the lockstep engine");
    prctl(PR_SET_PDEATHSIG, 9);
    if (getppid() != (pid_t)atol(parent)) die("the engine is gone");
    S.fd = atoi(fd);
    S.now = strtoull(now, NULL, 10);
    if (getenv("XIL_DIR")) snprintf(S.dir, sizeof S.dir, "%s", getenv("XIL_DIR"));
    S.ifaces = getenv("XIL_IFACES");
    dl_iterate_phdr(find_base, &S.base);
    read_probes(getenv("XIL_PROBES"));
    if (getenv("XIL_EDGE_FD")) map_edges(atoi(getenv("XIL_EDGE_FD")), NULL);
    S.up = 1;
}

/* ---- the connection to the kernel ---- */

static void put(const void *msg, size_t len)
{
    if (REAL(send)(S.fd, msg, len, MSG_NOSIGNAL) != (ssize_t)len) _exit(0);
}

void xil_refuse(const char *call)
{
    unsigned char msg[sizeof(struct xp_head) + XP_TEXT];
    struct xp_head head = { XP_REFUSE, 0, 0, 0, 0, 0, 0 };
    boot();
    head.extra = (uint32_t)snprintf((char *)msg + sizeof head, XP_TEXT, "refused call: %s", call);
    if (head.extra >= XP_TEXT) head.extra = XP_TEXT - 1;
    memcpy(msg, &head, sizeof head);
    fprintf(stderr, "[lockstep] refused call: %s\n", call);
    put(msg, sizeof head + head.extra);
    _exit(97);
}

/* As SocketCAN: a frame is received when one filter of the socket matches it. */
static int wanted(const struct slot *s, uint32_t id)
{
    if (s->nfilters < 0) return 1;
    for (int i = 0; i < s->nfilters; i++) {
        uint32_t mask = s->filters[i].can_mask & ~CAN_ERR_FLAG;
        uint32_t want = s->filters[i].can_id & ~CAN_INV_FILTER;
        int inverted = (s->filters[i].can_id & CAN_INV_FILTER) != 0;
        if (((id & mask) == (want & mask)) != inverted) return 1;
    }
    return 0;
}

/* A frame of this node comes back as SocketCAN loops it: never without the sender's loopback, to the sender only if asked. */
static void queue_frame(const struct xp_frame *f)
{
    int from = f->from & 0x7F, confirm_only = f->from & 0x80;
    const struct slot *sender = from ? &S.slots[from - 1] : NULL;
    if (sender && (sender->generation != f->pad || sender->kind != CAN_SOCKET)) sender = NULL;
    if (sender && sender->no_loop) return;
    for (int i = 0; i < SLOTS; i++) {
        struct slot *s = &S.slots[i];
        if (s->kind != CAN_SOCKET || (s->bus != f->bus && s->bus != ALL_BUSES)) continue;
        if ((confirm_only && s != sender) || (s == sender && !s->own)) continue;
        if (!wanted(s, f->id)) continue;
        if (s->count == XP_FRAMES) {
            s->drops++;
            continue;
        }
        uint32_t at = (s->head + s->count++) % XP_FRAMES;
        s->rx[at] = *f;
        s->before[at] = s->drops;
    }
}

static void queue_dgram(const struct xp_dgram *d)
{
    for (int i = 0; i < SLOTS; i++) {
        struct slot *s = &S.slots[i];
        if (s->kind != UDP_SOCKET || s->port != d->port || s->count == XP_DGRAMS) continue;
        s->dgrams[(s->head + s->count++) % XP_DGRAMS] = *d;
    }
}

/* The next message; returns the number of descriptors that came with it. */
static int next_message(struct xp_head *head, int fds[2])
{
    char control[CMSG_SPACE(2 * sizeof(int))];
    struct iovec io = { S.buf, sizeof S.buf };
    struct msghdr msg = { .msg_iov = &io, .msg_iovlen = 1, .msg_control = control, .msg_controllen = sizeof control };
    ssize_t got = REAL(recvmsg)(S.fd, &msg, 0);
    struct cmsghdr *c;
    int n;
    if (got < (ssize_t)sizeof *head) _exit(0);
    memcpy(head, S.buf, sizeof *head);
    c = CMSG_FIRSTHDR(&msg);
    if (!c || c->cmsg_type != SCM_RIGHTS) return 0;
    n = (int)((c->cmsg_len - CMSG_LEN(0)) / sizeof(int));
    memcpy(fds, CMSG_DATA(c), (size_t)n * sizeof(int));
    return n;
}

/* This process becomes the new world: its own connection, folder, open files and edge map. */
static void become_copy(const int fds[2], int nfds, const char *dir)
{
    struct xp_head ready = { XP_FORKED, 0, (uint64_t)getpid(), 0, 0, 0, 0 };
    prctl(PR_SET_PDEATHSIG, 9);
    if (getppid() != (pid_t)atol(getenv("XIL_PARENT"))) die("the engine is gone");
    if (dup2(fds[0], S.fd) < 0) die("the copy has no connection");
    REAL(close)(fds[0]);
    if (nfds > 1) map_edges(fds[1], S.edges);
    if (xil_move_files(S.dir, dir)) die("the open files of the private folder cannot be copied");
    snprintf(S.dir, sizeof S.dir, "%s", dir);
    put(&ready, sizeof ready);
}

/* The program stands between two steps here, so the copy starts from exactly the state of its source. */
static void branch(const struct xp_head *head, const int fds[2], int nfds)
{
    struct xp_head cloned = { XP_CLONED, 0, 0, 0, 0, 0, 0 };
    char dir[XP_DIR];
    pid_t pid;
    snprintf(dir, sizeof dir, "%.*s", (int)head->extra, (const char *)S.buf + sizeof *head);
    pid = xil_sibling();
    if (pid == 0) {
        become_copy(fds, nfds, dir);
        return;
    }
    cloned.time_us = (uint64_t)pid;
    if (pid > 0 && REAL(send)(fds[0], &cloned, sizeof cloned, MSG_NOSIGNAL) != sizeof cloned) die("the engine is gone");
    for (int i = 0; i < nfds; i++) REAL(close)(fds[i]); /* a failed fork shows the engine a closed connection */
}

static void take_grant(void)
{
    struct xp_head head;
    const unsigned char *p = S.buf + sizeof head;
    int fds[2] = { -1, -1 };
    for (;;) {
        int nfds = next_message(&head, fds);
        if (head.type != XP_FORK) break;
        branch(&head, fds, nfds);
    }
    S.now = head.time_us;
    memcpy(S.queued, p, sizeof S.queued);
    p += sizeof S.queued;
    for (uint32_t i = 0; i < head.nframes; i++, p += sizeof(struct xp_frame)) queue_frame((const struct xp_frame *)p);
    for (int i = 0; i < SLOTS; i++) S.slots[i].drops += head.missed; /* they came after the last one that found room */
    for (uint32_t i = 0; i < head.extra; i++, p += sizeof(struct xp_dgram)) queue_dgram((const struct xp_dgram *)p);
    for (uint32_t i = 0; i < head.npoke; i++, p += sizeof(struct xp_poke)) {
        struct xp_poke poke;
        memcpy(&poke, p, sizeof poke);
        memcpy((void *)(S.base + poke.offset), poke.data, poke.len);
    }
}

/* Hand over what was sent and the probe values, then block until the kernel grants time again. */
static void step(uint64_t until)
{
    struct xp_head head = { XP_WAIT, S.ntx, until > S.now ? until : S.now + 1, 0, 0, 0, 0 };
    unsigned char *p = S.buf + sizeof head;
    memcpy(p, S.tx, S.ntx * sizeof *S.tx);
    p += S.ntx * sizeof *S.tx;
    for (uint32_t i = 0; i < S.nprobe; i++) {
        memcpy(p, (const void *)(S.base + S.probes[i].offset), S.probes[i].len);
        p += S.probes[i].len;
        head.extra += S.probes[i].len;
    }
    memcpy(S.buf, &head, sizeof head);
    S.ntx = 0;
    S.polls = 0;
    put(S.buf, (size_t)(p - S.buf));
    take_grant();
}

/* A read that brought nothing: a program that only asks would never reach the next instant. */
static void idle(void)
{
    if (++S.polls > CLOCK_READS) step((S.now / 1000 + 1) * 1000);
}

/* ---- clock and sleeps ---- */

static uint64_t ns_to_us(const struct timespec *t)
{
    return (uint64_t)t->tv_sec * 1000000u + ((uint64_t)t->tv_nsec + 999u) / 1000u;
}

static time_t epoch(clockid_t clock)
{
    switch (clock) {
    case CLOCK_MONOTONIC:
    case CLOCK_MONOTONIC_RAW:
    case CLOCK_MONOTONIC_COARSE:
    case CLOCK_BOOTTIME:
        return MONO_BASE_S;
    case CLOCK_REALTIME:
    case CLOCK_REALTIME_COARSE:
        return REAL_BASE_S;
    default:
        xil_refuse("clock_gettime of a CPU time clock");
        return 0;
    }
}

int clock_gettime(clockid_t clock, struct timespec *ts)
{
    boot();
    idle();
    ts->tv_sec = epoch(clock) + (time_t)(S.now / 1000000);
    ts->tv_nsec = (long)(S.now % 1000000) * 1000;
    return 0;
}

static void sleep_us(uint64_t us)
{
    boot();
    step(S.now + us);
}

int usleep(useconds_t us)
{
    sleep_us(us);
    return 0;
}

unsigned int sleep(unsigned int seconds)
{
    sleep_us((uint64_t)seconds * 1000000u);
    return 0;
}

int nanosleep(const struct timespec *req, struct timespec *rem)
{
    (void)rem;
    sleep_us(ns_to_us(req));
    return 0;
}

int clock_nanosleep(clockid_t clock, int flags, const struct timespec *req, struct timespec *rem)
{
    uint64_t until = ns_to_us(req), base = (uint64_t)epoch(clock) * 1000000u;
    (void)rem;
    boot();
    if (flags & TIMER_ABSTIME) until = until > base + S.now ? until - base - S.now : 0;
    sleep_us(until);
    return 0;
}

/* ---- fake descriptors ---- */

static struct slot *slot_of(int fd)
{
    if (fd < FD_BASE || fd >= FD_BASE + SLOTS || S.slots[fd - FD_BASE].kind == FREE) return NULL;
    return &S.slots[fd - FD_BASE];
}

static int new_slot(enum kind kind, int flags)
{
    boot();
    for (int i = 0; i < SLOTS; i++) {
        struct slot *s = &S.slots[i];
        if (s->kind != FREE) continue;
        struct xp_dgram *dgrams = s->dgrams;
        uint8_t generation = (uint8_t)(s->generation + 1);
        memset(s, 0, sizeof *s);
        s->generation = generation;
        s->kind = kind;
        s->flags = flags;
        s->bus = -1;
        s->nfilters = -1;
        s->deadline = NEVER;
        s->dgrams = dgrams;
        if (kind == UDP_SOCKET && !s->dgrams) s->dgrams = calloc(XP_DGRAMS, sizeof *s->dgrams);
        return FD_BASE + i;
    }
    errno = EMFILE;
    return -1;
}

int close(int fd)
{
    struct slot *s = slot_of(fd);
    if (!s) return REAL(close)(fd);
    s->kind = FREE;
    return 0;
}

/* ---- timers ---- */

int timerfd_create(clockid_t clock, int flags)
{
    int fd;
    epoch(clock);
    fd = new_slot(TIMER, (flags & TFD_NONBLOCK) ? O_NONBLOCK : 0);
    if (fd >= 0) S.slots[fd - FD_BASE].clock = clock;
    return fd;
}

int timerfd_settime(int fd, int flags, const struct itimerspec *value, struct itimerspec *old)
{
    struct slot *s = slot_of(fd);
    uint64_t at;
    if (!s || s->kind != TIMER) {
        errno = EBADF;
        return -1;
    }
    if (old) memset(old, 0, sizeof *old);
    at = ns_to_us(&value->it_value);
    s->interval = ns_to_us(&value->it_interval);
    if (!at) s->deadline = NEVER;
    else if (flags & TFD_TIMER_ABSTIME) {
        uint64_t base = (uint64_t)epoch(s->clock) * 1000000u;
        s->deadline = at > base ? at - base : 0; /* a time before the start fires at once */
    } else {
        s->deadline = S.now + at;
    }
    return 0;
}

static ssize_t timer_read(struct slot *s, void *buf, size_t len)
{
    uint64_t expired = 1;
    if (len < sizeof expired) {
        errno = EINVAL;
        return -1;
    }
    if (s->deadline > S.now && (s->flags & O_NONBLOCK)) idle();
    if (s->deadline > S.now && (s->flags & O_NONBLOCK)) {
        errno = EAGAIN;
        return -1;
    }
    if (s->deadline == NEVER) xil_refuse("read of a timer that is not armed");
    while (s->deadline > S.now) step(s->deadline);
    if (s->interval) {
        expired += (S.now - s->deadline) / s->interval;
        s->deadline += expired * s->interval;
    } else {
        s->deadline = NEVER;
    }
    memcpy(buf, &expired, sizeof expired);
    S.polls = 0;
    return sizeof expired;
}

/* ---- sockets ---- */

int socket(int domain, int type, int protocol)
{
    char why[64];
    int flags = (type & SOCK_NONBLOCK) ? O_NONBLOCK : 0;
    int plain = type & ~(SOCK_NONBLOCK | SOCK_CLOEXEC);
    if (domain == PF_CAN && plain == SOCK_RAW) return new_slot(CAN_SOCKET, flags);
    if (domain == AF_INET && plain == SOCK_DGRAM) return new_slot(UDP_SOCKET, flags);
    snprintf(why, sizeof why, "socket(domain %d, type %d, protocol %d)", domain, plain, protocol);
    xil_refuse(why);
    return -1;
}

/* XIL_IFACES is "name=bus,name=bus"; returns the bus of a name or -1. */
static int bus_of(const char *name)
{
    size_t n = strnlen(name, IFNAMSIZ);
    const char *p = S.ifaces;
    while (p && *p) {
        if (!strncmp(p, name, n) && p[n] == '=') return atoi(p + n + 1);
        p = strchr(p, ',');
        if (p) p++;
    }
    return -1;
}

/* Whether bus_of gave this bus out to the node. */
static int given(int bus)
{
    for (const char *p = S.ifaces; p && (p = strchr(p, '=')); p++)
        if (atoi(p + 1) == bus) return 1;
    return 0;
}

static int bus_of_index(int ifindex)
{
    char why[64];
    if (ifindex > 0 && given(ifindex - 1)) return ifindex - 1;
    snprintf(why, sizeof why, "CAN interface index %d, which the engine did not give out", ifindex);
    xil_refuse(why);
    return -1;
}

static int bus_of_name(const char *name)
{
    int bus = bus_of(name);
    if (bus < 0) {
        char why[96];
        snprintf(why, sizeof why, "CAN interface \"%.*s\", which the manifest gives no bus", IFNAMSIZ, name);
        xil_refuse(why);
    }
    return bus;
}

unsigned int if_nametoindex(const char *name)
{
    boot();
    return (unsigned int)bus_of_name(name) + 1;
}

int ioctl(int fd, unsigned long request, ...)
{
    struct slot *s = slot_of(fd);
    va_list v;
    void *arg;
    va_start(v, request);
    arg = va_arg(v, void *);
    va_end(v);
    if (!s) return REAL(ioctl)(fd, request, arg);
    if (s->kind != CAN_SOCKET || request != SIOCGIFINDEX) xil_refuse("ioctl other than SIOCGIFINDEX on a CAN socket");
    struct ifreq *req = arg;
    req->ifr_ifindex = bus_of_name(req->ifr_name) + 1;
    return 0;
}

int bind(int fd, const struct sockaddr *addr, socklen_t len)
{
    struct slot *s = slot_of(fd);
    if (!s) return REAL(bind)(fd, addr, len);
    if (s->kind == CAN_SOCKET) {
        int ifindex = ((const struct sockaddr_can *)(const void *)addr)->can_ifindex;
        s->bus = ifindex ? bus_of_index(ifindex) : ALL_BUSES;
    } else {
        s->port = ntohs(((const struct sockaddr_in *)(const void *)addr)->sin_port);
    }
    return 0;
}

int setsockopt(int fd, int level, int name, const void *value, socklen_t len)
{
    char why[64];
    struct slot *s = slot_of(fd);
    if (!s) return REAL(setsockopt)(fd, level, name, value, len);
    if (level == SOL_SOCKET && (name == SO_RCVBUF || name == SO_RCVBUFFORCE || name == SO_REUSEADDR)) return 0;
    if (level == SOL_SOCKET && name == SO_RXQ_OVFL && s->kind == CAN_SOCKET && len == sizeof(int)) {
        s->tell_drops = *(const int *)value != 0;
        return 0;
    }
    if (level == SOL_CAN_RAW && (name == CAN_RAW_RECV_OWN_MSGS || name == CAN_RAW_LOOPBACK) && s->kind == CAN_SOCKET) {
        if (len != sizeof(int)) {
            errno = EINVAL;
            return -1;
        }
        if (name == CAN_RAW_LOOPBACK) s->no_loop = !*(const int *)value;
        else s->own = *(const int *)value != 0;
        return 0;
    }
    if (level == SOL_CAN_RAW && name == CAN_RAW_FILTER && s->kind == CAN_SOCKET && len <= sizeof s->filters) {
        if (len % sizeof *s->filters) {
            errno = EINVAL;
            return -1;
        }
        memcpy(s->filters, value, len);
        s->nfilters = (int)(len / sizeof *s->filters);
        return 0;
    }
    snprintf(why, sizeof why, "setsockopt(level %d, option %d)", level, name);
    xil_refuse(why);
    return -1;
}

int fcntl(int fd, int cmd, ...)
{
    struct slot *s = slot_of(fd);
    va_list v;
    long arg;
    va_start(v, cmd);
    arg = va_arg(v, long);
    va_end(v);
    if (!s) return REAL(fcntl)(fd, cmd, arg);
    if (cmd == F_GETFL) return s->flags;
    if (cmd == F_SETFL) s->flags = (int)arg;
    else if (cmd != F_GETFD && cmd != F_SETFD) xil_refuse("fcntl command on a served descriptor");
    return 0;
}

static ssize_t take(struct slot *s, void *buf, size_t len, int flags)
{
    if (s->kind == TIMER) return timer_read(s, buf, len);
    if (flags & ~(MSG_DONTWAIT | MSG_PEEK | MSG_NOSIGNAL)) xil_refuse("receive with a flag other than DONTWAIT and PEEK");
    if (!s->count) {
        if (!(flags & MSG_DONTWAIT) && !(s->flags & O_NONBLOCK)) xil_refuse("blocking receive on a socket");
        idle();
    }
    if (!s->count) {
        errno = EAGAIN;
        return -1;
    }
    if (s->kind == CAN_SOCKET) {
        struct xp_frame *f = &s->rx[s->head];
        struct can_frame out = { .can_id = f->id, .can_dlc = f->dlc };
        memcpy(out.data, f->data, 8);
        if (len > sizeof out) len = sizeof out;
        memcpy(buf, &out, len);
    } else {
        struct xp_dgram *d = &s->dgrams[s->head];
        if (len > d->len) len = d->len;
        memcpy(buf, d->data, len);
    }
    S.polls = 0;
    if (flags & MSG_PEEK) return (ssize_t)len;
    s->head = (s->head + 1) % (s->kind == CAN_SOCKET ? XP_FRAMES : XP_DGRAMS);
    s->count--;
    return (ssize_t)len;
}

/* The address of what take just gave: the bus of a frame, or the loopback address for a datagram of the test. */
static void sender(const struct slot *s, int flags, struct sockaddr *addr, socklen_t *alen)
{
    union {
        struct sockaddr_can can;
        struct sockaddr_in in;
    } from = { 0 };
    socklen_t size;
    if (s->kind == CAN_SOCKET) {
        uint32_t last = (flags & MSG_PEEK) ? s->head : (s->head + XP_FRAMES - 1) % XP_FRAMES;
        from.can.can_family = AF_CAN;
        from.can.can_ifindex = s->rx[last].bus + 1;
        size = sizeof from.can;
    } else if (s->kind == UDP_SOCKET) {
        from.in.sin_family = AF_INET;
        from.in.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        size = sizeof from.in;
    } else {
        return;
    }
    memcpy(addr, &from, *alen < size ? *alen : size);
    *alen = size;
}

/* As SocketCAN: MSG_DONTROUTE for a frame of this host, MSG_CONFIRM for one this socket sent, and with SO_RXQ_OVFL
 * the number of frames the full socket lost before this one. */
ssize_t recvmsg(int fd, struct msghdr *msg, int flags)
{
    struct slot *s = slot_of(fd);
    unsigned char buf[XP_DGRAM_LEN];
    size_t room = 0, at = 0;
    if (!s) return REAL(recvmsg)(fd, msg, flags);
    uint32_t next = s->head;
    for (size_t i = 0; i < msg->msg_iovlen; i++) room += msg->msg_iov[i].iov_len;
    ssize_t got = take(s, buf, room < sizeof buf ? room : sizeof buf, flags);
    if (got < 0) return got;
    for (size_t i = 0; i < msg->msg_iovlen && at < (size_t)got; i++) {
        size_t n = (size_t)got - at < msg->msg_iov[i].iov_len ? (size_t)got - at : msg->msg_iov[i].iov_len;
        memcpy(msg->msg_iov[i].iov_base, buf + at, n);
        at += n;
    }
    size_t space = msg->msg_controllen;
    msg->msg_flags = 0;
    msg->msg_controllen = 0;
    if (s->kind == CAN_SOCKET && s->tell_drops && s->before[next] && space >= CMSG_SPACE(sizeof(uint32_t))) {
        msg->msg_controllen = CMSG_SPACE(sizeof(uint32_t));
        struct cmsghdr *c = CMSG_FIRSTHDR(msg);
        *c = (struct cmsghdr){ .cmsg_len = CMSG_LEN(sizeof(uint32_t)), .cmsg_level = SOL_SOCKET,
                               .cmsg_type = SO_RXQ_OVFL };
        memcpy(CMSG_DATA(c), &s->before[next], sizeof(uint32_t));
    }
    if (s->kind == CAN_SOCKET && s->rx[next].from) {
        int from = s->rx[next].from & 0x7F;
        msg->msg_flags = MSG_DONTROUTE;
        if (from == (int)(s - S.slots) + 1) msg->msg_flags |= MSG_CONFIRM;
    }
    if (msg->msg_name) sender(s, flags, msg->msg_name, &msg->msg_namelen);
    return got;
}

ssize_t read(int fd, void *buf, size_t len)
{
    struct slot *s = slot_of(fd);
    return s ? take(s, buf, len, 0) : REAL(read)(fd, buf, len);
}

ssize_t recv(int fd, void *buf, size_t len, int flags)
{
    struct slot *s = slot_of(fd);
    return s ? take(s, buf, len, flags) : REAL(recv)(fd, buf, len, flags);
}

ssize_t recvfrom(int fd, void *buf, size_t len, int flags, struct sockaddr *addr, socklen_t *alen)
{
    struct slot *s = slot_of(fd);
    if (!s) return REAL(recvfrom)(fd, buf, len, flags, addr, alen);
    ssize_t got = take(s, buf, len, flags);
    if (got >= 0 && addr && alen) sender(s, flags, addr, alen);
    return got;
}

void __chk_fail(void) __attribute__((noreturn));
ssize_t __read_chk(int fd, void *buf, size_t len, size_t room);
ssize_t __recv_chk(int fd, void *buf, size_t len, size_t room, int flags);
ssize_t __recvfrom_chk(int fd, void *buf, size_t len, size_t room, int flags, struct sockaddr *addr, socklen_t *alen);

ssize_t __read_chk(int fd, void *buf, size_t len, size_t room)
{
    if (len > room) __chk_fail();
    return read(fd, buf, len);
}

ssize_t __recv_chk(int fd, void *buf, size_t len, size_t room, int flags)
{
    if (len > room) __chk_fail();
    return recv(fd, buf, len, flags);
}

ssize_t __recvfrom_chk(int fd, void *buf, size_t len, size_t room, int flags, struct sockaddr *addr, socklen_t *alen)
{
    if (len > room) __chk_fail();
    return recvfrom(fd, buf, len, flags, addr, alen);
}

static ssize_t put_frame(struct slot *s, int bus, const void *buf, size_t len)
{
    const struct can_frame *in = buf;
    if (s->kind != CAN_SOCKET) xil_refuse("sending on a UDP socket or a timer");
    if (len != sizeof *in || in->can_dlc > 8 || bus < 0) {
        errno = bus < 0 ? ENXIO : EINVAL;
        return -1;
    }
    if (S.ntx == XP_TX_FRAMES || S.queued[bus] >= XP_QUEUE) {
        errno = ENOBUFS;
        return -1;
    }
    struct xp_frame *f = &S.tx[S.ntx++];
    memset(f, 0, sizeof *f);
    f->bus = (uint8_t)bus;
    f->dlc = in->can_dlc;
    f->id = in->can_id;
    f->from = (uint8_t)(s - S.slots + 1);
    f->pad = s->generation;
    memcpy(f->data, in->data, in->can_dlc);
    S.queued[bus]++;
    S.polls = 0;
    return (ssize_t)len;
}

ssize_t write(int fd, const void *buf, size_t len)
{
    struct slot *s = slot_of(fd);
    return s ? put_frame(s, s->bus, buf, len) : REAL(write)(fd, buf, len);
}

ssize_t send(int fd, const void *buf, size_t len, int flags)
{
    struct slot *s = slot_of(fd);
    return s ? put_frame(s, s->bus, buf, len) : REAL(send)(fd, buf, len, flags);
}

ssize_t sendto(int fd, const void *buf, size_t len, int flags, const struct sockaddr *addr, socklen_t alen)
{
    struct slot *s = slot_of(fd);
    if (!s) return REAL(sendto)(fd, buf, len, flags, addr, alen);
    int ifindex = addr && s->kind == CAN_SOCKET ? ((const struct sockaddr_can *)(const void *)addr)->can_ifindex : 0;
    return put_frame(s, ifindex ? bus_of_index(ifindex) : s->bus, buf, len);
}

/* ---- files below /tmp: every node has its own folder ---- */

static const char *own(const char *path, char *buf, size_t size)
{
    boot();
    if (!path) return path;
    if (!strcmp(path, "/dev/urandom") || !strcmp(path, "/dev/random") || !strncmp(path, "/proc/", 6)) {
        char why[128];
        snprintf(why, sizeof why, "open of %s", path);
        xil_refuse(why);
    }
    const char *p = path; /* "//tmp" and "/./tmp" name the same folder */
    while (p[0] == '/' && (p[1] == '/' || (p[1] == '.' && p[2] == '/'))) p += p[1] == '/' ? 1 : 2;
    if (!S.dir[0] || strncmp(p, "/tmp", 4) || (p[4] && p[4] != '/')) return path;
    snprintf(buf, size, "%s%s", S.dir, p + 4);
    return buf;
}

#define OWN(path, q) own(path, q, sizeof q)

#define OPEN_MODE(flags, mode)  \
    do {                        \
        va_list v;              \
        va_start(v, flags);     \
        mode = va_arg(v, int);  \
        va_end(v);              \
    } while (0)

int open(const char *path, int flags, ...)
{
    char q[512];
    int mode;
    OPEN_MODE(flags, mode);
    return REAL(open)(OWN(path, q), flags, mode);
}

int open64(const char *path, int flags, ...)
{
    char q[512];
    int mode;
    OPEN_MODE(flags, mode);
    return REAL(open64)(OWN(path, q), flags, mode);
}

int openat(int dir, const char *path, int flags, ...)
{
    char q[512];
    int mode;
    OPEN_MODE(flags, mode);
    return REAL(openat)(dir, OWN(path, q), flags, mode);
}

int openat64(int dir, const char *path, int flags, ...)
{
    char q[512];
    int mode;
    OPEN_MODE(flags, mode);
    return REAL(openat64)(dir, OWN(path, q), flags, mode);
}

int __open_2(const char *path, int flags);
int __open64_2(const char *path, int flags);
int __openat_2(int dir, const char *path, int flags);
int __openat64_2(int dir, const char *path, int flags);
int __open_2(const char *path, int flags) { return open(path, flags, 0); }
int __open64_2(const char *path, int flags) { return open64(path, flags, 0); }
int __openat_2(int dir, const char *path, int flags) { return openat(dir, path, flags, 0); }
int __openat64_2(int dir, const char *path, int flags) { return openat64(dir, path, flags, 0); }
int creat(const char *path, mode_t mode) { return open(path, O_WRONLY | O_CREAT | O_TRUNC, mode); }
int creat64(const char *path, mode_t mode) { return open64(path, O_WRONLY | O_CREAT | O_TRUNC, mode); }

/* Names are counted, not drawn, so that two runs make the same files. */
static int temporary(char *name, int flags, int folder)
{
    char q[512], digits[8];
    size_t n = strlen(name);
    if (n < 6 || strcmp(name + n - 6, "XXXXXX")) {
        errno = EINVAL;
        return -1;
    }
    for (;;) {
        int got;
        snprintf(digits, sizeof digits, "%06u", S.temps++ % 1000000u);
        memcpy(name + n - 6, digits, 6);
        got = folder ? REAL(mkdir)(OWN(name, q), 0700) : REAL(open)(OWN(name, q), O_RDWR | O_CREAT | O_EXCL | flags, 0600);
        if (got >= 0 || errno != EEXIST) return got;
    }
}

int mkstemp(char *name) { return temporary(name, 0, 0); }
int mkstemp64(char *name) { return temporary(name, 0, 0); }
int mkostemp(char *name, int flags) { return temporary(name, flags, 0); }
int mkostemp64(char *name, int flags) { return temporary(name, flags, 0); }
char *mkdtemp(char *name) { return temporary(name, 0, 1) ? NULL : name; }

FILE *fopen(const char *path, const char *mode)
{
    char q[512];
    return REAL(fopen)(OWN(path, q), mode);
}

FILE *fopen64(const char *path, const char *mode)
{
    char q[512];
    return REAL(fopen64)(OWN(path, q), mode);
}

FILE *freopen(const char *path, const char *mode, FILE *stream)
{
    char q[512];
    return REAL(freopen)(OWN(path, q), mode, stream);
}

FILE *freopen64(const char *path, const char *mode, FILE *stream)
{
    char q[512];
    return REAL(freopen64)(OWN(path, q), mode, stream);
}

DIR *opendir(const char *path)
{
    char q[512];
    return REAL(opendir)(OWN(path, q));
}

#define ONE_PATH(name, params, args)                 \
    int name params                                  \
    {                                                \
        char q[512];                                 \
        return REAL(name) args;                      \
    }

ONE_PATH(unlink, (const char *path), (OWN(path, q)))
ONE_PATH(unlinkat, (int dir, const char *path, int flags), (dir, OWN(path, q), flags))
ONE_PATH(remove, (const char *path), (OWN(path, q)))
ONE_PATH(rmdir, (const char *path), (OWN(path, q)))
ONE_PATH(chdir, (const char *path), (OWN(path, q)))
ONE_PATH(access, (const char *path, int mode), (OWN(path, q), mode))
ONE_PATH(faccessat, (int dir, const char *path, int mode, int flags), (dir, OWN(path, q), mode, flags))
ONE_PATH(mkdir, (const char *path, mode_t mode), (OWN(path, q), mode))
ONE_PATH(mkdirat, (int dir, const char *path, mode_t mode), (dir, OWN(path, q), mode))
ONE_PATH(truncate, (const char *path, off_t length), (OWN(path, q), length))
ONE_PATH(truncate64, (const char *path, off64_t length), (OWN(path, q), length))

int rename(const char *from, const char *to)
{
    char q[512], r[512];
    return REAL(rename)(OWN(from, q), OWN(to, r));
}

int renameat(int from_dir, const char *from, int to_dir, const char *to)
{
    char q[512], r[512];
    return REAL(renameat)(from_dir, OWN(from, q), to_dir, OWN(to, r));
}

int renameat2(int from_dir, const char *from, int to_dir, const char *to, unsigned int flags)
{
    char q[512], r[512];
    return REAL(renameat2)(from_dir, OWN(from, q), to_dir, OWN(to, r), flags);
}

/* File times would be those of the host: every file shows the start of simulated real time. */
#define STAMPED(call)                                                                      \
    do {                                                                                   \
        int rc = (call);                                                                   \
        if (!rc) {                                                                         \
            out->st_atim = out->st_mtim = out->st_ctim = (struct timespec){ REAL_BASE_S, 0 }; \
        }                                                                                  \
        return rc;                                                                         \
    } while (0)

int stat(const char *path, struct stat *out)
{
    char q[512];
    STAMPED(REAL(stat)(OWN(path, q), out));
}

int stat64(const char *path, struct stat64 *out)
{
    char q[512];
    STAMPED(REAL(stat64)(OWN(path, q), out));
}

int lstat(const char *path, struct stat *out)
{
    char q[512];
    STAMPED(REAL(lstat)(OWN(path, q), out));
}

int lstat64(const char *path, struct stat64 *out)
{
    char q[512];
    STAMPED(REAL(lstat64)(OWN(path, q), out));
}

int fstat(int fd, struct stat *out) { STAMPED(REAL(fstat)(fd, out)); }
int fstat64(int fd, struct stat64 *out) { STAMPED(REAL(fstat64)(fd, out)); }

int fstatat(int dir, const char *path, struct stat *out, int flags)
{
    char q[512];
    STAMPED(REAL(fstatat)(dir, OWN(path, q), out, flags));
}

int fstatat64(int dir, const char *path, struct stat64 *out, int flags)
{
    char q[512];
    STAMPED(REAL(fstatat64)(dir, OWN(path, q), out, flags));
}

int statx(int dir, const char *path, int flags, unsigned int mask, struct statx *out)
{
    char q[512];
    int rc = REAL(statx)(dir, OWN(path, q), flags, mask, out);
    if (!rc) {
        struct statx_timestamp at = { .tv_sec = REAL_BASE_S };
        out->stx_atime = out->stx_mtime = out->stx_ctime = out->stx_btime = at;
    }
    return rc;
}
