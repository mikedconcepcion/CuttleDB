# Glossary

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

Words the CuttleDB pages use, each in a sentence or two.

## BM25

A formula that scores how well a text fits the words you searched for. Rare words weigh more than common ones. In
CuttleDB, `SCORE()` gives a row's BM25 score beside `MATCH`.

## Change feed

Messages a program gets after it subscribes to a table with `SUB`, one for each row that is inserted, updated or
deleted.

## Cosine distance

A measure of how far apart two vectors point, 0 for the same direction and 2 for the opposite one. It is written
`a <=> b` in CuttleDB's SQL.

## Embedding

A vector that a machine-learning model makes from a text or a picture, in such a way that things with a similar meaning
lie close together. CuttleDB stores and compares embeddings, and the model that makes them is yours to choose.

## Handle

A small number that names a database in a server. `OPEN` answers with a new one, and a server holds up to 256.

## HNSW

Hierarchical navigable small world, a graph over vectors that finds near neighbours without looking at every row. Its
answers come faster and are approximate. `CREATE INDEX i ON t USING HNSW (v)` makes one.

## Reciprocal rank fusion

A way to merge two ranked lists by the places of the rows in each. CuttleDB's `SEARCH` command uses it to join a word
search and a vector search, adding up 1 / (60 + place).

## Snapshot

A file with a whole database in it, written by `SAVE` and read by `LOAD`.

## Trine

Trine is the sandboxed virtual machine CuttleDB's engine runs on. It compiles the engine to machine code at start and
checks every access to memory. It is a project of its own, [public on GitHub](https://github.com/mikedconcepcion/Trine).

## Vector

A list of numbers of a fixed length, kept in a `VECTOR(n)` column.

## Write-ahead log

A file on disk that gets every change before the change is acknowledged. After a crash the server reads it back, and
a transaction cut off in its middle leaves nothing behind.
