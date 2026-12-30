#!/usr/bin/env python3
"""Extreme numbers in every operator and function of the SQL, and into every kind of column, beside SQLite.

  python -I check/sqledge.py [--engine PATH] [--show N]

Each pair of the numbers below goes through each operator: the greatest whole numbers, past 64 bits, both infinities
(made by arithmetic), halves, NULL. An answer must be SQLite's, an error must be one there too, and the engine never
traps. SQLite cuts the places of ROUND and SUBSTR to 32 bits, so those are asked inside them.
"""
import argparse, itertools, math, os, re, sqlite3, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(HERE, "..", "build")
NUMS = ["0", "1", "-1", "2", "-3", "5.5", "-0.5", "0.0", "1e300", "-1e300", "1e308 * 10", "-1e308 * 10",
        "9007199254740991", "-9007199254740991", "9223372036854775807.0", "-9223372036854775808.0", "1e19",
        "4294967296", "2147483648", "-2147483649", "0.000001", "NULL"]
SMALL = ["0", "1", "-1", "2", "-3", "5", "2147483647", "-2147483647", "NULL"]
START = ["CREATE TABLE t (id INTEGER PRIMARY KEY, r REAL)",
         "INSERT INTO t (r) VALUES (1e308), (-1e308), (1), (NULL), (0), (1.7976931348623157e308)",
         "UPDATE t SET r = r * 10 WHERE id < 3",
         "CREATE TABLE w (id INTEGER PRIMARY KEY, i INTEGER, r REAL, u INTEGER UNIQUE)"]


def questions():
    q = ["SELECT (%s) %s (%s)" % (a, op, b) for op in "+ - * / % < <= = <> > >= IS".split()
         for a, b in itertools.product(NUMS, NUMS)]
    # whole numbers past 2^53 made by arithmetic, as either side of a division
    q += ["SELECT 9007199254740991 * %d / (%s)" % (k, b) for k in (9007199254740991, -9007199254740991)
          for b in NUMS]
    one = ["ABS(%s)", "ROUND(%s)", "-(%s)", "COALESCE(%s, 3)", "NOT (%s)", "(%s) AND 1", "(%s) OR 0",
           "(%s) IN (1, 2, 1e300)", "(%s) BETWEEN -1 AND 1e300", "SUM(%s)", "AVG(%s)", "MIN(%s)", "SUM(%s) %% -1",
           "(%s) IS NULL"]
    col = ["id FROM t WHERE r > %s ORDER BY id", "id FROM t WHERE r <= %s ORDER BY id", "id FROM t WHERE id = %s",
           "id FROM t WHERE id >= %s ORDER BY id", "id FROM t WHERE r BETWEEN %s AND 5 ORDER BY id",
           "id %% (%s) FROM t ORDER BY id", "id / (%s) FROM t ORDER BY id", "r %% (%s) FROM t ORDER BY id",
           "SUM(r * (%s)) FROM t", "SUM(r), AVG(r) FROM t WHERE r < %s", "MAX(r) FROM t WHERE r <> %s",
           "id FROM t ORDER BY id LIMIT %s", "id FROM t ORDER BY id LIMIT 2 OFFSET %s"]
    for a in NUMS:
        q += ["SELECT " + x % a for x in one + col if "LIMIT" not in x or a != "-9223372036854775808.0"]
        for b in SMALL: q.append("SELECT ROUND(%s, %s)" % (a, b))
    q += ["SELECT SUBSTR('hello world', %s, %s)" % p for p in itertools.product(SMALL, SMALL)]
    q += ["SELECT SUM(r), AVG(r), SUM(DISTINCT r), COALESCE(SUM(r), 7), SUM(r) IS NULL FROM t",
          "SELECT id > 2, SUM(r) FROM t GROUP BY id > 2 ORDER BY SUM(r), 1",
          "SELECT id > 2 FROM t GROUP BY id > 2 HAVING SUM(r) > 0"]
    for i, a in enumerate(NUMS):                                 # stored, and refused where SQLite refuses
        for c in ("i", "r", "u", "id"):
            q.append("INSERT INTO w (%s) VALUES (%s)" % (c, a))
            q.append("SELECT id, i, r, u FROM w ORDER BY id")
            q.append("UPDATE w SET %s = %s WHERE r IS NULL AND id < 9 AND id > %d" % (c, a, 9 - i % 9))
        q.append("DELETE FROM w WHERE id > 4000000 OR id < 0")
    return q


def num(x):
    try: return float(x)
    except ValueError: return x


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=os.path.join(BUILD, "engine.tbin"))
    ap.add_argument("--show", type=int, default=12)
    a = ap.parse_args()
    con = sqlite3.connect(":memory:", isolation_level=None)
    for s in START: con.execute(s + (" STRICT" if s.startswith("CREATE") else ""))
    asked = questions()
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "lines.txt")
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write("OPEN\n" + "".join("SQL 0 %s\n" % s for s in START + asked))
        exe = os.path.join(BUILD, "cdb-replay" + (".exe" if os.name == "nt" else ""))
        out = subprocess.run([exe, a.engine, p], capture_output=True).stdout.decode("utf-8", "replace")
    got = re.findall(r"(\+OK[^\r\n]*|-ERR[^\r\n]*)", out)[1 + len(START):]
    if len(got) != len(asked): sys.exit("%d answers to %d lines" % (len(got), len(asked)))
    bad = errors = 0
    for s, g in zip(asked, got):
        try:
            rows = [tuple(float(v) if isinstance(v, (int, float)) else v for v in r) for r in con.execute(s)]
        except sqlite3.Error as e:
            rows = str(e)
        if g.startswith("-ERR"):
            mine = None
        elif s.startswith("SELECT"):
            mine = [tuple(None if v == "\\N" else num(v) for v in re.split(r"(?<!\\),", r))
                    for r in re.split(r"(?<!\\);", g[g.index("[") + 1:-1])[1:]]
        else:
            mine = []
        errors += mine is None
        if "trap" in g or (mine is None) != isinstance(rows, str) or (mine is not None and mine != rows):
            bad += 1
            if bad <= a.show: print("DIFFERS %s\n   ours   %s\n   SQLite %s" % (s, g[:150], str(rows)[:150]))
    print("sqledge: %d lines, %d of them errors on both sides, %d differ: %s"
          % (len(asked), errors, bad, "FAIL" if bad else "PASS"))
    return 1 if bad or errors < 50 else 0


if __name__ == "__main__":
    sys.exit(main())
