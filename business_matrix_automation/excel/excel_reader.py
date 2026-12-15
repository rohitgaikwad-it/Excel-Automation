"""Excel reading, structure validation, and pending-row detection."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

import openpyxl
import pandas as pd

from config.settings import (
    CANONICAL_TO_JSON_KEY,
    EXCEL_COLUMNS,
    INPUT_COLUMNS,
    RESEARCH_SOURCES_COLUMNS,
    RESEARCH_SOURCES_SHEET_NAME,
    normalize_header,
)

logger = logging.getLogger("business_matrix.excel_reader")


@dataclass
class ExcelRowTask:
    """Represents a single Excel row extracted for inspection or AI research."""

    row_number: int
    sr_no: str
    category: str
    subcategory: str
    existing_values: Dict[str, str] = field(default_factory=dict)
    empty_json_keys: List[str] = field(default_factory=list)
    fingerprint: str = ""

    def __post_init__(self) -> None:
        if not self.fingerprint:
            self.fingerprint = compute_business_fingerprint(self.category, self.subcategory)

    @property
    def needs_research(self) -> bool:
        return len(self.empty_json_keys) > 0


def compute_business_fingerprint(category: str, subcategory: str) -> str:
    """Compute a deterministic SHA-256 hash for (Category, Subcategory) duplicate detection."""
    norm_cat = " ".join(category.strip().lower().split())
    norm_sub = " ".join(subcategory.strip().lower().split())
    payload = f"{norm_cat}||{norm_sub}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _clean_cell_str(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and pd.isna(value):
        return ""
    text = str(value).strip()
    if text.lower() in {"nan", "none", "null"}:
        return ""
    return text


def validate_workbook_headers(headers: List[object]) -> Tuple[bool, Dict[str, int], List[str]]:
    """Validate that all 23 expected columns exist and return normalized header -> 1-based col index."""
    norm_to_col_idx: Dict[str, int] = {}
    for idx, header in enumerate(headers, start=1):
        norm = normalize_header(header)
        if norm and norm not in norm_to_col_idx:
            norm_to_col_idx[norm] = idx

    required_norms = [normalize_header(col) for col in EXCEL_COLUMNS]
    missing = [col for col, norm in zip(EXCEL_COLUMNS, required_norms) if norm not in norm_to_col_idx]
    return len(missing) == 0, norm_to_col_idx, missing


class ExcelReader:
    """Streaming and DataFrame-backed reader for Business Matrix Excel workbooks."""

    def __init__(self, workbook_path: str | Path, sheet_name: str | None = None) -> None:
        self.workbook_path = Path(workbook_path)
        self.sheet_name = sheet_name

    def _resolve_target_sheet(self, wb: openpyxl.Workbook) -> str:
        if self.sheet_name and self.sheet_name in wb.sheetnames:
            return self.sheet_name
        # Prefer first non-Research Sources sheet
        for name in wb.sheetnames:
            if normalize_header(name) != normalize_header(RESEARCH_SOURCES_SHEET_NAME):
                return name
        return wb.sheetnames[0]

    def inspect_headers(self) -> Tuple[bool, List[str], Dict[str, int], List[str]]:
        """Inspect row 1 headers without loading the whole file into memory."""
        if not self.workbook_path.exists():
            raise FileNotFoundError(f"Workbook not found: {self.workbook_path}")

        wb = openpyxl.load_workbook(self.workbook_path, read_only=True, data_only=True)
        try:
            sheet_name = self._resolve_target_sheet(wb)
            ws = wb[sheet_name]
            header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
            raw_headers = [str(h) if h is not None else "" for h in header_row]
            is_valid, norm_map, missing = validate_workbook_headers(list(header_row))
            return is_valid, raw_headers, norm_map, missing
        finally:
            wb.close()

    def iter_all_rows(self) -> Iterator[ExcelRowTask]:
        """Stream every populated row (row >= 2) safely for up to 200,000+ rows."""
        if not self.workbook_path.exists():
            raise FileNotFoundError(f"Workbook not found: {self.workbook_path}")

        wb = openpyxl.load_workbook(self.workbook_path, read_only=True, data_only=True)
        try:
            sheet_name = self._resolve_target_sheet(wb)
            ws = wb[sheet_name]
            rows_iter = ws.iter_rows(min_row=1, values_only=True)
            header_row = next(rows_iter, None)
            if not header_row:
                return

            is_valid, norm_map, missing = validate_workbook_headers(list(header_row))
            if not is_valid:
                raise ValueError(f"Workbook is missing required columns: {missing}")

            sr_idx = norm_map[normalize_header(INPUT_COLUMNS[0])] - 1
            cat_idx = norm_map[normalize_header(INPUT_COLUMNS[1])] - 1
            sub_idx = norm_map[normalize_header(INPUT_COLUMNS[2])] - 1

            research_col_indices: List[Tuple[str, int]] = [
                (json_key, norm_map[norm_col] - 1)
                for norm_col, json_key in CANONICAL_TO_JSON_KEY.items()
            ]

            for row_num, row_values in enumerate(rows_iter, start=2):
                if row_values is None:
                    continue
                row_len = len(row_values)
                sr_no = _clean_cell_str(row_values[sr_idx] if sr_idx < row_len else None)
                category = _clean_cell_str(row_values[cat_idx] if cat_idx < row_len else None)
                subcategory = _clean_cell_str(row_values[sub_idx] if sub_idx < row_len else None)

                # Must have Sr.No, Category, and Subcategory to qualify as a valid business idea row
                if not (sr_no and category and subcategory):
                    continue

                existing_values: Dict[str, str] = {}
                empty_keys: List[str] = []
                for json_key, idx in research_col_indices:
                    val = _clean_cell_str(row_values[idx] if idx < row_len else None)
                    if val:
                        existing_values[json_key] = val
                    else:
                        empty_keys.append(json_key)

                yield ExcelRowTask(
                    row_number=row_num,
                    sr_no=sr_no,
                    category=category,
                    subcategory=subcategory,
                    existing_values=existing_values,
                    empty_json_keys=empty_keys,
                )
        finally:
            wb.close()

    def get_pending_rows(self, limit: Optional[int] = None) -> List[ExcelRowTask]:
        """Return rows that have Sr.No, Category, Subcategory and >=1 empty research column."""
        pending: List[ExcelRowTask] = []
        for task in self.iter_all_rows():
            if task.needs_research:
                pending.append(task)
                if limit is not None and len(pending) >= limit:
                    break
        return pending

    def get_completed_rows(self, limit: Optional[int] = None) -> List[ExcelRowTask]:
        """Return rows where all 20 research columns are populated."""
        completed: List[ExcelRowTask] = []
        for task in self.iter_all_rows():
            if not task.needs_research:
                completed.append(task)
                if limit is not None and len(completed) >= limit:
                    break
        return completed

    def get_workbook_summary(self) -> Dict[str, int]:
        """Compute counts for total valid rows, completed rows, pending rows, categories, subcategories."""
        total = 0
        completed = 0
        pending = 0
        categories = set()
        subcategories = set()

        for task in self.iter_all_rows():
            total += 1
            categories.add(task.category)
            subcategories.add((task.category, task.subcategory))
            if task.needs_research:
                pending += 1
            else:
                completed += 1

        return {
            "total_rows": total,
            "completed_rows": completed,
            "pending_rows": pending,
            "total_categories": len(categories),
            "total_subcategories": len(subcategories),
        }

    def read_dataframe(self, max_rows: Optional[int] = None) -> pd.DataFrame:
        """Read the main sheet into a Pandas DataFrame preserving exact column headers."""
        if not self.workbook_path.exists():
            raise FileNotFoundError(f"Workbook not found: {self.workbook_path}")

        wb = openpyxl.load_workbook(self.workbook_path, read_only=True, data_only=True)
        try:
            sheet_name = self._resolve_target_sheet(wb)
        finally:
            wb.close()

        df = pd.read_excel(
            self.workbook_path,
            sheet_name=sheet_name,
            dtype=str,
            nrows=max_rows,
            engine="openpyxl",
        )
        return df.fillna("")

    def read_research_sources_dataframe(self) -> pd.DataFrame:
        """Read the Research Sources sheet if present, otherwise return empty DataFrame with expected columns."""
        if not self.workbook_path.exists():
            return pd.DataFrame(columns=list(RESEARCH_SOURCES_COLUMNS))

        wb = openpyxl.load_workbook(self.workbook_path, read_only=True, data_only=True)
        try:
            if RESEARCH_SOURCES_SHEET_NAME not in wb.sheetnames:
                return pd.DataFrame(columns=list(RESEARCH_SOURCES_COLUMNS))
        finally:
            wb.close()

        df = pd.read_excel(
            self.workbook_path,
            sheet_name=RESEARCH_SOURCES_SHEET_NAME,
            dtype=str,
            engine="openpyxl",
        )
        return df.fillna("")
