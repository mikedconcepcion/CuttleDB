/* The write-ahead log, checkpoints and recovery, in 0.9.0's files
 *: <dir>/<hid>.cuttledb-wal ("OWAL", version 1, the handle; frames [seq][len][line][crc32])
 * and <dir>/<hid>.cuttledb-snap (SAVE's format, written by the engine). Not 0.9.0's, each a listed difference:
 * recovery cuts a log after its last good frame (18); a checkpoint syncs its snapshot, empties the log, then
 * renames the snapshot into place, and recovery finishes one a crash interrupted (19); CLOSE removes the files
 * (23); a new log drops a stale snapshot of its slot (23); replay is not a connection (24). Appends, checkpoints and
 * drops run under the store's writer lock (host/cdb.c); recovery runs before the server listens. */
#include "cdb.h"
#include "cdbi.h"
#include "snap.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#ifdef _WIN32
#include <windows.h>
#include <io.h>
#define FSYNC(f) _commit(_fileno(f))
#define TELL(f) _ftelli64(f)
#else
#include <unistd.h>
#include <dirent.h>
#include <sys/time.h>
#include <pthread.h>
#include <fcntl.h>
#include <time.h>
#define FSYNC(f) fsync(fileno(f))
#define TELL(f) ((long long)ftello(f))
#endif

#define WAL_MAGIC   0x4C41574Fu                     /* "OWAL" */
#define WAL_VERSION 1u
#define NH          256

/* dirty: lines wait for a sync that has not begun, the oldest since `since`; syncing: the timer syncs the lines before
 * them, on a handle of its own (sh), the oldest since `in`. */
typedef struct {
    FILE *fp; uint32_t next_seq; uint64_t bytes; unsigned long long last_sync; int dirty; int num;
    int syncing, failed; unsigned long long since, in; intptr_t sh;
} Wal;
static Wal W[NH];
static char DIR_[512];
static int SYNC_MODE = 1, IVAL = 20, CKPT_MB = 16, RECOVERING;   /* 0.9's defaults: interval=20, 16 MiB */
#define WFAIL (-1)                                      /* A failed write is the caller's */

static void path_of(char *out, size_t cap, int hid, const char *ext);
static unsigned long long ms_now(void)
{
#ifdef _WIN32
    static LARGE_INTEGER f; LARGE_INTEGER t;
    if (!f.QuadPart) QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&t);
    return (unsigned long long)(t.QuadPart * 1000 / f.QuadPart);
#else
    struct timeval tv; gettimeofday(&tv, NULL);
    return (unsigned long long)tv.tv_sec * 1000ull + (unsigned long long)tv.tv_usec / 1000ull;
#endif
}

/* 0.9's crc32_update: the chain over seq, len and the line is one CRC-32 over their bytes. */
static uint32_t CRC[256];
static uint32_t crc_update(uint32_t crc, const void *data, size_t n)
{
    if (!CRC[1]) for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int j = 0; j < 8; j++) c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        CRC[i] = c;
    }
    const uint8_t *p = data;
    crc ^= 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++) crc = CRC[(crc ^ p[i]) & 0xFF] ^ (crc >> 8);
    return crc ^ 0xFFFFFFFFu;
}
static uint32_t frame_crc(uint32_t seq, uint32_t len, const char *line)
{
    return crc_update(crc_update(crc_update(0, &seq, 4), &len, 4), line, len);
}

#define crash_at(step) ((void)0)

#define hook_fail() 0
#define HOOK(what, hid, synced) ((void)(hid))

/* For the checks: with the hooks, CDB_SYNCSLOW=MS makes every sync take so much longer, and the CDB_SYNCFAIL-th
 * fails. */
#define hook_sync() 0
#define GET(x) __atomic_load_n(&(x), __ATOMIC_ACQUIRE)      /* read by a writer while the timer syncs */
#define PUT(x, v) __atomic_store_n(&(x), (v), __ATOMIC_RELEASE)

static int sync_now(Wal *w, int hid)                    /* 0, or -1 when the sync failed */
{
    int r = FSYNC(w->fp) || hook_sync() ? -1 : 0;
    PUT(w->last_sync, ms_now()); w->dirty = 0;
    PUT(w->in, ms_now());                               /* what the timer is syncing is on the disk too */
    HOOK("sync", hid, 1);
    return r;
}

