"""The readers of numbers, on cells that hold fractions: FINDC with and without a composite index
(kept through UPDR, UPDATE, DELETE, ROLLBACK and LOAD), JOIN with each operator and the filters of KNN and BSEARCH,
against a small model in Python.

usage: python -I check/num1_find.py [--engine X.tbin] [--host cdb-replay.exe] [--seeds A-B] [--jobs J] [--show K]
A reply is compared as the set of rows (or pairs) it names: their order is other checks' work."""
import concurrent.futures as cf
import multiprocessing
import operator
import os
import random
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from num1 import B, cell, replies  # noqa: E402

VALS = ["0", "1", "2", "2.5", "2.25", "2.75", "0.1", "0.3", "-0.5", "1e-7", "3000000000", "-1294967296", "4294967298.5",
        "1e15", "12345.678901234567", "0.30000000000000004", "123456789.125", "-2.5", "7", "1e300"]
CMP = {">": operator.gt, "<": operator.lt, "=": operator.eq, ">=": operator.ge, "<=": operator.le, "!=": operator.ne}
JOIN = {0: operator.gt, 1: operator.lt, 2: operator.eq}


def again(r, text):
    """The same number, written another way."""
    v = float(text)
    return r.choice([text, text, repr(v), cell(v), "%.17e" % v, "+" + text if v > 0 else text])


def build(seed):
    r = random.Random(seed)
    out, rows, right = [("OPEN", None), ("CREATE 0 t f:1,n:0,s:2", None), ("CREATE 0 r k:1", None),
                        ("CREATE 0 v e:3:2,p:1,n:0", None)], [], []
    snap, made = f"{B}/num1/find_{seed}_{os.getpid()}", set()

    def value():
        return r.choice(VALS)

    def row():
        n = r.choice([v for v in VALS if float(v).is_integer() and abs(float(v)) < 2 ** 53])
        return [value(), n, r.choice("abc")]

    def key(x):
        return [float(x[0]), float(x[1]), x[2]]

    for _ in range(r.randrange(5, 60)):
        x = row()
        rows.append(key(x))
        out.append(("INSERT 0 0 " + ",".join(x), None))
    vec = [float(value()) for _ in range(r.randrange(3, 50))]
    out += [(f"INSERT 0 2 {r.random():.3f}|{r.random():.3f},{v!r},0", None) for v in vec]
    if r.random() < 0.3:
        vec[0] = 2.75
        out.append(("UPDR 0 2 0 1 2.75", None))
    for _ in range(r.randrange(2, 30)):
        v = value()
        right.append(float(v))
        out.append(("INSERT 0 1 " + v, None))
    for _ in range(120):
        w = r.random()
        if w < 0.35:
            cols = r.sample([0, 1, 2], r.choice([2, 2, 3]))
            like = key(row()) if r.random() < 0.3 or not rows else r.choice(rows)
            txt = [like[c] if c == 2 else again(r, repr(like[c])) for c in cols]
            hit = {i for i, x in enumerate(rows) if all(x[c] == like[c] for c in cols)}
            out.append((f"FINDC 0 0 {len(cols)} {' '.join(map(str, cols))} " + "\x1f".join(txt), hit))
        elif w < 0.42:
            x = f"INDEX 0 0 {' '.join(map(str, r.sample([0, 1, 2], r.choice([2, 2, 3]))))}"
            if x in made or len(made) < 8:         # a table has at most eight
                made.add(x)
                out.append((x, None))
        elif w < 0.55 and rows:
            i, v = r.randrange(len(rows)), value()
            rows[i][0] = float(v)
            out.append((f"UPDR 0 0 {i} 0 {v}", None))
        elif w < 0.6:
            v, t, op = value(), value(), r.randrange(3)
            for x in rows:
                if JOIN[op](x[0], float(t)):
                    x[0] = float(v)
            out.append((f"UPDATE 0 0 0 {v} 0 {op} {t}", None))
        elif w < 0.65 and len(rows) > 3:
            i = r.randrange(len(rows))
            rows[i] = rows[-1]
            rows.pop()
            out.append((f"DELETE 0 0 {i}", None))
        elif w < 0.72:
            x = row()
            rows.append(key(x))
            out.append(("INSERT 0 0 " + ",".join(x), None))
        elif w < 0.75:
            out += [("BEGIN", None), ("INSERT 0 0 2.75,1,a", None), (f"UPDR 0 0 0 0 {value()}", None), ("ROLLBACK", None)]
        elif w < 0.78:
            out += [(f"SAVE 0 {snap}", None), (f"LOAD {snap}", None)]
            break                          # (the loaded handle is another one: the stream ends in its own way below)
        elif w < 0.88:
            op = r.choice([0, 1, 2, 2])
            pairs = {(i, j) for i, x in enumerate(rows) for j, y in enumerate(right) if JOIN[op](x[0], y)}
            out.append(("JOIN 0 0 0 0 1 0" + (f" OP {op}" if op != 2 else ""), pairs))
        else:
            o, t = r.choice(sorted(CMP)), value()
            hit = {i for i, v in enumerate(vec) if CMP[o](v, float(t))}
            t = again(r, t).lstrip("+")
            out.append((r.choice([f"KNN 0 2 0 64 1|0.5 WHERE 1{o}{t}", f"BSEARCH 0 2 64 1{o}{t}"]), hit))
    if out[-1][0].startswith("LOAD"):
        for x in rows[:20]:
            hit = {i for i, y in enumerate(rows) if y[0] == x[0] and y[2] == x[2]}
            out.append((f"FINDC 1 0 2 0 2 {again(r, repr(x[0]))}\x1f{x[2]}", hit))
    return out, snap


