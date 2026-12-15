"""Integration tests for DatabaseManager and BatchProcessor workflow."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from automation.batch_processor import BatchProcessor, CheckpointStore
from config.settings import BASE_DIR
from database.connection import DatabaseManager
from excel.excel_reader import ExcelReader
from research.ai_research import ResearchOutcome


def _fake_outcome(sr_no: str, category: str, subcategory: str) -> ResearchOutcome:
    data = {
        "scale_of_business": "Small / Medium (MSME)",
        "requirement_of_business": "15,000 sq. ft. shed, DPIIT license, MPCB CTO",
        "investment_required": "Estimated (Research-Based): ₹4.50 Cr - ₹6.00 Cr",
        "capital_investment": "Estimated (Research-Based): Fixed ₹3.20 Cr, Working ₹1.80 Cr",
        "source_of_finance": "Promoter Equity (30%), Term Loan (70%)",
        "bank_loan_facilities": "SIDBI SMILE, CGTMSE",
        "government_policies": "DAP 2020, Maharashtra Defence & Aerospace Policy",
        "government_funds": "iDEX DIF, DRDO TDF",
        "financial_assistance": "Maharashtra PSI interest subvention",
        "government_subsidies": "Maharashtra PSI SGST Refund",
        "documents_required": "DPIIT Industrial License, MHA Security Clearance, Udyam, GST",
        "area": "15,000 sq. ft.",
        "location": "Pune (Chakan MIDC), Nashik, Mumbai, India",
        "machinery_and_equipment": "CNC Laser, Press Brake, Welding Cells",
        "raw_material_requirement": "High-strength structural & armor steel",
        "employment": "32 personnel",
        "skills_required": "Welding AWS D1.1, CAD/CAM",
        "technology_required": "SolidWorks, ERP",
        "ai_implementation": "No",
        "robots_used": "Yes",
    }
    sources = [
        {
            "sr_no": sr_no,
            "category": category,
            "subcategory": subcategory,
            "information_field": "Government policies",
            "source_name": "Department of Defence Production",
            "source_url": "https://ddpmod.gov.in/",
            "verification_status": "Verified",
            "research_date": "2026-12-03",
        },
        {
            "sr_no": sr_no,
            "category": category,
            "subcategory": subcategory,
            "information_field": "Investment required",
            "source_name": "AI Research Estimate (INR)",
            "source_url": "N/A - Research Estimate",
            "verification_status": "Pending Verification",
            "research_date": "2026-12-03",
        },
    ]
    return ResearchOutcome(
        sr_no=sr_no,
        category=category,
        subcategory=subcategory,
        provider="gemini",
        model="gemini-2.5-flash",
        data=data,
        source_records=sources,
        verification_status="Partially Verified",
        validation_warnings=[],
    )


class TestBatchAndDatabase(unittest.TestCase):
    def test_end_to_end_batch_processor_with_db_and_excel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            sample_xlsx = BASE_DIR / "input" / "business_ideas.xlsx"
            work_xlsx = tmp_path / "batch_test.xlsx"
            shutil.copy2(sample_xlsx, work_xlsx)

            db_path = tmp_path / "test_business_matrix.db"
            db = DatabaseManager(database_uri=f"sqlite:///{db_path}", auto_create_mysql_db=False)
            db.init_database()

            completed_pre = ExcelReader(work_xlsx).get_completed_rows()
            imported = db.sync_existing_excel_completed_rows(str(work_xlsx), completed_pre)
            self.assertEqual(imported, 2)

            checkpoint_file = tmp_path / "checkpoint.json"
            with patch("research.ai_research.AIBusinessResearcher.research_business") as mock_research:
                mock_research.side_effect = lambda sr, cat, sub: _fake_outcome(sr, cat, sub)

                processor = BatchProcessor(
                    workbook_path=work_xlsx,
                    db_manager=db,
                    provider="gemini",
                    batch_size=25,
                    enable_web_search=False,
                    backup_dir=tmp_path / "backup",
                )
                processor.checkpoint_store = CheckpointStore(path=checkpoint_file)
                progress = processor.process_tasks()

                self.assertEqual(progress.state, "COMPLETED")
                self.assertEqual(progress.succeeded_count, 1)
                self.assertEqual(progress.failed_count, 0)
                self.assertEqual(mock_research.call_count, 1)

            self.assertEqual(len(ExcelReader(work_xlsx).get_pending_rows()), 0)
            kpis = db.get_kpis()
            self.assertEqual(kpis["total_ideas"], 3)
            self.assertEqual(kpis["completed_research"], 3)
            self.assertEqual(kpis["failed_research"], 0)

            # Re-running batch processor must NOT re-process the same row
            with patch("research.ai_research.AIBusinessResearcher.research_business") as mock_research_again:
                processor2 = BatchProcessor(
                    workbook_path=work_xlsx,
                    db_manager=db,
                    provider="gemini",
                    batch_size=25,
                    enable_web_search=False,
                )
                processor2.checkpoint_store = CheckpointStore(path=checkpoint_file)
                progress2 = processor2.process_tasks()
                self.assertEqual(progress2.total_queued, 0)
                self.assertEqual(mock_research_again.call_count, 0)

            db.engine.dispose()


if __name__ == "__main__":
    unittest.main()
