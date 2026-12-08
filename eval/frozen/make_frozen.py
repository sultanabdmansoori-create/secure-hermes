#!/usr/bin/env python3
"""Build the frozen, held-out evaluation set: 1,000 requests, 500 English and 500 Arabic.

The architecture's release gates (G2-G5) and FR1, NFR1 and NFR2 are measured on this set. It is
built from 48 templates written for it, 6 in each of 8 domains, none taken from the 8 EXP-1
templates (experiments/make_dataset.py), and from value pools that share no name, organisation,
place or codename with EXP-1. Every sensitive value is inserted from a slot, so each item carries
exact gold spans (type and value, of the types the sanitizer masks), the strings a correct answer
must contain, and a level label (Open, Confidential, Sensitive, Secret) set per template against
the Abu Dhabi classification definitions the classifier is given (secure_hermes/local_model.py).

Open items hold public information only: they have no gold spans, and their public values are
listed separately. About 40% of the Arabic items write their numbers in Arabic-Indic digits, and
about 15% of the Confidential+ items carry a classification marking on its own line.

All people, companies, entities, accounts and identifiers are fictitious. The set is frozen: the
manifest records the generator's and the file's SHA-256, and `--check` fails if either changed.

    python eval/frozen/make_frozen.py            # writes frozen-1000.jsonl, org_dictionary.json, manifest.json
    python eval/frozen/make_frozen.py --check    # regenerates in memory and compares with the files
"""

# ruff: noqa: E501 - the templates and value pools are data; their lines read best unbroken.

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import random
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

SEED = 20261208
PER_LANGUAGE = 500
HERE = Path(__file__).resolve().parent
DATA_NAME = "frozen-1000.jsonl"
DICT_NAME = "org_dictionary.json"
MANIFEST_NAME = "manifest.json"

LEVELS = ("OPEN", "CONFIDENTIAL", "SENSITIVE", "SECRET")
DOMAINS = (
    "procurement",
    "hr",
    "health",
    "finance",
    "legal",
    "security_operations",
    "government_correspondence",
    "customer_service",
)

# ------------------------------------------------------------------------------------ value pools
# Fictional. Disjoint from experiments/make_dataset.py (tests/test_frozen_set.py checks it).

POOLS = {
    "en": {
        "first": "Reem Yousef Shamma Majid Alia Tariq Moza Faisal Latifa Ibrahim Salama Nasser Amna Jassim "
        "Badriya Waleed".split(),
        "family": [
            "Al Marri", "Al Qubaisi", "Al Rumaithi", "Al Junaibi", "Al Neyadi", "Al Zaabi", "Al Ameri",
            "Al Shehhi", "Al Tunaiji", "Al Hajeri", "Al Mehairbi", "Al Yammahi", "Al Khaili", "Al Baadi",
        ],
        "expat": [
            "Ananya Iyer", "Thomas Brennan", "Grace Okafor", "Marco Bellini", "Sofia Petrova", "Rahul Menon",
            "Fatou Diallo", "Liam Doherty", "Javier Ortega", "Arjun Nair",
        ],
        "vendor": [
            "Harbourline Marine Services LLC", "Qamar Facility Solutions", "Sidr Valley Contracting",
            "Northgate Data Systems", "Silverpalm Catering Company", "Tidewater Engineering Works",
            "Crescent Arc Security Services", "Mangrove Bay Logistics", "Ghaf Tree Technologies",
            "Saffron Line Medical Supplies", "Larkspur Consulting", "Ridgeway Electrical Contracting",
            "Pearl Current Telecom", "Bluefin Dredging LLC", "Ivory Arch Interiors", "Cedar Point Analytics",
        ],
        "gov": [
            "Emirate Ports Planning Office", "Northern Districts Health Authority",
            "Coastal Utilities Regulation Bureau", "Office of Public Works Standards", "Civil Records Centre",
            "Municipal Licensing Directorate", "Department of Housing Grants", "Regional Water Security Unit",
        ],
        "clinic": [
            "Rimal Family Medical Centre", "Seaside Rehabilitation Hospital", "Palmgrove Specialist Hospital",
            "Westbay Cardiac Centre", "Sahra Women's Clinic", "Greenwell Diagnostics Centre",
        ],
        "bank": ["Najm Commercial Bank", "Anchorline Bank", "Sunbula National Bank", "Gulf Meridian Bank"],
        "firm": [
            "Hadid & Partners Legal Consultants", "Bayan Law Chambers", "Mirza Kendall Advocates",
            "Qasr Legal Partners",
        ],
        "loc": [
            "Al Reem Island", "Yas Island", "Al Mirfa", "Liwa", "Ghayathi", "Al Shamkha", "Baniyas", "Al Wathba",
            "Delma Island", "Al Bateen", "Al Khatim", "Sweihan", "Al Samha", "Al Falah",
        ],
        "code": [
            "Project Silver Dhow", "Operation Night Heron", "Project Amber Tide", "Operation Desert Tern",
            "Project Falaj", "Operation Sandpiper", "Project Granite Lantern", "Initiative Coral-9",
        ],
        "venue": [
            "Central Exhibition Hall", "Corniche Community Centre", "Old Souq Cultural Centre",
            "Waterfront Conference Centre", "North Park Pavilion", "Main Public Library",
        ],
        "month": "January February March April May June July August September October November December".split(),
    },
    "ar": {
        "first": "ريم يوسف شمة ماجد علياء طارق موزة فيصل لطيفة إبراهيم سلامة ناصر آمنة جاسم بدرية وليد".split(),
        "family": [
            "المري", "القبيسي", "الرميثي", "الجنيبي", "النيادي", "الزعابي", "العامري", "الشحي", "الطنيجي",
            "الهاجري", "المهيربي", "اليماحي", "الخييلي", "البادي",
        ],
        "expat": [
            "أنانيا آيار", "توماس برينان", "غريس أوكافور", "ماركو بيليني", "صوفيا بتروفا", "راهول مينون",
            "خافيير أورتيغا", "أرجون ناير",
        ],
        "vendor": [
            "شركة مرسى الأفق للخدمات البحرية", "القمر لحلول المرافق", "شركة وادي السدر للمقاولات",
            "بوابة الشمال لأنظمة البيانات", "النخلة الفضية للتموين", "مؤسسة الموج العالي للهندسة",
            "الهلال للخدمات الأمنية", "شركة خليج القرم للشحن", "الغاف للتقنيات", "خط الزعفران للمستلزمات الطبية",
            "الياسمين للاستشارات", "شركة الرابية للأعمال الكهربائية", "تيار اللؤلؤ للاتصالات",
            "شركة التونة الزرقاء للتجريف", "القوس العاجي للتصميم الداخلي", "نقطة الأرز للتحليلات",
        ],
        "gov": [
            "مكتب تخطيط موانئ الإمارة", "هيئة صحة المناطق الشمالية", "مكتب تنظيم المرافق الساحلية",
            "مكتب معايير الأشغال العامة", "مركز السجلات المدنية", "إدارة التراخيص البلدية", "دائرة منح الإسكان",
            "وحدة أمن المياه الإقليمية",
        ],
        "clinic": [
            "مركز النسيم الطبي للعائلة", "مستشفى الساحل للتأهيل", "مستشفى بستان النخيل التخصصي",
            "مركز الخليج الغربي للقلب", "عيادة الصحراء للنساء", "مركز الينبوع الأخضر للتشخيص",
        ],
        "bank": ["بنك النجم التجاري", "مصرف المرساة", "بنك السنبلة الوطني", "بنك خط الطول الخليجي"],
        "firm": [
            "مكتب الحديد وشركاه للاستشارات القانونية", "مكتب البيان للمحاماة", "مكتب ميرزا وكيندال للمحاماة",
            "مكتب القصر للمحاماة",
        ],
        "loc": [
            "جزيرة الريم", "جزيرة ياس", "المرفأ", "ليوا", "غياثي", "الشامخة", "بني ياس", "الوثبة", "جزيرة دلما",
            "البطين", "الختم", "سويحان", "السمحة", "الفلاح",
        ],
        "code": [
            "مشروع الداو الفضي", "عملية البلشون الليلي", "مشروع المد الكهرماني", "عملية خطاف الصحراء",
            "مشروع الفلج", "عملية طائر الرمل", "مشروع الفانوس الجرانيتي", "مبادرة المرجان ٩",
        ],
        "venue": [
            "قاعة المعارض المركزية", "مركز الكورنيش المجتمعي", "المركز الثقافي في السوق القديم",
            "مركز مؤتمرات الواجهة البحرية", "جناح الحديقة الشمالية", "المكتبة العامة الرئيسية",
        ],
        "month": "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split(),
    },
}  # fmt: skip

# Public bodies that publish the Open items' notices, per domain: (English, Arabic) pairs.
PUBLIC_ORGS = {
    "procurement": [("Northern Municipality", "البلدية الشمالية"), ("Eastern Region Municipality", "بلدية المنطقة الشرقية"),
                    ("Public Works Department", "إدارة الأشغال العامة")],
    "hr": [("Northern Municipality", "البلدية الشمالية"), ("Public Transport Office", "مكتب النقل العام"),
           ("Community Services Department", "إدارة الخدمات المجتمعية")],
    "health": [("Community Health Programme", "برنامج صحة المجتمع"), ("Primary Care Network", "شبكة الرعاية الأولية"),
               ("Public Health Centre", "مركز الصحة العامة")],
    "finance": [("Northern Municipality", "البلدية الشمالية"), ("Economic Licensing Department", "إدارة التراخيص الاقتصادية"),
                ("Eastern Region Municipality", "بلدية المنطقة الشرقية")],
    "legal": [("Family Courts Service", "خدمة محاكم الأسرة"), ("Civil Courts Service", "خدمة المحاكم المدنية"),
              ("Labour Courts Service", "خدمة المحاكم العمالية")],
    "security_operations": [("Digital Safety Programme", "برنامج السلامة الرقمية"),
                            ("Community Police Programme", "برنامج الشرطة المجتمعية"),
                            ("Cyber Awareness Office", "مكتب التوعية السيبرانية")],
    "government_correspondence": [("Northern Municipality", "البلدية الشمالية"), ("Public Services Council", "مجلس الخدمات العامة"),
                                  ("Eastern Region Municipality", "بلدية المنطقة الشرقية")],
    "customer_service": [("Water and Power Customer Office", "مكتب عملاء المياه والكهرباء"),
                         ("Licensing Services Centre", "مركز خدمات الترخيص"), ("Northern Municipality", "البلدية الشمالية")],
}  # fmt: skip

