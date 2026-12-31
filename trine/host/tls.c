/* cuttledb_tls.c — TLS bridge for CuttleDB.
 *
 * Gated by CUTTLEDB_WITH_TLS=1 at build time. Uses vendored BearSSL
 * (src/vm/vendor/bearssl/) to provide TLS 1.2 in front of the existing
 * line protocol. Wire protocol is unchanged inside the TLS tunnel —
 * verbs, framing, error replies all the same.
 *
 * Capabilities (v0.9.0):
 *   - RSA *or* EC server certificate / private key (auto-detected)
 *   - Configurable cipher allow-list (--tls-ciphers); default = BearSSL
 *     "full" profile (forward-secret GCM + ChaCha20 suites)
 *   - Optional mutual TLS: --tls-client-ca makes a valid client cert
 *     MANDATORY, validated against the supplied CA bundle
 *   - Hot-reload: certs/keys are re-read when their mtime advances, with
 *     reference-counted generations so live connections never see a
 *     use-after-free during rotation (designed for short-lived certs)
 *   - Single cert or chain up to 8 supported
 *   - PKCS#8 / raw RSA / SEC1 EC private key PEM
 *
 * OCSP stapling is intentionally NOT implemented: vendored BearSSL has no
 * server-side stapling API and the revocation threat is covered by
 * short-lived certs + hot-reload + mTLS (see TLS_DESIGN.md).
 *
 * The bridge exposes a void* per-conn handle so cuttledb.c doesn't need
 * to #include any BearSSL headers — TcpConn carries `void *tls_ctx`,
 * we cast inside this file.
 */
/* 0.9.0's cuttledb_tls.c (073befb) as it is, but for the build gate (CDB_WITH_TLS) and
 * the header (srv.h).
 * Its reading and sending are rewritten (the end of this file). 0.9.0 drove the engine through
 * br_sslio from two threads at once, the connection's own (reading) and whichever thread pushed an event to it. */
#ifdef CDB_WITH_TLS

#include "bearssl.h"

#include "srv.h"
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <time.h>
#include <sys/stat.h>

#ifdef _WIN32
  #include <winsock2.h>
  #include <windows.h>
#else
  #include <sys/socket.h>
  #include <unistd.h>
  #include <pthread.h>
#endif

#define MAX_CERT_CHAIN 8
#define MAX_CIPHERS    16
#define MAX_CLIENT_CA  8

/* ── Cross-platform mutex guarding the live cert/key generation ─────── */

#ifdef _WIN32
  static CRITICAL_SECTION g_creds_cs;
  static int              g_creds_cs_init = 0;
  #define CREDS_LOCK_INIT() do { if (!g_creds_cs_init) { \
        InitializeCriticalSection(&g_creds_cs); g_creds_cs_init = 1; } } while (0)
  #define CREDS_LOCK()   EnterCriticalSection(&g_creds_cs)
  #define CREDS_UNLOCK() LeaveCriticalSection(&g_creds_cs)
#else
  static pthread_mutex_t  g_creds_mx = PTHREAD_MUTEX_INITIALIZER;
  #define CREDS_LOCK_INIT() ((void)0)
  #define CREDS_LOCK()   pthread_mutex_lock(&g_creds_mx)
  #define CREDS_UNLOCK() pthread_mutex_unlock(&g_creds_mx)
#endif

/* ── Reference-counted cert/key generation ──────────────────────────── *
 * br_ssl_server_init_full_* stores *pointers* to the chain + key inside
 * the per-connection SSL context, which outlives alloc_conn. So we can't
 * free a generation until every connection that referenced it is gone.
 * Each generation carries a refcount; alloc_conn takes a ref, free_conn
 * drops one, and a hot-reload that swaps the "current" generation drops
 * the current-ref. The last drop frees. */
typedef struct {
    int                  refcount;
    int                  skey_type;            /* BR_KEYTYPE_RSA / _EC */
    size_t               chain_n;
    br_x509_certificate  chain[MAX_CERT_CHAIN];/* .data malloc'd, owned   */
    br_rsa_private_key   rsa;                  /* p/q/dp/dq/iq malloc'd    */
    br_ec_private_key    ec;                   /* x malloc'd               */
} tls_creds;

/* ── Process-wide TLS config ────────────────────────────────────────── */

static int        g_tls_enabled = 0;
static tls_creds *g_creds       = NULL;        /* current generation       */

/* Paths + mtimes for hot-reload. Touched only by the single-threaded
   accept loop (set once at startup, polled by maybe_reload). */
static char  g_cert_path[1024] = {0};
static char  g_key_path[1024]  = {0};
static long  g_cert_mtime = -1;
static long  g_key_mtime  = -1;

