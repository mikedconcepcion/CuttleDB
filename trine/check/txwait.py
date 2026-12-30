"""Transactions of several connections on one database. A database that a transaction has changed is that
connection's until the transaction ends; another's write waits, and is refused after CDB_BUSY_MS.

Many connections at once, each with a list of its own of what it committed: transactions kept, taken back, or cut
off by closing the connection, beside single writes. Then every committed row and nothing else is there, and the
same after a restart from the log. Then the refusal, its time, the wake, and what does not wait.

usage: python -I check/txwait.py [--exe SERVER] [--port N] [--rounds N] [--seed N]"""
import argparse
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__)).replace("\\", "/")
EXE = HERE + "/../build/cuttledb-server" + (".exe" if os.name == "nt" else "")
OLD = b"-ERR busy: another connection's transaction is open on this database\r\n"
SQL = b"-ERR sql: another connection's transaction is open on this database: try again after it\r\n"
bad = 0


def say(ok, what, more=""):
    global bad
    bad += not ok
    print("  %s %s%s" % ("ok  " if ok else "FAIL", what, "" if ok else ": " + str(more)[:400]))


class Con:
    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port))
        self.s.settimeout(30)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.f = self.s.makefile("rb")

    def ask(self, line):
        self.s.sendall(line.encode() + b"\n")
        return self.f.readline()

    def close(self):
        self.f.close()
        self.s.close()


class Server:
    def __init__(self, exe, port, folder, busy):
        self.p = subprocess.Popen([exe, "--port", str(port), "--wal-dir", folder, "--data-dir", folder],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  env=dict(os.environ, CDB_BUSY_MS=str(busy)))
        for _ in range(400):
            try:
                Con(port).close()
                return
            except OSError:
                time.sleep(0.05)
        raise SystemExit("the server does not start")

    def stop(self):
        self.p.kill()
        self.p.wait()


def rows(c, sql):
    """Every row of the table as a sorted list of (tag, value)."""
    if sql:
        r = c.ask("SQL 0 SELECT tag, v FROM t")
        if not r.startswith(b"+OK ["): return r
        return sorted(tuple(int(x) for x in p.split(b",")) for p in r[5:-3].split(b";")[1:])
    n = c.ask("COUNT 0 0")
    if not n.startswith(b"+OK "): return n
    n = int(n[4:])
    return sorted(tuple(int(x) for x in c.ask("GET 0 0 %d" % i)[4:].split(b",")) for i in range(n))


def worker(port, sql, who, rounds, seed, kept, errs):
    """Transactions and single writes; kept: tag -> value of what is to be there afterwards. A tag is this worker's."""
    rnd, c, nxt = random.Random(seed * 100 + who), Con(port), who * 1000000

    def do(line, want=b"+OK"):
        r = c.ask(line)
        if not r.startswith(want): errs.append((line, r))

    def change(mine):
        nonlocal nxt
        k = rnd.random()
        if k < 0.6 or not mine:
            nxt += 1
            v = rnd.randrange(1000)
            do("SQL 0 INSERT INTO t (tag, v) VALUES (%d, %d)" % (nxt, v) if sql else "INSERT 0 0 %d,%d" % (nxt, v))
            mine[nxt] = v
        elif k < 0.8:
            t, v = rnd.choice(sorted(mine)), rnd.randrange(1000)
            do("SQL 0 UPDATE t SET v = %d WHERE tag = %d" % (v, t) if sql else "UPDATE 0 0 1 %d 0 2 %d" % (v, t))
            mine[t] = v
        else:
            t = rnd.choice(sorted(mine))
            do("SQL 0 DELETE FROM t WHERE tag = %d" % t if sql else "DELW 0 0 0 2 %d" % t)
            del mine[t]

    try:
        for _ in range(rounds):
            how = rnd.random()
            if how < 0.25:                                                  # a write of its own
                change(kept)
                continue
            mine = dict(kept)
            do("SQL 0 BEGIN" if sql else "BEGIN")
            for _ in range(rnd.randrange(1, 5)): change(mine)
            if how < 0.55:
                do("SQL 0 COMMIT" if sql else "COMMIT")
                kept.clear()
                kept.update(mine)
            elif how < 0.85:
                do("SQL 0 ROLLBACK" if sql else "ROLLBACK")
            else:                                                           # cut off in the middle
                c.close()
                c = Con(port)
        c.close()
    except (OSError, ValueError) as e:
        errs.append(("connection", repr(e)))


