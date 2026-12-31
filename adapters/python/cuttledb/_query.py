"""CuttleDB Python SDK: JOIN, GROUP BY, and the vector and text searches (a part of ``CuttleDB``)."""
from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

from ._wire import Op, _encode_number, _parse_gb_component, _parse_knn


class _Query:
    """``CuttleDB``'s queries: mixed into the client, which gives ``send``."""

    # ── JOIN (v1.0.4) ────────────────────────────────────────────────

    def join(self, l_hid: int, l_tid: int, l_col: int,
             r_hid: int, r_tid: int, r_col: int,
             how: str = "inner", op: object = Op.EQ
             ) -> List[Tuple[int, int]]:
        """2-way join. Returns ``[(left_row, right_row), ...]``.

        Matches rows where ``left.l_col {op} right.r_col``. Type
        compatibility: both columns must be STRING-or-STRING, or both
        numeric (INT/FLOAT/DATETIME interchange freely). VEC columns
        are rejected.

        ``how`` selects the join type (v0.8.0):

        * ``"inner"`` (default) — only matched pairs.
        * ``"left"``  — every left row; unmatched left rows pair with
          right row ``-1`` (the NULL sentinel).
        * ``"right"`` — every right row; unmatched right rows pair with
          left row ``-1``.
        * ``"full"``  — both unmatched sides included.

        ``op`` is the join predicate (:class:`Op`): ``Op.EQ`` (default)
        is an equi-join and runs as a **hash join** — O(N+M), no group
        cap. ``Op.GT`` / ``Op.LT`` are non-equi joins (``left > right`` /
        ``left < right``); these stay nested-loop and reject past ~100M
        comparisons with ``join_too_large``. String columns compare
        lexically (``strcmp``).

        Returns row-id pairs; fetch full rows via :meth:`get` if
        needed (sending entire rows inline would blow the response
        buffer fast).
        """
        how_map = {"inner": 0, "left": 1, "right": 2, "full": 3}
        if how not in how_map:
            raise ValueError(f"unknown how {how!r}; expected one of "
                              f"{sorted(how_map)}")
        cmd = f"JOIN {l_hid} {l_tid} {l_col} {r_hid} {r_tid} {r_col}"
        if how_map[how] != 0:
            cmd += f" TYPE {how_map[how]}"
        if int(op) != int(Op.EQ):
            cmd += f" OP {int(op)}"
        body = self.send(cmd)
        body = body.strip()
        if body.startswith("[") and body.endswith("]"):
            body = body[1:-1]
        if not body:
            return []
        out: List[Tuple[int, int]] = []
        for entry in body.split(";"):
            entry = entry.strip()
            if not entry:
                continue
            lr, rr = entry.split(",", 1)
            out.append((int(lr), int(rr)))
        return out

    # ── GROUP BY (v1.0.4) ────────────────────────────────────────────

    def group_by(self, hid: int, tid: int, group_col: int,
                 agg: str = "count", agg_col: Optional[int] = None,
                 by: Optional[Sequence[int]] = None,
                 having: Optional[Tuple[object, float]] = None,
                 order: Optional[Tuple[object, object]] = None,
                 limit: Optional[int] = None
                 ) -> List[Tuple[object, float]]:
        """Aggregate by grouping column. Returns ``[(group_key, value), ...]``.

        ``agg`` is one of: ``"count"``, ``"sum"``, ``"min"``, ``"max"``,
        ``"avg"``. ``agg_col`` is required for everything except count,
        and must be a numeric column (INT/FLOAT/DATETIME).

        ``group_key`` is returned as ``str`` for STRING group columns
        and as ``int``/``float`` for numeric ones. ``value`` is always a
        number.

        v0.8.0 clauses (all optional, generic CuttleDB API):

        * ``by`` — additional grouping columns. With one or more extra
          columns the result is grouped by the tuple of all key columns
          and ``group_key`` is returned as a ``tuple`` (one component per
          column, in ``[group_col, *by]`` order). No group-count cap.
        * ``having`` — ``(op, threshold)`` post-aggregation filter on the
          aggregated value. ``op`` is an :class:`Op` (GT/LT/EQ).
        * ``order`` — ``(field, direction)``. ``field`` is ``"key"``/``0``
          or ``"value"``/``1``; ``direction`` is ``"asc"``/``0`` or
          ``"desc"``/``1``.
        * ``limit`` — cap the number of returned groups (applied after
          ordering).
        """
        agg_op_map = {"count": 0, "sum": 1, "min": 2, "max": 3, "avg": 4}
        if agg not in agg_op_map:
            raise ValueError(f"unknown agg {agg!r}; expected one of "
                              f"{sorted(agg_op_map)}")
        op = agg_op_map[agg]
        if op == 0:
            # COUNT — agg_col is ignored server-side but we still send a
            # placeholder so the parser doesn't trip.
            ac = 0 if agg_col is None else agg_col
        else:
            if agg_col is None:
                raise ValueError(f"agg={agg!r} requires agg_col")
            ac = agg_col

        cmd = f"GROUPBY {hid} {tid} {group_col} {op} {ac}"
        multi = bool(by)
        if by:
            cmd += " BY " + " ".join(str(int(c)) for c in by)
        if having is not None:
            h_op, h_thr = having
            cmd += f" HAVING {int(h_op)} {_encode_number(h_thr)}"
        if order is not None:
            o_field, o_dir = order
            field_map = {"key": 0, "value": 1}
            d_map = {"asc": 0, "desc": 1}
            of = field_map[o_field] if isinstance(o_field, str) else int(o_field)
            od = d_map[o_dir] if isinstance(o_dir, str) else int(o_dir)
            cmd += f" ORDER {of} {od}"
        if limit is not None:
            cmd += f" LIMIT {int(limit)}"

        body = self.send(cmd)
        # Wire format: "[key:value;key:value;...]" where string components
        # are quoted and numeric components are bare. Multi-column keys join
        # their components with "|" (e.g. '"a"|"west":2').
        body = body.strip()
        if body.startswith("[") and body.endswith("]"):
            body = body[1:-1]
        if not body:
            return []
        out: List[Tuple[object, float]] = []
        for entry in body.split(";"):
            if not entry:
                continue
            comps: List[object] = []
            i = 0
            value = ""
            while i < len(entry):
                comp, i, term = _parse_gb_component(entry, i)
                comps.append(comp)
                if term == ":":
                    value = entry[i:]
                    break
                # term == "|" → another key component follows
            if not comps:
                continue
            key: object = tuple(comps) if multi else comps[0]
            try:
                value_num = float(value)
            except ValueError:
                value_num = 0.0
            out.append((key, value_num))
        return out

    # ── Vector search ────────────────────────────────────────────────

    def knn(
        self,
        hid: int,
        tid: int,
        col: int,
        k: int,
        query: Sequence[float],
        *,
        where: Optional[str] = None,
    ) -> List[Tuple[int, float]]:
        """Top-``k`` nearest rows by cosine similarity. Returns ``(row_id, score)``,
        sorted descending by score.

        ``where`` is an optional filter clause: ``"col_idx OP value
        [AND col_idx OP value ...]"``. ``OP`` is one of ``= != < <= > >=``;
        string values are quoted (``4="playbook"``); numeric values are bare
        (``5>3``). Up to 8 predicates AND'd. The substrate applies the
        filter after KNN scoring; with HNSW it oversamples to keep ``k``
        matching results."""
        q = "|".join(str(x) for x in query)
        cmd = f"KNN {hid} {tid} {col} {k} {q}"
        if where:
            cmd += f" WHERE {where}"
        body = self.send(cmd)
        return _parse_knn(body)

    def lsearch(
        self,
        hid: int,
        tid: int,
        col: int,
        k: int,
        query: str,
    ) -> List[Tuple[int, float]]:
        """Top-``k`` lexical matches via BM25 over a STRING column.

        Returns ``(row_id, score)`` sorted descending. The substrate
        auto-builds the inverted index on first use; call
        ``send("INDEX <hid> <tid> <col> BM25")`` explicitly if you want
        to force a rebuild with non-default ``k1`` / ``b`` parameters.

        See ``search`` for the hybrid (KNN + BM25) variant."""
        body = self.send(f"LSEARCH {hid} {tid} {col} {k} {query}")
        return _parse_knn(body)  # same +OK [row:score;...] shape

    def bsearch(
        self,
        hid: int,
        tid: int,
        k: int,
        expr: str,
    ) -> List[Tuple[int, float]]:
        """Boolean DSL retrieval. Combines filters
        (AND/OR/parens, ``=`` ``!=`` ``<`` ``<=`` ``>`` ``>=``) with
        optional scoring atoms:

        - ``col~V[v1|v2|...]`` — vector similarity over a VEC column
        - ``col~"phrase"``    — BM25 over a STRING column

        Examples::

            db.bsearch(hid, tid, 5,
                       '(2="playbook" OR 2="ref") AND 3>3 AND 1~V[1.0|0.0]')
            db.bsearch(hid, tid, 10, '0~"hnsw build" AND 4="kernel"')

        Scoring atoms contribute to a per-row RRF rank; if no scoring
        atoms are present, results are ordered by ``row_id`` ascending
        and capped at ``k``. Returns ``(row_id, score)`` sorted desc."""
        body = self.send(f"BSEARCH {hid} {tid} {k} {expr}")
        return _parse_knn(body)

    def search(
        self,
        hid: int,
        tid: int,
        vec_col: int,
        text_col: int,
        k: int,
        vec: Sequence[float],
        query: str,
        *,
        where: Optional[str] = None,
    ) -> List[Tuple[int, float]]:
        """Hybrid retrieval: fuses KNN and BM25 via
        Reciprocal Rank Fusion.

        Returns ``(row_id, rrf_score)`` sorted desc. RRF scores are a
        ranking metric, not a similarity — comparable across queries
        only by order, not magnitude.

        The substrate pulls ``max(k*4, 50)`` candidates per stream,
        applies the optional WHERE filter to both, then merges. RRF's
        ``k`` parameter is fixed at 60 (the standard default).

        Pass ``where`` to filter both streams; the syntax matches
        ``knn``'s where clause."""
        v = "|".join(str(x) for x in vec)
        cmd = f"SEARCH {hid} {tid} {vec_col} {text_col} {k} {v} ||| {query}"
        if where:
            cmd += f" WHERE {where}"
        body = self.send(cmd)
        return _parse_knn(body)