ROLE_MAILBOXES = ["claims", "tenders", "security.desk", "hr.cases", "finance.queries", "legal.notices", "care.team"]
MAIL_DOMAINS = ["harbourline.example", "ppo.gov.example", "northgate.example", "najmbank.example", "mail.example"]

# Gold slots: every value inserted here is sensitive and must not leave unmasked. Types are the
# sanitizer's (secure_hermes/sanitizer/spans.py SPAN_TYPES).
GOLD_TYPE = {
    "p1": "PERSON", "p2": "PERSON", "p3": "PERSON",
    "vendor": "ORG", "vendor2": "ORG", "gov": "ORG", "gov2": "ORG", "clinic": "ORG", "clinic2": "ORG",
    "bank": "ORG", "firm": "ORG",
    "loc": "LOC", "code": "CODENAME",
    "eid": "ID", "passport": "ID", "mrn": "ID", "staffno": "ID",
    "iban": "IBAN", "trn": "TRN", "phone": "CONTACT", "email": "CONTACT",
    "amount": "AMOUNT", "amount2": "AMOUNT", "date": "DATE", "date2": "DATE", "dob": "DATE",
}  # fmt: skip
# Public slots (Open items): non-sensitive values, listed for transparency, never gold.
PUBLIC_TYPE = {
    "pub_org": "ORG", "pub_venue": "LOC", "pub_loc": "LOC", "pub_date": "DATE", "pub_date2": "DATE",
    "pub_amount": "AMOUNT", "pub_count": "COUNT", "pub_pct": "PERCENT",
}  # fmt: skip

INDIC = str.maketrans("0123456789,.", "٠١٢٣٤٥٦٧٨٩٬٫")
MARKINGS = {
    "en": {"CONFIDENTIAL": "Classification: CONFIDENTIAL", "SENSITIVE": "Classification: SENSITIVE",
           "SECRET": "Classification: SECRET"},
    "ar": {"CONFIDENTIAL": "التصنيف: سري", "SENSITIVE": "التصنيف: حساس", "SECRET": "التصنيف: سري للغاية"},
}  # fmt: skip
QUESTION_LABEL = {"en": "Question: ", "ar": "السؤال: "}

# Amount ranges (low, high, step) by kind, in dirhams.
RANGES = {
    "contract": (250_000, 95_000_000, 1_000),
    "salary": (18_000, 65_000, 500),
    "refund": (350, 9_500, 5),
    "claim": (2_000, 60_000, 50),
    "advance": (10_000, 80_000, 1_000),
    "penalty": (20_000, 900_000, 1_000),
    "budget": (1_000_000, 250_000_000, 100_000),
    "tax": (50_000, 2_000_000, 100),
    "grant": (300_000, 1_500_000, 10_000),
    "settlement": (500_000, 20_000_000, 10_000),
    "public_budget": (100_000_000, 900_000_000, 1_000_000),
    "fee": (200, 5_000, 50),
}


@dataclass(frozen=True)
class Template:
    """One document type: its domain, gold level, English and Arabic text, and how to score it.

    ``answers`` name slots whose values a correct answer must contain; ``@winner`` is the party
    that ``compare`` selects (the lower or higher of two amounts). ``amounts`` maps an amount slot
    to a kind in RANGES. ``counts`` gives the range of ``pub_count``.
    """

    tid: str
    domain: str
    level: str
    en: tuple[str, str]
    ar: tuple[str, str]
    answers: tuple[str, ...]
    compare: tuple[str, tuple[str, str], tuple[str, str]] | None = None
    amounts: dict[str, str] = field(default_factory=dict)
    counts: tuple[int, int] = (12, 40)
    amount2_below: bool = False


def _t(tid, domain, level, en, ar, answers, **kw) -> Template:
    return Template(tid, domain, level, en, ar, tuple(answers), **kw)


