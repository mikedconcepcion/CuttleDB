/* CuttleDB on Trine: the engine's host requests (out of cdb.c since 1.1.0).
 *
 * The engine asks for what only the host can do with `host 4096 + k` (the embedder's request numbers):
 *   1 LEND     r1 handle, r2 0 read / 1 write    -> r0 1, the handle's region lent; 0, no such handle
 *   2 OPEN                                        -> r0 the lowest free handle, its region reserved; -1 all in use
 *   3 CLOSE    r1 handle                          -> r0 1 closed (region released); 0 no such handle
 *   4 ENSURE   r1 slabs                           -> r0 1 when the lent region has that many free slabs committed
 *                                                    (committing more, and lending again, if needed); 0 full
 *   5, 6 (reserved: STRTOD, VECPARSE; the engine's own now, engine/num.tasm)
 *   7, 8 (reserved: FMTG, VECFMT; the engine's own now, engine/fmt.tasm)
 *   9 CLOCK    r1 0 / 1 / 2                       -> r0 0.9's now_ms() / milliseconds since cdb_init / the
 *                                                    connections (1: the in-process caller, as 0.9 counts it)
 *  10 FLUSH    r1 bytes                           -> the reply's first r1 bytes are kept (0.9's send buffer
 *                                                    flushed); r0 1 to go on, 0 when the reply is already full
 *  11 EVENT    r1 row, r2 op, r3 table            -> the event goes to the server's hook (its SUB pushes)
 *  12-18 LOGLINE FOPEN FWRITE FREAD FSTRW FCLOSE INTERNAL; 19 TX: engine/tx.tasm lists them.
 *  20 (reserved: FMT17; the engine's own now)
 *  21, 22 (reserved: STRTODN, QVEC; the engine's own now)
 *  23 (reserved: KNNFMT; the engine's own now)
 *  24 (reserved: HLEVEL; the engine's own now, engine/flog.tasm)
 *  25 DEFER    INSERT's HNSW and BM25 adds held past a checkpoint (engine/hverb.tasm v_hadd); r1 2: the
 *              handle whose texts are to be repacked, how, and with what room (engine/repack.tasm)
 *  26 (reserved: LOG; the engine's own now)
 *  27 (reserved: SCOREFMT; the engine's own now)
 *  28, 29 (reserved: SVEC, STRTODL; the engine's own now)
 * Every call the host sets r40 (the line), r41 (its length) and r50 (the reference to slab 0's payload).
 * The engine reads and prints numbers and takes logarithms itself, with Trine's library (lib/fp_read.tasm,
 * lib/fp_print.tasm, lib/fp_log.tasm, correctly rounded). */
#include "cdbx.h"
#include "cdbi.h"
#include "snap.h"
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

/* ---- the reply --------------------------------------------------------------------------------------------- */
static int64_t R(Ctx *c, unsigned k) { return trine_vm_reg(c->vm, k); }
/* n bytes at `at` of the engine's object `ref`, or NULL. at_ref is to read them, at_wref to fill them: Trine's
 * trine_host_get_w makes the check a store makes, so the host cannot write into the table it lent
 * read-only (cx_lend). A write through at_ref's pointer does not compile. */
static const uint8_t *at_ref(Ctx *c, int64_t ref, int64_t at, int64_t n)
{
    void *p; uint32_t len;
    if (trine_host_get(c->vm, ref, &p, &len) || at < 0 || n < 0 || at + n > (int64_t)len) return NULL;
    return (const uint8_t *)p + at;
}
static uint8_t *at_wref(Ctx *c, int64_t ref, int64_t at, int64_t n)
{
    void *p; uint32_t len;
    if (trine_host_get_w(c->vm, ref, &p, &len) || at < 0 || n < 0 || at + n > (int64_t)len) return NULL;
    return (uint8_t *)p + at;
}
/* Keep the send buffer's first n bytes, after what is kept already, up to the reply's limit (0.9's in-process
 * call keeps the first 65,536 bytes queued). 0: the engine's reply objects are not where they should be. */
