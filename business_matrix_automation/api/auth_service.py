"""Authentication, email validation, Argon2 password hashing, OTP, SMTP, CAPTCHA, and rate-limiting services."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import smtplib
import socket
import ssl
import threading
import time
from collections import defaultdict, deque
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Any, Deque, Dict, Optional, Tuple
from urllib.parse import urlencode

import requests
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from config.settings import Settings, get_fresh_settings, get_settings
from database.auth_db import AuthRepository, normalize_email, parse_dt, utc_now

logger = logging.getLogger("business_matrix.auth")

_EMAIL_REGEX = re.compile(
    r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+$"
)
_SPECIAL_CHAR_REGEX = re.compile(r"[^A-Za-z0-9\s]")

_PASSWORD_HASHER = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
)


class AuthError(Exception):
    """Base structured authentication/authorization exception."""

    def __init__(
        self,
        message: str,
        status_code: int = 400,
        code: str = "auth_error",
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.extra = extra or {}


class RateLimitError(AuthError):
    """Raised when an IP or account exceeds rate limits or cooldowns."""

    def __init__(self, message: str, retry_after_seconds: int = 60, extra: Optional[Dict[str, Any]] = None) -> None:
        merged = {"retry_after_seconds": max(1, int(retry_after_seconds)), **(extra or {})}
        super().__init__(message=message, status_code=429, code="rate_limited", extra=merged)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


def validate_email_address(email: str) -> str:
    """Validate strict email syntax and return normalized lowercase email."""
    raw = (email or "").strip()
    if not raw:
        raise AuthError("Email address is required.", status_code=400, code="invalid_email")
    if len(raw) > 254 or any(ch.isspace() for ch in raw):
        raise AuthError("Please enter a valid email address.", status_code=400, code="invalid_email")
    if raw.count("@") != 1:
        raise AuthError("Please enter a valid email address.", status_code=400, code="invalid_email")

    local_part, domain_part = raw.split("@", 1)
    if not local_part or len(local_part) > 64 or local_part.startswith(".") or local_part.endswith("."):
        raise AuthError("Invalid email local part.", status_code=400, code="invalid_email")
    if ".." in local_part or ".." in domain_part:
        raise AuthError("Invalid email format (consecutive dots are not allowed).", status_code=400, code="invalid_email")
    if not _EMAIL_REGEX.match(raw):
        raise AuthError("Please enter a valid email address (e.g. name@company.com).", status_code=400, code="invalid_email")

    tld = domain_part.rsplit(".", 1)[-1]
    if len(tld) < 2 or not tld.isalpha():
        raise AuthError("Email domain must have a valid top-level domain.", status_code=400, code="invalid_email")

    return normalize_email(raw)


def validate_password_strength(password: str) -> None:
    """Enforce strong password rules."""
    pw = password or ""
    if len(pw) < 8:
        raise AuthError("Password must be at least 8 characters long.", status_code=400, code="weak_password")
    if len(pw) > 128:
        raise AuthError("Password must not exceed 128 characters.", status_code=400, code="weak_password")
    if not any(c.isupper() for c in pw):
        raise AuthError("Password must contain at least one uppercase letter.", status_code=400, code="weak_password")
    if not any(c.islower() for c in pw):
        raise AuthError("Password must contain at least one lowercase letter.", status_code=400, code="weak_password")
    if not any(c.isdigit() for c in pw):
        raise AuthError("Password must contain at least one digit.", status_code=400, code="weak_password")
    if not _SPECIAL_CHAR_REGEX.search(pw):
        raise AuthError("Password must contain at least one special character.", status_code=400, code="weak_password")


def hash_password(password: str) -> str:
    """Hash a password using Argon2id."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Verify an Argon2id password hash."""
    if not password_hash or not password:
        return False
    try:
        return bool(_PASSWORD_HASHER.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def generate_otp_code() -> str:
    """Generate a cryptographically random 6-digit OTP code."""
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_otp_code(otp_code: str, salt: str, secret_key: str) -> str:
    """Compute keyed HMAC-SHA256 digest of OTP code + salt."""
    payload = f"{salt}:{otp_code}".encode("utf-8")
    return hmac.new(secret_key.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def create_session_token(secret_key: str) -> Tuple[str, str]:
    """Return (raw_cookie_token, hashed_db_token)."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_session_token(raw, secret_key)


def hash_session_token(raw_token: str, secret_key: str) -> str:
    """Hash a raw bearer/cookie token with server secret before DB lookup/storage."""
    return hmac.new(secret_key.encode("utf-8"), raw_token.encode("utf-8"), hashlib.sha256).hexdigest()


class AuthRateLimiter:
    """Thread-safe sliding-window rate limiter and suspicious login detector."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: Dict[str, Deque[float]] = defaultdict(deque)
        self._failures: Dict[str, Deque[float]] = defaultdict(deque)

    def _prune(self, dq: Deque[float], cutoff: float) -> None:
        while dq and dq[0] < cutoff:
            dq.popleft()

    def check_and_record_rate(
        self,
        key: str,
        limit: int,
        window_seconds: int,
        error_message: str = "Too many requests. Please wait and try again.",
    ) -> None:
        now = time.monotonic()
        cutoff = now - max(1, window_seconds)
        with self._lock:
            dq = self._events[key]
            self._prune(dq, cutoff)
            if len(dq) >= limit:
                retry_after = max(1, int(dq[0] + window_seconds - now))
                raise RateLimitError(error_message, retry_after_seconds=retry_after)
            dq.append(now)

    def record_login_failure(self, ip: str, email: str, window_seconds: int = 900) -> Tuple[int, int]:
        now = time.monotonic()
        cutoff = now - max(60, window_seconds)
        ip_key = f"fail_ip:{ip or 'unknown'}"
        em_key = f"fail_email:{normalize_email(email)}"
        with self._lock:
            dq_ip = self._failures[ip_key]
            self._prune(dq_ip, cutoff)
            dq_ip.append(now)

            dq_em = self._failures[em_key]
            self._prune(dq_em, cutoff)
            dq_em.append(now)
            return len(dq_ip), len(dq_em)

    def clear_login_failures(self, ip: str, email: str) -> None:
        with self._lock:
            self._failures.pop(f"fail_email:{normalize_email(email)}", None)
            self._failures.pop(f"fail_ip:{ip or 'unknown'}", None)

    def get_failure_counts(self, ip: str, email: str, window_seconds: int = 900) -> Tuple[int, int]:
        now = time.monotonic()
        cutoff = now - max(60, window_seconds)
        with self._lock:
            dq_ip = self._failures[f"fail_ip:{ip or 'unknown'}"]
            self._prune(dq_ip, cutoff)
            dq_em = self._failures[f"fail_email:{normalize_email(email)}"]
            self._prune(dq_em, cutoff)
            return len(dq_ip), len(dq_em)


class EmailService:
    """SMTP email delivery service configured via environment variables."""

    PURPOSE_META: Dict[str, Tuple[str, str]] = {
        "register": (
            "Verify your Business Matrix email address",
            "Welcome to Business Matrix. Use this one-time verification code to verify your email and complete your registration.",
        ),
        "login": (
            "Your Business Matrix sign-in code",
            "Use this one-time verification code to sign in securely to your Business Matrix account.",
        ),
        "password_reset": (
            "Reset your Business Matrix password",
            "We received a request to reset your Business Matrix password. Enter this verification code to continue.",
        ),
        "verify_email": (
            "Verify your Business Matrix email ownership",
            "Use this one-time verification code to confirm ownership of your email address.",
        ),
    }

    def _normalize_smtp_password(self, host: str, password: str) -> str:
        raw = (password or "").strip()
        # Google displays 16-char App Passwords in 4x4 space-separated groups; normalize if pasted with spaces.
        if "gmail" in (host or "").lower() and " " in raw:
            compact = raw.replace(" ", "")
            if len(compact) == 16 and compact.isalnum():
                return compact
        return raw

    def send_otp_email(
        self,
        to_email: str,
        otp_code: str,
        purpose: str,
        expires_minutes: int = 5,
        full_name: str = "",
        settings: Optional[Settings] = None,
    ) -> str:
        """Send OTP email via SMTP (or local dev mailbox log if SMTP is unconfigured in auto mode)."""
        cfg = settings or get_fresh_settings()
        try:
            clean_to_email = validate_email_address(to_email)
        except AuthError as exc:
            logger.error("Invalid recipient email for OTP delivery (%s): %s", purpose, exc.message)
            raise AuthError(
                "Unable to send verification email. Please enter a valid email address.",
                status_code=400,
                code="invalid_email",
                extra={"email_sent": False},
            ) from exc

        subject, intro = self.PURPOSE_META.get(
            purpose,
            ("Business Matrix Verification Code", "Use the following verification code to continue."),
        )
        clean_name = " ".join((full_name or "").strip().split())
        greeting = f"Hello {clean_name}," if clean_name else "Hello,"
        safe_greeting = html.escape(greeting)
        safe_intro = html.escape(intro)
        safe_subject = html.escape(subject)
        safe_otp = html.escape(otp_code)

        plain_body = (
            f"{greeting}\n\n"
            f"{intro}\n\n"
            f"Verification Code: {otp_code}\n\n"
            f"This code expires in {expires_minutes} minutes. Never share this code with anyone.\n"
            f"If you did not request this, you can safely ignore this email.\n\n"
            f"— Business Matrix Security"
        )
        html_body = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0; font-family:-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; background:#f8fafc; padding:24px; color:#0f172a;">
  <div style="max-width:540px; margin:0 auto; background:#ffffff; border-radius:16px; padding:32px; border:1px solid #e2e8f0; box-shadow:0 4px 16px rgba(15,23,42,0.05);">
    <div style="display:flex; align-items:center; justify-content:space-between; border-bottom:1px solid #f1f5f9; padding-bottom:14px; margin-bottom:18px;">
      <div style="font-weight:800; font-size:18px; color:#1e3a8a; letter-spacing:-0.02em;">BUSINESS MATRIX</div>
      <div style="font-size:11px; font-weight:600; color:#64748b; text-transform:uppercase; letter-spacing:0.06em;">Enterprise Opportunity Intelligence</div>
    </div>
    <h2 style="margin:0 0 12px; font-size:20px; color:#0f172a;">{safe_subject}</h2>
    <p style="margin:0 0 18px; color:#475569; font-size:14px; line-height:1.6;">{safe_greeting}<br><br>{safe_intro}</p>
    <div style="background:#f1f5f9; border:1px solid #cbd5e1; border-radius:12px; padding:20px; text-align:center; margin:22px 0;">
      <div style="font-size:11px; text-transform:uppercase; letter-spacing:1.2px; color:#64748b; font-weight:700; margin-bottom:8px;">One-Time Verification Code</div>
      <div style="font-size:34px; font-weight:800; letter-spacing:9px; color:#0f172a; font-family:'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace;">{safe_otp}</div>
    </div>
    <p style="margin:0 0 10px; color:#dc2626; font-size:13px; font-weight:600;">This verification code expires in {expires_minutes} minutes.</p>
    <p style="margin:0; color:#64748b; font-size:12px; line-height:1.5;">If you did not initiate this request, you can safely ignore this message. Never share this code with anyone.</p>
  </div>
</body>
</html>"""

        smtp_host = (cfg.smtp_host or "").strip()
        smtp_port = int(getattr(cfg, "smtp_port", 587) or 587)
        smtp_user = (cfg.smtp_user or "").strip()
        smtp_password = self._normalize_smtp_password(smtp_host, cfg.smtp_password)
        smtp_configured = bool(smtp_host and smtp_user and smtp_password)
        mode = (cfg.email_delivery_mode or "auto").strip().lower()
        timeout_sec = max(5, int(getattr(cfg, "smtp_timeout_seconds", 15) or 15))

        if mode == "smtp" and not smtp_configured:
            logger.error(
                "SMTP delivery aborted: EMAIL_DELIVERY_MODE=smtp but required SMTP credentials are missing (host=%s, user=%s).",
                smtp_host or "<missing>",
                smtp_user or "<missing>",
            )
            raise AuthError(
                "Unable to send verification email. Please try again.",
                status_code=500,
                code="smtp_not_configured",
                extra={"email_sent": False},
            )

        if mode in {"smtp", "auto"} and smtp_configured:
            sender_email = (cfg.smtp_from_email or smtp_user).strip()
            try:
                sender_email = validate_email_address(sender_email)
            except AuthError as exc:
                logger.error("Invalid SMTP sender email configuration: %s", sender_email)
                raise AuthError(
                    "Unable to send verification email. Please try again.",
                    status_code=500,
                    code="smtp_not_configured",
                    extra={"email_sent": False},
                ) from exc

            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = formataddr((cfg.smtp_from_name, sender_email))
            msg["To"] = clean_to_email
            msg["Date"] = formatdate(localtime=False)
            msg["Message-ID"] = make_msgid(domain=sender_email.split("@")[-1])
            msg.set_content(plain_body)
            msg.add_alternative(html_body, subtype="html")

            use_ssl = bool(cfg.smtp_use_ssl)
            use_tls = bool(cfg.smtp_use_tls)
            if use_ssl and use_tls:
                logger.warning(
                    "Both SMTP_USE_SSL and SMTP_USE_TLS are enabled; preferring STARTTLS on port 587 or SSL otherwise."
                )
                if smtp_port == 587:
                    use_ssl = False

            logger.info(
                "Attempting OTP email delivery | to=%s | purpose=%s | host=%s | port=%d | tls=%s | ssl=%s | mode=%s",
                clean_to_email,
                purpose,
                smtp_host,
                smtp_port,
                use_tls,
                use_ssl,
                mode,
            )

            ssl_context = ssl.create_default_context()
            try:
                if use_ssl:
                    with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=timeout_sec, context=ssl_context) as server:
                        server.ehlo()
                        server.login(smtp_user, smtp_password)
                        logger.info("SMTP authentication succeeded | user=%s | host=%s", smtp_user, smtp_host)
                        refused = server.send_message(msg)
                else:
                    with smtplib.SMTP(smtp_host, smtp_port, timeout=timeout_sec) as server:
                        server.ehlo()
                        if use_tls:
                            server.starttls(context=ssl_context)
                            server.ehlo()
                        server.login(smtp_user, smtp_password)
                        logger.info("SMTP authentication succeeded | user=%s | host=%s", smtp_user, smtp_host)
                        refused = server.send_message(msg)

                if refused:
                    logger.error(
                        "SMTP server refused recipient(s) | to=%s | purpose=%s | refused=%s",
                        clean_to_email,
                        purpose,
                        refused,
                    )
                    raise AuthError(
                        "Unable to send verification email. Please try again.",
                        status_code=502,
                        code="smtp_recipient_refused",
                        extra={"email_sent": False},
                    )

                logger.info(
                    "Email delivery succeeded | to=%s | purpose=%s | host=%s",
                    clean_to_email,
                    purpose,
                    smtp_host,
                )
                return "smtp"
            except AuthError:
                raise
            except smtplib.SMTPAuthenticationError as exc:
                logger.error(
                    "SMTP authentication failed | user=%s | host=%s:%d | smtp_code=%s | detail=%s",
                    smtp_user,
                    smtp_host,
                    smtp_port,
                    exc.smtp_code,
                    exc.smtp_error,
                )
                raise AuthError(
                    "Unable to send verification email. Please try again.",
                    status_code=502,
                    code="smtp_auth_failed",
                    extra={"email_sent": False},
                ) from exc
            except smtplib.SMTPServerDisconnected as exc:
                logger.error(
                    "SMTP connection unexpectedly closed | to=%s | host=%s:%d | detail=%s "
                    "(for Gmail SMTP, verify 2-Step Verification and a 16-character Google App Password in .env)",
                    clean_to_email,
                    smtp_host,
                    smtp_port,
                    exc,
                )
                raise AuthError(
                    "Unable to send verification email. Please try again.",
                    status_code=502,
                    code="smtp_auth_failed",
                    extra={"email_sent": False},
                ) from exc
            except smtplib.SMTPRecipientsRefused as exc:
                logger.error(
                    "SMTP recipient rejected | to=%s | purpose=%s | detail=%s",
                    clean_to_email,
                    purpose,
                    exc.recipients,
                )
                raise AuthError(
                    "Unable to send verification email. Please try again.",
                    status_code=400,
                    code="smtp_recipient_refused",
                    extra={"email_sent": False},
                ) from exc
            except smtplib.SMTPSenderRefused as exc:
                logger.error(
                    "SMTP sender rejected | from=%s | smtp_code=%s | detail=%s",
                    sender_email,
                    exc.smtp_code,
                    exc.smtp_error,
                )
                raise AuthError(
                    "Unable to send verification email. Please try again.",
                    status_code=502,
                    code="smtp_sender_refused",
                    extra={"email_sent": False},
                ) from exc
            except smtplib.SMTPDataError as exc:
                logger.error(
                    "SMTP data/sending restriction error | to=%s | smtp_code=%s | detail=%s",
                    clean_to_email,
                    exc.smtp_code,
                    exc.smtp_error,
                )
                raise AuthError(
                    "Unable to send verification email. Please try again.",
                    status_code=502,
                    code="smtp_sending_restricted",
                    extra={"email_sent": False},
                ) from exc
            except (smtplib.SMTPConnectError, TimeoutError, socket.timeout, OSError) as exc:
                logger.error(
                    "SMTP connection or timeout error | host=%s:%d | to=%s | detail=%s",
                    smtp_host,
                    smtp_port,
                    clean_to_email,
                    exc,
                )
                raise AuthError(
                    "Unable to send verification email. Please try again.",
                    status_code=502,
                    code="smtp_connection_failed",
                    extra={"email_sent": False},
                ) from exc
            except smtplib.SMTPException as exc:
                logger.error("SMTP delivery failed | to=%s | detail=%s", clean_to_email, exc)
                raise AuthError(
                    "Unable to send verification email. Please try again.",
                    status_code=502,
                    code="smtp_delivery_failed",
                    extra={"email_sent": False},
                ) from exc
            except Exception as exc:
                logger.error("Unexpected SMTP delivery error | to=%s | detail=%s", clean_to_email, exc)
                raise AuthError(
                    "Unable to send verification email. Please try again.",
                    status_code=502,
                    code="smtp_delivery_failed",
                    extra={"email_sent": False},
                ) from exc

        # Local development fallback when SMTP is not yet configured (auto/console)
        cfg.ensure_directories()
        mailbox_path = cfg.log_dir / "otp_dev_mailbox.log"
        stamp = utc_now().strftime("%Y-%m-%d %H:%M:%S UTC")
        with open(mailbox_path, "a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] TO={clean_to_email} | PURPOSE={purpose} | OTP={otp_code} | EXPIRES_MIN={expires_minutes}\n")
        logger.warning(
            "SMTP not configured (EMAIL_DELIVERY_MODE=%s); logged %s OTP for %s to %s",
            mode,
            purpose,
            clean_to_email,
            mailbox_path,
        )
        return "dev_log"


def _sign_b64_payload(payload: Dict[str, Any], secret_key: str) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(secret_key.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verify_b64_payload(signed_token: str, secret_key: str) -> Optional[Dict[str, Any]]:
    parts = (signed_token or "").strip().split(".", 1)
    if len(parts) != 2:
        return None
    b64, sig = parts
    expected_sig = hmac.new(secret_key.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(data, dict):
            return None
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
    except Exception:
        return None


def create_builtin_captcha_challenge(settings: Optional[Settings] = None) -> Dict[str, Any]:
    """Create a cryptographically signed, single-use interactive robot-check challenge."""
    cfg = settings or get_fresh_settings()
    a = secrets.randbelow(8) + 2
    b = secrets.randbelow(8) + 2
    nonce = secrets.token_urlsafe(12)
    exp = int(time.time()) + 300
    token = _sign_b64_payload({"nonce": nonce, "exp": exp, "ans": str(a + b)}, cfg.auth_secret_key)
    return {
        "challenge_token": token,
        "question": f"{a} + {b}",
        "expires_in_seconds": 300,
    }


def create_google_oauth_state(settings: Optional[Settings] = None) -> str:
    cfg = settings or get_fresh_settings()
    return _sign_b64_payload(
        {"nonce": secrets.token_urlsafe(16), "exp": int(time.time()) + 600, "kind": "google_oauth"},
        cfg.auth_secret_key,
    )


def verify_google_oauth_state(state_token: str, settings: Optional[Settings] = None) -> bool:
    cfg = settings or get_fresh_settings()
    data = _verify_b64_payload(state_token, cfg.auth_secret_key)
    return bool(data and data.get("kind") == "google_oauth")


class CaptchaVerifier:
    """Backend CAPTCHA token verifier for built-in HMAC challenges, Google reCAPTCHA, and Cloudflare Turnstile."""

    VERIFY_URLS = {
        "recaptcha": "https://www.google.com/recaptcha/api/siteverify",
        "turnstile": "https://challenges.cloudflare.com/turnstile/v0/siteverify",
    }

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._used_nonces: Dict[str, int] = {}

    def _verify_builtin(self, token: str, cfg: Settings) -> Tuple[bool, str]:
        if "::" not in token:
            return False, "Please complete the 'I'm not a robot' verification."
        signed_part, user_ans = token.rsplit("::", 1)
        data = _verify_b64_payload(signed_part, cfg.auth_secret_key)
        if not data:
            return False, "Verification challenge expired or invalid. Please try again."
        nonce = str(data.get("nonce") or "")
        expected = str(data.get("ans") or "")
        if not nonce or not expected:
            return False, "Invalid verification challenge."
        now_ts = int(time.time())
        with self._lock:
            expired = [k for k, v in self._used_nonces.items() if v < now_ts]
            for k in expired:
                self._used_nonces.pop(k, None)
            if nonce in self._used_nonces:
                return False, "Verification challenge already used. Please solve a new check."
            if str(user_ans).strip() != expected:
                return False, "Incorrect verification answer. Please try again."
            self._used_nonces[nonce] = int(data.get("exp", now_ts + 300))
        return True, "ok"

    def verify(
        self,
        token: str,
        remote_ip: str = "",
        settings: Optional[Settings] = None,
    ) -> Tuple[bool, str]:
        cfg = settings or get_settings()
        if not cfg.captcha_required:
            return True, "captcha_disabled"

        provider = (cfg.captcha_provider or "recaptcha").strip().lower()
        clean_token = (token or "").strip()
        if not clean_token:
            return False, "Please complete the 'I'm not a robot' verification."

        if provider == "builtin":
            return self._verify_builtin(clean_token, cfg)

        if provider not in self.VERIFY_URLS:
            return False, f"Unsupported CAPTCHA provider: {provider}"

        secret = cfg.recaptcha_secret_key if provider == "recaptcha" else cfg.turnstile_secret_key
        if not secret:
            return False, f"Server CAPTCHA secret key is missing for provider '{provider}'."

        payload: Dict[str, str] = {"secret": secret, "response": clean_token}
        if remote_ip:
            payload["remoteip"] = remote_ip

        try:
            resp = requests.post(self.VERIFY_URLS[provider], data=payload, timeout=6.0)
            if resp.status_code != 200:
                return False, f"CAPTCHA verification service returned HTTP {resp.status_code}."
            body = resp.json()
        except Exception as exc:
            logger.warning("CAPTCHA verification network failure (%s): %s", provider, exc)
            return False, "Robot verification failed or could not reach verification server."

        if bool(body.get("success")):
            return True, "ok"

        error_codes = body.get("error-codes") or []
        return False, f"Robot verification rejected ({', '.join(map(str, error_codes)) or 'invalid token'})."


class AuthService:
    """High-level orchestration for registration, login, OTP, password reset, and sessions."""

    def __init__(
        self,
        auth_repo: AuthRepository,
        email_service: Optional[EmailService] = None,
        captcha_verifier: Optional[CaptchaVerifier] = None,
        rate_limiter: Optional[AuthRateLimiter] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        self.auth_repo = auth_repo
        self.email_service = email_service or EmailService()
        self.captcha_verifier = captcha_verifier or CaptchaVerifier()
        self.rate_limiter = rate_limiter or AuthRateLimiter()
        self._settings_override = settings
        self._otp_locks_guard = threading.Lock()
        self._otp_email_locks: Dict[str, threading.Lock] = {}

    def _get_otp_lock(self, norm_email: str) -> threading.Lock:
        with self._otp_locks_guard:
            lock = self._otp_email_locks.get(norm_email)
            if lock is None:
                lock = threading.Lock()
                self._otp_email_locks[norm_email] = lock
            return lock

    @property
    def settings(self) -> Settings:
        return self._settings_override or get_fresh_settings()

    def _has_valid_google_oauth(self, cfg: Settings) -> bool:
        cid = (cfg.google_client_id or "").strip()
        csec = (cfg.google_client_secret or "").strip()
        if not cid or not csec or len(csec) < 12:
            return False
        low_id = cid.lower()
        low_sec = csec.lower()
        for bad in ("your-", "your_", "replace", "example", "placeholder", "changeme"):
            if bad in low_id or bad in low_sec:
                return False
        return bool(re.match(r"^[0-9]+-[a-z0-9._-]+\.apps\.googleusercontent\.com$", low_id))

    def get_public_config(self) -> Dict[str, Any]:
        cfg = self.settings
        provider = (cfg.captcha_provider or "recaptcha").strip().lower()
        site_key = cfg.recaptcha_site_key if provider == "recaptcha" else (cfg.turnstile_site_key if provider == "turnstile" else "")
        google_ok = self._has_valid_google_oauth(cfg)
        return {
            "auth_required": bool(cfg.auth_required),
            "captcha_enabled": bool(cfg.captcha_required),
            "captcha_provider": provider,
            "captcha_site_key": site_key,
            "otp_expiry_minutes": cfg.otp_expiry_minutes,
            "otp_max_attempts": cfg.otp_max_attempts,
            "otp_resend_cooldown_seconds": cfg.otp_resend_cooldown_seconds,
            "smtp_configured": bool(cfg.smtp_host and cfg.smtp_user and cfg.smtp_password),
            "google_oauth_enabled": google_ok,
            "google_client_id": cfg.google_client_id if google_ok else "",
        }

    def build_google_oauth_url(self, redirect_uri: str, state_token: str) -> str:
        cfg = self.settings
        if not self._has_valid_google_oauth(cfg):
            raise AuthError(
                "Google Sign-In requires a real Google Cloud OAuth GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env (replace any placeholder text).",
                status_code=503,
                code="google_oauth_not_configured",
            )
        params = {
            "client_id": cfg.google_client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "prompt": "select_account",
            "access_type": "online",
            "state": state_token,
        }
        return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"

    def authenticate_google_callback(
        self,
        code: str,
        redirect_uri: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> Dict[str, Any]:
        cfg = self.settings
        if not self._has_valid_google_oauth(cfg):
            raise AuthError(
                "Google Sign-In requires a real Google Cloud OAuth GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env.",
                status_code=503,
                code="google_oauth_not_configured",
            )
        clean_code = (code or "").strip()
        if not clean_code:
            raise AuthError("Missing Google authorization code.", status_code=400, code="google_missing_code")

        try:
            tok_resp = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": clean_code,
                    "client_id": cfg.google_client_id,
                    "client_secret": cfg.google_client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
                timeout=10.0,
            )
        except Exception as exc:
            logger.warning("Google OAuth token exchange network error: %s", exc)
            raise AuthError("Could not reach Google authentication server.", status_code=502, code="google_network_error")

        if tok_resp.status_code != 200:
            logger.warning("Google OAuth token exchange failed HTTP %s", tok_resp.status_code)
            raise AuthError("Google sign-in authorization failed or expired. Please try again.", status_code=401, code="google_token_error")

        tok_data = tok_resp.json() or {}
        id_token = str(tok_data.get("id_token") or "").strip()
        if not id_token:
            raise AuthError("Google did not return an ID token.", status_code=401, code="google_missing_id_token")

        try:
            info_resp = requests.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"id_token": id_token},
                timeout=10.0,
            )
        except Exception as exc:
            logger.warning("Google tokeninfo network error: %s", exc)
            raise AuthError("Could not verify Google account identity.", status_code=502, code="google_verify_error")

        if info_resp.status_code != 200:
            raise AuthError("Invalid Google ID token.", status_code=401, code="google_invalid_token")

        claims = info_resp.json() or {}
        if str(claims.get("aud") or "").strip() != cfg.google_client_id:
            raise AuthError("Google ID token audience mismatch.", status_code=401, code="google_aud_mismatch")
        iss_val = str(claims.get("iss") or "").strip()
        if iss_val and iss_val not in {"accounts.google.com", "https://accounts.google.com"}:
            raise AuthError("Google ID token issuer invalid.", status_code=401, code="google_iss_invalid")
        exp_raw = claims.get("exp")
        if exp_raw is not None:
            try:
                if int(float(exp_raw)) < int(time.time()):
                    raise AuthError("Google ID token has expired.", status_code=401, code="google_token_expired")
            except ValueError:
                raise AuthError("Invalid Google ID token expiry.", status_code=401, code="google_invalid_token")
        if str(claims.get("email_verified") or "").lower() != "true":
            raise AuthError("Your Google email address is not verified.", status_code=403, code="google_email_unverified")

        norm_email = validate_email_address(str(claims.get("email") or ""))
        google_name = " ".join(str(claims.get("name") or "").strip().split()) or norm_email.split("@", 1)[0]

        user_row = self.auth_repo.get_user_raw_by_email(norm_email)
        if user_row is not None:
            if not bool(user_row["is_active"]):
                raise AuthError("This account has been deactivated. Contact an administrator.", status_code=403, code="account_disabled")
            uid = int(user_row["id"])
            if not bool(user_row["is_email_verified"]):
                self.auth_repo.set_user_email_verified(uid)
            user = self.auth_repo.get_user_by_id(uid)
        else:
            user = self.auth_repo.create_user(
                email=norm_email,
                password_hash=hash_password(secrets.token_urlsafe(32)),
                full_name=google_name,
                role_name="user",
                is_email_verified=True,
                is_active=True,
            )
        assert user is not None
        uid = int(user["id"])
        session_token = self._issue_single_device_session(
            user_id=uid,
            email=norm_email,
            role_name=str(user.get("role") or "user"),
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.auth_repo.reset_login_success(uid, ip_address=ip_address)
        self.rate_limiter.clear_login_failures(ip_address, norm_email)
        full_user = self.auth_repo.get_user_by_id(uid, include_permissions=True)
        assert full_user is not None
        self.auth_repo.log_activity(
            action="google_login_success",
            status="SUCCESS",
            user_id=uid,
            email=norm_email,
            role_name=full_user["role"],
            details="User signed in directly via Google OAuth 2.0",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {
            "ok": True,
            "user": full_user,
            "session_token": session_token,
        }

    def is_login_captcha_required(self, email: str, ip_address: str, user_row: Optional[Dict[str, Any]] = None) -> bool:
        cfg = self.settings
        if not cfg.captcha_required:
            return False
        threshold = max(1, cfg.login_captcha_threshold)
        if user_row:
            if int(user_row.get("failed_login_attempts") or 0) >= threshold:
                return True
            locked_dt = parse_dt(user_row.get("locked_until"))
            if locked_dt and locked_dt > utc_now():
                return True
        ip_fails, em_fails = self.rate_limiter.get_failure_counts(
            ip_address,
            email,
            window_seconds=cfg.login_rate_limit_window_minutes * 60,
        )
        return ip_fails >= threshold or em_fails >= threshold

    def _require_captcha(
        self,
        captcha_token: str,
        ip_address: str,
        user_agent: str,
        email: str,
        action_context: str,
    ) -> None:
        ok, reason = self.captcha_verifier.verify(captcha_token, remote_ip=ip_address, settings=self.settings)
        if not ok:
            self.auth_repo.log_activity(
                action="captcha_failed",
                status="BLOCKED",
                email=email,
                details=f"{action_context}: {reason}",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            raise AuthError(
                reason,
                status_code=403,
                code="captcha_required",
                extra={"captcha_required": True},
            )

    def check_email(self, email: str, ip_address: str) -> Dict[str, Any]:
        cfg = self.settings
        self.rate_limiter.check_and_record_rate(
            f"check_email:{ip_address}",
            limit=cfg.ip_rate_limit_per_minute,
            window_seconds=60,
            error_message="Too many email checks. Please wait a minute.",
        )
        norm_email = validate_email_address(email)
        user_row = self.auth_repo.get_user_raw_by_email(norm_email)
        exists = user_row is not None
        verified = bool(user_row["is_email_verified"]) if user_row else False
        active = bool(user_row["is_active"]) if user_row else True
        captcha_req = self.is_login_captcha_required(norm_email, ip_address, user_row=user_row)
        return {
            "valid": True,
            "email": norm_email,
            "exists": exists,
            "is_verified": verified,
            "is_active": active,
            "captcha_required": captcha_req,
            "next_step": "login" if (exists and verified) else ("verify_otp" if exists else "register"),
        }

    def _issue_otp(
        self,
        email: str,
        purpose: str,
        user_id: Optional[int],
        full_name: str,
        ip_address: str,
        user_agent: str,
        bypass_cooldown: bool = False,
    ) -> Dict[str, Any]:
        cfg = self.settings
        norm_email = validate_email_address(email)
        self.rate_limiter.check_and_record_rate(
            f"otp_ip:{ip_address}",
            limit=max(10, cfg.ip_rate_limit_per_minute),
            window_seconds=300,
            error_message="Too many OTP requests from your network. Please try again shortly.",
        )

        email_lock = self._get_otp_lock(f"{norm_email}:{purpose}")
        with email_lock:
            latest = self.auth_repo.get_latest_otp(norm_email, purpose, unused_only=False)
            resend_count = 0
            if latest is not None:
                last_sent = parse_dt(latest.get("last_sent_at"))
                if not bypass_cooldown and last_sent is not None:
                    elapsed = (utc_now() - last_sent).total_seconds()
                    if elapsed < cfg.otp_resend_cooldown_seconds:
                        remaining = int(cfg.otp_resend_cooldown_seconds - elapsed) + 1
                        logger.warning(
                            "OTP resend blocked by cooldown | email=%s | purpose=%s | retry_after=%ds",
                            norm_email,
                            purpose,
                            remaining,
                        )
                        raise RateLimitError(
                            f"Please wait {remaining}s before requesting another verification code.",
                            retry_after_seconds=remaining,
                            extra={"email_sent": False},
                        )
                created_at = parse_dt(latest.get("created_at"))
                if created_at and (utc_now() - created_at).total_seconds() < 3600:
                    resend_count = int(latest.get("resend_count") or 0) + 1
                    if resend_count > 6:
                        logger.warning(
                            "OTP hourly resend limit reached | email=%s | purpose=%s | resend_count=%d",
                            norm_email,
                            purpose,
                            resend_count,
                        )
                        raise RateLimitError(
                            "Hourly OTP resend limit reached. Please try again later.",
                            retry_after_seconds=600,
                            extra={"email_sent": False},
                        )

            otp_code = generate_otp_code()
            salt = secrets.token_hex(16)
            otp_hash = hash_otp_code(otp_code, salt, cfg.auth_secret_key)

            logger.info(
                "Generated hashed OTP challenge | email=%s | purpose=%s | expires_minutes=%d | resend_count=%d",
                norm_email,
                purpose,
                cfg.otp_expiry_minutes,
                resend_count,
            )

            try:
                delivery = self.email_service.send_otp_email(
                    to_email=norm_email,
                    otp_code=otp_code,
                    purpose=purpose,
                    expires_minutes=cfg.otp_expiry_minutes,
                    full_name=full_name,
                    settings=cfg,
                )
            except AuthError as exc:
                self.auth_repo.log_activity(
                    action="otp_send_failed",
                    status="FAILED",
                    user_id=user_id,
                    email=norm_email,
                    details=f"purpose={purpose}, code={exc.code}",
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                raise

            # Persist OTP challenge and invalidate previous OTPs ONLY after the provider accepts the email
            self.auth_repo.create_otp_challenge(
                email=norm_email,
                purpose=purpose,
                otp_hash=otp_hash,
                otp_salt=salt,
                expires_minutes=cfg.otp_expiry_minutes,
                max_attempts=cfg.otp_max_attempts,
                user_id=user_id,
                ip_address=ip_address,
                resend_count=resend_count,
            )
            self.auth_repo.log_activity(
                action="otp_sent",
                status="SUCCESS",
                user_id=user_id,
                email=norm_email,
                details=f"purpose={purpose}, delivery={delivery}, resend_count={resend_count}",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            logger.info(
                "OTP challenge stored and email accepted | email=%s | purpose=%s | delivery=%s | resend_count=%d",
                norm_email,
                purpose,
                delivery,
                resend_count,
            )
            return {
                "email": norm_email,
                "purpose": purpose,
                "expires_in_seconds": cfg.otp_expiry_minutes * 60,
                "cooldown_seconds": cfg.otp_resend_cooldown_seconds,
                "delivery": delivery,
                "resend_count": resend_count,
                "email_sent": True,
            }

    def register_user(
        self,
        email: str,
        password: str,
        full_name: str,
        captcha_token: str,
        ip_address: str = "",
        user_agent: str = "",
        requested_role: Optional[str] = None,
        requested_role_id: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Public registration: strictly USER role only, CAPTCHA verified, password hashed, OTP issued."""
        norm_email = validate_email_address(email)

        # Reject any attempt to specify Admin or Super Admin via public registration
        if requested_role is not None and str(requested_role).strip().lower() not in {"", "user"}:
            self.auth_repo.log_activity(
                action="privilege_escalation_blocked",
                status="BLOCKED",
                email=norm_email,
                details=f"Public registration attempted role={requested_role}",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            raise AuthError(
                "Privilege escalation denied: public registration can only create standard User accounts.",
                status_code=403,
                code="forbidden_role_assignment",
            )
        if requested_role_id is not None:
            user_role = self.auth_repo.get_role_by_name("user")
            if user_role and str(requested_role_id) != str(user_role["id"]):
                self.auth_repo.log_activity(
                    action="privilege_escalation_blocked",
                    status="BLOCKED",
                    email=norm_email,
                    details=f"Public registration attempted role_id={requested_role_id}",
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                raise AuthError(
                    "Privilege escalation denied: public registration can only create standard User accounts.",
                    status_code=403,
                    code="forbidden_role_assignment",
                )

        self.rate_limiter.check_and_record_rate(
            f"register_ip:{ip_address}",
            limit=10,
            window_seconds=300,
            error_message="Too many registration attempts. Please try again later.",
        )

        self._require_captcha(captcha_token, ip_address, user_agent, norm_email, "registration")

        clean_name = " ".join((full_name or "").strip().split())
        if len(clean_name) < 2:
            raise AuthError("Please enter your full name (at least 2 characters).", status_code=400, code="invalid_name")

        validate_password_strength(password)

        existing = self.auth_repo.get_user_raw_by_email(norm_email)
        if existing is not None:
            if bool(existing["is_email_verified"]):
                self.auth_repo.log_activity(
                    action="register_duplicate_blocked",
                    status="BLOCKED",
                    user_id=int(existing["id"]),
                    email=norm_email,
                    details="Duplicate verified email registration rejected.",
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                raise AuthError(
                    "An account with this email already exists. Please log in instead.",
                    status_code=409,
                    code="duplicate_email",
                )
            pw_hash = hash_password(password)
            user = self.auth_repo.refresh_pending_unverified_user(
                user_id=int(existing["id"]),
                password_hash=pw_hash,
                full_name=clean_name,
            )
        else:
            pw_hash = hash_password(password)
            user = self.auth_repo.create_user(
                email=norm_email,
                password_hash=pw_hash,
                full_name=clean_name,
                role_name="user",
                is_email_verified=False,
                is_active=True,
            )

        otp_info = self._issue_otp(
            email=norm_email,
            purpose="register",
            user_id=int(user["id"]),
            full_name=clean_name,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.auth_repo.log_activity(
            action="register_started",
            status="SUCCESS",
            user_id=int(user["id"]),
            email=norm_email,
            role_name="user",
            details="User registered; OTP verification required.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {
            "success": True,
            "ok": True,
            "message": "Verification OTP sent successfully.",
            "email_sent": True,
            "requires_otp": True,
            "user_id": user["id"],
            **otp_info,
        }

    def send_otp(
        self,
        email: str,
        purpose: str,
        captcha_token: str = "",
        ip_address: str = "",
        user_agent: str = "",
        force_captcha: bool = False,
    ) -> Dict[str, Any]:
        if purpose not in {"register", "login", "password_reset", "verify_email"}:
            raise AuthError("Invalid OTP purpose.", status_code=400, code="invalid_purpose")
        norm_email = validate_email_address(email)
        user_row = self.auth_repo.get_user_raw_by_email(norm_email)

        if purpose == "login":
            if user_row is None or not bool(user_row["is_email_verified"]):
                raise AuthError("No verified account found for this email address.", status_code=404, code="user_not_found")
            if not bool(user_row["is_active"]):
                raise AuthError("This account has been deactivated. Contact an administrator.", status_code=403, code="account_disabled")
            if self.is_login_captcha_required(norm_email, ip_address, user_row=user_row):
                self._require_captcha(captcha_token, ip_address, user_agent, norm_email, "login_otp")
        elif purpose == "password_reset":
            recent_reset = self.auth_repo.get_latest_otp(norm_email, "password_reset", unused_only=False)
            in_active_reset_window = False
            if not force_captcha and recent_reset is not None and not (captcha_token or "").strip():
                created_dt = parse_dt(recent_reset.get("created_at"))
                if created_dt and (utc_now() - created_dt).total_seconds() <= 900:
                    in_active_reset_window = True
            if not in_active_reset_window:
                self._require_captcha(captcha_token, ip_address, user_agent, norm_email, "password_reset")
            if user_row is None:
                # Don't leak existence on password reset
                return {
                    "success": True,
                    "ok": True,
                    "email_sent": False,
                    "email": norm_email,
                    "purpose": purpose,
                    "message": "If an account exists for this email, a verification code has been sent.",
                    "expires_in_seconds": self.settings.otp_expiry_minutes * 60,
                    "cooldown_seconds": self.settings.otp_resend_cooldown_seconds,
                }
        elif purpose in {"register", "verify_email"}:
            if user_row is None:
                raise AuthError("Please submit your registration details first.", status_code=404, code="user_not_found")
            if bool(user_row["is_email_verified"]) and purpose == "register":
                raise AuthError("Email is already verified. Please log in.", status_code=409, code="already_verified")

        logger.info("OTP send/resend requested | email=%s | purpose=%s | ip=%s", norm_email, purpose, ip_address)
        info = self._issue_otp(
            email=norm_email,
            purpose=purpose,
            user_id=int(user_row["id"]) if user_row else None,
            full_name=str(user_row.get("full_name") or "") if user_row else "",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {
            "success": True,
            "ok": True,
            "message": "Verification OTP sent successfully.",
            "email_sent": True,
            **info,
        }

    def _verify_otp_challenge(
        self,
        email: str,
        purpose: str,
        otp_code: str,
        ip_address: str,
        user_agent: str,
    ) -> Dict[str, Any]:
        cfg = self.settings
        norm_email = validate_email_address(email)
        code_clean = (otp_code or "").strip()
        logger.info("OTP verification attempt | email=%s | purpose=%s", norm_email, purpose)
        if not code_clean.isdigit() or len(code_clean) != 6:
            logger.warning("OTP verification rejected (invalid format) | email=%s | purpose=%s", norm_email, purpose)
            raise AuthError("Please enter a valid 6-digit verification code.", status_code=400, code="invalid_otp_format")

        otp_row = self.auth_repo.get_latest_otp(norm_email, purpose, unused_only=True)
        if otp_row is None:
            logger.warning("OTP verification failed (no active code) | email=%s | purpose=%s", norm_email, purpose)
            raise AuthError(
                "No active verification code found. Please request a new OTP.",
                status_code=400,
                code="otp_not_found",
            )

        otp_id = int(otp_row["id"])
        exp_dt = parse_dt(otp_row.get("expires_at"))
        if exp_dt is None or utc_now() > exp_dt:
            self.auth_repo.mark_otp_used(otp_id, mark_verified=False)
            self.auth_repo.log_activity(
                action="otp_expired",
                status="FAILED",
                user_id=otp_row.get("user_id"),
                email=norm_email,
                details=f"purpose={purpose}",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            logger.warning("OTP verification failed (expired) | email=%s | purpose=%s | otp_id=%d", norm_email, purpose, otp_id)
            raise AuthError(
                "Verification code has expired (valid for 5 minutes). Please request a new code.",
                status_code=400,
                code="otp_expired",
            )

        attempts = int(otp_row.get("attempts") or 0)
        max_attempts = int(otp_row.get("max_attempts") or cfg.otp_max_attempts)
        if attempts >= max_attempts:
            self.auth_repo.mark_otp_used(otp_id, mark_verified=False)
            logger.warning("OTP verification failed (max attempts exceeded) | email=%s | purpose=%s | otp_id=%d", norm_email, purpose, otp_id)
            raise AuthError(
                "Maximum OTP verification attempts exceeded. Please request a new code.",
                status_code=429,
                code="otp_attempts_exceeded",
            )

        expected_hash = hash_otp_code(code_clean, str(otp_row["otp_salt"]), cfg.auth_secret_key)
        if not hmac.compare_digest(expected_hash, str(otp_row["otp_hash"])):
            new_attempts = self.auth_repo.increment_otp_attempts(otp_id)
            remaining = max(0, max_attempts - new_attempts)
            self.auth_repo.log_activity(
                action="otp_failed",
                status="FAILED",
                user_id=otp_row.get("user_id"),
                email=norm_email,
                details=f"purpose={purpose}, attempts={new_attempts}/{max_attempts}",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            logger.warning(
                "OTP verification failed (incorrect code) | email=%s | purpose=%s | attempts=%d/%d",
                norm_email,
                purpose,
                new_attempts,
                max_attempts,
            )
            if remaining == 0:
                raise AuthError(
                    "Maximum OTP attempts reached. This code is locked — please request a new OTP.",
                    status_code=429,
                    code="otp_attempts_exceeded",
                )
            raise AuthError(
                f"Incorrect verification code. {remaining} attempt(s) remaining.",
                status_code=400,
                code="otp_invalid",
                extra={"attempts_remaining": remaining},
            )

        self.auth_repo.mark_otp_used(otp_id, mark_verified=True)
        self.auth_repo.log_activity(
            action="otp_verified",
            status="SUCCESS",
            user_id=otp_row.get("user_id"),
            email=norm_email,
            details=f"purpose={purpose}",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        logger.info("OTP verified successfully | email=%s | purpose=%s | otp_id=%d", norm_email, purpose, otp_id)
        return otp_row

    def verify_otp_and_complete(
        self,
        email: str,
        purpose: str,
        otp_code: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> Dict[str, Any]:
        if purpose not in {"register", "login", "verify_email", "password_reset"}:
            raise AuthError("Invalid OTP purpose.", status_code=400, code="invalid_purpose")

        norm_email = validate_email_address(email)
        self._verify_otp_challenge(norm_email, purpose, otp_code, ip_address, user_agent)

        user_row = self.auth_repo.get_user_raw_by_email(norm_email)
        if user_row is None:
            raise AuthError("Account not found.", status_code=404, code="user_not_found")
        if not bool(user_row["is_active"]):
            raise AuthError("This account is deactivated.", status_code=403, code="account_disabled")

        if purpose == "password_reset":
            return {"success": True, "ok": True, "verified": True, "email": norm_email, "purpose": purpose}

        if purpose in {"register", "verify_email"}:
            self.auth_repo.set_user_email_verified(int(user_row["id"]))

        raw_token = self._issue_single_device_session(
            user_id=int(user_row["id"]),
            email=norm_email,
            role_name=str(user_row.get("role_name") or "user"),
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.auth_repo.reset_login_success(int(user_row["id"]), ip_address=ip_address)
        self.rate_limiter.clear_login_failures(ip_address, norm_email)
        user = self.auth_repo.get_user_by_id(int(user_row["id"]), include_permissions=True)
        assert user is not None
        self.auth_repo.log_activity(
            action="login_success" if purpose == "login" else "email_verified_login",
            status="SUCCESS",
            user_id=user["id"],
            email=user["email"],
            role_name=user["role"],
            details=f"Authenticated via {purpose} OTP",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {
            "success": True,
            "ok": True,
            "message": "Email verified successfully.",
            "user": user,
            "session_token": raw_token,
        }

    def login_with_password(
        self,
        email: str,
        password: str,
        captcha_token: str = "",
        ip_address: str = "",
        user_agent: str = "",
    ) -> Dict[str, Any]:
        cfg = self.settings
        self.rate_limiter.check_and_record_rate(
            f"login_ip:{ip_address}",
            limit=max(10, cfg.ip_rate_limit_per_minute),
            window_seconds=60,
            error_message="Too many login attempts from your IP. Please wait a minute.",
        )

        norm_email = validate_email_address(email)
        user_row = self.auth_repo.get_user_raw_by_email(norm_email)

        if user_row is not None:
            locked_dt = parse_dt(user_row.get("locked_until"))
            if locked_dt is not None and locked_dt > utc_now():
                retry_secs = int((locked_dt - utc_now()).total_seconds()) + 1
                self.auth_repo.log_activity(
                    action="login_rate_limited",
                    status="BLOCKED",
                    user_id=int(user_row["id"]),
                    email=norm_email,
                    role_name=user_row["role_name"],
                    details=f"Account temporarily locked for {retry_secs}s",
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                raise RateLimitError(
                    f"Too many failed login attempts. Try again in {max(1, retry_secs // 60 + 1)} minute(s).",
                    retry_after_seconds=retry_secs,
                    extra={"captcha_required": True},
                )

        if self.is_login_captcha_required(norm_email, ip_address, user_row=user_row):
            self._require_captcha(captcha_token, ip_address, user_agent, norm_email, "suspicious_login")

        if user_row is None or not verify_password(str(user_row.get("password_hash") or ""), password or ""):
            ip_fails, em_fails = self.rate_limiter.record_login_failure(
                ip_address,
                norm_email,
                window_seconds=cfg.login_rate_limit_window_minutes * 60,
            )
            captcha_now = ip_fails >= cfg.login_captcha_threshold or em_fails >= cfg.login_captcha_threshold
            if user_row is not None:
                res = self.auth_repo.record_failed_login(
                    int(user_row["id"]),
                    max_attempts=cfg.login_rate_limit_attempts,
                    lock_minutes=cfg.login_rate_limit_window_minutes,
                )
                if int(res["failed_login_attempts"]) >= cfg.login_captcha_threshold:
                    captcha_now = True
            self.auth_repo.log_activity(
                action="login_failed",
                status="FAILED",
                user_id=int(user_row["id"]) if user_row else None,
                email=norm_email,
                role_name=user_row["role_name"] if user_row else "",
                details="Invalid email or password",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            raise AuthError(
                "Invalid email address or password.",
                status_code=401,
                code="invalid_credentials",
                extra={"captcha_required": captcha_now},
            )

        if not bool(user_row["is_active"]):
            self.auth_repo.log_activity(
                action="login_blocked_disabled",
                status="BLOCKED",
                user_id=int(user_row["id"]),
                email=norm_email,
                role_name=user_row["role_name"],
                details="Disabled account login attempt",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            raise AuthError("Your account has been deactivated. Contact a Super Admin.", status_code=403, code="account_disabled")

        if not bool(user_row["is_email_verified"]):
            otp_info = self._issue_otp(
                email=norm_email,
                purpose="register",
                user_id=int(user_row["id"]),
                full_name=str(user_row.get("full_name") or ""),
                ip_address=ip_address,
                user_agent=user_agent,
                bypass_cooldown=True,
            )
            raise AuthError(
                "Email address is not verified yet. A new 6-digit OTP has been sent to your email.",
                status_code=403,
                code="email_verification_required",
                extra={"requires_otp": True, "purpose": "register", **otp_info},
            )

        raw_token = self._issue_single_device_session(
            user_id=int(user_row["id"]),
            email=norm_email,
            role_name=str(user_row.get("role_name") or "user"),
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.auth_repo.reset_login_success(int(user_row["id"]), ip_address=ip_address)
        self.rate_limiter.clear_login_failures(ip_address, norm_email)
        user = self.auth_repo.get_user_by_id(int(user_row["id"]), include_permissions=True)
        assert user is not None
        self.auth_repo.log_activity(
            action="login_success",
            status="SUCCESS",
            user_id=user["id"],
            email=user["email"],
            role_name=user["role"],
            details="Authenticated with password",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {
            "success": True,
            "ok": True,
            "message": "Email verified successfully.",
            "user": user,
            "session_token": raw_token,
        }

    def reset_password_with_otp(
        self,
        email: str,
        otp_code: str,
        new_password: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> Dict[str, Any]:
        norm_email = validate_email_address(email)
        validate_password_strength(new_password)
        self._verify_otp_challenge(norm_email, "password_reset", otp_code, ip_address, user_agent)

        user_row = self.auth_repo.get_user_raw_by_email(norm_email)
        if user_row is None:
            raise AuthError("Account not found.", status_code=404, code="user_not_found")

        pw_hash = hash_password(new_password)
        self.auth_repo.update_user_password(int(user_row["id"]), pw_hash)
        self.auth_repo.set_user_email_verified(int(user_row["id"]))
        self.auth_repo.revoke_all_user_sessions(int(user_row["id"]))
        self.rate_limiter.clear_login_failures(ip_address, norm_email)
        self.auth_repo.log_activity(
            action="password_reset",
            status="SUCCESS",
            user_id=int(user_row["id"]),
            email=norm_email,
            role_name=user_row["role_name"],
            details="Password reset completed via Email OTP; existing sessions revoked.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {"ok": True, "message": "Password reset successfully. You can now log in with your new password."}

    def _issue_single_device_session(
        self,
        user_id: int,
        email: str,
        role_name: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> str:
        cfg = self.settings
        raw_token, token_hash = create_session_token(cfg.auth_secret_key)
        session_id, existing = self.auth_repo.create_single_active_session(
            user_id=int(user_id),
            session_token_hash=token_hash,
            ttl_hours=cfg.session_ttl_hours,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        if session_id is None:
            existing_dev = (existing or {}).get("device_type") or "another device"
            self.auth_repo.log_activity(
                action="login_blocked_active_session",
                status="BLOCKED",
                user_id=int(user_id),
                email=email,
                role_name=role_name,
                details=f"Blocked simultaneous login; active session exists on {existing_dev}",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            raise AuthError(
                "Your account is already logged in on another device. Please log out from your existing device before logging in here.",
                status_code=409,
                code="account_already_active",
                extra={"account_already_active": True},
            )
        return raw_token

    def authenticate_token(self, raw_token: str) -> Optional[Dict[str, Any]]:
        if not raw_token:
            return None
        token_hash = hash_session_token(raw_token, self.settings.auth_secret_key)
        return self.auth_repo.get_session_user(token_hash)

    def logout(self, raw_token: str, ip_address: str = "", user_agent: str = "") -> bool:
        if not raw_token:
            return False
        token_hash = hash_session_token(raw_token, self.settings.auth_secret_key)
        user = self.auth_repo.get_session_user(token_hash)
        revoked = self.auth_repo.revoke_session(token_hash)
        if user:
            self.auth_repo.log_activity(
                action="logout",
                status="SUCCESS",
                user_id=user["id"],
                email=user["email"],
                role_name=user["role"],
                details="User logged out",
                ip_address=ip_address,
                user_agent=user_agent,
            )
        return revoked


def provision_super_admin(
    auth_repo: AuthRepository,
    email: str,
    password: str,
    full_name: str = "Platform Super Admin",
) -> Dict[str, Any]:
    """Securely provision or upgrade the initial Super Admin via CLI/setup process."""
    auth_repo.init_auth_schema()
    norm_email = validate_email_address(email)
    validate_password_strength(password)
    clean_name = " ".join((full_name or "Platform Super Admin").strip().split())
    if len(clean_name) < 2:
        raise AuthError("Super Admin full name must be at least 2 characters.", status_code=400)

    pw_hash = hash_password(password)
    existing = auth_repo.get_user_raw_by_email(norm_email)
    if existing is not None:
        if existing["role_name"] == "super_admin":
            auth_repo.update_user_password(int(existing["id"]), pw_hash)
            auth_repo.set_user_email_verified(int(existing["id"]))
            user = auth_repo.admin_update_user_account(
                int(existing["id"]),
                {"full_name": clean_name, "is_active": True},
            )
            action = "super_admin_password_rotated"
        else:
            raise AuthError(
                f"User {norm_email} already exists with role '{existing['role_name']}'. Use a dedicated Super Admin email.",
                status_code=409,
            )
    else:
        user = auth_repo.create_user(
            email=norm_email,
            password_hash=pw_hash,
            full_name=clean_name,
            role_name="super_admin",
            is_email_verified=True,
            is_active=True,
            assigned_scope="all",
            can_manage_users=True,
            plan_name="Enterprise Matrix (Owner)",
            plan_tier="enterprise",
        )
        action = "super_admin_bootstrapped"

    assert user is not None
    auth_repo.log_activity(
        action=action,
        status="SUCCESS",
        user_id=int(user["id"]),
        email=user["email"],
        role_name="super_admin",
        details="Initial Super Admin configured via secure setup process",
    )
    return user
