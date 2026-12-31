#!/usr/bin/env python3
"""cases written by hand, their answers worked out by hand, for what SQLite cannot judge.

  python -I check/sqlhand.py [--engine PATH] [NAME ...]

A case is a list of (line, answer). In a line \\x1f begins a value. An answer is the whole reply without its
line end; one that ends in ... is its beginning; None: not looked at; ("same", a, b): two saved files are equal.
"""
import argparse, os, re, shutil, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sql1  # noqa: E402
import sqlhand2  # noqa: E402

S = "SQL 0 "
OK0 = "+OK 0 0"


def full():
    """A statement that fails late changes nothing: the transaction is full, the working memory is full."""
    ins = [S + "INSERT INTO t VALUES " + ",".join("(%d, 'r%d')" % (i, i) for i in range(k, k + 500)) for k in range(1,
            5001, 500)]
    out = [("OPEN", "+OK 0"), (S + "CREATE TABLE t (id INTEGER PRIMARY KEY, s TEXT)", OK0)]
    out += [(x, "+OK 500 %d" % (500 * (k + 1))) for k, x in enumerate(ins)]
    out += [("SAVE 0 {d}/a", "+OK 1"),
            (S + "BEGIN", OK0),
            (S + "UPDATE t SET s = 'x'", "-ERR tx full"),               # 5,000 changes of at most 4,096
            (S + "SELECT COUNT(*) FROM t WHERE s = 'x'", "+OK [COUNT(*):0;0]"),
            (S + "DELETE FROM t", "-ERR tx full"),
            (S + "SELECT COUNT(*), MAX(id) FROM t", "+OK [COUNT(*):0,MAX(id):0;5000,5000]"),
            (S + "UPDATE t SET s = 'x' WHERE id <= 100", "+OK 100 0"),                # it still takes what fits
            (S + "ROLLBACK", OK0),
            ("SAVE 0 {d}/b", "+OK 1"), (None, ("same", "a", "b")),
            (S + "INSERT INTO t (s) VALUES ('next')", "+OK 1 5001"),
            (S + "CREATE TABLE u (id INTEGER PRIMARY KEY, s TEXT)", OK0)]
    big = "\x1fs" + "y" * 60000                                    # 700 rows of 60,000 bytes: 42 MB, a statement has 32
    out += [(S + "INSERT INTO u (s) VALUES (?)" + big, "+OK 1 %d" % k) for k in range(1, 701)]
    out += [("SAVE 0 {d}/a", "+OK 2"),
            (S + "UPDATE u SET s = upper(s)", "-ERR sql: out of memory for this statement"),
            (S + "UPDATE u SET s = s || 'z' WHERE id < 0 OR 1 = 1", "-ERR sql: out of memory for this statement"),
            ("SAVE 0 {d}/b", "+OK 2"), (None, ("same", "a", "b")),
            (S + "UPDATE u SET s = ?" + big.replace("y", "z"), "+OK 700 0"),           # (one value, kept once)
            (S + "SELECT COUNT(*) FROM u WHERE s = ?" + big.replace("y", "z"), "+OK [COUNT(*):0;700]"),
            # 5,001 texts of 65,005 bytes; then a text of the most bytes one may have, and of one more
            (S + "UPDATE t SET s = ? || s" + big.replace("y", "z") + "z" * 5000,
             "-ERR sql: out of memory for this statement"),
            (S + "SELECT length(s || ?) FROM u WHERE id = 1\x1fs" + "q" * 5528, "+OK [length(s || ?):0;65528]"),
            (S + "SELECT length(s || ?) FROM u WHERE id = 1\x1fs" + "q" * 5529, "-ERR sql: a text is too long"),
            (S + "SELECT s FROM t WHERE id = 5000", "+OK [s:2;r5000]")]
    return out


