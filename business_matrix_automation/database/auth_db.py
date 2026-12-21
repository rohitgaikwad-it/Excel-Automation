"""Authentication, RBAC, Email OTP, Session, Favourites, Subscriptions, and Activity Log persistence."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from config.settings import BASE_DIR, get_settings
from database.integrated_db import IntegratedMatrixRepository

logger = logging.getLogger("business_matrix.auth_db")


ROLE_DEFINITIONS: Tuple[Tuple[str, str, str], ...] = (
    (
        "super_admin",
        "Super Admin",
        "Full platform access: manage Admins, Users, business ideas, taxonomy, subscriptions, analytics, and settings.",
    ),
    (
        "admin",
        "Admin",
        "Manage assigned business ideas, categories & subcategories, Excel import/export, permitted users, and authorized analytics.",
    ),
    (
        "user",
        "User",
        "Browse business ideas, search and filter opportunities, view details, save favourites, manage profile, and view subscription.",
    ),
)

PERMISSION_DEFINITIONS: Tuple[Tuple[str, str, str, str], ...] = (
    ("ideas:browse", "Browse Business Ideas", "ideas", "Browse, search, and filter Indian & Global business ideas."),
    ("ideas:view_details", "View Idea Details", "ideas", "Open full 360-degree DPR details for business opportunities."),
    ("favourites:manage", "Manage Favourites", "user", "Save and remove favourite business ideas."),
    ("profile:manage", "Manage Personal Profile", "user", "Update personal profile details and change password."),
    ("subscription:view", "View Subscription", "user", "View personal subscription plan and status."),
    ("ideas:manage_assigned", "Manage Assigned Business Ideas", "admin", "Create, edit, and approve assigned business ideas."),
    ("ideas:manage_all", "Manage All Business Ideas", "super_admin", "Create, edit, approve, and delete all business ideas."),
    ("categories:manage", "Manage Categories", "taxonomy", "Create, update, and manage business categories."),
    ("subcategories:manage", "Manage Subcategories", "taxonomy", "Create, update, and manage business subcategories."),
    ("excel:import", "Import Excel Files", "excel", "Validate and upload Indian & International Excel/CSV files."),
    ("excel:export", "Export Excel Files", "excel", "Export Indian & International datasets to Excel."),
    ("users:manage_permitted", "Manage Permitted Users", "users", "View and manage permitted standard User accounts."),
    ("users:manage_all", "Manage All Users", "super_admin", "Full control over all user accounts across the platform."),
    ("admins:manage", "Manage Admin Accounts", "super_admin", "Create, update, and deactivate Admin accounts."),
    ("subscriptions:manage", "Manage Subscriptions", "super_admin", "Assign and update user subscription plans and billing status."),
    ("analytics:view_authorized", "View Authorized Analytics", "analytics", "View operational sync, upload, and pipeline analytics."),
    ("analytics:view_all", "View All Platform Analytics", "super_admin", "Access platform-wide analytics, security logs, and activity audits."),
    ("settings:manage", "Manage Platform Settings", "super_admin", "Inspect and update security, auth, and platform settings."),
    ("ai:run", "Run AI Research Automation", "automation", "Start, pause, resume, and stop AI research batches."),
    ("database:backup", "Manage Database Backups", "super_admin", "Create and list MySQL database backups."),
)

ROLE_PERMISSION_MAP: Dict[str, Tuple[str, ...]] = {
    "user": (
        "ideas:browse",
        "ideas:view_details",
        "favourites:manage",
        "profile:manage",
        "subscription:view",
    ),
    "admin": (
        "ideas:browse",
        "ideas:view_details",
        "favourites:manage",
        "profile:manage",
        "subscription:view",
        "ideas:manage_assigned",
        "categories:manage",
        "subcategories:manage",
        "excel:import",
        "excel:export",
        "users:manage_permitted",
        "analytics:view_authorized",
        "ai:run",
    ),
    "super_admin": tuple(code for code, _, _, _ in PERMISSION_DEFINITIONS),
}

SQLITE_AUTH_DDL = """
CREATE TABLE IF NOT EXISTS roles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    description TEXT,
    is_system INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    description TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS role_permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id INTEGER NOT NULL,
    permission_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE CASCADE,
    FOREIGN KEY (permission_id) REFERENCES permissions(id) ON DELETE CASCADE,
    UNIQUE (role_id, permission_id)
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    normalized_email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    company_name TEXT,
    job_title TEXT,
    bio TEXT,
    role_id INTEGER NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    is_email_verified INTEGER NOT NULL DEFAULT 0,
    email_verified_at TEXT,
    assigned_scope TEXT NOT NULL DEFAULT 'all',
    assigned_categories_json TEXT,
    can_manage_users INTEGER NOT NULL DEFAULT 1,
    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    last_failed_login_at TEXT,
    last_login_at TEXT,
    last_login_ip TEXT,
    created_by_user_id INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS email_otp_verification (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    email TEXT NOT NULL,
    normalized_email TEXT NOT NULL,
    purpose TEXT NOT NULL,
    otp_hash TEXT NOT NULL,
    otp_salt TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    resend_count INTEGER NOT NULL DEFAULT 0,
    is_used INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT NOT NULL,
    last_sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    verified_at TEXT,
    ip_address TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_activity_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    email TEXT,
    role_name TEXT,
    action TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'SUCCESS',
    details TEXT,
    ip_address TEXT,
    user_agent TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS user_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    session_token_hash TEXT NOT NULL UNIQUE,
    ip_address TEXT,
    user_agent TEXT,
    device_type TEXT NOT NULL DEFAULT 'Desktop',
    browser_info TEXT NOT NULL DEFAULT 'Unknown',
    os_info TEXT NOT NULL DEFAULT 'Unknown',
    session_status TEXT NOT NULL DEFAULT 'Active',
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    logout_at TEXT,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_favourites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    section TEXT NOT NULL,
    idea_id INTEGER NOT NULL,
    business_name TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    subcategory TEXT NOT NULL DEFAULT '',
    investment_required TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE (user_id, section, idea_id)
);

