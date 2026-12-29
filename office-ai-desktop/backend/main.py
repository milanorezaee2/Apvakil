"""Office AI Assistant — local FastAPI backend (sidecar).

Modular monolith: routes only validate input and call services below.
No business logic lives in route handlers. Fully offline at runtime;
logs never contain document text or user questions.
Env: HOST, PORT, STATIC_DIR, ASSISTANT_DATA_DIR, ASSISTANT_SESSION_TOKEN,
     OLLAMA_URL, OLLAMA_MODEL.
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import io
import json
import math
import os
import platform
import re
import secrets
import shutil
import socket
import sys
import sqlite3
import zipfile
import threading
import time
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import ai_tools
import crypto_vault
import legal
import license as license_mod
import prevention

APP_VERSION = "1.5.0"
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")

# Ollama lives on THIS machine (loopback). Never route it through a
# system proxy/VPN: urllib picks up the Windows system proxy, and many
# VPN/proxy tools then fail 127.0.0.1 - while browsers silently bypass
# localhost, so "Ollama is running" in the browser yet the app cannot
# reach it. An empty ProxyHandler means: always connect directly.
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _ollama_open(req, timeout):
    return _LOCAL_OPENER.open(req, timeout=timeout)

# ------------------------------------------------- self-healing AI engine
# The app owns its brain now: it wakes Ollama up by itself, calls
# whichever model is actually installed, and can heal itself from the
# chat screen (POST /api/system/fix-ai). The user never has to open
# Ollama by hand or hunt for status lines.

def _ollama_tags() -> tuple[bool, list[str]]:
    try:
        req = urllib.request.Request(f"{OLLAMA_URL}/api/tags")
        with _ollama_open(req, timeout=3) as resp:
            tags = json.loads(resp.read().decode("utf-8"))
        return True, [x.get("name", "") for x in tags.get("models", [])]
    except Exception:
        return False, []


def _pick_model(names: list[str]) -> str:
    """Configured model when installed, else the installed one."""
    return OLLAMA_MODEL if OLLAMA_MODEL in names else \
        (names[0] if names else OLLAMA_MODEL)


_model_cache = {"ts": 0.0, "name": ""}


def effective_model() -> str:
    now = time.time()
    if _model_cache["name"] and now - _model_cache["ts"] < 20:
        return _model_cache["name"]
    ok, names = _ollama_tags()
    name = _pick_model(names) if ok else OLLAMA_MODEL
    _model_cache.update(ts=now, name=name)
    return name


# ------------------------------------------------- semantic (embedding)
# Optional layer ON TOP of TF-IDF: when an embedding model is installed
# in Ollama (e.g. bge-m3), chunk vectors are stored locally and blended
# into retrieval. Nothing breaks without it — TF-IDF keeps answering.
_embed_cache = {"ts": 0.0, "name": None}


def _embed_model() -> str | None:
    env = os.environ.get("OLLAMA_EMBED_MODEL")
    if env:
        return env
    now = time.time()
    if now - _embed_cache["ts"] < 20:
        return _embed_cache["name"]
    ok, names = _ollama_tags()
    picked = None
    if ok:
        for name in names:  # best multilingual choice first
            if name.split(":")[0].lower().startswith("bge-m3"):
                picked = name
                break
        if not picked:
            for name in names:
                low = name.lower()
                if any(m in low for m in
                       ("embed", "bge", "mxbai", "arctic", "minilm")):
                    picked = name
                    break
    _embed_cache.update(ts=now, name=picked)
    return picked


def _embed(texts: list[str], model: str) -> list[list[float]] | None:
    try:
        payload = json.dumps({"model": model, "input": texts}).encode()
        req = urllib.request.Request(f"{OLLAMA_URL}/api/embed", data=payload,
                                     headers={"Content-Type":
                                              "application/json"})
        with _ollama_open(req, timeout=90) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        vecs = data.get("embeddings") or []
        if len(vecs) != len(texts) or not vecs:
            return None
        return [[float(x) for x in v] for v in vecs]
    except Exception:
        return None


def _index_vectors(c: sqlite3.Connection,
                   pairs: list[tuple[int, str]]) -> int:
    """Best-effort embedding of freshly ingested chunks. Never raises:
    search simply keeps using TF-IDF for chunks without a vector."""
    if not pairs:
        return 0
    model = _embed_model()
    if not model:
        return 0
    done = 0
    for i in range(0, min(len(pairs), 256), 32):
        batch = pairs[i:i + 32]
        vecs = _embed([text for _id, text in batch], model)
        if not vecs:
            break
        for (chunk_id, _text), vec in zip(batch, vecs):
            c.execute(
                "INSERT OR REPLACE INTO chunk_vectors(chunk_id,model,dim,"
                "vec) VALUES(?,?,?,?)",
                (chunk_id, model, len(vec),
                 json.dumps([round(x, 6) for x in vec])))
            done += 1
    return done


def embed_status(c: sqlite3.Connection) -> dict:
    try:
        count = c.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0]
    except Exception:
        count = 0
    model = _embed_model()
    return {"available": bool(model), "model": model or "", "vectors": count}


def _find_ollama_exe() -> str | None:
    env = os.environ.get("OLLAMA_EXE")
    if env and Path(env).exists():
        return env
    found = shutil.which("ollama")
    if found:
        return found
    candidates = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
    pf = os.environ.get("ProgramFiles")
    if pf:
        candidates.append(Path(pf) / "Ollama" / "ollama.exe")
    for c in candidates:
        if c.exists():
            return str(c)
    return None


_ollama_lock = threading.Lock()


def ensure_ollama(max_wait_s: float = 0.0) -> dict:
    """Wake Ollama up if it is asleep. Starts the installed `ollama
    serve` detached and (optionally) waits until it answers."""
    ok, _ = _ollama_tags()
    if ok:
        return {"ok": True, "started": False}
    exe = _find_ollama_exe()
    if not exe:
        return {"ok": False, "started": False, "reason": "not_installed"}
    with _ollama_lock:
        ok, _ = _ollama_tags()
        if ok:
            return {"ok": True, "started": False}
        try:
            import subprocess
            env = dict(os.environ)
            env["OLLAMA_HOST"] = OLLAMA_URL.split("://", 1)[-1]
            flags = 0
            if os.name == "nt":
                flags = (subprocess.DETACHED_PROCESS
                         | subprocess.CREATE_NEW_PROCESS_GROUP)
            subprocess.Popen([exe, "serve"], env=env,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             creationflags=flags, close_fds=True)
        except Exception:
            return {"ok": False, "started": False, "reason": "launch_failed"}
    deadline = time.time() + max(0.0, max_wait_s)
    while True:
        ok, _ = _ollama_tags()
        if ok:
            return {"ok": True, "started": True}
        if time.time() >= deadline:
            return {"ok": False, "started": True, "reason": "still_starting"}
        time.sleep(1.5)

def _total_ram_gb() -> float:
    """Total physical RAM in GB (Windows via GlobalMemoryStatusEx)."""
    try:
        if os.name == "nt":
            import ctypes

            class _MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            ms = _MS()
            ms.dwLength = ctypes.sizeof(_MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            return ms.ullTotalPhys / (1024 ** 3)
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024 ** 3)
    except Exception:
        return 16.0


TOTAL_RAM_GB = _total_ram_gb()
NUM_CTX = int(os.environ.get(
    "OLLAMA_NUM_CTX", "2048" if TOTAL_RAM_GB < 6.5 else "4096"))
DEFAULT_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
SESSION_TOKEN = os.environ.get("ASSISTANT_SESSION_TOKEN", "")


def default_data_dir() -> Path:
    env = os.environ.get("ASSISTANT_DATA_DIR")
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "OfficeAssistant" / "data"
    return Path.home() / ".local" / "share" / "OfficeAssistant" / "data"


DATA_DIR = default_data_dir()

def _configured_model() -> str:
    """Model name: env OLLAMA_MODEL > data/model.txt (written by the lite
    installer for weak PCs) > pinned default."""
    if os.environ.get("OLLAMA_MODEL"):
        return os.environ["OLLAMA_MODEL"]
    try:
        f = DATA_DIR / "model.txt"
        if f.exists():
            name = f.read_text(encoding="utf-8-sig").strip()
            if name:
                return name
    except Exception:
        pass
    return DEFAULT_MODEL


OLLAMA_MODEL = _configured_model()
DB_PATH = DATA_DIR / "app.db"
VAULT_DIR = DATA_DIR / "vault"
STATIC_DIR = Path(os.environ.get(
    "STATIC_DIR", Path(__file__).resolve().parent.parent / "src"))

_lock = threading.Lock()

# ------------------------------------------------------------ persistence
SCHEMA = """
CREATE TABLE IF NOT EXISTS cases(id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL, client TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL, filename TEXT, sha256 TEXT UNIQUE,
  chunk_count INTEGER DEFAULT 0, pages_without_text INTEGER DEFAULT 0,
  created_at TEXT);
CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id INTEGER NOT NULL, page INTEGER, ord INTEGER, text TEXT);
CREATE TABLE IF NOT EXISTS deadlines(id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER, title TEXT, due_date TEXT, due_jalali TEXT, status TEXT,
  assignee TEXT, source_document_id INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER, deadline_id INTEGER, title TEXT, assignee TEXT,
  due_date TEXT, status TEXT DEFAULT 'open', created_at TEXT);
CREATE TABLE IF NOT EXISTS receivables(id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER, amount INTEGER, amount_text TEXT, currency TEXT,
  due_date TEXT, status TEXT DEFAULT 'unpaid', source_document_id INTEGER);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS audit_events(id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER, event TEXT, detail TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS chat_messages(id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER, role TEXT, text TEXT, mode TEXT, sources TEXT,
  created_at TEXT);
CREATE TABLE IF NOT EXISTS chunk_vectors(chunk_id INTEGER PRIMARY KEY,
  model TEXT, dim INTEGER, vec TEXT);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL, display_name TEXT DEFAULT '',
  pass_hash TEXT NOT NULL, role TEXT DEFAULT 'lawyer',
  active INTEGER DEFAULT 1, created_at TEXT);
