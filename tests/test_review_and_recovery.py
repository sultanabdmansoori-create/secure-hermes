"""Execution control from architecture §F: crash recovery from checkpoints, retries linked by turn
id with a byte-identical payload, and human approval of answers (drafts until the user approves).
"""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from secure_hermes.app import create_app
from secure_hermes.audit import AuditStore
from secure_hermes.egress import Finished, ProviderError, TextDelta
from secure_hermes.portal.app import create_portal_app
from secure_hermes.webui import action_review, pipe_secure_hermes
from secure_hermes.webui.action_review import Action, answer_digest, split_at
from secure_hermes.webui.pipe_secure_hermes import Pipe

from .conftest import chat, headers, sid
from .test_portal import CFG

MEMO = "Memo: Khalid Al Mansoori approved AED 4,200,000 for Project Falcon with Oryx Gate."


def events(audit: AuditStore, request_id: str | None = None) -> list[tuple[str, str | None, dict]]:
    rows = audit._db.execute("SELECT action, object_ref, detail FROM audit_event ORDER BY event_id").fetchall()
    return [(a, ref, json.loads(d)) for a, ref, d in rows if request_id is None or ref == request_id]


# ------------------------------------------------------------------------------------------------
# Crash recovery and retries


def test_recovery_ends_interrupted_requests_by_stage(tmp_path):
    audit = AuditStore(tmp_path / "a.db")
    for rid, states in {
        "before": ["RECEIVED", "SANITIZED", "EGRESS_CHECKED"],
        "after": ["RECEIVED", "EGRESS_CHECKED", "STREAMING"],
        "done": ["RECEIVED", "EGRESS_CHECKED", "STREAMING", "DONE"],
    }.items():
        audit.open_request(rid, "s", "t-" + rid, "dev", "v1")
        for st in states:
            audit.checkpoint(rid, st)
    audit.close()
    audit = AuditStore(tmp_path / "a.db")  # a new process: no in-memory sequence numbers
    recovered = dict(audit.recover_interrupted())
    assert recovered == {"before": "interrupted_before_egress", "after": "interrupted_after_egress"}
    assert audit.states("before")[-1] == "CRASHED" and audit.states("done")[-1] == "DONE"
    assert audit.recover_interrupted() == []  # idempotent
    assert audit.verify_chain()
    assert any(a == "recovery.done" and d == {"requests": 2} for a, _, d in events(audit))


async def test_a_turn_killed_before_egress_is_recovered_and_its_retry_sends_the_same_payload(gateway, fakes):
    _, _, egress = fakes
    # The worker dies after the turn was cleared to leave but before the provider call.
    turn = await gateway.prepare(chat(MEMO), sid(), "turn-7")
    assert gateway.audit.states(turn.request_id)[-1] == "EGRESS_CHECKED"
    app = create_app(gateway)  # the restart
    async with app.router.lifespan_context(app):
        assert gateway.audit.states(turn.request_id)[-1] == "CRASHED"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c:
            r = await c.post("/v1/chat/completions", json=chat(MEMO), headers={**headers(), "X-SH-Turn": "turn-7"})
            metrics = (await c.get("/metrics")).text
        retry = r.headers["x-sh-request-id"]
        log = events(gateway.audit, retry)
    assert r.status_code == 200 and len(egress.calls) == 1  # answered once, by the retry
    resumed = next(d for a, _, d in log if a == "request.resumed")
    assert resumed == {"from": turn.request_id, "error_code": "interrupted_before_egress"}
    assert ("request.payload_compared", retry, {"identical": True}) in log  # same masked bytes: cache hits
    assert 'sh_requests_recovered_total{stage="before_egress"} 1' in metrics
    assert "sh_requests_resumed_total 1" in metrics


async def test_a_retry_after_a_failed_stream_is_linked_and_identical(client, gateway, fakes):
    _, _, egress = fakes
    egress.script = [TextDelta("Partial "), TextDelta("answer"), Finished("stop", 1, 1)]
    egress.error_after_first = ProviderError("reset", code="stream_error")
    h = {**headers(), "X-SH-Turn": "turn-9"}
    async with client.stream("POST", "/v1/chat/completions", json=chat(MEMO, stream=True), headers=h) as r:
        first = r.headers["x-sh-request-id"]
        assert "stream_error" in "".join([ln async for ln in r.aiter_lines()])
    egress.error_after_first = None
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=h)
    log = events(gateway.audit, r.headers["x-sh-request-id"])
    assert any(a == "request.resumed" and d["from"] == first for a, _, d in log)
    assert ("request.payload_compared", r.headers["x-sh-request-id"], {"identical": True}) in log
    assert json.dumps(egress.calls[0]["messages"]) == json.dumps(egress.calls[1]["messages"])


