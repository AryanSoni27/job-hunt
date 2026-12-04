# Company Discovery (M5)

Builds the registry of companies and their official career pages / ATS boards.
**No job listings are collected here**: job collection (M3/M4) only uses
`verified` ATS sources of `verified`, active companies.

## Sources

| Source | Kind | How |
|---|---|---|
| CSV import | user-provided list | `POST /api/companies/import-csv` or `scripts/discover_companies.py import-csv` |
| `hiring-without-whiteboards` | public curated GitHub list (MIT) | one request to `raw.githubusercontent.com/poteto/hiring-without-whiteboards/main/README.md` (no robots.txt on that host) |
| Manual | API | `POST /api/companies`, `POST /api/companies/{id}/sources` |
| Existing companies | PostgreSQL | careers/ATS detection runs over registered companies |

Not used: paid company databases, paid search APIs, LinkedIn/Crunchbase scraping.
`remoteintech/remote-jobs` was evaluated but now stores one file per company
(thousands of requests), so it is not included. New directory sources implement
`discovery/base.py::DiscoverySourceAdapter` and register in `discovery/__init__.py`.

### CSV format

Header names are case/separator-insensitive with aliases; only a name column is required.

```csv
name,website,careers_url,industry,country,headquarters,description
Acme Software,https://acme-software.com,https://acme-software.com/careers,Software,India,Pune,...
```

Aliases: `company`, `company name` → name; `url`, `homepage`, `domain` → website;
`careers`, `careers page`, `jobs url` → careers_url; `hq`, `location`, `city` →
headquarters; `sector`, `category` → industry; `size`, `employees` → company_size.
Limits: `discovery.max_csv_bytes` (5 MB) and `discovery.max_csv_rows` (5000).

## Fields extracted

name, official website + domain, careers URL, description, industry, company size,
headquarters location (kept as written), country — only when the source states
them. Missing values stay `NULL`; nothing is inferred.

## Validation, normalization and duplicates

- **Name check** (`utils/text.py::company_name_problem`): rejects blank, URL-like,
  digit-only, generic ("Careers", "Jobs", "N/A"…), > 150 chars or sentence-like names.
- **Domain** (`utils/urls.py::company_domain`): lower-case, IDNA, no `www.`,
  `careers.`/`jobs.` sub-domains folded into the parent; IP literals, localhost and
  reserved TLDs rejected; social/aggregator hosts (LinkedIn, GitHub, Crunchbase…)
  and ATS hosts are **never** treated as a company website. No public-suffix list
  is bundled, so other sub-domains are kept as-is.
- **Name key** (`company_match_key`): normalized, punctuation removed, trailing legal
  forms dropped ("Acme Software Pvt. Ltd." ≡ "acme software").
- **Matching order**: same domain → same company; else same name key:
  - a single name-only record gains the domain;
  - same name but another domain → a *new* record, `pending_review`, with a
    "Possible duplicate" note;
  - no domain and several same-name companies → `conflict`, nothing written.
- **Never overwrite**: a match only fills empty fields; differing values are kept
  in the provenance record and reported (`kept existing values for …`).
- **Provenance**: `company_discovery_records` stores one row per (company, source,
  reference) — e.g. `csv:companies.csv#row5` or the list URL + line number — with
  the raw entry and the discovery run id. Re-importing the same list adds nothing.

## Review status

`companies.review_status` and `company_career_sources.review_status` ∈
`pending_review | verified | rejected`.

| Origin | Company | Source |
|---|---|---|
| Manual API | verified | verified (manual) |
| CSV import | pending_review (verified with `mark_verified=true`) | ATS board: verified only if the company is verified; careers page: pending_review |
| Public directory | pending_review | pending_review |
| Detection | unchanged | single ATS board on a verified company → verified; several boards, unverified company or custom careers page → pending_review |

Companies that existed before M5 were manual and were migrated as `verified`.

## Careers page / ATS detection

