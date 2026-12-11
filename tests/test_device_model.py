"""The strict Sovereign lane (ADR-33): with an on-device model configured, a turn marked
Sovereign is classified without Core42 and answered on this machine; nothing leaves it.

The central assertion: on such a turn neither the Core42 fake (classifier, answer, vision) nor the
cloud fake is called, and the receipt names the on-device model.
"""

from __future__ import annotations

import base64
import dataclasses
import json

import httpx
import pytest

from secure_hermes.app import build_gateway, create_app
from secure_hermes.attachments.service import DocumentService
from secure_hermes.attachments.vision import ImageReader
from secure_hermes.audit import AuditStore
from secure_hermes.config import ConfigError, load_settings
from secure_hermes.device_model import DeviceModel, strip_thinking
from secure_hermes.egress import ProviderError
from secure_hermes.gateway import Gateway
from secure_hermes.guard import EgressGuard
from secure_hermes.levels import Level
from secure_hermes.local_model import LocalModelFiltered, LocalModelInvalid, LocalModelUnavailable
from secure_hermes.policy import Policy
from secure_hermes.sanitizer.dictionary import Allowlist, Dictionary
from secure_hermes.sanitizer.pipeline import Sanitizer, has_local_only_marker, without_local_only_marker
from secure_hermes.vault import VaultStore

from . import fixtures_files as F
from .conftest import GATEWAY_KEY, chat, headers, sid

MARKER = "[[SH-LOCAL-ONLY]]"
MEMO = (
    "CONFIDENTIAL\nMemo: The Coastal Development Authority awarded the contract to Oryx Gate Facilities for "
    "AED 58,405,000. Aisha Al Suwaidi (Emirates ID 784-1990-1234567-6) approved it on 27 July 2027.\n\n"
    "Question: who approved the award?"
)
ARABIC = "سري\nمذكرة: وافق خالد الشامسي على عقد أنظمة لؤلؤة الصحراء بقيمة 58,405,000 درهم. من وافق؟"


def sovereign(content: str, **extra) -> dict:
    """A turn as the portal sends it with the Sovereign switch on: the marker in the system prompt."""
    return {
        "messages": [
            {"role": "system", "content": f"{MARKER}\nYou are a helpful assistant."},
            {"role": "user", "content": content},
        ],
        **extra,
    }


class FakeDevice:
    """Scripted on-device model. ``down`` simulates llama-server not running."""

    def __init__(self):
        self.model_name = "qwen3.5-9b"
        self.base_url = "http://127.0.0.1:8089/v1"
        self.down = False
        self.answer_text = "Aisha Al Suwaidi approved it."
        self.answer_tool_calls = None
        self.calls: list[dict] = []
        self.vision_calls = 0

    async def vision_complete(self, deployment, body, timeout_s):
        """The device's own image reading (a vision projector loaded, SH_DEVICE_VISION=1)."""
        self.vision_calls += 1
        content = json.dumps({"text_in_image": "DEVICE VISION TEXT", "description": "x", "elements": {}})
        return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

    async def answer(self, messages, tools, max_tokens, timeout_s=None):
        self.calls.append({"messages": messages, "tools": tools, "max_tokens": max_tokens})
        if self.down:
            raise LocalModelUnavailable("device model unreachable: ConnectError")
        msg = {"role": "assistant", "content": self.answer_text}
        if self.answer_tool_calls:
            msg["tool_calls"] = self.answer_tool_calls
        return {
            "message": msg,
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 40, "completion_tokens": 8},
            "model": self.model_name,
        }

    async def health(self):
        return not self.down

    async def aclose(self):
        pass


class RecordingVision:
    """The Core42 vision call the image reader makes; a Sovereign turn must never reach it."""

    def __init__(self):
        self.calls = 0

    async def __call__(self, deployment, body, timeout_s):
        self.calls += 1
        content = json.dumps({"text_in_image": "VLM TEXT", "description": "x", "elements": {}})
        return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}


@pytest.fixture
def device():
    return FakeDevice()


@pytest.fixture
def vision():
    return RecordingVision()


@pytest.fixture
def device_gateway(settings, fakes, device, vision) -> Gateway:
    ner, local, egress = fakes
    policy = Policy(settings.policy_path)
    dictionary, allowlist = Dictionary(settings.dictionary_dir), Allowlist(settings.allowlist_path)
    return Gateway(
        settings,
        policy,
        Sanitizer(policy, dictionary, allowlist, ner, local),
        EgressGuard(policy, dictionary, allowlist, ner),
        egress,
        local,
        VaultStore(),
        AuditStore(settings.db_path),
        DocumentService(policy, ImageReader(vision, "vision-dep")),
        device,
    )


