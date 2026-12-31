/* The engine compiled beside the first lines (cdb_compile_late), used as another program would (lib_check.sh, L7):
 *   late-test --same DIR     one thread's lines, without the setting, with it from the first moment, and with it once
 *                            the engine is there: the same replies; how many lines ran interpreted and compiled
 *   late-test --threads DIR  four threads that begin before the engine is there, each on its own database
 *   late-test --free         200 times: begin, ask, let go while the engine is still being compiled
 *   late-test --leave        begin, ask, and end the program at once
 *   late-test --large DIR    a snapshot of more than 16 MB waits for the engine, smaller ones do not; all are right
 *   late-test --time         ms from cdb_init to the first reply, and what a GET costs once the engine is there */
#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L          /* nanosleep and clock_gettime, which -std=c11 hides */
#endif
#include "cdb.h"
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
static void nap(int ms) { Sleep((DWORD)ms); }
static double now(void)
{
    LARGE_INTEGER f, t;
    QueryPerformanceFrequency(&f); QueryPerformanceCounter(&t);
    return (double)t.QuadPart * 1000 / (double)f.QuadPart;
}
#else
#include <time.h>
static void nap(int ms) { struct timespec t = { ms / 1000, ms % 1000 * 1000000L }; nanosleep(&t, NULL); }
static double now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec * 1e3 + (double)t.tv_nsec / 1e6;
}
#endif

typedef struct { char *b; size_t n, cap; int interpreted, compiled; } Said;

static const char *ask(Said *s, const char *line, int keep)
{
    static _Thread_local char out[1 << 17];
    int r = cdb_exec_line(line, out, (int)sizeof out - 1);
    size_t n = r > 0 ? (size_t)r : 0;
    out[n] = 0;
    if (cdb_compiled()) s->compiled++; else s->interpreted++;
    if (!keep) return out;
    if (s->n + n > s->cap) {
        s->cap = 2 * s->cap + n + 4096;
        s->b = realloc(s->b, s->cap);
        if (!s->b) { fprintf(stderr, "late-test: no memory\n"); exit(3); }
    }
    memcpy(s->b + s->n, out, n); s->n += n;
    return out;
}

/* Rows, an index, vectors, transactions taken back and kept, SQL, a file written and read. A database's number is
 * not kept: it differs from thread to thread. */
static void session(Said *s, const char *dir, int who, int rows)
{
    char q[600];
    unsigned x = 12345u + (unsigned)who;
    memset(s, 0, sizeof *s);
    int h = atoi(ask(s, "OPEN", 0) + 4);
#define ASK(...) (snprintf(q, sizeof q, __VA_ARGS__), ask(s, q, 1))
    ASK("CREATE %d t a:0,b:0,s:2", h);
    ASK("CREATE %d v e:3:3,n:0", h);
    ASK("INDEX %d 0 0", h);
    for (int i = 0; i < rows; i++) {
        x = x * 1103515245u + 12345u;
        ASK("INSERT %d 0 %d,%u,word%d some text %u", h, i, x >> 16 & 1023, i % 7, x >> 20 & 63);
        if (i % 4 == 0) ASK("INSERT %d 1 %u|%u|%u,%d", h, x >> 5 & 15, x >> 9 & 15, x >> 13 & 15, i);
        if (i % 16 == 5) ASK("FIND %d 0 0 %d", h, i / 2);
        if (i % 32 == 9) ASK("SQL %d SELECT b, COUNT(*), SUM(a) FROM t WHERE a > %d GROUP BY b ORDER BY b", h, i / 3);
        if (i % 32 == 17) ASK("KNN %d 1 0 5 3|%d|7", h, i % 11);
        if (i % 64 == 21) {
            ask(s, "BEGIN", 1);
            ASK("INSERT %d 0 %d,1,taken back", h, 100000 + i);
            ASK("SQL %d UPDATE t SET b = b + 1 WHERE a < 20", h);
            ASK("COUNT %d 0", h);
            ask(s, i % 128 == 21 ? "ROLLBACK" : "COMMIT", 1);
            ASK("SQL %d SELECT SUM(b), COUNT(*) FROM t", h);
        }
    }
    ASK("SAVE %d %s/late%d.snap", h, dir, who);
    snprintf(q, sizeof q, "LOAD %s/late%d.snap", dir, who);
    int l = atoi(ask(s, q, 0) + 4);
    ASK("SQL %d SELECT a, b, s FROM t WHERE b < 200 ORDER BY b, a", l);
    ASK("GET %d 0 %d", l, rows - 1);
}

