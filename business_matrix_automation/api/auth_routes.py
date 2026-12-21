"""Starlette routes and RBAC guards for Authentication, User Profile/Favourites, Admin, and Super Admin."""

from __future__ import annotations

import asyncio
import hmac
import json
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

from api.auth_service import (
    AuthError,
    AuthService,
    RateLimitError,
    create_builtin_captcha_challenge,
    create_google_oauth_state,
    hash_password,
    validate_email_address,
    validate_password_strength,
    verify_google_oauth_state,
    verify_password,
)
from config.international_settings import normalize_taxonomy_name
from config.settings import get_fresh_settings, get_settings, mask_secret
from database.auth_db import AuthRepository
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager


def resolve_subscription_acl(
    auth_repo: Optional[AuthRepository],
    user: Optional[Dict[str, Any]],
    section: str = "india",
    repo: Optional[IntegratedMatrixRepository] = None,
    intl_db: Optional[InternationalDatabaseManager] = None,
) -> Dict[str, Any]:
    """Compute category, (category, subcategory) pair, and scale ACLs for a user in a section."""
    sec_norm = "international" if str(section or "").strip().lower() in {"international", "global", "out_of_india"} else "india"
    unrestricted: Dict[str, Any] = {
        "restricted": False,
        "section": sec_norm,
        "allowed_scale": "All",
        "max_ideas": 0,
        "allowed_section": "all",
        "allowed_categories": None,
        "allowed_pairs": None,
        "allowed_cat_set": set(),
        "allowed_pair_set": set(),
        "raw_allowed_categories": [],
        "raw_allowed_subcategories": [],
    }
    if auth_repo is None or user is None or user.get("role") != "user" or int(user.get("id") or 0) <= 0:
        return unrestricted

    sub = auth_repo.get_subscription(int(user["id"]))
    allowed_scale = str(sub.get("allowed_scale") or "All").strip() or "All"
    max_ideas = max(0, int(sub.get("max_ideas") or 0))
    allowed_section = str(sub.get("allowed_section") or "all").strip().lower() or "all"
    raw_cats = [str(c or "").strip() for c in (sub.get("allowed_categories") or []) if str(c or "").strip()]
    raw_subs = list(sub.get("allowed_subcategories") or [])

    # Section-matched (category, subcategory) pairs
    sec_pairs: List[Tuple[str, str]] = []
    seen_pairs: set = set()
    for item in raw_subs:
        if not isinstance(item, dict):
            continue
        item_sec = str(item.get("section") or "").strip().lower()
        if item_sec and item_sec != sec_norm:
            continue
        cat = str(item.get("category") or "").strip()
        subcat = str(item.get("subcategory") or "").strip()
        if not subcat:
            continue
        pk = (cat.lower(), subcat.lower())
        if pk not in seen_pairs:
            seen_pairs.add(pk)
            sec_pairs.append((cat, subcat))

    # Fallback: if legacy/direct subscription set max_ideas > 0 without persisted pairs, pick deterministically
    if max_ideas > 0 and not sec_pairs:
        picked: List[Dict[str, str]] = []
        if sec_norm == "india" and repo is not None:
            picked = repo.pick_india_subcategories_for_subscription(
                categories_filter=raw_cats or None,
                scale_filter=allowed_scale,
                limit=max_ideas,
            )
        elif sec_norm == "international" and intl_db is not None:
            picked = intl_db.pick_international_subcategories_for_subscription(
                categories_filter=raw_cats or None,
                scale_filter=allowed_scale,
                limit=max_ideas,
            )
        for p in picked:
            cat = str(p.get("category") or "").strip()
            subcat = str(p.get("subcategory") or "").strip()
            if cat and subcat:
                pk = (cat.lower(), subcat.lower())
                if pk not in seen_pairs:
                    seen_pairs.add(pk)
                    sec_pairs.append((cat, subcat))

    raw_cat_set = {c.lower() for c in raw_cats}
    if max_ideas > 0 or raw_subs:
        # Intersect with raw_cats if specific categories were assigned
        if raw_cat_set:
            sec_pairs = [(c, s) for (c, s) in sec_pairs if not c or c.lower() in raw_cat_set]
        allowed_pairs: Optional[List[Tuple[str, str]]] = list(sec_pairs)
        eff_cats = list(dict.fromkeys(c for (c, _s) in allowed_pairs if c))
        if not eff_cats and raw_cats and not sec_pairs:
            # Assigned category had 0 matching scale pairs -> keep restricted empty
            eff_cats = []
        restricted = True
    elif raw_cat_set:
        allowed_pairs = None
        eff_cats = list(raw_cats)
        restricted = True
    else:
        allowed_pairs = None
        eff_cats = []
        restricted = False

    allowed_cat_list: Optional[List[str]] = eff_cats if restricted else None
    allowed_cat_set = {c.lower() for c in eff_cats} if restricted else set()
    allowed_pair_set = {(c.lower(), s.lower()) for (c, s) in (allowed_pairs or [])}
    return {
        "restricted": restricted,
        "section": sec_norm,
        "allowed_scale": allowed_scale,
        "max_ideas": max_ideas,
        "allowed_section": allowed_section,
        "allowed_categories": allowed_cat_list,
        "allowed_pairs": allowed_pairs,
        "allowed_cat_set": allowed_cat_set,
        "allowed_pair_set": allowed_pair_set,
        "raw_allowed_categories": raw_cats,
        "raw_allowed_subcategories": raw_subs,
    }


def check_subscription_filter_access(
    acl: Dict[str, Any],
    category: str = "All",
    subcategory: str = "All",
) -> Optional[JSONResponse]:
    """Return HTTP 403 JSONResponse if requested category or subcategory violates user's subscription ACL."""
    if not acl or not acl.get("restricted"):
        return None
    cat = str(category or "").strip()
    subcat = str(subcategory or "").strip()
    if cat and cat.lower() != "all":
        if cat.lower() not in (acl.get("allowed_cat_set") or set()):
            return JSONResponse(
                {
                    "ok": False,
                    "subscription_locked": True,
                    "locked_type": "category",
                    "locked_name": cat,
                    "error": f"Subscription locked: Category '{cat}' is not included in your subscription plan.",
                },
                status_code=403,
            )
    if subcat and subcat.lower() != "all":
        pairs = acl.get("allowed_pairs")
        if pairs is not None:
            cat_l = cat.lower() if (cat and cat.lower() != "all") else ""
            sub_l = subcat.lower()
            matched = any(
                (s.lower() == sub_l) and (not cat_l or not c or c.lower() == cat_l)
                for (c, s) in pairs
            )
            if not matched:
                return JSONResponse(
                    {
                        "ok": False,
                        "subscription_locked": True,
                        "locked_type": "subcategory",
                        "locked_name": subcat,
                        "error": f"Subscription locked: Subcategory '{subcat}' is not included in your subscription plan.",
                    },
                    status_code=403,
                )
    return None


def check_idea_record_access(
    acl: Dict[str, Any],
    row: Optional[Dict[str, Any]],
    section: str = "india",
) -> Optional[JSONResponse]:
    """Return HTTP 403 if an individual business idea record is outside the user's subscription ACL."""
    if not acl or row is None:
        return None
    allowed_scale = str(acl.get("allowed_scale") or "All").strip()
    if allowed_scale.lower() != "all":
        scale_col = "business_type" if section == "international" else "scale_of_business"
        row_scale = str(row.get(scale_col) or "").lower()
        if allowed_scale.lower() not in row_scale:
            return JSONResponse(
                {
                    "ok": False,
                    "subscription_locked": True,
                    "locked_type": "scale",
                    "error": f"Subscription locked: This idea requires {allowed_scale} Scale subscription access.",
                },
                status_code=403,
            )
    return check_subscription_filter_access(
        acl,
        category=str(row.get("category") or ""),
        subcategory=str(row.get("subcategory") or ""),
    )


def resolve_user_idea_constraints(
    auth_repo: Optional[AuthRepository],
    user: Optional[Dict[str, Any]],
    scale_filter: str,
    limit: int,
    offset: int,
    section: str = "india",
    repo: Optional[IntegratedMatrixRepository] = None,
    intl_db: Optional[InternationalDatabaseManager] = None,
) -> Dict[str, Any]:
    """Compute effective scale filter, category/subcategory ACL, and query limit from subscription."""
    acl = resolve_subscription_acl(auth_repo, user, section=section, repo=repo, intl_db=intl_db)
    allowed_scale = str(acl.get("allowed_scale") or "All")
    max_ideas = int(acl.get("max_ideas") or 0)
    eff_scale = allowed_scale if allowed_scale.lower() != "all" else scale_filter
    # When pair/category ACLs enforce access at DB level, do not artificially chop ideas inside an allowed subcategory
    apply_row_cap = (max_ideas > 0) and (acl.get("allowed_pairs") is None)
    if apply_row_cap:
        if offset >= max_ideas:
            return {
                "scale_filter": eff_scale,
                "query_limit": 1,
                "query_offset": 0,
                "max_ideas": max_ideas,
                "allowed_scale": allowed_scale,
                "exhausted": True,
                "apply_row_cap": True,
                "acl": acl,
            }
        eff_limit = min(limit, max_ideas - offset)
    else:
        eff_limit = limit
    return {
        "scale_filter": eff_scale,
        "query_limit": eff_limit,
        "query_offset": offset,
        "max_ideas": max_ideas,
        "allowed_scale": allowed_scale,
        "exhausted": False,
        "apply_row_cap": apply_row_cap,
        "acl": acl,
    }


