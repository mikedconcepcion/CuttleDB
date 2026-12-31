#!/usr/bin/env python3
"""words and vectors inside SELECT, UPDATE and DELETE, against answers worked out here.

  python -I check/sqlnear.py [--dbs N] [--n STATEMENTS] [--seed S] [--rows MOST] [--engine PATH]

SQLite has neither, so the reference is this file: BM25 by its formula (k1 1.5, b 0.75; every row counts, one without a
text as one of no words), a row matching when it has one of the words; the distances in binary64. Now and then the older
LSEARCH and KNN are asked the same. The rows are kept in SQLite, so any other condition is SQLite's to answer.
"""
import argparse, math, os, random, re, shutil, sqlite3, struct, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sql1  # noqa: E402

WORDS = ["red", "fox", "blue", "sky", "house", "hound", "river", "stone", "a", "the", "x9", "2026"]
S = "SQL 0 "


def f32(x): return struct.unpack("<f", struct.pack("<f", x))[0]


def words(s): return [w.lower() for w in re.findall(r"[A-Za-z0-9]+", s or "")]


class Db:
    def __init__(self, rng, most):
        self.rng = rng; self.dim = rng.choice([1, 2, 3, 8, 17, 40]); self.most = most; self.next = 1
        self.rows = {}                                                 # id: (body, title, vector, n)
        self.con = sqlite3.connect(":memory:"); self.con.create_function("hit", 2, self.hit)
        self.con.create_function("score", 1, lambda i: self.bm.get(i, 0.0))
        self.con.create_function("dist", 2, self.dist)
        self.con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, body TEXT, title TEXT, n INTEGER)")
        self.con.execute("CREATE TABLE u (n INTEGER PRIMARY KEY, name TEXT)")
        self.hnsw = False; self.bm = {}; self.q = []

    # ---- the reference
    def hit(self, i, col):
        return None if self.rows[i][col] is None else int(bool(set(words(self.rows[i][col])) & set(self.q[col])))

    def rank(self, col, q):
        """every row's score for the words q in the column"""
        toks = {i: words(r[col]) for i, r in self.rows.items()}
        n = len(toks); avg = sum(map(len, toks.values())) / n if n else 0
        if avg < 1e-6: avg = 1.0
        seen = list(dict.fromkeys(q)); out = {}
        for w in seen:
            df = sum(1 for t in toks.values() if w in t)
            if not df: continue
            idf = math.log((n - df + 0.5) / (df + 0.5) + 1.0)
            for i, t in toks.items():
                tf = t.count(w)
                if tf: out[i] = f32(out.get(i, 0.0) + idf * (tf * 2.5 / (tf + 1.5 * 0.25 + 1.5 * 0.75 / avg * len(t))))
        return out

    def dist(self, i, op):
        a, b = self.rows[i][2], self.v
        if op == 0: return math.dist(a, b)
        xy = math.fsum(p * q for p, q in zip(a, b))
        if op == 2: return -xy
        m = math.sqrt(math.fsum(p * p for p in a) * math.fsum(q * q for q in b))
        return 1.0 if m == 0 else 1 - max(-1.0, min(1.0, xy / m))

    # ---- what is written
    def text(self):
        r = self.rng
        if r.random() < 0.08: return None
        if r.random() < 0.05: return ""
        s = r.choice([" ", ", ", "-"]).join(r.choice([w, w.upper(), w.capitalize()]) for w in
                                            r.choices(WORDS, weights=range(len(WORDS), 0, -1), k=r.randint(1, 9)))
        return s

    def vec(self):
        r = self.rng
        if r.random() < 0.05: return [0.0] * self.dim
        if r.random() < 0.1 and self.rows: return list(r.choice(list(self.rows.values()))[2])
        return [f32(r.choice([r.randint(-3, 3), round(r.uniform(-9, 9), 3)])) for _ in range(self.dim)]

    def vt(self, v): return "[" + ", ".join(repr(x) for x in v) + "]"

    def create(self):
        out = [(S + "CREATE TABLE t (id INTEGER PRIMARY KEY, body TEXT, title TEXT, v VECTOR(%d) NOT NULL, n INTEGER)"
                % self.dim, "ok"),
               (S + "CREATE TABLE u (n INTEGER PRIMARY KEY, name TEXT)", "ok")]
        for k in range(0, 8, 2):
            self.con.execute("INSERT INTO u VALUES (?, ?)", (k, "n%d" % k))
            out.append((S + "INSERT INTO u VALUES (%d, 'n%d')" % (k, k), "ok"))
        return out

    def insert(self):
        rows = []
        for _ in range(self.rng.choice([1, 2, 5, self.rng.randint(1, self.most)])):
            b, t, v, n = self.text(), self.text(), self.vec(), self.rng.randint(0, 9)
            self.rows[self.next] = (b, t, v, n)
            self.con.execute("INSERT INTO t VALUES (?, ?, ?, ?)", (self.next, b, t, n))
            rows.append((self.next, b, t, self.vt(v), n)); self.next += 1
        q = lambda x: "NULL" if x is None else "'%s'" % x if isinstance(x, str) else str(x)
        out = []
        for k in range(0, len(rows), 40):
            out.append((S + "INSERT INTO t VALUES " + ", ".join("(" + ", ".join(map(q, r)) + ")"
                    for r in rows[k:k + 40]), "ok"))
        return out

    # ---- a question: its text, and SQLite's with hit(), score() and dist() in the places of ours
    def match(self, col, vals):
        q = " ".join(self.rng.choices(WORDS + ["nowhere"], k=self.rng.choice([1, 1, 1, 2, 2, 3, 5])))
        self.q = {**(self.q if isinstance(self.q, dict) else {}), col: words(q)}
        self.last = col
        name = self.p + ["body", "title"][col]
        if self.rng.random() < 0.5: vals.append(q); return "%s MATCH ?" % name, "hit(%sid, %d)" % (self.p, col)
        return "%s MATCH '%s'" % (name, q), "hit(%sid, %d)" % (self.p, col)

    def cond(self, vals, col=None, deep=0):
        """a condition: ours, SQLite's; the MATCH, when there is one, on the column col"""
        r = self.rng; k = r.random()
        if col is not None and (deep > 1 or k < 0.45): return self.match(col, vals)
        if col is None and k < 0.75 or deep > 1:
            c = r.choice(["%sn < %d", "%sn = %d", "%sid %% 3 = %d", "%sn IN (1, 2, %d)"]) % (self.p, r.randint(0, 8))
            return c, c
        if k < 0.6 or col is None:
            a, b = self.cond(vals, col, deep + 1); return "NOT (%s)" % a, "NOT (%s)" % b
        op = r.choice([" AND ", " AND ", " OR "]); left = r.random() < 0.5
        a = self.cond(vals, col if left else None, deep + 1); b = self.cond(vals, None if left else col, deep + 1)
        return "(%s%s%s)" % (a[0], op, b[0]), "(%s%s%s)" % (a[1], op, b[1])

    def near(self, vals):
        op = self.rng.randrange(3); self.v = self.vec(); s = self.vt(self.v)
        if self.rng.random() < 0.5: vals.append(s); s = "?"
        else: s = "'%s'" % s
        sign = ["<->", "<=>", "<#>"][op]
        return ("%sv %s %s" % (self.p, sign, s) if self.rng.random() < 0.8 else "%s %s %sv" % (s, sign,
                self.p)), "dist(%sid, %d)" % (self.p, op), op

    def ask(self):
        r = self.rng; vals = []; self.q = {}; self.p = ""; k = r.random(); col = r.randrange(2)
        if k < 0.30:                                                    # the best of a MATCH
            m, h = self.match(col, vals); more = ("", "")
            if r.random() < 0.4: c = self.cond(vals); more = (" AND " + c[0], " AND " + c[1])
            self.bm = self.rank(col, self.q[col])
            tail = r.choice(["", " LIMIT %d" % r.randint(0, 20), " LIMIT %d OFFSET %d" % (r.randint(1, 9),
                    r.randint(0, 9))])
            last = r.choice(["", ", id"]); how = "exact" if last or not tail else "scores"
            if r.random() < 0.5:
                ours = "SELECT id, SCORE() AS s FROM t WHERE %s%s ORDER BY s DESC%s%s" % (m, more[0], last, tail)
            else: ours = "SELECT id, SCORE() FROM t WHERE %s%s ORDER BY SCORE() DESC%s%s" % (m, more[0], last, tail)
            ref = "SELECT id, score(id) FROM t WHERE %s%s ORDER BY 2 DESC%s%s" % (h, more[1], last, tail)
            return ours, vals, ref, how if last else ("scores" if tail else "bag")
        if k < 0.42:                                                    # any condition with a MATCH in it
            c = self.cond(vals, col); self.bm = self.rank(col, self.q[col])
            w = r.choice(["id, SCORE()", "id"]); x = w.replace("SCORE()", "score(id)")
            return "SELECT %s FROM t WHERE %s" % (w, c[0]), vals, "SELECT %s FROM t WHERE %s" % (x, c[1]), "bag"
        if k < 0.50:                                                    # groups
            m, h = self.match(col, vals); self.bm = self.rank(col, self.q[col])
            return ("SELECT n, COUNT(*), MAX(SCORE()), SUM(id) FROM t WHERE %s GROUP BY n" % m, vals,
                    "SELECT n, COUNT(*), MAX(score(id)), SUM(id) FROM t WHERE %s GROUP BY n" % h, "bag")
        if k < 0.60:                                                    # two tables
            self.p = "t."; m, h = self.match(col, vals); self.bm = self.rank(col, self.q[col]); left = r.random() < 0.4
            f = r.choice([("t %sJOIN u ON u.n = t.n" % ("LEFT " if left else "")), "u JOIN t ON t.n = u.n",
                          "u JOIN t ON t.n > u.n"])
            if r.random() < 0.3 and not left:
                j = "SELECT u.name, t.id, %s FROM u LEFT JOIN t ON t.n = u.n AND %s"
                return j % ("SCORE()", m), vals, j % ("CASE WHEN t.id IS NULL THEN NULL ELSE score(t.id) END", h), "bag"
            return ("SELECT t.id, u.name, SCORE() FROM %s WHERE %s" % (f, m), vals,
                    "SELECT t.id, u.name, score(t.id) FROM %s WHERE %s" % (f, h), "bag")
        if k < 0.64:                                                    # both columns, or the same words twice
            a, ha = self.match(0, vals); b, hb = self.match(1, vals); op = r.choice(["AND", "OR"])
            return "SELECT id FROM t WHERE %s %s %s" % (a, op, b), vals, "SELECT id FROM t WHERE %s %s %s" % (ha, op,
                hb), "bag"
        d, x, op = self.near(vals); c = ("", "")
        if r.random() < 0.5:
            col = r.choice([None, None, col]); y = []                    # (the values stand in the text's order)
            c = self.cond(y, col); c = (" WHERE " + c[0], " WHERE " + c[1]); self.bm = {}
            if k < 0.82 and op == 1 and not y and r.random() < 0.3: c = ("", "")
        else: y = []
        if k < 0.82:                                                    # the nearest
            lim = r.choice([" LIMIT %d" % r.randint(1, 12), " LIMIT %d OFFSET %d" % (r.randint(1, 5), r.randint(0, 5)),
                            ""])
            if self.hnsw and op == 1 and not c[0] and lim: how = "graph"
            else: how = "scores" if lim else "bag"
            return ("SELECT id, %s AS d FROM t%s ORDER BY d%s" % (d, c[0], lim), vals + y,
                    "SELECT id, %s FROM t%s ORDER BY 2%s" % (x, c[1], lim), how)
        if k < 0.93:
            return ("SELECT id, %s FROM t%s" % (d, c[0]), vals + y, "SELECT id, %s FROM t%s" % (x, c[1]), "bag")
        lim = r.choice([0.5, 1, 3])
        return ("SELECT COUNT(*), MIN(id) FROM t WHERE %s < %s" % (d, lim), vals,
                "SELECT COUNT(*), MIN(id) FROM t WHERE %s < %s" % (x, lim), "bag")

    def change(self):
        vals = []; self.q = {}; self.p = ""; r = self.rng
        if r.random() < 0.6: c = self.cond(vals, r.randrange(2)); more = (" AND n < %d" % r.randint(1, 6))
        else: d, x, _ = self.near(vals); c = ("%s < 0.9" % d, "%s < 0.9" % x); more = " AND id % 4 = 1"
        ids = [i for i, in self.con.execute("SELECT id FROM t WHERE %s%s" % (c[1], more))]
        if r.random() < 0.5:
            out = "DELETE FROM t WHERE %s%s" % (c[0], more)
            for i in ids: del self.rows[i]
            self.con.executemany("DELETE FROM t WHERE id = ?", [(i,) for i in ids])
        else:
            col = r.randrange(2); s = self.text(); name = ["body", "title"][col]
            out = "UPDATE t SET %s = %s WHERE %s%s" % (name, "NULL" if s is None else "'%s'" % s, c[0], more)
            for i in ids:
                a = list(self.rows[i]); a[col] = s; self.rows[i] = tuple(a)
            self.con.executemany("UPDATE t SET %s = ? WHERE id = ?" % name, [(s, i) for i in ids])
        return [(S + sql1.wire(out, vals), ("changed", len(ids)))]


