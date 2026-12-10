"""The local lane on the device (ADR-36): the architecture's Qwen3.5-9B on this machine classifies,
finds residual spans and answers local-only turns, through the same contract as Core42 did.

The central assertions: the classification call is the same schema-constrained call with
log-probability confidence; a Secret turn is answered on the device with no Core42 or cloud call;
answers never take the last server slot, so classification never waits behind them; and the
settings pick the lane explicitly.
"""

from __future__ import annotations

import asyncio
import json
import math

import httpx
import pytest

from secure_hermes.app import build_gateway, create_app
from secure_hermes.attachments.service import DocumentService
from secure_hermes.attachments.vision import ImageReader
from secure_hermes.audit import AuditStore
from secure_hermes.config import ConfigError, load_settings
from secure_hermes.device_model import DeviceLocalModel, DeviceModel
from secure_hermes.gateway import Gateway
from secure_hermes.guard import EgressGuard
from secure_hermes.levels import Level
from secure_hermes.local_model import LocalModel
from secure_hermes.metrics import Metrics
from secure_hermes.policy import Policy
from secure_hermes.sanitizer.dictionary import Allowlist, Dictionary
from secure_hermes.sanitizer.pipeline import Sanitizer
from secure_hermes.vault import VaultStore

from .conftest import GATEWAY_KEY, chat, headers, sid

URL = "http://127.0.0.1:8089/v1"


def _assessment_reply(level: str = "CONFIDENTIAL", p: float = 0.9, spans=None, timings=None) -> dict:
    """A llama-server answer to the classification call: the JSON content and its token log-probs,
    split the way Qwen's tokenizer splits the level value (first token carries the alternatives)."""
    spans = spans or []
    content = json.dumps({"level": level, "spans": spans}, separators=(",", ":"))
    head, rest = content.split(level, 1)
    first = level[:4]
    tokens = [
        {"token": head, "logprob": 0.0, "top_logprobs": []},
        {
            "token": first,
            "logprob": math.log(p),
            "top_logprobs": [
                {"token": first, "logprob": math.log(p)},
                {"token": "OPEN" if level != "OPEN" else "CONF", "logprob": math.log(1 - p)},
            ],
        },
        {"token": level[4:] + rest, "logprob": 0.0, "top_logprobs": []},
    ]
    return {
        "choices": [{"message": {"content": content}, "finish_reason": "stop", "logprobs": {"content": tokens}}],
        "usage": {"prompt_tokens": 160, "completion_tokens": 20},
        "timings": timings or {"cache_n": 120, "prompt_n": 40},
    }


def _answer_reply(text: str = "Answered on the device.") -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 6},
    }


class LlamaServer:
    """A scripted llama-server: classification calls (those with a response_format) get an
    assessment, other calls an answer. Records every request body."""

    def __init__(self, level: str = "CONFIDENTIAL"):
        self.level = level
        self.bodies: list[dict] = []
        self.headers: list[httpx.Headers] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen3.5-9b"}]})
        body = json.loads(request.content)
        self.bodies.append(body)
        self.headers.append(request.headers)
        if "response_format" in body:
            return httpx.Response(200, json=_assessment_reply(self.level))
        return httpx.Response(200, json=_answer_reply())

    def calls(self, kind: str) -> list[dict]:
        """The bodies of the classification ("classify") or answer ("answer") calls."""
        return [b for b in self.bodies if ("response_format" in b) == (kind == "classify")]


def _device(server, parallel: int = 2) -> DeviceModel:
    client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return DeviceModel(URL, "qwen3.5-9b", client=client, parallel=parallel)


# ---------------------------------------------------------------- the client


async def test_classification_on_the_device_is_the_schema_call_with_log_prob_confidence():
    server = LlamaServer()
    device = _device(server)
    device.metrics = Metrics()
    lane = DeviceLocalModel(device)
    a = await lane.assess("Memo: the award went to Oryx Gate Facilities.", ["AED 58,405,000"])
    assert a.level is Level.CONFIDENTIAL and a.confidence == pytest.approx(0.9)
    assert a.distribution and a.distribution[Level.OPEN] == pytest.approx(0.1)
    body = server.calls("classify")[0]
    assert body["model"] == "qwen3.5-9b" and body["temperature"] == 0 and body["logprobs"] is True
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "AED 58,405,000" in body["messages"][1]["content"]  # already-masked values are named, as on Core42
    assert "api-key" not in server.headers[0] and "authorization" not in server.headers[0]
    m = device.metrics
    assert m.value("sh_local_calls_total", stage="classify", outcome="ok") == 1
    assert m.value("sh_local_prompt_tokens_total", cache="hit") == 120
    assert m.value("sh_local_prompt_tokens_total", cache="miss") == 40
    assert "sh_local_stage_seconds_bucket" in m.render()


