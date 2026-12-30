/* The server's shared state: tokens, the connection registry, the /metrics
 * counters, and the audit and slow logs. Each is 0.9.0's, with its own small lock where
 * 0.9.0 holds its one global lock. */
#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif
#include "srv.h"
#include "cdb.h"
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/stat.h>
#ifdef _WIN32
#include <direct.h>
#else
#include <sys/time.h>
#endif

/* ---- time and locks ---------------------------------------------------------------------------------------- */
uint64_t now_ms(void)
{
#ifdef _WIN32
    static LARGE_INTEGER freq;
    LARGE_INTEGER c;
    if (!freq.QuadPart) QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&c);
    return (uint64_t)((c.QuadPart * 1000) / freq.QuadPart);
#else
    struct timeval tv; gettimeofday(&tv, NULL);
    return (uint64_t)tv.tv_sec * 1000ULL + (uint64_t)tv.tv_usec / 1000ULL;
#endif
}
uint64_t epoch_ms(void)
{
#ifdef _WIN32
    FILETIME ft; GetSystemTimeAsFileTime(&ft);
    uint64_t t = ((uint64_t)ft.dwHighDateTime << 32) | ft.dwLowDateTime;
    return (t - 116444736000000000ULL) / 10000ULL;
#else
    struct timeval tv; gettimeofday(&tv, NULL);
    return (uint64_t)tv.tv_sec * 1000ULL + (uint64_t)tv.tv_usec / 1000ULL;
#endif
}
#ifdef _WIN32
void wlock_init(wlock_t *l) { InitializeCriticalSection(l); }
void wlock_free(wlock_t *l) { DeleteCriticalSection(l); }
void wlock_take(wlock_t *l) { EnterCriticalSection(l); }
int  wlock_try(wlock_t *l) { return TryEnterCriticalSection(l) != 0; }
void wlock_give(wlock_t *l) { LeaveCriticalSection(l); }
static void lock_once(wlock_t *l, volatile LONG *done)
{
    if (InterlockedCompareExchange(done, 1, 0) == 0) { InitializeCriticalSection(l); InterlockedExchange(done, 2); }
    while (*done != 2) Sleep(0);
}
#define LOCK(name) static wlock_t name; static volatile LONG name##_ok
#define TAKE(name) (lock_once(&name, &name##_ok), EnterCriticalSection(&name))
#define GIVE(name) LeaveCriticalSection(&name)
#else
void wlock_init(wlock_t *l) { pthread_mutex_init(l, NULL); }
void wlock_free(wlock_t *l) { pthread_mutex_destroy(l); }
void wlock_take(wlock_t *l) { pthread_mutex_lock(l); }
int  wlock_try(wlock_t *l) { return pthread_mutex_trylock(l) == 0; }
void wlock_give(wlock_t *l) { pthread_mutex_unlock(l); }
#define LOCK(name) static pthread_mutex_t name = PTHREAD_MUTEX_INITIALIZER
#define TAKE(name) pthread_mutex_lock(&name)
#define GIVE(name) pthread_mutex_unlock(&name)
#endif
LOCK(TOK); LOCK(REG); LOCK(AUD); LOCK(SLOW);

/* ---- tokens (0.9's g_tokens, slot 0 the root) -------------------------------------------------------------- */
typedef struct { char id[TOKEN_ID_LEN], token[TOKEN_LEN], label[TOKEN_LABEL_LEN]; int64_t created_ms; int revoked; } Token;
static Token T[MAX_TOKENS];
static int NTOK, NEXT_ID = 1;
static uint64_t START;                          /* 0.9's g_server_start_ms: the first connection */
char g_auth_token[TOKEN_LEN];

