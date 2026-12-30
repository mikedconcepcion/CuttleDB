/* CuttleDB on Trine: GROUPBY's scan on worker VMs.
 *
 * A number group-by that counts into gdirect.tasm's one-object table asks GBATCH. The host cuts the key column's
 * chunks into parts in row order and runs the pool's workers (hbatch.c's turn: one batch at a time, HNSW's or a
 * group-by's), each a VM of its own running the internal line "\0HSR" (engine/gpar.tasm, by way of v_hsrw) on the
 * handle's store, borrowed read-only: the line's VM holds the store's lock and is not running. A worker takes parts
 * (GNEXT), counts each into a table of its own and hands it over (GPUT), or says the part cannot be counted apart
 * (a fraction among the values of a sum, a NaN under MIN or MAX, a key that is not a whole number): then every
 * worker stops, GBATCH answers 0 and the line's VM scans alone, as it does with one thread, in a transaction, or
 * when the turn is taken.
 * Else the tables stay with the line's context and its VM takes them in row order (GTAKE) and merges them.
 *
 * The host cuts parts and carries bytes; what a table means is the engine's. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "trine.h"
#include "cdbx.h"
#include "cdbi.h"

#define GB_MAXP 128                         /* a line's most parts: twice the threads (hbatch.c: 64 at most) */
#define GB_SLOTS 3276                       /* gdirect.tasm's one-object table: 20 bytes a slot */

#define GB_SCAN_PER 3                       /* A scan verb's column has this many chunks a thread, or more */

typedef struct { uint8_t *tab; int64_t groups; } GPart;
typedef struct { int parts; int64_t bytes; GPart p[GB_MAXP]; } GRes;

static struct {
    int hid, parts, next, bad;              /* next: the part a worker takes; bad: a part refused, or a worker failed */
    int64_t par[6];                         /* the table's header, the key's and the value's column, op, least, slots */
    int64_t chunks, per;                    /* the column's chunks, and a part's */
    GRes *res;                              /* the run's tables; NULL outside a run */
    const void *arg; uint32_t argn;         /* A KNN's query, in the VM of the line, which waits */
} G;

static int64_t reg(Ctx *c, unsigned k) { return trine_vm_reg(c->vm, k); }

static void res_free(GRes *r)
{
    if (!r) return;
    for (int p = 0; p < r->parts; p++) free(r->p[p].tab);
    free(r);
}

void gb_drop(Ctx *c) { res_free(c->gb); c->gb = NULL; }

static void *w_open(void *ctx, uint32_t w) { (void)ctx; return (void *)(uintptr_t)(w + 1); }
static void w_run(void *ctx, void *st, uint32_t item)
{
    (void)ctx; (void)item;
    if (!cdbi_worker((uint32_t)((uintptr_t)st - 1))) __atomic_store_n(&G.bad, 1, __ATOMIC_RELAXED);
}

/* Waking the pool costs a line 5 microseconds with two threads and 45 with twelve, so MIN, MAX and
 * FCOUNT (op 16 and above) are left to the line on a column under GB_SCAN_PER chunks a thread: 24,573 rows a
 * thread. CDB_GB_SCAN_PER sets the chunks (0: any size the engine asks, the gate's small tables);
 * CDB_GB_TRACE=1 writes each such GBATCH to stderr (check/scan2.py). */
static int scan_per = -1, scan_trace;
static void scan_note(int64_t chunks, int th, int64_t parts)
{
    if (scan_trace) fprintf(stderr, "gbatch scan chunks %lld threads %d parts %lld\n", (long long)chunks, th, (long long)parts);
}

