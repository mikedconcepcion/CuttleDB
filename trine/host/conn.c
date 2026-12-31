/* One connection's loop. 0.9.0's cuttledb_tcp_handle_conn rewritten in its
 * order of checks: read a line (or a WebSocket frame), HTTP, the empty line, the
 * rate limit, PING, AUTH, HELLO, the gate, TOKEN, AUDIT, SUB, UNSUB, else the engine; then the audit line, the
 * counters, the slow log and the send rule.
 * Nothing that can wait for a client is sent from inside the store's lock. A push never waits (push,
 * below); a reply the engine makes is held and sent when its call has returned (hold, release_held). */
#include "srv.h"
#include "cdb.h"
#include <stdlib.h>
#include <string.h>
#ifndef _WIN32
#include <poll.h>
#include <time.h>
#include <sys/socket.h>
#endif

/* ---- the socket, plain or TLS (0.9's sock_recv_n / sock_send_n) -------------------------------------------- */
/* On Windows a connection that subscribes has its socket made non-blocking (layer_verb, SUB): a push then costs
 * one call, which says by itself that the socket is full. So a read and a send that may wait do their waiting
 * here, in slices of a second, and see within one that the connection was dropped (its socket shut down). On
 * Linux the sockets stay blocking: a send is told not to wait call by call. */
int sock_raw_recv(sock_t fd, char *buf, int len)
{
#ifdef _WIN32
    for (uint64_t t0 = 0;;) {
        int k = recv(fd, buf, len, 0);
        if (k != SOCKET_ERROR || WSAGetLastError() != WSAEWOULDBLOCK) return k;
        if (!t0) t0 = now_ms();
        if (g_idle_ms > 0 && now_ms() - t0 >= (uint64_t)g_idle_ms) return -1;      /* --idle-timeout-ms */
        fd_set r;
        FD_ZERO(&r); FD_SET(fd, &r);
        struct timeval tv = { 1, 0 };
        if (select(0, &r, NULL, NULL, &tv) < 0) return -1;
    }
#else
    return (int)recv(fd, buf, (size_t)len, 0);
#endif
}
static int sock_recv_n(Conn *c, char *buf, int len)
{
    cdb_thread_idle();                          /* While this thread waits, its VM serves another's line */
    if (c->tls) return cuttledb_tls_recv(c->tls, buf, len);
    return sock_raw_recv(c->fd, buf, len);
}
/* One send on the socket itself; how many bytes went, <= 0 for none. SEND_NOW does not wait (the socket is
 * non-blocking on Windows, the send is told so on Linux); SEND_PROGRESS gives the client a second to make room,
 * for at most 64 KiB at a time. */
int sock_raw_send(sock_t fd, const char *buf, int len, int mode)
{
#ifdef _WIN32
    for (;;) {
        if (mode == SEND_PROGRESS && len > 65536) len = 65536;
        int k = send(fd, buf, len, 0);
        if (k != SOCKET_ERROR || WSAGetLastError() != WSAEWOULDBLOCK) return k;
        if (mode == SEND_NOW) return 0;
        fd_set w;
        FD_ZERO(&w); FD_SET(fd, &w);
        struct timeval tv = { 1, 0 };
        int ready = select(0, NULL, &w, NULL, &tv);
        if (ready < 0 || (ready == 0 && mode == SEND_PROGRESS)) return 0;
    }
#else
    if (mode == SEND_PROGRESS) {
        struct pollfd p = { fd, POLLOUT, 0 };
        if (poll(&p, 1, 1000) <= 0) return 0;
    }
    return (int)send(fd, buf, (size_t)len, mode == SEND_WAIT ? 0 : MSG_DONTWAIT);
#endif
}
/* All n bytes, or 0. The caller holds c->wlock. */
static int send_mode(Conn *c, const char *s, int n, int mode)
{
    if (c->tls) return cuttledb_tls_send(c->tls, s, n, mode) == n;
    for (int sent = 0; sent < n; ) {
        int k = sock_raw_send(c->fd, s + sent, n - sent, mode);
        if (k <= 0) return 0;
        sent += k;
        if (mode == SEND_NOW && sent < n) return 0;
    }
    return 1;
}
static int send_all(Conn *c, const char *s, int n) { return send_mode(c, s, n, SEND_WAIT); }

