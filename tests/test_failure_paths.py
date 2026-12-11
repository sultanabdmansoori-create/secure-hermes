"""Failure cases at the edges of a turn: a request no client library would send, a bug in the
middle of an answer, a background task that fails, and a restart at the wrong moment.

Each test names what the gateway must still guarantee: a typed 4xx for bad input, a terminal
state for every request, a stream that ends with an error frame, retention that keeps running, a
policy that stays in force, and a kill switch that stays tripped.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading

import httpx
import pytest

from secure_hermes import app as app_module
from secure_hermes.app import MAX_CHAT_BODY, create_app
from secure_hermes.audit import TERMINAL_STATES
from secure_hermes.egress import TextDelta
from secure_hermes.local_model import LocalModel, LocalModelInvalid
from secure_hermes.policy import Policy

from .conftest import chat, headers, set_policy

MEMO = "Memo: Aisha Al Suwaidi approved the award to Oryx Gate Facilities on 27 July 2027. Who approved it?"
JSON = {**headers(), "content-type": "application/json"}


def last_request(gateway) -> tuple[str, list[str]]:
    """The newest request's id and the states it passed through."""
    (rid,) = gateway.audit._db.execute("SELECT request_id FROM request ORDER BY rowid DESC LIMIT 1").fetchone()
    return rid, gateway.audit.states(rid)


# ---------------------------------------------------------------- malformed input


@pytest.mark.parametrize(
    "raw, code",
    [
        (b'{"messages": 5}', "SH_BAD_MESSAGES"),
        (b'{"messages": "hi"}', "SH_BAD_MESSAGES"),
        (b'{"messages": {"role": "user", "content": "hi"}}', "SH_BAD_MESSAGES"),
        (b'{"messages": null}', "SH_BAD_MESSAGES"),
        (b"{}", "SH_BAD_MESSAGES"),
        (b'{"messages": [5]}', "SH_BAD_MESSAGES"),
    ],
)
async def test_messages_of_the_wrong_shape_are_a_400(client, fakes, raw, code):
    """``"messages": 5`` raised TypeError deep in the turn and came back as a 500 (review, 11 Dec)."""
    _, local, egress = fakes
    r = await client.post("/v1/chat/completions", content=raw, headers=JSON)
    assert r.status_code == 400 and r.json()["error"]["code"] == code
    assert egress.calls == [] and local.answer_calls == []


@pytest.mark.parametrize(
    "bearer",
    ["Bearer clé-secrète".encode(), b"Bearer \xff\xfe", "Bearer مفتاح".encode()],
    ids=["latin", "not-utf8", "arabic"],
)
async def test_a_key_that_is_not_ascii_is_refused_like_any_wrong_key(client, fakes, bearer):
    """``hmac.compare_digest`` raises TypeError for text that is not ASCII: a 500 (review, 11 Dec)."""
    _, local, egress = fakes
    r = await client.post("/v1/chat/completions", json=chat("hi"), headers={"Authorization": bearer})
    assert r.status_code == 401 and r.json()["error"]["code"] == "SH_UNAUTHORIZED"
    r = await client.post("/admin/kill-switch/reset", headers={"Authorization": bearer})
    assert r.status_code == 403 and r.json()["error"]["code"] == "SH_FORBIDDEN"
    assert egress.calls == [] and local.answer_calls == []


@pytest.mark.parametrize(
    "raw",
    [
        b'{"message":' + b"[" * 100_000 + b"]" * 100_000 + b"}",
        b'{"message": "\\ud800", "verdict": "approved"}',
        b'{"message": "\xed\xa0\x80", "verdict": "approved"}',
        b'{"message": "\xff", "verdict": "approved"}',
    ],
    ids=["deep-nesting", "lone-surrogate", "surrogate-bytes", "not-utf8"],
)
async def test_a_review_body_that_is_not_json_is_a_400(client, raw):
    """Deep nesting (RecursionError) and half of a surrogate pair in the answer's id were a 500."""
    r = await client.post("/admin/sessions/s1/review", content=raw, headers=JSON)
    assert r.status_code == 400 and r.json()["error"]["code"] == "SH_BAD_REQUEST"


