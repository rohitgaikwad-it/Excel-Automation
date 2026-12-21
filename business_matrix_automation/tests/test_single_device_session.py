from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from api.auth_routes import AuthGuard, create_auth_routes
from api.auth_service import AuthService, create_google_oauth_state, hash_password
from config.settings import Settings
from database.auth_db import AuthRepository, fmt_dt, utc_now
from database.integrated_db import IntegratedMatrixRepository


DESKTOP_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
MOBILE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
FIREFOX_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0"


def _make_env(tmp_path: Path):
    db_path = tmp_path / "single_device_auth.db"
    db_uri = f"sqlite:///{db_path.as_posix()}"
    settings = Settings(
        auth_required=True,
        auth_secret_key="test-single-device-secret-key-0123456789abcdef",
        captcha_required=False,
        session_ttl_hours=24,
        google_client_id="123456789012-unittestclient.apps.googleusercontent.com",
        google_client_secret="GOCSPX-UnitTestDummySecretValue",
        email_delivery_mode="console",
    )
    repo = IntegratedMatrixRepository(database_uri=db_uri, auto_create_mysql_db=False)
    repo.init_integrated_schema(backfill_existing=False)
    auth_repo = AuthRepository(repo=repo)
    auth_repo.init_auth_schema()
    auth_service = AuthService(auth_repo=auth_repo, settings=settings)

    from starlette.applications import Starlette
    guard = AuthGuard(auth_service=auth_service, auth_repo=auth_repo, require_auth=True)
    routes = create_auth_routes(auth_service=auth_service, auth_repo=auth_repo, guard=guard, repo=repo, intl_db=None)
    app = Starlette(routes=routes)
    return app, auth_repo, auth_service, settings


def _seed_user(auth_repo: AuthRepository, email: str, password: str = "StrongPass@123", role_name: str = "user", full_name: str = "Test User") -> dict:
    return auth_repo.create_user(
        email=email,
        password_hash=hash_password(password),
        full_name=full_name,
        role_name=role_name,
        is_email_verified=True,
        is_active=True,
    )


def test_single_device_desktop_mobile_logout_and_metadata(tmp_path: Path):
    app, auth_repo, _, _ = _make_env(tmp_path)
    user = _seed_user(auth_repo, "user1@gmail.com", full_name="Rohit Gaikwad")

    desktop = TestClient(app)
    mobile = TestClient(app)

    # TEST 1: Desktop login succeeds & stores device metadata
    r1 = desktop.post("/api/auth/login", json={"email": "user1@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": DESKTOP_UA})
    assert r1.status_code == 200
    assert r1.json()["ok"] is True

    active_sess = auth_repo.get_active_session_for_user(int(user["id"]))
    assert active_sess is not None
    assert active_sess["device_type"] == "Desktop"
    assert active_sess["browser_info"] == "Chrome"
    assert active_sess["os_info"] == "Windows"
    assert active_sess["session_status"] == "Active"

    # TEST 2: Same account mobile, another browser (Firefox), and incognito (fresh Desktop client) are all blocked
    r2 = mobile.post("/api/auth/login", json={"email": "user1@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": MOBILE_UA})
    assert r2.status_code == 409
    body2 = r2.json()
    assert body2["code"] == "account_already_active"
    assert body2["account_already_active"] is True
    assert "already logged in on another device" in body2["error"]

    another_browser = TestClient(app)
    r_ff = another_browser.post("/api/auth/login", json={"email": "user1@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": FIREFOX_UA})
    assert r_ff.status_code == 409
    assert r_ff.json()["code"] == "account_already_active"

    incognito = TestClient(app)
    r_inc = incognito.post("/api/auth/login", json={"email": "user1@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": DESKTOP_UA})
    assert r_inc.status_code == 409
    assert r_inc.json()["code"] == "account_already_active"

    # Existing desktop session remains active
    me_desktop = desktop.get("/api/auth/me")
    assert me_desktop.status_code == 200

    # TEST 3: Desktop logout -> Old desktop token rejected on protected API & Mobile login succeeds
    lo = desktop.post("/api/auth/logout")
    assert lo.status_code == 200
    assert desktop.get("/api/auth/me").status_code == 401
    assert auth_repo.get_active_session_for_user(int(user["id"])) is None

    r3 = mobile.post("/api/auth/login", json={"email": "user1@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": MOBILE_UA})
    assert r3.status_code == 200
    mob_sess = auth_repo.get_active_session_for_user(int(user["id"]))
    assert mob_sess is not None
    assert mob_sess["device_type"] == "Mobile"
    assert mob_sess["os_info"] == "iOS"


def test_simultaneous_login_race_condition_allows_only_one(tmp_path: Path):
    app, auth_repo, _, _ = _make_env(tmp_path)
    _seed_user(auth_repo, "race@gmail.com")

    def attempt(ua: str):
        c = TestClient(app)
        return c.post("/api/auth/login", json={"email": "race@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": ua}).status_code

    # TEST 4: Simultaneous logins from two browsers -> only one 200, one 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(list(pool.map(attempt, [DESKTOP_UA, FIREFOX_UA])))
    assert statuses == [200, 409]


