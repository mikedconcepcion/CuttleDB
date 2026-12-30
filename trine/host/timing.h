/* G6's measures, shared by the oracle's harness (check/oracle_main.c) and the Trine replay (replay.c):
 * time per verb, and the process's peak commit and peak resident memory. Header-only; each user includes it once. */
#ifndef CDB_TIMING_H
#define CDB_TIMING_H
#include <stdio.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#include <psapi.h>
static double now_us(void)
{
    static LARGE_INTEGER f; static int i = 0; LARGE_INTEGER t;
    if (!i) { QueryPerformanceFrequency(&f); i = 1; }
    QueryPerformanceCounter(&t);
    return (double)t.QuadPart * 1e6 / (double)f.QuadPart;
}
static void mem_report(void)
{
    PROCESS_MEMORY_COUNTERS c;
    if (K32GetProcessMemoryInfo(GetCurrentProcess(), &c, sizeof c))
        fprintf(stderr, "memory  peak commit %.1f MB  peak resident %.1f MB\n",
                (double)c.PeakPagefileUsage / 1e6, (double)c.PeakWorkingSetSize / 1e6);
}
#else
#include <time.h>
#include <sys/resource.h>
static double now_us(void)
{
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e6 + (double)ts.tv_nsec / 1e3;
}
static void mem_report(void)
{
    struct rusage u; getrusage(RUSAGE_SELF, &u);
    fprintf(stderr, "memory  peak resident %.1f MB\n", (double)u.ru_maxrss / 1e3);
}
#endif

#define NVERB 30
static const char *const VERB_NAME[NVERB] = { "INSERT", "GET", "COUNT", "SUM", "MIN", "MAX", "DELETE", "CREATE",
                                              "OPEN", "CLOSE", "PING", "HELLO", "FCOUNT", "SELGT", "UPDATE",
                                              "UPDATES", "UPDR", "UPDRS", "DELW", "ALTER", "LOG", "INFO", "STATS",
                                              "INDEX", "FIND", "FINDC", "GROUPBY", "JOIN", "INSERTS",
                                              "other" };
static int verb_of(const char *l)
{
    for (int v = 0; v < NVERB - 1; v++) {
        size_t k = strlen(VERB_NAME[v]);
        if (!strncmp(l, VERB_NAME[v], k) && (l[k] == ' ' || l[k] == 0)) return v;
    }
    return NVERB - 1;
}
typedef struct { double us[NVERB]; long n[NVERB]; long lines; double t0; } Timing;
static void timing_report(const Timing *t)
{
    double all = now_us() - t->t0;
    for (int v = 0; v < NVERB; v++)
        if (t->n[v]) fprintf(stderr, "%-7s %9ld lines %10.3f us/line\n", VERB_NAME[v], t->n[v], t->us[v] / (double)t->n[v]);
    fprintf(stderr, "all     %9ld lines %10.3f us/line  (%.1f ms)\n", t->lines, all / (double)t->lines, all / 1e3);
    mem_report();
}
#endif
