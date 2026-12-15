"""AI International Business Research Engine supporting Gemini and OpenAI."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional

from google import genai
from google.genai import types as genai_types
from openai import OpenAI

from config.international_settings import COUNTRY_CURRENCIES
from config.settings import UNVERIFIED_MARKER, get_settings
from research.ai_research import RateLimiter
from research.international_web_research import InternationalWebBundle, InternationalWebResearcher
from validation.international_validator import (
    InternationalDataValidator,
    InternationalValidationResult,
    parse_international_ideas_json,
)

logger = logging.getLogger("business_matrix.international_research")


INTERNATIONAL_SYSTEM_INSTRUCTIONS = """You are an elite Global Venture Analyst, International Business Strategist, and Indian Market Entry Consultant.
Your mission is to research innovative, proven, and scalable business ideas from countries OUTSIDE India and evaluate their adaptation potential in India.

STRICT ACCURACY & ANTI-HALLUCINATION RULES:
1. Discover real, commercially viable international business models, startups, or modern SMB concepts operating in the specified country.
2. Focus on opportunities NOT yet widely available or still emerging in India.
3. NEVER invent fake URLs, fake statistics, or pretend estimates are official facts.
4. For "source_url", ONLY use a real URL explicitly present in the LIVE WEB RESEARCH CONTEXT below; if none is applicable, return "" (empty string).
5. Prefix all estimated financial figures ("original_investment" and "investment_required_in_india") with "Estimated (Research-Based): ".
6. Provide realistic "investment_required_in_india" in INR (₹ / Lakhs / Crores) tailored to Indian operating costs.
7. "india_adaptation_possibility" MUST be one of: "High", "Medium", or "Low".
8. "ai_implementation" MUST be strictly "Yes" or "No".
9. "robots_used" MUST be strictly "Yes" or "No".
10. Return ONLY valid JSON matching the exact schema requested. No markdown prose outside JSON.
"""


def build_international_research_prompt(
    country: str,
    count: int,
    web_bundle: InternationalWebBundle,
    category: str = "",
    existing_business_names: Optional[List[str]] = None,
) -> str:
    """Build structured prompt for international discovery + India adaptation analysis."""
    currency = COUNTRY_CURRENCIES.get(country, "USD")
    cat_instruction = (
        f"Focus on Category: '{category}'."
        if category and category.lower() not in {"all", "auto-discover"}
        else "Discover diverse high-potential Economic Sectors, Categories, and Subcategories."
    )
    country_instruction = (
        "an innovative country outside India (e.g., Netherlands, Israel, Switzerland, Sweden, Taiwan, Brazil)"
        if country.lower() in {"other", "other countries"}
        else country
    )
    avoid_list = (existing_business_names or [])[:40]
    avoid_block = "\n".join(f"- {name}" for name in avoid_list) if avoid_list else "None yet."

    return f"""Research and generate {count} distinct, high-potential international business idea(s) originating from {country_instruction}.
{cat_instruction}

ALREADY RECORDED IDEAS (DO NOT DUPLICATE OR PARAPHRASE THESE):
{avoid_block}

LIVE WEB RESEARCH CONTEXT:
{web_bundle.to_prompt_context()}

