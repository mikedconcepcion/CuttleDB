/* CuttleDB on Trine: the in-process call.
 *
 * cdb_exec_line is 0.9.0's cuttledb_exec_line: one command line in (a C string, no newline), its reply out, at most
 * `cap` bytes; returns the reply's length, or -1 before cdb_init. The verbs run in the Trine program the engine
 * image holds (the files in engine/); this layer moves bytes, holds each handle's memory, and answers the program's `host`
 * requests. Any number of threads may call at once: reads run side by side, writes one at a time while
 * no read runs. cdb_init and cdb_free are not to be called while any thread is in a call. */
#ifndef CDB_H
#define CDB_H
#include <stddef.h>

int  cdb_init(const char *engine_tbin, int jit);   /* 0 ok; -1 and a message on stderr */
int  cdb_exec_line(const char *line, char *out, int cap);
void cdb_free(void);
int  cdb_init_mem(const unsigned char *image, size_t n, int jit);   /* the engine image from memory (the server's) */
int  cdb_init_builtin(int jit);   /* The image inside libcuttledb.a; only that library has it */

/* 1, said before cdb_init: the engine is compiled on a thread of its own (about 25 ms), and lines run meanwhile,
 * interpreted, some ten times slower; each thread goes over to the compiled engine at its next line. For a program that
 * asks a little and ends. A long line begun meanwhile stays interpreted to its end; a LOAD of more than 16 MB waits for
 * the engine first. 0, the default: the first line waits for the compiler. */
void cdb_compile_late(int on);
int  cdb_compiled(void);          /* 1: this thread's last line ran compiled */

/* The server's call: the line is n bytes as the connection read them (CRs already dropped from a TCP
 * line, none from a WebSocket frame; the engine gets at most its first 65,534 bytes, Trine's largest
 * object), and the reply goes to `sink` in pieces, at each of the
 * engine's FLUSHes and at the end, with no cap (0.9.0's tcph_queue takes each piece). Returns 0, or -1 after a
 * trap (its -ERR line sent to the sink). */
typedef void (*cdb_sink)(void *ctx, const char *bytes, int n);
int  cdb_exec_stream(const char *line, int n, cdb_sink sink, void *ctx);
/* Called inside a call, under the store's lock, for each event a changing verb logs: the handle, the table, the
 * row, the op (1 insert, 2 delete, 3 update). The server's SUB pushes. */
typedef void (*cdb_event_fn)(int hid, int tid, long long row, int op);
void cdb_set_event_hook(cdb_event_fn fn);
/* CLOCK 2 (STATS's subs_global): the server's live connections; 1 in-process when no counter is set. */
void cdb_set_conn_counter(int (*fn)(void));
/* INDEX ... HNSW's batch searches: on n threads (1: the line's own); unset, CDB_THREADS or the cores. */
void cdb_set_threads(int n);
/* CLOCK 1 (INFO's uptime_ms) counts from here: cdb_init, or the server's first connection (as 0.9.0 counts). */
void cdb_clock_start(void);
/* 0: a SAVE does not wait for the disk to confirm (about 100 ms on a hard disk), for a database that can be made
 * again; its checksum still finds a file that a power cut left short. 1, the default: it waits. With a log
 * (cdb_wal_config) every save waits, whatever is said here. */
void cdb_snapshot_sync(int on);
/* /metrics: the open handles and their tables, read under the store's lock. */
void cdb_counts(int *handles, int *tables);
/* A thread that will make no more calls hands its context (its VM) to the next thread that does. */
void cdb_thread_done(void);
void cdb_thread_idle(void);    /* This thread is about to wait: its VM serves another thread's line */

/* For the rig: steps retired, and host requests answered, since cdb_init. */
unsigned long long cdb_steps(void);
unsigned long long cdb_requests(void);
/* For G6: bytes committed for handles' regions now, and at most so far. */
unsigned long long cdb_committed(void);
unsigned long long cdb_committed_peak(void);

/* The write-ahead log. cdb_wal_config before any call: the directory (NULL or "" for none),
 * --wal-sync's mode (2 always, 1 interval, 0 none; -1 keeps interval) and interval, --wal-checkpoint-mb (<= 0 keeps
 * 16). cdb_wal_recover: the handles in the directory back from their snapshots and logs; how many, or -1 when a file
 * is there and cannot be read (said on stderr; it is left as it is, and every line is answered -ERR wal
 * until the process ends). */
void cdb_wal_config(const char *dir, int sync_mode, int interval_ms, int checkpoint_mb);
int  cdb_wal_recover(void);
/* 1 once a write has not reached its log; every line then replies -ERR wal. */
int  cdb_wal_dead(void);
#endif
