#include <stddef.h>

typedef unsigned char uint8_t;
typedef int int32_t;
typedef unsigned int uint32_t;
typedef unsigned long long uint64_t;

#define HIDDEN __attribute__((visibility("hidden")))
#define MESSAGE_MAX 2048

static _Thread_local uint8_t message[MESSAGE_MAX];
static _Thread_local size_t message_len;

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
#define STOPPED 101

#ifdef __linux__
#pragma weak blood_last_trap_code
#pragma weak blood_last_trap_msg
extern int32_t blood_last_trap_code(void);
extern const char *blood_last_trap_msg(void);
#elif defined(__APPLE__)
__attribute__((weak)) int32_t blood_last_trap_code(void) { return 0; }
__attribute__((weak)) const char *blood_last_trap_msg(void) { return NULL; }
#else
extern int32_t blood_last_trap_code(void);
extern const char *blood_last_trap_msg(void);
#endif

HIDDEN int32_t artery_shim_call(uint32_t op, uint64_t handle, const uint8_t *a, size_t a_len, const uint8_t *b,
                                size_t b_len, const float *vector, size_t dim, uint64_t *out) {
    int32_t status = artery_internal_run(op, handle, a, a_len, b, b_len, vector, dim, out);
    if (status != 0) return status;
#if defined(__linux__) || defined(__APPLE__)
    if (!blood_last_trap_code) return status;
#endif
    if (blood_last_trap_code() == 0) return status;
    static const char before[] = "the call ran out of memory or hit an internal error: ";
    const char *why = blood_last_trap_msg ? blood_last_trap_msg() : NULL;
    message_len = 0;
    for (const char *c = before; *c; c++) message[message_len++] = (uint8_t)*c;
    for (; why && *why && message_len < MESSAGE_MAX; why++) message[message_len++] = (uint8_t)*why;
    return STOPPED;
}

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

HIDDEN void artery_shim_release_locks(void) {
#ifndef _WIN32
    extern int flock(int fd, int how);
    extern int close(int fd);
    while (lock_count > 0) {
        int fd = locks[--lock_count];
        flock(fd, 8);
        close(fd);
    }
#endif
}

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

