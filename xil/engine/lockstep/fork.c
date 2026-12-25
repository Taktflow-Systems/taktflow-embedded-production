/* SPDX-License-Identifier: Apache-2.0 */
/* A copy of a single-threaded program: a sibling process whose open files of the private folder are its own. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#include "fork.h"

#define NAME_BYTES 1024

/* the shim refuses or redirects these calls of the program: take the ones of the C library */
#define LIBC(name) ({ static __typeof__(&name) p_; if (!p_) p_ = (__typeof__(&name))dlsym(RTLD_NEXT, #name); p_; })

pid_t xil_sibling(void)
{
    int *tid = NULL; /* where the C library keeps the thread id; the kernel writes the new one there, as in fork */
    unsigned long flags = CLONE_PARENT | CLONE_CHILD_SETTID | CLONE_CHILD_CLEARTID | SIGCHLD;
    if (prctl(PR_GET_TID_ADDRESS, &tid) || !tid) return -1;
#ifdef __x86_64__
    return (pid_t)LIBC(syscall)(SYS_clone, flags, 0L, 0L, tid, 0L); /* flags, stack, parent tid, child tid, tls */
#else
    return (pid_t)LIBC(syscall)(SYS_clone, flags, 0L, 0L, 0L, tid); /* flags, stack, parent tid, tls, child tid */
#endif
}

/* An open file whose name is gone: give the copy a nameless file with the same bytes. */
static int nameless(int fd, const char *to, int flags)
{
    char source[64], name[NAME_BYTES], block[4096];
    ssize_t n;
    int in, out;
    snprintf(source, sizeof source, "/proc/self/fd/%d", fd);
    snprintf(name, sizeof name, "%s/.xil-deleted-%d", to, fd);
    in = LIBC(open)(source, O_RDONLY);
    out = LIBC(open)(name, O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (in < 0 || out < 0) return -1;
    while ((n = LIBC(read)(in, block, sizeof block)) > 0)
        if (LIBC(write)(out, block, (size_t)n) != n) return -1;
    LIBC(close)(in);
    LIBC(close)(out);
    out = LIBC(open)(name, flags);
    LIBC(unlink)(name);
    return out;
}

static int reopen(int fd, const char *below, const char *to)
{
    char path[NAME_BYTES];
    struct stat info;
    int flags = LIBC(fcntl)(fd, F_GETFL), inherit = LIBC(fcntl)(fd, F_GETFD), copy;
    off_t at = lseek(fd, 0, SEEK_CUR);
    if (flags < 0 || inherit < 0 || fstat(fd, &info)) return -1;
    flags &= ~(O_CREAT | O_TRUNC | O_EXCL);
    snprintf(path, sizeof path, "%s%s", to, below);
    copy = info.st_nlink ? LIBC(open)(path, flags) : nameless(fd, to, flags);
    if (copy < 0 || (at >= 0 && lseek(copy, at, SEEK_SET) != at)) return -1;
    if (dup3(copy, fd, (inherit & FD_CLOEXEC) ? O_CLOEXEC : 0) < 0) return -1;
    return LIBC(close)(copy);
}

struct entry { /* struct linux_dirent64 */
    uint64_t ino;
    int64_t off;
    unsigned short reclen;
    unsigned char type;
    char name[];
};

/* Whether path is the folder itself or lies below it. */
static int inside(const char *path, const char *folder)
{
    size_t n = strlen(folder);
    return n && !strncmp(path, folder, n) && (path[n] == '/' || !path[n]);
}

static int move_one(const char *number, int listing, const char *from, const char *to)
{
    char link[64], target[NAME_BYTES];
    ssize_t length;
    int fd = atoi(number);
    if (number[0] == '.' || fd == listing) return 0;
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    length = readlink(link, target, sizeof target - 1);
    if (length < 0) return 0;
    target[length] = '\0';
    return inside(target, from) ? reopen(fd, target + strlen(from), to) : 0;
}

static int move_cwd(const char *from, const char *to)
{
    char now[NAME_BYTES], path[NAME_BYTES];
    if (!getcwd(now, sizeof now) || !inside(now, from)) return 0;
    snprintf(path, sizeof path, "%s%s", to, now + strlen(from));
    return LIBC(chdir)(path);
}

/* /proc/self/fd is listed without opendir: an allocation would make the heap of the copy differ. */
int xil_move_files(const char *from, const char *to)
{
    _Alignas(uint64_t) char list[2048];
    int listing = LIBC(open)("/proc/self/fd", O_RDONLY | O_DIRECTORY), rc = 0;
    long got;
    if (listing < 0) return -1;
    while (!rc && (got = LIBC(syscall)(SYS_getdents64, listing, list, sizeof list)) > 0) {
        for (long i = 0; i < got && !rc; i += ((const struct entry *)(const void *)(list + i))->reclen)
            rc = move_one(((const struct entry *)(const void *)(list + i))->name, listing, from, to);
    }
    LIBC(close)(listing);
    return rc || move_cwd(from, to) ? -1 : 0;
}
