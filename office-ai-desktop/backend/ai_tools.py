"""AI office tools: document summary, draft letters, document comparison.

Every tool works in two modes: with the local LLM (Ollama) when present,
and extractively (pure text rules) when it is not - the app never breaks
because the model is off. Drafts are always *drafts*: a human reviews.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter

import crypto_vault
import prevention


def doc_text(conn: sqlite3.Connection, document_id: int,
             limit: int = 6000) -> str:
    rows = conn.execute("SELECT text FROM chunks WHERE document_id=? "
                        "ORDER BY ord", (document_id,)).fetchall()
    return "\n".join(crypto_vault.decrypt_text(None, r[0])
                     for r in rows)[:limit]


def key_sentences(text: str, count: int = 5) -> list[str]:
    sentences = [s.strip() for s in re.split(r"[.\n!؟?]+", text) if len(s.strip()) > 25]
    if not sentences:
        return []
    words: Counter = Counter()
    tokenized = []
    for s in sentences:
        toks = re.findall(r"[^\W\d_]{3,}", s)
        tokenized.append(toks)
        words.update(toks)
    scored = []
    for s, toks in zip(sentences, tokenized):
        score = sum(words[t] for t in set(toks))
        if re.search(r"\d", s):
            score *= 1.6  # dates/amounts matter in office documents
        scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    return [s for _sc, s in sorted(scored[:count], key=lambda x: sentences.index(x[1]))]


def extractive_summary(text: str) -> str:
    points = key_sentences(text, 5)
    if not points:
        return "متنی برای خلاصه‌سازی یافت نشد."
    return "خلاصه استخراجی سند:\n" + "\n".join(f"• {p}" for p in points)


def summarize(conn: sqlite3.Connection, document_id: int,
              llm_summarize=None) -> dict:
    text = doc_text(conn, document_id)
    if llm_summarize:
        out = llm_summarize(text)
        if out:
            return {"mode": "llm", "summary": out}
    return {"mode": "extractive", "summary": extractive_summary(text)}


# ---------------------------------------------------------------- letters
LETTER_TEMPLATES = {
    "payment_warning": (
        "موضوع: یادآوری سررسید پرداخت\n\n"
        "با سلام،\nاحتراماً به استحضار می‌رساند بر اساس اسناد پرونده «{case}»، "
        "مبلغ {amount} با سررسید {due} هنوز پرداخت نشده است. خواهشمند است "
        "نسبت به تسویه آن اقدام فرمایید.\n\nبا احترام\nدفتر"),
    "follow_up": (
        "موضوع: پیگیری {title}\n\n"
        "با سلام،\nپیرو پرونده «{case}»، مهلت «{title}» در تاریخ {due} فرا "
        "می‌رسد. لطفاً نتیجه اقدامات انجام‌شده را اعلام فرمایید.\n\nبا احترام\nدفتر"),
    "delivery_request": (
        "موضوع: درخواست تحویل / انجام تعهد\n\n"
        "با سلام،\nبر اساس اسناد پرونده «{case}»، موعد «{title}» در تاریخ {due} "
        "تعیین شده است. خواهشمند است نسبت به انجام آن در موعد مقرر اقدام "
        "فرمایید.\n\nبا احترام\nدفتر"),
}


def draft_letter(kind: str, case_title: str, title: str = "",
                 amount: str = "", due: str = "") -> dict:
    template = LETTER_TEMPLATES.get(kind)
    if not template:
        return {"ok": False, "error": "نوع نامه ناشناخته است."}
    text = template.format(case=case_title, title=title or "موضوع پرونده",
                           amount=amount or "—", due=due or "—")
    return {"ok": True, "kind": kind, "draft": text,
            "note": "پیش‌نویس است — پیش از ارسال، انسان آن را بررسی و تأیید می‌کند."}


# ------------------------------------------------------------- comparison
def compare_documents(conn: sqlite3.Connection, doc_a: int, doc_b: int) -> dict:
    text_a = prevention.digits_to_latin(doc_text(conn, doc_a, 20000))
    text_b = prevention.digits_to_latin(doc_text(conn, doc_b, 20000))
    fields = []
    for field, pattern in prevention.FIELD_PATTERNS:
        va = sorted({(" ".join(m.groups())) for m in pattern.finditer(text_a)})
        vb = sorted({(" ".join(m.groups())) for m in pattern.finditer(text_b)})
        fields.append({
            "field": field,
            "doc_a_values": [prevention.digits_to_fa(v) for v in va],
            "doc_b_values": [prevention.digits_to_fa(v) for v in vb],
            "same": va == vb,
        })
    set_a = set(re.findall(r"[^\W\d_]{3,}", text_a))
    set_b = set(re.findall(r"[^\W\d_]{3,}", text_b))
    union = len(set_a | set_b) or 1
    similarity = round(len(set_a & set_b) / union, 3)
    differing = [f for f in fields if not f["same"]]
    return {"similarity": similarity, "fields": fields,
            "differences": differing,
            "note": "فقط تفاوت‌ها نمایش داده شده‌اند برای بررسی انسانی؛ "
                    "سامانه نمی‌گوید کدام سند درست است."}