@pytest.fixture
async def dclient(device_gateway):
    app = create_app(device_gateway)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        yield c


def nothing_left(fakes, vision=None) -> bool:
    """No call to Core42 (classify, answer, vision) and none to the cloud model."""
    _, local, egress = fakes
    return not local.assess_calls and not local.answer_calls and not egress.calls and not (vision and vision.calls)


# ---------------------------------------------------------------- the gateway


@pytest.mark.parametrize("content", [MEMO, ARABIC])
async def test_sovereign_turn_is_classified_and_answered_on_the_device(dclient, fakes, device, device_gateway, content):
    r = await dclient.post("/v1/chat/completions", json=sovereign(content), headers=headers("dev1"))
    assert r.status_code == 200, r.text
    assert nothing_left(fakes)  # no classifier call, no Core42 answer, nothing to the cloud model
    assert r.headers["x-sh-lane"] == "local"
    body = r.json()
    assert body["choices"][0]["message"]["content"] == "Aisha Al Suwaidi approved it."
    assert body["model"] == "secure-hermes/local:device:qwen3.5-9b"
    # The device model got the original text, without the gateway's marker.
    sent = json.dumps(device.calls[0]["messages"], ensure_ascii=False)
    assert content.splitlines()[1][:20] in sent and MARKER not in sent

    receipt = (await dclient.get("/admin/sessions/dev1/requests", headers=headers())).json()["requests"][0]
    assert receipt["model"] == "local:device:qwen3.5-9b"
    assert receipt["decision"] == "LOCAL_ONLY" and receipt["reason"] == "user_requested_local"
    assert receipt["level_source"].startswith("sovereign")
    assert receipt["masked_spans"]  # the detectors ran on the device: the receipt counts what they found
    assert receipt["sent_to_cloud"] is None and receipt["cost_usd"] is None
    assert device_gateway.audit.states(receipt["request_id"])[-1] == "LOCAL_DONE"


async def test_sovereign_level_comes_from_the_floors_or_the_default(dclient, fakes):
    plain = await dclient.post(
        "/v1/chat/completions", json=sovereign("What is a data processor?"), headers=headers("lv1")
    )
    assert plain.headers["x-sh-level"] == "CONFIDENTIAL"  # the policy's default level: never classified
    with_id = await dclient.post(
        "/v1/chat/completions", json=sovereign("Check Emirates ID 784-1990-1234567-6."), headers=headers("lv2")
    )
    assert with_id.headers["x-sh-level"] == "SENSITIVE"  # the ID rule floor
    receipt = (await dclient.get("/admin/sessions/lv2/requests", headers=headers())).json()["requests"][0]
    assert receipt["level_source"] == "sovereign, rule:ID"
    assert nothing_left(fakes)


async def test_device_down_refuses_the_sovereign_turn_and_sends_nothing(dclient, fakes, device):
    device.down = True
    r = await dclient.post("/v1/chat/completions", json=sovereign(MEMO), headers=headers("down1"))
    assert r.status_code == 503
    err = r.json()["error"]
    assert err["code"] == "SH_LOCAL_ONLY_UNAVAILABLE" and err["retryable"] is True
    assert "on-device model" in err["message"]
    assert len(device.calls) == 1 and nothing_left(fakes)  # no fallback to Core42 or the cloud


async def test_device_down_streamed_ends_with_the_error_and_sends_nothing(dclient, fakes, device):
    device.down = True
    r = await dclient.post("/v1/chat/completions", json=sovereign(MEMO, stream=True), headers=headers("down2"))
    assert r.status_code == 503 and r.json()["error"]["code"] == "SH_LOCAL_ONLY_UNAVAILABLE"
    assert nothing_left(fakes)


async def test_without_the_marker_the_path_is_unchanged(dclient, fakes, device):
    _, local, egress = fakes
    r = await dclient.post("/v1/chat/completions", json=chat(MEMO.replace("CONFIDENTIAL\n", "")), headers=headers("n1"))
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "cloud"
    assert len(local.assess_calls) == 1 and len(egress.calls) == 1 and device.calls == []
    assert "Aisha Al Suwaidi" not in egress.payload_text()


