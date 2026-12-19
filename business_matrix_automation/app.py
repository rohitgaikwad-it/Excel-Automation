"""
Business Matrix Automation - Unified Entrypoint.

Run Streamlit UI:
    streamlit run app.py

Run Headless Automatic Watchdog Monitor:
    python app.py --watch


Run One-Shot Batch Research:
    python app.py --run-batch --max-records 25
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path


def _ensure_project_venv() -> None:
    """Re-exec with the project's venv Python if invoked from a global Python without project deps."""
    venv_py = Path(__file__).resolve().parent / "venv" / "Scripts" / "python.exe"
    if not venv_py.exists():
        return
    try:
        if Path(sys.executable).resolve() == venv_py.resolve():
            return
    except OSError:
        return
    try:
        import psycopg2  # noqa: F401
        return
    except ImportError:
        pass
    res = subprocess.run([str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]])
    raise SystemExit(res.returncode)


_ensure_project_venv()

from automation.batch_processor import BatchProcessor
from automation.task_manager import BackgroundTaskManager
from config.settings import get_settings, setup_logging
from database.connection import DatabaseManager


def _is_running_under_streamlit() -> bool:
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx

        return get_script_run_ctx() is not None
    except Exception:
        return False


def main_cli() -> int:
    parser = argparse.ArgumentParser(description="Business Matrix AI Research & Excel Automation")
    parser.add_argument("--workbook", type=str, default=None, help="Path to target Excel workbook (.xlsx)")
    parser.add_argument("--provider", type=str, choices=["gemini", "openai"], default=None)
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--max-records", type=int, default=None)
    parser.add_argument("--no-web-search", action="store_true", help="Disable live web search grounding")
    parser.add_argument("--init-db", action="store_true", help="Initialize MySQL database and tables")
    parser.add_argument("--run-batch", action="store_true", help="Process pending Excel rows in batches")
    parser.add_argument("--watch", action="store_true", help="Run Watchdog monitor continuously in automatic mode")

    # Outside India Business Ideas CLI flags
    parser.add_argument("--init-international-db", action="store_true", help="Initialize Outside India MySQL tables")
    parser.add_argument("--run-international", action="store_true", help="Run Outside India AI business research")
    parser.add_argument("--countries", nargs="+", default=["USA", "Germany", "Japan"], help="Target countries for Outside India research")
    parser.add_argument("--categories", nargs="+", default=["Auto-Discover"], help="Target categories for Outside India research")
    parser.add_argument("--count", type=int, default=3, help="Number of international ideas to research")
    parser.add_argument("--export-international", action="store_true", help="Export Outside India ideas to Excel (.xlsx)")
    parser.add_argument("--api", action="store_true", help="Run the Integrated Business Matrix REST API & Dynamic Website server")
    parser.add_argument("--init-integrated-db", action="store_true", help="Initialize & migrate integrated MySQL schema (sectors, categories, subcategories, logs, sync)")
    parser.add_argument("--discover-ideas", action="store_true", help="Run AI discovery to generate new India business ideas & taxonomy")
    parser.add_argument("--backup-db", action="store_true", help="Create a timestamped MySQL JSON backup in backup/db_backups")
    parser.add_argument("--create-super-admin", action="store_true", help="Securely create/rotate the initial Super Admin account")
    parser.add_argument("--admin-email", type=str, default=None, help="Super Admin email (used with --create-super-admin)")
    parser.add_argument("--admin-name", type=str, default="Platform Super Admin", help="Super Admin display name")
    parser.add_argument("--admin-password", type=str, default=None, help="Super Admin password (or omit to enter securely via prompt / SUPER_ADMIN_PASSWORD env)")
    parser.add_argument("--host", type=str, default=os.getenv("HOST", "127.0.0.1"), help="API server bind host")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")), help="API server port")

    args = parser.parse_args()
    logger = setup_logging()
    settings = get_settings()
    workbook_path = Path(args.workbook) if args.workbook else settings.default_excel_path

    if args.create_super_admin:
        import getpass

        from api.auth_service import AuthError, provision_super_admin
        from database.auth_db import AuthRepository
        from database.integrated_db import IntegratedMatrixRepository

        repo = IntegratedMatrixRepository()
        repo.init_integrated_schema(backfill_existing=False)
        auth_repo = AuthRepository(repo=repo)

        email = (args.admin_email or os.getenv("INITIAL_SUPER_ADMIN_EMAIL") or "").strip()
        if not email:
            email = input("Super Admin Email: ").strip()
        full_name = (args.admin_name or os.getenv("INITIAL_SUPER_ADMIN_NAME") or "Platform Super Admin").strip()
        password = args.admin_password or os.getenv("INITIAL_SUPER_ADMIN_PASSWORD") or ""
        if not password:
            pw1 = getpass.getpass("Super Admin Password (min 8 chars, upper, lower, digit, special): ")
            pw2 = getpass.getpass("Confirm Super Admin Password: ")
            if pw1 != pw2:
                logger.error("Passwords do not match.")
                return 1
            password = pw1
        try:
            user = provision_super_admin(auth_repo=auth_repo, email=email, password=password, full_name=full_name)
            logger.info("Super Admin ready: id=%s email=%s role=%s", user["id"], user["email"], user["role"])
            return 0
        except AuthError as exc:
            logger.error("Super Admin setup failed: %s", exc.message)
            return 1

    if args.init_integrated_db or args.discover_ideas or args.backup_db:
        from automation.india_discovery_processor import IndiaDiscoveryProcessor
        from database.integrated_db import IntegratedMatrixRepository

        repo = IntegratedMatrixRepository()
        repo.init_integrated_schema(backfill_existing=True)
        if args.init_integrated_db:
            logger.info("Integrated MySQL schema & taxonomy backfill completed successfully.")
        if args.discover_ideas:
            proc = IndiaDiscoveryProcessor(
                repo=repo,
                provider=args.provider,
                model=args.model,
                enable_web_search=not args.no_web_search,
            )
            prog = proc.run_discovery(categories=args.categories, total_ideas=args.count)
            logger.info(
                "AI discovery finished (%s): %d approved, %d pending, %d new category(ies), %d new subcategory(ies).",
                prog.state,
                prog.succeeded_count,
                prog.pending_approval_count,
                prog.new_categories_count,
                prog.new_subcategories_count,
            )
        if args.backup_db:
            binfo = repo.create_database_backup()
            logger.info("Database backup created: %s (%d bytes)", binfo["backup_file"], binfo["size_bytes"])
        if not args.api:
            return 0

    if args.init_international_db or args.run_international or args.export_international or args.api:
        from automation.international_processor import InternationalAutomationProcessor
        from database.international_db import InternationalDatabaseManager
        from excel.international_excel import InternationalExcelExporter

        intl_db = InternationalDatabaseManager()
        intl_db.init_database()
        if args.init_international_db:
            logger.info("Outside India MySQL schema and shared taxonomy initialized successfully.")

        if args.run_international:
            processor = InternationalAutomationProcessor(
                db_manager=intl_db,
                provider=args.provider,
                model=args.model,
                enable_web_search=not args.no_web_search,
            )
            progress = processor.run_research(
                countries=args.countries,
                categories=args.categories,
                total_ideas=args.count,
            )
            logger.info(
                "Outside India research finished (%s): %d saved, %d duplicate(s), %d failed.",
                progress.state,
                progress.succeeded_count,
                progress.duplicate_count,
                progress.failed_count,
            )
            if progress.failed_count > 0 and progress.succeeded_count == 0:
                return 1

        if args.export_international:
            out_path = InternationalExcelExporter(intl_db).export_to_file()
            logger.info("Exported Outside India workbook to %s", out_path)

        if args.api:
            import uvicorn

            from api.international_api import create_international_api_app

            api_app = create_international_api_app(db_manager=intl_db)
            logger.info("Starting Business Matrix Outside India API & Web Portal at http://%s:%d", args.host, args.port)
            uvicorn.run(
                api_app,
                host=args.host,
                port=args.port,
                proxy_headers=True,
                forwarded_allow_ips="*",
            )
        return 0

    db = DatabaseManager()
    if args.init_db:
        db.init_database()
        logger.info("Database initialized successfully.")
        if not (args.run_batch or args.watch):
            return 0

    if args.run_batch:
        try:
            db.init_database()
        except Exception as exc:
            logger.warning("Proceeding without MySQL persistence (%s)", exc)
            db = None  # type: ignore[assignment]

        processor = BatchProcessor(
            workbook_path=workbook_path,
            db_manager=db,
            provider=args.provider,
            model=args.model,
            batch_size=args.batch_size,
            enable_web_search=not args.no_web_search,
        )
        progress = processor.process_tasks(max_records=args.max_records)
        logger.info(
            "Batch finished (%s): %d succeeded, %d failed, %d skipped.",
            progress.state,
            progress.succeeded_count,
            progress.failed_count,
            progress.skipped_count,
        )
        return 0 if progress.failed_count == 0 else 1

    if args.watch:
        try:
            db.init_database()
        except Exception as exc:
            logger.warning("Proceeding in Watchdog mode without MySQL (%s)", exc)
            db = None  # type: ignore[assignment]

        manager = BackgroundTaskManager(db_manager=db)
        manager.start_monitor(
            workbook_path=workbook_path,
            mode="automatic",
            provider=args.provider,
            model=args.model,
            batch_size=args.batch_size,
            enable_web_search=not args.no_web_search,
        )
        logger.info("Watchdog active on %s. Press Ctrl+C to stop.", workbook_path)
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            logger.info("Stopping Watchdog monitor...")
            manager.stop_batch()
            manager.stop_monitor()
        return 0

    parser.print_help()
    return 0


if _is_running_under_streamlit():
    from dashboard.dashboard import run_streamlit_app

    run_streamlit_app()
elif __name__ == "__main__":
    sys.exit(main_cli())
