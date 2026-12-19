"""Database manager for Outside India Business Ideas and shared taxonomy tables.

Supports both SQLAlchemy ORM and pure-Python PyMySQL / sqlite3 DBAPI fallback
(matching DatabaseManager in database/connection.py for Windows App-Control compatibility).
"""

from __future__ import annotations

import difflib
import json
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

try:
    import pymysql
    from pymysql.cursors import DictCursor
except ImportError:
    pymysql = None  # type: ignore[assignment]
    DictCursor = None  # type: ignore[assignment,misc]

from config.international_settings import (
    DEFAULT_ECONOMIC_SECTORS,
    compute_international_fingerprint,
    normalize_taxonomy_name,
)
from config.settings import BASE_DIR, get_settings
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

logger = logging.getLogger("business_matrix.international_db")


def append_subscription_acl_clauses(
    clauses: List[str],
    params: List[Any],
    allowed_categories: Optional[List[str]] = None,
    allowed_pairs: Optional[List[Tuple[str, str]]] = None,
) -> None:
    """Append SQL WHERE clauses enforcing subscription category & (category, subcategory) ACLs."""
    if allowed_categories is not None:
        clean_cats = [str(c or "").strip().lower() for c in allowed_categories if str(c or "").strip()]
        if not clean_cats:
            clauses.append("1 = 0")
        else:
            ph_list = ", ".join(["{ph}"] * len(clean_cats))
            clauses.append(f"LOWER(TRIM(category)) IN ({ph_list})")
            params.extend(clean_cats)
    if allowed_pairs is not None:
        clean_pairs = [
            (str(cat or "").strip().lower(), str(sub or "").strip().lower())
            for cat, sub in allowed_pairs
            if str(sub or "").strip()
        ]
        if not clean_pairs:
            clauses.append("1 = 0")
        else:
            pair_sqls: List[str] = []
            for cat_l, sub_l in clean_pairs:
                if cat_l:
                    pair_sqls.append("(LOWER(TRIM(category)) = {ph} AND LOWER(TRIM(subcategory)) = {ph})")
                    params.extend([cat_l, sub_l])
                else:
                    pair_sqls.append("LOWER(TRIM(subcategory)) = {ph}")
                    params.append(sub_l)
            clauses.append("(" + " OR ".join(pair_sqls) + ")")


def pick_round_robin_subcategories(
    rows: List[Dict[str, Any]],
    limit: int,
    section: str,
) -> List[Dict[str, str]]:
    """Select up to `limit` distinct (category, subcategory) pairs distributed evenly across categories."""
    cap = max(0, int(limit or 0))
    if cap <= 0 or not rows:
        return []
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    cat_order: List[str] = []
    for row in rows:
        cat = str(row.get("category") or "").strip()
        sub = str(row.get("subcategory") or "").strip()
        if not cat or not sub:
            continue
        key = cat.lower()
        if key not in buckets:
            buckets[key] = []
            cat_order.append(key)
        buckets[key].append(row)

    picked: List[Dict[str, str]] = []
    seen_pairs: Set[Tuple[str, str]] = set()
    idx = 0
    while len(picked) < cap:
        progressed = False
        for key in cat_order:
            if idx < len(buckets[key]):
                row = buckets[key][idx]
                cat = str(row["category"]).strip()
                sub = str(row["subcategory"]).strip()
                pair_k = (cat.lower(), sub.lower())
                if pair_k not in seen_pairs:
                    seen_pairs.add(pair_k)
                    picked.append({"section": section, "category": cat, "subcategory": sub})
                    progressed = True
                    if len(picked) >= cap:
                        break
        if not progressed:
            break
        idx += 1
    return picked

try:
    from sqlalchemy import create_engine, func, select, text
    from sqlalchemy.orm import sessionmaker

    from database.international_models import (
        BusinessCategory,
        BusinessSubcategory,
        EconomicSector,
        InternationalAutomationRun,
        InternationalBusinessIdea,
        InternationalResearchLog,
    )
    from database.models import Base

    SQLALCHEMY_AVAILABLE = True
except ImportError as _sa_err:
    SQLALCHEMY_AVAILABLE = False
    logger.warning("SQLAlchemy unavailable for international DB (%s); using pure-Python DBAPI backend.", _sa_err)


