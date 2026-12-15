"""Comprehensive tests for Business Matrix Authentication, Email OTP, CAPTCHA, RBAC, and Security."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import openpyxl
from starlette.testclient import TestClient

from api.auth_service import (
    AuthService,
    CaptchaVerifier,
    EmailService,
    provision_super_admin,
    verify_password,
)
from api.international_api import create_international_api_app
from config.settings import Settings
from database.auth_db import AuthRepository, fmt_dt, utc_now
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager


class _CaptureEmailService(EmailService):
    """In-memory email capture for verifying OTP generation, expiry, and cooldowns without live SMTP."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    def send_otp_email(
        self,
        to_email: str,
        otp_code: str,
        purpose: str,
        expires_minutes: int = 5,
        full_name: str = "",
        settings=None,
    ) -> str:
        self.sent.append(
            {
                "to_email": to_email,
                "otp_code": otp_code,
                "purpose": purpose,
                "expires_minutes": expires_minutes,
                "full_name": full_name,
            }
        )
        return "captured"


class _MockCaptchaVerifier(CaptchaVerifier):
    """Deterministic CAPTCHA verifier enforcing server-side token validation."""

    def verify(self, token: str, remote_ip: str = "", settings=None):
        clean = (token or "").strip()
        if clean in {"valid-captcha", "valid-recaptcha", "valid-turnstile"}:
            return True, "ok"
        return False, "Robot verification failed."


