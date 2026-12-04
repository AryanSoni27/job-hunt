"""M11 unit tests: workbook safety/formatting, email config, rendering and SMTP (mocked)."""

from __future__ import annotations

import smtplib
from datetime import datetime, timezone
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import openpyxl
import pytest
from pydantic import SecretStr

from job_engine.config.settings import EmailConfig, EmailCredentials, EmailEnvSettings
from job_engine.reporting.email import (
    EmailConfigError,
    EmailSendError,
    SmtpMailer,
    build_message,
    mask_address,
    plan_attachment,
    render_digest,
    validate_config,
)
from job_engine.reporting.excel import (
    EXCEL_CELL_LIMIT,
    Column,
    SheetData,
    cell_value,
    is_web_url,
    safe_text,
    write_workbook,
)

TZ = ZoneInfo("Asia/Kolkata")
APP_PASSWORD = "abcdefghijklmnop"
CREDS = EmailCredentials(username="me@example.com", password=SecretStr(APP_PASSWORD), sender="me@example.com",
                         recipients=("me@example.com", "other@example.org"))


# ------------------------------------------------------------------ excel
@pytest.mark.parametrize("raw", ["=1+1", "+cmd", "-2+3", "@SUM(A1)", "\t=x", "\r=x", "=HYPERLINK(\"http://x\")"])
def test_formula_like_text_is_escaped(raw):
    assert safe_text(raw).startswith("'")


def test_safe_text_keeps_normal_text_and_strips_illegal_characters():
    assert safe_text("Java Developer (m/w/d)") == "Java Developer (m/w/d)"
    assert safe_text("bad\x00\x07char") == "badchar"
    long = safe_text("x" * (EXCEL_CELL_LIMIT + 50))
    assert len(long) == EXCEL_CELL_LIMIT and long.endswith("[truncated]")


def test_cell_value_conversions_never_invent_values():
    assert cell_value(None, "number", TZ) is None
    assert cell_value(None, "text", TZ) is None
    assert cell_value(Decimal("82.5"), "score", TZ) == 82.5
    assert cell_value("n/a", "number", TZ) is None  # wrong type is dropped, not coerced
    utc = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)
    assert cell_value(utc, "datetime", TZ) == datetime(2026, 12, 5, 5, 30)  # local, naive
    assert cell_value(["Java", "Spring"], "text", TZ) == "Java, Spring"
    assert cell_value([], "text", TZ) is None


def test_only_http_urls_are_links():
    assert is_web_url("https://boards.greenhouse.io/acme/jobs/1")
    assert not is_web_url("javascript:alert(1)")
    assert not is_web_url("file:///C:/secret")
    assert not is_web_url("=HYPERLINK(1)")
    assert not is_web_url(None)


def _sheets() -> list[SheetData]:
    cols = (Column("title", "Job title"), Column("score", "Match score", "score"),
            Column("posted", "Posted", "datetime"), Column("url", "Application URL", "url"),
            Column("salary", "Salary min", "number"))
    rows = [
        {"title": "=cmd|' /C calc'!A0", "score": Decimal("82.5"), "posted": datetime(2026, 12, 1, tzinfo=timezone.utc),
         "url": "https://acme.example/apply/1", "salary": None},
        {"title": "Backend Engineer", "score": None, "posted": None, "url": "javascript:alert(1)", "salary": 100000},
    ]
    return [SheetData("Top Matches", cols, rows), SheetData("Applications", cols, [], empty_note="No tracked applications")]


def test_workbook_layout_and_safety(tmp_path: Path):
    path = tmp_path / "r.xlsx"
    counts = write_workbook(path, _sheets(), [("Generated", datetime(2026, 12, 5, 9, 0)), ("Rows", 2)], TZ)
    assert counts == {"Top Matches": 2, "Applications": 0}
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames == ["Summary", "Top Matches"]  # empty sheet omitted
    summary = [r for r in wb["Summary"].iter_rows(values_only=True)]
    assert ("Generated", "2026-12-05 09:00", None) in summary
    assert ("Rows", 2, None) in summary
    assert ("Applications", 0, "No tracked applications (sheet omitted)") in summary

    ws = wb["Top Matches"]
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:E3"
    assert [c.value for c in ws[1]] == ["Job title", "Match score", "Posted", "Application URL", "Salary min"]
    assert ws["A1"].font.bold
    title = ws["A2"]
    assert title.data_type == "s" and title.value == "'=cmd|' /C calc'!A0"  # stored as text, not a formula
    assert ws["B2"].value == 82.5 and ws["B2"].number_format == "0.0"
    assert ws["C2"].value == datetime(2026, 12, 1, 5, 30) and ws["C2"].number_format == "yyyy-mm-dd hh:mm"
    assert ws["D2"].hyperlink.target == "https://acme.example/apply/1"
    assert ws["D3"].hyperlink is None  # javascript: is shown as text only
    assert ws["E2"].value is None and ws["E3"].value == 100000  # missing salary stays empty
    assert ws["B3"].value is None and ws["C3"].value is None
    assert 10 <= ws.column_dimensions["A"].width <= 45
    no_formulas = [c for row in ws.iter_rows() for c in row if c.data_type == "f"]
    assert no_formulas == []