/* ---- a scan verb's "the workers or the line alone", learned from the lines' own times ------------
 * Off unless CDB_LEARN=1. A class is a size: the column's chunks, each count a class up to 64, from there two
 * classes to a doubling (MIN, MAX and FCOUNT share it: two arms in turn on one column cost both, the column
 * moving between the cores' caches). An arm is 0, the line alone, or 1, the workers; the fixed rule gives a
 * class its first arm. Such a line is timed from its GBATCH to its end (cdb.c's run); an arm's estimate is the
 * mean of its first sixteen lines, then a sixteenth of each new one (from the eighth line on a line counts for
 * at most three times the estimate). The other arm is tried a run of L_RUN lines at a time, the first L_WARM of
 * a run not counted (workers woken after a rest answer in 50 to 100 microseconds, then 30, 25, and only from
 * about the sixth line as they do in steady use: measured), and only
 * when 2% (CDB_LEARN_PCT) of the time the class has taken so far, less what trying has already cost, covers what
 * the run is expected to cost: the other arm's known excess a line, or as much again as the line when it was
 * never tried, and the workers' start when they are not started. So a short session pays nothing for learning
 * and a long one that share at most, by the estimate. After a run the other arm is taken for the class when its
 * estimate stands a tenth under the first's; each time it loses it is looked at half as often. Both arms give the
 * same reply (checked). CDB_LEARN_REPORT=1 writes the classes to stderr when the library
 * is freed; 2 writes every tried line too (T, the size, the arm, counted or not, its microseconds). */
typedef struct { uint32_t n[2], since, gap, run; double est[2], total, spent; int best, seen; } LClass;
#define L_SIZES 112
#define L_RUN 24
#define L_WARM 8
#define L_START_NS 1200000.0                /* the workers' start: 0.8 to 1.0 ms measured */
static LClass LC[L_SIZES];
static int learn_on = -1, learn_report, L_LOCK;
static double learn_frac = 0.02;

static double l_now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec * 1e9 + (double)t.tv_nsec;
}
static void l_lock(void) { while (__atomic_exchange_n(&L_LOCK, 1, __ATOMIC_ACQUIRE)) { } }
static void l_unlock(void) { __atomic_store_n(&L_LOCK, 0, __ATOMIC_RELEASE); }

static int learning(void)
{
    int on = __atomic_load_n(&learn_on, __ATOMIC_ACQUIRE);
    if (on >= 0) return on;
    l_lock();
    on = __atomic_load_n(&learn_on, __ATOMIC_ACQUIRE);
    if (on < 0) {
        const char *e = getenv("CDB_LEARN");
        on = e && *e == '1';
        if (on) {
            const char *r = getenv("CDB_LEARN_REPORT"), *p = getenv("CDB_LEARN_PCT");
            learn_report = r ? atoi(r) : 0;
            if (p && *p) learn_frac = atof(p) / 100.0;
        }
        __atomic_store_n(&learn_on, on, __ATOMIC_RELEASE);
    }
    l_unlock();
    return on;
}

static int l_size(int64_t chunks)
{
    if (chunks < 64) return (int)chunks;
    int k = 6;
    while (k < 28 && ((int64_t)2 << k) <= chunks) k++;                  /* 2^k <= chunks < 2^(k+1) */
    int s = 64 + 2 * (k - 6) + (chunks >= ((int64_t)3 << k) / 2);
    return s < L_SIZES ? s : L_SIZES - 1;
}

/* The arm for this line (`rule`: the fixed rule's), and the line's clock started. */
static int learn_pick(Ctx *c, int64_t chunks, int rule)
{
    int k = l_size(chunks), made = hb_pool_made(), skip = 0, last = 0;
    l_lock();
    LClass *L = &LC[k];
    if (!L->seen) { L->seen = 1; L->best = rule; L->gap = 16; }
    int arm = L->best, other = !arm;
    if (!L->run && L->n[arm] >= 8 && ++L->since >= (L->n[other] ? L->gap : 1u)) {
        double cur = L->est[arm];
        double extra = L_RUN * (L->n[other] ? (L->est[other] > cur ? L->est[other] - cur : 0) : cur);
        if (other == 1 && !made) extra += L_START_NS;
        if (learn_frac * L->total - L->spent >= extra) { L->run = L_RUN; L->since = 0; }
    }
    if (L->run) {
        arm = other;
        skip = L->run > L_RUN - L_WARM;
        last = --L->run == 0;
    }
    l_unlock();
    c->lrn_size = k; c->lrn_arm = arm; c->lrn_skip = skip || (arm == 1 && !made); c->lrn_last = last;
    c->lrn_t0 = l_now();
    return arm;
}

