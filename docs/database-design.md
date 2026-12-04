# Database Design

PostgreSQL schema for the Global Job Discovery Engine (M2). Models live in
`backend/src/job_engine/models/`; the schema is created only by Alembic
(`backend/migrations/versions/*m2_core_schema.py`), never by `create_all()`.

## Conventions

| Topic | Decision |
|---|---|
| Primary keys | UUID (`gen_random_uuid()`) for business entities. **BIGINT identity** for the two append-only, high-volume tables (`job_source_history`, `system_execution_logs`): smaller, insertion-ordered, never referenced by other tables. |
| Timestamps | `TIMESTAMPTZ` everywhere, stored in UTC. `created_at` on every table. `updated_at` on every mutable table, kept current by both the ORM and a `set_updated_at()` trigger (so raw SQL updates are covered). Append-only tables (`job_skills`, `job_source_history`, `system_execution_logs`) have `created_at` only. |
| Enumerations | `VARCHAR(32)` + named `CHECK` constraint, generated from Python `StrEnum`s in `models/enums.py`. Chosen over native `ENUM` types because adding a value is a constraint swap, not `ALTER TYPE`. **Alembic autogenerate does not detect enum value changes**: write those migrations by hand. |
| JSONB | Only for genuinely flexible data: preference lists, provider payloads (`jobs.raw_data`), change diffs, AI match details, run/log metadata. Shape (`array`/`object`) is enforced with `CHECK jsonb_typeof(...)`. |
| Normalized names | `utils.text.normalize_name()`: NFKC, case-folded, trimmed, whitespace collapsed. Used for `skills`, `companies`, `ats_providers`. |
| Soft deletion | No `deleted_at`. Deactivation via `is_active` (profiles, companies, providers, sources); jobs move to `status = archived`. Jobs, matches, history and applications are never hard-deleted by the app. |
| Constraint names | Deterministic naming convention (`pk_`, `fk_`, `uq_`, `ck_`, `ix_`) for stable migrations. |
| Secrets | `error_message`, `error_summary` and `last_error` pass through the logger's redaction on assignment. Never put credentials in `metadata`. |

## ER diagram

```mermaid
erDiagram
    candidate_profiles ||--o{ candidate_skills : has
    skills ||--o{ candidate_skills : "used in"
    skills ||--o{ job_skills : "used in"
    companies ||--o{ company_career_sources : "publishes via"
    ats_providers |o--o{ company_career_sources : hosts
    companies ||--o{ jobs : posts
    company_career_sources |o--o{ jobs : yields
    jobs ||--o{ job_skills : requires
    jobs ||--o{ job_source_history : "changes over time"
    job_discovery_runs |o--o{ job_source_history : detected
    jobs ||--o{ job_match_results : "evaluated in"
    candidate_profiles ||--o{ job_match_results : "evaluated for"
    candidate_profiles ||--o{ job_applications : tracks
    jobs ||--o{ job_applications : "applied to"

    candidate_profiles {
        uuid id PK
        text full_name
        jsonb preferred_locations
        jsonb preferred_job_titles
        varchar remote_preference
        bool is_active
    }
    skills {
        uuid id PK
        text normalized_name UK
        varchar category
    }
    candidate_skills {
        uuid id PK
        uuid candidate_profile_id FK
        uuid skill_id FK
        varchar proficiency_level
        bool is_primary
    }
    companies {
        uuid id PK
        text normalized_name
        text website_domain UK
        varchar discovery_source
        bool is_active
    }
    ats_providers {
        uuid id PK
        text normalized_name UK
        varchar provider_type
        bool is_active
    }
    company_career_sources {
        uuid id PK
        uuid company_id FK
        uuid ats_provider_id FK
        varchar source_type
        text source_url UK
        text board_identifier
    }
    jobs {
        uuid id PK
        uuid company_id FK
        uuid career_source_id FK
        text external_job_id
        text normalized_title
        varchar status
        varchar remote_type
        bool is_remote
        char content_hash
        jsonb raw_data
    }
    job_skills {
        uuid id PK
        uuid job_id FK
        uuid skill_id FK
        bool is_required
        numeric confidence_score
    }
    job_discovery_runs {
        uuid id PK
        varchar run_type
        varchar status
        timestamptz started_at
        int jobs_inserted
        jsonb metadata
    }
    job_source_history {
        bigint id PK
        uuid job_id FK
        uuid discovery_run_id FK
        varchar change_type
        jsonb previous_values
        jsonb new_values
    }
    job_match_results {
        uuid id PK
        uuid candidate_profile_id FK
        uuid job_id FK
        numeric overall_score
        char job_content_hash
        char profile_hash
        text prompt_version
        bool is_latest
    }
    job_applications {
        uuid id PK
        uuid candidate_profile_id FK
        uuid job_id FK
        varchar application_status
        timestamptz applied_at
    }
    system_execution_logs {
        bigint id PK
        text component
        text operation
        varchar status
        bigint duration_ms
        jsonb metadata
    }
```

