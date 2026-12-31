# A small SQL

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

CuttleDB takes ordinary SQL for everyday work, and lets you search by word and by meaning inside the same `SELECT`.
It is small on purpose, and this page is the whole list. A statement that is not on it is answered with an error that
names the word where it stopped. Nothing is guessed at or passed over.

```sql
CREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT, stars INTEGER DEFAULT 0, seen VECTOR(3));

INSERT INTO notes (title, body, seen) VALUES ('Boats', 'a red boat on the sea', '[1, 0, 0]'),
                                             ('Cars',  'a red car',             '[0, 1, 0]');

-- by word, best first
SELECT id, title, SCORE() AS s FROM notes WHERE body MATCH 'red boat' ORDER BY s DESC LIMIT 5;

-- by meaning, nearest first, with any other condition
SELECT title FROM notes WHERE stars < 3 ORDER BY seen <=> '[1, 0.1, 0]' LIMIT 5;
```

## From a program

Values travel apart from the statement, so what a user typed stays a value and never becomes a command.

```python
from cuttledb import CuttleDB

with CuttleDB("127.0.0.1", 7780) as c:
    db = c.open()
    c.sql(db, "CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT, age INTEGER)")
    c.sql_many(db, "INSERT INTO people (name, age) VALUES (?, ?)", [("Ana", 31), ("Ben", None)])
    for row in c.sql(db, "SELECT name, age FROM people WHERE age > ?", (30,)).dicts():
        print(row["name"], row["age"])
```

```js
const { rows } = await db.sql(hid, "SELECT name, age FROM people WHERE age > ?", [30]);
```

