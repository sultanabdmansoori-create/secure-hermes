"""Regressions from the portal failure of 2026-11-09 and the stress test that followed (ADR-23).

An Agent turn ("put the comparison in a table") wrote a CSV, saw its own header come back masked
("Vendor" -> [ORG_5], "Winner" -> [PERSON_4]), rewrote the file until the gateway's tool limit
refused the next call, and the portal showed an empty answer with "491 masked". Every "user" in
the agent's instructions had also become "[PERSON_1]".
"""
from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest
import respx

from secure_hermes.egress import Finished, TextDelta, ToolCall
from secure_hermes.portal.app import conversation_session, create_portal_app
from secure_hermes.sanitizer.pipeline import plausible_span
from secure_hermes.vault import SessionVault

from .conftest import chat, headers
from .test_egress import RESPONSES, egress as make_egress, sse
from .test_portal import CFG

MEMO = ("Memo: The Coastal Development Authority awarded the contract to Oryx Gate Facilities for AED 58,405,000, "
        "against Desert Pearl Systems at AED 61,200,000. Aisha Al Suwaidi approved it.")
TODO = [{"type": "function", "function": {"name": "todo", "parameters": {"type": "object", "properties": {}}}}]
WRITE = [{"type": "function", "function": {"name": "write_file", "parameters": {"type": "object", "properties": {}}}}]


# ---------------------------------------------------------------- what counts as a span

@pytest.mark.parametrize("text, span_type, ok", [
    ("User", "PERSON", False), ("Vendor", "ORG", False), ("Winner", "PERSON", False), ("Bidder", "ORG", False),
    ("Bid amount", "AMOUNT", False), ("Savings", "AMOUNT", False), ("Cheaper than competing bid", "ORG", False),
    ("Project Manager", "PERSON", False), ("Account", "IBAN", False), ("Phone", "CONTACT", False),
    ("Oryx Gate Facilities", "ORG", True), ("Ministry of Finance", "ORG", True), ("Aisha Al Suwaidi", "PERSON", True),
    ("Director of Procurement", "ORG", True), ("خالد الشامسي", "PERSON", True), ("هيئة تطوير السواحل", "ORG", True),
    ("AED 58,405,000", "AMOUNT", True), ("12.5 million dirhams", "AMOUNT", True), ("١٢٥٠٠ درهم", "AMOUNT", True),
    ("AE28 0358 7241 1347 0534 546", "IBAN", True), ("aisha@cda.gov.example", "CONTACT", True),
])
def test_plausible_span_drops_generic_words_and_headers(text, span_type, ok):
    assert plausible_span(text, span_type) is ok


def test_vault_remembers_what_the_model_wrote_not_originals():
    v = SessionVault.new("s-auth")
    org = v.token_for("ORG", "Oryx Gate Facilities")
    v.note_authored(f"Vendor,Bid amount\n{org},[AMOUNT_1],Winner")
    assert v.authored("vendor") and v.authored("Bid amount") and v.authored("WINNER")
    assert not v.authored("Oryx Gate Facilities")  # the model wrote a token, never the original
    assert not v.authored("ORG") and not v.authored("end")  # no matches inside tokens or words


# ---------------------------------------------------------------- sanitizer and guard

def _written_then_echoed(args: dict, tool_output: str) -> list[dict]:
    """A turn after the model's write_file call: history with the restored call and its result."""
    return [{"role": "user", "content": MEMO},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": json.dumps(args)}}]},
            {"role": "tool", "tool_call_id": "c1", "content": tool_output}]


