"""The allowlisting egress proxy (ADR-39): only the provider hosts are reachable from the gateway's
network; everything else is refused before any connection is made."""

from __future__ import annotations

import asyncio
import contextlib

import httpx
import pytest

from secure_hermes.egress_proxy import Allowlist, EgressProxy, forward, host_port


@contextlib.asynccontextmanager
async def server(handler):
    srv = await asyncio.start_server(handler, "127.0.0.1", 0)
    async with srv:
        yield srv.sockets[0].getsockname()[1]


class Upstream:
    """An echo server that counts its connections."""

    def __init__(self):
        self.connections = 0

    async def __call__(self, reader, writer):
        self.connections += 1
        while data := await reader.read(1024):
            writer.write(data)
            await writer.drain()
        writer.close()


async def http_upstream(reader, writer):
    head = await reader.readuntil(b"\r\n\r\n")
    body = head.split(b"\r\n", 1)[0] + b" | " + (b"close" if b"Connection: close" in head else b"keep")
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(body), body))
    await writer.drain()
    writer.close()


@contextlib.asynccontextmanager
async def proxy(allow: Allowlist):
    p = EgressProxy(allow, connect_timeout_s=2)
    async with server(p.handle) as port:
        yield p, port


async def exchange(port: int, data: bytes, then: bytes = b"") -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(data)
    await w.drain()
    head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    out = head
    if then and head.startswith(b"HTTP/1.1 200"):
        w.write(then)
        await w.drain()
        out += await asyncio.wait_for(r.readexactly(len(then)), 5)
    w.close()
    return out


async def test_connect_to_an_allowed_host_tunnels_bytes():
    up = Upstream()
    async with server(up) as up_port, proxy(Allowlist(frozenset({("localhost", up_port)}))) as (p, port):
        out = await exchange(port, f"CONNECT localhost:{up_port} HTTP/1.1\r\n\r\n".encode(), b"tls bytes")
    assert out.startswith(b"HTTP/1.1 200") and out.endswith(b"tls bytes")
    assert p.stats.decisions[("CONNECT", "allow")] == 1


@pytest.mark.parametrize(
    "target",
    [
        "evil.example:{port}",  # not listed
        "localhost.evil.example:{port}",  # suffix trick
        "localhost:1",  # listed host, other port
        "127.0.0.1:{port}",  # IP literal for a listed name
        "[::1]:{port}",
    ],
)
async def test_connect_elsewhere_is_refused_before_any_connection(target):
    up = Upstream()
    async with server(up) as up_port, proxy(Allowlist(frozenset({("localhost", up_port)}))) as (p, port):
        out = await exchange(port, f"CONNECT {target.format(port=up_port)} HTTP/1.1\r\n\r\n".encode())
    assert out.startswith(b"HTTP/1.1 403") and up.connections == 0
    assert p.stats.decisions[("CONNECT", "deny")] == 1


async def test_names_are_compared_normalised():
    assert host_port("API.Example.COM.:443", 443) == ("api.example.com", 443)
    assert host_port("api.example.com", 443) == ("api.example.com", 443)
    assert host_port("api.example.com:0", 443) is None and host_port("a:b", 443) is None
    up = Upstream()
    async with server(up) as up_port, proxy(Allowlist(frozenset({("localhost", up_port)}))) as (_, port):
        out = await exchange(port, f"CONNECT LOCALHOST.:{up_port} HTTP/1.1\r\n\r\n".encode(), b"x")
    assert out.startswith(b"HTTP/1.1 200")


