"""CuttleDB Python SDK — synchronous client for the CuttleDB wire protocol.

Quick start::

    from cuttledb import CuttleDB, ColType

    with CuttleDB.connect("127.0.0.1", 7780) as db:
        hid = db.open()
        tid = db.create(hid, "users", [
            ("name",   ColType.STRING),
            ("salary", ColType.INT),
        ])
        db.insert(hid, tid, ["Alice", 100])
        print(db.count(hid, tid), db.sum(hid, tid, 1))

This package speaks the CuttleDB wire protocol described in PROTOCOL.md.
It connects via TCP only — for in-browser (WASM) use, see the JS adapter.

Design notes:
  * No background thread. ``send`` and ``send_batch`` are synchronous: write
    one packet, read one packet of responses. Server-pushed ``>EVT`` lines
    are drained via ``poll_events(timeout)``.
  * Zero non-stdlib dependencies. Works on Python 3.8+.
  * The wire protocol is line-based ASCII; this client never base64-encodes
    or json-encodes anything. Strings with commas in INSERT need to be
    handled at the application level (the protocol uses ``,`` as separator).
"""
from __future__ import annotations

import socket
import threading
from typing import List, Optional, Sequence

from ._wire import (  # the names this module always had: the wire's types, encoders and parsers
    ColType, Column, ColumnSpec, CuttleDBError, Event, Op, datetime_to_epoch_ms, epoch_ms_to_datetime,
    _encode_columns, _encode_value, _parse_event, _parse_gb_component, _parse_kv, _parse_knn, _parse_log,
    _parse_rowlist, _split_wire_row, _split_wire_rows,
)
from ._files import _Files
from ._query import _Query
from ._rows import _Rows
from ._server import _Server
from ._sql import SqlResult, _Sql

__version__ = "1.2.0"
__all__ = [
    "CuttleDB",
    "CuttleDBError",
    "ColType",
    "Op",
    "Column",
    "Event",
    "FieldCipher",
    "SqlResult",
    "datetime_to_epoch_ms",
    "epoch_ms_to_datetime",
]


def __getattr__(name: str):
    # PEP 562 lazy import: keep the base package zero-dependency. FieldCipher
    # lives in cuttledb.crypto, which needs the optional `cuttledb[crypto]`
    # extra; importing it here only when actually referenced means a plain
    # `import cuttledb` never pulls in `cryptography`.
    if name == "FieldCipher":
        from .crypto import FieldCipher
        return FieldCipher
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# ── Client ──────────────────────────────────────────────────────────────

