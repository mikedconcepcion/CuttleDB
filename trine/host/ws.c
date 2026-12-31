/* The WebSocket handshake's key. SHA-1 and base64 are 0.9.0's, as they are
 * (cuttledb.c at 073befb, lines 3429-3518), so Sec-WebSocket-Accept is computed the same way. */
#include "srv.h"
#include <string.h>

#define WS_GUID "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  /* RFC 6455 magic */

/* SHA-1 (FIPS 180-1). Small reference implementation. */
typedef struct { uint32_t s[5]; uint64_t bits; uint8_t buf[64]; uint32_t blen; } SHA1;

static uint32_t sha1_rol(uint32_t v, int n) { return (v << n) | (v >> (32 - n)); }

static void sha1_block(SHA1 *c, const uint8_t *d) {
    uint32_t w[80];
    for (int i = 0; i < 16; i++)
        w[i] = ((uint32_t)d[i*4] << 24) | ((uint32_t)d[i*4+1] << 16)
             | ((uint32_t)d[i*4+2] << 8) | (uint32_t)d[i*4+3];
    for (int i = 16; i < 80; i++)
        w[i] = sha1_rol(w[i-3] ^ w[i-8] ^ w[i-14] ^ w[i-16], 1);
    uint32_t a = c->s[0], b = c->s[1], cc = c->s[2], dd = c->s[3], e = c->s[4];
    for (int i = 0; i < 80; i++) {
        uint32_t f, k;
        if (i < 20)      { f = (b & cc) | ((~b) & dd);   k = 0x5A827999; }
        else if (i < 40) { f = b ^ cc ^ dd;              k = 0x6ED9EBA1; }
        else if (i < 60) { f = (b & cc) | (b & dd) | (cc & dd); k = 0x8F1BBCDC; }
        else             { f = b ^ cc ^ dd;              k = 0xCA62C1D6; }
        uint32_t t = sha1_rol(a, 5) + f + e + k + w[i];
        e = dd; dd = cc; cc = sha1_rol(b, 30); b = a; a = t;
    }
    c->s[0] += a; c->s[1] += b; c->s[2] += cc; c->s[3] += dd; c->s[4] += e;
}

static void sha1_init(SHA1 *c) {
    c->s[0] = 0x67452301; c->s[1] = 0xEFCDAB89; c->s[2] = 0x98BADCFE;
    c->s[3] = 0x10325476; c->s[4] = 0xC3D2E1F0;
    c->bits = 0; c->blen = 0;
}

static void sha1_update(SHA1 *c, const void *data, size_t n) {
    const uint8_t *p = (const uint8_t *)data;
    c->bits += (uint64_t)n * 8;
    while (n > 0) {
        uint32_t take = 64 - c->blen;
        if (take > n) take = (uint32_t)n;
        memcpy(c->buf + c->blen, p, take);
        c->blen += take; p += take; n -= take;
        if (c->blen == 64) { sha1_block(c, c->buf); c->blen = 0; }
    }
}

static void sha1_final(SHA1 *c, uint8_t out[20]) {
    c->buf[c->blen++] = 0x80;
    if (c->blen > 56) {
        while (c->blen < 64) c->buf[c->blen++] = 0;
        sha1_block(c, c->buf); c->blen = 0;
    }
    while (c->blen < 56) c->buf[c->blen++] = 0;
    uint64_t bits = c->bits;
    for (int i = 7; i >= 0; i--) c->buf[c->blen++] = (uint8_t)(bits >> (i*8));
    sha1_block(c, c->buf);
    for (int i = 0; i < 5; i++) {
        out[i*4]   = (uint8_t)(c->s[i] >> 24);
        out[i*4+1] = (uint8_t)(c->s[i] >> 16);
        out[i*4+2] = (uint8_t)(c->s[i] >> 8);
        out[i*4+3] = (uint8_t)(c->s[i]);
    }
}

static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static int base64_encode(const uint8_t *in, int n, char *out, int outcap) {
    int need = ((n + 2) / 3) * 4 + 1;
    if (outcap < need) return -1;
    int oi = 0;
    for (int i = 0; i < n; i += 3) {
        uint32_t v = ((uint32_t)in[i]) << 16;
        if (i + 1 < n) v |= ((uint32_t)in[i+1]) << 8;
        if (i + 2 < n) v |= ((uint32_t)in[i+2]);
        out[oi++] = B64[(v >> 18) & 0x3F];
        out[oi++] = B64[(v >> 12) & 0x3F];
        out[oi++] = (i + 1 < n) ? B64[(v >> 6) & 0x3F] : '=';
        out[oi++] = (i + 2 < n) ? B64[v & 0x3F]        : '=';
    }
    out[oi] = '\0';
    return oi;
}

/* Sec-WebSocket-Accept = base64(sha1(key + WS_GUID)), as 0.9's compute_ws_accept. out holds 32+1 bytes. */
int ws_accept_key(const char *key, char *out)
{
    SHA1 ctx; sha1_init(&ctx);
    sha1_update(&ctx, key, strlen(key));
    sha1_update(&ctx, WS_GUID, 36);
    uint8_t digest[20]; sha1_final(&ctx, digest);
    return base64_encode(digest, 20, out, 32);
}
