"""Comprehensive tests for Integrated Business Matrix Platform (AI Discovery -> MySQL -> Dynamic Website)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from starlette.testclient import TestClient

from api.international_api import create_international_api_app
from automation.india_discovery_processor import IndiaDiscoveryProcessor
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager
from research.india_idea_generator import IndiaIdeaGenerator
from research.web_research import WebResearchBundle, WebSourceSnippet


def _sample_green_tech_json(
    category: str = "Green Technology",
    subcategory: str = "Solar Technology",
    business_name: str = "Solar Panel Micro-Assembly & Rooftop EPC",
    ai_impl: str = "Yes",
) -> str:
    return json.dumps(
        {
            "ideas": [
                {
                    "economic_sector": "Clean Energy & Sustainability",
                    "category": category,
                    "category_description": "Clean renewable energy, decarbonization, and sustainable industrial technologies.",
                    "subcategory": subcategory,
                    "subcategory_description": "Photovoltaic panel assembly, solar EPC, and smart grid integration.",
                    "business_name": business_name,
                    "business_description": "Turnkey commercial rooftop solar EPC and smart inverter monitoring venture serving MSME factories across Maharashtra.",
                    "scale_of_business": "Small (MSME)",
                    "requirement_of_business": "1. Industrial shed 2. Testing rig 3. 3-phase power 4. MNRE/DISCOM approvals 5. B2B EPC sales",
                    "investment_required": "Estimated (Research-Based): ₹35 Lakhs - ₹75 Lakhs",
                    "capital_investment": "Estimated (Research-Based): Fixed Capital ₹22 Lakhs, Working Capital ₹18 Lakhs",
                    "source_of_finance": "25% Promoter Equity, 75% Bank Term Loan under CGTMSE/SIDBI",
                    "bank_loan_facilities": "SIDBI SMILE, SBI Surya Shakti Solar Finance, CGTMSE up to ₹5 Cr",
                    "government_policies": "National Solar Mission, Maharashtra Renewable Energy Policy 2020",
                    "government_funds": "MNRE Grid-Connected Rooftop Solar Programme",
                    "financial_assistance": "SIDBI green energy concessional interest subvention",
                    "government_subsidies": "Maharashtra PSI 2019/2024 SGST & stamp duty exemptions in Group C/D MIDC zones",
                    "documents_required": "Udyam Registration, GST, PAN, MPCB Consent, Electrical Contractor License",
                    "area": "2,500 - 4,000 sq. ft.",
                    "location": "Pune (Chakan/Bhosari MIDC), Nashik (Ambad MIDC), Mumbai MMR",
                    "machinery_and_equipment": "IV curve tracer, EL tester, solar crimping & torque tooling, thermal drone",
                    "raw_material_requirement": "Mono-PERC/TOPCon PV modules, string inverters, GI mounting structures, DC cables",
                    "employment": "12-18 engineers, certified solar technicians, and site supervisors",
                    "skills_required": "PV system design, PVsyst simulation, electrical safety, net-metering compliance",
                    "technology_required": "IoT string monitoring, SCADA analytics, PVsyst CAD",
                    "ai_implementation": ai_impl,
                    "robots_used": "No",
                    "source_attributions": [
                        {
                            "information_field": "Government policies",
                            "source_name": "MNRE India",
                            "source_url": "https://mnre.gov.in/",
                            "is_estimate": False,
                        }
                    ],
                }
            ]
        }
    )


class TestIntegratedWebsitePipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.db_path = self.tmp_path / "integrated_test.db"
        self.db_uri = f"sqlite:///{self.db_path}"
        self.repo = IntegratedMatrixRepository(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.repo.init_integrated_schema(backfill_existing=False)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_01_ai_validation_and_approval_policy(self) -> None:
        bundle = WebResearchBundle(
            category="Green Technology",
            subcategory="Solar Technology",
            snippets=[
                WebSourceSnippet(
                    title="MNRE Official Portal",
                    url="https://mnre.gov.in/",
                    snippet="Ministry of New and Renewable Energy rooftop solar guidelines.",
                    query="solar mnre",
                )
            ],
        )
        gen = IndiaIdeaGenerator(enable_web_search=False, auto_approve_verified=True)
        ideas = gen.validate_raw_response(_sample_green_tech_json(), web_bundle=bundle)
        self.assertEqual(len(ideas), 1)
        self.assertIn(ideas[0].verification_status, {"Verified", "Partially Verified"})
        self.assertEqual(ideas[0].approval_status, "Approved")
        self.assertEqual(ideas[0].data["ai_implementation"], "Yes")
        self.assertIn("Pune", ideas[0].data["location"])

        # Unverified when auto_approve_verified=False -> saved as Pending
        gen_strict = IndiaIdeaGenerator(enable_web_search=False, auto_approve_verified=False)
        pending_ideas = gen_strict.validate_raw_response(_sample_green_tech_json(), web_bundle=bundle)
        self.assertEqual(pending_ideas[0].approval_status, "Pending")

        # Invalid binary value -> raises ValueError (rejected)
        with self.assertRaises(ValueError):
            gen.validate_raw_response(_sample_green_tech_json(ai_impl="Maybe"), web_bundle=bundle)

    def test_02_taxonomy_creation_dedup_and_discovery_processor(self) -> None:
        class FakeGenerator(IndiaIdeaGenerator):
            def __init__(self) -> None:
                super().__init__(enable_web_search=False, auto_approve_verified=True)
                self.calls = 0

            def generate_ideas(self, **kwargs):
                self.calls += 1
                bundle = WebResearchBundle(
                    category="Green Technology",
                    subcategory="Solar Technology",
                    snippets=[
                        WebSourceSnippet(
                            title="MNRE",
                            url="https://mnre.gov.in/",
                            snippet="Solar policy",
                            query="solar",
                        )
                    ],
                )
                if self.calls == 1:
                    return self.validate_raw_response(
                        _sample_green_tech_json("Green Technology", "Solar Technology", "Solar Panel Manufacturing"),
                        web_bundle=bundle,
                    )
                if self.calls == 2:
                    # Same category (case variant), new subcategory
                    return self.validate_raw_response(
                        _sample_green_tech_json("green technology", "Green Hydrogen", "Electrolyzer Skid Assembly"),
                        web_bundle=bundle,
                    )
                # Duplicate of #1 -> must be caught & skipped
                return self.validate_raw_response(
                    _sample_green_tech_json("Green Technology", "Solar Technology", "Solar Panel Manufacturing"),
                    web_bundle=bundle,
                )

        proc = IndiaDiscoveryProcessor(repo=self.repo)
        progress = proc.run_discovery(
            categories=["Green Technology"],
            total_ideas=3,
            chunk_size=1,
            generator=FakeGenerator(),
        )
        self.assertEqual(progress.state, "COMPLETED")
        self.assertEqual(progress.succeeded_count, 2)
        self.assertEqual(progress.duplicate_count, 1)
        self.assertEqual(progress.new_categories_count, 1)
        self.assertEqual(progress.new_subcategories_count, 2)

        stats = self.repo.get_dashboard_statistics()
        self.assertEqual(stats["total_business_ideas"], 2)
        self.assertEqual(stats["ai_generated_ideas"], 2)
        self.assertTrue(len(stats["latest_website_syncs"]) >= 2)
        self.assertTrue(len(stats["latest_ai_research_updates"]) >= 3)

    def test_03_integrated_rest_api_crud_approval_backup_and_auth(self) -> None:
        intl_db = InternationalDatabaseManager(database_uri=self.db_uri, auto_create_mysql_db=False)
        app = create_international_api_app(
            db_manager=intl_db,
            integrated_repo=self.repo,
            auth_token="secret-matrix-token",
        )
        client = TestClient(app)

        # Auth check: unauthenticated POST and GET rejected with 401
        unauth = client.post("/api/categories", json={"name": "Space Technology", "economic_sector": "Technology"})
        self.assertEqual(unauth.status_code, 401)
        unauth_get = client.get("/api/business-ideas")
        self.assertEqual(unauth_get.status_code, 401)

        headers = {"X-API-Key": "secret-matrix-token"}

        # Create Category & Subcategory via API
        r_cat = client.post(
            "/api/categories",
            headers=headers,
            json={
                "name": "Space Technology",
                "economic_sector": "Advanced Manufacturing & Robotics",
                "description": "Small satellite, propulsion, and orbital telemetry ventures.",
            },
        )
        self.assertEqual(r_cat.status_code, 201)

        r_sub = client.post(
            "/api/subcategories",
            headers=headers,
            json={"category": "Space Technology", "name": "CubeSat Ground Stations"},
        )
        self.assertEqual(r_sub.status_code, 201)

        # Create Pending Business Idea -> Verify filter + Approval -> Verify statistics
        r_idea = client.post(
            "/api/business-ideas",
            headers=headers,
            json={
                "economic_sector": "Advanced Manufacturing & Robotics",
                "category": "Space Technology",
                "subcategory": "CubeSat Ground Stations",
                "business_name": "Nashik CubeSat Telemetry Ground Station",
                "business_description": "Commercial S/X-band satellite tracking station for Indian private space startups.",
                "scale_of_business": "Small (MSME)",
                "investment_required": "₹95 Lakhs - ₹1.4 Crore",
                "location": "Nashik, Pune (Maharashtra)",
                "ai_implementation": "Yes",
                "robots_used": "No",
                "approval_status": "Pending",
            },
        )
        self.assertEqual(r_idea.status_code, 201)
        idea_id = r_idea.json()["idea_id"]

        # Duplicate check via API returns 409
        r_dup = client.post(
            "/api/business-ideas",
            headers=headers,
            json={
                "category": "Space Technology",
                "subcategory": "CubeSat Ground Stations",
                "business_name": "Nashik CubeSat Telemetry Ground Station",
            },
        )
        self.assertEqual(r_dup.status_code, 409)

        # Approve via API
        r_app = client.post(
            f"/api/business-ideas/{idea_id}/approval",
            headers=headers,
            json={"approval_status": "Approved"},
        )
        self.assertEqual(r_app.status_code, 200)

        # Query ideas by location & category
        r_list = client.get("/api/business-ideas?category=Space+Technology&location=Nashik", headers=headers)
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(r_list.json()["total"], 1)
        self.assertEqual(r_list.json()["items"][0]["business_name"], "Nashik CubeSat Telemetry Ground Station")

        # Detail endpoint
        r_det = client.get(f"/api/business-ideas/{idea_id}", headers=headers)
        self.assertEqual(r_det.status_code, 200)
        self.assertEqual(r_det.json()["approval_status"], "Approved")

        # Dashboard statistics & sync logs
        r_stats = client.get("/api/dashboard/statistics", headers=headers)
        self.assertEqual(r_stats.status_code, 200)
        self.assertEqual(r_stats.json()["total_business_ideas"], 1)
        self.assertGreaterEqual(r_stats.json()["total_categories"], 1)

        r_sync = client.get("/api/sync-logs", headers=headers)
        self.assertEqual(r_sync.status_code, 200)
        self.assertGreaterEqual(r_sync.json()["count"], 3)

        # Website JS bridge served cleanly
        r_js = client.get("/live_matrix.js")
        self.assertEqual(r_js.status_code, 200)
        self.assertIn("window.LiveMatrix", r_js.text)


if __name__ == "__main__":
    unittest.main()