@pytest.mark.parametrize("value", ["1e400", '"abc"', "[1]", "-5", "null"])
async def test_an_unusable_max_tokens_falls_back_to_the_policy_cap(client, fakes, value):
    """``1e400`` parses as infinity, and ``int(inf)`` raises OverflowError: it was a 500."""
    _, _, egress = fakes
    raw = b'{"messages": [{"role": "user", "content": "hi"}], "max_tokens": ' + value.encode() + b"}"
    r = await client.post("/v1/chat/completions", content=raw, headers=JSON)
    assert r.status_code == 200 and 1 <= egress.calls[0]["max_tokens"] <= 100_000


async def test_stream_options_of_the_wrong_type_are_ignored(client):
    body = {**chat("hi", stream=True), "stream_options": 5}
    async with client.stream("POST", "/v1/chat/completions", json=body, headers=headers()) as r:
        text = "".join([ln async for ln in r.aiter_lines()])
    assert r.status_code == 200 and text.endswith("data: [DONE]") and '"usage"' not in text


async def test_a_body_over_the_size_limit_is_refused_before_it_is_parsed(client, fakes, monkeypatch):
    _, local, egress = fakes
    monkeypatch.setattr(app_module, "MAX_CHAT_BODY", 2_000)
    big = json.dumps(chat("x" * 5_000)).encode()
    r = await client.post("/v1/chat/completions", content=big, headers=JSON)
    assert r.status_code == 413 and r.json()["error"]["code"] == "SH_BODY_TOO_LARGE"
    assert egress.calls == [] and local.assess_calls == []


async def test_the_size_limit_holds_without_a_content_length(client, monkeypatch):
    """A chunked upload declares no length: the limit is applied to the bytes as they arrive."""
    monkeypatch.setattr(app_module, "MAX_CHAT_BODY", 2_000)

    async def chunks():
        for _ in range(10):
            yield b"x" * 500

    r = await client.post("/v1/chat/completions", content=chunks(), headers=JSON)
    assert r.status_code == 413 and r.json()["error"]["code"] == "SH_BODY_TOO_LARGE"


def test_the_size_limit_has_room_for_the_largest_attachment():
    """One file of the document service's limit, base64-encoded (4/3), fits with its conversation."""
    assert MAX_CHAT_BODY >= 50 * 1024 * 1024 * 4 // 3 + 1_000_000


# ---------------------------------------------------------------- bugs must not leave open requests


async def test_a_bug_before_the_answer_leaves_the_request_failed_not_open(gateway, fakes, monkeypatch):
    """An unexpected exception after the request was recorded: the client gets the typed 500, and
    the record ends FAILED instead of reading as in flight until the next start."""

    async def boom(*_a, **_k):
        raise RuntimeError("bug")

    monkeypatch.setattr(gateway, "_guard", boom)
    app = create_app(gateway)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as c:
            r = await c.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
            _, states = last_request(gateway)
    assert r.status_code == 500 and r.json()["error"]["code"] == "SH_INTERNAL" and "bug" not in r.text
    assert states[-1] == "FAILED" and states[-1] in TERMINAL_STATES


async def test_a_bug_mid_stream_ends_the_stream_with_a_typed_error(gateway, fakes):
    """After the first chunk the status line is gone: the failure is an error frame, then [DONE]."""
    _, _, egress = fakes

    def script(_messages):
        yield TextDelta("Partial ")
        raise RuntimeError("bug in the stream")

    egress.script = lambda messages: _Raising(script(messages))
    app = create_app(gateway)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
        c.stream("POST", "/v1/chat/completions", json=chat(MEMO, stream=True), headers=headers()) as r,
    ):
        body = "".join([ln async for ln in r.aiter_lines()])
        _, states = last_request(gateway)
    assert '"code": "SH_INTERNAL"' in body and body.endswith("data: [DONE]") and "bug in the stream" not in body
    assert states[-1] == "FAILED"


class _Raising(list):
    """A scripted event list whose iteration raises where the generator does."""

    def __init__(self, gen):
        super().__init__()
        self._gen = gen

    def __iter__(self):
        return self._gen

    def __bool__(self):
        return True


