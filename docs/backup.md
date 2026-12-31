# Backing up and restoring

`SAVE` copies a whole CuttleDB database to one file while the server runs, and `LOAD` reads it back. A third command
tells you whether the file is still what was saved.

The log (`--wal-dir`) is not a backup. It brings your data back after a crash, from the same disk, and it brings back
the `DELETE` you didn't mean as well. A backup is a copy from before that, kept somewhere else.

## Take one

```python
from datetime import date
from cuttledb import CuttleDB

with CuttleDB.connect("127.0.0.1", 7780) as db:
    db.save(0, f"backup-{date.today()}.snap")        # database 0, the first one you opened
```

From any other language, send the line `SAVE 0 backup-2026-12-31.snap`.

You find the file in the data folder, which is where the server was started unless you gave it `--data-dir DIR`.
CuttleDB writes it under another name, waits until the disk has all of it, and renames it last, so a crash halfway
leaves an older file of that name as it was.

Reads of that database go on until the first write arrives. The write waits until the file is on the disk, and so do the
reads that come after it. For 400,000 short rows that took 0.4 seconds on our test machine, so save a large database at
a quiet hour. When another connection has a transaction open there, `SAVE` waits up to 5 seconds for its end and then
answers `-ERR busy`; nothing was written, so try again.

One `SAVE` copies one database. If you opened several, give each its own file.

Then copy the file to another machine, because a backup beside the original is lost with the same disk.

## Check it

```bash
cuttledb-server --check-file backup-2026-12-31.snap
```

```
backup-2026-12-31.snap: whole (6978 bytes, 1 table, checksum 791f72b3)
```

Every file `SAVE` writes ends with a checksum of all the bytes before it, so one changed bit anywhere shows. The command
needs no running server and changes nothing. Run it on the copy, after copying: that's the file you'll need one day.

| Exit status | The file |
|---|---|
| 0 | is what was saved |
| 1 | is damaged, or no CuttleDB file, or can't be read |
| 2 | has no checksum at its end: it comes from CuttleDB 1.1.0 or older, or it was cut short on the way |

## Restore it

Start a server with an empty log folder, in the folder that has the backup:

```bash
mkdir restored
cuttledb-server --port 7781 --wal-dir ./restored
```

```python
from cuttledb import CuttleDB

with CuttleDB.connect("127.0.0.1", 7781) as db:
    hid = db.load("backup-2026-12-31.snap")          # 0 on an empty server
    print(db.sql(hid, "SHOW TABLES").rows)
```

`LOAD` always makes a new database and never writes over one you have. It gets the lowest number that is free, so with
several files, load them in the order of their old numbers and your programs find each where it was. With `--wal-dir`
the data is in the new log folder before `LOAD` answers, and a restart brings it back like any other.

A damaged file is refused with `-ERR damaged`, and no database is made from it.

Do this once on a day when nothing is wrong. You'll know how long it takes, and that the file you've been copying every
night is the right one.

## When the server doesn't start

A server that finds a damaged file in its log folder stops, names the file and changes nothing. Move that database's
files, `0.cuttledb-snap` and `0.cuttledb-wal` for database 0, to another folder and keep them. Then start the server and
`LOAD` the last good backup.

What was written after that backup is in the log you moved away. CuttleDB has no tool to put it on top of an older file,
so how often you save decides how much you can lose this way.

## What is in the file

It holds the tables with their rows, rules and defaults, the indexes made with `CREATE INDEX`, and the vector indexes.
The first word search after a `LOAD` makes its own index again. What you made with the older command `INDEX` on one text
column isn't saved, a `k1` and `b` of your own for word search included, so give that command again.

Files from 0.9.0 and 1.1.0 load as before, without the check. Both can read today's files too, 0.9.0 only when nothing
in them was made with SQL.
