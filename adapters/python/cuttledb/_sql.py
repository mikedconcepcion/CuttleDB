"""CuttleDB Python SDK: SQL (a part of ``CuttleDB``). PROTOCOL.md has the command, docs/SQL.md what it understands."""
from __future__ import annotations

import datetime as _dt
import math
import numbers
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from ._wire import CuttleDBError


class SqlResult:
    """What a statement answered.

    A ``SELECT``: ``rows``, a list of tuples, under the names in ``columns``. The result itself can be
    looped over, counted with ``len`` and indexed, a row at a time. Anything else has no rows:
    ``changed`` is how many rows it inserted, updated or deleted, ``last_id`` the last id an
    ``INSERT`` gave (0 when the table has no ``INTEGER PRIMARY KEY``)."""

    __slots__ = ("columns", "types", "rows", "changed", "last_id")

    def __init__(self, columns: List[str], types: List[int], rows: List[tuple], changed: int = 0, last_id: int = 0):
        self.columns = columns
        self.types = types              # ColType's numbers; 5 for a column that is NULL alone
        self.rows = rows
        self.changed = changed
        self.last_id = last_id

    def dicts(self) -> List[Dict[str, object]]:
        """The rows as dicts. Of two columns with one name the later stays: name them with ``AS``."""
        return [dict(zip(self.columns, r)) for r in self.rows]

    def first(self) -> Optional[tuple]:
        """The first row, or ``None``."""
        return self.rows[0] if self.rows else None

    def __iter__(self) -> Iterator[tuple]: return iter(self.rows)
    def __len__(self) -> int: return len(self.rows)
    def __getitem__(self, i): return self.rows[i]

    def __repr__(self) -> str:
        if self.columns: return f"<SqlResult: {len(self.rows)} rows of {', '.join(self.columns)}>"
        return f"<SqlResult: {self.changed} changed, last id {self.last_id}>"


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\x1f", "\\s")


def _sql_value(v: object) -> str:
    """One value behind the statement: its kind's letter, then the value. It is never read as SQL."""
    if v is None: return "n"
    if isinstance(v, str): return "s" + _esc(v)
    if isinstance(v, numbers.Integral): return "i%d" % int(v)           # True and False go as 1 and 0
    if isinstance(v, numbers.Real):
        f = float(v)
        if not math.isfinite(f): raise ValueError(f"not a finite number: {v!r}")
        return "f" + repr(f)
    if isinstance(v, _dt.datetime):                                     # as INSERT takes one; naive is UTC
        if v.tzinfo is not None: v = v.astimezone(_dt.timezone.utc)
        return "s" + v.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (v.microsecond // 1000)
    if hasattr(v, "tolist"): v = v.tolist()                             # a numpy array
    if isinstance(v, (list, tuple)):                                    # a vector
        return "s[" + ",".join(repr(float(x)) for x in v) + "]"
    raise TypeError(f"no SQL value: {type(v).__name__} (None, bool, int, float, str, datetime or a list of numbers)")


def _sql_line(hid: int, statement: str, values: Sequence[object]) -> str:
    if isinstance(values, (str, bytes)): raise TypeError("values is a list or a tuple: one text alone is [text]")
    return "\x1f".join([f"SQL {int(hid)} {_esc(statement)}"] + [_sql_value(v) for v in values])


def _cell(s: str, type: int) -> object:
    if type == 0: return int(s)
    if type == 1: return float(s)
    if type == 3: return [float(x) for x in s.split("|")]
    return s


def _parse_sql(body: str) -> SqlResult:
    """``[name:type,...;v,...;...]`` or ``<changed> <last id>``. NULL is ``\\N``; ``\\E`` ends an answer that
    the server had to break off, and the reason follows it."""
    if not body.startswith("["):
        changed, _, last = body.partition(" ")
        return SqlResult([], [], [], int(changed), int(last or 0))
    if "\\" not in body and body.endswith("]"):                         # nothing escaped: the plain splits are exact
        rows: List[List[Optional[str]]] = [r.split(",") for r in body[1:-1].split(";")]     # type: ignore[misc]
    else:
        rows = _walk(body)
    columns, types = [], []
    for h in rows[0]:
        name, _, t = (h or "").rpartition(":")
        columns.append(name); types.append(int(t))
    out = [tuple(None if v is None else v if t == 2 else _cell(v, t) for v, t in zip(r, types)) for r in rows[1:]]
    return SqlResult(columns, types, out)


def _walk(body: str) -> List[List[Optional[str]]]:
    """The rows of a body with escapes in it."""
    rows: List[List[Optional[str]]] = []
    row: List[Optional[str]] = []
    cur: List[str] = []
    null = False
    i, n = 1, len(body)
    while i < n:
        j = i
        while j < n and body[j] not in "\\,;]": j += 1
        cur.append(body[i:j])
        if j >= n: break
        c = body[j]
        if c == "\\":
            e = body[j + 1:j + 2]
            if e == "E": raise CuttleDBError("the answer broke off: " + body[j + 2:])
            if e == "N": null = True
            else: cur.append({"n": "\n", "r": "\r"}.get(e, e))
            i = j + 2
            continue
        if c == "]" and j < n - 1:                                      # one inside a text
            cur.append(c); i = j + 1
            continue
        row.append(None if null else "".join(cur)); cur = []; null = False
        if c != ",": rows.append(row); row = []
        if c == "]": return rows
        i = j + 1
    raise CuttleDBError("the answer is not whole")


class _Sql:
    """``CuttleDB``'s SQL: mixed into the client, which gives ``send`` and ``send_batch``."""

    def sql(self, hid: int, statement: str, values: Sequence[object] = ()) -> SqlResult:
        """Run one SQL statement in the database ``hid``.

        Values stand as ``?`` (or ``?1``, ``$1``) in the text and are sent beside it, so what a user
        typed is never read as SQL::

            db.sql(hid, "INSERT INTO notes (title, body) VALUES (?, ?)", [title, body])
            for id, title in db.sql(hid, "SELECT id, title FROM notes WHERE body MATCH ?", [words]):
                ...

        A list of numbers (or a numpy array) is a vector, a ``datetime`` a DATETIME, ``None`` is NULL.
        Raises ``CuttleDBError`` with the server's reason; a refused statement has changed nothing."""
        return _parse_sql(self.send(_sql_line(hid, statement, values)))     # type: ignore[attr-defined]

    def sql_many(self, hid: int, statement: str, rows: Iterable[Sequence[object]]) -> int:
        """The same statement once for each of ``rows``, sent together: how many rows were changed in all.

        Each one stands for itself: when some are refused, the others are done all the same and the
        first refusal is raised. Between ``begin()`` and ``rollback()`` they are taken back together."""
        lines = [_sql_line(hid, statement, r) for r in rows]
        done = 0
        for k in range(0, len(lines), 500):
            done += sum(_parse_sql(b).changed for b in self.send_batch(lines[k:k + 500]))     # type: ignore[attr-defined]
        return done
