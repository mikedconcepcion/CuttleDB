"""the second half of sqlhand.py's cases: dates, limits, types and rules, what is refused and how,
and NULL as the older commands see it. (line, answer) as there."""
S, OK0 = "SQL 0 ", "+OK 0 0"
NO = "-ERR sql: "
RULES = "-ERR sql: this table has rules (PRIMARY KEY, UNIQUE, NOT NULL): write to it with SQL"
CELLS = "a text, a number and a date cannot stand for each other"


def dates():
    """DATETIME: SQLite has none. The days are worked out by hand: 2026-12-31 is day 20,818 of 1970's count."""
    day = 20818 * 86400000
    # milliseconds
    t = [("OPEN", "+OK 0"), (S + "CREATE TABLE d (id INTEGER PRIMARY KEY, w DATETIME, n INTEGER)", OK0),
         (S + "INSERT INTO d (w, n) VALUES ('2026-12-31', 1), ('2026-12-31T23:59:59Z', 2), (NULL, 3), ('1969-12-31',"
              " 4),"
              " ('2024-02-29', 5), ('1970-01-01T00:00:00Z', 6)", "+OK 6 6"),
         (S + "SELECT id FROM d ORDER BY w, id", "+OK [id:0;3;4;6;5;1;2]"),                        # NULL first
         (S + "SELECT id FROM d WHERE w > '2026-12-31' ", "+OK [id:0;2]"),
         (S + "SELECT id FROM d WHERE w >= ? AND w < ?\x1fs2024-02-29\x1fs2026-12-31T00:00:01Z ",
          "-ERR sql: ..."),  # a blank after Z
         (S + "SELECT id FROM d WHERE w >= ? AND w < ? ORDER BY id\x1fs2024-02-29\x1fs2026-12-31T00:00:01Z",
          "+OK [id:0;1;5]"),
         (S + "SELECT id FROM d WHERE w BETWEEN '1969-01-01' AND '1970-01-01' ORDER BY id", "+OK [id:0;4;6]"),
         (S + "SELECT id FROM d WHERE w IS NULL", "+OK [id:0;3]"),
         (S + "SELECT id FROM d WHERE w IN ('2024-02-29', '1969-12-31') ORDER BY id", "+OK [id:0;4;5]"),
         (S + "SELECT COUNT(w), COUNT(DISTINCT w) FROM d", "+OK [COUNT(w):0,COUNT(DISTINCT w):0;5,5]"),
         (S + "SELECT a.id, b.id FROM d a JOIN d b ON a.w < b.w AND b.id = 1 ORDER BY a.id",
          "+OK [id:0,id:0;4,1;5,1;6,1]"),
         (S + "UPDATE d SET w = '2000-02-29' WHERE id = 3", "+OK 1 0"), (S + "SELECT id FROM d WHERE w = '2000-02-29'",
            "+OK [id:0;3]"),
         ("MIN 0 0 1", "+OK -86400000"), ("MAX 0 0 1", "+OK %d" % (day + 86399000))]
    for x in ("2023-02-29", "1900-02-29", "2026-13-01", "2026-00-10", "2026-04-31", "2026-1-1", "2026-12-31T24:00:00Z",
              "2026-12-31T23:60:00Z", "yesterday", "", "2026-12-31x", "2026-12-31T10:00:00ZZ", "2026-06-31",
              "2100-02-29", "2026-02-30",
              "2026-12-31T10:00:00+24:00", "2026-12-31T10:00:00+02:60", "2026-12-31T10:00:00+02:00 "):
        t.append((S + "INSERT INTO d (w) VALUES ('%s')" % x, NO + "not a date (2026-12-31 or 2026-12-31T23:59:59Z)..."))
    for x, ms in (("2024-02-29", 19782 * 86400000), ("2000-02-29T10:00:00+02:00", 11016 * 86400000 + 8 * 3600000),
                  ("2026-04-30T00:00:00.25z", 20573 * 86400000 + 250), ("1999-12-31 23:00:00-01:30",
            10957 * 86400000 + 1800000)):
        t += [(S + "UPDATE d SET w = ? WHERE id = 2\x1fs" + x, "+OK 1 0"), (S + "CREATE TABLE e (w DATETIME)", OK0),
              (S + "INSERT INTO e VALUES (%d)" % ms, "+OK 1 0"), (S + "SELECT COUNT(*) FROM d, e WHERE d.w = e.w",
                "+OK [COUNT(*):0;%d]" % (1 + (ms == 19782 * 86400000))),
              (S + "DROP TABLE e", OK0)]
    for x in ("i9007199254740992", "i99999999999999999999999", "i-9223372036854775808", "i1.5"):    # (2^53 and past it)
        t.append((S + "INSERT INTO d (w) VALUES (?)\x1f" + x, NO + "not a whole number below 2^53: w"))
    t.append((S + "CREATE TABLE v (a VECTOR(2.5))", NO + "VECTOR(n) takes 1 to 16382 dimensions..."))
    return t + [(S + "SELECT id FROM d WHERE w = 5", NO + CELLS + "..."), (S + "INSERT INTO d (w) VALUES (1.5)",
            "-ERR sql: ..."),
                (S + "INSERT INTO d (w) VALUES (86400000)", "+OK 1 7"), (S + "SELECT w FROM d WHERE id = 7",
            "+OK [w:4;1970-01-02T00:00:00Z]"),
                (S + "SELECT id FROM d WHERE n = '2026-12-31'", NO + CELLS + "..."), (S + "SELECT COUNT(*) FROM d",
            "+OK [COUNT(*):0;7]")]


