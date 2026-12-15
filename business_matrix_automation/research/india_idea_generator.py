"""AI-powered India Business Idea & Taxonomy Discovery Engine.

Discovers new India-specific business opportunities, automatically identifies
Economic Sector, Category, and Subcategory, generates all 25 required business
matrix fields with Maharashtra focus (Pune, Nashik, Mumbai), validates against
anti-hallucination rules, and applies configurable approval logic.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types as genai_types
from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field, field_validator

from config.settings import PRIORITY_LOCATIONS, UNVERIFIED_MARKER, get_settings
from research.ai_research import RateLimiter
from research.source_verification import SourceVerifier
from research.web_research import WebResearchBundle, WebResearcher
from validation.data_validator import DataValidator
from validation.json_validator import BusinessResearchPayload, SourceAttributionItem, extract_json_text

logger = logging.getLogger("business_matrix.india_idea_generator")


class DiscoveredIndiaIdeaPayload(BaseModel):
    """Pydantic schema for AI-generated India business idea with taxonomy & 25 fields."""

    model_config = ConfigDict(extra="ignore")

    economic_sector: str = Field(default="Technology")
    category: str
    category_description: str = Field(default="")
    subcategory: str
    subcategory_description: str = Field(default="")
    business_name: str
    business_description: str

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
    area: str = Field(default="1,000 - 3,000 sq. ft. (Estimated)")
    location: str = Field(default=UNVERIFIED_MARKER)
    machinery_and_equipment: str = Field(default=UNVERIFIED_MARKER)
    raw_material_requirement: str = Field(default=UNVERIFIED_MARKER)
    employment: str = Field(default=UNVERIFIED_MARKER)
    skills_required: str = Field(default=UNVERIFIED_MARKER)
    technology_required: str = Field(default=UNVERIFIED_MARKER)
    ai_implementation: str = Field(default="No")
    robots_used: str = Field(default="No")
    source_attributions: List[SourceAttributionItem] = Field(default_factory=list)

    @field_validator(
        "economic_sector",
        "category",
        "category_description",
        "subcategory",
        "subcategory_description",
        "business_name",
        "business_description",
        "scale_of_business",
        "requirement_of_business",
        "investment_required",
        "capital_investment",
        "source_of_finance",
        "bank_loan_facilities",
        "government_policies",
        "government_funds",
        "financial_assistance",
        "government_subsidies",
        "documents_required",
        "area",
        "location",
        "machinery_and_equipment",
        "raw_material_requirement",
        "employment",
        "skills_required",
        "technology_required",
        "ai_implementation",
        "robots_used",
        mode="before",
    )
    @classmethod
    def coerce_string(cls, v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, list):
            items = [str(x).strip() for x in v if x is not None and str(x).strip()]
            return "\n".join(f"• {x}" if not x.startswith("•") else x for x in items)
        if isinstance(v, dict):
            return "\n".join(f"• {k}: {val}" for k, val in v.items() if val is not None)
        return str(v).strip()

    @field_validator("category", "subcategory", "business_name")
    @classmethod
    def require_non_empty(cls, v: str) -> str:
        if not v or v.lower() == UNVERIFIED_MARKER.lower():
            raise ValueError("Category, Subcategory, and Business Name must be non-empty.")
        return v[:250]

    @field_validator("business_description")
    @classmethod
    def validate_description(cls, v: str) -> str:
        if not v or len(v.strip()) < 20:
            raise ValueError("business_description must be at least 20 characters.")
        return v

    @field_validator("ai_implementation", "robots_used", mode="after")
    @classmethod
    def normalize_yes_no(cls, v: str) -> str:
        lowered = (v or "").strip().lower()
        if lowered in {"yes", "y", "true", "1"} or lowered.startswith("yes"):
            return "Yes"
        if lowered in {"no", "n", "false", "0"} or lowered.startswith("no"):
            return "No"
        raise ValueError(f"Field must be strictly 'Yes' or 'No', got '{v}'")

    def to_research_payload(self) -> BusinessResearchPayload:
        return BusinessResearchPayload(
            scale_of_business=self.scale_of_business or UNVERIFIED_MARKER,
            requirement_of_business=self.requirement_of_business or UNVERIFIED_MARKER,
            investment_required=self.investment_required or UNVERIFIED_MARKER,
            capital_investment=self.capital_investment or UNVERIFIED_MARKER,
            source_of_finance=self.source_of_finance or UNVERIFIED_MARKER,
            bank_loan_facilities=self.bank_loan_facilities or UNVERIFIED_MARKER,
            government_policies=self.government_policies or UNVERIFIED_MARKER,
            government_funds=self.government_funds or UNVERIFIED_MARKER,
            financial_assistance=self.financial_assistance or UNVERIFIED_MARKER,
            government_subsidies=self.government_subsidies or UNVERIFIED_MARKER,
            documents_required=self.documents_required or UNVERIFIED_MARKER,
            area=self.area or UNVERIFIED_MARKER,
            location=self.location or UNVERIFIED_MARKER,
            machinery_and_equipment=self.machinery_and_equipment or UNVERIFIED_MARKER,
            raw_material_requirement=self.raw_material_requirement or UNVERIFIED_MARKER,
            employment=self.employment or UNVERIFIED_MARKER,
            skills_required=self.skills_required or UNVERIFIED_MARKER,
            technology_required=self.technology_required or UNVERIFIED_MARKER,
            ai_implementation=self.ai_implementation,
            robots_used=self.robots_used,
        )


@dataclass
class GeneratedIndiaIdea:
    """Validated AI-generated India business idea ready for persistence."""

    data: Dict[str, str]
    category_description: str
    subcategory_description: str
    source_records: List[Dict[str, Any]]
    verification_status: str
    approval_status: str
    warnings: List[str] = field(default_factory=list)
    provider: str = "gemini"
    model: str = ""


DISCOVERY_SYSTEM_INSTRUCTIONS = """You are an elite Senior Indian Industrial Economist, MSME Project Consultant, and Startup Opportunity Researcher.
Your mission is to discover high-potential, realistic, India-specific business ideas, accurately classify their Economic Sector, Category, and Subcategory, and output structured 25-field feasibility intelligence.

