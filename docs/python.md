# cuttledb — Python client for CuttleDB

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

```bash
pip install cuttledb
```

```python
from cuttledb import CuttleDB, ColType

with CuttleDB.connect("127.0.0.1", 7780) as db:
    hid = db.open()
    tid = db.create(hid, "memory", [
        ("text",      ColType.STRING),
        ("embedding", ColType.VEC, 768),
    ])

    db.insert(hid, tid, ["hello world", [0.1] * 768])

    hits = db.knn(hid, tid, col=1, k=5, query=[0.1] * 768)
    for row_id, score in hits:
        print(score, db.get(hid, tid, row_id))
```

Or with SQL, values apart from the statement:

```python
db.sql(hid, "CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT, age INTEGER)")
db.sql_many(hid, "INSERT INTO people (name, age) VALUES (?, ?)", [("Ana", 31), ("Ben", None)])
for row in db.sql(hid, "SELECT name, age FROM people WHERE age > ?", (30,)).dicts():
    print(row["name"], row["age"])
```

What the SQL takes is listed in [SQL](https://mikedconcepcion.github.io/CuttleDB/docs/sql.md).

A CSV or JSON file goes into a table, which is made when it is not there, and a table or a `SELECT` goes out to one
([CSV and JSON files](https://mikedconcepcion.github.io/CuttleDB/docs/files.md)):

```bash
python -m cuttledb import people.csv
python -m cuttledb export "SELECT name, age FROM people" people.json
```

See the full feature set and use cases in the
[CuttleDB project README](https://github.com/mikedconcepcion/CuttleDB#readme).

## API surface

| Method | Returns | Notes |
|---|---|---|
| `CuttleDB.connect(host, port)` | `CuttleDB` | classmethod, returns connected client; use as context manager |
| `db.open()` | `int` | new handle id |
| `db.create(hid, name, [(col, type), …])` | `int` | new table id |
| `db.sql(hid, statement, values=())` | `SqlResult` | `.rows`, `.columns`, `.dicts()`, `.first()`; `.changed`, `.last_id` for a write |
| `db.sql_many(hid, statement, rows)` | `int` | one statement, many sets of values, pipelined; how many rows were changed |
| `db.import_file(hid, table, path)` | `int` | a CSV, JSON or JSONL file into a table: all of its rows or none |
| `db.export_file(hid, table_or_select, path)` | `int` | the other way; `import_text` and `export_text` do it with strings |
| `db.insert(hid, tid, values)` | `int` | new row id |
| `db.insert_batch(hid, tid, rows)` | `list[int]` | pipelined; bulk-load 1000 rows in <40ms |
| `db.get(hid, tid, row_id)` | `list[str]` | values returned as strings (no type coercion) |
| `db.count(hid, tid)` | `int` | O(1) |
| `db.sum / .min / .max(hid, tid, col)` | `float` | SUM O(1) for whole numbers; MIN/MAX SIMD |
| `db.fcount_gt(hid, tid, col, threshold)` | `int` | SIMD predicate scan |
| `db.select_gt(hid, tid, col, threshold)` | `list[list[str]]` | all matching rows |
| `db.knn(hid, tid, col, k, query)` | `list[(row_id, score)]` | cosine, sorted desc |
| `db.delete(hid, tid, row_id)` | `bool` | swap-with-last |
| `db.save(hid, path)` / `db.load(path)` | `str` / `int` | binary snapshot |
| `db.sub(hid, tid)` / `db.unsub(hid, tid)` | `str` | register/cancel push subscription |
| `db.poll_events(timeout)` | `list[Event]` | drain pending push events |
| `with db.stream_events() as events: …` | iterator | generator-style event loop |
| `db.log(hid, tid, since=0)` | `(cursor, events)` | per-table change ring buffer |
| `db.ping() / db.hello() / db.info() / db.stats(...)` | `str` / `dict` | server meta |

All methods raise `CuttleDBError` on `-ERR …` responses or protocol violations.

## Concurrency model

`CuttleDB` is **thread-compatible but not thread-safe** — calls serialize
through an internal lock, so multiple threads on one connection won't
corrupt the wire protocol, but they will not run in parallel either. For
parallel workloads, open one connection per worker. The server is
multi-client (thread-per-connection) so this scales.

## Subscriptions without a background thread

The Python SDK is intentionally single-threaded. For real-time push:

```python
db.sub(hid, tid)

# blocking loop with a poll interval
while True:
    for evt in db.poll_events(timeout=1.0):
        handle(evt)
```

Or the generator form:

```python
with db.stream_events(poll_interval=0.1) as events:
    for evt in events:
        handle(evt)
```

If you need true background push (callbacks fired from a reader thread),
wrap `poll_events` in your own thread — it's three lines.
