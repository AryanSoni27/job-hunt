"""Allowed values for status/type columns.

Stored as VARCHAR + CHECK constraint (not native PostgreSQL ENUM types): adding a
value is a simple constraint swap in a migration instead of ``ALTER TYPE``, and
the Python enums below remain the single source of truth.
"""

from enum import StrEnum

from sqlalchemy import Enum as SAEnum


def str_enum(enum_cls: type[StrEnum], name: str) -> SAEnum:
    """VARCHAR column restricted by a named CHECK constraint to the enum's values."""
    return SAEnum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        length=32,
        values_callable=lambda cls: [member.value for member in cls],
    )


class RemotePreference(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    ANY = "any"


class SkillCategory(StrEnum):
    PROGRAMMING_LANGUAGE = "programming_language"
    FRAMEWORK = "framework"
    LIBRARY = "library"
    DATABASE = "database"
    CLOUD = "cloud"
    DEVOPS = "devops"
    TOOL = "tool"
    METHODOLOGY = "methodology"
    DOMAIN = "domain"
    SOFT_SKILL = "soft_skill"
    OTHER = "other"


class ProficiencyLevel(StrEnum):
    BEGINNER = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED = "advanced"
    EXPERT = "expert"


class DiscoverySource(StrEnum):
    MANUAL = "manual"
    SEED_LIST = "seed_list"
    CSV_IMPORT = "csv_import"  # user-provided company list
    PUBLIC_DIRECTORY = "public_directory"  # e.g. curated GitHub company lists
    SEARCH_ENGINE = "search_engine"
    ATS_DIRECTORY = "ats_directory"
    JOB_BOARD = "job_board"
    OTHER = "other"


class ReviewStatus(StrEnum):
    """Trust level of a discovered record; only ``verified`` sources are collected."""

    PENDING_REVIEW = "pending_review"
    VERIFIED = "verified"
    REJECTED = "rejected"


class AtsProviderType(StrEnum):
    ATS = "ats"
    HRIS = "hris"  # HR suites with a built-in careers module (e.g. Workday, Personio)
    JOB_BOARD = "job_board"
    OTHER = "other"


class CareerSourceType(StrEnum):
    ATS_BOARD = "ats_board"  # requires ats_provider_id + board_identifier
    CAREER_PAGE = "career_page"  # custom company careers page
    OTHER = "other"


class JobStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"  # no longer seen at the source
    CLOSED = "closed"  # explicitly closed by the employer
    ARCHIVED = "archived"  # hidden locally; kept for history


class EmploymentType(StrEnum):
    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CONTRACT = "contract"
    TEMPORARY = "temporary"
    INTERNSHIP = "internship"
    FREELANCE = "freelance"
    OTHER = "other"


class SeniorityLevel(StrEnum):
    INTERN = "intern"
    ENTRY = "entry"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    LEAD = "lead"
    PRINCIPAL = "principal"
    MANAGER = "manager"
    DIRECTOR = "director"
    EXECUTIVE = "executive"


class RemoteType(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class SalaryPeriod(StrEnum):
    HOURLY = "hourly"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    YEARLY = "yearly"


class DiscoveryRunType(StrEnum):
    MANUAL = "manual"
    SCHEDULED = "scheduled"
    SINGLE_COMPANY = "single_company"
    SINGLE_SOURCE = "single_source"
    COMPANY_IMPORT = "company_import"  # CSV import (no job collection)
    COMPANY_DISCOVERY = "company_discovery"  # public directory adapters
    CAREER_DETECTION = "career_detection"  # careers page / ATS board detection
    SEARCH_DISCOVERY = "search_discovery"  # search-engine leads (M6)
    CAREER_CRAWL = "career_crawl"  # custom career-page crawler (M7)


class SearchQueryStatus(StrEnum):
    SUCCEEDED = "succeeded"
    EMPTY = "empty"  # provider answered with no results
    FAILED = "failed"  # timeout / network / unexpected provider error
    BLOCKED = "blocked"  # rate limit, CAPTCHA or access-denied challenge: stop, never bypass


class SearchResultClass(StrEnum):
    CAREER_PAGE = "career_page"  # a company's own careers page
    ATS_BOARD = "ats_board"  # a recognised ATS job board
    JOB_LISTING = "job_listing"  # one posting (lead only; never a job record by itself)
    DIRECTORY = "directory"  # job boards / aggregators / company directories
    IRRELEVANT = "irrelevant"
    UNCERTAIN = "uncertain"


class SearchResolution(StrEnum):
    EXISTING_SOURCE = "existing_source"  # board/page already registered
    MATCHED_COMPANY = "matched_company"  # company known; nothing new added
    NEW_SOURCE = "new_source"  # source added to a known company (pending_review)
    NEW_COMPANY = "new_company"  # company (+ source) added as pending_review
    NEEDS_REVIEW = "needs_review"  # plausible lead that could not be resolved safely
    IGNORED = "ignored"  # directory / irrelevant
    DUPLICATE = "duplicate"  # same canonical URL already resolved by an earlier result


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIALLY_SUCCEEDED = "partially_succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobChangeType(StrEnum):
    CREATED = "created"
    UPDATED = "updated"
    REOPENED = "reopened"
    EXPIRED = "expired"
    CLOSED = "closed"
    DUPLICATE_LINKED = "duplicate_linked"  # M8: linked to a canonical job
    DUPLICATE_UNLINKED = "duplicate_unlinked"  # M8: link removed after review
    NORMALIZED = "normalized"  # M8: derived fields recomputed by reprocessing


class MatchRecommendation(StrEnum):
    STRONG_MATCH = "strong_match"
    GOOD_MATCH = "good_match"
    PARTIAL_MATCH = "partial_match"
    POOR_MATCH = "poor_match"


class ApplicationStatus(StrEnum):
    SAVED = "saved"
    APPLIED = "applied"
    ASSESSMENT = "assessment"
    INTERVIEW = "interview"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


class ExecutionStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class CrawlStatus(StrEnum):
    """Outcome of the last crawl of a custom careers page (M7)."""

    SUCCEEDED = "succeeded"  # jobs extracted
    EMPTY = "empty"  # crawled fine, no jobs found
    BLOCKED = "blocked"  # 401/403/429 or a bot challenge: never bypassed
    ROBOTS_DISALLOWED = "robots_disallowed"
    JS_REQUIRED = "js_required"  # needs rendering and rendering is disabled/unavailable
    UNSAFE_URL = "unsafe_url"  # SSRF protection refused the URL
    FAILED = "failed"


class DuplicateMethod(StrEnum):
    """Why two jobs were related (M8), strongest first."""

    CANONICAL_URL = "canonical_url"  # same canonical application/source URL, same company
    CONTENT_HASH = "content_hash"  # identical normalized content, same company
    TITLE_LOCATION = "title_location"  # same company + normalized title + location (candidate)
    SIMILAR_TITLE = "similar_title"  # same company, very similar title (candidate)


class DuplicateStatus(StrEnum):
    LINKED = "linked"  # automatic, strong rule
    CANDIDATE = "candidate"  # needs manual review
    CONFIRMED = "confirmed"  # reviewed: duplicate (linked)
    REJECTED = "rejected"  # reviewed: different jobs (never suggested again)


class MatchTaskStatus(StrEnum):
    """State of one candidate/job pair in the matching queue (M9)."""

    PENDING = "pending"  # passed stage 1, waiting for the Claude evaluation
    EXCLUDED = "excluded"  # rejected by deterministic stage 1 (reasons kept)
    COMPLETED = "completed"  # evaluated; points at a job_match_results row
    FAILED = "failed"  # gave up after repeated malformed output / errors


class ProfileChangeAction(StrEnum):
    """Audit trail of candidate profile edits (M9)."""

    CREATED = "created"
    UPDATED = "updated"
    SKILLS_UPDATED = "skills_updated"
    IMPORTED = "imported"
    DEACTIVATED = "deactivated"
    REACTIVATED = "reactivated"


class ReportStatus(StrEnum):
    """Excel report generation outcome (M11)."""

    GENERATED = "generated"
    FAILED = "failed"


class DeliveryStatus(StrEnum):
    """Outcome of one email delivery attempt for a report (M11)."""

    SENT = "sent"
    FAILED = "failed"


class StageStatus(StrEnum):
    """Outcome of one daily-pipeline stage (M12)."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"  # ran, but some sources/items failed or work was left pending
    FAILED = "failed"
    SKIPPED = "skipped"  # disabled, not selected, nothing to do, or a prerequisite is missing
