"""Admission control, metrics and the SIEM export (ADR-34)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import re
import time
from pathlib import Path

import httpx
import pytest

from secure_hermes.admission import Admission, AdmissionRefused
from secure_hermes.app import audit_ndjson, create_app
from secure_hermes.attachments.service import DocumentService
from secure_hermes.audit import GENESIS, AuditStore
from secure_hermes.config import REPO_ROOT
from secure_hermes.egress import Finished, ProviderError, RouteSelected, TextDelta
from secure_hermes.local_model import LocalModelUnavailable
from secure_hermes.metrics import Metrics
from secure_hermes.policy import Policy

from .conftest import ADMIN_KEY, CLOUD_MODELS, GATEWAY_KEY, OTHER_KEY, chat, headers, set_policy

MEMO = "Memo: Aisha Al Suwaidi approved the Oryx Gate Facilities contract. Who approved it?"
_SAMPLE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*(\{[^{}]*\})? (-?[0-9.e+-]+|\+Inf|-Inf|NaN)$")


def _bearer(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _as_user(user: str, text: str = "Hello, what can you do?") -> dict:
    """A chat body from a multi-user front end that names its signed-in user (ADR-32)."""
    return {
        "model": "secure-hermes",
        "messages": [
            {"role": "system", "content": f"You help.\n[[SH-USER:{user}]]"},
            {"role": "user", "content": text},
        ],
    }


def _metrics(text: str) -> dict[str, float]:
    """Every sample of a Prometheus exposition, keyed by ``name{labels}``; asserts the format."""
    out = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        assert _SAMPLE.match(line), line
        name, value = line.rsplit(" ", 1)
        out[name] = float(value)
    return out


class _NoImages:
    """An image reader that is never needed (the test uploads text)."""

    async def read(self, data: bytes):
        raise AssertionError("no image in this test")

    async def aclose(self):
        pass


def _admission(config_dir: Path, tmp_path: Path, clock) -> tuple[Admission, AuditStore, Metrics]:
    audit, metrics = AuditStore(tmp_path / "adm.db"), Metrics()
    return Admission(Policy(config_dir / "policy.json"), audit, metrics, clock=clock), audit, metrics


# ---------------------------------------------------------------- admission: units


def test_policy_parses_and_validates_admission_limits(config_dir):
    policy = Policy(config_dir / "policy.json")
    doc = policy.current()
    assert (doc.max_in_flight, doc.per_principal_per_minute, doc.busy_wait_s) == (32, 120, 10.0)
    assert doc.version == "2026.12.07"
    bad_limits = ({"max_in_flight": 0}, {"per_principal_per_minute": "10"}, {"max_in_flight": True}, [])
    for bad in (*bad_limits, {"busy_wait_s": -1}, {"busy_wait_s": 600}, {"busy_wait_s": "5"}):
        set_policy(config_dir, admission=bad)
        with pytest.raises(ValueError):
            Policy(config_dir / "policy.json")


def test_sliding_window_refuses_with_the_seconds_until_a_slot_frees(config_dir, tmp_path):
    set_policy(config_dir, admission={"max_in_flight": 32, "per_principal_per_minute": 2})
    now = [1000.0]
    adm, audit, metrics = _admission(config_dir, tmp_path, lambda: now[0])
    adm.admit("chat", "kA").release()
    now[0] = 1030.0
    adm.admit("chat", "kA").release()
    now[0] = 1045.0
    with pytest.raises(AdmissionRefused) as exc:
        adm.admit("chat", "kA")
    assert exc.value.status == 429 and exc.value.code == "SH_RATE_LIMITED" and exc.value.retryable
    assert exc.value.retry_after == 15  # the call at t=1000 leaves the window at t=1060
    adm.admit("chat", "kA", "u12345").release()  # another user of the same key has its own budget
    now[0] = 1060.5
    adm.admit("chat", "kA").release()  # sliding, not a fixed minute: one place has freed
    with pytest.raises(AdmissionRefused):
        adm.admit("chat", "kA")
    assert metrics.value("sh_admission_refusals_total", code="SH_RATE_LIMITED", route="chat") == 2
    refusals = [r for r in audit._db.execute("SELECT detail FROM audit_event WHERE action = 'admission.refused'")]
    assert len(refusals) == 2 and json.loads(refusals[0][0])["principal"] == "kA"
    assert audit.verify_chain()


def test_in_flight_cap_and_idempotent_release_follow_the_policy_reload(config_dir, tmp_path):
    set_policy(config_dir, admission={"max_in_flight": 1, "per_principal_per_minute": 100})
    adm, _, metrics = _admission(config_dir, tmp_path, lambda: 0.0)
    held = adm.admit("chat", "kA")
    with pytest.raises(AdmissionRefused) as exc:
        adm.admit("documents", "kB")
    assert exc.value.code == "SH_BUSY" and exc.value.retry_after == 1
    set_policy(config_dir, admission={"max_in_flight": 2, "per_principal_per_minute": 100})  # hot reload
    second = adm.admit("documents", "kB")
    assert adm.in_flight == 2 and metrics.value("sh_in_flight") == 2
    assert held.release() and not held.release()  # a second release frees nothing
    second.release()
    assert adm.in_flight == 0 and metrics.value("sh_in_flight") == 0
    # Lowering the per-minute limit below what is already in the window: wait for enough to age out.
    set_policy(config_dir, admission={"max_in_flight": 2, "per_principal_per_minute": 1})
    with pytest.raises(AdmissionRefused) as exc:
        adm.admit("chat", "kA")
    assert exc.value.code == "SH_RATE_LIMITED" and exc.value.retry_after == 60


# ---------------------------------------------------------------- admission: over HTTP


async def test_33_concurrent_streams_one_busy_and_every_slot_released(client, gateway, fakes, config_dir):
    set_policy(config_dir, admission={"max_in_flight": 32, "per_principal_per_minute": 120, "busy_wait_s": 0})
    _, _, egress = fakes
    gate, waiting = asyncio.Event(), []

    async def held_stream(messages, tools, max_tokens, tool_choice=None):
        waiting.append(1)
        await gate.wait()  # the cloud model has not answered yet: the request is in flight
        yield RouteSelected(CLOUD_MODELS[0], 1)
        yield TextDelta("All good.")
        yield Finished("stop", 10, 3)

    egress.stream = held_stream
    tasks = [
        asyncio.create_task(
            client.post(
                "/v1/chat/completions", json=chat("Hello there, any news?", stream=True), headers=headers(f"c{i}")
            )
        )
        for i in range(33)
    ]
    for _ in range(500):
        if len(waiting) == 32 and sum(t.done() for t in tasks) == 1:
            break
        await asyncio.sleep(0.01)
    assert len(waiting) == 32 and sum(t.done() for t in tasks) == 1
    gate.set()
    results = await asyncio.gather(*tasks)
    busy = [r for r in results if r.status_code == 429]
    assert len(busy) == 1 and sum(r.status_code == 200 for r in results) == 32
    err = busy[0].json()["error"]
    assert err["code"] == "SH_BUSY" and err["retryable"] is True and err["type"] == "rate_limit_error"
    assert busy[0].headers["retry-after"] == "1"
    assert all("All good." in r.text and "[DONE]" in r.text for r in results if r.status_code == 200)
    m = _metrics((await client.get("/metrics")).text)
    assert m["sh_in_flight"] == 0
    assert m['sh_admission_refusals_total{code="SH_BUSY",route="chat"}'] == 1
    assert m['sh_refusals_total{code="SH_BUSY"}'] == 1
    assert m['sh_request_duration_seconds_count{lane="cloud"}'] == 32
    rows = gateway.audit._db.execute("SELECT detail FROM audit_event WHERE action = 'admission.refused'").fetchall()
    assert len(rows) == 1 and json.loads(rows[0][0])["code"] == "SH_BUSY"


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_stream_holds_its_slot_until_the_client_disconnects(gateway, fakes, spec_version):
    """Uvicorn (ASGI 2.3) reports a disconnect, which cancels the stream; with ASGI 2.4 the next
    write fails. Either way the slot is released (no leak)."""
    _, _, egress = fakes
    streaming = asyncio.Event()

    async def endless(messages, tools, max_tokens, tool_choice=None):
        yield RouteSelected(CLOUD_MODELS[0], 1)
        for i in range(100_000):
            yield TextDelta(f"word{i} ")
            if i == 3:
                streaming.set()
            await asyncio.sleep(0.005)

    egress.stream = endless
    app = create_app(gateway)
    body = json.dumps(chat("Hello there, any news?", stream=True)).encode()
    gone, sent, first = asyncio.Event(), [], [True]

    async def receive():
        if first[0]:
            first[0] = False
            return {"type": "http.request", "body": body, "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if gone.is_set() and message["type"] == "http.response.body":
            raise OSError("connection closed")
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"gw"),
            (b"content-type", b"application/json"),
            (b"authorization", f"Bearer {GATEWAY_KEY}".encode()),
            (b"x-sh-session", b"stream-1"),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("gw", 80),
    }
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://gw") as c:
        task = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(streaming.wait(), 5)
        assert any(m["type"] == "http.response.start" and m["status"] == 200 for m in sent)
        assert _metrics((await c.get("/metrics")).text)["sh_in_flight"] == 1  # mid-stream: still in flight
        gone.set()
        await asyncio.wait_for(task, 5)  # the stream ends without an error
        m = _metrics((await c.get("/metrics")).text)
    assert m["sh_in_flight"] == 0
    assert m['sh_request_duration_seconds_count{lane="cloud"}'] == 1
    assert 'sh_refusals_total{code="SH_INTERNAL"}' not in m


async def test_rate_limit_is_per_principal(client, gateway, config_dir):
    set_policy(config_dir, admission={"max_in_flight": 32, "per_principal_per_minute": 2})

    async def call(body, key=GATEWAY_KEY, session="r1"):
        return await client.post("/v1/chat/completions", json=body, headers={**_bearer(key), "X-SH-Session": session})

    plain = chat("Hello, what can you do?")
    assert [(await call(plain)).status_code for _ in range(2)] == [200, 200]
    limited = await call(plain)
    assert limited.status_code == 429
    err = limited.json()["error"]
    assert err["code"] == "SH_RATE_LIMITED" and err["retryable"] is True and err["request_id"] is None
    assert 1 <= int(limited.headers["retry-after"]) <= 60
    # Two signed-in users of the same key are limited separately, and apart from the key itself.
    for user in ("alice01", "bobby02"):
        statuses = [(await call(_as_user(user), session=f"u-{user}")).status_code for _ in range(3)]
        assert statuses == [200, 200, 429]
    # Another key is another principal.
    assert [(await call(plain, OTHER_KEY)).status_code for _ in range(3)] == [200, 200, 429]
    # Documents share the caller's budget and the in-flight cap.
    gateway.documents = DocumentService(gateway.policy, _NoImages())
    files = {"files": ("a.txt", b"note", "text/plain")}
    docs = await client.post("/v1/documents", files=files, headers=_bearer(GATEWAY_KEY))
    assert docs.status_code == 429 and docs.json()["error"]["code"] == "SH_RATE_LIMITED"
    docs = await client.post("/v1/documents", files=files, headers={**_bearer(OTHER_KEY)})
    assert docs.status_code == 429  # OTHER_KEY used its two calls above
    rows = gateway.audit._db.execute("SELECT detail FROM audit_event WHERE action = 'admission.refused'").fetchall()
    details = [json.loads(d) for (d,) in rows]
    assert len(details) == 6
    assert {d["principal"].split("/")[-1] for d in details} >= {"alice01", "bobby02"}
    assert all(set(d) == {"code", "route", "principal", "in_flight", "max_in_flight", "per_principal_per_minute",
                          "retry_after_s"} for d in details)  # fmt: skip
    # An unauthenticated caller is refused before admission and uses nobody's budget.
    assert (await call(plain, "wrong-key")).status_code == 401


async def test_every_exit_path_frees_its_slot(client, gateway, fakes, config_dir):
    _, local, egress = fakes
    gateway.documents = DocumentService(gateway.policy, _NoImages())
    post = client.post
    assert (await post("/v1/chat/completions", json=chat("Hi there"), headers=headers())).status_code == 200
    big = await post("/v1/chat/completions", json=chat("word " * 200_000), headers=headers())
    assert big.status_code == 413  # refused in prepare, after admission
    bad = await post("/v1/chat/completions", json={"messages": "not a list"}, headers=headers())
    assert bad.status_code == 400
    egress.script = [TextDelta("Partial "), TextDelta("answer"), Finished("stop", 1, 1)]
    egress.error_after_first = ProviderError("boom", code="provider_5xx")  # fails mid-stream
    mid = await post("/v1/chat/completions", json=chat("Hi there", stream=True), headers=headers())
    assert mid.status_code == 200 and "provider_5xx" in mid.text
    set_policy(config_dir, egress_enabled=False)
    local.answer_error = LocalModelUnavailable("down")  # fails before the first event: a 503
    down = await post("/v1/chat/completions", json=chat(MEMO, stream=True), headers=headers())
    assert down.status_code == 503 and down.json()["error"]["code"] == "SH_LOCAL_ONLY_UNAVAILABLE"
    files = {"files": ("a.txt", b"note", "text/plain")}
    assert (await post("/v1/documents", files=files, headers=_bearer(GATEWAY_KEY))).status_code == 200
    empty = await post("/v1/documents", data={"x": "1"}, headers=_bearer(GATEWAY_KEY))
    assert empty.status_code == 400
    m = _metrics((await client.get("/metrics")).text)
    assert m["sh_in_flight"] == 0
    assert m['sh_refusals_total{code="SH_INPUT_TOO_LARGE"}'] == 1
    assert m['sh_refusals_total{code="provider_5xx"}'] == 1  # the error inside the stream
    assert m['sh_refusals_total{code="SH_LOCAL_ONLY_UNAVAILABLE"}'] == 1


async def test_rate_limit_follows_the_policy_reload(client, config_dir):
    set_policy(config_dir, admission={"max_in_flight": 32, "per_principal_per_minute": 1})
    assert (await client.post("/v1/chat/completions", json=chat("Hi there"), headers=headers())).status_code == 200
    assert (await client.post("/v1/chat/completions", json=chat("Hi there"), headers=headers())).status_code == 429
    set_policy(config_dir, admission={"max_in_flight": 32, "per_principal_per_minute": 3})
    statuses = [
        (await client.post("/v1/chat/completions", json=chat("Hi there"), headers=headers())).status_code
        for _ in range(3)
    ]
    assert statuses == [200, 200, 429]


# ---------------------------------------------------------------- metrics


async def test_metrics_parse_and_move_after_a_turn(client, gateway, fakes):
    before = _metrics((r := await client.get("/metrics")).text)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert before["sh_in_flight"] == 0 and before["sh_kill_switch_tripped"] == 0 and before["sh_egress_enabled"] == 1
    assert before['sh_cloud_tokens_total{direction="input"}'] == 0
    # Known series start at 0, so an alert's increase() sees the first event.
    assert before['sh_guard_hits_total{severity="severe"}'] == 0
    assert before['sh_admission_refusals_total{code="SH_RATE_LIMITED",route="documents"}'] == 0
    for family in ("sh_requests_total", "sh_guard_hits_total", "sh_request_duration_seconds"):
        assert f"# TYPE {family} " in r.text

    turn = await client.post("/v1/chat/completions", json=chat(MEMO, stream=True), headers=headers())
    assert turn.status_code == 200
    assert (await client.post("/v1/chat/completions", json=chat(MEMO), headers=_bearer("nope"))).status_code == 401
    gateway._kill_switch_tripped = True
    text = (await client.get("/metrics")).text
    m = _metrics(text)
    assert m['sh_requests_total{decision="MASKED_EGRESS",lane="cloud",level="CONFIDENTIAL"}'] == 1
    assert m['sh_cloud_tokens_total{direction="input"}'] == 100  # FakeEgress: Finished("stop", 100, 20)
    assert m['sh_cloud_tokens_total{direction="output"}'] == 20
    assert m['sh_cloud_tokens_total{direction="cached_input"}'] == 0  # the fake reports no cache hit
    assert m["sh_cloud_cost_usd_total"] == pytest.approx((100 * 2.0 + 20 * 10.0) / 1e6)
    assert m['sh_request_duration_seconds_count{lane="cloud"}'] == 1
    assert m['sh_request_duration_seconds_bucket{lane="cloud",le="+Inf"}'] == 1
    assert m['sh_refusals_total{code="SH_UNAUTHORIZED"}'] == 1
    assert m["sh_kill_switch_tripped"] == 1 and m["sh_in_flight"] == 0
    assert 'sh_build_info{mode="live",policy_version="2026.12.07",release="test"} 1' in text
    # Content-free: no value from the memo, no session id, no key or key fingerprint.
    from secure_hermes.sessions import owner_of

    for secret in ("Aisha", "Oryx", "s1", GATEWAY_KEY, owner_of(GATEWAY_KEY)):
        assert secret not in text


async def test_metrics_count_guard_hits_kill_switch_and_local_lane(client, gateway, config_dir):
    set_policy(config_dir, kill_switch={"severe_hits": 1, "window_s": 60})
    # A sanitizer bug lets a vault value through, reformatted: the guard catches it (severe).
    vault, _ = gateway.vaults.get_or_create("g1")
    result = await gateway.sanitizer.sanitize([{"role": "user", "content": MEMO}], vault, new_session=True)
    vault.token_for("ID", "784-1990-1234567-6")
    result.segmented.segments[0].masked += " Ref 784 1990 1234567 6"
    assert gateway._guarded_payload("r1", result, vault)[0] is None
    set_policy(config_dir, egress_enabled=False)
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    m = _metrics((await client.get("/metrics")).text)
    assert m['sh_guard_hits_total{severity="severe"}'] >= 1
    assert m["sh_kill_switch_trips_total"] == 1 and m["sh_kill_switch_tripped"] == 1
    assert m['sh_requests_total{decision="LOCAL_ONLY",lane="local",level="CONFIDENTIAL"}'] == 1
    assert m["sh_egress_enabled"] == 0
    assert m['sh_request_duration_seconds_count{lane="local"}'] == 1


def test_metrics_render_histogram_and_escape_labels():
    metrics = Metrics()
    for seconds in (0.2, 0.7, 3.0, 50.0):
        metrics.observe("sh_request_duration_seconds", seconds, lane="cloud")
    metrics.inc("sh_refusals_total", code='odd"code\\x')
    m = _metrics(metrics.render())
    buckets = [
        m[f'sh_request_duration_seconds_bucket{{lane="cloud",le="{b}"}}'] for b in ("0.5", "1", "5", "45", "+Inf")
    ]
    assert buckets == [1, 2, 3, 3, 4]
    assert m['sh_request_duration_seconds_sum{lane="cloud"}'] == pytest.approx(53.9)
    assert m['sh_refusals_total{code="odd\\"code\\\\x"}'] == 1
    with pytest.raises(KeyError):
        metrics.inc("sh_not_declared_total")


# ---------------------------------------------------------------- SIEM export


async def test_audit_export_needs_the_operator_key_and_verifies_the_chain(client, gateway):
    assert (await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())).status_code == 200
    for key in (GATEWAY_KEY, "nope"):
        refused = await client.get("/admin/audit/export", headers=_bearer(key))
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "SH_FORBIDDEN"
    assert (await client.get("/admin/audit/export")).status_code == 403

    r = await client.get("/admin/audit/export", headers=_bearer(ADMIN_KEY))
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in r.text.splitlines()]
    events, trailer = lines[:-1], lines[-1]
    assert trailer == {"chain_ok": True, "count": len(events)} and len(events) >= 5
    prev = GENESIS
    for e in events:  # a SIEM can re-verify the chain from the exported fields alone
        assert e["prev_hash"] == prev
        body = json.dumps([e["ts"], e["actor"], e["action"], e["object_ref"], e["detail"]], sort_keys=True)
        assert hashlib.sha256((prev + body).encode()).hexdigest() == e["hash"]
        assert e["time"].endswith("+00:00")
        prev = e["hash"]
    assert [e["event_id"] for e in events] == sorted(e["event_id"] for e in events)
    assert "Aisha" not in r.text and "Oryx" not in r.text  # content-free

    page = await client.get(f"/admin/audit/export?after_id={events[1]['event_id']}&limit=2", headers=_bearer(ADMIN_KEY))
    paged = [json.loads(line) for line in page.text.splitlines()]
    assert [e["event_id"] for e in paged[:-1]] == [events[2]["event_id"], events[3]["event_id"]]
    assert paged[-1] == {"chain_ok": True, "count": 2}
    later = await client.get(f"/admin/audit/export?since={events[-1]['ts']}", headers=_bearer(ADMIN_KEY))
    assert later.text.splitlines()[-1] == '{"chain_ok":true,"count":0}'
    for bad in (0, 5001):
        r = await client.get(f"/admin/audit/export?limit={bad}", headers=_bearer(ADMIN_KEY))
        assert r.status_code == 400 and r.json()["error"]["code"] == "SH_BAD_LIMIT"

    gateway.audit._db.execute("UPDATE audit_event SET action = 'state.ALTERED' WHERE event_id = 2")
    tampered = await client.get("/admin/audit/export", headers=_bearer(ADMIN_KEY))
    assert json.loads(tampered.text.splitlines()[-1]) == {"chain_ok": False, "count": len(events)}


def _siem_export_module():
    spec = importlib.util.spec_from_file_location("siem_export", REPO_ROOT / "scripts" / "siem_export.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_siem_export_script_pages_resumes_and_flags_a_broken_chain(tmp_path):
    siem = _siem_export_module()
    audit = AuditStore(tmp_path / "a.db")
    for i in range(5):
        audit.event("gateway", "test.event", f"r{i}", {"n": i})
    seen_params = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {ADMIN_KEY}"
        q = request.url.params
        seen_params.append(dict(q))
        events, ok = audit.export(float(q.get("since", 0)), int(q.get("after_id", 0)), int(q["limit"]))
        return httpx.Response(200, text=audit_ndjson(events, ok), headers={"content-type": "application/x-ndjson"})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://gw")
    out, state = io.StringIO(), tmp_path / "state.json"
    assert siem.export_once(client, ADMIN_KEY, out, state, limit=2) == (5, True)
    assert len(seen_params) == 3 and "since" in seen_params[0] and seen_params[1]["after_id"] == "2"
    assert [json.loads(line)["object_ref"] for line in out.getvalue().splitlines()] == [f"r{i}" for i in range(5)]
    assert json.loads(state.read_text())["after_id"] == 5

    audit.event("gateway", "test.event", "r5", {"n": 5})
    out2 = io.StringIO()
    assert siem.export_once(client, ADMIN_KEY, out2, state, limit=2) == (1, True)  # resumes, no duplicates
    assert json.loads(out2.getvalue())["object_ref"] == "r5"

    audit._db.execute("UPDATE audit_event SET detail = '{\"n\": 99}' WHERE event_id = 3")
    out3 = io.StringIO()
    assert siem.export_once(client, ADMIN_KEY, out3, state) == (0, False)
    assert json.loads(out3.getvalue())["action"] == "siem_export.chain_broken"
    out4 = io.StringIO()
    assert siem.export_once(client, ADMIN_KEY, out4, state) == (0, False)
    assert out4.getvalue() == ""  # the break is reported once, not on every poll

    def refusing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"code": "SH_FORBIDDEN"}})

    with pytest.raises(siem.ExportError, match="SH_FORBIDDEN"):
        siem.export_once(httpx.Client(transport=httpx.MockTransport(refusing), base_url="http://gw"), "k", out, state)


async def test_a_request_over_the_cap_waits_for_a_slot_then_is_answered(client, gateway, fakes, config_dir):
    """Adversarial test, 2026-12-07: 40 sessions at once against the real models, each turn about
    5 s; with an immediate 429 the client's two 1 s retries ran out and 8 turns failed."""
    set_policy(config_dir, admission={"max_in_flight": 1, "per_principal_per_minute": 120, "busy_wait_s": 5})
    _, _, egress = fakes
    gate, started, waiting = asyncio.Event(), asyncio.Event(), []

    async def held_stream(messages, tools, max_tokens, tool_choice=None):
        waiting.append(1)
        started.set()
        await gate.wait()
        yield RouteSelected(CLOUD_MODELS[0], 1)
        yield TextDelta("All good.")
        yield Finished("stop", 10, 3)

    egress.stream = held_stream
    first = asyncio.create_task(
        client.post("/v1/chat/completions", json=chat("Hello there, any news?", stream=True), headers=headers("c1"))
    )
    await asyncio.wait_for(started.wait(), 5)
    second = asyncio.create_task(
        client.post("/v1/chat/completions", json=chat("And any other news?", stream=True), headers=headers("c2"))
    )
    await asyncio.sleep(0.3)
    assert not second.done() and len(waiting) == 1  # waiting for the slot, no work started
    gate.set()
    r1, r2 = await asyncio.gather(first, second)
    assert r1.status_code == 200 and r2.status_code == 200 and "All good." in r2.text
    rows = gateway.audit._db.execute("SELECT 1 FROM audit_event WHERE action = 'admission.refused'").fetchall()
    assert rows == []


async def test_the_wait_is_bounded_then_busy(client, gateway, fakes, config_dir):
    set_policy(config_dir, admission={"max_in_flight": 1, "per_principal_per_minute": 120, "busy_wait_s": 0.3})
    _, _, egress = fakes
    gate, started, waiting = asyncio.Event(), asyncio.Event(), []

    async def held_stream(messages, tools, max_tokens, tool_choice=None):
        waiting.append(1)
        started.set()
        await gate.wait()
        yield RouteSelected(CLOUD_MODELS[0], 1)
        yield TextDelta("All good.")
        yield Finished("stop", 10, 3)

    egress.stream = held_stream
    first = asyncio.create_task(
        client.post("/v1/chat/completions", json=chat("Hello there, any news?", stream=True), headers=headers("c1"))
    )
    await asyncio.wait_for(started.wait(), 5)
    t0 = time.monotonic()
    busy = await client.post("/v1/chat/completions", json=chat("And any other news?"), headers=headers("c2"))
    assert busy.status_code == 429 and busy.json()["error"]["code"] == "SH_BUSY"
    assert 0.25 <= time.monotonic() - t0 < 3
    gate.set()
    assert (await first).status_code == 200
