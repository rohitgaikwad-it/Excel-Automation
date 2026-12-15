"""Database package for MySQL persistence and SQLAlchemy ORM models."""

from database.connection import DatabaseManager

try:
    from database.models import ApiSetting, Base, BusinessIdea, ProcessingStatus, ResearchLog, ResearchSource
except ImportError:
    ApiSetting = None  # type: ignore[assignment,misc]
    Base = None  # type: ignore[assignment,misc]
    BusinessIdea = None  # type: ignore[assignment,misc]
    ProcessingStatus = None  # type: ignore[assignment,misc]
    ResearchLog = None  # type: ignore[assignment,misc]
    ResearchSource = None  # type: ignore[assignment,misc]

__all__ = [
    "ApiSetting",
    "Base",
    "BusinessIdea",
    "DatabaseManager",
    "ProcessingStatus",
    "ResearchLog",
    "ResearchSource",
]
