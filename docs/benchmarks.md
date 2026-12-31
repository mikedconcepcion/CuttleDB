# How the speeds were measured

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

One machine: Ryzen 5 4600G (6 cores, 12 threads), 32 GB, Windows 11, power plan "High performance", 2026-12-30,
18:45 to 19:43, CuttleDB 1.1.0. Each side ran five rounds, the sides in turn, and the figures are medians.

"Over" is CuttleDB's time divided by the other's: under 1 CuttleDB is faster, and 0.90 to 1.10 is level. Bold marks
where CuttleDB is slower.

**Read this first.** It is one machine and one day. CuttleDB runs in process here, as the others do; over TCP the
network trip comes on top. The machine was in ordinary use: other programs took 6% to 17% of the processors at most
readings between the parts, and 27% at one (before ten million rows against DuckDB 2.0.1). The drivers are not in this
repository, because the passages and embeddings are private documents. Measure your own work before you decide.

## Single rows, against SQLite (microseconds a row)

SQLite in WAL mode through its C interface with prepared statements. "Logged" is CuttleDB's log written at intervals
against `synchronous=NORMAL`; "every commit waits" is a flush to the disk each time on both sides.

| | CuttleDB | SQLite | over |
|---|---|---|---|
| insert, a commit a row, no log | 0.79 | 1.25 | 0.63 |
| insert, 1,000 rows a transaction, no log | 0.84 | 0.34 | **2.50** |
| read one row of a million | 0.79 | 0.97 | 0.82 |
| read a row among the first | 0.67 | 0.49 | **1.37** |
| change one cell, no log | 0.85 | 2.35 | 0.36 |
| find by an indexed word | 1.61 | 1.40 | **1.15** |
| insert, a commit a row, logged, SSD | 4.22 | 11.5 | 0.37 |
| insert, 1,000 rows a transaction, logged, SSD | 1.43 | 0.48 | **2.99** |
| change one cell, logged, SSD | 4.35 | 24.8 | 0.18 |
| insert, every commit waits for the SSD | 248 | 253 | 0.98 |
| change one cell, every commit waits for the SSD | 246 | 256 | 0.96 |

## Vectors, against FAISS (20,000 real embeddings in the index, 50,000 for the search of every row; milliseconds)

HNSW with equal recall@10 (0.996 at 384 dimensions, 0.993 at 768). FAISS 1.13.2 and 1.16.1 were run, and the faster of
the two is in the table.

| | 384: CuttleDB | FAISS | over | 768: CuttleDB | FAISS | over |
|---|---|---|---|---|---|---|
| search through the index | 0.64 | 0.23 | **2.73** | 1.03 | 0.46 | **2.21** |
| search of every row, one query a call | 2.93 (6 threads) | 3.50 (1 thread) | 0.84 | 5.86 (6 threads) | 7.01 (1 thread) | 0.84 |
| build the index, 12 threads | 3,323 | 2,073 | **1.60** | 6,891 | 6,382 | 1.08 |
| build the index, 1 thread | 20,961 | 8,953 | **2.34** | 29,750 | 14,796 | **2.01** |
| add one row to the index | 1.36 | 0.67 | **2.03** | 2.08 | 1.05 | **1.99** |

FAISS given 100 queries in one call uses about 7 threads and takes 0.19 and 0.36 ms a query for the search of every
row: 15 and 16 times less than CuttleDB, which takes one query at a time.

## Text, against Tantivy 0.25.0 and SQLite's FTS5 (60,000 passages, the ten best rows; microseconds)

| | CuttleDB | Tantivy | FTS5, its best setting | over the faster |
|---|---|---|---|---|
| three words | 124 | 76.4 | 5,381 | **1.62** |
| one rare word | 6.4 | 3.2 | 25.6 | **1.99** |
| one common word | 43.4 | 64.9 | 6,383 | 0.67 |
| build the index, ms | 330 | 347 | 306 | 1.08 |

## Whole tables, against DuckDB (milliseconds; both on their default threads)

| | rows | CuttleDB | DuckDB 1.5.6 | over | CuttleDB | DuckDB 2.0.1 | over |
|---|---|---|---|---|---|---|---|
| least value | 1,000,000 | 0.25 | 0.61 | 0.41 | 0.22 | 1.09 | 0.20 |
| filtered count | 1,000,000 | 0.22 | 0.64 | 0.34 | 0.23 | 1.23 | 0.19 |
| filtered rows | 1,000,000 | 0.75 | 0.88 | 0.85 | 0.75 | 3.24 | 0.23 |
| sums in 100 groups | 1,000,000 | 0.72 | 1.26 | 0.57 | 0.72 | 2.08 | 0.35 |
| sums in 100,000 groups | 1,000,000 | 28.3 | 23.0 | **1.23** | 29.7 | 23.0 | **1.30** |
| least value | 10,000,000 | 2.68 | 3.21 | 0.84 | 2.71 | 3.65 | 0.74 |
| filtered count | 10,000,000 | 2.71 | 3.35 | 0.81 | 2.75 | 4.04 | 0.68 |
| filtered rows | 10,000,000 | 3.43 | 4.26 | 0.80 | 3.36 | 19.7 | 0.17 |
| sums in 100 groups | 10,000,000 | 6.19 | 7.50 | 0.83 | 5.81 | 9.18 | 0.63 |
| sums in 100,000 groups | 10,000,000 | 191 | 216 | 0.88 | 194 | 143 | **1.35** |
| join, 100 pairs match | 100,000 x 100,000 | 2.39 | 5.48 | 0.44 | 2.39 | 6.16 | 0.39 |
| join, every key matches | 100,000 x 100,000 | 4.88 | 5.45 | 0.90 | 4.79 | 6.29 | 0.76 |
| the same on wide keys | 100,000 x 100,000 | 12.2 | 11.2 | 1.09 | 12.3 | 10.9 | **1.13** |

## The same comparison that morning

It also ran from 10:31 to 11:39, before the last change to how numbers are stored. The overall picture was the same.
Seven lines fell on the other side of a 10% mark:

| | morning | evening |
|---|---|---|
| insert, every commit waits for the SSD | 1.13 | 0.98 |
| vectors of 768: search of every row | 0.91 | 0.84 |
| vectors of 768: build the index, 12 threads | 1.12 | 1.08 |
| join in which every key matches, DuckDB 1.5.6 | 0.92 | 0.90 |
| join on wide keys, DuckDB 1.5.6 | 1.13 | 1.09 |
| join on wide keys, DuckDB 2.0.1 | 0.90 | 1.13 |
| sums in 100,000 groups, ten million rows, DuckDB 1.5.6 | 0.90 | 0.88 |

Only the wide-key join against DuckDB 2.0.1 went from faster to slower; read it as level. Differences of that size are
this machine's noise.

**Not measured here:** a server under many clients, Linux, and data larger than memory.
