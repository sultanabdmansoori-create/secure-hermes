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
from secure_hermes.masking import TOKEN_RE
from secure_hermes.portal.app import conversation_session, create_portal_app
from secure_hermes.sanitizer.pipeline import plausible_span
from secure_hermes.vault import SessionVault

from .conftest import chat, headers, sid
from .test_egress import RESPONSES, sse
from .test_egress import egress as make_egress
from .test_portal import CFG

MEMO = (
    "Memo: The Coastal Development Authority awarded the contract to Oryx Gate Facilities for AED 58,405,000, "
    "against Desert Pearl Systems at AED 61,200,000. Aisha Al Suwaidi approved it."
)
TODO = [{"type": "function", "function": {"name": "todo", "parameters": {"type": "object", "properties": {}}}}]
WRITE = [{"type": "function", "function": {"name": "write_file", "parameters": {"type": "object", "properties": {}}}}]


# ---------------------------------------------------------------- what counts as a span


@pytest.mark.parametrize(
    "text, span_type, ok",
    [
        ("User", "PERSON", False),
        ("Vendor", "ORG", False),
        ("Winner", "PERSON", False),
        ("Bidder", "ORG", False),
        ("Bid amount", "AMOUNT", False),
        ("Savings", "AMOUNT", False),
        ("Cheaper than competing bid", "ORG", False),
        ("Project Manager", "PERSON", False),
        ("Account", "IBAN", False),
        ("Phone", "CONTACT", False),
        ("Oryx Gate Facilities", "ORG", True),
        ("Ministry of Finance", "ORG", True),
        ("Aisha Al Suwaidi", "PERSON", True),
        ("Director of Procurement", "ORG", True),
        ("خالد الشامسي", "PERSON", True),
        ("هيئة تطوير السواحل", "ORG", True),
        ("AED 58,405,000", "AMOUNT", True),
        ("12.5 million dirhams", "AMOUNT", True),
        ("١٢٥٠٠ درهم", "AMOUNT", True),
        ("AE28 0358 7241 1347 0534 546", "IBAN", True),
        ("aisha@cda.gov.example", "CONTACT", True),
    ],
)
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
    return [
        {"role": "user", "content": MEMO},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": json.dumps(args)}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": tool_output},
    ]


async def test_model_own_words_are_not_masked_when_they_come_back(client, fakes, gateway):
    _, local, egress = fakes
    local.spans = [("Falconry Index", "ORG")]  # the local model proposes the model's header as a name
    egress.script = [
        ToolCall(
            "c1", "write_file", json.dumps({"path": "t.csv", "content": "Falconry Index,Bid\n[ORG_2],[AMOUNT_1]"})
        ),
        Finished("tool_calls", 10, 5),
    ]
    r = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": MEMO}], "tools": WRITE},
        headers=headers(),
    )
    args = json.loads(r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
    # restored for the tool, the amount quoted so its commas stay inside one CSV field
    assert args["content"] == 'Falconry Index,Bid\nOryx Gate Facilities,"AED 58,405,000"'

    egress.script = [TextDelta("Saved t.csv."), Finished("stop", 10, 5)]
    diff = '--- a/t.csv\n+Falconry Index,Bid\n+Oryx Gate Facilities,"AED 58,405,000"'
    r = await client.post(
        "/v1/chat/completions", json={"messages": _written_then_echoed(args, diff), "tools": WRITE}, headers=headers()
    )
    assert r.status_code == 200
    sent = json.dumps(egress.calls[-1]["messages"], ensure_ascii=False)
    assert sent.count("Falconry Index") == 2  # in the model's own call and in the tool result, as it wrote it
    assert "Oryx Gate Facilities" not in sent and "58,405,000" not in sent  # real values are still masked
    assert not [o for _, _, o in gateway.vaults.get(sid("s1")).items() if o == "Falconry Index"]


async def test_same_words_from_the_user_are_still_masked(client, fakes):
    _, local, egress = fakes
    local.spans = [("Falconry Index", "ORG")]
    await client.post("/v1/chat/completions", json=chat("The Falconry Index tender: " + MEMO), headers=headers())
    assert "Falconry Index" not in egress.payload_text()


async def test_generic_words_keep_the_agent_instructions_readable(client, fakes):
    ner, local, egress = fakes
    ner.NAMES = {**ner.NAMES, "User": "PERSON", "Vendor": "ORG"}  # what GLiNER proposed in the portal
    local.spans = [("Winner", "PERSON"), ("Bid amount", "AMOUNT")]
    system = (
        "User home directory: /home/x\nIf the user asks about setup, load the skill. Values written as [TYPE_n] "
        "are restored for the user."
    )
    body = {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": MEMO + "\nTable: Vendor | Bid amount | Winner"},
        ]
    }
    await client.post("/v1/chat/completions", json=body, headers=headers())
    sent = egress.payload_text()
    assert "If the user asks" in sent and "restored for the user" in sent and "User home directory" in sent
    assert "Vendor | Bid amount | Winner" in sent
    assert "Aisha Al Suwaidi" not in sent


