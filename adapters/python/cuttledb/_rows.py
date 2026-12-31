"""CuttleDB Python SDK: DDL, transactions, and rows written and read (a part of ``CuttleDB``)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Iterable, List, Sequence

from ._wire import (ColType, ColumnSpec, CuttleDBError, _encode_columns, _encode_number, _encode_value,
                    _parse_rowlist, _split_wire_row)

if TYPE_CHECKING:                   # the type only: cuttledb.crypto needs the optional extra
    from .crypto import FieldCipher


class _Rows:
    """``CuttleDB``'s row verbs: mixed into the client, which gives ``send``."""

    # ── DDL ──────────────────────────────────────────────────────────

    def open(self) -> int:
        """Allocate a new database handle, return its id."""
        return int(self.send("OPEN"))

    def close_handle(self, hid: int) -> None:
        """Release a handle and free its tables/columns. The hid may be reused
        by a later ``open()``. Idempotent at the network level — re-closing a
        freed handle returns ``-ERR bad``, raised here as ``CuttleDBError``."""
        self.send(f"CLOSE {hid}")

    def create(self, hid: int, name: str, columns: Iterable[ColumnSpec]) -> int:
        """Create a table within the handle, return its table id (0-based)."""
        spec = _encode_columns(columns)
        return int(self.send(f"CREATE {hid} {name} {spec}"))

    def alter_add(
        self,
        hid: int,
        tid: int,
        name: str,
        type: int,
        dim: int = 0,
        max_bytes: int = 0,
        prefixes: Iterable[str] = (),
    ) -> int:
        """Add a column to an existing table. Returns the new column index.

        Existing rows are backfilled with defaults: ``0`` for numeric,
        empty string for string, zero-vector for VEC. ``dim`` is required
        when ``type == ColType.VEC``.

        STR-only body-discipline constraints: ``max_bytes`` caps value
        length; ``prefixes`` requires values to start with one of the
        listed strings. Backfilled defaults are not retroactively checked."""
        if int(type) == int(ColType.VEC):
            spec = f"{name}:3:{int(dim)}"
        else:
            spec = f"{name}:{int(type)}"
            if max_bytes > 0:
                spec += f":MAX={int(max_bytes)}"
            prefix_list = list(prefixes)
            if prefix_list:
                spec += ":PREFIX=" + "|".join(prefix_list)
        return int(self.send(f"ALTER {hid} {tid} ADD {spec}"))

    # ── Transactions ────────────────────────────────────────────────

    def begin(self) -> None:
        """Open a transaction on this connection. Subsequent mutations on a
        single handle become atomic — ROLLBACK reverts them, COMMIT durably
        applies them as one WAL batch.

        As of v0.8.0 the full mutation set is transactional, including DELETE
        (v0.5.1) and DDL — CREATE / INDEX / ALTER (v0.8.0). DDL is reverted on
        ROLLBACK: a tx-created table or tx-added column is dropped, and an
        index built in-tx is reverted to the pre-tx index (or none). Reads
        inside the tx see your own uncommitted writes. Tx is scoped to a
        single handle — the first mutation pins it; mutating a different hid
        returns ``-ERR tx cross-handle``. Tx size cap: 4096 operations."""
        self.send("BEGIN")

    def commit(self) -> int:
        """Commit the open tx. Returns the number of operations committed.
        Raises ``CuttleDBError`` if not in a transaction."""
        return int(self.send("COMMIT"))

    def rollback(self) -> int:
        """Revert all mutations in the open tx. Returns the count reverted."""
        return int(self.send("ROLLBACK"))

    from contextlib import contextmanager as _ctx

    @_ctx
    def transaction(self):
        """Context manager: ``with db.transaction(): ...``. Commits on clean
        exit, rolls back on exception."""
        self.begin()
        try:
            yield self
        except Exception:
            try: self.rollback()
            except CuttleDBError: pass
            raise
        else:
            self.commit()

    def index(self, hid: int, tid: int, col: int, *more_cols: int) -> int:
        """Build a secondary index. With a single ``col`` (string column) this
        is the classic per-column index queried by :meth:`find`. Pass two or
        more columns to build a *composite* index over their canonical-joined
        values, queried by :meth:`findc` for O(1) multi-column exact lookups
        (numeric and string columns may participate). Returns the number of
        rows indexed. Idempotent — rebuilding the same column list drops and
        recreates it. Maintained automatically on insert/delete."""
        cols = " ".join(str(c) for c in (col, *more_cols))
        return int(self.send(f"INDEX {hid} {tid} {cols}"))

    def find(self, hid: int, tid: int, col: int, value: str) -> List[int]:
        """Return all row IDs where ``col == value``. O(1) if the column has
        a secondary index built via :meth:`index`; O(N) linear scan otherwise.
        ``value`` runs to end-of-line and may contain spaces, but not commas
        (the wire protocol uses ``,`` as the INSERT field separator)."""
        body = self.send(f"FIND {hid} {tid} {col} {value}")
        if not body.startswith("[") or not body.endswith("]"):
            raise CuttleDBError(f"bad find result: {body!r}")
        inner = body[1:-1]
        if not inner:
            return []
        return [int(x) for x in inner.split(";")]

    def findc(self, hid: int, tid: int, cols: Sequence[int],
              values: Sequence[object]) -> List[int]:
        """Composite point lookup: return all row IDs where every
        ``cols[i] == values[i]``. O(1) average when a composite index over the
        same column list exists (build via ``index(hid, tid, *cols)``);
        otherwise an O(N) scan. Values are joined with the 0x1f unit separator
        so they may contain spaces and commas. Numeric values round-trip
        through the same canonicalization as stored cells."""
        if len(cols) != len(values):
            raise CuttleDBError("findc: cols and values length mismatch")
        col_list = " ".join(str(c) for c in cols)
        val_block = "\x1f".join(str(v) for v in values)
        body = self.send(f"FINDC {hid} {tid} {len(cols)} {col_list} {val_block}")
        if not body.startswith("[") or not body.endswith("]"):
            raise CuttleDBError(f"bad findc result: {body!r}")
        inner = body[1:-1]
        if not inner:
            return []
        return [int(x) for x in inner.split(";")]

    # ── DML — write ──────────────────────────────────────────────────

    def insert(self, hid: int, tid: int, values: Sequence[object]) -> int:
        """Insert one row, return the new row id."""
        csv = ",".join(_encode_value(v) for v in values)
        return int(self.send(f"INSERT {hid} {tid} {csv}"))

    def insert_batch(self, hid: int, tid: int, rows: Iterable[Sequence[object]]) -> List[int]:
        """Bulk insert via pipelining. Returns the list of new row ids."""
        cmds = [
            f"INSERT {hid} {tid} " + ",".join(_encode_value(v) for v in row)
            for row in rows
        ]
        return [int(r) for r in self.send_batch(cmds)]

    @staticmethod
    def _enc_row(values: Sequence[object], cipher, enc_cols) -> List[object]:
        """Return a copy of ``values`` with the cells at ``enc_cols`` replaced
        by their ``enc:v1:`` ciphertext tokens. Server-bound only — these are
        ordinary STRING values once encrypted."""
        cols = set(enc_cols)
        return [cipher.encrypt(v) if i in cols else v
                for i, v in enumerate(values)]

    def insert_enc(self, hid: int, tid: int, values: Sequence[object],
                   cipher: "FieldCipher", enc_cols: Iterable[int]) -> int:
        """Like :meth:`insert`, but client-side-encrypts the cells whose column
        indices are in ``enc_cols`` before they leave the process. Those
        columns must be STRING. The server stores only ciphertext; read the
        row back with :meth:`get_dec` (same ``cipher`` + ``enc_cols``)."""
        return self.insert(hid, tid, self._enc_row(values, cipher, enc_cols))

    def insert_batch_enc(self, hid: int, tid: int,
                         rows: Iterable[Sequence[object]],
                         cipher: "FieldCipher",
                         enc_cols: Iterable[int]) -> List[int]:
        """Encrypted-column variant of :meth:`insert_batch`."""
        cols = list(enc_cols)
        return self.insert_batch(
            hid, tid, (self._enc_row(r, cipher, cols) for r in rows)
        )

    def delete(self, hid: int, tid: int, row_id: int) -> bool:
        """Delete a row by id. Returns True if a row was removed."""
        return int(self.send(f"DELETE {hid} {tid} {row_id}")) == 1

    def update_row(
        self,
        hid: int,
        tid: int,
        row_id: int,
        col: int,
        new_val: float,
    ) -> int:
        """Set a single row's numeric cell by physical ``row_id``. Returns 1
        on success, raises ``CuttleDBError`` on bad inputs.

        Precise alternative to :meth:`update_where` when the caller already
        knows the row id and wants to avoid predicate-match ambiguity (e.g.
        bumping a counter where multiple rows may share the same old value).
        """
        return int(self.send(
            f"UPDR {hid} {tid} {row_id} {col} {_encode_number(new_val)}"
        ))

    def update_where(
        self,
        hid: int,
        tid: int,
        set_col: int,
        set_val: float,
        pred_col: int,
        op: int,
        threshold: float,
    ) -> int:
        """Set ``set_col`` to ``set_val`` for every row where
        ``pred_col {op} threshold``. Returns the number of rows updated.

        ``op`` is one of ``Op.GT`` / ``Op.LT`` / ``Op.EQ``. Both ``set_col``
        and ``pred_col`` are numeric columns; ``update_where_str`` changes text.

        Each updated row emits a ``U`` event in the change log and a
        ``>EVT … UPD`` broadcast to subscribers — exactly as if each row
        were updated individually."""
        return int(self.send(
            f"UPDATE {hid} {tid} {set_col} {_encode_number(set_val)} "
            f"{pred_col} {int(op)} {_encode_number(threshold)}"
        ))

    def update_row_str(
        self,
        hid: int,
        tid: int,
        row_id: int,
        col: int,
        new_val: str,
    ) -> int:
        """Set a single STRING cell by physical ``row_id`` (UPDRS, v0.8.0).
        Returns 1 on success, raises ``CuttleDBError`` on bad inputs (e.g.
        ``col`` is not a STRING column).

        The string sibling of :meth:`update_row`. ``new_val`` is wire-escaped
        (``\\``, ``,``, CR, LF) so embedded commas and newlines round-trip.
        Secondary string indexes, composite indexes covering ``col`` and any
        BM25 index on ``col`` are kept consistent; the change participates in
        transactions (``BEGIN``/``ROLLBACK`` restores the prior value)."""
        return int(self.send(
            f"UPDRS {hid} {tid} {row_id} {col} {_encode_value(new_val)}"
        ))

    def update_where_str(
        self,
        hid: int,
        tid: int,
        set_col: int,
        set_val: str,
        pred_col: int,
        op: int,
        threshold: float,
    ) -> int:
        """Set STRING column ``set_col`` to ``set_val`` for every row where
        ``pred_col {op} threshold`` (UPDATES, v0.8.0). Returns the number of
        rows updated.

        The string sibling of :meth:`update_where`. ``set_col`` must be a
        STRING column; ``pred_col`` must be numeric. ``op`` is one of
        ``Op.GT`` / ``Op.LT`` / ``Op.EQ``. ``set_val`` is wire-escaped so
        embedded commas/newlines round-trip. Index maintenance and
        transaction semantics match :meth:`update_row_str`."""
        return int(self.send(
            f"UPDATES {hid} {tid} {set_col} {pred_col} "
            f"{int(op)} {_encode_number(threshold)} {_encode_value(set_val)}"
        ))

    def delete_where(
        self,
        hid: int,
        tid: int,
        pred_col: int,
        op: int,
        threshold: float,
    ) -> int:
        """Delete every row where ``pred_col {op} threshold``. Returns the
        number of rows deleted. Each deletion emits a ``D`` log entry and
        a ``>EVT … DEL`` broadcast.

        Internally the server collects matching row ids first, then deletes
        in descending order so that the swap-with-last index shift doesn't
        skip any matching row."""
        return int(self.send(
            f"DELW {hid} {tid} {pred_col} {int(op)} {_encode_number(threshold)}"
        ))

    # ── DML — read ───────────────────────────────────────────────────

    def get(self, hid: int, tid: int, row_id: int) -> List[str]:
        """Fetch a row by id. Returns its values as strings (no type coercion).

        STR values are wire-escape-decoded (``\\,`` → ``,``, ``\\r`` → CR, etc.)
        so the original Python string round-trips even with embedded commas."""
        return _split_wire_row(self.send(f"GET {hid} {tid} {row_id}"))

    def get_dec(self, hid: int, tid: int, row_id: int,
                cipher: "FieldCipher", enc_cols: Iterable[int]) -> List[str]:
        """Like :meth:`get`, but decrypts the cells at ``enc_cols`` with
        ``cipher``. Cells that are not ``enc:v1:`` tokens pass through
        unchanged, so rows written before encryption was enabled still read."""
        row = _split_wire_row(self.send(f"GET {hid} {tid} {row_id}"))
        cols = set(enc_cols)
        return [cipher.decrypt(v) if i in cols else v
                for i, v in enumerate(row)]

    def count(self, hid: int, tid: int) -> int:
        return int(self.send(f"COUNT {hid} {tid}"))

    def sum(self, hid: int, tid: int, col: int) -> float:
        return float(self.send(f"SUM {hid} {tid} {col}"))

    def min(self, hid: int, tid: int, col: int) -> float:
        return float(self.send(f"MIN {hid} {tid} {col}"))

    def max(self, hid: int, tid: int, col: int) -> float:
        return float(self.send(f"MAX {hid} {tid} {col}"))

    def fcount_gt(self, hid: int, tid: int, col: int, threshold: float) -> int:
        return int(self.send(f"FCOUNT {hid} {tid} {col} {threshold}"))

    def select_gt(self, hid: int, tid: int, col: int, threshold: float) -> List[List[str]]:
        """Rows where ``col > threshold`` (SIMD predicate scan)."""
        body = self.send(f"SELGT {hid} {tid} {col} {threshold}")
        return _parse_rowlist(body)
