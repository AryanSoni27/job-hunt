"""Centralized configuration.

Non-secret settings come from ``config/settings.yaml``; secrets and
environment-specific values (database credentials) come from environment
variables / ``.env`` via Pydantic Settings.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

# backend/src/job_engine/config/settings.py -> project root is 4 levels up.
PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "settings.yaml"
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"

POSTGRES_DRIVER = "postgresql+psycopg"
_POSTGRES_SCHEMES = {"postgres", "postgresql"}


class ConfigurationError(Exception):
    """Raised when configuration is missing or invalid."""


class AppConfig(BaseModel):
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    environment: Literal["development", "test", "production"] = "development"
    debug: bool = False


class ApiConfig(BaseModel):
    prefix: str = "/api"
    cors_origins: list[str] = Field(default_factory=list)

    @field_validator("prefix")
    @classmethod
    def _prefix_starts_with_slash(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("must start with '/'")
        return value.rstrip("/") or "/"


class DatabasePoolConfig(BaseModel):
    pool_size: int = Field(default=5, ge=1)
    max_overflow: int = Field(default=10, ge=0)
    pool_timeout: int = Field(default=30, gt=0)
    pool_recycle: int = Field(default=1800, ge=-1)
    pool_pre_ping: bool = True
    connect_timeout: int = Field(default=5, gt=0)
    echo: bool = False


class LoggingConfig(BaseModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    directory: str = "logs"
    file_name: str = "app.log"
    max_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    backup_count: int = Field(default=5, ge=0)

    @field_validator("level", mode="before")
    @classmethod
    def _upper(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value


class HttpConfig(BaseModel):
    user_agent: str = Field(default="GlobalJobEngine/0.1 (+local personal job research)", min_length=5)
    timeout_seconds: float = Field(default=20, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    backoff_seconds: float = Field(default=2, ge=0)
    max_backoff_seconds: float = Field(default=60, ge=0)
    per_host_delay_seconds: float = Field(default=1.0, ge=0)
    max_response_bytes: int = Field(default=25 * 1024 * 1024, gt=0)


class CollectionConfig(BaseModel):
    max_dry_run_sources: int = Field(default=10, ge=1)
    stale_run_hours: float = Field(default=6, gt=0)


class DiscoveryConfig(BaseModel):
    """Company discovery (M5): limits that protect against accidental mass changes."""

    max_csv_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    max_csv_rows: int = Field(default=5000, ge=1)
    directory_default_limit: int = Field(default=200, ge=1)
    directory_max_limit: int = Field(default=2000, ge=1)
    detection_max_pages_per_company: int = Field(default=5, ge=1, le=20)
    detection_batch_limit: int = Field(default=50, ge=1)
    career_paths: list[str] = Field(default_factory=lambda: [
        "/careers", "/jobs", "/company/careers", "/about/careers", "/join-us",
    ])


class SearchConfig(BaseModel):
    """Search-engine discovery (M6). Conservative defaults: few queries per run,
    long refresh interval, pauses between queries, stop on any block."""

    # In order of preference; unavailable ones are skipped (see search/providers.py).
    enabled_providers: list[str] = Field(default_factory=lambda: ["ddgs", "duckduckgo_html"])
    max_queries_per_run: int = Field(default=10, ge=1, le=100)
    max_dry_run_queries: int = Field(default=3, ge=1, le=10)
    results_per_query: int = Field(default=10, ge=1, le=25)
    delay_between_queries_seconds: float = Field(default=10, ge=0)
    delay_jitter_seconds: float = Field(default=5, ge=0)
    refresh_after_hours: float = Field(default=168, gt=0)  # cached results reused for a week
    failure_cooldown_hours: float = Field(default=24, gt=0)
    blocked_cooldown_hours: float = Field(default=12, gt=0)
    max_consecutive_failures: int = Field(default=3, ge=1)
    max_consecutive_empty: int = Field(default=3, ge=1)  # silent blocks look like "no results"
    timeout_seconds: float = Field(default=15, gt=0)
    roles: list[str] = Field(default_factory=lambda: [
        "Java Developer", "Java Backend Developer", "Spring Boot Developer",
        "Backend Engineer", "Java Software Engineer", "Software Engineer",
    ])
    # Broad roles are paired with this term to keep queries focused.
    broad_roles: list[str] = Field(default_factory=lambda: ["Backend Engineer", "Software Engineer"])
    focus_term: str = "Java"
    india_locations: list[str] = Field(default_factory=lambda: [
        "Pune", "India", "Bengaluru", "Hyderabad", "Chennai", "Mumbai", "Gurugram", "Noida",
    ])
    ats_sites: list[str] = Field(default_factory=lambda: [
        "boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com", "apply.workable.com",
    ])
    ats_site_locations: list[str] = Field(default_factory=lambda: ["Pune", "India"])


class CrawlerConfig(BaseModel):
    """Custom career-page crawler (M7). Limits apply per source."""

    max_pages_per_source: int = Field(default=20, ge=1, le=200)
    max_depth: int = Field(default=3, ge=0, le=6)  # start page = depth 0
    request_delay_seconds: float = Field(default=3.0, ge=0.5)  # per host
    timeout_seconds: float = Field(default=20, gt=0, le=120)
    max_page_bytes: int = Field(default=2_000_000, ge=10_000, le=20_000_000)
    max_redirects: int = Field(default=5, ge=0, le=10)
    max_retries: int = Field(default=1, ge=0, le=3)
    max_sources_per_run: int = Field(default=25, ge=1)
    max_dry_run_sources: int = Field(default=5, ge=1, le=25)
    js_rendering: bool = True  # Playwright, only for pages that are empty JS shells
    max_rendered_pages_per_source: int = Field(default=3, ge=0, le=20)
    render_timeout_seconds: float = Field(default=25, gt=0, le=120)


class LifecycleConfig(BaseModel):
    """Job closure rules (M8). A job expires only after repeated complete,
    successful fetches of its source that no longer list it."""

    closure_min_missed_fetches: int = Field(default=3, ge=1, le=50)
    closure_grace_days: float = Field(default=7, ge=0)
    # A fetch missing more than this share of a source's active jobs is treated as
    # suspicious (broken page/API) and not counted.
    max_missing_fraction: float = Field(default=0.5, gt=0, le=1)
    min_active_for_fraction_guard: int = Field(default=4, ge=1)


class DedupeConfig(BaseModel):
    """Duplicate detection (M8). Only same-company jobs are ever compared."""

    similarity_threshold: float = Field(default=0.85, ge=0.5, le=1)
    max_candidates_per_job: int = Field(default=5, ge=1, le=50)
    batch_size: int = Field(default=500, ge=10, le=5000)


class ScoringWeights(BaseModel):
    """Component weights (points). They are normalized, so they need not sum to 100."""

    core_stack: float = Field(default=30, ge=0)  # Java / backend relevance
    framework: float = Field(default=25, ge=0)  # Spring ecosystem
    experience: float = Field(default=20, ge=0)
    location: float = Field(default=15, ge=0)  # location / remote compatibility
    employment_salary: float = Field(default=10, ge=0)

    @model_validator(mode="after")
    def _positive_total(self) -> ScoringWeights:
        if sum(self.model_dump().values()) <= 0:
            raise ValueError("at least one scoring weight must be > 0")
        return self


class RecommendationThresholds(BaseModel):
    strong_match: float = Field(default=80, ge=0, le=100)
    good_match: float = Field(default=65, ge=0, le=100)
    partial_match: float = Field(default=45, ge=0, le=100)

    @model_validator(mode="after")
    def _ordered(self) -> RecommendationThresholds:
        if not self.strong_match >= self.good_match >= self.partial_match:
            raise ValueError("thresholds must satisfy strong >= good >= partial")
        return self


class MatchingConfig(BaseModel):
    """Two-stage matching (M9): deterministic screening, then Claude CLI evaluation."""

    weights: ScoringWeights = Field(default_factory=ScoringWeights)
    recommendation: RecommendationThresholds = Field(default_factory=RecommendationThresholds)
    missing_required_penalty: float = Field(default=10, ge=0, le=50)  # points per skill
    max_missing_required_penalty: float = Field(default=40, ge=0, le=100)
    min_prescore_for_ai: float = Field(default=35, ge=0, le=100)
    experience_tolerance_years: float = Field(default=1.0, ge=0, le=10)
    salary_tolerance: float = Field(default=0.15, ge=0, le=0.9)  # 15% below the minimum
    screen_batch_size: int = Field(default=500, ge=10, le=5000)
    # Technology vocabulary used by the deterministic stage (lower-case).
    core_stack_terms: list[str] = Field(default_factory=lambda: ["java", "j2ee", "jvm"])
    backend_terms: list[str] = Field(default_factory=lambda: [
        "backend", "back end", "server side", "api", "microservice", "microservices"])
    framework_terms: list[str] = Field(default_factory=lambda: [
        "spring boot", "spring security", "spring cloud", "spring data", "spring mvc",
        "spring", "hibernate", "jpa"])
    relevant_title_terms: list[str] = Field(default_factory=lambda: [
        "developer", "engineer", "programmer", "sde", "software", "backend", "java",
        "full stack", "fullstack", "member of technical staff"])
    excluded_title_terms: list[str] = Field(default_factory=lambda: [
        "sales", "marketing", "recruiter", "talent acquisition", "account executive",
        "accountant", "designer", "nurse", "teacher", "lawyer", "counsel", "hr ",
        "customer success", "customer support", "business development"])
    senior_title_terms: list[str] = Field(default_factory=lambda: [
        "principal", "staff", "director", "head of", "vp", "vice president", "chief",
        "architect", "manager", "distinguished"])
    senior_title_min_years: float = Field(default=6, ge=0, le=30)  # for senior_title_terms
    mid_senior_title_terms: list[str] = Field(default_factory=lambda: ["senior", "sr", "lead"])
    junior_title_terms: list[str] = Field(default_factory=lambda: [
        "junior", "jr", "entry level", "associate", "graduate", "trainee", "fresher"])
    # Other stacks: a title naming one of these (and none of the candidate's skills)
    # is a different role.
    other_stack_terms: list[str] = Field(default_factory=lambda: [
        "python", "golang", "go", "ruby", "rails", "php", ".net", "c#", "node.js", "nodejs",
        "javascript", "typescript", "react", "angular", "vue", "ios", "android", "swift",
        "kotlin", "scala", "rust", "c++", "salesforce", "sap", "data scientist",
        "machine learning", "ml", "devops", "sre", "qa", "test", "embedded", "frontend",
        "front end", "flutter", "unity", "elixir"])
    skill_aliases: dict[str, list[str]] = Field(default_factory=lambda: {
        "java": ["java", "java 8", "java 11", "java 17", "java 21", "core java"],
        "spring boot": ["spring boot", "springboot"],
        "hibernate": ["hibernate"],
        "jpa": ["jpa", "spring data jpa"],
        "rest api": ["rest", "restful", "rest api", "rest apis"],
        "sql": ["sql"],
        "microservices": ["microservice", "microservices"],
        "jwt": ["jwt", "json web token"],
    })


class ClaudeCliConfig(BaseModel):
    """Claude Code CLI on the user's subscription (M9). No API key, no API calls."""

    enabled: bool = True
    command: str = Field(default="claude", min_length=1)
    model: str = Field(default="sonnet", min_length=1, max_length=100)
    prompt_version: str = Field(default="m9-v1", min_length=1, max_length=50)
    batch_size: int = Field(default=12, ge=1, le=25)
    max_batches_per_run: int = Field(default=5, ge=1, le=100)
    timeout_seconds: float = Field(default=240, gt=0, le=1800)
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_delay_minutes: float = Field(default=30, ge=0)
    usage_limit_cooldown_minutes: float = Field(default=60, ge=1)
    max_description_chars: int = Field(default=5000, ge=500, le=30000)


