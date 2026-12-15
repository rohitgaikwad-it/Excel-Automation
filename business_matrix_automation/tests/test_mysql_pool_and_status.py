"""Tests for MySQL connection pooling, timeout/error handling, and dashboard status endpoints."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from starlette.testclient import TestClient

from api.international_api import create_international_api_app
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager
from database.mysql_pool import MySQLConnectionConfig, MySQLConnectionPool


class TestMySQLPoolAndStatus(unittest.TestCase):
    def test_01_pool_reuses_connections_and_handles_reconnect(self) -> None:
        cfg = MySQLConnectionConfig(
            host="127.0.0.1",
            port=3306,
            user="root",
            password="pw",
            database="business_matrix",
            pool_size=2,
            max_overflow=1,
        )
        pool = MySQLConnectionPool(cfg)

        mock_conn = MagicMock()
        mock_conn.open = True
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cursor)
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

        with patch("database.mysql_pool.pymysql.connect", return_value=mock_conn) as mock_connect:
            with pool.transaction() as (cur, ph):
                self.assertEqual(ph, "%s")
                cur.execute("SELECT 1")
            with pool.transaction() as (cur, _ph):
                cur.execute("SELECT 1")

            self.assertEqual(mock_connect.call_count, 1)
            stats = pool.stats()
            self.assertEqual(stats["idle"], 1)
            self.assertEqual(stats["active"], 0)
            self.assertEqual(stats["total_created"], 1)
            self.assertEqual(stats["database"], "business_matrix")

    def test_02_database_status_and_health_fields_and_error_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_uri = f"sqlite:///{Path(tmp_dir) / 'status_test.db'}"
            intl_db = InternationalDatabaseManager(database_uri=db_uri, auto_create_mysql_db=False)
            repo = IntegratedMatrixRepository(database_uri=db_uri, auto_create_mysql_db=False)
            app = create_international_api_app(db_manager=intl_db, integrated_repo=repo, require_auth=False)
            client = TestClient(app)

            r_health = client.get("/api/health")
            self.assertEqual(r_health.status_code, 200)
            h = r_health.json()
            self.assertTrue(h["connected"])
            self.assertIn("response_time_ms", h)
            self.assertIn("database_name", h)

            r_connect = client.post("/api/database/connect")
            self.assertEqual(r_connect.status_code, 200)
            self.assertTrue(r_connect.json()["connected"])
            self.assertTrue(r_connect.json()["initialized"])

            r_status = client.get("/api/database/status")
            self.assertEqual(r_status.status_code, 200)
            st = r_status.json()
            self.assertTrue(st["connected"])
            self.assertEqual(st["status"], "Connected")
            self.assertEqual(st["indian_table"], "business_ideas")
            self.assertEqual(st["international_table"], "international_business_ideas")
            self.assertEqual(st["database_sync_status"], "Synchronized")
            self.assertIn("response_time_ms", st)
            self.assertIn("excel_upload_status", st)
            self.assertIn("last_successful_sync", st)

            # Verify disconnected state produces meaningful error instead of crashing
            with patch.object(repo, "_tx", side_effect=RuntimeError("Simulated MySQL timeout")):
                r_err = client.get("/api/database/status")
                self.assertEqual(r_err.status_code, 200)
                err_json = r_err.json()
                self.assertFalse(err_json["connected"])
                self.assertEqual(err_json["status"], "Disconnected")
                self.assertIn("Simulated MySQL timeout", err_json["message"])

    def test_03_frontend_status_cards_and_table_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_uri = f"sqlite:///{Path(tmp_dir) / 'ui_test.db'}"
            intl_db = InternationalDatabaseManager(database_uri=db_uri, auto_create_mysql_db=False)
            repo = IntegratedMatrixRepository(database_uri=db_uri, auto_create_mysql_db=False)
            app = create_international_api_app(db_manager=intl_db, integrated_repo=repo, require_auth=False)
            client = TestClient(app)

            html = client.get("/").text
            self.assertNotIn("Indian Table (indian_business_ideas)", html)
            self.assertIn("Indian Table (business_ideas)", html)
            self.assertIn("International Table (international_business_ideas)", html)
            self.assertIn("ctrl-db-conn", html)
            self.assertIn("ctrl-db-name", html)
            self.assertIn("ctrl-db-latency", html)
            self.assertIn("ctrl-excel-status", html)
            self.assertIn("ctrl-sync-status", html)
            self.assertIn("ctrl-last-sync", html)

            js = client.get("/live_matrix.js").text
            self.assertNotIn("intl_ideas:", js)
            self.assertIn("international_business_ideas:", js)
            self.assertIn("45000", js)
            self.assertIn("Connecting...", js)
            self.assertIn("Disconnected", js)
            self.assertIn("reloadAllDataAfterReconnect", js)
            self.assertIn("/api/database/connect", js)
            self.assertIn("refreshIndiaExplorer(1)", js)
            self.assertIn("refreshOutExplorer(1)", js)
            self.assertIn("state.automationPromise", js)
            self.assertNotIn("MYSQL_PASSWORD", js)
            self.assertNotIn("MYSQL_PASSWORD", html)


if __name__ == "__main__":
    unittest.main()
