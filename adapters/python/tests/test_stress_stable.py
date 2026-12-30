"""Stress tests for CuttleDB's stable verbs under load (1.0.0).

test_stress.py stressed the kernel registry (EXEC), which retires in 1.0.0.
This file keeps its ten scenarios and their loads, with the stable verbs in
EXEC's place: rows (INSERT, GET, UPDR, UPDRS, DELETE, COUNT, SUM), indexes
(FIND), vectors (KNN), text (LSEARCH) and the meta verbs (PING, INFO). Each
asserts correctness (zero errors, every result checked) and never an
absolute throughput: throughput is printed for visibility.

Skipped unless CUTTLEDB_STRESS=1. Run explicitly:

    CUTTLEDB_STRESS=1 pytest tests/test_stress_stable.py -v -s

The rate-limit and idle-timeout scenarios need a server started with the
flag and the matching variable (CUTTLEDB_RATE_LIMIT, CUTTLEDB_IDLE_TEST_MS).
"""
from __future__ import annotations

import os
import random
import socket
import statistics
import string
import threading
import time

import pytest

from cuttledb import Column, CuttleDB, CuttleDBError

HOST = os.environ.get("CUTTLEDB_HOST", "127.0.0.1")
PORT = int(os.environ.get("CUTTLEDB_PORT", "7780"))
INT, STR = 0, 2


def _server_up() -> bool:
    try:
        s = socket.create_connection((HOST, PORT), timeout=0.5)
        s.close()
        return True
    except OSError:
        return False


pytestmark = [
    pytest.mark.skipif(not _server_up(), reason=f"CuttleDB server not reachable at {HOST}:{PORT}"),
    pytest.mark.skipif(not os.environ.get("CUTTLEDB_STRESS"), reason="set CUTTLEDB_STRESS=1 to enable stress tests"),
]


def _table(db: CuttleDB, name: str, rows: int = 0, dim: int = 4):
    """A handle with one table (n INT, s STR, v VEC dim), its string index, and `rows` rows."""
    hid = db.open()
    tid = db.create(hid, name, [("n", INT), ("s", STR), Column.vec("v", dim)])
    db.index(hid, tid, 1)
    if rows:
        db.send_batch([f"INSERT {hid} {tid} {i},k{i % 10},{_vec(i, dim)}" for i in range(rows)])
    return hid, tid


def _vec(i: int, dim: int) -> str:
    return "|".join(str(float((i * (j + 3)) % 17 + 1)) for j in range(dim))


# ── Scenario 1: concurrent mixed load ──────────────────────────────────


def _mixed_worker(worker_id: int, n_iter: int, results: dict) -> None:
    """Each worker opens its own connection and handle and runs n_iter calls
    across 8 verbs (round-robin), checking each result. Records (completed, errors)."""
    errors = completed = 0
    db = CuttleDB.connect(HOST, PORT)
    hid = None
    try:
        hid, tid = _table(db, f"w{worker_id}")
        vals: list[int] = []
        for i in range(n_iter):
            try:
                k = i % 8
                if k == 0 or not vals:
                    rid = db.insert(hid, tid, [i, f"k{i % 10}", [1.0, float(i % 7), 2.0, 3.0]])
                    errors += rid != len(vals)
                    vals.append(i)
                elif k == 1:
                    g = db.get(hid, tid, len(vals) - 1)
                    errors += float(g[0]) != vals[-1] or not g[1].startswith("k")
                elif k == 2:
                    errors += db.count(hid, tid) != len(vals)
                elif k == 3:
                    errors += db.sum(hid, tid, 0) != float(sum(vals))
                elif k == 4:
                    errors += 0 not in db.find(hid, tid, 1, "k0")
                elif k == 5:
                    errors += len(db.knn(hid, tid, 2, 3, [1.0, 0.0, 2.0, 3.0])) != min(3, len(vals))
                elif k == 6:
                    errors += db.ping() != "PONG"
                else:
                    db.update_row(hid, tid, 0, 0, i)
                    vals[0] = i
                    errors += float(db.get(hid, tid, 0)[0]) != i
                completed += 1
            except Exception:
                errors += 1
    finally:
        if hid is not None:
            try:
                db.close_handle(hid)
            except Exception:
                pass
        db.close()
    results[worker_id] = (completed, errors)


