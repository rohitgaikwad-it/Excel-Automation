"""Integrated database repository connecting Indian & AI-discovered Business Ideas,
normalized Economic Sector -> Category -> Subcategory taxonomy, AI research logs,
website synchronization logs, and automated database backups.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

try:
    import pymysql
    from pymysql.cursors import DictCursor
except ImportError:
    pymysql = None  # type: ignore[assignment]
    DictCursor = None  # type: ignore[assignment,misc]

from config.international_settings import DEFAULT_ECONOMIC_SECTORS, normalize_taxonomy_name
from config.settings import BASE_DIR, UNVERIFIED_MARKER, get_settings
from database.international_db import (
    append_subscription_acl_clauses,
    infer_economic_sector,
    pick_round_robin_subcategories,
)
from database.investment_utils import (
    INVESTMENT_RANGE_BOUNDS,
    matching_investment_strings,
    summarize_investment_counts,
)
try:
    from database.mysql_pool import get_mysql_pool
except ImportError:
    get_mysql_pool = None  # type: ignore[assignment]
from database.pg_pool import get_pg_pool
from excel.excel_reader import compute_business_fingerprint

logger = logging.getLogger("business_matrix.integrated_db")


SQLITE_INTEGRATED_DDL = """
CREATE TABLE IF NOT EXISTS economic_sectors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    description TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS business_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sector_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    description TEXT,
    source_scope TEXT NOT NULL DEFAULT 'indian',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (sector_id) REFERENCES economic_sectors(id) ON DELETE RESTRICT,
    UNIQUE (sector_id, normalized_name)
);

CREATE TABLE IF NOT EXISTS business_subcategories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    description TEXT,
    source_scope TEXT NOT NULL DEFAULT 'indian',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (category_id) REFERENCES business_categories(id) ON DELETE CASCADE,
    UNIQUE (category_id, normalized_name)
);

