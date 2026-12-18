"""Comprehensive Tests 1-12 for Business Matrix Website MySQL Two-Section Integration."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from api.auth_service import provision_super_admin
from api.international_api import create_international_api_app
from config.settings import Settings
from database.auth_db import AuthRepository
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager


class TestMySQLTwoSectionWebsite(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "mysql_two_section_test.db"
        self.db_uri = f"sqlite:///{self.db_path}"
        self.intl_db = InternationalDatabaseManager(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.repo = IntegratedMatrixRepository(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.app = create_international_api_app(db_manager=self.intl_db, integrated_repo=self.repo)
        self.client = TestClient(self.app)
        provision_super_admin(AuthRepository(repo=self.repo), "testadmin@businessmatrix.com", "AdminPass#2026", "Test Admin")
        r_login = self.client.post("/api/auth/login", json={"email": "testadmin@businessmatrix.com", "password": "AdminPass#2026"})
        self.assertEqual(r_login.status_code, 200)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_01_env_db_prefix_settings_support(self) -> None:
        with patch.dict(
            os.environ,
            {
                "DB_HOST": "10.0.0.5",
                "DB_PORT": "3307",
                "DB_USER": "matrix_user",
                "DB_PASSWORD": "secret",
                "DB_NAME": "business_matrix_local_test",
            },
            clear=False,
        ):
            s = Settings()
            self.assertEqual(s.mysql_host, "10.0.0.5")
            self.assertEqual(s.mysql_port, 3307)
            self.assertEqual(s.mysql_user, "matrix_user")
            self.assertEqual(s.mysql_database, "business_matrix_local_test")

    def test_02_website_html_and_live_matrix_js_structure(self) -> None:
        r_html = self.client.get("/")
        self.assertEqual(r_html.status_code, 200)
        html = r_html.text

        # Static Excel app_data.js script tag & Live SQL/AI Hub must be removed
        self.assertNotIn('<script src="app_data.js"></script>', html)
        self.assertNotIn("sec-btn-live", html)
        self.assertNotIn("page_live_home", html)
        self.assertNotIn("Live MySQL &amp; AI Hub", html)

        # Two main MySQL sections & live_matrix.js must be present; India vs Global Matrix replaced by Category & Subcategory Comparison
        self.assertIn('<script src="live_matrix.js"></script>', html)
        self.assertIn("sec-btn-india", html)
        self.assertIn("sec-btn-out", html)
        self.assertNotIn("sec-btn-benchmark", html)
        self.assertNotIn("page_benchmark", html)
        self.assertNotIn("benchmark-table-body", html)
        self.assertNotIn("India vs Global Matrix", html)
        self.assertIn("sec-btn-compare", html)
        self.assertIn("page_compare_categories", html)
        self.assertIn("page_compare_subcategories", html)
        self.assertIn("cmp-cat-table-body", html)
        self.assertIn("cmp-sub-table-body", html)
        self.assertIn("MySQL: business_ideas", html)
        self.assertIn("MySQL: international_business_ideas", html)
        self.assertIn("out-category-cards-grid", html)
        self.assertNotIn("19,919 ideas", html)
        self.assertNotIn("Specialty Fluoropolymers", html)

        r_js = self.client.get("/live_matrix.js")
        self.assertEqual(r_js.status_code, 200)
        self.assertIn("/api/india/ideas", r_js.text)
        self.assertIn("/api/international/ideas", r_js.text)
        self.assertIn("/api/compare/categories", r_js.text)
        self.assertIn("/api/compare/subcategories", r_js.text)
        self.assertNotIn("refreshBenchmark", r_js.text)
        self.assertNotIn("page_benchmark", r_js.text)
        self.assertNotIn("page_live_", r_js.text)

    def test_03_to_11_isolation_filtering_sorting_pagination_and_details(self) -> None:
        # Insert 2 Indian records (Section 1)
        ind1 = self.repo.save_generated_india_idea(
            data={
                "economic_sector": "Clean Energy & Climate Tech",
                "category": "Solar Microgrids",
                "subcategory": "Rural DC Solar Grid",
                "business_name": "Solapur Solar Cold Chain Hub",
                "business_description": "Off-grid cold storage microgrid in Maharashtra.",
                "scale_of_business": "Small",
                "investment_required": "45 Lakhs",
                "source_state": "Maharashtra",
                "source_city": "Solapur",
                "location": "Solapur, Maharashtra",
                "ai_implementation": "Yes",
                "robots_used": "No",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        ind2 = self.repo.save_generated_india_idea(
            data={
                "economic_sector": "Manufacturing & Robotics",
                "category": "Precision CNC",
                "subcategory": "Robotic Welding Cell",
                "business_name": "Chakan Auto Robotic Cell",
                "business_description": "Automated EV sub-frame welding unit in Pune.",
                "scale_of_business": "Medium",
                "investment_required": "1.8 Crore",
                "source_state": "Maharashtra",
                "source_city": "Pune",
                "location": "Pune, Maharashtra",
                "ai_implementation": "Yes",
                "robots_used": "Yes",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        self.assertTrue(ind1["inserted"])
        self.assertTrue(ind2["inserted"])

        # Insert 1 International record (Section 2)
        intl1 = self.intl_db.save_international_idea(
            data={
                "business_name": "Munich Autonomous Biogas Digester",
                "economic_sector": "Clean Energy & Climate Tech",
                "category": "Bioenergy Systems",
                "subcategory": "Modular Biogas",
                "business_type": "CleanTech Hardware",
                "business_description": "Automated anaerobic digester for industrial parks.",
                "source_country": "Germany",
                "source_city": "Munich",
                "original_investment": "EUR 350000",
                "original_currency": "EUR",
                "investment_required_in_india": "₹2.2 Crore",
                "indian_market_potential": "High in Maharashtra sugar belt",
                "indian_competitors": "Limited modular biogas automation",
                "india_adaptation_possibility": "High",
                "required_changes_for_india": "High-moisture feedstock pre-treatment",
                "suitable_indian_locations": "Pune, Kolhapur",
                "machinery_and_equipment": "PLC Digester, Gas Scrubber",
                "raw_material": "Agri waste, Press mud",
                "employment": "12 engineers",
                "skills_required": "Process control",
                "ai_implementation": "Yes",
                "robots_used": "No",
                "source_url": "https://example.org/biogas",
                "research_date": "2026-12-04",
            },
            verification_status="Verified",
            approval_status="Approved",
            ai_provider="test",
            ai_model="test",
        )
        self.assertTrue(intl1["inserted"])

        # Section 1 statistics
        r_ind_stats = self.client.get("/api/india/statistics").json()
        self.assertEqual(r_ind_stats["total_indian_ideas"], 2)
        self.assertEqual(r_ind_stats["total_categories"], 2)
        self.assertEqual(r_ind_stats["ai_enabled"], 2)
        self.assertEqual(r_ind_stats["robots_used"], 1)

        # Section 2 statistics
        r_intl_stats = self.client.get("/api/international/statistics").json()
        self.assertEqual(r_intl_stats["total_international_ideas"], 1)
        self.assertEqual(r_intl_stats["total_countries"], 1)
        self.assertEqual(r_intl_stats["ai_enabled"], 1)
        self.assertEqual(r_intl_stats["robots_used"], 0)

        # Isolation: India query never returns German biogas, International never returns Solapur/Chakan
        r_ind_q = self.client.get("/api/india/ideas?robots=Yes&state=Maharashtra&sort_by=business_name&sort_dir=asc")
        self.assertEqual(r_ind_q.status_code, 200)
        self.assertEqual(r_ind_q.json()["total"], 1)
        self.assertEqual(r_ind_q.json()["items"][0]["business_name"], "Chakan Auto Robotic Cell")

        r_intl_q = self.client.get("/api/international/ideas?country=Germany&adaptation=High")
        self.assertEqual(r_intl_q.status_code, 200)
        self.assertEqual(r_intl_q.json()["total"], 1)
        self.assertEqual(r_intl_q.json()["items"][0]["business_name"], "Munich Autonomous Biogas Digester")

        # Detail endpoints
        ind_id = r_ind_q.json()["items"][0]["id"]
        intl_id = r_intl_q.json()["items"][0]["id"]
        self.assertEqual(self.client.get(f"/api/india/ideas/{ind_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/international/ideas/{intl_id}").status_code, 200)
        self.assertEqual(self.client.get("/api/india/ideas/999999").status_code, 404)
        self.assertEqual(self.client.get("/api/international/ideas/999999").status_code, 404)

        # GDP sectors & crosswalk & live benchmark endpoints work cleanly from DB
        r_gdp = self.client.get("/api/gdp-sectors")
        self.assertEqual(r_gdp.status_code, 200)
        self.assertIn("sectors", r_gdp.json())

        r_cw = self.client.get("/api/gdp-crosswalk")
        self.assertEqual(r_cw.status_code, 200)
        cw = r_cw.json().get("crosswalk", [])
        self.assertGreaterEqual(len(cw), 2)
        self.assertTrue(len(cw[0].get("top_opportunities", [])) >= 1)

        r_bm = self.client.get("/api/benchmark")
        self.assertEqual(r_bm.status_code, 200)
        bm = r_bm.json()
        self.assertEqual(bm["india"]["total"], 2)
        self.assertEqual(bm["international"]["total"], 1)

    def test_12_exact_subcategory_isolation_multi_filters_and_dynamic_updates(self) -> None:
        # Create India records where one subcategory is a substring of another in the same category
        r1 = self.repo.save_generated_india_idea(
            data={
                "economic_sector": "Manufacturing & Robotics",
                "category": "Manufacturing",
                "subcategory": "Defence Manufacturing",
                "business_name": "Defence Manufacturing Unit A",
                "business_description": "Precision defence assemblies.",
                "scale_of_business": "Small",
                "investment_required": "45 Lakhs",
                "source_of_finance": "CGTMSE + SIDBI",
                "area": "3,000 sq. ft.",
                "source_state": "Maharashtra",
                "source_city": "Pune",
                "location": "Chakan MIDC, Pune, Maharashtra",
                "technology_required": "5-Axis CNC & SAP ERP",
                "ai_implementation": "Yes",
                "robots_used": "No",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        r2 = self.repo.save_generated_india_idea(
            data={
                "economic_sector": "Manufacturing & Robotics",
                "category": "Manufacturing",
                "subcategory": "Defence Manufacturing & Military Supplies",
                "business_name": "Military Tactical Gear Hub",
                "business_description": "Military grade tactical supplies.",
                "scale_of_business": "Medium",
                "investment_required": "2.50 Cr",
                "source_of_finance": "EXIM Bank & Term Loan",
                "area": "12,000 sq. ft.",
                "source_state": "Maharashtra",
                "source_city": "Nashik",
                "location": "Ambad MIDC, Nashik, Maharashtra",
                "technology_required": "SCADA & Automated Testing",
                "ai_implementation": "Yes",
                "robots_used": "Yes",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        self.assertTrue(r1["inserted"])
        self.assertTrue(r2["inserted"])

        # Exact subcategory filtering must NOT mix 'Defence Manufacturing' with 'Defence Manufacturing & Military Supplies'
        res_exact = self.client.get(
            "/api/india/ideas",
            params={"category": "Manufacturing", "subcategory": "Defence Manufacturing"},
        ).json()
        self.assertEqual(res_exact["total"], 1)
        self.assertEqual(res_exact["items"][0]["subcategory"], "Defence Manufacturing")

        res_exact_2 = self.client.get(
            "/api/india/ideas",
            params={"category": "Manufacturing", "subcategory": "Defence Manufacturing & Military Supplies"},
        ).json()
        self.assertEqual(res_exact_2["total"], 1)
        self.assertEqual(res_exact_2["items"][0]["business_name"], "Military Tactical Gear Hub")

        # Multi-filter query (Area, Source of Finance, Technology, Location, AI, Robots)
        res_multi = self.client.get(
            "/api/india/ideas",
            params={
                "category": "Manufacturing",
                "scale": "Medium",
                "location": "Nashik",
                "area": "12,000",
                "source_of_finance": "EXIM",
                "technology": "SCADA",
                "ai": "Yes",
                "robots": "Yes",
            },
        ).json()
        self.assertEqual(res_multi["total"], 1)
        self.assertEqual(res_multi["items"][0]["business_name"], "Military Tactical Gear Hub")

        # Subcategory listing scoped by category
        subs = self.client.get("/api/india/subcategories", params={"category": "Manufacturing"}).json()
        self.assertEqual(subs["total"], 2)

        # Dynamic new category + subcategory insertion immediately visible via API
        r3 = self.repo.save_generated_india_idea(
            data={
                "economic_sector": "Clean Energy & Climate Tech",
                "category": "Hydrogen Mobility",
                "subcategory": "Green Hydrogen Refueling",
                "business_name": "Pune H2 Station",
                "business_description": "Hydrogen refueling micro-station.",
                "scale_of_business": "Medium",
                "investment_required": "4.0 Cr",
                "source_state": "Maharashtra",
                "source_city": "Pune",
                "location": "Pune, Maharashtra",
                "ai_implementation": "Yes",
                "robots_used": "No",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        self.assertTrue(r3["inserted"])
        cats = self.client.get("/api/india/categories").json()["categories"]
        self.assertTrue(any(c["category"] == "Hydrogen Mobility" for c in cats))
        opts = self.client.get("/api/india/filter-options")
        self.assertEqual(opts.status_code, 200)
        self.assertIn("areas", opts.json())

        # International exact subcategory & multi-filter isolation
        intl_a = self.intl_db.save_international_idea(
            data={
                "business_name": "Tokyo Precision Cobot",
                "economic_sector": "Advanced Manufacturing & Robotics",
                "category": "Industrial Manufacturing & Equipment",
                "subcategory": "Collaborative Robotics",
                "business_type": "Small",
                "business_description": "Compact cobot arm for assembly.",
                "source_country": "Japan",
                "source_city": "Tokyo",
                "original_investment": "USD 250000",
                "original_currency": "USD",
                "investment_required_in_india": "₹1.8 Cr",
                "indian_market_potential": "High in Pune auto belt",
                "indian_competitors": "Few domestic OEMs",
                "india_adaptation_possibility": "High",
                "required_changes_for_india": "230V adaptation",
                "suitable_indian_locations": "Pune, Chennai",
                "machinery_and_equipment": "6-axis Cobot, PLC Controller",
                "raw_material": "Servo motors, aluminum alloys",
                "employment": "15 engineers",
                "skills_required": "Robotics integration",
                "ai_implementation": "Yes",
                "robots_used": "Yes",
                "source_url": "https://example.org/cobot",
                "research_date": "2026-12-08",
            },
            verification_status="Verified",
            approval_status="Approved",
            ai_provider="test",
            ai_model="test",
        )
        intl_b = self.intl_db.save_international_idea(
            data={
                "business_name": "Berlin Cobot Software",
                "economic_sector": "Advanced Manufacturing & Robotics",
                "category": "Industrial Manufacturing & Equipment",
                "subcategory": "Collaborative Robotics Fleet SaaS",
                "business_type": "Startup",
                "business_description": "Cloud SaaS for robot fleets.",
                "source_country": "Germany",
                "source_city": "Berlin",
                "original_investment": "EUR 120000",
                "original_currency": "EUR",
                "investment_required_in_india": "₹85 Lakhs",
                "indian_market_potential": "Growing smart factories",
                "indian_competitors": "Low",
                "india_adaptation_possibility": "Medium",
                "required_changes_for_india": "Local cloud hosting",
                "suitable_indian_locations": "Bengaluru",
                "machinery_and_equipment": "Cloud Servers, Edge Gateways",
                "raw_material": "Cloud compute",
                "employment": "8 developers",
                "skills_required": "Cloud & ROS2",
                "ai_implementation": "Yes",
                "robots_used": "No",
                "source_url": "https://example.org/cobot-saas",
                "research_date": "2026-12-08",
            },
            verification_status="Verified",
            approval_status="Approved",
            ai_provider="test",
            ai_model="test",
        )
        self.assertTrue(intl_a["inserted"])
        self.assertTrue(intl_b["inserted"])

        r_intl_exact = self.client.get(
            "/api/international/ideas",
            params={"category": "Industrial Manufacturing & Equipment", "subcategory": "Collaborative Robotics"},
        ).json()
        self.assertEqual(r_intl_exact["total"], 1)
        self.assertEqual(r_intl_exact["items"][0]["business_name"], "Tokyo Precision Cobot")

        r_intl_multi = self.client.get(
            "/api/international/ideas",
            params={"scale": "Startup", "location": "Bengaluru", "technology": "Cloud", "ai": "Yes", "robots": "No"},
        ).json()
        self.assertEqual(r_intl_multi["total"], 1)
        self.assertEqual(r_intl_multi["items"][0]["business_name"], "Berlin Cobot Software")

        r_intl_opts = self.client.get("/api/international/filter-options")
        self.assertEqual(r_intl_opts.status_code, 200)
        self.assertIn("business_types", r_intl_opts.json())

        # Frontend HTML/JS checks for Apply/Clear Filter and Subcategory Explorer
        html = self.client.get("/").text
        self.assertIn("btn-apply-india-filter", html)
        self.assertIn("btn-clear-india-filter", html)
        self.assertIn("btn-apply-out-filter", html)
        self.assertIn("btn-clear-out-filter", html)
        self.assertNotIn("page_india_subcategories", html)
        self.assertNotIn("6. Location & Ops Intel", html)
        self.assertIn("page_out_schemes", html)
        self.assertIn("5. Government Schemes", html)
        self.assertNotIn("page_out_operations", html)
        self.assertNotIn("page_out_subcategories", html)
        r_js = self.client.get("/live_matrix.js").text
        self.assertIn("renderFilterPromptState", r_js)
        self.assertIn("if (!st.hasFilters)", r_js)

    def test_13_investment_range_filtering_and_category_picker_assets(self) -> None:
        # India records across numeric INR investment brackets
        ind_cases = [
            ("Micro Stitch Workshop", "₹25,000 - ₹45,000"),
            ("Neighborhood Cold Press", "₹25,000 - ₹70,000"),
            ("Artisan Spice Packaging", "₹50,000 - ₹1,35,000"),
            ("Solar Cold Room Node", "₹12 Lakhs - ₹20 Lakhs"),
        ]
        for idx, (bname, inv_str) in enumerate(ind_cases):
            res = self.repo.save_generated_india_idea(
                data={
                    "economic_sector": "Retail & Agri",
                    "category": "Agro Processing",
                    "subcategory": f"Inv Bracket Sub {idx}",
                    "business_name": bname,
                    "business_description": f"Unit with investment {inv_str}.",
                    "scale_of_business": "Micro",
                    "investment_required": inv_str,
                    "source_of_finance": "MUDRA Loan",
                    "area": "400 sq. ft.",
                    "source_state": "Maharashtra",
                    "source_city": "Pune",
                    "location": "Pune, Maharashtra",
                    "technology_required": "Basic Automation",
                    "ai_implementation": "No",
                    "robots_used": "No",
                },
                verification_status="Verified",
                approval_status="Approved",
            )
            self.assertTrue(res["inserted"])

        for range_key, expected_names in [
            ("range:0_50000", {"Micro Stitch Workshop"}),
            ("range:51000_100000", {"Micro Stitch Workshop", "Neighborhood Cold Press"}),
            ("range:100001_500000", {"Micro Stitch Workshop", "Neighborhood Cold Press", "Artisan Spice Packaging"}),
            ("range:1000001_2500000", {"Micro Stitch Workshop", "Neighborhood Cold Press", "Artisan Spice Packaging", "Solar Cold Room Node"}),
        ]:
            resp = self.client.get("/api/india/ideas", params={"investment": range_key})
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["total"], len(expected_names), f"India {range_key} returned {body}")
            self.assertEqual({it["business_name"] for it in body["items"]}, expected_names)

        # International records across numeric INR investment brackets
        intl_cases = [
            ("Tokyo Micro Kiosk", "₹40,000", "Japan", "USD 500"),
            ("Bangkok Tea Pod", "₹75,000", "Thailand", "USD 900"),
            ("Seoul CNC Desktop", "₹3.5 Lakhs", "South Korea", "USD 4200"),
            ("Osaka Hydroponic Pod", "₹18 Lakhs", "Japan", "USD 21000"),
        ]
        for idx, (bname, inv_str, country, orig_inv) in enumerate(intl_cases):
            res = self.intl_db.save_international_idea(
                data={
                    "business_name": bname,
                    "economic_sector": "Global Commerce",
                    "category": "Global Retail",
                    "subcategory": f"Intl Inv Bracket {idx}",
                    "business_type": "Micro",
                    "business_description": f"Global idea {bname}.",
                    "source_country": country,
                    "source_city": "Capital",
                    "original_investment": orig_inv,
                    "original_currency": "USD",
                    "investment_required_in_india": inv_str,
                    "indian_market_potential": "High",
                    "indian_competitors": "Low",
                    "india_adaptation_possibility": "High",
                    "required_changes_for_india": "Standardize power",
                    "suitable_indian_locations": "Pune",
                    "machinery_and_equipment": "Compact unit",
                    "raw_material": "Local inputs",
                    "employment": "3 staff",
                    "skills_required": "Operations",
                    "ai_implementation": "No",
                    "robots_used": "No",
                    "source_url": f"https://example.org/inv-{idx}",
                    "research_date": "2026-12-08",
                },
                verification_status="Verified",
                approval_status="Approved",
                ai_provider="test",
                ai_model="test",
            )
            self.assertTrue(res["inserted"])

        for range_key, expected_names in [
            ("range:0_50000", {"Tokyo Micro Kiosk"}),
            ("range:51000_100000", {"Tokyo Micro Kiosk", "Bangkok Tea Pod"}),
            ("range:100001_500000", {"Tokyo Micro Kiosk", "Bangkok Tea Pod", "Seoul CNC Desktop"}),
            ("range:1000001_2500000", {"Tokyo Micro Kiosk", "Bangkok Tea Pod", "Seoul CNC Desktop", "Osaka Hydroponic Pod"}),
        ]:
            resp = self.client.get("/api/international/ideas", params={"investment": range_key})
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["total"], len(expected_names), f"International {range_key} returned {body}")
            self.assertEqual({it["business_name"] for it in body["items"]}, expected_names)

        # Verify served HTML and JS contain searchable Category pickers & Investment range dropdowns
        html = self.client.get("/").text
        for token in [
            "explorer-cat-search",
            "out-explorer-cat-search",
            "out-cat-card-search",
            "range:0_50000",
            "range:51000_100000",
            "range:100001_500000",
            "range:50000001_plus",
            ">50 Thousand<",
            ">1 Lakh<",
            ">5 Lakhs<",
            ">10 Lakhs<",
        ]:
            self.assertIn(token, html)

        js = self.client.get("/live_matrix.js").text
        self.assertIn("createCategoryPicker", js)
        self.assertIn("INVESTMENT_RANGE_LABELS", js)
        self.assertIn("All Categories (All Ideas)", js)

    def test_14_filtered_excel_download_and_sort_dropdown_controls(self) -> None:
        import io
        import openpyxl

        for name, inv in [
            ("Zebra Stitch Unit", "₹20,000 - ₹45,000"),
            ("Alpha Stitch Unit", "₹15,000 - ₹40,000"),
            ("Heavy Foundry Unit", "₹15 Lakhs - ₹25 Lakhs"),
        ]:
            self.repo.save_generated_india_idea(
                data={
                    "economic_sector": "Retail",
                    "category": "Craft Tech",
                    "subcategory": "Craft Sub",
                    "business_name": name,
                    "business_description": "Test export row.",
                    "scale_of_business": "Micro",
                    "investment_required": inv,
                    "source_state": "Maharashtra",
                    "source_city": "Pune",
                    "ai_implementation": "No",
                    "robots_used": "No",
                },
                verification_status="Verified",
                approval_status="Approved",
            )

        r_ind_xlsx = self.client.get(
            "/api/india/export",
            params={"investment": "range:0_50000", "sort_by": "business_name", "sort_dir": "asc"},
        )
        self.assertEqual(r_ind_xlsx.status_code, 200)
        wb_ind = openpyxl.load_workbook(io.BytesIO(r_ind_xlsx.content))
        rows_ind = list(wb_ind.active.iter_rows(values_only=True))
        wb_ind.close()
        self.assertEqual(len(rows_ind), 3)  # header + 2 rows <= 50k
        self.assertEqual([r[1] for r in rows_ind[1:]], ["Alpha Stitch Unit", "Zebra Stitch Unit"])

        for name, inv, country in [
            ("Osaka Micro Craft", "₹40,000", "Japan"),
            ("Tokyo Micro Lab", "₹30,000", "Japan"),
            ("Berlin Factory", "₹90 Lakhs", "Germany"),
        ]:
            self.intl_db.save_international_idea(
                data={
                    "business_name": name,
                    "economic_sector": "Global Trade",
                    "category": "Global Craft",
                    "subcategory": "Micro Craft",
                    "business_type": "Micro",
                    "business_description": "Test intl export row.",
                    "source_country": country,
                    "source_city": "Capital",
                    "original_investment": "USD 500",
                    "original_currency": "USD",
                    "investment_required_in_india": inv,
                    "indian_market_potential": "High",
                    "indian_competitors": "Low",
                    "india_adaptation_possibility": "High",
                    "required_changes_for_india": "Standardize power",
                    "suitable_indian_locations": "Pune",
                    "machinery_and_equipment": "Compact unit",
                    "raw_material": "Local inputs",
                    "employment": "3 staff",
                    "skills_required": "Operations",
                    "ai_implementation": "No",
                    "robots_used": "No",
                    "source_url": f"https://example.org/export-{name.lower().replace(' ', '-')}",
                    "research_date": "2026-12-08",
                },
                verification_status="Verified",
                approval_status="Approved",
                ai_provider="test",
                ai_model="test",
            )

        r_intl_xlsx = self.client.get(
            "/api/international/export",
            params={"investment": "range:0_50000", "sort_by": "business_name", "sort_dir": "desc", "filtered": "1"},
        )
        self.assertEqual(r_intl_xlsx.status_code, 200)
        wb_intl = openpyxl.load_workbook(io.BytesIO(r_intl_xlsx.content))
        rows_intl = list(wb_intl.active.iter_rows(values_only=True))
        wb_intl.close()
        self.assertEqual(len(rows_intl), 3)  # header + 2 rows <= 50k
        self.assertEqual([r[1] for r in rows_intl[1:]], ["Tokyo Micro Lab", "Osaka Micro Craft"])

        html = self.client.get("/").text
        for token in [
            "explorer-sort-by",
            "explorer-sort-dir",
            "out-explorer-sort-by",
            "out-explorer-sort-dir",
            ">Ascending<",
            ">Descending<",
            "btn-download-india-excel",
            "btn-download-out-excel",
        ]:
            self.assertIn(token, html)

        js = self.client.get("/live_matrix.js").text
        self.assertIn("downloadFilteredExcel", js)
        self.assertIn("setDownloadExcelButton", js)
        self.assertIn("${API_BASE}${cfg.endpoint}", js)
        self.assertEqual(html.count('id="link-export-out-top"'), 1)

    def test_15_two_category_and_two_subcategory_comparison_apis(self) -> None:
        self.repo.save_generated_india_idea(
            data={
                "economic_sector": "Agri & Food",
                "category": "Food Processing",
                "subcategory": "Cold Storage Unit",
                "business_name": "Pune Cold Storage",
                "business_description": "Modular cold room.",
                "scale_of_business": "Small",
                "investment_required": "₹25 Lakhs - ₹35 Lakhs",
                "source_state": "Maharashtra",
                "source_city": "Pune",
                "ai_implementation": "Yes",
                "robots_used": "No",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        self.repo.save_generated_india_idea(
            data={
                "economic_sector": "Agri & Food",
                "category": "Food Processing",
                "subcategory": "Cold Storage Unit Pro",
                "business_name": "Nashik Automated Cold Room",
                "business_description": "Robotic cold room.",
                "scale_of_business": "Medium",
                "investment_required": "₹1.2 Crore",
                "source_state": "Maharashtra",
                "source_city": "Nashik",
                "ai_implementation": "Yes",
                "robots_used": "Yes",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        self.repo.save_generated_india_idea(
            data={
                "economic_sector": "Clean Energy",
                "category": "Solar Tech",
                "subcategory": "Solar Dryer",
                "business_name": "Satara Solar Dryer",
                "business_description": "Solar dehydration system.",
                "scale_of_business": "Micro",
                "investment_required": "₹4 Lakhs",
                "source_state": "Maharashtra",
                "source_city": "Satara",
                "ai_implementation": "No",
                "robots_used": "No",
            },
            verification_status="Verified",
            approval_status="Approved",
        )
        self.intl_db.save_international_idea(
            data={
                "business_name": "Tokyo Robotic Packaging Cell",
                "economic_sector": "Advanced Manufacturing",
                "category": "Robotics Packaging",
                "subcategory": "Palletizing Cobot",
                "business_type": "Small",
                "business_description": "Vision-guided palletizing cell.",
                "source_country": "Japan",
                "source_city": "Tokyo",
                "original_investment": "USD 150000",
                "original_currency": "USD",
                "investment_required_in_india": "₹1.1 Crore",
                "indian_market_potential": "High in FMCG hubs",
                "indian_competitors": "Low",
                "india_adaptation_possibility": "High",
                "required_changes_for_india": "230V adapter",
                "suitable_indian_locations": "Pune, Chennai",
                "machinery_and_equipment": "6-axis Cobot",
                "raw_material": "Aluminum framing",
                "employment": "10 engineers",
                "skills_required": "PLC & ROS",
                "ai_implementation": "Yes",
                "robots_used": "Yes",
                "source_url": "https://example.org/pallet-cobot",
                "research_date": "2026-12-09",
            },
            verification_status="Verified",
            approval_status="Approved",
            ai_provider="test",
            ai_model="test",
        )

        # Compare two India categories
        r_cat = self.client.get(
            "/api/compare/categories",
            params={
                "source_a": "india",
                "category_a": "Food Processing",
                "source_b": "india",
                "category_b": "Solar Tech",
            },
        )
        self.assertEqual(r_cat.status_code, 200)
        cat_data = r_cat.json()
        self.assertTrue(cat_data["side_a"]["found"])
        self.assertEqual(cat_data["side_a"]["total_ideas"], 2)
        self.assertEqual(cat_data["side_a"]["subcategories_count"], 2)
        self.assertEqual(cat_data["side_a"]["ai_pct"], 100.0)
        self.assertEqual(cat_data["side_a"]["robot_pct"], 50.0)
        self.assertTrue(cat_data["side_b"]["found"])
        self.assertEqual(cat_data["side_b"]["total_ideas"], 1)
        self.assertEqual(cat_data["side_b"]["ai_pct"], 0.0)

        # Cross-dataset category compare (India vs International)
        r_cat_cross = self.client.get(
            "/api/compare/categories",
            params={
                "source_a": "india",
                "category_a": "Food Processing",
                "source_b": "international",
                "category_b": "Robotics Packaging",
            },
        )
        self.assertEqual(r_cat_cross.status_code, 200)
        cross_data = r_cat_cross.json()
        self.assertEqual(cross_data["side_a"]["source"], "india")
        self.assertEqual(cross_data["side_b"]["source"], "international")
        self.assertEqual(cross_data["side_b"]["total_ideas"], 1)
        self.assertEqual(cross_data["side_b"]["robot_pct"], 100.0)

        # Compare two subcategories (exact subcategory match without substring bleed)
        r_sub = self.client.get(
            "/api/compare/subcategories",
            params={
                "source_a": "india",
                "category_a": "Food Processing",
                "subcategory_a": "Cold Storage Unit",
                "source_b": "international",
                "category_b": "Robotics Packaging",
                "subcategory_b": "Palletizing Cobot",
            },
        )
        self.assertEqual(r_sub.status_code, 200)
        sub_data = r_sub.json()
        self.assertTrue(sub_data["side_a"]["found"])
        self.assertEqual(sub_data["side_a"]["total_ideas"], 1)
        self.assertEqual(sub_data["side_a"]["primary_idea"]["business_name"], "Pune Cold Storage")
        self.assertTrue(sub_data["side_b"]["found"])
        self.assertEqual(sub_data["side_b"]["total_ideas"], 1)
        self.assertEqual(sub_data["side_b"]["primary_idea"]["business_name"], "Tokyo Robotic Packaging Cell")

        # Non-existent category / subcategory degrades cleanly
        r_missing = self.client.get(
            "/api/compare/subcategories",
            params={"source_a": "india", "subcategory_a": "Does Not Exist", "source_b": "india", "subcategory_b": "Solar Dryer"},
        )
        self.assertEqual(r_missing.status_code, 200)
        self.assertFalse(r_missing.json()["side_a"]["found"])
        self.assertTrue(r_missing.json()["side_b"]["found"])


if __name__ == "__main__":
    unittest.main()
