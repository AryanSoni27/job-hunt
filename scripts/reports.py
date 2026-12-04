"""Excel reports and Gmail digests (M11).

generate     write a timestamped workbook to reports/ (records it in the database)
send         email a report: REPORT_ID or "latest" (an already-sent report needs --force)
digest       generate today's report and email it (skipped if today's digest was sent;
             --force sends another)
test-email   send a short test message to EMAIL_RECIPIENTS
email-status show whether email is configured (addresses masked, never the password)
list         recent reports and their delivery status

--dry-run    generate: count rows only (no file); send/digest/test-email: print the
             email that would be sent, send nothing, record nothing

Examples (project root, venv active):
    python scripts/reports.py generate
    python scripts/reports.py digest --dry-run
    python scripts/reports.py test-email
    python scripts/reports.py send latest --force

Gmail: put SMTP_USERNAME, SMTP_APP_PASSWORD (Google App Password), EMAIL_RECIPIENTS
(and optionally EMAIL_SENDER) in .env. Host/port/TLS are in config/settings.yaml.
Exit codes: 0 ok / skipped, 1 failed, 2 configuration error.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

import _bootstrap
from _bootstrap import EXIT_CONFIG, EXIT_FAILED, EXIT_OK

from job_engine.database.connection import Database
from job_engine.services import reports as svc


def _print_send(res: svc.SendResult, as_json: bool) -> int:
    if as_json:
        out = {"status": res.status, "message": res.message, "subject": res.subject, "problems": res.problems}
        if res.delivery is not None:
            out["delivery"] = svc.delivery_dict(res.delivery)
        print(json.dumps(out, indent=2, default=str))
    else:
        print(f"email [{res.status}]: {res.message}")
        if res.status == "preview":
            print(f"\nSubject: {res.subject}\n\n{res.text}")
        for p in res.problems:
            print(f"  config problem: {p}")
    return EXIT_FAILED if res.status == "failed" else EXIT_OK


def _print_generate(gen: svc.GenerateResult, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"status": gen.status, "sheet_rows": gen.sheet_rows, "error": gen.error,
                          "report": svc.report_dict(gen.report) if gen.report else None}, indent=2, default=str))
    else:
        rows = ", ".join(f"{k}={v}" for k, v in gen.sheet_rows.items())
        print(f"report [{gen.status}]: {rows}")
        if gen.file_path:
            print(f"  file: {gen.file_path}")
        if gen.report is not None:
            print(f"  id:   {gen.report.id}")
        if gen.error:
            print(f"  error: {gen.error}")
    return EXIT_FAILED if gen.status == "failed" else EXIT_OK


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    p_gen = sub.add_parser("generate")
    p_gen.add_argument("--dry-run", action="store_true")
    p_send = sub.add_parser("send")
    p_send.add_argument("report", help='report id or "latest"')
    p_send.add_argument("--force", action="store_true")
    p_send.add_argument("--dry-run", action="store_true")
    p_dig = sub.add_parser("digest")
    p_dig.add_argument("--force", action="store_true")
    p_dig.add_argument("--dry-run", action="store_true")
    p_test = sub.add_parser("test-email")
    p_test.add_argument("--dry-run", action="store_true")
    sub.add_parser("email-status")
    p_list = sub.add_parser("list")
    p_list.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()

    settings = _bootstrap.init(console_level="WARNING")
    if args.command == "email-status":
        status = svc.email_status(settings)
        print(json.dumps(status, indent=2) if args.json else
              f"email configured: {status['configured']} ({status['smtp_host']}:{status['smtp_port']} "
              f"{status['security']}); sender={status['sender']} recipients={status['recipients']}"
              + "".join(f"\n  problem: {p}" for p in status["problems"]))
        return EXIT_OK if status["configured"] else EXIT_CONFIG

    db = Database(settings)
    with db.session() as session:
        if args.command == "generate":
            return _print_generate(svc.generate(session, settings, dry_run=args.dry_run), args.json)
        if args.command == "digest":
            gen, sent = svc.run_digest(session, settings, force=args.force, dry_run=args.dry_run)
            code = _print_generate(gen, args.json) if gen else EXIT_OK
            return max(code, _print_send(sent, args.json)) if sent else code
        if args.command == "test-email":
            return _print_send(svc.send_test_email(session, settings, dry_run=args.dry_run), args.json)
        if args.command == "send":
            if args.report == "latest":
                report = svc.latest_report(session)
            else:
                try:
                    report = svc.get_report(session, uuid.UUID(args.report))
                except ValueError:
                    print('FAILED: report must be an id or "latest"', file=sys.stderr)
                    return EXIT_FAILED
            if report is None:
                print("FAILED: report not found (run: python scripts/reports.py generate)", file=sys.stderr)
                return EXIT_FAILED
            try:
                res = svc.send_report(session, settings, report, force=args.force, dry_run=args.dry_run)
            except svc.ReportError as exc:
                print(f"FAILED: {exc}", file=sys.stderr)
                return EXIT_FAILED
            return _print_send(res, args.json)
        if args.command == "list":
            data = svc.list_reports(session, limit=args.limit)
            if args.json:
                print(json.dumps(data, indent=2, default=str))
            else:
                for r in data["items"]:
                    sent = [d for d in r["deliveries"] if d["status"] == "sent"]
                    failed = [d for d in r["deliveries"] if d["status"] == "failed"]
                    print(f"{r['generated_at']:%Y-%m-%d %H:%M} {r['status']:<9} {r['file_name'] or '-'} "
                          f"sent={len(sent)} failed={len(failed)} id={r['id']}")
                if not data["items"]:
                    print("no reports yet (run: python scripts/reports.py generate)")
            return EXIT_OK
    return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
