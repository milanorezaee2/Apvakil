"""SanadYar seller panel - runs ONLY on the seller's own PC, fully offline.

What it is
----------
A tiny local notebook for the seller: customers, what they bought, how
much they paid, which app version they run, and one-click activation-key
generation (uses the exact same backend/license.py + license_secret.py
as the app, so keys always match the shipped product).

What it is NOT
--------------
- No internet, no server, no customer data ever leaves this PC.
- Never shipped inside the customer installer (sales tooling only).

Run:  python seller_panel.py [--port 8766] [--no-open]
Data: seller_data.db next to this file (git-ignored via *.db).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]                      # office-ai-desktop/
DB_PATH = HERE / "seller_data.db"

sys.path.insert(0, str(ROOT / "backend"))
try:
    import license as _lic  # noqa: E402  (same module the app ships)
except Exception:                           # panel still works as a notebook
    _lic = None

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _amount(value) -> int:
    try:
        s = str(value or "").translate(_FA_DIGITS)
        return int("".join(ch for ch in s if ch.isdigit()) or 0)
    except Exception:
        return 0


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS customers(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, phone TEXT DEFAULT '', machine_code TEXT DEFAULT '',
        plan TEXT DEFAULT 'standard', amount INTEGER DEFAULT 0,
        buy_date TEXT DEFAULT '', app_version TEXT DEFAULT '',
        license_key TEXT DEFAULT '', license_days INTEGER,
        note TEXT DEFAULT '', created_at TEXT DEFAULT '')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS settings(
        k TEXT PRIMARY KEY, v TEXT DEFAULT '')""")
    conn.commit()
    return conn


def _settings(conn) -> dict:
    rows = conn.execute("SELECT k, v FROM settings").fetchall()
    return {r["k"]: r["v"] for r in rows}


def _state(conn) -> dict:
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM customers ORDER BY id DESC").fetchall()]
    return {"customers": rows,
            "totals": {"count": len(rows),
                       "amount": sum(r["amount"] for r in rows)},
            "settings": _settings(conn),
            "keygen_ready": _lic is not None,
            "secret_is_default": bool(_lic and _lic.SECRET_IS_DEFAULT)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep the seller console quiet
        pass

    def _send(self, obj, code=200, ctype="application/json; charset=utf-8"):
        body = obj if isinstance(obj, bytes) else json.dumps(
            obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            html = (HERE / "panel.html").read_bytes()
            return self._send(html, ctype="text/html; charset=utf-8")
        if self.path == "/api/state":
            conn = _db()
            try:
                return self._send(_state(conn))
            finally:
                conn.close()
        return self._send({"error": "not found"}, 404)

    def do_POST(self):
        conn = _db()
        try:
            parts = [p for p in self.path.split("/") if p]
            body = self._body()
            if parts == ["api", "customers"]:
                name = str(body.get("name", "")).strip()
                if not name:
                    return self._send({"error": "اسم مشتری را بنویسید."}, 400)
                from datetime import date
                cur = conn.execute(
                    "INSERT INTO customers(name, phone, machine_code, plan,"
                    " amount, buy_date, app_version, note, created_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (name, str(body.get("phone", "")).strip(),
                     str(body.get("machine_code", "")).strip().upper(),
                     body.get("plan") if body.get("plan") in
                     ("standard", "pro") else "standard",
                     _amount(body.get("amount")),
                     str(body.get("buy_date", "")).strip(),
                     str(body.get("app_version", "")).strip(),
                     str(body.get("note", "")).strip(),
                     date.today().isoformat()))
                conn.commit()
                return self._send({"id": cur.lastrowid})
            if parts == ["api", "settings"]:
                conn.execute("INSERT INTO settings(k, v) VALUES('latest_version',?)"
                             " ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                             (str(body.get("latest_version", "")).strip(),))
                conn.commit()
                return self._send({"ok": True})
            if len(parts) == 3 and parts[:2] == ["api", "customers"]:
                cid = int(parts[2])
                conn.execute(
                    "UPDATE customers SET name=?, phone=?, machine_code=?,"
                    " plan=?, amount=?, buy_date=?, app_version=?, note=?"
                    " WHERE id=?",
                    (str(body.get("name", "")).strip(),
                     str(body.get("phone", "")).strip(),
                     str(body.get("machine_code", "")).strip().upper(),
                     body.get("plan") if body.get("plan") in
                     ("standard", "pro") else "standard",
                     _amount(body.get("amount")),
                     str(body.get("buy_date", "")).strip(),
                     str(body.get("app_version", "")).strip(),
                     str(body.get("note", "")).strip(), cid))
                conn.commit()
                return self._send({"ok": True})
            if len(parts) == 4 and parts[:2] == ["api", "customers"] \
                    and parts[3] == "key":
                if _lic is None:
                    return self._send(
                        {"error": "سازنده کد پیدا نشد (پوشه backend نیست)."}, 500)
                cid = int(parts[2])
                row = conn.execute("SELECT * FROM customers WHERE id=?",
                                   (cid,)).fetchone()
                if not row:
                    return self._send({"error": "مشتری پیدا نشد."}, 404)
                machine = str(body.get("machine_code")
                              or row["machine_code"] or "").strip()
                if not machine:
                    return self._send(
                        {"error": "اول کد کامپیوتر مشتری را بنویسید."}, 400)
                days_raw = body.get("days")
                days = None
                if days_raw not in (None, "", 0, "0"):
                    try:
                        days = int(str(days_raw).translate(_FA_DIGITS))
                    except Exception:
                        return self._send({"error": "تعداد روز درست نیست."}, 400)
                plan = body.get("plan") or row["plan"] or "standard"
                try:
                    key = _lic.make_key(machine, row["name"], plan, days)
                except Exception:
                    return self._send(
                        {"error": "کد کامپیوتر درست نیست؛ دقیقاً همان کدی باشد"
                                  " که برنامه مشتری نشان می‌دهد."}, 400)
                conn.execute("UPDATE customers SET license_key=?,"
                             " license_days=?, machine_code=?, plan=?"
                             " WHERE id=?", (key, days, machine.upper(), plan, cid))
                conn.commit()
                return self._send({"key": key})
            if len(parts) == 4 and parts[:2] == ["api", "customers"] \
                    and parts[3] == "delete":
                conn.execute("DELETE FROM customers WHERE id=?",
                             (int(parts[2]),))
                conn.commit()
                return self._send({"ok": True})
            return self._send({"error": "not found"}, 404)
        finally:
            conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="SanadYar seller panel (offline)")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args()
    server = None
    for port in range(args.port, args.port + 10):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        print("Could not open a local port.", file=sys.stderr)
        raise SystemExit(1)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Seller panel: {url}   (this PC only - close window to stop)")
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