async def test_model_own_words_are_not_masked_when_they_come_back(client, fakes, gateway):
    _, local, egress = fakes
    local.spans = [("Falconry Index", "ORG")]  # the local model proposes the model's header as a name
    egress.script = [ToolCall("c1", "write_file", json.dumps(
        {"path": "t.csv", "content": "Falconry Index,Bid\n[ORG_2],[AMOUNT_1]"})), Finished("tool_calls", 10, 5)]
    r = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": MEMO}],
                                                         "tools": WRITE}, headers=headers())
    args = json.loads(r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
    assert args["content"] == "Falconry Index,Bid\nOryx Gate Facilities,AED 58,405,000"  # restored for the tool

    egress.script = [TextDelta("Saved t.csv."), Finished("stop", 10, 5)]
    diff = "--- a/t.csv\n+Falconry Index,Bid\n+Oryx Gate Facilities,AED 58,405,000"
    r = await client.post("/v1/chat/completions", json={"messages": _written_then_echoed(args, diff), "tools": WRITE},
                          headers=headers())
    assert r.status_code == 200
    sent = json.dumps(egress.calls[-1]["messages"], ensure_ascii=False)
    assert sent.count("Falconry Index") == 2  # in the model's own call and in the tool result, as it wrote it
    assert "Oryx Gate Facilities" not in sent and "58,405,000" not in sent  # real values are still masked
    assert not [o for _, _, o in gateway.vaults.get("s1").items() if o == "Falconry Index"]


async def test_same_words_from_the_user_are_still_masked(client, fakes):
    _, local, egress = fakes
    local.spans = [("Falconry Index", "ORG")]
    await client.post("/v1/chat/completions", json=chat("The Falconry Index tender: " + MEMO), headers=headers())
    assert "Falconry Index" not in egress.payload_text()


async def test_generic_words_keep_the_agent_instructions_readable(client, fakes):
    ner, local, egress = fakes
    ner.NAMES = {**ner.NAMES, "User": "PERSON", "Vendor": "ORG"}  # what GLiNER proposed in the portal
    local.spans = [("Winner", "PERSON"), ("Bid amount", "AMOUNT")]
    system = ("User home directory: /home/x\nIf the user asks about setup, load the skill. Values written as [TYPE_n] "
              "are restored for the user.")
    body = {"messages": [{"role": "system", "content": system},
                         {"role": "user", "content": MEMO + "\nTable: Vendor | Bid amount | Winner"}]}
    await client.post("/v1/chat/completions", json=body, headers=headers())
    sent = egress.payload_text()
    assert "If the user asks" in sent and "restored for the user" in sent and "User home directory" in sent
    assert "Vendor | Bid amount | Winner" in sent
    assert "Aisha Al Suwaidi" not in sent


# ---------------------------------------------------------------- tool limit

def _rounds(n: int) -> list[dict]:
    msgs = [{"role": "user", "content": "go"}]
    for i in range(n):
        msgs += [{"role": "assistant", "content": None, "tool_calls": [
                    {"id": f"t{i}", "type": "function", "function": {"name": "todo", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": f"t{i}", "content": "ok"}]
    return msgs


async def test_tool_limit_ends_with_an_answer_not_an_error(client, fakes, gateway):
    _, _, egress = fakes
    egress.script = [ToolCall("x", "todo", "{}"), TextDelta("Here is what I found."), Finished("tool_calls", 10, 5)]
    r = await client.post("/v1/chat/completions", json={"messages": _rounds(7), "tools": TODO}, headers=headers())
    assert egress.calls[-1]["tool_choice"] is None  # below the limit: tools as usual

    r = await client.post("/v1/chat/completions", json={"messages": _rounds(8), "tools": TODO}, headers=headers())
    assert r.status_code == 200
    choice = r.json()["choices"][0]
    assert choice["message"]["content"] == "Here is what I found." and "tool_calls" not in choice["message"]
    assert choice["finish_reason"] == "stop"
    call = egress.calls[-1]
    assert call["tool_choice"] == "none" and call["tools"]  # tools declared for the history, none allowed
    assert "no more tools can run" in call["messages"][-1]["content"]


async def test_tool_limit_final_call_without_text_says_so(client, fakes):
    _, _, egress = fakes
    egress.script = [ToolCall("x", "todo", "{}"), Finished("tool_calls", 10, 5)]
    r = await client.post("/v1/chat/completions", json={"messages": _rounds(8), "tools": TODO}, headers=headers())
    assert r.json()["choices"][0]["message"]["content"].startswith("[Secure Hermes: this turn used its 8 tool calls")


async def test_receipts_carry_session_error_code_and_the_models_last_step(client, fakes, gateway):
    _, _, egress = fakes
    r = await client.post("/v1/chat/completions", json={"messages": _rounds(9), "tools": TODO}, headers=headers())
    assert r.status_code == 422
    await client.post("/v1/chat/completions", json={"messages": _rounds(2), "tools": TODO}, headers=headers())
    recs = gateway.session_receipts("s1")
    assert recs[0]["session_id"] == "s1" and recs[0]["error_code"] == "SH_TOOL_LIMIT"
    assert recs[1]["error_code"] is None
    assert recs[1]["sent_to_cloud"][0] == {"role": "assistant", "text": "todo({})"}


# ---------------------------------------------------------------- egress

@respx.mock
async def test_content_filter_is_not_reported_as_truncation():
    respx.post(RESPONSES).mock(return_value=httpx.Response(200, content=sse(
        {"type": "response.output_text.delta", "delta": "I'm sorry, but I cannot assist with that request."},
        {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "content_filter"},
                                                     "usage": {"input_tokens": 0, "output_tokens": 0}}})))
    events = [e async for e in make_egress().stream([{"role": "user", "content": "hi"}], None, 100)]
    assert events[-1] == Finished("content_filter", 0, 0)  # "length" made Hermes ask to continue twice


@respx.mock
async def test_tool_choice_is_sent_with_the_tools():
    route = respx.post(RESPONSES).mock(return_value=httpx.Response(200, content=sse(
        {"type": "response.completed", "response": {"usage": {}}})))
    eg = make_egress()
    _ = [e async for e in eg.stream([{"role": "user", "content": "hi"}], TODO, 100, tool_choice="none")]
    sent = json.loads(route.calls[0].request.content)
    assert sent["tool_choice"] == "none" and sent["tools"][0]["name"] == "todo"


# ---------------------------------------------------------------- portal

async def test_portal_explains_an_empty_answer(tmp_path):
    messages = [{"role": "user", "content": "Put the comparison in a table."}]
    sub = conversation_session(CFG.session, messages)

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.host == "hermes.test":  # Hermes's stream after an agent error: no text, no error
            return httpx.Response(200, text='data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\n'
                                            "data: [DONE]\n\n", headers={"content-type": "text/event-stream"})
        if request.url.path == "/admin/sessions/portal-1/requests":
            return httpx.Response(200, json={"requests": [
                {"session_id": "portal-1.otherconvers", "error_code": "SH_INPUT_TOO_LARGE"},
                {"session_id": sub, "error_code": None}, {"session_id": sub, "error_code": "SH_TOOL_LIMIT"}]})
        return httpx.Response(404)

    upstream_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    app = create_portal_app(replace(CFG, workspace=tmp_path / "w"), client=upstream_client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://portal") as c:
        r = await c.post("/api/chat", json={"messages": messages})
    await upstream_client.aclose()
    events = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    errors = [e["error"] for e in events if "error" in e]
    assert errors and "tool-call limit" in errors[0] and events[-1] == {"done": True}


# ---------------------------------------------------------------- JSON tool results (privacy)

async def test_values_after_a_json_newline_are_masked(client, fakes):
    """Hermes returns tool results as JSON: "…\\nAisha Al Suwaidi" glued the escape's "n" to the
    name, so no word boundary matched and the name (or an IBAN, by the \\b rules) left in clear."""
    _, _, egress = fakes
    out = json.dumps({"content": "Approvals\nAisha Al Suwaidi signed.\nOryx Gate Facilities\nAE28 0358 7241 1347 0534 546"})
    msgs = [{"role": "user", "content": MEMO},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": out}]
    r = await client.post("/v1/chat/completions", json={"messages": msgs}, headers=headers())
    assert r.headers["x-sh-lane"] == "cloud"
    sent = egress.calls[-1]["messages"][-1]["content"]
    assert "Aisha" not in sent and "Oryx" not in sent and "0358" not in sent, sent
    assert json.loads(sent)["content"].startswith("Approvals\n[PERSON_")  # still valid JSON, still readable


async def test_a_value_hidden_in_unicode_escapes_keeps_the_turn_local(client, fakes):
    _, _, egress = fakes
    out = json.dumps({"result": "وافق خالد الشامسي على الترسية"})  # ensure_ascii: \u escapes
    msgs = [{"role": "user", "content": "مذكرة: وافق خالد الشامسي على عقد أنظمة لؤلؤة الصحراء."},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_document", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": out}]
    r = await client.post("/v1/chat/completions", json={"messages": msgs}, headers=headers())
    assert r.headers["x-sh-lane"] == "local"  # the guard decoded the escapes and found the name


# ---------------------------------------------------------------- the model's restored text comes back as written

async def test_restored_csv_line_goes_back_exactly_as_the_model_wrote_it(client, fakes, gateway):
    """Stress test, 2026-11-09: the restored "AED 2,795,000" next to a "100" column was detected
    again as one amount "AED 2,795,000,100" = [AMOUNT_6], a token the model never wrote; it
    patched that line until the tool limit."""
    _, _, egress = fakes
    line = "[ORG_3],[AMOUNT_2],Not awarded,<calc: [AMOUNT_2] - [AMOUNT_1]>,<calc: [AMOUNT_2] / [AMOUNT_2] * 100>"
    content = f"Supplier,Bid,Outcome,Difference,Percent\n{line}"
    egress.script = [ToolCall("c1", "write_file", json.dumps({"path": "b.csv", "content": content})),
                     Finished("tool_calls", 10, 5)]
    r = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": MEMO}], "tools": WRITE},
                          headers=headers())
    args = json.loads(r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
    restored_line = args["content"].split("\n")[1]
    assert restored_line == "Desert Pearl Systems,AED 61,200,000,Not awarded,AED 2,795,000,100"

    egress.script = [TextDelta("Done."), Finished("stop", 10, 5)]
    file_view = json.dumps({"content": "     1|Supplier,Bid,Outcome,Difference,Percent\n     2|" + restored_line})
    msgs = _written_then_echoed(args, file_view)
    await client.post("/v1/chat/completions", json={"messages": msgs, "tools": WRITE}, headers=headers())
    sent = egress.calls[-1]["messages"]
    again = json.loads(next(m for m in sent if m["role"] == "assistant")["tool_calls"][0]["function"]["arguments"])
    assert again["content"] == content  # its own call, byte for byte
    tool_text = json.loads(next(m for m in sent if m["role"] == "tool")["content"])["content"]
    from secure_hermes.masking import RANK_TAG_RE
    # The file read back shows the model's own line (tool text also carries rank tags, by design).
    assert RANK_TAG_RE.sub("", tool_text).endswith(line), tool_text
    assert "[AMOUNT_3]" not in json.dumps(sent) and "61,200,000" not in json.dumps(sent)


def test_rank_tags_are_not_doubled_or_put_inside_formulas():
    from secure_hermes.masking import apply_rank_tags
    tags = {"[AMOUNT_1]": "lower amount", "[AMOUNT_2]": "higher amount"}
    assert apply_rank_tags("[AMOUNT_1] (lower amount) and [AMOUNT_2]", tags) == \
        "[AMOUNT_1] (lower amount) and [AMOUNT_2] (higher amount)"
    assert apply_rank_tags("<calc: [AMOUNT_2] - [AMOUNT_1]>", tags) == "<calc: [AMOUNT_2] - [AMOUNT_1]>"
