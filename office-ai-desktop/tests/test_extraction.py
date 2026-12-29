"""Extraction accuracy suite (offline, stdlib unittest).

Run from office-ai-desktop/ with the project venv:
    .venv/bin/python -m unittest discover -s tests -v

Two layers:
1. Pure-function tests for date/amount finders (fast, exact).
2. End-to-end: boots the real backend on a scratch data dir, uploads a
   synthetic Persian document with KNOWN facts, and measures what the
   Prevention Engine extracted (precision/recall printed AND asserted
   on the controlled corpus).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import prevention as pv  # noqa: E402


def L(s: str) -> str:
    return pv.digits_to_latin(s)


class TestFindDates(unittest.TestCase):
    def dates(self, text):
        return [(j) for *_xy, j in
                [(a, b, g, j) for a, b, g, j in pv.find_dates(L(text))]]

    def test_numeric_jalali(self):
        self.assertEqual(self.dates("مهلت پرداخت تا ۱۴۰۵/۱۲/۱۵ است"),
                         ["1405/12/15"])

    def test_named_month(self):
        self.assertEqual(self.dates("جلسه ۱۵ اسفند ۱۴۰۵ برگزار شد"),
                         ["1405/12/15"])

    def test_spelled_day(self):
        self.assertEqual(self.dates("موعد پانزدهم اسفند ۱۴۰۵ است"),
                         ["1405/12/15"])
        self.assertEqual(self.dates("روز بیست و یکم فروردین ۱۴۰۵"),
                         ["1405/01/21"])
        self.assertEqual(self.dates("اول مهر ۱۴۰۵"), ["1405/07/01"])

    def test_two_digit_year(self):
        self.assertEqual(self.dates("سررسید ۰۵/۰۲/۱۰ می‌باشد"),
                         ["1405/02/10"])
        self.assertEqual(self.dates("قرارداد ۹۸/۱۱/۰۳"), ["1398/11/03"])

    def test_gregorian(self):
        out = pv.find_dates(L("signed 2026/03/01 ok"))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][2].isoformat(), "2026-03-01")

    def test_no_false_dates(self):
        self.assertEqual(self.dates("شماره قرارداد ۱۲۳۴۵ و کد ۶۷۸۹"), [])


class TestFindAmounts(unittest.TestCase):
    def amounts(self, text):
        return [(v, c) for _s, _e, v, c, _r in pv.find_amounts(L(text))]

    def test_plain_and_grouped(self):
        self.assertEqual(self.amounts("مبلغ ۴۵۰٬۰۰۰ تومان است"),
                         [(450000, "تومان")])
        self.assertEqual(self.amounts("مبلغ 450,000,000 ریال"),
                         [(450000000, "ریال")])

    def test_digit_multiplier(self):
        self.assertEqual(self.amounts("مبلغ کل ۵۰۰ میلیون تومان"),
                         [(500_000_000, "تومان")])
        self.assertEqual(self.amounts("۷۵۰ هزار تومان"), [(750_000, "تومان")])

    def test_spelled_amounts(self):
        self.assertEqual(self.amounts("پانصد میلیون تومان"),
                         [(500_000_000, "تومان")])
        self.assertEqual(self.amounts("دو میلیارد ریال"),
                         [(2_000_000_000, "ریال")])
        self.assertEqual(self.amounts("هفتصد و پنجاه هزار تومان"),
                         [(750_000, "تومان")])
        self.assertEqual(self.amounts("یک میلیون و دویست هزار تومان"),
                         [(1_200_000, "تومان")])

    def test_no_false_amounts(self):
        self.assertEqual(self.amounts("پنج روز مهلت داده شد"), [])
        self.assertEqual(self.amounts("میلیون تومان جایزه نیست"), [])
        self.assertEqual(self.amounts("قیمت ۳ عدد کتاب"), [])


FILLER = ("این سطر برای جدا کردن بخش‌های سند نوشته شده است و هیچ تاریخ "
          "و مبلغی در آن نیست و فقط متن خنثی برای فاصله‌گذاری است تا "
          "پنجره بررسی هر بخش جدا بماند و چیزی با بخش دیگر قاطی نشود.")


def build_doc() -> str:
    parts = [
        "قرارداد ارائه خدمات پشتیبانی",
        FILLER,
        "مبلغ کل قرارداد پانصد میلیون تومان تعیین شد.",
        FILLER,
        "مهلت پرداخت مبلغ فوق تا تاریخ ۱۴۰۵/۱۲/۱۵ می‌باشد.",
        FILLER,
        "جلسه تحویل در روز پانزدهم فروردین ۱۴۰۶ برگزار می‌شود و موعد تحویل نهایی است.",
        FILLER,
        "مبلغ دو میلیارد ریال بابت ضمانت حسن انجام کار دریافت شد.",
        FILLER,
        "سررسید چک ضمانت ۰۵/۰۲/۱۰ می‌باشد و مهلت آن قطعی است.",
    ]
    return "\n".join(parts)


def _req(method, url, payload=None, raw=None, ctype="application/json"):
    data = raw if raw is not None else (
        json.dumps(payload).encode() if payload is not None else None)
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def _upload(url, filename, content: bytes):
    boundary = "----sanadyar-test"
    head = (f"--{boundary}\r\nContent-Disposition: form-data; "
            f"name=\"file\"; filename=\"{filename}\"\r\n"
            "Content-Type: text/plain\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    return _req("POST", url, raw=head + content + tail,
                ctype=f"multipart/form-data; boundary={boundary}")


class TestEndToEnd(unittest.TestCase):
    """Boot the real app on scratch data and measure extraction."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sy-extract-")
        env = dict(os.environ, ASSISTANT_DATA_DIR=cls.tmp)
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app",
             "--app-dir", str(ROOT / "backend"),
             "--host", "127.0.0.1", "--port", "8123"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.base = "http://127.0.0.1:8123"
        for _ in range(60):
            try:
                _req("GET", cls.base + "/api/health")
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError("backend did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()

    def test_known_facts_extracted(self):
        case = _req("POST", self.base + "/api/cases",
                    {"title": "سند آزمایشی", "client": "موکل تست"})
        cid = case["id"]
        _upload(f"{self.base}/api/cases/{cid}/documents",
                "contract.txt", build_doc().encode("utf-8"))
        dash = _req("GET", f"{self.base}/api/cases/{cid}/prevention")

        def j2g(y, m, d):
            return pv.jalali_to_gregorian(y, m, d).isoformat()

        expected_dates = {j2g(1405, 12, 15), j2g(1406, 1, 15),
                          j2g(1405, 2, 10)}
        got_dates = {d["due_date"] for d in dash["deadlines"]}
        expected_amounts = {(500_000_000, "تومان"), (2_000_000_000, "ریال")}
        got_amounts = {(r["amount"], r["currency"])
                       for r in dash["receivables"]}

        tp_d = len(expected_dates & got_dates)
        tp_a = len(expected_amounts & got_amounts)
        print(f"\n[measure] deadlines: found {tp_d}/{len(expected_dates)}"
              f" expected, {len(got_dates)} extracted total")
        print(f"[measure] amounts:   found {tp_a}/{len(expected_amounts)}"
              f" expected, {len(got_amounts)} extracted total")
        self.assertTrue(expected_dates <= got_dates,
                        f"missing dates: {expected_dates - got_dates}")
        self.assertTrue(expected_amounts <= got_amounts,
                        f"missing amounts: {expected_amounts - got_amounts}")
        self.assertEqual(got_amounts, expected_amounts,
                         f"unexpected amounts: {got_amounts - expected_amounts}")


if __name__ == "__main__":
    unittest.main()
