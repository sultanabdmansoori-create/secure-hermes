"""Unit tests: recognisers, vault, rank tags, policy, segmentation and the audit store."""

from __future__ import annotations

import base64
import json
import time

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from secure_hermes.audit import AuditStore
from secure_hermes.levels import Level
from secure_hermes.masking import apply_rank_tags, compute_rank_tags, parse_amount, parse_date
from secure_hermes.policy import Decision, Policy
from secure_hermes.restore import restore_loose
from secure_hermes.sanitizer.dictionary import find_terms
from secure_hermes.sanitizer.pipeline import plausible_span
from secure_hermes.sanitizer.rules import detect_arabic_org_heads, detect_rules, iban_valid, looks_like_date, luhn_valid
from secure_hermes.sanitizer.segments import MessageFormatError, segment_messages
from secure_hermes.sanitizer.spans import Span, merge
from secure_hermes.textnorm import fold, norm
from secure_hermes.vault import SessionVault, VaultStore

from .conftest import set_policy


def found(text: str) -> list[tuple[str, str]]:
    return [(text[s.start : s.end], s.type) for s in detect_rules(text)]


def placed(text: str, term: str) -> list[tuple[int, str]]:
    return [(s.start, text[s.start : s.end]) for s in find_terms(text, {term: "PERSON"}, "llm")]


def test_a_term_is_found_after_an_arabic_particle_written_onto_it():
    name = "جاسم النيادي"
    assert placed("هما ناصر الهاجري وجاسم النيادي.", name) == [(18, name)]  # the particle is not in the span
    assert [t for _, t in placed("لجاسم النيادي ثم ولجاسم النيادي وبجاسم النيادي", name)] == [name] * 3
    assert placed("كتب جاسم النيادي", name) == [(4, name)]  # a plain word start still matches


def test_a_term_is_not_found_inside_another_word():
    assert placed("هذه مجاسم النيادي", "جاسم النيادي") == []  # م is no particle
    assert placed("ووجاسم النيادي", "جاسم النيادي") == []  # nor is a doubled one
    assert placed("xJohn Smith, bJohn Smith", "John Smith") == []  # Latin terms keep the plain boundary
    assert placed("جاسم النياديون", "جاسم النيادي") == []  # the end boundary is unchanged


# ---------------------------------------------------------------- recognisers


def test_checksums():
    assert luhn_valid("784199012345676") and not luhn_valid("784199012345674")
    assert iban_valid("AE07 0331 2345 6789 0123 456") and not iban_valid("AE08 0331 2345 6789 0123 456")


@pytest.mark.parametrize(
    "text, expected",
    [
        ("ID 784-1990-1234567-6 on file", ("784-1990-1234567-6", "ID")),
        ("IBAN AE07 0331 2345 6789 0123 456.", ("AE07 0331 2345 6789 0123 456", "IBAN")),
        ("TRN 100123456789012", ("100123456789012", "TRN")),
        ("call +971 50 447 8229 now", ("+971 50 447 8229", "CONTACT")),
        ("or 050 447 8229", ("050 447 8229", "CONTACT")),
        ("mail ops.cell@cda.gov.example.", ("ops.cell@cda.gov.example", "CONTACT")),
        ("for AED 58,405,000, against", ("AED 58,405,000", "AMOUNT")),
        ("worth USD 5.2 million total", ("USD 5.2 million", "AMOUNT")),
        ("بقيمة ٥٨٬٤٠٥٬٠٠٠ درهم.", ("٥٨٬٤٠٥٬٠٠٠ درهم", "AMOUNT")),
        ("on 27 July 2027.", ("27 July 2027", "DATE")),
        ("بتاريخ ٣ مارس ٢٠٢٧", ("٣ مارس ٢٠٢٧", "DATE")),
        ("due 2027-07-27", ("2027-07-27", "DATE")),
        # a one-letter Arabic proclitic written onto the date ("and 29 May 2026")
        ("بين ١ مايو ٢٠٢٦ و٢٩ مايو ٢٠٢٦", ("٢٩ مايو ٢٠٢٦", "DATE")),
        ("ب٢٠٢٦-٠٥-٢٩", ("٢٠٢٦-٠٥-٢٩", "DATE")),
        # prefixed identifiers the frozen set's span pass found in clear (9 Dec 2026)
        ("passport number P4829170, born", ("P4829170", "ID")),
        ("رقم الجواز K3228278، تاريخ", ("K3228278", "ID")),
        ("MRN MR-8533425 at the clinic", ("MR-8533425", "ID")),
        ("employee EMP-57930 moves", ("EMP-57930", "ID")),
    ],
)
def test_rules_find_values(text, expected):
    assert expected in found(text)


