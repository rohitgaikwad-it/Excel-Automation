"""Configuration, column contracts, and country definitions for Outside India Business Ideas."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Dict, Tuple

from config.settings import BASE_DIR, UNVERIFIED_MARKER

# Target countries for Outside India Business Ideas research
INTERNATIONAL_COUNTRIES: Tuple[str, ...] = (
    "USA",
    "UK",
    "Germany",
    "Japan",
    "China",
    "South Korea",
    "Singapore",
    "Australia",
    "Canada",
    "UAE",
    "France",
    "Other",
)

# Exact 25 Excel columns required for Outside India Business Ideas export
INTERNATIONAL_EXCEL_COLUMNS: Tuple[str, ...] = (
    "Sr.No",
    "Business Name",
    "Economic Sector",
    "Category",
    "Subcategory",
    "Business Type",
    "Business Description",
    "Source Country",
    "Source City",
    "Original Investment",
    "Original Currency",
    "Investment Required in India",
    "Indian Market Potential",
    "Indian Competitors",
    "India Adaptation Possibility",
    "Required Changes for India",
    "Suitable Indian Locations",
    "Machinery and Equipment",
    "Raw Material",
    "Employment",
    "Skills Required",
    "AI Implementation (Yes/No)",
    "Robots Used (Yes/No)",
    "Source URL",
    "Research Date",
)

# Mapping from DB/JSON snake_case field -> Excel column header
INTERNATIONAL_FIELD_TO_EXCEL_HEADER: Dict[str, str] = {
    "sr_no": "Sr.No",
    "business_name": "Business Name",
    "economic_sector": "Economic Sector",
    "category": "Category",
    "subcategory": "Subcategory",
    "business_type": "Business Type",
    "business_description": "Business Description",
    "source_country": "Source Country",
    "source_city": "Source City",
    "original_investment": "Original Investment",
    "original_currency": "Original Currency",
    "investment_required_in_india": "Investment Required in India",
    "indian_market_potential": "Indian Market Potential",
    "indian_competitors": "Indian Competitors",
    "india_adaptation_possibility": "India Adaptation Possibility",
    "required_changes_for_india": "Required Changes for India",
    "suitable_indian_locations": "Suitable Indian Locations",
    "machinery_and_equipment": "Machinery and Equipment",
    "raw_material": "Raw Material",
    "employment": "Employment",
    "skills_required": "Skills Required",
    "ai_implementation": "AI Implementation (Yes/No)",
    "robots_used": "Robots Used (Yes/No)",
    "source_url": "Source URL",
    "research_date": "Research Date",
}

DEFAULT_ECONOMIC_SECTORS: Tuple[Tuple[str, str], ...] = (
    ("Technology", "Artificial intelligence, software, SaaS, cloud, cybersecurity, and digital platforms"),
    ("Healthcare & Life Sciences", "Medical devices, digital health, biotech, diagnostics, and eldercare"),
    ("Clean Energy & Sustainability", "Renewables, battery storage, circular economy, water tech, and carbon management"),
    ("Advanced Manufacturing & Robotics", "Industrial automation, 3D printing, precision engineering, and smart factories"),
    ("AgriTech & Food Systems", "Precision farming, vertical farming, alternative proteins, and food processing"),
    ("FinTech & Business Services", "Digital payments, regtech, wealth tech, B2B compliance, and embedded finance"),
    ("E-Commerce & Retail Tech", "Omnichannel commerce, D2C brands, smart vending, and retail automation"),
    ("Logistics & Mobility", "Autonomous delivery, EV infrastructure, cold chain, and supply chain tech"),
    ("Education & EdTech", "AI tutoring, vocational skilling, simulation training, and lifelong learning"),
    ("Consumer Services & Lifestyle", "Wellness, pet tech, hospitality innovations, and subscription services"),
    ("Construction & PropTech", "Modular construction, green building materials, smart real estate, and facility tech"),
    ("Media & Creative Economy", "Creator tools, immersive AR/VR, gaming, and digital media production"),
)

COUNTRY_CURRENCIES: Dict[str, str] = {
    "USA": "USD",
    "UK": "GBP",
    "Germany": "EUR",
    "Japan": "JPY",
    "China": "CNY",
    "South Korea": "KRW",
    "Singapore": "SGD",
    "Australia": "AUD",
    "Canada": "CAD",
    "UAE": "AED",
    "France": "EUR",
    "Other": "USD",
}

DEFAULT_INTERNATIONAL_EXCEL_PATH: Path = Path(
    os.getenv(
        "INTERNATIONAL_EXCEL_PATH",
        str(BASE_DIR / "output" / "outside_india_business_ideas.xlsx"),
    )
)

DEFAULT_INTERNATIONAL_CHECKPOINT_PATH: Path = BASE_DIR / "logs" / "international_checkpoint.json"

TRUSTED_INTERNATIONAL_DOMAINS: Tuple[str, ...] = (
    ".gov",
    ".gov.uk",
    ".gov.sg",
    ".gov.au",
    ".gc.ca",
    ".europa.eu",
    ".edu",
    ".ac.uk",
    "oecd.org",
    "worldbank.org",
    "weforum.org",
    "wipo.int",
    "sba.gov",
    "jetro.go.jp",
    "gtai.de",
    "enterprisesg.gov.sg",
    "ibef.org",
    "startupindia.gov.in",
    "dpiit.gov.in",
    "investindia.gov.in",
    "niti.gov.in",
    "techcrunch.com",
    "crunchbase.com",
    "bloomberg.com",
    "reuters.com",
    "forbes.com",
    "ft.com",
)


def normalize_taxonomy_name(value: object) -> str:
    """Normalize sector/category/subcategory/business names for deterministic duplicate checks."""
    if value is None:
        return ""
    text = str(value).strip().lower()
    text = text.replace("&", " and ").replace("/", " ").replace("-", " ")
    return " ".join(text.split())


def compute_international_fingerprint(
    business_name: str,
    source_country: str,
    subcategory: str = "",
) -> str:
    """Compute a deterministic SHA-256 hash to prevent duplicate international business ideas."""
    norm_name = normalize_taxonomy_name(business_name)
    norm_country = normalize_taxonomy_name(source_country)
    norm_sub = normalize_taxonomy_name(subcategory)
    payload = f"{norm_name}||{norm_country}||{norm_sub}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


__all__ = [
    "COUNTRY_CURRENCIES",
    "DEFAULT_ECONOMIC_SECTORS",
    "DEFAULT_INTERNATIONAL_CHECKPOINT_PATH",
    "DEFAULT_INTERNATIONAL_EXCEL_PATH",
    "INTERNATIONAL_COUNTRIES",
    "INTERNATIONAL_EXCEL_COLUMNS",
    "INTERNATIONAL_FIELD_TO_EXCEL_HEADER",
    "TRUSTED_INTERNATIONAL_DOMAINS",
    "UNVERIFIED_MARKER",
    "compute_international_fingerprint",
    "normalize_taxonomy_name",
]