/* After the line (cdb.c's run): its time goes to its arm, and a run's last line decides. */
void gb_learn_done(Ctx *c)
{
    double dt = l_now() - c->lrn_t0;
    int arm = c->lrn_arm;
    c->lrn_arm = -1;
    l_lock();
    LClass *L = &LC[c->lrn_size];
    int o = !L->best;
    L->total += dt;
    if (learn_report > 1 && arm == o)
        fprintf(stderr, "T %d %d %d %.1f\n", c->lrn_size, arm, !c->lrn_skip, dt / 1e3);
    if (arm == o && L->n[L->best] && dt > L->est[L->best]) L->spent += dt - L->est[L->best];
    if (!c->lrn_skip) {
        if (L->n[arm] >= 8 && dt > 3 * L->est[arm]) dt = 3 * L->est[arm];
        L->est[arm] += (dt - L->est[arm]) / (L->n[arm] < 16 ? L->n[arm] + 1 : 16);
        L->n[arm]++;
    }
    if (c->lrn_last && arm == o) {
        if (L->n[o] >= 8 && L->est[o] < 0.9 * L->est[L->best]) { L->best = o; L->gap = 16; L->since = 0; }
        else if (L->gap < 1024) L->gap *= 2;
    }
    l_unlock();
}

void gb_learn_report(void)
{
    if (__atomic_load_n(&learn_on, __ATOMIC_ACQUIRE) != 1 || learn_report < 1) return;
    for (int k = 0; k < L_SIZES; k++) {
        LClass *L = &LC[k];
        if (!L->seen) continue;
        fprintf(stderr, "learn size %d alone %u %.2f workers %u %.2f best %d total_us %.0f spent_us %.0f\n", k,
                L->n[0], L->est[0] / 1e3, L->n[1], L->est[1] / 1e3, L->best, L->total / 1e3, L->spent / 1e3);
    }
}

/* GBATCH: r1 the table's header (its byte in the store), r2 the key column's base, r3 the value's, r4 the op, r5
 * the least key, r6 the slots, r7 the column's chunks. The parts, when every one was counted; 0: the line alone. */
static int64_t gbatch(Ctx *c)
{
    int64_t slots = reg(c, 6), chunks = reg(c, 7);
    gb_drop(c);
    if (c->worker || c->in_tx || c->lent < 0 || slots < 1 || slots > GB_SLOTS || chunks < 2) return 0;
    int scan = reg(c, 4) >= 16;
    if (scan) {
        if (scan_per < 0) {
            const char *e = getenv("CDB_GB_SCAN_PER"), *tr = getenv("CDB_GB_TRACE");
            scan_per = e && *e ? atoi(e) : GB_SCAN_PER;
            if (scan_per < 0) scan_per = 0;
            scan_trace = tr && *tr == '1';
        }
        int th = hb_threads();
        int arm = !(th > 1 && chunks < (int64_t)scan_per * th);     /* the fixed rule: 1 the workers, 0 alone */
        if (th > 1 && reg(c, 4) != 20 && learning()) arm = learn_pick(c, chunks, arm);
        if (!arm) { scan_note(chunks, th, 0); return 0; }
    }
    void *arg = NULL; uint32_t argn = 0;                        /* op 20, a KNN: r12 its query, r8 the elements */
    if (reg(c, 4) == 20 && (trine_host_get(c->vm, reg(c, 12), &arg, &argn) || reg(c, 8) < 1
                            || reg(c, 8) > (int64_t)argn / 4)) return 0;
    TrinePool *pool;
    int t = hb_turn(&pool);
    if (!t) { c->lrn_arm = -1; return 0; }                      /* no turn: the line is not timed */
    /* Under SUM and AVG (ops 1 and 4) a worker tests every value before it counts a chunk, and two
     * workers are slower than the line alone (3,162 against 2,561 microseconds a million rows); three are not */
    if (t < 3 && (reg(c, 4) == 1 || reg(c, 4) == 4)) { hb_turn_end(); return 0; }
    GRes *res = calloc(1, sizeof *res);
    if (!res) { hb_turn_end(); c->lrn_arm = -1; return 0; }
    int64_t parts = 2 * (int64_t)t < chunks ? 2 * (int64_t)t : chunks;
    G.per = (chunks + parts - 1) / parts;
    parts = (chunks + G.per - 1) / G.per;
    res->parts = (int)parts; res->bytes = slots * 20;
    G.hid = c->lent; G.chunks = chunks; G.parts = (int)parts; G.next = 0; G.bad = 0;
    for (int k = 0; k < 6; k++) G.par[k] = reg(c, 1 + (unsigned)k);
    G.res = res; G.arg = arg; G.argn = arg ? (uint32_t)(reg(c, 8) * 4) : 0;
    TrineMany job = { .open = w_open, .run = w_run, .close = NULL, .ctx = NULL };
    trine_run_many(pool, (uint32_t)(t < parts ? t : parts), &job);
    int bad = G.bad;
    for (int p = 0; p < res->parts; p++) if (!res->p[p].tab) bad = 1;
    G.res = NULL; G.arg = NULL; G.argn = 0;
    hb_turn_end();
    if (bad) { res_free(res); c->lrn_arm = -1; return 0; }
    c->gb = res;
    if (scan) scan_note(chunks, t, parts);
    return parts;
}