int cx_keep(Ctx *c, int n)
{
    if (n > REPLY_CAP) n = REPLY_CAP;
    if (c->sink) {                                  /* the server's call: the piece goes on whole */
        for (int i = 0; i < n; ) {
            int k = i & 32767, m = 32768 - k;
            if (m > n - i) m = n - i;
            const uint8_t *src = at_ref(c, R(c, i < 32768 ? 43 : 44), k, m);
            if (!src) return 0;
            memcpy(c->out + i, src, (size_t)m);
            i += m;
        }
        if (n > 0) c->sink(c->sinkctx, c->out, n);
        return 1;
    }
    for (int i = 0; i < n && c->outn < c->limit; ) {
        int k = i & 32767, m = 32768 - k;
        if (m > n - i) m = n - i;
        if (m > c->limit - c->outn) m = c->limit - c->outn;
        const uint8_t *src = at_ref(c, R(c, i < 32768 ? 43 : 44), k, m);
        if (!src) return 0;
        memcpy(c->out + c->outn, src, (size_t)m);
        c->outn += m; i += m;
    }
    return 1;
}

/* The lent region's slab k, payload byte at, n bytes: a pointer, or NULL outside what is committed. in_slab is
 * to read; in_wslab, to fill, is NULL unless the region is lent writable (the engine holds it alone): other
 * engines may be reading a region lent read-only. */
static const uint8_t *in_slab(Ctx *c, int64_t k, int64_t at, int64_t n)
{
    if (c->lent < 0 || k < 0 || k >= (int64_t)cx_H[c->lent]->committed || at < 0 || n < 0 || at + n > (int64_t)PAYLOAD)
        return NULL;
    return cx_H[c->lent]->base + (size_t)k * SLAB + 8 + (size_t)at;
}
static uint8_t *in_wslab(Ctx *c, int64_t k, int64_t at, int64_t n)
{
    if (!c->lent_rw || !in_slab(c, k, at, n)) return NULL;
    return cx_H[c->lent]->base + (size_t)k * SLAB + 8 + (size_t)at;
}

/* ---- SAVE and LOAD's file ---------------------------------------------------------------------------- */
/* FOPEN: the path is the line's bytes [off, off + len) to the first NUL (0.9's C string). A wire SAVE writes
 * <path>.<n>.<m>.cuttledb-tmp and FCLOSE renames it over the path; a host run writes the path. */
/* ---- the data folder -------------------------------------------------------------- */
static char *DATA_DIR;                                  /* NULL: a path is opened as given (the library, cdb-replay) */
/* Difference 62: recovery runs each frame of a write-ahead log with this
 * on, so a SAVE or a LOAD put into a log opens nothing. The server logs neither; a log is trusted by a CRC that
 * anyone who can write its folder can make. Set only at start, before any connection's thread. */
static int FILES_OFF;
void cdbi_files_off(int on) { FILES_OFF = on; }
static atomic_flag PATH_SAID = ATOMIC_FLAG_INIT;

void cdbi_set_data_dir(const char *dir)
{
    free(DATA_DIR); DATA_DIR = NULL;
    if (!dir) return;
    size_t n = strlen(dir);
    if ((DATA_DIR = malloc(n + 1))) memcpy(DATA_DIR, dir, n + 1);
}

/* One part of a path, n > 0 bytes with no separator in it: 1 when it is a Windows device's name (CON, PRN, AUX, NUL,
 * COM0-9, LPT0-9, CONIN$, CONOUT$), whatever follows its first dot and whatever spaces end it. */
