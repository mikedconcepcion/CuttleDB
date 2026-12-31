/* Cuttledb-server. 0.9.0's main.c server mode and cuttledb_serve
 * (1.6-1.7, 11): the same command line, help, banner and exit codes; one IPv4 listener, a thread a
 * connection. The engine image is built into the binary (engine_img.c, made by host/build.sh). */
#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif
#include "srv.h"
#include "cdb.h"
#include "cdbi.h"
#include "snap.h"
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#ifdef _WIN32
#include <ws2tcpip.h>
#else
#include <signal.h>
#include <errno.h>
#include <time.h>
#include <unistd.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <sys/time.h>
#define closesocket close
#define INVALID_SOCKET (-1)
#endif

extern const unsigned char ENGINE_IMG[];
extern const size_t ENGINE_IMG_N;

/* Difference 64: 1,024 connections unless --max-conn says another number; 0: no limit, 0.9.0's
 * default. A connection is a thread and about 200 KiB, and 3,000 idle ones were served without a word. */
int g_rate_limit, g_slow_ms, g_idle_ms = 300000, g_max_conn = 1024;
/* Difference 63: wrong AUTH lines a connection may send (each costs it half a second, the last closes it);
 * --auth-tries 0: any number, answered at once, as 0.9.0. */
int g_auth_tries = 5;

static void *conn_main(sock_t fd)
{
    int one = 1;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, (const char *)&one, sizeof one);
    if (g_idle_ms > 0) {
#ifdef _WIN32
        DWORD tv = (DWORD)g_idle_ms;
#else
        struct timeval tv = { g_idle_ms / 1000, (g_idle_ms % 1000) * 1000 };
#endif
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, (const char *)&tv, sizeof tv);
    }
    Conn *c = calloc(1, sizeof *c);
    if (!c) { closesocket(fd); counters_active_dec(); return NULL; }        /* No leak */
    c->fd = fd;
    wlock_init(&c->wlock);
    wlock_init(&c->qlock);
    c->authenticated = g_auth_token[0] == 0;
    if (cuttledb_tls_enabled()) {
        c->tls = cuttledb_tls_alloc_conn((int)fd, c);
        if (!c->tls) {
            wlock_free(&c->wlock); wlock_free(&c->qlock); free(c); closesocket(fd); counters_active_dec();
            return NULL;
        }
    }
    registry_add(c);
    while (conn_serve_one(c) == 0) {}
    registry_remove(c);
    conn_end(c);
    cdb_thread_done();
    if (c->tls) cuttledb_tls_free_conn(c->tls);
    closesocket(fd);
    wlock_free(&c->wlock);
    wlock_free(&c->qlock);
    free(c->pq);
    free(c->held);
    free(c);
    counters_active_dec();
    return NULL;
}

#ifdef _WIN32
#define CONN_STACK (64u << 10)
static DWORD WINAPI thread_main(LPVOID arg) { conn_main((sock_t)(uintptr_t)arg); return 0; }
static int spawn(sock_t fd)
{
    /* CONN_STACK bytes of the stack are committed here (the deepest a connection's thread was measured
     * to go: 24 KB). Reserved only, a page of it that cannot be committed when the process has no memory left
     * ends the process as a stack overflow; committed here, having none is a thread that is not made, and the
     * caller closes the connection. */
    HANDLE t = CreateThread(NULL, CONN_STACK, thread_main, (LPVOID)(uintptr_t)fd, 0, NULL);
    if (!t) return -1;
    CloseHandle(t);
    return 0;
}
#else
static void *thread_main(void *arg) { return conn_main((sock_t)(intptr_t)arg); }
static int spawn(sock_t fd)
{
    pthread_t t;
    if (pthread_create(&t, NULL, thread_main, (void *)(intptr_t)fd)) return -1;
    pthread_detach(t);
    return 0;
}
#endif

/* cuttledb_serve: 1 when the listener cannot be made (no message), 0 when accept fails. addr is the IPv4 address
 * listened on, in network order: 127.0.0.1 unless --bind says another (0.9.0: every interface). */
