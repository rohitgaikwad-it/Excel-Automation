"""AI Business Research Engine supporting Google Gemini and OpenAI APIs."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types as genai_types
from openai import OpenAI

from config.settings import PRIORITY_LOCATIONS, UNVERIFIED_MARKER, get_settings
from research.source_verification import SourceVerifier
from research.web_research import WebResearchBundle, WebResearcher
from validation.data_validator import DataValidator, ValidationResult
from validation.json_validator import BusinessResearchPayload, SourceAttributionItem, parse_and_validate_json

logger = logging.getLogger("business_matrix.ai_research")


class RateLimiter:
    """Thread-safe requests-per-minute rate limiter for AI API calls."""

    def __init__(self, rpm: int = 30) -> None:
        self.rpm = max(1, rpm)
        self._min_interval = 60.0 / float(self.rpm)
        self._lock = threading.Lock()
        self._last_call = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()


@dataclass
class ResearchOutcome:
    """Full output of researching a single business idea."""

    sr_no: str
    category: str
    subcategory: str
    provider: str
    model: str
    data: Dict[str, str]
    source_records: List[Dict[str, Any]] = field(default_factory=list)
    verification_status: str = "Pending Verification"
    validation_warnings: List[str] = field(default_factory=list)
    raw_json_response: str = ""


SYSTEM_INSTRUCTIONS = """You are an elite Senior Indian Industrial Economist, MSME Project Consultant, and Regulatory Compliance Researcher.
Your mission is to research a specific business idea for the Business Matrix platform in India.

STRICT ACCURACY & ANTI-HALLUCINATION RULES:
1. Research priority locations in order: India -> Maharashtra -> Pune -> Nashik -> Mumbai -> Other suitable Indian locations.
2. Financial figures (investment_required, capital_investment) MUST be realistic estimates in INR (₹ / Lakhs / Crores) and MUST explicitly state "Estimated (Research-Based)" vs any official norms.
3. NEVER invent or hallucinate government schemes, bank loan schemes, subsidies, or license names.
4. Only cite real, established Indian schemes (e.g., CGTMSE, SIDBI SMILE, PMEGP, Stand-Up India, Maharashtra PSI 2019/2024, iDEX, DRDO TDF, PLI schemes, etc.) when genuinely applicable to the subcategory.
5. If reliable, verifiable information for any field is unavailable, write exactly: "Information Not Verified".
6. For regulated sectors (Defence, Aerospace, Pharmaceuticals, Healthcare, Medical Devices, Chemicals, Explosives, Food/Dairy), explicitly identify applicable Indian regulatory authorities and licenses (e.g., DPIIT Industrial License under IDRA 1951, MHA Clearance, DGQA, CDSCO, FSSAI, MPCB CTE/CTO, AERB, PESO).
7. "ai_implementation" MUST be strictly "Yes" or "No".
8. "robots_used" MUST be strictly "Yes" or "No".
9. Return ONLY a valid JSON object matching the exact schema requested. No markdown prose outside the JSON object.
"""


def build_research_prompt(
    sr_no: str,
    category: str,
    subcategory: str,
    web_bundle: WebResearchBundle,
) -> str:
    """Construct the structured research prompt grounded with live web snippets."""
    web_context = web_bundle.to_prompt_context()
    priorities = " -> ".join(PRIORITY_LOCATIONS)

    return f"""Research the following business idea independently and thoroughly for India:

- Sr.No: {sr_no}
- Category: {category}
- Subcategory: {subcategory}
- Location Research Priority: {priorities}

LIVE WEB RESEARCH CONTEXT:
{web_context}