/* ---- the send lock, and the pushes kept while it was held ------------------------------------- */
static int frame_head(uint8_t *hdr, int n, int op);
/* The connection is given up: its socket is shut down, so its own thread's next read or send fails and it ends
 * the connection as it ends any other. The caller holds c->qlock. */
static void drop(Conn *c, const char *why)
{
    if (c->dead) return;
    c->dead = 1;
#ifdef _WIN32
    shutdown(c->fd, SD_BOTH);
#else
    shutdown(c->fd, SHUT_RDWR);
#endif
    fprintf(stderr, "cuttledb: a connection was closed: %s\n", why);
}
/* Difference 76: between two pieces of one reply the lock is kept (mid), so no push lands inside a reply. */
void conn_take(Conn *c) { if (!c->mid) wlock_take(&c->wlock); }
/* The lock is given back when no push is waiting: one that came while it was held was kept, and is sent here,
 * in its order. A pushing thread adds to the queue only under qlock and only when it could not take wlock, and
 * wlock is let go here under qlock, so a push never finds the lock free and the queue not empty. */
void conn_give(Conn *c)
{
    if (c->mid) return;
    for (;;) {
        wlock_take(&c->qlock);
        char *b = NULL;
        int n = c->pq_n;
        if (n > 0 && !c->dead && !(b = malloc((size_t)n))) drop(c, "no memory for its pushes");
        if (!b) {
            c->pq_n = 0;
            wlock_give(&c->wlock);
            wlock_give(&c->qlock);
            return;
        }
        memcpy(b, c->pq, (size_t)n);
        c->pq_n = 0;
        wlock_give(&c->qlock);
        int ok = 1;
        if (!c->is_websocket) ok = send_all(c, b, n);
        else for (int at = 0; at < n && ok; ) {                 /* a frame an event, as when it is sent at once */
            int e = at;
            while (e < n && b[e] != '\n') e++;
            if (e < n) e++;
            uint8_t hdr[14];
            int hl = frame_head(hdr, e - at, 1);
            ok = send_all(c, (const char *)hdr, hl) && send_all(c, b + at, e - at);
            at = e;
        }
        free(b);
        if (!ok) { wlock_take(&c->qlock); drop(c, "its pushes could not be sent"); wlock_give(&c->qlock); }
    }
}
/* One event for connection k, from the thread that made the change: inside the store's lock and the registry's,
 * so it never waits. 0.9.0 sent it with a blocking send: one subscriber that stopped reading
 * stopped every client of the server. */
static void push(Conn *k, const char *msg, int n)
{
    wlock_take(&k->qlock);
    if (!k->dead) {
        int mine = wlock_try(&k->wlock);
        if (mine && k->mid) { wlock_give(&k->wlock); mine = 0; }    /* our own, taken twice (Windows): it waits too */
        if (mine) {                                     /* its thread is not sending: the queue is empty */
            char f[14 + 96];
            int fn = 0;
            if (k->is_websocket) fn = frame_head((uint8_t *)f, n, 1);
            memcpy(f + fn, msg, (size_t)n);
            int ok = send_mode(k, f, fn + n, SEND_NOW);
            wlock_give(&k->wlock);
            if (!ok) drop(k, "a subscriber that did not read what was pushed to it");
        } else if (k->pq_n + n > PUSHQ_CAP) {
            drop(k, "a subscriber that kept its own reply waiting past 1 MiB of pushes");
        } else {
            if (k->pq_n + n > k->pq_cap) {
                int cap = k->pq_cap ? 2 * k->pq_cap : 4096;
                while (cap < k->pq_n + n) cap *= 2;
                char *m = realloc(k->pq, (size_t)cap);
                if (m) { k->pq = m; k->pq_cap = cap; }
            }
            if (k->pq_n + n > k->pq_cap) drop(k, "no memory for its pushes");
            else { memcpy(k->pq + k->pq_n, msg, (size_t)n); k->pq_n += n; }
        }
    }
    wlock_give(&k->qlock);
}

