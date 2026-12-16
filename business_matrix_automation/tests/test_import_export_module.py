"""Tests for the Import & Export (EIDB, FTSPCC, FTPA) database & REST API module."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

import openpyxl
from starlette.testclient import TestClient

from api.international_api import create_international_api_app
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager


class TestImportExportModule(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.db_path = self.tmp_path / "ie_test.db"
        self.db_uri = f"sqlite:///{self.db_path}"
        self.repo = IntegratedMatrixRepository(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.repo.init_integrated_schema(backfill_existing=False)
        self.intl_db = InternationalDatabaseManager(database_uri=self.db_uri, auto_create_mysql_db=False)
        self.app = create_international_api_app(
            db_manager=self.intl_db,
            integrated_repo=self.repo,
            auth_token="ie-test-token",
        )
        self.client = TestClient(self.app)
        self.headers = {"X-API-Key": "ie-test-token"}

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_seeded_departments_and_crud_flow(self) -> None:
        r = self.client.get("/api/import-export", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertGreaterEqual(data["total"], 22)
        for dept in ("EIDB", "FTSPCC", "FTPA"):
            self.assertGreater(data["departments"][dept]["import_count"], 0)
            self.assertGreater(data["departments"][dept]["export_count"], 0)

        # Create Import record under FTSPCC
        r_imp = self.client.post(
            "/api/import-export",
            headers=self.headers,
            json={
                "department": "FTSPCC",
                "trade_type": "Import",
                "hs_code": "8541",
                "commodity": "Solar PV Wafers",
                "partner_country": "Vietnam",
                "region": "ASEAN",
                "period": "Dec 2025",
                "value_usd_mn": 450.0,
                "quantity": "10M Units",
                "yoy_growth_pct": 19.2,
                "dept_dimension": "Monthly Commodity x Country",
            },
        )
        self.assertEqual(r_imp.status_code, 201)
        created = r_imp.json()["item"]
        self.assertEqual(created["department"], "FTSPCC")
        self.assertEqual(created["trade_type"], "Import")
        self.assertAlmostEqual(created["value_inr_cr"], 3802.5, places=1)

        # Create Export record under FTPA
        r_exp = self.client.post(
            "/api/import-export",
            headers=self.headers,
            json={
                "department": "FTPA",
                "trade_type": "Export",
                "hs_code": "3004",
                "commodity": "Biologics & Vaccines",
                "partner_country": "Kenya",
                "region": "Africa",
                "period": "FY 2025-26",
                "value_usd_mn": 610.0,
                "dept_dimension": "Top-10 Pharma Group",
            },
        )
        self.assertEqual(r_exp.status_code, 201)

        # Filter by department=FTPA & trade_type=Export
        r_filt = self.client.get("/api/import-export?department=FTPA&trade_type=Export&search=Biologics", headers=self.headers)
        self.assertEqual(r_filt.status_code, 200)
        self.assertEqual(r_filt.json()["total"], 1)

        # Update & Delete
        rec_id = created["id"]
        r_upd = self.client.put(
            f"/api/import-export/{rec_id}",
            headers=self.headers,
            json={
                "department": "EIDB",
                "trade_type": "Export",
                "commodity": "Solar PV Wafers Updated",
                "partner_country": "Vietnam",
                "value_usd_mn": 500.0,
            },
        )
        self.assertEqual(r_upd.status_code, 200)
        self.assertEqual(r_upd.json()["item"]["department"], "EIDB")
        self.assertEqual(r_upd.json()["item"]["trade_type"], "Export")

        r_del = self.client.delete(f"/api/import-export/{rec_id}", headers=self.headers)
        self.assertEqual(r_del.status_code, 200)

    def test_xlsx_upload_and_csv_export(self) -> None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["hs_code", "commodity", "partner_country", "region", "period", "value_usd_mn", "yoy_growth_pct"])
        ws.append(["8471", "AI Edge Servers", "Taiwan", "East Asia", "FY 2025-26", 920.5, 25.4])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        r_up = self.client.post(
            "/api/import-export/upload",
            headers=self.headers,
            data={"department": "EIDB", "trade_type": "Import"},
            files={"file": ("eidb_imports.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(r_up.status_code, 201)
        self.assertEqual(r_up.json()["inserted"], 1)

        r_csv = self.client.get("/api/import-export/export?department=EIDB&trade_type=Import", headers=self.headers)
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("AI Edge Servers", r_csv.text)

    def test_trade_portal_records_from_tradestat_tables(self) -> None:
        with self.repo._tx() as (conn, _):
            for tbl in ("import_data", "export_data"):
                conn.execute(
                    f"""
                    CREATE TABLE {tbl} (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        department TEXT,
                        record_type TEXT,
                        report_category TEXT,
                        trade_type TEXT,
                        financial_year TEXT,
                        fiscal_year TEXT,
                        period TEXT,
                        month_label TEXT,
                        hs_code_2 TEXT,
                        chapter_name TEXT,
                        heading_name TEXT,
                        international_subheading TEXT,
                        classification_name TEXT,
                        commodity_group_code TEXT,
                        commodity_group_name TEXT,
                        sub_group_code TEXT,
                        principal_commodity_code TEXT,
                        commodity_code TEXT,
                        commodity_name TEXT,
                        country_name TEXT,
                        country_code TEXT,
                        region TEXT,
                        sub_region TEXT,
                        import_value_usd_m REAL,
                        export_value_usd_m REAL,
                        annual_import_value_usd_m REAL,
                        annual_export_value_usd_m REAL,
                        monthly_import_value_usd_m REAL,
                        monthly_export_value_usd_m REAL,
                        trade_quantity REAL,
                        annual_quantity REAL,
                        monthly_quantity REAL,
                        quantity_unit TEXT,
                        share_pct REAL,
                        yoy_growth_pct REAL,
                        currency TEXT,
                        data_source TEXT
                    )
                    """
                )
            conn.execute(
                """
                INSERT INTO import_data (
                    department, record_type, financial_year, hs_code_2, commodity_code,
                    chapter_name, heading_name, international_subheading, classification_name,
                    import_value_usd_m, share_pct, yoy_growth_pct, trade_quantity, quantity_unit, currency
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "EIDB",
                    "commodity_hs8",
                    "2025-26",
                    "01",
                    "01012100",
                    "LIVE ANIMALS.",
                    "LIVE HORSES, ASSES, MULES AND HINNIES.",
                    "PURE-BRED BREEDING HORSES",
                    "PURE-BRED BREEDING HORSES",
                    0.01,
                    0.0,
                    -32.12,
                    2.0,
                    "NOS",
                    "US $ Million",
                ),
            )
            conn.execute(
                """
                INSERT INTO import_data (
                    department, record_type, financial_year, month_label,
                    principal_commodity_code, commodity_code, commodity_name,
                    import_value_usd_m, share_pct, yoy_growth_pct, trade_quantity, quantity_unit, currency
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "FTSPCC",
                    "commodity_ftspcc",
                    "2025-26",
                    "Jan 2026",
                    "A1",
                    "A1",
                    "TEA",
                    12.5,
                    0.15,
                    4.2,
                    1200.0,
                    "KGS",
                    "US $ Million",
                ),
            )
            conn.execute(
                """
                INSERT INTO export_data (
                    department, record_type, financial_year,
                    commodity_group_code, commodity_group_name, sub_group_code, commodity_code, commodity_name,
                    export_value_usd_m, share_pct, yoy_growth_pct, trade_quantity, quantity_unit, currency
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "FTPA",
                    "commodity_ftpa",
                    "2024-25",
                    "01",
                    "LIVE ANIMALS",
                    "0101",
                    "01012990",
                    "OTHER LIVE HORSES",
                    3.45,
                    0.02,
                    11.8,
                    45.0,
                    "NOS",
                    "US $ Million",
                ),
            )

        r_eidb = self.client.get("/api/trade/records?flow=Import&department=EIDB&hs_code=01&year=2025-26", headers=self.headers)
        self.assertEqual(r_eidb.status_code, 200)
        d_eidb = r_eidb.json()
        self.assertTrue(d_eidb["ok"])
        self.assertEqual(d_eidb["total"], 1)
        item = d_eidb["items"][0]
        self.assertEqual(item["chapter_name"], "LIVE ANIMALS.")
        self.assertEqual(item["heading_name"], "LIVE HORSES, ASSES, MULES AND HINNIES.")
        self.assertEqual(item["international_subheading"], "PURE-BRED BREEDING HORSES")
        self.assertEqual(item["classification_name"], "PURE-BRED BREEDING HORSES")
        self.assertAlmostEqual(item["value_usd_m"], 0.01, places=2)
        self.assertEqual(item["quantity_unit"], "NOS")
        self.assertEqual(item["currency"], "US $ Million")

        r_ftspcc = self.client.get("/api/trade/records?flow=Import&department=FTSPCC&hs_code=A1", headers=self.headers)
        self.assertEqual(r_ftspcc.status_code, 200)
        self.assertEqual(r_ftspcc.json()["total"], 1)

        r_ftpa = self.client.get("/api/trade/records?flow=Export&department=FTPA&hs_code=01&year=2024-25", headers=self.headers)
        self.assertEqual(r_ftpa.status_code, 200)
        self.assertEqual(r_ftpa.json()["total"], 1)

        r_csv = self.client.get("/api/trade/export?flow=Import&department=EIDB&hs_code=01", headers=self.headers)
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("PURE-BRED BREEDING HORSES", r_csv.text)
        self.assertIn("Import Value (US $M)", r_csv.text)


if __name__ == "__main__":
    unittest.main()
