"""Database engine management, schema initialization, and transactional repository helpers.

Uses SQLAlchemy ORM when available and falls back seamlessly to pure-Python PyMySQL / sqlite3
parameterized DBAPI queries if SQLAlchemy Cython extensions are blocked by OS policy.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

try:
    import pymysql
    from pymysql.cursors import DictCursor
    from database.mysql_pool import get_mysql_pool
except ImportError:
    pymysql = None  # type: ignore[assignment]
    DictCursor = None  # type: ignore[assignment,misc]
    get_mysql_pool = None  # type: ignore[assignment]

from config.settings import BASE_DIR, get_settings
from database.pg_pool import get_pg_pool
from excel.excel_reader import compute_business_fingerprint

logger = logging.getLogger("business_matrix.database")

try:
    from sqlalchemy import Engine, create_engine, func, select, text
    from sqlalchemy.orm import Session, sessionmaker

    from database.models import ApiSetting, Base, BusinessIdea, ProcessingStatus, ResearchLog, ResearchSource

    SQLALCHEMY_AVAILABLE = True
except ImportError as _sa_err:
    SQLALCHEMY_AVAILABLE = False
    logger.warning("SQLAlchemy unavailable (%s); using pure-Python DBAPI backend.", _sa_err)


SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS business_ideas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    excel_sr_no TEXT NOT NULL,
    record_hash TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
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
    machinery_and_equipment TEXT NOT NULL,
    raw_material_requirement TEXT NOT NULL,
    employment TEXT NOT NULL,
    skills_required TEXT NOT NULL,
    technology_required TEXT NOT NULL,
    ai_implementation TEXT NOT NULL DEFAULT 'No',
    robots_used TEXT NOT NULL DEFAULT 'No',
    verification_status TEXT NOT NULL DEFAULT 'Pending Verification',
    ai_provider TEXT,
    ai_model TEXT,
    workbook_path TEXT,
    excel_row_number INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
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

CREATE TABLE IF NOT EXISTS research_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_idea_id INTEGER,
    batch_id TEXT,
    excel_sr_no TEXT NOT NULL,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    ai_provider TEXT NOT NULL,
    ai_model TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_ms INTEGER,
    error_message TEXT,
    warnings_json TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (business_idea_id) REFERENCES business_ideas(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS processing_status (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_hash TEXT NOT NULL UNIQUE,
    excel_sr_no TEXT NOT NULL,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    workbook_path TEXT,
    excel_row_number INTEGER,
    status TEXT NOT NULL DEFAULT 'PENDING',
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    batch_id TEXT,
    last_checkpoint_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS api_settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    setting_key TEXT NOT NULL UNIQUE,
    setting_value TEXT NOT NULL,
    description TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


class DatabaseManager:
    """Manages MySQL (or SQLite for tests) connections, transactions, and queries."""

    def __init__(
        self,
        database_uri: Optional[str] = None,
        auto_create_mysql_db: bool = True,
        table_prefix: str = "",
    ) -> None:
        settings = get_settings()
        self.database_uri = database_uri or settings.sqlalchemy_database_uri
        self.auto_create_mysql_db = auto_create_mysql_db
        self.table_prefix = table_prefix.strip()
        self._engine: Optional[Any] = None
        self._session_factory: Optional[Any] = None
        self._db_lock = threading.RLock()

    @property
    def tbl_ideas(self) -> str:
        return f"{self.table_prefix}business_ideas"

    @property
    def tbl_sources(self) -> str:
        return f"{self.table_prefix}research_sources"

    @property
    def tbl_logs(self) -> str:
        return f"{self.table_prefix}research_logs"

    @property
    def tbl_status(self) -> str:
        return f"{self.table_prefix}processing_status"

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
        return SQLALCHEMY_AVAILABLE and not self.table_prefix and not self.is_sqlite

    @property
    def engine(self) -> Any:
        if not SQLALCHEMY_AVAILABLE:
            return _DummyEngine()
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
        """Yield (cursor, placeholder) inside an atomic transaction."""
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

    def init_database(self) -> None:
        """Create database if needed and initialize section tables."""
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
            ddl = SQLITE_DDL
            if self.table_prefix:
                ddl = (
                    ddl.replace("CREATE TABLE IF NOT EXISTS business_ideas", f"CREATE TABLE IF NOT EXISTS {self.tbl_ideas}")
                    .replace("CREATE TABLE IF NOT EXISTS research_sources", f"CREATE TABLE IF NOT EXISTS {self.tbl_sources}")
                    .replace("CREATE TABLE IF NOT EXISTS research_logs", f"CREATE TABLE IF NOT EXISTS {self.tbl_logs}")
                    .replace("CREATE TABLE IF NOT EXISTS processing_status", f"CREATE TABLE IF NOT EXISTS {self.tbl_status}")
                    .replace("REFERENCES business_ideas(id)", f"REFERENCES {self.tbl_ideas}(id)")
                )
            conn = sqlite3.connect(self.sqlite_path)
            try:
                conn.executescript(ddl)
                conn.commit()
            finally:
                conn.close()
        elif self.is_postgres:
            logger.info("PostgreSQL database configured; assuming schema '%s' is initialized.", self.tbl_ideas)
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
            schema_file = (
                BASE_DIR / "database" / "outside_india_schema.sql"
                if self.table_prefix == "outside_india_"
                else BASE_DIR / "database" / "schema.sql"
            )
            schema_sql = schema_file.read_text(encoding="utf-8")
            if self.table_prefix and self.table_prefix != "outside_india_":
                schema_sql = (
                    schema_sql.replace("business_ideas", self.tbl_ideas)
                    .replace("research_sources", self.tbl_sources)
                    .replace("research_logs", self.tbl_logs)
                    .replace("processing_status", self.tbl_status)
                )
            statements = [s.strip() for s in schema_sql.split(";") if s.strip()]
            conn = self._connect_mysql(include_db=True)
            try:
                with conn.cursor() as cur:
                    for stmt in statements:
                        if stmt.upper().startswith(("CREATE DATABASE", "USE ")):
                            continue
                        cur.execute(stmt)
                conn.commit()
            finally:
                conn.close()

        self._seed_default_api_settings()
        logger.info("Initialized database schema (%s) successfully.", self.tbl_ideas)

    def test_connection(self) -> Tuple[bool, str]:
        """Verify database connectivity."""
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

    def _seed_default_api_settings(self) -> None:
        settings = get_settings()
        defaults = {
            "default_ai_provider": (settings.default_ai_provider, "Active AI provider (gemini or openai)"),
            "gemini_model": (settings.gemini_model, "Configured Gemini model name"),
            "openai_model": (settings.openai_model, "Configured OpenAI model name"),
            "batch_size": (str(settings.batch_size), "Records processed per batch"),
            "api_rate_limit_rpm": (str(settings.api_rate_limit_rpm), "Max AI requests per minute"),
            "max_retries": (str(settings.max_retries), "Max automatic retry attempts"),
            "enable_web_search": ("true", "Enable live web search grounding before AI research"),
        }
        for key, (val, desc) in defaults.items():
            if self.use_sqlalchemy:
                with self.session_scope() as session:
                    existing = session.scalar(select(ApiSetting).where(ApiSetting.setting_key == key))
                    if existing is None:
                        session.add(ApiSetting(setting_key=key, setting_value=val, description=desc))
            else:
                with self._dbapi_tx() as (cur, ph):
                    cur.execute(f"SELECT id FROM api_settings WHERE setting_key = {ph}", (key,))
                    if cur.fetchone() is None:
                        cur.execute(
                            f"INSERT INTO api_settings (setting_key, setting_value, description) VALUES ({ph}, {ph}, {ph})",
                            (key, val, desc),
                        )

    def get_api_settings_map(self) -> Dict[str, str]:
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                rows = session.scalars(select(ApiSetting)).all()
                return {r.setting_key: r.setting_value for r in rows}
        with self._dbapi_tx() as (cur, _ph):
            cur.execute("SELECT setting_key, setting_value FROM api_settings")
            return {r["setting_key"]: r["setting_value"] for r in cur.fetchall()}

    def update_api_setting(self, key: str, value: str, description: Optional[str] = None) -> None:
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                row = session.scalar(select(ApiSetting).where(ApiSetting.setting_key == key))
                if row is None:
                    session.add(ApiSetting(setting_key=key, setting_value=str(value), description=description))
                else:
                    row.setting_value = str(value)
                    if description is not None:
                        row.description = description
            return

        with self._dbapi_tx() as (cur, ph):
            cur.execute(f"SELECT id FROM api_settings WHERE setting_key = {ph}", (key,))
            if cur.fetchone() is None:
                cur.execute(
                    f"INSERT INTO api_settings (setting_key, setting_value, description) VALUES ({ph}, {ph}, {ph})",
                    (key, str(value), description),
                )
            else:
                cur.execute(
                    f"UPDATE api_settings SET setting_value = {ph}, updated_at = CURRENT_TIMESTAMP WHERE setting_key = {ph}",
                    (str(value), key),
                )

    def get_completed_hashes(self) -> Set[str]:
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                stmt = select(ProcessingStatus.record_hash).where(ProcessingStatus.status == "COMPLETED")
                return set(session.scalars(stmt).all())
        with self._dbapi_tx() as (cur, ph):
            cur.execute(f"SELECT record_hash FROM {self.tbl_status} WHERE status = {ph}", ("COMPLETED",))
            return {row["record_hash"] for row in cur.fetchall()}

    def mark_processing_state(
        self,
        sr_no: str,
        category: str,
        subcategory: str,
        status: str,
        workbook_path: str = "",
        excel_row_number: Optional[int] = None,
        batch_id: Optional[str] = None,
        retry_count: int = 0,
        last_error: Optional[str] = None,
    ) -> None:
        rec_hash = compute_business_fingerprint(category, subcategory)
        now_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                row = session.scalar(select(ProcessingStatus).where(ProcessingStatus.record_hash == rec_hash))
                if row is None:
                    row = ProcessingStatus(
                        record_hash=rec_hash,
                        excel_sr_no=str(sr_no),
                        category=category,
                        subcategory=subcategory,
                    )
                    session.add(row)
                row.excel_sr_no = str(sr_no)
                row.workbook_path = workbook_path
                row.excel_row_number = excel_row_number
                row.status = status
                row.retry_count = retry_count
                row.last_error = last_error
                row.batch_id = batch_id
                row.last_checkpoint_at = datetime.utcnow()
            return

        with self._dbapi_tx() as (cur, ph):
            cur.execute(f"SELECT id FROM {self.tbl_status} WHERE record_hash = {ph}", (rec_hash,))
            existing = cur.fetchone()
            if existing is None:
                cur.execute(
                    f"""INSERT INTO {self.tbl_status}
                    (record_hash, excel_sr_no, category, subcategory, workbook_path, excel_row_number,
                     status, retry_count, last_error, batch_id, last_checkpoint_at)
                    VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})""",
                    (
                        rec_hash,
                        str(sr_no),
                        category,
                        subcategory,
                        workbook_path,
                        excel_row_number,
                        status,
                        retry_count,
                        last_error,
                        batch_id,
                        now_str,
                    ),
                )
            else:
                cur.execute(
                    f"""UPDATE {self.tbl_status}
                    SET excel_sr_no = {ph}, workbook_path = {ph}, excel_row_number = {ph},
                        status = {ph}, retry_count = {ph}, last_error = {ph}, batch_id = {ph},
                        last_checkpoint_at = {ph}, updated_at = CURRENT_TIMESTAMP
                    WHERE record_hash = {ph}""",
                    (
                        str(sr_no),
                        workbook_path,
                        excel_row_number,
                        status,
                        retry_count,
                        last_error,
                        batch_id,
                        now_str,
                        rec_hash,
                    ),
                )

    def save_completed_research(
        self,
        sr_no: str,
        category: str,
        subcategory: str,
        data: Dict[str, str],
        source_records: List[Dict[str, Any]],
        verification_status: str,
        ai_provider: str,
        ai_model: str,
        workbook_path: str = "",
        excel_row_number: Optional[int] = None,
        batch_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
        warnings: Optional[List[str]] = None,
        overwrite_verified: bool = False,
    ) -> int:
        rec_hash = compute_business_fingerprint(category, subcategory)

        if self.use_sqlalchemy:
            with self.session_scope() as session:
                idea = session.scalar(select(BusinessIdea).where(BusinessIdea.record_hash == rec_hash))
                if idea is None:
                    idea = BusinessIdea(
                        excel_sr_no=str(sr_no),
                        record_hash=rec_hash,
                        category=category,
                        subcategory=subcategory,
                        scale_of_business=data["scale_of_business"],
                        requirement_of_business=data["requirement_of_business"],
                        investment_required=data["investment_required"],
                        capital_investment=data["capital_investment"],
                        source_of_finance=data["source_of_finance"],
                        bank_loan_facilities=data["bank_loan_facilities"],
                        government_policies=data["government_policies"],
                        government_funds=data["government_funds"],
                        financial_assistance=data["financial_assistance"],
                        government_subsidies=data["government_subsidies"],
                        documents_required=data["documents_required"],
                        area=data["area"],
                        location=data["location"],
                        machinery_and_equipment=data["machinery_and_equipment"],
                        raw_material_requirement=data["raw_material_requirement"],
                        employment=data["employment"],
                        skills_required=data["skills_required"],
                        technology_required=data["technology_required"],
                        ai_implementation=data["ai_implementation"],
                        robots_used=data["robots_used"],
                        verification_status=verification_status,
                        ai_provider=ai_provider,
                        ai_model=ai_model,
                        workbook_path=workbook_path,
                        excel_row_number=excel_row_number,
                    )
                    session.add(idea)
                    session.flush()
                elif overwrite_verified or idea.verification_status != "Verified":
                    for field_name, field_val in data.items():
                        if hasattr(idea, field_name):
                            setattr(idea, field_name, field_val)
                    idea.excel_sr_no = str(sr_no)
                    idea.verification_status = verification_status
                    idea.ai_provider = ai_provider
                    idea.ai_model = ai_model
                    idea.workbook_path = workbook_path
                    idea.excel_row_number = excel_row_number

                existing_urls = set(
                    session.scalars(
                        select(ResearchSource.source_url).where(ResearchSource.business_idea_id == idea.id)
                    ).all()
                )
                for src in source_records:
                    url = str(src.get("source_url", "")).strip()
                    if url in existing_urls:
                        continue
                    existing_urls.add(url)
                    raw_date = src.get("research_date")
                    parsed_date = (
                        date.fromisoformat(raw_date)
                        if isinstance(raw_date, str) and len(raw_date) == 10
                        else date.today()
                    )
                    session.add(
                        ResearchSource(
                            business_idea_id=idea.id,
                            excel_sr_no=str(sr_no),
                            category=category,
                            subcategory=subcategory,
                            information_field=str(src.get("information_field", "General"))[:150],
                            source_name=str(src.get("source_name", "Source"))[:255],
                            source_url=url,
                            verification_status=str(src.get("verification_status", "Pending Verification")),
                            research_date=parsed_date,
                        )
                    )

                session.add(
                    ResearchLog(
                        business_idea_id=idea.id,
                        batch_id=batch_id,
                        excel_sr_no=str(sr_no),
                        category=category,
                        subcategory=subcategory,
                        ai_provider=ai_provider,
                        ai_model=ai_model,
                        status="SUCCESS",
                        duration_ms=duration_ms,
                        warnings_json=json.dumps(warnings or [], ensure_ascii=False),
                    )
                )

                proc = session.scalar(select(ProcessingStatus).where(ProcessingStatus.record_hash == rec_hash))
                if proc is None:
                    proc = ProcessingStatus(
                        record_hash=rec_hash,
                        excel_sr_no=str(sr_no),
                        category=category,
                        subcategory=subcategory,
                    )
                    session.add(proc)
                proc.excel_sr_no = str(sr_no)
                proc.workbook_path = workbook_path
                proc.excel_row_number = excel_row_number
                proc.status = "COMPLETED"
                proc.last_error = None
                proc.batch_id = batch_id
                proc.last_checkpoint_at = datetime.utcnow()
                return idea.id

        now_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"SELECT id, verification_status FROM {self.tbl_ideas} WHERE record_hash = {ph}",
                (rec_hash,),
            )
            existing = cur.fetchone()
            if existing is None:
                cur.execute(
                    f"""INSERT INTO {self.tbl_ideas} (
                        excel_sr_no, record_hash, category, subcategory,
                        scale_of_business, requirement_of_business, investment_required, capital_investment,
                        source_of_finance, bank_loan_facilities, government_policies, government_funds,
                        financial_assistance, government_subsidies, documents_required, area, location,
                        machinery_and_equipment, raw_material_requirement, employment, skills_required,
                        technology_required, ai_implementation, robots_used,
                        verification_status, ai_provider, ai_model, workbook_path, excel_row_number
                    ) VALUES ({', '.join([ph] * 29)})""",
                    (
                        str(sr_no),
                        rec_hash,
                        category,
                        subcategory,
                        data["scale_of_business"],
                        data["requirement_of_business"],
                        data["investment_required"],
                        data["capital_investment"],
                        data["source_of_finance"],
                        data["bank_loan_facilities"],
                        data["government_policies"],
                        data["government_funds"],
                        data["financial_assistance"],
                        data["government_subsidies"],
                        data["documents_required"],
                        data["area"],
                        data["location"],
                        data["machinery_and_equipment"],
                        data["raw_material_requirement"],
                        data["employment"],
                        data["skills_required"],
                        data["technology_required"],
                        data["ai_implementation"],
                        data["robots_used"],
                        verification_status,
                        ai_provider,
                        ai_model,
                        workbook_path,
                        excel_row_number,
                    ),
                )
                idea_id = int(cur.lastrowid)
            else:
                idea_id = int(existing["id"])
                if overwrite_verified or existing["verification_status"] != "Verified":
                    cur.execute(
                        f"""UPDATE {self.tbl_ideas} SET
                            excel_sr_no = {ph}, scale_of_business = {ph}, requirement_of_business = {ph},
                            investment_required = {ph}, capital_investment = {ph}, source_of_finance = {ph},
                            bank_loan_facilities = {ph}, government_policies = {ph}, government_funds = {ph},
                            financial_assistance = {ph}, government_subsidies = {ph}, documents_required = {ph},
                            area = {ph}, location = {ph}, machinery_and_equipment = {ph},
                            raw_material_requirement = {ph}, employment = {ph}, skills_required = {ph},
                            technology_required = {ph}, ai_implementation = {ph}, robots_used = {ph},
                            verification_status = {ph}, ai_provider = {ph}, ai_model = {ph},
                            workbook_path = {ph}, excel_row_number = {ph}, updated_at = CURRENT_TIMESTAMP
                        WHERE id = {ph}""",
                        (
                            str(sr_no),
                            data["scale_of_business"],
                            data["requirement_of_business"],
                            data["investment_required"],
                            data["capital_investment"],
                            data["source_of_finance"],
                            data["bank_loan_facilities"],
                            data["government_policies"],
                            data["government_funds"],
                            data["financial_assistance"],
                            data["government_subsidies"],
                            data["documents_required"],
                            data["area"],
                            data["location"],
                            data["machinery_and_equipment"],
                            data["raw_material_requirement"],
                            data["employment"],
                            data["skills_required"],
                            data["technology_required"],
                            data["ai_implementation"],
                            data["robots_used"],
                            verification_status,
                            ai_provider,
                            ai_model,
                            workbook_path,
                            excel_row_number,
                            idea_id,
                        ),
                    )

            cur.execute(f"SELECT source_url FROM {self.tbl_sources} WHERE business_idea_id = {ph}", (idea_id,))
            existing_urls = {r["source_url"] for r in cur.fetchall()}
            for src in source_records:
                url = str(src.get("source_url", "")).strip()
                if url in existing_urls:
                    continue
                existing_urls.add(url)
                cur.execute(
                    f"""INSERT INTO {self.tbl_sources} (
                        business_idea_id, excel_sr_no, category, subcategory,
                        information_field, source_name, source_url, verification_status, research_date
                    ) VALUES ({', '.join([ph] * 9)})""",
                    (
                        idea_id,
                        str(sr_no),
                        category,
                        subcategory,
                        str(src.get("information_field", "General"))[:150],
                        str(src.get("source_name", "Source"))[:255],
                        url,
                        str(src.get("verification_status", "Pending Verification")),
                        str(src.get("research_date", date.today().isoformat())),
                    ),
                )

            cur.execute(
                f"""INSERT INTO {self.tbl_logs} (
                    business_idea_id, batch_id, excel_sr_no, category, subcategory,
                    ai_provider, ai_model, status, duration_ms, warnings_json
                ) VALUES ({', '.join([ph] * 10)})""",
                (
                    idea_id,
                    batch_id,
                    str(sr_no),
                    category,
                    subcategory,
                    ai_provider,
                    ai_model,
                    "SUCCESS",
                    duration_ms,
                    json.dumps(warnings or [], ensure_ascii=False),
                ),
            )

            cur.execute(f"SELECT id FROM {self.tbl_status} WHERE record_hash = {ph}", (rec_hash,))
            if cur.fetchone() is None:
                cur.execute(
                    f"""INSERT INTO {self.tbl_status}
                    (record_hash, excel_sr_no, category, subcategory, workbook_path, excel_row_number,
                     status, retry_count, last_error, batch_id, last_checkpoint_at)
                    VALUES ({', '.join([ph] * 11)})""",
                    (
                        rec_hash,
                        str(sr_no),
                        category,
                        subcategory,
                        workbook_path,
                        excel_row_number,
                        "COMPLETED",
                        0,
                        None,
                        batch_id,
                        now_str,
                    ),
                )
            else:
                cur.execute(
                    f"""UPDATE {self.tbl_status}
                    SET excel_sr_no = {ph}, workbook_path = {ph}, excel_row_number = {ph},
                        status = 'COMPLETED', last_error = NULL, batch_id = {ph},
                        last_checkpoint_at = {ph}, updated_at = CURRENT_TIMESTAMP
                    WHERE record_hash = {ph}""",
                    (str(sr_no), workbook_path, excel_row_number, batch_id, now_str, rec_hash),
                )

            return idea_id

    def log_failure(
        self,
        sr_no: str,
        category: str,
        subcategory: str,
        ai_provider: str,
        ai_model: str,
        error_message: str,
        retry_count: int = 0,
        workbook_path: str = "",
        excel_row_number: Optional[int] = None,
        batch_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
    ) -> None:
        rec_hash = compute_business_fingerprint(category, subcategory)
        now_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                session.add(
                    ResearchLog(
                        business_idea_id=None,
                        batch_id=batch_id,
                        excel_sr_no=str(sr_no),
                        category=category,
                        subcategory=subcategory,
                        ai_provider=ai_provider,
                        ai_model=ai_model,
                        status="FAILED",
                        duration_ms=duration_ms,
                        error_message=error_message,
                    )
                )
                proc = session.scalar(select(ProcessingStatus).where(ProcessingStatus.record_hash == rec_hash))
                if proc is None:
                    proc = ProcessingStatus(
                        record_hash=rec_hash,
                        excel_sr_no=str(sr_no),
                        category=category,
                        subcategory=subcategory,
                    )
                    session.add(proc)
                proc.excel_sr_no = str(sr_no)
                proc.workbook_path = workbook_path
                proc.excel_row_number = excel_row_number
                proc.status = "FAILED"
                proc.retry_count = retry_count
                proc.last_error = error_message
                proc.batch_id = batch_id
                proc.last_checkpoint_at = datetime.utcnow()
            return

        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"""INSERT INTO {self.tbl_logs} (
                    business_idea_id, batch_id, excel_sr_no, category, subcategory,
                    ai_provider, ai_model, status, duration_ms, error_message
                ) VALUES ({', '.join([ph] * 10)})""",
                (
                    None,
                    batch_id,
                    str(sr_no),
                    category,
                    subcategory,
                    ai_provider,
                    ai_model,
                    "FAILED",
                    duration_ms,
                    error_message,
                ),
            )
            cur.execute(f"SELECT id FROM {self.tbl_status} WHERE record_hash = {ph}", (rec_hash,))
            if cur.fetchone() is None:
                cur.execute(
                    f"""INSERT INTO {self.tbl_status}
                    (record_hash, excel_sr_no, category, subcategory, workbook_path, excel_row_number,
                     status, retry_count, last_error, batch_id, last_checkpoint_at)
                    VALUES ({', '.join([ph] * 11)})""",
                    (
                        rec_hash,
                        str(sr_no),
                        category,
                        subcategory,
                        workbook_path,
                        excel_row_number,
                        "FAILED",
                        retry_count,
                        error_message,
                        batch_id,
                        now_str,
                    ),
                )
            else:
                cur.execute(
                    f"""UPDATE {self.tbl_status}
                    SET excel_sr_no = {ph}, workbook_path = {ph}, excel_row_number = {ph},
                        status = 'FAILED', retry_count = {ph}, last_error = {ph}, batch_id = {ph},
                        last_checkpoint_at = {ph}, updated_at = CURRENT_TIMESTAMP
                    WHERE record_hash = {ph}""",
                    (str(sr_no), workbook_path, excel_row_number, retry_count, error_message, batch_id, now_str, rec_hash),
                )

    def get_kpis(self) -> Dict[str, Any]:
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                total_ideas = session.scalar(select(func.count(BusinessIdea.id))) or 0
                verified_records = (
                    session.scalar(
                        select(func.count(BusinessIdea.id)).where(
                            BusinessIdea.verification_status.in_(["Verified", "Partially Verified"])
                        )
                    )
                    or 0
                )
                total_categories = session.scalar(select(func.count(func.distinct(BusinessIdea.category)))) or 0
                total_subcategories = (
                    session.scalar(select(func.count(func.distinct(BusinessIdea.subcategory)))) or 0
                )
                completed_status = (
                    session.scalar(
                        select(func.count(ProcessingStatus.id)).where(ProcessingStatus.status == "COMPLETED")
                    )
                    or 0
                )
                pending_status = (
                    session.scalar(
                        select(func.count(ProcessingStatus.id)).where(
                            ProcessingStatus.status.in_(["PENDING", "IN_PROGRESS", "PAUSED"])
                        )
                    )
                    or 0
                )
                failed_status = (
                    session.scalar(
                        select(func.count(ProcessingStatus.id)).where(ProcessingStatus.status == "FAILED")
                    )
                    or 0
                )
        else:
            with self._dbapi_tx() as (cur, _ph):
                cur.execute(f"SELECT COUNT(*) AS c FROM {self.tbl_ideas}")
                total_ideas = cur.fetchone()["c"]
                cur.execute(
                    f"SELECT COUNT(*) AS c FROM {self.tbl_ideas} WHERE verification_status IN ('Verified', 'Partially Verified')"
                )
                verified_records = cur.fetchone()["c"]
                cur.execute(f"SELECT COUNT(DISTINCT category) AS c FROM {self.tbl_ideas}")
                total_categories = cur.fetchone()["c"]
                cur.execute(f"SELECT COUNT(DISTINCT subcategory) AS c FROM {self.tbl_ideas}")
                total_subcategories = cur.fetchone()["c"]
                cur.execute(f"SELECT COUNT(*) AS c FROM {self.tbl_status} WHERE status = 'COMPLETED'")
                completed_status = cur.fetchone()["c"]
                cur.execute(
                    f"SELECT COUNT(*) AS c FROM {self.tbl_status} WHERE status IN ('PENDING', 'IN_PROGRESS', 'PAUSED')"
                )
                pending_status = cur.fetchone()["c"]
                cur.execute(f"SELECT COUNT(*) AS c FROM {self.tbl_status} WHERE status = 'FAILED'")
                failed_status = cur.fetchone()["c"]

        total_tracked = max(total_ideas, completed_status + pending_status + failed_status)
        progress_pct = round((completed_status / total_tracked) * 100.0, 2) if total_tracked > 0 else 0.0
        return {
            "total_ideas": int(total_ideas),
            "completed_research": int(completed_status or total_ideas),
            "pending_research": int(pending_status),
            "failed_research": int(failed_status),
            "verified_records": int(verified_records),
            "total_categories": int(total_categories),
            "total_subcategories": int(total_subcategories),
            "processing_progress": progress_pct,
        }

    def query_business_ideas(
        self,
        search: str = "",
        category_filter: str = "",
        verification_filter: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                stmt = select(BusinessIdea).order_by(BusinessIdea.id.desc())
                if search.strip():
                    pattern = f"%{search.strip()}%"
                    stmt = stmt.where(
                        BusinessIdea.category.ilike(pattern)
                        | BusinessIdea.subcategory.ilike(pattern)
                        | BusinessIdea.location.ilike(pattern)
                    )
                if category_filter and category_filter != "All":
                    stmt = stmt.where(BusinessIdea.category == category_filter)
                if verification_filter and verification_filter != "All":
                    stmt = stmt.where(BusinessIdea.verification_status == verification_filter)
                stmt = stmt.limit(limit).offset(offset)
                rows = session.scalars(stmt).all()
                return [
                    {
                        "ID": r.id,
                        "Sr.No": r.excel_sr_no,
                        "Category": r.category,
                        "Subcategory": r.subcategory,
                        "Scale of business": r.scale_of_business,
                        "Investment required": r.investment_required,
                        "location": r.location,
                        "AI implementation": r.ai_implementation,
                        "Robots used": r.robots_used,
                        "Verification": r.verification_status,
                        "Provider": r.ai_provider or "",
                        "Updated": r.updated_at.strftime("%Y-%m-%d %H:%M") if r.updated_at else "",
                    }
                    for r in rows
                ]

        clauses: List[str] = []
        params: List[Any] = []
        with self._dbapi_tx() as (cur, ph):
            if search.strip():
                like = f"%{search.strip()}%"
                clauses.append(f"(category LIKE {ph} OR subcategory LIKE {ph} OR location LIKE {ph})")
                params.extend([like, like, like])
            if category_filter and category_filter != "All":
                clauses.append(f"category = {ph}")
                params.append(category_filter)
            if verification_filter and verification_filter != "All":
                clauses.append(f"verification_status = {ph}")
                params.append(verification_filter)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.extend([int(limit), int(offset)])
            cur.execute(
                f"""SELECT id, excel_sr_no, category, subcategory, scale_of_business,
                    investment_required, location, ai_implementation, robots_used,
                    verification_status, ai_provider, updated_at
                FROM {self.tbl_ideas} {where_sql} ORDER BY id DESC LIMIT {ph} OFFSET {ph}""",
                tuple(params),
            )
            return [
                {
                    "ID": r["id"],
                    "Sr.No": r["excel_sr_no"],
                    "Category": r["category"],
                    "Subcategory": r["subcategory"],
                    "Scale of business": r["scale_of_business"],
                    "Investment required": r["investment_required"],
                    "location": r["location"],
                    "AI implementation": r["ai_implementation"],
                    "Robots used": r["robots_used"],
                    "Verification": r["verification_status"],
                    "Provider": r["ai_provider"] or "",
                    "Updated": str(r["updated_at"] or ""),
                }
                for r in cur.fetchall()
            ]

    def query_research_sources(self, limit: int = 200, offset: int = 0) -> List[Dict[str, Any]]:
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                stmt = select(ResearchSource).order_by(ResearchSource.id.desc()).limit(limit).offset(offset)
                rows = session.scalars(stmt).all()
                return [
                    {
                        "ID": r.id,
                        "Sr.No": r.excel_sr_no,
                        "Category": r.category,
                        "Subcategory": r.subcategory,
                        "Information Field": r.information_field,
                        "Source Name": r.source_name,
                        "Source URL": r.source_url,
                        "Verification Status": r.verification_status,
                        "Research Date": str(r.research_date),
                    }
                    for r in rows
                ]
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"""SELECT id, excel_sr_no, category, subcategory, information_field,
                    source_name, source_url, verification_status, research_date
                FROM {self.tbl_sources} ORDER BY id DESC LIMIT {ph} OFFSET {ph}""",
                (int(limit), int(offset)),
            )
            return [
                {
                    "ID": r["id"],
                    "Sr.No": r["excel_sr_no"],
                    "Category": r["category"],
                    "Subcategory": r["subcategory"],
                    "Information Field": r["information_field"],
                    "Source Name": r["source_name"],
                    "Source URL": r["source_url"],
                    "Verification Status": r["verification_status"],
                    "Research Date": str(r["research_date"]),
                }
                for r in cur.fetchall()
            ]

    def query_research_logs(self, limit: int = 200, status_filter: str = "All") -> List[Dict[str, Any]]:
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                stmt = select(ResearchLog).order_by(ResearchLog.id.desc())
                if status_filter != "All":
                    stmt = stmt.where(ResearchLog.status == status_filter)
                rows = session.scalars(stmt.limit(limit)).all()
                return [
                    {
                        "Log ID": r.id,
                        "Batch": r.batch_id or "",
                        "Sr.No": r.excel_sr_no,
                        "Category": r.category,
                        "Subcategory": r.subcategory,
                        "Provider": r.ai_provider,
                        "Model": r.ai_model,
                        "Status": r.status,
                        "Duration (ms)": r.duration_ms or 0,
                        "Error": r.error_message or "",
                        "Timestamp": r.created_at.strftime("%Y-%m-%d %H:%M:%S") if r.created_at else "",
                    }
                    for r in rows
                ]
        with self._dbapi_tx() as (cur, ph):
            if status_filter != "All":
                cur.execute(
                    f"""SELECT id, batch_id, excel_sr_no, category, subcategory, ai_provider, ai_model,
                        status, duration_ms, error_message, created_at
                    FROM {self.tbl_logs} WHERE status = {ph} ORDER BY id DESC LIMIT {ph}""",
                    (status_filter, int(limit)),
                )
            else:
                cur.execute(
                    f"""SELECT id, batch_id, excel_sr_no, category, subcategory, ai_provider, ai_model,
                        status, duration_ms, error_message, created_at
                    FROM {self.tbl_logs} ORDER BY id DESC LIMIT {ph}""",
                    (int(limit),),
                )
            return [
                {
                    "Log ID": r["id"],
                    "Batch": r["batch_id"] or "",
                    "Sr.No": r["excel_sr_no"],
                    "Category": r["category"],
                    "Subcategory": r["subcategory"],
                    "Provider": r["ai_provider"],
                    "Model": r["ai_model"],
                    "Status": r["status"],
                    "Duration (ms)": r["duration_ms"] or 0,
                    "Error": r["error_message"] or "",
                    "Timestamp": str(r["created_at"] or ""),
                }
                for r in cur.fetchall()
            ]

    def query_failed_records(self, limit: int = 200) -> List[Dict[str, Any]]:
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                stmt = (
                    select(ProcessingStatus)
                    .where(ProcessingStatus.status == "FAILED")
                    .order_by(ProcessingStatus.updated_at.desc())
                    .limit(limit)
                )
                rows = session.scalars(stmt).all()
                return [
                    {
                        "ID": r.id,
                        "Sr.No": r.excel_sr_no,
                        "Category": r.category,
                        "Subcategory": r.subcategory,
                        "Row #": r.excel_row_number,
                        "Retries": r.retry_count,
                        "Last Error": r.last_error or "",
                        "Workbook": r.workbook_path or "",
                        "Updated": r.updated_at.strftime("%Y-%m-%d %H:%M:%S") if r.updated_at else "",
                    }
                    for r in rows
                ]
        with self._dbapi_tx() as (cur, ph):
            cur.execute(
                f"""SELECT id, excel_sr_no, category, subcategory, excel_row_number,
                    retry_count, last_error, workbook_path, updated_at
                FROM {self.tbl_status} WHERE status = 'FAILED' ORDER BY updated_at DESC LIMIT {ph}""",
                (int(limit),),
            )
            return [
                {
                    "ID": r["id"],
                    "Sr.No": r["excel_sr_no"],
                    "Category": r["category"],
                    "Subcategory": r["subcategory"],
                    "Row #": r["excel_row_number"],
                    "Retries": r["retry_count"],
                    "Last Error": r["last_error"] or "",
                    "Workbook": r["workbook_path"] or "",
                    "Updated": str(r["updated_at"] or ""),
                }
                for r in cur.fetchall()
            ]

    def get_distinct_categories(self) -> List[str]:
        if self.use_sqlalchemy:
            with self.session_scope() as session:
                stmt = select(func.distinct(BusinessIdea.category)).order_by(BusinessIdea.category)
                return [c for c in session.scalars(stmt).all() if c]
        with self._dbapi_tx() as (cur, _ph):
            cur.execute(f"SELECT DISTINCT category FROM {self.tbl_ideas} ORDER BY category")
            return [r["category"] for r in cur.fetchall() if r["category"]]

    def sync_existing_excel_completed_rows(
        self,
        workbook_path: str,
        completed_tasks: List[Any],
        chunk_size: int = 1000,
    ) -> int:
        existing_hashes = self.get_completed_hashes()
        with self._dbapi_tx() as (cur, _ph):
            cur.execute(f"SELECT record_hash FROM {self.tbl_ideas}")
            existing_idea_hashes = {r["record_hash"] for r in cur.fetchall()}

        pending_to_sync: List[Tuple[str, Any, Dict[str, str]]] = []
        for task in completed_tasks:
            rec_hash = compute_business_fingerprint(task.category, task.subcategory)
            if rec_hash in existing_hashes or rec_hash in existing_idea_hashes:
                continue
            existing_hashes.add(rec_hash)
            existing_idea_hashes.add(rec_hash)
            vals = task.existing_values
            payload = {
                "scale_of_business": vals.get("scale_of_business", "Information Not Verified"),
                "requirement_of_business": vals.get("requirement_of_business", "Information Not Verified"),
                "investment_required": vals.get("investment_required", "Information Not Verified"),
                "capital_investment": vals.get("capital_investment", "Information Not Verified"),
                "source_of_finance": vals.get("source_of_finance", "Information Not Verified"),
                "bank_loan_facilities": vals.get("bank_loan_facilities", "Information Not Verified"),
                "government_policies": vals.get("government_policies", "Information Not Verified"),
                "government_funds": vals.get("government_funds", "Information Not Verified"),
                "financial_assistance": vals.get("financial_assistance", "Information Not Verified"),
                "government_subsidies": vals.get("government_subsidies", "Information Not Verified"),
                "documents_required": vals.get("documents_required", "Information Not Verified"),
                "area": vals.get("area", "Information Not Verified"),
                "location": vals.get("location", "Information Not Verified"),
                "machinery_and_equipment": vals.get("machinery_and_equipment", "Information Not Verified"),
                "raw_material_requirement": vals.get("raw_material_requirement", "Information Not Verified"),
                "employment": vals.get("employment", "Information Not Verified"),
                "skills_required": vals.get("skills_required", "Information Not Verified"),
                "technology_required": vals.get("technology_required", "Information Not Verified"),
                "ai_implementation": vals.get("ai_implementation", "No")
                if vals.get("ai_implementation") in {"Yes", "No"}
                else "No",
                "robots_used": vals.get("robots_used", "No")
                if vals.get("robots_used") in {"Yes", "No"}
                else "No",
            }
            pending_to_sync.append((rec_hash, task, payload))

        if not pending_to_sync:
            return 0

        if len(pending_to_sync) <= 50:
            for _rh, task, payload in pending_to_sync:
                self.save_completed_research(
                    sr_no=task.sr_no,
                    category=task.category,
                    subcategory=task.subcategory,
                    data=payload,
                    source_records=[],
                    verification_status="Verified",
                    ai_provider="excel_preexisting",
                    ai_model="manual_or_preseeded",
                    workbook_path=workbook_path,
                    excel_row_number=task.row_number,
                    batch_id="initial_excel_sync",
                    duration_ms=0,
                )
            return len(pending_to_sync)

        # Fast chunked executemany path for 20k–200k row workbooks
        now_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        imported = 0
        for start in range(0, len(pending_to_sync), chunk_size):
            batch = pending_to_sync[start : start + chunk_size]
            with self._dbapi_tx() as (cur, ph):
                ignore_kw = "INSERT OR IGNORE" if self.is_sqlite else "INSERT IGNORE"
                idea_rows = [
                    (
                        str(t.sr_no),
                        rh,
                        t.category,
                        t.subcategory,
                        p["scale_of_business"],
                        p["requirement_of_business"],
                        p["investment_required"],
                        p["capital_investment"],
                        p["source_of_finance"],
                        p["bank_loan_facilities"],
                        p["government_policies"],
                        p["government_funds"],
                        p["financial_assistance"],
                        p["government_subsidies"],
                        p["documents_required"],
                        p["area"],
                        p["location"],
                        p["machinery_and_equipment"],
                        p["raw_material_requirement"],
                        p["employment"],
                        p["skills_required"],
                        p["technology_required"],
                        p["ai_implementation"],
                        p["robots_used"],
                        "Verified",
                        "excel_preexisting",
                        "manual_or_preseeded",
                        workbook_path,
                        t.row_number,
                    )
                    for rh, t, p in batch
                ]
                cur.executemany(
                    f"""{ignore_kw} INTO {self.tbl_ideas} (
                        excel_sr_no, record_hash, category, subcategory,
                        scale_of_business, requirement_of_business, investment_required, capital_investment,
                        source_of_finance, bank_loan_facilities, government_policies, government_funds,
                        financial_assistance, government_subsidies, documents_required, area, location,
                        machinery_and_equipment, raw_material_requirement, employment, skills_required,
                        technology_required, ai_implementation, robots_used,
                        verification_status, ai_provider, ai_model, workbook_path, excel_row_number
                    ) VALUES ({', '.join([ph] * 29)})""",
                    idea_rows,
                )
                status_rows = [
                    (
                        rh,
                        str(t.sr_no),
                        t.category,
                        t.subcategory,
                        workbook_path,
                        t.row_number,
                        "COMPLETED",
                        0,
                        None,
                        "initial_excel_sync",
                        now_str,
                    )
                    for rh, t, _p in batch
                ]
                cur.executemany(
                    f"""{ignore_kw} INTO {self.tbl_status} (
                        record_hash, excel_sr_no, category, subcategory, workbook_path, excel_row_number,
                        status, retry_count, last_error, batch_id, last_checkpoint_at
                    ) VALUES ({', '.join([ph] * 11)})""",
                    status_rows,
                )
                imported += len(batch)
        return imported


class _DummyEngine:
    """No-op placeholder when SQLAlchemy is unavailable."""

    def dispose(self) -> None:
        return None