def clamp_idea_results(res: Dict[str, Any], constraints: Dict[str, Any]) -> Dict[str, Any]:
    """Attach subscription metadata and clamp rows only when legacy row-level cap applies."""
    max_ideas = int(constraints.get("max_ideas") or 0)
    allowed_scale = str(constraints.get("allowed_scale") or "All")
    acl = constraints.get("acl") or {}
    if constraints.get("apply_row_cap") and max_ideas > 0:
        actual_total = int(res.get("total") or 0)
        res["total"] = min(actual_total, max_ideas)
        if constraints.get("exhausted"):
            res["items"] = []
        else:
            res["items"] = (res.get("items") or [])[: int(constraints.get("query_limit") or 0)]
        res["count"] = len(res["items"])
        res["idea_limit"] = max_ideas
    elif max_ideas > 0:
        res["subcategory_limit"] = max_ideas
    res["allowed_scale"] = allowed_scale
    if acl.get("restricted"):
        res["allowed_categories"] = acl.get("allowed_categories") or []
    return res


def apply_user_stats_constraints(
    auth_repo: Optional[AuthRepository],
    user: Optional[Dict[str, Any]],
    stats_dict: Dict[str, Any],
    section: str = "india",
    repo: Optional[IntegratedMatrixRepository] = None,
    intl_db: Optional[InternationalDatabaseManager] = None,
) -> Dict[str, Any]:
    """Compute dashboard KPI statistics scoped to the user's subscribed categories, subcategories & scale."""
    out = dict(stats_dict or {})
    if auth_repo is None or user is None or user.get("role") != "user" or int(user.get("id") or 0) <= 0:
        return out
    acl = resolve_subscription_acl(auth_repo, user, section=section, repo=repo, intl_db=intl_db)
    allowed_scale = str(acl.get("allowed_scale") or "All").strip() or "All"
    allowed_section = str(acl.get("allowed_section") or "all").strip().lower() or "all"
    max_ideas = max(0, int(acl.get("max_ideas") or 0))
    out["plan_allowed_scale"] = allowed_scale
    out["plan_allowed_section"] = allowed_section
    out["plan_max_ideas"] = max_ideas
    out["plan_allowed_categories"] = acl.get("allowed_categories")
    out["plan_allowed_subcategories_count"] = len(acl.get("allowed_pairs") or []) if acl.get("allowed_pairs") is not None else 0

    if acl.get("restricted"):
        allowed_cats = acl.get("allowed_categories") or []
        allowed_pairs = acl.get("allowed_pairs")
        sec_norm = acl.get("section") or "india"
        exact_ideas = None
        exact_subs = len(allowed_pairs) if allowed_pairs is not None else None
        if sec_norm == "india" and repo is not None:
            q_res = repo.query_india_ideas_filtered(
                scale_filter=allowed_scale if allowed_scale.lower() != "all" else "All",
                limit=1,
                offset=0,
                allowed_categories=allowed_cats,
                allowed_pairs=allowed_pairs,
            )
            exact_ideas = int(q_res.get("total") or 0)
            if exact_subs is None:
                sub_res = repo.query_india_subcategories_paginated(
                    scale_filter=allowed_scale if allowed_scale.lower() != "all" else "All",
                    limit=1,
                    offset=0,
                    allowed_categories=allowed_cats,
                )
                exact_subs = int(sub_res.get("total") or 0)
        elif sec_norm == "international" and intl_db is not None:
            q_res = intl_db.query_international_ideas_paginated(
                scale_filter=allowed_scale if allowed_scale.lower() != "all" else "All",
                limit=1,
                offset=0,
                allowed_categories=allowed_cats,
                allowed_pairs=allowed_pairs,
            )
            exact_ideas = int(q_res.get("total") or 0)
            if exact_subs is None:
                sub_res = intl_db.query_subcategories_paginated(
                    scale_filter=allowed_scale if allowed_scale.lower() != "all" else "All",
                    limit=1,
                    offset=0,
                    allowed_categories=allowed_cats,
                )
                exact_subs = int(sub_res.get("total") or 0)

        out["total_categories"] = len(allowed_cats)
        if exact_subs is not None:
            out["total_subcategories"] = exact_subs
        if exact_ideas is not None:
            for key in ("total_indian_ideas", "total_ideas", "total_business_ideas", "total_international_ideas", "total_investment_opportunities", "investment_opportunities", "approved_ideas"):
                if key in out:
                    out[key] = exact_ideas
            out["recently_added_count"] = min(int(out.get("recently_added_count") or exact_ideas), exact_ideas)
            if isinstance(out.get("recently_added_ideas"), list):
                out["recently_added_ideas"] = out["recently_added_ideas"][:exact_ideas]
        if isinstance(out.get("top_categories"), list):
            cat_set = acl.get("allowed_cat_set") or set()
            out["top_categories"] = [
                tc for tc in out["top_categories"]
                if isinstance(tc, dict) and str(tc.get("category") or "").strip().lower() in cat_set
            ]
        if isinstance(out.get("scales"), list) and allowed_scale.lower() != "all":
            clamped_scales = [
                sc for sc in out["scales"]
                if isinstance(sc, dict) and allowed_scale.lower() in str(sc.get("scale") or "").lower()
            ]
            if exact_ideas is not None and clamped_scales:
                clamped_scales = [dict(sc, count=exact_ideas) if i == 0 else sc for i, sc in enumerate(clamped_scales)]
            out["scales"] = clamped_scales or [{"scale": allowed_scale, "count": int(exact_ideas or 0)}]
        return out

    if max_ideas > 0:
        for key in (
            "total_indian_ideas",
            "total_ideas",
            "total_business_ideas",
            "total_international_ideas",
            "total_investment_opportunities",
            "investment_opportunities",
            "approved_ideas",
            "ai_enabled_ideas",
            "ai_enabled",
            "robots_used",
            "total_subcategories",
            "recently_added_count",
            "micro_cnt",
            "small_cnt",
            "med_cnt",
        ):
            if key in out and isinstance(out[key], (int, float)):
                out[key] = min(int(out[key]), max_ideas)
        if isinstance(out.get("recently_added_ideas"), list):
            out["recently_added_ideas"] = out["recently_added_ideas"][:max_ideas]
        if isinstance(out.get("top_categories"), list):
            clamped_tc: List[Dict[str, Any]] = []
            for tc in out["top_categories"]:
                if isinstance(tc, dict):
                    item = dict(tc)
                    for ck in ("total", "micro", "small", "medium", "ai", "robots"):
                        if ck in item and isinstance(item[ck], (int, float)):
                            item[ck] = min(int(item[ck]), max_ideas)
                    clamped_tc.append(item)
            out["top_categories"] = clamped_tc
        if isinstance(out.get("scales"), list):
            clamped_scales2: List[Dict[str, Any]] = []
            for sc in out["scales"]:
                if isinstance(sc, dict):
                    sc_name = str(sc.get("scale") or "").strip().lower()
                    if allowed_scale.lower() != "all" and sc_name and allowed_scale.lower() not in sc_name:
                        continue
                    item = dict(sc)
                    if "count" in item and isinstance(item["count"], (int, float)):
                        item["count"] = min(int(item["count"]), max_ideas)
                    clamped_scales2.append(item)
            out["scales"] = clamped_scales2 or [
                {"scale": allowed_scale if allowed_scale.lower() != "all" else "Allowed", "count": min(int(out.get("total_indian_ideas") or out.get("total_international_ideas") or max_ideas), max_ideas)}
            ]
    return out


def apply_user_category_constraints(
    auth_repo: Optional[AuthRepository],
    user: Optional[Dict[str, Any]],
    categories: List[Dict[str, Any]],
    section: str = "india",
    repo: Optional[IntegratedMatrixRepository] = None,
    intl_db: Optional[InternationalDatabaseManager] = None,
    include_locked: bool = False,
) -> List[Dict[str, Any]]:
    """Annotate categories with locked state & authorized subcategory/idea counts per user subscription."""
    acl = resolve_subscription_acl(auth_repo, user, section=section, repo=repo, intl_db=intl_db)
    if not acl.get("restricted"):
        return [dict(c, locked=False) for c in categories]

    allowed_cat_set = acl.get("allowed_cat_set") or set()
    allowed_pairs = acl.get("allowed_pairs")
    allowed_scale = str(acl.get("allowed_scale") or "All")
    pairs_by_cat: Dict[str, List[Tuple[str, str]]] = {}
    if allowed_pairs is not None:
        for cat, subcat in allowed_pairs:
            pairs_by_cat.setdefault(cat.lower(), []).append((cat, subcat))

    out: List[Dict[str, Any]] = []
    for cat_row in categories:
        row = dict(cat_row)
        cat_name = str(row.get("category") or row.get("name") or "").strip()
        cat_l = cat_name.lower()
        is_allowed = cat_l in allowed_cat_set
        if not is_allowed:
            if not include_locked:
                continue
            row["locked"] = True
            row["authorized_subcategories_count"] = 0
            row["authorized_ideas_count"] = 0
            out.append(row)
            continue

        row["locked"] = False
        cat_pairs = pairs_by_cat.get(cat_l)
        if cat_pairs is not None:
            row["authorized_subcategories_count"] = len(cat_pairs)
            row["subcategories_count"] = len(cat_pairs)
            # Compute exact idea count across authorized subcategories & scale in this category
            if section == "india" and repo is not None:
                cnt_res = repo.query_india_ideas_filtered(
                    category_filter=cat_name,
                    scale_filter=allowed_scale if allowed_scale.lower() != "all" else "All",
                    limit=1,
                    offset=0,
                    allowed_pairs=cat_pairs,
                )
                exact_cnt = int(cnt_res.get("total") or 0)
                row["authorized_ideas_count"] = exact_cnt
                row["total_ideas"] = exact_cnt
                row["business_ideas_count"] = exact_cnt
            elif section == "international" and intl_db is not None:
                cnt_res = intl_db.query_international_ideas_paginated(
                    category_filter=cat_name,
                    scale_filter=allowed_scale if allowed_scale.lower() != "all" else "All",
                    limit=1,
                    offset=0,
                    allowed_pairs=cat_pairs,
                )
                exact_cnt = int(cnt_res.get("total") or 0)
                row["authorized_ideas_count"] = exact_cnt
                row["international_ideas_count"] = exact_cnt
                row["total_ideas"] = exact_cnt
        out.append(row)
    return out


