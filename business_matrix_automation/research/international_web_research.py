"""Live web grounding for Outside India business research, reusing WebResearcher."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List
from urllib.parse import urlparse

from config.international_settings import TRUSTED_INTERNATIONAL_DOMAINS
from config.settings import get_settings
from research.web_research import WebResearcher, WebSourceSnippet

logger = logging.getLogger("business_matrix.international_web_research")


@dataclass
class InternationalWebBundle:
    """Aggregated web snippets retrieved for an international country/category query."""

    country: str
    category: str
    snippets: List[WebSourceSnippet] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def retrieved_urls(self) -> List[str]:
        return [s.url for s in self.snippets if s.url]

    def to_prompt_context(self, max_items: int = 10) -> str:
        if not self.snippets:
            return (
                "No live web search snippets were retrieved. "
                "Do NOT invent or guess any Source URL; leave source_url as an empty string \"\" "
                "and clearly mark financial figures as Estimated (Research-Based)."
            )
        lines: List[str] = []
        ordered = sorted(self.snippets, key=lambda s: (not s.is_official, s.title))
        for idx, item in enumerate(ordered[:max_items], start=1):
            badge = "[REPUTABLE/OFFICIAL]" if item.is_official else "[WEB SOURCE]"
            lines.append(
                f"{idx}. {badge} {item.title}\n"
                f"   URL: {item.url}\n"
                f"   Summary: {item.snippet[:400]}"
            )
        return "\n".join(lines)


class InternationalWebResearcher:
    """Queries Tavily, Serper, or DuckDuckGo via the existing WebResearcher for global business models."""

    def __init__(self, timeout: int = 5) -> None:
        self._web = WebResearcher(timeout=timeout)

    @staticmethod
    def _is_trusted_intl(url: str) -> bool:
        domain = urlparse(url).netloc.lower()
        return any(domain.endswith(d) or d in domain for d in TRUSTED_INTERNATIONAL_DOMAINS)

    def _build_queries(self, country: str, category: str = "", topic: str = "") -> List[str]:
        country_term = "Europe Asia North America" if country.lower() in {"other", "other countries"} else country
        cat_part = category.strip() if category and category.lower() != "auto-discover" else "innovative profitable startup business model"
        topic_part = topic.strip()
        queries = [
            f"{topic_part or cat_part} successful startup business model {country_term} 2025 2026".strip(),
            f"{topic_part or cat_part} market opportunity India adaptation {country_term}".strip(),
        ]
        return queries

    def research(
        self,
        country: str,
        category: str = "",
        topic: str = "",
        enabled: bool = True,
    ) -> InternationalWebBundle:
        bundle = InternationalWebBundle(country=country, category=category)
        if not enabled:
            return bundle

        settings = get_settings()
        queries = self._build_queries(country=country, category=category, topic=topic)
        seen_urls = set()

        for query in queries:
            try:
                if settings.tavily_api_key:
                    items = self._web._search_tavily(query, settings.tavily_api_key, max_results=4)
                elif settings.serper_api_key:
                    items = self._web._search_serper(query, settings.serper_api_key, max_results=4)
                else:
                    items = self._web._search_duckduckgo_html(query, max_results=4)

                for item in items:
                    if item.url and item.url not in seen_urls:
                        seen_urls.add(item.url)
                        item.is_official = self._is_trusted_intl(item.url)
                        bundle.snippets.append(item)
            except Exception as exc:
                msg = f"International web search warning for '{query[:60]}': {exc}"
                logger.warning(msg)
                bundle.errors.append(msg)

        return bundle
