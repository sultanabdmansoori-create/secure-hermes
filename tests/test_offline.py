"""Offline mode (SH_OFFLINE=1): the system runs end to end with simulated model services."""

from __future__ import annotations

import httpx
import pytest

from secure_hermes.app import build_gateway, create_app
from secure_hermes.config import load_settings
from secure_hermes.offline import OfflineCloud, OfflineLocal

from .conftest import GATEWAY_KEY, FakeNer, chat, headers

MEMO = "Memo: Aisha Al Suwaidi (Emirates ID 784-1990-1234567-6) approved the award. Who approved it?"


@pytest.fixture
def offline_env(monkeypatch, tmp_path):
    for var in ("CORE42_ENDPOINT", "CORE42_API_KEY", "AZURE_FOUNDRY_ENDPOINT", "AZURE_FOUNDRY_API_KEY"):
        monkeypatch.setenv(var, "")
    monkeypatch.setenv("SH_OFFLINE", "1")
    monkeypatch.setenv("SH_GATEWAY_KEYS", GATEWAY_KEY)
    monkeypatch.setenv("SH_DB_PATH", str(tmp_path / "audit.db"))
    monkeypatch.setenv("SH_NER", "off")


def test_offline_settings_need_no_provider_keys(offline_env):
    settings = load_settings()
    assert settings.offline
    gw = build_gateway(settings)
    assert isinstance(gw.local, OfflineLocal) and isinstance(gw.egress, OfflineCloud)


def test_without_offline_mode_provider_keys_are_required(offline_env, monkeypatch):
    from secure_hermes.config import ConfigError

    monkeypatch.setenv("SH_OFFLINE", "")
    with pytest.raises(ConfigError, match="SH_OFFLINE"):
        load_settings()


async def test_offline_round_trip_masks_and_restores(offline_env):
    gw = build_gateway(load_settings())
    gw.sanitizer.ner = gw.guard.ner = FakeNer()  # GLiNER is not loaded in the unit tests
    app = create_app(gw)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        ready = (await c.get("/readyz")).json()
        r = await c.post("/v1/chat/completions", json=chat(MEMO), headers=headers("off1"))
        receipt = (await c.get("/admin/sessions/off1/requests", headers=headers())).json()["requests"][0]
    assert ready["mode"] == "offline-simulated"
    answer = r.json()["choices"][0]["message"]["content"]
    assert r.headers["x-sh-lane"] == "cloud" and "Simulated cloud answer" in answer
    assert "Aisha Al Suwaidi" in answer and "784-1990-1234567-6" in answer  # restored for the user
    sent = " ".join(m["text"] for m in receipt["sent_to_cloud"])
    assert "Aisha Al Suwaidi" not in sent and "784-1990-1234567-6" not in sent and "[PERSON_1]" in sent


async def test_offline_secret_turn_stays_local(offline_env):
    gw = build_gateway(load_settings())
    gw.sanitizer.ner = gw.guard.ner = FakeNer()
    app = create_app(gw)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        r = await c.post("/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers())
    assert r.headers["x-sh-lane"] == "local"
    assert "Simulated local answer" in r.json()["choices"][0]["message"]["content"]
