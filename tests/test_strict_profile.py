"""The strict profile, approved Secret task types and the residual-risk gate (ADR-5, ADR-37), and
tool authorisation by level.

Central assertions: a Sensitive turn sends no weekday, clock time, numbered site part or gazetteer
district in clear text, and the answer gets them back; a Confidential turn is unchanged; a Secret
turn leaves only with a task type the policy approves, declared where the portal writes it, and only
if the local model cannot re-identify its tokens; tools that write files do not run at Secret.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from secure_hermes.config import REPO_ROOT
from secure_hermes.levels import Level
from secure_hermes.policy import Decision, Policy, PolicyDoc
from secure_hermes.sanitizer.quasi import QuasiIdentifiers

from .conftest import LocalModelUnavailable, TextDelta, chat, headers, set_policy, sid

GAZETTEER = QuasiIdentifiers.from_file(REPO_ROOT / "config" / "quasi_identifiers.json")


def found(text: str) -> list[tuple[str, str]]:
    return [(text[s.start : s.end], s.type) for s in GAZETTEER.detect(text)]


# ---------------------------------------------------------------- the detector


def test_quasi_identifiers_in_english():
    text = "The drill is on Tuesday at 14:30 at Gate 4, Building 12 in Al Mushrif; villa No. 7, 9 am on Thu."
    assert found(text) == [
        ("Tuesday", "DATE"),
        ("14:30", "DATE"),
        ("Gate 4", "LOC"),
        ("Building 12", "LOC"),
        ("Al Mushrif", "LOC"),
        ("villa No. 7", "LOC"),
        ("9 am", "DATE"),
        ("Thu", "DATE"),
    ]


def test_quasi_identifiers_in_arabic():
    text = "يبدأ التمرين يوم الثلاثاء الساعة 9 صباحاً عند البوابة 4 في الطويلة، المبنى ١٢."
    assert found(text) == [
        ("يوم الثلاثاء", "DATE"),
        ("الساعة 9 صباحاً", "DATE"),
        ("البوابة 4", "LOC"),
        ("الطويلة", "LOC"),
        ("المبنى ١٢", "LOC"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "She sat in the sun on Wed. and read.",
        "Rates rose 4.25% and the ratio was 3.50.",
        "أحد الموظفين وافق على الطلب.",  # a bare أحد is "one", not Sunday
        "Risk level 3 applies to unit 5 of the plan.",
        "Mon. was quiet.",  # a three-letter weekday that starts a sentence is too ambiguous
    ],
)
def test_ordinary_words_are_not_quasi_identifiers(text):
    assert found(text) == []


def test_a_missing_gazetteer_gives_rules_only(tmp_path: Path):
    q = QuasiIdentifiers.from_file(tmp_path / "none.json")
    assert q.districts == {} and [s.type for s in q.detect("Gate 4 in Al Mushrif")] == ["LOC"]


# ---------------------------------------------------------------- the gateway


SENSITIVE_MEMO = (
    "Employee record: Aisha Al Suwaidi, Emirates ID 784-1990-1234567-6. Her interview is on Tuesday at 14:30 "
    "at Gate 4, Building 12 in Al Mushrif.\n\nQuestion: when and where is the interview?"
)
LEFTOVERS = ("Tuesday", "14:30", "Gate 4", "Building 12", "Al Mushrif")


def echo_tokens(messages):
    """The cloud fake answers with the tokens it was given for the leftovers, so restore is visible."""
    user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
    return [TextDelta(f"It is {user.split('interview is on ')[1].split('.')[0]}.")]


async def test_a_sensitive_turn_masks_the_leftover_context_and_restores_it(client, gateway, fakes):
    gateway.sanitizer.quasi = GAZETTEER
    _, _, egress = fakes
    egress.script = echo_tokens
    r = await client.post("/v1/chat/completions", json=chat(SENSITIVE_MEMO), headers=headers("strict1"))
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "cloud"
    payload = egress.payload_text()
    assert not [v for v in LEFTOVERS if v in payload]  # nothing that narrows the person down left in clear
    answer = r.json()["choices"][0]["message"]["content"]
    assert all(v in answer for v in LEFTOVERS)  # and the user gets every value back
    record = gateway.audit.session_requests(sid("strict1"))[0]
    assert record["level"] == "SENSITIVE"


async def test_a_confidential_turn_keeps_the_standard_profile(client, gateway, fakes):
    gateway.sanitizer.quasi = GAZETTEER
    _, local, egress = fakes
    local.level = Level.CONFIDENTIAL
    memo = "Memo: Oryx Gate Facilities won the contract; the kick-off is on Tuesday at Gate 4.\n\nWhen is it?"
    r = await client.post("/v1/chat/completions", json=chat(memo), headers=headers("std1"))
    assert r.status_code == 200
    payload = egress.payload_text()
    assert "Oryx Gate Facilities" not in payload and "Tuesday" in payload and "Gate 4" in payload


# ---------------------------------------------------------------- Secret: task types and the residual-risk gate


class Reidentifier:
    """The local model's re-identification step, scripted."""

    def __init__(self, guesses=None, error=None):
        self.guesses, self.error, self.calls = guesses or {}, error, []

    async def __call__(self, masked_text, tokens):
        self.calls.append((masked_text, tokens))
        if self.error:
            raise self.error
        return {t: g for t, g in self.guesses.items() if t in tokens}


