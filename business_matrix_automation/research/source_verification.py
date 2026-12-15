"""Source verification and Research Sources sheet record builder."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List
from urllib.parse import urlparse

from config.settings import TRUSTED_INDIAN_DOMAINS, UNVERIFIED_MARKER
from research.web_research import WebResearchBundle
from validation.json_validator import SourceAttributionItem

ESTIMATE_FIELDS = {
    "Investment required",
    "Capital investment",
    "Area ",
    "Employment",
    "Machinery and equipment",
    "Raw material requirement",
}

OFFICIAL_BANK_DOMAINS = (
    "rbi.org.in",
    "sidbi.in",
    "sbi.co.in",
    "bankofbaroda.in",
    "eximbankindia.in",
    "nabard.org",
    "mudra.org.in",
    "cgtmse.in",
)

REPUTABLE_ORG_SUFFIXES = (".org.in", ".ac.in", ".edu.in", ".res.in", "ibef.org", "cii.in", "ficci.in")


def classify_url_verification(url: str, is_estimate: bool = False) -> str:
    """
    Classify verification status strictly:
    - AI-generated estimates are NEVER marked 'Verified'.
    - Official government (.gov.in / .nic.in) and official Indian bank/DFIs -> 'Verified'.
    - Reputable industry/academic URLs -> 'Partially Verified'.
    - Missing or unconfirmed URLs -> 'Pending Verification'.
    """
    if is_estimate:
        return "Pending Verification"

    clean_url = (url or "").strip()
    if not clean_url.startswith(("http://", "https://")):
        return "Pending Verification"

    domain = urlparse(clean_url).netloc.lower()
    if any(domain.endswith(d) or d in domain for d in TRUSTED_INDIAN_DOMAINS):
        return "Verified"
    if any(domain.endswith(d) or d in domain for d in OFFICIAL_BANK_DOMAINS):
        return "Verified"
    if any(domain.endswith(s) or s in domain for s in REPUTABLE_ORG_SUFFIXES):
        return "Partially Verified"
    return "Partially Verified"


class SourceVerifier:
    """Builds verified source attribution records for Excel and MySQL storage."""

    def build_source_records(
        self,
        sr_no: str,
        category: str,
        subcategory: str,
        researched_data: Dict[str, str],
        web_bundle: WebResearchBundle,
        ai_sources: List[SourceAttributionItem],
    ) -> List[Dict[str, Any]]:
        research_date = datetime.now().strftime("%Y-%m-%d")
        records: List[Dict[str, Any]] = []
        seen = set()

        # 1. Include grounded web snippets found during live research
        for snippet in web_bundle.snippets:
            status = classify_url_verification(snippet.url, is_estimate=False)
            key = (snippet.url, "Web Research Grounding")
            if key in seen:
                continue
            seen.add(key)
            records.append(
                {
                    "sr_no": str(sr_no),
                    "category": category,
                    "subcategory": subcategory,
                    "information_field": "Policies / Schemes / Industry Reference",
                    "source_name": snippet.title[:180] or snippet.domain,
                    "source_url": snippet.url,
                    "verification_status": status,
                    "research_date": research_date,
                }
            )

        # 2. Include AI-cited source attributions (validated for domain & estimate flag)
        for src in ai_sources:
            field_label = src.information_field.strip() or "General"
            is_est = src.is_estimate or (field_label in ESTIMATE_FIELDS)
            status = classify_url_verification(src.source_url, is_estimate=is_est)
            url_val = src.source_url.strip() or "AI Research Estimate (No Official URL)"
            key = (url_val, field_label)
            if key in seen:
                continue
            seen.add(key)
            records.append(
                {
                    "sr_no": str(sr_no),
                    "category": category,
                    "subcategory": subcategory,
                    "information_field": field_label,
                    "source_name": src.source_name.strip() or "AI Research Attribution",
                    "source_url": url_val,
                    "verification_status": status,
                    "research_date": research_date,
                }
            )

        # 3. Explicitly log financial estimate fields as Pending Verification (never falsely Verified)
        for estimate_key, label in (
            ("investment_required", "Investment required"),
            ("capital_investment", "Capital investment"),
        ):
            val = researched_data.get(estimate_key, UNVERIFIED_MARKER)
            if val != UNVERIFIED_MARKER:
                key = ("AI-Estimate-INR", label)
                if key not in seen:
                    seen.add(key)
                    records.append(
                        {
                            "sr_no": str(sr_no),
                            "category": category,
                            "subcategory": subcategory,
                            "information_field": label,
                            "source_name": "AI Research-Based Financial Estimate (INR)",
                            "source_url": "N/A - Research Estimate",
                            "verification_status": "Pending Verification",
                            "research_date": research_date,
                        }
                    )

        return records

    @staticmethod
    def determine_overall_verification_status(source_records: List[Dict[str, Any]]) -> str:
        """Compute row-level verification badge from its associated source records."""
        if not source_records:
            return "Pending Verification"
        statuses = {r.get("verification_status", "Pending Verification") for r in source_records}
        if "Verified" in statuses:
            # If there are also unverified estimates, overall row is Partially Verified unless all confirmed
            if "Pending Verification" in statuses:
                return "Partially Verified"
            return "Verified"
        if "Partially Verified" in statuses:
            return "Partially Verified"
        return "Pending Verification"
