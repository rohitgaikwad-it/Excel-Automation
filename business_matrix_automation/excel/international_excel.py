"""Excel generator & exporter for Outside India Business Ideas (exact 25-column format)."""

from __future__ import annotations

import io
import logging
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from config.international_settings import (
    DEFAULT_INTERNATIONAL_EXCEL_PATH,
    INTERNATIONAL_EXCEL_COLUMNS,
    INTERNATIONAL_FIELD_TO_EXCEL_HEADER,
)
from config.settings import get_settings
from database.international_db import InternationalDatabaseManager

logger = logging.getLogger("business_matrix.international_excel")

_INTL_EXCEL_LOCK = threading.RLock()

COLUMN_WIDTHS: Dict[int, int] = {
    1: 8,   # Sr.No
    2: 30,  # Business Name
    3: 24,  # Economic Sector
    4: 26,  # Category
    5: 26,  # Subcategory
    6: 22,  # Business Type
    7: 48,  # Business Description
    8: 16,  # Source Country
    9: 18,  # Source City
    10: 24, # Original Investment
    11: 16, # Original Currency
    12: 26, # Investment Required in India
    13: 34, # Indian Market Potential
    14: 30, # Indian Competitors
    15: 22, # India Adaptation Possibility
    16: 36, # Required Changes for India
    17: 28, # Suitable Indian Locations
    18: 32, # Machinery and Equipment
    19: 28, # Raw Material
    20: 22, # Employment
    21: 28, # Skills Required
    22: 18, # AI Implementation (Yes/No)
    23: 18, # Robots Used (Yes/No)
    24: 40, # Source URL
    25: 15, # Research Date
}


