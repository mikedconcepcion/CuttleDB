"""Smoke tests for the CuttleDB Python SDK.

Requires a running server on 127.0.0.1:7780. Start one with::

    cuttledb-server --port 7780

These tests use a fresh handle per test (call db.open()) so they don't
interfere with one another or with the server's other state.

KNN and the searches are in test_smoke_search.py, transactions in test_smoke_tx.py.
"""
from __future__ import annotations

import os
import socket
import time
import pytest

from cuttledb import CuttleDB, CuttleDBError, ColType, Op


HOST = os.environ.get("CUTTLEDB_HOST", "127.0.0.1")
PORT = int(os.environ.get("CUTTLEDB_PORT", "7780"))


def _server_up() -> bool:
    try:
        s = socket.create_connection((HOST, PORT), timeout=0.5)
        s.close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(
    not _server_up(),
    reason=f"CuttleDB server not reachable at {HOST}:{PORT}",
)


@pytest.fixture
def db():
    with CuttleDB.connect(HOST, PORT) as d:
        yield d


def test_ping(db):
    assert db.ping() == "PONG"


def test_hello(db):
    line = db.hello()
    assert line.startswith("cuttledb ")
    assert "proto" in line


def test_info(db):
    info = db.info()
    assert "version" in info
    assert int(info["uptime_ms"]) >= 0


def test_stats_global(db):
    s = db.stats()
    assert "handles" in s
    assert "rows" in s


def test_open_create_insert_get(db):
    hid = db.open()
    tid = db.create(hid, "users", [
        ("name",   ColType.STRING),
        ("salary", ColType.INT),
    ])
    rid_a = db.insert(hid, tid, ["Alice", 100])
    rid_b = db.insert(hid, tid, ["Bob",   250])
    assert rid_a == 0
    assert rid_b == 1
    assert db.count(hid, tid) == 2
    assert db.sum(hid, tid, 1) == 350
    assert db.min(hid, tid, 1) == 100
    assert db.max(hid, tid, 1) == 250
    assert db.get(hid, tid, 0) == ["Alice", "100"]


def test_insert_batch(db):
    hid = db.open()
    tid = db.create(hid, "v", [("x", ColType.INT)])
    rows = [[i] for i in range(50)]
    ids = db.insert_batch(hid, tid, rows)
    assert ids == list(range(50))
    assert db.count(hid, tid) == 50
    assert db.sum(hid, tid, 0) == sum(range(50))


def test_fcount_and_select(db):
    hid = db.open()
    tid = db.create(hid, "v", [("x", ColType.INT)])
    db.insert_batch(hid, tid, [[i] for i in range(10)])
    assert db.fcount_gt(hid, tid, 0, 5) == 4  # 6,7,8,9
    rows = db.select_gt(hid, tid, 0, 7)
    assert {row[0] for row in rows} == {"8", "9"}


def test_select_empty(db):
    hid = db.open()
    tid = db.create(hid, "v", [("x", ColType.INT)])
    db.insert(hid, tid, [1])
    assert db.select_gt(hid, tid, 0, 100) == []


def test_delete(db):
    hid = db.open()
    tid = db.create(hid, "v", [("x", ColType.INT)])
    db.insert_batch(hid, tid, [[i] for i in range(3)])
    assert db.delete(hid, tid, 1) is True
    assert db.count(hid, tid) == 2


def test_insert_returned_id_equals_slot_post_delete(db):
    """v0.5.16+ contract: INSERT-returned row_id equals the storage slot
    (= count - 1 immediately after the insert). Before the fix, next_id
    was monotonic so post-delete inserts returned ids that didn't match
    GET/UPDATE/DELETE row_id semantics."""
    hid = db.open()
    tid = db.create(hid, "v", [("x", ColType.INT)])
    db.insert(hid, tid, [10])
    db.insert(hid, tid, [20])
    db.insert(hid, tid, [30])
    # Delete a middle row — swap-with-last semantics apply.
    assert db.delete(hid, tid, 1) is True
    assert db.count(hid, tid) == 2
    # Next insert should return the slot it lands at.
    new_id = db.insert(hid, tid, [99])
    assert new_id == 2, f"expected slot id 2, got {new_id}"
    # GET on that id must return what we just inserted.
    row = db.get(hid, tid, new_id)
    assert int(row[0]) == 99


def test_log_cursor(db):
    hid = db.open()
    tid = db.create(hid, "v", [("x", ColType.INT)])
    db.insert(hid, tid, [10])
    db.insert(hid, tid, [20])
    cursor, events = db.log(hid, tid, since=0)
    assert cursor >= 2
    assert len(events) >= 2
    # tail
    db.insert(hid, tid, [30])
    cursor2, events2 = db.log(hid, tid, since=cursor)
    assert cursor2 > cursor
    assert len(events2) >= 1


