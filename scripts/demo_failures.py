#!/usr/bin/env python3
"""Show two failure behaviours on a running gateway, for the demo (``make demo-failures``).

1. Malformed requests: five bodies that are not a valid chat request. Each must get a typed 4xx
   with an ``SH_`` code, never a 500.
2. Admission control (ADR-34): one signed-in user sends more model calls in a minute than the
   policy allows (``per_principal_per_minute``, 120). The calls over the limit must get
   ``429 SH_RATE_LIMITED`` with ``Retry-After``, while a second user is still served.

The rate-limit part makes about 125 short real model calls (a few US cents). The demo users are
their own principals, so nobody else's budget is touched. All text is synthetic.

    scripts/demo_failures.py                 both parts
    scripts/demo_failures.py --only malformed
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
SESSION = {"X-SH-Session": "demo-rate-limit"}
MALFORMED: list[tuple[str, bytes]] = [
    ("not JSON", b"{not json"),
    ("messages is a number", b'{"messages": 5}'),
    ("messages is empty", b'{"messages": []}'),
    ("a message without a role", b'{"messages": [{"content": "hi"}]}'),
    ("tool_calls is a string", b'{"messages": [{"role": "assistant", "content": "", "tool_calls": "x"}]}'),
]


def _body(user: str) -> dict:
    """A short Open request from the signed-in user ``user`` (the marker Open WebUI's pipe sends)."""
    return {
        "model": "secure-hermes",
        "max_tokens": 8,
        "messages": [
            {"role": "system", "content": f"[[SH-USER:{user}]]\nYou are a helpful assistant."},
            {"role": "user", "content": "Reply with the single word OK."},
        ],
    }


async def malformed(client: httpx.AsyncClient) -> bool:
    """Send each malformed body; True if every answer is a typed 4xx."""
    print("Malformed requests (each must be a typed 4xx, never a 500):")
    ok = True
    for name, raw in MALFORMED:
        headers = {"Content-Type": "application/json", "X-SH-Session": "demo-malformed"}
        r = await client.post("/v1/chat/completions", content=raw, headers=headers)
        try:
            code = r.json()["error"]["code"]
        except (ValueError, KeyError, TypeError):
            code = "(no typed error)"
        good = 400 <= r.status_code < 500 and str(code).startswith("SH_")
        ok &= good
        print(f"  {'PASS' if good else 'FAIL'}  {name:<28} -> {r.status_code} {code}")
    return ok


async def rate_limit(client: httpx.AsyncClient, calls: int, concurrency: int) -> bool:
    """One user over the per-minute limit is refused with Retry-After; another user is served."""
    print(f"\nAdmission control: {calls} calls in one minute from one user (the limit is 120):")
    gate = asyncio.Semaphore(concurrency)
    tally: collections.Counter[str] = collections.Counter()
    retry_after: list[str] = []

    async def one() -> None:
        async with gate:
            r = await client.post("/v1/chat/completions", json=_body("demoratelimit1"), headers=SESSION)
        code = ""
        if r.status_code != 200:
            try:
                code = " " + str(r.json()["error"]["code"])
            except (ValueError, KeyError, TypeError):
                code = ""
        tally[f"{r.status_code}{code}"] += 1
        if r.status_code == 429:
            retry_after.append(r.headers.get("Retry-After", ""))

    await asyncio.gather(*(one() for _ in range(calls)))
    for status, n in sorted(tally.items()):
        print(f"  {n:>4} x {status}")
    limited = tally.get("429 SH_RATE_LIMITED", 0)
    if retry_after:
        print(f"  Retry-After on a refusal: {retry_after[0]} s")
    other = await client.post("/v1/chat/completions", json=_body("demoratelimit2"), headers=SESSION)
    print(f"  a second user, at the same moment -> {other.status_code}")
    good = limited > 0 and all(retry_after) and other.status_code == 200 and not any(k.startswith("5") for k in tally)
    print(f"  {'PASS' if good else 'FAIL'}  refused over the limit with Retry-After; the other user served")
    return good


async def main() -> int:
    """Run the chosen parts against the gateway and return a process exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gateway", default="http://127.0.0.1:8787")
    parser.add_argument("--only", choices=["malformed", "rate-limit"])
    parser.add_argument("--calls", type=int, default=125)
    parser.add_argument("--concurrency", type=int, default=12)
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    key = (os.environ.get("SH_GATEWAY_KEYS") or "").split(",")[0].strip()
    if not key:
        print("SH_GATEWAY_KEYS is not set in .env")
        return 2
    headers = {"Authorization": f"Bearer {key}"}
    async with httpx.AsyncClient(base_url=args.gateway, headers=headers, timeout=120) as client:
        results = []
        if args.only in (None, "malformed"):
            results.append(await malformed(client))
        if args.only in (None, "rate-limit"):
            results.append(await rate_limit(client, args.calls, args.concurrency))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
