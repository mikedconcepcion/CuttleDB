"""Smoke tests for the CuttleDB Python SDK: transactions (out of test_smoke.py since 1.1.0). Requires a
running server, as test_smoke.py says.
"""
from __future__ import annotations

import os
import socket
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


# ── v0.5 chunk 4: transactions ─────────────────────────────────────────

def test_tx_commit_persists(db):
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING), ("v", ColType.INT)])
    db.begin()
    db.insert(hid, tid, ["a", 10])
    db.insert(hid, tid, ["b", 20])
    n = db.commit()
    assert n == 2
    assert db.count(hid, tid) == 2
    assert db.sum(hid, tid, 1) == 30


def test_tx_rollback_reverts_inserts(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    db.insert(hid, tid, [100])               # pre-tx, stays
    db.begin()
    db.insert(hid, tid, [200])
    db.insert(hid, tid, [300])
    assert db.count(hid, tid) == 3
    n = db.rollback()
    assert n == 2
    assert db.count(hid, tid) == 1
    assert db.sum(hid, tid, 0) == 100


def test_tx_rollback_reverts_updates(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    db.insert_batch(hid, tid, [[10], [20], [30]])
    db.begin()
    db.update_where(hid, tid, 0, 999, 0, Op.GT, 5)  # set all to 999
    assert db.sum(hid, tid, 0) == 999 * 3
    db.rollback()
    assert db.sum(hid, tid, 0) == 60                # original sum


def test_tx_context_manager_commits(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    with db.transaction():
        db.insert(hid, tid, [1])
        db.insert(hid, tid, [2])
    assert db.count(hid, tid) == 2


def test_tx_context_manager_rolls_back(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    class _Bang(Exception): pass
    with pytest.raises(_Bang):
        with db.transaction():
            db.insert(hid, tid, [42])
            raise _Bang
    assert db.count(hid, tid) == 0


def test_tx_errors(db):
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])

    with pytest.raises(CuttleDBError, match="not in tx"):
        db.commit()
    with pytest.raises(CuttleDBError, match="not in tx"):
        db.rollback()

    db.begin()
    with pytest.raises(CuttleDBError, match="already in tx"):
        db.begin()

    # v0.8.0: DDL (CREATE/ALTER/INDEX) is now allowed inside a tx and is
    # reverted on rollback. (Pre-v0.8.0 this raised "ddl in tx".)
    db.insert(hid, tid, [1])
    t2 = db.create(hid, "t2", [("x", ColType.INT)])
    db.rollback()
    # the tx-created table must be gone after rollback
    with pytest.raises(CuttleDBError):
        db.sum(hid, t2, 0)


# ── v0.5.1: DELETE inside transactions ─────────────────────────────────

def test_tx_delete_rollback_restores_middle_row(db):
    """DELETE a middle row (forces swap-with-last), rollback. The
    deleted row and the swapped-in row must both end up at their
    original positions."""
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING), ("v", ColType.INT)])
    db.insert_batch(hid, tid, [
        ["alice", 10], ["bob", 20], ["carol", 30], ["dave", 40], ["eve", 50],
    ])
    db.begin()
    db.delete(hid, tid, 2)              # carol; eve swaps into pos 2
    assert db.count(hid, tid) == 4
    assert db.get(hid, tid, 2) == ["eve", "50"]
    db.rollback()
    assert db.count(hid, tid) == 5
    assert db.sum(hid, tid, 1) == 150
    assert db.get(hid, tid, 2) == ["carol", "30"]
    assert db.get(hid, tid, 4) == ["eve", "50"]


def test_tx_delw_rollback(db):
    """Bulk DELETE WHERE inside tx then rollback restores all rows."""
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    db.insert_batch(hid, tid, [[10], [20], [30], [40], [50]])
    db.begin()
    deleted = db.delete_where(hid, tid, 0, Op.GT, 15)   # deletes 4 rows
    assert deleted == 4
    assert db.count(hid, tid) == 1
    db.rollback()
    assert db.count(hid, tid) == 5
    assert db.sum(hid, tid, 0) == 150


def test_tx_delete_commit_persists(db):
    """COMMIT after DELETE: the row stays deleted."""
    hid = db.open()
    tid = db.create(hid, "t", [("v", ColType.INT)])
    db.insert_batch(hid, tid, [[10], [20], [30]])
    db.begin()
    db.delete(hid, tid, 1)
    db.commit()
    assert db.count(hid, tid) == 2
    assert db.sum(hid, tid, 0) == 40


def test_tx_delete_with_string_index(db):
    """DELETE rollback updates the string index correctly."""
    hid = db.open()
    tid = db.create(hid, "t", [("name", ColType.STRING)])
    db.insert_batch(hid, tid, [["alice"], ["bob"], ["carol"], ["dave"]])
    db.index(hid, tid, 0)
    assert db.find(hid, tid, 0, "carol") == [2]
    db.begin()
    db.delete(hid, tid, 2)              # delete carol
    assert db.find(hid, tid, 0, "carol") == []
    db.rollback()
    # After rollback, carol back at position 2.
    assert db.find(hid, tid, 0, "carol") == [2]
    assert db.find(hid, tid, 0, "dave")  == [3]