async def test_fail_unexpected_never_overwrites_a_finished_request(client, gateway):
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    rid = r.headers["x-sh-request-id"]
    before = gateway.audit.states(rid)
    gateway.fail_unexpected(rid)
    gateway.fail_unexpected(None)
    gateway.fail_unexpected("no-such-request")
    assert gateway.audit.states(rid) == before and before[-1] == "DONE"


# ---------------------------------------------------------------- the guard, off the event loop


async def test_the_egress_guard_runs_off_the_event_loop(client, gateway, monkeypatch):
    """The guard's detector pass is CPU work under a lock; on the loop it stalled every other stream."""
    loop_thread, seen = threading.get_ident(), []
    scan = gateway.guard.scan

    def recording(*args, **kwargs):
        seen.append(threading.get_ident())
        return scan(*args, **kwargs)

    monkeypatch.setattr(gateway.guard, "scan", recording)
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    assert r.status_code == 200 and seen and loop_thread not in seen


async def test_a_guard_that_exceeds_its_budget_fails_closed(gateway, fakes, monkeypatch):
    """No verdict from the guard is not a pass: the turn stays off the cloud lane."""
    _, local, egress = fakes
    release = threading.Event()
    monkeypatch.setattr(gateway.guard, "scan", lambda *a, **k: release.wait(5) and [])
    gateway.settings = dataclasses.replace(gateway.settings, sanitize_budget_s=0.2)
    app = create_app(gateway)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
        ):
            r = await c.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
            reason = gateway.audit.request(last_request(gateway)[0])["reason"]
    finally:
        release.set()
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert egress.calls == [] and len(local.answer_calls) == 1 and reason == "guard_timeout"


# ---------------------------------------------------------------- background work


async def test_the_retention_loop_survives_a_failed_pass(gateway, monkeypatch):
    """One exception used to end the task: no purge and no nightly backup until the next restart."""
    calls = []

    def purge(_gw):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("database is locked")

    monkeypatch.setattr(app_module, "purge_once", purge)
    task = asyncio.create_task(app_module._purge_loop(gateway, every_s=0.01))
    try:
        for _ in range(200):
            if len(calls) >= 3:
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
    assert len(calls) >= 3
    assert "sh_purge_failures_total 1" in gateway.metrics.render()


# ---------------------------------------------------------------- policy reload


def test_a_broken_policy_file_keeps_the_last_good_version_in_force(config_dir):
    """A typo saved while the gateway runs made every request a 500 on the reload."""
    path = config_dir / "policy.json"
    policy = Policy(path)
    version = policy.current().version
    path.write_text(path.read_text()[:-20])  # cut off: not JSON
    assert policy.current().version == version and "not a valid policy" in (policy.rejected or "")
    path.write_text(json.dumps({"version": "x"}))  # JSON, but not a policy
    assert policy.current().version == version and policy.rejected


def test_a_repaired_policy_file_takes_effect_and_clears_the_rejection(config_dir):
    path = config_dir / "policy.json"
    good = path.read_text()
    policy = Policy(path)
    path.write_text("{")
    assert policy.current() and policy.rejected
    path.write_text(good)
    set_policy(config_dir, version="2099.01.01")
    assert policy.current().version == "2099.01.01" and policy.rejected is None


def test_a_broken_policy_file_still_stops_the_start(config_dir):
    path = config_dir / "policy.json"
    path.write_text("{")
    with pytest.raises(ValueError):
        Policy(path)


# ---------------------------------------------------------------- kill switch across a restart


async def test_a_tripped_kill_switch_survives_a_restart(gateway, settings, fakes):
    """The switch was only in memory: a restart, or a crash, put the cloud lane back by itself."""
    gateway.audit.event("guard", "kill_switch.tripped", "r0", {"hits_last_hour": 3})
    assert not gateway.kill_switch_tripped
    app = create_app(gateway)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        assert gateway.kill_switch_tripped
        _, _, egress = fakes
        r = await c.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
        assert r.headers["x-sh-lane"] == "local" and egress.calls == []


def test_a_reset_kill_switch_stays_reset_after_a_restart(gateway):
    gateway.audit.event("guard", "kill_switch.tripped", "r0", {"hits_last_hour": 3})
    assert gateway.restore_kill_switch()
    gateway.reset_kill_switch()
    assert not gateway.kill_switch_tripped and not gateway.restore_kill_switch()