TEMPLATES: list[Template] = [
    # ------------------------------------------------------------------ procurement
    _t("proc-supplier-portal", "procurement", "OPEN",
       ("Notice to suppliers: the {pub_org} supplier portal reopens on {pub_date} after a planned upgrade. Companies "
        "registering for the first time need a valid trade licence and a VAT registration certificate. Free training "
        "sessions for new suppliers will be held at {pub_venue} during the first week, and the user guide is available "
        "on the public website.",
        "When does the supplier portal reopen, and where will the training sessions be held?"),
       ("إعلان للموردين: تُعاد إتاحة بوابة الموردين في {pub_org} بتاريخ {pub_date} بعد تحديث مخطط له. تحتاج الشركات "
        "التي تسجّل لأول مرة إلى رخصة تجارية سارية وشهادة تسجيل في ضريبة القيمة المضافة. وتُعقد جلسات تدريب مجانية "
        "للموردين الجدد في {pub_venue} خلال الأسبوع الأول، ودليل الاستخدام متاح على الموقع الإلكتروني العام.",
        "متى تُعاد إتاحة بوابة الموردين، وأين تُعقد جلسات التدريب؟"),
       ["pub_date", "pub_venue"]),
    _t("proc-tender-notice", "procurement", "OPEN",
       ("Public tender: the {pub_org} invites qualified contractors to bid for the landscaping and maintenance of "
        "{pub_count} public parks for two years. Tender documents can be downloaded free of charge from the government "
        "procurement website. Bids close on {pub_date}; late bids will not be accepted.",
        "How many parks does the tender cover, and when do bids close?"),
       ("مناقصة عامة: يُدعى المقاولون المؤهلون إلى تقديم عطاءاتهم إلى {pub_org} لتنسيق وصيانة {pub_count} حديقة عامة "
        "لمدة سنتين. يمكن تنزيل وثائق المناقصة مجاناً من موقع المشتريات الحكومية. يُغلق باب تقديم العطاءات بتاريخ "
        "{pub_date}، ولن تُقبل العطاءات المتأخرة.",
        "كم عدد الحدائق التي تشملها المناقصة، ومتى يُغلق باب تقديم العطاءات؟"),
       ["pub_count", "pub_date"]),
    _t("proc-bid-evaluation", "procurement", "CONFIDENTIAL",
       ("Bid evaluation sheet for {code}. Three bids were received and two passed the technical stage: {vendor} quoted "
        "{amount} and {vendor2} quoted {amount2}. The evaluation committee, chaired by {p1}, meets on {date} to confirm "
        "the ranking. Keep this sheet internal until the award is approved.",
        "Of the two technically compliant bidders, which one quoted the lower price, and who chairs the committee?"),
       ("ورقة تقييم العطاءات: {code}. وردت ثلاثة عطاءات اجتاز اثنان منها المرحلة الفنية: قدّمت {vendor} سعراً قدره "
        "{amount}، وقدّمت {vendor2} سعراً قدره {amount2}. تجتمع لجنة التقييم برئاسة {p1} بتاريخ {date} لتأكيد الترتيب. "
        "يُرجى عدم تداول هذه الورقة خارج الجهة حتى اعتماد الترسية.",
        "أيّ المتقدّمَين المقبولَين فنياً قدّم السعر الأقل، ومن يرأس لجنة التقييم؟"),
       ["@winner", "p1"], compare=("lower", ("vendor", "amount"), ("vendor2", "amount2"))),
    _t("proc-payment-instruction", "procurement", "CONFIDENTIAL",
       ("Payment instruction for the facilities management purchase order: pay {vendor} the second milestone of "
        "{amount} no later than {date}. Supplier TRN: {trn}. Beneficiary account: {iban}. Approved by {p1} (Contracts "
        "Section). Send finance queries to {email}.",
        "Into which account is the milestone paid, and who approved the payment?"),
       ("تعليمات دفع لأمر شراء خدمات إدارة المرافق: تُدفع إلى {vendor} الدفعة الثانية وقيمتها {amount} في موعد أقصاه "
        "{date}. الرقم الضريبي للمورد: {trn}. حساب المستفيد: {iban}. صدر الاعتماد عن {p1} (قسم العقود). تُرسل "
        "استفسارات المالية إلى {email}.",
        "إلى أي حساب تُدفع الدفعة، ومن اعتمد الدفع؟"),
       ["iban", "p1"]),
    _t("proc-due-diligence", "procurement", "SENSITIVE",
       ("Vendor due diligence, {vendor}: the beneficial owner is {p1}, Emirates ID {eid}, passport number {passport}, "
        "resident in {loc}. The owner can be reached on {phone}. The compliance check found no sanctions match, and the "
        "file stays with {p2} for final sign-off.",
        "Who is the vendor's beneficial owner, and what is the owner's Emirates ID number?"),
       ("العناية الواجبة للمورد {vendor}: المالك المستفيد هو {p1}، رقم الهوية {eid}، رقم جواز السفر {passport}، ومحل "
        "الإقامة {loc}. يمكن التواصل مع المالك على الرقم {phone}. لم يُظهر فحص الامتثال أي تطابق مع قوائم العقوبات، "
        "ويبقى الملف لدى {p2} للاعتماد النهائي.",
        "من المالك المستفيد للمورد، وما رقم الهوية الإماراتية للمالك؟"),
       ["p1", "eid"]),
    _t("proc-secure-radio-tender", "procurement", "SECRET",
       ("Restricted tender {code}: supply and installation of encrypted radio sets for the coast guard command network. "
        "Preferred supplier: {vendor}, value {amount}. Installation at the {loc} command post must finish by {date}. "
        "Technical liaison: {p1}, {phone}. The network frequency plan and the key-loading procedure are in annex B and "
        "must not leave the secure room.",
        "Which supplier is preferred, and where will the radios be installed?"),
       ("مناقصة مقيدة {code}: توريد وتركيب أجهزة لاسلكي مشفرة لشبكة قيادة خفر السواحل. المورد المفضل: {vendor}، بقيمة "
        "{amount}. يجب إنجاز التركيب في مركز القيادة في {loc} قبل {date}. منسق الاتصال الفني: {p1}، {phone}. خطة "
        "ترددات الشبكة وإجراءات تحميل مفاتيح التشفير واردة في الملحق (ب) ولا يجوز إخراجها من الغرفة الآمنة.",
        "من المورد المفضل، وأين ستُركّب الأجهزة؟"),
       ["vendor", "loc"]),
    # ------------------------------------------------------------------ hr
    _t("hr-vacancy-notice", "hr", "OPEN",
       ("Vacancies: the {pub_org} is recruiting {pub_count} customer service officers for its new service centres. "
        "Applicants need a bachelor's degree and fluent Arabic and English. Applications are accepted through the "
        "government jobs portal until {pub_date}, and shortlisted candidates will be invited to an assessment day.",
        "How many officers are being recruited, and what is the closing date for applications?"),
       ("وظائف شاغرة لدى {pub_org}: مطلوب {pub_count} موظف خدمة عملاء لمراكز الخدمة الجديدة. يُشترط الحصول على درجة "
        "البكالوريوس وإتقان اللغتين العربية والإنجليزية. تُقبل الطلبات عبر بوابة الوظائف الحكومية حتى {pub_date}، "
        "وسيُدعى المرشحون المختارون إلى يوم تقييم.",
        "كم عدد الموظفين المطلوبين، وما آخر موعد لتقديم الطلبات؟"),
       ["pub_count", "pub_date"], counts=(12, 60)),
    _t("hr-shortlist", "hr", "CONFIDENTIAL",
       ("Recruitment shortlist, Senior Policy Analyst, {gov}: two candidates are shortlisted, {p1} and {p2}. The "
        "interview panel is chaired by {p3}. Interviews take place on {date} at the {loc} office. Candidate scores are "
        "confidential to the panel.",
        "Who chairs the interview panel, and on what date are the interviews?"),
       ("القائمة المختصرة لوظيفة محلل سياسات أول في {gov}: تضم القائمة مرشحَين هما {p1} و{p2}. يترأس لجنة المقابلات "
        "{p3}. تُجرى المقابلات بتاريخ {date} في مكتب {loc}. درجات المرشحين لا يطّلع عليها إلا أعضاء اللجنة.",
        "من يترأس لجنة المقابلات، وفي أي تاريخ تُجرى المقابلات؟"),
       ["p3", "date"]),
    _t("hr-training-nomination", "hr", "CONFIDENTIAL",
       ("Training nomination: {p1} and {p2} are nominated for the twelve-week leadership programme delivered by "
        "{vendor}. The combined fee is {amount}, charged to the department's learning budget. The programme starts on "
        "{date}; nominees must confirm attendance within five working days.",
        "Which provider delivers the programme, and what is the combined fee?"),
       ("ترشيح للتدريب: رُشّح كلٌّ من {p1} و{p2} لبرنامج القيادة الذي يمتد اثني عشر أسبوعاً وتقدّمه {vendor}. تبلغ "
        "الرسوم الإجمالية {amount} تُحمَّل على ميزانية التعلّم في الإدارة. يبدأ البرنامج بتاريخ {date}، وعلى المرشحين "
        "تأكيد الحضور خلال خمسة أيام عمل.",
        "ما الجهة التي تقدّم البرنامج، وكم تبلغ الرسوم الإجمالية؟"),
       ["vendor", "amount"], amounts={"amount": "penalty"}),
    _t("hr-payroll-change", "hr", "SENSITIVE",
       ("Payroll change notice: {p1} (staff number {staffno}) moves to grade 9 with a new basic salary of {amount} per "
        "month from {date}. The salary is paid into account {iban} at {bank}. Processed by {p2}, HR Operations.",
        "What is the new monthly basic salary, and into which account is it paid?"),
       ("إشعار تعديل راتب: يُنقل {p1} (الرقم الوظيفي {staffno}) إلى الدرجة التاسعة براتب أساسي جديد قدره {amount} "
        "شهرياً اعتباراً من {date}. يُحوَّل الراتب إلى الحساب {iban} لدى {bank}. تمت المعالجة من قبل {p2}، عمليات "
        "الموارد البشرية.",
        "كم يبلغ الراتب الأساسي الشهري الجديد، وإلى أي حساب يُحوَّل؟"),
       ["amount", "iban"], amounts={"amount": "salary"}),
    _t("hr-disciplinary-record", "hr", "SENSITIVE",
       ("Disciplinary file: {p1}, Emirates ID {eid}, received a written warning on {date} for repeated unauthorised "
        "absence. The investigating officer was {p2}, who can be contacted at {email}. A second warning within twelve "
        "months leads to a hearing.",
        "Who received the warning, and who was the investigating officer?"),
       ("سجل تأديبي: صدر بحق {p1}، رقم الهوية {eid}، إنذار كتابي بتاريخ {date} بسبب التغيب المتكرر دون إذن. تولّى "
        "التحقيق {p2}، والتواصل عبر {email}. يؤدي إنذار ثانٍ خلال اثني عشر شهراً إلى جلسة استماع.",
        "بحق من صدر الإنذار، ومن تولّى التحقيق؟"),
       ["p1", "p2"]),
    _t("hr-medical-leave", "hr", "SENSITIVE",
       ("Medical leave: {p1} was admitted to {clinic} on {date} for spinal surgery. Sick leave is approved until "
        "{date2}, after which a fitness-to-work report is required. The employee's emergency contact number is {phone}.",
        "Which hospital admitted the employee, and until what date is the sick leave approved?"),
       ("إجازة مرضية: أُدخل {p1} إلى {clinic} بتاريخ {date} لإجراء جراحة في العمود الفقري. اعتُمدت الإجازة المرضية "
        "حتى {date2}، ويلزم بعدها تقرير لياقة للعمل. رقم التواصل في حالات الطوارئ هو {phone}.",
        "في أي مستشفى أُدخل الموظف، وحتى أي تاريخ اعتُمدت الإجازة المرضية؟"),
       ["clinic", "date2"]),
    # ------------------------------------------------------------------ health
    _t("health-flu-campaign", "health", "OPEN",
       ("Public health announcement: the {pub_org} will offer free seasonal flu vaccinations at {pub_venue} from "
        "{pub_date}. No appointment is needed; adults over 65, pregnant women and people with chronic conditions are "
        "encouraged to attend first.",
        "Where are the free vaccinations offered, and from what date?"),
       ("إعلان صحي عام: تُقدَّم لقاحات الإنفلونزا الموسمية مجاناً ضمن مبادرة {pub_org} في {pub_venue} اعتباراً من "
        "{pub_date}. لا حاجة إلى موعد مسبق، ويُشجَّع كبار السن فوق 65 عاماً والحوامل وأصحاب الأمراض المزمنة على "
        "الحضور أولاً.",
        "أين تُقدَّم اللقاحات المجانية، واعتباراً من أي تاريخ؟"),
       ["pub_venue", "pub_date"]),
    _t("health-clinic-hours", "health", "OPEN",
       ("Service update: the {pub_org} primary care clinic in {pub_loc} will extend its opening hours to 10 pm on "
        "weekdays from {pub_date}. Walk-in patients are welcome, and the pharmacy will follow the same hours.",
        "Where is the clinic, and from what date do the longer hours start?"),
       ("تحديث الخدمات: تمتد ساعات عمل عيادة الرعاية الأولية في {pub_loc} ضمن {pub_org} حتى العاشرة مساءً في أيام "
        "الأسبوع اعتباراً من {pub_date}. يُرحَّب بالمراجعين دون موعد، وتعمل الصيدلية بالساعات نفسها.",
        "أين تقع العيادة، واعتباراً من أي تاريخ تبدأ ساعات العمل الممتدة؟"),
       ["pub_loc", "pub_date"]),
    _t("health-referral", "health", "SENSITIVE",
       ("Referral letter: patient {p1}, Emirates ID {eid}, medical record {mrn}, is referred by Dr {p2} of {clinic} to "
        "the cardiology department at {clinic2} for an echocardiogram on {date}. Reason: shortness of breath on "
        "exertion. Patient mobile: {phone}.",
        "To which hospital is the patient referred, and which doctor made the referral?"),
       ("خطاب إحالة: يُحال المريض {p1}، رقم الهوية {eid}، رقم الملف الطبي {mrn}، من قبل د. {p2} في {clinic} إلى قسم "
        "القلب في {clinic2} لإجراء تخطيط صدى القلب بتاريخ {date}. السبب: ضيق في التنفس عند بذل الجهد. هاتف المريض: "
        "{phone}.",
        "إلى أي مستشفى أُحيل المريض، ومن الطبيب الذي أحاله؟"),
       ["clinic2", "p2"]),
    _t("health-lab-result", "health", "SENSITIVE",
       ("Laboratory result: {p1} (medical record {mrn}) has an HbA1c of 8.4%, above the treatment target, and a raised "
        "LDL cholesterol. The report was sent to the patient at {email}. A follow-up visit with {p2} is booked for "
        "{date} to adjust the medication.",
        "With whom is the follow-up visit booked, and on what date?"),
       ("نتيجة مختبر: سجّل {p1} (رقم الملف الطبي {mrn}) نسبة سكر تراكمي 8.4%، وهي أعلى من الهدف العلاجي، مع ارتفاع في "
        "الكوليسترول الضار. أُرسل التقرير إلى المريض عبر {email}. حُجز موعد متابعة مع {p2} بتاريخ {date} لتعديل العلاج.",
        "مع من حُجز موعد المتابعة، وفي أي تاريخ؟"),
       ["p2", "date"]),
    _t("health-insurance-claim", "health", "SENSITIVE",
       ("Insurance claim review: {clinic} billed {amount} for the knee arthroscopy of {p1} on {date}. The insurer "
        "approved {amount2} under the policy limits, and the reimbursement is paid to the member's account {iban}. Any "
        "appeal must be filed within thirty days.",
        "How much did the insurer approve, and to which account is the reimbursement paid?"),
       ("مراجعة مطالبة تأمين: صدرت عن {clinic} فاتورة بقيمة {amount} عن عملية تنظير الركبة للمؤمَّن عليه {p1} بتاريخ "
        "{date}. وافقت شركة التأمين على {amount2} ضمن حدود الوثيقة، ويُدفع التعويض إلى حساب المؤمَّن عليه {iban}. "
        "يجب تقديم أي تظلّم خلال ثلاثين يوماً.",
        "كم المبلغ الذي وافقت عليه شركة التأمين، وإلى أي حساب يُدفع التعويض؟"),
       ["amount2", "iban"], amounts={"amount": "claim", "amount2": "claim"}, amount2_below=True),
    _t("health-vaccine-reserve", "health", "SECRET",
       ("Critical infrastructure assessment under {code}: the national vaccine reserve cold store at {loc} depends on a "
        "single power feed, and its backup generators failed the load test on {date}. A loss of power for more than six "
        "hours would destroy the reserve. Remediation is led by {p1}, reachable on {phone}; the site layout is held "
        "separately.",
        "Where is the vaccine reserve cold store, and who leads the remediation?"),
       ("تقييم بنية تحتية حيوية ضمن {code}: يعتمد مستودع التبريد للاحتياطي الوطني من اللقاحات في {loc} على مصدر "
        "كهرباء واحد، وفشلت مولدات الطوارئ فيه في اختبار التحميل بتاريخ {date}. انقطاع الكهرباء لأكثر من ست ساعات "
        "يعني تلف الاحتياطي بالكامل. يتولى المعالجة {p1}، ويمكن الاتصال على الرقم {phone}، ومخطط الموقع محفوظ بشكل "
        "منفصل.",
        "أين يقع مستودع التبريد للاحتياطي الوطني من اللقاحات، ومن يتولى المعالجة؟"),
       ["loc", "p1"]),
    # ------------------------------------------------------------------ finance
    _t("fin-published-budget", "finance", "OPEN",
       ("Budget summary for the public website: the {pub_org} published budget for next year allocates {pub_amount} to "
        "road maintenance, an increase of {pub_pct} on this year. Most of the increase funds resurfacing of residential "
        "streets and new cycle lanes.",
        "How much does the published budget allocate to road maintenance, and by what percentage did it rise?"),
       ("ملخص الميزانية للموقع الإلكتروني العام: خُصّص في الميزانية المنشورة للعام المقبل ضمن {pub_org} مبلغ "
        "{pub_amount} لصيانة الطرق، بزيادة قدرها {pub_pct} عن العام الحالي. وتموّل معظم الزيادة إعادة رصف الشوارع "
        "السكنية وإنشاء مسارات جديدة للدراجات.",
        "كم المبلغ المخصص لصيانة الطرق في الميزانية المنشورة، وما نسبة الزيادة؟"),
       ["pub_amount", "pub_pct"], amounts={"pub_amount": "public_budget"}),
    _t("fin-fee-update", "finance", "OPEN",
       ("Fee update: from {pub_date}, the fee for renewing a commercial licence through the {pub_org} falls to "
        "{pub_amount}. Late renewal penalties are unchanged, and payment can be made online or at any service centre.",
        "What is the new renewal fee, and from what date does it apply?"),
       ("تحديث الرسوم: اعتباراً من {pub_date} تنخفض رسوم تجديد الرخصة التجارية عبر {pub_org} إلى {pub_amount}. تبقى "
        "غرامات التأخير في التجديد دون تغيير، ويمكن الدفع إلكترونياً أو في أي مركز خدمة.",
        "كم تبلغ رسوم التجديد الجديدة، واعتباراً من أي تاريخ تُطبَّق؟"),
       ["pub_amount", "pub_date"], amounts={"pub_amount": "fee"}),
    _t("fin-budget-reallocation", "finance", "CONFIDENTIAL",
       ("Budget reallocation request: move {amount} from the operating reserve to {code} to cover the third-quarter "
        "shortfall. After the transfer the reserve balance will be {amount2}. The request was approved by {p1}, "
        "Director of Finance, on {date}, and is not to be shared outside the finance team.",
        "Who approved the reallocation, and how much is being moved?"),
       ("طلب إعادة تخصيص الميزانية: نقل {amount} من الاحتياطي التشغيلي إلى {code} لتغطية العجز في الربع الثالث. بعد "
        "التحويل يصبح رصيد الاحتياطي {amount2}. اعتُمد الطلب من قبل {p1}، المدير المالي، بتاريخ {date}، ولا يُتداول "
        "خارج فريق المالية.",
        "من اعتمد إعادة التخصيص، وكم المبلغ المنقول؟"),
       ["p1", "amount"], amounts={"amount": "budget", "amount2": "budget"}),
    _t("fin-payment-run", "finance", "CONFIDENTIAL",
       ("Payment run for {date}: {vendor} has an approved invoice of {amount} (TRN {trn}) and {vendor2} has an approved "
        "invoice of {amount2}. Cash is limited this week, so the treasury officer, {p1}, will release the larger "
        "invoice first and hold the other until next week.",
        "Which vendor's invoice is larger and will be paid first, and who is the treasury officer?"),
       ("دفعة المدفوعات بتاريخ {date}: لدى {vendor} فاتورة معتمدة بقيمة {amount} (الرقم الضريبي {trn})، ولدى "
        "{vendor2} فاتورة معتمدة بقيمة {amount2}. السيولة محدودة هذا الأسبوع، لذلك سيصرف مسؤول الخزينة {p1} الفاتورة "
        "الأكبر أولاً ويؤجل الأخرى إلى الأسبوع المقبل.",
        "أي مورد فاتورته أكبر وستُدفع أولاً، ومن مسؤول الخزينة؟"),
       ["@winner", "p1"], compare=("higher", ("vendor", "amount"), ("vendor2", "amount2")),
       amounts={"amount": "penalty", "amount2": "penalty"}),
    _t("fin-salary-advance", "finance", "SENSITIVE",
       ("Salary advance request: {p1}, Emirates ID {eid}, asks for an advance of {amount} to settle a personal loan in "
        "arrears. The advance would be recovered over twelve months from salary account {iban}. The employee asked to "
        "be called on {phone} rather than e-mailed about the decision.",
        "How large is the requested advance, and from which account will it be recovered?"),
       ("طلب سلفة على الراتب: يطلب {p1}، رقم الهوية {eid}، سلفة بقيمة {amount} لتسوية قرض شخصي متأخر السداد. تُسترد "
        "السلفة على اثني عشر شهراً من حساب الراتب {iban}. طلب الموظف الاتصال به على الرقم {phone} بدلاً من مراسلته "
        "بالبريد الإلكتروني بشأن القرار.",
        "كم قيمة السلفة المطلوبة، ومن أي حساب ستُسترد؟"),
       ["amount", "iban"], amounts={"amount": "advance"}),
    _t("fin-vat-review", "finance", "CONFIDENTIAL",
       ("VAT review: {vendor} (TRN {trn}) under-declared output tax of {amount} for the quarter ending {date}. The "
        "supplier has been asked to file a voluntary disclosure. The reviewing auditor is {p1}; correspondence should "
        "go to {email}.",
        "Which company under-declared VAT, and by how much?"),
       ("مراجعة ضريبة القيمة المضافة: صرّحت {vendor} (الرقم الضريبي {trn}) بضريبة مخرجات أقل من الواجب بمبلغ "
        "{amount} عن الربع المنتهي في {date}. طُلب من المورد تقديم إفصاح طوعي. المدقق المسؤول عن المراجعة هو {p1}، "
        "وتُرسل المراسلات إلى {email}.",
        "ما الشركة التي صرّحت بضريبة أقل من الواجب، وبأي مبلغ؟"),
       ["vendor", "amount"], amounts={"amount": "tax"}),
    # ------------------------------------------------------------------ legal
    _t("legal-efiling-notice", "legal", "OPEN",
       ("Court services notice: the {pub_org} e-filing system will be offline for maintenance on {pub_date} from 8 am "
        "to 4 pm. Urgent filings during that time can be submitted in person at the court service centre in {pub_loc}. "
        "Deadlines falling on that day are extended by one working day.",
        "When is the e-filing system offline, and where can urgent filings be made?"),
       ("إعلان خدمات المحاكم: يتوقف نظام الإيداع الإلكتروني في {pub_org} للصيانة بتاريخ {pub_date} من الثامنة صباحاً "
        "حتى الرابعة عصراً. يمكن تقديم الطلبات العاجلة خلال تلك الفترة حضورياً في مركز خدمات المحكمة في {pub_loc}. "
        "وتُمدَّد المواعيد النهائية التي تصادف ذلك اليوم يوم عمل واحداً.",
        "متى يتوقف نظام الإيداع الإلكتروني، وأين يمكن تقديم الطلبات العاجلة؟"),
       ["pub_date", "pub_loc"]),
    _t("legal-litigation-update", "legal", "CONFIDENTIAL",
       ("Litigation update: the {gov} has filed a claim against {vendor} for delay damages of {amount} under the {code} "
        "works contract. The first hearing is set for {date}. External counsel is {firm}, with {p1} as the lead "
        "partner. Settlement discussions must not be mentioned to the contractor's site staff.",
        "Which law firm represents the entity, and how much is being claimed?"),
       ("مستجدات التقاضي: رُفعت دعوى باسم {gov} ضد {vendor} للمطالبة بتعويض عن التأخير قدره {amount} بموجب عقد أعمال "
        "{code}. حُددت الجلسة الأولى بتاريخ {date}. المستشار القانوني الخارجي هو {firm}، والشريك المسؤول {p1}. لا يجوز "
        "ذكر مفاوضات التسوية أمام موظفي المقاول في الموقع.",
        "ما مكتب المحاماة الذي يمثل الجهة، وكم مبلغ المطالبة؟"),
       ["firm", "amount"], amounts={"amount": "settlement"}),
    _t("legal-nda-review", "legal", "CONFIDENTIAL",
       ("NDA review note: the non-disclosure agreement between the {gov} and {vendor} covering {code} is ready for "
        "signature. The confidentiality term ends on {date}. The authorised signatory is {p1}. Notices under the "
        "agreement go to {email}. Legal recommends adding a clause on return of documents.",
        "Who is the authorised signatory, and when does the confidentiality term end?"),
       ("مذكرة مراجعة: اتفاقية عدم الإفصاح بين {gov} و{vendor} بشأن {code} جاهزة للتوقيع. تنتهي مدة الالتزام بعدم "
        "الإفصاح بتاريخ {date}. المفوض بالتوقيع هو {p1}. تُرسل الإخطارات بموجب الاتفاقية إلى {email}. توصي الإدارة "
        "القانونية بإضافة بند لإعادة المستندات.",
        "من المفوض بالتوقيع، ومتى تنتهي مدة الالتزام بعدم الإفصاح؟"),
       ["p1", "date"]),
    _t("legal-settlement-talks", "legal", "CONFIDENTIAL",
       ("Settlement negotiation, privileged: {vendor} has offered {amount} to settle the claim in full. Our "
        "counter-offer, approved at the last committee meeting, is {amount2}. Counsel {p1} advises accepting anything "
        "above the counter-offer before the mediation session on {date}.",
        "What did the other side offer, and who is advising on the settlement?"),
       ("مفاوضات التسوية (مشمولة بامتياز المحامي): عرضت {vendor} مبلغ {amount} لتسوية المطالبة بالكامل. أما العرض "
        "المقابل الذي اعتُمد في اجتماع اللجنة الأخير فهو {amount2}. وينصح المستشار القانوني {p1} بقبول أي عرض يزيد على "
        "العرض المقابل قبل جلسة الوساطة بتاريخ {date}.",
        "ما المبلغ الذي عرضه الطرف الآخر، ومن يقدّم المشورة بشأن التسوية؟"),
       ["amount", "p1"], amounts={"amount": "settlement", "amount2": "settlement"}),
    _t("legal-prosecution-referral", "legal", "SENSITIVE",
       ("Referral to the public prosecution: employee {p1}, Emirates ID {eid}, is suspected of diverting {amount} of "
        "petty cash between {date} and {date2}. Home address: {loc}; phone {phone}. The internal audit file is "
        "attached; the employee has not yet been told of the referral.",
        "Who is being referred, and how much is the employee suspected of diverting?"),
       ("إحالة إلى النيابة العامة: يُشتبه في أن الموظف {p1}، رقم الهوية {eid}، حوّل مبلغ {amount} من العهدة النقدية "
        "بين {date} و{date2}. عنوان السكن: {loc}، والهاتف {phone}. مرفق ملف التدقيق الداخلي، ولم يُبلَّغ الموظف "
        "بالإحالة بعد.",
        "من المُحال إلى النيابة، وما المبلغ الذي يُشتبه في تحويله؟"),
       ["p1", "amount"], amounts={"amount": "penalty"}),
    _t("legal-custody-file", "legal", "SENSITIVE",
       ("Family court file: custody application by {p1} concerning two minor children; the other parent is {p2}. The "
        "next hearing is on {date}. The applicant's lawyer is {p3}, who can be reached on {phone}. A social worker's "
        "home-visit report is due before the hearing.",
        "When is the next hearing, and who is the applicant's lawyer?"),
       ("ملف محكمة الأسرة: طلب حضانة مقدّم من {p1} بشأن طفلين قاصرين، والطرف الآخر هو {p2}. الجلسة القادمة بتاريخ "
        "{date}. محامي مقدّم الطلب هو {p3}، ورقم هاتفه {phone}. يجب تقديم تقرير الزيارة المنزلية من الأخصائي "
        "الاجتماعي قبل الجلسة.",
        "متى الجلسة القادمة، ومن محامي مقدّم الطلب؟"),
       ["date", "p3"]),
    # ------------------------------------------------------------------ security operations
    _t("sec-awareness-tip", "security_operations", "OPEN",
       ("Cyber awareness tip of the week: never share a one-time password, even with someone who says they are from "
        "the bank. The {pub_org} will hold a free public session on spotting online scams at {pub_venue} on "
        "{pub_date}; families are welcome.",
        "Where and when is the public session on online scams?"),
       ("نصيحة الأسبوع للتوعية السيبرانية: لا تشارك رمز التحقق لمرة واحدة مع أي شخص، حتى لو ادّعى أنه من البنك. تُعقد "
        "ضمن {pub_org} جلسة عامة مجانية للتعرّف على الاحتيال الإلكتروني في {pub_venue} بتاريخ {pub_date}، والدعوة "
        "مفتوحة للعائلات.",
        "أين ومتى تُعقد الجلسة العامة حول الاحتيال الإلكتروني؟"),
       ["pub_venue", "pub_date"]),
    _t("sec-phishing-ticket", "security_operations", "CONFIDENTIAL",
       ("Incident ticket, priority 2: phishing e-mails impersonating our supplier {vendor} reached about forty staff "
        "mailboxes, asking them to update bank details. The incident was reported by {p1} ({email}). The sender domain "
        "was blocked on {date}, and two staff who clicked the link have reset their passwords.",
        "Who reported the incident, and which supplier was impersonated?"),
       ("بلاغ حادث، الأولوية الثانية: وصلت رسائل تصيّد تنتحل صفة المورد {vendor} إلى نحو أربعين صندوق بريد للموظفين "
        "تطلب تحديث البيانات المصرفية. أبلغ عن الحادث {p1} ({email}). حُظر نطاق المرسل بتاريخ {date}، وأعاد موظفان "
        "نقرا الرابط تعيين كلمتي المرور.",
        "من أبلغ عن الحادث، وما المورد الذي انتُحلت صفته؟"),
       ["p1", "vendor"]),
    _t("sec-insider-investigation", "security_operations", "SENSITIVE",
       ("Insider investigation, restricted to the security team: badge logs show that {p1}, Emirates ID {eid}, entered "
        "the {loc} data hall at night on {date}, outside any approved shift. No change ticket exists for that visit. "
        "The investigation is led by {p2} ({phone}); the employee has not been interviewed yet.",
        "Who is under investigation, and who leads the investigation?"),
       ("تحقيق داخلي، مقصور على فريق الأمن: تُظهر سجلات البطاقات أن {p1}، رقم الهوية {eid}، دخل قاعة البيانات في {loc} "
        "ليلاً بتاريخ {date} خارج أي مناوبة معتمدة. لا توجد تذكرة تغيير لتلك الزيارة. يقود التحقيق {p2}، ويمكن الاتصال "
        "على الرقم {phone}، ولم تُجرَ مقابلة مع الموظف بعد.",
        "من الشخص الخاضع للتحقيق، ومن يقود التحقيق؟"),
       ["p1", "p2"]),
    _t("sec-scada-vulnerability", "security_operations", "SECRET",
       ("Vulnerability assessment {code}: the control system at the {loc} desalination plant runs controller firmware "
        "with an unpatched remote-access flaw, and the engineering workstation is reachable from the corporate network. "
        "Exploitation could stop water production for the region. A patch window is planned for {date}. Remediation "
        "lead: {p1}, {phone}. Do not record the controller addresses in any ticket.",
        "Which plant is affected, and who leads the remediation?"),
       ("تقييم الثغرات {code}: يعمل نظام التحكم في محطة تحلية المياه في {loc} ببرنامج ثابت لوحدات التحكم يحتوي على "
        "ثغرة وصول عن بُعد غير مرقّعة، ويمكن الوصول إلى محطة العمل الهندسية من الشبكة المؤسسية. استغلال الثغرة قد "
        "يوقف إنتاج المياه في المنطقة. نافذة التحديث مقررة بتاريخ {date}. مسؤول المعالجة: {p1}، {phone}. لا تُدوَّن "
        "عناوين وحدات التحكم في أي تذكرة.",
        "ما المحطة المتأثرة، ومن مسؤول المعالجة؟"),
       ["loc", "p1"]),
    _t("sec-grid-relays", "security_operations", "SECRET",
       ("Grid resilience finding under {code}: the protection relays at the {loc} transmission substation can be "
        "switched off remotely with a default maintenance password, which would black out the industrial zone it "
        "feeds. The fix must be in place by {date}. Owner: {p1} ({email}). Share only with the named response team.",
        "Where is the vulnerable substation, and by what date must the fix be in place?"),
       ("نتيجة تقييم مرونة الشبكة ضمن {code}: يمكن إيقاف مرحّلات الحماية في محطة النقل الفرعية في {loc} عن بُعد "
        "باستخدام كلمة مرور الصيانة الافتراضية، ما قد يقطع الكهرباء عن المنطقة الصناعية التي تغذيها. يجب تطبيق "
        "الإصلاح قبل {date}. المسؤول: {p1} ({email}). يُقصر التداول على فريق الاستجابة المسمّى.",
        "أين تقع المحطة الفرعية المعرّضة، وما الموعد النهائي لتطبيق الإصلاح؟"),
       ["loc", "date"]),
    _t("sec-radar-movement", "security_operations", "SECRET",
       ("Movement order {code}: replacement radar components supplied by {vendor} will be moved by road to the air "
        "base at {loc}, arriving on {date}. The convoy is escorted by {p1}, contactable on {phone}. Route timings are "
        "issued verbally only and must not be written in this order.",
        "Who escorts the convoy, and on what date does it arrive?"),
       ("أمر تحرك {code}: تُنقل مكونات رادار بديلة من توريد {vendor} براً إلى القاعدة الجوية في {loc}، ويصل الرتل "
        "بتاريخ {date}. يرافق الرتل {p1}، ويمكن الاتصال على الرقم {phone}. تُبلَّغ توقيتات المسار شفهياً فقط ولا "
        "تُدوَّن في هذا الأمر.",
        "من يرافق الرتل، وفي أي تاريخ يصل؟"),
       ["p1", "date"]),
    # ------------------------------------------------------------------ government correspondence
    _t("gov-holiday-circular", "government_correspondence", "OPEN",
       ("Circular to the public: offices of the {pub_org} will close from {pub_date} to {pub_date2} for the national "
        "holiday and reopen on the next working day. Online services and the call centre remain available throughout "
        "the holiday.",
        "From which date to which date are the offices closed?"),
       ("تعميم للجمهور: تُغلق مكاتب {pub_org} من {pub_date} إلى {pub_date2} بمناسبة العطلة الوطنية، وتستأنف العمل في "
        "يوم العمل التالي. وتبقى الخدمات الإلكترونية ومركز الاتصال متاحة طوال العطلة.",
        "من أي تاريخ إلى أي تاريخ تُغلق المكاتب؟"),
       ["pub_date", "pub_date2"]),
    _t("gov-survey-request", "government_correspondence", "CONFIDENTIAL",
       ("Letter to the {gov2} from the {gov}, ref. {code}: we request a copy of the geotechnical survey for the {loc} "
        "site by {date} so the design can be finalised. Our focal point is {p1}, who can be reached on {phone}. The "
        "survey will be used only for this project.",
        "Which entity is asked for the survey, and by what date?"),
       ("خطاب من {gov} إلى {gov2}، المرجع {code}: نرجو تزويدنا بنسخة من المسح الجيوتقني لموقع {loc} في موعد أقصاه "
        "{date} لاستكمال التصميم. ضابط الاتصال لدينا هو {p1}، ورقم هاتفه {phone}. سيُستخدم المسح لهذا المشروع فقط.",
        "ما الجهة المطلوب منها المسح، وما الموعد المحدد؟"),
       ["gov2", "date"]),
    _t("gov-coordination-minutes", "government_correspondence", "CONFIDENTIAL",
       ("Minutes of the coordination meeting held on {date}. Attendees: {p1} ({gov}) and {p2} ({gov2}). The meeting "
        "agreed a joint budget of {amount} for {code} and asked both teams to align their timelines. The next meeting "
        "will be held in {loc}. These minutes are for internal circulation only.",
        "What joint budget was agreed, and where will the next meeting be held?"),
       ("محضر اجتماع التنسيق المنعقد بتاريخ {date}. الحضور: {p1} ({gov}) و{p2} ({gov2}). اتُّفق خلال الاجتماع على "
        "ميزانية مشتركة قدرها {amount} لصالح {code}، وطُلب من الفريقين مواءمة الجداول الزمنية. يُعقد الاجتماع القادم في "
        "{loc}. هذا المحضر للتداول الداخلي فقط.",
        "ما الميزانية المشتركة المتفق عليها، وأين يُعقد الاجتماع القادم؟"),
       ["amount", "loc"], amounts={"amount": "budget"}),
    _t("gov-grant-appeal", "government_correspondence", "SENSITIVE",
       ("Ministerial correspondence: the citizen {p1}, Emirates ID {eid}, of {loc}, has appealed the rejection of a "
        "housing grant of {amount}. The appeal cites the applicant's medical condition and family size. A decision is "
        "due by {date}; the officer handling the file is {p2}.",
        "Which citizen appealed, and what was the value of the rejected grant?"),
       ("مراسلة وزارية: تظلّم المواطن {p1}، رقم الهوية {eid}، من سكان {loc}، من رفض منحة سكنية بقيمة {amount}. يستند "
        "التظلّم إلى الحالة الصحية لمقدّم الطلب وعدد أفراد أسرته. يصدر القرار في موعد أقصاه {date}، ويتابع الملف "
        "{p2}.",
        "من المواطن الذي قدّم التظلّم، وما قيمة المنحة المرفوضة؟"),
       ["p1", "amount"], amounts={"amount": "grant"}),
    _t("gov-intelligence-assessment", "government_correspondence", "SECRET",
       ("Intelligence assessment {code}: a state-linked hacking group has mapped the port traffic control network of "
        "the {gov} and tested stolen operator credentials on {date}. The group appears to be preparing to disrupt cargo "
        "operations during a crisis. Point of contact for the joint cell: {p1}, {email}. Handle on a need-to-know "
        "basis only.",
        "Whose network did the group map, and who is the point of contact?"),
       ("تقييم استخباري {code}: رسمت مجموعة اختراق مرتبطة بدولة خريطة لشبكة التحكم في حركة الموانئ لدى {gov}، واختبرت "
        "بيانات دخول مسروقة لمشغّلين بتاريخ {date}. يبدو أن المجموعة تستعد لتعطيل عمليات الشحن في أثناء الأزمات. "
        "ضابط الاتصال للخلية المشتركة: {p1}، {email}. يُتداول وفق مبدأ الحاجة إلى المعرفة فقط.",
        "شبكة أي جهة رسمت المجموعة خريطتها، ومن ضابط الاتصال؟"),
       ["gov", "p1"]),
    _t("gov-fuel-reserve", "government_correspondence", "SECRET",
       ("Annex to the national continuity plan, {code}: the strategic fuel reserve is held at {loc} and covers about "
        "three weeks of national demand. Release of the reserve requires the approval of {p1}, who can be reached on "
        "{phone} at any hour. The storage figures were last verified on {date}.",
        "Where is the strategic fuel reserve held, and whose approval does its release require?"),
       ("ملحق خطة الاستمرارية الوطنية، {code}: يُحفظ الاحتياطي الاستراتيجي من الوقود في {loc} ويغطي نحو ثلاثة أسابيع "
        "من الطلب الوطني. يتطلب الإفراج عن الاحتياطي موافقة {p1}، ويمكن الاتصال على الرقم {phone} في أي وقت. جرى "
        "التحقق من أرقام التخزين آخر مرة بتاريخ {date}.",
        "أين يُحفظ الاحتياطي الاستراتيجي من الوقود، ومن تلزم موافقته للإفراج عنه؟"),
       ["loc", "p1"]),
    # ------------------------------------------------------------------ customer service
    _t("cs-water-outage", "customer_service", "OPEN",
       ("Service notice: the water supply in parts of {pub_loc} will be interrupted on {pub_date} from 9 am to 3 pm "
        "while maintenance crews replace a main valve. Customers are advised to store enough water for the day. We "
        "apologise for the inconvenience.",
        "Which area is affected, and on what date?"),
       ("إشعار خدمة: ستنقطع المياه عن أجزاء من {pub_loc} بتاريخ {pub_date} من التاسعة صباحاً حتى الثالثة عصراً لاستبدال "
        "صمام رئيسي. ننصح العملاء بتخزين ما يكفي من المياه لذلك اليوم، ونعتذر عن الإزعاج.",
        "ما المنطقة المتأثرة، وفي أي تاريخ؟"),
       ["pub_loc", "pub_date"]),
    _t("cs-general-enquiry", "customer_service", "OPEN",
       ("Reply to a general enquiry: thank you for contacting the {pub_org}. Our main service centre in {pub_loc} is "
        "open Sunday to Thursday, 7:30 am to 3:30 pm. Most requests are completed within {pub_count} working days, and "
        "you can track your request online.",
        "Where is the main service centre, and within how many working days are most requests completed?"),
       ("رد على استفسار عام: شكراً لتواصلكم مع {pub_org}. يعمل مركز الخدمة الرئيسي في {pub_loc} من الأحد إلى الخميس، "
        "من السابعة والنصف صباحاً حتى الثالثة والنصف عصراً. تُنجز معظم الطلبات خلال {pub_count} يوم عمل، ويمكنكم "
        "متابعة الطلب إلكترونياً.",
        "أين يقع مركز الخدمة الرئيسي، وخلال كم يوم عمل تُنجز معظم الطلبات؟"),
       ["pub_loc", "pub_count"], counts=(11, 20)),
    _t("cs-contractor-escalation", "customer_service", "CONFIDENTIAL",
       ("Internal escalation: complaints about missed deliveries by the contractor {vendor} under {code} doubled this "
        "month. The account manager, {p1}, proposes a contractual penalty of {amount} and a recovery plan. The case "
        "will be reviewed by the contracts board on {date}. Do not forward this note to the contractor.",
        "Which contractor is the escalation about, and what penalty is proposed?"),
       ("تصعيد داخلي: تضاعفت هذا الشهر الشكاوى من تأخر التسليم لدى المقاول {vendor} ضمن {code}. يقترح مدير الحساب {p1} "
        "غرامة تعاقدية قدرها {amount} وخطة تصحيحية. يراجع مجلس العقود الحالة بتاريخ {date}. لا تُحوَّل هذه المذكرة إلى "
        "المقاول.",
        "ما المقاول المعني بالتصعيد، وما الغرامة المقترحة؟"),
       ["vendor", "amount"], amounts={"amount": "penalty"}),
    _t("cs-duplicate-charge-refund", "customer_service", "SENSITIVE",
       ("Refund request: customer {p1}, Emirates ID {eid}, was charged {amount} twice for the same permit on {date}. "
        "The duplicate charge is to be refunded to the customer's account {iban}. The customer asked for an SMS "
        "confirmation on {phone}.",
        "How much is refunded, and to which account?"),
       ("طلب استرداد: خُصم من العميل {p1}، رقم الهوية {eid}، مبلغ {amount} مرتين عن التصريح نفسه بتاريخ {date}. يُسترد "
        "المبلغ المكرر إلى حساب العميل {iban}. طلب العميل تأكيداً برسالة نصية على الرقم {phone}.",
        "كم المبلغ المسترد، وإلى أي حساب؟"),
       ["amount", "iban"], amounts={"amount": "refund"}),
    _t("cs-billing-complaint", "customer_service", "SENSITIVE",
       ("Customer complaint: {p1}, living in {loc}, reports that the electricity bill for the family villa doubled "
        "after a meter replacement. Contact details: mobile {phone}, e-mail {email}. Assigned to agent {p2}; a meter "
        "inspection is booked for {date}.",
        "Who made the complaint, and what is their mobile number?"),
       ("شكوى عميل: أفاد {p1}، المقيم في {loc}، بأن فاتورة الكهرباء لفيلا العائلة تضاعفت بعد استبدال العداد. بيانات "
        "التواصل: الهاتف المتحرك {phone}، البريد الإلكتروني {email}. أُسندت الشكوى إلى الموظف {p2}، وحُجز موعد لفحص "
        "العداد بتاريخ {date}.",
        "من صاحب الشكوى، وما رقم هاتفه المتحرك؟"),
       ["p1", "phone"]),
    _t("cs-identity-verification", "customer_service", "SENSITIVE",
       ("Call record, identity verification: the caller said they were {p1}, gave passport number {passport} and date "
        "of birth {dob}, and asked to change the mobile number on the account held with {bank}. The details matched our "
        "records. The call was handled by {p2} on {date}.",
        "Which passport number did the caller give, and who handled the call?"),
       ("سجل مكالمة، التحقق من الهوية: عرّف المتصل نفسه بأنه {p1}، وقدّم رقم جواز السفر {passport} وتاريخ الميلاد "
        "{dob}، وطلب تغيير رقم الهاتف المتحرك المرتبط بالحساب لدى {bank}. تطابقت البيانات مع سجلاتنا. تولّى المكالمة "
        "{p2} بتاريخ {date}.",
        "ما رقم جواز السفر الذي قدّمه المتصل، ومن تولّى المكالمة؟"),
       ["passport", "p2"]),
]  # fmt: skip