def test_sub_then_poll(db):
    # Two connections: subscriber and writer.
    sub = CuttleDB.connect(HOST, PORT)
    try:
        hid = db.open()
        tid = db.create(hid, "v", [("x", ColType.INT)])
        sub.sub(hid, tid)
        db.insert(hid, tid, [99])
        time.sleep(0.05)  # let the broadcast settle
        events = sub.poll_events(timeout=0.5)
        assert len(events) >= 1
        assert events[0].hid == hid
        assert events[0].tid == tid
        assert events[0].op == "INS"
    finally:
        sub.close()


def test_error_propagation(db):
    hid = db.open()
    tid = db.create(hid, "v", [("x", ColType.INT)])
    db.insert(hid, tid, [1])
    with pytest.raises(CuttleDBError):
        db.get(hid, tid, 999)  # row out of range → -ERR not found


def test_context_manager_closes():
    db = CuttleDB.connect(HOST, PORT)
    assert db.ping() == "PONG"
    db.close()
    with pytest.raises(CuttleDBError):
        db.ping()


def test_close_handle_reuses_slot(db):
    hid_a = db.open()
    db.close_handle(hid_a)
    # The newly opened handle MAY or may not reuse the same slot depending
    # on what other concurrent handles exist; just check it succeeds and
    # the closed handle now rejects operations.
    with pytest.raises(CuttleDBError):
        db.create(hid_a, "ghost", [("x", ColType.INT)])


def test_close_handle_bad_hid(db):
    with pytest.raises(CuttleDBError):
        db.close_handle(999)


# ── Bulk mutations (v0.5) ──────────────────────────────────────────

def test_update_where_basic(db):
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING), ("v", ColType.INT)])
    db.insert_batch(hid, tid, [["a", 10], ["b", 20], ["c", 30], ["d", 40], ["e", 50]])
    # initial SUM = 150
    assert db.sum(hid, tid, 1) == 150
    # set v=999 WHERE v > 30 — affects d(40) and e(50)
    updated = db.update_where(hid, tid, set_col=1, set_val=999, pred_col=1, op=Op.GT, threshold=30)
    assert updated == 2
    # SUM now 10+20+30+999+999 = 2058
    assert db.sum(hid, tid, 1) == 2058
    # rows still 5 (update doesn't delete)
    assert db.count(hid, tid) == 5


def test_update_where_no_match(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    db.insert_batch(hid, tid, [[10], [20], [30]])
    n = db.update_where(hid, tid, 0, 999, 0, Op.GT, 1000)
    assert n == 0
    assert db.sum(hid, tid, 0) == 60


def test_delete_where_basic(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    db.insert_batch(hid, tid, [[10], [20], [30], [40], [50]])
    # delete WHERE v > 25 — should remove 30, 40, 50 (three rows)
    deleted = db.delete_where(hid, tid, pred_col=0, op=Op.GT, threshold=25)
    assert deleted == 3
    assert db.count(hid, tid) == 2
    assert db.sum(hid, tid, 0) == 30  # 10 + 20


def test_delete_where_no_match(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    db.insert_batch(hid, tid, [[1], [2], [3]])
    assert db.delete_where(hid, tid, 0, Op.GT, 1000) == 0
    assert db.count(hid, tid) == 3


def test_delete_where_eq(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    db.insert_batch(hid, tid, [[7], [7], [42], [7], [99]])
    assert db.delete_where(hid, tid, 0, Op.EQ, 7) == 3
    assert db.count(hid, tid) == 2
    assert db.sum(hid, tid, 0) == 141  # 42 + 99


def test_bulk_mutations_emit_events(db):
    """SUB on one connection sees DEL and UPD events broadcast from another."""
    sub = CuttleDB.connect(HOST, PORT)
    try:
        hid = db.open()
        tid = db.create(hid, "t", [("v", ColType.INT)])
        db.insert_batch(hid, tid, [[10], [20], [30], [40]])
        sub.sub(hid, tid)
        # Two mutations, expect 2 UPD + 2 DEL = 4 events total
        db.update_where(hid, tid, 0, 100, 0, Op.GT, 25)  # affects 30, 40
        db.delete_where(hid, tid, 0, Op.GT, 50)          # deletes the two 100s
        time.sleep(0.05)
        events = sub.poll_events(timeout=0.5)
        ops = [e.op for e in events]
        assert ops.count("UPD") == 2
        assert ops.count("DEL") == 2
    finally:
        sub.close()


def test_find_without_index_scans(db):
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING), ("v", ColType.INT)])
    db.insert_batch(hid, tid, [
        ["alice", 1], ["bob", 2], ["alice", 3], ["carol", 4],
    ])
    assert sorted(db.find(hid, tid, 0, "alice")) == [0, 2]
    assert db.find(hid, tid, 0, "bob") == [1]
    assert db.find(hid, tid, 0, "nobody") == []


def test_find_with_index(db):
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING), ("v", ColType.INT)])
    db.insert_batch(hid, tid, [
        ["alice", 1], ["bob", 2], ["alice", 3], ["carol", 4],
    ])
    indexed = db.index(hid, tid, 0)
    assert indexed == 4
    # Same results as the linear-scan path.
    assert sorted(db.find(hid, tid, 0, "alice")) == [0, 2]
    assert db.find(hid, tid, 0, "carol") == [3]