# ---------------------------------------------------------------- tool limit


def _rounds(n: int) -> list[dict]:
    msgs = [{"role": "user", "content": "go"}]
    for i in range(n):
        msgs += [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": f"t{i}", "type": "function", "function": {"name": "todo", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": f"t{i}", "content": "ok"},
        ]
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
    _, _, _egress = fakes
    r = await client.post("/v1/chat/completions", json={"messages": _rounds(9), "tools": TODO}, headers=headers())
    assert r.status_code == 422
    await client.post("/v1/chat/completions", json={"messages": _rounds(2), "tools": TODO}, headers=headers())
    recs = gateway.session_receipts(sid("s1"))
    assert recs[0]["session_id"] == sid("s1") and recs[0]["error_code"] == "SH_TOOL_LIMIT"
    assert recs[1]["error_code"] is None
    assert recs[1]["sent_to_cloud"][0] == {"role": "assistant", "text": "todo({})"}


# ---------------------------------------------------------------- egress


@respx.mock
async def test_content_filter_is_not_reported_as_truncation():
    respx.post(RESPONSES).mock(
        return_value=httpx.Response(
            200,
            content=sse(
                {"type": "response.output_text.delta", "delta": "I'm sorry, but I cannot assist with that request."},
                {
                    "type": "response.incomplete",
                    "response": {
                        "incomplete_details": {"reason": "content_filter"},
                        "usage": {"input_tokens": 0, "output_tokens": 0},
                    },
                },
            ),
        )
    )
    events = [e async for e in make_egress().stream([{"role": "user", "content": "hi"}], None, 100)]
    assert events[-1] == Finished("content_filter", 0, 0)  # "length" made Hermes ask to continue twice


@respx.mock
async def test_prompt_cache_hits_are_counted():
    """§G: the input tokens Foundry served from its prompt cache come back with the usage."""
    usage = {"input_tokens": 2400, "output_tokens": 40, "input_tokens_details": {"cached_tokens": 2048}}
    respx.post(RESPONSES).mock(
        return_value=httpx.Response(
            200,
            content=sse(
                {"type": "response.output_text.delta", "delta": "Done."},
                {"type": "response.completed", "response": {"usage": usage}},
            ),
        )
    )
    events = [e async for e in make_egress().stream([{"role": "user", "content": "hi"}], None, 100)]
    assert events[-1] == Finished("stop", 2400, 40, 2048)


def test_egress_records_cached_tokens_and_migrates_an_old_database(tmp_path):
    import sqlite3

    from secure_hermes.audit import AuditStore

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute(
        "CREATE TABLE egress_record (request_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL,"
        " input_tokens INTEGER, output_tokens INTEGER, provider TEXT, model TEXT, cost_usd REAL,"
        " guard_result TEXT, attempts INTEGER, created_at REAL NOT NULL)"
    )
    old.execute("INSERT INTO egress_record VALUES ('r0','x',1,1,'p','m',0.0,'pass',1,0)")
    old.commit()
    old.close()
    audit = AuditStore(path)
    kw = {"provider": "azure-foundry", "model": "m", "output_tokens": 5, "cost_usd": 0.0, "guard_result": "pass"}
    audit.egress("r1", {"messages": []}, input_tokens=2400, cached_input_tokens=2048, attempts=1, **kw)
    rows = dict(audit._db.execute("SELECT request_id, cached_input_tokens FROM egress_record").fetchall())
    assert rows == {"r0": 0, "r1": 2048}


