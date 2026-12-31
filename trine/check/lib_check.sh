#!/usr/bin/env bash
# The check of the library (host/lib.sh): bash check/lib_check.sh   (after host/build.sh)
#   L1  the library's visible names are exactly the functions cdb.h declares
#   L2  check/lib_test.c links with the library AND Trine's integer library, and both engines run in one process
#   L3  its replies to an edge stream that has BSEARCH are byte for byte build/cdb-replay's
#   L5  a log that cannot be read: cdb_wal_recover gives -1 and a line is answered -ERR wal
#   L6  a SAVE waits for the disk, unless cdb_snapshot_sync(0) was said and there is no log
#   L7  cdb_compile_late(1): the same replies while the engine is being compiled and after, on one thread and on four;
#       a program that lets go or ends meanwhile does so
# Trine's integer library and header: TRINE_KIT's, or TRINE_SRC/build/libtrine.a (made by Trine's ./build.sh lib).
set -uo pipefail
cd "$(dirname "$0")/.."
B=build; K=$B/kit; fails=0
ok()  { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }
if [ -n "${TRINE_KIT:-}" ]; then TINC=$TRINE_KIT/include; TLIB=$TRINE_KIT/lib/libtrine.a
else TS=${TRINE_SRC:-../../Trine}; TINC=$TS/src; TLIB=$TS/build/libtrine.a; fi
if [ -z "${CC:-}" ]; then CC=clang; command -v gcc > /dev/null && CC=gcc; fi
X=; [ -f $B/cdb-replay.exe ] && X=.exe
TCC=$CC
if [ -z "$X" ]; then       # Trine 1.1.2's build.sh does not ask for MAP_ANONYMOUS, which an older glibc then hides
    TCC=$PWD/$B/trine-cc; printf '#!/bin/sh\nexec %s -D_DEFAULT_SOURCE "$@"\n' "$CC" > "$TCC"; chmod +x "$TCC"
fi
[ -n "${TRINE_KIT:-}" ] || [ -f "$TLIB" ] || (cd "$TS" && CC=$TCC ./build.sh lib > /dev/null)
[ -f "$TLIB" ] || { echo "lib_check: no integer Trine library at $TLIB"; exit 1; }
STREAM=$B/gate/streams/edge5c.txt       # a longer one, when it is there; else the one kept here
[ -f "$STREAM" ] || STREAM=check/lib_stream.txt
grep -q BSEARCH "$STREAM" || { echo "lib_check: no stream with BSEARCH at $STREAM"; exit 1; }

sh host/lib.sh > $B/lib_build.txt 2>&1 ||
    { cat $B/lib_build.txt; echo "lib_check: FAILED (the library did not build)"; exit 1; }
grep -o 'cdb_[a-z_]*(' host/cdb.h | tr -d '(' | sort -u > $B/lib_api.txt
names() { nm -g --defined-only "$1" | awk 'NF == 3 { print $3 }' | sort -u; }
link() { "$CC" -std=c11 -Wall -Wextra -Werror -O2 -I"$1/include" -I"$TINC" -o "$2" check/lib_test.c \
             "$1/lib/libcuttledb.a" "$TLIB" -lpthread -lm; }

names $K/lib/libcuttledb.a > $B/lib_names.txt
if cmp -s $B/lib_names.txt $B/lib_api.txt; then
    ok "L1 names: the library shows $(wc -l < $B/lib_api.txt | tr -d ' ') names, cdb.h's"
else bad "L1 names: $(comm -3 $B/lib_names.txt $B/lib_api.txt | tr -s '\t\n' ' ' | cut -c1-200)"; fi

