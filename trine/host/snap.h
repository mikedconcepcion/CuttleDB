/* A snapshot file's checksum. The data is the engine's; the 16 bytes after it are
 * written and read here alone: "CDBSUM01", the CRC-32C of every byte before them, and that number's complement, both
 * little-endian. A file of 1.1.0 or older has none, and those programs stop reading before these. */
#ifndef SNAP_H
#define SNAP_H
#include <stdint.h>
#include <stdio.h>

#define SNAP_TAIL 16
#define SNAP_BUF  65536

typedef struct SnapOut {        /* a file being written: its bytes go out, and are summed, 64 KB at a time */
    FILE *f; uint32_t sum; int n, bad;
    uint8_t b[SNAP_BUF];
} SnapOut;

SnapOut *snap_out(FILE *f);                 /* NULL: no memory */
int  snap_put(SnapOut *o, const void *p, size_t n);     /* 1 taken; 0 the disk refused some of it */
int  snap_end(SnapOut *o);      /* the rest and the 16 bytes written; 1 all of it was. o is still the caller's */

enum { SNAP_DAMAGED = -1, SNAP_NONE = 0, SNAP_WHOLE = 1 };
/* What the 16 bytes say of a file just opened, which is at its start again after it. *data: how many bytes are the
 * snapshot's (-1: the size is not known). *sum: its CRC-32C when whole. */
int  snap_look(FILE *f, long long *data, uint32_t *sum);
int  snap_file(const char *path);           /* snap_look of a path; a file that cannot be opened has none */
int  snap_check_file(const char *path);     /* cuttledb-server --check-file: says it, and the exit status */
#endif