async def test_a_retry_without_a_turn_header_is_linked_by_its_messages(client, gateway, fakes):
    """Hermes sends no X-SH-Turn: its retry of a failed call (same messages) is still linked."""
    _, _, egress = fakes
    egress.script = [TextDelta("Partial "), TextDelta("answer"), Finished("stop", 1, 1)]
    egress.error_after_first = ProviderError("reset", code="stream_error")
    async with client.stream("POST", "/v1/chat/completions", json=chat(MEMO, stream=True), headers=headers()) as r:
        first = r.headers["x-sh-request-id"]
        assert "stream_error" in "".join([ln async for ln in r.aiter_lines()])
    egress.error_after_first = None
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    log = events(gateway.audit, r.headers["x-sh-request-id"])
    assert any(a == "request.resumed" and d["from"] == first for a, _, d in log)
    assert ("request.payload_compared", r.headers["x-sh-request-id"], {"identical": True}) in log
    other = await client.post("/v1/chat/completions", json=chat(MEMO + " And the runner-up?"), headers=headers())
    assert not any(a == "request.resumed" for a, _, _ in events(gateway.audit, other.headers["x-sh-request-id"]))


async def test_a_turn_without_a_turn_id_or_with_a_new_one_is_not_linked(client, gateway):
    for h in (headers(), {**headers(), "X-SH-Turn": "fresh"}):
        r = await client.post("/v1/chat/completions", json=chat("What is the capital of France?"), headers=h)
        assert not any(a == "request.resumed" for a, _, _ in events(gateway.audit, r.headers["x-sh-request-id"]))


# ------------------------------------------------------------------------------------------------
# Human approval: the gateway's record


async def _answer(client, session: str = "s1") -> str:
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers(session))
    assert r.status_code == 200
    return r.headers["x-sh-request-id"]


async def test_draft_then_approve_is_audited_without_text(client, gateway):
    rid = await _answer(client)
    digest = answer_digest("Oryx Gate won.")
    url = "/admin/sessions/s1/review"
    draft = {"message": "m-1", "verdict": "draft", "requests": [rid], "answer_sha256": digest}
    r = await client.post(url, json=draft, headers=headers())
    assert r.json() == {"verdict": "draft", "requests": 1}
    receipts = (await client.get("/admin/sessions/s1/requests", headers=headers())).json()["requests"]
    assert receipts[-1]["review"] == "draft"
    r = await client.post(
        url, json={"message": "m-1", "verdict": "approved", "answer_sha256": digest}, headers=headers()
    )
    assert r.json() == {"verdict": "approved"}
    actions = [a for a, ref, _ in events(gateway.audit) if ref == rid]
    assert "answer.draft" in actions and "answer.approved" in actions
    stored = json.dumps(events(gateway.audit)) + json.dumps(
        gateway.audit._db.execute("SELECT * FROM answer_review").fetchall()
    )
    assert "Oryx" not in stored and "m-1" not in stored  # hashes and ids only; not even the message id


async def test_approving_changed_text_is_recorded_as_an_edit(client):
    rid = await _answer(client)
    url = "/admin/sessions/s1/review"
    draft = {"message": "m-2", "verdict": "draft", "requests": [rid], "answer_sha256": answer_digest("Oryx Gate won.")}
    await client.post(url, json=draft, headers=headers())
    edited = answer_digest("Oryx Gate won, for AED 4.2 million.")
    r = await client.post(
        url, json={"message": "m-2", "verdict": "approved", "answer_sha256": edited}, headers=headers()
    )
    assert r.json() == {"verdict": "edited"}


async def test_reviews_are_scoped_to_the_caller_and_validated(client):
    rid = await _answer(client, "s1")
    url = "/admin/sessions/s2/review"  # another session of the same key cannot claim s1's request
    body = {"message": "m-3", "verdict": "draft", "requests": [rid], "answer_sha256": "a" * 64}
    assert (await client.post(url, json=body, headers=headers())).json()["requests"] == 0
    r = await client.post(url, json={"message": "m-3", "verdict": "approved"}, headers=headers())
    assert r.status_code == 404
    for bad in (
        {"message": "", "verdict": "approved"},
        {"message": "m", "verdict": "egress"},  # a click never authorises egress
        {"message": "m", "verdict": "draft", "requests": [], "answer_sha256": "a" * 64},
        {"message": "m", "verdict": "approved", "answer_sha256": "not-a-hash"},
    ):
        assert (await client.post("/admin/sessions/s1/review", json=bad, headers=headers())).status_code == 400
    r = await client.post("/admin/sessions/s1/review", json={"message": "m", "verdict": "approved"})
    assert r.status_code == 401


