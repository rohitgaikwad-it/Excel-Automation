"""Centralized configuration and column contracts for Business Matrix Automation."""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Dict, List, Tuple

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


# Exact 23 columns from existing Business Ideas.xlsx (preserved verbatim)
EXCEL_COLUMNS: Tuple[str, ...] = (
    "Sr.No",
    "Category",
    "Subcategory",
    "Scale of business",
    "Requirement of business",
    "Investment required",
    "Capital investment",
    "Source of finance",
    "Bank loan facilities",
    "Government policies",
    "Government funds",
    "financial assistance",
    "Government subsidies",
    "Documents required",
    "Area ",
    "location",
    "Machinery and equipment",
    "Raw material requirement",
    "Employment",
    "Skills required",
    "Technology required",
    "AI implementation",
    "Robots used",
)

INPUT_COLUMNS: Tuple[str, ...] = ("Sr.No", "Category", "Subcategory")
RESEARCH_COLUMNS: Tuple[str, ...] = EXCEL_COLUMNS[3:]

# Mapping from normalized Excel column name -> structured JSON key
CANONICAL_TO_JSON_KEY: Dict[str, str] = {
    "scale of business": "scale_of_business",
    "requirement of business": "requirement_of_business",
    "investment required": "investment_required",
    "capital investment": "capital_investment",
    "source of finance": "source_of_finance",
    "bank loan facilities": "bank_loan_facilities",
    "government policies": "government_policies",
    "government funds": "government_funds",
    "financial assistance": "financial_assistance",
    "government subsidies": "government_subsidies",
    "documents required": "documents_required",
    "area": "area",
    "location": "location",
    "machinery and equipment": "machinery_and_equipment",
    "raw material requirement": "raw_material_requirement",
    "employment": "employment",
    "skills required": "skills_required",
    "technology required": "technology_required",
    "ai implementation": "ai_implementation",
    "robots used": "robots_used",
}

JSON_KEY_TO_CANONICAL_LABEL: Dict[str, str] = {
    "scale_of_business": "Scale of business",
    "requirement_of_business": "Requirement of business",
    "investment_required": "Investment required",
    "capital_investment": "Capital investment",
    "source_of_finance": "Source of finance",
    "bank_loan_facilities": "Bank loan facilities",
    "government_policies": "Government policies",
    "government_funds": "Government funds",
    "financial_assistance": "financial assistance",
    "government_subsidies": "Government subsidies",
    "documents_required": "Documents required",
    "area": "Area ",
    "location": "location",
    "machinery_and_equipment": "Machinery and equipment",
    "raw_material_requirement": "Raw material requirement",
    "employment": "Employment",
    "skills_required": "Skills required",
    "technology_required": "Technology required",
    "ai_implementation": "AI implementation",
    "robots_used": "Robots used",
}

JSON_KEY_TO_HEADER_VARIANTS: Dict[str, Tuple[str, ...]] = {
    json_key: (label, label.strip(), label.strip().title())
    for json_key, label in JSON_KEY_TO_CANONICAL_LABEL.items()
}

RESEARCH_SOURCES_SHEET_NAME = "Research Sources"
RESEARCH_SOURCES_COLUMNS: Tuple[str, ...] = (
    "Sr.No",
    "Category",
    "Subcategory",
    "Information Field",
    "Source Name",
    "Source URL",
    "Verification Status",
    "Research Date",
)

ALLOWED_BINARY_VALUES: Tuple[str, ...] = ("Yes", "No")
UNVERIFIED_MARKER = "Information Not Verified"

PRIORITY_LOCATIONS: Tuple[str, ...] = (
    "India",
    "Maharashtra",
    "Pune",
    "Nashik",
    "Mumbai",
    "Other suitable Indian locations",
)

TRUSTED_INDIAN_DOMAINS: Tuple[str, ...] = (
    ".gov.in",
    ".nic.in",
    "rbi.org.in",
    "sidbi.in",
    "msme.gov.in",
    "udyamregistration.gov.in",
    "startupindia.gov.in",
    "ddpmod.gov.in",
    "idex.gov.in",
    "drdo.gov.in",
    "maitri.maharashtra.gov.in",
    "midcindia.org",
    "di.maharashtra.gov.in",
    "sbi.co.in",
    "bankofbaroda.in",
    "eximbankindia.in",
    "nabard.org",
    "mudra.org.in",
    "cgtmse.in",
    "cdsco.gov.in",
    "fssai.gov.in",
    "dpiit.gov.in",
    "bis.gov.in",
    "dgft.gov.in",
)


def normalize_header(header: object) -> str:
    """Normalize an Excel header cell for tolerant matching without changing stored headers."""
    if header is None:
        return ""
    return " ".join(str(header).strip().lower().split())