def test_different_users_login_independently(tmp_path: Path):
    app, auth_repo, _, _ = _make_env(tmp_path)
    _seed_user(auth_repo, "alice@gmail.com")
    _seed_user(auth_repo, "bob@gmail.com")

    c1 = TestClient(app)
    c2 = TestClient(app)
    # TEST 5: Different users on different devices both succeed
    assert c1.post("/api/auth/login", json={"email": "alice@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": DESKTOP_UA}).status_code == 200
    assert c2.post("/api/auth/login", json={"email": "bob@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": MOBILE_UA}).status_code == 200


def test_expired_session_allows_new_login_and_rejects_old_token(tmp_path: Path):
    app, auth_repo, _, _ = _make_env(tmp_path)
    user = _seed_user(auth_repo, "exp@gmail.com")

    c1 = TestClient(app)
    c2 = TestClient(app)
    assert c1.post("/api/auth/login", json={"email": "exp@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": DESKTOP_UA}).status_code == 200

    # Force session expiration in DB
    past = fmt_dt(utc_now() - timedelta(hours=2))
    with auth_repo.repo._tx() as (cur, ph):
        cur.execute(f"UPDATE user_sessions SET expires_at = {ph} WHERE user_id = {ph}", (past, int(user["id"])))

    # Protected API rejects expired session and marks it Inactive
    assert c1.get("/api/auth/me").status_code == 401

    # TEST 6: Expired session does not block new login
    assert c2.post("/api/auth/login", json={"email": "exp@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": MOBILE_UA}).status_code == 200


def test_admin_and_superadmin_single_device_and_permissions_preserved(tmp_path: Path):
    app, auth_repo, _, _ = _make_env(tmp_path)
    _seed_user(auth_repo, "admin@gmail.com", role_name="admin")
    _seed_user(auth_repo, "super@gmail.com", role_name="super_admin")

    for email, expected_role in (("admin@gmail.com", "admin"), ("super@gmail.com", "super_admin")):
        c1 = TestClient(app)
        c2 = TestClient(app)
        r1 = c1.post("/api/auth/login", json={"email": email, "password": "StrongPass@123"}, headers={"User-Agent": DESKTOP_UA})
        assert r1.status_code == 200
        assert r1.json()["user"]["role"] == expected_role
        assert len(r1.json()["user"]["permissions"]) > 0

        # TEST 7: Second device blocked for Admin and Super Admin
        r2 = c2.post("/api/auth/login", json={"email": email, "password": "StrongPass@123"}, headers={"User-Agent": MOBILE_UA})
        assert r2.status_code == 409
        assert r2.json()["code"] == "account_already_active"


def test_google_oauth_blocked_when_active_session_exists(tmp_path: Path):
    app, auth_repo, _, settings = _make_env(tmp_path)
    _seed_user(auth_repo, "guser@gmail.com")

    c1 = TestClient(app)
    assert c1.post("/api/auth/login", json={"email": "guser@gmail.com", "password": "StrongPass@123"}, headers={"User-Agent": DESKTOP_UA}).status_code == 200

    class _FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
        def json(self):
            return self._payload

    def fake_post(*args, **kwargs):
        return _FakeResp(200, {"access_token": "fake-google-access-token", "id_token": "fake-google-id-token"})

    def fake_get(*args, **kwargs):
        return _FakeResp(200, {
            "email": "guser@gmail.com",
            "email_verified": "true",
            "name": "Google User",
            "aud": settings.google_client_id,
        })

    state_tok = create_google_oauth_state(settings)

    c2 = TestClient(app, follow_redirects=False)
    c2.cookies.set("bm_google_oauth_state", state_tok)

    # TEST 8: Google login from another device is blocked with error_code=account_already_active
    with patch("api.auth_service.requests.post", side_effect=fake_post), \
         patch("api.auth_service.requests.get", side_effect=fake_get):
        resp = c2.get(f"/api/auth/google/callback?code=abc123&state={state_tok}", headers={"User-Agent": MOBILE_UA})
    assert resp.status_code == 302
    loc = resp.headers["location"]
    assert "error_code=account_already_active" in loc

    # After desktop logout, Google login succeeds
    assert c1.post("/api/auth/logout").status_code == 200
    c3 = TestClient(app, follow_redirects=False)
    c3.cookies.set("bm_google_oauth_state", state_tok)
    with patch("api.auth_service.requests.post", side_effect=fake_post), \
         patch("api.auth_service.requests.get", side_effect=fake_get):
        resp2 = c3.get(f"/api/auth/google/callback?code=abc123&state={state_tok}", headers={"User-Agent": MOBILE_UA})
    assert resp2.status_code == 302
    assert "google_error" not in resp2.headers["location"]
    assert resp2.cookies.get("bm_session")