/* ---- reading: one recv refills the buffer only when it is used up ----------------------------------------- */
static int fill(Conn *c)
{
    int n = sock_recv_n(c, c->recv_buf, RECV_CAP);
    if (n <= 0) return 0;
    c->recv_len = n; c->recv_off = 0;
    return 1;
}
static int fill_more(Conn *c)                   /* appends, for a frame split across reads */
{
    if (c->recv_off > 0) {
        int rem = c->recv_len - c->recv_off;
        if (rem > 0) memmove(c->recv_buf, c->recv_buf + c->recv_off, (size_t)rem);
        c->recv_len = rem; c->recv_off = 0;
    }
    int room = RECV_CAP - c->recv_len;
    if (room <= 0) return 0;
    int n = sock_recv_n(c, c->recv_buf + c->recv_len, room);
    if (n <= 0) return 0;
    c->recv_len += n;
    return 1;
}

/* ---- WebSocket frames (0.9's ws_send_frame_op and ws_read_frame) ------------------------------------------ */
#define MORE 0x10                               /* with an op: the message goes on in the next frame */
static int frame_head(uint8_t *hdr, int n, int op)   /* a frame's header for n bytes of payload; its length */
{
    int hl = 0;
    hdr[hl++] = (uint8_t)((op & MORE ? 0 : 0x80) | (op & 0x0F));
    if (n < 126) hdr[hl++] = (uint8_t)n;
    else if (n <= 0xFFFF) { hdr[hl++] = 126; hdr[hl++] = (uint8_t)(n >> 8); hdr[hl++] = (uint8_t)(n & 0xFF); }
    else { hdr[hl++] = 127; for (int i = 7; i >= 0; i--) hdr[hl++] = (uint8_t)(((uint64_t)n >> (i * 8)) & 0xFF); }
    return hl;
}
static int ws_send_frame_op(Conn *c, const char *payload, int n, int op, int mode)   /* the caller holds wlock */
{
    uint8_t hdr[14];
    int hl = frame_head(hdr, n, op);
    if (!send_mode(c, (const char *)hdr, hl, mode)) return 0;
    return n <= 0 || send_mode(c, payload, n, mode);
}
static int ws_read_frame(Conn *c, char *out, int outcap)
{
    for (;;) {
        while (c->recv_len - c->recv_off < 2) if (!fill_more(c)) return -1;
        uint8_t h0 = (uint8_t)c->recv_buf[c->recv_off], h1 = (uint8_t)c->recv_buf[c->recv_off + 1];
        int fin = (h0 & 0x80) != 0, op = h0 & 0x0F, masked = (h1 & 0x80) != 0;
        uint64_t plen = h1 & 0x7F;
        int hl = 2 + (plen == 126 ? 2 : plen == 127 ? 8 : 0) + (masked ? 4 : 0);
        while (c->recv_len - c->recv_off < hl) if (!fill_more(c)) return -1;
        const uint8_t *hp = (const uint8_t *)c->recv_buf + c->recv_off + 2;
        if (plen == 126) { plen = ((uint64_t)hp[0] << 8) | hp[1]; hp += 2; }
        else if (plen == 127) { plen = 0; for (int i = 0; i < 8; i++) plen = (plen << 8) | hp[i]; hp += 8; }
        uint8_t mask[4] = {0};
        if (masked) { memcpy(mask, hp, 4); hp += 4; }
        c->recv_off += hl;
        if (plen > (uint64_t)(RECV_CAP - 2)) return -1;
        while ((uint64_t)(c->recv_len - c->recv_off) < plen) if (!fill_more(c)) return -1;
        if (plen >= (uint64_t)outcap) return -1;
        for (uint64_t i = 0; i < plen; i++) {
            char b = c->recv_buf[c->recv_off + (int)i];
            if (masked) b = (char)(b ^ mask[i & 3]);
            out[i] = b;
        }
        out[plen] = 0;
        c->recv_off += (int)plen;
        if (op == 0x8) return -1;
        if (op == 0x9) {                        /* the pong takes the lock a push takes */
            conn_take(c);
            ws_send_frame_op(c, out, (int)plen, 0xA, SEND_WAIT);
            conn_give(c);
            continue;
        }
        if (op == 0xA) continue;
        if (op != 0x1 && op != 0x2) return -1;
        if (!fin) return -1;
        return (int)plen;
    }
}

