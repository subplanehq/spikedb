/* Small versions of functions in Blood's standard library, for the WebAssembly module. The library has
 * a path for every length, with vectors as wide as 256 bytes at a time: too much to download for the
 * short names, words and messages this module compares and builds. `wasm-cc` puts calls to these in
 * place of the originals, and `wasm-ld` links them. */
#include <stdint.h>
#include <wasm_simd128.h>

#define SHARED __attribute__((visibility("hidden"), noinline))

/* A Blood `str`. If the top bits of `room` are INSIDE or less, its bytes are in the struct itself, and
 * the low five bits of the top byte are its length. */
typedef struct {
    const uint8_t *bytes;
    uint32_t pad;
    uint64_t len;
    int64_t room;
} Text;
#define INSIDE (-6917529027641081856)

typedef struct {
    const uint8_t *bytes;
    uint32_t len;
} View;

static View view_of(const Text *text) {
    if (text->room < INSIDE) return (View){(const uint8_t *)text, (uint64_t)text->room >> 56 & 31};
    return (View){text->bytes, text->len};
}

/* Which of the browser package's other files are there, which JavaScript says, and which a call has
 * missed, which it is told. Bits, as in pkg/core/extras.blood. */
static volatile int32_t ready, missed;
SHARED int32_t wasm_has_part(int32_t part) {
    if (ready & part) return 1;
    missed |= part;
    return 0;
}
__attribute__((export_name("artery_parts"))) int32_t artery_parts(int32_t there) {
    int32_t asked = missed;
    missed = 0;
    ready |= there;
    return asked;
}

/* Where the bytes of `text` are, and in the high half how many. */
SHARED uint64_t wasm_view(const Text *text) {
    View view = view_of(text);
    return (uint64_t)view.len << 32 | (uint32_t)view.bytes;
}

/* Appends to a Blood `str`. `wasm-cc` writes this one. */
void wasm_push(Text *text, const uint8_t *more, uint64_t len);

/* The first place where `a` and `b` differ, or `n`. */
SHARED uint32_t wasm_differ(const uint8_t *a, const uint8_t *b, uint32_t n) {
    uint32_t i = 0;
    while (n - i >= 16 && wasm_i8x16_all_true(wasm_i8x16_eq(wasm_v128_load(a + i), wasm_v128_load(b + i)))) i += 16;
    while (i < n && a[i] == b[i]) i++;
    return i;
}

SHARED uint32_t wasm_equal(const Text *a, const Text *b) {
    View x = view_of(a), y = view_of(b);
    return x.len == y.len && wasm_differ(x.bytes, y.bytes, x.len) == x.len;
}

/* 0, 1 or 2 as `a` sorts before, with or after `b`. */
SHARED uint32_t wasm_order(const Text *a, const Text *b) {
    View x = view_of(a), y = view_of(b);
    uint32_t n = x.len < y.len ? x.len : y.len, i = wasm_differ(x.bytes, y.bytes, n);
    if (i < n) x.len = x.bytes[i], y.len = y.bytes[i];
    return x.len < y.len ? 0 : x.len > y.len ? 2 : 1;
}

/* Appends `n` in decimal, with a minus sign before it if `minus`. */
SHARED void wasm_push_number(Text *text, uint64_t n, uint32_t minus) {
    uint8_t digits[24], *end = digits + sizeof digits, *at = end;
    do *--at = '0' + n % 10; while (n /= 10);
    if (minus) *--at = '-';
    wasm_push(text, at, end - at);
}

/* Where the first byte from `i` on that is not ASCII is, or `n`. */
SHARED uint32_t wasm_past_ascii(const uint8_t *s, uint32_t i, uint32_t n) {
    while (n - i >= 16 && !wasm_i8x16_bitmask(wasm_v128_load(s + i))) i += 16;
    while (i < n && s[i] < 0x80) i++;
    return i;
}

