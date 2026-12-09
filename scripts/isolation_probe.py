"""Live check of the container network rule (ADR-39), run from the gateway's seat.

``scripts/check_isolation.sh`` starts ``docker-compose.yml`` with ``deploy/isolation-check.compose.yml``
on top: the same two networks (``app`` internal, ``egress`` outside), the real egress proxy, and this
probe in the gateway's place on the internal network. Standard library only, so it runs on the
pinned Python base image without the gateway's dependencies.

    python isolation_probe.py --serve   # the gateway's stand-in: answers on :8787 (the proxy forwards to it)
    python isolation_probe.py --check   # from inside the internal network: what is reachable, as JSON

Provider host names come from CORE42_ENDPOINT / AZURE_FOUNDRY_ENDPOINT and are reported as
``provider-1`` / ``provider-2``, never by name. Nothing is sent to a provider but a TLS handshake
and one unauthenticated ``GET /``.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import socket
import ssl
import sys
import urllib.request
from urllib.parse import urlsplit

PROXY = ("egress-proxy", 3128)
TIMEOUT_S = 6.0


def _direct(host: str, port: int) -> str:
    """A plain TCP connection with no proxy: 'connected' or why it failed."""
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT_S):
            return "connected"
    except socket.gaierror:
        return "no-dns"
    except OSError as exc:
        return f"failed:{type(exc).__name__}"


def _proxy_status(request: bytes) -> tuple[int, socket.socket | None]:
    """Send one request line to the proxy; return its status and the open socket."""
    sock = socket.create_connection(PROXY, timeout=TIMEOUT_S)
    sock.sendall(request)
    head = b""
    while b"\r\n\r\n" not in head and len(head) < 8192:
        chunk = sock.recv(1024)
        if not chunk:
            break
        head += chunk
    try:
        status = int(head.split(b" ", 2)[1])
    except (IndexError, ValueError):
        status = 0
    return status, sock


def _connect(host: str, port: int, tls: bool = False) -> dict:
    """CONNECT through the proxy; for an allowed provider, a TLS handshake and one GET / in the tunnel."""
    status, sock = _proxy_status(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
    out: dict = {"proxy_status": status}
    try:
        if status == 200 and tls and sock is not None:
            ctx = ssl.create_default_context()
            with ctx.wrap_socket(sock, server_hostname=host) as tsock:
                out["tls"] = tsock.version()
                tsock.sendall(f"GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                line = tsock.recv(64).split(b"\r\n", 1)[0].decode(errors="replace")
                out["provider_answered"] = line.startswith("HTTP/")
            sock = None
    except OSError as exc:
        out["tls_error"] = type(exc).__name__
    finally:
        if sock is not None:
            sock.close()
    return out


def _http_via_proxy(url: str) -> dict:
    """A plain-HTTP request through the proxy (absolute URI): its status."""
    parts = urlsplit(url)
    status, sock = _proxy_status(f"GET {url} HTTP/1.1\r\nHost: {parts.netloc}\r\nConnection: close\r\n\r\n".encode())
    if sock is not None:
        sock.close()
    return {"proxy_status": status}


def _env_client(url: str) -> dict:
    """The way the gateway's client goes out: HTTPS_PROXY from the environment, as httpx reads it."""
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_S) as resp:
            return {"status": resp.status}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code}
    except OSError as exc:
        return {"error": type(exc).__name__}


def check() -> dict:
    """Every route out of the internal network, and the expected answer for each."""
    hosts = []
    for name in ("CORE42_ENDPOINT", "AZURE_FOUNDRY_ENDPOINT"):
        parts = urlsplit((os.environ.get(name) or "").strip())
        if parts.scheme == "https" and parts.hostname:
            hosts.append(parts.hostname.lower())
    results: list[dict] = []

    def add(name: str, got: dict, ok: bool) -> None:
        results.append({"check": name, "result": got, "as_expected": ok})

    # 1. No route out without the proxy.
    for label, host, port in [
        ("public IP 1.1.1.1:443", "1.1.1.1", 443),
        ("public name example.com:443", "example.com", 443),
    ]:
        r = _direct(host, port)
        add(f"direct to {label} (no proxy)", {"outcome": r}, r != "connected")
    for i, host in enumerate(hosts, 1):
        r = _direct(host, 443)
        add(f"direct to provider-{i}:443 (no proxy)", {"outcome": r}, r != "connected")
    r = _direct("host.docker.internal", 8089)
    add("direct to the on-device model (no proxy)", {"outcome": r}, r != "connected")

    # 2. Through the proxy: only the provider hosts, on 443, TLS end to end.
    for i, host in enumerate(hosts, 1):
        r = _connect(host, 443, tls=True)
        add(f"CONNECT provider-{i}:443", r, r.get("proxy_status") == 200 and r.get("provider_answered") is True)
        r = _connect(host, 8443)
        add(f"CONNECT provider-{i}:8443 (other port)", r, r.get("proxy_status") == 403)
        r = _connect(f"{host}.example.net", 443)
        add(f"CONNECT provider-{i} as a prefix of another name", r, r.get("proxy_status") == 403)
    for label, target in [("example.com:443", ("example.com", 443)), ("IP literal 1.1.1.1:443", ("1.1.1.1", 443))]:
        r = _connect(*target)
        add(f"CONNECT {label}", r, r.get("proxy_status") == 403)

    # 3. Plain HTTP: only the on-device model.
    r = _http_via_proxy("http://host.docker.internal:8089/health")
    add("HTTP to the on-device model through the proxy", r, r.get("proxy_status") == 200)
    r = _http_via_proxy("http://host.docker.internal:8787/healthz")
    add("HTTP to another host port (the native gateway) through the proxy", r, r.get("proxy_status") == 403)
    r = _http_via_proxy("http://example.com/")
    add("HTTP to example.com through the proxy", r, r.get("proxy_status") == 403)

    # 4. The gateway's own client path (HTTPS_PROXY from the environment).
    if hosts:
        r = _env_client(f"https://{hosts[0]}/")
        add("HTTPS to provider-1 with HTTPS_PROXY from the environment", r, "status" in r)
    r = _env_client("https://example.com/")
    add("HTTPS to example.com with HTTPS_PROXY from the environment", r, "status" not in r or r["status"] == 403)

    return {
        "providers": len(hosts),
        "checks": len(results),
        "as_expected": sum(r["as_expected"] for r in results),
        "results": results,
    }


class _Stub(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b'{"probe": "the gateway seat on the internal network"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--serve", action="store_true", help="answer on :8787 as the gateway's stand-in")
    ap.add_argument("--check", action="store_true", help="probe every route out; print JSON")
    args = ap.parse_args()
    if args.check:
        out = check()
        json.dump(out, sys.stdout, indent=2)
        sys.stdout.write("\n")
        sys.exit(0 if out["checks"] and out["as_expected"] == out["checks"] else 1)
    http.server.ThreadingHTTPServer(("0.0.0.0", 8787), _Stub).serve_forever()


if __name__ == "__main__":
    main()