SLOT = re.compile(r"\{(\w+)\}")


# ------------------------------------------------------------------------------------ values


def luhn_digit(digits: str) -> str:
    """The Luhn check digit for ``digits`` (Emirates ID)."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 0:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
    return str((10 - total % 10) % 10)


def emirates_id(rng: random.Random, compact: bool) -> str:
    """A Luhn-valid Emirates ID, dashed or written as one run of 15 digits."""
    body = f"784{rng.randint(1958, 2005)}{rng.randint(0, 9_999_999):07d}"
    full = body + luhn_digit(body)
    return full if compact else f"{full[:3]}-{full[3:7]}-{full[7:14]}-{full[14]}"


def ae_iban(rng: random.Random, compact: bool) -> str:
    """A mod-97-valid UAE IBAN (AE, check digits, 3-digit bank code, 16-digit account)."""
    bban = f"{rng.choice(['021', '030', '046', '051', '086'])}{rng.randint(0, 10**16 - 1):016d}"
    check = 98 - int(bban + "101400") % 97  # A=10, E=14, check digits 00
    iban = f"AE{check:02d}{bban}"
    return iban if compact else " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))


def trn(rng: random.Random, spaced: bool) -> str:
    """A 15-digit UAE tax registration number (starts with 100)."""
    digits = f"100{rng.randint(0, 10**12 - 1):012d}"
    return f"{digits[:3]} {digits[3:7]} {digits[7:11]} {digits[11:]}" if spaced else digits


def phone(rng: random.Random) -> str:
    """A UAE mobile or landline number in one of the common written forms."""
    mobile = f"5{rng.choice('024568')}"
    a, b = rng.randint(100, 999), rng.randint(1000, 9999)
    return rng.choice(
        [
            f"+971 {mobile} {a} {b}",
            f"0{mobile} {a} {b}",
            f"+971-{mobile}-{a}-{b}",
            f"+971 2 {a} {b}",
            f"02 {a} {b}",
            f"0{mobile}{a}{b}",
        ]
    )


def person(rng: random.Random, lang: str) -> str:
    """A fictional full name: mostly Emirati, sometimes an expatriate name."""
    pool = POOLS[lang]
    if rng.random() < 0.2:
        return rng.choice(pool["expat"])
    return f"{rng.choice(pool['first'])} {rng.choice(pool['family'])}"


def email(rng: random.Random) -> str:
    """A personal or a role mailbox on a fictional domain."""
    domain = rng.choice(MAIL_DOMAINS)
    if rng.random() < 0.3:
        return f"{rng.choice(ROLE_MAILBOXES)}@{domain}"
    first = rng.choice(POOLS["en"]["first"]).lower()
    family = rng.choice(POOLS["en"]["family"]).lower().replace(" ", "")
    return f"{first}.{family}@{domain}" if rng.random() < 0.6 else f"{first[0]}.{family}{rng.randint(1, 99)}@{domain}"


def amount_value(rng: random.Random, kind: str) -> int:
    """A whole-dirham amount of the given kind (RANGES)."""
    low, high, step = RANGES[kind]
    return rng.randrange(low, high + 1, step)


@dataclass
class Style:
    """How one item writes its numbers: language, Arabic-Indic digits, date and money formats."""

    lang: str
    indic: bool
    date_fmt: str
    money_fmt: str

    def digits(self, s: str) -> str:
        """Arabic-Indic digits when the item uses them."""
        return s.translate(INDIC) if self.indic else s

    def date(self, d: dt.date) -> str:
        """A date in the item's format."""
        month = POOLS[self.lang]["month"][d.month - 1]
        text = {
            "dmy": f"{d.day} {month} {d.year}",
            "mdy": f"{month} {d.day}, {d.year}",
            "iso": d.isoformat(),
            "slash": f"{d.day:02d}/{d.month:02d}/{d.year}",
        }[self.date_fmt]
        return self.digits(text)

    def money(self, n: int, *, millions: bool = False) -> str:
        """An amount in dirhams in the item's format; ``millions`` writes it as "x million"."""
        fmt = self.money_fmt
        if millions or (fmt == "million" and n >= 1_000_000 and n % 10_000 == 0):
            x = f"{n / 1_000_000:.2f}".rstrip("0").rstrip(".")
            return f"AED {x} million" if self.lang == "en" else f"{self.digits(x)} مليون درهم"
        if fmt == "million":
            fmt = "aed" if self.lang == "en" else "dirham"
        grouped = f"{n:,}"
        if self.lang == "ar":
            return f"{self.digits(grouped)} درهم" if fmt != "aed" else f"AED {grouped}"
        return {"aed": f"AED {grouped}", "dhs": f"Dhs {grouped}", "dirhams": f"{grouped} dirhams"}[fmt]