Return a single valid JSON object with EXACTLY these 20 keys (plus an optional "source_attributions" array):
{{
  "scale_of_business": "Micro / Small / Medium / Large (MSME classification as per Indian MSME Act)",
  "requirement_of_business": "1. Infrastructure ... 2. Machinery ... 3. Utilities ... 4. Approvals ... 5. Supply chain",
  "investment_required": "Estimated (Research-Based): Total investment range in INR (₹)",
  "capital_investment": "Estimated (Research-Based): Fixed Capital & Working Capital breakdown in INR (₹)",
  "source_of_finance": "Promoter equity, term loans, venture/angel/grant mix in INR/%",
  "bank_loan_facilities": "Verified applicable Indian bank loan schemes (e.g. SIDBI, CGTMSE, Mudra, SBI SME, EXIM Bank)",
  "government_policies": "Verified applicable Indian central and Maharashtra state policies",
  "government_funds": "Verified government funds applicable to this business",
  "financial_assistance": "Verified interest subvention, grants, or credit support schemes",
  "government_subsidies": "Verified central and Maharashtra PSI / MIDC subsidies",
  "documents_required": "Mandatory registrations, statutory licenses, MPCB CTE/CTO, and sector-specific regulatory approvals",
  "area": "Estimated land/shed area in sq. ft. with functional breakup",
  "location": "Suitable Indian hubs prioritizing Maharashtra (Pune, Nashik, Mumbai) and other relevant Indian industrial clusters",
  "machinery_and_equipment": "Specific industrial machinery, testing equipment, utilities",
  "raw_material_requirement": "Core raw materials, grades/standards, packaging, Indian supplier hubs",
  "employment": "Estimated workforce headcount with role-wise breakdown",
  "skills_required": "Specific technical, engineering, regulatory, and operational skills",
  "technology_required": "Relevant CAD/CAM/ERP/MES/IoT/testing software and industrial technologies",
  "ai_implementation": "Yes or No",
  "robots_used": "Yes or No",
  "source_attributions": [
    {{
      "information_field": "Government policies",
      "source_name": "Official portal or institution name",
      "source_url": "https://... (only real URLs from context or official Indian gov/bank domains, else empty string)",
      "is_estimate": false
    }}
  ]
}}

Remember:
- Use "{UNVERIFIED_MARKER}" for any field where reliable verified information cannot be determined.
- ai_implementation and robots_used MUST be strictly "Yes" or "No".
"""


class AIBusinessResearcher:
    """Orchestrates web research, Gemini/OpenAI calls, JSON validation, and source verification."""

    def __init__(
        self,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        enable_web_search: bool = True,
        rate_limiter: Optional[RateLimiter] = None,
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
        for m in (self.model, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash"):
            if m and m not in candidate_models:
                candidate_models.append(m)

        last_exc: Exception | None = None
        for idx, model_name in enumerate(candidate_models):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTIONS,
                        temperature=0.2,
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
                is_transient_or_deprecated = any(
                    tok in msg for tok in ("503", "unavailable", "high demand", "404", "not_found", "no longer available")
                )
                if idx < len(candidate_models) - 1 and is_transient_or_deprecated:
                    logger.warning(
                        "Gemini model '%s' unavailable (%s); trying fallback model '%s'.",
                        model_name,
                        exc,
                        candidate_models[idx + 1],
                    )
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
            temperature=0.2,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": SYSTEM_INSTRUCTIONS},
                {"role": "user", "content": prompt},
            ],
        )
        content = completion.choices[0].message.content
        if not content:
            raise RuntimeError("OpenAI API returned an empty response.")
        return content

    def research_business(self, sr_no: str, category: str, subcategory: str) -> ResearchOutcome:
        """Execute end-to-end research, JSON validation, domain checks, and source verification."""
        web_bundle = self.web_researcher.research(
            category=category,
            subcategory=subcategory,
            enabled=self.enable_web_search,
        )
        prompt = build_research_prompt(
            sr_no=sr_no,
            category=category,
            subcategory=subcategory,
            web_bundle=web_bundle,
        )

        self.rate_limiter.acquire()
        if self.provider == "gemini":
            raw_response = self._call_gemini(prompt)
        else:
            raw_response = self._call_openai(prompt)

        payload, ai_sources = parse_and_validate_json(raw_response)
        validation: ValidationResult = self.data_validator.validate_payload(
            category=category,
            subcategory=subcategory,
            payload=payload,
        )
        if not validation.is_valid:
            raise ValueError(f"Validation failed: {'; '.join(validation.errors)}")

        source_records = self.source_verifier.build_source_records(
            sr_no=sr_no,
            category=category,
            subcategory=subcategory,
            researched_data=validation.normalized_data,
            web_bundle=web_bundle,
            ai_sources=ai_sources,
        )
        overall_status = self.source_verifier.determine_overall_verification_status(source_records)

        return ResearchOutcome(
            sr_no=str(sr_no),
            category=category,
            subcategory=subcategory,
            provider=self.provider,
            model=self.model,
            data=validation.normalized_data,
            source_records=source_records,
            verification_status=overall_status,
            validation_warnings=validation.warnings,
            raw_json_response=raw_response,
        )
