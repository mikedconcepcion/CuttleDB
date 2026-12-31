"""Random streams of numbers against a model in Python (float, %g by Python's own printer, math.fsum),
which shares no code with the engine and does not ask 0.9.0.

usage: python -I check/num1.py [--engine X.tbin] [--host cdb-replay.exe] [--seeds A-B] [--lines N] [--big] [--jobs J]
The model holds each table as a list of rows. Every reply is compared whole. A sum or an average may differ from
fsum's in the last of its 15 digits only when it is the end of a cancellation: |difference| <= 1e-28 * n * the sum of
the magnitudes, beside half a unit of the 15th digit. --big: tables of 60,000 to 150,000 rows, for the workers."""
import concurrent.futures as cf
import math
import multiprocessing
import os
import random
import re
import struct
import subprocess
import sys

B = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "build").replace("\\", "/")
NUM = re.compile(r" *(?:[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)? *\Z")
ODD = ["-", "+", ".", "-.", "e5", "1e", "1e+", "abc", "12abc", "nan", "inf", "-inf", "infinity", "0x10", "1 2", "--5",
       "1.2.3", "1e999", "-1e999", "1_000", "5-3", "\t9", "1e5.5", "1,000"[:1] + "'000"]


def read(text):
    """a field's number, or None when it is none"""
    if not NUM.match(text):
        return None
    v = float(text) if text.strip(" ") else 0.0
    return None if math.isinf(v) else v + 0.0


def fits(v, typ):
    return v is not None and (typ != 0 or (v == math.floor(v) and abs(v) < 2 ** 53))


def cell(v):
    if abs(v) < 2 ** 63 and v == int(v):
        return str(int(v))
    for p in (15, 16, 17):
        t = "%.*g" % (p, v)
        if float(t) == v:
            return t
    return t


def total(v):
    return str(int(v)) if abs(v) < 2 ** 63 and v == int(v) else "%.15g" % v


class Table:
    def __init__(self, types):
        self.types, self.rows, self.next = types, [], 0

    def copy(self):
        t = Table(list(self.types))
        t.rows, t.next = [list(r) for r in self.rows], self.next
        return t


