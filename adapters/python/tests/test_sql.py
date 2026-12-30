"""SQL through the Python client (1.1.0): values beside the statement, and rows read back as Python values."""
from __future__ import annotations

import datetime as dt
import os
import socket
import pytest

from cuttledb import CuttleDB, CuttleDBError, SqlResult
from cuttledb._sql import _parse_sql, _sql_line

HOST = os.environ.get("CUTTLEDB_HOST", "127.0.0.1")
PORT = int(os.environ.get("CUTTLEDB_PORT", "7780"))


def _server_up() -> bool:
    try:
        socket.create_connection((HOST, PORT), timeout=0.5).close()
        return True
    except OSError:
        return False


needs_server = pytest.mark.skipif(not _server_up(), reason=f"CuttleDB server not reachable at {HOST}:{PORT}")

HARD = ["", " ", "plain", "a,b;c]d[e:f", "back\\slash", "\\N", "\\E", "\\", "line\nend\r\n", "\x1f", "it's \"quoted\"", "?1 $2 -- /* */",
        "'); DROP TABLE notes; --", "Zażółć gęślą 😀 日本", "]", "x]", "\t\x01\x7f"]


@pytest.fixture
def d():
    with CuttleDB.connect(HOST, PORT) as db:
        hid = db.open()
        db.sql(hid, "CREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT, body TEXT, stars REAL, at DATETIME)")
        db.sql(hid, "CREATE TABLE seen (id INTEGER PRIMARY KEY, title TEXT, body TEXT, v VECTOR(3))")
        yield db, hid
        db.close_handle(hid)            # the suites share one server and its 256 handles


def test_a_line():
    assert _sql_line(2, "SELECT ?\n", [None, True, -7, 0.5, "a\nb", [1, 2.5]]) == "SQL 2 SELECT ?\\n\x1fn\x1fi1\x1fi-7\x1ff0.5\x1fsa\\nb\x1fs[1.0,2.5]"
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError): _sql_line(0, "SELECT ?", [bad])
    with pytest.raises(TypeError): _sql_line(0, "SELECT ?", [b"bytes"])
    with pytest.raises(TypeError): _sql_line(0, "SELECT ?", "abc")


def test_answers_read():
    assert _parse_sql("3 17").changed == 3 and _parse_sql("3 17").last_id == 17
    r = _parse_sql("[a:0,b\\,c:2;1,\\N;\\N,x]y\\;]")
    assert (r.columns, r.types, r.rows) == (["a", "b,c"], [0, 2], [(1, None), (None, "x]y;")])
    with pytest.raises(CuttleDBError, match="broke off: sql: a text is too long"): _parse_sql("[a:2;x;\\Esql: a text is too long")
    with pytest.raises(CuttleDBError, match="not whole"): _parse_sql("[a:2;x\\n")


@needs_server
def test_write_and_read(d):
    db, hid = d
    r = db.sql(hid, "INSERT INTO notes (title, body, stars, at) VALUES (?, ?, ?, ?), ('b', NULL, 2, NULL)",
               ["a", "red fox", 4.5, dt.datetime(2026, 12, 30, 21, 5, 0, 250000)])
    assert (r.changed, r.last_id, r.rows, len(r)) == (2, 2, [], 0)
    r = db.sql(hid, "SELECT * FROM notes ORDER BY id")
    assert isinstance(r, SqlResult) and r.columns == ["id", "title", "body", "stars", "at"]
    assert r.rows == [(1, "a", "red fox", 4.5, "2026-12-30T21:05:00.250Z"), (2, "b", None, 2.0, None)]
    assert [type(x) for x in r[0]] == [int, str, str, float, str]
    assert [t for _, t in db.sql(hid, "SELECT id, title FROM notes ORDER BY id DESC")] == ["b", "a"]
    assert db.sql(hid, "SELECT COUNT(*) AS n, NULL AS x FROM notes").dicts() == [{"n": 2, "x": None}]
    assert db.sql(hid, "SELECT id FROM notes WHERE id > 9").first() is None
    aware = dt.datetime(2026, 12, 31, 5, 5, 0, 250000, tzinfo=dt.timezone(dt.timedelta(hours=8)))
    assert db.sql(hid, "SELECT id FROM notes WHERE at = ?", [aware]).rows == [(1,)]
    assert db.sql(hid, "UPDATE notes SET stars = stars + 1 WHERE stars < ?", [3]).changed == 1
    assert db.sql(hid, "DELETE FROM notes WHERE body IS NULL").changed == 1


