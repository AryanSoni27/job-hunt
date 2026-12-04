"""Collect jobs from registered ATS career sources.

Examples (project root, venv active):
    python scripts/collect_jobs.py                         # all active ATS sources
    python scripts/collect_jobs.py --provider greenhouse   # one provider
    python scripts/collect_jobs.py --source-id <uuid> --source-id <uuid>
    python scripts/collect_jobs.py --dry-run               # fetch + parse, no DB writes
    python scripts/collect_jobs.py --preview greenhouse:stripe   # ad-hoc board, no DB at all

Exit codes: 0 ok, 1 all sources failed, 2 bad config, 3 partial failure, 4 run already active.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

import _bootstrap
from _bootstrap import EXIT_BUSY, EXIT_FAILED, EXIT_OK, EXIT_PARTIAL

from job_engine.ats import supported_providers
from job_engine.database.connection import Database
from job_engine.http_client import HttpClient
from job_engine.services.collection import CollectionService, RunAlreadyActiveError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-id", action="append", type=uuid.UUID, dest="source_ids")
    parser.add_argument("--provider", choices=supported_providers())
    parser.add_argument("--dry-run", action="store_true", help="fetch and parse only")
    parser.add_argument("--preview", metavar="PROVIDER:BOARD",
                        help="fetch one board that is not registered; no database access")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    args = parser.parse_args()

    settings = _bootstrap.init(console_level="WARNING")
    http = HttpClient(settings.http)
    db = Database(settings)
    service = CollectionService(db, http, settings)
    try:
        if args.preview:
            provider, _, board = args.preview.partition(":")
            item = service.preview(provider.strip().lower(), board.strip())
            print(json.dumps(item.__dict__, indent=2))
            return EXIT_OK if item.status == "ok" else EXIT_FAILED
        try:
            report = service.run(source_ids=args.source_ids, provider=args.provider,
                                 dry_run=args.dry_run)
        except RunAlreadyActiveError as exc:
            print(f"BUSY: {exc}", file=sys.stderr)
            return EXIT_BUSY
    finally:
        http.close()
        db.dispose()

    if args.json:
        print(json.dumps(report.as_dict(), indent=2, default=str))
    else:
        mode = "DRY RUN" if report.dry_run else f"run {report.run_id}"
        print(f"{mode}: {report.status}  totals={report.totals()}")
        for s in report.sources:
            line = (f"  [{s.status}] {s.provider}/{s.board_identifier} ({s.company}): "
                    f"fetched={s.fetched} inserted={s.inserted} updated={s.updated} "
                    f"unchanged={s.unchanged} skipped={s.skipped}")
            print(line + (f"  ERROR {s.error_type}: {s.error}" if s.error else ""))
    return {"succeeded": EXIT_OK, "partially_succeeded": EXIT_PARTIAL}.get(report.status, EXIT_FAILED)


if __name__ == "__main__":
    sys.exit(main())
