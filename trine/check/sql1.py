#!/usr/bin/env python3
"""random SQL through CuttleDB and through SQLite (STRICT tables), every answer compared.

  python -I check/sql1.py [--n N] [--seed S] [--engine PATH] [--dbs D] [--kinds K,K] [--keep FILE]

Values are compared as values (a whole number, a real, a text, NULL), with their column's type and its name.
"""
import argparse, math, os, random, re, shutil, sqlite3, struct, subprocess, sys, tempfile

if sqlite3.sqlite_version_info < (3, 45):    # 3.37.2 differs from today's SQLite in HAVING and in STRICT tables
    sys.exit("sql1: Python has SQLite %s here; the answers are compared with 3.45 or newer" % sqlite3.sqlite_version)

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(HERE, "..", "build")


def wire(sql, values=()):
    """The line for one statement: its escapes, then its values."""
    def esc(s):
        return s.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\x1f", "\\s")
    out = esc(sql)
    for v in values:
        if v is None: out += "\x1fn"
        elif isinstance(v, bool) or isinstance(v, int): out += "\x1fi%d" % v
        elif isinstance(v, float): out += "\x1ff" + repr(v)
        else: out += "\x1fs" + esc(v)
    return out


def reply(b):
    """A reply read: ("err", text), ("ok", changed, last id) or ("rows", names, types, rows)."""
    if b.startswith(b"-ERR"): return ("err", b.decode("utf-8", "replace").strip())
    if not b.startswith(b"+OK ["):
        p = b.decode().split()
        return ("ok",) + tuple(int(x) for x in p[1:])
    if not b.endswith(b"]\r\n"): return ("cut", b[-40:])
    rows, row, cur, i, body = [], [], bytearray(), 0, b[5:-3]
    null = False
    un = {ord("n"): 10, ord("r"): 13}
    while i < len(body):
        c = body[i]
        if c == 92:
            i += 1
            if body[i] == 78: null = True
            else: cur.append(un.get(body[i], body[i]))
        elif c in (44, 59):
            row.append(None if null else bytes(cur)); cur, null = bytearray(), False
            if c == 59: rows.append(row); row = []
        else: cur.append(c)
        i += 1
    row.append(None if null else bytes(cur)); rows.append(row)
    names, types = [], []
    for h in rows[0]:
        n, t = h.decode("utf-8", "replace").rsplit(":", 1)
        names.append(n); types.append(int(t))
    out = []
    for r in rows[1:]:
        out.append(tuple(None if v is None else int(v) if t == 0 else float(v) if t == 1 else v.decode("utf-8",
                "replace")
                         for v, t in zip(r, types)))
        if len(r) != len(types): return ("bad", r)
    return ("rows", names, types, out)