def mask_secret(value: str | None) -> str:
    """Return a masked representation of a secret so raw keys are never exposed in UI/logs."""
    if not value:
        return "Not Configured"
    stripped = value.strip()
    if len(stripped) <= 8:
        return "*" * len(stripped)
    return f"{stripped[:4]}{'*' * (len(stripped) - 8)}{stripped[-4:]}"


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


_EPHEMERAL_FALLBACK_SECRET: str | None = None


def _default_auth_secret() -> str:
    global _EPHEMERAL_FALLBACK_SECRET
    env_val = os.getenv("AUTH_SECRET_KEY", "").strip()
    if env_val:
        return env_val
    if _EPHEMERAL_FALLBACK_SECRET is None:
        import secrets

        _EPHEMERAL_FALLBACK_SECRET = secrets.token_hex(32)
    return _EPHEMERAL_FALLBACK_SECRET


def _default_excel_path() -> Path:
    env_val = os.getenv("DEFAULT_EXCEL_PATH", "").strip()
    if env_val:
        return Path(env_val)
    repo_root_wb = BASE_DIR.parent / "Business Ideas.xlsx"
    if repo_root_wb.exists():
        return repo_root_wb
    return BASE_DIR / "input" / "business_ideas.xlsx"


def _default_website_dir() -> Path:
    env_val = os.getenv("WEBSITE_DIR", "").strip()
    if env_val:
        return Path(env_val)
    return BASE_DIR.parent / "web Page"


