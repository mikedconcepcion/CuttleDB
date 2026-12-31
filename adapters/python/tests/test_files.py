"""CSV and JSON files through the Python client (1.1.0). adapters/tests/formats.json has what both clients must read
alike, worked out by hand; Python's own csv module judges the CSV reader."""
from __future__ import annotations

import csv
import io
import json
import os
import random
import socket
import subprocess
import sys

import pytest

from cuttledb import CuttleDB, CuttleDBError, _files
from cuttledb._formats import _csv_rows

HOST = os.environ.get("CUTTLEDB_HOST", "127.0.0.1")
PORT = int(os.environ.get("CUTTLEDB_PORT", "7780"))
HERE = os.path.dirname(os.path.abspath(__file__))
CASES = json.load(open(os.path.join(HERE, "..", "..", "tests", "formats.json"), encoding="utf-8"))
MANY = int(os.environ.get("CUTTLEDB_FILES_N", "1"))         # times the usual number of random files
HARD = ["", " ", "plain", "a,b;c]d[e:f", "back\\slash", "\\N", "\\E", "\\", "line\nend\r\n", "\x1f", 
        "it's \"quoted\"", '"', '""', "'); DROP TABLE t; --", "Zażółć gęślą 😀 日本", "]", "\t\x01\x7f", "42", "007", "null", "2026-12-31",
        "\ufeffx", "[1,2]", "true"]


def _server_up() -> bool:
    try:
        socket.create_connection((HOST, PORT), timeout=0.5).close()
        return True
    except OSError:
        return False


needs_server = pytest.mark.skipif(not _server_up(), reason=f"CuttleDB server not reachable at {HOST}:{PORT}")


@pytest.fixture
def d():
    with CuttleDB.connect(HOST, PORT, timeout=60) as db:
        hid = db.open()
        yield db, hid
        db.close_handle(hid)            # the suites share one server and its 256 handles


def _all(db, hid, table="t"):
    return [list(r) for r in db.sql(hid, f"SELECT * FROM {table}")]


def _tables(db, hid):
    return dict(db.sql(hid, "SHOW TABLES").rows)


@needs_server
@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_worked_out_by_hand(d, case):
    db, hid = d
    if "table" in case: db.sql(hid, case["table"])
    if "error" in case:
        with pytest.raises((ValueError, CuttleDBError)) as e:
            db.import_text(hid, "t", case["text"], case["format"], **case.get("options", {}))
        assert case["error"] in str(e.value)
        assert _tables(db, hid) == ({"t": 0} if "table" in case else {})
        db.sql(hid, "BEGIN"); db.sql(hid, "ROLLBACK")                   # no transaction was left open
        return
    n, made = db._import(hid, "t", case["text"], case["format"], **case.get("options", {}))
    assert made == case.get("create")
    assert _all(db, hid) == case["rows"] and n == len(case["rows"])


def _random_csv(r: random.Random, sep: str) -> str:
    parts = ["a", "b1", "", '"', '""', '"', sep, sep, "\n", "\n", "\r\n", " ", "é", "x y"]
    return "".join(r.choice(parts) for _ in range(r.randrange(1, 40)))


def test_csv_against_pythons_reader():
    r = random.Random(1)
    good = bad = 0
    for k in range(20000):
        sep = r.choice(",;\t|")
        text = _random_csv(r, sep)
        try: want = list(csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True))
        except csv.Error: want = None
        try: got = [[c or "" for c in cells] if cells != [None] else [] for _, cells in _csv_rows(text, sep)]
        except ValueError: got = None
        if want is not None: want = [x if x != [""] or '"' in text else [] for x in want]
        assert got == want, repr(text)
        good += want is not None; bad += want is None
    assert good > 5000 and bad > 2000, (good, bad)


