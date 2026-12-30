"""CuttleDB Python SDK: the wire's types, encoders and parsers (out of ``__init__.py`` since 1.1.0;
re-exported there under their old names)."""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum
from typing import Iterable, List, Tuple, Union


class CuttleDBError(RuntimeError):
    """Raised when the server returns ``-ERR …`` or a protocol violation occurs."""


class ColType(IntEnum):
    INT      = 0
    FLOAT    = 1
    STRING   = 2
    VEC      = 3  # use Column.vec(name, dim) helper, or 3-tuple (name, VEC, dim)
    DATETIME = 4  # int64 epoch ms UTC. INSERT/predicate accept ISO 8601 string
                  # ("2026-05-25T14:30:00Z") OR raw epoch ms. GET returns ISO 8601.
                  # Use datetime_to_epoch_ms / epoch_ms_to_datetime helpers below.


def datetime_to_epoch_ms(dt) -> int:
    """Convert a Python datetime.datetime to int64 epoch milliseconds.

    Naive datetimes are assumed UTC (no tz conversion). Aware datetimes
    are converted via their tzinfo. Use this when handing off datetime
    objects to CuttleDB INSERT / UPDATE / WHERE values.
    """
    import datetime as _dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_dt.timezone.utc)
    return int(dt.timestamp() * 1000)


def epoch_ms_to_datetime(ms: int):
    """Convert int64 epoch milliseconds back to a UTC datetime.datetime.

    CuttleDB stores DATETIME as UTC; this returns a tz-aware UTC datetime.
    For local time, call .astimezone() on the result.
    """
    import datetime as _dt
    return _dt.datetime.fromtimestamp(ms / 1000.0, tz=_dt.timezone.utc)


class Op(IntEnum):
    """Predicate comparison operators for fcount_gt / select_gt / update_where /
    delete_where. Numeric values are stable wire-protocol contracts."""
    GT = 0
    LT = 1
    EQ = 2


# ── Column spec helpers ──────────────────────────────────────────────────

ColumnSpec = Union[
    Tuple[str, int],        # (name, type)
    Tuple[str, int, int],   # (name, VEC, dim)
    "Column",
]


@dataclass(frozen=True)
class Column:
    name: str
    type: int                              # ColType value
    dim: int = 0                           # only meaningful for VEC
    max_bytes: int = 0                     # STR body-discipline: 0 = unlimited
    prefixes: Tuple[str, ...] = ()         # STR body-discipline: () = no prefix check

    @classmethod
    def vec(cls, name: str, dim: int) -> "Column":
        return cls(name=name, type=int(ColType.VEC), dim=dim)

    def encode(self) -> str:
        if self.type == int(ColType.VEC):
            return f"{self.name}:3:{self.dim}"
        spec = f"{self.name}:{self.type}"
        if self.max_bytes > 0:
            spec += f":MAX={self.max_bytes}"
        if self.prefixes:
            spec += ":PREFIX=" + "|".join(self.prefixes)
        return spec


def _encode_columns(cols: Iterable[ColumnSpec]) -> str:
    parts: List[str] = []
    for c in cols:
        if isinstance(c, Column):
            parts.append(c.encode())
        elif len(c) == 2:
            name, ty = c
            parts.append(f"{name}:{int(ty)}")
        elif len(c) == 3:
            name, ty, dim = c
            if int(ty) != int(ColType.VEC):
                raise ValueError(f"3-tuple column spec is for VEC only: {c!r}")
            parts.append(f"{name}:3:{int(dim)}")
        else:
            raise ValueError(f"bad column spec: {c!r}")
    return ",".join(parts)


def _encode_value(v: object) -> str:
    """Encode a single column value for the wire protocol.

    - lists/tuples → pipe-separated (vector columns)
    - strings → backslash-escape ``\\``, ``,``, ``\\r``, ``\\n`` so the wire
      parser can recover the original bytes (v0.5.2 protocol extension)
    - everything else → ``str()`` (numerics have no special chars)
    """
    if isinstance(v, (list, tuple)):
        return "|".join(str(x) for x in v)
    s = str(v)
    # Order matters — escape backslash first or we'd double-escape later replacements.
    s = s.replace("\\", "\\\\")
    s = s.replace(",",  "\\,")
    s = s.replace("\r", "\\r")
    s = s.replace("\n", "\\n")
    return s


def _encode_number(v: object) -> str:
    """A number for a command's value or limit, as it is: a fraction stays a
    fraction. ``bool`` goes as 0 or 1; what is no finite number raises
    ``ValueError`` here, before anything is sent."""
    if isinstance(v, bool):
        return str(int(v))
    if not math.isfinite(float(v)):     # type: ignore[arg-type]
        raise ValueError(f"not a finite number: {v!r}")
    return str(v).strip()


def _split_wire_row(s: str) -> List[str]:
    """Split a wire row on bare commas, honoring backslash escapes for
    string columns. Inverse of the server's wire_str_encode."""
    out: List[str] = []
    cur: List[str] = []
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n:
            esc = s[i + 1]
            if   esc == "r": cur.append("\r")
            elif esc == "n": cur.append("\n")
            else:            cur.append(esc)   # literal: comma, backslash, etc.
            i += 2
        elif c == ",":
            out.append("".join(cur))
            cur = []
            i += 1
        else:
            cur.append(c)
            i += 1
    out.append("".join(cur))
    return out


