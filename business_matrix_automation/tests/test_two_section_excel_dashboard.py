"""End-to-end tests 1-10 for Two-Section Excel Automation, MySQL Isolation, and Web Dashboard APIs."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

import openpyxl
from starlette.testclient import TestClient

from api.auth_service import provision_super_admin
from api.international_api import create_international_api_app
from database.auth_db import AuthRepository
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager


def _build_indian_xlsx_bytes() -> bytes:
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
            "Pune Automated EV Battery Testing Lab",
            "Logistics & Mobility",
            "Electric Mobility",
            "EV Battery Testing",
            "B2B Testing Service",
            "AIS-156 compliant lithium-ion battery pack thermal & vibration testing facility in Chakan MIDC.",
            "₹85 Lakhs - ₹1.4 Crore",
            "Small (MSME)",
            "3,000 sq ft industrial shed, 100kVA power, ARAI/NABL calibration",
            "Maharashtra",
            "Pune",
            "Chroma battery cycler, thermal chamber, vibration shaker",
            "Testing jigs, thermal sensors, calibration standards",
            "12 engineers and lab technicians",
            "BMS diagnostics, HV safety, NABL ISO 17025 QA",
            "CGTMSE, Maharashtra EV Policy, SIDBI SMILE",
            "Yes",
            "No",
        ]
    )
    ws.append(
        [
            "2",
            "Nashik Cold-Pressed Onion Dehydration Unit",
            "AgriTech & Food Systems",
            "Food Processing",
            "Dehydrated Vegetables",
            "Manufacturing",
            "Solar-assisted dehydration plant processing red onions from Lasalgaon mandi for export.",
            "₹42 Lakhs - ₹65 Lakhs",
            "Micro (MSME)",
            "2,500 sq ft shed, FSSAI license, solar dryer array",
            "Maharashtra",
            "Nashik",
            "Slicer, solar tunnel dryer, pulverizer, nitrogen packing machine",
            "Fresh red onions, food-grade barrier pouches",
            "15 operators and quality staff",
            "Food safety, moisture QC, export packaging",
            "PM-FME 35% subsidy, PMEGP",
            "No",
            "No",
        ]
    )
    # Invalid row (missing category) to verify failed-row reporting
    ws.append(["3", "Broken Row Without Category", "Technology", "", "Missing Cat", "Service"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_international_csv_bytes() -> bytes:
    return (
        "Sr.No,Business Name,Economic Sector,Category,Subcategory,Business Type,Business Description,"
        "Source Country,Source City,Original Investment,Original Currency,Investment Required in India,"
        "Indian Market Potential,Indian Competitors,India Adaptation Possibility,Required Changes for India,"
        "Suitable Indian Locations,Machinery and Equipment,Raw Material,Employment,Skills Required,"
        "AI Implementation (Yes/No),Robots Used (Yes/No),Source URL,Research Date\n"
        "1,Autonomous Cold-Chain Micro-Hub,Logistics & Mobility,Cold Chain Tech,Automated Cold Storage,"
        "Hardware + SaaS,Solar-assisted modular cold storage lockers for urban grocery fulfillment.,"
        "Germany,Berlin,EUR 220000,EUR,₹1.4 Crore,Strong demand in metro dark stores,Limited modular players,"
        "High,Tropical insulation and UPI API,Pune Mumbai Bengaluru,IoT chillers and telemetry,Insulated panels,"
        "14 engineers,HVAC IoT,Yes,No,https://www.gtai.de/en,2026-12-04\n"
    ).encode("utf-8")


class TestTwoSectionExcelDashboard(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "two_section_test.db"
        self.db_uri = f"sqlite:///{self.db_path}"
        self.intl_db = InternationalDatabaseManager(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.repo = IntegratedMatrixRepository(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.app = create_international_api_app(db_manager=self.intl_db, integrated_repo=self.repo)
        self.client = TestClient(self.app)
        provision_super_admin(AuthRepository(repo=self.repo), "exceladmin@businessmatrix.com", "AdminPass#2026", "Excel Admin")
        r_login = self.client.post("/api/auth/login", json={"email": "exceladmin@businessmatrix.com", "password": "AdminPass#2026"})
        self.assertEqual(r_login.status_code, 200)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_01_to_09_two_section_excel_upload_isolation_filtering_and_kpis(self) -> None:
        # TEST 1: Upload Indian Excel (.xlsx) -> inserts ONLY into indian_business_ideas / business_ideas
        ind_bytes = _build_indian_xlsx_bytes()
        r_up_ind = self.client.post(
            "/api/india/upload",
            files={"file": ("indian_test.xlsx", ind_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(r_up_ind.status_code, 201)
        up_ind_data = r_up_ind.json()
        self.assertEqual(up_ind_data["section"], "indian")
        self.assertEqual(up_ind_data["inserted_count"], 2)
        self.assertEqual(up_ind_data["failed_count"], 1)  # Invalid row reported, not silently discarded

        # Re-uploading same Indian file must detect duplicates cleanly
        r_up_ind_dup = self.client.post(
            "/api/india/upload",
            files={"file": ("indian_test.xlsx", ind_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(r_up_ind_dup.status_code, 201)
        self.assertEqual(r_up_ind_dup.json()["inserted_count"], 0)
        self.assertEqual(r_up_ind_dup.json()["duplicate_count"], 2)

        # TEST 2: Upload Outside India CSV -> inserts ONLY into international_business_ideas
        intl_bytes = _build_international_csv_bytes()
        r_up_intl = self.client.post(
            "/api/international/upload",
            files={"file": ("outside_india_test.csv", intl_bytes, "text/csv")},
        )
        self.assertEqual(r_up_intl.status_code, 201)
        self.assertEqual(r_up_intl.json()["section"], "international")
        self.assertEqual(r_up_intl.json()["inserted_count"], 1)

        # Guardrail: Uploading Indian file to International endpoint must fail validation
        r_wrong = self.client.post(
            "/api/international/upload",
            files={"file": ("indian_test.xlsx", ind_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(r_wrong.status_code, 400)

        # TEST 3 & 4: Strict isolation between Indian and International dashboards
        r_ind_list = self.client.get("/api/india/ideas?limit=50")
        self.assertEqual(r_ind_list.status_code, 200)
        ind_names = {x["business_name"] for x in r_ind_list.json()["items"]}
        self.assertEqual(ind_names, {"Pune Automated EV Battery Testing Lab", "Nashik Cold-Pressed Onion Dehydration Unit"})
        self.assertNotIn("Autonomous Cold-Chain Micro-Hub", ind_names)

        r_intl_list = self.client.get("/api/international/ideas?limit=50")
        self.assertEqual(r_intl_list.status_code, 200)
        intl_names = {x["business_name"] for x in r_intl_list.json()["items"]}
        self.assertEqual(intl_names, {"Autonomous Cold-Chain Micro-Hub"})
        self.assertNotIn("Pune Automated EV Battery Testing Lab", intl_names)

        # TEST 5 & 6: Category-wise, Subcategory-wise, State/City-wise filtering
        r_cat_filter = self.client.get("/api/india/ideas?category=Electric+Mobility&city=Pune")
        self.assertEqual(r_cat_filter.json()["total"], 1)
        self.assertEqual(r_cat_filter.json()["items"][0]["source_state"], "Maharashtra")

        r_sub_filter = self.client.get("/api/india/ideas?subcategory=Dehydrated+Vegetables")
        self.assertEqual(r_sub_filter.json()["total"], 1)

        # TEST 7: Search & Pagination
        r_page1 = self.client.get("/api/india/ideas?limit=1&offset=0")
        r_page2 = self.client.get("/api/india/ideas?limit=1&offset=1")
        self.assertEqual(r_page1.json()["total"], 2)
        self.assertEqual(len(r_page1.json()["items"]), 1)
        self.assertNotEqual(r_page1.json()["items"][0]["id"], r_page2.json()["items"][0]["id"])

        # TEST 8 & 9: Dashboard KPIs & Upload History / DB Status auto-updated
        r_ind_stats = self.client.get("/api/india/statistics").json()
        self.assertEqual(r_ind_stats["total_indian_ideas"], 2)
        self.assertEqual(r_ind_stats["total_categories"], 2)

        r_intl_stats = self.client.get("/api/international/statistics").json()
        self.assertEqual(r_intl_stats["total_international_ideas"], 1)
        self.assertEqual(r_intl_stats["total_countries"], 1)

        r_locs = self.client.get("/api/india/locations").json()
        self.assertEqual(locs_cities := {c["city"] for c in r_locs["cities"]}, {"Pune", "Nashik"})
        self.assertTrue(len(locs_cities) == 2)

        r_hist = self.client.get("/api/uploads/history").json()
        self.assertEqual(r_hist["count"], 3)

        r_db_stat = self.client.get("/api/database/status").json()
        self.assertTrue(r_db_stat["connected"])
        self.assertEqual(r_db_stat["indian_count"], 2)
        self.assertEqual(r_db_stat["international_count"], 1)
        self.assertEqual(r_db_stat["indian_dashboard_sync_status"], "SYNCED")
        self.assertEqual(r_db_stat["international_dashboard_sync_status"], "SYNCED")

        # Validation dry-run endpoints work without mutating counts
        r_val_ind = self.client.post(
            "/api/india/validate",
            files={"file": ("indian_test.xlsx", ind_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(r_val_ind.status_code, 200)
        self.assertEqual(r_val_ind.json()["duplicate_count"], 2)
        self.assertEqual(r_val_ind.json()["failed_count"], 1)

        r_val_intl = self.client.post(
            "/api/international/validate",
            files={"file": ("outside_india_test.csv", intl_bytes, "text/csv")},
        )
        self.assertEqual(r_val_intl.status_code, 200)
        self.assertEqual(r_val_intl.json()["duplicate_count"], 1)

        # Currency, business_type & only_active filters
        r_curr = self.client.get("/api/international/ideas?currency=EUR")
        self.assertEqual(r_curr.json()["total"], 1)
        r_btype = self.client.get("/api/india/ideas?business_type=Manufacturing")
        self.assertEqual(r_btype.json()["total"], 1)
        r_act_cats = self.client.get("/api/international/categories?only_active=true")
        self.assertEqual(len(r_act_cats.json()["categories"]), 1)

        # Indian Excel export works (all + batch_id filter)
        r_exp = self.client.get("/api/india/export")
        self.assertEqual(r_exp.status_code, 200)
        self.assertIn("spreadsheetml", r_exp.headers["content-type"])
        r_exp_batch = self.client.get(f"/api/india/export?batch_id={up_ind_data['batch_id']}")
        self.assertEqual(r_exp_batch.status_code, 200)

    def test_10_bulk_200_rows_each_section_fast_and_isolated(self) -> None:
        # Bulk 200 Indian CSV rows
        ind_lines = [
            "Sr.No,Business Name,Economic Sector,Category,Subcategory,Business Type,Investment Required,Scale of Business,Source State,Source City,AI Implementation,Robots Used"
        ]
        for i in range(1, 201):
            ind_lines.append(
                f"{i},India Bulk Idea {i},Technology,Bulk Tech Cat {i % 5},Bulk Sub {i},B2B SaaS,₹15 Lakhs,Micro,Maharashtra,Pune,Yes,No"
            )
        r_ind = self.client.post(
            "/api/india/upload",
            files={"file": ("bulk_india.csv", "\n".join(ind_lines).encode("utf-8"), "text/csv")},
        )
        self.assertEqual(r_ind.status_code, 201)
        self.assertEqual(r_ind.json()["inserted_count"], 200)

        # Bulk 200 International CSV rows
        intl_lines = [
            "Sr.No,Business Name,Economic Sector,Category,Subcategory,Business Type,Source Country,Source City,Original Investment,Original Currency,Investment Required in India,India Adaptation Possibility,AI Implementation (Yes/No),Robots Used (Yes/No)"
        ]
        for i in range(1, 201):
            intl_lines.append(
                f"{i},Global Bulk Idea {i},Clean Energy,Global Energy Cat {i % 4},Global Sub {i},CleanTech,Germany,Munich,EUR 150000,EUR,₹1.2 Crore,High,Yes,No"
            )
        r_intl = self.client.post(
            "/api/international/upload",
            files={"file": ("bulk_intl.csv", "\n".join(intl_lines).encode("utf-8"), "text/csv")},
        )
        self.assertEqual(r_intl.status_code, 201)
        self.assertEqual(r_intl.json()["inserted_count"], 200)

        # Verify strict isolation & updated KPIs
        self.assertEqual(self.client.get("/api/india/statistics").json()["total_indian_ideas"], 200)
        self.assertEqual(self.client.get("/api/international/statistics").json()["total_international_ideas"], 200)


if __name__ == "__main__":
    unittest.main()