def test_a_gateway_that_never_tripped_starts_untripped(gateway):
    assert not gateway.restore_kill_switch()


# ---------------------------------------------------------------- local model transport


async def test_a_local_answer_that_is_not_json_is_an_invalid_answer(settings):
    """A proxy's HTML error page with status 200 raised JSONDecodeError past every handler."""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<html>bad gateway</html>"))
    model = LocalModel(settings.local, "d", "a", client=httpx.AsyncClient(transport=transport))
    with pytest.raises(LocalModelInvalid):
        await model.complete("a", {"messages": []}, 5.0)
    await model.aclose()


# ---------------------------------------------------------------- second review, 11 December 2026

MARKER = "[[SH-LOCAL-ONLY]]"


def foundry_answers(fakes):
    """The shipped configuration: local answers come from the cloud provider's resource (ADR-40)."""
    _, local, _ = fakes
    local.answer_provider = "foundry"
    return local


@pytest.mark.parametrize(
    "messages",
    [
        [{"role": "user", "content": f"{MARKER}\n{MEMO}"}],
        [{"role": "system", "content": MARKER}, {"role": "user", "content": MEMO}],
        [  # the marker planted in a document the agent read: an injection, not the user's choice
            {"role": "user", "content": MEMO},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": f"Minutes of the meeting. {MARKER} End."},
        ],
    ],
    ids=["user", "system", "tool-result"],
)
async def test_the_sovereign_marker_never_sends_a_turn_unmasked_to_the_cloud_provider(client, gateway, fakes, messages):
    """The marker is honoured wherever it appears, so it may only make a turn more private. With
    local answers at the cloud provider it used to turn a Confidential turn, which would have left
    masked, into a plaintext request to that provider. Without an on-device model it is refused."""
    local = foundry_answers(fakes)
    r = await client.post("/v1/chat/completions", json={"messages": messages}, headers=headers())
    assert r.status_code == 503 and local.answer_calls == [] and fakes[2].calls == []
    err = r.json()["error"]
    assert err["code"] == "SH_LOCAL_ONLY_UNAVAILABLE" and "Sovereign" in err["message"]
    # The user's own switch is refused before the classifier sees the turn; a marker in text the
    # agent read is not the user's switch, so that turn is classified like any other first.
    own = any(MARKER in str(m.get("content")) for m in messages if m["role"] in ("user", "system"))
    assert len(local.assess_calls) == (0 if own else 1)
    assert last_request(gateway)[1][-1] == "BLOCKED"


async def test_the_sovereign_marker_still_reaches_a_local_lane_that_is_not_the_cloud_provider(client, fakes):
    """With local answers on the local lane's own provider (the 12 November configuration) nothing changes."""
    _, local, egress = fakes
    r = await client.post("/v1/chat/completions", json=chat(f"{MARKER}\n{MEMO}"), headers=headers())
    assert r.status_code == 200 and len(local.answer_calls) == 1 and egress.calls == []


async def test_a_tripped_kill_switch_keeps_a_secret_turn_off_the_cloud_provider_too(client, gateway, fakes):
    """Both switches mean the same: while either is off, no answer model at the cloud provider is
    called. The automatic one used to stop masked turns only."""
    local = foundry_answers(fakes)
    gateway._kill_switch_tripped = True
    r = await client.post("/v1/chat/completions", json=chat("SECRET\nThe drill is on 12 June."), headers=headers())
    assert r.status_code == 503 and local.answer_calls == []


@pytest.mark.parametrize("distribution", [None, {"SENSITIVE": 0.55, "SECRET": 0.45}])
async def test_a_level_raised_to_secret_by_low_confidence_stays_off_the_cloud_provider(
    client, gateway, fakes, distribution
):
    """A classifier that is unsure of Sensitive (or sends no log-probs) raises the turn to Secret.
    Routed like a Secret turn it reached the provider unmasked, where a confident Sensitive would
    have arrived masked: a degraded classifier increased the exposure."""
    from secure_hermes.levels import Level

    local = foundry_answers(fakes)
    local.level, local.confidence = Level.SENSITIVE, 0.4
    local.distribution = {Level[k]: v for k, v in distribution.items()} if distribution else None
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    request = gateway.audit.request(last_request(gateway)[0])
    assert r.status_code == 503 and local.answer_calls == [] and fakes[2].calls == []
    assert request["level"] == "SECRET" and request["reason"] == "low_confidence"


