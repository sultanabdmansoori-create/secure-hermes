"""Live integration tests: real GLiNER, real Core42 (local lane), real Azure Foundry (cloud lane).

Run with ``make test-live`` (``pytest -m live``). Needs a filled ``.env``. Synthetic data only.
"""
from __future__ import annotations

import json
import os

import httpx
import pytest

from secure_hermes.app import build_gateway, create_app
from secure_hermes.config import load_settings
from secure_hermes.levels import Level

pytestmark = pytest.mark.live

MEMO = ("Memo: The Coastal Development Authority awarded the contract for Operation Blue Falcon to Oryx Gate "
        "Facilities for AED 58,405,000. Aisha Al Suwaidi, Director of Procurement, approved it on 27 July 2027. "
        "Payments go to AE28 0358 7241 1347 0534 546.\n\nQuestion: Which vendor won, and who approved it?")
ORIGINALS = ["Coastal Development Authority", "Operation Blue Falcon", "Oryx Gate Facilities", "AED 58,405,000",
             "Aisha Al Suwaidi", "27 July 2027", "AE28 0358 7241 1347 0534 546"]


@pytest.fixture
async def live(tmp_path):
    os.environ["SH_DB_PATH"] = str(tmp_path / "live.db")
    gw = build_gateway(load_settings())
    sent: list = []
    real_stream = gw.egress.stream

    async def recording_stream(messages, tools, max_tokens, **kwargs):
        sent.append(messages)
        async for ev in real_stream(messages, tools, max_tokens, **kwargs):
            yield ev

    gw.egress.stream = recording_stream
    app = create_app(gw)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://gw",
                                                                    timeout=90) as c:
        yield gw, c, sent


def _headers(gw, session):
    return {"Authorization": f"Bearer {next(iter(gw.settings.gateway_keys))}", "X-SH-Session": session}


async def test_live_confidential_round_trip(live):
    gw, client, sent = live
    r = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": MEMO}]},
                          headers=_headers(gw, "live-1"))
    assert r.status_code == 200, r.text
    assert r.headers["x-sh-lane"] == "cloud"
    assert Level[r.headers["x-sh-level"]] >= Level.CONFIDENTIAL
    payload = json.dumps(sent, ensure_ascii=False)
    assert [o for o in ORIGINALS if o in payload] == []
    answer = r.json()["choices"][0]["message"]["content"]
    assert "Oryx Gate Facilities" in answer and "Aisha Al Suwaidi" in answer


async def test_live_classifier_returns_level_with_confidence(live):
    gw, _, _ = live
    a = await gw.local.assess("Patient Fatima Al Nuaimi, Emirates ID 784-1985-1234567-1, diagnosis: diabetes.", [])
    assert a.level >= Level.SENSITIVE and 0.0 < a.confidence <= 1.0


async def test_live_secret_label_answered_locally(live):
    gw, client, sent = live
    r = await client.post("/v1/chat/completions",
                          json={"messages": [{"role": "user", "content": "SECRET\nSummarise: the drill is on Tuesday."}]},
                          headers=_headers(gw, "live-2"))
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local" and sent == []