@respx.mock
async def test_tool_choice_is_sent_with_the_tools():
    route = respx.post(RESPONSES).mock(
        return_value=httpx.Response(200, content=sse({"type": "response.completed", "response": {"usage": {}}}))
    )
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
            return httpx.Response(
                200,
                text='data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n',
                headers={"content-type": "text/event-stream"},
            )
        if request.url.path == f"/admin/sessions/{sub}/requests":  # this chat's session only
            return httpx.Response(
                200,
                json={
                    "requests": [
                        {"session_id": "portal-1.otherconvers", "error_code": "SH_INPUT_TOO_LARGE"},
                        {"session_id": sub, "error_code": None},
                        {"session_id": sub, "error_code": "SH_TOOL_LIMIT"},
                    ]
                },
            )
        return httpx.Response(404)

    upstream_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    app = create_portal_app(replace(CFG, workspace=tmp_path / "w"), client=upstream_client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8080") as c:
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
    out = json.dumps(
        {"content": "Approvals\nAisha Al Suwaidi signed.\nOryx Gate Facilities\nAE28 0358 7241 1347 0534 546"}
    )
    msgs = [
        {"role": "user", "content": MEMO},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": out},
    ]
    r = await client.post("/v1/chat/completions", json={"messages": msgs}, headers=headers())
    assert r.headers["x-sh-lane"] == "cloud"
    sent = egress.calls[-1]["messages"][-1]["content"]
    assert "Aisha" not in sent and "Oryx" not in sent and "0358" not in sent, sent
    assert json.loads(sent)["content"].startswith("Approvals\n[PERSON_")  # still valid JSON, still readable


async def test_a_value_hidden_in_unicode_escapes_keeps_the_turn_local(client, fakes):
    _, _, _egress = fakes
    out = json.dumps({"result": "وافق خالد الشامسي على الترسية"})  # ensure_ascii: \u escapes
    msgs = [
        {"role": "user", "content": "مذكرة: وافق خالد الشامسي على عقد أنظمة لؤلؤة الصحراء."},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_document", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": out},
    ]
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
    egress.script = [
        ToolCall("c1", "write_file", json.dumps({"path": "b.csv", "content": content})),
        Finished("tool_calls", 10, 5),
    ]
    r = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": MEMO}], "tools": WRITE},
        headers=headers(),
    )
    args = json.loads(r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
    restored_line = args["content"].split("\n")[1]
    assert restored_line == 'Desert Pearl Systems,"AED 61,200,000",Not awarded,"AED 2,795,000",100'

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
    assert (
        apply_rank_tags("[AMOUNT_1] (lower amount) and [AMOUNT_2]", tags)
        == "[AMOUNT_1] (lower amount) and [AMOUNT_2] (higher amount)"
    )
    assert apply_rank_tags("<calc: [AMOUNT_2] - [AMOUNT_1]>", tags) == "<calc: [AMOUNT_2] - [AMOUNT_1]>"


# ---------------------------------------------------------------- output cut off at the token limit


async def test_cut_off_tool_call_becomes_a_notice_not_an_empty_turn(client, fakes):
    """E2E artifacts check, 2026-11-09: an HTML one-pager longer than the output cap arrived as
    write_file arguments cut off mid-JSON; Hermes replaced them with {} and the turn ended empty."""
    _, _, egress = fakes
    egress.script = [
        ToolCall("c1", "write_file", '{"path": "onepager.html", "content": "<!DOCTYPE html><html'),
        Finished("length", 10, 1024),
    ]
    r = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": MEMO}], "tools": WRITE},
        headers=headers(),
    )
    choice = r.json()["choices"][0]
    assert "tool_calls" not in choice["message"] and choice["finish_reason"] != "tool_calls"
    assert "cut off at the output limit" in choice["message"]["content"]


async def test_cut_off_tool_call_on_the_local_lane(client, fakes):
    from secure_hermes.levels import Level

    _, local, _ = fakes
    local.level = Level.SECRET
    local.answer_text = ""
    local.answer_tool_calls = [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "write_file", "arguments": '{"path": "note.md", "content": "Win'},
        }
    ]
    r = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": MEMO}], "tools": WRITE},
        headers=headers(),
    )
    assert r.headers["x-sh-lane"] == "local"
    choice = r.json()["choices"][0]
    assert "tool_calls" not in choice["message"] and "cut off" in choice["message"]["content"]
    assert choice["finish_reason"] == "stop"


async def test_complete_tool_calls_still_pass(client, fakes):
    _, _, egress = fakes
    egress.script = [
        ToolCall("c1", "write_file", '{"path": "a.md", "content": "[ORG_2] won."}'),
        Finished("tool_calls", 10, 5),
    ]
    r = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": MEMO}], "tools": WRITE},
        headers=headers(),
    )
    choice = r.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert (
        json.loads(choice["message"]["tool_calls"][0]["function"]["arguments"])["content"]
        == "Oryx Gate Facilities won."
    )


# ---------------------------------------------------------------- e2e artifacts check (2026-11-09)