`services/career_detection.py` (network) + `services/ats_detection.py` (pure):

1. A listed careers URL on a known ATS host is recognised without any request.
2. Otherwise, for companies with a website domain: fetch `robots.txt` (404 = allowed,
   401/403 = nothing allowed, other errors = company skipped), the homepage, up to two
   same-site links whose text/path mentions careers/jobs/join us, then
   `discovery.career_paths` (`/careers`, `/jobs`, `/company/careers`, `/about/careers`,
   `/join-us`), at most `detection_max_pages_per_company` (5) pages.
3. A board is recorded when a page redirects to, links, frames or embeds (script
   config) a recognised board URL. Recognised: Greenhouse (incl. embed `?for=`),
   Lever, Ashby, Workable, Recruitee, Personio, Teamtailor, Workday
   (`tenant.wdN/site`), SmartRecruiters (recorded, never collected). Identifiers are
   validated with the same adapter rules as collection.
4. If no board: the first page that loads, is not a redirect back to the homepage and
   has careers/jobs in its title/headings becomes a `career_page` source (for the M7
   crawler). Cross-domain careers pages get a review note.

Safety: http(s) only; every host and redirect hop must resolve only to public IPs
(SSRF protection, redirects followed manually); 3 MB page cap; per-host delay,
retries and User-Agent from `http:` settings. Sources are never moved between
companies (`conflict`).

## API

| Method | Path | Notes |
|---|---|---|
| GET | `/companies` | `q`, `review_status`, `is_active`, `discovery_source`, `has_sources`, `limit` ≤ 200, `offset` |
| GET | `/companies/{id}` | with career sources and provenance |
| POST | `/companies` | manual add (verified); 409 with `company_id` if it already exists |
| PATCH | `/companies/{id}` | correct fields, `review_status`, `review_notes`, `is_active`; 409 on domain clash |
| GET/POST | `/companies/{id}/sources` | add `{url}` or `{provider, board_identifier}`; 409 if owned by another company |
| PATCH | `/career-sources/{id}` | `is_active`, `review_status`, `board_identifier` |
| POST | `/companies/import-csv` | raw CSV body (`Content-Type: text/csv`), `filename`, `dry_run`, `mark_verified` |
| GET | `/discovery/sources` | directory sources |
| POST | `/discovery/runs` | `{source, limit, dry_run}` |
| POST | `/discovery/detect-careers` | `{company_ids?, limit?, include_with_sources?, dry_run?}`; real runs → 202 `{run_id}` (background); dry runs ≤ 5 companies, synchronous |
| POST | `/companies/{id}/detect-careers` | one company, `dry_run` optional |
| GET | `/discovery/runs` | company import/discovery/detection runs |

There are no bulk update or delete endpoints; companies and sources are deactivated
or rejected, never deleted. Dry runs execute the real logic in a rolled-back
transaction.

## CLI

```powershell
python scripts/discover_companies.py sources
python scripts/discover_companies.py import-csv data/companies.csv --dry-run
python scripts/discover_companies.py run hiring-without-whiteboards --limit 100
python scripts/discover_companies.py detect --limit 20
```

Exit codes: 0 ok, 1 failed, 2 config error, 3 partial.

## Live check (2026-12-04)

`hiring-without-whiteboards` (limit 40): 40 companies inserted as pending_review,
18 careers sources from listed URLs. Detection on 8 of them: 1 Personio board,
4 careers pages (one on another domain after an acquisition, flagged), 3 not found
(one because robots.txt disallows everything).

## Limitations

- No public-suffix list: `shop.acme.co.uk`-style sub-domains are kept as separate domains.
- Detection reads only a few static HTML pages; boards loaded purely by JavaScript
  at runtime are not seen (M7 may use Playwright for registered pages).
- Unsupported ATS hosts (Rippling, BambooHR, Lever EU…) are not recorded as boards;
  such companies stay without a source unless their careers page is found.
- Only one public directory adapter so far; other lists can be imported as CSV.