class Gen:
    """Random expressions with a type: 'i' whole, 'r' real, 't' text, 'b' true or false."""
    TEXTS = ["", "a", "A", "abc", "ABC", "aBc", "b", "caf\u00e9", "\u20ac5", "a,b;c", "it's", "x\\y", "1\n2", "%",
             "a_c", "a%c", " ab "]

    def __init__(self, rng, cols=()):
        self.r, self.cols, self.values = rng, cols, []

    def lit(self, t):
        r = self.r
        if r.random() < 0.08: v = None
        elif t == "i":
            v = r.choice([0, 1, 2, 3, 5, 7, 10, 100, -1, -2, -7]) if r.random() < 0.8 else r.randint(-9999, 9999)
        elif t == "r": v = r.choice([0.0, 0.5, 1.0, 1.5, 2.0, 2.25, -0.5, -3.75, 10.0, 1e3, 0.1])
        elif t == "b": v = r.choice([0, 1])
        else: v = r.choice(self.TEXTS)
        if r.random() < 0.25:
            self.values.append(v); return "?"
        if v is None: return "NULL"
        if isinstance(v, str): return "'" + v.replace("'", "''") + "'"
        return repr(v)

    def p(self, s):
        return "(" + s + ")" if self.r.random() < 0.45 else s

    def e(self, t, d):
        r = self.r
        cs = [c for c, ct in self.cols if ct == t]
        if d <= 0 or r.random() < 0.12:
            return r.choice(cs) if cs and r.random() < 0.7 else self.lit(t)
        d -= 1
        if t == "b":
            k = r.randrange(11)
            if k < 3:
                x = r.choice("irt")
                return "%s %s %s" % (self.p(self.e(x, d)), r.choice(["=", "<>", "!=", "<", "<=", ">", ">=", "==", "IS",
                        "IS NOT"]),
                                     self.p(self.e(x if x == "t" else r.choice("ir"), d)))
            if k < 5: return "%s %s %s" % (self.p(self.e("b", d)), r.choice(["AND", "OR"]), self.p(self.e("b", d)))
            if k == 5: return "NOT " + self.p(self.e("b", d))
            if k == 6: return "%s IS %sNULL" % (self.p(self.e(r.choice("irt"), d)), r.choice(["", "NOT "]))
            if k == 7:
                x = r.choice("irt")
                return "%s %sIN (%s)" % (self.p(self.e(x, d)), r.choice(["", "NOT "]),
                                         ", ".join(self.e(x, d - 1) for _ in range(r.randrange(0, 4))))
            if k == 8:
                x = r.choice("irt")
                return "%s %sBETWEEN (%s) AND (%s)" % (self.p(self.e(x, d)), r.choice(["", "NOT "]), self.e(x, d - 1),
                                                       self.e(x, d - 1))
            if k == 9: return "%s %sLIKE %s" % (self.p(self.e("t", d)), r.choice(["", "NOT "]), self.p(self.pat(d)))
            return self.p(self.e("b", d))
        if t in "ir":
            k = r.randrange(9)
            if k < 4:
                return "%s %s %s" % (self.p(self.e(t, d)), r.choice("+-*/"),
                                     self.p(self.e(t if r.random() < 0.7 else "i", d)))
            if k == 4 and t == "i": return "%s %% %s" % (self.p(self.e("i", d)), self.p(self.e("i", d)))
            if k == 5: return "-" + self.pn(self.e(t, d))
            if k == 6: return "%s(%s)" % (r.choice(["abs", "ABS"]), self.e(t, d))
            if k == 7 and t == "i": return "length(%s)" % self.e("t", d)
            if k == 7: return "round(%s, %d)" % (self.lit("r"), r.randrange(0, 3))
            return "coalesce(%s, %s)" % (self.e(t, d), self.e(t, d))
        k = r.randrange(6)
        if k < 2:                       # (a whole number's own signs in brackets: 'a' || 7 - 5 is a text less a number)
            x = r.choice("tti")
            return "%s || %s" % (self.p(self.e("t", d)), self.p(self.e("t", d)) if x == "t" else "(" + self.e("i",
                    d) + ")")
        if k == 2: return "%s(%s)" % (r.choice(["upper", "lower"]), self.e("t", d))
        if k == 3:
            return "substr(%s, %s%s)" % (self.e("t", d), r.randint(-4, 5), r.choice(["", ", %d" % r.randint(-3, 5)]))
        if k == 4: return "coalesce(%s, %s)" % (self.e("t", d), self.e("t", d))
        return self.p(self.e("t", d))

    def pn(self, s):
        return "(" + s + ")" if s[0] == "-" or self.r.random() < 0.5 else s

    def pat(self, d):
        if self.r.random() < 0.3: return self.e("t", d)
        return "'" + "".join(self.r.choice(["%", "_", "a", "B", "c", "\u00e9", ""]) for _ in range(4)) + "'"


def same(a, b):
    if a is None or b is None: return a is b
    if isinstance(a, str) or isinstance(b, str): return a == b and type(a) is type(b)
    return a == b or (isinstance(a, float) and math.isnan(a))


def big(v):
    return isinstance(v, (int, float)) and abs(v) >= 2 ** 52


def exprs(rng, n):
    con, lines, want = sqlite3.connect(":memory:"), [], []
    while len(lines) < n:
        g = Gen(rng); items = []
        for _ in range(rng.randrange(1, 4)): items.append(g.e(rng.choice("irtb"), rng.randrange(1, 5)))
        sql = "SELECT " + ", ".join(items)
        try: cur = con.execute(sql, g.values); rows = cur.fetchall()
        except (sqlite3.Error, OverflowError) as e: rows, cur = None, e
        if rows and any(big(v) for v in rows[0]): continue
        lines.append("SQL 0 " + wire(sql, g.values))
        want.append((sql, g.values, rows, cur.description if rows is not None else cur))
    return lines, want


