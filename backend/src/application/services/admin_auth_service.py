"""
Michito Admin Console 2FA Authentication & Session Service (Option A).
Provides:
  - 2-Factor Operator Login: Allowlisted Email + Admin Passphrase + 6-digit single-use SMTP OTP
  - Signed HttpOnly; SameSite=Strict session cookie (8-hour TTL, zero secret in browser storage)
  - DB-backed brute-force lockout (5 failures / 15 min -> 15-min lockout) safe across Cloud Run instances
  - Slack security alerts on brute-force lockouts and Staging/Prod logins
  - Header-only X-Admin-Api-Key fallback for automation/CI scripts (no ?admin_key= URL query leaks)
"""

import os
import json
import hmac
import base64
import hashlib
import secrets
import smtplib
import logging
import uuid
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request, Response

from src.adapters.db.models import AdminOtpChallengeModel, AdminAuthRateLimitModel

logger = logging.getLogger(__name__)

ADMIN_SESSION_COOKIE_NAME = "michito_admin_session"
ADMIN_SESSION_TTL_SECONDS = 8 * 3600  # 8 hours
ADMIN_OTP_TTL_SECONDS = 300  # 5 minutes
ADMIN_OTP_MAX_ATTEMPTS = 3
RATE_LIMIT_WINDOW_MINUTES = 15
RATE_LIMIT_MAX_FAILURES = 5
RATE_LIMIT_LOCKOUT_MINUTES = 15


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_utc_naive() -> datetime:
    """
    Returns naive UTC datetime for SQLAlchemy `Column(DateTime)` (TIMESTAMP WITHOUT TIME ZONE).
    Passing timezone-aware datetimes into PostgreSQL `TIMESTAMP WITHOUT TIME ZONE` causes psycopg
    to convert them to the DB server's local timezone (e.g. America/Bogota UTC-5) before stripping tzinfo.
    Passing naive UTC guarantees identical UTC wall-clock storage on PostgreSQL, Cloud SQL, and SQLite.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _as_utc_naive(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _get_env_name() -> str:
    return (os.environ.get("ENVIRONMENT") or "local").strip().lower()


def _get_signing_secret() -> str:
    secret = (
        os.environ.get("ADMIN_SESSION_SECRET")
        or os.environ.get("STREAM_SECRET_KEY")
        or os.environ.get("ADMIN_API_KEY")
        or ""
    ).strip()
    if not secret and _get_env_name() in ("local", "dev", "test"):
        return "michito-local-dev-admin-session-secret"
    return secret


def _get_allowed_emails() -> List[str]:
    import re as _re
    raw = os.environ.get("ADMIN_ALLOWED_EMAILS", "").strip()
    if not raw:
        return []
    return [e.strip().lower() for e in _re.split(r"[,;\s]+", raw) if e.strip() and "@" in e]


def _is_email_allowlisted(email: str) -> bool:
    clean = (email or "").strip().lower()
    if not clean or "@" not in clean or "." not in clean.split("@", 1)[-1]:
        return False
    allowed = _get_allowed_emails()
    if allowed:
        return clean in allowed
    # In local/dev/test, allow any valid email when ADMIN_ALLOWED_EMAILS is unset
    return _get_env_name() in ("local", "dev", "test") or os.environ.get("TESTING") == "1"


def mask_email(email: str) -> str:
    parts = (email or "").strip().split("@")
    if len(parts) != 2:
        return "***"
    local, domain = parts
    visible = local[:2] if len(local) > 2 else local[:1]
    return f"{visible}***@{domain}"


def get_client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for") or request.headers.get("X-Forwarded-For") or ""
    if xff:
        return xff.split(",")[0].strip()[:64]
    if request.client and request.client.host:
        return (request.client.host)[:64]
    return "unknown"


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(token: str) -> bytes:
    padding = "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode(token + padding)


def _hash_otp(challenge_id: str, code: str) -> str:
    secret = _get_signing_secret().encode("utf-8")
    msg = f"{challenge_id}:{code.strip()}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def sign_admin_session(email: str, ttl_seconds: int = ADMIN_SESSION_TTL_SECONDS) -> Tuple[str, str]:
    """Creates a signed HMAC-SHA256 token containing operator email & expiry."""
    secret = _get_signing_secret()
    if not secret:
        raise RuntimeError("Admin signing secret is not configured.")
    now = _now_utc()
    exp = now + timedelta(seconds=ttl_seconds)
    payload = {
        "email": email.strip().lower(),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "nonce": secrets.token_hex(8),
    }
    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = _b64url_encode(sig)
    return f"{payload_b64}.{sig_b64}", exp.isoformat()


def verify_admin_session_token(token: str) -> Optional[Dict[str, Any]]:
    """Verifies a signed admin session token. Returns decoded payload or None."""
    if not token or "." not in token:
        return None
    secret = _get_signing_secret()
    if not secret:
        return None
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(
            secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256
        ).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        exp_ts = int(payload.get("exp") or 0)
        if exp_ts <= int(_now_utc().timestamp()):
            return None
        email = str(payload.get("email") or "").strip().lower()
        if not email or not _is_email_allowlisted(email):
            return None
        return payload
    except Exception:
        return None


def set_admin_session_cookie(response: Response, request: Request, token: str) -> None:
    env = _get_env_name()
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").strip().lower()
    is_secure = env in ("staging", "prod", "production") or forwarded_proto == "https"
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE_NAME,
        value=token,
        max_age=ADMIN_SESSION_TTL_SECONDS,
        httponly=True,
        secure=is_secure,
        samesite="strict",
        path="/api/v1/admin",
    )


def clear_admin_session_cookie(response: Response, request: Request) -> None:
    env = _get_env_name()
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").strip().lower()
    is_secure = env in ("staging", "prod", "production") or forwarded_proto == "https"
    response.delete_cookie(
        key=ADMIN_SESSION_COOKIE_NAME,
        path="/api/v1/admin",
        httponly=True,
        secure=is_secure,
        samesite="strict",
    )


def verify_admin_request(request: Request) -> str:
    """
    Enforces hardened Admin authentication and returns the authenticated operator identity.
    Accepts:
      1. Signed HttpOnly `michito_admin_session` cookie (preferred browser flow) -> returns operator email
      2. `X-Admin-Api-Key` header (CLI/CI/automation scripts) -> returns 'api-key'
    Explicitly rejects URL query-param `?admin_key=` to prevent secret leaks in logs.
    """
    cookie_token = (request.cookies.get(ADMIN_SESSION_COOKIE_NAME) or "").strip()
    if cookie_token:
        payload = verify_admin_session_token(cookie_token)
        if payload and payload.get("email"):
            return str(payload["email"])

    admin_key = os.environ.get("ADMIN_API_KEY", "").strip()
    env = _get_env_name()
    provided_key = (
        request.headers.get("X-Admin-Api-Key")
        or request.headers.get("x-admin-api-key")
        or ""
    ).strip()

    if admin_key:
        if provided_key and hmac.compare_digest(provided_key, admin_key):
            return "api-key"
        raise HTTPException(status_code=401, detail="Invalid or missing admin session or X-Admin-Api-Key")

    if env not in ("local", "dev", "test") and os.environ.get("TESTING") != "1":
        raise HTTPException(status_code=403, detail="ADMIN_API_KEY is not configured on the server.")
    return "local-dev"


def _send_security_slack_alert(title: str, message: str, level: str = "warning", details: Optional[Dict[str, Any]] = None) -> None:
    if os.environ.get("TESTING") == "1":
        return
    try:
        from src.adapters.alerts.webhook_alert_adapter import WebhookAlertAdapter
        WebhookAlertAdapter().send_alert(
            title=title,
            message=message,
            level=level,
            details=details or {},
        )
    except Exception as exc:
        logger.debug(f"[AdminAuth] Slack alert skipped: {exc}")


def _dispatch_otp_email(email: str, code: str, client_ip: str) -> str:
    """
    Sends the 6-digit 2FA OTP via configured AWS/custom SMTP (`notificaciones@michito.app`).
    Falls back to local terminal console logging ONLY in local/dev/test when SMTP is unconfigured.
    """
    smtp_host = os.environ.get("SMTP_HOST", "").strip()
    smtp_port = int(os.environ.get("SMTP_PORT", "587") or 587)
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_password = os.environ.get("SMTP_PASSWORD", "").strip()
    smtp_from = os.environ.get("SMTP_FROM", "Michito Ops <notificaciones@michito.app>").strip()
    smtp_use_tls = os.environ.get("SMTP_USE_TLS", "true").strip().lower() in ("true", "1", "yes")
    env = _get_env_name()
    is_testing = os.environ.get("TESTING") == "1"

    if is_testing or not smtp_host:
        if env in ("staging", "prod", "production") and not is_testing:
            raise HTTPException(
                status_code=503,
                detail="SMTP is not configured for Admin 2FA OTP delivery.",
            )
        print(
            f"\n[AdminAuth][DEV OTP] Email: {email} | Code: {code} | IP: {client_ip} | Expires in 5 minutes\n",
            flush=True,
        )
        logger.info(f"[AdminAuth][DEV OTP] Dispatched local console OTP for {email}")
        return "dev_console"

    env_label = env.upper()
    subject = f"[{env_label}] Código de acceso Michito Ops: {code}"
    text_body = (
        f"Michito Admin Console ({env_label})\n\n"
        f"Tu código de verificación de un solo uso es: {code}\n"
        f"Your one-time verification code is: {code}\n\n"
        f"Expira en 5 minutos / Expires in 5 minutes.\n"
        f"IP solicitante / Request IP: {client_ip}\n"
        f"Si no solicitaste este código, ignora este correo y rota ADMIN_API_KEY."
    )
    html_body = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background:#0a0e17; color:#f8fafc; padding:32px; border-radius:12px; max-width:480px;">
      <div style="font-size:12px; letter-spacing:0.08em; color:#38bdf8; font-weight:700; margin-bottom:8px;">MICHITO OPS CONSOLE • {env_label}</div>
      <h2 style="margin:0 0 12px; font-size:20px;">Código de Verificación / Verification Code</h2>
      <p style="color:#94a3b8; font-size:14px; margin:0 0 20px;">
        Usa este código de un solo uso para completar tu inicio de sesión (expira en 5 minutos):
      </p>
      <div style="background:#111827; border:1px solid rgba(56,189,248,0.35); border-radius:10px; padding:18px; text-align:center; font-family:monospace; font-size:32px; letter-spacing:0.3em; font-weight:700; color:#38bdf8;">
        {code}
      </div>
      <p style="color:#64748b; font-size:12px; margin-top:20px;">
        IP: {client_ip} • Si no solicitaste este código, rota <code>ADMIN_API_KEY</code> inmediatamente.
      </p>
    </div>
    """

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_from
    msg["To"] = email
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
                if smtp_user and smtp_password:
                    server.login(smtp_user, smtp_password)
                server.send_message(msg, to_addrs=[email])
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                server.ehlo()
                if smtp_use_tls:
                    server.starttls()
                    server.ehlo()
                if smtp_user and smtp_password:
                    server.login(smtp_user, smtp_password)
                server.send_message(msg, to_addrs=[email])
        return "smtp"
    except Exception as exc:
        logger.error(f"[AdminAuth] Failed to dispatch OTP email to {email}: {exc}")
        raise HTTPException(
            status_code=503,
            detail="Unable to deliver 2FA verification email right now.",
        )