/* The timer's own handle on a log: Windows lets one request at a time through a handle, and a write would wait for
 * the flush there. */
static int sh_open(Wal *w, int hid)
{
    if (w->sh) return 1;
    char p[600]; path_of(p, sizeof p, hid, "wal");
#ifdef _WIN32
    HANDLE h = CreateFileA(p, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
                           OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) return 0;
    w->sh = (intptr_t)h;
#else
    int f = open(p, O_WRONLY | O_CLOEXEC);
    if (f < 0) return 0;
    w->sh = f + 1;
#endif
    return 1;
}
static int sh_sync(intptr_t h)
{
#ifdef _WIN32
    return FlushFileBuffers((HANDLE)h) ? 0 : -1;
#else
    return fsync((int)h - 1);
#endif
}
static void sh_close(Wal *w)
{
#ifdef _WIN32
    if (w->sh) CloseHandle((HANDLE)w->sh);
#else
    if (w->sh) close((int)w->sh - 1);
#endif
    w->sh = 0;
}

/* Differences 42 and 69: under --wal-sync interval=N this thread syncs a log N ms after
 * its last sync (0.9 left it to the next write). Under the store's shared lock, so that no write, checkpoint or CLOSE is
 * under way, it chooses the log that has waited longest and marks it (syncing); it syncs with no lock held, and nobody
 * waits for the disk but who closes that log (settle). A writer arms it (ARMED) under the store's lock, and it disarms
 * under the same. */
static volatile int ARMED, TIMER;
#ifdef _WIN32
static SRWLOCK TL = SRWLOCK_INIT;
static CONDITION_VARIABLE TCV = CONDITION_VARIABLE_INIT, DONE = CONDITION_VARIABLE_INIT;
static void t_lock(void) { AcquireSRWLockExclusive(&TL); }
static void t_unlock(void) { ReleaseSRWLockExclusive(&TL); }
static void t_wait(unsigned ms) { SleepConditionVariableSRW(&TCV, &TL, ms ? ms : INFINITE, 0); }
static void t_wake(void) { WakeConditionVariable(&TCV); }
static void d_wait(void) { SleepConditionVariableSRW(&DONE, &TL, INFINITE, 0); }
static void d_wake(void) { WakeAllConditionVariable(&DONE); }
#else
static pthread_mutex_t TL = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t TCV = PTHREAD_COND_INITIALIZER, DONE = PTHREAD_COND_INITIALIZER;
static void t_lock(void) { pthread_mutex_lock(&TL); }
static void t_unlock(void) { pthread_mutex_unlock(&TL); }
static void t_wait(unsigned ms)
{
    if (!ms) { pthread_cond_wait(&TCV, &TL); return; }
    struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
    ts.tv_sec += ms / 1000; ts.tv_nsec += (long)(ms % 1000) * 1000000L;
    if (ts.tv_nsec >= 1000000000L) { ts.tv_sec++; ts.tv_nsec -= 1000000000L; }
    pthread_cond_timedwait(&TCV, &TL, &ts);
}
static void t_wake(void) { pthread_cond_signal(&TCV); }
static void d_wait(void) { pthread_cond_wait(&DONE, &TL); }
static void d_wake(void) { pthread_cond_broadcast(&DONE); }
#endif

static void settle(Wal *w)      /* under the store's writer lock, before the log is closed: no sync of it goes on */
{
    t_lock();
    while (w->syncing) d_wait();
    t_unlock();
    sh_close(w);
}

