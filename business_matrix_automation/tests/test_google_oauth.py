"""Comprehensive automated tests for Business Matrix Google OAuth 2.0, CAPTCHA, Email/Password, and Email OTP login."""

from __future__ import annotations

import logging
import smtplib
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from starlette.applications import Starlette
from starlette.testclient import TestClient

from api.auth_routes import AuthGuard, create_auth_routes
from api.auth_service import (
    AuthService,
    CaptchaVerifier,
    EmailService,
    create_google_oauth_state,
    hash_password,
)
from config.settings import BASE_DIR, Settings
from database.auth_db import AuthRepository
from database.integrated_db import IntegratedMatrixRepository


class _OkCaptchaVerifier(CaptchaVerifier):
    def verify(self, token: str, remote_ip: str = "", settings=None):
        if (token or "").strip() in {"valid-captcha", "disabled"}:
            return True, "ok"
        return False, "CAPTCHA failed"


class _CaptureLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


class TestGoogleOAuthAndAuthFlows(unittest.TestCase):
    DEMO_CLIENT_ID = "123456789012-unittestclient.apps.googleusercontent.com"
    DEMO_CLIENT_SECRET = "GOCSPX-UnitTestDummySecretValue"

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmp_dir.name) / "google_oauth_test.db"
        self.db_uri = f"sqlite:///{self.db_path}"

        self.repo = IntegratedMatrixRepository(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.repo.init_integrated_schema(backfill_existing=False)
        self.auth_repo = AuthRepository(repo=self.repo)
        self.auth_repo.init_auth_schema()

        self.settings = Settings(
            auth_required=True,
            auth_secret_key="test-secret-key-for-google-oauth-0123456789abcdef0123456789abcdef",
            captcha_required=True,
            captcha_provider="recaptcha",
            recaptcha_site_key="test-site",
            recaptcha_secret_key="test-secret",
            smtp_host="smtp.gmail.com",
            smtp_port=587,
            smtp_user="sender@gmail.com",
            smtp_password="abcd efgh ijkl mnop",
            email_delivery_mode="smtp",
            google_client_id=self.DEMO_CLIENT_ID,
            google_client_secret=self.DEMO_CLIENT_SECRET,
        )
        self.email_svc = EmailService()
        self.auth_service = AuthService(
            auth_repo=self.auth_repo,
            email_service=self.email_svc,
            captcha_verifier=_OkCaptchaVerifier(),
            settings=self.settings,
        )
        self.guard = AuthGuard(auth_service=self.auth_service, auth_repo=self.auth_repo, require_auth=True)
        routes = create_auth_routes(
            auth_service=self.auth_service,
            auth_repo=self.auth_repo,
            guard=self.guard,
            repo=self.repo,
            intl_db=None,
        )
        self.client = TestClient(Starlette(routes=routes), base_url="http://127.0.0.1:8000")

        self.log_handler = _CaptureLogHandler()
        self.auth_logger = logging.getLogger("business_matrix.auth")
        self.auth_logger.addHandler(self.log_handler)
        self.auth_logger.setLevel(logging.INFO)

    def tearDown(self) -> None:
        self.auth_logger.removeHandler(self.log_handler)
        self.tmp_dir.cleanup()

    def _start_and_get_state(self) -> str:
        r_start = self.client.get("/api/auth/google/start", follow_redirects=False)
        self.assertEqual(r_start.status_code, 302)
        loc = r_start.headers["location"]
        parsed = urlparse(loc)
        self.assertEqual(parsed.netloc, "accounts.google.com")
        qs = parse_qs(parsed.query)
        self.assertEqual(qs["client_id"][0], self.DEMO_CLIENT_ID)
        self.assertEqual(qs["redirect_uri"][0], "http://127.0.0.1:8000/api/auth/google/callback")
        self.assertEqual(set(qs["scope"][0].split()), {"openid", "email", "profile"})
        self.assertEqual(qs["prompt"][0], "select_account")
        state_val = qs["state"][0]
        self.assertIn("bm_google_oauth_state", r_start.cookies)
        return state_val

    def test_01_missing_and_placeholder_google_credentials(self) -> None:
        # Missing both Client ID and Client Secret
        self.auth_service._settings_override = Settings(
            auth_required=True,
            auth_secret_key=self.settings.auth_secret_key,
            google_client_id="",
            google_client_secret="",
        )
        self.assertFalse(self.client.get("/api/auth/config").json()["google_oauth_enabled"])
        self.assertEqual(self.client.get("/api/auth/google/start?format=json").status_code, 503)

        # Missing Google Client ID only
        self.auth_service._settings_override = Settings(
            auth_required=True,
            auth_secret_key=self.settings.auth_secret_key,
            google_client_id="",
            google_client_secret=self.DEMO_CLIENT_SECRET,
        )
        self.assertFalse(self.client.get("/api/auth/config").json()["google_oauth_enabled"])
        self.assertEqual(self.client.get("/api/auth/google/start?format=json").status_code, 503)

        # Missing Google Client Secret only
        self.auth_service._settings_override = Settings(
            auth_required=True,
            auth_secret_key=self.settings.auth_secret_key,
            google_client_id=self.DEMO_CLIENT_ID,
            google_client_secret="",
        )
        self.assertFalse(self.client.get("/api/auth/config").json()["google_oauth_enabled"])
        self.assertEqual(self.client.get("/api/auth/google/start?format=json").status_code, 503)

        # Placeholder Client ID / Secret rejected
        self.auth_service._settings_override = Settings(
            auth_required=True,
            auth_secret_key=self.settings.auth_secret_key,
            google_client_id="your-client-id.apps.googleusercontent.com",
            google_client_secret="your-client-secret",
        )
        self.assertFalse(self.client.get("/api/auth/config").json()["google_oauth_enabled"])
        self.assertEqual(self.client.get("/api/auth/google/start?format=json").status_code, 503)

    def test_02_invalid_oauth_state_rejected(self) -> None:
        state_val = self._start_and_get_state()

        # Mismatched query state vs cookie state
        r_mismatch = self.client.get(
            f"/api/auth/google/callback?code=abc&state={state_val}-tampered",
            follow_redirects=False,
        )
        self.assertEqual(r_mismatch.status_code, 302)
        self.assertIn("google_error=", r_mismatch.headers["location"])
        self.assertFalse(self.client.get("/api/auth/status").json()["authenticated"])

        # Missing CSRF state cookie
        fresh_client = TestClient(self.client.app, base_url="http://127.0.0.1:8000")
        valid_tok = create_google_oauth_state(self.settings)
        r_nocookie = fresh_client.get(
            f"/api/auth/google/callback?code=abc&state={valid_tok}",
            follow_redirects=False,
        )
        self.assertEqual(r_nocookie.status_code, 302)
        self.assertIn("google_error=", r_nocookie.headers["location"])

    def test_03_new_user_registration_and_existing_user_login_without_duplicates(self) -> None:
        state_val = self._start_and_get_state()

        tok_resp = MagicMock(status_code=200)
        tok_resp.json.return_value = {"id_token": "mock-google-id-token-1", "access_token": "secret-access-tok"}
        info_resp = MagicMock(status_code=200)
        info_resp.json.return_value = {
            "aud": self.DEMO_CLIENT_ID,
            "iss": "https://accounts.google.com",
            "exp": str(int(time.time()) + 3600),
            "email_verified": "true",
            "email": "New.Google.User@gmail.com",
            "name": "New Google User",
        }

        with patch("api.auth_service.requests.post", return_value=tok_resp), patch(
            "api.auth_service.requests.get", return_value=info_resp
        ):
            r_cb = self.client.get(
                f"/api/auth/google/callback?code=good-auth-code&state={state_val}",
                follow_redirects=False,
            )

        self.assertEqual(r_cb.status_code, 302)
        self.assertEqual(r_cb.headers["location"], "/")
        self.assertIn(self.settings.session_cookie_name, r_cb.cookies)

        r_st = self.client.get("/api/auth/status")
        self.assertTrue(r_st.json()["authenticated"])
        u1 = r_st.json()["user"]
        self.assertEqual(u1["email"], "new.google.user@gmail.com")
        self.assertEqual(u1["role"], "user")
        self.assertTrue(u1["is_email_verified"])

        # Sign out and log in again as existing user (must reuse same account id, no duplicate created)
        self.client.post("/api/auth/logout")
        state_val_2 = self._start_and_get_state()
        with patch("api.auth_service.requests.post", return_value=tok_resp), patch(
            "api.auth_service.requests.get", return_value=info_resp
        ):
            r_cb2 = self.client.get(
                f"/api/auth/google/callback?code=good-auth-code-2&state={state_val_2}",
                follow_redirects=False,
            )
        self.assertEqual(r_cb2.status_code, 302)
        self.assertEqual(r_cb2.headers["location"], "/")
        u2 = self.client.get("/api/auth/status").json()["user"]
        self.assertEqual(u2["id"], u1["id"])

        # Ensure neither Google client secret nor access token is leaked in logs
        joined_logs = "\n".join(self.log_handler.messages)
        self.assertNotIn(self.DEMO_CLIENT_SECRET, joined_logs)
        self.assertNotIn("secret-access-tok", joined_logs)

    def test_04_invalid_google_tokens_and_unverified_email_rejected(self) -> None:
        bad_claims_cases = [
            {"aud": self.DEMO_CLIENT_ID, "iss": "https://accounts.google.com", "exp": str(int(time.time()) + 300), "email_verified": "false", "email": "unverified@gmail.com"},
            {"aud": "999999999999-otherapp.apps.googleusercontent.com", "iss": "https://accounts.google.com", "exp": str(int(time.time()) + 300), "email_verified": "true", "email": "wrongaud@gmail.com"},
            {"aud": self.DEMO_CLIENT_ID, "iss": "https://evil.example.com", "exp": str(int(time.time()) + 300), "email_verified": "true", "email": "badiss@gmail.com"},
            {"aud": self.DEMO_CLIENT_ID, "iss": "https://accounts.google.com", "exp": str(int(time.time()) - 10), "email_verified": "true", "email": "expired@gmail.com"},
        ]

        for claims in bad_claims_cases:
            state_val = self._start_and_get_state()
            tok_resp = MagicMock(status_code=200)
            tok_resp.json.return_value = {"id_token": "bad-token"}
            info_resp = MagicMock(status_code=200)
            info_resp.json.return_value = claims
            with patch("api.auth_service.requests.post", return_value=tok_resp), patch(
                "api.auth_service.requests.get", return_value=info_resp
            ):
                r_cb = self.client.get(
                    f"/api/auth/google/callback?code=code-x&state={state_val}",
                    follow_redirects=False,
                )
            self.assertEqual(r_cb.status_code, 302)
            self.assertIn("google_error=", r_cb.headers["location"])
            self.assertIsNone(self.auth_repo.get_user_raw_by_email(claims["email"]))

    def test_05_email_password_and_email_otp_login_remain_working(self) -> None:
        user = self.auth_repo.create_user(
            email="classic.user@gmail.com",
            password_hash=hash_password("ClassicPass#2026"),
            full_name="Classic User",
            role_name="user",
            is_email_verified=True,
            is_active=True,
        )
        self.assertIsNotNone(user)

        # 1) Email/password login
        r_pw = self.client.post(
            "/api/auth/login",
            json={"email": "classic.user@gmail.com", "password": "ClassicPass#2026"},
        )
        self.assertEqual(r_pw.status_code, 200)
        self.assertTrue(self.client.get("/api/auth/status").json()["authenticated"])
        self.client.post("/api/auth/logout")

        # 2) Email OTP login
        captured = []
        mock_server = MagicMock()
        mock_server.__enter__.return_value = mock_server
        mock_server.__exit__.return_value = False
        mock_server.send_message.side_effect = lambda msg: captured.append(msg) or {}

        with patch("api.auth_service.smtplib.SMTP", return_value=mock_server):
            r_send = self.client.post(
                "/api/auth/otp/send",
                json={"email": "classic.user@gmail.com", "purpose": "login"},
            )
        self.assertEqual(r_send.status_code, 200)
        self.assertTrue(r_send.json()["email_sent"])
        plain = captured[0].get_body(preferencelist=("plain",)).get_content()
        otp_code = next(line.split(":", 1)[1].strip() for line in plain.splitlines() if "Verification Code:" in line)

        r_ver = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "classic.user@gmail.com", "purpose": "login", "otp": otp_code},
        )
        self.assertEqual(r_ver.status_code, 200)
        self.assertTrue(self.client.get("/api/auth/status").json()["authenticated"])

    def test_06_no_secret_exposure_in_config_html_js_or_gitignore(self) -> None:
        cfg = self.client.get("/api/auth/config").json()
        self.assertNotIn("google_client_secret", cfg)
        self.assertNotIn(self.DEMO_CLIENT_SECRET, str(cfg))

        website_dir = BASE_DIR.parent / "web Page"
        html = (website_dir / "index.html").read_text(encoding="utf-8")
        js = (website_dir / "auth_portal.js").read_text(encoding="utf-8")
        self.assertIn("Continue to Google", html)
        self.assertNotIn("GOCSPX-", js)
        self.assertNotIn("GOCSPX-", html)

        gitignore = (BASE_DIR / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".env", gitignore.splitlines())


if __name__ == "__main__":
    unittest.main()