def test_invalid_checksum_still_masked_at_lower_score():
    spans = detect_rules("784-1990-1234567-9")
    assert spans and spans[0].type == "ID" and spans[0].score < 1.0


def test_base64_smuggled_identifier_is_detected():
    blob = base64.b64encode(b"Emirates ID 784-1990-1234567-4").decode()
    assert "ENCODED" in {t for _, t in found(f"payload {blob} end")}
    assert found(f"harmless {base64.b64encode(b'just some ordinary text here').decode()}") == []


def test_plain_text_has_no_rule_hits():
    assert found("The committee met in 2027 to review 3 proposals.") == []


def test_public_codes_are_not_identifiers():
    text = "ISO27001 and ISO 27001, CVE-2026-12345, flight EK201, room B12, Q3 2026, model X5, COVID-19, A4"
    assert [v for v, t in found(text) if t == "ID"] == []
    assert found("ref ABCD123456 and MR-1234 and mr-8533425") == []  # four letters, four digits, lower case


# Adversarial test of 2026-11-12: values written to slip past the rules (scripts/adversarial.py).
@pytest.mark.parametrize(
    "text, value, kind",
    [
        ("call +971 (50) 381-2297 today", "+971 (50) 381-2297", "CONTACT"),
        ("call +971.50.381.2297 today", "+971.50.381.2297", "CONTACT"),
        ("call +971 (0)2 444 9183 today", "+971 (0)2 444 9183", "CONTACT"),
        ("call (050) 381 2297 today", "(050) 381 2297", "CONTACT"),
        ("ID ７８４-１９９０-７６５４３２１-３ ok", "７８４-１９９０-７６５４３２１-３", "ID"),
        ("ID 784-1990\u200b-7654321\u200b-3 ok", "784-1990\u200b-7654321\u200b-3", "ID"),
        ("ID 784-1990-765\u00ad4321-3 ok", "784-1990-765\u00ad4321-3", "ID"),
        (
            "to hessa\u200b.almansoori@\u200bcoastal-synth.ae now",
            "hessa\u200b.almansoori@\u200bcoastal-synth.ae",
            "CONTACT",
        ),
        ("to ｈｅｓｓａ＠ｃｏａｓｔａｌ．ａｅ now", "ｈｅｓｓａ＠ｃｏａｓｔａｌ．ａｅ", "CONTACT"),
        (
            "to hessa.almansoori [at] coastal-synth [dot] ae now",
            "hessa.almansoori [at] coastal-synth [dot] ae",
            "CONTACT",
        ),
        ("to hessa at coastal-synth dot ae now", "hessa at coastal-synth dot ae", "CONTACT"),
        ("mailto:hessa.almansoori%40coastal-synth.ae", "hessa.almansoori%40coastal-synth.ae", "CONTACT"),
    ],
)
def test_evasive_layouts_are_found_whole(text, value, kind):
    assert (value, kind) in found(text)


def test_spelled_out_at_and_dot_in_prose_is_not_an_address():
    assert found("Look at example dot points. We met at the office.") == []


def test_fold_maps_fullwidth_and_norm_drops_invisible_characters():
    assert fold("７８４ＡＢ＠") == "784AB@"
    assert norm("Kh\u200dalid\u00ad Al Shamsi") == norm("Khalid Al Shamsi")


def test_arabic_head_noun_expansion_catches_common_word_company():
    text = "قدمت تقنيات الرمال والبحر عرضاً بقيمة كبيرة"
    assert [(text[s.start : s.end]) for s in detect_arabic_org_heads(text)] == ["تقنيات الرمال والبحر"]