def _sample_indian_excel() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Indian Ideas"
    ws.append(
        [
            "Sr.No",
            "Business Name",
            "Economic Sector",
            "Category",
            "Subcategory",
            "Business Type",
            "Business Description",
            "Investment Required",
            "Scale of Business",
            "Business Requirements",
            "Source State",
            "Source City",
            "Machinery and Equipment",
            "Raw Material",
            "Employment",
            "Skills Required",
            "Government Schemes",
            "AI Implementation",
            "Robots Used",
        ]
    )
    ws.append(
        [
            "1",
            "Pune Smart Solar Inverter Assembly",
            "Clean Energy",
            "Solar Tech",
            "Smart Inverters",
            "Manufacturing",
            "Assembly unit for smart hybrid inverters.",
            "₹45 Lakhs",
            "Small",
            "2,000 sq ft shed",
            "Maharashtra",
            "Pune",
            "SMT line, testing rig",
            "IGBT modules, PCBs",
            "12 engineers",
            "Power electronics",
            "PMEGP",
            "Yes",
            "No",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestAuthRbacSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.db_path = self.tmp_path / "auth_rbac_test.db"
        self.db_uri = f"sqlite:///{self.db_path}"

        self.intl_db = InternationalDatabaseManager(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.repo = IntegratedMatrixRepository(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.auth_repo = AuthRepository(repo=self.repo)
        self.email_svc = _CaptureEmailService()
        self.captcha_verifier = _MockCaptchaVerifier()

        self.test_settings = Settings(
            auth_required=True,
            auth_secret_key="test-secret-key-for-hmac-and-sessions-0123456789abcdef",
            captcha_required=True,
            captcha_provider="recaptcha",
            recaptcha_site_key="test-site-key",
            recaptcha_secret_key="test-secret-key",
            otp_expiry_minutes=5,
            otp_max_attempts=5,
            otp_resend_cooldown_seconds=60,
            login_rate_limit_attempts=5,
            login_rate_limit_window_minutes=15,
            login_captcha_threshold=2,
        )
        self.auth_service = AuthService(
            auth_repo=self.auth_repo,
            email_service=self.email_svc,
            captcha_verifier=self.captcha_verifier,
            settings=self.test_settings,
        )
        self.app = create_international_api_app(
            db_manager=self.intl_db,
            integrated_repo=self.repo,
            auth_repo=self.auth_repo,
            auth_service=self.auth_service,
            require_auth=True,
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _register_and_verify_user(self, client: TestClient, email: str, password: str, name: str = "Test User") -> dict:
        r_reg = client.post(
            "/api/auth/register",
            json={
                "email": email,
                "password": password,
                "full_name": name,
                "captcha_token": "valid-captcha",
            },
        )
        self.assertEqual(r_reg.status_code, 201, r_reg.text)
        otp_code = self.email_svc.sent[-1]["otp_code"]
        r_ver = client.post(
            "/api/auth/otp/verify",
            json={"email": email, "purpose": "register", "otp": otp_code},
        )
        self.assertEqual(r_ver.status_code, 200, r_ver.text)
        return r_ver.json()["user"]

    def test_01_login_ui_elements_and_excluded_oauth_providers(self) -> None:
        r_html = self.client.get("/")
        self.assertEqual(r_html.status_code, 200)
        html = r_html.text

        # Required interactive login UI elements
        self.assertIn("bm-auth-screen", html)
        self.assertIn("bm-auth-canvas", html)
        self.assertIn("bm-bg-biz-stage", html)
        self.assertIn("bm-bg-sticker", html)
        self.assertIn("bm-sticker-label", html)
        self.assertIn("200K+ Business Ideas", html)
        self.assertNotIn("bm-bg-biz-card", html)
        self.assertIn("bm-auth-stepper", html)
        self.assertIn("bm-otp-widget", html)
        self.assertIn("bm-reg-pw-meter", html)
        self.assertIn("bm-auth-success-overlay", html)
        self.assertIn("BUSINESS MATRIX", html)
        self.assertIn("auth-email-input", html)
        self.assertIn("auth-continue-btn", html)
        self.assertIn("auth-step-otp", html)
        self.assertIn("auth-register-captcha-box", html)
        self.assertIn("Create Account", html)
        self.assertIn("Forgot Password?", html)
        self.assertIn('<script src="auth_portal.js"></script>', html)

        # Forbidden social/phone logins must NOT be present
        self.assertNotIn("Continue with Google", html)
        self.assertNotIn("Continue with Apple", html)
        self.assertNotIn("Continue with phone", html)

        r_js = self.client.get("/auth_portal.js")
        self.assertEqual(r_js.status_code, 200)
        self.assertIn("/api/auth/check-email", r_js.text)
        self.assertIn("/api/auth/otp/verify", r_js.text)
        self.assertIn("startAuthCanvas", r_js.text)
        self.assertIn("drawBusinessGrowthStreams", r_js.text)
        self.assertIn("bindInteractiveAuthEffects", r_js.text)
        self.assertNotIn("Continue with Google", r_js.text)

    def test_02_unauthenticated_api_protection_and_public_routes(self) -> None:
        # Public endpoints remain accessible
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/config").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/status").json()["authenticated"], False)

        # All protected backend APIs reject unauthenticated callers with 401
        protected_gets = [
            "/api/auth/me",
            "/api/india/ideas",
            "/api/india/statistics",
            "/api/international/ideas",
            "/api/business-ideas",
            "/api/categories",
            "/api/subcategories",
            "/api/user/profile",
            "/api/user/favourites",
            "/api/user/subscription",
            "/api/admin/users",
            "/api/superadmin/overview",
            "/api/database/backups",
        ]
        for path in protected_gets:
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 401, f"Expected 401 on {path}, got {resp.status_code}")

        self.assertEqual(self.client.post("/api/categories", json={"name": "Test"}).status_code, 401)
        self.assertEqual(self.client.post("/api/database/backup").status_code, 401)

    def test_03_email_validation_captcha_and_privilege_escalation_blocked(self) -> None:
        # Invalid email formats rejected
        for bad_email in ("", "invalid-email", "user@", "@domain.com", "a..b@example.com", "user@localhost"):
            r = self.client.post("/api/auth/check-email", json={"email": bad_email})
            self.assertEqual(r.status_code, 400, f"Should reject {bad_email}: {r.text}")

        # Missing or invalid CAPTCHA rejected on registration (never trust frontend)
        r_no_cap = self.client.post(
            "/api/auth/register",
            json={"email": "newuser@example.com", "password": "UserPass#2026", "full_name": "New User", "captcha_token": ""},
        )
        self.assertEqual(r_no_cap.status_code, 403)

        # Privilege escalation attempts rejected with 403 and logged
        for bad_role in ("admin", "super_admin", "SUPER ADMIN"):
            r_esc = self.client.post(
                "/api/auth/register",
                json={
                    "email": "attacker@example.com",
                    "password": "UserPass#2026",
                    "full_name": "Attacker",
                    "captcha_token": "valid-captcha",
                    "role": bad_role,
                },
            )
            self.assertEqual(r_esc.status_code, 403)

        # Duplicate verified email prevented (409)
        self._register_and_verify_user(self.client, "alice@example.com", "AlicePass#2026", "Alice")
        r_dup = self.client.post(
            "/api/auth/register",
            json={
                "email": "ALICE@example.com",
                "password": "AlicePass#2026",
                "full_name": "Alice Clone",
                "captcha_token": "valid-captcha",
            },
        )
        self.assertEqual(r_dup.status_code, 409)

    def test_04_captcha_http_verifier_supports_recaptcha_and_turnstile_and_fails_closed(self) -> None:
        verifier = CaptchaVerifier()
        s_recap = Settings(captcha_required=True, captcha_provider="recaptcha", recaptcha_secret_key="sec-r")
        s_turn = Settings(captcha_required=True, captcha_provider="turnstile", turnstile_secret_key="sec-t")

        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {"success": True}
        with patch("api.auth_service.requests.post", return_value=ok_resp) as m_post:
            ok1, _ = verifier.verify("tok-1", remote_ip="1.2.3.4", settings=s_recap)
            self.assertTrue(ok1)
            self.assertIn("google.com/recaptcha/api/siteverify", m_post.call_args.args[0])

            ok2, _ = verifier.verify("tok-2", remote_ip="1.2.3.4", settings=s_turn)
            self.assertTrue(ok2)
            self.assertIn("challenges.cloudflare.com/turnstile", m_post.call_args.args[0])

        # Provider rejection fails closed
        bad_resp = MagicMock(status_code=200)
        bad_resp.json.return_value = {"success": False, "error-codes": ["invalid-input-response"]}
        with patch("api.auth_service.requests.post", return_value=bad_resp):
            ok3, reason = verifier.verify("bad-tok", settings=s_recap)
            self.assertFalse(ok3)
            self.assertIn("invalid-input-response", reason)

        # Network error fails closed
        with patch("api.auth_service.requests.post", side_effect=RuntimeError("timeout")):
            ok4, _ = verifier.verify("tok-3", settings=s_recap)
            self.assertFalse(ok4)

    def test_05_otp_hashing_expiry_attempts_and_resend_cooldown(self) -> None:
        r_reg = self.client.post(
            "/api/auth/register",
            json={
                "email": "otpuser@example.com",
                "password": "OtpUser#2026",
                "full_name": "OTP Tester",
                "captcha_token": "valid-captcha",
            },
        )
        self.assertEqual(r_reg.status_code, 201)
        real_otp = self.email_svc.sent[-1]["otp_code"]

        # OTP must NOT be stored in plaintext in email_otp_verification
        latest_row = self.auth_repo.get_latest_otp("otpuser@example.com", "register", unused_only=True)
        self.assertIsNotNone(latest_row)
        self.assertNotEqual(latest_row["otp_hash"], real_otp)
        self.assertEqual(len(latest_row["otp_hash"]), 64)

        # Immediate resend blocked by 60s cooldown (429 + Retry-After)
        r_early = self.client.post("/api/auth/otp/send", json={"email": "otpuser@example.com", "purpose": "register"})
        self.assertEqual(r_early.status_code, 429)
        self.assertIn("Retry-After", r_early.headers)

        # 5 wrong attempts lock the OTP
        for _ in range(5):
            r_bad = self.client.post(
                "/api/auth/otp/verify",
                json={"email": "otpuser@example.com", "purpose": "register", "otp": "000000" if real_otp != "000000" else "999999"},
            )
            self.assertIn(r_bad.status_code, {400, 429})

        # Even correct OTP fails once attempts exceeded
        r_locked = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "otpuser@example.com", "purpose": "register", "otp": real_otp},
        )
        self.assertEqual(r_locked.status_code, 400)

        # Simulate cooldown elapsed -> resend OTP works
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"UPDATE email_otp_verification SET last_sent_at = {ph} WHERE normalized_email = {ph}",
                (fmt_dt(utc_now() - timedelta(seconds=120)), "otpuser@example.com"),
            )
        r_resend = self.client.post("/api/auth/otp/send", json={"email": "otpuser@example.com", "purpose": "register"})
        self.assertEqual(r_resend.status_code, 200)
        fresh_otp = self.email_svc.sent[-1]["otp_code"]

        # Expire OTP (> 5 minutes) -> rejected
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"UPDATE email_otp_verification SET expires_at = {ph} WHERE normalized_email = {ph} AND is_used = 0",
                (fmt_dt(utc_now() - timedelta(seconds=10)), "otpuser@example.com"),
            )
        r_exp = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "otpuser@example.com", "purpose": "register", "otp": fresh_otp},
        )
        self.assertEqual(r_exp.status_code, 400)
        self.assertEqual(r_exp.json()["code"], "otp_expired")

    def test_06_suspicious_login_captcha_rate_limit_forgot_password_and_logout(self) -> None:
        self._register_and_verify_user(self.client, "bob@example.com", "BobPass#2026", "Bob Builder")
        self.client.post("/api/auth/logout")

        # Verify Argon2id password hash stored
        raw_user = self.auth_repo.get_user_raw_by_email("bob@example.com")
        self.assertTrue(raw_user["password_hash"].startswith("$argon2id$"))
        self.assertTrue(verify_password(raw_user["password_hash"], "BobPass#2026"))

        # 2 failed login attempts trigger suspicious CAPTCHA requirement
        r_f1 = self.client.post("/api/auth/login", json={"email": "bob@example.com", "password": "WrongPassword1!"})
        self.assertEqual(r_f1.status_code, 401)
        r_f2 = self.client.post("/api/auth/login", json={"email": "bob@example.com", "password": "WrongPassword2!"})
        self.assertEqual(r_f2.status_code, 401)
        self.assertTrue(r_f2.json().get("captcha_required"))

        # Check-email also reports captcha_required=True
        r_chk = self.client.post("/api/auth/check-email", json={"email": "bob@example.com"})
        self.assertTrue(r_chk.json()["captcha_required"])

        # Login with right password WITHOUT CAPTCHA is blocked (403)
        r_no_cap = self.client.post("/api/auth/login", json={"email": "bob@example.com", "password": "BobPass#2026"})
        self.assertEqual(r_no_cap.status_code, 403)

        # Login with valid CAPTCHA succeeds
        r_ok = self.client.post(
            "/api/auth/login",
            json={"email": "bob@example.com", "password": "BobPass#2026", "captcha_token": "valid-captcha"},
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 200)

        # Logout immediately revokes session
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

        # Forgot Password & OTP Reset flow
        r_fp = self.client.post(
            "/api/auth/forgot-password",
            json={"email": "bob@example.com", "captcha_token": "valid-captcha"},
        )
        self.assertEqual(r_fp.status_code, 200)
        reset_otp = self.email_svc.sent[-1]["otp_code"]
        r_rst = self.client.post(
            "/api/auth/reset-password",
            json={"email": "bob@example.com", "otp": reset_otp, "new_password": "BobNewPass#2026"},
        )
        self.assertEqual(r_rst.status_code, 200)
        r_relogin = self.client.post(
            "/api/auth/login",
            json={"email": "bob@example.com", "password": "BobNewPass#2026"},
        )
        self.assertEqual(r_relogin.status_code, 200)

        # Account lockout after 5 consecutive failures -> 429
        self.client.post("/api/auth/logout")
        for _ in range(5):
            self.client.post(
                "/api/auth/login",
                json={"email": "bob@example.com", "password": "BadPassword#999", "captcha_token": "valid-captcha"},
            )
        r_locked = self.client.post(
            "/api/auth/login",
            json={"email": "bob@example.com", "password": "BobNewPass#2026", "captcha_token": "valid-captcha"},
        )
        self.assertEqual(r_locked.status_code, 429)

    def test_07_all_three_roles_end_to_end_rbac_and_features(self) -> None:
        # 1) Create initial Super Admin via secure setup process
        sa = provision_super_admin(
            self.auth_repo,
            email="superadmin@businessmatrix.com",
            password="SuperSecret#2026",
            full_name="Chief Owner",
        )
        self.assertEqual(sa["role"], "super_admin")

        # Seed one Indian business idea so User can browse & favourite
        idea_res = self.repo.save_generated_india_idea(
            data={
                "economic_sector": "Clean Energy",
                "category": "Solar Tech",
                "subcategory": "Microgrid EPC",
                "business_name": "Nagpur Solar Cold Storage",
                "scale_of_business": "Small",
                "investment_required": "₹55 Lakhs",
                "source_state": "Maharashtra",
                "source_city": "Nagpur",
                "location": "Nagpur, Maharashtra",
                "ai_implementation": "Yes",
                "robots_used": "No",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        idea_id = idea_res["idea_id"]

        sa_client = TestClient(self.app)
        self.assertEqual(
            sa_client.post(
                "/api/auth/login",
                json={"email": "superadmin@businessmatrix.com", "password": "SuperSecret#2026"},
            ).status_code,
            200,
        )

        # 2) Super Admin creates an Admin account (assigned_scope='indian')
        r_adm = sa_client.post(
            "/api/superadmin/admins",
            json={
                "email": "admin.india@businessmatrix.com",
                "password": "AdminIndia#2026",
                "full_name": "India Admin",
                "assigned_scope": "indian",
            },
        )
        self.assertEqual(r_adm.status_code, 201, r_adm.text)
        admin_id = r_adm.json()["user"]["id"]

        # 3) Public registration creates a standard USER account ONLY
        user_client = TestClient(self.app)
        u_info = self._register_and_verify_user(user_client, "standard.user@example.com", "UserRole#2026", "Standard User")
        self.assertEqual(u_info["role"], "user")
        user_id = u_info["id"]

        # --- Verify USER capabilities & restrictions ---
        self.assertEqual(user_client.get("/api/india/ideas").json()["total"], 1)
        self.assertEqual(user_client.get(f"/api/india/ideas/{idea_id}").status_code, 200)
        self.assertEqual(
            user_client.post("/api/user/favourites", json={"section": "india", "idea_id": idea_id}).status_code,
            201,
        )
        self.assertEqual(len(user_client.get("/api/user/favourites").json()["favourites"]), 1)
        self.assertEqual(
            user_client.put("/api/user/profile", json={"full_name": "Updated User", "company_name": "Acme Ventures"}).status_code,
            200,
        )
        # User cannot escalate role via profile update
        self.assertEqual(user_client.put("/api/user/profile", json={"role": "admin"}).status_code, 403)
        self.assertEqual(user_client.get("/api/user/subscription").json()["subscription"]["plan_tier"], "free")
        # User blocked from Admin/SuperAdmin/Excel/Write APIs
        self.assertEqual(user_client.get("/api/india/export").status_code, 403)
        self.assertEqual(user_client.post("/api/categories", json={"name": "Blocked Cat"}).status_code, 403)
        self.assertEqual(user_client.get("/api/admin/users").status_code, 403)
        self.assertEqual(user_client.get("/api/superadmin/overview").status_code, 403)
        self.assertEqual(user_client.post("/api/database/backup").status_code, 403)

        # --- Verify ADMIN capabilities & restrictions ---
        admin_client = TestClient(self.app)
        self.assertEqual(
            admin_client.post(
                "/api/auth/login",
                json={"email": "admin.india@businessmatrix.com", "password": "AdminIndia#2026"},
            ).status_code,
            200,
        )
        # Admin can create categories, subcategories, import/export Indian Excel
        self.assertEqual(
            admin_client.post("/api/categories", json={"name": "Agri Logistics", "economic_sector": "AgriTech"}).status_code,
            201,
        )
        self.assertEqual(
            admin_client.post(
                "/api/india/upload",
                files={"file": ("ind.xlsx", _sample_indian_excel(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            ).status_code,
            201,
        )
        self.assertEqual(admin_client.get("/api/india/export").status_code, 200)
        # Admin scope='indian' blocks international Excel export
        self.assertEqual(admin_client.get("/api/international/export").status_code, 403)
        # Admin sees permitted standard users ONLY (not Super Admin or Admin)
        adm_users = admin_client.get("/api/admin/users").json()["users"]
        self.assertTrue(all(u["role"] == "user" for u in adm_users))
        # Admin cannot modify Super Admin or promote user role
        self.assertEqual(admin_client.patch(f"/api/admin/users/{sa['id']}", json={"is_active": False}).status_code, 403)
        self.assertEqual(admin_client.patch(f"/api/admin/users/{user_id}", json={"role": "admin"}).status_code, 403)
        # Admin can view authorized analytics, blocked from Super Admin endpoints & DB backup
        self.assertEqual(admin_client.get("/api/admin/analytics").status_code, 200)
        self.assertEqual(admin_client.get("/api/superadmin/overview").status_code, 403)
        self.assertEqual(admin_client.post("/api/database/backup").status_code, 403)

        # --- Verify SUPER_ADMIN capabilities ---
        ov = sa_client.get("/api/superadmin/overview").json()
        self.assertEqual(ov["auth_analytics"]["users_by_role"]["super_admin"], 1)
        self.assertEqual(ov["auth_analytics"]["users_by_role"]["admin"], 1)
        self.assertEqual(ov["auth_analytics"]["users_by_role"]["user"], 1)

        # Super Admin updates User subscription
        r_sub = sa_client.put(
            f"/api/superadmin/users/{user_id}/subscription",
            json={"plan_tier": "pro", "status": "active", "max_favourites": 500},
        )
        self.assertEqual(r_sub.status_code, 200)
        self.assertEqual(user_client.get("/api/user/subscription").json()["subscription"]["plan_tier"], "pro")

        # Super Admin cannot deactivate the last active Super Admin
        self.assertEqual(sa_client.patch(f"/api/superadmin/users/{sa['id']}", json={"is_active": False}).status_code, 409)

        # Super Admin can deactivate Admin -> immediately invalidates Admin session!
        self.assertEqual(sa_client.patch(f"/api/superadmin/users/{admin_id}", json={"is_active": False}).status_code, 200)
        self.assertEqual(admin_client.get("/api/auth/me").status_code, 401)

        # Super Admin inspects activity logs & masked security settings & creates DB backup
        logs_res = sa_client.get("/api/superadmin/activity-logs").json()
        actions = {l["action"] for l in logs_res["logs"]}
        self.assertIn("super_admin_bootstrapped", actions)
        self.assertIn("admin_created", actions)
        self.assertIn("privilege_escalation_blocked", actions)
        self.assertEqual(sa_client.get("/api/superadmin/settings").status_code, 200)
        self.assertEqual(sa_client.post("/api/database/backup").status_code, 201)


if __name__ == "__main__":
    unittest.main()
