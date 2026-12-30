/* CuttleDB on Trine: the host side of the in-process call.
 *
 * The host moves bytes and holds memory; the engine (a Trine program, the files in engine/) parses the line, checks it,
 * changes the tables and writes the reply. The engine asks for what only the host can do with `host 4096 + k`;
 * req.c answers those requests, and its header lists them (two files since 1.1.0).
 *
 * A handle is one region: reserved whole at OPEN (32,767 slabs of 64 KiB, Trine's lend limit), committed one slab
 * at OPEN, then 16 at a time. Each slab is a Trine object: an 8-byte header written here when the slab
 * is committed, then 65,528 bytes that are the engine's. Slab 0's payload starts with the counters both sides use
 * (SB_*).
 *
 * Threads: every calling thread gets its own image, JIT and VM (Trine's rule until two VMs on one image
 * are tested), and one readers-writer lock guards the store. A call that lends read-only, or nothing, holds it
 * shared; one that lends writable, opens or closes holds it alone.
 *
 * Transactions: a context is a thread's, and the server gives each connection its own thread, so a
 * transaction lives in the context: 0.9's undo entries and buffered lines, and the rows DELETE and DELW saved.
 * The engine reads its state from r48 (inside one), r49 (its handle) and r63 (entries plus lines) and changes it
 * with TX. A thread that ends inside one has it rolled back; a checkpoint waits while another
 * context's open transaction has changed the handle. */
#include "cdbx.h"
#include "cdbi.h"
#include "trine.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#include <sys/time.h>
#include <pthread.h>
#endif

static uint8_t *TBIN; static size_t NTBIN; static int USEJIT; static unsigned GEN;
Region *cx_H[NHANDLES];
Ctx *cx_CTXS;
unsigned long long cx_COMMITTED, cx_START_MS;
static unsigned long long PEAK;
cdb_event_fn cx_EVENT_HOOK;
int (*cx_CONN_COUNTER)(void);
static _Thread_local Ctx *ME;
static Ctx *SPARE;                          /* contexts whose threads ended (cdb_thread_done), for the next thread */

/* ---- locks ------------------------------------------------------------------------------------------------- */
#ifdef _WIN32
static SRWLOCK LIST = SRWLOCK_INIT;
/* Readers share, a writer is alone, and neither kind starves the other (pflock.h). */
#include "pflock.h"
static PfLock STORE = PFLOCK_INIT;
static void rd_lock(void) { pf_rd_lock(&STORE); }
static void rd_unlock(void) { pf_rd_unlock(&STORE); }
static void wr_lock(void) { pf_wr_lock(&STORE); }
static void wr_unlock(void) { pf_wr_unlock(&STORE); }
static CONDITION_VARIABLE TXEND = CONDITION_VARIABLE_INIT;
static void end_wait(int ms) { SleepConditionVariableSRW(&TXEND, &LIST, (DWORD)ms, 0); }
static void end_wake(void) { WakeAllConditionVariable(&TXEND); }
void cx_list_lock(void) { AcquireSRWLockExclusive(&LIST); }
void cx_list_unlock(void) { ReleaseSRWLockExclusive(&LIST); }
#else
static pthread_rwlock_t STORE = PTHREAD_RWLOCK_INITIALIZER;
static pthread_mutex_t LIST = PTHREAD_MUTEX_INITIALIZER;
static void rd_lock(void) { pthread_rwlock_rdlock(&STORE); }
static void rd_unlock(void) { pthread_rwlock_unlock(&STORE); }
static void wr_lock(void) { pthread_rwlock_wrlock(&STORE); }
static void wr_unlock(void) { pthread_rwlock_unlock(&STORE); }
static pthread_cond_t TXEND = PTHREAD_COND_INITIALIZER;
static void end_wait(int ms)
{
    struct timeval t; struct timespec at;
    gettimeofday(&t, NULL);
    long long us = t.tv_usec + (long long)ms * 1000;
    at.tv_sec = t.tv_sec + (time_t)(us / 1000000); at.tv_nsec = (long)(us % 1000000) * 1000;
    pthread_cond_timedwait(&TXEND, &LIST, &at);
}
static void end_wake(void) { pthread_cond_broadcast(&TXEND); }
void cx_list_lock(void) { pthread_mutex_lock(&LIST); }
void cx_list_unlock(void) { pthread_mutex_unlock(&LIST); }
#endif
/* The lock a request needs: 1 shared, 2 alone. A call that read under the shared lock never asks to write. */
void cx_need(Ctx *c, int mode)
{
    if (c->worker || c->lock >= mode) return;           /* a worker runs inside its line's lock (hbatch.c) */
    if (c->lock == 1) { fprintf(stderr, "cdb: a call that read the store asked to write it\n"); exit(3); }
    if (mode == 2) wr_lock(); else rd_lock();
    c->lock = mode;
}
static void unlock_all(Ctx *c)
{
    if (c->lock == 2) wr_unlock(); else if (c->lock == 1) rd_unlock();
    c->lock = 0;
}
/* A handle that a transaction has changed is that connection's until the transaction ends.
 * Its undo entries name rows by their places, so another's row written between them was lost or left behind by a
 * ROLLBACK, and the log had the lines in another order than the memory. cx_HOLD is read and written under the store's
 * writer lock. A line that would write asks before it has changed anything: it lets go of that lock, waits for the
 * end of a transaction, looks again, and is refused after BUSY_MS. The list's lock is taken before the store's is let
 * go, and cx_tx_ended takes it too: no end is missed in between. A word search asks to write because it may have to
 * make its index, which names no row for an undo: it does not wait. SAVE only reads, and waits: a copy is to hold
 * no change that may still be taken back. */
