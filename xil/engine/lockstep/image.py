# SPDX-License-Identifier: Apache-2.0
"""What a program file asks of the C library, checked before it starts: a symbol nobody serves would reach the host."""

from __future__ import annotations

import functools
import re
import struct
import subprocess

_PT_INTERP = 3

# C library names that read nothing of the host that changes between runs and need no simulated time.
_PLAIN = """
memchr memrchr memcmp memcpy memmove mempcpy memset memmem bcmp bzero explicit_bzero strcat strchr strchrnul strcmp
strcoll strcpy stpcpy stpncpy strcspn strdup strndup strerror strerror_r strerrorname_np strsignal strlen strnlen
strncat strncmp strncpy strpbrk strrchr strsep strspn strstr strtok strtok_r strxfrm strcasecmp strncasecmp
strcasestr ffs ffsl basename dirname swab
atoi atol atoll atof strtol strtoll strtoul strtoull strtoimax strtoumax strtod strtof strtold abs labs llabs
div ldiv qsort qsort_r bsearch lsearch lfind rand srand rand_r random srandom drand48 srand48 lrand48
malloc calloc realloc reallocarray free aligned_alloc posix_memalign memalign valloc malloc_usable_size mallopt
mmap mmap64 munmap mprotect madvise mremap mlock mlockall munlock munlockall sbrk brk getpagesize sysconf
printf fprintf sprintf snprintf vprintf vfprintf vsprintf vsnprintf dprintf vdprintf asprintf vasprintf
scanf fscanf sscanf vscanf vfscanf vsscanf puts putchar putc fputc fputs getc getchar fgetc fgets gets ungetc
getline getdelim fread fwrite fclose fflush fseek fseeko ftell ftello rewind fgetpos fsetpos feof ferror clearerr
fileno fdopen setbuf setvbuf setlinebuf setbuffer perror flockfile funlockfile fmemopen open_memstream
fread_unlocked fwrite_unlocked fputs_unlocked fputc_unlocked putc_unlocked getc_unlocked putchar_unlocked
getchar_unlocked fflush_unlocked
lseek lseek64 ftruncate ftruncate64 pread pread64 pwrite pwrite64 fsync fdatasync sync isatty ttyname umask fchmod
getcwd readdir readdir64 closedir rewinddir telldir seekdir dirfd
getenv secure_getenv setenv unsetenv putenv clearenv getopt getopt_long getopt_long_only
exit _exit _Exit abort atexit on_exit quick_exit at_quick_exit
signal sigaction sigemptyset sigfillset sigaddset sigdelset sigismember sigprocmask pthread_sigmask raise sigaltstack
setjmp _setjmp sigsetjmp __sigsetjmp longjmp _longjmp siglongjmp
gmtime gmtime_r localtime localtime_r mktime timegm strftime strptime asctime asctime_r ctime ctime_r difftime tzset
setlocale localeconv nl_langinfo newlocale uselocale freelocale
isalnum isalpha isascii isblank iscntrl isdigit isgraph islower isprint ispunct isspace isupper isxdigit
tolower toupper iswalnum iswalpha iswdigit iswspace iswprint towlower towupper wctype iswctype
wcslen wcscpy wcscmp wcrtomb wcsrtombs wcstombs wctomb mbrtowc mbsrtowcs mbstowcs mbtowc mblen mbsinit wmemcpy
wmemset wmemmove wmemchr wmemcmp btowc wctob
htons htonl ntohs ntohl inet_addr inet_aton inet_ntoa inet_pton inet_ntop
pthread_self pthread_equal pthread_once pthread_key_create pthread_key_delete pthread_getspecific
pthread_setspecific pthread_mutex_init pthread_mutex_destroy pthread_mutex_lock pthread_mutex_trylock
pthread_mutex_unlock pthread_mutexattr_init pthread_mutexattr_destroy pthread_mutexattr_settype
pthread_mutexattr_setprotocol pthread_rwlock_init pthread_rwlock_destroy pthread_rwlock_rdlock
pthread_rwlock_wrlock pthread_rwlock_unlock pthread_cond_init pthread_cond_destroy pthread_cond_signal
pthread_cond_broadcast pthread_condattr_init pthread_condattr_destroy pthread_condattr_setclock pthread_atfork
pthread_setcancelstate pthread_setname_np sem_init sem_destroy sem_post sem_trywait sem_getvalue
__errno_location __libc_start_main __cxa_finalize __cxa_atexit __cxa_thread_atexit_impl __stack_chk_fail
__assert_fail __assert_perror_fail __assert __ctype_b_loc __ctype_tolower_loc __ctype_toupper_loc
__ctype_get_mb_cur_max __chk_fail __fortify_fail __register_atfork __libc_current_sigrtmin
__libc_current_sigrtmax __longjmp_chk __overflow __uflow __underflow __tls_get_addr dl_iterate_phdr __getdelim
__strtok_r __strdup __fpclassify __fpclassifyf __signbit __signbitf __isnan __isnanf __isinf __isinff __finite
__finitef
""".split()
_MATH = """
acos asin atan atan2 cos sin tan acosh asinh atanh cosh sinh tanh exp exp2 expm1 frexp ilogb ldexp log log10 log1p
log2 logb modf scalbn scalbln cbrt fabs hypot pow sqrt erf erfc lgamma tgamma ceil floor nearbyint rint lrint
llrint round lround llround trunc fmod remainder remquo copysign nan nextafter fdim fmax fmin fma sincos
""".split()
_OTHER = "feclearexcept fegetenv fegetexceptflag fegetround feholdexcept feraiseexcept fesetenv fesetexceptflag " \
         "fesetround fetestexcept feupdateenv".split()
