"""CuttleDB Python SDK: how CSV and JSON are read and written, and which type a column of values gets. No server here:
``_files.py`` sends what comes out. adapters/formats.js does the same; adapters/tests/formats.json
holds both to it."""
from __future__ import annotations

import datetime as _dt
import json
import math
import re
import struct
from typing import Callable, Iterator, List, Optional, Sequence, Tuple

from ._sql import _esc

_INT = re.compile(r"0|-?[1-9][0-9]*").fullmatch             # no plus and no leading zero: those are codes, not amounts
_REAL = re.compile(r"-?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?").fullmatch
_DATE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]{1,9}))?)?"
                   r" ?(?:(Z)|([+-])([0-9]{2}):?([0-9]{2})?)?)?").fullmatch
_BIG = 1 << 53
_F32 = 3.4028234663852886e38


# ── CSV ─────────────────────────────────────────────────────────────────

def _delimiter(text: str) -> str:
    """A tab when the first line has one outside quotes, else the one of , ; | that it has most of."""
    line = re.sub(r'"[^"]*"?', "", text.lstrip("\r\n").split("\n", 1)[0])
    return "\t" if "\t" in line else max(",;|", key=line.count)


def _csv_rows(text: str, sep: str, null: str = "") -> Iterator[Tuple[int, List[Optional[str]]]]:
    """Each row with its line. An empty cell (or one that is ``null``) is None, a quoted empty one is ''."""
    if len(sep) != 1 or sep in '"\r\n': raise ValueError(f"no delimiter: {sep!r}")
    s = re.escape(sep)
    cell = re.compile(rf'(?:"([^"]*(?:""[^"]*)*)"|([^"{s}\r\n][^{s}\r\n]*)?)({s}|\r?\n|\r?\Z)').match
    pos, line, n = 0, 1, len(text)
    quoted = '"' in text
    while pos < n:
        end = text.find("\n", pos)
        if end < 0: end = n
        row = text[pos:end]
        start = line
        if not quoted or '"' not in row:
            if row.endswith("\r"): row = row[:-1]
            if "\r" in row:
                raise ValueError(f"line {line}: a carriage return alone: save the file with usual line ends")
            cells: List[Optional[str]] = [c if c and c != null else None for c in row.split(sep)]
            pos = end + 1
        else:
            cells = []
            while True:
                m = cell(text, pos)
                if m is None: raise ValueError(f"line {line}: " + _csv_wrong(text, pos))
                q, plain, stop = m.groups()
                if q is None: cells.append(plain if plain and plain != null else None)
                else: cells.append(q.replace('""', '"')); line += q.count("\n")
                pos = m.end()
                if stop != sep: break
        line += 1
        yield start, cells


def _csv_wrong(text: str, pos: int) -> str:
    if text[pos] != '"': return "a carriage return alone: save the file with usual line ends"
    if re.compile(r'"[^"]*(?:""[^"]*)*"').match(text, pos): return "a letter after the closing quote"
    return "a quote is opened and not closed"


def _csv_cell(sep: str, null: str) -> Callable[[object], str]:
    hard = re.compile(f'["\r\n{re.escape(sep)}]').search

    def cell(v: object) -> str:
        if v is None: return null
        if isinstance(v, list): v = json.dumps(v, separators=(",", ":"))
        elif not isinstance(v, str): return repr(v)
        return '"' + v.replace('"', '""') + '"' if not v or v == null or hard(v) else v
    return cell


# ── JSON ────────────────────────────────────────────────────────────────

def _no_constant(s: str): raise ValueError(f"{s} is no JSON number")


