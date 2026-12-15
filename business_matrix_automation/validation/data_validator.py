"""Domain-level validation for Business Matrix research outputs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from config.settings import ALLOWED_BINARY_VALUES, UNVERIFIED_MARKER
from validation.json_validator import BusinessResearchPayload

REGULATED_KEYWORDS = (
    "defence",
    "defense",
    "military",
    "armour",
    "armor",
    "weapon",
    "ammunition",
    "pharma",
    "drug",
    "medicine",
    "healthcare",
    "hospital",
    "medical",
    "diagnostic",
    "biotech",
    "chemical",
    "explosive",
    "aerospace",
    "aviation",
    "food",
    "dairy",
)


@dataclass
class ValidationResult:
    """Result of validating structured business research before Excel/MySQL persistence."""

    is_valid: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    normalized_data: Dict[str, str] = field(default_factory=dict)


class DataValidator:
    """Validates researched business records for completeness, INR clarity, and regulatory rigor."""

    @staticmethod
    def is_regulated_industry(category: str, subcategory: str) -> bool:
        combined = f"{category} {subcategory}".lower()
        return any(kw in combined for kw in REGULATED_KEYWORDS)

    def validate_payload(
        self,
        category: str,
        subcategory: str,
        payload: BusinessResearchPayload,
    ) -> ValidationResult:
        errors: List[str] = []
        warnings: List[str] = []
        data = payload.to_excel_dict()

        if data["ai_implementation"] not in ALLOWED_BINARY_VALUES:
            errors.append(f"ai_implementation must be Yes/No, got {data['ai_implementation']}")
        if data["robots_used"] not in ALLOWED_BINARY_VALUES:
            errors.append(f"robots_used must be Yes/No, got {data['robots_used']}")

        # Ensure investment fields distinguish estimates or carry INR context
        for inv_field in ("investment_required", "capital_investment"):
            val = data[inv_field]
            if val != UNVERIFIED_MARKER:
                lower_val = val.lower()
                if "₹" not in val and "inr" not in lower_val and "rs" not in lower_val and "lakh" not in lower_val and "crore" not in lower_val:
                    warnings.append(f"{inv_field} does not explicitly specify INR currency.")
                if "estimate" not in lower_val and "approx" not in lower_val:
                    data[inv_field] = f"Estimated (Research-Based): {val}"

        # Check priority location coverage
        loc_val = data["location"]
        if loc_val != UNVERIFIED_MARKER:
            loc_lower = loc_val.lower()
            if not any(city in loc_lower for city in ("india", "maharashtra", "pune", "nashik", "mumbai")):
                warnings.append("Location field does not reference priority Indian/Maharashtra hubs.")

        # Regulatory compliance check for regulated sectors
        if self.is_regulated_industry(category, subcategory):
            docs = data["documents_required"].lower()
            reqs = data["requirement_of_business"].lower()
            combined_reg = f"{docs} {reqs}"
            if docs == UNVERIFIED_MARKER.lower() or len(combined_reg) < 30:
                warnings.append(
                    "Regulated industry detected but detailed licensing/regulatory approvals are limited."
                )

        # Count how many fields are unverified
        unverified_count = sum(1 for v in data.values() if v == UNVERIFIED_MARKER)
        if unverified_count == 20:
            errors.append("All 20 researched fields returned 'Information Not Verified'.")
        elif unverified_count > 10:
            warnings.append(f"{unverified_count}/20 fields marked as '{UNVERIFIED_MARKER}'.")

        return ValidationResult(
            is_valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            normalized_data=data,
        )
