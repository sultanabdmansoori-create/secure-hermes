"""Generic nouns the statistical detectors keep proposing as names (ADR-23).

GLiNER and the local model label capitalised common nouns as entities: role words in an agent's
system prompt ("User home directory" -> PERSON) and table headers the cloud model wrote itself
("Vendor,Bid amount,Outcome" -> ORG, AMOUNT, ORG; "Winner" -> PERSON). Once such a word is in a
session vault, session-consistency masking replaces it everywhere, case-insensitively, for the
rest of the session: in the portal on 2026-11-09 every "user" in the agent's instructions became
"[PERSON_1]" and the model rewrote the same CSV eight times until the tool limit stopped it.

A word in this list is not a name *on its own*. It is still masked inside a longer name ("Oryx
Gate Facilities" keeps "Facilities"), rules and organisation dictionaries are not affected, and
the egress guard's vault match is unchanged. Keep entries generic; review additions like code.

Pronouns were added after the on-device test (2026-12-07): the classifier labelled the "You" of
"You are a helpful assistant" as a name, and the system prompt went out as "[PERSON_1] are a
helpful assistant".
"""

from __future__ import annotations

GENERIC_WORDS = frozenset(
    """
user users customer customers client clients member members guest guests visitor visitors
admin administrator administrators operator operators owner owners author authors editor editors
sender senders recipient recipients requester requestor approver approvers reviewer reviewers
signatory signatories applicant applicants employee employees staff team teams colleague colleagues
manager managers director directors officer officers chair chairman chairperson chairwoman head heads
lead leads consultant consultants contractor contractors subcontractor vendor vendors supplier suppliers
bidder bidders tenderer tenderers provider providers partner partners party parties counterparty
company companies organisation organisations organization organizations entity entities agency agencies
authority authorities department departments ministry ministries government committee committees board
division unit units office offices branch branches section sector
winner winners loser runner-up awardee beneficiary beneficiaries payee payer buyer buyers seller sellers
outcome outcomes result results status decision decisions award awards awarded contract contracts tender
tenders bid bids offer offers proposal proposals quote quotation quotations price prices cost costs
amount amounts total totals subtotal value values sum difference savings saving balance budget fee fees
date dates deadline period year years month months quarter
name names title titles role roles position item items entry entries row rows column columns field fields
category categories type types description notes note comment comments remarks summary comparison table
report reports memo memos letter letters brief document documents file files record records register
project projects programme program operation operations package packages phase phases task tasks
host home directory folder workspace system systems platform portal server service services agent
assistant model models tool tools skill skills session sessions conversation conversations
country city region location address site
you your yours yourself yourselves he him his she her hers they them their theirs we us our ours
it its me my mine myself i someone somebody anyone anybody everyone everybody nobody
""".split()
)

# Short words that join the parts of a real name ("Ministry of Finance", "Ahmed bin Zayed").
CONNECTORS = frozenset("of the and for at on in de la le du von van al el bin bint ibn abu bu & - '".split())


def is_generic_name(text: str) -> bool:
    """True if a proposed PERSON/ORG/LOC/CODENAME span is made only of generic words.

    Arabic and other scripts without letter case are judged by the same list (it only holds
    English words), so this never drops an Arabic name.
    """
    words = [w.strip(".,:;()\"'").lower() for w in text.split()]
    words = [w for w in words if w and w not in CONNECTORS]
    return bool(words) and all(w in GENERIC_WORDS for w in words)


def mostly_lowercase_phrase(text: str) -> bool:
    """True for a Latin-script phrase whose content words are mostly not capitalised.

    "Cheaper than competing bid" is a sentence fragment, not a name; "Ministry of Finance" and
    "Oryx Gate Facilities" are names. Single words are judged elsewhere.
    """
    words = [w for w in text.split() if w.lower() not in CONNECTORS]
    latin = [w for w in words if w[:1].isascii() and w[:1].isalpha()]
    if len(latin) < 2 or len(latin) != len(words):
        return False
    return sum(w[0].isupper() for w in latin) * 2 < len(latin)