class ReportsConfig(BaseModel):
    """Excel reports (M11). Paths are relative to the project root."""

    output_dir: str = Field(default="reports", min_length=1)
    timezone: str = "Asia/Kolkata"  # report date and the times shown in workbooks/emails
    top_matches_limit: int = Field(default=100, ge=1, le=5000)
    new_jobs_hours: int = Field(default=24, ge=1, le=24 * 30)
    closed_jobs_days: int = Field(default=30, ge=1, le=365)
    max_rows_per_sheet: int = Field(default=20_000, ge=100, le=1_000_000)
    # None = use matching.recommendation.good_match
    high_match_min_score: float | None = Field(default=None, ge=0, le=100)
    digest_top_matches: int = Field(default=10, ge=1, le=50)

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown timezone {value!r}") from None
        return value


class EmailConfig(BaseModel):
    """Gmail SMTP delivery (M11). Credentials, sender and recipients come from the
    environment (``SMTP_USERNAME``, ``SMTP_APP_PASSWORD``, ``EMAIL_SENDER``,
    ``EMAIL_RECIPIENTS``), never from this file."""

    enabled: bool = True
    smtp_host: str = Field(default="smtp.gmail.com", min_length=1)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    security: Literal["starttls", "ssl"] = "starttls"  # 587 + STARTTLS or 465 + implicit TLS
    timeout_seconds: float = Field(default=30, gt=0, le=300)
    subject_prefix: str = Field(default="[Job Engine]", max_length=50)
    # Gmail rejects messages over 25 MB after base64 encoding (+~37 %).
    max_attachment_mb: float = Field(default=18, gt=0, le=18)