"""


def conn() -> sqlite3.Connection:
    # generous busy timeout: the startup backup thread may briefly hold
    # the file right when the user starts clicking
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init_storage() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    with conn() as c:
        c.executescript(SCHEMA)
        cols = [r[1] for r in c.execute("PRAGMA table_info(cases)")]
        if "online_allowed" not in cols:
            c.execute("ALTER TABLE cases ADD COLUMN online_allowed "
                      "INTEGER DEFAULT 0")
        acols = [r[1] for r in c.execute("PRAGMA table_info(audit_events)")]
        if "actor" not in acols:
            c.execute("ALTER TABLE audit_events ADD COLUMN actor TEXT DEFAULT ''")
        rcols = [r[1] for r in c.execute("PRAGMA table_info(receivables)")]
        if "paid_at" not in rcols:
            c.execute("ALTER TABLE receivables ADD COLUMN paid_at TEXT")
        for col, ddl in (
            ("client_phone", "TEXT DEFAULT ''"),
            ("client_national_id", "TEXT DEFAULT ''"),
            ("case_number", "TEXT DEFAULT ''"),
            ("status", "TEXT DEFAULT 'active'"),
            ("notes", "TEXT DEFAULT ''"),
        ):
            if col not in cols:
                c.execute(f"ALTER TABLE cases ADD COLUMN {col} {ddl}")


def touch_case(c: sqlite3.Connection, case_id: int) -> None:
    c.execute("UPDATE cases SET updated_at=? WHERE id=?",
              (datetime.now().isoformat(timespec="seconds"), case_id))


# -------------------------------------------------- text normalization
_DIACRITICS = re.compile(r"[ً-ٰٟـ]")  # harakat + tatweel
_CHAR_MAP = str.maketrans({"ي": "ی", "ك": "ک", "ة": "ه", "ؤ": "و",
                           "إ": "ا", "أ": "ا", "ٱ": "ا", "‌": " "})
_AR_INDIC = str.maketrans("٠١٢٣٤٥٦٧٨٩", "۰۱۲۳۴۵۶۷۸۹")


def normalize_text(text: str) -> str:
    text = text.translate(_CHAR_MAP).translate(_AR_INDIC)
    text = _DIACRITICS.sub("", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def tokenize(text: str) -> list[str]:
    latin = prevention.digits_to_latin(normalize_text(text)).lower()
    return re.findall(r"[a-z0-9]+|[^\W\d_]{2,}", latin, flags=re.UNICODE)


# --------------------------------------------------------- document IO
def extract_sections(filename: str, data: bytes) -> tuple[list[tuple[int, str]], int]:
    """Return ([(page, text)], pages_without_text)."""
    ext = Path(filename).suffix.lower()
    sections: list[tuple[int, str]] = []
    no_text = 0
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        for i, page in enumerate(reader.pages, start=1):
            text = normalize_text(page.extract_text() or "")
            if not text:
                no_text += 1
            sections.append((i, text))
    elif ext == ".docx":
        import docx
        doc = docx.Document(io.BytesIO(data))
        paras = [normalize_text(p.text) for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                paras.append(normalize_text(
                    " | ".join(cell.text for cell in row.cells)))
        sections = [(i + 1, p) for i, p in enumerate(paras) if p]
        if not sections:
            no_text = 1
    elif ext == ".xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        for idx, ws in enumerate(wb.worksheets, start=1):
            rows = []
            for row in ws.iter_rows(values_only=True):
                cells = [str(c) for c in row if c is not None]
                if cells:
                    rows.append(" | ".join(cells))
            sections.append((idx, normalize_text("\n".join(rows))))
        if not any(t for _p, t in sections):
            no_text = 1
    elif ext == ".txt":
        text = normalize_text(data.decode("utf-8", errors="replace"))
        sections = [(1, text)] if text else []
        no_text = 0 if text else 1
    else:
        raise ValueError("unsupported file type")
    return sections, no_text


def chunk_text(text: str, size: int = 550, overlap: int = 80) -> list[str]:
    chunks, start = [], 0
    text = text.strip()
    while start < len(text):
        chunks.append(text[start:start + size])
        if start + size >= len(text):
            break
        start += size - overlap
    return [c for c in chunks if c.strip()]


def ingest_document(c: sqlite3.Connection, case_id: int, filename: str,
                    data: bytes) -> dict:
    """Hash-dedup, store in vault, extract, chunk, index. Returns doc dict."""
    sha = hashlib.sha256(data).hexdigest()
    if c.execute("SELECT id FROM documents WHERE sha256=?", (sha,)).fetchone():
        raise HTTPException(409, "این فایل قبلاً بارگذاری شده است (تکراری)")
    sections, no_text = extract_sections(filename, data)
    target = VAULT_DIR / f"{sha}{Path(filename).suffix.lower()}"
    target.write_bytes(crypto_vault.encrypt_bytes(DATA_DIR, data))
    cur = c.execute(
        "INSERT INTO documents(case_id,filename,sha256,chunk_count,"
        "pages_without_text,created_at) VALUES(?,?,?,?,?,?)",
        (case_id, filename, sha, 0, no_text,
         datetime.now().isoformat(timespec="seconds")))
    doc_id, order, total = cur.lastrowid, 0, 0
    pairs: list[tuple[int, str]] = []
    for page, text in sections:
        for piece in chunk_text(text):
            order += 1
            total += 1
            ch = c.execute("INSERT INTO chunks(document_id,page,ord,text) "
                           "VALUES(?,?,?,?)",
                           (doc_id, page, order,
                            crypto_vault.encrypt_text(DATA_DIR, piece)))
            pairs.append((ch.lastrowid, piece))
    c.execute("UPDATE documents SET chunk_count=? WHERE id=?", (total, doc_id))
    try:
        _index_vectors(c, pairs)
    except Exception:
        pass  # semantic index is optional; ingestion must never fail
    touch_case(c, case_id)
    return {"id": doc_id, "filename": filename, "chunk_count": total,
            "pages_without_text": no_text,
            "needs_ocr": no_text > 0}


# ------------------------------------------------------------- retrieval
class Retriever:
    """TF-IDF cosine over chunks with a numeric/date boost (interface kept
    swappable for a future embedding-based implementation)."""

    def search(self, c: sqlite3.Connection, query: str, case_id: int | None,
               top_k: int = 6) -> list[dict]:
        sql = ("SELECT ch.id, ch.text, ch.page, d.id AS doc_id, d.filename "
               "FROM chunks ch JOIN documents d ON d.id = ch.document_id")
        params: tuple = ()
        if case_id:
            sql += " WHERE d.case_id = ?"
            params = (case_id,)
        rows = [dict(r) for r in c.execute(sql, params)]
        for r in rows:  # chunks are encrypted at rest
            r["text"] = crypto_vault.decrypt_text(DATA_DIR, r["text"])
        if not rows:
            return []
        docs_tokens = [tokenize(r["text"]) for r in rows]
        n = len(rows)
        df: Counter = Counter()
        for toks in docs_tokens:
            df.update(set(toks))
        idf = {t: math.log((n + 1) / (cnt + 1)) + 1.0 for t, cnt in df.items()}

        def vec(toks: list[str]) -> dict[str, float]:
            tf = Counter(toks)
            return {t: (cnt / max(len(toks), 1)) * idf.get(t, 1.0)
                    for t, cnt in tf.items()}

        qvec = vec(tokenize(query))
        qnorm = math.sqrt(sum(v * v for v in qvec.values())) or 1.0
        q_numbers = set(re.findall(r"\d+", prevention.digits_to_latin(query)))

        # semantic layer: stored chunk vectors, only when the office has
        # indexed any (embedding model present at ingest/backfill time)
        sem_vec, sem_by_chunk = None, {}
        try:
            ids = [r["id"] for r in rows]
            if ids:
                ph = ",".join("?" * len(ids))
                for cid_, model_, vec_ in c.execute(
                        f"SELECT chunk_id, model, vec FROM chunk_vectors "
                        f"WHERE chunk_id IN ({ph})", ids):
                    sem_by_chunk[cid_] = (model_, json.loads(vec_))
            if sem_by_chunk:
                model = _embed_model()
                if model:
                    out = _embed([query], model)
                    if out:
                        sem_vec = out[0]
        except Exception:
            sem_vec, sem_by_chunk = None, {}
        sem_norm = math.sqrt(sum(x * x for x in sem_vec)) if sem_vec else 0.0

        raw_scores = []
        for row, toks in zip(rows, docs_tokens):
            dvec = vec(toks)
            dnorm = math.sqrt(sum(v * v for v in dvec.values())) or 1.0
            raw_scores.append(sum(qvec.get(t, 0.0) * v
                                  for t, v in dvec.items()) / (qnorm * dnorm))
        tf_max = max(raw_scores) if raw_scores else 0.0

        results = []
        for (row, toks), tf_score in zip(zip(rows, docs_tokens), raw_scores):
            score = tf_score
            if sem_vec is not None:
                got = sem_by_chunk.get(row["id"])
                cos = 0.0
                if got and got[0] == model and len(got[1]) == len(sem_vec):
                    v = got[1]
                    vn = math.sqrt(sum(x * x for x in v)) or 1.0
                    cos = sum(a * b for a, b in zip(sem_vec, v)) \
                        / ((sem_norm or 1.0) * vn)
                tf_norm = (tf_score / tf_max) if tf_max else 0.0
                score = 0.45 * tf_norm + 0.55 * max(cos, 0.0)
                if tf_score <= 0 and score < 0.30:
                    score = 0.0  # weak semantic-only guesses stay out
            if q_numbers:  # numeric boost for amounts/dates questions
                text_latin = prevention.digits_to_latin(row["text"])
                hits = sum(1 for num in q_numbers if num in text_latin)
                score *= 1.0 + 0.35 * hits
                if re.search(r"(ریال|تومان)", row["text"]) and \
                        any(w in query for w in ("مبلغ", "چقدر", "هزینه")):
                    score *= 1.25
                if re.search(r"\d{4}", text_latin) and \
                        any(w in query for w in ("مهلت", "کی", "تاریخ", "موعد")):
                    score *= 1.2
            if score > 0:
                results.append({**row, "score": round(score, 4),
                                "semantic": sem_vec is not None})
        results.sort(key=lambda r: -r["score"])
        return results[:top_k]


retriever = Retriever()

# ------------------------------------------------------- online (opt-in)
def _enc(v) -> str:
    """Encrypt a PII field at rest (phone, national id, chat text)."""
    return crypto_vault.encrypt_text(DATA_DIR, str(v or ""))


def _dec(v) -> str:
    return crypto_vault.decrypt_text(DATA_DIR, str(v or ""))


def _setting(c: sqlite3.Connection, key: str, default: str = "") -> str:
    row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def online_config(c: sqlite3.Connection) -> dict:
    return {
        "enabled": _setting(c, "online_enabled", "0") == "1",
        "base_url": _setting(c, "online_base_url", "https://api.openai.com/v1"),
        "model": _setting(c, "online_model", "gpt-4o-mini"),
        "has_key": bool(_dec(_setting(c, "online_api_key"))),
        "_key": _dec(_setting(c, "online_api_key")),
    }


def case_online_allowed(c: sqlite3.Connection, case_id: int | None) -> bool:
    if not case_id:
        return False
    row = c.execute("SELECT online_allowed FROM cases WHERE id=?",
                    (case_id,)).fetchone()
    return bool(row and row[0])


def engine_for(case_id: int | None) -> str:
    """Pick the answering engine: 'online' only when the user enabled it
    AND allowed this case; otherwise local Ollama, otherwise extractive."""
    with conn() as c:
        cfg = online_config(c)
        allowed = case_online_allowed(c, case_id)
    if cfg["enabled"] and cfg["has_key"] and allowed:
        return "online"
    status = ollama_status()
    if status["available"] and status["model_present"]:
        return "llm"
    return "extractive"


def cloud_answer(query: str, sources: list[dict],
                 cfg: dict) -> str | None:
    """OpenAI-compatible chat completion. Only called in online mode."""
    context = "\n\n".join(
        f"[منبع: {s['filename']}، صفحه {s['page']}]\n{s['text']}"
        for s in sources)
    messages = [
        {"role": "system", "content":
         "تو دستیار اسناد حقوقی هستی. فقط و فقط بر اساس منابع زیر پاسخ بده. "
         "اگر پاسخ در منابع نیست، صریحاً بگو «در اسناد یافت نشد». نام فایل و "
         "شماره صفحه را ذکر کن. به فارسی پاسخ بده. هیچ تاریخ یا مبلغی را حدس نزن."},
        {"role": "user", "content": f"منابع:\n{context}\n\nپرسش: {query}"},
    ]
    payload = json.dumps({"model": cfg["model"], "messages": messages,
                          "temperature": 0.7}).encode("utf-8")
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions", data=payload,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {cfg['_key']}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]
    except Exception:
        return None


FREE_SYSTEM = (
    "تو «سندیار» هستی، یک دستیار گفت‌وگوی آزاد، صمیمی و دقیق. به فارسی ساده "
    "پاسخ بده. این گفت‌وگو آزاد است و ربطی به اسناد پرونده ندارد؛ از دانش "
    "عمومی خودت استفاده کن. اگر چیزی را نمی‌دانی، صادقانه بگو نمی‌دانم.")


def _clean_history(history) -> list[dict]:
    """Keep only the last few user/assistant turns; never log content."""
    out = []
    if isinstance(history, list):
        for item in history[-12:]:
            if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
                text = str(item.get("content") or "")[:4000]
                if text:
                    out.append({"role": item["role"], "content": text})
    return out


def cloud_free_answer(cfg: dict, messages: list[dict]) -> str | None:
    """OpenAI-compatible free chat. Only called in online mode."""
    payload = json.dumps({"model": cfg["model"], "messages": messages,
                          "temperature": 0.7}).encode("utf-8")
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions", data=payload,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {cfg['_key']}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]
    except Exception:
        return None


# ------------------------------------------------------------------ LLM
def ollama_status() -> dict:
    ok, names = _ollama_tags()
    if not ok:
        return {"available": False, "model": OLLAMA_MODEL,
                "model_present": False, "models": []}
    return {"available": True, "model": _pick_model(names),
            "model_present": bool(names), "models": names,
            "configured_model": OLLAMA_MODEL}


def llm_answer(query: str, sources: list[dict]) -> str | None:
    context = "\n\n".join(
        f"[منبع: {s['filename']}، صفحه {s['page']}]\n{s['text']}"
        for s in sources)
    messages = [
        {"role": "system", "content":
         "تو دستیار اسناد حقوقی هستی. فقط و فقط بر اساس منابع زیر پاسخ بده. "
         "اگر پاسخ در منابع نیست، صریحاً بگو «در اسناد یافت نشد». نام فایل و "
         "شماره صفحه را ذکر کن. به فارسی پاسخ بده. هیچ تاریخ یا مبلغی را حدس نزن."},
        {"role": "user", "content": f"منابع:\n{context}\n\nپرسش: {query}"},
    ]
    payload = json.dumps({"model": effective_model(), "messages": messages,
                          "stream": False,
                          "options": {"num_ctx": NUM_CTX, "temperature": 0.7}}
                         ).encode("utf-8")
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=payload,
                                 headers={"Content-Type": "application/json"})
    try:
        with _ollama_open(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data.get("message") or {}).get("content") or None
    except Exception:
        return None


def llm_free_answer(messages: list[dict]) -> str | None:
    """Free (non-document) chat with the local model via Ollama."""
    payload = json.dumps({"model": effective_model(), "messages": messages,
                          "stream": False,
                          "options": {"num_ctx": NUM_CTX, "temperature": 0.7}}
                         ).encode("utf-8")
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=payload,
                                 headers={"Content-Type": "application/json"})
    try:
        with _ollama_open(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data.get("message") or {}).get("content") or None
    except Exception:
        return None


def free_chat_reply(message: str, history, want_online: bool):
    """Free chat engine: optional online (ChatGPT-compatible) first when the
    user picked it and online mode is on; otherwise the local model.
    Returns (mode, reply|None); mode is 'online', 'llm' or 'unavailable'."""
    messages = [{"role": "system", "content": FREE_SYSTEM}]         + _clean_history(history)         + [{"role": "user", "content": message}]
    if want_online:
        with conn() as c:
            cfg = online_config(c)
        if cfg["enabled"] and cfg["has_key"]:
            answer = cloud_free_answer(cfg, messages)
            if answer:
                return "online", answer
    answer = llm_free_answer(messages)
    if answer:
        return "llm", answer
    return "unavailable", None


def extractive_answer(sources: list[dict]) -> str:
    if not sources:
        return "در اسناد یافت نشد."
    top = sources[0]
    return ("بر اساس نزدیک‌ترین بخش سند (حالت استخراجی — مدل زبانی در دسترس "
            f"نیست):\n{top['text']}")


# ------------------------------------------------------------ sample seed
SAMPLE_CONTRACT = """قرارداد ارائه خدمات پشتیبانی و آموزش نرم‌افزار