def test_stress_concurrent_mixed_load(capsys):
    """N concurrent clients × M iterations of round-robin verbs.
    Verifies no errors, no hangs, no result corruption under load."""
    n_workers, n_iter = 16, 500
    results: dict = {}
    threads = [threading.Thread(target=_mixed_worker, args=(w, n_iter, results)) for w in range(n_workers)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
        assert not t.is_alive(), "worker hung — possible deadlock"
    elapsed = time.time() - t0
    total_completed = sum(c for c, _ in results.values())
    total_errors = sum(e for _, e in results.values())
    assert total_completed == n_workers * n_iter, f"expected {n_workers * n_iter} completions, got {total_completed}"
    assert total_errors == 0, f"errors during concurrent load: {total_errors}"
    with capsys.disabled():
        print(f"\n  [concurrent] {n_workers} clients × {n_iter} iter = {total_completed} calls in "
              f"{elapsed:.2f}s = {total_completed / elapsed:.0f} req/s, 0 errors")


# ── Scenario 2: latency percentiles per verb ───────────────────────────


def _latency(name: str, call, n: int) -> dict:
    lat = []
    for _ in range(n):
        t0 = time.perf_counter_ns()
        call()
        lat.append((time.perf_counter_ns() - t0) / 1000.0)
    lat.sort()
    return {"verb": name, "p50": lat[n // 2], "p95": lat[int(n * 0.95)], "p99": lat[int(n * 0.99)],
            "max": lat[-1], "mean": statistics.fmean(lat)}


def test_stress_latency_per_verb(capsys):
    """Single-client latency for representative verbs, p50/p95/p99/max in µs.
    No threshold assertions — visibility only."""
    n = 1000
    db = CuttleDB.connect(HOST, PORT)
    hid = None
    try:
        hid, tid = _table(db, "lat", rows=1000, dim=128)
        db.send(f"INDEX {hid} {tid} 1 BM25")
        q = [float(j % 5) for j in range(128)]
        counter = iter(range(10 ** 9))
        stats = [
            _latency("PING", db.ping, n),
            _latency("GET (one row, 128-dim)", lambda: db.get(hid, tid, 500), n),
            _latency("INSERT (one row, 128-dim)",
                     lambda: db.insert(hid, tid, [next(counter), "k1", q]), n),
            _latency("COUNT", lambda: db.count(hid, tid), n),
            _latency("SUM", lambda: db.sum(hid, tid, 0), n),
            _latency("FIND (indexed)", lambda: db.find(hid, tid, 1, "k3"), n),
            _latency("KNN k=10, 128-dim", lambda: db.knn(hid, tid, 2, 10, q), n),
            _latency("LSEARCH k=10", lambda: db.lsearch(hid, tid, 1, 10, "k3 k5"), n),
            _latency("UPDR", lambda: db.update_row(hid, tid, 7, 0, 7), n),
        ]
    finally:
        if hid is not None:
            db.close_handle(hid)
        db.close()
    with capsys.disabled():
        print(f"\n  [latency] {n} single-client calls per verb (us)")
        print(f"  {'verb':<28} {'p50':>7} {'p95':>7} {'p99':>7} {'max':>8} {'mean':>7}")
        for s in stats:
            print(f"  {s['verb']:<28} {s['p50']:>7.1f} {s['p95']:>7.1f} {s['p99']:>7.1f} "
                  f"{s['max']:>8.1f} {s['mean']:>7.1f}")


# ── Scenario 3: large-payload sustained throughput ─────────────────────


def test_stress_large_payload_sustained(capsys):
    """Rows near the line's size, written and read back repeatedly: a 12KB
    string inserted, read, replaced by an 8KB one and read again. Verifies
    large values round-trip without leaks or slow-path pathologies."""
    n_iter = 500
    big = "x" * 12288
    mid = "y" * 8192
    db = CuttleDB.connect(HOST, PORT)
    hid = None
    try:
        hid, tid = _table(db, "big")
        t0 = time.time()
        for i in range(n_iter):
            rid = db.insert(hid, tid, [i, big, [1.0, 2.0, 3.0, 4.0]])
            assert db.get(hid, tid, rid)[1] == big
            db.update_row_str(hid, tid, rid, 1, mid)
            assert db.get(hid, tid, rid)[1] == mid
        elapsed = time.time() - t0
    finally:
        if hid is not None:
            db.close_handle(hid)
        db.close()
    total = n_iter * 4
    with capsys.disabled():
        print(f"\n  [large-payload] {n_iter} iter × 4 verbs = {total} calls on 8-12KB values in "
              f"{elapsed:.2f}s = {total / elapsed:.0f} req/s")


# ── Scenario 4: adversarial-input flood ────────────────────────────────


def test_stress_adversarial_flood(capsys):
    """Malformed lines at high rate. Each must get a clean -ERR — no crash,
    no hang, no leak — and the connection must keep working."""
    n_iter = 1000
    bad = [
        "GET 99999 0 0",                      # no such handle
        "INSERT abc def",                     # not numbers
        "KNN 0",                              # truncated
        "SUM -1 -1 -1",
        "not a verb at all {{{[[[...",
        "FIND",
        "BSEARCH 99999 0 5 " + "(" * 200 + "0<1" + ")" * 200,     # well formed, no such handle
        "BSEARCH 0 0 5 " + "(" * 200 + "0<1" + ")" * 199,         # one bracket short
    ]
    db = CuttleDB.connect(HOST, PORT)
    try:
        rejected = accepted = 0
        t0 = time.time()
        for i in range(n_iter):
            r = db.send_raw(bad[i % len(bad)])
            if r.startswith("-ERR"):
                rejected += 1
            else:
                accepted += 1
        elapsed = time.time() - t0
        assert db.ping() == "PONG"
    finally:
        db.close()
    assert accepted == 0, f"server accepted a malformed line {accepted}×"
    assert rejected == n_iter
    with capsys.disabled():
        print(f"\n  [adversarial] {n_iter} malformed lines rejected in {elapsed:.2f}s = "
              f"{n_iter / elapsed:.0f} req/s, 0 crashes")


# ── Scenario 5: connection churn ───────────────────────────────────────


def test_stress_connection_churn(capsys):
    """Open/close many short-lived connections in quick succession: no leaks
    or accept-queue exhaustion on the server side."""
    n_conns = 200
    errors = 0
    t0 = time.time()
    for _ in range(n_conns):
        try:
            db = CuttleDB.connect(HOST, PORT)
            errors += db.ping() != "PONG"
            db.close()
        except Exception:
            errors += 1
    elapsed = time.time() - t0
    assert errors == 0, f"connection-churn errors: {errors}"
    with capsys.disabled():
        print(f"\n  [conn-churn] {n_conns} open/ping/close cycles in {elapsed:.2f}s = "
              f"{n_conns / elapsed:.0f} cycles/s, 0 errors")


# ── Scenario 6: memory-growth audit ────────────────────────────────────


def _server_process(psutil):
    """The process listening on PORT (several servers may run at once), else the first cuttledb one."""
    procs = [p for p in psutil.process_iter(["name"]) if "cuttledb" in (p.info.get("name") or "").lower()]
    for p in procs:
        try:
            conns = p.net_connections(kind="tcp") if hasattr(p, "net_connections") else p.connections(kind="tcp")
        except Exception:
            continue
        if any(c.laddr and c.laddr.port == PORT and c.status == psutil.CONN_LISTEN for c in conns):
            return p
    return procs[0] if procs else None


def test_stress_memory_growth(capsys):
    """Sustained read-only load — RSS must not grow: reads allocate nothing
    that outlives the call, so drift signals a leak in the wire path."""
    try:
        import psutil
    except ImportError:
        pytest.skip("psutil not installed (pip install psutil)")
    proc = _server_process(psutil)
    if proc is None:
        pytest.skip("cuttledb-server process not found via psutil")
    db = CuttleDB.connect(HOST, PORT)
    hid = None
    try:
        hid, tid = _table(db, "mem", rows=200)
        for i in range(200):                   # warm every path once
            db.get(hid, tid, i % 200)
            db.find(hid, tid, 1, f"k{i % 10}")
        rss_before = proc.memory_info().rss
        for i in range(2500):                  # 10K reads
            db.get(hid, tid, i % 200)
            db.find(hid, tid, 1, f"k{i % 10}")
            db.count(hid, tid)
            db.ping()
        time.sleep(0.5)
        rss_after = proc.memory_info().rss
    finally:
        if hid is not None:
            db.close_handle(hid)
        db.close()
    growth = rss_after - rss_before
    with capsys.disabled():
        print(f"\n  [mem-growth] 10000 reads RSS {rss_before / 2**20:.1f}MB -> {rss_after / 2**20:.1f}MB "
              f"(delta {growth / 2**20:+.2f}MB)")
    assert growth < 2 * 1024 * 1024, f"server RSS grew by {growth / 2**20:.2f}MB during 10K reads"


# ── Scenario 7: slow-loris resistance ──────────────────────────────────


def test_stress_slow_loris_legitimate_client_unaffected(capsys):
    """100 connections that never send a complete line (no newline); a
    legitimate client must still connect and run its calls."""
    n_stalled = 100
    stalled = []
    try:
        for _ in range(n_stalled):
            try:
                s = socket.create_connection((HOST, PORT), timeout=1.0)
                s.sendall(b"GET 0 0 0")         # no newline: the server waits for the rest
                stalled.append(s)
            except OSError:
                break
        db = CuttleDB.connect(HOST, PORT)
        try:
            assert db.ping() == "PONG"
            for i in range(50):
                assert db.ping() == "PONG"
                assert isinstance(db.info(), dict)
        finally:
            db.close()
        with capsys.disabled():
            print(f"\n  [slow-loris] {len(stalled)} stalled connections held open; legitimate client "
                  f"completed 101 calls cleanly")
    finally:
        for s in stalled:
            try:
                s.close()
            except OSError:
                pass


# ── Scenario 8: rate-limit edges ───────────────────────────────────────


def test_stress_rate_limit_edges():
    """Rate-limit edges: needs the server started with --rate-limit N and
    CUTTLEDB_RATE_LIMIT=N."""
    rl = int(os.environ.get("CUTTLEDB_RATE_LIMIT", "0"))
    if rl <= 0:
        pytest.skip("set CUTTLEDB_RATE_LIMIT=<server's --rate-limit> to enable; requires a server with the flag")
    db = CuttleDB.connect(HOST, PORT)
    try:
        for i in range(rl):                     # a fresh window: exactly the limit succeeds
            assert db.ping() == "PONG", f"failed at call {i}/{rl}"
        with pytest.raises(CuttleDBError) as exc:
            db.ping()
        assert "rate limit" in str(exc.value).lower()
    finally:
        db.close()
    time.sleep(1.1)
    db_a, db_b = CuttleDB.connect(HOST, PORT), CuttleDB.connect(HOST, PORT)
    try:                                        # per-connection: one at its limit leaves another free
        for _ in range(rl):
            db_a.ping()
        for _ in range(rl):
            assert db_b.ping() == "PONG"
    finally:
        db_a.close()
        db_b.close()
    db = CuttleDB.connect(HOST, PORT)
    try:                                        # the window resets after a second
        for _ in range(rl):
            db.ping()
        with pytest.raises(CuttleDBError):
            db.ping()
        time.sleep(1.1)
        assert db.ping() == "PONG"
    finally:
        db.close()


# ── Scenario 9: fuzz pass ──────────────────────────────────────────────


def _text(rng, max_len: int) -> str:
    alphabet = string.ascii_letters + string.digits + " !@#$%^&*()-_=+[]{}|:.,<>?/~`'\"\\"
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, max_len)))