## Entities

| Table | Purpose and key rules |
|---|---|
| `candidate_profiles` | Profile used for matching. One active profile expected; several are allowed (no single-active constraint). Salary range and non-negative checks; ISO-4217 `currency` (`^[A-Z]{3}$`). |
| `skills` | Skill master. `normalized_name` unique. |
| `candidate_skills` | Profile ↔ skill. Unique `(candidate_profile_id, skill_id)`. |
| `companies` | Company registry; ATS is optional. `website_domain` (lower-case host) is unique when set; `normalized_name` is unique **only among companies without a domain**, so two different companies with the same name can coexist once their domains are known. `discovery_source` records how the company was first found. |
| `ats_providers` | Reference data (seeded). `name` and `normalized_name` unique. |
| `company_career_sources` | A company's ATS board or custom careers page. `source_url` unique; `(ats_provider_id, board_identifier)` unique when both set; `source_type = 'ats_board'` requires provider + board identifier. Tracks `last_checked_at`, `last_successful_fetch_at`, `last_error`. |
| `jobs` | Normalized listing. `description` keeps the original, `description_text` the plain-text version. `is_remote` is a **generated column** (`remote_type = 'remote'`) so it can never contradict `remote_type`. `content_hash` (SHA-256 hex) drives change detection and match skipping. `career_source_id` is nullable for manually added jobs. |
| `job_skills` | Job ↔ skill with `is_required` and `confidence_score` (0–1). Unique `(job_id, skill_id)`. |
| `job_discovery_runs` | One row per pipeline execution with counters (all ≥ 0) and `completed_at ≥ started_at`. |
| `job_source_history` | Append-only diffs (`previous_values` / `new_values`) per job, optionally linked to the run that detected them. |
| `job_match_results` | Every evaluation is kept. See *Matching* below. |
| `job_applications` | Manually tracked applications, one per candidate per job. Any status other than `saved`/`withdrawn` requires `applied_at`. |
| `system_execution_logs` | Structured operational log: component, operation, status, duration, records, redacted error. |

### Job uniqueness (deduplication groundwork)

External IDs are only unique within one board, so uniqueness is per source:

- With an ID: unique `(career_source_id, external_job_id)` where `external_job_id IS NOT NULL`.
- Without an ID: unique `(career_source_id, source_url)` where `external_job_id IS NULL`.

Cross-source duplicates (the same role on two boards) are left to the future
deduplication algorithm; `content_hash` and `normalized_title` support it.

### Matching: history and skipping unchanged work

An evaluation is identified by its inputs: `job_content_hash`, `profile_hash`,
`model_name`, `prompt_version`.

- `uq_job_match_results_inputs` (candidate, job, both hashes, model, prompt) makes it
  impossible to store the same evaluation twice: before calling the AI, look up
  this key and skip it if found.
- A change to the job text, profile, model or prompt produces a new row. Set
  `is_latest = false` on the previous row first; `uq_job_match_results_latest`
  (partial unique on `is_latest`) allows at most one current result per candidate/job.