# ------------------------------------------------------------------------------------------------
# Human approval: Open WebUI (pipe draft, review buttons) through the real portal


class Upstream:
    """Fake Hermes and gateway behind the real portal; the gateway keeps drafts like the real one."""

    def __init__(self):
        self.reviews: list[dict] = []
        self.drafts: dict[str, str] = {}
        self.hermes: list[dict] = []
        self.answer = "Oryx Gate won."

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "hermes.test":
            body = json.loads(request.content)
            self.hermes.append(body)
            text = f"data: {json.dumps({'choices': [{'delta': {'content': self.answer}}]})}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
        path = request.url.path
        if path.endswith("/review"):
            body = json.loads(request.content)
            self.reviews.append({"path": path, **body})
            if body["verdict"] == "draft":
                self.drafts[body["message"]] = body["answer_sha256"]
                return httpx.Response(200, json={"verdict": "draft", "requests": len(body["requests"])})
            if body["message"] not in self.drafts:
                return httpx.Response(404, json={"error": {"message": "no draft answer with this id"}})
            same = body.get("answer_sha256") in (None, self.drafts[body["message"]])
            verdict = body["verdict"] if same or body["verdict"] != "approved" else "edited"
            return httpx.Response(200, json={"verdict": verdict})
        if path.endswith("/thinking"):
            return httpx.Response(200, json={"thinking": []})
        if path.endswith("/requests"):
            return httpx.Response(200, json={"requests": [{"request_id": f"r{len(self.hermes)}", "level": "OPEN"}]})
        return httpx.Response(404)


class Emitter:
    def __init__(self):
        self.events: list[dict] = []

    async def __call__(self, event: dict) -> None:
        self.events.append(event)

    def of(self, kind: str) -> list[dict]:
        return [e["data"] for e in self.events if e["type"] == kind]


ALICE = {"id": "8b0c2f9e-alice", "name": "Alice", "role": "user"}


@pytest.fixture
def owui(tmp_path):
    up = Upstream()
    portal = create_portal_app(
        replace(CFG, workspace=tmp_path / "ws"), client=httpx.AsyncClient(transport=httpx.MockTransport(up))
    )

    def client(timeout):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=portal), timeout=timeout)

    pipe, action = Pipe(), Action()
    for fn in (pipe, action):
        fn.valves.SERVICE_URL = "http://127.0.0.1:8080"
        fn.valves.SERVICE_KEY = "svc-secret"
        fn._client = client
    return pipe, action, up


async def _turn(pipe: Pipe, message_id: str = "msg-1") -> tuple[str, Emitter]:
    emitter = Emitter()
    body = {"model": "secure_hermes.agent", "messages": [{"role": "user", "content": "Who won the tender?"}]}
    res = await pipe.pipe(
        body, __user__=ALICE, __event_emitter__=emitter, __metadata__={"chat_id": "c-1", "message_id": message_id}
    )
    return "".join([o async for o in res if isinstance(o, str)]), emitter


def _chat(answer: str, message_id: str = "msg-1") -> dict:
    return {
        "model": "secure_hermes.agent",
        "chat_id": "c-1",
        "id": message_id,
        "session_id": "sock",
        "messages": [
            {"id": "u-1", "role": "user", "content": "Who won the tender?"},
            {"id": message_id, "role": "assistant", "content": answer},
        ],
    }


async def test_the_pipe_records_each_answer_as_a_draft_and_says_so(owui):
    pipe, _, up = owui
    text, ev = await _turn(pipe)
    assert text == "Oryx Gate won."
    draft = up.reviews[-1]
    assert draft["path"].startswith(f"/admin/sessions/{CFG.session}.") and draft["path"].endswith("/review")
    assert draft["verdict"] == "draft" and draft["message"] == "msg-1" and draft["requests"] == ["r1"]
    assert draft["answer_sha256"] == answer_digest(text)
    assert ev.of("status")[-1]["description"].endswith("draft: review with ✓ below")


