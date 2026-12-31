# Changelog

What changed in CuttleDB, by version. The versions follow [Semantic Versioning](https://semver.org/).

## [1.2.0] - 2026-12-31

A saved file now shows when it was changed, and a program with CuttleDB inside starts sooner. Commands, clients and
files of 1.1.0 work as before.

### Added

- **A checksum in every saved file.** `SAVE` ends a file with a checksum of the rest. `LOAD` refuses a file that was
  changed since with `-ERR damaged`, and a server that finds such a file beside its log names it and stops. In 1.1.0 one
  changed bit could load as another value. Files without a checksum, from 1.1.0 and older, load as before.
- **`cuttledb-server --check-file FILE`** says whether a saved file is whole, damaged, or has no checksum. It needs no
  running server.
- **[Backing up and restoring](https://mikedconcepcion.github.io/CuttleDB/docs/backup.md)**: how to take a copy while the server runs, check it and bring it back.
- **In the C library**, for a program that opens a small database, asks a little and ends: `cdb_compile_late(1)` lets the
  first line run while the engine is still being compiled (0.6 ms to the first reply instead of 23), and
  `cdb_snapshot_sync(0)` saves without waiting for the disk, for data that can be made again. Both are off by default.

### Fixed

- After a crash in the middle of a `LOAD`, a half-written file could stay in the log folder, and next to an empty log it
  could be taken for the newest state. It is now checked first, and cleared away when a new log starts.

## [1.1.0] - 2026-12-31

A new engine, and a small SQL on top of it. The engine now runs on
[Trine](https://github.com/mikedconcepcion/Trine) 1.1.2, a sandboxed virtual machine with a compiler inside. The
commands, the client libraries and 0.9.0's files work as before, apart from what is listed here. The last published
version was 0.9.0; 1.0.0 stayed on our machines. If you run 0.9.0, read [Upgrading from 0.9.0](https://mikedconcepcion.github.io/CuttleDB/docs/upgrading.md) first.

### Check these when you upgrade

- **Numbers are kept as you write them.** 0.9.0 read every number as a 32-bit whole number, so 2.75 was stored as 2 and
  3000000000 as -1294967296. A `FLOAT` column now holds the nearest double, an `INT` column a whole number under 2^53,
  and text where a number belongs is refused with `-ERR bad number: column N`.
- **The server answers this machine only**, until `--bind` names another address.
- **A web page needs your permission to connect.** List its site with `--allow-origin`.
- **`SAVE` and `LOAD` stay inside a data folder**, the one the server starts in or the one `--data-dir` names.
- **A misspelled option stops the server** with a message. A forgotten `--auth` token used to start it without a
  password.
- **TLS is 1.2 with forward secrecy only**, so old clients that offer nothing newer cannot connect.
- **A subscriber that stops reading is disconnected.** It used to freeze every writer.
- **An open transaction keeps other writers out of its database.** They wait up to 5 seconds and are then refused with
  `-ERR busy`. They used to go ahead, and a `ROLLBACK` could then damage their rows.
- **The experimental machine-learning commands are gone** (`EXEC`, `MATMUL`, `MATMUL_B`, `FLASH_ATTN_B`), and so is
  `cuttledb.replicate`, which could miss changes without saying so.

### Added

- **A small SQL.** Tables with `PRIMARY KEY`, `UNIQUE`, `NOT NULL` and `DEFAULT`, `INSERT`, `UPDATE`, `DELETE`,
  transactions, and `SELECT` with joins, grouping, sorting and limits. Search by word and by meaning works inside the
  same `SELECT`. [SQL](https://mikedconcepcion.github.io/CuttleDB/docs/sql.md) is the exact list.
- **`sql` and `sql_many`** in the Python client, `sql` and `sqlMany` in the JavaScript one.
- **CSV and JSON files.** `python -m cuttledb import people.csv` makes a table from a file, and `export` writes a table
  or the answer of a `SELECT`. Both clients do it from a program too. All rows go in or none, and an error names the
  line. [CSV and JSON files](https://mikedconcepcion.github.io/CuttleDB/docs/files.md) has the rules.
- **`INSERTS`**, which stores many rows of numbers from one line, all of them or none.
- **A library for C programs:** `libcuttledb.a` and `cdb.h`, with the engine inside.
- **Server options:** `--bind`, `--allow-origin`, `--data-dir`, `--file-paths`, `--auth-tries`, `--threads`.

### Faster

Large scans, group-bys and full vector searches spread over the machine's cores by themselves. Text search, joins and
transactions on disk are faster too. [Benchmarks](https://mikedconcepcion.github.io/CuttleDB/docs/benchmarks.md) has the figures, with the cases where
other tools win.

### Fixed

Writes that could be lost:

- An acknowledged write could be missing or changed after a restart, when it held a NUL or a carriage return, ended in
  ` HTTP/1.1`, or followed a damaged piece of the log. A checkpoint could also save rows of a transaction still open.
- A write the log could not take was answered `+OK`. It is now `-ERR wal`, and the server stops.
- A server that could not read its files started empty and later wrote over them. It now names the file and stops.
- A connection that ended inside a transaction kept its changes in memory, and they never reached the log.
- Two connections that wrote to one database at once, one of them inside a transaction, could lose committed rows or
  keep rows that `ROLLBACK` had taken back. A write now waits until the other connection's transaction ends.

Wrong answers:

- After `ROLLBACK` of a `DELETE`, searches missed the rows that came back.
- A `ROLLBACK` did not tell a table's subscribers of an `UPDATE` it took back, so whoever had read the row in between
  kept a value that was no longer there.
- `FINDC` could return wrong rows after an `UPDATE` of a column in its index, or after a `ROLLBACK`.
- Strings of 8,192 bytes and more were misread from a snapshot.
- `GROUPBY ... ORDER` and text search put equal results in an order that depended on the C library. The order is now
  the same every time.
- Pushed events could cut into a long reply, and a long WebSocket reply could break the connection.

Crashes and stalls:

- `MIN` and `MAX` of a text or vector column, a `WHERE` on a vector column, an `ALTER` to a negative width and a deeply
  nested `BSEARCH` each ended the server.
- On Windows two servers could run on one port, each with some of the clients. The second one now stops and says why.
- A client that did not read its replies blocked every write. A burst of idle connections could end a Linux server.
- The memory of deleted and replaced text was never used again.

Clients:

- Python's `send_batch` stopped at the first refusal in a batch, and every later call got the answer of the one before.
- JavaScript over a WebSocket puts a long answer from an older server together again.

## Older versions

0.9.0 and everything before it are in
[the changelog of 0.9.0](https://github.com/mikedconcepcion/CuttleDB/blob/v0.9.0/CHANGELOG.md).
