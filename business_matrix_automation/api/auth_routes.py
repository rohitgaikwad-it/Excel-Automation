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


def resolve_user_idea_constraints(
    auth_repo: Optional[AuthRepository],
    user: Optional[Dict[str, Any]],
    scale_filter: str,
    limit: int,
    offset: int,
) -> Dict[str, Any]:
    """Compute effective scale filter and query limit from a standard user's subscription."""
    if auth_repo is None or user is None or user.get("role") != "user" or int(user.get("id") or 0) <= 0:
        return {
            "scale_filter": scale_filter,
            "query_limit": limit,
            "query_offset": offset,
            "max_ideas": 0,
            "allowed_scale": "All",
            "exhausted": False,
        }
    sub = auth_repo.get_subscription(int(user["id"]))
    allowed_scale = str(sub.get("allowed_scale") or "All").strip() or "All"
    max_ideas = max(0, int(sub.get("max_ideas") or 0))
    eff_scale = allowed_scale if allowed_scale.lower() != "all" else scale_filter
    if max_ideas > 0:
        if offset >= max_ideas:
            return {
                "scale_filter": eff_scale,
                "query_limit": 1,
                "query_offset": 0,
                "max_ideas": max_ideas,
                "allowed_scale": allowed_scale,
                "exhausted": True,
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
    }


def clamp_idea_results(res: Dict[str, Any], constraints: Dict[str, Any]) -> Dict[str, Any]:
    """Clamp returned items and total count to the user's subscribed Manage Ideas quota."""
    max_ideas = int(constraints.get("max_ideas") or 0)
    allowed_scale = str(constraints.get("allowed_scale") or "All")
    if max_ideas > 0:
        actual_total = int(res.get("total") or 0)
        res["total"] = min(actual_total, max_ideas)
        if constraints.get("exhausted"):
            res["items"] = []
        else:
            res["items"] = (res.get("items") or [])[: int(constraints.get("query_limit") or 0)]
        res["count"] = len(res["items"])
        res["idea_limit"] = max_ideas
    res["allowed_scale"] = allowed_scale
    return res


def apply_user_stats_constraints(
    auth_repo: Optional[AuthRepository],
    user: Optional[Dict[str, Any]],
    stats_dict: Dict[str, Any],
) -> Dict[str, Any]:
    """Clamp dashboard/overview statistics for standard users according to Manage Ideas quota."""
    out = dict(stats_dict or {})
    if auth_repo is None or user is None or user.get("role") != "user" or int(user.get("id") or 0) <= 0:
        return out
    sub = auth_repo.get_subscription(int(user["id"]))
    allowed_scale = str(sub.get("allowed_scale") or "All").strip() or "All"
    allowed_section = str(sub.get("allowed_section") or "all").strip().lower() or "all"
    max_ideas = max(0, int(sub.get("max_ideas") or 0))
    out["plan_allowed_scale"] = allowed_scale
    out["plan_allowed_section"] = allowed_section
    out["plan_max_ideas"] = max_ideas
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
        ):
            if key in out and isinstance(out[key], (int, float)):
                out[key] = min(int(out[key]), max_ideas)
        if isinstance(out.get("recently_added_ideas"), list):
            out["recently_added_ideas"] = out["recently_added_ideas"][:max_ideas]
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


def clamp_subcategory_results(res: Dict[str, Any], constraints: Dict[str, Any]) -> Dict[str, Any]:
    """Clamp returned subcategory list and counts to the user's subscribed Manage Ideas quota."""
    max_ideas = int(constraints.get("max_ideas") or 0)
    allowed_scale = str(constraints.get("allowed_scale") or "All")
    if max_ideas > 0:
        subs = list(res.get("subcategories") or [])
        actual_total = int(res.get("total") or res.get("count") or len(subs))
        res["total"] = min(actual_total, max_ideas)
        if constraints.get("exhausted"):
            subs = []
        else:
            subs = subs[: int(constraints.get("query_limit") or 0)]
        for row in subs:
            if isinstance(row, dict):
                for ck in ("total_ideas", "international_ideas_count", "business_ideas_count", "ideas_count"):
                    if ck in row and isinstance(row[ck], (int, float)):
                        row[ck] = min(int(row[ck]), max_ideas)
        res["subcategories"] = subs
        res["count"] = len(subs)
        res["idea_limit"] = max_ideas
    res["allowed_scale"] = allowed_scale
    return res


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
            resp = RedirectResponse(url=f"/?google_error={quote(msg)}", status_code=302)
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
            f"Updated subscription for user #{target_id} -> {plan_name} ({status}, scale={allowed_scale}, max_ideas={max_ideas}, section={allowed_section})",
            extract_client_ip(request),
            extract_user_agent(request),
        )
        _broadcast({"event": "subscription_updated", "user_id": target_id, "subscription": sub})
        return JSONResponse({"ok": True, "subscription": sub})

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
        Route("/api/superadmin/activity-logs", superadmin_activity_logs, methods=["GET"]),
        Route("/api/superadmin/roles", superadmin_roles, methods=["GET"]),
        Route("/api/superadmin/settings", superadmin_get_settings, methods=["GET"]),
        Route("/api/superadmin/settings", superadmin_update_settings, methods=["PUT"]),
    ]
