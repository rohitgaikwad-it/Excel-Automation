"""Safe, backup-first Excel workbook updater preserving structure and existing verified cells."""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from copy import copy
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from config.settings import (
    ALLOWED_BINARY_VALUES,
    CANONICAL_TO_JSON_KEY,
    EXCEL_COLUMNS,
    INPUT_COLUMNS,
    RESEARCH_SOURCES_COLUMNS,
    RESEARCH_SOURCES_SHEET_NAME,
    get_settings,
    normalize_header,
)
from excel.excel_reader import ExcelRowTask, validate_workbook_headers

logger = logging.getLogger("business_matrix.excel_updater")

_EXCEL_WRITE_LOCK = threading.RLock()


class WorkbookLockedError(PermissionError):
    """Raised when the target Excel file is open/locked by another process (e.g. Microsoft Excel)."""


def is_excel_lock_present(workbook_path: Path) -> bool:
    """Check if Microsoft Excel's temporary lock file (~$<filename>) exists beside the workbook."""
    lock_file = workbook_path.parent / f"~${workbook_path.name}"
    return lock_file.exists()


def is_workbook_writable(workbook_path: Path) -> bool:
    """Return True if the workbook exists and can be opened for writing (not OS-locked)."""
    if not workbook_path.exists():
        return False
    try:
        with open(workbook_path, "r+b"):
            return True
    except PermissionError:
        return False
    except OSError:
        return False


