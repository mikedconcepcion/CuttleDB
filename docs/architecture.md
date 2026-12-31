# How CuttleDB is built

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

CuttleDB is one program. It holds the data in memory, writes a log to disk when you ask for one, and answers a simple
line protocol over TCP and WebSocket on one port. It needs nothing else installed.

```
   your program: Python, JavaScript, or anything that opens a socket
                              |
                 one line in, one answer out        PROTOCOL.md
                              |
   +--------------------------v---------------------------+
   |  the server, in C                    trine/host/     |
   |  connections, TLS, tokens, limits, /health, /metrics |
   |  the log on disk, worker threads                     |
   +--------------------------+---------------------------+
                              |
   +--------------------------v---------------------------+
   |  the engine, in Trine assembly       trine/engine/   |
   |  tables, indexes, transactions, SQL, search          |
   +------------------------------------------------------+
```

## The engine

Everything that touches your data is written in the assembly language of
[Trine](https://github.com/mikedconcepcion/Trine), a sandboxed virtual machine. At the start Trine checks the engine and
compiles it to machine code, which takes about 23 ms. The engine reaches only the memory the server lends it, and every
access is checked, so a mistake in the engine stops a command instead of reading or writing where it should not.

## The data

A database is a set of tables, and a table is a set of columns. Each column keeps its values side by side in memory,
which makes reading one column of many rows fast.

| Type | Kept as |
|---|---|
| whole number, decimal number, point in time | a 64-bit double |
| text | its bytes in the database's text store |
| vector | 32-bit numbers, side by side |

The database keeps the row count and the sums of whole-number columns as rows change, so `COUNT` and `SUM` do not read
the rows. Deleting a row moves the last row into its place.

## Finding things

- **A value:** a hash index on a text column, or on several columns together. `PRIMARY KEY` and `UNIQUE` are such
  indexes with a rule.
- **Words:** an inverted index with BM25 scores.
- **Meaning:** cosine similarity over every vector, or an HNSW graph, which is faster on many rows and approximate.
- **Everything else** is a scan. Large scans, group-bys and vector searches are divided among the machine's cores.

## Staying safe on disk

With `--wal-dir` every change goes to a log before it is acknowledged, and the server reads it back when it starts. A
transaction is one unit there: a crash in its middle leaves none of it. When the log has grown, the server writes a
snapshot and starts a new log. How often the log is forced to the disk is `--wal-sync`: every 20 ms unless you say
otherwise, or `always`.

## One write at a time

Reads run side by side and writes take turns. A reply is sent after the write lock is given back, so a slow client
holds up nobody else.

What it stops at is in [Limits](https://mikedconcepcion.github.io/CuttleDB/docs/limits.md).
