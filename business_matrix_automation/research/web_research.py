"""Live web research collector targeting official Indian government, bank, and industry sources."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import quote_plus, urlparse

import requests
from bs4 import BeautifulSoup

from config.settings import TRUSTED_INDIAN_DOMAINS, get_settings

logger = logging.getLogger("business_matrix.web_research")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}


@dataclass
class WebSourceSnippet:
    """Single retrieved web search result with domain classification."""

    title: str
    url: str
    snippet: str
    query: str
    domain: str = ""
    is_official: bool = False

    def __post_init__(self) -> None:
        if not self.domain and self.url:
            self.domain = urlparse(self.url).netloc.lower()
        self.is_official = any(
            self.domain.endswith(trusted) or trusted in self.domain
            for trusted in TRUSTED_INDIAN_DOMAINS
        )


@dataclass
class WebResearchBundle:
    """Aggregated web research evidence for a single business idea."""

    category: str
    subcategory: str
    snippets: List[WebSourceSnippet] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def to_prompt_context(self, max_items: int = 12) -> str:
        if not self.snippets:
            return (
                "No live web search snippets were retrieved. "
                "Only state verified well-established Indian government policies/schemes you are certain exist; "
                "otherwise write 'Information Not Verified'."
            )
        lines: List[str] = []
        # Prioritize official sources first
        ordered = sorted(self.snippets, key=lambda s: (not s.is_official, s.title))
        for idx, item in enumerate(ordered[:max_items], start=1):
            badge = "[OFFICIAL SOURCE]" if item.is_official else "[WEB SOURCE]"
            lines.append(
                f"{idx}. {badge} {item.title}\n"
                f"   URL: {item.url}\n"
                f"   Summary: {item.snippet[:450]}"
            )
        return "\n".join(lines)


class WebResearcher:
    """Queries Tavily, Serper, or DuckDuckGo to ground AI research in real Indian sources."""

    def __init__(self, timeout: int = 5) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    def _build_queries(self, category: str, subcategory: str) -> List[str]:
        base = f"{subcategory} {category}".strip()
        return [
            f"{base} India government scheme subsidy license site:gov.in OR site:nic.in",
            f"{base} Maharashtra MIDC Pune Nashik Mumbai MSME SIDBI bank loan",
        ]

    def _search_tavily(self, query: str, api_key: str, max_results: int = 4) -> List[WebSourceSnippet]:
        resp = self.session.post(
            "https://api.tavily.com/search",
            json={
                "api_key": api_key,
                "query": query,
                "search_depth": "basic",
                "max_results": max_results,
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        results: List[WebSourceSnippet] = []
        for item in data.get("results", []):
            url = item.get("url", "").strip()
            if not url:
                continue
            results.append(
                WebSourceSnippet(
                    title=item.get("title", "Untitled Source").strip(),
                    url=url,
                    snippet=item.get("content", "").strip(),
                    query=query,
                )
            )
        return results

    def _search_serper(self, query: str, api_key: str, max_results: int = 4) -> List[WebSourceSnippet]:
        resp = self.session.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": query, "gl": "in", "num": max_results},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        results: List[WebSourceSnippet] = []
        for item in data.get("organic", []):
            url = item.get("link", "").strip()
            if not url:
                continue
            results.append(
                WebSourceSnippet(
                    title=item.get("title", "Untitled Source").strip(),
                    url=url,
                    snippet=item.get("snippet", "").strip(),
                    query=query,
                )
            )
        return results

    def _search_duckduckgo_html(self, query: str, max_results: int = 4) -> List[WebSourceSnippet]:
        url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
        resp = self.session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        results: List[WebSourceSnippet] = []
        for card in soup.select("div.result"):
            link_tag = card.select_one("a.result__a")
            snippet_tag = card.select_one("a.result__snippet")
            if not link_tag:
                continue
            href = (link_tag.get("href") or "").strip()
            if not href.startswith("http"):
                continue
            results.append(
                WebSourceSnippet(
                    title=link_tag.get_text(" ", strip=True),
                    url=href,
                    snippet=snippet_tag.get_text(" ", strip=True) if snippet_tag else "",
                    query=query,
                )
            )
            if len(results) >= max_results:
                break
        return results

    def fetch_page_summary(self, url: str, max_chars: int = 800) -> str:
        """Fetch and extract clean text from a source URL for deeper verification."""
        try:
            resp = self.session.get(url, timeout=self.timeout)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")
            for tag in soup(["script", "style", "noscript", "header", "footer", "nav"]):
                tag.decompose()
            text = " ".join(soup.get_text(" ", strip=True).split())
            return text[:max_chars]
        except Exception as exc:
            logger.debug("Unable to fetch page %s: %s", url, exc)
            return ""

    def research(self, category: str, subcategory: str, enabled: bool = True) -> WebResearchBundle:
        """Collect web sources using configured search API or DuckDuckGo fallback."""
        bundle = WebResearchBundle(category=category, subcategory=subcategory)
        if not enabled:
            return bundle

        settings = get_settings()
        queries = self._build_queries(category, subcategory)
        seen_urls = set()

        for query in queries:
            try:
                if settings.tavily_api_key:
                    items = self._search_tavily(query, settings.tavily_api_key)
                elif settings.serper_api_key:
                    items = self._search_serper(query, settings.serper_api_key)
                else:
                    items = self._search_duckduckgo_html(query)

                for item in items:
                    if item.url not in seen_urls:
                        seen_urls.add(item.url)
                        bundle.snippets.append(item)
            except Exception as exc:
                msg = f"Web search warning for '{query[:60]}': {exc}"
                logger.warning(msg)
                bundle.errors.append(msg)

        return bundle
