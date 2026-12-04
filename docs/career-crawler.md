# Custom Career-Page Crawler (M7)

The crawler handles company careers pages that do not have an ATS adapter
(`company_career_sources.source_type = career_page`). It is bounded, polite and
safe. It does not log in, bypass CAPTCHAs, evade anti-bot controls or read restricted content.

## What is crawled

- **Runs** crawl only registered `career_page` sources that are active and
  `verified`, of active `verified` companies. Discoveries that are still
  `pending_review` (M5/M6) are never crawled.
- **Preview** crawls a URL you give explicitly (`preview` command or `POST /api/crawler/preview`)
  under the same limits. Nothing is stored.
- **Scope:** the start URL's host (`www.` folded) plus an optional `path_prefix` rule.
  Links to other hosts, files (`.pdf`, `.docx`, `.zip`, images…), `mailto:` and so on are never followed.

## Extraction strategies

A per-site strategy registry (`crawler/strategies.py`) picks the first strategy that
applies. Every built-in strategy tries JSON-LD first.

| Strategy | When | What |
|---|---|---|
| **JSON-LD** | page has `schema.org/JobPosting` (also inside `@graph` / `ItemList`) | title, description (HTML + text), location (city/state/country from `PostalAddress`, ISO codes mapped), remote (`TELECOMMUTE`), employment type, posted date, salary (`MonetaryAmount`), identifier → `external_job_id`, own `url` → `source_url`. The page's "Apply" link becomes `application_url` only when the page holds a single posting. |
| **CSS rules** (`css_rules`) | the source has `crawl_rules` with selectors | `job_link_selector`, `next_page_selector`, `title_selector`, `location_selector`, `description_selector`, `posted_selector`, `employment_type_selector`, `apply_selector`, `id_attribute`, `path_prefix`. Rules are validated: only known keys, and selectors must parse. |
| **Generic** (`html_generic`) | fallback | Conservative. Listing pages yield only *links*: same host, a posting-shaped path (`/jobs/<id-or-slug>`, `/careers/…`, `/positions/…`) and anchor text that looks like a job title. Navigation text ("View all jobs") is ignored. Pagination follows `rel=next` or "Next" links. A detail page yields a job only if its `<h1>` looks like a job title (or matches the link text). The description comes from the main content block. Location, dates and employment type are read only from schema.org microdata; otherwise they stay empty. |

Site-specific Python strategies can be added with `strategies.register(...)`. None
are bundled, because no site justified one yet; per-site CSS rules cover most cases
without code.

Extraction (`crawler/extract.py`) is pure HTML → `CollectedJob` (the common DTO from
M3/M4). Crawling (`crawler/crawler.py`) never touches the database. Persistence
(`services/career_crawl.py`) reuses `ingest_jobs`, so identity, dedupe, change
history and "never close on a failed fetch" are the same as for ATS jobs.
`raw_data` keeps `extraction`, `page_url` and, for JSON-LD, `hiring_organization` and `valid_through`.

## JavaScript pages

A page counts as needing JavaScript when it has no JobPosting JSON-LD, little
visible text, and either a "JavaScript required" notice, an empty SPA mount point
(`#root`, `#app`, `#__next`…) or a script-only body.

- When `crawler.js_rendering` is on (the default) and Playwright is installed, the
  page is rendered in headless Chromium. At most `max_rendered_pages_per_source`
  pages are rendered per source.
- Otherwise the source is recorded as `js_required`.

Rendering happens only after the page URL itself has passed robots.txt and SSRF
checks. Inside the browser:

- every request must go to a public http(s) host; anything else is aborted;
- images, media and fonts are not loaded, downloads are refused and service workers are blocked;
- a 401, 403 or 429, or a bot challenge, on the rendered page means `blocked`;
- the final URL is SSRF-checked and robots-checked, and the HTML size is capped.

Install the browser: `python -m playwright install chromium-headless-shell`.

## Safety controls