/* Cipher allow-list (empty => BearSSL profile default). */
static uint16_t g_cipher_suites[MAX_CIPHERS];
static size_t   g_cipher_n = 0;

/* Client-CA trust anchors for mTLS (stable; loaded once, never reloaded). */
static br_x509_trust_anchor g_client_tas[MAX_CLIENT_CA];
static size_t               g_client_ta_n = 0;

/* ── Per-connection state (heap-allocated; held as void* on TcpConn) ── */

typedef struct {
    br_ssl_server_context sc;
    br_x509_minimal_context xc;     /* client-cert validator (mTLS only)  */
    unsigned char         iobuf[BR_SSL_BUFSIZE_BIDI];
    tls_creds            *creds;    /* generation this conn pinned          */
    int                   fd;
    int                   closed;
    Conn                 *owner;    /* its lock is this engine's lock */
} OctoTlsConn;

/* ── Sock I/O callbacks for BearSSL ─────────────────────────────────── */

/* (0.9.0's two callbacks for br_sslio are gone with it: the end of this file.) */

/* ── small helpers ──────────────────────────────────────────────────── */

/* malloc a copy of `len` bytes (len==0 => 1-byte buffer). 0 OK, -1 OOM. */
static int dup_comp(unsigned char **dst, size_t *dstlen,
                    const unsigned char *src, size_t len) {
    unsigned char *b = (unsigned char *)malloc(len ? len : 1);
    if (!b) return -1;
    if (len) memcpy(b, src, len);
    *dst = b;
    *dstlen = len;
    return 0;
}

static int ci_eq(const char *a, const char *b) {
    for (; *a && *b; a++, b++) {
        char ca = *a, cb = *b;
        if (ca >= 'a' && ca <= 'z') ca = (char)(ca - 32);
        if (cb >= 'a' && cb <= 'z') cb = (char)(cb - 32);
        if (ca != cb) return 0;
    }
    return *a == 0 && *b == 0;
}

static long file_mtime(const char *path) {
    struct stat st;
    if (stat(path, &st) != 0) return -1;
    return (long)st.st_mtime;
}

/* Unix time -> BearSSL x509 (days since 0 AD, seconds since midnight). */
static void now_x509(uint32_t *days, uint32_t *secs) {
    time_t t = time(NULL);
    if (t < 0) t = 0;
    *days = (uint32_t)(t / 86400) + 719528;
    *secs = (uint32_t)(t % 86400);
}

/* ── PEM decoding ───────────────────────────────────────────────────── */

typedef struct {
    unsigned char *buf;
    size_t         cap;
    size_t         len;
} byte_acc;

static void acc_init(byte_acc *a)  { a->buf = NULL; a->cap = 0; a->len = 0; }
static void acc_reset(byte_acc *a) { a->len = 0; }
static void acc_free(byte_acc *a)  { if (a->buf) free(a->buf);
                                     a->buf = NULL; a->cap = 0; a->len = 0; }

static void acc_append(void *ctx, const void *data, size_t len) {
    byte_acc *a = (byte_acc *)ctx;
    if (a->len + len > a->cap) {
        size_t nc = a->cap ? a->cap * 2 : 4096;
        while (nc < a->len + len) nc *= 2;
        unsigned char *nb = (unsigned char *)realloc(a->buf, nc);
        if (!nb) return;
        a->buf = nb; a->cap = nc;
    }
    memcpy(a->buf + a->len, data, len);
    a->len += len;
}

static unsigned char *read_file_all(const char *path, size_t *out_len) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return NULL; }
    long sz = ftell(f);
    if (sz < 0) { fclose(f); return NULL; }
    if (fseek(f, 0, SEEK_SET) != 0) { fclose(f); return NULL; }
    unsigned char *buf = (unsigned char *)malloc((size_t)sz + 1);
    if (!buf) { fclose(f); return NULL; }
    size_t rd = fread(buf, 1, (size_t)sz, f);
    fclose(f);
    if (rd != (size_t)sz) { free(buf); return NULL; }
    buf[sz] = 0;
    *out_len = (size_t)sz;
    return buf;
}

/* ── generation lifecycle ───────────────────────────────────────────── */

static void free_creds(tls_creds *cr) {
    if (!cr) return;
    for (size_t i = 0; i < cr->chain_n; i++) free(cr->chain[i].data);
    if (cr->skey_type == BR_KEYTYPE_RSA) {
        free(cr->rsa.p); free(cr->rsa.q); free(cr->rsa.dp);
        free(cr->rsa.dq); free(cr->rsa.iq);
    } else if (cr->skey_type == BR_KEYTYPE_EC) {
        free(cr->ec.x);
    }
    free(cr);
}