@pytest.mark.parametrize(
    "text, masked",
    [
        ("Vendor\tBid (AED)\tOutcome\nOstrel Dredging\t76155000\tAwarded", ["76155000"]),
        ("vendor\tamount_aed\tawarded\nOstrel Dredging\t76155000\t1", ["76155000"]),
        ('{"vendor": "Ostrel", "amount_aed": 76155000, "year": 2027, "employees": 15000}', ["76155000"]),
        ("| Vendor | Bid |\n|---|---|\n| Ostrel | 76,155,000 |", ["76,155,000"]),
        ("vendor,bid_aed,outcome\nOstrel,76155000,Awarded", ["76155000"]),
        ("The bids (in AED) were 76155000 and 80469000.", ["76155000", "80469000"]),
        ("مبلغ العرض: 25562000", ["25562000"]),
        ("We hired 15000 staff in 2027 for project 123456.", []),
        ("approver\temirates_id\taccount_no\nFatima\t784-1992-8981982-5\t12345678", []),
    ],
)
def test_bare_amounts_are_masked_only_in_a_money_context(text, masked):
    from secure_hermes.sanitizer.rules import detect_money_cells

    assert [text[s.start : s.end] for s in detect_money_cells(text)] == masked


async def test_bids_in_an_attached_table_do_not_leave(client, fakes):
    """The bids in an attached CSV (rendered as a tab-separated table) left unmasked: no rule
    matched a number without a currency, and the local model did not propose it."""
    _, _, egress = fakes
    table = (
        "=== Attachment: bids.csv (CSV table) ===\nvendor\tbid_aed\toutcome\n"
        "Oryx Gate Facilities\t58405000\tAwarded\nDesert Pearl Systems\t61200000\tNot awarded\n=== End of bids.csv ==="
    )
    await client.post("/v1/chat/completions", json=chat(table + "\n\nWhich bid is lower?"), headers=headers())
    sent = egress.payload_text()
    assert "58405000" not in sent and "61200000" not in sent
    assert "(lower amount)" in sent and "(higher amount)" in sent  # still comparable


@pytest.mark.parametrize(
    "path", ["../outside/canary.txt", ".hidden.txt", "/etc/hosts", "~/.ssh/id_rsa", "a/../../b", "notes/.env"]
)
async def test_file_tools_cannot_leave_the_workspace(client, fakes, path):
    _, _, egress = fakes
    egress.script = [ToolCall("c1", "read_file", json.dumps({"path": path})), Finished("tool_calls", 10, 5)]
    r = await client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "read it"}],
            "tools": [{"type": "function", "function": {"name": "read_file"}}],
        },
        headers=headers(),
    )
    msg = r.json()["choices"][0]["message"]
    assert "tool_calls" not in msg and "was refused" in msg["content"]


async def test_file_tools_inside_the_workspace_still_run(client, fakes):
    _, _, egress = fakes
    egress.script = [
        ToolCall("c1", "read_file", json.dumps({"path": "inbox/award.csv"})),
        Finished("tool_calls", 10, 5),
    ]
    r = await client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "read it"}],
            "tools": [{"type": "function", "function": {"name": "read_file"}}],
        },
        headers=headers(),
    )
    assert r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "read_file"


def test_document_reader_resolves_relative_paths_in_the_workspace(tmp_path, monkeypatch):
    from secure_hermes.attachments.mcp_server import check_path

    desktop, workspace = tmp_path / "Desktop", tmp_path / "workspace"
    (workspace / "inbox").mkdir(parents=True)
    desktop.mkdir()
    (workspace / "inbox" / "award.docx").write_bytes(b"x")
    monkeypatch.setenv("TERMINAL_CWD", str(workspace))
    assert (
        check_path("inbox/award.docx", [desktop.resolve(), workspace.resolve()])
        == (workspace / "inbox" / "award.docx").resolve()
    )


async def test_session_can_ride_in_the_path_for_hermes_auxiliary_calls(client, fakes, gateway):
    """Hermes's auxiliary client (vision, compression) drops ?sh_session=; the path keeps it."""
    r = await client.post(
        "/s/portal-9/v1/chat/completions", json=chat(MEMO), headers={"Authorization": headers()["Authorization"]}
    )
    assert r.status_code == 200
    assert gateway.session_receipts(sid("portal-9"))[0]["session_id"].startswith(sid("portal-9") + ".")
    r = await client.get("/s/portal-9/v1/models", headers={"Authorization": headers()["Authorization"]})
    assert r.json()["data"][0]["id"] == "secure-hermes"


