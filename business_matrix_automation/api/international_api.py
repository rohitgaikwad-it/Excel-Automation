"""Starlette REST API, SSE live feed, and two-section Business Matrix Web Portal.

Exposes two independent sections backed by separate MySQL tables:
1. Indian Business Ideas -> `business_ideas` (via DatabaseManager, read-only here)
2. Outside India Business Ideas -> `international_business_ideas` (via InternationalDatabaseManager)
"""

from __future__ import annotations

import asyncio
import json
import queue
from dataclasses import asdict
from typing import Any, Dict, List, Optional

from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from api.auth_routes import (
    AuthGuard,
    annotate_subcategory_list_with_acl,
    apply_user_category_constraints,
    apply_user_stats_constraints,
    check_idea_record_access,
    check_subscription_filter_access,
    check_user_section_access,
    clamp_idea_results,
    clamp_subcategory_results,
    create_auth_routes,
    extract_client_ip,
    extract_user_agent,
    resolve_subscription_acl,
    resolve_user_idea_constraints,
)
from api.auth_service import AuthService
from api.integrated_api import create_integrated_routes
from automation.india_discovery_processor import IndiaDiscoveryTaskManager
from automation.international_task_manager import InternationalTaskManager
from config.international_settings import COUNTRY_CURRENCIES, INTERNATIONAL_COUNTRIES
from config.settings import UNVERIFIED_MARKER, get_settings
from database.auth_db import AuthRepository
from database.connection import DatabaseManager
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager, infer_economic_sector
from excel.international_excel import InternationalExcelExporter

