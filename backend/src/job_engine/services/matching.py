"""Two-stage candidate/job matching (M9).

``screen``   Stage 1, pure Python. Every active, non-duplicate job gets a
             ``job_match_tasks`` row: ``excluded`` (with reasons) or ``pending``
             (with a rule-based prescore). Unchanged pairs (same job hash, same
             profile hash) are skipped. A stored evaluation with identical inputs
             (job hash, profile hash, model, prompt version) is reused instead of
             asking Claude again.
``evaluate`` Stage 2. Pending tasks, best prescore first, are sent to the Claude
             CLI in batches. Results are validated and stored in
             ``job_match_results``. CLI missing / not logged in / usage limit:
             the run stops, tasks stay pending (with ``next_attempt_at``) and
             are resumed by a later run. Nothing else depends on this stage.

Collection never calls this module, so discovery keeps working without Claude.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, joinedload

from job_engine.config.settings import Settings
from job_engine.database.connection import Database
from job_engine.matching.claude_cli import (
    ClaudeCli,
    ClaudeError,
    ClaudeUnavailable,
    ClaudeUsageLimit,
)
from job_engine.matching.evaluation import (
    OUTPUT_SCHEMA,
    SYSTEM_PROMPT,
    BatchJob,
    CheckedEvaluation,
    build_prompt,
    check_batch,
)
from job_engine.matching.profile import MatchProfile, build_match_profile, job_match_hash
from job_engine.matching.scoring import COMPONENTS, combine
from job_engine.matching.screening import JobFacts, Screening, screen
from job_engine.models import CandidateProfile, Job, JobMatchResult, JobMatchTask
from job_engine.models.enums import JobStatus, MatchTaskStatus
from job_engine.services.candidate_profiles import ProfileNotFoundError, get_profile

logger = logging.getLogger(__name__)


class MatchingBusyError(RuntimeError):
    """An evaluation run is already in progress."""


@dataclass
class ScreenReport:
    profile_id: str
    profile_hash: str
    examined: int = 0
    unchanged: int = 0
    excluded: int = 0
    pending: int = 0
    cached: int = 0  # reused an existing evaluation with identical inputs
    rescreened: int = 0  # job or profile changed since the last screening
    exclusion_rules: dict[str, int] = field(default_factory=dict)
    profile_warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class EvaluateReport:
    profile_id: str
    status: str = "completed"  # completed | nothing_pending | unavailable | usage_limit | stopped
    message: str | None = None
    batches: int = 0
    evaluated: int = 0
    failed_items: int = 0
    gave_up: int = 0  # tasks moved to "failed" after max attempts
    stale: int = 0  # re-screened because the job/profile changed after screening
    remaining_pending: int = 0
    retry_at: datetime | None = None
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _dec(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(round(value, 2)))


class MatchingService:
    def __init__(self, db: Database, settings: Settings, *, cli: ClaudeCli | None = None,
                 now: Callable[[], datetime] = _now) -> None:
        self.db = db
        self.settings = settings
        self.mcfg = settings.matching
        self.ccfg = settings.claude
        self.cli = cli or ClaudeCli(settings.claude)
        self._now = now
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def _profile(self, session: Session, profile_id: uuid.UUID) -> CandidateProfile:
        profile = get_profile(session, profile_id)
        if not profile.is_active:
            raise ProfileNotFoundError(f"candidate profile {profile_id} is inactive")
        return profile

    def _cached_result(self, session: Session, profile_id: uuid.UUID, job_id: uuid.UUID,
                       jhash: str, phash: str) -> JobMatchResult | None:
        return session.scalar(select(JobMatchResult).where(
            JobMatchResult.candidate_profile_id == profile_id, JobMatchResult.job_id == job_id,
            JobMatchResult.job_content_hash == jhash, JobMatchResult.profile_hash == phash,
            JobMatchResult.model_name == self.ccfg.model,
            JobMatchResult.prompt_version == self.ccfg.prompt_version))

    def _make_latest(self, session: Session, result: JobMatchResult) -> None:
        if result.is_latest:
            return
        session.execute(update(JobMatchResult).where(
            JobMatchResult.candidate_profile_id == result.candidate_profile_id,
            JobMatchResult.job_id == result.job_id, JobMatchResult.is_latest,
        ).values(is_latest=False))
        session.flush()
        result.is_latest = True
        session.flush()

    def _apply_screening(self, session: Session, task: JobMatchTask, sc: Screening, jhash: str,
                         phash: str, report: ScreenReport | None) -> None:
        task.job_content_hash, task.profile_hash = jhash, phash
        task.prescore = _dec(sc.prescore)
        task.screening = sc.as_dict()
        task.exclusion_reasons = list(sc.exclusions)
        task.screened_at = self._now()
        task.attempts, task.last_error, task.next_attempt_at = 0, None, None
        if sc.eligible and sc.prescore < self.mcfg.min_prescore_for_ai:
            task.exclusion_reasons = [{"rule": "prescore", "reason":
                                       f"rule-based prescore {sc.prescore:g} is below "
                                       f"{self.mcfg.min_prescore_for_ai:g}"}]
        if task.exclusion_reasons:
            task.status, task.match_result_id = MatchTaskStatus.EXCLUDED, None
            if report is not None:
                report.excluded += 1
                for r in task.exclusion_reasons:
                    report.exclusion_rules[r["rule"]] = report.exclusion_rules.get(r["rule"], 0) + 1
            return
        cached = self._cached_result(session, task.candidate_profile_id, task.job_id, jhash, phash)
        if cached is not None:
            self._make_latest(session, cached)
            task.status, task.match_result_id, task.evaluated_at = (
                MatchTaskStatus.COMPLETED, cached.id, cached.evaluated_at)
            if report is not None:
                report.cached += 1
            return
        task.status, task.match_result_id = MatchTaskStatus.PENDING, None
        if report is not None:
            report.pending += 1

    def _jobs_stmt(self):
        return (select(Job).options(joinedload(Job.company))
                .where(Job.status == JobStatus.ACTIVE, Job.duplicate_of_job_id.is_(None)))

    # ------------------------------------------------------------------ stage 1
    def screen(self, profile_id: uuid.UUID, *, job_ids: list[uuid.UUID] | None = None) -> ScreenReport:
        with self.db.session() as session:
            profile = self._profile(session, profile_id)
            mp = build_match_profile(profile)
        report = ScreenReport(str(profile_id), mp.hash)
        if mp.invalid_locations:
            report.profile_warnings.append(f"ignored unparseable locations: {list(mp.invalid_locations)}")
        if mp.experience_years is None:
            report.profile_warnings.append("total experience not stated: experience is scored as unknown")
        if not mp.skills:
            report.profile_warnings.append("no skills listed")
        after: uuid.UUID | None = None
        while True:
            with self.db.session() as session:
                stmt = self._jobs_stmt().order_by(Job.id).limit(self.mcfg.screen_batch_size)
                if job_ids is not None:
                    stmt = stmt.where(Job.id.in_(job_ids))
                if after is not None:
                    stmt = stmt.where(Job.id > after)
                jobs = session.scalars(stmt).unique().all()
                if not jobs:
                    break
                tasks = {t.job_id: t for t in session.scalars(select(JobMatchTask).options(
                    joinedload(JobMatchTask.match_result)).where(
                    JobMatchTask.candidate_profile_id == profile_id,
                    JobMatchTask.job_id.in_([j.id for j in jobs])))}
                for job in jobs:
                    report.examined += 1
                    self._screen_one(session, job, mp, tasks.get(job.id), report)
                after = jobs[-1].id
        return report

    def _screen_one(self, session: Session, job: Job, mp: MatchProfile, task: JobMatchTask | None,
                    report: ScreenReport | None) -> JobMatchTask:
        company = job.company.name if job.company else None
        jhash = job_match_hash(job, company)
        if task is not None and task.job_content_hash == jhash and task.profile_hash == mp.hash:
            current_ai = (task.status != MatchTaskStatus.COMPLETED or task.match_result is None
                          or (task.match_result.model_name == self.ccfg.model
                              and task.match_result.prompt_version == self.ccfg.prompt_version))
            if current_ai:
                if report is not None:
                    report.unchanged += 1
                return task
        if task is None:
            task = JobMatchTask(candidate_profile_id=mp.id, job_id=job.id)
            session.add(task)
        elif report is not None:
            report.rescreened += 1
        sc = screen(JobFacts.from_job(job, company), mp, self.mcfg)
        self._apply_screening(session, task, sc, jhash, mp.hash, report)
        session.flush()
        return task

    # ------------------------------------------------------------------ stage 2
    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def evaluate(self, profile_id: uuid.UUID, *, max_batches: int | None = None,
                 batch_size: int | None = None) -> EvaluateReport:
        if not self._lock.acquire(blocking=False):
            raise MatchingBusyError("an evaluation run is already in progress")
        try:
            return self._evaluate(profile_id, max_batches or self.ccfg.max_batches_per_run,
                                  batch_size or self.ccfg.batch_size)
        finally:
            self._lock.release()

    def _due(self, now: datetime):
        return (JobMatchTask.status == MatchTaskStatus.PENDING) & (
            JobMatchTask.next_attempt_at.is_(None) | (JobMatchTask.next_attempt_at <= now))

    def _evaluate(self, profile_id: uuid.UUID, max_batches: int, batch_size: int) -> EvaluateReport:
        report = EvaluateReport(str(profile_id))
        with self.db.session() as session:
            mp = build_match_profile(self._profile(session, profile_id))
        if not self.cli.available():
            report.status = "unavailable"
            report.message = ("Claude CLI is not available (disabled or not installed); "
                              "tasks stay pending and are resumed by a later run")
            max_batches = 0
        consecutive_failures = 0
        while report.batches < max_batches:
            now = self._now()
            with self.db.session() as session:
                tasks = session.scalars(
                    select(JobMatchTask).options(joinedload(JobMatchTask.job).joinedload(Job.company))
                    .where(JobMatchTask.candidate_profile_id == profile_id, self._due(now))
                    .order_by(JobMatchTask.prescore.desc().nulls_last(), JobMatchTask.id)
                    .limit(batch_size)).unique().all()
                if not tasks:
                    if report.batches == 0:
                        report.status = "nothing_pending"
                    break
                batch: list[tuple[BatchJob, JobMatchTask]] = []
                for task in tasks:
                    job = task.job
                    company = job.company.name if job.company else None
                    stale = (task.profile_hash != mp.hash or job.status != JobStatus.ACTIVE
                             or job.duplicate_of_job_id is not None
                             or task.job_content_hash != job_match_hash(job, company))
                    if stale:
                        report.stale += 1
                        if job.status == JobStatus.ACTIVE and job.duplicate_of_job_id is None:
                            self._screen_one(session, job, mp, task, None)
                        else:
                            task.status = MatchTaskStatus.EXCLUDED
                            task.exclusion_reasons = [{"rule": "job_inactive",
                                                       "reason": "job is no longer active or is a duplicate"}]
                        if task.status != MatchTaskStatus.PENDING:
                            continue
                    batch.append((BatchJob(f"J{len(batch) + 1}", JobFacts.from_job(job, company)), task))
                if not batch:
                    continue
                report.batches += 1
                outcome = self._run_batch(session, mp, batch, report)
            if outcome == "stop":
                break
            if outcome == "failed":
                consecutive_failures += 1
                if consecutive_failures >= 2:
                    report.status = "stopped"
                    report.message = "two consecutive batches failed; stopping this run"
                    break
            else:
                consecutive_failures = 0
        with self.db.session() as session:
            report.remaining_pending = session.scalar(select(func.count()).select_from(JobMatchTask).where(
                JobMatchTask.candidate_profile_id == profile_id,
                JobMatchTask.status == MatchTaskStatus.PENDING)) or 0
        return report

    def _run_batch(self, session: Session, mp: MatchProfile,
                   batch: list[tuple[BatchJob, JobMatchTask]], report: EvaluateReport) -> str:
        """Evaluate one batch inside ``session``: returns "ok", "failed" or "stop"."""
        jobs = [b for b, _ in batch]
        try:
            response = self.cli.run(build_prompt(mp, jobs, self.ccfg), system_prompt=SYSTEM_PROMPT,
                                    schema=OUTPUT_SCHEMA)
        except ClaudeUnavailable as exc:
            report.status, report.message = "unavailable", str(exc)
            return "stop"
        except ClaudeUsageLimit as exc:
            report.status, report.message, report.retry_at = "usage_limit", str(exc), exc.retry_at
            session.execute(update(JobMatchTask).where(
                JobMatchTask.candidate_profile_id == mp.id,
                JobMatchTask.status == MatchTaskStatus.PENDING,
                JobMatchTask.next_attempt_at.is_(None) | (JobMatchTask.next_attempt_at < exc.retry_at),
            ).values(next_attempt_at=exc.retry_at, last_error=f"usage_limit: {exc}"))
            return "stop"
        except ClaudeError as exc:
            report.errors.append(f"batch {report.batches}: {exc.kind}: {exc}")
            for _, task in batch:
                self._failed(task, f"{exc.kind}: {exc}", report)
            return "failed"
        checked = check_batch(response.data, jobs, mp, self.mcfg)
        for bj, task in batch:
            if bj.key in checked.accepted:
                self._store(session, mp, task, checked.accepted[bj.key], response.model)
                report.evaluated += 1
            else:
                self._failed(task, checked.rejected.get(bj.key, "no evaluation"), report)
        if checked.rejected and not checked.accepted:
            report.errors.append(f"batch {report.batches}: no valid evaluations "
                                 f"({next(iter(checked.rejected.values()))})")
            return "failed"
        return "ok"

    def _failed(self, task: JobMatchTask, error: str, report: EvaluateReport) -> None:
        task.attempts += 1
        task.last_error = error[:2000]
        report.failed_items += 1
        if task.attempts >= self.ccfg.max_attempts:
            task.status, task.next_attempt_at = MatchTaskStatus.FAILED, None
            report.gave_up += 1
        else:
            task.next_attempt_at = self._now() + timedelta(minutes=self.ccfg.retry_delay_minutes)

    def _store(self, session: Session, mp: MatchProfile, task: JobMatchTask,
               checked: CheckedEvaluation, resolved_model: str | None) -> JobMatchResult:
        ev = checked.evaluation
        rules = task.screening.get("components", {})
        scores = {"core_stack": float(ev.core_stack_score), "framework": float(ev.framework_score),
                  "experience": float(ev.experience_score),
                  "location": float(rules["location"]["score"]),
                  "employment_salary": float(rules["employment_salary"]["score"])}
        sr = combine(scores, len(ev.missing_required_skills), self.mcfg)
        details = {
            "components": {c: {"score": scores[c],
                               "source": "rules" if c in ("location", "employment_salary") else "claude",
                               "basis": rules.get(c, {}).get("basis")} for c in COMPONENTS},
            "weights": self.mcfg.weights.model_dump(),
            "weighted_score": sr.weighted, "missing_required_penalty": sr.penalty,
            "prescore": float(task.prescore) if task.prescore is not None else None,
            "required_skills": ev.required_skills, "preferred_skills": ev.preferred_skills,
            "concerns": ev.concerns, "validation_notes": checked.notes,
            "flags": task.screening.get("flags", []),
            "eligibility": task.screening.get("facts", {}).get("eligibility"),
            "sponsorship": task.screening.get("facts", {}).get("sponsorship"),
            "resolved_model": resolved_model,
        }
        existing = self._cached_result(session, task.candidate_profile_id, task.job_id,
                                       task.job_content_hash, task.profile_hash)
        if existing is not None:  # identical inputs evaluated before: keep that one
            self._make_latest(session, existing)
            result = existing
        else:
            session.execute(update(JobMatchResult).where(
                JobMatchResult.candidate_profile_id == task.candidate_profile_id,
                JobMatchResult.job_id == task.job_id, JobMatchResult.is_latest,
            ).values(is_latest=False))
            session.flush()
            result = JobMatchResult(
                candidate_profile_id=task.candidate_profile_id, job_id=task.job_id,
                overall_score=_dec(sr.overall), skill_score=_dec(sr.skill_score),
                experience_score=_dec(scores["experience"]), location_score=_dec(scores["location"]),
                employment_score=_dec(scores["employment_salary"]),
                recommendation=sr.recommendation, explanation=ev.explanation,
                missing_required_skills=ev.missing_required_skills,
                missing_preferred_skills=ev.missing_preferred_skills, matching_details=details,
                job_content_hash=task.job_content_hash, profile_hash=task.profile_hash,
                model_name=self.ccfg.model, prompt_version=self.ccfg.prompt_version,
                is_latest=True, evaluated_at=self._now())
            session.add(result)
            session.flush()
        task.status, task.match_result_id = MatchTaskStatus.COMPLETED, result.id
        task.evaluated_at, task.last_error, task.next_attempt_at = self._now(), None, None
        return result

    # ------------------------------------------------------------------ queries / maintenance
    def status(self, profile_id: uuid.UUID) -> dict[str, Any]:
        now = self._now()
        with self.db.session() as session:
            profile = get_profile(session, profile_id)
            counts = dict(session.execute(select(JobMatchTask.status, func.count()).where(
                JobMatchTask.candidate_profile_id == profile_id).group_by(JobMatchTask.status)).all())
            due = session.scalar(select(func.count()).select_from(JobMatchTask).where(
                JobMatchTask.candidate_profile_id == profile_id, self._due(now))) or 0
            next_at = session.scalar(select(func.min(JobMatchTask.next_attempt_at)).where(
                JobMatchTask.candidate_profile_id == profile_id,
                JobMatchTask.status == MatchTaskStatus.PENDING, JobMatchTask.next_attempt_at > now))
            recs = dict(session.execute(select(JobMatchResult.recommendation, func.count()).where(
                JobMatchResult.candidate_profile_id == profile_id, JobMatchResult.is_latest)
                .group_by(JobMatchResult.recommendation)).all())
            active_jobs = session.scalar(select(func.count()).select_from(Job).where(
                Job.status == JobStatus.ACTIVE, Job.duplicate_of_job_id.is_(None))) or 0
            return {
                "profile_id": str(profile_id), "profile_active": profile.is_active,
                "profile_hash": build_match_profile(profile).hash,
                "active_jobs": active_jobs,
                "tasks": {s.value: counts.get(s, 0) for s in MatchTaskStatus},
                "pending_due_now": due, "next_attempt_at": next_at,
                "latest_results": {r.value: n for r, n in recs.items()},
                "claude": {"enabled": self.ccfg.enabled, "available": self.cli.available(),
                           "model": self.ccfg.model, "prompt_version": self.ccfg.prompt_version},
            }

    def retry_failed(self, profile_id: uuid.UUID) -> int:
        with self.db.session() as session:
            res = session.execute(update(JobMatchTask).where(
                JobMatchTask.candidate_profile_id == profile_id,
                JobMatchTask.status == MatchTaskStatus.FAILED,
            ).values(status=MatchTaskStatus.PENDING, attempts=0, next_attempt_at=None))
            return res.rowcount or 0

    def rescore(self, profile_id: uuid.UUID) -> dict[str, int]:
        """Recompute overall scores/recommendations of the latest results with the current
        weights (no Claude call). Component scores are kept as evaluated."""
        changed = examined = 0
        with self.db.session() as session:
            for r in session.scalars(select(JobMatchResult).where(
                    JobMatchResult.candidate_profile_id == profile_id, JobMatchResult.is_latest)):
                comps = (r.matching_details or {}).get("components", {})
                if not all(c in comps for c in COMPONENTS):
                    continue
                examined += 1
                sr = combine({c: float(comps[c]["score"]) for c in COMPONENTS},
                             len(r.missing_required_skills), self.mcfg)
                if (_dec(sr.overall) != r.overall_score or sr.recommendation != r.recommendation):
                    r.overall_score, r.skill_score = _dec(sr.overall), _dec(sr.skill_score)
                    r.recommendation = sr.recommendation
                    r.matching_details = {**r.matching_details, "weights": self.mcfg.weights.model_dump(),
                                          "weighted_score": sr.weighted,
                                          "missing_required_penalty": sr.penalty}
                    changed += 1
        return {"examined": examined, "changed": changed}


def result_to_dict(r: JobMatchResult, job: Job | None = None) -> dict[str, Any]:
    out = {
        "id": str(r.id), "job_id": str(r.job_id),
        "overall_score": float(r.overall_score), "recommendation": r.recommendation.value,
        "skill_score": _f(r.skill_score), "experience_score": _f(r.experience_score),
        "location_score": _f(r.location_score), "employment_score": _f(r.employment_score),
        "explanation": r.explanation, "missing_required_skills": r.missing_required_skills,
        "missing_preferred_skills": r.missing_preferred_skills, "details": r.matching_details,
        "model_name": r.model_name, "prompt_version": r.prompt_version,
        "job_content_hash": r.job_content_hash, "profile_hash": r.profile_hash,
        "evaluated_at": r.evaluated_at, "is_latest": r.is_latest,
    }
    if job is not None:
        out["job"] = {"title": job.title, "company": job.company.name if job.company else None,
                      "location": job.location, "remote_type": job.remote_type.value,
                      "url": job.application_url or job.source_url, "status": job.status.value}
    return out


def task_to_dict(t: JobMatchTask, job: Job | None = None) -> dict[str, Any]:
    out = {"id": str(t.id), "job_id": str(t.job_id), "status": t.status.value,
           "prescore": _f(t.prescore), "exclusion_reasons": t.exclusion_reasons,
           "flags": t.screening.get("flags", []), "components": t.screening.get("components", {}),
           "facts": t.screening.get("facts", {}), "attempts": t.attempts, "last_error": t.last_error,
           "next_attempt_at": t.next_attempt_at, "screened_at": t.screened_at,
           "evaluated_at": t.evaluated_at,
           "match_result_id": str(t.match_result_id) if t.match_result_id else None}
    if job is not None:
        out["job"] = {"title": job.title, "company": job.company.name if job.company else None,
                      "location": job.location, "url": job.application_url or job.source_url}
    return out


def _f(v: Decimal | None) -> float | None:
    return None if v is None else float(v)


__all__ = ["EvaluateReport", "MatchingBusyError", "MatchingService", "ScreenReport",
           "result_to_dict", "task_to_dict"]