SQLITE_INTERNATIONAL_DDL = """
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
    source_scope TEXT NOT NULL DEFAULT 'international',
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
    source_scope TEXT NOT NULL DEFAULT 'international',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (category_id) REFERENCES business_categories(id) ON DELETE CASCADE,
    UNIQUE (category_id, normalized_name)
);

CREATE TABLE IF NOT EXISTS international_business_ideas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sr_no INTEGER NOT NULL,
    record_hash TEXT NOT NULL UNIQUE,
    business_name TEXT NOT NULL,
    sector_id INTEGER NOT NULL,
    category_id INTEGER NOT NULL,
    subcategory_id INTEGER NOT NULL,
    economic_sector TEXT NOT NULL,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    business_type TEXT NOT NULL,
    business_description TEXT NOT NULL,
    source_country TEXT NOT NULL,
    source_city TEXT NOT NULL,
    original_investment TEXT NOT NULL,
    original_currency TEXT NOT NULL,
    investment_required_in_india TEXT NOT NULL,
    indian_market_potential TEXT NOT NULL,
    indian_competitors TEXT NOT NULL,
    india_adaptation_possibility TEXT NOT NULL,
    required_changes_for_india TEXT NOT NULL,
    suitable_indian_locations TEXT NOT NULL,
    machinery_and_equipment TEXT NOT NULL,
    raw_material TEXT NOT NULL,
    employment TEXT NOT NULL,
    skills_required TEXT NOT NULL,
    ai_implementation TEXT NOT NULL DEFAULT 'No',
    robots_used TEXT NOT NULL DEFAULT 'No',
    source_url TEXT NOT NULL,
    research_date TEXT NOT NULL,
    verification_status TEXT NOT NULL DEFAULT 'Pending Verification',
    approval_status TEXT NOT NULL DEFAULT 'Approved',
    ai_provider TEXT,
    ai_model TEXT,
    batch_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (sector_id) REFERENCES economic_sectors(id) ON DELETE RESTRICT,
    FOREIGN KEY (category_id) REFERENCES business_categories(id) ON DELETE RESTRICT,
    FOREIGN KEY (subcategory_id) REFERENCES business_subcategories(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS international_research_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idea_id INTEGER,
    batch_id TEXT,
    target_country TEXT NOT NULL,
    target_category TEXT,
    business_name TEXT,
    ai_provider TEXT NOT NULL,
    ai_model TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_ms INTEGER,
    error_message TEXT,
    warnings_json TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (idea_id) REFERENCES international_business_ideas(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS international_automation_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL UNIQUE,
    countries_json TEXT NOT NULL,
    categories_json TEXT NOT NULL,
    requested_count INTEGER NOT NULL DEFAULT 5,
    status TEXT NOT NULL DEFAULT 'RUNNING',
    processed_count INTEGER NOT NULL DEFAULT 0,
    succeeded_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    last_checkpoint_json TEXT,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


SECTOR_KEYWORD_HINTS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("Technology", ("ai", "artificial intelligence", "software", "saas", "digital", "data", "iot", "electronics", "semiconductor", "cloud", "cyber", "it ")),
    ("Healthcare & Life Sciences", ("health", "pharma", "medical", "biotech", "diagnostic", "hospital", "clinic", "wellness")),
    ("Clean Energy & Sustainability", ("energy", "solar", "wind", "ev ", "battery", "waste", "recycling", "environment", "esg", "water", "carbon", "green")),
    ("Advanced Manufacturing & Robotics", ("manufacturing", "robot", "automation", "machinery", "industrial", "defence", "defense", "aerospace", "chemical", "textile", "plastic", "metal", "electrical")),
    ("AgriTech & Food Systems", ("agri", "farm", "food", "beverage", "dairy", "aquaculture", "fish", "poultry", "organic")),
    ("FinTech & Business Services", ("fintech", "bfsi", "finance", "bank", "tax", "legal", "insurance", "accounting", "compliance", "consulting", "hr")),
    ("E-Commerce & Retail Tech", ("retail", "commerce", "e-commerce", "marketplace", "d2c", "fashion", "consumer goods", "fmcg")),
    ("Logistics & Mobility", ("logistics", "transport", "supply chain", "fleet", "warehouse", "delivery", "mobility", "railway", "aviation", "shipping")),
    ("Education & EdTech", ("education", "edtech", "skill", "training", "learning", "academy")),
    ("Construction & PropTech", ("construction", "real estate", "proptech", "building", "ceramic", "glass", "hardware", "facility")),
    ("Media & Creative Economy", ("media", "entertainment", "gaming", "event", "travel", "tourism", "hospitality", "creator", "advertising")),
)


def infer_economic_sector(category_name: str, explicit_sector: str = "") -> str:
    """Map an explicit or category-derived name to a clean Economic Sector."""
    if explicit_sector and explicit_sector.strip():
        return explicit_sector.strip()
    lowered = f" {category_name.strip().lower()} "
    for sector_name, keywords in SECTOR_KEYWORD_HINTS:
        if any(kw in lowered for kw in keywords):
            return sector_name
    return "Consumer Services & Lifestyle"


class InternationalDatabaseManager:
    """Manages MySQL / SQLite storage for Outside India Business Ideas and shared taxonomy."""

    def __init__(self, database_uri: Optional[str] = None, auto_create_mysql_db: bool = True) -> None:
        settings = get_settings()
        self.database_uri = database_uri or settings.sqlalchemy_database_uri
        self.auto_create_mysql_db = auto_create_mysql_db
        self._engine: Optional[Any] = None
        self._session_factory: Optional[Any] = None
        self._db_lock = threading.RLock()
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

    @property
    def use_sqlalchemy(self) -> bool:
        return SQLALCHEMY_AVAILABLE and not self.is_sqlite

    @property
    def engine(self) -> Any:
        if not SQLALCHEMY_AVAILABLE:
            return None
        if self._engine is None:
            kwargs: Dict[str, Any] = {"pool_pre_ping": True, "future": True}
            if self.database_uri.startswith("mysql") or self.is_postgres:
                settings = get_settings()
                kwargs["pool_size"] = settings.pg_pool_size if self.is_postgres else settings.mysql_pool_size
                kwargs["max_overflow"] = settings.pg_max_overflow if self.is_postgres else settings.mysql_max_overflow
                kwargs["pool_recycle"] = 1800
            self._engine = create_engine(self.database_uri, **kwargs)
        return self._engine

    @property
    def session_factory(self) -> Any:
        if self._session_factory is None:
            self._session_factory = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)
        return self._session_factory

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
    def _dbapi_tx(self) -> Iterator[Tuple[Any, str]]:
        if self.is_sqlite:
            with self._db_lock:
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

    @contextmanager
    def session_scope(self) -> Iterator[Any]:
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def test_connection(self) -> Tuple[bool, str]:
        try:
            if self.use_sqlalchemy:
                with self.engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
            else:
                with self._dbapi_tx() as (cur, _ph):
                    cur.execute("SELECT 1")
            return True, "Database connection successful."
        except Exception as exc:
            return False, f"Database connection failed: {exc}"

    def init_database(self, sync_indian_categories: bool = True) -> None:
        """Create international and taxonomy tables without touching existing Indian data."""
        settings = get_settings()
        if self.use_sqlalchemy:
            if self.auto_create_mysql_db and self.database_uri.startswith("mysql"):
                bootstrap_engine = create_engine(settings.sqlalchemy_server_uri, pool_pre_ping=True, future=True)
                try:
                    with bootstrap_engine.begin() as conn:
                        conn.execute(
                            text(
                                f"CREATE DATABASE IF NOT EXISTS `{settings.mysql_database}` "
                                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                            )
                        )
                finally:
                    bootstrap_engine.dispose()
            Base.metadata.create_all(self.engine)
        elif self.is_sqlite:
            Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.sqlite_path)
            try:
                conn.executescript(SQLITE_INTERNATIONAL_DDL)
                conn.commit()
            finally:
                conn.close()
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
            schema_sql = (BASE_DIR / "database" / "international_schema.sql").read_text(encoding="utf-8")
            statements = [s.strip() for s in schema_sql.split(";") if s.strip()]
            conn = self._connect_mysql(include_db=True)
            try:
                with conn.cursor() as cur:
                    for stmt in statements:
                        if stmt.upper().startswith(("CREATE DATABASE", "USE ")):
                            continue
                        cur.execute(stmt)
                    cur.execute(
                        """SELECT INDEX_NAME FROM information_schema.STATISTICS
                        WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'international_business_ideas'""",
                        (settings.mysql_database,),
                    )
                    existing_idxs = {r["INDEX_NAME"] for r in cur.fetchall()}
                    extra_idxs = {
                        "idx_intl_ideas_subcategory": "CREATE INDEX idx_intl_ideas_subcategory ON international_business_ideas(subcategory)",
                        "idx_intl_ideas_currency": "CREATE INDEX idx_intl_ideas_currency ON international_business_ideas(original_currency)",
                        "idx_intl_cat_ai_rob": "CREATE INDEX idx_intl_cat_ai_rob ON international_business_ideas(category, ai_implementation, robots_used)",
                        "idx_intl_updated_at": "CREATE INDEX idx_intl_updated_at ON international_business_ideas(updated_at)",
                        "idx_intl_created_at": "CREATE INDEX idx_intl_created_at ON international_business_ideas(created_at)",
                        "idx_intl_country_cov": "CREATE INDEX idx_intl_country_cov ON international_business_ideas(source_country, india_adaptation_possibility, ai_implementation, robots_used, research_date)",
                        "idx_intl_adapt_id": "CREATE INDEX idx_intl_adapt_id ON international_business_ideas(india_adaptation_possibility, id)",
                        "idx_intl_stats_cov": "CREATE INDEX idx_intl_stats_cov ON international_business_ideas(india_adaptation_possibility, ai_implementation, robots_used, created_at)",
                    }
                    for idx_name, ddl in extra_idxs.items():
                        if idx_name not in existing_idxs:
                            cur.execute(ddl)
                conn.commit()
            finally:
                conn.close()

        self._seed_economic_sectors()
        if sync_indian_categories:
            self._sync_existing_indian_taxonomy()
        logger.info("Initialized Outside India database schema and taxonomy successfully.")

    def _seed_economic_sectors(self) -> None:
        with self._dbapi_tx() as (cur, ph):
            for name, desc in DEFAULT_ECONOMIC_SECTORS:
                norm = normalize_taxonomy_name(name)
                cur.execute(f"SELECT id FROM economic_sectors WHERE normalized_name = {ph}", (norm,))
                if cur.fetchone() is None:
                    cur.execute(
                        f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                        (name, norm, desc),
                    )

    def _sync_existing_indian_taxonomy(self) -> None:
        """Read distinct categories from existing Indian `business_ideas` (read-only) into shared taxonomy."""
        try:
            with self._dbapi_tx() as (cur, ph):
                if self.is_sqlite:
                    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='business_ideas'")
                    if cur.fetchone() is None:
                        return
                elif self.is_postgres:
                    cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = current_schema() AND tablename = 'business_ideas'")
                    if cur.fetchone() is None:
                        return
                else:
                    cur.execute("SHOW TABLES LIKE 'business_ideas'")
                    if cur.fetchone() is None:
                        return

                cur.execute("SELECT DISTINCT category FROM business_ideas WHERE category IS NOT NULL AND category <> ''")
                cat_rows = cur.fetchall()

                # Preload sectors
                cur.execute("SELECT id, name, normalized_name FROM economic_sectors")
                sectors = {r["normalized_name"]: (int(r["id"]), r["name"]) for r in cur.fetchall()}

                for row in cat_rows:
                    cat_name = str(row["category"]).strip()
                    if not cat_name:
                        continue
                    cat_norm = normalize_taxonomy_name(cat_name)
                    sector_name = infer_economic_sector(cat_name)
                    sector_norm = normalize_taxonomy_name(sector_name)
                    if sector_norm not in sectors:
                        cur.execute(
                            f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                            (sector_name, sector_norm, "Auto-mapped sector"),
                        )
                        sectors[sector_norm] = (int(cur.lastrowid), sector_name)
                    sector_id = sectors[sector_norm][0]

                    cur.execute(
                        f"SELECT id, source_scope FROM business_categories WHERE normalized_name = {ph}",
                        (cat_norm,),
                    )
                    existing_cat = cur.fetchone()
                    if existing_cat is None:
                        cur.execute(
                            f"""INSERT INTO business_categories (sector_id, name, normalized_name, source_scope)
                            VALUES ({ph}, {ph}, {ph}, {ph})""",
                            (sector_id, cat_name, cat_norm, "indian"),
                        )
        except Exception as exc:
            logger.warning("Non-fatal taxonomy sync skipped: %s", exc)

    @staticmethod
    def _fuzzy_find_match(target_norm: str, candidates: List[Dict[str, Any]], threshold: float = 0.90) -> Optional[Dict[str, Any]]:
        for c in candidates:
            if c["normalized_name"] == target_norm:
                return c
        best_match: Optional[Dict[str, Any]] = None
        best_ratio = 0.0
        for c in candidates:
            ratio = difflib.SequenceMatcher(None, target_norm, c["normalized_name"]).ratio()
            if ratio >= threshold and ratio > best_ratio:
                best_ratio = ratio
                best_match = c
        return best_match

    def resolve_or_create_taxonomy(
        self,
        economic_sector: str,
        category: str,
        subcategory: str,
        scope: str = "international",
    ) -> Dict[str, Any]:
        """Resolve or create Economic Sector -> Category -> Subcategory with duplicate prevention."""
        sector_clean = infer_economic_sector(category, economic_sector)
        cat_clean = " ".join(str(category or "General Business").strip().split())
        sub_clean = " ".join(str(subcategory or cat_clean).strip().split())

        sector_norm = normalize_taxonomy_name(sector_clean)
        cat_norm = normalize_taxonomy_name(cat_clean)
        sub_norm = normalize_taxonomy_name(sub_clean)

        created_sector = False
        created_category = False
        created_subcategory = False

        with self._dbapi_tx() as (cur, ph):
            # 1. Economic Sector
            cur.execute("SELECT id, name, normalized_name FROM economic_sectors")
            all_sectors = [dict(r) for r in cur.fetchall()]
            matched_sector = self._fuzzy_find_match(sector_norm, all_sectors, threshold=0.88)
            if matched_sector is None:
                cur.execute(
                    f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                    (sector_clean, sector_norm, f"Economic sector for {sector_clean}"),
                )
                sector_id = int(cur.lastrowid)
                canonical_sector = sector_clean
                created_sector = True
            else:
                sector_id = int(matched_sector["id"])
                canonical_sector = matched_sector["name"]

            # 2. Category (check globally across scopes so Indian & International share taxonomy cleanly)
            cur.execute("SELECT id, sector_id, name, normalized_name, source_scope FROM business_categories")
            all_cats = [dict(r) for r in cur.fetchall()]
            matched_cat = self._fuzzy_find_match(cat_norm, all_cats, threshold=0.90)
            if matched_cat is None:
                cur.execute(
                    f"""INSERT INTO business_categories (sector_id, name, normalized_name, source_scope)
                    VALUES ({ph}, {ph}, {ph}, {ph})""",
                    (sector_id, cat_clean, cat_norm, scope),
                )
                category_id = int(cur.lastrowid)
                canonical_category = cat_clean
                created_category = True
            else:
                category_id = int(matched_cat["id"])
                canonical_category = matched_cat["name"]
                if matched_cat["source_scope"] == "indian" and scope == "international":
                    cur.execute(
                        f"UPDATE business_categories SET source_scope = 'shared' WHERE id = {ph}",
                        (category_id,),
                    )

            # 3. Subcategory within Category
            cur.execute(
                f"SELECT id, name, normalized_name, source_scope FROM business_subcategories WHERE category_id = {ph}",
                (category_id,),
            )
            cat_subs = [dict(r) for r in cur.fetchall()]
            matched_sub = self._fuzzy_find_match(sub_norm, cat_subs, threshold=0.90)
            if matched_sub is None:
                cur.execute(
                    f"""INSERT INTO business_subcategories (category_id, name, normalized_name, source_scope)
                    VALUES ({ph}, {ph}, {ph}, {ph})""",
                    (category_id, sub_clean, sub_norm, scope),
                )
                subcategory_id = int(cur.lastrowid)
                canonical_subcategory = sub_clean
                created_subcategory = True
            else:
                subcategory_id = int(matched_sub["id"])
                canonical_subcategory = matched_sub["name"]
                if matched_sub["source_scope"] == "indian" and scope == "international":
                    cur.execute(
                        f"UPDATE business_subcategories SET source_scope = 'shared' WHERE id = {ph}",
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

    def is_duplicate_idea(
        self,
        business_name: str,
        source_country: str,
        subcategory: str = "",
    ) -> bool:
        """Check exact fingerprint and near-identical business names in the same country."""
        rec_hash = compute_international_fingerprint(business_name, source_country, subcategory)
        norm_target = normalize_taxonomy_name(business_name)
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"SELECT id FROM international_business_ideas WHERE record_hash = {ph}",
                (rec_hash,),
            )
            if cur.fetchone() is not None:
                return True

            cur.execute(
                f"SELECT business_name FROM international_business_ideas WHERE LOWER(source_country) = {ph}",
                (source_country.strip().lower(),),
            )
            for row in cur.fetchall():
                existing_norm = normalize_taxonomy_name(row["business_name"])
                if existing_norm == norm_target:
                    return True
                if norm_target and existing_norm and difflib.SequenceMatcher(None, norm_target, existing_norm).ratio() >= 0.95:
                    return True
        return False

    def get_existing_business_names(self, limit: int = 300) -> List[str]:
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"SELECT business_name, source_country FROM international_business_ideas ORDER BY id DESC LIMIT {ph}",
                (int(limit),),
            )
            return [f"{r['business_name']} ({r['source_country']})" for r in cur.fetchall()]

    def save_international_idea(
        self,
        data: Dict[str, str],
        verification_status: str,
        approval_status: str,
        ai_provider: str,
        ai_model: str,
        batch_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
        warnings: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Resolve taxonomy, prevent duplicates, insert idea + research log atomically."""
        business_name = data["business_name"].strip()
        source_country = data["source_country"].strip()
        subcategory_raw = data["subcategory"].strip()

        if self.is_duplicate_idea(business_name, source_country, subcategory_raw):
            self.log_international_attempt(
                batch_id=batch_id,
                target_country=source_country,
                target_category=data.get("category", ""),
                business_name=business_name,
                ai_provider=ai_provider,
                ai_model=ai_model,
                status="DUPLICATE",
                duration_ms=duration_ms,
                error_message="Duplicate business idea detected.",
            )
            return {"inserted": False, "duplicate": True, "idea_id": None}

        taxonomy = self.resolve_or_create_taxonomy(
            economic_sector=data["economic_sector"],
            category=data["category"],
            subcategory=subcategory_raw,
            scope="international",
        )

        rec_hash = compute_international_fingerprint(
            business_name, source_country, taxonomy["subcategory"]
        )
        research_date_str = data.get("research_date") or date.today().isoformat()

        with self._dbapi_tx() as (cur, ph):
            cur.execute("SELECT COALESCE(MAX(sr_no), 0) AS max_sr FROM international_business_ideas")
            max_sr = int(cur.fetchone()["max_sr"] or 0)
            next_sr_no = max_sr + 1

            cur.execute(
                f"""INSERT INTO international_business_ideas (
                    sr_no, record_hash, business_name,
                    sector_id, category_id, subcategory_id,
                    economic_sector, category, subcategory,
                    business_type, business_description,
                    source_country, source_city,
                    original_investment, original_currency, investment_required_in_india,
                    indian_market_potential, indian_competitors, india_adaptation_possibility,
                    required_changes_for_india, suitable_indian_locations,
                    machinery_and_equipment, raw_material, employment, skills_required,
                    ai_implementation, robots_used, source_url, research_date,
                    verification_status, approval_status, ai_provider, ai_model, batch_id
                ) VALUES ({', '.join([ph] * 34)})""",
                (
                    next_sr_no,
                    rec_hash,
                    business_name,
                    taxonomy["sector_id"],
                    taxonomy["category_id"],
                    taxonomy["subcategory_id"],
                    taxonomy["economic_sector"],
                    taxonomy["category"],
                    taxonomy["subcategory"],
                    data["business_type"],
                    data["business_description"],
                    source_country,
                    data["source_city"],
                    data["original_investment"],
                    data["original_currency"],
                    data["investment_required_in_india"],
                    data["indian_market_potential"],
                    data["indian_competitors"],
                    data["india_adaptation_possibility"],
                    data["required_changes_for_india"],
                    data["suitable_indian_locations"],
                    data["machinery_and_equipment"],
                    data["raw_material"],
                    data["employment"],
                    data["skills_required"],
                    data["ai_implementation"],
                    data["robots_used"],
                    data["source_url"],
                    research_date_str,
                    verification_status,
                    approval_status,
                    ai_provider,
                    ai_model,
                    batch_id,
                ),
            )
            idea_id = int(cur.lastrowid)

            cur.execute(
                f"""INSERT INTO international_research_logs (
                    idea_id, batch_id, target_country, target_category, business_name,
                    ai_provider, ai_model, status, duration_ms, warnings_json
                ) VALUES ({', '.join([ph] * 10)})""",
                (
                    idea_id,
                    batch_id,
                    source_country,
                    taxonomy["category"],
                    business_name,
                    ai_provider,
                    ai_model,
                    "SUCCESS",
                    duration_ms,
                    json.dumps(warnings or [], ensure_ascii=False),
                ),
            )

        self.invalidate_cache()
        return {
            "inserted": True,
            "duplicate": False,
            "idea_id": idea_id,
            "sr_no": next_sr_no,
            "taxonomy": taxonomy,
        }

    def log_international_attempt(
        self,
        batch_id: Optional[str],
        target_country: str,
        target_category: str,
        business_name: str,
        ai_provider: str,
        ai_model: str,
        status: str,
        duration_ms: Optional[int] = None,
        error_message: Optional[str] = None,
        warnings: Optional[List[str]] = None,
    ) -> None:
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"""INSERT INTO international_research_logs (
                    idea_id, batch_id, target_country, target_category, business_name,
                    ai_provider, ai_model, status, duration_ms, error_message, warnings_json
                ) VALUES ({', '.join([ph] * 11)})""",
                (
                    None,
                    batch_id,
                    target_country,
                    target_category,
                    business_name,
                    ai_provider,
                    ai_model,
                    status,
                    duration_ms,
                    error_message,
                    json.dumps(warnings or [], ensure_ascii=False),
                ),
            )

    def upsert_automation_run(
        self,
        batch_id: str,
        countries: List[str],
        categories: List[str],
        requested_count: int,
        status: str,
        processed_count: int = 0,
        succeeded_count: int = 0,
        failed_count: int = 0,
        duplicate_count: int = 0,
        checkpoint: Optional[Dict[str, Any]] = None,
        finished: bool = False,
    ) -> None:
        now_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        finished_val = now_str if finished else None
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"SELECT id FROM international_automation_runs WHERE batch_id = {ph}",
                (batch_id,),
            )
            if cur.fetchone() is None:
                cur.execute(
                    f"""INSERT INTO international_automation_runs (
                        batch_id, countries_json, categories_json, requested_count,
                        status, processed_count, succeeded_count, failed_count, duplicate_count,
                        last_checkpoint_json, finished_at
                    ) VALUES ({', '.join([ph] * 11)})""",
                    (
                        batch_id,
                        json.dumps(countries),
                        json.dumps(categories),
                        int(requested_count),
                        status,
                        int(processed_count),
                        int(succeeded_count),
                        int(failed_count),
                        int(duplicate_count),
                        json.dumps(checkpoint or {}),
                        finished_val,
                    ),
                )
            else:
                cur.execute(
                    f"""UPDATE international_automation_runs SET
                        status = {ph}, processed_count = {ph}, succeeded_count = {ph},
                        failed_count = {ph}, duplicate_count = {ph}, last_checkpoint_json = {ph},
                        finished_at = COALESCE({ph}, finished_at), updated_at = CURRENT_TIMESTAMP
                    WHERE batch_id = {ph}""",
                    (
                        status,
                        int(processed_count),
                        int(succeeded_count),
                        int(failed_count),
                        int(duplicate_count),
                        json.dumps(checkpoint or {}),
                        finished_val,
                        batch_id,
                    ),
                )

    def update_approval_status(self, idea_id: int, approval_status: str) -> None:
        if approval_status not in {"Approved", "Pending", "Rejected"}:
            raise ValueError(f"Invalid approval status: {approval_status}")
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"UPDATE international_business_ideas SET approval_status = {ph}, updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                (approval_status, int(idea_id)),
            )
        self.invalidate_cache()

    def update_international_idea(self, idea_id: int, updates: Dict[str, Any]) -> bool:
        allowed_fields = {
            "business_name",
            "business_type",
            "business_description",
            "source_country",
            "source_city",
            "original_investment",
            "original_currency",
            "investment_required_in_india",
            "indian_market_potential",
            "indian_competitors",
            "india_adaptation_possibility",
            "required_changes_for_india",
            "suitable_indian_locations",
            "machinery_and_equipment",
            "raw_material",
            "employment",
            "skills_required",
            "ai_implementation",
            "robots_used",
            "verification_status",
            "approval_status",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed_fields and v is not None}
        if not filtered:
            return False
        with self._dbapi_tx() as (cur, ph):
            sets = ", ".join(f"{k} = {ph}" for k in filtered)
            params = list(filtered.values()) + [int(idea_id)]
            cur.execute(
                f"UPDATE international_business_ideas SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                tuple(params),
            )
            ok = cur.rowcount > 0
        if ok:
            self.invalidate_cache()
        return ok

    def delete_international_idea(self, idea_id: int) -> bool:
        with self._dbapi_tx() as (cur, ph):
            cur.execute(f"DELETE FROM international_business_ideas WHERE id = {ph}", (int(idea_id),))
            ok = cur.rowcount > 0
        if ok:
            self.invalidate_cache()
        return ok

    def get_kpis(self) -> Dict[str, Any]:
        with self._dbapi_tx() as (cur, _ph):
            cur.execute("SELECT COUNT(*) AS c FROM international_business_ideas")
            total_ideas = int(cur.fetchone()["c"])

            cur.execute("SELECT COUNT(DISTINCT source_country) AS c FROM international_business_ideas")
            countries_covered = int(cur.fetchone()["c"])

            cur.execute("SELECT COUNT(*) AS c FROM economic_sectors")
            total_sectors = int(cur.fetchone()["c"])

            cur.execute(
                "SELECT COUNT(*) AS c FROM business_categories WHERE source_scope IN ('international', 'shared')"
            )
            intl_categories = int(cur.fetchone()["c"])

            cur.execute("SELECT COUNT(*) AS c FROM business_categories")
            all_categories = int(cur.fetchone()["c"])

            cur.execute(
                "SELECT COUNT(*) AS c FROM business_subcategories WHERE source_scope IN ('international', 'shared')"
            )
            intl_subcategories = int(cur.fetchone()["c"])

            cur.execute(
                "SELECT COUNT(*) AS c FROM international_business_ideas WHERE LOWER(india_adaptation_possibility) IN ('high', 'medium')"
            )
            adaptation_opportunities = int(cur.fetchone()["c"])

            cur.execute("SELECT COUNT(*) AS c FROM international_business_ideas WHERE approval_status = 'Approved'")
            approved_ideas = int(cur.fetchone()["c"])

            cur.execute("SELECT COUNT(*) AS c FROM international_business_ideas WHERE approval_status = 'Pending'")
            pending_ideas = int(cur.fetchone()["c"])

            if self.is_sqlite:
                cur.execute(
                    "SELECT COUNT(*) AS c FROM international_business_ideas WHERE date(research_date) >= date('now', '-7 days')"
                )
            elif self.is_postgres:
                cur.execute(
                    "SELECT COUNT(*) AS c FROM international_business_ideas WHERE research_date >= CURRENT_DATE - INTERVAL '7 days'"
                )
            else:
                cur.execute(
                    "SELECT COUNT(*) AS c FROM international_business_ideas WHERE research_date >= DATE_SUB(CURDATE(), INTERVAL 7 DAY)"
                )
            recently_added = int(cur.fetchone()["c"])

        return {
            "total_international_ideas": total_ideas,
            "countries_covered": countries_covered,
            "total_sectors": total_sectors,
            "total_categories": intl_categories if intl_categories > 0 else all_categories,
            "all_taxonomy_categories": all_categories,
            "total_subcategories": intl_subcategories,
            "india_adaptation_opportunities": adaptation_opportunities,
            "approved_ideas": approved_ideas,
            "pending_ideas": pending_ideas,
            "recently_added_ideas": recently_added,
        }

    def query_countries_summary(self) -> List[Dict[str, Any]]:
        cached = self._cache_get("countries_summary")
        if cached is not None:
            return cached
        with self._dbapi_tx() as (cur, _ph):
            high_expr = (
                "LOWER(india_adaptation_possibility) = 'high'"
                if self.is_sqlite
                else "india_adaptation_possibility = 'High'"
            )
            cur.execute(
                f"""SELECT source_country AS country,
                    COUNT(*) AS total_ideas,
                    SUM(CASE WHEN {high_expr} THEN 1 ELSE 0 END) AS high_adaptation,
                    SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) AS ai_enabled,
                    SUM(CASE WHEN robots_used = 'Yes' THEN 1 ELSE 0 END) AS robotics_enabled,
                    MAX(research_date) AS latest_research_date
                FROM international_business_ideas
                GROUP BY source_country
                ORDER BY total_ideas DESC, source_country ASC"""
            )
            return self._cache_set(
                "countries_summary",
                [
                    {
                        "country": r["country"],
                        "total_ideas": int(r["total_ideas"] or 0),
                        "high_adaptation": int(r["high_adaptation"] or 0),
                        "ai_enabled": int(r["ai_enabled"] or 0),
                        "robotics_enabled": int(r["robotics_enabled"] or 0),
                        "latest_research_date": str(r.get("latest_research_date") or ""),
                    }
                    for r in (dict(row) for row in cur.fetchall())
                ],
            )

    def query_sectors_summary(self) -> List[Dict[str, Any]]:
        cached = self._cache_get("sectors_summary")
        if cached is not None:
            return cached
        with self._dbapi_tx() as (cur, _ph):
            cur.execute(
                """SELECT es.id, es.name AS economic_sector, es.description,
                    COUNT(DISTINCT bc.id) AS categories_count,
                    COALESCE(ic.international_ideas_count, 0) AS international_ideas_count
                FROM economic_sectors es
                LEFT JOIN business_categories bc ON bc.sector_id = es.id
                LEFT JOIN (
                    SELECT sector_id, COUNT(*) AS international_ideas_count
                    FROM international_business_ideas
                    GROUP BY sector_id
                ) ic ON ic.sector_id = es.id
                GROUP BY es.id, es.name, es.description, ic.international_ideas_count
                ORDER BY international_ideas_count DESC, es.name ASC"""
            )
            return self._cache_set("sectors_summary", [dict(r) for r in cur.fetchall()])

    def query_categories_summary(
        self,
        sector_filter: str = "",
        only_active: bool = False,
        scale_filter: str = "All",
    ) -> List[Dict[str, Any]]:
        scale_clean = str(scale_filter or "All").strip() or "All"
        cache_key = f"intl_cats:{sector_filter}:{only_active}:{scale_clean}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        with self._dbapi_tx() as (cur, ph):
            clauses: List[str] = []
            params: List[Any] = []
            ic_clauses: List[str] = []
            ic_params: List[Any] = []
            if scale_clean and scale_clean != "All":
                ic_clauses.append(f"LOWER(business_type) LIKE {ph}")
                ic_params.append(f"%{scale_clean.lower()}%")
            if sector_filter and sector_filter != "All":
                clauses.append(f"es.name = {ph}")
                params.append(sector_filter)
            ic_where = f"WHERE {' AND '.join(ic_clauses)}" if ic_clauses else ""
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            join_type = "JOIN" if (only_active or (scale_clean and scale_clean != "All")) else "LEFT JOIN"
            cur.execute(
                f"""SELECT bc.id, bc.name AS category, es.name AS economic_sector, bc.source_scope,
                    CASE WHEN {1 if (scale_clean and scale_clean != 'All') else 0} = 1
                        THEN COALESCE(ic.subcategories_count, 0)
                        ELSE COALESCE(sc.subcategories_count, 0)
                    END AS subcategories_count,
                    COALESCE(ic.international_ideas_count, 0) AS international_ideas_count
                FROM business_categories bc
                JOIN economic_sectors es ON es.id = bc.sector_id
                LEFT JOIN (
                    SELECT category_id, COUNT(*) AS subcategories_count
                    FROM business_subcategories
                    GROUP BY category_id
                ) sc ON sc.category_id = bc.id
                {join_type} (
                    SELECT category_id,
                        COUNT(*) AS international_ideas_count,
                        COUNT(DISTINCT subcategory_id) AS subcategories_count
                    FROM international_business_ideas
                    {ic_where}
                    GROUP BY category_id
                ) ic ON ic.category_id = bc.id
                {where_sql}
                ORDER BY international_ideas_count DESC, bc.name ASC""",
                tuple(ic_params + params),
            )
            return self._cache_set(
                cache_key,
                [
                    {
                        "id": int(r["id"] or 0),
                        "category": r["category"],
                        "economic_sector": r["economic_sector"],
                        "source_scope": r["source_scope"],
                        "subcategories_count": int(r["subcategories_count"] or 0),
                        "international_ideas_count": int(r["international_ideas_count"] or 0),
                    }
                    for r in cur.fetchall()
                ],
            )

    def query_subcategories_summary(self, category_filter: str = "", only_active: bool = False, limit: int = 200) -> List[Dict[str, Any]]:
        cache_key = f"intl_subs:{category_filter}:{only_active}:{limit}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        with self._dbapi_tx() as (cur, ph):
            if only_active:
                clauses: List[str] = []
                params: List[Any] = []
                if category_filter and category_filter != "All":
                    clauses.append(f"bc.name = {ph}")
                    params.append(category_filter)
                where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                cur.execute(
                    f"""SELECT bs.id, bs.name AS subcategory, bc.name AS category, es.name AS economic_sector,
                        bs.source_scope, ic.international_ideas_count
                    FROM (
                        SELECT subcategory_id, COUNT(*) AS international_ideas_count
                        FROM international_business_ideas
                        GROUP BY subcategory_id
                        ORDER BY international_ideas_count DESC
                        LIMIT {ph}
                    ) ic
                    JOIN business_subcategories bs ON bs.id = ic.subcategory_id
                    JOIN business_categories bc ON bc.id = bs.category_id
                    JOIN economic_sectors es ON es.id = bc.sector_id
                    {where_sql}
                    ORDER BY ic.international_ideas_count DESC, bs.name ASC""",
                    tuple([int(limit)] + params),
                )
                return self._cache_set(
                    cache_key,
                    [
                        {
                            "id": int(r["id"] or 0),
                            "subcategory": r["subcategory"],
                            "category": r["category"],
                            "economic_sector": r["economic_sector"],
                            "source_scope": r["source_scope"],
                            "international_ideas_count": int(r["international_ideas_count"] or 0),
                        }
                        for r in cur.fetchall()
                    ],
                )

            clauses = []
            params = []
            if category_filter and category_filter != "All":
                clauses.append(f"bc.name = {ph}")
                params.append(category_filter)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(int(limit))
            cur.execute(
                f"""SELECT bs.id, bs.name AS subcategory, bc.name AS category, es.name AS economic_sector,
                    bs.source_scope,
                    COALESCE(ic.international_ideas_count, 0) AS international_ideas_count
                FROM business_subcategories bs
                JOIN business_categories bc ON bc.id = bs.category_id
                JOIN economic_sectors es ON es.id = bc.sector_id
                LEFT JOIN (
                    SELECT subcategory_id, COUNT(*) AS international_ideas_count
                    FROM international_business_ideas
                    GROUP BY subcategory_id
                ) ic ON ic.subcategory_id = bs.id
                {where_sql}
                ORDER BY international_ideas_count DESC, bs.name ASC
                LIMIT {ph}""",
                tuple(params),
            )
            return [dict(r) for r in cur.fetchall()]

    def query_subcategories_paginated(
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
        cache_key = f"intl_subs_p:{sector_filter}:{category_filter}:{search_clean}:{scale_clean}:{limit}:{offset}"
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
            clauses.append("LOWER(business_type) LIKE {ph}")
            params.append(f"%{scale_clean.lower()}%")
        if search_clean:
            like = f"%{search_clean}%"
            clauses.append("(subcategory LIKE {ph} OR business_name LIKE {ph} OR category LIKE {ph} OR economic_sector LIKE {ph})")
            params.extend([like, like, like, like])
        append_subscription_acl_clauses(clauses, params, allowed_categories, allowed_pairs)

        with self._dbapi_tx() as (cur, ph):
            where_sql = "WHERE " + " AND ".join(c.replace("{ph}", ph) for c in clauses)
            cur.execute(
                f"SELECT COUNT(*) AS c FROM (SELECT 1 FROM international_business_ideas {where_sql} GROUP BY subcategory, category) t",
                tuple(params),
            )
            cnt_row = cur.fetchone()
            total = int(cnt_row["c"] or 0) if cnt_row else 0

            q_params = list(params) + [int(limit), int(offset)]
            cur.execute(
                f"""SELECT subcategory, category, MAX(COALESCE(economic_sector, '')) AS economic_sector,
                    COUNT(*) AS international_ideas_count
                FROM international_business_ideas
                {where_sql}
                GROUP BY subcategory, category
                ORDER BY economic_sector ASC, subcategory ASC
                LIMIT {ph} OFFSET {ph}""",
                tuple(q_params),
            )
            rows = [
                {
                    "subcategory": r["subcategory"],
                    "category": r["category"],
                    "economic_sector": r["economic_sector"],
                    "source_scope": "international",
                    "international_ideas_count": int(r["international_ideas_count"] or 0),
                }
                for r in cur.fetchall()
            ]
            result = {"total": total, "count": len(rows), "subcategories": rows}
            if has_acl:
                return result
            return self._cache_set(cache_key, result)

    def pick_international_subcategories_for_subscription(
        self,
        categories_filter: Optional[List[str]] = None,
        scale_filter: str = "All",
        limit: int = 25,
    ) -> List[Dict[str, str]]:
        """Return up to `limit` Global (category, subcategory) pairs matching optional category/scale filters."""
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
            clauses.append("LOWER(business_type) LIKE {ph}")
            params.append(f"%{scale_clean.lower()}%")
        with self._dbapi_tx() as (cur, ph):
            where_sql = "WHERE " + " AND ".join(c.replace("{ph}", ph) for c in clauses)
            cur.execute(
                f"""SELECT category, subcategory, COUNT(*) AS cnt
                FROM international_business_ideas
                {where_sql}
                GROUP BY category, subcategory
                ORDER BY cnt DESC, category ASC, subcategory ASC""",
                tuple(params),
            )
            rows = [dict(r) for r in cur.fetchall()]
        return pick_round_robin_subcategories(rows, cap, "international")

    def get_distinct_values(self) -> Dict[str, List[str]]:
        with self._dbapi_tx() as (cur, _ph):
            cur.execute("SELECT DISTINCT source_country FROM international_business_ideas ORDER BY source_country")
            countries = [r["source_country"] for r in cur.fetchall() if r["source_country"]]
            cur.execute("SELECT DISTINCT name FROM economic_sectors ORDER BY name")
            sectors = [r["name"] for r in cur.fetchall() if r["name"]]
            cur.execute("SELECT DISTINCT category FROM international_business_ideas ORDER BY category")
            categories = [r["category"] for r in cur.fetchall() if r["category"]]
            cur.execute("SELECT DISTINCT subcategory FROM international_business_ideas ORDER BY subcategory")
            subcategories = [r["subcategory"] for r in cur.fetchall() if r["subcategory"]]
        return {
            "countries": countries,
            "sectors": sectors,
            "categories": categories,
            "subcategories": subcategories,
        }

    def query_international_ideas(
        self,
        search: str = "",
        country_filter: str = "",
        sector_filter: str = "",
        category_filter: str = "",
        subcategory_filter: str = "",
        adaptation_filter: str = "",
        approval_filter: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append("(business_name LIKE {ph} OR category LIKE {ph} OR subcategory LIKE {ph} OR business_description LIKE {ph} OR suitable_indian_locations LIKE {ph})")
            params.extend([like, like, like, like, like])
        if country_filter and country_filter != "All":
            clauses.append("source_country = {ph}")
            params.append(country_filter)
        if sector_filter and sector_filter != "All":
            clauses.append("economic_sector = {ph}")
            params.append(sector_filter)
        if category_filter and category_filter != "All":
            clauses.append("category = {ph}")
            params.append(category_filter)
        if subcategory_filter and subcategory_filter != "All":
            clauses.append("subcategory = {ph}")
            params.append(subcategory_filter)
        if adaptation_filter and adaptation_filter != "All":
            if self.is_sqlite:
                clauses.append("LOWER(india_adaptation_possibility) = {ph}")
                params.append(adaptation_filter.strip().lower())
            else:
                clauses.append("india_adaptation_possibility = {ph}")
                params.append(adaptation_filter.strip())
        if approval_filter and approval_filter != "All":
            clauses.append("approval_status = {ph}")
            params.append(approval_filter)

        with self._dbapi_tx() as (cur, ph):
            formatted_clauses = [c.replace("{ph}", ph) for c in clauses]
            where_sql = f"WHERE {' AND '.join(formatted_clauses)}" if formatted_clauses else ""
            params.extend([int(limit), int(offset)])
            cur.execute(
                f"""SELECT id, sr_no, business_name, economic_sector, category, subcategory,
                    business_type, business_description, source_country, source_city,
                    original_investment, original_currency, investment_required_in_india,
                    indian_market_potential, indian_competitors, india_adaptation_possibility,
                    required_changes_for_india, suitable_indian_locations, machinery_and_equipment,
                    raw_material, employment, skills_required, ai_implementation, robots_used,
                    source_url, research_date, verification_status, approval_status,
                    ai_provider, ai_model, batch_id, created_at, updated_at
                FROM international_business_ideas
                {where_sql}
                ORDER BY id DESC
                LIMIT {ph} OFFSET {ph}""",
                tuple(params),
            )
            results: List[Dict[str, Any]] = []
            for r in cur.fetchall():
                item = dict(r)
                item["research_date"] = str(item.get("research_date") or "")
                item["created_at"] = str(item.get("created_at") or "")
                item["updated_at"] = str(item.get("updated_at") or "")
                results.append(item)
            return results

    def get_international_filter_options(self) -> Dict[str, Any]:
        """Return dynamic distinct filter options from `international_business_ideas`."""
        cached = self._cache_get("intl_filter_options")
        if cached is not None:
            return cached
        with self._dbapi_tx() as (cur, _):
            cur.execute(
                """SELECT DISTINCT business_type FROM international_business_ideas
                WHERE business_type IS NOT NULL AND business_type <> '' ORDER BY business_type ASC LIMIT 30"""
            )
            business_types = [str(r["business_type"]).strip() for r in cur.fetchall() if r["business_type"] and str(r["business_type"]).strip()]

            cur.execute(
                """SELECT DISTINCT original_currency FROM international_business_ideas
                WHERE original_currency IS NOT NULL AND original_currency <> '' ORDER BY original_currency ASC"""
            )
            currencies = [str(r["original_currency"]).strip() for r in cur.fetchall() if r["original_currency"] and str(r["original_currency"]).strip()]

            cur.execute(
                """SELECT DISTINCT india_adaptation_possibility FROM international_business_ideas
                WHERE india_adaptation_possibility IS NOT NULL AND india_adaptation_possibility <> ''
                ORDER BY india_adaptation_possibility ASC"""
            )
            adaptations = [str(r["india_adaptation_possibility"]).strip() for r in cur.fetchall() if r["india_adaptation_possibility"] and str(r["india_adaptation_possibility"]).strip()]

            cur.execute(
                """SELECT suitable_indian_locations, COUNT(*) AS cnt FROM international_business_ideas
                WHERE suitable_indian_locations IS NOT NULL AND suitable_indian_locations <> ''
                GROUP BY suitable_indian_locations ORDER BY cnt DESC LIMIT 20"""
            )
            locations = [str(r["suitable_indian_locations"]).strip()[:90] for r in cur.fetchall() if r["suitable_indian_locations"] and str(r["suitable_indian_locations"]).strip()]

            tech_keywords = [
                "AI", "Robotics", "PLC", "CNC", "CAD/CAM", "SaaS", "Cloud",
                "IoT", "ERP", "Automation", "Diagnostic", "Sensor", "3D",
            ]

        return self._cache_set(
            "intl_filter_options",
            {
                "business_types": business_types,
                "currencies": currencies,
                "adaptations": adaptations,
                "locations": locations,
                "technologies": tech_keywords,
            },
        )

    def query_international_ideas_paginated(
        self,
        search: str = "",
        country_filter: str = "",
        sector_filter: str = "",
        category_filter: str = "",
        subcategory_filter: str = "",
        scale_filter: str = "All",
        business_type_filter: str = "All",
        location_filter: str = "",
        currency_filter: str = "",
        investment_filter: str = "",
        technology_filter: str = "",
        adaptation_filter: str = "",
        ai_filter: str = "All",
        robots_filter: str = "All",
        approval_filter: str = "",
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
                "OR business_description LIKE {ph} OR suitable_indian_locations LIKE {ph} "
                "OR source_country LIKE {ph} OR source_city LIKE {ph} OR machinery_and_equipment LIKE {ph})"
            )
            params.extend([like] * 8)
        if country_filter and country_filter != "All":
            clauses.append("source_country = {ph}")
            params.append(country_filter.strip())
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
        if scale_filter and scale_filter != "All":
            clauses.append("LOWER(business_type) LIKE {ph}")
            params.append(f"%{scale_filter.strip().lower()}%")
        if business_type_filter and business_type_filter != "All":
            clauses.append("LOWER(business_type) LIKE {ph}")
            params.append(f"%{business_type_filter.strip().lower()}%")
        if location_filter and location_filter.strip() and location_filter.strip() != "All":
            loc_like = f"%{location_filter.strip()}%"
            clauses.append("(source_country LIKE {ph} OR source_city LIKE {ph} OR suitable_indian_locations LIKE {ph})")
            params.extend([loc_like, loc_like, loc_like])
        if currency_filter and currency_filter != "All":
            clauses.append("original_currency = {ph}")
            params.append(currency_filter.strip())
        if investment_filter.strip() and investment_filter.strip() != "All":
            inv_clean = investment_filter.strip()
            if inv_clean in INVESTMENT_RANGE_BOUNDS:
                distinct_inv = self._cache_get("intl_distinct_inv")
                if distinct_inv is None:
                    with self._dbapi_tx() as (cur_inv, _):
                        cur_inv.execute(
                            "SELECT DISTINCT investment_required_in_india FROM international_business_ideas WHERE investment_required_in_india IS NOT NULL AND investment_required_in_india <> ''"
                        )
                        distinct_inv = [str(r["investment_required_in_india"]) for r in cur_inv.fetchall()]
                    self._cache_set("intl_distinct_inv", distinct_inv)
                matched_vals = matching_investment_strings(distinct_inv, inv_clean)
                if not matched_vals:
                    clauses.append("1 = 0")
                else:
                    placeholders = ", ".join(["{ph}"] * len(matched_vals))
                    clauses.append(f"investment_required_in_india IN ({placeholders})")
                    params.extend(matched_vals)
            else:
                inv_like = f"%{inv_clean}%"
                clauses.append("(investment_required_in_india LIKE {ph} OR original_investment LIKE {ph})")
                params.extend([inv_like, inv_like])
        if technology_filter and technology_filter.strip() and technology_filter.strip() != "All":
            tech_like = f"%{technology_filter.strip()}%"
            clauses.append("(machinery_and_equipment LIKE {ph} OR skills_required LIKE {ph} OR business_description LIKE {ph})")
            params.extend([tech_like, tech_like, tech_like])
        if adaptation_filter and adaptation_filter != "All":
            if self.is_sqlite:
                clauses.append("LOWER(india_adaptation_possibility) = {ph}")
                params.append(adaptation_filter.strip().lower())
            else:
                clauses.append("india_adaptation_possibility = {ph}")
                params.append(adaptation_filter.strip())
        if ai_filter in {"Yes", "No"}:
            clauses.append("ai_implementation = {ph}")
            params.append(ai_filter)
        if robots_filter in {"Yes", "No"}:
            clauses.append("robots_used = {ph}")
            params.append(robots_filter)
        if approval_filter and approval_filter != "All":
            clauses.append("approval_status = {ph}")
            params.append(approval_filter)
        append_subscription_acl_clauses(clauses, params, allowed_categories, allowed_pairs)

        allowed_sorts = {
            "id", "sr_no", "business_name", "economic_sector", "source_country", "category",
            "subcategory", "business_type", "original_currency", "investment_required_in_india",
            "india_adaptation_possibility", "suitable_indian_locations",
            "ai_implementation", "robots_used", "research_date",
        }
        order_col = sort_by if sort_by in allowed_sorts else "id"
        order_dir = "ASC" if str(sort_dir).lower() == "asc" else "DESC"

        with self._dbapi_tx() as (cur, ph):
            formatted_clauses = [c.replace("{ph}", ph) for c in clauses]
            where_sql = f"WHERE {' AND '.join(formatted_clauses)}" if formatted_clauses else ""

            cur.execute(f"SELECT COUNT(*) AS c FROM international_business_ideas {where_sql}", tuple(params))
            total = int(cur.fetchone()["c"])

            query_params = list(params) + [int(limit), int(offset)]
            cur.execute(
                f"""SELECT id, sr_no, business_name, economic_sector, category, subcategory,
                    business_type, business_description, source_country, source_city,
                    original_investment, original_currency, investment_required_in_india,
                    indian_market_potential, indian_competitors, india_adaptation_possibility,
                    required_changes_for_india, suitable_indian_locations, machinery_and_equipment,
                    raw_material, employment, skills_required, ai_implementation, robots_used,
                    source_url, research_date, verification_status, approval_status,
                    ai_provider, ai_model, batch_id, created_at, updated_at
                FROM international_business_ideas
                {where_sql}
                ORDER BY {order_col} {order_dir}
                LIMIT {ph} OFFSET {ph}""",
                tuple(query_params),
            )
            items: List[Dict[str, Any]] = []
            for r in cur.fetchall():
                item = dict(r)
                item["research_date"] = str(item.get("research_date") or "")
                item["created_at"] = str(item.get("created_at") or "")
                item["updated_at"] = str(item.get("updated_at") or "")
                items.append(item)
        return {"total": total, "count": len(items), "items": items}

    def get_international_statistics(self) -> Dict[str, Any]:
        """KPIs and breakdowns exclusively for Section 2 (`international_business_ideas`)."""
        cached = self._cache_get("intl_statistics")
        if cached is not None:
            return cached
        with self._dbapi_tx() as (cur, _):
            recent_cond = (
                "date(created_at) >= date('now', '-7 days')"
                if self.is_sqlite
                else (
                    "created_at >= NOW() - INTERVAL '7 days'"
                    if self.is_postgres
                    else "created_at >= DATE_SUB(NOW(), INTERVAL 7 DAY)"
                )
            )
            adapt_cond = (
                "LOWER(india_adaptation_possibility) IN ('high', 'medium')"
                if self.is_sqlite
                else "india_adaptation_possibility IN ('High', 'Medium')"
            )
            cur.execute(
                f"""SELECT
                    COUNT(*) AS total_ideas,
                    SUM(CASE WHEN {adapt_cond} THEN 1 ELSE 0 END) AS adaptation_opps,
                    SUM(CASE WHEN {recent_cond} THEN 1 ELSE 0 END) AS recently_added,
                    SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) AS ai_enabled,
                    SUM(CASE WHEN robots_used = 'Yes' THEN 1 ELSE 0 END) AS robots_used
                FROM international_business_ideas"""
            )
            agg = dict(cur.fetchone() or {})
            total_ideas = int(agg.get("total_ideas") or 0)
            adaptation_opps = int(agg.get("adaptation_opps") or 0)
            recently_added = int(agg.get("recently_added") or 0)
            ai_enabled = int(agg.get("ai_enabled") or 0)
            robots_used = int(agg.get("robots_used") or 0)

            cur.execute("SELECT COUNT(DISTINCT source_country) AS c FROM international_business_ideas")
            total_countries = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(DISTINCT economic_sector) AS c FROM international_business_ideas")
            total_sectors = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(DISTINCT subcategory) AS c FROM international_business_ideas")
            total_subcategories = int(cur.fetchone()["c"])

            cur.execute(
                """SELECT category, COUNT(*) AS total,
                    ROUND(SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 2) AS ai_pct,
                    ROUND(SUM(CASE WHEN robots_used = 'Yes' THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 2) AS robot_pct
                FROM international_business_ideas
                GROUP BY category
                ORDER BY total DESC"""
            )
            all_cat_rows = cur.fetchall()
            total_categories = len(all_cat_rows)
            top_categories = [
                {
                    "category": r["category"],
                    "total": int(r["total"] or 0),
                    "ai_pct": float(r["ai_pct"] or 0),
                    "robot_pct": float(r["robot_pct"] or 0),
                }
                for r in all_cat_rows[:12]
            ]

            cur.execute("SELECT DISTINCT original_currency FROM international_business_ideas WHERE original_currency <> '' ORDER BY original_currency")
            currencies = [r["original_currency"] for r in cur.fetchall()]

            cur.execute(
                """SELECT india_adaptation_possibility AS label, COUNT(*) AS count
                FROM international_business_ideas
                GROUP BY india_adaptation_possibility ORDER BY count DESC"""
            )
            scales = [{"scale": r["label"] or "Medium", "count": int(r["count"] or 0)} for r in cur.fetchall()]

            cur.execute(
                """SELECT id, sr_no, business_name, source_country, economic_sector, category, subcategory,
                    original_investment, original_currency, investment_required_in_india,
                    india_adaptation_possibility, research_date, created_at
                FROM international_business_ideas ORDER BY id DESC LIMIT 10"""
            )
            recent_items = []
            for r in cur.fetchall():
                d = dict(r)
                d["research_date"] = str(d.get("research_date") or "")
                d["created_at"] = str(d.get("created_at") or "")
                recent_items.append(d)

        ai_pct = round((ai_enabled / total_ideas) * 100.0, 2) if total_ideas > 0 else 0.0
        robot_pct = round((robots_used / total_ideas) * 100.0, 2) if total_ideas > 0 else 0.0
        return self._cache_set("intl_statistics", {
            "table": "international_business_ideas",
            "total_international_ideas": total_ideas,
            "total_countries": total_countries,
            "total_categories": total_categories,
            "total_subcategories": total_subcategories,
            "total_economic_sectors": total_sectors,
            "india_adaptation_opportunities": adaptation_opps,
            "recently_added_count": recently_added,
            "ai_enabled": ai_enabled,
            "robots_used": robots_used,
            "ai_pct": ai_pct,
            "robot_pct": robot_pct,
            "top_categories": top_categories,
            "scales": scales,
            "currencies": currencies,
            "recently_added_ideas": recent_items,
        })

    def get_international_idea_by_id(self, idea_id: int) -> Optional[Dict[str, Any]]:
        """Retrieve a single full record from `international_business_ideas` by ID."""
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"""SELECT id, sr_no, business_name, economic_sector, category, subcategory,
                    business_type, business_description, source_country, source_city,
                    original_investment, original_currency, investment_required_in_india,
                    indian_market_potential, indian_competitors, india_adaptation_possibility,
                    required_changes_for_india, suitable_indian_locations, machinery_and_equipment,
                    raw_material, employment, skills_required, ai_implementation, robots_used,
                    source_url, research_date, verification_status, approval_status,
                    ai_provider, ai_model, batch_id, created_at, updated_at
                FROM international_business_ideas WHERE id = {ph}""",
                (int(idea_id),),
            )
            row = cur.fetchone()
            if row is None:
                return None
            item = dict(row)
            item["research_date"] = str(item.get("research_date") or "")
            item["created_at"] = str(item.get("created_at") or "")
            item["updated_at"] = str(item.get("updated_at") or "")
            return item

    def query_india_opportunities(
        self,
        country_filter: str = "",
        sector_filter: str = "",
        adaptation_filter: str = "All",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        base_clauses: List[str] = []
        base_params: List[Any] = []
        if country_filter and country_filter != "All":
            base_clauses.append("source_country = {ph}")
            base_params.append(country_filter)
        if sector_filter and sector_filter != "All":
            base_clauses.append("economic_sector = {ph}")
            base_params.append(sector_filter)

        adapt_tiers = (
            [adaptation_filter.strip()]
            if adaptation_filter and adaptation_filter != "All"
            else ["High", "Medium"]
        )

        items: List[Dict[str, Any]] = []
        remaining = max(1, int(limit))
        with self._dbapi_tx() as (cur, ph):
            for tier in adapt_tiers:
                if remaining <= 0:
                    break
                tier_clause = (
                    f"LOWER(india_adaptation_possibility) = {ph}"
                    if self.is_sqlite
                    else f"india_adaptation_possibility = {ph}"
                )
                clauses = [tier_clause] + [c.replace("{ph}", ph) for c in base_clauses]
                tier_val = tier.lower() if self.is_sqlite else tier
                params = [tier_val] + list(base_params) + [remaining]
                where_sql = f"WHERE {' AND '.join(clauses)}"
                cur.execute(
                    f"""SELECT id, sr_no, business_name, economic_sector, category, subcategory,
                        source_country, original_investment, original_currency,
                        investment_required_in_india, indian_market_potential, indian_competitors,
                        india_adaptation_possibility, required_changes_for_india, suitable_indian_locations,
                        approval_status, research_date
                    FROM international_business_ideas
                    {where_sql}
                    ORDER BY id DESC
                    LIMIT {ph}""",
                    tuple(params),
                )
                batch = [
                    {**d, "research_date": str(d.get("research_date") or "")}
                    for d in (dict(r) for r in cur.fetchall())
                ]
                items.extend(batch)
                remaining -= len(batch)
        return items

    def query_failed_attempts(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Return failed international research attempts for inspection and retry."""
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"""SELECT id, batch_id, target_country, target_category, business_name,
                    ai_provider, ai_model, error_message, duration_ms, created_at
                FROM international_research_logs
                WHERE status = 'FAILED'
                ORDER BY id DESC LIMIT {ph}""",
                (int(limit),),
            )
            return [
                {**d, "created_at": str(d.get("created_at") or "")}
                for d in (dict(r) for r in cur.fetchall())
            ]

    def sync_excel_rows(self, rows: List[Dict[str, str]]) -> Dict[str, int]:
        """Sync valid 25-column international Excel rows into MySQL without duplicating."""
        inserted = 0
        duplicates = 0
        for row in rows:
            payload = {
                "business_name": row.get("business_name", "").strip(),
                "economic_sector": row.get("economic_sector", "").strip() or "Technology",
                "category": row.get("category", "").strip() or "General Business",
                "subcategory": row.get("subcategory", "").strip() or row.get("category", "").strip() or "General",
                "business_type": row.get("business_type", "").strip() or "Commercial Venture",
                "business_description": row.get("business_description", "").strip() or "Imported from Excel",
                "source_country": row.get("source_country", "").strip() or "USA",
                "source_city": row.get("source_city", "").strip() or "Not Specified",
                "original_investment": row.get("original_investment", "").strip() or "Information Not Verified",
                "original_currency": row.get("original_currency", "").strip() or "USD",
                "investment_required_in_india": row.get("investment_required_in_india", "").strip() or "Information Not Verified",
                "indian_market_potential": row.get("indian_market_potential", "").strip() or "Information Not Verified",
                "indian_competitors": row.get("indian_competitors", "").strip() or "Information Not Verified",
                "india_adaptation_possibility": row.get("india_adaptation_possibility", "").strip() or "Medium",
                "required_changes_for_india": row.get("required_changes_for_india", "").strip() or "Information Not Verified",
                "suitable_indian_locations": row.get("suitable_indian_locations", "").strip() or "Bengaluru, Pune, Mumbai",
                "machinery_and_equipment": row.get("machinery_and_equipment", "").strip() or "Information Not Verified",
                "raw_material": row.get("raw_material", "").strip() or "Information Not Verified",
                "employment": row.get("employment", "").strip() or "Information Not Verified",
                "skills_required": row.get("skills_required", "").strip() or "Information Not Verified",
                "ai_implementation": row.get("ai_implementation", "").strip() if row.get("ai_implementation") in {"Yes", "No"} else "No",
                "robots_used": row.get("robots_used", "").strip() if row.get("robots_used") in {"Yes", "No"} else "No",
                "source_url": row.get("source_url", "").strip() or "Excel Import",
                "research_date": row.get("research_date", "").strip() or date.today().isoformat(),
            }
            res = self.save_international_idea(
                data=payload,
                verification_status="Verified" if str(payload["source_url"]).startswith("http") else "Pending Verification",
                approval_status="Approved",
                ai_provider="excel_import",
                ai_model="manual_or_preseeded",
                batch_id="excel_sync",
            )
            if res.get("inserted"):
                inserted += 1
            elif res.get("duplicate"):
                duplicates += 1
        return {"inserted": inserted, "duplicates": duplicates}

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

    def validate_international_excel_rows(self, rows: List[Dict[str, str]]) -> Dict[str, Any]:
        """Dry-run validate & deduplicate international rows without inserting."""
        valid_count = 0
        duplicates = 0
        failed_records: List[Dict[str, Any]] = []
        valid_sample: List[Dict[str, Any]] = []

        with self._dbapi_tx() as (cur, _):
            cur.execute("SELECT record_hash, business_name, source_country FROM international_business_ideas")
            existing_hashes: Set[str] = set()
            existing_pairs: Set[Tuple[str, str]] = set()
            for r in cur.fetchall():
                existing_hashes.add(r["record_hash"])
                existing_pairs.add(
                    (
                        normalize_taxonomy_name(r["business_name"]),
                        str(r["source_country"] or "").strip().lower(),
                    )
                )

        seen_hashes: Set[str] = set()
        seen_pairs: Set[Tuple[str, str]] = set()
        for row_idx, row in enumerate(rows, start=2):
            business_name = " ".join(str(row.get("business_name") or row.get("subcategory") or "").strip().split())
            category = " ".join(str(row.get("category") or "").strip().split())
            subcategory = " ".join(str(row.get("subcategory") or business_name).strip().split())
            source_country = " ".join(str(row.get("source_country") or "").strip().split())

            if not business_name or not category:
                failed_records.append(
                    {
                        "row": row_idx,
                        "business_name": business_name or "",
                        "category": category or "",
                        "source_country": source_country or "",
                        "reason": "Missing required Business Name/Subcategory or Category",
                    }
                )
                continue
            if not source_country:
                source_country = "Global"

            rec_hash = compute_international_fingerprint(business_name, source_country, subcategory)
            pair_key = (normalize_taxonomy_name(business_name), source_country.lower())
            if (
                rec_hash in existing_hashes
                or rec_hash in seen_hashes
                or pair_key in existing_pairs
                or pair_key in seen_pairs
            ):
                duplicates += 1
                continue

            seen_hashes.add(rec_hash)
            seen_pairs.add(pair_key)
            valid_count += 1
            if len(valid_sample) < 50:
                valid_sample.append(
                    {
                        "row": row_idx,
                        "business_name": business_name,
                        "source_country": source_country,
                        "category": category,
                        "subcategory": subcategory,
                        "india_adaptation_possibility": row.get("india_adaptation_possibility", "Medium"),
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

    def save_international_excel_rows_bulk(
        self,
        rows: List[Dict[str, str]],
        batch_id: str,
        filename: str,
    ) -> Dict[str, Any]:
        """Validate, clean, deduplicate, and bulk-insert rows ONLY into `international_business_ideas`."""
        inserted = 0
        duplicates = 0
        failed_records: List[Dict[str, Any]] = []
        succeeded_records: List[Dict[str, Any]] = []

        with self._dbapi_tx() as (cur, ph):
            cur.execute("SELECT record_hash, business_name, source_country FROM international_business_ideas")
            existing_hashes: Set[str] = set()
            existing_pairs: Set[Tuple[str, str]] = set()
            for r in cur.fetchall():
                existing_hashes.add(r["record_hash"])
                existing_pairs.add(
                    (
                        normalize_taxonomy_name(r["business_name"]),
                        str(r["source_country"] or "").strip().lower(),
                    )
                )

            cur.execute("SELECT id, name, normalized_name FROM economic_sectors")
            sector_cache: Dict[str, Tuple[int, str]] = {
                r["normalized_name"]: (int(r["id"]), r["name"]) for r in cur.fetchall()
            }
            cur.execute("SELECT id, sector_id, name, normalized_name, source_scope FROM business_categories")
            cat_cache: Dict[str, Tuple[int, int, str, str]] = {
                r["normalized_name"]: (int(r["id"]), int(r["sector_id"]), r["name"], r["source_scope"])
                for r in cur.fetchall()
            }
            cur.execute("SELECT id, category_id, name, normalized_name, source_scope FROM business_subcategories")
            sub_cache: Dict[Tuple[int, str], Tuple[int, str, str]] = {
                (int(r["category_id"]), r["normalized_name"]): (int(r["id"]), r["name"], r["source_scope"])
                for r in cur.fetchall()
            }

            cur.execute("SELECT COALESCE(MAX(sr_no), 0) AS max_sr FROM international_business_ideas")
            next_sr_no = int(cur.fetchone()["max_sr"] or 0)

            insert_sql = f"""INSERT INTO international_business_ideas (
                sr_no, record_hash, business_name,
                sector_id, category_id, subcategory_id,
                economic_sector, category, subcategory,
                business_type, business_description,
                source_country, source_city,
                original_investment, original_currency, investment_required_in_india,
                indian_market_potential, indian_competitors, india_adaptation_possibility,
                required_changes_for_india, suitable_indian_locations,
                machinery_and_equipment, raw_material, employment, skills_required,
                ai_implementation, robots_used, source_url, research_date,
                verification_status, approval_status, ai_provider, ai_model, batch_id
            ) VALUES ({', '.join([ph] * 34)})"""

            batch_params: List[Tuple[Any, ...]] = []
            log_params: List[Tuple[Any, ...]] = []
            log_sql = f"""INSERT INTO international_research_logs (
                idea_id, batch_id, target_country, target_category, business_name,
                ai_provider, ai_model, status, duration_ms, warnings_json
            ) VALUES ({', '.join([ph] * 10)})"""

            for row_idx, row in enumerate(rows, start=2):
                business_name = " ".join(str(row.get("business_name") or row.get("subcategory") or "").strip().split())
                category = " ".join(str(row.get("category") or "").strip().split())
                subcategory = " ".join(str(row.get("subcategory") or business_name).strip().split())
                source_country = " ".join(str(row.get("source_country") or "").strip().split())

                if not business_name or not category:
                    failed_records.append(
                        {
                            "row": row_idx,
                            "business_name": business_name or "",
                            "category": category or "",
                            "source_country": source_country or "",
                            "reason": "Missing required Business Name/Subcategory or Category",
                        }
                    )
                    continue
                if not source_country:
                    source_country = "Global"

                rec_hash = compute_international_fingerprint(business_name, source_country, subcategory)
                pair_key = (normalize_taxonomy_name(business_name), source_country.lower())
                if rec_hash in existing_hashes or pair_key in existing_pairs:
                    duplicates += 1
                    continue

                # Resolve taxonomy via cache
                sector_clean = infer_economic_sector(category, str(row.get("economic_sector") or ""))
                sector_norm = normalize_taxonomy_name(sector_clean)
                if sector_norm not in sector_cache:
                    cur.execute(
                        f"INSERT INTO economic_sectors (name, normalized_name, description) VALUES ({ph}, {ph}, {ph})",
                        (sector_clean, sector_norm, f"Economic sector for {sector_clean}"),
                    )
                    sector_cache[sector_norm] = (int(cur.lastrowid), sector_clean)
                sector_id, canonical_sector = sector_cache[sector_norm]

                cat_norm = normalize_taxonomy_name(category)
                if cat_norm not in cat_cache:
                    cur.execute(
                        f"""INSERT INTO business_categories (sector_id, name, normalized_name, source_scope)
                        VALUES ({ph}, {ph}, {ph}, {ph})""",
                        (sector_id, category[:255], cat_norm, "international"),
                    )
                    cat_cache[cat_norm] = (int(cur.lastrowid), sector_id, category[:255], "international")
                else:
                    cid, c_sec, c_name, c_scope = cat_cache[cat_norm]
                    if c_scope == "indian":
                        cur.execute(f"UPDATE business_categories SET source_scope = 'shared' WHERE id = {ph}", (cid,))
                        cat_cache[cat_norm] = (cid, c_sec, c_name, "shared")
                cat_id, _cat_sec, canonical_cat, _cscope = cat_cache[cat_norm]

                sub_norm = normalize_taxonomy_name(subcategory)
                sub_key = (cat_id, sub_norm)
                if sub_key not in sub_cache:
                    cur.execute(
                        f"""INSERT INTO business_subcategories (category_id, name, normalized_name, source_scope)
                        VALUES ({ph}, {ph}, {ph}, {ph})""",
                        (cat_id, subcategory[:255], sub_norm, "international"),
                    )
                    sub_cache[sub_key] = (int(cur.lastrowid), subcategory[:255], "international")
                else:
                    sid, s_name, s_scope = sub_cache[sub_key]
                    if s_scope == "indian":
                        cur.execute(f"UPDATE business_subcategories SET source_scope = 'shared' WHERE id = {ph}", (sid,))
                        sub_cache[sub_key] = (sid, s_name, "shared")
                sub_id, canonical_sub, _sscope = sub_cache[sub_key]

                next_sr_no += 1
                sr_val = next_sr_no
                raw_sr = str(row.get("sr_no") or "").strip()
                if raw_sr.isdigit() and int(raw_sr) > 0:
                    sr_val = int(raw_sr)

                rdate = self._clean_date_iso(row.get("research_date") or "")
                src_url = str(row.get("source_url") or "Excel Upload").strip() or "Excel Upload"
                ver_status = "Verified" if src_url.startswith("http") else "Pending Verification"

                batch_params.append(
                    (
                        sr_val,
                        rec_hash,
                        business_name[:255],
                        sector_id,
                        cat_id,
                        sub_id,
                        canonical_sector[:255],
                        canonical_cat[:255],
                        canonical_sub[:255],
                        str(row.get("business_type") or "Commercial Venture")[:150],
                        str(row.get("business_description") or f"International venture in {business_name}"),
                        source_country[:100],
                        str(row.get("source_city") or "Not Specified")[:150],
                        str(row.get("original_investment") or "Information Not Verified"),
                        str(row.get("original_currency") or "USD")[:20],
                        str(row.get("investment_required_in_india") or "Information Not Verified"),
                        str(row.get("indian_market_potential") or "Information Not Verified"),
                        str(row.get("indian_competitors") or "Information Not Verified"),
                        str(row.get("india_adaptation_possibility") or "Medium")[:50],
                        str(row.get("required_changes_for_india") or "Information Not Verified"),
                        str(row.get("suitable_indian_locations") or "Pune, Nashik, Mumbai, Bengaluru"),
                        str(row.get("machinery_and_equipment") or "Information Not Verified"),
                        str(row.get("raw_material") or "Information Not Verified"),
                        str(row.get("employment") or "Information Not Verified"),
                        str(row.get("skills_required") or "Information Not Verified"),
                        "Yes" if str(row.get("ai_implementation") or "No").strip().lower() in {"yes", "y", "true", "1"} else "No",
                        "Yes" if str(row.get("robots_used") or "No").strip().lower() in {"yes", "y", "true", "1"} else "No",
                        src_url,
                        rdate,
                        ver_status,
                        "Approved",
                        "excel_upload",
                        "international_excel_import",
                        batch_id[:64],
                    )
                )
                if len(log_params) < 200:
                    log_params.append(
                        (
                            None,
                            batch_id[:64],
                            source_country[:100],
                            canonical_cat[:255],
                            business_name[:255],
                            "excel_upload",
                            "international_excel_import",
                            "SUCCESS",
                            None,
                            "[]",
                        )
                    )

                existing_hashes.add(rec_hash)
                existing_pairs.add(pair_key)
                inserted += 1
                if len(succeeded_records) < 100:
                    succeeded_records.append(
                        {
                            "row": row_idx,
                            "sr_no": sr_val,
                            "business_name": business_name,
                            "source_country": source_country,
                            "economic_sector": canonical_sector,
                            "category": canonical_cat,
                            "subcategory": canonical_sub,
                            "india_adaptation_possibility": str(row.get("india_adaptation_possibility") or "Medium"),
                        }
                    )

                if len(batch_params) >= 500:
                    cur.executemany(insert_sql, batch_params)
                    batch_params.clear()

            if batch_params:
                cur.executemany(insert_sql, batch_params)
            if log_params:
                cur.executemany(log_sql, log_params)

        self.invalidate_cache()
        return {
            "inserted": inserted,
            "duplicates": duplicates,
            "failed_count": len(failed_records),
            "failed_records": failed_records,
            "succeeded_records": succeeded_records,
        }

    def query_research_history(
        self,
        status_filter: str = "All",
        country_filter: str = "All",
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if status_filter and status_filter != "All":
            clauses.append("status = {ph}")
            params.append(status_filter)
        if country_filter and country_filter != "All":
            clauses.append("target_country = {ph}")
            params.append(country_filter)

        with self._dbapi_tx() as (cur, ph):
            formatted = [c.replace("{ph}", ph) for c in clauses]
            where_sql = f"WHERE {' AND '.join(formatted)}" if formatted else ""
            params.append(int(limit))
            cur.execute(
                f"""SELECT id, batch_id, target_country, target_category, business_name,
                    ai_provider, ai_model, status, duration_ms, error_message, created_at
                FROM international_research_logs
                {where_sql}
                ORDER BY id DESC LIMIT {ph}""",
                tuple(params),
            )
            return [
                {**d, "created_at": str(d.get("created_at") or "")}
                for d in (dict(r) for r in cur.fetchall())
            ]

    def query_automation_runs(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"""SELECT batch_id, countries_json, categories_json, requested_count, status,
                    processed_count, succeeded_count, failed_count, duplicate_count,
                    started_at, finished_at
                FROM international_automation_runs
                ORDER BY id DESC LIMIT {ph}""",
                (int(limit),),
            )
            return [
                {
                    **d,
                    "started_at": str(d.get("started_at") or ""),
                    "finished_at": str(d.get("finished_at") or ""),
                }
                for d in (dict(r) for r in cur.fetchall())
            ]

    def get_all_for_excel_export(
        self,
        country_filter: str = "",
        category_filter: str = "",
        approval_filter: str = "",
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if country_filter and country_filter != "All":
            clauses.append("source_country = {ph}")
            params.append(country_filter)
        if category_filter and category_filter != "All":
            clauses.append("category = {ph}")
            params.append(category_filter)
        if approval_filter and approval_filter != "All":
            clauses.append("approval_status = {ph}")
            params.append(approval_filter)

        with self._dbapi_tx() as (cur, ph):
            formatted = [c.replace("{ph}", ph) for c in clauses]
            where_sql = f"WHERE {' AND '.join(formatted)}" if formatted else ""
            cur.execute(
                f"""SELECT sr_no, business_name, economic_sector, category, subcategory,
                    business_type, business_description, source_country, source_city,
                    original_investment, original_currency, investment_required_in_india,
                    indian_market_potential, indian_competitors, india_adaptation_possibility,
                    required_changes_for_india, suitable_indian_locations, machinery_and_equipment,
                    raw_material, employment, skills_required, ai_implementation, robots_used,
                    source_url, research_date
                FROM international_business_ideas
                {where_sql}
                ORDER BY sr_no ASC, id ASC""",
                tuple(params),
            )
            return [
                {**d, "research_date": str(d.get("research_date") or "")}
                for d in (dict(r) for r in cur.fetchall())
            ]

    def query_failed_attempts(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Return failed international research attempts for inspection and retry."""
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"""SELECT id, batch_id, target_country, target_category, business_name,
                    ai_provider, ai_model, error_message, duration_ms, created_at
                FROM international_research_logs
                WHERE status = 'FAILED'
                ORDER BY id DESC LIMIT {ph}""",
                (int(limit),),
            )
            return [
                {**d, "created_at": str(d.get("created_at") or "")}
                for d in (dict(r) for r in cur.fetchall())
            ]

    def sync_excel_rows(self, rows: List[Dict[str, str]]) -> Dict[str, int]:
        """Sync valid 25-column international Excel rows into MySQL without duplicating."""
        inserted = 0
        duplicates = 0
        for row in rows:
            payload = {
                "business_name": row.get("business_name", "").strip(),
                "economic_sector": row.get("economic_sector", "").strip() or "Technology",
                "category": row.get("category", "").strip() or "General Business",
                "subcategory": row.get("subcategory", "").strip() or row.get("category", "").strip() or "General",
                "business_type": row.get("business_type", "").strip() or "Commercial Venture",
                "business_description": row.get("business_description", "").strip() or "Imported from Excel",
                "source_country": row.get("source_country", "").strip() or "USA",
                "source_city": row.get("source_city", "").strip() or "Not Specified",
                "original_investment": row.get("original_investment", "").strip() or "Information Not Verified",
                "original_currency": row.get("original_currency", "").strip() or "USD",
                "investment_required_in_india": row.get("investment_required_in_india", "").strip() or "Information Not Verified",
                "indian_market_potential": row.get("indian_market_potential", "").strip() or "Information Not Verified",
                "indian_competitors": row.get("indian_competitors", "").strip() or "Information Not Verified",
                "india_adaptation_possibility": row.get("india_adaptation_possibility", "").strip() or "Medium",
                "required_changes_for_india": row.get("required_changes_for_india", "").strip() or "Information Not Verified",
                "suitable_indian_locations": row.get("suitable_indian_locations", "").strip() or "Bengaluru, Pune, Mumbai",
                "machinery_and_equipment": row.get("machinery_and_equipment", "").strip() or "Information Not Verified",
                "raw_material": row.get("raw_material", "").strip() or "Information Not Verified",
                "employment": row.get("employment", "").strip() or "Information Not Verified",
                "skills_required": row.get("skills_required", "").strip() or "Information Not Verified",
                "ai_implementation": row.get("ai_implementation", "").strip() if row.get("ai_implementation") in {"Yes", "No"} else "No",
                "robots_used": row.get("robots_used", "").strip() if row.get("robots_used") in {"Yes", "No"} else "No",
                "source_url": row.get("source_url", "").strip() or "Excel Import",
                "research_date": row.get("research_date", "").strip() or date.today().isoformat(),
            }
            res = self.save_international_idea(
                data=payload,
                verification_status="Verified" if str(payload["source_url"]).startswith("http") else "Pending Verification",
                approval_status="Approved",
                ai_provider="excel_import",
                ai_model="manual_or_preseeded",
                batch_id="excel_sync",
            )
            if res.get("inserted"):
                inserted += 1
            elif res.get("duplicate"):
                duplicates += 1
        return {"inserted": inserted, "duplicates": duplicates}

    @staticmethod
    def _normalize_intl_compare_idea(row: Dict[str, Any]) -> Dict[str, Any]:
        city = str(row.get("source_city") or "").strip()
        country = str(row.get("source_country") or "").strip()
        origin = ", ".join(p for p in (city, country) if p) or "Global"
        orig_inv = str(row.get("original_investment") or "").strip()
        orig_curr = str(row.get("original_currency") or "").strip()
        orig_display = f"{orig_inv} ({orig_curr})".strip() if orig_inv and orig_curr and orig_curr not in orig_inv else orig_inv
        india_inv = str(row.get("investment_required_in_india") or "").strip()
        return {
            "id": int(row.get("id") or 0),
            "sr_no": str(row.get("sr_no") or row.get("id") or ""),
            "business_name": str(row.get("business_name") or row.get("subcategory") or ""),
            "economic_sector": str(row.get("economic_sector") or ""),
            "category": str(row.get("category") or ""),
            "subcategory": str(row.get("subcategory") or ""),
            "scale": str(row.get("business_type") or "Global"),
            "business_type": str(row.get("business_type") or ""),
            "description": str(row.get("business_description") or ""),
            "requirements": str(row.get("required_changes_for_india") or row.get("business_description") or ""),
            "investment_required": india_inv or orig_display,
            "original_investment": orig_display,
            "capital_investment": orig_display or india_inv,
            "source_of_finance": str(row.get("indian_market_potential") or ""),
            "bank_loan_facilities": str(row.get("indian_competitors") or ""),
            "government_policies": str(row.get("required_changes_for_india") or ""),
            "government_funds": "",
            "financial_assistance": "",
            "government_subsidies": f"India Adaptation Fit: {row.get('india_adaptation_possibility') or 'Medium'}",
            "documents_required": f"Source: {row.get('source_url') or 'Industry Benchmark'} | Date: {row.get('research_date') or ''}",
            "area": "",
            "location": origin,
            "source_country": country,
            "source_state": "",
            "source_city": city,
            "suitable_indian_locations": str(row.get("suitable_indian_locations") or ""),
            "india_adaptation_possibility": str(row.get("india_adaptation_possibility") or "Medium"),
            "indian_market_potential": str(row.get("indian_market_potential") or ""),
            "indian_competitors": str(row.get("indian_competitors") or ""),
            "required_changes_for_india": str(row.get("required_changes_for_india") or ""),
            "machinery_and_equipment": str(row.get("machinery_and_equipment") or ""),
            "raw_material": str(row.get("raw_material") or ""),
            "employment": str(row.get("employment") or ""),
            "skills_required": str(row.get("skills_required") or ""),
            "technology_required": "",
            "ai_implementation": str(row.get("ai_implementation") or "No"),
            "robots_used": str(row.get("robots_used") or "No"),
            "source_url": str(row.get("source_url") or ""),
            "research_date": str(row.get("research_date") or ""),
        }

    def get_international_category_comparison_profile(self, category: str) -> Dict[str, Any]:
        """Compute full comparative profile for a single Outside India category."""
        cat_clean = str(category or "").strip()
        if not cat_clean or cat_clean == "All":
            return {
                "found": False,
                "source": "international",
                "table": "international_business_ideas",
                "category": cat_clean,
                "total_ideas": 0,
            }

        cache_key = f"cmp_intl_cat:{cat_clean}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        cat_cond = "LOWER(TRIM(category)) = LOWER(TRIM({ph}))" if self.is_sqlite else "category = {ph}"
        with self._dbapi_tx() as (cur, ph):
            cond = cat_cond.replace("{ph}", ph)
            cur.execute(
                f"""SELECT economic_sector, ai_implementation, robots_used, business_type,
                    india_adaptation_possibility, source_country,
                    COALESCE(NULLIF(investment_required_in_india, ''), original_investment) AS inv_str,
                    COUNT(*) AS cnt
                FROM international_business_ideas
                WHERE {cond}
                GROUP BY economic_sector, ai_implementation, robots_used, business_type,
                    india_adaptation_possibility, source_country, inv_str""",
                (cat_clean,),
            )
            grp_rows = [dict(r) for r in cur.fetchall()]
            total = sum(int(r.get("cnt") or 0) for r in grp_rows)
            if total == 0:
                return {
                    "found": False,
                    "source": "international",
                    "table": "international_business_ideas",
                    "category": cat_clean,
                    "total_ideas": 0,
                }

            sub_col = "subcategory" if self.is_sqlite else "subcategory_id"
            cur.execute(
                f"SELECT COUNT(DISTINCT {sub_col}) AS sc FROM international_business_ideas WHERE {cond}",
                (cat_clean,),
            )
            sc_row = dict(cur.fetchone() or {})
            subcategories_count = int(sc_row.get("sc") or 0)

            cur.execute(
                f"""SELECT id, sr_no, business_name, category, subcategory, business_type,
                    investment_required_in_india, original_investment, original_currency,
                    ai_implementation, robots_used, source_country, source_city,
                    suitable_indian_locations, required_changes_for_india, indian_market_potential,
                    machinery_and_equipment
                FROM international_business_ideas
                WHERE {cond}
                ORDER BY id DESC
                LIMIT 12""",
                (cat_clean,),
            )
            sample_rows = [dict(r) for r in cur.fetchall()]

        sector_set = set()
        country_counts: Dict[str, int] = {}
        btype_counts: Dict[str, int] = {}
        inv_counts: List[Tuple[str, int]] = []
        ai_cnt = 0
        rob_cnt = 0
        micro_cnt = 0
        small_cnt = 0
        med_cnt = 0
        startup_cnt = 0
        high_adapt = 0
        med_adapt = 0
        low_adapt = 0

        for r in grp_rows:
            cnt = int(r.get("cnt") or 0)
            if cnt <= 0:
                continue
            sec = str(r.get("economic_sector") or "").strip()
            if sec:
                sector_set.add(sec)
            if str(r.get("ai_implementation") or "") == "Yes":
                ai_cnt += cnt
            if str(r.get("robots_used") or "") == "Yes":
                rob_cnt += cnt
            bt = str(r.get("business_type") or "").strip()
            bt_low = bt.lower()
            if "micro" in bt_low:
                micro_cnt += cnt
            if "small" in bt_low:
                small_cnt += cnt
            if "medium" in bt_low:
                med_cnt += cnt
            if "startup" in bt_low:
                startup_cnt += cnt
            if bt:
                btype_counts[bt] = btype_counts.get(bt, 0) + cnt
            adapt_low = str(r.get("india_adaptation_possibility") or "").strip().lower()
            if adapt_low == "high":
                high_adapt += cnt
            elif adapt_low == "medium":
                med_adapt += cnt
            elif adapt_low == "low":
                low_adapt += cnt
            ctry = str(r.get("source_country") or "").strip()
            if ctry:
                country_counts[ctry] = country_counts.get(ctry, 0) + cnt
            inv_counts.append((str(r.get("inv_str") or ""), cnt))

        sectors = sorted(sector_set)
        inv_summary = summarize_investment_counts(inv_counts)
        top_countries = [
            {"label": k, "count": v}
            for k, v in sorted(country_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
        ]
        btypes = [
            {"label": k, "count": v}
            for k, v in sorted(btype_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
        ]

        def first_valid(field: str, default: str) -> str:
            for item in sample_rows:
                val = str(item.get(field) or "").strip()
                if val and "information not verified" not in val.lower():
                    return val
            return default

        top_subcategories = []
        for item in sample_rows[:10]:
            loc = ", ".join(p for p in (item.get("source_city"), item.get("source_country")) if p) or "Global"
            inv_str = str(item.get("investment_required_in_india") or "").strip() or f"{item.get('original_investment', 'N/A')} ({item.get('original_currency', '')})"
            top_subcategories.append({
                "id": int(item["id"]),
                "subcategory": str(item.get("subcategory") or ""),
                "business_name": str(item.get("business_name") or item.get("subcategory") or ""),
                "scale": str(item.get("business_type") or ""),
                "investment": inv_str,
                "ai": str(item.get("ai_implementation") or "No"),
                "robots": str(item.get("robots_used") or "No"),
                "location": loc,
            })

        return self._cache_set(cache_key, {
            "found": True,
            "source": "international",
            "table": "international_business_ideas",
            "category": str(sample_rows[0]["category"]) if sample_rows else cat_clean,
            "economic_sector": ", ".join(sectors) if sectors else "Global Trade & Industry",
            "economic_sectors": sectors,
            "total_ideas": total,
            "subcategories_count": subcategories_count,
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
            "adaptation_breakdown": {
                "High": high_adapt,
                "Medium": med_adapt,
                "Low": low_adapt,
            },
            "business_types": btypes,
            "top_locations": top_countries,
            "top_states": [],
            "investment": inv_summary,
            "top_subcategories": top_subcategories,
            "sample_policies": first_valid("required_changes_for_india", "BIS & Cross-Border Trade Localization"),
            "sample_finance": first_valid("indian_market_potential", "High Import Substitution & Domestic Scale Potential"),
            "sample_technology": first_valid("machinery_and_equipment", "International Automated Equipment"),
        })

    def get_international_subcategory_comparison_profile(
        self,
        subcategory: str,
        category: str = "All",
    ) -> Dict[str, Any]:
        """Compute full comparative profile for a specific Outside India subcategory."""
        sub_clean = str(subcategory or "").strip()
        cat_clean = str(category or "").strip()
        if not sub_clean or sub_clean == "All":
            return {
                "found": False,
                "source": "international",
                "table": "international_business_ideas",
                "category": cat_clean,
                "subcategory": sub_clean,
                "total_ideas": 0,
            }

        clauses = ["LOWER(TRIM(subcategory)) = LOWER(TRIM({ph}))" if self.is_sqlite else "subcategory = {ph}"]
        params: List[Any] = [sub_clean]
        if cat_clean and cat_clean != "All":
            clauses.append("LOWER(TRIM(category)) = LOWER(TRIM({ph}))" if self.is_sqlite else "category = {ph}")
            params.append(cat_clean)

        with self._dbapi_tx() as (cur, ph):
            where_sql = " AND ".join(c.replace("{ph}", ph) for c in clauses)
            cur.execute(
                f"""SELECT
                    COUNT(*) AS total_ideas,
                    SUM(CASE WHEN ai_implementation = 'Yes' THEN 1 ELSE 0 END) AS ai_enabled,
                    SUM(CASE WHEN robots_used = 'Yes' THEN 1 ELSE 0 END) AS robots_used,
                    SUM(CASE WHEN LOWER(COALESCE(business_type, '')) LIKE '%micro%' THEN 1 ELSE 0 END) AS micro_cnt,
                    SUM(CASE WHEN LOWER(COALESCE(business_type, '')) LIKE '%small%' THEN 1 ELSE 0 END) AS small_cnt,
                    SUM(CASE WHEN LOWER(COALESCE(business_type, '')) LIKE '%medium%' THEN 1 ELSE 0 END) AS med_cnt,
                    SUM(CASE WHEN LOWER(COALESCE(business_type, '')) LIKE '%startup%' THEN 1 ELSE 0 END) AS startup_cnt
                FROM international_business_ideas
                WHERE {where_sql}""",
                tuple(params),
            )
            agg = dict(cur.fetchone() or {})
            total = int(agg.get("total_ideas") or 0)
            if total == 0:
                return {
                    "found": False,
                    "source": "international",
                    "table": "international_business_ideas",
                    "category": cat_clean,
                    "subcategory": sub_clean,
                    "total_ideas": 0,
                }

            cur.execute(
                f"""SELECT COALESCE(NULLIF(investment_required_in_india, ''), original_investment) AS inv_str, COUNT(*) AS cnt
                FROM international_business_ideas
                WHERE {where_sql}
                GROUP BY inv_str""",
                tuple(params),
            )
            inv_summary = summarize_investment_counts(
                (str(r["inv_str"] or ""), int(r["cnt"] or 0)) for r in cur.fetchall()
            )

            cur.execute(
                f"""SELECT * FROM international_business_ideas
                WHERE {where_sql}
                ORDER BY id DESC
                LIMIT 15""",
                tuple(params),
            )
            raw_rows = [dict(r) for r in cur.fetchall()]

        ideas = [self._normalize_intl_compare_idea(r) for r in raw_rows]
        primary = ideas[0]
        ai_cnt = int(agg.get("ai_enabled") or 0)
        rob_cnt = int(agg.get("robots_used") or 0)

        return {
            "found": True,
            "source": "international",
            "table": "international_business_ideas",
            "category": primary["category"],
            "subcategory": primary["subcategory"],
            "economic_sector": primary["economic_sector"] or "Global Trade & Industry",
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
