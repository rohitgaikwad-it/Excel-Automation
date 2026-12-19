"""Tests for Excel reading, pending-row detection, safe backups, and in-place updating."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from config.settings import BASE_DIR, EXCEL_COLUMNS, RESEARCH_SOURCES_COLUMNS
from excel.excel_monitor import ExcelMonitor
from excel.excel_reader import ExcelReader
from excel.excel_updater import ExcelUpdater


def _build_fixture_workbook(target_path: Path) -> Path:
    """Create a deterministic 3-row fixture workbook (2 completed + 1 pending) matching EXCEL_COLUMNS."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Business Ideas"
    ws.append(list(EXCEL_COLUMNS))

    # Row 2 & 3: completed rows
    for sr_no, subcat in (
        ("1", "Defence Manufacturing & Military Supplies Components"),
        ("2", "Military Armoured Vehicles 100"),
    ):
        row = [sr_no, "Defence Manufacturing & Military Supplies", subcat] + [
            f"Existing {col}" if col not in {"AI implementation", "Robots used"} else "No"
            for col in EXCEL_COLUMNS[3:]
        ]
        ws.append(row)

    # Row 4: pending row (20 empty research columns)
    ws.append(
        [
            "3",
            "Defence Manufacturing & Military Supplies",
            "Military Armoured Vehicles Rural & Frugal Solutions",
        ]
        + [None] * 20
    )
    wb.save(target_path)
    return target_path


class TestExcelPipeline(unittest.TestCase):
    def test_sample_workbook_structure_and_pending_detection(self) -> None:
        sample_xlsx = BASE_DIR / "input" / "business_ideas.xlsx"
        self.assertTrue(sample_xlsx.exists(), "Sample workbook input/business_ideas.xlsx must exist")

        reader = ExcelReader(sample_xlsx)
        is_valid, raw_headers, _norm_map, missing = reader.inspect_headers()
        self.assertTrue(is_valid, f"Missing columns: {missing}")
        self.assertEqual(tuple(raw_headers[:23]), EXCEL_COLUMNS)

        completed = reader.get_completed_rows()
        pending = reader.get_pending_rows()

        self.assertGreaterEqual(len(completed), 2)
        self.assertGreaterEqual(len(pending), 1)
        self.assertEqual(pending[0].sr_no, "3")
        self.assertEqual(pending[0].category, "Defence Manufacturing & Military Supplies")
        self.assertEqual(pending[0].subcategory, "Military Armoured Vehicles Rural & Frugal Solutions")
        self.assertEqual(len(pending[0].empty_json_keys), 20)

    def test_excel_updater_preserves_verified_cells_and_creates_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            work_xlsx = _build_fixture_workbook(tmp_path / "test_business.xlsx")
            backup_dir = tmp_path / "backup"

            reader = ExcelReader(work_xlsx)
            before_row2 = reader.get_completed_rows()[0].existing_values["scale_of_business"]
            pending = reader.get_pending_rows()
            self.assertEqual(len(pending), 1)
            target = pending[0]

            payload = {k: f"Verified Value for {k}" for k in target.empty_json_keys}
            payload["ai_implementation"] = "yes"
            payload["robots_used"] = "no"

            updater = ExcelUpdater(work_xlsx, backup_dir=backup_dir)
            result = updater.update_rows(
                row_updates=[
                    {
                        "row_number": target.row_number,
                        "sr_no": target.sr_no,
                        "category": target.category,
                        "subcategory": target.subcategory,
                        "data": payload,
                    }
                ],
                source_records=[
                    {
                        "sr_no": target.sr_no,
                        "category": target.category,
                        "subcategory": target.subcategory,
                        "information_field": "Government policies",
                        "source_name": "Ministry of Defence",
                        "source_url": "https://ddpmod.gov.in/",
                        "verification_status": "Verified",
                        "research_date": "2026-12-03",
                    }
                ],
                overwrite_existing=False,
                create_backup=True,
            )

            self.assertEqual(result["updated_rows"], 1)
            self.assertEqual(result["updated_cells"], 20)
            self.assertEqual(result["sources_added"], 1)
            self.assertIsNotNone(result["backup_path"])
            self.assertTrue(Path(result["backup_path"]).exists())

            reader_after = ExcelReader(work_xlsx)
            self.assertEqual(len(reader_after.get_pending_rows()), 0)
            completed_after = reader_after.get_completed_rows()
            self.assertEqual(len(completed_after), 3)
            self.assertEqual(completed_after[0].existing_values["scale_of_business"], before_row2)
            self.assertEqual(completed_after[2].existing_values["ai_implementation"], "Yes")
            self.assertEqual(completed_after[2].existing_values["robots_used"], "No")

            # Verify overwrite_existing=False never overwrites populated cells
            second_attempt = updater.update_rows(
                row_updates=[
                    {
                        "row_number": target.row_number,
                        "sr_no": target.sr_no,
                        "category": target.category,
                        "subcategory": target.subcategory,
                        "data": {"scale_of_business": "SHOULD NOT OVERWRITE"},
                    }
                ],
                overwrite_existing=False,
                create_backup=False,
            )
            self.assertEqual(second_attempt["updated_cells"], 0)

            sources_df = reader_after.read_research_sources_dataframe()
            self.assertEqual(list(sources_df.columns), list(RESEARCH_SOURCES_COLUMNS))
            self.assertEqual(len(sources_df), 1)
            self.assertEqual(sources_df.iloc[0]["Verification Status"], "Verified")

    def test_monitor_scan_once_deduplicates_seen_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            work_xlsx = _build_fixture_workbook(tmp_path / "monitor_test.xlsx")

            monitor = ExcelMonitor(work_xlsx)
            first_scan = monitor.scan_once()
            self.assertEqual(len(first_scan), 1)

            monitor.mark_processed(first_scan[0].fingerprint)
            second_scan = monitor.scan_once()
            self.assertEqual(len(second_scan), 0)


if __name__ == "__main__":
    unittest.main()