STRICT ACCURACY & ANTI-HALLUCINATION RULES:
1. Prioritize Maharashtra industrial hubs (Pune, Nashik, Mumbai, Aurangabad/Chhatrapati Sambhajinagar, Nagpur) alongside other suitable Indian clusters.
2. Financial figures (investment_required, capital_investment) MUST be realistic INR (₹ / Lakhs / Crores) estimates prefixed with "Estimated (Research-Based): ".
3. NEVER invent or hallucinate government schemes, subsidies, loan schemes, or URLs.
4. Only cite real, established Indian schemes (e.g., CGTMSE, SIDBI SMILE, PMEGP, Stand-Up India, Maharashtra PSI 2019/2024, MIDC, PM-KUSUM, PLI schemes, National Green Hydrogen Mission) when genuinely applicable.
5. If reliable verified information for a field cannot be determined, write exactly: "Information Not Verified".
6. "ai_implementation" and "robots_used" MUST be strictly "Yes" or "No".
7. Return ONLY valid JSON matching the exact schema requested.
"""


def build_discovery_prompt(
    category_hint: str,
    count: int,
    web_bundle: WebResearchBundle,
    existing_categories: Optional[List[str]] = None,
    existing_titles: Optional[List[str]] = None,
    sector_hint: str = "",
) -> str:
    known_cats = ", ".join((existing_categories or [])[:35]) or "Food & Beverage, Healthcare, IT & Technology, Agriculture, Manufacturing"
    avoid_titles = "\n".join(f"- {t}" for t in (existing_titles or [])[:30]) or "None yet."
    if category_hint and category_hint.lower() not in {"all", "auto-discover"}:
        cat_directive = (
            f"Focus strictly on Category '{category_hint}'"
            + (f" under Economic Sector '{sector_hint}'." if sector_hint and sector_hint != "All" else ".")
            + " Identify or create relevant Subcategories under this Category."
        )
    else:
        cat_directive = (
            "Discover emerging high-growth categories and subcategories (e.g. Green Technology, Space Technology, "
            "Drone Services, Electric Mobility, Waste Recycling Technology, AI & Generative AI, Precision AgriTech) "
            "or underserved niches complementing existing categories."
        )

    return f"""Discover and generate {count} distinct, commercially viable India-specific business idea(s).
{cat_directive}

EXISTING CATEGORIES IN DATABASE (reuse exact name if matching, or propose a genuinely new category if distinct):
{known_cats}

EXISTING BUSINESS IDEAS TO AVOID DUPLICATING:
{avoid_titles}

LOCATION RESEARCH PRIORITY: {" -> ".join(PRIORITY_LOCATIONS)}

LIVE WEB RESEARCH CONTEXT:
{web_bundle.to_prompt_context()}