if link $K $B/lib-test.exe 2> $B/lib_link.txt; then
    if $B/lib-test.exe "$STREAM" > $B/lib_out.bin 2> $B/lib_err.txt; then
        ok "L2 beside Trine: one program holds the integer Trine and CuttleDB's engine, and both run"
        $B/cdb-replay$X $B/engine.tbin "$STREAM" > $B/lib_ref.bin 2>/dev/null
        if cmp -s $B/lib_out.bin $B/lib_ref.bin; then
            ok "L3 same replies: $(grep -c '' "$STREAM") lines," \
               "$(wc -c < $B/lib_ref.bin | tr -d ' ') bytes, as cdb-replay's"
        else bad "L3 same replies: not cdb-replay's ($(cmp $B/lib_out.bin $B/lib_ref.bin 2>&1 | cut -c1-120))"; fi
    else bad "L2 beside Trine: the program failed ($(head -1 $B/lib_err.txt | cut -c1-160))"; fi
else
    bad "L2 beside Trine: no link ($(grep -m1 -i 'multiple definition\|undefined' $B/lib_link.txt | cut -c1-160))"
fi

# L5: files that cannot be read, in a program with the library
W=$B/lib_wal; rm -f $W/0.cuttledb-wal; mkdir -p $W
printf 'not a log of CuttleDB' > $W/0.cuttledb-wal
got=$($B/lib-test.exe --wal $W 2> $B/lib_wal.txt | tr -d '\r')
if [ "$got" = "-1 -ERR wal" ] && [ "$(cat $W/0.cuttledb-wal)" = "not a log of CuttleDB" ]; then
    ok "L5 a log that cannot be read: -1, then -ERR wal, and the file as it was"
else bad "L5 a log that cannot be read: '$got'"; fi

# L6: the program counts the library's calls that wait for the disk
W=$B/lib_saves; rm -rf $W; mkdir -p $W
got=$($B/lib-test.exe --saves $W 2>&1 | tr -d '\r')
if [ "$got" = "waits goes-on waits waits" ] && cmp -s $W/a.snap $W/b.snap; then
    ok "L6 a save waits for the disk by default and always beside a log; told not to, it goes on, with the same file"
else bad "L6 saves: '$got'"; fi

# L7: the engine compiled beside the first lines
W=$B/lib_late; rm -rf $W; mkdir -p $W
late() { "$CC" -std=c11 -Wall -Wextra -Werror -O2 -I"$1/include" -o "$2" check/late_test.c "$1/lib/libcuttledb.a" \
             -lpthread -lm 2> $B/late_link.txt; }
if late $K $B/late-test.exe; then
    one=$($B/late-test.exe --same $W 2> $W/same.txt | tr -d '\r')
    four=$($B/late-test.exe --threads $W 2> $W/threads.txt | tr -d '\r')
    free=$($B/late-test.exe --free | tr -d '\r'); left=0; odd=0
    for i in $(seq 1 60); do      # 0: it ended while the engine was being compiled; 3: a busy computer was late
        $B/late-test.exe --leave; case $? in 0) left=$((left + 1)) ;; 3) ;; *) odd=$((odd + 1)) ;; esac
    done
    [ $left -ge 40 ] && [ $odd = 0 ] && left=enough
    if [ "$one/$four/$free/$left" = "same same compiled both compiled/same both/let go 200 times/enough" ]; then
        ok "L7 the engine compiled beside the first lines: $(tail -n 1 $W/same.txt | tr -d '\r')"
    else bad "L7 the engine compiled beside the first lines: '$one', '$four', '$free', left $left of 60, $odd wrong"; fi
    size=$($B/late-test.exe --large $W 2>&1 | tr -d '\r')
    if [ "$size" = "small interpreted middle interpreted large compiled right" ]; then
        ok "L8 a large snapshot waits for the engine: $size"
    else bad "L8 a large snapshot waits for the engine: '$size'"; fi
else bad "L7 the engine compiled beside the first lines: no link ($(head -1 $B/late_link.txt | cut -c1-160))"; fi


[ $fails = 0 ] && echo "lib_check: PASS" || echo "lib_check: FAILED"
exit $((fails > 0))