## Deletion behaviour

| FK | ON DELETE | Why |
|---|---|---|
| `candidate_skills.candidate_profile_id` | CASCADE | Mapping rows belong to the profile. |
| `job_skills.job_id` | CASCADE | Derived, re-extractable data. |
| `job_source_history.discovery_run_id` | SET NULL | Pruning old run records must not erase job history. |
| every other FK | RESTRICT | Protects history, match results and applications. A company with sources/jobs, a job with history/matches/applications, a profile with matches/applications, or a skill/provider in use cannot be deleted. Deactivate or archive instead. |

ORM relationships do not cascade deletes except the two owned collections
(`CandidateProfile.skills`, `Job.skills`), which mirror the database CASCADE.

## Indexing strategy

Indexes target known query paths; low-selectivity columns are only indexed as a
second column after a more selective one.

| Index | Serves |
|---|---|
| `companies(normalized_name)`, partial uniques on `website_domain` / `normalized_name` | Company lookup and duplicate checks during discovery |
| `ats_providers` unique `normalized_name` | Provider lookup by key |
| `company_career_sources(company_id)`, `(ats_provider_id)`, unique `(ats_provider_id, board_identifier)` | Sources per company / per provider |
| `jobs` partial uniques (see above) | Upsert by external ID or URL within a source; also covers external-ID lookups |
| `jobs(company_id, status)` | Active jobs per company |
| `jobs(career_source_id)` | Jobs per source (refresh/expiry) |
| `jobs(normalized_title)` | Title search/grouping (B-tree; consider `pg_trgm` later for fuzzy search) |
| `jobs(status, posted_at DESC)` | "Newest active jobs" listing |
| `jobs(status, last_seen_at)` | Finding active jobs not seen recently, to expire them |
| `jobs(country, city)` | Location filters |
| `jobs(remote_type, status)` | Remote/hybrid/onsite filters |
| `jobs(content_hash)` | Change detection and cross-source duplicate candidates |
| `job_match_results(candidate_profile_id, overall_score DESC) WHERE is_latest` | Best current matches for a candidate |
| `job_applications(candidate_profile_id, application_status)`, partial `(follow_up_at)` | Pipeline board; upcoming follow-ups |
| `job_discovery_runs(status, started_at DESC)`, `(started_at DESC)` | Recent runs, runs by status |
| `job_source_history(job_id, discovered_at)` | Timeline for a job |
| `system_execution_logs(component, started_at DESC)`, `(status, started_at DESC)` | Recent operations per component; recent failures |
| FK columns not covered above (`skill_id`s, `job_id`s, `discovery_run_id`) | Joins and RESTRICT checks on parent deletes |

## Allowed values

| Column | Values |
|---|---|
| `candidate_profiles.remote_preference` | remote, hybrid, onsite, any |
| `skills.category` | programming_language, framework, library, database, cloud, devops, tool, methodology, domain, soft_skill, other |
| `candidate_skills.proficiency_level` | beginner, intermediate, advanced, expert |
| `companies.discovery_source` | manual, seed_list, search_engine, ats_directory, job_board, other |
| `ats_providers.provider_type` | ats, hris, job_board, other |
| `company_career_sources.source_type` | ats_board, career_page, other |
| `jobs.status` | active, expired, closed, archived |
| `jobs.employment_type` | full_time, part_time, contract, temporary, internship, freelance, other |
| `jobs.seniority_level` | intern, entry, junior, mid, senior, lead, principal, manager, director, executive |
| `jobs.remote_type` | remote, hybrid, onsite, unknown |
| `jobs.salary_period` | hourly, daily, weekly, monthly, yearly |
| `job_discovery_runs.run_type` | manual, scheduled, single_company, single_source |
| `job_discovery_runs.status` | running, succeeded, partially_succeeded, failed, cancelled |
| `job_source_history.change_type` | created, updated, reopened, expired, closed |
| `job_match_results.recommendation` | strong_match, good_match, partial_match, poor_match |
| `job_applications.application_status` | saved, applied, assessment, interview, offer, rejected, withdrawn |
| `system_execution_logs.status` | running, succeeded, failed, skipped |

