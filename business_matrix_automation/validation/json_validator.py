"""Pydantic JSON schema validation for structured AI business research responses."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator

from config.settings import UNVERIFIED_MARKER


class SourceAttributionItem(BaseModel):
    """Optional source attribution returned alongside the 20 research fields."""

    model_config = ConfigDict(extra="ignore")

    information_field: str = Field(default="General")
    source_name: str = Field(default="Web Research")
    source_url: str = Field(default="")
    is_estimate: bool = Field(default=False)


class BusinessResearchPayload(BaseModel):
    """Exact 20-field JSON structure required by the Business Matrix Excel sheet."""

    model_config = ConfigDict(extra="ignore")

    scale_of_business: str = Field(default=UNVERIFIED_MARKER)
    requirement_of_business: str = Field(default=UNVERIFIED_MARKER)
    investment_required: str = Field(default=UNVERIFIED_MARKER)
    capital_investment: str = Field(default=UNVERIFIED_MARKER)
    source_of_finance: str = Field(default=UNVERIFIED_MARKER)
    bank_loan_facilities: str = Field(default=UNVERIFIED_MARKER)
    government_policies: str = Field(default=UNVERIFIED_MARKER)
    government_funds: str = Field(default=UNVERIFIED_MARKER)
    financial_assistance: str = Field(default=UNVERIFIED_MARKER)
    government_subsidies: str = Field(default=UNVERIFIED_MARKER)
    documents_required: str = Field(default=UNVERIFIED_MARKER)
    area: str = Field(default=UNVERIFIED_MARKER)
    location: str = Field(default=UNVERIFIED_MARKER)
    machinery_and_equipment: str = Field(default=UNVERIFIED_MARKER)
    raw_material_requirement: str = Field(default=UNVERIFIED_MARKER)
    employment: str = Field(default=UNVERIFIED_MARKER)
    skills_required: str = Field(default=UNVERIFIED_MARKER)
    technology_required: str = Field(default=UNVERIFIED_MARKER)
    ai_implementation: str = Field(default="No")
    robots_used: str = Field(default="No")

    @field_validator("*", mode="before")
    @classmethod
    def coerce_to_clean_string(cls, v: Any) -> str:
        if v is None:
            return UNVERIFIED_MARKER
        if isinstance(v, list):
            items = [str(item).strip() for item in v if item is not None and str(item).strip()]
            return "\n".join(f"• {item}" if not item.startswith("•") else item for item in items) or UNVERIFIED_MARKER
        if isinstance(v, dict):
            lines = [f"• {k}: {val}" for k, val in v.items() if val is not None]
            return "\n".join(lines) or UNVERIFIED_MARKER
        text = str(v).strip()
        return text if text else UNVERIFIED_MARKER

    @field_validator("ai_implementation", "robots_used", mode="after")
    @classmethod
    def normalize_yes_no(cls, v: str) -> str:
        lowered = v.strip().lower()
        if lowered in {"yes", "y", "true", "1"} or lowered.startswith("yes"):
            return "Yes"
        if lowered in {"no", "n", "false", "0"} or lowered.startswith("no"):
            return "No"
        raise ValueError(f"Field must be strictly 'Yes' or 'No', got '{v}'")

    def to_excel_dict(self) -> Dict[str, str]:
        return self.model_dump()


def extract_json_text(raw_text: str) -> str:
    """Extract a JSON object from raw LLM output, stripping markdown fences if present."""
    if not raw_text or not raw_text.strip():
        raise ValueError("Empty AI response received.")

    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()

    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        return cleaned[first_brace : last_brace + 1]

    return cleaned


def parse_and_validate_json(
    raw_response: str | Dict[str, Any],
) -> Tuple[BusinessResearchPayload, List[SourceAttributionItem]]:
    """Parse raw AI output and validate against the 20-field Business Matrix schema."""
    if isinstance(raw_response, dict):
        parsed = raw_response
    else:
        json_str = extract_json_text(raw_response)
        try:
            parsed = json.loads(json_str)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON returned by AI: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("AI JSON root must be a JSON object.")

    # Extract optional source attributions if AI included them under 'sources' or 'source_attributions'
    raw_sources = parsed.get("source_attributions") or parsed.get("sources") or []
    sources: List[SourceAttributionItem] = []
    if isinstance(raw_sources, list):
        for item in raw_sources:
            if isinstance(item, dict):
                try:
                    sources.append(SourceAttributionItem.model_validate(item))
                except Exception:
                    continue

    # Allow nested {"research_data": {...}} wrapper if model returns one
    candidate_data = parsed.get("research_data") if isinstance(parsed.get("research_data"), dict) else parsed

    # Normalize keys to lowercase snake_case so minor casing drift doesn't break validation
    normalized_keys = {str(k).strip().lower().replace(" ", "_"): v for k, v in candidate_data.items()}
    payload = BusinessResearchPayload.model_validate(normalized_keys)
    return payload, sources