async def test_other_local_turns_still_use_the_local_lane_model(dclient, fakes, device):
    """Secret (and kill-switch, fail-closed) turns without the marker keep Core42 (ADR-6)."""
    _, local, egress = fakes
    r = await dclient.post(
        "/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers("sec1")
    )
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert len(local.answer_calls) == 1 and device.calls == [] and egress.calls == []
    receipt = (await dclient.get("/admin/sessions/sec1/requests", headers=headers())).json()["requests"][0]
    assert receipt["model"] == "local:fake-local"


async def test_a_filtered_local_answer_is_answered_on_the_device(dclient, fakes, device):
    """ADR-40: when the provider's content filter rejects a Secret turn's local answer, the
    on-device model answers it; nothing goes to the cloud lane."""
    _, local, egress = fakes
    local.answer_error = LocalModelFiltered("local model content filter rejected the prompt")
    r = await dclient.post(
        "/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers("flt1")
    )
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert r.json()["choices"][0]["message"]["content"] == device.answer_text
    assert len(local.answer_calls) == 1 and len(device.calls) == 1 and egress.calls == []
    receipt = (await dclient.get("/admin/sessions/flt1/requests", headers=headers())).json()["requests"][0]
    assert receipt["model"] == "local:device:qwen3.5-9b"


@pytest.mark.parametrize("error", [LocalModelUnavailable("down"), LocalModelInvalid("no choices")])
async def test_a_failed_local_answer_is_answered_on_the_device(dclient, fakes, device, error):
    """An outage or an invalid answer of the local-lane answer model moves the turn to the device
    too: the fallback only ever goes towards the machine."""
    _, local, egress = fakes
    local.answer_error = error
    r = await dclient.post(
        "/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers("out1")
    )
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert len(local.answer_calls) == 1 and len(device.calls) == 1 and egress.calls == []
    receipt = (await dclient.get("/admin/sessions/out1/requests", headers=headers())).json()["requests"][0]
    assert receipt["model"] == "local:device:qwen3.5-9b"