class AdminAuthService:
    """Stateless DB-backed 2FA & rate-limiting service for Michito Admin Console."""

    def __init__(self, sql_adapter: Any):
        self.sql_adapter = sql_adapter

    def _check_lockout(self, keys: List[str]) -> None:
        now = _now_utc_naive()
        with self.sql_adapter._get_session() as session:
            for key in keys:
                row = session.get(AdminAuthRateLimitModel, key)
                if row and row.locked_until:
                    locked_until = _as_utc_naive(row.locked_until)
                    if locked_until and locked_until > now:
                        remaining = max(1, int((locked_until - now).total_seconds()))
                        raise HTTPException(
                            status_code=429,
                            detail=f"Too many failed attempts. Try again in {remaining}s.",
                        )

    def _record_failure(self, keys: List[str], email: str, client_ip: str, reason: str) -> None:
        now = _now_utc_naive()
        window_cutoff = now - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)
        triggered_lockout = False
        with self.sql_adapter._get_session() as session:
            for key in keys:
                row = session.get(AdminAuthRateLimitModel, key)
                if not row:
                    row = AdminAuthRateLimitModel(
                        bucket_key=key,
                        failed_count=1,
                        window_started_at=now,
                        locked_until=None,
                        updated_at=now,
                    )
                    session.add(row)
                else:
                    win_start = _as_utc_naive(row.window_started_at) or now
                    if win_start < window_cutoff:
                        row.failed_count = 1
                        row.window_started_at = now
                        row.locked_until = None
                    else:
                        row.failed_count = int(row.failed_count or 0) + 1
                    if row.failed_count >= RATE_LIMIT_MAX_FAILURES:
                        row.locked_until = now + timedelta(minutes=RATE_LIMIT_LOCKOUT_MINUTES)
                        triggered_lockout = True
                    row.updated_at = now
            session.commit()

        if triggered_lockout:
            _send_security_slack_alert(
                title="Admin Console Brute-Force Lockout Triggered",
                message=f"Blocked admin auth attempts for {mask_email(email)} from IP {client_ip} ({reason}).",
                level="critical",
                details={"client_email": mask_email(email), "error": f"IP={client_ip} reason={reason}"},
            )

    def _clear_failures(self, keys: List[str]) -> None:
        with self.sql_adapter._get_session() as session:
            for key in keys:
                row = session.get(AdminAuthRateLimitModel, key)
                if row:
                    session.delete(row)
            session.commit()

    def request_otp(self, email: str, passphrase: str, client_ip: str) -> Dict[str, Any]:
        clean_email = (email or "").strip().lower()
        clean_pass = (passphrase or "").strip()
        rate_keys = [f"ip:{client_ip}"]
        if clean_email:
            rate_keys.append(f"email:{clean_email}")

        self._check_lockout(rate_keys)

        admin_key = os.environ.get("ADMIN_API_KEY", "").strip()
        env = _get_env_name()
        if not admin_key and env not in ("local", "dev", "test") and os.environ.get("TESTING") != "1":
            raise HTTPException(status_code=403, detail="ADMIN_API_KEY is not configured on the server.")

        passphrase_ok = (
            hmac.compare_digest(clean_pass, admin_key)
            if admin_key
            else bool(clean_pass)
        )
        email_ok = _is_email_allowlisted(clean_email)

        if not (email_ok and passphrase_ok):
            self._record_failure(rate_keys, clean_email or "unknown", client_ip, "invalid_credentials")
            raise HTTPException(status_code=401, detail="Invalid credentials or unauthorized operator.")

        code = f"{secrets.randbelow(1_000_000):06d}"
        challenge_id = f"otp_{uuid.uuid4().hex[:20]}"
        now = _now_utc_naive()
        expires_at = now + timedelta(seconds=ADMIN_OTP_TTL_SECONDS)
        otp_hash = _hash_otp(challenge_id, code)

        with self.sql_adapter._get_session() as session:
            # Invalidate any older unconsumed challenges for this email
            old_rows = (
                session.query(AdminOtpChallengeModel)
                .filter(
                    AdminOtpChallengeModel.email == clean_email,
                    AdminOtpChallengeModel.consumed == False,
                )
                .all()
            )
            for old in old_rows:
                old.consumed = True

            challenge = AdminOtpChallengeModel(
                challenge_id=challenge_id,
                email=clean_email,
                otp_hash=otp_hash,
                client_ip=client_ip,
                attempts=0,
                consumed=False,
                expires_at=expires_at,
                created_at=now,
            )
            session.add(challenge)
            session.commit()

        delivery_channel = _dispatch_otp_email(clean_email, code, client_ip)
        return {
            "status": "otp_sent",
            "challenge_id": challenge_id,
            "masked_email": mask_email(clean_email),
            "expires_in_seconds": ADMIN_OTP_TTL_SECONDS,
            "delivery_channel": delivery_channel,
        }

    def verify_otp(
        self,
        challenge_id: str,
        email: str,
        code: str,
        client_ip: str,
    ) -> Tuple[str, str, str]:
        """Verifies a 6-digit OTP and returns (signed_token, operator_email, expires_at_iso)."""
        clean_email = (email or "").strip().lower()
        clean_code = (code or "").strip()
        rate_keys = [f"ip:{client_ip}"]
        if clean_email:
            rate_keys.append(f"email:{clean_email}")

        self._check_lockout(rate_keys)

        now = _now_utc_naive()
        with self.sql_adapter._get_session() as session:
            challenge = session.get(AdminOtpChallengeModel, (challenge_id or "").strip())
            if (
                not challenge
                or challenge.consumed
                or (challenge.email or "").lower() != clean_email
            ):
                self._record_failure(rate_keys, clean_email or "unknown", client_ip, "invalid_challenge")
                raise HTTPException(status_code=401, detail="Invalid or expired verification code.")

            exp_dt = _as_utc_naive(challenge.expires_at)
            if not exp_dt or exp_dt <= now:
                challenge.consumed = True
                session.commit()
                raise HTTPException(status_code=401, detail="Verification code expired. Request a new code.")

            if int(challenge.attempts or 0) >= ADMIN_OTP_MAX_ATTEMPTS:
                challenge.consumed = True
                session.commit()
                raise HTTPException(status_code=401, detail="Too many incorrect code attempts. Request a new code.")

            expected_hash = _hash_otp(challenge.challenge_id, clean_code)
            if not hmac.compare_digest(expected_hash, str(challenge.otp_hash or "")):
                challenge.attempts = int(challenge.attempts or 0) + 1
                if challenge.attempts >= ADMIN_OTP_MAX_ATTEMPTS:
                    challenge.consumed = True
                session.commit()
                self._record_failure(rate_keys, clean_email, client_ip, "wrong_otp")
                raise HTTPException(status_code=401, detail="Invalid verification code.")

            challenge.consumed = True
            session.commit()

        self._clear_failures(rate_keys)
        token, expires_iso = sign_admin_session(clean_email)

        if _get_env_name() in ("staging", "prod", "production"):
            _send_security_slack_alert(
                title="Admin Console 2FA Login Verified",
                message=f"Operator {clean_email} authenticated to Admin Console from IP {client_ip}.",
                level="warning",
                details={"client_email": clean_email, "error": f"IP={client_ip}"},
            )

        return token, clean_email, expires_iso