/* Walk PEM stream; append each CERTIFICATE to cr->chain. 0 OK, -1 err. */
static int load_cert_chain_into(tls_creds *cr,
                                const unsigned char *pem, size_t pem_len) {
    br_pem_decoder_context dec;
    br_pem_decoder_init(&dec);
    byte_acc acc; acc_init(&acc);
    int collecting = 0;
    cr->chain_n = 0;

    size_t off = 0;
    while (off < pem_len) {
        size_t pushed = br_pem_decoder_push(&dec, pem + off, pem_len - off);
        off += pushed;
        for (;;) {
            int ev = br_pem_decoder_event(&dec);
            if (ev == 0) break;
            if (ev == BR_PEM_BEGIN_OBJ) {
                const char *name = br_pem_decoder_name(&dec);
                collecting = (strncmp(name, "CERTIFICATE", 11) == 0
                              && (name[11] == '\0' || name[11] == '-'));
                if (collecting) {
                    acc_reset(&acc);
                    br_pem_decoder_setdest(&dec, acc_append, &acc);
                } else {
                    br_pem_decoder_setdest(&dec, NULL, NULL);
                }
            } else if (ev == BR_PEM_END_OBJ) {
                if (collecting && acc.len > 0) {
                    if (cr->chain_n >= MAX_CERT_CHAIN) {
                        acc_free(&acc);
                        fprintf(stderr,
                            "cuttledb_tls: cert chain longer than %d unsupported\n",
                            MAX_CERT_CHAIN);
                        return -1;
                    }
                    cr->chain[cr->chain_n].data     = acc.buf;
                    cr->chain[cr->chain_n].data_len = acc.len;
                    cr->chain_n++;
                    acc.buf = NULL; acc.cap = 0; acc.len = 0;
                }
                collecting = 0;
            } else if (ev == BR_PEM_ERROR) {
                acc_free(&acc);
                fprintf(stderr, "cuttledb_tls: PEM parse error in cert file\n");
                return -1;
            }
        }
        if (pushed == 0) break;
    }
    acc_free(&acc);
    if (cr->chain_n == 0) {
        fprintf(stderr, "cuttledb_tls: no CERTIFICATE blocks found\n");
        return -1;
    }
    return 0;
}

/* Walk PEM stream; first PRIVATE KEY object -> cr->rsa or cr->ec
   (auto-detected). 0 OK, -1 err. */
static int load_private_key_into(tls_creds *cr,
                                 const unsigned char *pem, size_t pem_len) {
    br_pem_decoder_context dec;
    br_pem_decoder_init(&dec);
    byte_acc acc; acc_init(&acc);
    int collecting = 0, got = 0;

    size_t off = 0;
    while (off < pem_len && !got) {
        size_t pushed = br_pem_decoder_push(&dec, pem + off, pem_len - off);
        off += pushed;
        for (;;) {
            int ev = br_pem_decoder_event(&dec);
            if (ev == 0) break;
            if (ev == BR_PEM_BEGIN_OBJ) {
                const char *name = br_pem_decoder_name(&dec);
                collecting = (strstr(name, "PRIVATE KEY") != NULL);
                br_pem_decoder_setdest(&dec,
                    collecting ? acc_append : NULL,
                    collecting ? (void *)&acc : NULL);
                if (collecting) acc_reset(&acc);
            } else if (ev == BR_PEM_END_OBJ) {
                if (collecting && acc.len > 0) {
                    br_skey_decoder_context sd;
                    br_skey_decoder_init(&sd);
                    br_skey_decoder_push(&sd, acc.buf, acc.len);
                    int err = br_skey_decoder_last_error(&sd);
                    if (err != 0) {
                        fprintf(stderr,
                            "cuttledb_tls: private key decode error %d\n", err);
                        acc_free(&acc);
                        return -1;
                    }
                    int kt = br_skey_decoder_key_type(&sd);
                    if (kt == BR_KEYTYPE_RSA) {
                        const br_rsa_private_key *s = br_skey_decoder_get_rsa(&sd);
                        cr->skey_type   = BR_KEYTYPE_RSA;
                        cr->rsa.n_bitlen = s->n_bitlen;
                        if (dup_comp(&cr->rsa.p,  &cr->rsa.plen,  s->p,  s->plen)  ||
                            dup_comp(&cr->rsa.q,  &cr->rsa.qlen,  s->q,  s->qlen)  ||
                            dup_comp(&cr->rsa.dp, &cr->rsa.dplen, s->dp, s->dplen) ||
                            dup_comp(&cr->rsa.dq, &cr->rsa.dqlen, s->dq, s->dqlen) ||
                            dup_comp(&cr->rsa.iq, &cr->rsa.iqlen, s->iq, s->iqlen)) {
                            fprintf(stderr, "cuttledb_tls: OOM copying RSA key\n");
                            acc_free(&acc);
                            return -1;
                        }
                        got = 1;
                    } else if (kt == BR_KEYTYPE_EC) {
                        const br_ec_private_key *s = br_skey_decoder_get_ec(&sd);
                        cr->skey_type = BR_KEYTYPE_EC;
                        cr->ec.curve  = s->curve;
                        if (dup_comp(&cr->ec.x, &cr->ec.xlen, s->x, s->xlen)) {
                            fprintf(stderr, "cuttledb_tls: OOM copying EC key\n");
                            acc_free(&acc);
                            return -1;
                        }
                        got = 1;
                    } else {
                        fprintf(stderr,
                            "cuttledb_tls: unsupported private key type %d\n", kt);
                        acc_free(&acc);
                        return -1;
                    }
                }
                collecting = 0;
            } else if (ev == BR_PEM_ERROR) {
                acc_free(&acc);
                fprintf(stderr, "cuttledb_tls: PEM parse error in key file\n");
                return -1;
            }
        }
        if (pushed == 0) break;
    }
    acc_free(&acc);
    if (!got) {
        fprintf(stderr, "cuttledb_tls: no PRIVATE KEY block found\n");
        return -1;
    }
    return 0;
}

