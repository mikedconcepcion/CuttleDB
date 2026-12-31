/* The server's shared declarations. The connection layer is 0.9.0's
 *, rewritten here; every other line goes to the engine through cdb_exec_stream. */
#ifndef CDB_SRV_H
#define CDB_SRV_H
#include <stdint.h>
#include <stdio.h>
#ifdef _WIN32
#include <winsock2.h>
#include <windows.h>
typedef SOCKET sock_t;
typedef CRITICAL_SECTION wlock_t;
#else
#include <pthread.h>
typedef int sock_t;
typedef pthread_mutex_t wlock_t;
#endif

#define CDB_VERSION   "1.2.0"                   /* The Trine line's name */
#define PROTO_VERSION 1
#define RECV_CAP      65536                     /* 0.9's TCPH_RECV_CAP, TCPH_LINE_CAP, TCPH_OUT_CAP */
#define OUT_CAP       65536
#define SUBS_PER_CONN 16
#define PUSHQ_CAP     (1 << 20)                 /* Pushes kept while a connection sends its own */
#define HOLD_CAP      (64 << 20)                /* and a reply held while the engine runs */
#define TOKEN_LEN     128                       /* CUTTLEDB_AUTH_TOKEN_LEN */
#define TOKEN_ID_LEN  32
#define TOKEN_LABEL_LEN 64
#define MAX_TOKENS    256
#define LOG_LINE_MAX  1024                      /* CUTTLEDB_AUDIT_LINE_MAX */
#define DIR_LEN       512

typedef struct Conn {
    sock_t fd;
    int authenticated;
    char token_id[TOKEN_ID_LEN];                /* "root", "tN", or "" */
    int is_websocket;
    uint64_t window_start_ms; int count_in_window;
    char recv_buf[RECV_CAP]; int recv_len, recv_off;
    char line[RECV_CAP];                        /* the line (or frame) being served */
    char out_buf[OUT_CAP]; int out_n;
    int sub_count, sub_hid[SUBS_PER_CONN], sub_tid[SUBS_PER_CONN];
    wlock_t wlock;                              /* the right to send on this socket and, with TLS, to touch its
                                                   engine: a push from another thread takes it too */
    void *tls;
    /* Nothing that can wait for this client is sent from inside the store's lock. */
    wlock_t qlock;                              /* guards pq and dead; never held across a send that can wait */
    char *pq; int pq_n, pq_cap;                 /* pushes that came while this connection's thread was sending */
    int dead;                                   /* dropped: its socket is shut down, its thread ends it */
    int in_engine;                              /* the engine is running its line: a reply is held, not sent */
    int auth_bad;                               /* wrong AUTH lines so far */
    char *held; int held_n, held_cap;           /* the held reply: pieces, each an int length and its bytes */
    int mid;                                    /* a reply is out in part: wlock stays this thread's until its end
                                                  ; read and written only by who holds wlock */
} Conn;

/* How a send may wait (conn.c's sock_raw_send). */
enum { SEND_WAIT = 0,                           /* until it is done */
       SEND_NOW = 1,                            /* not at all: what does not go at once fails */
       SEND_PROGRESS = 2 };                     /* a second for each piece to move */

/* The server's settings (server.c parses them). */
extern char g_auth_token[TOKEN_LEN];
extern int g_rate_limit, g_slow_ms, g_idle_ms, g_max_conn, g_auth_tries;

/* conn.c */
int  conn_serve_one(Conn *c);                   /* one line: 0 go on, -1 close */
int  sock_raw_send(sock_t fd, const char *buf, int len, int mode);   /* bytes sent; <= 0: none (see the enum) */
int  sock_raw_recv(sock_t fd, char *buf, int len);                  /* recv, waiting as a blocking one does */
void conn_take(Conn *c);                        /* the connection's send lock, by its own thread */
void conn_end(Conn *c);                         /* the connection is done: the lock is let go if it is held */
void conn_give(Conn *c);                        /* given back, after the pushes kept meanwhile have been sent */
void conn_event(int hid, int tid, long long row, int op);   /* cdb's event hook: the SUB pushes */
int  conn_allow_origin(const char *origin);     /* One more origin an upgrade may name ("any": all);
                                                   0 when the list is full or the word too long */

/* ops.c: tokens, the registry, counters, the audit and slow logs, /metrics */
void tokens_set_root(const char *token);
int  tokens_match(const char *candidate, char *out_id);
int  tokens_add(const char *label, const char *token, char *out_id, size_t cap);
int  tokens_revoke(const char *id);
int  tokens_list(char *buf, int cap);           /* TOKEN LIST's reply, CRLF included */
void registry_add(Conn *c);
void registry_remove(Conn *c);
void registry_subs_add(int d);              /* Under the registry's lock */
int registry_subs(void);
int  registry_count(void);
void registry_lock(void);
void registry_unlock(void);
int  registry_slots(void);                      /* under the registry's lock: places to walk, some empty */
Conn *registry_at(int i);
void counters_conn_accepted(void);
void counters_conn_rejected(void);
long counters_active_inc(void);
void counters_active_dec(void);
void counters_command(int ok);
int  metrics_format(char *buf, int cap);
void audit_set_dir(const char *dir);
void audit_event(Conn *c, const char *line, int n, int ok);
int  audit_path(char *buf, int cap);            /* 0: no audit file open (AUDIT's audit_disabled) */
void slow_set_dir(const char *dir);
void slow_event(Conn *c, const char *line, int n, uint64_t elapsed);
uint64_t now_ms(void);                          /* 0.9's now_ms() */
uint64_t epoch_ms(void);
void wlock_init(wlock_t *l);
void wlock_free(wlock_t *l);
void wlock_take(wlock_t *l);
int  wlock_try(wlock_t *l);                     /* 1: taken, 0: held by another thread */
void wlock_give(wlock_t *l);

/* ws.c */
int  ws_accept_key(const char *key, char *out);  /* base64(SHA-1(key + GUID)) into out (>= 33 bytes) */

/* tls.c (0.9.0's cuttledb_tls.c; stubs without CDB_WITH_TLS) */
int   cuttledb_set_tls_cert_key(const char *cert_pem_path, const char *key_pem_path);
int   cuttledb_tls_set_ciphers(const char *csv);
int   cuttledb_tls_set_client_ca(const char *ca_pem_path);
void  cuttledb_tls_maybe_reload(void);
int   cuttledb_tls_enabled(void);
void *cuttledb_tls_alloc_conn(int fd, Conn *owner);
int   cuttledb_tls_handshake_conn(void *tls);
int   cuttledb_tls_recv(void *tls, char *buf, int len);              /* takes and gives the connection's lock itself */
int   cuttledb_tls_send(void *tls, const char *buf, int len, int mode);  /* the caller holds the connection's lock */
void  cuttledb_tls_free_conn(void *tls);

#endif
