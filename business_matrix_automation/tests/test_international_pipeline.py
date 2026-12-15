"""Comprehensive test suite for Outside India Business Ideas (Tests 1-12)."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl
from starlette.testclient import TestClient

from api.international_api import create_international_api_app
from automation.international_processor import InternationalAutomationProcessor
from config.international_settings import INTERNATIONAL_EXCEL_COLUMNS
from database.international_db import InternationalDatabaseManager
from excel.international_excel import InternationalExcelExporter
from excel.international_excel_reader import InternationalExcelReader
from research.international_research import ResearchedInternationalIdea
from validation.international_validator import InternationalDataValidator, parse_international_ideas_json


def _sample_ai_json(country: str = "Germany", name: str = "Autonomous Solar Microgrid") -> str:
    return f"""```json
{{
  "ideas": [
    {{
      "business_name": "{name}",
      "economic_sector": "Clean Energy & Sustainability",
      "category": "Distributed Microgrids",
      "subcategory": "AI Solar Microgrids",
      "business_type": "Hardware + SaaS",
      "business_description": "Modular AI-managed solar microgrids with battery storage for industrial parks and rural communities, reducing diesel dependency by 60%.",
      "source_country": "{country}",
      "source_city": "Munich",
      "original_investment": "EUR 450,000 - 700,000",
      "original_currency": "EUR",
      "investment_required_in_india": "₹2.2 Crore - ₹3.8 Crore",
      "indian_market_potential": "High demand across Tier-2 industrial estates and cold-storage clusters.",
      "indian_competitors": "Limited integrated AI-microgrid turnkey providers in mid-size industrial parks.",
      "india_adaptation_possibility": "High",
      "required_changes_for_india": "Localize inverter assembly, dust-proofing for Indian climate, and DISCOM net-metering integration.",
      "suitable_indian_locations": "Pune, Nashik, Ahmedabad, Coimbatore",
      "machinery_and_equipment": "LiFePO4 battery racks, smart hybrid inverters, IoT edge controllers",
      "raw_material": "Solar PV cells, BMS boards, steel enclosures",
      "employment": "18-25 engineers and field technicians",
      "skills_required": "Power electronics, IoT telemetry, Python ML forecasting",
      "ai_implementation": "Yes",
      "robots_used": "No",
      "source_url": "https://www.gtai.de/en/invest/industries/energy",
      "research_date": "2026-12-04"
    }}
  ]
}}
```"""


def _make_researched_idea(
    business_name: str,
    country: str,
    sector: str = "Technology",
    category: str = "Artificial Intelligence",
    subcategory: str = "AI Healthcare",
    adaptation: str = "High",
) -> ResearchedInternationalIdea:
    return ResearchedInternationalIdea(
        data={
            "business_name": business_name,
            "economic_sector": sector,
            "category": category,
            "subcategory": subcategory,
            "business_type": "B2B SaaS",
            "business_description": f"{business_name} is an innovative {country} platform solving critical workflow bottlenecks.",
            "source_country": country,
            "source_city": "Berlin" if country == "Germany" else "San Francisco",
            "original_investment": "Estimated (Research-Based): $350,000",
            "original_currency": "USD" if country == "USA" else "EUR",
            "investment_required_in_india": "Estimated (Research-Based): ₹1.5 Crore - ₹2.5 Crore",
            "indian_market_potential": "High growth in metro and Tier-2 hospitals.",
            "indian_competitors": "Early-stage startups only.",
            "india_adaptation_possibility": adaptation,
            "required_changes_for_india": "ABDM compliance, vernacular UI, tiered SaaS pricing.",
            "suitable_indian_locations": "Bengaluru, Pune, Hyderabad, Mumbai",
            "machinery_and_equipment": "Cloud GPU cluster, edge diagnostic kits",
            "raw_material": "Cloud compute & medical imaging datasets",
            "employment": "15-22 specialists",
            "skills_required": "ML engineering, clinical workflow QA",
            "ai_implementation": "Yes",
            "robots_used": "No",
            "source_url": "https://www.oecd.org/digital/",
            "research_date": "2026-12-04",
        },
        verification_status="Verified",
        approval_status="Approved",
        warnings=[],
        provider="gemini",
        model="gemini-3.5-flash-lite",
    )


class TestInternationalPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.db_path = self.tmp_path / "test_intl.db"
        self.db = InternationalDatabaseManager(
            database_uri=f"sqlite:///{self.db_path}",
            auto_create_mysql_db=False,
        )
        self.db.init_database(sync_indian_categories=False)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_01_validation_and_anti_hallucination(self) -> None:
        """Tests 1 & 5: JSON parsing, estimate labeling, and ungrounded URL protection."""
        payloads = parse_international_ideas_json(_sample_ai_json("Germany", "Solar Microgrid AI"))
        self.assertEqual(len(payloads), 1)
        validator = InternationalDataValidator()

        # Case A: URL not in retrieved_urls gets caught and replaced
        res_ungrounded = validator.validate(
            payloads[0],
            target_country="Germany",
            retrieved_urls=["https://www.worldbank.org/en/topic/energy"],
        )
        self.assertTrue(res_ungrounded.is_valid)
        self.assertTrue(res_ungrounded.normalized_data["original_investment"].startswith("Estimated (Research-Based):"))
        self.assertTrue(res_ungrounded.normalized_data["investment_required_in_india"].startswith("Estimated (Research-Based):"))
        self.assertEqual(res_ungrounded.normalized_data["source_url"], "https://www.worldbank.org/en/topic/energy")
        self.assertTrue(len(res_ungrounded.warnings) >= 1)

    def test_02_taxonomy_creation_dedup_and_db_insertion(self) -> None:
        """Tests 3, 4, 6, 7: Category/Subcategory creation, fuzzy deduplication, and DB persistence."""
        idea1 = _make_researched_idea("MediScan AI", "USA", "Technology", "Artificial Intelligence", "AI Healthcare")
        res1 = self.db.save_international_idea(
            data=idea1.data,
            verification_status=idea1.verification_status,
            approval_status=idea1.approval_status,
            ai_provider=idea1.provider,
            ai_model=idea1.model,
        )
        self.assertTrue(res1["inserted"])
        self.assertTrue(res1["taxonomy"]["created_category"])
        self.assertTrue(res1["taxonomy"]["created_subcategory"])

        # Near-duplicate category/subcategory casing must reuse existing IDs
        idea2 = _make_researched_idea("RadiologyFlow", "Japan", "Technology", "artificial intelligence", "ai healthcare")
        res2 = self.db.save_international_idea(
            data=idea2.data,
            verification_status=idea2.verification_status,
            approval_status=idea2.approval_status,
            ai_provider=idea2.provider,
            ai_model=idea2.model,
        )
        self.assertTrue(res2["inserted"])
        self.assertFalse(res2["taxonomy"]["created_category"])
        self.assertFalse(res2["taxonomy"]["created_subcategory"])
        self.assertEqual(res2["taxonomy"]["category_id"], res1["taxonomy"]["category_id"])
        self.assertEqual(res2["taxonomy"]["subcategory_id"], res1["taxonomy"]["subcategory_id"])

        # Exact/near duplicate business idea in same country must be blocked
        dup = self.db.save_international_idea(
            data=idea1.data,
            verification_status=idea1.verification_status,
            approval_status=idea1.approval_status,
            ai_provider=idea1.provider,
            ai_model=idea1.model,
        )
        self.assertFalse(dup["inserted"])
        self.assertTrue(dup["duplicate"])

        kpis = self.db.get_kpis()
        self.assertEqual(kpis["total_international_ideas"], 2)
        self.assertEqual(kpis["countries_covered"], 2)

    def test_03_excel_export_exact_25_columns(self) -> None:
        """Test 8: Verify exported Excel has the exact 25 headers and populated rows."""
        idea = _make_researched_idea("RoboPack Logistics", "Germany", "Advanced Manufacturing & Robotics", "Warehouse Robotics", "Autonomous Picking")
        self.db.save_international_idea(
            data=idea.data,
            verification_status=idea.verification_status,
            approval_status=idea.approval_status,
            ai_provider=idea.provider,
            ai_model=idea.model,
        )
        out_xlsx = self.tmp_path / "outside_india_test.xlsx"
        exporter = InternationalExcelExporter(self.db)
        exporter.export_to_file(out_xlsx)
        self.assertTrue(out_xlsx.exists())

        wb = openpyxl.load_workbook(out_xlsx, read_only=True)
        try:
            self.assertIn("Outside India Business Ideas", wb.sheetnames)
            self.assertIn("Country & Sector Summary", wb.sheetnames)
            ws = wb["Outside India Business Ideas"]
            headers = tuple(c.value for c in next(ws.iter_rows(min_row=1, max_row=1)))
            self.assertEqual(headers, INTERNATIONAL_EXCEL_COLUMNS)
            self.assertEqual(len(headers), 25)
            row2 = tuple(c.value for c in next(ws.iter_rows(min_row=2, max_row=2)))
            self.assertEqual(row2[1], "RoboPack Logistics")
            self.assertEqual(row2[7], "Germany")
        finally:
            wb.close()

    def test_04_rest_api_and_dynamic_updates(self) -> None:
        """Tests 9 & 10: Backend API endpoints & live website synchronization."""
        from api.auth_service import provision_super_admin
        from database.auth_db import AuthRepository
        from database.integrated_db import IntegratedMatrixRepository

        repo = IntegratedMatrixRepository(database_uri=f"sqlite:///{self.db_path}", auto_create_mysql_db=False)
        app = create_international_api_app(db_manager=self.db, integrated_repo=repo)
        client = TestClient(app)
        provision_super_admin(AuthRepository(repo=repo), "intladmin@businessmatrix.com", "AdminPass#2026", "Intl Admin")
        self.assertEqual(
            client.post("/api/auth/login", json={"email": "intladmin@businessmatrix.com", "password": "AdminPass#2026"}).status_code,
            200,
        )

        resp_health = client.get("/api/health")
        self.assertEqual(resp_health.status_code, 200)
        self.assertEqual(resp_health.json()["status"], "ok")

        resp_portal = client.get("/")
        self.assertEqual(resp_portal.status_code, 200)
        self.assertIn("Outside India Business Ideas", resp_portal.text)

        # Save an idea in DB and confirm API immediately reflects it
        idea = _make_researched_idea("AgriDrone Vision", "Australia", "AgriTech & Food Systems", "Precision Agriculture", "Drone Crop Analytics")
        saved = self.db.save_international_idea(
            data=idea.data,
            verification_status=idea.verification_status,
            approval_status="Pending",
            ai_provider="gemini",
            ai_model="gemini-3.5-flash-lite",
        )
        idea_id = saved["idea_id"]

        # Approve via API
        resp_appr = client.post(f"/api/international/ideas/{idea_id}/approval", json={"approval_status": "Approved"})
        self.assertEqual(resp_appr.status_code, 200)

        kpis = client.get("/api/international/kpis").json()
        self.assertEqual(kpis["total_international_ideas"], 1)
        self.assertEqual(kpis["approved_ideas"], 1)

        ideas_resp = client.get("/api/international/ideas?country=Australia").json()
        self.assertEqual(ideas_resp["count"], 1)
        self.assertEqual(ideas_resp["items"][0]["business_name"], "AgriDrone Vision")

        opps = client.get("/api/international/opportunities").json()
        self.assertEqual(opps["count"], 1)

        export_resp = client.get("/api/international/export")
        self.assertEqual(export_resp.status_code, 200)
        self.assertIn("spreadsheetml", export_resp.headers["content-type"])

        # Section 1 Indian endpoints must also respond cleanly
        ind_kpi = client.get("/api/indian/kpis")
        self.assertEqual(ind_kpi.status_code, 200)
        self.assertIn("total_ideas", ind_kpi.json())
        ind_ideas = client.get("/api/indian/ideas")
        self.assertEqual(ind_ideas.status_code, 200)

    def test_06_excel_reader_template_and_sync_to_db(self) -> None:
        """Verify 25-column template creation, Excel reading, and sync into international_business_ideas."""
        idea = _make_researched_idea("CleanWater Desalination", "UAE", "Clean Energy & Sustainability", "Water Tech", "Solar Desalination")
        self.db.save_international_idea(
            data=idea.data,
            verification_status=idea.verification_status,
            approval_status=idea.approval_status,
            ai_provider=idea.provider,
            ai_model=idea.model,
        )
        exported_xlsx = self.tmp_path / "sync_source.xlsx"
        InternationalExcelExporter(self.db).export_to_file(exported_xlsx)

        # Fresh DB reads exported workbook and syncs without duplicates
        db2_path = self.tmp_path / "sync_target.db"
        db2 = InternationalDatabaseManager(database_uri=f"sqlite:///{db2_path}", auto_create_mysql_db=False)
        db2.init_database(sync_indian_categories=False)
        reader = InternationalExcelReader(exported_xlsx)
        is_valid, _raw, _map, missing = reader.inspect_headers()
        self.assertTrue(is_valid, f"Missing headers: {missing}")
        rows = reader.read_rows_for_sync()
        res = db2.sync_excel_rows(rows)
        self.assertEqual(res["inserted"], 1)
        self.assertEqual(res["duplicates"], 0)
        res2 = db2.sync_excel_rows(rows)
        self.assertEqual(res2["inserted"], 0)
        self.assertEqual(res2["duplicates"], 1)

        tmpl = InternationalExcelExporter.create_template_workbook(self.tmp_path / "tmpl.xlsx")
        self.assertTrue(tmpl.exists())

    def test_07_two_separate_section_tables_indian_and_outside_india(self) -> None:
        """Verify Section 1 (business_ideas) and Section 2 (outside_india_business_ideas) store separately."""
        from database.connection import DatabaseManager
        from tests.test_batch_and_database import _fake_outcome

        sec_db_path = self.tmp_path / "two_sections.db"
        db_indian = DatabaseManager(database_uri=f"sqlite:///{sec_db_path}", auto_create_mysql_db=False, table_prefix="")
        db_outside = DatabaseManager(
            database_uri=f"sqlite:///{sec_db_path}",
            auto_create_mysql_db=False,
            table_prefix="outside_india_",
        )
        db_indian.init_database()
        db_outside.init_database()

        out_ind = _fake_outcome("1", "Indian Dairy", "A2 Milk Processing")
        out_oi = _fake_outcome("1", "European Robotics", "Automated Cheese Packaging")

        db_indian.save_completed_research(
            sr_no="1",
            category=out_ind.category,
            subcategory=out_ind.subcategory,
            data=out_ind.data,
            source_records=out_ind.source_records,
            verification_status=out_ind.verification_status,
            ai_provider=out_ind.provider,
            ai_model=out_ind.model,
        )
        db_outside.save_completed_research(
            sr_no="1",
            category=out_oi.category,
            subcategory=out_oi.subcategory,
            data=out_oi.data,
            source_records=out_oi.source_records,
            verification_status=out_oi.verification_status,
            ai_provider=out_oi.provider,
            ai_model=out_oi.model,
        )

        self.assertEqual(db_indian.get_kpis()["total_ideas"], 1)
        self.assertEqual(db_outside.get_kpis()["total_ideas"], 1)
        self.assertEqual(db_indian.query_business_ideas()[0]["Category"], "Indian Dairy")
        self.assertEqual(db_outside.query_business_ideas()[0]["Category"], "European Robotics")

    def test_05_automation_country_selection_pause_resume_stop(self) -> None:
        """Tests 2 & 12: Multi-country automation + pause, resume, stop & checkpointing."""
        checkpoint_file = self.tmp_path / "intl_cp.json"
        call_counter = {"n": 0}

        distinct_names = [
            "MediFlow Diagnostics",
            "BioGrid Energy",
            "NanoPack Robotics",
            "AeroSense Agri",
            "CloudDock Freight",
            "VoltHub Storage",
        ]

        def fake_research(country: str, count: int = 1, category: str = "", existing_business_names=None):
            idx_num = call_counter["n"]
            call_counter["n"] += 1
            time.sleep(0.05)
            name = distinct_names[idx_num % len(distinct_names)]
            return [
                _make_researched_idea(
                    business_name=name,
                    country=country,
                    category=category or "Artificial Intelligence",
                    subcategory="AI Automation",
                )
            ]

        processor = InternationalAutomationProcessor(
            db_manager=self.db,
            provider="gemini",
            enable_web_search=False,
            auto_export_excel=False,
            checkpoint_path=checkpoint_file,
        )

        with patch("research.international_research.InternationalAIResearcher.research_country_ideas", side_effect=fake_research):
            # Start in background thread, pause, resume, then stop early
            result_holder = {}

            def _run():
                result_holder["res"] = processor.run_research(
                    countries=["USA", "UK", "Japan"],
                    categories=["Artificial Intelligence"],
                    total_ideas=6,
                )

            t = threading.Thread(target=_run)
            t.start()
            deadline = time.time() + 5.0
            while processor.get_progress().succeeded_count < 1 and time.time() < deadline:
                time.sleep(0.05)
            processor.pause()
            time.sleep(0.05)
            self.assertIn(processor.get_progress().state, {"PAUSED", "RUNNING"})
            processor.resume()
            time.sleep(0.10)
            processor.stop()
            t.join(timeout=5)

            stopped_progress = result_holder["res"]
            self.assertEqual(stopped_progress.state, "STOPPED")
            saved_before_resume = stopped_progress.succeeded_count
            self.assertGreaterEqual(saved_before_resume, 1)
            self.assertLess(saved_before_resume, 6)

            # Resume from checkpoint without duplicating prior records
            resumed_progress = processor.run_research(
                countries=["USA", "UK", "Japan"],
                categories=["Artificial Intelligence"],
                total_ideas=6,
                resume_from_checkpoint=True,
            )
            self.assertEqual(resumed_progress.state, "COMPLETED")
            total_in_db = self.db.get_kpis()["total_international_ideas"]
            self.assertEqual(total_in_db, 6)


if __name__ == "__main__":
    unittest.main()
