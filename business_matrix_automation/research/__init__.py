"""AI and Web Research package for Business Matrix Automation."""

from research.ai_research import AIBusinessResearcher, RateLimiter, ResearchOutcome, build_research_prompt
from research.source_verification import SourceVerifier, classify_url_verification
from research.web_research import WebResearchBundle, WebResearcher, WebSourceSnippet

__all__ = [
    "AIBusinessResearcher",
    "RateLimiter",
    "ResearchOutcome",
    "SourceVerifier",
    "WebResearchBundle",
    "WebResearcher",
    "WebSourceSnippet",
    "build_research_prompt",
    "classify_url_verification",
]
