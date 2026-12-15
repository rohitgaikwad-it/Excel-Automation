"""Streamlit UI module for the Outside India Business Ideas section (with full Section-1 parity)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import List

import pandas as pd
import plotly.express as px
import streamlit as st

from automation.international_processor import InternationalCheckpointStore
from automation.international_task_manager import InternationalTaskManager
from config.international_settings import (
    DEFAULT_INTERNATIONAL_EXCEL_PATH,
    INTERNATIONAL_COUNTRIES,
    INTERNATIONAL_EXCEL_COLUMNS,
)
from config.settings import get_settings, mask_secret, reload_settings
from database.international_db import InternationalDatabaseManager
from excel.international_excel import InternationalExcelExporter
from excel.international_excel_reader import InternationalExcelReader


@st.cache_resource
def get_international_db() -> InternationalDatabaseManager:
    settings = get_settings()
    db = InternationalDatabaseManager(database_uri=settings.sqlalchemy_database_uri)
    try:
        db.init_database()
    except Exception:
        pass
    return db


@st.cache_resource
def get_international_task_manager() -> InternationalTaskManager:
    return InternationalTaskManager(db_manager=get_international_db())


def _ensure_intl_session_defaults() -> None:
    settings = get_settings()
    if "intl_selected_countries" not in st.session_state:
        st.session_state.intl_selected_countries = ["USA", "Germany", "Japan"]
    if "intl_selected_categories" not in st.session_state:
        st.session_state.intl_selected_categories = ["Auto-Discover"]
    if "intl_num_ideas" not in st.session_state:
        st.session_state.intl_num_ideas = 3
    if "intl_provider" not in st.session_state:
        st.session_state.intl_provider = settings.default_ai_provider
    if "intl_model" not in st.session_state:
        st.session_state.intl_model = (
            settings.gemini_model if st.session_state.intl_provider == "gemini" else settings.openai_model
        )
    if "intl_web_search" not in st.session_state:
        st.session_state.intl_web_search = True
    if "intl_active_workbook" not in st.session_state:
        st.session_state.intl_active_workbook = str(DEFAULT_INTERNATIONAL_EXCEL_PATH)
    if "intl_rate_limit_rpm" not in st.session_state:
        st.session_state.intl_rate_limit_rpm = settings.api_rate_limit_rpm


def _render_automation_controls(db: InternationalDatabaseManager, tm: InternationalTaskManager) -> None:
    settings = get_settings()
    st.subheader("International AI Research Automation Controls")

    existing_vals = db.get_distinct_values()
    cat_choices = ["Auto-Discover"] + sorted(
        set(existing_vals.get("categories", []))
        | {"Artificial Intelligence", "Clean Energy", "AgriTech", "Robotics", "FinTech", "Healthcare Tech"}
    )

    c1, c2, c3 = st.columns([2, 2, 1])
    selected_countries: List[str] = c1.multiselect(
        "Select Country / Countries",
        options=list(INTERNATIONAL_COUNTRIES),
        default=st.session_state.intl_selected_countries,
    )
    selected_categories: List[str] = c2.multiselect(
        "Select Category (or Auto-Discover)",
        options=cat_choices,
        default=st.session_state.intl_selected_categories,
    )
    custom_cat = c2.text_input("Optional Custom Category / Focus Topic", value="")
    num_ideas = c3.number_input("Number of Ideas", min_value=1, max_value=100, value=int(st.session_state.intl_num_ideas))

    p1, p2, p3 = st.columns(3)
    provider = p1.selectbox(
        "AI Provider",
        options=["gemini", "openai"],
        index=0 if st.session_state.intl_provider == "gemini" else 1,
        key="intl_provider_select",
    )
    default_model = settings.gemini_model if provider == "gemini" else settings.openai_model
    model_name = p2.text_input("Model Name", value=default_model, key="intl_model_input")
    enable_web = p3.checkbox("Enable Live Web Grounding", value=st.session_state.intl_web_search, key="intl_web_chk")

    st.session_state.intl_selected_countries = selected_countries or ["USA"]
    final_categories = list(selected_categories)
    if custom_cat.strip():
        final_categories = [c for c in final_categories if c != "Auto-Discover"] + [custom_cat.strip()]
    st.session_state.intl_selected_categories = final_categories or ["Auto-Discover"]
    st.session_state.intl_num_ideas = int(num_ideas)
    st.session_state.intl_provider = provider
    st.session_state.intl_model = model_name
    st.session_state.intl_web_search = enable_web

    key_configured = bool(settings.gemini_api_key) if provider == "gemini" else (
        bool(settings.openai_api_key) and settings.openai_api_key.startswith("sk-")
    )
    if not key_configured:
        st.error(
            f"{provider.upper()} API key is missing or invalid in `.env`. "
            "Configure a valid key or switch provider to `gemini`."
        )

    b1, b2, b3, b4, b5, b6 = st.columns(6)
    if b1.button("Start Research", type="primary", disabled=not key_configured):
        ok = tm.start_research_async(
            countries=st.session_state.intl_selected_countries,
            categories=st.session_state.intl_selected_categories,
            total_ideas=int(num_ideas),
            provider=provider,
            model=model_name,
            enable_web_search=enable_web,
            rate_limit_rpm=st.session_state.intl_rate_limit_rpm,
        )
        if ok:
            st.success("International AI research started in background.")
        else:
            st.warning("An international research run is already active.")

    if b2.button("Pause Research"):
        tm.pause()
    if b3.button("Resume Research"):
        cp = InternationalCheckpointStore().load_checkpoint()
        if not tm.is_running() and cp and cp.get("status") in {"STOPPED", "PAUSED", "FAILED"}:
            tm.start_research_async(
                countries=cp.get("countries", ["USA"]),
                categories=cp.get("categories", ["Auto-Discover"]),
                total_ideas=int(cp.get("requested_count", 3)),
                provider=provider,
                model=model_name,
                enable_web_search=enable_web,
                rate_limit_rpm=st.session_state.intl_rate_limit_rpm,
                resume_from_checkpoint=True,
            )
            st.success("Resumed interrupted run from checkpoint.")
        else:
            tm.resume()
    if b4.button("Stop Research"):
        tm.stop()

    if b5.button("Generate New Ideas", disabled=not key_configured):
        ok = tm.start_research_async(
            countries=st.session_state.intl_selected_countries,
            categories=st.session_state.intl_selected_categories,
            total_ideas=min(3, int(num_ideas)),
            provider=provider,
            model=model_name,
            enable_web_search=enable_web,
            rate_limit_rpm=st.session_state.intl_rate_limit_rpm,
        )
        if ok:
            st.success("Quick idea generation started.")

    exporter = InternationalExcelExporter(db)
    if b6.button("Export to Excel"):
        out_path = exporter.export_to_file()
        st.success(f"Exported to `{out_path.name}`")

    xlsx_bytes = exporter.export_to_bytes()
    st.download_button(
        label="Download Outside India Excel (.xlsx — 25 Columns)",
        data=xlsx_bytes,
        file_name="outside_india_business_ideas.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    progress = tm.get_progress()
    if progress.batch_id:
        st.divider()
        hdr, btn = st.columns([4, 1])
        hdr.subheader(f"Live Automation Status — {progress.batch_id} ({progress.state})")
        if btn.button("Refresh Live Status"):
            st.rerun()

        m1, m2, m3, m4, m5, m6 = st.columns(6)
        m1.metric("Target", progress.requested_count)
        m2.metric("Processed", progress.processed_count)
        m3.metric("Saved", progress.succeeded_count)
        m4.metric("Duplicates", progress.duplicate_count)
        m5.metric("Failed", progress.failed_count)
        m6.metric("New Categories", progress.new_categories_count + progress.new_subcategories_count)

        pct = (progress.processed_count / progress.requested_count) if progress.requested_count > 0 else 1.0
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


def _render_international_dashboard_page(db: InternationalDatabaseManager, tm: InternationalTaskManager) -> None:
    st.header("Outside India Business Ideas — International Dashboard")
    st.caption("Backed by MySQL table `international_business_ideas` (separate from Indian `business_ideas`).")
    kpis = db.get_kpis()

    r1 = st.columns(4)
    r1[0].metric("Total International Ideas", f"{kpis['total_international_ideas']:,}")
    r1[1].metric("Countries Covered", f"{kpis['countries_covered']:,}")
    r1[2].metric("Total Economic Sectors", f"{kpis['total_sectors']:,}")
    r1[3].metric("Total Categories", f"{kpis['total_categories']:,}")

    r2 = st.columns(5)
    r2[0].metric("Total Subcategories", f"{kpis['total_subcategories']:,}")
    r2[1].metric("India Adaptation Opportunities", f"{kpis['india_adaptation_opportunities']:,}")
    r2[2].metric("Approved Ideas", f"{kpis['approved_ideas']:,}")
    r2[3].metric("Pending Ideas", f"{kpis['pending_ideas']:,}")
    r2[4].metric("Recently Added (7d)", f"{kpis['recently_added_ideas']:,}")

    st.divider()
    _render_automation_controls(db, tm)

    st.divider()
    col_l, col_r = st.columns(2)
    countries_df = pd.DataFrame(db.query_countries_summary())
    with col_l:
        if not countries_df.empty:
            fig = px.bar(
                countries_df,
                x="country",
                y="total_ideas",
                color="high_adaptation",
                title="International Ideas by Country",
            )
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("Run **Start Research** above to populate country analytics.")

    sectors_df = pd.DataFrame(db.query_sectors_summary())
    with col_r:
        if not sectors_df.empty and sectors_df["international_ideas_count"].sum() > 0:
            fig2 = px.pie(
                sectors_df[sectors_df["international_ideas_count"] > 0],
                names="economic_sector",
                values="international_ideas_count",
                title="International Ideas by Economic Sector",
            )
            st.plotly_chart(fig2, use_container_width=True)
        else:
            st.info("Sector distribution chart will appear automatically as ideas are saved.")

    recent = db.query_international_ideas(limit=10)
    if recent:
        st.subheader("Recently Added International Ideas")
        recent_df = pd.DataFrame(recent)[
            [
                "sr_no",
                "business_name",
                "source_country",
                "economic_sector",
                "category",
                "subcategory",
                "india_adaptation_possibility",
                "investment_required_in_india",
                "approval_status",
                "research_date",
            ]
        ]
        st.dataframe(recent_df, use_container_width=True)


def _render_countries_page(db: InternationalDatabaseManager) -> None:
    st.header("Countries Coverage & Analytics")
    summary = db.query_countries_summary()
    if summary:
        st.dataframe(pd.DataFrame(summary), use_container_width=True)
    else:
        st.info("No international ideas recorded yet.")

    st.subheader("Explore Ideas by Country")
    country = st.selectbox("Select Country", options=["All"] + list(INTERNATIONAL_COUNTRIES))
    rows = db.query_international_ideas(country_filter=country, limit=200)
    st.dataframe(pd.DataFrame(rows), use_container_width=True)


def _render_sectors_page(db: InternationalDatabaseManager) -> None:
    st.header("Economic Sectors (Dynamic MySQL Taxonomy)")
    sectors = db.query_sectors_summary()
    st.dataframe(pd.DataFrame(sectors), use_container_width=True)


def _render_categories_page(db: InternationalDatabaseManager) -> None:
    st.header("Business Categories (Linked to Economic Sectors)")
    vals = db.get_distinct_values()
    sector = st.selectbox("Filter by Economic Sector", options=["All"] + vals.get("sectors", []))
    cats = db.query_categories_summary(sector_filter=sector)
    st.dataframe(pd.DataFrame(cats), use_container_width=True)


def _render_subcategories_page(db: InternationalDatabaseManager) -> None:
    st.header("Business Subcategories")
    all_cats = [r["category"] for r in db.query_categories_summary()]
    cat = st.selectbox("Filter by Category", options=["All"] + sorted(set(all_cats)))
    subs = db.query_subcategories_summary(category_filter=cat)
    st.dataframe(pd.DataFrame(subs), use_container_width=True)


def _render_ideas_explorer_page(db: InternationalDatabaseManager) -> None:
    st.header("Outside India Business Ideas Database")
    tab_db, tab_excel = st.tabs(["MySQL Records (`international_business_ideas`)", "Live Excel Sheet (25 Columns)"])

    with tab_db:
        vals = db.get_distinct_values()
        c1, c2, c3, c4 = st.columns(4)
        search = c1.text_input("Search Business Name / Description / Location")
        country = c2.selectbox("Country", options=["All"] + vals.get("countries", []))
        sector = c3.selectbox("Economic Sector", options=["All"] + vals.get("sectors", []))
        category = c4.selectbox("Category", options=["All"] + vals.get("categories", []))

        c5, c6, c7 = st.columns(3)
        adaptation = c5.selectbox("India Adaptation", options=["All", "High", "Medium", "Low"])
        approval = c6.selectbox("Approval Status", options=["All", "Approved", "Pending", "Rejected"])
        limit = c7.slider("Max Rows", min_value=25, max_value=500, value=100, step=25)

        rows = db.query_international_ideas(
            search=search,
            country_filter=country,
            sector_filter=sector,
            category_filter=category,
            adaptation_filter=adaptation,
            approval_filter=approval,
            limit=limit,
        )
        if not rows:
            st.info("No matching international business ideas found.")
        else:
            st.dataframe(pd.DataFrame(rows), use_container_width=True)

            st.subheader("Inspect / Approve Business Idea")
            options = {f"#{r['sr_no']} — {r['business_name']} ({r['source_country']})": r for r in rows}
            chosen_label = st.selectbox("Select Idea", options=list(options.keys()))
            chosen = options[chosen_label]
            with st.expander("Full 25-Column Profile", expanded=True):
                st.write(f"**Description:** {chosen['business_description']}")
                st.write(f"**Origin:** {chosen['source_city']}, {chosen['source_country']} | **Type:** {chosen['business_type']}")
                st.write(f"**Original Investment:** {chosen['original_investment']} ({chosen['original_currency']})")
                st.write(f"**Investment Required in India:** {chosen['investment_required_in_india']}")
                st.write(f"**Indian Market Potential:** {chosen['indian_market_potential']}")
                st.write(f"**Indian Competitors:** {chosen['indian_competitors']}")
                st.write(f"**Required Changes for India:** {chosen['required_changes_for_india']}")
                st.write(f"**Suitable Indian Locations:** {chosen['suitable_indian_locations']}")
                st.write(f"**Machinery & Equipment:** {chosen['machinery_and_equipment']}")
                st.write(f"**Raw Material:** {chosen['raw_material']}")
                st.write(f"**Employment:** {chosen['employment']} | **Skills:** {chosen['skills_required']}")
                st.write(
                    f"**AI:** {chosen['ai_implementation']} | **Robots:** {chosen['robots_used']} | "
                    f"**Source URL:** {chosen['source_url']} | **Verification:** {chosen['verification_status']}"
                )

                a1, a2, a3 = st.columns(3)
                if a1.button("Mark Approved"):
                    db.update_approval_status(int(chosen["id"]), "Approved")
                    st.rerun()
                if a2.button("Mark Pending"):
                    db.update_approval_status(int(chosen["id"]), "Pending")
                    st.rerun()
                if a3.button("Mark Rejected"):
                    db.update_approval_status(int(chosen["id"]), "Rejected")
                    st.rerun()

    with tab_excel:
        active_wb = Path(st.session_state.intl_active_workbook)
        if active_wb.exists():
            st.dataframe(InternationalExcelReader(active_wb).read_dataframe(max_rows=500), use_container_width=True)
        else:
            st.info("No exported International Excel file found yet. Click **Export to Excel** on the Dashboard.")


def _render_india_opportunities_page(db: InternationalDatabaseManager) -> None:
    st.header("India Market Adaptation Opportunities")
    vals = db.get_distinct_values()
    c1, c2, c3 = st.columns(3)
    country = c1.selectbox("Source Country", options=["All"] + vals.get("countries", []))
    sector = c2.selectbox("Economic Sector", options=["All"] + vals.get("sectors", []))
    adapt = c3.selectbox("Adaptation Level", options=["All", "High", "Medium"])

    rows = db.query_india_opportunities(
        country_filter=country,
        sector_filter=sector,
        adaptation_filter=adapt,
        limit=200,
    )
    if rows:
        st.dataframe(pd.DataFrame(rows), use_container_width=True)
    else:
        st.info("No India adaptation opportunities found for the selected filters.")


def _render_research_history_page(db: InternationalDatabaseManager) -> None:
    st.header("International Research History & Audit Logs")
    tab_logs, tab_runs = st.tabs(["Research Attempt Logs", "Automation Run Checkpoints"])
    with tab_logs:
        c1, c2 = st.columns(2)
        status_filter = c1.selectbox("Status", options=["All", "SUCCESS", "FAILED", "DUPLICATE"])
        country_filter = c2.selectbox("Target Country", options=["All"] + list(INTERNATIONAL_COUNTRIES))
        logs = db.query_research_history(status_filter=status_filter, country_filter=country_filter, limit=300)
        st.dataframe(pd.DataFrame(logs), use_container_width=True)

    with tab_runs:
        runs = db.query_automation_runs(limit=50)
        st.dataframe(pd.DataFrame(runs), use_container_width=True)


def _render_intl_excel_upload_page(db: InternationalDatabaseManager) -> None:
    st.header("Outside India Excel Upload, Template & MySQL Sync")
    settings = get_settings()

    active_wb = Path(st.session_state.intl_active_workbook)
    new_path = st.text_input("Active International Workbook (.xlsx)", value=str(active_wb))
    c1, c2 = st.columns(2)
    if c1.button("Set Active International Workbook"):
        cand = Path(new_path.strip())
        if cand.exists() and cand.suffix.lower() == ".xlsx":
            st.session_state.intl_active_workbook = str(cand)
            st.success(f"Active International workbook set to: {cand}")
        else:
            st.error("File does not exist or is not an .xlsx file.")

    if c2.button("Create Blank 25-Column Template in input/"):
        tmpl_path = InternationalExcelExporter.create_template_workbook(
            settings.input_dir / "outside_india_business_ideas_template.xlsx"
        )
        st.success(f"Created 25-column template at `{tmpl_path}`")

    st.divider()
    uploaded = st.file_uploader("Upload 25-Column International Workbook (.xlsx)", type=["xlsx"], key="intl_uploader")
    if uploaded is not None:
        dest = settings.input_dir / uploaded.name
        dest.write_bytes(uploaded.getbuffer())
        st.session_state.intl_active_workbook = str(dest)
        st.success(f"Saved `{dest.name}` and set as active International workbook.")

    current_wb = Path(st.session_state.intl_active_workbook)
    if current_wb.exists():
        st.divider()
        reader = InternationalExcelReader(current_wb)
        try:
            is_valid, raw_headers, _norm, missing = reader.inspect_headers()
            if is_valid:
                st.success(f"Valid 25-column Outside India structure ({len(raw_headers)} columns detected).")
                if st.button("Sync Excel Rows into `international_business_ideas` MySQL Table", type="primary"):
                    rows_to_sync = reader.read_rows_for_sync()
                    res = db.sync_excel_rows(rows_to_sync)
                    st.success(f"Synced {res['inserted']} new record(s); {res['duplicates']} duplicate(s) skipped.")
            else:
                st.warning(f"Workbook has {len(raw_headers)} headers; missing 25-column Outside India headers: {missing}")

            st.subheader("Workbook Preview (First 50 Rows)")
            st.dataframe(reader.read_dataframe(max_rows=50), use_container_width=True)
        except Exception as exc:
            st.error(f"Error inspecting workbook: {exc}")


def _render_intl_sources_and_failed_page(db: InternationalDatabaseManager, tm: InternationalTaskManager) -> None:
    st.header("Research Sources Verification & Failed Records Recovery")
    tab_src, tab_fail = st.tabs(["Source URLs & Verification Status", "Failed Attempts & Retry"])

    with tab_src:
        rows = db.query_international_ideas(limit=300)
        if rows:
            src_df = pd.DataFrame(rows)[
                ["sr_no", "business_name", "source_country", "category", "source_url", "verification_status", "research_date"]
            ]
            st.dataframe(src_df, use_container_width=True)
        else:
            st.info("No international sources recorded yet.")

    with tab_fail:
        failed = db.query_failed_attempts(limit=200)
        if not failed:
            st.success("No failed international research records.")
        else:
            st.dataframe(pd.DataFrame(failed), use_container_width=True)
            if st.button("Retry Failed Countries Now"):
                failed_countries = sorted({f["target_country"] for f in failed if f.get("target_country")}) or ["USA"]
                ok = tm.start_research_async(
                    countries=failed_countries,
                    categories=["Auto-Discover"],
                    total_ideas=len(failed_countries),
                    provider=st.session_state.intl_provider,
                    model=st.session_state.intl_model,
                    enable_web_search=st.session_state.intl_web_search,
                )
                if ok:
                    st.success(f"Queued retry for countries: {', '.join(failed_countries)}")
                else:
                    st.warning("An international automation task is already running.")


def _render_intl_settings_and_export_page(db: InternationalDatabaseManager) -> None:
    st.header("Outside India API Settings & Excel Export")
    settings = get_settings()

    k1, k2, k3, k4 = st.columns(4)
    k1.text_input("Gemini API Key", value=mask_secret(settings.gemini_api_key), disabled=True, key="intl_k1")
    k2.text_input("OpenAI API Key", value=mask_secret(settings.openai_api_key), disabled=True, key="intl_k2")
    k3.text_input("Tavily Search Key", value=mask_secret(settings.tavily_api_key), disabled=True, key="intl_k3")
    k4.text_input("Serper Search Key", value=mask_secret(settings.serper_api_key), disabled=True, key="intl_k4")

    c1, c2 = st.columns(2)
    if c1.button("Reload .env Configuration", key="intl_reload_env"):
        reload_settings()
        st.success("Reloaded `.env` configuration.")
    if c2.button("Verify / Initialize Outside India MySQL Tables"):
        db.init_database()
        st.success("Outside India MySQL tables verified & synced.")

    st.divider()
    st.subheader("25-Column Excel Export & Backups")
    exporter = InternationalExcelExporter(db)
    if st.button("Generate Export in output/outside_india_business_ideas.xlsx", type="primary"):
        out = exporter.export_to_file()
        st.success(f"Exported Outside India workbook to `{out}`")

    st.download_button(
        label="Download Outside India Workbook (.xlsx)",
        data=exporter.export_to_bytes(),
        file_name="outside_india_business_ideas.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="intl_settings_dl",
    )


def render_global_discovery_workspace() -> None:
    """Render the Global AI Discovery & 25-Column International workspace as tabs inside Section 2."""
    _ensure_intl_session_defaults()
    db = get_international_db()
    tm = get_international_task_manager()

    db_ok, db_msg = db.test_connection()
    if not db_ok:
        st.warning(f"MySQL connection issue: {db_msg}")

    tabs = st.tabs([
        "International Dashboard",
        "Countries",
        "Economic Sectors",
        "Categories",
        "Subcategories",
        "Business Ideas (25-Col)",
        "India Market Opportunities",
        "Research History",
        "25-Col Excel Upload & Sync",
    ])
    with tabs[0]:
        _render_international_dashboard_page(db, tm)
    with tabs[1]:
        _render_countries_page(db)
    with tabs[2]:
        _render_sectors_page(db)
    with tabs[3]:
        _render_categories_page(db)
    with tabs[4]:
        _render_subcategories_page(db)
    with tabs[5]:
        _render_ideas_explorer_page(db)
    with tabs[6]:
        _render_india_opportunities_page(db)
    with tabs[7]:
        _render_research_history_page(db)
    with tabs[8]:
        _render_intl_excel_upload_page(db)


def render_outside_india_section() -> None:
    """Render the complete Outside India Business Ideas section in Streamlit."""
    _ensure_intl_session_defaults()
    db = get_international_db()
    tm = get_international_task_manager()

    db_ok, db_msg = db.test_connection()
    if not db_ok:
        st.warning(f"MySQL connection issue: {db_msg}")

    page = st.sidebar.radio(
        "Outside India Modules",
        options=[
            "1. International Dashboard",
            "2. Countries",
            "3. Economic Sectors",
            "4. Categories",
            "5. Subcategories",
            "6. Business Ideas",
            "7. India Market Opportunities",
            "8. Research History",
            "9. Excel Upload & Sync",
            "10. Sources & Failed Records",
            "11. API Settings & Export",
        ],
    )
    st.sidebar.divider()
    st.sidebar.caption("DB Table: `international_business_ideas`")
    st.sidebar.caption(f"Excel Columns: {len(INTERNATIONAL_EXCEL_COLUMNS)}")
    st.sidebar.caption(f"Default Export: `{DEFAULT_INTERNATIONAL_EXCEL_PATH.name}`")

    if page == "1. International Dashboard":
        _render_international_dashboard_page(db, tm)
    elif page == "2. Countries":
        _render_countries_page(db)
    elif page == "3. Economic Sectors":
        _render_sectors_page(db)
    elif page == "4. Categories":
        _render_categories_page(db)
    elif page == "5. Subcategories":
        _render_subcategories_page(db)
    elif page == "6. Business Ideas":
        _render_ideas_explorer_page(db)
    elif page == "7. India Market Opportunities":
        _render_india_opportunities_page(db)
    elif page == "8. Research History":
        _render_research_history_page(db)
    elif page == "9. Excel Upload & Sync":
        _render_intl_excel_upload_page(db)
    elif page == "10. Sources & Failed Records":
        _render_intl_sources_and_failed_page(db, tm)
    elif page == "11. API Settings & Export":
        _render_intl_settings_and_export_page(db)