CREATE TABLE IF NOT EXISTS business_ideas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    excel_sr_no TEXT NOT NULL,
    record_hash TEXT NOT NULL UNIQUE,
    sector_id INTEGER,
    category_id INTEGER,
    subcategory_id INTEGER,
    economic_sector TEXT,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    business_name TEXT,
    business_description TEXT,
    business_type TEXT,
    scale_of_business TEXT NOT NULL,
    requirement_of_business TEXT NOT NULL,
    investment_required TEXT NOT NULL,
    capital_investment TEXT NOT NULL,
    source_of_finance TEXT NOT NULL,
    bank_loan_facilities TEXT NOT NULL,
    government_policies TEXT NOT NULL,
    government_funds TEXT NOT NULL,
    financial_assistance TEXT NOT NULL,
    government_subsidies TEXT NOT NULL,
    documents_required TEXT NOT NULL,
    area TEXT NOT NULL,
    location TEXT NOT NULL,
    source_state TEXT,
    source_city TEXT,
    machinery_and_equipment TEXT NOT NULL,
    raw_material_requirement TEXT NOT NULL,
    employment TEXT NOT NULL,
    skills_required TEXT NOT NULL,
    technology_required TEXT NOT NULL,
    ai_implementation TEXT NOT NULL DEFAULT 'No',
    robots_used TEXT NOT NULL DEFAULT 'No',
    source_url TEXT,
    research_date TEXT,
    verification_status TEXT NOT NULL DEFAULT 'Pending Verification',
    approval_status TEXT NOT NULL DEFAULT 'Approved',
    record_source TEXT NOT NULL DEFAULT 'manual',
    ai_provider TEXT,
    ai_model TEXT,
    batch_id TEXT,
    workbook_path TEXT,
    excel_row_number INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (sector_id) REFERENCES economic_sectors(id) ON DELETE SET NULL,
    FOREIGN KEY (category_id) REFERENCES business_categories(id) ON DELETE SET NULL,
    FOREIGN KEY (subcategory_id) REFERENCES business_subcategories(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS research_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_idea_id INTEGER NOT NULL,
    excel_sr_no TEXT NOT NULL,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    information_field TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    verification_status TEXT NOT NULL DEFAULT 'Pending Verification',
    research_date TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (business_idea_id) REFERENCES business_ideas(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ai_research_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT,
    business_idea_id INTEGER,
    sector_id INTEGER,
    category_id INTEGER,
    subcategory_id INTEGER,
    research_mode TEXT NOT NULL DEFAULT 'india_discovery',
    economic_sector TEXT,
    category TEXT,
    subcategory TEXT,
    business_name TEXT,
    new_sector_created INTEGER NOT NULL DEFAULT 0,
    new_category_created INTEGER NOT NULL DEFAULT 0,
    new_subcategory_created INTEGER NOT NULL DEFAULT 0,
    ai_provider TEXT NOT NULL,
    ai_model TEXT NOT NULL,
    status TEXT NOT NULL,
    verification_status TEXT,
    approval_status TEXT,
    duration_ms INTEGER,
    error_message TEXT,
    warnings_json TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (business_idea_id) REFERENCES business_ideas(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS website_sync_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger_source TEXT NOT NULL,
    batch_id TEXT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER,
    records_synced INTEGER NOT NULL DEFAULT 1,
    total_ideas_snapshot INTEGER NOT NULL DEFAULT 0,
    total_categories_snapshot INTEGER NOT NULL DEFAULT 0,
    total_subcategories_snapshot INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'SYNCED',
    message TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS excel_upload_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_type TEXT NOT NULL,
    total_rows INTEGER NOT NULL DEFAULT 0,
    inserted_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    failed_records_json TEXT,
    status TEXT NOT NULL DEFAULT 'COMPLETED',
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

INDIAN_VIEW_SQL = """
SELECT
    id,
    excel_sr_no AS sr_no,
    COALESCE(NULLIF(business_name, ''), subcategory) AS business_name,
    COALESCE(economic_sector, '') AS economic_sector,
    category,
    subcategory,
    COALESCE(NULLIF(business_type, ''), scale_of_business) AS business_type,
    COALESCE(business_description, '') AS business_description,
    investment_required,
    scale_of_business,
    requirement_of_business AS business_requirements,
    COALESCE(source_state, '') AS source_state,
    COALESCE(source_city, '') AS source_city,
    machinery_and_equipment AS machinery_equipment,
    raw_material_requirement AS raw_material,
    employment,
    skills_required,
    CONCAT_WS(' | ', NULLIF(government_policies, ''), NULLIF(government_subsidies, ''), NULLIF(government_funds, '')) AS government_schemes,
    ai_implementation,
    robots_used,
    COALESCE(source_url, '') AS source_url,
    research_date,
    approval_status,
    record_source,
    verification_status,
    location,
    capital_investment,
    source_of_finance,
    bank_loan_facilities,
    government_policies,
    government_funds,
    financial_assistance,
    government_subsidies,
    documents_required,
    area,
    technology_required,
    created_at,
    updated_at
FROM business_ideas
"""

INDIAN_SQLITE_VIEW_SQL = """
CREATE VIEW IF NOT EXISTS indian_business_ideas AS
SELECT
    id,
    excel_sr_no AS sr_no,
    COALESCE(NULLIF(business_name, ''), subcategory) AS business_name,
    COALESCE(economic_sector, '') AS economic_sector,
    category,
    subcategory,
    COALESCE(NULLIF(business_type, ''), scale_of_business) AS business_type,
    COALESCE(business_description, '') AS business_description,
    investment_required,
    scale_of_business,
    requirement_of_business AS business_requirements,
    COALESCE(source_state, '') AS source_state,
    COALESCE(source_city, '') AS source_city,
    machinery_and_equipment AS machinery_equipment,
    raw_material_requirement AS raw_material,
    employment,
    skills_required,
    TRIM(COALESCE(government_policies, '') || ' | ' || COALESCE(government_subsidies, '')) AS government_schemes,
    ai_implementation,
    robots_used,
    COALESCE(source_url, '') AS source_url,
    research_date,
    approval_status,
    record_source,
    verification_status,
    location,
    capital_investment,
    source_of_finance,
    bank_loan_facilities,
    government_policies,
    government_funds,
    financial_assistance,
    government_subsidies,
    documents_required,
    area,
    technology_required,
    created_at,
    updated_at
FROM business_ideas;
"""


INDIAN_CITY_STATE_HINTS: Tuple[Tuple[str, str, str], ...] = (
    ("pune", "Maharashtra", "Pune"),
    ("nashik", "Maharashtra", "Nashik"),
    ("mumbai", "Maharashtra", "Mumbai"),
    ("thane", "Maharashtra", "Thane"),
    ("nagpur", "Maharashtra", "Nagpur"),
    ("aurangabad", "Maharashtra", "Chhatrapati Sambhajinagar"),
    ("sambhajinagar", "Maharashtra", "Chhatrapati Sambhajinagar"),
    ("kolhapur", "Maharashtra", "Kolhapur"),
    ("solapur", "Maharashtra", "Solapur"),
    ("satara", "Maharashtra", "Satara"),
    ("maharashtra", "Maharashtra", "Pune / Mumbai"),
    ("bengaluru", "Karnataka", "Bengaluru"),
    ("bangalore", "Karnataka", "Bengaluru"),
    ("hyderabad", "Telangana", "Hyderabad"),
    ("chennai", "Tamil Nadu", "Chennai"),
    ("coimbatore", "Tamil Nadu", "Coimbatore"),
    ("ahmedabad", "Gujarat", "Ahmedabad"),
    ("surat", "Gujarat", "Surat"),
    ("vadodara", "Gujarat", "Vadodara"),
    ("delhi", "Delhi NCR", "Delhi NCR"),
    ("noida", "Uttar Pradesh", "Noida"),
    ("gurugram", "Haryana", "Gurugram"),
    ("jaipur", "Rajasthan", "Jaipur"),
    ("indore", "Madhya Pradesh", "Indore"),
    ("kolkata", "West Bengal", "Kolkata"),
    ("kochi", "Kerala", "Kochi"),
)


def extract_indian_state_city(location_text: str, explicit_state: str = "", explicit_city: str = "") -> Tuple[str, str]:
    """Infer clean Indian State and City from free-text location when not explicitly supplied."""
    st_val = (explicit_state or "").strip()
    ct_val = (explicit_city or "").strip()
    if st_val and ct_val:
        return st_val, ct_val
    low = (location_text or "").lower()
    for token, state_name, city_name in INDIAN_CITY_STATE_HINTS:
        if token in low:
            return st_val or state_name, ct_val or city_name
    return st_val or "India (Multi-State)", ct_val or (location_text.split(",")[0].strip()[:80] if location_text else "Pan-India")


def compute_india_idea_fingerprint(category: str, subcategory: str, business_name: str = "") -> str:
    """Compute SHA-256 fingerprint preventing duplicate India business ideas."""
    if business_name and business_name.strip() and normalize_taxonomy_name(business_name) != normalize_taxonomy_name(subcategory):
        basis = f"{normalize_taxonomy_name(category)}|{normalize_taxonomy_name(subcategory)}|{normalize_taxonomy_name(business_name)}"
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()
    return compute_business_fingerprint(category, subcategory)


class IntegratedMatrixRepository:
    """Unified repository for Business Matrix MySQL/SQLite persistence, taxonomy, and website sync."""

    def __init__(self, database_uri: Optional[str] = None, auto_create_mysql_db: bool = True) -> None:
        settings = get_settings()
        self.database_uri = database_uri or settings.sqlalchemy_database_uri
        self.auto_create_mysql_db = auto_create_mysql_db
        self._lock = threading.RLock()
        self._cache: Dict[str, Tuple[float, Any]] = {}
        self._cache_ttl = 15.0

    def _cache_get(self, key: str) -> Any:
        if self.is_sqlite:
            return None
        entry = self._cache.get(key)
        if entry and (time.monotonic() - entry[0]) < self._cache_ttl:
            return entry[1]
        return None

    def _cache_set(self, key: str, value: Any) -> Any:
        if not self.is_sqlite:
            self._cache[key] = (time.monotonic(), value)
        return value

    def invalidate_cache(self) -> None:
        self._cache.clear()

    @property
    def is_sqlite(self) -> bool:
        return self.database_uri.startswith("sqlite:///")

    @property
    def is_postgres(self) -> bool:
        return self.database_uri.startswith("postgresql")

    @property
    def sqlite_path(self) -> str:
        return self.database_uri.replace("sqlite:///", "", 1)

    def _connect_mysql(self, include_db: bool = True) -> pymysql.connections.Connection:
        settings = get_settings()
        return pymysql.connect(
            host=settings.mysql_host,
            port=settings.mysql_port,
            user=settings.mysql_user,
            password=settings.mysql_password,
            database=settings.mysql_database if include_db else None,
            charset="utf8mb4",
            cursorclass=DictCursor,
            autocommit=False,
            connect_timeout=5,
            read_timeout=15,
            write_timeout=15,
        )

    @contextmanager
    def _tx(self) -> Iterator[Tuple[Any, str]]:
        """Yield (cursor, placeholder) inside an atomic transaction."""
        if self.is_sqlite:
            with self._lock:
                Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(self.sqlite_path, check_same_thread=False, timeout=30.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
                try:
                    cur = conn.cursor()
                    yield cur, "?"
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.close()
        elif self.is_postgres:
            pool = get_pg_pool(database_uri=self.database_uri, include_db=True)
            with pool.transaction() as (cur, ph):
                yield cur, ph
        else:
            pool = get_mysql_pool(database_uri=self.database_uri, include_db=True)
            with pool.transaction() as (cur, ph):
                yield cur, ph

    def test_connection(self) -> Tuple[bool, str]:
        try:
            with self._tx() as (cur, _):
                cur.execute("SELECT 1")
            return True, "Database connection successful."
        except Exception as exc:
            return False, f"Database connection failed: {exc}"

    def init_integrated_schema(self, backfill_existing: bool = True) -> None:
        """Create/migrate integrated tables and columns safely without touching existing rows."""
        settings = get_settings()
        if self.is_sqlite:
            Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.sqlite_path)
            try:
                conn.executescript(SQLITE_INTEGRATED_DDL)
                self._ensure_sqlite_columns(conn)
                conn.execute("DROP VIEW IF EXISTS indian_business_ideas")
                conn.executescript(INDIAN_SQLITE_VIEW_SQL)
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS gdp_sectors (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        sector_rank INTEGER NOT NULL UNIQUE,
                        sector TEXT NOT NULL,
                        tier TEXT NOT NULL DEFAULT '',
                        tier_short TEXT NOT NULL DEFAULT '',
                        raw_pct REAL NOT NULL DEFAULT 0,
                        norm_pct REAL NOT NULL DEFAULT 0,
                        cum_raw_pct REAL NOT NULL DEFAULT 0,
                        cum_norm_pct REAL NOT NULL DEFAULT 0,
                        cat_count INTEGER NOT NULL DEFAULT 0,
                        mfg_cnt INTEGER NOT NULL DEFAULT 0,
                        svc_cnt INTEGER NOT NULL DEFAULT 0,
                        trd_cnt INTEGER NOT NULL DEFAULT 0,
                        dominant_type TEXT NOT NULL DEFAULT 'Manufacturing',
                        has_flag INTEGER NOT NULL DEFAULT 0,
                        categories_json TEXT NOT NULL DEFAULT '[]',
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS import_export_trade_data (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        department TEXT NOT NULL,
                        trade_type TEXT NOT NULL,
                        hs_code TEXT NOT NULL DEFAULT '',
                        commodity TEXT NOT NULL,
                        partner_country TEXT NOT NULL,
                        region TEXT NOT NULL DEFAULT 'Global',
                        period TEXT NOT NULL DEFAULT 'FY 2025-26',
                        value_usd_mn REAL NOT NULL DEFAULT 0,
                        value_inr_cr REAL NOT NULL DEFAULT 0,
                        quantity TEXT NOT NULL DEFAULT '',
                        yoy_growth_pct REAL NOT NULL DEFAULT 0,
                        share_pct REAL NOT NULL DEFAULT 0,
                        dept_dimension TEXT NOT NULL DEFAULT '',
                        notes TEXT,
                        created_by TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )"""
                )
                conn.commit()
            finally:
                conn.close()
        elif self.is_postgres:
            pg_schema_path = BASE_DIR / "database" / "postgres_schema.sql"
            with self._tx() as (cur, _):
                cur.execute("SELECT to_regclass('public.users') AS u, to_regclass('public.gdp_sectors') AS g")
                row = cur.fetchone() or {}
                has_users = row.get("u") if isinstance(row, dict) else row[0]
                has_gdp = row.get("g") if isinstance(row, dict) else row[1]
                if (not has_users or not has_gdp) and pg_schema_path.exists():
                    logger.info("Bootstrapping PostgreSQL schema from %s...", pg_schema_path.name)
                    pg_sql = pg_schema_path.read_text(encoding="utf-8")
                    cur.execute(pg_sql)
                    cur.execute("SET search_path TO public")
                    logger.info("PostgreSQL schema bootstrapped successfully.")
                else:
                    logger.info("PostgreSQL database configured; core tables already present.")
        else:
            if self.auto_create_mysql_db and settings.auto_create_mysql_db:
                try:
                    conn = self._connect_mysql(include_db=False)
                    try:
                        with conn.cursor() as cur:
                            cur.execute(
                                f"CREATE DATABASE IF NOT EXISTS `{settings.mysql_database}` "
                                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                            )
                        conn.commit()
                    finally:
                        conn.close()
                except Exception as exc:
                    logger.warning("Skipping CREATE DATABASE (%s); assuming '%s' already exists.", exc, settings.mysql_database)

            # Ensure base business_ideas table exists if greenfield
            base_sql = (BASE_DIR / "database" / "schema.sql").read_text(encoding="utf-8")
            mig3_sql = (BASE_DIR / "database" / "migrations" / "003_integrated_platform_schema.sql").read_text(
                encoding="utf-8"
            )
            mig4_sql = (BASE_DIR / "database" / "migrations" / "004_two_section_excel_integration.sql").read_text(
                encoding="utf-8"
            )
            conn = self._connect_mysql(include_db=True)
            try:
                with conn.cursor() as cur:
                    for sql_text in (base_sql, mig3_sql, mig4_sql):
                        cleaned_lines = [
                            line for line in sql_text.splitlines() if not line.lstrip().startswith("--")
                        ]
                        cleaned_sql = "\n".join(cleaned_lines)
                        for stmt in [s.strip() for s in cleaned_sql.split(";") if s.strip()]:
                            if stmt.upper().startswith(("CREATE DATABASE", "USE ")):
                                continue
                            cur.execute(stmt)
                    self._ensure_mysql_columns_and_fks(cur, settings.mysql_database)
                    cur.execute(f"CREATE OR REPLACE VIEW indian_business_ideas AS {INDIAN_VIEW_SQL}")
                    cur.execute(
                        """CREATE TABLE IF NOT EXISTS gdp_sectors (
                            id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
                            sector_rank INT NOT NULL UNIQUE,
                            sector VARCHAR(255) NOT NULL,
                            tier VARCHAR(128) NOT NULL DEFAULT '',
                            tier_short VARCHAR(64) NOT NULL DEFAULT '',
                            raw_pct DOUBLE NOT NULL DEFAULT 0,
                            norm_pct DOUBLE NOT NULL DEFAULT 0,
                            cum_raw_pct DOUBLE NOT NULL DEFAULT 0,
                            cum_norm_pct DOUBLE NOT NULL DEFAULT 0,
                            cat_count INT NOT NULL DEFAULT 0,
                            mfg_cnt INT NOT NULL DEFAULT 0,
                            svc_cnt INT NOT NULL DEFAULT 0,
                            trd_cnt INT NOT NULL DEFAULT 0,
                            dominant_type VARCHAR(64) NOT NULL DEFAULT 'Manufacturing',
                            has_flag TINYINT(1) NOT NULL DEFAULT 0,
                            categories_json LONGTEXT NULL,
                            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
                    )
                    cur.execute(
                        """CREATE TABLE IF NOT EXISTS import_export_trade_data (
                            id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
                            department VARCHAR(32) NOT NULL,
                            trade_type VARCHAR(16) NOT NULL,
                            hs_code VARCHAR(32) NOT NULL DEFAULT '',
                            commodity VARCHAR(255) NOT NULL,
                            partner_country VARCHAR(128) NOT NULL,
                            region VARCHAR(128) NOT NULL DEFAULT 'Global',
                            period VARCHAR(64) NOT NULL DEFAULT 'FY 2025-26',
                            value_usd_mn DOUBLE NOT NULL DEFAULT 0,
                            value_inr_cr DOUBLE NOT NULL DEFAULT 0,
                            quantity VARCHAR(64) NOT NULL DEFAULT '',
                            yoy_growth_pct DOUBLE NOT NULL DEFAULT 0,
                            share_pct DOUBLE NOT NULL DEFAULT 0,
                            dept_dimension VARCHAR(128) NOT NULL DEFAULT '',
                            notes TEXT NULL,
                            created_by VARCHAR(160) NOT NULL DEFAULT '',
                            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                            INDEX idx_ie_dept_flow (department, trade_type),
                            INDEX idx_ie_country (partner_country),
                            INDEX idx_ie_period (period)
                        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
                    )
                conn.commit()
            finally:
                conn.close()

        self._seed_default_sectors()
        self._seed_gdp_sectors_if_empty()
        self._seed_import_export_if_empty()
        if backfill_existing:
            self.backfill_existing_india_taxonomy()
        from database.auth_db import AuthRepository

        AuthRepository(repo=self).init_auth_schema()
        logger.info("Integrated Business Matrix schema initialized successfully.")

    @staticmethod
    def _ensure_sqlite_columns(conn: sqlite3.Connection) -> None:
        def cols(table: str) -> set[str]:
            return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}

        cat_cols = cols("business_categories")
        if "description" not in cat_cols:
            conn.execute("ALTER TABLE business_categories ADD COLUMN description TEXT")

        sub_cols = cols("business_subcategories")
        if "description" not in sub_cols:
            conn.execute("ALTER TABLE business_subcategories ADD COLUMN description TEXT")

        idea_cols = cols("business_ideas")
        add_cols = {
            "sector_id": "INTEGER",
            "category_id": "INTEGER",
            "subcategory_id": "INTEGER",
            "economic_sector": "TEXT",
            "business_name": "TEXT",
            "business_description": "TEXT",
            "business_type": "TEXT",
            "source_state": "TEXT",
            "source_city": "TEXT",
            "source_url": "TEXT",
            "research_date": "TEXT",
            "approval_status": "TEXT NOT NULL DEFAULT 'Approved'",
            "record_source": "TEXT NOT NULL DEFAULT 'manual'",
            "batch_id": "TEXT",
        }
        for col_name, col_def in add_cols.items():
            if col_name not in idea_cols:
                conn.execute(f"ALTER TABLE business_ideas ADD COLUMN {col_name} {col_def}")

    @staticmethod
    def _ensure_mysql_columns_and_fks(cur: Any, db_name: str) -> None:
        def existing_cols(table: str) -> set[str]:
            cur.execute(
                """SELECT COLUMN_NAME FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s""",
                (db_name, table),
            )
            return {r["COLUMN_NAME"] for r in cur.fetchall()}

        def existing_indexes(table: str) -> set[str]:
            cur.execute(
                """SELECT INDEX_NAME FROM information_schema.STATISTICS
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s""",
                (db_name, table),
            )
            return {r["INDEX_NAME"] for r in cur.fetchall()}

        def existing_fks(table: str) -> set[str]:
            cur.execute(
                """SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND CONSTRAINT_TYPE = 'FOREIGN KEY'""",
                (db_name, table),
            )
            return {r["CONSTRAINT_NAME"] for r in cur.fetchall()}

        if "description" not in existing_cols("business_categories"):
            cur.execute("ALTER TABLE business_categories ADD COLUMN description TEXT NULL AFTER normalized_name")
        if "description" not in existing_cols("business_subcategories"):
            cur.execute("ALTER TABLE business_subcategories ADD COLUMN description TEXT NULL AFTER normalized_name")

        idea_cols = existing_cols("business_ideas")
        alter_parts: List[str] = []
        if "sector_id" not in idea_cols:
            alter_parts.append("ADD COLUMN sector_id BIGINT NULL AFTER record_hash")
        if "category_id" not in idea_cols:
            alter_parts.append("ADD COLUMN category_id BIGINT NULL AFTER sector_id")
        if "subcategory_id" not in idea_cols:
            alter_parts.append("ADD COLUMN subcategory_id BIGINT NULL AFTER category_id")
        if "economic_sector" not in idea_cols:
            alter_parts.append("ADD COLUMN economic_sector VARCHAR(255) NULL AFTER subcategory_id")
        if "business_name" not in idea_cols:
            alter_parts.append("ADD COLUMN business_name VARCHAR(255) NULL AFTER subcategory")
        if "business_description" not in idea_cols:
            alter_parts.append("ADD COLUMN business_description LONGTEXT NULL AFTER business_name")
        if "business_type" not in idea_cols:
            alter_parts.append("ADD COLUMN business_type VARCHAR(150) NULL AFTER business_description")
        if "source_state" not in idea_cols:
            alter_parts.append("ADD COLUMN source_state VARCHAR(120) NULL AFTER location")
        if "source_city" not in idea_cols:
            alter_parts.append("ADD COLUMN source_city VARCHAR(150) NULL AFTER source_state")
        if "source_url" not in idea_cols:
            alter_parts.append("ADD COLUMN source_url TEXT NULL AFTER robots_used")
        if "research_date" not in idea_cols:
            alter_parts.append("ADD COLUMN research_date DATE NULL AFTER source_url")
        if "approval_status" not in idea_cols:
            alter_parts.append("ADD COLUMN approval_status VARCHAR(32) NOT NULL DEFAULT 'Approved' AFTER verification_status")
        if "record_source" not in idea_cols:
            alter_parts.append("ADD COLUMN record_source VARCHAR(32) NOT NULL DEFAULT 'manual' AFTER approval_status")
        if "batch_id" not in idea_cols:
            alter_parts.append("ADD COLUMN batch_id VARCHAR(64) NULL AFTER ai_model")
        if alter_parts:
            cur.execute("ALTER TABLE business_ideas " + ", ".join(alter_parts))

        idxs = existing_indexes("business_ideas")
        idx_defs = {
            "idx_bi_sector_id": "CREATE INDEX idx_bi_sector_id ON business_ideas(sector_id)",
            "idx_bi_category_id": "CREATE INDEX idx_bi_category_id ON business_ideas(category_id)",
            "idx_bi_subcategory_id": "CREATE INDEX idx_bi_subcategory_id ON business_ideas(subcategory_id)",
            "idx_bi_approval_status": "CREATE INDEX idx_bi_approval_status ON business_ideas(approval_status)",
            "idx_bi_record_source": "CREATE INDEX idx_bi_record_source ON business_ideas(record_source)",
            "idx_bi_source_state_city": "CREATE INDEX idx_bi_source_state_city ON business_ideas(source_state, source_city)",
            "idx_bi_economic_sector": "CREATE INDEX idx_bi_economic_sector ON business_ideas(economic_sector)",
            "idx_bi_business_type": "CREATE INDEX idx_bi_business_type ON business_ideas(business_type)",
            "idx_bi_updated_at": "CREATE INDEX idx_bi_updated_at ON business_ideas(updated_at)",
            "idx_bi_created_at": "CREATE INDEX idx_bi_created_at ON business_ideas(created_at)",
            "idx_bi_sub_cat_sec": "CREATE INDEX idx_bi_sub_cat_sec ON business_ideas(subcategory(120), category(120), economic_sector(100))",
        }
        for idx_name, ddl in idx_defs.items():
            if idx_name not in idxs:
                cur.execute(ddl)

        fks = existing_fks("business_ideas")
        if "fk_bi_sector_id" not in fks:
            cur.execute(
                """ALTER TABLE business_ideas
                ADD CONSTRAINT fk_bi_sector_id FOREIGN KEY (sector_id)
                REFERENCES economic_sectors(id) ON DELETE SET NULL"""
            )
        if "fk_bi_category_id" not in fks:
            cur.execute(
                """ALTER TABLE business_ideas
                ADD CONSTRAINT fk_bi_category_id FOREIGN KEY (category_id)
                REFERENCES business_categories(id) ON DELETE SET NULL"""
            )
        if "fk_bi_subcategory_id" not in fks:
            cur.execute(
                """ALTER TABLE business_ideas
                ADD CONSTRAINT fk_bi_subcategory_id FOREIGN KEY (subcategory_id)
                REFERENCES business_subcategories(id) ON DELETE SET NULL"""
            )

    def _seed_default_sectors(self) -> None:
        with self._tx() as (cur, ph):
            for name, desc in DEFAULT_ECONOMIC_SECTORS:
                norm = normalize_taxonomy_name(name)
                cur.execute(f"SELECT id FROM economic_sectors WHERE normalized_name = {ph}", (norm,))
                if cur.fetchone() is None:
                    cur.execute(
                        f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                        (name, norm, desc),
                    )

    def backfill_existing_india_taxonomy(self) -> Dict[str, int]:
        """Link existing `business_ideas` rows to `economic_sectors` & `business_categories` FKs."""
        linked_categories = 0
        linked_rows = 0
        with self._tx() as (cur, ph):
            cur.execute(
                "SELECT 1 FROM business_ideas WHERE category_id IS NULL OR sector_id IS NULL OR business_name IS NULL OR source_state IS NULL LIMIT 1"
            )
            if cur.fetchone() is None:
                return {"new_categories_linked": 0, "rows_updated": 0}

            cur.execute("SELECT DISTINCT category FROM business_ideas WHERE category IS NOT NULL AND category <> ''")
            distinct_cats = [str(r["category"]).strip() for r in cur.fetchall() if str(r["category"]).strip()]

            cur.execute("SELECT id, name, normalized_name FROM economic_sectors")
            sectors = {r["normalized_name"]: (int(r["id"]), r["name"]) for r in cur.fetchall()}

            cur.execute("SELECT id, sector_id, name, normalized_name, description FROM business_categories")
            existing_cats = {r["normalized_name"]: dict(r) for r in cur.fetchall()}

            for cat_name in distinct_cats:
                cat_norm = normalize_taxonomy_name(cat_name)
                if cat_norm not in existing_cats:
                    sector_name = infer_economic_sector(cat_name)
                    sector_norm = normalize_taxonomy_name(sector_name)
                    if sector_norm not in sectors:
                        cur.execute(
                            f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                            (sector_name, sector_norm, f"Economic sector covering {sector_name}"),
                        )
                        sectors[sector_norm] = (int(cur.lastrowid), sector_name)
                    sector_id = sectors[sector_norm][0]
                    cur.execute(
                        f"""INSERT INTO business_categories (sector_id, name, normalized_name, description, source_scope)
                        VALUES ({ph}, {ph}, {ph}, {ph}, {ph})""",
                        (
                            sector_id,
                            cat_name,
                            cat_norm,
                            f"Business opportunities and MSME ventures in {cat_name}.",
                            "indian",
                        ),
                    )
                    existing_cats[cat_norm] = {
                        "id": int(cur.lastrowid),
                        "sector_id": sector_id,
                        "name": cat_name,
                        "normalized_name": cat_norm,
                    }
                    linked_categories += 1
                else:
                    cat_row = existing_cats[cat_norm]
                    if not cat_row.get("description"):
                        cur.execute(
                            f"UPDATE business_categories SET description = {ph} WHERE id = {ph}",
                            (f"Business opportunities and MSME ventures in {cat_row['name']}.", cat_row["id"]),
                        )

            # Fetch only unlinked rows and update cleanly by primary key (fast on both SQLite & MySQL)
            cur.execute(
                """SELECT id, category, category_id, sector_id, economic_sector, business_name, subcategory, location,
                    source_state, source_city, record_source, ai_provider
                FROM business_ideas
                WHERE category_id IS NULL OR sector_id IS NULL OR business_name IS NULL OR source_state IS NULL
                LIMIT 2000"""
            )
            pending_rows = [dict(r) for r in cur.fetchall()]
            if not pending_rows:
                return {"new_categories_linked": linked_categories, "rows_updated": 0}

            state_matchers = (
                (("pune", "nashik", "mumbai", "maharashtra", "nagpur", "thane"), "Maharashtra"),
                (("bengaluru", "bangalore"), "Karnataka"),
                (("hyderabad",), "Telangana"),
                (("chennai", "coimbatore"), "Tamil Nadu"),
                (("ahmedabad", "surat"), "Gujarat"),
                (("delhi",), "Delhi NCR"),
            )
            city_matchers = (
                (("pune",), "Pune"),
                (("nashik",), "Nashik"),
                (("mumbai",), "Mumbai"),
                (("nagpur",), "Nagpur"),
                (("bengaluru", "bangalore"), "Bengaluru"),
                (("hyderabad",), "Hyderabad"),
                (("chennai",), "Chennai"),
                (("ahmedabad",), "Ahmedabad"),
                (("delhi",), "Delhi NCR"),
            )
            updates: List[Tuple[Any, ...]] = []
            for row in pending_rows:
                cat_norm = normalize_taxonomy_name(str(row.get("category") or ""))
                cat_info = existing_cats.get(cat_norm)
                cat_id = row.get("category_id") or (cat_info["id"] if cat_info else None)
                sec_id = row.get("sector_id") or (cat_info["sector_id"] if cat_info else None)
                sec_name = str(row.get("economic_sector") or "").strip()
                if not sec_name and cat_info:
                    sec_match = next((n for sid, n in sectors.values() if sid == sec_id), "")
                    sec_name = sec_match or sec_name
                b_name = str(row.get("business_name") or "").strip() or str(row.get("subcategory") or "")[:255]
                loc_low = str(row.get("location") or "").lower()
                s_state = str(row.get("source_state") or "").strip()
                if not s_state:
                    s_state = next((st for kws, st in state_matchers if any(k in loc_low for k in kws)), "India (Multi-State)")
                s_city = str(row.get("source_city") or "").strip()
                if not s_city:
                    s_city = next((ct for kws, ct in city_matchers if any(k in loc_low for k in kws)), "Pan-India")
                rec_src = row.get("record_source") or "manual"
                ai_prov = row.get("ai_provider") or ""
                if rec_src == "manual" and ai_prov == "excel_preexisting":
                    rec_src = "excel"
                elif rec_src == "manual" and ai_prov in {"gemini", "openai"}:
                    rec_src = "ai_generated"
                updates.append((cat_id, sec_id, sec_name or None, b_name or None, s_state, s_city, rec_src, int(row["id"])))

            if updates:
                cur.executemany(
                    f"""UPDATE business_ideas
                    SET category_id = COALESCE(category_id, {ph}),
                        sector_id = COALESCE(sector_id, {ph}),
                        economic_sector = COALESCE(NULLIF(economic_sector, ''), {ph}),
                        business_name = COALESCE(NULLIF(business_name, ''), {ph}),
                        source_state = COALESCE(NULLIF(source_state, ''), {ph}),
                        source_city = COALESCE(NULLIF(source_city, ''), {ph}),
                        record_source = {ph}
                    WHERE id = {ph}""",
                    updates,
                )
                linked_rows = len(updates)

        return {"new_categories_linked": linked_categories, "rows_updated": linked_rows}

    @staticmethod
    def _fuzzy_match(target_norm: str, candidates: List[Dict[str, Any]], threshold: float = 0.90) -> Optional[Dict[str, Any]]:
        for c in candidates:
            if c["normalized_name"] == target_norm:
                return c
        best: Optional[Dict[str, Any]] = None
        best_ratio = 0.0
        for c in candidates:
            ratio = difflib.SequenceMatcher(None, target_norm, c["normalized_name"]).ratio()
            if ratio >= threshold and ratio > best_ratio:
                best_ratio = ratio
                best = c
        return best

    def resolve_or_create_taxonomy(
        self,
        economic_sector: str,
        category: str,
        subcategory: str,
        category_description: str = "",
        subcategory_description: str = "",
        scope: str = "indian",
    ) -> Dict[str, Any]:
        """Resolve or atomically create Economic Sector -> Category -> Subcategory without duplicates."""
        sector_clean = infer_economic_sector(category, economic_sector)
        cat_clean = " ".join(str(category or "General Business").strip().split())
        sub_clean = " ".join(str(subcategory or cat_clean).strip().split())

        sector_norm = normalize_taxonomy_name(sector_clean)
        cat_norm = normalize_taxonomy_name(cat_clean)
        sub_norm = normalize_taxonomy_name(sub_clean)

        created_sector = False
        created_category = False
        created_subcategory = False

        with self._tx() as (cur, ph):
            cur.execute("SELECT id, name, normalized_name FROM economic_sectors")
            all_sectors = [dict(r) for r in cur.fetchall()]
            matched_sector = self._fuzzy_match(sector_norm, all_sectors, threshold=0.88)
            if matched_sector is None:
                cur.execute(
                    f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                    (sector_clean, sector_norm, f"Economic sector covering {sector_clean}"),
                )
                sector_id = int(cur.lastrowid)
                canonical_sector = sector_clean
                created_sector = True
            else:
                sector_id = int(matched_sector["id"])
                canonical_sector = matched_sector["name"]

            cur.execute("SELECT id, sector_id, name, normalized_name, description, source_scope FROM business_categories")
            all_cats = [dict(r) for r in cur.fetchall()]
            matched_cat = self._fuzzy_match(cat_norm, all_cats, threshold=0.90)
            if matched_cat is None:
                cat_desc = category_description.strip() or f"Business opportunities and ventures in {cat_clean}."
                cur.execute(
                    f"""INSERT INTO business_categories (sector_id, name, normalized_name, description, source_scope)
                    VALUES ({ph}, {ph}, {ph}, {ph}, {ph})""",
                    (sector_id, cat_clean, cat_norm, cat_desc, scope),
                )
                category_id = int(cur.lastrowid)
                canonical_category = cat_clean
                created_category = True
            else:
                category_id = int(matched_cat["id"])
                canonical_category = matched_cat["name"]
                if matched_cat["source_scope"] != scope and matched_cat["source_scope"] != "shared":
                    cur.execute(
                        f"UPDATE business_categories SET source_scope = 'shared', updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                        (category_id,),
                    )
                if category_description.strip() and not matched_cat.get("description"):
                    cur.execute(
                        f"UPDATE business_categories SET description = {ph}, updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                        (category_description.strip(), category_id),
                    )

            cur.execute(
                f"SELECT id, name, normalized_name, description, source_scope FROM business_subcategories WHERE category_id = {ph}",
                (category_id,),
            )
            cat_subs = [dict(r) for r in cur.fetchall()]
            matched_sub = self._fuzzy_match(sub_norm, cat_subs, threshold=0.90)
            if matched_sub is None:
                sub_desc = subcategory_description.strip() or f"Subcategory under {canonical_category}: {sub_clean}."
                cur.execute(
                    f"""INSERT INTO business_subcategories (category_id, name, normalized_name, description, source_scope)
                    VALUES ({ph}, {ph}, {ph}, {ph}, {ph})""",
                    (category_id, sub_clean, sub_norm, sub_desc, scope),
                )
                subcategory_id = int(cur.lastrowid)
                canonical_subcategory = sub_clean
                created_subcategory = True
            else:
                subcategory_id = int(matched_sub["id"])
                canonical_subcategory = matched_sub["name"]
                if matched_sub["source_scope"] != scope and matched_sub["source_scope"] != "shared":
                    cur.execute(
                        f"UPDATE business_subcategories SET source_scope = 'shared', updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                        (subcategory_id,),
                    )

        return {
            "sector_id": sector_id,
            "category_id": category_id,
            "subcategory_id": subcategory_id,
            "economic_sector": canonical_sector,
            "category": canonical_category,
            "subcategory": canonical_subcategory,
            "created_sector": created_sector,
            "created_category": created_category,
            "created_subcategory": created_subcategory,
        }

    def is_duplicate_india_idea(self, category: str, subcategory: str, business_name: str = "") -> bool:
        """Check exact record_hash and fuzzy duplicate business_name/subcategory within category."""
        rec_hash = compute_india_idea_fingerprint(category, subcategory, business_name)
        target_name = normalize_taxonomy_name(business_name or subcategory)
        with self._tx() as (cur, ph):
            cur.execute(f"SELECT id FROM business_ideas WHERE record_hash = {ph}", (rec_hash,))
            if cur.fetchone() is not None:
                return True

            if target_name:
                cur.execute(
                    f"""SELECT business_name, subcategory FROM business_ideas
                    WHERE LOWER(category) = {ph} LIMIT 500""",
                    (category.strip().lower(),),
                )
                for row in cur.fetchall():
                    row_dict = dict(row)
                    existing = normalize_taxonomy_name(row_dict.get("business_name") or row_dict.get("subcategory") or "")
                    if not existing:
                        continue
                    if existing == target_name or difflib.SequenceMatcher(None, target_name, existing).ratio() >= 0.94:
                        return True
        return False

    def get_existing_idea_titles(self, category: str = "", limit: int = 100) -> List[str]:
        with self._tx() as (cur, ph):
            if category and category.lower() not in {"all", "auto-discover"}:
                cur.execute(
                    f"""SELECT COALESCE(NULLIF(business_name, ''), subcategory) AS title
                    FROM business_ideas WHERE LOWER(category) = {ph} ORDER BY id DESC LIMIT {ph}""",
                    (category.strip().lower(), int(limit)),
                )
            else:
                cur.execute(
                    f"""SELECT COALESCE(NULLIF(business_name, ''), subcategory) AS title
                    FROM business_ideas ORDER BY id DESC LIMIT {ph}""",
                    (int(limit),),
                )
            return [str(r["title"]) for r in cur.fetchall() if r["title"]]

    def _get_snapshot_counts(self, cur: Any) -> Tuple[int, int, int]:
        cur.execute("SELECT COUNT(*) AS c FROM business_ideas")
        total_ideas = int(cur.fetchone()["c"])
        cur.execute("SELECT COUNT(*) AS c FROM business_categories")
        total_cats = int(cur.fetchone()["c"])
        cur.execute("SELECT COUNT(*) AS c FROM business_subcategories")
        total_subs = int(cur.fetchone()["c"])
        return total_ideas, total_cats, total_subs

    def _insert_sync_log(
        self,
        cur: Any,
        ph: str,
        trigger_source: str,
        entity_type: str,
        entity_id: Optional[int],
        records_synced: int,
        message: str,
        batch_id: Optional[str] = None,
        status: str = "SYNCED",
    ) -> None:
        total_ideas, total_cats, total_subs = self._get_snapshot_counts(cur)
        cur.execute(
            f"""INSERT INTO website_sync_logs (
                trigger_source, batch_id, entity_type, entity_id, records_synced,
                total_ideas_snapshot, total_categories_snapshot, total_subcategories_snapshot,
                status, message
            ) VALUES ({', '.join([ph] * 10)})""",
            (
                trigger_source,
                batch_id,
                entity_type,
                entity_id,
                records_synced,
                total_ideas,
                total_cats,
                total_subs,
                status,
                message,
            ),
        )

    def save_generated_india_idea(
        self,
        data: Dict[str, str],
        verification_status: str,
        approval_status: str,
        record_source: str = "ai_generated",
        ai_provider: str = "gemini",
        ai_model: str = "",
        batch_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
        warnings: Optional[List[str]] = None,
        source_records: Optional[List[Dict[str, Any]]] = None,
        category_description: str = "",
        subcategory_description: str = "",
    ) -> Dict[str, Any]:
        """Atomically resolve taxonomy, prevent duplicates, insert idea, research log & website sync log."""
        category_raw = data["category"].strip()
        subcategory_raw = data["subcategory"].strip()
        business_name = data.get("business_name", "").strip() or subcategory_raw

        if self.is_duplicate_india_idea(category_raw, subcategory_raw, business_name):
            self.log_ai_research(
                batch_id=batch_id,
                research_mode="india_discovery",
                economic_sector=data.get("economic_sector", ""),
                category=category_raw,
                subcategory=subcategory_raw,
                business_name=business_name,
                ai_provider=ai_provider,
                ai_model=ai_model,
                status="DUPLICATE",
                verification_status=verification_status,
                approval_status="Rejected",
                duration_ms=duration_ms,
                error_message="Duplicate business idea detected.",
                warnings=warnings,
            )
            return {"inserted": False, "duplicate": True, "idea_id": None}

        taxonomy = self.resolve_or_create_taxonomy(
            economic_sector=data.get("economic_sector", ""),
            category=category_raw,
            subcategory=subcategory_raw,
            category_description=category_description,
            subcategory_description=subcategory_description,
            scope="indian",
        )
        rec_hash = compute_india_idea_fingerprint(
            taxonomy["category"], taxonomy["subcategory"], business_name
        )

        with self._tx() as (cur, ph):
            cur.execute(
                "SELECT COALESCE(MAX(CAST(excel_sr_no AS UNSIGNED)), 0) AS max_sr FROM business_ideas"
                if not self.is_sqlite
                else "SELECT COALESCE(MAX(CAST(excel_sr_no AS INTEGER)), 0) AS max_sr FROM business_ideas"
            )
            max_sr = int(cur.fetchone()["max_sr"] or 0)
            sr_no = str(data.get("sr_no") or (max_sr + 1))
            loc_raw = str(data.get("location") or "").strip()
            src_state, src_city = extract_indian_state_city(
                loc_raw,
                explicit_state=str(data.get("source_state") or ""),
                explicit_city=str(data.get("source_city") or ""),
            )
            if not loc_raw:
                loc_raw = f"{src_city}, {src_state}"

            cur.execute(
                f"""INSERT INTO business_ideas (
                    excel_sr_no, record_hash, sector_id, category_id, subcategory_id,
                    economic_sector, category, subcategory, business_name, business_description, business_type,
                    scale_of_business, requirement_of_business, investment_required, capital_investment,
                    source_of_finance, bank_loan_facilities, government_policies, government_funds,
                    financial_assistance, government_subsidies, documents_required, area, location,
                    source_state, source_city,
                    machinery_and_equipment, raw_material_requirement, employment, skills_required,
                    technology_required, ai_implementation, robots_used,
                    verification_status, approval_status, record_source, ai_provider, ai_model, batch_id
                ) VALUES ({', '.join([ph] * 39)})""",
                (
                    sr_no,
                    rec_hash,
                    taxonomy["sector_id"],
                    taxonomy["category_id"],
                    taxonomy["subcategory_id"],
                    taxonomy["economic_sector"],
                    taxonomy["category"],
                    taxonomy["subcategory"],
                    business_name[:255],
                    data.get("business_description", "") or UNVERIFIED_MARKER,
                    data.get("business_type", "") or "Commercial Venture",
                    data.get("scale_of_business", UNVERIFIED_MARKER),
                    data.get("requirement_of_business", UNVERIFIED_MARKER),
                    data.get("investment_required", UNVERIFIED_MARKER),
                    data.get("capital_investment", UNVERIFIED_MARKER),
                    data.get("source_of_finance", UNVERIFIED_MARKER),
                    data.get("bank_loan_facilities", UNVERIFIED_MARKER),
                    data.get("government_policies", UNVERIFIED_MARKER),
                    data.get("government_funds", UNVERIFIED_MARKER),
                    data.get("financial_assistance", UNVERIFIED_MARKER),
                    data.get("government_subsidies", UNVERIFIED_MARKER),
                    data.get("documents_required", UNVERIFIED_MARKER),
                    data.get("area", UNVERIFIED_MARKER),
                    loc_raw or UNVERIFIED_MARKER,
                    src_state,
                    src_city,
                    data.get("machinery_and_equipment", UNVERIFIED_MARKER),
                    data.get("raw_material_requirement", UNVERIFIED_MARKER),
                    data.get("employment", UNVERIFIED_MARKER),
                    data.get("skills_required", UNVERIFIED_MARKER),
                    data.get("technology_required", UNVERIFIED_MARKER),
                    data.get("ai_implementation", "No"),
                    data.get("robots_used", "No"),
                    verification_status,
                    approval_status,
                    record_source,
                    ai_provider,
                    ai_model,
                    batch_id,
                ),
            )
            idea_id = int(cur.lastrowid)

            for src in source_records or []:
                cur.execute(
                    f"""INSERT INTO research_sources (
                        business_idea_id, excel_sr_no, category, subcategory,
                        information_field, source_name, source_url, verification_status, research_date
                    ) VALUES ({', '.join([ph] * 9)})""",
                    (
                        idea_id,
                        sr_no,
                        taxonomy["category"],
                        taxonomy["subcategory"],
                        str(src.get("information_field", "General"))[:150],
                        str(src.get("source_name", "Source"))[:255],
                        str(src.get("source_url", "")),
                        str(src.get("verification_status", verification_status)),
                        str(src.get("research_date", date.today().isoformat())),
                    ),
                )

            log_status = "PENDING" if approval_status == "Pending" else "SUCCESS"
            cur.execute(
                f"""INSERT INTO ai_research_logs (
                    batch_id, business_idea_id, sector_id, category_id, subcategory_id,
                    research_mode, economic_sector, category, subcategory, business_name,
                    new_sector_created, new_category_created, new_subcategory_created,
                    ai_provider, ai_model, status, verification_status, approval_status,
                    duration_ms, warnings_json
                ) VALUES ({', '.join([ph] * 20)})""",
                (
                    batch_id,
                    idea_id,
                    taxonomy["sector_id"],
                    taxonomy["category_id"],
                    taxonomy["subcategory_id"],
                    "india_discovery",
                    taxonomy["economic_sector"],
                    taxonomy["category"],
                    taxonomy["subcategory"],
                    business_name[:255],
                    1 if taxonomy["created_sector"] else 0,
                    1 if taxonomy["created_category"] else 0,
                    1 if taxonomy["created_subcategory"] else 0,
                    ai_provider,
                    ai_model,
                    log_status,
                    verification_status,
                    approval_status,
                    duration_ms,
                    json.dumps(warnings or [], ensure_ascii=False),
                ),
            )

            trigger = "ai_automation" if record_source == "ai_generated" else "manual_api"
            self._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source=trigger,
                entity_type="business_idea",
                entity_id=idea_id,
                records_synced=1,
                message=(
                    f"Synced '{business_name}' under {taxonomy['economic_sector']} > "
                    f"{taxonomy['category']} > {taxonomy['subcategory']} ({approval_status})"
                ),
                batch_id=batch_id,
            )

        self.invalidate_cache()
        return {
            "inserted": True,
            "duplicate": False,
            "idea_id": idea_id,
            "sr_no": sr_no,
            "business_name": business_name,
            "approval_status": approval_status,
            "taxonomy": taxonomy,
        }

    def sync_excel_idea_metadata(
        self,
        sr_no: str,
        category: str,
        subcategory: str,
        location: str = "",
        scale_of_business: str = "",
        batch_id: Optional[str] = None,
    ) -> Optional[int]:
        """Ensure an Excel-researched business_ideas row has taxonomy IDs, location, approval, and sync log."""
        cat_clean = category.strip()
        sub_clean = subcategory.strip()
        if not (cat_clean and sub_clean):
            return None
        taxonomy = self.resolve_or_create_taxonomy(
            economic_sector="",
            category=cat_clean,
            subcategory=sub_clean,
            scope="indian",
        )
        src_state, src_city = extract_indian_state_city(location or "")
        rec_hash = compute_business_fingerprint(cat_clean, sub_clean)
        idea_id: Optional[int] = None
        with self._tx() as (cur, ph):
            cur.execute(f"SELECT id FROM business_ideas WHERE record_hash = {ph}", (rec_hash,))
            row = cur.fetchone()
            if row is not None:
                idea_id = int(row["id"])
                cur.execute(
                    f"""UPDATE business_ideas
                    SET excel_sr_no = COALESCE(NULLIF(excel_sr_no, ''), {ph}),
                        sector_id = {ph},
                        category_id = {ph},
                        subcategory_id = {ph},
                        economic_sector = COALESCE(NULLIF(economic_sector, ''), {ph}),
                        business_name = COALESCE(NULLIF(business_name, ''), {ph}),
                        business_type = COALESCE(NULLIF(business_type, ''), {ph}),
                        source_state = COALESCE(NULLIF(source_state, ''), {ph}),
                        source_city = COALESCE(NULLIF(source_city, ''), {ph}),
                        approval_status = 'Approved',
                        record_source = 'excel',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = {ph}""",
                    (
                        str(sr_no),
                        taxonomy["sector_id"],
                        taxonomy["category_id"],
                        taxonomy["subcategory_id"],
                        taxonomy["economic_sector"],
                        sub_clean[:255],
                        (scale_of_business or "Micro")[:100],
                        src_state,
                        src_city,
                        idea_id,
                    ),
                )
                self._insert_sync_log(
                    cur=cur,
                    ph=ph,
                    trigger_source="excel_automation",
                    entity_type="business_idea",
                    entity_id=idea_id,
                    records_synced=1,
                    message=f"Excel Automation synced #{sr_no}: {taxonomy['category']} > {taxonomy['subcategory']}",
                    batch_id=batch_id,
                )
        self.invalidate_cache()
        return idea_id

    def log_ai_research(
        self,
        batch_id: Optional[str],
        research_mode: str,
        economic_sector: str,
        category: str,
        subcategory: str,
        business_name: str,
        ai_provider: str,
        ai_model: str,
        status: str,
        verification_status: str = "",
        approval_status: str = "",
        duration_ms: Optional[int] = None,
        error_message: Optional[str] = None,
        warnings: Optional[List[str]] = None,
    ) -> None:
        with self._tx() as (cur, ph):
            cur.execute(
                f"""INSERT INTO ai_research_logs (
                    batch_id, business_idea_id, sector_id, category_id, subcategory_id,
                    research_mode, economic_sector, category, subcategory, business_name,
                    new_sector_created, new_category_created, new_subcategory_created,
                    ai_provider, ai_model, status, verification_status, approval_status,
                    duration_ms, error_message, warnings_json
                ) VALUES ({', '.join([ph] * 21)})""",
                (
                    batch_id,
                    None,
                    None,
                    None,
                    None,
                    research_mode,
                    economic_sector,
                    category,
                    subcategory,
                    business_name[:255] if business_name else None,
                    0,
                    0,
                    0,
                    ai_provider,
                    ai_model,
                    status,
                    verification_status,
                    approval_status,
                    duration_ms,
                    error_message,
                    json.dumps(warnings or [], ensure_ascii=False),
                ),
            )

    def create_category_manual(
        self,
        name: str,
        economic_sector: str,
        description: str = "",
        scope: str = "indian",
    ) -> Dict[str, Any]:
        tax = self.resolve_or_create_taxonomy(
            economic_sector=economic_sector,
            category=name,
            subcategory="",
            category_description=description,
            scope=scope,
        )
        # Note: resolve_or_create_taxonomy creates a placeholder subcategory if empty; avoid creating dummy subcat
        with self._tx() as (cur, ph):
            self._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source="taxonomy_create",
                entity_type="category",
                entity_id=tax["category_id"],
                records_synced=1,
                message=f"Category '{tax['category']}' synced under sector '{tax['economic_sector']}'",
            )
        return tax

    def create_category_only(
        self,
        name: str,
        economic_sector: str,
        description: str = "",
        scope: str = "indian",
    ) -> Dict[str, Any]:
        """Create or resolve a sector + category without inserting a dummy subcategory."""
        sector_clean = infer_economic_sector(name, economic_sector)
        cat_clean = " ".join(str(name).strip().split())
        if not cat_clean:
            raise ValueError("Category name cannot be empty.")

        sector_norm = normalize_taxonomy_name(sector_clean)
        cat_norm = normalize_taxonomy_name(cat_clean)
        created_sector = False
        created_category = False

        with self._tx() as (cur, ph):
            cur.execute("SELECT id, name, normalized_name FROM economic_sectors")
            matched_sector = self._fuzzy_match(sector_norm, [dict(r) for r in cur.fetchall()], threshold=0.88)
            if matched_sector is None:
                cur.execute(
                    f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                    (sector_clean, sector_norm, f"Economic sector covering {sector_clean}"),
                )
                sector_id = int(cur.lastrowid)
                canonical_sector = sector_clean
                created_sector = True
            else:
                sector_id = int(matched_sector["id"])
                canonical_sector = matched_sector["name"]

            cur.execute("SELECT id, sector_id, name, normalized_name, description FROM business_categories")
            matched_cat = self._fuzzy_match(cat_norm, [dict(r) for r in cur.fetchall()], threshold=0.90)
            if matched_cat is None:
                cur.execute(
                    f"""INSERT INTO business_categories (sector_id, name, normalized_name, description, source_scope)
                    VALUES ({ph}, {ph}, {ph}, {ph}, {ph})""",
                    (
                        sector_id,
                        cat_clean,
                        cat_norm,
                        description.strip() or f"Business opportunities in {cat_clean}.",
                        scope,
                    ),
                )
                category_id = int(cur.lastrowid)
                canonical_category = cat_clean
                created_category = True
            else:
                category_id = int(matched_cat["id"])
                canonical_category = matched_cat["name"]

            self._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source="taxonomy_create",
                entity_type="category",
                entity_id=category_id,
                records_synced=1,
                message=f"Category '{canonical_category}' ready under sector '{canonical_sector}'",
            )

        return {
            "sector_id": sector_id,
            "category_id": category_id,
            "economic_sector": canonical_sector,
            "category": canonical_category,
            "created_sector": created_sector,
            "created_category": created_category,
        }

    def create_subcategory_only(
        self,
        category_id_or_name: int | str,
        name: str,
        description: str = "",
        scope: str = "indian",
    ) -> Dict[str, Any]:
        sub_clean = " ".join(str(name).strip().split())
        if not sub_clean:
            raise ValueError("Subcategory name cannot be empty.")
        sub_norm = normalize_taxonomy_name(sub_clean)

        with self._tx() as (cur, ph):
            if isinstance(category_id_or_name, int) or str(category_id_or_name).isdigit():
                cur.execute(
                    f"SELECT bc.id, bc.name, es.name AS sector_name FROM business_categories bc JOIN economic_sectors es ON es.id = bc.sector_id WHERE bc.id = {ph}",
                    (int(category_id_or_name),),
                )
            else:
                cur.execute(
                    f"SELECT bc.id, bc.name, es.name AS sector_name FROM business_categories bc JOIN economic_sectors es ON es.id = bc.sector_id WHERE bc.normalized_name = {ph}",
                    (normalize_taxonomy_name(str(category_id_or_name)),),
                )
            cat_row = cur.fetchone()
            if cat_row is None:
                raise ValueError(f"Parent category '{category_id_or_name}' not found.")

            cat_id = int(cat_row["id"])
            cur.execute(
                f"SELECT id, name, normalized_name FROM business_subcategories WHERE category_id = {ph}",
                (cat_id,),
            )
            matched = self._fuzzy_match(sub_norm, [dict(r) for r in cur.fetchall()], threshold=0.90)
            created = False
            if matched is None:
                cur.execute(
                    f"""INSERT INTO business_subcategories (category_id, name, normalized_name, description, source_scope)
                    VALUES ({ph}, {ph}, {ph}, {ph}, {ph})""",
                    (
                        cat_id,
                        sub_clean,
                        sub_norm,
                        description.strip() or f"Subcategory under {cat_row['name']}: {sub_clean}.",
                        scope,
                    ),
                )
                sub_id = int(cur.lastrowid)
                canonical_sub = sub_clean
                created = True
            else:
                sub_id = int(matched["id"])
                canonical_sub = matched["name"]

            self._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source="taxonomy_create",
                entity_type="subcategory",
                entity_id=sub_id,
                records_synced=1,
                message=f"Subcategory '{canonical_sub}' linked to category '{cat_row['name']}'",
            )

        return {
            "subcategory_id": sub_id,
            "category_id": cat_id,
            "category": cat_row["name"],
            "economic_sector": cat_row["sector_name"],
            "subcategory": canonical_sub,
            "created_subcategory": created,
        }

    def update_idea_approval(self, idea_id: int, approval_status: str) -> bool:
        if approval_status not in {"Approved", "Pending", "Rejected"}:
            raise ValueError(f"Invalid approval_status: {approval_status}")
        with self._tx() as (cur, ph):
            cur.execute(
                f"UPDATE business_ideas SET approval_status = {ph}, updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                (approval_status, int(idea_id)),
            )
            if cur.rowcount == 0:
                return False
            self._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source="approval_update",
                entity_type="business_idea",
                entity_id=int(idea_id),
                records_synced=1,
                message=f"Idea #{idea_id} approval_status updated to {approval_status}",
            )
        return True

    def update_business_idea(self, idea_id: int, updates: Dict[str, Any]) -> bool:
        allowed_fields = {
            "business_name",
            "business_description",
            "scale_of_business",
            "requirement_of_business",
            "investment_required",
            "capital_investment",
            "source_of_finance",
            "bank_loan_facilities",
            "government_policies",
            "government_funds",
            "financial_assistance",
            "government_subsidies",
            "documents_required",
            "area",
            "location",
            "machinery_and_equipment",
            "raw_material_requirement",
            "employment",
            "skills_required",
            "technology_required",
            "ai_implementation",
            "robots_used",
            "verification_status",
            "approval_status",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed_fields and v is not None}
        if not filtered:
            return False

        with self._tx() as (cur, ph):
            sets = ", ".join(f"{k} = {ph}" for k in filtered)
            params = list(filtered.values()) + [int(idea_id)]
            cur.execute(
                f"UPDATE business_ideas SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                tuple(params),
            )
            if cur.rowcount == 0:
                return False
            self._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source="manual_api",
                entity_type="business_idea",
                entity_id=int(idea_id),
                records_synced=1,
                message=f"Updated business idea #{idea_id}",
            )
        return True

    def delete_business_idea(self, idea_id: int) -> bool:
        with self._tx() as (cur, ph):
            cur.execute(f"DELETE FROM business_ideas WHERE id = {ph}", (int(idea_id),))
            if cur.rowcount == 0:
                return False
            self._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source="manual_api",
                entity_type="business_idea",
                entity_id=int(idea_id),
                records_synced=1,
                message=f"Deleted business idea #{idea_id}",
            )
        self.invalidate_cache()
        return True

    def update_category_only(
        self,
        category_id: int,
        name: Optional[str] = None,
        description: Optional[str] = None,
        economic_sector: Optional[str] = None,
    ) -> bool:
        updates: Dict[str, Any] = {}
        if name is not None and name.strip():
            clean = " ".join(name.strip().split())
            updates["name"] = clean
            updates["normalized_name"] = normalize_taxonomy_name(clean)
        if description is not None:
            updates["description"] = description.strip()
        if economic_sector is not None and economic_sector.strip():
            sec_clean = " ".join(economic_sector.strip().split())
            sec_norm = normalize_taxonomy_name(sec_clean)
            with self._tx() as (cur, ph):
                cur.execute(f"SELECT id FROM economic_sectors WHERE normalized_name = {ph}", (sec_norm,))
                sec_row = cur.fetchone()
                if sec_row is None:
                    cur.execute(
                        f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                        (sec_clean, sec_norm, f"Economic sector covering {sec_clean}"),
                    )
                    updates["sector_id"] = int(cur.lastrowid)
                else:
                    updates["sector_id"] = int(sec_row["id"])
        if not updates:
            return False
        with self._tx() as (cur, ph):
            sets = ", ".join(f"{k} = {ph}" for k in updates)
            params = list(updates.values()) + [int(category_id)]
            cur.execute(
                f"UPDATE business_categories SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                tuple(params),
            )
            ok = cur.rowcount > 0
        if ok:
            self.invalidate_cache()
        return ok

    def delete_category_only(self, category_id: int) -> bool:
        with self._tx() as (cur, ph):
            cur.execute(f"DELETE FROM business_categories WHERE id = {ph}", (int(category_id),))
            ok = cur.rowcount > 0
        if ok:
            self.invalidate_cache()
        return ok

    def update_subcategory_only(
        self,
        subcategory_id: int,
        name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> bool:
        updates: Dict[str, Any] = {}
        if name is not None and name.strip():
            clean = " ".join(name.strip().split())
            updates["name"] = clean
            updates["normalized_name"] = normalize_taxonomy_name(clean)
        if description is not None:
            updates["description"] = description.strip()
        if not updates:
            return False
        with self._tx() as (cur, ph):
            sets = ", ".join(f"{k} = {ph}" for k in updates)
            params = list(updates.values()) + [int(subcategory_id)]
            cur.execute(
                f"UPDATE business_subcategories SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                tuple(params),
            )
            ok = cur.rowcount > 0
        if ok:
            self.invalidate_cache()
        return ok

    def delete_subcategory_only(self, subcategory_id: int) -> bool:
        with self._tx() as (cur, ph):
            cur.execute(f"DELETE FROM business_subcategories WHERE id = {ph}", (int(subcategory_id),))
            ok = cur.rowcount > 0
        if ok:
            self.invalidate_cache()
        return ok

    def get_dashboard_statistics(self) -> Dict[str, Any]:
        with self._tx() as (cur, _):
            cur.execute("SELECT COUNT(*) AS c FROM business_ideas")
            total_ideas = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM business_ideas WHERE approval_status = 'Approved'")
            approved_ideas = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM business_ideas WHERE approval_status = 'Pending'")
            pending_ideas = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM business_ideas WHERE record_source = 'ai_generated'")
            ai_generated_ideas = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM business_ideas WHERE record_source IN ('manual', 'excel')")
            manual_or_excel_ideas = int(cur.fetchone()["c"])

            cur.execute("SELECT COUNT(*) AS c FROM economic_sectors")
            total_sectors = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM business_categories")
            total_categories = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM business_subcategories")
            total_subcategories_taxonomy = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(DISTINCT subcategory) AS c FROM business_ideas")
            distinct_idea_subcategories = int(cur.fetchone()["c"])

            cur.execute("SELECT COUNT(*) AS c FROM business_ideas WHERE ai_implementation = 'Yes'")
            ai_enabled_ideas = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM business_ideas WHERE robots_used = 'Yes'")
            robots_enabled_ideas = int(cur.fetchone()["c"])

            cur.execute(
                """SELECT id, excel_sr_no, economic_sector, category, subcategory,
                    COALESCE(NULLIF(business_name, ''), subcategory) AS business_name,
                    scale_of_business, investment_required, location,
                    ai_implementation, robots_used, verification_status,
                    approval_status, record_source, ai_provider, created_at
                FROM business_ideas
                ORDER BY id DESC LIMIT 10"""
            )
            recent_ideas = [
                {**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()
            ]

            cur.execute(
                """SELECT id, batch_id, research_mode, economic_sector, category, subcategory,
                    business_name, new_sector_created, new_category_created, new_subcategory_created,
                    ai_provider, ai_model, status, approval_status, duration_ms, error_message, created_at
                FROM ai_research_logs
                ORDER BY id DESC LIMIT 12"""
            )
            recent_ai_updates = [
                {**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()
            ]

            cur.execute(
                """SELECT id, trigger_source, entity_type, entity_id, records_synced,
                    total_ideas_snapshot, total_categories_snapshot, total_subcategories_snapshot,
                    status, message, created_at
                FROM website_sync_logs
                ORDER BY id DESC LIMIT 10"""
            )
            recent_sync_logs = [
                {**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()
            ]

        return {
            "total_business_ideas": total_ideas,
            "approved_ideas": approved_ideas,
            "pending_ideas": pending_ideas,
            "ai_generated_ideas": ai_generated_ideas,
            "manual_or_excel_ideas": manual_or_excel_ideas,
            "total_economic_sectors": total_sectors,
            "total_categories": total_categories,
            "total_subcategories": total_subcategories_taxonomy,
            "distinct_idea_subcategories": distinct_idea_subcategories,
            "ai_enabled_ideas": ai_enabled_ideas,
            "robots_enabled_ideas": robots_enabled_ideas,
            "recently_added_ideas": recent_ideas,
            "latest_ai_research_updates": recent_ai_updates,
            "latest_website_syncs": recent_sync_logs,
        }

    def query_sectors_detailed(self) -> List[Dict[str, Any]]:
        with self._tx() as (cur, _):
            cur.execute(
                """SELECT es.id, es.name AS economic_sector, es.description,
                    COALESCE(bc_agg.categories_count, 0) AS categories_count,
                    COALESCE(bs_agg.subcategories_count, 0) AS subcategories_count,
                    COALESCE(bi_agg.business_ideas_count, 0) AS business_ideas_count
                FROM economic_sectors es
                LEFT JOIN (
                    SELECT sector_id, COUNT(*) AS categories_count
                    FROM business_categories
                    GROUP BY sector_id
                ) bc_agg ON bc_agg.sector_id = es.id
                LEFT JOIN (
                    SELECT bc.sector_id, COUNT(*) AS subcategories_count
                    FROM business_subcategories bs
                    JOIN business_categories bc ON bc.id = bs.category_id
                    GROUP BY bc.sector_id
                ) bs_agg ON bs_agg.sector_id = es.id
                LEFT JOIN (
                    SELECT sector_id, COUNT(*) AS business_ideas_count
                    FROM business_ideas
                    GROUP BY sector_id
                ) bi_agg ON bi_agg.sector_id = es.id
                ORDER BY business_ideas_count DESC, es.name ASC"""
            )
            sectors = [dict(r) for r in cur.fetchall()]

            cur.execute(
                """SELECT bc.id, bc.sector_id, bc.name, bc.source_scope,
                    COUNT(DISTINCT bi.id) AS ideas_count
                FROM business_categories bc
                LEFT JOIN business_ideas bi ON bi.category_id = bc.id
                GROUP BY bc.id, bc.sector_id, bc.name, bc.source_scope
                ORDER BY ideas_count DESC, bc.name ASC"""
            )
            by_sector: Dict[int, List[Dict[str, Any]]] = {}
            for row in cur.fetchall():
                by_sector.setdefault(int(row["sector_id"]), []).append(dict(row))

            for sec in sectors:
                sec["categories"] = by_sector.get(int(sec["id"]), [])
            return sectors

    def query_categories_detailed(self, sector_filter: str = "All", search: str = "") -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if sector_filter and sector_filter != "All":
            clauses.append("es.name = {ph}")
            params.append(sector_filter)
        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append("(bc.name LIKE {ph} OR bc.description LIKE {ph} OR es.name LIKE {ph})")
            params.extend([like, like, like])

        with self._tx() as (cur, ph):
            formatted = [c.replace("{ph}", ph) for c in clauses]
            where_sql = f"WHERE {' AND '.join(formatted)}" if formatted else ""
            cur.execute(
                f"""SELECT bc.id, bc.name AS category, bc.description, bc.source_scope,
                    es.id AS sector_id, es.name AS economic_sector,
                    COALESCE(bs_agg.subcategories_count, 0) AS subcategories_count,
                    COALESCE(bi_agg.business_ideas_count, 0) AS business_ideas_count,
                    bc.created_at
                FROM business_categories bc
                JOIN economic_sectors es ON es.id = bc.sector_id
                LEFT JOIN (
                    SELECT category_id, COUNT(*) AS subcategories_count
                    FROM business_subcategories
                    GROUP BY category_id
                ) bs_agg ON bs_agg.category_id = bc.id
                LEFT JOIN (
                    SELECT category_id, COUNT(*) AS business_ideas_count
                    FROM business_ideas
                    GROUP BY category_id
                ) bi_agg ON bi_agg.category_id = bc.id
                {where_sql}
                ORDER BY business_ideas_count DESC, bc.id DESC""",
                tuple(params),
            )
            cats = [{**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()]

            cur.execute(
                "SELECT id, category_id, name, source_scope FROM business_subcategories ORDER BY name ASC"
            )
            sub_map: Dict[int, List[Dict[str, Any]]] = {}
            for sr in cur.fetchall():
                sub_map.setdefault(int(sr["category_id"]), []).append(dict(sr))

            for c in cats:
                c["subcategories"] = sub_map.get(int(c["id"]), [])
            return cats

    def query_subcategories_detailed(self, category_filter: str = "All", search: str = "") -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if category_filter and category_filter != "All":
            clauses.append("bc.name = {ph}")
            params.append(category_filter)
        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append("(bs.name LIKE {ph} OR bc.name LIKE {ph} OR es.name LIKE {ph})")
            params.extend([like, like, like])

        with self._tx() as (cur, ph):
            formatted = [c.replace("{ph}", ph) for c in clauses]
            where_sql = f"WHERE {' AND '.join(formatted)}" if formatted else ""
            cur.execute(
                f"""SELECT bs.id, bs.name AS subcategory, bs.description, bs.source_scope,
                    bc.id AS category_id, bc.name AS category,
                    es.id AS sector_id, es.name AS economic_sector,
                    COUNT(DISTINCT bi.id) AS business_ideas_count,
                    bs.created_at
                FROM business_subcategories bs
                JOIN business_categories bc ON bc.id = bs.category_id
                JOIN economic_sectors es ON es.id = bc.sector_id
                LEFT JOIN business_ideas bi ON bi.subcategory_id = bs.id
                {where_sql}
                GROUP BY bs.id, bs.name, bs.description, bs.source_scope, bc.id, bc.name, es.id, es.name, bs.created_at
                ORDER BY business_ideas_count DESC, bs.id DESC""",
                tuple(params),
            )
            return [{**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()]

    def query_business_ideas_detailed(
        self,
        search: str = "",
        sector_filter: str = "All",
        category_filter: str = "All",
        subcategory_filter: str = "All",
        investment_filter: str = "",
        location_filter: str = "",
        scale_filter: str = "All",
        record_source_filter: str = "All",
        approval_filter: str = "Approved",
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []

        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(COALESCE(business_name, '') LIKE {ph} OR category LIKE {ph} OR subcategory LIKE {ph} "
                "OR COALESCE(business_description, '') LIKE {ph} OR location LIKE {ph})"
            )
            params.extend([like, like, like, like, like])
        if sector_filter and sector_filter != "All":
            clauses.append("economic_sector = {ph}")
            params.append(sector_filter)
        if category_filter and category_filter != "All":
            clauses.append("category = {ph}")
            params.append(category_filter)
        if subcategory_filter and subcategory_filter != "All":
            clauses.append("subcategory = {ph}")
            params.append(subcategory_filter)
        if investment_filter.strip() and investment_filter.strip() != "All":
            clauses.append("investment_required LIKE {ph}")
            params.append(f"%{investment_filter.strip()}%")
        if location_filter.strip() and location_filter.strip() != "All":
            clauses.append("location LIKE {ph}")
            params.append(f"%{location_filter.strip()}%")
        if scale_filter and scale_filter != "All":
            clauses.append("scale_of_business LIKE {ph}")
            params.append(f"%{scale_filter.strip()}%")
        if record_source_filter and record_source_filter != "All":
            clauses.append("record_source = {ph}")
            params.append(record_source_filter)
        if approval_filter and approval_filter != "All":
            clauses.append("approval_status = {ph}")
            params.append(approval_filter)

        with self._tx() as (cur, ph):
            formatted = [c.replace("{ph}", ph) for c in clauses]
            where_sql = f"WHERE {' AND '.join(formatted)}" if formatted else ""

            cur.execute(f"SELECT COUNT(*) AS c FROM business_ideas {where_sql}", tuple(params))
            total = int(cur.fetchone()["c"])

            query_params = list(params) + [int(limit), int(offset)]
            cur.execute(
                f"""SELECT id, excel_sr_no, sector_id, category_id, subcategory_id,
                    economic_sector, category, subcategory,
                    COALESCE(NULLIF(business_name, ''), subcategory) AS business_name,
                    COALESCE(business_description, '') AS business_description,
                    scale_of_business, requirement_of_business, investment_required, capital_investment,
                    source_of_finance, bank_loan_facilities, government_policies, government_funds,
                    financial_assistance, government_subsidies, documents_required, area, location,
                    machinery_and_equipment, raw_material_requirement, employment, skills_required,
                    technology_required, ai_implementation, robots_used,
                    verification_status, approval_status, record_source, ai_provider, ai_model,
                    batch_id, created_at, updated_at
                FROM business_ideas
                {where_sql}
                ORDER BY id DESC
                LIMIT {ph} OFFSET {ph}""",
                tuple(query_params),
            )
            items = [
                {
                    **dict(r),
                    "created_at": str(r["created_at"] or ""),
                    "updated_at": str(r["updated_at"] or ""),
                }
                for r in cur.fetchall()
            ]
        return {"total": total, "count": len(items), "items": items}

    def get_business_idea_by_id(self, idea_id: int) -> Optional[Dict[str, Any]]:
        with self._tx() as (cur, ph):
            cur.execute(
                f"""SELECT id, excel_sr_no, sector_id, category_id, subcategory_id,
                    economic_sector, category, subcategory,
                    COALESCE(NULLIF(business_name, ''), subcategory) AS business_name,
                    COALESCE(business_description, '') AS business_description,
                    scale_of_business, requirement_of_business, investment_required, capital_investment,
                    source_of_finance, bank_loan_facilities, government_policies, government_funds,
                    financial_assistance, government_subsidies, documents_required, area, location,
                    machinery_and_equipment, raw_material_requirement, employment, skills_required,
                    technology_required, ai_implementation, robots_used,
                    verification_status, approval_status, record_source, ai_provider, ai_model,
                    batch_id, created_at, updated_at
                FROM business_ideas WHERE id = {ph}""",
                (int(idea_id),),
            )
            row = cur.fetchone()
            if row is None:
                return None
            item = dict(row)
            item["created_at"] = str(item.get("created_at") or "")
            item["updated_at"] = str(item.get("updated_at") or "")
            cur.execute(
                f"SELECT information_field, source_name, source_url, verification_status, research_date FROM research_sources WHERE business_idea_id = {ph}",
                (int(idea_id),),
            )
            item["sources"] = [{**dict(s), "research_date": str(s["research_date"] or "")} for s in cur.fetchall()]
            return item

    def query_ai_research_logs(self, status_filter: str = "All", limit: int = 100) -> List[Dict[str, Any]]:
        with self._tx() as (cur, ph):
            if status_filter and status_filter != "All":
                cur.execute(
                    f"""SELECT id, batch_id, business_idea_id, research_mode, economic_sector, category, subcategory,
                        business_name, new_sector_created, new_category_created, new_subcategory_created,
                        ai_provider, ai_model, status, verification_status, approval_status,
                        duration_ms, error_message, warnings_json, created_at
                    FROM ai_research_logs WHERE status = {ph} ORDER BY id DESC LIMIT {ph}""",
                    (status_filter, int(limit)),
                )
            else:
                cur.execute(
                    f"""SELECT id, batch_id, business_idea_id, research_mode, economic_sector, category, subcategory,
                        business_name, new_sector_created, new_category_created, new_subcategory_created,
                        ai_provider, ai_model, status, verification_status, approval_status,
                        duration_ms, error_message, warnings_json, created_at
                    FROM ai_research_logs ORDER BY id DESC LIMIT {ph}""",
                    (int(limit),),
                )
            return [{**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()]

    def query_website_sync_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._tx() as (cur, ph):
            cur.execute(
                f"""SELECT id, trigger_source, batch_id, entity_type, entity_id, records_synced,
                    total_ideas_snapshot, total_categories_snapshot, total_subcategories_snapshot,
                    status, message, created_at
                FROM website_sync_logs ORDER BY id DESC LIMIT {ph}""",
                (int(limit),),
            )
            return [{**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()]

    def create_database_backup(self, backup_dir: Optional[Path] = None, max_ideas: int = 5000) -> Dict[str, Any]:
        """Create a consistent timestamped JSON backup of taxonomy, recent ideas, and audit logs."""
        settings = get_settings()
        target_dir = (backup_dir or settings.backup_dir) / "db_backups"
        target_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = target_dir / f"business_matrix_backup_{ts}.json"

        with self._tx() as (cur, ph):
            cur.execute("SELECT * FROM economic_sectors ORDER BY id ASC")
            sectors = [dict(r) for r in cur.fetchall()]
            cur.execute("SELECT * FROM business_categories ORDER BY id ASC")
            categories = [dict(r) for r in cur.fetchall()]
            cur.execute("SELECT * FROM business_subcategories ORDER BY id ASC")
            subcategories = [dict(r) for r in cur.fetchall()]
            cur.execute(
                f"SELECT * FROM business_ideas ORDER BY id DESC LIMIT {ph}",
                (int(max_ideas),),
            )
            ideas = [dict(r) for r in cur.fetchall()]
            cur.execute("SELECT * FROM ai_research_logs ORDER BY id DESC LIMIT 1000")
            ai_logs = [dict(r) for r in cur.fetchall()]
            cur.execute("SELECT * FROM website_sync_logs ORDER BY id DESC LIMIT 1000")
            sync_logs = [dict(r) for r in cur.fetchall()]

        payload = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "counts": {
                "economic_sectors": len(sectors),
                "business_categories": len(categories),
                "business_subcategories": len(subcategories),
                "business_ideas_exported": len(ideas),
            },
            "economic_sectors": sectors,
            "business_categories": categories,
            "business_subcategories": subcategories,
            "business_ideas": ideas,
            "ai_research_logs": ai_logs,
            "website_sync_logs": sync_logs,
        }
        backup_path.write_text(json.dumps(payload, default=str, indent=2, ensure_ascii=False), encoding="utf-8")

        with self._tx() as (cur, ph):
            self._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source="database_backup",
                entity_type="dashboard",
                entity_id=None,
                records_synced=len(ideas),
                message=f"Created DB backup {backup_path.name}",
            )

        return {
            "backup_file": str(backup_path),
            "filename": backup_path.name,
            "size_bytes": backup_path.stat().st_size,
            "counts": payload["counts"],
        }

    @staticmethod
    def list_database_backups(backup_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
        settings = get_settings()
        target_dir = (backup_dir or settings.backup_dir) / "db_backups"
        if not target_dir.exists():
            return []
        files = sorted(target_dir.glob("business_matrix_backup_*.json"), reverse=True)
        return [
            {
                "filename": f.name,
                "size_bytes": f.stat().st_size,
                "created_at": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
            for f in files[:25]
        ]

    # =========================================================================
    # SECTION 1 (INDIAN BUSINESS IDEAS) DEDICATED QUERY & UPLOAD LOG METHODS
    # =========================================================================

    @staticmethod
    def _clean_date_iso(raw_val: str) -> str:
        text = str(raw_val or "").strip()
        if not text:
            return date.today().isoformat()
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d"):
            try:
                return datetime.strptime(text[:10], fmt).date().isoformat()
            except ValueError:
                continue
        return date.today().isoformat()

    def validate_indian_excel_rows(self, rows: List[Dict[str, str]]) -> Dict[str, Any]:
        """Dry-run validate & deduplicate Indian rows against `business_ideas` without inserting."""
        valid_count = 0
        duplicates = 0
        failed_records: List[Dict[str, Any]] = []
        valid_sample: List[Dict[str, Any]] = []

        with self._tx() as (cur, _):
            cur.execute("SELECT record_hash FROM business_ideas")
            existing_hashes = {r["record_hash"] for r in cur.fetchall()}

        seen_in_file: set[str] = set()
        for row_idx, row in enumerate(rows, start=2):
            category = " ".join(str(row.get("category") or "").strip().split())
            subcategory = " ".join(str(row.get("subcategory") or "").strip().split())
            business_name = " ".join(str(row.get("business_name") or subcategory).strip().split())
            if not category or not (subcategory or business_name):
                failed_records.append(
                    {
                        "row": row_idx,
                        "business_name": business_name or "",
                        "category": category or "",
                        "reason": "Missing required Category or Subcategory/Business Name",
                    }
                )
                continue
            if not subcategory:
                subcategory = business_name

            rec_hash = compute_india_idea_fingerprint(category, subcategory, business_name)
            if rec_hash in existing_hashes or rec_hash in seen_in_file:
                duplicates += 1
                continue
            seen_in_file.add(rec_hash)
            valid_count += 1
            if len(valid_sample) < 50:
                loc_raw = str(row.get("location") or "").strip()
                src_state, src_city = extract_indian_state_city(
                    loc_raw,
                    explicit_state=str(row.get("source_state") or ""),
                    explicit_city=str(row.get("source_city") or ""),
                )
                valid_sample.append(
                    {
                        "row": row_idx,
                        "business_name": business_name,
                        "category": category,
                        "subcategory": subcategory,
                        "source_state": src_state,
                        "source_city": src_city,
                    }
                )

        return {
            "total_rows": len(rows),
            "valid_count": valid_count,
            "duplicate_count": duplicates,
            "failed_count": len(failed_records),
            "failed_records": failed_records,
            "valid_sample": valid_sample,
        }

    def save_indian_excel_rows_bulk(
        self,
        rows: List[Dict[str, str]],
        batch_id: str,
        filename: str,
    ) -> Dict[str, Any]:
        """Validate, clean, deduplicate, and bulk-insert Indian Excel/CSV rows ONLY into `business_ideas`."""
        inserted = 0
        duplicates = 0
        failed_records: List[Dict[str, Any]] = []
        succeeded_records: List[Dict[str, Any]] = []

        with self._tx() as (cur, ph):
            cur.execute("SELECT record_hash FROM business_ideas")
            existing_hashes = {r["record_hash"] for r in cur.fetchall()}

            cur.execute("SELECT id, name, normalized_name FROM economic_sectors")
            sector_cache: Dict[str, Tuple[int, str]] = {
                r["normalized_name"]: (int(r["id"]), r["name"]) for r in cur.fetchall()
            }
            cur.execute("SELECT id, sector_id, name, normalized_name FROM business_categories")
            cat_cache: Dict[str, Tuple[int, int, str]] = {
                r["normalized_name"]: (int(r["id"]), int(r["sector_id"]), r["name"]) for r in cur.fetchall()
            }
            cur.execute("SELECT id, category_id, name, normalized_name FROM business_subcategories")
            sub_cache: Dict[Tuple[int, str], Tuple[int, str]] = {
                (int(r["category_id"]), r["normalized_name"]): (int(r["id"]), r["name"]) for r in cur.fetchall()
            }

            cur.execute(
                "SELECT COALESCE(MAX(CAST(excel_sr_no AS UNSIGNED)), 0) AS m FROM business_ideas"
                if not self.is_sqlite
                else "SELECT COALESCE(MAX(CAST(excel_sr_no AS INTEGER)), 0) AS m FROM business_ideas"
            )
            next_sr_counter = int(cur.fetchone()["m"] or 0)

            insert_sql = f"""INSERT INTO business_ideas (
                excel_sr_no, record_hash, sector_id, category_id, subcategory_id,
                economic_sector, category, subcategory, business_name, business_description, business_type,
                scale_of_business, requirement_of_business, investment_required, capital_investment,
                source_of_finance, bank_loan_facilities, government_policies, government_funds,
                financial_assistance, government_subsidies, documents_required, area, location,
                source_state, source_city,
                machinery_and_equipment, raw_material_requirement, employment, skills_required,
                technology_required, ai_implementation, robots_used, source_url, research_date,
                verification_status, approval_status, record_source, ai_provider, ai_model,
                workbook_path, excel_row_number, batch_id
            ) VALUES ({', '.join([ph] * 43)})"""

            batch_params: List[Tuple[Any, ...]] = []

            for row_idx, row in enumerate(rows, start=2):
                category = " ".join(str(row.get("category") or "").strip().split())
                subcategory = " ".join(str(row.get("subcategory") or "").strip().split())
                business_name = " ".join(str(row.get("business_name") or subcategory).strip().split())
                if not category or not (subcategory or business_name):
                    failed_records.append(
                        {
                            "row": row_idx,
                            "business_name": business_name or "",
                            "category": category or "",
                            "reason": "Missing required category or subcategory/business_name",
                        }
                    )
                    continue
                if not subcategory:
                    subcategory = business_name

                rec_hash = compute_india_idea_fingerprint(category, subcategory, business_name)
                if rec_hash in existing_hashes:
                    duplicates += 1
                    continue

                ai_val = str(row.get("ai_implementation") or "No").strip().lower()
                rob_val = str(row.get("robots_used") or "No").strip().lower()
                ai_bin = "Yes" if ai_val in {"yes", "y", "true", "1"} or ai_val.startswith("yes") else "No"
                rob_bin = "Yes" if rob_val in {"yes", "y", "true", "1"} or rob_val.startswith("yes") else "No"

                loc_raw = str(row.get("location") or "").strip()
                src_state, src_city = extract_indian_state_city(
                    loc_raw,
                    explicit_state=str(row.get("source_state") or ""),
                    explicit_city=str(row.get("source_city") or ""),
                )
                if not loc_raw:
                    loc_raw = f"{src_city}, {src_state}"

                # Resolve taxonomy via in-memory cache + DB fallback
                sector_clean = infer_economic_sector(category, str(row.get("economic_sector") or ""))
                sector_norm = normalize_taxonomy_name(sector_clean)
                if sector_norm not in sector_cache:
                    cur.execute(
                        f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                        (sector_clean, sector_norm, f"Economic sector covering {sector_clean}"),
                    )
                    sector_cache[sector_norm] = (int(cur.lastrowid), sector_clean)
                sector_id, sector_name = sector_cache[sector_norm]

                cat_norm = normalize_taxonomy_name(category)
                if cat_norm not in cat_cache:
                    cur.execute(
                        f"""INSERT INTO business_categories (sector_id, name, normalized_name, description, source_scope)
                        VALUES ({ph}, {ph}, {ph}, {ph}, {ph})""",
                        (sector_id, category, cat_norm, f"Business opportunities in {category}.", "indian"),
                    )
                    cat_cache[cat_norm] = (int(cur.lastrowid), sector_id, category)
                cat_id, _cat_sec_id, cat_name = cat_cache[cat_norm]

                sub_norm = normalize_taxonomy_name(subcategory)
                sub_key = (cat_id, sub_norm)
                if sub_key not in sub_cache:
                    cur.execute(
                        f"""INSERT INTO business_subcategories (category_id, name, normalized_name, description, source_scope)
                        VALUES ({ph}, {ph}, {ph}, {ph}, {ph})""",
                        (cat_id, subcategory, sub_norm, f"Subcategory under {cat_name}: {subcategory}.", "indian"),
                    )
                    sub_cache[sub_key] = (int(cur.lastrowid), subcategory)
                sub_id, sub_name = sub_cache[sub_key]

                sr_no = str(row.get("sr_no") or "").strip()
                if not sr_no:
                    next_sr_counter += 1
                    sr_no = str(next_sr_counter)

                rdate = self._clean_date_iso(row.get("research_date") or "")
                gov_schemes = str(row.get("government_schemes") or "").strip()
                gov_policies = str(row.get("government_policies") or gov_schemes or UNVERIFIED_MARKER).strip()

                batch_params.append(
                    (
                        sr_no[:64],
                        rec_hash,
                        sector_id,
                        cat_id,
                        sub_id,
                        sector_name[:255],
                        cat_name[:255],
                        sub_name[:255],
                        business_name[:255],
                        str(row.get("business_description") or UNVERIFIED_MARKER),
                        str(row.get("business_type") or row.get("scale_of_business") or "MSME Venture")[:150],
                        str(row.get("scale_of_business") or "Micro (MSME)"),
                        str(row.get("requirement_of_business") or row.get("business_requirements") or UNVERIFIED_MARKER),
                        str(row.get("investment_required") or UNVERIFIED_MARKER),
                        str(row.get("capital_investment") or UNVERIFIED_MARKER),
                        str(row.get("source_of_finance") or UNVERIFIED_MARKER),
                        str(row.get("bank_loan_facilities") or UNVERIFIED_MARKER),
                        gov_policies,
                        str(row.get("government_funds") or UNVERIFIED_MARKER),
                        str(row.get("financial_assistance") or UNVERIFIED_MARKER),
                        str(row.get("government_subsidies") or UNVERIFIED_MARKER),
                        str(row.get("documents_required") or UNVERIFIED_MARKER),
                        str(row.get("area") or UNVERIFIED_MARKER),
                        loc_raw,
                        src_state[:120],
                        src_city[:150],
                        str(row.get("machinery_and_equipment") or row.get("machinery_equipment") or UNVERIFIED_MARKER),
                        str(row.get("raw_material_requirement") or row.get("raw_material") or UNVERIFIED_MARKER),
                        str(row.get("employment") or UNVERIFIED_MARKER),
                        str(row.get("skills_required") or UNVERIFIED_MARKER),
                        str(row.get("technology_required") or UNVERIFIED_MARKER),
                        ai_bin,
                        rob_bin,
                        str(row.get("source_url") or ""),
                        rdate,
                        "Verified",
                        "Approved",
                        "excel",
                        "excel_upload",
                        "indian_excel_import",
                        filename[:512],
                        row_idx,
                        batch_id[:64],
                    )
                )
                existing_hashes.add(rec_hash)
                inserted += 1
                if len(succeeded_records) < 100:
                    succeeded_records.append(
                        {
                            "row": row_idx,
                            "sr_no": sr_no,
                            "business_name": business_name,
                            "economic_sector": sector_name,
                            "category": cat_name,
                            "subcategory": sub_name,
                            "source_state": src_state,
                            "source_city": src_city,
                        }
                    )

                if len(batch_params) >= 500:
                    cur.executemany(insert_sql, batch_params)
                    batch_params.clear()

            if batch_params:
                cur.executemany(insert_sql, batch_params)

            self._insert_sync_log(
                cur=cur,
                ph=ph,
                trigger_source="indian_excel_upload",
                entity_type="business_idea",
                entity_id=None,
                records_synced=inserted,
                message=f"Uploaded '{filename}': {inserted} inserted, {duplicates} duplicates, {len(failed_records)} failed",
                batch_id=batch_id,
            )

        self.invalidate_cache()
        return {
            "inserted": inserted,
            "duplicates": duplicates,
            "failed_count": len(failed_records),
            "failed_records": failed_records,
            "succeeded_records": succeeded_records,
        }

    def record_excel_upload(
        self,
        section: str,
        filename: str,
        file_type: str,
        total_rows: int,
        inserted_count: int,
        duplicate_count: int,
        failed_count: int,
        failed_records: List[Dict[str, Any]],
        status: str = "COMPLETED",
        error_message: Optional[str] = None,
    ) -> int:
        with self._tx() as (cur, ph):
            cur.execute(
                f"""INSERT INTO excel_upload_logs (
                    section, filename, file_type, total_rows, inserted_count,
                    duplicate_count, failed_count, failed_records_json, status, error_message
                ) VALUES ({', '.join([ph] * 10)})""",
                (
                    section,
                    filename[:255],
                    file_type[:16],
                    int(total_rows),
                    int(inserted_count),
                    int(duplicate_count),
                    int(failed_count),
                    json.dumps(failed_records[:200], ensure_ascii=False),
                    status,
                    error_message,
                ),
            )
            upload_id = int(cur.lastrowid)
        self.invalidate_cache()
        return upload_id

    def query_upload_history(self, section: str = "All", limit: int = 50) -> List[Dict[str, Any]]:
        with self._tx() as (cur, ph):
            if section and section != "All":
                cur.execute(
                    f"""SELECT id, section, filename, file_type, total_rows, inserted_count,
                        duplicate_count, failed_count, failed_records_json, status, error_message, created_at
                    FROM excel_upload_logs WHERE section = {ph} ORDER BY id DESC LIMIT {ph}""",
                    (section, int(limit)),
                )
            else:
                cur.execute(
                    f"""SELECT id, section, filename, file_type, total_rows, inserted_count,
                        duplicate_count, failed_count, failed_records_json, status, error_message, created_at
                    FROM excel_upload_logs ORDER BY id DESC LIMIT {ph}""",
                    (int(limit),),
                )
            items: List[Dict[str, Any]] = []
            for r in cur.fetchall():
                d = dict(r)
                d["created_at"] = str(d["created_at"] or "")
                try:
                    d["failed_records"] = json.loads(d.get("failed_records_json") or "[]")
                except Exception:
                    d["failed_records"] = []
                items.append(d)
            return items

    def get_india_statistics(self) -> Dict[str, Any]:
        """KPIs and breakdowns exclusively for Section 1 (`indian_business_ideas` / `business_ideas`)."""
        cached = self._cache_get("india_statistics")
        if cached is not None:
            return cached
        with self._tx() as (cur, _):
            recent_cond = (
                "date(created_at) >= date('now', '-7 days')"
                if self.is_sqlite
                else (
                    "created_at >= NOW() - INTERVAL '7 days'"
                    if self.is_postgres
                    else "created_at >= DATE_SUB(NOW(), INTERVAL 7 DAY)"
                )
            )
            cur.execute(
                f"""SELECT
                    COUNT(*) AS total_ideas,
                    SUM(CASE WHEN investment_required <> '' AND investment_required <> 'Information Not Verified' THEN 1 ELSE 0 END) AS investment_opportunities,
                    SUM(CASE WHEN {recent_cond} THEN 1 ELSE 0 END) AS recently_added_count,
                    SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) AS ai_enabled,
                    SUM(CASE WHEN robots_used = 'Yes' THEN 1 ELSE 0 END) AS robots_used,
                    SUM(CASE WHEN LOWER(scale_of_business) LIKE '%micro%' THEN 1 ELSE 0 END) AS micro_cnt,
                    SUM(CASE WHEN LOWER(scale_of_business) LIKE '%small%' THEN 1 ELSE 0 END) AS small_cnt,
                    SUM(CASE WHEN LOWER(scale_of_business) LIKE '%medium%' THEN 1 ELSE 0 END) AS med_cnt
                FROM business_ideas"""
            )
            agg = dict(cur.fetchone() or {})
            total_ideas = int(agg.get("total_ideas") or 0)
            investment_opportunities = int(agg.get("investment_opportunities") or 0)
            recently_added_count = int(agg.get("recently_added_count") or 0)
            ai_enabled = int(agg.get("ai_enabled") or 0)
            robots_used = int(agg.get("robots_used") or 0)
            micro_cnt = int(agg.get("micro_cnt") or 0)
            small_cnt = int(agg.get("small_cnt") or 0)
            med_cnt = int(agg.get("med_cnt") or 0)

            cur.execute("SELECT COUNT(DISTINCT category) AS c FROM business_ideas WHERE category <> ''")
            total_categories = int(cur.fetchone()["c"] or 0)
            cur.execute("SELECT COUNT(DISTINCT subcategory) AS c FROM business_ideas WHERE subcategory <> ''")
            total_subcategories = int(cur.fetchone()["c"] or 0)

            cur.execute(
                """SELECT category, COUNT(*) AS total,
                    SUM(CASE WHEN LOWER(scale_of_business) LIKE '%micro%' THEN 1 ELSE 0 END) AS micro,
                    SUM(CASE WHEN LOWER(scale_of_business) LIKE '%small%' THEN 1 ELSE 0 END) AS small,
                    SUM(CASE WHEN LOWER(scale_of_business) LIKE '%medium%' THEN 1 ELSE 0 END) AS medium,
                    SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) AS ai,
                    SUM(CASE WHEN robots_used = 'Yes' THEN 1 ELSE 0 END) AS robots
                FROM business_ideas
                WHERE category <> ''
                GROUP BY category
                ORDER BY total DESC
                LIMIT 10"""
            )
            top_categories = [
                {
                    "category": r["category"],
                    "total": int(r["total"] or 0),
                    "micro": int(r["micro"] or 0),
                    "small": int(r["small"] or 0),
                    "medium": int(r["medium"] or 0),
                    "ai": int(r["ai"] or 0),
                    "robots": int(r["robots"] or 0),
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                """SELECT id, excel_sr_no AS sr_no, COALESCE(NULLIF(business_name, ''), subcategory) AS business_name,
                    COALESCE(economic_sector, '') AS economic_sector, category, subcategory,
                    COALESCE(NULLIF(business_type, ''), scale_of_business) AS business_type,
                    scale_of_business, investment_required,
                    COALESCE(source_state, '') AS source_state, COALESCE(source_city, '') AS source_city,
                    ai_implementation, robots_used, created_at
                FROM business_ideas ORDER BY id DESC LIMIT 10"""
            )
            recent_ideas = [{**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()]

            cur.execute(
                """SELECT DISTINCT economic_sector FROM business_ideas
                WHERE economic_sector IS NOT NULL AND economic_sector <> '' ORDER BY economic_sector ASC"""
            )
            sectors = [r["economic_sector"] for r in cur.fetchall()]
            total_sectors = len(sectors)

            cur.execute(
                """SELECT DISTINCT business_type
                FROM business_ideas
                WHERE business_type IS NOT NULL AND business_type <> ''
                ORDER BY business_type ASC LIMIT 50"""
            )
            business_types = [r["business_type"] for r in cur.fetchall()] or ["Micro (MSME)", "Small (MSME)", "Medium (MSME)"]

        ai_pct = round((ai_enabled / total_ideas) * 100.0, 2) if total_ideas > 0 else 0.0
        robot_pct = round((robots_used / total_ideas) * 100.0, 2) if total_ideas > 0 else 0.0
        return self._cache_set("india_statistics", {
            "table": "business_ideas",
            "total_indian_ideas": total_ideas,
            "total_categories": total_categories,
            "total_subcategories": total_subcategories,
            "total_economic_sectors": total_sectors,
            "total_investment_opportunities": investment_opportunities,
            "recently_added_count": recently_added_count,
            "micro_cnt": micro_cnt,
            "small_cnt": small_cnt,
            "med_cnt": med_cnt,
            "ai_enabled": ai_enabled,
            "non_ai": max(0, total_ideas - ai_enabled),
            "robots_used": robots_used,
            "non_robots": max(0, total_ideas - robots_used),
            "ai_pct": ai_pct,
            "robot_pct": robot_pct,
            "top_categories": top_categories,
            "scales": [
                {"scale": "Micro", "count": micro_cnt},
                {"scale": "Small", "count": small_cnt},
                {"scale": "Medium", "count": med_cnt},
            ],
            "sectors": sectors,
            "business_types": business_types,
            "recently_added_ideas": recent_ideas,
        })

    def query_india_categories(self, sector_filter: str = "All", scale_filter: str = "All") -> List[Dict[str, Any]]:
        scale_clean = str(scale_filter or "All").strip() or "All"
        cache_key = f"india_cats:{sector_filter}:{scale_clean}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        clauses: List[str] = ["category IS NOT NULL", "category <> ''"]
        params: List[Any] = []
        if sector_filter and sector_filter != "All":
            clauses.append("economic_sector = {ph}")
            params.append(sector_filter)
        if scale_clean and scale_clean != "All":
            clauses.append("LOWER(scale_of_business) LIKE {ph}")
            params.append(f"%{scale_clean.lower()}%")
        with self._tx() as (cur, ph):
            where_sql = "WHERE " + " AND ".join(c.replace("{ph}", ph) for c in clauses)
            sec_expr = "economic_sector" if (sector_filter and sector_filter != "All") else "MAX(COALESCE(economic_sector, '')) AS economic_sector"
            group_cols = "category, economic_sector" if (sector_filter and sector_filter != "All") else "category"
            cur.execute(
                f"""SELECT category, {sec_expr}, COUNT(*) AS total_ideas,
                    COUNT(DISTINCT subcategory) AS subcategories_count,
                    SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) AS ai_enabled
                FROM business_ideas
                {where_sql}
                GROUP BY {group_cols}
                ORDER BY total_ideas DESC, category ASC""",
                tuple(params),
            )
            return self._cache_set(
                cache_key,
                [
                    {
                        "category": r["category"],
                        "economic_sector": r["economic_sector"],
                        "total_ideas": int(r["total_ideas"] or 0),
                        "subcategories_count": int(r["subcategories_count"] or 0),
                        "ai_enabled": int(r["ai_enabled"] or 0),
                    }
                    for r in cur.fetchall()
                ],
            )

    def query_india_subcategories(
        self,
        category_filter: str = "All",
        limit: int = 200,
        sector_filter: str = "All",
        search: str = "",
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        return self.query_india_subcategories_paginated(
            sector_filter=sector_filter,
            category_filter=category_filter,
            search=search,
            limit=limit,
            offset=offset,
        )["subcategories"]

    def query_india_subcategories_paginated(
        self,
        sector_filter: str = "All",
        category_filter: str = "All",
        search: str = "",
        limit: int = 200,
        offset: int = 0,
        scale_filter: str = "All",
        allowed_categories: Optional[List[str]] = None,
        allowed_pairs: Optional[List[Tuple[str, str]]] = None,
    ) -> Dict[str, Any]:
        search_clean = str(search or "").strip()
        scale_clean = str(scale_filter or "All").strip() or "All"
        has_acl = allowed_categories is not None or allowed_pairs is not None
        cache_key = f"india_subs_p:{sector_filter}:{category_filter}:{search_clean}:{scale_clean}:{limit}:{offset}"
        if not has_acl:
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        clauses: List[str] = ["subcategory IS NOT NULL", "subcategory <> ''"]
        params: List[Any] = []
        if sector_filter and sector_filter != "All":
            clauses.append("economic_sector = {ph}")
            params.append(sector_filter)
        if category_filter and category_filter != "All":
            clauses.append("LOWER(TRIM(category)) = LOWER(TRIM({ph}))")
            params.append(category_filter)
        if scale_clean and scale_clean != "All":
            clauses.append("LOWER(scale_of_business) LIKE {ph}")
            params.append(f"%{scale_clean.lower()}%")
        if search_clean:
            like = f"%{search_clean}%"
            clauses.append("(subcategory LIKE {ph} OR business_name LIKE {ph} OR category LIKE {ph} OR economic_sector LIKE {ph})")
            params.extend([like, like, like, like])
        append_subscription_acl_clauses(clauses, params, allowed_categories, allowed_pairs)

        with self._tx() as (cur, ph):
            where_sql = "WHERE " + " AND ".join(c.replace("{ph}", ph) for c in clauses)
            cur.execute(
                f"SELECT COUNT(*) AS c FROM (SELECT 1 FROM business_ideas {where_sql} GROUP BY subcategory, category) t",
                tuple(params),
            )
            cnt_row = cur.fetchone()
            total = int(cnt_row["c"] or 0) if cnt_row else 0

            q_params = list(params) + [int(limit), int(offset)]
            cur.execute(
                f"""SELECT subcategory, category, MAX(COALESCE(economic_sector, '')) AS economic_sector,
                    COUNT(*) AS total_ideas
                FROM business_ideas
                {where_sql}
                GROUP BY subcategory, category
                ORDER BY economic_sector ASC, subcategory ASC
                LIMIT {ph} OFFSET {ph}""",
                tuple(q_params),
            )
            rows = [dict(r) for r in cur.fetchall()]
            result = {"total": total, "count": len(rows), "subcategories": rows}
            if has_acl:
                return result
            return self._cache_set(cache_key, result)

    def pick_india_subcategories_for_subscription(
        self,
        categories_filter: Optional[List[str]] = None,
        scale_filter: str = "All",
        limit: int = 25,
    ) -> List[Dict[str, str]]:
        """Return up to `limit` India (category, subcategory) pairs matching optional category/scale filters."""
        cap = max(0, int(limit or 0))
        if cap <= 0:
            return []
        clauses: List[str] = [
            "category IS NOT NULL", "category <> ''",
            "subcategory IS NOT NULL", "subcategory <> ''",
        ]
        params: List[Any] = []
        if categories_filter:
            append_subscription_acl_clauses(clauses, params, allowed_categories=categories_filter)
        scale_clean = str(scale_filter or "All").strip()
        if scale_clean and scale_clean != "All":
            clauses.append("LOWER(scale_of_business) LIKE {ph}")
            params.append(f"%{scale_clean.lower()}%")
        with self._tx() as (cur, ph):
            where_sql = "WHERE " + " AND ".join(c.replace("{ph}", ph) for c in clauses)
            cur.execute(
                f"""SELECT category, subcategory, COUNT(*) AS cnt
                FROM business_ideas
                {where_sql}
                GROUP BY category, subcategory
                ORDER BY cnt DESC, category ASC, subcategory ASC""",
                tuple(params),
            )
            rows = [dict(r) for r in cur.fetchall()]
        return pick_round_robin_subcategories(rows, cap, "india")

    def query_india_locations(self) -> Dict[str, Any]:
        cached = self._cache_get("india_locations")
        if cached is not None:
            return cached
        with self._tx() as (cur, _):
            cur.execute(
                """SELECT source_state AS state, COUNT(*) AS total_ideas,
                    COUNT(DISTINCT category) AS categories_count
                FROM business_ideas
                WHERE source_state IS NOT NULL AND source_state <> ''
                GROUP BY source_state
                ORDER BY total_ideas DESC, source_state ASC"""
            )
            states = [dict(r) for r in cur.fetchall()]

            cur.execute(
                """SELECT source_city AS city, MAX(COALESCE(source_state, '')) AS state, COUNT(*) AS total_ideas,
                    COUNT(DISTINCT category) AS categories_count
                FROM business_ideas
                WHERE source_city IS NOT NULL AND source_city <> ''
                GROUP BY source_city
                ORDER BY total_ideas DESC, source_city ASC LIMIT 50"""
            )
            cities = [dict(r) for r in cur.fetchall()]
        return self._cache_set("india_locations", {"states": states, "cities": cities})

    def get_india_filter_options(self) -> Dict[str, Any]:
        """Return dynamic distinct filter options from `business_ideas` for India Opportunity Explorer."""
        cached = self._cache_get("india_filter_options")
        if cached is not None:
            return cached
        with self._tx() as (cur, _):
            if self.is_sqlite:
                area_sql = """SELECT TRIM(area) AS area_label, COUNT(*) AS cnt
                FROM business_ideas
                WHERE area IS NOT NULL AND area <> '' AND area <> 'Information Not Verified'
                GROUP BY area_label
                ORDER BY cnt DESC
                LIMIT 25"""
            elif self.is_postgres:
                area_sql = """SELECT DISTINCT TRIM(SPLIT_PART(area, '(', 1)) AS area_label, COUNT(*) AS cnt
                FROM business_ideas
                WHERE area IS NOT NULL AND area <> '' AND area <> 'Information Not Verified'
                GROUP BY area_label
                ORDER BY cnt DESC
                LIMIT 25"""
            else:
                area_sql = """SELECT DISTINCT TRIM(SUBSTRING_INDEX(area, '(', 1)) AS area_label, COUNT(*) AS cnt
                FROM business_ideas
                WHERE area IS NOT NULL AND area <> '' AND area <> 'Information Not Verified'
                GROUP BY area_label
                ORDER BY cnt DESC
                LIMIT 25"""
            cur.execute(area_sql)
            areas = [str(r["area_label"]).strip()[:90] for r in cur.fetchall() if r["area_label"] and str(r["area_label"]).strip()]

            cur.execute(
                """SELECT investment_required, COUNT(*) AS cnt
                FROM business_ideas
                WHERE investment_required IS NOT NULL AND investment_required <> '' AND investment_required <> 'Information Not Verified'
                GROUP BY investment_required
                ORDER BY cnt DESC
                LIMIT 20"""
            )
            inv_samples = [str(r["investment_required"]).strip() for r in cur.fetchall() if r["investment_required"] and str(r["investment_required"]).strip()]

            cur.execute("SELECT DISTINCT source_of_finance FROM business_ideas WHERE source_of_finance IS NOT NULL AND source_of_finance <> '' LIMIT 50")
            fin_blob = " ".join(str(r["source_of_finance"]) for r in cur.fetchall()).lower()
            finance_candidates = [
                "CGTMSE", "MUDRA", "PMEGP", "CMEGP", "SIDBI", "EXIM Bank",
                "Stand-Up India", "Promoter", "Bank Term Loan", "State Subsidy", "Angel Equity",
            ]
            finance_sources = [f for f in finance_candidates if f.lower() in fin_blob] or finance_candidates[:6]

            cur.execute("SELECT DISTINCT technology_required FROM business_ideas WHERE technology_required IS NOT NULL AND technology_required <> '' LIMIT 60")
            tech_blob = " ".join(str(r["technology_required"]) for r in cur.fetchall()).lower()
            tech_candidates = [
                "CNC", "CAD/CAM", "ERP", "SAP", "SCADA", "PLC", "HPLC",
                "Cryogenic", "Injection Molding", "Optical", "IoT", "Cloud", "Tally",
            ]
            technologies = [t for t in tech_candidates if t.lower() in tech_blob] or tech_candidates[:6]

            cur.execute(
                """SELECT DISTINCT source_state FROM business_ideas
                WHERE source_state IS NOT NULL AND source_state <> '' ORDER BY source_state ASC"""
            )
            states = [str(r["source_state"]).strip() for r in cur.fetchall() if r["source_state"] and str(r["source_state"]).strip()]

            cur.execute(
                """SELECT DISTINCT source_city FROM business_ideas
                WHERE source_city IS NOT NULL AND source_city <> '' ORDER BY source_city ASC LIMIT 50"""
            )
            cities = [str(r["source_city"]).strip() for r in cur.fetchall() if r["source_city"] and str(r["source_city"]).strip()]

        return self._cache_set(
            "india_filter_options",
            {
                "areas": list(dict.fromkeys(areas)),
                "investments": inv_samples,
                "finance_sources": finance_sources,
                "technologies": technologies,
                "states": states,
                "cities": cities,
            },
        )

    def query_india_ideas_filtered(
        self,
        search: str = "",
        sector_filter: str = "All",
        category_filter: str = "All",
        subcategory_filter: str = "All",
        state_filter: str = "All",
        city_filter: str = "All",
        location_filter: str = "",
        investment_filter: str = "",
        area_filter: str = "",
        source_of_finance_filter: str = "",
        technology_filter: str = "",
        business_type_filter: str = "All",
        scale_filter: str = "All",
        ai_filter: str = "All",
        robots_filter: str = "All",
        batch_id_filter: str = "",
        sort_by: str = "id",
        sort_dir: str = "desc",
        limit: int = 25,
        offset: int = 0,
        allowed_categories: Optional[List[str]] = None,
        allowed_pairs: Optional[List[Tuple[str, str]]] = None,
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []

        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(business_name LIKE {ph} OR category LIKE {ph} OR subcategory LIKE {ph} "
                "OR business_description LIKE {ph} OR location LIKE {ph} OR source_city LIKE {ph} "
                "OR source_state LIKE {ph} OR technology_required LIKE {ph} OR source_of_finance LIKE {ph})"
            )
            params.extend([like] * 9)
        if sector_filter and sector_filter != "All":
            if self.is_sqlite:
                clauses.append("LOWER(TRIM(economic_sector)) = LOWER(TRIM({ph}))")
            else:
                clauses.append("economic_sector = {ph}")
            params.append(sector_filter.strip())
        if category_filter and category_filter != "All":
            if self.is_sqlite:
                clauses.append("LOWER(TRIM(category)) = LOWER(TRIM({ph}))")
            else:
                clauses.append("category = {ph}")
            params.append(category_filter.strip())
        if subcategory_filter and subcategory_filter != "All":
            if self.is_sqlite:
                clauses.append("LOWER(TRIM(subcategory)) = LOWER(TRIM({ph}))")
            else:
                clauses.append("subcategory = {ph}")
            params.append(subcategory_filter.strip())
        if state_filter and state_filter != "All":
            clauses.append("source_state = {ph}")
            params.append(state_filter.strip())
        if city_filter and city_filter != "All":
            clauses.append("source_city = {ph}")
            params.append(city_filter.strip())
        if location_filter and location_filter.strip() and location_filter.strip() != "All":
            loc_like = f"%{location_filter.strip()}%"
            clauses.append("(location LIKE {ph} OR source_state LIKE {ph} OR source_city LIKE {ph})")
            params.extend([loc_like, loc_like, loc_like])
        if investment_filter and investment_filter.strip() and investment_filter.strip() != "All":
            inv_clean = investment_filter.strip()
            if inv_clean in INVESTMENT_RANGE_BOUNDS:
                distinct_inv = self._cache_get("ind_distinct_inv")
                if distinct_inv is None:
                    with self._tx() as (cur_inv, _):
                        cur_inv.execute(
                            "SELECT DISTINCT investment_required FROM business_ideas WHERE investment_required IS NOT NULL AND investment_required <> ''"
                        )
                        distinct_inv = [str(r["investment_required"]) for r in cur_inv.fetchall()]
                    self._cache_set("ind_distinct_inv", distinct_inv)
                matched_vals = matching_investment_strings(distinct_inv, inv_clean)
                if not matched_vals:
                    clauses.append("1 = 0")
                else:
                    placeholders = ", ".join(["{ph}"] * len(matched_vals))
                    clauses.append(f"investment_required IN ({placeholders})")
                    params.extend(matched_vals)
            else:
                clauses.append("investment_required LIKE {ph}")
                params.append(f"%{inv_clean}%")
        if area_filter and area_filter.strip() and area_filter.strip() != "All":
            clauses.append("area LIKE {ph}")
            params.append(f"%{area_filter.strip()}%")
        if source_of_finance_filter and source_of_finance_filter.strip() and source_of_finance_filter.strip() != "All":
            clauses.append("source_of_finance LIKE {ph}")
            params.append(f"%{source_of_finance_filter.strip()}%")
        if technology_filter and technology_filter.strip() and technology_filter.strip() != "All":
            clauses.append("technology_required LIKE {ph}")
            params.append(f"%{technology_filter.strip()}%")
        if business_type_filter and business_type_filter != "All":
            clauses.append("business_type LIKE {ph}")
            params.append(f"%{business_type_filter.strip()}%")
        if scale_filter and scale_filter != "All":
            clauses.append("LOWER(scale_of_business) LIKE {ph}")
            params.append(f"%{scale_filter.strip().lower()}%")
        if ai_filter in {"Yes", "No"}:
            clauses.append("ai_implementation = {ph}")
            params.append(ai_filter)
        if robots_filter in {"Yes", "No"}:
            clauses.append("robots_used = {ph}")
            params.append(robots_filter)
        if batch_id_filter.strip():
            clauses.append("id IN (SELECT id FROM business_ideas WHERE batch_id = {ph})")
            params.append(batch_id_filter.strip())
        append_subscription_acl_clauses(clauses, params, allowed_categories, allowed_pairs)

        allowed_sorts = {
            "id", "sr_no", "business_name", "economic_sector", "category", "subcategory",
            "business_type", "scale_of_business", "investment_required", "location",
            "source_state", "source_city", "ai_implementation", "robots_used", "created_at",
        }
        order_col = sort_by if sort_by in allowed_sorts else "id"
        order_dir = "ASC" if str(sort_dir).lower() == "asc" else "DESC"

        with self._tx() as (cur, ph):
            formatted = [c.replace("{ph}", ph) for c in clauses]
            where_sql = f"WHERE {' AND '.join(formatted)}" if formatted else ""

            cur.execute(f"SELECT COUNT(*) AS c FROM indian_business_ideas {where_sql}", tuple(params))
            total = int(cur.fetchone()["c"])

            query_params = list(params) + [int(limit), int(offset)]
            cur.execute(
                f"""SELECT id, sr_no, business_name, economic_sector, category, subcategory,
                    business_type, business_description, investment_required, scale_of_business,
                    business_requirements, source_state, source_city, machinery_equipment, raw_material,
                    employment, skills_required, government_schemes, ai_implementation, robots_used,
                    source_url, research_date, location, capital_investment, source_of_finance,
                    bank_loan_facilities, government_policies, government_subsidies, documents_required,
                    area, technology_required, approval_status, record_source, created_at, updated_at
                FROM indian_business_ideas
                {where_sql}
                ORDER BY {order_col} {order_dir}
                LIMIT {ph} OFFSET {ph}""",
                tuple(query_params),
            )
            items = [
                {
                    **dict(r),
                    "research_date": str(r["research_date"] or ""),
                    "created_at": str(r["created_at"] or ""),
                    "updated_at": str(r["updated_at"] or ""),
                }
                for r in cur.fetchall()
            ]
        return {"total": total, "count": len(items), "items": items}

    def get_database_and_sync_status(self) -> Dict[str, Any]:
        """Return DB connectivity, latency, independent Indian & International counts, upload/sync status, and error logs."""
        settings = get_settings()
        db_name = "sqlite" if self.is_sqlite else settings.mysql_database
        t0 = time.perf_counter()

        try:
            with self._tx() as (cur, _):
                cur.execute("SELECT 1 AS ping_ok")
                cur.fetchone()

                # Query base table `business_ideas` directly instead of the SQL view for faster index usage
                cur.execute("SELECT COUNT(*) AS c, MAX(updated_at) AS last_upd FROM business_ideas")
                ind_row = dict(cur.fetchone() or {})
                ind_cnt = int(ind_row.get("c") or 0)
                ind_upd = str(ind_row.get("last_upd") or "")

                intl_cnt = 0
                intl_upd = ""
                try:
                    cur.execute("SELECT COUNT(*) AS c, MAX(updated_at) AS last_upd FROM international_business_ideas")
                    i_row = dict(cur.fetchone() or {})
                    intl_cnt = int(i_row.get("c") or 0)
                    intl_upd = str(i_row.get("last_upd") or "")
                except Exception:
                    pass

                cur.execute(
                    "SELECT trigger_source, entity_type, records_synced, status, message, created_at FROM website_sync_logs ORDER BY id DESC LIMIT 10"
                )
                syncs = [{**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()]

                cur.execute(
                    "SELECT created_at FROM website_sync_logs WHERE status = 'SYNCED' ORDER BY id DESC LIMIT 1"
                )
                last_ok_sync_row = cur.fetchone()

                cur.execute(
                    "SELECT created_at FROM website_sync_logs WHERE entity_type = 'business_idea' OR trigger_source LIKE 'indian%' ORDER BY id DESC LIMIT 1"
                )
                ind_sync_row = cur.fetchone()
                cur.execute(
                    "SELECT created_at FROM website_sync_logs WHERE entity_type = 'international_business_idea' OR trigger_source LIKE 'international%' ORDER BY id DESC LIMIT 1"
                )
                intl_sync_row = cur.fetchone()

                last_upload = None
                excel_upload_status = "Idle (No uploads recorded)"
                try:
                    cur.execute(
                        """SELECT id, section, filename, file_type, total_rows, inserted_count,
                            duplicate_count, failed_count, status, error_message, created_at
                        FROM excel_upload_logs ORDER BY id DESC LIMIT 1"""
                    )
                    up_row = cur.fetchone()
                    if up_row:
                        last_upload = {**dict(up_row), "created_at": str(up_row.get("created_at") or "")}
                        up_status = str(last_upload.get("status") or "COMPLETED")
                        up_sec = "Indian" if last_upload.get("section") == "indian" else "International"
                        if up_status == "FAILED":
                            excel_upload_status = f"FAILED ({up_sec}: {last_upload.get('error_message') or last_upload.get('filename')})"
                        else:
                            excel_upload_status = (
                                f"{up_status} ({up_sec}: {last_upload.get('inserted_count', 0)} inserted, "
                                f"{last_upload.get('duplicate_count', 0)} dup, {last_upload.get('failed_count', 0)} failed)"
                            )
                except Exception:
                    pass

                cur.execute(
                    "SELECT id, batch_id, category, subcategory, status, error_message, created_at FROM ai_research_logs WHERE status IN ('FAILED', 'REJECTED') ORDER BY id DESC LIMIT 10"
                )
                errors = [{**dict(r), "created_at": str(r["created_at"] or "")} for r in cur.fetchall()]
                try:
                    cur.execute(
                        "SELECT id, section, filename, failed_count, status, error_message, created_at FROM excel_upload_logs WHERE failed_count > 0 OR status = 'FAILED' ORDER BY id DESC LIMIT 10"
                    )
                    for r in cur.fetchall():
                        d = dict(r)
                        errors.append(
                            {
                                "id": d["id"],
                                "batch_id": d["section"],
                                "category": d["filename"],
                                "subcategory": f"{d['failed_count']} failed row(s)",
                                "status": d["status"],
                                "error_message": d.get("error_message") or f"{d['failed_count']} validation failure(s) in {d['filename']}",
                                "created_at": str(d.get("created_at") or ""),
                            }
                        )
                except Exception:
                    pass
                errors.sort(key=lambda x: x.get("created_at", ""), reverse=True)
                errors = errors[:15]

            response_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            last_ok_sync_val = str(dict(last_ok_sync_row).get("created_at") or "") if last_ok_sync_row else ""
            last_successful_sync = (
                last_ok_sync_val
                if last_ok_sync_val
                else (
                    last_upload["created_at"]
                    if last_upload and last_upload.get("status") == "COMPLETED"
                    else max(ind_upd, intl_upd)
                )
            )
            s_cfg = get_settings()
            if self.is_postgres:
                db_name = s_cfg.pg_database
                pool_stats = None
                db_engine_label = "PostgreSQL"
            elif self.is_sqlite:
                pool_stats = None
                db_engine_label = "SQLite"
            else:
                pool_stats = get_mysql_pool(database_uri=self.database_uri, include_db=True).stats()
                db_engine_label = "MySQL"

            return {
                "connected": True,
                "status": "Connected",
                "database_name": db_name,
                "response_time_ms": response_time_ms,
                "message": f"Connected to {db_engine_label} database '{db_name}' in {response_time_ms} ms.",
                "indian_table": "business_ideas",
                "indian_count": ind_cnt,
                "indian_last_updated": ind_upd,
                "international_table": "international_business_ideas",
                "international_count": intl_cnt,
                "international_last_updated": intl_upd,
                "website_sync_status": "SYNCED",
                "database_sync_status": "Synchronized",
                "indian_dashboard_sync_status": "SYNCED",
                "international_dashboard_sync_status": "SYNCED",
                "excel_upload_status": excel_upload_status,
                "last_excel_upload": last_upload,
                "last_indian_sync_time": str(ind_sync_row["created_at"]) if ind_sync_row else ind_upd,
                "last_international_sync_time": str(intl_sync_row["created_at"]) if intl_sync_row else intl_upd,
                "last_successful_sync": last_successful_sync or "",
                "last_sync_time": last_successful_sync or (syncs[0]["created_at"] if syncs else ""),
                "recent_sync_logs": syncs,
                "recent_error_logs": errors,
                "pool_stats": pool_stats,
            }
        except Exception as exc:
            response_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            err_msg = f"MySQL connection failed: {exc}"
            logger.error("Database status check failed (%s ms): %s", response_time_ms, exc)
            return {
                "connected": False,
                "status": "Disconnected",
                "database_name": db_name,
                "response_time_ms": response_time_ms,
                "message": err_msg,
                "indian_table": "business_ideas",
                "indian_count": 0,
                "indian_last_updated": "",
                "international_table": "international_business_ideas",
                "international_count": 0,
                "international_last_updated": "",
                "website_sync_status": "DISCONNECTED",
                "database_sync_status": "Disconnected",
                "indian_dashboard_sync_status": "DISCONNECTED",
                "international_dashboard_sync_status": "DISCONNECTED",
                "excel_upload_status": "Unavailable (Database Disconnected)",
                "last_excel_upload": None,
                "last_successful_sync": "",
                "last_sync_time": "",
                "recent_sync_logs": [],
                "recent_error_logs": [
                    {
                        "id": 0,
                        "batch_id": "mysql_health",
                        "category": "MySQL Connection",
                        "subcategory": db_name,
                        "status": "DISCONNECTED",
                        "error_message": err_msg,
                        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    }
                ],
            }

    def _seed_gdp_sectors_if_empty(self) -> int:
        """One-time migration of GDP sector framework into MySQL/SQLite `gdp_sectors` table."""
        with self._tx() as (cur, ph):
            cur.execute("SELECT COUNT(*) AS c FROM gdp_sectors")
            if int(cur.fetchone()["c"]) > 0:
                return 0

            settings = get_settings()
            candidate_files = [
                settings.website_dir / "app_data.js",
                BASE_DIR.parent.parent / "Business Matrix" / "PowerBI_Dashboard" / "app_data.js",
            ]
            raw_gdp: Optional[Dict[str, Any]] = None
            for cand in candidate_files:
                try:
                    if not cand.exists():
                        continue
                    raw = cand.read_text(encoding="utf-8")
                    idx = raw.find('"gdp_sectors":')
                    if idx == -1:
                        continue
                    b_start = raw.find("{", idx)
                    depth = 0
                    end_pos = -1
                    for pos in range(b_start, len(raw)):
                        if raw[pos] == "{":
                            depth += 1
                        elif raw[pos] == "}":
                            depth -= 1
                            if depth == 0:
                                end_pos = pos + 1
                                break
                    if end_pos != -1:
                        raw_gdp = json.loads(raw[b_start:end_pos])
                        break
                except Exception:
                    continue

            if not raw_gdp or not raw_gdp.get("sectors"):
                return 0

            inserted = 0
            for sec in raw_gdp["sectors"]:
                cur.execute(
                    f"""INSERT INTO gdp_sectors (
                        sector_rank, sector, tier, tier_short, raw_pct, norm_pct,
                        cum_raw_pct, cum_norm_pct, cat_count, mfg_cnt, svc_cnt, trd_cnt,
                        dominant_type, has_flag, categories_json
                    ) VALUES ({', '.join([ph] * 15)})""",
                    (
                        int(sec.get("rank", inserted + 1)),
                        str(sec.get("sector", ""))[:255],
                        str(sec.get("tier", ""))[:128],
                        str(sec.get("tier_short", ""))[:64],
                        float(sec.get("raw_pct", 0.0)),
                        float(sec.get("norm_pct", 0.0)),
                        float(sec.get("cum_raw_pct", 0.0)),
                        float(sec.get("cum_norm_pct", 0.0)),
                        int(sec.get("cat_count", 0)),
                        int(sec.get("mfg_cnt", 0)),
                        int(sec.get("svc_cnt", 0)),
                        int(sec.get("trd_cnt", 0)),
                        str(sec.get("dominant_type", "Manufacturing"))[:64],
                        1 if sec.get("has_flag") else 0,
                        json.dumps(sec.get("categories", []), ensure_ascii=False),
                    ),
                )
                inserted += 1
            return inserted

    def get_gdp_sectors_from_db(self) -> Dict[str, Any]:
        """Read all GDP sectors & computed tier summary directly from MySQL/SQLite `gdp_sectors`."""
        with self._tx() as (cur, _):
            cur.execute(
                """SELECT sector_rank, sector, tier, tier_short, raw_pct, norm_pct,
                    cum_raw_pct, cum_norm_pct, cat_count, mfg_cnt, svc_cnt, trd_cnt,
                    dominant_type, has_flag, categories_json
                FROM gdp_sectors
                ORDER BY sector_rank ASC"""
            )
            sectors: List[Dict[str, Any]] = []
            tier_map: Dict[str, Dict[str, Any]] = {}
            for row in cur.fetchall():
                d = dict(row)
                try:
                    cats = json.loads(d.get("categories_json") or "[]")
                except Exception:
                    cats = []
                item = {
                    "rank": int(d["sector_rank"]),
                    "sector": d["sector"],
                    "tier": d["tier"],
                    "tier_short": d["tier_short"],
                    "raw_pct": float(d["raw_pct"]),
                    "norm_pct": float(d["norm_pct"]),
                    "cum_raw_pct": float(d["cum_raw_pct"]),
                    "cum_norm_pct": float(d["cum_norm_pct"]),
                    "cat_count": int(d["cat_count"]),
                    "mfg_cnt": int(d["mfg_cnt"]),
                    "svc_cnt": int(d["svc_cnt"]),
                    "trd_cnt": int(d["trd_cnt"]),
                    "dominant_type": d["dominant_type"],
                    "has_flag": bool(d["has_flag"]),
                    "categories": cats,
                }
                sectors.append(item)

                tkey = d["tier"]
                if tkey not in tier_map:
                    tier_map[tkey] = {
                        "tier": tkey,
                        "tier_short": d["tier_short"],
                        "count": 0,
                        "sector_count": 0,
                        "category_count": 0,
                        "raw_gdp_pct": 0.0,
                        "norm_gdp_pct": 0.0,
                        "mfg_count": 0,
                        "svc_count": 0,
                        "trd_count": 0,
                    }
                tm = tier_map[tkey]
                tm["count"] += 1
                tm["sector_count"] += 1
                tm["category_count"] += item["cat_count"]
                tm["raw_gdp_pct"] = round(tm["raw_gdp_pct"] + item["raw_pct"], 2)
                tm["norm_gdp_pct"] = round(tm["norm_gdp_pct"] + item["norm_pct"], 2)
                tm["mfg_count"] += item["mfg_cnt"]
                tm["svc_count"] += item["svc_cnt"]
                tm["trd_count"] += item["trd_cnt"]

        db_label = "PostgreSQL" if self.is_postgres else ("SQLite" if self.is_sqlite else "MySQL")
        return {
            "source": f"{db_label}: gdp_sectors",
            "sectors": sectors,
            "tier_summary": list(tier_map.values()),
        }

    def get_gdp_crosswalk_from_db(self, limit_sectors: int = 8) -> List[Dict[str, Any]]:
        """Build dynamic GDP-to-Idea Crosswalk straight from `business_ideas` and `gdp_sectors`."""
        cache_key = f"gdp_crosswalk:{limit_sectors}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        with self._tx() as (cur, ph):
            cur.execute(
                f"""SELECT COALESCE(NULLIF(economic_sector, ''), category) AS sec_name,
                    COUNT(*) AS total_ideas,
                    MAX(government_policies) AS key_scheme,
                    MIN(investment_required) AS sample_min_inv,
                    MAX(investment_required) AS sample_max_inv
                FROM business_ideas
                WHERE category <> '' OR economic_sector <> ''
                GROUP BY COALESCE(NULLIF(economic_sector, ''), category)
                ORDER BY total_ideas DESC
                LIMIT {ph}""",
                (int(limit_sectors),),
            )
            sec_rows = [dict(r) for r in cur.fetchall()]

            cur.execute("SELECT sector_rank, sector, raw_pct FROM gdp_sectors ORDER BY sector_rank ASC LIMIT 30")
            gdp_rows = [dict(r) for r in cur.fetchall()]

            crosswalk: List[Dict[str, Any]] = []
            for idx, sr in enumerate(sec_rows):
                sec_name = str(sr["sec_name"] or "General Sector")
                matched_gdp = None
                sec_tokens = [w for w in sec_name.lower().replace("&", " ").split() if len(w) > 3]
                for g in gdp_rows:
                    g_low = g["sector"].lower()
                    if any(tok in g_low for tok in sec_tokens):
                        matched_gdp = g
                        break
                rank_str = f"#{matched_gdp['sector_rank']}" if matched_gdp else f"#{idx + 1}"
                gdp_pct_str = f"{float(matched_gdp['raw_pct']):.2f}%" if matched_gdp else f"Top Sector #{idx + 1}"

                cur.execute(
                    f"""SELECT id, COALESCE(NULLIF(business_name, ''), subcategory) AS name,
                        investment_required AS inv, scale_of_business AS scale, government_policies
                    FROM business_ideas
                    WHERE COALESCE(NULLIF(economic_sector, ''), category) = {ph}
                    ORDER BY id DESC LIMIT 4""",
                    (sec_name,),
                )
                opps = []
                scales_seen = []
                schemes_seen = []
                for op in cur.fetchall():
                    d = dict(op)
                    opps.append(
                        {
                            "id": int(d["id"]),
                            "name": str(d["name"] or "Business Opportunity"),
                            "inv": str(d["inv"] or "See DPR").split("(")[0].strip(),
                            "scale": str(d["scale"] or "MSME"),
                        }
                    )
                    if d.get("scale"):
                        scales_seen.append(str(d["scale"]))
                    if d.get("government_policies") and "not verified" not in str(d["government_policies"]).lower():
                        schemes_seen.append(str(d["government_policies"]))

                crosswalk.append(
                    {
                        "name": sec_name,
                        "rank": rank_str,
                        "gdp_pct": gdp_pct_str,
                        "total_ideas": int(sr["total_ideas"] or 0),
                        "scales": ", ".join(dict.fromkeys(scales_seen)) or "Micro, Small & Medium (MSME)",
                        "capital": str(sr.get("sample_min_inv") or "See Live Records").split("(")[0].strip(),
                        "key_scheme": (schemes_seen[0] if schemes_seen else sr.get("key_scheme")) or "PMEGP / State MSME Policy / SIDBI",
                        "top_opportunities": opps,
                    }
                )
        return self._cache_set(cache_key, crosswalk)

    def get_benchmark_from_db(self) -> Dict[str, Any]:
        """Compute live India Domestic vs Outside India Comparative Benchmark directly from MySQL tables."""
        cached = self._cache_get("benchmark")
        if cached is not None:
            return cached
        ind_stats = self.get_india_statistics()
        intl: Dict[str, Any] = {
            "total": 0,
            "categories": 0,
            "sectors": 0,
            "top_category": "None",
            "top_category_count": 0,
            "high_adapt_cnt": 0,
            "medium_adapt_cnt": 0,
            "ai_cnt": 0,
            "robot_cnt": 0,
            "verified_cnt": 0,
            "top_categories": [],
        }
        legacy_outside_count = 0

        with self._tx() as (cur, _):
            try:
                high_cond = "LOWER(india_adaptation_possibility) = 'high'" if self.is_sqlite else "india_adaptation_possibility = 'High'"
                med_cond = "LOWER(india_adaptation_possibility) = 'medium'" if self.is_sqlite else "india_adaptation_possibility = 'Medium'"
                cur.execute(
                    f"""SELECT
                        COUNT(*) AS total,
                        COUNT(DISTINCT category) AS categories,
                        COUNT(DISTINCT economic_sector) AS sectors,
                        SUM(CASE WHEN {high_cond} THEN 1 ELSE 0 END) AS high_adapt_cnt,
                        SUM(CASE WHEN {med_cond} THEN 1 ELSE 0 END) AS medium_adapt_cnt,
                        SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) AS ai_cnt,
                        SUM(CASE WHEN robots_used = 'Yes' THEN 1 ELSE 0 END) AS robot_cnt,
                        SUM(CASE WHEN verification_status = 'Verified' THEN 1 ELSE 0 END) AS verified_cnt
                    FROM international_business_ideas"""
                )
                row = dict(cur.fetchone() or {})
                intl["total"] = int(row.get("total") or 0)
                intl["categories"] = int(row.get("categories") or 0)
                intl["sectors"] = int(row.get("sectors") or 0)
                intl["high_adapt_cnt"] = int(row.get("high_adapt_cnt") or 0)
                intl["medium_adapt_cnt"] = int(row.get("medium_adapt_cnt") or 0)
                intl["ai_cnt"] = int(row.get("ai_cnt") or 0)
                intl["robot_cnt"] = int(row.get("robot_cnt") or 0)
                intl["verified_cnt"] = int(row.get("verified_cnt") or 0)

                cur.execute(
                    """SELECT category, COUNT(*) AS total
                    FROM international_business_ideas
                    WHERE category <> ''
                    GROUP BY category ORDER BY total DESC LIMIT 8"""
                )
                top_intl = [{"category": r["category"], "total": int(r["total"] or 0)} for r in cur.fetchall()]
                intl["top_categories"] = top_intl
                if top_intl:
                    intl["top_category"] = top_intl[0]["category"]
                    intl["top_category_count"] = top_intl[0]["total"]
            except Exception:
                pass

        ind_total = int(ind_stats.get("total_indian_ideas") or 0)
        intl_total = intl["total"]
        ind_ai_pct = float(ind_stats.get("ai_pct") or 0.0)
        intl_ai_pct = round((intl["ai_cnt"] / intl_total) * 100.0, 2) if intl_total > 0 else 0.0
        ind_rob_pct = float(ind_stats.get("robot_pct") or 0.0)
        intl_rob_pct = round((intl["robot_cnt"] / intl_total) * 100.0, 2) if intl_total > 0 else 0.0

        ind_top = (ind_stats.get("top_categories") or [{}])[0]
        ind_micro_pct = round((int(ind_stats.get("micro_cnt") or 0) / ind_total) * 100.0, 2) if ind_total > 0 else 0.0
        ind_small_pct = round((int(ind_stats.get("small_cnt") or 0) / ind_total) * 100.0, 2) if ind_total > 0 else 0.0
        ind_med_pct = round((int(ind_stats.get("med_cnt") or 0) / ind_total) * 100.0, 2) if ind_total > 0 else 0.0

        intl_high_pct = round((intl["high_adapt_cnt"] / intl_total) * 100.0, 2) if intl_total > 0 else 0.0

        return self._cache_set("benchmark", {
            "india": {
                "table": "business_ideas",
                "total": ind_total,
                "categories": int(ind_stats.get("total_categories") or 0),
                "subcategories": int(ind_stats.get("total_subcategories") or 0),
                "sectors": int(ind_stats.get("total_economic_sectors") or 0),
                "top_category": ind_top.get("category", "N/A"),
                "top_category_count": int(ind_top.get("total") or 0),
                "micro_cnt": int(ind_stats.get("micro_cnt") or 0),
                "micro_pct": ind_micro_pct,
                "small_cnt": int(ind_stats.get("small_cnt") or 0),
                "small_pct": ind_small_pct,
                "med_cnt": int(ind_stats.get("med_cnt") or 0),
                "med_pct": ind_med_pct,
                "ai_cnt": int(ind_stats.get("ai_enabled") or 0),
                "ai_pct": ind_ai_pct,
                "robot_cnt": int(ind_stats.get("robots_used") or 0),
                "robot_pct": ind_rob_pct,
                "top_categories": (ind_stats.get("top_categories") or [])[:8],
            },
            "international": {
                "table": "international_business_ideas",
                **intl,
                "ai_pct": intl_ai_pct,
                "robot_pct": intl_rob_pct,
                "high_adapt_pct": intl_high_pct,
                "legacy_archive_count": legacy_outside_count,
            },
            "deltas": {
                "ai_pct_diff": round(intl_ai_pct - ind_ai_pct, 2),
                "robot_pct_diff": round(intl_rob_pct - ind_rob_pct, 2),
            },
        })

    @staticmethod
    def _normalize_india_compare_idea(row: Dict[str, Any]) -> Dict[str, Any]:
        city = str(row.get("source_city") or "").strip()
        state = str(row.get("source_state") or "").strip()
        loc_fallback = ", ".join(p for p in (city, state) if p)
        location = str(row.get("location") or "").strip() or loc_fallback or "India"
        policies = str(row.get("government_policies") or "").strip()
        return {
            "id": int(row.get("id") or 0),
            "sr_no": str(row.get("excel_sr_no") or row.get("sr_no") or row.get("id") or ""),
            "business_name": str(row.get("business_name") or row.get("subcategory") or ""),
            "economic_sector": str(row.get("economic_sector") or ""),
            "category": str(row.get("category") or ""),
            "subcategory": str(row.get("subcategory") or ""),
            "scale": str(row.get("scale_of_business") or row.get("business_type") or ""),
            "business_type": str(row.get("business_type") or row.get("scale_of_business") or ""),
            "description": str(row.get("business_description") or ""),
            "requirements": str(row.get("requirement_of_business") or row.get("business_requirements") or ""),
            "investment_required": str(row.get("investment_required") or ""),
            "original_investment": "",
            "capital_investment": str(row.get("capital_investment") or ""),
            "source_of_finance": str(row.get("source_of_finance") or ""),
            "bank_loan_facilities": str(row.get("bank_loan_facilities") or ""),
            "government_policies": policies,
            "government_funds": str(row.get("government_funds") or ""),
            "financial_assistance": str(row.get("financial_assistance") or ""),
            "government_subsidies": str(row.get("government_subsidies") or ""),
            "documents_required": str(row.get("documents_required") or ""),
            "area": str(row.get("area") or ""),
            "location": location,
            "source_country": "India",
            "source_state": state,
            "source_city": city,
            "suitable_indian_locations": loc_fallback or location,
            "india_adaptation_possibility": "Domestic (Native)",
            "indian_market_potential": "",
            "indian_competitors": "",
            "required_changes_for_india": "",
            "machinery_and_equipment": str(row.get("machinery_and_equipment") or row.get("machinery_equipment") or ""),
            "raw_material": str(row.get("raw_material_requirement") or row.get("raw_material") or ""),
            "employment": str(row.get("employment") or ""),
            "skills_required": str(row.get("skills_required") or ""),
            "technology_required": str(row.get("technology_required") or ""),
            "ai_implementation": str(row.get("ai_implementation") or "No"),
            "robots_used": str(row.get("robots_used") or "No"),
            "source_url": str(row.get("source_url") or ""),
            "research_date": str(row.get("research_date") or ""),
        }

    def get_india_category_comparison_profile(self, category: str) -> Dict[str, Any]:
        """Compute full comparative profile for a single Indian domestic category."""
        cat_clean = str(category or "").strip()
        if not cat_clean or cat_clean == "All":
            return {
                "found": False,
                "source": "india",
                "table": "business_ideas",
                "category": cat_clean,
                "total_ideas": 0,
            }

        cache_key = f"cmp_ind_cat:{cat_clean}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        cat_cond = "LOWER(TRIM(category)) = LOWER(TRIM({ph}))" if self.is_sqlite else "category = {ph}"
        with self._tx() as (cur, ph):
            cond = cat_cond.replace("{ph}", ph)
            cur.execute(
                f"""SELECT
                    COUNT(*) AS total_ideas,
                    COUNT(DISTINCT subcategory) AS subcategories_count,
                    SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) AS ai_enabled,
                    SUM(CASE WHEN robots_used = 'Yes' THEN 1 ELSE 0 END) AS robots_used,
                    SUM(CASE WHEN LOWER(COALESCE(scale_of_business, '')) LIKE '%micro%' THEN 1 ELSE 0 END) AS micro_cnt,
                    SUM(CASE WHEN LOWER(COALESCE(scale_of_business, '')) LIKE '%small%' THEN 1 ELSE 0 END) AS small_cnt,
                    SUM(CASE WHEN LOWER(COALESCE(scale_of_business, '')) LIKE '%medium%' THEN 1 ELSE 0 END) AS med_cnt,
                    SUM(CASE WHEN LOWER(COALESCE(scale_of_business, '')) LIKE '%startup%' THEN 1 ELSE 0 END) AS startup_cnt
                FROM business_ideas
                WHERE {cond}""",
                (cat_clean,),
            )
            agg = dict(cur.fetchone() or {})
            total = int(agg.get("total_ideas") or 0)
            if total == 0:
                return {
                    "found": False,
                    "source": "india",
                    "table": "business_ideas",
                    "category": cat_clean,
                    "total_ideas": 0,
                }

            cur.execute(
                f"""SELECT DISTINCT economic_sector
                FROM business_ideas
                WHERE {cond} AND economic_sector IS NOT NULL AND economic_sector <> ''
                ORDER BY economic_sector ASC""",
                (cat_clean,),
            )
            sectors = [str(r["economic_sector"]).strip() for r in cur.fetchall() if r["economic_sector"]]

            cur.execute(
                f"""SELECT investment_required, COUNT(*) AS cnt
                FROM business_ideas
                WHERE {cond}
                GROUP BY investment_required""",
                (cat_clean,),
            )
            inv_summary = summarize_investment_counts(
                (str(r["investment_required"] or ""), int(r["cnt"] or 0)) for r in cur.fetchall()
            )

            cur.execute(
                f"""SELECT source_state AS label, COUNT(*) AS cnt
                FROM business_ideas
                WHERE {cond} AND source_state IS NOT NULL AND source_state <> ''
                GROUP BY source_state
                ORDER BY cnt DESC, source_state ASC
                LIMIT 6""",
                (cat_clean,),
            )
            top_states = [{"label": str(r["label"]), "count": int(r["cnt"] or 0)} for r in cur.fetchall()]

            cur.execute(
                f"""SELECT source_city AS label, COUNT(*) AS cnt
                FROM business_ideas
                WHERE {cond} AND source_city IS NOT NULL AND source_city <> ''
                GROUP BY source_city
                ORDER BY cnt DESC, source_city ASC
                LIMIT 6""",
                (cat_clean,),
            )
            top_cities = [{"label": str(r["label"]), "count": int(r["cnt"] or 0)} for r in cur.fetchall()]

            cur.execute(
                f"""SELECT COALESCE(NULLIF(business_type, ''), scale_of_business) AS label, COUNT(*) AS cnt
                FROM business_ideas
                WHERE {cond}
                GROUP BY label
                ORDER BY cnt DESC
                LIMIT 6""",
                (cat_clean,),
            )
            btypes = [
                {"label": str(r["label"]), "count": int(r["cnt"] or 0)}
                for r in cur.fetchall()
                if str(r["label"] or "").strip()
            ]

            cur.execute(
                f"""SELECT id, excel_sr_no AS sr_no,
                    COALESCE(NULLIF(business_name, ''), subcategory) AS business_name,
                    category, subcategory, scale_of_business, investment_required,
                    ai_implementation, robots_used, source_city, source_state, location,
                    government_policies, source_of_finance, technology_required
                FROM business_ideas
                WHERE {cond}
                ORDER BY id DESC
                LIMIT 12""",
                (cat_clean,),
            )
            sample_rows = [dict(r) for r in cur.fetchall()]

        ai_cnt = int(agg.get("ai_enabled") or 0)
        rob_cnt = int(agg.get("robots_used") or 0)
        micro_cnt = int(agg.get("micro_cnt") or 0)
        small_cnt = int(agg.get("small_cnt") or 0)
        med_cnt = int(agg.get("med_cnt") or 0)
        startup_cnt = int(agg.get("startup_cnt") or 0)

        def first_valid(field: str, default: str) -> str:
            for item in sample_rows:
                val = str(item.get(field) or "").strip()
                if val and "information not verified" not in val.lower():
                    return val
            return default

        top_subcategories = []
        for item in sample_rows[:10]:
            loc = ", ".join(p for p in (item.get("source_city"), item.get("source_state")) if p) or str(item.get("location") or "India")
            top_subcategories.append({
                "id": int(item["id"]),
                "subcategory": str(item.get("subcategory") or ""),
                "business_name": str(item.get("business_name") or item.get("subcategory") or ""),
                "scale": str(item.get("scale_of_business") or ""),
                "investment": str(item.get("investment_required") or "N/A"),
                "ai": str(item.get("ai_implementation") or "No"),
                "robots": str(item.get("robots_used") or "No"),
                "location": loc,
            })

        return self._cache_set(cache_key, {
            "found": True,
            "source": "india",
            "table": "business_ideas",
            "category": str(sample_rows[0]["category"]) if sample_rows else cat_clean,
            "economic_sector": ", ".join(sectors) if sectors else "MSME & Industry",
            "economic_sectors": sectors,
            "total_ideas": total,
            "subcategories_count": int(agg.get("subcategories_count") or 0),
            "ai_enabled": ai_cnt,
            "ai_pct": round((ai_cnt / total) * 100.0, 2) if total else 0.0,
            "robots_used": rob_cnt,
            "robot_pct": round((rob_cnt / total) * 100.0, 2) if total else 0.0,
            "scale_breakdown": {
                "Micro": micro_cnt,
                "Small": small_cnt,
                "Medium": med_cnt,
                "Startup": startup_cnt,
            },
            "adaptation_breakdown": {},
            "business_types": btypes,
            "top_locations": top_cities or top_states,
            "top_states": top_states,
            "investment": inv_summary,
            "top_subcategories": top_subcategories,
            "sample_policies": first_valid("government_policies", "MSME Act & State Industrial Policy"),
            "sample_finance": first_valid("source_of_finance", "Promoter Equity & Bank Term Loan / CGTMSE"),
            "sample_technology": first_valid("technology_required", "Standard Industry Equipment & Digital Ops"),
        })

    def get_india_subcategory_comparison_profile(
        self,
        subcategory: str,
        category: str = "All",
    ) -> Dict[str, Any]:
        """Compute full comparative profile for a specific Indian domestic subcategory."""
        sub_clean = str(subcategory or "").strip()
        cat_clean = str(category or "").strip()
        if not sub_clean or sub_clean == "All":
            return {
                "found": False,
                "source": "india",
                "table": "business_ideas",
                "category": cat_clean,
                "subcategory": sub_clean,
                "total_ideas": 0,
            }

        clauses = ["LOWER(TRIM(subcategory)) = LOWER(TRIM({ph}))" if self.is_sqlite else "subcategory = {ph}"]
        params: List[Any] = [sub_clean]
        if cat_clean and cat_clean != "All":
            clauses.append("LOWER(TRIM(category)) = LOWER(TRIM({ph}))" if self.is_sqlite else "category = {ph}")
            params.append(cat_clean)

        with self._tx() as (cur, ph):
            where_sql = " AND ".join(c.replace("{ph}", ph) for c in clauses)
            cur.execute(
                f"""SELECT
                    COUNT(*) AS total_ideas,
                    SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) AS ai_enabled,
                    SUM(CASE WHEN robots_used = 'Yes' THEN 1 ELSE 0 END) AS robots_used,
                    SUM(CASE WHEN LOWER(COALESCE(scale_of_business, '')) LIKE '%micro%' THEN 1 ELSE 0 END) AS micro_cnt,
                    SUM(CASE WHEN LOWER(COALESCE(scale_of_business, '')) LIKE '%small%' THEN 1 ELSE 0 END) AS small_cnt,
                    SUM(CASE WHEN LOWER(COALESCE(scale_of_business, '')) LIKE '%medium%' THEN 1 ELSE 0 END) AS med_cnt,
                    SUM(CASE WHEN LOWER(COALESCE(scale_of_business, '')) LIKE '%startup%' THEN 1 ELSE 0 END) AS startup_cnt
                FROM business_ideas
                WHERE {where_sql}""",
                tuple(params),
            )
            agg = dict(cur.fetchone() or {})
            total = int(agg.get("total_ideas") or 0)
            if total == 0:
                return {
                    "found": False,
                    "source": "india",
                    "table": "business_ideas",
                    "category": cat_clean,
                    "subcategory": sub_clean,
                    "total_ideas": 0,
                }

            cur.execute(
                f"""SELECT investment_required, COUNT(*) AS cnt
                FROM business_ideas
                WHERE {where_sql}
                GROUP BY investment_required""",
                tuple(params),
            )
            inv_summary = summarize_investment_counts(
                (str(r["investment_required"] or ""), int(r["cnt"] or 0)) for r in cur.fetchall()
            )

            cur.execute(
                f"""SELECT * FROM business_ideas
                WHERE {where_sql}
                ORDER BY id DESC
                LIMIT 15""",
                tuple(params),
            )
            raw_rows = [dict(r) for r in cur.fetchall()]

        ideas = [self._normalize_india_compare_idea(r) for r in raw_rows]
        primary = ideas[0]
        ai_cnt = int(agg.get("ai_enabled") or 0)
        rob_cnt = int(agg.get("robots_used") or 0)

        return {
            "found": True,
            "source": "india",
            "table": "business_ideas",
            "category": primary["category"],
            "subcategory": primary["subcategory"],
            "economic_sector": primary["economic_sector"] or "MSME & Industry",
            "total_ideas": total,
            "ai_enabled": ai_cnt,
            "ai_pct": round((ai_cnt / total) * 100.0, 2) if total else 0.0,
            "robots_used": rob_cnt,
            "robot_pct": round((rob_cnt / total) * 100.0, 2) if total else 0.0,
            "scale_breakdown": {
                "Micro": int(agg.get("micro_cnt") or 0),
                "Small": int(agg.get("small_cnt") or 0),
                "Medium": int(agg.get("med_cnt") or 0),
                "Startup": int(agg.get("startup_cnt") or 0),
            },
            "investment": inv_summary,
            "primary_idea": primary,
            "ideas": ideas,
        }

    # =========================================================================
    # IMPORT & EXPORT TRADE INTELLIGENCE (EIDB, FTSPCC, FTPA)
    # =========================================================================
    VALID_IE_DEPARTMENTS: Tuple[str, ...] = ("EIDB", "FTSPCC", "FTPA")
    VALID_IE_TRADE_TYPES: Tuple[str, ...] = ("Import", "Export")

    @classmethod
    def normalize_ie_record(cls, raw: Dict[str, Any], created_by: str = "") -> Dict[str, Any]:
        """Validate and normalize an Import/Export trade record for EIDB, FTSPCC, or FTPA."""
        dept_raw = str(raw.get("department") or "").strip().upper()
        if dept_raw not in cls.VALID_IE_DEPARTMENTS:
            raise ValueError("Department must be one of: EIDB, FTSPCC, FTPA.")

        flow_raw = str(raw.get("trade_type") or "").strip().lower()
        if flow_raw in {"import", "imp", "in"}:
            trade_type = "Import"
        elif flow_raw in {"export", "exp", "out"}:
            trade_type = "Export"
        else:
            raise ValueError("Trade type must be Import or Export.")

        commodity = str(raw.get("commodity") or "").strip()
        partner_country = str(raw.get("partner_country") or "").strip()
        if not commodity or not partner_country:
            raise ValueError("Commodity and Partner Country are required.")

        def _num(val: Any, default: float = 0.0) -> float:
            try:
                if val is None or str(val).strip() == "":
                    return default
                return round(float(val), 2)
            except (TypeError, ValueError):
                return default

        usd_mn = max(0.0, _num(raw.get("value_usd_mn"), 0.0))
        inr_cr = _num(raw.get("value_inr_cr"), -1.0)
        if inr_cr < 0:
            inr_cr = round(usd_mn * 8.45, 2)

        return {
            "department": dept_raw,
            "trade_type": trade_type,
            "hs_code": str(raw.get("hs_code") or "").strip()[:32],
            "commodity": commodity[:255],
            "partner_country": partner_country[:128],
            "region": (str(raw.get("region") or "Global").strip() or "Global")[:128],
            "period": (str(raw.get("period") or "FY 2025-26").strip() or "FY 2025-26")[:64],
            "value_usd_mn": usd_mn,
            "value_inr_cr": max(0.0, inr_cr),
            "quantity": str(raw.get("quantity") or "").strip()[:64],
            "yoy_growth_pct": _num(raw.get("yoy_growth_pct"), 0.0),
            "share_pct": max(0.0, _num(raw.get("share_pct"), 0.0)),
            "dept_dimension": str(raw.get("dept_dimension") or "").strip()[:128],
            "notes": str(raw.get("notes") or "").strip()[:1000],
            "created_by": str(created_by or raw.get("created_by") or "").strip()[:160],
        }

    def _seed_import_export_if_empty(self) -> None:
        """Seed initial reference Import/Export trade records for EIDB, FTSPCC, and FTPA if empty."""
        try:
            with self._tx() as (cur, _ph):
                cur.execute("SELECT COUNT(*) AS cnt FROM import_export_trade_data")
                row = cur.fetchone()
                cnt = int(row["cnt"] if isinstance(row, dict) else row[0])
                if cnt > 0:
                    return
        except Exception:
            return

        starter_rows = [
            # EIDB — Export Import Data Bank (Imports)
            {"department": "EIDB", "trade_type": "Import", "hs_code": "2709", "commodity": "Petroleum Oils & Crude", "partner_country": "Iraq", "region": "Middle East (GCC)", "period": "FY 2024-25", "value_usd_mn": 29840.5, "value_inr_cr": 252152.2, "quantity": "49.2 MMT", "yoy_growth_pct": 4.2, "share_pct": 18.4, "dept_dimension": "Ch. 27 - Mineral Fuels", "notes": "DGCI&S Annual EIDB Reference"},
            {"department": "EIDB", "trade_type": "Import", "hs_code": "7108", "commodity": "Gold (Unwrought & Semi-Manufactured)", "partner_country": "Switzerland", "region": "Europe (Non-EU)", "period": "FY 2024-25", "value_usd_mn": 19420.0, "value_inr_cr": 164099.0, "quantity": "265 MT", "yoy_growth_pct": 11.8, "share_pct": 12.1, "dept_dimension": "Ch. 71 - Precious Metals", "notes": "DGCI&S Annual EIDB Reference"},
            {"department": "EIDB", "trade_type": "Import", "hs_code": "8542", "commodity": "Electronic Integrated Circuits", "partner_country": "China", "region": "East Asia", "period": "FY 2024-25", "value_usd_mn": 14890.4, "value_inr_cr": 125823.9, "quantity": "4.6B Units", "yoy_growth_pct": 16.5, "share_pct": 9.3, "dept_dimension": "Ch. 85 - Electrical Machinery", "notes": "DGCI&S Annual EIDB Reference"},
            {"department": "EIDB", "trade_type": "Import", "hs_code": "2701", "commodity": "Coking Coal & Briquettes", "partner_country": "Australia", "region": "Oceania", "period": "FY 2024-25", "value_usd_mn": 9120.8, "value_inr_cr": 77070.8, "quantity": "34.8 MMT", "yoy_growth_pct": -3.4, "share_pct": 5.7, "dept_dimension": "Ch. 27 - Mineral Fuels", "notes": "DGCI&S Annual EIDB Reference"},
            # EIDB — Export Import Data Bank (Exports)
            {"department": "EIDB", "trade_type": "Export", "hs_code": "2710", "commodity": "Refined Petroleum Products", "partner_country": "Netherlands", "region": "Europe (EU)", "period": "FY 2024-25", "value_usd_mn": 16450.2, "value_inr_cr": 139004.2, "quantity": "21.4 MMT", "yoy_growth_pct": 7.6, "share_pct": 13.8, "dept_dimension": "Ch. 27 - Mineral Fuels", "notes": "DGCI&S Annual EIDB Reference"},
            {"department": "EIDB", "trade_type": "Export", "hs_code": "8517", "commodity": "Smartphones & Telecom Apparatus", "partner_country": "United States", "region": "North America", "period": "FY 2024-25", "value_usd_mn": 11280.6, "value_inr_cr": 95321.1, "quantity": "42.5M Units", "yoy_growth_pct": 34.2, "share_pct": 9.5, "dept_dimension": "Ch. 85 - Electrical Machinery", "notes": "PLI Electronics Export Surge"},
            {"department": "EIDB", "trade_type": "Export", "hs_code": "3004", "commodity": "Pharmaceutical Formulations", "partner_country": "United States", "region": "North America", "period": "FY 2024-25", "value_usd_mn": 8740.0, "value_inr_cr": 73853.0, "quantity": "185K MT", "yoy_growth_pct": 12.1, "share_pct": 7.4, "dept_dimension": "Ch. 30 - Pharmaceutical Products", "notes": "DGCI&S Annual EIDB Reference"},
            {"department": "EIDB", "trade_type": "Export", "hs_code": "7102", "commodity": "Cut & Polished Diamonds", "partner_country": "United Arab Emirates", "region": "Middle East (GCC)", "period": "FY 2024-25", "value_usd_mn": 7630.3, "value_inr_cr": 64476.0, "quantity": "14.2M Carats", "yoy_growth_pct": -4.8, "share_pct": 6.4, "dept_dimension": "Ch. 71 - Gems & Jewellery", "notes": "India-UAE CEPA Corridor"},
            # FTSPCC — Monthly Foreign Trade Statistics (Imports)
            {"department": "FTSPCC", "trade_type": "Import", "hs_code": "8471", "commodity": "Automatic Data Processing Machines", "partner_country": "Singapore", "region": "ASEAN", "period": "Nov 2025", "value_usd_mn": 1420.5, "value_inr_cr": 12003.2, "quantity": "2.1M Units", "yoy_growth_pct": 14.9, "share_pct": 11.2, "dept_dimension": "Monthly Commodity × Country", "notes": "FTSPCC Monthly Provisional"},
            {"department": "FTSPCC", "trade_type": "Import", "hs_code": "2902", "commodity": "Cyclic Hydrocarbons & Organic Chemicals", "partner_country": "South Korea", "region": "East Asia", "period": "Nov 2025", "value_usd_mn": 980.4, "value_inr_cr": 8284.4, "quantity": "710K MT", "yoy_growth_pct": 6.3, "share_pct": 7.7, "dept_dimension": "Region-wise ASEAN/East Asia", "notes": "FTSPCC Monthly Provisional"},
            {"department": "FTSPCC", "trade_type": "Import", "hs_code": "1511", "commodity": "Crude Palm Oil & Edible Oils", "partner_country": "Indonesia", "region": "ASEAN", "period": "Nov 2025", "value_usd_mn": 1165.0, "value_inr_cr": 9844.3, "quantity": "1.05 MMT", "yoy_growth_pct": 9.1, "share_pct": 9.2, "dept_dimension": "Custom Country Group (ASEAN)", "notes": "FTSPCC Monthly Provisional"},
            {"department": "FTSPCC", "trade_type": "Import", "hs_code": "8802", "commodity": "Aircraft & Aerospace Components", "partner_country": "France", "region": "Europe (EU)", "period": "Nov 2025", "value_usd_mn": 890.2, "value_inr_cr": 7522.2, "quantity": "18 Units", "yoy_growth_pct": 21.4, "share_pct": 7.0, "dept_dimension": "Commodity × Country Matrix", "notes": "FTSPCC Monthly Provisional"},
            # FTSPCC — Monthly Foreign Trade Statistics (Exports)
            {"department": "FTSPCC", "trade_type": "Export", "hs_code": "8703", "commodity": "Motor Cars & Passenger Vehicles", "partner_country": "South Africa", "region": "Africa", "period": "Nov 2025", "value_usd_mn": 845.6, "value_inr_cr": 7145.3, "quantity": "76,400 Units", "yoy_growth_pct": 15.8, "share_pct": 8.9, "dept_dimension": "Monthly Commodity × Country", "notes": "FTSPCC Monthly Provisional"},
            {"department": "FTSPCC", "trade_type": "Export", "hs_code": "1006", "commodity": "Basmati & Non-Basmati Rice", "partner_country": "Saudi Arabia", "region": "Middle East (GCC)", "period": "Nov 2025", "value_usd_mn": 1090.3, "value_inr_cr": 9213.0, "quantity": "1.18 MMT", "yoy_growth_pct": 18.2, "share_pct": 11.5, "dept_dimension": "Custom Country Group (GCC)", "notes": "FTSPCC Monthly Provisional"},
            {"department": "FTSPCC", "trade_type": "Export", "hs_code": "7208", "commodity": "Flat-Rolled Iron & Alloy Steel", "partner_country": "Italy", "region": "Europe (EU)", "period": "Nov 2025", "value_usd_mn": 720.1, "value_inr_cr": 6084.8, "quantity": "890K MT", "yoy_growth_pct": -2.1, "share_pct": 7.6, "dept_dimension": "Region-wise EU Matrix", "notes": "FTSPCC Monthly Provisional"},
            {"department": "FTSPCC", "trade_type": "Export", "hs_code": "5205", "commodity": "Cotton Yarn & Woven Textiles", "partner_country": "Bangladesh", "region": "South Asia", "period": "Nov 2025", "value_usd_mn": 640.8, "value_inr_cr": 5414.8, "quantity": "195K MT", "yoy_growth_pct": 5.4, "share_pct": 6.8, "dept_dimension": "Monthly Commodity × Country", "notes": "FTSPCC Monthly Provisional"},
            # FTPA — Foreign Trade Performance Analysis (Imports)
            {"department": "FTPA", "trade_type": "Import", "hs_code": "8504", "commodity": "Electrical Transformers & Inverters", "partner_country": "Germany", "region": "Europe (EU)", "period": "FY 2025-26", "value_usd_mn": 2340.0, "value_inr_cr": 19773.0, "quantity": "142K Units", "yoy_growth_pct": 13.7, "share_pct": 10.4, "dept_dimension": "Top-N Capital Goods Group", "notes": "FTPA Performance Matrix"},
            {"department": "FTPA", "trade_type": "Import", "hs_code": "3102", "commodity": "Nitrogenous & Potassic Fertilizers", "partner_country": "Russia", "region": "CIS & Eurasia", "period": "FY 2025-26", "value_usd_mn": 3180.5, "value_inr_cr": 26875.2, "quantity": "7.4 MMT", "yoy_growth_pct": 8.9, "share_pct": 14.1, "dept_dimension": "Region × Country Performance", "notes": "FTPA Performance Matrix"},
            {"department": "FTPA", "trade_type": "Import", "hs_code": "9018", "commodity": "Medical & Surgical Instruments", "partner_country": "Japan", "region": "East Asia", "period": "FY 2025-26", "value_usd_mn": 1560.2, "value_inr_cr": 13183.7, "quantity": "310K Units", "yoy_growth_pct": 10.5, "share_pct": 6.9, "dept_dimension": "High-Growth Import Sector", "notes": "FTPA Performance Matrix"},
            # FTPA — Foreign Trade Performance Analysis (Exports)
            {"department": "FTPA", "trade_type": "Export", "hs_code": "8411", "commodity": "Turbo-Jets & Precision Engineering", "partner_country": "United Kingdom", "region": "Europe (Non-EU)", "period": "FY 2025-26", "value_usd_mn": 2890.4, "value_inr_cr": 24423.9, "quantity": "6,840 Units", "yoy_growth_pct": 22.6, "share_pct": 12.8, "dept_dimension": "Top-10 Engineering Group", "notes": "FTPA Top-N Country-Commodity"},
            {"department": "FTPA", "trade_type": "Export", "hs_code": "3808", "commodity": "Agrochemicals & Crop Protection", "partner_country": "Brazil", "region": "Latin America", "period": "FY 2025-26", "value_usd_mn": 1945.0, "value_inr_cr": 16435.3, "quantity": "285K MT", "yoy_growth_pct": 17.3, "share_pct": 8.6, "dept_dimension": "Emerging Market Hub", "notes": "FTPA Region × Country Growth"},
            {"department": "FTPA", "trade_type": "Export", "hs_code": "6204", "commodity": "Ready-Made Garments & Apparel", "partner_country": "United Arab Emirates", "region": "Middle East (GCC)", "period": "FY 2025-26", "value_usd_mn": 2110.8, "value_inr_cr": 17836.3, "quantity": "148M Pieces", "yoy_growth_pct": 9.4, "share_pct": 9.3, "dept_dimension": "Top-10 Textile Group", "notes": "FTPA Performance Matrix"},
        ]
        try:
            self.bulk_insert_import_export_records(starter_rows, created_by="system_seed")
        except Exception as exc:
            logger.warning("Failed seeding import_export_trade_data: %s", exc)

    def create_import_export_record(self, raw: Dict[str, Any], created_by: str = "") -> Dict[str, Any]:
        """Insert a single Import or Export record under EIDB, FTSPCC, or FTPA."""
        rec = self.normalize_ie_record(raw, created_by=created_by)
        with self._tx() as (cur, ph):
            cur.execute(
                f"""INSERT INTO import_export_trade_data (
                    department, trade_type, hs_code, commodity, partner_country,
                    region, period, value_usd_mn, value_inr_cr, quantity,
                    yoy_growth_pct, share_pct, dept_dimension, notes, created_by
                ) VALUES ({', '.join([ph] * 15)})""",
                (
                    rec["department"],
                    rec["trade_type"],
                    rec["hs_code"],
                    rec["commodity"],
                    rec["partner_country"],
                    rec["region"],
                    rec["period"],
                    rec["value_usd_mn"],
                    rec["value_inr_cr"],
                    rec["quantity"],
                    rec["yoy_growth_pct"],
                    rec["share_pct"],
                    rec["dept_dimension"],
                    rec["notes"],
                    rec["created_by"],
                ),
            )
            new_id = int(cur.lastrowid or 0)
            cur.execute(f"SELECT * FROM import_export_trade_data WHERE id = {ph}", (new_id,))
            row = cur.fetchone()
            return dict(row) if row else {"id": new_id, **rec}

    def bulk_insert_import_export_records(
        self,
        records: List[Dict[str, Any]],
        created_by: str = "",
    ) -> Dict[str, Any]:
        """Bulk insert Import/Export rows and return inserted + failed counts."""
        inserted = 0
        failed: List[Dict[str, Any]] = []
        normalized_rows: List[Dict[str, Any]] = []
        for idx, raw in enumerate(records, start=1):
            try:
                normalized_rows.append(self.normalize_ie_record(raw, created_by=created_by))
            except Exception as exc:
                failed.append({"row": idx, "error": str(exc)})

        if normalized_rows:
            with self._tx() as (cur, ph):
                sql = (
                    f"INSERT INTO import_export_trade_data ("
                    "department, trade_type, hs_code, commodity, partner_country, "
                    "region, period, value_usd_mn, value_inr_cr, quantity, "
                    "yoy_growth_pct, share_pct, dept_dimension, notes, created_by"
                    f") VALUES ({', '.join([ph] * 15)})"
                )
                for rec in normalized_rows:
                    cur.execute(
                        sql,
                        (
                            rec["department"],
                            rec["trade_type"],
                            rec["hs_code"],
                            rec["commodity"],
                            rec["partner_country"],
                            rec["region"],
                            rec["period"],
                            rec["value_usd_mn"],
                            rec["value_inr_cr"],
                            rec["quantity"],
                            rec["yoy_growth_pct"],
                            rec["share_pct"],
                            rec["dept_dimension"],
                            rec["notes"],
                            rec["created_by"],
                        ),
                    )
                    inserted += 1
        return {"inserted": inserted, "failed_count": len(failed), "failed": failed[:25]}

    def update_import_export_record(self, record_id: int, raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Update an existing Import/Export record by ID."""
        rec = self.normalize_ie_record(raw)
        with self._tx() as (cur, ph):
            cur.execute(f"SELECT id FROM import_export_trade_data WHERE id = {ph}", (int(record_id),))
            if not cur.fetchone():
                return None
            cur.execute(
                f"""UPDATE import_export_trade_data SET
                    department = {ph},
                    trade_type = {ph},
                    hs_code = {ph},
                    commodity = {ph},
                    partner_country = {ph},
                    region = {ph},
                    period = {ph},
                    value_usd_mn = {ph},
                    value_inr_cr = {ph},
                    quantity = {ph},
                    yoy_growth_pct = {ph},
                    share_pct = {ph},
                    dept_dimension = {ph},
                    notes = {ph},
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = {ph}""",
                (
                    rec["department"],
                    rec["trade_type"],
                    rec["hs_code"],
                    rec["commodity"],
                    rec["partner_country"],
                    rec["region"],
                    rec["period"],
                    rec["value_usd_mn"],
                    rec["value_inr_cr"],
                    rec["quantity"],
                    rec["yoy_growth_pct"],
                    rec["share_pct"],
                    rec["dept_dimension"],
                    rec["notes"],
                    int(record_id),
                ),
            )
            cur.execute(f"SELECT * FROM import_export_trade_data WHERE id = {ph}", (int(record_id),))
            row = cur.fetchone()
            return dict(row) if row else None

    def delete_import_export_record(self, record_id: int) -> bool:
        """Delete an Import/Export record by ID."""
        with self._tx() as (cur, ph):
            cur.execute(f"DELETE FROM import_export_trade_data WHERE id = {ph}", (int(record_id),))
            return bool(cur.rowcount)

    def query_import_export_records(
        self,
        department: str = "All",
        trade_type: str = "All",
        search: str = "",
        hs_code: str = "",
        period: str = "All",
        region: str = "All",
        limit: int = 500,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Query Import & Export records with department/flow/period/region filters and summary."""
        clauses: List[str] = ["1=1"]
        params: List[Any] = []

        dept_clean = str(department or "All").strip().upper()
        if dept_clean not in {"ALL", ""}:
            clauses.append("department = {ph}")
            params.append(dept_clean)

        flow_clean = str(trade_type or "All").strip().lower()
        if flow_clean in {"import", "export"}:
            clauses.append("LOWER(trade_type) = {ph}")
            params.append(flow_clean)

        period_clean = str(period or "All").strip()
        if period_clean and period_clean.lower() != "all":
            clauses.append("period = {ph}")
            params.append(period_clean)

        region_clean = str(region or "All").strip()
        if region_clean and region_clean.lower() != "all":
            clauses.append("region = {ph}")
            params.append(region_clean)

        hs_clean = str(hs_code or "").strip().replace(".", "").replace(" ", "").lower()
        if hs_clean:
            clauses.append("REPLACE(REPLACE(LOWER(hs_code), '.', ''), ' ', '') LIKE {ph}")
            params.append(f"{hs_clean}%")

        q_clean = str(search or "").strip().lower()
        if q_clean:
            like = f"%{q_clean}%"
            clauses.append(
                "(LOWER(commodity) LIKE {ph} OR LOWER(hs_code) LIKE {ph} OR LOWER(partner_country) LIKE {ph} "
                "OR LOWER(region) LIKE {ph} OR LOWER(dept_dimension) LIKE {ph} OR LOWER(COALESCE(notes, '')) LIKE {ph})"
            )
            params.extend([like] * 6)

        with self._tx() as (cur, ph):
            where_sql = " AND ".join(c.replace("{ph}", ph) for c in clauses)
            cur.execute(f"SELECT COUNT(*) AS cnt FROM import_export_trade_data WHERE {where_sql}", tuple(params))
            tot_row = cur.fetchone()
            total = int(tot_row["cnt"] if isinstance(tot_row, dict) else tot_row[0])

            cur.execute(
                f"""SELECT * FROM import_export_trade_data
                WHERE {where_sql}
                ORDER BY id DESC
                LIMIT {ph} OFFSET {ph}""",
                (*params, int(limit), int(offset)),
            )
            items = [dict(r) for r in cur.fetchall()]

            cur.execute(
                """SELECT
                    department,
                    trade_type,
                    COUNT(*) AS record_count,
                    COALESCE(SUM(value_usd_mn), 0) AS total_usd_mn,
                    COALESCE(SUM(value_inr_cr), 0) AS total_inr_cr
                FROM import_export_trade_data
                GROUP BY department, trade_type"""
            )
            agg_rows = [dict(r) for r in cur.fetchall()]

            cur.execute("SELECT DISTINCT period FROM import_export_trade_data ORDER BY period DESC")
            periods = [str(r["period"] if isinstance(r, dict) else r[0]) for r in cur.fetchall() if (r["period"] if isinstance(r, dict) else r[0])]

            cur.execute("SELECT DISTINCT region FROM import_export_trade_data ORDER BY region ASC")
            regions = [str(r["region"] if isinstance(r, dict) else r[0]) for r in cur.fetchall() if (r["region"] if isinstance(r, dict) else r[0])]

        dept_summary: Dict[str, Dict[str, Any]] = {
            d: {
                "department": d,
                "import_count": 0,
                "export_count": 0,
                "import_usd_mn": 0.0,
                "export_usd_mn": 0.0,
                "import_inr_cr": 0.0,
                "export_inr_cr": 0.0,
                "trade_balance_usd_mn": 0.0,
            }
            for d in self.VALID_IE_DEPARTMENTS
        }
        for r in agg_rows:
            d = str(r.get("department") or "").upper()
            t = str(r.get("trade_type") or "").lower()
            if d not in dept_summary:
                continue
            if t == "import":
                dept_summary[d]["import_count"] = int(r.get("record_count") or 0)
                dept_summary[d]["import_usd_mn"] = round(float(r.get("total_usd_mn") or 0.0), 2)
                dept_summary[d]["import_inr_cr"] = round(float(r.get("total_inr_cr") or 0.0), 2)
            elif t == "export":
                dept_summary[d]["export_count"] = int(r.get("record_count") or 0)
                dept_summary[d]["export_usd_mn"] = round(float(r.get("total_usd_mn") or 0.0), 2)
                dept_summary[d]["export_inr_cr"] = round(float(r.get("total_inr_cr") or 0.0), 2)
        for d_stats in dept_summary.values():
            d_stats["trade_balance_usd_mn"] = round(
                d_stats["export_usd_mn"] - d_stats["import_usd_mn"], 2
            )

        return {
            "items": items,
            "total": total,
            "departments": dept_summary,
            "periods": periods,
            "regions": regions,
        }

    def _has_tradestat_tables(self, cur: Any) -> bool:
        """Return True when production `import_data` and `export_data` tables exist."""
        try:
            if self.is_sqlite:
                cur.execute(
                    "SELECT COUNT(*) AS cnt FROM sqlite_master WHERE type='table' AND name IN ('import_data', 'export_data')"
                )
            elif self.is_postgres:
                cur.execute(
                    """SELECT COUNT(*) AS cnt FROM information_schema.tables
                    WHERE table_schema = current_schema() AND table_name IN ('import_data', 'export_data')"""
                )
            else:
                cur.execute(
                    """SELECT COUNT(*) AS cnt FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ('import_data', 'export_data')"""
                )
            row = cur.fetchone()
            cnt = int(row["cnt"] if isinstance(row, dict) else row[0])
            return cnt == 2
        except Exception:
            return False

    @staticmethod
    def _to_float_or_none(val: Any) -> Optional[float]:
        if val is None or val == "":
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    def query_trade_portal_records(
        self,
        flow: str = "Import",
        department: str = "All",
        hs_code: str = "",
        year: str = "All",
        limit: int = 100,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Query live `import_data` / `export_data` tables (EIDB, FTSPCC, FTPA) with HS code & year filtering."""
        flow_clean = "Export" if str(flow or "").strip().lower() == "export" else "Import"
        table_name = "export_data" if flow_clean == "Export" else "import_data"
        val_col = "export_value_usd_m" if flow_clean == "Export" else "import_value_usd_m"
        dept_clean = str(department or "All").strip().upper()
        hs_clean = "".join(ch for ch in str(hs_code or "").strip().upper() if ch.isalnum())
        year_clean = str(year or "All").strip()

        with self._tx() as (cur, ph):
            has_prod = self._has_tradestat_tables(cur)
            if not has_prod:
                # Fallback to `import_export_trade_data` when dedicated trade tables are not present
                fallback = self.query_import_export_records(
                    department=dept_clean,
                    trade_type=flow_clean,
                    hs_code=hs_clean,
                    period=year_clean,
                    limit=limit,
                    offset=offset,
                )
                mapped_items = []
                for it in fallback.get("items", []):
                    val_usd = self._to_float_or_none(it.get("value_usd_mn")) or 0.0
                    mapped_items.append({
                        "id": it.get("id"),
                        "department": it.get("department"),
                        "record_type": "trade_portal",
                        "report_category": it.get("dept_dimension") or "",
                        "trade_type": it.get("trade_type"),
                        "financial_year": it.get("period") or "",
                        "period": it.get("period") or "",
                        "hs_code_2": str(it.get("hs_code") or "")[:2],
                        "hs_code": it.get("hs_code") or "",
                        "commodity_code": it.get("hs_code") or "",
                        "chapter_name": it.get("dept_dimension") or "",
                        "heading_name": it.get("commodity") or "",
                        "international_subheading": it.get("partner_country") or "",
                        "classification_name": it.get("commodity") or "",
                        "commodity_name": it.get("commodity") or "",
                        "country_name": it.get("partner_country") or "",
                        "region": it.get("region") or "",
                        "value_usd_m": val_usd,
                        "import_value_usd_m": val_usd if flow_clean == "Import" else None,
                        "export_value_usd_m": val_usd if flow_clean == "Export" else None,
                        "share_pct": self._to_float_or_none(it.get("share_pct")),
                        "yoy_growth_pct": self._to_float_or_none(it.get("yoy_growth_pct")),
                        "trade_quantity": it.get("quantity") or "",
                        "quantity_unit": "",
                        "currency": "US $ Million",
                        "data_source": it.get("notes") or "Business Matrix",
                    })
                return {
                    "source_table": "import_export_trade_data",
                    "flow": flow_clean,
                    "department": dept_clean,
                    "total": int(fallback.get("total") or 0),
                    "total_value_usd_m": round(sum(float(x.get("value_usd_m") or 0.0) for x in mapped_items), 4),
                    "years": fallback.get("periods", []),
                    "items": mapped_items,
                }

            clauses: List[str] = ["1=1"]
            params: List[Any] = []
            if dept_clean in {"EIDB", "FTSPCC", "FTPA"}:
                clauses.append(f"department = {ph}")
                params.append(dept_clean)

            if year_clean and year_clean.lower() != "all":
                if len(year_clean) == 4 and year_clean.isdigit():
                    clauses.append(f"financial_year LIKE {ph}")
                    params.append(f"{year_clean}%")
                else:
                    clauses.append(f"financial_year = {ph}")
                    params.append(year_clean)

            if hs_clean:
                if len(hs_clean) <= 2:
                    clauses.append(
                        f"(hs_code_2 = {ph} OR commodity_code LIKE {ph} "
                        f"OR commodity_group_code = {ph} OR principal_commodity_code LIKE {ph})"
                    )
                    params.extend([hs_clean, f"{hs_clean}%", hs_clean, f"{hs_clean}%"])
                else:
                    clauses.append(
                        f"(commodity_code LIKE {ph} OR hs_code_2 = {ph} "
                        f"OR commodity_group_code LIKE {ph} OR principal_commodity_code LIKE {ph})"
                    )
                    params.extend([f"{hs_clean}%", hs_clean[:2], f"{hs_clean}%", f"{hs_clean}%"])

            where_sql = " AND ".join(clauses)

            cur.execute(
                f"SELECT COUNT(*) AS cnt, COALESCE(SUM({val_col}), 0) AS total_val FROM {table_name} WHERE {where_sql}",
                tuple(params),
            )
            agg_row = dict(cur.fetchone() or {})
            total = int(agg_row.get("cnt") or 0)
            total_val = round(float(agg_row.get("total_val") or 0.0), 4)

            val_col = "export_value_usd_m" if flow_clean == "Export" else "import_value_usd_m"
            ann_col = "annual_export_value_usd_m" if flow_clean == "Export" else "annual_import_value_usd_m"
            mon_col = "monthly_export_value_usd_m" if flow_clean == "Export" else "monthly_import_value_usd_m"
            if hs_clean:
                if dept_clean == "ALL":
                    order_sql = "CASE WHEN department = 'EIDB' THEN 0 WHEN department = 'FTSPCC' THEN 1 ELSE 2 END, financial_year DESC, id ASC"
                else:
                    order_sql = "financial_year DESC, id ASC"
            elif year_clean and year_clean.lower() != "all":
                order_sql = "financial_year DESC, id ASC"
            else:
                order_sql = "id ASC"
            cur.execute(
                f"""SELECT
                    id, department, record_type, report_category, trade_type,
                    financial_year, fiscal_year, period, month_label,
                    hs_code_2, chapter_name, heading_name, international_subheading,
                    classification_name, commodity_group_code, commodity_group_name,
                    sub_group_code, principal_commodity_code, commodity_code, commodity_name,
                    country_name, country_code, region, sub_region,
                    import_value_usd_m, export_value_usd_m,
                    {ann_col}, {mon_col},
                    trade_quantity, annual_quantity, monthly_quantity,
                    quantity_unit, share_pct, yoy_growth_pct, currency, data_source
                FROM {table_name}
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT {ph} OFFSET {ph}""",
                (*params, int(limit), int(offset)),
            )
            raw_items = [dict(r) for r in cur.fetchall()]

            years_cache_key = f"trade_years:{table_name}:{dept_clean}"
            years = self._cache_get(years_cache_key)
            if years is None:
                if dept_clean in {"EIDB", "FTSPCC", "FTPA"}:
                    cur.execute(
                        f"SELECT DISTINCT financial_year FROM {table_name} WHERE department = {ph} AND financial_year IS NOT NULL ORDER BY financial_year DESC",
                        (dept_clean,),
                    )
                else:
                    cur.execute(
                        f"SELECT DISTINCT financial_year FROM {table_name} WHERE financial_year IS NOT NULL ORDER BY financial_year DESC"
                    )
                years = [str(r["financial_year"] if isinstance(r, dict) else r[0]) for r in cur.fetchall() if (r["financial_year"] if isinstance(r, dict) else r[0])]
                self._cache_set(years_cache_key, years)

        items: List[Dict[str, Any]] = []
        for r in raw_items:
            val_usd = self._to_float_or_none(r.get(val_col))
            if val_usd is None:
                val_usd = self._to_float_or_none(r.get(ann_col))
            if val_usd is None:
                val_usd = self._to_float_or_none(r.get(mon_col))

            hs_display = (
                str(r.get("commodity_code") or "").strip()
                or str(r.get("hs_code_2") or "").strip()
                or str(r.get("commodity_group_code") or "").strip()
                or str(r.get("principal_commodity_code") or "").strip()
            )
            chapter_display = (
                str(r.get("chapter_name") or "").strip()
                or str(r.get("commodity_group_name") or "").strip()
                or (f"HS Chapter {r.get('hs_code_2')}" if r.get("hs_code_2") else str(r.get("report_category") or ""))
            )
            heading_display = (
                str(r.get("heading_name") or "").strip()
                or str(r.get("commodity_name") or "").strip()
                or str(r.get("country_name") or "").strip()
            )
            subheading_display = (
                str(r.get("international_subheading") or "").strip()
                or str(r.get("sub_group_code") or "").strip()
                or str(r.get("region") or "").strip()
                or str(r.get("month_label") or "").strip()
            )
            classification_display = (
                str(r.get("classification_name") or "").strip()
                or str(r.get("commodity_name") or "").strip()
                or str(r.get("country_name") or "").strip()
            )

            qty_val = self._to_float_or_none(r.get("trade_quantity"))
            if qty_val is None:
                qty_val = self._to_float_or_none(r.get("annual_quantity"))
            if qty_val is None:
                qty_val = self._to_float_or_none(r.get("monthly_quantity"))

            items.append({
                "id": int(r.get("id") or 0),
                "department": str(r.get("department") or ""),
                "record_type": str(r.get("record_type") or ""),
                "report_category": str(r.get("report_category") or ""),
                "trade_type": str(r.get("trade_type") or flow_clean),
                "financial_year": str(r.get("financial_year") or ""),
                "period": str(r.get("period") or ""),
                "month_label": str(r.get("month_label") or ""),
                "hs_code_2": str(r.get("hs_code_2") or ""),
                "hs_code": hs_display,
                "commodity_code": str(r.get("commodity_code") or ""),
                "chapter_name": chapter_display,
                "heading_name": heading_display,
                "international_subheading": subheading_display,
                "classification_name": classification_display,
                "commodity_name": str(r.get("commodity_name") or ""),
                "country_name": str(r.get("country_name") or ""),
                "region": str(r.get("region") or ""),
                "value_usd_m": val_usd,
                "import_value_usd_m": self._to_float_or_none(r.get("import_value_usd_m")),
                "export_value_usd_m": self._to_float_or_none(r.get("export_value_usd_m")),
                "share_pct": self._to_float_or_none(r.get("share_pct")),
                "yoy_growth_pct": self._to_float_or_none(r.get("yoy_growth_pct")),
                "trade_quantity": qty_val,
                "quantity_unit": str(r.get("quantity_unit") or ""),
                "currency": str(r.get("currency") or "US $ Million"),
                "data_source": str(r.get("data_source") or ""),
            })

        return {
            "source_table": table_name,
            "flow": flow_clean,
            "department": dept_clean,
            "total": total,
            "total_value_usd_m": total_val,
            "years": years,
            "items": items,
        }


