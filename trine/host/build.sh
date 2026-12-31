#!/bin/sh
# Build CuttleDB on Trine into ../build:
#   sh host/build.sh            -> ../build/cdb-replay.exe, ../build/engine.tbin,
#                                  ../build/cuttledb-server.exe (the engine image built in)
#   CDB_WITH_TLS=1 sh host/build.sh -> also ../build/cuttledb-server-tls.exe, over the vendored BearSSL (BEARSSL)
# TRINE_SRC names the Trine checkout (default: the monorepo's). The engine runs on Trine's float build, so the Trine
# sources are compiled here with -DTRINE_FLOAT (into ../build/trine-float); the assembler is Trine's float CLI.
# TRINE_KIT=DIR builds from Trine's release kit instead, and reads no file of Trine's tree: the
# header is DIR/include/trine.h, the engine DIR/lib/libtrine-float.a, the assembler DIR/bin/trine-float.
set -e
here=$(cd "$(dirname "$0")" && pwd)
out="$here/../build"
TRINE_SRC=${TRINE_SRC:-$here/../../../Trine}
CC=${CC:-gcc}
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) NETLIB=-lws2_32 ;; *) NETLIB= ;; esac
# Off Windows -std=c11 alone hides the system calls the host uses; Python may be named python3 alone.
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) SYS= ;; *) SYS=-D_DEFAULT_SOURCE ;; esac
PY=python; command -v python > /dev/null 2>&1 || PY=python3
FL="-std=c11 $SYS -Wall -Wextra -Werror -Wshadow -Wstrict-prototypes -Wpointer-arith -Wwrite-strings -O2 -g -ffp-contract=off -DTRINE_FLOAT"
mkdir -p "$out/trine-float"
# An object is compiled again when its source or any header it includes is newer (gcc -MMD; before,
# a header change needed the objects deleted by hand), and all of them at once; the binaries below link at once too.
stale() {   # OBJECT: true when it is missing, or a file it was built from is newer or gone
  [ -f "$1" ] && [ -f "$1.d" ] || return 0
  for t in $(tr -d '\r' < "$1.d"); do
    case $t in *:|\\) continue ;; esac
    [ -e "$t" ] || return 0
    [ "$t" -nt "$1" ] && return 0
  done
  return 1
}
# bg: a command beside the others, at most 16 at a time; bgwait: waits for them all
bgwait() { for p in $pids; do wait $p || { echo "host/build.sh: a binary failed to build" >&2; exit 1; }; done; pids=; }
bg() { "$@" & pids="$pids $!"; nbg=$((nbg + 1)); [ $((nbg % 16)) -ne 0 ] || bgwait; }
pids= nbg=0
case "$out${TRINE_KIT:-}" in *[[:space:]]*) echo "host/build.sh: a path with a space in it is not supported" >&2; exit 1 ;; esac
if [ -n "${TRINE_KIT:-}" ]; then
  [ -f "$TRINE_KIT/lib/libtrine-float.a" ] || { echo "host/build.sh: no kit at $TRINE_KIT" >&2; exit 1; }
  TINC="$TRINE_KIT/include"; TOBJ="$TRINE_KIT/lib/libtrine-float.a"
  cli="$TRINE_KIT/bin/trine-float"; [ -f "$cli.exe" ] && cli="$cli.exe"
else
TINC="$TRINE_SRC/src"; TOBJ="$out/trine-float/*.o"
pids=
for f in ops image vm interp asm tasm_seed mem verb verb_scan verb_fuse vdot dispatch learn many jit jit_exit jit_mem jit_alloc jit_span jit_plan jit_emit; do
  o="$out/trine-float/$f.o"
  if stale "$o"; then $CC $FL -MMD -MF "$o.d" -c "$TRINE_SRC/src/$f.c" -o "$o" & pids="$pids $!"; fi