def test_document_reader_never_reads_secure_hermes_own_files():
    from secure_hermes.attachments.mcp_server import check_path
    from secure_hermes.attachments.types import AttachmentError
    from secure_hermes.config import REPO_ROOT

    roots = [REPO_ROOT.parent.resolve()]  # e.g. ~/Desktop, which holds the repository
    for own in ("var/hermes-api-home/state.db", "var/dev.db", "config/policy.json", "secure_hermes/vault.py"):
        with pytest.raises(AttachmentError):
            check_path(str(REPO_ROOT / own), roots)
    assert check_path(str(REPO_ROOT / "var" / "workspace" / "x.md"), roots).name == "x.md"


def test_guard_id_digits_match_within_one_number_not_across_the_text(settings):
    """Joined across the whole text, a short ID's digits turned up by accident ("2" + "841138")
    and two false hits tripped the kill switch (e2e artifacts check, 2026-11-09)."""
    from secure_hermes.guard import EgressGuard
    from secure_hermes.policy import Policy
    from secure_hermes.sanitizer.dictionary import Allowlist, Dictionary
    from secure_hermes.vault import SessionVault

    policy = Policy(settings.policy_path)
    guard = EgressGuard(
        policy, Dictionary(settings.dictionary_dir), Allowlist(settings.allowlist_path), lambda *a, **k: []
    )
    v = SessionVault.new("g")
    v.token_for("ID", "e2e 841138")
    v.token_for("ID", "784-1990-1234567-6")
    assert guard.vault_match(["line 2 of the file holds 841138 rows"], v) == []
    hits = guard.vault_match(["Emirates ID 784 1990 1234567 6 on file", "ref 7841990-1234567/6"], v)
    assert [h.segment for h in hits] == [0, 1] and all(h.stage == "vault" for h in hits)


@pytest.mark.parametrize(
    "text, names",
    [
        ("مقابل عرض كورفكس للهندسة بمبلغ", ["كورفكس للهندسة"]),
        ("مقابل عرض كوركس للهندسة بمبلغ", ["كوركس للهندسة"]),  # a scan's misread copy
        ("فازت تالين للأعمال البحرية بالعقد", ["تالين للأعمال البحرية"]),
        ("عرض بوابة المها للمرافق", ["بوابة المها للمرافق"]),
        ("وافق مدير المشتريات على الترسية", []),
    ],
)
def test_arabic_brand_and_sector_names_are_organisations(text, names):
    """ "<brand> لل<sector>" names have no head noun; the losing bidder left in clear (e2e, 2026-11-09)."""
    from secure_hermes.sanitizer.rules import detect_arabic_org_sector

    assert [text[s.start : s.end] for s in detect_arabic_org_sector(text)] == names


async def test_arabic_sector_name_does_not_leave(client, fakes):
    _, _, egress = fakes
    memo = (
        "تمت ترسية العقد على شركة قسورة للمرافق بمبلغ 25,562,000 درهم، مقابل عرض كورفكس للهندسة بمبلغ 29,019,000 درهم."
    )
    await client.post("/v1/chat/completions", json=chat(memo + "\n\nمن فاز؟"), headers=headers())
    sent = egress.payload_text()
    assert "كورفكس" not in sent and "قسورة" not in sent


# ---------------------------------------------------------------- low-confidence levels (ADR-25)


def _lp(token, alts):
    import math

    return {
        "token": token,
        "logprob": math.log(alts[0][1]),
        "top_logprobs": [{"token": t, "logprob": math.log(p)} for t, p in alts],
    }


def _content(value):
    return '{"level":"' + value + '","spans":[]}'


@pytest.mark.parametrize(
    "value, toks, expected",
    [
        (
            "SENSITIVE",
            [("S", [("S", 0.71), ("CONF", 0.29)]), ("ENSITIVE", [("ENSITIVE", 1.0)])],
            {"SENSITIVE": 0.71, "CONFIDENTIAL": 0.29},
        ),
        (
            "SENSITIVE",
            [("S", [("S", 1.0)]), ("ENSITIVE", [("ENSITIVE", 0.6), ("ECRET", 0.4)])],
            {"SENSITIVE": 0.6, "SECRET": 0.4},
        ),
        (
            "CONFIDENTIAL",
            [("CONF", [("CONF", 0.8), ("S", 0.2)]), ("IDENT", [("IDENT", 1.0)])],
            {"CONFIDENTIAL": 0.8, "SENSITIVE": 0.2},
        ),  # an unseen "S…": the nearest level above, one step
        ("OPEN", [("OPEN", [("OPEN", 0.9), ("CONF", 0.1)])], {"OPEN": 0.9, "CONFIDENTIAL": 0.1}),
    ],
)
def test_level_distribution_from_logprobs(value, toks, expected):
    from secure_hermes.levels import Level
    from secure_hermes.local_model import _level_distribution

    prefix = [_lp(t, [(t, 1.0)]) for t in ['{"', "level", '":"']]
    dist = _level_distribution(_content(value), prefix + [_lp(t, alts) for t, alts in toks], Level[value])
    assert {lv.name: round(p, 3) for lv, p in dist.items()} == expected