class Db:
    """A random database and statements over it: each is (sql, values, how to compare)."""
    INTS = [0, 1, 2, 3, 4, 5, 7, 10, -1, -2, 100]
    REALS = [0.0, 0.5, 1.0, 1.5, 2.25, -0.75, 3.0, 10.0, 128.5]

    def __init__(self, rng, kinds):
        self.r, self.tabs, self.kinds, self.n, self.tx, self.then = rng, {}, kinds, 0, None, []
        self.ix, self.gone = {}, []                              # an index's table; the names of dropped tables
        self.place = []                                          # the tables' numbers (None: a dropped one's place)

    def val(self, t, null=0.15):
        r = self.r
        if r.random() < null: return None
        return r.choice(self.INTS) if t == "i" else r.choice(self.REALS) if t == "r" else r.choice(Gen.TEXTS)

    def put(self, v, vals):
        if self.r.random() < 0.3: vals.append(v); return "?"
        if v is None: return "NULL"
        return "'" + v.replace("'", "''") + "'" if isinstance(v, str) else repr(v)

    def default(self, t):
        if t == "t" and self.r.random() < 0.2: return "'%s'" % ("w" * self.r.randint(100, 255))
        return self.put(self.val(t, 0.1), []).replace("?", "7" if t != "t" else "'q'")

    def create(self):
        r, name = self.r, "t%d" % self.n
        self.n += 1
        if self.gone and r.random() < 0.4 and self.gone[-1] not in self.tabs: name = self.gone.pop()
        cols, defs, uq = [], [], []
        auto = r.random() < 0.6
        for i in range(r.randrange(1, 6)):
            t = "i" if auto and i == 0 else r.choice("iirtt")
            c, d = "abcdef"[i], {"i": r.choice(["INTEGER", "INT"]), "r": "REAL", "t": "TEXT"}[t]
            if auto and i == 0: d = "INTEGER PRIMARY KEY"
            else:
                if r.random() < 0.15: d += " NOT NULL"
                if r.random() < 0.2: d += " DEFAULT " + self.default(t)
                if r.random() < 0.12: d += " UNIQUE"
            cols.append((c, t)); defs.append(c + " " + d)
        if len(cols) > 2 and r.random() < 0.25:
            k = r.sample([c for c, _ in cols], 2)
            defs.append("%s (%s, %s)" % ("UNIQUE" if auto or r.random() < 0.5 else "PRIMARY KEY", k[0], k[1]))
        self.tabs[name] = [cols, auto, 0, sum("UNIQUE" in d or "PRIMARY KEY" in d for d in defs)]
        if None in self.place: self.place[self.place.index(None)] = name
        else: self.place.append(name)
        return "CREATE TABLE %s (%s) STRICT" % (name, ", ".join(defs)), [], "ok"

    def insert(self):
        r, vals = self.r, []
        name = r.choice(list(self.tabs)); cols, auto = self.tabs[name][:2]
        use = [c for c in cols if r.random() < 0.8] or cols[:1]
        if r.random() < 0.4: use = cols; names = ""
        else: r.shuffle(use); names = " (" + ", ".join(c for c, _ in use) + ")"
        rows = []
        for _ in range(r.choice([1, 1, 1, 2, 3, 8, 20])):
            row = []
            for c, t in use:
                if auto and c == "a": v = self.put(r.choice([None] * 6 + [r.randrange(-3, 400)]), vals)
                elif r.random() < 0.1: g = Gen(r); v = g.e(t, 2); vals += g.values
                else: v = self.put(self.val(t), vals)
                row.append(v)
            rows.append("(" + ", ".join(row) + ")")
        return "INSERT INTO %s%s VALUES %s" % (name, names, ", ".join(rows)), vals, "id" if auto else "ok"

    def sources(self):
        """FROM's text, and its columns as (name, type)."""
        r = self.r
        k, names = r.choice([1, 1, 1, 2, 2, 3]), list(self.tabs)
        out, text, vals = [], "", []
        rows = 1
        for i in range(k):
            t = r.choice(names)
            if i and rows * max(self.tabs[t][2], 1) > 4000: break            # (no giant products)
            rows *= max(self.tabs[t][2], 1); alias = "x%d" % i if k > 1 or r.random() < 0.2 else t
            cols = [("%s.%s" % (alias, c) if k > 1 or r.random() < 0.2 else c, ct) for c, ct in self.tabs[t][0]]
            if i:
                how = r.choice([", ", " JOIN ", " JOIN ", " LEFT JOIN ", " LEFT JOIN "])
                text += how
            text += t + ("" if alias == t else r.choice([" ", " AS "]) + alias)
            if i and how != ", ":
                pairs = [(a, b) for a, at in out for b, bt in cols if (at == "t") == (bt == "t")]
                on = "%s = %s" % r.choice(pairs)[::r.choice([1, -1])] if pairs else "1"
                if r.random() < 0.3: g = Gen(r, out + cols); on += " AND " + "(" + g.e("b", 2) + ")"; vals += g.values
                text += " ON " + on
            out += cols
        return text, out, vals

    def select(self):
        r = self.r
        src, cols, vals0 = self.sources()
        head, vals = [], []
        grouped, items = r.random() < 0.3, []
        def expr(t, d, among=cols):
            g = Gen(r, among); s = g.e(t, d); return s, g.values
        if grouped:
            keys = []
            for _ in range(r.choice([0, 1, 1, 2])):
                c, t = r.choice(cols); keys.append((c, t))
            items = [(c, [], t) for c, t in keys if r.random() < 0.9]
            for _ in range(r.randrange(1, 4)):
                f = r.choice(["COUNT(*)", "COUNT", "SUM", "AVG", "MIN", "MAX"])
                if f == "COUNT(*)": items.append((f, [], "i")); continue
                t = r.choice("ir") if f in ("SUM", "AVG") else r.choice("irt")
                e, v = expr(t, r.choice([0, 0, 1]))
                items.append(("%s(%s%s)" % (f, "DISTINCT " if r.random() < 0.2 else "", e), v,
                              "i" if f == "COUNT" else "r" if f == "AVG" else t))
        elif r.random() < 0.25: items = None
        else:
            for _ in range(r.randrange(1, 4)):
                t = r.choice("irtb"); e, v = expr(t, r.choice([0, 0, 0, 1, 2])); items.append((e, v, t))
        text = "SELECT " + ("DISTINCT " if r.random() < 0.15 else "")
        names = []
        if items is None: text += "*"; width = len(cols)
        else:
            width, parts = len(items), []
            for i, (e, v, t) in enumerate(items):
                nm = "n%d" % i if r.random() < 0.3 else None
                names.append(nm); parts.append(e + (r.choice([" AS ", " "]) + nm if nm else "")); vals += v
            text += ", ".join(parts)
        text += " FROM " + src; vals += vals0
        if r.random() < 0.5:
            if r.random() < 0.4:
                c, t = r.choice(cols); w = "%s = %s" % (c, self.put(self.val(t, 0.03), wv := []))
            else: w, wv = expr("b", r.choice([1, 2, 3]))
            if r.random() < 0.3: w2, v2 = expr("b", 2); w = "(%s) AND (%s)" % (w, w2); wv = wv + v2
            text += " WHERE " + w; vals += wv
        if grouped and keys:
            text += " GROUP BY " + ", ".join(c for c, _ in keys)
        if grouped and r.random() < 0.3:
            text += " HAVING " + r.choice(["COUNT(*) > 1", "COUNT(*) < 3 AND 1", "MAX(%s) IS NOT NULL" % cols[0][0],
                                           "COUNT(%s) >= 1" % cols[-1][0]])
        how = "bag"
        if r.random() < 0.6:
            pos = list(range(width)); r.shuffle(pos)
            full = r.random() < 0.6
            if not full: pos = pos[:r.randrange(1, width + 1)]
            pos = pos[:16]; full = len(pos) == width
            terms = []
            for p in pos:
                s = str(p + 1)
                if items is not None and names[p] and r.random() < 0.7: s = names[p]
                terms.append(s + r.choice(["", "", " ASC", " DESC", " DESC", " NULLS LAST", " DESC NULLS FIRST"]))
            text += " ORDER BY " + ", ".join(terms)
            how = ("list", list(zip(pos, terms))) if full else ("keys", pos)
            if full and r.random() < 0.5:
                text += " LIMIT %d" % r.choice([0, 1, 2, 5, 30]) + (" OFFSET %d" % r.choice([0, 1, 3, 10])
                    if r.random() < 0.5 else "")
        return text, vals, how

    def where(self, cols):
        r = self.r
        k = r.random()
        if k < 0.1: return "", []
        if k < 0.45:
            c, t = r.choice(cols); vals = []
            return " WHERE %s %s %s" % (c, r.choice(["=", "=", "=", "<", ">", "IS"]), self.put(self.val(t, 0.03),
                    vals)), vals
        g = Gen(r, cols); w = g.e("b", r.choice([1, 2, 3]))
        return " WHERE " + w, g.values

    def update(self):
        r, name = self.r, self.r.choice(list(self.tabs))
        cols, vals, sets = self.tabs[name][0], [], []
        for c, t in r.sample(cols, min(len(cols), r.choice([1, 1, 1, 2, 3]))):
            if r.random() < 0.4: sets.append("%s = %s" % (c, self.put(self.val(t, 0.1), vals)))
            else: g = Gen(r, cols); sets.append("%s = %s" % (c, g.e(t, r.choice([1, 1, 2])))); vals += g.values
        w, v = self.where(cols)
        self.look(name)
        return "UPDATE %s SET %s%s" % (name, ", ".join(sets), w), vals + v, "ok"

    def delete(self):
        name = self.r.choice(list(self.tabs))
        w, v = self.where(self.tabs[name][0])
        self.look(name)
        return "DELETE FROM %s%s" % (name, w), v, "ok"

    def alter(self):
        r, name = self.r, self.r.choice(list(self.tabs))
        cols = self.tabs[name][0]
        if len(cols) > 11: return self.select()
        c, t = "abcdefghijkl"[len(cols)], r.choice("irt")
        d = {"i": "INTEGER", "r": "REAL", "t": "TEXT"}[t]
        if r.random() < 0.3: d += " NOT NULL"
        if r.random() < 0.6: d += " DEFAULT " + self.default(t)
        if r.random() < 0.05: d += " UNIQUE"
        self.then.append(("SELECT * FROM " + name, [], "bag"))
        return "ALTER TABLE %s ADD %s%s %s" % (name, r.choice(["", "COLUMN "]), c, d), [], ("add", name, c, t)

    def index(self):
        r, name = self.r, self.r.choice(list(self.tabs))
        cols, _, _, keys = self.tabs[name]
        if keys + sum(t == name for t in self.ix.values()) > 7: return self.select()
        ix = "ix%d" % self.n; self.n += 1
        if self.ix and r.random() < 0.05: ix = r.choice(list(self.ix))
        k = r.sample([c for c, _ in cols], min(len(cols), r.choice([1, 1, 2, 3])))
        return "CREATE %sINDEX %s%s ON %s (%s)" % (r.choice(["", "", "UNIQUE "]), r.choice(["", "", "IF NOT EXISTS "]),
                                                   ix, name,
                                                   ", ".join(k)), [], ("index", ix, name)

    def drop(self):
        """DROP TABLE or DROP INDEX, now and then of none; the other tables are looked at after it."""
        r = self.r
        if self.tx is not None: return self.select()             # (CuttleDB takes neither inside a transaction)
        what, among = ("INDEX", self.ix) if r.random() < 0.5 else ("TABLE", self.tabs)
        name = r.choice(list(among)) if among and r.random() < 0.9 else "nothere"
        if what == "TABLE":
            self.then += [("SELECT * FROM " + n, [], "bag") for n in self.tabs if n != name] + [("SHOW TABLES", [],
                    "show")]
        return "DROP %s %s%s" % (what, r.choice(["", "IF EXISTS "]), name), [], ("drop", name)

    def done(self, how):
        """A statement that changed the tables went through."""
        if how[0] == "add": t = self.tabs[how[1]]; t[0] = t[0] + [(how[2], how[3])]
        elif how[0] == "index": self.ix.setdefault(how[1], how[2])
        elif how[1] in self.ix: del self.ix[how[1]]
        elif how[1] in self.tabs:
            del self.tabs[how[1]]; self.gone.append(how[1])
            self.place[self.place.index(how[1])] = None
            while self.place and self.place[-1] is None: self.place.pop()
            self.ix = {k: v for k, v in self.ix.items() if v != how[1]}

    def old(self):
        """An older command over the same table, and what SQLite says to it: ("old", its query, its kind)."""
        r, name = self.r, self.r.choice(list(self.tabs))
        cols, at = self.tabs[name][0], self.place.index(name)
        nums = [i for i, (_, t) in enumerate(cols) if t != "t"]
        if not nums or not self.tabs[name][2]: return self.select()
        i = r.choice(nums)
        c = cols[i][0]
        k = r.choice(["SUM", "MIN", "MAX", "FCOUNT", "GROUPBY", "GROUPBY", "GROUPBY", "GROUPBY"])
        if k == "FCOUNT":
            x = r.choice(self.INTS)
            return "FCOUNT 0 %d %d %d" % (at, i, x), [], ("old", "SELECT COUNT(*) FROM %s WHERE %s > %d" % (name, c, x),
                                                          "one")
        if k != "GROUPBY":
            f = "coalesce(SUM(%s), 0)" % c if k == "SUM" else "%s(%s)" % (k, c)
            return "%s 0 %d %d" % (k, at, i), [], ("old", "SELECT %s FROM %s" % (f, name), "one")
        g = r.randrange(len(cols)); op = r.randrange(5)
        key = "coalesce(%s, '')" % cols[g][0]                    # (a NULL text is an empty text to them)
        f = ["COUNT(*)", "coalesce(SUM(%s), 0)" % c, "MIN(%s)" % c, "MAX(%s)" % c, "AVG(%s)" % c][op]
        return "GROUPBY 0 %d %d %d %d" % (at, g, op, i), [], ("old", "SELECT %s, %s FROM %s GROUP BY 1" % (key, f,
                name), "group")

    def look(self, name):
        if self.r.random() < 0.6: self.then.append(("SELECT * FROM " + name, [], "bag"))

    def begin(self):
        """BEGIN, or the end of the transaction: the tables as they were come back with ROLLBACK."""
        if self.tx is None:
            self.tx = {k: list(v) for k, v in self.tabs.items()}, dict(self.ix), list(self.place)
            return self.r.choice(["BEGIN", "BEGIN TRANSACTION"]), [], "tx"
        how = self.r.choice(["COMMIT", "ROLLBACK"])
        if how == "ROLLBACK": self.tabs, self.ix, self.place = self.tx
        self.tx = None
        self.then += [("SELECT * FROM " + n, [], "bag") for n in self.tabs]
        return how + self.r.choice(["", " TRANSACTION"]), [], "tx"

    def next(self):
        if self.then: return self.then.pop(0)
        if self.tx is not None and self.r.random() < 0.15: return self.begin()
        if not self.tabs or (len(self.tabs) < 3 and self.r.random() < 0.15): return self.create()
        k = self.r.choice(self.kinds)
        return getattr(self, "begin" if k == "begin" and self.tx is None else "select" if k == "begin" else k)()