def check_user_section_access(
    auth_repo: Optional[AuthRepository],
    user: Optional[Dict[str, Any]],
    target_section: str,
) -> Optional[JSONResponse]:
    """Enforce subscription status/section access for users and assigned_scope for admins."""
    if auth_repo is None or user is None or int(user.get("id") or 0) <= 0:
        return None
    role = str(user.get("role") or "").strip().lower()
    target = str(target_section or "").strip().lower()
    if role == "admin":
        scope = str(user.get("assigned_scope") or "all").strip().lower() or "all"
        if scope in {"indian", "india"} and target in {"international", "all"}:
            return JSONResponse(
                {"ok": False, "error": "Forbidden: your Admin scope is restricted to Indian business ideas only."},
                status_code=403,
            )
        if scope in {"international", "global", "out_of_india"} and target in {"indian", "all"}:
            return JSONResponse(
                {"ok": False, "error": "Forbidden: your Admin scope is restricted to Global business ideas only."},
                status_code=403,
            )
        return None
    if role != "user":
        return None

    sub = auth_repo.get_subscription(int(user["id"]))
    sub_status = str(sub.get("status") or "active").strip().lower()
    if sub_status in {"suspended", "inactive", "expired", "cancelled"}:
        return JSONResponse(
            {
                "ok": False,
                "subscription_inactive": True,
                "subscription_status": sub_status,
                "error": f"Your subscription status is {sub_status.title()}. Access is restricted until restored by Super Admin.",
            },
            status_code=403,
        )
    allowed = str(sub.get("allowed_section") or "all").strip().lower() or "all"
    if allowed == "indian" and target in {"international", "all"}:
        return JSONResponse(
            {"ok": False, "error": "Forbidden: your subscription allows India Ideas only."},
            status_code=403,
        )
    if allowed == "international" and target in {"indian", "all"}:
        return JSONResponse(
            {"ok": False, "error": "Forbidden: your subscription allows Global Ideas only."},
            status_code=403,
        )
    return None


def annotate_subcategory_list_with_acl(
    rows: List[Dict[str, Any]],
    acl: Dict[str, Any],
    category_name: str = "All",
    search: str = "",
) -> Dict[str, Any]:
    """Annotate subcategories in a category with `locked` state without exposing idea rows."""
    allowed_pairs = acl.get("allowed_pairs") if acl else None
    allowed_pair_set = acl.get("allowed_pair_set") if acl else set()
    cat_l = str(category_name or "").strip().lower()
    search_l = str(search or "").strip().lower()
    annotated: List[Dict[str, Any]] = []
    auth_cnt = 0
    locked_cnt = 0
    for row in rows:
        item = dict(row)
        sub_name = str(item.get("subcategory") or item.get("name") or "").strip()
        row_cat = str(item.get("category") or category_name or "").strip()
        row_cat_l = row_cat.lower() if row_cat and row_cat.lower() != "all" else cat_l
        if search_l and search_l not in sub_name.lower() and search_l not in row_cat_l:
            continue
        is_locked = False
        if acl and acl.get("restricted") and allowed_pairs is not None:
            is_locked = (
                (row_cat_l, sub_name.lower()) not in allowed_pair_set
                and ("", sub_name.lower()) not in allowed_pair_set
            )
        item["locked"] = is_locked
        if is_locked:
            locked_cnt += 1
            for k in ("total_ideas", "international_ideas_count", "business_ideas_count", "ideas_count"):
                if k in item:
                    item[k] = 0
        else:
            auth_cnt += 1
        annotated.append(item)
    annotated.sort(key=lambda r: (1 if r.get("locked") else 0, str(r.get("subcategory") or "").lower()))
    return {
        "total": auth_cnt,
        "total_all": len(annotated),
        "authorized_count": auth_cnt,
        "locked_count": locked_cnt,
        "count": len(annotated),
        "subcategories": annotated,
        "allowed_scale": str(acl.get("allowed_scale") or "All") if acl else "All",
    }


def clamp_subcategory_results(res: Dict[str, Any], constraints: Dict[str, Any]) -> Dict[str, Any]:
    """Attach subscription scale metadata and avoid false slicing when SQL ACL already filters pairs."""
    out = dict(res or {})
    max_ideas = int(constraints.get("max_ideas") or 0)
    allowed_scale = str(constraints.get("allowed_scale") or "All")
    if constraints.get("apply_row_cap") and max_ideas > 0:
        subs = [dict(row) if isinstance(row, dict) else row for row in (out.get("subcategories") or [])]
        actual_total = int(out.get("total") or out.get("count") or len(subs))
        out["total"] = min(actual_total, max_ideas)
        if constraints.get("exhausted"):
            subs = []
        else:
            subs = subs[: int(constraints.get("query_limit") or 0)]
        for row in subs:
            if isinstance(row, dict):
                for ck in ("total_ideas", "international_ideas_count", "business_ideas_count", "ideas_count"):
                    if ck in row and isinstance(row[ck], (int, float)):
                        row[ck] = min(int(row[ck]), max_ideas)
        out["subcategories"] = subs
        out["count"] = len(subs)
        out["idea_limit"] = max_ideas
    elif max_ideas > 0:
        out["subcategory_limit"] = max_ideas
    out["allowed_scale"] = allowed_scale
    return out


def extract_client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()[:64]
    if request.client and request.client.host:
        return str(request.client.host)[:64]
    return "127.0.0.1"


def extract_user_agent(request: Request) -> str:
    return request.headers.get("user-agent", "").strip()[:512]


class AuthGuard:
    """Centralized request authentication and RBAC enforcement."""

    def __init__(
        self,
        auth_service: AuthService,
        auth_repo: AuthRepository,
        require_auth: Optional[bool] = None,
        api_auth_token: Optional[str] = None,
    ) -> None:
        self.auth_service = auth_service
        self.auth_repo = auth_repo
        self._require_auth_override = require_auth
        self._api_auth_token_override = api_auth_token

    @property
    def require_auth_enabled(self) -> bool:
        if self._require_auth_override is not None:
            return bool(self._require_auth_override)
        return bool(get_settings().auth_required)

    @property
    def configured_api_token(self) -> str:
        if self._api_auth_token_override is not None:
            return self._api_auth_token_override
        return get_settings().api_auth_token

    def extract_session_token(self, request: Request) -> str:
        cookie_name = get_settings().session_cookie_name
        cookie_val = (request.cookies.get(cookie_name) or "").strip()
        if cookie_val:
            return cookie_val
        auth_hdr = request.headers.get("authorization", "").strip()
        if auth_hdr.lower().startswith("bearer "):
            token = auth_hdr[7:].strip()
            api_tok = self.configured_api_token
            if api_tok and hmac.compare_digest(token, api_tok):
                return ""
            return token
        return ""

    def _service_principal(self) -> Dict[str, Any]:
        all_perms = [
            "ideas:browse",
            "ideas:view_details",
            "favourites:manage",
            "profile:manage",
            "subscription:view",
            "ideas:manage_assigned",
            "ideas:manage_all",
            "categories:manage",
            "subcategories:manage",
            "excel:import",
            "excel:export",
            "users:manage_permitted",
            "users:manage_all",
            "admins:manage",
            "subscriptions:manage",
            "analytics:view_authorized",
            "analytics:view_all",
            "settings:manage",
            "ai:run",
            "database:backup",
        ]
        return {
            "id": 0,
            "email": "service@businessmatrix.internal",
            "full_name": "API Service Key",
            "role": "super_admin",
            "role_display_name": "Super Admin (Service Key)",
            "is_active": True,
            "is_email_verified": True,
            "assigned_scope": "all",
            "assigned_categories": [],
            "can_manage_users": True,
            "permissions": all_perms,
            "is_service_key": True,
        }

    def _check_api_key(self, request: Request) -> bool:
        token = self.configured_api_token
        if not token:
            return False
        header_key = request.headers.get("x-api-key", "").strip()
        auth_header = request.headers.get("authorization", "").strip()
        bearer_key = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        return bool(
            (header_key and hmac.compare_digest(header_key, token))
            or (bearer_key and hmac.compare_digest(bearer_key, token))
        )

    def get_current_user(self, request: Request) -> Optional[Dict[str, Any]]:
        if self._check_api_key(request):
            return self._service_principal()
        raw_token = self.extract_session_token(request)
        if not raw_token:
            return None
        return self.auth_service.authenticate_token(raw_token)

    def require_user(
        self,
        request: Request,
        permission: Optional[str] = None,
        roles: Optional[Iterable[str]] = None,
        allow_when_auth_disabled: bool = True,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[JSONResponse]]:
        # Preserve legacy X-API-Key write check even if require_auth=False
        user = self.get_current_user(request)
        if user is None and not self.require_auth_enabled and allow_when_auth_disabled:
            if self.configured_api_token and request.method != "GET":
                return (
                    None,
                    JSONResponse(
                        {"ok": False, "error": "Unauthorized: provide a valid X-API-Key or Authorization Bearer token."},
                        status_code=401,
                    ),
                )
            return self._service_principal(), None

        if user is None:
            return (
                None,
                JSONResponse(
                    {"ok": False, "error": "Authentication required. Please log in to continue."},
                    status_code=401,
                ),
            )

        if not bool(user.get("is_active", True)):
            return (
                None,
                JSONResponse(
                    {"ok": False, "error": "Your account has been deactivated."},
                    status_code=403,
                ),
            )

        if roles is not None and user.get("role") not in set(roles):
            self.auth_repo.log_activity(
                action="unauthorized_access_blocked",
                status="BLOCKED",
                user_id=user.get("id") or None,
                email=user.get("email") or "",
                role_name=user.get("role") or "",
                details=f"Route {request.url.path} requires roles={list(roles)}",
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
            )
            return (
                None,
                JSONResponse(
                    {"ok": False, "error": "Forbidden: you do not have the required role for this action."},
                    status_code=403,
                ),
            )

        if permission is not None and permission not in set(user.get("permissions") or []):
            self.auth_repo.log_activity(
                action="unauthorized_permission_blocked",
                status="BLOCKED",
                user_id=user.get("id") or None,
                email=user.get("email") or "",
                role_name=user.get("role") or "",
                details=f"Route {request.url.path} requires permission={permission}",
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
            )
            return (
                None,
                JSONResponse(
                    {"ok": False, "error": f"Forbidden: missing required permission '{permission}'."},
                    status_code=403,
                ),
            )

        return user, None

    def check_admin_scope(
        self,
        user: Dict[str, Any],
        section: str,
        category: str = "",
    ) -> Optional[JSONResponse]:
        """Ensure an Admin can only manage business ideas within their assigned scope/categories."""
        if user.get("role") == "super_admin":
            return None
        if user.get("role") != "admin":
            return JSONResponse({"ok": False, "error": "Forbidden: Admin privileges required."}, status_code=403)

        scope = (user.get("assigned_scope") or "all").strip().lower()
        sec_norm = "international" if section in {"international", "out_of_india"} else "indian"
        if scope in {"indian", "india"} and sec_norm != "indian":
            return JSONResponse(
                {"ok": False, "error": "Forbidden: your Admin scope is restricted to Indian business ideas."},
                status_code=403,
            )
        if scope in {"international", "out_of_india", "global"} and sec_norm != "international":
            return JSONResponse(
                {"ok": False, "error": "Forbidden: your Admin scope is restricted to International business ideas."},
                status_code=403,
            )

        assigned_cats = user.get("assigned_categories") or []
        if assigned_cats and category:
            allowed_norm = {normalize_taxonomy_name(c) for c in assigned_cats if str(c).strip()}
            if allowed_norm and normalize_taxonomy_name(category) not in allowed_norm:
                return JSONResponse(
                    {"ok": False, "error": f"Forbidden: category '{category}' is outside your assigned Admin categories."},
                    status_code=403,
                )
        return None