typedef struct { Said said; const char *dir; int who, rows; } Work;
static void *work(void *a) { Work *w = a; session(&w->said, w->dir, w->who, w->rows); cdb_thread_done(); return NULL; }

static int pinged(void)
{
    char out[64];
    int n = cdb_exec_line("PING", out, (int)sizeof out);
    return n == 10 && !memcmp(out, "+OK PONG\r\n", 10);
}
static int start(int late) { cdb_compile_late(late); return cdb_init_builtin(1); }
static const char *same(const Said *a, const Said *b)
{
    return a->n == b->n && a->n && !memcmp(a->b, b->b, a->n) ? "same" : "DIFFER";
}
static const char *how(const Said *s)
{
    return s->interpreted && s->compiled ? "both" : s->compiled ? "compiled" : "interpreted";
}

static int one_thread(const char *dir)      /* "same same compiled both compiled" */
{
    Said s[3];
    for (int i = 0; i < 3; i++) {
        if (start(i > 0)) return 2;
        if (i == 2) nap(300);
        session(&s[i], dir, 0, 3000);
        cdb_free();
    }
    printf("%s %s %s %s %s\n", same(&s[0], &s[1]), same(&s[0], &s[2]), how(&s[0]), how(&s[1]), how(&s[2]));
    fprintf(stderr, "%d bytes of replies; begun at once: %d lines interpreted, %d compiled; begun later: %d, %d\n",
            (int)s[0].n, s[1].interpreted, s[1].compiled, s[2].interpreted, s[2].compiled);
    return 0;
}

static int by_cost(const void *a, const void *b)
{
    double x = *(const double *)a, y = *(const double *)b;
    return x < y ? -1 : x > y;
}

/* 1,000 rows take a thread several times as long as the engine takes to compile, on a slow computer too: with 200 all
 * the threads could be done before it was there. */
#define NT 4
static int four_threads(const char *dir)    /* "same both", the second for the threads together */
{
    static Work w[2][NT];
    const char *verdict = "same";
    int in = 0, co = 0;
    for (int round = 0; round < 12; round++) {
        for (int late = 0; late < 2; late++) {
            pthread_t th[NT];
            if (start(late)) return 2;
            for (int t = 0; t < NT; t++) {
                w[late][t] = (Work){ .dir = dir, .who = t + 1, .rows = 1000 };
                if (pthread_create(&th[t], NULL, work, &w[late][t])) return 2;
            }
            for (int t = 0; t < NT; t++) pthread_join(th[t], NULL);
            cdb_free();
        }
        for (int t = 0; t < NT; t++) {
            if (strcmp(same(&w[0][t].said, &w[1][t].said), "same")) verdict = "DIFFER";
            in += w[1][t].said.interpreted; co += w[1][t].said.compiled;
            free(w[0][t].said.b); free(w[1][t].said.b);
        }
    }
    printf("%s %s\n", verdict, in && co ? "both" : in ? "interpreted" : "compiled");
    fprintf(stderr, "12 rounds of %d threads: %d lines interpreted, %d compiled\n", NT, in, co);
    return 0;
}

static int times(void)
{
    enum { N = 21 };
    double first[2][N], later[2][N];
    char out[256];
    for (int i = 0; i < 2 * N; i++) {
        int late = i & 1;
        double t = now();
        if (start(late)) return 2;
        cdb_exec_line("PING", out, (int)sizeof out);
        first[late][i / 2] = now() - t;
        cdb_exec_line("OPEN", out, (int)sizeof out);
        cdb_exec_line("CREATE 0 t a:0,s:2", out, (int)sizeof out);
        nap(100);
        for (int k = 0; k < 500; k++) cdb_exec_line("INSERT 0 0 5,some text", out, (int)sizeof out);
        t = now();
        for (int k = 0; k < 20000; k++) cdb_exec_line("GET 0 0 77", out, (int)sizeof out);
        later[late][i / 2] = (now() - t) * 1000 / 20000;
        cdb_free();
    }
    for (int k = 0; k < 2; k++) {
        qsort(first[k], N, sizeof(double), by_cost);
        qsort(later[k], N, sizeof(double), by_cost);
    }
    printf("first reply: %.1f ms, with the setting %.1f ms; a GET 100 ms later: %.3f us, with the setting %.3f us\n",
           first[0][N / 2], first[1][N / 2], later[0][N / 2], later[1][N / 2]);
    return first[1][N / 2] <= 5 ? 0 : 1;
}