def crowd(exe, port, sql, rounds, seed, many=8):
    name = "SQL" if sql else "older commands"
    folder = tempfile.mkdtemp(prefix="txwait")
    sv = Server(exe, port, folder, 30000)
    try:
        z = Con(port)
        z.ask("OPEN")
        z.ask("SQL 0 CREATE TABLE t (tag INTEGER, v INTEGER)" if sql else "CREATE 0 t tag:0,v:0")
        kept, errs = [{} for _ in range(many)], []
        ts = [threading.Thread(target=worker, args=(port, sql, w, rounds, seed, kept[w], errs)) for w in range(many)]
        for t in ts: t.start()
        for t in ts: t.join()
        want = sorted(p for k in kept for p in k.items())
        for _ in range(100):                                                # the last cut-off transactions end
            got = rows(z, sql)
            if got == want: break
            time.sleep(0.05)
        say(not errs, "W1 %s: every line of %d connections answered" % (name, many), errs[:2])
        got = got if isinstance(got, list) else [got]
        say(got == want and len(want) > many, "W1 %s: %d rows committed, and only those are there" % (name, len(want)),
            "%d there; too many %s, missing %s" % (len(got), sorted(set(got) - set(want))[:4],
                                                    sorted(set(want) - set(got))[:4]))
        z.close()
        sv.stop()
        sv = Server(exe, port + 1, folder, 30000)
        z = Con(port + 1)
        got = rows(z, sql)
        say(got == want, "W1 %s: the same after a restart from the log" % name,
            "%d there of %d; too many %s, missing %s" % (len(got), len(want), sorted(set(got) - set(want))[:4],
                                                          sorted(set(want) - set(got))[:4]))
        z.close()
    finally:
        sv.stop()
        shutil.rmtree(folder, ignore_errors=True)


def timed(c, line):
    t = time.perf_counter()
    r = c.ask(line)
    return r, (time.perf_counter() - t) * 1000


def refusal(exe, port, sql):
    name, no = ("SQL", SQL) if sql else ("older commands", OLD)
    p = "SQL 0 " if sql else ""
    ins = (lambda v: "SQL 0 INSERT INTO t (tag, v) VALUES (%d, 0)" % v) if sql else (lambda v: "INSERT 0 0 %d,0" % v)
    folder = tempfile.mkdtemp(prefix="txwait")
    sv = Server(exe, port, folder, 400)
    try:
        a, b, z = Con(port), Con(port), Con(port)
        for h in (0, 1):
            z.ask("OPEN")
            z.ask("SQL %d CREATE TABLE t (tag INTEGER, v INTEGER)" % h if sql else "CREATE %d t tag:0,v:0" % h)
        z.ask(ins(1))
        a.ask(p + "BEGIN")
        b.ask(p + "BEGIN")
        free = timed(z, ins(2))
        say(free[0][:3] == b"+OK" and free[1] < 100, "W2 %s: a BEGIN alone holds nothing" % name, free)
        a.ask(ins(10))
        r = timed(z, ins(3))
        say(r[0] == no and 350 < r[1] < 900, "W2 %s: a single write is refused after the wait" % name, r)
        r = timed(b, ins(20))
        say(r[0] == no and 350 < r[1] < 900, "W2 %s: a transaction's first write too" % name, r)
        r = timed(z, "CLOSE 0")
        say(r[0] == OLD and 350 < r[1] < 900, "W2 %s: and a CLOSE" % name, r)
        r = timed(z, "SQL 0 SELECT COUNT(*) FROM t" if sql else "COUNT 0 0")
        say(b"3" in r[0] and r[1] < 100, "W2 %s: a read answers at once, with the open transaction's row" % name, r)
        r = timed(z, ins(5).replace("SQL 0", "SQL 1").replace("INSERT 0", "INSERT 1"))
        say(r[0][:3] == b"+OK" and r[1] < 100, "W2 %s: another database does not wait" % name, r)
        for how in ("COMMIT", "ROLLBACK", "the connection's end"):
            out = []
            t = threading.Thread(target=lambda: out.append((z.ask(ins(6)), time.perf_counter())))
            t.start()
            time.sleep(0.15)
            early = bool(out)
            t0 = time.perf_counter()
            if how[0] == "t":
                a.close()
                a = Con(port)
            else:
                a.ask(p + how)
            t.join()
            ms = (out[0][1] - t0) * 1000
            say(not early and out[0][0][:3] == b"+OK" and ms < 100,
                "W2 %s: %s lets a waiting write go on" % (name, how), (early, out[0][0], ms))
            a.ask(p + "BEGIN")
            a.ask(ins(11))
        a.ask(p + "ROLLBACK")
        r = b.ask(ins(21)), b.ask(p + "COMMIT")
        say(all(x[:3] == b"+OK" for x in r), "W2 %s: the refused transaction goes on after it" % name, r)
        got = rows(z, sql)
        got = [t for t, _ in got] if isinstance(got, list) else got
        say(got == [1, 2, 6, 6, 6, 10, 21], "W2 %s: a refused line changed nothing" % name, got)
    finally:
        sv.stop()
        shutil.rmtree(folder, ignore_errors=True)


