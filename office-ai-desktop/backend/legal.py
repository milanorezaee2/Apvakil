"""Legal-intelligence helpers (phase 4) — deliberately modest and honest.

Three deterministic services, no legal judgment anywhere:

1. Statutory-deadline table: a small hand-built list of well-known
   Iranian procedural deadlines. The app only ADDS days/months to the
   notification (ابلاغ) date the *user* enters and files the result as a
   candidate deadline. The law may have changed; the UI always shows
   LEGAL_WARNING next to the result.
2. Document-type recognition + structured hints (parties / claim /
   subject / amounts) from keyword and label patterns. Heuristic: every
   value is labeled "extracted automatically — review it".
3. Per-type review checklist for a lawyer: what to *look at*, never a
   verdict ("نیازمند بازبینی وکیل").

Persian text helpers are reused from prevention.py. Logs never see
document text: callers only pass text in memory.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

import prevention

try:
    import jdatetime
except ImportError:  # pragma: no cover
    jdatetime = None

LEGAL_WARNING = (
    "این تاریخ فقط یک محاسبه کمکی است، از روی تاریخ ابلاغی که خودتان "
    "وارد می‌کنید. قانون‌ها ممکن است تغییر کرده باشند و نوع ابلاغ "
    "(واقعی یا قانونی)، روز شروع مهلت و تعطیلات رسمی نتیجه را عوض "
    "می‌کند. پیش از هر اقدام، مهلت را با متن فعلی قانون و نظر وکیل "
    "بررسی کنید.")

ANALYSIS_WARNING = (
    "نوع سند و اطلاعات زیر خودکار از روی متن حدس زده شده و ممکن است "
    "اشتباه باشد؛ نیازمند بازبینی وکیل است و نظر حقوقی محسوب نمی‌شود.")

# ------------------------------------------------------- statutory table
# Small, conservative, well-known deadlines only. days = calendar days
# from the notification date as entered by the user (the app does not
# model service rules, holidays, or start-day conventions — see warning).
LEGAL_DEADLINES = [
    {"key": "vakhahi", "title": "واخواهی (اعتراض به حکم غیابی)",
     "days": 20, "basis": "ماده ۳۰۶ قانون آیین دادرسی مدنی",
     "note": "از تاریخ ابلاغ واقعی حکم غیابی"},
    {"key": "tajdidnazar", "title": "تجدیدنظرخواهی (دعاوی مدنی)",
     "days": 20, "basis": "ماده ۳۳۶ قانون آیین دادرسی مدنی",
     "note": "برای اشخاص مقیم ایران (مقیم خارج: دو ماه)"},
    {"key": "farjam", "title": "فرجام‌خواهی",
     "days": 20, "basis": "ماده ۳۹۷ قانون آیین دادرسی مدنی",
     "note": "برای اشخاص مقیم ایران"},
    {"key": "eadeh", "title": "اعاده دادرسی",
     "days": 20, "basis": "ماده ۴۲۷ قانون آیین دادرسی مدنی",
     "note": "از تاریخ ابلاغ رأی"},
    {"key": "ejra", "title": "مهلت اجرای اختیاری پس از ابلاغ اجراییه",
     "days": 10, "basis": "ماده ۳۴ قانون اجرای احکام مدنی",
     "note": "فرصت محکوم‌علیه پس از ابلاغ اجراییه"},
    {"key": "divan", "title": "شکایت به دیوان عدالت اداری",
     "months": 3, "basis": "ماده ۱۶ قانون دیوان عدالت اداری",
     "note": "برای اشخاص مقیم ایران (مقیم خارج: شش ماه)"},
    {"key": "tajdid_keifari", "title": "تجدیدنظرخواهی کیفری",
     "days": 20, "basis": "ماده ۴۳۱ قانون آیین دادرسی کیفری",
     "note": "برای اشخاص مقیم ایران"},
    {"key": "etraz_garar",
     "title": "اعتراض به قرار منع تعقیب یا موقوفی تعقیب",
     "days": 10, "basis": "ماده ۲۷۰ قانون آیین دادرسی کیفری",
     "note": "از تاریخ ابلاغ قرار"},
    {"key": "davari", "title": "ابطال رأی داوری",
     "days": 20, "basis": "ماده ۴۹۰ قانون آیین دادرسی مدنی",
     "note": "از تاریخ ابلاغ رأی داور"},
]

_BY_KEY = {e["key"]: e for e in LEGAL_DEADLINES}


def legal_options() -> list[dict]:
    out = []
    for e in LEGAL_DEADLINES:
        span = (f"{prevention.digits_to_fa(str(e['days']))} روز"
                if e.get("days") else
                f"{prevention.digits_to_fa(str(e['months']))} ماه")
        out.append({**e, "span_fa": span})
    return out


def get_entry(key: str) -> dict | None:
    return _BY_KEY.get(key)


def compute_due(entry: dict, notified: date) -> date:
    """Add the table span to the notification date (calendar-based)."""
    if entry.get("months"):
        months = int(entry["months"])
        if jdatetime is not None:
            j = jdatetime.date.fromgregorian(
                day=notified.day, month=notified.month, year=notified.year)
            y, m = j.year, j.month + months
            y += (m - 1) // 12
            m = (m - 1) % 12 + 1
            # clamp the day to the target month length
            if m == 12:
                nxt = jdatetime.date(y + 1, 1, 1)
            else:
                nxt = jdatetime.date(y, m + 1, 1)
            last = (nxt - jdatetime.date(y, m, 1)).days
            return jdatetime.date(y, m, min(j.day, last)).togregorian()
        return notified + timedelta(days=30 * months)
    return notified + timedelta(days=int(entry["days"]))


# --------------------------------------------------- document-type rules
DOC_TYPE_RULES = [
    ("judgment", "دادنامه / رأی",
     ["دادنامه", "محکوم‌علیه", "محکوم‌له", "منطوق", "رأی صادر",
      "شعبه دادگاه", "ریاست شعبه"]),
    ("petition", "دادخواست",
     ["دادخواست", "خواهان", "خوانده", "خواسته", "دلایل و منضمات",
      "به ریاست دادگاه", "هزینه دادرسی"]),
    ("contract", "قرارداد",
     ["قرارداد", "طرفین قرارداد", "موضوع قرارداد", "پیمانکار",
      "کارفرما", "مبلغ کل قرارداد", "ماده یک"]),
    ("notice", "اظهارنامه",
     ["اظهارنامه", "اظهارکننده", "مخاطب اظهارنامه"]),
    ("minutes", "صورتجلسه",
     ["صورتجلسه", "صورت جلسه", "حاضران", "جلسه تشکیل"]),
    ("financial", "سند مالی (چک/رسید/فاکتور)",
     ["فاکتور", "رسید پرداخت", "سفته", "چک شماره", "مبلغ به حروف"]),
    ("letter", "نامه / مکاتبه",
     ["احتراماً", "با سلام و احترام", "مدیریت محترم", "شماره نامه"]),
]


def classify_document(filename: str, text: str) -> tuple[str, str]:
    """Keyword scoring over the filename + document head. Deterministic;
    returns ('other', 'سایر اسناد') when nothing rings a bell."""
    head = (filename or "") + "\n" + (text or "")[:2500]
    best_key, best_label, best_score = "other", "سایر اسناد", 0
    for key, label, words in DOC_TYPE_RULES:
        score = 0
        for w in words:
            hits = head.count(w)
            if hits:
                score += hits * (3 if w in (filename or "") else 1)
                if key in ("petition", "judgment") and hits:
                    score += 1  # party labels are strong signals
        if score > best_score:
            best_key, best_label, best_score = key, label, score
    return best_key, best_label


# --------------------------------------------------- structured hints
_FIELD_PATTERNS = [
    ("خواهان", r"خواهان\s*[:：]?\s*([^\n]{3,90})"),
    ("خوانده", r"خوانده\s*[:：]?\s*([^\n]{3,90})"),
    ("محکوم‌له", r"محکوم‌له\s*[:：]?\s*([^\n]{3,90})"),
    ("محکوم‌علیه", r"محکوم‌علیه\s*[:：]?\s*([^\n]{3,90})"),
    ("اظهارکننده", r"اظهارکننده\s*[:：]?\s*([^\n]{3,90})"),
    ("مخاطب", r"مخاطب\s*[:：]?\s*([^\n]{3,90})"),
    ("کارفرما", r"کارفرما\s*[:：]?\s*([^\n]{3,90})"),
    ("پیمانکار", r"پیمانکار\s*[:：]?\s*([^\n]{3,90})"),
    ("خریدار", r"خریدار\s*[:：]?\s*([^\n]{3,90})"),
    ("فروشنده", r"فروشنده\s*[:：]?\s*([^\n]{3,90})"),
    ("خواسته", r"خواسته\s*[:：]\s*([^\n]{3,120})"),
    ("موضوع قرارداد", r"موضوع قرارداد\s*[:：]\s*([^\n]{3,120})"),
    ("موضوع", r"موضوع\s*[:：]\s*([^\n]{3,120})"),
]


def extract_fields(doc_type: str, text: str) -> list[dict]:
    """Label-led fields + amounts + dates, as review hints only."""
    fields: list[dict] = []
    seen_labels = set()
    for label, rx in _FIELD_PATTERNS:
        if label in seen_labels:
            continue
        m = re.search(rx, text or "")
        if m:
            value = re.sub(r"\s+", " ", m.group(1)).strip(" :：؛")
            if value:
                fields.append({"label": label, "value": value[:120]})
                seen_labels.add(label)
    latin = prevention.digits_to_latin(text or "")
    for _s, _e, _v, _cur, raw in prevention.find_amounts(latin)[:3]:
        fields.append({"label": "مبلغ دیده‌شده",
                       "value": prevention.digits_to_fa(raw)})
    for _s, _e, _g, jalali in prevention.find_dates(latin)[:3]:
        fields.append({"label": "تاریخ دیده‌شده",
                       "value": prevention.digits_to_fa(jalali)})
    return fields


# ------------------------------------------------------ review checklist
# (label, keywords that mark it "seen", hint when seen, hint when missing)
_REVIEW_COMMON = [
    ("تاریخ سند", ["تاریخ"], "", "اگر تاریخ ندارد یا مشخص نیست، بررسی کنید."),
    ("امضای صادرکننده", ["امضا", "امضاء"], "", "امضا دیده نشد؛ بررسی کنید."),
]
REVIEW_RULES: dict[str, list[tuple]] = {
    "contract": [
        ("مبلغ و نحوه پرداخت", ["مبلغ", "ریال", "تومان"],
         "", "مبلغ یا نحوه پرداخت روشن نیست؛ بررسی کنید."),
        ("مدت و موعد پایان", ["مدت", "پایان قرارداد", "ماه"],
         "", "مدت قرارداد دیده نشد؛ بررسی کنید."),
        ("وجه التزام / خسارت تأخیر", ["وجه التزام", "خسارت تأخیر"],
         "وجه التزام دیده شد؛ مقدار و شرایطش را با دقت بازبینی کنید.",
         "وجه التزامی دیده نشد؛ اگر تأخیر مهم است، نبودنش را بررسی کنید."),
        ("شرط داوری یا حل اختلاف", ["داوری", "حل اختلاف"],
         "شرط داوری/حل اختلاف دیده شد؛ مرجع و سازوکارش را بازبینی کنید.",
         ""),
        ("شرایط فسخ", ["فسخ"],
         "بند فسخ دیده شد؛ یک‌طرفه یا دوطرفه بودنش را بازبینی کنید.", ""),
        ("تضمین یا ضمانت اجرا", ["ضمانت", "تضمین", "ضامن"],
         "", "تضمینی دیده نشد؛ برای تعهدات مهم بررسی کنید."),
        ("امضای طرفین", ["امضا", "امضاء"], "",
         "امضا دیده نشد؛ بررسی کنید."),
    ],
    "petition": [
        ("مشخصات خواهان و خوانده", ["خواهان", "خوانده"],
         "", "مشخصات طرفین کامل نیست؛ بررسی کنید."),
        ("خواسته روشن و مشخص", ["خواسته"],
         "", "خواسته پیدا نشد؛ بررسی کنید."),
        ("دلایل و منضمات", ["دلایل", "منضمات", "پیوست"],
         "", "به دلایل و پیوست‌ها اشاره‌ای نشد؛ بررسی کنید."),
        ("نشانی خوانده", ["نشانی", "آدرس"],
         "", "نشانی خوانده برای ابلاغ مهم است؛ بررسی کنید."),
        ("مبلغ خواسته", ["مبلغ", "ریال", "تومان"], "", ""),
        ("امضا", ["امضا", "امضاء"], "", "امضا دیده نشد؛ بررسی کنید."),
    ],
    "judgment": [
        ("منطوق و نتیجه رأی", ["منطوق", "محکوم"],
         "", "نتیجه رأی روشن نیست؛ متن کامل را بخوانید."),
        ("اشاره به مهلت اعتراض", ["تجدیدنظر", "واخواهی", "فرجام", "مهلت"],
         "به اعتراض اشاره شده؛ مهلت را از تاریخ ابلاغ در همین برنامه حساب کنید.",
         "مهلت اعتراض ذکر نشده؛ از تاریخ ابلاغ، مهلت قانونی را بررسی کنید."),
        ("مشخصات طرفین", ["خواهان", "خوانده", "محکوم‌له", "محکوم‌علیه"],
         "", "مشخصات طرفین دیده نشد؛ بررسی کنید."),
        ("امضا", ["امضا", "امضاء"], "", ""),
    ],
    "notice": [
        ("مشخصات مخاطب", ["مخاطب"], "", "مخاطب روشن نیست؛ بررسی کنید."),
        ("مهلت پاسخ", ["مهلت", "ظرف", "روز"],
         "", "مهلتی برای پاسخ دیده نشد؛ بررسی کنید."),
        ("مطالبه یا موضوع روشن", ["مطالبه", "موضوع", "خواسته"], "", ""),
        ("امضا", ["امضا", "امضاء"], "", "امضا دیده نشد؛ بررسی کنید."),
    ],
    "financial": [
        ("مبلغ", ["مبلغ", "ریال", "تومان"], "", "مبلغ دیده نشد؛ بررسی کنید."),
        ("تاریخ صدور یا سررسید", ["تاریخ", "سررسید"], "", ""),
        ("نام گیرنده / در وجه", ["در وجه", "گیرنده", "ذی‌نفع"], "", ""),
        ("امضا", ["امضا", "امضاء"], "", "امضا دیده نشد؛ بررسی کنید."),
    ],
    "minutes": [
        ("تاریخ جلسه", ["تاریخ"], "", ""),
        ("حاضران", ["حاضران"], "", "فهرست حاضران دیده نشد؛ بررسی کنید."),
        ("تصمیم‌ها", ["تصمیم", "مقرر شد", "مصوب"], "",
         "تصمیم مشخصی دیده نشد؛ بررسی کنید."),
        ("امضا", ["امضا", "امضاء"], "", ""),
    ],
    "letter": [
        ("تاریخ و شماره نامه", ["تاریخ", "شماره"], "", ""),
        ("موضوع", ["موضوع"], "", ""),
        ("امضا", ["امضا", "امضاء"], "", "امضا دیده نشد؛ بررسی کنید."),
    ],
    "other": _REVIEW_COMMON + [
        ("مبلغ", ["مبلغ", "ریال", "تومان"], "", ""),
        ("نام اشخاص", ["آقای", "خانم", "شرکت"], "", ""),
    ],
}


def review_checklist(doc_type: str, text: str) -> list[dict]:
    """'What a lawyer should eyeball' — presence hints, never verdicts."""
    rules = REVIEW_RULES.get(doc_type) or REVIEW_RULES["other"]
    body = text or ""
    out = []
    for label, words, hint_found, hint_missing in rules:
        found = any(w in body for w in words)
        out.append({"label": label, "found": found,
                    "hint": hint_found if found else hint_missing})
    return out
