# CuttleDB's engine and server

The database is written in the assembly language of [Trine](https://github.com/mikedconcepcion/Trine), a sandboxed
virtual machine with a compiler inside. At start, Trine checks the engine and compiles it to machine code. The server
around it is C.

| folder | what is in it |
|---|---|
| `engine/` | the engine: `*.tasm`, joined into one file by `build.py`, which lists them in their order |
| `host/` | the server and the library in C: connections, TLS, the write-ahead log, worker threads |
| `check/` | checks that need nothing but this repository and Trine |

## Build

You need Python 3, a C compiler (Windows: MSYS2's mingw64 `gcc`; Linux, x86-64: `clang`) and Trine 1.1.2's source:

```bash
git clone --branch v1.1.2 https://github.com/mikedconcepcion/Trine ../Trine-1.1.2
cd trine
export TRINE_SRC=/full/path/to/Trine-1.1.2      # the library and its check read it too
sh host/build.sh                                # on Linux: CC=clang before it
./build/cuttledb-server --port 7780
```

`CDB_WITH_TLS=1` adds `cuttledb-server-tls`, over BearSSL 0.6 (`BEARSSL` names its folder). `sh host/lib.sh`, after the
build, makes the library a C program links: `build/kit/lib/libcuttledb.a` and `include/cdb.h`.

## Check

```bash
python -I check/sqlhand.py                                         # SQL: cases worked out by hand
python -I check/sql1.py --n 20000 --seed 1                         # SQL: random expressions, beside SQLite
python -I check/sql1.py --dbs 100 --n 200 --seed 1                 # SQL: random databases, beside SQLite
python -I check/sqledge.py                                         # SQL: the greatest and the oddest numbers
python -I check/sqlnear.py --dbs 60 --seed 1                       # SQL: words and distances
python -I check/txwait.py                                          # transactions of several connections at once
python -I check/told1.py                                           # who follows a table hears of every change
python -I check/snap1.py                                           # a saved file that was changed is refused
python -I check/num1.py --engine build/engine.tbin --host build/cdb-replay --seeds 1-8          # numbers
python -I check/num1_find.py --engine build/engine.tbin --host build/cdb-replay --seeds 1-40    # finds, joins, filters
bash check/lib_check.sh                                                                         # the library
```

On Windows the programs end in `.exe` and the scripts want full paths (`C:/...`). The clients' tests are in
`adapters/python/tests` and `adapters/tests`; start their server with `--file-paths any`, since some of them save to a
temporary folder.

## Two rules the comments name

- **The hot-loop rule.** A loop that runs once a row keeps its references in `r16`, `r21` and `r28`. The compiler checks
  those once, before the loop, and not at every access.
- **The placement rule.** Where the compiled code falls in memory changes a command's time by up to 17%. New code goes
  into a file of `LAST` in `build.py`, after everything else; in the files before it only the targets of calls change,
  or an instruction is replaced by one of the same length. A way out of such a file into older code is a `tail`.