void tokens_set_root(const char *token)
{
    if (!token || !*token) return;
    strncpy(g_auth_token, token, TOKEN_LEN - 1);
    Token *r = &T[0];
    strcpy(r->id, "root");
    strncpy(r->token, token, TOKEN_LEN - 1);
    strcpy(r->label, "root (--auth)");
    r->created_ms = (int64_t)START;             /* 0 here: no connection yet, as in 0.9 */
    r->revoked = 0;
    if (NTOK == 0) NTOK = 1;
}
static int compare_ct(const char *stored, const char *cand)
{
    if (!*stored) return 0;
    size_t en = strlen(stored), cn = strnlen(cand, en + 1);
    int diff = cn != en;
    for (size_t i = 0; i < en; i++) {
        unsigned char cc = i < cn ? (unsigned char)cand[i] : (unsigned char)stored[i];
        diff |= cc ^ (unsigned char)stored[i];
    }
    return diff == 0;
}
int tokens_match(const char *cand, char *out_id)
{
    out_id[0] = 0;
    TAKE(TOK);
    int ok = !*g_auth_token && NTOK == 0;
    for (int i = 0; !ok && i < NTOK; i++) {
        if (T[i].revoked || !*T[i].token || !compare_ct(T[i].token, cand)) continue;
        strncpy(out_id, T[i].id, TOKEN_ID_LEN - 1); out_id[TOKEN_ID_LEN - 1] = 0;
        ok = 1;
    }
    GIVE(TOK);
    return ok;
}
int tokens_add(const char *label, const char *token, char *out_id, size_t cap)
{
    int rc = -1;
    TAKE(TOK);
    if (*token && strlen(token) < TOKEN_LEN && NTOK < MAX_TOKENS) {
        int dup = 0;
        for (int i = 0; i < NTOK; i++) if (!T[i].revoked && !strcmp(T[i].token, token)) dup = 1;
        if (!dup) {
            Token *t = &T[NTOK];
            snprintf(t->id, sizeof t->id, "t%d", NEXT_ID++);
            strncpy(t->token, token, TOKEN_LEN - 1); t->token[TOKEN_LEN - 1] = 0;
            strncpy(t->label, label, TOKEN_LABEL_LEN - 1); t->label[TOKEN_LABEL_LEN - 1] = 0;
            t->created_ms = (int64_t)epoch_ms();
            t->revoked = 0;
            strncpy(out_id, t->id, cap - 1); out_id[cap - 1] = 0;
            NTOK++;
            rc = 0;
        }
    }
    GIVE(TOK);
    return rc;
}
int tokens_revoke(const char *id)
{
    int rc = -1;
    if (!*id || !strcmp(id, "root")) return -1;
    TAKE(TOK);
    for (int i = 0; i < NTOK; i++) if (!strcmp(T[i].id, id)) { T[i].revoked = 1; rc = 0; break; }
    GIVE(TOK);
    return rc;
}
int tokens_list(char *buf, int cap)
{
    int n = 4;
    memcpy(buf, "+OK ", 4);
    buf[n++] = '[';
    TAKE(TOK);
    for (int i = 0; i < NTOK; i++) {
        int w = snprintf(buf + n, (size_t)(cap - n), "%s%s:%s:%lld:%d", i > 0 ? ";" : "", T[i].id, T[i].label,
                         (long long)T[i].created_ms, T[i].revoked);
        if (w > 0 && n + w < cap) n += w; else break;
    }
    GIVE(TOK);
    if (n + 3 < cap) { buf[n++] = ']'; buf[n++] = '\r'; buf[n++] = '\n'; }
    return n;
}

/* ---- the registry and the counters ------------------------------------------------------------------------- */
/* Every live connection has a place: 0.9.0's 256 left a later one out, subscribed and never told. */
static Conn **CONNS;
static int NSLOT, NCONN;
#ifdef _WIN32
static volatile LONG C_TOTAL, C_ACTIVE, C_CMDS, C_ERRS, C_REJECTS;
#define INC(x) InterlockedIncrement(&(x))
#define DEC(x) InterlockedDecrement(&(x))
#else
static volatile long C_TOTAL, C_ACTIVE, C_CMDS, C_ERRS, C_REJECTS;
#define INC(x) __sync_add_and_fetch(&(x), 1)
#define DEC(x) __sync_sub_and_fetch(&(x), 1)
#endif

void registry_lock(void) { TAKE(REG); }
void registry_unlock(void) { GIVE(REG); }
int registry_slots(void) { return NSLOT; }
Conn *registry_at(int i) { return CONNS[i]; }
void registry_add(Conn *c)
{
    TAKE(REG);
    if (!START) { START = now_ms(); cdb_clock_start(); }
    int i = 0;
    while (i < NSLOT && CONNS[i]) i++;
    if (i == NSLOT) {
        int n = NSLOT ? 2 * NSLOT : 256;
        Conn **m = realloc(CONNS, (size_t)n * sizeof *m);
        if (m) { memset(m + NSLOT, 0, (size_t)(n - NSLOT) * sizeof *m); CONNS = m; NSLOT = n; }
    }
    if (i < NSLOT) { CONNS[i] = c; NCONN++; }
    GIVE(REG);
}
/* The subscriptions of every connection in the registry, in all; changed only under REG (by SUB, UNSUB
 * and a connection's removal), read without it by a write's event, which does nothing more when it is 0. */