def test_index_maintained_on_insert(db):
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING)])
    db.insert(hid, tid, ["alice"])
    db.index(hid, tid, 0)
    db.insert(hid, tid, ["alice"])   # post-index insert
    db.insert(hid, tid, ["bob"])
    assert sorted(db.find(hid, tid, 0, "alice")) == [0, 1]


def test_index_maintained_on_delete_with_swap(db):
    """DELETE moves the last row into the deleted slot. The index must
    follow that move so subsequent FINDs return the right row IDs."""
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING)])
    db.insert_batch(hid, tid, [["alice"], ["bob"], ["alice"], ["carol"]])
    db.index(hid, tid, 0)
    # Delete row 1 (bob). Swap-with-last moves "carol" from row 3 to row 1.
    db.delete(hid, tid, 1)
    assert db.find(hid, tid, 0, "bob") == []
    assert sorted(db.find(hid, tid, 0, "alice")) == [0, 2]
    assert db.find(hid, tid, 0, "carol") == [1]      # moved from row 3 to row 1
    # GET should resolve consistently.
    assert db.get(hid, tid, 1) == ["carol"]


def test_index_rebuild_is_idempotent(db):
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING)])
    db.insert_batch(hid, tid, [["a"], ["b"], ["a"], ["c"]])
    db.index(hid, tid, 0)
    n = db.index(hid, tid, 0)  # rebuild
    assert n == 4
    assert sorted(db.find(hid, tid, 0, "a")) == [0, 2]


def test_index_rejects_non_string_col(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    with pytest.raises(CuttleDBError):
        db.index(hid, tid, 0)


def test_update_where_string_col_rejected(db):
    """v0.5.0 limitation: cannot UPDATE string columns. v0.5.1 target."""
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING), ("v", ColType.INT)])
    db.insert(hid, tid, ["a", 1])
    # set string col 0 should error — pass a numeric value but col is string
    with pytest.raises(CuttleDBError):
        db.update_where(hid, tid, set_col=0, set_val=999, pred_col=1, op=Op.GT, threshold=0)


# ── v0.5 chunk 5: ALTER TABLE ───────────────────────────────────────────

def test_alter_add_numeric_column(db):
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING)])
    db.insert(hid, tid, ["alice"])
    new_idx = db.alter_add(hid, tid, "salary", ColType.INT)
    assert new_idx == 1
    # existing row backfilled with default 0
    assert db.get(hid, tid, 0) == ["alice", "0"]
    db.insert(hid, tid, ["bob", 500])
    assert db.sum(hid, tid, 1) == 500


def test_alter_add_string_column(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    db.insert(hid, tid, [42])
    db.alter_add(hid, tid, "tag", ColType.STRING)
    assert db.get(hid, tid, 0) == ["42", ""]


def test_alter_add_vec_column(db):
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING)])
    db.insert(hid, tid, ["a"])
    db.alter_add(hid, tid, "emb", ColType.VEC, dim=3)
    row = db.get(hid, tid, 0)
    # Vector backfilled to zeroes (3 values pipe-separated).
    assert row[0] == "a"
    assert row[1] == "0|0|0"


# ── AUTH tests ─────────────────────────────────────────────────────────
# Only meaningful when CUTTLEDB_AUTH_PORT is set to a server started with
# --auth $CUTTLEDB_AUTH_TOKEN. Otherwise skipped.

import os as _os
AUTH_PORT  = int(_os.environ["CUTTLEDB_AUTH_PORT"])  if "CUTTLEDB_AUTH_PORT"  in _os.environ else None
AUTH_TOKEN = _os.environ.get("CUTTLEDB_AUTH_TOKEN")

@pytest.mark.skipif(
    AUTH_PORT is None or AUTH_TOKEN is None,
    reason="CUTTLEDB_AUTH_PORT / CUTTLEDB_AUTH_TOKEN not set",
)
class TestAuth:
    def test_open_without_auth_rejected(self):
        with CuttleDB.connect(HOST, AUTH_PORT) as db:
            assert db.ping() == "PONG"  # PING always allowed
            with pytest.raises(CuttleDBError, match="auth required"):
                db.open()

    def test_open_with_auth_succeeds(self):
        with CuttleDB.connect(HOST, AUTH_PORT, auth=AUTH_TOKEN) as db:
            hid = db.open()
            assert isinstance(hid, int) and hid >= 0

    def test_wrong_token_raises_on_connect(self):
        with pytest.raises(CuttleDBError, match="auth failed"):
            CuttleDB.connect(HOST, AUTH_PORT, auth="wrong-token").close()

    def test_hello_indicates_auth_required(self):
        with CuttleDB.connect(HOST, AUTH_PORT) as db:
            assert "auth_required" in db.hello()