/* Requests 4135-4140. GWORK, GNEXT, GPUT and GARG are a worker's, inside a run; GBATCH and GTAKE the line's. */
int64_t gb_request(Ctx *c, int k)
{
    TrineVM *vm = c->vm;
    switch (k) {
    case 39:                                /* GBATCH */
        return gbatch(c);
    case 40:                                /* GWORK: the run's handle and what GBATCH was given, in r1 to r7 */
        if (!c->worker || !G.res) return 0;
        trine_vm_set_reg(vm, 1, G.hid);
        for (int i = 0; i < 6; i++) trine_vm_set_reg(vm, 2 + (unsigned)i, G.par[i]);
        return 1;
    case 41: {                              /* GNEXT: the next part (-1 none left, or the run refused): r1 its first */
        if (!c->worker || !G.res || __atomic_load_n(&G.bad, __ATOMIC_RELAXED)) return -1;   /* chunk, r2 its end */
        int p = __atomic_fetch_add(&G.next, 1, __ATOMIC_RELAXED);
        if (p >= G.parts) return -1;
        int64_t end = (p + 1) * G.per < G.chunks ? (p + 1) * G.per : G.chunks;
        trine_vm_set_reg(vm, 1, p * G.per); trine_vm_set_reg(vm, 2, end);
        return p;
    }
    case 42: {                              /* GPUT: part r1's table r2, of r3 groups (-1: not to be counted apart) */
        int64_t p = reg(c, 1), groups = reg(c, 3);
        GRes *r = G.res;
        void *src; uint32_t len;
        uint8_t *tab = NULL;
        if (c->worker && r && p >= 0 && p < r->parts && !r->p[p].tab && groups >= 0
            && !trine_host_get(vm, reg(c, 2), &src, &len) && r->bytes <= (int64_t)len
            && (tab = malloc((size_t)r->bytes))) {
            memcpy(tab, src, (size_t)r->bytes);
            r->p[p].groups = groups; r->p[p].tab = tab;
            return 1;
        }
        __atomic_store_n(&G.bad, 1, __ATOMIC_RELAXED);
        return 0;
    }
    case 43: {                              /* GTAKE: part r2's table into the object r1, its groups; -1 when the */
        GRes *r = c->gb;                    /* line holds no such part. r2 -1: the line is done with them */
        int64_t p = reg(c, 2);
        void *dst; uint32_t len;
        if (p == -1) { gb_drop(c); return 0; }
        if (c->worker || !r || p < 0 || p >= r->parts) return -1;
        if (trine_host_get_w(vm, reg(c, 1), &dst, &len) || r->bytes > (int64_t)len) return -1;
        memcpy(dst, r->p[p].tab, (size_t)r->bytes);
        return r->p[p].groups;
    }
    case 44: {                              /* GARG: a KNN's query into the object r1: its bytes, or 0 */
        void *dst; uint32_t len;
        if (!c->worker || !G.res || !G.argn || trine_host_get_w(vm, reg(c, 1), &dst, &len) || len < G.argn) return 0;
        memcpy(dst, G.arg, G.argn);
        return G.argn;
    }
    }
    return 0;
}