/* Build a fresh generation from cert+key files. NULL on any failure. */
static tls_creds *build_creds_from_files(const char *certp, const char *keyp) {
    size_t cl = 0, kl = 0;
    unsigned char *cpem = read_file_all(certp, &cl);
    if (!cpem) {
        fprintf(stderr, "cuttledb_tls: cannot read cert file '%s'\n", certp);
        return NULL;
    }
    unsigned char *kpem = read_file_all(keyp, &kl);
    if (!kpem) {
        fprintf(stderr, "cuttledb_tls: cannot read key file '%s'\n", keyp);
        free(cpem);
        return NULL;
    }
    tls_creds *cr = (tls_creds *)calloc(1, sizeof(tls_creds));
    if (!cr) { free(cpem); free(kpem); return NULL; }
    cr->refcount = 1;                     /* the "current" reference          */
    int rc = load_cert_chain_into(cr, cpem, cl);
    if (rc == 0) rc = load_private_key_into(cr, kpem, kl);
    free(cpem);
    free(kpem);
    if (rc != 0) { free_creds(cr); return NULL; }
    return cr;
}

/* ── client-CA trust anchors (mTLS) ─────────────────────────────────── */

/* Decode one DER cert into a trust anchor appended to g_client_tas. */
static int add_trust_anchor_from_der(const unsigned char *der, size_t derlen) {
    if (g_client_ta_n >= MAX_CLIENT_CA) {
        fprintf(stderr, "cuttledb_tls: more than %d client CAs unsupported\n",
                MAX_CLIENT_CA);
        return -1;
    }
    byte_acc dn; acc_init(&dn);
    br_x509_decoder_context dc;
    br_x509_decoder_init(&dc, acc_append, &dn);
    br_x509_decoder_push(&dc, der, derlen);
    int err = br_x509_decoder_last_error(&dc);
    if (err != 0) {
        fprintf(stderr, "cuttledb_tls: client-CA decode error %d\n", err);
        acc_free(&dn);
        return -1;
    }
    br_x509_pkey *pk = br_x509_decoder_get_pkey(&dc);
    if (!pk) { acc_free(&dn); return -1; }

    br_x509_trust_anchor *ta = &g_client_tas[g_client_ta_n];
    memset(ta, 0, sizeof(*ta));
    ta->dn.data = dn.buf;                 /* take ownership of the DN buffer  */
    ta->dn.len  = dn.len;
    dn.buf = NULL;
    ta->flags = br_x509_decoder_isCA(&dc) ? BR_X509_TA_CA : 0;
    ta->pkey.key_type = pk->key_type;
    if (pk->key_type == BR_KEYTYPE_RSA) {
        if (dup_comp(&ta->pkey.key.rsa.n, &ta->pkey.key.rsa.nlen,
                     pk->key.rsa.n, pk->key.rsa.nlen) ||
            dup_comp(&ta->pkey.key.rsa.e, &ta->pkey.key.rsa.elen,
                     pk->key.rsa.e, pk->key.rsa.elen)) {
            free(ta->dn.data);
            return -1;
        }
    } else if (pk->key_type == BR_KEYTYPE_EC) {
        ta->pkey.key.ec.curve = pk->key.ec.curve;
        if (dup_comp(&ta->pkey.key.ec.q, &ta->pkey.key.ec.qlen,
                     pk->key.ec.q, pk->key.ec.qlen)) {
            free(ta->dn.data);
            return -1;
        }
    } else {
        fprintf(stderr, "cuttledb_tls: client-CA has unsupported key type %d\n",
                pk->key_type);
        free(ta->dn.data);
        return -1;
    }
    g_client_ta_n++;
    return 0;
}