def _is_https_request(request: Request) -> bool:
    settings = get_fresh_settings()
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded_proto == "https" or bool(settings.session_cookie_secure)


def _attach_session_cookie(response: JSONResponse | RedirectResponse, request: Request, raw_token: str) -> JSONResponse | RedirectResponse:
    settings = get_fresh_settings()
    is_https = _is_https_request(request)
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return response


def _clear_session_cookie(response: JSONResponse) -> JSONResponse:
    settings = get_fresh_settings()
    response.delete_cookie(key=settings.session_cookie_name, path="/")
    return response


def _error_response(exc: Exception, default_extra: Optional[Dict[str, Any]] = None) -> JSONResponse:
    base_extra = dict(default_extra or {})
    if isinstance(exc, RateLimitError):
        merged = {**base_extra, **exc.extra}
        return JSONResponse(
            {"success": False, "ok": False, "message": exc.message, "error": exc.message, "code": exc.code, **merged},
            status_code=exc.status_code,
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )
    if isinstance(exc, AuthError):
        merged = {**base_extra, **exc.extra}
        return JSONResponse(
            {"success": False, "ok": False, "message": exc.message, "error": exc.message, "code": exc.code, **merged},
            status_code=exc.status_code,
        )
    return JSONResponse(
        {"success": False, "ok": False, "message": str(exc), "error": str(exc), **base_extra},
        status_code=400,
    )


