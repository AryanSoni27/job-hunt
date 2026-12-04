"""Search-engine discovery: find careers pages / ATS boards via DuckDuckGo
(ddgs library, or the same HTML endpoint via requests where ddgs cannot load).

Results are leads: new companies and sources are stored as pending_review with
provenance; no job records are created. Queries are cached (refresh interval),
paced, and the run stops on any rate limit / CAPTCHA.

Examples (project root, venv active):
    python scripts/search_discovery.py plan                 # no network
    python scripts/search_discovery.py run --dry-run        # <= 3 live queries, no writes
    python scripts/search_discovery.py run --max-queries 5
    python scripts/search_discovery.py results --classification ats_board

Exit codes: 0 ok, 1 failed, 2 bad config, 3 partial, 4 refused (cooldown / run active).
"""

from __future__ import annotations

import argparse
import json
import sys

import _bootstrap
from _bootstrap import EXIT_BUSY, EXIT_FAILED, EXIT_OK, EXIT_PARTIAL
from sqlalchemy import select

from job_engine.database.connection import Database
from job_engine.models import SearchResult
from job_engine.models.enums import SearchResultClass
from job_engine.services.search_discovery import SearchDiscoveryService, SearchNotAllowedError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--provider", help="default: first available enabled provider")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan", help="show generated queries and cache state")
    p_run = sub.add_parser("run", help="run due queries")
    p_run.add_argument("--max-queries", type=int)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--force", action="store_true", help="ignore the refresh interval")
    p_res = sub.add_parser("results", help="list stored results")
    p_res.add_argument("--classification", choices=[c.value for c in SearchResultClass])
    p_res.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()

    settings = _bootstrap.init(console_level="WARNING")
    db = Database(settings)
    service = SearchDiscoveryService(db, settings)
    try:
        if args.command == "plan":
            plan = service.plan_status(args.provider)
            if args.json:
                print(json.dumps(plan, indent=2, default=str))
            else:
                print(f"{plan['provider']}: enabled={plan['enabled']} total={plan['total']} "
                      f"due={plan['due']} blocked_until={plan['blocked_until']}")
                for q in plan["queries"]:
                    print(f"  [{'due' if q['due'] else 'cached'}] ({q['region']}) {q['query']}"
                          + (f"  last={q['last_status']} n={q['last_result_count']}" if q["last_status"] else ""))
            return EXIT_OK
        if args.command == "results":
            with db.session() as session:
                stmt = select(SearchResult).order_by(SearchResult.last_seen_at.desc()).limit(args.limit)
                if args.classification:
                    stmt = stmt.where(SearchResult.classification == args.classification)
                for r in session.scalars(stmt):
                    print(f"  [{r.classification.value}/{r.resolution.value}] {r.canonical_url}  {r.title or ''}")
            return EXIT_OK
        try:
            report = service.run(provider=args.provider, max_queries=args.max_queries,
                                 dry_run=args.dry_run, force=args.force)
        except SearchNotAllowedError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return EXIT_BUSY
    finally:
        db.dispose()

    if args.json:
        print(json.dumps(report.as_dict(), indent=2, default=str))
    else:
        mode = "DRY RUN" if report.dry_run else f"run {report.run_id}"
        counts = {k: dict(v) for k, v in report.counts().items()}
        print(f"{mode}: {report.status} {counts}")
        if report.stopped_reason:
            print(f"  STOPPED: {report.stopped_reason} (blocked_until={report.blocked_until})")
        for q in report.queries:
            print(f"  [{q.status}] {q.query} ({q.region}) results={q.results} new={q.new_results}"
                  + (f" ERROR {q.error}" if q.error else ""))
        for r in report.results[:60]:
            print(f"    - {r['classification']}/{r['resolution']}: {r['url']}")
    return {"succeeded": EXIT_OK, "partially_succeeded": EXIT_PARTIAL}.get(report.status, EXIT_FAILED)


if __name__ == "__main__":
    sys.exit(main())
