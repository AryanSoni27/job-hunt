"""Company discovery: import company lists, run public directory sources and detect
careers pages / ATS boards. Never collects job listings.

Examples (project root, venv active):
    python scripts/discover_companies.py sources
    python scripts/discover_companies.py import-csv data/companies.csv --dry-run
    python scripts/discover_companies.py import-csv data/companies.csv --mark-verified
    python scripts/discover_companies.py run hiring-without-whiteboards --limit 100 --dry-run
    python scripts/discover_companies.py detect --limit 20
    python scripts/discover_companies.py detect --company-id <uuid> --dry-run

New companies/sources are pending_review unless stated otherwise; only verified
ATS sources of verified companies are used by job collection.

Exit codes: 0 ok, 1 failed, 2 bad config, 3 partial failure.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

import _bootstrap
from _bootstrap import EXIT_FAILED, EXIT_OK, EXIT_PARTIAL

from job_engine.database.connection import Database
from job_engine.discovery import discovery_sources
from job_engine.discovery.csv_import import CsvFormatError
from job_engine.http_client import HttpClient
from job_engine.services.company_discovery import CompanyDiscoveryService, DiscoveryReport


def print_report(report: DiscoveryReport, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report.as_dict(), indent=2, default=str))
        return
    mode = "DRY RUN" if report.dry_run else f"run {report.run_id}"
    print(f"{mode}: {report.run_type} {report.source_name} -> {report.status} counts={report.counts()}")
    if report.error:
        print(f"  ERROR {report.error}")
    for item in report.items[:200]:
        label = item.get("action") or item.get("status")
        extra = item.get("reasons") or item.get("notes") or []
        sources = [f"{s.get('status')}:{s.get('provider') or ''}{'/' if s.get('provider') else ''}"
                   f"{s.get('board_identifier') or s.get('source_url') or s.get('message')}"
                   for s in item.get("sources", [])]
        boards = [f"{b['provider_key']}/{b['board_identifier']}" for b in item.get("boards", [])]
        print(f"  [{label}] {item.get('name')}"
              + (f"  boards={boards}" if boards else "")
              + (f"  page={item['career_page']}" if item.get("career_page") else "")
              + (f"  sources={sources}" if sources else "")
              + (f"  ({'; '.join(map(str, extra[:3]))})" if extra else ""))
    if len(report.items) > 200:
        print(f"  ... {len(report.items) - 200} more (use --json)")
    for row in report.rejected[:20]:
        print(f"  [rejected] {row['reference']}: {row['reason']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sources", help="list public directory sources")
    p_csv = sub.add_parser("import-csv", help="import a company CSV")
    p_csv.add_argument("path", type=Path)
    p_csv.add_argument("--dry-run", action="store_true")
    p_csv.add_argument("--mark-verified", action="store_true",
                       help="you vouch for this list: new companies are verified")
    p_run = sub.add_parser("run", help="run a public directory source")
    p_run.add_argument("source")
    p_run.add_argument("--limit", type=int)
    p_run.add_argument("--dry-run", action="store_true")
    p_det = sub.add_parser("detect", help="detect careers pages / ATS boards")
    p_det.add_argument("--company-id", action="append", type=uuid.UUID, dest="company_ids")
    p_det.add_argument("--limit", type=int)
    p_det.add_argument("--include-with-sources", action="store_true",
                       help="also re-check companies that already have career sources")
    p_det.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.command == "sources":
        for source in discovery_sources():
            print(json.dumps(source.describe()))
        return EXIT_OK

    settings = _bootstrap.init(console_level="WARNING")
    http = HttpClient(settings.http)
    db = Database(settings)
    service = CompanyDiscoveryService(db, http, settings)
    try:
        if args.command == "import-csv":
            try:
                text = args.path.read_text(encoding="utf-8-sig")
                report = service.import_csv(text, filename=args.path.name, dry_run=args.dry_run,
                                            mark_verified=args.mark_verified)
            except (OSError, CsvFormatError, ValueError) as exc:
                print(f"FAILED: {exc}", file=sys.stderr)
                return EXIT_FAILED
        elif args.command == "run":
            if args.source not in {s.key for s in discovery_sources()}:
                print(f"FAILED: unknown source {args.source}", file=sys.stderr)
                return EXIT_FAILED
            report = service.run_directory(args.source, limit=args.limit, dry_run=args.dry_run)
        else:
            report = service.detect_careers(company_ids=args.company_ids, limit=args.limit,
                                            dry_run=args.dry_run,
                                            include_with_sources=args.include_with_sources)
    finally:
        http.close()
        db.dispose()
    print_report(report, args.json)
    return {"succeeded": EXIT_OK, "partially_succeeded": EXIT_PARTIAL}.get(report.status, EXIT_FAILED)


if __name__ == "__main__":
    sys.exit(main())