def test_csv_from_pythons_writer():
    r = random.Random(2)
    for k in range(3000):
        rows = [[r.choice(HARD) for _ in range(3)] for _ in range(r.randrange(1, 6))]
        out = io.StringIO(newline="")
        csv.writer(out, delimiter=r.choice(",;\t|"), quoting=r.choice([csv.QUOTE_ALL, csv.QUOTE_MINIMAL]),
                   lineterminator=r.choice(["\n", "\r\n"])).writerows(rows)
        same = [s for s in ",;\t|" if [[c or "" for c in x] for _, x in _try(out.getvalue(), s)] == rows]
        sep = same[0]
        assert sep


def _try(text, sep):
    try: return list(_csv_rows(text, sep))
    except ValueError: return []


TYPES = ["INTEGER", "REAL", "TEXT", "DATETIME", "VECTOR(3)"]


def _value(r: random.Random, type_: str):
    if type_ != "VECTOR(3)" and r.random() < 0.15: return None
    if type_ == "INTEGER": return r.choice([0, -1, 7, 2**53 - 1, 1 - 2**53, r.randrange(-10**6, 10**6)])
    if type_ == "REAL": return r.choice([0.1, -2.5, 1e300, 5e-324, 3.0, r.random(), r.uniform(-1e9, 1e9)])
    if type_ == "TEXT": return r.choice(HARD)
    if type_ == "DATETIME":
        day = (r.choice([1, 1969, 2026, 9999]), r.randrange(1, 13), r.randrange(1, 29))
        clock = (r.randrange(24), r.randrange(60), r.randrange(60), r.randrange(1000))
        return "%04d-%02d-%02dT%02d:%02d:%02d.%03dZ" % (day + clock)
    return [r.choice([0.1, 1 / 3, 1e-7, 16777217.0, -5.0, r.random()]) for _ in range(3)]


@needs_server
@pytest.mark.parametrize("seed", range(8 * MANY))
def test_there_and_back(d, tmp_path, seed):
    db, hid = d
    r = random.Random(seed)
    types = [r.choice(TYPES) for _ in range(r.randrange(1, 7))]
    cols = ", ".join(f"c{i} {t}" for i, t in enumerate(types))
    for t in ("a", "b", "c", "e"): db.sql(hid, f"CREATE TABLE {t} ({cols})")
    rows = [[_value(r, t) for t in types] for _ in range(r.randrange(0, 60))]
    db.sql_many(hid, f"INSERT INTO a VALUES ({','.join('?' * len(types))})", rows)
    want = _all(db, hid, "a")
    null = {"null": r.choice(["", "NULL", "plain"])}
    for to, name, how in (("b", "x.csv", null), ("c", "x.json", {}), ("e", "x.jsonl", {})):
        assert db.export_file(hid, "a", tmp_path / name, **how) == len(rows)
        if len(rows): assert db.import_file(hid, to, tmp_path / name, **how) == len(rows)
        assert _all(db, hid, to) == want, name
    assert db.export_file(hid, "SELECT c0 FROM a LIMIT 3", tmp_path / "y.tsv") == min(3, len(rows))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.csv", "x.json", "x.jsonl", "y.tsv"]


@needs_server
def test_all_or_nothing_past_one_transaction(d, monkeypatch):
    db, hid = d
    monkeypatch.setattr(_files, "_STATEMENTS", 3)
    monkeypatch.setattr(_files, "_VALUES", 10)
    def text(**odd): return "id\n" + "".join(odd.get(f"line{i + 1}", str(i)) + "\n" for i in range(1, 100))
    how = {"types": {"id": "INTEGER PRIMARY KEY"}}
    assert db.import_text(hid, "t", text(), "csv", **how) == 99 and _tables(db, hid) == {"t": 99}
    with pytest.raises(CuttleDBError, match="^line 96: .*there already: id$"):
        db.import_text(hid, "u", text(line96="5"), "csv", **how)
    assert _tables(db, hid) == {"t": 99}
    db.sql(hid, "DELETE FROM t")
    with pytest.raises(CuttleDBError, match=r"^line 96: .*\(the first 90 rows are in\)$"):
        db.import_text(hid, "t", text(line96="5"), "csv")
    db.sql(hid, "DELETE FROM t")
    with pytest.raises(ValueError, match=r"^line 80, id: .*\(the first 60 rows are in\)$"):
        db.import_text(hid, "t", text(line80="x"), "csv")
    assert _tables(db, hid) == {"t": 60}