static void sync_loop(void)
{
    for (;;) {
        t_lock();
        while (!ARMED) t_wait(0);
        t_unlock();
        cdbi_store_lock(1);
        unsigned long long now = ms_now(), next = 0;
        int one = -1;
        for (int h = 0; h < NH; h++) {
            Wal *w = &W[h];
            if (!w->dirty || !w->fp) continue;
            unsigned long long due = w->last_sync + (unsigned long long)IVAL;
            if (!next || due < next) { next = due; one = h; }
        }
        Wal *w = one >= 0 && now >= next ? &W[one] : NULL;
        if (w) {
            w->dirty = 0;
            if (fflush(w->fp) || !sh_open(w, one)) { cdbi_wal_dead(one); w = NULL; next = 0; }
        }
        t_lock();
        if (w) { PUT(w->in, w->since); PUT(w->syncing, 1); HOOK("begin", one, 0); }
        if (one < 0) ARMED = 0;
        t_unlock();
        cdbi_store_lock(0);
        if (w) {
            int bad = hook_sync();
            if (sh_sync(w->sh)) bad = -1;
            t_lock();
            PUT(w->last_sync, ms_now()); PUT(w->syncing, 0);
            HOOK("sync", one, 1);
            w->failed = bad;                            /* the log may be closed, and this cleared, by the lock below */
            d_wake();
            t_unlock();
            if (bad) cdbi_store_lock(1);
            if (bad && w->failed) { cdbi_wal_dead(one); w->failed = 0; }
            if (bad) cdbi_store_lock(0);
        }
        if (!w && next) {
            t_lock();
            now = ms_now();
            if (next > now) t_wait((unsigned)(next - now));
            t_unlock();
        }
    }
}
#ifdef _WIN32
static DWORD WINAPI t_main(LPVOID a) { (void)a; sync_loop(); return 0; }
static void t_start(void) { HANDLE h = CreateThread(NULL, 0, t_main, NULL, 0, NULL); if (h) CloseHandle(h); }
#else
static void *t_main(void *a) { (void)a; sync_loop(); return NULL; }
static void t_start(void) { pthread_t t; if (!pthread_create(&t, NULL, t_main, NULL)) pthread_detach(t); }
#endif
#define LATE 1000               /* ms: how far past N a line may wait for the disk before its log's next write syncs */
static int due_now(Wal *w)      /* whether this write is to sync its log itself, under --wal-sync interval=N */
{
    unsigned long long now = ms_now(), n = (unsigned long long)IVAL;
    if (TIMER) {
        unsigned long long old = GET(w->syncing) ? GET(w->in) : w->dirty ? w->since : now;
        return now > old && now - old > n + LATE;
    }
    return now - GET(w->last_sync) >= n;
}
static void arm(Wal *w)                                 /* under the store's lock, by a write */
{
    if (!w->dirty) { w->since = ms_now(); w->dirty = 1; }
    if (ARMED || !TIMER) return;
    t_lock(); ARMED = 1; t_wake(); t_unlock();
}

void cdb_wal_config(const char *dir, int sync_mode, int interval_ms, int checkpoint_mb)
{
    if (!dir || !*dir) DIR_[0] = 0;
    else { strncpy(DIR_, dir, sizeof DIR_ - 1); DIR_[sizeof DIR_ - 1] = 0; }
    if (sync_mode >= 0) SYNC_MODE = sync_mode;
    if (interval_ms > 0) IVAL = interval_ms;
    if (checkpoint_mb > 0) CKPT_MB = checkpoint_mb;
    if (DIR_[0] && SYNC_MODE == 1 && !TIMER) { TIMER = 1; t_start(); }
}
int wal_on(void) { return DIR_[0] != 0; }
int wal_recovering(void) { return RECOVERING; }

static void path_of(char *out, size_t cap, int hid, const char *ext)
{
    snprintf(out, cap, "%s/%d.cuttledb-%s", DIR_, hid, ext);
}

int wal_fsync(FILE *f) { return fflush(f) || FSYNC(f) ? -1 : 0; }

static int SAVE_SYNC = 1;
void cdb_snapshot_sync(int on) { SAVE_SYNC = on; }
static int save_syncs(void) { return SAVE_SYNC || wal_on(); }
int wal_fsync_save(FILE *f) { return save_syncs() ? wal_fsync(f) : fflush(f) ? -1 : 0; }

int wal_replace(const char *from, const char *to)
{
#ifdef _WIN32
    for (int i = 0; i < 20; i++) {                      /* a scanner can hold the target for a moment */
        if (MoveFileExA(from, to, MOVEFILE_REPLACE_EXISTING | (save_syncs() ? MOVEFILE_WRITE_THROUGH : 0))) return 1;
        Sleep(5);
    }
    return 0;
#else
    return rename(from, to) == 0;
#endif
}

