"""Whoever follows a table by its events hears of every change.

  By hand: the events of a ROLLBACK of one UPDATE of a number, of a text, and of both with an INSERT and a DELETE,
  byte for byte. Then random statements on one table, SQL and the older lines, six in ten inside a transaction: after
  each statement and each COMMIT or ROLLBACK, a copy of the table kept by the events alone (DEL r: the last row takes
  its place; INS r: the row that stood there goes to the end; INS and UPD: row r is read again) is the table, and the
  feed (LOG) has as many entries more as events came.

usage: python -I check/told1.py [--exe SERVER] [--port N] [--seeds N]"""
import argparse
import atexit
import os
import random
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__)).replace("\\", "/")
bad = 0


def say(ok, what, more=""):
    global bad
    bad += not ok
    print("  %s %s%s" % ("ok  " if ok else "FAIL", what, "" if ok else ": " + str(more)[:400]), flush=True)


def start(exe, port):
    p = subprocess.Popen([exe, "--port", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    atexit.register(p.kill)
    for _ in range(400):
        try:
            socket.create_connection(("127.0.0.1", port)).close()
            return p
        except OSError:
            time.sleep(0.05)
    raise SystemExit("told1: FAILED, the server does not start")


class Conn:
    def __init__(self, port):
        self.s, self.buf, self.told = socket.create_connection(("127.0.0.1", port)), b"", []
        self.s.settimeout(30)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def ask(self, *lines):
        """The replies of the lines, one each; the events that came between them go to self.told."""
        self.s.sendall(b"".join(x + b"\n" for x in lines))
        got = []
        while len(got) < len(lines):
            while b"\n" not in self.buf:
                d = self.s.recv(1 << 16)
                if not d: raise ConnectionError("the server closed the connection")
                self.buf += d
            one, self.buf = self.buf.split(b"\n", 1)
            (self.told if one.startswith(b">EVT ") else got).append(one.rstrip(b"\r"))
        return got

    def events(self):
        """What the table's listener was told since the last call: a PING's reply comes after it."""
        self.ask(b"PING")
        got, self.told = self.told, []
        return [tuple(x.decode().split()[3:]) for x in got]


def good(r, line):
    if not r.startswith(b"+OK"): raise SystemExit("told1: FAILED, %r answered %r" % (line, r))
    return r


def by_hand(port):
    w, e = Conn(port), Conn(port)
    for x in (b"OPEN", b"CREATE 0 t n:1,s:2", b"INSERT 0 0 1,one", b"INSERT 0 0 2.5,two", b"INSERT 0 0 3,three"):
        good(w.ask(x)[0], x)
    e.ask(b"SUB 0 0")
    rows = lambda: w.ask(*[b"GET 0 0 %d" % r for r in range(4)])
    was = rows()
    num, txt, ins, dele = b"UPDR 0 0 0 0 7", b"UPDRS 0 0 1 1 other", b"INSERT 0 0 4,four", b"DELETE 0 0 0"
    U0, U1 = ("0", "UPD"), ("1", "UPD")
    for what, lines, back in (("a number", [num], [U0]), ("a text", [txt], [U1]),
                              ("both, a row more and a row less", [num, txt, ins, dele],
                               [("0", "INS"), ("3", "DEL"), U1, U0])):
        for x, r in zip([b"BEGIN"] + lines, w.ask(b"BEGIN", *lines)): good(r, x)
        first = e.events()
        good(w.ask(b"ROLLBACK")[0], b"ROLLBACK")
        got = e.events()
        say(got == back and len(first) == len(lines) and rows() == was, "a ROLLBACK of " + what, repr(got))


def at_random(port, seed, want=2000):
    rng, w, e = random.Random(seed), Conn(port), Conn(port)
    w.ask(b"OPEN")
    good(w.ask(b"SQL 0 CREATE TABLE t (id INTEGER, s TEXT, n REAL, k INTEGER)")[0], b"CREATE TABLE")
    e.ask(b"SUB 0 0")
    word = lambda: b"w%d" % rng.randrange(200)
    num = lambda: rng.choice([b"%d" % rng.randrange(-50, 50), b"%.3f" % rng.uniform(-9, 9), b"1e300"])

    def state():
        n = int(w.ask(b"COUNT 0 0")[0].split()[1])
        return w.ask(*[b"GET 0 0 %d" % r for r in range(n)]) if n else []

    def feed(): return int(w.ask(b"LOG 0 0 999999999")[0].split()[1])

    def step(line, was, log):
        """The line is sent; the rows it left and the feed's length. A copy that is not the table goes to missed."""
        good(w.ask(line)[0], line)
        now, log2, told = state(), feed(), e.events()
        copy = list(was)                                         # None: a row to be read again
        for r, op in told:
            r = int(r)
            if op == "DEL": copy[r] = copy[-1]; copy.pop()
            elif op == "UPD": copy[r] = None
            else: copy += copy[r:r + 1] or [None]; copy[r] = None
        same = len(copy) == len(now) and all(x is None or x == y for x, y in zip(copy, now))
        if not same or log2 - log != len(told):
            missed.append((line.decode(), log2 - log, told[:5]))
        return now, log2

    done, missed, undone, free = 0, [], 0, 0
    was, log = state(), feed()
    while done < want:
        tx = rng.random() < 0.6
        if tx: good(w.ask(b"BEGIN")[0], b"BEGIN")
        for _ in range(rng.randint(1, 6)):
            k, n = rng.random(), len(was)
            r = rng.randrange(n) if n else 0
            if n < 4 or (k < 0.3 and n < 60):
                free += 1
                x = b"SQL 0 INSERT INTO t VALUES (%d, '%s', %s, %d)" % (free, word(), num(), rng.randrange(5))
            elif k < 0.45: x = b"SQL 0 UPDATE t SET s = '%s' WHERE k = %d" % (word(), rng.randrange(5))
            elif k < 0.6: x = b"SQL 0 UPDATE t SET n = %s, s = NULL WHERE k = %d" % (num(), rng.randrange(5))
            elif k < 0.7: x = b"UPDR 0 0 %d 2 %s" % (r, num())
            elif k < 0.8: x = b"UPDRS 0 0 %d 1 %s" % (r, word())
            elif k < 0.85: x = b"UPDATE 0 0 2 %s 3 2 %d" % (num(), rng.randrange(5))
            elif k < 0.9: x = b"UPDATES 0 0 1 3 2 %d %s" % (rng.randrange(5), word())
            elif k < 0.95: x = b"DELETE 0 0 %d" % r
            else: x = b"SQL 0 DELETE FROM t WHERE k = %d AND n > 0" % rng.randrange(5)
            was, log = step(x, was, log)
            done += 1
        if tx:
            end = rng.choice([b"COMMIT", b"ROLLBACK", b"ROLLBACK"])
            undone += end == b"ROLLBACK"
            was, log = step(end, was, log)
    what = "seed %d: %d statements, %d transactions undone, a copy kept by the events" % (seed, done, undone)
    say(not missed, what, "%d times not the table, the first %r" % (len(missed), missed[:1]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=HERE + "/../build/cuttledb-server" + (".exe" if os.name == "nt" else ""))
    ap.add_argument("--port", type=int, default=17600)
    ap.add_argument("--seeds", type=int, default=3)
    a = ap.parse_args()
    for k in range(a.seeds + 1):
        p = start(a.exe, a.port + k)
        at_random(a.port + k, k) if k else by_hand(a.port + k)
        p.kill(); p.wait()
    print("told1: %s" % ("PASS" if not bad else "FAILED (%d)" % bad))
    sys.exit(1 if bad else 0)


if __name__ == "__main__": main()