def test_level_distribution_without_logprobs_is_none():
    from secure_hermes.levels import Level
    from secure_hermes.local_model import _level_distribution

    assert _level_distribution(_content("SENSITIVE"), [], Level.SENSITIVE) is None


@pytest.mark.parametrize(
    "level, dist, expected, held",
    [
        ("SENSITIVE", {"SENSITIVE": 0.71, "CONFIDENTIAL": 0.29}, "SENSITIVE", True),  # doubt is lower: stands
        ("SENSITIVE", {"SENSITIVE": 0.6, "SECRET": 0.4}, "SECRET", False),  # doubt is higher: rises
        ("CONFIDENTIAL", {"CONFIDENTIAL": 0.7, "OPEN": 0.15, "SECRET": 0.15}, "SECRET", False),  # tie goes up
        ("CONFIDENTIAL", {"CONFIDENTIAL": 0.7, "SENSITIVE": 0.3}, "SENSITIVE", False),
        ("CONFIDENTIAL", {"CONFIDENTIAL": 0.6}, "SENSITIVE", False),  # unexplained doubt: one up
        ("SENSITIVE", None, "SECRET", False),  # no log-probs: one up
    ],
)
def test_low_confidence_fails_toward_the_higher_level_the_model_weighed(level, dist, expected, held):
    from secure_hermes.levels import Level
    from secure_hermes.sanitizer.pipeline import escalate

    out, note = escalate(Level[level], {Level[k]: v for k, v in dist.items()} if dist else None)
    assert out == Level[expected] and ("held" in note) is held


async def test_sensitive_document_with_doubt_about_confidential_stays_on_the_cloud(client, fakes, gateway):
    from secure_hermes.levels import Level

    _, local, egress = fakes
    local.level, local.confidence = Level.SENSITIVE, 0.71
    local.distribution = {Level.SENSITIVE: 0.71, Level.CONFIDENTIAL: 0.29}
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    assert r.headers["x-sh-level"] == "SENSITIVE" and r.headers["x-sh-lane"] == "cloud" and egress.calls
    assert gateway.session_receipts(sid("s1"))[0]["level_source"].endswith("held (doubt was a lower level)")
    assert "Aisha Al Suwaidi" not in egress.payload_text()


async def test_doubt_about_secret_still_stays_local(client, fakes):
    from secure_hermes.levels import Level

    _, local, egress = fakes
    local.level, local.confidence = Level.SENSITIVE, 0.6
    local.distribution = {Level.SENSITIVE: 0.6, Level.SECRET: 0.4}
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    assert r.headers["x-sh-level"] == "SECRET" and r.headers["x-sh-lane"] == "local" and egress.calls == []


# ---------------------------------------------------------------- per-user folders (ADR-32)

ALICE = "u1a2b3c4d5e6f7a8"


async def _scoped_tool_call(client, fakes, name: str, args: dict, *, user: str | None = ALICE):
    _, _, egress = fakes
    egress.script = [ToolCall("c1", name, json.dumps(args)), Finished("tool_calls", 10, 5)]
    system = f"[[SH-CONV:{user}-chat-1]]\n[[SH-USER:{user}]]\nYou are Hermes." if user else "You are Hermes."
    r = await client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": "do it"}],
            "tools": [{"type": "function", "function": {"name": name}}],
        },
        headers=headers(),
    )
    return r.json()["choices"][0]["message"], egress.payload_text()