async def test_answer_on_the_device_is_labelled_and_gets_a_useful_output_budget():
    server = LlamaServer()
    lane = DeviceLocalModel(_device(server))
    res = await lane.answer([{"role": "user", "content": "SECRET\nWho approved it?"}], None, 64)
    assert res["model"] == "device:qwen3.5-9b" and res["message"]["content"] == "Answered on the device."
    assert server.calls("answer")[0]["max_tokens"] == 256
    assert await lane.health() is True


async def test_answers_leave_one_slot_free_for_classification():
    """With two server slots, a second answer waits for the first while a classification runs at
    once: the architecture's "text masking first" (§G) on a server without priorities."""
    release = asyncio.Event()
    in_flight = {"answer": 0, "max_answer": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "response_format" in body:
            return httpx.Response(200, json=_assessment_reply())
        in_flight["answer"] += 1
        in_flight["max_answer"] = max(in_flight["max_answer"], in_flight["answer"])
        await release.wait()
        in_flight["answer"] -= 1
        return httpx.Response(200, json=_answer_reply())

    device = DeviceModel(URL, "qwen3.5-9b", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    lane = DeviceLocalModel(device)
    msgs = [{"role": "user", "content": "Hi"}]
    answers = [asyncio.create_task(lane.answer(msgs, None, 100)) for _ in range(2)]
    await asyncio.sleep(0.05)
    assessment = await asyncio.wait_for(lane.assess("Public opening hours?", []), timeout=2)
    assert assessment.level is Level.CONFIDENTIAL  # classified while an answer holds a slot
    assert in_flight["answer"] == 1  # the second answer is waiting for the gateway's slot
    release.set()
    await asyncio.gather(*answers)
    assert in_flight["max_answer"] == 1 and device.answer_slots == 1
    assert DeviceModel(URL, "q", parallel=3).answer_slots == 2 and DeviceModel(URL, "q", parallel=1).answer_slots == 1


async def test_the_shared_device_client_closes_once():
    device = _device(LlamaServer())
    lane = DeviceLocalModel(device)
    await lane.aclose()
    await device.aclose()  # the Sovereign lane's close after the local lane's: no error


# ---------------------------------------------------------------- the gateway


async def _no_vision(deployment, body, timeout_s):
    raise AssertionError("no image in these turns")


@pytest.fixture
def lane_gateway(settings, fakes) -> tuple[Gateway, LlamaServer]:
    ner, _core42, egress = fakes
    server = LlamaServer(level="SECRET")
    device = _device(server)
    lane = DeviceLocalModel(device)
    policy = Policy(settings.policy_path)
    dictionary, allowlist = Dictionary(settings.dictionary_dir), Allowlist(settings.allowlist_path)
    gw = Gateway(
        settings,
        policy,
        Sanitizer(policy, dictionary, allowlist, ner, lane),
        EgressGuard(policy, dictionary, allowlist, ner),
        egress,
        lane,
        VaultStore(),
        AuditStore(settings.db_path),
        DocumentService(policy, ImageReader(_no_vision, "vision-dep")),
        device,
    )
    device.metrics = gw.metrics
    return gw, server


async def test_a_secret_turn_is_classified_and_answered_on_the_device(lane_gateway, fakes):
    gw, server = lane_gateway
    _, core42, egress = fakes
    app = create_app(gw)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        r = await c.post(
            "/v1/chat/completions",
            json=chat("Memo: the drill at Site Falcon is on 12 June.\n\nWhen is the drill?"),
            headers=headers("lane1"),
        )
        record = gw.audit.session_requests(sid("lane1"))[0]
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert r.json()["choices"][0]["message"]["content"] == "Answered on the device."
    assert len(server.calls("classify")) >= 2  # the start-up warm-up and this turn
    assert len(server.calls("answer")) == 1
    assert not core42.assess_calls and not core42.answer_calls and not egress.calls  # nothing left the machine
    assert record["model"] == "local:device:qwen3.5-9b" and record["level"] == "SECRET"
    assert gw.metrics.value("sh_local_calls_total", stage="answer", outcome="ok") == 1


async def test_the_device_down_fails_closed_with_the_local_only_error(lane_gateway, fakes):
    gw, _ = lane_gateway

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    gw.device._client = httpx.AsyncClient(transport=httpx.MockTransport(down))
    gw.device._health = None
    app = create_app(gw)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        r = await c.post("/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers())
    assert r.status_code == 503 and r.json()["error"]["code"] == "SH_LOCAL_ONLY_UNAVAILABLE"
    assert not fakes[2].calls  # the cloud fake: nothing was sent outside


# ---------------------------------------------------------------- configuration


@pytest.fixture
def online_env(monkeypatch, tmp_path):
    """Real (not simulated) endpoints, never contacted: the composition root only builds clients."""
    monkeypatch.setenv("CORE42_ENDPOINT", "https://core42.invalid")
    monkeypatch.setenv("CORE42_API_KEY", "k")
    monkeypatch.setenv("AZURE_FOUNDRY_ENDPOINT", "https://foundry.invalid")
    monkeypatch.setenv("AZURE_FOUNDRY_API_KEY", "k")
    for var in (
        "SH_OFFLINE",
        "SH_LOCAL_LANE",
        "SH_DEVICE_MODEL_URL",
        "SH_DEVICE_MODEL_NAME",
        "SH_DEVICE_PARALLEL",
        "SH_DEVICE_VISION",
        "SH_DEVICE_ASSESS_TIMEOUT_S",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SH_GATEWAY_KEYS", GATEWAY_KEY)
    monkeypatch.setenv("SH_DB_PATH", str(tmp_path / "audit.db"))
    monkeypatch.setenv("SH_NER", "off")
    return monkeypatch


def test_the_lane_is_core42_unless_the_device_is_asked_for(online_env):
    assert load_settings().local_lane == "core42"  # no device model configured
    online_env.setenv("SH_DEVICE_MODEL_URL", URL)
    assert load_settings().local_lane == "core42"  # ADR-40: the device then answers Sovereign turns only
    online_env.setenv("SH_LOCAL_LANE", "auto")
    assert load_settings().local_lane == "device"  # auto: the device model when it is here
    online_env.setenv("SH_LOCAL_LANE", "device")
    assert load_settings().local_lane == "device"
    online_env.setenv("SH_LOCAL_LANE", "core42")
    assert load_settings().local_lane == "core42"
    online_env.setenv("SH_LOCAL_LANE", "gpu")
    with pytest.raises(ConfigError, match="SH_LOCAL_LANE"):
        load_settings()
    online_env.delenv("SH_DEVICE_MODEL_URL")
    online_env.setenv("SH_LOCAL_LANE", "device")
    with pytest.raises(ConfigError, match="SH_DEVICE_MODEL_URL"):
        load_settings()


def test_the_composition_root_wires_the_device_lane(online_env):
    online_env.setenv("SH_LOCAL_LANE", "device")
    online_env.setenv("SH_DEVICE_MODEL_URL", URL)
    online_env.setenv("SH_DEVICE_PARALLEL", "3")
    online_env.setenv("SH_DEVICE_ASSESS_TIMEOUT_S", "12")
    gw = build_gateway(load_settings())
    assert isinstance(gw.local, DeviceLocalModel) and gw.local.device is gw.device
    assert gw.sanitizer.local is gw.local and gw.local._timeout == 12.0
    assert gw.device.answer_slots == 2 and gw.device.metrics is gw.metrics
    reader = gw.documents.reader
    assert isinstance(reader._complete.__self__, LocalModel)  # images: Core42 without a vision projector
    assert not isinstance(reader._complete.__self__, DeviceLocalModel)
    online_env.setenv("SH_DEVICE_VISION", "1")
    gw = build_gateway(load_settings())
    assert gw.documents.reader._complete == gw.device.vision_complete
    assert gw.documents.reader.deployment == "qwen3.5-9b"
    online_env.setenv("SH_LOCAL_LANE", "core42")
    gw = build_gateway(load_settings())
    assert type(gw.local) is LocalModel and isinstance(gw.device, DeviceModel)  # Sovereign still on the device
    # ADR-40: with Core42 as the lane, ordinary images go to Core42; Sovereign ones stay on the device.
    assert gw.documents.reader.deployment == load_settings().local_vision_deployment
    assert isinstance(gw.documents.reader._complete.__self__, LocalModel)
    assert gw._device_documents is not None
    assert gw._device_documents.reader._complete == gw.device.vision_complete


def test_local_answers_go_where_models_json_says(online_env, tmp_path):
    """config/models.json local.answer_provider (ADR-40): the repo's config sends local answers to
    Foundry's gpt-5.6-sol; "core42" keeps them on Core42; anything else stops the gateway starting."""
    import json
    import shutil

    from secure_hermes.config import REPO_ROOT

    settings = load_settings()
    assert settings.local_answer_provider == "foundry" and settings.local_answer_deployment == "gpt-5.6-sol"
    gw = build_gateway(settings)
    assert gw.local._answer_ep == settings.cloud and gw.local.detect_deployment == "gpt-4o"
    config = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", config)
    doc = json.loads((config / "models.json").read_text())
    doc["local"]["answer_provider"] = "core42"
    (config / "models.json").write_text(json.dumps(doc))
    online_env.setenv("SH_CONFIG_DIR", str(config))
    assert build_gateway(load_settings()).local._answer_ep is None
    doc["local"]["answer_provider"] = "elsewhere"
    (config / "models.json").write_text(json.dumps(doc))
    with pytest.raises(ConfigError, match="answer_provider"):
        load_settings()