def words():
    """MATCH, SCORE() and the distances: what may stand where, and what is said when it may not."""
    left = [("OPEN", "+OK 0"),                                    # nothing of a statement is seen by the next one
            (S + "CREATE TABLE u (id INTEGER PRIMARY KEY, s TEXT UNIQUE)", OK0),
            (S + "CREATE TABLE v (id INTEGER PRIMARY KEY, q VECTOR(3))", OK0),
            (S + "INSERT INTO u (s) VALUES ('red'), ('blue fox'), (NULL)", "+OK 3 3"),
            (S + "SELECT id, q <=> '[1,2,3]' AS far FROM v WHERE id < 5 ORDER BY far LIMIT 4", "+OK [id:0,far:1]"),
            (S + "UPDATE u SET id = + 1", "-ERR sql: a value that is there already: id"),
            (S + "DROP 1e999", '-ERR sql: syntax error, near "1e999"'),            # its last byte is the line's last
            (S + "``", '-ERR sql: syntax error, near "`"'), ("CLOSE 0", None)]
    m9 = " OR ".join("s MATCH 'w%d'" % k for k in range(9))
    return left + [
            ("OPEN", "+OK 0"),
            (S + "CREATE TABLE t (id INTEGER PRIMARY KEY, s TEXT, v VECTOR(2), n INTEGER)", OK0),
            (S + "SELECT id, SCORE() FROM t WHERE s MATCH 'a' ORDER BY SCORE() DESC LIMIT 5",
             "+OK [id:0,SCORE():1]"),     # no rows yet
            (S + "SELECT id FROM t ORDER BY v <=> '[1,1]' LIMIT 5", "+OK [id:0]"),
            (S + "SELECT COUNT(*) FROM t WHERE s MATCH 'a'", "+OK [COUNT(*):0;0]"),
            (S + "INSERT INTO t VALUES (1, 'Red fox', '[3,4]', 10), (2, 'RED-red', '[0,0]', 20), (3, NULL, '[-3,"
                 "-4]', 30), (4, '', '[4,-3]', 40)", "+OK 4 4"),
            (S + "SELECT id FROM t WHERE s MATCH 'red' ORDER BY id", "+OK [id:0;1;2]"),
            (S + "SELECT id FROM t WHERE s MATCH 'fo'", "+OK [id:0]"),                      # whole words
            (S + "SELECT id FROM t WHERE s MATCH ''", "+OK [id:0]"), (S + "SELECT id FROM t WHERE s MATCH '.,!'",
            "+OK [id:0]"),
            (S + "SELECT id, s MATCH 'fox' FROM t ORDER BY id", "+OK [id:0,s MATCH 'fox':0;1,1;2,0;3,\\N;4,0]"),
            (S + "SELECT id FROM t WHERE s NOT MATCH 'fox' ORDER BY id", "+OK [id:0;2;4]"),
            (S + "SELECT id FROM t WHERE (s MATCH 'fox') IS NULL", "+OK [id:0;3]"),
            (S + "SELECT n / 10, COUNT(*) FROM t WHERE s MATCH 'red' GROUP BY n / 10 HAVING MAX(SCORE()) > 0 ORDER "
                 "BY 1", "+OK [n / 10:0,COUNT(*):0;1,1;2,1]"),
             # the same, no direction, the opposite, square to it
            (S + "SELECT id, v <=> '[3,4]', v <-> '[3,4]', v <#> '[3,4]' FROM t ORDER BY id",
             "+OK [id:0,v <=> '[3\\,4]':1,v <-> '[3\\,4]':1,v <#> '[3\\,4]':1;1,0,0,-25;2,1,5,0;3,2,10,25;4,1,"
             "7.0710678118654755,0]"),
            (S + "SELECT id FROM t ORDER BY v <=> '[3,4]', id LIMIT 3", "+OK [id:0;1;2;4]"),
            (S + "SELECT id FROM t ORDER BY v <=> '[3,4]' DESC LIMIT 1", "+OK [id:0;3]"),
            (S + "SELECT id FROM t WHERE v <-> ? < 6 ORDER BY v <-> ?2 DESC\x1fs[3, 4]\x1fs3|4",
             "+OK [id:0;2;1]"),            # KNN's form too
            (S + "SELECT a.id, b.id FROM t a JOIN t b ON a.v <#> b.v = 25 AND a.id < b.id", "+OK [id:0,id:0;1,3]"),
            (S + "SELECT a.id, b.id, b.v <-> a.v FROM t a LEFT JOIN t b ON b.id = a.id + 3 WHERE a.id < 3 ORDER BY "
                 "a.id", "+OK [id:0,id:0,b.v <-> a.v:1;1,4,7.0710678118654755;2,\\N,\\N]"),
            (S + "SELECT v AS w FROM t ORDER BY w <-> '[4,-3]' LIMIT 1", "+OK [w:3;4|-3]"),
            (S + "SELECT id, SCORE() FROM t", "-ERR sql: SCORE() stands beside exactly one MATCH"),
            (S + "SELECT SCORE()", "-ERR sql: SCORE() stands beside exactly one MATCH"),
            (S + "SELECT SCORE() FROM t WHERE s MATCH 'a' OR s MATCH 'b'",
             "-ERR sql: SCORE() stands beside exactly one MATCH"),
            (S + "INSERT INTO t (n) VALUES (SCORE())", "-ERR sql: SCORE() stands beside exactly one MATCH"),
            (S + "SELECT id FROM t WHERE " + m9, "-ERR sql: at most 8 MATCHes in a statement"),
            (S + "SELECT id FROM t WHERE " + m9[:-16], "+OK [id:0]"),
            (S + "SELECT id FROM t WHERE n MATCH 'a'", "-ERR sql: MATCH looks in a TEXT column"),
            (S + "SELECT id FROM t WHERE 'a' MATCH 'a'", "-ERR sql: MATCH looks in a TEXT column"),
            (S + "SELECT id FROM t WHERE s MATCH s", "-ERR sql: the words of MATCH are a text"),
            (S + "SELECT id FROM t WHERE s MATCH ?\x1fn", "-ERR sql: the words of MATCH are a text"),
            (S + "SELECT id FROM t WHERE nothere MATCH 'a'", "-ERR sql: no such column, near \"nothere\""),
            (S + "SELECT v <-> '[1,2,3]' FROM t", "-ERR sql: not a vector of this column's size, as '[1, 2.5, -3]': v"),
            (S + "SELECT v <-> '[1,x]' FROM t", "-ERR sql: not a vector of this column's size, as '[1, 2.5, -3]': v"),
            (S + "SELECT v <-> 7 FROM t",
             "-ERR sql: a distance is between a VECTOR column and a vector: '[1, 2.5]' or another column"),
            (S + "SELECT v <-> NULL FROM t",
             "-ERR sql: a distance is between a VECTOR column and a vector: '[1, 2.5]' or another column"),
            (S + "SELECT v FROM t WHERE v = '[3,4]'",
             "-ERR sql: a text, a number and a date cannot stand for each other"),
            (S + "SELECT id FROM t ORDER BY v", "-ERR sql: ..."),
            # changes by words and distances; inside a transaction; the vector index goes with an INSERT in one
            (S + "CREATE INDEX tv ON t USING hnsw (v vector_cosine_ops)", OK0),
                   (S + "CREATE INDEX ts ON t USING BM25 (s)", OK0),
            # a DELETE taken back: the row is found again, by the graph and by the words
            ("KNN 0 0 2 2 3|4", "+OK [0:1.0000;..."), (S + "BEGIN", OK0), (S + "DELETE FROM t WHERE id = 1", "+OK 1 0"),
            ("KNN 0 0 2 1 3|4", "+OK [1:0.0000]"), (S + "SELECT id FROM t ORDER BY v <=> '[3,4]' LIMIT 1",
                                                    "+OK [id:0;2]"), (S + "ROLLBACK", OK0),
            ("KNN 0 0 2 1 3|4", "+OK [0:1.0000]"), ("KNN 0 0 2 1 -3|-4", "+OK [2:1.0000]"), ("KNN 0 0 2 1 4|-3",
            "+OK [3:1.0000]"),
            (S + "SELECT id FROM t ORDER BY v <=> '[3,4]' LIMIT 1", "+OK [id:0;1]"),
                   (S + "SELECT id FROM t ORDER BY v <=> '[4,-3]' LIMIT 1", "+OK [id:0;4]"),
            ("LSEARCH 0 0 1 9 fox", "+OK [0:..."), (S + "SELECT id FROM t WHERE s MATCH 'fox'", "+OK [id:0;1]"),
            (S + "DROP INDEX tv", OK0), (S + "CREATE INDEX tv ON t USING hnsw (v)", OK0),
            (S + "BEGIN", OK0),
            (S + "INSERT INTO t VALUES (5, 'a new fox', '[3,4.1]', 50)", "+OK 1 5"),
            (S + "SELECT id FROM t ORDER BY v <=> '[3,4]' LIMIT 2", "+OK [id:0;1;5]"),
            (S + "SELECT id FROM t WHERE s MATCH 'fox' ORDER BY id", "+OK [id:0;1;5]"),
            (S + "UPDATE t SET s = 'gone' WHERE s MATCH 'fox' AND n < 20", "+OK 1 0"),
            (S + "SELECT id FROM t WHERE s MATCH 'fox gone' ORDER BY id", "+OK [id:0;1;5]"),
            (S + "SELECT id FROM t WHERE s MATCH 'fox'", "+OK [id:0;5]"),
            (S + "DELETE FROM t WHERE v <-> '[0,0]' < 1", "+OK 1 0"),
            (S + "ROLLBACK", OK0),
            (S + "SELECT id FROM t WHERE s MATCH 'fox gone'", "+OK [id:0;1]"),
            (S + "SELECT id FROM t ORDER BY v <=> '[3,4]', id LIMIT 3", "+OK [id:0;1;2;4]"),
            (S + "SELECT id FROM t WHERE s MATCH 'red' ORDER BY id", "+OK [id:0;1;2]"),
            (S + "DELETE FROM t WHERE s MATCH 'fox'", "+OK 1 0"), (S + "SELECT COUNT(*) FROM t WHERE s MATCH 'fox red'",
            "+OK [COUNT(*):0;1]")]