static long long file_size(const char *p)
{
    FILE *f = fopen(p, "rb");
    if (!f) return -1;
#ifdef _WIN32
    _fseeki64(f, 0, SEEK_END); long long n = _ftelli64(f);
#else
    fseeko(f, 0, SEEK_END); long long n = (long long)ftello(f);
#endif
    fclose(f);
    return n;
}

static int cut_to(const char *p, long long n)
{
#ifdef _WIN32
    FILE *f = fopen(p, "r+b");
    if (!f) return -1;
    int r = _chsize_s(_fileno(f), n);
    if (!r) r = wal_fsync(f);
    fclose(f);
    return r;
#else
    return truncate(p, (off_t)n);
#endif
}

static FILE *fresh_log(int hid)                         /* the header alone, synced */
{
    char p[600]; path_of(p, sizeof p, hid, "wal");
    FILE *f = fopen(p, "w+b");
    uint32_t h[3] = { WAL_MAGIC, WAL_VERSION, (uint32_t)hid };
    if (f && (fwrite(h, 4, 3, f) != 3 || wal_fsync(f))) { fclose(f); return NULL; }
    return f;
}

#define WAL_BUF (1 << 16)   /* a COMMIT's frames up to this size reach the system in one write */
/* 0.9's cuttledb_wal_open: an existing log must have the header and this handle; a new one gets the header. A new
 * log also removes a snapshot left in its slot, which no recovery would read without a log. */
static int wal_open(int hid)
{
    Wal *w = &W[hid];
    char p[600]; path_of(p, sizeof p, hid, "wal");
    w->next_seq = 1; w->last_sync = ms_now(); w->num = 0;
    FILE *f = fopen(p, "r+b");
    if (f) {
        uint32_t h[3];
        setvbuf(f, NULL, _IOFBF, WAL_BUF);
        if (fread(h, 4, 3, f) != 3 || h[0] != WAL_MAGIC || h[1] != WAL_VERSION || (int)h[2] != hid ||
            fseek(f, 0, SEEK_END)) { fclose(f); return 0; }
        w->bytes = (uint64_t)TELL(f);
    } else {
        char s[600]; path_of(s, sizeof s, hid, "snap");
        remove(s);
        path_of(s, sizeof s, hid, "snap.tmp");          /* What a LOAD cut short left */
        remove(s);
        f = fopen(p, "w+b");
        uint32_t h[3] = { WAL_MAGIC, WAL_VERSION, (uint32_t)hid };
        if (f) setvbuf(f, NULL, _IOFBF, WAL_BUF);
        if (!f || fwrite(h, 4, 3, f) != 3) { if (f) fclose(f); return 0; }
        fflush(f);
        w->bytes = 12;
    }
    w->fp = f;
    return 1;
}

/* 1 when the handle's checkpoint is due, 0, or -1 when the line did not reach the log: the
 * log could not be opened, written, flushed or (when due) synced. 0.9 went on silently in each case. */
static int IN_COMMIT;       /* Wal_commit's frames, under the store's writer lock: its one sync comes last */
#define IN_FLUSHLESS IN_COMMIT
static int frame(Wal *w, const char *line, int n)       /* one line into the log's buffer; not 0 when it failed */
{
    uint32_t seq = w->next_seq++, len = (uint32_t)n, crc = frame_crc(seq, len, line);
    if (fwrite(&seq, 4, 1, w->fp) != 1 || fwrite(&len, 4, 1, w->fp) != 1 ||
        (n && fwrite(line, (size_t)n, 1, w->fp) != 1) || fwrite(&crc, 4, 1, w->fp) != 1)
        return 1;
    w->bytes += 12 + (uint64_t)n;
    return 0;
}

