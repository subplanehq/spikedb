/* What Blood cannot do for itself: keep state per thread, hand out the address of a buffer, carry on
 * after a call that was stopped, and look at the processor. Freestanding, because the WebAssembly build
 * has no C library. */
#include <stddef.h>

/* Not <stdint.h>, which on Linux includes the C library's: with it, building for a Mac from Linux fails. */
typedef unsigned char uint8_t;
typedef int int32_t;
typedef unsigned int uint32_t;
typedef unsigned long long uint64_t;

#define HIDDEN __attribute__((visibility("hidden")))
#define MESSAGE_MAX 2048

static _Thread_local uint8_t message[MESSAGE_MAX];
static _Thread_local size_t message_len;

/* The caller has already cut `text` to at most MESSAGE_MAX bytes. */
HIDDEN void artery_shim_set_error(const uint8_t *text, size_t len) {
    if (len > MESSAGE_MAX) len = MESSAGE_MAX;
    for (size_t i = 0; i < len; i++) ((volatile uint8_t *)message)[i] = text[i];
    message_len = len;
}

HIDDEN size_t artery_shim_get_error(uint8_t *out, size_t cap) {
    size_t n = message_len < cap ? message_len : cap;
    for (size_t i = 0; i < n; i++) ((volatile uint8_t *)out)[i] = message[i];
    return message_len;
}

HIDDEN const uint8_t *artery_shim_address(const uint8_t *bytes, size_t len) {
    (void)len;
    return bytes;
}

extern int32_t artery_internal_run(uint32_t op, uint64_t handle, const uint8_t *a, size_t a_len, const uint8_t *b,
                                   size_t b_len, const float *vector, size_t dim, uint64_t *out);

#ifdef __wasm__
HIDDEN int32_t artery_shim_call(uint32_t op, uint64_t handle, const uint8_t *a, size_t a_len, const uint8_t *b,
                                size_t b_len, const float *vector, size_t dim, uint64_t *out) {
    return artery_internal_run(op, handle, a, a_len, b, b_len, vector, dim, out);
}
#else
#define STOPPED 101 /* as in capi.blood */

/* Every library has these. Test programs do not and never get here, so they need not link: weak, which
 * only Linux allows for a symbol that is nowhere. */
#ifdef __linux__
#pragma weak blood_last_trap_code
#pragma weak blood_last_trap_msg
#endif
extern int32_t blood_last_trap_code(void);
extern const char *blood_last_trap_msg(void);

/* Runs a call as a library call of its own. If it runs out of memory or hits a bug it comes back at
 * once with 0, without having released anything. */
HIDDEN int32_t artery_shim_call(uint32_t op, uint64_t handle, const uint8_t *a, size_t a_len, const uint8_t *b,
                                size_t b_len, const float *vector, size_t dim, uint64_t *out) {
    int32_t status = artery_internal_run(op, handle, a, a_len, b, b_len, vector, dim, out);
    if (status != 0 || blood_last_trap_code() == 0) return status;
    static const char before[] = "the call ran out of memory or hit an internal error: ";
    const char *why = blood_last_trap_msg();
    message_len = 0;
    for (const char *c = before; *c; c++) message[message_len++] = (uint8_t)*c;
    for (; why && *why && message_len < MESSAGE_MAX; why++) message[message_len++] = (uint8_t)*why;
    return STOPPED;
}

/* File locks this thread has, or is waiting for. A call takes one at a time; there is room to spare. */
#define LOCKS_MAX 8
static _Thread_local int locks[LOCKS_MAX];
static _Thread_local int lock_count;
static _Thread_local uint32_t lane;
static _Thread_local uint64_t version;

HIDDEN void artery_shim_note_lock(int32_t fd) {
    if (lock_count < LOCKS_MAX) locks[lock_count++] = fd;
}

HIDDEN void artery_shim_forget_lock(int32_t fd) {
    for (int i = 0; i < lock_count; i++) {
        if (locks[i] == fd) locks[i--] = locks[--lock_count];
    }
}

HIDDEN void artery_shim_note_version(uint64_t number) { version = number; }

HIDDEN uint64_t artery_shim_last_version(void) { return version; }

/* The descriptors belong to a table that nothing can reach any more, so they are closed too. On Windows
 * no lock is noted, because tables are not shared there. */
HIDDEN void artery_shim_release_locks(void) {
#ifndef _WIN32
    extern int flock(int fd, int how);
    extern int close(int fd);
    while (lock_count > 0) {
        int fd = locks[--lock_count];
        flock(fd, 8 /* LOCK_UN */);
        close(fd);
    }
#endif
}

/* How many calls wait for a build to end, in all tables. */
static uint32_t waiting;

HIDDEN void artery_shim_wait_for_build(void) { __atomic_add_fetch(&waiting, 1, __ATOMIC_RELAXED); }
HIDDEN void artery_shim_end_wait(void) { __atomic_sub_fetch(&waiting, 1, __ATOMIC_RELAXED); }
HIDDEN uint32_t artery_shim_waiting(void) { return __atomic_load_n(&waiting, __ATOMIC_RELAXED); }

HIDDEN void artery_shim_note_lane(uint32_t number) { lane = number; }

HIDDEN uint32_t artery_shim_take_lane(void) {
    uint32_t number = lane;
    lane = 0;
    return number;
}

#ifndef _WIN32
extern int32_t artery_internal_tidy(uint64_t handle);

