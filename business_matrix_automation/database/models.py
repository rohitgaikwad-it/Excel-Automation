"""SQLAlchemy ORM models for the business_matrix MySQL database."""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base for Business Matrix ORM models."""


class BusinessIdea(Base):
    """Master table storing researched business ideas (surrogate ID PK, deduplicated by record_hash)."""

    __tablename__ = "business_ideas"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    excel_sr_no: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    record_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    category: Mapped[str] = mapped_column(String(255), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(255), nullable=False)

    scale_of_business: Mapped[str] = mapped_column(Text, nullable=False)
    requirement_of_business: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    investment_required: Mapped[str] = mapped_column(Text, nullable=False)
    capital_investment: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    source_of_finance: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    bank_loan_facilities: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    government_policies: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    government_funds: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    financial_assistance: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    government_subsidies: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    documents_required: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    area: Mapped[str] = mapped_column(Text, nullable=False)
    location: Mapped[str] = mapped_column(Text, nullable=False)
    machinery_and_equipment: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    raw_material_requirement: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    employment: Mapped[str] = mapped_column(Text, nullable=False)
    skills_required: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    technology_required: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=False)
    ai_implementation: Mapped[str] = mapped_column(String(10), nullable=False, default="No")
    robots_used: Mapped[str] = mapped_column(String(10), nullable=False, default="No")

    verification_status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="Pending Verification", index=True
    )
    ai_provider: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    ai_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    workbook_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    excel_row_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )

    sources: Mapped[list["ResearchSource"]] = relationship(
        back_populates="business_idea", cascade="all, delete-orphan"
    )
    logs: Mapped[list["ResearchLog"]] = relationship(back_populates="business_idea")

    __table_args__ = (Index("idx_business_ideas_cat_sub", "category", "subcategory"),)


class ResearchSource(Base):
    """Stores source URLs and verification status per business idea field."""

    __tablename__ = "research_sources"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    business_idea_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("business_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    excel_sr_no: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(255), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(255), nullable=False)
    information_field: Mapped[str] = mapped_column(String(150), nullable=False)
    source_name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    verification_status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="Pending Verification", index=True
    )
    research_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())

    business_idea: Mapped["BusinessIdea"] = relationship(back_populates="sources")


class ResearchLog(Base):
    """Audit log of every AI research attempt, duration, warning, and error."""

    __tablename__ = "research_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    business_idea_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, ForeignKey("business_ideas.id", ondelete="SET NULL"), nullable=True
    )
    batch_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    excel_sr_no: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(255), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(255), nullable=False)
    ai_provider: Mapped[str] = mapped_column(String(50), nullable=False)
    ai_model: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    warnings_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), index=True)

    business_idea: Mapped[Optional["BusinessIdea"]] = relationship(back_populates="logs")


class ProcessingStatus(Base):
    """Tracks per-record state and batch checkpoints for 200,000-row resumable execution."""

    __tablename__ = "processing_status"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    record_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    excel_sr_no: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(255), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(255), nullable=False)
    workbook_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    excel_row_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING", index=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    batch_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    last_checkpoint_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class ApiSetting(Base):
    """Stores non-secret runtime preferences (never stores raw API keys)."""

    __tablename__ = "api_settings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    setting_key: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    setting_value: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