/* Walk a CA-bundle PEM; turn each CERTIFICATE into a trust anchor. */
static int load_client_ca(const unsigned char *pem, size_t pem_len) {
    br_pem_decoder_context dec;
    br_pem_decoder_init(&dec);
    byte_acc acc; acc_init(&acc);
    int collecting = 0;

    size_t off = 0;
    while (off < pem_len) {
        size_t pushed = br_pem_decoder_push(&dec, pem + off, pem_len - off);
        off += pushed;
        for (;;) {
            int ev = br_pem_decoder_event(&dec);
            if (ev == 0) break;
            if (ev == BR_PEM_BEGIN_OBJ) {
                const char *name = br_pem_decoder_name(&dec);
                collecting = (strncmp(name, "CERTIFICATE", 11) == 0
                              && (name[11] == '\0' || name[11] == '-'));
                br_pem_decoder_setdest(&dec,
                    collecting ? acc_append : NULL,
                    collecting ? (void *)&acc : NULL);
                if (collecting) acc_reset(&acc);
            } else if (ev == BR_PEM_END_OBJ) {
                if (collecting && acc.len > 0) {
                    if (add_trust_anchor_from_der(acc.buf, acc.len) != 0) {
                        acc_free(&acc);
                        return -1;
                    }
                }
                collecting = 0;
            } else if (ev == BR_PEM_ERROR) {
                acc_free(&acc);
                fprintf(stderr, "cuttledb_tls: PEM parse error in client-CA file\n");
                return -1;
            }
        }
        if (pushed == 0) break;
    }
    acc_free(&acc);
    if (g_client_ta_n == 0) {
        fprintf(stderr, "cuttledb_tls: no CERTIFICATE blocks in client-CA file\n");
        return -1;
    }
    return 0;
}

/* ── cipher allow-list ──────────────────────────────────────────────── */

static uint16_t cipher_lookup(const char *name) {
    static const struct { const char *name; uint16_t id; } TBL[] = {
        { "ECDHE-ECDSA-AES128-GCM-SHA256",
          BR_TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256 },
        { "ECDHE-ECDSA-AES256-GCM-SHA384",
          BR_TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384 },
        { "ECDHE-RSA-AES128-GCM-SHA256",
          BR_TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256 },
        { "ECDHE-RSA-AES256-GCM-SHA384",
          BR_TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384 },
        { "ECDHE-ECDSA-CHACHA20-POLY1305",
          BR_TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305_SHA256 },
        { "ECDHE-RSA-CHACHA20-POLY1305",
          BR_TLS_ECDHE_RSA_WITH_CHACHA20_POLY1305_SHA256 },
    };
    for (size_t i = 0; i < sizeof(TBL) / sizeof(TBL[0]); i++)
        if (ci_eq(name, TBL[i].name)) return TBL[i].id;
    return 0;
}

/* ── Public API (called from main.c + cuttledb.c) ─────────────────────── */

int cuttledb_set_tls_cert_key(const char *cert_pem_path,
                             const char *key_pem_path) {
    CREDS_LOCK_INIT();
    tls_creds *cr = build_creds_from_files(cert_pem_path, key_pem_path);
    if (!cr) return -1;
    g_creds = cr;
    g_tls_enabled = 1;
    /* Remember paths + mtimes for hot-reload. */
    strncpy(g_cert_path, cert_pem_path, sizeof(g_cert_path) - 1);
    strncpy(g_key_path,  key_pem_path,  sizeof(g_key_path)  - 1);
    g_cert_mtime = file_mtime(cert_pem_path);
    g_key_mtime  = file_mtime(key_pem_path);
    fprintf(stderr, "cuttledb_tls: loaded %zu cert(s) + %s key\n",
            cr->chain_n, cr->skey_type == BR_KEYTYPE_EC ? "EC" : "RSA");
    return 0;
}

/* Restrict the negotiated cipher suites to a comma-separated allow-list.
   Names use OpenSSL-ish spelling (case-insensitive), e.g.
   "ECDHE-ECDSA-AES256-GCM-SHA384,ECDHE-RSA-CHACHA20-POLY1305".
   Empty/NULL leaves the BearSSL profile default. 0 OK, -1 on bad name. */