def searches(exe, port, sql):
    """A word search while another's transaction is open, and after it was taken back; SAVE waits."""
    name = "SQL" if sql else "older commands"
    folder = tempfile.mkdtemp(prefix="txwait").replace("\\", "/")
    sv = Server(exe, port, folder, 400)
    words = ("red fox", "blue dog", "old fox and dog")

    def ins(s): return "SQL 0 INSERT INTO t (s) VALUES ('%s')" % s if sql else "INSERT 0 0 %s,0" % s

    def find(c):
        r, ms = timed(c, "SQL 0 SELECT s FROM t WHERE s MATCH 'fox' ORDER BY s" if sql else "LSEARCH 0 0 0 9 fox")
        rs = r[5:-3].split(b";")
        return (sorted(rs[1:]) if sql else sorted(p.split(b":")[0] for p in rs)), ms

    try:
        a, b = Con(port), Con(port)
        a.ask("OPEN")
        a.ask("SQL 0 CREATE TABLE t (s TEXT, v INTEGER)" if sql else "CREATE 0 t s:2,v:0")
        for w in words: a.ask(ins(w))
        if not sql: a.ask("INDEX 0 0 0 BM25")
        was = find(b)[0]
        for what, line in (("INSERT", ins("green fox")),
                           ("UPDATE", "SQL 0 UPDATE t SET s = 'fox two' WHERE s = 'blue dog'" if sql else
                            "UPDRS 0 0 1 0 fox two"),
                           ("DELETE", "SQL 0 DELETE FROM t WHERE s = 'red fox'" if sql else "DELETE 0 0 0")):
            a.ask("SQL 0 BEGIN" if sql else "BEGIN")
            did = a.ask(line)
            during, ms = find(b)
            back = a.ask("SQL 0 ROLLBACK" if sql else "ROLLBACK")
            after = find(b)[0]
            say(len(was) == 2 and did[:3] == back[:3] == b"+OK" and ms < 100 and len(during) == 2 + (what != "DELETE")
                - (what == "DELETE") and len(after) == 2 and (not sql or after == was),
                "W2 %s: a word search beside an open %s does not wait, and is right after its ROLLBACK" % (name, what),
                (was, did, during, ms, back, after))
        a.ask("BEGIN")
        a.ask(ins("green fox"))
        r = timed(b, "SAVE 0 copy.snap")
        a.ask("COMMIT")
        ok = b.ask("SAVE 0 copy.snap")
        say(r[0] == OLD and 350 < r[1] < 900 and ok[:3] == b"+OK", "W2 %s: SAVE waits" % name, (r, ok))
    finally:
        sv.stop()
        shutil.rmtree(folder, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=EXE)
    ap.add_argument("--port", type=int, default=17620)
    ap.add_argument("--rounds", type=int, default=250)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    for k, sql in enumerate((False, True)):
        crowd(a.exe, a.port + 4 * k, sql, a.rounds, a.seed)
        refusal(a.exe, a.port + 4 * k + 2, sql)
        searches(a.exe, a.port + 4 * k + 3, sql)
    print("txwait: %d failed: %s" % (bad, "FAIL" if bad else "PASS"))
    sys.exit(bad != 0)


if __name__ == "__main__":
    main()
