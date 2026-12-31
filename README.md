# CuttleDB

[![PyPI](https://img.shields.io/pypi/v/cuttledb?label=PyPI)](https://pypi.org/project/cuttledb/)
[![npm](https://img.shields.io/npm/v/cuttledb?label=npm)](https://www.npmjs.com/package/cuttledb)
[![CI](https://img.shields.io/github/actions/workflow/status/mikedconcepcion/CuttleDB/ci.yml?branch=main&label=CI)](https://github.com/mikedconcepcion/CuttleDB/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**Insert once. Find it by word, find it by meaning, and hear about it the moment it changes.**

CuttleDB is one small program that does the work of a database, a search engine, a vector store and a live feed, and you
talk to it in SQL.

[Website](https://mikedconcepcion.github.io/CuttleDB/) |
works best with [CuttleSearch](https://github.com/mikedconcepcion/CuttleSearch) |
runs on [Trine](https://github.com/mikedconcepcion/Trine)

## The deleted note that keeps coming back

Someone deletes a note in your app. The database forgets it at once, but the search engine shows it for another minute,
the vector store still hands it to your AI assistant, and the other open window has no idea anything happened.

Nobody wrote a bug. The app keeps four copies of one note, and copies drift apart.

CuttleDB keeps one. Delete the note and the very next search can't find it, by word or by meaning, and every screen that
follows the table has been told.

## Who it's for

- Your AI agent has to remember things, and forget them when it's told to.
- You're shipping a desktop tool or a small web service, and you'd rather run one file than four services.
- Your screens should follow the data without asking for it every second.
- Your data is private. It stays on the machine you run CuttleDB on, and the server calls no one.

Its SQL is a small one ([the whole list](docs/SQL.md)): tables, joins, grouping and transactions are in, queries inside
queries aren't, and an app written for SQLite or PostgreSQL won't run on it unchanged. It's also the wrong tool if one
database outgrows 2 GiB of memory, or if the data must live on several machines at once.

## Try it

Take the program for your system from the [releases](https://github.com/mikedconcepcion/CuttleDB/releases/latest), save
it as `cuttledb-server` (`cuttledb-server.exe` on Windows), then:

```bash
mkdir data                                          # the folder must be there first
./cuttledb-server --port 7780 --wal-dir ./data      # without --wal-dir nothing is kept on disk
```

**Python**, `pip install cuttledb`:

```python
from cuttledb import CuttleDB

with CuttleDB.connect("127.0.0.1", 7780) as db:
    h = db.open()
    db.sql(h, "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT, meaning VECTOR(3))")
    db.sub(h, 0)                                     # follow the first table

    add = "INSERT INTO notes (body, meaning) VALUES (?, ?)"
    db.sql(h, add, ["a red fox crosses the river", [0.1, 0.9, 0.2]])
    db.sql(h, add, ["the lazy dog sleeps", [0.8, 0.1, 0.3]])

    by_word = "SELECT id, body FROM notes WHERE body MATCH ?"
    by_meaning = "SELECT id, body FROM notes ORDER BY meaning <=> ? LIMIT 1"
    print(db.sql(h, by_word, ["fox"]).rows)          # [(1, 'a red fox crosses the river')]
    print(db.sql(h, by_meaning, [[0.1, 0.8, 0.2]]).rows)      # the same note

    db.sql(h, "DELETE FROM notes WHERE id = 1")
    print(db.sql(h, by_word, ["fox"]).rows)          # []: gone at once
    print(db.poll_events(1.0))                       # two rows arrived, one left
```

The numbers in `meaning` come from an embedding model of your choice; three of them keep the example short. What your
users type goes in where the `?` stands and is never read as SQL.

**JavaScript** (Node 18 or later, ES modules), `npm install cuttledb`:

```js
import { CuttleDB } from "cuttledb";

const db = new CuttleDB({ transport: "tcp", host: "127.0.0.1", port: 7780 });
await db.connect();
const h = await db.open();
await db.sql(h, "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT, price REAL)");

db.on("event", (e) => console.log("changed:", e));
await db.sub(h, 0);
await db.sql(h, "INSERT INTO notes (body, price) VALUES (?, ?)", ["hello", 2.75]);
console.log((await db.sql(h, "SELECT * FROM notes WHERE price < ?", [3])).rows);
```

**From a CSV or JSON file**, with the Python client:

```bash
python -m cuttledb import people.csv                # makes the table, each column's type taken from its values
python -m cuttledb export "SELECT name, score FROM people ORDER BY score DESC" best.json
```

All rows go in, or none and the error names the line. Both clients do the same from a program
([docs/FILES.md](docs/FILES.md)).

## More search, with CuttleSearch

`MATCH` finds whole words, so a search for *foxes* misses the note about a fox.
[CuttleSearch](https://github.com/mikedconcepcion/CuttleSearch) (1.0.0 or later) finds it. It's a search server of its
own that knows English word endings, exact phrases and the beginnings of words, and your website can call it over HTTP.
Start it beside CuttleDB and name the table:

```bash
cuttlesearch-host-nodb cuttledb:127.0.0.1:7780/notes --http 8787
```

CuttleSearch takes documents from any database, and CuttleDB is the one it works with best, because it's the only one
whose tables it follows as they change. Insert a note, and searches show it a moment later. Our Python and JavaScript
packages have a client for it, `CuttleSearchClient` ([adapters/README.md](adapters/README.md)).

## Speed

Timed beside a strong tool of each kind on one desktop PC, it wins some and loses some. Both are here, with the faster
side in bold. [docs/BENCHMARKS.md](docs/BENCHMARKS.md) has every figure and how it was measured.

| | CuttleDB | the other |
|---|---|---|
| insert a row and commit, logged to an SSD | **4.2 µs** | SQLite 11.5 µs |
| insert rows, 1,000 a transaction | 1.4 µs | **SQLite 0.5 µs** |
| sums in 100 groups, a million rows | **0.7 ms** | DuckDB 1.3 ms |
| sums in 100,000 groups, a million rows | 28 ms | **DuckDB 23 ms** |
| text search, three words, 60,000 passages | 124 µs | **Tantivy 76 µs**, SQLite FTS5 5,381 µs |
| text search, one common word | **43 µs** | Tantivy 65 µs |
| vector search through an index, 384 dimensions | 0.64 ms | **FAISS 0.23 ms** |

These are times inside one process. Over a connection, the trip comes on top.

## Good to know

- Under the SQL there are short, faster commands ([PROTOCOL.md](PROTOCOL.md)), and the Python and JavaScript clients
  have a call for each. A C program can link the whole engine and skip the server.
- It listens on your own machine until you say otherwise. To let other machines in, use `--bind` with `--auth` and a
  long random token, on a network you trust.
- Data lives in memory, with a log on disk that brings it back after a crash. The log is written every 20 ms, so a
  power cut can lose the last moment; `--wal-sync always` waits for the disk at every commit.
- One write runs at a time, and reads run side by side.

[docs/LIMITS.md](docs/LIMITS.md) has the whole list.

## More

| | |
|---|---|
| [docs/SQL.md](docs/SQL.md) | the SQL it takes, and where it differs from SQLite |
| [docs/FILES.md](docs/FILES.md) | CSV and JSON files, in and out |
| [PROTOCOL.md](PROTOCOL.md) | every command, with its answer |
| [docs/BACKUP.md](docs/BACKUP.md) | taking a backup, checking it, restoring it |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | running it on a server |
| [docs/UPGRADING.md](docs/UPGRADING.md) | **coming from 0.9.0: read this first**, numbers behave differently |
| [trine/README.md](trine/README.md) | building it from source, and the C library |
| [SECURITY.md](SECURITY.md) | checking a download's signature, reporting a fault |

The engine is written in the assembly language of [Trine](https://github.com/mikedconcepcion/Trine), a sandboxed virtual
machine that compiles it to machine code at start. The server around it is C.

## Licence

Apache-2.0 ([LICENSE](LICENSE)).