static void *tidy(void *handle) {
    artery_internal_tidy((uint64_t)(size_t)handle);
    return NULL;
}
#endif

/* Runs artery_internal_tidy on a thread of its own, which nobody waits for. 0 if there cannot be one. */
HIDDEN int32_t artery_shim_start_tidy(uint64_t handle) {
#ifdef _WIN32
    (void)handle;
    return 0;
#else
    /* Every system's own types fit in these. A pthread_t is a pointer or as large as one. */
    typedef struct { _Alignas(16) uint8_t bytes[256]; } room;
    extern int pthread_attr_init(void *), pthread_attr_destroy(void *), pthread_attr_setstacksize(void *, size_t);
    extern int pthread_create(void **, const void *, void *(*)(void *), void *), pthread_detach(void *);
    extern int pthread_sigmask(int, const void *, void *), sigfillset(void *);
#ifdef __APPLE__
    const int set_mask = 3;
#else
    const int set_mask = 2;
#endif
    room attr, all, before;
    void *thread;
    if (pthread_attr_init(&attr)) return 0;
    pthread_attr_setstacksize(&attr, 8u << 20);
    /* Signals are for the program's own threads. */
    sigfillset(&all);
    int masked = pthread_sigmask(set_mask, &all, &before) == 0;
    int started = pthread_create(&thread, &attr, tidy, (void *)(size_t)handle) == 0;
    if (masked) pthread_sigmask(set_mask, &before, NULL);
    if (started) pthread_detach(thread);
    pthread_attr_destroy(&attr);
    return started;
#endif
}
#endif

/* The directory this library was loaded from, without the last separator: files that come with it are there.
 * Returns the length in bytes, or 0 if that is unknown or does not fit. */
HIDDEN size_t artery_shim_library_dir(uint8_t *out, size_t cap) {
    size_t len = 0;
#if defined(__wasm__)
    (void)out, (void)cap;
#elif defined(_WIN32)
    __declspec(dllimport) int __stdcall GetModuleHandleExW(unsigned long, const unsigned short *, void **);
    __declspec(dllimport) unsigned long __stdcall GetModuleFileNameW(void *, unsigned short *, unsigned long);
    __declspec(dllimport) int __stdcall WideCharToMultiByte(unsigned, unsigned long, const unsigned short *, int, char *,
                                                            int, const char *, int *);
    static const char here;
    unsigned short wide[1024];
    void *module;
    /* By an address in it, without holding on to it. */
    if (!GetModuleHandleExW(4 | 2, (const unsigned short *)&here, &module)) return 0;
    unsigned long wide_len = GetModuleFileNameW(module, wide, 1024);
    if (wide_len == 0 || wide_len >= 1024) return 0;
    int n = WideCharToMultiByte(65001 /* UTF-8 */, 0, wide, (int)wide_len, (char *)out, (int)cap, NULL, NULL);
    len = n > 0 ? (size_t)n : 0;
#else
    struct { const char *file; void *base; const char *symbol; void *address; } info;
    extern int dladdr(const void *, void *);
    static const char here;
    if (!dladdr(&here, &info) || !info.file) return 0;
    while (info.file[len]) {
        if (len == cap) return 0;
        ((volatile uint8_t *)out)[len] = (uint8_t)info.file[len];
        len++;
    }
#endif
    while (len > 0 && out[len - 1] != '/' && out[len - 1] != '\\') len--;
    return len > 0 ? len - 1 : 0;
}

/* What this library was compiled for and the processor lacks, or NULL. */
static const char *lacking(void) {
#if defined(__x86_64__) && defined(__AVX2__)
    unsigned a = 1, b, c = 0, d, low, high;
    __asm__("cpuid" : "+a"(a), "=b"(b), "+c"(c), "=d"(d));
    /* FMA, OSXSAVE and F16C. */
    const unsigned first = 1u << 12 | 1u << 27 | 1u << 29;
    if ((c & first) != first) return "AVX2";
    __asm__("xgetbv" : "=a"(low), "=d"(high) : "c"(0));
    a = 7, c = 0;
    __asm__("cpuid" : "+a"(a), "=b"(b), "+c"(c), "=d"(d));
    /* AVX2 and BMI2, and that the system saves the registers. */
    if ((b & (1u << 5 | 1u << 8)) != (1u << 5 | 1u << 8) || (low & 6) != 6) return "AVX2";
#ifdef __AVX512F__
    if (!(b & 1u << 16) || (low & 0xe6) != 0xe6) return "AVX-512";
#endif
#elif defined(__aarch64__) && defined(__linux__) && defined(__ARM_FEATURE_DOTPROD)
    extern unsigned long getauxval(unsigned long);
    /* AT_HWCAP: ATOMICS and ASIMDDP. */
    const unsigned long need = 1ul << 8 | 1ul << 20;
    if ((getauxval(16) & need) != need) return "ARMv8.2 dot product";
#endif
    return NULL;
}

/* Whether the processor can run this library. If not, the reason is left as the last error, here
 * because Blood code may already use the missing instructions. */
HIDDEN int32_t artery_shim_can_run(void) {
    const char *what = lacking();
    if (!what) return 1;
    static const char *const parts[] = {
        "not supported: this processor lacks the ", 0, " instructions this build of ArteryDB needs"};
    message_len = 0;
    for (int i = 0; i < 3; i++) {
        for (const char *c = parts[i] ? parts[i] : what; *c; c++) {
            ((volatile uint8_t *)message)[message_len++] = (uint8_t)*c;
        }
    }
    return 0;
}
