"""sh-egress-proxy: the network side of "only sh-egress reaches the two API hosts" (architecture §K
"Exfiltration through tool calls", FR5; ADR-39).

In the container deployment (docker-compose.yml) the gateway sits on an internal network with no
route out. This proxy is the only container on both that network and the outside one, and it lets
through exactly:

* ``CONNECT host:443`` to the provider hosts (from ``CORE42_ENDPOINT`` and ``AZURE_FOUNDRY_ENDPOINT``,
  plus ``SH_PROXY_ALLOW``): TLS end to end, the proxy sees only the host name;
* plain-HTTP requests to the hosts in ``SH_PROXY_ALLOW_HTTP`` (the on-device model,
  ``host.docker.internal:8089``), one request per connection;
* inbound TCP forwards given with ``--forward`` (``8787=sh-gateway:8787``), so Hermes and the portal
  on the host still reach the gateway, which publishes no port itself.

Everything else gets ``403`` and a content-free log line (method, host, port, decision). Host names
are compared exactly (lower case, no trailing dot): ``api.example.com.evil.net`` and IP literals are
refused unless listed.

    python -m secure_hermes.egress_proxy --port 3128 --forward 8787=sh-gateway:8787
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

log = logging.getLogger("secure_hermes.egress_proxy")

MAX_HEAD = 16 * 1024
HEAD_TIMEOUT_S = 10.0
IDLE_TIMEOUT_S = 300.0
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


def host_port(value: str, default_port: int) -> tuple[str, int] | None:
    """``host[:port]`` normalised (lower case, no trailing dot), or None if it is not a valid name."""
    value = value.strip()
    if value.startswith("["):  # IPv6 literal: never matched by a name
        end = value.find("]")
        host, rest = value[1:end].lower(), value[end + 1 :]
        port_s = rest[1:] if rest.startswith(":") else ""
    else:
        host, _, port_s = value.rpartition(":") if value.count(":") == 1 else (value, "", "")
        host = host.lower().rstrip(".")
    try:
        port = int(port_s) if port_s else default_port
    except ValueError:
        return None
    if not 0 < port < 65536 or not host:
        return None
    return host, port


@dataclass
class Allowlist:
    """Who may be reached: CONNECT (TLS) targets and plain-HTTP targets, as ``(host, port)``."""

    connect: frozenset[tuple[str, int]]
    http: frozenset[tuple[str, int]] = frozenset()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Allowlist:
        """The provider hosts from the endpoints in the environment, plus the listed extras."""
        if env is None:
            env = os.environ
        connect: set[tuple[str, int]] = set()
        for name in ("CORE42_ENDPOINT", "AZURE_FOUNDRY_ENDPOINT"):
            url = (env.get(name) or "").strip()
            if url:
                parts = urlsplit(url)
                if parts.scheme == "https" and parts.hostname:
                    connect.add((parts.hostname.lower().rstrip("."), parts.port or 443))
        for item in (env.get("SH_PROXY_ALLOW") or "").split(","):
            if item.strip() and (hp := host_port(item, 443)):
                connect.add(hp)
        http = {hp for item in (env.get("SH_PROXY_ALLOW_HTTP") or "").split(",") if (hp := host_port(item, 80))}
        return cls(frozenset(connect), frozenset(http))


@dataclass
class Stats:
    """Content-free counts of decisions, for the log and the tests."""

    decisions: Counter = field(default_factory=Counter)


class EgressProxy:
    """The allowlisting forward proxy (see the module docstring)."""

    def __init__(self, allow: Allowlist, connect_timeout_s: float = 10.0):
        self.allow = allow
        self.connect_timeout_s = connect_timeout_s
        self.stats = Stats()

    def _decide(self, method: str, host: str, port: int, allowed: bool) -> None:
        decision = "allow" if allowed else "deny"
        self.stats.decisions[(method, decision)] += 1
        (log.info if allowed else log.warning)("%s %s:%d %s", method, host, port, decision)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """One client connection: a CONNECT tunnel, one plain-HTTP request, or a refusal."""
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT_S)
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
                await _reply(writer, 400, "Bad Request")
                return
            line, _, rest = head.partition(b"\r\n")
            parts = line.decode("latin-1").split(" ")
            if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
                await _reply(writer, 400, "Bad Request")
                return
            method, target, _version = parts
            if method == "CONNECT":
                await self._connect(target, reader, writer)
            else:
                await self._http(method, target, rest, reader, writer)
        except (ConnectionError, OSError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def _connect(self, target: str, reader, writer) -> None:
        hp = host_port(target, 443)
        allowed = hp is not None and _HOST_RE.match(hp[0]) is not None and hp in self.allow.connect
        self._decide("CONNECT", *(hp or (target[:80], 0)), allowed)
        if not allowed or hp is None:
            await _reply(writer, 403, "Forbidden")
            return
        try:
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(*hp), self.connect_timeout_s)
        except (OSError, TimeoutError):
            await _reply(writer, 502, "Bad Gateway")
            return
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
        await _pipe(reader, writer, up_r, up_w)

    async def _http(self, method: str, target: str, rest: bytes, reader, writer) -> None:
        parts = urlsplit(target)
        hp = (
            (parts.hostname.lower().rstrip("."), parts.port or 80)
            if parts.scheme == "http" and parts.hostname
            else None
        )
        allowed = hp is not None and hp in self.allow.http
        self._decide(method, *(hp or (target[:80], 0)), allowed)
        if not allowed or hp is None:
            await _reply(writer, 403, "Forbidden")
            return
        try:
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(*hp), self.connect_timeout_s)
        except (OSError, TimeoutError):
            await _reply(writer, 502, "Bad Gateway")
            return
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        headers = [
            h
            for h in rest.split(b"\r\n")
            if h and not h.lower().startswith((b"proxy-", b"connection:", b"keep-alive:"))
        ]
        up_w.write(f"{method} {path} HTTP/1.1\r\n".encode("latin-1"))
        up_w.write(b"\r\n".join([*headers, b"Connection: close"]) + b"\r\n\r\n")
        await up_w.drain()
        await _pipe(reader, writer, up_r, up_w)


async def forward(listen_port: int, target_host: str, target_port: int, host: str = "0.0.0.0"):
    """An inbound TCP forward (``--forward``): the published port in front of the gateway."""

    async def relay(reader, writer):
        try:
            up_r, up_w = await asyncio.open_connection(target_host, target_port)
        except OSError:
            writer.close()
            return
        await _pipe(reader, writer, up_r, up_w)

    return await asyncio.start_server(relay, host, listen_port)


async def _reply(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
    with contextlib.suppress(ConnectionError):
        await writer.drain()


async def _pipe(a_r, a_w, b_r, b_w) -> None:
    """Copy both ways until either side closes or the connection idles out."""

    async def copy(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while data := await asyncio.wait_for(src.read(65536), IDLE_TIMEOUT_S):
                dst.write(data)
                await dst.drain()
        except (ConnectionError, OSError, TimeoutError):
            pass
        finally:
            with contextlib.suppress(Exception):
                dst.close()

    await asyncio.gather(copy(a_r, b_w), copy(b_r, a_w))


async def serve(host: str, port: int, allow: Allowlist, forwards: list[tuple[int, str, int]]) -> None:
    """Run the proxy and the inbound forwards until cancelled."""
    proxy = EgressProxy(allow)
    servers = [await asyncio.start_server(proxy.handle, host, port, limit=MAX_HEAD)]
    for listen, th, tp in forwards:
        servers.append(await forward(listen, th, tp, host))
    log.info(
        "egress proxy on %s:%d: CONNECT to %s; HTTP to %s; forwards %s",
        host,
        port,
        sorted(f"{h}:{p}" for h, p in allow.connect) or "nothing",
        sorted(f"{h}:{p}" for h, p in allow.http) or "nothing",
        [f"{lp}->{th}:{tp}" for lp, th, tp in forwards] or "none",
    )
    async with contextlib.AsyncExitStack() as stack:
        for s in servers:
            await stack.enter_async_context(s)
        await asyncio.gather(*(s.serve_forever() for s in servers))


def main() -> None:
    """``secure-hermes-egress-proxy``: see the module docstring."""
    ap = argparse.ArgumentParser(description="Secure Hermes allowlisting egress proxy (ADR-39)")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=3128)
    ap.add_argument("--forward", action="append", default=[], help="LISTEN=HOST:PORT inbound TCP forward")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    forwards = []
    for item in args.forward:
        listen, _, target = item.partition("=")
        th, _, tp = target.rpartition(":")
        forwards.append((int(listen), th, int(tp)))
    allow = Allowlist.from_env()
    if not allow.connect:
        raise SystemExit("no provider host to allow: set CORE42_ENDPOINT / AZURE_FOUNDRY_ENDPOINT or SH_PROXY_ALLOW")
    asyncio.run(serve(args.host, args.port, allow, forwards))


if __name__ == "__main__":
    main()