int cuttledb_tls_set_ciphers(const char *csv) {
    if (!csv || !*csv) return 0;
    g_cipher_n = 0;
    char tmp[512];
    strncpy(tmp, csv, sizeof(tmp) - 1);
    tmp[sizeof(tmp) - 1] = 0;
    for (char *tok = strtok(tmp, ","); tok; tok = strtok(NULL, ",")) {
        while (*tok == ' ' || *tok == '\t') tok++;
        size_t L = strlen(tok);
        while (L > 0 && (tok[L-1] == ' ' || tok[L-1] == '\t' ||
                         tok[L-1] == '\r' || tok[L-1] == '\n')) tok[--L] = 0;
        if (L == 0) continue;
        uint16_t id = cipher_lookup(tok);
        if (id == 0) {
            fprintf(stderr, "cuttledb_tls: unknown cipher '%s'\n", tok);
            return -1;
        }
        if (g_cipher_n >= MAX_CIPHERS) {
            fprintf(stderr, "cuttledb_tls: too many ciphers (max %d)\n", MAX_CIPHERS);
            return -1;
        }
        g_cipher_suites[g_cipher_n++] = id;
    }
    if (g_cipher_n > 0)
        fprintf(stderr, "cuttledb_tls: cipher allow-list set (%zu suite(s))\n",
                g_cipher_n);
    return 0;
}

/* Enable mutual TLS: client cert is REQUIRED and validated against the
   CA bundle at `ca_pem_path`. 0 OK, -1 fail. */
int cuttledb_tls_set_client_ca(const char *ca_pem_path) {
    if (!ca_pem_path || !*ca_pem_path) return 0;
    size_t cl = 0;
    unsigned char *pem = read_file_all(ca_pem_path, &cl);
    if (!pem) {
        fprintf(stderr, "cuttledb_tls: cannot read client-CA file '%s'\n",
                ca_pem_path);
        return -1;
    }
    g_client_ta_n = 0;
    int rc = load_client_ca(pem, cl);
    free(pem);
    if (rc != 0) return -1;
    fprintf(stderr, "cuttledb_tls: mTLS enabled — %zu client CA(s); "
            "client certificate now MANDATORY\n", g_client_ta_n);
    return 0;
}

int cuttledb_tls_enabled(void) { return g_tls_enabled; }

/* Re-read cert/key if their mtime advanced. Called from the accept loop
   (single-threaded), so the stat/mtime bookkeeping needs no lock; only
   the generation swap is mutex-guarded against in-flight alloc/free. */
void cuttledb_tls_maybe_reload(void) {
    if (!g_tls_enabled || g_cert_path[0] == 0) return;
    long cm = file_mtime(g_cert_path);
    long km = file_mtime(g_key_path);
    if (cm < 0 || km < 0) return;             /* mid-swap; try next tick     */
    if (cm == g_cert_mtime && km == g_key_mtime) return;

    tls_creds *nc = build_creds_from_files(g_cert_path, g_key_path);
    if (!nc) {
        /* Keep serving on the old generation; don't update mtimes so we
           retry once the operator finishes writing the new files. */
        fprintf(stderr,
            "cuttledb_tls: hot-reload failed; keeping current cert/key\n");
        return;
    }
    CREDS_LOCK();
    tls_creds *old = g_creds;
    g_creds = nc;
    if (old && --old->refcount == 0) free_creds(old);
    CREDS_UNLOCK();
    g_cert_mtime = cm;
    g_key_mtime  = km;
    fprintf(stderr, "cuttledb_tls: hot-reloaded cert/key (%zu cert(s), %s key)\n",
            nc->chain_n, nc->skey_type == BR_KEYTYPE_EC ? "EC" : "RSA");
}

/* Allocate a per-connection TLS context, bound to `fd`. Returns void*
   to hand back to TcpConn->tls_ctx. Caller frees via
   cuttledb_tls_free_conn(). */