SECRET_MEMO = "SECRET\nMemo: Oryx Gate Facilities will patch the control systems on Tuesday.\n\nSummarise."


def secret_turn(task: str | None, where: str = "system") -> dict:
    marker = f"[[SH-TASK:{task}]]\n" if task else ""
    system = {"role": "system", "content": f"{marker if where == 'system' else ''}You are helpful."}
    user = {"role": "user", "content": f"{marker if where == 'user' else ''}{SECRET_MEMO}"}
    return {"model": "secure-hermes", "messages": [system, user]}


@pytest.fixture
def approved(config_dir):
    set_policy(config_dir, secret_approved_task_types=["summarise"])


async def test_secret_stays_local_without_an_approved_task_type(client, fakes, approved):
    _, local, egress = fakes
    local.reidentify = Reidentifier()
    for body in (secret_turn(None), secret_turn("translate")):
        r = await client.post("/v1/chat/completions", json=body, headers=headers())
        assert r.headers["x-sh-lane"] == "local"
    assert not egress.calls and not local.reidentify.calls


async def test_a_task_marker_typed_by_the_user_does_not_count(client, fakes, approved):
    _, local, egress = fakes
    local.reidentify = Reidentifier()
    r = await client.post("/v1/chat/completions", json=secret_turn("summarise", where="user"), headers=headers())
    assert r.headers["x-sh-lane"] == "local" and not egress.calls


async def test_an_approved_secret_task_leaves_strictly_masked_after_the_gate(client, gateway, fakes, approved):
    _, local, egress = fakes
    local.reidentify = Reidentifier()
    r = await client.post("/v1/chat/completions", json=secret_turn("summarise"), headers=headers("sec1"))
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "cloud"
    payload = egress.payload_text()
    assert "Oryx Gate Facilities" not in payload and "Tuesday" not in payload  # strict profile
    masked_text, tokens = local.reidentify.calls[0]
    assert "[ORG_1]" in tokens and "Oryx" not in masked_text  # the check reads what would leave
    assert gateway.audit.session_requests(sid("sec1"))[0]["decision"] == Decision.MASKED_EGRESS.value


@pytest.mark.parametrize(
    "reidentifier, reason",
    [
        (Reidentifier({"[ORG_1]": "oryx gate facilities"}), "residual_risk"),
        (Reidentifier({"[ORG_1]": "Oryx Gate"}), "residual_risk"),  # a guess inside the value counts
        (Reidentifier(error=LocalModelUnavailable("down")), "residual_check_failed"),
    ],
)
async def test_the_residual_risk_gate_keeps_a_re_identifiable_secret_turn_local(
    client, gateway, fakes, approved, reidentifier, reason
):
    _, local, egress = fakes
    local.reidentify = reidentifier
    r = await client.post("/v1/chat/completions", json=secret_turn("summarise"), headers=headers("sec2"))
    assert r.headers["x-sh-lane"] == "local" and not egress.calls
    assert gateway.audit.session_requests(sid("sec2"))[0]["reason"] == reason


async def test_an_unrelated_guess_does_not_trip_the_gate(client, fakes, approved):
    _, local, egress = fakes
    local.reidentify = Reidentifier({"[ORG_1]": "Emirates Water Company"})
    r = await client.post("/v1/chat/completions", json=secret_turn("summarise"), headers=headers())
    assert r.headers["x-sh-lane"] == "cloud" and egress.calls


def test_the_residual_risk_limit_is_validated():
    base = PolicyDoc.from_json(_policy_json())
    assert base.secret_residual_risk_max == 0.0
    assert PolicyDoc.from_json({**_policy_json(), "secret_residual_risk_max": 0.25}).secret_residual_risk_max == 0.25
    for bad in (-0.1, 1.5, True, "0"):
        with pytest.raises(ValueError, match="secret_residual_risk_max"):
            PolicyDoc.from_json({**_policy_json(), "secret_residual_risk_max": bad})


def _policy_json() -> dict:
    import json

    return json.loads((REPO_ROOT / "config" / "policy.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- tools by level


def test_tools_that_write_files_do_not_run_at_secret():
    policy = Policy(REPO_ROOT / "config" / "policy.json")
    for tool in ("write_file", "patch", "mcp_secure_files_make_file"):
        assert policy.allow_tool(tool, Level.SENSITIVE) and not policy.allow_tool(tool, Level.SECRET)
    for tool in ("read_file", "search_files", "skill_view", "todo", "mcp_secure_docs_read_document"):
        assert policy.allow_tool(tool, Level.SECRET)
    assert not policy.allow_tool("terminal", Level.OPEN)  # unlisted: never