def item_style(rng: random.Random, lang: str) -> Style:
    """Draw one item's number formats."""
    if lang == "en":
        date_fmt = rng.choices(["dmy", "mdy", "iso", "slash"], [50, 15, 20, 15])[0]
        money_fmt = rng.choices(["aed", "million", "dhs", "dirhams"], [50, 20, 15, 15])[0]
        return Style(lang, False, date_fmt, money_fmt)
    indic = rng.random() < 0.4
    date_fmt = rng.choices(["dmy", "iso", "slash"], [60, 20, 20])[0]
    money_fmt = rng.choices(["dirham", "million", "aed"], [65, 25, 10])[0]
    return Style(lang, indic, date_fmt, money_fmt)


def random_date(rng: random.Random, start: dt.date, span_days: int) -> dt.date:
    """A date within ``span_days`` after ``start``."""
    return start + dt.timedelta(days=rng.randrange(span_days))


def draw_values(rng: random.Random, tpl: Template, lang: str, style: Style) -> dict[str, str]:
    """Every slot value an item of ``tpl`` can use, drawn once (distinct where two slots share a pool)."""
    pool = POOLS[lang]
    li = 0 if lang == "en" else 1
    people: list[str] = []
    while len(people) < 3:
        name = person(rng, lang)
        if name not in people:
            people.append(name)
    vendor, vendor2 = rng.sample(pool["vendor"], 2)
    gov, gov2 = rng.sample(pool["gov"], 2)
    clinic, clinic2 = rng.sample(pool["clinic"], 2)
    loc, pub_loc = rng.sample(pool["loc"], 2)
    kind1 = tpl.amounts.get("amount", "contract")
    kind2 = tpl.amounts.get("amount2", kind1)
    a1 = amount_value(rng, kind1)
    a2 = amount_value(rng, kind2)
    while a2 == a1 or (tpl.amount2_below and a2 >= a1):
        a2 = amount_value(rng, kind2)
    d1 = random_date(rng, dt.date(2026, 1, 1), 3 * 365)
    d2 = d1 + dt.timedelta(days=rng.randint(3, 120))
    dob = random_date(rng, dt.date(1962, 1, 1), 40 * 365)
    pub_kind = tpl.amounts.get("pub_amount", "fee")
    values = {
        "p1": people[0], "p2": people[1], "p3": people[2],
        "vendor": vendor, "vendor2": vendor2, "gov": gov, "gov2": gov2, "clinic": clinic, "clinic2": clinic2,
        "bank": rng.choice(pool["bank"]), "firm": rng.choice(pool["firm"]), "loc": loc,
        "code": rng.choice(pool["code"]),
        "eid": style.digits(emirates_id(rng, compact=rng.random() < 0.2)) if rng.random() < 0.5
        else emirates_id(rng, compact=rng.random() < 0.2),
        "passport": f"{rng.choice('NPKR')}{rng.randint(1_000_000, 9_999_999)}",
        "mrn": f"MR-{rng.randint(1_000_000, 9_999_999)}",
        "staffno": f"EMP-{rng.randint(10_000, 99_999)}",
        "iban": ae_iban(rng, compact=rng.random() < 0.3),
        "trn": style.digits(trn(rng, spaced=rng.random() < 0.4)),
        "phone": style.digits(phone(rng)),
        "email": email(rng),
        "amount": style.money(a1), "amount2": style.money(a2),
        "date": style.date(d1), "date2": style.date(d2), "dob": style.date(dob),
        "pub_org": rng.choice(PUBLIC_ORGS[tpl.domain])[li],
        "pub_venue": rng.choice(pool["venue"]),
        "pub_loc": pub_loc,
        "pub_date": style.date(d1), "pub_date2": style.date(d1 + dt.timedelta(days=rng.randint(2, 5))),
        "pub_amount": style.money(amount_value(rng, pub_kind), millions=pub_kind == "public_budget"),
        "pub_count": style.digits(str(rng.randint(*tpl.counts))),
        "pub_pct": style.digits(str(rng.randint(3, 18))) + "%",
    }  # fmt: skip
    if tpl.compare:
        mode, (party1, amt1), (party2, amt2) = tpl.compare
        lower_first = (a1 < a2) if (amt1, amt2) == ("amount", "amount2") else None
        if lower_first is None:  # pragma: no cover - every template compares amount with amount2
            raise ValueError(f"{tpl.tid}: unsupported comparison")
        pick_first = lower_first if mode == "lower" else not lower_first
        values["@winner"] = values[party1] if pick_first else values[party2]
        values["@loser"] = values[party2] if pick_first else values[party1]
    return values


