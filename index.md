# CuttleDB

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

## What is CuttleDB?

**CuttleDB** is an open-source database server for one machine. Each row it holds can be found by value, by the words in
it and by its meaning, and any program that follows a table is told when a row changes. It keeps the data in memory,
with a log on disk that brings it back after a crash, and you talk to it in a small SQL.

It exists because of the deleted note that keeps coming back. Someone deletes a note in your app. The database forgets
it at once, but the search engine shows it for another minute, the vector store still hands it to your AI assistant, and
the other open window has no idea anything happened. The app keeps four copies of one note, and copies drift apart.

CuttleDB keeps one. Delete the note and the very next search can't find it, by word or by meaning.

## Who is it for?

- **AI agents** that have to remember things, and forget them when they're told to. The
  [agent memory guide](https://mikedconcepcion.github.io/CuttleDB/guides/agent-memory.md) is one program you can run.
- **Desktop tools and small web services** whose makers would rather run one file than four services.
- **Screens that follow the data** without asking for it every second.
- **Private data.** It stays on the machine you run CuttleDB on, and the server calls no one.

## When should you choose something else?

Its SQL is a small one ([the whole list](https://mikedconcepcion.github.io/CuttleDB/docs/sql.md)). Tables, joins, grouping and transactions are in, queries inside
queries aren't, and an app written for SQLite or PostgreSQL won't run on it unchanged. It's also the wrong tool if one
database outgrows 2 GiB of memory, or if the data must live on several machines at once.
[Every limit is on one page](https://mikedconcepcion.github.io/CuttleDB/docs/limits.md).

## Install

Version 1.1.0 is not released yet, so for now you build it. You need Python 3 and a C compiler (Linux: `clang`;
Windows: MSYS2's mingw64 `gcc`, in its shell).

```bash
git clone --branch release-1.1.0 https://github.com/mikedconcepcion/CuttleDB
git clone --branch v1.1.2 https://github.com/mikedconcepcion/Trine Trine-1.1.2
export CC=clang TRINE_SRC="$PWD/Trine-1.1.2"        # on Windows the next line instead
# export CC=gcc TRINE_SRC="$(cygpath -m "$PWD")/Trine-1.1.2"
sh CuttleDB/trine/host/build.sh

mkdir data                                          # the folder must be there first
CuttleDB/trine/build/cuttledb-server --port 7780 --wal-dir ./data

pip install ./CuttleDB/adapters/python              # the Python client
npm install ./CuttleDB/adapters                     # the JavaScript client
```

## Try it in Python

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

## Try it in JavaScript

Node 18 or later, ES modules:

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

## Load a CSV or JSON file

```bash
python -m cuttledb import people.csv                # makes the table, each column's type taken from its values
python -m cuttledb export "SELECT name, score FROM people ORDER BY score DESC" best.json
```

All rows go in, or none and the error names the line.

[CSV and JSON files](https://mikedconcepcion.github.io/CuttleDB/docs/files.md) says which type each column gets and what happens to a line that doesn't fit.

## How fast is CuttleDB?

Timed beside a strong tool of each kind on one desktop PC on 2026-12-30, it wins some and loses some. The faster side
is in bold, and these are times inside one process; over a connection, the trip comes on top.

| | CuttleDB | the other |
|---|---|---|
| insert a row and commit, logged to an SSD | **4.2 µs** | SQLite 11.5 µs |
| insert rows, 1,000 a transaction | 1.4 µs | **SQLite 0.5 µs** |
| sums in 100 groups, a million rows | **0.7 ms** | DuckDB 1.3 ms |
| sums in 100,000 groups, a million rows | 28 ms | **DuckDB 23 ms** |
| text search, three words, 60,000 passages | 124 µs | **Tantivy 76 µs**, SQLite FTS5 5,381 µs |
| text search, one common word | **43 µs** | Tantivy 65 µs |
| vector search through an index, 384 dimensions | 0.64 ms | **FAISS 0.23 ms** |

[How the speeds were measured](https://mikedconcepcion.github.io/CuttleDB/docs/benchmarks.md) has every figure, the machine and the versions.

## How does it work?

The engine is written in the assembly language of [Trine](https://github.com/mikedconcepcion/Trine), a sandboxed
virtual machine that compiles it to machine code at start. The server around it is C. One write runs at a time and
reads run side by side, while large scans spread over the machine's cores by themselves.
[How CuttleDB is built](https://mikedconcepcion.github.io/CuttleDB/docs/architecture.md) has the drawing.

## Questions people ask

### Is CuttleDB free and open source?

Yes. CuttleDB is open source under Apache-2.0, for commercial use too. Since 1.1.0 the whole source is public: the engine, the server and the Python and JavaScript clients.

### Does CuttleDB speak SQL?

Yes, a small SQL. It has tables with keys and defaults, INSERT, UPDATE, DELETE, transactions, and SELECT with joins, grouping, sorting and limits. Search by word (MATCH) and by meaning (`<=>`) works inside the same SELECT. Queries inside queries, UNION, views, triggers and foreign keys are not in it.

### What is the difference between CuttleDB and SQLite?

SQLite is a library that runs inside your program and has a far larger SQL. CuttleDB is a server that several programs connect to, and it adds vector search and a live feed of changes. In our timings CuttleDB was faster at single logged inserts, and SQLite at inserting 1,000 rows a transaction.

### Can CuttleDB replace a vector database?

On one machine, for vectors that fit in memory, yes: a VECTOR column sits beside the row's other columns, with an optional HNSW index. A database holds up to 2 GiB. If you need vectors spread over many machines, choose a distributed vector database, and if you need nearest neighbours and nothing else, FAISS searched its index faster in our timings.

### Does the data survive a crash?

Yes, when the server runs with --wal-dir, which keeps a log on disk. The log is written every 20 ms, so a power cut can lose the last moment; --wal-sync always waits for the disk at every commit. Without --wal-dir nothing is kept on disk unless you save it.

### Which languages can use CuttleDB?

Python and JavaScript or TypeScript have clients, cuttledb on PyPI and on npm. Any other language can open a socket and send one line of text for each command. A C program can link the engine as a library and skip the server.

### Which systems does CuttleDB run on?

Windows and Linux on x86-64 processors. macOS and ARM are not tested.

### How do I give an AI agent a memory with CuttleDB?

Make a table with a TEXT column for the note and a VECTOR column for its embedding. Recall by meaning with ORDER BY meaning `<=>` ? LIMIT 5, by word with body MATCH ?, and forget with DELETE. The deleted note is gone from both searches at once.

## For AI agents and coding assistants

Every page here has a plain Markdown copy, and links to it. [llms.txt](https://mikedconcepcion.github.io/CuttleDB/llms.txt) lists them all with a line on each,
and [llms-full.txt](https://mikedconcepcion.github.io/CuttleDB/llms-full.txt) is the whole documentation in one file. If you write code against CuttleDB, read
[the SQL it takes](https://mikedconcepcion.github.io/CuttleDB/docs/sql.md) first, because a statement outside that list is refused.

CuttleDB is made by The CuttleDB Authors and open source under Apache-2.0: https://github.com/mikedconcepcion/CuttleDB