int wal_append(int hid, const char *line, int n)
{
    if (!wal_on() || RECOVERING || hid < 0 || hid >= NH || n < 0) return 0;
    Wal *w = &W[hid];
    if (!w->fp && !wal_open(hid)) return WFAIL;
    if (hook_fail()) return WFAIL;
    if (!w->num && frame(w, "_NUM", 4)) return WFAIL;   /* What follows was written by this reading */
    w->num = 1;
    if (frame(w, line, n)) return WFAIL;
    if (!IN_FLUSHLESS) {                /* outside a COMMIT: the line is with the system before its reply */
        if (fflush(w->fp)) return WFAIL;
        HOOK("flush", hid, 0);
    }
    int synced = !IN_COMMIT && (SYNC_MODE == 2 || (SYNC_MODE == 1 && due_now(w)));
    HOOK("append", hid, synced);
    if (synced) { if (sync_now(w, hid)) return WFAIL; }
    else if (SYNC_MODE == 1 && !IN_COMMIT) arm(w);
    return w->bytes >= (uint64_t)CKPT_MB * 1048576u;
}

/* COMMIT: 0.9's _TXB, the buffered lines, _TXC, then a sync, whatever --wal-sync says.
 * Difference 66: that sync is the only one. 0.9 also syncs after each frame under --wal-sync always, N + 3
 * waits for a COMMIT of N lines; recovery drops a transaction with no _TXC, so the early ones bought nothing.
 * Part 2: nor is a frame flushed to the system on its own here: one flush, then the sync.
 * The size test is not run here, as in 0.9. */
int wal_commit(int hid, const char *const *lines, const int *lens, int n)   /* -1: as wal_append's */
{
    if (!wal_on() || RECOVERING || hid < 0 || hid >= NH) return 0;
    IN_COMMIT = 1;
    int bad = wal_append(hid, "_TXB", 4) < 0;
    for (int i = 0; i < n && !bad; i++) bad = wal_append(hid, lines[i], lens[i]) < 0;
    if (!bad) bad = wal_append(hid, "_TXC", 4) < 0;
    IN_COMMIT = 0;
    if (!bad && W[hid].fp) {
        bad = fflush(W[hid].fp) != 0;
        HOOK("flush", hid, 0);
        if (!bad) bad = sync_now(&W[hid], hid);
    }
    return bad ? WFAIL : 0;
}

void wal_drop(int hid)
{
    if (!wal_on() || hid < 0 || hid >= NH) return;
    Wal *w = &W[hid];
    settle(w);
    if (w->fp) { wal_fsync(w->fp); fclose(w->fp); w->fp = NULL; }
    w->dirty = w->failed = 0;
    char p[600];
    path_of(p, sizeof p, hid, "wal"); remove(p);
    path_of(p, sizeof p, hid, "snap"); remove(p);
    path_of(p, sizeof p, hid, "snap.tmp"); remove(p);
}

/* The snapshot to <hid>.cuttledb-snap.tmp (synced by the engine's FCLOSE), the log emptied and synced, then the
 * snapshot renamed into place. 0.9 renames first and empties the log after, with no sync. */
int wal_checkpoint(int hid)
{
    if (!wal_on() || hid < 0 || hid >= NH) return -1;
    char tmp[600], fin[600], line[700];
    path_of(tmp, sizeof tmp, hid, "snap.tmp");
    path_of(fin, sizeof fin, hid, "snap");
    int n = snprintf(line, sizeof line, "SAVE %d %s", hid, tmp);
    if (!cdbi_internal(line, n, -1)) { remove(tmp); return -1; }   /* tried again at the next logged write */
    crash_at(1);
    Wal *w = &W[hid];
    settle(w);
    if (w->fp) { fflush(w->fp); fclose(w->fp); w->fp = NULL; }
    else { w->next_seq = 1; w->last_sync = ms_now(); }
    w->dirty = w->failed = 0;                           /* a sync that failed: the snapshot has its lines */
    w->fp = fresh_log(hid);                             /* seq goes on counting, as 0.9's truncate */
    w->bytes = 12; w->num = 0;
    crash_at(2);
    if (!wal_replace(tmp, fin)) {                       /* the log is empty: the state must reach the snapshot */
        n = snprintf(line, sizeof line, "SAVE %d %s", hid, fin);
        if (!cdbi_internal(line, n, -1)) fprintf(stderr, "cdb: checkpoint of handle %d could not be written\n", hid);
        remove(tmp);
    }
    crash_at(3);
    return 0;
}