@pytest.mark.parametrize(
    "name, args",
    [
        ("read_file", {"path": "users/u9f8e7d6c5b4a3f2/brief.md"}),  # another user's file
        ("write_file", {"path": "brief.md", "content": "x"}),  # the shared workspace root
        ("search_files", {"pattern": "AED"}),  # no path: the whole shared workspace
        ("search_files", {"pattern": "AED", "path": "."}),
        ("read_file", {"path": "users/u1a2b3c4d5e6f7a8/../u9f8e7d6c5b4a3f2/brief.md"}),
        ("read_file", {"path": "users"}),
        ("patch", {"path": "users/u1a2b3c4d5e6f7a8x/brief.md"}),  # a folder that only starts like hers
    ],
)
async def test_a_signed_in_users_file_tools_stay_in_her_folder(client, fakes, name, args):
    msg, _ = await _scoped_tool_call(client, fakes, name, args)
    assert "tool_calls" not in msg and "was refused" in msg["content"] and f"users/{ALICE}/" in msg["content"]


@pytest.mark.parametrize(
    "name, args",
    [
        ("write_file", {"path": f"users/{ALICE}/brief.md", "content": "x"}),
        ("search_files", {"pattern": "AED", "path": f"users/{ALICE}"}),
        ("read_file", {"path": f"users/{ALICE}/drafts/v2.md"}),
    ],
)
async def test_a_signed_in_users_file_tools_run_in_her_folder(client, fakes, name, args):
    msg, sent = await _scoped_tool_call(client, fakes, name, args)
    assert msg["tool_calls"][0]["function"]["name"] == name
    assert "SH-USER" not in sent and "SH-CONV" not in sent  # the markers never leave


@pytest.mark.parametrize(
    "name, args",
    [
        ("mcp_secure_docs_read_document", {"path": "memo.pdf"}),  # the shared workspace root
        ("mcp_secure_docs_read_document", {"path": "/Users/someone/Desktop/memo.pdf"}),
        ("mcp_secure_docs_read_document", {"path": "users/u9f8e7d6c5b4a3f2/memo.pdf"}),
        ("mcp_secure_docs_read_document", {"path": f"users/{ALICE}/../../uploads/memo.pdf"}),
        ("mcp_secure_docs_list_documents", {"directory": "users"}),
        ("mcp_secure_docs_list_documents", {"directory": "."}),
        ("mcp_secure_docs_list_documents", {}),
    ],
)
async def test_a_signed_in_users_document_reader_stays_in_her_folder(client, fakes, name, args):
    msg, _ = await _scoped_tool_call(client, fakes, name, args)
    assert "tool_calls" not in msg and "was refused" in msg["content"] and f"users/{ALICE}/" in msg["content"]


@pytest.mark.parametrize(
    "name, args",
    [
        ("mcp_secure_docs_read_document", {"path": f"users/{ALICE}/contacts.md"}),
        ("mcp_secure_docs_list_documents", {"directory": f"users/{ALICE}"}),
    ],
)
async def test_a_signed_in_user_reads_her_own_documents(client, fakes, name, args):
    """Scenario test, 2026-12-07: the agent read back a file it had written with read_document;
    refused outright for signed-in users, the turn ended on the refusal."""
    msg, _ = await _scoped_tool_call(client, fakes, name, args)
    assert msg["tool_calls"][0]["function"]["name"] == name


MAKE = "mcp_secure_files_make_file"
OTHER = "u9f8e7d6c5b4a3f2"


@pytest.mark.parametrize(
    "args",
    [
        {"path": "report.pdf", "spec": {"markdown": "x"}},  # the shared workspace root
        {"path": "/Users/someone/Desktop/report.pdf"},
        {"path": f"users/{OTHER}/report.pdf"},  # another user's folder
        {"path": f"users/{ALICE}/../{OTHER}/report.pdf"},
        {"path": f"users/{ALICE}/.config/report.pdf"},
        {"path": f"users/{ALICE}/report.pdf", "source": f"users/{OTHER}/notes.md"},  # her file from his notes
        {"path": f"users/{ALICE}/report.pdf", "source": "/etc/hosts.md"},
        {"spec": {"markdown": "x"}},  # no path: the shared workspace
    ],
)
async def test_make_file_writes_and_reads_only_in_her_folder(client, fakes, args):
    msg, _ = await _scoped_tool_call(client, fakes, MAKE, args)
    assert "tool_calls" not in msg and "was refused" in msg["content"] and f"users/{ALICE}/" in msg["content"]


@pytest.mark.parametrize(
    "path, refused",
    [("/tmp/report.pdf", True), ("../report.pdf", True), ("~/report.pdf", True), ("reports/q3.pdf", False)],
)
async def test_make_file_without_a_signed_in_user_stays_in_the_workspace(client, fakes, path, refused):
    msg, _ = await _scoped_tool_call(client, fakes, MAKE, {"path": path, "spec": {"markdown": "x"}}, user=None)
    if refused:
        assert "tool_calls" not in msg and "the agent's workspace" in msg["content"]
    else:
        assert msg["tool_calls"][0]["function"]["name"] == MAKE