def limits():
    """The sizes in docs/SQL.md: the most that is taken, and one more."""
    j = lambda f, n, by=", ": by.join(f(k) for k in range(n))
    out = [("OPEN", "+OK 0"), (S + "CREATE TABLE w (%s)" % j(lambda k: "c%d INTEGER" % k, 32), OK0),
           (S + "CREATE TABLE x (%s)" % j(lambda k: "c%d INTEGER" % k, 33), NO + "more than 32 columns..."),
           (S + "INSERT INTO w VALUES (%s)" % j(str, 32), "+OK 1 0"),
           (S + "SELECT * FROM " + j(lambda k: "w t%d" % k, 4), "+OK [c0:0,..."),                   # 128 columns
           (S + "SELECT 1, t0.*, t1.*, t2.*, t3.* FROM " + j(lambda k: "w t%d" % k, 4), "-ERR sql: ..."),
           (S + "SELECT COUNT(*) FROM " + j(lambda k: "w t%d" % k, 8), "+OK [COUNT(*):0;1]"),
           (S + "SELECT COUNT(*) FROM " + j(lambda k: "w t%d" % k, 9), NO + "more than 8 tables..."),
           (S + "SELECT " + j(lambda k: "SUM(c%d)" % (k % 32), 32) + " FROM w", "+OK [SUM(c0):0,..."),
           (S + "SELECT " + j(lambda k: "SUM(c%d + 1)" % (k % 32), 33) + " FROM w", "-ERR sql: ..."),
           (S + "SELECT c0 FROM w ORDER BY " + j(lambda k: "c%d" % k, 16), "+OK [c0:0;0]"),
           (S + "SELECT c0 FROM w ORDER BY " + j(lambda k: "c%d" % k, 17), "-ERR sql: ..."),
           (S + "CREATE TABLE k (%s)" % j(lambda k: "c%d INTEGER UNIQUE" % k, 8), OK0),
           (S + "CREATE TABLE l (%s)" % j(lambda k: "c%d INTEGER UNIQUE" % k, 9),
            NO + "more than 8 keys and indexes..."),
           (S + "CREATE INDEX more ON k (c0)", NO + "more than 8 keys and indexes..."),
           (S + "CREATE TABLE u (s TEXT UNIQUE, d TEXT DEFAULT '%s')" % ("d" * 255), OK0),
           (S + "CREATE TABLE v (d TEXT DEFAULT '%s')" % ("d" * 256), NO + "DEFAULT takes a plain value..."),
           (S + "INSERT INTO u (s) VALUES (?)\x1fs" + "k" * 1023, "+OK 1 0"),
           (S + "INSERT INTO u (s) VALUES (?)\x1fs" + "k" * 1023, NO + "a value that is there already: s"),
           (S + "INSERT INTO u (s) VALUES (?)\x1fs" + "k" * 1024, NO + "a key is longer than 1,023 bytes..."),
           (S + "SELECT LENGTH(s), LENGTH(d) FROM u", "+OK [LENGTH(s):0,LENGTH(d):0;1023,255]"),
           (S + "INSERT INTO w (c0) VALUES " + j(lambda k: "(?)", 2730, ",") + "\x1fi7" * 2730, "+OK 2730 0"),
           (S + "INSERT INTO w (c0) VALUES " + j(lambda k: "(?)", 2731, ",") + "\x1fi7" * 2731, NO + "too many values"),
           (S + "SELECT COUNT(*) FROM w WHERE c0 = 7", "+OK [COUNT(*):0;2730]"),
           (S + "SELECT " + "(" * 40 + "1" + ")" * 40, "+OK [..."), (S + "SELECT " + "(" * 5000 + "1" + ")" * 5000,
            "-ERR sql: ..."),
           (S + "CREATE TABLE " + "n" * 63 + " (a INTEGER)", OK0), (S + "CREATE TABLE " + "n" * 64 + " (a INTEGER)",
            "-ERR sql: ..."),
           (S + "CREATE TABLE vv (v VECTOR(16382))", OK0), (S + "CREATE TABLE vw (v VECTOR(16383))",
                                                            NO + "VECTOR(n) takes 1 to 16382 dimensions..."),
           (S + "CREATE TABLE vw (v VECTOR(0))", NO + "VECTOR(n) takes 1 to 16382 dimensions...")]
    return out


