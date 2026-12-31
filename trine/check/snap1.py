"""A snapshot knows when it was changed (differences 80 to 82).

  damage   S1: every byte of three files changed by one bit, runs of bytes made zero or random, the end made zero,
           the file cut at every length: never loaded with another answer, and one reply where the data was hit.
  bytes    S2: the 16 bytes against a CRC-32C written here from its definition.
  restart  S4: a damaged snapshot, a damaged half-made one, a leftover one; then kills in the middle of a LOAD.
  file     S5: cuttledb-server --check-file.

usage: python -I check/snap1.py [damage] [bytes] [restart] [file] [--exe SERVER] [--port N]      (no part: all)"""
import argparse
import atexit
import hashlib
import os
import random
import shutil
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__)).replace("\\", "/")
DAMAGED = b"-ERR damaged: the file is not what was saved (its checksum is wrong)"
bad, where, every = 0, "snap1", 1


def say(ok, what, more=""):
    global bad
    bad += not ok
    print("  %s %s%s" % ("ok  " if ok else "FAIL", what, "" if ok else ": " + str(more)[:400]), flush=True)


def crc32c(b, _t=[]):
    """From the definition: the reflected polynomial 0x82F63B78, all ones before and after."""
    if not _t:
        for i in range(256):
            for _ in range(8): i = i >> 1 ^ (0x82F63B78 if i & 1 else 0)
            _t.append(i)
    c = 0xFFFFFFFF
    for x in b: c = c >> 8 ^ _t[(c ^ x) & 255]
    return c ^ 0xFFFFFFFF


def tail_of(b):
    c = crc32c(b)
    return b"CDBSUM01" + c.to_bytes(4, "little") + (c ^ 0xFFFFFFFF).to_bytes(4, "little")


class Srv:
    """A server in its own folder, and one connection to it. c is None when the server ended by itself."""

    def __init__(self, exe, port, d, args=()):
        self.d, self.err = d, open(d + "/err.txt", "w+b")
        self.p = subprocess.Popen([exe, "--port", str(port), "--data-dir", d, *args], stdout=self.err, stderr=self.err,
                                  cwd=d)
        atexit.register(self.p.kill)
        self.c = None
        for _ in range(600):
            if self.p.poll() is not None: return
            try:
                self.c = socket.create_connection(("127.0.0.1", port))
                break
            except OSError:
                time.sleep(0.03)
        else: raise SystemExit("snap1: FAILED, a server neither ended nor listened")
        self.c.settimeout(60)
        self.c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.f = self.c.makefile("rb")

    def ask(self, *lines):
        self.c.sendall(b"".join(x.encode() + b"\n" for x in lines))
        got = [self.f.readline().rstrip(b"\r\n") for _ in lines]
        return got if len(got) > 1 else got[0]

    def stop(self):
        if self.p.poll() is None: self.p.kill()
        self.p.wait()
        self.err.seek(0)
        said = self.err.read().decode("latin1")
        self.err.close()
        return said


