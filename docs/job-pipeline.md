# Job Normalization, Deduplication and Lifecycle (M8)

Every ingestion path uses the same pipeline. ATS collection (M3/M4) and the career-page crawler (M7) both run it:

```
collector -> CollectedJob DTO -> normalize_job -> ingest_jobs (upsert + history)
          -> after_ingest: lifecycle.record_observation -> dedupe.Deduplicator
```

`services/pipeline.py::after_ingest` runs in the same transaction as the upsert,
one transaction per source.

## Normalization rules (`services/job_normalizer.py`, `services/normalization.py`, `services/geo.py`)

Normalization uses only what the source states. Nothing missing is inferred:
salary, experience, location and eligibility are never guessed. Published values
(`title`, `location`, `source_url`, `external_job_id`, `description`) are stored as
published. The rules fill *derived* columns. Anything dropped or rewritten is
recorded in `raw_data["_normalization"]` together with the original value.

| Field | Rule |
|---|---|
| title | Whitespace collapsed and control characters removed. **`normalized_title`** is a comparison key: case-folded, gender markers `(m/w/d)` and requisition ids / `[R-123]` removed, abbreviations expanded (`Sr.`→senior, `Jr`→junior, `Engg`→engineer, `Dev`→developer, `SDE`→software development engineer, `II`→2…), `back-end`/`full stack` joined, punctuation dropped (C++, C#, .NET kept). |
| company / domain | Company identity comes from the source's company (M5 `company_match_key`/`company_domain`); jobs never cross companies. |
| location | A single "City, State, Country" string fills city/state/country **only if its last part is a recognized country**. Multi-location strings ("Pune \| Mumbai", "Pune or Mumbai") and "Remote, India" (country only) are handled conservatively. Country names, aliases and ISO codes map to one canonical name (USA→United States, IN→India…); unknown values are kept as written. Indian city spellings are canonicalized (Bangalore→Bengaluru, Gurgaon→Gurugram, Poona→Pune…). |
| remote | Taken from the source value, then from an explicit "remote"/"hybrid" in the location, then from the title ("(Remote)", "- Remote"). Otherwise `unknown`. |
| employment type | Taken from the source's label. Only when the source gives none: explicit title words (Intern, Part-time, Contract). |
| experience | Taken from the stated range (min > max is dropped). Otherwise parsed from the description only when it is explicit ("3-5 years", "5+ years", "at least 2 years") **next to the word "experience"**. Several different requirements count as ambiguous, so the field stays empty. |
| salary | Explicit structured values only. 0 means not stated. min > max is dropped and noted. The currency is ISO-4217 upper-case. Period and currency are cleared when there is no amount. Salaries are never parsed from free text. |
| description | HTML is kept in `description`. `description_text` is safe plain text: scripts, styles and iframes are removed and block structure is kept. |
| URLs | `source_url` is cleaned (http(s), fragment removed). **`canonical_url`** is https, without `www.`, tracking parameters (`utm_*`, `gh_src`…) or fragment, with a sorted query. `application_url` must be a public http(s) URL; `mailto:`/`javascript:` are dropped and noted. |
| posted date | Timezone-aware, converted to UTC. Dates more than one day in the future or before 2000 are dropped and noted. |
| text | NUL and control characters are removed (PostgreSQL rejects NUL). |

`normalize_job` is idempotent: normalizing twice gives the same result.

## Deduplication precedence (`services/dedupe.py`)

Jobs of different companies are **never** related. In order:

1. **Source + external ID.** The DB has a unique index per source. With no ID, `(source, source_url)` is unique.
2. **Canonical URL within a source.** A posting whose canonical URL matches exactly one existing row of the same source, with no conflicting external ID, *is* that row. This covers a changed tracking parameter, `www.`, or an ID that appeared later (the ID is then adopted). Two IDs on one URL (a listing page publishing several postings) stay two rows.
3. **Canonical source/application URL across sources** of the same company → `linked`. Example: the careers page's Apply link equals the Greenhouse posting URL. URLs shared by several postings of one source (a generic `/apply`, a listing page) are ignored.
4. **Content hash.** Identical normalized title + description + location + employment/remote type at the same company → `linked`. Without a description on both jobs, the hash is weak and yields only a `candidate`.
5. **Same normalized title + same location** with different content → `candidate`.
6. **Similar title** (token Jaccard ≥ `dedupe.similarity_threshold`, default 0.85) + same location → `candidate`. "Senior Java Developer" vs "Java Developer" scores 0.67, so no relation is suggested. Unknown locations never count as equal.

Linking never merges or deletes rows. The later-seen job gets `duplicate_of_job_id`
pointing at the earliest job of the group; groups are re-rooted when needed. Each
relation is recorded in `job_duplicates` with method, status, score and a reason
(the matching URL, hash or titles), and in the job's history (`duplicate_linked`).
Review actions are `confirm` (a candidate becomes linked), `reject` (a candidate
is never suggested again) and `unlink` (an automatic link is undone, recorded as
`duplicate_unlinked`).

## Lifecycle and closure rules (`services/lifecycle.py`)

- `first_seen_at` is set on insert. `last_seen_at` only moves forward. Every observation resets `missed_fetch_count` to 0.
- Meaningful field changes go to `job_source_history` (`created`, `updated`,
  `reopened`, `expired`, `duplicate_linked`, `duplicate_unlinked`, `normalized`).
  Descriptions are tracked through `content_hash`.
- A job is set to **`expired`** only when **all** of these hold:
  - the source fetch succeeded **and was complete**:
    - ATS: no skipped postings, and the provider did not truncate the list (Workday paging caps set `complete=False`);
    - crawler: status `succeeded`, no page limit reached, no failed or unrendered pages, no skipped postings;
  - the fetch returned at least one job, and did not drop more than
    `max_missing_fraction` (50%) of the source's active jobs at once. Such drops
    look like a broken page or API and are not counted;
  - the job was absent from `closure_min_missed_fetches` (3) such fetches in a row;
  - `closure_grace_days` (7) have passed since `last_seen_at`.
- Failed, blocked, partial and suspicious fetches never count, so they never close anything.
- Expired jobs keep their history (`expired` entry with reason, miss count and last-seen time).
- When a source lists an expired job again, it becomes active with a `reopened` entry.
- Archived jobs are a local decision and are never re-opened or compared.

## Reprocessing (`services/job_maintenance.py`, `scripts/maintain_jobs.py`)

- `normalize` re-applies the rules to stored rows and rewrites only the derived
  columns. It never erases a known value with "unknown", and records each change as `normalized` history.
- `dedupe` runs the layered detection company by company.
- Modes:
  - `report` (default): compute and show counts and samples, write nothing;
  - `dry_run`: process, then roll back each batch;
  - `apply`: commit batch by batch.
- Batches are bounded: keyset pagination by id (by company for dedupe), each batch in its own transaction.
  - `--max-batches` stops early and prints `next_cursor`.
  - `--after <cursor>` resumes from there.
- Both operations are idempotent: a second `apply` changes nothing.

```powershell
python scripts/maintain_jobs.py status
python scripts/maintain_jobs.py normalize                 # report only
python scripts/maintain_jobs.py normalize --apply
python scripts/maintain_jobs.py dedupe --apply --batch-size 50
python scripts/maintain_jobs.py duplicates --status candidate
python scripts/maintain_jobs.py resolve <duplicate-id> confirm|reject|unlink --note "..."
```

API:

- `GET /api/jobs/duplicates?status=candidate`
- `POST /api/jobs/duplicates/{id}/resolve` with body `{action, note}`
- `GET /api/jobs/{id}/history`
- `GET /api/jobs/maintenance/status`
- `POST /api/jobs/maintenance/{normalize|dedupe}` with body `{mode, batch_size, max_batches, after}`

## Migration `eefeb0abaf19`

- `jobs.canonical_url` gets an index with `company_id`.
- `jobs.duplicate_of_job_id` is a self FK (RESTRICT) with a CHECK that a job is never its own duplicate.
- `jobs.missed_fetch_count` is `>= 0`.
- New index `(company_id, normalized_title)`.
- New table `job_duplicates`: pair unique, `distinct_jobs` CHECK, score 0–1, `updated_at` trigger.
- `job_source_history.change_type` += `duplicate_linked`, `duplicate_unlinked`, `normalized`.
- Existing rows keep `canonical_url` NULL until `maintain_jobs.py normalize --apply`
  runs or their source observes them again.

## Live check (2026-12-04, test database)

Real public boards (Workable `huggingface`, Recruitee `bunq`) were collected twice
through the full pipeline:

- the first run inserted 25 jobs, the second left all 25 unchanged;
- a normalization report afterwards found 0 changes, because ingest already normalizes;
- all 25 jobs have a canonical URL and a country, and 20 have a city;
- 2 jobs have an experience range parsed from explicit text;
- dedupe found no relations: "… – US Remote" and "… – EMEA Remote" variants of one role correctly stayed separate.

The data was removed afterwards. The dev database had no stored jobs to reprocess.

## Known limitations

- Experience parsing is English-only and needs the word "experience" nearby.
- Salaries in free text are not parsed (deliberately).
- City aliases cover major Indian cities only. Other cities are stored as written.
- Dedupe compares jobs within one company. The same role posted by a recruiter
  under another company name is not detected.
- When a source rotates its URLs and has no IDs, a job can look new. Content-hash
  linking then catches it if the description is unchanged.
- Reprocessing loads one company's jobs at a time for dedupe. Very large
  companies (thousands of active jobs) make that step slower (O(n²) per company).
- Closure needs scheduled, repeated collections (M12) to take effect.