def _objects(text: str) -> Tuple[str, Callable]:
    """``("object", ...)`` for a list of objects or a single one, ``("line", ...)`` for an object a line."""
    def load(s: str, line: int = 0):
        try: return json.loads(s, parse_constant=_no_constant)
        except json.JSONDecodeError as e: raise ValueError(f"line {line or e.lineno}: not JSON: {e.msg}") from None
        except (ValueError, RecursionError) as e:
            raise ValueError((f"line {line}: " if line else "") + f"not JSON: {e}") from None

    first, _, rest = text.lstrip().partition("\n")
    if first.startswith("{") and rest.strip():
        try: json.loads(first)
        except ValueError: pass                                         # one object over several lines
        else: return "line", lambda: ((n, load(s, n)) for n, s in enumerate(text.split("\n"), 1) if s.strip())
    if not first: return "object", lambda: iter(())
    whole = load(text)
    if not isinstance(whole, list): whole = [whole]
    return "object", lambda: enumerate(whole, 1)


def _compact(v: object) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _dump_json(columns: Sequence[str], rows: Sequence[tuple], format: str) -> str:
    for i, c in enumerate(columns):
        if c in columns[:i]: raise ValueError(f"two columns are called {c}: name them with AS")
    lines = [json.dumps(dict(zip(columns, r)), ensure_ascii=False) for r in rows]
    if format == "jsonl": return "".join([s + "\n" for s in lines])
    return "[\n" + ",\n".join(lines) + "\n]\n" if lines else "[]\n"


# ── Types ───────────────────────────────────────────────────────────────

def _clean(raw: str, place: int) -> str:
    """A name a table takes: letters, digits and _, 63 at most."""
    s = re.sub(r"^[^A-Za-z0-9_]+|[^A-Za-z0-9_]+$", "", raw)
    return re.sub(r"[^A-Za-z0-9_]+", "_", s)[:63] or f"column_{place}"


def _date(s: str) -> Optional[str]:
    """A date, with or without a time, as the server reads it, in UTC; None when it is none, or finer than that."""
    m = _DATE(s)
    if m is None: return None
    y, mo, d, h, mi, sec, frac, _, sign, oh, om = m.groups()
    ms = ((frac or "") + "00")[:3] if not frac or len(frac) < 3 else frac[:3]
    if frac and frac[3:].strip("0"): return None
    try:
        t = _dt.datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(sec or 0), int(ms or 0) * 1000)
        if sign:
            off = int(oh) * 60 + int(om or 0)
            if off > 14 * 60 or int(om or 0) > 59: return None
            t -= _dt.timedelta(minutes=off if sign == "+" else -off)
    except (ValueError, OverflowError):
        return None
    return t.isoformat(timespec="milliseconds") + "Z"


def _is_real(s: str) -> bool:
    """A number a double holds as it is written: 17 digits at most."""
    if not _REAL(s): return False
    digits = re.split("[eE]", s)[0].lstrip("-")
    digits = digits.rstrip("0").replace(".", "") if "." in digits else digits
    return len(digits.lstrip("0")) <= 17 and math.isfinite(float(s))


def _numbers(v: object) -> bool:
    return type(v) is list and len(v) > 0 and all(type(x) in (int, float) and abs(x) <= _F32 for x in v)


def _held(x: float) -> bool:
    """Whether a 32-bit number holds x, as it is or in the digits it is written with."""
    f = struct.unpack("f", struct.pack("f", x))[0]
    return f == x or any(float("%.*g" % (k, f)) == x for k in (6, 7, 8, 9))