Ctx *cx_HOLD[NHANDLES];
static int WAITING;                                 /* lines that wait: an end wakes no one when there is none */
static int busy_ms(void)
{
    static int MS = -1;                             /* read under the store's writer lock */
    if (MS < 0) { const char *e = getenv("CDB_BUSY_MS"); int n = e && *e ? atoi(e) : 5000; MS = n < 0 ? 0 : n; }
    return MS;
}
static int starts(const Ctx *c, int at, const char *w)      /* the line's word at `at` is w, in either case */
{
    int i = at;
    for (; *w; w++, i++) if (i >= c->nline || (c->line[i] & ~32) != *w) return 0;
    return i < c->nline && c->line[i] == ' ';
}
static int waits(const Ctx *c, int rw)
{
    if (!rw) return !memcmp(c->line, "SAVE ", 5);
    if (!memcmp(c->line, "SQL ", 4)) {
        int i = 4;
        while (i < c->nline && (c->line[i] == ' ' || (c->line[i] >= '0' && c->line[i] <= '9'))) i++;
        return !starts(c, i, "SELECT");
    }
    return memcmp(c->line, "LSEARCH ", 8) && memcmp(c->line, "SEARCH ", 7) && memcmp(c->line, "BSEARCH ", 8);
}
int cx_busy(Ctx *c, int hid, int rw)
{
    if (c->busy) return 1;
    if (!cx_HOLD[hid] || cx_HOLD[hid] == c || c->internal || !waits(c, rw)) return 0;
    int mode = c->lock;
    unsigned long long end = cx_now_ms() + (unsigned long long)busy_ms(), now;
    while (cx_HOLD[hid] && cx_HOLD[hid] != c) {
        if ((now = cx_now_ms()) >= end) { c->busy = 1; return 1; }
        __atomic_add_fetch(&WAITING, 1, __ATOMIC_SEQ_CST);
        cx_list_lock();
        unlock_all(c);
        end_wait((int)(end - now));
        cx_list_unlock();
        __atomic_sub_fetch(&WAITING, 1, __ATOMIC_SEQ_CST);
        cx_need(c, mode);
    }
    return 0;
}
void cx_tx_ended(void)
{
    if (!__atomic_load_n(&WAITING, __ATOMIC_SEQ_CST)) return;
    cx_list_lock(); end_wake(); cx_list_unlock();
}
/* The reply of a line that was refused so: SQL's errors begin with "-ERR sql:". */
#define BUSY_OLD "-ERR busy: another connection's transaction is open on this database\r\n"
#define BUSY_SQL "-ERR sql: another connection's transaction is open on this database: try again after it\r\n"
static const char *busy_err(const Ctx *c) { return c->nline > 4 && !memcmp(c->line, "SQL ", 4) ? BUSY_SQL : BUSY_OLD; }

void cdbi_store_lock(int on)                        /* the log's sync timer (wal.c) */
{
    if (on) rd_lock(); else rd_unlock();
}

/* Once a write has not reached its log, memory holds what the log lacks, so no line runs
 * again: each replies -ERR wal (the line whose write failed included), and the server stops (conn.c). */
static volatile int WAL_DEAD;
void cdbi_wal_dead(int hid)
{
    if (!WAL_DEAD && hid >= 0)                  /* -1: said already (wal.c, a file that could not be read) */
        fprintf(stderr, "cdb: the log of handle %d could not be written: each line now replies -ERR wal\n", hid);
    WAL_DEAD = 1;
}
int cdb_wal_dead(void) { return WAL_DEAD; }
#define WAL_ERR "-ERR wal\r\n"

