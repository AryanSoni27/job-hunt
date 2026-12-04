"""Daily pipeline (M12): discovery -> ATS + career pages -> normalize/dedupe ->
lifecycle -> screening -> Claude matching -> Excel report -> Gmail digest.

Examples (project root, venv active):
    python scripts/run_pipeline.py                     # full run (enabled stages)
    python scripts/run_pipeline.py --dry-run           # plan only: no network, no writes
    python scripts/run_pipeline.py --stages ats,report,email
    python scripts/run_pipeline.py --skip discovery,matching
    python scripts/run_pipeline.py --resume            # rerun failed/partial stages of the last run (+ report, email)
    python scripts/run_pipeline.py --provider greenhouse --source-id <uuid>
    python scripts/run_pipeline.py status              # recent runs

Stages: discovery, search, ats, crawl, normalize, lifecycle, screening, matching, report, email.
Exit codes: 0 succeeded, 1 failed, 2 configuration error, 3 partially succeeded, 4 another run active.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import _bootstrap
from _bootstrap import EXIT_BUSY, EXIT_CONFIG, EXIT_FAILED, EXIT_OK

from job_engine.database.connection import Database
from job_engine.models.enums import StageStatus
from job_engine.pipeline.runner import (
    DailyPipeline,
    PipelineBusyError,
    PipelineOptions,
    recent_runs,
    run_dict,
)

RESUME_ALWAYS = ("report", "email")
PROJECT_ROOT = Path(__file__).resolve().parents[1]
LOG_RETENTION_DAYS = 60


class _Tee:
    """Write to the console (if any) and to a log file."""

    def __init__(self, *streams) -> None:
        self.streams = [s for s in streams if s is not None]

    def write(self, text: str) -> int:
        for s in self.streams:
            s.write(text)
            s.flush()
        return len(text)

    def flush(self) -> None:
        for s in self.streams:
            s.flush()


def _start_log_file(value: str) -> Path:
    """``auto`` -> logs/pipeline/pipeline_<timestamp>.log; old pipeline logs are pruned."""
    log_dir = PROJECT_ROOT / "logs" / "pipeline"
    path = log_dir / f"pipeline_{datetime.now():%Y%m%d_%H%M%S}.log" if value == "auto" else Path(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - LOG_RETENTION_DAYS * 86400
    for old in log_dir.glob("pipeline_*.log") if log_dir.exists() else []:
        if old.stat().st_mtime < cutoff:
            old.unlink(missing_ok=True)
    handle = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives for the process
    sys.stdout = _Tee(sys.__stdout__, handle)
    sys.stderr = _Tee(sys.__stderr__, handle)
    return path


def _csv(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="run", choices=["run", "status"])
    parser.add_argument("--dry-run", action="store_true", help="show the plan; no network, no writes")
    parser.add_argument("--stages", help="comma-separated stages to run (others are skipped)")
    parser.add_argument("--skip", help="comma-separated stages to skip")
    parser.add_argument("--resume", action="store_true", help="rerun failed/partial stages of the latest run")
    parser.add_argument("--provider", action="append", default=[], help="ATS provider filter (repeatable)")
    parser.add_argument("--source-id", action="append", default=[], type=uuid.UUID, help="career source filter")
    parser.add_argument("--max-matching-batches", type=int)
    parser.add_argument("--force-email", action="store_true", help="send even if today's digest was sent")
    parser.add_argument("--scheduled", action="store_true", help="mark the run as started by Task Scheduler")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--log-file", help='also write output to a file ("auto" = logs/pipeline/<timestamp>.log)')
    args = parser.parse_args()

    os.chdir(PROJECT_ROOT)  # Task Scheduler may start us anywhere
    if args.log_file:
        print(f"log file: {_start_log_file(args.log_file)}")
    settings = _bootstrap.init(console_level="INFO")
    db = Database(settings)
    pipeline = DailyPipeline(db, settings)

    if args.command == "status":
        runs = [run_dict(r) for r in recent_runs(db, args.limit)]
        if args.json:
            print(json.dumps(runs, indent=2, default=str))
        for r in runs if not args.json else []:
            print(f"{r['started_at']:%Y-%m-%d %H:%M} {r['status']:<20} {r['trigger']:<9} {r['id']}")
            for s in r["stages"]:
                print(f"    {s['stage']:<10} {s['status']:<9} {s['message'] or s['error'] or ''}"[:160])
        if not runs:
            print("no pipeline runs yet")
        return EXIT_OK

    options = PipelineOptions(stages=_csv(args.stages) or None, skip=_csv(args.skip), providers=args.provider,
                              source_ids=args.source_id, max_matching_batches=args.max_matching_batches,
                              force_email=args.force_email)
    trigger = "scheduled" if args.scheduled else "manual"
    if args.resume:
        last = recent_runs(db, 1)
        if not last:
            print("FAILED: no previous run to resume", file=sys.stderr)
            return EXIT_FAILED
        redo = [s.stage for s in last[0].stages if s.status in (StageStatus.FAILED, StageStatus.PARTIAL,
                                                                 StageStatus.RUNNING)]
        if not redo:
            print(f"Nothing to resume: run {last[0].id} has no failed or partial stages")
            return EXIT_OK
        options.stages = sorted(set(redo) | set(RESUME_ALWAYS), key=list(pipeline.selected(PipelineOptions())).index)
        trigger = "resume"
        print(f"Resuming run {last[0].id}: stages {', '.join(options.stages)}")

    try:
        if args.dry_run:
            plan = pipeline.plan(options)
            if args.json:
                print(json.dumps(plan, indent=2))
            else:
                print("DRY RUN (nothing executed):")
                for p in plan:
                    print(f"  {p['action']:<4} {p['stage']:<10} {p['detail']}")
            return EXIT_OK
        result = pipeline.run(options, trigger=trigger)
    except ValueError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except PipelineBusyError as exc:
        print(f"BUSY: {exc}", file=sys.stderr)
        return EXIT_BUSY

    if args.json:
        print(json.dumps({"run_id": str(result.run_id), "status": result.status.value, "stages": [
            {"stage": r.stage, "status": r.status.value, "attempts": r.attempts, "duration_ms": r.duration_ms,
             "message": r.message, "counts": r.counts} for r in result.stages]}, indent=2, default=str))
    else:
        print(f"\nPipeline run {result.run_id}: {result.status.value.upper()}")
        for r in result.stages:
            dur = f"{r.duration_ms / 1000:.1f}s" if r.duration_ms else ""
            tries = f" (attempts {r.attempts})" if r.attempts > 1 else ""
            print(f"  {r.stage:<10} {r.status.value:<9} {dur:>7}{tries}  {r.message or ''}"[:220])
        if result.exit_code:
            print("\nRecover: fix the cause above, then `python scripts/run_pipeline.py --resume`")
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