@needs_server
def test_the_longest_row(d):
    db, hid = d
    head = len(f'SQL {hid} INSERT INTO "t" ("a") VALUES (?)\x1fs')
    for n, ok in ((65533 - head, True), (65534 - head, False)):
        text = "a\nshort\n" + "é" * (n // 2) + "x" * (n % 2) + "\n"
        if ok: assert db.import_text(hid, "t", text, "csv") == 2
        else:
            with pytest.raises(ValueError, match="^line 3: longer than one command takes"):
                db.import_text(hid, "t", text, "csv")
        assert db.sql(hid, "SELECT COUNT(*) FROM t").first() == (2,)
        if ok: db.sql(hid, "DELETE FROM t"); db.import_text(hid, "t", "a\nx\ny\n", "csv")


@needs_server
def test_files_and_their_letters(d, tmp_path):
    db, hid = d
    p = tmp_path / "x.csv"
    p.write_bytes("a,b\n1,café\n".encode("cp1252"))
    with pytest.raises(ValueError, match="^line 2: not written in utf-8.*cp1252"): db.import_file(hid, "t", p)
    assert db.import_file(hid, "t", p, encoding="cp1252") == 1
    p.write_bytes("a\tb\n2\tnaïve\n".encode("utf-16"))
    assert db.import_file(hid, "t", str(p)) == 1 and _all(db, hid) == [[1, "café"], [2, "naïve"]]
    with pytest.raises(ValueError, match="which format"): db.import_file(hid, "t", tmp_path / "x.dat")
    db.export_file(hid, "t", p, encoding="utf-8-sig")
    assert p.read_bytes() == b"\xef\xbb\xbfa,b\n1,caf\xc3\xa9\n2,na\xc3\xafve\n"
    assert db.export_text(hid, "t", "jsonl") == '{"a": 1, "b": "café"}\n{"a": 2, "b": "naïve"}\n'
    assert db.export_text(hid, "SELECT a, a FROM t") == "a,a\n1,1\n2,2\n"
    with pytest.raises(ValueError, match="two columns are called a"): db.export_text(hid, "SELECT a, a FROM t", "json")
    db.sql(hid, "BEGIN")
    with pytest.raises(CuttleDBError, match="a transaction is open already"): db.import_text(hid, "t", "a\n1\n", "csv")
    db.sql(hid, "ROLLBACK")


@needs_server
def test_from_a_terminal(d, tmp_path):
    db, hid = d
    p = tmp_path / "my people.csv"
    p.write_text("id,name\n1,Ana\n2,Ben\n", encoding="utf-8")

    def run(*a):
        where = ["--host", HOST, "--port", str(PORT), "--db", str(hid)]
        env = {**os.environ, "PYTHONPATH": os.path.join(HERE, ".."), "PYTHONUTF8": "1"}
        r = subprocess.run([sys.executable, "-m", "cuttledb", *map(str, a), *where],
                           capture_output=True, text=True, encoding="utf-8", env=env)
        return r.returncode, r.stdout, r.stderr
    code, out, err = run("import", p, "--type", "id=INTEGER PRIMARY KEY")
    made = 'CREATE TABLE "my_people" ("id" INTEGER PRIMARY KEY, "name" TEXT);\nmy_people: 2 rows in '
    assert code == 0 and out.startswith(made), err
    code, out, err = run("import", p)
    assert code == 1 and "line 2: sql: a value that is there already: id" in err
    assert run("export", "my_people", tmp_path / "o.json")[0] == 0
    assert (tmp_path / "o.json").read_text() == '[\n{"id": 1, "name": "Ana"},\n{"id": 2, "name": "Ben"}\n]\n'
    assert run("export", "my_people", tmp_path / "o.json")[0] == 1
    assert run("export", "SELECT name FROM my_people WHERE id = 2", tmp_path / "o.csv")[0] == 0
    assert (tmp_path / "o.csv").read_text() == "name\nBen\n"