Return a single JSON object with key "ideas" containing an array of EXACTLY {count} object(s). Each object MUST contain:
{{
  "ideas": [
    {{
      "economic_sector": "High-level economic sector (e.g., Clean Energy & Sustainability, Technology, AgriTech & Food Systems, Healthcare & Life Sciences, Advanced Manufacturing & Robotics)",
      "category": "Business Category name (e.g., Green Technology, IT & Technology, Drone Services)",
      "category_description": "Concise 1-2 sentence description of this category",
      "subcategory": "Specific Subcategory under this category (e.g., Solar Technology, Green Hydrogen, Generative AI)",
      "subcategory_description": "Concise 1 sentence description of this subcategory",
      "business_name": "Clear, specific business idea / venture name",
      "business_description": "3-4 sentence explanation of the business model, target customers in India, and value proposition",
      "scale_of_business": "Micro / Small / Medium (MSME classification)",
      "requirement_of_business": "1. Space/Infrastructure 2. Core Machinery 3. Utilities 4. Approvals 5. Distribution",
      "investment_required": "Estimated (Research-Based): Total INR range (₹ Lakhs/Crores)",
      "capital_investment": "Estimated (Research-Based): Fixed Capital & Working Capital split in INR (₹)",
      "source_of_finance": "Promoter equity + bank term loan / NBFC / SIDBI mix",
      "bank_loan_facilities": "Applicable verified Indian loan facilities (e.g. CGTMSE, Mudra, SIDBI, SBI SME)",
      "government_policies": "Applicable central & Maharashtra policies",
      "government_funds": "Applicable verified government funds/missions",
      "financial_assistance": "Interest subvention, credit guarantees, or grants",
      "government_subsidies": "Verified central or Maharashtra PSI / MIDC subsidies",
      "documents_required": "Udyam Registration, GST, PAN, MPCB CTE/CTO, DPR, sector licenses",
      "area": "Estimated sq. ft. facility requirement",
      "location": "Suitable Indian hubs including Maharashtra (Pune, Nashik, Mumbai) and relevant clusters",
      "machinery_and_equipment": "Specific industrial/operational machinery and testing equipment",
      "raw_material_requirement": "Key raw materials, components, or software inputs and Indian sourcing hubs",
      "employment": "Estimated workforce headcount and key roles",
      "skills_required": "Technical, regulatory, and operational skills required",
      "technology_required": "Key software, automation, ERP, or engineering technologies",
      "ai_implementation": "Yes or No",
      "robots_used": "Yes or No",
      "source_attributions": [
        {{
          "information_field": "Government policies",
          "source_name": "Official portal name",
          "source_url": "Real URL from LIVE WEB RESEARCH CONTEXT or official .gov.in portal, else empty string",
          "is_estimate": false
        }}
      ]
    }}
  ]
}}
"""


def parse_discovered_ideas_json(raw_response: str | Dict[str, Any] | List[Any]) -> List[DiscoveredIndiaIdeaPayload]:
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
        raise ValueError("No business ideas found in AI response.")

    alias_map = {
        "business_requirements": "requirement_of_business",
        "suitable_location": "location",
        "raw_material_requirements": "raw_material_requirement",
        "employment_opportunities": "employment",
        "ai_implementation_(yes/no)": "ai_implementation",
        "robots_used_(yes/no)": "robots_used",
    }
    payloads: List[DiscoveredIndiaIdeaPayload] = []
    for item in raw_items:
        norm = {}
        for k, v in item.items():
            nk = str(k).strip().lower().replace(" ", "_").replace("-", "_")
            nk = alias_map.get(nk, nk)
            norm[nk] = v
        payloads.append(DiscoveredIndiaIdeaPayload.model_validate(norm))
    return payloads


class IndiaIdeaGenerator:
    """Generates and validates new India business ideas, categories, and subcategories."""

    def __init__(
        self,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        enable_web_search: bool = True,
        rate_limiter: Optional[RateLimiter] = None,
        auto_approve_verified: Optional[bool] = None,
    ) -> None:
        settings = get_settings()
        self.provider = (provider or settings.default_ai_provider or "gemini").strip().lower()
        if self.provider not in {"gemini", "openai"}:
            raise ValueError(f"Unsupported AI provider '{self.provider}'. Choose 'gemini' or 'openai'.")
        if model:
            self.model = model.strip()
        elif self.provider == "gemini":
            self.model = settings.gemini_model
        else:
            self.model = settings.openai_model

        self.enable_web_search = enable_web_search
        self.rate_limiter = rate_limiter or RateLimiter(rpm=settings.api_rate_limit_rpm)
        self.auto_approve_verified = (
            settings.auto_approve_verified if auto_approve_verified is None else auto_approve_verified
        )
        self.web_researcher = WebResearcher()
        self.source_verifier = SourceVerifier()
        self.data_validator = DataValidator()

    def _call_gemini(self, prompt: str) -> str:
        settings = get_settings()
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured in environment/.env.")

        client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=genai_types.HttpOptions(timeout=60000),
        )
        candidate_models: List[str] = []
        for m in (self.model, "gemini-2.5-flash", "gemini-2.0-flash"):
            if m and m not in candidate_models:
                candidate_models.append(m)

        last_exc: Exception | None = None
        for idx, model_name in enumerate(candidate_models):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=DISCOVERY_SYSTEM_INSTRUCTIONS,
                        temperature=0.3,
                        response_mime_type="application/json",
                    ),
                )
                text = getattr(response, "text", None)
                if not text:
                    raise RuntimeError(f"Gemini API ({model_name}) returned an empty response.")
                self.model = model_name
                return text
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                if idx < len(candidate_models) - 1 and any(
                    tok in msg for tok in ("503", "unavailable", "high demand", "404", "not_found", "no longer available")
                ):
                    logger.warning("Gemini model '%s' unavailable (%s); trying fallback.", model_name, exc)
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def _call_openai(self, prompt: str) -> str:
        settings = get_settings()
        if not settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured in environment/.env.")

        client = OpenAI(api_key=settings.openai_api_key)
        completion = client.chat.completions.create(
            model=self.model,
            temperature=0.3,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": DISCOVERY_SYSTEM_INSTRUCTIONS},
                {"role": "user", "content": prompt},
            ],
        )
        content = completion.choices[0].message.content
        if not content:
            raise RuntimeError("OpenAI API returned an empty response.")
        return content

    def generate_ideas(
        self,
        category_hint: str = "Auto-Discover",
        sector_hint: str = "",
        count: int = 1,
        existing_categories: Optional[List[str]] = None,
        existing_titles: Optional[List[str]] = None,
    ) -> List[GeneratedIndiaIdea]:
        """Run web grounding, AI generation, schema & anti-hallucination validation."""
        topic_cat = "Emerging MSME India Technology & Green Business" if category_hint in {"", "All", "Auto-Discover"} else category_hint
        web_bundle = self.web_researcher.research(
            category=topic_cat,
            subcategory=sector_hint or "India MSME schemes Maharashtra",
            enabled=self.enable_web_search,
        )
        prompt = build_discovery_prompt(
            category_hint=category_hint,
            sector_hint=sector_hint,
            count=max(1, min(5, count)),
            web_bundle=web_bundle,
            existing_categories=existing_categories,
            existing_titles=existing_titles,
        )

        self.rate_limiter.acquire()
        if self.provider == "gemini":
            raw_response = self._call_gemini(prompt)
        else:
            raw_response = self._call_openai(prompt)

        return self.validate_raw_response(raw_response, web_bundle=web_bundle)

    def validate_raw_response(
        self,
        raw_response: str | Dict[str, Any] | List[Any],
        web_bundle: Optional[WebResearchBundle] = None,
    ) -> List[GeneratedIndiaIdea]:
        """Parse and validate AI JSON response using configurable approval rules."""
        payloads = parse_discovered_ideas_json(raw_response)
        results: List[GeneratedIndiaIdea] = []

        for item in payloads:
            bundle = web_bundle or WebResearchBundle(category=item.category, subcategory=item.subcategory, snippets=[])
            res_payload = item.to_research_payload()
            val = self.data_validator.validate_payload(
                category=item.category,
                subcategory=item.subcategory,
                payload=res_payload,
            )
            if not val.is_valid:
                raise ValueError(f"Invalid record for '{item.business_name}': {'; '.join(val.errors)}")

            source_records = self.source_verifier.build_source_records(
                sr_no="AUTO",
                category=item.category,
                subcategory=item.subcategory,
                researched_data=val.normalized_data,
                web_bundle=bundle,
                ai_sources=item.source_attributions,
            )
            verification_status = self.source_verifier.determine_overall_verification_status(source_records)
            unverified_count = sum(1 for v in val.normalized_data.values() if v == UNVERIFIED_MARKER)

            # Configurable Approval System:
            # Verified/Partially Verified with sufficient data -> Approved if auto_approve_verified, else Pending
            # High unverified ratio or Pending Verification -> Pending
            if self.auto_approve_verified and verification_status in {"Verified", "Partially Verified"} and unverified_count <= 6:
                approval_status = "Approved"
            elif self.auto_approve_verified and unverified_count <= 4 and len(val.warnings) <= 2:
                approval_status = "Approved"
            else:
                approval_status = "Pending"

            merged_data: Dict[str, str] = {
                "economic_sector": item.economic_sector,
                "category": item.category,
                "subcategory": item.subcategory,
                "business_name": item.business_name,
                "business_description": item.business_description,
                **val.normalized_data,
            }
            results.append(
                GeneratedIndiaIdea(
                    data=merged_data,
                    category_description=item.category_description,
                    subcategory_description=item.subcategory_description,
                    source_records=source_records,
                    verification_status=verification_status,
                    approval_status=approval_status,
                    warnings=val.warnings,
                    provider=self.provider,
                    model=self.model,
                )
            )
        return results
