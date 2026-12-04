"""Gmail SMTP delivery for report digests (M11).

Plain ``smtplib`` with a Google App Password from the environment: no Gmail API,
no paid provider, no MCP server. STARTTLS (port 587) or implicit TLS (465) with
certificate verification; the connection is never downgraded to plain text.

The app password is a ``SecretStr`` until the moment it is handed to
``SMTP.login`` and is scrubbed from every error message.
"""

from __future__ import annotations

import html
import re
import smtplib
import ssl
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from pathlib import Path
from typing import Any

from job_engine.config.settings import EmailConfig, EmailCredentials
from job_engine.reporting.excel import is_web_url
from job_engine.utils.logger import redact

XLSX_MIME = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
_EMAIL_RE = re.compile(r"^[^@\s<>()]+@[^@\s<>()]+\.[A-Za-z]{2,}$")
_GMAIL_APP_PASSWORD_RE = re.compile(r"^[a-z]{16}$")


class EmailConfigError(Exception):
    """Email is disabled or misconfigured; ``problems`` lists what to fix."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = list(problems)


class EmailSendError(Exception):
    """SMTP delivery failed. The message never contains the password.

    ``transient`` = trying again later may help (timeouts, dropped connections,
    4xx replies); authentication, refused recipients and 5xx are permanent."""

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


def valid_address(value: str) -> bool:
    name, addr = parseaddr(value)
    return bool(addr) and addr == value.strip() and bool(_EMAIL_RE.match(addr))


def validate_config(cfg: EmailConfig, creds: EmailCredentials) -> list[str]:
    """Problems that would make sending fail. Empty list = ready to send."""
    problems: list[str] = []
    if not cfg.enabled:
        problems.append("email.enabled is false in config/settings.yaml")
    if not creds.username:
        problems.append("SMTP_USERNAME is not set in .env")
    elif not valid_address(creds.username):
        problems.append("SMTP_USERNAME is not a valid email address")
    password = creds.password.get_secret_value()
    if not password:
        problems.append("SMTP_APP_PASSWORD is not set in .env")
    elif cfg.smtp_host.lower().endswith("gmail.com") and not _GMAIL_APP_PASSWORD_RE.match(password.lower()):
        problems.append("SMTP_APP_PASSWORD does not look like a 16-letter Google App Password "
                        "(your normal Google password will not work)")
    if creds.sender and not valid_address(creds.sender):
        problems.append("EMAIL_SENDER is not a valid email address")
    if not creds.recipients:
        problems.append("EMAIL_RECIPIENTS is not set in .env")
    bad = [r for r in creds.recipients if not valid_address(r)]
    if bad:
        problems.append(f"EMAIL_RECIPIENTS has {len(bad)} invalid address(es)")
    if cfg.security == "ssl" and cfg.smtp_port == 587:
        problems.append("email.security 'ssl' needs port 465 (587 uses starttls)")
    if cfg.security == "starttls" and cfg.smtp_port == 465:
        problems.append("email.security 'starttls' needs port 587 (465 uses ssl)")
    return problems


def mask_address(value: str) -> str:
    """``jane.doe@gmail.com`` -> ``ja***@gmail.com`` (for status output)."""
    local, _, domain = value.partition("@")
    return f"{local[:2]}***@{domain}" if domain else "***"


# ------------------------------------------------------------------ content
@dataclass
class Attachment:
    path: Path
    size_bytes: int
    included: bool
    reason: str | None = None  # why it was left out


def plan_attachment(path: Path | None, max_mb: float) -> Attachment | None:
    if path is None:
        return None
    if not path.is_file():
        return Attachment(path, 0, False, "the workbook file is missing")
    size = path.stat().st_size
    if size > max_mb * 1024 * 1024:
        return Attachment(path, size, False,
                          f"the workbook is {size / 1_048_576:.1f} MB, above the {max_mb:g} MB attachment limit")
    return Attachment(path, size, True)


def _fmt_score(v: Any) -> str:
    return "–" if v is None else f"{round(float(v), 1):g}"  # 82.5 -> "82.5", 70.0 -> "70"


def _where(m: dict[str, Any]) -> str:
    parts = [m.get("location") or m.get("country")]
    if m.get("remote_type") == "remote":
        parts.append("remote")
    return ", ".join(p for p in parts if p) or "location not stated"


def render_digest(summary: dict[str, Any], *, generated_at: datetime, report_date: str, tz_name: str,
                  profile_name: str | None, attachment: Attachment | None,
                  subject_prefix: str) -> tuple[str, str, str]:
    """Return ``(subject, text, html)`` for the daily digest. Every value from
    collected data is HTML-escaped; only http(s) URLs become links."""
    new = summary.get("new_jobs", 0)
    high = summary.get("high_matches", 0)
    threshold = summary.get("high_match_threshold")
    subject = (f"{subject_prefix} {report_date}: {new} new job{'s' * (new != 1)}, "
               f"{high} high match{'es' * (high != 1)}").strip()
    when = f"{generated_at:%Y-%m-%d %H:%M} ({tz_name})"
    tops: list[dict[str, Any]] = summary.get("top_matches", [])
    failures: dict[str, Any] = summary.get("failures", {})

    counts = [("New jobs (last %s h)" % summary.get("new_jobs_hours", 24), new),
              (f"High-match jobs (score >= {threshold:g})" if threshold is not None else "High-match jobs", high),
              ("Active jobs", summary.get("active_jobs", 0))]
    if not tops:
        no_matches = ("No evaluated matches yet (run: python scripts/match_jobs.py screen, then evaluate)."
                      if profile_name else "No active candidate profile, so there are no matches.")
    problems: list[str] = []
    if failures.get("failing_sources"):
        problems.append(f"{failures['failing_sources']} verified source(s) failed on the last fetch")
        problems += [f"  - {f['company']}: {f['error']}" for f in failures.get("examples", [])]
    if failures.get("failed_runs"):
        problems.append(f"{failures['failed_runs']} discovery run(s) failed in the last 24 h")
    if attachment is None:
        attach_note = None
    elif attachment.included:
        attach_note = f"Attached: {attachment.path.name} ({attachment.size_bytes / 1024:.0f} KB)"
    else:
        attach_note = f"Workbook not attached: {attachment.reason}. It is saved at {attachment.path}"

    # ---- text
    lines = [f"Job report generated {when}"]
    if profile_name:
        lines.append(f"Profile: {profile_name}")
    lines += [""] + [f"{label}: {value}" for label, value in counts] + [""]
    if tops:
        lines.append("Top matches:")
        for m in tops:
            url = m.get("application_url") or m.get("source_url")
            lines.append(f"  {_fmt_score(m.get('score')):>4}  {m.get('title')} - {m.get('company')} ({_where(m)})")
            if url:
                lines.append(f"       {url}")
    else:
        lines.append(no_matches)
    if problems:
        lines += ["", "Source / discovery problems:"] + [f"  {p}" for p in problems]
    if attach_note:
        lines += ["", attach_note]
    text = "\n".join(lines) + "\n"

    # ---- html
    e = html.escape
    td = "<td style='padding:2px 8px'>"
    parts = [f"<p style='color:#555'>Job report generated {e(when)}"
             + (f" for {e(profile_name)}" if profile_name else "") + "</p>",
             "<table style='border-collapse:collapse;font-family:sans-serif;font-size:14px'>",
             *[f"<tr>{td}{e(label)}</td>{td}<b>{value}</b></td></tr>" for label, value in counts], "</table>"]
    if tops:
        rows = []
        for m in tops:
            url = m.get("application_url") or m.get("source_url")
            title = e(str(m.get("title")))
            if is_web_url(url):
                title = f"<a href=\"{e(url)}\">{title}</a>"
            rows.append(f"<tr>{td}<b>{e(_fmt_score(m.get('score')))}</b></td>{td}{title}</td>"
                        f"{td}{e(str(m.get('company')))}</td>{td}{e(_where(m))}</td></tr>")
        parts.append("<h3 style='font-family:sans-serif'>Top matches</h3>"
                     "<table style='border-collapse:collapse;font-family:sans-serif;font-size:14px'>"
                     + "".join(rows) + "</table>")
    else:
        parts.append(f"<p>{e(no_matches)}</p>")
    if problems:
        parts.append("<h3 style='font-family:sans-serif'>Source / discovery problems</h3><pre>"
                     + e("\n".join(problems)) + "</pre>")
    if attach_note:
        parts.append(f"<p style='color:#555'>{e(attach_note)}</p>")
    return subject, text, "<html><body style='font-family:sans-serif'>" + "".join(parts) + "</body></html>"


def build_message(*, sender: str, recipients: Sequence[str], subject: str, text: str, html_body: str | None,
                  attachment: Attachment | None) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender.partition("@")[2] or None)
    msg.set_content(text)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    if attachment and attachment.included:
        msg.add_attachment(attachment.path.read_bytes(), maintype=XLSX_MIME[0], subtype=XLSX_MIME[1],
                           filename=attachment.path.name)
    return msg


# ------------------------------------------------------------------ transport
SmtpFactory = Callable[..., smtplib.SMTP]


class SmtpMailer:
    """Send one message per call. ``smtp_factory`` is injectable for tests."""

    def __init__(self, cfg: EmailConfig, creds: EmailCredentials, smtp_factory: SmtpFactory | None = None) -> None:
        self.cfg = cfg
        self.creds = creds
        self._factory = smtp_factory

    def _scrub(self, text: str) -> str:
        secret = self.creds.password.get_secret_value()
        if secret:
            text = text.replace(secret, "***")
        return redact(text)[:1000]

    def _connect(self) -> smtplib.SMTP:
        context = ssl.create_default_context()
        if self._factory is not None:
            return self._factory(self.cfg.smtp_host, self.cfg.smtp_port, timeout=self.cfg.timeout_seconds)
        if self.cfg.security == "ssl":
            return smtplib.SMTP_SSL(self.cfg.smtp_host, self.cfg.smtp_port, timeout=self.cfg.timeout_seconds,
                                    context=context)
        return smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=self.cfg.timeout_seconds)

    def send(self, msg: EmailMessage) -> None:
        problems = validate_config(self.cfg, self.creds)
        if problems:
            raise EmailConfigError(problems)
        try:
            with self._connect() as smtp:
                smtp.ehlo()
                if self.cfg.security == "starttls":
                    smtp.starttls(context=ssl.create_default_context())
                    smtp.ehlo()
                smtp.login(self.creds.username, self.creds.password.get_secret_value())
                refused = smtp.send_message(msg, from_addr=self.creds.sender or self.creds.username,
                                            to_addrs=list(self.creds.recipients))
        except smtplib.SMTPAuthenticationError as exc:
            raise EmailSendError("SMTP authentication failed: check SMTP_USERNAME and the Google App Password "
                                 f"({self._scrub(_smtp_reason(exc))})") from None
        except smtplib.SMTPRecipientsRefused:
            raise EmailSendError("All recipients were refused by the SMTP server") from None
        except smtplib.SMTPResponseException as exc:
            raise EmailSendError(f"SMTP server rejected the message: {self._scrub(_smtp_reason(exc))}",
                                 transient=400 <= exc.smtp_code < 500) from None
        except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, TimeoutError, ConnectionError) as exc:
            raise EmailSendError(f"SMTP error ({type(exc).__name__}): {self._scrub(str(exc))}",
                                 transient=True) from None
        except (smtplib.SMTPException, OSError) as exc:
            raise EmailSendError(f"SMTP error ({type(exc).__name__}): {self._scrub(str(exc))}") from None
        if refused:
            raise EmailSendError(f"{len(refused)} recipient(s) refused by the SMTP server")


def _smtp_reason(exc: smtplib.SMTPResponseException) -> str:
    err = exc.smtp_error
    text = err.decode("utf-8", "replace") if isinstance(err, bytes) else str(err)
    return f"{exc.smtp_code} {text}".strip()
