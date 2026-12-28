"""SanadYar seller server — the ONLY internet-facing piece (optional).

Jobs (and nothing else):
- Customers' apps send a tiny registration: machine code, name, phone,
  app version. NEVER documents, cases or questions.
- The seller opens the admin page, sees every install, clicks approve;
  the server builds the activation key and the customer's app picks it
  up automatically. Manual OA2 keys keep working for offline customers.
- Serves /api/version so apps can learn a new release exists.

Run on a small VPS:  python3 server.py
Env: ADMIN_PASSWORD (admin page password), SANADYAR_LICENSE_SECRET
     (optional; can also be pasted once in the admin settings),
     PORT (default 8080), SELLER_DB (default sanadyar_server.db here).
Standard library only. Put HTTPS in front (Caddy/nginx) in production.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import license_core as lc

HERE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("SELLER_DB", HERE / "sanadyar_server.db"))
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "sanadyar-admin")
_sessions: dict[str, float] = {}


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS installs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        machine_code TEXT UNIQUE NOT NULL, name TEXT DEFAULT '',
        phone TEXT DEFAULT '', app_version TEXT DEFAULT '',
        app_state TEXT DEFAULT '', plan TEXT DEFAULT '',
        status TEXT DEFAULT 'pending', license_key TEXT DEFAULT '',
        license_plan TEXT DEFAULT '', license_days INTEGER,
        paid_amount INTEGER DEFAULT 0, paid_note TEXT DEFAULT '',
        client_hash TEXT DEFAULT '', first_seen TEXT DEFAULT '',
        last_seen TEXT DEFAULT '')""")
    conn.execute("CREATE TABLE IF NOT EXISTS settings("
                 "k TEXT PRIMARY KEY, v TEXT DEFAULT '')")
    conn.commit()
    return conn


def _get(conn, key):
    row = conn.execute("SELECT v FROM settings WHERE k=?", (key,)).fetchone()
    return row["v"] if row else ""


def _secret(conn) -> tuple[bytes, bool]:
    env = os.environ.get("SANADYAR_LICENSE_SECRET")
    if env:
        return env.encode(), False
    saved = _get(conn, "license_secret")
    if saved:
        return saved.encode(), False
    return lc._DEFAULT_SECRET.encode(), True


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _machine_ok(machine: str) -> str:
    m = (machine or "").replace("-", "").strip().upper()
    if len(m) != 16:
        return ""
    try:
        bytes.fromhex(m)
    except Exception:
        return ""
    return m