PIPELINE_STAGES = ("discovery", "search", "ats", "crawl", "normalize", "lifecycle", "screening", "matching",
                   "report", "email")


class PipelineStages(BaseModel):
    """Stage enablement for the daily pipeline (M12). A disabled stage is recorded as skipped."""

    discovery: bool = True  # public company directories + careers/ATS detection (leads stay pending_review)
    search: bool = False  # search-engine discovery (M6); off by default: rate-limited, often blocked
    ats: bool = True  # refresh verified ATS boards and collect their jobs
    crawl: bool = True  # verified custom career pages
    normalize: bool = True  # bounded re-normalization + dedupe sweep
    lifecycle: bool = True  # record expirations/reopenings and source health of this run
    screening: bool = True  # deterministic candidate filtering
    matching: bool = True  # Claude Code CLI evaluation of pending tasks
    report: bool = True  # Excel workbook
    email: bool = True  # Gmail digest


class PipelineConfig(BaseModel):
    """Daily pipeline (M12): schedule, stage switches, limits and retry policy."""

    schedule_time: str = "08:00"  # HH:MM in ``timezone`` (used by scripts/install_daily_task.ps1)
    timezone: str = "Asia/Kolkata"
    stages: PipelineStages = Field(default_factory=PipelineStages)
    directory_sources: list[str] = Field(default_factory=lambda: ["hiring-without-whiteboards"])
    directory_limit: int = Field(default=200, ge=1, le=2000)
    detection_limit: int = Field(default=25, ge=0, le=200)  # companies probed for careers pages per run
    detection_recheck_days: int = Field(default=14, ge=1, le=365)  # do not re-probe the same company sooner
    ats_providers: list[str] = Field(default_factory=list)  # empty = every supported provider
    normalize_max_batches: int = Field(default=20, ge=1, le=1000)
    matching_max_batches: int | None = Field(default=None, ge=1, le=100)  # None = claude.max_batches_per_run
    max_attempts: int = Field(default=2, ge=1, le=5)  # per stage, transient errors only
    retry_backoff_seconds: float = Field(default=30, ge=0, le=600)

    @field_validator("schedule_time")
    @classmethod
    def _hh_mm(cls, value: str) -> str:
        hours, _, minutes = value.partition(":")
        if not (hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60 and len(minutes) == 2):
            raise ValueError("schedule_time must be HH:MM (24 h)")
        return f"{int(hours):02d}:{minutes}"

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        return ReportsConfig._valid_timezone(value)