ALLOWED = frozenset(_PLAIN) | frozenset(_OTHER) | frozenset(name + end for name in _MATH for end in ("", "f", "l"))


@functools.cache
def _exports(shim: str) -> frozenset[str]:
    """What the shim defines: served or refused by name when it is called."""
    listed = subprocess.run(["nm", "-D", "--defined-only", shim], capture_output=True, text=True, timeout=60,
                            check=True).stdout
    return frozenset(line.split()[-1].split("@")[0] for line in listed.splitlines())


@functools.cache
def _imports(program: str, changed_ns: int) -> tuple[str, ...]:
    """Strong symbols the program takes from the C library; those of other libraries are not judged."""
    listed = subprocess.run(["nm", "-D", "--undefined-only", program], capture_output=True, text=True, timeout=60,
                            check=True).stdout
    found = []
    for line in listed.splitlines():
        parts = line.split()
        name, _, version = parts[-1].partition("@")
        if parts[-2] == "U" and version.lstrip("@").startswith("GLIBC"):
            found.append(name)
    return tuple(found)


def _dynamic(program: str) -> bool:
    """Whether an ELF file names a program interpreter, which is what loads the preload library."""
    with open(program, "rb") as file:
        head = file.read(64)
        if head[:4] != b"\x7fELF" or head[5] != 1:
            return False
        wide = head[4] == 2
        offset = struct.unpack_from("<Q" if wide else "<I", head, 32 if wide else 28)[0]
        size, count = struct.unpack_from("<HH", head, 54 if wide else 42)
        file.seek(offset)
        table = file.read(size * count)
    return any(struct.unpack_from("<I", table, i * size)[0] == _PT_INTERP for i in range(count))


def _known(name: str, served: frozenset[str]) -> bool:
    if name in served:
        return True
    name = re.sub(r"^__isoc\d+_", "", name)
    checked = re.fullmatch(r"__(\w+)_chk", name)
    return name in ALLOWED or bool(checked and checked[1] in ALLOWED)


def objection(program: str, changed_ns: int, shim: str) -> str | None:
    """Why the engine cannot run this program, or None."""
    if not _dynamic(program):
        return "it is static or not an ELF program: the preload library cannot serve it"
    served = _exports(shim)
    refused = sorted(name for name in _imports(program, changed_ns) if not _known(name, served))
    return f"refused symbol(s) the engine does not serve: {', '.join(refused)}" if refused else None