CREATE TABLE IF NOT EXISTS user_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE,
    plan_name TEXT NOT NULL DEFAULT 'Free Explorer',
    plan_tier TEXT NOT NULL DEFAULT 'free',
    status TEXT NOT NULL DEFAULT 'active',
    billing_cycle TEXT NOT NULL DEFAULT 'monthly',
    price_inr INTEGER NOT NULL DEFAULT 0,
    max_favourites INTEGER NOT NULL DEFAULT 50,
    allowed_scale TEXT NOT NULL DEFAULT 'All',
    max_ideas INTEGER NOT NULL DEFAULT 0,
    allowed_section TEXT NOT NULL DEFAULT 'all',
    allowed_categories_json TEXT,
    allowed_subcategories_json TEXT,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT,
    notes TEXT,
    updated_by_user_id INTEGER,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS api_settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    setting_key TEXT NOT NULL UNIQUE,
    setting_value TEXT NOT NULL,
    description TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def utc_now() -> datetime:
    """Return naive UTC datetime for consistent MySQL DATETIME & SQLite ISO storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def parse_dt(raw: Any) -> Optional[datetime]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=None)
    s = str(raw).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _iso_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    return str(val)


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _parse_json_list(raw: Any) -> List[Any]:
    if raw is None:
        return []
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return [part.strip() for part in s.split(",") if part.strip()]
    if isinstance(raw, (list, tuple, set)):
        return list(raw)
    return []


def _normalize_allowed_categories(raw: Any) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in _parse_json_list(raw):
        text = str(item or "").strip()
        if not text or text.lower() == "all":
            continue
        key = text.lower()
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


def _normalize_subcat_section(val: Any) -> str:
    raw = str(val or "").strip().lower()
    if raw in {"international", "global", "out_of_india"}:
        return "international"
    if raw in {"india", "indian"}:
        return "india"
    return ""


def _normalize_allowed_subcategories(raw: Any) -> List[Dict[str, str]]:
    seen = set()
    out: List[Dict[str, str]] = []
    for item in _parse_json_list(raw):
        sec = ""
        cat = ""
        sub = ""
        if isinstance(item, dict):
            sec = _normalize_subcat_section(item.get("section"))
            cat = str(item.get("category") or "").strip()
            sub = str(item.get("subcategory") or item.get("name") or "").strip()
        elif isinstance(item, str):
            parts = [p.strip() for p in item.split("::")]
            if len(parts) >= 3:
                sec = _normalize_subcat_section(parts[0])
                cat, sub = parts[1], "::".join(parts[2:])
            elif len(parts) == 2:
                cat, sub = parts[0], parts[1]
        if not sub:
            continue
        key = (sec, cat.lower(), sub.lower())
        if key in seen:
            continue
        seen.add(key)
        entry: Dict[str, str] = {"category": cat, "subcategory": sub}
        if sec:
            entry["section"] = sec
        out.append(entry)
    return out


def parse_device_metadata(user_agent: str) -> Tuple[str, str, str]:
    """Derive (device_type, browser_info, os_info) strictly on the backend from User-Agent."""
    ua = (user_agent or "").strip()
    ua_l = ua.lower()

    if not ua_l:
        return "Desktop", "Unknown", "Unknown"

    if any(k in ua_l for k in ("ipad", "tablet", "playbook", "silk")) or (
        "android" in ua_l and "mobile" not in ua_l
    ):
        device_type = "Tablet"
    elif any(k in ua_l for k in ("mobi", "iphone", "ipod", "android", "blackberry", "opera mini", "iemobile")):
        device_type = "Mobile"
    elif any(k in ua_l for k in ("macintosh", "windows nt", "x11", "linux")):
        device_type = "Laptop" if "macintosh" in ua_l else "Desktop"
    else:
        device_type = "Desktop"

    if "edg/" in ua_l or "edge/" in ua_l:
        browser = "Edge"
    elif "opr/" in ua_l or "opera" in ua_l:
        browser = "Opera"
    elif "chrome/" in ua_l or "crios/" in ua_l:
        browser = "Chrome"
    elif "firefox/" in ua_l or "fxios/" in ua_l:
        browser = "Firefox"
    elif "safari/" in ua_l:
        browser = "Safari"
    elif "python" in ua_l or "httpx" in ua_l or "curl" in ua_l or "testclient" in ua_l:
        browser = "API Client"
    else:
        browser = "Other"

    if "windows" in ua_l:
        os_name = "Windows"
    elif "iphone" in ua_l or "ipad" in ua_l or "ipod" in ua_l:
        os_name = "iOS"
    elif "android" in ua_l:
        os_name = "Android"
    elif "mac os x" in ua_l or "macintosh" in ua_l:
        os_name = "macOS"
    elif "linux" in ua_l:
        os_name = "Linux"
    else:
        os_name = "Other"

    return device_type[:32], browser[:128], os_name[:128]


class AuthRepository:
    """Thread-safe repository managing users, roles, permissions, OTPs, sessions, and audit logs."""

    _session_locks_guard = threading.Lock()
    _session_locks: Dict[int, threading.Lock] = {}

    @classmethod
    def _get_user_session_lock(cls, user_id: int) -> threading.Lock:
        uid = int(user_id)
        with cls._session_locks_guard:
            lock = cls._session_locks.get(uid)
            if lock is None:
                lock = threading.Lock()
                cls._session_locks[uid] = lock
            return lock

    def __init__(
        self,
        repo: Optional[IntegratedMatrixRepository] = None,
        database_uri: Optional[str] = None,
        auto_create_mysql_db: bool = True,
    ) -> None:
        if repo is not None:
            self.repo = repo
        else:
            self.repo = IntegratedMatrixRepository(
                database_uri=database_uri,
                auto_create_mysql_db=auto_create_mysql_db,
            )
        self._session_schema_checked = False
        self._session_schema_lock = threading.Lock()

    def _ensure_session_columns_once(self) -> None:
        if self._session_schema_checked:
            return
        with self._session_schema_lock:
            if self._session_schema_checked:
                return
            try:
                if self.repo.is_postgres:
                    with self.repo._tx() as (cur, _ph):
                        for ddl in (
                            "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS device_type character varying(32) NOT NULL DEFAULT 'Desktop'",
                            "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS browser_info character varying(128) NOT NULL DEFAULT 'Unknown'",
                            "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS os_info character varying(128) NOT NULL DEFAULT 'Unknown'",
                            "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS session_status character varying(24) NOT NULL DEFAULT 'Active'",
                            "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS logout_at timestamp without time zone",
                        ):
                            cur.execute(ddl)
                    try:
                        with self.repo._tx() as (cur, _ph):
                            cur.execute(
                                """CREATE UNIQUE INDEX IF NOT EXISTS uq_user_sessions_one_active_per_user
                                ON public.user_sessions (user_id)
                                WHERE revoked_at IS NULL AND session_status = 'Active'"""
                            )
                    except Exception as idx_exc:
                        logger.warning("Could not create partial unique index on user_sessions (%s)", idx_exc)
                    self._session_schema_checked = True
                elif self.repo.is_sqlite:
                    with self.repo._tx() as (cur, _ph):
                        cur.execute("PRAGMA table_info(user_sessions)")
                        sess_cols = {r[1] for r in cur.fetchall()}
                        if "device_type" not in sess_cols:
                            cur.execute("ALTER TABLE user_sessions ADD COLUMN device_type TEXT NOT NULL DEFAULT 'Desktop'")
                        if "browser_info" not in sess_cols:
                            cur.execute("ALTER TABLE user_sessions ADD COLUMN browser_info TEXT NOT NULL DEFAULT 'Unknown'")
                        if "os_info" not in sess_cols:
                            cur.execute("ALTER TABLE user_sessions ADD COLUMN os_info TEXT NOT NULL DEFAULT 'Unknown'")
                        if "session_status" not in sess_cols:
                            cur.execute("ALTER TABLE user_sessions ADD COLUMN session_status TEXT NOT NULL DEFAULT 'Active'")
                        if "logout_at" not in sess_cols:
                            cur.execute("ALTER TABLE user_sessions ADD COLUMN logout_at TEXT")
                    try:
                        with self.repo._tx() as (cur, _ph):
                            cur.execute(
                                """CREATE UNIQUE INDEX IF NOT EXISTS uq_user_sessions_one_active_per_user
                                ON user_sessions (user_id)
                                WHERE revoked_at IS NULL AND session_status = 'Active'"""
                            )
                    except Exception:
                        pass
                    self._session_schema_checked = True
                else:
                    self._session_schema_checked = True
            except Exception as exc:
                logger.warning("Session schema check skipped (%s)", exc)

    def init_auth_schema(self) -> None:
        """Create auth/RBAC tables and seed roles & permissions idempotently without deleting existing data."""
        if self.repo.is_sqlite:
            Path(self.repo.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.repo.sqlite_path)
            try:
                conn.execute("PRAGMA foreign_keys = ON")
                conn.executescript(SQLITE_AUTH_DDL)
                cols = {r[1] for r in conn.execute("PRAGMA table_info(user_subscriptions)").fetchall()}
                if "allowed_scale" not in cols:
                    conn.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_scale TEXT NOT NULL DEFAULT 'All'")
                if "max_ideas" not in cols:
                    conn.execute("ALTER TABLE user_subscriptions ADD COLUMN max_ideas INTEGER NOT NULL DEFAULT 0")
                if "allowed_section" not in cols:
                    conn.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_section TEXT NOT NULL DEFAULT 'all'")
                if "allowed_categories_json" not in cols:
                    conn.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_categories_json TEXT")
                if "allowed_subcategories_json" not in cols:
                    conn.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_subcategories_json TEXT")
                sess_cols = {r[1] for r in conn.execute("PRAGMA table_info(user_sessions)").fetchall()}
                if "device_type" not in sess_cols:
                    conn.execute("ALTER TABLE user_sessions ADD COLUMN device_type TEXT NOT NULL DEFAULT 'Desktop'")
                if "browser_info" not in sess_cols:
                    conn.execute("ALTER TABLE user_sessions ADD COLUMN browser_info TEXT NOT NULL DEFAULT 'Unknown'")
                if "os_info" not in sess_cols:
                    conn.execute("ALTER TABLE user_sessions ADD COLUMN os_info TEXT NOT NULL DEFAULT 'Unknown'")
                if "session_status" not in sess_cols:
                    conn.execute("ALTER TABLE user_sessions ADD COLUMN session_status TEXT NOT NULL DEFAULT 'Active'")
                if "logout_at" not in sess_cols:
                    conn.execute("ALTER TABLE user_sessions ADD COLUMN logout_at TEXT")
                conn.commit()
            finally:
                conn.close()
        elif self.repo.is_postgres:
            logger.info("PostgreSQL database configured; ensuring single-device session columns on user_sessions.")
            with self.repo._tx() as (cur, _ph):
                for ddl in (
                    "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS device_type character varying(32) NOT NULL DEFAULT 'Desktop'",
                    "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS browser_info character varying(128) NOT NULL DEFAULT 'Unknown'",
                    "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS os_info character varying(128) NOT NULL DEFAULT 'Unknown'",
                    "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS session_status character varying(24) NOT NULL DEFAULT 'Active'",
                    "ALTER TABLE public.user_sessions ADD COLUMN IF NOT EXISTS logout_at timestamp without time zone",
                ):
                    try:
                        cur.execute(ddl)
                    except Exception as exc:
                        logger.warning("Skipping PostgreSQL user_sessions column migration (%s)", exc)
        else:
            settings = get_settings()
            if self.repo.auto_create_mysql_db and settings.auto_create_mysql_db:
                try:
                    conn = self.repo._connect_mysql(include_db=False)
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

            mig_path = BASE_DIR / "database" / "migrations" / "006_auth_rbac_schema.sql"
            mig_sql = mig_path.read_text(encoding="utf-8")
            conn = self.repo._connect_mysql(include_db=True)
            try:
                with conn.cursor() as cur:
                    cleaned_lines = [line for line in mig_sql.splitlines() if not line.lstrip().startswith("--")]
                    cleaned_sql = "\n".join(cleaned_lines)
                    for stmt in [s.strip() for s in cleaned_sql.split(";") if s.strip()]:
                        if stmt.upper().startswith(("CREATE DATABASE", "USE ")):
                            continue
                        cur.execute(stmt)
                    # Ensure api_settings exists if schema.sql wasn't run standalone
                    cur.execute(
                        """CREATE TABLE IF NOT EXISTS api_settings (
                            id BIGINT AUTO_INCREMENT PRIMARY KEY,
                            setting_key VARCHAR(100) NOT NULL,
                            setting_value VARCHAR(512) NOT NULL,
                            description VARCHAR(255) NULL,
                            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                            UNIQUE KEY uq_api_settings_key (setting_key)
                        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
                    )
                    cur.execute(
                        """SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS
                        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'user_subscriptions'"""
                    )
                    sub_cols = {str(r.get("COLUMN_NAME") or r.get("column_name") or "").lower() for r in cur.fetchall()}
                    if "allowed_scale" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_scale VARCHAR(64) NOT NULL DEFAULT 'All'")
                    if "max_ideas" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN max_ideas INT NOT NULL DEFAULT 0")
                    if "allowed_section" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_section VARCHAR(32) NOT NULL DEFAULT 'all'")
                    if "allowed_categories_json" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_categories_json LONGTEXT NULL")
                    if "allowed_subcategories_json" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_subcategories_json LONGTEXT NULL")
                conn.commit()
            finally:
                conn.close()

        self._seed_roles_and_permissions()
        logger.info("Auth & RBAC schema initialized and seeded.")

    def _seed_roles_and_permissions(self) -> None:
        with self.repo._tx() as (cur, ph):
            role_ids: Dict[str, int] = {}
            for name, display_name, desc in ROLE_DEFINITIONS:
                cur.execute(f"SELECT id FROM roles WHERE name = {ph}", (name,))
                row = cur.fetchone()
                if row is None:
                    cur.execute(
                        f"INSERT INTO roles (name, display_name, description, is_system) VALUES ({ph}, {ph}, {ph}, TRUE)",
                        (name, display_name, desc),
                    )
                    role_ids[name] = int(cur.lastrowid)
                else:
                    role_ids[name] = int(row["id"])

            perm_ids: Dict[str, int] = {}
            for code, name, cat, desc in PERMISSION_DEFINITIONS:
                cur.execute(f"SELECT id FROM permissions WHERE code = {ph}", (code,))
                row = cur.fetchone()
                if row is None:
                    cur.execute(
                        f"INSERT INTO permissions (code, name, category, description) VALUES ({ph}, {ph}, {ph}, {ph})",
                        (code, name, cat, desc),
                    )
                    perm_ids[code] = int(cur.lastrowid)
                else:
                    perm_ids[code] = int(row["id"])

            for role_name, perm_codes in ROLE_PERMISSION_MAP.items():
                r_id = role_ids[role_name]
                for code in perm_codes:
                    p_id = perm_ids[code]
                    cur.execute(
                        f"SELECT id FROM role_permissions WHERE role_id = {ph} AND permission_id = {ph}",
                        (r_id, p_id),
                    )
                    if cur.fetchone() is None:
                        cur.execute(
                            f"INSERT INTO role_permissions (role_id, permission_id) VALUES ({ph}, {ph})",
                            (r_id, p_id),
                        )

    # ------------------------------------------------------------------
    # User & Role Lookups
    # ------------------------------------------------------------------
    def _serialize_user_row(self, row: Dict[str, Any], permissions: Optional[List[str]] = None) -> Dict[str, Any]:
        assigned_cats: List[str] = []
        raw_cats = row.get("assigned_categories_json")
        if raw_cats:
            try:
                parsed = json.loads(raw_cats)
                if isinstance(parsed, list):
                    assigned_cats = [str(c) for c in parsed if str(c).strip()]
            except Exception:
                assigned_cats = []

        return {
            "id": int(row["id"]),
            "email": row["email"],
            "full_name": row.get("full_name") or "",
            "company_name": row.get("company_name") or "",
            "job_title": row.get("job_title") or "",
            "bio": row.get("bio") or "",
            "role": row["role_name"],
            "role_display_name": row.get("role_display_name") or row["role_name"],
            "role_id": int(row["role_id"]),
            "is_active": bool(row["is_active"]),
            "is_email_verified": bool(row["is_email_verified"]),
            "email_verified_at": _iso_str(row.get("email_verified_at")),
            "assigned_scope": row.get("assigned_scope") or "all",
            "assigned_categories": assigned_cats,
            "can_manage_users": bool(row.get("can_manage_users", 1)),
            "failed_login_attempts": int(row.get("failed_login_attempts") or 0),
            "locked_until": _iso_str(row.get("locked_until")),
            "last_login_at": _iso_str(row.get("last_login_at")),
            "last_login_ip": row.get("last_login_ip") or "",
            "created_at": _iso_str(row.get("created_at")),
            "permissions": permissions if permissions is not None else [],
        }

    def get_role_by_name(self, role_name: str) -> Optional[Dict[str, Any]]:
        with self.repo._tx() as (cur, ph):
            cur.execute(f"SELECT id, name, display_name, description FROM roles WHERE name = {ph}", (role_name,))
            row = cur.fetchone()
            return dict(row) if row else None

    def get_role_permissions(self, role_id: int) -> List[str]:
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""SELECT p.code
                FROM role_permissions rp
                JOIN permissions p ON p.id = rp.permission_id
                WHERE rp.role_id = {ph}
                ORDER BY p.code""",
                (int(role_id),),
            )
            return [str(r["code"]) for r in cur.fetchall()]

    def get_user_raw_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        norm = normalize_email(email)
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""SELECT u.*, r.name AS role_name, r.display_name AS role_display_name
                FROM users u
                JOIN roles r ON r.id = u.role_id
                WHERE u.normalized_email = {ph}""",
                (norm,),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def get_user_by_id(self, user_id: int, include_permissions: bool = True) -> Optional[Dict[str, Any]]:
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""SELECT u.*, r.name AS role_name, r.display_name AS role_display_name
                FROM users u
                JOIN roles r ON r.id = u.role_id
                WHERE u.id = {ph}""",
                (int(user_id),),
            )
            row = cur.fetchone()
            if row is None:
                return None
            row_dict = dict(row)
        perms = self.get_role_permissions(int(row_dict["role_id"])) if include_permissions else []
        return self._serialize_user_row(row_dict, permissions=perms)

    def create_user(
        self,
        email: str,
        password_hash: str,
        full_name: str = "",
        role_name: str = "user",
        is_email_verified: bool = False,
        is_active: bool = True,
        assigned_scope: str = "all",
        assigned_categories: Optional[Iterable[str]] = None,
        can_manage_users: bool = True,
        created_by_user_id: Optional[int] = None,
        plan_name: str = "Free Explorer",
        plan_tier: str = "free",
    ) -> Dict[str, Any]:
        clean_email = (email or "").strip()
        norm = normalize_email(clean_email)
        role_row = self.get_role_by_name(role_name)
        if role_row is None:
            raise ValueError(f"Unknown role: {role_name}")

        now_str = fmt_dt(utc_now())
        verified_at = now_str if is_email_verified else None
        cats_json = json.dumps(list(assigned_categories)) if assigned_categories else None

        with self.repo._tx() as (cur, ph):
            cur.execute(f"SELECT id FROM users WHERE normalized_email = {ph}", (norm,))
            if cur.fetchone() is not None:
                raise ValueError("An account with this email already exists.")

            cur.execute(
                f"""INSERT INTO users (
                    email, normalized_email, password_hash, full_name, role_id,
                    is_active, is_email_verified, email_verified_at,
                    assigned_scope, assigned_categories_json, can_manage_users, created_by_user_id
                ) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})""",
                (
                    clean_email,
                    norm,
                    password_hash,
                    full_name.strip(),
                    int(role_row["id"]),
                    bool(is_active),
                    bool(is_email_verified),
                    verified_at,
                    assigned_scope,
                    cats_json,
                    bool(can_manage_users),
                    created_by_user_id,
                ),
            )
            user_id = int(cur.lastrowid)
            cur.execute(
                f"""INSERT INTO user_subscriptions (
                    user_id, plan_name, plan_tier, status, billing_cycle, price_inr, max_favourites, allowed_scale, max_ideas, allowed_section
                ) VALUES ({ph}, {ph}, {ph}, 'active', 'monthly', {ph}, {ph}, 'All', 0, 'all')""",
                (
                    user_id,
                    plan_name,
                    plan_tier,
                    0 if plan_tier == "free" else (999 if plan_tier == "pro" else 4999),
                    50 if plan_tier == "free" else (500 if plan_tier == "pro" else 5000),
                ),
            )

        user = self.get_user_by_id(user_id, include_permissions=True)
        assert user is not None
        return user

    def refresh_pending_unverified_user(
        self,
        user_id: int,
        password_hash: str,
        full_name: str,
    ) -> Dict[str, Any]:
        """Update an unverified pending User registration without creating duplicate rows."""
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""UPDATE users
                SET password_hash = {ph}, full_name = {ph}, updated_at = CURRENT_TIMESTAMP
                WHERE id = {ph} AND is_email_verified = FALSE""",
                (password_hash, full_name.strip(), int(user_id)),
            )
        user = self.get_user_by_id(user_id, include_permissions=True)
        assert user is not None
        return user

    def set_user_email_verified(self, user_id: int) -> None:
        now_str = fmt_dt(utc_now())
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""UPDATE users
                SET is_email_verified = TRUE,
                    email_verified_at = COALESCE(email_verified_at, {ph}),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = {ph}""",
                (now_str, int(user_id)),
            )

    def update_user_password(self, user_id: int, password_hash: str) -> None:
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""UPDATE users
                SET password_hash = {ph},
                    failed_login_attempts = 0,
                    locked_until = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = {ph}""",
                (password_hash, int(user_id)),
            )

    def update_user_profile(
        self,
        user_id: int,
        full_name: Optional[str] = None,
        company_name: Optional[str] = None,
        job_title: Optional[str] = None,
        bio: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        updates: Dict[str, Any] = {}
        if full_name is not None:
            updates["full_name"] = full_name.strip()[:150]
        if company_name is not None:
            updates["company_name"] = company_name.strip()[:180]
        if job_title is not None:
            updates["job_title"] = job_title.strip()[:120]
        if bio is not None:
            updates["bio"] = bio.strip()[:1000]
        if updates:
            with self.repo._tx() as (cur, ph):
                sets = ", ".join(f"{k} = {ph}" for k in updates)
                params = list(updates.values()) + [int(user_id)]
                cur.execute(
                    f"UPDATE users SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                    tuple(params),
                )
        return self.get_user_by_id(user_id, include_permissions=True)

    def record_failed_login(
        self,
        user_id: int,
        max_attempts: int = 5,
        lock_minutes: int = 15,
    ) -> Dict[str, Any]:
        now = utc_now()
        now_str = fmt_dt(now)
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"SELECT failed_login_attempts FROM users WHERE id = {ph}",
                (int(user_id),),
            )
            row = cur.fetchone()
            attempts = (int(row["failed_login_attempts"]) if row else 0) + 1
            locked_until = fmt_dt(now + timedelta(minutes=lock_minutes)) if attempts >= max_attempts else None
            cur.execute(
                f"""UPDATE users
                SET failed_login_attempts = {ph},
                    last_failed_login_at = {ph},
                    locked_until = {ph},
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = {ph}""",
                (attempts, now_str, locked_until, int(user_id)),
            )
        return {"failed_login_attempts": attempts, "locked_until": locked_until}

    def reset_login_success(self, user_id: int, ip_address: str = "") -> None:
        now_str = fmt_dt(utc_now())
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""UPDATE users
                SET failed_login_attempts = 0,
                    locked_until = NULL,
                    last_login_at = {ph},
                    last_login_ip = {ph},
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = {ph}""",
                (now_str, ip_address[:64], int(user_id)),
            )

    def _ensure_subscription_columns(self) -> None:
        """Idempotently ensure allowed_scale, max_ideas, allowed_section exist on user_subscriptions."""
        if self.repo.is_sqlite:
            with self.repo._tx() as (cur, _):
                cur.execute("PRAGMA table_info(user_subscriptions)")
                cols = {str(r[1]).lower() for r in cur.fetchall()}
                if "allowed_scale" not in cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_scale TEXT NOT NULL DEFAULT 'All'")
                if "max_ideas" not in cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN max_ideas INTEGER NOT NULL DEFAULT 0")
                if "allowed_section" not in cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_section TEXT NOT NULL DEFAULT 'all'")
                if "allowed_categories_json" not in cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_categories_json TEXT")
                if "allowed_subcategories_json" not in cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_subcategories_json TEXT")
        elif self.repo.is_postgres:
            with self.repo._tx() as (cur, _):
                cur.execute(
                    """SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'user_subscriptions'"""
                )
                sub_cols = {str(r.get("column_name") or "").lower() for r in cur.fetchall()}
                if "allowed_scale" not in sub_cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_scale VARCHAR(64) NOT NULL DEFAULT 'All'")
                if "max_ideas" not in sub_cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN max_ideas INT NOT NULL DEFAULT 0")
                if "allowed_section" not in sub_cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_section VARCHAR(32) NOT NULL DEFAULT 'all'")
                if "allowed_categories_json" not in sub_cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_categories_json TEXT NULL")
                if "allowed_subcategories_json" not in sub_cols:
                    cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_subcategories_json TEXT NULL")
        else:
            conn = self.repo._connect_mysql(include_db=True)
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS
                        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'user_subscriptions'"""
                    )
                    sub_cols = {str(r.get("COLUMN_NAME") or r.get("column_name") or "").lower() for r in cur.fetchall()}
                    if "allowed_scale" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_scale VARCHAR(64) NOT NULL DEFAULT 'All'")
                    if "max_ideas" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN max_ideas INT NOT NULL DEFAULT 0")
                    if "allowed_section" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_section VARCHAR(32) NOT NULL DEFAULT 'all'")
                    if "allowed_categories_json" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_categories_json LONGTEXT NULL")
                    if "allowed_subcategories_json" not in sub_cols:
                        cur.execute("ALTER TABLE user_subscriptions ADD COLUMN allowed_subcategories_json LONGTEXT NULL")
                conn.commit()
            finally:
                conn.close()

    def count_active_super_admins(self) -> int:
        with self.repo._tx() as (cur, _):
            cur.execute(
                """SELECT COUNT(*) AS c
                FROM users u
                JOIN roles r ON r.id = u.role_id
                WHERE r.name = 'super_admin' AND u.is_active = TRUE"""
            )
            return int(cur.fetchone()["c"])

    def list_users(
        self,
        role_filter: str = "All",
        search: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> Dict[str, Any]:
        clauses: List[str] = ["1=1"]
        params: List[Any] = []
        if role_filter and role_filter != "All":
            clauses.append("r.name = %s" if not self.repo.is_sqlite else "r.name = ?")
            params.append(role_filter)
        if search.strip():
            like_val = f"%{search.strip()}%"
            ph = "?" if self.repo.is_sqlite else "%s"
            clauses.append(f"(u.email LIKE {ph} OR u.full_name LIKE {ph} OR COALESCE(u.company_name, '') LIKE {ph})")
            params.extend([like_val, like_val, like_val])
        where_sql = " AND ".join(clauses)
        ph = "?" if self.repo.is_sqlite else "%s"

        with self.repo._tx() as (cur, _):
            cur.execute(
                f"SELECT COUNT(*) AS c FROM users u JOIN roles r ON r.id = u.role_id WHERE {where_sql}",
                tuple(params),
            )
            total = int(cur.fetchone()["c"])
            query_sql = f"""SELECT u.*, r.name AS role_name, r.display_name AS role_display_name,
                    s.plan_name, s.plan_tier, s.status AS subscription_status,
                    s.max_favourites AS subscription_max_favourites,
                    s.allowed_scale AS subscription_allowed_scale,
                    s.max_ideas AS subscription_max_ideas,
                    s.allowed_section AS subscription_allowed_section,
                    s.allowed_categories_json AS subscription_allowed_categories_json,
                    s.allowed_subcategories_json AS subscription_allowed_subcategories_json,
                    s.expires_at AS subscription_expires_at
                FROM users u
                JOIN roles r ON r.id = u.role_id
                LEFT JOIN user_subscriptions s ON s.user_id = u.id
                WHERE {where_sql}
                ORDER BY u.id DESC
                LIMIT {ph} OFFSET {ph}"""
            try:
                cur.execute(query_sql, tuple(params + [int(limit), int(offset)]))
                rows = cur.fetchall()
            except Exception as exc:
                if "Unknown column" in str(exc) or "no such column" in str(exc):
                    self._ensure_subscription_columns()
                    cur.execute(query_sql, tuple(params + [int(limit), int(offset)]))
                    rows = cur.fetchall()
                else:
                    raise
            items = []
            for r in rows:
                d = dict(r)
                item = self._serialize_user_row(d)
                item["subscription"] = {
                    "plan_name": d.get("plan_name") or "Free Explorer",
                    "plan_tier": d.get("plan_tier") or "free",
                    "status": d.get("subscription_status") or "active",
                    "max_favourites": int(d.get("subscription_max_favourites") or 50),
                    "allowed_scale": d.get("subscription_allowed_scale") or "All",
                    "max_ideas": int(d.get("subscription_max_ideas") or 0),
                    "allowed_section": (d.get("subscription_allowed_section") or "all").lower(),
                    "allowed_categories": _normalize_allowed_categories(d.get("subscription_allowed_categories_json")),
                    "allowed_subcategories": _normalize_allowed_subcategories(d.get("subscription_allowed_subcategories_json")),
                    "expires_at": _iso_str(d.get("subscription_expires_at")),
                }
                items.append(item)
        return {"total": total, "count": len(items), "users": items}

    def admin_update_user_account(
        self,
        target_user_id: int,
        updates: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        allowed = {"full_name", "company_name", "job_title", "is_active", "is_email_verified", "assigned_scope", "can_manage_users"}
        filtered: Dict[str, Any] = {}
        for k, v in updates.items():
            if k not in allowed or v is None:
                continue
            if k in {"is_active", "can_manage_users"}:
                filtered[k] = bool(v)
            elif k == "is_email_verified":
                verified_flag = bool(v)
                filtered[k] = verified_flag
                filtered["email_verified_at"] = fmt_dt(utc_now()) if verified_flag else None
            else:
                filtered[k] = str(v).strip()
        if "assigned_categories" in updates and updates["assigned_categories"] is not None:
            cats = updates["assigned_categories"]
            filtered["assigned_categories_json"] = json.dumps(list(cats)) if isinstance(cats, list) else str(cats)

        if "role" in updates and updates["role"]:
            role_row = self.get_role_by_name(str(updates["role"]))
            if role_row is None:
                raise ValueError(f"Unknown role: {updates['role']}")
            filtered["role_id"] = int(role_row["id"])

        if filtered:
            with self.repo._tx() as (cur, ph):
                sets = ", ".join(f"{k} = {ph}" for k in filtered)
                params = list(filtered.values()) + [int(target_user_id)]
                cur.execute(
                    f"UPDATE users SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                    tuple(params),
                )
        return self.get_user_by_id(target_user_id, include_permissions=True)

    # ------------------------------------------------------------------
    # Email OTP Persistence
    # ------------------------------------------------------------------
    def create_otp_challenge(
        self,
        email: str,
        purpose: str,
        otp_hash: str,
        otp_salt: str,
        expires_minutes: int = 5,
        max_attempts: int = 5,
        user_id: Optional[int] = None,
        ip_address: str = "",
        resend_count: int = 0,
    ) -> int:
        now = utc_now()
        exp = now + timedelta(minutes=expires_minutes)
        now_str = fmt_dt(now)
        norm = normalize_email(email)
        with self.repo._tx() as (cur, ph):
            # Invalidate any prior unused OTP challenges for this email & purpose
            cur.execute(
                f"""UPDATE email_otp_verification
                SET is_used = TRUE
                WHERE normalized_email = {ph} AND purpose = {ph} AND is_used = FALSE""",
                (norm, purpose),
            )
            cur.execute(
                f"""INSERT INTO email_otp_verification (
                    user_id, email, normalized_email, purpose, otp_hash, otp_salt,
                    attempts, max_attempts, resend_count, is_used, expires_at, last_sent_at, ip_address, created_at
                ) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, 0, {ph}, {ph}, FALSE, {ph}, {ph}, {ph}, {ph})""",
                (
                    user_id,
                    email.strip(),
                    norm,
                    purpose,
                    otp_hash,
                    otp_salt,
                    int(max_attempts),
                    int(resend_count),
                    fmt_dt(exp),
                    now_str,
                    ip_address[:64],
                    now_str,
                ),
            )
            return int(cur.lastrowid)

    def get_latest_otp(self, email: str, purpose: str, unused_only: bool = True) -> Optional[Dict[str, Any]]:
        norm = normalize_email(email)
        extra = "AND is_used = FALSE" if unused_only else ""
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""SELECT * FROM email_otp_verification
                WHERE normalized_email = {ph} AND purpose = {ph} {extra}
                ORDER BY id DESC LIMIT 1""",
                (norm, purpose),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def increment_otp_attempts(self, otp_id: int, invalidate: bool = False) -> int:
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""UPDATE email_otp_verification
                SET attempts = attempts + 1,
                    is_used = CASE WHEN {ph} OR (attempts + 1) >= max_attempts THEN TRUE ELSE is_used END
                WHERE id = {ph}""",
                (bool(invalidate), int(otp_id)),
            )
            cur.execute(f"SELECT attempts FROM email_otp_verification WHERE id = {ph}", (int(otp_id),))
            row = cur.fetchone()
            return int(row["attempts"]) if row else 0

    def mark_otp_used(self, otp_id: int, mark_verified: bool = True) -> None:
        now_str = fmt_dt(utc_now()) if mark_verified else None
        with self.repo._tx() as (cur, ph):
            if mark_verified:
                cur.execute(
                    f"""UPDATE email_otp_verification
                    SET is_used = TRUE, verified_at = {ph}
                    WHERE id = {ph}""",
                    (now_str, int(otp_id)),
                )
            else:
                cur.execute(
                    f"""UPDATE email_otp_verification
                    SET is_used = TRUE
                    WHERE id = {ph}""",
                    (int(otp_id),),
                )

    # ------------------------------------------------------------------
    # Sessions (Single Active Device per User)
    # ------------------------------------------------------------------
    def _expire_stale_sessions_in_tx(self, cur: Any, ph: str, user_id: int, now_dt: datetime) -> None:
        now_str = fmt_dt(now_dt)
        cur.execute(
            f"""SELECT id, expires_at FROM user_sessions
            WHERE user_id = {ph} AND revoked_at IS NULL AND COALESCE(session_status, 'Active') = 'Active'""",
            (int(user_id),),
        )
        expired_ids: List[int] = []
        for row in cur.fetchall() or []:
            d = dict(row)
            exp_dt = parse_dt(d.get("expires_at"))
            if exp_dt is None or exp_dt <= now_dt:
                expired_ids.append(int(d["id"]))
        for sid in expired_ids:
            cur.execute(
                f"""UPDATE user_sessions
                SET session_status = 'Inactive', revoked_at = {ph}, logout_at = {ph}
                WHERE id = {ph} AND revoked_at IS NULL""",
                (now_str, now_str, sid),
            )

    def get_active_session_for_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        self._ensure_session_columns_once()
        now = utc_now()
        with self._get_user_session_lock(user_id):
            with self.repo._tx() as (cur, ph):
                self._expire_stale_sessions_in_tx(cur, ph, int(user_id), now)
                cur.execute(
                    f"""SELECT id, user_id, device_type, browser_info, os_info, session_status,
                        ip_address, expires_at, last_seen_at, created_at
                    FROM user_sessions
                    WHERE user_id = {ph} AND revoked_at IS NULL AND COALESCE(session_status, 'Active') = 'Active'
                    ORDER BY id DESC LIMIT 1""",
                    (int(user_id),),
                )
                row = cur.fetchone()
                return dict(row) if row is not None else None

    def create_single_active_session(
        self,
        user_id: int,
        session_token_hash: str,
        ttl_hours: int = 24,
        ip_address: str = "",
        user_agent: str = "",
    ) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
        """Atomically create a session only if the user has no other active non-expired session."""
        self._ensure_session_columns_once()
        now = utc_now()
        exp = now + timedelta(hours=ttl_hours)
        device_type, browser_info, os_info = parse_device_metadata(user_agent)
        with self._get_user_session_lock(user_id):
            try:
                with self.repo._tx() as (cur, ph):
                    if self.repo.is_postgres:
                        try:
                            cur.execute(f"SELECT pg_advisory_xact_lock({ph})", (int(user_id),))
                            cur.fetchone()
                        except Exception:
                            pass
                        try:
                            cur.execute(f"SELECT id FROM users WHERE id = {ph} FOR UPDATE", (int(user_id),))
                            cur.fetchone()
                        except Exception:
                            pass
                    elif not self.repo.is_sqlite:
                        try:
                            cur.execute(f"SELECT id FROM users WHERE id = {ph} FOR UPDATE", (int(user_id),))
                            cur.fetchone()
                        except Exception:
                            pass
                    self._expire_stale_sessions_in_tx(cur, ph, int(user_id), now)
                    cur.execute(
                        f"""SELECT id, user_id, device_type, browser_info, os_info, session_status,
                            ip_address, expires_at, last_seen_at, created_at
                        FROM user_sessions
                        WHERE user_id = {ph} AND revoked_at IS NULL AND COALESCE(session_status, 'Active') = 'Active'
                        ORDER BY id DESC LIMIT 1""",
                        (int(user_id),),
                    )
                    existing = cur.fetchone()
                    if existing is not None:
                        return None, dict(existing)

                    cur.execute(
                        f"""INSERT INTO user_sessions (
                            user_id, session_token_hash, ip_address, user_agent,
                            device_type, browser_info, os_info, session_status, expires_at, last_seen_at
                        ) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})""",
                        (
                            int(user_id),
                            session_token_hash,
                            ip_address[:64],
                            user_agent[:512],
                            device_type,
                            browser_info,
                            os_info,
                            "Active",
                            fmt_dt(exp),
                            fmt_dt(now),
                        ),
                    )
                    return int(cur.lastrowid or 0), None
            except Exception as exc:
                msg = str(exc).lower()
                if "unique" in msg or "duplicate" in msg or "uq_user_sessions_one_active_per_user" in msg:
                    existing = self.get_active_session_for_user(int(user_id))
                    return None, existing
                raise

    def create_session(
        self,
        user_id: int,
        session_token_hash: str,
        ttl_hours: int = 24,
        ip_address: str = "",
        user_agent: str = "",
    ) -> int:
        now = utc_now()
        exp = now + timedelta(hours=ttl_hours)
        device_type, browser_info, os_info = parse_device_metadata(user_agent)
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""INSERT INTO user_sessions (
                    user_id, session_token_hash, ip_address, user_agent,
                    device_type, browser_info, os_info, session_status, expires_at, last_seen_at
                ) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})""",
                (
                    int(user_id),
                    session_token_hash,
                    ip_address[:64],
                    user_agent[:512],
                    device_type,
                    browser_info,
                    os_info,
                    "Active",
                    fmt_dt(exp),
                    fmt_dt(now),
                ),
            )
            return int(cur.lastrowid)

    def get_session_user(self, session_token_hash: str) -> Optional[Dict[str, Any]]:
        self._ensure_session_columns_once()
        now = utc_now()
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""SELECT s.id AS session_id, s.expires_at, s.revoked_at, s.session_status,
                    u.*, r.name AS role_name, r.display_name AS role_display_name
                FROM user_sessions s
                JOIN users u ON u.id = s.user_id
                JOIN roles r ON r.id = u.role_id
                WHERE s.session_token_hash = {ph}""",
                (session_token_hash,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            d = dict(row)
            if d.get("revoked_at") is not None or str(d.get("session_status") or "Active") != "Active":
                return None
            exp_dt = parse_dt(d.get("expires_at"))
            if exp_dt is None or exp_dt <= now:
                now_str = fmt_dt(now)
                cur.execute(
                    f"""UPDATE user_sessions
                    SET session_status = 'Inactive', revoked_at = {ph}, logout_at = {ph}
                    WHERE id = {ph} AND revoked_at IS NULL""",
                    (now_str, now_str, int(d["session_id"])),
                )
                return None
            if not bool(d.get("is_active")):
                return None
            cur.execute(
                f"UPDATE user_sessions SET last_seen_at = {ph} WHERE id = {ph}",
                (fmt_dt(now), int(d["session_id"])),
            )
        perms = self.get_role_permissions(int(d["role_id"]))
        user = self._serialize_user_row(d, permissions=perms)
        user["session_id"] = int(d["session_id"])
        return user

    def revoke_session(self, session_token_hash: str) -> bool:
        now_str = fmt_dt(utc_now())
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""UPDATE user_sessions
                SET revoked_at = {ph}, logout_at = {ph}, session_status = 'Inactive'
                WHERE session_token_hash = {ph} AND revoked_at IS NULL""",
                (now_str, now_str, session_token_hash),
            )
            return cur.rowcount > 0

    def revoke_all_user_sessions(self, user_id: int) -> int:
        now_str = fmt_dt(utc_now())
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""UPDATE user_sessions
                SET revoked_at = {ph}, logout_at = {ph}, session_status = 'Inactive'
                WHERE user_id = {ph} AND revoked_at IS NULL""",
                (now_str, now_str, int(user_id)),
            )
            return int(cur.rowcount)

    # ------------------------------------------------------------------
    # Activity Logs
    # ------------------------------------------------------------------
    def log_activity(
        self,
        action: str,
        status: str = "SUCCESS",
        user_id: Optional[int] = None,
        email: str = "",
        role_name: str = "",
        details: str = "",
        ip_address: str = "",
        user_agent: str = "",
    ) -> None:
        try:
            with self.repo._tx() as (cur, ph):
                cur.execute(
                    f"""INSERT INTO user_activity_logs (
                        user_id, email, role_name, action, status, details, ip_address, user_agent
                    ) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})""",
                    (
                        user_id,
                        (email or "")[:255] or None,
                        (role_name or "")[:50] or None,
                        action[:100],
                        status[:32],
                        details[:2000] if details else None,
                        (ip_address or "")[:64] or None,
                        (user_agent or "")[:512] or None,
                    ),
                )
        except Exception as exc:
            logger.warning("Failed to persist user_activity_logs entry (%s): %s", action, exc)

    def query_activity_logs(
        self,
        user_id: Optional[int] = None,
        email: str = "",
        action: str = "All",
        status: str = "All",
        limit: int = 100,
        offset: int = 0,
    ) -> Dict[str, Any]:
        clauses = ["1=1"]
        params: List[Any] = []
        ph = "?" if self.repo.is_sqlite else "%s"
        if user_id is not None:
            clauses.append(f"user_id = {ph}")
            params.append(int(user_id))
        if email.strip():
            clauses.append(f"email LIKE {ph}")
            params.append(f"%{email.strip()}%")
        if action and action != "All":
            clauses.append(f"action = {ph}")
            params.append(action)
        if status and status != "All":
            clauses.append(f"status = {ph}")
            params.append(status)
        where_sql = " AND ".join(clauses)

        with self.repo._tx() as (cur, _):
            cur.execute(f"SELECT COUNT(*) AS c FROM user_activity_logs WHERE {where_sql}", tuple(params))
            total = int(cur.fetchone()["c"])
            cur.execute(
                f"""SELECT id, user_id, email, role_name, action, status, details, ip_address, user_agent, created_at
                FROM user_activity_logs
                WHERE {where_sql}
                ORDER BY id DESC
                LIMIT {ph} OFFSET {ph}""",
                tuple(params + [int(limit), int(offset)]),
            )
            logs = []
            for r in cur.fetchall():
                d = dict(r)
                d["created_at"] = _iso_str(d.get("created_at"))
                logs.append(d)
        return {"total": total, "count": len(logs), "logs": logs}

    # ------------------------------------------------------------------
    # Favourites & Subscriptions
    # ------------------------------------------------------------------
    def list_favourites(self, user_id: int) -> List[Dict[str, Any]]:
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"""SELECT id, section, idea_id, business_name, category, subcategory, investment_required, created_at
                FROM user_favourites
                WHERE user_id = {ph}
                ORDER BY id DESC""",
                (int(user_id),),
            )
            items = []
            for r in cur.fetchall():
                d = dict(r)
                d["created_at"] = _iso_str(d.get("created_at"))
                items.append(d)
            return items

    def add_favourite(
        self,
        user_id: int,
        section: str,
        idea_id: int,
        business_name: str = "",
        category: str = "",
        subcategory: str = "",
        investment_required: str = "",
    ) -> Dict[str, Any]:
        sec = "international" if section in {"international", "out_of_india"} else "india"
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"SELECT id FROM user_favourites WHERE user_id = {ph} AND section = {ph} AND idea_id = {ph}",
                (int(user_id), sec, int(idea_id)),
            )
            existing = cur.fetchone()
            if existing is not None:
                return {"id": int(existing["id"]), "section": sec, "idea_id": int(idea_id), "already_saved": True}

            cur.execute(
                f"SELECT max_favourites FROM user_subscriptions WHERE user_id = {ph}",
                (int(user_id),),
            )
            sub_row = cur.fetchone()
            max_favs = int(sub_row["max_favourites"]) if sub_row else 50
            cur.execute(f"SELECT COUNT(*) AS c FROM user_favourites WHERE user_id = {ph}", (int(user_id),))
            cur_cnt = int(cur.fetchone()["c"])
            if cur_cnt >= max_favs:
                raise ValueError(f"Favourite limit ({max_favs}) reached for your current subscription plan.")

            cur.execute(
                f"""INSERT INTO user_favourites (
                    user_id, section, idea_id, business_name, category, subcategory, investment_required
                ) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})""",
                (
                    int(user_id),
                    sec,
                    int(idea_id),
                    business_name[:255],
                    category[:255],
                    subcategory[:255],
                    investment_required[:255] if investment_required else None,
                ),
            )
            return {"id": int(cur.lastrowid), "section": sec, "idea_id": int(idea_id), "already_saved": False}

    def remove_favourite(self, user_id: int, section: str, idea_id: int) -> bool:
        sec = "international" if section in {"international", "out_of_india"} else "india"
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"DELETE FROM user_favourites WHERE user_id = {ph} AND section = {ph} AND idea_id = {ph}",
                (int(user_id), sec, int(idea_id)),
            )
            return cur.rowcount > 0

    def get_subscription(self, user_id: int) -> Dict[str, Any]:
        with self.repo._tx() as (cur, ph):
            cur.execute(
                f"SELECT * FROM user_subscriptions WHERE user_id = {ph}",
                (int(user_id),),
            )
            row = cur.fetchone()
            if row is None:
                return {
                    "user_id": int(user_id),
                    "plan_name": "Free Explorer",
                    "plan_tier": "free",
                    "status": "active",
                    "billing_cycle": "monthly",
                    "price_inr": 0,
                    "max_favourites": 50,
                    "allowed_scale": "All",
                    "max_ideas": 0,
                    "allowed_section": "all",
                    "allowed_categories": [],
                    "allowed_subcategories": [],
                    "started_at": "",
                    "expires_at": "",
                    "notes": "",
                }
            d = dict(row)
            d["allowed_scale"] = d.get("allowed_scale") or "All"
            d["max_ideas"] = int(d.get("max_ideas") or 0)
            d["allowed_section"] = (d.get("allowed_section") or "all").strip().lower() or "all"
            d["allowed_categories"] = _normalize_allowed_categories(d.pop("allowed_categories_json", None))
            d["allowed_subcategories"] = _normalize_allowed_subcategories(d.pop("allowed_subcategories_json", None))
            d["started_at"] = _iso_str(d.get("started_at"))
            d["expires_at"] = _iso_str(d.get("expires_at"))
            d["updated_at"] = _iso_str(d.get("updated_at"))
            return d

    def upsert_subscription(
        self,
        user_id: int,
        plan_name: str,
        plan_tier: str,
        status: str,
        billing_cycle: str = "monthly",
        price_inr: int = 0,
        max_favourites: int = 50,
        allowed_scale: str = "All",
        max_ideas: int = 0,
        allowed_section: str = "all",
        allowed_categories: Optional[List[Any]] = None,
        allowed_subcategories: Optional[List[Any]] = None,
        expires_at: Optional[str] = None,
        notes: str = "",
        updated_by_user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        now_str = fmt_dt(utc_now())
        clean_scale = (allowed_scale or "All").strip() or "All"
        clean_max_ideas = max(0, int(max_ideas or 0))
        sec_raw = (allowed_section or "all").strip().lower()
        if sec_raw in {"india", "indian"}:
            clean_section = "indian"
        elif sec_raw in {"international", "global"}:
            clean_section = "international"
        else:
            clean_section = "all"
        clean_categories = _normalize_allowed_categories(allowed_categories) if allowed_categories is not None else None
        clean_subcategories = (
            _normalize_allowed_subcategories(allowed_subcategories) if allowed_subcategories is not None else None
        )
        try:
            with self.repo._tx() as (cur, ph):
                cur.execute(
                    f"SELECT id, allowed_categories_json, allowed_subcategories_json FROM user_subscriptions WHERE user_id = {ph}",
                    (int(user_id),),
                )
                existing = cur.fetchone()
                if existing is None:
                    cats_json = json.dumps(clean_categories or [], ensure_ascii=False)
                    subcats_json = json.dumps(clean_subcategories or [], ensure_ascii=False)
                    cur.execute(
                        f"""INSERT INTO user_subscriptions (
                            user_id, plan_name, plan_tier, status, billing_cycle, price_inr,
                            max_favourites, allowed_scale, max_ideas, allowed_section,
                            allowed_categories_json, allowed_subcategories_json,
                            started_at, expires_at, notes, updated_by_user_id
                        ) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})""",
                        (
                            int(user_id),
                            plan_name.strip(),
                            plan_tier.strip(),
                            status.strip(),
                            billing_cycle.strip(),
                            int(price_inr),
                            int(max_favourites),
                            clean_scale,
                            clean_max_ideas,
                            clean_section,
                            cats_json,
                            subcats_json,
                            now_str,
                            expires_at or None,
                            notes.strip() or None,
                            updated_by_user_id,
                        ),
                    )
                else:
                    ex_dict = dict(existing)
                    cats_json = (
                        json.dumps(clean_categories, ensure_ascii=False)
                        if clean_categories is not None
                        else ex_dict.get("allowed_categories_json")
                    )
                    subcats_json = (
                        json.dumps(clean_subcategories, ensure_ascii=False)
                        if clean_subcategories is not None
                        else ex_dict.get("allowed_subcategories_json")
                    )
                    cur.execute(
                        f"""UPDATE user_subscriptions
                        SET plan_name = {ph}, plan_tier = {ph}, status = {ph}, billing_cycle = {ph},
                            price_inr = {ph}, max_favourites = {ph}, allowed_scale = {ph}, max_ideas = {ph}, allowed_section = {ph},
                            allowed_categories_json = {ph}, allowed_subcategories_json = {ph},
                            expires_at = {ph}, notes = {ph}, updated_by_user_id = {ph}, updated_at = CURRENT_TIMESTAMP
                        WHERE user_id = {ph}""",
                        (
                            plan_name.strip(),
                            plan_tier.strip(),
                            status.strip(),
                            billing_cycle.strip(),
                            int(price_inr),
                            int(max_favourites),
                            clean_scale,
                            clean_max_ideas,
                            clean_section,
                            cats_json,
                            subcats_json,
                            expires_at or None,
                            notes.strip() or None,
                            updated_by_user_id,
                            int(user_id),
                        ),
                    )
        except Exception as exc:
            if "Unknown column" in str(exc) or "no such column" in str(exc):
                self._ensure_subscription_columns()
                return self.upsert_subscription(
                    user_id=user_id,
                    plan_name=plan_name,
                    plan_tier=plan_tier,
                    status=status,
                    billing_cycle=billing_cycle,
                    price_inr=price_inr,
                    max_favourites=max_favourites,
                    allowed_scale=allowed_scale,
                    max_ideas=max_ideas,
                    allowed_section=allowed_section,
                    allowed_categories=allowed_categories,
                    allowed_subcategories=allowed_subcategories,
                    expires_at=expires_at,
                    notes=notes,
                    updated_by_user_id=updated_by_user_id,
                )
            raise
        return self.get_subscription(user_id)

    # ------------------------------------------------------------------
    # Roles, Analytics & Settings
    # ------------------------------------------------------------------
    def get_roles_with_permissions(self) -> List[Dict[str, Any]]:
        with self.repo._tx() as (cur, ph):
            cur.execute("SELECT id, name, display_name, description FROM roles ORDER BY id")
            roles = [dict(r) for r in cur.fetchall()]
            for role in roles:
                cur.execute(
                    f"""SELECT p.code, p.name, p.category
                    FROM role_permissions rp
                    JOIN permissions p ON p.id = rp.permission_id
                    WHERE rp.role_id = {ph}
                    ORDER BY p.category, p.code""",
                    (int(role["id"]),),
                )
                role["permissions"] = [dict(p) for p in cur.fetchall()]
            return roles

    def get_super_admin_analytics(self) -> Dict[str, Any]:
        with self.repo._tx() as (cur, _):
            cur.execute(
                """SELECT r.name AS role_name, COUNT(*) AS cnt
                FROM users u JOIN roles r ON r.id = u.role_id
                GROUP BY r.name"""
            )
            by_role = {r["role_name"]: int(r["cnt"]) for r in cur.fetchall()}

            cur.execute("SELECT COUNT(*) AS c FROM users WHERE is_active = TRUE")
            active_users = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM users WHERE is_email_verified = TRUE")
            verified_users = int(cur.fetchone()["c"])

            now_str = fmt_dt(utc_now())
            ph = "?" if self.repo.is_sqlite else "%s"
            cur.execute(
                f"SELECT COUNT(*) AS c FROM user_sessions WHERE revoked_at IS NULL AND expires_at > {ph}",
                (now_str,),
            )
            active_sessions = int(cur.fetchone()["c"])

            cur.execute(
                "SELECT plan_tier, status, COUNT(*) AS cnt FROM user_subscriptions GROUP BY plan_tier, status"
            )
            subs = [dict(r) for r in cur.fetchall()]

            cur.execute(
                "SELECT COUNT(*) AS c FROM user_activity_logs WHERE status IN ('FAILED', 'BLOCKED')"
            )
            security_alerts = int(cur.fetchone()["c"])

        return {
            "total_users": sum(by_role.values()),
            "users_by_role": by_role,
            "active_users": active_users,
            "verified_users": verified_users,
            "active_sessions": active_sessions,
            "subscriptions_breakdown": subs,
            "security_alert_events": security_alerts,
        }

    def get_platform_settings(self) -> Dict[str, str]:
        with self.repo._tx() as (cur, _):
            cur.execute("SELECT setting_key, setting_value FROM api_settings")
            return {str(r["setting_key"]): str(r["setting_value"]) for r in cur.fetchall()}

    def update_platform_setting(self, key: str, value: str, description: str = "") -> None:
        with self.repo._tx() as (cur, ph):
            cur.execute(f"SELECT id FROM api_settings WHERE setting_key = {ph}", (key,))
            if cur.fetchone() is None:
                cur.execute(
                    f"INSERT INTO api_settings (setting_key, setting_value, description) VALUES ({ph}, {ph}, {ph})",
                    (key, value, description or None),
                )
            else:
                cur.execute(
                    f"UPDATE api_settings SET setting_value = {ph}, updated_at = CURRENT_TIMESTAMP WHERE setting_key = {ph}",
                    (value, key),
                )
