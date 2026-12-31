# Upgrading from 0.9.0

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

CuttleDB's engine is new since 1.0.0: it runs on [Trine](https://github.com/mikedconcepcion/Trine), a small sandboxed
virtual machine with a compiler inside. The commands and the client libraries' calls are the same, and 0.9.0's files
open as they are. The replies are the same but for numbers, below, and what follows after them.

## Numbers are now kept as they are written

This is the one change that can alter your results. 0.9.0 and 1.0.0 read every number as a 32-bit whole number, also in
a `FLOAT` column, and said `+OK`: 2.75 was stored as 2, 3000000000 as -1294967296, `abc` as 0. Since 1.1.0:

| | 0.9.0, 1.0.0 | 1.1.0 |
|---|---|---|
| `2.75` into `FLOAT` | 2 | 2.75 |
| `2.75` into `INT` | 2 | refused: `-ERR bad number: column N` |
| `3000000000` | -1294967296 | 3000000000 |
| `abc`, `nan`, `1e999` into a number column | 0, or a part of it | refused |
| `not-a-date`, `2026-13-01` into `DATETIME` | a day in 1970 | refused |
| rows over `2.5` (`SELGT`, `FCOUNT`, `DELW`, `UPDATE`) | rows over 2 | rows over 2.5 |
| a sum of 12345.67 | `12345.7` | `12345.67` |

- **What was lost stays lost.** An old database opens with the numbers 0.9.0 stored. Rows written with fractions, or
  with numbers past 2,147,483,647, have to be loaded again from their source.
- **An old log is replayed as 0.9.0 meant it**, so its rows and row numbers come back as they were.
- **A program that sent text or fractions where they do not belong now gets an error** instead of a wrong number. In
  Python, `True` and `None` in a number column are such text: send 1 or 0, or an empty field.
- **Take the 1.1.0 client packages with the server.** The older Python client cuts the fraction off in `update_row`,
  `update_where`, `update_where_str`, `delete_where` and `having`; the older JavaScript client in `having`.

## Before you start

1. Stop the 0.9.0 server and keep a copy of its data: the snapshots (`SAVE` files) and the `--wal-dir` folder.
2. Start the new server on the copy first and look at your own data (`INFO`, `COUNT`, a few reads).
3. Going back: 0.9.0 reads the snapshots the new server saves, but it shows and logs no fractions. Keep the copy from
   step 1.

## What you may have to do

| If you... | do this |
|---|---|
| connect from another machine | add `--bind 0.0.0.0`, or the address to listen on. Without it the server answers this machine only. Use `--auth` with it. |
| connect from a web page (WebSocket) | add `--allow-origin https://your.site`, once for each site. Programs that send no `Origin` need nothing. |
| `SAVE` or `LOAD` by an absolute path, or one with `..` | use a plain relative path inside the data folder (`--data-dir DIR`, by default the folder the server starts in), or start with `--file-paths any`. |
| start the server from a script | check its options: one that is misspelled or lacks its value now stops the server with a message. |
| find that the server does not start and names a `.cuttledb-snap` or `.cuttledb-wal` file | that file cannot be read. Put back a copy of the database's files, or move them to another folder to start without that database. Nothing was changed. |
| store fractions, or numbers past 2,147,483,647 | read the section above; load such rows again. |
| hold more than 1,024 connections | add `--max-conn N` (`0`: no limit). |
| use TLS with old clients | they need TLS 1.2 with a forward-secret suite. |
| run a subscriber (`SUB`) that can stall | make it connect again: one that stops reading is now cut off, where it used to stall everyone. |
| run `cuttledb.replicate` | it is gone: it could miss changes without saying so. See [More than one machine](https://mikedconcepcion.github.io/CuttleDB/docs/deployment.md) for what works instead. |
| call `MATMUL`, `MATMUL_B`, `FLASH_ATTN_B` or `EXEC` | they are gone since 1.0.0 (`-ERR bad`), with their client methods. |
| run CuttleDB inside a web page (`transport: "wasm"`) | nothing changes: the npm package still carries 0.9.0's engine for that (experimental). None of this release's changes are in it: it still cuts fractions off. |

## What you may notice

- `GROUPBY ... ORDER` puts equal groups in the order they first appear, every time.
- Search scores can differ from 0.9.0's in their last printed digit, and near-ties can change places.
- Graph indexes (`INDEX ... HNSW`) find more of the true nearest neighbours; their snapshots from 1.0.0 load unchanged.
- The memory of deleted and replaced text is used again. Now and then every client waits while that is done, about
  0.2 s for 100 MB of live text ([Limits](https://mikedconcepcion.github.io/CuttleDB/docs/limits.md)).
- Out of memory is a reply (`-ERR memory`), not the end of the server.
- Writes that 0.9.0 lost at a restart (a value holding a NUL or a carriage return, or ending in ` HTTP/1.1`) come back.

- `ROLLBACK` takes back its own rows and no others, whatever other connections wrote. For that, a write to a database
  that another connection's open transaction has changed now waits, and after 5 seconds is refused with `-ERR busy`.
  If your program keeps transactions open while others write, end them sooner, or raise `CDB_BUSY_MS`.

Everything that changed is in [Changelog](https://mikedconcepcion.github.io/CuttleDB/docs/changelog.md).

## New, worth using

- **SQL.** `SQL <hid> <statement>`, or `sql(...)` in the Python and JavaScript clients, on the tables you have:
  [SQL](https://mikedconcepcion.github.io/CuttleDB/docs/sql.md).
- Loading many rows of numbers: `INSERTS <hid> <tid> <row>;<row>;...`, about seven times faster a row than single
  inserts at 1,000 rows a line.
- Large scans, group-bys and full vector searches use the machine's cores by themselves. `--threads N` or `CDB_THREADS`
  sets how many.
