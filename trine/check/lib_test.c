/* The library's test program: CuttleDB's library beside Trine's INTEGER library, in one process.
 *
 *   lib-test <lines-file>   replies as cdb-replay writes them (a 4-byte little-endian length, then the bytes)
 *   lib-test --wal <dir>    what cdb_wal_recover gives there, and the reply to a line after it
 *
 * Before the stream it runs a program on the integer Trine linked beside the library, and again after it, so
 * each engine has run while the other holds state. Exit status 3 when that program gives a wrong answer, 4 when
 * the Trine this program reached is not the integer one (it loads a float instruction): a library that shows
 * Trine's names takes the program's calls for its own engine, and the linker says nothing. */
#include "cdb.h"
#include "trine.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

static const char *SRC =
    "        li   r1, 21\n"
    "        call f\n"
    "        halt\n"
    "f:      add  r0, r1, r1\n"
    "        ret\n";

static int forty_two(int with_jit)
{
    uint8_t *bytes; size_t nb; char err[256];
    TrineImage *img = NULL;
    TrineVM *vm = NULL;
    if (trine_assemble(SRC, strlen(SRC), &bytes, &nb, err, sizeof err) ||
        trine_image_load(&img, bytes, nb, err, sizeof err)) {
        fprintf(stderr, "lib-test: %s\n", err); return 0;
    }
    TrineJit *jit = with_jit ? trine_jit_build(img) : NULL;
    int ok = (!with_jit || jit) && trine_vm_new(&vm, img, NULL, jit, NULL) == 0 &&
             trine_vm_call(vm, trine_image_entry(img), 0) == TRAP_NONE && trine_vm_reg(vm, 0) == 42;
    trine_vm_free(vm); trine_jit_free(jit); trine_image_free(img); free(bytes);
    return ok;
}

static int integer_trine(void)       /* the integer build's loader refuses a float instruction */
{
    static const char *F = "        fadd r3, r1, r2\n        halt\n";
    uint8_t *bytes; size_t nb; char err[256];
    TrineImage *img = NULL;
    if (trine_assemble(F, strlen(F), &bytes, &nb, err, sizeof err)) return 0;
    int refused = trine_image_load(&img, bytes, nb, err, sizeof err) != 0;
    trine_image_free(img); free(bytes);
    return refused;
}

/* L6: how often a SAVE waits for the disk. The library's own calls land here: nothing is flushed, only counted. */
static int waits;
#ifdef _WIN32
static int count_commit(int fd) { (void)fd; waits++; return 0; }
int (*__imp__commit)(int) = count_commit;
#else
int fsync(int fd) { (void)fd; waits++; return 0; }
#endif

static const char *waited(const char *dir, const char *name)
{
    char line[1200], rep[256];
    snprintf(line, sizeof line, "SAVE 0 %s/%s", dir, name);
    waits = 0;
    int n = cdb_exec_line(line, rep, (int)sizeof rep - 1);
    if (n < 3 || memcmp(rep, "+OK", 3)) return "refused";
    return waits ? "waits" : "goes-on";
}

static int saves(const char *dir)
{
    static const char *const FIRST[] = { "OPEN", "CREATE 0 t a:0", "INSERT 0 0 1" };
    char rep[256];
    for (int i = 0; i < 3; i++) cdb_exec_line(FIRST[i], rep, (int)sizeof rep);
    printf("%s", waited(dir, "a.snap"));
    cdb_snapshot_sync(0); printf(" %s", waited(dir, "b.snap"));
    cdb_snapshot_sync(1); printf(" %s", waited(dir, "c.snap"));
    cdb_free();
    if (cdb_init_builtin(1)) return 2;
    cdb_wal_config(dir, 0, 0, 0);
    if (cdb_wal_recover() < 0) return 2;
    for (int i = 0; i < 3; i++) cdb_exec_line(FIRST[i], rep, (int)sizeof rep);
    cdb_snapshot_sync(0); printf(" %s", waited(dir, "d.snap"));
    cdb_free();
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) { fprintf(stderr, "usage: lib-test <lines-file>\n"); return 2; }
    if (!integer_trine()) { fprintf(stderr, "lib-test: this Trine is not the integer library's\n"); return 4; }
    if (!forty_two(1) || !forty_two(0)) { fprintf(stderr, "lib-test: the integer Trine: a wrong answer\n"); return 3; }
    if (cdb_init_builtin(1)) return 2;
    if (argc == 3 && !strcmp(argv[1], "--wal")) {
        char rep[256];
        cdb_wal_config(argv[2], 0, 0, 0);
        int got = cdb_wal_recover(), n = cdb_exec_line("COUNT 0 0", rep, (int)sizeof rep - 1);
        rep[n > 0 ? n : 0] = 0;
        printf("%d %s", got, rep);
        cdb_free();
        return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "--saves")) return saves(argv[2]);
    FILE *f = fopen(argv[1], "rb");
    if (!f) { fprintf(stderr, "lib-test: cannot open %s\n", argv[1]); return 2; }
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    static char line[1 << 17], out[1 << 17];
    long n_lines = 0;
    while (fgets(line, sizeof line, f)) {
        size_t n = strlen(line);
        if (n && line[n - 1] == '\n') line[--n] = 0;
        int r = cdb_exec_line(line, out, (int)sizeof out);
        unsigned len = r > 0 ? (unsigned)r : 0;
        fwrite(&len, 4, 1, stdout); fwrite(out, 1, len, stdout);
        if (++n_lines % 64 == 0 && !forty_two(1)) {
            fprintf(stderr, "lib-test: the integer Trine: a wrong answer\n"); return 3;
        }
    }
    fclose(f);
    if (!forty_two(1)) { fprintf(stderr, "lib-test: the integer Trine: a wrong answer\n"); return 3; }
    cdb_free();
    return 0;
}