def near(a, b):
    if same(a, b): return True
    return isinstance(a, float) and isinstance(b, (int, float)) and abs(a - b) <= 1e-12 * max(abs(a), abs(b))


def key(row):
    return tuple((0, 0) if v is None else (1, round(v, 9)) if isinstance(v, (int, float)) else (2, v) for v in row)


def agree(how, r, rows, desc):
    if len(r[3]) != len(rows) or [d[0] for d in desc] != r[1]: return False
    eq = lambda x, y: len(x) == len(y) and all(near(p, q) for p, q in zip(x, y))
    if how[0] == "list": return all(eq(x, y) for x, y in zip(r[3], rows))
    if how != "bag" and not all(eq([x[p] for p in how[1]], [y[p] for p in how[1]]) for x, y in zip(r[3], rows)):
        return False
    return all(eq(x, y) for x, y in zip(sorted(r[3], key=key), sorted(rows, key=key)))


def older(b, rows, kind):
    """An older command's reply b against SQLite's rows; None: these keys cannot be told apart in its text."""
    num = lambda x: None if x == "" else float(x)
    close = lambda x, y: x is None and y is None or None not in (x, y) and abs(x - y) <= 1e-9 * max(abs(x), abs(y),
        1e-9)
    text = b.decode("utf-8", "replace").strip()
    if not text.startswith("+OK "): return text == "+OK" and rows == [(None,)]
    if kind == "one": return close(num(text[4:]), rows[0][0])
    keys = [x for x, _ in rows]
    if any(isinstance(x, str) and re.search(r'[^A-Za-z0-9%_ ]', x) for x in keys): return None
    got = [(a or b, v) for a, b, v in re.findall(r'(?:"([^"]*)"|([^":;\[]*)):([^;\]]*)', text[4:])]
    shown = lambda x: x if isinstance(x, str) else float(x)
    want = sorted(((str(shown(x)), y) for x, y in rows), key=lambda p: p[0])
    texts = any(isinstance(x, str) and x for x in keys)
    mine = sorted(((x if texts or not x else str(float(x) + 0.0), num(y)) for x, y in got), key=lambda p: p[0])
    return len(mine) == len(want) and all(x[0] == y[0] and close(x[1], y[1]) for x, y in zip(mine, want))