unsigned long long cx_now_ms(void)            /* 0.9's now_ms() */
{
#ifdef _WIN32
    static LARGE_INTEGER freq = { 0 };
    LARGE_INTEGER c;
    if (!freq.QuadPart) QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&c);
    if (freq.QuadPart == 10000000) return (unsigned long long)c.QuadPart / 10000;   /* The same number */
    return (unsigned long long)((c.QuadPart * 1000) / freq.QuadPart);
#else
    struct timeval tv; gettimeofday(&tv, NULL);
    return (unsigned long long)tv.tv_sec * 1000ULL + (unsigned long long)tv.tv_usec / 1000ULL;
#endif
}

static void wr32(uint8_t *p, uint32_t v) { memcpy(p, &v, 4); }

/* ---- regions ----------------------------------------------------------------------------------------------- */
static uint8_t *reserve(size_t n)
{
#ifdef _WIN32
    return VirtualAlloc(NULL, n, MEM_RESERVE, PAGE_NOACCESS);
#else
    void *p = mmap(NULL, n, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    return p == MAP_FAILED ? NULL : p;
#endif
}
static int commit(uint8_t *at, size_t n)
{
#ifdef _WIN32
    return VirtualAlloc(at, n, MEM_COMMIT, PAGE_READWRITE) ? 0 : -1;
#else
    return mprotect(at, n, PROT_READ | PROT_WRITE);
#endif
}
void cx_release(uint8_t *base)
{
#ifdef _WIN32
    VirtualFree(base, 0, MEM_RELEASE);
#else
    munmap(base, (size_t)MAXSLABS * SLAB);
#endif
}
/* Commit slabs [r->committed, to) and write their headers (under the lock held alone). */
int cx_grow(Region *r, uint32_t to)
{
    if (to > MAXSLABS) to = MAXSLABS;
    if (to <= r->committed) return 0;
    if (commit(r->base + (size_t)r->committed * SLAB, (size_t)(to - r->committed) * SLAB)) return -1;
    uint64_t h = trine_lend_header(PAYLOAD, 1);
    for (uint32_t k = r->committed; k < to; k++) memcpy(r->base + (size_t)k * SLAB, &h, 8);
    cx_COMMITTED += (unsigned long long)(to - r->committed) * SLAB;
    if (cx_COMMITTED > PEAK) PEAK = cx_COMMITTED;
    r->committed = to;
    wr32(r->base + 8 + SB_COMMITTED, to);
    return 0;
}
void cx_lend(Ctx *c, int hid, int rw)
{
    Region *r = cx_H[hid];
    size_t n = (size_t)r->committed * SLAB;
    if (rw) trine_vm_lend_rw(c->vm, r->base, n); else trine_vm_lend(c->vm, r->base, n);
    c->lent = hid; c->lent_rw = rw;
}
void cx_unlend(Ctx *c) { trine_vm_lend(c->vm, NULL, 0); c->lent = -1; }


void cx_new_handle(int hid)
{
    Region *r = calloc(1, sizeof *r);
    if (!r || !(r->base = reserve((size_t)MAXSLABS * SLAB)) || cx_grow(r, 1)) {
        fprintf(stderr, "cdb: cannot reserve a handle's region\n"); exit(3);
    }
    wr32(r->base + 8 + SB_USED, 1);
    cx_H[hid] = r;
}

/* ---- the call ---------------------------------------------------------------------------------------------- */
/* The engine's image and its compiled code, one for every context made since cdb_init (
 * several VMs may run at once on one image and one JIT). cdb_init_mem loads the image; the first context compiles
 * it; cdb_free frees both, after the contexts. A second cdb_init with no cdb_free between keeps the earlier one
 * for the contexts that still run on it. */
typedef struct VmSlot { TrineVM *vm; int free; } VmSlot;
typedef struct Eng {
    TrineImage *img; TrineJit *jit; int built;
    VmSlot **slots; int nslot, capslot;     /* Every VM made on this image, held or free */
    struct Eng *older;
} Eng;
static Eng *ENG;
static Eng *eng_of(const Ctx *c) { Eng *e = ENG; while (e && e->img != c->img) e = e->older; return e; }
static int slot_claim(VmSlot *s)
{
    int one = 1;
    return __atomic_compare_exchange_n(&s->free, &one, 0, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED);
}

/* VMs are lent. Every line resets its VM and nothing stays lent to it between lines (run), so a VM carries
 * nothing from one line to the next: a context takes one when it has a line to run and gives it back when its
 * thread waits (cdb_thread_idle), ends (cdb_thread_done) or finishes a batch (cdbi_worker). A context inside a
 * transaction keeps its VM, so its ROLLBACK at a disconnect never waits on memory.
 * Giving back marks the VM free; it stays the context's home. Taking claims the home VM again if no one took it
 * meanwhile (no lock: a busy connection keeps running on the same VM), else the first free VM, else a new one.
 * vm_take: 0 when the system gives no memory for a VM: the caller's line is answered NOMEM_ERR, and
 * nothing exits. */
#define NOMEM_ERR "-ERR memory\r\n"
static int vm_take(Ctx *c)
{
    if (c->vm) return 1;
    VmSlot *s = c->home;
    if (s && slot_claim(s)) { c->vm = s->vm; return 1; }
    s = NULL;
    cx_list_lock();
    Eng *e = eng_of(c);
    for (int i = 0; e && i < e->nslot && !s; i++) if (slot_claim(e->slots[i])) s = e->slots[i];
    cx_list_unlock();
    if (!s) {
        s = calloc(1, sizeof *s);
        if (!s || trine_vm_new(&s->vm, c->img, NULL, c->jit, NULL)) {
            free(s);
            return 0;
        }
        cx_list_lock();
        e = eng_of(c);
        if (e && e->nslot == e->capslot) {
            int cap = e->capslot ? e->capslot * 2 : 16;
            VmSlot **v = realloc(e->slots, sizeof *v * (size_t)cap);
            if (v) { e->slots = v; e->capslot = cap; } else e = NULL;
        }
        if (e) e->slots[e->nslot++] = s;
        cx_list_unlock();
        if (!e) { trine_vm_free(s->vm); free(s); return 0; }
    }
    c->home = s; c->vm = s->vm;
    return 1;
}
static void vm_give(Ctx *c)
{
    if (!c->vm) return;
    c->vm = NULL;
    __atomic_store_n(&c->home->free, 1, __ATOMIC_RELEASE);
}

/* A new context, on the engine's image and JIT; it has no VM yet. NULL when there is no memory for it. */
static Ctx *new_ctx(void)
{
    Ctx *c = calloc(1, sizeof *c);
    if (!c) return NULL;
    if (!ENG) { free(c); return NULL; }
    cx_list_lock();                         /* the batch's workers make their contexts at the same moment */
    Eng *e = ENG;
    if (USEJIT && !e->built) { e->jit = trine_jit_build(e->img); e->built = e->jit != NULL; }
    cx_list_unlock();
    c->img = e->img; c->jit = e->jit;
    c->entry = trine_image_entry(c->img);
    c->lent = -1; c->gen = GEN; c->load_hid = -1; c->ckpt_hid = -1; c->tx_hid = -1; c->dfr_hid = c->rp_hid = -1;
    return c;
}

/* This thread's context, made on its first call (and again after cdb_free and cdb_init), holding a VM. NULL when
 * there is no memory for the context or for a VM. */
static Ctx *ctx(void)
{
    Ctx *c = ME && ME->gen == GEN ? ME : NULL;
    if (!c) {
        cx_list_lock();
        c = SPARE;
        if (c) SPARE = c->spare;
        cx_list_unlock();
        if (!c) {
            c = new_ctx();
            if (!c) return NULL;
            cx_list_lock(); c->next = cx_CTXS; cx_CTXS = c; cx_list_unlock();
        }
        ME = c;
    }
    return vm_take(c) ? c : NULL;
}

/* The batch's workers (hbatch.c): worker w's context, kept between batches; only one batch runs at a time, under
 * its line's writer lock. */
static Ctx *WK[64];
static void ctx_free(Ctx *c)
{
    cx_tx_clear(c); free(c->undo); free(c->lines); free(c->lens); free(c->blob); free(c->lblk); gb_drop(c);
    free(c->fpath); free(c->ftmp);          /* the last SAVE's or LOAD's names */
    free(c);                                /* its VM is the engine's: cdb_free frees those */
}

int cdb_init(const char *engine_tbin, int jit)
{
    FILE *f = fopen(engine_tbin, "rb");
    if (!f) { fprintf(stderr, "cdb: cannot open %s\n", engine_tbin); return -1; }
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    uint8_t *b = malloc((size_t)n);
    if (!b || fread(b, 1, (size_t)n, f) != (size_t)n) { fclose(f); free(b); return -1; }
    fclose(f);
    int rc = cdb_init_mem(b, (size_t)n, jit);
    free(b);
    return rc;
}

int cdb_init_mem(const unsigned char *image, size_t n, int jit)
{
    uint8_t *b = malloc(n);
    if (!b) return -1;
    memcpy(b, image, n);
    TrineImage *img; char err[256];
    if (trine_image_load(&img, b, n, err, sizeof err)) { fprintf(stderr, "cdb: %s\n", err); free(b); return -1; }
    Eng *e = calloc(1, sizeof *e);
    if (!e) { trine_image_free(img); free(b); return -1; }
    e->img = img; e->older = ENG; ENG = e;
    TBIN = b; NTBIN = n; USEJIT = jit; GEN++;
    cx_START_MS = cx_now_ms();
    return 0;
}

/* 1 while lines mean what 0.9.0 read in them (its 32-bit numbers): a log written before 1.1.0 is replayed so,
 * by one thread, before any client. The build NUMBERS09 always reads so: check/gate.sh holds it against 0.9.0. */
static int OLDNUM;
void cdbi_numbers09(int on) { OLDNUM = on; }

/* Run the engine on c->line (c->nline bytes), the reply going where c->out / c->sink say. The VM's trap. */
static int run(Ctx *c)
{
    cx_unlend(c);
    trine_vm_reset(c->vm);
    int64_t ref;
    if (trine_host_put(c->vm, c->line, c->nline ? (uint32_t)c->nline : 1u, &ref)) { fprintf(stderr, "cdb: line\n"); exit(3); }
    trine_vm_set_reg(c->vm, 1, OLDNUM);                         /* numread.tasm, nm_verb */
    trine_vm_set_reg(c->vm, 40, ref);
    trine_vm_set_reg(c->vm, 41, c->nline);
    trine_vm_set_reg(c->vm, 50, trine_lend_ref(8, PAYLOAD, 1));
    trine_vm_set_reg(c->vm, 48, c->in_tx);                      /* the transaction */
    trine_vm_set_reg(c->vm, 49, c->tx_hid);
    trine_vm_set_reg(c->vm, 63, c->nundo + c->nlines);
    c->nblob = c->mark; c->pendn[0] = c->pendn[1] = 0;          /* rows saved for an UNDO never pushed */
    uint64_t s0 = trine_vm_steps(c->vm);
    c->lrn_arm = -1;
    if (!c->rp_on) c->refused = 0;
    c->busy = 0;
    int t = trine_vm_call(c->vm, c->entry, 0);
    while (t == TRAP_HOST) {
        trine_vm_set_reg(c->vm, 0, cx_request(c, trine_vm_trap_arg(c->vm)));
        t = trine_vm_resume(c->vm, 0);
    }
    c->steps += trine_vm_steps(c->vm) - s0;
    c->wr_hid = c->lent_rw ? c->lent : -1;
    if (c->lrn_arm >= 0) gb_learn_done(c);                      /* A scan line that was timed */
    cx_unlend(c);
    return t;
}

/* The slabs of r that can still be taken, up to `most`; `spare` of them left out. */
uint32_t cx_room(const Region *r, uint32_t most, uint32_t spare)
{
    uint32_t used = rd32(r->base + 8 + SB_USED), n = used < MAXSLABS ? MAXSLABS - used : 0;
    for (uint32_t f = rd32(r->base + 8 + SB_FREED); f && n < most + spare; n++) f = rd32(r->base + (size_t)f * SLAB + 8);
    n = n > spare ? n - spare : 0;
    return n < most ? n : most;
}

/* The engine repacks the string heap of handle h (engine/repack.tasm). 1 if it has fewer slabs then. */
static int rp_run(Ctx *c, int h, int word)
{
    Region *r = cx_H[h];
    uint32_t n = rd32(r->base + 8 + SB_HEAP);
    c->rp_hid = h; c->rp_word = word; c->rp_on = 1;
    if (!cdbi_internal("\0HADR", 5, -1)) {
        fprintf(stderr, "cdb: the texts of handle %d could not be repacked\n", h);
        wr32(r->base + 8 + SB_HEAPDUE, n + HEAP_MIN);
    }
    c->rp_hid = -1; c->rp_on = 0;
    return rd32(r->base + 8 + SB_HEAP) < n;
}

/* After a line that wrote to handle h: its string heap is looked at when it has grown to its bound (which the engine
 * sets), and when fewer than 8 slabs are left to take, though it did not grow, at the 1st, 3rd, 7th, ... such line,
 * then every 4,096th: rows may have been deleted. Not while a transaction holds the handle: an undo entry may keep a
 * text's place. A line that was refused for room is not in the log, so it counts for nothing. */
static void repack(Ctx *c, int h)
{
    Region *r = cx_H[h];
    if (!r || c->refused) return;
    if (cx_tx_holds(h)) return;
    uint32_t n = rd32(r->base + 8 + SB_HEAP), due = rd32(r->base + 8 + SB_HEAPDUE);
    if (n >= HEAP_MIN && n >= due) { rp_run(c, h, 0); return; }
    if (!n || rd32(r->base + 8 + SB_USED) + KEPT + 8 <= MAXSLABS ||
        cx_room(r, 8, KEPT) == 8) { r->quiet = r->wait = 0; return; }
    if (++r->quiet <= r->wait) return;
    r->quiet = 0; r->wait = r->wait < 2047 ? 2 * r->wait + 1 : 4095;
    rp_run(c, h, 2);
}

/* The log's replay (wal.c): the line it ran was answered `handle full`, so it changed nothing. Room is made by a
 * repack, or, asked again (drop), by dropping the handle's text and vector indexes: 1 if there is some to run it
 * again. */
int cdbi_again(int drop)
{
    Ctx *c = ctx();
    int h = c ? c->wr_hid : -1;
    if (h < 0 || !c->refused || !cx_H[h] || cx_tx_holds(h)) return 0;
    if (!drop) return rp_run(c, h, 2);
    uint32_t n = cx_room(cx_H[h], MAXSLABS, 0);
    rp_run(c, h, 4);
    if (cx_room(cx_H[h], MAXSLABS, 0) <= n) return 0;
    fprintf(stderr, "cuttledb: database %d had no room for a logged line: text and vector indexes dropped\n", h);
    return 1;
}

/* After a line, still under its lock: close a file a trap left open, and run the checkpoint the line made due. Then
 * an INSERT's HNSW add held past it: 0.9.0 checkpoints inside its log write, before its graphs add the
 * row, so its snapshot has the row and not the node. */
static void after_line(Ctx *c, int ran)
{
    int h = c->wr_hid;
    if (c->f) { fclose(c->f); c->f = NULL; if (c->ftmp && !c->internal) remove(c->ftmp); }
    if (!ran) { c->ckpt_hid = -1; c->dfr_hid = -1; }           /* due again at the next logged write */
    if (WAL_DEAD) c->ckpt_hid = -1;                             /* No snapshot of what the log lacks */
    if (c->ckpt_hid >= 0) {                                     /* due again at the next logged write when held */
        int k = c->ckpt_hid; c->ckpt_hid = -1;
        if (!cx_tx_holds(k)) wal_checkpoint(k);
    }
    if (c->dfr_hid >= 0) {
        if (!cdbi_internal("\0HAD", 4, -1)) fprintf(stderr, "cdb: an HNSW add after a checkpoint failed\n");
        c->dfr_hid = -1;
    }
    if (ran && h >= 0) repack(c, h);
    if (ran && c->nwrote && !c->in_tx && c->lock == 2)          /* the line ended a transaction: COMMIT or ROLLBACK */
        for (int i = 0; i < NHANDLES && c->nwrote; i++) if (c->wrote[i]) { c->wrote[i] = 0; c->nwrote--; repack(c, i); }
}

/* Worker w's run of the internal line "\0HSR": the batch's searches it takes, or a group-by's parts
 * (the engine asks HWORK, then GWORK). */
int cdbi_worker(uint32_t w)
{
    if (w >= 64) return 0;
    if (!WK[w]) { WK[w] = new_ctx(); if (!WK[w]) return 0; WK[w]->worker = 1; }
    Ctx *c = WK[w];
    if (!vm_take(c)) return 0;
    char out[64];
    memcpy(c->line, "\0HSR", 5); c->nline = 4;
    c->out = out; c->outn = 0; c->limit = (int)sizeof out; c->sink = NULL;
    int t = run(c);
    int ok = t == TRAP_NONE && cx_keep(c, (int)trine_vm_reg(c->vm, 0)) && c->outn >= 3 && !memcmp(out, "+OK", 3);
    vm_give(c);
    return ok;
}

/* The host's own SAVE or LOAD (a checkpoint, a recovery), on this thread's context; under the caller's lock when it
 * holds one (a checkpoint after a write), else under the one the run takes. */
int cdbi_internal(const char *line, int n, int load_hid)
{
    Ctx *c = ctx();
    if (!c || n < 0 || n > STREAM_CAP) return 0;
    char out[64];
    int held = c->lock;
    memcpy(c->line, line, (size_t)n); c->line[n] = 0; c->nline = n;
    c->out = out; c->outn = 0; c->limit = (int)sizeof out; c->sink = NULL;
    c->internal = 1; c->load_hid = load_hid;
    int t = run(c);
    int ok = t == TRAP_NONE && cx_keep(c, (int)trine_vm_reg(c->vm, 0)) && c->outn >= 3 && !memcmp(out, "+OK", 3);
    if (c->f) { fclose(c->f); c->f = NULL; }
    c->internal = 0; c->load_hid = -1; c->ckpt_hid = -1;
    if (!held) unlock_all(c);
    return ok;
}

int cdbi_open_at(int hid)
{
    if (hid < 0 || hid >= NHANDLES) return -1;
    wr_lock();
    if (!cx_H[hid]) cx_new_handle(hid);
    int ok = cx_H[hid] != NULL;
    wr_unlock();
    return ok ? 0 : -1;
}

int cdb_exec_line(const char *line, char *out, int cap)
{
    if (!TBIN || !line || !out || cap <= 0) return -1;
    Ctx *c = ctx();
    if (!c) { int w = snprintf(out, (size_t)cap, NOMEM_ERR); return w < cap ? w : cap; }
    /* The usual line has no carriage return and is copied once. Else they are left out, and the cut
     * at LINE_CAP is of what is kept: a line cut before they were dropped could reach the engine short enough
     * to pass for whole. */
    int k = 0, h = 0;                                            /* The first LINE_HEAD bytes here, in */
    for (; h < LINE_HEAD && line[h]; h++)                        /* one pass: a short line calls no C library    */
        if (line[h] != '\r') c->line[k++] = line[h];
    if (h == LINE_HEAD) {
        const char *rest = line + h;
        size_t raw = strlen(rest);
        if (raw <= (size_t)(LINE_CAP - k) && !memchr(rest, '\r', raw)) {
            memcpy(c->line + k, rest, raw); k += (int)raw;
        }
        else for (size_t i = 0; i < raw && k < LINE_CAP; i++) if (rest[i] != '\r') c->line[k++] = rest[i];
    }
    c->nline = k;
    c->line[c->nline] = 0;
    /* A request line ending in " HTTP/1.x" is the server's: not answered here. */
    if (c->nline >= 9 && (!memcmp(c->line + c->nline - 9, " HTTP/1.1", 9) || !memcmp(c->line + c->nline - 9, " HTTP/1.0", 9)))
        return 0;
    if (WAL_DEAD) { int w = snprintf(out, (size_t)cap, WAL_ERR); return w < cap ? w : cap; }
    c->out = out; c->outn = 0; c->limit = cap < REPLY_CAP ? cap : REPLY_CAP; c->sink = NULL;
    int t = run(c);
    int ok = t == TRAP_NONE && cx_keep(c, (int)trine_vm_reg(c->vm, 0));
    int outn = c->outn;
    after_line(c, t == TRAP_NONE);
    unlock_all(c);
    if (WAL_DEAD) { int w = snprintf(out, (size_t)cap, WAL_ERR); return w < cap ? w : cap; }
    if (t != TRAP_NONE) {
        int w = snprintf(out, (size_t)cap, "-ERR engine trap %s at pc %u\r\n", trine_trap_name(t), trine_vm_pc(c->vm));
        return w < cap ? w : cap;
    }
    if (c->busy) { int w = snprintf(out, (size_t)cap, "%s", busy_err(c)); return w < cap ? w : cap; }
    if (!ok) { int w = snprintf(out, (size_t)cap, "-ERR engine reply\r\n"); return w < cap ? w : cap; }
    return outn;
}

int cdb_exec_stream(const char *line, int n, cdb_sink sink, void *sctx)
{
    static _Thread_local char piece[REPLY_CAP];
    if (!TBIN || !line || n < 0 || !sink) return -1;
    Ctx *c = ctx();
    if (!c) { sink(sctx, NOMEM_ERR, (int)sizeof NOMEM_ERR - 1); return -1; }
    if (n > STREAM_CAP) n = STREAM_CAP;
    memcpy(c->line, line, (size_t)n);
    c->nline = n; c->line[n] = 0;
    if (WAL_DEAD) { sink(sctx, WAL_ERR, (int)sizeof WAL_ERR - 1); return -1; }
    c->out = piece; c->outn = 0; c->limit = REPLY_CAP; c->sink = sink; c->sinkctx = sctx;
    int t = run(c);
    int ok = t == TRAP_NONE && (WAL_DEAD || c->busy || cx_keep(c, (int)trine_vm_reg(c->vm, 0)));
    c->sink = NULL;
    after_line(c, t == TRAP_NONE);
    unlock_all(c);
    if (WAL_DEAD) { sink(sctx, WAL_ERR, (int)sizeof WAL_ERR - 1); return -1; }
    if (t == TRAP_NONE && c->busy) { const char *e = busy_err(c); sink(sctx, e, (int)strlen(e)); return 0; }
    if (t != TRAP_NONE || !ok) {
        int w = t != TRAP_NONE ? snprintf(piece, sizeof piece, "-ERR engine trap %s at pc %u\r\n", trine_trap_name(t),
                                          trine_vm_pc(c->vm))
                               : snprintf(piece, sizeof piece, "-ERR engine reply\r\n");
        sink(sctx, piece, w);
        return -1;
    }
    return 0;
}

void cdb_set_event_hook(cdb_event_fn fn) { cx_EVENT_HOOK = fn; }
void cdb_set_conn_counter(int (*fn)(void)) { cx_CONN_COUNTER = fn; }
void cdb_clock_start(void) { cx_START_MS = cx_now_ms(); }

void cdb_counts(int *handles, int *tables)
{
    int h = 0, t = 0;
    rd_lock();
    for (int i = 0; i < NHANDLES; i++) if (cx_H[i]) { h++; t += (int)rd32(cx_H[i]->base + 8 + 8); }
    rd_unlock();
    *handles = h; *tables = t;
}

void cdb_free(void)
{
    gb_learn_report();
    for (int i = 0; i < NHANDLES; i++) if (cx_H[i]) { cx_release(cx_H[i]->base); free(cx_H[i]); cx_H[i] = NULL; }
    cx_list_lock();
    while (cx_CTXS) {
        Ctx *c = cx_CTXS; cx_CTXS = c->next;
        ctx_free(c);
    }
    cx_list_unlock();
    for (int w = 0; w < 64; w++) if (WK[w]) { ctx_free(WK[w]); WK[w] = NULL; }
    hb_free();
    while (ENG) {
        Eng *e = ENG; ENG = e->older;
        while (e->nslot) { VmSlot *v = e->slots[--e->nslot]; trine_vm_free(v->vm); free(v); }
        free(e->slots); trine_jit_free(e->jit); trine_image_free(e->img); free(e);
    }
    SPARE = NULL; ME = NULL; free(TBIN); TBIN = NULL; NTBIN = 0; cx_COMMITTED = 0;
}

/* Difference 21: a context whose thread ends inside a transaction has it rolled back, as by ROLLBACK, its
 * compensating events included. */
static void tx_abandon(Ctx *c)
{
    char out[64];
    memcpy(c->line, "ROLLBACK", 9); c->nline = 8;
    c->out = out; c->outn = 0; c->limit = (int)sizeof out; c->sink = NULL;
    run(c);
    unlock_all(c);
    if (c->in_tx) { cx_need(c, 2); cx_tx_clear(c); unlock_all(c); }    /* a trap: dropped all the same */
}

void cdb_thread_done(void)
{
    Ctx *c = ME;
    if (c && c->gen == GEN && c->in_tx) tx_abandon(c);
    ME = NULL;
    if (!c || c->gen != GEN) return;
    vm_give(c);
    cx_list_lock(); c->spare = SPARE; SPARE = c; cx_list_unlock();
}

/* This thread is about to wait (the server calls it before it reads its socket): its VM goes back for
 * another thread's line. Inside a transaction it is kept. */
void cdb_thread_idle(void)
{
    Ctx *c = ME;
    if (c && c->gen == GEN && !c->in_tx) vm_give(c);
}

unsigned long long cdb_steps(void)
{
    unsigned long long s = 0;
    cx_list_lock(); for (Ctx *c = cx_CTXS; c; c = c->next) s += c->steps; cx_list_unlock();
    for (int w = 0; w < 64; w++) if (WK[w]) s += WK[w]->steps;
    return s;
}
unsigned long long cdb_requests(void)
{
    unsigned long long s = 0;
    cx_list_lock(); for (Ctx *c = cx_CTXS; c; c = c->next) s += c->reqs; cx_list_unlock();
    return s;
}
unsigned long long cdb_committed(void) { return cx_COMMITTED; }
unsigned long long cdb_committed_peak(void) { return PEAK; }