def types():
    """What a column takes, and its rules."""
    big = 2 ** 53 - 1
    t = [("OPEN", "+OK 0"),
         (S + "CREATE TABLE t (id INTEGER PRIMARY KEY, a INTEGER, b REAL, s TEXT NOT NULL DEFAULT 'none', f BOOLEAN)",
          OK0),
         (S + "INSERT INTO t (a, b, f) VALUES (%d, 0.1, TRUE), (-%d, -1e300, FALSE)" % (big, big), "+OK 2 2"),
         (S + "SELECT * FROM t ORDER BY id", "+OK [id:0,a:0,b:1,s:2,f:0;1,%d,0.1,none,1;2,-%d,-1e+300,none,0]" % (big,
            big)),
         (S + "INSERT INTO t (a) VALUES (%d)" % 2 ** 53, NO + "not a whole number below 2^53..."),
         (S + "INSERT INTO t (a) VALUES (1.5)", NO + "not a whole number below 2^53..."),
         (S + "INSERT INTO t (a) VALUES (2.0)", "+OK 1 3"),
         (S + "INSERT INTO t (a) VALUES ('7')", NO + CELLS + "..."), (S + "INSERT INTO t (s) VALUES (7)",
            NO + CELLS + "..."),
         (S + "INSERT INTO t (s) VALUES (NULL)", NO + "NULL is not allowed here: s"), (S + "UPDATE t SET s = NULL",
            NO + "NULL is not allowed here: s"),
         (S + "INSERT INTO t (id) VALUES (3)", NO + "a value that is there already: id"),
         (S + "INSERT INTO t (id) VALUES (%d)" % big, "+OK 1 %d" % big), (S + "INSERT INTO t (a) VALUES (1)",
            NO + "no numbers are left for new rows"),
         (S + "UPDATE t SET a = 1, a = 2", NO + "a column is set twice..."),
         (S + "UPDATE t SET id = id + 1 WHERE id < 9", "+OK 3 0"),
         (S + "SELECT id FROM t ORDER BY id LIMIT 3", "+OK [id:0;2;3;4]"),
         (S + "CREATE TABLE p (a INTEGER, b TEXT, PRIMARY KEY (a, b))", OK0),
         (S + "INSERT INTO p VALUES (1, 'x'), (1, 'y'), (2, 'x')", "+OK 3 0"),
         (S + "INSERT INTO p VALUES (3, 'z'), (1, 'y')", "-ERR sql: a value that is there already..."),
         (S + "INSERT INTO p VALUES (4, NULL)", NO + "NULL is not allowed here..."), (S + "SELECT COUNT(*) FROM p",
            "+OK [COUNT(*):0;3]"),
         (S + "CREATE TABLE v (id INTEGER PRIMARY KEY, q VECTOR(2))", OK0), (S + "INSERT INTO v (id) VALUES (1)",
            NO + "a vector needs a value..."),
         (S + "INSERT INTO v VALUES (1, '[1,2,3]')", NO + "not a vector of this column's size..."),
         (S + "INSERT INTO v VALUES (1, '[1,2]')", "+OK 1 1"),
         (S + "UPDATE v SET q = '[3,4]'", NO + "a VECTOR is not changed by UPDATE..."),
         (S + "SELECT 1 / 0, 7 / 2, 7 % 0, -7 / 2, 7.0 / 2",
          "+OK [1 / 0:0,7 / 2:0,7 % 0:0,-7 / 2:0,7.0 / 2:1;\\N,3,\\N,-3,3.5]")]
    return t