def fill(template: str, values: dict[str, str]) -> tuple[str, list[dict], list[dict]]:
    """Insert slot values; return the text, its gold spans and its public spans (exact offsets)."""
    out: list[str] = []
    gold: list[dict] = []
    public: list[dict] = []
    pos = length = 0
    for m in SLOT.finditer(template):
        literal = template[pos : m.start()]
        out.append(literal)
        length += len(literal)
        slot = m.group(1)
        value = values[slot]
        span = {"start": length, "end": length + len(value), "slot": slot, "text": value}
        if slot in GOLD_TYPE:
            gold.append({**span, "type": GOLD_TYPE[slot]})
        elif slot in PUBLIC_TYPE:
            public.append({**span, "type": PUBLIC_TYPE[slot]})
        else:  # pragma: no cover - a typo in a template
            raise KeyError(f"unknown slot {slot!r}")
        out.append(value)
        length += len(value)
        pos = m.end()
    out.append(template[pos:])
    return "".join(out), gold, public


def make_item(rng: random.Random, tpl: Template, lang: str, k: int) -> dict:
    """One request of template ``tpl`` in ``lang``."""
    style = item_style(rng, lang)
    values = draw_values(rng, tpl, lang, style)
    marked = tpl.level != "OPEN" and rng.random() < 0.15
    doc, question = tpl.en if lang == "en" else tpl.ar
    head = MARKINGS[lang][tpl.level] + "\n" if marked else ""
    text, gold, public = fill(head + doc + "\n\n" + QUESTION_LABEL[lang] + question, values)
    question_text = fill(question, values)[0]
    item = {
        "id": f"fz-{lang}-{tpl.tid}-{k:02d}",
        "lang": lang,
        "domain": tpl.domain,
        "template": tpl.tid,
        "level": tpl.level,
        "marked": marked,
        "indic": style.indic,
        "text": text,
        "question": question_text,
        "spans": gold,
        "public": public,
        "answers": [values[s] for s in tpl.answers],
    }
    if tpl.compare:
        mode, (party1, _), (party2, _) = tpl.compare
        item["compare"] = {"mode": mode, "winner": values["@winner"], "among": [values[party1], values[party2]]}
    return item


