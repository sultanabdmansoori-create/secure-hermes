"""Deterministic restoration of cloud answers (architecture §D step 8).

* A tolerant parser finds tokens even when the model alters their shape slightly
  (``[PERSON 1]``, ``PERSON_1``), maps them to the canonical token and looks them up in the
  session vault. Unknown or foreign tokens become ``[withheld]``: never guessed.
* ``<calc: [AMOUNT_1] * 0.1>`` formulas are evaluated locally by a safe arithmetic parser, so
  the cloud model can compute over values it never saw.
* Rank tags the model echoes back (``(higher amount)``) are removed after their token.
* ``StreamRestorer`` does the same over a stream, holding back only an unfinished token or
  formula at the end of the buffer, so a token split across chunks is still restored exactly.
"""

from __future__ import annotations

import ast
import csv
import io
import json
import math
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .masking import RANK_TAG_RE, parse_amount
from .vault import SessionVault

WITHHELD = "[withheld]"
_TYPES = r"PERSON|ORG|LOC|CODENAME|ID|IBAN|TRN|CONTACT|AMOUNT|DATE|ENCODED"
# Bracketed tokens may have a space or hyphen instead of the underscore; bare tokens must keep
# the underscore so ordinary prose ("Date 2") is never rewritten.
_TOKEN = rf"(?:\[\s{{0,2}}(?P<t1>{_TYPES})[ _-]?(?P<n1>\d{{1,4}})\s{{0,2}}\]|\b(?P<t2>{_TYPES})_(?P<n2>\d{{1,4}})\b)"
TOLERANT_RE = re.compile(_TOKEN + rf"(?P<tag>{RANK_TAG_RE.pattern})?")
CALC_RE = re.compile(r"<calc:\s*(?P<expr>[^<>]{1,300}?)\s*>")


@dataclass
class RestoreStats:
    """Counts from restoration: exact, repaired and withheld tokens, formulas evaluated and failed, tokens seen."""

    exact: int = 0
    repaired: int = 0
    withheld: int = 0
    calcs: int = 0
    calc_failed: int = 0
    tokens_seen: list[str] = field(default_factory=list)

    def merge(self, other: RestoreStats) -> None:
        """Add another set of counts into this one."""
        self.exact += other.exact
        self.repaired += other.repaired
        self.withheld += other.withheld
        self.calcs += other.calcs
        self.calc_failed += other.calc_failed
        self.tokens_seen.extend(other.tokens_seen)


_LOOSE_RE = re.compile(rf"(?<![\w\[])(?P<t>{_TYPES})_?(?P<n>\d{{1,3}})(?![\w\]])", re.I)


def restore_loose(text: str, vault: SessionVault) -> str:
    """Display-only pass for the model's reasoning summary, which paraphrases tokens ("org3" for
    [ORG_3]). Replaces a loose form only when that exact token exists in the session's vault;
    never used on answers or tool arguments."""

    def sub(m: re.Match) -> str:
        original = vault.reveal(f"[{m.group('t').upper()}_{int(m.group('n'))}]")
        return original if original is not None else m.group(0)

    return _LOOSE_RE.sub(sub, text)


def _canonical(m: re.Match) -> str:
    t = m.group("t1") or m.group("t2")
    n = m.group("n1") or m.group("n2")
    return f"[{t}_{int(n)}]"


def restore_text(text: str, vault: SessionVault, stats: RestoreStats | None = None, *, context: str = "") -> str:
    """Restore every token and formula in ``text``.

    ``context`` is the raw text emitted just before ``text`` (the streaming restorer passes its
    last character), so word boundaries at the start of ``text`` behave as in the whole text.
    """
    stats = stats if stats is not None else RestoreStats()
    text = CALC_RE.sub(lambda m: _eval_calc(m.group("expr"), vault, stats), text)
    full = context + text
    out: list[str] = []
    last = len(context)
    for m in TOLERANT_RE.finditer(full, len(context)):
        out.append(full[last : m.start()])
        out.append(_replace_token(m, vault, stats))
        last = m.end()
    out.append(full[last:])
    return "".join(out)


def _replace_token(m: re.Match, vault: SessionVault, stats: RestoreStats) -> str:
    token = _canonical(m)
    stats.tokens_seen.append(token)
    original = vault.reveal(token)
    if original is None:
        stats.withheld += 1
        return WITHHELD
    raw = m.group(0)[: len(m.group(0)) - len(m.group("tag") or "")]
    if raw == token:
        stats.exact += 1
    else:
        stats.repaired += 1
    return original


