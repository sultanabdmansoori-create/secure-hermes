"""Property tests for masking and restoration (architecture §J CI, gates G1 and G4).

Hypothesis writes the text. Everything under test is the real code: the rules, the codename
dictionary and the allowlist from config/, the session vault, ``mask_text``, the sanitizer and the
restorer. The NER is conftest's deterministic fake, as in every offline test.

Four properties:

* mask then restore any string and get it back, whole or streamed in any chunks, and through the
  sanitizer's outbound payload with its rank tags;
* a value written into the text is not in the masked text (the one property a masker that masks
  nothing fails: the round trip, the isolation and the stability hold for it too);
* restoring with another session's vault never emits this session's values;
* a value gets the same token every time within its session.

Two exclusions, both by design. The vault keys a value by its normalised form (case, digits,
spacing), so one value detected in two spellings shares a token and restores in the spelling seen
first: the round trip is exact when each value is spelled one way. Hypothesis found such a case:
"AED 58,405,000", a blank line, "AED 58,405,000 AED 58,405,000". The amount rule reads the first
number with the next paragraph's "AED" and the second with the third's, one value to the vault,
and the second came back with the blank line in it. Text that already holds gateway
syntax (a token, a ``<calc:>`` formula, a rank tag) is left out: the restorer reads those in model
output.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from secure_hermes.config import REPO_ROOT
from secure_hermes.masking import RANK_TAG_RE, mask_text
from secure_hermes.policy import Decision, Policy
from secure_hermes.restore import TOLERANT_RE, WITHHELD, StreamRestorer, restore_text
from secure_hermes.sanitizer.dictionary import Allowlist, Dictionary
from secure_hermes.sanitizer.pipeline import Sanitizer
from secure_hermes.sanitizer.spans import SPAN_TYPES, Span, merge
from secure_hermes.textnorm import norm
from secure_hermes.vault import SessionVault

from .conftest import FakeLocal, FakeNer

# A slow example means a regex went quadratic; a generous deadline catches that without failing on
# a busy CI runner. A few hundred examples per property keep the file under a few seconds.
DEADLINE = timedelta(seconds=1)

POLICY = Policy(REPO_ROOT / "config" / "policy.json")
SANITIZER = Sanitizer(
    POLICY,
    Dictionary(REPO_ROOT / "config" / "dictionaries"),
    Allowlist(REPO_ROOT / "config" / "allowlist.json"),
    FakeNer(),
    FakeLocal(),
)

# Values each detector finds: fake NER names, a dictionary codename, and one of each rule type, in
# English and Arabic. Each is written one way only (see the module docstring).
VALUES = [
    "Aisha Al Suwaidi",
    "Khalid Al Shamsi",
    "Oryx Gate Facilities",
    "Desert Pearl Systems",
    "Ruwais",
    "خالد الشامسي",
    "أنظمة لؤلؤة الصحراء",
    "Project Mirage",
    "مشروع السراب",
    "784-1990-1234567-6",
    "AE07 0331 2345 6789 0123 456",
    "TRN 100123456789012",
    "+971 50 447 8229",
    "ops.cell@cda.gov.example",
    "AED 58,405,000",
    "AED 61,200,000",
    "USD 5.2 million",
    "٥٨٬٤٠٥٬٠٠٠ درهم",
    "27 July 2027",
    "2027-07-27",
    "٣ مارس ٢٠٢٧",
]
# Another user's session holds values of the same types, so its tokens carry the same numbers.
OTHER_SESSION = [
    ("PERSON", "Mariam Al Nuaimi"),
    ("PERSON", "Saeed Al Dhaheri"),
    ("ORG", "Falcon Ridge Holdings"),
    ("LOC", "Liwa"),
    ("CODENAME", "Operation Blue Falcon"),
    ("ID", "784-1985-7654321-0"),
    ("IBAN", "AE46 0260 0010 1234 5678 901"),
    ("CONTACT", "+971 52 111 2233"),
    ("AMOUNT", "AED 7,100,000"),
    ("AMOUNT", "AED 9,950,000"),
    ("DATE", "3 March 2028"),
]

_SEPARATORS = st.sampled_from(["", " ", ", ", ".\n", "\n\n", " and ", " و ", ": ", "\t", ","])
# Free text around the values: Latin and Arabic letters, ASCII digits and punctuation, including
# the brackets, parentheses and underscores tokens are made of.
_FILLER = st.text(
    alphabet=st.sampled_from(list("abcXYZ wordAED0123456789_[]()<>:*.,-/@+\n") + list("قال المبلغ عقد")),
    max_size=24,
)
_PART = st.one_of(st.sampled_from(VALUES), _FILLER)


@st.composite
def texts(draw) -> str:
    """Values and free text joined by separators; never text that is already gateway syntax."""
    parts = draw(st.lists(st.tuples(_PART, _SEPARATORS), max_size=12))
    text = "".join(p + sep for p, sep in parts)
    assume(not TOLERANT_RE.search(text) and "<calc:" not in text and not RANK_TAG_RE.search(text))
    return text


@st.composite
def texts_with_values(draw) -> tuple[str, list[str]]:
    """Text as ``texts()`` builds it, with at least one value, and the values in it. Every part is
    followed by a separator: two values written with nothing between them are one unknown word."""
    parts = draw(st.lists(st.tuples(_PART, _SEPARATORS.filter(bool)), min_size=1, max_size=12))
    text = "".join(p + sep for p, sep in parts)
    values = [p for p, _ in parts if p in VALUES]
    assume(values)
    assume(not TOLERANT_RE.search(text) and "<calc:" not in text and not RANK_TAG_RE.search(text))
    return text, values


def _mask(text: str, vault: SessionVault) -> str:
    """The sanitizer's detection (rules, dictionary, NER, allowlist), merged, then masked."""
    return mask_text(text, merge(SANITIZER.detect(text)), vault)