/* ---- recovery ------------------------------------------------------------------------------------------------ */
static int scan(int *hids)
{
    int n = 0;
#ifdef _WIN32
    char pat[600]; snprintf(pat, sizeof pat, "%s/*.cuttledb-wal", DIR_);
    WIN32_FIND_DATAA fd;
    HANDLE h = FindFirstFileA(pat, &fd);
    if (h == INVALID_HANDLE_VALUE) return 0;
    do {
        const char *name = fd.cFileName;
#else
    DIR *d = opendir(DIR_);
    if (!d) return 0;
    struct dirent *e;
    while ((e = readdir(d))) {
        const char *name = e->d_name;
#endif
        char back[64]; int hid = atoi(name);
        snprintf(back, sizeof back, "%d.cuttledb-wal", hid);
        if (!strcmp(back, name) && hid >= 0 && hid < NH && n < NH) hids[n++] = hid;
#ifdef _WIN32
    } while (FindNextFileA(h, &fd));
    FindClose(h);
#else
    }
    closedir(d);
#endif
    return n;
}

/* Whether a log is nothing but zeros: a power cut can leave a new one so, its size on the disk before its bytes. */
static int blank(const char *p)
{
    static char b[4096];
    FILE *f = fopen(p, "rb");
    if (!f) return 0;
    int z = 1;
    for (size_t n; z && (n = fread(b, 1, sizeof b, f)) > 0;) for (size_t i = 0; i < n && z; i++) z = !b[i];
    z = z && !ferror(f);
    fclose(f);
    return z;
}

/* A checkpoint a crash cut short: a .tmp beside a log with no frame is the newest state; beside a
 * log with frames it is a snapshot the log was never emptied for. A log shorter than its header, or all zeros (a
 * crash while it was made), becomes an empty one. Not 0: the .tmp is damaged, and stays (81). */
static int finish_checkpoint(int hid)
{
    char tmp[600], fin[600], wp[600];
    path_of(tmp, sizeof tmp, hid, "snap.tmp"); path_of(fin, sizeof fin, hid, "snap"); path_of(wp, sizeof wp, hid, "wal");
    long long ws = file_size(wp);
    if (ws >= 12 && blank(wp)) {
        fprintf(stderr, "cuttledb: %s: its %lld bytes are all zeros (a power cut?): taken as an empty log\n", wp, ws);
        ws = 0;
    }
    if (ws >= 0 && ws < 12) { FILE *f = fresh_log(hid); if (f) fclose(f); ws = 12; }
    if (file_size(tmp) < 0) return 0;
    if (ws != 12) { remove(tmp); return 0; }
    if (snap_file(tmp) == SNAP_DAMAGED) return -1;
    wal_replace(tmp, fin);
    return 0;
}

static int LOST;                                                    /* logged lines that found no room */
static void full(void *ctx, const char *bytes, int n)               /* Whether the reply is this one */
{
    static const char T[] = "-ERR handle full";
    if (n >= (int)sizeof T - 1 && !memcmp(bytes, T, sizeof T - 1)) *(int *)ctx = 1;
}

/* A logged line run again: its n bytes through the executor the live server uses, its reply thrown away
 *. 0.9.0 replays through cuttledb_exec_line, a C string's entry: the line stops at its
 * first NUL, loses every CR, and is passed over when it ends " HTTP/1.x", so a write that was acknowledged came
 * back shorter, changed, or not at all. */
static void run_line(const char *line, int n)
{
    cdbi_files_off(1);
    int no = 0;
    cdb_exec_stream(line, n, full, &no);
    for (int drop = 0; no && drop < 2; drop++)                          /* The server had room for it */
        if (cdbi_again(drop)) { no = 0; cdb_exec_stream(line, n, full, &no); }
    LOST += no;
    cdbi_files_off(0);
}

/* 0.9's cuttledb_wal_replay with its _TXB/_TXC rules; then the log is cut after the last
 * frame that counts, before an unterminated _TXB. Up to a line _NUM the numbers are read as
 * 0.9.0 read them, or a DELW of an old log would take other rows, and every row after it another number. */
