#include <stddef.h>

typedef unsigned char uint8_t;
typedef unsigned short uint16_t;
typedef int int32_t;
typedef unsigned int uint32_t;
typedef unsigned long long uint64_t;
typedef long long int64_t;

#define HIDDEN __attribute__((visibility("hidden")))
#define MESSAGE_MAX 2048

static _Thread_local uint8_t message[MESSAGE_MAX];
static _Thread_local size_t message_len;

HIDDEN void artery_shim_set_error(const uint8_t *text, size_t len) {
    if (!text) {
        message_len = 0;
        return;
    }
    if (len > MESSAGE_MAX) len = MESSAGE_MAX;
    for (size_t i = 0; i < len; i++) ((volatile uint8_t *)message)[i] = text[i];
    message_len = len;
}

HIDDEN size_t artery_shim_get_error(uint8_t *out, size_t cap) {
    if (!out || cap == 0) return message_len;
    size_t n = message_len < cap ? message_len : cap;
    for (size_t i = 0; i < n; i++) ((volatile uint8_t *)out)[i] = message[i];
    return message_len;
}

HIDDEN void artery_shim_set_u64(uint64_t *at, uint64_t value) {
    if (at) *at = value;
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

static _Thread_local int *locks;
static _Thread_local int lock_count, lock_cap;
static _Thread_local uint32_t lane;
static _Thread_local uint64_t version;

extern void *realloc(void *, size_t);
extern void free(void *);

HIDDEN int32_t artery_shim_note_lock(int32_t fd) {
    if (lock_count == lock_cap) {
        if (lock_cap >= 1048576) return 0;
        int next = lock_cap ? lock_cap * 2 : 16;
        int *more = realloc(locks, (size_t)next * sizeof(int));
        if (!more) {
#ifndef _WIN32
            extern int flock(int fd, int how);
            flock(fd, 8);
#endif
            return 0;
        }
        locks = more;
        lock_cap = next;
    }
    locks[lock_count++] = fd;
    return 1;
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
    for (int i = 0; i < PLACES_MAX; i++) __atomic_store_n(&places[i].owner, NULL, __ATOMIC_RELAXED);
    first_waiter = last_waiter = NULL;
    turn = 0;
    lock_count = 0;
    my_turn = 0;
    me.place = 0;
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
    __atomic_store_n(&places[i].owner, &me, __ATOMIC_RELAXED);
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
    if (mine >= 0 && __atomic_load_n(&places[mine].owner, __ATOMIC_RELAXED) == &me) {
        if (!first_waiter || t - places[mine].since < STAY) {
            __atomic_store_n(&places[mine].left, 0, __ATOMIC_RELAXED);
            pthread_mutex_unlock(&gate);
            return;
        }
        struct waiter *longest = first_waiter;
        first_waiter = longest->next;
        if (!first_waiter) last_waiter = NULL;
        __atomic_store_n(&places[mine].owner, longest, __ATOMIC_RELAXED);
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
                if (!__atomic_load_n(&places[i].owner, __ATOMIC_RELAXED) || (left && t > left && t - left > AWAY)) found = i;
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

extern void *malloc(size_t), *calloc(size_t, size_t);
extern void free(void *);
extern void *memcpy(void *, const void *, size_t);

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
    if (!a || !a->release) return;
    struct block *block = a->private_data;
    a->release = NULL;
    for (long long i = 0; i < a->n_children; i++) {
        struct array *child = a->children[i];
        if (child && child->release) child->release(child);
    }
    if (block && __atomic_sub_fetch(&block->used, 1, __ATOMIC_ACQ_REL) == 0) free(block);
}

struct view { const uint8_t *at; size_t len; };

static int take(const struct view *v, uint64_t at, uint64_t n) { return at <= (uint64_t)v->len && n <= (uint64_t)v->len - at; }

static int u16_at(const struct view *v, uint64_t at, uint16_t *out) {
    if (!take(v, at, 2)) return 0;
    const uint8_t *p = v->at + (size_t)at;
    *out = (uint16_t)(p[0] | (unsigned)p[1] << 8);
    return 1;
}

static int u32_at(const struct view *v, uint64_t at, uint32_t *out) {
    if (!take(v, at, 4)) return 0;
    const uint8_t *p = v->at + (size_t)at;
    *out = (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
    return 1;
}

static int u64_at(const struct view *v, uint64_t at, uint64_t *out) {
    uint32_t lo, hi;
    if (!u32_at(v, at, &lo) || !u32_at(v, at + 4, &hi)) return 0;
    *out = (uint64_t)lo | (uint64_t)hi << 32; return 1;
}

static int follow_at(const struct view *v, uint64_t at, uint64_t *out) {
    uint32_t off;
    if (!u32_at(v, at, &off)) return 0;
    uint64_t to = at + (uint64_t)off;
    if (to < at || to > (uint64_t)v->len) return 0;
    *out = to; return 1;
}

static int get_slot(const struct view *v, uint64_t table, unsigned i, uint64_t *out, int *there) {
    if (there) *there = 0;
    if (!take(v, table, 4)) return 0;
    uint32_t raw;
    if (!u32_at(v, table, &raw)) return 0;
    int64_t back = raw <= 0x7fffffffu ? (int64_t)raw : (int64_t)raw - 0x100000000ll;
    int64_t vt_signed = (int64_t)table - back;
    if (vt_signed < 0) return 0;
    uint64_t vt = (uint64_t)vt_signed;
    uint16_t vsize;
    if (!u16_at(v, vt, &vsize)) return 0;
    if (vsize < 4 || !take(v, vt, vsize)) return 0;
    uint64_t pos = 4u + 2u * (uint64_t)i;
    if (pos + 2u > (uint64_t)vsize) return 1;
    uint16_t off;
    if (!u16_at(v, vt + pos, &off)) return 0;
    if (off == 0) return 1;
    uint64_t at = table + (uint64_t)off;
    if (at < table || !take(v, at, 1)) return 0;
    *out = at;
    if (there) *there = 1;
    return 1;
}

static int get_number(const struct view *v, uint64_t table, unsigned i, unsigned width, uint64_t *out) {
    *out = 0;
    if (width == 0 || width > 8) return 0;
    uint64_t at; int there;
    if (!get_slot(v, table, i, &at, &there)) return 0;
    if (!there) return 1;
    if (!take(v, at, width)) return 0;
    uint64_t value = 0;
    for (unsigned k = 0; k < width; k++) value |= (uint64_t)v->at[(size_t)(at + (uint64_t)k)] << (8u * k);
    *out = value; return 1;
}

static int get_subtable(const struct view *v, uint64_t table, unsigned i, uint64_t *out) {
    uint64_t at; int there;
    if (!get_slot(v, table, i, &at, &there)) return 0;
    if (!there) return 0;
    return follow_at(v, at, out);
}

static int get_vector(const struct view *v, uint64_t table, unsigned i, uint64_t elem, uint64_t *start, uint64_t *n) {
    *start = 0; *n = 0;
    uint64_t at; int there;
    if (!get_slot(v, table, i, &at, &there)) return 0;
    if (!there) return 1;
    uint64_t vec;
    if (!follow_at(v, at, &vec)) return 0;
    uint32_t count;
    if (!u32_at(v, vec, &count)) return 0;
    if (elem && (uint64_t)count > ((uint64_t)-1) / elem) return 0;
    uint64_t data = vec + 4u, total = (uint64_t)count * elem;
    if (data < vec || !take(v, data, total)) return 0;
    *start = data; *n = (uint64_t)count; return 1;
}

static int add_u64(uint64_t a, uint64_t b, uint64_t *out) {
    if (b > (uint64_t)-1 - a) return 0;
    *out = a + b; return 1;
}
static int mul_u64(uint64_t a, uint64_t b, uint64_t *out) {
    if (a && b > (uint64_t)-1 / a) return 0;
    *out = a * b; return 1;
}

static const uint8_t type_buffers[22] = {
    [1] = 0, [2] = 2, [3] = 2, [4] = 3, [5] = 3, [6] = 2, [7] = 2, [8] = 2, [9] = 2, [10] = 2,
    [12] = 2, [13] = 1, [15] = 2, [16] = 1, [17] = 2, [18] = 2, [19] = 3, [20] = 3, [21] = 2};

struct building {
    struct array *arrays, **children;
    const void **buffers;
    struct view schema, batch;
    uint64_t arrays_left, nodes_at, nodes_end;
    uint64_t buffers_left, extents_at, extents_end;
    uint64_t children_left;
    const uint8_t *body;
    size_t body_len;
    struct block *block;
};

static struct array *build(struct building *b, uint64_t field, unsigned depth) {
    if (depth > 64u) return NULL;
    if (b->arrays_left == 0 || b->nodes_end < b->nodes_at || b->nodes_end - b->nodes_at < 16) return NULL;
    uint64_t length, nulls;
    if (!u64_at(&b->batch, b->nodes_at, &length) || !u64_at(&b->batch, b->nodes_at + 8, &nulls)) return NULL;
    if (length > 0x7fffffffffffffffull || nulls > 0x7fffffffffffffffull) return NULL;
    b->nodes_at += 16;
    b->arrays_left--;
    uint64_t type_at;
    int type_there;
    if (!get_slot(&b->schema, field, 2, &type_at, &type_there)) return NULL;
    if (!type_there || !take(&b->schema, type_at, 1)) return NULL;
    uint8_t tag = b->schema.at[(size_t)type_at];
    if (tag == 0 || tag >= sizeof type_buffers) return NULL;
    uint8_t nb = type_buffers[tag];
    if (tag != 1 && nb == 0) return NULL;
    if ((uint64_t)nb > b->buffers_left) return NULL;
    if (b->extents_end < b->extents_at || b->extents_end - b->extents_at < (uint64_t)nb * 16u) return NULL;
    struct array *a = b->arrays++;
    a->length = (long long)length; a->null_count = (long long)nulls; a->offset = 0;
    a->n_buffers = nb; a->n_children = 0; a->buffers = b->buffers;
    a->children = NULL; a->dictionary = NULL; a->release = release; a->private_data = b->block;
    for (uint64_t i = 0; i < (uint64_t)nb; i++) {
        uint64_t off, len;
        if (!u64_at(&b->batch, b->extents_at, &off) || !u64_at(&b->batch, b->extents_at + 8, &len)) return NULL;
        b->extents_at += 16;
        if (off > (uint64_t)b->body_len || len > (uint64_t)b->body_len - off) return NULL;
        int absent = i == 0 && len == 0;
        a->buffers[i] = absent ? NULL : b->body + (size_t)off;
    }
    b->buffers += nb;
    b->buffers_left -= nb;
    uint64_t child_start = 0, child_n = 0;
    if (!get_vector(&b->schema, field, 5, 4, &child_start, &child_n)) return NULL;
    if (child_n > b->children_left || child_n > b->arrays_left) return NULL;
    a->n_children = (long long)child_n;
    a->children = b->children;
    b->children += child_n;
    b->children_left -= child_n;
    for (uint64_t i = 0; i < child_n; i++) {
        uint64_t child;
        if (!follow_at(&b->schema, child_start + i * 4u, &child)) return NULL;
        struct array *one = build(b, child, depth + 1u);
        if (!one) return NULL;
        a->children[i] = one;
    }
    return a;
}

static int columns_valid(const uint8_t *columns, size_t columns_len, uint64_t wide) {
    size_t count = columns_len / 4;
    if ((uint64_t)count > wide) return 0;
    if (count == 0) return 1;
    if (!columns) return 0;
    size_t bytes = (size_t)((wide + 7u) / 8u);
    uint8_t *seen = calloc(bytes, 1);
    if (!seen) return 0;
    int ok = 1;
    for (size_t i = 0; i < count; i++) {
        const uint8_t *p = columns + i * 4;
        uint32_t at = (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
        if ((uint64_t)at >= wide || (seen[at / 8] & (uint8_t)(1u << (at % 8)))) {
            ok = 0;
            break;
        }
        seen[at / 8] |= (uint8_t)(1u << (at % 8));
    }
    free(seen);
    return ok;
}

HIDDEN int32_t artery_shim_array(const uint8_t *bytes, size_t len, const uint8_t *columns, size_t columns_len, uint64_t out) {
    if (!bytes || !out || len < 8 || (columns_len % 4) != 0 || (columns_len != 0 && !columns)) return 0;
    struct view whole = {bytes, len};
    uint32_t schema_size;
    if (!u32_at(&whole, 4, &schema_size) || schema_size < 4) return 0;
    uint64_t schema_span = 8u + (uint64_t)schema_size;
    if (schema_span < 8u || schema_span > (uint64_t)len) return 0;
    if ((uint64_t)len - schema_span < 8u) return 0;
    uint32_t batch_size;
    if (!u32_at(&whole, schema_span + 4u, &batch_size) || batch_size < 4) return 0;
    uint64_t batch_meta_at = schema_span + 8u;
    if (batch_meta_at < schema_span || batch_meta_at > (uint64_t)len) return 0;
    if (!take(&whole, batch_meta_at, batch_size)) return 0;
    uint64_t body_off = batch_meta_at + (uint64_t)batch_size;
    if (body_off < batch_meta_at || body_off > (uint64_t)len) return 0;
    size_t body_len = len - (size_t)body_off;
    struct view smeta = {bytes + 8, (size_t)schema_size};
    uint64_t sroot, stable, fields_start = 0, wide = 0;
    if (!follow_at(&smeta, 0, &sroot)) return 0;
    if (!get_subtable(&smeta, sroot, 2, &stable)) return 0;
    if (!get_vector(&smeta, stable, 1, 4, &fields_start, &wide)) return 0;
    if (wide > 1000000u) return 0;
    size_t count = columns_len / 4;
    if ((uint64_t)count > wide || !columns_valid(columns, columns_len, wide)) return 0;
    struct view bmeta = {bytes + (size_t)batch_meta_at, (size_t)batch_size};
    uint64_t broot, rbatch, rows = 0;
    if (!follow_at(&bmeta, 0, &broot)) return 0;
    if (!get_subtable(&bmeta, broot, 2, &rbatch)) return 0;
    if (!get_number(&bmeta, rbatch, 0, 8, &rows) || rows > 0x7fffffffffffffffull) return 0;
    if (wide == 0 && rows > 0) return 0;
    uint64_t nodes_start = 0, arrays = 0, ext_start = 0, buffers = 0;
    if (!get_vector(&bmeta, rbatch, 1, 16, &nodes_start, &arrays)) return 0;
    if (!get_vector(&bmeta, rbatch, 2, 16, &ext_start, &buffers)) return 0;
    if (arrays > 1000000u || buffers > 4000000u || wide > arrays) return 0;
    uint64_t array_bytes, child_ptrs, ptr_count, ptr_bytes, layout_head, total;
    if (!mul_u64(arrays, (uint64_t)sizeof(struct array), &array_bytes)) return 0;
    if (!add_u64(wide, (uint64_t)count, &child_ptrs) || !add_u64(child_ptrs, arrays, &child_ptrs)) return 0;
    if (!add_u64(child_ptrs, buffers, &child_ptrs) || !add_u64(child_ptrs, 1, &ptr_count)) return 0;
    if (!mul_u64(ptr_count, (uint64_t)sizeof(void *), &ptr_bytes)) return 0;
    if (!add_u64((uint64_t)sizeof(struct block), array_bytes, &layout_head)) return 0;
    if (!add_u64(layout_head, ptr_bytes, &layout_head)) return 0;
    if (!add_u64(layout_head, 64, &total) || !add_u64(total, (uint64_t)body_len, &total)) return 0;
    if (total > (uint64_t)(size_t)-1) return 0;
    uint8_t *room = malloc((size_t)total);
    if (!room) return 0;
    uint8_t *copy = room + (size_t)layout_head;
    copy += -(size_t)copy & 63;
    if (body_len) memcpy(copy, bytes + (size_t)body_off, body_len);
    struct block *block = (struct block *)room;
    struct array *array_base = (struct array *)(block + 1);
    struct array **roots = (struct array **)(array_base + arrays), **chosen = roots + wide;
    struct array **child_base = chosen + count;
    const void **buffer_base = (const void **)(child_base + arrays), **none = buffer_base;
    *none = NULL;
    struct building b;
    b.schema = smeta; b.batch = bmeta; b.block = block;
    b.arrays = array_base; b.arrays_left = arrays;
    b.nodes_at = nodes_start; b.nodes_end = nodes_start + arrays * 16u;
    b.extents_at = ext_start; b.extents_end = ext_start + buffers * 16u;
    b.buffers = buffer_base + 1; b.buffers_left = buffers;
    b.children = child_base; b.children_left = arrays;
    b.body = copy; b.body_len = body_len;
    for (uint64_t i = 0; i < wide; i++) {
        uint64_t field;
        if (!follow_at(&smeta, fields_start + i * 4u, &field)) {
            free(room);
            return 0;
        }
        roots[i] = build(&b, field, 0);
        if (!roots[i]) {
            free(room);
            return 0;
        }
    }
    if (b.arrays_left != 0 || b.buffers_left != 0 || b.nodes_at != b.nodes_end || b.extents_at != b.extents_end) {
        free(room);
        return 0;
    }
    block->used = 1;
    for (size_t i = 0; i < count; i++) {
        const uint8_t *p = columns + i * 4;
        uint32_t at = (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
        if ((uint64_t)at >= wide) {
            free(room);
            return 0;
        }
        struct array *root = roots[at];
        chosen[i] = root;
        struct array *next = at + 1u < wide ? roots[at + 1u] : b.arrays;
        if (next <= root) {
            free(room);
            return 0;
        }
        block->used += (uint64_t)(next - root);
    }
    struct array *top = (struct array *)(size_t)out;
    top->length = (long long)rows; top->null_count = 0; top->offset = 0;
    top->n_buffers = 1; top->n_children = (long long)count;
    top->buffers = none; top->children = chosen; top->dictionary = NULL;
    top->release = release; top->private_data = block;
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