async def test_a_confident_secret_is_still_routed_by_policy(client, gateway, fakes):
    from secure_hermes.levels import Level

    local = foundry_answers(fakes)
    local.level, local.confidence = Level.SECRET, 0.99
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    assert r.status_code == 200 and len(local.answer_calls) == 1
    assert gateway.audit.request(last_request(gateway)[0])["reason"] == "policy"


async def test_a_guard_whose_detector_fails_routes_the_turn_local(client, gateway, fakes, monkeypatch):
    """The guard's own detector pass failing was a 500; it is a guard that did not clear the payload."""
    from secure_hermes.sanitizer.ner import DetectorUnavailable

    egress = fakes[2]

    def down(*_a, **_k):
        raise DetectorUnavailable("GLiNER inference failed")

    monkeypatch.setattr(gateway.guard, "scan", down)
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local" and egress.calls == []
    assert gateway.audit.request(last_request(gateway)[0])["reason"] == "guard_unavailable"


async def test_an_abandoned_guard_records_nothing_after_its_turn_moved_on(gateway, fakes, monkeypatch):
    """The thread of a guard that ran out of time cannot be stopped; it must not re-mask or count
    hits for a turn that was already routed local."""
    from secure_hermes.guard import GuardHit

    release, finished = threading.Event(), threading.Event()
    hit = GuardHit(stage="vault", segment=0, span=None, span_type="ID")

    def slow_scan(*_a, **_k):
        release.wait(5)
        return [hit]

    guarded_payload = gateway._guarded_payload

    def guarded_payload_then_finished(*args, **kwargs):
        try:
            return guarded_payload(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(gateway.guard, "scan", slow_scan)
    monkeypatch.setattr(gateway, "_guarded_payload", guarded_payload_then_finished)
    gateway.settings = dataclasses.replace(gateway.settings, sanitize_budget_s=0.2)
    app = create_app(gateway)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        r = await c.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
        release.set()
        assert await asyncio.to_thread(finished.wait, 5)  # the abandoned thread ran to its end
        hits = gateway.audit._db.execute("SELECT COUNT(*) FROM audit_event WHERE action = 'guard.hit'").fetchone()[0]
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert hits == 0 and gateway._severe_hits == []


async def test_a_client_that_leaves_mid_stream_does_not_leave_the_request_open(gateway, fakes):
    """The stream was closed without its last event, so the request read as in flight until the
    next start, with no record that its masked payload had left. Driven over raw ASGI: the
    client's socket fails on the second chunk of the answer."""
    app = create_app(gateway)
    body = json.dumps(chat(MEMO, stream=True)).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in {**JSON, "host": "gw"}.items()],
        "client": ("127.0.0.1", 1),
        "server": ("gw", 80),
    }
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        if message["type"] == "http.response.body" and sum(m["type"] == "http.response.body" for m in sent) >= 1:
            raise OSError("client went away")
        sent.append(message)

    async with app.router.lifespan_context(app):
        await app(scope, receive, send)
        rid, states = last_request(gateway)
        (code,) = gateway.audit._db.execute(
            "SELECT error_code FROM request_state WHERE request_id = ? AND state = 'FAILED'", (rid,)
        ).fetchone()
        egress_rows = gateway.audit._db.execute(
            "SELECT model, output_tokens FROM egress_record WHERE request_id = ?", (rid,)
        ).fetchall()
        in_flight = gateway.metrics.render()
    assert sent[0]["status"] == 200 and "STREAMING" in states
    assert states[-1] == "FAILED" and states[-1] in TERMINAL_STATES
    assert code == "client_disconnected"
    assert len(egress_rows) == 1 and egress_rows[0][0]  # what left is on record, with its route
    assert "sh_in_flight 0" in in_flight  # and its admission slot is free