async def test_a_device_failure_after_the_fallback_fails_closed(dclient, fakes, device):
    """When the device cannot answer either, the turn ends in 503; a filtered request is not retryable."""
    _, local, egress = fakes
    local.answer_error, device.down = LocalModelFiltered("filtered"), True
    r = await dclient.post("/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers())
    assert r.status_code == 503 and r.json()["error"]["code"] == "SH_LOCAL_ONLY_UNAVAILABLE"
    assert len(device.calls) == 1 and egress.calls == []


def _events(gateway: Gateway, action: str) -> list[dict]:
    """The details of the audit events with this action, oldest first."""
    rows = gateway.audit._db.execute("SELECT detail FROM audit_event WHERE action = ? ORDER BY event_id", (action,))
    return [json.loads(detail) for (detail,) in rows]


async def test_a_fail_closed_turn_never_reaches_an_answer_model_at_the_cloud_provider(
    dclient, device_gateway, fakes, device
):
    """ADR-40: with local answers at the cloud provider, a turn that is local because a safeguard
    failed (here the classifier) is answered on the device, not by that provider in plaintext."""
    _, local, egress = fakes
    local.answer_provider = "foundry"
    local.assess_error = LocalModelUnavailable("down")
    r = await dclient.post("/v1/chat/completions", json=chat(MEMO), headers=headers("sg1"))
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert local.answer_calls == [] and len(device.calls) == 1 and egress.calls == []
    assert _events(device_gateway, "local.moved_to_device") == [{"level": "SENSITIVE", "why": "safeguard"}]
    assert _events(device_gateway, "local.answered") == [{"provider": "device", "reason": "classifier_unavailable"}]


async def test_a_secret_turn_still_goes_to_the_answer_model_at_the_cloud_provider(
    dclient, device_gateway, fakes, device
):
    """Level routing is not a safeguard: a Secret turn is answered by the configured answer model,
    and the audit names the party that received it."""
    _, local, egress = fakes
    local.answer_provider = "foundry"
    r = await dclient.post("/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers())
    assert r.status_code == 200 and len(local.answer_calls) == 1 and device.calls == [] and egress.calls == []
    assert _events(device_gateway, "local.answered") == [{"provider": "foundry", "reason": "policy"}]


async def test_a_turn_raised_to_secret_by_low_confidence_is_answered_on_the_device(
    dclient, device_gateway, fakes, device
):
    """A Secret the classifier chose goes to the answer model; a Secret reached only because the
    classifier was unsure of Sensitive is a precaution, and stays on this machine (ADR-41)."""
    _, local, egress = fakes
    local.answer_provider = "foundry"
    local.level, local.confidence, local.distribution = Level.SENSITIVE, 0.4, None
    r = await dclient.post("/v1/chat/completions", json=chat(MEMO), headers=headers("lc1"))
    assert r.status_code == 200 and r.headers["x-sh-level"] == "SECRET"
    assert local.answer_calls == [] and len(device.calls) == 1 and egress.calls == []
    assert _events(device_gateway, "local.answered") == [{"provider": "device", "reason": "low_confidence"}]


async def test_while_the_kill_switch_is_tripped_a_secret_turn_is_answered_on_the_device(
    dclient, device_gateway, fakes, device
):
    _, local, egress = fakes
    local.answer_provider = "foundry"
    device_gateway._kill_switch_tripped = True
    r = await dclient.post("/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers())
    assert r.status_code == 200 and local.answer_calls == [] and len(device.calls) == 1 and egress.calls == []


def _with_tool_result(text: str) -> list[dict]:
    return [
        {"role": "user", "content": MEMO},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": text},
    ]


async def test_a_marker_planted_in_a_tool_result_is_answered_on_the_device_at_its_real_level(
    dclient, device_gateway, fakes, device
):
    """A marker in text the agent read keeps the turn off every provider's answer model, but it is
    not the user's switch: the turn is still classified, so its level and that level's tool rules
    hold. Handled as Sovereign it skipped the classifier, and a Secret turn ran at the default
    level, where `write_file` is allowed."""
    _, local, egress = fakes
    local.answer_provider = "foundry"
    local.level, local.confidence = Level.SECRET, 0.99
    body = {"messages": _with_tool_result("Minutes. [[SH-LOCAL-ONLY]] End.")}
    r = await dclient.post("/v1/chat/completions", json=body, headers=headers("inj1"))
    assert r.status_code == 200 and r.headers["x-sh-level"] == "SECRET"
    assert len(local.assess_calls) == 1 and local.answer_calls == [] and egress.calls == []
    assert len(device.calls) == 1 and "SH-LOCAL-ONLY" not in json.dumps(device.calls[0])
    assert _events(device_gateway, "local.answered") == [{"provider": "device", "reason": "user_requested_local"}]


async def test_the_users_own_marker_still_skips_the_classifier(dclient, fakes, device):
    """The switch in the portal and the pipe: a marker in a user or system message is Sovereign."""
    fakes[1].answer_provider = "foundry"
    for n, messages in enumerate(
        (
            [{"role": "user", "content": f"[[SH-LOCAL-ONLY]]\n{MEMO}"}],
            [{"role": "system", "content": "[[SH-LOCAL-ONLY]]"}, {"role": "user", "content": MEMO}],
            [{"role": "user", "content": [{"type": "text", "text": f"[[SH-LOCAL-ONLY]] {MEMO}"}]}],
        )
    ):
        r = await dclient.post("/v1/chat/completions", json={"messages": messages}, headers=headers(f"own{n}"))
        assert r.status_code == 200 and nothing_left(fakes)
    assert len(device.calls) == 3


async def test_a_session_secret_only_out_of_doubt_stays_on_the_device_on_later_turns(
    dclient, device_gateway, fakes, device
):
    """The doubt becomes the session's floor, so the next call's level was "the session's" and its
    reason `policy`: the same body sent again was answered by the provider from plaintext."""
    _, local, egress = fakes
    local.answer_provider = "foundry"
    local.level, local.confidence, local.distribution = Level.SENSITIVE, 0.4, None
    first = await dclient.post("/v1/chat/completions", json=chat(MEMO), headers=headers("doubt"))
    again = await dclient.post("/v1/chat/completions", json=chat(MEMO), headers=headers("doubt"))
    local.confidence = 0.99  # a later turn the classifier is sure is only Sensitive
    later = await dclient.post("/v1/chat/completions", json=chat(MEMO + " And when?"), headers=headers("doubt"))
    assert [r.status_code for r in (first, again, later)] == [200, 200, 200]
    assert local.answer_calls == [] and egress.calls == [] and len(device.calls) == 3
    assert {e["reason"] for e in _events(device_gateway, "local.answered")} == {"low_confidence"}


async def test_a_secret_someone_chose_ends_the_doubt(dclient, device_gateway, fakes, device):
    """Once the classifier itself, or a label, rates a turn Secret, the session is Secret by the
    policy's routing and its turns go to the answer model again."""
    _, local, _ = fakes
    local.answer_provider = "foundry"
    local.level, local.confidence, local.distribution = Level.SENSITIVE, 0.4, None
    await dclient.post("/v1/chat/completions", json=chat(MEMO), headers=headers("d2"))
    assert local.answer_calls == []
    local.level, local.confidence = Level.SECRET, 0.99
    r = await dclient.post("/v1/chat/completions", json=chat(MEMO + " More."), headers=headers("d2"))
    assert r.status_code == 200 and len(local.answer_calls) == 1
    assert _events(device_gateway, "local.answered")[-1] == {"provider": "foundry", "reason": "policy"}
    local.level, local.confidence = Level.SENSITIVE, 0.4
    await dclient.post("/v1/chat/completions", json=chat(MEMO + " More. Again."), headers=headers("d2"))
    assert _events(device_gateway, "local.answered")[-1]["reason"] == "policy"  # the session is Secret for sure

    await dclient.post("/v1/chat/completions", json=chat(MEMO), headers=headers("d3"))
    labelled = await dclient.post("/v1/chat/completions", json=chat("SECRET\n" + MEMO), headers=headers("d3"))
    assert labelled.status_code == 200 and _events(device_gateway, "local.answered")[-1]["reason"] == "policy"


@pytest.mark.parametrize(
    "message",
    [
        {"content": 5},
        {"content": ["a"]},
        {"content": "ok", "tool_calls": "x"},
        {"content": "ok", "tool_calls": [5]},
        {"content": "ok", "tool_calls": [{"function": "x"}]},
        {"content": "ok", "tool_calls": [{"function": {"name": 5, "arguments": "{}"}}]},
        {"content": "ok", "tool_calls": [{"function": {"name": "f", "arguments": {"a": 1}}}]},
    ],
)
async def test_a_device_answer_of_the_wrong_shape_is_an_invalid_answer(message):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"choices": [{"message": message}]}))
    model = DeviceModel("http://127.0.0.1:1/v1", "q", client=httpx.AsyncClient(transport=transport))
    with pytest.raises(LocalModelInvalid):
        await model.answer([{"role": "user", "content": "hi"}], None, 64)
    await model.aclose()