A CSV or JSON file goes into a table with one call, and an answer goes out to one: [CSV and JSON files](https://mikedconcepcion.github.io/CuttleDB/docs/files.md).

Any other language sends one line, `SQL <handle> <statement>`: see [Commands](https://mikedconcepcion.github.io/CuttleDB/docs/protocol.md#sql-hid-statement).

## Tables

| | |
|---|---|
| `CREATE TABLE [IF NOT EXISTS] t (...)` | up to 32 columns; `PRIMARY KEY`, `UNIQUE`, `NOT NULL`, `DEFAULT <value>` beside a column, `PRIMARY KEY (a, b)` and `UNIQUE (a, b)` after them |
| `DROP TABLE [IF EXISTS] t` | |
| `ALTER TABLE t ADD [COLUMN] ...` | the one change `ALTER TABLE` makes |
| `CREATE [UNIQUE] INDEX i ON t (a, b)` | |
| `CREATE INDEX i ON t USING HNSW (v)` | for a `VECTOR` column. Nearest rows come faster and are approximate |
| `CREATE INDEX i ON t USING BM25 (body)` | for the words of a `TEXT` column. `MATCH` makes one by itself when there is none |
| `DROP INDEX i` | |
| `SHOW TABLES` | the names and how many rows each has |

| Type | Other names it goes by | Holds |
|---|---|---|
| `INTEGER` | `INT`, `BIGINT`, `SMALLINT`, `TINYINT`, `BOOLEAN`, `BOOL` | a whole number under 2^53 in magnitude |
| `REAL` | `FLOAT`, `DOUBLE`, `NUMERIC`, `DECIMAL` | a 64-bit double. For money, keep cents in an `INTEGER` |
| `TEXT` | `VARCHAR`, `CHAR`, `CHARACTER`, `STRING` | up to 65,528 bytes of UTF-8 |
| `DATETIME` | `TIMESTAMP` | a point in time in UTC, written `'2026-12-31'` or `'2026-12-31T23:59:59Z'`, or a whole number, the milliseconds since 1970 |
| `VECTOR(n)` | | n 32-bit numbers, written `'[1, 2.5, -3]'`. It always needs a value |

`INTEGER PRIMARY KEY` numbers new rows by itself. The reply to an `INSERT` says the last number given.

## Rows

`INSERT INTO t [(columns)] VALUES (...), (...)`, `UPDATE t SET a = ... [WHERE ...]` and `DELETE FROM t [WHERE ...]`.
A statement that fails changes nothing, however many rows it had.

`BEGIN`, `COMMIT` and `ROLLBACK` take several statements together, new tables, columns and indexes among them. One
transaction holds up to 4,096 changes and belongs to one database. `DROP` stands outside a transaction.

The first change of a transaction takes the database for its connection. Until it ends, a write from any other
connection waits, for 5 seconds at most, and is then refused with nothing changed, so try it again. Reads never wait,
and they see what the open transaction has changed so far. `BEGIN` alone takes nothing, so a row you read before your
first write may have changed by the time you write.

## Questions

`SELECT [DISTINCT] ... FROM a [JOIN b ON ...] [LEFT JOIN c ON ...] [WHERE ...] [GROUP BY ...] [HAVING ...]
[ORDER BY ... [ASC|DESC]] [LIMIT n] [OFFSET m]`, with up to 8 tables.

- **Operators:** `+ - * / %`, `||`, `= <> != < <= > >=`, `AND OR NOT`, `IS [NOT] NULL`, `[NOT] IN (...)`,
  `[NOT] BETWEEN`, `[NOT] LIKE` with `ESCAPE`.
- **Over many rows:** `COUNT`, `SUM`, `AVG`, `MIN`, `MAX`, each with `DISTINCT` if you like.
- **Over one value:** `ABS`, `LENGTH`, `LOWER`, `UPPER`, `COALESCE`, `IFNULL`, `ROUND`, `SUBSTR`.

`LIKE`, `LOWER` and `UPPER` treat the letters A to Z as SQLite does and leave accented letters as they are.

## Search inside a SELECT

**Words.** `body MATCH 'red boat'` is true for a row that has any of the words, whole and in either case. `SCORE()` says
how well the row fits (BM25: rare words weigh more), so `ORDER BY SCORE() DESC` puts the best first. A statement takes
up to 8 `MATCH`es; `SCORE()` needs exactly one.

**Meaning.** Three distances between a `VECTOR` column and a vector you send, or another column of the same size. Smaller
is nearer in all three:

| | |
|---|---|
| `a <=> b` | cosine distance, 0 for the same direction and 2 for the opposite one |
| `a <-> b` | straight-line distance |
| `a <#> b` | the inner product, made negative |

`ORDER BY v <=> ? LIMIT n` alone, with no `WHERE`, uses the column's HNSW index when it has one, for n up to 1,000. In
every other shape each row is measured and the answer is exact.

## NULL

`NULL` means no value, with SQL's usual rules. A comparison with it is neither true nor false, aggregates skip it,
`UNIQUE` lets it in many times, and `ORDER BY` puts it first.

## Where it differs from SQLite

SQLite with `STRICT` tables is what we test against: the same statement goes to both and the answers are compared. Six
things differ on purpose.

1. Every number is a double, so whole numbers are exact below 2^53, and an `INTEGER` column refuses larger ones. A
   number no double can hold, like `9e999`, is an error; SQLite reads infinity.
2. Comparing a text with a number is an error. SQLite says "not equal", which hides a slip.
3. Without `ORDER BY`, the order of rows is not promised.
4. An `UPDATE` of a unique column is judged by how the rows stand afterwards, so `SET n = n + 1` works.
5. `DATETIME` is a type of its own. SQLite has none.
6. A column named beside an aggregate without `GROUP BY` takes its value from the group's first row, or from the row of
   the `MIN` or `MAX` when that is the only aggregate.

## What it does not take

Queries inside queries, `UNION`, `CASE`, `CAST`, views, triggers, `CHECK`, foreign keys, `RIGHT JOIN`, `USING (...)`,
window functions, `INSERT ... SELECT`, `ON CONFLICT`, `RETURNING`, functions of the date, and changing a `VECTOR` with
`UPDATE` (delete the row and insert it). Programs written for SQLite or PostgreSQL do not run on it unchanged.

## Sizes

| | limit |
|---|---|
| a statement with its values | 65,534 bytes with the line end |
| values of a statement (`?`) | 2,730 |
| texts with a doubled quote (`'it''s'`) in one statement | 32 KB together; send longer ones as values |
| tables in one `SELECT` | 8 |
| columns of an answer | 128 |
| aggregates in one `SELECT` | 32 |
| terms of `ORDER BY` | 16 |
| keys and indexes of a table | 8, beside the HNSW and BM25 ones |
| a value under `UNIQUE` or `PRIMARY KEY` | 1,023 bytes together |
| a text given as `DEFAULT` | 255 bytes |
| work memory of a statement | about 31 MiB. `DISTINCT`, `GROUP BY` and an `ORDER BY` without `LIMIT` stop with "out of memory for this statement" past it |

## Beside the older commands

Both reach the same tables. What `CREATE` and `INSERT` made can be asked with SQL, and the reading commands see what SQL
wrote, a `NULL` as an empty field. A table with a `PRIMARY KEY`, `UNIQUE` or `NOT NULL` is written with SQL alone; the
older writing commands are refused there, so the rule always holds.

A database that uses anything of SQL's own is saved in a newer file form, which versions before 1.1.0 refuse to open.
