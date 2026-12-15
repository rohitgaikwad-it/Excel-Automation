"""End-to-end tests for Business Matrix Email OTP & SMTP delivery, verification, resend, and error handling."""

from __future__ import annotations

import concurrent.futures
import logging
import smtplib
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from starlette.applications import Starlette
from starlette.testclient import TestClient

from api.auth_routes import AuthGuard, create_auth_routes
from api.auth_service import AuthError, AuthService, CaptchaVerifier, EmailService
from config.settings import BASE_DIR, Settings
from database.auth_db import AuthRepository, fmt_dt, utc_now
from database.integrated_db import IntegratedMatrixRepository


class _OkCaptchaVerifier(CaptchaVerifier):
    def verify(self, token: str, remote_ip: str = "", settings=None):
        if (token or "").strip() in {"valid-captcha", "disabled"}:
            return True, "ok"
        return False, "CAPTCHA failed"


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


class TestOtpEmailDelivery(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmp_dir.name) / "otp_test.db"
        self.db_uri = f"sqlite:///{self.db_path}"

        self.repo = IntegratedMatrixRepository(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.repo.init_integrated_schema(backfill_existing=False)
        self.auth_repo = AuthRepository(repo=self.repo)
        self.auth_repo.init_auth_schema()

        self.settings = Settings(
            auth_required=True,
            auth_secret_key="test-secret-key-for-otp-delivery-0123456789abcdef0123456789abcdef",
            captcha_required=True,
            captcha_provider="recaptcha",
            recaptcha_site_key="test-site",
            recaptcha_secret_key="test-secret",
            otp_expiry_minutes=5,
            otp_max_attempts=5,
            otp_resend_cooldown_seconds=60,
            smtp_host="smtp.gmail.com",
            smtp_port=587,
            smtp_user="sender@gmail.com",
            smtp_password="abcd efgh ijkl mnop",
            smtp_from_email="",
            smtp_from_name="Business Matrix",
            smtp_use_tls=True,
            smtp_use_ssl=False,
            email_delivery_mode="smtp",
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
        self.client = TestClient(Starlette(routes=routes))

        self.log_handler = _ListLogHandler()
        self.auth_logger = logging.getLogger("business_matrix.auth")
        self.auth_logger.addHandler(self.log_handler)
        self.auth_logger.setLevel(logging.INFO)

    def tearDown(self) -> None:
        self.auth_logger.removeHandler(self.log_handler)
        self.tmp_dir.cleanup()

    def _mock_smtp_success(self):
        captured_messages = []
        mock_server = MagicMock()
        mock_server.__enter__.return_value = mock_server
        mock_server.__exit__.return_value = False

        def _capture_send(msg):
            captured_messages.append(msg)
            return {}

        mock_server.send_message.side_effect = _capture_send
        return mock_server, captured_messages

    @staticmethod
    def _extract_otp_from_email(msg) -> str:
        plain = msg.get_body(preferencelist=("plain",)).get_content()
        for line in plain.splitlines():
            if "Verification Code:" in line:
                return line.split(":", 1)[1].strip()
        raise AssertionError("OTP not found in email body")

    def test_01_registration_smtp_starttls_delivery_and_correct_verification(self) -> None:
        mock_server, sent = self._mock_smtp_success()
        with patch("api.auth_service.smtplib.SMTP", return_value=mock_server) as m_smtp:
            res = self.client.post(
                "/api/auth/register",
                json={
                    "email": "new.user@example.com",
                    "password": "StrongPass#2026",
                    "full_name": "New User",
                    "captcha_token": "valid-captcha",
                },
            )
        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertTrue(body["email_sent"])
        self.assertEqual(body["message"], "Verification OTP sent successfully.")
        self.assertEqual(body["expires_in_seconds"], 300)

        # Verify STARTTLS and normalized Gmail App Password (spaces stripped)
        m_smtp.assert_called_once_with("smtp.gmail.com", 587, timeout=15)
        self.assertGreaterEqual(mock_server.ehlo.call_count, 2)
        mock_server.starttls.assert_called_once()
        mock_server.login.assert_called_once_with("sender@gmail.com", "abcdefghijklmnop")
        mock_server.send_message.assert_called_once()

        self.assertEqual(len(sent), 1)
        msg = sent[0]
        self.assertEqual(msg["To"], "new.user@example.com")
        self.assertIn("sender@gmail.com", msg["From"])
        html_part = msg.get_body(preferencelist=("html",)).get_content()
        self.assertIn("BUSINESS MATRIX", html_part)

        otp_code = self._extract_otp_from_email(msg)
        self.assertEqual(len(otp_code), 6)
        self.assertTrue(otp_code.isdigit())

        # Verify DB stores only hashed OTP, not plaintext, and created_at is UTC
        row = self.auth_repo.get_latest_otp("new.user@example.com", "register", unused_only=True)
        self.assertIsNotNone(row)
        self.assertNotEqual(row["otp_hash"], otp_code)
        self.assertEqual(len(row["otp_hash"]), 64)
        self.assertEqual(row["created_at"], row["last_sent_at"])

        # Verify logs never expose password or plaintext OTP
        joined_logs = "\n".join(self.log_handler.messages)
        self.assertNotIn("abcdefghijklmnop", joined_logs)
        self.assertNotIn("abcd efgh ijkl mnop", joined_logs)
        self.assertNotIn(otp_code, joined_logs)

        # Incorrect OTP rejected cleanly
        bad_ver = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "new.user@example.com", "purpose": "register", "otp": "000000" if otp_code != "000000" else "999999"},
        )
        self.assertEqual(bad_ver.status_code, 400)
        self.assertFalse(bad_ver.json()["success"])
        self.assertEqual(bad_ver.json()["code"], "otp_invalid")

        # Correct OTP verifies account and issues session cookie
        ok_ver = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "new.user@example.com", "purpose": "register", "otp": otp_code},
        )
        self.assertEqual(ok_ver.status_code, 200, ok_ver.text)
        self.assertTrue(ok_ver.json()["success"])
        self.assertTrue(ok_ver.json()["user"]["is_email_verified"])

    def test_02_expired_otp_and_resend_invalidates_previous(self) -> None:
        mock_server, sent = self._mock_smtp_success()
        with patch("api.auth_service.smtplib.SMTP", return_value=mock_server):
            r_reg = self.client.post(
                "/api/auth/register",
                json={
                    "email": "resend.user@example.com",
                    "password": "StrongPass#2026",
                    "full_name": "Resend User",
                    "captcha_token": "valid-captcha",
                },
            )
            self.assertEqual(r_reg.status_code, 201)
        first_otp = self._extract_otp_from_email(sent[-1])

        # Immediate resend blocked by cooldown
        r_fast = self.client.post(
            "/api/auth/otp/send",
            json={"email": "resend.user@example.com", "purpose": "register"},
        )
        self.assertEqual(r_fast.status_code, 429)
        self.assertFalse(r_fast.json()["success"])
        self.assertFalse(r_fast.json()["email_sent"])

        # Advance last_sent_at past cooldown and test resend
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"UPDATE email_otp_verification SET last_sent_at = {ph} WHERE normalized_email = {ph}",
                (fmt_dt(utc_now() - timedelta(seconds=90)), "resend.user@example.com"),
            )

        with patch("api.auth_service.smtplib.SMTP", return_value=mock_server):
            r_resend = self.client.post(
                "/api/auth/otp/send",
                json={"email": "resend.user@example.com", "purpose": "register"},
            )
        self.assertEqual(r_resend.status_code, 200, r_resend.text)
        self.assertTrue(r_resend.json()["success"])
        self.assertTrue(r_resend.json()["email_sent"])
        self.assertEqual(r_resend.json()["message"], "Verification OTP sent successfully.")
        second_otp = self._extract_otp_from_email(sent[-1])

        # Previous OTP must now be invalid (if different, or old row marked is_used=1)
        if first_otp != second_otp:
            r_old = self.client.post(
                "/api/auth/otp/verify",
                json={"email": "resend.user@example.com", "purpose": "register", "otp": first_otp},
            )
            self.assertEqual(r_old.status_code, 400)

        # Force expire latest OTP -> rejected, and verified_at remains NULL
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"UPDATE email_otp_verification SET expires_at = {ph} WHERE normalized_email = {ph} AND is_used = 0",
                (fmt_dt(utc_now() - timedelta(seconds=5)), "resend.user@example.com"),
            )
        r_exp = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "resend.user@example.com", "purpose": "register", "otp": second_otp},
        )
        self.assertEqual(r_exp.status_code, 400)
        self.assertEqual(r_exp.json()["code"], "otp_expired")
        latest_after_exp = self.auth_repo.get_latest_otp("resend.user@example.com", "register", unused_only=False)
        self.assertEqual(latest_after_exp["is_used"], 1)
        self.assertIsNone(latest_after_exp["verified_at"])

    def test_03_smtp_failures_never_report_success_or_create_otp(self) -> None:
        # 1) SMTP Authentication Error
        mock_auth_fail = MagicMock()
        mock_auth_fail.__enter__.return_value = mock_auth_fail
        mock_auth_fail.__exit__.return_value = False
        mock_auth_fail.login.side_effect = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")

        with patch("api.auth_service.smtplib.SMTP", return_value=mock_auth_fail):
            r_auth = self.client.post(
                "/api/auth/register",
                json={
                    "email": "authfail@example.com",
                    "password": "StrongPass#2026",
                    "full_name": "Auth Fail",
                    "captcha_token": "valid-captcha",
                },
            )
        self.assertEqual(r_auth.status_code, 502)
        b_auth = r_auth.json()
        self.assertFalse(b_auth["success"])
        self.assertFalse(b_auth["email_sent"])
        self.assertEqual(b_auth["message"], "Unable to send verification email. Please try again.")
        self.assertEqual(b_auth["code"], "smtp_auth_failed")
        # Must NOT persist a phantom OTP row when delivery fails
        self.assertIsNone(self.auth_repo.get_latest_otp("authfail@example.com", "register", unused_only=False))

        # 2) SMTP Connection Unexpectedly Closed (Gmail AUTH LOGIN fallback disconnect)
        mock_disc = MagicMock()
        mock_disc.__enter__.return_value = mock_disc
        mock_disc.__exit__.return_value = False
        mock_disc.login.side_effect = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

        with patch("api.auth_service.smtplib.SMTP", return_value=mock_disc):
            r_disc = self.client.post(
                "/api/auth/otp/send",
                json={"email": "authfail@example.com", "purpose": "register"},
            )
        self.assertEqual(r_disc.status_code, 502)
        self.assertFalse(r_disc.json()["success"])
        self.assertFalse(r_disc.json()["email_sent"])
        self.assertIsNone(self.auth_repo.get_latest_otp("authfail@example.com", "register", unused_only=False))

        # 3) SMTP Connection Timeout / Unreachable
        with patch("api.auth_service.smtplib.SMTP", side_effect=TimeoutError("timed out")):
            r_to = self.client.post(
                "/api/auth/otp/send",
                json={"email": "authfail@example.com", "purpose": "register"},
            )
        self.assertEqual(r_to.status_code, 502)
        self.assertFalse(r_to.json()["email_sent"])
        self.assertEqual(r_to.json()["code"], "smtp_connection_failed")

        # 4) Recipient Refused
        mock_refused = MagicMock()
        mock_refused.__enter__.return_value = mock_refused
        mock_refused.__exit__.return_value = False
        mock_refused.send_message.return_value = {"authfail@example.com": (550, b"User unknown")}
        with patch("api.auth_service.smtplib.SMTP", return_value=mock_refused):
            r_ref = self.client.post(
                "/api/auth/otp/send",
                json={"email": "authfail@example.com", "purpose": "register"},
            )
        self.assertEqual(r_ref.status_code, 502)
        self.assertFalse(r_ref.json()["email_sent"])
        self.assertEqual(r_ref.json()["code"], "smtp_recipient_refused")

        # 5) Invalid email format
        r_bad_email = self.client.post(
            "/api/auth/otp/send",
            json={"email": "not-an-email", "purpose": "register"},
        )
        self.assertEqual(r_bad_email.status_code, 400)
        self.assertFalse(r_bad_email.json()["success"])
        self.assertFalse(r_bad_email.json()["email_sent"])

    def test_04_concurrent_resend_requests_are_serialized(self) -> None:
        mock_server, sent = self._mock_smtp_success()
        with patch("api.auth_service.smtplib.SMTP", return_value=mock_server):
            r_reg = self.client.post(
                "/api/auth/register",
                json={
                    "email": "race.user@example.com",
                    "password": "StrongPass#2026",
                    "full_name": "Race User",
                    "captcha_token": "valid-captcha",
                },
            )
            self.assertEqual(r_reg.status_code, 201)

        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"UPDATE email_otp_verification SET last_sent_at = {ph} WHERE normalized_email = {ph}",
                (fmt_dt(utc_now() - timedelta(seconds=90)), "race.user@example.com"),
            )

        def _send_once():
            return self.client.post(
                "/api/auth/otp/send",
                json={"email": "race.user@example.com", "purpose": "register"},
            )

        with patch("api.auth_service.smtplib.SMTP", return_value=mock_server):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_send_once)
                f2 = pool.submit(_send_once)
                statuses = sorted([f1.result().status_code, f2.result().status_code])

        self.assertEqual(statuses, [200, 429])

    def test_05_frontend_otp_inputs_and_error_handling_present(self) -> None:
        website_dir = BASE_DIR.parent / "web Page"
        html = (website_dir / "index.html").read_text(encoding="utf-8")
        js = (website_dir / "auth_portal.js").read_text(encoding="utf-8")

        # 6 dedicated OTP input boxes
        for idx in range(6):
            self.assertIn(f'id="auth-otp-box-{idx}"', html)
        self.assertIn('id="auth-otp-code"', html)

        # Ensure error swallowing on /api/auth/otp/send was removed and validation/concurrency guards exist
        self.assertNotIn("}).catch(() => null);", js)
        self.assertIn("showOtpDeliveryFailedState", js)
        self.assertIn("state.otpResending", js)
        self.assertIn("Please enter all 6 digits of the verification code.", js)
        self.assertIn("btn-continue-google", html)
        self.assertIn("Continue to Google", html)
        self.assertIn("/api/auth/google/start", js)
        self.assertIn("/api/auth/captcha/challenge", js)

    def test_06_builtin_captcha_challenge_and_replay_protection(self) -> None:
        self.auth_service._settings_override = Settings(
            auth_required=True,
            auth_secret_key=self.settings.auth_secret_key,
            captcha_required=True,
            captcha_provider="builtin",
        )
        r_ch = self.client.get("/api/auth/captcha/challenge")
        self.assertEqual(r_ch.status_code, 200)
        ch = r_ch.json()
        self.assertIn("challenge_token", ch)
        self.assertIn("+", ch["question"])
        a_str, b_str = [p.strip() for p in ch["question"].split("+", 1)]
        expected_ans = str(int(a_str) + int(b_str))

        verifier = CaptchaVerifier()
        # Wrong answer fails
        ok_bad, _ = verifier.verify(f"{ch['challenge_token']}::9999", settings=self.auth_service._settings_override)
        self.assertFalse(ok_bad)
        # Tampered token fails
        ok_tamp, _ = verifier.verify(f"tampered.sig::{expected_ans}", settings=self.auth_service._settings_override)
        self.assertFalse(ok_tamp)
        # Correct answer succeeds once
        ok_good, _ = verifier.verify(f"{ch['challenge_token']}::{expected_ans}", settings=self.auth_service._settings_override)
        self.assertTrue(ok_good)
        # Replay of same challenge token is rejected
        ok_replay, _ = verifier.verify(f"{ch['challenge_token']}::{expected_ans}", settings=self.auth_service._settings_override)
        self.assertFalse(ok_replay)

    def test_07_google_oauth_direct_login_flow(self) -> None:
        # Without credentials configured, /api/auth/google/start returns 503 for JSON callers
        self.auth_service._settings_override = Settings(
            auth_required=True,
            auth_secret_key=self.settings.auth_secret_key,
            google_client_id="",
            google_client_secret="",
        )
        r_unconf = self.client.get("/api/auth/google/start?format=json")
        self.assertEqual(r_unconf.status_code, 503)
        self.assertFalse(self.client.get("/api/auth/config").json()["google_oauth_enabled"])

        # Placeholder values must NOT enable broken OAuth redirects
        self.auth_service._settings_override = Settings(
            auth_required=True,
            auth_secret_key=self.settings.auth_secret_key,
            google_client_id="your-client-id.apps.googleusercontent.com",
            google_client_secret="your-client-secret",
        )
        self.assertFalse(self.client.get("/api/auth/config").json()["google_oauth_enabled"])

        # With real-format credentials configured, /api/auth/google/start redirects to Google and /callback creates verified session
        self.auth_service._settings_override = Settings(
            auth_required=True,
            auth_secret_key=self.settings.auth_secret_key,
            google_client_id="123456789012-democlient.apps.googleusercontent.com",
            google_client_secret="GOCSPX-demoSecret1234",
        )
        self.assertTrue(self.client.get("/api/auth/config").json()["google_oauth_enabled"])

        r_start = self.client.get("/api/auth/google/start", follow_redirects=False)
        self.assertEqual(r_start.status_code, 302)
        loc = r_start.headers["location"]
        self.assertIn("accounts.google.com/o/oauth2/v2/auth", loc)
        self.assertIn("prompt=select_account", loc)
        from urllib.parse import parse_qs, urlparse
        state_val = parse_qs(urlparse(loc).query)["state"][0]

        tok_resp = MagicMock(status_code=200)
        tok_resp.json.return_value = {"id_token": "mock-id-token"}
        info_resp = MagicMock(status_code=200)
        info_resp.json.return_value = {
            "aud": "123456789012-democlient.apps.googleusercontent.com",
            "email_verified": "true",
            "email": "DirectGoogleUser@gmail.com",
            "name": "Direct Google User",
        }
        with patch("api.auth_service.requests.post", return_value=tok_resp), patch("api.auth_service.requests.get", return_value=info_resp):
            r_cb = self.client.get(
                f"/api/auth/google/callback?code=auth-code-123&state={state_val}",
                cookies={"bm_google_oauth_state": state_val},
                follow_redirects=False,
            )
        self.assertEqual(r_cb.status_code, 302)
        self.assertEqual(r_cb.headers["location"], "/")
        self.assertIn(self.auth_service._settings_override.session_cookie_name, r_cb.cookies)

        r_status = self.client.get("/api/auth/status")
        self.assertTrue(r_status.json()["authenticated"])
        self.assertEqual(r_status.json()["user"]["email"], "directgoogleuser@gmail.com")
        self.assertTrue(r_status.json()["user"]["is_email_verified"])


if __name__ == "__main__":
    unittest.main()