طرفین قرارداد: این قرارداد میان شرکت آریا داده‌پرداز (کارفرما) و مهندس علی محمدی (پیمانکار) منعقد می‌گردد.
موضوع قرارداد: ارائه خدمات پشتیبانی فنی و آموزش کاربران نرم‌افزار حسابداری دفتر.
مبلغ کل قرارداد: ۵۰۰,۰۰۰,۰۰۰ ریال که در دو قسط پرداخت می‌شود.
قسط اول به مبلغ ۲۰۰,۰۰۰,۰۰۰ ریال و قسط دوم به مبلغ ۳۰۰,۰۰۰,۰۰۰ ریال تعیین شده است.
مهلت پرداخت قسط اول حداکثر تا تاریخ ۱۵ اسفند ۱۴۰۵ و مهلت پرداخت قسط دوم همزمان با تحویل نهایی است.
تاریخ قرارداد: ۱ آبان ۱۴۰۵ — مدت قرارداد ۶ ماه از تاریخ امضا است.
موعد تحویل نسخه نهایی و مستندات حداکثر تا ۲۰ بهمن ۱۴۰۵ تعیین می‌شود.
فسخ: در صورت تأخیر، اخطار کتبی صادر می‌شود و پیمانکار حداکثر تا ۵ اسفند ۱۴۰۵ برای اعلام برنامه جبرانی فرصت دارد و سپس مهلت رفع نقص ۱۵ روزه آغاز می‌گردد.
پایان قرارداد: ۳۱ خرداد ۱۴۰۶ و تسویه نهایی در همان روز انجام می‌شود.
امضای طرفین: این قرارداد در دو نسخه با امضای طرفین تنظیم و مبادله شد."""

SAMPLE_MINUTES = """صورتجلسه هماهنگی دفتر — ۵ آبان ۱۴۰۵

حاضران: مدیر دفتر، منشی، آقای رضایی.
موضوع جلسه: بررسی روند پرونده‌ها و برنامه آموزش کارکنان.
تصمیم: پیگیری آموزش نرم‌افزار برای کارکنان جدید بر عهده آقای رضایی گذاشته شد.
آقای رضایی موظف است گزارش پیشرفت آموزش را حداکثر تا ۱۰ آذر ۱۴۰۵ ارائه کند.
همچنین مقرر شد فهرست قراردادهای در حال اتمام تا پایان هفته بررسی شود."""


def seed_sample(c: sqlite3.Connection) -> dict:
    title = "پرونده نمونه — قرارداد خدمات"
    existing = c.execute("SELECT id FROM cases WHERE title=?", (title,)).fetchone()
    if existing:
        case_id = existing["id"]
    else:
        cur = c.execute(
            "INSERT INTO cases(title,client,created_at,updated_at) "
            "VALUES(?,?,?,?)", (title, "شرکت آریا داده‌پرداز",
                                datetime.now().isoformat(timespec="seconds"),
                                datetime.now().isoformat(timespec="seconds")))
        case_id = cur.lastrowid
    docs = []
    for name, text in (("قرارداد-خدمات-نمونه.txt", SAMPLE_CONTRACT),
                       ("صورتجلسه-نمونه.txt", SAMPLE_MINUTES)):
        try:
            docs.append(ingest_document(c, case_id, name,
                                        text.encode("utf-8")))
        except HTTPException:
            pass  # already seeded
    prevention.extract_candidates(c, case_id)
    _audit(case_id, "document_added", "پرونده نمونه ساخته شد", db=c)
    return {"case_id": case_id, "documents": docs}


# ------------------------------------------------------------------- app
app = FastAPI(title="Office AI Assistant", version=APP_VERSION)


LICENSE_OPEN_PATHS = {"/api/health", "/api/license/status",
                      "/api/license/activate",
                      "/api/activation/online-info",
                      "/api/activation/request-online",
                      "/api/activation/online-status",
                      "/api/system/fix-ai"}


@app.middleware("http")
async def session_guard(request: Request, call_next):
    path = request.url.path
    if SESSION_TOKEN and path.startswith("/api/") \
            and path != "/api/health":
        if request.headers.get("x-session-token") != SESSION_TOKEN:
            return JSONResponse({"detail": "نشست نامعتبر است"}, status_code=401)
    if path.startswith("/api/") and path not in LICENSE_OPEN_PATHS \
            and path not in AUTH_OPEN_PATHS:
        user, err = _resolve_user(request)
        if err is not None:
            return err
        request.state.user = user
        _CURRENT_USER.set(user)
        denied = _role_denied(request.method, path, user)
        if denied is not None:
            return denied
    if path.startswith("/api/") and path not in LICENSE_OPEN_PATHS:
        try:
            with conn() as c:
                active = license_mod.status(c)["active"]
        except Exception:
            active = False
        if not active:
            return JSONResponse(
                {"detail": "برای استفاده از برنامه، کد فعال‌سازی لازم است.",
                 "code": "LICENSE_REQUIRED"}, status_code=403)
    return await call_next(request)


@app.get("/api/settings/online")
def online_settings_get():
    with conn() as c:
        cfg = online_config(c)
    return {"enabled": cfg["enabled"], "base_url": cfg["base_url"],
            "model": cfg["model"], "has_key": cfg["has_key"]}


class OnlineIn(BaseModel):
    enabled: bool = False
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    api_key: str = ""  # empty keeps the stored key


@app.post("/api/settings/online")
def online_settings_set(body: OnlineIn):
    with conn() as c:
        values = {"online_enabled": "1" if body.enabled else "0",
                  "online_base_url": body.base_url,
                  "online_model": body.model}
        if body.api_key:
            values["online_api_key"] = _enc(body.api_key)
        for k, v in values.items():
            c.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (k, v))
    _audit(None, "online_settings",
           "حالت آنلاین " + ("فعال" if body.enabled else "غیرفعال") + " شد")
    return online_settings_get()


class CaseOnlineIn(BaseModel):
    allowed: bool


@app.post("/api/cases/{case_id}/online")
def case_online_set(case_id: int, body: CaseOnlineIn):
    with conn() as c:
        c.execute("UPDATE cases SET online_allowed=? WHERE id=?",
                  (1 if body.allowed else 0, case_id))
    _audit(case_id, "case_online",
           "اجازه حالت آنلاین برای پرونده " +
           ("داده" if body.allowed else "برداشته") + " شد")
    return {"case_id": case_id, "online_allowed": body.allowed}


@app.post("/api/freechat")
def freechat(body: dict):
    """General free chat (not document-grounded). History lives only in the
    client; message text is never logged or stored server-side."""
    message = str((body or {}).get("message") or "").strip()
    if not message:
        raise HTTPException(400, "پیام خالی است.")
    mode, reply = free_chat_reply(message, (body or {}).get("history"),
                                  bool((body or {}).get("online")))
    if reply is None:
        raise HTTPException(
            503, "مدل در دسترس نیست؛ Ollama را روشن کنید یا حالت آنلاین را فعال کنید.")
    return {"reply": reply, "mode": mode}


@app.get("/api/license/status")
def license_status():
    with conn() as c:
        st = license_mod.status(c)
    if license_mod.SECRET_IS_DEFAULT:
        st["secret_warning"] = ("رمز محرمانه صدور کد هنوز مقدار پیش‌فرض است؛ "
                                "پیش از فروش حتماً آن را تغییر دهید.")
    return st


class ActivateIn(BaseModel):
    key: str


@app.post("/api/license/activate")
def license_activate(body: ActivateIn):
    with conn() as c:
        result = license_mod.activate(c, body.key)
    if not result["ok"]:
        raise HTTPException(400, result["error"])
    _audit(None, "license_activated", "برنامه با کد فعال‌سازی باز شد")
    return result["status"]

# --------------------------------------- seller server (opt-in, tiny pings)
# The app can tell the seller's server ONLY: machine code, office name,
# phone given at activation, app version, license state. Never documents,
# cases, questions or file names. With no server configured the app is
# exactly as before: fully offline, manual OA2 keys.

def _default_server_url() -> str:
    env = os.environ.get("SANADYAR_SERVER_URL", "").strip()
    if env:
        return env.rstrip("/")
    roots = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    roots.append(Path(__file__).resolve().parent)
    for root in roots:
        f = root / "server_url.txt"
        if f.exists():
            try:
                return f.read_text(encoding="utf-8").strip().splitlines()[0] \
                    .strip().rstrip("/")
            except Exception:
                pass
    return ""


def server_url(c: sqlite3.Connection) -> str:
    return (_setting(c, "server_url") or _default_server_url()).rstrip("/")


def _client_token(c: sqlite3.Connection) -> str:
    tok = _setting(c, "client_token")
    if not tok:
        import uuid as _uuid
        tok = _uuid.uuid4().hex
        c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES"
                  "('client_token', ?)", (tok,))
        c.commit()
    return tok


def _server_json(method: str, url: str, payload: dict | None = None,
                 timeout: float = 5.0) -> dict | None:
    try:
        data = json.dumps(payload).encode("utf-8") if payload is not None \
            else None
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


class OnlineActivateIn(BaseModel):
    name: str = ""
    phone: str = ""


@app.get("/api/activation/online-info")
def activation_online_info():
    with conn() as c:
        return {"available": bool(server_url(c)),
                "requested": _setting(c, "activation_requested") == "1",
                "office_name": _setting(c, "office_name"),
                "office_phone": _setting(c, "office_phone")}


@app.post("/api/activation/request-online")
def activation_request_online(body: OnlineActivateIn):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "نام شما یا نام دفتر را بنویسید.")
    with conn() as c:
        url = server_url(c)
        if not url:
            raise HTTPException(400, "سرور فروشنده تنظیم نشده است؛ از کد دستی"
                                     " استفاده کنید.")
        for k, v in (("office_name", name), ("office_phone", body.phone.strip()),
                     ("activation_requested", "1")):
            c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES"
                      "(?, ?)", (k, v))
        c.commit()
        payload = {"machine_code": license_mod.machine_code(), "name": name,
                   "phone": body.phone.strip(), "app_version": APP_VERSION,
                   "client_token": _client_token(c)}
    res = _server_json("POST", f"{url}/api/register", payload)
    if res is None:
        raise HTTPException(503, "سرور فروشنده الان جواب نمی‌دهد؛ اینترنت را"
                                 " وصل کنید و دوباره بزنید، یا از کد دستی"
                                 " استفاده کنید.")
    _audit(None, "activation_requested", "درخواست فعال‌سازی اینترنتی فرستاده شد")
    return {"ok": True, "status": res.get("status", "pending")}


@app.get("/api/activation/online-status")
def activation_online_status():
    with conn() as c:
        url = server_url(c)
        if not url:
            return {"available": False}
        token = _client_token(c)
        machine = license_mod.machine_code()
    from urllib.parse import quote
    res = _server_json(
        "GET", f"{url}/api/activation/status?machine={quote(machine)}"
               f"&token={quote(token)}")
    if res is None:
        return {"available": True, "status": "unreachable"}
    if res.get("status") == "approved" and res.get("key"):
        with conn() as c:
            result = license_mod.activate(c, res["key"])
        if result["ok"]:
            _audit(None, "license_activated",
                   "برنامه با فعال‌سازی اینترنتی باز شد")
            return {"available": True, "status": "approved",
                    "license": result["status"]}
    return {"available": True, "status": res.get("status", "unknown")}


class ServerCfgIn(BaseModel):
    server_url: str = ""
    office_name: str = ""
    office_phone: str = ""


@app.get("/api/settings/server")
def settings_server_get():
    with conn() as c:
        return {"server_url": server_url(c),
                "bundled": bool(_default_server_url()),
                "office_name": _setting(c, "office_name"),
                "office_phone": _setting(c, "office_phone")}


@app.post("/api/settings/server")
def settings_server_set(body: ServerCfgIn):
    with conn() as c:
        for k, v in (("server_url", body.server_url.strip().rstrip("/")),
                     ("office_name", body.office_name.strip()),
                     ("office_phone", body.office_phone.strip())):
            c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES"
                      "(?, ?)", (k, v))
        c.commit()
    _audit(None, "server_settings", "تنظیمات سرور فروشنده عوض شد")
    with conn() as c:
        return {"server_url": server_url(c)}


def _ping_seller_server() -> None:
    """One tiny hello at startup (best-effort, never blocks, no content)."""
    try:
        with conn() as c:
            url = server_url(c)
            if not url:
                return
            st = license_mod.status(c)
            payload = {"machine_code": st["machine_code"],
                       "app_version": APP_VERSION, "state": st["state"],
                       "plan": st.get("plan") or "",
                       "office_name": _setting(c, "office_name"),
                       "phone": _setting(c, "office_phone"),
                       "client_token": _client_token(c)}
        _server_json("POST", f"{url}/api/ping", payload, timeout=4.0)
    except Exception:
        pass


@app.post("/api/system/fix-ai")
def fix_ai():
    """One-click self-heal from inside the app: wake the local AI
    engine and answer in plain words. Touches no documents."""
    result = ensure_ollama(max_wait_s=45)
    status = ollama_status()
    ready = status["available"] and status["model_present"]
    if ready:
        msg = "موتور هوش مصنوعی آماده است؛ دوباره سؤالتان را بپرسید."
    elif result.get("reason") == "not_installed":
        msg = ("موتور هوش مصنوعی (Ollama) روی این رایانه نصب نیست؛ "
               "از فروشنده بخواهید آن را نصب کند.")
    elif status["available"]:
        msg = ("Ollama روشن است اما هیچ مدلی نصب نیست؛ "
               "از فروشنده بخواهید مدل را نصب کند.")
    else:
        msg = ("موتور در حال روشن شدن است؛ یک دقیقه صبر کنید و "
               "دوباره امتحان کنید.")
    _audit(None, "ai_fix", "روشن کردن خودکار موتور هوش مصنوعی")
    return {"ok": ready, "started": result.get("started", False),
            "ollama": status, "message": msg}


class CaseIn(BaseModel):
    title: str
    client: str = ""
    client_phone: str = ""
    client_national_id: str = ""
    case_number: str = ""


class CaseUpdate(BaseModel):
    client: str = ""
    client_phone: str = ""
    client_national_id: str = ""
    case_number: str = ""
    status: str = "active"
    notes: str = ""


class ChatIn(BaseModel):
    query: str
    case_id: int | None = None


class ConfirmIn(BaseModel):
    assignee: str | None = None


def _lan_ips() -> list[str]:
    """This machine's LAN addresses (for office sharing mode)."""
    ips: set[str] = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    return sorted(ips)


