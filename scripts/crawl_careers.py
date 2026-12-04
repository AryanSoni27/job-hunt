"""Crawl custom company careers pages (career_page sources without an ATS adapter).

Only active, verified career_page sources of verified companies are crawled, or a
URL you pass explicitly to ``preview`` (never persisted). robots.txt, SSRF checks,
page/depth/size limits and per-host delays always apply; blocked pages are
recorded, never bypassed.

Examples (project root, venv active):
    python scripts/crawl_careers.py sources
    python scripts/crawl_careers.py preview https://example.com/careers
    python scripts/crawl_careers.py run --dry-run
    python scripts/crawl_careers.py run --limit 5
    python scripts/crawl_careers.py rules <source-id> '{"job_link_selector": "a.job"}'

Exit codes: 0 ok, 1 failed, 2 bad config, 3 partial, 4 refused (run active).
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

import _bootstrap
from _bootstrap import EXIT_BUSY, EXIT_FAILED, EXIT_OK, EXIT_PARTIAL
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from job_engine.crawler.extract import validate_rules
from job_engine.database.connection import Database
from job_engine.models import CompanyCareerSource
from job_engine.models.enums import CareerSourceType
from job_engine.services.career_crawl import CareerCrawlService, CrawlNotAllowedError, SourceCrawlReport


def print_source(item: SourceCrawlReport, verbose: bool) -> None:
    print(f"  [{item.status}] {item.company or '-'} {item.url} jobs={item.jobs} "
          f"new={item.inserted} updated={item.updated} pages={item.pages_fetched}"
          f"{f' rendered={item.pages_rendered}' if item.pages_rendered else ''}"
          f"{f' ({item.reason})' if item.reason else ''}")
    if verbose:
        for job in item.sample_jobs:
            print(f"      - {job['title']} | {job['location'] or '?'} | {job['extraction']} | {job['source_url']}")
        for error in item.crawl.get("errors", [])[:5]:
            print(f"      ! {error}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sources", help="list career_page sources and their last crawl status")
    p_prev = sub.add_parser("preview", help="crawl one URL you provide (nothing is stored)")
    p_prev.add_argument("url")
    p_prev.add_argument("--rules", help="JSON object of CSS rules")
    p_run = sub.add_parser("run", help="crawl eligible career_page sources")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--limit", type=int)
    p_run.add_argument("--source", action="append", type=uuid.UUID, help="source id (repeatable)")
    p_run.add_argument("--company", type=uuid.UUID)
    p_rules = sub.add_parser("rules", help="set per-site CSS rules for a source")
    p_rules.add_argument("source_id", type=uuid.UUID)
    p_rules.add_argument("rules", help='JSON object, e.g. {"job_link_selector": "a.job"}; {} clears')
    args = parser.parse_args()

    settings = _bootstrap.init(console_level="WARNING")
    db = Database(settings)
    service = CareerCrawlService(db, settings)
    try:
        if args.command == "sources":
            with db.session() as session:
                stmt = (select(CompanyCareerSource).options(joinedload(CompanyCareerSource.company))
                        .where(CompanyCareerSource.source_type == CareerSourceType.CAREER_PAGE)
                        .order_by(CompanyCareerSource.created_at))
                for s in session.scalars(stmt).unique():
                    print(f"  {s.id} [{s.review_status.value}/{s.company.review_status.value}] "
                          f"{s.company.name}: {s.source_url} last={s.last_crawl_status or '-'}"
                          f"{' rules' if s.crawl_rules else ''}")
            return EXIT_OK
        if args.command == "rules":
            try:
                rules = validate_rules(json.loads(args.rules))
            except (ValueError, AttributeError) as exc:
                print(f"FAILED: {exc}", file=sys.stderr)
                return EXIT_FAILED
            with db.session() as session:
                source = session.get(CompanyCareerSource, args.source_id)
                if source is None or source.source_type != CareerSourceType.CAREER_PAGE:
                    print("FAILED: career_page source not found", file=sys.stderr)
                    return EXIT_FAILED
                source.crawl_rules = rules
            print(f"rules set: {rules}")
            return EXIT_OK
        if args.command == "preview":
            rules = json.loads(args.rules) if args.rules else None
            item = service.preview_url(args.url, rules)
            if args.json:
                print(json.dumps(item.__dict__, indent=2, default=str))
            else:
                print_source(item, verbose=True)
            return EXIT_OK if item.status in ("succeeded", "empty") else EXIT_FAILED
        try:
            report = service.run(source_ids=args.source, company_id=args.company,
                                 dry_run=args.dry_run, limit=args.limit)
        except CrawlNotAllowedError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return EXIT_BUSY
    finally:
        db.dispose()

    if args.json:
        print(json.dumps(report.as_dict(), indent=2, default=str))
    else:
        print(f"{'DRY RUN' if report.dry_run else f'run {report.run_id}'}: {report.status} {report.totals()}")
        for item in report.sources:
            print_source(item, verbose=report.dry_run)
    return {"succeeded": EXIT_OK, "partially_succeeded": EXIT_PARTIAL}.get(report.status, EXIT_FAILED)


if __name__ == "__main__":
    sys.exit(main())