def close(a, b, size=1.0):
    """equal but for binary32's rounding, among terms of that size"""
    if a is None or b is None: return a is b
    if isinstance(a, str) or isinstance(b, str): return a == b
    return abs(a - b) <= 2e-6 * max(1.0, abs(a), abs(b)) if size <= 1 else abs(a - b) <= 4e-7 * size


FOUND = [0, 0]                                                   # of the graph's answers: as near as the true ones, all


def judge(got, want):
    """r0 None when the answer is right, else what is wrong"""
    kind = want[0]
    if kind == "changed":
        return None if got.startswith(b"+OK %d " % want[1]) else "changed rows: want %d" % want[1]
    ref, how, size = want[1], want[2], want[4]
    r = sql1.reply(got)
    if r[0] != "rows": return "no rows"
    rows = r[3]
    if len(rows) != len(ref): return "%d rows, want %d" % (len(rows), len(ref))
    k = (lambda x: tuple((v is None, isinstance(v, str), v if v is not None else 0) if not isinstance(v,
            float) else (False, False, 0) for v in x))
    if how == "bag": a, b = sorted(rows, key=k), sorted(ref, key=k)
    else: a, b = rows, ref
    if how in ("scores", "graph"):                                 # the order is theirs, which of the equal ones is not
        byid = want[3]
        for x, y in zip(a, b):
            if not close(x[1], byid(x[0]), size): return "row %s: %s, want %s" % (x[0], x[1], byid(x[0]))
            if how == "scores" and not close(x[1], y[1], size): return "place of %s: %s, want %s" % (x[0], x[1], y[1])
        if len({x[0] for x in a}) != len(a): return "a row twice"
        if how == "graph": FOUND[0] += sum(close(x[1], y[1], size) for x, y in zip(a, b)); FOUND[1] += len(a)
        return None
    for x, y in zip(a, b):
        if len(x) != len(y) or not all(close(p, q, size if isinstance(q, float) else 1.0) for p, q in zip(x, y)):
            return "%s, want %s" % (x, y)
    return None


