"""Pydantic JSON schema & domain validation for Outside India Business Ideas."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

from config.international_settings import COUNTRY_CURRENCIES, TRUSTED_INTERNATIONAL_DOMAINS
from config.settings import ALLOWED_BINARY_VALUES, UNVERIFIED_MARKER
from validation.json_validator import extract_json_text


class InternationalIdeaPayload(BaseModel):
    """Structured schema for a single Outside India business idea."""

    model_config = ConfigDict(extra="ignore")

    business_name: str
    economic_sector: str = Field(default="Technology")
    category: str = Field(default="Artificial Intelligence")
    subcategory: str = Field(default="AI Automation")
    business_type: str = Field(default="B2B / Tech-Enabled Service")
    business_description: str = Field(default=UNVERIFIED_MARKER)
    source_country: str = Field(default="USA")
    source_city: str = Field(default=UNVERIFIED_MARKER)
    original_investment: str = Field(default=UNVERIFIED_MARKER)
    original_currency: str = Field(default="USD")
    investment_required_in_india: str = Field(default=UNVERIFIED_MARKER)
    indian_market_potential: str = Field(default=UNVERIFIED_MARKER)
    indian_competitors: str = Field(default=UNVERIFIED_MARKER)
    india_adaptation_possibility: str = Field(default="Medium")
    required_changes_for_india: str = Field(default=UNVERIFIED_MARKER)
    suitable_indian_locations: str = Field(default="Bengaluru, Pune, Mumbai, Hyderabad")
    machinery_and_equipment: str = Field(default=UNVERIFIED_MARKER)
    raw_material: str = Field(default=UNVERIFIED_MARKER)
    employment: str = Field(default=UNVERIFIED_MARKER)
    skills_required: str = Field(default=UNVERIFIED_MARKER)
    ai_implementation: str = Field(default="No")
    robots_used: str = Field(default="No")
    source_url: str = Field(default="")
    research_date: str = Field(default_factory=lambda: date.today().isoformat())

    @field_validator("*", mode="before")
    @classmethod
    def coerce_clean_str(cls, v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, list):
            items = [str(x).strip() for x in v if x is not None and str(x).strip()]
            return "; ".join(items)
        if isinstance(v, dict):
            return "; ".join(f"{k}: {val}" for k, val in v.items() if val is not None)
        return str(v).strip()

    @field_validator("business_name")
    @classmethod
    def validate_business_name(cls, v: str) -> str:
        if not v or v.lower() == UNVERIFIED_MARKER.lower():
            raise ValueError("business_name cannot be empty.")
        return v[:250]

    @field_validator("ai_implementation", "robots_used", mode="after")
    @classmethod
    def normalize_binary(cls, v: str) -> str:
        lowered = v.strip().lower()
        if lowered in {"yes", "y", "true", "1"} or lowered.startswith("yes"):
            return "Yes"
        if lowered in {"no", "n", "false", "0"} or lowered.startswith("no"):
            return "No"
        raise ValueError(f"Field must be strictly 'Yes' or 'No', got '{v}'")

    @field_validator("india_adaptation_possibility", mode="after")
    @classmethod
    def normalize_adaptation(cls, v: str) -> str:
        lowered = v.strip().lower()
        if "high" in lowered:
            return "High"
        if "low" in lowered:
            return "Low"
        return "Medium"


@dataclass
class InternationalValidationResult:
    """Validation outcome with normalized dictionary, warnings, and status badges."""

    is_valid: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    normalized_data: Dict[str, str] = field(default_factory=dict)
    verification_status: str = "Pending Verification"
    approval_status: str = "Approved"


def parse_international_ideas_json(raw_response: str | Dict[str, Any] | List[Any]) -> List[InternationalIdeaPayload]:
    """Parse AI JSON returning either {'ideas': [...]} or a single idea dict."""
    if isinstance(raw_response, (dict, list)):
        parsed = raw_response
    else:
        json_str = extract_json_text(raw_response)
        try:
            parsed = json.loads(json_str)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON returned by AI: {exc}") from exc

    raw_items: List[Dict[str, Any]] = []
    if isinstance(parsed, list):
        raw_items = [x for x in parsed if isinstance(x, dict)]
    elif isinstance(parsed, dict):
        if isinstance(parsed.get("ideas"), list):
            raw_items = [x for x in parsed["ideas"] if isinstance(x, dict)]
        elif isinstance(parsed.get("business_ideas"), list):
            raw_items = [x for x in parsed["business_ideas"] if isinstance(x, dict)]
        else:
            raw_items = [parsed]
    else:
        raise ValueError("AI JSON root must be an object or array.")

    if not raw_items:
        raise ValueError("No international business idea objects found in AI response.")

    payloads: List[InternationalIdeaPayload] = []
    for item in raw_items:
        norm_item = {str(k).strip().lower().replace(" ", "_").replace("-", "_"): v for k, v in item.items()}
        payloads.append(InternationalIdeaPayload.model_validate(norm_item))
    return payloads


class InternationalDataValidator:
    """Applies anti-hallucination, URL grounding, currency, and INR estimate validation."""

    @staticmethod
    def _ensure_estimate_label(val: str) -> str:
        clean = (val or "").strip()
        if not clean or clean == UNVERIFIED_MARKER:
            return UNVERIFIED_MARKER
        lower = clean.lower()
        if "estimate" not in lower and "approx" not in lower:
            return f"Estimated (Research-Based): {clean}"
        return clean

    @staticmethod
    def _verify_source_url(candidate_url: str, retrieved_urls: Optional[List[str]]) -> tuple[str, str, List[str]]:
        warnings: List[str] = []
        clean = (candidate_url or "").strip()
        allowed_urls = set(retrieved_urls or [])

        if clean and clean.startswith(("http://", "https://")):
            domain = urlparse(clean).netloc.lower()
            is_grounded = clean in allowed_urls or any(
                urlparse(u).netloc.lower() == domain for u in allowed_urls
            )
            is_trusted = any(domain.endswith(d) or d in domain for d in TRUSTED_INTERNATIONAL_DOMAINS)

            if allowed_urls and not is_grounded:
                warnings.append(
                    f"AI-suggested URL '{clean}' was not in retrieved web snippets; replaced with grounded/unverified marker."
                )
                if retrieved_urls:
                    fallback_url = retrieved_urls[0]
                    fb_domain = urlparse(fallback_url).netloc.lower()
                    fb_trusted = any(fb_domain.endswith(d) or d in fb_domain for d in TRUSTED_INTERNATIONAL_DOMAINS)
                    return fallback_url, ("Verified" if fb_trusted else "Partially Verified"), warnings
                return "Not Verified - AI Research", "Pending Verification", warnings

            if not allowed_urls and not is_trusted:
                warnings.append("No live web search grounding available; source URL marked Pending Verification.")
                return "Not Verified - AI Research", "Pending Verification", warnings

            return clean, ("Verified" if is_trusted else "Partially Verified"), warnings

        if retrieved_urls:
            first_url = retrieved_urls[0]
            domain = urlparse(first_url).netloc.lower()
            is_trusted = any(domain.endswith(d) or d in domain for d in TRUSTED_INTERNATIONAL_DOMAINS)
            return first_url, ("Verified" if is_trusted else "Partially Verified"), warnings

        warnings.append("No verified external source URL retrieved; marked Pending Verification.")
        return "Not Verified - AI Research", "Pending Verification", warnings

    def validate(
        self,
        payload: InternationalIdeaPayload,
        target_country: str,
        retrieved_urls: Optional[List[str]] = None,
    ) -> InternationalValidationResult:
        errors: List[str] = []
        warnings: List[str] = []
        data = payload.model_dump()

        if not data.get("source_country"):
            data["source_country"] = target_country
        if not data.get("original_currency"):
            data["original_currency"] = COUNTRY_CURRENCIES.get(data["source_country"], "USD")

        for field_name in (
            "business_description",
            "source_city",
            "indian_market_potential",
            "indian_competitors",
            "required_changes_for_india",
            "suitable_indian_locations",
            "machinery_and_equipment",
            "raw_material",
            "employment",
            "skills_required",
        ):
            if not data.get(field_name):
                data[field_name] = UNVERIFIED_MARKER

        data["original_investment"] = self._ensure_estimate_label(data.get("original_investment", ""))
        data["investment_required_in_india"] = self._ensure_estimate_label(data.get("investment_required_in_india", ""))

        inv_india = data["investment_required_in_india"]
        if inv_india != UNVERIFIED_MARKER:
            low = inv_india.lower()
            if "₹" not in inv_india and "inr" not in low and "lakh" not in low and "crore" not in low:
                warnings.append("investment_required_in_india does not explicitly mention INR/₹.")

        if data["ai_implementation"] not in ALLOWED_BINARY_VALUES:
            errors.append(f"ai_implementation must be Yes/No, got {data['ai_implementation']}")
        if data["robots_used"] not in ALLOWED_BINARY_VALUES:
            errors.append(f"robots_used must be Yes/No, got {data['robots_used']}")

        verified_url, verification_status, url_warnings = self._verify_source_url(
            data.get("source_url", ""),
            retrieved_urls=retrieved_urls,
        )
        data["source_url"] = verified_url
        warnings.extend(url_warnings)

        try:
            date.fromisoformat(data.get("research_date", ""))
        except ValueError:
            data["research_date"] = date.today().isoformat()

        if len(data.get("business_description", "")) < 20:
            errors.append("business_description is too short to be actionable.")

        approval_status = "Approved" if len(errors) == 0 else "Pending"

        return InternationalValidationResult(
            is_valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            normalized_data=data,
            verification_status=verification_status,
            approval_status=approval_status,
        )