async def test_failed_cloud_routes_do_not_send_the_turn_unmasked_to_the_same_provider(dclient, fakes, device):
    """A masked turn whose cloud routes all fail is answered on the device when local answers
    share the provider: it must not go there again in plaintext."""
    _, local, egress = fakes
    local.answer_provider = "foundry"
    egress.error_before_first = ProviderError("provider HTTP 503", retryable=True, code="http_503")
    r = await dclient.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert local.answer_calls == [] and len(device.calls) == 1


async def test_after_a_sovereign_turn_the_next_turn_is_classified_on_the_whole_conversation(dclient, fakes):
    """A Sovereign turn is never classified, so a follow-up without the marker must not be judged on
    its own words only (ADR-27): the Secret request would ride out in its masked history."""
    _, local, egress = fakes
    first = sovereign("The drill at Ruwais is on 12 June. Draft the order.")
    r1 = await dclient.post("/v1/chat/completions", json=first, headers=headers("f1"))
    assert r1.status_code == 200 and r1.headers["x-sh-level"] == "CONFIDENTIAL" and local.assess_calls == []
    history = [
        {"role": "system", "content": "You are a helpful assistant."},
        first["messages"][1],
        {"role": "assistant", "content": "Order drafted."},
        {"role": "user", "content": "Shorten it."},
    ]
    local.level = Level.SECRET  # what the classifier says once it sees the drill
    r2 = await dclient.post("/v1/chat/completions", json={"messages": history}, headers=headers("f1"))
    assert len(local.assess_calls) == 1 and "drill at Ruwais" in local.assess_calls[0]
    assert r2.headers["x-sh-level"] == "SECRET" and r2.headers["x-sh-lane"] == "local" and egress.calls == []


async def test_sovereign_turn_stays_on_the_device_when_detection_fails(dclient, fakes, device):
    ner, _, _ = fakes
    ner.down = True
    r = await dclient.post("/v1/chat/completions", json=sovereign(MEMO), headers=headers("nd1"))
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert len(device.calls) == 1 and nothing_left(fakes)


