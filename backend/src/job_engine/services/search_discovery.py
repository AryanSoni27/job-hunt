"""Search-engine discovery runs (M6).

Flow: generated query plan -> due queries (refresh policy + cooldowns) ->
provider search (paced, stop on block) -> canonicalize + de-duplicate ->
classify -> resolve against the company registry (new records pending_review,
with provenance) -> store results as leads. No job records are created.
"""

from __future__ import annotations

import logging
import random
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from job_engine.config.settings import Settings
from job_engine.database.connection import Database
from job_engine.discovery.base import CompanyCandidate
from job_engine.models import (
    Company,
    CompanyCareerSource,
    JobDiscoveryRun,
    SearchQuery,
    SearchResult,
)
from job_engine.models.enums import (
    DiscoveryRunType,
    DiscoverySource,
    ExecutionStatus,
    ReviewStatus,
    RunStatus,
    SearchQueryStatus,
    SearchResolution,
    SearchResultClass,
)
from job_engine.search.classify import Classification, classify_url, company_name_from_title
from job_engine.search.providers import (
    RawSearchResult,
    SearchBlockedError,
    SearchProvider,
    SearchUnavailableError,
    build_providers,
)
from job_engine.search.queries import QueryPlan, generate_queries
from job_engine.services.company_registry import add_career_source, provider_id, upsert_candidate
from job_engine.services.execution_log import record_execution
from job_engine.utils.urls import canonical_url, company_domain

logger = logging.getLogger(__name__)
COMPONENT = "search_discovery"


class SearchNotAllowedError(Exception):
    """Provider disabled/unknown or cooling down after a block."""


@dataclass
class QueryReport:
    query: str
    region: str
    status: str
    results: int = 0
    new_results: int = 0
    error: str | None = None


@dataclass
class SearchReport:
    provider: str
    dry_run: bool
    run_id: str | None = None
    status: str = "running"
    queries: list[QueryReport] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)
    stopped_reason: str | None = None
    blocked_until: str | None = None

    def counts(self) -> dict[str, Any]:
        return {
            "queries": Counter(q.status for q in self.queries),
            "classification": Counter(r["classification"] for r in self.results),
            "resolution": Counter(r["resolution"] for r in self.results),
        }

    def as_dict(self, max_results: int = 300) -> dict[str, Any]:
        data = asdict(self)
        data["results"] = data["results"][:max_results]
        data["counts"] = {k: dict(v) for k, v in self.counts().items()}
        return data


def _now() -> datetime:
    return datetime.now(timezone.utc)