| Control | Where |
|---|---|
| http(s) only, public host names, every resolved IP must be global (no localhost/private/link-local), checked on every redirect hop | `SafeFetcher.check_url` (M5), also before the robots check |
| robots.txt per host (`GlobalJobEngine` agent). 404 → allowed; 401/403 → nothing allowed; any other failure → host not crawled | `SafeFetcher` |
| Redirect cap (`max_redirects`), size cap (`max_page_bytes`, streamed), non-HTML refused | `SafeFetcher`, `HttpClient` |
| Per-host delay (`request_delay_seconds`, default 3 s), timeout, at most 1 retry (5xx/network only) | crawler `HttpClient` |
| `max_pages_per_source` (20), `max_depth` (3), `max_sources_per_run` (25), `max_dry_run_sources` (5) | `CrawlerConfig` |
| 401/403/429 or a challenge marker (Cloudflare, reCAPTCHA, hCaptcha, PerimeterX, Incapsula, DataDome…) stops that site with status `blocked`; never retried around | `crawler.py` |
| Identifiable user agent from `http.user_agent` | `HttpClient`, renderer |
| One site's failure never stops the others; one crawl run at a time | `CareerCrawlService` |

## Outcomes

`company_career_sources.last_crawl_status` takes one of these values: `succeeded`,
`empty`, `blocked`, `robots_disallowed`, `js_required`, `unsafe_url`, `failed`.

- For anything other than `succeeded` or `empty`, `last_error` holds the reason
  and `last_successful_fetch_at` is left unchanged.
- Jobs already found before a block mid-crawl are still ingested, because they are real observations.
- Nothing is ever closed, because a missing posting proves nothing.

Each run is recorded in `job_discovery_runs` (`run_type = career_crawl`) with
per-source statuses, and there is one `system_execution_logs` row per source.

## Usage

```powershell
python scripts/crawl_careers.py sources
python scripts/crawl_careers.py preview https://example.com/careers   # nothing stored
python scripts/crawl_careers.py run --dry-run                          # <= 5 sources, nothing stored
python scripts/crawl_careers.py run --limit 10
python scripts/crawl_careers.py rules <source-id> '{"job_link_selector": "a.job-link", "title_selector": "h1"}'
```

API:

- `GET /api/crawler/sources?crawl_status=`
- `PUT /api/crawler/sources/{id}/rules`
- `POST /api/crawler/preview` with body `{url, rules?}`
- `POST /api/crawler/runs` with body `{source_ids?, company_id?, dry_run?, limit?}`. Dry runs are synchronous; real runs go to the background.
- `GET /api/crawler/runs`

Exit codes: 0 ok, 1 failed, 2 bad config, 3 partial, 4 refused (a run is already active).

## Live check (2026-12-04, previews only — nothing stored)

All the career_page sources discovered in M5 are still `pending_review`, so they were
previewed, not crawled into the DB (persistence is covered by the integration tests).

| Site | Result |
|---|---|
| adcellerant.com/career-job-listing + rule `job_link_selector: a[href*="/careers-job-listing/co/"]` | `succeeded`: 2 jobs via JSON-LD on detail pages (title, Remote, posted date), 3 pages |
| same, no rules | `empty`: posting links are labelled "View", so the generic strategy does not follow them (by design) |
| acko.com/careers | followed "See open positions", rendered the JS shell with Playwright; jobs are in an iframe from careers.kula.ai → `empty` + hint |
| almabase.com/careers | `empty` + hint `ashby/Almabase` (embedded ATS board) |
| angaza.com/careers | `empty`; openings are linked on angaza.applytojob.com → hint |
| alphasights.com, accredible.com | `robots_disallowed` (no page fetched) |
| acumenci.com | robots.txt unavailable → not crawled |
| artsy.net/jobs | 403 → `blocked` |
| amagi.io, articulate.com | `empty` (no postings in the HTML) |

Hints (`ats_hints` in the crawl summary) point at boards that an ATS adapter or a
manual review should handle. Off-host pages are never fetched.

## Limitations

- Generic HTML extraction is deliberately narrow. Sites without JSON-LD whose
  posting URLs don't look like postings need CSS rules.
- Rendering uses the page's own scripts. Many SPA career pages load jobs from an
  ATS iframe or an API on another host; those are better added as an ATS source (M4/M5 detection).
- DNS is checked before each request. With Playwright, Chromium resolves names
  itself, so a DNS-rebinding host could still differ in theory. Requests are
  re-checked per URL, not per connection.
- Off-host boards (embedded iframes, "current opportunities" links) are only reported as
  `ats_hints`; they are not followed.
- `validThrough` is stored in `raw_data` but not acted on (job lifecycle is M8).