## Reference data (seed)

`python scripts/seed_reference_data.py` upserts the supported ATS providers
(Greenhouse, Lever, Ashby, SmartRecruiters, Workday, Workable, Recruitee, Personio,
Teamtailor) with `INSERT … ON CONFLICT (normalized_name)`. It is safe to re-run and
leaves a locally deactivated provider deactivated. Skill categories are an enum,
so they need no rows. No companies, jobs, candidates or match results are seeded.

## Commands

From the project root with the venv active:

```powershell
python -m alembic -c backend/alembic.ini upgrade head        # apply migrations
python -m alembic -c backend/alembic.ini downgrade -1        # roll back M2 (drops M2 tables and data)
python -m alembic -c backend/alembic.ini check               # models vs. database drift
python scripts/seed_reference_data.py                        # seed reference data
```

### Reset the local database (development only — destroys all data)

```powershell
python -m alembic -c backend/alembic.ini downgrade base
python -m alembic -c backend/alembic.ini upgrade head
python scripts/seed_reference_data.py
```

Integration tests use a separate `<DB_NAME>_test` database, which they create and rebuild
automatically, so running them never touches development data.

## M5 additions (migration `2c8d583e4648`)

- `companies.review_status` (`pending_review|verified|rejected`, default `pending_review`;
  pre-M5 rows migrated to `verified`), `review_notes`, `reviewed_at`.
- `company_career_sources.review_status` (default `verified` for manual sources),
  `detection_method`, `detection_details` (JSONB object).
- `company_discovery_records` — provenance: `company_id` (RESTRICT),
  `discovery_run_id` (SET NULL), `discovery_source`, `source_name`, `source_reference`,
  `raw_data`; unique `(company_id, source_name, source_reference)`.
- New enum values: `discovery_source` += `csv_import`, `public_directory`;
  `job_discovery_runs.run_type` += `company_import`, `company_discovery`, `career_detection`.

Details: `docs/company-discovery.md`.

## M6 additions (migration `dabbc7a4b994`)

- `search_queries` — provider, query_text, region (unique together), tags, is_active,
  cache/refresh state (`last_status`, `last_run_at`, `last_succeeded_at`,
  `next_allowed_at`, `last_error`, `last_result_count`, `run_count`).
- `search_results` — query (RESTRICT), run (SET NULL), provider, rank, url,
  canonical_url, title, snippet, `classification`, `resolution`, optional company /
  career source (RESTRICT), details, first/last seen, seen_count; unique
  (search_query_id, canonical_url).
- `job_discovery_runs.run_type` += `search_discovery`. Both tables have `updated_at` triggers.

Details: `docs/search-discovery.md`.

## M7 additions (migration `746989db41d8`)

- `company_career_sources.crawl_rules` (JSONB object, default `{}`) — per-site CSS
  rules for the crawler (validated keys only).
- `company_career_sources.last_crawl_status` — `succeeded | empty | blocked |
  robots_disallowed | js_required | unsafe_url | failed` (NULL = never crawled).
- `job_discovery_runs.run_type` += `career_crawl`.

Details: `docs/career-crawler.md`.

## M8 additions (migration `eefeb0abaf19`)

- `jobs.canonical_url` (+ index with `company_id`), `jobs.duplicate_of_job_id` (self FK,
  RESTRICT, never self), `jobs.missed_fetch_count` (>= 0), index `(company_id, normalized_title)`.
- `job_duplicates` — job, duplicate_of (both RESTRICT), method (`canonical_url |
  content_hash | title_location | similar_title`), status (`linked | candidate |
  confirmed | rejected`), score 0–1, reason JSONB, review fields; pair unique.
