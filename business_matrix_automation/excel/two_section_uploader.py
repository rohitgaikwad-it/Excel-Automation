"""Independent Excel/CSV Upload, Validation, Cleaning, and Export Services
for Section 1 (Indian Business Ideas) and Section 2 (Outside India Business Ideas).
"""

from __future__ import annotations

import io
import logging
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
import pandas as pd

from config.international_settings import COUNTRY_CURRENCIES, INTERNATIONAL_EXCEL_COLUMNS
from config.settings import UNVERIFIED_MARKER, normalize_header
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager, infer_economic_sector

logger = logging.getLogger("business_matrix.two_section_uploader")


INDIAN_EXPORT_COLUMNS: Tuple[str, ...] = (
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
    "Source URL",
    "Research Date",
)


def _read_tabular_bytes(file_bytes: bytes, filename: str) -> Tuple[List[str], List[Dict[str, str]], str]:
    """Read an uploaded .xlsx or .csv file into normalized column headers + row dicts."""
    if not file_bytes:
        raise ValueError("Uploaded file is empty.")
    ext = Path(filename).suffix.lower()
    if ext == ".csv":
        try:
            df = pd.read_csv(io.BytesIO(file_bytes), dtype=str, encoding="utf-8-sig").fillna("")
        except UnicodeDecodeError:
            df = pd.read_csv(io.BytesIO(file_bytes), dtype=str, encoding="latin-1").fillna("")
        headers = [str(c) for c in df.columns]
        rows = [{str(k): str(v).strip() for k, v in rec.items()} for rec in df.to_dict(orient="records")]
        return headers, rows, "csv"

    if ext in {".xlsx", ".xlsm"}:
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
        try:
            sheet_name = wb.sheetnames[0]
            for s in wb.sheetnames:
                if normalize_header(s) not in {"research sources", "country & sector summary"}:
                    sheet_name = s
                    break
            ws = wb[sheet_name]
            rows_iter = ws.iter_rows(values_only=True)
            header_row = next(rows_iter, None)
            if not header_row:
                raise ValueError("Uploaded Excel sheet is empty (missing header row).")
            headers = [str(h) if h is not None else "" for h in header_row]
            rows: List[Dict[str, str]] = []
            for raw_row in rows_iter:
                if raw_row is None or all(v is None or str(v).strip() == "" for v in raw_row):
                    continue
                rec = {
                    headers[idx]: ("" if idx >= len(raw_row) or raw_row[idx] is None else str(raw_row[idx]).strip())
                    for idx in range(len(headers))
                    if headers[idx]
                }
                rows.append(rec)
            return headers, rows, "xlsx"
        finally:
            wb.close()

    raise ValueError(f"Unsupported file format '{ext}'. Please upload an .xlsx or .csv file.")


def _normalize_row_keys(raw: Dict[str, str]) -> Dict[str, str]:
    """Normalize arbitrary Excel/CSV column headers to snake_case."""
    return {
        normalize_header(k).replace(" ", "_").replace("-", "_").replace(".", "_"): v
        for k, v in raw.items()
    }