static sock_t listener(int port, unsigned long addr)
{
#ifdef _WIN32
    WSADATA w;
    WSAStartup(MAKEWORD(2, 2), &w);
#else
    signal(SIGPIPE, SIG_IGN);
#endif
    sock_t srv = socket(AF_INET, SOCK_STREAM, 0);
    if (srv == INVALID_SOCKET) return srv;
    int one = 1;
#if defined _WIN32       /* Windows takes SO_REUSEADDR to mean that two servers may */
    setsockopt(srv, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, (const char *)&one, sizeof one);       /* have one port at once */
#else
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, (const char *)&one, sizeof one);
#endif
    struct sockaddr_in a;
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET; a.sin_addr.s_addr = addr; a.sin_port = htons((unsigned short)port);
    if (bind(srv, (struct sockaddr *)&a, sizeof a) != 0 || listen(srv, 64) != 0) { closesocket(srv); return INVALID_SOCKET; }
    return srv;
}

static int serve(sock_t srv)
{
    for (;;) {
        sock_t cs = accept(srv, NULL, NULL);
        if (cs == INVALID_SOCKET) {
            /* Difference 57: a failing accept is waited out. 0.9.0 left the loop at any failure, so
             * a burst of idle connections that used up the process's files ended the server, status 0. Only a
             * listener that is itself gone ends it. */
#ifdef _WIN32
            int e = WSAGetLastError();
            if (e == WSAENOTSOCK || e == WSAEINVAL || e == WSANOTINITIALISED) break;
            Sleep(50);
#else
            if (errno == EBADF || errno == ENOTSOCK || errno == EINVAL) break;
            struct timespec nap = { 0, 50 * 1000 * 1000 };
            nanosleep(&nap, NULL);
#endif
            continue;
        }
        cuttledb_tls_maybe_reload();
        long live = counters_active_inc();
        if (g_max_conn > 0 && live > g_max_conn) {
            counters_active_dec();
            counters_conn_rejected();
            send(cs, "-ERR max_conn\r\n", 15, 0);
            closesocket(cs);
            continue;
        }
        counters_conn_accepted();
        if (spawn(cs)) { counters_active_dec(); closesocket(cs); }
    }
    closesocket(srv);
    return 0;
}

static const char *basename_of(const char *argv0, char *buf, size_t cap)
{
    const char *base = argv0, *p;
    if ((p = strrchr(argv0, '/'))) base = p + 1;
    if ((p = strrchr(base, '\\'))) base = p + 1;
    size_t n = strlen(base);
    if (n >= 4 && base[n - 4] == '.' && (base[n - 3] | 32) == 'e' && (base[n - 2] | 32) == 'x' && (base[n - 1] | 32) == 'e') n -= 4;
    if (n >= cap) n = cap - 1;
    memcpy(buf, base, n); buf[n] = 0;
    return buf;
}

