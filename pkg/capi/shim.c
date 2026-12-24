/* What Blood cannot do for itself: keep state per thread, hand out the address of a buffer, and carry
 * on after a call that was stopped. The WebAssembly build has no C library, and only the first two. */
#include <stddef.h>
#include <stdint.h>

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
#include <sys/file.h>
#include <unistd.h>

#define STOPPED 101 /* as in capi.blood */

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

HIDDEN void artery_shim_note_lock(int32_t fd) {
    if (lock_count < LOCKS_MAX) locks[lock_count++] = fd;
}

HIDDEN void artery_shim_forget_lock(int32_t fd) {
    for (int i = 0; i < lock_count; i++) {
        if (locks[i] == fd) locks[i--] = locks[--lock_count];
    }
}

/* The descriptors belong to a table that nothing can reach any more, so they are closed too. */
HIDDEN void artery_shim_release_locks(void) {
    while (lock_count > 0) {
        int fd = locks[--lock_count];
        flock(fd, LOCK_UN);
        close(fd);
    }
}

HIDDEN void artery_shim_note_lane(uint32_t number) { lane = number; }

HIDDEN uint32_t artery_shim_take_lane(void) {
    uint32_t number = lane;
    lane = 0;
    return number;
}
#endif