class IndianExcelUploadService:
    """Section 1 Excel/CSV processor: validates, cleans, deduplicates & inserts ONLY into Indian table."""

    REQUIRED_CORE_HEADERS = {"category"}

    def __init__(self, repo: IntegratedMatrixRepository) -> None:
        self.repo = repo

    @staticmethod
    def _map_row(norm_row: Dict[str, str]) -> Dict[str, str]:
        return {
            "sr_no": norm_row.get("sr_no") or norm_row.get("srno") or norm_row.get("excel_sr_no") or "",
            "business_name": norm_row.get("business_name") or norm_row.get("subcategory") or "",
            "economic_sector": norm_row.get("economic_sector") or "",
            "category": norm_row.get("category") or "",
            "subcategory": norm_row.get("subcategory") or norm_row.get("business_name") or "",
            "business_type": norm_row.get("business_type") or "",
            "business_description": norm_row.get("business_description") or "",
            "scale_of_business": norm_row.get("scale_of_business") or "",
            "requirement_of_business": norm_row.get("requirement_of_business") or norm_row.get("business_requirements") or "",
            "investment_required": norm_row.get("investment_required") or "",
            "capital_investment": norm_row.get("capital_investment") or "",
            "source_of_finance": norm_row.get("source_of_finance") or "",
            "bank_loan_facilities": norm_row.get("bank_loan_facilities") or "",
            "government_policies": norm_row.get("government_policies") or "",
            "government_funds": norm_row.get("government_funds") or "",
            "financial_assistance": norm_row.get("financial_assistance") or "",
            "government_subsidies": norm_row.get("government_subsidies") or "",
            "government_schemes": norm_row.get("government_schemes") or "",
            "documents_required": norm_row.get("documents_required") or "",
            "area": norm_row.get("area") or "",
            "location": norm_row.get("location") or "",
            "source_state": norm_row.get("source_state") or norm_row.get("state") or "",
            "source_city": norm_row.get("source_city") or norm_row.get("city") or "",
            "machinery_and_equipment": norm_row.get("machinery_and_equipment") or norm_row.get("machinery_equipment") or "",
            "raw_material_requirement": norm_row.get("raw_material_requirement") or norm_row.get("raw_material") or "",
            "employment": norm_row.get("employment") or "",
            "skills_required": norm_row.get("skills_required") or "",
            "technology_required": norm_row.get("technology_required") or "",
            "ai_implementation": norm_row.get("ai_implementation") or norm_row.get("ai_implementation_(yes/no)") or "No",
            "robots_used": norm_row.get("robots_used") or norm_row.get("robots_used_(yes/no)") or "No",
            "source_url": norm_row.get("source_url") or "",
            "research_date": norm_row.get("research_date") or "",
        }

    def _prepare_rows(self, file_bytes: bytes, filename: str) -> Tuple[List[str], List[Dict[str, str]], str]:
        headers, raw_rows, file_type = _read_tabular_bytes(file_bytes, filename)
        norm_headers = {normalize_header(h).replace(" ", "_").replace("-", "_") for h in headers if h}

        if "category" not in norm_headers or not ({"subcategory", "business_name"} & norm_headers):
            raise ValueError(
                "Invalid Indian Excel/CSV headers. Required columns: 'Category' and 'Subcategory' (or 'Business Name')."
            )
        if "source_country" in norm_headers:
            raise ValueError(
                "Uploaded file contains 'Source Country' (International dataset). Please upload it in Section 2: Outside India Business Ideas."
            )

        mapped_rows = [self._map_row(_normalize_row_keys(r)) for r in raw_rows]
        return headers, mapped_rows, file_type

    def validate_upload(self, file_bytes: bytes, filename: str) -> Dict[str, Any]:
        headers, mapped_rows, file_type = self._prepare_rows(file_bytes, filename)
        val_res = self.repo.validate_indian_excel_rows(mapped_rows)
        return {
            "ok": True,
            "section": "indian",
            "filename": filename,
            "file_type": file_type,
            "detected_columns": [h for h in headers if h],
            **val_res,
        }

    def process_upload(self, file_bytes: bytes, filename: str) -> Dict[str, Any]:
        headers, mapped_rows, file_type = self._prepare_rows(file_bytes, filename)
        batch_id = f"ind_up_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        res = self.repo.save_indian_excel_rows_bulk(mapped_rows, batch_id=batch_id, filename=filename)

        upload_id = self.repo.record_excel_upload(
            section="indian",
            filename=filename,
            file_type=file_type,
            total_rows=len(mapped_rows),
            inserted_count=res["inserted"],
            duplicate_count=res["duplicates"],
            failed_count=res["failed_count"],
            failed_records=res["failed_records"],
            status="COMPLETED",
        )
        return {
            "ok": True,
            "section": "indian",
            "upload_id": upload_id,
            "batch_id": batch_id,
            "filename": filename,
            "detected_columns": [h for h in headers if h],
            "total_rows": len(mapped_rows),
            "inserted_count": res["inserted"],
            "duplicate_count": res["duplicates"],
            "failed_count": res["failed_count"],
            "failed_records": res["failed_records"],
            "succeeded_records": res.get("succeeded_records", []),
            "export_url": f"/api/india/export?batch_id={batch_id}",
        }

    def export_to_bytes(
        self,
        search: str = "",
        sector_filter: str = "All",
        category_filter: str = "All",
        subcategory_filter: str = "All",
        state_filter: str = "All",
        city_filter: str = "All",
        location_filter: str = "",
        investment_filter: str = "",
        area_filter: str = "",
        source_of_finance_filter: str = "",
        technology_filter: str = "",
        business_type_filter: str = "All",
        scale_filter: str = "All",
        ai_filter: str = "All",
        robots_filter: str = "All",
        batch_id: str = "",
        sort_by: str = "id",
        sort_dir: str = "desc",
        limit: int = 250000,
        allowed_categories: Optional[List[str]] = None,
        allowed_pairs: Optional[List[Tuple[str, str]]] = None,
    ) -> bytes:
        res = self.repo.query_india_ideas_filtered(
            search=search,
            sector_filter=sector_filter,
            category_filter=category_filter,
            subcategory_filter=subcategory_filter,
            state_filter=state_filter,
            city_filter=city_filter,
            location_filter=location_filter,
            investment_filter=investment_filter,
            area_filter=area_filter,
            source_of_finance_filter=source_of_finance_filter,
            technology_filter=technology_filter,
            business_type_filter=business_type_filter,
            scale_filter=scale_filter,
            ai_filter=ai_filter,
            robots_filter=robots_filter,
            batch_id_filter=batch_id,
            sort_by=sort_by,
            sort_dir=sort_dir,
            limit=limit,
            offset=0,
            allowed_categories=allowed_categories,
            allowed_pairs=allowed_pairs,
        )
        wb = openpyxl.Workbook(write_only=True)
        ws = wb.create_sheet(title="Indian Business Ideas")
        ws.append(list(INDIAN_EXPORT_COLUMNS))
        try:
            for idx, item in enumerate(res["items"], start=1):
                ws.append(
                    [
                        item.get("sr_no") or idx,
                        item.get("business_name", ""),
                        item.get("economic_sector", ""),
                        item.get("category", ""),
                        item.get("subcategory", ""),
                        item.get("business_type", ""),
                        item.get("business_description", ""),
                        item.get("investment_required", ""),
                        item.get("scale_of_business", ""),
                        item.get("business_requirements", ""),
                        item.get("source_state", ""),
                        item.get("source_city", ""),
                        item.get("machinery_equipment", ""),
                        item.get("raw_material", ""),
                        item.get("employment", ""),
                        item.get("skills_required", ""),
                        item.get("government_schemes", ""),
                        item.get("ai_implementation", "No"),
                        item.get("robots_used", "No"),
                        item.get("source_url", ""),
                        item.get("research_date", ""),
                    ]
                )
            buf = io.BytesIO()
            wb.save(buf)
            return buf.getvalue()
        finally:
            wb.close()


