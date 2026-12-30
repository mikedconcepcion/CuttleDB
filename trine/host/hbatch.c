/* CuttleDB on Trine: INDEX ... HNSW's batch searches on worker VMs (stage 2), and its
 * linking's choosing and prunes on them too.
 *
 * A batch's nodes each search the graph as it stood before the batch, so their searches are independent. The line's
 * VM makes its batch's records, then asks HBATCH: while it waits, the host runs the searches on a pool of workers,
 * each a VM of its own (cdbi_worker) running the internal line "\0HSR". A worker borrows the handle's store
 * read-only and takes no lock: the line's VM holds the store's writer lock and is not running.
 *
 * Phase A: each worker takes the batch's nodes one at a time (HNEXT), searches, chooses each level's neighbours and
 * hands them to the host (HPUT). Phase B: the host groups the batch's links by the node they reach and its level,
 * each group's nodes in row order (a list changes only by the links that reach it); each worker takes groups
 * (HGROUP), replays their appends on a copy of the list and hands each prune's kept list to the host (HPPUT). The
 * line's VM then links the batch in row order as before, taking the chosen (HTAKE) and each prune's kept list
 * (HPTAKE) instead of computing them. Which worker did what changes nothing.
 *
 * HBATCH replies 0, and the line's VM does it all on its own, with one thread, in a transaction, or when a phase A
 * worker fails (the engine's memory out): the same graph. A phase B failure, or a prune the host does not hold,
 * leaves the batch's remaining prunes to the line's VM; CDB_HB_STRICT=1 makes either exit instead (the gates). */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "trine.h"
#include "cdb.h"
#include "cdbi.h"

#define HB_MAXB 256                         /* a batch's most nodes (hverb.tasm's hbuild) */
#define HB_LEVELS 17                        /* HNSW's levels, 0..16 */
#define HB_MAXW 64

typedef struct { uint32_t j; int32_t kept; uint32_t *ids; } PRes;     /* a prune: by node j, its kept list */
typedef struct { uint64_t key; uint32_t start, m, nres, cap, cur; PRes *res; } Group;   /* key: level << 32 | n */

typedef struct {
    int active, failed, hid, phase, bfail, pvalid;
    int64_t first, b, tslab, cbase, root;   /* the batch; the table's slab, the column's base, the root's slab */
    int64_t next, gnext;                    /* the next node (phase A) and group (phase B), taken by the workers */
    int top[HB_MAXB];                       /* each node's first level searched (-2: not yet) */
    uint32_t n[HB_MAXB][HB_LEVELS];         /* each level's chosen */
    uint64_t *cand[HB_MAXB][HB_LEVELS];
    Group *grp; uint32_t ngrp;              /* phase B's groups, by key */
    uint32_t *js;                           /* their nodes, in row order within each */
} Batch;

static Batch B;
static int THREADS = -1;                    /* -1: CDB_THREADS, else trine_cores(), at the first batch */
static int STRICT = -1;                     /* CDB_HB_STRICT */
static TrinePool *POOL;
static int MADE;                            /* POOL is made (read with no turn taken) */
static int BUSY;                            /* the workers' turn: one batch at a time, this file's or gbatch.c's */

void cdb_set_threads(int n) { THREADS = n < 1 ? 1 : n > HB_MAXW ? HB_MAXW : n; }

static int threads(void)
{
    if (THREADS < 0) {
        const char *e = getenv("CDB_THREADS");
        cdb_set_threads(e && *e ? atoi(e) : trine_cores());
    }
    return THREADS;
}

int hb_pool_made(void) { return __atomic_load_n(&MADE, __ATOMIC_ACQUIRE); }
int hb_threads(void) { return threads(); }   /* The threads, no turn taken and no pool made */

/* The workers' turn: the threads and the pool when taken, 0 with one thread or while another batch
 * holds it. The worker contexts and the pool are one set, so two batches never run together. */