@app.get("/api/health")
def health():
    host = os.environ.get("HOST", "127.0.0.1")
    embed = {"available": False, "model": "", "vectors": 0}
    try:
        with conn() as c:
            embed = embed_status(c)
    except Exception:
        pass
    return {"status": "ok", "version": APP_VERSION,
            "ollama": ollama_status(), "embed": embed,
            "data_dir": str(DATA_DIR),
            "lan_mode": host not in ("127.0.0.1", "localhost"),
            "lan_ips": _lan_ips()}


@app.get("/api/system/check")
def system_check():
    disk = shutil.disk_usage(DATA_DIR)
    info = {"platform": platform.platform(),
            "windows_ok": platform.system() != "Windows"
            or int(platform.release() or 0) >= 10,
            "free_disk_gb": round(disk.free / 1e9, 1)}
    try:
        import ctypes
        class Mem(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = Mem()
        m.dwLength = ctypes.sizeof(Mem)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            info["total_ram_gb"] = round(m.ullTotalPhys / 1e9, 1)
            info["free_ram_gb"] = round(m.ullAvailPhys / 1e9, 1)
    except Exception:
        info["total_ram_gb"] = None
    info["ram_ok"] = (info.get("total_ram_gb") or 99) >= 8
    info["disk_ok"] = info["free_disk_gb"] >= 5
    return info


@app.get("/api/cases")
def list_cases():
    with conn() as c:
        rows = c.execute(
            "SELECT cs.*, (SELECT COUNT(*) FROM documents d "
            "WHERE d.case_id=cs.id) AS doc_count FROM cases cs "
            "ORDER BY cs.updated_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["client_phone"] = _dec(d.get("client_phone"))
            d["client_national_id"] = _dec(d.get("client_national_id"))
            out.append(d)
        return out


def _digits_only(v: str) -> str:
    return re.sub(r"\D", "", prevention.digits_to_latin(str(v or "")))


def find_conflicts(c: sqlite3.Connection, client: str = "", phone: str = "",
                   national_id: str = "", exclude_id: int | None = None
                   ) -> list[dict]:
    """Possible conflict of interest: the same person already appears in
    another case (same national id / phone / exact client name). This is
    only a heads-up for a human to review — never a verdict."""
    np_ = _digits_only(phone)
    np_ = np_[-10:] if len(np_) > 10 else np_
    nn = _digits_only(national_id)
    nc = normalize_text(client or "")
    if not (np_ or nn or nc):
        return []
    out = []
    for row in c.execute(
            "SELECT id,title,client,client_phone,client_national_id "
            "FROM cases"):
        if exclude_id and row[0] == exclude_id:
            continue
        matched = []
        if nn and _digits_only(_dec(row[4])) == nn:
            matched.append("کد ملی")
        dp = _digits_only(_dec(row[3]))
        dp = dp[-10:] if len(dp) > 10 else dp
        if np_ and dp == np_:
            matched.append("تلفن")
        if nc and normalize_text(row[2] or "") == nc:
            matched.append("نام موکل")
        if matched:
            out.append({"case_id": row[0], "title": row[1],
                        "client": row[2], "matched": matched})
    return out


@app.post("/api/cases")
def create_case(body: CaseIn):
    now = datetime.now().isoformat(timespec="seconds")
    with conn() as c:
        cur = c.execute(
            "INSERT INTO cases(title,client,client_phone,client_national_id,"
            "case_number,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (body.title, body.client, _enc(body.client_phone),
             _enc(body.client_national_id), body.case_number, now, now))
        new_id = cur.lastrowid
        conflicts = find_conflicts(c, body.client, body.client_phone,
                                   body.client_national_id, exclude_id=new_id)
        _audit(new_id, "case_created", f"پرونده «{body.title}» ساخته شد", db=c)
        return {"id": new_id, "title": body.title, "client": body.client,
                "conflicts": conflicts}


# ------------------------------------------------- case package (export/import)
def build_case_package(case_id: int) -> bytes:
    """Zip one case with EVERYTHING: record fields, original files,
    deadlines, tasks, receivables and chat history. No secrets inside."""
    with conn() as c:
        case = c.execute("SELECT * FROM cases WHERE id=?",
                         (case_id,)).fetchone()
        if not case:
            raise HTTPException(404, "پرونده پیدا نشد.")
        docs = [dict(r) for r in c.execute(
            "SELECT * FROM documents WHERE case_id=? ORDER BY id",
            (case_id,))]
        payload = {
            "app": "SanadYar", "kind": "case-package", "version": 1,
            "case": {**{k: case[k] for k in (
                "title", "client", "case_number", "status", "notes")},
                     "client_phone": _dec(case["client_phone"]),
                     "client_national_id": _dec(case["client_national_id"])},
            "documents": [{"id": d["id"], "filename": d["filename"],
                           "zip": f"files/{i}"}
                          for i, d in enumerate(docs)],
            "deadlines": [dict(r) for r in c.execute(
                "SELECT * FROM deadlines WHERE case_id=? ORDER BY id",
                (case_id,))],
            "tasks": [dict(r) for r in c.execute(
                "SELECT * FROM tasks WHERE case_id=? ORDER BY id",
                (case_id,))],
            "receivables": [dict(r) for r in c.execute(
                "SELECT * FROM receivables WHERE case_id=? ORDER BY id",
                (case_id,))],
            "chat": [{**dict(r), "text": _dec(dict(r)["text"])}
                     for r in c.execute(
                "SELECT role,text,mode,sources FROM chat_messages "
                "WHERE case_id=? ORDER BY id", (case_id,))],
        }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("case.json", json.dumps(payload, ensure_ascii=False,
                                           indent=1))
        for i, d in enumerate(docs):
            vault_file = next(VAULT_DIR.glob(f"{d['sha256']}.*"), None)
            if vault_file:
                z.writestr(f"files/{i}", crypto_vault.decrypt_bytes(
                    DATA_DIR, vault_file.read_bytes()))
    return buf.getvalue()


def _import_one_document(c: sqlite3.Connection, case_id: int,
                           filename: str, blob: bytes) -> int | None:
    """Insert one document into the new case. On a global hash duplicate,
    copy the existing document's chunks under a derived unique key so the
    imported case is fully self-contained."""
    sha = hashlib.sha256(blob).hexdigest()
    existing = c.execute("SELECT * FROM documents WHERE sha256=?",
                         (sha,)).fetchone()
    if not existing:
        try:
            return ingest_document(c, case_id, filename, blob)["id"]
        except (HTTPException, ValueError):
            return None
    new_sha = f"{sha}#{case_id}"
    k = 2
    while c.execute("SELECT 1 FROM documents WHERE sha256=?",
                    (new_sha,)).fetchone():
        new_sha = f"{sha}#{case_id}-{k}"
        k += 1
    cur = c.execute(
        "INSERT INTO documents(case_id,filename,sha256,chunk_count,"
        "pages_without_text,created_at) VALUES(?,?,?,?,?,?)",
        (case_id, filename, new_sha, existing["chunk_count"],
         existing["pages_without_text"],
         datetime.now().isoformat(timespec="seconds")))
    new_id = cur.lastrowid
    c.execute("INSERT INTO chunks(document_id,page,ord,text) "
              "SELECT ?,page,ord,text FROM chunks WHERE document_id=?",
              (new_id, existing["id"]))
    vault_file = next(VAULT_DIR.glob(f"{sha}.*"), None)
    if vault_file:
        (VAULT_DIR / f"{new_sha}{vault_file.suffix}").write_bytes(
            vault_file.read_bytes())
    return new_id


def import_case_package(data: bytes) -> dict:
    """Create a NEW case from a package built by build_case_package."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        payload = json.loads(zf.read("case.json").decode("utf-8"))
    except Exception:
        raise HTTPException(400, "فایل بسته معتبر نیست.")
    if payload.get("app") != "SanadYar" or payload.get("kind") != "case-package":
        raise HTTPException(400, "این فایل، بسته پرونده سندیار نیست.")
    ci = payload.get("case") or {}
    now = datetime.now().isoformat(timespec="seconds")
    with _lock, conn() as c:
        cur = c.execute(
            "INSERT INTO cases(title,client,client_phone,client_national_id,"
            "case_number,status,notes,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (ci.get("title") or "پرونده واردشده", ci.get("client") or "",
             _enc(ci.get("client_phone")), _enc(ci.get("client_national_id")),
             ci.get("case_number") or "", ci.get("status") or "active",
             ci.get("notes") or "", now, now))
        case_id = cur.lastrowid
        doc_map: dict = {}
        for d in payload.get("documents", []):
            try:
                blob = zf.read(d.get("zip") or "")
            except Exception:
                continue
            new_id = _import_one_document(c, case_id,
                                          d.get("filename") or "file", blob)
            if new_id:
                doc_map[d.get("id")] = new_id
        deadline_map: dict = {}
        for dl in payload.get("deadlines", []):
            cur = c.execute(
                "INSERT INTO deadlines(case_id,title,due_date,due_jalali,"
                "status,assignee,source_document_id,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (case_id, dl.get("title"), dl.get("due_date"),
                 dl.get("due_jalali"), dl.get("status"),
                 dl.get("assignee"),
                 doc_map.get(dl.get("source_document_id")), now))
            deadline_map[dl.get("id")] = cur.lastrowid
        for tk in payload.get("tasks", []):
            c.execute(
                "INSERT INTO tasks(case_id,deadline_id,title,assignee,"
                "due_date,status,created_at) VALUES(?,?,?,?,?,?,?)",
                (case_id, deadline_map.get(tk.get("deadline_id")),
                 tk.get("title"), tk.get("assignee"), tk.get("due_date"),
                 tk.get("status") or "open", now))
        for rv in payload.get("receivables", []):
            c.execute(
                "INSERT INTO receivables(case_id,amount,amount_text,currency,"
                "due_date,status,source_document_id) VALUES(?,?,?,?,?,?,?)",
                (case_id, rv.get("amount"), rv.get("amount_text"),
                 rv.get("currency"), rv.get("due_date"),
                 rv.get("status") or "unpaid",
                 doc_map.get(rv.get("source_document_id"))))
        for msg in payload.get("chat", []):
            c.execute(
                "INSERT INTO chat_messages(case_id,role,text,mode,sources,"
                "created_at) VALUES(?,?,?,?,?,?)",
                (case_id, msg.get("role"), _enc(msg.get("text")),
                 msg.get("mode"), msg.get("sources"), now))
        touch_case(c, case_id)
        _audit(case_id, "case_imported", db=c)
    return {"id": case_id, "documents": len(doc_map)}


@app.get("/api/cases/{case_id}/export")
def export_case(case_id: int):
    from fastapi.responses import Response
    from urllib.parse import quote
    data = build_case_package(case_id)
    return Response(content=data, media_type="application/zip", headers={
        "Content-Disposition":
            f"attachment; filename*=UTF-8''{quote(f'SanadYar-case-{case_id}.zip')}"})


@app.post("/api/cases/import")
async def import_case(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > 500 * 1024 * 1024:
        raise HTTPException(413, "فایل بسته بیش از حد بزرگ است.")
    return import_case_package(data)


@app.patch("/api/cases/{case_id}")
def update_case(case_id: int, body: CaseUpdate):
    """Edit the client/case record (phone, national id, case number,
    status, notes). Route only validates; values stored as given."""
    if body.status not in ("active", "closed", "archived"):
        raise HTTPException(400, "وضعیت نامعتبر است.")
    now = datetime.now().isoformat(timespec="seconds")
    with conn() as c:
        row = c.execute("SELECT id FROM cases WHERE id=?",
                        (case_id,)).fetchone()
        if not row:
            raise HTTPException(404, "پرونده پیدا نشد.")
        c.execute(
            "UPDATE cases SET client=?, client_phone=?, client_national_id=?, "
            "case_number=?, status=?, notes=?, updated_at=? WHERE id=?",
            (body.client, _enc(body.client_phone),
             _enc(body.client_national_id),
             body.case_number, body.status, body.notes, now, case_id))
        conflicts = find_conflicts(c, body.client, body.client_phone,
                                   body.client_national_id,
                                   exclude_id=case_id)
        _audit(case_id, "case_updated", db=c)
    return {"updated": True, "conflicts": conflicts}


@app.delete("/api/cases/{case_id}")
def delete_case(case_id: int):
    with conn() as c:
        doc_ids = [r[0] for r in c.execute(
            "SELECT id FROM documents WHERE case_id=?", (case_id,))]
        for did in doc_ids:
            c.execute("DELETE FROM chunk_vectors WHERE chunk_id IN "
                      "(SELECT id FROM chunks WHERE document_id=?)", (did,))
            c.execute("DELETE FROM chunks WHERE document_id=?", (did,))
        for tbl in ("documents", "deadlines", "tasks", "receivables"):
            c.execute(f"DELETE FROM {tbl} WHERE case_id=?", (case_id,))
        c.execute("DELETE FROM cases WHERE id=?", (case_id,))
    return {"deleted": True}


@app.get("/api/cases/{case_id}/documents")
def list_documents(case_id: int):
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM documents WHERE case_id=? ORDER BY created_at DESC",
            (case_id,))]


@app.post("/api/cases/{case_id}/documents")
async def upload_document(case_id: int, file: UploadFile = File(...)):
    data = await file.read()
    with _lock, conn() as c:
        if not c.execute("SELECT 1 FROM cases WHERE id=?", (case_id,)).fetchone():
            raise HTTPException(404, "پرونده یافت نشد")
        try:
            doc = ingest_document(c, case_id, file.filename or "file", data)
        except ValueError:
            raise HTTPException(
                415, "فرمت پشتیبانی نمی‌شود (PDF, DOCX, XLSX, TXT)")
        extraction = prevention.extract_candidates(c, case_id)
        # NOTE: this audit must stay INSIDE the transaction — writing on
        # the connection after the block leaves a dangling transaction
        # that write-locks the whole database.
        _audit(case_id, "document_added", f"سند «{file.filename}» بارگذاری شد", db=c)
    return {**doc, "extraction": extraction}


@app.get("/api/documents/{doc_id}/file")
def document_file(doc_id: int):
    """View/download the original uploaded file (decrypted on the fly)."""
    from fastapi.responses import Response
    with conn() as c:
        row = c.execute("SELECT * FROM documents WHERE id=?",
                        (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, "سند یافت نشد")
    vault_file = next(VAULT_DIR.glob(f"{row['sha256']}.*"), None)
    if not vault_file:
        raise HTTPException(404, "فایل اصلی یافت نشد")
    media = {".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8",
             ".docx": "application/vnd.openxmlformats-officedocument."
                      "wordprocessingml.document",
             ".xlsx": "application/vnd.openxmlformats-officedocument."
                      "spreadsheetml.sheet"}.get(vault_file.suffix.lower(),
                                                 "application/octet-stream")
    data = crypto_vault.decrypt_bytes(DATA_DIR, vault_file.read_bytes())
    from urllib.parse import quote
    return Response(content=data, media_type=media, headers={
        "Content-Disposition":
            f"inline; filename*=UTF-8''{quote(row['filename'])}"})


class DeadlineIn(BaseModel):
    title: str
    due_date: str  # Gregorian ISO, e.g. 2027-03-06
    assignee: str | None = None


@app.post("/api/cases/{case_id}/deadlines")
def create_deadline(case_id: int, body: DeadlineIn):
    with conn() as c:
        jalali = prevention.gregorian_to_jalali(
            datetime.fromisoformat(body.due_date).date())
        cur = c.execute(
            "INSERT INTO deadlines(case_id,title,due_date,due_jalali,status,"
            "assignee,source_document_id,created_at) VALUES(?,?,?,?,'confirmed',"
            "?,NULL,?)",
            (case_id, body.title, body.due_date, jalali, body.assignee,
             datetime.now().isoformat(timespec="seconds")))
        touch_case(c, case_id)
        _audit(case_id, "deadline_added", f"مهلت دستی «{body.title}» ساخته شد", db=c)
        return {"id": cur.lastrowid,
                "dashboard": prevention.build_dashboard(c, case_id)}


class DeadlineEdit(BaseModel):
    title: str | None = None
    due_date: str | None = None
    assignee: str | None = None


@app.put("/api/deadlines/{deadline_id}")
def edit_deadline(deadline_id: int, body: DeadlineEdit):
    with conn() as c:
        row = c.execute("SELECT * FROM deadlines WHERE id=?",
                        (deadline_id,)).fetchone()
        if not row:
            raise HTTPException(404, "مهلت یافت نشد")
        jalali = row["due_jalali"]
        if body.due_date:
            jalali = prevention.gregorian_to_jalali(
                datetime.fromisoformat(body.due_date).date())
        c.execute(
            "UPDATE deadlines SET title=?, due_date=?, due_jalali=?, "
            "assignee=? WHERE id=?",
            (body.title or row["title"], body.due_date or row["due_date"],
             jalali, body.assignee if body.assignee is not None
             else row["assignee"], deadline_id))
        touch_case(c, row["case_id"])
        _audit(row["case_id"], "deadline_edited",
               f"مهلت «{body.title or row['title']}» ویرایش شد", db=c)
        return {"updated": True,
                "dashboard": prevention.build_dashboard(c, row["case_id"])}


@app.delete("/api/deadlines/{deadline_id}")
def remove_deadline(deadline_id: int):
    with conn() as c:
        row = c.execute("SELECT case_id, title FROM deadlines WHERE id=?",
                        (deadline_id,)).fetchone()
        if not row:
            raise HTTPException(404, "مهلت یافت نشد")
        c.execute("DELETE FROM deadlines WHERE id=?", (deadline_id,))
        _audit(row[0], "deadline_deleted", f"مهلت «{row[1]}» حذف شد", db=c)
        return {"deleted": True,
                "dashboard": prevention.build_dashboard(c, row[0])}


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int):
    with conn() as c:
        c.execute("DELETE FROM chunk_vectors WHERE chunk_id IN "
                  "(SELECT id FROM chunks WHERE document_id=?)", (doc_id,))
        c.execute("DELETE FROM chunks WHERE document_id=?", (doc_id,))
        c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
    return {"deleted": True}


@app.post("/api/cases/{case_id}/sample")
def create_sample(case_id: int | None = None):
    with _lock, conn() as c:
        return seed_sample(c)


def _audit(case_id: int | None, event: str, detail: str = "",
           db: sqlite3.Connection | None = None) -> None:
    """Activity log WITHOUT document text (privacy rule)."""
    user = _CURRENT_USER.get(None)
    actor = ""
    if user:
        actor = user.get("display_name") or user.get("username") or ""
    sql = ("INSERT INTO audit_events(case_id,event,detail,actor,created_at) "
           "VALUES(?,?,?,?,?)")
    params = (case_id, event, detail, actor,
              datetime.now().isoformat(timespec="seconds"))
    try:
        if db is not None:
            db.execute(sql, params)
        else:
            with conn() as c:
                c.execute(sql, params)
    except Exception:
        pass


@app.get("/api/cases/{case_id}/audit")
def audit_list(case_id: int):
    with conn() as c:
        rows = c.execute(
            "SELECT event,detail,actor,created_at FROM audit_events "
            "WHERE case_id=? OR case_id IS NULL ORDER BY id DESC LIMIT 100",
            (case_id,)).fetchall()
    return [{"event": r[0], "detail": r[1], "actor": r[2],
             "created_at": r[3]} for r in rows]


def _save_chat(case_id: int | None, role: str, text: str,
               mode: str = "", sources: list | None = None) -> None:
    try:
        with conn() as c:
            c.execute(
                "INSERT INTO chat_messages(case_id,role,text,mode,sources,"
                "created_at) VALUES(?,?,?,?,?,?)",
                (case_id, role, _enc(text), mode,
                 json.dumps(sources or [], ensure_ascii=False),
                 datetime.now().isoformat(timespec="seconds")))
    except Exception:
        pass  # history must never break answering


@app.get("/api/cases/{case_id}/chat")
def chat_history(case_id: int):
    with conn() as c:
        rows = c.execute(
            "SELECT role,text,mode,sources,created_at FROM chat_messages "
            "WHERE case_id=? ORDER BY id", (case_id,)).fetchall()
    out = []
    for r in rows:
        try:
            src = json.loads(r[3] or "[]")
        except Exception:
            src = []
        out.append({"role": r[0], "text": _dec(r[1]), "mode": r[2],
                    "sources": src, "created_at": r[4]})
    return out


@app.post("/api/chat/stream")
def chat_stream(body: ChatIn):
    """Server-sent events: {type:sources} then {type:delta}... {type:done}.
    Streams Ollama tokens word-by-word; falls back to extractive text."""
    from fastapi.responses import StreamingResponse

    with conn() as c:
        sources = retriever.search(c, body.query, body.case_id)
        needs_ocr = False
        if body.case_id:
            needs_ocr = bool(c.execute(
                "SELECT 1 FROM documents WHERE case_id=? AND "
                "pages_without_text>0", (body.case_id,)).fetchone())
    citations = [{"filename": s["filename"], "page": s["page"],
                  "document_id": s["doc_id"], "score": s["score"],
                  "text": s["text"][:300]} for s in sources]
    _save_chat(body.case_id, "user", body.query)

    def events():
        yield "data: " + json.dumps(
            {"type": "sources", "sources": citations,
             "needs_ocr": needs_ocr}, ensure_ascii=False) + "\n\n"
        answer_parts: list[str] = []
        mode = "extractive"
        streamed = False
        if sources and engine_for(body.case_id) == "online":
            with conn() as c:
                cfg = online_config(c)
            context = "\n\n".join(
                f"[منبع: {s['filename']}، صفحه {s['page']}]\n{s['text']}"
                for s in sources)
            payload = json.dumps({
                "model": cfg["model"], "stream": True, "temperature": 0.7,
                "messages": [
                    {"role": "system", "content":
                     "تو دستیار اسناد حقوقی هستی. فقط و فقط بر اساس منابع زیر "
                     "پاسخ بده. اگر پاسخ در منابع نیست، صریحاً بگو «در اسناد "
                     "یافت نشد». نام فایل و شماره صفحه را ذکر کن. به فارسی "
                     "پاسخ بده. هیچ تاریخ یا مبلغی را حدس نزن."},
                    {"role": "user",
                     "content": f"منابع:\n{context}\n\nپرسش: {body.query}"}],
            }).encode("utf-8")
            req = urllib.request.Request(
                cfg["base_url"].rstrip("/") + "/chat/completions",
                data=payload,
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {cfg['_key']}"})
            try:
                with urllib.request.urlopen(req, timeout=300) as resp:
                    for line in resp:
                        text_line = line.decode("utf-8").strip()
                        if not text_line.startswith("data:"):
                            continue
                        data_str = text_line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            obj = json.loads(data_str)
                            delta = obj["choices"][0].get("delta", {}) \
                                .get("content", "")
                        except Exception:
                            continue
                        if delta:
                            streamed = True
                            mode = "online"
                            answer_parts.append(delta)
                            yield "data: " + json.dumps(
                                {"type": "delta", "text": delta},
                                ensure_ascii=False) + "\n\n"
            except Exception:
                streamed = False  # fall through to local/extractive
        status = ollama_status()
        if sources and status["available"] and status["model_present"]:
            context = "\n\n".join(
                f"[منبع: {s['filename']}، صفحه {s['page']}]\n{s['text']}"
                for s in sources)
            payload = json.dumps({
                "model": effective_model(), "stream": True,
                "messages": [
                    {"role": "system", "content":
                     "تو دستیار اسناد حقوقی هستی. فقط و فقط بر اساس منابع زیر "
                     "پاسخ بده. اگر پاسخ در منابع نیست، صریحاً بگو «در اسناد "
                     "یافت نشد». نام فایل و شماره صفحه را ذکر کن. به فارسی "
                     "پاسخ بده. هیچ تاریخ یا مبلغی را حدس نزن."},
                    {"role": "user",
                     "content": f"منابع:\n{context}\n\nپرسش: {body.query}"}],
                "options": {"num_ctx": NUM_CTX, "temperature": 0.7},
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{OLLAMA_URL}/api/chat", data=payload,
                headers={"Content-Type": "application/json"})
            try:
                with _ollama_open(req, timeout=300) as resp:
                    for line in resp:
                        try:
                            obj = json.loads(line.decode("utf-8"))
                        except Exception:
                            continue
                        delta = (obj.get("message") or {}).get("content", "")
                        if delta:
                            streamed = True
                            mode = "llm"
                            answer_parts.append(delta)
                            yield "data: " + json.dumps(
                                {"type": "delta", "text": delta},
                                ensure_ascii=False) + "\n\n"
                        if obj.get("done"):
                            break
            except Exception:
                streamed = False
        if not streamed:
            text = extractive_answer(sources) if sources \
                else "در اسناد یافت نشد."
            answer_parts = [text]
            yield "data: " + json.dumps(
                {"type": "delta", "text": text}, ensure_ascii=False) + "\n\n"
        full = "".join(answer_parts)
        _save_chat(body.case_id, "bot", full, mode, citations)
        yield "data: " + json.dumps(
            {"type": "done", "mode": mode}, ensure_ascii=False) + "\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.post("/api/chat")
def chat(body: ChatIn):
    with conn() as c:
        sources = retriever.search(c, body.query, body.case_id)
    citations = [{"filename": s["filename"], "page": s["page"],
                  "document_id": s["doc_id"], "score": s["score"],
                  "text": s["text"][:300]} for s in sources]
    with conn() as c:
        needs_ocr = False
        if body.case_id:
            needs_ocr = bool(c.execute(
                "SELECT 1 FROM documents WHERE case_id=? AND "
                "pages_without_text>0", (body.case_id,)).fetchone())
    if not sources:
        _save_chat(body.case_id, "user", body.query)
        _save_chat(body.case_id, "bot", "در اسناد یافت نشد.", "none", [])
        return {"answer": "در اسناد یافت نشد.", "sources": [], "mode": "none",
                "needs_ocr": needs_ocr}
    answer, mode = None, "extractive"
    engine = engine_for(body.case_id)
    if engine == "online":
        with conn() as c:
            cfg = online_config(c)
        answer = cloud_answer(body.query, sources, cfg)
        if answer:
            mode = "online"
    if not answer and engine in ("llm", "online"):
        # online failure falls back to the local model automatically
        answer = llm_answer(body.query, sources)
        if answer:
            mode = "llm"
    if not answer:
        answer = extractive_answer(sources)
    _save_chat(body.case_id, "user", body.query)
    _save_chat(body.case_id, "bot", answer, mode, citations)
    return {"answer": answer, "sources": citations, "mode": mode,
            "needs_ocr": needs_ocr}


@app.get("/api/cases/{case_id}/prevention")
def prevention_dashboard(case_id: int):
    with conn() as c:
        if not c.execute("SELECT 1 FROM cases WHERE id=?", (case_id,)).fetchone():
            raise HTTPException(404, "پرونده یافت نشد")
        dash = prevention.build_dashboard(c, case_id)
        names = {r["id"]: r["filename"] for r in c.execute(
            "SELECT id, filename FROM documents WHERE case_id=?", (case_id,))}
    for group in ("deadlines", "receivables"):
        for item in dash[group]:
            item["source_filename"] = names.get(item.get("source_document_id"))
    return dash


@app.post("/api/cases/{case_id}/prevention/extract")
def prevention_extract(case_id: int):
    with conn() as c:
        if not c.execute("SELECT 1 FROM cases WHERE id=?", (case_id,)).fetchone():
            raise HTTPException(404, "پرونده یافت نشد")
        result = prevention.extract_candidates(c, case_id)
        return {**result, "dashboard": prevention.build_dashboard(c, case_id)}


@app.post("/api/deadlines/{deadline_id}/confirm")
def confirm_deadline(deadline_id: int, body: ConfirmIn):
    with conn() as c:
        row = c.execute("SELECT * FROM deadlines WHERE id=?",
                        (deadline_id,)).fetchone()
        if not row:
            raise HTTPException(404, "مهلت یافت نشد")
        c.execute("UPDATE deadlines SET status='confirmed', assignee=? "
                  "WHERE id=?", (body.assignee, deadline_id))
        task_id = None
        if body.assignee:
            cur = c.execute(
                "INSERT INTO tasks(case_id,deadline_id,title,assignee,due_date,"
                "status,created_at) VALUES(?,?,?,?,?,'open',?)",
                (row["case_id"], deadline_id,
                 f"پیگیری: {row['title']}", body.assignee, row["due_date"],
                 datetime.now().isoformat(timespec="seconds")))
            task_id = cur.lastrowid
        touch_case(c, row["case_id"])
        _audit(row["case_id"], "deadline_confirmed",
               f"مهلت «{row['title']}» تأیید شد"
               + (f" — مسئول: {body.assignee}" if body.assignee else ""), db=c)
        return {"confirmed": True, "task_id": task_id,
                "dashboard": prevention.build_dashboard(c, row["case_id"])}


@app.post("/api/deadlines/{deadline_id}/reject")
def reject_deadline(deadline_id: int):
    with conn() as c:
        row = c.execute("SELECT case_id FROM deadlines WHERE id=?",
                        (deadline_id,)).fetchone()
        if not row:
            raise HTTPException(404, "مهلت یافت نشد")
        c.execute("UPDATE deadlines SET status='rejected' WHERE id=?",
                  (deadline_id,))
        return {"rejected": True,
                "dashboard": prevention.build_dashboard(c, row[0])}


class TaskIn(BaseModel):
    title: str
    assignee: str = ""
    due_date: str | None = None


@app.post("/api/cases/{case_id}/tasks")
def create_task(case_id: int, body: TaskIn):
    with conn() as c:
        cur = c.execute(
            "INSERT INTO tasks(case_id,deadline_id,title,assignee,due_date,"
            "status,created_at) VALUES(?,NULL,?,?,?,'open',?)",
            (case_id, body.title, body.assignee, body.due_date,
             datetime.now().isoformat(timespec="seconds")))
        touch_case(c, case_id)
        return {"id": cur.lastrowid,
                "dashboard": prevention.build_dashboard(c, case_id)}


@app.post("/api/tasks/{task_id}/done")
def done_task(task_id: int):
    with conn() as c:
        row = c.execute("SELECT case_id FROM tasks WHERE id=?",
                        (task_id,)).fetchone()
        if not row:
            raise HTTPException(404, "وظیفه یافت نشد")
        c.execute("UPDATE tasks SET status='done' WHERE id=?", (task_id,))
        touch_case(c, row[0])
        _audit(row[0], "task_done", f"وظیفه #{task_id} انجام شد", db=c)
        return {"done": True, "dashboard": prevention.build_dashboard(c, row[0])}


@app.post("/api/receivables/{recv_id}/paid")
def pay_receivable(recv_id: int):
    with conn() as c:
        row = c.execute("SELECT case_id FROM receivables WHERE id=?",
                        (recv_id,)).fetchone()
        if not row:
            raise HTTPException(404, "مبلغ یافت نشد")
        c.execute("UPDATE receivables SET status='paid', paid_at=? "
                  "WHERE id=?",
                  (datetime.now().isoformat(timespec="seconds"), recv_id))
        touch_case(c, row[0])
        _audit(row[0], "receivable_paid", f"دریافتنی #{recv_id} پرداخت شد", db=c)
        return {"paid": True, "dashboard": prevention.build_dashboard(c, row[0])}


# --------------------------------------- auth, users & roles (phase 3)
# Two modes:
#  * legacy single-password mode (no user rows yet): the shared app
#    password unlocks everything and the "user" is a synthetic مدیر.
#  * team mode (users exist): username+password login, per-user token,
#    roles مدیر/وکیل/منشی enforced in middleware. Sessions live in memory;
#    a restart simply asks everyone to log in again.
_unlocked = False
AUTH_OPEN_PATHS = {"/api/auth/status", "/api/auth/login"}

USER_ROLES = {"admin": "مدیر", "lawyer": "وکیل", "secretary": "منشی"}
_sessions: dict[str, int] = {}  # user token -> user id
_CURRENT_USER: "contextvars.ContextVar[dict | None]" = \
    contextvars.ContextVar("current_user", default=None)

_PBKDF2_ITERS = 210_000


def _pw_hash(password: str, salt: str) -> str:
    """Legacy salted SHA-256 (kept only to verify old passwords)."""
    return hashlib.sha256(f"{salt}:{password}".encode()).hexdigest()


def _pw_store(password: str) -> str:
    salt = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(),
                             bytes.fromhex(salt), _PBKDF2_ITERS).hex()
    return f"pbkdf2${_PBKDF2_ITERS}${salt}${dk}"


def _pw_verify(password: str, stored: str) -> bool:
    if stored.startswith("pbkdf2$"):
        try:
            _, iters, salt, dk = stored.split("$")
            cand = hashlib.pbkdf2_hmac(
                "sha256", password.encode(), bytes.fromhex(salt),
                int(iters)).hex()
            return hmac.compare_digest(cand, dk)
        except Exception:
            return False
    salt, _, digest = stored.partition("$")
    return hmac.compare_digest(_pw_hash(password, salt), digest)


def _legacy_user() -> dict:
    return {"id": 0, "username": "مدیر", "display_name": "مدیر دفتر",
            "role": "admin", "role_fa": "مدیر", "active": True,
            "legacy": True}


def _user_public(row) -> dict:
    d = dict(row)
    return {"id": d["id"], "username": d["username"],
            "display_name": d.get("display_name") or d["username"],
            "role": d["role"],
            "role_fa": USER_ROLES.get(d["role"], d["role"]),
            "active": bool(d.get("active", 1))}


def _resolve_user(request: Request):
    """(user, None) when authorized, else (None, error response)."""
    try:
        with conn() as c:
            row = c.execute("SELECT * FROM users LIMIT 1").fetchone()
            has_users = row is not None
            if has_users:
                uid = _sessions.get(request.headers.get("x-user-token", ""))
                if uid:
                    u = c.execute(
                        "SELECT * FROM users WHERE id=? AND active=1",
                        (uid,)).fetchone()
                    if u:
                        return _user_public(u), None
                return None, JSONResponse(
                    {"detail": "برای ادامه، با نام کاربری خود وارد شوید.",
                     "code": "AUTH_REQUIRED"}, status_code=403)
            has_pw = c.execute(
                "SELECT 1 FROM settings WHERE key='password_hash'"
            ).fetchone()
    except Exception:
        return _legacy_user(), None  # never brick the app on a DB hiccup
    if has_pw and not _unlocked:
        return None, JSONResponse(
            {"detail": "برنامه قفل است؛ ابتدا رمز را وارد کنید.",
             "code": "AUTH_REQUIRED"}, status_code=403)
    return _legacy_user(), None


# Non-admin roles may not touch these (method, path-prefix/regex, roles).
_ROLE_RULES = [
    ("DELETE", re.compile(r"^/api/cases/\d+$"), {"admin", "lawyer"}),
    ("DELETE", re.compile(r"^/api/documents/\d+$"), {"admin", "lawyer"}),
    ("DELETE", re.compile(r"^/api/deadlines/\d+$"), {"admin", "lawyer"}),
    ("*", re.compile(r"^/api/system/backup"), {"admin"}),
    ("POST", re.compile(r"^/api/settings/(online|server)$"), {"admin"}),
    ("POST", re.compile(r"^/api/auth/set$"), {"admin"}),
    ("POST", re.compile(r"^/api/cases/import$"), {"admin", "lawyer"}),
    ("GET", re.compile(r"^/api/finance"), {"admin", "lawyer"}),
    ("POST", re.compile(r"^/api/system/embed-index$"), {"admin"}),
]


def _role_denied(method: str, path: str, user: dict | None):
    role = (user or {}).get("role", "admin")
    if role == "admin":
        return None
    if path.startswith("/api/users") \
            and not path.startswith("/api/users/me"):
        return JSONResponse(
            {"detail": "مدیریت کاربران فقط برای مدیر است.",
             "code": "FORBIDDEN"}, status_code=403)
    for m, rx, roles in _ROLE_RULES:
        if (m == "*" or m == method) and rx.match(path) \
                and role not in roles:
            return JSONResponse(
                {"detail": "سطح دسترسی شما برای این کار کافی نیست.",
                 "code": "FORBIDDEN"}, status_code=403)
    return None


@app.get("/api/auth/status")
def auth_status(request: Request):
    with conn() as c:
        has_pw = c.execute(
            "SELECT 1 FROM settings WHERE key='password_hash'").fetchone()
        has_users = c.execute("SELECT 1 FROM users LIMIT 1").fetchone()
        user = None
        if has_users:
            uid = _sessions.get(request.headers.get("x-user-token", ""))
            if uid:
                row = c.execute(
                    "SELECT * FROM users WHERE id=? AND active=1",
                    (uid,)).fetchone()
                if row:
                    user = _user_public(row)
    unlocked = (user is not None) if has_users else (_unlocked or not has_pw)
    if not has_users and unlocked:
        user = _legacy_user()
    return {"has_password": bool(has_pw), "has_users": bool(has_users),
            "unlocked": unlocked, "user": user,
            "legacy": not has_users}


class PasswordIn(BaseModel):
    password: str


@app.post("/api/auth/set")
def auth_set(body: PasswordIn):
    global _unlocked
    if len(body.password) < 6:
        raise HTTPException(400, "رمز باید دست‌کم ۶ نویسه باشد.")
    with conn() as c:
        c.execute("INSERT INTO settings(key,value) VALUES('password_hash',?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (_pw_store(body.password),))
    _unlocked = True
    return {"set": True, "unlocked": True}


class LoginIn(BaseModel):
    username: str = ""
    password: str


@app.post("/api/auth/login")
def auth_login(body: LoginIn):
    global _unlocked
    with conn() as c:
        has_users = c.execute("SELECT 1 FROM users LIMIT 1").fetchone()
        if has_users:
            row = c.execute("SELECT * FROM users WHERE username=?",
                            (body.username.strip(),)).fetchone()
            if not row or not row["active"] \
                    or not _pw_verify(body.password, row["pass_hash"]):
                raise HTTPException(401, "نام کاربری یا رمز نادرست است.")
            token = secrets.token_hex(32)
            _sessions[token] = row["id"]
            user = _user_public(row)
            _CURRENT_USER.set(user)
            _audit(None, "user_login", f"ورود کاربر «{row['username']}»")
            return {"unlocked": True, "token": token, "user": user}
        row = c.execute("SELECT value FROM settings WHERE key='password_hash'"
                        ).fetchone()
    if not row:
        _unlocked = True
        return {"unlocked": True, "legacy": True}
    if not _pw_verify(body.password, row[0]):
        raise HTTPException(401, "رمز نادرست است.")
    if not row[0].startswith("pbkdf2$"):  # transparent upgrade on login
        with conn() as c:
            c.execute("INSERT INTO settings(key,value) "
                      "VALUES('password_hash',?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (_pw_store(body.password),))
    _unlocked = True
    return {"unlocked": True, "legacy": True}


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    global _unlocked
    _sessions.pop(request.headers.get("x-user-token", ""), None)
    _unlocked = False
    return {"unlocked": False}


# ------------------------------------------------------------------ users
class UserIn(BaseModel):
    username: str
    display_name: str = ""
    password: str
    role: str = "lawyer"


class UserPatchIn(BaseModel):
    display_name: str | None = None
    role: str | None = None
    active: bool | None = None
    password: str | None = None


@app.get("/api/users")
def users_list():
    with conn() as c:
        return [_user_public(r) for r in c.execute(
            "SELECT * FROM users ORDER BY id")]


@app.get("/api/users/me")
def users_me(request: Request):
    return getattr(request.state, "user", None) or _legacy_user()


@app.get("/api/team")
def team_list():
    """Active users for assignee pickers (any signed-in role may read)."""
    with conn() as c:
        rows = c.execute(
            "SELECT id,username,display_name,role FROM users "
            "WHERE active=1 ORDER BY id").fetchall()
    return [{"id": r[0], "username": r[1],
             "name": r[2] or r[1], "role": r[3]} for r in rows]


@app.post("/api/users")
def users_create(body: UserIn):
    username = body.username.strip()
    if len(username) < 2:
        raise HTTPException(400, "نام کاربری باید دست‌کم ۲ نویسه باشد.")
    if body.role not in USER_ROLES:
        raise HTTPException(400, "نقش نامعتبر است.")
    if len(body.password) < 6:
        raise HTTPException(400, "رمز باید دست‌کم ۶ نویسه باشد.")
    now = datetime.now().isoformat(timespec="seconds")
    with conn() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?",
                     (username,)).fetchone():
            raise HTTPException(409, "این نام کاربری قبلاً گرفته شده است.")
        cur = c.execute(
            "INSERT INTO users(username,display_name,pass_hash,role,active,"
            "created_at) VALUES(?,?,?,?,1,?)",
            (username, body.display_name.strip() or username,
             _pw_store(body.password), body.role, now))
        row = c.execute("SELECT * FROM users WHERE id=?",
                        (cur.lastrowid,)).fetchone()
        _audit(None, "user_created",
               f"کاربر «{username}» با نقش {USER_ROLES[body.role]} ساخته شد",
               db=c)
        return _user_public(row)


@app.patch("/api/users/{user_id}")
def users_update(user_id: int, body: UserPatchIn):
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE id=?",
                        (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "کاربر یافت نشد.")
        if body.role is not None and body.role not in USER_ROLES:
            raise HTTPException(400, "نقش نامعتبر است.")
        loses_admin = row["role"] == "admin" and bool(row["active"]) and (
            (body.role is not None and body.role != "admin")
            or body.active is False)
        if loses_admin:
            others = c.execute(
                "SELECT COUNT(*) FROM users WHERE role='admin' "
                "AND active=1 AND id<>?", (user_id,)).fetchone()[0]
            if not others:
                raise HTTPException(
                    400, "دفتر دست‌کم به یک مدیر فعال نیاز دارد.")
        updates, params = [], []
        if body.display_name is not None:
            updates.append("display_name=?")
            params.append(body.display_name.strip() or row["username"])
        if body.role is not None:
            updates.append("role=?")
            params.append(body.role)
        if body.active is not None:
            updates.append("active=?")
            params.append(1 if body.active else 0)
        if body.password:
            if len(body.password) < 6:
                raise HTTPException(400, "رمز باید دست‌کم ۶ نویسه باشد.")
            updates.append("pass_hash=?")
            params.append(_pw_store(body.password))
        if updates:
            c.execute(f"UPDATE users SET {', '.join(updates)} WHERE id=?",
                      (*params, user_id))
        _audit(None, "user_updated", f"کاربر #{user_id} ویرایش شد", db=c)
        return _user_public(c.execute(
            "SELECT * FROM users WHERE id=?", (user_id,)).fetchone())


class MyPasswordIn(BaseModel):
    current: str
    new: str


@app.post("/api/users/me/password")
def users_me_password(body: MyPasswordIn, request: Request):
    user = getattr(request.state, "user", None) or _legacy_user()
    if user.get("legacy"):
        raise HTTPException(
            400, "در حالت تک‌کاربره، رمز از کارت «رمز ورود برنامه» عوض می‌شود.")
    if len(body.new) < 6:
        raise HTTPException(400, "رمز باید دست‌کم ۶ نویسه باشد.")
    with conn() as c:
        row = c.execute("SELECT pass_hash FROM users WHERE id=?",
                        (user["id"],)).fetchone()
        if not row or not _pw_verify(body.current, row[0]):
            raise HTTPException(401, "رمز فعلی نادرست است.")
        c.execute("UPDATE users SET pass_hash=? WHERE id=?",
                  (_pw_store(body.new), user["id"]))
    _audit(None, "user_password", "رمز خود را عوض کرد")
    return {"changed": True}


# ------------------------------------------------------ legal (phase 4)
@app.get("/api/legal/deadlines")
def legal_deadlines():
    return {"items": legal.legal_options(), "warning": legal.LEGAL_WARNING}


class LegalDeadlineIn(BaseModel):
    kind: str
    notified_date: str  # Gregorian YYYY-MM-DD (from the date picker)


@app.post("/api/cases/{case_id}/legal-deadline")
def legal_deadline(case_id: int, body: LegalDeadlineIn):
    entry = legal.get_entry(body.kind)
    if not entry:
        raise HTTPException(400, "نوع مهلت را از فهرست انتخاب کنید.")
    try:
        notified = datetime.strptime(body.notified_date, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        raise HTTPException(400, "تاریخ ابلاغ را درست وارد کنید.")
    due = legal.compute_due(entry, notified)
    jalali = prevention.digits_to_fa(prevention.gregorian_to_jalali(due))
    with _lock, conn() as c:
        if not c.execute("SELECT 1 FROM cases WHERE id=?",
                         (case_id,)).fetchone():
            raise HTTPException(404, "پرونده یافت نشد")
        c.execute(
            "INSERT INTO deadlines(case_id,title,due_date,due_jalali,status,"
            "assignee,source_document_id,created_at) "
            "VALUES(?,?,?,?,'candidate',NULL,NULL,?)",
            (case_id, f"{entry['title']} (مهلت قانونی پیشنهادی)",
             due.isoformat(), jalali,
             datetime.now().isoformat(timespec="seconds")))
        touch_case(c, case_id)
        _audit(case_id, "legal_deadline",
               f"محاسبه مهلت قانونی «{entry['title']}» از روی ابلاغ", db=c)
        dashboard = prevention.build_dashboard(c, case_id)
    span_fa = next(o["span_fa"] for o in legal.legal_options()
                   if o["key"] == body.kind)
    return {"due_date": due.isoformat(), "due_jalali": jalali,
            "span_fa": span_fa, "basis": entry["basis"], "note": entry["note"],
            "warning": legal.LEGAL_WARNING, "dashboard": dashboard}


@app.get("/api/cases/{case_id}/documents/analysis")
def documents_analysis(case_id: int):
    """Per-document type guess + extracted hints + lawyer review list."""
    with conn() as c:
        if not c.execute("SELECT 1 FROM cases WHERE id=?",
                         (case_id,)).fetchone():
            raise HTTPException(404, "پرونده یافت نشد")
        docs = [dict(r) for r in c.execute(
            "SELECT * FROM documents WHERE case_id=? ORDER BY id",
            (case_id,))]
        items = []
        for d in docs:
            text = "\n".join(
                crypto_vault.decrypt_text(DATA_DIR, r[0]) for r in c.execute(
                    "SELECT text FROM chunks WHERE document_id=? "
                    "ORDER BY ord", (d["id"],)))
            key, label = legal.classify_document(d["filename"], text)
            items.append({
                "id": d["id"], "filename": d["filename"],
                "doc_type": key, "doc_type_fa": label,
                "fields": legal.extract_fields(key, text),
                "review": legal.review_checklist(key, text),
                "has_text": bool(text.strip())})
    return {"items": items, "warning": legal.ANALYSIS_WARNING}


@app.post("/api/system/embed-index")
def embed_index():
    """Backfill semantic vectors for chunks indexed before an embedding
    model existed. Manager-only (middleware); never fails the caller."""
    model = _embed_model()
    with conn() as c:
        total = c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        done_before = c.execute(
            "SELECT COUNT(*) FROM chunk_vectors").fetchone()[0]
    if not model:
        return {"ok": False, "model": "", "indexed": 0, "pending": total,
                "message": "مدل مخصوص جست‌وجوی معنایی روی این رایانه نصب "
                           "نیست؛ جست‌وجو فعلاً با روش کلیدواژه‌ای انجام "
                           "می‌شود."}
    with _lock, conn() as c:
        rows = c.execute(
            "SELECT ch.id, ch.text FROM chunks ch LEFT JOIN chunk_vectors "
            "v ON v.chunk_id = ch.id WHERE v.chunk_id IS NULL").fetchall()
        pairs = [(r[0], crypto_vault.decrypt_text(DATA_DIR, r[1]))
                 for r in rows]
        indexed = _index_vectors(c, pairs)
    return {"ok": True, "model": model, "indexed": indexed,
            "pending": len(pairs) - indexed,
            "message": f"جست‌وجوی معنایی برای {indexed} بخش از اسناد "
                       f"ساخته شد (مدل {model})."}


# ----------------------------------------------------------------- finance
@app.get("/api/finance/summary")
def finance_summary():
    """Whole-office money picture (مدیر/وکیل). Sums stay per-currency;
    paid_this_month counts rows whose paid_at falls in the current
    Jalali month (older paid rows without paid_at still count in totals)."""
    today = datetime.now().date()
    ty, tm, _td = (int(x) for x in
                   prevention.gregorian_to_jalali(today).split("/"))
    with conn() as c:
        rows = c.execute(
            "SELECT r.id, r.case_id, cs.title, r.amount, r.currency, "
            "r.status, r.due_date, r.paid_at FROM receivables r "
            "JOIN cases cs ON cs.id = r.case_id").fetchall()
    by_currency: dict[str, dict] = {}
    per_case: dict[tuple, dict] = {}
    month_paid: dict[str, int] = {}
    for r in rows:
        amount = r[3] or 0
        cur = by_currency.setdefault(r[4] or "ریال", {
            "currency": r[4] or "ریال", "unpaid": 0, "paid": 0,
            "overdue": 0, "open_count": 0, "paid_count": 0})
        key = (r[1], r[4] or "ریال")
        case = per_case.setdefault(key, {
            "case_id": r[1], "title": r[2], "currency": r[4] or "ریال",
            "unpaid": 0, "paid": 0, "overdue": 0})
        overdue = r[5] != "paid" and r[6] and r[6] < today.isoformat()
        if r[5] == "paid":
            cur["paid"] += amount
            cur["paid_count"] += 1
            case["paid"] += amount
            if r[7]:
                py, pm, _pd = (int(x) for x in prevention
                               .gregorian_to_jalali(
                                   datetime.fromisoformat(r[7]).date())
                               .split("/"))
                if (py, pm) == (ty, tm):
                    month_paid[r[4] or "ریال"] = \
                        month_paid.get(r[4] or "ریال", 0) + amount
        else:
            cur["unpaid"] += amount
            cur["open_count"] += 1
            case["unpaid"] += amount
            if overdue:
                cur["overdue"] += amount
                case["overdue"] += 1
    return {"by_currency": list(by_currency.values()),
            "per_case": sorted(per_case.values(),
                               key=lambda x: -x["unpaid"]),
            "month": {"jalali": f"{ty}/{tm:02d}",
                      "paid": [{"currency": k, "amount": v}
                               for k, v in month_paid.items()]}}


def _require_pro(feature: str) -> None:
    with conn() as c:
        if not license_mod.has_feature(c, feature):
            raise HTTPException(
                403, "این امکان در نسخه حرفه‌ای (Pro) فعال است.")


# -------------------------------------------------------------- reminders
@app.get("/api/cases/{case_id}/reminders")
def reminders(case_id: int, days: int = 3):
    with conn() as c:
        dash = prevention.build_dashboard(c, case_id)
    upcoming = []
    for group in ("deadlines", "tasks"):
        for item in dash[group]:
            if item.get("status") in ("done", "rejected", "candidate"):
                continue
            left = item.get("days_left")
            if left is not None and left <= days:
                upcoming.append({**item, "kind": group})
    for recv in dash["receivables"]:
        if recv["status"] == "unpaid" and recv.get("days_left") is not None \
                and recv["days_left"] <= days:
            upcoming.append({**recv, "kind": "receivables"})
    upcoming.sort(key=lambda x: (x["days_left"] is None, x["days_left"]))
    return {"within_days": days, "items": upcoming}


# ---------------------------------------------------------------- calendar
@app.get("/api/cases/{case_id}/calendar")
def calendar(case_id: int, year: int, month: int):
    with conn() as c:
        rows = c.execute(
            "SELECT title, due_date, status FROM deadlines WHERE case_id=? "
            "AND due_date IS NOT NULL", (case_id,)).fetchall()
    days: dict[str, list] = {}
    for r in rows:
        jalali = prevention.gregorian_to_jalali(
            datetime.fromisoformat(r[1]).date())
        parts = jalali.split("/")
        if len(parts) == 3 and int(parts[0]) == year and int(parts[1]) == month:
            days.setdefault(parts[2], []).append(
                {"title": r[0], "status": r[2], "due": r[1]})
    dim, offset = prevention.jalali_month_info(year, month)
    return {"year": year, "month": month, "days": days,
            "days_in_month": dim, "first_offset": offset,
            "weekdays": ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه",
                         "چهارشنبه", "پنجشنبه", "جمعه"]}


# --------------------------------------------------------------------- OCR
def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


@app.post("/api/documents/{doc_id}/ocr")
def run_ocr(doc_id: int):
    _require_pro("ocr")
    if not ocr_available():
        return {"ok": False, "available": False,
                "message": "موتور OCR (Tesseract) روی این رایانه نصب نیست؛ "
                           "صفحه همچنان با برچسب «نیازمند OCR» می‌ماند."}
    import subprocess
    with _lock, conn() as c:
        row = c.execute("SELECT * FROM documents WHERE id=?",
                        (doc_id,)).fetchone()
        if not row:
            raise HTTPException(404, "سند یافت نشد")
        vault_file = next(VAULT_DIR.glob(f"{row['sha256']}.*"), None)
        if not vault_file or vault_file.suffix.lower() != ".pdf":
            return {"ok": False, "available": True,
                    "message": "OCR فقط برای PDF پشتیبانی می‌شود."}
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(crypto_vault.decrypt_bytes(
            DATA_DIR, vault_file.read_bytes())))
        added = 0
        max_ord = c.execute("SELECT COALESCE(MAX(ord),0) FROM chunks "
                            "WHERE document_id=?", (doc_id,)).fetchone()[0]
        for i, page in enumerate(reader.pages, start=1):
            existing = c.execute("SELECT 1 FROM chunks WHERE document_id=? "
                                 "AND page=?", (doc_id, i)).fetchone()
            if existing:
                continue
            for img_i, image in enumerate(page.images):
                tmp = DATA_DIR / f"ocr_{doc_id}_{i}_{img_i}.png"
                tmp.write_bytes(image.data)
                out = tmp.with_suffix("")
                try:
                    subprocess.run(["tesseract", str(tmp), str(out),
                                    "-l", "fas+eng"], check=True,
                                   capture_output=True, timeout=120)
                    text = normalize_text(
                        out.with_suffix(".txt").read_text(
                            encoding="utf-8", errors="replace"))
                except Exception:
                    text = ""
                finally:
                    tmp.unlink(missing_ok=True)
                    out.with_suffix(".txt").unlink(missing_ok=True)
                if text:
                    max_ord += 1
                    c.execute("INSERT INTO chunks(document_id,page,ord,text) "
                              "VALUES(?,?,?,?)",
                              (doc_id, i, max_ord,
                               crypto_vault.encrypt_text(DATA_DIR, text)))
                    added += 1
        c.execute("UPDATE documents SET pages_without_text=0 WHERE id=?",
                  (doc_id,))
        return {"ok": True, "available": True, "pages_ocr_done": added}


# ---------------------------------------------------------------- AI tools
def _llm_summarize(text: str) -> str | None:
    status = ollama_status()
    if not (status["available"] and status["model_present"]):
        return None
    messages = [
        {"role": "system", "content": "سند زیر را به فارسی، کوتاه و نکته‌ای "
                                      "خلاصه کن. فقط از متن سند استفاده کن."},
        {"role": "user", "content": text[:6000]},
    ]
    payload = json.dumps({"model": effective_model(), "messages": messages,
                          "stream": False,
                          "options": {"num_ctx": NUM_CTX, "temperature": 0.3}}
                         ).encode("utf-8")
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=payload,
                                 headers={"Content-Type": "application/json"})
    try:
        with _ollama_open(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data.get("message") or {}).get("content")
    except Exception:
        return None


@app.post("/api/documents/{doc_id}/summarize")
def summarize_document(doc_id: int):
    _require_pro("ai_tools")
    with conn() as c:
        if not c.execute("SELECT 1 FROM documents WHERE id=?",
                         (doc_id,)).fetchone():
            raise HTTPException(404, "سند یافت نشد")
        return ai_tools.summarize(c, doc_id, _llm_summarize)


class LetterIn(BaseModel):
    kind: str
    title: str = ""
    amount: str = ""
    due: str = ""


@app.post("/api/cases/{case_id}/letters")
def draft_letter(case_id: int, body: LetterIn):
    _require_pro("ai_tools")
    with conn() as c:
        case = c.execute("SELECT title FROM cases WHERE id=?",
                         (case_id,)).fetchone()
        if not case:
            raise HTTPException(404, "پرونده یافت نشد")
        result = ai_tools.draft_letter(body.kind, case[0], body.title,
                                       body.amount, body.due)
    if not result.get("ok"):
        raise HTTPException(400, result["error"])
    return result


class CompareIn(BaseModel):
    doc_a: int
    doc_b: int


@app.post("/api/cases/{case_id}/compare")
def compare(case_id: int, body: CompareIn):
    _require_pro("ai_tools")
    with conn() as c:
        return ai_tools.compare_documents(c, body.doc_a, body.doc_b)


# ----------------------------------------------------------------- reports
@app.get("/api/cases/{case_id}/reports/excel")
def report_excel(case_id: int):
    _require_pro("reports")
    from openpyxl import Workbook
    with conn() as c:
        dash = prevention.build_dashboard(c, case_id)
        case = c.execute("SELECT title FROM cases WHERE id=?",
                         (case_id,)).fetchone()
    wb = Workbook()
    ws = wb.active
    ws.title = "مهلت‌ها"
    ws.append(["عنوان", "سررسید (شمسی)", "وضعیت", "مسئول"])
    for d in dash["deadlines"]:
        ws.append([d["title"], d["due_jalali"], d["status"], d["assignee"]])
    ws2 = wb.create_sheet("وظایف")
    ws2.append(["عنوان", "مسئول", "سررسید", "وضعیت"])
    for t in dash["tasks"]:
        ws2.append([t["title"], t["assignee"], t["due_date"], t["status"]])
    ws3 = wb.create_sheet("دریافتنی‌ها")
    ws3.append(["مبلغ", "سررسید", "وضعیت"])
    for r in dash["receivables"]:
        ws3.append([r["amount_text"], r["due_date"], r["status"]])
    ws4 = wb.create_sheet("چک‌لیست")
    ws4.append(["مورد", "وضعیت"])
    for item in dash["checklist"]:
        ws4.append([item["label"], "کامل" if item["ok"] else "ناقص"])
    out = DATA_DIR / f"report_{case_id}.xlsx"
    wb.save(out)
    return FileResponse(out, filename=f"report-{case[0]}.xlsx",
                        media_type="application/vnd.openxmlformats-"
                                   "officedocument.spreadsheetml.sheet")


@app.get("/api/cases/{case_id}/reports/print")
def report_print(case_id: int):
    _require_pro("reports")
    with conn() as c:
        dash = prevention.build_dashboard(c, case_id)
        case = c.execute("SELECT title, client FROM cases WHERE id=?",
                         (case_id,)).fetchone()
    rows = "".join(
        f"<tr><td>{d['title']}</td><td>{d['due_jalali']}</td>"
        f"<td>{d['status']}</td><td>{d['assignee'] or ''}</td></tr>"
        for d in dash["deadlines"])
    from fastapi.responses import HTMLResponse
    html = f"""<!DOCTYPE html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
<title>گزارش پرونده</title><style>body{{font-family:Tahoma}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #999;padding:6px}}</style></head>
<body><h2>گزارش پرونده: {case[0]}</h2><p>موکل: {case[1] or ''} — امتیاز سلامت: {dash['health']['score']} ({dash['health']['label']})</p>
<table><tr><th>مهلت</th><th>سررسید (شمسی)</th><th>وضعیت</th><th>مسئول</th></tr>{rows}</table>
<p>این گزارش توسط دستیار اسناد تولید شده و صرفاً اطلاع‌رسانی است.</p>
<script>window.onload=()=>window.print()</script></body></html>"""
    return HTMLResponse(html)


# ------------------------------------------------------------------ backup
BACKUP_DIR = DATA_DIR / "backups"


def make_backup() -> Path:
    import zipfile
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = BACKUP_DIR / f"backup-{stamp}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        if DB_PATH.exists():
            z.write(DB_PATH, "app.db")
        for key_name in (".vaultkey.dpapi", ".vaultkey"):
            key_file = DATA_DIR / key_name
            if key_file.exists():
                # needed to decrypt the backup (DPAPI blob only opens
                # for the same Windows user - by design)
                z.write(key_file, key_name)
        for f in VAULT_DIR.glob("*"):
            z.write(f, f"vault/{f.name}")
    backups = sorted(BACKUP_DIR.glob("backup-*.zip"))
    for old in backups[:-7]:
        old.unlink(missing_ok=True)
    return target


@app.post("/api/system/backup")
def backup_create():
    target = make_backup()
    return {"created": target.name, "size": target.stat().st_size}


@app.get("/api/system/backup")
def backup_list():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    return [{"name": f.name, "size": f.stat().st_size,
             "created": datetime.fromtimestamp(f.stat().st_mtime).isoformat()}
            for f in sorted(BACKUP_DIR.glob("backup-*.zip"), reverse=True)]


@app.get("/api/system/backup/{name}")
def backup_download(name: str):
    target = BACKUP_DIR / Path(name).name
    if not target.exists():
        raise HTTPException(404, "پشتیبان یافت نشد")
    return FileResponse(target, filename=target.name,
                        media_type="application/zip")


# ------------------------------------------------------------ update check
@app.get("/api/system/update-check")
def update_check():
    with conn() as c:
        seller = server_url(c)
        row = c.execute("SELECT value FROM settings WHERE key='update_feed_url'"
                        ).fetchone()
    if seller:
        feed = _server_json("GET", f"{seller}/api/version", timeout=4.0)
        if feed and feed.get("version"):
            latest = str(feed["version"])
            return {"configured": True, "current": APP_VERSION,
                    "latest": latest,
                    "update_available": latest != APP_VERSION,
                    "url": feed.get("url"), "notes": feed.get("notes", "")}
        if feed is not None:
            return {"configured": True, "current": APP_VERSION,
                    "update_available": False,
                    "message": "نسخه تازه‌ای منتشر نشده است."}
        return {"configured": True, "current": APP_VERSION,
                "update_available": False,
                "message": "سرور فروشنده در دسترس نیست (آفلاین)."}
    if not row:
        return {"configured": False, "current": APP_VERSION,
                "message": "نشانی به‌روزرسانی تنظیم نشده است (پشتیبانی آن را "
                           "تنظیم می‌کند)."}
    try:
        with urllib.request.urlopen(row[0], timeout=4) as resp:
            feed = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {"configured": True, "current": APP_VERSION,
                "message": "سرور به‌روزرسانی در دسترس نیست (آفلاین)."}
    latest = str(feed.get("version", APP_VERSION))
    return {"configured": True, "current": APP_VERSION, "latest": latest,
            "update_available": latest != APP_VERSION,
            "url": feed.get("url"), "notes": feed.get("notes", "")}


# static renderer (served so the same UI works in Electron and web preview)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")


@app.on_event("startup")
def _startup():
    init_storage()
    try:  # daily automatic backup, keep the newest 7
        backups = sorted((DATA_DIR / "backups").glob("backup-*.zip")) \
            if (DATA_DIR / "backups").exists() else []
        stale = not backups or (datetime.now().timestamp()
                                - backups[-1].stat().st_mtime) > 86400
        if stale:
            make_backup()
    except Exception:
        pass  # backup must never block startup
    threading.Thread(target=_ping_seller_server, daemon=True).start()
    threading.Thread(target=lambda: ensure_ollama(60), daemon=True).start()


if __name__ == "__main__":
    import uvicorn
    init_storage()
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"),
                port=int(os.environ.get("PORT", "8000")))