static int SUBS;
void registry_subs_add(int d)
{
    __atomic_add_fetch(&SUBS, d, __ATOMIC_SEQ_CST);
}
int registry_subs(void) { return __atomic_load_n(&SUBS, __ATOMIC_SEQ_CST); }
void registry_remove(Conn *c)
{
    TAKE(REG);
    for (int i = 0; i < NSLOT; i++) if (CONNS[i] == c) {
        CONNS[i] = NULL; NCONN--;
        registry_subs_add(-c->sub_count);
        break;
    }
    GIVE(REG);
}
int registry_count(void) { return NCONN; }
void counters_conn_accepted(void) { INC(C_TOTAL); }
void counters_conn_rejected(void) { INC(C_REJECTS); }
long counters_active_inc(void) { return (long)INC(C_ACTIVE); }
void counters_active_dec(void) { DEC(C_ACTIVE); }
void counters_command(int ok) { INC(C_CMDS); if (!ok) INC(C_ERRS); }

int metrics_format(char *buf, int cap)
{
    int handles, tables, subs = 0;
    TAKE(REG);
    for (int i = 0; i < NSLOT; i++) if (CONNS[i]) subs += CONNS[i]->sub_count;
    uint64_t start = START;
    GIVE(REG);
    cdb_counts(&handles, &tables);
    long up = start ? (long)((now_ms() - start) / 1000) : 0;
    return snprintf(buf, (size_t)cap,
        "# HELP cuttledb_uptime_seconds Time since server start.\n"
        "# TYPE cuttledb_uptime_seconds gauge\n"
        "cuttledb_uptime_seconds %ld\n"
        "# HELP cuttledb_connections_total Connections accepted since startup.\n"
        "# TYPE cuttledb_connections_total counter\n"
        "cuttledb_connections_total %ld\n"
        "# HELP cuttledb_connections_active Connections currently active.\n"
        "# TYPE cuttledb_connections_active gauge\n"
        "cuttledb_connections_active %ld\n"
        "# HELP cuttledb_commands_total Wire commands dispatched since startup.\n"
        "# TYPE cuttledb_commands_total counter\n"
        "cuttledb_commands_total %ld\n"
        "# HELP cuttledb_command_errors_total Commands that returned -ERR.\n"
        "# TYPE cuttledb_command_errors_total counter\n"
        "cuttledb_command_errors_total %ld\n"
        "# HELP cuttledb_max_conn_rejects_total Connections rejected by --max-conn cap.\n"
        "# TYPE cuttledb_max_conn_rejects_total counter\n"
        "cuttledb_max_conn_rejects_total %ld\n"
        "# HELP cuttledb_handles_active Open CuttleDB handles.\n"
        "# TYPE cuttledb_handles_active gauge\n"
        "cuttledb_handles_active %d\n"
        "# HELP cuttledb_tables_total Tables across all open handles.\n"
        "# TYPE cuttledb_tables_total gauge\n"
        "cuttledb_tables_total %d\n"
        "# HELP cuttledb_subscribers_active Active SUB subscriptions across all connections.\n"
        "# TYPE cuttledb_subscribers_active gauge\n"
        "cuttledb_subscribers_active %d\n",
        up, (long)C_TOTAL, (long)C_ACTIVE, (long)C_CMDS, (long)C_ERRS, (long)C_REJECTS, handles, tables, subs);
}

/* ---- the audit and slow logs: NDJSON a UTC day, unescaped (0.9's) ------------------------------------------ */
static char AUD_DIR[DIR_LEN], AUD_PATH[DIR_LEN + 64], SLOW_DIR[DIR_LEN], SLOW_PATH[DIR_LEN + 64];
static FILE *AUD_F, *SLOW_F;
static int AUD_DAY, SLOW_DAY;