static const char *replay(int hid)                       /* NULL, or why the log cannot be read */
{
    char p[600]; path_of(p, sizeof p, hid, "wal");
    FILE *f = fopen(p, "rb");
    if (!f) return "it could not be opened";
    uint32_t h[3];
    if (fread(h, 4, 3, f) != 3 || h[0] != WAL_MAGIC || h[1] != WAL_VERSION || (int)h[2] != hid) {
        fclose(f);
        return "not the log of this database";
    }
    static char buf[65536];
    char **tx = NULL; int *txn = NULL, tn = 0, tcap = 0, in_tx = 0;      /* a transaction's lines and their lengths */
    long long good = 12, txstart = -1;
    cdbi_numbers09(1);
    for (;;) {
        long long at = TELL(f);
        uint32_t seq, len, crc;
        if (fread(&seq, 4, 1, f) != 1 || fread(&len, 4, 1, f) != 1 || len > 65535 ||
            (len && fread(buf, len, 1, f) != 1) || fread(&crc, 4, 1, f) != 1 || frame_crc(seq, len, buf) != crc)
            break;
        buf[len] = 0;
        long long end = at + 12 + len;
        if (len == 4 && !memcmp(buf, "_NUM", 4)) {
            cdbi_numbers09(0);
            if (!in_tx) good = end;
        } else if (len == 4 && !memcmp(buf, "_TXB", 4)) {
            for (int i = 0; i < tn; i++) free(tx[i]);
            tn = 0; in_tx = 1; txstart = at;
        } else if (len == 4 && !memcmp(buf, "_TXC", 4)) {
            if (in_tx) { for (int i = 0; i < tn; i++) { run_line(tx[i], txn[i]); free(tx[i]); } tn = 0; in_tx = 0; }
            good = end;
        } else if (in_tx) {
            if (tn == tcap) {
                tcap = tcap ? 2 * tcap : 64;
                tx = realloc(tx, (size_t)tcap * sizeof *tx);
                txn = realloc(txn, (size_t)tcap * sizeof *txn);
            }
            tx[tn] = malloc(len + 1);
            if (tx[tn]) { memcpy(tx[tn], buf, len + 1); txn[tn] = (int)len; tn++; }
        } else {
            run_line(buf, (int)len);
            good = end;
        }
    }
    fclose(f);
    cdbi_numbers09(0);
    for (int i = 0; i < tn; i++) free(tx[i]);
    free(tx);
    free(txn);
    long long cut = in_tx ? txstart : good;
    long long size = file_size(p);
    if (cut < size) {
        fprintf(stderr, "cuttledb: %s: its last %lld bytes are no whole line or transaction: cut off\n", p, size - cut);
        cut_to(p, cut);
    }
    return NULL;
}

/* Difference 71: a file that is there and cannot be read. 0.9.0 goes on with an empty database, says it
 * recovered it, and writes over the file at the next checkpoint. Nothing here does: the server ends, and in a program
 * with the library each line is answered -ERR wal. */
static int unread(int hid, const char *ext, const char *why)
{
    char p[600]; path_of(p, sizeof p, hid, ext);
    fprintf(stderr, "cuttledb: %s could not be read (%s). It was left as it is. To start without this\n"
                    "cuttledb: database, move its files (%d.cuttledb-*) to another folder.\n", p, why, hid);
    RECOVERING = 0;
    cdbi_wal_dead(-1);
    return -1;
}

int cdb_wal_recover(void)
{
    if (!wal_on()) return 0;
    int hids[NH], n = scan(hids), done = 0;
    RECOVERING = 1;
    for (int i = 0; i < n; i++) {
        int hid = hids[i];
        if (finish_checkpoint(hid)) return unread(hid, "snap.tmp", "its checksum is wrong");
        if (cdbi_open_at(hid)) return unread(hid, "wal", "no memory for its database");
        char sp[600], line[700];
        path_of(sp, sizeof sp, hid, "snap");
        if (file_size(sp) >= 0) {
            int k = snprintf(line, sizeof line, "LOAD %s", sp);
            if (!cdbi_internal(line, k, hid))
                return unread(hid, "snap", "damaged, or too large for the memory a database may have");
        }
        const char *why = replay(hid);
        if (why) return unread(hid, "wal", why);
        done++;
    }
    RECOVERING = 0;
    if (LOST) fprintf(stderr, "cuttledb: %d logged line(s) found no room in their database: not applied\n", LOST);
    return done;
}
