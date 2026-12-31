/* The Trine side of the differential rig: every line of a file through cdb_exec_line.
 *
 * usage: cdb-replay <engine.tbin> <lines-file> [--interp] [--time] [--wal-dir DIR] [--stream]
 * Writes each reply as the oracle does (check/oracle_main.c): a 4-byte little-endian length, then the bytes.
 * --interp runs the engine interpreted (G2); --time prints, on stderr, the time per verb and the totals (G6);
 * --wal-dir logs the writes there, 0.9's defaults otherwise (in process).
 * --stream runs each line through cdb_exec_stream, as the server does, so a reply longer than 64 KiB
 * comes whole: each piece the engine sends is written as its length and its bytes, and a reply ends with the
 * length 0xFFFFFFFF; with --time the pieces are taken and not written. */
#include "cdb.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif
#include "timing.h"

static void piece(void *quiet, const char *bytes, int n)
{
    unsigned len = (unsigned)n;
    if (quiet) return;
    fwrite(&len, 4, 1, stdout); fwrite(bytes, 1, len, stdout);
}

int main(int argc, char **argv)
{
    int jit = 1, timing = 0, npos = 0, stream = 0;
    const char *pos[2] = { NULL, NULL }, *wal = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--interp")) jit = 0;
        else if (!strcmp(argv[i], "--time")) timing = 1;
        else if (!strcmp(argv[i], "--stream")) stream = 1;
        else if (!strcmp(argv[i], "--wal-dir") && i + 1 < argc) wal = argv[++i];
        else if (npos < 2) pos[npos++] = argv[i];
    }
    if (npos < 2) { fprintf(stderr, "usage: cdb-replay <engine.tbin> <lines-file> [--interp] [--time]\n"); return 2; }
    if (wal) cdb_wal_config(wal, -1, 0, 0);
    if (cdb_init(pos[0], jit)) return 2;
    FILE *f = fopen(pos[1], "rb");
    if (!f) { fprintf(stderr, "cdb-replay: cannot open %s\n", pos[1]); return 2; }
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    static char line[1 << 17], out[1 << 17];
    Timing t = { { 0 }, { 0 }, 0, now_us() };
    while (fgets(line, sizeof line, f)) {
        size_t n = strlen(line);
        if (n && line[n - 1] == '\n') line[--n] = 0;
        double a = timing ? now_us() : 0;
        int r = stream ? cdb_exec_stream(line, (int)n, piece, timing ? line : NULL)
                       : cdb_exec_line(line, out, (int)sizeof out);
        if (timing) { int v = verb_of(line); t.us[v] += now_us() - a; t.n[v]++; }
        unsigned len = stream ? 0xFFFFFFFFu : r > 0 ? (unsigned)r : 0;
        fwrite(&len, 4, 1, stdout);
        if (!stream) fwrite(out, 1, len, stdout);
        t.lines++;
    }
    if (timing) {
        timing_report(&t);
        fprintf(stderr, "trine   steps %llu  requests %llu  regions committed peak %.1f MB\n",
                cdb_steps(), cdb_requests(), (double)cdb_committed_peak() / 1e6);
    }
    cdb_free();
    return 0;
}