class SearchDiscoveryService:
    def __init__(self, db: Database, settings: Settings, *,
                 providers: dict[str, SearchProvider] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], datetime] = _now,
                 jitter: Callable[[], float] = random.random) -> None:
        self.db = db
        self.config = settings.search
        self.providers = providers if providers is not None else build_providers(
            self.config.enabled_providers, timeout=self.config.timeout_seconds, http=settings.http)
        self.sleep, self.clock, self.jitter = sleep, clock, jitter

    # ------------------------------------------------------------ planning ---
    def query_plan(self) -> list[QueryPlan]:
        return generate_queries(self.config)

    def sync_queries(self, session: Session, provider: str) -> None:
        """Store the generated plan; queries dropped from the plan are deactivated."""
        plan = {(p.text, p.region): p for p in self.query_plan()}
        existing = {(q.query_text, q.region): q for q in session.scalars(
            select(SearchQuery).where(SearchQuery.provider == provider))}
        for key, plan_item in plan.items():
            row = existing.get(key)
            tags = {**plan_item.tags, "priority": plan_item.priority}
            if row is None:
                session.add(SearchQuery(provider=provider, query_text=plan_item.text,
                                        region=plan_item.region, tags=tags, is_active=True))
            else:
                row.is_active, row.tags = True, tags
        for key, row in existing.items():
            if key not in plan:
                row.is_active = False
        session.flush()

    def due_queries(self, session: Session, provider: str, *, limit: int,
                    force: bool = False) -> list[SearchQuery]:
        now = self.clock()
        refresh_before = now - timedelta(hours=self.config.refresh_after_hours)
        stmt = select(SearchQuery).where(SearchQuery.provider == provider,
                                         SearchQuery.is_active.is_(True),
                                         or_(SearchQuery.next_allowed_at.is_(None),
                                             SearchQuery.next_allowed_at <= now))
        if not force:  # cached results are reused until the refresh interval passes
            stmt = stmt.where(or_(SearchQuery.last_succeeded_at.is_(None),
                                  SearchQuery.last_succeeded_at <= refresh_before))
        rows = list(session.scalars(stmt))
        rows.sort(key=lambda q: (q.last_run_at is not None, q.last_run_at or now,
                                 int((q.tags or {}).get("priority", 9999))))
        return rows[:limit]

    def blocked_until(self, session: Session, provider: str) -> datetime | None:
        runs = session.scalars(select(JobDiscoveryRun)
                               .where(JobDiscoveryRun.run_type == DiscoveryRunType.SEARCH_DISCOVERY)
                               .order_by(JobDiscoveryRun.started_at.desc()).limit(20))
        now = self.clock()
        for run in runs:
            meta = run.run_metadata or {}
            if meta.get("provider") == provider and meta.get("blocked_until"):
                until = datetime.fromisoformat(meta["blocked_until"])
                return until if until > now else None
        return None

    def active_run(self, session: Session) -> JobDiscoveryRun | None:
        cutoff = self.clock() - timedelta(hours=2)
        return session.scalar(select(JobDiscoveryRun).where(
            JobDiscoveryRun.run_type == DiscoveryRunType.SEARCH_DISCOVERY,
            JobDiscoveryRun.status == RunStatus.RUNNING,
            JobDiscoveryRun.started_at > cutoff).limit(1))

    def plan_status(self, provider: str | None = None) -> dict[str, Any]:
        """Read-only view of the plan and cache state (no network, no writes)."""
        provider = provider or self.default_provider() or "none"
        with self.db.session() as session:
            stored = {(q.query_text, q.region): q for q in session.scalars(
                select(SearchQuery).where(SearchQuery.provider == provider))}
            blocked = self.blocked_until(session, provider)
            now = self.clock()
            refresh = timedelta(hours=self.config.refresh_after_hours)
            items = []
            for plan_item in self.query_plan():
                row = stored.get((plan_item.text, plan_item.region))
                due = row is None or (
                    (row.next_allowed_at is None or row.next_allowed_at <= now)
                    and (row.last_succeeded_at is None or row.last_succeeded_at <= now - refresh))
                items.append({"query": plan_item.text, "region": plan_item.region,
                              "priority": plan_item.priority, "tags": plan_item.tags, "due": due,
                              "last_status": row.last_status.value if row and row.last_status else None,
                              "last_run_at": row.last_run_at if row else None,
                              "last_result_count": row.last_result_count if row else None})
        return {"provider": provider, "enabled": provider in self.providers,
                "available_providers": list(self.providers),
                "blocked_until": blocked, "total": len(items),
                "due": sum(i["due"] for i in items), "queries": items}

    # ---------------------------------------------------------------- run ---
    def default_provider(self) -> str | None:
        """First enabled provider that is available on this machine."""
        return next(iter(self.providers), None)

    def run(self, *, provider: str | None = None, max_queries: int | None = None,
            dry_run: bool = False, force: bool = False) -> SearchReport:
        provider = provider or self.default_provider()
        search = self.providers.get(provider) if provider else None
        if search is None:
            raise SearchNotAllowedError(f"search provider '{provider}' is not enabled/available")
        cap = self.config.max_dry_run_queries if dry_run else self.config.max_queries_per_run
        limit = min(max_queries or cap, cap)
        report = SearchReport(provider=provider, dry_run=dry_run)
        started = datetime.now(timezone.utc)  # wall clock (self.clock drives cache policy)

        session = self.db.session_factory()
        try:
            if not dry_run and self.active_run(session) is not None:
                raise SearchNotAllowedError("another search discovery run is in progress")
            blocked = self.blocked_until(session, provider)
            if blocked is not None:
                raise SearchNotAllowedError(
                    f"{provider} is cooling down after a block until {blocked.isoformat()}")
            run_id = None if dry_run else self._start_run(provider)
            report.run_id = str(run_id) if run_id else None
            self.sync_queries(session, provider)
            queries = self.due_queries(session, provider, limit=limit, force=force)
            if not dry_run:
                session.commit()
            self._execute(session, search, queries, report, run_id)
            if dry_run:
                session.rollback()
        except SearchNotAllowedError:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            report.status, report.stopped_reason = RunStatus.FAILED.value, f"{type(exc).__name__}: {exc}"[:500]
            logger.exception("Search discovery failed")
        finally:
            session.close()

        if report.status == "running":
            statuses = Counter(q.status for q in report.queries)
            ok = statuses["succeeded"] + statuses["empty"]
            problems = statuses["failed"] + statuses["blocked"] + (1 if report.stopped_reason else 0)
            report.status = (RunStatus.SUCCEEDED.value if not problems
                             else RunStatus.PARTIALLY_SUCCEEDED.value if ok
                             else RunStatus.FAILED.value)
        if report.run_id:
            self._finish_run(uuid.UUID(report.run_id), report, started)
        return report

    def _execute(self, session: Session, search: SearchProvider, queries: list[SearchQuery],
                 report: SearchReport, run_id: uuid.UUID | None) -> None:
        failures = empties = 0
        for index, query in enumerate(queries):
            if index:
                self.sleep(self.config.delay_between_queries_seconds
                           + self.jitter() * self.config.delay_jitter_seconds)
            now = self.clock()
            item = QueryReport(query.query_text, query.region, "running")
            report.queries.append(item)
            query.last_run_at, query.run_count = now, (query.run_count or 0) + 1
            try:
                raw = search.search(query.query_text, region=query.region,
                                    max_results=self.config.results_per_query)
            except SearchBlockedError as exc:
                until = now + timedelta(hours=self.config.blocked_cooldown_hours)
                self._mark(query, SearchQueryStatus.BLOCKED, item, str(exc), until)
                report.stopped_reason = f"provider blocked the request: {str(exc)[:200]}"
                report.blocked_until = until.isoformat()
                self._commit(session, report)
                return
            except SearchUnavailableError as exc:
                failures += 1
                self._mark(query, SearchQueryStatus.FAILED, item, str(exc),
                           now + timedelta(hours=self.config.failure_cooldown_hours))
                self._commit(session, report)
                if failures >= self.config.max_consecutive_failures:
                    report.stopped_reason = f"{failures} consecutive provider failures"
                    return
                continue
            failures = 0
            if not raw:
                empties += 1
                self._mark(query, SearchQueryStatus.EMPTY, item, None,
                           now + timedelta(hours=self.config.refresh_after_hours))
                query.last_succeeded_at, query.last_result_count = now, 0
                self._commit(session, report)
                if empties >= self.config.max_consecutive_empty:
                    # A silent block looks like "no results": stop and cool down.
                    until = now + timedelta(hours=self.config.blocked_cooldown_hours)
                    report.stopped_reason = f"{empties} consecutive empty answers (possible block)"
                    report.blocked_until = until.isoformat()
                    return
                continue
            empties = 0
            self._store_results(session, query, raw, item, report, run_id)
            self._mark(query, SearchQueryStatus.SUCCEEDED, item, None,
                       now + timedelta(hours=self.config.refresh_after_hours))
            query.last_succeeded_at, query.last_result_count = now, item.results
            self._commit(session, report)

    @staticmethod
    def _mark(query: SearchQuery, status: SearchQueryStatus, item: QueryReport,
              error: str | None, next_allowed: datetime) -> None:
        query.last_status, query.last_error, query.next_allowed_at = status, error, next_allowed
        item.status, item.error = status.value, (error[:300] if error else None)

    @staticmethod
    def _commit(session: Session, report: SearchReport) -> None:
        if report.dry_run:
            session.flush()
        else:
            session.commit()  # keep progress (and cache state) even if a later query fails

    # ------------------------------------------------------ result handling ---
    def _store_results(self, session: Session, query: SearchQuery, raw: list[RawSearchResult],
                       item: QueryReport, report: SearchReport, run_id: uuid.UUID | None) -> None:
        now = self.clock()
        seen: set[str] = set()
        for result in raw:
            url = canonical_url(result.url)
            if url is None or url in seen:
                continue  # not a public http(s) URL, or duplicate within this answer
            seen.add(url)
            item.results += 1
            existing = session.scalar(select(SearchResult).where(
                SearchResult.search_query_id == query.id, SearchResult.canonical_url == url))
            if existing is not None:  # same query saw it before: refresh only
                existing.last_seen_at, existing.seen_count = now, existing.seen_count + 1
                existing.rank, existing.discovery_run_id = result.rank, run_id
                continue
            item.new_results += 1
            title = (result.title or "").strip()[:500] or None
            snippet = (result.snippet or "").strip()[:2000] or None
            classification = classify_url(url, title, snippet)
            try:
                with session.begin_nested():
                    resolution, company_id, source_id, details = self._resolve(
                        session, url, title, snippet, classification, query, result.rank, run_id)
                    row = SearchResult(
                        search_query_id=query.id, discovery_run_id=run_id, provider=query.provider,
                        rank=result.rank, url=result.url[:2000], canonical_url=url, title=title,
                        snippet=snippet, classification=classification.kind, resolution=resolution,
                        company_id=company_id, career_source_id=source_id,
                        details={"reason": classification.reason, **details},
                        first_seen_at=now, last_seen_at=now)
                    session.add(row)
                    session.flush()
            except SQLAlchemyError as exc:
                logger.warning("Could not store search result %s: %s", url, type(exc).__name__)
                report.results.append({"url": url, "classification": classification.kind.value,
                                       "resolution": "failed", "error": type(exc).__name__})
                continue
            report.results.append({
                "url": url, "title": title, "rank": result.rank, "query": query.query_text,
                "classification": classification.kind.value, "resolution": resolution.value,
                "company_id": str(company_id) if company_id else None,
                "career_source_id": str(source_id) if source_id else None,
                "details": details,
            })

    def _resolve(self, session: Session, url: str, title: str | None, snippet: str | None,
                 classification: Classification, query: SearchQuery, rank: int,
                 run_id: uuid.UUID | None):
        kind, board = classification.kind, classification.board
        if kind in (SearchResultClass.DIRECTORY, SearchResultClass.IRRELEVANT):
            return SearchResolution.IGNORED, None, None, {}

        earlier = session.scalar(select(SearchResult).where(SearchResult.canonical_url == url)
                                 .order_by(SearchResult.first_seen_at).limit(1))
        if earlier is not None:  # resolved once already (another query)
            return (SearchResolution.DUPLICATE, earlier.company_id, earlier.career_source_id,
                    {"first_result_id": str(earlier.id)})

        def candidate(name: str, **values: Any) -> CompanyCandidate:
            return CompanyCandidate(name=name, source_reference=url[:1000], raw_data={
                "query": query.query_text, "rank": rank, "title": title,
                "snippet": (snippet or "")[:500]}, **values)

        def from_outcome(outcome) -> tuple[SearchResolution, Any, Any, dict[str, Any]]:
            company = uuid.UUID(outcome.company_id) if outcome.company_id else None
            created = [s for s in outcome.sources if s.get("status") in ("created", "exists")]
            source = uuid.UUID(created[0]["source_id"]) if created else None
            if outcome.action == "inserted":
                return SearchResolution.NEW_COMPANY, company, source, {"company_name": outcome.name}
            if outcome.action == "matched":
                new = any(s.get("status") == "created" for s in outcome.sources)
                return ((SearchResolution.NEW_SOURCE if new else SearchResolution.MATCHED_COMPANY),
                        company, source, {"company_name": outcome.name})
            return SearchResolution.NEEDS_REVIEW, None, None, {"reasons": outcome.reasons}

        upsert = dict(discovery_source=DiscoverySource.SEARCH_ENGINE,
                      source_name=f"search:{query.provider}", review_status=ReviewStatus.PENDING_REVIEW,
                      run_id=run_id)

        if board is not None:  # ATS board or posting
            details = {"provider": board.provider_key, "board_identifier": board.board_identifier}
            prov = provider_id(session, board.provider_key)
            source = session.scalar(select(CompanyCareerSource).where(
                CompanyCareerSource.ats_provider_id == prov,
                CompanyCareerSource.board_identifier == board.board_identifier)) if prov else None
            if source is not None:
                return SearchResolution.EXISTING_SOURCE, source.company_id, source.id, details
            name = company_name_from_title(title, board.provider_key)
            if name is None:
                return SearchResolution.NEEDS_REVIEW, None, None, {
                    **details, "reason": "company name not stated unambiguously in the title"}
            outcome = upsert_candidate(session, candidate(name, careers_url=board.source_url), **upsert)
            resolution, company, source_id, extra = from_outcome(outcome)
            return resolution, company, source_id, {**details, **extra}

        domain = company_domain(url)
        company = (session.scalar(select(Company).where(Company.website_domain == domain))
                   if domain else None)
        if kind == SearchResultClass.CAREER_PAGE and domain:
            if company is not None:
                result = add_career_source(session, company, url=url, method="search_result",
                                           review_status=ReviewStatus.PENDING_REVIEW,
                                           details={"query": query.query_text, "title": title})
                status_map = {"created": SearchResolution.NEW_SOURCE,
                              "exists": SearchResolution.EXISTING_SOURCE}
                resolution = status_map.get(result.status, SearchResolution.NEEDS_REVIEW)
                source_id = uuid.UUID(result.source_id) if result.source_id and \
                    result.status != "conflict" else None
                return resolution, company.id, source_id, {"source": result.status}
            name = company_name_from_title(title)
            if name is None:
                return SearchResolution.NEEDS_REVIEW, None, None, {
                    "domain": domain, "reason": "company name not stated unambiguously in the title"}
            outcome = upsert_candidate(session, candidate(name, website_url=f"https://{domain}",
                                                          careers_url=url), **upsert)
            return from_outcome(outcome)
        if kind == SearchResultClass.JOB_LISTING and company is not None:
            return SearchResolution.MATCHED_COMPANY, company.id, None, {"domain": domain}
        # uncertain pages / listings of unknown companies: keep as leads for review
        return (SearchResolution.NEEDS_REVIEW, company.id if company else None, None,
                {"domain": domain} if domain else {})

    # --------------------------------------------------------------- runs ---
    def _start_run(self, provider: str) -> uuid.UUID:
        with self.db.session() as session:
            run = JobDiscoveryRun(id=uuid.uuid4(), run_type=DiscoveryRunType.SEARCH_DISCOVERY,
                                  run_metadata={"kind": COMPONENT, "provider": provider})
            session.add(run)
            return run.id

    def _finish_run(self, run_id: uuid.UUID, report: SearchReport, started: datetime) -> None:
        counts = {k: dict(v) for k, v in report.counts().items()}
        errors = [f"{q.query}: {q.error}" for q in report.queries if q.error]
        with self.db.session() as session:
            run = session.get(JobDiscoveryRun, run_id)
            run.status = RunStatus(report.status)
            run.completed_at = max(datetime.now(timezone.utc), run.started_at)  # DB clock set started_at; never earlier
            run.companies_processed = sum(1 for r in report.results
                                          if r["resolution"] in ("new_company", "matched_company",
                                                                 "new_source", "existing_source"))
            run.sources_processed = sum(1 for r in report.results
                                        if r["resolution"] in ("new_source", "new_company"))
            summary = "; ".join(filter(None, [report.stopped_reason, *errors]))[:4000]
            run.error_summary = summary or None
            run.run_metadata = {**run.run_metadata, "counts": counts,
                                "queries": len(report.queries),
                                "stopped_reason": report.stopped_reason,
                                "blocked_until": report.blocked_until}
            record_execution(
                session, component=COMPONENT, operation=f"search:{report.provider}",
                status=(ExecutionStatus.SUCCEEDED if report.status == RunStatus.SUCCEEDED.value
                        else ExecutionStatus.FAILED),
                started_at=started, records_processed=len(report.results),
                error_message=run.error_summary,
                metadata={"run_id": str(run_id), "counts": counts})