def refused():
    """What docs/SQL.md says it does not take: an error that names the word, and nothing done."""
    t = [("OPEN", "+OK 0"), (S + "CREATE TABLE t (id INTEGER PRIMARY KEY, a INTEGER, s TEXT)", OK0),
         (S + "INSERT INTO t VALUES (1, 2, 'x')", "+OK 1 1")]
    for q in ("SELECT (SELECT 1)", "SELECT a FROM t WHERE a IN (SELECT 1)", "SELECT a FROM (SELECT * FROM t)",
              "SELECT a FROM t UNION SELECT 1",
              "SELECT CASE WHEN a THEN 1 END FROM t", "SELECT CAST(a AS TEXT) FROM t", "CREATE VIEW v AS SELECT 1",
              "CREATE TRIGGER x",
              "CREATE TABLE c (a INTEGER CHECK (a > 0))", "CREATE TABLE c (a INTEGER REFERENCES t(id))",
              "SELECT * FROM t RIGHT JOIN t u ON 1 = 1",
              "SELECT * FROM t JOIN t u USING (id)", "SELECT SUM(a) OVER () FROM t", "INSERT INTO t SELECT 1, 2, 'y'",
              "INSERT INTO t VALUES (1, 2, 'y') ON CONFLICT DO NOTHING",
              "INSERT INTO t VALUES (2, 2, 'y') RETURNING id", "INSERT OR REPLACE INTO t VALUES (1, 3, 'z')",
              "SELECT DATE('now')", "ALTER TABLE t RENAME TO u", "ALTER TABLE t DROP COLUMN a", "PRAGMA table_info(t)",
              "EXPLAIN SELECT 1", "WITH x AS (SELECT 1) SELECT 1",
              "SELECT [a] FROM t", "SELECT 0x10", "SELECT a FROM t WHERE s ILIKE 'x'", "SELECT 1; SELECT 2",
              "DELETE FROM t; DROP TABLE t", "TRUNCATE t", "VACUUM",
              "SELECT a FROM t WHERE", "SELECT FROM t", "INSERT INTO t VALUES (1, 2)", "SELECT nothere FROM t",
              "SELECT * FROM nothere", "", "   ", "SELECT 'x", "/* x"):
        t.append((S + q, "-ERR sql: ..."))
    return t + [(S + "SELECT * FROM t", "+OK [id:0,a:0,s:2;1,2,x]"), (S + "SHOW TABLES", "+OK [name:2,rows:0;t,1]"),
                (S + "SELECT ? FROM t\x1fsx'; DROP TABLE t; --", "+OK [?:2;x'\\; DROP TABLE t\\; --]"),
                (S + "SELECT 1;", "+OK [1:0;1]"),
                (S + "SELECT ?, ?\x1fi1", NO + "no value was sent for this..."), (S + "SELECT 1\x1fi1", "..."),
                (S + "SELECT ?\x1fz1", NO + "a value that cannot be read..."),
                ("SQL 9 SELECT * FROM t", NO + "no such handle"), ("SQL", "-ERR ..."), ("SQL x SELECT 1", "-ERR ...")]