async def test_review_can_be_switched_off(owui):
    pipe, _, up = owui
    pipe.valves.REQUIRE_REVIEW = False
    _, ev = await _turn(pipe)
    assert up.reviews == [] and "draft" not in ev.of("status")[-1]["description"]


async def test_approve_button_approves_and_detects_edits(owui):
    pipe, action, _ = owui
    text, _ = await _turn(pipe)
    reasoning = '<details type="reasoning" done="true">\n<summary>Thought</summary>\nComparing.\n</details>\n'
    ev = Emitter()
    res = await action.action(_chat(reasoning + text + "\n"), __user__=ALICE, __event_emitter__=ev, __id__="approve")
    assert res == {"verdict": "approved"}  # reasoning blocks and whitespace do not count as edits
    assert ev.of("status")[-1]["description"].startswith("✓ Approved")
    ev = Emitter()
    res = await action.action(_chat(text + " (checked)"), __user__=ALICE, __event_emitter__=ev, __id__="approve")
    assert res == {"verdict": "edited"} and "with your edits" in ev.of("notification")[-1]["content"]


async def test_approve_button_on_an_answer_without_a_draft_records_nothing(owui):
    _, action, _ = owui
    ev = Emitter()
    res = await action.action(_chat("Old answer", "msg-old"), __user__=ALICE, __event_emitter__=ev, __id__="approve")
    assert res is None and ev.of("notification")[-1]["type"] == "warning"


async def test_local_answer_button_asks_again_on_the_local_lane_only(owui):
    pipe, action, up = owui
    text, _ = await _turn(pipe)
    up.answer = "Locally: Oryx Gate won."
    ev = Emitter()
    res = await action.action(_chat(text), __user__=ALICE, __event_emitter__=ev, __id__="local")
    assert res == {"verdict": "local_requested"}
    system = up.hermes[-1]["messages"][0]["content"]
    assert "[[SH-LOCAL-ONLY]]" in system  # Sovereign: nothing goes to the cloud model
    assert [m["content"] for m in up.hermes[-1]["messages"][1:]] == ["Who won the tender?"]
    added = ev.of("message")[-1]["content"]
    assert "Local answer" in added and "Locally: Oryx Gate won." in added
    verdicts = [r["verdict"] for r in up.reviews]
    assert verdicts == ["draft", "local_requested", "draft"]  # the combined answer is the new draft
    assert up.reviews[-1]["answer_sha256"] == answer_digest(text + added)


async def test_the_buttons_send_nothing_to_an_impostor_portal(owui):
    _, action, up = owui
    action.valves.SERVICE_KEY = "a-different-key"
    ev = Emitter()
    assert await action.action(_chat("x"), __user__=ALICE, __event_emitter__=ev, __id__="approve") is None
    assert up.reviews == [] and ev.of("notification")[-1]["type"] == "error"


async def test_a_proof_that_is_not_ascii_is_an_impostor_not_an_error(owui):
    """``hmac.compare_digest`` raises TypeError for text that is not ASCII (review, 11 Dec)."""
    _, action, up = owui
    impostor = httpx.MockTransport(lambda request: httpx.Response(200, json={"proof": "é" * 64}))
    action._client = lambda timeout: httpx.AsyncClient(transport=impostor, timeout=timeout)
    ev = Emitter()
    assert await action.action(_chat("x"), __user__=ALICE, __event_emitter__=ev, __id__="approve") is None
    assert up.reviews == [] and ev.of("notification")[-1]["type"] == "error"


def test_the_action_and_the_pipe_agree_on_digests_and_ids():
    for text in ("Oryx Gate won.", "  Oryx\n\nGate won.  ", '<details type="reasoning">x</details>Oryx Gate won.'):
        assert action_review.answer_digest(text) == pipe_secure_hermes.answer_digest(text)
    for chat_id in ("c-1", "local:abc", None):
        msgs = [{"role": "user", "content": "hi"}]
        assert action_review.conversation_id(chat_id, msgs) == pipe_secure_hermes.conversation_id(chat_id, msgs)
    assert action_review.user_id_for("x") == pipe_secure_hermes.user_id_for("x")
    before, answer = split_at(_chat("a")["messages"], "nope")  # unknown id: the last answer
    assert answer is not None and answer["content"] == "a" and len(before) == 1
    assert action_review.Action.actions[0]["id"] == "approve"
    assert action_review.Action.actions[0]["icon_url"].startswith("data:image/svg+xml;base64,")