class YamlConfig(BaseModel):
    app: AppConfig
    api: ApiConfig = Field(default_factory=ApiConfig)
    database: DatabasePoolConfig = Field(default_factory=DatabasePoolConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    http: HttpConfig = Field(default_factory=HttpConfig)
    collection: CollectionConfig = Field(default_factory=CollectionConfig)
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    crawler: CrawlerConfig = Field(default_factory=CrawlerConfig)
    lifecycle: LifecycleConfig = Field(default_factory=LifecycleConfig)
    dedupe: DedupeConfig = Field(default_factory=DedupeConfig)
    matching: MatchingConfig = Field(default_factory=MatchingConfig)
    claude: ClaudeCliConfig = Field(default_factory=ClaudeCliConfig)
    reports: ReportsConfig = Field(default_factory=ReportsConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)


class DatabaseEnvSettings(BaseSettings):
    """PostgreSQL connection values read from the environment / .env."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    db_host: str = Field(default="localhost", min_length=1)
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = Field(default="global_job_engine", min_length=1)
    db_user: str = Field(default="postgres", min_length=1)
    db_password: SecretStr = SecretStr("")
    database_url: SecretStr | None = None

    @field_validator("database_url", mode="before")
    @classmethod
    def _blank_url_is_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value


def build_database_url(env: DatabaseEnvSettings) -> URL:
    """Return a psycopg 3 SQLAlchemy URL.

    ``DATABASE_URL`` wins when set; otherwise the URL is assembled from the
    individual ``DB_*`` values. ``URL.create`` escapes special characters in
    credentials, so passwords never need manual quoting.
    """
    if env.database_url is not None:
        try:
            url = make_url(env.database_url.get_secret_value())
        except ArgumentError:
            raise ConfigurationError("DATABASE_URL is not a valid database URL") from None
        backend = url.drivername.split("+", 1)[0]
        if backend not in _POSTGRES_SCHEMES:
            raise ConfigurationError(
                f"DATABASE_URL must use PostgreSQL (got scheme '{backend}'); "
                "other databases are not supported"
            )
        if not url.database:
            raise ConfigurationError("DATABASE_URL must include a database name")
        return url.set(drivername=POSTGRES_DRIVER)

    password = env.db_password.get_secret_value() or None
    return URL.create(
        drivername=POSTGRES_DRIVER,
        username=env.db_user,
        password=password,
        host=env.db_host,
        port=env.db_port,
        database=env.db_name,
    )


class EmailEnvSettings(BaseSettings):
    """SMTP credentials and addresses read from the environment / .env (M11)."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    smtp_username: str = ""
    smtp_app_password: SecretStr = SecretStr("")
    email_sender: str = ""
    email_recipients: str = ""  # comma-separated


class EmailCredentials(BaseModel):
    """Resolved email identity. ``password`` stays a SecretStr everywhere."""

    model_config = {"frozen": True}

    username: str = ""
    password: SecretStr = SecretStr("")
    sender: str = ""  # defaults to username
    recipients: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, env: EmailEnvSettings) -> EmailCredentials:
        username = env.smtp_username.strip()
        # Google shows app passwords in groups of four; spaces are not part of it.
        password = SecretStr(env.smtp_app_password.get_secret_value().replace(" ", "").strip())
        recipients = tuple(r.strip() for r in env.email_recipients.split(",") if r.strip())
        return cls(username=username, password=password,
                   sender=env.email_sender.strip() or username, recipients=recipients)

    def __repr__(self) -> str:
        return f"EmailCredentials(username={self.username!r}, password=***, recipients={len(self.recipients)})"

    __str__ = __repr__