/* A line: LF ends it, every CR is dropped, past cap-1 bytes it is cut; a partial line at EOF is not one. */
static int readline(Conn *c, char *out, int cap)
{
    if (c->is_websocket) return ws_read_frame(c, out, cap);
    int pos = 0;
    for (;;) {
        if (c->recv_off >= c->recv_len && !fill(c)) return -1;
        char ch = c->recv_buf[c->recv_off++];
        if (ch == '\n') break;
        if (ch == '\r') continue;
        if (pos < cap - 1) out[pos++] = ch;
    }
    out[pos] = 0;
    return pos;
}

/* The origins an upgrade may name. A browser names the page's site in `Origin` and
 * lets any page open a WebSocket to any address, this machine included; a program sends no such header. */
#define ORIGIN_MAX 16
#define ORIGIN_LEN 256
static char g_origins[ORIGIN_MAX][ORIGIN_LEN];
static int g_norigins, g_origin_any;

int conn_allow_origin(const char *origin)
{
    size_t n = strlen(origin);
    if (!strcmp(origin, "any")) { g_origin_any = 1; return 1; }
    if (!n || n >= ORIGIN_LEN || g_norigins >= ORIGIN_MAX) return 0;
    memcpy(g_origins[g_norigins++], origin, n + 1);
    return 1;
}

/* hdr starts with the header name `needle` (lower case, its colon included), letters compared without case. */
static int header_is(const char *hdr, int n, const char *needle)
{
    size_t k = strlen(needle);
    if ((size_t)n < k) return 0;
    for (size_t i = 0; i < k; i++) {
        char a = hdr[i];
        if (a >= 'A' && a <= 'Z') a = (char)(a + 32);
        if (a != needle[i]) return 0;
    }
    return 1;
}

static int origin_listed(const char *o)
{
    if (g_origin_any) return 1;
    for (int k = 0; k < g_norigins; k++) {
        const char *a = g_origins[k], *b = o;
        for (; *a && *b; a++, b++)
            if ((*a >= 'A' && *a <= 'Z' ? *a + 32 : *a) != (*b >= 'A' && *b <= 'Z' ? *b + 32 : *b)) break;
        if (!*a && !*b) return 1;
    }
    return 0;
}