static void usage(const char *prog)
{
    fprintf(stderr, "usage: %s --port <port> [options]\n\nOptions:\n", prog);
    fprintf(stderr, "  --bind <addr>            IPv4 address to listen on (default 127.0.0.1; 0.0.0.0 = all)\n");
    fprintf(stderr, "  --auth <token>           require AUTH for all non-PING/HELLO commands\n");
    fprintf(stderr, "  --allow-origin <origin>  a web origin that may connect by WebSocket (repeatable; any = all)\n");
    fprintf(stderr, "  --data-dir <path>        the folder SAVE and LOAD paths are kept to (default: where started)\n");
    fprintf(stderr, "  --file-paths data|any    any: SAVE and LOAD take any path, as 0.9.0 (default: data)\n");
    fprintf(stderr, "  --rate-limit N           per-connection commands/sec sliding window\n");
    fprintf(stderr, "  --max-conn N             total concurrent connection cap (default 1024, 0=no limit)\n");
    fprintf(stderr, "  --auth-tries N           wrong AUTH lines a connection may send, half a second each\n");
    fprintf(stderr, "                           (default 5; 0=any number, at once, as 0.9.0)\n");
    fprintf(stderr, "  --idle-timeout-ms N      drop idle connections (default 300000, 0=disabled)\n");
    fprintf(stderr, "  --slow-log-ms N          log queries slower than N ms to stderr\n");
    fprintf(stderr, "  --slow-log-file <dir>    structured NDJSON slow-query log, day-rotated\n");
    fprintf(stderr, "  --audit-dir <path>       NDJSON per UTC day, one line per dispatched command\n");
    fprintf(stderr, "  --wal-dir <path>         enable WAL durability + crash recovery\n");
    fprintf(stderr, "  --wal-sync MODE          always | interval=N | none  (default: interval=20)\n");
    fprintf(stderr, "  --wal-checkpoint-mb N    WAL size before checkpoint+rotation\n");
    fprintf(stderr, "  --tls-cert <pem>         TLS cert (paired with --tls-key; requires CUTTLEDB_WITH_TLS=1 build)\n");
    fprintf(stderr, "  --tls-key <pem>          TLS private key (paired with --tls-cert)\n");
    fprintf(stderr, "  --tls-client-ca <pem>    require a client certificate signed by this bundle\n");
    fprintf(stderr, "  --tls-ciphers <list>     the TLS cipher suites allowed\n");
    fprintf(stderr, "  --threads N              INDEX ... HNSW's searches on N threads (default: the cores)\n");
    fprintf(stderr, "\nRun '%s --version' to print version, '%s --check-file FILE' to see whether a file that SAVE\n"
                    "wrote is whole (exit status 0; 1 damaged; 2 it has no checksum).\n", prog, prog);
}

/* The options, each with a value (an option the server does not know, and one with no value, are
 * errors; 0.9.0 passed both over, so a last `--auth` with its token forgotten started the server open). */
static const char *const OPTIONS[] = { "--bind", "--auth", "--allow-origin", "--data-dir", "--file-paths",
    "--rate-limit", "--slow-log-ms", "--wal-dir",
    "--wal-checkpoint-mb", "--idle-timeout-ms", "--max-conn", "--auth-tries", "--slow-log-file", "--audit-dir", "--tls-cert",
    "--tls-key", "--tls-client-ca", "--tls-ciphers", "--threads", "--wal-sync", NULL };

/* 0: argv[i] is an option the server knows and its value follows; else the message is printed. */
static int option_whole(int argc, char **argv, int i)
{
    int k = 0;
    while (OPTIONS[k] && strcmp(OPTIONS[k], argv[i])) k++;
    if (!OPTIONS[k]) { fprintf(stderr, "error: unknown option '%s' (--help lists them)\n", argv[i]); return 1; }
    if (i + 1 >= argc) { fprintf(stderr, "error: %s needs a value\n", argv[i]); return 1; }
    return 0;
}

/* An IPv4 address in dots, four numbers 0..255 and nothing else, into network order. 0: it is one. */
static int ipv4_of(const char *s, unsigned long *out)
{
    unsigned long v = 0;
    for (int part = 0; part < 4; part++) {
        unsigned n = 0, digits = 0;
        for (; *s >= '0' && *s <= '9' && digits < 3; s++, digits++) n = n * 10 + (unsigned)(*s - '0');
        if (!digits || n > 255 || *s != (part < 3 ? '.' : 0)) return 1;
        v = v << 8 | n;
        s++;
    }
    *out = htonl(v);
    return 0;
}