def broke():
    """An answer that fails when a part of it is out: \\E and the reason; one that fails before: -ERR."""
    a = "x" * 20000
    return ([("OPEN", "+OK 0"), (S + "CREATE TABLE t (id INTEGER PRIMARY KEY, s TEXT)", OK0)]
            + [(S + "INSERT INTO t VALUES (%d, '%s')" % (i, a if i != 5 else a * 2), "+OK 1 %d" % i) for i in range(1,
            7)]
            + [(S + "SELECT s || s FROM t WHERE id < 3", "+OK [s || s:2;" + a * 2 + ";" + a * 2 + "]"),
               (S + "SELECT s || s FROM t WHERE id > 1", "+OK [s || s:2;" + (a * 2 + ";") * 3
                + "\\Esql: a text is too long"),
               (S + "SELECT s || s FROM t WHERE id = 5", "-ERR sql: a text is too long"),
               (S + "SELECT COUNT(*) FROM t", "+OK [COUNT(*):0;6]")])


CASES = [full, words, broke, sqlhand2.dates, sqlhand2.limits, sqlhand2.types, sqlhand2.refused, sqlhand2.older]


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("names", nargs="*")
    ap.add_argument("--engine", default=os.path.join(sql1.BUILD, "engine.tbin")); a = ap.parse_args()
    d = tempfile.mkdtemp(prefix="sqlh", dir=sql1.BUILD).replace("\\", "/")
    n = bad = 0
    for f in CASES:
        if a.names and f.__name__ not in a.names: continue
        case = f()
        got = iter(sql1.run(a.engine, [x.replace("{d}", d) for x, _ in case if x is not None]))
        for x, want in case:
            if x is not None: g = next(got, b"(no answer)").decode("utf-8", "replace").rstrip("\r\n")
            if want is None: continue
            n += 1
            if isinstance(want, tuple):
                ok = open(d + "/" + want[1], "rb").read() == open(d + "/" + want[2], "rb").read()
            else: ok = g.startswith(want[:-3]) if want.endswith("...") else g == want
            if not ok:
                bad += 1
                print("-- %s: %s\n   want %s\n   got  %s" % (f.__name__, (x or "")[:200], str(want)[:400], g[:400]))
    shutil.rmtree(d)
    print("%s: %d answers looked at, %d wrong" % ("FAIL" if bad else "PASS", n, bad))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
