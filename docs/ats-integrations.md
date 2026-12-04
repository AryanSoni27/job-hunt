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
| Workable | supported | `GET https://apply.workable.com/api/v1/widget/accounts/{account}?details=true` | account, e.g. `huggingface` from `apply.workable.com/huggingface` |
| Recruitee | supported | `GET https://{company}.recruitee.com/api/offers/` | subdomain, e.g. `bunq` |
| Personio | supported | `GET https://{company}.jobs.personio.de/xml?language=en` (XML) | subdomain `acme`, or full host `acme.jobs.personio.com` |
| Teamtailor | supported | `GET https://{company}.teamtailor.com/jobs.rss` (RSS) | subdomain, e.g. `career` |
| Workday | **partial** | `POST https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` + one `GET …{externalPath}` per job | `{tenant}.{wdN}/{site}`, e.g. `nvidia.wd5/NVIDIAExternalCareerSite` |
| SmartRecruiters | **unsupported** | — (no requests are made) | — |

Board identifiers are validated (subdomain/host patterns) so a stored value can
never send a request to an unexpected host.

Endpoint behaviour was verified live on 2026-12-04 (read-only):
Greenhouse `stripe` returned 757 jobs, Lever `palantir` 303 and Ashby `openai` 884,
with 0 parse failures; unknown boards return HTTP 404 on all three.
M4 providers, same day (read-only, small caps): Workable `huggingface` 9 jobs,
Recruitee `bunq` 16, Personio `personio` 13, Teamtailor `career` 16, Workday
`nvidia.wd5/NVIDIAExternalCareerSite` 40 (2 list pages, 3 detail fetches), all with
0 parse failures. robots.txt was checked for every host before use.

### Support levels

- **supported** — documented or stable public endpoint, full field mapping.
- **partial** — Workday. The CXS endpoints behind Workday career sites are public
  but undocumented and may change; tenant host (`wd1`/`wd3`/`wd5`…) and site name
  must be found manually from the career-site URL; descriptions need one request
  per job, so only the first `max_details` (100) jobs per board get descriptions and
  the rest are stored from list data; at most `max_pages` (25 × 20) postings per
  board; `postedOn` is relative text ("Posted 3 Days Ago") converted against the
  fetch date, and "30+ Days Ago" stays unknown.
- **unsupported** — SmartRecruiters. Its Posting API host `api.smartrecruiters.com`
  serves a robots.txt that allows only LinkedInBot and disallows all paths for every
  other agent (checked 2026-12-04); the `jobs.smartrecruiters.com` pages are rendered
  from that API. Sources registered with this provider are skipped by collection
  runs and previews fail with `UnsupportedProviderError`. Companies using it can be
  covered by the custom career-page crawler (M7) only where their own site permits.

Known limitations: Teamtailor custom career domains (non-`*.teamtailor.com`) and
Personio custom domains are not handled by these adapters (register them as
career pages for M7). The authenticated Teamtailor/Personio/Workable APIs need
customer keys and are intentionally not used.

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

| Field | Workable | Recruitee | Personio | Teamtailor | Workday |
|---|---|---|---|---|---|
| external ID | `shortcode` | `id` | `id` | `guid` | `jobReqId`, else first `bulletFields`, else `externalPath` |
| description | `description` | `description` + `requirements` | `jobDescriptions` sections, else `jobDescriptionCombined` | `description` | detail `jobDescription` (capped) |
| location | `city`, `state`, `country` | `location`, `city`, `state_name`, `country` | `office` + `additionalOffices` | `tt:location` city/name, country | detail `location` + `additionalLocations`, else `locationsText` ("N Locations" dropped) |
| remote type | `telecommuting=true` → remote, else location text | `remote` / `hybrid` / `on_site` flags | — (not stated) | `remoteStatus` fully/hybrid/none | location text only |
| employment type | `employment_type` | `employment_type_code` | `employmentType` (intern/trainee/working_student/freelance/temporary), else `schedule` | — | `timeType` |
| experience | — | — | `yearsOfExperience` buckets (`2-5`, `lt-1`, `more-than-10`) | — | — |
| salary | — | `salary` {min,max,currency,period}; dropped if min > max or no currency | — | — | — |
| posted date | `published_on`, else `created_at` | `published_at` | `createdAt` | `pubDate` (RFC 822) | relative `postedOn` |
| application URL | `application_url`, else `url` | `careers_apply_url`, else `careers_url` | `applyUrl`, else job page | `link` | `externalUrl` |

Unstated values stay `NULL`/`unknown`. The provider payload (minus large
description bodies) is preserved in `jobs.raw_data`. Ashby postings with
`isListed=false` and Recruitee offers whose `status` is not `published` are ignored.
XML feeds are parsed with ElementTree; documents declaring entities are refused.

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
| GET | `/collection/providers` | collectable provider keys + `support` level of every adapter |
| POST | `/collection/runs` | body `{source_ids?, provider?, dry_run?}`; real runs return `202 {run_id}` and execute in the background; `dry_run` returns the parse report synchronously (max `collection.max_dry_run_sources` sources) |
| GET | `/collection/runs` | recent runs |
| GET | `/collection/runs/{id}` | one run with counters and error summary |
