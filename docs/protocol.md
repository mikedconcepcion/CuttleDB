# CuttleDB Wire Protocol

A simple line-based ASCII protocol. Inspired by Redis's inline-command
form. One command per line. One response per line.

## Transports

CuttleDB speaks the **same line protocol** over three transports. Pick
whichever fits your client.

| Transport | When to use | Notes |
|---|---|---|
| **TCP** | Servers, daemons, Python, Node CLI | Default. `cuttledb-server --port 7780`, connect with raw TCP. |
| **WebSocket** | Browsers, mobile apps, anywhere TCP is unavailable | Same port — server auto-detects HTTP upgrade. One WS text message per command; a message from the server holds one or more whole responses. |
| **In-process** | A C program that links the library | `cdb_exec_line(line, out, cap)` of [`cdb.h`](https://github.com/mikedconcepcion/CuttleDB/blob/v1.2.0/trine/host/cdb.h). No socket. |

For raw TCP and WS, framing is identical at the message level:

- Client → Server: `VERB ARG1 ARG2 ARG3 ...\n` (any number of args, space-separated)
- Server → Client: `+OK <value>\r\n` (success) or `-ERR <message>\r\n` (failure)

Server accepts both `\n` and `\r\n` line endings. Server always emits `\r\n`.

A client may pipeline by sending multiple commands in one TCP packet —
all responses are batched in one packet back (server flushes only when
the recv buffer drains). WebSocket pipelining sends each command as one
text frame; responses are still grouped because the server only flushes
when its recv buffer drains.

A long response goes out in pieces as it is made. On a WebSocket the pieces
are the frames of one message (continuation frames, since 1.1.0), so a message
always ends at the end of a response, and a pushed event never comes between
two pieces of one, on any transport.

## Durability (WAL)

If the server is started with `--wal-dir <path>`, every successful
mutation is appended to a write-ahead log for that handle before the
client sees its `+OK` response. On restart against the same directory,
state is recovered automatically.

**A failed log write is never acknowledged** (since 1.0.0). If the log
cannot be opened, written, flushed or synced, the line replies
`-ERR wal` and the server exits with status 74, so memory never holds a
write the log lacks; a restart recovers the state before that line. An
embedded host replies `-ERR wal` to that line and to every later one.
0.9.0 replied `+OK` and lost the write.

With `--wal-sync interval=N`, a thread syncs the log every N ms, and no
connection waits for the disk (since 1.1.0). A write is synced within N ms
and the time the disk needs for two syncs, even when no other write follows
it. On a disk that does not keep up, a write that finds a line waiting for
more than N + 1,000 ms syncs the log itself, so the loss stays bounded.

```
cuttledb-server --port 7780 --wal-dir /var/lib/cuttledb
              --wal-sync interval=20      # default; alternatives: always, none
              --wal-checkpoint-mb 16      # default; snapshot+truncate at this size
```

Files in the WAL dir (per handle):

- `<hid>.cuttledb-wal` — append-only log of mutating wire-protocol lines,
  framed `[seq u32][len u32][payload][crc32 u32]`. The CRC catches
  partial writes from a crash; replay stops at the first bad frame.
- `<hid>.cuttledb-snap` — a snapshot, written when the log crosses the
  checkpoint size. At the start the snapshot is loaded first and the log is
  replayed on top. It is a `SAVE` file, its checksum included: the data, then
  the 8 bytes `CDBSUM01`, the CRC-32C of the data and that number's
  complement, both u32.

Every command that changes tables, rows or indexes is logged; reading
commands are not. A database made by `LOAD` is written to the folder at once,
and `CLOSE` removes a database's files.

Without `--wal-dir` the data lives in memory alone and is gone when the server
stops, except for what `SAVE` wrote.

## Authentication

If the server is started with `--auth <token>`, every new connection
starts **unauthenticated**. The only verbs accepted before AUTH are
`PING`, `HELLO`, and `AUTH` itself. Every other verb returns
`-ERR auth required`.

```
AUTH <token>
  → +OK authenticated         on match
  → -ERR auth failed          on mismatch
```

`HELLO` includes the literal `auth_required` token in its response when
the server is auth-gated, so clients can prompt for credentials before
issuing any commands:

```
HELLO
  → +OK cuttledb 1.2.0 proto 1                  (open server)
  → +OK cuttledb 1.2.0 proto 1 auth_required    (server with --auth)
```

A wrong token costs half a second, and the fifth on one connection closes it
(`--auth-tries N`). Without `--auth`, every connection may use every command.

### `TOKEN ADD <label> <token>` &nbsp;·&nbsp; `TOKEN LIST` &nbsp;·&nbsp; `TOKEN REVOKE <id>`

More tokens beside the one given with `--auth`, for the holder of that first one (others get `-ERR root_required`).
`TOKEN ADD` answers with the new token's id, which the audit log names beside each command.

### `AUDIT`

The path of today's audit log, for the holder of the first token, when the server runs with `--audit-dir`.

## STRING escape contract

STRING values may contain bytes that conflict with wire delimiters
(`,` inside row payload, `;` inside rowlist responses). Both the
client (on the way in) and the server (on the way out) backslash-
escape these bytes so the original payload round-trips losslessly.

**Five characters are escaped.** Implementations MUST match this set
or strings carrying these bytes will misalign column or row counts.

| Byte | Encoded as | Notes |
|---|---|---|
| `\` (backslash) | `\\` | Escape lead-in — must be first or it double-escapes later replacements |
| `,` (comma)     | `\,` | Column separator |
| `;` (semicolon) | `\;` | Row separator (rowlist responses only; harmless in single-row) |
| CR (`\r`)       | `\r` | Two characters: literal backslash + `r` |
| LF (`\n`)       | `\n` | Two characters: literal backslash + `n` |

In a response to `SQL` a field that is exactly `\N` is `NULL`, and `\E` starts the
reason why an answer broke off (see [`SQL`](#sql-hid-statement)). A
backslash in a text is itself sent doubled, so neither can be mistaken for one.

Any other `\<X>` sequence decodes to literal `X` — decoders MUST treat
unknown escapes as "skip the backslash, take the next byte verbatim"
so older decoders continue to parse newer encoders without breaking.

The wire-contract test suite (`adapters/python/tests/test_wire_contract.py`
and `adapters/tests/wire_contract.mjs`) pins every escape character
end-to-end through `INSERT` → `GET` and `INSERT` → `SELECT_GT`. New
adapters MUST run an equivalent contract test.

## Type tags (for `CREATE`)

| Code | Meaning |
|---|---|
| `0` | int: a whole number under 2^53 in magnitude, kept exactly |
| `1` | float: a 64-bit double, returned whole when it is whole, else as the shortest text of 15 to 17 digits that reads back as the same double |
| `2` | string: up to 65,528 bytes of UTF-8 |
| `3:dim` | vector — fixed `dim` f32 floats per row. SIMD cosine search via `KNN`. |
| `4` | datetime: whole milliseconds since 1970 (UTC), given as ISO 8601 text or as that number, returned as ISO 8601 |

## Numbers

Since 1.1.0 a number is read as it is written, in a row's fields, in the values of `UPDATE` and `UPDR`, and in the
limits of `UPDATE`, `UPDATES`, `DELW`, `FCOUNT` and `SELGT`:

- An optional sign, digits with at most one point, an optional exponent; spaces around it are passed over. An empty or
  missing field of a row is 0.
- Anything else is refused and nothing is changed: text, `nan`, `inf`, hexadecimal, a number too large for a double, a
  fraction for an `int` column. The reply is `-ERR bad number: column N` (`N` counts from 0); for a limit, `-ERR bad`.
- `SUM` and averages are returned whole when they are whole, else with 15 digits; `MIN`, `MAX` and group keys as a
  cell is.
- `FINDC`, `HAVING` and filter expressions always read fractions. In `FINDC` and `HAVING` text still counts as 0.

0.9.0 and 1.0.0 read every one of these as a 32-bit whole number: `2.75` was stored as 2, `3000000000` as -1294967296,
`abc` as 0. See [Upgrading from 0.9.0](https://mikedconcepcion.github.io/CuttleDB/docs/upgrading.md).

## Verbs

### `PING`

Connection health check. Always responds `+OK PONG`.

- Request:  `PING`
- Response: `+OK PONG`

### `HELLO`

Protocol version negotiation. Issue on connect to verify compatibility.

- Request:  `HELLO`
- Response: `+OK cuttledb <version> proto <proto_version>` &nbsp;·&nbsp; e.g. `+OK cuttledb 1.2.0 proto 1`

If your client requires a minimum protocol version, parse the `proto` field
and refuse to operate on older servers. Backward-incompatible protocol
changes bump `proto`; additive changes (new verbs) do not.

### `INFO`

Server-level summary in a single line of `key=value` pairs. Use for health
dashboards and monitoring.

- Request:  `INFO`
- Response: `+OK version=<v> uptime_ms=<n> handles=<n> tables=<n> rows=<n> events=<n>`

### `STATS [hid] [tid]`

Counters at three scopes:

- No args — aggregate across all handles:
  `+OK handles=N tables=N rows=N events=N`
- One arg (hid) — per-handle:
  `+OK hid=<hid> tables=N rows=N events=N`
- Two args (hid + tid) — per-table:
  `+OK hid=<hid> tid=<tid> name=<name> cols=N rows=N events=N subs_global=N`

`events` counts entries written to the change feed (used for `LOG` cursors).
`subs_global` is the total live TCP connections registered with the server.

### `OPEN`

Make a new, empty database. The number it answers, the handle, names the database in every other command. A server
holds up to 256 databases of 256 tables each.

- Request:  `OPEN`
- Response: `+OK <hid>` where `<hid>` is a small non-negative integer.

### `CLOSE <hid>`

Release a handle. All of its tables, columns, and underlying buffers are
freed; the handle id may be reused by a later `OPEN`. Existing
subscriptions on tables of the closed handle stay registered on their
connections but become inert (broadcasts will miss).

- Request:  `CLOSE 0`
- Response: `+OK` (handle freed) or `-ERR bad` (unknown / already freed)

### `CREATE <hid> <name> <col1>:<type1>,<col2>:<type2>,...`

Create a table within a handle. Returns the table id (0-based within
the handle).

- Request:  `CREATE 0 users name:2,dept:2,salary:0`
- Response: `+OK 0`

### `INSERT <hid> <tid> <v1>,<v2>,<v3>`

Insert a row. Values are positional in column order. Numeric values
are read as [Numbers](#numbers) says. String values are raw text up to the next
`,` or end-of-line. Returns the new row's id.

- Request:  `INSERT 0 0 Alice,Eng,100000`
- Response: `+OK 0`

### `INSERTS <hid> <tid> <row>;<row>;...`

Store many rows from one line, all of them or none. For tables of at most 16 columns, all int or float, with no
index. Since 1.1.0.

- Request:  `INSERTS 0 3 1,2.5;3,4;5,6`
- Response: `+OK 0 3` (the first row's id, and how many rows)

### `BEGIN` / `COMMIT` / `ROLLBACK`

A transaction belongs to its connection. What it changes goes to the log as one unit at `COMMIT`; `ROLLBACK` takes
it all back.

```
BEGIN              → +OK                          (or -ERR already in tx)
COMMIT             → +OK <num_ops>                (or -ERR not in tx)
ROLLBACK           → +OK <num_ops>                (or -ERR not in tx)
```

**Atomicity guarantee.** A COMMIT writes all the tx's mutations to the
WAL wrapped in `_TXB` / `_TXC` marker frames. On recovery, frames
between `_TXB` and `_TXC` are buffered and applied as a unit; a crash
between the markers leaves no `_TXC`, and replay discards the partial.

**What it covers.** Every command that writes rows, and `CREATE`, `INDEX` and `ALTER`.

- A transaction holds to one database. A write to another answers `-ERR tx cross-handle`.
- It holds up to 4,096 changes. Past that a write answers `-ERR tx full` and changes nothing.
- There is no transaction inside a transaction: `BEGIN` answers `-ERR already in tx`.
- Since 1.1.0 the first change takes the database until the transaction ends. A write from another connection, a
  `CLOSE` or a `SAVE` waits for that end, `CDB_BUSY_MS` milliseconds at most (5,000 unless you set it), and then
  answers `-ERR busy` with nothing changed. Reads and searches do not wait, and see the changes made so far.
- An `INSERT` inside a transaction, and since 1.1.0 the `ROLLBACK` of a `DELETE`, drop the table's HNSW and BM25
  indexes. A word search makes its index anew; a vector search looks at every row until `INDEX` is given again.

### `ALTER <hid> <tid> ADD <name>:<type>[:dim]`

Add a column to an existing table. Returns the index of the new column.
Existing rows are backfilled with defaults: `0` for numeric, empty
string for string, zero-vector for VEC.

```
ALTER 0 0 ADD salary:0           → +OK 2
ALTER 0 0 ADD email:2            → +OK 3
ALTER 0 0 ADD emb:3:768          → +OK 4
```

A table has at most 32 columns.

### `INDEX <hid> <tid> <col>`

Build a secondary index on a string column. After this call, point
lookups via `FIND` are O(1) average instead of O(N). The index is
maintained automatically on `INSERT` and `DELETE` — no manual rebuild
needed. Idempotent: re-indexing an already-indexed column drops and
recreates the index.

- Request:  `INDEX 0 0 0`
- Response: `+OK 1247` (rows indexed)

For string columns. A number column is found through an index over several columns, below.

### `INDEX <hid> <tid> <c0> <c1> [<c2>...]` &nbsp;·&nbsp; `FINDC <hid> <tid> <ncols> <c0> <c1>... <v0>␟<v1>...`

An index over two to eight columns together, number and string columns alike, at most eight a table. `FINDC` finds the
rows where every column equals its value. The values run to the end of the line with a byte 0x1F between them (shown as
`␟`), so they may hold spaces and commas. Without an index over the same columns in the same order, every row is read.

- Request:  `INDEX 0 0 0 1` &nbsp;·&nbsp; Response: `+OK 4` (rows indexed)
- Request:  `FINDC 0 0 2 0 1 north␟4` &nbsp;·&nbsp; Response: `+OK [2]`

### `INDEX <hid> <tid> <col> HNSW [M=<n>] [ef_construction=<n>]`

An approximate index for a vector column. From then on `KNN` and `SEARCH` use it, and `INSERT` and `DELETE` keep it up
to date. `M` is 1 to 63 (16 when not given), `ef_construction` 1 to 2,000 (200). Snapshots carry it.

### `INDEX <hid> <tid> <col> BM25 [k1=<x>] [b=<x>]`

An index of the words of a string column, for `LSEARCH`, `SEARCH` and `BSEARCH`. The first search makes one by itself;
give the command to choose `k1` (1.5) and `b` (0.75).

### `FIND <hid> <tid> <col> <value>`

Point lookup: return all row IDs where `col == value`. Uses the
secondary index if present (O(1) avg), otherwise falls back to a linear
scan. The value runs to end-of-line and may contain spaces, but **not
commas** (the wire protocol uses `,` as the `INSERT` field delimiter).

- Request:  `FIND 0 0 0 alice`
- Response: `+OK [0;2;5]`

Empty result: `+OK []`.

### `UPDATE <hid> <tid> <set_col> <set_val> <pred_col> <op> <thr>`

Set `set_col = set_val` for every row where `pred_col {op} thr`.
`op`: `0`=GT, `1`=LT, `2`=EQ. Returns the number of rows updated.

Each updated row emits a `U` entry in the change log and a `>EVT … UPD`
broadcast to subscribers — same as if every row were updated individually.
Cached aggregates (`SUM`) are kept in sync.

- Request:  `UPDATE 0 0 1 999 1 0 30`  (set col1=999 where col1 > 30)
- Response: `+OK 5`

Both `set_col` and `pred_col` must be numeric. `set_val` and `thr` are
read as [Numbers](#numbers) says.

### `UPDATES <hid> <tid> <set_col> <pred_col> <op> <thr> <text>`

The same for a string column. The text runs to the end of the line. Mind the order: the text comes last.

- Request:  `UPDATES 0 0 0 1 0 20 far`  (set col0='far' where col1 > 20)
- Response: `+OK 1`

### `UPDR <hid> <tid> <row_id> <col> <value>` &nbsp;·&nbsp; `UPDRS <hid> <tid> <row_id> <col> <text>`

Set one cell of one row, a number with `UPDR` and a text with `UPDRS`. Answers `+OK 1`.

### `DELW <hid> <tid> <pred_col> <op> <thr>`

Delete every row where `pred_col {op} thr`. `op`: `0`=GT, `1`=LT, `2`=EQ.
Returns the number of rows deleted.

Each deletion emits a `D` log entry and `>EVT … DEL` broadcast. Server
collects matching row ids first, then deletes in descending order so that
swap-with-last doesn't skip any matching row.

- Request:  `DELW 0 0 1 0 100`  (delete where col1 > 100)
- Response: `+OK 3`

### `DELETE <hid> <tid> <row_id>`

Delete a single row by id (swap-with-last semantics; remaining row ids may
shift). Updates cached aggregates, writes a `D` entry to the change log,
and broadcasts a `>EVT … DEL` to subscribers.

- Request:  `DELETE 0 0 5`
- Response: `+OK 1` (row removed) or `+OK 0` (row id out of range / table missing)

`DELW` deletes by a condition.

### `GET <hid> <tid> <row_id>`

Fetch a row by id. Returns `<v1>,<v2>,<v3>` comma-joined.

- Request:  `GET 0 0 0`
- Response: `+OK Alice,Eng,100000`

For an out-of-range row id: `-ERR not found`.

### `COUNT <hid> <tid>`

Number of live rows in the table.

- Request:  `COUNT 0 0`
- Response: `+OK 2`

### `SUM <hid> <tid> <col>` &nbsp;·&nbsp; `MIN <hid> <tid> <col>` &nbsp;·&nbsp; `MAX <hid> <tid> <col>`

Aggregate a numeric column. `SUM` is O(1) for a column of whole numbers
(a running sum, kept on insert and update); a column that was ever given a
fraction, or a number of 2^31 or more, is added up from its cells with the
rounding errors kept, about 5 ms for a million rows. `MIN`/`MAX` are O(N) with AVX2 SIMD reduction.

- Request:  `SUM 0 0 2`
- Response: `+OK 175000`

### `FCOUNT <hid> <tid> <col> <threshold>`

Count rows where the numeric column is **strictly greater than** the
threshold. AVX2 SIMD predicate scan.

- Request:  `FCOUNT 0 0 2 50000`
- Response: `+OK 2`

### `SELGT <hid> <tid> <col> <threshold>`

Return all rows where the numeric column is strictly greater than the
threshold, serialized as `[row1;row2;...]` with each row in the same
format as `GET`.

- Request:  `SELGT 0 0 2 80000`
- Response: `+OK [Alice,Eng,100000]`

An empty result is `+OK []`.

### `SUB <hid> <tid>` &nbsp;·&nbsp; `UNSUB <hid> <tid>`

Subscribe to real-time change events on a table. Server sends a
`>EVT` line for every INSERT/UPDATE/DELETE on the table.

- Request:  `SUB 0 0`
- Response: `+OK subscribed 0 0`
- Server pushes (async): `>EVT 0 0 5 INS` &nbsp; (hid, tid, row_id, op)

The operations are `INS`, `DEL` and `UPD`. An event never waits for its reader: a subscriber that stops reading is
disconnected, and has to connect and subscribe again. A connection holds up to 16 subscriptions.

Events come with each statement, also inside a transaction that is still open, and a `ROLLBACK` tells of every row it
takes back: `DEL` for a row it removes again, `INS` for a deleted row it restores and, since 1.1.0, `UPD` for a changed
cell. `DEL r` means that the last row now stands at `r`. When `INS r` names a place that was taken, the row that stood
there has moved to the end.

Unsubscribe with `UNSUB <hid> <tid>` → `+OK unsubscribed`. Closing the
TCP connection clears all subscriptions.

### `LOG <hid> <tid> [since_count]`

Per-table change feed. Returns events from the ring buffer (last 1024
events kept). The cursor is the integer at the start of the response —
pass it as `since_count` to tail.

- Request:  `LOG 0 0`
- Response: `+OK 5 [ts:row_id:op;ts:row_id:op;...]`
  - `5` is `count_so_far` (total events ever; use as next cursor)
  - `ts` is process-monotonic milliseconds
  - `op` is `I` (insert), `D` (delete), `U` (update)
- Tail: `LOG 0 0 4` → only events with id ≥ 4

### `KNN <hid> <tid> <col> <k> <query_vec>`

Top-k cosine similarity over a VEC column. The query vector is
pipe-separated f32 floats matching the column's `dim`.

- Request:  `KNN 0 0 1 5 0.1|0.2|0.3|0.4`
- Response: `+OK [row_id:score;row_id:score;...]` (sorted by score desc)

`WHERE <col> <op> <value> [AND ...]` after the vector keeps the rows that fit, with up to eight conditions. The
operators are `= != < <= > >=`; a text stands in double quotes.

- Request:  `KNN 0 0 1 5 0.1|0.2|0.3|0.4 WHERE 4="kernel" AND 5>3`

### `LSEARCH <hid> <tid> <col> <k> <words>`

The `k` rows of a string column that fit the words best (BM25), best first. A row needs one of the words, not all.

- Request:  `LSEARCH 0 2 0 5 red boat`
- Response: `+OK [0:0.8755;1:0.1823]` (row, score)

### `SEARCH <hid> <tid> <vec_col> <text_col> <k> <query_vec> ||| <words> [WHERE ...]`

Both searches in one: a vector search and a word search, merged by the rows' places in each (reciprocal rank fusion:
1 / (60 + place), added up). The score orders the rows and says nothing more. `WHERE` is `KNN`'s.

- Request:  `SEARCH 0 2 1 0 5 1|0|0 ||| boat`
- Response: `+OK [0:0.032787;1:0.016129]`

### `BSEARCH <hid> <tid> <k> <expression>`

Conditions joined by `AND`, `OR` and parentheses, with searches among them: `<col>~"words"` for words and
`<col>~V[v1|v2|...]` for a vector. With a search in it the best come first, else the rows come in their order.

- Request:  `BSEARCH 0 2 5 (2>5 OR 0="a red car") AND 1~V[1|0|0]`
- Response: `+OK [1:0.016129]`

### `GROUPBY <hid> <tid> <col> <agg> [<agg_col>] [BY <col>...] [HAVING <op> <n>] [ORDER <field> <dir>] [LIMIT <n>]`

One value for each group of rows with the same `col`. `agg` is `0` count, `1` sum, `2` min, `3` max, `4` average, over
the number column `agg_col` (a count needs none). `BY` adds columns to the group's key.

- `HAVING` keeps the groups whose value passes (`op`: `0` above, `1` below, `2` equal).
- `ORDER` sorts by `0` the key or `1` the value, `0` rising or `1` falling. Without it groups come in the order they
  first appear.

```
GROUPBY 0 0 0 1 1                        → +OK ["north":7;"south":5;"east":1]
GROUPBY 0 0 0 4 2 ORDER 1 1 LIMIT 2      → +OK ["east":9;"north":2.25]
GROUPBY 0 0 0 1 1 BY 1                   → +OK ["north"|3:3;"south"|5:5;"north"|4:4;"east"|1:1]
```

### `JOIN <hid> <tid> <col> <hid2> <tid2> <col2> [TYPE <t>] [OP <op>]`

The pairs of rows, one of each table, whose columns match. `TYPE` is `0` inner, `1` left, `2` right, `3` full, and `-1`
stands for the missing side. `OP` is `2` equal (when not given), `0` above, `1` below. Two strings match, or two
numbers. Answers with row ids; read the rows with `GET`, or ask in [SQL](#sql-hid-statement).

- Request:  `JOIN 0 0 0 0 1 0 TYPE 1`
- Response: `+OK [0,0;1,-1;2,0;3,-1]`

### `SAVE <hid> <path>` &nbsp;·&nbsp; `LOAD <path>`

`SAVE` writes the whole database to one file, with its indexes (what `INDEX` made on one string column excepted), and
answers with the number of tables. The file is written beside the old one and takes its place when it is whole. `LOAD`
reads one into a new database and answers with its handle. The file ends with a checksum of the rest, and `LOAD`
refuses a changed one with `-ERR damaged`; files of 1.1.0 and older have none and load as before.
[Back up and restore](https://mikedconcepcion.github.io/CuttleDB/docs/backup.md) shows both in use. Paths are relative and stay inside the data folder (`--data-dir`, or
where the server was started), unless the server runs with `--file-paths any`.

### `SQL <hid> <statement>`

One SQL statement. What it takes is listed in [SQL](https://mikedconcepcion.github.io/CuttleDB/docs/sql.md). Since 1.1.0.

- Request:  `SQL 0 SELECT id, name FROM people WHERE age > 30 ORDER BY id`
- Response: `+OK [id:0,name:2;1,Ana;4,Dan]`

**The statement** is the rest of the line. Four bytes in it travel escaped: `\` as `\\`, LF as `\n`, CR as `\r` and
the byte 0x1F as `\s`.

**Values** stand in the statement as `?`, `?1` or `$1` and follow it, each after a byte 0x1F: `n` for NULL, `i` or `f`
and a number, `s` and a text (escaped as the statement is). They are never read as SQL. Shown here with `␟` for 0x1F:

```
SQL 0 INSERT INTO people (name, age) VALUES (?, ?)␟sO'Hara␟i44
```

**Rows** come as `+OK [name:type,...;value,value;...]`: the columns first, with the type tags above (`5` for a column
that is NULL alone), then a row after each `;`. Names and values carry the five escapes above, and NULL is `\N`. With no
row the reply is the columns alone.

**A statement that changes something** answers `+OK <rows changed> <last id>`: the last number that an
`INTEGER PRIMARY KEY` gave, or 0.

**A refusal** is `-ERR sql: <reason>`, often with the word it stopped at: `-ERR sql: no such column, near "nmae"`.
Nothing was changed. When an answer fails after a part of it was sent, it ends with `\Esql: <reason>` in place of the
closing `]`, after the last whole row. A reply that ends with neither was cut on its way.

### Errors

| Response | Meaning |
|---|---|
| `-ERR empty` | line had no content |
| `-ERR bad` | an unknown command, malformed arguments or an id out of range |
| `-ERR bad number: column N` | text, or a number the column cannot hold; nothing was changed |
| `-ERR sql: ...` | a refused SQL statement, with the reason |
| `-ERR not found` | row id out of range |
| `-ERR wal` | the write-ahead log could not take the write; nothing was acknowledged, and the server stops (exit status 74). Since 1.0.0 |
| `-ERR damaged: ...` | `LOAD` of a file whose checksum is wrong; no database was made from it |
| `-ERR memory` | the system had no memory for this connection's engine; the line did nothing, the connection stays open, and a later line may succeed. Since 1.1.0 |
| `-ERR oom` | the command needs more than its 32 MiB of working memory |
| `-ERR handle full` | the database has reached 2 GiB; nothing was changed |
| `-ERR tx full`, `-ERR tx cross-handle`, `-ERR already in tx`, `-ERR not in tx` | see `BEGIN` |
| `-ERR busy: ...` | another connection's transaction has held the database for the whole wait; nothing was changed, try again. Since 1.1.0 |
| `-ERR auth required`, `-ERR auth failed`, `-ERR root_required` | see [Authentication](#authentication) |
| `-ERR rate limit`, `-ERR max_conn` | over `--rate-limit` or `--max-conn` |

## Pipelining

```
Client sends (single packet):
  OPEN
  CREATE 0 t v:0
  INSERT 0 0 100
  INSERT 0 0 200
  SUM 0 0 0

Server responds (single packet):
  +OK 0
  +OK 0
  +OK 0
  +OK 1
  +OK 300
```

The server batches responses internally until its recv buffer drains,
then flushes in one syscall. With `TCP_NODELAY` on the accepted client,
that's one packet of N responses.

## HTTP on the same port

`GET /health` answers `200` while the server runs, for a load balancer or Kubernetes. `GET /metrics` gives counters in
Prometheus' text form. Both answer without a token.

## Limits

Sizes and behaviour to plan around: [Limits](https://mikedconcepcion.github.io/CuttleDB/docs/limits.md).
