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
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator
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

    return Settings(
        app=yaml_config.app,
        api=yaml_config.api,
        database=yaml_config.database,
        logging=yaml_config.logging,
        http=yaml_config.http,
        collection=yaml_config.collection,
        discovery=yaml_config.discovery,
        search=yaml_config.search,
        database_url=build_database_url(env_settings),
        project_root=project_root or PROJECT_ROOT,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings for the running process."""
    return load_settings()