class InternationalExcelUploadService:
    """Section 2 Excel/CSV processor: validates, cleans, deduplicates & inserts ONLY into `international_business_ideas`."""

    def __init__(self, intl_db: InternationalDatabaseManager, repo: IntegratedMatrixRepository) -> None:
        self.intl_db = intl_db
        self.repo = repo

    @staticmethod
    def _map_row(norm_row: Dict[str, str]) -> Dict[str, str]:
        country = (norm_row.get("source_country") or norm_row.get("country") or "").strip()
        category = (norm_row.get("category") or "").strip()
        subcategory = (norm_row.get("subcategory") or "").strip()
        business_name = (norm_row.get("business_name") or subcategory).strip()

        ai_raw = (norm_row.get("ai_implementation_(yes/no)") or norm_row.get("ai_implementation") or "No").strip().lower()
        rob_raw = (norm_row.get("robots_used_(yes/no)") or norm_row.get("robots_used") or "No").strip().lower()
        ai_val = "Yes" if ai_raw in {"yes", "y", "true", "1"} or ai_raw.startswith("yes") else "No"
        rob_val = "Yes" if rob_raw in {"yes", "y", "true", "1"} or rob_raw.startswith("yes") else "No"

        adapt_raw = (norm_row.get("india_adaptation_possibility") or "Medium").strip().lower()
        adapt_val = "High" if "high" in adapt_raw else ("Low" if "low" in adapt_raw else "Medium")

        return {
            "business_name": business_name,
            "economic_sector": infer_economic_sector(category, norm_row.get("economic_sector") or ""),
            "category": category,
            "subcategory": subcategory or business_name,
            "business_type": norm_row.get("business_type") or norm_row.get("scale_of_business") or "Commercial Venture",
            "business_description": (
                norm_row.get("business_description")
                or norm_row.get("requirement_of_business")
                or f"International venture in {business_name}"
            ),
            "source_country": country or "Global",
            "source_city": norm_row.get("source_city") or norm_row.get("location") or "Not Specified",
            "original_investment": (
                norm_row.get("original_investment")
                or norm_row.get("investment_required")
                or UNVERIFIED_MARKER
            ),
            "original_currency": norm_row.get("original_currency") or COUNTRY_CURRENCIES.get(country, "USD"),
            "investment_required_in_india": (
                norm_row.get("investment_required_in_india")
                or norm_row.get("investment_required")
                or UNVERIFIED_MARKER
            ),
            "indian_market_potential": norm_row.get("indian_market_potential") or UNVERIFIED_MARKER,
            "indian_competitors": norm_row.get("indian_competitors") or UNVERIFIED_MARKER,
            "india_adaptation_possibility": adapt_val,
            "required_changes_for_india": norm_row.get("required_changes_for_india") or UNVERIFIED_MARKER,
            "suitable_indian_locations": norm_row.get("suitable_indian_locations") or "Pune, Nashik, Mumbai, Bengaluru",
            "machinery_and_equipment": (
                norm_row.get("machinery_and_equipment")
                or norm_row.get("machinery_equipment")
                or UNVERIFIED_MARKER
            ),
            "raw_material": (
                norm_row.get("raw_material")
                or norm_row.get("raw_material_requirement")
                or UNVERIFIED_MARKER
            ),
            "employment": norm_row.get("employment") or UNVERIFIED_MARKER,
            "skills_required": norm_row.get("skills_required") or UNVERIFIED_MARKER,
            "ai_implementation": ai_val,
            "robots_used": rob_val,
            "source_url": norm_row.get("source_url") or "Excel Upload",
            "research_date": norm_row.get("research_date") or date.today().isoformat(),
        }

    def _prepare_rows(self, file_bytes: bytes, filename: str) -> Tuple[List[str], List[Dict[str, str]], str]:
        headers, raw_rows, file_type = _read_tabular_bytes(file_bytes, filename)
        norm_headers = {normalize_header(h).replace(" ", "_").replace("-", "_") for h in headers if h}

        if "category" not in norm_headers or not ({"subcategory", "business_name"} & norm_headers):
            raise ValueError(
                "Invalid International Excel/CSV headers. Required columns: 'Category' and 'Business Name' (or 'Subcategory')."
            )
        if "source_state" in norm_headers and "source_country" not in norm_headers:
            raise ValueError(
                "Uploaded file contains 'Source State' (Indian dataset). Please upload it in Section 1: Indian Business Ideas."
            )

        mapped_rows = [self._map_row(_normalize_row_keys(r)) for r in raw_rows]
        return headers, mapped_rows, file_type

    def validate_upload(self, file_bytes: bytes, filename: str) -> Dict[str, Any]:
        headers, mapped_rows, file_type = self._prepare_rows(file_bytes, filename)
        val_res = self.intl_db.validate_international_excel_rows(mapped_rows)
        return {
            "ok": True,
            "section": "international",
            "filename": filename,
            "file_type": file_type,
            "detected_columns": [h for h in headers if h],
            **val_res,
        }

    def process_upload(self, file_bytes: bytes, filename: str) -> Dict[str, Any]:
        headers, mapped_rows, file_type = self._prepare_rows(file_bytes, filename)
        batch_id = f"intl_up_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        res = self.intl_db.save_international_excel_rows_bulk(mapped_rows, batch_id=batch_id, filename=filename)
        inserted = res["inserted"]
        duplicates = res["duplicates"]
        failed_records = res["failed_records"]

        upload_id = self.repo.record_excel_upload(
            section="international",
            filename=filename,
            file_type=file_type,
            total_rows=len(mapped_rows),
            inserted_count=inserted,
            duplicate_count=duplicates,
            failed_count=len(failed_records),
            failed_records=failed_records,
            status="COMPLETED",
        )
        with self.repo._tx() as (cur, ph):
            self.repo._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source="international_excel_upload",
                entity_type="international_business_idea",
                entity_id=None,
                records_synced=inserted,
                message=f"Uploaded '{filename}': {inserted} inserted, {duplicates} duplicates, {len(failed_records)} failed",
                batch_id=batch_id,
            )

        return {
            "ok": True,
            "section": "international",
            "upload_id": upload_id,
            "batch_id": batch_id,
            "filename": filename,
            "detected_columns": [h for h in headers if h],
            "total_rows": len(mapped_rows),
            "inserted_count": inserted,
            "duplicate_count": duplicates,
            "failed_count": len(failed_records),
            "failed_records": failed_records,
            "succeeded_records": res.get("succeeded_records", []),
            "export_url": "/api/international/export",
        }