class Stream:
    """lines and what each must answer: bytes, or (text, slack) for a sum, or None for any +OK"""

    def __init__(self, seed, lines, big):
        self.r = random.Random(seed)
        self.big, self.out, self.tabs, self.saved, self.hid, self.nh = big, [], [], None, 0, 1
        self.seed, self.tx = seed, 0
        self.say("OPEN", "0")
        for _ in range(1 if big else 3):
            self.create()
        if big:
            t = self.tabs[0]
            while len(t.rows) < self.r.choice([60000, 90000, 150000]):
                self.inserts(0, 400, 0)
        end = len(self.out) + 250 if big else lines
        while len(self.out) < end:
            self.step()
        if self.saved is not None:
            self.end()

    def say(self, line, reply):
        if reply is not None and not isinstance(reply, tuple):
            reply = b"+OK " + reply.encode() + b"\r\n"
        self.out.append((line, reply))

    def bad(self, line, col=None):
        self.out.append((line, b"-ERR bad\r\n" if col is None else b"-ERR bad number: column %d\r\n" % col))

    def create(self):
        r = self.r
        n = r.choice([1, 2, 3, 3, 4, 5, 16, 17]) if not self.big else 3
        ts = [r.choice([0, 1, 1]) for _ in range(n)]
        if not self.big and r.random() < 0.35:
            ts[r.randrange(n)] = 2
        if not self.big and r.random() < 0.1:
            ts[r.randrange(n)] = r.choice([5, 7, 255])            # no type of its own: a number column, as in 0.9.0
        if all(t == 2 for t in ts):
            ts.append(1)
        self.say(f"CREATE {self.hid} t{len(self.tabs)} " + ",".join(f"c{i}:{t}" for i, t in enumerate(ts)),
                 str(len(self.tabs)))
        self.tabs.append(Table(ts))

    def number(self, typ, odd=0.02):
        """a field's text for a column of this type, mostly good"""
        r = self.r
        if r.random() < odd:
            return r.choice(ODD)
        k = r.random()
        if typ == 0 and r.random() > odd:
            if k < 0.75:
                s = str(r.choice([r.randrange(-9, 30), r.randrange(-1000, 1000), r.randrange(-2 ** 31, 2 ** 31)]))
            elif k < 0.85:
                s = str(r.choice([-1, 1]) * r.choice([2 ** 31, 2 ** 32 + 5, 2 ** 53 - 1, r.randrange(2 ** 53)]))
            else:
                s = r.choice(["7.0", "1e3", "-2.", "+5", " 5", "5 ", "007", "", "-0", "2.5e1", "0.0", "  "])
        elif k < 0.55:
            d = r.randrange(1, 5)
            s = f"{r.choice([-1, 1, 1]) * r.randrange(10 ** r.randrange(1, 9)) / 10 ** d:.{d}f}"
        elif k < 0.7:
            s = str(r.randrange(-50, 50))
        elif k < 0.8:
            s = repr(r.uniform(-1000, 1000))
        elif k < 0.86:
            s = repr(r.choice([-1, 1]) * 10 ** r.uniform(-12, 15))
        elif k < 0.9:
            s = "0." + "".join(r.choice("0123456789") for _ in range(r.randrange(1, 30)))
        else:
            s = r.choice([".5", "5.", "-.25", "+1.5", " 2.75 ", "1E2", "1e-7", "-0.0", "", "0.1", "0.2", "0.3",
                          "123456789012345", "1234567890123456", "12345678901234567890", "9007199254740993",
                          "0.000001", "99999999999999.9", "999999999.999999"])
        if typ == 0 and not fits(read(s), 0) and r.random() > odd:
            return str(r.randrange(100))
        return s

    def text(self):
        return "".join(self.r.choice("abcxyz 019.-") for _ in range(self.r.randrange(0, 14)))

    def fields(self, t, odd=0.02):
        """a row's fields as text (fewer or more than the columns now and then), its cells, and the first bad column"""
        r = self.r
        fs = [self.text() if ty == 2 else self.number(ty, odd) for ty in t.types]
        if self.big:
            fs[0] = str(r.randrange(40))                          # few groups, so that GROUPBY is met
        if r.random() < 0.04:
            fs = fs[:r.randrange(1, len(fs) + 1)]
        full = fs + [""] * (len(t.types) - len(fs))
        row, bad = [], None
        for c, (f, ty) in enumerate(zip(full, t.types)):
            v = f if ty == 2 else read(f)
            if ty != 2 and not fits(v, ty) and bad is None:
                bad = c
            row.append(v)
        if len(fs) == len(t.types) and r.random() < 0.02:
            fs.append("junk")
        return ",".join(fs), row, bad

    def insert(self, i):
        t = self.tabs[i]
        text, row, bad = self.fields(t)
        line = f"INSERT {self.hid} {i} {text}"
        if bad is not None:
            return self.bad(line, bad)
        self.say(line, str(t.next))
        t.rows.append(row)
        t.next += 1

    def inserts(self, i, n, odd=0.004):
        t = self.tabs[i]
        if len(t.types) > 16 or 2 in t.types:
            return
        if max(t.types) > 1:
            return self.out.append((f"INSERTS {self.hid} {i} " + ";".join([",".join("1" * len(t.types))] * 2),
                                    b"-ERR INSERTS takes a table of numbers with no index\r\n"))
        rs = [self.fields(t, odd) for _ in range(n)]
        line = f"INSERTS {self.hid} {i} " + ";".join(x[0] for x in rs)
        if len(line) > 65000:
            return
        bad = next((x[2] for x in rs if x[2] is not None), None)
        if bad is not None:
            return self.bad(line, bad)
        self.say(line, f"{t.next} {n}")
        t.rows += [x[1] for x in rs]
        t.next += n

    def ncol(self, t):
        return self.r.choice([c for c, ty in enumerate(t.types) if ty != 2])

    def limit(self, t, c):
        """a limit's text and value: often a cell's own text, so that == and the edges are met"""
        if t.rows and self.r.random() < 0.6:
            s = cell(self.r.choice(t.rows)[c])
        else:
            s = self.number(1, 0.05).strip(" ").split(" ")[0]
        return s, (read(s) if s else None)

    @staticmethod
    def test(op, x, y):
        return x > y if op == 0 else x < y if op == 1 else x == y

    def show(self, row):
        return ",".join(x if isinstance(x, str) else cell(x) for x in row)

    def sum_of(self, xs, n=None):
        """fsum's text, and what an engine's compensated sum may be off by"""
        s, m = math.fsum(xs), math.fsum(map(abs, xs))
        k = n or 1
        return total(s / k), 1e-28 * len(xs) * m / k + 6e-16 * abs(s / k) if m else 0.0

    def group(self, i):
        t, r = self.tabs[i], self.r
        keys = [r.randrange(len(t.types)) for _ in range(r.choice([1, 1, 1, 2]))]
        op, a = r.randrange(5), self.ncol(t)
        line = f"GROUPBY {self.hid} {i} {keys[0]} {op} {a}" + (f" BY {keys[1]}" if len(keys) > 1 else "")
        gs = {}
        for row in t.rows:
            gs.setdefault(tuple(row[k] for k in keys), []).append(row[a])
        if len(gs) > 2500:
            return
        out = []
        for k, xs in gs.items():
            v, slack = 0.0, 0.0
            if op == 0:
                v, text = float(len(xs)), str(len(xs))
            elif op in (1, 4):
                text, slack = self.sum_of(xs, len(xs) if op == 4 else None)
                v = math.fsum(xs) / (len(xs) if op == 4 else 1)
            else:
                v = min(xs) if op == 2 else max(xs)
                text = cell(v)
            out.append(("|".join('"%s"' % x if isinstance(x, str) else cell(x) for x in k), v, text, slack, k))
        safe = all(o[3] == 0 or op == 0 for o in out)
        if r.random() < 0.3:
            h, (s, th) = r.randrange(3), self.limit(t, a)
            if th is not None and all(abs(o[1] - th) > 2 * o[3] or o[3] == 0 for o in out):
                line += f" HAVING {h} {s}"
                out = [o for o in out if self.test(h, o[1], th)]
        if r.random() < 0.5:
            f, d = r.randrange(2), r.randrange(2)
            one = len(keys) == 1 and not any(isinstance(o[4][0], str) for o in out)
            vals = sorted(o[1] for o in out)
            apart = safe or all(y - x > 1e-9 * abs(y) or x == y for x, y in zip(vals, vals[1:]))
            if (f == 0 and one) or (f == 1 and apart):
                line += f" ORDER {f} {d}"
                out.sort(key=(lambda o: o[4][0]) if f == 0 else (lambda o: o[1]))
                if d:
                    out.reverse()
                if r.random() < 0.5:
                    n = r.randrange(1, 12)
                    line += f" LIMIT {n}"
                    out = out[:n]
        if sum(len(o[0]) + len(o[2]) + 2 for o in out) > 60000 or any("]" in o[0] for o in out):
            return
        self.out.append((line, ("group", [(o[0], o[2], o[3]) for o in out])))

    def end(self):
        if self.r.random() < 0.5:
            self.tabs = self.saved
            self.say("ROLLBACK", None)
        else:
            self.say("COMMIT", None)
        self.saved = None

    def step(self):
        r = self.r
        i = r.randrange(len(self.tabs))
        t, h = self.tabs[i], self.hid
        if self.saved is None and r.random() < 0.02 and not self.big:
            self.out.append(("BEGIN", b"+OK\r\n"))
            self.saved, self.tx = [x.copy() for x in self.tabs], 0
        elif self.saved is not None:
            self.tx += 1
            if self.tx > 25:
                return self.end()
        k = r.random()
        if k < (0.4 if len(t.rows) < 150 else 0.15) and not self.big:
            return self.insert(i)
        if k < 0.45 and not self.big:
            return self.inserts(i, r.randrange(1, 30))
        c = self.ncol(t)
        if k < 0.52 and t.rows and not self.big:
            n = r.randrange(len(t.rows))
            return self.say(f"GET {h} {i} {n}", self.show(t.rows[n]))
        if k < 0.6:
            if r.random() < 0.6 or not t.rows:
                s, slack = self.sum_of([x[c] for x in t.rows]) if t.rows else ("0", 0.0)
                return self.say(f"SUM {h} {i} {c}", (s, slack))
            f = r.choice([min, max])
            return self.say(f"{f.__name__.upper()} {h} {i} {c}", cell(f(x[c] for x in t.rows)))
        if k < 0.66:
            s, v = self.limit(t, c)
            line = f"FCOUNT {h} {i} {c} {s}"
            return self.bad(line) if v is None else self.say(line, str(sum(x[c] > v for x in t.rows)))
        if k < 0.72:
            s, v = self.limit(t, c)
            line = f"SELGT {h} {i} {c} {s}"
            if v is None:
                return self.bad(line)
            got = ";".join(self.show(x) for x in t.rows if x[c] > v)
            return self.say(line, f"[{got}]") if len(got) < 60000 else None
        if k < 0.8 and t.rows:                                                    # UPDR, or UPDATE
            val = self.number(t.types[c], 0.05).strip(" ").split(" ")[0]
            v = read(val) if val else None
            if r.random() < 0.6:
                n = r.randrange(len(t.rows))
                line = f"UPDR {h} {i} {n} {c} {val}"
                if not fits(v, t.types[c]):
                    return self.bad(line, c)
                t.rows[n][c] = v
                return self.say(line, "1")
            p, op = self.ncol(t), r.randrange(3)
            s, th = self.limit(t, p)
            line = f"UPDATE {h} {i} {c} {val} {p} {op} {s}"
            if v is None:
                return self.bad(line, c)
            if th is None:
                return self.bad(line)
            if not fits(v, t.types[c]):
                return self.bad(line, c)
            hit = [x for x in t.rows if self.test(op, x[p], th)]
            if self.saved is not None and len(hit) > 60:
                return None
            for x in hit:
                x[c] = v
            return self.say(line, str(len(hit)))
        if k < 0.86 and t.rows:                                                   # DELW, DELETE
            if r.random() < 0.6 and not self.big:
                n = r.randrange(len(t.rows))
                self.take(t, n)
                return self.say(f"DELETE {h} {i} {n}", "1")
            op = r.choice([0, 1, 2, 2])
            s, th = self.limit(t, c)
            line = f"DELW {h} {i} {c} {op} {s}"
            if th is None:
                return self.bad(line)
            hit = [n for n, x in enumerate(t.rows) if self.test(op, x[c], th)]
            if len(hit) > (60 if not self.big else len(t.rows) // 20):
                return None
            for n in reversed(hit):
                self.take(t, n)
            return self.say(line, str(len(hit)))
        if k < 0.97:
            return self.group(i)
        if self.saved is None and not self.big and r.random() < 0.3 and len(t.types) < 17:
            self.say(f"ALTER {h} {i} ADD n:1", str(len(t.types)))
            t.types.append(1)
            for x in t.rows:
                x.append(0.0)
            return None
        if self.saved is None and self.nh < 6:
            p = f"{B}/num1/n2_{self.seed}_{self.nh}{'b' if self.big else ''}.cdb"
            self.say(f"SAVE {h} {p}", None)
            self.say(f"LOAD {p}", str(self.nh))
            self.hid, self.nh = self.nh, self.nh + 1
        return None

    @staticmethod
    def take(t, n):
        last = t.rows.pop()
        if n < len(t.rows):
            t.rows[n] = last
        t.next = len(t.rows)


def replies(cmd, env):
    raw = subprocess.run(cmd, capture_output=True, check=True, env=env).stdout
    out, at = [], 0
    while at < len(raw):
        n = struct.unpack_from("<I", raw, at)[0]
        out.append(raw[at + 4:at + 4 + n])
        at += 4 + n
    return out


def near(text, want, slack):
    try:
        return text == want or (slack > 0 and abs(float(text) - float(want)) <= slack)
    except ValueError:
        return False


def same(got, want):
    if want is None:
        return got.startswith(b"+OK")
    if isinstance(want, bytes):
        return got == want
    if want[0] != "group":
        return got.startswith(b"+OK ") and near(got[4:-2].decode(), *want)
    if not (got.startswith(b"+OK [") and got.endswith(b"]\r\n")):
        return False
    body, at = got[5:-3].decode(), 0
    for n, (k, v, slack) in enumerate(want[1]):
        at += n > 0
        if not body.startswith(k + ":", at):
            return False
        end = body.find(";", at + len(k) + 1)
        end = len(body) if end < 0 else end
        if not near(body[at + len(k) + 1:end], v, slack):
            return False
        at = end
    return at == len(body)


def one(a):
    seed, lines, big, host, engine, threads = a
    s = Stream(seed, lines, big)
    path = f"{B}/num1/n2_{seed}{'b' if big else ''}_{os.getpid()}.txt"
    with open(path, "w", newline="\n") as f:
        f.write("\n".join(x for x, _ in s.out) + "\n")
    got = replies([host, engine, path], {**os.environ, "CDB_THREADS": str(threads)})
    bad = [(n, x, g, w) for n, ((x, w), g) in enumerate(zip(s.out, got)) if not same(g, w)]
    kinds = {}
    for x, _ in s.out:
        kinds[x.split(" ")[0]] = kinds.get(x.split(" ")[0], 0) + 1
    os.remove(path)
    return seed, len(s.out), len(got), bad, kinds


def main():
    a, o = sys.argv[1:], {"--engine": B + "/engine.tbin", "--host": B + "/cdb-replay.exe", "--seeds": "1-40",
                          "--lines": "3000", "--jobs": "10", "--threads": "1", "--show": "3"}
    big = "--big" in a
    a = [x for x in a if x != "--big"]
    o.update(zip(a[::2], a[1::2]))
    os.makedirs(B + "/num1", exist_ok=True)
    lo, hi = map(int, o["--seeds"].split("-"))
    jobs = [(s, int(o["--lines"]), big, o["--host"], o["--engine"], int(o["--threads"])) for s in range(lo, hi + 1)]
    lines = wrong = short = 0
    kinds = {}
    with cf.ProcessPoolExecutor(int(o["--jobs"]), multiprocessing.get_context("spawn")) as ex:
        for seed, n, m, bad, ks in ex.map(one, jobs):
            lines, wrong, short = lines + n, wrong + len(bad), short + (n != m)
            for k, v in ks.items():
                kinds[k] = kinds.get(k, 0) + v
            for n_, x, g, w in bad[:int(o["--show"])]:
                print(f"seed {seed} line {n_ + 1}: {x[:150]}\n  got  {g[:300]!r}\n  want {str(w)[:300]}")
    print(" ".join(f"{k} {v}" for k, v in sorted(kinds.items())))
    ok = wrong == 0 and short == 0
    print(f"{'PASS' if ok else 'FAIL'}: {len(jobs)} streams, {lines} lines, {wrong} replies wrong, {short} streams cut")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
