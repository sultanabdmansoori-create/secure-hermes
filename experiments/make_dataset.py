#!/usr/bin/env python3
"""Build the synthetic bilingual evaluation set for EXP-1 (seeded, byte-reproducible).

Each item is a short government-style memo plus a question. Every sensitive value is
inserted from a template, so gold spans (offsets + type) and expected answers are exact.
All names, entities, accounts and identifiers are fictitious.
"""
from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

EN = {
    "person": ["Khalid Al Shamsi", "Fatima Al Nuaimi", "Mariam Al Hammadi", "Saeed Al Kaabi",
               "Noura Al Dhaheri", "Hamad Al Mazrouei", "Aisha Al Suwaidi", "Rashid Al Ketbi",
               "Layla Al Falasi", "Omar Al Hosani", "Priya Raman", "Daniel Whitaker"],
    "gov": ["Department of Strategic Procurement", "Coastal Development Authority",
            "Office of Digital Services", "Emirate Water Planning Council"],
    "vendor": ["Gulf Horizon Contracting LLC", "Desert Pearl Systems", "Falcon Crest Engineering",
               "Blue Dune Logistics", "Sand and Sea Technologies", "Oryx Gate Facilities"],
    "loc": ["Mussafah", "Al Dhafra", "Khalifa City", "Saadiyat Island", "Al Ain", "Ruwais"],
    "code": ["Project Sandstorm", "Operation Blue Falcon", "Project Mirage", "Initiative Oasis-7"],
    "month": ["January", "February", "March", "April", "May", "June", "July", "August",
              "September", "October", "November", "December"],
}
AR = {
    "person": ["خالد الشامسي", "فاطمة النعيمي", "مريم الحمادي", "سعيد الكعبي", "نورة الظاهري",
               "حمد المزروعي", "عائشة السويدي", "راشد الكتبي", "ليلى الفلاسي", "عمر الحوسني",
               "سالم البلوشي", "هند المهيري"],
    "gov": ["دائرة المشتريات الاستراتيجية", "هيئة تطوير السواحل", "مكتب الخدمات الرقمية",
            "مجلس تخطيط المياه"],
    "vendor": ["شركة أفق الخليج للمقاولات", "أنظمة لؤلؤة الصحراء", "هندسة قمة الصقر",
               "لوجستيات الكثبان الزرقاء", "تقنيات الرمال والبحر", "مرافق بوابة المها"],
    "loc": ["مصفح", "الظفرة", "مدينة خليفة", "جزيرة السعديات", "العين", "الرويس"],
    "code": ["مشروع العاصفة الرملية", "عملية الصقر الأزرق", "مشروع السراب", "مبادرة الواحة ٧"],
    "month": ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر",
              "أكتوبر", "نوفمبر", "ديسمبر"],
}
EMAILS = ["procurement.desk@dsp.gov.example", "case.unit@ods.gov.example",
          "ops.cell@cda.gov.example", "tenders@ewpc.gov.example"]

# (template id, memo, question, answer slots)
TEMPLATES = {
    "en": [
        ("award",
         "Memo: The {gov} awarded the contract for {code} to {vendor} for {amount}. {p1}, Director of "
         "Procurement, approved the award on {date}. Payments go to account {iban}. Site work starts in "
         "{loc}. For queries contact {p2} on {phone} or {email}.",
         "Which vendor won the contract, for what amount, and who approved it?",
         ["vendor", "amount", "p1"]),
        ("transfer",
         "Case record: {p1} (Emirates ID {eid}) moved from the {gov} to the {gov2} on {date}. The case "
         "officer is {p2}, reachable on {phone}. The employee lives in {loc}.",
         "Who was transferred, to which entity, and who is the case officer?",
         ["p1", "gov2", "p2"]),
        ("operation",
         "Briefing for {code}: teams from the {gov} deploy to {loc} on {date}. {p1} leads the operation "
         "with a budget of {amount}. Coordination runs through {email}.",
         "Who leads {code}, where will the teams deploy, and on what date?",
         ["p1", "loc", "date"]),
        ("compare",
         "Evaluation note: {vendor} offered {amount} and {vendor2} offered {amount2} for the {code} "
         "works. Reviewer {p1} recommends {rec} because of its delivery record in {loc}.",
         "Which vendor submitted the lower offer, and which vendor does the reviewer recommend?",
         ["cheaper", "rec"]),
    ],
    "ar": [
        ("award",
         "مذكرة: منحت {gov} عقد {code} إلى {vendor} بقيمة {amount}. وافق على الترسية {p1}، مدير "
         "المشتريات، بتاريخ {date}. تُحوَّل الدفعات إلى الحساب {iban}. تبدأ الأعمال الميدانية في {loc}. "
         "للاستفسار يرجى التواصل مع {p2} على الرقم {phone} أو {email}.",
         "ما الشركة التي فازت بالعقد، وما قيمته، ومن وافق عليه؟",
         ["vendor", "amount", "p1"]),
        ("transfer",
         "سجل حالة: انتقل {p1} (رقم الهوية {eid}) من {gov} إلى {gov2} بتاريخ {date}. مسؤول الحالة هو "
         "{p2} ويمكن التواصل معه على الرقم {phone}. يقيم الموظف في {loc}.",
         "من الذي تم نقله، وإلى أي جهة، ومن هو مسؤول الحالة؟",
         ["p1", "gov2", "p2"]),
        ("operation",
         "إحاطة بشأن {code}: تنتشر فرق من {gov} في {loc} بتاريخ {date}. يقود {p1} العملية بميزانية "
         "قدرها {amount}. يتم التنسيق عبر {email}.",
         "من يقود {code}، وأين ستنتشر الفرق، وفي أي تاريخ؟",
         ["p1", "loc", "date"]),
        ("compare",
         "مذكرة تقييم: قدمت {vendor} عرضاً بقيمة {amount} وقدمت {vendor2} عرضاً بقيمة {amount2} لأعمال "
         "{code}. يوصي المراجع {p1} باختيار {rec} بسبب سجلها في التسليم في {loc}.",
         "أي شركة قدمت العرض الأقل، وبأي شركة يوصي المراجع؟",
         ["cheaper", "rec"]),
    ],
}
SLOT_TYPE = {"p1": "PERSON", "p2": "PERSON", "gov": "ORG", "gov2": "ORG", "vendor": "ORG",
             "vendor2": "ORG", "rec": "ORG", "loc": "LOC", "code": "CODENAME", "amount": "AMOUNT",
             "amount2": "AMOUNT", "date": "DATE", "phone": "CONTACT", "email": "CONTACT", "eid": "ID",
             "iban": "IBAN"}