class CuttleDB(_Rows, _Query, _Sql, _Files, _Server):
    """Synchronous CuttleDB client.

    Use ``CuttleDB.connect(host, port)`` (preferred) or construct with
    ``CuttleDB(host, port)`` and call ``connect()`` explicitly.

    All blocking I/O goes through a single TCP socket. The class is
    thread-compatible but not thread-safe: wrap calls in a lock if you
    intend to share one instance across threads. For multi-threaded
    workloads, open one ``CuttleDB`` per thread.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 7780,
        timeout: float = 10.0,
        auth: Optional[str] = None,
        transport: str = "tcp",
        tls_verify: bool = True,
        tls_ca_file: Optional[str] = None,
        tls_server_hostname: Optional[str] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.auth = auth
        self.transport = transport
        self.tls_verify = tls_verify
        self.tls_ca_file = tls_ca_file
        self.tls_server_hostname = tls_server_hostname or host
        self._sock: Optional[socket.socket] = None
        self._buf = b""
        self._pending_events: List[Event] = []
        self._lock = threading.RLock()

    # ── Connection management ────────────────────────────────────────

    @classmethod
    def connect(
        cls,
        host: str = "127.0.0.1",
        port: int = 7780,
        timeout: float = 10.0,
        auth: Optional[str] = None,
        transport: str = "tcp",
        tls_verify: bool = True,
        tls_ca_file: Optional[str] = None,
        tls_server_hostname: Optional[str] = None,
    ) -> "CuttleDB":
        """Factory: construct, connect, and (if ``auth`` given) authenticate.

        ``transport="tls"`` wraps the socket via stdlib ``ssl`` and performs
        a TLS handshake before the wire protocol resumes. Requires the
        server to be started with ``--tls-cert`` / ``--tls-key`` on an
        ``CDB_WITH_TLS=1`` build.

        For self-signed certs (development), pass ``tls_verify=False``.
        For pinned CA, pass ``tls_ca_file=/path/to/ca.pem``.

        Raises ``CuttleDBError`` if the server requires auth and either no token
        was supplied or the token was rejected."""
        db = cls(
            host=host, port=port, timeout=timeout, auth=auth,
            transport=transport, tls_verify=tls_verify,
            tls_ca_file=tls_ca_file, tls_server_hostname=tls_server_hostname,
        )
        db._connect()
        return db

    def _connect(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect((self.host, self.port))
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        # v1.0.4 — wrap in TLS if requested. Done AFTER raw TCP connect so
        # SO_REUSEADDR / TCP_NODELAY semantics on the underlying socket are
        # the same in either transport. The ssl module returns a wrapped
        # socket; we replace self._sock with it.
        if self.transport == "tls":
            import ssl
            if self.tls_verify:
                ctx = ssl.create_default_context()
                if self.tls_ca_file:
                    ctx.load_verify_locations(self.tls_ca_file)
            else:
                # Development / self-signed path. Explicitly opt out of all
                # validation; producing this exact code shape in a docs-
                # visible spot so reviewers see the trade-off.
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            s = ctx.wrap_socket(s, server_hostname=self.tls_server_hostname)

        self._sock = s
        if self.auth is not None:
            # send AUTH eagerly so the rest of the session is open
            self.send(f"AUTH {self.auth}")

    def close(self) -> None:
        with self._lock:
            if self._sock is not None:
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self._sock.close()
                self._sock = None

    def __enter__(self) -> "CuttleDB":
        if self._sock is None:
            self._connect()
        return self

    def __exit__(self, *_) -> None:
        self.close()

    # ── Wire-level send/recv ─────────────────────────────────────────

    def _write(self, data: bytes) -> None:
        if self._sock is None:
            raise CuttleDBError("not connected")
        self._sock.sendall(data)

    def _readline(self) -> bytes:
        """Read one line ending in \\n. Returns the line without the trailing \\r\\n."""
        if self._sock is None:
            raise CuttleDBError("not connected")
        if b"\n" not in self._buf:
            parts = [self._buf]
            try:
                while b"\n" not in parts[-1]:
                    chunk = self._sock.recv(65536)
                    if not chunk:
                        raise CuttleDBError("connection closed by server")
                    parts.append(chunk)
            finally:                    # a timeout keeps what has come
                self._buf = b"".join(parts)
        idx = self._buf.index(b"\n")
        line = self._buf[:idx]
        self._buf = self._buf[idx + 1:]
        if line.endswith(b"\r"):
            line = line[:-1]
        return line

    def _read_response(self) -> str:
        """Read one server line, routing >EVT lines into the event queue."""
        while True:
            line = self._readline().decode("utf-8")
            if line.startswith(">EVT "):
                self._pending_events.append(_parse_event(line))
                continue
            return line

    def send(self, command: str) -> str:
        """Send one command, return one response line (sans ``+OK ``/``-ERR `` prefix
        already consumed). Raises ``CuttleDBError`` on ``-ERR …``.
        """
        with self._lock:
            self._write((command + "\n").encode("utf-8"))
            return self._unwrap(self._read_response())

    def send_raw(self, command: str) -> str:
        """Like ``send`` but returns the full line including ``+OK ``/``-ERR `` prefix
        without raising on errors. Useful for diagnostics.
        """
        with self._lock:
            self._write((command + "\n").encode("utf-8"))
            return self._read_response()

    def send_batch(self, commands: Sequence[str]) -> List[str]:
        """Pipeline: send all commands in one packet, return their responses in order.
        When some are refused, the first refusal is raised after every response is read."""
        if not commands:
            return []
        payload = ("\n".join(commands) + "\n").encode("utf-8")
        with self._lock:
            self._write(payload)
            lines = [self._read_response() for _ in commands]
        return [self._unwrap(line) for line in lines]

    @staticmethod
    def _unwrap(line: str) -> str:
        if line.startswith("+OK"):
            return line[4:] if len(line) > 3 else ""
        if line.startswith("-ERR "):
            raise CuttleDBError(line[5:])
        raise CuttleDBError(f"unexpected response: {line!r}")

    # ── Server meta ──────────────────────────────────────────────────

    def ping(self) -> str:
        return self.send("PING")

    def hello(self) -> str:
        """Returns the server identification line, e.g. ``cuttledb 0.3.0 proto 1``."""
        return self.send("HELLO")

    def info(self) -> dict:
        line = self.send("INFO")
        return _parse_kv(line)

    def stats(self, hid: Optional[int] = None, tid: Optional[int] = None) -> dict:
        if hid is None:
            return _parse_kv(self.send("STATS"))
        if tid is None:
            return _parse_kv(self.send(f"STATS {hid}"))
        return _parse_kv(self.send(f"STATS {hid} {tid}"))
