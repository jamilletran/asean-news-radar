"""
SPH / Business Times Email OTP Authentication
=============================================
Stateless, Vercel-compatible 6-digit email verification for `@sph.com.sg` users.
- Stores only an HMAC-SHA256 digest of the 6-digit code in Flask's signed session cookie.
- Verifies codes with `hmac.compare_digest` and locks out after 5 wrong attempts.
- Supports Resend API (`RESEND_API_KEY`) or standard SMTP (`SMTP_HOST`, `SMTP_USER`, `SMTP_PASS`).
"""

import hashlib
import hmac
import os
import re
import secrets
import smtplib
import time
from email.message import EmailMessage
from typing import Optional, Tuple

import requests

EMAIL_REGEX = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$")
OTP_TTL_SECONDS = 600  # 10 minutes
OTP_RESEND_COOLDOWN_SECONDS = 45
OTP_MAX_ATTEMPTS = 5


DEFAULT_ALLOWED_EMAILS = {
    "roamwithbee@gmail.com",
    "ranosa.rachel@gmail.com",
}


def get_allowed_domains() -> Tuple[str, ...]:
    raw = os.getenv("ALLOWED_EMAIL_DOMAINS", "sph.com.sg")
    domains = tuple(d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip())
    return domains or ("sph.com.sg",)


def get_allowed_emails() -> set:
    extra = {
        e.strip().lower()
        for e in os.getenv("ALLOWED_EMAILS", "").split(",")
        if e.strip()
    }
    return DEFAULT_ALLOWED_EMAILS | extra


def is_email_authorized(email: str) -> bool:
    cleaned = (email or "").strip().lower()
    if not cleaned or "@" not in cleaned:
        return False
    if cleaned in get_allowed_emails():
        return True
    domain = cleaned.rsplit("@", 1)[-1]
    return domain in get_allowed_domains()


def get_auth_secret() -> str:
    """Return server-side signing secret from env vars without hardcoding secrets."""
    for var in ("AUTH_SECRET_KEY", "FLASK_SECRET_KEY"):
        val = os.getenv(var, "").strip()
        if val:
            return val
    # Deterministic fallback across Vercel cold starts if AUTH_SECRET_KEY isn't set yet
    seed = os.getenv("RESEND_API_KEY") or os.getenv("GEMINI_API_KEY") or os.getenv("GROQ_API_KEY") or "local-dev-secret"
    return hashlib.sha256(f"asean-news-radar-auth:{seed}".encode("utf-8")).hexdigest()


def normalize_and_validate_email(email: str) -> Tuple[Optional[str], Optional[str]]:
    """Validate email syntax and enforce `@sph.com.sg` or approved correspondent emails."""
    cleaned = (email or "").strip().lower()
    if not cleaned or not EMAIL_REGEX.match(cleaned):
        return None, "Please enter a valid corporate email address (e.g. jtran@sph.com.sg)."

    if not is_email_authorized(cleaned):
        allowed_str = ", ".join(f"@{d}" for d in get_allowed_domains())
        return None, f"Access is restricted to Business Times / SPH emails ({allowed_str}) and approved correspondents."
    return cleaned, None


def is_email_configured() -> bool:
    return bool(os.getenv("RESEND_API_KEY", "").strip() or os.getenv("SMTP_HOST", "").strip())


def sign_unsubscribe_token(email: str, slot: str) -> str:
    """Create a deterministic HMAC-SHA256 signature for one-click brief unsubscription."""
    secret = get_auth_secret().encode("utf-8")
    msg = f"unsub:{(email or '').strip().lower()}|{(slot or '').strip()}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def verify_unsubscribe_token(email: str, slot: str, sig: str) -> bool:
    """Verify one-click unsubscribe signature in constant time."""
    if not email or not slot or not sig:
        return False
    expected = sign_unsubscribe_token(email, slot)
    return hmac.compare_digest(expected, str(sig).strip())


