"""Check the ECS gateway with synthetic accounts in an isolated SQLite file."""

import hashlib
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from deploy import accounts


class CloudAccountModeTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "accounts.sqlite3"
        self.enterContext(patch.dict(os.environ, {"ACCOUNT_DB": str(self.path)}))
        os.environ.pop("MISTFOLD_PRIVATE", None)
        os.environ.pop("MISTFOLD_ACCOUNT_LIMIT", None)
        self.client = self.enterContext(TestClient(
            accounts.app, base_url="https://example.test", follow_redirects=False,
        ))
        self.first = {"email": "first@example.test", "password": "test-only-first"}
        self.second = {"email": "second@example.test", "password": "test-only-second"}
        self.third = {"email": "third@example.test", "password": "test-only-third"}

    def enable_private(self):
        os.environ["MISTFOLD_PRIVATE"] = "1"

    def users(self):
        with closing(accounts.database()) as db:
            return db.execute("SELECT slot, email, salt, password FROM users ORDER BY slot").fetchall()

    def create_account(self, form):
        response = self.client.post("/account/register", data=form)
        self.assertEqual(response.status_code, 303)
        return response.cookies[accounts.COOKIE]

    def verify(self, token, view=None):
        # Nginx passes the original /mistfold/ cookie to its internal auth subrequest.
        headers = {"Cookie": f"{accounts.COOKIE}={token}"}
        if view is not None:
            headers["X-Mistfold-View"] = view
        return self.client.get("/verify", headers=headers)

    def enable_three_accounts(self):
        existing = self.create_account(self.first)
        self.enable_private()
        os.environ["MISTFOLD_ACCOUNT_LIMIT"] = "3"
        return existing

    def assert_login_only(self, response):
        self.assertIn('action="/mistfold/account/login"', response.text)
        self.assertIn('autocomplete="current-password"', response.text)
        self.assertNotIn("/account/register", response.text)
        for text in ("创建账号", "注册", "还没有账号", "无需验证邮箱"):
            self.assertNotIn(text, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_private_pages_and_registration_never_create_an_account(self):
        self.enable_private()
        for path in ("/account/login", "/preview"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assert_login_only(response)
        for response in (
            self.client.get("/account/register"),
            self.client.post("/account/register", data=self.first),
            self.client.post("/account/register", data={"password": "short"}),
        ):
            self.assertEqual(response.status_code, 403)
            self.assert_login_only(response)
            self.assertNotIn("set-cookie", response.headers)
            self.assertNotIn(self.first["password"], response.text)
        self.assertFalse(self.path.exists())
        response = self.client.post("/account/login", data=self.first)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.users(), [])

    def test_private_mode_preserves_first_password_session_and_cookie_scope(self):
        existing = self.create_account(self.first)
        before = self.users()
        self.enable_private()
        self.assertEqual(self.verify(existing).headers["X-Autojob-Port"], "18501")
        self.assertEqual(self.verify(existing).headers["X-Mistfold-Account"], "1")
        response = self.client.post("/account/login", data=self.first)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/mistfold/")
        token = response.cookies[accounts.COOKIE]
        cookie = response.headers["set-cookie"].lower()
        self.assertNotIn(accounts.CHANGE_COOKIE, response.cookies)
        for attr in ("path=/mistfold/", "secure", "httponly", "samesite=strict"):
            self.assertIn(attr, cookie)
        self.assertEqual(self.client.get("/verify").status_code, 401)
        self.assertEqual(self.verify(token).status_code, 204)
        result = self.client.post("/account/logout", headers={"Cookie": f"{accounts.COOKIE}={token}"})
        self.assertIn("Path=/mistfold/", result.headers["set-cookie"])
        self.assertEqual(self.verify(token).status_code, 401)
        self.assertEqual(self.users(), before)

    def test_private_mode_rejects_other_slots_and_preexisting_sessions(self):
        self.create_account(self.first)
        other_token = self.create_account(self.second)
        before = self.users()
        self.enable_private()
        for form in (self.second, {**self.first, "password": "wrong-pass"}, {**self.first, "email": "absent@example.test"}):
            response = self.client.post("/account/login", data=form)
            self.assertEqual(response.status_code, 401)
            self.assertNotIn("set-cookie", response.headers)
            self.assert_login_only(response)
            self.assertIn("邮箱或密码有误", response.text)
            self.assertNotIn(form["password"], response.text)
        denied = self.verify(other_token)
        self.assertEqual(denied.status_code, 401)
        self.assertNotIn("X-Autojob-Port", denied.headers)
        self.assertEqual(self.users(), before)

    def test_private_mode_cannot_use_orphaned_session(self):
        existing = self.create_account(self.first)
        self.enable_private()
        with closing(accounts.database()) as db, db:
            db.execute("DELETE FROM users WHERE slot=1")
        self.assertEqual(self.verify(existing).status_code, 401)

    def test_default_mode_keeps_registration_and_multiple_accounts(self):
        self.assertIn("/mistfold/account/register", self.client.get("/preview").text)
        self.assertIn("创建账号", self.client.get("/account/register").text)
        invalid = self.client.post("/account/register", data={"password": "short"})
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("创建账号", invalid.text)
        self.assertNotIn("short", invalid.text)
        self.create_account(self.first)
        token = self.create_account(self.second)
        self.assertEqual(self.verify(token).headers["X-Autojob-Port"], "18502")
        self.assertNotIn("X-Mistfold-Account", self.verify(token).headers)
        response = self.client.post("/account/login", data=self.second)
        self.assertEqual(response.status_code, 303)
        self.assertNotIn(accounts.CHANGE_COOKIE, response.cookies)
        self.assertEqual(self.verify(response.cookies[accounts.COOKIE]).status_code, 204)

    def test_private_limits_fail_closed_and_default_mode_ignores_limit(self):
        os.environ["MISTFOLD_ACCOUNT_LIMIT"] = "3"
        self.create_account(self.first)
        second = self.create_account(self.second)
        self.enable_private()
        for value in ("1", "0", "2", "4", "50", "-1", "", "oops"):
            with self.subTest(limit=value):
                os.environ["MISTFOLD_ACCOUNT_LIMIT"] = value
                self.assertEqual(self.client.get("/account/register").status_code, 403)
                self.assertEqual(self.verify(second).status_code, 401)

    def test_self_registration_assigns_slots_in_order_and_preserves_owner(self):
        owner = self.enable_three_accounts()
        before = self.users()
        self.assertIn("/mistfold/account/register", self.client.get("/preview").text)
        form = self.client.get("/account/register")
        self.assertEqual(form.status_code, 200)
        self.assertNotIn('name="code"', form.text)
        self.assertNotIn("邀请码", form.text)
        self.assertFalse(accounts.registration_full())
        second = self.create_account(self.second)
        self.assertFalse(accounts.registration_full())
        third = self.create_account(self.third)
        self.assertTrue(accounts.registration_full())
        self.assertEqual(self.users()[:1], before)
        markers = set()
        for slot, token, credentials in [(1, owner, self.first), (2, second, self.second), (3, third, self.third)]:
            response = self.verify(token)
            marker = hashlib.sha256(("workspace:" + token).encode()).hexdigest()[:32]
            markers.add(marker)
            self.assertEqual(response.headers["X-Mistfold-Session"], marker)
            self.assertEqual(response.headers["X-Mistfold-Account"], str(slot))
            self.assertEqual(self.verify(token, marker).headers["X-Autojob-Port"], str(18500 + slot))
            self.assertNotIn(token, str(response.headers))
            login = self.client.post("/account/login", data=credentials)
            self.assertEqual(login.status_code, 303)
            self.assertNotIn("X-Mistfold-Session", login.headers)
            self.assertEqual(self.verify(login.cookies[accounts.COOKIE], marker).status_code, 401)
        self.assertEqual(len(markers), 3)
        mismatch = self.verify(second, self.verify(owner).headers["X-Mistfold-Session"])
        self.assertEqual(mismatch.status_code, 401)
        self.assertNotIn("X-Mistfold-Session", mismatch.headers)
        self.assertNotIn("X-Autojob-Port", mismatch.headers)
        self.assertNotIn("X-Mistfold-Account", mismatch.headers)
        self.assertEqual(self.verify(next(iter(markers))).status_code, 401)
        with closing(accounts.database()) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("invites", tables)
            self.assertIn("claimed_slots", tables)

    def test_gateway_forms_use_the_same_workbench_theme(self):
        self.enable_three_accounts()
        for uri in ("/preview", "/account/login", "/account/register"):
            with self.subTest(uri=uri):
                html = self.client.get(uri).text
                self.assertIn('<link rel="stylesheet" href="/mistfold/account.css">', html)
                self.assertIn('<main class="welcome">', html)
                self.assertEqual(html.count('class="login-field"'), 2)
                self.assertIn('class="btn btn-primary', html)
                for legacy in ("<style>", "flight.jpg", 'name="code"', "邀请码"):
                    self.assertNotIn(legacy, html)

    def test_capacity_hint_is_read_only_and_the_owner_is_never_self_registered(self):
        self.enable_private()
        os.environ["MISTFOLD_ACCOUNT_LIMIT"] = "3"
        self.assertFalse(accounts.registration_full())
        self.assertEqual(self.client.get("/account/register").status_code, 200)
        self.assertFalse(self.path.exists())
        second = self.create_account(self.second)
        self.assertEqual(self.verify(second).headers["X-Autojob-Port"], "18502")

    def test_full_registration_returns_login_without_changing_accounts(self):
        owner = self.enable_three_accounts()
        self.create_account(self.second)
        self.create_account(self.third)
        before = self.users()
        for path in ("/preview", "/account/login", "/account/register"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200)
            self.assertIn('action="/mistfold/account/login"', res.text)
            self.assertNotIn("/account/register", res.text)
            self.assertIn("注册名额已满，已有账号请直接登录。", res.text)
        for data in ({}, self.second, {"email": "fourth@example.test", "password": "test-only-fourth"}):
            res = self.client.post("/account/register", data=data)
            self.assertEqual(res.status_code, 409)
            self.assertNotIn("set-cookie", res.headers)
            self.assertIn('action="/mistfold/account/login"', res.text)
            self.assertIn("注册名额已满，已有账号请直接登录。", res.text)
        self.assertEqual(self.users(), before)
        self.assertEqual(self.verify(owner).status_code, 204)

    def test_removed_account_cannot_give_away_its_workspace(self):
        self.enable_three_accounts()
        self.create_account(self.second)
        with closing(accounts.database()) as db, db:
            db.execute("DELETE FROM users WHERE slot=2")
            db.execute("DELETE FROM sessions WHERE slot=2")
        token = self.create_account(self.third)
        self.assertEqual(self.verify(token).headers["X-Autojob-Port"], "18503")
        self.assertTrue(accounts.registration_full())
        self.assertEqual([slot for slot, *_ in self.users()], [1, 3])

    def test_existing_third_slot_uses_the_unclaimed_second_place(self):
        owner = self.enable_three_accounts()
        with closing(accounts.database()) as db, db:
            db.execute("INSERT INTO claimed_slots VALUES (3)")
        token = self.create_account(self.second)
        self.assertTrue(accounts.registration_full())
        self.assertEqual(self.verify(owner).headers["X-Autojob-Port"], "18501")
        self.assertEqual(self.verify(token).headers["X-Autojob-Port"], "18502")

    def test_failed_registration_does_not_reserve_a_slot(self):
        self.enable_three_accounts()
        duplicate = {**self.first, "email": " FIRST@example.TEST "}
        for credentials, status in ((duplicate, 409), ({**self.second, "password": "short"}, 400),
                                    ({**self.second, "email": "invalid"}, 400)):
            res = self.client.post("/account/register", data=credentials)
            self.assertEqual(res.status_code, status)
            self.assertNotIn(credentials["password"], res.text)
        with closing(accounts.database()) as db, db:
            db.execute("CREATE TRIGGER broken BEFORE INSERT ON sessions BEGIN SELECT RAISE(ABORT, 'failed'); END")
        failed = self.client.post("/account/register", data=self.second)
        self.assertEqual(failed.status_code, 409)
        self.assertEqual(len(self.users()), 1)
        with closing(accounts.database()) as db, db:
            db.execute("DROP TRIGGER broken")
        token = self.create_account(self.second)
        self.assertEqual(self.verify(token).headers["X-Autojob-Port"], "18502")

    def race_signups(self, *forms):
        ready = threading.Barrier(len(forms))

        def submit(credentials):
            with TestClient(accounts.app, base_url="https://example.test", follow_redirects=False) as client:
                ready.wait(timeout=5)
                return client.post("/account/register", data=credentials)

        with ThreadPoolExecutor(max_workers=len(forms)) as pool:
            return list(pool.map(submit, forms))

    def test_concurrent_duplicate_email_cannot_claim_two_places(self):
        self.enable_three_accounts()
        responses = self.race_signups(self.second, self.second)
        self.assertCountEqual([res.status_code for res in responses], [303, 409])
        self.assertEqual([row[0] for row in self.users()], [1, 2])
        token = self.create_account(self.third)
        self.assertEqual(self.verify(token).headers["X-Autojob-Port"], "18503")

    def test_concurrent_last_place_registration_can_only_succeed_once(self):
        self.enable_three_accounts()
        self.create_account(self.second)
        forms = [{"email": f"candidate{i}@example.test", "password": "test-only-password"} for i in range(5)]
        responses = self.race_signups(*forms)
        self.assertCountEqual([res.status_code for res in responses], [303, 409, 409, 409, 409])
        self.assertEqual([row[0] for row in self.users()], [1, 2, 3])
        winner = next(res for res in responses if res.status_code == 303)
        self.assertEqual(self.verify(winner.cookies[accounts.COOKIE]).headers["X-Autojob-Port"], "18503")

    def test_three_simultaneous_accounts_only_verify_their_own_session(self):
        self.enable_three_accounts()
        ready = threading.Barrier(3)

        def sign_in(item):
            slot, credentials = item
            with TestClient(accounts.app, base_url="https://example.test", follow_redirects=False) as client:
                ready.wait(timeout=5)
                if slot == 1:
                    response = client.post("/account/login", data=credentials)
                else:
                    response = client.post("/account/register", data=credentials)
                self.assertEqual(response.status_code, 303)
                return response.cookies[accounts.COOKIE]

        with ThreadPoolExecutor(max_workers=3) as pool:
            tokens = list(pool.map(sign_in, enumerate([self.first, self.second, self.third], 1)))
        slots = {email: slot for slot, email, *_ in self.users()}
        self.assertEqual(set(slots.values()), {1, 2, 3})
        for i, token in enumerate(tokens):
            slot = slots[(self.first, self.second, self.third)[i]["email"]]
            for j, other in enumerate(tokens):
                marker = self.verify(other).headers["X-Mistfold-Session"]
                response = self.verify(token, marker)
                if i == j:
                    self.assertEqual(response.headers["X-Autojob-Port"], str(18500 + slot))
                else:
                    self.assertEqual(response.status_code, 401)
                    self.assertNotIn("X-Autojob-Port", response.headers)

    def test_preexisting_fourth_slot_cannot_log_in_or_use_a_session(self):
        for credentials in (self.first, self.second, self.third):
            self.create_account(credentials)
        fourth = {"email": "fourth@example.test", "password": "test-only-fourth"}
        previous_token = self.create_account(fourth)
        self.enable_private()
        os.environ["MISTFOLD_ACCOUNT_LIMIT"] = "3"
        self.assertEqual(self.verify(previous_token).status_code, 401)
        self.assertEqual(self.client.post("/account/login", data=fourth).status_code, 401)

    def test_private_forms_refuse_foreign_browser_submissions(self):
        token = self.enable_three_accounts()
        for headers in (
            {"Origin": "https://outside.test"},
            {"Origin": "null"},
            {"Origin": "http://example.test"},
            {"Referer": "https://example.test.outside.test/mistfold/"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"},
        ):
            for action, credentials in (
                ("login", self.first), ("logout", {}), ("register", self.second),
            ):
                with self.subTest(action=action, headers=headers):
                    res = self.client.post("/account/" + action, data=credentials, headers={
                        **headers, "Cookie": f"{accounts.COOKIE}={token}",
                    })
                    self.assertEqual(res.status_code, 403)
                    self.assertNotIn("set-cookie", res.headers)
                    self.assertNotIn(self.second["password"], res.text)
        self.assertEqual(len(self.users()), 1)
        self.assertEqual(self.verify(token).status_code, 204)

    def test_notification_cookie_on_success_only_and_same_origin_proxy(self):
        self.enable_three_accounts()
        self.assertIn("new BroadcastChannel('mistfold-account')", self.client.get("/preview").text)
        headers = {"Origin": "https://example.test", "Sec-Fetch-Site": "same-origin",
                   "Host": "example.test", "X-Forwarded-Proto": "https"}
        register = self.client.post("http://localhost/account/register", headers=headers,
                                    data=self.second)
        login = self.client.post("/account/login", headers=headers, data=self.second)
        logout = self.client.post("/account/logout", headers={
            **headers, "Cookie": f"{accounts.COOKIE}={login.cookies[accounts.COOKIE]}",
        })
        for res in (register, login, logout):
            self.assertEqual(res.status_code, 303)
            self.assertEqual(res.headers["location"], "/mistfold/")
            self.assertNotIn("X-Mistfold-Account", res.headers)
            self.assertNotIn("X-Mistfold-Session", res.headers)
            session, change = res.headers.get_list("set-cookie")
            self.assertIn("HttpOnly", session)
            self.assertNotIn("HttpOnly", change)
            for attr in ("mistfold_account_changed=1", "Max-Age=60", "Path=/mistfold/", "Secure", "SameSite=strict"):
                self.assertIn(attr, change)
        failed = self.client.post("/account/login", headers=headers, data={**self.first, "password": "invalid-value"})
        self.assertEqual(failed.status_code, 401)
        self.assertNotIn("set-cookie", failed.headers)