void *cuttledb_tls_alloc_conn(int fd, Conn *owner) {
    if (!g_tls_enabled) return NULL;

    CREDS_LOCK();
    tls_creds *cr = g_creds;
    if (cr) cr->refcount++;
    CREDS_UNLOCK();
    if (!cr) return NULL;

    OctoTlsConn *t = (OctoTlsConn *)calloc(1, sizeof(OctoTlsConn));
    if (!t) {
        CREDS_LOCK();
        if (--cr->refcount == 0 && cr != g_creds) free_creds(cr);
        CREDS_UNLOCK();
        return NULL;
    }
    t->fd    = fd;
    t->creds = cr;
    t->owner = owner;

    if (cr->skey_type == BR_KEYTYPE_EC) {
        /* cert_issuer_key_type = EC covers self-signed + EC-CA-signed EC
           certs (the common case); forward-secret ECDHE_ECDSA suites work
           regardless of issuer type. */
        br_ssl_server_init_full_ec(&t->sc, cr->chain, cr->chain_n,
                                   BR_KEYTYPE_EC, &cr->ec);
    } else {
        br_ssl_server_init_full_rsa(&t->sc, cr->chain, cr->chain_n, &cr->rsa);
    }
    br_ssl_engine_set_buffer(&t->sc.eng, t->iobuf, sizeof(t->iobuf), 1);

    if (g_cipher_n > 0)
        br_ssl_engine_set_suites(&t->sc.eng, g_cipher_suites, g_cipher_n);
    /* Difference 61: TLS 1.2 alone, and by default the six suites
       --tls-ciphers can name, all forward-secret and AEAD. 0.9.0 set neither: BearSSL's whole profile took
       TLS 1.0 and 1.1, RSA key exchange and CBC, where this file's header says "TLS 1.2". */
    static const uint16_t FS_SUITES[] = {
        BR_TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305_SHA256, BR_TLS_ECDHE_RSA_WITH_CHACHA20_POLY1305_SHA256,
        BR_TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256,       BR_TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256,
        BR_TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384,       BR_TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384,
    };
    br_ssl_engine_set_versions(&t->sc.eng, BR_TLS12, BR_TLS12);
    if (g_cipher_n == 0)
        br_ssl_engine_set_suites(&t->sc.eng, FS_SUITES, sizeof FS_SUITES / sizeof FS_SUITES[0]);

    if (g_client_ta_n > 0) {
        uint32_t days, secs;
        now_x509(&days, &secs);
        br_x509_minimal_init_full(&t->xc, g_client_tas, g_client_ta_n);
        br_x509_minimal_set_time(&t->xc, days, secs);
        br_ssl_engine_set_x509(&t->sc.eng, &t->xc.vtable);
        /* br_ssl_server_init_full_* registers signature *signing* only — a
           plain server never verifies anyone. mTLS makes the server verify
           the client's CertificateVerify, so the RSA/ECDSA *verify* backends
           must be registered explicitly or the handshake fails with
           BR_ERR_BAD_SIGNATURE (27). */
        br_ssl_engine_set_default_rsavrfy(&t->sc.eng);
        br_ssl_engine_set_default_ecdsa(&t->sc.eng);
        /* Advertise acceptable client-CA names in the CertificateRequest.
           No BR_OPT_TOLERATE_NO_CLIENT_AUTH => a missing/invalid client
           cert aborts the handshake (mTLS is mandatory). */
        br_ssl_server_set_trust_anchor_names_alt(&t->sc, g_client_tas,
                                                 g_client_ta_n);
    }

    /* No renegotiation. One would have the reading thread write, holding the connection's lock,
       for as long as the client likes. */
    br_ssl_engine_add_flags(&t->sc.eng, BR_OPT_NO_RENEGOTIATION);
    br_ssl_server_reset(&t->sc);
    return t;
}

int cuttledb_tls_handshake_conn(void *tls) { (void)tls; return 0; }

/* ---- reading and sending ---------------------------------------------
 * One lock for the engine: the connection's send lock (conn_take, conn_give). The reading thread holds it whenever it
 * touches the engine and gives it back while it waits in recv; a push from another thread sends only while it
 * holds it. BearSSL's engine allows this order of calls (a record may be asked for, application bytes sent, and
 * the record acknowledged afterwards: its in and out halves are apart, the buffer being two-way), and it allows
 * no two calls at once. br_sslio could not be kept: its read sends whatever record is pending, so a record a
 * pushing thread was sending went out twice or torn, and the client found a bad record MAC. */
#define OWN_TAKE(t) conn_take((t)->owner)
#define OWN_GIVE(t) conn_give((t)->owner)

