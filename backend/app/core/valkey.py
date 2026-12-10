"""A minimal Valkey/Redis client: enough for the readiness check (PING), with no dependency.

Speaks the RESP protocol over a plain or TLS socket: optional AUTH and SELECT, then PING and the reply `+PONG`. The real
queue client (Celery) comes with the worker; this exists so that `/readyz` can tell whether the queue is reachable
without importing a client library. Error replies from the server are raised as `ValkeyError`.
"""
from __future__ import annotations

import socket
import ssl
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

MAX_REPLY_BYTES = 4096


class ValkeyError(Exception):
    pass


@dataclass(frozen=True)
class ValkeyTarget:
    host: str
    port: int
    database: int
    username: str | None
    password: str | None
    tls: bool


def parse_valkey_url(url: str) -> ValkeyTarget:
    """`redis://[user:password@]host[:port][/db]`, also `rediss://` (TLS) and `valkey://`."""
    parts = urlsplit(url)
    if parts.scheme not in ("redis", "rediss", "valkey", "valkeys"):
        raise ValkeyError("The URL must start with redis://, rediss:// or valkey://")
    if not parts.hostname:
        raise ValkeyError("The URL has no host")
    path = parts.path.strip("/")
    if path and not path.isdigit():
        raise ValkeyError("The database in the URL must be a number")
    return ValkeyTarget(
        host=parts.hostname, port=parts.port or 6379, database=int(path) if path else 0,
        username=unquote(parts.username) if parts.username else None,
        password=unquote(parts.password) if parts.password else None,
        tls=parts.scheme in ("rediss", "valkeys"))


def encode_command(*arguments: str) -> bytes:
    """A command as a RESP array of bulk strings."""
    out = [f"*{len(arguments)}\r\n".encode()]
    for argument in arguments:
        data = argument.encode("utf-8")
        out.append(f"${len(data)}\r\n".encode() + data + b"\r\n")
    return b"".join(out)


def _read_line(connection) -> bytes:
    data = b""
    while not data.endswith(b"\r\n"):
        chunk = connection.recv(1)
        if not chunk:
            raise ValkeyError("The server closed the connection")
        data += chunk
        if len(data) > MAX_REPLY_BYTES:
            raise ValkeyError("The reply is too long")
    return data[:-2]


def _command(connection, *arguments: str) -> str:
    connection.sendall(encode_command(*arguments))
    line = _read_line(connection)
    kind, body = line[:1], line[1:].decode("utf-8", "replace")
    if kind == b"+":
        return body
    if kind == b"-":
        raise ValkeyError(body)
    raise ValkeyError("Unexpected reply from the server")


def ping_valkey(url: str, timeout: float = 2.0) -> None:
    """Raises unless a server at `url` answers PING. Authenticates and selects the database first if the URL says so."""
    target = parse_valkey_url(url)
    try:
        connection = socket.create_connection((target.host, target.port), timeout=timeout)
    except OSError as error:
        raise ValkeyError("Could not connect") from error
    try:
        if target.tls:
            connection = ssl.create_default_context().wrap_socket(connection, server_hostname=target.host)
        connection.settimeout(timeout)
        if target.password:
            _command(connection, *(["AUTH", target.username, target.password] if target.username else ["AUTH", target.password]))
        if target.database:
            _command(connection, "SELECT", str(target.database))
        if _command(connection, "PING") != "PONG":
            raise ValkeyError("Unexpected answer to PING")
    except (OSError, ssl.SSLError) as error:                 # includes timeouts
        raise ValkeyError("The server did not answer in time or the connection failed") from error
    finally:
        connection.close()
