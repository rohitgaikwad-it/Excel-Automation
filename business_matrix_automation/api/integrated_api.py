"""Integrated REST API, SSE live sync, API authentication, and Dynamic Website routes."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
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
    extract_client_ip,
    extract_user_agent,
    resolve_subscription_acl,
    resolve_user_idea_constraints,
)
from automation.direct_automation import DirectAutomationManager, normalize_target_section
from automation.india_discovery_processor import IndiaDiscoveryTaskManager
from automation.task_manager import BackgroundTaskManager
from config.settings import UNVERIFIED_MARKER, get_settings
from database.auth_db import AuthRepository
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager
from excel.two_section_uploader import IndianExcelUploadService, InternationalExcelUploadService
from validation.data_validator import DataValidator
from validation.json_validator import BusinessResearchPayload


def create_integrated_routes(
    repo: IntegratedMatrixRepository,
    discovery_tm: IndiaDiscoveryTaskManager,
    intl_db: Optional[InternationalDatabaseManager] = None,
    website_dir: Optional[Path] = None,
    auth_token: Optional[str] = None,
    fallback_html: str = "",
    guard: Optional[AuthGuard] = None,
    auth_repo: Optional[AuthRepository] = None,
    excel_tm: Optional[BackgroundTaskManager] = None,
    direct_tm: Optional[DirectAutomationManager] = None,
) -> List[Route]:
    """Build Starlette routes for the integrated Business Matrix platform."""
    settings = get_settings()
    site_dir = website_dir or settings.website_dir

    if guard is None or auth_repo is None:
        from api.auth_service import AuthService

        _auth_repo = auth_repo or AuthRepository(repo=repo)
        _auth_svc = AuthService(auth_repo=_auth_repo)
        guard = guard or AuthGuard(auth_service=_auth_svc, auth_repo=_auth_repo, api_auth_token=auth_token)
        auth_repo = _auth_repo

    direct_auto_tm = direct_tm or DirectAutomationManager(
        repo=repo,
        intl_db=intl_db,
        discovery_tm=discovery_tm,
    )

    def _log_act(user: Optional[Dict[str, Any]], request: Request, action: str, details: str = "", status: str = "SUCCESS") -> None:
        if auth_repo is None:
            return
        auth_repo.log_activity(
            action=action,
            status=status,
            user_id=(user.get("id") or None) if user else None,
            email=(user.get("email") or "") if user else "",
            role_name=(user.get("role") or "") if user else "",
            details=details,
            ip_address=extract_client_ip(request),
            user_agent=extract_user_agent(request),
        )

    no_cache_headers = {"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache", "Expires": "0"}
    static_image_headers = {"Cache-Control": "public, max-age=86400, stale-while-revalidate=3600"}

    async def serve_website_index(_request: Request) -> Response:
        index_file = site_dir / "index.html"
        if index_file.exists():
            return FileResponse(str(index_file), media_type="text/html; charset=utf-8", headers=no_cache_headers)
        return HTMLResponse(fallback_html or "<h1>Business Matrix API Active</h1>", headers=no_cache_headers)

    async def serve_app_data(_request: Request) -> Response:
        data_file = site_dir / "app_data.js"
        if data_file.exists():
            return FileResponse(str(data_file), media_type="application/javascript; charset=utf-8", headers=no_cache_headers)
        return Response("const DASHBOARD_DATA = {};", media_type="application/javascript", headers=no_cache_headers)

    async def serve_live_matrix_js(_request: Request) -> Response:
        live_file = site_dir / "live_matrix.js"
        if live_file.exists():
            return FileResponse(str(live_file), media_type="application/javascript; charset=utf-8", headers=no_cache_headers)
        return Response("// live_matrix.js not found", media_type="application/javascript", headers=no_cache_headers)

    async def serve_auth_portal_js(_request: Request) -> Response:
        auth_file = site_dir / "auth_portal.js"
        if auth_file.exists():
            return FileResponse(str(auth_file), media_type="application/javascript; charset=utf-8", headers=no_cache_headers)
        return Response("// auth_portal.js not found", media_type="application/javascript", headers=no_cache_headers)

    async def serve_bg_image(_request: Request) -> Response:
        bg_file = site_dir / "business_matrix_bg.jpg"
        if bg_file.exists():
            return FileResponse(str(bg_file), media_type="image/jpeg", headers=static_image_headers)
        return Response(b"", status_code=404)

    async def serve_print_bg_image(_request: Request) -> Response:
        bg_file = site_dir / "knowletive_print_bg.jpg"
        if bg_file.exists():
            return FileResponse(str(bg_file), media_type="image/jpeg", headers=static_image_headers)
        return Response(b"", status_code=404)

    async def serve_category_image(request: Request) -> Response:
        raw_name = str(request.path_params.get("filename") or "").strip()
        if not raw_name or "/" in raw_name or "\\" in raw_name or ".." in raw_name:
            return Response(b"", status_code=404)
        cat_dir = (site_dir / "category_images").resolve()
        target = (cat_dir / raw_name).resolve()
        if not target.is_relative_to(cat_dir) or not target.is_file():
            return Response(b"", status_code=404)
        ext = target.suffix.lower()
        media_map = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".svg": "image/svg+xml",
        }
        media_type = media_map.get(ext)
        if not media_type:
            return Response(b"", status_code=404)
        return FileResponse(str(target), media_type=media_type, headers=static_image_headers)

    async def serve_legacy_portal(_request: Request) -> HTMLResponse:
        return HTMLResponse(fallback_html or "<h1>Legacy Portal Unavailable</h1>")

    async def dashboard_statistics(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        stats = await asyncio.to_thread(repo.get_dashboard_statistics)
        stats["ai_automation"] = asdict(discovery_tm.get_progress())
        clamped = await asyncio.to_thread(apply_user_stats_constraints, auth_repo, user, stats)
        return JSONResponse(clamped)

    async def get_sectors(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sectors = await asyncio.to_thread(repo.query_sectors_detailed)
        return JSONResponse({"sectors": sectors})

    async def get_categories(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        qp = request.query_params
        cats = await asyncio.to_thread(
            repo.query_categories_detailed,
            sector_filter=qp.get("sector", "All"),
            search=qp.get("search", ""),
        )
        clamped = await asyncio.to_thread(
            apply_user_category_constraints, auth_repo, user, cats, section="india", repo=repo
        )
        return JSONResponse({"count": len(clamped), "categories": clamped})

    async def create_category(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="categories:manage", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        try:
            body: Dict[str, Any] = await request.json()
            name = str(body.get("name", "")).strip()
            sector = str(body.get("economic_sector", "")).strip()
            description = str(body.get("description", "")).strip()
            scope = str(body.get("source_scope", "indian")).strip().lower() or "indian"
            if scope == "shared" and user.get("role") == "admin" and (user.get("assigned_scope") or "all").lower() != "all":
                return JSONResponse(
                    {"ok": False, "error": "Forbidden: scoped Admins cannot create shared categories across all sections."},
                    status_code=403,
                )
            scope_err = guard.check_admin_scope(user, "international" if scope == "international" else "indian")
            if scope_err:
                return scope_err
            res = repo.create_category_only(
                name=name,
                economic_sector=sector,
                description=description,
                scope=scope,
            )
            discovery_tm.broadcast({"event": "category_created", **res})
            _log_act(user, request, "category_created", f"Category '{name}' ({scope})")
            return JSONResponse({"ok": True, **res}, status_code=201 if res["created_category"] else 200)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def get_subcategories(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        qp = request.query_params
        req_limit = max(1, min(50000, int(qp.get("limit", 200))))
        req_offset = max(0, int(qp.get("offset", 0)))
        cat = qp.get("category", "All")
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_repo, user, "All", req_limit, req_offset, section="india", repo=repo
        )
        acl = constraints.get("acl") or {}
        cat_err = check_subscription_filter_access(acl, category=cat)
        if cat_err:
            return cat_err
        subs = repo.query_subcategories_detailed(
            category_filter=cat,
            search=qp.get("search", ""),
        )
        if acl.get("restricted"):
            allowed_cats = acl.get("allowed_cat_set") or set()
            allowed_pairs = acl.get("allowed_pair_set") or set()
            has_pairs = acl.get("allowed_pairs") is not None
            subs = [
                s for s in subs
                if (
                    (not allowed_cats or str(s.get("category") or "").strip().lower() in allowed_cats)
                    and (
                        not has_pairs
                        or (str(s.get("category") or "").strip().lower(), str(s.get("name") or s.get("subcategory") or "").strip().lower()) in allowed_pairs
                        or ("", str(s.get("name") or s.get("subcategory") or "").strip().lower()) in allowed_pairs
                    )
                )
            ]
        total = len(subs)
        sliced = subs[constraints["query_offset"] : constraints["query_offset"] + constraints["query_limit"]]
        return JSONResponse(
            clamp_subcategory_results({"total": total, "count": len(sliced), "subcategories": sliced}, constraints)
        )

    async def create_subcategory(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="subcategories:manage", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        try:
            body: Dict[str, Any] = await request.json()
            cat_ref = body.get("category_id") or body.get("category") or ""
            name = str(body.get("name", "")).strip()
            description = str(body.get("description", "")).strip()
            scope = str(body.get("source_scope", "indian")).strip().lower() or "indian"
            if scope == "shared" and user.get("role") == "admin" and (user.get("assigned_scope") or "all").lower() != "all":
                return JSONResponse(
                    {"ok": False, "error": "Forbidden: scoped Admins cannot create shared subcategories across all sections."},
                    status_code=403,
                )
            scope_err = guard.check_admin_scope(user, "international" if scope == "international" else "indian")
            if scope_err:
                return scope_err
            res = repo.create_subcategory_only(
                category_id_or_name=cat_ref,
                name=name,
                description=description,
                scope=scope,
            )
            discovery_tm.broadcast({"event": "subcategory_created", **res})
            _log_act(user, request, "subcategory_created", f"Subcategory '{name}' under '{cat_ref}'")
            return JSONResponse({"ok": True, **res}, status_code=201 if res["created_subcategory"] else 200)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def get_business_ideas(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        qp = request.query_params
        req_limit = max(1, min(500, int(qp.get("limit", 50))))
        req_offset = max(0, int(qp.get("offset", 0)))
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_repo, user, qp.get("scale", "All"), req_limit, req_offset, section="india", repo=repo
        )
        acl = constraints.get("acl") or {}
        cat_err = check_subscription_filter_access(acl, qp.get("category", "All"), qp.get("subcategory", "All"))
        if cat_err:
            return cat_err
        res = repo.query_business_ideas_detailed(
            search=qp.get("search", ""),
            sector_filter=qp.get("sector", "All"),
            category_filter=qp.get("category", "All"),
            subcategory_filter=qp.get("subcategory", "All"),
            investment_filter=qp.get("investment", ""),
            location_filter=qp.get("location", ""),
            scale_filter=constraints["scale_filter"],
            record_source_filter=qp.get("record_source", "All"),
            approval_filter=qp.get("approval_status", "Approved"),
            limit=constraints["query_limit"],
            offset=constraints["query_offset"],
        )
        if acl.get("restricted"):
            allowed_cats = acl.get("allowed_cat_set") or set()
            allowed_pairs = acl.get("allowed_pair_set") or set()
            has_pairs = acl.get("allowed_pairs") is not None
            filtered_items = [
                it for it in (res.get("items") or [])
                if (
                    (not allowed_cats or str(it.get("category") or "").strip().lower() in allowed_cats)
                    and (
                        not has_pairs
                        or (str(it.get("category") or "").strip().lower(), str(it.get("subcategory") or "").strip().lower()) in allowed_pairs
                        or ("", str(it.get("subcategory") or "").strip().lower()) in allowed_pairs
                    )
                )
            ]
            res["items"] = filtered_items
            res["total"] = len(filtered_items)
            res["count"] = len(filtered_items)
        return JSONResponse(clamp_idea_results(res, constraints))

    async def create_business_idea(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ideas:manage_assigned", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        try:
            body: Dict[str, Any] = await request.json()
            category = str(body.get("category", "")).strip()
            subcategory = str(body.get("subcategory", "")).strip()
            business_name = str(body.get("business_name", "")).strip() or subcategory
            if not category or not subcategory:
                return JSONResponse(
                    {"ok": False, "error": "Both 'category' and 'subcategory' are required."},
                    status_code=400,
                )
            scope_err = guard.check_admin_scope(user, "indian", category=category)
            if scope_err:
                return scope_err

            payload = BusinessResearchPayload.model_validate(
                {
                    "scale_of_business": body.get("scale_of_business") or UNVERIFIED_MARKER,
                    "requirement_of_business": body.get("requirement_of_business") or UNVERIFIED_MARKER,
                    "investment_required": body.get("investment_required") or UNVERIFIED_MARKER,
                    "capital_investment": body.get("capital_investment") or UNVERIFIED_MARKER,
                    "source_of_finance": body.get("source_of_finance") or UNVERIFIED_MARKER,
                    "bank_loan_facilities": body.get("bank_loan_facilities") or UNVERIFIED_MARKER,
                    "government_policies": body.get("government_policies") or UNVERIFIED_MARKER,
                    "government_funds": body.get("government_funds") or UNVERIFIED_MARKER,
                    "financial_assistance": body.get("financial_assistance") or UNVERIFIED_MARKER,
                    "government_subsidies": body.get("government_subsidies") or UNVERIFIED_MARKER,
                    "documents_required": body.get("documents_required") or UNVERIFIED_MARKER,
                    "area": body.get("area") or UNVERIFIED_MARKER,
                    "location": body.get("location") or UNVERIFIED_MARKER,
                    "machinery_and_equipment": body.get("machinery_and_equipment") or UNVERIFIED_MARKER,
                    "raw_material_requirement": body.get("raw_material_requirement") or UNVERIFIED_MARKER,
                    "employment": body.get("employment") or UNVERIFIED_MARKER,
                    "skills_required": body.get("skills_required") or UNVERIFIED_MARKER,
                    "technology_required": body.get("technology_required") or UNVERIFIED_MARKER,
                    "ai_implementation": body.get("ai_implementation") or "No",
                    "robots_used": body.get("robots_used") or "No",
                }
            )
            validation = DataValidator().validate_payload(category, subcategory, payload)
            if not validation.is_valid:
                return JSONResponse(
                    {"ok": False, "error": "; ".join(validation.errors)},
                    status_code=400,
                )

            data = {
                "sr_no": str(body.get("sr_no", "")).strip(),
                "economic_sector": str(body.get("economic_sector", "")).strip(),
                "category": category,
                "subcategory": subcategory,
                "business_name": business_name,
                "business_description": str(body.get("business_description", "")).strip() or UNVERIFIED_MARKER,
                **validation.normalized_data,
            }
            approval_status = str(body.get("approval_status", "Approved")).strip()
            if approval_status not in {"Approved", "Pending", "Rejected"}:
                approval_status = "Approved"

            save_res = repo.save_generated_india_idea(
                data=data,
                verification_status=str(body.get("verification_status", "Verified")),
                approval_status=approval_status,
                record_source=str(body.get("record_source", "manual")),
                ai_provider=str(body.get("ai_provider", "manual")),
                ai_model=str(body.get("ai_model", "user_entry")),
                warnings=validation.warnings,
            )
            if save_res.get("duplicate"):
                return JSONResponse(
                    {"ok": False, "duplicate": True, "error": "Duplicate business idea already exists."},
                    status_code=409,
                )
            discovery_tm.broadcast({"event": "idea_saved", **save_res})
            _log_act(user, request, "idea_created", f"Created Indian idea #{save_res.get('idea_id')} ({business_name})")
            return JSONResponse({"ok": True, **save_res}, status_code=201)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def get_business_idea_detail(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:view_details")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        idea_id = int(request.path_params["idea_id"])
        item = repo.get_business_idea_by_id(idea_id)
        if item is None:
            return JSONResponse({"error": f"Business idea #{idea_id} not found."}, status_code=404)
        return JSONResponse(item)

    async def update_business_idea_endpoint(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ideas:manage_assigned", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        idea_id = int(request.path_params["idea_id"])
        existing = repo.get_business_idea_by_id(idea_id)
        if existing is None:
            return JSONResponse({"updated": False, "error": "Idea not found."}, status_code=404)
        scope_err = guard.check_admin_scope(user, "indian", category=str(existing.get("category") or ""))
        if scope_err:
            return scope_err
        body: Dict[str, Any] = await request.json()
        updated = repo.update_business_idea(idea_id, body)
        if not updated:
            return JSONResponse({"updated": False, "error": "Idea not found or no valid fields supplied."}, status_code=404)
        discovery_tm.broadcast({"event": "idea_updated", "idea_id": idea_id})
        _log_act(user, request, "idea_updated", f"Updated Indian idea #{idea_id}")
        return JSONResponse({"updated": True, "idea_id": idea_id})

    async def update_business_idea_approval(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ideas:manage_assigned", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        idea_id = int(request.path_params["idea_id"])
        existing = repo.get_business_idea_by_id(idea_id)
        if existing is None:
            return JSONResponse({"error": f"Idea #{idea_id} not found."}, status_code=404)
        scope_err = guard.check_admin_scope(user, "indian", category=str(existing.get("category") or ""))
        if scope_err:
            return scope_err
        body: Dict[str, Any] = await request.json()
        status = str(body.get("approval_status", "Approved"))
        try:
            ok = repo.update_idea_approval(idea_id, status)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if not ok:
            return JSONResponse({"error": f"Idea #{idea_id} not found."}, status_code=404)
        discovery_tm.broadcast({"event": "approval_updated", "idea_id": idea_id, "approval_status": status})
        _log_act(user, request, "idea_approval_updated", f"Idea #{idea_id} -> {status}")
        return JSONResponse({"updated": True, "idea_id": idea_id, "approval_status": status})

    async def ai_generate(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        body: Dict[str, Any] = await request.json()
        categories = body.get("categories") or ["Auto-Discover"]
        if isinstance(categories, str):
            categories = [c.strip() for c in categories.split(",") if c.strip()] or ["Auto-Discover"]
        sector_hint = str(body.get("sector", "")).strip()
        total_ideas = max(1, min(500, int(body.get("count", body.get("total_ideas", 3)))))
        provider = body.get("provider")
        model = body.get("model")
        enable_web = bool(body.get("enable_web_search", True))
        auto_approve = body.get("auto_approve_verified")

        started = discovery_tm.start_async(
            categories=categories,
            sector_hint=sector_hint,
            total_ideas=total_ideas,
            provider=provider,
            model=model,
            enable_web_search=enable_web,
            auto_approve_verified=auto_approve,
        )
        _log_act(user, request, "ai_discovery_started", f"count={total_ideas}, categories={categories}")
        return JSONResponse(
            {"started": started, "progress": asdict(discovery_tm.get_progress())},
            status_code=202 if started else 409,
        )

    async def ai_status(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        return JSONResponse(asdict(discovery_tm.get_progress()))

    async def ai_pause(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        discovery_tm.pause()
        return JSONResponse(asdict(discovery_tm.get_progress()))

    async def ai_resume(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        discovery_tm.resume()
        return JSONResponse(asdict(discovery_tm.get_progress()))

    async def ai_stop(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        discovery_tm.stop()
        return JSONResponse(asdict(discovery_tm.get_progress()))

    async def ai_logs(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="analytics:view_authorized", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        qp = request.query_params
        logs = repo.query_ai_research_logs(
            status_filter=qp.get("status", "All"),
            limit=max(1, min(500, int(qp.get("limit", 100)))),
        )
        return JSONResponse({"count": len(logs), "logs": logs})

    async def sync_logs(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="analytics:view_authorized", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        limit = max(1, min(500, int(request.query_params.get("limit", 100))))
        logs = repo.query_website_sync_logs(limit=limit)
        return JSONResponse({"count": len(logs), "logs": logs})

    async def create_backup(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="database:backup", roles=("super_admin",)
        )
        if denied:
            return denied
        info = repo.create_database_backup()
        discovery_tm.broadcast({"event": "database_backup", "filename": info["filename"]})
        _log_act(user, request, "database_backup_created", f"Backup {info['filename']}")
        return JSONResponse({"ok": True, **info}, status_code=201)

    async def list_backups(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="database:backup", roles=("super_admin",)
        )
        if denied:
            return denied
        return JSONResponse({"backups": repo.list_database_backups()})

    async def sse_events(request: Request) -> StreamingResponse:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied  # type: ignore[return-value]
        sub_q = discovery_tm.subscribe()

        async def event_stream():
            try:
                yield f"data: {json.dumps({'event': 'connected'})}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        payload = sub_q.get_nowait()
                        yield f"data: {json.dumps(payload)}\n\n"
                    except queue.Empty:
                        await asyncio.sleep(0.8)
            finally:
                discovery_tm.unsubscribe(sub_q)

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    # =========================================================================
    # SECTION 1: INDIAN BUSINESS IDEAS APIS (`indian_business_ideas` ONLY)
    # =========================================================================
    india_uploader = IndianExcelUploadService(repo=repo)
    intl_uploader = InternationalExcelUploadService(intl_db=intl_db, repo=repo) if intl_db else None

    async def india_statistics(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        data = await asyncio.to_thread(repo.get_india_statistics)
        clamped = await asyncio.to_thread(apply_user_stats_constraints, auth_repo, user, data, section="india", repo=repo)
        return JSONResponse(clamped)

    async def india_ideas(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        qp = request.query_params
        req_limit = max(1, min(500, int(qp.get("limit", 25))))
        req_offset = max(0, int(qp.get("offset", 0)))
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_repo, user, qp.get("scale", "All"), req_limit, req_offset, section="india", repo=repo
        )
        acl = constraints.get("acl") or {}
        cat_err = check_subscription_filter_access(acl, qp.get("category", "All"), qp.get("subcategory", "All"))
        if cat_err:
            return cat_err
        res = await asyncio.to_thread(
            repo.query_india_ideas_filtered,
            search=qp.get("search", ""),
            sector_filter=qp.get("sector", "All"),
            category_filter=qp.get("category", "All"),
            subcategory_filter=qp.get("subcategory", "All"),
            state_filter=qp.get("state", "All"),
            city_filter=qp.get("city", "All"),
            location_filter=qp.get("location", ""),
            investment_filter=qp.get("investment", ""),
            area_filter=qp.get("area", ""),
            source_of_finance_filter=qp.get("source_of_finance", ""),
            technology_filter=qp.get("technology", ""),
            business_type_filter=qp.get("business_type", "All"),
            scale_filter=constraints["scale_filter"],
            ai_filter=qp.get("ai", "All"),
            robots_filter=qp.get("robots", "All"),
            sort_by=qp.get("sort_by", "id"),
            sort_dir=qp.get("sort_dir", "desc"),
            limit=constraints["query_limit"],
            offset=constraints["query_offset"],
            allowed_categories=acl.get("allowed_categories"),
            allowed_pairs=acl.get("allowed_pairs"),
        )
        return JSONResponse(clamp_idea_results(res, constraints))

    async def india_idea_detail(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:view_details")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        idea_id = int(request.path_params["idea_id"])
        item = await asyncio.to_thread(repo.get_business_idea_by_id, idea_id)
        if item is None:
            return JSONResponse({"error": f"Indian business idea #{idea_id} not found."}, status_code=404)
        acl = await asyncio.to_thread(resolve_subscription_acl, auth_repo, user, section="india", repo=repo)
        rec_err = check_idea_record_access(acl, item, section="india")
        if rec_err:
            return rec_err
        return JSONResponse(item)

    async def india_categories(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        qp = request.query_params
        sector = qp.get("sector", "All")
        include_locked = qp.get("include_locked", "").lower() in {"1", "true", "yes"}
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_repo, user, qp.get("scale", "All"), 500, 0, section="india", repo=repo
        )
        acl = constraints.get("acl") or {}
        query_scale = "All" if (include_locked and acl.get("restricted")) else constraints["scale_filter"]
        cats = await asyncio.to_thread(
            repo.query_india_categories,
            sector_filter=sector,
            scale_filter=query_scale,
        )
        clamped = await asyncio.to_thread(
            apply_user_category_constraints,
            auth_repo,
            user,
            cats,
            section="india",
            repo=repo,
            include_locked=include_locked,
        )
        return JSONResponse({"count": len(clamped), "categories": clamped, "allowed_scale": constraints.get("allowed_scale", "All")})

    async def india_subcategories(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        qp = request.query_params
        sector = qp.get("sector", "All")
        cat = qp.get("category", "All")
        search = qp.get("search", "")
        include_locked = qp.get("include_locked", "").lower() in {"1", "true", "yes"}
        limit = max(1, min(50000, int(qp.get("limit", 200))))
        offset = max(0, int(qp.get("offset", 0)))
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_repo, user, qp.get("scale", "All"), limit, offset, section="india", repo=repo
        )
        acl = constraints.get("acl") or {}
        cat_err = check_subscription_filter_access(acl, category=cat)
        if cat_err:
            return cat_err
        if include_locked and acl.get("restricted") and cat and cat != "All":
            all_res = await asyncio.to_thread(
                repo.query_india_subcategories_paginated,
                sector_filter=sector,
                category_filter=cat,
                search="",
                limit=5000,
                offset=0,
                scale_filter=constraints["scale_filter"],
            )
            annotated = annotate_subcategory_list_with_acl(all_res.get("subcategories") or [], acl, category_name=cat, search=search)
            return JSONResponse(annotated)
        res = await asyncio.to_thread(
            repo.query_india_subcategories_paginated,
            sector_filter=sector,
            category_filter=cat,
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

    async def india_locations(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        locs = await asyncio.to_thread(repo.query_india_locations)
        return JSONResponse(locs)

    async def india_filter_options(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        opts = await asyncio.to_thread(repo.get_india_filter_options)
        return JSONResponse(opts)

    async def india_validate(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="excel:import", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        scope_err = guard.check_admin_scope(user, "indian")
        if scope_err:
            return scope_err
        try:
            form = await request.form()
            upload_file = form.get("file")
            if upload_file is None:
                return JSONResponse({"ok": False, "error": "No 'file' field provided in multipart form."}, status_code=400)
            try:
                file_bytes = await upload_file.read()
                filename = getattr(upload_file, "filename", "indian_upload.xlsx") or "indian_upload.xlsx"
            finally:
                await upload_file.close()
            res = await asyncio.to_thread(india_uploader.validate_upload, file_bytes, filename)
            return JSONResponse(res, status_code=200)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def india_upload(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="excel:import", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        scope_err = guard.check_admin_scope(user, "indian")
        if scope_err:
            return scope_err
        try:
            form = await request.form()
            upload_file = form.get("file")
            if upload_file is None:
                return JSONResponse({"ok": False, "error": "No 'file' field provided in multipart form."}, status_code=400)
            try:
                file_bytes = await upload_file.read()
                filename = getattr(upload_file, "filename", "indian_upload.xlsx") or "indian_upload.xlsx"
            finally:
                await upload_file.close()
            res = await asyncio.to_thread(india_uploader.process_upload, file_bytes, filename)
            discovery_tm.broadcast({"event": "indian_excel_uploaded", **res})
            _log_act(user, request, "excel_uploaded", f"Indian Excel '{filename}' inserted={res.get('inserted_count', 0)}")
            return JSONResponse(res, status_code=201)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def india_export(request: Request) -> Response:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="excel:export", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        scope_err = guard.check_admin_scope(user, "indian")
        if scope_err:
            return scope_err
        qp = request.query_params
        xlsx_bytes = await asyncio.to_thread(
            india_uploader.export_to_bytes,
            search=qp.get("search", ""),
            sector_filter=qp.get("sector", "All"),
            category_filter=qp.get("category", "All"),
            subcategory_filter=qp.get("subcategory", "All"),
            state_filter=qp.get("state", "All"),
            city_filter=qp.get("city", "All"),
            location_filter=qp.get("location", ""),
            investment_filter=qp.get("investment", ""),
            area_filter=qp.get("area", ""),
            source_of_finance_filter=qp.get("source_of_finance", ""),
            technology_filter=qp.get("technology", ""),
            business_type_filter=qp.get("business_type", "All"),
            scale_filter=qp.get("scale", "All"),
            ai_filter=qp.get("ai", "All"),
            robots_filter=qp.get("robots", "All"),
            batch_id=qp.get("batch_id", ""),
            sort_by=qp.get("sort_by", "id"),
            sort_dir=qp.get("sort_dir", "desc"),
        )
        _log_act(user, request, "excel_exported", "Exported Indian Business Ideas Excel")
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="indian_business_ideas_export.xlsx"'},
        )

    async def india_filtered_export(request: Request) -> Response:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        qp = request.query_params
        has_filter = any(
            (qp.get(k) or "").strip() not in {"", "All"}
            for k in (
                "search", "sector", "category", "subcategory", "state", "city",
                "location", "investment", "area", "source_of_finance", "technology",
                "business_type", "scale", "ai", "robots",
            )
        )
        constraints = await asyncio.to_thread(
            resolve_user_idea_constraints, auth_repo, user, qp.get("scale", "All"), 250000, 0, section="india", repo=repo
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
            india_uploader.export_to_bytes,
            search=qp.get("search", ""),
            sector_filter=qp.get("sector", "All"),
            category_filter=qp.get("category", "All"),
            subcategory_filter=qp.get("subcategory", "All"),
            state_filter=qp.get("state", "All"),
            city_filter=qp.get("city", "All"),
            location_filter=qp.get("location", ""),
            investment_filter=qp.get("investment", ""),
            area_filter=qp.get("area", ""),
            source_of_finance_filter=qp.get("source_of_finance", ""),
            technology_filter=qp.get("technology", ""),
            business_type_filter=qp.get("business_type", "All"),
            scale_filter=constraints["scale_filter"],
            ai_filter=qp.get("ai", "All"),
            robots_filter=qp.get("robots", "All"),
            sort_by=qp.get("sort_by", "id"),
            sort_dir=qp.get("sort_dir", "desc"),
            limit=constraints["query_limit"],
            allowed_categories=acl.get("allowed_categories"),
            allowed_pairs=acl.get("allowed_pairs"),
        )
        _log_act(user, request, "filtered_excel_downloaded", "Downloaded filtered Indian Business Ideas Excel")
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="indian_filtered_business_ideas.xlsx"'},
        )

    # =========================================================================
    # SECTION 2: OUTSIDE INDIA STATISTICS & EXCEL UPLOAD (`international_business_ideas` ONLY)
    # =========================================================================
    async def international_statistics(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "international")
        if sec_err:
            return sec_err
        if intl_db is None:
            return JSONResponse({"total_international_ideas": 0})
        data = await asyncio.to_thread(intl_db.get_international_statistics)
        clamped = await asyncio.to_thread(
            apply_user_stats_constraints, auth_repo, user, data, section="international", intl_db=intl_db
        )
        return JSONResponse(clamped)

    async def international_validate(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="excel:import", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        scope_err = guard.check_admin_scope(user, "international")
        if scope_err:
            return scope_err
        if intl_uploader is None:
            return JSONResponse({"ok": False, "error": "International database not configured."}, status_code=500)
        try:
            form = await request.form()
            upload_file = form.get("file")
            if upload_file is None:
                return JSONResponse({"ok": False, "error": "No 'file' field provided in multipart form."}, status_code=400)
            try:
                file_bytes = await upload_file.read()
                filename = getattr(upload_file, "filename", "international_upload.xlsx") or "international_upload.xlsx"
            finally:
                await upload_file.close()
            res = await asyncio.to_thread(intl_uploader.validate_upload, file_bytes, filename)
            return JSONResponse(res, status_code=200)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def international_upload(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="excel:import", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        scope_err = guard.check_admin_scope(user, "international")
        if scope_err:
            return scope_err
        if intl_uploader is None:
            return JSONResponse({"ok": False, "error": "International database not configured."}, status_code=500)
        try:
            form = await request.form()
            upload_file = form.get("file")
            if upload_file is None:
                return JSONResponse({"ok": False, "error": "No 'file' field provided in multipart form."}, status_code=400)
            try:
                file_bytes = await upload_file.read()
                filename = getattr(upload_file, "filename", "international_upload.xlsx") or "international_upload.xlsx"
            finally:
                await upload_file.close()
            res = await asyncio.to_thread(intl_uploader.process_upload, file_bytes, filename)
            discovery_tm.broadcast({"event": "international_excel_uploaded", **res})
            _log_act(user, request, "excel_uploaded", f"International Excel '{filename}' inserted={res.get('inserted_count', 0)}")
            return JSONResponse(res, status_code=201)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def uploads_history(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="analytics:view_authorized", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        section = request.query_params.get("section", "All")
        limit = max(1, min(200, int(request.query_params.get("limit", 50))))
        history = await asyncio.to_thread(repo.query_upload_history, section=section, limit=limit)
        return JSONResponse({"count": len(history), "uploads": history})

    async def database_status(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        assert user is not None
        try:
            if request.url.path.endswith("/connect") and hasattr(repo, "invalidate_cache"):
                repo.invalidate_cache()
            status_data = await asyncio.to_thread(repo.get_database_and_sync_status)
            if "analytics:view_authorized" not in set(user.get("permissions") or []):
                status_data["recent_error_logs"] = []
            return JSONResponse(status_data)
        except Exception as exc:
            return JSONResponse(
                {
                    "connected": False,
                    "status": "Disconnected",
                    "database_name": get_settings().pg_database if get_settings().is_postgres else get_settings().mysql_database,
                    "response_time_ms": 0.0,
                    "message": f"Database status check failed: {exc}",
                    "website_sync_status": "DISCONNECTED",
                    "database_sync_status": "Disconnected",
                    "indian_dashboard_sync_status": "DISCONNECTED",
                    "international_dashboard_sync_status": "DISCONNECTED",
                    "excel_upload_status": "Unavailable",
                },
                status_code=200,
            )

    async def gdp_sectors(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        data = await asyncio.to_thread(repo.get_gdp_sectors_from_db)
        return JSONResponse(data)

    async def gdp_crosswalk(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "indian")
        if sec_err:
            return sec_err
        limit = max(1, min(20, int(request.query_params.get("limit", 8))))
        cw = await asyncio.to_thread(repo.get_gdp_crosswalk_from_db, limit_sectors=limit)
        return JSONResponse({"crosswalk": cw})

    async def benchmark_comparison(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, "all")
        if sec_err:
            return sec_err
        data = await asyncio.to_thread(repo.get_benchmark_from_db)
        return JSONResponse(data)

    def _fetch_category_side(source: str, category: str) -> Dict[str, Any]:
        src = (source or "india").strip().lower()
        if src in {"international", "out_of_india", "global"}:
            if intl_db is None:
                return {"found": False, "source": "international", "category": category, "total_ideas": 0}
            return intl_db.get_international_category_comparison_profile(category)
        return repo.get_india_category_comparison_profile(category)

    def _fetch_subcategory_side(source: str, subcategory: str, category: str) -> Dict[str, Any]:
        src = (source or "india").strip().lower()
        if src in {"international", "out_of_india", "global"}:
            if intl_db is None:
                return {"found": False, "source": "international", "category": category, "subcategory": subcategory, "total_ideas": 0}
            return intl_db.get_international_subcategory_comparison_profile(subcategory, category=category)
        return repo.get_india_subcategory_comparison_profile(subcategory, category=category)

    async def compare_categories(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        qp = request.query_params
        src_a = qp.get("source_a", "india")
        cat_a = qp.get("category_a", "")
        src_b = qp.get("source_b", "india")
        cat_b = qp.get("category_b", "")
        for s in (src_a, src_b):
            target = "international" if (s or "").strip().lower() in {"international", "out_of_india", "global"} else "indian"
            sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, target)
            if sec_err:
                return sec_err
        side_a, side_b = await asyncio.gather(
            asyncio.to_thread(_fetch_category_side, src_a, cat_a),
            asyncio.to_thread(_fetch_category_side, src_b, cat_b),
        )
        return JSONResponse({"side_a": side_a, "side_b": side_b})

    async def compare_subcategories(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        qp = request.query_params
        src_a = qp.get("source_a", "india")
        cat_a = qp.get("category_a", "All")
        sub_a = qp.get("subcategory_a", "")
        src_b = qp.get("source_b", "india")
        cat_b = qp.get("category_b", "All")
        sub_b = qp.get("subcategory_b", "")
        for s in (src_a, src_b):
            target = "international" if (s or "").strip().lower() in {"international", "out_of_india", "global"} else "indian"
            sec_err = await asyncio.to_thread(check_user_section_access, auth_repo, user, target)
            if sec_err:
                return sec_err
        side_a, side_b = await asyncio.gather(
            asyncio.to_thread(_fetch_subcategory_side, src_a, sub_a, cat_a),
            asyncio.to_thread(_fetch_subcategory_side, src_b, sub_b, cat_b),
        )
        return JSONResponse({"side_a": side_a, "side_b": side_b})

    # =========================================================================
    # DIRECT AI & WEB RESEARCH AUTOMATION ENGINE (NO INPUT EXCEL FILE)
    # =========================================================================
    async def direct_automation_status(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="analytics:view_authorized", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        return JSONResponse(
            {
                "ok": True,
                "mode": "direct_db",
                "assigned_scope": str(user.get("assigned_scope") or "all").lower(),
                "intl_configured": intl_db is not None,
                "batch": direct_auto_tm.get_batch_progress(),
                "summary": direct_auto_tm.get_summary(),
            }
        )

    async def direct_automation_rows(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="analytics:view_authorized", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        qp = request.query_params
        section_filter = (qp.get("section", "All") or "All").strip()
        search = (qp.get("search", "") or "").strip()
        status_filter = (qp.get("status", "All") or "All").strip()
        limit = max(1, min(200, int(qp.get("limit", 50))))
        offset = max(0, int(qp.get("offset", 0)))

        data = direct_auto_tm.list_jobs(
            section=section_filter,
            status=status_filter,
            search=search,
            limit=limit,
            offset=offset,
        )
        return JSONResponse(
            {
                "ok": True,
                "mode": "direct_db",
                "total": data["total"],
                "rows": data["rows"],
                "summary": data["summary"],
            }
        )

    async def direct_automation_research(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        try:
            body: Dict[str, Any] = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "Invalid JSON body."}, status_code=400)

        raw_rows = body.get("rows")
        if raw_rows is None and any(k in body for k in ("category", "subcategory", "section")):
            raw_rows = [body]
        if not isinstance(raw_rows, list) or not raw_rows:
            return JSONResponse(
                {"ok": False, "error": "Provide Category, Subcategory, and Target Section (India Ideas or Global Ideas)."},
                status_code=400,
            )

        clean_rows: List[Dict[str, Any]] = []
        default_sec = body.get("section", "india")
        default_country = str(body.get("country", "")).strip()
        for idx, r in enumerate(raw_rows, start=1):
            row_dict = r if isinstance(r, dict) else {}
            cat = str(row_dict.get("category", "")).strip()
            sub = str(row_dict.get("subcategory", "")).strip()
            section = normalize_target_section(row_dict.get("section") or default_sec)
            country = str(row_dict.get("country") or default_country).strip()
            if not (cat and sub):
                return JSONResponse(
                    {"ok": False, "error": f"Item {idx} requires non-empty Category and Subcategory."},
                    status_code=400,
                )
            scope_target = "international" if section == "international" else "indian"
            scope_err = guard.check_admin_scope(user, scope_target, category=cat)
            if scope_err:
                return scope_err
            if section == "international" and intl_db is None:
                return JSONResponse({"ok": False, "error": "Global database is not configured."}, status_code=500)
            clean_rows.append(
                {
                    "job_id": row_dict.get("job_id") or row_dict.get("row_number"),
                    "section": section,
                    "category": cat,
                    "subcategory": sub,
                    "country": country,
                }
            )

        auto_search = bool(body.get("auto_search", True))
        res = direct_auto_tm.enqueue_rows(
            rows=clean_rows,
            auto_search=auto_search,
            provider=body.get("provider"),
            model=body.get("model"),
            enable_web_search=bool(body.get("enable_web_search", True)),
        )
        _log_act(
            user,
            request,
            "direct_automation_queued",
            f"Queued {len(clean_rows)} direct research job(s) (auto_search={auto_search}, started={res.get('started')})",
        )
        return JSONResponse(
            {
                "ok": True,
                "mode": "direct_db",
                **res,
                "summary": direct_auto_tm.get_summary(),
            },
            status_code=202 if res.get("started") else 200,
        )

    async def direct_automation_run(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        try:
            body: Dict[str, Any] = await request.json()
        except Exception:
            body = {}
        started = direct_auto_tm.start_pending(
            provider=body.get("provider"),
            model=body.get("model"),
            enable_web_search=bool(body.get("enable_web_search", True)),
        )
        discovery_tm.broadcast({"event": "excel_automation_updated", "source": "direct_automation"})
        return JSONResponse(
            {"ok": True, "started": started, "batch": direct_auto_tm.get_batch_progress()},
            status_code=202 if started else 200,
        )

    async def direct_automation_batch_action(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ai:run", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        action = str(request.path_params.get("action", "")).strip().lower()
        if action == "pause":
            direct_auto_tm.pause()
        elif action == "resume":
            direct_auto_tm.resume()
        elif action == "stop":
            direct_auto_tm.stop()
        else:
            return JSONResponse({"ok": False, "error": f"Unknown action: {action}"}, status_code=400)
        discovery_tm.broadcast({"event": "excel_automation_updated", "source": "direct_automation"})
        return JSONResponse({"ok": True, "batch": direct_auto_tm.get_batch_progress()})

    async def import_export_list(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        qp = request.query_params
        res = await asyncio.to_thread(
            repo.query_import_export_records,
            department=qp.get("department", "All"),
            trade_type=qp.get("trade_type", "All"),
            search=qp.get("search", ""),
            hs_code=qp.get("hs_code", ""),
            period=qp.get("period", "All"),
            region=qp.get("region", "All"),
            limit=max(1, min(2000, int(qp.get("limit", 500)))),
            offset=max(0, int(qp.get("offset", 0))),
        )
        return JSONResponse(json.loads(json.dumps({"ok": True, **res}, default=str)))

    async def import_export_create(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        try:
            body: Any = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "Invalid JSON body."}, status_code=400)

        actor = str((user or {}).get("email") or "portal_user")
        try:
            if isinstance(body, dict) and isinstance(body.get("records"), list):
                res = await asyncio.to_thread(
                    repo.bulk_insert_import_export_records,
                    body["records"],
                    created_by=actor,
                )
                discovery_tm.broadcast({"event": "import_export_updated", "inserted": res.get("inserted", 0)})
                _log_act(user, request, "import_export_bulk_added", f"Bulk added {res.get('inserted', 0)} Import/Export records")
                return JSONResponse({"ok": True, **res}, status_code=201)

            if not isinstance(body, dict):
                return JSONResponse({"ok": False, "error": "Expected JSON object or {records: [...]}."}, status_code=400)

            created = await asyncio.to_thread(repo.create_import_export_record, body, created_by=actor)
            discovery_tm.broadcast({"event": "import_export_updated", "department": created.get("department"), "trade_type": created.get("trade_type")})
            _log_act(
                user,
                request,
                "import_export_added",
                f"Added {created.get('department')} {created.get('trade_type')} record: {created.get('commodity')}",
            )
            return JSONResponse({"ok": True, "item": created}, status_code=201)
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    async def import_export_upload(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        try:
            form = await request.form()
            upload_file = form.get("file")
            if upload_file is None:
                return JSONResponse({"ok": False, "error": "No 'file' provided in multipart form."}, status_code=400)
            default_dept = str(form.get("department") or "EIDB").strip().upper()
            default_flow = str(form.get("trade_type") or "Import").strip().capitalize()
            try:
                file_bytes = await upload_file.read()
                filename = str(getattr(upload_file, "filename", "trade_data.csv") or "trade_data.csv")
            finally:
                await upload_file.close()

            def _parse_and_insert() -> Dict[str, Any]:
                import csv
                import io

                rows_in: List[Dict[str, Any]] = []
                low_name = filename.lower()
                if low_name.endswith(".xlsx") or low_name.endswith(".xlsm"):
                    import openpyxl

                    wb = openpyxl.load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
                    ws = wb.active
                    iter_rows = list(ws.iter_rows(values_only=True))
                    if not iter_rows:
                        return {"inserted": 0, "failed_count": 0, "failed": []}
                    headers = [str(h or "").strip().lower().replace(" ", "_") for h in iter_rows[0]]
                    for raw_vals in iter_rows[1:]:
                        if not any(v is not None and str(v).strip() for v in raw_vals):
                            continue
                        rows_in.append({headers[i]: (raw_vals[i] if i < len(raw_vals) else "") for i in range(len(headers)) if headers[i]})
                else:
                    text = file_bytes.decode("utf-8-sig", errors="replace")
                    reader = csv.DictReader(io.StringIO(text))
                    for r in reader:
                        rows_in.append({str(k or "").strip().lower().replace(" ", "_"): v for k, v in r.items() if k})

                mapped: List[Dict[str, Any]] = []
                for r in rows_in:
                    mapped.append({
                        "department": r.get("department") or r.get("dept") or default_dept,
                        "trade_type": r.get("trade_type") or r.get("flow") or r.get("type") or default_flow,
                        "hs_code": r.get("hs_code") or r.get("hscode") or r.get("hs") or "",
                        "commodity": r.get("commodity") or r.get("product") or r.get("item") or "",
                        "partner_country": r.get("partner_country") or r.get("country") or r.get("partner") or "",
                        "region": r.get("region") or "Global",
                        "period": r.get("period") or r.get("year") or r.get("fy") or "FY 2025-26",
                        "value_usd_mn": r.get("value_usd_mn") or r.get("usd_mn") or r.get("value_usd") or 0,
                        "value_inr_cr": r.get("value_inr_cr") or r.get("inr_cr") or r.get("value_inr") or "",
                        "quantity": r.get("quantity") or r.get("qty") or "",
                        "yoy_growth_pct": r.get("yoy_growth_pct") or r.get("yoy") or r.get("growth") or 0,
                        "share_pct": r.get("share_pct") or r.get("share") or 0,
                        "dept_dimension": r.get("dept_dimension") or r.get("dimension") or r.get("category") or "",
                        "notes": r.get("notes") or r.get("remarks") or "",
                    })
                actor = str((user or {}).get("email") or "portal_upload")
                return repo.bulk_insert_import_export_records(mapped, created_by=actor)

            res = await asyncio.to_thread(_parse_and_insert)
            discovery_tm.broadcast({"event": "import_export_updated", "inserted": res.get("inserted", 0)})
            _log_act(user, request, "import_export_uploaded", f"Uploaded '{filename}' inserted={res.get('inserted', 0)}")
            return JSONResponse({"ok": True, **res}, status_code=201)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def import_export_update(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        record_id = int(request.path_params["record_id"])
        try:
            body: Dict[str, Any] = await request.json()
            updated = await asyncio.to_thread(repo.update_import_export_record, record_id, body)
            if updated is None:
                return JSONResponse({"ok": False, "error": f"Record #{record_id} not found."}, status_code=404)
            discovery_tm.broadcast({"event": "import_export_updated", "id": record_id})
            _log_act(user, request, "import_export_updated", f"Updated Import/Export record #{record_id}")
            return JSONResponse({"ok": True, "item": updated})
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    async def import_export_delete(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        record_id = int(request.path_params["record_id"])
        deleted = await asyncio.to_thread(repo.delete_import_export_record, record_id)
        if not deleted:
            return JSONResponse({"ok": False, "error": f"Record #{record_id} not found."}, status_code=404)
        discovery_tm.broadcast({"event": "import_export_updated", "deleted_id": record_id})
        _log_act(user, request, "import_export_deleted", f"Deleted Import/Export record #{record_id}")
        return JSONResponse({"ok": True, "deleted_id": record_id})

    async def import_export_export_csv(request: Request) -> Response:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        import csv
        import io

        qp = request.query_params
        res = await asyncio.to_thread(
            repo.query_import_export_records,
            department=qp.get("department", "All"),
            trade_type=qp.get("trade_type", "All"),
            search=qp.get("search", ""),
            period=qp.get("period", "All"),
            region=qp.get("region", "All"),
            limit=2000,
            offset=0,
        )
        buf = io.StringIO()
        cols = [
            "id", "department", "trade_type", "hs_code", "commodity",
            "partner_country", "region", "period", "value_usd_mn",
            "value_inr_cr", "quantity", "yoy_growth_pct", "share_pct",
            "dept_dimension", "notes", "created_at",
        ]
        writer = csv.DictWriter(buf, fieldnames=cols)
        writer.writeheader()
        for it in res.get("items", []):
            writer.writerow({c: it.get(c, "") for c in cols})
        return Response(
            content=buf.getvalue().encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="business_matrix_import_export.csv"'},
        )

    async def trade_portal_records(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        qp = request.query_params
        if qp.get("refresh") in {"1", "true", "yes"} and hasattr(repo, "invalidate_cache"):
            repo.invalidate_cache()
        raw_limit = qp.get("limit") or qp.get("per_page") or "100"
        limit_val = max(1, min(1000, int(raw_limit)))
        if "offset" in qp:
            offset_val = max(0, int(qp.get("offset", 0)))
        elif "page" in qp:
            offset_val = max(0, (max(1, int(qp.get("page", 1))) - 1) * limit_val)
        else:
            offset_val = 0
        res = await asyncio.to_thread(
            repo.query_trade_portal_records,
            flow=qp.get("flow") or qp.get("trade_type") or "Import",
            department=qp.get("department", "All"),
            hs_code=qp.get("hs_code", ""),
            year=qp.get("year", "All"),
            limit=limit_val,
            offset=offset_val,
        )
        return JSONResponse(json.loads(json.dumps({"ok": True, **res}, default=str)))

    async def trade_portal_export(request: Request) -> Response:
        _user, denied = await asyncio.to_thread(guard.require_user, request, permission="ideas:browse")
        if denied:
            return denied
        import csv
        import io

        qp = request.query_params
        res = await asyncio.to_thread(
            repo.query_trade_portal_records,
            flow=qp.get("flow", "Import"),
            department=qp.get("department", "All"),
            hs_code=qp.get("hs_code", ""),
            year=qp.get("year", "All"),
            limit=5000,
            offset=0,
        )
        flow_lbl = res.get("flow", "Import")
        val_header = f"{flow_lbl} Value (US $M)"
        cols = [
            "department", "hs_code", "financial_year", "chapter_name", "heading_name",
            "international_subheading", "classification_name", "value_usd_m",
            "share_pct", "yoy_growth_pct", "trade_quantity", "quantity_unit", "currency",
        ]
        headers = [
            "Department", "HS Code", "Year", "Chapter", "Heading",
            "International Subheading", "Classification", val_header,
            "Share (%)", "YoY Growth (%)", "Trade Quantity", "Quantity Unit", "Currency",
        ]
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        for it in res.get("items", []):
            writer.writerow([it.get(c, "") if it.get(c) is not None else "" for c in cols])
        return Response(
            content=buf.getvalue().encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="Business_Matrix_{flow_lbl}_Trade_Data.csv"'},
        )

    return [
        Route("/", serve_website_index, methods=["GET"]),
        Route("/app_data.js", serve_app_data, methods=["GET"]),
        Route("/live_matrix.js", serve_live_matrix_js, methods=["GET"]),
        Route("/auth_portal.js", serve_auth_portal_js, methods=["GET"]),
        Route("/business_matrix_bg.jpg", serve_bg_image, methods=["GET"]),
        Route("/knowletive_print_bg.jpg", serve_print_bg_image, methods=["GET"]),
        Route("/category_images/{filename:str}", serve_category_image, methods=["GET"]),
        Route("/legacy-portal", serve_legacy_portal, methods=["GET"]),
        Route("/api/dashboard/statistics", dashboard_statistics, methods=["GET"]),
        Route("/api/sectors", get_sectors, methods=["GET"]),
        Route("/api/categories", get_categories, methods=["GET"]),
        Route("/api/categories", create_category, methods=["POST"]),
        Route("/api/subcategories", get_subcategories, methods=["GET"]),
        Route("/api/subcategories", create_subcategory, methods=["POST"]),
        Route("/api/business-ideas", get_business_ideas, methods=["GET"]),
        Route("/api/business-ideas", create_business_idea, methods=["POST"]),
        Route("/api/business-ideas/{idea_id:int}", get_business_idea_detail, methods=["GET"]),
        Route("/api/business-ideas/{idea_id:int}", update_business_idea_endpoint, methods=["PUT"]),
        Route("/api/business-ideas/{idea_id:int}/approval", update_business_idea_approval, methods=["POST"]),
        Route("/api/india/ideas", india_ideas, methods=["GET"]),
        Route("/api/india/ideas/export", india_filtered_export, methods=["GET"]),
        Route("/api/india/ideas/{idea_id:int}", india_idea_detail, methods=["GET"]),
        Route("/api/india/statistics", india_statistics, methods=["GET"]),
        Route("/api/india/categories", india_categories, methods=["GET"]),
        Route("/api/india/subcategories", india_subcategories, methods=["GET"]),
        Route("/api/india/locations", india_locations, methods=["GET"]),
        Route("/api/india/filter-options", india_filter_options, methods=["GET"]),
        Route("/api/india/validate", india_validate, methods=["POST"]),
        Route("/api/india/upload", india_upload, methods=["POST"]),
        Route("/api/india/export", india_export, methods=["GET"]),
        Route("/api/international/statistics", international_statistics, methods=["GET"]),
        Route("/api/international/validate", international_validate, methods=["POST"]),
        Route("/api/international/upload", international_upload, methods=["POST"]),
        Route("/api/uploads/history", uploads_history, methods=["GET"]),
        Route("/api/database/status", database_status, methods=["GET"]),
        Route("/api/gdp-sectors", gdp_sectors, methods=["GET"]),
        Route("/api/gdp-crosswalk", gdp_crosswalk, methods=["GET"]),
        Route("/api/benchmark", benchmark_comparison, methods=["GET"]),
        Route("/api/compare/categories", compare_categories, methods=["GET"]),
        Route("/api/compare/subcategories", compare_subcategories, methods=["GET"]),
        Route("/api/ai/generate", ai_generate, methods=["POST"]),
        Route("/api/ai/status", ai_status, methods=["GET"]),
        Route("/api/ai/pause", ai_pause, methods=["POST"]),
        Route("/api/ai/resume", ai_resume, methods=["POST"]),
        Route("/api/ai/stop", ai_stop, methods=["POST"]),
        Route("/api/ai/logs", ai_logs, methods=["GET"]),
        Route("/api/sync-logs", sync_logs, methods=["GET"]),
        Route("/api/database/backup", create_backup, methods=["POST"]),
        Route("/api/database/backups", list_backups, methods=["GET"]),
        Route("/api/automation/status", direct_automation_status, methods=["GET"]),
        Route("/api/automation/rows", direct_automation_rows, methods=["GET"]),
        Route("/api/automation/research", direct_automation_research, methods=["POST"]),
        Route("/api/automation/run", direct_automation_run, methods=["POST"]),
        Route("/api/automation/batch/{action:str}", direct_automation_batch_action, methods=["POST"]),
        Route("/api/excel-automation/status", direct_automation_status, methods=["GET"]),
        Route("/api/excel-automation/rows", direct_automation_rows, methods=["GET"]),
        Route("/api/excel-automation/rows/update-and-sync", direct_automation_research, methods=["POST"]),
        Route("/api/excel-automation/run", direct_automation_run, methods=["POST"]),
        Route("/api/excel-automation/batch/{action:str}", direct_automation_batch_action, methods=["POST"]),
        Route("/api/import-export", import_export_list, methods=["GET"]),
        Route("/api/import-export", import_export_create, methods=["POST"]),
        Route("/api/import-export/upload", import_export_upload, methods=["POST"]),
        Route("/api/import-export/export", import_export_export_csv, methods=["GET"]),
        Route("/api/import-export/{record_id:int}", import_export_update, methods=["PUT"]),
        Route("/api/import-export/{record_id:int}", import_export_delete, methods=["DELETE"]),
        Route("/api/trade/records", trade_portal_records, methods=["GET"]),
        Route("/api/trade/export", trade_portal_export, methods=["GET"]),
        Route("/api/events", sse_events, methods=["GET"]),
    ]
