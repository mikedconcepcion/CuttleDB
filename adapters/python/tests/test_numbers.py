"""Numbers go to the server as they are and come back as they were (1.1.0, differences 72 to 74)."""
from __future__ import annotations

import os
import socket
import pytest

from cuttledb import CuttleDB, CuttleDBError, Column, ColType, Op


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
def t():
    with CuttleDB.connect(HOST, PORT) as db:
        hid = db.open()
        tid = db.create(hid, "prices", [
            Column("price", int(ColType.FLOAT)),
            Column("n",     int(ColType.INT)),
            Column("name",  int(ColType.STRING)),
        ])
        for row in ([2.75, 1, "a"], [2.25, 2, "b"], [2, 3, "c"], [-0.5, 3000000000, "d"]):
            db.insert(hid, tid, row)
        yield db, hid, tid
        db.close_handle(hid)            # the suites share one server and its 256 handles


def _prices(db, hid, tid):
    return [db.get(hid, tid, i)[0] for i in range(db.count(hid, tid))]


def test_fractions_and_large_numbers_round_trip(t):
    db, hid, tid = t
    assert _prices(db, hid, tid) == ["2.75", "2.25", "2", "-0.5"]
    assert db.get(hid, tid, 3)[1] == "3000000000"
    assert db.sum(hid, tid, 0) == 6.5
    assert db.min(hid, tid, 0) == -0.5
    assert db.max(hid, tid, 0) == 2.75


@pytest.mark.parametrize("v", [0.1, 1 / 3, 1e-7, 123456.789012345, 1e300, 5e-324, 9007199254740991])
def test_a_double_comes_back_the_same(t, v):
    db, hid, tid = t
    db.update_row(hid, tid, 0, 0, v)
    assert float(db.get(hid, tid, 0)[0]) == v


def test_update_row_keeps_the_fraction(t):
    db, hid, tid = t
    assert db.update_row(hid, tid, 2, 0, 9.99) == 1
    assert _prices(db, hid, tid)[2] == "9.99"


def test_limits_keep_the_fraction(t):
    db, hid, tid = t
    assert db.fcount_gt(hid, tid, 0, 2.5) == 1
    assert db.update_where(hid, tid, 0, 3.125, 0, Op.EQ, 2.25) == 1
    assert _prices(db, hid, tid) == ["2.75", "3.125", "2", "-0.5"]
    assert db.update_where_str(hid, tid, 2, "over", 0, Op.GT, 2.8) == 1
    assert db.get(hid, tid, 1)[2] == "over"
    assert db.delete_where(hid, tid, 0, Op.LT, -0.25) == 1
    assert db.count(hid, tid) == 3


def test_having_keeps_the_fraction(t):
    db, hid, tid = t
    groups = dict(db.group_by(hid, tid, 2, agg="sum", agg_col=0, having=(Op.GT, 2.25)))
    assert groups == {"a": 2.75}


def test_what_is_no_number_is_refused(t):
    db, hid, tid = t
    for row in (["abc", 1, "x"], [1, 2.5, "x"], ["nan", 1, "x"], [1, "0x10", "x"]):
        with pytest.raises(CuttleDBError, match="bad number"):
            db.insert(hid, tid, row)
    assert db.count(hid, tid) == 4


@pytest.mark.parametrize("v", [float("nan"), float("inf")])
def test_the_client_refuses_what_is_not_finite(t, v):
    db, hid, tid = t
    with pytest.raises(ValueError):
        db.update_row(hid, tid, 0, 0, v)
    assert _prices(db, hid, tid)[0] == "2.75"