def folder(name):
    d = "%s/../build/%s/%s" % (HERE, where, name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    return os.path.abspath(d).replace("\\", "/")


def fixtures(whole=False):
    """Three databases: the lines that make each, and the lines that read all of it (%d: the handle).
    whole: no fractions, which 0.9.0 prints as whole numbers."""
    r = random.Random(1)
    sql = ["SQL %d CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT NOT NULL, city TEXT DEFAULT 'Iloilo', "
           "born INTEGER, weight REAL)", "SQL %d CREATE INDEX by_city ON people (city, born)"]
    sql += ["SQL %%d INSERT INTO people VALUES (%d, 'name %d', %s, %d, %s)" % (
        i + 1, i, r.choice(["'Bacolod'", "'Sagay'", "NULL"]), r.randrange(1950, 2010),
        r.choice(["NULL", "%.3f" % r.uniform(40, 99)])) for i in range(24)]
    old = ["CREATE %d notes id:0,body:2,score:1,at:4,v:3:4"]
    vec = ["|".join("%.4f" % r.uniform(-1, 1) for _ in range(4)) for _ in range(26)]
    old += ["INSERT %%d 0 %d,word%d and more,%r,%d,%s" % (
        i % 7, i % 9, float(i) if whole else i / 3, 1700000000000 + i, vec[i]) for i in range(24)]
    old += ["INDEX %d 0 4 HNSW", "INDEX %d 0 0 1", "CREATE %d empty a:0,b:2"]
    old_reads = ["COUNT %d 0", "COUNT %d 1", "KNN %d 0 4 5 " + vec[24], "KNN %d 0 4 7 " + vec[25],
                 "FINDC %d 0 2 0 1 3\x1fword1 and more"] + ["GET %%d 0 %d" % i for i in range(24)]
    return {"sql": (sql, ["SQL %d SELECT * FROM people ORDER BY id", "SQL %d SHOW TABLES",
                          "SQL %d SELECT count(*), sum(born), min(weight) FROM people WHERE city = 'Sagay'",
                          "SQL %d INSERT INTO people (name) VALUES ('the next one')",
                          "SQL %d SELECT * FROM people WHERE name = 'the next one'"]),
            "old": (old, old_reads), "none": ([], ["COUNT %d 0", "TABLES %d"])}


def made(s, name, lines):
    """The database made at a new handle and saved as <name>.snap: its handle and the file's bytes."""
    h = int(s.ask("OPEN").split()[1])
    for x in lines:
        a = s.ask(x % h)
        if not a.startswith(b"+OK"): raise SystemExit("snap1: FAILED, %r answered %r" % (x, a))
    a = s.ask("SAVE %d %s.snap" % (h, name))
    if not a.startswith(b"+OK"): raise SystemExit("snap1: FAILED, SAVE answered %r" % a)
    return h, open("%s/%s.snap" % (s.d, name), "rb").read()


def damage(exe, port):
    print("S1: every way of damaging a file")
    lock, out = threading.Lock(), []

    def one(k, name, lines, reads):                                 # two servers a file: the changes, the cuts
        cuts = k % 2
        s = Srv(exe, port + k, folder("dmg_%s%d" % (name, cuts)))
        h, good = made(s, name, lines)
        n, r = len(good) - 16, random.Random(k)
        s.ask("CLOSE %d" % h)

        def answer():
            """The reply to a LOAD that was refused, or what the loaded database answers."""
            a = s.ask("LOAD x.snap")
            if not a.startswith(b"+OK"):
                if a != DAMAGED:
                    s.ask("CLOSE 0")                    # 0.9.0's rule: the tables before the fault stay in a database
                return a
            x = int(a.split()[1])
            got = s.ask(*[q % x for q in reads])
            s.ask("CLOSE %d" % x)
            return got

        def trial(b):
            with open(s.d + "/x.snap", "wb") as f: f.write(b)
            return answer()
        want = trial(good)
        wrong, tried, missed = [], [0, 0, 0], 0
        for at in range(0, 0 if cuts else len(good), every):
            b = bytearray(good)
            b[at] ^= 1 << r.randrange(8)
            a = trial(bytes(b))
            tried[0] += 1
            if at < n and a != DAMAGED: wrong.append(("bit", at, a))
            if at >= n and isinstance(a, list) and a != want: wrong.append(("bit in the 16", at, a[:2]))
        for i in range(0 if cuts else 260):
            k1 = r.choice([1, 2, 16, 512, 4096, r.randrange(1, 4097)])
            at = max(0, len(good) - k1) if i % 3 == 0 else r.randrange(len(good))
            m = min(k1, len(good) - at)
            b = good[:at] + (r.randbytes(m) if i % 3 == 1 else bytes(m)) + good[at + m:]
            a = trial(b)
            tried[1] += 1
            if a == want and b[:n] != good[:n]: missed += 1         # the data changed, and nothing that is read did
            if isinstance(a, list) and a != want: wrong.append(("run", at, m, a[:2]))
        for cut in range(0, len(good) if cuts else 0, every):
            a = trial(good[:cut])
            tried[2] += 1
            if isinstance(a, list) and (a != want or cut < n): wrong.append(("cut", cut, a[:2]))
        alive = s.p.poll() is None and s.ask("PING") == b"+OK PONG"
        s.stop()
        with lock:
            out.append((not wrong and alive and not missed and n > 0,
                        "S1 %s, %d bytes: " % (name, len(good)) + (
                            "cut at %d lengths" % tried[2] if cuts else "%d bits, %d runs of bytes" % tuple(tried[:2])),
                        "%d wrong, %d changes not seen, alive %s: %r" % (len(wrong), missed, alive, wrong[:3])))
    ts = [threading.Thread(target=one, args=(2 * k + c, n, *v)) for k, (n, v) in enumerate(fixtures().items())
          for c in (0, 1)]
    for t in ts: t.start()
    for t in ts: t.join()
    for x in sorted(out, key=lambda x: x[1]): say(*x)
    say(len(out) == 6, "S1 all three files were tried", len(out))


def the_bytes(exe, port):
    print("S2: the 16 bytes")
    say(crc32c(b"123456789") == 0xE3069283, "S2 this check's own sum of 123456789 is E3069283")
    s = Srv(exe, port, folder("bytes"))
    for name, (lines, _) in fixtures().items():
        b = made(s, name, lines)[1]
        say(b[-16:] == tail_of(b[:-16]), "S2 %s: written as its definition says" % name, b[-16:].hex())
    lines = ["CREATE %d t a:2"] + ["INSERT %%d 0 %s" % ("x" * 997) for _ in range(300)]
    b = made(s, "large", lines)[1]                                  # more than one piece of 64 KB
    say(len(b) > 200000 and b[-16:] == tail_of(b[:-16]), "S2 a file of %d bytes, in several pieces" % len(b))
    s.stop()


def files(d): return {f: hashlib.sha256(open(d + "/" + f, "rb").read()).hexdigest()
                      for f in sorted(os.listdir(d)) if f != "err.txt"}


def restart(exe, port):
    print("S4: a restart")
    (lines, reads), d = fixtures()["sql"], folder("wal")
    log = ["--wal-dir", d, "--wal-sync", "none"]
    s = Srv(exe, port, d, log)
    h, good = made(s, "s", lines)
    want = s.ask("LOAD s.snap", *[q % 1 for q in reads[:3]])     # a LOAD is written to the folder at once
    s.stop()
    say(os.path.exists(d + "/1.cuttledb-snap") and want[0] == b"+OK 1", "S4 the loaded database is in the folder",
        want[0])
    os.remove(d + "/s.snap")
    flip = bytearray(open(d + "/1.cuttledb-snap", "rb").read())
    whole = bytes(flip)
    flip[len(flip) // 2] ^= 4

    def ends(name, what):
        before = files(d)
        s = Srv(exe, port, d, log)
        up = s.c is not None
        said = s.stop()
        say(not up and s.p.returncode == 1 and name in said and "checksum" in said and before == files(d),
            "S4 %s: exit 1, the file named, nothing changed" % what, "%r %s" % (s.p.returncode, said))
    open(d + "/1.cuttledb-snap", "wb").write(flip)
    ends("1.cuttledb-snap", "a damaged snapshot")
    os.replace(d + "/1.cuttledb-snap", d + "/1.cuttledb-snap.tmp")
    ends("1.cuttledb-snap.tmp", "a damaged half-made one beside an empty log")
    open(d + "/1.cuttledb-snap.tmp", "wb").write(whole)
    s = Srv(exe, port, d, log)
    say(s.c and s.ask(*[q % 1 for q in reads[:3]]) == want[1:],
        "S4 a whole one beside an empty log is the newest state")
    s.stop()
    d = folder("left")                                              # what a LOAD cut short leaves, and a new log then
    open(d + "/0.cuttledb-snap.tmp", "wb").write(whole[:len(whole) // 2])
    s = Srv(exe, port, d, ["--wal-dir", d, "--wal-sync", "none"])
    a = s.ask("OPEN", "CREATE 0 t a:0", "INSERT 0 0 5")
    gone = not os.path.exists(d + "/0.cuttledb-snap.tmp")
    s.stop()
    os.truncate(d + "/0.cuttledb-wal", 12)                          # as a power cut can leave it
    s = Srv(exe, port, d, ["--wal-dir", d])
    say(a[2] == b"+OK 0" and gone and s.c is not None,
        "S4 a leftover goes when its slot gets a log, and the server starts",
        "%r gone %s up %s" % (a, gone, s.c is not None))
    s.stop()
    kills(exe, port + 1)


def kills(exe, port, times=16, rows=120000):
    d = folder("kill")
    s = Srv(exe, port, d)
    s.ask("OPEN", "CREATE 0 t id:0,v:1,s:2")
    for i in range(0, rows, 2000): s.ask(*["INSERT 0 0 %d,%d.25,row%d" % (j, j, j) for j in range(i, i + 2000)])
    say(s.ask("SAVE 0 big.snap") == b"+OK 1", "S4 a table of %d rows is saved" % rows)
    s.stop()
    big, span, seen, r = d + "/big.snap", 0, {}, random.Random(2)
    for k in range(-1, 4 * times):
        if k >= times and len({a for a, _ in seen}) > 1: break      # on a busy PC: later and later, until both are seen
        w = folder("kill/w")
        shutil.copy(big, w)
        s = Srv(exe, port, w, ["--wal-dir", w])
        t = time.perf_counter()
        s.c.sendall(b"LOAD big.snap\n")
        if k < 0:                                                   # the first time, to the end: how long it takes
            s.f.readline()
            span = time.perf_counter() - t
            s.stop()
            continue
        late = {("answered", "all rows")} == set(seen) and k >= times          # all answered: earlier instead
        time.sleep(span * (0.02 if late else 0.05 + 1.1 * (k + r.random()) / times))
        s.c.setblocking(False)
        try: told = s.c.recv(100).startswith(b"+OK")
        except OSError: told = False
        s.stop()
        s = Srv(exe, port, w, ["--wal-dir", w])
        n = s.ask("COUNT 0 0") if s.c else None
        k = ("answered" if told else "not answered", {        # +OK 0: COUNT of a database that is not there
             None: "does not start", b"+OK %d" % rows: "all rows", b"+OK 0": "no rows"}.get(n, n))
        seen[k] = seen.get(k, 0) + 1
        s.stop()
    ok = all(b == "all rows" or (a == "not answered" and b == "no rows") for a, b in seen)
    say(ok and len({a for a, _ in seen}) > 1, "S4 killed %d times inside a LOAD: %s" % (
        sum(seen.values()), ", ".join("%d %s, %s" % (n, *k) for k, n in sorted(seen.items(), key=str))), seen)


def check_file(exe, port):
    print("S5: --check-file")
    s = Srv(exe, port, folder("file"))
    good = made(s, "g", fixtures()["sql"][0])[1]
    s.stop()
    d = s.d
    flip = bytearray(good)
    flip[100] ^= 1
    for name, b, want, word in (("whole", good, 0, "whole"), ("damaged", bytes(flip), 1, "DAMAGED"),
                                ("old", good[:-16], 2, "no checksum"), ("empty", b"", 1, "not a CuttleDB snapshot"),
                                ("text", b"hello, this is a text\n" * 9, 1, "not a CuttleDB snapshot"),
                                ("missing", None, 1, "cannot be opened")):
        p = "%s/%s.snap" % (d, name)
        if b is not None: open(p, "wb").write(b)
        x = subprocess.run([exe, "--check-file", p], capture_output=True, text=True, timeout=30)
        same = b is None or open(p, "rb").read() == b
        say(x.returncode == want and word in x.stdout and same, "S5 %s: %d, %s" % (name, want, word),
            "%d %s%s" % (x.returncode, x.stdout, x.stderr))
    x = subprocess.run([exe, "--check-file", d], capture_output=True, text=True, timeout=30)
    say(x.returncode == 1, "S5 a folder: 1", "%d %s" % (x.returncode, x.stdout))
    x = subprocess.run([exe, "--check-file"], capture_output=True, text=True, timeout=30)
    say(x.returncode == 1 and "needs one file" in x.stderr, "S5 no file named: 1", x.stderr)


def main():
    global where, every
    ap = argparse.ArgumentParser()
    ap.add_argument("parts", nargs="*")
    ap.add_argument("--exe")
    ap.add_argument("--port", type=int, default=18260)
    a = ap.parse_args()
    name, control, where = "cuttledb-server", None, "snap1/%d" % a.port   # two runs at once: two folders
    exe = a.exe or "%s/../build/%s%s" % (HERE, name, ".exe" if os.name == "nt" else "")
    exe = os.path.abspath(exe).replace("\\", "/")
    parts = {"damage": damage, "bytes": the_bytes, "restart": restart, "file": check_file}
    todo = a.parts or list(parts)
    for k, p in enumerate(todo): parts[p](exe, a.port + 6 * k)
    if control: print("%s: the control %s is %scaught" % ("PASS" if bad else "FAIL", control, "" if bad else "NOT "))
    else: print("FAIL: %d" % bad if bad else "PASS: damage is seen, and nothing else changed")
    sys.exit(bad == 0 if control else bad > 0)


main()