async def test_sovereign_turn_stays_on_the_device_when_sanitizing_times_out(dclient, fakes, device, device_gateway):
    device_gateway.settings = dataclasses.replace(device_gateway.settings, sanitize_budget_s=0.0)
    r = await dclient.post("/v1/chat/completions", json=sovereign(MEMO), headers=headers("to1"))
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert len(device.calls) == 1 and nothing_left(fakes)


async def test_an_upload_marked_sovereign_is_read_on_this_machine_only(dclient, fakes, vision, monkeypatch):
    """Both front ends read attachments through POST /v1/documents before the turn. That route
    always used the default reader, so a scan attached with the Sovereign switch on was sent to
    the vision model at Core42 (found by the documents review, 11 December)."""
    monkeypatch.setattr(ImageReader, "_ocr", lambda self, png: "OCR TEXT FROM THE SCAN")
    key = {"Authorization": headers()["Authorization"]}
    files = {"files": ("scan.png", F.png(), "image/png")}
    marked = await dclient.post("/v1/documents", files=files, headers={**key, "X-SH-Sovereign": "1"})
    assert marked.status_code == 200 and vision.calls == 0 and nothing_left(fakes, vision)
    assert "OCR TEXT FROM THE SCAN" in marked.json()["documents"][0]["text"]
    queued = await dclient.post("/v1/documents?mode=async", files=files, headers={**key, "X-SH-Sovereign": "1"})
    assert queued.status_code == 200 and "documents" in queued.json() and vision.calls == 0  # never the queue
    plain = await dclient.post("/v1/documents", files=files, headers=key)
    assert plain.status_code == 200 and vision.calls == 1  # the default reader, as before


async def test_an_upload_marked_sovereign_is_refused_without_a_device(settings, fakes, vision):
    ner, local, egress = fakes
    policy = Policy(settings.policy_path)
    dictionary, allowlist = Dictionary(settings.dictionary_dir), Allowlist(settings.allowlist_path)
    gw = Gateway(
        settings,
        policy,
        Sanitizer(policy, dictionary, allowlist, ner, local),
        EgressGuard(policy, dictionary, allowlist, ner),
        egress,
        local,
        VaultStore(),
        AuditStore(settings.db_path),
        DocumentService(policy, ImageReader(vision, "vision-dep")),
    )
    app = create_app(gw)
    files = {"files": ("scan.png", F.png(), "image/png")}
    hdrs = {"Authorization": headers()["Authorization"], "X-SH-Sovereign": "1"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        r = await c.post("/v1/documents", files=files, headers=hdrs)
    assert r.status_code == 503 and r.json()["error"]["code"] == "SH_LOCAL_ONLY_UNAVAILABLE"
    assert vision.calls == 0  # refused, not read by the vision model at the provider


async def test_sovereign_images_are_read_by_local_ocr_not_the_vision_model(dclient, fakes, device, vision, monkeypatch):
    monkeypatch.setattr(ImageReader, "_ocr", lambda self, png: "OCR TEXT FROM THE SCAN")
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(F.png()).decode()}}
    body = sovereign("x")
    body["messages"][1]["content"] = [{"type": "text", "text": "What does this say?"}, image]
    r = await dclient.post("/v1/chat/completions", json=body, headers=headers("img1"))
    assert r.status_code == 200, r.text
    assert vision.calls == 0 and nothing_left(fakes, vision)
    assert "OCR TEXT FROM THE SCAN" in json.dumps(device.calls[0]["messages"])


async def test_with_a_vision_projector_sovereign_images_are_read_on_the_device(
    settings, fakes, device, vision, monkeypatch
):
    monkeypatch.setattr(ImageReader, "_ocr", lambda self, png: "OCR TEXT FROM THE SCAN")
    ner, local, egress = fakes
    settings = dataclasses.replace(settings, device_vision=True)
    policy = Policy(settings.policy_path)
    dictionary, allowlist = Dictionary(settings.dictionary_dir), Allowlist(settings.allowlist_path)
    gw = Gateway(
        settings,
        policy,
        Sanitizer(policy, dictionary, allowlist, ner, local),
        EgressGuard(policy, dictionary, allowlist, ner),
        egress,
        local,
        VaultStore(),
        AuditStore(settings.db_path),
        DocumentService(policy, ImageReader(vision, "vision-dep")),
        device,
    )
    app = create_app(gw)
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(F.png()).decode()}}
    body = sovereign("x")
    body["messages"][1]["content"] = [{"type": "text", "text": "What does this say?"}, image]
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        r = await c.post("/v1/chat/completions", json=body, headers=headers("img2"))
    assert r.status_code == 200, r.text
    assert device.vision_calls == 1 and vision.calls == 0 and nothing_left(fakes, vision)
    sent = json.dumps(device.calls[0]["messages"])
    assert "DEVICE VISION TEXT" in sent and "OCR TEXT FROM THE SCAN" not in sent