/* Where the first character that is not valid UTF-8 starts, or `n`. */
SHARED uint32_t wasm_malformed(const uint8_t *s, uint32_t n) {
    uint32_t i = 0;
    while (i < n) {
        if (n - i >= 16 && !wasm_i8x16_bitmask(wasm_v128_load(s + i))) {
            i += 16;
            continue;
        }
        uint32_t first = s[i];
        if (first < 0x80) {
            i++;
            continue;
        }
        uint32_t more = first < 0xE0 ? 1 : first < 0xF0 ? 2 : 3;
        if (first < 0xC2 || first > 0xF4 || n - i <= more) return i;
        uint32_t letter = first & 0x3F >> more;
        for (uint32_t k = 1; k <= more; k++) {
            if ((s[i + k] & 0xC0) != 0x80) return i;
            letter = letter << 6 | (s[i + k] & 0x3F);
        }
        /* Written longer than it needs, half of a surrogate pair, or past the last character. */
        if (more == 2 && (letter < 0x800 || letter >> 11 == 0xD800 >> 11)) return i;
        if (more == 3 && (letter < 0x10000 || letter > 0x10FFFF)) return i;
        i += more + 1;
    }
    return n;
}

/* XXH64, which files are checked with. It fits where Blood keeps an `Xxh64`: 88 bytes. */
typedef struct {
    uint64_t lanes[4];
    uint64_t seed;
    uint64_t total;
    uint8_t rest[32];
} Hash;
_Static_assert(sizeof(Hash) <= 88, "a Hash has to fit in an Xxh64");

#define P1 11400714785074694791u
#define P2 14029467366897019727u
#define P3 1609587929392839161u
#define P4 9650029242287828579u
#define P5 2870177450012600261u

static uint64_t turn(uint64_t x, int by) { return x << by | x >> (64 - by); }

static uint64_t mixed(uint64_t lane, const uint8_t *at) {
    uint64_t word;
    __builtin_memcpy(&word, at, 8);
    return turn(lane + word * P2, 31) * P1;
}

SHARED void wasm_hash_new(Hash *h, uint64_t seed) {
    h->lanes[0] = seed + P1 + P2;
    h->lanes[1] = seed + P2;
    h->lanes[2] = seed;
    h->lanes[3] = seed - P1;
    h->seed = seed;
    h->total = 0;
}

SHARED void wasm_hash_add(Hash *h, const uint8_t *bytes, uint64_t len) {
    uint32_t have = h->total & 31, left = len;
    h->total += len;
    uint64_t a = h->lanes[0], b = h->lanes[1], c = h->lanes[2], d = h->lanes[3];
    while (have + left >= 32) {
        const uint8_t *from = bytes;
        if (have) {
            __builtin_memcpy(h->rest + have, bytes, 32 - have);
            from = h->rest;
        }
        a = mixed(a, from), b = mixed(b, from + 8), c = mixed(c, from + 16), d = mixed(d, from + 24);
        bytes += 32 - have;
        left -= 32 - have;
        have = 0;
    }
    h->lanes[0] = a, h->lanes[1] = b, h->lanes[2] = c, h->lanes[3] = d;
    __builtin_memcpy(h->rest + have, bytes, left);
}

SHARED uint64_t wasm_hash_end(const Hash *h) {
    const uint64_t *lanes = h->lanes;
    uint64_t sum = h->seed + P5;
    if (h->total >= 32) {
        sum = turn(lanes[0], 1) + turn(lanes[1], 7) + turn(lanes[2], 12) + turn(lanes[3], 18);
        for (int i = 0; i < 4; i++) sum = (sum ^ turn(lanes[i] * P2, 31) * P1) * P1 + P4;
    }
    sum += h->total;
    const uint8_t *at = h->rest, *end = at + (h->total & 31);
    for (; end - at >= 8; at += 8) sum = turn(sum ^ mixed(0, at), 27) * P1 + P4;
    if (end - at >= 4) {
        uint32_t word;
        __builtin_memcpy(&word, at, 4);
        sum = turn(sum ^ word * P1, 23) * P2 + P3;
        at += 4;
    }
    for (; at < end; at++) sum = turn(sum ^ *at * P5, 11) * P1;
    sum = (sum ^ sum >> 33) * P2;
    sum = (sum ^ sum >> 29) * P3;
    return sum ^ sum >> 32;
}

SHARED uint64_t wasm_hash(const uint8_t *bytes, uint64_t len, uint64_t seed) {
    Hash h;
    wasm_hash_new(&h, seed);
    wasm_hash_add(&h, bytes, len);
    return wasm_hash_end(&h);
}