def test_workbook_never_overwrites_and_leaves_no_partial_file(tmp_path: Path):
    path = tmp_path / "r.xlsx"
    write_workbook(path, _sheets(), [], TZ)
    with pytest.raises(FileExistsError):
        write_workbook(path, _sheets(), [], TZ)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["r.xlsx"]


def test_empty_workbook_has_only_summary(tmp_path: Path):
    path = tmp_path / "empty.xlsx"
    write_workbook(path, [SheetData("All Jobs", (Column("t", "Title"),), [], empty_note="No active jobs")], [], TZ)
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames == ["Summary"]
    assert ("All Jobs", 0, "No active jobs (sheet omitted)") in list(wb["Summary"].iter_rows(values_only=True))


# ------------------------------------------------------------------ email config
def test_credentials_from_env_strip_spaces_and_hide_password():
    env = EmailEnvSettings(_env_file=None, smtp_username=" me@example.com ",  # type: ignore[call-arg]
                           smtp_app_password=SecretStr("abcd efgh ijkl mnop"),
                           email_recipients="a@example.com, b@example.com,")
    creds = EmailCredentials.from_env(env)
    assert creds.password.get_secret_value() == APP_PASSWORD
    assert creds.sender == "me@example.com" and creds.recipients == ("a@example.com", "b@example.com")
    assert APP_PASSWORD not in repr(creds) and APP_PASSWORD not in str(creds)


def test_validate_config():
    cfg = EmailConfig()
    assert validate_config(cfg, CREDS) == []
    problems = validate_config(cfg, EmailCredentials())
    assert any("SMTP_USERNAME" in p for p in problems) and any("SMTP_APP_PASSWORD" in p for p in problems)
    assert any("EMAIL_RECIPIENTS" in p for p in problems)
    weak = CREDS.model_copy(update={"password": SecretStr("my normal password")})
    assert any("App Password" in p for p in validate_config(cfg, weak))
    bad_rcpt = CREDS.model_copy(update={"recipients": ("not-an-email",)})
    assert any("invalid" in p for p in validate_config(cfg, bad_rcpt))
    assert any("465" in p for p in validate_config(EmailConfig(security="starttls", smtp_port=465), CREDS))
    assert any("disabled" in p or "enabled" in p for p in validate_config(EmailConfig(enabled=False), CREDS))
    assert all(APP_PASSWORD not in p for p in validate_config(cfg, weak))


def test_mask_address():
    assert mask_address("jane.doe@gmail.com") == "ja***@gmail.com"
    assert mask_address("nonsense") == "***"


# ------------------------------------------------------------------ content
SUMMARY = {
    "new_jobs": 3, "high_matches": 1, "high_match_threshold": 65.0, "active_jobs": 10, "new_jobs_hours": 24,
    "top_matches": [{"title": "<script>alert(1)</script> Dev", "company": "Acme & Co", "location": "Pune, India",
                     "country": "India", "remote_type": "onsite", "score": 82.5, "recommendation": "strong_match",
                     "application_url": "javascript:alert(1)", "source_url": None},
                    {"title": "Java Developer", "company": "Beta", "location": None, "country": None,
                     "remote_type": "remote", "score": 70, "recommendation": "good_match",
                     "application_url": "https://beta.example/apply", "source_url": None}],
    "failures": {"failing_sources": 2, "failed_runs": 1, "examples": [{"company": "Gamma", "error": "HTTP 500"}]},
}


def test_render_digest_counts_and_escaping(tmp_path: Path):
    f = tmp_path / "job_report.xlsx"
    f.write_bytes(b"x" * 2048)
    att = plan_attachment(f, 18)
    subject, text, html = render_digest(SUMMARY, generated_at=datetime(2026, 12, 5, 9, 0, tzinfo=TZ),
                                        report_date="2026-12-05", tz_name="Asia/Kolkata", profile_name="Jane",
                                        attachment=att, subject_prefix="[Job Engine]")
    assert subject == "[Job Engine] 2026-12-05: 3 new jobs, 1 high match"
    assert "2026-12-05 09:00 (Asia/Kolkata)" in text
    assert "New jobs (last 24 h): 3" in text and "High-match jobs (score >= 65): 1" in text
    assert "82.5  <script>alert(1)</script> Dev - Acme & Co (Pune, India)" in text  # plain text is not HTML
    assert "Java Developer - Beta (remote)" in text and "https://beta.example/apply" in text
    assert "2 verified source(s) failed" in text and "Gamma: HTTP 500" in text and "1 discovery run(s)" in text
    assert "Attached: job_report.xlsx" in text
    assert "<script>" not in html and "&lt;script&gt;" in html and "Acme &amp; Co" in html
    assert 'href="https://beta.example/apply"' in html and "javascript:" not in html