static int ws_handshake(Conn *c)
{
    char key[128] = {0}, hdr[1024], origin[ORIGIN_LEN] = {0};
    static const char needle[] = "sec-websocket-key:";
    int named = 0;                                  /* an Origin header was sent */
    for (int safety = 0; safety < 64; safety++) {
        int n = readline(c, hdr, sizeof hdr);
        if (n < 0) return 0;
        if (n == 0) break;
        if (header_is(hdr, n, "origin:")) {
            const char *v = hdr + 7;
            while (*v == ' ' || *v == '\t') v++;
            size_t on = strlen(v);
            while (on && (v[on - 1] == ' ' || v[on - 1] == '\t')) on--;
            named = 1;
            if (on >= sizeof origin) origin[0] = 0;  /* longer than any listed one: it matches none */
            else { memcpy(origin, v, on); origin[on] = 0; }
        }
        int match = header_is(hdr, n, needle);
        if (match) {
            const char *v = hdr + sizeof needle - 1;
            while (*v == ' ' || *v == '\t') v++;
            size_t kn = strlen(v);              /* the first 127 bytes, as 0.9's strncpy keeps */
            if (kn > sizeof key - 1) kn = sizeof key - 1;
            memcpy(key, v, kn); key[kn] = 0;
        }
    }
    if (!key[0]) return 0;
    if (named && !origin_listed(origin)) {
        static const char no[] = "HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain; charset=utf-8\r\n"
                                 "Content-Length: 40\r\nConnection: close\r\n\r\n"
                                 "origin not allowed (see --allow-origin)\n";
        conn_take(c);
        (void)send_all(c, no, (int)sizeof no - 1);
        conn_give(c);
        return 0;
    }
    char accept[40], resp[256];
    if (ws_accept_key(key, accept) < 0) return 0;
    int rn = snprintf(resp, sizeof resp, "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                      "Connection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n", accept);
    conn_take(c);
    int sent = send_all(c, resp, rn);
    conn_give(c);
    if (!sent) return 0;
    wlock_take(&c->qlock);                      /* a push reads it under this lock */
    c->is_websocket = 1;
    wlock_give(&c->qlock);
    return 1;
}

/* ---- the reply queue and the send rule (0.9's tcph_queue / tcph_flush) ------------------------------------- */
/* One send; on a WebSocket one frame. A piece without a line end at its end is a part of a reply: the frames up to
 * that end are one message (a browser closes on a text message that ends inside a character), and the lock is kept. */
static void send_piece(Conn *c, const char *s, int n, int mode)
{
    int more = s[n - 1] != '\n';
    conn_take(c);
    int op = (c->mid ? 0 : 1) | (more ? MORE : 0);
    int ok = c->is_websocket ? ws_send_frame_op(c, s, n, op, mode) : send_mode(c, s, n, mode);
    c->mid = ok && more;
    conn_give(c);
    if (!ok && mode == SEND_PROGRESS) {
        wlock_take(&c->qlock);
        drop(c, "a client that took nothing of a reply past 64 MiB for a second");
        wlock_give(&c->qlock);
    }
}
/* A reply the engine makes is kept while its call runs: the call holds the store's lock, and a
 * send from inside it waited for the client with every writer behind it. A piece is kept as its length and its
 * bytes, so that what is sent afterwards is piece for piece what was sent before (on a WebSocket, frame for
 * frame). 0: no room (HOLD_CAP, or memory). */
static int hold(Conn *c, const char *s, int n)
{
    if ((int64_t)c->held_n + n + (int)sizeof n > HOLD_CAP) return 0;
    if (c->held_n + n + (int)sizeof n > c->held_cap) {
        int cap = c->held_cap ? c->held_cap : 1 << 17;
        while (cap < c->held_n + n + (int)sizeof n) cap *= 2;
        char *m = realloc(c->held, (size_t)cap);
        if (!m) return 0;
        c->held = m; c->held_cap = cap;
    }
    memcpy(c->held + c->held_n, &n, sizeof n);
    memcpy(c->held + c->held_n + sizeof n, s, (size_t)n);
    c->held_n += n + (int)sizeof n;
    return 1;
}
static void release_held(Conn *c, int mode)
{
    for (int at = 0; at < c->held_n; ) {
        int n;
        memcpy(&n, c->held + at, sizeof n);
        send_piece(c, c->held + at + sizeof n, n, mode);
        at += n + (int)sizeof n;
    }
    c->held_n = 0;
    if (c->held_cap > (1 << 20)) { free(c->held); c->held = NULL; c->held_cap = 0; }
}
static void put(Conn *c, const char *s, int n)  /* one send; on a WebSocket one frame */
{
    if (n <= 0) return;
    if (c->in_engine) {
        if (hold(c, s, n)) return;
        release_held(c, SEND_PROGRESS);         /* one reply past HOLD_CAP: from inside the lock, as it always */
        send_piece(c, s, n, SEND_PROGRESS);     /* was, but a client that takes nothing for a second is cut off */
        return;
    }
    send_piece(c, s, n, SEND_WAIT);
}
static void queue(Conn *c, const char *s, int n)
{
    if (c->out_n + n > OUT_CAP) { put(c, c->out_buf, c->out_n); c->out_n = 0; }
    if (n > OUT_CAP) { put(c, s, n); return; }
    memcpy(c->out_buf + c->out_n, s, (size_t)n);
    c->out_n += n;
}
void conn_end(Conn *c) { if (c->mid) { c->mid = 0; conn_give(c); } }
static void flush(Conn *c)
{
    put(c, c->out_buf, c->out_n);
    c->out_n = 0;
    if (c->mid) {                               /* a reply cut without its line end (0.9's, past 64 KiB): it ends */
        if (c->is_websocket) (void)ws_send_frame_op(c, "", 0, 0, SEND_WAIT);
        conn_end(c);
    }
}
static void sink(void *ctx, const char *bytes, int n) { queue((Conn *)ctx, bytes, n); }
#define Q(c, lit) queue(c, lit, (int)sizeof lit - 1)

/* ---- pushes: inside the changing call, before its reply is queued (0.9's broadcast_event) ------------------ */
static void broadcast(int hid, int tid, long long row, int op)
{
    static const char *const NAME[4] = {"?", "INS", "DEL", "UPD"};
    char msg[64];
    if (!registry_subs()) return;               /* No one is subscribed to anything */
    int n = snprintf(msg, sizeof msg, ">EVT %d %d %d %s\r\n", hid, tid, (int)row, NAME[op & 3]);
    registry_lock();
    for (int i = 0, slots = registry_slots(); i < slots; i++) {
        Conn *k = registry_at(i);
        if (!k) continue;
        for (int s = 0; s < k->sub_count; s++) {
            if (k->sub_hid[s] != hid || k->sub_tid[s] != tid) continue;
            push(k, msg, n);
            break;
        }
    }
    registry_unlock();
}
void conn_event(int hid, int tid, long long row, int op) { broadcast(hid, tid, row, op); }

/* tcph_parse_int: an optional '-' and digits; *err when there are none. Wraps as 0.9's int does. */
static int parse_int(const char **p, int *err)
{
    const char *s = *p;
    unsigned v = 0;
    int any = 0, neg = 0;
    if (*s == '-') { neg = 1; s++; }
    while (*s >= '0' && *s <= '9') { v = v * 10u + (unsigned)(*s - '0'); s++; any = 1; }
    *p = s;
    *err = !any;
    return neg ? (int)(0u - v) : (int)v;
}
static int sub_args(const char *p, int *hid, int *tid)
{
    int err;
    *hid = parse_int(&p, &err);
    if (err) return 0;
    if (*p == ' ') p++;
    *tid = parse_int(&p, &err);
    return !err;
}

static int http(Conn *c, const char *line, int n)
{
    char resp[256];
    if (n >= 14 && !memcmp(line, "GET /health ", 12)) {
        int rn = snprintf(resp, sizeof resp, "HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
                          "Content-Length: %d\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n%s", 12,
                          "CuttleDB OK\n");
        conn_take(c);
        (void)send_all(c, resp, rn);
        conn_give(c);
        return -1;
    }
    if (n >= 15 && !memcmp(line, "GET /metrics ", 13)) {
        char body[2048];
        int bn = metrics_format(body, sizeof body);
        int rn = snprintf(resp, sizeof resp, "HTTP/1.1 200 OK\r\nContent-Type: text/plain; version=0.0.4; "
                          "charset=utf-8\r\nContent-Length: %d\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n", bn);
        conn_take(c);
        (void)(send_all(c, resp, rn) && send_all(c, body, bn));
        conn_give(c);
        return -1;
    }
    return ws_handshake(c) ? 0 : -1;
}

/* The connection-layer verbs past the gate; 0 when the line is the engine's. */
static int layer_verb(Conn *c, const char *line, int n)
{
    char buf[DIR_LEN + 160];
    int root = !strcmp(c->token_id, "root");
    if (n >= 10 && !memcmp(line, "TOKEN ADD ", 10)) {
        if (!root) { Q(c, "-ERR root_required\r\n"); return 1; }
        const char *p = line + 10, *ls = p;
        while (*p && *p != ' ') p++;
        if (*p != ' ' || p == ls) { Q(c, "-ERR bad\r\n"); return 1; }
        char label[TOKEN_LABEL_LEN], id[TOKEN_ID_LEN] = {0};
        int ll = (int)(p - ls);
        if (ll >= (int)sizeof label) ll = (int)sizeof label - 1;
        memcpy(label, ls, (size_t)ll); label[ll] = 0;
        if (!*++p) { Q(c, "-ERR bad\r\n"); return 1; }
        if (tokens_add(label, p, id, sizeof id)) { Q(c, "-ERR token_add_failed\r\n"); return 1; }
        queue(c, buf, snprintf(buf, sizeof buf, "+OK %s\r\n", id));
        return 1;
    }
    if (n == 10 && !memcmp(line, "TOKEN LIST", 10)) {
        if (!root) { Q(c, "-ERR root_required\r\n"); return 1; }
        char *list = malloc(OUT_CAP);
        if (!list) { Q(c, "-ERR bad\r\n"); return 1; }
        queue(c, list, tokens_list(list, OUT_CAP));
        free(list);
        return 1;
    }
    if (n == 5 && !memcmp(line, "AUDIT", 5)) {
        if (!root) { Q(c, "-ERR root_required\r\n"); return 1; }
        char path[DIR_LEN + 64];
        if (!audit_path(path, sizeof path)) { Q(c, "-ERR audit_disabled\r\n"); return 1; }
        queue(c, buf, snprintf(buf, sizeof buf, "+OK %s\r\n", path));
        return 1;
    }
    if (n >= 13 && !memcmp(line, "TOKEN REVOKE ", 13)) {
        if (!root) { Q(c, "-ERR root_required\r\n"); return 1; }
        if (!line[13]) { Q(c, "-ERR bad\r\n"); return 1; }
        if (tokens_revoke(line + 13)) { Q(c, "-ERR not_found\r\n"); return 1; }
        Q(c, "+OK\r\n");
        return 1;
    }
    int hid, tid;
    if (n >= 4 && !memcmp(line, "SUB ", 4)) {
        if (!sub_args(line + 4, &hid, &tid) || c->sub_count >= SUBS_PER_CONN) { Q(c, "-ERR bad\r\n"); return 1; }
        for (int i = 0; i < c->sub_count; i++)
            if (c->sub_hid[i] == hid && c->sub_tid[i] == tid) { Q(c, "+OK already\r\n"); return 1; }
#ifdef _WIN32
        if (c->sub_count == 0) {                /* Room to fall behind in (Linux grows its own; a
                                                   size asked for there would stop that at a lower one), and a
                                                   socket that says it is full and does not wait (sock_raw_send) */
            int room = PUSHQ_CAP;
            u_long on = 1;
            setsockopt(c->fd, SOL_SOCKET, SO_SNDBUF, (const char *)&room, sizeof room);
            ioctlsocket(c->fd, FIONBIO, &on);
        }
#endif
        registry_lock();
        c->sub_hid[c->sub_count] = hid; c->sub_tid[c->sub_count] = tid; c->sub_count++;
        registry_subs_add(1);                   /* Before the reply, so the next event counts this one */
        registry_unlock();
        queue(c, buf, snprintf(buf, sizeof buf, "+OK subscribed %d %d\r\n", hid, tid));
        return 1;
    }
    if (n >= 6 && !memcmp(line, "UNSUB ", 6)) {
        if (!sub_args(line + 6, &hid, &tid)) { Q(c, "-ERR bad\r\n"); return 1; }
        int found = 0;
        registry_lock();
        for (int i = 0; i < c->sub_count && !found; i++) {
            if (c->sub_hid[i] != hid || c->sub_tid[i] != tid) continue;
            int last = --c->sub_count;
            c->sub_hid[i] = c->sub_hid[last]; c->sub_tid[i] = c->sub_tid[last];
            registry_subs_add(-1);
            found = 1;
        }
        registry_unlock();
        if (found) Q(c, "+OK unsubscribed\r\n"); else Q(c, "+OK not subscribed\r\n");
        return 1;
    }
    return 0;
}

/* One line, as 0.9's cuttledb_tcp_handle_conn: 0 to go on, -1 to close. */
int conn_serve_one(Conn *c)
{
    char *line = c->line;
    int n = readline(c, line, RECV_CAP), bye = 0;
    if (n < 0) return -1;
    if (!c->is_websocket && n >= 9 && (!memcmp(line + n - 9, " HTTP/1.1", 9) || !memcmp(line + n - 9, " HTTP/1.0", 9)))
        return http(c, line, n);
    uint64_t t0 = g_slow_ms > 0 ? now_ms() : 0;
    if (n == 0) { Q(c, "-ERR empty\r\n"); goto done; }
    if (g_rate_limit > 0) {
        uint64_t now = now_ms();
        if (now - c->window_start_ms >= 1000) { c->window_start_ms = now; c->count_in_window = 0; }
        if (++c->count_in_window > g_rate_limit) { Q(c, "-ERR rate limit\r\n"); goto done; }
    }
    if (n == 4 && !memcmp(line, "PING", 4)) { Q(c, "+OK PONG\r\n"); goto done; }
    if (n >= 5 && !memcmp(line, "AUTH ", 5)) {
        char id[TOKEN_ID_LEN];
        if (tokens_match(line + 5, id)) {
            c->authenticated = 1;
            memcpy(c->token_id, id, sizeof id);
            Q(c, "+OK authenticated\r\n");
        } else {
            /* Difference 63: a wrong AUTH costs half a second, in this thread and under no lock,
             * and the fifth (--auth-tries) closes the connection. 0.9.0 answered 2.9 million wrong ones a
             * second; --auth-tries 0 is that again. */
            if (g_auth_tries > 0) {
#ifdef _WIN32
                Sleep(500);
#else
                struct timespec nap = { 0, 500 * 1000 * 1000 };
                nanosleep(&nap, NULL);
#endif
                if (++c->auth_bad >= g_auth_tries) bye = 1;
            }
            Q(c, "-ERR auth failed\r\n");
        }
        goto done;
    }
    if (n >= 5 && !memcmp(line, "HELLO", 5) && (line[5] == 0 || line[5] == ' ')) {
        char buf[128];
        queue(c, buf, snprintf(buf, sizeof buf, "+OK cuttledb %s proto %d%s\r\n", CDB_VERSION, PROTO_VERSION,
                               g_auth_token[0] ? " auth_required" : ""));
        goto done;
    }
    if (!c->authenticated) { Q(c, "-ERR auth required\r\n"); goto done; }
    if (!layer_verb(c, line, n)) {
        c->in_engine = 1;
        cdb_exec_stream(line, n, sink, c);
        c->in_engine = 0;
        release_held(c, SEND_WAIT);
    }
    if (cdb_wal_dead()) {                       /* The reply sent, the server stops */
        flush(c);
        fprintf(stderr, "cuttledb: a write did not reach the write-ahead log: stopping (exit 74)\n");
        exit(74);
    }
done:;
    /* The audit's ok and the error counter read the first byte of the unsent queue, each its own way (0.9). */
    int aok = !(c->out_n > 0 && c->out_buf[0] != '+');
    int mok = c->out_n > 0 && c->out_buf[0] == '+';
    audit_event(c, line, n, aok);
    counters_command(mok);
    if (g_slow_ms > 0) {
        uint64_t elapsed = now_ms() - t0;
        if ((int)elapsed >= g_slow_ms) slow_event(c, line, n, elapsed);
    }
    if (c->recv_off >= c->recv_len) flush(c);
    if (bye) { flush(c); return -1; }
    return 0;
}
