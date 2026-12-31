#!/bin/sh
# CuttleDB on Trine as a library another program links, into ../build/kit (or CDB_KIT_DIR):
#   sh host/lib.sh   -> lib/libcuttledb.a, include/cdb.h, MANIFEST.txt
# Run host/build.sh first (the same TRINE_SRC or TRINE_KIT): it makes the engine image and, from sources, Trine's
# float objects. The library is ONE object: the host's files, the engine image and Trine's float engine, joined
# (ld -r), with every name but those cdb.h declares made local, so a program may link Trine's integer library
# beside it. A library to publish is built with TRINE_KIT: the kit's Trine has no internal name left to read.
set -e
here=$(cd "$(dirname "$0")" && pwd)
out="$here/../build"
K=${CDB_KIT_DIR:-$out/kit}; mkdir -p "$K"; K=$(cd "$K" && pwd); W="$K.work"
CC=${CC:-gcc}
# Off Windows -std=c11 alone hides the system calls the host uses.
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) SYS= ;; *) SYS=-D_DEFAULT_SOURCE ;; esac
FL="-std=c11 $SYS -Wall -Wextra -Werror -Wshadow -Wstrict-prototypes -Wpointer-arith -Wwrite-strings -O2"
FL="$FL -ffp-contract=off -DTRINE_FLOAT"
case "$K${TRINE_KIT:-}" in
  *[[:space:]]*) echo "host/lib.sh: a path with a space in it is not supported" >&2; exit 1 ;;
esac
[ -f "$out/engine_img.c" ] || { echo "host/lib.sh: no build/engine_img.c: run host/build.sh first" >&2; exit 1; }
if [ -n "${TRINE_KIT:-}" ]; then
  TINC="$TRINE_KIT/include"
  TOBJ="-Wl,--whole-archive $TRINE_KIT/lib/libtrine-float.a -Wl,--no-whole-archive"
  from="Trine's release kit ($(sha256sum "$TRINE_KIT/MANIFEST.txt" | cut -c1-16))"
else
  TRINE_SRC=${TRINE_SRC:-$here/../../../Trine}
  TINC="$TRINE_SRC/src"; TOBJ="$out/trine-float/*.o"; from="Trine's sources"
fi
mkdir -p "$K/lib" "$K/include" "$W"
for f in "$W"/*.o; do [ ! -e "$f" ] || rm "$f"; done
pids=
for f in cdb req snap hbatch gbatch wal builtin; do $CC $FL -I"$TINC" -c "$here/$f.c" -o "$W/$f.o" & pids="$pids $!"; done
$CC $FL -c "$out/engine_img.c" -o "$W/engine_img.o" & pids="$pids $!"
for p in $pids; do wait $p || { echo "host/lib.sh: a file failed to compile" >&2; exit 1; }; done
$CC -r -nostdlib -o "$W/all.obj" "$W"/*.o $TOBJ
grep -o 'cdb_[a-z_]*(' "$here/cdb.h" | tr -d '(' | sort -u > "$W/api.txt"
# The compiler reaches some data through a pointer it keeps in a section named after the data, and the linker
# keeps ONE section of a name in a whole program. Trine's integer library has sections of the same names, so
# these are renamed: left as they are, the two engines would share one pointer, or fail to link.
i=0; ren=
for sec in $(objdump -h "$W/all.obj" | awk '$2 ~ /^\.rdata\$\.refptr\./ { print $2 }' | sort -u); do
  n=${sec#.rdata\$.refptr.}; r=.refptr.cdb$(printf %03d $i); i=$((i + 1))
  ren="$ren --rename-section $sec=.rdata\$$r --redefine-sym $sec=.rdata\$$r --redefine-sym .refptr.$n=$r"
done
hide() {
  [ -z "$ren" ] || objcopy $ren "$W/all.obj"
  objcopy --keep-global-symbols="$W/api.txt" "$W/all.obj"
}
hide
strip --strip-debug "$W/all.obj"
cp "$W/all.obj" "$W/cuttledb.o"
[ ! -e "$K/lib/libcuttledb.a" ] || rm "$K/lib/libcuttledb.a"
(cd "$W" && ar rcsD "$K/lib/libcuttledb.a" cuttledb.o)
cp "$here/cdb.h" "$K/include/cdb.h"
{ echo "CuttleDB on Trine, the library"
  echo "commit: $(cd "$here" && git rev-parse --short HEAD 2>/dev/null || echo unknown)"
  echo "engine on: $from"
  echo "compiler: $($CC --version | head -1)"
  (cd "$K" && sha256sum lib/libcuttledb.a include/cdb.h); } > "$K/MANIFEST.txt"
echo "built $K/lib/libcuttledb.a ($(wc -c < "$K/lib/libcuttledb.a" | tr -d ' ') bytes)"
