# Search-Engine Discovery (M6)

Search results are **leads**: they enrich the company / career-source registry
(always `pending_review`, with provenance). They never create job records, and
titles/snippets are never used as job descriptions.

## Providers

Behind `search/providers.py::SearchProvider` (replaceable). `search.enabled_providers`
lists them in preference order; providers that cannot run on the machine are skipped.

| Key | What | Notes |
|---|---|---|
| `ddgs` | `ddgs` library, `backend="duckduckgo"` only | POSTs to `html.duckduckgo.com/html/` (robots.txt there: `Allow: /`, checked 2026-12-04). `backend="auto"` is never used (it fans out to Google/Bing/Yandex…). |
| `duckduckgo_html` | the same endpoint via the project's `requests` client | Fallback. On this machine ddgs cannot load: Windows Application Control blocks its native `primp` DLL, and that policy is deliberately **not** bypassed. |

No paid APIs, no browser automation. Note: `duckduckgo.com/robots.txt` disallows
`/html` and `/lite` on the main host; only the `html.duckduckgo.com` host (which
allows all paths) is used. DuckDuckGo offers no official web-results API, so usage
is kept deliberately small (see controls) and stops at the first sign of a block.

## Query strategy

`search/queries.py` generates a fixed plan (132 queries with defaults) from
`search.roles`, `india_locations`, `ats_sites`, `ats_site_locations`:

- `"<role>" <city> careers` — Pune first, then India, Bengaluru, Hyderabad, Chennai,
  Mumbai, Gurugram, Noida (region `in-en`).
- `site:<ats> "<role>" Pune|India` and `site:<ats> "<role>" remote` for Greenhouse,
  Lever, Ashby, Workable boards.
- `"<role>" "remote" worldwide careers` and `"<role>" "visa sponsorship" careers` (`wt-wt`).

Roles: Java Developer, Java Backend Developer, Spring Boot Developer, Backend
Engineer, Java Software Engineer, Software Engineer. Broad roles (`broad_roles`)
are paired with `focus_term` ("Java"). Every query quotes the role and has a
careers keyword or `site:` filter. Priorities rotate across roles, so each run
covers all roles before moving to the next location/template.

## Controls

| Setting | Default | Effect |
|---|---|---|
| `max_queries_per_run` | 10 | queries per run |
| `max_dry_run_queries` | 3 | live queries in a dry run (nothing written) |
| `results_per_query` | 10 | result cap |
| `delay_between_queries_seconds` + `delay_jitter_seconds` | 10 + 0–5 | pacing |
| `refresh_after_hours` | 168 | **cache**: a query is not repeated within a week; `force` ignores this, never the block cooldown |
| `failure_cooldown_hours` | 24 | failed query waits |
| `blocked_cooldown_hours` | 12 | after rate limit / CAPTCHA / 202 anomaly / 403: run stops, provider refused until then (dry runs too) |
| `max_consecutive_failures` | 3 | stop the run |
| `max_consecutive_empty` | 3 | consecutive empty answers are treated as a possible silent block: stop + cooldown |

Only one search run at a time; the HTTP fallback never retries.

## Data flow

1. Plan synced into `search_queries` (provider, text, region, tags, cache state:
   `last_status`, `last_run_at`, `last_succeeded_at`, `next_allowed_at`, `last_error`).
2. Due queries run; each result URL is canonicalized (https, no `www.`, tracking
   params such as `utm_*`/`gh_src` removed, sorted query) and de-duplicated within
   the answer.
3. `search_results` stores query, provider, rank, original + canonical URL, title,
   snippet, first/last seen, seen count. Unique per (query, canonical URL): a repeat
   only refreshes `last_seen_at`/`seen_count`.
4. Classification (`search/classify.py`): `ats_board`, `job_listing` (ATS posting
   or posting path on a company site), `career_page`, `directory` (LinkedIn,
   Naukri, Indeed… by host or brand on any TLD), `irrelevant`, `uncertain`.
5. Resolution (`resolution` column), only for new canonical URLs (later sightings
   from other queries are `duplicate`):
   - ATS board/posting → existing source? `existing_source`. Otherwise the company
     name must be stated unambiguously in the page title (e.g. "Job Application for
     … at Acme", "Jobs at Acme", Lever "Acme - Role", Ashby "Role @ Acme"); then a
     company + ATS source are added (`new_company`/`new_source`, pending_review).
     No name → `needs_review` (board recorded in `details`; nothing invented).
   - Careers page → company by domain gets a `career_page` source (`new_source`);
     unknown domain + clear title name → `new_company`; else `needs_review`.
   - Job listing on a company site → `matched_company` if the domain is known, else
     `needs_review`. No job records.
   - Directory / irrelevant → `ignored`.
6. Run recorded in `job_discovery_runs` (`run_type=search_discovery`, counts,
   stop reason, `blocked_until`) plus `system_execution_logs`.

New companies/sources get `company_discovery_records` provenance
(`source_name=search:<provider>`, reference = result URL, raw = query/rank/title/snippet).

## Usage

```powershell
python scripts/search_discovery.py plan                    # no network
python scripts/search_discovery.py run --dry-run           # <= 3 live queries, no writes
python scripts/search_discovery.py run --max-queries 5
python scripts/search_discovery.py results --classification ats_board
```

API: `GET /api/search/plan`, `POST /api/search/runs` (`{provider?, max_queries?,
dry_run?, force?}`; dry runs synchronous, real runs background → `GET /api/search/runs`),
`GET /api/search/results?classification=&resolution=&q=`.

Exit codes: 0 ok, 1 failed, 3 partial, 4 refused (cooldown / run active).

## Live check (2026-12-04)

ddgs unavailable (Application Control); `duckduckgo_html` ran 3 queries
("Java Developer"/"Java Backend Developer"/"Spring Boot Developer" Pune careers):
22 results — 15 job-board/directory pages ignored, 5 company job listings, 1 careers
page, 1 uncertain, all held for review; queries cached for a week.

## Limitations

- Most generic careers queries return aggregators; ATS `site:` queries are the
  productive part of the plan.
- Company names are only taken from clearly shaped titles; many leads stay
  `needs_review` by design.
- DuckDuckGo may change its HTML; the parser then returns no results, which after
  3 empty answers pauses the provider instead of hammering it.
- ddgs result quality may differ from the HTML fallback.