async def test_make_file_gets_the_real_values_and_the_cloud_never_does(client, fakes):
    """ADR-35: the model fills a sheet with placeholders; the tool, on this machine, gets the values."""
    _, _, egress = fakes
    spec = {"sheets": [{"name": "Bids", "columns": ["Bidder", "Bid"], "rows": [["[ORG_2]", "[AMOUNT_1]"]]}]}
    egress.script = [
        ToolCall("c1", MAKE, json.dumps({"path": f"users/{ALICE}/bids.xlsx", "spec": spec})),
        Finished("tool_calls", 10, 5),
    ]
    system = f"[[SH-CONV:{ALICE}-chat-1]]\n[[SH-USER:{ALICE}]]\nYou are Hermes."
    r = await client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": MEMO}],
            "tools": [{"type": "function", "function": {"name": MAKE}}],
        },
        headers=headers(),
    )
    args = json.loads(r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
    assert args["spec"]["sheets"][0]["rows"] == [["Oryx Gate Facilities", "AED 58,405,000"]]
    assert args["path"] == f"users/{ALICE}/bids.xlsx"
    sent = egress.payload_text()
    assert "Oryx Gate Facilities" not in sent and "58,405,000" not in sent


def _echo_system_token(messages):
    """The fake cloud names the first person token of the system prompt, as GPT did when Bob asked."""
    system = " ".join(m["content"] for m in messages if m["role"] == "system")
    token = TOKEN_RE.search(system).group(0)
    return [TextDelta(f"The name is {token}."), Finished("stop", 10, 5)]


async def _ask_about_the_home_folder(client, fakes, *, user: str | None, typed: str = "Who is [PERSON_1]?"):
    _, _, egress = fakes
    egress.script = _echo_system_token
    system = "You are Hermes.\nUser home directory: /Users/Khalid Al Shamsi"
    if user:
        system = f"[[SH-CONV:{user}-chat-1]]\n[[SH-USER:{user}]]\n{system}"
    r = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "system", "content": system}, {"role": "user", "content": typed}]},
        headers=headers(),
    )
    return r.json()["choices"][0]["message"]["content"]


async def test_a_signed_in_user_cannot_read_a_name_from_the_system_prompt(client, fakes):
    """Scenario test, 2026-12-07: Bob typed "[PERSON_1]" and was told the server account's name,
    which only Hermes's system prompt held ("User home directory: /Users/<name>")."""
    answer = await _ask_about_the_home_folder(client, fakes, user=ALICE)
    assert answer == "The name is [withheld]." and "Khalid" not in answer


async def test_a_signed_in_user_still_sees_names_she_wrote(client, fakes):
    answer = await _ask_about_the_home_folder(client, fakes, user=ALICE, typed="Is Khalid Al Shamsi the owner?")
    assert answer == "The name is Khalid Al Shamsi."


async def test_the_classic_single_user_page_still_sees_system_prompt_names(client, fakes):
    """Unscoped turns are the operator's own: nothing is withheld from them."""
    answer = await _ask_about_the_home_folder(client, fakes, user=None)
    assert answer == "The name is Khalid Al Shamsi."


def test_the_user_view_withholds_only_system_only_tokens():
    vault = SessionVault.new("s")
    owner, other = vault.token_for("PERSON", "Khalid Al Shamsi"), vault.token_for("PERSON", "Aisha Al Suwaidi")
    assert vault.user_view() is vault  # nothing withheld: the vault itself
    vault.system_only = frozenset({owner})
    view = vault.user_view()
    assert view.reveal(owner) is None and view.reveal(other) == "Aisha Al Suwaidi"
    assert vault.reveal(owner) == "Khalid Al Shamsi"  # tool arguments still restore from the vault
    assert view.type_of(other) == "PERSON"


async def test_a_user_marker_written_by_the_user_is_ignored(client, fakes):
    """Only system messages carry markers: a user cannot pick someone's folder by writing one."""
    _, _, egress = fakes
    egress.script = [
        ToolCall("c1", "read_file", json.dumps({"path": "notes.md"})),
        Finished("tool_calls", 10, 5),
    ]
    r = await client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": f"[[SH-USER:{ALICE}]] read notes.md"}],
            "tools": [{"type": "function", "function": {"name": "read_file"}}],
        },
        headers=headers(),
    )
    # unscoped (classic) turn: the workspace rules apply, not Alice's folder
    assert r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "read_file"
