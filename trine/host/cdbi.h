/* CuttleDB on Trine: what host/cdb.c and host/wal.c give each other. Not part of the API. */
#ifndef CDBI_H
#define CDBI_H
#include <stdint.h>
#include <stdio.h>
#include "trine.h"

/* cdb.c */
int  cdbi_open_at(int hid);                         /* an empty handle at hid (recovery); 0 when it is there */
int  cdbi_internal(const char *line, int n, int load_hid);
int  cdbi_again(int drop);                             /* Refused for room, and there is some now */
                                                    /* run SAVE or LOAD for the host (a checkpoint, a recovery); a
                                                       LOAD goes into load_hid (-1: none); 1 when it replied +OK */
void cdbi_store_lock(int on);                       /* the store's shared lock taken (1) or given back (0) */
void cdbi_numbers09(int on);                        /* Lines read, and numbers printed, as 0.9.0 does */
void cdbi_wal_dead(int hid);                        /* A log write failed; every line now -ERR wal */
int  cdbi_worker(uint32_t w);                       /* worker w runs "\0HSR" (a group-by's workers too);
                                                       1 when it replied +OK */
/* req.c */
void cdbi_files_off(int on);                        /* While on, a line's FOPEN is refused */
void cdbi_set_data_dir(const char *dir);            /* A client's SAVE and LOAD paths are kept inside dir
                                                       (NULL, the library's default: opened as given) */
/* hbatch.c */
int64_t hb_request(TrineVM *vm, int k, int worker, int lent, int in_tx);   /* requests 4126-4133 */
int  hb_turn(TrinePool **pool);                     /* the workers' turn (hbatch.c): the threads, 0 when not taken */
void hb_turn_end(void);
int  hb_pool_made(void);                            /* The workers are started */
void gb_learn_report(void);
int  hb_threads(void);                              /* the threads a turn would give */
struct Ctx;
int64_t gb_request(struct Ctx *c, int k);           /* requests 4135-4140 (gbatch.c) */
void gb_drop(struct Ctx *c);
void gb_learn_done(struct Ctx *c);                  /* A timed scan line's end (gbatch.c) */
void hb_free(void);
/* wal.c */
int  wal_on(void);
int  wal_recovering(void);
int  wal_append(int hid, const char *line, int n);  /* 1 when the handle's checkpoint is due; -1 not written */
int  wal_commit(int hid, const char *const *lines, const int *lens, int n);   /* COMMIT's frames; -1 */
void wal_drop(int hid);                             /* CLOSE: the handle's files go */
int  wal_checkpoint(int hid);
int  wal_fsync(FILE *f);
int  wal_fsync_save(FILE *f);                       /* a SAVE's: as cdb_snapshot_sync says */
int  wal_replace(const char *from, const char *to); /* rename over, atomically; 1 done */
#endif
