"""Phase-3 suite: user accounts, roles, audit actor, office finance,
conflict-of-interest warnings. Boots the real backend twice:
once on a scratch dir in legacy single-password mode, once in team mode.

Run from office-ai-desktop/:  .venv/bin/python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _call(base, method, path, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json",
                 **({"X-User-Token": token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


class Server:
    def __init__(self, port):
        self.tmp = tempfile.mkdtemp(prefix="sy-team-")
        env = dict(os.environ, ASSISTANT_DATA_DIR=self.tmp)
        self.base = f"http://127.0.0.1:{port}"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app",
             "--app-dir", str(ROOT / "backend"),
             "--host", "127.0.0.1", "--port", str(port)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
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


class TestLegacyModeStillWorks(unittest.TestCase):
    """Old installs (shared password, no user accounts) must not break."""

    @classmethod
    def setUpClass(cls):
        cls.srv = Server(8124)

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_password_lock_and_open(self):
        b = self.srv.base
        code, s = _call(b, "GET", "/api/auth/status")
        self.assertEqual(code, 200)
        self.assertFalse(s["has_users"])
        self.assertTrue(s["legacy"])
        code, _ = _call(b, "POST", "/api/auth/set", {"password": "abc123"})
        self.assertEqual(code, 200)
        code, _ = _call(b, "POST", "/api/auth/logout")
        self.assertEqual(code, 200)
        code, _ = _call(b, "GET", "/api/cases")
        self.assertEqual(code, 403)
        code, _ = _call(b, "POST", "/api/auth/login",
                        {"password": "nope-nope"})
        self.assertEqual(code, 401)
        code, r = _call(b, "POST", "/api/auth/login",
                        {"password": "abc123"})
        self.assertEqual(code, 200)
        self.assertTrue(r["legacy"])
        code, cases = _call(b, "GET", "/api/cases")
        self.assertEqual(code, 200)


class TestTeamMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Server(8125)
        b = cls.srv.base
        code, adm = _call(b, "POST", "/api/users",
                          {"username": "modir", "display_name": "آقای رضایی",
                           "password": "modir123", "role": "admin"})
        assert code == 200, adm
        cls.adm_id = adm["id"]
        code, r = _call(b, "POST", "/api/auth/login",
                        {"username": "modir", "password": "modir123"})
        assert code == 200, r
        cls.at = r["token"]
        for u in ({"username": "vakil", "display_name": "خانم کریمی",
                   "password": "vakil123", "role": "lawyer"},
                  {"username": "monshi", "display_name": "آقای محمدی",
                   "password": "monshi123", "role": "secretary"}):
            code, made = _call(b, "POST", "/api/users", u, token=cls.at)
            assert code == 200, made
        code, r = _call(b, "POST", "/api/auth/login",
                        {"username": "vakil", "password": "vakil123"})
        cls.lt = r["token"]
        code, r = _call(b, "POST", "/api/auth/login",
                        {"username": "monshi", "password": "monshi123"})
        cls.st = r["token"]

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_login_required_and_roles(self):
        b = self.srv.base
        code, _ = _call(b, "GET", "/api/cases")
        self.assertEqual(code, 403)  # no token
        code, _ = _call(b, "POST", "/api/auth/login",
                        {"username": "vakil", "password": "wrong"})
        self.assertEqual(code, 401)
        code, _ = _call(b, "GET", "/api/users", token=self.st)
        self.assertEqual(code, 403)  # secretary cannot manage users
        code, _ = _call(b, "GET", "/api/finance/summary", token=self.st)
        self.assertEqual(code, 403)  # secretary cannot see office finance
        code, team = _call(b, "GET", "/api/team", token=self.st)
        self.assertEqual(code, 200)
        self.assertEqual(len(team), 3)
        code, me = _call(b, "GET", "/api/users/me", token=self.lt)
        self.assertEqual(me["role"], "lawyer")
        self.assertEqual(me["display_name"], "خانم کریمی")

    def test_conflict_warning(self):
        b = self.srv.base
        code, c1 = _call(b, "POST", "/api/cases",
                         {"title": "پ۱", "client": "علی رضایی",
                          "client_phone": "09123456789",
                          "client_national_id": "0012345678"}, token=self.lt)
        self.assertEqual(code, 200)
        self.assertEqual(c1["conflicts"], [])
        code, c2 = _call(b, "POST", "/api/cases",
                         {"title": "پ۲", "client": "شخص دیگر",
                          "client_national_id": "0012345678"}, token=self.st)
        self.assertEqual(len(c2["conflicts"]), 1)
        self.assertIn("کد ملی", c2["conflicts"][0]["matched"])
        code, c3 = _call(b, "POST", "/api/cases",
                         {"title": "پ۳", "client": "مریم احمدی",
                          "client_phone": "+98 912 345 6789"}, token=self.st)
        self.assertIn("تلفن", c3["conflicts"][0]["matched"])
        code, c4 = _call(b, "POST", "/api/cases",
                         {"title": "پ۴", "client": "غریبه کامل",
                          "client_phone": "09350000000"}, token=self.st)
        self.assertEqual(c4["conflicts"], [])
        code, _ = _call(b, "DELETE", f"/api/cases/{c4['id']}",
                        token=self.st)
        self.assertEqual(code, 403)  # secretary cannot delete
        code, _ = _call(b, "DELETE", f"/api/cases/{c4['id']}",
                        token=self.lt)
        self.assertEqual(code, 200)

    def test_finance_and_audit_actor(self):
        b = self.srv.base
        code, sample = _call(b, "POST", "/api/cases/0/sample", token=self.lt)
        self.assertEqual(code, 200)
        cid = sample["case_id"]
        code, dash = _call(b, "GET", f"/api/cases/{cid}/prevention",
                           token=self.lt)
        recvs = dash["receivables"]
        self.assertTrue(recvs)
        first = recvs[0]
        code, _ = _call(b, "POST", f"/api/receivables/{first['id']}/paid",
                        token=self.st)
        self.assertEqual(code, 200)
        code, fin = _call(b, "GET", "/api/finance/summary", token=self.at)
        self.assertEqual(code, 200)
        rial = [x for x in fin["by_currency"] if x["currency"] == "ریال"]
        self.assertTrue(rial)
        self.assertGreaterEqual(rial[0]["paid"], first["amount"])
        self.assertTrue(fin["month"]["paid"])
        code, audit = _call(b, "GET", f"/api/cases/{cid}/audit",
                            token=self.lt)
        actors = {a["actor"] for a in audit}
        self.assertIn("خانم کریمی", actors)   # who built/sampled
        self.assertIn("آقای محمدی", actors)   # who registered the payment

    def test_last_admin_guard(self):
        b = self.srv.base
        code, _ = _call(b, "PATCH", f"/api/users/{self.adm_id}",
                        {"active": False}, token=self.at)
        self.assertEqual(code, 400)
        code, _ = _call(b, "PATCH", f"/api/users/{self.adm_id}",
                        {"role": "lawyer"}, token=self.at)
        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