- `job_source_history.change_type` += `duplicate_linked`, `duplicate_unlinked`, `normalized`.

Details: `docs/job-pipeline.md`.

## M9 additions (migration `a9e9b185dddd`)

| Change | Notes |
|---|---|
| `candidate_profiles.preferred_employment_types`, `work_authorized_countries` | JSONB arrays (CHECK `jsonb_typeof = 'array'`), default `[]` = not stated |
| `candidate_profiles.requires_visa_sponsorship` | nullable boolean; NULL = not stated (never inferred) |
| `candidate_profile_changes` | Append-only audit of profile edits: `action` (created/updated/skills_updated/imported/deactivated/reactivated), `source`, `changes` (old → new; contact fields only as "changed"), `profile_hash` after the change. FK RESTRICT. Index `(candidate_profile_id, created_at)`. |
| `job_match_tasks` | Matching queue, one row per (profile, job) (`uq_job_match_tasks_pair`). `status` pending/excluded/completed/failed, `prescore` 0–100, `screening` (JSONB object: rule components, flags, facts), `exclusion_reasons` (JSONB array of `{rule, reason}`), `attempts ≥ 0`, `last_error`, `next_attempt_at`, `match_result_id` → `job_match_results` (RESTRICT). CHECK: `completed` requires a result; hashes are SHA-256 hex. Queue index `(candidate_profile_id, status, prescore DESC)`. `updated_at` trigger. |

`job_match_results` is unchanged: M9 fills it as designed in M2 (inputs-unique,
one `is_latest` per candidate/job). Rule-based component scores, weights,
penalty, flags and validation notes go into `matching_details`. See
[matching.md](matching.md).

## M11 additions (migration `6b1ba468e883`)

| Change | Notes |
|---|---|
| `reports` | One row per generated workbook, failed generations included. `report_type` (`daily`), `report_date` (local date in `reports.timezone`), `candidate_profile_id` → `candidate_profiles` (RESTRICT, nullable), `status` generated/failed, `file_path` (relative to the project root; CHECK: `generated` requires a file), `file_size_bytes ≥ 0`, `sheet_rows` and `summary` (JSONB objects: counts, high-match threshold, top matches, source failures), `error_message` (redacted), `generated_at`. Index `(report_type, report_date DESC)`. `updated_at` trigger. |
| `report_deliveries` | Append-only email attempts. `report_id` → `reports` (RESTRICT; NULL only for `kind = 'test'`), `kind` report/test, `status` sent/failed, `recipients` (JSONB array), `subject`, `forced` (re-send of an already-sent report), `attachment_included`, `attachment_size_bytes`, `error_message` (redacted, never contains the app password), `attempted_at`, `completed_at ≥ attempted_at`. Index `(report_id, status)` backs the duplicate-send check. |

No credentials are stored anywhere in the database. See [reporting.md](reporting.md).

## M12 additions (migration `32ceeab7dc8e`)

| Change | Notes |
|---|---|
| `pipeline_runs` | One row per daily-pipeline run. `trigger` manual/scheduled/resume (CHECK), `status` (`pipeline_run_status`: running → succeeded / partially_succeeded / failed), `started_at`, `finished_at ≥ started_at`, `options` (JSONB object: selected stages, filters), `summary` (JSONB object: per-stage status/counts), `message` (redacted). Index `started_at DESC`. `updated_at` trigger. |
| `pipeline_stage_runs` | One row per stage of a run, written as the stage starts and finishes (so partial progress survives a crash). `pipeline_run_id` → `pipeline_runs` (RESTRICT), `position ≥ 0`, `stage`, `status` (`pipeline_stage_status`: running/succeeded/partial/failed/skipped), `attempts ≥ 0`, `started_at`/`finished_at`, `duration_ms ≥ 0`, `counts` (JSONB object), `message`, `error` (redacted). UNIQUE `(pipeline_run_id, stage)`. `updated_at` trigger. |

Concurrency uses a PostgreSQL session advisory lock, not a table. See [operations.md](operations.md).
