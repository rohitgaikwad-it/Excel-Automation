"""SQLAlchemy ORM models for Outside India Business Ideas and shared taxonomy tables."""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database.models import Base


class EconomicSector(Base):
    """Master table of economic sectors shared across Business Matrix."""

    __tablename__ = "economic_sectors"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )

    categories: Mapped[list["BusinessCategory"]] = relationship(back_populates="sector")


class BusinessCategory(Base):
    """Normalized business categories linked to economic sectors."""

    __tablename__ = "business_categories"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sector_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("economic_sectors.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source_scope: Mapped[str] = mapped_column(String(32), nullable=False, default="international", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )

    sector: Mapped["EconomicSector"] = relationship(back_populates="categories")
    subcategories: Mapped[list["BusinessSubcategory"]] = relationship(
        back_populates="category", cascade="all, delete-orphan"
    )

    __table_args__ = (UniqueConstraint("sector_id", "normalized_name", name="uq_business_categories_sector_norm"),)


class BusinessSubcategory(Base):
    """Normalized business subcategories linked to business categories."""

    __tablename__ = "business_subcategories"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    category_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("business_categories.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source_scope: Mapped[str] = mapped_column(String(32), nullable=False, default="international", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )

    category: Mapped["BusinessCategory"] = relationship(back_populates="subcategories")

    __table_args__ = (UniqueConstraint("category_id", "normalized_name", name="uq_business_subcategories_cat_norm"),)


class InternationalBusinessIdea(Base):
    """Stores Outside India business ideas with India market adaptation analysis."""

    __tablename__ = "international_business_ideas"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sr_no: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    record_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    business_name: Mapped[str] = mapped_column(String(255), nullable=False)

    sector_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("economic_sectors.id", ondelete="RESTRICT"), nullable=False
    )
    category_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("business_categories.id", ondelete="RESTRICT"), nullable=False
    )
    subcategory_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("business_subcategories.id", ondelete="RESTRICT"), nullable=False
    )

    economic_sector: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(255), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(255), nullable=False)
    business_type: Mapped[str] = mapped_column(String(150), nullable=False)
    business_description: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    source_country: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    source_city: Mapped[str] = mapped_column(String(150), nullable=False)
    original_investment: Mapped[str] = mapped_column(Text, nullable=False)
    original_currency: Mapped[str] = mapped_column(String(20), nullable=False)
    investment_required_in_india: Mapped[str] = mapped_column(Text, nullable=False)
    indian_market_potential: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    indian_competitors: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    india_adaptation_possibility: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    required_changes_for_india: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    suitable_indian_locations: Mapped[str] = mapped_column(Text, nullable=False)
    machinery_and_equipment: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    raw_material: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    employment: Mapped[str] = mapped_column(Text, nullable=False)
    skills_required: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    ai_implementation: Mapped[str] = mapped_column(String(10), nullable=False, default="No")
    robots_used: Mapped[str] = mapped_column(String(10), nullable=False, default="No")
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    research_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)

    verification_status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="Pending Verification", index=True
    )
    approval_status: Mapped[str] = mapped_column(String(32), nullable=False, default="Approved", index=True)
    ai_provider: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    ai_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    batch_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (Index("idx_intl_ideas_cat_sub", "category", "subcategory"),)


class InternationalResearchLog(Base):
    """Audit log of international AI research attempts."""

    __tablename__ = "international_research_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    idea_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, ForeignKey("international_business_ideas.id", ondelete="SET NULL"), nullable=True
    )
    batch_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    target_country: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    target_category: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    business_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    ai_provider: Mapped[str] = mapped_column(String(50), nullable=False)
    ai_model: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    warnings_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), index=True)


class InternationalAutomationRun(Base):
    """Tracks resumable international automation runs."""

    __tablename__ = "international_automation_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    countries_json: Mapped[str] = mapped_column(Text, nullable=False)
    categories_json: Mapped[str] = mapped_column(Text, nullable=False)
    requested_count: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="RUNNING", index=True)
    processed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    succeeded_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_checkpoint_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), index=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