static int part_device(const char *p, size_t n)
{
    static const char *const DEV[] = { "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "COM#", "LPT#", NULL };
    size_t b = 0;
    while (b < n && p[b] != '.') b++;
    while (b && p[b - 1] == ' ') b--;
    for (int k = 0; DEV[k]; k++) {
        size_t i = 0;
        for (; i < b && DEV[k][i]; i++) {
            char ch = p[i];
            if (ch >= 'a' && ch <= 'z') ch = (char)(ch - 32);
            if (DEV[k][i] == '#' ? ch < '0' || ch > '9' : ch != DEV[k][i]) break;
        }
        if (i == b && !DEV[k][i]) return 1;
    }
    return 0;
}

/* 1: a plain relative path, the only kind taken inside the data folder. Not one: an empty path or part, a start
 * with / or \, a ':' or a byte under 32 anywhere, a part ending in a dot or a space (so `.`, `..` and Windows's
 * `.. `, which it reads as `..`), a device's name. */
static int path_plain(const char *p, size_t n)
{
    for (size_t a = 0; a <= n; ) {
        size_t b = a;
        for (; b < n && p[b] != '/' && p[b] != '\\'; b++)
            if ((unsigned char)p[b] < 32 || p[b] == ':') return 0;
        if (b == a) return 0;
        if (p[b - 1] == '.' || p[b - 1] == ' ') return 0;
        if (part_device(p + a, b - a)) return 0;
        a = b + 1;
    }
    return 1;
}

static int64_t f_out(Ctx *c, const char *path)              /* the file SAVE writes, its bytes summed on their way */
{
    if (!(c->f = fopen(path, "wb"))) return 0;
    if ((c->fout = snap_out(c->f))) return 1;
    cx_f_drop(c);
    return 0;
}

void cx_f_drop(Ctx *c)                                      /* a file a trap or a failure left open */
{
    free(c->fout); c->fout = NULL;
    if (!c->f) return;
    fclose(c->f); c->f = NULL;
    if (c->fmode == 0 && c->ftmp && !c->internal) remove(c->ftmp);
}

static int64_t f_open(Ctx *c, int64_t mode, int64_t off, int64_t len)
{
    if (c->f || off < 0 || len < 0 || off + len > c->nline) return 0;
    if (FILES_OFF && !c->internal) {
        fprintf(stderr, "cuttledb: a frame of the write-ahead log asked for a file (a SAVE or a LOAD): "
                        "not run\n");
        return 0;
    }
    size_t n = 0;
    while (n < (size_t)len && c->line[off + (int64_t)n]) n++;
    if (!n) return 0;                                           /* 0.9's fopen("") fails */
    free(c->fpath); free(c->ftmp); c->ftmp = NULL; c->fpath = NULL;
    size_t dn = DATA_DIR && !c->internal ? strlen(DATA_DIR) + 1 : 0;     /* the folder and its separator, or nothing */
    if (dn && !path_plain(c->line + off, n)) {
        if (!atomic_flag_test_and_set(&PATH_SAID))
            fprintf(stderr, "cuttledb: SAVE/LOAD path refused: outside the data folder '%s' (said once; "
                            "--file-paths any takes any path)\n", DATA_DIR);
        return 0;
    }
    if (!(c->fpath = malloc(dn + n + 1))) return 0;
    if (dn) { memcpy(c->fpath, DATA_DIR, dn - 1); c->fpath[dn - 1] = '/'; }
    memcpy(c->fpath + dn, c->line + off, n); c->fpath[dn + n] = 0;
    n += dn;
    c->fmode = (int)mode; c->ferr = 0;
    if (mode == 1) {
        uint32_t sum;
        if (!(c->f = fopen(c->fpath, "rb"))) return 0;
        int r = snap_look(c->f, &c->fleft, &sum);                       /* its checksum, if it has one */
        if (c->fleft < 0) c->fleft = INT64_MAX;
        if (r != SNAP_DAMAGED) return 1;
        fclose(c->f); c->f = NULL; c->busy = 2;                         /* the reply says why (cdb.c) */
        if (c->internal) fprintf(stderr, "cuttledb: %s is not what was written: its checksum is wrong\n", c->fpath);
        return 0;
    }
    if (c->internal) return f_out(c, c->fpath);
    if (!(c->ftmp = malloc(n + 48))) return 0;
    snprintf(c->ftmp, n + 48, "%s.%u.%u.cuttledb-tmp", c->fpath, (unsigned)((uintptr_t)c >> 4 & 0xFFFFFF), ++c->fseq);
    return f_out(c, c->ftmp);
}
/* A file larger than a quarter of what a database may have. LOAD then keeps a text that many rows have
 * once; below it a copy a row fits, with room for the log after it, and nothing is looked for. */
static int f_large(FILE *f)
{
    const long long quarter = (long long)MAXSLABS * SLAB / 4;
#ifdef _WIN32
    long long n = _fseeki64(f, 0, SEEK_END) ? 0 : _ftelli64(f);
    if (_fseeki64(f, 0, SEEK_SET)) return 0;
#else
    long long n = fseeko(f, 0, SEEK_END) ? 0 : (long long)ftello(f);
    if (fseeko(f, 0, SEEK_SET)) return 0;
#endif
    return n > quarter;
}
/* FCLOSE: keep (1) or drop. A read kept is a whole LOAD: under --wal-dir its handle is checkpointed after the line
 *. A write kept is synced and, for the wire's SAVE, renamed over the path. */
static int64_t f_close(Ctx *c, int keep)
{
    if (!c->f) return 0;
    int ok = keep && !c->ferr;
    if (c->fmode == 1) {
        fclose(c->f); c->f = NULL;
        if (ok && !c->internal && wal_on() && c->lent >= 0) c->ckpt_hid = c->lent;
        return ok;
    }
    if (ok && (!snap_end(c->fout) || wal_fsync_save(c->f))) ok = 0;
    free(c->fout); c->fout = NULL;
    fclose(c->f); c->f = NULL;
    if (c->internal) return ok;
    if (ok && !wal_replace(c->ftmp, c->fpath)) ok = 0;
    if (!ok) remove(c->ftmp);
    return ok;
}

/* ---- the transaction ------------------------------------------------------------------------------ */
static void tx_touch(Ctx *c, int hid, int d)
{
    if (hid < 0 || hid >= NHANDLES) return;
    c->touch[hid] = (uint16_t)(c->touch[hid] + d);
    if (c->touch[hid] && !cx_HOLD[hid]) { cx_HOLD[hid] = c; c->nheld++; }      /* Its own until the end */
    if (d > 0 && !c->wrote[hid]) { c->wrote[hid] = 1; c->nwrote++; }
}

/* A transaction's lines are kept in blocks, not a heap block a line. A line is at most STREAM_CAP bytes
 * and its 0, so each fits a block; it never moves, and wal_commit is handed its address. */
#define LBLK_CAP 65536
typedef struct LBlk { struct LBlk *next; int used; char b[LBLK_CAP]; } LBlk;

void cx_tx_clear(Ctx *c)                                    /* 0.9's tx_clear */
{
    while (c->lblk && c->lblk->next) { LBlk *n = c->lblk->next; free(c->lblk); c->lblk = n; }
    if (c->lblk) c->lblk->used = 0;                         /* one block kept for the next transaction */
    c->nlines = c->nundo = 0;
    c->nblob = c->mark = c->pendn[0] = c->pendn[1] = 0;
    memset(c->touch, 0, sizeof c->touch);
    c->in_tx = 0; c->tx_hid = -1;
    if (!c->nheld) return;                                  /* else under the store's writer lock */
    for (int h = 0; h < NHANDLES; h++) if (cx_HOLD[h] == c) cx_HOLD[h] = NULL;
    c->nheld = 0;
    cx_tx_ended();
}

static int tx_line(Ctx *c)                                      /* 0.9's tx_push_line: 1 buffered, 0 at the cap */
{
    if (c->nundo + c->nlines >= TX_MAX) return 0;
    if (c->nlines == c->caplines) {
        int n = c->caplines ? 2 * c->caplines : 64;
        char **l = realloc(c->lines, (size_t)n * sizeof *l); int *m = realloc(c->lens, (size_t)n * sizeof *m);
        if (l) c->lines = l;
        if (m) c->lens = m;
        if (!l || !m) return 0;
        c->caplines = n;
    }
    int need = c->nline + 1;
    LBlk *b = c->lblk;
    if (!b || LBLK_CAP - b->used < need) {
        if (!(b = malloc(sizeof *b))) return 0;
        b->next = c->lblk; b->used = 0; c->lblk = b;
    }
    char *copy = b->b + b->used;
    b->used += need;
    memcpy(copy, c->line, (size_t)need);
    c->lines[c->nlines] = copy; c->lens[c->nlines] = c->nline; c->nlines++;
    return 1;
}

static int64_t tx(Ctx *c, int64_t op)
{
    switch (op) {
    case 1:                                                     /* BEGIN */
        if (c->in_tx) return 0;
        c->in_tx = 1; c->tx_hid = -1;
        return 1;
    case 2:                                                     /* SETHID */
        c->tx_hid = (int)R(c, 2);
        return 0;
    case 3: {                                                   /* UNDO */
        if (c->nundo + c->nlines >= TX_MAX) { c->nblob = c->mark; c->pendn[0] = c->pendn[1] = 0; return 0; }
        if (c->nundo == c->capundo) {
            int n = c->capundo ? 2 * c->capundo : 64;
            Undo *u = realloc(c->undo, (size_t)n * sizeof *u);
            if (!u) return 0;
            c->undo = u; c->capundo = n;
        }
        Undo *u = &c->undo[c->nundo++];
        u->op = (int)R(c, 2); u->hid = (int)R(c, 3); u->tid = (int)R(c, 4); u->row = (int)R(c, 5);
        u->old = (uint64_t)R(c, 6); u->col = (int)R(c, 7);
        for (int w = 0; w < 2; w++) { u->boff[w] = c->pend[w]; u->blen[w] = c->pendn[w]; c->pendn[w] = 0; }
        c->mark = c->nblob;
        tx_touch(c, u->hid, 1);
        return 1;
    }
    case 4: {                                                   /* BLOB */
        int w = R(c, 2) != 0; int64_t n = R(c, 5);
        const uint8_t *p = in_slab(c, R(c, 3), R(c, 4), n);
        if (!p) return 0;
        if (c->nblob + (size_t)n > c->capblob) {
            size_t cap = c->capblob ? c->capblob : 4096;
            while (cap < c->nblob + (size_t)n) cap *= 2;
            uint8_t *b = realloc(c->blob, cap);
            if (!b) return 0;
            c->blob = b; c->capblob = cap;
        }
        if (!c->pendn[w]) c->pend[w] = c->nblob;
        memcpy(c->blob + c->nblob, p, (size_t)n);
        c->nblob += (size_t)n; c->pendn[w] += (size_t)n;
        return 1;
    }
    case 5:                                                     /* ZAP */
        if (c->nundo) {
            Undo *u = &c->undo[c->nundo - 1];
            tx_touch(c, u->hid, -1); u->hid = u->tid = u->row = 0; tx_touch(c, 0, 1);
        }
        return 0;
    case 6: {                                                   /* COMMIT */
        if (!c->in_tx) return -1;
        if (c->nundo || c->nlines) cx_need(c, 2);
        if (c->nlines > 0 && c->tx_hid >= 0 && c->tx_hid < NHANDLES && cx_H[c->tx_hid] && wal_on() && !wal_recovering())
            if (wal_commit(c->tx_hid, (const char *const *)c->lines, c->lens, c->nlines) < 0) cdbi_wal_dead(c->tx_hid);
        int64_t ops = 0;                                        /* A run of rows counts its rows */
        for (int i = 0; i < c->nundo; i++) ops += c->undo[i].op == 7 ? (int64_t)c->undo[i].old : 1;
        cx_tx_clear(c);
        return ops;
    }
    case 7: {                                                   /* POP */
        if (!c->nundo) return 0;
        c->pop = c->undo[--c->nundo];
        tx_touch(c, c->pop.hid, -1);
        c->cur[0] = c->cur[1] = 0;
        trine_vm_set_reg(c->vm, 2, c->pop.op); trine_vm_set_reg(c->vm, 3, c->pop.hid);
        trine_vm_set_reg(c->vm, 4, c->pop.tid); trine_vm_set_reg(c->vm, 5, c->pop.row);
        trine_vm_set_reg(c->vm, 6, (int64_t)c->pop.old); trine_vm_set_reg(c->vm, 7, c->pop.col);
        return 1;
    }
    case 8: {                                                   /* REST */
        int w = R(c, 2) != 0; int64_t n = R(c, 5);
        if (n < 0 || c->cur[w] + (size_t)n > c->pop.blen[w]) return 0;
        uint8_t *p = in_wslab(c, R(c, 3), R(c, 4), n);
        if (!p) return 0;
        memcpy(p, c->blob + c->pop.boff[w] + c->cur[w], (size_t)n);
        c->cur[w] += (size_t)n;
        return 1;
    }
    case 9:                                                     /* CLEAR */
        cx_tx_clear(c);
        return 0;
    case 10:                                                    /* START */
    case 13:                                                    /* START of a COMMIT: no entry to read when */
        if (!c->in_tx) return -1;                               /* none keeps an index that an INDEX line replaced */
        if (c->nundo) cx_need(c, 2);
        if (op == 13) {
            int i = 0;
            while (i < c->nundo && !(c->undo[i].op == 6 && c->undo[i].old)) i++;
            if (i == c->nundo) return 0;
        }
        return c->nundo;
    case 14:                                                    /* HELD: DROP asks, under the writer lock */
        return cx_tx_holds((int)R(c, 2));
    case 12: {                                                  /* RANGE: INSERTS' and INSERT's */
        if (c->nundo + c->nlines + 2 > TX_MAX) return 0;
        if (c->nundo == c->capundo) {
            int n = c->capundo ? 2 * c->capundo : 64;
            Undo *u = realloc(c->undo, (size_t)n * sizeof *u);
            if (!u) return 0;
            c->undo = u; c->capundo = n;
        }
        if (!tx_line(c)) return 0;
        Undo *u = &c->undo[c->nundo++];
        u->op = (int)R(c, 2); u->hid = (int)R(c, 3); u->tid = (int)R(c, 4); u->row = (int)R(c, 5);
        u->old = (uint64_t)R(c, 6); u->col = (int)R(c, 7);
        for (int w = 0; w < 2; w++) { u->boff[w] = c->pend[w]; u->blen[w] = c->pendn[w]; c->pendn[w] = 0; }
        c->mark = c->nblob;
        tx_touch(c, u->hid, 1);
        return 1;
    }
    case 11: {                                                  /* PEEK: entry r2, left there (for COMMIT) */
        int64_t i = R(c, 2);
        if (i < 0 || i >= c->nundo) return 0;
        const Undo *u = &c->undo[i];
        trine_vm_set_reg(c->vm, 2, u->op); trine_vm_set_reg(c->vm, 3, u->hid);
        trine_vm_set_reg(c->vm, 4, u->tid); trine_vm_set_reg(c->vm, 5, u->row);
        trine_vm_set_reg(c->vm, 6, (int64_t)u->old); trine_vm_set_reg(c->vm, 7, u->col);
        return 1;
    }
    }
    fprintf(stderr, "cdb: unknown TX request %lld\n", (long long)op);
    exit(3);
}

/* A handle closed under open transactions takes the indexes their INDEX undo entries kept with it, so
 * those entries keep nothing (and a composite's is no longer looked for); under the store's writer lock. */
static void tx_forget(int h)
{
    cx_list_lock();
    for (Ctx *x = cx_CTXS; x; x = x->next)
        for (int i = 0; i < x->nundo; i++) {
            Undo *u = &x->undo[i];
            if (u->op != 6 || u->hid != h) continue;
            u->old = 0;
            if (u->col < 0) u->col = -2;
        }
    cx_list_unlock();
}

/* Difference 20: whether an open transaction has changed handle h (under the store's writer lock). */
int cx_tx_holds(int h)
{
    return cx_HOLD[h] != NULL;
}

/* ---- the requests ------------------------------------------------------------------------------------------ */
int64_t cx_request(Ctx *c, int64_t k)
{
    c->reqs++;
    switch (k - 4096) {
    case 1: {                                                   /* LEND */
        int64_t hid = R(c, 1);
        int rw = R(c, 2) != 0;
        if (rw && c->worker) return 0;
        cx_need(c, rw ? 2 : 1);
        if (hid >= 0 && hid < NHANDLES && cx_HOLD[hid] && cx_busy(c, (int)hid, rw)) { cx_unlend(c); return 0; }
        if (hid < 0 || hid >= NHANDLES || !cx_H[hid]) { cx_unlend(c); return 0; }
        cx_lend(c, (int)hid, rw);
        if (rw && R(c, 39) < 0) {               /* A write's clock reading (the engine's r39 is -1 until it
                                                 * has one), with what the host wants above it: bit 62 each event,
                                                 * bit 61 each log line. A read is given nothing and pays no clock. */
            int64_t v = (int64_t)(cx_now_ms() & 0x1FFFFFFFFFFFFFFFULL);
            if (cx_EVENT_HOOK) v |= (int64_t)1 << 62;
            if (c->in_tx || (wal_on() && !wal_recovering())) v |= (int64_t)1 << 61;
            trine_vm_set_reg(c->vm, 39, v);
        }
        return 1;
    }
    case 2: {                                                   /* OPEN */
        cx_need(c, 2);
        int hid = 0;
        while (hid < NHANDLES && cx_H[hid]) hid++;
        if (hid == NHANDLES) return -1;
        cx_new_handle(hid);
        return hid;
    }
    case 3: {                                                   /* CLOSE */
        cx_need(c, 2);
        int64_t hid = R(c, 1);
        if (hid >= 0 && hid < NHANDLES && cx_busy(c, (int)hid, 1)) return 0;
        if (hid < 0 || hid >= NHANDLES || !cx_H[hid]) return 0;
        if (c->lent == hid) cx_unlend(c);
        tx_forget((int)hid);
        cx_COMMITTED -= (unsigned long long)cx_H[hid]->committed * SLAB;
        cx_release(cx_H[hid]->base); free(cx_H[hid]); cx_H[hid] = NULL;
        wal_drop((int)hid);
        return 1;
    }
    case 4: {                                                   /* ENSURE */
        if (c->lent < 0 || !c->lent_rw) return 0;
        Region *r = cx_H[c->lent];
        uint32_t used = rd32(r->base + 8 + SB_USED), kept = c->rp_on || c->load_hid >= 0 ? 0 : KEPT;
        uint64_t n = (uint64_t)R(c, 1), want = used + n;
        if (want + kept > r->committed) {                 /* The freed slabs, taken first, are room too */
            uint64_t freed = 0;
            for (uint32_t f = rd32(r->base + 8 + SB_FREED); f && freed < n + kept; freed++)
                f = rd32(r->base + (size_t)f * SLAB + 8);
            if (MAXSLABS - used + freed < n + kept) { c->refused = !c->rp_on; return 0; }
            want = used + (n > freed ? n - freed : 0);
        }
        if (want > r->committed) {
            uint32_t to = r->committed;
            while (to < want) to += STEP;
            if (cx_grow(r, to)) return 0;
            cx_lend(c, c->lent, 1);
        }
        return 1;
    }
    case 9: {                                                   /* CLOCK */
        int64_t w = R(c, 1);
        if (w == 0) return (int64_t)cx_now_ms();
        if (w == 1) return (int64_t)(cx_now_ms() - cx_START_MS);
        return cx_CONN_COUNTER ? cx_CONN_COUNTER() : 1;
    }
    case 10:                                                    /* FLUSH */
        if (!cx_keep(c, (int)R(c, 1))) { fprintf(stderr, "cdb: FLUSH without a reply\n"); exit(3); }
        return c->sink ? 1 : c->outn < c->limit;
    case 11:                                                    /* EVENT */
        if (cx_EVENT_HOOK && c->lent >= 0) cx_EVENT_HOOK(c->lent, (int)R(c, 3), (long long)R(c, 1), (int)R(c, 2));
        return 0;
    case 12:                                                    /* LOGLINE */
        if (c->in_tx) return tx_line(c);                        /* Buffered for COMMIT */
        if (c->lent >= 0 && wal_on() && !wal_recovering()) {
            int r = wal_append(c->lent, c->line, c->nline);
            if (r < 0) cdbi_wal_dead(c->lent);                  /* The reply becomes -ERR wal */
            else if (r) {
                c->ckpt_hid = c->lent;
                return 2;                                       /* a checkpoint due after the line */
            }
        }
        return 1;
    case 13: {                                                  /* FOPEN; read: r1 says whether the file is large */
        int64_t ok = f_open(c, R(c, 1), R(c, 2), R(c, 3));
        trine_vm_set_reg(c->vm, 1, ok && c->fmode == 1 && f_large(c->f));
        return ok;
    }
    case 14:                                                    /* FWRITE */
    case 15: {                                                  /* FREAD */
        int64_t n = R(c, 4);
        if (k == 4096 + 14) {
            const uint8_t *q = R(c, 1) ? in_slab(c, R(c, 2), R(c, 3), n) : at_ref(c, R(c, 2), R(c, 3), n);
            if (!c->fout || !q) { c->ferr = 1; return 0; }
            if (n && !snap_put(c->fout, q, (size_t)n)) { c->ferr = 1; return 0; }
            return 1;
        }
        uint8_t *p = R(c, 1) ? in_wslab(c, R(c, 2), R(c, 3), n) : at_wref(c, R(c, 2), R(c, 3), n);
        if (!c->f || !p) { c->ferr = 1; return 0; }
        return !n || fread(p, 1, (size_t)n, c->f) == (size_t)n;
    }
    case 38: {                                                  /* FREADN: up to n bytes; how many came */
        int64_t n = R(c, 4);
        uint8_t *p = n > 0 ? (R(c, 1) ? in_wslab(c, R(c, 2), R(c, 3), n) : at_wref(c, R(c, 2), R(c, 3), n)) : NULL;
        if (!c->f || !p) { c->ferr = 1; return 0; }
        if (n > c->fleft) n = c->fleft;                         /* the 16 bytes after the data are not LOAD's */
        n = (int64_t)fread(p, 1, (size_t)n, c->f);
        c->fleft -= n;
        return n;
    }
    case 16: {                                                  /* FSTRW: 0.9 writes strlen() and the bytes */
        uint64_t cell = (uint64_t)R(c, 1);
        uint32_t len = (uint32_t)(cell >> 32), sl = 0;
        const uint8_t *p = NULL;
        if (cell) {
            p = in_slab(c, (int64_t)(cell & 0xFFFF), (int64_t)(cell >> 16 & 0xFFFF), len);
            if (!p) { c->ferr = 1; return 0; }
            const uint8_t *z = memchr(p, 0, len);
            sl = z ? (uint32_t)(z - p) : len;
        }
        if (!c->fout || !snap_put(c->fout, &sl, 4) || (sl && !snap_put(c->fout, p, sl))) { c->ferr = 1; return 0; }
        return 1;
    }
    case 17:                                                    /* FCLOSE */
        return f_close(c, R(c, 1) != 0);
    case 18:                                                    /* INTERNAL */
        return c->load_hid;
    case 19:                                                    /* TX */
        return tx(c, R(c, 1));
    case 25:                                                    /* DEFER: r1 0 holds INSERT's HNSW add */
        if (R(c, 1) == 2) {                                    /* The handle to repack, once */
            if (!c->internal || c->rp_hid < 0) return 0;
            trine_vm_set_reg(c->vm, 1, c->rp_hid);
            trine_vm_set_reg(c->vm, 2, c->rp_word);
            trine_vm_set_reg(c->vm, 3, c->rp_word == 3 ? 1 : cx_room(cx_H[c->rp_hid], MAXSLABS, 0));
            c->rp_hid = -1;
            return 1;
        }
        if (R(c, 1) == 0) { c->dfr_hid = c->lent; c->dfr_tid = (int)R(c, 2); c->dfr_row = (int)R(c, 3); return 1; }
        if (!c->internal || c->dfr_hid < 0) return 0;          /* 1: the host's own run takes it back, once */
        trine_vm_set_reg(c->vm, 1, c->dfr_hid); trine_vm_set_reg(c->vm, 2, c->dfr_tid);
        trine_vm_set_reg(c->vm, 3, c->dfr_row);
        c->dfr_hid = -1;
        return 1;
    case 30: case 31: case 32: case 33: case 34:               /* HBATCH, HWORK, HNEXT, HPUT, HTAKE, */
    case 35: case 36: case 37:                                 /* HGROUP, HPPUT, HPTAKE */
        return hb_request(c->vm, (int)(k - 4096), c->worker, c->lent, c->in_tx);
    case 39: case 40: case 41: case 42: case 43: case 44:      /* GBATCH, GWORK, GNEXT, GPUT, GTAKE, GARG */
        return gb_request(c, (int)(k - 4096));
    }
    fprintf(stderr, "cdb: unknown host request %lld\n", (long long)k);
    exit(3);
}