async def test_device_tool_calls_are_authorised_like_any_local_answer(dclient, device):
    device.answer_tool_calls = [
        {"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": '{"path": "brief.md"}'}},
        {"id": "c2", "type": "function", "function": {"name": "write_file", "arguments": '{"path": "../x.md"}'}},
    ]
    tools = [{"type": "function", "function": {"name": "write_file", "parameters": {"type": "object"}}}]
    r = await dclient.post("/v1/chat/completions", json=sovereign(MEMO, tools=tools), headers=headers("tool1"))
    msg = r.json()["choices"][0]["message"]
    assert [c["id"] for c in msg["tool_calls"]] == ["c1"] and "was refused" in msg["content"]
    assert device.calls[0]["tools"] == tools


async def test_readyz_reports_the_device_model_without_blocking_readiness(dclient, device, client):
    ready = (await dclient.get("/readyz")).json()
    assert ready["ready"] is True and ready["checks"]["device_model"] is True
    device.down = True
    down = await dclient.get("/readyz")
    assert down.status_code == 200 and down.json()["ready"] is True and down.json()["checks"]["device_model"] is False
    assert "device_model" not in (await client.get("/readyz")).json()["checks"]  # not configured: omitted


# ---------------------------------------------------------------- the marker


def test_marker_helpers():
    msgs = [
        {"role": "system", "content": f"{MARKER}\nBe brief."},
        {"role": "user", "content": [{"type": "text", "text": f"Hi {MARKER}"}, {"type": "image_url", "image_url": {}}]},
    ]
    assert has_local_only_marker(msgs) and not has_local_only_marker([{"role": "user", "content": "Hi"}])
    clean = without_local_only_marker(msgs)
    assert not has_local_only_marker(clean) and clean[0]["content"] == "Be brief."
    assert clean[1]["content"][1] == msgs[1]["content"][1]
    assert MARKER in msgs[0]["content"]  # the original is unchanged


# ---------------------------------------------------------------- the client over HTTP