static void make_dir(const char *d)
{
#ifdef _WIN32
    _mkdir(d);
#else
    mkdir(d, 0755);
#endif
}
static int day_for(uint64_t ms)
{
    time_t s = (time_t)(ms / 1000);
    struct tm t;
#ifdef _WIN32
    gmtime_s(&t, &s);
#else
    gmtime_r(&s, &t);
#endif
    return (t.tm_year + 1900) * 10000 + (t.tm_mon + 1) * 100 + t.tm_mday;
}
/* The file for today, opened (append) when the day changes; on failure the log is off, as in 0.9. */
static void rotate(char *dir, char *path, size_t pcap, FILE **f, int *day, uint64_t now, const char *stem,
                   const char *warn)
{
    int today = day_for(now);
    if (*f && today == *day) return;
    if (*f) { fclose(*f); *f = NULL; }
    *day = today;
    snprintf(path, pcap, "%s/%s-%04d-%02d-%02d.ndjson", dir, stem, today / 10000, (today / 100) % 100, today % 100);
    *f = fopen(path, "ab");
    if (!*f) { fprintf(stderr, warn, path); dir[0] = 0; }
}
static int extract_verb(const char *line, int n, char *out, int cap)
{
    int i = 0, j = 0;
    while (i < n && line[i] == ' ') i++;
    while (i < n && line[i] != ' ' && line[i] != '\r' && line[i] != '\n' && j < cap - 1) out[j++] = line[i++];
    out[j] = 0;
    return j;
}
void audit_set_dir(const char *dir)
{
    strncpy(AUD_DIR, dir, DIR_LEN - 1);
    make_dir(AUD_DIR);
}
void audit_event(Conn *c, const char *line, int n, int ok)
{
    if (!*AUD_DIR) return;                      /* Set once, before the first connection; no lock without it */
    TAKE(AUD);
    if (*AUD_DIR) {
        uint64_t now = epoch_ms();
        rotate(AUD_DIR, AUD_PATH, sizeof AUD_PATH, &AUD_F, &AUD_DAY, now, "audit",
               "[audit] WARNING: cannot open %s \xe2\x80\x94 audit disabled\n");
        char verb[32];
        if (AUD_F && extract_verb(line, n, verb, sizeof verb) && verb[0]) {
            char buf[LOG_LINE_MAX];
            int w = snprintf(buf, sizeof buf, "{\"ts\":%llu,\"tok\":\"%s\",\"fd\":%d,\"verb\":\"%s\",\"ok\":%s}\n",
                             (unsigned long long)now, c->token_id[0] ? c->token_id : "-", (int)c->fd, verb,
                             ok ? "true" : "false");
            if (w > 0 && w < (int)sizeof buf) { fwrite(buf, 1, (size_t)w, AUD_F); fflush(AUD_F); }
        }
    }
    GIVE(AUD);
}
int audit_path(char *buf, int cap)
{
    int ok = 0;
    TAKE(AUD);
    if (*AUD_DIR && AUD_F) { fflush(AUD_F); snprintf(buf, (size_t)cap, "%s", AUD_PATH); ok = 1; }
    GIVE(AUD);
    return ok;
}
void slow_set_dir(const char *dir)
{
    strncpy(SLOW_DIR, dir, DIR_LEN - 1);
    make_dir(SLOW_DIR);
}
void slow_event(Conn *c, const char *line, int n, uint64_t elapsed)
{
    TAKE(SLOW);
    if (*SLOW_DIR) {
        uint64_t now = epoch_ms();
        rotate(SLOW_DIR, SLOW_PATH, sizeof SLOW_PATH, &SLOW_F, &SLOW_DAY, now, "slow",
               "[slow-log] WARNING: cannot open %s \xe2\x80\x94 disabling\n");
        char verb[32];
        if (SLOW_F && extract_verb(line, n, verb, sizeof verb) && verb[0]) {
            char buf[LOG_LINE_MAX];
            int w = snprintf(buf, sizeof buf, "{\"ts\":%llu,\"verb\":\"%s\",\"elapsed_ms\":%llu,\"fd\":%d,\"tok\":\"%s\"}\n",
                             (unsigned long long)now, verb, (unsigned long long)elapsed, (int)c->fd,
                             c->token_id[0] ? c->token_id : "-");
            if (w > 0 && w < (int)sizeof buf) { fwrite(buf, 1, (size_t)w, SLOW_F); fflush(SLOW_F); }
        }
    } else {
        fprintf(stderr, "[slow %llums] %s\n", (unsigned long long)elapsed, line);
        fflush(stderr);
    }
    GIVE(SLOW);
}