class Settings(BaseModel):
    """Validated application settings."""

    model_config = {"arbitrary_types_allowed": True, "frozen": True}

    app: AppConfig
    api: ApiConfig
    database: DatabasePoolConfig
    logging: LoggingConfig
    database_url: URL
    project_root: Path
    http: HttpConfig = Field(default_factory=HttpConfig)
    collection: CollectionConfig = Field(default_factory=CollectionConfig)
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    crawler: CrawlerConfig = Field(default_factory=CrawlerConfig)
    lifecycle: LifecycleConfig = Field(default_factory=LifecycleConfig)
    dedupe: DedupeConfig = Field(default_factory=DedupeConfig)
    matching: MatchingConfig = Field(default_factory=MatchingConfig)
    claude: ClaudeCliConfig = Field(default_factory=ClaudeCliConfig)
    reports: ReportsConfig = Field(default_factory=ReportsConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)
    email_credentials: EmailCredentials = Field(default_factory=EmailCredentials, repr=False)

    @property
    def reports_directory(self) -> Path:
        path = Path(self.reports.output_dir)
        return path if path.is_absolute() else self.project_root / path

    @property
    def safe_database_url(self) -> str:
        """Database URL with the password masked — safe to log or display."""
        return self.database_url.render_as_string(hide_password=True)

    @property
    def log_directory(self) -> Path:
        path = Path(self.logging.directory)
        return path if path.is_absolute() else self.project_root / path

    def __repr__(self) -> str:  # never expose the password via repr
        return f"Settings(app={self.app.name!r}, database_url={self.safe_database_url!r})"

    __str__ = __repr__


