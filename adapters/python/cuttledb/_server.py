"""CuttleDB Python SDK: tokens, SAVE and LOAD, subscriptions and the change feed (a part of ``CuttleDB``)."""
from __future__ import annotations

import socket
from contextlib import contextmanager
from typing import Iterator, List, Optional, Tuple

from ._wire import Event, _parse_event, _parse_log


class _Server:
    """``CuttleDB``'s server-side features: mixed into the client, which gives ``send`` and the socket."""

    # ── Multi-token auth (v1.0.2) ────────────────────────────────────
    # The connection that calls these MUST have authenticated with the
    # root token (the one passed via `cuttledb-server --auth <token>`).
    # Tokens minted at runtime are in-memory only — server restart
    # reverts to just the --auth token.

    def add_token(self, label: str, token: Optional[str] = None) -> Tuple[str, str]:
        """Mint a new auth token. Returns (id, token).

        ``label`` is a human-readable description (e.g. "alice-laptop"
        or "ci-pipeline"); use it later to identify the token via
        :meth:`list_tokens`.

        ``token`` is the secret bytes. If omitted, a 64-char hex token
        is generated client-side via :func:`secrets.token_hex`. The
        server stores whatever you pass; cryptographic strength is
        your responsibility (this default uses Python's CSPRNG which
        is fine for almost every case).

        The token id (``"tN"``) is what you pass to :meth:`revoke_token`.
        """
        import secrets
        if token is None:
            token = secrets.token_hex(32)
        if " " in label or " " in token:
            raise ValueError("label and token must not contain spaces")
        new_id = self.send(f"TOKEN ADD {label} {token}")
        return new_id, token

    def list_tokens(self) -> List[dict]:
        """List token metadata. Returns dicts with id/label/created_ms/revoked.

        Token bytes are NEVER returned by the server — they're shown
        once at :meth:`add_token` time and must be persisted by the
        caller. Use :meth:`revoke_token` to disable a leaked token.
        """
        body = self.send("TOKEN LIST")
        # Wire shape: "[id:label:created_ms:revoked;id:label:created_ms:revoked;...]"
        body = body.strip()
        if body.startswith("[") and body.endswith("]"):
            body = body[1:-1]
        if not body:
            return []
        out: List[dict] = []
        for entry in body.split(";"):
            parts = entry.split(":", 3)
            if len(parts) != 4:
                continue
            out.append({
                "id": parts[0],
                "label": parts[1],
                "created_ms": int(parts[2]) if parts[2] else 0,
                "revoked": bool(int(parts[3])),
            })
        return out

    def revoke_token(self, token_id: str) -> None:
        """Soft-delete a token by id. Subsequent AUTH attempts with the
        token's bytes fail. The root token (id="root") cannot be revoked
        via the wire — rotate it by restarting cuttledb-server with a
        new ``--auth <token>``.
        """
        self.send(f"TOKEN REVOKE {token_id}")

    # ── Persistence ──────────────────────────────────────────────────

    def save(self, hid: int, path: str) -> str:
        return self.send(f"SAVE {hid} {path}")

    def load(self, path: str) -> int:
        return int(self.send(f"LOAD {path}"))

    # ── Subscriptions ────────────────────────────────────────────────

    def sub(self, hid: int, tid: int) -> str:
        """Register this connection for change events on ``(hid, tid)``.
        Drain events with ``poll_events(timeout)`` or ``stream_events()``."""
        return self.send(f"SUB {hid} {tid}")

    def unsub(self, hid: int, tid: int) -> str:
        return self.send(f"UNSUB {hid} {tid}")

    def poll_events(self, timeout: float = 0.0) -> List[Event]:
        """Drain any pending ``>EVT`` lines off the socket.

        ``timeout`` is the maximum time to block waiting for at least one event.
        ``0`` means non-blocking (return whatever is already buffered)."""
        with self._lock:
            events = list(self._pending_events)
            self._pending_events.clear()
            if events or self._sock is None:
                return events
            self._sock.settimeout(timeout)
            try:
                while True:
                    try:
                        chunk = self._sock.recv(8192)
                    except socket.timeout:
                        break
                    if not chunk:
                        break
                    self._buf += chunk
                    while b"\n" in self._buf:
                        idx = self._buf.index(b"\n")
                        line = self._buf[:idx].rstrip(b"\r").decode("utf-8")
                        self._buf = self._buf[idx + 1:]
                        if line.startswith(">EVT "):
                            events.append(_parse_event(line))
                        else:
                            # Non-event lines interleaved here are unexpected
                            # (no command was in flight). Stash for next reader.
                            self._buf = line.encode("utf-8") + b"\n" + self._buf
                            return events
                    if events:
                        break
            finally:
                self._sock.settimeout(self.timeout)
            return events

    @contextmanager
    def stream_events(self, poll_interval: float = 0.1) -> Iterator[Iterator[Event]]:
        """Context-managed generator that yields ``Event``s as they arrive.

        Usage::

            with db.stream_events() as events:
                for evt in events:
                    print(evt)
                    if evt.op == "INS" and evt.row_id > 100: break
        """
        stop = False
        def gen() -> Iterator[Event]:
            while not stop:
                for evt in self.poll_events(poll_interval):
                    yield evt
        try:
            yield gen()
        finally:
            stop = True

    # ── Change feed ──────────────────────────────────────────────────

    def log(self, hid: int, tid: int, since: int = 0) -> Tuple[int, List[Tuple[int, int, str]]]:
        """Read the per-table change ring buffer.

        Returns ``(cursor, events)`` where ``cursor`` is the new high-water mark
        to pass on the next call, and ``events`` are tuples ``(ts_ms, row_id, op)``
        with ``op`` in ``"I"``, ``"D"``, ``"U"``."""
        body = self.send(f"LOG {hid} {tid} {since}")
        return _parse_log(body)