def ordered(how, rows):
    """Whether rows are in the order a whole ORDER BY asked for (NULLs least, unless it says where)."""
    def cmp(x, y):
        for p, term in how[1]:
            a, b = x[p], y[p]
            if a is None and b is None or a is not None and b is not None and near(a, b): continue
            if a is None or b is None:
                return -1 if (a is None) == ("FIRST" in term or "LAST" not in term and "DESC" not in term) else 1
            if isinstance(a, str): a, b = a.encode(), b.encode()
            return -1 if (a < b) != ("DESC" in term) else 1
        return 0
    return all(cmp(x, y) <= 0 for x, y in zip(rows, rows[1:]))


def tables(rng, dbs, each, kinds, cut=None, seen=None, whole=None):
    """Lines for the engine and what SQLite says to each: (sql, values, how, rows or ("ok", changed, id) or None, \
names).
    cut(at, in a transaction): lines to put in now, after which the database goes on from what it had stored (a
    transaction is gone); each is answered +OK. seen(con, db, lines so far) is called before each statement and at \
the end.
    whole: a folder; the database is saved there before and after each statement that is to be refused."""
    lines, want = [], []
    for _ in range(dbs):
        con = sqlite3.connect(":memory:", isolation_level=None, cached_statements=0)
        con.execute("PRAGMA case_sensitive_like=0")
        db = Db(rng, kinds)
        lines.append("OPEN"); want.append(None)
        for _ in range(each):
            if seen: seen(con, db, len(lines))
            more = cut(len(lines), db.tx is not None) if cut else []
            lines += more; want += [("", [], ("plain",), None, None)] * len(more)
            if more and db.tx is not None:
                con.execute("ROLLBACK"); db.tabs, db.ix, db.place = db.tx; db.tx, db.then = None, []; count(con, db)
            sql, vals, how = db.next()
            if how == "tx":
                con.execute(sql); count(con, db)           # (one word: the older command as well)
                old = " " not in sql and rng.random() < 0.5
                lines.append(sql if old else "SQL 0 " + sql)
                want.append(None if old else (sql, vals, how, ("ok", 0, 0), None))
                continue
            if how[0] == "old":
                lines.append(sql); want.append((sql, vals, how, con.execute(how[1]).fetchall(), None)); continue
            if how == "show":
                count(con, db); lines.append("SQL 0 " + sql)
                want.append((sql, vals, "bag", [(n, v[2]) for n, v in db.tabs.items()], [("name",), ("rows",)]))
                continue
            con.execute("SAVEPOINT s")
            try:
                cur = con.execute(sql, vals); rows = cur.fetchall(); desc = cur.description
                if not sql.startswith("SELECT"):
                    rows = ("ok", max(cur.rowcount, 0), cur.lastrowid if how == "id" else 0)
                    if sql.startswith("UPDATE") and any(big(v) for x in con.execute("SELECT * FROM " + sql.split()[1])
                                                        for v in x):
                        con.execute("ROLLBACK TO s"); con.execute("RELEASE s"); continue
                    if isinstance(how, tuple): db.done(how)
                    count(con, db)
                elif any(big(v) for x in rows for v in x): con.execute("RELEASE s"); continue
            except (sqlite3.Error, OverflowError) as e:
                rows, desc = None, e                   # (SQLite looks at UNIQUE row by row, CuttleDB once at the end)
                if sql.startswith("UPDATE") and "UNIQUE" in str(e): con.execute("RELEASE s"); continue
            con.execute("RELEASE s")
            f = "%s/w%d" % (whole, len(lines)) if whole and rows is None and not sql.startswith("SELECT") else None
            if f: lines.append("SAVE 0 %sa" % f); want.append(None)
            lines.append("SQL 0 " + wire(sql, vals)); want.append((sql, vals, how, rows, desc))
            if f: lines.append("SAVE 0 %sb" % f); want.append((sql, vals, ("whole", f), None, None))
        if seen: seen(con, db, len(lines))
        if db.tx is not None: lines.append("ROLLBACK"); want.append(None)
        lines.append("CLOSE 0"); want.append(None)
        con.close()
    return lines, want