PORTAL_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Business Matrix | Indian & Outside India Business Ideas</title>
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet" />
  <style>
    body { background: #f5f7fb; font-family: Inter, Segoe UI, sans-serif; }
    .kpi-card { border: none; border-radius: 12px; box-shadow: 0 2px 10px rgba(15, 76, 129, 0.08); }
    .kpi-val { font-size: 1.55rem; font-weight: 700; color: #0f4c81; }
    .badge-live { background: #198754; animation: pulse 2s infinite; }
    @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.65; } }
    .nav-section-btn.active { background: #ffffff !important; color: #0f4c81 !important; font-weight: 700; }
  </style>
</head>
<body>
<nav class="navbar navbar-dark bg-primary px-4">
  <div class="d-flex align-items-center gap-3">
    <span class="navbar-brand fw-bold mb-0">Business Matrix</span>
    <div class="btn-group btn-group-sm" role="group">
      <button id="sec-indian-btn" class="btn btn-outline-light nav-section-btn" onclick="switchSection('indian')">Indian Business Ideas</button>
      <button id="sec-intl-btn" class="btn btn-outline-light nav-section-btn active" onclick="switchSection('intl')">Outside India Business Ideas</button>
    </div>
  </div>
  <div class="d-flex align-items-center gap-2">
    <span id="sse-badge" class="badge badge-live">Live Sync Active</span>
    <a href="/api/international/export" class="btn btn-sm btn-light fw-semibold">Export Outside India Excel (.xlsx)</a>
  </div>
</nav>

<div class="container-fluid py-4 px-4">
  <!-- SECTION 1: INDIAN BUSINESS IDEAS -->
  <div id="section-indian" style="display:none;">
    <div class="d-flex justify-content-between align-items-center mb-3">
      <h4 class="fw-bold mb-0">Indian Business Ideas <span class="badge bg-secondary">Table: business_ideas</span></h4>
      <span class="small text-muted">Existing Indian dataset (preserved untouched)</span>
    </div>
    <div class="row g-3 mb-4" id="indian-kpi-row"></div>
    <div class="card kpi-card p-3 mb-3">
      <div class="d-flex gap-2">
        <select id="ind-filter-cat" class="form-select form-select-sm" style="width:260px;"><option value="All">All Categories</option></select>
        <input id="ind-filter-search" type="text" class="form-control form-control-sm" placeholder="Search Indian business ideas..." style="width:280px;" />
      </div>
    </div>
    <div class="card kpi-card p-3">
      <div class="table-responsive">
        <table class="table table-hover align-middle small">
          <thead class="table-light">
            <tr><th>Sr.No</th><th>Category</th><th>Subcategory</th><th>Scale</th><th>Investment</th><th>Location</th><th>AI</th><th>Robots</th><th>Verification</th></tr>
          </thead>
          <tbody id="indian-ideas-body"></tbody>
        </table>
      </div>
    </div>
  </div>

  <!-- SECTION 2: OUTSIDE INDIA BUSINESS IDEAS -->
  <div id="section-intl">
    <div class="d-flex justify-content-between align-items-center mb-3 flex-wrap gap-2">
      <h4 class="fw-bold mb-0">Outside India Business Ideas <span class="badge bg-info text-dark">Table: international_business_ideas</span></h4>
      <ul class="nav nav-pills nav-fill small" id="intl-tabs">
        <li class="nav-item"><a class="nav-link active" href="#" onclick="switchIntlTab('dashboard', this)">International Dashboard</a></li>
        <li class="nav-item"><a class="nav-link" href="#" onclick="switchIntlTab('countries', this)">Countries</a></li>
        <li class="nav-item"><a class="nav-link" href="#" onclick="switchIntlTab('sectors', this)">Economic Sectors</a></li>
        <li class="nav-item"><a class="nav-link" href="#" onclick="switchIntlTab('categories', this)">Categories</a></li>
        <li class="nav-item"><a class="nav-link" href="#" onclick="switchIntlTab('subcategories', this)">Subcategories</a></li>
        <li class="nav-item"><a class="nav-link" href="#" onclick="switchIntlTab('ideas', this)">Business Ideas</a></li>
        <li class="nav-item"><a class="nav-link" href="#" onclick="switchIntlTab('opportunities', this)">India Market Opportunities</a></li>
        <li class="nav-item"><a class="nav-link" href="#" onclick="switchIntlTab('history', this)">Research History</a></li>
      </ul>
    </div>

    <div class="row g-3 mb-4" id="kpi-row"></div>

    <div class="card kpi-card p-3 mb-4">
      <div class="d-flex flex-wrap gap-2 align-items-center justify-content-between">
        <div class="d-flex flex-wrap gap-2 align-items-center">
          <select id="auto-countries" class="form-select form-select-sm" multiple size="2" style="width:190px;">
            <option value="USA" selected>USA</option><option value="UK">UK</option><option value="Germany" selected>Germany</option>
            <option value="Japan">Japan</option><option value="China">China</option><option value="South Korea">South Korea</option>
            <option value="Singapore">Singapore</option><option value="Australia">Australia</option><option value="Canada">Canada</option>
            <option value="UAE">UAE</option><option value="France">France</option><option value="Other">Other</option>
          </select>
          <input id="auto-count" type="number" class="form-control form-control-sm" value="2" min="1" max="25" style="width:80px;" title="Number of Ideas" />
          <button class="btn btn-sm btn-primary" onclick="autoAction('start')">Start Automation</button>
          <button class="btn btn-sm btn-warning" onclick="autoAction('pause')">Pause</button>
          <button class="btn btn-sm btn-success" onclick="autoAction('resume')">Resume</button>
          <button class="btn btn-sm btn-danger" onclick="autoAction('stop')">Stop</button>
        </div>
        <div id="auto-status" class="small fw-semibold text-primary">Automation: IDLE</div>
      </div>
    </div>

    <div class="card kpi-card p-3 mb-3" id="intl-filters-bar">
      <div class="d-flex flex-wrap gap-2">
        <select id="filter-country" class="form-select form-select-sm" style="width: 170px;"><option value="All">All Countries</option></select>
        <select id="filter-sector" class="form-select form-select-sm" style="width: 210px;"><option value="All">All Sectors</option></select>
        <select id="filter-adaptation" class="form-select form-select-sm" style="width: 170px;">
          <option value="All">All Adaptation</option><option value="High">High</option><option value="Medium">Medium</option><option value="Low">Low</option>
        </select>
        <input id="filter-search" type="text" class="form-control form-control-sm" placeholder="Search ideas..." style="width: 220px;" />
      </div>
    </div>

    <div class="card kpi-card p-3">
      <h5 class="fw-bold mb-3" id="intl-view-title">International Business Ideas</h5>
      <div class="table-responsive" id="intl-view-content"></div>
    </div>
  </div>
</div>

<script>
let currentSection = 'intl';
let currentIntlTab = 'dashboard';

function switchSection(sec) {
  currentSection = sec;
  document.getElementById('section-indian').style.display = sec === 'indian' ? 'block' : 'none';
  document.getElementById('section-intl').style.display = sec === 'intl' ? 'block' : 'none';
  document.getElementById('sec-indian-btn').classList.toggle('active', sec === 'indian');
  document.getElementById('sec-intl-btn').classList.toggle('active', sec === 'intl');
  if (sec === 'indian') refreshIndian(); else refreshInternational();
}

function switchIntlTab(tab, el) {
  currentIntlTab = tab;
  document.querySelectorAll('#intl-tabs .nav-link').forEach(a => a.classList.remove('active'));
  if (el) el.classList.add('active');
  refreshInternational();
}

async function autoAction(action) {
  if (action === 'start') {
    const sel = Array.from(document.getElementById('auto-countries').selectedOptions).map(o => o.value);
    const total = parseInt(document.getElementById('auto-count').value || '2', 10);
    await fetch('/api/international/automation/start', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({countries: sel.length ? sel : ['USA'], categories: ['Auto-Discover'], total_ideas: total})
    });
  } else {
    await fetch('/api/international/automation/' + action, {method: 'POST'});
  }
  refreshInternational();
}

async function refreshIndian() {
  const [kpiRes, ideasRes] = await Promise.all([
    fetch('/api/indian/kpis'),
    fetch('/api/indian/ideas?category=' + encodeURIComponent(document.getElementById('ind-filter-cat').value) + '&search=' + encodeURIComponent(document.getElementById('ind-filter-search').value) + '&limit=100')
  ]);
  const k = await kpiRes.json();
  const cards = [
    ['Total Indian Ideas', k.total_ideas], ['Completed Research', k.completed_research],
    ['Pending Research', k.pending_research], ['Verified Records', k.verified_records],
    ['Categories', k.total_categories], ['Subcategories', k.total_subcategories]
  ];
  document.getElementById('indian-kpi-row').innerHTML = cards.map(([l, v]) =>
    `<div class="col-6 col-md-2"><div class="card kpi-card p-3"><div class="text-muted small">${l}</div><div class="kpi-val">${v ?? 0}</div></div></div>`
  ).join('');
  const d = await ideasRes.json();
  const cSel = document.getElementById('ind-filter-cat');
  if (cSel.options.length <= 1 && d.categories) {
    cSel.innerHTML = '<option value="All">All Categories</option>' + d.categories.map(c => `<option value="${c}">${c}</option>`).join('');
  }
  document.getElementById('indian-ideas-body').innerHTML = (d.items || []).map(r => `
    <tr><td>${r['Sr.No']}</td><td>${r.Category}</td><td class="fw-semibold">${r.Subcategory}</td>
    <td>${r['Scale of business']}</td><td>${r['Investment required']}</td><td>${r.location}</td>
    <td>${r['AI implementation']}</td><td>${r['Robots used']}</td><td><span class="badge bg-success">${r.Verification}</span></td></tr>
  `).join('');
}

async function refreshInternational() {
  const [kpiRes, statusRes, countriesRes, sectorsRes] = await Promise.all([
    fetch('/api/international/kpis'),
    fetch('/api/international/automation/status'),
    fetch('/api/international/countries'),
    fetch('/api/international/sectors')
  ]);
  const kpis = await kpiRes.json();
  const kpiCards = [
    ['Total International Ideas', kpis.total_international_ideas], ['Countries Covered', kpis.countries_covered],
    ['Economic Sectors', kpis.total_sectors], ['Categories', kpis.total_categories],
    ['Subcategories', kpis.total_subcategories], ['India Opportunities', kpis.india_adaptation_opportunities]
  ];
  document.getElementById('kpi-row').innerHTML = kpiCards.map(([label, val]) =>
    `<div class="col-6 col-md-2"><div class="card kpi-card p-3"><div class="text-muted small">${label}</div><div class="kpi-val">${val ?? 0}</div></div></div>`
  ).join('');
  const st = await statusRes.json();
  document.getElementById('auto-status').textContent = `Automation: ${st.state} (${st.succeeded_count}/${st.requested_count})`;

  const cData = await countriesRes.json();
  const cSel = document.getElementById('filter-country');
  const prevC = cSel.value;
  cSel.innerHTML = '<option value="All">All Countries</option>' + (cData.countries || []).map(c => `<option value="${c.country}">${c.country} (${c.total_ideas})</option>`).join('');
  cSel.value = prevC || 'All';

  const sData = await sectorsRes.json();
  const sSel = document.getElementById('filter-sector');
  const prevS = sSel.value;
  sSel.innerHTML = '<option value="All">All Sectors</option>' + (sData.sectors || []).map(s => `<option value="${s.economic_sector}">${s.economic_sector}</option>`).join('');
  sSel.value = prevS || 'All';

  const container = document.getElementById('intl-view-content');
  const titleEl = document.getElementById('intl-view-title');

  if (currentIntlTab === 'countries') {
    titleEl.textContent = 'Countries Coverage';
    container.innerHTML = renderTable(['Country','Total Ideas','High India Adaptation','AI Enabled','Robotics Enabled','Latest Date'],
      (cData.countries || []).map(c => [c.country, c.total_ideas, c.high_adaptation, c.ai_enabled, c.robotics_enabled, c.latest_research_date]));
    return;
  }
  if (currentIntlTab === 'sectors') {
    titleEl.textContent = 'Economic Sectors';
    container.innerHTML = renderTable(['Sector','Categories','International Ideas','Description'],
      (sData.sectors || []).map(s => [s.economic_sector, s.categories_count, s.international_ideas_count, s.description || '']));
    return;
  }
  if (currentIntlTab === 'categories') {
    titleEl.textContent = 'Business Categories';
    const d = await (await fetch('/api/international/categories')).json();
    container.innerHTML = renderTable(['Category','Economic Sector','Scope','Subcategories','International Ideas'],
      (d.categories || []).map(c => [c.category, c.economic_sector, c.source_scope, c.subcategories_count, c.international_ideas_count]));
    return;
  }
  if (currentIntlTab === 'subcategories') {
    titleEl.textContent = 'Business Subcategories';
    const d = await (await fetch('/api/international/subcategories')).json();
    container.innerHTML = renderTable(['Subcategory','Category','Economic Sector','Scope','International Ideas'],
      (d.subcategories || []).map(s => [s.subcategory, s.category, s.economic_sector, s.source_scope, s.international_ideas_count]));
    return;
  }
  if (currentIntlTab === 'opportunities') {
    titleEl.textContent = 'India Market Adaptation Opportunities';
    const d = await (await fetch('/api/international/opportunities?limit=100')).json();
    container.innerHTML = renderTable(['Sr.No','Business Name','Country','India Investment','Adaptation','Suitable Indian Locations','Required Changes'],
      (d.items || []).map(o => [o.sr_no, o.business_name, o.source_country, o.investment_required_in_india, o.india_adaptation_possibility, o.suitable_indian_locations, o.required_changes_for_india]));
    return;
  }
  if (currentIntlTab === 'history') {
    titleEl.textContent = 'Research History & Audit Logs';
    const d = await (await fetch('/api/international/history')).json();
    container.innerHTML = renderTable(['Batch','Country','Category','Business Name','Provider','Model','Status','Duration (ms)','Timestamp'],
      (d.logs || []).map(l => [l.batch_id || '', l.target_country, l.target_category || '', l.business_name || '', l.ai_provider, l.ai_model, l.status, l.duration_ms || 0, l.created_at]));
    return;
  }

  titleEl.textContent = 'International Business Ideas (Auto-Updated from MySQL)';
  const params = new URLSearchParams({
    country: cSel.value, sector: sSel.value,
    adaptation: document.getElementById('filter-adaptation').value,
    search: document.getElementById('filter-search').value, limit: '100'
  });
  const ideas = (await (await fetch('/api/international/ideas?' + params.toString())).json()).items || [];
  container.innerHTML = renderTable(
    ['Sr.No','Business Name','Country','Sector','Category','Subcategory','Original Inv.','India Inv.','Adaptation','Locations','Approval'],
    ideas.map(r => [r.sr_no, r.business_name, r.source_country, r.economic_sector, r.category, r.subcategory,
      `${r.original_investment} (${r.original_currency})`, r.investment_required_in_india, r.india_adaptation_possibility,
      r.suitable_indian_locations, r.approval_status])
  );
}

function renderTable(headers, rows) {
  return `<table class="table table-hover align-middle small"><thead class="table-light"><tr>${headers.map(h => `<th>${h}</th>`).join('')}</tr></thead><tbody>` +
    rows.map(r => `<tr>${r.map(v => `<td>${v ?? ''}</td>`).join('')}</tr>`).join('') + `</tbody></table>`;
}

['filter-country','filter-sector','filter-adaptation'].forEach(id => document.getElementById(id).addEventListener('change', refreshInternational));
document.getElementById('filter-search').addEventListener('input', refreshInternational);
document.getElementById('ind-filter-cat').addEventListener('change', refreshIndian);
document.getElementById('ind-filter-search').addEventListener('input', refreshIndian);
const es = new EventSource('/api/international/events');
es.onmessage = () => { if (currentSection === 'intl') refreshInternational(); };
refreshInternational();
</script>
</body>
</html>
"""


def create_international_api_app(
    db_manager: Optional[InternationalDatabaseManager] = None,
    task_manager: Optional[InternationalTaskManager] = None,
    indian_db_manager: Optional[DatabaseManager] = None,
    outside_india_section_db: Optional[DatabaseManager] = None,
    integrated_repo: Optional[IntegratedMatrixRepository] = None,
    discovery_task_manager: Optional[IndiaDiscoveryTaskManager] = None,
    website_dir: Optional[Any] = None,
    auth_token: Optional[str] = None,
    require_auth: Optional[bool] = None,
    auth_repo: Optional[AuthRepository] = None,
    auth_service: Optional[AuthService] = None,
) -> Starlette:
    """Create Starlette ASGI app serving BOTH Indian and Outside India Business Ideas APIs + Integrated Website."""
    db = db_manager or InternationalDatabaseManager()
    tm = task_manager or InternationalTaskManager(db_manager=db)
    ind_db = indian_db_manager or (None if db.is_sqlite else DatabaseManager())
    oi_section_db = outside_india_section_db
    if oi_section_db is None and not db.is_sqlite:
        oi_section_db = DatabaseManager(table_prefix="outside_india_")

    repo = integrated_repo or IntegratedMatrixRepository(
        database_uri=db.database_uri,
        auto_create_mysql_db=not db.is_sqlite,
    )
    auth_rp = auth_repo or AuthRepository(repo=repo)
    auth_svc = auth_service or AuthService(auth_repo=auth_rp)
    guard = AuthGuard(
        auth_service=auth_svc,
        auth_repo=auth_rp,
        require_auth=require_auth,
        api_auth_token=auth_token,
    )

    init_state = {"initialized": False}
    init_lock = __import__("threading").Lock()

    def ensure_db_initialized() -> bool:
        if init_state["initialized"]:
            return True
        with init_lock:
            if init_state["initialized"]:
                return True
            try:
                db.init_database()
                if oi_section_db is not None:
                    oi_section_db.init_database()
                repo.init_integrated_schema(backfill_existing=not db.is_sqlite)
                auth_rp.init_auth_schema()
                init_state["initialized"] = True
                return True
            except Exception as exc:
                import logging

                logging.getLogger("business_matrix.api").warning(
                    "MySQL schema initialization deferred until DB becomes reachable: %s", exc
                )
                return False

    ensure_db_initialized()
    discovery_tm = discovery_task_manager or IndiaDiscoveryTaskManager(repo=repo)
    settings = get_settings()
    if settings.scheduled_research_interval_minutes > 0:
        discovery_tm.start_scheduler(settings.scheduled_research_interval_minutes)

    async def index(_request: Request) -> HTMLResponse:
        return HTMLResponse(PORTAL_HTML)

    async def health(_request: Request) -> JSONResponse:
        import time as _time

        t0 = _time.perf_counter()
        if not init_state["initialized"]:
            await asyncio.to_thread(ensure_db_initialized)
        ok, msg = await asyncio.to_thread(db.test_connection)
        latency_ms = round((_time.perf_counter() - t0) * 1000.0, 2)
        s = get_settings()
        db_name = "sqlite" if db.is_sqlite else (s.pg_database if s.is_postgres else s.mysql_database)
        return JSONResponse(
            {
                "status": "ok" if ok else "error",
                "connected": bool(ok),
                "initialized": bool(init_state["initialized"]),
                "database_name": db_name,
                "response_time_ms": latency_ms,
                "database": msg,
            },
            status_code=200 if ok else 503,
        )

    async def database_connect(request: Request) -> JSONResponse:
        """Automatically initialize MySQL connectivity/schema if needed and return live DB status."""
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        assert user is not None
        was_uninitialized = not init_state["initialized"]
        if was_uninitialized:
            await asyncio.to_thread(ensure_db_initialized)
        status_data = await asyncio.to_thread(repo.get_database_and_sync_status)
        if "analytics:view_authorized" not in set(user.get("permissions") or []):
            status_data["recent_error_logs"] = []
        if was_uninitialized and init_state["initialized"] and not db.is_sqlite:
            import threading as _threading

            _threading.Thread(
                target=lambda: (repo.get_india_statistics(), db.get_international_statistics()),
                daemon=True,
                name="bm-reconnect-warmup",
            ).start()
        status_data["initialized"] = bool(init_state["initialized"])
        return JSONResponse(status_data)

    # --- Section 1: Indian Business Ideas (read-only API backed by `business_ideas` table) ---
    async def get_indian_kpis(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        if ind_db is None:
            return JSONResponse(
                {
                    "total_ideas": 0,
                    "completed_research": 0,
                    "pending_research": 0,
                    "failed_research": 0,
                    "verified_records": 0,
                    "total_categories": 0,
                    "total_subcategories": 0,
                    "processing_progress": 0.0,
                }
            )
        return JSONResponse(ind_db.get_kpis())

    async def get_indian_ideas(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        if ind_db is None:
            return JSONResponse({"count": 0, "categories": [], "items": []})
        qp = request.query_params
        items = ind_db.query_business_ideas(
            search=qp.get("search", ""),
            category_filter=qp.get("category", "All"),
            verification_filter=qp.get("verification", "All"),
            limit=int(qp.get("limit", 100)),
            offset=int(qp.get("offset", 0)),
        )
        cats = ind_db.get_distinct_categories()
        return JSONResponse({"count": len(items), "categories": cats, "items": items})

    # --- Section 2 (23-Col Workbook Table): `outside_india_business_ideas` ---
    async def get_outside_india_section_kpis(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        if oi_section_db is None:
            return JSONResponse(
                {
                    "total_ideas": 0,
                    "completed_research": 0,
                    "pending_research": 0,
                    "failed_research": 0,
                    "verified_records": 0,
                    "total_categories": 0,
                    "total_subcategories": 0,
                    "processing_progress": 0.0,
                }
            )
        return JSONResponse(oi_section_db.get_kpis())

    async def get_outside_india_section_ideas(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        if oi_section_db is None:
            return JSONResponse({"count": 0, "categories": [], "items": []})
        qp = request.query_params
        items = oi_section_db.query_business_ideas(
            search=qp.get("search", ""),
            category_filter=qp.get("category", "All"),
            verification_filter=qp.get("verification", "All"),
            limit=int(qp.get("limit", 100)),
            offset=int(qp.get("offset", 0)),
        )
        cats = oi_section_db.get_distinct_categories()
        return JSONResponse({"count": len(items), "categories": cats, "items": items})

    # --- Section 2: Outside India Business Ideas (backed by `international_business_ideas` table) ---
    async def get_kpis(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        data = await asyncio.to_thread(db.get_kpis)
        clamped = await asyncio.to_thread(apply_user_stats_constraints, auth_rp, user, data, section="international", intl_db=db)
        return JSONResponse(clamped)

    async def get_countries(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        countries = await asyncio.to_thread(db.query_countries_summary)
        return JSONResponse(
            {
                "supported_countries": list(INTERNATIONAL_COUNTRIES),
                "countries": countries,
            }
        )

    async def get_sectors(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        sectors = await asyncio.to_thread(db.query_sectors_summary)
        return JSONResponse({"sectors": sectors})

    async def get_categories(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        qp = request.query_params
        sector = qp.get("sector", "All")
        only_active = qp.get("only_active", "").lower() in {"1", "true", "yes"}
        include_locked = qp.get("include_locked", "").lower() in {"1", "true", "yes"}
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_rp, user, qp.get("scale", "All"), 500, 0, section="international", intl_db=db
        )
        acl = constraints.get("acl") or {}
        query_scale = "All" if (include_locked and acl.get("restricted")) else constraints["scale_filter"]
        cats = await asyncio.to_thread(
            db.query_categories_summary,
            sector_filter=sector,
            only_active=only_active,
            scale_filter=query_scale,
        )
        clamped = await asyncio.to_thread(
            apply_user_category_constraints,
            auth_rp,
            user,
            cats,
            section="international",
            intl_db=db,
            include_locked=include_locked,
        )
        return JSONResponse({"categories": clamped, "allowed_scale": constraints.get("allowed_scale", "All")})

    async def get_subcategories(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        qp = request.query_params
        sector = qp.get("sector", "All")
        category = qp.get("category", "All")
        search = qp.get("search", "")
        only_active = qp.get("only_active", "").lower() in {"1", "true", "yes"}
        include_locked = qp.get("include_locked", "").lower() in {"1", "true", "yes"}
        limit = max(1, min(200000, int(qp.get("limit", 200))))
        offset = max(0, int(qp.get("offset", 0)))
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_rp, user, qp.get("scale", "All"), limit, offset, section="international", intl_db=db
        )
        acl = constraints.get("acl") or {}
        cat_err = check_subscription_filter_access(acl, category=category)
        if cat_err:
            return cat_err
        if include_locked and acl.get("restricted") and category and category != "All":
            all_res = await asyncio.to_thread(
                db.query_subcategories_paginated,
                sector_filter=sector,
                category_filter=category,
                search="",
                limit=5000,
                offset=0,
                scale_filter=constraints["scale_filter"],
            )
            annotated = annotate_subcategory_list_with_acl(all_res.get("subcategories") or [], acl, category_name=category, search=search)
            return JSONResponse(annotated)
        if only_active or search or offset > 0 or acl.get("restricted") or (sector and sector != "All") or (constraints["scale_filter"] and constraints["scale_filter"] != "All"):
            res = await asyncio.to_thread(
                db.query_subcategories_paginated,
                sector_filter=sector,
                category_filter=category,
                search=search,
                limit=constraints["query_limit"],
                offset=constraints["query_offset"],
                scale_filter=constraints["scale_filter"],
                allowed_categories=acl.get("allowed_categories"),
                allowed_pairs=acl.get("allowed_pairs"),
            )
            for row in (res.get("subcategories") or []):
                if isinstance(row, dict):
                    row["locked"] = False
            return JSONResponse(clamp_subcategory_results(res, constraints))
        subs = await asyncio.to_thread(
            db.query_subcategories_summary,
            category_filter=category,
            only_active=False,
            limit=constraints["query_limit"],
        )
        for row in subs:
            if isinstance(row, dict):
                row["locked"] = False
        return JSONResponse(
            clamp_subcategory_results({"total": len(subs), "count": len(subs), "subcategories": subs}, constraints)
        )

    async def get_ideas(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        qp = request.query_params
        req_limit = max(1, min(500, int(qp.get("limit", 25))))
        req_offset = max(0, int(qp.get("offset", 0)))
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_rp, user, qp.get("scale", "All"), req_limit, req_offset, section="international", intl_db=db
        )
        acl = constraints.get("acl") or {}
        cat_err = check_subscription_filter_access(acl, qp.get("category", "All"), qp.get("subcategory", "All"))
        if cat_err:
            return cat_err
        res = await asyncio.to_thread(
            db.query_international_ideas_paginated,
            search=qp.get("search", ""),
            country_filter=qp.get("country", "All"),
            sector_filter=qp.get("sector", "All"),
            category_filter=qp.get("category", "All"),
            subcategory_filter=qp.get("subcategory", "All"),
            scale_filter=constraints["scale_filter"],
            business_type_filter=qp.get("business_type", "All"),
            location_filter=qp.get("location", ""),
            currency_filter=qp.get("currency", "All"),
            investment_filter=qp.get("investment", ""),
            technology_filter=qp.get("technology", ""),
            adaptation_filter=qp.get("adaptation", "All"),
            ai_filter=qp.get("ai", "All"),
            robots_filter=qp.get("robots", "All"),
            approval_filter=qp.get("approval_status", "All"),
            sort_by=qp.get("sort_by", "id"),
            sort_dir=qp.get("sort_dir", "desc"),
            limit=constraints["query_limit"],
            offset=constraints["query_offset"],
            allowed_categories=acl.get("allowed_categories"),
            allowed_pairs=acl.get("allowed_pairs"),
        )
        return JSONResponse(clamp_idea_results(res, constraints))

    async def get_filter_options(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        opts = await asyncio.to_thread(db.get_international_filter_options)
        return JSONResponse(opts)

    async def get_idea_detail(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:view_details")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        idea_id = int(request.path_params["idea_id"])
        item = await asyncio.to_thread(db.get_international_idea_by_id, idea_id)
        if item is None:
            return JSONResponse({"error": f"International business idea #{idea_id} not found."}, status_code=404)
        acl = await asyncio.to_thread(resolve_subscription_acl, auth_rp, user, section="international", intl_db=db)
        rec_err = check_idea_record_access(acl, item, section="international")
        if rec_err:
            return rec_err
        return JSONResponse(item)

    async def update_approval(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ideas:manage_assigned", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        idea_id = int(request.path_params["idea_id"])
        existing = await asyncio.to_thread(db.get_international_idea_by_id, idea_id)
        if existing is None:
            return JSONResponse({"error": f"International business idea #{idea_id} not found."}, status_code=404)
        scope_err = guard.check_admin_scope(user, "international", category=str(existing.get("category") or ""))
        if scope_err:
            return scope_err
        body = await request.json()
        status = str(body.get("approval_status", "Approved"))
        await asyncio.to_thread(db.update_approval_status, idea_id, status)
        auth_rp.log_activity(
            action="international_idea_approval_updated",
            status="SUCCESS",
            user_id=user.get("id") or None,
            email=user.get("email") or "",
            role_name=user.get("role") or "",
            details=f"International idea #{idea_id} -> {status}",
            ip_address=extract_client_ip(request),
            user_agent=extract_user_agent(request),
        )
        discovery_tm.broadcast({"event": "international_excel_uploaded", "idea_id": idea_id, "approval_status": status})
        return JSONResponse({"updated": True, "idea_id": idea_id, "approval_status": status})

    async def create_idea(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ideas:manage_assigned", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        try:
            body = await request.json()
            category = str(body.get("category", "")).strip()
            subcategory = str(body.get("subcategory", "")).strip()
            business_name = str(body.get("business_name", "")).strip() or subcategory
            if not category or not subcategory:
                return JSONResponse(
                    {"ok": False, "error": "Both 'category' and 'subcategory' are required."},
                    status_code=400,
                )
            scope_err = guard.check_admin_scope(user, "international", category=category)
            if scope_err:
                return scope_err

            source_country = str(body.get("source_country") or "United States").strip() or "United States"
            currency = str(body.get("original_currency") or COUNTRY_CURRENCIES.get(source_country, "USD")).strip()
            economic_sector = str(body.get("economic_sector") or "").strip() or infer_economic_sector(category)
            inv_ind = str(body.get("investment_required_in_india") or body.get("investment_required") or UNVERIFIED_MARKER).strip()
            loc_ind = str(body.get("suitable_indian_locations") or body.get("location") or "Bengaluru, Pune, Mumbai").strip()

            from datetime import date as _date

            data = {
                "business_name": business_name,
                "economic_sector": economic_sector,
                "category": category,
                "subcategory": subcategory,
                "business_type": str(body.get("business_type") or body.get("scale_of_business") or "Small").strip(),
                "business_description": str(body.get("business_description") or f"Global business model: {category} - {subcategory}.").strip(),
                "source_country": source_country,
                "source_city": str(body.get("source_city") or "Hub City").strip(),
                "original_investment": str(body.get("original_investment") or inv_ind).strip(),
                "original_currency": currency,
                "investment_required_in_india": inv_ind,
                "indian_market_potential": str(body.get("indian_market_potential") or "Strong domestic growth potential in India.").strip(),
                "indian_competitors": str(body.get("indian_competitors") or "Early-stage opportunity in India.").strip(),
                "india_adaptation_possibility": str(body.get("india_adaptation_possibility") or "High").strip(),
                "required_changes_for_india": str(body.get("required_changes_for_india") or "Local compliance & distribution setup.").strip(),
                "suitable_indian_locations": loc_ind,
                "machinery_and_equipment": str(body.get("machinery_and_equipment") or UNVERIFIED_MARKER).strip(),
                "raw_material": str(body.get("raw_material") or UNVERIFIED_MARKER).strip(),
                "employment": str(body.get("employment") or UNVERIFIED_MARKER).strip(),
                "skills_required": str(body.get("skills_required") or UNVERIFIED_MARKER).strip(),
                "ai_implementation": str(body.get("ai_implementation") or "No").strip(),
                "robots_used": str(body.get("robots_used") or "No").strip(),
                "source_url": str(body.get("source_url") or "").strip(),
                "research_date": str(body.get("research_date") or _date.today().isoformat()).strip(),
            }
            approval_status = str(body.get("approval_status", "Approved")).strip()
            if approval_status not in {"Approved", "Pending", "Rejected"}:
                approval_status = "Approved"
            save_res = await asyncio.to_thread(
                db.save_international_idea,
                data=data,
                verification_status=str(body.get("verification_status", "Verified")),
                approval_status=approval_status,
                ai_provider="manual",
                ai_model="admin_entry",
            )
            if save_res.get("duplicate"):
                return JSONResponse(
                    {"ok": False, "duplicate": True, "error": "Duplicate international business idea already exists."},
                    status_code=409,
                )
            repo.invalidate_cache()
            discovery_tm.broadcast({"event": "international_excel_uploaded", **save_res})
            auth_rp.log_activity(
                action="international_idea_created",
                status="SUCCESS",
                user_id=user.get("id") or None,
                email=user.get("email") or "",
                role_name=user.get("role") or "",
                details=f"Created international idea #{save_res.get('idea_id')} ({business_name})",
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
            )
            return JSONResponse({"ok": True, **save_res}, status_code=201)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def get_opportunities(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        qp = request.query_params
        items = await asyncio.to_thread(
            db.query_india_opportunities,
            country_filter=qp.get("country", "All"),
            sector_filter=qp.get("sector", "All"),
            adaptation_filter=qp.get("adaptation", "All"),
            limit=int(qp.get("limit", 100)),
        )
        return JSONResponse({"count": len(items), "items": items})

    async def get_history(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="analytics:view_authorized", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        qp = request.query_params
        logs = await asyncio.to_thread(
            db.query_research_history,
            status_filter=qp.get("status", "All"),
            country_filter=qp.get("country", "All"),
            limit=int(qp.get("limit", 200)),
        )
        runs = await asyncio.to_thread(db.query_automation_runs, limit=50)
        return JSONResponse({"logs": logs, "runs": runs})

    async def automation_status(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        return JSONResponse(asdict(tm.get_progress()))

    async def automation_start(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        body: Dict[str, Any] = await request.json()
        countries: List[str] = body.get("countries") or ["USA"]
        categories: List[str] = body.get("categories") or ["Auto-Discover"]
        total_ideas = int(body.get("total_ideas", 3))
        provider = body.get("provider")
        model = body.get("model")
        enable_web = bool(body.get("enable_web_search", True))
        resume_cp = bool(body.get("resume_from_checkpoint", False))

        started = tm.start_research_async(
            countries=countries,
            categories=categories,
            total_ideas=total_ideas,
            provider=provider,
            model=model,
            enable_web_search=enable_web,
            resume_from_checkpoint=resume_cp,
        )
        auth_rp.log_activity(
            action="international_automation_started",
            status="SUCCESS",
            user_id=user.get("id") or None,
            email=user.get("email") or "",
            role_name=user.get("role") or "",
            details=f"countries={countries}, total_ideas={total_ideas}",
            ip_address=extract_client_ip(request),
            user_agent=extract_user_agent(request),
        )
        return JSONResponse(
            {"started": started, "progress": asdict(tm.get_progress())},
            status_code=202 if started else 409,
        )

    async def automation_pause(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        tm.pause()
        return JSONResponse(asdict(tm.get_progress()))

    async def automation_resume(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        tm.resume()
        return JSONResponse(asdict(tm.get_progress()))

    async def automation_stop(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        tm.stop()
        return JSONResponse(asdict(tm.get_progress()))

    async def export_excel(request: Request) -> Response:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="excel:export", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        scope_err = guard.check_admin_scope(user, "international")
        if scope_err:
            return scope_err
        qp = request.query_params
        has_explorer_filters = any(
            qp.get(k)
            for k in (
                "search", "sector", "subcategory", "scale", "business_type",
                "location", "currency", "investment", "technology", "adaptation",
                "ai", "robots", "sort_by", "sort_dir", "filtered",
            )
        )
        if has_explorer_filters:
            xlsx_bytes = await asyncio.to_thread(
                InternationalExcelExporter(db).export_filtered_to_bytes,
                search=qp.get("search", ""),
                country_filter=qp.get("country", "All"),
                sector_filter=qp.get("sector", "All"),
                category_filter=qp.get("category", "All"),
                subcategory_filter=qp.get("subcategory", "All"),
                scale_filter=qp.get("scale", "All"),
                business_type_filter=qp.get("business_type", "All"),
                location_filter=qp.get("location", ""),
                currency_filter=qp.get("currency", "All"),
                investment_filter=qp.get("investment", ""),
                technology_filter=qp.get("technology", ""),
                adaptation_filter=qp.get("adaptation", "All"),
                ai_filter=qp.get("ai", "All"),
                robots_filter=qp.get("robots", "All"),
                approval_filter=qp.get("approval_status", "All"),
                sort_by=qp.get("sort_by", "id"),
                sort_dir=qp.get("sort_dir", "desc"),
            )
        else:
            xlsx_bytes = await asyncio.to_thread(
                InternationalExcelExporter(db).export_to_bytes,
                country_filter=qp.get("country", ""),
                category_filter=qp.get("category", ""),
                approval_filter=qp.get("approval_status", ""),
            )
        auth_rp.log_activity(
            action="excel_exported",
            status="SUCCESS",
            user_id=user.get("id") or None,
            email=user.get("email") or "",
            role_name=user.get("role") or "",
            details="Exported Outside India Business Ideas Excel",
            ip_address=extract_client_ip(request),
            user_agent=extract_user_agent(request),
        )
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="outside_india_business_ideas.xlsx"'},
        )

    async def export_filtered_ideas_excel(request: Request) -> Response:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_rp, user, "international")
        if sec_err:
            return sec_err
        qp = request.query_params
        has_filter = any(
            (qp.get(k) or "").strip() not in {"", "All"}
            for k in (
                "search", "country", "sector", "category", "subcategory", "scale",
                "business_type", "location", "currency", "investment", "technology",
                "adaptation", "ai", "robots",
            )
        )
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_rp, user, qp.get("scale", "All"), 250000, 0, section="international", intl_db=db
        )
        acl = constraints.get("acl") or {}
        cat_err = check_subscription_filter_access(acl, qp.get("category", "All"), qp.get("subcategory", "All"))
        if cat_err:
            return cat_err
        has_plan_constraint = bool(
            user
            and user.get("role") == "user"
            and (constraints.get("max_ideas", 0) > 0 or str(constraints.get("allowed_scale", "All")).lower() != "all" or acl.get("restricted"))
        )
        if not has_filter and not has_plan_constraint:
            return JSONResponse(
                {"ok": False, "error": "Please apply at least one filter before downloading Excel."},
                status_code=400,
            )
        xlsx_bytes = await asyncio.to_thread(
            InternationalExcelExporter(db).export_filtered_to_bytes,
            search=qp.get("search", ""),
            country_filter=qp.get("country", "All"),
            sector_filter=qp.get("sector", "All"),
            category_filter=qp.get("category", "All"),
            subcategory_filter=qp.get("subcategory", "All"),
            scale_filter=constraints["scale_filter"],
            business_type_filter=qp.get("business_type", "All"),
            location_filter=qp.get("location", ""),
            currency_filter=qp.get("currency", "All"),
            investment_filter=qp.get("investment", ""),
            technology_filter=qp.get("technology", ""),
            adaptation_filter=qp.get("adaptation", "All"),
            ai_filter=qp.get("ai", "All"),
            robots_filter=qp.get("robots", "All"),
            approval_filter=qp.get("approval_status", "All"),
            sort_by=qp.get("sort_by", "id"),
            sort_dir=qp.get("sort_dir", "desc"),
            limit=constraints["query_limit"],
            allowed_categories=acl.get("allowed_categories"),
            allowed_pairs=acl.get("allowed_pairs"),
        )
        auth_rp.log_activity(
            action="filtered_excel_downloaded",
            status="SUCCESS",
            user_id=(user.get("id") or None) if user else None,
            email=(user.get("email") or "") if user else "",
            role_name=(user.get("role") or "") if user else "",
            details="Downloaded filtered Outside India Business Ideas Excel",
            ip_address=extract_client_ip(request),
            user_agent=extract_user_agent(request),
        )
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="outside_india_filtered_business_ideas.xlsx"'},
        )

    async def sse_events(request: Request) -> StreamingResponse:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied  # type: ignore[return-value]
        sub_q = tm.subscribe()

        async def event_stream():
            ticks = 0
            try:
                yield f"data: {json.dumps({'event': 'connected'})}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        payload = sub_q.get_nowait()
                        yield f"data: {json.dumps(payload)}\n\n"
                    except queue.Empty:
                        await asyncio.sleep(1.0)
                        ticks += 1
                        if ticks >= 15:
                            ticks = 0
                            yield f"data: {json.dumps({'event': 'heartbeat'})}\n\n"
            finally:
                tm.unsubscribe(sub_q)

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    integrated_routes = create_integrated_routes(
        repo=repo,
        discovery_tm=discovery_tm,
        intl_db=db,
        website_dir=website_dir,
        auth_token=auth_token,
        fallback_html=PORTAL_HTML,
        guard=guard,
        auth_repo=auth_rp,
    )
    auth_routes = create_auth_routes(
        auth_service=auth_svc,
        auth_repo=auth_rp,
        guard=guard,
        repo=repo,
        intl_db=db,
        discovery_tm=discovery_tm,
    )

    routes = [
        *auth_routes,
        *integrated_routes,
        Route("/api/health", health, methods=["GET"]),
        Route("/api/database/connect", database_connect, methods=["GET", "POST"]),
        Route("/api/indian/kpis", get_indian_kpis, methods=["GET"]),
        Route("/api/indian/ideas", get_indian_ideas, methods=["GET"]),
        Route("/api/outside-india/kpis", get_outside_india_section_kpis, methods=["GET"]),
        Route("/api/outside-india/ideas", get_outside_india_section_ideas, methods=["GET"]),
        Route("/api/international/kpis", get_kpis, methods=["GET"]),
        Route("/api/international/countries", get_countries, methods=["GET"]),
        Route("/api/international/sectors", get_sectors, methods=["GET"]),
        Route("/api/international/categories", get_categories, methods=["GET"]),
        Route("/api/international/subcategories", get_subcategories, methods=["GET"]),
        Route("/api/international/ideas", get_ideas, methods=["GET"]),
        Route("/api/international/ideas/export", export_filtered_ideas_excel, methods=["GET"]),
        Route("/api/international/ideas", create_idea, methods=["POST"]),
        Route("/api/international/filter-options", get_filter_options, methods=["GET"]),
        Route("/api/international/ideas/{idea_id:int}", get_idea_detail, methods=["GET"]),
        Route("/api/international/ideas/{idea_id:int}/approval", update_approval, methods=["POST"]),
        Route("/api/international/opportunities", get_opportunities, methods=["GET"]),
        Route("/api/international/history", get_history, methods=["GET"]),
        Route("/api/international/automation/status", automation_status, methods=["GET"]),
        Route("/api/international/automation/start", automation_start, methods=["POST"]),
        Route("/api/international/automation/pause", automation_pause, methods=["POST"]),
        Route("/api/international/automation/resume", automation_resume, methods=["POST"]),
        Route("/api/international/automation/stop", automation_stop, methods=["POST"]),
        Route("/api/international/export", export_excel, methods=["GET"]),
        Route("/api/international/events", sse_events, methods=["GET"]),
    ]

    app = Starlette(routes=routes)
    cors_origins_raw = get_settings().cors_allowed_origins
    allow_origins = [o.strip().rstrip("/") for o in cors_origins_raw.split(",") if o.strip()] if cors_origins_raw else []
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=500)

    class _SecurityHeadersMiddleware:
        def __init__(self, asgi_app: Any) -> None:
            self.asgi_app = asgi_app

        async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
            if scope.get("type") != "http":
                await self.asgi_app(scope, receive, send)
                return

            async def send_wrapper(message: Dict[str, Any]) -> None:
                if message.get("type") == "http.response.start":
                    headers = list(message.get("headers") or [])
                    existing = {k.lower() for k, _ in headers}
                    for k, v in (
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (b"referrer-policy", b"strict-origin-when-cross-origin"),
                        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                    ):
                        if k not in existing:
                            headers.append((k, v))
                    message["headers"] = headers
                await send(message)

            await self.asgi_app(scope, receive, send_wrapper)

    app.add_middleware(_SecurityHeadersMiddleware)
    if not db.is_sqlite:
        import threading

        def _warm_caches() -> None:
            for fn in (
                repo.get_india_statistics,
                repo.query_india_categories,
                lambda: repo.query_india_subcategories_paginated(limit=50000, offset=0),
                repo.query_india_locations,
                repo.get_gdp_sectors_from_db,
                repo.get_gdp_crosswalk_from_db,
                db.get_international_statistics,
                db.query_countries_summary,
                lambda: db.query_categories_summary(only_active=True),
                lambda: db.query_subcategories_summary(only_active=True),
                lambda: db.query_subcategories_paginated(limit=5000, offset=0),
                repo.get_benchmark_from_db,
            ):
                try:
                    fn()
                except Exception:
                    pass

        threading.Thread(target=_warm_caches, daemon=True, name="bm-cache-warmup").start()
    return app