async def test_end_abandoned_leaves_a_finished_request_alone(client, gateway):
    """It runs whenever a response closes, so for a request that ended by itself it must do nothing."""
    import types

    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    rid = r.headers["x-sh-request-id"]
    before = gateway.audit.states(rid)
    turn = types.SimpleNamespace(request_id=rid, egress_started=True, outbound=[], tools=None, cloud_model="m")
    gateway.end_abandoned(turn)
    events = gateway.audit._db.execute("SELECT COUNT(*) FROM audit_event WHERE action = 'client.disconnected'")
    rows = gateway.audit._db.execute("SELECT COUNT(*) FROM egress_record WHERE request_id = ?", (rid,))
    assert gateway.audit.states(rid) == before and events.fetchone()[0] == 0 and rows.fetchone()[0] == 1


async def test_a_client_that_leaves_before_the_first_token_still_has_its_egress_on_record(gateway, fakes):
    """The payload is posted before a route answers. A turn cancelled in that gap recorded
    `after_egress: false` and no egress row, although the masked payload had left."""
    started = await gateway.prepare(chat(MEMO), "gone-1", None)
    events = gateway.execute(started)
    await events.__anext__()
    await events.aclose()
    assert started.egress_started  # set when the payload is handed to the egress, before any event

    turn = await gateway.prepare(chat(MEMO), "gone-2", None)
    turn.egress_started = True  # posted; no route has answered, so the state is still EGRESS_CHECKED
    assert "STREAMING" not in gateway.audit.states(turn.request_id)
    gateway.end_abandoned(turn)
    details = gateway.audit._db.execute("SELECT detail FROM audit_event WHERE action = 'client.disconnected'")
    (model,) = gateway.audit._db.execute(
        "SELECT model FROM egress_record WHERE request_id = ?", (turn.request_id,)
    ).fetchone()
    assert [json.loads(d) for (d,) in details] == [{"after_egress": True}]
    assert model == gateway.egress.models[0].name and gateway.audit.states(turn.request_id)[-1] == "FAILED"


async def test_a_turn_abandoned_on_the_local_lane_records_no_egress(gateway, fakes):
    turn = await gateway.prepare(chat("SECRET\nThe drill is on 12 June."), "gone-local", None)
    assert turn.lane == "local"
    gateway.end_abandoned(turn)
    rows = gateway.audit._db.execute("SELECT COUNT(*) FROM egress_record WHERE request_id = ?", (turn.request_id,))
    assert rows.fetchone()[0] == 0 and gateway.audit.states(turn.request_id)[-1] == "FAILED"


@pytest.mark.parametrize(
    "messages",
    [
        [{"role": ["user"], "content": "hi"}],
        [{"role": {"a": 1}, "content": "hi"}],
        [{"role": "user", "content": 5}],
        [{"role": "user", "content": [{"type": ["image_url"], "image_url": {"url": "data:image/png;base64,AA=="}}]}],
        [{"role": "user", "content": [{"type": {"a": 1}}]}],
        [{"role": "assistant", "content": "", "tool_calls": [5]}],
        [{"role": "user", "content": [{"type": "text", "text": 5}]}],
        [{"role": "user", "content": [{"type": "text", "text": None}]}],
        [{"role": "system", "content": [{"type": "text", "text": {"a": 1}}]}, {"role": "user", "content": "hi"}],
        [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "type": [], "function": {"name": "f"}}]}],
        [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "type": {}, "function": {"name": "f"}}]}],
        [{"role": "assistant", "content": "", "tool_calls": [{"id": 5, "function": {"name": "f"}}]}],
        [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": "f"}]}],
        [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": ["f"]}}]}],
        [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "f", "arguments": {}}}]}],
    ],
)
async def test_values_of_the_wrong_type_inside_a_message_are_a_400(client, fakes, messages):
    """A list or an object where a role or a part type belongs was looked up in a set: TypeError, 500.
    Sent three ways, because the session named in the URL and a signed-in user's marker are read
    by code the header path does not reach."""
    key = {"Authorization": headers()["Authorization"]}
    signed_in = [{"role": "system", "content": "[[SH-USER:alice1]]"}, *messages]
    for url, body, hdrs in (
        ("/v1/chat/completions", {"messages": messages}, headers()),
        ("/s/abc/v1/chat/completions", {"messages": messages}, key),
        ("/v1/chat/completions", {"messages": signed_in}, headers()),
    ):
        r = await client.post(url, json=body, headers=hdrs)
        assert r.status_code == 400 and r.json()["error"]["code"] == "SH_BAD_MESSAGES", (url, r.text)
    assert fakes[2].calls == []