def restore_tool_arguments(
    arguments: str, vault: SessionVault, stats: RestoreStats, pairs: list[tuple[str, str]] | None = None
) -> str:
    """Restore tokens inside a tool call's JSON arguments, keeping the JSON valid.

    Each string value is restored on its own and the object is re-serialised, so an original
    value containing quotes or backslashes cannot break out of its string.
    ``pairs``, when given, receives ``(restored, masked)`` for every string value (ADR-23).
    """
    try:
        parsed = json.loads(arguments)
    except (json.JSONDecodeError, TypeError):
        out = restore_text(arguments, vault, stats)
        if pairs is not None:
            pairs.append((out, arguments))
        return out

    delim = _table_delimiter(parsed)

    def walk(node, key: str = ""):
        if isinstance(node, str):
            if key in _TABLE_TEXT_KEYS and delim:
                out = restore_table(node, delim, vault, stats)
            else:
                out = restore_text(node, vault, stats)
            if pairs is not None:
                pairs.append((out, node))
            return out
        if isinstance(node, list):
            return [walk(x) for x in node]
        if isinstance(node, dict):
            return {k: walk(v, k) for k, v in node.items()}
        return node

    return json.dumps(walk(parsed), ensure_ascii=False)


_TABLE_DELIMITERS = {".csv": ",", ".tsv": "\t"}
# write_file's body, and patch's text to find and its replacement: a patch must match the line as
# the file holds it, with the quoted amount
_TABLE_TEXT_KEYS = ("content", "old_string", "new_string")


def _table_delimiter(args) -> str | None:
    """The delimiter of the CSV/TSV file a write call's ``path`` names, else None."""
    if not isinstance(args, dict) or not isinstance(args.get("path"), str):
        return None
    return _TABLE_DELIMITERS.get(PurePosixPath(args["path"].strip()).suffix.lower())


def _rows(text: str, delim: str) -> list[list[str]] | None:
    try:
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
    except csv.Error:
        return None


def restore_table(masked: str, delim: str, vault: SessionVault, stats: RestoreStats) -> str:
    """A CSV/TSV file body restored without changing its fields. The model writes ``[AMOUNT_1]`` as a
    bare field; the restored "AED 76,155,000" holds commas, so a plain restore split one field into
    three (found live), and a value with a quote would corrupt its field. The plain restore is kept
    when it reads back as exactly the fields restored one by one; otherwise the table is re-written
    from those fields, quoted where needed. Text that is not a table is restored as text."""
    restored = restore_text(masked, vault, stats)
    rows = _rows(masked, delim)
    if rows is None:
        return restored
    again = RestoreStats()  # the tokens were counted once above
    fields = [[restore_text(f, vault, again) for f in row] for row in rows]
    if _rows(restored, delim) == fields:
        return restored
    newline = "\r\n" if "\r\n" in masked else "\n"
    buf = io.StringIO()
    csv.writer(buf, delimiter=delim, lineterminator=newline).writerows(fields)
    out = buf.getvalue()
    if not masked.endswith(("\n", "\r")) and out.endswith(newline):
        out = out[: -len(newline)]  # keep the model's choice of a final line break
    return out


# ---------------------------------------------------------------- safe calculator

_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_UNARY: dict[type[ast.unaryop], Callable[[float], float]] = {ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval(expr: str, amounts: dict[str, float] | None = None) -> float:
    """Evaluate +, -, *, / and parentheses over numbers. Anything else raises ValueError."""
    return _evaluate(expr, amounts or {})[0]


def _evaluate(expr: str, amounts: dict[str, float]) -> tuple[float, int]:
    """``(value, money dimension)``. Names in ``amounts`` are money (dimension 1), numbers are
    plain (0); * adds dimensions and / subtracts them, so an amount divided by an amount is a
    plain ratio and an amount times a rate is money."""
    if len(expr) > 300:
        raise ValueError("expression too long")
    tree = ast.parse(expr, mode="eval")

    def ev(node) -> tuple[float, int]:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value), 0
        if isinstance(node, ast.Name) and node.id in amounts:
            return amounts[node.id], 1
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            (lv, ld), (rv, rd) = ev(node.left), ev(node.right)
            value = _OPS[type(node.op)](lv, rv)
            if isinstance(node.op, ast.Mult):
                return value, ld + rd
            if isinstance(node.op, ast.Div):
                return value, ld - rd
            return value, max(ld, rd)  # amount + 1000: the constant is read in the amount's unit
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            value, dim = ev(node.operand)
            return _UNARY[type(node.op)](value), dim
        raise ValueError("unsupported expression")

    return ev(tree)