def test_render_digest_without_profile_or_matches():
    _, text, html = render_digest({"new_jobs": 0, "high_matches": 0, "high_match_threshold": 65.0},
                                  generated_at=datetime(2026, 12, 5, tzinfo=TZ), report_date="2026-12-05",
                                  tz_name="Asia/Kolkata", profile_name=None, attachment=None, subject_prefix="")
    assert "No active candidate profile" in text and "No active candidate profile" in html
    assert "problems" not in text


def test_attachment_size_limit(tmp_path: Path):
    big = tmp_path / "big.xlsx"
    big.write_bytes(b"x" * (2 * 1024 * 1024))
    att = plan_attachment(big, 1)
    assert att is not None and not att.included and "above the 1 MB" in att.reason
    assert not plan_attachment(tmp_path / "missing.xlsx", 18).included
    assert plan_attachment(None, 18) is None
    msg = build_message(sender="me@example.com", recipients=["a@example.com"], subject="s", text="t",
                        html_body="<p>t</p>", attachment=att)
    assert not list(msg.iter_attachments())
    _, text, _ = render_digest(SUMMARY, generated_at=datetime(2026, 12, 5, tzinfo=TZ), report_date="d",
                               tz_name="UTC", profile_name="J", attachment=att, subject_prefix="")
    assert "Workbook not attached" in text and str(big) in text


def test_build_message_with_attachment(tmp_path: Path):
    f = tmp_path / "job_report_20261205_090000.xlsx"
    f.write_bytes(b"PK\x03\x04data")
    msg = build_message(sender="me@example.com", recipients=["a@example.com", "b@example.com"], subject="Daily",
                        text="hello", html_body="<p>hello</p>", attachment=plan_attachment(f, 18))
    assert msg["To"] == "a@example.com, b@example.com" and msg["Subject"] == "Daily"
    (att,) = list(msg.iter_attachments())
    assert att.get_filename() == f.name
    assert att.get_content_type() == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert att.get_content() == b"PK\x03\x04data"
    assert msg.get_body(("html",)).get_content().strip() == "<p>hello</p>"


# ------------------------------------------------------------------ SMTP (mocked)
class FakeSMTP:
    instances: list[FakeSMTP] = []

    def __init__(self, host, port, timeout=None, fail=None, refused=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.calls: list[str] = []
        self.fail, self.refused = fail, refused or {}
        self.sent: list[EmailMessage] = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append("quit")

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        assert context is not None and context.verify_mode.name == "CERT_REQUIRED"
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(f"login:{user}")
        if self.fail == "auth":
            raise smtplib.SMTPAuthenticationError(535, f"5.7.8 Username and Password not accepted {password}".encode())

    def send_message(self, msg, from_addr=None, to_addrs=None):
        if self.fail == "data":
            raise smtplib.SMTPDataError(552, b"5.3.4 Message size exceeds fixed limit")
        self.calls.append(f"send:{from_addr}->{','.join(to_addrs)}")
        self.sent.append(msg)
        return self.refused


def _mailer(**kw) -> tuple[SmtpMailer, list[FakeSMTP]]:
    FakeSMTP.instances = []
    return SmtpMailer(EmailConfig(), CREDS, smtp_factory=lambda h, p, timeout: FakeSMTP(h, p, timeout, **kw)), \
        FakeSMTP.instances


def _msg() -> EmailMessage:
    return build_message(sender="me@example.com", recipients=CREDS.recipients, subject="s", text="t",
                         html_body=None, attachment=None)


def test_smtp_send_uses_starttls_then_login():
    mailer, inst = _mailer()
    mailer.send(_msg())
    smtp = inst[0]
    assert (smtp.host, smtp.port, smtp.timeout) == ("smtp.gmail.com", 587, 30)
    assert smtp.calls == ["ehlo", "starttls", "ehlo", "login:me@example.com",
                          "send:me@example.com->me@example.com,other@example.org", "quit"]


def test_smtp_auth_failure_never_leaks_the_password():
    mailer, _ = _mailer(fail="auth")
    with pytest.raises(EmailSendError) as exc:
        mailer.send(_msg())
    assert "authentication failed" in str(exc.value) and APP_PASSWORD not in str(exc.value)


def test_smtp_data_error_connection_error_and_refused_recipients():
    mailer, _ = _mailer(fail="data")
    with pytest.raises(EmailSendError, match="rejected the message"):
        mailer.send(_msg())
    refused, _ = _mailer(refused={"other@example.org": (550, b"no such user")})
    with pytest.raises(EmailSendError, match="1 recipient"):
        refused.send(_msg())

    def boom(*a, **k):
        raise ConnectionRefusedError("[WinError 10061] connection refused")

    with pytest.raises(EmailSendError, match="ConnectionRefusedError"):
        SmtpMailer(EmailConfig(), CREDS, smtp_factory=boom).send(_msg())


def test_missing_credentials_fail_before_connecting():
    FakeSMTP.instances = []
    mailer = SmtpMailer(EmailConfig(), EmailCredentials(), smtp_factory=lambda *a, **k: FakeSMTP(*a, **k))
    with pytest.raises(EmailConfigError) as exc:
        mailer.send(_msg())
    assert exc.value.problems and FakeSMTP.instances == []