def _hash_token(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # metadata-free logging
        pass

    # ------------------------------------------------------------ helpers
    def _send(self, obj, code=200, ctype="application/json; charset=utf-8",
              extra=None):
        body = obj if isinstance(obj, bytes) else json.dumps(
            obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def _authed(self) -> bool:
        cookie = self.headers.get("Cookie") or ""
        token = ""
        for part in cookie.split(";"):
            if part.strip().startswith("sy_admin="):
                token = part.strip()[len("sy_admin="):]
        exp = _sessions.get(token)
        return bool(exp and exp > time.time())

    def _touch_install(self, conn, body, register=False):
        machine = _machine_ok(body.get("machine_code", ""))
        if not machine:
            return None
        row = conn.execute("SELECT * FROM installs WHERE machine_code=?",
                           (machine,)).fetchone()
        now = _now()
        name = str(body.get("name") or body.get("office_name") or "")[:120]
        if row is None:
            conn.execute(
                "INSERT INTO installs(machine_code, name, phone, app_version,"
                " app_state, plan, status, client_hash, first_seen, last_seen)"
                " VALUES(?,?,?,?,?,?,'pending',?,?,?)",
                (machine, name, str(body.get("phone", ""))[:40],
                 str(body.get("app_version", ""))[:20],
                 str(body.get("state", ""))[:20], str(body.get("plan", ""))[:20],
                 _hash_token(body.get("client_token", "")), now, now))
        else:
            conn.execute(
                "UPDATE installs SET last_seen=?, app_version=?, app_state=?,"
                " plan=?, name=CASE WHEN ?<>'' THEN ? ELSE name END,"
                " phone=CASE WHEN ?<>'' THEN ? ELSE phone END,"
                " client_hash=CASE WHEN ?<>'' THEN ? ELSE client_hash END"
                " WHERE machine_code=?",
                (now, str(body.get("app_version", ""))[:20],
                 str(body.get("state", ""))[:20], str(body.get("plan", ""))[:20],
                 name, name, str(body.get("phone", ""))[:40],
                 str(body.get("phone", ""))[:40],
                 str(body.get("client_token", "")),
                 _hash_token(body.get("client_token", "")), machine))
        conn.commit()
        return machine

    # --------------------------------------------------------------- GET
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/version":
            conn = _db()
            try:
                return self._send(
                    {"version": _get(conn, "latest_version") or None,
                     "url": _get(conn, "download_url") or None})
            finally:
                conn.close()
        if parsed.path == "/api/activation/status":
            q = parse_qs(parsed.query)
            machine = _machine_ok((q.get("machine") or [""])[0])
            token = (q.get("token") or [""])[0]
            conn = _db()
            try:
                row = conn.execute(
                    "SELECT * FROM installs WHERE machine_code=?",
                    (machine,)).fetchone() if machine else None
                if not row or not hmac.compare_digest(
                        row["client_hash"], _hash_token(token)):
                    return self._send({"status": "unknown"}, 403)
                out = {"status": row["status"]}
                if row["status"] == "approved":
                    out["key"] = row["license_key"]
                    out["plan"] = row["license_plan"]
                return self._send(out)
            finally:
                conn.close()
        if parsed.path in ("/", "/admin"):
            return self._send((HERE / "admin.html").read_bytes(),
                              ctype="text/html; charset=utf-8")
        if parsed.path == "/api/admin/state":
            if not self._authed():
                return self._send({"error": "login required"}, 401)
            conn = _db()
            try:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM installs ORDER BY"
                    " (status='pending') DESC, id DESC").fetchall()]
                for r in rows:
                    r.pop("client_hash", None)
                _, is_default = _secret(conn)
                return self._send({
                    "installs": rows,
                    "latest_version": _get(conn, "latest_version"),
                    "download_url": _get(conn, "download_url"),
                    "secret_is_default": is_default,
                    "totals": {
                        "installs": len(rows),
                        "pending": sum(1 for r in rows
                                       if r["status"] == "pending"),
                        "approved": sum(1 for r in rows
                                        if r["status"] == "approved"),
                        "paid": sum(r["paid_amount"] for r in rows)}})
            finally:
                conn.close()
        return self._send({"error": "not found"}, 404)

    # -------------------------------------------------------------- POST
    def do_POST(self):
        path = urlparse(self.path).path
        body = self._body()
        if path == "/login":
            if hmac.compare_digest(str(body.get("password", "")),
                                   ADMIN_PASSWORD):
                token = secrets.token_urlsafe(24)
                _sessions[token] = time.time() + 12 * 3600
                return self._send({"ok": True}, extra={
                    "Set-Cookie": f"sy_admin={token}; HttpOnly; Path=/;"
                                  " SameSite=Lax; Max-Age=43200"})
            return self._send({"error": "رمز اشتباه است."}, 403)
        if path in ("/api/register", "/api/ping"):
            conn = _db()
            try:
                machine = self._touch_install(conn, body,
                                              register=(path == "/api/register"))
                if not machine:
                    return self._send({"error": "bad machine code"}, 400)
                row = conn.execute("SELECT status FROM installs"
                                   " WHERE machine_code=?",
                                   (machine,)).fetchone()
                return self._send({"ok": True, "status": row["status"]})
            finally:
                conn.close()
        if not path.startswith("/api/admin/"):
            return self._send({"error": "not found"}, 404)
        if not self._authed():
            return self._send({"error": "login required"}, 401)
        conn = _db()
        try:
            if path == "/api/admin/settings":
                for k_src, k_dst in (("latest_version", "latest_version"),
                                     ("download_url", "download_url"),
                                     ("license_secret", "license_secret")):
                    if k_src in body:
                        conn.execute(
                            "INSERT INTO settings(k, v) VALUES(?, ?)"
                            " ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                            (k_dst, str(body[k_src]).strip()))
                conn.commit()
                return self._send({"ok": True})
            iid = body.get("id")
            row = conn.execute("SELECT * FROM installs WHERE id=?",
                               (iid,)).fetchone() if iid else None
            if not row:
                return self._send({"error": "install not found"}, 404)
            if path == "/api/admin/approve":
                secret, is_default = _secret(conn)
                if is_default:
                    return self._send(
                        {"error": "اول «رمز لایسنس» را در تنظیمات سرور وارد کن"
                                  " (همان رمزی که در فایل license_secret.py"
                                  " کامپیوترت هست)."}, 400)
                plan = body.get("plan") if body.get("plan") in \
                    ("standard", "pro") else (row["license_plan"] or "pro")
                days = body.get("days") or None
                try:
                    days = int(days) if days else None
                except Exception:
                    days = None
                try:
                    key = lc.make_key(row["machine_code"], plan, days, secret)
                except Exception:
                    return self._send({"error": "ساخت کد نشد."}, 400)
                conn.execute("UPDATE installs SET status='approved',"
                             " license_key=?, license_plan=?, license_days=?"
                             " WHERE id=?", (key, plan, days, iid))
                conn.commit()
                return self._send({"ok": True, "key": key})
            if path == "/api/admin/deny":
                conn.execute("UPDATE installs SET status='denied'"
                             " WHERE id=?", (iid,))
                conn.commit()
                return self._send({"ok": True})
            if path == "/api/admin/payment":
                try:
                    amount = int(str(body.get("paid_amount", 0))
                                 .replace(",", "") or 0)
                except Exception:
                    amount = 0
                conn.execute("UPDATE installs SET paid_amount=?, paid_note=?"
                             " WHERE id=?",
                             (amount, str(body.get("paid_note", ""))[:200], iid))
                conn.commit()
                return self._send({"ok": True})
            return self._send({"error": "not found"}, 404)
        finally:
            conn.close()


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    if ADMIN_PASSWORD == "sanadyar-admin":
        print("WARNING: ADMIN_PASSWORD is the default - set it before"
              " exposing this server to the internet!")
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"SanadYar seller server on http://0.0.0.0:{port}/"
          "  (admin page at /)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