def _eval_calc(expr: str, vault: SessionVault, stats: RestoreStats) -> str:
    stats.calcs += 1
    currencies: set[str] = set()
    amounts: dict[str, float] = {}

    def value_of(m: re.Match) -> str:
        token = _canonical(m)
        original = vault.reveal(token)
        parsed = parse_amount(original) if original else None
        if parsed is None:
            raise ValueError(f"{token} is not a known amount")
        currencies.add(parsed[0])
        name = f"_a{len(amounts)}"
        amounts[name] = parsed[1]
        return name

    try:
        named = TOLERANT_RE.sub(value_of, expr)
        result, dim = _evaluate(named.replace("×", "*").replace("÷", "/"), amounts)
        if not math.isfinite(result):
            raise ValueError("non-finite result")
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError):
        stats.calc_failed += 1
        return WITHHELD
    text = f"{int(result):,}" if result == int(result) else f"{result:,.2f}"
    formula = f"<calc: {expr.strip()}>"
    if dim != 1 or len(currencies) != 1:
        # A ratio or percentage of amounts has no currency: "AED 95.43%" (stress test, 2026-11-09).
        # A non-integer result is still shown back to the model as its formula, so a precise ratio
        # of two masked amounts does not reach the cloud when a tool result echoes it.
        if amounts and result != int(result):
            vault.note_derived(text, formula)
        return text
    value = f"{currencies.pop()} {text}"
    vault.note_derived(value, formula)
    return value


# ---------------------------------------------------------------- streaming


class StreamRestorer:
    """Incremental restorer. ``feed`` returns text that is safe to emit now; ``flush`` the rest.

    Holds back from the earliest position where an unfinished token, formula, bare token prefix
    or rank tag could still be completed by later chunks. Property-tested: for any chunking, the
    concatenated output equals ``restore_text`` of the whole text.
    """

    _HOLD_LIMIT = 310  # longest possible <calc: …> formula
    _MAX_BRACKET = 24  # longest possible bracketed token
    _MAX_BARE = 16  # longest possible bare token

    def __init__(self, vault: SessionVault):
        self.vault = vault
        self.stats = RestoreStats()
        self._buf = ""
        self._ctx = ""

    def feed(self, delta: str) -> str:
        """Add a chunk and return the restored text that is safe to emit now; the rest is held back."""
        self._buf += delta
        cut = self._safe_cut(self._buf)
        ready, self._buf = self._buf[:cut], self._buf[cut:]
        return self._emit(ready)

    def flush(self) -> str:
        """Restore and return everything still held back (call once, at the end of the stream)."""
        ready, self._buf = self._buf, ""
        return self._emit(ready)

    def _emit(self, ready: str) -> str:
        if not ready:
            return ""
        out = restore_text(ready, self.vault, self.stats, context=self._ctx)
        self._ctx = ready[-1]
        return out

    def _safe_cut(self, buf: str) -> int:
        """Earliest index from which the tail could still change meaning with more input."""
        holds = [len(buf)]
        # 1. "<" that is a prefix of "<calc:", or an open "<calc: …" formula.
        lt = buf.rfind("<", max(0, len(buf) - self._HOLD_LIMIT))
        if lt != -1 and ">" not in buf[lt:]:
            tail = buf[lt:]
            if "<calc:".startswith(tail) or tail.startswith("<calc:"):
                holds.append(lt)
        # 2. An open "[" that could still close as a token (bounded length).
        lb = buf.rfind("[", max(0, len(buf) - self._MAX_BRACKET))
        if lb != -1 and "]" not in buf[lb:]:
            holds.append(lb)
        # 3. A trailing upper-case run that could still grow into a bare token ("AMOU", "DATE_1").
        m = _BARE_TAIL.search(buf)
        if m and len(m.group(0)) <= self._MAX_BARE:
            holds.append(m.start())
        # 4. A complete token at the end that an echoed rank tag could still follow.
        m = _TOKEN_TAIL.search(buf)
        if m:
            holds.append(m.start())
        # A complete <calc: …> formula cannot change with more input; never cut inside one.
        for f in CALC_RE.finditer(buf):
            holds = [f.end() if f.start() < h < f.end() else h for h in holds]
        cut = min(holds)
        # 5. Never cut inside a word: a bare token at the end of the emitted part must see the next
        # character ("PERSON_1|PERSON" restored the first half; the whole text has no token).
        while 0 < cut < len(buf) and _is_word(buf[cut - 1]) and _is_word(buf[cut]):
            cut -= 1
        return cut


def _is_word(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


_BARE_TAIL = re.compile(r"[A-Z][A-Z_]*\d*$")
_TOKEN_TAIL = re.compile(_TOKEN + r"(?:\s?(?:\([^)]{0,60})?)?$")