/* Three snapshots written; each loaded as the first line of a program that compiles beside: by which engine, and
 * whether the last row is the one that was written. cdb_compiled() tells what the context holds after the line. From
 * 16 MB of text on the host looks at the text heap when the line has ended, and that alone changes the context over,
 * whoever read the file: so the large one holds numbers only. */
static int large(const char *dir)
{
    static char out[1 << 17], line[1200];
    static const int ROWS[3] = { 200, 60000, 160000 };                              /* 20 kB, 6 MB, 20 MB */
    static const char *const NAME[3] = { "small", "middle", "large" };
    int by[3], right = 1;
    for (int k = 0; k < 3; k++) {
        if (start(0)) return 2;
        cdb_exec_line("OPEN", out, (int)sizeof out);
        cdb_exec_line(k < 2 ? "CREATE 0 t a:0,s:2" : "CREATE 0 t a:0,b:0,c:0,d:0,e:0,f:0,g:0,h:0,i:0,j:0,k:0,l:0,"
                      "m:0,n:0,o:0,p:0", out, (int)sizeof out);
        for (int i = 0; i < ROWS[k]; i++) {
            if (k < 2) snprintf(line, sizeof line, "INSERT 0 0 %d,row %d of a text that is long enough to make the "
                                "middle file larger: clay and glaze and ash and cone", i, i * 7);
            else snprintf(line, sizeof line, "INSERT 0 0 %d,%d,2,3,4,5,6,7,8,9,10,11,12,13,14,15", i, i * 7);
            cdb_exec_line(line, out, (int)sizeof out);
        }
        snprintf(line, sizeof line, "SAVE 0 %s/%s.snap", dir, NAME[k]);
        right &= !strncmp((cdb_exec_line(line, out, (int)sizeof out), out), "+OK", 3);
        cdb_free();
        if (start(1)) return 2;
        snprintf(line, sizeof line, "LOAD %s/%s.snap", dir, NAME[k]);
        int n = cdb_exec_line(line, out, (int)sizeof out);
        by[k] = cdb_compiled();
        right &= n > 4 && !strncmp(out, "+OK 0", 5);
        snprintf(line, sizeof line, "GET 0 0 %d", ROWS[k] - 1);
        n = cdb_exec_line(line, out, (int)sizeof out - 1);
        out[n > 0 ? n : 0] = 0;
        snprintf(line, sizeof line, k < 2 ? "+OK %d,row %d of" : "+OK %d,%d,2,3,", ROWS[k] - 1, (ROWS[k] - 1) * 7);
        right &= !strncmp(out, line, strlen(line));
        cdb_free();
    }
    for (int k = 0; k < 3; k++) printf("%s %s ", NAME[k], by[k] ? "compiled" : "interpreted");
    printf("%s\n", right ? "right" : "WRONG");
    return 0;
}

int main(int argc, char **argv)
{
    const char *what = argc > 1 ? argv[1] : "", *dir = argc > 2 ? argv[2] : ".";
    if (!strcmp(what, "--same")) return one_thread(dir);
    if (!strcmp(what, "--threads")) return four_threads(dir);
    if (!strcmp(what, "--time")) return times();
    if (!strcmp(what, "--large")) return large(dir);
    if (!strcmp(what, "--free")) {
        int wrong = 0;
        for (int i = 0; i < 200; i++) {
            if (start(1)) return 2;
            if (i % 4) wrong += !pinged();
            if (i % 8 == 3) nap(i % 40);                /* some of them with the engine there, or just coming */
            cdb_free();
        }
        printf("%s\n", wrong ? "WRONG" : "let go 200 times");
        return wrong != 0;
    }
    if (!strcmp(what, "--leave")) {
        if (start(1) || !pinged()) return 2;
        return cdb_compiled() ? 3 : 0;                  /* 0: it ends while the engine is being compiled */
    }
    return 2;
}
