"""Tests for Subscription Scale/Manage Ideas limits, Admin Scope & Verification, Excel Automation Table Sync, and Print Watermark."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl
from starlette.testclient import TestClient

from api.auth_service import (
    AuthService,
    CaptchaVerifier,
    EmailService,
    provision_super_admin,
)
from api.international_api import create_international_api_app
from config.settings import Settings
from database.auth_db import AuthRepository
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager
from research.ai_research import ResearchOutcome
from research.international_research import ResearchedInternationalIdea


class _CaptureEmail(EmailService):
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
        self.sent.append({"to_email": to_email, "otp_code": otp_code, "purpose": purpose})
        return "captured"


class _PassCaptcha(CaptchaVerifier):
    def verify(self, token: str, remote_ip: str = "", settings=None):
        return (token == "ok-cap", "Captcha required")


class TestAdminSubscriptionExcelAutomation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_path = Path(self.tmp_dir.name)
        self.db_path = self.tmp_path / "feature_test.db"
        self.db_uri = f"sqlite:///{self.db_path}"

        self.repo = IntegratedMatrixRepository(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.repo.init_integrated_schema(backfill_existing=False)
        self.intl_db = InternationalDatabaseManager(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.intl_db.init_database()
        self.auth_repo = AuthRepository(repo=self.repo)
        self.auth_repo.init_auth_schema()

        self.email_svc = _CaptureEmail()
        self.test_settings = Settings(
            auth_required=True,
            auth_secret_key="test-secret-key-feature-suite-0123456789abcdef",
            captcha_required=True,
            captcha_provider="recaptcha",
            recaptcha_site_key="site",
            recaptcha_secret_key="secret",
        )
        self.auth_service = AuthService(
            auth_repo=self.auth_repo,
            email_service=self.email_svc,
            captcha_verifier=_PassCaptcha(),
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
        if getattr(self.intl_db, "_engine", None) is not None:
            self.intl_db._engine.dispose()
        self.tmp_dir.cleanup()

    def _register_user(self, client: TestClient, email: str, password: str, name: str, verify: bool = True) -> dict:
        r = client.post(
            "/api/auth/register",
            json={"email": email, "password": password, "full_name": name, "captcha_token": "ok-cap"},
        )
        self.assertEqual(r.status_code, 201, r.text)
        if verify:
            otp = self.email_svc.sent[-1]["otp_code"]
            rv = client.post("/api/auth/otp/verify", json={"email": email, "purpose": "register", "otp": otp})
            self.assertEqual(rv.status_code, 200, rv.text)
            return rv.json()["user"]
        return self.auth_repo.get_user_by_id(r.json()["user_id"])  # type: ignore[return-value]

    def test_01_ui_assets_and_print_background_present(self) -> None:
        r_html = self.client.get("/")
        self.assertEqual(r_html.status_code, 200)
        html = r_html.text

        # Print watermark with Knowletive logo & One-by-One DPR Print Preview
        self.assertIn("bm-print-bg-watermark", html)
        # Universal Print & Global DPR blueprint assertions (User, Admin, Super Admin)
        self.assertIn("knowletive_print_bg.jpg", html)
        self.assertEqual(self.client.get("/knowletive_print_bg.jpg").status_code, 200)
        self.assertIn("dpr-print-preview-wrap", html)
        self.assertIn("btn-dpr-print-preview", html)
        self.assertNotIn("bm-btn-print-page", html)
        self.assertIn("btn-adm-print-page", html)
        self.assertIn("btn-sa-print-page", html)
        self.assertIn("body.bm-printing-dpr #bm-app-shell", html)
        self.assertIn("modal-sec-title-1", html)

        # Subscription Panel: User ID select, Plan Tier, Status, Section Access, Category, Scale, Subcategory
        self.assertIn('<select class="form-select form-select-sm" id="sa-sub-userid"', html)
        self.assertIn('id="sa-sub-section"', html)
        self.assertIn('value="suspended"', html)
        self.assertIn('value="inactive"', html)
        self.assertIn('id="sa-sub-scale"', html)
        self.assertIn('id="sa-sub-cat-btn"', html)
        self.assertIn('value="Enterprise"', html)
        self.assertIn('id="sa-sub-maxideas"', html)
        self.assertIn('<option value="10">10 Subcategories</option>', html)
        self.assertIn('<option value="25">25 Subcategories</option>', html)
        self.assertIn("bm-subscription-lock-banner", html)
        self.assertIn("bmSubscriptionLockModal", html)
        self.assertIn("india-subcat-cards-grid", html)
        self.assertIn("out-subcat-cards-grid", html)
        self.assertNotIn("sa-sub-maxfav", html)

        # Direct Automation Panel: No input Excel file, India Ideas & Global Ideas options, Category & Subcategory inputs
        self.assertNotIn("Section 1: Indian Business Ideas Excel", html)
        self.assertNotIn("Section 2: Outside India Business Ideas Excel", html)
        self.assertNotIn("Excel Upload History (Indian &amp; International)", html)
        self.assertNotIn("Business Ideas.xlsx", html)
        self.assertNotIn("excel-input-srno", html)
        self.assertNotIn("adm-tab-taxonomy", html)
        self.assertNotIn("adm-create-cat-form", html)
        self.assertNotIn("adm-create-sub-form", html)
        self.assertIn("excel-automation-table", html)
        self.assertIn("auto-opt-india", html)
        self.assertIn("auto-opt-global", html)
        self.assertIn("adm-auto-opt-india", html)
        self.assertIn("adm-auto-opt-global", html)
        self.assertIn("excel-input-category", html)
        self.assertIn("excel-input-subcategory", html)
        self.assertIn("adm-excel-cat", html)
        self.assertIn("adm-excel-sub", html)
        self.assertIn("adm-idea-target", html)
        self.assertIn("adm-idea-country", html)

        # Frontend JS hooks
        auth_js = self.client.get("/auth_portal.js").text
        self.assertIn("handleLiveUserUpdate", auth_js)
        self.assertIn("Pending Verification", auth_js)
        self.assertIn("verifyAdminUser", auth_js)
        self.assertIn("allowed_scale", auth_js)
        self.assertIn("max_ideas", auth_js)
        self.assertIn("/api/automation/research", auth_js)
        self.assertIn("openIntlIdeaModal", auth_js)

        live_js = self.client.get("/live_matrix.js").text
        self.assertIn("loadExcelAutomationRows", live_js)
        self.assertIn("onSubscriptionOrUserUpdated", live_js)
        self.assertIn("/api/automation/research", live_js)
        self.assertIn("/api/automation/rows", live_js)
        self.assertIn("1. Global Business Concept & Description", live_js)
        self.assertIn("10. Workforce, Employment & Skills Required", live_js)
        self.assertIn("printActiveWorkspace", live_js)

    def test_02_subscription_scale_and_manage_ideas_limit_and_admin_scope_verify(self) -> None:
        sa = provision_super_admin(self.auth_repo, "sa@bm.test", "SuperPass#2026", "Super Admin")

        # Seed 5 Indian ideas (3 Micro, 2 Small)
        for i in range(1, 6):
            scale = "Micro" if i <= 3 else "Small"
            self.repo.save_generated_india_idea(
                data={
                    "sr_no": str(i),
                    "economic_sector": "Manufacturing",
                    "category": f"Cat {i}",
                    "subcategory": f"Sub {i}",
                    "business_name": f"Idea {i}",
                    "scale_of_business": scale,
                    "investment_required": "₹10 Lakhs",
                    "location": "Pune, Maharashtra",
                    "ai_implementation": "No",
                    "robots_used": "No",
                },
                verification_status="Verified",
                approval_status="Approved",
            )

        sa_client = TestClient(self.app)
        self.assertEqual(sa_client.post("/api/auth/login", json={"email": "sa@bm.test", "password": "SuperPass#2026"}).status_code, 200)

        # Create scoped Indian admin
        r_adm = sa_client.post(
            "/api/superadmin/admins",
            json={"email": "ind.admin@bm.test", "password": "AdminPass#2026", "full_name": "Ind Admin", "assigned_scope": "indian"},
        )
        self.assertEqual(r_adm.status_code, 201, r_adm.text)

        adm_client = TestClient(self.app)
        self.assertEqual(adm_client.post("/api/auth/login", json={"email": "ind.admin@bm.test", "password": "AdminPass#2026"}).status_code, 200)

        # Duplicate Admin email is rejected cleanly with 400/409
        r_dup_adm = sa_client.post(
            "/api/superadmin/admins",
            json={"email": "ind.admin@bm.test", "password": "AdminPass#2026", "full_name": "Dup Admin", "assigned_scope": "all"},
        )
        self.assertIn(r_dup_adm.status_code, {400, 409}, r_dup_adm.text)
        self.assertIn("already exists", r_dup_adm.json().get("error", "").lower())

        # Scoped Indian admin cannot access Global sections/APIs, can access India sections
        self.assertEqual(adm_client.get("/api/india/ideas?limit=10").status_code, 200)
        self.assertEqual(adm_client.get("/api/international/ideas?limit=10").status_code, 403)
        self.assertEqual(adm_client.get("/api/international/statistics").status_code, 403)
        self.assertEqual(adm_client.get("/api/compare/categories?source_a=india&source_b=international").status_code, 403)

        # Dynamically update Admin scope to `all` -> existing session immediately gains Global access!
        adm_id = r_adm.json()["user"]["id"]
        self.assertEqual(
            sa_client.patch(f"/api/superadmin/users/{adm_id}", json={"assigned_scope": "all"}).status_code,
            200,
        )
        self.assertEqual(adm_client.get("/api/international/ideas?limit=10").status_code, 200)
        # Switch back to indian to verify scoped category check
        self.assertEqual(
            sa_client.patch(f"/api/superadmin/users/{adm_id}", json={"assigned_scope": "indian"}).status_code,
            200,
        )

        # Scoped Indian admin cannot create international or shared categories, can create indian
        self.assertEqual(adm_client.post("/api/categories", json={"name": "Blocked Intl Cat", "source_scope": "international"}).status_code, 403)
        self.assertEqual(adm_client.post("/api/categories", json={"name": "Blocked Shared Cat", "source_scope": "shared"}).status_code, 403)
        self.assertEqual(adm_client.post("/api/categories", json={"name": "Allowed Indian Cat", "source_scope": "indian"}).status_code, 201)

        # Global-only Admin can create, approve, list, and delete Global Ideas, and is blocked from India Ideas
        r_gadm = sa_client.post(
            "/api/superadmin/admins",
            json={"email": "glb.admin@bm.test", "password": "AdminPass#2026", "full_name": "Global Admin", "assigned_scope": "international"},
        )
        self.assertEqual(r_gadm.status_code, 201, r_gadm.text)
        gadm_client = TestClient(self.app)
        self.assertEqual(gadm_client.post("/api/auth/login", json={"email": "glb.admin@bm.test", "password": "AdminPass#2026"}).status_code, 200)
        self.assertEqual(gadm_client.get("/api/india/ideas?limit=10").status_code, 403)
        self.assertEqual(
            gadm_client.post("/api/business-ideas", json={"category": "Energy", "subcategory": "Solar", "business_name": "IndSolar"}).status_code,
            403,
        )
        r_gcreate = gadm_client.post(
            "/api/international/ideas",
            json={
                "category": "Robotics",
                "subcategory": "Warehouse AMR",
                "business_name": "Nordic Warehouse AMR",
                "source_country": "Germany",
            },
        )
        self.assertEqual(r_gcreate.status_code, 201, r_gcreate.text)
        g_id = r_gcreate.json()["idea_id"]
        self.assertEqual(gadm_client.post(f"/api/international/ideas/{g_id}/approval", json={"approval_status": "Approved"}).status_code, 200)
        self.assertEqual(gadm_client.get("/api/international/ideas?approval_status=All&search=Nordic").json()["total"], 1)
        self.assertEqual(gadm_client.delete(f"/api/international/ideas/{g_id}").status_code, 200)

        # Create unverified pending user and verified user
        pending_user = self._register_user(TestClient(self.app), "pending@bm.test", "UserPass#2026", "Pending User", verify=False)
        self.assertFalse(pending_user["is_email_verified"])

        # Admin verifies pending user via PATCH /api/admin/users/{id}
        r_ver = adm_client.patch(f"/api/admin/users/{pending_user['id']}", json={"is_email_verified": True, "is_active": True})
        self.assertEqual(r_ver.status_code, 200, r_ver.text)
        self.assertTrue(r_ver.json()["user"]["is_email_verified"])

        # Verified user logs in
        u_client = TestClient(self.app)
        self.assertEqual(u_client.post("/api/auth/login", json={"email": "pending@bm.test", "password": "UserPass#2026"}).status_code, 200)

        # Initially sees all 5 ideas
        self.assertEqual(u_client.get("/api/india/ideas?limit=25").json()["total"], 5)

        # Super Admin sets Section=indian, Scale=Micro, Manage Ideas=2 for this user
        r_sub = sa_client.put(
            f"/api/superadmin/users/{pending_user['id']}/subscription",
            json={"plan_tier": "pro", "status": "active", "allowed_scale": "Micro", "max_ideas": 2, "allowed_section": "indian"},
        )
        self.assertEqual(r_sub.status_code, 200, r_sub.text)
        self.assertEqual(r_sub.json()["subscription"]["allowed_scale"], "Micro")
        self.assertEqual(r_sub.json()["subscription"]["max_ideas"], 2)
        self.assertEqual(r_sub.json()["subscription"]["allowed_section"], "indian")

        # India-only user can access India Ideas, blocked from Global Ideas
        self.assertEqual(u_client.get("/api/india/ideas?limit=25&offset=0").status_code, 200)
        self.assertEqual(u_client.get("/api/international/ideas?limit=25").status_code, 403)
        self.assertEqual(u_client.get("/api/international/statistics").status_code, 403)

        # Switch user to Global Only (`international`) -> blocked from India Ideas, allowed Global Ideas
        r_sub_g = sa_client.put(
            f"/api/superadmin/users/{pending_user['id']}/subscription",
            json={"plan_tier": "pro", "status": "active", "allowed_scale": "Micro", "max_ideas": 2, "allowed_section": "international"},
        )
        self.assertEqual(r_sub_g.status_code, 200)
        self.assertEqual(r_sub_g.json()["subscription"]["allowed_section"], "international")
        self.assertEqual(u_client.get("/api/india/ideas?limit=25").status_code, 403)
        self.assertEqual(u_client.get("/api/international/ideas?limit=25").status_code, 200)

        # Switch back to `all` for subsequent assertions
        self.assertEqual(
            sa_client.put(
                f"/api/superadmin/users/{pending_user['id']}/subscription",
                json={"plan_tier": "pro", "status": "active", "allowed_scale": "Micro", "max_ideas": 2, "allowed_section": "all"},
            ).status_code,
            200,
        )

        # User now only sees 2 ideas and only Micro scale!
        r_ideas = u_client.get("/api/india/ideas?limit=25&offset=0").json()
        self.assertEqual(r_ideas["total"], 2)
        self.assertEqual(len(r_ideas["items"]), 2)
        self.assertTrue(all("Micro" in it["scale_of_business"] for it in r_ideas["items"]))

        # Subcategory endpoints enforce max_ideas = 2 subcategories + Micro scale & block unauthorized Cat 4!
        r_subs = u_client.get("/api/india/subcategories?limit=30&offset=0").json()
        self.assertEqual(r_subs["total"], 2)
        self.assertEqual(len(r_subs["subcategories"]), 2)
        allowed_first_cat = r_subs["subcategories"][0]["category"]
        r_subs_cat1 = u_client.get(f"/api/india/subcategories?category={allowed_first_cat}&limit=500&offset=0")
        self.assertEqual(r_subs_cat1.status_code, 200)
        self.assertEqual(r_subs_cat1.json()["total"], 1)
        self.assertEqual(len(r_subs_cat1.json()["subcategories"]), 1)
        r_subs_small_cat = u_client.get("/api/india/subcategories?category=Cat%204&limit=500&offset=0")
        self.assertEqual(r_subs_small_cat.status_code, 403)
        self.assertTrue(r_subs_small_cat.json().get("subscription_locked"))
        r_subs_p2 = u_client.get("/api/india/subcategories?limit=30&offset=2").json()
        self.assertEqual(len(r_subs_p2["subcategories"]), 0)

        # Category card endpoint returns authorized categories by default and marks others locked when include_locked=1
        r_cats = u_client.get("/api/india/categories").json()["categories"]
        self.assertEqual(len(r_cats), 2)
        self.assertTrue(all(not c.get("locked") for c in r_cats))
        r_cats_locked = u_client.get("/api/india/categories?include_locked=1").json()["categories"]
        self.assertEqual(len(r_cats_locked), 5)
        self.assertEqual(sum(1 for c in r_cats_locked if not c.get("locked")), 2)
        self.assertEqual(sum(1 for c in r_cats_locked if c.get("locked")), 3)

        # Statistics KPIs also clamp total_indian_ideas to Manage Ideas quota for standard users!
        r_stats = u_client.get("/api/india/statistics").json()
        self.assertEqual(r_stats["total_indian_ideas"], 2)
        self.assertEqual(r_stats["plan_max_ideas"], 2)

        # Offset beyond limit returns 0 items
        r_page2 = u_client.get("/api/india/ideas?limit=25&offset=2").json()
        self.assertEqual(r_page2["total"], 2)
        self.assertEqual(len(r_page2["items"]), 0)

        # Subscription endpoint returns updated scale & max_ideas
        r_mysub = u_client.get("/api/user/subscription").json()["subscription"]
        self.assertEqual(r_mysub["allowed_scale"], "Micro")
        self.assertEqual(r_mysub["max_ideas"], 2)

        # Super Admin sets Suspended status -> immediate 403 restriction on ideas, stats & favourites!
        r_susp = sa_client.put(
            f"/api/superadmin/users/{pending_user['id']}/subscription",
            json={"plan_tier": "free", "status": "suspended", "allowed_scale": "All", "max_ideas": 100, "allowed_section": "all"},
        )
        self.assertEqual(r_susp.status_code, 200, r_susp.text)
        self.assertEqual(r_susp.json()["subscription"]["status"], "suspended")
        r_blk = u_client.get("/api/india/ideas?limit=25")
        self.assertEqual(r_blk.status_code, 403)
        self.assertTrue(r_blk.json().get("subscription_inactive"))
        self.assertEqual(u_client.get("/api/international/ideas?limit=25").status_code, 403)
        self.assertEqual(u_client.get("/api/user/favourites").status_code, 403)
        # User can still check their own subscription status to see why access is restricted
        self.assertEqual(u_client.get("/api/user/subscription").json()["subscription"]["status"], "suspended")

        # Restore active status -> access restored immediately with new limit
        self.assertEqual(
            sa_client.put(
                f"/api/superadmin/users/{pending_user['id']}/subscription",
                json={"plan_tier": "premium", "status": "active", "allowed_scale": "All", "max_ideas": 500, "allowed_section": "all"},
            ).status_code,
            200,
        )
        self.assertEqual(u_client.get("/api/india/ideas?limit=25").json()["total"], 5)
        self.assertEqual(u_client.get("/api/international/ideas?limit=25").status_code, 200)

    def test_03_direct_automation_india_and_global_no_excel(self) -> None:
        sa = provision_super_admin(self.auth_repo, "sa@bm.test", "SuperPass#2026", "Super Admin")
        sa_client = TestClient(self.app)
        self.assertEqual(sa_client.post("/api/auth/login", json={"email": "sa@bm.test", "password": "SuperPass#2026"}).status_code, 200)

        # Provision an indian-only admin; both India Ideas & Global Ideas should still work in Direct Automation
        ind_adm = sa_client.post(
            "/api/superadmin/admins",
            json={
                "email": "indonly@bm.test",
                "full_name": "India Only Admin",
                "password": "AdminPass#2026",
                "assigned_scope": "indian",
            },
        )
        self.assertEqual(ind_adm.status_code, 201, ind_adm.text)
        ind_adm_client = TestClient(self.app)
        self.assertEqual(ind_adm_client.post("/api/auth/login", json={"email": "indonly@bm.test", "password": "AdminPass#2026"}).status_code, 200)

        # Indian-only Admin cannot run Global Ideas automation until Super Admin grants All scope
        self.assertEqual(
            ind_adm_client.post(
                "/api/automation/research",
                json={"section": "international", "category": "AgriTech", "subcategory": "Autonomous Greenhouse"},
            ).status_code,
            403,
        )

        # Wait — upgrade indonly Admin scope to `all` via Super Admin to verify live permission update!
        ind_adm_id = ind_adm.json()["user"]["id"]
        self.assertEqual(
            sa_client.patch(f"/api/superadmin/users/{ind_adm_id}", json={"assigned_scope": "all"}).status_code,
            200,
        )

        def _fake_india_research(self_r, sr_no: str, category: str, subcategory: str) -> ResearchOutcome:
            return ResearchOutcome(
                sr_no=sr_no,
                category=category,
                subcategory=subcategory,
                provider="gemini",
                model="test-model",
                data={
                    "scale_of_business": "Small",
                    "requirement_of_business": "1. Shed 2. Machinery 3. Power",
                    "investment_required": "Estimated (Research-Based): ₹25 Lakhs",
                    "capital_investment": "Fixed ₹15L, Working ₹10L",
                    "source_of_finance": "Promoter Equity & SIDBI",
                    "bank_loan_facilities": "CGTMSE & Mudra",
                    "government_policies": "MSME Act 2006",
                    "government_funds": "PMEGP",
                    "financial_assistance": "Interest Subvention",
                    "government_subsidies": "Maharashtra PSI 2024",
                    "documents_required": "Udyam, GST, PAN",
                    "area": "1,500 sq ft",
                    "location": "Pune, Maharashtra",
                    "machinery_and_equipment": "CNC & Testing Rig",
                    "raw_material_requirement": "Industrial Grade Steel",
                    "employment": "10 technicians",
                    "skills_required": "CAD/CAM operations",
                    "technology_required": "ERP & IoT Sensors",
                    "ai_implementation": "Yes",
                    "robots_used": "No",
                },
                source_records=[],
                verification_status="Verified",
            )

        def _fake_intl_research(self_r, country: str, count: int = 1, category: str = "", existing_business_names=None):
            return [
                ResearchedInternationalIdea(
                    data={
                        "business_name": "Priva Autonomous Greenhouse Control",
                        "economic_sector": "AgriTech & Food Systems",
                        "category": category or "AgriTech",
                        "subcategory": "Autonomous Greenhouse",
                        "business_type": "Hardware + SaaS",
                        "business_description": "Automated climate and fertigation control for commercial greenhouses.",
                        "source_country": country or "Netherlands",
                        "source_city": "De Lier",
                        "original_investment": "Estimated (Research-Based): €350K",
                        "original_currency": "EUR",
                        "investment_required_in_india": "Estimated (Research-Based): ₹1.8 Crores",
                        "indian_market_potential": "High demand across Nashik, Pune, and Bengaluru floriculture clusters.",
                        "indian_competitors": "Limited precision horticulture automation peers.",
                        "india_adaptation_possibility": "High",
                        "required_changes_for_india": "Localize sensor calibration and tropical humidity profiles.",
                        "suitable_indian_locations": "Pune, Nashik, Bengaluru",
                        "machinery_and_equipment": "Climate controllers, IoT sensors",
                        "raw_material": "Cloud telemetry & sensor probes",
                        "employment": "12 engineers",
                        "skills_required": "Agronomy, IoT, HVAC control",
                        "ai_implementation": "Yes",
                        "robots_used": "No",
                        "source_url": "",
                        "research_date": "2026-12-14",
                    },
                    verification_status="Verified",
                    approval_status="Approved",
                    provider="gemini",
                    model="test-model",
                )
            ]

        with patch(
            "research.ai_research.AIBusinessResearcher.research_business",
            new=_fake_india_research,
        ), patch(
            "research.international_research.InternationalAIResearcher.research_country_ideas",
            new=_fake_intl_research,
        ):
            # 1) Queue India Ideas direct research (Admin Panel / Automation Panel without SR.No or Excel file)
            r_ind = sa_client.post(
                "/api/automation/research",
                json={"section": "india", "category": "Clean Energy", "subcategory": "Smart Solar Tracker"},
            )
            self.assertIn(r_ind.status_code, {200, 202}, r_ind.text)
            self.assertEqual(r_ind.json()["added"], 1)

            # 2) Queue Global Ideas direct research (works even from an indian-scoped admin account)
            r_glb = ind_adm_client.post(
                "/api/automation/research",
                json={
                    "section": "international",
                    "category": "AgriTech",
                    "subcategory": "Autonomous Greenhouse",
                    "country": "Netherlands",
                },
            )
            self.assertIn(r_glb.status_code, {200, 202}, r_glb.text)
            self.assertEqual(r_glb.json()["added"], 1)

            # Wait for background worker to finish both jobs
            deadline = time.monotonic() + 8.0
            batch_state = "RUNNING"
            while time.monotonic() < deadline:
                st = sa_client.get("/api/automation/status").json()
                batch_state = st["batch"]["state"]
                summ = st["summary"]
                if batch_state in {"COMPLETED", "FAILED", "STOPPED"} and summ["completed_count"] == 2:
                    break
                time.sleep(0.1)

            self.assertEqual(batch_state, "COMPLETED")
            st_final = sa_client.get("/api/automation/status").json()
            self.assertEqual(st_final["summary"]["india_jobs"], 1)
            self.assertEqual(st_final["summary"]["global_jobs"], 1)
            self.assertEqual(st_final["summary"]["completed_count"], 2)

            # Verify /api/automation/rows shows both India Ideas & Global Ideas completed
            r_rows_ind = sa_client.get("/api/automation/rows?section=india&search=Solar").json()
            self.assertEqual(r_rows_ind["total"], 1)
            self.assertEqual(r_rows_ind["rows"][0]["status"], "Completed")

            r_rows_glb = sa_client.get("/api/automation/rows?section=international&search=Greenhouse").json()
            self.assertEqual(r_rows_glb["total"], 1)
            self.assertEqual(r_rows_glb["rows"][0]["status"], "Completed")

            # Verify India idea stored directly in India DB table (`business_ideas`) and served by API
            r_db_ind = sa_client.get("/api/india/ideas?search=Smart%20Solar%20Tracker").json()
            self.assertEqual(r_db_ind["total"], 1)
            self.assertEqual(r_db_ind["items"][0]["category"], "Clean Energy")
            self.assertEqual(r_db_ind["items"][0]["source_city"], "Pune")

            # Verify Global idea stored directly in Global DB table (`international_business_ideas`) and served by API
            intl_res = self.intl_db.query_international_ideas_paginated(search="Autonomous Greenhouse")
            self.assertEqual(intl_res["total"], 1)
            self.assertEqual(intl_res["items"][0]["category"], "AgriTech")
            self.assertEqual(intl_res["items"][0]["subcategory"], "Autonomous Greenhouse")
            self.assertEqual(intl_res["items"][0]["source_country"], "Netherlands")

    def test_04_user_filtered_excel_download_and_subscription_limits(self) -> None:
        provision_super_admin(self.auth_repo, "sa@bm.test", "SuperPass#2026", "Super Admin")

        for i, (scale, cat, name) in enumerate(
            [
                ("Micro", "Solar Tech", "Micro Solar Pump"),
                ("Micro", "Food Processing", "Micro Spice Mill"),
                ("Micro", "Food Processing", "Micro Millet Packager"),
                ("Small", "Solar Tech", "Small Solar EPC"),
            ],
            start=1,
        ):
            self.repo.save_generated_india_idea(
                data={
                    "sr_no": str(i),
                    "economic_sector": "Clean Energy" if cat == "Solar Tech" else "Agri & Food",
                    "category": cat,
                    "subcategory": f"Sub {i}",
                    "business_name": name,
                    "scale_of_business": scale,
                    "investment_required": "₹5 Lakhs" if scale == "Micro" else "₹45 Lakhs",
                    "location": "Pune, Maharashtra",
                    "ai_implementation": "No",
                    "robots_used": "No",
                },
                verification_status="Verified",
                approval_status="Approved",
            )

        for i, (btype, country, name) in enumerate(
            [
                ("Micro", "Japan", "Tokyo Micro Sensor"),
                ("Micro", "Germany", "Berlin Micro Hydroponics"),
                ("Small", "USA", "Austin Small Robotics"),
            ],
            start=1,
        ):
            self.intl_db.save_international_idea(
                data={
                    "business_name": name,
                    "economic_sector": "Global Tech",
                    "category": "Smart Tech",
                    "subcategory": f"Intl Sub {i}",
                    "business_type": btype,
                    "business_description": f"Desc {name}",
                    "source_country": country,
                    "source_city": "Hub",
                    "original_investment": "USD 5000",
                    "original_currency": "USD",
                    "investment_required_in_india": "₹4 Lakhs",
                    "indian_market_potential": "High",
                    "indian_competitors": "Low",
                    "india_adaptation_possibility": "High",
                    "required_changes_for_india": "Localize power",
                    "suitable_indian_locations": "Pune",
                    "machinery_and_equipment": "Kit",
                    "raw_material": "Standard",
                    "employment": "4",
                    "skills_required": "Ops",
                    "ai_implementation": "No",
                    "robots_used": "No",
                    "source_url": f"https://example.org/uexp-{i}",
                    "research_date": "2026-12-14",
                },
                verification_status="Verified",
                approval_status="Approved",
                ai_provider="test",
                ai_model="test",
            )

        # Unauthenticated filtered export must return 401
        self.assertEqual(self.client.get("/api/india/ideas/export?scale=Micro").status_code, 401)
        self.assertEqual(self.client.get("/api/international/ideas/export?scale=Micro").status_code, 401)

        # Standard user registers and logs in
        u_client = TestClient(self.app)
        user = self._register_user(u_client, "rohit.user@bm.test", "UserPass#2026", "Rohit")

        # Unfiltered bulk export remains blocked (403) for standard users
        self.assertEqual(u_client.get("/api/india/export").status_code, 403)
        self.assertEqual(u_client.get("/api/international/export").status_code, 403)

        # Filtered export without any filter (and no plan constraints) returns 400
        self.assertEqual(u_client.get("/api/india/ideas/export").status_code, 400)
        self.assertEqual(u_client.get("/api/international/ideas/export").status_code, 400)

        # Standard user applies filter and downloads Indian filtered Excel
        r_ind_exp = u_client.get("/api/india/ideas/export", params={"category": "Food Processing", "filtered": "1"})
        self.assertEqual(r_ind_exp.status_code, 200, r_ind_exp.text)
        self.assertIn("spreadsheetml", r_ind_exp.headers["content-type"])
        wb_ind = openpyxl.load_workbook(io.BytesIO(r_ind_exp.content))
        ind_rows = list(wb_ind.active.iter_rows(values_only=True))
        wb_ind.close()
        self.assertEqual(len(ind_rows), 3)  # header + 2 Food Processing rows
        self.assertEqual({r[1] for r in ind_rows[1:]}, {"Micro Spice Mill", "Micro Millet Packager"})

        # Standard user applies filter and downloads International filtered Excel
        r_intl_exp = u_client.get("/api/international/ideas/export", params={"country": "Japan", "filtered": "1"})
        self.assertEqual(r_intl_exp.status_code, 200, r_intl_exp.text)
        wb_intl = openpyxl.load_workbook(io.BytesIO(r_intl_exp.content))
        intl_rows = list(wb_intl.active.iter_rows(values_only=True))
        wb_intl.close()
        self.assertEqual(len(intl_rows), 2)
        self.assertEqual(intl_rows[1][1], "Tokyo Micro Sensor")

        # Super Admin sets subscription: Indian Only, Scale=Micro, Max Ideas=2
        sa_client = TestClient(self.app)
        self.assertEqual(sa_client.post("/api/auth/login", json={"email": "sa@bm.test", "password": "SuperPass#2026"}).status_code, 200)
        self.assertEqual(
            sa_client.put(
                f"/api/superadmin/users/{user['id']}/subscription",
                json={"plan_tier": "pro", "status": "active", "allowed_scale": "Micro", "max_ideas": 2, "allowed_section": "indian"},
            ).status_code,
            200,
        )

        # User cannot bypass scale=Small or max_ideas=2 via query params
        r_clamped = u_client.get("/api/india/ideas/export", params={"scale": "All", "filtered": "1"})
        self.assertEqual(r_clamped.status_code, 200, r_clamped.text)
        wb_clamped = openpyxl.load_workbook(io.BytesIO(r_clamped.content))
        clamped_rows = list(wb_clamped.active.iter_rows(values_only=True))
        wb_clamped.close()
        self.assertEqual(len(clamped_rows), 3)  # header + max 2 rows
        self.assertTrue(all("Micro" in str(r[8]) for r in clamped_rows[1:]))

        # User restricted to Indian section is blocked from International filtered export
        self.assertEqual(u_client.get("/api/international/ideas/export", params={"scale": "Micro"}).status_code, 403)

        # Suspended subscription blocks filtered export
        self.assertEqual(
            sa_client.put(
                f"/api/superadmin/users/{user['id']}/subscription",
                json={"plan_tier": "free", "status": "suspended", "allowed_scale": "All", "max_ideas": 10, "allowed_section": "all"},
            ).status_code,
            200,
        )
        self.assertEqual(u_client.get("/api/india/ideas/export", params={"scale": "Micro"}).status_code, 403)

        # Frontend JS wiring checks
        auth_js = self.client.get("/auth_portal.js").text
        self.assertIn("canDownloadFilteredExcel", auth_js)
        live_js = self.client.get("/live_matrix.js").text
        self.assertIn("/api/india/ideas/export", live_js)
        self.assertIn("/api/international/ideas/export", live_js)

    def test_05_superadmin_category_and_25_small_scale_subcategory_acl_workflow(self) -> None:
        provision_super_admin(self.auth_repo, "sa@bm.test", "SuperPass#2026", "Super Admin")

        # Seed 5 categories:
        # 3 target categories each have 10 Small Scale subcategories (30 Small Scale subcategories total)
        # + 2 Micro Scale subcategories inside 'Agro & Food'
        # + 2 excluded categories ('Cybersecurity', 'Luxury Retail') with Small Scale ideas
        cat_niches = {
            "Agro & Food": [
                "Millet Flour Milling", "Cold Storage Chamber", "Hydroponic Lettuce",
                "Cashew Nut Roasting", "Bio Fertilizer Compost", "Spice Grinding",
                "Honey Bottling", "Bamboo Shoot Canning", "Dairy Paneer Churning", "Dehydrated Onion Flakes",
            ],
            "Precision Engineering": [
                "CNC Shaft Turning", "Hydraulic Valve Assembly", "Powder Coating Oven",
                "Gearbox Reconditioning", "Die Casting Toolroom", "Copper Wire Drawing",
                "Fastener Thread Rolling", "Laser Sheet Cutting", "Rubber Gasket Molding", "Aluminum Extrusion Press",
            ],
            "Clean Textiles": [
                "Organic Cotton Weaving", "Jute Twine Spinning", "Bamboo Fiber Knitting",
                "Natural Indigo Dyeing", "Recycled PET Yarn", "Technical Apron Stitching",
                "Hemp Canvas Loom", "Silkworm Cocoon Reeling", "Coir Mat Tufting", "Khadi Garment Finishing",
            ],
        }
        idea_ids_by_tag: dict[str, int] = {}
        sr = 1
        for cat, niches in cat_niches.items():
            for sub_idx, sub_name in enumerate(niches, start=1):
                # Put 2 Small Scale ideas in the very first subcategory to ensure full subcategory count opens
                reps = 2 if (cat == "Agro & Food" and sub_idx == 1) else 1
                for rep_tag in (["Domestic Unit", "Export Venture"][:reps]):
                    saved = self.repo.save_generated_india_idea(
                        data={
                            "sr_no": str(sr),
                            "economic_sector": "Industry",
                            "category": cat,
                            "subcategory": sub_name,
                            "business_name": f"{sub_name} {rep_tag}",
                            "scale_of_business": "Small",
                            "investment_required": "₹40 Lakhs",
                            "location": "Pune, Maharashtra",
                            "ai_implementation": "No",
                            "robots_used": "No",
                        },
                        verification_status="Verified",
                        approval_status="Approved",
                    )
                    self.assertTrue(saved.get("inserted"), f"Failed to seed {cat}/{sub_name}: {saved}")
                    sr += 1
                    if cat == "Agro & Food" and sub_idx == 1 and rep_tag == "Domestic Unit":
                        idea_ids_by_tag["allowed_small_id"] = int(saved["idea_id"])

        # Add a Micro idea inside 'Agro & Food' (must be excluded when user has Small Scale)
        micro_saved = self.repo.save_generated_india_idea(
            data={
                "sr_no": str(sr),
                "economic_sector": "Industry",
                "category": "Agro & Food",
                "subcategory": "Micro Cold Chain Unit",
                "business_name": "Agro Micro Cold Room",
                "scale_of_business": "Micro",
                "investment_required": "₹6 Lakhs",
                "location": "Nashik, Maharashtra",
                "ai_implementation": "No",
                "robots_used": "No",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        idea_ids_by_tag["blocked_micro_id"] = int(micro_saved["idea_id"])
        sr += 1

        # Add Small Scale ideas in locked categories
        for locked_cat in ("Cybersecurity", "Luxury Retail"):
            locked_saved = self.repo.save_generated_india_idea(
                data={
                    "sr_no": str(sr),
                    "economic_sector": "Services",
                    "category": locked_cat,
                    "subcategory": f"{locked_cat} Niche 1",
                    "business_name": f"{locked_cat} Small Venture",
                    "scale_of_business": "Small",
                    "investment_required": "₹35 Lakhs",
                    "location": "Bengaluru, Karnataka",
                    "ai_implementation": "Yes",
                    "robots_used": "No",
                },
                verification_status="Verified",
                approval_status="Approved",
            )
            idea_ids_by_tag[f"locked_{locked_cat}"] = int(locked_saved["idea_id"])
            sr += 1

        sa_client = TestClient(self.app)
        self.assertEqual(sa_client.post("/api/auth/login", json={"email": "sa@bm.test", "password": "SuperPass#2026"}).status_code, 200)
        u_client = TestClient(self.app)
        std_user = self._register_user(u_client, "acl25@bm.test", "UserPass#2026", "ACL User")

        # Super Admin taxonomy picker returns categories & Small Scale subcategories
        r_tax = sa_client.get("/api/superadmin/subscription-taxonomy?section=indian&scale=Small")
        self.assertEqual(r_tax.status_code, 200, r_tax.text)
        self.assertGreaterEqual(len(r_tax.json()["india_categories"]), 5)

        # Assign 25 Small Scale subcategories across 3 categories
        r_sub = sa_client.put(
            f"/api/superadmin/users/{std_user['id']}/subscription",
            json={
                "plan_tier": "pro",
                "status": "active",
                "allowed_section": "indian",
                "allowed_scale": "Small",
                "allowed_categories": ["Agro & Food", "Precision Engineering", "Clean Textiles"],
                "max_ideas": 25,
            },
        )
        self.assertEqual(r_sub.status_code, 200, r_sub.text)
        sub_obj = r_sub.json()["subscription"]
        self.assertEqual(sub_obj["allowed_scale"], "Small")
        self.assertEqual(sub_obj["max_ideas"], 25)
        self.assertEqual(set(sub_obj["allowed_categories"]), {"Agro & Food", "Precision Engineering", "Clean Textiles"})
        self.assertEqual(len(sub_obj["allowed_subcategories"]), 25)

        # User Dashboard KPIs reflect 3 categories, 25 subcategories, and only Small Scale ideas across them
        r_stats = u_client.get("/api/india/statistics").json()
        self.assertEqual(r_stats["total_categories"], 3)
        self.assertEqual(r_stats["total_subcategories"], 25)
        self.assertEqual(r_stats["plan_allowed_subcategories_count"], 25)
        self.assertEqual(r_stats["total_indian_ideas"], 26)  # 25 niches, Niche 1 has 2 Small ideas

        # Category Cards view (`include_locked=1`) shows all 5 categories: 3 unlocked, 2 locked!
        r_cats = u_client.get("/api/india/categories?include_locked=1").json()["categories"]
        self.assertEqual(len(r_cats), 5)
        unlocked_cats = {c["category"]: c for c in r_cats if not c["locked"]}
        locked_cats = {c["category"]: c for c in r_cats if c["locked"]}
        self.assertEqual(set(unlocked_cats.keys()), {"Agro & Food", "Precision Engineering", "Clean Textiles"})
        self.assertEqual(set(locked_cats.keys()), {"Cybersecurity", "Luxury Retail"})
        self.assertEqual(sum(int(c["authorized_subcategories_count"]) for c in unlocked_cats.values()), 25)
        self.assertTrue(all(int(c["authorized_ideas_count"]) == 0 for c in locked_cats.values()))

        # Unfiltered subcategories returns exact 25 Small Scale subcategories
        r_all_subs = u_client.get("/api/india/subcategories?limit=100").json()
        self.assertEqual(r_all_subs["total"], 25)
        self.assertEqual(len(r_all_subs["subcategories"]), 25)

        # Clicking an unlocked category ('Agro & Food') returns authorized Small Scale subcategories (locked=False)
        # AND marks unassigned subcategories within that category as locked=True with 0 count!
        r_agro_subs = u_client.get("/api/india/subcategories?category=Agro%20%26%20Food&include_locked=1&limit=100").json()
        agro_auth = [s for s in r_agro_subs["subcategories"] if not s["locked"]]
        agro_locked = [s for s in r_agro_subs["subcategories"] if s["locked"]]
        self.assertGreaterEqual(len(agro_auth), 8)
        self.assertGreaterEqual(len(agro_locked), 1)
        self.assertTrue(all(int(s["total_ideas"]) == 0 for s in agro_locked))

        # Opening an authorized Subcategory Card shows ALL Small Scale ideas for that exact subcategory!
        chosen_sub = agro_auth[0]["subcategory"]
        r_ideas = u_client.get(
            "/api/india/ideas",
            params={"category": "Agro & Food", "subcategory": chosen_sub, "scale": "All", "limit": 50},
        )
        self.assertEqual(r_ideas.status_code, 200, r_ideas.text)
        items = r_ideas.json()["items"]
        self.assertGreaterEqual(len(items), 1)
        self.assertTrue(all(it["category"] == "Agro & Food" and it["subcategory"] == chosen_sub and "Small" in it["scale_of_business"] for it in items))

        # Unauthorized Category / Subcategory / direct Idea URL / Search / Export must be strictly blocked (403)!
        self.assertEqual(u_client.get("/api/india/subcategories?category=Cybersecurity").status_code, 403)
        self.assertEqual(u_client.get("/api/india/ideas?category=Cybersecurity").status_code, 403)
        self.assertEqual(u_client.get(f"/api/india/ideas?category=Agro%20%26%20Food&subcategory={agro_locked[0]['subcategory']}").status_code, 403)
        self.assertEqual(u_client.get(f"/api/india/ideas/{idea_ids_by_tag['locked_Cybersecurity']}").status_code, 403)
        self.assertEqual(u_client.get(f"/api/india/ideas/{idea_ids_by_tag['blocked_micro_id']}").status_code, 403)
        self.assertEqual(u_client.get("/api/india/ideas/export?category=Luxury%20Retail").status_code, 403)
        # Search query cannot surface unauthorized categories or Micro ideas
        r_search_cat = u_client.get("/api/india/ideas?search=Cybersecurity&limit=50").json()
        self.assertEqual(r_search_cat["total"], 0)
        r_search_micro = u_client.get("/api/india/ideas?search=Cold%20Room&limit=50").json()
        self.assertEqual(r_search_micro["total"], 0)

        # Super Admin updates user to Micro scale + ['Agro & Food'] -> permissions reflect immediately!
        r_upd = sa_client.put(
            f"/api/superadmin/users/{std_user['id']}/subscription",
            json={
                "plan_tier": "premium",
                "status": "active",
                "allowed_section": "indian",
                "allowed_scale": "Micro",
                "allowed_categories": ["Agro & Food"],
                "max_ideas": 0,
                "allowed_subcategories": [],
            },
        )
        self.assertEqual(r_upd.status_code, 200, r_upd.text)
        r_micro = u_client.get("/api/india/ideas?category=Agro%20%26%20Food&limit=50")
        self.assertEqual(r_micro.status_code, 200)
        self.assertEqual(r_micro.json()["total"], 1)
        self.assertEqual(r_micro.json()["items"][0]["id"], idea_ids_by_tag["blocked_micro_id"])
        self.assertEqual(u_client.get("/api/india/ideas?category=Clean%20Textiles").status_code, 403)


if __name__ == "__main__":
    unittest.main()
