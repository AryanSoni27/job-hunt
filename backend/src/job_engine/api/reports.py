"""Excel reports and email delivery (M11).

Sending happens synchronously inside the request (bounded by the SMTP timeout).
Tests may set ``app.state.report_mailer`` to a fake mailer; nothing else does.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from job_engine.api.dependencies import DbSessionDep, SettingsDep
from job_engine.services import reports as svc

router = APIRouter(prefix="/reports", tags=["reports"])


class GenerateRequest(BaseModel):
    dry_run: bool = False
    send: bool = False  # also email it (subject to the duplicate guard)
    force: bool = False


class SendRequest(BaseModel):
    dry_run: bool = False
    force: bool = False


def _send_dict(res: svc.SendResult) -> dict[str, Any]:
    out: dict[str, Any] = {"status": res.status, "message": res.message, "subject": res.subject,
                           "problems": res.problems}
    if res.status == "preview":
        out |= {"text": res.text, "html": res.html}
    if res.delivery is not None:
        out["delivery"] = svc.delivery_dict(res.delivery)
    return out


def _mailer(request: Request):
    return getattr(request.app.state, "report_mailer", None)


@router.get("")
def list_reports(session: DbSessionDep, limit: Annotated[int, Query(ge=1, le=100)] = 20,
                 offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
    return svc.list_reports(session, limit, offset)


@router.get("/email-status")
def email_status(settings: SettingsDep) -> dict[str, Any]:
    """Whether email is ready to send (masked addresses, never the password)."""
    return svc.email_status(settings)


@router.post("")
def generate_report(body: GenerateRequest, session: DbSessionDep, settings: SettingsDep,
                    request: Request) -> dict[str, Any]:
    gen, sent = (svc.run_digest(session, settings, force=body.force, dry_run=body.dry_run, mailer=_mailer(request))
                 if body.send or body.dry_run else (svc.generate(session, settings), None))
    session.commit()
    out: dict[str, Any] = {}
    if gen is not None:
        out["status"] = gen.status
        out["sheet_rows"] = gen.sheet_rows
        out["error"] = gen.error
        if gen.report is not None:
            out["report"] = svc.report_dict(gen.report)
    if sent is not None:
        out["email"] = _send_dict(sent)
    if gen is not None and gen.status == "failed":
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, out)
    return out


@router.post("/test-email")
def test_email(body: SendRequest, session: DbSessionDep, settings: SettingsDep, request: Request) -> dict[str, Any]:
    res = svc.send_test_email(session, settings, dry_run=body.dry_run, mailer=_mailer(request))
    session.commit()
    return _send_dict(res)


@router.get("/{report_id}")
def get_report(report_id: uuid.UUID, session: DbSessionDep) -> dict[str, Any]:
    report = svc.get_report(session, report_id)
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found")
    return svc.report_dict(report)


@router.get("/{report_id}/download")
def download_report(report_id: uuid.UUID, session: DbSessionDep, settings: SettingsDep) -> FileResponse:
    report = svc.get_report(session, report_id)
    path = svc.report_path(settings, report) if report else None
    if path is None or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report file not found")
    return FileResponse(path, filename=path.name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.post("/{report_id}/send")
def send_report(report_id: uuid.UUID, body: SendRequest, session: DbSessionDep, settings: SettingsDep,
                request: Request) -> dict[str, Any]:
    report = svc.get_report(session, report_id)
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found")
    try:
        res = svc.send_report(session, settings, report, force=body.force, dry_run=body.dry_run,
                              mailer=_mailer(request))
    except svc.ReportError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    session.commit()
    return _send_dict(res)