class InternationalExcelExporter:
    """Exports Outside India Business Ideas from MySQL into a formatted 25-column .xlsx file."""

    def __init__(self, db_manager: InternationalDatabaseManager) -> None:
        self.db_manager = db_manager

    def build_workbook(
        self,
        country_filter: str = "",
        category_filter: str = "",
        approval_filter: str = "",
    ) -> openpyxl.Workbook:
        rows = self.db_manager.get_all_for_excel_export(
            country_filter=country_filter,
            category_filter=category_filter,
            approval_filter=approval_filter,
        )

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Outside India Business Ideas"
        ws.freeze_panes = "A2"

        header_fill = PatternFill(start_color="0F4C81", end_color="0F4C81", fill_type="solid")
        header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        data_font = Font(name="Calibri", size=10)
        alt_fill = PatternFill(start_color="F4F8FB", end_color="F4F8FB", fill_type="solid")

        for col_idx, col_title in enumerate(INTERNATIONAL_EXCEL_COLUMNS, start=1):
            cell = ws.cell(1, col_idx, col_title)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = COLUMN_WIDTHS.get(col_idx, 24)
        ws.row_dimensions[1].height = 28

        ordered_fields = list(INTERNATIONAL_FIELD_TO_EXCEL_HEADER.keys())
        for row_offset, record in enumerate(rows, start=2):
            for col_idx, field_key in enumerate(ordered_fields, start=1):
                val = record.get(field_key, "")
                if field_key == "sr_no":
                    # Sequential Sr.No for clean filtered exports
                    val = row_offset - 1 if (country_filter or category_filter or approval_filter) else val
                cell = ws.cell(row_offset, col_idx, val)
                cell.font = data_font
                cell.alignment = Alignment(
                    horizontal="center" if field_key in {"sr_no", "original_currency", "ai_implementation", "robots_used", "research_date"} else "left",
                    vertical="top",
                    wrap_text=True,
                )
                if row_offset % 2 == 1:
                    cell.fill = alt_fill

        # Second worksheet: Country & Sector Summary
        summary_ws = wb.create_sheet(title="Country & Sector Summary")
        summary_ws.cell(1, 1, "Country").font = header_font
        summary_ws.cell(1, 1).fill = header_fill
        summary_ws.cell(1, 2, "Total Ideas").font = header_font
        summary_ws.cell(1, 2).fill = header_fill
        summary_ws.cell(1, 3, "High India Adaptation").font = header_font
        summary_ws.cell(1, 3).fill = header_fill
        summary_ws.cell(1, 4, "AI Enabled").font = header_font
        summary_ws.cell(1, 4).fill = header_fill
        summary_ws.cell(1, 5, "Robotics Enabled").font = header_font
        summary_ws.cell(1, 5).fill = header_fill

        countries_summary = self.db_manager.query_countries_summary()
        for r_idx, item in enumerate(countries_summary, start=2):
            summary_ws.cell(r_idx, 1, item.get("country", ""))
            summary_ws.cell(r_idx, 2, int(item.get("total_ideas") or 0))
            summary_ws.cell(r_idx, 3, int(item.get("high_adaptation") or 0))
            summary_ws.cell(r_idx, 4, int(item.get("ai_enabled") or 0))
            summary_ws.cell(r_idx, 5, int(item.get("robotics_enabled") or 0))

        for c_i in range(1, 6):
            summary_ws.column_dimensions[openpyxl.utils.get_column_letter(c_i)].width = 22

        return wb

    def export_to_file(
        self,
        destination_path: Optional[str | Path] = None,
        country_filter: str = "",
        category_filter: str = "",
        approval_filter: str = "",
    ) -> Path:
        dest = Path(destination_path) if destination_path else DEFAULT_INTERNATIONAL_EXCEL_PATH
        dest.parent.mkdir(parents=True, exist_ok=True)
        settings = get_settings()

        with _INTL_EXCEL_LOCK:
            if dest.exists():
                settings.backup_dir.mkdir(parents=True, exist_ok=True)
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                shutil.copy2(dest, settings.backup_dir / f"{dest.stem}_backup_{ts}{dest.suffix}")

            wb = self.build_workbook(
                country_filter=country_filter,
                category_filter=category_filter,
                approval_filter=approval_filter,
            )
            tmp_path = dest.with_name(f".tmp_{dest.stem}_{os.getpid()}.xlsx")
            try:
                wb.save(tmp_path)
                os.replace(tmp_path, dest)
            finally:
                wb.close()
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

        logger.info("Exported Outside India Business Ideas workbook to %s", dest)
        return dest

    def export_to_bytes(
        self,
        country_filter: str = "",
        category_filter: str = "",
        approval_filter: str = "",
    ) -> bytes:
        wb = self.build_workbook(
            country_filter=country_filter,
            category_filter=category_filter,
            approval_filter=approval_filter,
        )
        buf = io.BytesIO()
        try:
            wb.save(buf)
            return buf.getvalue()
        finally:
            wb.close()

    def export_filtered_to_bytes(
        self,
        search: str = "",
        country_filter: str = "All",
        sector_filter: str = "All",
        category_filter: str = "All",
        subcategory_filter: str = "All",
        scale_filter: str = "All",
        business_type_filter: str = "All",
        location_filter: str = "",
        currency_filter: str = "All",
        investment_filter: str = "",
        technology_filter: str = "",
        adaptation_filter: str = "All",
        ai_filter: str = "All",
        robots_filter: str = "All",
        approval_filter: str = "All",
        sort_by: str = "id",
        sort_dir: str = "desc",
        limit: int = 250000,
        allowed_categories: Optional[List[str]] = None,
        allowed_pairs: Optional[List[Tuple[str, str]]] = None,
    ) -> bytes:
        """Stream all matching filtered international rows into a 25-column .xlsx workbook."""
        res = self.db_manager.query_international_ideas_paginated(
            search=search,
            country_filter=country_filter,
            sector_filter=sector_filter,
            category_filter=category_filter,
            subcategory_filter=subcategory_filter,
            scale_filter=scale_filter,
            business_type_filter=business_type_filter,
            location_filter=location_filter,
            currency_filter=currency_filter,
            investment_filter=investment_filter,
            technology_filter=technology_filter,
            adaptation_filter=adaptation_filter,
            ai_filter=ai_filter,
            robots_filter=robots_filter,
            approval_filter=approval_filter,
            sort_by=sort_by,
            sort_dir=sort_dir,
            limit=limit,
            offset=0,
            allowed_categories=allowed_categories,
            allowed_pairs=allowed_pairs,
        )
        wb = openpyxl.Workbook(write_only=True)
        ws = wb.create_sheet(title="Outside India Business Ideas")
        ws.append(list(INTERNATIONAL_EXCEL_COLUMNS))
        ordered_fields = list(INTERNATIONAL_FIELD_TO_EXCEL_HEADER.keys())
        try:
            for row_num, record in enumerate(res.get("items", []), start=1):
                ws.append(
                    [
                        (row_num if field_key == "sr_no" else record.get(field_key, ""))
                        for field_key in ordered_fields
                    ]
                )
            buf = io.BytesIO()
            wb.save(buf)
            return buf.getvalue()
        finally:
            wb.close()

    @staticmethod
    def create_template_workbook(destination_path: str | Path) -> Path:
        """Create an empty 25-column Outside India Business Ideas Excel template."""
        dest = Path(destination_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Outside India Business Ideas"
        ws.freeze_panes = "A2"
        header_fill = PatternFill(start_color="0F4C81", end_color="0F4C81", fill_type="solid")
        header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        for col_idx, col_title in enumerate(INTERNATIONAL_EXCEL_COLUMNS, start=1):
            cell = ws.cell(1, col_idx, col_title)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = COLUMN_WIDTHS.get(col_idx, 24)
        ws.row_dimensions[1].height = 28
        wb.save(dest)
        wb.close()
        return dest