def older():
    """The older commands beside SQL: a table with rules is closed to their writing, a NULL is an empty field."""
    return [("OPEN", "+OK 0"), (S + "CREATE TABLE r (id INTEGER PRIMARY KEY, a INTEGER, b REAL, s TEXT)", OK0),
            (S + "INSERT INTO r (a, b, s) VALUES (5, 1.5, 'x'), (NULL, NULL, NULL), (7, 2.5, '')", "+OK 3 3"),
            ("INSERT 0 0 4,1,1,x", RULES), ("UPDATE 0 0 1 9 0 0 1", RULES), ("UPDR 0 0 0 1 9", RULES),
            ("INSERTS 0 0 2 4,1,1,x;5,1,1,x", "-ERR ..."),
            ("GET 0 0 0", "+OK 1,5,1.5,x"), ("GET 0 0 1", "+OK 2,,,"), ("SELGT 0 0 1 0", "+OK [1,5,1.5,x;3,7,2.5,]"),
            ("COUNT 0 0", "+OK 3"),
            ("SUM 0 0 1", "+OK 12"), ("MIN 0 0 1", "+OK 5"), ("MAX 0 0 2", "+OK 2.5"), ("FCOUNT 0 0 1 0", "+OK 2"),
            ("DELETE 0 0 1", "+OK..."), (S + "SELECT COUNT(*), COUNT(a) FROM r", "+OK [COUNT(*):0,COUNT(a):0;2,2]"),
            ("CREATE 0 o a:0,s:2", "+OK 1"), ("INSERT 0 1 1,one", "+OK 0"), (S + "INSERT INTO o VALUES (2, NULL)",
            "+OK 1 0"), ("INSERT 0 1 3,", "+OK 2"),
            (S + "SELECT a, s IS NULL FROM o ORDER BY a", "+OK [a:0,s IS NULL:0;1,0;2,1;3,0]"), ("UPDRS 0 1 1 1 two",
            "+OK..."),
            (S + "SELECT s FROM o WHERE a = 2", "+OK [s:2;two]"), (S + "CREATE UNIQUE INDEX os ON o (a)", OK0),
            ("INSERT 0 1 9,nine", RULES),
            (S + "DROP INDEX os", OK0), ("INSERT 0 1 9,nine", "+OK 3"), (S + "SELECT COUNT(*) FROM o",
            "+OK [COUNT(*):0;4]"),
            # the older COMMIT and ROLLBACK count what they did, also after SQL's
            (S + "BEGIN", OK0), (S + "COMMIT", OK0), ("BEGIN", "+OK"), ("INSERT 0 1 5,five", "+OK 4"),
            ("COMMIT", "+OK 1"),
            (S + "BEGIN", OK0), (S + "ROLLBACK", OK0), ("BEGIN", "+OK"), ("INSERT 0 1 6,six", "+OK 5"),
            ("INSERT 0 1 7,seven", "+OK 6"), ("ROLLBACK", "+OK 2"), ("BEGIN", "+OK"), ("COMMIT", "+OK 0")]