Return a single JSON object with key "ideas" containing an array of EXACTLY {count} item(s). Each item MUST contain these exact keys:
{{
  "ideas": [
    {{
      "business_name": "Clear, specific business model / startup concept name",
      "economic_sector": "e.g. Technology, Healthcare & Life Sciences, Clean Energy & Sustainability, AgriTech & Food Systems, etc.",
      "category": "Specific business category (e.g. Artificial Intelligence, Smart Cold-Chain, Circular Packaging)",
      "subcategory": "Specific subcategory (e.g. AI Healthcare, Automated Micro-Fulfillment)",
      "business_type": "e.g. B2B SaaS, Hardware + SaaS, D2C Subscription, Franchise Model, Robotics-as-a-Service",
      "business_description": "Detailed 3-5 sentence explanation of the foreign business model, revenue model, and why it succeeds abroad",
      "source_country": "{country if country.lower() not in {'other', 'other countries'} else 'Country Name'}",
      "source_city": "Primary origin city/hub in that country",
      "original_investment": "Estimated (Research-Based): Initial setup/seed capital in original currency",
      "original_currency": "{currency}",
      "investment_required_in_india": "Estimated (Research-Based): Investment range in INR (₹ Lakhs/Crores)",
      "indian_market_potential": "Detailed evaluation of Indian demand, target customers, and TAM/growth drivers",
      "indian_competitors": "Real existing Indian players if any, or 'Very limited / Early-stage gap in India'",
      "india_adaptation_possibility": "High | Medium | Low",
      "required_changes_for_india": "Pricing localization, regulatory compliance, supply chain, language, or infrastructure adaptations needed",
      "suitable_indian_locations": "Specific Indian cities/clusters (e.g. Bengaluru, Pune, Mumbai, Hyderabad, Delhi NCR, Chennai, Ahmedabad)",
      "machinery_and_equipment": "Key equipment, sensors, servers, or hardware needed",
      "raw_material": "Key inputs, components, datasets, or consumables required (or 'Software/Cloud Infrastructure' if digital)",
      "employment": "Estimated team size and key roles",
      "skills_required": "Technical, domain, regulatory, and operational skills required",
      "ai_implementation": "Yes or No",
      "robots_used": "Yes or No",
      "source_url": "ONLY a real URL from LIVE WEB RESEARCH CONTEXT above, otherwise empty string \"\"",
      "research_date": "{date.today().isoformat()}"
    }}
  ]
}}
"""


@dataclass
class ResearchedInternationalIdea:
    """Validated international business idea ready for MySQL persistence."""

    data: Dict[str, str]
    verification_status: str
    approval_status: str
    warnings: List[str] = field(default_factory=list)
    provider: str = "gemini"
    model: str = ""


class InternationalAIResearcher:
    """Orchestrates live web grounding, Gemini/OpenAI discovery, and validation."""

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
        self.web_researcher = InternationalWebResearcher()
        self.validator = InternationalDataValidator()

    def _call_gemini(self, prompt: str) -> str:
        settings = get_settings()
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured in environment/.env.")

        client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=genai_types.HttpOptions(timeout=90000),
        )
        candidate_models: List[str] = []
        for m in (self.model, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash"):
            if m and m not in candidate_models:
                candidate_models.append(m)

        last_exc: Exception | None = None
        for idx, model_name in enumerate(candidate_models):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=INTERNATIONAL_SYSTEM_INSTRUCTIONS,
                        temperature=0.35,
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
                        "Gemini model '%s' unavailable (%s); trying fallback '%s'.",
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
            temperature=0.35,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": INTERNATIONAL_SYSTEM_INSTRUCTIONS},
                {"role": "user", "content": prompt},
            ],
        )
        content = completion.choices[0].message.content
        if not content:
            raise RuntimeError("OpenAI API returned an empty response.")
        return content

    def research_country_ideas(
        self,
        country: str,
        count: int = 1,
        category: str = "",
        existing_business_names: Optional[List[str]] = None,
    ) -> List[ResearchedInternationalIdea]:
        """Discover, research, and validate `count` international business ideas for a country."""
        web_bundle = self.web_researcher.research(
            country=country,
            category=category,
            enabled=self.enable_web_search,
        )
        prompt = build_international_research_prompt(
            country=country,
            count=max(1, min(count, 5)),
            web_bundle=web_bundle,
            category=category,
            existing_business_names=existing_business_names,
        )

        self.rate_limiter.acquire()
        if self.provider == "gemini":
            raw_response = self._call_gemini(prompt)
        else:
            raw_response = self._call_openai(prompt)

        payloads = parse_international_ideas_json(raw_response)
        results: List[ResearchedInternationalIdea] = []
        for payload in payloads:
            validation: InternationalValidationResult = self.validator.validate(
                payload=payload,
                target_country=country,
                retrieved_urls=web_bundle.retrieved_urls,
            )
            if not validation.is_valid:
                logger.warning(
                    "Validation rejected idea '%s': %s",
                    payload.business_name,
                    "; ".join(validation.errors),
                )
                continue
            results.append(
                ResearchedInternationalIdea(
                    data=validation.normalized_data,
                    verification_status=validation.verification_status,
                    approval_status=validation.approval_status,
                    warnings=validation.warnings,
                    provider=self.provider,
                    model=self.model,
                )
            )

        if not results:
            raise ValueError("AI returned no valid international business ideas after validation.")
        return results