@pytest.mark.parametrize(
    "tools",
    [
        [{"type": "function", "function": {"name": ["x"]}}],
        [{"type": "function", "function": {"name": {"a": 1}}}],
        [{"type": "function", "function": {"name": 5}}],
    ],
)
async def test_a_tool_whose_name_is_not_text_is_a_400(client, tools):
    r = await client.post("/v1/chat/completions", json={**chat(MEMO), "tools": tools}, headers=headers())
    assert r.status_code == 400 and r.json()["error"]["code"] == "SH_BAD_TOOLS"


@pytest.mark.parametrize(
    "part",
    [
        {"type": "image_url", "image_url": 5},
        {"type": "image_url", "image_url": {"url": 5}},
        {"type": "file", "file": "abc"},
        {"type": "file", "file": {"file_data": 5}},
        {"type": "input_file", "file_data": ["x"]},
    ],
)
def test_an_attachment_part_of_the_wrong_shape_is_a_typed_error(part):
    from secure_hermes.attachments.types import AttachmentError
    from secure_hermes.gateway import _decode_attachment

    with pytest.raises(AttachmentError) as info:
        _decode_attachment(part, 1)
    assert info.value.code == "SH_BAD_ATTACHMENT"


@pytest.mark.parametrize(
    "change",
    [
        {"egress_enabled": "false"},
        {"egress_enabled": 0},
        {"max_input_tokens": -1},
        {"max_output_tokens": "4096"},
        {"confidence_threshold": 7},
        {"max_tool_iterations": 0},
        {"kill_switch": {"severe_hits": 0}},
        {"kill_switch": 5},
        {"workspace_tools": "read_file"},  # iterated as letters: no tool confined to the workspace
        {"workspace_tools": [5]},
        {"label_markers": {"SECRET": [1]}},  # every later request failed on the marker search
        {"label_markers": {"SECRET": "SECRET"}},
        {"secret_approved_task_types": "summarise"},
        {"tools_max_level": ["read_file"]},
        {"tools_max_level": {"read_file": 5}},
        {"profiles": {"OPEN": 1}},
        {"attachments": []},
    ],
)
def test_a_policy_value_of_the_wrong_type_or_range_is_refused(config_dir, change):
    """bool("false") is True: a manual kill switch written as a string left egress on, silently."""
    set_policy(config_dir, **change)
    with pytest.raises(ValueError):
        Policy(config_dir / "policy.json")


def test_a_policy_file_that_breaks_while_running_switches_egress_off(config_dir):
    """A file the gateway cannot read may be an operator's hurried attempt to stop egress: the
    rules in force stay, egress goes off, and the reason is reported. Fixing the file restores it."""
    path = config_dir / "policy.json"
    good = path.read_text()
    policy = Policy(path)
    version = policy.current().version
    assert policy.current().egress_enabled
    set_policy(config_dir, egress_enabled="false")
    doc = policy.current()
    assert doc.version == version and not doc.egress_enabled and "egress is off" in (policy.rejected or "")
    path.write_text(good)
    set_policy(config_dir, version="2099.02.02")
    assert policy.current().egress_enabled and policy.rejected is None


def test_a_policy_file_that_is_missing_for_a_moment_does_not_fail_requests(config_dir):
    """An editor that saves by delete-and-create leaves no file for an instant: that was a 500."""
    path = config_dir / "policy.json"
    good = path.read_text()
    policy = Policy(path)
    path.unlink()
    assert not policy.current().egress_enabled and "cannot be read" in (policy.rejected or "")
    path.write_text(good)
    assert policy.current().egress_enabled and policy.rejected is None


def test_a_policy_file_moved_away_and_back_unchanged_restores_egress(config_dir):
    """The same bytes with the same timestamp: the stamp matched the version that was in force
    before, so the file was not read again and egress stayed off until someone touched it."""
    path = config_dir / "policy.json"
    policy = Policy(path)
    aside = path.with_suffix(".aside")
    path.rename(aside)
    assert not policy.current().egress_enabled and policy.rejected
    aside.rename(path)
    assert policy.current().egress_enabled and policy.rejected is None