def count(con, db):
    for t in db.tabs: db.tabs[t][2] = con.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]


def judge(got, want, show):
    bad = errs = n = theirs = 0
    for i, (g, w) in enumerate(zip(got, want)):
        if w is None: continue
        sql, vals, how, rows, desc = w
        n += 1
        if how[0] == "whole":
            a, b = (open(how[1] + x, "rb").read() for x in "ab")
            if a != b: bad += 1; print("-- a refused statement changed the database:", i, sql, vals)
            continue
        if how[0] == "plain":
            if not g.startswith(b"+OK"): bad += 1; print("--", i, got[i - 1:i + 1])
            continue
        if how[0] == "old":
            try: ok = older(g, rows, how[2])
            except ValueError: ok = False                        # (texts where numbers belong)
            if ok is False:
                bad += 1
                if bad <= show: print("--", i, sql, how[1], "\n   want", str(rows)[:400], "\n   got ", g[:400])
            continue
        r = reply(g)
        if rows is None: ok = r[0] == "err" and b"trap" not in g; errs += 1
        elif isinstance(rows, tuple): ok = r == rows
        else: ok = r[0] == "rows" and agree(how, r, rows, desc)
        if not ok and how[0] == "list" and r[0] == "rows" and rows and not ordered(how, rows) and ordered(how, r[3]):
            theirs += 1                                          # (seen in SQLite 3.45.3: a LEFT JOIN it leaves out)
            print("** SQLite's own rows are not in the order asked for, CuttleDB's are:", i, sql, vals)
        elif not ok:
            bad += 1
            if bad <= show:
                print("--", i, sql, vals, how, "\n   want", desc if rows is None else str(rows)[:600], "\n   got ",
                      str(r)[:600])
    return n, bad, errs, theirs