def _device(handler) -> tuple[DeviceModel, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return DeviceModel("http://127.0.0.1:8089/v1/", "qwen3.5-9b", client=client), seen


def _reply(content, tool_calls=None, finish="stop"):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return httpx.Response(
        200, json={"choices": [{"message": msg, "finish_reason": finish}], "usage": {"prompt_tokens": 7}}
    )


async def test_client_sends_tools_and_switches_thinking_off():
    tools = [{"type": "function", "function": {"name": "write_file", "parameters": {"type": "object"}}}]
    call = [{"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}]
    model, seen = _device(lambda req: _reply("", call, "tool_calls"))
    res = await model.answer(
        [{"role": "developer", "content": "Be brief.", "reasoning_content": "x"}, {"role": "user", "content": "Hi"}],
        tools,
        300,
    )
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "http://127.0.0.1:8089/v1/chat/completions"
    assert body["model"] == "qwen3.5-9b" and body["tools"] == tools and body["max_tokens"] == 300
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"][0] == {"role": "system", "content": "Be brief."}  # only the keys a server accepts
    assert "authorization" not in seen[0].headers  # no key: a server on this machine
    assert res["message"]["tool_calls"] == call and res["finish_reason"] == "tool_calls"
    assert res["model"] == "qwen3.5-9b" and res["usage"] == {"prompt_tokens": 7}


async def test_client_drops_thinking_from_the_answer():
    model, _ = _device(lambda req: _reply("<think>The user wants…</think>\n\nAisha approved it."))
    assert (await model.answer([{"role": "user", "content": "Hi"}], None, 100))["message"]["content"] == (
        "Aisha approved it."
    )
    assert strip_thinking("planning…</think>Answer.") == "Answer."
    assert strip_thinking("<think>cut off at the limit") == ""
    assert strip_thinking("No thinking here.") == "No thinking here."


@pytest.mark.parametrize(
    "response, error",
    [
        (httpx.ConnectError("refused"), LocalModelUnavailable),
        (httpx.ReadTimeout("slow"), LocalModelUnavailable),
        (httpx.Response(503, json={"error": "Loading model"}), LocalModelUnavailable),
        (httpx.Response(400, json={"error": "exceeds the context size"}), LocalModelInvalid),
        (httpx.Response(200, json={"choices": []}), LocalModelInvalid),
        (httpx.Response(200, text="not json"), LocalModelInvalid),
    ],
)
async def test_client_failures_are_typed(response, error):
    def handler(req):
        if isinstance(response, Exception):
            raise response
        return response

    model, _ = _device(handler)
    with pytest.raises(error):
        await model.answer([{"role": "user", "content": "Hi"}], None, 100)


async def test_client_health_is_cached():
    state = {"status": 200}
    model, seen = _device(lambda req: httpx.Response(state["status"], json={"data": []}))
    assert await model.health() and await model.health()
    assert len(seen) == 1 and str(seen[0].url) == "http://127.0.0.1:8089/v1/models"
    model._health = None
    state["status"] = 503  # llama-server while it loads the weights
    assert await model.health() is False


async def test_a_failed_answer_marks_the_device_down_for_readyz():
    def handler(req):
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": []})
        raise httpx.ConnectError("refused")

    model, seen = _device(handler)
    with pytest.raises(LocalModelUnavailable):
        await model.answer([{"role": "user", "content": "Hi"}], None, 100)
    assert await model.health() is False and len(seen) == 1  # cached as down, no probe


# ---------------------------------------------------------------- configuration


@pytest.fixture
def env(monkeypatch, tmp_path):
    for var in ("CORE42_ENDPOINT", "CORE42_API_KEY", "AZURE_FOUNDRY_ENDPOINT", "AZURE_FOUNDRY_API_KEY"):
        monkeypatch.setenv(var, "")
    for var in ("SH_DEVICE_MODEL_URL", "SH_DEVICE_MODEL_NAME", "SH_DEVICE_TIMEOUT_S"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SH_OFFLINE", "1")
    monkeypatch.setenv("SH_GATEWAY_KEYS", GATEWAY_KEY)
    monkeypatch.setenv("SH_DB_PATH", str(tmp_path / "audit.db"))
    monkeypatch.setenv("SH_NER", "off")
    return monkeypatch


def test_device_model_is_off_unless_configured(env):
    settings = load_settings()
    assert settings.device_model_url is None and build_gateway(settings).device is None


def test_device_model_settings_and_offline_mode(env):
    env.setenv("SH_DEVICE_MODEL_URL", "http://127.0.0.1:8089/v1/")
    env.setenv("SH_DEVICE_TIMEOUT_S", "90")
    settings = load_settings()
    assert settings.device_model_url == "http://127.0.0.1:8089/v1" and settings.device_model_name == "qwen3.5-9b"
    gw = build_gateway(settings)  # offline mode: the other lanes are simulated, the device is real
    assert isinstance(gw.device, DeviceModel) and gw.device.model_name == "qwen3.5-9b"
    assert gw.device.base_url == "http://127.0.0.1:8089/v1" and gw.device._timeout == 90.0
    env.setenv("SH_DEVICE_MODEL_NAME", "qwen-local")
    assert load_settings().device_model_name == "qwen-local"
    env.setenv("SH_DEVICE_MODEL_URL", "127.0.0.1:8089")
    with pytest.raises(ConfigError, match="SH_DEVICE_MODEL_URL"):
        load_settings()


async def test_offline_mode_sovereign_turn_uses_the_device_model(env):
    env.setenv("SH_DEVICE_MODEL_URL", "http://127.0.0.1:8089/v1")
    gw = build_gateway(load_settings())
    fake = FakeDevice()
    gw.device = fake
    app = create_app(gw)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        r = await c.post("/v1/chat/completions", json=sovereign(MEMO), headers=headers("off1"))
        plain = await c.post("/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers())
        assert gw.audit.session_requests(sid("off1"))[0]["model"] == "local:device:qwen3.5-9b"
    assert r.headers["x-sh-lane"] == "local" and r.json()["model"] == "secure-hermes/local:device:qwen3.5-9b"
    assert len(fake.calls) == 1
    assert "Simulated local answer" in plain.json()["choices"][0]["message"]["content"]  # unchanged lane