def _format_validation_error(source: str, exc: ValidationError) -> str:
    # Only field locations and messages — never input values, which may be secrets.
    problems = "; ".join(
        f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}"
        for err in exc.errors()
    )
    return f"Invalid {source}: {problems}"


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigurationError(f"Configuration file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Configuration file is not valid YAML: {path} ({exc})") from None
    if not isinstance(data, dict):
        raise ConfigurationError(f"Configuration file must contain a mapping: {path}")
    return data


def load_settings(
    config_path: Path | str | None = None,
    env_file: Path | str | None = DEFAULT_ENV_FILE,
    project_root: Path | None = None,
) -> Settings:
    """Load and validate settings. Raises ``ConfigurationError`` on any problem.

    Pass ``env_file=None`` to read only real environment variables.
    """
    yaml_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH

    try:
        yaml_config = YamlConfig.model_validate(_read_yaml(yaml_path))
    except ValidationError as exc:
        raise ConfigurationError(_format_validation_error(str(yaml_path), exc)) from None

    try:
        env_settings = DatabaseEnvSettings(_env_file=env_file)  # type: ignore[call-arg]
    except ValidationError as exc:
        raise ConfigurationError(
            _format_validation_error("database environment settings", exc)
        ) from None

    try:
        email_env = EmailEnvSettings(_env_file=env_file)  # type: ignore[call-arg]
    except ValidationError as exc:
        raise ConfigurationError(_format_validation_error("email environment settings", exc)) from None

    return Settings(
        app=yaml_config.app,
        api=yaml_config.api,
        database=yaml_config.database,
        logging=yaml_config.logging,
        http=yaml_config.http,
        collection=yaml_config.collection,
        discovery=yaml_config.discovery,
        search=yaml_config.search,
        crawler=yaml_config.crawler,
        lifecycle=yaml_config.lifecycle,
        dedupe=yaml_config.dedupe,
        matching=yaml_config.matching,
        claude=yaml_config.claude,
        reports=yaml_config.reports,
        email=yaml_config.email,
        pipeline=yaml_config.pipeline,
        email_credentials=EmailCredentials.from_env(email_env),
        database_url=build_database_url(env_settings),
        project_root=project_root or PROJECT_ROOT,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings for the running process."""
    return load_settings()
