"""CuttleDB Python SDK: CSV and JSON files, in and out (a part of ``CuttleDB``). docs/FILES.md says what is read how.
adapters/files.js is the same work in JavaScript: a change here is made there too."""
from __future__ import annotations

import os
import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from ._formats import _Column, _clean, _converter, _csv_cell, _csv_rows, _delimiter, _dump_json, _objects
from ._wire import CuttleDBError

_LINE = 65533               # the bytes one command line takes before its line end
_VALUES = 2730              # the values one statement takes
_STATEMENTS = 2000          # one transaction holds 2,048
_FORMATS = {".csv": "csv", ".tsv": "csv", ".txt": "csv", ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl"}


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _format_of(path: str, format: Optional[str]) -> str:
    f = format or _FORMATS.get(os.path.splitext(path)[1].lower())
    if f not in ("csv", "json", "jsonl"):
        raise ValueError(f"which format is {path}? Say format='csv', 'json' or 'jsonl'")
    return f


def _decode(data: bytes, encoding: str) -> str:
    if encoding == "utf-8":
        encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        return data.decode(encoding)
    except UnicodeDecodeError as e:
        raise ValueError(f"line {data.count(10, 0, e.start) + 1}: not written in {encoding.replace('-sig', '')}; "
                         "a file from an older Excel is often encoding='cp1252'") from None


class _Files:
    """``CuttleDB``'s files: mixed into the client, which gives ``send`` and ``sql``."""

    def import_file(self, hid: int, table: str, path: str, *, format: Optional[str] = None, encoding: str = "utf-8",
                    delimiter: Optional[str] = None, **how) -> int:
        """Load a CSV or JSON file into ``table``: how many rows went in.

        A table that is not there is made, each column's type taken from all of its values. All of the
        file goes in or, when a line is refused, nothing (see docs/FILES.md for files of many hundred
        thousand rows). The format follows the name: ``.csv``, ``.tsv``, ``.txt``, ``.json``, ``.jsonl``.
        The options are those of ``import_text``. Raises ``ValueError`` for what is wrong in the file and
        ``CuttleDBError`` for what the server refuses, both with the line."""
        return self._import_file(hid, table, path, format, encoding, delimiter, **how)[0]

    def _import_file(self, hid, table, path, format, encoding, delimiter, **how) -> Tuple[int, Optional[str]]:
        path = os.fspath(path)
        f = _format_of(path, format)
        if delimiter is None and path.lower().endswith(".tsv"): delimiter = "\t"
        with open(path, "rb") as h: data = h.read()
        return self._import(hid, table, _decode(data, encoding), f, delimiter=delimiter, **how)

    def import_text(self, hid: int, table: str, text: str, format: str, *, types: Optional[Dict[str, str]] = None,
                    only: Optional[Sequence[str]] = None, columns: Optional[Sequence[str]] = None,
                    delimiter: Optional[str] = None, null: str = "") -> int:
        """Load CSV or JSON from a string. ``format`` is ``"csv"``, ``"json"`` or ``"jsonl"``.

        ``types``: a column's SQL type where the guess would be wrong, ``{"zip": "TEXT", "id": "INTEGER PRIMARY KEY"}``.
        ``only``: take these columns and leave the others. For CSV: ``columns`` names the columns of a file without a
        header line, ``delimiter`` is seen from the header when not given, ``null`` is a text that stands for no value,
        beside the empty cell."""
        return self._import(hid, table, text, format, types=types, only=only, columns=columns, delimiter=delimiter,
                            null=null)[0]

    def _import(self, hid, table, text, format, *, types=None, only=None, columns=None, delimiter=None,
                null="") -> Tuple[int, Optional[str]]:
        """How many rows, and the CREATE TABLE when one was made."""
        if format not in ("csv", "json", "jsonl"): raise ValueError(f"no such format: {format!r} (csv, json or jsonl)")
        if text.startswith("\ufeff"): text = text[1:]
        there = self._columns_of(hid, table)
        if there is not None and types: raise ValueError(f"the table {table} is there: its columns have their types")
        guess = there is None
        if format == "csv":
            sep = delimiter or _delimiter(text)
            rows: Callable = lambda: _csv_rows(text, sep, null)
            raw, rows = _headed(rows, columns)
            cols = [_Column(n) for n in raw]
            where = "line"
        else:
            where, objects = _objects(text)
            cols, keys = [], {}
            total = 0
            for n, o in objects():
                total += 1
                if type(o) is not dict: raise ValueError(f"{where} {n}: not an object")
                for k, v in o.items():
                    if k not in keys: keys[k] = len(cols); cols.append(_Column(k, True))
                    if guess: cols[keys[k]].see(v)
            for c in cols: c.empty = total - c.seen
            order = list(keys)
            rows = lambda: ((n, [o.get(k) for k in order]) for n, o in objects())
        if not cols: raise ValueError("no columns: the file is empty")
        take = _name(cols, there, only, table)
        if guess and format == "csv":
            kept = [cols[i] for i in take]
            whole = len(take) == len(cols)
            for n, cells in rows():
                for c, v in zip(kept, cells if whole else [cells[i] for i in take]):
                    if v: c.text or c.see(v)
                    else: c.empty += 1
        made = None
        kinds: List[str] = []
        if guess:
            asked = {k.lower(): v for k, v in (types or {}).items()}
            for i in take:
                c = cols[i]
                t = asked.pop(c.raw.lower(), None)
                t = asked.pop(c.name.lower(), t)
                c.type = t or c.guess()
            if asked: raise ValueError(f"no column {next(iter(asked))} to give a type")
            made = f"CREATE TABLE {_q(table)} (" + ", ".join(f"{_q(cols[i].name)} {cols[i].type}" for i in take) + ")"
            kinds = [cols[i].type for i in take]
        else:
            kinds = [there[cols[i].name] for i in take]
        if len(take) > 32: raise ValueError(f"{len(take)} columns: a table has 32 at most. only=[...] picks some")
        names = [cols[i].name for i in take]
        whole = len(take) == len(cols)
        picked = rows if whole else (lambda: ((n, [cells[i] for i in take]) for n, cells in rows()))
        done = self._put(hid, table, names, [_converter(k) for k in kinds], picked, where, made)
        return done, made

    def _columns_of(self, hid: int, table: str) -> Optional[Dict[str, str]]:
        try:
            r = self.sql(hid, f"SELECT * FROM {_q(table)} LIMIT 0")     # type: ignore[attr-defined]
        except CuttleDBError as e:
            if "no such table" in str(e): return None
            raise
        return {n: ("INTEGER", "REAL", "TEXT", "VECTOR", "DATETIME")[t] for n, t in zip(r.columns, r.types)}

    def _put(self, hid, table, names, convert, rows, where, made) -> int:
        """All rows, in statements packed full and as few transactions as hold them: one, for most files."""
        send = self.send                                                # type: ignore[attr-defined]
        head = f"SQL {int(hid)} INSERT INTO {_q(table)} ({', '.join(map(_q, names))}) VALUES "
        one = "(" + ",".join("?" * len(names)) + ")"
        most = _VALUES // len(names)
        room = _LINE + 1 - len(head.encode())
        batch: List[str] = []
        lines: List[int] = []
        size = done = put = statements = 0

        def flush() -> None:
            nonlocal batch, lines, size, done, put, statements
            if not batch: return
            if statements == _STATEMENTS:
                send(f"SQL {hid} COMMIT"); done = put
                send(f"SQL {hid} BEGIN"); statements = 0
            try:
                send(head + ",".join([one] * len(batch)) + "\x1f" + "\x1f".join(batch))
            except CuttleDBError as e:                                  # which row was it? one at a time says it
                for n, row in zip(lines, batch):
                    try: send(head + one + "\x1f" + row)
                    except CuttleDBError as e1: raise CuttleDBError(f"{where} {n}: {e1}") from None
                raise e
            put += len(batch); statements += 1
            batch = []; lines = []; size = 0

        send(f"SQL {hid} BEGIN")
        try:
            if made: send(f"SQL {hid} {made}")
            for n, cells in rows():
                try:
                    row = "\x1f".join([f(v) for f, v in zip(convert, cells)])
                    more = (len(row) if row.isascii() else len(row.encode())) + len(one) + 2
                except UnicodeEncodeError:
                    raise ValueError(f"{where} {n}: half a character (a lone surrogate)") from None
                except ValueError as e:
                    raise ValueError(f"{where} {n}, {_first_bad(names, convert, cells)}: {e}") from None
                if more > room: raise ValueError(f"{where} {n}: longer than one command takes ({_LINE:,} bytes)")
                if size + more > room or len(batch) == most: flush()
                batch.append(row); lines.append(n); size += more
            flush()
            send(f"SQL {hid} COMMIT")
        except (ValueError, CuttleDBError) as e:
            self._take_back(hid, table, made and done)
            if done and not made: raise (ValueError if isinstance(e, ValueError) else CuttleDBError)(
                    f"{e} (the first {done:,} rows are in)") from None
            raise
        except BaseException:                                           # stopped in the middle of an answer
            self.close()                                                # type: ignore[attr-defined]
            raise
        return put

    def _take_back(self, hid: int, table: str, drop) -> None:
        for s in ["ROLLBACK"] + ([f"DROP TABLE {_q(table)}"] if drop else []):
            try: self.send(f"SQL {hid} {s}")                            # type: ignore[attr-defined]
            except (CuttleDBError, OSError): pass

    def export_file(self, hid: int, what: str, path: str, *, format: Optional[str] = None, encoding: str = "utf-8",
                    delimiter: Optional[str] = None, null: str = "") -> int:
        """Write a table, or the answer of a ``SELECT``, to a file: how many rows. The format follows the name, as in
        ``import_file``. A file of that name is replaced once the new one is whole.
        For Excel, ``encoding="utf-8-sig"``."""
        path = os.fspath(path)
        f = _format_of(path, format)
        if delimiter is None and path.lower().endswith(".tsv"): delimiter = "\t"
        text, n = self._export(hid, what, f, delimiter or ",", null)
        part = path + ".part"
        with open(part, "w", encoding=encoding, newline="") as h: h.write(text)
        os.replace(part, path)
        return n

    def export_text(self, hid: int, what: str, format: str = "csv", *, delimiter: str = ",", null: str = "") -> str:
        """A table, or the answer of a ``SELECT``, as CSV or JSON in one string."""
        return self._export(hid, what, format, delimiter, null)[0]

    def _export(self, hid, what, format, delimiter, null) -> Tuple[str, int]:
        if format not in ("csv", "json", "jsonl"): raise ValueError(f"no such format: {format!r} (csv, json or jsonl)")
        ask = what if re.match(r"\s*select\b", what, re.I) else f"SELECT * FROM {_q(what)}"
        r = self.sql(hid, ask)                                          # type: ignore[attr-defined]
        if format != "csv": return _dump_json(r.columns, r.rows, format), len(r.rows)
        cell = _csv_cell(delimiter, null)
        out = [delimiter.join([cell(c) for c in row]) for row in [r.columns] + r.rows]
        return "\n".join(out) + "\n", len(r.rows)


def _headed(rows: Callable, columns: Optional[Sequence[str]]) -> Tuple[List[str], Callable]:
    """The names of the columns, and the rows without the header and the blank lines, each as long as the header."""
    first = 0
    if columns is None:
        for n, cells in rows():
            if cells != [None]: first = n; names = [c or "" for c in cells]; break
        else: return [], rows
    else: names = list(columns)
    width = len(names)

    def body():
        for n, cells in rows():
            if n <= first: continue
            if len(cells) == width: yield n, cells
            elif cells != [None]: raise ValueError(f"line {n}: {len(cells)} values for {width} columns")
    return names, body


def _name(cols: List[_Column], there: Optional[Dict[str, str]], only: Optional[Sequence[str]], table: str) -> List[int]:
    """Gives each column its name in the table; the places of the columns to take."""
    want = None if only is None else {o.lower(): o for o in only}
    have = None if there is None else {n.lower(): n for n in there}
    used: set = set()
    take = []
    for i, c in enumerate(cols):
        name = _clean(c.raw, i + 1)
        if want is not None:
            hit = [want.pop(k) for k in {c.raw.lower(), name.lower()} if k in want]
            if not hit: continue
        if have is not None:
            real = have.get(c.raw.strip().lower()) or have.get(name.lower())
            if real is None:
                has = ", ".join(there or [])
                raise ValueError(f"the table {table} has no column {c.raw or name} (it has {has})")
            if real in used: raise ValueError(f"two columns of the file go to {real}")
            name = real
        else:
            base, k = name, 1
            while name.lower() in used: k += 1; name = f"{base[:60]}_{k}"
        used.add(name if have is not None else name.lower())
        c.name = name
        take.append(i)
    if want: raise ValueError(f"the file has no column {next(iter(want.values()))}")
    return take


def _first_bad(names, convert, cells) -> str:
    for name, f, v in zip(names, convert, cells):
        try: f(v)
        except ValueError: return name
    return "?"