def _raw(db: CuttleDB, line: str) -> str:
    r = db.send_raw(line)
    if r.startswith("-ERR"):
        raise CuttleDBError(r[5:])
    return r


def test_stress_fuzz_pass(capsys):
    """Pseudo-random inputs through the stable verbs. Each call returns a
    result or a clean CuttleDBError; no lost connection, no corruption: every
    stored string reads back as written. Reproducible: seeded with 42."""
    rng = random.Random(42)
    inputs = [_text(rng, 80) for _ in range(40)] + [_text(rng, 12000) for _ in range(5)]
    inputs += ["", " ", "\\", "\\\\\\", ",,,", "a,b", "NaN", "-0", "1e999", "%XX", "{}{}{}", "very deeply " * 100]
    ok = err = corrupt = 0
    db = CuttleDB.connect(HOST, PORT)
    hid = None
    try:
        hid, tid = _table(db, "fuzz")
        db.send(f"INDEX {hid} {tid} 1 BM25")
        for i, s in enumerate(inputs):
            calls = [
                lambda: db.insert(hid, tid, [i, s, [1.0, 2.0, 3.0, 4.0]]),
                lambda: db.find(hid, tid, 1, s.replace(",", " ")),
                lambda: db.lsearch(hid, tid, 1, 5, s.replace(",", " ") or "x"),
                lambda: _raw(db, f"GET {hid} {tid} {rng.randint(-5, 2 * len(inputs))}"),
                lambda: _raw(db, f"KNN {hid} {tid} 2 {rng.randint(-1, 5)} {s[:20]}"),
                lambda: _raw(db, f"SUM {hid} {tid} {rng.randint(-2, 4)}"),
            ]
            for call in calls:
                try:
                    call()
                    ok += 1
                except CuttleDBError:
                    err += 1
            try:                                # the value stored, then read back as written (a value with
                db.update_row_str(hid, tid, 0, 1, s)   # edge spaces: the line's own separators, not checked)
                ok += 1
                corrupt += s == s.strip() and db.get(hid, tid, 0)[1] != s
            except CuttleDBError:
                err += 1
        assert db.ping() == "PONG"
    finally:
        if hid is not None:
            db.close_handle(hid)
        db.close()
    with capsys.disabled():
        print(f"\n  [fuzz] {ok + err} calls on random and malformed inputs: {ok} ok, {err} -ERR, "
              f"{corrupt} values that did not read back")
    assert corrupt == 0, f"{corrupt} stored strings did not read back as written"


# ── Scenario 10: idle timeout ──────────────────────────────────────────


def test_stress_slow_loris_idle_timeout_kills_stalled_conns():
    """With a short --idle-timeout-ms the server must drop stalled connections.
    Start the server with --idle-timeout-ms 1500 and set CUTTLEDB_IDLE_TEST_MS=1500."""
    test_timeout = int(os.environ.get("CUTTLEDB_IDLE_TEST_MS", "0"))
    if test_timeout <= 0:
        pytest.skip("set CUTTLEDB_IDLE_TEST_MS=<server's --idle-timeout-ms> to enable; requires a server with it")
    s = socket.create_connection((HOST, PORT), timeout=test_timeout / 1000 + 5)
    s.sendall(b"GET 0 0 0")                     # a partial line: the server waits for the newline
    time.sleep(test_timeout / 1000 + 1.0)
    s.settimeout(2.0)
    try:
        data = s.recv(4096)
        assert data == b"", f"expected EOF after idle timeout, got {data!r}"
    except (ConnectionResetError, ConnectionAbortedError):
        pass
    finally:
        s.close()