class ExcelUpdater:
    """Updates empty research cells in-place while creating backups and maintaining Research Sources."""

    def __init__(
        self,
        workbook_path: str | Path,
        backup_dir: str | Path | None = None,
        sheet_name: str | None = None,
    ) -> None:
        settings = get_settings()
        self.workbook_path = Path(workbook_path)
        self.backup_dir = Path(backup_dir) if backup_dir else settings.backup_dir
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.sheet_name = sheet_name

    def create_backup(self, tag: str = "auto") -> Path:
        """Create a timestamped backup copy of the Excel workbook before modification."""
        if not self.workbook_path.exists():
            raise FileNotFoundError(f"Cannot backup missing workbook: {self.workbook_path}")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        stem = self.workbook_path.stem
        suffix = self.workbook_path.suffix or ".xlsx"
        backup_path = self.backup_dir / f"{stem}_{tag}_{timestamp}{suffix}"
        shutil.copy2(self.workbook_path, backup_path)
        logger.info("Created Excel backup: %s", backup_path)
        return backup_path

    def _resolve_target_sheet(self, wb: openpyxl.Workbook) -> str:
        if self.sheet_name and self.sheet_name in wb.sheetnames:
            return self.sheet_name
        for name in wb.sheetnames:
            if normalize_header(name) != normalize_header(RESEARCH_SOURCES_SHEET_NAME):
                return name
        return wb.sheetnames[0]

    @staticmethod
    def _is_cell_empty(value: object) -> bool:
        if value is None:
            return True
        return str(value).strip() == ""

    @staticmethod
    def _sanitize_binary_field(json_key: str, value: Any) -> str:
        text = str(value).strip() if value is not None else ""
        if json_key in {"ai_implementation", "robots_used"}:
            lowered = text.lower()
            if lowered in {"yes", "y", "true", "1"}:
                return "Yes"
            if lowered in {"no", "n", "false", "0"}:
                return "No"
            # Strict fallback: only Yes or No allowed
            return "No"
        return text

    @staticmethod
    def _apply_data_cell_style(cell: openpyxl.cell.Cell, template_cell: Optional[openpyxl.cell.Cell]) -> None:
        if template_cell is not None:
            if template_cell.has_style:
                cell.font = copy(template_cell.font)
                cell.alignment = Alignment(
                    horizontal=template_cell.alignment.horizontal or "left",
                    vertical="top",
                    wrap_text=True,
                )
        else:
            cell.font = Font(name="Calibri", size=10)
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    @staticmethod
    def _ensure_research_sources_sheet(wb: openpyxl.Workbook) -> openpyxl.worksheet.worksheet.Worksheet:
        if RESEARCH_SOURCES_SHEET_NAME in wb.sheetnames:
            ws = wb[RESEARCH_SOURCES_SHEET_NAME]
            # Verify header row if sheet is empty
            if ws.max_row == 1 and ws.cell(1, 1).value is None:
                for col_idx, col_name in enumerate(RESEARCH_SOURCES_COLUMNS, start=1):
                    ws.cell(1, col_idx, col_name)
            return ws

        ws = wb.create_sheet(title=RESEARCH_SOURCES_SHEET_NAME)
        header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        for col_idx, col_name in enumerate(RESEARCH_SOURCES_COLUMNS, start=1):
            cell = ws.cell(1, col_idx, col_name)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        column_widths = {1: 10, 2: 32, 3: 36, 4: 24, 5: 32, 6: 48, 7: 22, 8: 18}
        for idx, width in column_widths.items():
            col_letter = openpyxl.utils.get_column_letter(idx)
            ws.column_dimensions[col_letter].width = width
        return ws

    def _save_workbook_safely(self, wb: openpyxl.Workbook, retries: int = 3) -> None:
        last_exc: Exception | None = None
        tmp_path = self.workbook_path.with_name(f".tmp_{self.workbook_path.stem}_{os.getpid()}.xlsx")
        for attempt in range(1, retries + 1):
            try:
                wb.save(tmp_path)
                os.replace(tmp_path, self.workbook_path)
                return
            except PermissionError as exc:
                last_exc = exc
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                if attempt < retries:
                    time.sleep(0.8 * attempt)
            except Exception:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                raise

        raise WorkbookLockedError(
            f"Workbook '{self.workbook_path}' is currently locked (likely open in Excel). "
            "Close the file in Excel and retry."
        ) from last_exc

    def update_rows(
        self,
        row_updates: List[Dict[str, Any]],
        source_records: Optional[List[Dict[str, Any]]] = None,
        overwrite_existing: bool = False,
        create_backup: bool = True,
    ) -> Dict[str, Any]:
        """
        Update one or more rows in a single atomic workbook save.

        Each item in row_updates must contain:
            - row_number: int (1-based Excel row index >= 2)
            - sr_no: str
            - category: str
            - subcategory: str
            - data: dict[str, str] mapping the 20 JSON keys to researched strings
        """
        if not row_updates and not source_records:
            return {"updated_rows": 0, "updated_cells": 0, "sources_added": 0, "backup_path": None}

        with _EXCEL_WRITE_LOCK:
            if not self.workbook_path.exists():
                raise FileNotFoundError(f"Workbook not found: {self.workbook_path}")

            backup_path: Optional[Path] = None
            if create_backup:
                backup_path = self.create_backup(tag="pre_update")

            wb = openpyxl.load_workbook(self.workbook_path)
            try:
                sheet_name = self._resolve_target_sheet(wb)
                ws = wb[sheet_name]

                headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
                is_valid, norm_map, missing = validate_workbook_headers(headers)
                if not is_valid:
                    raise ValueError(f"Workbook headers invalid, missing: {missing}")

                sr_col = norm_map[normalize_header(INPUT_COLUMNS[0])]
                cat_col = norm_map[normalize_header(INPUT_COLUMNS[1])]
                sub_col = norm_map[normalize_header(INPUT_COLUMNS[2])]

                json_to_col_idx: Dict[str, int] = {
                    json_key: norm_map[norm_col]
                    for norm_col, json_key in CANONICAL_TO_JSON_KEY.items()
                }

                # Use row 2 cell 4 as style template if available
                template_cell = ws.cell(2, json_to_col_idx["scale_of_business"]) if ws.max_row >= 2 else None

                updated_rows = 0
                updated_cells = 0

                for item in row_updates:
                    row_num = int(item["row_number"])
                    expected_cat = str(item["category"]).strip()
                    expected_sub = str(item["subcategory"]).strip()
                    data: Dict[str, Any] = item["data"]

                    # Verify row identity before writing so shifted rows are never corrupted
                    current_cat = str(ws.cell(row_num, cat_col).value or "").strip()
                    current_sub = str(ws.cell(row_num, sub_col).value or "").strip()
                    current_sr = str(ws.cell(row_num, sr_col).value or "").strip()
                    if not current_sr or current_cat != expected_cat or current_sub != expected_sub:
                        logger.warning(
                            "Row %s identity mismatch (expected '%s' / '%s', found '%s' / '%s'). Skipping.",
                            row_num,
                            expected_cat,
                            expected_sub,
                            current_cat,
                            current_sub,
                        )
                        continue

                    row_changed = False
                    for json_key, col_idx in json_to_col_idx.items():
                        if json_key not in data:
                            continue
                        cell = ws.cell(row_num, col_idx)
                        if not overwrite_existing and not self._is_cell_empty(cell.value):
                            # Never overwrite existing verified/populated data
                            continue
                        clean_val = self._sanitize_binary_field(json_key, data[json_key])
                        if json_key in {"ai_implementation", "robots_used"} and clean_val not in ALLOWED_BINARY_VALUES:
                            clean_val = "No"
                        cell.value = clean_val
                        self._apply_data_cell_style(cell, template_cell)
                        updated_cells += 1
                        row_changed = True

                    if row_changed:
                        updated_rows += 1

                sources_added = 0
                if source_records:
                    sources_ws = self._ensure_research_sources_sheet(wb)
                    existing_keys = set()
                    for r in range(2, sources_ws.max_row + 1):
                        existing_keys.add(
                            (
                                str(sources_ws.cell(r, 1).value or "").strip(),
                                str(sources_ws.cell(r, 2).value or "").strip(),
                                str(sources_ws.cell(r, 3).value or "").strip(),
                                str(sources_ws.cell(r, 4).value or "").strip(),
                                str(sources_ws.cell(r, 6).value or "").strip(),
                            )
                        )

                    for src in source_records:
                        key = (
                            str(src.get("sr_no", "")).strip(),
                            str(src.get("category", "")).strip(),
                            str(src.get("subcategory", "")).strip(),
                            str(src.get("information_field", "")).strip(),
                            str(src.get("source_url", "")).strip(),
                        )
                        if key in existing_keys:
                            continue
                        existing_keys.add(key)
                        next_row = sources_ws.max_row + 1
                        row_vals = [
                            src.get("sr_no", ""),
                            src.get("category", ""),
                            src.get("subcategory", ""),
                            src.get("information_field", ""),
                            src.get("source_name", ""),
                            src.get("source_url", ""),
                            src.get("verification_status", "Pending Verification"),
                            src.get("research_date", datetime.now().strftime("%Y-%m-%d")),
                        ]
                        for c_idx, val in enumerate(row_vals, start=1):
                            c = sources_ws.cell(next_row, c_idx, val)
                            c.font = Font(name="Calibri", size=10)
                            c.alignment = Alignment(vertical="top", wrap_text=True)
                        sources_added += 1

                if updated_cells > 0 or sources_added > 0:
                    self._save_workbook_safely(wb)
                    logger.info(
                        "Saved Excel workbook '%s': %d rows, %d cells, %d source entries.",
                        self.workbook_path,
                        updated_rows,
                        updated_cells,
                        sources_added,
                    )
                else:
                    logger.info("No cell changes needed for '%s'.", self.workbook_path)

                return {
                    "updated_rows": updated_rows,
                    "updated_cells": updated_cells,
                    "sources_added": sources_added,
                    "backup_path": str(backup_path) if backup_path else None,
                }
            finally:
                wb.close()

    def export_workbook(self, destination_path: str | Path) -> Path:
        """Export a clean copy of the current workbook to output/completed_business_ideas.xlsx."""
        dest = Path(destination_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with _EXCEL_WRITE_LOCK:
            shutil.copy2(self.workbook_path, dest)
        logger.info("Exported workbook copy to %s", dest)
        return dest

    @staticmethod
    def create_template_workbook(destination_path: str | Path) -> Path:
        """Create an empty Business Matrix workbook with the exact 23 columns and Research Sources sheet."""
        dest = Path(destination_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sheet1"
        header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        for col_idx, col_name in enumerate(EXCEL_COLUMNS, start=1):
            cell = ws.cell(1, col_idx, col_name)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        ExcelUpdater._ensure_research_sources_sheet(wb)
        wb.save(dest)
        wb.close()
        return dest

    def upsert_input_rows(
        self,
        rows: List[Dict[str, Any]],
        create_backup: bool = True,
    ) -> Dict[str, Any]:
        """
        Add or update (Sr.No, Category, Subcategory) rows in the Excel workbook and return ExcelRowTask objects.
        If Category or Subcategory is modified on an existing row, its research cells are cleared for re-research.
        """
        if not rows:
            return {"tasks": [], "added": 0, "updated": 0, "backup_path": None}

        with _EXCEL_WRITE_LOCK:
            if not self.workbook_path.exists():
                self.create_template_workbook(self.workbook_path)

            backup_path: Optional[Path] = None
            if create_backup and self.workbook_path.exists():
                backup_path = self.create_backup(tag="pre_table_sync")

            wb = openpyxl.load_workbook(self.workbook_path)
            try:
                sheet_name = self._resolve_target_sheet(wb)
                ws = wb[sheet_name]

                headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
                is_valid, norm_map, missing = validate_workbook_headers(headers)
                if not is_valid:
                    raise ValueError(f"Workbook headers invalid, missing: {missing}")

                sr_col = norm_map[normalize_header(INPUT_COLUMNS[0])]
                cat_col = norm_map[normalize_header(INPUT_COLUMNS[1])]
                sub_col = norm_map[normalize_header(INPUT_COLUMNS[2])]

                json_to_col_idx: Dict[str, int] = {
                    json_key: norm_map[norm_col]
                    for norm_col, json_key in CANONICAL_TO_JSON_KEY.items()
                }
                all_research_keys = list(json_to_col_idx.keys())

                existing_by_cat_sub: Dict[tuple[str, str], int] = {}
                for r_idx in range(2, ws.max_row + 1):
                    c_val = " ".join(str(ws.cell(r_idx, cat_col).value or "").strip().lower().split())
                    s_val = " ".join(str(ws.cell(r_idx, sub_col).value or "").strip().lower().split())
                    if c_val and s_val and (c_val, s_val) not in existing_by_cat_sub:
                        existing_by_cat_sub[(c_val, s_val)] = r_idx

                tasks: List[ExcelRowTask] = []
                added = 0
                updated = 0
                dirty = False

                for item in rows:
                    sr_no = str(item.get("sr_no") or "").strip()
                    category = str(item.get("category") or "").strip()
                    subcategory = str(item.get("subcategory") or "").strip()
                    if not (sr_no and category and subcategory):
                        continue

                    norm_pair = (
                        " ".join(category.lower().split()),
                        " ".join(subcategory.lower().split()),
                    )
                    req_row_num = item.get("row_number")
                    target_row: Optional[int] = None
                    if req_row_num is not None:
                        try:
                            rn = int(req_row_num)
                            if 2 <= rn <= ws.max_row:
                                target_row = rn
                        except (TypeError, ValueError):
                            target_row = None

                    if target_row is None:
                        target_row = existing_by_cat_sub.get(norm_pair)

                    if target_row is not None:
                        prev_sr = str(ws.cell(target_row, sr_col).value or "").strip()
                        prev_cat = str(ws.cell(target_row, cat_col).value or "").strip()
                        prev_sub = str(ws.cell(target_row, sub_col).value or "").strip()
                        cat_sub_changed = (
                            " ".join(prev_cat.lower().split()) != norm_pair[0]
                            or " ".join(prev_sub.lower().split()) != norm_pair[1]
                        )
                        if prev_sr != sr_no or prev_cat != category or prev_sub != subcategory:
                            ws.cell(target_row, sr_col).value = sr_no
                            ws.cell(target_row, cat_col).value = category
                            ws.cell(target_row, sub_col).value = subcategory
                            dirty = True
                            updated += 1
                        if cat_sub_changed:
                            for _, col_idx in json_to_col_idx.items():
                                if ws.cell(target_row, col_idx).value is not None:
                                    ws.cell(target_row, col_idx).value = None
                            existing_vals: Dict[str, str] = {}
                            empty_keys = list(all_research_keys)
                            dirty = True
                        else:
                            existing_vals = {}
                            empty_keys = []
                            for jk, col_idx in json_to_col_idx.items():
                                cell_v = str(ws.cell(target_row, col_idx).value or "").strip()
                                if cell_v:
                                    existing_vals[jk] = cell_v
                                else:
                                    empty_keys.append(jk)
                        if not empty_keys:
                            # Force re-research when explicitly updated from Automation table
                            empty_keys = list(all_research_keys)
                        existing_by_cat_sub[norm_pair] = target_row
                        tasks.append(
                            ExcelRowTask(
                                row_number=target_row,
                                sr_no=sr_no,
                                category=category,
                                subcategory=subcategory,
                                existing_values=existing_vals,
                                empty_json_keys=empty_keys,
                            )
                        )
                    else:
                        next_row = ws.max_row + 1
                        if ws.max_row == 2 and all(
                            ws.cell(2, c).value is None for c in (sr_col, cat_col, sub_col)
                        ):
                            next_row = 2
                        ws.cell(next_row, sr_col).value = sr_no
                        ws.cell(next_row, cat_col).value = category
                        ws.cell(next_row, sub_col).value = subcategory
                        existing_by_cat_sub[norm_pair] = next_row
                        added += 1
                        dirty = True
                        tasks.append(
                            ExcelRowTask(
                                row_number=next_row,
                                sr_no=sr_no,
                                category=category,
                                subcategory=subcategory,
                                existing_values={},
                                empty_json_keys=list(all_research_keys),
                            )
                        )

                if dirty:
                    self._save_workbook_safely(wb)

                return {
                    "tasks": tasks,
                    "added": added,
                    "updated": updated,
                    "backup_path": str(backup_path) if backup_path else None,
                }
            finally:
                wb.close()