done
for p in $pids; do wait $p || { echo "host/build.sh: a Trine object failed to compile" >&2; exit 1; }; done
pids=
T="$TRINE_SRC"
cli="$out/trine-float/trine"; [ -f "$cli.exe" ] && cli="$cli.exe"
need=; [ -f "$cli" ] || need=1
for o in "$out"/trine-float/*.o; do [ "$o" -nt "$cli" ] && need=1; done   # any changed object: the CLI is rebuilt
if [ -n "$need" ]; then
  $CC $FL -o "$out/trine-float/trine" "$out"/trine-float/*.o "$T/src/main.c" "$T/host/stdhost.c" "$T/host/sha256.c" \
      "$T/host/files.c" "$T/host/serve.c" "$T/host/listing.c" "$T/host/watch.c" "$T/host/watch_mac.c" -lpthread -lm $NETLIB
fi
fi
sfx=; [ -n "$1" ] && sfx="-$1"
$PY -I "$here/../engine/build.py" "$out/engine$sfx.tasm" $1
"$cli" asm "$out/engine$sfx.tasm" -o "$out/engine$sfx.tbin"
bg $CC $FL -I"$TINC" -o "$out/cdb-replay" "$here/replay.c" "$here/cdb.c" "$here/req.c" "$here/snap.c" "$here/hbatch.c" "$here/gbatch.c" "$here/wal.c" $TOBJ -lpthread -lm
# The server: the engine image as a C array, then the host files.
carray() {  # IMAGE FILE.c
$PY -I - "$1" "$2" <<'PY'
import sys
b = open(sys.argv[1], 'rb').read()
with open(sys.argv[2], 'w') as f:
    f.write('#include <stddef.h>\nconst unsigned char ENGINE_IMG[] = {\n')
    for i in range(0, len(b), 24): f.write(','.join(str(x) for x in b[i:i + 24]) + ',\n')
    f.write('};\nconst size_t ENGINE_IMG_N = %d;\n' % len(b))
PY
}
carray "$out/engine$sfx.tbin" "$out/engine_img$sfx.c"
SRVC="$here/server.c $here/conn.c $here/ops.c $here/ws.c $here/cdb.c $here/req.c $here/snap.c $here/hbatch.c $here/gbatch.c"
SRVC="$SRVC $here/wal.c"
SRV="$SRVC $out/engine_img$sfx.c"
# On Windows the server is linked whole, so that it loads the system's libraries alone (one that
# needs libwinpthread-1.dll takes a file of that name planted in the folder it is started from).
case "$(uname -s)" in MINGW*|MSYS*) WHOLE=-static ;; *) WHOLE= ;; esac
bg $CC $FL $WHOLE -I"$TINC" -o "$out/cuttledb-server$sfx" $SRV "$here/tls.c" $TOBJ -lpthread -lm $NETLIB
built="$out/engine$sfx.tbin, $out/cdb-replay, $out/cuttledb-server$sfx"
if [ "${CDB_WITH_TLS:-0}" = "1" ]; then
  BEARSSL=${BEARSSL:-$here/../../../OctoASM/src/vm/vendor/bearssl}
  [ -d "$BEARSSL/src" ] || { echo "host/build.sh: no BearSSL at $BEARSSL: get 0.6 from https://bearssl.org and" \
      "name its folder in BEARSSL" >&2; exit 1; }
  mkdir -p "$out/bearssl"
  # BearSSL's own code, built once (its warnings allowed); each file's object name made in one awk for all of them
  # (a sed per file cost ~15 s on Windows even when every object existed)
  (cd "$BEARSSL/src" && find . -name '*.c') | awk '{ f = $0; sub(/^\.\//, "", f); o = f; gsub(/\//, "_", o); sub(/\.c$/, ".o", o); print f, o }' |
  while read -r f o; do
    if [ ! -f "$out/bearssl/$o" ]; then $CC -std=c11 -O2 -I"$BEARSSL/inc" -I"$BEARSSL/src" -c "$BEARSSL/src/$f" -o "$out/bearssl/$o"; fi
  done
  bg $CC $FL $WHOLE -DCDB_WITH_TLS -I"$BEARSSL/inc" -I"$TINC" -o "$out/cuttledb-server-tls$sfx" $SRV "$here/tls.c" \
      $TOBJ "$out"/bearssl/*.o -lpthread -lm $NETLIB
  built="$built, $out/cuttledb-server-tls$sfx"
fi
bgwait
echo "built $built"