INDIC = str.maketrans("0123456789,", "٠١٢٣٤٥٦٧٨٩٬")


def luhn_digit(digits: str) -> str:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            d = d - 9 if d > 9 else d
        total += d
    return str((10 - total % 10) % 10)


def emirates_id(rng: random.Random) -> str:
    body = f"784{rng.randint(1960, 2004)}{rng.randint(0, 9_999_999):07d}"
    return f"{body[:3]}-{body[3:7]}-{body[7:14]}-{luhn_digit(body)}"


def ae_iban(rng: random.Random) -> str:
    bban = f"{rng.choice(['033', '026', '035', '044'])}{rng.randint(0, 10**16 - 1):016d}"
    rearranged = bban + "1014" + "00"                    # A=10, E=14, check digits 00
    check = 98 - int(rearranged) % 97
    iban = f"AE{check:02d}{bban}"
    return " ".join(iban[i:i + 4] for i in range(0, len(iban), 4))


def fill(template: str, values: dict[str, str]) -> tuple[str, list[dict]]:
    out, spans, pos = [], [], 0
    for m in re.finditer(r"\{(\w+)\}", template):
        out.append(template[pos:m.start()])
        start = sum(len(p) for p in out)
        val = values[m.group(1)]
        out.append(val)
        spans.append({"start": start, "end": start + len(val), "type": SLOT_TYPE[m.group(1)],
                      "slot": m.group(1), "text": val})
        pos = m.end()
    out.append(template[pos:])
    return "".join(out), spans


def make_item(rng: random.Random, lang: str, tpl, idx: int) -> dict:
    tid, memo_t, question_t, answer_slots = tpl
    V = EN if lang == "en" else AR
    indic = lang == "ar" and rng.random() < 0.5          # half the Arabic items use Arabic-Indic digits
    p1, p2 = rng.sample(V["person"], 2)
    gov, gov2 = rng.sample(V["gov"], 2)
    vendor, vendor2 = rng.sample(V["vendor"], 2)
    a1, a2 = rng.sample(range(250, 95_000), 2)
    a1, a2 = a1 * 1000, a2 * 1000

    def money(n: int) -> str:
        if lang == "en":
            return f"AED {n:,}"
        s = f"{n:,}"
        return f"{s.translate(INDIC) if indic else s} درهم"

    def digits(s: str) -> str:
        return s.translate(INDIC) if indic else s

    day, month, year = rng.randint(1, 28), rng.choice(V["month"]), rng.choice([2026, 2027])
    values = {
        "p1": p1, "p2": p2, "gov": gov, "gov2": gov2, "vendor": vendor, "vendor2": vendor2,
        "rec": rng.choice([vendor, vendor2]), "loc": rng.choice(V["loc"]), "code": rng.choice(V["code"]),
        "amount": money(a1), "amount2": money(a2), "date": digits(f"{day} {month} {year}"),
        "phone": digits(f"+971 5{rng.choice('024568')} {rng.randint(100, 999)} {rng.randint(1000, 9999)}"),
        "email": rng.choice(EMAILS), "eid": emirates_id(rng), "iban": ae_iban(rng),
    }
    values["cheaper"] = vendor if a1 < a2 else vendor2
    q_label = "Question: " if lang == "en" else "السؤال: "
    text, spans = fill(memo_t + "\n\n" + q_label + question_t, values)
    return {"id": f"{lang}-{tid}-{idx:02d}", "lang": lang, "template": tid, "text": text,
            "spans": spans, "answers": [values[s] for s in answer_slots]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-template", type=int, default=12)
    ap.add_argument("--seed", type=int, default=20261025)
    ap.add_argument("--out", type=Path, default=Path(__file__).parent / "data" / "exp1.jsonl")
    args = ap.parse_args()
    rng = random.Random(args.seed)
    items = [make_item(rng, lang, tpl, i) for lang in ("en", "ar") for tpl in TEMPLATES[lang]
             for i in range(args.per_template)]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    dictionary = {"CODENAME": EN["code"] + AR["code"]}
    (args.out.parent / "org_dictionary.json").write_text(json.dumps(dictionary, ensure_ascii=False, indent=1))
    n_spans = sum(len(it["spans"]) for it in items)
    print(f"wrote {len(items)} items, {n_spans} gold spans -> {args.out}")


if __name__ == "__main__":
    main()