@dataclass
class Settings:
    """Application settings loaded from environment variables."""

    base_dir: Path = BASE_DIR
    input_dir: Path = field(default_factory=lambda: BASE_DIR / "input")
    output_dir: Path = field(default_factory=lambda: BASE_DIR / "output")
    backup_dir: Path = field(default_factory=lambda: Path(os.getenv("BACKUP_DIR", str(BASE_DIR / "backup"))))
    log_dir: Path = field(default_factory=lambda: Path(os.getenv("LOG_DIR", str(BASE_DIR / "logs"))))

    default_excel_path: Path = field(default_factory=_default_excel_path)
    default_output_path: Path = field(
        default_factory=lambda: Path(
            os.getenv("DEFAULT_OUTPUT_PATH", str(BASE_DIR / "output" / "completed_business_ideas.xlsx"))
        )
    )

    default_ai_provider: str = field(
        default_factory=lambda: os.getenv("DEFAULT_AI_PROVIDER", "gemini").strip().lower()
    )
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip())
    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", "").strip())
    openai_model: str = field(default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip())

    tavily_api_key: str = field(default_factory=lambda: os.getenv("TAVILY_API_KEY", "").strip())
    serper_api_key: str = field(default_factory=lambda: os.getenv("SERPER_API_KEY", "").strip())

    mysql_host: str = field(
        default_factory=lambda: (os.getenv("DB_HOST") or os.getenv("MYSQL_HOST") or "127.0.0.1").strip()
    )
    mysql_port: int = field(
        default_factory=lambda: _env_int("DB_PORT", _env_int("MYSQL_PORT", 3306))
    )
    mysql_user: str = field(
        default_factory=lambda: (os.getenv("DB_USER") or os.getenv("MYSQL_USER") or "root").strip()
    )
    mysql_password: str = field(
        default_factory=lambda: os.getenv("DB_PASSWORD") if os.getenv("DB_PASSWORD") is not None else os.getenv("MYSQL_PASSWORD", "")
    )
    mysql_database: str = field(
        default_factory=lambda: (os.getenv("DB_NAME") or os.getenv("MYSQL_DATABASE") or "business_matrix").strip()
    )
    mysql_pool_size: int = field(default_factory=lambda: _env_int("MYSQL_POOL_SIZE", 10))
    mysql_max_overflow: int = field(default_factory=lambda: _env_int("MYSQL_MAX_OVERFLOW", 20))
    auto_create_mysql_db: bool = field(default_factory=lambda: _env_bool("AUTO_CREATE_MYSQL_DB", True))

    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "").strip())
    pg_host: str = field(default_factory=lambda: (os.getenv("PGHOST") or "127.0.0.1").strip())
    pg_port: int = field(default_factory=lambda: _env_int("PGPORT", 5432))
    pg_user: str = field(default_factory=lambda: (os.getenv("PGUSER") or "postgres").strip())
    pg_password: str = field(default_factory=lambda: os.getenv("PGPASSWORD", ""))
    pg_database: str = field(default_factory=lambda: (os.getenv("PGDATABASE") or "postgres4").strip())
    pg_pool_size: int = field(default_factory=lambda: _env_int("PG_POOL_SIZE", 10))
    pg_max_overflow: int = field(default_factory=lambda: _env_int("PG_MAX_OVERFLOW", 20))

    batch_size: int = field(default_factory=lambda: _env_int("BATCH_SIZE", 25))
    max_retries: int = field(default_factory=lambda: _env_int("MAX_RETRIES", 3))
    retry_base_delay: float = field(default_factory=lambda: _env_float("RETRY_BASE_DELAY", 2.0))
    api_rate_limit_rpm: int = field(default_factory=lambda: _env_int("API_RATE_LIMIT_RPM", 30))
    watchdog_debounce_seconds: float = field(
        default_factory=lambda: _env_float("WATCHDOG_DEBOUNCE_SECONDS", 2.5)
    )
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO").strip().upper())

    # --- Integrated Website & API Security Settings ---
    api_auth_token: str = field(default_factory=lambda: os.getenv("API_AUTH_TOKEN", "").strip())
    auto_approve_verified: bool = field(
        default_factory=lambda: os.getenv("AUTO_APPROVE_VERIFIED", "true").strip().lower() in {"1", "true", "yes"}
    )
    website_dir: Path = field(default_factory=_default_website_dir)
    cors_allowed_origins: str = field(default_factory=lambda: os.getenv("CORS_ALLOWED_ORIGINS", "").strip())
    scheduled_research_interval_minutes: int = field(
        default_factory=lambda: _env_int("SCHEDULED_RESEARCH_INTERVAL_MINUTES", 0)
    )

    # --- Authentication, Sessions, OTP & Rate Limiting ---
    auth_required: bool = field(default_factory=lambda: _env_bool("AUTH_REQUIRED", True))
    auth_secret_key: str = field(default_factory=_default_auth_secret)
    session_ttl_hours: int = field(default_factory=lambda: _env_int("SESSION_TTL_HOURS", 24))
    session_cookie_name: str = field(
        default_factory=lambda: os.getenv("SESSION_COOKIE_NAME", "bm_session").strip() or "bm_session"
    )
    session_cookie_secure: bool = field(default_factory=lambda: _env_bool("SESSION_COOKIE_SECURE", False))
    otp_expiry_minutes: int = field(default_factory=lambda: _env_int("OTP_EXPIRY_MINUTES", 5))
    otp_max_attempts: int = field(default_factory=lambda: _env_int("OTP_MAX_ATTEMPTS", 5))
    otp_resend_cooldown_seconds: int = field(
        default_factory=lambda: _env_int("OTP_RESEND_COOLDOWN_SECONDS", 60)
    )
    login_rate_limit_attempts: int = field(default_factory=lambda: _env_int("LOGIN_RATE_LIMIT_ATTEMPTS", 5))
    login_rate_limit_window_minutes: int = field(
        default_factory=lambda: _env_int("LOGIN_RATE_LIMIT_WINDOW_MINUTES", 15)
    )
    login_captcha_threshold: int = field(default_factory=lambda: _env_int("LOGIN_CAPTCHA_THRESHOLD", 2))
    ip_rate_limit_per_minute: int = field(default_factory=lambda: _env_int("IP_RATE_LIMIT_PER_MINUTE", 30))

    # --- Email / SMTP Settings ---
    smtp_host: str = field(default_factory=lambda: os.getenv("SMTP_HOST", "").strip())
    smtp_port: int = field(default_factory=lambda: _env_int("SMTP_PORT", 587))
    smtp_user: str = field(default_factory=lambda: os.getenv("SMTP_USER", "").strip())
    smtp_password: str = field(default_factory=lambda: os.getenv("SMTP_PASSWORD", "").strip())
    smtp_from_email: str = field(default_factory=lambda: os.getenv("SMTP_FROM_EMAIL", "").strip())
    smtp_from_name: str = field(
        default_factory=lambda: os.getenv("SMTP_FROM_NAME", "Business Matrix").strip() or "Business Matrix"
    )
    smtp_use_tls: bool = field(default_factory=lambda: _env_bool("SMTP_USE_TLS", True))
    smtp_use_ssl: bool = field(default_factory=lambda: _env_bool("SMTP_USE_SSL", False))
    smtp_timeout_seconds: int = field(default_factory=lambda: _env_int("SMTP_TIMEOUT_SECONDS", 15))
    email_delivery_mode: str = field(
        default_factory=lambda: os.getenv("EMAIL_DELIVERY_MODE", "auto").strip().lower() or "auto"
    )

    # --- CAPTCHA / Robot Verification (Google reCAPTCHA v2 default | Cloudflare Turnstile) ---
    captcha_required: bool = field(default_factory=lambda: _env_bool("CAPTCHA_REQUIRED", True))
    captcha_provider: str = field(
        default_factory=lambda: os.getenv("CAPTCHA_PROVIDER", "recaptcha").strip().lower() or "recaptcha"
    )
    recaptcha_site_key: str = field(default_factory=lambda: os.getenv("RECAPTCHA_SITE_KEY", "").strip())
    recaptcha_secret_key: str = field(default_factory=lambda: os.getenv("RECAPTCHA_SECRET_KEY", "").strip())
    turnstile_site_key: str = field(default_factory=lambda: os.getenv("TURNSTILE_SITE_KEY", "").strip())
    turnstile_secret_key: str = field(default_factory=lambda: os.getenv("TURNSTILE_SECRET_KEY", "").strip())

    # --- Google OAuth 2.0 / OpenID Connect Settings ---
    google_client_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_ID", "").strip())
    google_client_secret: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_SECRET", "").strip())

    def __post_init__(self) -> None:
        if not self.backup_dir.is_absolute():
            self.backup_dir = self.base_dir / self.backup_dir
        if not self.log_dir.is_absolute():
            self.log_dir = self.base_dir / self.log_dir
        if not self.default_output_path.is_absolute():
            self.default_output_path = self.base_dir / self.default_output_path
        self.ensure_directories()

    def ensure_directories(self) -> None:
        for directory in (self.input_dir, self.output_dir, self.backup_dir, self.log_dir):
            directory.mkdir(parents=True, exist_ok=True)

    @property
    def is_postgres(self) -> bool:
        """Return True when configured to use PostgreSQL."""
        return self.sqlalchemy_database_uri.startswith("postgresql")

    @property
    def sqlalchemy_database_uri(self) -> str:
        from urllib.parse import quote_plus

        if self.database_url:
            uri = self.database_url
            if uri.startswith("postgres://"):
                uri = "postgresql+psycopg2://" + uri[len("postgres://"):]
            elif uri.startswith("postgresql://") and "+" not in uri.split("://", 1)[0]:
                uri = "postgresql+psycopg2://" + uri[len("postgresql://"):]
            return uri

        if os.getenv("MYSQL_DATABASE") or os.getenv("MYSQL_HOST"):
            user = quote_plus(self.mysql_user)
            password = quote_plus(self.mysql_password)
            return (
                f"mysql+pymysql://{user}:{password}"
                f"@{self.mysql_host}:{self.mysql_port}/{self.mysql_database}"
                "?charset=utf8mb4"
            )

        user = quote_plus(self.pg_user)
        password = quote_plus(self.pg_password)
        return f"postgresql+psycopg2://{user}:{password}@{self.pg_host}:{self.pg_port}/{self.pg_database}"

    @property
    def sqlalchemy_server_uri(self) -> str:
        """URI without database name for initial schema bootstrap."""
        from urllib.parse import quote_plus

        if self.is_postgres:
            from urllib.parse import urlparse

            parsed = urlparse(self.sqlalchemy_database_uri)
            host = parsed.hostname or self.pg_host
            port = parsed.port or self.pg_port
            user = parsed.username or quote_plus(self.pg_user)
            password = parsed.password if parsed.password is not None else quote_plus(self.pg_password)
            return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/postgres"

        user = quote_plus(self.mysql_user)
        password = quote_plus(self.mysql_password)
        return f"mysql+pymysql://{user}:{password}@{self.mysql_host}:{self.mysql_port}/?charset=utf8mb4"


