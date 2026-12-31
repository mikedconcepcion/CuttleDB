/* CuttleDB on Trine: a snapshot file's checksum. snap.h says what is written. */
#include "snap.h"
#include <stdlib.h>
#include <string.h>
#if defined(__x86_64__) || defined(__i386__)
#include <cpuid.h>
#include <nmmintrin.h>
#define HAVE_CRC 1
#endif

/* CRC-32C (the polynomial 0x1EDC6F41, reflected) four bits at a time, for a processor without the instruction. */
static uint32_t crc_table(uint32_t c, const uint8_t *p, size_t n)
{
    static const uint32_t T[16] = {
        0x00000000u, 0x105EC76Fu, 0x20BD8EDEu, 0x30E349B1u, 0x417B1DBCu, 0x5125DAD3u, 0x61C69362u, 0x7198540Du,
        0x82F63B78u, 0x92A8FC17u, 0xA24BB5A6u, 0xB21572C9u, 0xC38D26C4u, 0xD3D3E1ABu, 0xE330A81Au, 0xF36E6F75u };
    while (n--) {
        c ^= *p++;
        c = c >> 4 ^ T[c & 15];
        c = c >> 4 ^ T[c & 15];
    }
    return c;
}

#ifdef HAVE_CRC
#ifdef __x86_64__
__attribute__((target("sse4.2"))) static uint32_t crc_fast(uint32_t c, const uint8_t *p, size_t n)
{
    uint64_t x = c, v;
    for (; n >= 8; p += 8, n -= 8) { memcpy(&v, p, 8); x = _mm_crc32_u64(x, v); }
    c = (uint32_t)x;
    while (n--) c = _mm_crc32_u8(c, *p++);
    return c;
}
#else
__attribute__((target("sse4.2"))) static uint32_t crc_fast(uint32_t c, const uint8_t *p, size_t n)
{
    while (n--) c = _mm_crc32_u8(c, *p++);
    return c;
}
#endif
#endif

static uint32_t crc(uint32_t c, const uint8_t *p, size_t n)     /* a running sum: from ~0, and ~ at the end */
{
#ifdef HAVE_CRC
    unsigned a, b, x = 0, d;
    if (n >= 64 && __get_cpuid(1, &a, &b, &x, &d) && x & bit_SSE4_2) return crc_fast(c, p, n);
#endif
    return crc_table(c, p, n);
}

/* ---- writing --------------------------------------------------------------------------------------------------- */
SnapOut *snap_out(FILE *f)
{
    SnapOut *o = malloc(sizeof *o);
    if (!o) return NULL;
    o->f = f; o->sum = ~0u; o->n = o->bad = 0;
    setvbuf(f, NULL, _IONBF, 0);                        /* the pieces are o's */
    return o;
}

static void out_flush(SnapOut *o)
{
    o->sum = crc(o->sum, o->b, (size_t)o->n);
    if (o->n && fwrite(o->b, 1, (size_t)o->n, o->f) != (size_t)o->n) o->bad = 1;
    o->n = 0;
}

int snap_put(SnapOut *o, const void *p, size_t n)
{
    const uint8_t *q = p;
    while (n) {
        size_t k = (size_t)(SNAP_BUF - o->n);
        if (k > n) k = n;
        memcpy(o->b + o->n, q, k);
        o->n += (int)k; q += k; n -= k;
        if (o->n == SNAP_BUF) out_flush(o);
    }
    return !o->bad;
}

static void le32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> 8 * i); }
static uint32_t of_le32(const uint8_t *p)
{
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

int snap_end(SnapOut *o)
{
    out_flush(o);
    uint8_t t[SNAP_TAIL];
    memcpy(t, "CDBSUM01", 8); le32(t + 8, ~o->sum); le32(t + 12, o->sum);
    if (!o->bad && fwrite(t, 1, sizeof t, o->f) != sizeof t) o->bad = 1;
    return !o->bad;
}

/* ---- reading --------------------------------------------------------------------------------------------------- */
static long long size_of(FILE *f)                       /* -1: it cannot be told */
{
#ifdef _WIN32
    return _fseeki64(f, 0, SEEK_END) ? -1 : _ftelli64(f);
#else
    return fseeko(f, 0, SEEK_END) ? -1 : (long long)ftello(f);
#endif
}
static int go_to(FILE *f, long long at)
{
#ifdef _WIN32
    return _fseeki64(f, at, SEEK_SET);
#else
    return fseeko(f, (off_t)at, SEEK_SET);
#endif
}

int snap_look(FILE *f, long long *data, uint32_t *sum)
{
    uint8_t t[SNAP_TAIL];
    setvbuf(f, NULL, _IONBF, 0);                        /* LOAD reads 64 KB at a time itself */
    long long n = size_of(f), left;
    *data = n;
    int got = n >= SNAP_TAIL && !go_to(f, n - SNAP_TAIL) && fread(t, 1, sizeof t, f) == sizeof t;
    if (go_to(f, 0)) { if (n >= 0) return SNAP_DAMAGED; *data = -1; return SNAP_NONE; }
    if (!got || memcmp(t, "CDBSUM01", 8)) return SNAP_NONE;
    *data = left = n - SNAP_TAIL;
    uint8_t *b = malloc(SNAP_BUF);
    if (!b) return SNAP_DAMAGED;                        /* not looked at: not loaded */
    uint32_t c = ~0u;
    while (left > 0) {
        size_t k = left < SNAP_BUF ? (size_t)left : SNAP_BUF, g = fread(b, 1, k, f);
        if (!g) break;
        c = crc(c, b, g); left -= (long long)g;
    }
    free(b);
    *sum = ~c;
    if (go_to(f, 0) || left || of_le32(t + 8) != ~c || of_le32(t + 12) != c) return SNAP_DAMAGED;
    return SNAP_WHOLE;
}

int snap_file(const char *path)
{
    long long data; uint32_t sum;
    FILE *f = fopen(path, "rb");
    if (!f) return SNAP_NONE;
    int r = snap_look(f, &data, &sum);
    fclose(f);
    return r;
}

/* 0 whole, 1 damaged or no snapshot that can be read, 2 a snapshot with no checksum. */
int snap_check_file(const char *path)
{
    long long data = -1; uint32_t sum = 0; uint8_t h[12];
    FILE *f = fopen(path, "rb");
    if (!f) { printf("%s: cannot be opened\n", path); return 1; }
    int r = snap_look(f, &data, &sum);
    int head = fread(h, 1, sizeof h, f) == sizeof h && !memcmp(h, "OTCO", 4);
    fclose(f);
    if (r == SNAP_DAMAGED) {
        printf("%s: DAMAGED: it is not what was saved (its checksum is wrong)\n", path);
        return 1;
    }
    if (!head) { printf("%s: not a CuttleDB snapshot, or its beginning is damaged\n", path); return 1; }
    unsigned tables = (unsigned)of_le32(h + 8);
    if (r == SNAP_NONE) {
        printf("%s: no checksum at its end: written by CuttleDB 1.1.0 or older, or cut short or damaged since "
               "(%lld bytes, %u table%s)\n", path, data, tables, tables == 1 ? "" : "s");
        return 2;
    }
    printf("%s: whole (%lld bytes, %u table%s, checksum %08x)\n", path, data + SNAP_TAIL, tables,
           tables == 1 ? "" : "s", (unsigned)sum);
    return 0;
}