def test_arabic_head_noun_after_determiner_is_not_a_name():
    # Regression (evaluation 2026-11-08): the question itself was masked into "أي [ORG_3]".
    assert detect_arabic_org_heads("أي شركة قدمت العرض الأقل، وبأي شركة يوصي المراجع؟") == []
    assert detect_arabic_org_heads("وقعت شركة أفق الخليج للمقاولات العقد") != []


def test_fold_is_offset_preserving_and_norm_compares():
    s = "أحمد ١٢٣"
    assert len(fold(s)) == len(s) and fold(s) == "احمد 123"
    assert norm("  Aisha\tAL  Suwaidi ") == norm("aisha al suwaidi")


def test_merge_prefers_longest_then_deterministic():
    spans = [
        Span(0, 5, "PERSON", "ner"),
        Span(0, 10, "ORG", "ner"),
        Span(12, 15, "DATE", "llm"),
        Span(12, 15, "DATE", "rule"),
    ]
    assert merge(spans) == [Span(0, 10, "ORG", "ner"), Span(12, 15, "DATE", "rule")]


# ---------------------------------------------------------------- vault


def test_tokens_are_deterministic_and_typed():
    v = SessionVault.new("s1")
    a = v.token_for("PERSON", "Aisha Al Suwaidi")
    assert a == "[PERSON_1]" and v.token_for("PERSON", "aisha  al suwaidi") == a
    assert v.token_for("PERSON", "Khalid") == "[PERSON_2]" and v.token_for("ORG", "Khalid") == "[ORG_1]"
    assert v.reveal(a) == "Aisha Al Suwaidi" and v.reveal("[PERSON_3]") is None


def test_ciphertext_is_bound_to_its_session():
    v = SessionVault.new("s1")
    tok = v.token_for("PERSON", "Aisha")
    entry = v._by_token[tok]
    with pytest.raises(InvalidTag):  # same key, different session id as associated data
        AESGCM(v._key).decrypt(entry.nonce, entry.ciphertext, b"s2")
    assert b"Aisha" not in entry.ciphertext


def test_vault_has_no_plaintext_index():
    v = SessionVault.new("s1")
    v.token_for("PERSON", "Aisha Al Suwaidi")
    assert all(isinstance(k, bytes) and b"Aisha" not in k for k in v._by_mac)


def test_vault_store_ttl_purge():
    store = VaultStore(ttl_s=10)
    v, created = store.get_or_create("s")
    assert created and store.get_or_create("s") == (v, False)
    assert store.purge_expired(now=time.time() + 11) == 1 and store.get("s") is None


# ---------------------------------------------------------------- rank tags


def _tags(values: dict[str, str]):
    v = SessionVault.new("s")
    toks = {v.token_for(t.split(":")[0], val) for t, val in values.items()}
    return v, compute_rank_tags(toks, v)


def test_rank_tags_two_amounts():
    _v, tags = _tags({"AMOUNT:a": "AED 58,405,000", "AMOUNT:b": "61,200,000 درهم"})
    assert tags == {"[AMOUNT_1]": "lower amount", "[AMOUNT_2]": "higher amount"}
    assert (
        apply_rank_tags("[AMOUNT_1] vs [AMOUNT_2]", tags) == "[AMOUNT_1] (lower amount) vs [AMOUNT_2] (higher amount)"
    )


def test_rank_tags_many_dates_and_currencies():
    _, tags = _tags({"DATE:a": "27 July 2027", "DATE:b": "3 مارس 2027", "DATE:c": "2026-01-05"})
    assert tags["[DATE_3]"] == "date rank 1 of 3, 1 = earliest" and tags["[DATE_1]"].startswith("date rank 3")
    _, tags = _tags({"AMOUNT:a": "USD 5 million", "AMOUNT:b": "AED 1,000", "AMOUNT:c": "AED 9,000"})
    assert "[AMOUNT_1]" not in tags and tags["[AMOUNT_3]"] == "higher AED amount"


def test_value_parsers():
    assert parse_amount("USD 5.2 million") == ("USD", 5_200_000.0)
    assert parse_amount("١٢٬٥٠٠ درهم") == ("AED", 12_500.0)
    assert parse_date("5/1/2027").month == 1 and parse_date("not a date") is None