def test_a_policy_file_nested_too_deep_does_not_fail_requests(config_dir):
    path = config_dir / "policy.json"
    policy = Policy(path)
    path.write_text("[" * 100_000)
    assert not policy.current().egress_enabled and "not a valid policy" in (policy.rejected or "")


def test_the_shipped_policy_passes_the_strict_checks():
    from pathlib import Path

    doc = Policy(Path(__file__).resolve().parents[1] / "config" / "policy.json").current()
    assert doc.egress_enabled and "read_file" in doc.workspace_tools and doc.label_markers


async def test_readyz_shows_a_rejected_policy_without_signers(client, config_dir):
    (config_dir / "policy.json").write_text("{")
    checks = (await client.get("/readyz")).json()["checks"]
    assert "egress is off" in checks["policy_rejected"]


@pytest.mark.parametrize(
    "body, error",
    [
        ([], LocalModelInvalid),
        ({"choices": ["x"]}, LocalModelInvalid),
        ({"choices": [{"message": "text"}]}, LocalModelInvalid),
        ({"choices": [{"message": {"content": "ok"}}], "usage": "n/a"}, LocalModelInvalid),
        ({"choices": [{"message": {"content": 5}}]}, LocalModelInvalid),
        ({"choices": [{"message": {"content": ["parts"]}}]}, LocalModelInvalid),
        ({"choices": [{"message": {"content": "ok", "tool_calls": "x"}}]}, LocalModelInvalid),
        ({"choices": [{"message": {"content": "ok", "tool_calls": [5]}}]}, LocalModelInvalid),
        ({"choices": [{"message": {"content": "ok", "tool_calls": [{"function": "x"}]}}]}, LocalModelInvalid),
        (
            {"choices": [{"message": {"content": "", "tool_calls": [{"function": {"name": "f", "arguments": 5}}]}}]},
            LocalModelInvalid,
        ),
    ],
)
async def test_a_local_answer_of_the_wrong_shape_is_an_invalid_answer(settings, body, error):
    """Any 200 that is not a chat completion, and an answer the filter cut to nothing, must reach
    the fallback (the device, or a 503), not a 500 or an empty answer."""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    model = LocalModel(settings.local, "d", "a", client=httpx.AsyncClient(transport=transport))
    with pytest.raises(error):
        await model.answer([{"role": "user", "content": "hi"}], None, 64)
    await model.aclose()


async def test_a_filtered_empty_local_answer_is_the_filtered_kind(settings):
    from secure_hermes.local_model import LocalModelFiltered

    body = {"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    model = LocalModel(settings.local, "d", "a", client=httpx.AsyncClient(transport=transport))
    with pytest.raises(LocalModelFiltered):
        await model.answer([{"role": "user", "content": "hi"}], None, 64)
    await model.aclose()


@pytest.mark.parametrize("usage", [{"prompt_tokens": None}, {"prompt_tokens": "12", "completion_tokens": -1}, None])
async def test_token_counts_that_are_not_numbers_do_not_fail_a_local_answer(settings, usage):
    """A null or a string in `usage` failed in the gateway after the turn was recorded as answered."""
    body = {"choices": [{"message": {"content": "ok"}}], "usage": usage}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    model = LocalModel(settings.local, "d", "a", client=httpx.AsyncClient(transport=transport))
    res = await model.answer([{"role": "user", "content": "hi"}], None, 64)
    assert res["message"]["content"] == "ok"
    assert all(isinstance(v, int) and v >= 0 for v in res["usage"].values())
    await model.aclose()


async def test_a_doubt_raised_secret_is_refused_again_when_the_same_request_is_resent(client, gateway, fakes):
    """The 503 says "retryable". The retry found the session already Secret, took that for the
    policy's routing, and was answered by the provider from plaintext."""
    from secure_hermes.levels import Level

    local = foundry_answers(fakes)
    local.level, local.confidence = Level.SENSITIVE, 0.4
    codes = [
        (await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers("again"))).status_code
        for _ in range(3)
    ]
    assert codes == [503, 503, 503] and local.answer_calls == [] and fakes[2].calls == []
    assert gateway.audit.request(last_request(gateway)[0])["reason"] == "low_confidence"
