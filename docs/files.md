# CSV and JSON files

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

A spreadsheet saved as `people.csv` is a table two lines later:

```bash
pip install cuttledb
python -m cuttledb import people.csv
```

```
CREATE TABLE "people" ("id" INTEGER, "name" TEXT, "zip" TEXT, "born" DATETIME, "score" REAL);
people: 3 rows in 0.0 s
```

The file has a line of names and then the rows, and CuttleDB made the table from it. The statement it used is printed,
so you see at once whether a column became what you meant. Going the other way takes a table or a whole `SELECT`:

```bash
python -m cuttledb export people people.json
python -m cuttledb export "SELECT name, score FROM people WHERE score > 2 ORDER BY score DESC" best.csv
```

A file of that name that is there already stays as it is, unless you add `--replace`.

Your program does the same through the Python and the JavaScript client, with a file or with text it already holds.
There an export replaces the file, once the new one is whole.

```python
from cuttledb import CuttleDB

with CuttleDB("127.0.0.1", 7780) as c:
    db = c.open()
    c.import_file(db, "people", "people.csv", types={"id": "INTEGER PRIMARY KEY"})
    c.import_text(db, "people", '[{"id": 4, "name": "Dan"}]', "json")
    c.export_file(db, "people", "people.jsonl")
    text = c.export_text(db, "SELECT name FROM people", "csv")
```

```js
await db.importFile(hid, "people", "people.csv", { types: { id: "INTEGER PRIMARY KEY" } });
await db.importText(hid, "people", '[{"id": 4, "name": "Dan"}]', "json");
await db.exportFile(hid, "people", "people.jsonl");
const text = await db.exportText(hid, "SELECT name FROM people", "csv");
```

In a browser use the two that take and give text, since a web page cannot open files by name.

## The formats

| Ending | What it is |
|---|---|
| `.csv`, `.txt` | a line of names, then a line a row. The comma, semicolon, tab or `\|` between values is seen from the first line |
| `.tsv` | the same with tabs |
| `.json` | a list of objects, `[{"id": 1, "name": "Ana"}, ...]` |
| `.jsonl`, `.ndjson` | an object a line |

Files are UTF-8. One from an older Excel often is not, and the error says which line gave it away; `--encoding cp1252`
reads it (`encoding: "windows-1252"` in JavaScript). For a CSV that Excel opens with its accents right, export with
`--encoding utf-8-sig`.

## Which type a column gets

CuttleDB looks at every value of the column before it decides, so a surprise in row 90,000 still counts.

| All its values look like | The column is |
|---|---|
| `42`, `-7`, and in JSON `true` and `false` | `INTEGER` |
| `2.5`, `1e6`, with whole numbers among them | `REAL` |
| `2026-12-31`, `2026-12-31 23:59`, `2026-12-31T23:59:59+08:00` | `DATETIME`, kept in UTC |
| `[0.1, 0.2, 0.3]`, each of the same length and none missing | `VECTOR(3)` |
| anything else, or a mix | `TEXT` |

A zip code like `00501` stays text, because as a number it would lose its zeros, and so do a phone number written
`+63...` and any number with more digits than a double holds. Dates such as `31/12/2026` stay text as well. Nobody can
tell from `03/04/2026` which one is the month.

When the guess is not what you want, name the type: `--type zip=TEXT`, or `types` in a program. Whatever may follow a
column's name in `CREATE TABLE` is taken there, as in `--type id="INTEGER PRIMARY KEY"`.

An empty cell is no value (`NULL`), and a quoted empty cell, `""`, is an empty text. An export writes them that way too,
so both come back as they were. If a file writes `NA` or `NULL` for a missing value, say so with `--null NA`.

Inside JSON, a list or an object that is not a vector is kept as its JSON text.

## Into a table that is there

The columns go by name, in any order and without regard to case. A column the table does not have is an error;
`--only name,score` takes some and leaves the rest. Those the file lacks get their default, or no value. The rows are
added to what the table holds, and a row that breaks one of its rules, such as `UNIQUE` or `NOT NULL`, refuses the whole
import.

## All of it or none

```
people.csv: line 2817, score: 'n/a' is no number
```

After a refusal like this one the table is as it was before, and a table that the import had made is gone again. You fix
the line and run it once more, without looking for the half that went in.

One transaction takes about 100 MB of a file, or five million values. A longer file that goes into a table you already
had takes several, and if a later one is refused the rows of the earlier ones stay, and the error says how many. A table
the import made is dropped whole at any size.

An import runs in a transaction of its own, on the connection you give it, so wait for it to end before you send
anything else there. Other connections can read meanwhile. Their writes to that database wait, and are refused as
busy when the import takes longer than five seconds.

## Limits

- The client reads the whole file into memory. A million rows of four columns, 50 MB, took the Python client 22 seconds
  and 170 MB on our desktop PC, and 700 MB to write them out again.
- A row takes 65,533 bytes at most, everything counted, and a table has 32 columns. The error names the line.
- A cell that starts with `=`, `+`, `-` or `@` is written as it stands. A spreadsheet may run such a cell as a formula,
  so think before you open an export of text that strangers typed.
- Neither Parquet nor Excel's own `.xlsx` is read. Save the sheet as CSV.
