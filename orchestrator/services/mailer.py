import asyncio
from email.message import EmailMessage
import html
import logging
import smtplib

from fastapi import HTTPException

from core.config import get_settings

logger = logging.getLogger(__name__)


def _send_smtp_sync(
    host: str,
    port: int,
    user: str,
    password: str,
    from_email: str,
    to_email: str,
    first_name: str,
    otp_code: str,
    ttl_minutes: int,
    purpose: str = "signup",
) -> None:
    """Send verification or password-reset OTP email synchronously over SMTP TLS."""
    is_reset = purpose == "reset"
    subject_label = "Reset your password" if is_reset else "Confirm your email address"
    eyebrow = "DaeMon Studio Password Reset" if is_reset else "DaeMon Studio Verification"
    action_text = (
        "enter the 6-digit password reset code below to set a new password for your DaeMon Studio account."
        if is_reset
        else "enter the 6-digit verification code below to activate your DaeMon Studio account."
    )
    ignore_text = (
        "If you did not request a password reset, you can safely ignore this email."
        if is_reset
        else "If you did not request an account, no action is needed."
    )

    msg = EmailMessage()
    msg["Subject"] = f"DaeMon Studio — Your {'password reset' if is_reset else 'verification'} code is {otp_code}"
    msg["From"] = f"DaeMon Studio <{from_email}>"
    msg["To"] = to_email

    safe_name = (first_name or "there").strip() or "there"
    escaped_name = html.escape(safe_name)
    escaped_otp = html.escape(otp_code)

    msg.set_content(
        f"Hi {safe_name},\n\n"
        f"Your DaeMon Studio {'password reset' if is_reset else 'verification'} code is: {otp_code}\n\n"
        f"This code expires in {ttl_minutes} minutes. {ignore_text}\n"
    )

    msg.add_alternative(
        f"""\
<!DOCTYPE html>
<html>
  <body style="margin:0;padding:24px;background-color:#111110;font-family:Inter,Arial,sans-serif;color:#F4F4F0;">
    <div style="max-width:480px;margin:0 auto;background-color:#181816;border:1px solid #2B2B27;border-radius:14px;padding:28px;">
      <div style="font-size:12px;letter-spacing:0.8px;text-transform:uppercase;color:#F59E0B;font-weight:700;margin-bottom:8px;">
        {eyebrow}
      </div>
      <h2 style="margin:0 0 12px 0;font-size:20px;color:#F4F4F0;">{subject_label}</h2>
      <p style="margin:0 0 20px 0;font-size:14px;line-height:1.5;color:#A1A19A;">
        Hi {escaped_name}, {action_text}
      </p>
      <div style="background-color:#111110;border:1px solid #F59E0B;border-radius:10px;padding:16px;text-align:center;margin-bottom:20px;">
        <span style="font-family:monospace;font-size:30px;font-weight:700;letter-spacing:8px;color:#F59E0B;">{escaped_otp}</span>
      </div>
      <p style="margin:0;font-size:12px;color:#8E8E87;">
        This code expires in {ttl_minutes} minutes. {ignore_text}
      </p>
    </div>
  </body>
</html>
""",
        subtype="html",
    )

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=12) as server:
            server.ehlo()
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=12) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(user, password)
            server.send_message(msg)


async def send_otp_email(
    to_email: str,
    first_name: str,
    otp_code: str,
    purpose: str = "signup",
) -> str:
    """Deliver signup verification or password-reset OTP via configured SMTP or dev console fallback."""
    settings = get_settings()
    host = (settings.smtp_host or "").strip()
    user = (settings.smtp_user or "").strip()
    password = (settings.smtp_password or "").strip()
    from_email = (settings.smtp_from_email or user).strip()
    ttl_minutes = max(1, settings.otp_ttl_seconds // 60)

    if host and user and password and from_email:
        try:
            await asyncio.to_thread(
                _send_smtp_sync,
                host,
                settings.smtp_port,
                user,
                password,
                from_email,
                to_email,
                first_name,
                otp_code,
                ttl_minutes,
                purpose,
            )
            logger.info("Sent %s OTP email to %s via SMTP (%s)", purpose, to_email, host)
            return "smtp"
        except Exception as exc:
            logger.error("Failed to send %s OTP email to %s: %s", purpose, to_email, exc)
            raise HTTPException(
                status_code=503,
                detail="Unable to send verification email right now. Please check SMTP configuration.",
            ) from exc

    if settings.is_production:
        raise HTTPException(
            status_code=503,
            detail="Email OTP delivery is not configured on the server.",
        )

    logger.warning(
        "[MAILER-DEV] SMTP not configured — %s OTP for %s is %s (expires in %dm)",
        purpose.upper(),
        to_email,
        otp_code,
        ttl_minutes,
    )
    return "dev_console"