def named(reply, want):
    m = re.fullmatch(rb"\+OK \[(.*)\]\r\n", reply)
    if not m:
        return None
    parts = m.group(1).decode().split(";") if m.group(1) else []
    if want and isinstance(next(iter(want)), tuple) or any("," in p for p in parts):
        got = [tuple(map(int, p.split(","))) for p in parts]
    else:
        got = [int(p.split(":")[0]) for p in parts]
    return set(got) if len(set(got)) == len(got) else None


def one(a):
    seed, host, engine = a
    out, snap = build(seed)
    path = f"{B}/num1/find_{seed}_{os.getpid()}.txt"
    with open(path, "w", newline="\n") as f:
        f.write("\n".join(x for x, _ in out) + "\n")
    got = replies([host, engine, path], dict(os.environ))
    bad = [(n, x, g, w) for n, ((x, w), g) in enumerate(zip(out, got))
           if (not g.startswith(b"+OK") if w is None else named(g, w) != w)]
    for p in (path, snap):
        if os.path.exists(p):
            os.remove(p)
    return seed, len(out), len(got), bad, sum(1 for _, w in out if w), sum(1 for _, w in out if w is not None)


def main():
    a = sys.argv[1:]
    o = {"--engine": B + "/engine.tbin", "--host": B + "/cdb-replay.exe", "--seeds": "1-400", "--jobs": "10", "--show": "3"}
    o.update(zip(a[::2], a[1::2]))
    lo, hi = map(int, o["--seeds"].split("-"))
    lines = wrong = short = hits = asked = 0
    with cf.ProcessPoolExecutor(int(o["--jobs"]), multiprocessing.get_context("spawn")) as ex:
        for seed, n, m, bad, h, q in ex.map(one, [(s, o["--host"], o["--engine"]) for s in range(lo, hi + 1)]):
            lines, wrong, short, hits, asked = lines + n, wrong + len(bad), short + (n != m), hits + h, asked + q
            for n_, x, g, w in bad[:int(o["--show"])]:
                print(f"seed {seed} line {n_ + 1}: {x[:150]!r}\n  got  {g[:300]!r}\n  want {str(w)[:300]}")
    ok = wrong == 0 and short == 0 and hits > 0
    print(f"{'PASS' if ok else 'FAIL'}: {hi - lo + 1} streams, {lines} lines, {asked} questions ({hits} with an answer that is"
          f" not empty), {wrong} replies wrong, {short} streams cut")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
