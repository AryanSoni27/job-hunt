"""Job normalization / deduplication maintenance and duplicate review (M8).

Modes: --report (default; compute only, nothing written), --dry-run (process and
roll back) and --apply (commit batch by batch). Re-running is safe: a second
--apply run changes nothing.

Examples (project root, venv active):
    python scripts/maintain_jobs.py status
    python scripts/maintain_jobs.py normalize                # report
    python scripts/maintain_jobs.py normalize --apply --batch-size 500
    python scripts/maintain_jobs.py dedupe --apply
    python scripts/maintain_jobs.py duplicates --status candidate
    python scripts/maintain_jobs.py resolve <duplicate-id> reject --note "different teams"

Exit codes: 0 ok, 1 failed, 2 bad config.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

import _bootstrap
from _bootstrap import EXIT_FAILED, EXIT_OK
from sqlalchemy import select

from job_engine.database.connection import Database
from job_engine.models import Job, JobDuplicate
from job_engine.models.enums import DuplicateStatus
from job_engine.services import dedupe
from job_engine.services.job_maintenance import JobMaintenanceService


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="job/duplicate/lifecycle counts")
    for name in ("normalize", "dedupe"):
        p = sub.add_parser(name, help=f"{name} stored jobs in bounded batches")
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true")
        mode.add_argument("--dry-run", action="store_true")
        p.add_argument("--batch-size", type=int)
        p.add_argument("--max-batches", type=int)
        p.add_argument("--after", type=uuid.UUID, help="resume after this cursor")
    p_dup = sub.add_parser("duplicates", help="list duplicate pairs")
    p_dup.add_argument("--status", choices=[s.value for s in DuplicateStatus], default="candidate")
    p_dup.add_argument("--limit", type=int, default=50)
    p_res = sub.add_parser("resolve", help="review a duplicate pair")
    p_res.add_argument("duplicate_id", type=uuid.UUID)
    p_res.add_argument("action", choices=["confirm", "reject", "unlink"])
    p_res.add_argument("--note")
    args = parser.parse_args()

    settings = _bootstrap.init(console_level="WARNING")
    db = Database(settings)
    service = JobMaintenanceService(db, settings)
    try:
        if args.command == "status":
            print(json.dumps(service.status(), indent=2, default=str))
            return EXIT_OK
        if args.command in ("normalize", "dedupe"):
            mode = "apply" if args.apply else "dry_run" if args.dry_run else "report"
            runner = service.normalize if args.command == "normalize" else service.dedupe
            report = runner(mode=mode, batch_size=args.batch_size, max_batches=args.max_batches,
                            after=args.after)
            if args.json:
                print(json.dumps(report.as_dict(), indent=2, default=str))
            else:
                print(f"{args.command} [{mode}]: examined={report.examined} changed={report.changed} "
                      f"batches={report.batches} finished={report.finished}"
                      + (f" next_cursor={report.next_cursor}" if report.next_cursor else ""))
                if report.field_changes:
                    print(f"  fields: {report.field_changes}")
                if report.dedupe:
                    print(f"  dedupe: {report.dedupe}")
                for sample in report.samples[:10]:
                    print(f"  - {json.dumps(sample, default=str)[:300]}")
            return EXIT_OK
        with db.session() as session:
            if args.command == "duplicates":
                stmt = (select(JobDuplicate).where(JobDuplicate.status == args.status)
                        .order_by(JobDuplicate.created_at.desc()).limit(args.limit))
                for d in session.scalars(stmt):
                    a, b = session.get(Job, d.job_id), session.get(Job, d.duplicate_of_job_id)
                    print(f"  {d.id} [{d.method.value}/{d.status.value} {d.score}] "
                          f"'{a.title}' ({a.location or '?'}) ~ '{b.title}' ({b.location or '?'})")
                return EXIT_OK
            record = session.get(JobDuplicate, args.duplicate_id)
            if record is None:
                print("FAILED: duplicate record not found", file=sys.stderr)
                return EXIT_FAILED
            try:
                dedupe.resolve(session, record, args.action, args.note)
            except ValueError as exc:
                session.rollback()
                print(f"FAILED: {exc}", file=sys.stderr)
                return EXIT_FAILED
            print(f"{record.id}: {record.status.value}")
            return EXIT_OK
    finally:
        db.dispose()


if __name__ == "__main__":
    sys.exit(main())