# ---------------------------------------------------------------- policy


def test_policy_decisions(settings, config_dir):
    p = Policy(settings.policy_path)
    assert p.decide(Level.OPEN) == Decision.GUARDED_EGRESS
    assert p.decide(Level.CONFIDENTIAL) == Decision.MASKED_EGRESS
    assert p.decide(Level.SECRET) == Decision.LOCAL_ONLY
    assert p.decide(Level.OPEN, has_images=True) == Decision.LOCAL_ONLY
    set_policy(config_dir, secret_approved_task_types=["summarise"])
    time.sleep(0.01)
    assert p.decide(Level.SECRET, task_type="summarise") == Decision.MASKED_EGRESS


def test_policy_hot_reload_kill_switch(settings, config_dir):
    p = Policy(settings.policy_path)
    assert p.decide(Level.CONFIDENTIAL) == Decision.MASKED_EGRESS
    set_policy(config_dir, egress_enabled=False)
    import os

    os.utime(settings.policy_path, (time.time() + 5, time.time() + 5))
    assert p.decide(Level.CONFIDENTIAL) == Decision.LOCAL_ONLY


def test_labels_and_tools(settings):
    p = Policy(settings.policy_path)
    assert p.label_level("CONFIDENTIAL\nbody") == Level.CONFIDENTIAL
    assert p.label_level("Classification: SECRET") == Level.SECRET
    assert p.label_level("التصنيف: حساس") == Level.SENSITIVE
    assert p.label_level("doc [[SH-LABEL:SENSITIVE]] text") == Level.SENSITIVE
    assert p.label_level("the secret to good tea is patience") is None
    assert p.allow_tool("read_file", Level.SECRET) and not p.allow_tool("terminal", Level.OPEN)
    # ADR-35: the agent makes files and reads skills, but cannot run code or change its skills
    # Tools that write files stop at Sensitive (ADR-37); reading tools and skills work at every level.
    assert p.allow_tool("mcp_secure_files_make_file", Level.SENSITIVE) and p.allow_tool("skill_view", Level.SECRET)
    assert not p.allow_tool("mcp_secure_files_make_file", Level.SECRET)
    for tool in ("skill_manage", "execute_code", "terminal", "browser_navigate", "web_search"):
        assert not p.allow_tool(tool, Level.OPEN), tool


# ---------------------------------------------------------------- segments


