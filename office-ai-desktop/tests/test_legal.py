"""Phase-4 suite: statutory deadlines, document analysis, semantic search.

Layers:
1. Pure functions (legal.py): classification, fields, due-date math.
2. E2E on the real backend without Ollama: analysis + legal deadlines,
   and TF-IDF search still answering on its own (fallback honesty).
3. E2E with a FAKE Ollama (tiny stub HTTP server in this file) that only
   serves /api/tags and /api/embed with a deterministic grouped embedder:
   proves vectors get stored at ingest, and a synonym-only query finds the
   document through the semantic layer.

Run from office-ai-desktop/:  .venv/bin/python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import legal  # noqa: E402


def _call(base, method, path, body=None, raw=None, ctype="application/json"):
    data = raw if raw is not None else (
        json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body_out = e.read().decode()
        try:
            return e.code, json.loads(body_out or "{}")
        except Exception:
            return e.code, {"raw": body_out[:200]}


def _upload(base, cid, name, text):
    bd = "----sytest"
    head = (f"--{bd}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"{name}\"\r\nContent-Type: text/plain\r\n\r\n").encode()
    return _call(base, "POST", f"/api/cases/{cid}/documents",
                 raw=head + text.encode("utf-8")
                 + f"\r\n--{bd}--\r\n".encode(),
                 ctype=f"multipart/form-data; boundary={bd}")


class Server:
    def __init__(self, port, extra_env=None):
        self.tmp = tempfile.mkdtemp(prefix="sy-legal-")
        env = dict(os.environ, ASSISTANT_DATA_DIR=self.tmp)
        if extra_env:
            env.update(extra_env)
        self.base = f"http://127.0.0.1:{port}"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app",
             "--app-dir", str(ROOT / "backend"),
             "--host", "127.0.0.1", "--port", str(port)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            try:
                code, _ = _call(self.base, "GET", "/api/health")
                if code == 200:
                    return
            except Exception:
                pass
            time.sleep(0.5)
        raise RuntimeError("backend did not start")

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


PETITION = """دادخواست
خواهان: علی رضایی فرزند محمد
خوانده: شرکت آریا داده‌پرداز
خواسته: مطالبه مبلغ ۵۰۰,۰۰۰,۰۰۰ ریال بابت قرارداد خدمات به انضمام خسارت تأخیر
دلایل و منضمات: قرارداد مورخ ۱ آبان ۱۴۰۵ و رسیدهای پرداخت پیوست است.
نشانی خوانده: تهران، خیابان ولیعصر
امضا: علی رضایی"""

CONTRACT = """قرارداد ارائه خدمات پشتیبانی
طرفین قرارداد: شرکت آریا داده‌پرداز (کارفرما) و مهندس علی محمدی (پیمانکار)
موضوع قرارداد: ارائه خدمات پشتیبانی فنی نرم‌افزار
مبلغ کل قرارداد: ۵۰۰,۰۰۰,۰۰۰ ریال که در دو قسط پرداخت می‌شود.
مدت قرارداد ۶ ماه است و وجه التزام تأخیر روزانه محاسبه می‌شود.
فسخ قرارداد با اخطار کتبی ممکن است.
امضای طرفین: کارفرما و پیمانکار این قرارداد را امضا کردند."""


class TestLegalPure(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(legal.classify_document("d.txt", PETITION)[0],
                         "petition")
        self.assertEqual(legal.classify_document("c.txt", CONTRACT)[0],
                         "contract")
        self.assertEqual(legal.classify_document("x.txt", "متن نامشخص")[0],
                         "other")

    def test_fields(self):
        fields = {f["label"]: f["value"]
                  for f in legal.extract_fields("petition", PETITION)}
        self.assertIn("علی رضایی", fields["خواهان"])
        self.assertIn("آریا", fields["خوانده"])
        self.assertIn("مطالبه", fields["خواسته"])

    def test_review_labels_never_verdicts(self):
        items = legal.review_checklist("contract", CONTRACT)
        labels = {i["label"] for i in items}
        self.assertIn("وجه التزام / خسارت تأخیر", labels)
        self.assertTrue(all(isinstance(i["found"], bool) for i in items))

    def test_due_dates(self):
        entry = legal.get_entry("tajdidnazar")
        self.assertEqual(legal.compute_due(entry, date(2026, 1, 1)),
                         date(2026, 1, 21))
        divan = legal.get_entry("divan")
        self.assertEqual(
            legal.compute_due(divan, date(2026, 1, 1)).isoformat(),
            "2026-03-31")  # 11 Farvardin: three Jalali months later
        self.assertIsNone(legal.get_entry("nope"))
        self.assertEqual(len(legal.legal_options()), 9)


class TestLegalEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Server(8126)

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_analysis_and_legal_deadline(self):
        b = self.srv.base
        code, case = _call(b, "POST", "/api/cases", {"title": "حقوقی"})
        cid = case["id"]
        code, _ = _upload(b, cid, "dadkhast.txt", PETITION)
        self.assertEqual(code, 200)
        code, an = _call(b, "GET", f"/api/cases/{cid}/documents/analysis")
        item = an["items"][0]
        self.assertEqual(item["doc_type"], "petition")
        labels = {f["label"] for f in item["fields"]}
        self.assertTrue({"خواهان", "خوانده", "خواسته"} <= labels)
        self.assertIn("بازبینی", an["warning"])

        code, r = _call(b, "POST", f"/api/cases/{cid}/legal-deadline",
                        {"kind": "tajdidnazar", "notified_date": "2026-01-01"})
        self.assertEqual(code, 200)
        self.assertEqual(r["due_date"], "2026-01-21")
        self.assertTrue(r["warning"])
        dash = r["dashboard"]
        titles = [d["title"] for d in dash["deadlines"]]
        self.assertTrue(any("مهلت قانونی پیشنهادی" in x for x in titles))

        code, _ = _call(b, "POST", f"/api/cases/{cid}/legal-deadline",
                        {"kind": "bogus", "notified_date": "2026-01-01"})
        self.assertEqual(code, 400)
        code, _ = _call(b, "POST", f"/api/cases/{cid}/legal-deadline",
                        {"kind": "ejra", "notified_date": "bad"})
        self.assertEqual(code, 400)

    def test_tfidf_fallback_without_embeddings(self):
        b = self.srv.base
        code, h = _call(b, "GET", "/api/health")
        self.assertFalse(h["embed"]["available"])  # no Ollama in sandbox
        code, case = _call(b, "POST", "/api/cases", {"title": "جست‌وجو"})
        cid = case["id"]
        _upload(b, cid, "contract.txt", CONTRACT)
        code, r = _call(b, "POST", "/api/chat",
                        {"query": "مبلغ کل قرارداد چقدر است؟", "case_id": cid})
        self.assertEqual(code, 200)
        self.assertTrue(r["sources"], "TF-IDF must keep answering alone")
        code, r = _call(b, "POST", "/api/chat",
                        {"query": "zzzqqq ناشناخته", "case_id": cid})
        self.assertEqual(r["sources"], [])


# --------------------------------------------------------- fake Ollama
_GROUPS = [
    ["مبلغ", "هزینه", "قیمت", "ریال", "تومان", "پرداخت"],
    ["مهلت", "موعد", "تاریخ", "سررسید"],
    ["قرارداد", "توافق", "تعهد"],
    ["خدمات", "پشتیبانی", "آموزش"],
]


def _fake_vec(text: str) -> list[float]:
    vec = [0.0] * (len(_GROUPS) + 4)
    for tok in text.replace("،", " ").split():
        placed = False
        for gi, words in enumerate(_GROUPS):
            if any(w in tok for w in words):
                vec[gi] += 1.0
                placed = True
        if not placed:
            vec[len(_GROUPS) + (sum(map(ord, tok)) % 4)] += 0.1
    return vec


class _FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep test output clean
        pass

    def do_GET(self):
        if self.path == "/api/tags":
            body = {"models": [{"name": "bge-m3:latest"}]}
        else:
            body = {}
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/embed":
            texts = payload.get("input") or []
            if isinstance(texts, str):
                texts = [texts]
            body = {"embeddings": [_fake_vec(x) for x in texts]}
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        else:  # /api/chat etc: pretend the chat model is unavailable
            self.send_response(500)
            self.end_headers()


class TestSemanticSearch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = HTTPServer(("127.0.0.1", 11499), _FakeOllama)
        threading.Thread(target=cls.stub.serve_forever, daemon=True).start()
        cls.srv = Server(8127, {"OLLAMA_URL": "http://127.0.0.1:11499"})

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()
        cls.stub.shutdown()

    def test_synonym_query_found_via_semantics(self):
        b = self.srv.base
        code, h = _call(b, "GET", "/api/health")
        self.assertTrue(h["embed"]["available"], h["embed"])
        self.assertEqual(h["embed"]["model"], "bge-m3:latest")
        code, case = _call(b, "POST", "/api/cases", {"title": "معنایی"})
        cid = case["id"]
        code, _ = _upload(b, cid, "contract.txt", CONTRACT)
        self.assertEqual(code, 200)
        code, h = _call(b, "GET", "/api/health")
        self.assertGreater(h["embed"]["vectors"], 0,
                           "chunks must be vectorized at ingest")
        # neither هزینه nor خدمات wording as-is drives TF-IDF here; the
        # synonym groups in the stub make the semantic layer find it
        code, r = _call(b, "POST", "/api/chat",
                        {"query": "هزینه خدمات چقدر است؟", "case_id": cid})
        self.assertEqual(code, 200)
        self.assertTrue(r["sources"],
                        "semantic layer should surface the contract")
        self.assertEqual(r["sources"][0]["filename"], "contract.txt")


if __name__ == "__main__":
    unittest.main()