def run(engine, lines, threads=None):
    fd, path = tempfile.mkstemp(suffix=".txt", dir=BUILD); os.close(fd)
    with open(path, "wb") as f:
        f.write(b"".join((x if isinstance(x, bytes) else x.encode("utf-8")) + b"\n" for x in lines))
    exe = os.path.join(BUILD, "cdb-replay" + (".exe" if os.name == "nt" else ""))
    env = dict(os.environ, CDB_THREADS=str(threads)) if threads else None
    p = subprocess.run([exe, "--stream", engine, path], capture_output=True, env=env)
    os.unlink(path)
    out, part, i, b = [], [], 0, p.stdout
    while i < len(b):
        n = struct.unpack_from("<I", b, i)[0]; i += 4
        if n == 0xFFFFFFFF: out.append(b"".join(part)); part = []     # (--stream: the pieces of a reply, then this)
        else: part.append(b[i:i + n]); i += n
    if p.returncode or len(out) != len(lines):
        print("replay ended with", p.returncode, len(out), "of", len(lines), p.stderr[-300:].decode("utf-8", "replace"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20000); ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--engine", default=os.path.join(BUILD, "engine.tbin"))
    ap.add_argument("--show", type=int, default=12)
    ap.add_argument("--dbs", type=int, default=0,
                    help="0: expressions alone; else so many databases, --n statements each")
    ap.add_argument("--kinds",
                    default="insert,insert,insert,update,delete,begin,alter,index,index,drop,old,old,select,select,"
                            "select,select,select,select")
    ap.add_argument("--keep", help="the lines written here")
    ap.add_argument("--snap", action="store_true", help="now and then a database is saved, closed and loaded again")
    ap.add_argument("--whole", action="store_true",
                    help="a refused statement leaves the database byte for byte as it was")
    a = ap.parse_args()
    if a.dbs:
        snap = tempfile.mkdtemp(prefix="sql1", dir=BUILD).replace("\\", "/") if a.snap or a.whole else None
        rng = random.Random(a.seed)
        def cut(at, tx):                                         # saved, closed and loaded again: it goes on from there
            f = "%s/s%d.snap" % (snap, at)
            return [] if tx or rng.random() >= 0.04 else ["SAVE 0 " + f, "CLOSE 0", "LOAD " + f]
        lines, want = tables(rng, a.dbs, a.n, a.kinds.split(","), cut if a.snap else None, None,
                             snap if a.whole else None)
        if a.keep: open(a.keep, "wb").write(("\n".join(lines) + "\n").encode("utf-8"))
        got = run(a.engine, lines)
        n, bad, errs, theirs = judge(got, want, a.show)
        if snap: shutil.rmtree(snap)
        fail = bool(bad or len(got) != len(lines))
        print("sql1: sqlite %s, %d databases, %d statements (%d of them errors in SQLite), %d differ, %d SQLite's "
              "fault -> %s"
              % (sqlite3.sqlite_version, a.dbs, n, errs, bad, theirs, "FAIL" if fail else "PASS"))
        sys.exit(int(fail))
    lines, want = exprs(random.Random(a.seed), a.n)
    got, bad, errs = run(a.engine, lines), 0, 0
    for g, (sql, vals, rows, desc), line in zip(got, want, lines):
        r = reply(g)
        if rows is None: ok = r[0] == "err"; errs += 1
        elif r[0] != "rows": ok = False
        else:
            ok = len(r[3]) == len(rows) and all(len(x) == len(y) and all(same(p, q) for p, q in zip(x, y)) for x,
                                                y in zip(r[3], rows))
            ok = ok and r[1] == [d[0] for d in desc]
        if not ok:
            bad += 1
            if bad <= a.show: print("--", sql, vals, "\n   want", rows if rows is not None else desc, "\n   got ", r)
    fail = bool(bad or len(got) != len(lines))
    print("sql1: sqlite %s, %d statements (%d of them errors in SQLite), %d differ -> %s"
          % (sqlite3.sqlite_version, len(got), errs, bad, "FAIL" if fail else "PASS"))
    sys.exit(int(fail))


if __name__ == "__main__":
    main()
