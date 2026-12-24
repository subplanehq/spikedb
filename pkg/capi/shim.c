/* What Blood cannot do for itself: keep state per thread, hand out the address of a buffer, and look at
 * the processor. Freestanding, because the WebAssembly build has no C library. */
#include <stddef.h>

/* Not <stdint.h>, which on Linux includes the C library's: with it, building for a Mac from Linux fails. */
typedef unsigned char uint8_t;
typedef int int32_t;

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