def _parse_gb_component(s: str, i: int) -> Tuple[object, int, str]:
    """Parse one GROUPBY key component starting at index ``i``.

    Returns ``(value, next_index, terminator)`` where ``terminator`` is
    ``"|"`` (another key component follows), ``":"`` (key ends, value
    follows), or ``""`` (end of string). Quoted components decode to
    ``str``; bare components decode to ``int`` then ``float`` then ``str``.
    """
    if i < len(s) and s[i] == '"':
        end = s.find('"', i + 1)
        if end < 0:
            return s[i + 1:], len(s), ""
        comp: object = s[i + 1:end]
        nxt = end + 1
        term = s[nxt] if nxt < len(s) else ""
        return comp, nxt + 1, term
    j = i
    while j < len(s) and s[j] not in "|:":
        j += 1
    raw = s[i:j]
    try:
        comp = int(raw)
    except ValueError:
        try:
            comp = float(raw)
        except ValueError:
            comp = raw
    term = s[j] if j < len(s) else ""
    return comp, j + 1, term


# ── Event model ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Event:
    """Push event sent by the server in response to a SUB on a table.

    Wire format: ``>EVT <hid> <tid> <row_id> <op>``.
    """
    hid: int
    tid: int
    row_id: int
    op: str  # "INS", "DEL", "UPD"


# ── Response parsers ────────────────────────────────────────────────────

def _parse_kv(line: str) -> dict:
    """Parse a space-separated ``key=value`` line into a dict (values left as strings)."""
    out: dict = {}
    for tok in line.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            out[k] = v
    return out


def _parse_event(line: str) -> Event:
    # Format: ">EVT <hid> <tid> <row_id> <op>"
    parts = line.split()
    if len(parts) < 5:
        raise CuttleDBError(f"malformed event: {line!r}")
    return Event(hid=int(parts[1]), tid=int(parts[2]), row_id=int(parts[3]), op=parts[4])


def _split_wire_rows(s: str) -> List[str]:
    """Split a rowlist body on bare ``;``, honoring ``\\;`` escapes.

    Mirror of the server's ``wire_str_encode``: STRING values containing
    a literal semicolon are emitted as ``\\;`` so they don't terminate
    the row early. Naive ``s.split(";")`` would split inside them.
    """
    out: List[str] = []
    cur: List[str] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n:
            cur.append(c); cur.append(s[i + 1])
            i += 2
        elif c == ";":
            out.append("".join(cur))
            cur = []
            i += 1
        else:
            cur.append(c)
            i += 1
    out.append("".join(cur))
    return out


def _parse_rowlist(body: str) -> List[List[str]]:
    """Parse ``[row;row;...]`` into a list of value-lists. Empty result is ``[]``.

    Splits rows via :func:`_split_wire_rows` (escape-aware on ``;``) and
    each row's columns via :func:`_split_wire_row` (escape-aware on
    ``,``). STRING values containing ``,`` ``;`` ``\\`` CR LF round-trip
    cleanly with the server's ``wire_str_encode``. Naive splits would
    misalign column or row counts on any such value — that was the
    v0.6.0 latent decoder bug, masked by the SELGT/VEC crash.
    """
    if not body.startswith("[") or not body.endswith("]"):
        raise CuttleDBError(f"bad row list: {body!r}")
    inner = body[1:-1]
    if not inner:
        return []
    # Fast path: a backslash only ever appears as an escape (\, \; \\ \r \n),
    # so its absence means no STRING value held a delimiter and native splits
    # are exact — ~10x faster than the char-by-char escape-aware walk on the
    # common numeric/simple-string rows. Fall back only when escapes exist.
    if "\\" not in inner:
        return [row.split(",") for row in inner.split(";")]
    return [_split_wire_row(row) for row in _split_wire_rows(inner)]


def _parse_knn(body: str) -> List[Tuple[int, float]]:
    """Parse ``[row_id:score;row_id:score;...]``."""
    if not body.startswith("[") or not body.endswith("]"):
        raise CuttleDBError(f"bad knn result: {body!r}")
    inner = body[1:-1]
    if not inner:
        return []
    out: List[Tuple[int, float]] = []
    for tok in inner.split(";"):
        rid, _, score = tok.partition(":")
        out.append((int(rid), float(score)))
    return out


def _parse_log(body: str) -> Tuple[int, List[Tuple[int, int, str]]]:
    """Parse ``<cursor> [ts:row_id:op;ts:row_id:op;...]``."""
    cursor_s, _, rest = body.partition(" ")
    cursor = int(cursor_s)
    rest = rest.strip()
    if not (rest.startswith("[") and rest.endswith("]")):
        raise CuttleDBError(f"bad log result: {body!r}")
    inner = rest[1:-1]
    if not inner:
        return cursor, []
    events: List[Tuple[int, int, str]] = []
    for tok in inner.split(";"):
        ts_s, rid_s, op = tok.split(":")
        events.append((int(ts_s), int(rid_s), op))
    return cursor, events
