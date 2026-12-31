# Running CuttleDB on more than one machine

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

One CuttleDB server is one program with its data in memory. It does not copy itself to other machines, elect a leader
or spread a table over several servers. When one machine is not enough, you put several servers side by side and
decide which one holds what. Two arrangements work well.

**Open the server first.** Since 1.1.0 it answers its own machine only. To reach it from others, start it with
`--bind 0.0.0.0` (or the address to listen on) and `--auth TOKEN`. `SAVE` and `LOAD` take paths inside the data folder
(`--data-dir DIR`), and a web page needs `--allow-origin https://your.site`.

## A server for each part of the data

Use this when the data outgrows one machine's memory, or the writes outgrow one server, and it parts naturally: by
customer, by user, by region.

```
              your program
        which server holds this key?
          /          |          \
     [server 0]  [server 1]  [server 2]     each with its own part, none knows the others
```

The Python and JavaScript clients have a `Cluster` that picks the server from a key:

```python
from cuttledb.cluster import Cluster

cluster = Cluster.sharded(["a.local:7780", "b.local:7780", "c.local:7780"])
db = cluster.shard_by("customer-42")          # always the same server for this key
```

What it costs you:

- A question over all the data is one question a server, and your program adds up the answers.
- A transaction holds within one server. Keep together what must change together.
- A fourth server means moving about a quarter of the keys, and your program does the moving.
- Give `shard_by` a function of your own. Python's `hash` of a text changes from one run to the next.

## Recent data here, old data there

Use this when most questions are about the last days and the rest is asked for now and then.

```
     writes, recent reads                   an old question
            |                                     |
       [hot server]  -- SAVE, once a night --> [cold server]
                          a file                started when needed, LOADs the file
```

A nightly job saves the day (`SAVE`), moves the file, and deletes the old rows from the hot server. The cold server is
started on demand and `LOAD`s the file it is asked about.

## Copies for reading

A `SAVE` file can be copied to other machines and loaded there. Such a copy is as old as the file: it does not follow
the first server's changes. Version 0.9.0 shipped a small program, `cuttledb.replicate`, that tried to keep copies up
to date. It could miss changes without saying so, and it was taken out in 1.1.0.

## When to choose something else

If every reader on every machine must see a write at once, if a transaction must span machines, or if a dead server
must be replaced without a person, choose a database built for that, such as PostgreSQL with Citus, CockroachDB or
FoundationDB.