def database(rng, n, most, tmp):
    db = Db(rng, most); out = db.create() + db.insert(); hits = 0; left = 0
    db.con.isolation_level = None
    for _ in range(n):
        k = rng.random()
        if left:                                                        # inside a transaction
            left -= 1
            if not left:
                how = rng.choice(["ROLLBACK", "ROLLBACK", "COMMIT"]); out.append((S + how, "ok"))
                db.con.execute(how)
                if how == "ROLLBACK": db.rows, db.next = old
                continue
            if (0.22 if db.rows else 0.12) <= k < 0.26: continue             # DROP INDEX is refused in one
        elif k > 0.97:
            out.append((S + "BEGIN", "ok"))
            db.con.execute("BEGIN")
            old = (dict(db.rows), db.next)
            left = rng.randint(2, 8)
            continue
        elif k > 0.96: out += [("SAVE 0 " + tmp, "ok"), ("CLOSE 0", None), ("LOAD " + tmp, "ok")]; continue
        if k < 0.12: out += db.insert()
        elif k < 0.22 and db.rows: out += db.change()
        elif k < 0.24 and not db.hnsw: out.append((S + "CREATE INDEX hv ON t USING HNSW (v)", "ok")); db.hnsw = True
        elif k < 0.26:
            out.append((S + rng.choice(["DROP INDEX IF EXISTS nob", "CREATE INDEX IF NOT EXISTS kn ON t (n)"]), "ok"))
        elif k < 0.29:
            q = rng.choices(WORDS, k=2); out.append(("LSEARCH 0 0 1 100000 " + " ".join(q), ("old", db.rank(0, q))))
        else:
            ours, vals, ref, how = db.ask()
            rows = db.con.execute(ref).fetchall(); hits += bool(rows)
            if " AS d" in ours:
                table = {i: db.dist(i, int(re.search(r"dist\(id, (\d)\)", ref).group(1))) for i in db.rows}
            else: table = dict(db.bm)
            size = 1.0                                                   # an inner product: the lengths multiplied
            if "<#>" in ours: size = max([1.0] + [math.hypot(*r[2]) * math.hypot(*db.v) for r in db.rows.values()])
            out.append((S + sql1.wire(ours, vals), ("rows", rows, how, lambda i, t=table: t.get(i, 0.0), size)))
    if left: out.append((S + "ROLLBACK", "ok"))
    return out, hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dbs", type=int, default=60)
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--seed", type=int, default=1); ap.add_argument("--rows", type=int, default=60)
    ap.add_argument("--engine", default=os.path.join(sql1.BUILD, "engine.tbin"))
    ap.add_argument("--show", type=int, default=8)
    a = ap.parse_args(); rng = random.Random(a.seed); lines, wants, hits = [], [], 0
    d = tempfile.mkdtemp(prefix="sqln", dir=sql1.BUILD).replace("\\", "/"); tmp = d + "/a"
    for _ in range(a.dbs):
        out, h = database(rng, a.n, rng.choice([3, 20, a.rows, a.rows]), tmp); hits += h
        lines += ["OPEN"] + [x for x, _ in out] + ["CLOSE 0"]; wants += [None] + [w for _, w in out] + [None]
    got = sql1.run(a.engine, lines); shutil.rmtree(d); bad = 0; kinds = {}
    for x, w, g in zip(lines, wants, got):
        if w is None: continue
        if w == "ok": err = None if g.startswith(b"+OK") else "refused"
        elif w[0] == "old":
            r = [p.split(b":") for p in g.strip()[5:-1].split(b";") if p]
            err = None if len(r) == len(w[1]) and all(abs(float(p[1]) - v) < 1e-4 for p, v in
                                                      zip(r, sorted(w[1].values(),
                    reverse=True))) else "LSEARCH differs"
        else: err = judge(g, w)
        name = w if isinstance(w, str) else w[0] + (" " + w[2] if w[0] == "rows" else "")
        kinds[name] = kinds.get(name, 0) + 1
        if err:
            bad += 1
            if bad <= a.show: print("--", x[:300].replace("\x1f", "|"), "\n  ", err, "\n  ", g[:300])
    tested = hits > len(lines) // 10; near = FOUND[0] / max(1, FOUND[1])
    if FOUND[1] > 200 and near < 0.98: print("-- the vector index found %.1f%% of the nearest" % (100 * near)); bad += 1
    print("%s: %d databases, %d answers, %d differ; %d questions with rows; the index's nearest %.1f%% of %d; %s" % (
        "FAIL" if bad or not tested else "PASS", a.dbs, sum(kinds.values()), bad, hits, 100 * near, FOUND[1],
            ", ".join("%s %d" % p for p in sorted(kinds.items()))))
    sys.exit(1 if bad or not tested else 0)


if __name__ == "__main__":
    main()