async def test_plain_http_only_to_listed_hosts_one_request_per_connection():
    async with server(http_upstream) as up_port:
        allow = Allowlist(frozenset(), frozenset({("localhost", up_port)}))
        async with proxy(allow) as (p, port):
            # httpx itself, as the gateway uses it (HTTP_PROXY), against the on-device model's host
            async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{port}") as c:
                r = await c.get(f"http://localhost:{up_port}/v1/models?x=1")
                denied = await c.get(f"http://127.0.0.1:{up_port}/v1/models")
            raw = await exchange(port, b"GET /relative HTTP/1.1\r\nHost: x\r\n\r\n")
    assert r.status_code == 200 and r.text == "GET /v1/models?x=1 HTTP/1.1 | close"
    assert denied.status_code == 403 and raw.startswith(b"HTTP/1.1 403")
    assert p.stats.decisions[("GET", "allow")] == 1 and p.stats.decisions[("GET", "deny")] == 2


async def test_garbage_is_a_bad_request():
    async with proxy(Allowlist(frozenset())) as (_, port):
        assert (await exchange(port, b"HELLO\r\n\r\n")).startswith(b"HTTP/1.1 400")


async def test_the_inbound_forward_reaches_the_gateway():
    up = Upstream()
    async with server(up) as up_port:
        fwd = await forward(0, "127.0.0.1", up_port, host="127.0.0.1")
        async with fwd:
            port = fwd.sockets[0].getsockname()[1]
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(b"ping")
            await w.drain()
            assert await asyncio.wait_for(r.readexactly(4), 5) == b"ping"
            w.close()


def test_the_allowlist_comes_from_the_provider_endpoints():
    allow = Allowlist.from_env(
        {
            "CORE42_ENDPOINT": "https://core42.example.ae/openai",
            "AZURE_FOUNDRY_ENDPOINT": "https://foundry.example.com:8443/",
            "SH_PROXY_ALLOW": "extra.example.org",
            "SH_PROXY_ALLOW_HTTP": "host.docker.internal:8089",
        }
    )
    assert allow.connect == {("core42.example.ae", 443), ("foundry.example.com", 8443), ("extra.example.org", 443)}
    assert allow.http == {("host.docker.internal", 8089)}
    assert Allowlist.from_env({"CORE42_ENDPOINT": "http://plain.example"}).connect == frozenset()


def test_compose_gives_the_gateway_no_route_but_the_proxy():
    import yaml

    from secure_hermes.config import REPO_ROOT

    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    gw, px = compose["services"]["sh-gateway"], compose["services"]["egress-proxy"]
    assert compose["networks"]["app"]["internal"] is True
    assert gw["networks"] == ["app"] and "ports" not in gw  # nothing published, no way out
    assert set(px["networks"]) == {"app", "egress"} and px["ports"] == ["127.0.0.1:8787:8787"]
    assert gw["environment"]["HTTPS_PROXY"] == gw["environment"]["HTTP_PROXY"] == "http://egress-proxy:3128"
    assert "env_file" not in px and not any("KEY" in k for k in px["environment"])  # host names only
    assert "8787=sh-gateway:8787" in px["command"]


def test_the_isolation_check_overrides_leave_the_network_rule_alone():
    """make isolation-check lays these over docker-compose.yml: they may swap what sits in the gateway's
    seat and move the proxy's published port, never give the seat a network, a port or a way round
    the proxy."""
    import yaml

    from secure_hermes.config import REPO_ROOT

    class Loader(yaml.SafeLoader):
        pass

    for tag in ("!reset", "!override"):
        Loader.add_constructor(
            tag,
            lambda loader, node: (
                loader.construct_sequence(node)
                if isinstance(node, yaml.SequenceNode)
                else loader.construct_scalar(node)
            ),
        )
    for name in ("isolation-check.compose.yml", "isolation-check.real.compose.yml"):
        doc = yaml.load((REPO_ROOT / "deploy" / name).read_text(), Loader=Loader)
        gw, px = doc["services"]["sh-gateway"], doc["services"]["egress-proxy"]
        assert "networks" not in gw and "ports" not in gw and "networks" not in px, name
        assert not any(k.endswith("_PROXY") for k in (gw.get("environment") or {})), name
        assert px["ports"] == ["127.0.0.1:18787:8787"], name  # loopback only, beside a native gateway on :8787
        assert "networks" not in doc, name