@needs_server
def test_what_a_user_typed_stays_a_value(d):
    db, hid = d
    for i, s in enumerate(HARD, 1):
        db.sql(hid, "INSERT INTO notes (title, body) VALUES (?, ?)", [s, s])
        assert db.sql(hid, "SELECT id, title FROM notes WHERE body = ?", [s]).rows == [(i, s)]
    assert [t for t, in db.sql(hid, "SELECT title FROM notes ORDER BY id")] == HARD
    quoted = [db.sql(hid, "SELECT '%s' AS x" % s.replace("'", "''")).rows[0][0] for s in HARD]
    assert quoted == HARD


@needs_server
@pytest.mark.parametrize("v", [0, -1, 2 ** 53 - 1, 0.1, 1 / 3, 1e300, 5e-324, -2.5])
def test_numbers(d, v):
    db, hid = d
    got = db.sql(hid, "SELECT ? AS x", [v]).rows[0][0]
    assert got == v and type(got) is type(v)


@needs_server
def test_words_and_meaning(d):
    db, hid = d
    db.sql(hid, "INSERT INTO seen (title, body, v) VALUES ('fox', 'the red fox', '[1,0,0]'), ('sky', 'a red sky', '[0,1,0]'), ('sea', 'blue', '[0,0,1]')")
    r = db.sql(hid, "SELECT title, SCORE() AS s FROM seen WHERE body MATCH ? ORDER BY s DESC LIMIT 5", ["red fox"])
    assert [t for t, _ in r] == ["fox", "sky"] and r[0][1] > r[1][1] > 0
    r = db.sql(hid, "SELECT title, v FROM seen WHERE body MATCH 'red' ORDER BY v <=> ? LIMIT 1", [[0.1, 0.9, 0]])
    assert r.rows == [("sky", [0.0, 1.0, 0.0])]
    with pytest.raises(CuttleDBError, match="a vector needs a value: v"): db.sql(hid, "INSERT INTO seen (title) VALUES ('x')")


@needs_server
def test_refusals(d):
    db, hid = d
    with pytest.raises(CuttleDBError, match='sql: no such table, near "nowhere"'): db.sql(hid, "SELECT * FROM nowhere")
    with pytest.raises(CuttleDBError): db.sql(hid, "SELECT ?")
    db.sql(hid, "INSERT INTO notes (id) VALUES (7)")
    with pytest.raises(CuttleDBError): db.sql(hid, "INSERT INTO notes (id) VALUES (8), (7)")
    assert db.sql(hid, "SELECT id FROM notes").rows == [(7,)]


@needs_server
def test_many_and_a_refusal_among_them(d):
    db, hid = d
    ins = "INSERT INTO notes (id, title) VALUES (?, ?)"
    assert db.sql_many(hid, ins, ((i, f"t{i}") for i in range(1, 1201))) == 1200
    with pytest.raises(CuttleDBError): db.sql_many(hid, ins, [(2000, "x"), (5, "twice"), (2001, "y")])
    assert db.ping() == "PONG"                      # every answer was read: the next one is its own
    assert db.sql(hid, "SELECT COUNT(*) FROM notes WHERE id > 1200").rows == [(2,)]
    with pytest.raises(CuttleDBError): db.send_batch(["PING", "GET 250 0 0", "PING"])
    assert db.hello().startswith("cuttledb")


@needs_server
def test_the_older_transactions_after_sqls(d):
    """1.1.0's first builds answered a plain COMMIT as SQL's once SQL had ended a transaction, on any connection."""
    db, hid = d
    t = db.create(hid, "plain", [("x", 0)])
    for end in ("COMMIT", "ROLLBACK"):
        db.sql(hid, "BEGIN"); db.sql(hid, end)
        db.begin(); db.insert(hid, t, [1]); db.insert(hid, t, [2])
        assert db.commit() == 2
        db.begin(); db.insert(hid, t, [3])
        assert db.rollback() == 1


def test_transactions_and_a_long_answer(d):
    db, hid = d
    db.begin()
    db.sql_many(hid, "INSERT INTO notes (title) VALUES (?)", [["a"], ["b"]])
    assert db.sql(hid, "SELECT COUNT(*) FROM notes")[0] == (2,)
    db.rollback()
    assert db.sql(hid, "SELECT COUNT(*) FROM notes")[0] == (0,)
    s = "0123456789,;" * 80
    db.sql_many(hid, "INSERT INTO notes (title) VALUES (?)", [[s]] * 3000)
    r = db.sql(hid, "SELECT id, title FROM notes ORDER BY id")
    assert len(r) == 3000 and all(t == s for _, t in r) and r[-1][0] == 3000


@needs_server
def test_an_answer_that_breaks_off_says_why(d):
    db, hid = d
    for n in (30000, 30000, 40000): db.sql(hid, "INSERT INTO notes (title) VALUES (?)", ["x" * n])
    assert len(db.sql(hid, "SELECT title || title FROM notes WHERE id < 3")) == 2
    with pytest.raises(CuttleDBError, match="too long"): db.sql(hid, "SELECT title || title FROM notes")
    assert db.ping() == "PONG"