class _Column:
    """One column of a file, and what its values were so far."""
    __slots__ = ("raw", "json", "name", "type", "text", "kinds", "seen", "empty", "size", "held")

    def __init__(self, raw: str, json: bool = False):
        self.raw = raw; self.json = json; self.name = raw; self.type = ""
        self.text = False               # nothing but TEXT is left: no need to look further
        self.kinds: set = set()
        self.seen = self.empty = 0
        self.size = 0                   # of its lists; -1 when they differ
        self.held = True                # 32 bits are enough for each number of its lists

    def see(self, v: object) -> None:
        if v is None: return
        self.seen += 1
        if self.text: return
        if type(v) is str: kind = self._text(v)
        elif type(v) is bool: kind = "b"
        elif type(v) is int: kind = "i" if -_BIG < v < _BIG else "s"
        elif type(v) is float: kind = "f"
        else: kind = self._list(v)
        self.kinds.add(kind)
        if kind == "s": self.text = True

    def _text(self, s: str) -> str:
        if self.json: return "d" if _date(s) else "s"
        t = s.strip(" ")
        if _INT(t): return "i" if len(t) < 18 and -_BIG < int(t) < _BIG else "s"
        if _is_real(t): return "f"
        if _date(t): return "d"
        if t[:1] == "[" and t[-1:] == "]":
            try: return self._list(json.loads(t))
            except (ValueError, RecursionError): pass
        return "s"

    def _list(self, v: object) -> str:
        if not _numbers(v): return "s"
        n = len(v)                                                      # type: ignore[arg-type]
        self.size = n if self.size in (0, n) else -1
        if n < 16 and self.held: self.held = all(map(_held, v))         # type: ignore[arg-type]
        return "l"

    def guess(self) -> str:
        k = self.kinds
        if k and k <= {"i", "b"}: return "INTEGER"
        if k and k <= {"i", "f"}: return "REAL"
        if k == {"d"}: return "DATETIME"
        if k == {"l"} and self.size > 1 and self.held and not self.empty: return f"VECTOR({self.size})"
        return "TEXT"


_BASE = {"INTEGER": "i", "INT": "i", "BIGINT": "i", "SMALLINT": "i", "TINYINT": "i", "BOOLEAN": "i", "BOOL": "i",
         "REAL": "f", "FLOAT": "f", "DOUBLE": "f", "NUMERIC": "f", "DECIMAL": "f", "DATETIME": "d", "TIMESTAMP": "d",
         "TEXT": "s", "VARCHAR": "s", "CHAR": "s", "CHARACTER": "s", "STRING": "s", "VECTOR": "l"}


def _converter(type_: str) -> Callable[[object], str]:
    """From a cell or a JSON value to the value behind a statement, for a column of this type. ``ValueError`` when it
    does not fit."""
    m = re.match(r"\s*([A-Za-z]+)", type_)
    base = _BASE.get(m.group(1).upper()) if m else None
    if base is None: raise ValueError(f"no such type: {type_!r}")
    return {"i": _to_integer, "f": _to_real, "d": _to_date, "l": _to_vector, "s": _to_text}[base]


def _show(v: object) -> str:
    s = v if isinstance(v, str) else _compact(v)
    return repr(s if len(s) < 40 else s[:37] + "...")


def _to_text(v: object) -> str:
    if v is None: return "n"
    return "s" + _esc(v if type(v) is str else _compact(v))


def _to_integer(v: object) -> str:
    if v is None or v == "": return "n"
    if type(v) is str:
        t = v.strip(" ")
        if _INT(t) and len(t) < 18: v = int(t)
    elif type(v) is bool: return "i1" if v else "i0"
    elif type(v) is float and v.is_integer(): v = int(v)
    if type(v) is int and -_BIG < v < _BIG: return "i%d" % v
    raise ValueError(f"{_show(v)} is no whole number under 2^53")


def _to_real(v: object) -> str:
    if v is None or v == "": return "n"
    if type(v) is str and _REAL(v.strip(" ")): v = float(v)
    elif type(v) is int and abs(v) < 1 << 1000: v = float(v)
    if type(v) is float and math.isfinite(v): return "f" + repr(v)
    raise ValueError(f"{_show(v)} is no number")


def _to_date(v: object) -> str:
    if v is None or v == "": return "n"
    if type(v) is str:
        t = v.strip(" ")
        d = _date(t)
        if d: return "s" + d
        if _INT(t) and len(t) < 17: return "i" + t                      # milliseconds since 1970
    elif type(v) is int and abs(v) < _BIG: return "i%d" % v
    raise ValueError(f"{_show(v)} is no date like 2026-12-31 or 2026-12-31T23:59:59Z")


def _to_vector(v: object) -> str:
    if v is None or v == "": return "n"
    if type(v) is str:
        try: w = json.loads(v)
        except (ValueError, RecursionError): w = None
    else: w = v
    if _numbers(w): return "s[" + ",".join([repr(float(x)) for x in w]) + "]"       # type: ignore[union-attr]
    raise ValueError(f"{_show(v)} is no list of numbers")
