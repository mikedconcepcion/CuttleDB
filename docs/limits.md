# Limits

What CuttleDB does not do, or stops at. Each is stated so you can plan around it.

## Sizes

| | limit |
|---|---|
| open databases (handles) in one server | 256 |
| tables in a database | 256 |
| columns in a table | 32 |
| one command line | 65,534 bytes with its line end |
| memory of one database | 2 GiB less 64 KiB; the data lives in memory. The last 128 KiB of it are kept for giving back the room of deleted text |
| changes in one transaction | 4,096 undo entries and lines together: about 2,048 single-row inserts |
| `INSERTS` | tables of at most 16 columns, all INT or FLOAT, with no index |
| subscriptions of one connection | 16 |
| changes kept for `LOG` | the last 1,024 |
| connections | 1,024 unless `--max-conn` says otherwise |

## Behaviour to know

- **Data lives in memory.** The write-ahead log (`--wal-dir`) makes it survive a crash; without it, only `SAVE` does.
  By default the log is synced every 20 ms: a power cut can lose that much and the time the disk takes for two syncs
  (under a millisecond on an SSD, 0.1 to 0.7 s on a busy hard disk). `--wal-sync always` waits for the disk.
- **One write at a time.** Reads run side by side; a write waits for the reads in progress and holds the next ones. A
  long command holds up writes until it ends: a command has no time limit.
- **Deleted and replaced text** is given back in one go, now and then: when the text store has doubled, or little room
  is left. All clients wait meanwhile, 0.2 s for 100 MB of live text in a million rows (measured on one machine). Its
  memory is used again by the same database and not returned to the system. An open transaction puts it off.
- **A text that many rows share** (`UPDATES` sets it once for all of them) is kept once in memory. A snapshot has it
  once a row, so the file can be much larger than the memory. From a file of 512 MB or less, `LOAD` and a restart make
  a copy a row: the memory is then about the file's size. From a larger one they keep a text longer than 32 bytes once
  again; loading such a file takes about 1.6 times as long.
- **Files that cannot be read stop the server** at its start, with a message that names the file; nothing is changed. A
  snapshot ends with a checksum, so one that was changed is such a file, and `LOAD` refuses it. Snapshots of 1.1.0 and
  older have none: they are read as before, and a letter changed inside one is not noticed. A log that is damaged in its
  middle ends there; how much was cut off is said. Copy a database's `.cuttledb-snap` and `.cuttledb-wal` together: a
  snapshot without its log is not read. How to take a backup: [Back up and restore](https://mikedconcepcion.github.io/CuttleDB/docs/backup.md).
- **Near 2 GiB a restart can need more room than before.** Texts of tens of thousands of letters in several columns may
  be packed worse. The server then stops with the message above and the files are whole, but it cannot open them. Keep
  a database with such texts under 1 GiB.
- **One transaction writes to a database at a time.** From its first change to its end, writes from other connections
  wait up to 5 seconds (`CDB_BUSY_MS` sets the milliseconds) and are then refused. A connection that leaves a
  transaction open holds up every writer of that database. Other databases go on.
- **Reads are not isolated.** They never wait, and they see the changes of a transaction that is still open. There is
  no isolation level to choose.
- **Transactions** see their own changes and are taken back whole. An `INSERT`
  inside a transaction, and the `ROLLBACK` of a `DELETE`, drop the table's vector and text indexes. A text index is
  made again by the next search. A vector index is yours to build again; until then a search looks at every row.
- **Numbers are 64-bit doubles.** An `INT` column holds whole numbers under 2^53 (9,007,199,254,740,992) in magnitude,
  exactly, and refuses the rest. A `FLOAT` column holds 15 to 17 digits: 0.1 is the nearest double, as in most programs,
  so for money keep cents in an `INT` column. Larger or exact values belong in a text column.
- **`SUM` of a column with fractions reads the whole column**, about 5 ms a million rows; of whole numbers it is
  instant. Group sums and averages of whole numbers past 2^53 are rounded.
- **A small SQL**, with an exact list of what it takes and its own limits: [SQL](https://mikedconcepcion.github.io/CuttleDB/docs/sql.md). Programs written for SQLite
  or PostgreSQL do not run on it unchanged.
- **Security.** The server is meant for a trusted network or this machine. Off this machine, use `--auth` with a long
  random token, and TLS (an opt-in build).

## Where it is slower than others (measured on one machine; [Benchmarks](https://mikedconcepcion.github.io/CuttleDB/docs/benchmarks.md))

- Single-row inserts inside a transaction, reads of one row in a small table, and finding rows by an indexed word:
  SQLite is faster.
- Vector search one query at a time through an index, many queries at once, and building an index: FAISS is faster.
- Text search for several words or a rare word: Tantivy is faster.
- `GROUPBY` with 100,000 groups: DuckDB is faster (at ten million rows its 2.0.1; its 1.5.6 is level).

## Platforms

- **Windows, x86-64:** every test runs here.
- **Linux, x86-64:** GitHub builds it on Ubuntu 22.04 at every change and runs this repository's checks there. The
  replies to 134 recorded streams (7.35 million) are the same as on Windows; that longer comparison ran under WSL 1,
  Windows's own implementation of Linux's calls.
- **macOS and ARM:** not tested. On ARM the engine would be interpreted, far slower.
- There is no WebAssembly build of this engine.
