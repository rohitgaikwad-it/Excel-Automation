# Security Architecture & Controls

This document summarizes the security controls implemented in **Business Matrix — Excel Automation**.

## 1. Authentication & Password Security
- **Argon2id Password Hashing**: Passwords are hashed using `argon2.PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)` in [`business_matrix_automation/api/auth_service.py`](../business_matrix_automation/api/auth_service.py).
- **Strong Password Policy**: `validate_password_strength()` enforces `8–128` characters with at least one uppercase letter, one lowercase letter, one digit, and one special character.
- **Strict Email Validation**: `validate_email_address()` validates length (`<= 254`), rejects whitespace/consecutive dots, validates local/domain parts and TLD, and normalizes addresses.
- **Session Cookies**: Sessions are issued via `HttpOnly`, `SameSite=Lax` cookies (`SESSION_COOKIE_NAME`, default `bm_session`) with `Secure` enabled automatically over HTTPS / `X-Forwarded-Proto: https` or when `SESSION_COOKIE_SECURE=true` ([`api/auth_routes.py`](../business_matrix_automation/api/auth_routes.py)).
- **Secret Signing**: `AUTH_SECRET_KEY` signs OTPs, session tokens, and OAuth state tokens using HMAC (`hmac.compare_digest` for constant-time comparison).

## 2. Multi-Factor / Email OTP & OAuth 2.0
- **Email OTP Verification**:
  - Configurable expiry (`OTP_EXPIRY_MINUTES`, default `5`), max attempts (`OTP_MAX_ATTEMPTS`, default `5`), and resend cooldown (`OTP_RESEND_COOLDOWN_SECONDS`, default `60`).
  - OTPs are hashed before persistence; resending invalidates prior OTPs and serializes concurrent resend requests.
  - Supports SMTP TLS/SSL (`SMTP_USE_TLS` / `SMTP_USE_SSL`) and strict `EMAIL_DELIVERY_MODE=smtp` in production.
- **Google OAuth 2.0 / OpenID Connect**:
  - CSRF-protected with signed `state` tokens stored in an `HttpOnly`, `SameSite=Lax` cookie and verified with `hmac.compare_digest`.
  - Rejects unverified Google emails and invalid/mismatched tokens.

## 3. Bot Protection (CAPTCHA) & Rate Limiting
- **CAPTCHA Verification**: Supports Google reCAPTCHA v2 (`RECAPTCHA_SITE_KEY` / `RECAPTCHA_SECRET_KEY`), Cloudflare Turnstile (`TURNSTILE_SITE_KEY` / `TURNSTILE_SECRET_KEY`), and a built-in challenge with replay protection (`CAPTCHA_REQUIRED=true`).
- **Brute-Force & Abuse Protection**:
  - Login attempt rate limiting (`LOGIN_RATE_LIMIT_ATTEMPTS=5` per `LOGIN_RATE_LIMIT_WINDOW_MINUTES=15`), triggering HTTP `429` (`RateLimitError` with `retry_after_seconds`) and forced CAPTCHA after `LOGIN_CAPTCHA_THRESHOLD=2`.
  - Per-IP rate limiting (`IP_RATE_LIMIT_PER_MINUTE=30`) using `X-Forwarded-For` / client IP extraction (`extract_client_ip`).

## 4. Role-Based Access Control (RBAC) & Subscription ACLs
- **Centralized Guard**: `AuthGuard.require_user(...)` in [`api/auth_routes.py`](../business_matrix_automation/api/auth_routes.py) enforces authentication, role checks (`user`, `admin`, `super_admin`), and granular permissions (e.g., `ideas:browse`, `profile:manage`, `favourites:manage`, `users:manage_permitted`, `categories:manage`, `subcategories:manage`, `ideas:manage_assigned`, `users:manage_all`, `admins:manage`, `subscriptions:manage`, `settings:manage`, `analytics:view_all`).
- **Subscription & Scope Filtering**: Queries and idea details are clamped and filtered by user subscription status, allowed scale, and category/subcategory ACLs (`apply_user_category_constraints`, `check_idea_record_access`, `clamp_idea_results`).
- **Programmatic API Key Auth**: Optional `API_AUTH_TOKEN` validated via `X-API-Key` or `Authorization: Bearer` using constant-time `hmac.compare_digest`.
- **Audit Logging**: Auth and admin actions are recorded with user ID, email, role, IP address, user-agent, and status (`auth_repo.log_activity`).

## 5. Transport, Headers, Container, Path & Data Protection
- **HTTP Security Headers**: Middleware in [`api/international_api.py`](../business_matrix_automation/api/international_api.py) sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Permissions-Policy: camera=(), microphone=(), geolocation=()`.
- **Non-Root Container Execution**: [`Dockerfile`](../Dockerfile) runs the application under a dedicated unprivileged `appuser` (`uid/gid 10001`).
- **CORS**: `CORSMiddleware` restricts cross-origin requests to configured `CORS_ALLOWED_ORIGINS` (plus `localhost` / `127.0.0.1` for local development) in [`api/international_api.py`](../business_matrix_automation/api/international_api.py).
- **Reverse Proxy Awareness**: `uvicorn` runs with `proxy_headers=True` and `forwarded_allow_ips="*"` ([`app.py`](../business_matrix_automation/app.py)), and auth routes honor `X-Forwarded-Proto`, `X-Forwarded-Host`, and `X-Forwarded-For` for HTTPS cookies and OAuth redirects.
- **Path Traversal Prevention**: Static asset serving (`serve_category_image` in [`api/integrated_api.py`](../business_matrix_automation/api/integrated_api.py)) rejects `/`, `\`, and `..`, resolves paths, and verifies `target.is_relative_to(cat_dir)`.
- **Parameterized Database Queries**: Database access uses SQLAlchemy ORM and parameterized PyMySQL / sqlite3 queries (`%s` / `?` placeholders).
- **Secret Masking & Git Hygiene**: `mask_secret()` masks API keys in UI/logs ([`config/settings.py`](../business_matrix_automation/config/settings.py)); `.env`, `*.db`, `logs/`, and `backup/` are excluded from Git via [`.gitignore`](../.gitignore) and Docker images via [`.dockerignore`](../.dockerignore).