_ENV_FILE = BASE_DIR / ".env"
_ENV_MTIME: float | None = _ENV_FILE.stat().st_mtime if _ENV_FILE.exists() else None
_SETTINGS_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()


def reload_settings() -> Settings:
    """Reload .env and return a fresh Settings instance."""
    global _ENV_MTIME
    with _SETTINGS_LOCK:
        if _ENV_FILE.exists():
            _ENV_MTIME = _ENV_FILE.stat().st_mtime
        load_dotenv(_ENV_FILE, override=True)
        get_settings.cache_clear()
        return get_settings()


def get_fresh_settings() -> Settings:
    """Return Settings, automatically reloading .env if the file was modified on disk."""
    global _ENV_MTIME
    with _SETTINGS_LOCK:
        if _ENV_FILE.exists():
            current_mtime = _ENV_FILE.stat().st_mtime
            if _ENV_MTIME is None or current_mtime != _ENV_MTIME:
                _ENV_MTIME = current_mtime
                load_dotenv(_ENV_FILE, override=True)
                get_settings.cache_clear()
        return get_settings()


def setup_logging(level: str | None = None) -> logging.Logger:
    """Configure rotating file + stream logging for the application."""
    settings = get_settings()
    settings.ensure_directories()
    log_level_name = (level or settings.log_level).upper()
    log_level = getattr(logging, log_level_name, logging.INFO)

    root_logger = logging.getLogger("business_matrix")
    root_logger.setLevel(log_level)

    if not root_logger.handlers:
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler = RotatingFileHandler(
            settings.log_dir / "business_matrix.log",
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.setLevel(log_level)

        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        console_handler.setLevel(log_level)

        root_logger.addHandler(file_handler)
        root_logger.addHandler(console_handler)

    return root_logger