def create_auth_routes(
    auth_service: AuthService,
    auth_repo: AuthRepository,
    guard: AuthGuard,
    repo: IntegratedMatrixRepository,
    intl_db: Optional[InternationalDatabaseManager] = None,
    discovery_tm: Optional[Any] = None,
) -> List[Route]:
    """Build Starlette routes for authentication, user profile/favourites, admin, and super admin."""

    def _broadcast(payload: Dict[str, Any]) -> None:
        if discovery_tm is not None and hasattr(discovery_tm, "broadcast"):
            try:
                discovery_tm.broadcast(payload)
            except Exception:
                pass

    # =========================================================================
    # PUBLIC AUTHENTICATION ENDPOINTS
    # =========================================================================
    async def auth_config(_request: Request) -> JSONResponse:
        return JSONResponse(auth_service.get_public_config())

    async def auth_captcha_challenge(_request: Request) -> JSONResponse:
        return JSONResponse(create_builtin_captcha_challenge(auth_service.settings))

    def _google_callback_url(request: Request) -> str:
        proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip() or request.url.scheme
        host = request.headers.get("x-forwarded-host", "").split(",")[0].strip() or request.url.netloc
        return f"{proto}://{host}/api/auth/google/callback"

    async def auth_google_start(request: Request) -> JSONResponse | RedirectResponse:
        wants_json = "application/json" in request.headers.get("accept", "").lower() or request.query_params.get("format") == "json"
        try:
            state_tok = create_google_oauth_state(auth_service.settings)
            redirect_uri = _google_callback_url(request)
            auth_url = auth_service.build_google_oauth_url(redirect_uri=redirect_uri, state_token=state_tok)
            if wants_json:
                resp: JSONResponse | RedirectResponse = JSONResponse({"ok": True, "auth_url": auth_url})
            else:
                resp = RedirectResponse(url=auth_url, status_code=302)
            resp.set_cookie(
                key="bm_google_oauth_state",
                value=state_tok,
                max_age=600,
                httponly=True,
                samesite="lax",
                secure=_is_https_request(request),
                path="/",
            )
            return resp
        except Exception as exc:
            if wants_json:
                return _error_response(exc)
            msg = exc.message if isinstance(exc, AuthError) else "Unable to start Google Sign-In."
            return RedirectResponse(url=f"/?google_error={quote(msg)}", status_code=302)

    async def auth_google_callback(request: Request) -> RedirectResponse:
        err = request.query_params.get("error", "").strip()
        if err:
            msg = "Google sign-in was cancelled." if err == "access_denied" else f"Google sign-in error: {err}"
            resp = RedirectResponse(url=f"/?google_error={quote(msg)}", status_code=302)
            resp.delete_cookie("bm_google_oauth_state", path="/")
            return resp

        state_q = request.query_params.get("state", "").strip()
        state_c = request.cookies.get("bm_google_oauth_state", "").strip()
        if not state_q or not state_c or not hmac.compare_digest(state_q, state_c) or not verify_google_oauth_state(state_q, auth_service.settings):
            resp = RedirectResponse(url=f"/?google_error={quote('Invalid Google sign-in session state. Please try again.')}", status_code=302)
            resp.delete_cookie("bm_google_oauth_state", path="/")
            return resp

        code = request.query_params.get("code", "").strip()
        try:
            res = await asyncio.to_thread(
                auth_service.authenticate_google_callback,
                code=code,
                redirect_uri=_google_callback_url(request),
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
            )
            token = res.get("session_token", "")
            resp = RedirectResponse(url="/", status_code=302)
            resp.delete_cookie("bm_google_oauth_state", path="/")
            if token:
                _attach_session_cookie(resp, request, token)
            return resp
        except Exception as exc:
            msg = exc.message if isinstance(exc, AuthError) else "Google authentication failed. Please try again."
            err_code = exc.code if isinstance(exc, AuthError) else "google_auth_failed"
            resp = RedirectResponse(url=f"/?google_error={quote(msg)}&error_code={quote(err_code)}", status_code=302)
            resp.delete_cookie("bm_google_oauth_state", path="/")
            return resp

    async def auth_status(request: Request) -> JSONResponse:
        user = await asyncio.to_thread(guard.get_current_user, request)
        return JSONResponse(
            {
                "auth_required": guard.require_auth_enabled,
                "authenticated": user is not None,
                "user": user,
            }
        )

    async def auth_me(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, allow_when_auth_disabled=False)
        if denied:
            return denied
        assert user is not None
        sub = await asyncio.to_thread(auth_repo.get_subscription, int(user["id"])) if user.get("id") else None
        return JSONResponse({"ok": True, "user": user, "subscription": sub})

    async def auth_check_email(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            ip = extract_client_ip(request)
            res = await asyncio.to_thread(auth_service.check_email, str(body.get("email", "")), ip)
            return JSONResponse({"ok": True, **res})
        except Exception as exc:
            return _error_response(exc)

    async def auth_register(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            res = await asyncio.to_thread(
                auth_service.register_user,
                email=str(body.get("email", "")),
                password=str(body.get("password", "")),
                full_name=str(body.get("full_name", "")),
                captcha_token=str(body.get("captcha_token", "")),
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
                requested_role=body.get("role"),
                requested_role_id=body.get("role_id"),
            )
            _broadcast({"event": "user_registered", "user_id": res.get("user_id")})
            return JSONResponse(res, status_code=201)
        except Exception as exc:
            return _error_response(exc, default_extra={"email_sent": False})

    async def auth_send_otp(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            res = await asyncio.to_thread(
                auth_service.send_otp,
                email=str(body.get("email", "")),
                purpose=str(body.get("purpose", "login")).strip().lower(),
                captcha_token=str(body.get("captcha_token", "")),
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
            )
            return JSONResponse(res)
        except Exception as exc:
            return _error_response(exc, default_extra={"email_sent": False})

    async def auth_verify_otp(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            res = await asyncio.to_thread(
                auth_service.verify_otp_and_complete,
                email=str(body.get("email", "")),
                purpose=str(body.get("purpose", "register")).strip().lower(),
                otp_code=str(body.get("otp", body.get("otp_code", ""))),
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
            )
            token = res.pop("session_token", None)
            resp = JSONResponse(res)
            if token:
                _attach_session_cookie(resp, request, token)
            u_obj = res.get("user") or {}
            if u_obj.get("id"):
                _broadcast({"event": "user_updated", "user_id": u_obj.get("id")})
            return resp
        except Exception as exc:
            return _error_response(exc)

    async def auth_login(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            res = await asyncio.to_thread(
                auth_service.login_with_password,
                email=str(body.get("email", "")),
                password=str(body.get("password", "")),
                captcha_token=str(body.get("captcha_token", "")),
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
            )
            token = res.pop("session_token", None)
            resp = JSONResponse(res)
            if token:
                _attach_session_cookie(resp, request, token)
            u_obj = res.get("user") or {}
            if u_obj.get("id"):
                _broadcast({"event": "user_updated", "user_id": u_obj.get("id")})
            return resp
        except Exception as exc:
            return _error_response(exc)

    async def auth_forgot_password(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            res = await asyncio.to_thread(
                auth_service.send_otp,
                email=str(body.get("email", "")),
                purpose="password_reset",
                captcha_token=str(body.get("captcha_token", "")),
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
                force_captcha=True,
            )
            return JSONResponse(res)
        except Exception as exc:
            return _error_response(exc, default_extra={"email_sent": False})

    async def auth_reset_password(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            res = await asyncio.to_thread(
                auth_service.reset_password_with_otp,
                email=str(body.get("email", "")),
                otp_code=str(body.get("otp", body.get("otp_code", ""))),
                new_password=str(body.get("new_password", "")),
                ip_address=extract_client_ip(request),
                user_agent=extract_user_agent(request),
            )
            return JSONResponse(res)
        except Exception as exc:
            return _error_response(exc)

    async def auth_logout(request: Request) -> JSONResponse:
        raw_token = guard.extract_session_token(request)
        if raw_token:
            await asyncio.to_thread(
                auth_service.logout,
                raw_token,
                extract_client_ip(request),
                extract_user_agent(request),
            )
        resp = JSONResponse({"ok": True, "message": "Logged out successfully."})
        return _clear_session_cookie(resp)

    # =========================================================================
    # USER SELF-SERVICE ENDPOINTS (PROFILE, FAVOURITES, SUBSCRIPTION, ACTIVITY)
    # =========================================================================
    async def get_profile(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="profile:manage", allow_when_auth_disabled=False)
        if denied:
            return denied
        assert user is not None
        return JSONResponse({"ok": True, "profile": user})

    async def update_profile(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="profile:manage", allow_when_auth_disabled=False)
        if denied:
            return denied
        assert user is not None
        try:
            body = await request.json()
            if "role" in body or "role_id" in body or "is_active" in body:
                await asyncio.to_thread(
                    auth_repo.log_activity,
                    "privilege_escalation_blocked",
                    "BLOCKED",
                    user["id"],
                    user["email"],
                    user["role"],
                    "Profile update attempted role/status override",
                    extract_client_ip(request),
                    extract_user_agent(request),
                )
                return JSONResponse(
                    {"ok": False, "error": "Forbidden: role or account status cannot be changed via profile update."},
                    status_code=403,
                )
            updated = await asyncio.to_thread(
                auth_repo.update_user_profile,
                int(user["id"]),
                full_name=body.get("full_name"),
                company_name=body.get("company_name"),
                job_title=body.get("job_title"),
                bio=body.get("bio"),
            )
            await asyncio.to_thread(
                auth_repo.log_activity,
                "profile_updated",
                "SUCCESS",
                user["id"],
                user["email"],
                user["role"],
                "Updated personal profile",
                extract_client_ip(request),
                extract_user_agent(request),
            )
            return JSONResponse({"ok": True, "profile": updated})
        except Exception as exc:
            return _error_response(exc)

    async def change_password(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="profile:manage", allow_when_auth_disabled=False)
        if denied:
            return denied
        assert user is not None
        try:
            body = await request.json()
            current_pw = str(body.get("current_password", ""))
            new_pw = str(body.get("new_password", ""))
            user_raw = await asyncio.to_thread(auth_repo.get_user_raw_by_email, user["email"])
            if not user_raw or not verify_password(str(user_raw.get("password_hash") or ""), current_pw):
                return JSONResponse({"ok": False, "error": "Current password is incorrect."}, status_code=400)
            validate_password_strength(new_pw)
            new_hash = hash_password(new_pw)
            await asyncio.to_thread(auth_repo.update_user_password, int(user["id"]), new_hash)
            await asyncio.to_thread(
                auth_repo.log_activity,
                "password_changed",
                "SUCCESS",
                user["id"],
                user["email"],
                user["role"],
                "User changed account password",
                extract_client_ip(request),
                extract_user_agent(request),
            )
            return JSONResponse({"ok": True, "message": "Password updated successfully."})
        except Exception as exc:
            return _error_response(exc)

    async def get_my_subscription(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="subscription:view", allow_when_auth_disabled=False)
        if denied:
            return denied
        assert user is not None
        sub = await asyncio.to_thread(auth_repo.get_subscription, int(user["id"]))
        favs = await asyncio.to_thread(auth_repo.list_favourites, int(user["id"]))
        return JSONResponse({"ok": True, "subscription": sub, "favourites_used": len(favs)})

    async def get_my_activity(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="profile:manage", allow_when_auth_disabled=False)
        if denied:
            return denied
        assert user is not None
        limit = max(1, min(100, int(request.query_params.get("limit", 40))))
        res = await asyncio.to_thread(auth_repo.query_activity_logs, user_id=int(user["id"]), limit=limit)
        return JSONResponse({"ok": True, **res})

    async def list_favourites(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="favourites:manage", allow_when_auth_disabled=False)
        if denied:
            return denied
        assert user is not None
        if user.get("role") == "user":
            sub = await asyncio.to_thread(auth_repo.get_subscription, int(user["id"]))
            st = str(sub.get("status") or "active").lower()
            if st in {"suspended", "inactive", "expired", "cancelled"}:
                return JSONResponse(
                    {"ok": False, "subscription_inactive": True, "subscription_status": st, "error": f"Your subscription is {st.title()}."},
                    status_code=403,
                )
        items = await asyncio.to_thread(auth_repo.list_favourites, int(user["id"]))
        return JSONResponse({"ok": True, "count": len(items), "favourites": items})

    async def add_favourite(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="favourites:manage", allow_when_auth_disabled=False)
        if denied:
            return denied
        assert user is not None
        if user.get("role") == "user":
            sub = await asyncio.to_thread(auth_repo.get_subscription, int(user["id"]))
            st = str(sub.get("status") or "active").lower()
            if st in {"suspended", "inactive", "expired", "cancelled"}:
                return JSONResponse(
                    {"ok": False, "subscription_inactive": True, "subscription_status": st, "error": f"Your subscription is {st.title()}."},
                    status_code=403,
                )
        try:
            body = await request.json()
            section = str(body.get("section", "india")).strip().lower()
            idea_id = int(body.get("idea_id"))
            b_name = str(body.get("business_name", "")).strip()
            cat = str(body.get("category", "")).strip()
            sub = str(body.get("subcategory", "")).strip()
            inv = str(body.get("investment_required", "")).strip()

            if not b_name:
                if section in {"international", "out_of_india"} and intl_db is not None:
                    idea = await asyncio.to_thread(intl_db.get_international_idea_by_id, idea_id)
                else:
                    idea = await asyncio.to_thread(repo.get_business_idea_by_id, idea_id)
                if idea is None:
                    return JSONResponse({"ok": False, "error": f"Business idea #{idea_id} not found."}, status_code=404)
                b_name = str(idea.get("business_name") or idea.get("subcategory") or "")
                cat = str(idea.get("category") or "")
                sub = str(idea.get("subcategory") or "")
                inv = str(idea.get("investment_required_in_india") or idea.get("investment_required") or "")

            res = await asyncio.to_thread(
                auth_repo.add_favourite,
                user_id=int(user["id"]),
                section=section,
                idea_id=idea_id,
                business_name=b_name,
                category=cat,
                subcategory=sub,
                investment_required=inv,
            )
            await asyncio.to_thread(
                auth_repo.log_activity,
                "favourite_saved",
                "SUCCESS",
                user["id"],
                user["email"],
                user["role"],
                f"Saved {res['section']} idea #{idea_id} ({b_name})",
                extract_client_ip(request),
                extract_user_agent(request),
            )
            return JSONResponse({"ok": True, **res}, status_code=200 if res["already_saved"] else 201)
        except Exception as exc:
            return _error_response(exc)

    async def remove_favourite(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(guard.require_user, request, permission="favourites:manage", allow_when_auth_disabled=False)
        if denied:
            return denied
        assert user is not None
        section = str(request.path_params["section"])
        idea_id = int(request.path_params["idea_id"])
        removed = await asyncio.to_thread(auth_repo.remove_favourite, int(user["id"]), section, idea_id)
        if removed:
            await asyncio.to_thread(
                auth_repo.log_activity,
                "favourite_removed",
                "SUCCESS",
                user["id"],
                user["email"],
                user["role"],
                f"Removed {section} idea #{idea_id}",
                extract_client_ip(request),
                extract_user_agent(request),
            )
        return JSONResponse({"ok": True, "removed": removed})

    # =========================================================================
    # ADMIN ROUTES (ADMIN & SUPER_ADMIN)
    # =========================================================================
    async def admin_list_users(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="users:manage_permitted", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        if user["role"] == "admin" and not bool(user.get("can_manage_users", True)):
            return JSONResponse(
                {"ok": False, "error": "Forbidden: your Admin account is not permitted to manage users."},
                status_code=403,
            )
        qp = request.query_params
        # Admin can ONLY view standard `user` accounts; Super Admin can filter any role
        role_filter = "user" if user["role"] == "admin" else qp.get("role", "All")
        res = await asyncio.to_thread(
            auth_repo.list_users,
            role_filter=role_filter,
            search=qp.get("search", ""),
            limit=max(1, min(200, int(qp.get("limit", 100)))),
            offset=max(0, int(qp.get("offset", 0))),
        )
        return JSONResponse({"ok": True, **res})

    async def admin_update_user(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="users:manage_permitted", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        if user["role"] == "admin" and not bool(user.get("can_manage_users", True)):
            return JSONResponse(
                {"ok": False, "error": "Forbidden: your Admin account is not permitted to manage users."},
                status_code=403,
            )
        target_id = int(request.path_params["user_id"])
        target = await asyncio.to_thread(auth_repo.get_user_by_id, target_id, False)
        if target is None:
            return JSONResponse({"ok": False, "error": "User not found."}, status_code=404)

        if user["role"] == "admin" and target["role"] != "user":
            await asyncio.to_thread(
                auth_repo.log_activity,
                "privilege_escalation_blocked",
                "BLOCKED",
                user["id"],
                user["email"],
                user["role"],
                f"Admin attempted to modify {target['role']} account #{target_id}",
                extract_client_ip(request),
                extract_user_agent(request),
            )
            return JSONResponse(
                {"ok": False, "error": "Forbidden: Admins can only manage standard User accounts."},
                status_code=403,
            )

        body = await request.json()
        if "role" in body and user["role"] == "admin":
            await asyncio.to_thread(
                auth_repo.log_activity,
                "privilege_escalation_blocked",
                "BLOCKED",
                user["id"],
                user["email"],
                user["role"],
                f"Admin attempted role change on user #{target_id} to {body.get('role')}",
                extract_client_ip(request),
                extract_user_agent(request),
            )
            return JSONResponse(
                {"ok": False, "error": "Forbidden: Admins cannot assign or escalate roles."},
                status_code=403,
            )

        updated = await asyncio.to_thread(
            auth_repo.admin_update_user_account,
            target_id,
            {
                "full_name": body.get("full_name"),
                "company_name": body.get("company_name"),
                "job_title": body.get("job_title"),
                "is_active": body.get("is_active"),
                "is_email_verified": body.get("is_email_verified"),
            },
        )
        if updated and not updated["is_active"]:
            await asyncio.to_thread(auth_repo.revoke_all_user_sessions, target_id)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "admin_updated_user",
            "SUCCESS",
            user["id"],
            user["email"],
            user["role"],
            f"Updated user #{target_id} ({target['email']})",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        _broadcast({"event": "user_updated", "user_id": target_id})
        return JSONResponse({"ok": True, "user": updated})

    async def admin_analytics(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="analytics:view_authorized", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        dash_stats, uploads, db_status = await asyncio.gather(
            asyncio.to_thread(repo.get_dashboard_statistics),
            asyncio.to_thread(repo.query_upload_history, section="All", limit=20),
            asyncio.to_thread(repo.get_database_and_sync_status),
        )
        intl_stats = await asyncio.to_thread(intl_db.get_international_statistics) if intl_db else {}
        return JSONResponse(
            {
                "ok": True,
                "assigned_scope": user.get("assigned_scope", "all"),
                "india_dashboard": dash_stats,
                "international_dashboard": intl_stats,
                "recent_uploads": uploads,
                "database_status": db_status,
            }
        )

    async def update_category(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="categories:manage", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        cat_id = int(request.path_params["cat_id"])
        body = await request.json()
        ok = await asyncio.to_thread(
            repo.update_category_only,
            cat_id,
            name=body.get("name"),
            description=body.get("description"),
            economic_sector=body.get("economic_sector"),
        )
        if not ok:
            return JSONResponse({"ok": False, "error": "Category not found or no fields changed."}, status_code=404)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "category_updated",
            "SUCCESS",
            user["id"],
            user["email"],
            user["role"],
            f"Updated category #{cat_id}",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        return JSONResponse({"ok": True, "category_id": cat_id})

    async def delete_category(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="categories:manage", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        cat_id = int(request.path_params["cat_id"])
        ok = await asyncio.to_thread(repo.delete_category_only, cat_id)
        if not ok:
            return JSONResponse({"ok": False, "error": "Category not found."}, status_code=404)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "category_deleted",
            "SUCCESS",
            user["id"],
            user["email"],
            user["role"],
            f"Deleted category #{cat_id}",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        return JSONResponse({"ok": True, "category_id": cat_id})

    async def update_subcategory(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="subcategories:manage", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        sub_id = int(request.path_params["sub_id"])
        body = await request.json()
        ok = await asyncio.to_thread(
            repo.update_subcategory_only,
            sub_id,
            name=body.get("name"),
            description=body.get("description"),
        )
        if not ok:
            return JSONResponse({"ok": False, "error": "Subcategory not found or no fields changed."}, status_code=404)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "subcategory_updated",
            "SUCCESS",
            user["id"],
            user["email"],
            user["role"],
            f"Updated subcategory #{sub_id}",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        return JSONResponse({"ok": True, "subcategory_id": sub_id})

    async def delete_subcategory(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="subcategories:manage", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        sub_id = int(request.path_params["sub_id"])
        ok = await asyncio.to_thread(repo.delete_subcategory_only, sub_id)
        if not ok:
            return JSONResponse({"ok": False, "error": "Subcategory not found."}, status_code=404)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "subcategory_deleted",
            "SUCCESS",
            user["id"],
            user["email"],
            user["role"],
            f"Deleted subcategory #{sub_id}",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        return JSONResponse({"ok": True, "subcategory_id": sub_id})

    async def delete_india_idea(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ideas:manage_assigned", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        idea_id = int(request.path_params["idea_id"])
        existing = await asyncio.to_thread(repo.get_business_idea_by_id, idea_id)
        if existing is None:
            return JSONResponse({"ok": False, "error": f"Business idea #{idea_id} not found."}, status_code=404)
        scope_err = guard.check_admin_scope(user, "indian", category=str(existing.get("category") or ""))
        if scope_err:
            return scope_err
        ok = await asyncio.to_thread(repo.delete_business_idea, idea_id)
        if not ok:
            return JSONResponse({"ok": False, "error": f"Business idea #{idea_id} not found."}, status_code=404)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "idea_deleted",
            "SUCCESS",
            user["id"],
            user["email"],
            user["role"],
            f"Deleted Indian idea #{idea_id} ({existing.get('business_name')})",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        _broadcast({"event": "international_excel_uploaded", "idea_id": idea_id})
        return JSONResponse({"ok": True, "deleted": True, "idea_id": idea_id})

    async def update_intl_idea(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ideas:manage_assigned", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        if intl_db is None:
            return JSONResponse({"ok": False, "error": "International database unavailable."}, status_code=500)
        idea_id = int(request.path_params["idea_id"])
        existing = await asyncio.to_thread(intl_db.get_international_idea_by_id, idea_id)
        if existing is None:
            return JSONResponse({"ok": False, "error": f"International business idea #{idea_id} not found."}, status_code=404)
        scope_err = guard.check_admin_scope(user, "international", category=str(existing.get("category") or ""))
        if scope_err:
            return scope_err
        body = await request.json()
        ok = await asyncio.to_thread(intl_db.update_international_idea, idea_id, body)
        if not ok:
            return JSONResponse({"ok": False, "error": "No valid fields updated."}, status_code=400)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "international_idea_updated",
            "SUCCESS",
            user["id"],
            user["email"],
            user["role"],
            f"Updated international idea #{idea_id}",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        _broadcast({"event": "international_excel_uploaded", "idea_id": idea_id})
        return JSONResponse({"ok": True, "updated": True, "idea_id": idea_id})

    async def delete_intl_idea(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="ideas:manage_assigned", roles=("admin", "super_admin")
        )
        if denied:
            return denied
        assert user is not None
        if intl_db is None:
            return JSONResponse({"ok": False, "error": "International database unavailable."}, status_code=500)
        idea_id = int(request.path_params["idea_id"])
        existing = await asyncio.to_thread(intl_db.get_international_idea_by_id, idea_id)
        if existing is None:
            return JSONResponse({"ok": False, "error": f"International business idea #{idea_id} not found."}, status_code=404)
        scope_err = guard.check_admin_scope(user, "international", category=str(existing.get("category") or ""))
        if scope_err:
            return scope_err
        ok = await asyncio.to_thread(intl_db.delete_international_idea, idea_id)
        if not ok:
            return JSONResponse({"ok": False, "error": f"International business idea #{idea_id} not found."}, status_code=404)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "international_idea_deleted",
            "SUCCESS",
            user["id"],
            user["email"],
            user["role"],
            f"Deleted international idea #{idea_id} ({existing.get('business_name')})",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        _broadcast({"event": "international_excel_uploaded", "idea_id": idea_id})
        return JSONResponse({"ok": True, "deleted": True, "idea_id": idea_id})

    # =========================================================================
    # SUPER ADMIN ROUTES (SUPER_ADMIN ONLY)
    # =========================================================================
    async def superadmin_overview(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="analytics:view_all", roles=("super_admin",)
        )
        if denied:
            return denied
        assert user is not None
        auth_stats, dash_stats, db_status = await asyncio.gather(
            asyncio.to_thread(auth_repo.get_super_admin_analytics),
            asyncio.to_thread(repo.get_dashboard_statistics),
            asyncio.to_thread(repo.get_database_and_sync_status),
        )
        intl_stats = await asyncio.to_thread(intl_db.get_international_statistics) if intl_db else {}
        return JSONResponse(
            {
                "ok": True,
                "auth_analytics": auth_stats,
                "india_dashboard": dash_stats,
                "international_dashboard": intl_stats,
                "database_status": db_status,
            }
        )

    async def superadmin_list_users(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="users:manage_all", roles=("super_admin",)
        )
        if denied:
            return denied
        qp = request.query_params
        res = await asyncio.to_thread(
            auth_repo.list_users,
            role_filter=qp.get("role", "All"),
            search=qp.get("search", ""),
            limit=max(1, min(300, int(qp.get("limit", 100)))),
            offset=max(0, int(qp.get("offset", 0))),
        )
        return JSONResponse({"ok": True, **res})

    async def superadmin_create_admin(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="admins:manage", roles=("super_admin",)
        )
        if denied:
            return denied
        assert user is not None
        try:
            body = await request.json()
            norm_email = validate_email_address(str(body.get("email", "")))
            full_name = " ".join(str(body.get("full_name", "")).strip().split())
            if len(full_name) < 2:
                raise AuthError("Admin full name is required (at least 2 characters).", status_code=400)
            password = str(body.get("password", ""))
            validate_password_strength(password)
            role_target = str(body.get("role", "admin")).strip().lower()
            if role_target not in {"admin", "user"}:
                raise AuthError("Super Admin console creates 'admin' or 'user' accounts only.", status_code=403)
            assigned_scope = str(body.get("assigned_scope", "all")).strip().lower()
            if assigned_scope not in {"all", "indian", "international"}:
                assigned_scope = "all"
            cats = body.get("assigned_categories") or []
            if isinstance(cats, str):
                cats = [c.strip() for c in cats.split(",") if c.strip()]
            can_manage_users = bool(body.get("can_manage_users", True))

            pw_hash = hash_password(password)
            created = await asyncio.to_thread(
                auth_repo.create_user,
                email=norm_email,
                password_hash=pw_hash,
                full_name=full_name,
                role_name=role_target,
                is_email_verified=True,
                is_active=True,
                assigned_scope=assigned_scope,
                assigned_categories=cats,
                can_manage_users=can_manage_users,
                created_by_user_id=user.get("id") or None,
                plan_name="Enterprise Admin" if role_target == "admin" else "Free Explorer",
                plan_tier="enterprise" if role_target == "admin" else "free",
            )
            await asyncio.to_thread(
                auth_repo.log_activity,
                "admin_created" if role_target == "admin" else "user_created_by_superadmin",
                "SUCCESS",
                user.get("id") or None,
                user.get("email") or "",
                user.get("role") or "super_admin",
                f"Created {role_target} account {norm_email} (scope={assigned_scope})",
                extract_client_ip(request),
                extract_user_agent(request),
            )
            _broadcast({"event": "user_registered", "user_id": created.get("id")})
            return JSONResponse({"ok": True, "user": created}, status_code=201)
        except Exception as exc:
            return _error_response(exc)

    async def superadmin_update_user(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="users:manage_all", roles=("super_admin",)
        )
        if denied:
            return denied
        assert user is not None
        target_id = int(request.path_params["user_id"])
        target = await asyncio.to_thread(auth_repo.get_user_by_id, target_id, False)
        if target is None:
            return JSONResponse({"ok": False, "error": "User not found."}, status_code=404)

        body = await request.json()
        new_role = str(body.get("role", "")).strip().lower() if body.get("role") else ""
        if new_role and new_role not in {"user", "admin", "super_admin"}:
            return JSONResponse({"ok": False, "error": f"Invalid role: {new_role}"}, status_code=400)

        # Protect against deactivating or demoting the last active Super Admin
        if target["role"] == "super_admin":
            deactivating = body.get("is_active") is False
            demoting = bool(new_role and new_role != "super_admin")
            if deactivating or demoting:
                active_sa = await asyncio.to_thread(auth_repo.count_active_super_admins)
                if active_sa <= 1:
                    return JSONResponse(
                        {"ok": False, "error": "Cannot deactivate or demote the last active Super Admin."},
                        status_code=409,
                    )

        updates = {
            "full_name": body.get("full_name"),
            "company_name": body.get("company_name"),
            "job_title": body.get("job_title"),
            "is_active": body.get("is_active"),
            "is_email_verified": body.get("is_email_verified"),
            "assigned_scope": body.get("assigned_scope"),
            "assigned_categories": body.get("assigned_categories"),
            "can_manage_users": body.get("can_manage_users"),
        }
        if new_role:
            updates["role"] = new_role

        updated = await asyncio.to_thread(auth_repo.admin_update_user_account, target_id, updates)
        if updated and not updated["is_active"]:
            await asyncio.to_thread(auth_repo.revoke_all_user_sessions, target_id)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "superadmin_updated_user",
            "SUCCESS",
            user.get("id") or None,
            user.get("email") or "",
            user.get("role") or "super_admin",
            f"Updated user #{target_id} ({target['email']}) changes={list(k for k, v in updates.items() if v is not None)}",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        _broadcast({"event": "user_updated", "user_id": target_id})
        return JSONResponse({"ok": True, "user": updated})

    async def superadmin_update_subscription(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="subscriptions:manage", roles=("super_admin",)
        )
        if denied:
            return denied
        assert user is not None
        target_id = int(request.path_params["user_id"])
        target = await asyncio.to_thread(auth_repo.get_user_by_id, target_id, False)
        if target is None:
            return JSONResponse({"ok": False, "error": "User not found."}, status_code=404)
        body = await request.json()
        plan_tier = str(body.get("plan_tier", "pro")).strip().lower()
        if plan_tier not in {"free", "pro", "premium", "enterprise"}:
            return JSONResponse({"ok": False, "error": "plan_tier must be free, pro, premium, or enterprise."}, status_code=400)
        status = str(body.get("status", "active")).strip().lower()
        if status not in {"active", "inactive", "suspended", "trial", "past_due", "cancelled", "expired"}:
            return JSONResponse({"ok": False, "error": "Invalid subscription status."}, status_code=400)
        plan_name = str(body.get("plan_name", "")).strip() or {
            "free": "Free Explorer",
            "pro": "Business Pro",
            "premium": "Business Premium",
            "enterprise": "Enterprise Matrix",
        }[plan_tier]
        price_inr = int(body.get("price_inr", {"free": 0, "pro": 999, "premium": 1999, "enterprise": 4999}[plan_tier]))
        max_favs = int(body.get("max_favourites", {"free": 50, "pro": 500, "premium": 1000, "enterprise": 5000}[plan_tier]))
        allowed_scale = str(body.get("allowed_scale", "All")).strip() or "All"
        allowed_section_raw = str(body.get("allowed_section", "all")).strip().lower()
        if allowed_section_raw in {"india", "indian"}:
            allowed_section = "indian"
        elif allowed_section_raw in {"international", "global"}:
            allowed_section = "international"
        else:
            allowed_section = "all"
        max_ideas_raw = body.get("max_ideas", 0)
        try:
            max_ideas = max(0, int(max_ideas_raw or 0))
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "max_ideas must be a non-negative integer."}, status_code=400)

        allowed_categories_input = body.get("allowed_categories") if "allowed_categories" in body else None
        allowed_subcategories_input = body.get("allowed_subcategories") if "allowed_subcategories" in body else None

        # Normalize categories list if provided
        clean_categories: Optional[List[str]] = None
        if allowed_categories_input is not None:
            if isinstance(allowed_categories_input, str):
                clean_categories = [c.strip() for c in allowed_categories_input.split(",") if c.strip() and c.strip().lower() != "all"]
            elif isinstance(allowed_categories_input, list):
                clean_categories = [str(c or "").strip() for c in allowed_categories_input if str(c or "").strip() and str(c or "").strip().lower() != "all"]
            else:
                clean_categories = []

        # Build authorized subcategories: explicit selection OR deterministic Top N across selected categories & scale
        effective_categories_filter = clean_categories
        if effective_categories_filter is None:
            existing_sub = await asyncio.to_thread(auth_repo.get_subscription, target_id)
            effective_categories_filter = list(existing_sub.get("allowed_categories") or [])

        final_subcategories: Optional[List[Dict[str, str]]] = None
        if allowed_subcategories_input is not None and isinstance(allowed_subcategories_input, list) and len(allowed_subcategories_input) > 0:
            final_subcategories = []
            for entry in allowed_subcategories_input:
                if isinstance(entry, dict):
                    sec = str(entry.get("section") or "").strip().lower()
                    if not sec:
                        sec = "international" if allowed_section == "international" else ("india" if allowed_section == "indian" else "")
                    cat = str(entry.get("category") or "").strip()
                    subcat = str(entry.get("subcategory") or entry.get("name") or "").strip()
                    if subcat:
                        rec: Dict[str, str] = {"category": cat, "subcategory": subcat}
                        if sec in {"india", "international"}:
                            rec["section"] = sec
                        final_subcategories.append(rec)
                elif isinstance(entry, str) and "::" in entry:
                    parts = [p.strip() for p in entry.split("::")]
                    if len(parts) >= 3:
                        final_subcategories.append({"section": parts[0], "category": parts[1], "subcategory": "::".join(parts[2:])})
                    elif len(parts) == 2:
                        rec2: Dict[str, str] = {"category": parts[0], "subcategory": parts[1]}
                        if allowed_section == "indian":
                            rec2["section"] = "india"
                        elif allowed_section == "international":
                            rec2["section"] = "international"
                        final_subcategories.append(rec2)
            if max_ideas <= 0 and final_subcategories:
                max_ideas = len(final_subcategories)
        elif max_ideas > 0:
            picked_all: List[Dict[str, str]] = []
            if allowed_section in {"indian", "all"}:
                picked_ind = await asyncio.to_thread(
                    repo.pick_india_subcategories_for_subscription,
                    categories_filter=effective_categories_filter or None,
                    scale_filter=allowed_scale,
                    limit=max_ideas,
                )
                picked_all.extend(picked_ind)
            if allowed_section in {"international", "all"} and intl_db is not None:
                picked_intl = await asyncio.to_thread(
                    intl_db.pick_international_subcategories_for_subscription,
                    categories_filter=effective_categories_filter or None,
                    scale_filter=allowed_scale,
                    limit=max_ideas,
                )
                picked_all.extend(picked_intl)
            final_subcategories = picked_all
        elif allowed_subcategories_input is not None:
            # Explicit empty list with max_ideas == 0 -> clear specific subcategory locks
            final_subcategories = []

        sub = await asyncio.to_thread(
            auth_repo.upsert_subscription,
            user_id=target_id,
            plan_name=plan_name,
            plan_tier=plan_tier,
            status=status,
            billing_cycle=str(body.get("billing_cycle", "monthly")),
            price_inr=price_inr,
            max_favourites=max_favs,
            allowed_scale=allowed_scale,
            max_ideas=max_ideas,
            allowed_section=allowed_section,
            allowed_categories=clean_categories,
            allowed_subcategories=final_subcategories,
            expires_at=body.get("expires_at"),
            notes=str(body.get("notes", "")),
            updated_by_user_id=user.get("id") or None,
        )
        await asyncio.to_thread(
            auth_repo.log_activity,
            "subscription_updated",
            "SUCCESS",
            user.get("id") or None,
            user.get("email") or "",
            user.get("role") or "super_admin",
            f"Updated subscription for user #{target_id} -> {plan_name} ({status}, scale={allowed_scale}, max_subcategories={max_ideas}, section={allowed_section}, cats={len(sub.get('allowed_categories') or [])}, subcats={len(sub.get('allowed_subcategories') or [])})",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        _broadcast({"event": "subscription_updated", "user_id": target_id, "subscription": sub})
        return JSONResponse({"ok": True, "subscription": sub})

    async def superadmin_subscription_taxonomy(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="subscriptions:manage", roles=("super_admin",)
        )
        if denied:
            return denied
        qp = request.query_params
        sec_raw = str(qp.get("section", "all")).strip().lower()
        scale_raw = str(qp.get("scale", "All")).strip() or "All"
        ind_cats: List[Dict[str, Any]] = []
        intl_cats: List[Dict[str, Any]] = []
        ind_subs: List[Dict[str, Any]] = []
        intl_subs: List[Dict[str, Any]] = []
        if sec_raw in {"all", "india", "indian"}:
            ind_cats = await asyncio.to_thread(repo.query_india_categories, sector_filter="All", scale_filter=scale_raw)
            ind_subs_res = await asyncio.to_thread(
                repo.query_india_subcategories_paginated, sector_filter="All", category_filter="All", limit=5000, offset=0, scale_filter=scale_raw
            )
            ind_subs = ind_subs_res.get("subcategories") or []
        if sec_raw in {"all", "international", "global"} and intl_db is not None:
            intl_cats = await asyncio.to_thread(intl_db.query_categories_summary, sector_filter="All", only_active=True, scale_filter=scale_raw)
            intl_subs_res = await asyncio.to_thread(
                intl_db.query_subcategories_paginated, sector_filter="All", category_filter="All", limit=5000, offset=0, scale_filter=scale_raw
            )
            intl_subs = intl_subs_res.get("subcategories") or []
        return JSONResponse({
            "ok": True,
            "india_categories": ind_cats,
            "international_categories": intl_cats,
            "india_subcategories": ind_subs,
            "international_subcategories": intl_subs,
        })

    async def superadmin_activity_logs(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="analytics:view_all", roles=("super_admin",)
        )
        if denied:
            return denied
        qp = request.query_params
        res = await asyncio.to_thread(
            auth_repo.query_activity_logs,
            email=qp.get("email", ""),
            action=qp.get("action", "All"),
            status=qp.get("status", "All"),
            limit=max(1, min(500, int(qp.get("limit", 100)))),
            offset=max(0, int(qp.get("offset", 0))),
        )
        return JSONResponse({"ok": True, **res})

    async def superadmin_roles(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="settings:manage", roles=("super_admin",)
        )
        if denied:
            return denied
        roles = await asyncio.to_thread(auth_repo.get_roles_with_permissions)
        return JSONResponse({"ok": True, "roles": roles})

    async def superadmin_get_settings(request: Request) -> JSONResponse:
        _user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="settings:manage", roles=("super_admin",)
        )
        if denied:
            return denied
        cfg = get_settings()
        db_settings = await asyncio.to_thread(auth_repo.get_platform_settings)
        return JSONResponse(
            {
                "ok": True,
                "security_config": {
                    "auth_required": cfg.auth_required,
                    "session_ttl_hours": cfg.session_ttl_hours,
                    "otp_expiry_minutes": cfg.otp_expiry_minutes,
                    "otp_max_attempts": cfg.otp_max_attempts,
                    "otp_resend_cooldown_seconds": cfg.otp_resend_cooldown_seconds,
                    "login_rate_limit_attempts": cfg.login_rate_limit_attempts,
                    "login_rate_limit_window_minutes": cfg.login_rate_limit_window_minutes,
                    "login_captcha_threshold": cfg.login_captcha_threshold,
                    "captcha_provider": cfg.captcha_provider,
                    "captcha_required": cfg.captcha_required,
                    "recaptcha_site_key_masked": mask_secret(cfg.recaptcha_site_key),
                    "turnstile_site_key_masked": mask_secret(cfg.turnstile_site_key),
                    "smtp_host": cfg.smtp_host or "Not Configured (Dev Log Mode)",
                    "smtp_port": cfg.smtp_port,
                    "smtp_user_masked": mask_secret(cfg.smtp_user),
                    "email_delivery_mode": cfg.email_delivery_mode,
                    "auto_approve_verified": cfg.auto_approve_verified,
                },
                "platform_settings": db_settings,
            }
        )

    async def superadmin_update_settings(request: Request) -> JSONResponse:
        user, denied = await asyncio.to_thread(
            guard.require_user, request, permission="settings:manage", roles=("super_admin",)
        )
        if denied:
            return denied
        assert user is not None
        body = await request.json()
        allowed_keys = {"platform_title", "maintenance_notice", "allow_public_registration", "default_user_plan"}
        updated_keys: List[str] = []
        for key, val in body.items():
            if key in allowed_keys:
                await asyncio.to_thread(auth_repo.update_platform_setting, key, str(val)[:500])
                updated_keys.append(key)
        await asyncio.to_thread(
            auth_repo.log_activity,
            "settings_updated",
            "SUCCESS",
            user.get("id") or None,
            user.get("email") or "",
            user.get("role") or "super_admin",
            f"Updated platform settings keys={updated_keys}",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        return JSONResponse({"ok": True, "updated_keys": updated_keys})

    return [
        # Public Auth
        Route("/api/auth/config", auth_config, methods=["GET"]),
        Route("/api/auth/captcha/challenge", auth_captcha_challenge, methods=["GET"]),
        Route("/api/auth/google/start", auth_google_start, methods=["GET"]),
        Route("/api/auth/google/callback", auth_google_callback, methods=["GET"]),
        Route("/api/auth/status", auth_status, methods=["GET"]),
        Route("/api/auth/me", auth_me, methods=["GET"]),
        Route("/api/auth/check-email", auth_check_email, methods=["POST"]),
        Route("/api/auth/register", auth_register, methods=["POST"]),
        Route("/api/auth/otp/send", auth_send_otp, methods=["POST"]),
        Route("/api/auth/otp/verify", auth_verify_otp, methods=["POST"]),
        Route("/api/auth/login", auth_login, methods=["POST"]),
        Route("/api/auth/forgot-password", auth_forgot_password, methods=["POST"]),
        Route("/api/auth/reset-password", auth_reset_password, methods=["POST"]),
        Route("/api/auth/logout", auth_logout, methods=["POST"]),
        # User self-service
        Route("/api/user/profile", get_profile, methods=["GET"]),
        Route("/api/user/profile", update_profile, methods=["PUT"]),
        Route("/api/user/change-password", change_password, methods=["POST"]),
        Route("/api/user/subscription", get_my_subscription, methods=["GET"]),
        Route("/api/user/activity", get_my_activity, methods=["GET"]),
        Route("/api/user/favourites", list_favourites, methods=["GET"]),
        Route("/api/user/favourites", add_favourite, methods=["POST"]),
        Route("/api/user/favourites/{section}/{idea_id:int}", remove_favourite, methods=["DELETE"]),
        # Admin management
        Route("/api/admin/users", admin_list_users, methods=["GET"]),
        Route("/api/admin/users/{user_id:int}", admin_update_user, methods=["PATCH"]),
        Route("/api/admin/analytics", admin_analytics, methods=["GET"]),
        Route("/api/categories/{cat_id:int}", update_category, methods=["PUT"]),
        Route("/api/categories/{cat_id:int}", delete_category, methods=["DELETE"]),
        Route("/api/subcategories/{sub_id:int}", update_subcategory, methods=["PUT"]),
        Route("/api/subcategories/{sub_id:int}", delete_subcategory, methods=["DELETE"]),
        Route("/api/business-ideas/{idea_id:int}", delete_india_idea, methods=["DELETE"]),
        Route("/api/international/ideas/{idea_id:int}", update_intl_idea, methods=["PUT"]),
        Route("/api/international/ideas/{idea_id:int}", delete_intl_idea, methods=["DELETE"]),
        # Super Admin management
        Route("/api/superadmin/overview", superadmin_overview, methods=["GET"]),
        Route("/api/superadmin/users", superadmin_list_users, methods=["GET"]),
        Route("/api/superadmin/admins", superadmin_create_admin, methods=["POST"]),
        Route("/api/superadmin/users/{user_id:int}", superadmin_update_user, methods=["PATCH"]),
        Route("/api/superadmin/users/{user_id:int}/subscription", superadmin_update_subscription, methods=["PUT"]),
        Route("/api/superadmin/subscription-taxonomy", superadmin_subscription_taxonomy, methods=["GET"]),
        Route("/api/superadmin/activity-logs", superadmin_activity_logs, methods=["GET"]),
        Route("/api/superadmin/roles", superadmin_roles, methods=["GET"]),
        Route("/api/superadmin/settings", superadmin_get_settings, methods=["GET"]),
        Route("/api/superadmin/settings", superadmin_update_settings, methods=["PUT"]),
    ]