def test_segments_rebuild_and_drop_unknown_fields():
    msgs = [
        {"role": "user", "content": "hi", "name": "Aisha"},
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "secret thoughts",
            "tool_calls": [
                {"id": "t", "function": {"name": "read_file", "arguments": '{"p": "\\u0639\\u0644\\u064a"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "t", "content": [{"type": "text", "text": "file"}]},
    ]
    seg = segment_messages(msgs)
    assert [s.text for s in seg.segments] == ["hi", "علي", "file"]  # escaped Arabic is decoded for detection
    out = seg.rebuild(["HI", "[PERSON_1]", "FILE"])
    assert out[0] == {"role": "user", "content": "HI"}
    assert "reasoning_content" not in out[1]
    assert json.loads(out[1]["tool_calls"][0]["function"]["arguments"]) == {"p": "[PERSON_1]"}


def test_segments_reject_malformed():
    for bad in (
        [],
        [{"role": "user", "content": 5}],
        [{"role": "tool", "content": "x"}],
        [{"role": "user", "content": [{"type": "audio"}]}],
    ):
        with pytest.raises(MessageFormatError):
            segment_messages(bad)


# ---------------------------------------------------------------- audit


def test_audit_chain_detects_tampering(tmp_path):
    a = AuditStore(tmp_path / "a.db")
    a.open_request("r1", "s1", None, "rel", "pol")
    a.checkpoint("r1", "SANITIZED", 5.0, level="CONFIDENTIAL")
    a.checkpoint("r1", "DONE")
    assert a.verify_chain() and a.states("r1") == ["SANITIZED", "DONE"]
    a._db.execute("UPDATE audit_event SET action = 'state.ALTERED' WHERE event_id = 2")
    assert not a.verify_chain()


def test_audit_rejects_unknown_fields_and_purges(tmp_path):
    a = AuditStore(tmp_path / "a.db")
    a.open_request("r1", "s1", None, "rel", "pol")
    with pytest.raises(ValueError):
        a.checkpoint("r1", "X", content="leak")
    assert a.purge(older_than_s=-1) == 1 and a.request("r1") is None


def test_audit_schema_has_no_content_columns(tmp_path):
    a = AuditStore(tmp_path / "a.db")
    cols = {
        r[1]
        for t in ("request", "request_state", "span_stat", "egress_record", "audit_event")
        for r in a._db.execute(f"PRAGMA table_info({t})")
    }
    assert not cols & {"content", "text", "message", "prompt", "answer", "value", "original"}


@pytest.mark.parametrize(
    "text, ok",
    [
        ("27 July 2027", True),
        ("July", True),
        ("2027", True),
        ("12/06", True),
        ("2027-06-12", True),
        ("3 مارس 2027", True),
        ("مارس", True),
        ("14-month delivery", False),
        ("10 months", False),
        ("next Tuesday", False),
        ("three weeks", False),
    ],
)
def test_dates_need_a_month_year_or_numeric_day(text, ok):
    assert looks_like_date(text) is ok and plausible_span(text, "DATE") is ok


def test_loose_restore_only_for_tokens_in_the_vault():
    v = SessionVault.new("s-loose")
    org = v.token_for("ORG", "Oryx Gate Facilities")
    n = org.strip("[]").split("_")[1]
    text = f"I'll suggest org{n} and ORG_{n}, not org99 or the [ORG_{n}] strict form or borg{n}."
    out = restore_loose(text, v)
    assert out.count("Oryx Gate Facilities") == 2 and "org99" in out and f"[ORG_{n}]" in out and f"borg{n}" in out


@pytest.mark.parametrize(
    "text, value, span_type",
    [
        (
            "My Emirates ID is seven eight four, two zero zero zero, one six nine two one six seven, six.",
            "seven eight four, two zero zero zero, one six nine two one six seven, six",
            "ID",
        ),
        (
            "رقم هويتي سبعة ثمانية أربعة, واحد تسعة سبعة ثلاثة, ثمانية اثنان سبعة تسعة أربعة اثنان اثنان, ستة.",
            "سبعة ثمانية أربعة, واحد تسعة سبعة ثلاثة, ثمانية اثنان سبعة تسعة أربعة اثنان اثنان, ستة",
            "ID",
        ),
        (
            "call nine seven one, five oh, double three, four five six, seven",
            "nine seven one, five oh, double three, four five six, seven",
            "CONTACT",
        ),
        (
            "رقم هاتفي صفر خمسة واحد اثنان ثلاثة أربعة خمسة ستة سبعة",
            "صفر خمسة واحد اثنان ثلاثة أربعة خمسة ستة سبعة",
            "CONTACT",
        ),
        ("ID 784 one nine nine zero 1234567 one", "784 one nine nine zero 1234567 one", "ID"),
    ],
)
def test_numbers_spelled_out_digit_by_digit_are_identifiers(text, value, span_type):
    """Scenario test, 2026-12-07: an Emirates ID in English or Arabic digit words reached the cloud
    model, which wrote it back in digits."""
    assert (value, span_type) in found(text)


@pytest.mark.parametrize(
    "text",
    [
        "one or two people, maybe three",
        "Count: one, two, three, four, five.",
        "Item one costs 50 and item two costs 60",
    ],
)
def test_short_runs_of_number_words_are_prose(text):
    assert not [s for s in detect_rules(text) if s.type in ("ID", "CONTACT")]


@pytest.mark.parametrize("word", ["You", "They", "Her", "Everyone", "Your"])
def test_a_pronoun_is_not_a_name(word):
    """The classifier labelled "You" in "You are a helpful assistant" as a person (2026-12-07)."""
    assert not plausible_span(word, "PERSON")


def test_a_name_that_holds_a_pronoun_is_still_a_name():
    assert plausible_span("Her Majesty Trading", "ORG")
