"""Intelligent Prevention Engine.

Deterministic rules + candidate extraction with a human-in-the-loop:
everything extracted from documents starts as a *candidate*; a human
confirms or rejects it. The engine alerts; it never issues legal judgments.

Persian (Jalali) and Gregorian dates are both supported via jdatetime.
Logs never contain document text.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta

import crypto_vault


def _dec(text: str) -> str:
    """Chunks are encrypted at rest; legacy plaintext passes through."""
    return crypto_vault.decrypt_text(None, text)

try:
    import jdatetime
except ImportError:  # pragma: no cover - handled by requirements
    jdatetime = None

# ---------------------------------------------------------------- digits
_FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
_AR_DIGITS = "٠١٢٣٤٥٦٧٨٩"
_TO_FA = {}
for _i in range(10):
    _TO_FA[str(_i)] = _FA_DIGITS[_i]
    _TO_FA[_AR_DIGITS[_i]] = _FA_DIGITS[_i]
_TO_LATIN = {fa: str(i) for i, fa in enumerate(_FA_DIGITS)}
_TO_LATIN.update({ar: str(i) for i, ar in enumerate(_AR_DIGITS)})
_TO_LATIN.update({",": ",", "٬": ",", "،": ",", "/": "/", "-": "-"})


def digits_to_latin(s: str) -> str:
    return "".join(_TO_LATIN.get(ch, ch) for ch in s)


def digits_to_fa(s: str) -> str:
    return "".join(_TO_FA.get(ch, ch) for ch in s)


FA_MONTHS = {
    "فروردین": 1, "اردیبهشت": 2, "خرداد": 3, "تیر": 4, "مرداد": 5,
    "شهریور": 6, "مهر": 7, "آبان": 8, "آذر": 9, "دی": 10, "بهمن": 11,
    "اسفند": 12,
}
_MONTH_ALT = "|".join(FA_MONTHS.keys())

# date patterns (applied on digit-normalized, Latin-digit text)
RE_JALALI_NAMED = re.compile(
    r"(\d{1,2})\s+(" + _MONTH_ALT + r")\s+(\d{4})")
RE_JALALI_NUM = re.compile(r"(1[34]\d{2})[/\-.](\d{1,2})[/\-.](\d{1,2})")
RE_GREG = re.compile(r"(20\d{2})[/\-.](\d{1,2})[/\-.](\d{1,2})")
# amounts: grouped or plain numbers followed by a currency word
RE_MONEY = re.compile(
    r"(\d{1,3}(?:,\d{3})+|\d{4,})\s*(ریال|تومان)")
RE_RELATIVE_DAYS = re.compile(r"(\d{1,3})\s*روز")

# ------------------------------------------------- amounts (money finder)
# Persian amounts come as: digits+currency, digits+scale+currency
# (500 میلیون تومان), and fully spelled words (پانصد میلیون تومان).
# All three are normalized to an integer in the stated currency.
_FA_UNITS = {"یک": 1, "دو": 2, "سه": 3, "چهار": 4, "پنج": 5, "شش": 6,
             "هفت": 7, "هشت": 8, "نه": 9}
_FA_TEENS = {"ده": 10, "یازده": 11, "دوازده": 12, "سیزده": 13,
             "چهارده": 14, "پانزده": 15, "شانزده": 16, "هفده": 17,
             "هجده": 18, "نوزده": 19}
_FA_TENS = {"بیست": 20, "سی": 30, "چهل": 40, "پنجاه": 50, "شصت": 60,
            "هفتاد": 70, "هشتاد": 80, "نود": 90}
_FA_HUNDREDS = {"صد": 100, "یکصد": 100, "دویست": 200, "سیصد": 300,
                "چهارصد": 400, "پانصد": 500, "ششصد": 600, "هفتصد": 700,
                "هشتصد": 800, "نهصد": 900}
_FA_SCALES = {"هزار": 10 ** 3, "میلیون": 10 ** 6, "میلیارد": 10 ** 9}
_FA_NUMVOCAB = {**_FA_UNITS, **_FA_TEENS, **_FA_TENS, **_FA_HUNDREDS,
                **_FA_SCALES}

RE_MONEY_MULT = re.compile(
    r"(\d{1,3}(?:,\d{3})+|\d{1,6})\s*(هزار|میلیون|میلیارد)\s*(ریال|تومان)")
RE_CURRENCY = re.compile(r"(ریال|تومان)")


def fa_words_to_int(phrase: str) -> int | None:
    """'دو هزار و پانصد' -> 2500. None when any token is not a number
    word (the vocabulary gate is what keeps this precise)."""
    tokens = [tok for tok in re.split(r"\s+", phrase.strip()) if tok]
    if not tokens:
        return None
    total, current, seen, seen_number = 0, 0, False, False
    for tok in tokens:
        if tok == "و":
            continue
        if tok not in _FA_NUMVOCAB:
            return None
        seen = True
        value = _FA_NUMVOCAB[tok]
        if tok in _FA_SCALES:
            total += (current or 1) * value
            current = 0
        else:
            seen_number = True
            current += value
    # a bare scale word ("میلیون تومان") is not an amount
    return total + current if (seen and seen_number) else None


def find_amounts(text: str) -> list[tuple[int, int, int, str, str]]:
    """All amounts as (start, end, value, currency, raw_text), on
    digit-normalized text. Longest span wins on overlap."""
    found: list[tuple[int, int, int, str, str]] = []

    def add(start, end, value, currency, raw):
        for s2, e2, *_ in found:
            if start < e2 and s2 < end:  # overlap: keep the longer span
                if end - start <= e2 - s2:
                    return
                found.remove(next(f for f in found
                                  if f[0] == s2 and f[1] == e2))
                break
        found.append((start, end, value, currency, raw))

    for m in RE_MONEY.finditer(text):
        add(m.start(), m.end(), int(m.group(1).replace(",", "")),
            m.group(2), m.group(0))
    for m in RE_MONEY_MULT.finditer(text):
        add(m.start(), m.end(),
            int(m.group(1).replace(",", "")) * _FA_SCALES[m.group(2)],
            m.group(3), m.group(0))
    for m in RE_CURRENCY.finditer(text):
        # spelled-out amount right before the currency word
        head = text[max(0, m.start() - 60):m.start()]
        tokens = list(re.finditer(r"[^\s]+", head))
        for take in range(min(8, len(tokens)), 0, -1):
            part = tokens[-take:]
            phrase = " ".join(tok.group(0) for tok in part)
            value = fa_words_to_int(phrase)
            if value:
                add(part[0].start() + max(0, m.start() - 60), m.end(),
                    value, m.group(1), text[part[0].start()
                    + max(0, m.start() - 60):m.end()])
                break
    return sorted(found)


# ------------------------------------------- spelled / short-year dates
_FA_ORDINALS = {"اول": 1, "یکم": 1, "دوم": 2, "سوم": 3, "چهارم": 4,
                "پنجم": 5, "ششم": 6, "هفتم": 7, "هشتم": 8, "نهم": 9,
                "دهم": 10, "یازدهم": 11, "دوازدهم": 12, "سیزدهم": 13,
                "چهاردهم": 14, "پانزدهم": 15, "شانزدهم": 16, "هفدهم": 17,
                "هجدهم": 18, "نوزدهم": 19, "بیستم": 20, "سی‌ام": 30,
                "سی ام": 30}


def _fa_day_words(phrase: str) -> int | None:
    phrase = phrase.strip()
    if phrase in _FA_ORDINALS:
        return _FA_ORDINALS[phrase]
    parts = phrase.split()
    if len(parts) == 3 and parts[1] == "و" and parts[0] in ("بیست", "سی"):
        unit = _FA_ORDINALS.get(parts[2])
        if unit and unit < 10:
            return (20 if parts[0] == "بیست" else 30) + unit
    return None


RE_JALALI_WORDS = re.compile(
    r"((?:\S+\s+و\s+)?\S+)\s+(" + _MONTH_ALT + r")(?:ماه)?"
    r"\s+(?:سال\s+)?(1[34]\d{2})")
RE_JALALI_SHORT = re.compile(
    r"(?<!\d)(\d{2})[/\-.](\d{1,2})[/\-.](\d{1,2})(?!\d)")

DEADLINE_KEYWORDS = [
    "مهلت پرداخت", "مهلت", "سررسید", "تا تاریخ", "حداکثر تا", "موعد تحویل",
    "تحویل", "پایان قرارداد", "مهلت رفع نقص", "فسخ", "پیگیری", "موعد",
    "انجام", "ارائه",
]

# deadline title classification: (keyword hints, title)
TITLE_RULES = [
    (("پرداخت", "قسط"), "مهلت پرداخت"),
    (("تحویل",), "موعد تحویل"),
    (("رفع نقص", "فسخ", "خاتمه"), "مهلت رفع نقص / فسخ"),
    (("پایان قرارداد", "اتمام"), "پایان قرارداد"),
    (("پیگیری", "جلسه", "آموزش"), "پیگیری جلسه"),
    (("ارائه", "انجام"), "موعد انجام تعهد"),
]


def jalali_to_gregorian(jy: int, jm: int, jd: int) -> date | None:
    if jdatetime is None:
        return None
    try:
        return jdatetime.date(jy, jm, jd).togregorian()
    except (ValueError, OverflowError):
        return None


def jalali_month_info(year: int, month: int) -> tuple[int, int]:
    """(days_in_month, first-day offset) with Saturday as first column."""
    if jdatetime is None:
        return 30, 0
    first = jdatetime.date(year, month, 1)
    if month == 12:
        nxt = jdatetime.date(year + 1, 1, 1)
    else:
        nxt = jdatetime.date(year, month + 1, 1)
    days = (nxt - first).days
    # jdatetime.weekday(): Monday=0 .. Sunday=6 -> Saturday-first offset
    offset = (first.weekday() + 2) % 7
    return days, offset


def gregorian_to_jalali(d: date) -> str:
    if jdatetime is None:
        return d.isoformat()
    j = jdatetime.date.fromgregorian(day=d.day, month=d.month, year=d.year)
    return f"{j.year:04d}/{j.month:02d}/{j.day:02d}"


def classify_title(context: str) -> str:
    """Pick the title whose keyword hint sits nearest the middle (the date)."""
    mid = len(context) // 2
    best_title, best_dist = "مهلت / موعد سند", None
    for hints, title in TITLE_RULES:
        for hint in hints:
            idx = context.find(hint)
            while idx != -1:
                dist = abs(idx - mid)
                if best_dist is None or dist < best_dist:
                    best_dist, best_title = dist, title
                idx = context.find(hint, idx + 1)
    return best_title


def _window(text: str, start: int, end: int, radius: int = 140) -> str:
    return text[max(0, start - radius): min(len(text), end + radius)]


def find_dates(text_latin: str):
    """Yield (start, end, gregorian_date, jalali_label) for each date."""
    seen = []
    for m in RE_JALALI_NAMED.finditer(text_latin):
        day, mon_name, year = int(m.group(1)), m.group(2), int(m.group(3))
        g = jalali_to_gregorian(year, FA_MONTHS[mon_name], day)
        if g:
            seen.append((m.start(), m.end(), g,
                         f"{year:04d}/{FA_MONTHS[mon_name]:02d}/{day:02d}"))
    for m in RE_JALALI_NUM.finditer(text_latin):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        g = jalali_to_gregorian(y, mo, d)
        if g:
            seen.append((m.start(), m.end(), g, f"{y:04d}/{mo:02d}/{d:02d}"))
    for m in RE_GREG.finditer(text_latin):
        try:
            g = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        seen.append((m.start(), m.end(), g, gregorian_to_jalali(g)))
    for m in RE_JALALI_WORDS.finditer(text_latin):
        day = _fa_day_words(m.group(1))
        if not day:
            continue
        year = int(m.group(3))
        g = jalali_to_gregorian(year, FA_MONTHS[m.group(2)], day)
        if g:
            seen.append((m.start(), m.end(), g,
                         f"{year:04d}/{FA_MONTHS[m.group(2)]:02d}/{day:02d}"))
    for m in RE_JALALI_SHORT.finditer(text_latin):
        yy, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            continue
        year = 1300 + yy if yy >= 90 else 1400 + yy
        g = jalali_to_gregorian(year, mo, d)
        if g:
            seen.append((m.start(), m.end(), g,
                         f"{year:04d}/{mo:02d}/{d:02d}"))
    seen.sort()
    out, last_end = [], -1
    for item in seen:
        if item[0] >= last_end:
            out.append(item)
            last_end = item[1]
    return out


def extract_candidates(conn: sqlite3.Connection, case_id: int) -> dict:
    """Scan all case documents; insert deduped candidate deadlines/receivables."""
    rows = conn.execute(
        "SELECT c.text, c.document_id FROM chunks c "
        "JOIN documents d ON d.id = c.document_id WHERE d.case_id = ? "
        "ORDER BY c.document_id, c.ord", (case_id,)).fetchall()
    full = "\n".join(_dec(r[0]) for r in rows)
    offsets, pos = [], 0
    for r in rows:
        offsets.append((pos, r[1]))
        pos += len(r[0]) + 1

    def doc_at(p: int) -> int | None:
        cur = None
        for off, did in offsets:
            if off <= p:
                cur = did
            else:
                break
        return cur

    text = digits_to_latin(full)
    dates = find_dates(text)
    created_deadlines = created_receivables = 0
    deadline_by_date: dict[str, int] = {}

    for start, end, g, jalali in dates:
        ctx = _window(text, start, end)
        if not any(k in ctx for k in DEADLINE_KEYWORDS):
            continue
        title = classify_title(ctx)
        iso = g.isoformat()
        deadline_by_date[iso] = deadline_by_date.get(iso, 0)
        exists = conn.execute(
            "SELECT 1 FROM deadlines WHERE case_id=? AND due_date=? AND title=?",
            (case_id, iso, title)).fetchone()
        if exists:
            continue
        conn.execute(
            "INSERT INTO deadlines(case_id,title,due_date,due_jalali,status,"
            "assignee,source_document_id,created_at) VALUES(?,?,?,?,'candidate',"
            "NULL,?,?)",
            (case_id, title, iso, jalali, doc_at(start),
             datetime.now().isoformat(timespec="seconds")))
        deadline_by_date[iso] = conn.execute(
            "SELECT id FROM deadlines WHERE case_id=? AND due_date=? AND title=?",
            (case_id, iso, title)).fetchone()[0]
        created_deadlines += 1

    for a_start, a_end, amount, currency, raw in find_amounts(text):
        if amount < 1000:
            continue
        ctx = _window(text, a_start, a_end, 160)
        due = None
        best = None
        for start, end, g, _j in dates:
            dist = abs(start - a_start)
            if best is None or dist < best:
                best, due = dist, g.isoformat()
        exists = conn.execute(
            "SELECT 1 FROM receivables WHERE case_id=? AND amount=? AND currency=?",
            (case_id, amount, currency)).fetchone()
        if exists:
            continue
        conn.execute(
            "INSERT INTO receivables(case_id,amount,amount_text,currency,due_date,"
            "status,source_document_id) VALUES(?,?,?,?,?,'unpaid',?)",
            (case_id, amount, digits_to_fa(raw), currency, due,
             doc_at(a_start)))
        created_receivables += 1

    conn.execute("UPDATE cases SET updated_at=? WHERE id=?",
                 (datetime.now().isoformat(timespec="seconds"), case_id))
    conn.commit()
    return {"deadlines_created": created_deadlines,
            "receivables_created": created_receivables}


# ------------------------------------------------------------- checklist
CHECKLIST = [
    ("parties", "طرفین قرارداد",
     lambda t: "طرفین" in t or ("کارفرما" in t and "پیمانکار" in t)),
    ("subject", "موضوع قرارداد",
     lambda t: "موضوع قرارداد" in t or "موضوع:" in t),
    ("amount", "مبلغ قرارداد",
     lambda t: bool(find_amounts(digits_to_latin(t)))),
    ("date", "تاریخ قرارداد / سند",
     lambda t: len(find_dates(digits_to_latin(t))) > 0),
    ("signatures", "امضای طرفین",
     lambda t: "امضا" in t),
    ("delivery_deadline", "مهلت تعهد / تحویل",
     lambda t: ("تحویل" in t or "تعهد" in t)
     and len(find_dates(digits_to_latin(t))) > 0),
    ("payment_deadline", "مهلت پرداخت",
     lambda t: "پرداخت" in t and len(find_dates(digits_to_latin(t))) > 0),
    ("doc_id", "شماره / شناسه سند",
     lambda t: re.search(r"(شماره قرارداد|شناسه سند|کد قرارداد|شناسه ملی)",
                         t) is not None),
]

# -------------------------------------------------------- inconsistencies
FIELD_PATTERNS = [
    ("مبلغ کل قرارداد", re.compile(
        r"مبلغ کل قرارداد[^0-9]{0,20}?(\d{1,3}(?:,\d{3})+|\d{4,})\s*(ریال|تومان)")),
    ("مهلت پرداخت", re.compile(
        r"مهلت پرداخت[^0-9]{0,30}?(\d{4}/\d{1,2}/\d{1,2}|\d{1,2}\s+(?:"
        + _MONTH_ALT + r")\s+\d{4})")),
    ("تاریخ قرارداد", re.compile(
        r"تاریخ قرارداد[^0-9]{0,20}?(\d{4}/\d{1,2}/\d{1,2}|\d{1,2}\s+(?:"
        + _MONTH_ALT + r")\s+\d{4})")),
    ("مدت قرارداد", re.compile(r"مدت قرارداد[^0-9]{0,20}?(\d{1,3})\s*(ماه|روز)")),
]


def case_full_text(conn: sqlite3.Connection, case_id: int) -> str:
    rows = conn.execute(
        "SELECT c.text FROM chunks c JOIN documents d ON d.id=c.document_id "
        "WHERE d.case_id=? ORDER BY c.document_id, c.ord", (case_id,)).fetchall()
    return "\n".join(_dec(r[0]) for r in rows)


def _per_doc_texts(conn, case_id):
    docs = conn.execute("SELECT id, filename FROM documents WHERE case_id=?",
                        (case_id,)).fetchall()
    out = []
    for did, fname in docs:
        rows = conn.execute("SELECT text FROM chunks WHERE document_id=? "
                            "ORDER BY ord", (did,)).fetchall()
        out.append((did, fname, "\n".join(_dec(r[0]) for r in rows)))
    return out


def detect_inconsistencies(conn, case_id: int) -> list[dict]:
    findings = []
    for field, pattern in FIELD_PATTERNS:
        values: dict[str, list[str]] = {}
        for _did, fname, text in _per_doc_texts(conn, case_id):
            for m in pattern.finditer(digits_to_latin(text)):
                val = " ".join(m.groups())
                values.setdefault(val, [])
                if fname not in values[val]:
                    values[val].append(fname)
        if len(values) > 1:
            findings.append({
                "field": field,
                "values": [{"value": digits_to_fa(v), "documents": docs}
                           for v, docs in values.items()],
                "note": "مقادیر متفاوت در اسناد مختلف — نیازمند بررسی انسانی؛ "
                        "سامانه مشخص نمی‌کند کدام مقدار صحیح است.",
            })
    return findings


# -------------------------------------------------------------- urgency
def urgency(due_iso: str | None, today: date | None = None) -> tuple[str, int | None]:
    if not due_iso:
        return "نامشخص", None
    try:
        due = date.fromisoformat(due_iso[:10])
    except ValueError:
        return "نامشخص", None
    days = (due - (today or date.today())).days
    if days < 0:
        return "overdue", days
    if days == 0:
        return "today", days
    if days <= 7:
        return "week", days
    if days <= 30:
        return "soon", days
    return "ok", days


URGENCY_FA = {"overdue": "گذشته", "today": "امروز", "week": "این هفته",
              "soon": "به‌زودی", "ok": "عادی", "نامشخص": "نامشخص",
              "candidate": "نامزد"}


def health_label(score: int) -> str:
    if score >= 85:
        return "سالم"
    if score >= 65:
        return "قابل قبول"
    if score >= 40:
        return "نیاز به توجه"
    return "بحرانی"


def build_dashboard(conn: sqlite3.Connection, case_id: int) -> dict:
    today = date.today()
    deadlines = []
    for r in conn.execute(
            "SELECT id,title,due_date,due_jalali,status,assignee,"
            "source_document_id FROM deadlines WHERE case_id=? "
            "ORDER BY due_date", (case_id,)):
        urg, days = urgency(r[2], today)
        if r[4] == "candidate":
            urg = "candidate"
        deadlines.append({"id": r[0], "title": r[1], "due_date": r[2],
                          "due_jalali": digits_to_fa(r[3] or ""),
                          "status": r[4], "assignee": r[5],
                          "source_document_id": r[6], "urgency": urg,
                          "urgency_fa": URGENCY_FA.get(urg, urg),
                          "days_left": days})

    tasks = []
    for r in conn.execute(
            "SELECT id,deadline_id,title,assignee,due_date,status FROM tasks "
            "WHERE case_id=? ORDER BY due_date", (case_id,)):
        urg, days = urgency(r[4], today) if r[5] != "done" else ("ok", None)
        tasks.append({"id": r[0], "deadline_id": r[1], "title": r[2],
                      "assignee": r[3], "due_date": r[4], "status": r[5],
                      "urgency": urg, "days_left": days})

    receivables = []
    for r in conn.execute(
            "SELECT id,amount,amount_text,currency,due_date,status,"
            "source_document_id FROM receivables WHERE case_id=? "
            "ORDER BY due_date", (case_id,)):
        urg, days = urgency(r[4], today) if r[5] != "paid" else ("ok", None)
        receivables.append({"id": r[0], "amount": r[1], "amount_text": r[2],
                            "currency": r[3], "due_date": r[4], "status": r[5],
                            "source_document_id": r[6], "urgency": urg,
                            "days_left": days})

    full = case_full_text(conn, case_id)
    checklist = [{"key": k, "label": label, "ok": bool(fn(full))}
                 for k, label, fn in CHECKLIST]
    missing = [c for c in checklist if not c["ok"]]
    inconsistencies = detect_inconsistencies(conn, case_id)

    confirmed = [d for d in deadlines if d["status"] == "confirmed"]
    overdue_dl = [d for d in confirmed if d["urgency"] == "overdue"]
    week_dl = [d for d in confirmed if d["urgency"] in ("today", "week")]
    overdue_tasks = [t for t in tasks
                     if t["status"] != "done" and t["urgency"] == "overdue"]
    overdue_recv = [r for r in receivables
                    if r["status"] == "unpaid" and r["urgency"] == "overdue"]

    case = conn.execute("SELECT updated_at FROM cases WHERE id=?",
                        (case_id,)).fetchone()
    stagnant = False
    if case and (confirmed or tasks):
        try:
            last = datetime.fromisoformat(case[0]).date()
            stagnant = (today - last).days > 30
        except (ValueError, TypeError):
            pass

    score = 100
    score -= 10 * len(overdue_dl) + 8 * len(overdue_tasks) \
        + 8 * len(overdue_recv) + 4 * len(week_dl) \
        + 3 * len(missing) + 6 * len(inconsistencies) + (10 if stagnant else 0)
    score = max(0, min(100, score))

    alerts = []
    for d in overdue_dl:
        alerts.append({"severity": "danger", "kind": "deadline",
                       "text": f"مهلت «{d['title']}» گذشته است ({d['due_jalali']})"})
    for t in overdue_tasks:
        alerts.append({"severity": "danger", "kind": "task",
                       "text": f"وظیفه «{t['title']}» از موعد گذشته است"})
    for r in overdue_recv:
        alerts.append({"severity": "danger", "kind": "receivable",
                       "text": f"مبلغ {r['amount_text']} وصول نشده و سررسید آن گذشته است"})
    for d in week_dl:
        alerts.append({"severity": "warning", "kind": "deadline",
                       "text": f"مهلت «{d['title']}» نزدیک است ({d['due_jalali']})"})
    for c in missing:
        alerts.append({"severity": "warning", "kind": "checklist",
                       "text": f"مورد «{c['label']}» در اسناد پرونده یافت نشد"})
    for inc in inconsistencies:
        alerts.append({"severity": "warning", "kind": "inconsistency",
                       "text": f"ناسازگاری احتمالی در «{inc['field']}» بین اسناد"})
    if stagnant:
        alerts.append({"severity": "warning", "kind": "stagnant",
                       "text": "پرونده بیش از ۳۰ روز بدون فعالیت بوده است"})
    cand = [d for d in deadlines if d["status"] == "candidate"]
    if cand:
        alerts.append({"severity": "info", "kind": "candidate",
                       "text": f"{len(cand)} مهلت نامزد در انتظار تأیید شماست"})
    order = {"danger": 0, "warning": 1, "info": 2}
    alerts.sort(key=lambda a: order[a["severity"]])

    return {
        "today": {"gregorian": today.isoformat(),
                  "jalali": digits_to_fa(gregorian_to_jalali(today))},
        "health": {"score": score, "label": health_label(score)},
        "stagnant": stagnant,
        "counters": {
            "candidate_deadlines": len(cand),
            "overdue_deadlines": len(overdue_dl),
            "week_deadlines": len(week_dl),
            "overdue_tasks": len(overdue_tasks),
            "missing_checklist": len(missing),
            "overdue_receivables": len(overdue_recv),
        },
        "deadlines": deadlines, "tasks": tasks, "receivables": receivables,
        "checklist": checklist, "inconsistencies": inconsistencies,
        "alerts": alerts,
    }
