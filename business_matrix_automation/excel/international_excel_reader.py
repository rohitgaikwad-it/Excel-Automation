"""Streaming Excel reader & validator for Outside India 25-column workbooks."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
import pandas as pd

from config.international_settings import (
    INTERNATIONAL_EXCEL_COLUMNS,
    INTERNATIONAL_FIELD_TO_EXCEL_HEADER,
)
from config.settings import normalize_header

logger = logging.getLogger("business_matrix.international_excel_reader")

EXCEL_HEADER_TO_INTL_FIELD: Dict[str, str] = {
    normalize_header(header): field_key
    for field_key, header in INTERNATIONAL_FIELD_TO_EXCEL_HEADER.items()
}


def validate_international_headers(headers: List[object]) -> Tuple[bool, Dict[str, int], List[str]]:
    """Validate that all 25 Outside India Excel columns are present."""
    norm_to_col_idx: Dict[str, int] = {}
    for idx, header in enumerate(headers, start=1):
        norm = normalize_header(header)
        if norm and norm not in norm_to_col_idx:
            norm_to_col_idx[norm] = idx

    required_norms = [normalize_header(col) for col in INTERNATIONAL_EXCEL_COLUMNS]
    missing = [col for col, norm in zip(INTERNATIONAL_EXCEL_COLUMNS, required_norms) if norm not in norm_to_col_idx]
    return len(missing) == 0, norm_to_col_idx, missing


class InternationalExcelReader:
    """Reads and validates 25-column Outside India Business Ideas Excel workbooks."""

    def __init__(self, workbook_path: str | Path, sheet_name: str | None = None) -> None:
        self.workbook_path = Path(workbook_path)
        self.sheet_name = sheet_name

    def _resolve_target_sheet(self, wb: openpyxl.Workbook) -> str:
        if self.sheet_name and self.sheet_name in wb.sheetnames:
            return self.sheet_name
        for name in wb.sheetnames:
            if normalize_header(name) != "country & sector summary":
                return name
        return wb.sheetnames[0]

    def inspect_headers(self) -> Tuple[bool, List[str], Dict[str, int], List[str]]:
        if not self.workbook_path.exists():
            raise FileNotFoundError(f"Workbook not found: {self.workbook_path}")

        wb = openpyxl.load_workbook(self.workbook_path, read_only=True, data_only=True)
        try:
            sheet_name = self._resolve_target_sheet(wb)
            ws = wb[sheet_name]
            header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
            raw_headers = [str(h) if h is not None else "" for h in header_row]
            is_valid, norm_map, missing = validate_international_headers(list(header_row))
            return is_valid, raw_headers, norm_map, missing
        finally:
            wb.close()

    def read_rows_for_sync(self, max_rows: Optional[int] = None) -> List[Dict[str, str]]:
        """Extract populated rows mapped to international_business_ideas field keys."""
        if not self.workbook_path.exists():
            raise FileNotFoundError(f"Workbook not found: {self.workbook_path}")

        wb = openpyxl.load_workbook(self.workbook_path, read_only=True, data_only=True)
        rows_out: List[Dict[str, str]] = []
        try:
            sheet_name = self._resolve_target_sheet(wb)
            ws = wb[sheet_name]
            rows_iter = ws.iter_rows(min_row=1, values_only=True)
            header_row = next(rows_iter, None)
            if not header_row:
                return rows_out

            is_valid, norm_map, missing = validate_international_headers(list(header_row))
            if not is_valid:
                raise ValueError(f"Missing required Outside India columns: {missing}")

            field_indices = [(field_key, norm_map[norm_hdr] - 1) for norm_hdr, field_key in EXCEL_HEADER_TO_INTL_FIELD.items()]
            for row_values in rows_iter:
                if not row_values:
                    continue
                record: Dict[str, str] = {}
                for field_key, idx in field_indices:
                    val = row_values[idx] if idx < len(row_values) else None
                    record[field_key] = "" if val is None else str(val).strip()
                if not record.get("business_name") or not record.get("source_country"):
                    continue
                rows_out.append(record)
                if max_rows is not None and len(rows_out) >= max_rows:
                    break
        finally:
            wb.close()
        return rows_out

    def read_dataframe(self, max_rows: Optional[int] = 500) -> pd.DataFrame:
        if not self.workbook_path.exists():
            return pd.DataFrame(columns=list(INTERNATIONAL_EXCEL_COLUMNS))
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
