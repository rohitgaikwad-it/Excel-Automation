"""Professional Streamlit Dashboard for Business Matrix Automation (Indian & Outside India Sections)."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import plotly.express as px
import streamlit as st

from automation.task_manager import BackgroundTaskManager
from config.settings import (
    BASE_DIR,
    EXCEL_COLUMNS,
    get_settings,
    mask_secret,
    reload_settings,
    setup_logging,
)
from database.connection import DatabaseManager
from excel.excel_reader import ExcelReader
from excel.excel_updater import ExcelUpdater, is_excel_lock_present, is_workbook_writable

OUTSIDE_INDIA_DEFAULT_EXCEL = Path(
    os.getenv("INTERNATIONAL_EXCEL_PATH", str(BASE_DIR.parent / "OutOff_India_Business_Ideas.xlsx"))
)


@dataclass(frozen=True)
class SectionSpec:
    """Configuration binding a UI platform section to its own MySQL tables and Excel workflow."""

    key: str
    title: str
    table_prefix: str
    default_workbook: Path
    default_export: Path
    checkpoint_path: Path


def _get_section_spec(section_name: str) -> SectionSpec:
    settings = get_settings()
    if section_name == "Outside India Business Ideas":
        wb = (
            OUTSIDE_INDIA_DEFAULT_EXCEL
            if OUTSIDE_INDIA_DEFAULT_EXCEL.exists()
            else (settings.input_dir / "outside_india_business_ideas.xlsx")
        )
        return SectionSpec(
            key="outside_india",
            title="Outside India Business Ideas",
            table_prefix="outside_india_",
            default_workbook=wb,
            default_export=settings.output_dir / "completed_outside_india_business_ideas.xlsx",
            checkpoint_path=settings.log_dir / "outside_india_checkpoint.json",
        )

    wb = (
        settings.default_excel_path
        if settings.default_excel_path.exists()
        else (settings.input_dir / "business_ideas.xlsx")
    )
    return SectionSpec(
        key="indian",
        title="Indian Business Ideas",
        table_prefix="",
        default_workbook=wb,
        default_export=settings.default_output_path,
        checkpoint_path=settings.log_dir / "checkpoint.json",
    )


@st.cache_resource
def get_db_manager(table_prefix: str = "") -> DatabaseManager:
    settings = get_settings()
    db = DatabaseManager(database_uri=settings.sqlalchemy_database_uri, table_prefix=table_prefix)
    if table_prefix:
        try:
            db.init_database()
        except Exception:
            pass
    return db


@st.cache_resource
def get_task_manager(table_prefix: str = "", checkpoint_path_str: str = "") -> BackgroundTaskManager:
    cp = Path(checkpoint_path_str) if checkpoint_path_str else None
    return BackgroundTaskManager(db_manager=get_db_manager(table_prefix=table_prefix), checkpoint_path=cp)


@st.cache_data(show_spinner=False)
def _get_excel_summary_cached(path_str: str, mtime_ns: int, file_size: int) -> Dict[str, int]:
    """Cache workbook summary by (path, mtime, size) so 181k-row workbooks load instantaneously."""
    _ = (mtime_ns, file_size)
    return ExcelReader(path_str).get_workbook_summary()


def _state_key(spec: SectionSpec, name: str) -> str:
    return f"{spec.key}_{name}"


def _ensure_session_defaults(spec: SectionSpec) -> None:
    settings = get_settings()
    wb_key = _state_key(spec, "active_workbook_path")
    prov_key = _state_key(spec, "selected_provider")
    model_key = _state_key(spec, "selected_model")
    batch_key = _state_key(spec, "batch_size")
    web_key = _state_key(spec, "enable_web_search")
    rpm_key = _state_key(spec, "rate_limit_rpm")

    if wb_key not in st.session_state:
        st.session_state[wb_key] = str(spec.default_workbook)
    if prov_key not in st.session_state:
        st.session_state[prov_key] = settings.default_ai_provider
    if model_key not in st.session_state:
        st.session_state[model_key] = (
            settings.gemini_model if st.session_state[prov_key] == "gemini" else settings.openai_model
        )
    if batch_key not in st.session_state:
        st.session_state[batch_key] = settings.batch_size
    if web_key not in st.session_state:
        st.session_state[web_key] = True
    if rpm_key not in st.session_state:
        st.session_state[rpm_key] = settings.api_rate_limit_rpm


def _get_combined_kpis(db: DatabaseManager, workbook_path: Path) -> tuple[Dict[str, Any], bool]:
    """Combine MySQL KPIs (if connected) with live Excel workbook metrics."""
    db_ok, _ = db.test_connection()
    excel_summary = {
        "total_rows": 0,
        "completed_rows": 0,
        "pending_rows": 0,
        "total_categories": 0,
        "total_subcategories": 0,
    }
    if workbook_path.exists():
        try:
            stat = workbook_path.stat()
            excel_summary = _get_excel_summary_cached(str(workbook_path), stat.st_mtime_ns, stat.st_size)
        except Exception:
            pass

    if db_ok:
        try:
            db_kpis = db.get_kpis()
            total_ideas = max(db_kpis["total_ideas"], excel_summary["total_rows"])
            completed = max(db_kpis["completed_research"], excel_summary["completed_rows"])
            pending = max(db_kpis["pending_research"], excel_summary["pending_rows"])
            progress = round((completed / total_ideas) * 100.0, 2) if total_ideas > 0 else 0.0
            return (
                {
                    "total_ideas": total_ideas,
                    "completed_research": completed,
                    "pending_research": pending,
                    "failed_research": db_kpis["failed_research"],
                    "verified_records": db_kpis["verified_records"],
                    "total_categories": max(db_kpis["total_categories"], excel_summary["total_categories"]),
                    "total_subcategories": max(db_kpis["total_subcategories"], excel_summary["total_subcategories"]),
                    "processing_progress": progress,
                },
                True,
            )
        except Exception:
            pass

    total_rows = excel_summary["total_rows"]
    completed_rows = excel_summary["completed_rows"]
    progress = round((completed_rows / total_rows) * 100.0, 2) if total_rows > 0 else 0.0
    return (
        {
            "total_ideas": total_rows,
            "completed_research": completed_rows,
            "pending_research": excel_summary["pending_rows"],
            "failed_research": 0,
            "verified_records": completed_rows,
            "total_categories": excel_summary["total_categories"],
            "total_subcategories": excel_summary["total_subcategories"],
            "processing_progress": progress,
        },
        False,
    )


def _render_dashboard_page(spec: SectionSpec, db: DatabaseManager, workbook_path: Path) -> None:
    st.header(f"{spec.title} — Command Dashboard")
    st.caption(f"MySQL Table: `{db.tbl_ideas}` | Active Workbook: `{workbook_path.name}`")
    kpis, db_ok = _get_combined_kpis(db, workbook_path)

    if not db_ok:
        st.warning(
            "MySQL database `business_matrix` is not initialized or unreachable. "
            "Showing live Excel metrics. Go to **API Settings** to test & initialize MySQL."
        )

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Business Ideas", f"{kpis['total_ideas']:,}")
    c2.metric("Completed Research", f"{kpis['completed_research']:,}")
    c3.metric("Pending Research", f"{kpis['pending_research']:,}")
    c4.metric("Failed Research", f"{kpis['failed_research']:,}")

    c5, c6, c7, c8 = st.columns(4)
    c5.metric("Verified Records", f"{kpis['verified_records']:,}")
    c6.metric("Total Categories", f"{kpis['total_categories']:,}")
    c7.metric("Total Subcategories", f"{kpis['total_subcategories']:,}")
    c8.metric("Processing Progress", f"{kpis['processing_progress']}%")

    st.progress(min(1.0, max(0.0, kpis["processing_progress"] / 100.0)))

    col_left, col_right = st.columns(2)
    with col_left:
        status_df = pd.DataFrame(
            {
                "Status": ["Completed", "Pending", "Failed"],
                "Count": [
                    kpis["completed_research"],
                    kpis["pending_research"],
                    kpis["failed_research"],
                ],
            }
        )
        fig = px.bar(
            status_df,
            x="Status",
            y="Count",
            color="Status",
            title="Research Pipeline Status",
            color_discrete_map={"Completed": "#2E7D32", "Pending": "#F9A825", "Failed": "#C62828"},
        )
        st.plotly_chart(fig, use_container_width=True)

    with col_right:
        if workbook_path.exists():
            try:
                df = ExcelReader(workbook_path).read_dataframe(max_rows=5000)
                if not df.empty and "Category" in df.columns:
                    cat_counts = (
                        df[df["Category"].str.strip() != ""]
                        .groupby("Category")
                        .size()
                        .reset_index(name="Ideas")
                        .sort_values("Ideas", ascending=False)
                        .head(10)
                    )
                    fig2 = px.pie(cat_counts, names="Category", values="Ideas", title="Top Categories in Workbook")
                    st.plotly_chart(fig2, use_container_width=True)
            except Exception as exc:
                st.info(f"Chart preview unavailable: {exc}")


def _render_excel_upload_page(spec: SectionSpec, db: DatabaseManager, workbook_path: Path) -> None:
    st.header(f"{spec.title} — Excel Upload & Workbook Selection")
    settings = get_settings()
    wb_key = _state_key(spec, "active_workbook_path")

    st.subheader("Active Workbook")
    new_path = st.text_input("Workbook Path (.xlsx)", value=str(workbook_path), key=_state_key(spec, "wb_input"))
    if st.button("Set Active Workbook", key=_state_key(spec, "set_wb_btn")):
        candidate = Path(new_path.strip())
        if candidate.exists() and candidate.suffix.lower() == ".xlsx":
            st.session_state[wb_key] = str(candidate)
            st.success(f"Active workbook set to: {candidate}")
        else:
            st.error("File does not exist or is not an .xlsx file.")

    st.divider()
    st.subheader("Upload New Excel Workbook")
    uploaded = st.file_uploader(
        "Upload Business Ideas Workbook (.xlsx)",
        type=["xlsx"],
        key=_state_key(spec, "uploader"),
    )
    if uploaded is not None:
        dest_path = settings.input_dir / uploaded.name
        dest_path.write_bytes(uploaded.getbuffer())
        st.session_state[wb_key] = str(dest_path)
        st.success(f"Saved uploaded workbook to {dest_path} and set as active.")

    active_path = Path(st.session_state[wb_key])
    if active_path.exists():
        st.divider()
        st.subheader("Workbook Schema & Row Validation")
        try:
            reader = ExcelReader(active_path)
            is_valid, raw_headers, _map, missing = reader.inspect_headers()
            if is_valid:
                st.success(f"Valid Business Matrix structure ({len(raw_headers)} columns detected).")
            else:
                st.error(f"Missing required columns: {missing}")

            stat = active_path.stat()
            summary = _get_excel_summary_cached(str(active_path), stat.st_mtime_ns, stat.st_size)
            col1, col2, col3 = st.columns(3)
            col1.metric("Valid Business Rows", f"{summary['total_rows']:,}")
            col2.metric("Already Completed", f"{summary['completed_rows']:,}")
            col3.metric("Pending Research", f"{summary['pending_rows']:,}")

            if is_excel_lock_present(active_path):
                st.warning(
                    "Microsoft Excel lock file (~$) detected! Close the workbook in Excel before writing updates."
                )

            if st.button(
                f"Sync Pre-Existing Completed Excel Rows to MySQL (`{db.tbl_ideas}`)",
                key=_state_key(spec, "sync_btn"),
            ):
                db_ok, msg = db.test_connection()
                if not db_ok:
                    st.error(msg)
                else:
                    with st.spinner(f"Syncing completed rows from `{active_path.name}` into `{db.tbl_ideas}`..."):
                        completed_tasks = reader.get_completed_rows()
                        count = db.sync_existing_excel_completed_rows(str(active_path), completed_tasks)
                    st.success(f"Synced {count:,} completed record(s) from Excel into `{db.tbl_ideas}`.")

            st.subheader("Preview (First 50 Rows)")
            preview_df = reader.read_dataframe(max_rows=50)
            st.dataframe(preview_df, use_container_width=True)
        except Exception as exc:
            st.error(f"Failed to read workbook: {exc}")

    st.divider()
    st.subheader(f"Bulk Excel / CSV Upload & Direct MySQL Sync ({spec.title})")
    st.caption(
        "Upload `.xlsx` or `.csv` files directly into "
        + ("`indian_business_ideas` (`business_ideas`)" if spec.key == "indian" else "`international_business_ideas`")
        + " with column validation, cleaning, duplicate detection, and failed-record reporting."
    )
    bulk_file = st.file_uploader(
        f"Upload {spec.title} Excel or CSV (.xlsx, .csv)",
        type=["xlsx", "xlsm", "csv"],
        key=_state_key(spec, "bulk_csv_xlsx_uploader"),
    )
    if bulk_file is not None:
        from database.integrated_db import IntegratedMatrixRepository
        from database.international_db import InternationalDatabaseManager
        from excel.two_section_uploader import IndianExcelUploadService, InternationalExcelUploadService

        repo = IntegratedMatrixRepository()
        if spec.key == "indian":
            uploader_svc: Any = IndianExcelUploadService(repo=repo)
        else:
            intl_db = InternationalDatabaseManager()
            intl_db.init_database()
            uploader_svc = InternationalExcelUploadService(intl_db=intl_db, repo=repo)

        file_bytes = bulk_file.getvalue()
        col_v, col_u = st.columns(2)
        if col_v.button("Validate Data (Dry Run)", key=_state_key(spec, "bulk_validate_btn")):
            try:
                vres = uploader_svc.validate_upload(file_bytes, bulk_file.name)
                st.info(
                    f"Validation passed headers: Total={vres['total_rows']:,} | "
                    f"Valid={vres['valid_count']:,} | Duplicates={vres['duplicate_count']:,} | Failed={vres['failed_count']:,}"
                )
                if vres.get("valid_sample"):
                    st.write("Sample Valid Records:")
                    st.dataframe(pd.DataFrame(vres["valid_sample"]), use_container_width=True)
                if vres.get("failed_records"):
                    st.error("Failed Records Detected:")
                    st.dataframe(pd.DataFrame(vres["failed_records"]), use_container_width=True)
            except Exception as exc:
                st.error(f"Validation failed: {exc}")

        if col_u.button("Process & Upload to MySQL", type="primary", key=_state_key(spec, "bulk_upload_btn")):
            pbar = st.progress(0.25, text="Reading & validating Excel/CSV...")
            try:
                ures = uploader_svc.process_upload(file_bytes, bulk_file.name)
                pbar.progress(1.0, text="Database transaction committed!")
                st.success(
                    f"Processed {ures['total_rows']:,} rows: {ures['inserted_count']:,} inserted, "
                    f"{ures['duplicate_count']:,} duplicates, {ures['failed_count']:,} failed."
                )
                if ures.get("succeeded_records"):
                    st.write("Successful Records (Sample):")
                    st.dataframe(pd.DataFrame(ures["succeeded_records"]), use_container_width=True)
                if ures.get("failed_records"):
                    st.warning("Failed Records:")
                    st.dataframe(pd.DataFrame(ures["failed_records"]), use_container_width=True)
            except Exception as exc:
                pbar.empty()
                st.error(f"Upload failed: {exc}")

    # Export Processed Excel + Upload History (on-demand export to keep large 180k+ tables fast)
    st.divider()
    try:
        from database.integrated_db import IntegratedMatrixRepository
        from database.international_db import InternationalDatabaseManager
        from excel.international_excel import InternationalExcelExporter
        from excel.two_section_uploader import IndianExcelUploadService

        repo = IntegratedMatrixRepository()
        if spec.key == "indian":
            if st.button("Prepare Processed Indian Excel (.xlsx)", key=_state_key(spec, "prep_exp_ind")):
                st.session_state[_state_key(spec, "exp_ind_bytes")] = IndianExcelUploadService(repo=repo).export_to_bytes()
            if _state_key(spec, "exp_ind_bytes") in st.session_state:
                st.download_button(
                    "Download Processed Indian Excel (.xlsx)",
                    data=st.session_state[_state_key(spec, "exp_ind_bytes")],
                    file_name="indian_business_ideas_export.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key=_state_key(spec, "bulk_export_ind"),
                )
        else:
            if st.button("Prepare Processed Outside India Excel (.xlsx)", key=_state_key(spec, "prep_exp_intl")):
                intl_db = InternationalDatabaseManager()
                st.session_state[_state_key(spec, "exp_intl_bytes")] = InternationalExcelExporter(intl_db).export_to_bytes()
            if _state_key(spec, "exp_intl_bytes") in st.session_state:
                st.download_button(
                    "Download Processed Outside India Excel (.xlsx)",
                    data=st.session_state[_state_key(spec, "exp_intl_bytes")],
                    file_name="outside_india_business_ideas.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key=_state_key(spec, "bulk_export_intl"),
                )

        hist_sec = "indian" if spec.key == "indian" else "international"
        hist = repo.query_upload_history(section=hist_sec, limit=15)
        if hist:
            st.subheader(f"Recent {spec.title} Upload History")
            st.dataframe(
                pd.DataFrame(hist)[["id", "filename", "file_type", "total_rows", "inserted_count", "duplicate_count", "failed_count", "status", "created_at"]],
                use_container_width=True,
            )
    except Exception:
        pass


def _render_excel_monitoring_page(
    spec: SectionSpec,
    task_manager: BackgroundTaskManager,
    workbook_path: Path,
) -> None:
    st.header(f"{spec.title} — Automatic Excel Monitoring (Watchdog)")
    st.write(f"**Monitored Workbook:** `{workbook_path}`")

    if is_excel_lock_present(workbook_path):
        st.warning("Excel lock file (~$) is present. Save and close Excel to allow automatic write-back.")

    mode = st.radio(
        "Monitoring Mode",
        options=["automatic", "manual"],
        format_func=lambda x: "Automatic (Detect + Auto-Run AI Research)" if x == "automatic" else "Manual (Detect Only)",
        horizontal=True,
        key=_state_key(spec, "mon_mode"),
    )

    c1, c2, c3, c4, c5 = st.columns(5)
    if c1.button("Start Monitor", type="primary", key=_state_key(spec, "mon_start")):
        task_manager.start_monitor(
            workbook_path=workbook_path,
            mode=mode,
            provider=st.session_state[_state_key(spec, "selected_provider")],
            model=st.session_state[_state_key(spec, "selected_model")],
            batch_size=st.session_state[_state_key(spec, "batch_size")],
            enable_web_search=st.session_state[_state_key(spec, "enable_web_search")],
        )
        st.success(f"Monitor started in {mode} mode.")
    if c2.button("Pause Monitor", key=_state_key(spec, "mon_pause")):
        task_manager.pause_monitor()
    if c3.button("Resume Monitor", key=_state_key(spec, "mon_resume")):
        task_manager.resume_monitor()
    if c4.button("Stop Monitor", key=_state_key(spec, "mon_stop")):
        task_manager.stop_monitor()
    if c5.button("Scan Now", key=_state_key(spec, "mon_scan")):
        tasks = ExcelReader(workbook_path).get_pending_rows() if workbook_path.exists() else []
        st.info(f"Found {len(tasks)} pending row(s) requiring AI research.")

    status = task_manager.get_monitor_status()
    if status is not None:
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("Monitor State", "Paused" if status.is_paused else ("Running" if status.is_running else "Stopped"))
        s2.metric("Mode", status.mode.title())
        s3.metric("Pending Rows", status.pending_detected)
        s4.metric("Processed Cache", status.processed_fingerprints_count)
        st.caption(f"Last Scan: {status.last_scan_at or 'N/A'} | Last Event: {status.last_event_at or 'N/A'}")
        if status.recent_events:
            st.subheader("Recent Watchdog Events")
            st.code("\n".join(status.recent_events[:20]), language="text")
    else:
        st.info("Watchdog monitor is currently stopped. Click **Start Monitor** to begin watching the workbook.")


def _render_ai_research_page(
    spec: SectionSpec,
    task_manager: BackgroundTaskManager,
    workbook_path: Path,
) -> None:
    st.header(f"{spec.title} — AI Business Research & Batch Execution")
    settings = get_settings()

    prov_key = _state_key(spec, "selected_provider")
    model_key = _state_key(spec, "selected_model")
    batch_key = _state_key(spec, "batch_size")
    web_key = _state_key(spec, "enable_web_search")
    rpm_key = _state_key(spec, "rate_limit_rpm")

    col1, col2, col3 = st.columns(3)
    provider = col1.selectbox(
        "AI Provider",
        options=["gemini", "openai"],
        index=0 if st.session_state[prov_key] == "gemini" else 1,
        key=_state_key(spec, "ai_prov_sel"),
    )
    default_model = settings.gemini_model if provider == "gemini" else settings.openai_model
    model_name = col2.text_input("Model Name", value=default_model, key=_state_key(spec, "ai_model_in"))
    batch_size = col3.selectbox(
        "Batch Size (for 200k scale)",
        options=[10, 25, 50, 100],
        index=1,
        key=_state_key(spec, "ai_batch_sel"),
    )

    c4, c5 = st.columns(2)
    max_records = c4.number_input(
        "Max Pending Rows This Run (0 = All)",
        min_value=0,
        max_value=200000,
        value=25,
        key=_state_key(spec, "ai_max_rec"),
    )
    enable_web = c5.checkbox(
        "Enable Live Web Research Grounding",
        value=st.session_state[web_key],
        key=_state_key(spec, "ai_web_chk"),
    )

    st.session_state[prov_key] = provider
    st.session_state[model_key] = model_name
    st.session_state[batch_key] = int(batch_size)
    st.session_state[web_key] = enable_web

    key_configured = bool(settings.gemini_api_key) if provider == "gemini" else bool(settings.openai_api_key)
    if not key_configured:
        st.error(
            f"{provider.upper()} API key is not configured in `.env`. "
            "Add your key in `.env` and restart or reload settings in **API Settings**."
        )
    elif provider == "openai" and not settings.openai_api_key.startswith("sk-"):
        st.error(
            "Your `OPENAI_API_KEY` in `.env` does not look like an OpenAI key (OpenAI keys start with `sk-`). "
            "Switch **AI Provider** back to **`gemini`**, or paste a real OpenAI `sk-...` key in `.env`."
        )
        key_configured = False

    pending_preview: List[Any] = []
    if workbook_path.exists():
        try:
            pending_preview = ExcelReader(workbook_path).get_pending_rows(limit=100)
        except Exception as exc:
            st.error(f"Error reading pending rows: {exc}")

    st.subheader(f"Pending Rows Detected (showing up to 100): {len(pending_preview)}")
    if pending_preview:
        preview_df = pd.DataFrame(
            [
                {
                    "Row #": t.row_number,
                    "Sr.No": t.sr_no,
                    "Category": t.category,
                    "Subcategory": t.subcategory,
                    "Empty Columns": len(t.empty_json_keys),
                }
                for t in pending_preview
            ]
        )
        st.dataframe(preview_df, use_container_width=True)

    workbook_locked = workbook_path.exists() and not is_workbook_writable(workbook_path)
    if workbook_locked:
        st.error(
            f"Workbook `{workbook_path}` is currently locked by Microsoft Excel (`~$` lock). "
            "Close Excel (or end any background EXCEL.EXE in Task Manager), OR switch workbook in **2. Excel Upload**."
        )

    confirm_bulk = st.checkbox(
        "I confirm modifying empty cells in the Excel workbook (a backup will be created automatically before saving).",
        key=_state_key(spec, "confirm_bulk"),
    )

    b1, b2, b3, b4 = st.columns(4)
    if b1.button(
        "Start Batch Research",
        type="primary",
        disabled=not (confirm_bulk and key_configured and not workbook_locked),
        key=_state_key(spec, "batch_start"),
    ):
        started = task_manager.start_batch_async(
            workbook_path=workbook_path,
            provider=provider,
            model=model_name,
            batch_size=int(batch_size),
            enable_web_search=enable_web,
            rate_limit_rpm=st.session_state[rpm_key],
            max_records=None if max_records == 0 else int(max_records),
        )
        if started:
            st.success("Batch research started in background.")
        else:
            st.warning("A batch job is already running.")

    if b2.button("Pause", key=_state_key(spec, "batch_pause")):
        task_manager.pause_batch()
    if b3.button("Resume", key=_state_key(spec, "batch_resume")):
        task_manager.resume_batch()
    if b4.button("Stop", key=_state_key(spec, "batch_stop")):
        task_manager.stop_batch()

    progress = task_manager.get_batch_progress()
    if progress.batch_id:
        st.divider()
        hdr_col, btn_col = st.columns([4, 1])
        hdr_col.subheader(f"Live Batch Status — {progress.batch_id} ({progress.state})")
        if btn_col.button("Refresh Status", key=_state_key(spec, "batch_refresh")):
            st.rerun()
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Queued", progress.total_queued)
        m2.metric("Processed", progress.processed_count)
        m3.metric("Succeeded", progress.succeeded_count)
        m4.metric("Failed", progress.failed_count)
        m5.metric("Batch", f"{progress.current_batch_index}/{progress.total_batches}")

        pct = (progress.processed_count / progress.total_queued) if progress.total_queued > 0 else 1.0
        st.progress(min(1.0, max(0.0, pct)))
        if progress.current_item_label:
            st.caption(f"Currently researching: **{progress.current_item_label}**")
        if progress.last_error:
            st.error(f"Last Error: {progress.last_error}")
        if progress.recent_messages:
            st.code("\n".join(progress.recent_messages[:25]), language="text")
        if progress.state == "RUNNING":
            time.sleep(2.0)
            st.rerun()


def _render_database_page(spec: SectionSpec, db: DatabaseManager, workbook_path: Path) -> None:
    st.header(f"{spec.title} — Business Ideas Database (`{db.tbl_ideas}`)")
    db_ok, _ = db.test_connection()
    tab_db, tab_excel = st.tabs([f"MySQL Records (`{db.tbl_ideas}`)", "Live Excel Sheet"])

    with tab_db:
        if not db_ok:
            st.warning("MySQL not connected. Initialize it in **API Settings**.")
        else:
            c1, c2, c3 = st.columns([2, 1, 1])
            search = c1.text_input("Search Category / Subcategory / Location", key=_state_key(spec, "db_search"))
            cats = ["All"] + db.get_distinct_categories()
            cat_filter = c2.selectbox("Category", options=cats, key=_state_key(spec, "db_cat"))
            ver_filter = c3.selectbox(
                "Verification Status",
                options=["All", "Verified", "Partially Verified", "Pending Verification"],
                key=_state_key(spec, "db_ver"),
            )
            page_size = st.slider(
                "Rows per page",
                min_value=25,
                max_value=500,
                value=100,
                step=25,
                key=_state_key(spec, "db_limit"),
            )
            rows = db.query_business_ideas(
                search=search,
                category_filter=cat_filter,
                verification_filter=ver_filter,
                limit=page_size,
            )
            st.dataframe(pd.DataFrame(rows), use_container_width=True)

    with tab_excel:
        if workbook_path.exists():
            df = ExcelReader(workbook_path).read_dataframe(max_rows=500)
            st.dataframe(df, use_container_width=True)
        else:
            st.info("Active workbook not found.")


def _render_sources_page(spec: SectionSpec, db: DatabaseManager, workbook_path: Path) -> None:
    st.header(f"{spec.title} — Research Sources & Verification")
    db_ok, _ = db.test_connection()
    if db_ok:
        rows = db.query_research_sources(limit=300)
        if rows:
            st.subheader(f"MySQL Research Sources (`{db.tbl_sources}`)")
            st.dataframe(pd.DataFrame(rows), use_container_width=True)

    if workbook_path.exists():
        src_df = ExcelReader(workbook_path).read_research_sources_dataframe()
        st.subheader("Excel 'Research Sources' Sheet")
        st.dataframe(src_df, use_container_width=True)


def _render_history_page(spec: SectionSpec, db: DatabaseManager) -> None:
    st.header(f"{spec.title} — Processing History & Audit Logs")
    db_ok, _ = db.test_connection()
    if not db_ok:
        st.warning("MySQL not connected.")
        return
    status_filter = st.selectbox("Filter by Status", options=["All", "SUCCESS", "FAILED"], key=_state_key(spec, "hist_st"))
    logs = db.query_research_logs(limit=300, status_filter=status_filter)
    st.dataframe(pd.DataFrame(logs), use_container_width=True)


def _render_failed_records_page(
    spec: SectionSpec,
    db: DatabaseManager,
    task_manager: BackgroundTaskManager,
    workbook_path: Path,
) -> None:
    st.header(f"{spec.title} — Failed Records & Recovery")
    db_ok, _ = db.test_connection()
    if not db_ok:
        st.warning("MySQL not connected.")
        return

    failed = db.query_failed_records(limit=300)
    if not failed:
        st.success("No failed records currently recorded.")
        return

    st.dataframe(pd.DataFrame(failed), use_container_width=True)
    confirm_retry = st.checkbox(
        "Confirm retrying failed rows against the active workbook",
        key=_state_key(spec, "retry_chk"),
    )
    if st.button("Retry Failed Pending Rows", disabled=not confirm_retry, key=_state_key(spec, "retry_btn")):
        if workbook_path.exists():
            pending_tasks = ExcelReader(workbook_path).get_pending_rows()
            failed_keys = {(r["Category"], r["Subcategory"]) for r in failed}
            retry_tasks = [t for t in pending_tasks if (t.category, t.subcategory) in failed_keys]
            if retry_tasks:
                task_manager.start_batch_async(
                    workbook_path=workbook_path,
                    provider=st.session_state[_state_key(spec, "selected_provider")],
                    model=st.session_state[_state_key(spec, "selected_model")],
                    batch_size=st.session_state[_state_key(spec, "batch_size")],
                    tasks=retry_tasks,
                    skip_already_completed=False,
                )
                st.success(f"Queued {len(retry_tasks)} failed row(s) for retry.")
            else:
                st.info("No matching empty rows found in active workbook.")


def _render_settings_page(spec: SectionSpec, db: DatabaseManager) -> None:
    st.header(f"{spec.title} — API & Database Settings")
    settings = get_settings()

    st.subheader("Environment API Key Status (Masked — Keys Never Exposed)")
    k1, k2, k3, k4 = st.columns(4)
    k1.text_input("Gemini API Key", value=mask_secret(settings.gemini_api_key), disabled=True, key=_state_key(spec, "k1"))
    k2.text_input("OpenAI API Key", value=mask_secret(settings.openai_api_key), disabled=True, key=_state_key(spec, "k2"))
    k3.text_input("Tavily Search Key", value=mask_secret(settings.tavily_api_key), disabled=True, key=_state_key(spec, "k3"))
    k4.text_input("Serper Search Key", value=mask_secret(settings.serper_api_key), disabled=True, key=_state_key(spec, "k4"))

    if st.button("Reload .env Configuration", key=_state_key(spec, "reload_env")):
        reload_settings()
        st.success("Reloaded environment configuration.")

    st.divider()
    st.subheader("MySQL Connection & Schema Setup")
    st.write(
        f"Host: `{settings.mysql_host}:{settings.mysql_port}` | "
        f"Database: `{settings.mysql_database}` | Section Table: `{db.tbl_ideas}`"
    )
    c1, c2 = st.columns(2)
    if c1.button("Test MySQL Connection", key=_state_key(spec, "test_mysql")):
        ok, msg = db.test_connection()
        if ok:
            st.success(msg)
        else:
            st.error(msg)
    if c2.button(f"Initialize / Verify `{db.tbl_ideas}` Schema", key=_state_key(spec, "init_mysql")):
        try:
            db.init_database()
            st.success(f"MySQL tables for **{spec.title}** (`{db.tbl_ideas}`) initialized.")
        except Exception as exc:
            st.error(f"Initialization failed: {exc}")

    st.divider()
    st.subheader("Runtime Preferences")
    rpm_key = _state_key(spec, "rate_limit_rpm")
    rpm = st.number_input(
        "API Rate Limit (Requests / Minute)",
        min_value=1,
        max_value=300,
        value=st.session_state[rpm_key],
        key=_state_key(spec, "rpm_in"),
    )
    st.session_state[rpm_key] = int(rpm)
    if st.button("Save Preferences to MySQL", key=_state_key(spec, "save_prefs")):
        try:
            db.update_api_setting("default_ai_provider", st.session_state[_state_key(spec, "selected_provider")])
            db.update_api_setting("batch_size", str(st.session_state[_state_key(spec, "batch_size")]))
            db.update_api_setting("api_rate_limit_rpm", str(st.session_state[rpm_key]))
            st.success("Runtime preferences saved to `api_settings`.")
        except Exception as exc:
            st.error(f"Could not save to MySQL: {exc}")


def _render_export_page(spec: SectionSpec, workbook_path: Path) -> None:
    st.header(f"{spec.title} — Excel Export & Backups")
    settings = get_settings()

    if workbook_path.exists():
        if st.button(
            f"Generate Export in {spec.default_export.name}",
            type="primary",
            key=_state_key(spec, "gen_exp"),
        ):
            exported = ExcelUpdater(workbook_path).export_workbook(spec.default_export)
            st.success(f"Exported workbook to `{exported}`")

        st.download_button(
            label="Download Active Workbook (.xlsx)",
            data=workbook_path.read_bytes(),
            file_name=spec.default_export.name,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key=_state_key(spec, "dl_wb"),
        )
    else:
        st.warning("Active workbook does not exist yet.")

    st.subheader("Recent Backups")
    backups = sorted(settings.backup_dir.glob("*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True)
    if backups:
        backup_rows = [
            {
                "Filename": b.name,
                "Size (KB)": round(b.stat().st_size / 1024.0, 2),
                "Modified": pd.Timestamp(b.stat().st_mtime, unit="s").strftime("%Y-%m-%d %H:%M:%S"),
            }
            for b in backups[:25]
        ]
        st.dataframe(pd.DataFrame(backup_rows), use_container_width=True)
    else:
        st.info("No backup files created yet.")


def run_streamlit_app() -> None:
    """Render the two-section Business Matrix Streamlit dashboard."""
    setup_logging()
    st.set_page_config(
        page_title="Business Matrix | AI Research & Excel Automation",
        page_icon="📊",
        layout="wide",
    )

    st.sidebar.title("Business Matrix")
    st.sidebar.caption("AI Business Research & Excel Automation")
    main_section = st.sidebar.radio(
        "Platform Section",
        options=[
            "Indian Business Ideas",
            "Outside India Business Ideas",
        ],
    )
    st.sidebar.divider()

    spec = _get_section_spec(main_section)
    _ensure_session_defaults(spec)
    db = get_db_manager(table_prefix=spec.table_prefix)
    task_manager = get_task_manager(
        table_prefix=spec.table_prefix,
        checkpoint_path_str=str(spec.checkpoint_path),
    )
    workbook_path = Path(st.session_state[_state_key(spec, "active_workbook_path")])

    nav_options = [
        "1. Dashboard",
        "2. Excel Upload",
        "3. Excel Monitoring",
        "4. AI Research",
        "5. Business Ideas Database",
        "6. Research Sources",
        "7. Processing History",
        "8. Failed Records",
        "9. API Settings",
        "10. Excel Export",
    ]
    if spec.key == "outside_india":
        nav_options.append("11. Global AI Discovery (25-Col)")

    section = st.sidebar.radio(
        "Navigation",
        options=nav_options,
        key=f"nav_{spec.key}",
    )
    st.sidebar.divider()
    st.sidebar.caption(f"Table: `{db.tbl_ideas}`")
    st.sidebar.caption(f"Workbook: `{workbook_path.name}`")
    st.sidebar.caption(f"Columns Expected: {len(EXCEL_COLUMNS)}")

    if section == "1. Dashboard":
        _render_dashboard_page(spec, db, workbook_path)
    elif section == "2. Excel Upload":
        _render_excel_upload_page(spec, db, workbook_path)
    elif section == "3. Excel Monitoring":
        _render_excel_monitoring_page(spec, task_manager, workbook_path)
    elif section == "4. AI Research":
        _render_ai_research_page(spec, task_manager, workbook_path)
    elif section == "5. Business Ideas Database":
        _render_database_page(spec, db, workbook_path)
    elif section == "6. Research Sources":
        _render_sources_page(spec, db, workbook_path)
    elif section == "7. Processing History":
        _render_history_page(spec, db)
    elif section == "8. Failed Records":
        _render_failed_records_page(spec, db, task_manager, workbook_path)
    elif section == "9. API Settings":
        _render_settings_page(spec, db)
    elif section == "10. Excel Export":
        _render_export_page(spec, workbook_path)
    elif section == "11. Global AI Discovery (25-Col)":
        from dashboard.international_dashboard import render_global_discovery_workspace

        render_global_discovery_workspace()