int hb_turn(TrinePool **pool)
{
    int t = threads();
    if (t < 2 || __atomic_exchange_n(&BUSY, 1, __ATOMIC_ACQUIRE)) return 0;
    if (!POOL && !(POOL = trine_pool_create(t))) { hb_turn_end(); return 0; }
    __atomic_store_n(&MADE, 1, __ATOMIC_RELEASE);
    *pool = POOL;
    return t;
}
void hb_turn_end(void) { __atomic_store_n(&BUSY, 0, __ATOMIC_RELEASE); }

static void lost(const char *why)           /* the host's prunes off for the rest of the batch */
{
    B.pvalid = 0;
    if (STRICT < 0) { const char *e = getenv("CDB_HB_STRICT"); STRICT = e && *e == '1'; }
    if (STRICT) { fprintf(stderr, "cdb: batch prunes lost: %s\n", why); exit(3); }
}

static void drop(void)
{
    for (int j = 0; j < HB_MAXB; j++)
        for (int l = 0; l < HB_LEVELS; l++) { free(B.cand[j][l]); B.cand[j][l] = NULL; B.n[j][l] = 0; }
    for (uint32_t g = 0; g < B.ngrp; g++) {
        for (uint32_t r = 0; r < B.grp[g].nres; r++) free(B.grp[g].res[r].ids);
        free(B.grp[g].res);
    }
    free(B.grp); free(B.js);
    B.grp = NULL; B.js = NULL; B.ngrp = 0; B.pvalid = 0;
}

void hb_free(void)
{
    drop();
    trine_pool_destroy(POOL);
    POOL = NULL;
    __atomic_store_n(&MADE, 0, __ATOMIC_RELEASE);
}

static void *w_open(void *ctx, uint32_t w) { (void)ctx; return (void *)(uintptr_t)(w + 1); }
static void w_run(void *ctx, void *st, uint32_t item)
{
    (void)ctx; (void)item;
    if (!cdbi_worker((uint32_t)((uintptr_t)st - 1))) __atomic_store_n(&B.failed, 1, __ATOMIC_RELAXED);
}

static int64_t reg(TrineVM *vm, unsigned k) { return trine_vm_reg(vm, k); }

/* The first n bytes of a worker's object: at to read them, at_w to fill them (trine_host_get_w, Trine's Phase
 * 116: the check a store makes, so nothing lent read-only is written). */
static const uint8_t *at(TrineVM *vm, int64_t ref, int64_t n)
{
    void *p; uint32_t len;
    if (n < 0 || trine_host_get(vm, ref, &p, &len) || n > (int64_t)len) return NULL;
    return p;
}
static uint8_t *at_w(TrineVM *vm, int64_t ref, int64_t n)
{
    void *p; uint32_t len;
    if (n < 0 || trine_host_get_w(vm, ref, &p, &len) || n > (int64_t)len) return NULL;
    return p;
}