def _one_spelling_each(text: str, spans: list[Span]) -> bool:
    """True if no two masked values are spellings the vault keeps as one (see the module docstring)."""
    seen: dict[tuple[str, str], str] = {}
    for s in spans:
        value = text[s.start : s.end]
        if seen.setdefault((s.type, norm(value)), value) != value:
            return False
    return True


def _chunks(text: str, cuts: list[int]) -> list[str]:
    points = sorted({c % (len(text) + 1) for c in cuts})
    return [text[a:b] for a, b in zip([0, *points], [*points, len(text)], strict=True)]


# ---------------------------------------------------------------- mask then restore


@settings(max_examples=300, deadline=DEADLINE)
@given(text=texts(), cuts=st.lists(st.integers(min_value=0, max_value=600), max_size=10))
def test_mask_then_restore_gives_the_text_back(text, cuts):
    """restore(mask(text)) == text, whole and streamed in any chunks."""
    vault = SessionVault.new("s_prop")
    spans = merge(SANITIZER.detect(text))
    assume(_one_spelling_each(text, spans))
    masked = mask_text(text, spans, vault)
    assert restore_text(masked, vault) == text
    restorer = StreamRestorer(vault)
    assert "".join(restorer.feed(c) for c in _chunks(masked, cuts)) + restorer.flush() == text
    assert restorer.stats.withheld == 0


@settings(max_examples=300, deadline=DEADLINE)
@given(drawn=texts_with_values())
def test_no_value_written_into_the_text_is_in_the_masked_text(drawn):
    """Every value drawn into the text is gone from what would leave, a token stands for it, and
    restoring gives the text back. A masker that masks nothing passes every other property here."""
    text, values = drawn
    vault = SessionVault.new("s_prop")
    spans = merge(SANITIZER.detect(text))
    masked = mask_text(text, spans, vault)
    for value in values:
        assert value not in masked
    assert len(vault) > 0 and all(token in masked for token in vault.tokens())
    assume(_one_spelling_each(text, spans))
    assert restore_text(masked, vault) == text


@settings(max_examples=150, deadline=DEADLINE)
@given(text=texts())
def test_the_outbound_payload_restores_to_the_users_text(text):
    """End to end through the sanitizer: the user message as it would leave (tokens and rank tags),
    echoed back by the cloud model, restores to what the user wrote."""
    vault = SessionVault.new("s_prop")
    messages = [{"role": "user", "content": text}]
    result = asyncio.run(SANITIZER.sanitize(messages, vault, new_session=True))
    if result.decision != Decision.MASKED_EGRESS:
        return  # nothing leaves for a local-only turn (a SECRET marker in the free text)
    assume(_one_spelling_each(text, result.spans[0]))
    outbound, _ = result.outbound_messages(vault)
    assert restore_text(outbound[0]["content"], vault) == text


# ---------------------------------------------------------------- isolation between sessions


@settings(max_examples=200, deadline=DEADLINE)
@given(text=texts(), theirs=st.lists(st.sampled_from(OTHER_SESSION), unique=True))
def test_restore_never_emits_another_sessions_value(text, theirs):
    """This session's masked text, restored with another session's vault, shows none of this
    session's values: each token is the other session's own value or [withheld]."""
    mine = SessionVault.new("s_mine")
    masked = _mask(text, mine)
    other = SessionVault.new("s_theirs")
    for span_type, value in theirs:
        other.token_for(span_type, value)
    out = restore_text(masked, other)
    own = {value for _, value in theirs}
    for _token, _type, value in mine.items():
        if not any(value in o for o in [*own, WITHHELD]):
            assert out.count(value) == masked.count(value)  # only where it was never masked
    expected = TOLERANT_RE.sub(lambda m: other.reveal(m.group(0)) or WITHHELD, masked)
    assert out == expected
    assert all(other.reveal(t) in own for t in other.tokens())


# ---------------------------------------------------------------- stable tokens


# Characters the vault's normalisation folds: case, an Arabic-Indic and a fullwidth digit, a
# no-break space, the tatweel and two forms of alef.
_VALUE_TEXT = st.text(
    alphabet=st.sampled_from(list("Aa Bb1\u0661\uff12\u00a0\u0640\u0623\u0627")), min_size=1, max_size=8
)


@settings(max_examples=300, deadline=DEADLINE)
@given(pairs=st.lists(st.tuples(st.sampled_from(SPAN_TYPES), _VALUE_TEXT), max_size=25))
def test_a_value_gets_the_same_token_every_time_in_its_session(pairs):
    """Same (type, normalised value) -> same token, in any order; different ones -> different tokens."""
    vault = SessionVault.new("s_prop")
    first = [vault.token_for(t, v) for t, v in pairs]
    again = [vault.token_for(t, v) for t, v in reversed(pairs)][::-1]
    assert first == again
    for (t1, v1), tok1 in zip(pairs, first, strict=True):
        for (t2, v2), tok2 in zip(pairs, first, strict=True):
            assert (tok1 == tok2) == (t1 == t2 and norm(v1) == norm(v2))
    assert len(vault) == len(set(first))


@settings(max_examples=200, deadline=DEADLINE)
@given(text=texts(), between=texts())
def test_masking_the_same_text_again_gives_the_same_payload(text, between):
    """Re-masked history is byte-identical across turns and retries, whatever came in between, and
    the same text masked first in a fresh session gets the same tokens."""
    vault = SessionVault.new("s_prop")
    first = _mask(text, vault)
    _mask(between, vault)
    assert _mask(text, vault) == first
    assert _mask(text, SessionVault.new("s_fresh")) == first
