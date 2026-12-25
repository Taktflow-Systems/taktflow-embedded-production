/* SPDX-License-Identifier: Apache-2.0 */
/* Every time, thread, process and socket call the shim does not serve. No headers: only the names matter here. */

void xil_refuse(const char *call);

#define REFUSE(name)       \
    long name(void);       \
    long name(void)        \
    {                      \
        xil_refuse(#name); \
        return -1;         \
    }

/* time */
REFUSE(time)
REFUSE(gettimeofday)
REFUSE(settimeofday)
REFUSE(clock)
REFUSE(clock_settime)
REFUSE(clock_getres)
REFUSE(timespec_get)
REFUSE(ftime)
REFUSE(times)
/* timers and waits */
REFUSE(alarm)
REFUSE(ualarm)
REFUSE(setitimer)
REFUSE(getitimer)
REFUSE(timer_create)
REFUSE(timer_settime)
REFUSE(timer_gettime)
REFUSE(timer_delete)
REFUSE(timerfd_gettime)
REFUSE(pause)
REFUSE(sigwait)
REFUSE(sigsuspend)
REFUSE(sigtimedwait)
REFUSE(select)
REFUSE(pselect)
REFUSE(poll)
REFUSE(ppoll)
REFUSE(__poll_chk)
REFUSE(__ppoll_chk)
REFUSE(epoll_create)
REFUSE(epoll_create1)
REFUSE(epoll_wait)
REFUSE(epoll_pwait)
REFUSE(eventfd)
REFUSE(signalfd)
/* threads */
REFUSE(pthread_create)
REFUSE(thrd_create)
REFUSE(sem_wait)
REFUSE(sem_timedwait)
REFUSE(pthread_cond_wait)
REFUSE(pthread_cond_timedwait)
/* processes */
REFUSE(fork)
REFUSE(vfork)
REFUSE(_Fork)
REFUSE(clone)
REFUSE(execve)
REFUSE(execv)
REFUSE(execvp)
REFUSE(execvpe)
REFUSE(execl)
REFUSE(execlp)
REFUSE(execle)
REFUSE(fexecve)
REFUSE(posix_spawn)
REFUSE(posix_spawnp)
REFUSE(system)
REFUSE(popen)
REFUSE(daemon)
REFUSE(wait)
REFUSE(wait3)
REFUSE(wait4)
REFUSE(waitpid)
REFUSE(waitid)
REFUSE(kill)
REFUSE(syscall)
/* sockets */
REFUSE(socketpair)
REFUSE(connect)
REFUSE(listen)
REFUSE(accept)
REFUSE(accept4)
REFUSE(shutdown)
REFUSE(sendmsg)
REFUSE(sendmmsg)
REFUSE(recvmmsg)
REFUSE(getsockopt)
REFUSE(getsockname)
REFUSE(getpeername)