static int cmp64(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

/* Phase B's groups from phase A's chosen: each link (level, n, j) sorted, so a group's nodes are in row order. 0 when
 * memory is out. */
static int group(void)
{
    size_t total = 0;
    for (int j = 0; j < B.b; j++)
        for (int l = 0; l < HB_LEVELS; l++) total += B.n[j][l];
    if (!total) return 1;
    uint64_t *t = malloc(total * 8);
    B.js = malloc(total * 4);
    B.grp = malloc(total * sizeof *B.grp);
    if (!t || !B.js || !B.grp) { free(t); return 0; }
    size_t k = 0;
    for (int j = 0; j < B.b; j++)
        for (int l = 0; l < HB_LEVELS; l++)
            for (uint32_t i = 0; i < B.n[j][l]; i++)
                t[k++] = (uint64_t)l << 40 | (B.cand[j][l][i] & 0x7FFFFFFF) << 8 | (uint64_t)j;
    qsort(t, total, 8, cmp64);
    for (k = 0; k < total; k++) {
        uint64_t key = (t[k] >> 40) << 32 | (t[k] >> 8 & 0x7FFFFFFF);
        if (!B.ngrp || B.grp[B.ngrp - 1].key != key)
            B.grp[B.ngrp++] = (Group){ .key = key, .start = (uint32_t)k };
        B.grp[B.ngrp - 1].m++;
        B.js[k] = (uint32_t)(B.first + (int64_t)(t[k] & 255));
    }
    free(t);
    return 1;
}

static void run(int t, int64_t items)
{
    B.failed = 0; B.active = 1;
    TrineMany job = { .open = w_open, .run = w_run, .close = NULL, .ctx = NULL };
    trine_run_many(POOL, (uint32_t)(t < items ? t : items), &job);
    B.active = 0;
}

/* HBATCH: the line's batch (r1 its first node, r2 its size, r3 the table's slab, r4 the column's base, r5 the graph's
 * root's slab) searched by the workers; 1 when they did, 0 when the line's VM is to. */
static int64_t hbatch1(TrineVM *vm, int lent, int t, int64_t b)
{
    drop();
    B.hid = lent; B.first = reg(vm, 1); B.b = b; B.tslab = reg(vm, 3); B.cbase = reg(vm, 4); B.root = reg(vm, 5);
    B.next = 0; B.phase = 0;
    for (int j = 0; j < b; j++) B.top[j] = -2;
    run(t, b);
    for (int j = 0; j < b; j++) if (B.top[j] < -1) B.failed = 1;
    if (B.failed) { drop(); return 0; }
    if (!group()) { lost("memory"); return 1; }
    B.pvalid = 1;
    if (B.ngrp) {
        B.phase = 1; B.gnext = 0; B.bfail = 0;
        run(t, B.ngrp);
        B.phase = 0;
        if (B.failed) lost("a worker failed");
        else if (B.bfail) lost("a list over its capacity");
    }
    return 1;
}
static int64_t hbatch(TrineVM *vm, int lent, int in_tx)
{
    int64_t b = reg(vm, 2);
    TrinePool *pool;
    if (in_tx || lent < 0 || b < 2 || b > HB_MAXB) return 0;
    int t = hb_turn(&pool);                 /* 0: one thread, or a group-by's batch runs (the line's VM searches) */
    if (!t) return 0;
    int64_t r = hbatch1(vm, lent, t, b);
    hb_turn_end();
    return r;
}

/* Requests 4126-4133 (req.c forwards them): k - 4096 in 30..37. */
int64_t hb_request(TrineVM *vm, int k, int worker, int lent, int in_tx)
{
    switch (k) {
    case 30:                                                    /* HBATCH */
        return worker ? 0 : hbatch(vm, lent, in_tx);
    case 31:                                                    /* HWORK: a worker's batch */
        if (!worker || !B.active) return 0;
        trine_vm_set_reg(vm, 1, B.hid); trine_vm_set_reg(vm, 2, B.tslab); trine_vm_set_reg(vm, 3, B.cbase);
        trine_vm_set_reg(vm, 4, B.root); trine_vm_set_reg(vm, 5, B.phase);
        return 1;
    case 32: {                                                  /* HNEXT: r0 the next node's index (r1 the node) */
        if (!worker || !B.active || B.phase) return -1;
        int64_t j = __atomic_fetch_add(&B.next, 1, __ATOMIC_RELAXED);
        if (j >= B.b) return -1;
        trine_vm_set_reg(vm, 1, B.first + j);
        return j;
    }
    case 33: {                                                  /* HPUT: r2 chosen at r1, node r3, level r4 */
        int64_t n = reg(vm, 2), j = reg(vm, 3), l = reg(vm, 4);
        if (!worker || !B.active || B.phase || j < 0 || j >= B.b || l < 0 || l >= HB_LEVELS || n < 0 || n > 4096)
            goto fail;
        if (B.top[j] == -2) B.top[j] = (int)l;
        if (n) {
            const uint8_t *p = at(vm, reg(vm, 1), 8 * n);
            uint64_t *c = p ? malloc((size_t)n * 8) : NULL;
            if (!c) goto fail;
            memcpy(c, p, (size_t)n * 8);
            B.cand[j][l] = c;
        }
        B.n[j][l] = (uint32_t)n;
        return 1;
    fail:
        if (worker) __atomic_store_n(&B.failed, 1, __ATOMIC_RELAXED);
        return 0;
    }
    case 34: {                                                  /* HTAKE: node r2's level r3 into r1; -1 its first */
        int64_t j = reg(vm, 2), l = reg(vm, 3);
        if (worker || j < 0 || j >= B.b || l < -1 || l >= HB_LEVELS) break;
        if (l < 0) return B.top[j];
        int64_t n = B.n[j][l];
        if (n) {
            uint8_t *p = at_w(vm, reg(vm, 1), 8 * n);
            if (!p || !B.cand[j][l]) break;
            memcpy(p, B.cand[j][l], (size_t)n * 8);
            free(B.cand[j][l]); B.cand[j][l] = NULL; B.n[j][l] = 0;
        }
        return n;
    }
    case 35: {                                                  /* HGROUP: r0 the next group; its nodes to r1 */
        if (!worker || !B.active || B.phase != 1) return -1;
        int64_t g = __atomic_fetch_add(&B.gnext, 1, __ATOMIC_RELAXED);
        if (g >= B.ngrp) return -1;
        Group *G = &B.grp[g];
        uint8_t *p = at_w(vm, reg(vm, 1), 4 * (int64_t)G->m);
        if (!p) { __atomic_store_n(&B.failed, 1, __ATOMIC_RELAXED); return -1; }
        memcpy(p, B.js + G->start, 4 * (size_t)G->m);
        trine_vm_set_reg(vm, 1, (int64_t)(G->key & 0xFFFFFFFF)); trine_vm_set_reg(vm, 2, (int64_t)(G->key >> 32));
        trine_vm_set_reg(vm, 3, G->m);
        return g;
    }
    case 36: {                                                  /* HPPUT: group r1's prune by node r2, r4 kept at r3 */
        int64_t g = reg(vm, 1), j = reg(vm, 2), kept = reg(vm, 4);
        if (!worker || !B.active || B.phase != 1 || g < 0 || g >= B.ngrp) goto pfail;
        if (kept < 0) { __atomic_store_n(&B.bfail, 1, __ATOMIC_RELAXED); return 0; }
        Group *G = &B.grp[g];
        const uint8_t *p = kept <= 256 ? at(vm, reg(vm, 3), 4 * kept) : NULL;
        uint32_t *ids = p ? malloc(4 * (size_t)kept + 4) : NULL;
        if (!ids) goto pfail;
        memcpy(ids, p, 4 * (size_t)kept);
        if (G->nres == G->cap) {
            uint32_t cap = G->cap ? 2 * G->cap : 4;
            PRes *r = realloc(G->res, cap * sizeof *r);
            if (!r) { free(ids); goto pfail; }
            G->res = r; G->cap = cap;
        }
        G->res[G->nres++] = (PRes){ (uint32_t)j, (int32_t)kept, ids };
        return 1;
    pfail:
        if (worker) __atomic_store_n(&B.failed, 1, __ATOMIC_RELAXED);
        return 0;
    }
    case 37: {                                                  /* HPTAKE: n r1's prune at level r2 by node r3 to r4 */
        if (worker) break;
        if (!B.pvalid) return -1;
        int64_t n = reg(vm, 1), l = reg(vm, 2), j = reg(vm, 3);
        if (n < 0 || n > 0x7FFFFFFF || l < 0 || l >= HB_LEVELS) { lost("a bad prune"); return -1; }
        uint64_t key = (uint64_t)l << 32 | (uint64_t)n;
        uint32_t lo = 0, hi = B.ngrp;
        while (lo < hi) { uint32_t mid = (lo + hi) / 2; if (B.grp[mid].key < key) lo = mid + 1; else hi = mid; }
        Group *G = lo < B.ngrp && B.grp[lo].key == key ? &B.grp[lo] : NULL;
        if (!G || G->cur >= G->nres || G->res[G->cur].j != (uint64_t)j) { lost("a prune not held"); return -1; }
        PRes *r = &G->res[G->cur];
        uint8_t *p = at_w(vm, reg(vm, 4), 4 * (int64_t)r->kept);
        if (!p) { lost("its list"); return -1; }
        memcpy(p, r->ids, 4 * (size_t)r->kept);
        free(r->ids); r->ids = NULL;
        G->cur++;
        return r->kept;
    }
    }
    fprintf(stderr, "cdb: bad batch request %d\n", k);
    exit(3);
}