HIDDEN int32_t artery_shim_start_tidy(uint64_t handle) {
#ifdef _WIN32
    (void)handle;
    return 0;
#else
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

#ifdef __wasm__
HIDDEN int32_t artery_shim_array(const uint8_t *bytes, size_t len, const uint8_t *columns, size_t count, uint64_t out) {
    (void)bytes, (void)len, (void)columns, (void)count, (void)out;
    return 0;
}
HIDDEN void artery_shim_enter(uint64_t most) { (void)most; }
HIDDEN void artery_shim_take_turn(void) {}
HIDDEN void artery_shim_end_turn(void) {}
#else
#ifdef _WIN32
__declspec(dllimport) int __stdcall QueryPerformanceCounter(long long *);
__declspec(dllimport) int __stdcall QueryPerformanceFrequency(long long *);
__declspec(dllimport) void __stdcall Sleep(unsigned long);

static uint64_t now(void) {
    long long ticks, second;
    QueryPerformanceCounter(&ticks);
    QueryPerformanceFrequency(&second);
    return (uint64_t)((double)ticks * 1e9 / (double)second);
}

static void nap(void) { Sleep(1); }
#else
struct moment { long long seconds; long nanos; };

static uint64_t now(void) {
    extern int clock_gettime(int, struct moment *);
#ifdef __APPLE__
    const int monotonic = 6;
#else
    const int monotonic = 1;
#endif
    struct moment t = {0, 0};
    clock_gettime(monotonic, &t);
    return (uint64_t)t.seconds * 1000000000u + (uint64_t)t.nanos;
}

static void nap(void) {
    extern int nanosleep(const struct moment *, struct moment *);
    const struct moment t = {0, 50000};
    nanosleep(&t, NULL);
}
#endif

#define TURN_SPIN 100000u
#define TURN_MAX 1000000u
#define TURN_WAIT 10000000u

static uint64_t turn;
static _Thread_local uint64_t my_turn;

#ifdef _WIN32
HIDDEN void artery_shim_enter(uint64_t most) { (void)most; }
static void step_out(void) {}
#else
#define PLACES_MAX 256
#define STAY 3000000u
#define AWAY 300000u
#define LOOK 2000000
#define STUCK 10000000u

typedef struct { _Alignas(16) uint8_t bytes[128]; } lockable;
extern int pthread_mutex_init(void *, const void *), pthread_mutex_lock(void *), pthread_mutex_unlock(void *);
extern int pthread_cond_init(void *, const void *), pthread_cond_signal(void *), pthread_cond_destroy(void *);
extern int pthread_cond_timedwait(void *, void *, const struct moment *);
extern int pthread_once(void *, void (*)(void)), pthread_atfork(void (*)(void), void (*)(void), void (*)(void));

struct waiter { struct waiter *next; int place, core; lockable wake; };

static struct { const void *owner; uint64_t since, left; } places[PLACES_MAX];
static struct waiter *first_waiter, *last_waiter;
static uint64_t changed;
static lockable gate;
#ifdef __APPLE__
static struct { long sig; uint8_t room[56]; } gate_once = {0x30B1BCBA, {0}};
#else
static int gate_once;
#endif
static _Thread_local struct { int place; } me;

static void empty_gate(void) {
    pthread_mutex_init(&gate, NULL);
    for (int i = 0; i < PLACES_MAX; i++) places[i].owner = NULL;
    first_waiter = last_waiter = NULL;
    turn = 0;
}

static void start_gate(void) {
    empty_gate();
    pthread_atfork(NULL, NULL, empty_gate);
}

#ifdef __linux__
static int this_core(void) {
    extern int sched_getcpu(void);
    return sched_getcpu();
}

static void move_to(int core) {
    extern int sched_getaffinity(int, size_t, void *), sched_setaffinity(int, size_t, const void *);
    unsigned long allowed[16] = {0}, one[16] = {0};
    if (core < 0 || core >= 1024 || sched_getaffinity(0, sizeof allowed, allowed) < 0) return;
    one[core / 64] = 1ul << core % 64;
    if (!(allowed[core / 64] & one[core / 64])) return;
    if (sched_setaffinity(0, sizeof one, one) == 0) sched_setaffinity(0, sizeof allowed, allowed);
}
#else
static int this_core(void) { return -1; }
static void move_to(int core) { (void)core; }
#endif

static void settle(int i, uint64_t t) {
    places[i].owner = &me;
    places[i].since = t;
    __atomic_store_n(&places[i].left, 0, __ATOMIC_RELAXED);
    me.place = i + 1;
    changed = t;
}

HIDDEN void artery_shim_enter(uint64_t most) {
    pthread_once(&gate_once, start_gate);
    int count = most < PLACES_MAX ? (int)most : PLACES_MAX;
    pthread_mutex_lock(&gate);
    uint64_t t = now();
    int mine = me.place - 1;
    if (mine >= 0 && places[mine].owner == &me) {
        if (!first_waiter || t - places[mine].since < STAY) {
            __atomic_store_n(&places[mine].left, 0, __ATOMIC_RELAXED);
            pthread_mutex_unlock(&gate);
            return;
        }
        struct waiter *longest = first_waiter;
        first_waiter = longest->next;
        if (!first_waiter) last_waiter = NULL;
        places[mine].owner = longest;
        __atomic_store_n(&places[mine].left, 0, __ATOMIC_RELAXED);
        longest->place = mine;
        longest->core = this_core();
        pthread_cond_signal(&longest->wake);
    }
    struct waiter self;
    self.next = NULL;
    self.place = -1;
    self.core = -1;
    int queued = 0;
    for (;;) {
        t = now();
        if (self.place >= 0) {
            settle(self.place, t);
            break;
        }
        int found = -1;
        int next = queued ? first_waiter == &self : !first_waiter;
        if (next) {
            for (int i = 0; i < count && found < 0; i++) {
                uint64_t left = __atomic_load_n(&places[i].left, __ATOMIC_RELAXED);
                if (!places[i].owner || (left && t > left && t - left > AWAY)) found = i;
            }
        }
        int stuck = next && queued && t > changed && t - changed > STUCK;
        if (found >= 0 || stuck) {
            if (queued) {
                first_waiter = self.next;
                if (!first_waiter) last_waiter = NULL;
            }
            if (found >= 0) settle(found, t);
            else me.place = 0;
            break;
        }
        if (!queued) {
            pthread_cond_init(&self.wake, NULL);
            if (last_waiter) last_waiter->next = &self;
            else first_waiter = &self;
            last_waiter = &self;
            queued = 1;
        }
        extern int clock_gettime(int, struct moment *);
        struct moment until;
        clock_gettime(0, &until);
        until.nanos += LOOK;
        if (until.nanos >= 1000000000) {
            until.nanos -= 1000000000;
            until.seconds++;
        }
        pthread_cond_timedwait(&self.wake, &gate, &until);
    }
    pthread_mutex_unlock(&gate);
    if (queued) {
        pthread_cond_destroy(&self.wake);
        move_to(self.core);
    }
}

static void step_out(void) {
    int mine = me.place - 1;
    if (mine >= 0 && __atomic_load_n(&places[mine].owner, __ATOMIC_RELAXED) == &me) {
        __atomic_store_n(&places[mine].left, now(), __ATOMIC_RELAXED);
    }
}
#endif

HIDDEN void artery_shim_end_turn(void) {
    uint64_t held = my_turn;
    my_turn = 0;
    if (held) __atomic_compare_exchange_n(&turn, &held, 0, 0, __ATOMIC_RELEASE, __ATOMIC_RELAXED);
    step_out();
}

HIDDEN void artery_shim_take_turn(void) {
    my_turn = 0;
    for (uint64_t start = now(), t = start; t - start < TURN_WAIT; t = now()) {
        uint64_t held = __atomic_load_n(&turn, __ATOMIC_RELAXED);
        if (held == 0 || (t > held && t - held > TURN_MAX)) {
            if (__atomic_compare_exchange_n(&turn, &held, t | 1, 0, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) {
                my_turn = t | 1;
                break;
            }
        }
        if (t - start > TURN_SPIN) nap();
        else
            for (int i = 0; i < 16; i++) {
#if defined(__x86_64__)
                __builtin_ia32_pause();
#elif defined(__aarch64__)
                __asm__ volatile("yield");
#endif
            }
    }
    step_out();
}

struct array {
    long long length, null_count, offset, n_buffers, n_children;
    const void **buffers;
    struct array **children;
    struct array *dictionary;
    void (*release)(struct array *);
    void *private_data;
};

struct block { uint64_t used; };

static void release(struct array *a) {
    extern void free(void *);
    struct block *block = a->private_data;
    for (long long i = 0; i < a->n_children; i++) {
        struct array *child = a->children[i];
        if (child->release) child->release(child);
    }
    a->release = NULL;
    if (__atomic_sub_fetch(&block->used, 1, __ATOMIC_ACQ_REL) == 0) free(block);
}

static uint32_t u32(const uint8_t *at) { return at[0] | (uint32_t)at[1] << 8 | (uint32_t)at[2] << 16 | (uint32_t)at[3] << 24; }
static uint64_t u64(const uint8_t *at) { return u32(at) | (uint64_t)u32(at + 4) << 32; }

static const uint8_t *slot(const uint8_t *table, unsigned i) {
    const uint8_t *layout = table - (int32_t)u32(table);
    unsigned size = layout[0] | (unsigned)layout[1] << 8;
    if (4 + 2 * i >= size) return NULL;
    unsigned at = layout[4 + 2 * i] | (unsigned)layout[5 + 2 * i] << 8;
    return at ? table + at : NULL;
}

static const uint8_t *follow(const uint8_t *at) { return at + u32(at); }

struct building {
    struct array *arrays, **children;
    const void **buffers;
    const uint8_t *node, *extent;
    const uint8_t *body;
    struct block *block;
};

static struct array *build(struct building *b, const uint8_t *field) {
    static const uint8_t buffers[] = {
        [1] = 0, [2] = 2, [3] = 2, [4] = 3, [5] = 3, [6] = 2, [7] = 2, [8] = 2, [9] = 2, [10] = 2,
        [12] = 2, [13] = 1, [15] = 2, [16] = 1, [17] = 2, [18] = 2};
    const uint8_t *type = slot(field, 2), *inner = slot(field, 5);
    struct array *a = b->arrays++;
    a->length = (long long)u64(b->node);
    a->null_count = (long long)u64(b->node + 8);
    b->node += 16;
    a->offset = 0;
    a->dictionary = NULL;
    a->release = release;
    a->private_data = b->block;
    a->buffers = b->buffers;
    a->n_buffers = type && *type < sizeof buffers ? buffers[*type] : 0;
    b->buffers += a->n_buffers;
    for (long long i = 0; i < a->n_buffers; i++, b->extent += 16) {
        int absent = i == 0 && u64(b->extent + 8) == 0;
        a->buffers[i] = absent ? NULL : b->body + u64(b->extent);
    }
    const uint8_t *fields = inner ? follow(inner) : NULL;
    a->n_children = fields ? u32(fields) : 0;
    a->children = b->children;
    b->children += a->n_children;
    for (long long i = 0; i < a->n_children; i++) a->children[i] = build(b, follow(fields + 4 + 4 * i));
    return a;
}

HIDDEN int32_t artery_shim_array(const uint8_t *bytes, size_t len, const uint8_t *columns, size_t columns_len, uint64_t out) {
    extern void *malloc(size_t);
    extern void *memcpy(void *, const void *, size_t);
    const uint8_t *schema = bytes + 8, *batch = schema + u32(bytes + 4);
    if (u32(batch + 4) == 0) return 0;
    const uint8_t *body = batch + 8 + u32(batch + 4);
    const uint8_t *fields = follow(slot(follow(slot(follow(schema), 2)), 1));
    batch = follow(slot(follow(batch + 8), 2));
    const uint8_t *nodes = follow(slot(batch, 1)), *extents = follow(slot(batch, 2));
    size_t arrays = u32(nodes), buffers = u32(extents), wide = u32(fields), count = columns_len / 4;
    for (size_t i = 0; i < count; i++) {
        if (u32(columns + 4 * i) >= wide) return 0;
        for (size_t k = 0; k < i; k++) {
            if (u32(columns + 4 * k) == u32(columns + 4 * i)) return 0;
        }
    }
    size_t body_len = len - (size_t)(body - bytes);
    size_t lists = arrays + wide + count;
    size_t head = sizeof(struct block) + arrays * sizeof(struct array) + (lists + buffers + 1) * sizeof(void *);
    uint8_t *room = malloc(head + 64 + body_len);
    if (!room) return 0;
    uint8_t *copy = room + head;
    copy += -(size_t)copy & 63;
    memcpy(copy, body, body_len);

    struct block *block = (struct block *)room;
    struct building b;
    b.block = block;
    b.arrays = (struct array *)(block + 1);
    b.children = (struct array **)(b.arrays + arrays);
    b.buffers = (const void **)(b.children + lists);
    b.node = nodes + 4;
    b.extent = extents + 4;
    b.body = copy;
    struct array **all = b.children, **chosen = all + wide;
    b.children = chosen + count;
    struct array *top = (struct array *)(size_t)out;
    const void **none = b.buffers++;
    *none = NULL;
    for (size_t i = 0; i < wide; i++) all[i] = build(&b, follow(fields + 4 + 4 * i));
    block->used = 1;
    for (size_t i = 0; i < count; i++) {
        size_t at = u32(columns + 4 * i);
        chosen[i] = all[at];
        block->used += (uint64_t)((at + 1 < wide ? all[at + 1] : b.arrays) - all[at]);
    }
    top->length = slot(batch, 0) ? (long long)u64(slot(batch, 0)) : 0;
    top->null_count = 0;
    top->offset = 0;
    top->n_buffers = 1;
    top->n_children = (long long)count;
    top->buffers = none;
    top->children = chosen;
    top->dictionary = NULL;
    top->release = release;
    top->private_data = block;
    return 1;
}
#endif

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
    if (!GetModuleHandleExW(4 | 2, (const unsigned short *)&here, &module)) return 0;
    unsigned long wide_len = GetModuleFileNameW(module, wide, 1024);
    if (wide_len == 0 || wide_len >= 1024) return 0;
    int n = WideCharToMultiByte(65001, 0, wide, (int)wide_len, (char *)out, (int)cap, NULL, NULL);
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

static const char *lacking(void) {
#if defined(__x86_64__) && defined(__AVX2__)
    unsigned a = 1, b, c = 0, d, low, high;
    __asm__("cpuid" : "+a"(a), "=b"(b), "+c"(c), "=d"(d));
    const unsigned first = 1u << 12 | 1u << 27 | 1u << 29;
    if ((c & first) != first) return "AVX2";
    __asm__("xgetbv" : "=a"(low), "=d"(high) : "c"(0));
    a = 7, c = 0;
    __asm__("cpuid" : "+a"(a), "=b"(b), "+c"(c), "=d"(d));
    if ((b & (1u << 5 | 1u << 8)) != (1u << 5 | 1u << 8) || (low & 6) != 6) return "AVX2";
#ifdef __AVX512F__
    if (!(b & 1u << 16) || (low & 0xe6) != 0xe6) return "AVX-512";
#endif
#elif defined(__aarch64__) && defined(__linux__) && defined(__ARM_FEATURE_DOTPROD)
    extern unsigned long getauxval(unsigned long);
    const unsigned long need = 1ul << 8 | 1ul << 20;
    if ((getauxval(16) & need) != need) return "ARMv8.2 dot product";
#endif
    return NULL;
}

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
