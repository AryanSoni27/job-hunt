"""Candidate/job matching (M9).

screen    stage 1, deterministic Python (fast, no Claude)
evaluate  stage 2, Claude Code CLI on your subscription (no API key); stops cleanly
          when the CLI is missing, logged out or at its usage limit; pending tasks
          are resumed by the next run
status / results / excluded / show / retry-failed / rescore

Examples (project root, venv active):
    python scripts/match_jobs.py screen
    python scripts/match_jobs.py evaluate --max-batches 2
    python scripts/match_jobs.py results --min-score 60
    python scripts/match_jobs.py excluded --limit 20
    python scripts/match_jobs.py show <job-id>

--profile <id> selects a profile (default: the only active one).
Exit codes: 0 ok, 1 failed, 3 Claude unavailable / usage limit (tasks stay pending), 4 busy.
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

from job_engine.database.connection import Database
from job_engine.models import Job, JobMatchResult, JobMatchTask
from job_engine.models.enums import MatchTaskStatus
from job_engine.services.candidate_profiles import ProfileNotFoundError, default_profile
from job_engine.services.matching import MatchingBusyError, MatchingService, result_to_dict, task_to_dict


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", type=uuid.UUID)
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("screen")
    p_ev = sub.add_parser("evaluate")
    p_ev.add_argument("--max-batches", type=int)
    p_ev.add_argument("--batch-size", type=int)
    sub.add_parser("status")
    p_res = sub.add_parser("results")
    p_res.add_argument("--min-score", type=float, default=0)
    p_res.add_argument("--limit", type=int, default=25)
    p_exc = sub.add_parser("excluded")
    p_exc.add_argument("--limit", type=int, default=25)
    p_show = sub.add_parser("show")
    p_show.add_argument("job_id", type=uuid.UUID)
    sub.add_parser("retry-failed")
    sub.add_parser("rescore")
    args = parser.parse_args()

    settings = _bootstrap.init(console_level="WARNING")
    db = Database(settings)
    service = MatchingService(db, settings)
    out = (lambda d: print(json.dumps(d, indent=2, default=str)))
    try:
        with db.session() as session:
            profile_id = args.profile or default_profile(session).id
        if args.command == "screen":
            report = service.screen(profile_id)
            if args.json:
                out(report.as_dict())
            else:
                print(f"screened {report.examined} jobs: pending={report.pending} excluded={report.excluded} "
                      f"cached={report.cached} unchanged={report.unchanged} rescreened={report.rescreened}")
                if report.exclusion_rules:
                    print(f"  exclusions by rule: {report.exclusion_rules}")
                for w in report.profile_warnings:
                    print(f"  warning: {w}")
            return EXIT_OK
        if args.command == "evaluate":
            report = service.evaluate(profile_id, max_batches=args.max_batches, batch_size=args.batch_size)
            if args.json:
                out(report.as_dict())
            else:
                print(f"evaluate [{report.status}]: batches={report.batches} evaluated={report.evaluated} "
                      f"failed_items={report.failed_items} gave_up={report.gave_up} "
                      f"remaining_pending={report.remaining_pending}")
                if report.message:
                    print(f"  {report.message}")
                for e in report.errors[:10]:
                    print(f"  error: {e}")
            return EXIT_PARTIAL if report.status in ("unavailable", "usage_limit", "stopped") else EXIT_OK
        if args.command == "status":
            out(service.status(profile_id))
            return EXIT_OK
        if args.command == "retry-failed":
            print(f"requeued {service.retry_failed(profile_id)} failed tasks")
            return EXIT_OK
        if args.command == "rescore":
            out(service.rescore(profile_id))
            return EXIT_OK
        with db.session() as session:
            if args.command == "results":
                rows = session.execute(
                    select(JobMatchResult, Job).join(Job, Job.id == JobMatchResult.job_id)
                    .options(joinedload(Job.company))
                    .where(JobMatchResult.candidate_profile_id == profile_id, JobMatchResult.is_latest,
                           JobMatchResult.overall_score >= args.min_score, Job.status == "active")
                    .order_by(JobMatchResult.overall_score.desc()).limit(args.limit)).unique().all()
                if args.json:
                    out([result_to_dict(r, j) for r, j in rows])
                for r, j in ([] if args.json else rows):
                    print(f"{float(r.overall_score):5.1f} {r.recommendation.value:13} {j.title} @ "
                          f"{j.company.name} ({j.location or '?'})  job={j.id}")
                    if r.missing_required_skills:
                        print(f"      missing required: {', '.join(r.missing_required_skills)}")
                return EXIT_OK
            if args.command == "excluded":
                tasks = session.scalars(
                    select(JobMatchTask).options(joinedload(JobMatchTask.job).joinedload(Job.company))
                    .where(JobMatchTask.candidate_profile_id == profile_id,
                           JobMatchTask.status == MatchTaskStatus.EXCLUDED)
                    .order_by(JobMatchTask.prescore.desc().nulls_last()).limit(args.limit)).unique().all()
                if args.json:
                    out([task_to_dict(t, t.job) for t in tasks])
                for t in ([] if args.json else tasks):
                    reasons = "; ".join(r["reason"] for r in t.exclusion_reasons)
                    print(f"{t.job.title} @ {t.job.company.name}: {reasons}")
                return EXIT_OK
            task = session.scalar(select(JobMatchTask).options(joinedload(JobMatchTask.job).joinedload(Job.company))
                                  .where(JobMatchTask.candidate_profile_id == profile_id,
                                         JobMatchTask.job_id == args.job_id))
            if task is None:
                print("FAILED: job not screened for this profile", file=sys.stderr)
                return EXIT_FAILED
            data = task_to_dict(task, task.job)
            if task.match_result_id:
                data["evaluation"] = result_to_dict(session.get(JobMatchResult, task.match_result_id))
            out(data)
            return EXIT_OK
    except ProfileNotFoundError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except MatchingBusyError as exc:
        print(f"BUSY: {exc}", file=sys.stderr)
        return EXIT_BUSY
    finally:
        db.dispose()


if __name__ == "__main__":
    sys.exit(main())
