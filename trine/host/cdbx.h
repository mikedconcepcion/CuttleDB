/* CuttleDB on Trine: what host/cdb.c and host/req.c share. Not part of the API; cdbi.h is what they
 * give the other host files. The names that cross between the two files carry cx_. */
#ifndef CDBX_H
#define CDBX_H
#include "cdb.h"
#include "trine.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define SLAB        65536u
#define PAYLOAD     (SLAB - 8u)
#ifndef CDB_TEST_SLABS                      /* a small region, to fill one in a test */
#define CDB_TEST_SLABS 32767u
#endif
#define MAXSLABS    CDB_TEST_SLABS          /* 32,767 x 64 KiB = TRINE_LEND_MAX */
#define STEP        16u                     /* slabs committed at a time after OPEN's one */
#define NHANDLES    256
#define LINE_CAP    65534                   /* cuttledb_exec_line keeps at most this many bytes */
#define LINE_HEAD   96                      /* and copies this many itself before it calls the C library */
#define STREAM_CAP  65534                   /* and the server's: 0.9's TCP reader keeps 65,535, but Trine's largest
                                               object is 65,534 bytes */
#define REPLY_CAP   65536                   /* 0.9's TCPH_SEND_CAP and, in-process, its TCPH_OUT_CAP */
#define SB_USED      0                      /* u32 slabs the engine has taken, slab 0 included */
#define SB_COMMITTED 4                      /* u32 slabs committed (written here) */
#define SB_FREED     20                     /* u32 the slab freed last; a freed slab's first word is the one before */
#define SB_HEAP      24                     /* u32 slabs the string heap took */
#define SB_HEAPDUE   28                     /* u32 the count from which it is looked at (under HEAP_MIN: HEAP_MIN) */
#define HEAP_MIN     256u                   /* 16 MB */
#define KEPT         2u                     /* slabs only a repack may take, so that it can always begin */

/* quiet, wait: lines that wrote since the heap was last looked at because few slabs are left; how many to let pass */
typedef struct { uint8_t *base; uint32_t committed; uint32_t quiet, wait; } Region;
#define TX_MAX 4096                         /* 0.9's TX_MAX_OPS: undo entries plus buffered lines */
typedef struct {                            /* 0.9's UndoEntry */
    int op, hid, tid, row, col; uint64_t old;
    size_t boff[2], blen[2];                /* a DEL's saved row and moved row, in the context's blob buffer */
} Undo;
typedef struct Ctx {
    TrineImage *img; TrineJit *jit; TrineVM *vm; uint32_t entry; unsigned gen;
    struct VmSlot *home;                    /* (vms.h) the VM this context ran on last; vm is set while held */
    int late;                               /* Made while the engine was being compiled: it interprets */
    int lent, lent_rw, lock;                /* the handle lent now (-1 none); lock 0 none, 1 shared, 2 alone */
    char line[STREAM_CAP + 1]; int nline;
    char *out; int outn, limit;             /* the reply so far, and where it stops */
    cdb_sink sink; void *sinkctx;           /* or, for the server's call, where each piece goes */
    struct Ctx *spare;
    FILE *f; char *fpath, *ftmp;            /* SAVE and LOAD's file: the path, the temp file SAVE writes */
    struct SnapOut *fout; long long fleft;  /* The file's bytes on their way out; how many are left to read */
    int fmode, ferr, internal, load_hid;    /* 0 write, 1 read; a write failed; a host run; INTERNAL's handle */
    int ckpt_hid; unsigned fseq;            /* the handle to checkpoint after this line (-1 none); temp names */
    int dfr_hid, dfr_tid, dfr_row;          /* INSERT's HNSW add, held past that checkpoint (-1 none) */
    int busy, nheld;                        /* 1 this line was refused (2: a damaged file);
                                               handles its transaction holds */
    int wr_hid, rp_hid;                     /* The handle this line held to write (-1 none); one to repack */
    int rp_word, rp_on, refused;            /* what rp_in is asked; a repack runs; ENSURE said no to this line */
    int in_tx, tx_hid;                      /* the transaction */
    int worker;                             /* a batch's worker: no lock, the store read-only */
    void *gb;                               /* GROUPBY's parts, counted by the workers (gbatch.c) */
    int lrn_arm, lrn_size, lrn_skip, lrn_last;  /* This line's arm (-1: not timed), its class, not */
    double lrn_t0;                          /* counted (a run's first lines), a run's last; when it asked */
    Undo *undo; int nundo, capundo;
    char **lines; int *lens; int nlines, caplines;
    struct LBlk *lblk;                      /* The blocks the lines are kept in, the newest first */
    uint8_t *blob; size_t nblob, capblob, mark;   /* saved rows; bytes past mark are BLOB's for the next UNDO */
    size_t pend[2], pendn[2];
    Undo pop; size_t cur[2];                /* POP's entry, and REST's place in its rows */
    uint16_t touch[NHANDLES];               /* undo entries per handle */
    uint8_t wrote[NHANDLES]; int nwrote;    /* The handles a transaction wrote to, looked at once it ends */
    unsigned long long steps, reqs;
    struct Ctx *next;
} Ctx;

extern Region *cx_H[NHANDLES];                      /* the handles' regions (NULL: free) */
extern Ctx *cx_CTXS;                                /* every thread's context */
extern unsigned long long cx_COMMITTED, cx_START_MS;
extern cdb_event_fn cx_EVENT_HOOK;
extern int (*cx_CONN_COUNTER)(void);

static inline uint32_t rd32(const uint8_t *p) { uint32_t v; memcpy(&v, p, 4); return v; }

/* cdb.c */
void cx_need(Ctx *c, int mode);                     /* the lock a request needs: 1 shared, 2 alone */
void cx_list_lock(void);                            /* the contexts' list */
void cx_list_unlock(void);
int  cx_busy(Ctx *c, int hid, int rw);              /* 1: another's transaction holds the handle and did not end */
void cx_tx_ended(void);                             /* a transaction let go of its handles: those that wait look */
extern Ctx *cx_HOLD[NHANDLES];                      /* the context whose transaction has changed the handle */
unsigned long long cx_now_ms(void);                 /* 0.9's now_ms() */
int  cx_grow(Region *r, uint32_t to);               /* commit slabs up to `to`; -1 when it cannot */
void cx_release(uint8_t *base);
void cx_lend(Ctx *c, int hid, int rw);
void cx_unlend(Ctx *c);
void cx_new_handle(int hid);
/* req.c */
int64_t cx_request(Ctx *c, int64_t k);              /* the engine's host request k (4096 + n): r0's value */
int  cx_keep(Ctx *c, int n);                        /* the reply's first n bytes kept; 0: no reply objects */
void cx_tx_clear(Ctx *c);
void cx_f_drop(Ctx *c);                             /* SAVE's or LOAD's file closed, what it wrote dropped */
int  cx_tx_holds(int h);
uint32_t cx_room(const Region *r, uint32_t most, uint32_t spare);
#endif