int cuttledb_tls_recv(void *tls, char *buf, int len) {
    if (!tls || len <= 0) return -1;
    OctoTlsConn *t = (OctoTlsConn *)tls;
    br_ssl_engine_context *e = &t->sc.eng;
    OWN_TAKE(t);
    for (;;) {
        unsigned st = br_ssl_engine_current_state(e);
        size_t n;
        if (st & BR_SSL_RECVAPP) {
            unsigned char *p = br_ssl_engine_recvapp_buf(e, &n);
            if (n > (size_t)len) n = (size_t)len;
            memcpy(buf, p, n);
            br_ssl_engine_recvapp_ack(e, n);
            OWN_GIVE(t);
            return (int)n;
        }
        if (st & BR_SSL_CLOSED) break;
        if (st & BR_SSL_SENDREC) {                      /* the handshake's records, an alert */
            unsigned char *p = br_ssl_engine_sendrec_buf(e, &n);
            int k = sock_raw_send((sock_t)t->fd, (const char *)p, (int)n, SEND_WAIT);
            if (k <= 0) break;
            br_ssl_engine_sendrec_ack(e, (size_t)k);
            continue;
        }
        if (st & BR_SSL_RECVREC) {
            unsigned char *p = br_ssl_engine_recvrec_buf(e, &n);
            OWN_GIVE(t);                                /* the wait is outside the lock */
            int k = sock_raw_recv((sock_t)t->fd, (char *)p, (int)n);
            OWN_TAKE(t);
            if (k <= 0) break;
            br_ssl_engine_recvrec_ack(e, (size_t)k);
            continue;
        }
        br_ssl_engine_flush(e, 0);
    }
    OWN_GIVE(t);
    return -1;
}

/* All len bytes, or -1. The caller holds the connection's lock. mode is sock_raw_send's: with SEND_NOW a record that
 * does not go whole at once fails the call, and the caller drops the connection (part of a record is on the wire). */
int cuttledb_tls_send(void *tls, const char *buf, int len, int mode) {
    if (!tls) return -1;
    OctoTlsConn *t = (OctoTlsConn *)tls;
    br_ssl_engine_context *e = &t->sc.eng;
    int done = 0, flushed = 0;
    for (;;) {
        unsigned st = br_ssl_engine_current_state(e);
        size_t n;
        if (st & BR_SSL_CLOSED) return -1;
        if (st & BR_SSL_SENDREC) {
            unsigned char *p = br_ssl_engine_sendrec_buf(e, &n);
            int k = sock_raw_send((sock_t)t->fd, (const char *)p, (int)n, mode);
            if (k <= 0) return -1;
            br_ssl_engine_sendrec_ack(e, (size_t)k);
            if (mode == SEND_NOW && (size_t)k < n) return -1;
            continue;
        }
        if (done < len) {
            if (!(st & BR_SSL_SENDAPP)) return -1;      /* the handshake is not over: nothing is sent yet */
            unsigned char *p = br_ssl_engine_sendapp_buf(e, &n);
            if (n > (size_t)(len - done)) n = (size_t)(len - done);
            memcpy(p, buf + done, n);
            br_ssl_engine_sendapp_ack(e, n);
            done += (int)n;
            continue;
        }
        if (flushed) return len;
        br_ssl_engine_flush(e, 0);
        flushed = 1;
    }
}

void cuttledb_tls_free_conn(void *tls) {
    if (!tls) return;
    OctoTlsConn *t = (OctoTlsConn *)tls;
    if (!t->closed) {                                   /* the closing alert, if the client takes it in a second */
        br_ssl_engine_context *e = &t->sc.eng;
        br_ssl_engine_close(e);
        while (br_ssl_engine_current_state(e) & BR_SSL_SENDREC) {
            size_t n;
            unsigned char *p = br_ssl_engine_sendrec_buf(e, &n);
            int k = sock_raw_send((sock_t)t->fd, (const char *)p, (int)n, SEND_PROGRESS);
            if (k <= 0) break;
            br_ssl_engine_sendrec_ack(e, (size_t)k);
        }
        t->closed = 1;
    }
    CREDS_LOCK();
    tls_creds *cr = t->creds;
    if (cr && --cr->refcount == 0 && cr != g_creds) free_creds(cr);
    CREDS_UNLOCK();
    free(t);
}

#else  /* !CDB_WITH_TLS — stubs so callers can link unconditionally */

#include "srv.h"

int   cuttledb_set_tls_cert_key(const char *c, const char *k) {
    (void)c; (void)k; return -1;
}
int   cuttledb_tls_set_ciphers(const char *csv)   { (void)csv; return 0; }
int   cuttledb_tls_set_client_ca(const char *p)   { (void)p; return -1; }
void  cuttledb_tls_maybe_reload(void)             { }
int   cuttledb_tls_enabled(void)                  { return 0; }
void *cuttledb_tls_alloc_conn(int fd, Conn *o)    { (void)fd; (void)o; return 0; }
int   cuttledb_tls_handshake_conn(void *t)        { (void)t; return -1; }
int   cuttledb_tls_recv(void *t, char *b, int l)  { (void)t; (void)b; (void)l; return -1; }
int   cuttledb_tls_send(void *t, const char *b, int l, int m) { (void)t; (void)b; (void)l; (void)m; return -1; }
void  cuttledb_tls_free_conn(void *t)             { (void)t; }

#endif /* CDB_WITH_TLS */