def _hash_otp(email: str, code: str, exp: int) -> str:
    secret = get_auth_secret().encode("utf-8")
    msg = f"{email}|{code}|{exp}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def create_otp_challenge(email: str) -> Tuple[str, dict]:
    """Generate a 6-digit OTP and a signed-cookie-safe challenge dict (no plaintext code)."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    now = int(time.time())
    exp = now + OTP_TTL_SECONDS
    challenge = {
        "email": email,
        "code_hmac": _hash_otp(email, code, exp),
        "exp": exp,
        "sent_at": now,
        "attempts": 0,
    }
    return code, challenge


def verify_otp_challenge(challenge: Optional[dict], typed_code: str) -> Tuple[bool, str, Optional[dict]]:
    """
    Verify a 6-digit code in constant time.
    Returns `(ok, message, updated_challenge_or_None)`.
    """
    if not challenge or not isinstance(challenge, dict):
        return False, "No active verification code. Please request a new code.", None

    now = int(time.time())
    if now > int(challenge.get("exp") or 0):
        return False, "Verification code expired. Please request a new code.", None

    attempts = int(challenge.get("attempts") or 0)
    if attempts >= OTP_MAX_ATTEMPTS:
        return False, "Too many incorrect attempts. Please request a new code.", None

    cleaned_code = re.sub(r"\D", "", (typed_code or "").strip())
    if len(cleaned_code) != 6:
        updated = dict(challenge)
        updated["attempts"] = attempts + 1
        remaining = max(0, OTP_MAX_ATTEMPTS - updated["attempts"])
        return False, f"Please enter the 6-digit code ({remaining} attempts left).", updated

    expected_hmac = str(challenge.get("code_hmac") or "")
    actual_hmac = _hash_otp(str(challenge.get("email") or ""), cleaned_code, int(challenge.get("exp") or 0))
    if hmac.compare_digest(expected_hmac, actual_hmac):
        return True, "Verified.", None

    updated = dict(challenge)
    updated["attempts"] = attempts + 1
    remaining = max(0, OTP_MAX_ATTEMPTS - updated["attempts"])
    if remaining <= 0:
        return False, "Too many incorrect attempts. Please request a new code.", None
    return False, f"Incorrect code. {remaining} attempt(s) remaining.", updated


def send_email_message(recipient_email: str, subject: str, text_body: str, html_body: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """Send an email via Resend API or SMTP without duplicating delivery logic."""
    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    if resend_key:
        from_email = os.getenv("RESEND_FROM_EMAIL", "ASEAN News Radar <onboarding@resend.dev>").strip()
        payload = {
            "from": from_email,
            "to": [recipient_email],
            "subject": subject,
            "text": text_body,
        }
        if html_body:
            payload["html"] = html_body
        try:
            resp = requests.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {resend_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=12,
            )
            if 200 <= resp.status_code < 300:
                return True, None
            err_detail = resp.text[:250]
            return False, f"Email service error ({resp.status_code}): {err_detail}"
        except Exception as exc:
            return False, f"Failed to reach Resend email API: {exc}"

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    if smtp_host:
        smtp_port = int(os.getenv("SMTP_PORT", "587") or "587")
        smtp_user = os.getenv("SMTP_USER", "").strip()
        smtp_pass = os.getenv("SMTP_PASS", "").strip()
        smtp_from = os.getenv("SMTP_FROM", smtp_user or "noreply@sph.com.sg").strip()
        try:
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = smtp_from
            msg["To"] = recipient_email
            msg.set_content(text_body)
            if html_body:
                msg.add_alternative(html_body, subtype="html")

            if smtp_port == 465:
                with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=12) as server:
                    if smtp_user and smtp_pass:
                        server.login(smtp_user, smtp_pass)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=12) as server:
                    server.starttls()
                    if smtp_user and smtp_pass:
                        server.login(smtp_user, smtp_pass)
                    server.send_message(msg)
            return True, None
        except Exception as exc:
            return False, f"SMTP send failed: {exc}"

    return (
        False,
        "Email delivery is not configured yet. Set RESEND_API_KEY (or SMTP_HOST/SMTP_USER/SMTP_PASS) in Vercel / .env.",
    )


def send_otp_email(recipient_email: str, code: str) -> Tuple[bool, Optional[str]]:
    """Send the 6-digit verification code via Resend API or SMTP."""
    subject = f"{code} is your ASEAN Cross-Border News Radar sign-in code"
    text_body = (
        f"Your 6-digit verification code for ASEAN Cross-Border News Radar is:\n\n"
        f"    {code}\n\n"
        f"This code expires in 10 minutes. If you did not request this, you can ignore this email."
    )
    html_body = (
        f"<div style='font-family:Arial,sans-serif;max-width:480px;margin:0 auto;padding:20px;'>"
        f"<h2 style='color:#0f2744;margin-bottom:8px;'>ASEAN Cross-Border News Radar</h2>"
        f"<p style='color:#334155;'>Use this 6-digit code to sign in with <strong>{recipient_email}</strong>:</p>"
        f"<div style='font-size:28px;font-weight:bold;letter-spacing:6px;background:#f8fafc;"
        f"border:1px solid #cbd5e1;border-radius:8px;padding:14px 20px;text-align:center;"
        f"color:#0f2744;margin:16px 0;'>{code}</div>"
        f"<p style='color:#64748b;font-size:13px;'>This code expires in 10 minutes.</p>"
        f"</div>"
    )
    return send_email_message(recipient_email, subject, text_body, html_body)
