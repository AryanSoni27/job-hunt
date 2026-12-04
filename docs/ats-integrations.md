# ATS Integrations

Read-only collectors for **public** job-board endpoints. They fetch jobs only for
career sources already registered in `company_career_sources`
(`source_type = ats_board`, with `ats_provider_id` and `board_identifier`).
No authentication, scraping of private pages or bypassing of protections.

## Providers

| Provider | Status | Endpoint | `board_identifier` |
|---|---|---|---|
| Greenhouse | supported | `GET https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true` | board token, e.g. `stripe` from `boards.greenhouse.io/stripe` |
| Lever | supported | `GET https://api.lever.co/v0/postings/{site}?mode=json` | site name, e.g. `palantir` from `jobs.lever.co/palantir` |
| Ashby | supported | `GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true` | board name, e.g. `openai` from `jobs.ashbyhq.com/openai` |

Endpoint behaviour was verified live on 2026-12-04 (read-only):
Greenhouse `stripe` returned 757 jobs, Lever `palantir` 303 and Ashby `openai` 884,
with 0 parse failures; unknown boards return HTTP 404 on all three.

### Fields mapped (only when the provider states them)

| Field | Greenhouse | Lever | Ashby |
|---|---|---|---|
| external ID | `id` | `id` | `id` |
| title | `title` | `text` | `title` |
| description | `content` (entity-encoded HTML, unescaped) | `description` + `lists` + `additional` | `descriptionHtml` / `descriptionPlain` |
| location | `location.name` | `categories.location` | `location`, `address.postalAddress` (city/region/country) |
| country | — | `country` (ISO-2 → name; unknown codes dropped) | `addressCountry` |
| remote type | only if location text says remote/hybrid | `workplaceType`, else location text | `workplaceType`, else `isRemote=true` |
| employment type | — | `categories.commitment` | `employmentType` |
| salary | — | `salaryRange` (if present) | `compensation.summaryComponents` type `Salary` only (never equity) |
| posted date | `first_published`, else `updated_at` | `createdAt` (epoch ms) | `publishedAt` |
| application URL | `absolute_url` | `applyUrl`, else `hostedUrl` | `applyUrl`, else `jobUrl` |

Unstated values stay `NULL`/`unknown`. The provider payload (minus large
description bodies) is preserved in `jobs.raw_data`. Ashby postings with
`isListed=false` are ignored.

## Pipeline

`ats/` adapters (URL + parsing) → `CollectedJob` DTO (`schemas/`) →
`services/job_ingest.py` (upsert + history) orchestrated by
`services/collection.py` (run history, per-source isolation).

- **HTTP** (`http_client.py`): identifiable User-Agent, timeout, per-host delay,
  max 3 retries with exponential backoff for 429/5xx/network errors only
  (honours `Retry-After`), 25 MB response cap. 404/403 are not retried.
- **Upsert key**: `(career_source_id, external_job_id)`, or `source_url` when a source has no IDs.
- **Updates**: known values are never replaced by missing ones; changes are recorded in
  `job_source_history`; `last_seen_at` advances on every observation; an expired/closed
  job seen again is re-opened.
- **Never closes jobs**: a failed, blocked or partial fetch changes no job status.
- **Isolation**: each source runs in its own transaction; failures set the source's
  `last_error` and a failed `system_execution_logs` row, and the run ends
  `partially_succeeded`.
- **Concurrency**: a new run is refused (HTTP 409 / exit code 4) while another collection
  run is `running` (runs older than `collection.stale_run_hours` are ignored).

## Usage

```powershell
python scripts/collect_jobs.py                        # all active ATS sources
python scripts/collect_jobs.py --provider lever
python scripts/collect_jobs.py --source-id <uuid>
python scripts/collect_jobs.py --dry-run              # fetch + parse, no DB writes
python scripts/collect_jobs.py --preview greenhouse:stripe   # unregistered board, no DB
```

Exit codes: 0 success, 1 all failed, 2 config error, 3 partial, 4 another run active.

API (served under `/api`):

| Method | Path | Notes |
|---|---|---|
| GET | `/collection/providers` | supported provider keys |
| POST | `/collection/runs` | body `{source_ids?, provider?, dry_run?}`; real runs return `202 {run_id}` and execute in the background; `dry_run` returns the parse report synchronously (max `collection.max_dry_run_sources` sources) |
| GET | `/collection/runs` | recent runs |
| GET | `/collection/runs/{id}` | one run with counters and error summary |