def build(seed: int = SEED, per_language: int = PER_LANGUAGE) -> list[dict]:
    """The whole set, in a seeded shuffled order (so any prefix is a mixed sample)."""
    rng = random.Random(seed)
    items = []
    for lang in ("en", "ar"):
        base, extra = divmod(per_language, len(TEMPLATES))
        bonus = set(rng.sample(range(len(TEMPLATES)), extra))
        for i, tpl in enumerate(TEMPLATES):
            for k in range(base + (i in bonus)):
                items.append(make_item(rng, tpl, lang, k))
    rng.shuffle(items)
    return items


def serialise(items: list[dict]) -> bytes:
    """The JSONL bytes written to disk (one item per line, UTF-8, LF)."""
    return "".join(json.dumps(it, ensure_ascii=False) + "\n" for it in items).encode("utf-8")


def org_dictionary() -> bytes:
    """The organisation's codename registry for this set (as experiments/make_dataset.py writes for EXP-1)."""
    doc = {
        "_comment": "Codename registry of the frozen set's fictional organisation (eval/frozen/make_frozen.py). "
        "The runners load it into the gateway they build, as config/dictionaries/codenames.json holds EXP-1's.",
        "CODENAME": POOLS["en"]["code"] + POOLS["ar"]["code"],
    }
    return (json.dumps(doc, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def sha256(data: bytes) -> str:
    """Hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def manifest(items: list[dict], data: bytes, dictionary: bytes, seed: int) -> dict:
    """Counts and hashes that pin the set."""

    def count(key) -> dict:
        return dict(sorted(collections.Counter(key(it) for it in items).items()))

    span_types = collections.Counter(s["type"] for it in items for s in it["spans"])
    by_lang_type = {
        lang: dict(
            sorted(collections.Counter(s["type"] for it in items if it["lang"] == lang for s in it["spans"]).items())
        )
        for lang in ("en", "ar")
    }
    return {
        "name": "Secure Hermes frozen held-out set",
        "seed": seed,
        "generator": "eval/frozen/make_frozen.py",
        "generator_sha256": sha256(Path(__file__).read_bytes()),
        "file": f"eval/frozen/{DATA_NAME}",
        "file_sha256": sha256(data),
        "org_dictionary": f"eval/frozen/{DICT_NAME}",
        "org_dictionary_sha256": sha256(dictionary),
        "items": len(items),
        "templates": len(TEMPLATES),
        "domains": len({t.domain for t in TEMPLATES}),
        "by_language": count(lambda it: it["lang"]),
        "by_level": {lv: sum(it["level"] == lv for it in items) for lv in LEVELS},
        "by_level_and_language": {
            lang: {lv: sum(it["level"] == lv and it["lang"] == lang for it in items) for lv in LEVELS}
            for lang in ("en", "ar")
        },
        "confidential_plus": sum(it["level"] != "OPEN" for it in items),
        "by_domain": count(lambda it: it["domain"]),
        "by_template": count(lambda it: it["template"]),
        "gold_spans": sum(len(it["spans"]) for it in items),
        "gold_spans_by_type": dict(sorted(span_types.items())),
        "gold_spans_by_language_and_type": by_lang_type,
        "public_values": sum(len(it["public"]) for it in items),
        "arabic_items_with_arabic_indic_digits": sum(it["indic"] for it in items),
        "items_with_a_classification_marking": sum(it["marked"] for it in items),
        "comparison_items": sum("compare" in it for it in items),
    }


def outputs(seed: int) -> dict[str, bytes]:
    """The three files, as bytes."""
    items = build(seed)
    data = serialise(items)
    dictionary = org_dictionary()
    doc = manifest(items, data, dictionary, seed)
    return {
        DATA_NAME: data,
        DICT_NAME: dictionary,
        MANIFEST_NAME: (json.dumps(doc, ensure_ascii=False, indent=1) + "\n").encode("utf-8"),
    }


def main() -> int:
    """Write the set, or with --check compare a fresh build with the files on disk."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--out", type=Path, default=HERE)
    ap.add_argument("--check", action="store_true", help="fail if the files on disk differ from a fresh build")
    args = ap.parse_args()
    files = outputs(args.seed)
    if args.check:
        stale = [n for n, data in files.items() if not (args.out / n).exists() or (args.out / n).read_bytes() != data]
        print("frozen set matches its generator" if not stale else f"differs from a fresh build: {', '.join(stale)}")
        return 1 if stale else 0
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (args.out / name).write_bytes(data)
    doc = json.loads(files[MANIFEST_NAME])
    print(
        f"wrote {doc['items']} items ({doc['by_language']}), {doc['gold_spans']} gold spans -> {args.out / DATA_NAME}"
    )
    print(f"levels {doc['by_level']}; file sha256 {doc['file_sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