int main(int argc, char **argv)
{
    char pb[64];
    const char *prog = basename_of(argv[0], pb, sizeof pb);
    if (argc >= 2 && (!strcmp(argv[1], "--help") || !strcmp(argv[1], "-h"))) { usage(prog); return 0; }
    if (argc >= 2 && (!strcmp(argv[1], "--version") || !strcmp(argv[1], "-V"))) {
        printf("%s %s\n", prog, CDB_VERSION);
        return 0;
    }
    if (argc >= 2 && !strcmp(argv[1], "--check-file")) {                    /* a snapshot looked at, not loaded */
        if (argc != 3) { fprintf(stderr, "error: --check-file needs one file\n"); return 1; }
        return snap_check_file(argv[2]);
    }
    if (argc < 2) { usage(prog); return 1; }
    if (strcmp(argv[1], "--cuttledb") && strcmp(argv[1], "--port")) {
        /* 0.9.0 runs any other first argument as an .obin program; this build runs none (its message when the file
         * cannot be opened is 0.9.0's). */
        FILE *f = fopen(argv[1], "rb");
        if (!f) fprintf(stderr, "error: cannot open '%s'\n", argv[1]);
        else { fclose(f); fprintf(stderr, "error: '%s': this build runs no .obin programs\n", argv[1]); }
        return 1;
    }
    int port = argc >= 3 ? atoi(argv[2]) : 7780;
    if (port <= 0 || port > 65535) { fprintf(stderr, "error: invalid port %d (use --port <1..65535>)\n", port); return 1; }
    const char *token = NULL, *wal_dir = NULL, *slow_file = NULL, *audit_dir = NULL, *bind_to = "127.0.0.1";
    const char *data_dir = ".", *file_paths = "data";
    unsigned long addr = 0;
    const char *tls_cert = NULL, *tls_key = NULL, *tls_ca = NULL, *tls_ciphers = NULL;
    int rate = 0, slow = 0, idle = -1, maxc = -1, wal_sync = -1, wal_ival = 0, wal_mb = 0;
    for (int i = 3; i < argc; i++) {
        if (option_whole(argc, argv, i)) return 1;
        const char *f = argv[i];
        if (!strcmp(f, "--auth")) token = argv[++i];
        else if (!strcmp(f, "--bind")) bind_to = argv[++i];
        else if (!strcmp(f, "--data-dir")) data_dir = argv[++i];
        else if (!strcmp(f, "--file-paths")) file_paths = argv[++i];
        else if (!strcmp(f, "--allow-origin")) {
            if (!conn_allow_origin(argv[++i])) {
                fprintf(stderr, "error: --allow-origin '%s': empty, too long, or more than 16 origins\n", argv[i]);
                return 1;
            }
        }
        else if (!strcmp(f, "--rate-limit")) rate = atoi(argv[++i]);
        else if (!strcmp(f, "--slow-log-ms")) slow = atoi(argv[++i]);
        else if (!strcmp(f, "--wal-dir")) wal_dir = argv[++i];
        else if (!strcmp(f, "--wal-checkpoint-mb")) wal_mb = atoi(argv[++i]);
        else if (!strcmp(f, "--idle-timeout-ms")) idle = atoi(argv[++i]);
        else if (!strcmp(f, "--max-conn")) maxc = atoi(argv[++i]);
        else if (!strcmp(f, "--auth-tries")) g_auth_tries = atoi(argv[++i]);
        else if (!strcmp(f, "--slow-log-file")) slow_file = argv[++i];
        else if (!strcmp(f, "--audit-dir")) audit_dir = argv[++i];
        else if (!strcmp(f, "--tls-cert")) tls_cert = argv[++i];
        else if (!strcmp(f, "--tls-key")) tls_key = argv[++i];
        else if (!strcmp(f, "--tls-client-ca")) tls_ca = argv[++i];
        else if (!strcmp(f, "--tls-ciphers")) tls_ciphers = argv[++i];
        else if (!strcmp(f, "--threads")) cdb_set_threads(atoi(argv[++i]));
        else if (!strcmp(f, "--wal-sync")) {                                  /* 0.9's main.c:251-260 */
            const char *m = argv[++i];
            if (!strcmp(m, "always")) wal_sync = 2;
            else if (!strcmp(m, "none")) wal_sync = 0;
            else if (!strncmp(m, "interval=", 9)) { wal_sync = 1; wal_ival = atoi(m + 9); if (wal_ival <= 0) wal_ival = 20; }
        }
    }
    if (token && !*token) { fprintf(stderr, "error: --auth needs a token that is not empty\n"); return 1; }
    if (ipv4_of(bind_to, &addr)) {
        fprintf(stderr, "error: --bind '%s' is not an IPv4 address (as 127.0.0.1; 0.0.0.0 = every interface)\n",
                bind_to);
        return 1;
    }
    if (!strcmp(file_paths, "any")) cdbi_set_data_dir(NULL);                /* 0.9.0: a path as the client gives it */
    else if (strcmp(file_paths, "data")) {
        fprintf(stderr, "error: --file-paths '%s' is neither data nor any\n", file_paths);
        return 1;
    } else {
        struct stat ds;
        if (!*data_dir || stat(data_dir, &ds) || !(ds.st_mode & S_IFDIR)) {
            fprintf(stderr, "error: --data-dir '%s' is not a folder\n", data_dir);
            return 1;
        }
        cdbi_set_data_dir(data_dir);
    }
    if (token) tokens_set_root(token);
    if (rate > 0) g_rate_limit = rate;
    if (slow > 0) g_slow_ms = slow;
    if (idle >= 0) g_idle_ms = idle;
    if (maxc >= 0) g_max_conn = maxc;
    if (slow_file && *slow_file) slow_set_dir(slow_file);
    if (audit_dir && *audit_dir) audit_set_dir(audit_dir);
    if ((tls_cert != NULL) ^ (tls_key != NULL)) {
        fprintf(stderr, "error: --tls-cert and --tls-key must be specified together\n");
        return 1;
    }
    if (tls_cert && tls_key) {
#ifdef CDB_WITH_TLS
        if (cuttledb_set_tls_cert_key(tls_cert, tls_key) != 0) {
            fprintf(stderr, "error: failed to load TLS cert/key from '%s' / '%s'\n"
                            "       See stderr above for the specific parse error.\n", tls_cert, tls_key);
            return 1;
        }
        if (tls_ciphers && cuttledb_tls_set_ciphers(tls_ciphers) != 0) {
            fprintf(stderr, "error: invalid --tls-ciphers list '%s'\n", tls_ciphers);
            return 1;
        }
        if (tls_ca && cuttledb_tls_set_client_ca(tls_ca) != 0) {
            fprintf(stderr, "error: failed to load --tls-client-ca bundle '%s'\n", tls_ca);
            return 1;
        }
#else
        fprintf(stderr, "error: TLS not compiled in. This binary is the default\n"
                        "       CuttleDB build. To enable TLS, rebuild with:\n"
                        "         CDB_WITH_TLS=1 sh host/build.sh\n");
        return 1;
#endif
    }
    (void)tls_ca; (void)tls_ciphers;
    if (cdb_init_mem(ENGINE_IMG, ENGINE_IMG_N, 1)) return 2;
    cdb_set_event_hook(conn_event);
    cdb_set_conn_counter(registry_count);
    int recovered = 0;
    if (wal_dir) {
        cdb_wal_config(wal_dir, wal_sync, wal_ival, wal_mb);
        struct stat st;
        if (!*wal_dir) fprintf(stderr, "warning: --wal-dir '': writes will not be logged\n");
        else if (stat(wal_dir, &st) || !(st.st_mode & S_IFDIR))
            fprintf(stderr, "warning: --wal-dir '%s' is not a directory: a write will stop the server\n", wal_dir);
        recovered = cdb_wal_recover();
        if (recovered < 0) return 1;
    }
    sock_t srv = listener(port, addr);                                      /* said once it is so */
    if (srv == INVALID_SOCKET) {
        fprintf(stderr, "error: cannot listen on %s:%d: is another program using the port?\n", bind_to, port);
        return 1;
    }
    fprintf(stderr, "CuttleDB server listening on %s://%s:%d%s%s%s%s%s%s\n", tls_cert && tls_key ? "tls" : "tcp",
            bind_to, port, token ? " (AUTH)" : "", rate ? " (rate-limited)" : "", maxc > 0 ? " (max-conn)" : "",
            slow ? " (slow-log)" : "", wal_dir ? " (WAL)" : "", audit_dir ? " (AUDIT)" : "");
    if (!token && (ntohl(addr) >> 24) != 127)                               /* Said once, then served */
        fprintf(stderr, "warning: --bind %s with no --auth: any machine that reaches this port commands the "
                        "server\n", bind_to);
    if (recovered > 0) fprintf(stderr, "Recovered %d handle(s) from WAL.\n", recovered);
    return serve(srv);
}
