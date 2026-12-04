# Excel reports and Gmail digests (M11)

Reports are built from the PostgreSQL data the engine has collected and matched. Nothing is
invented: a value the source did not state stays an empty cell. Delivery uses plain Gmail SMTP
with a Google App Password: no Gmail API, no paid email provider, no MCP server.

## Quick start

```powershell
python scripts/reports.py generate              # write reports/job_report_YYYYMMDD_HHMMSS.xlsx
python scripts/reports.py email-status          # is email configured? (addresses masked)
python scripts/reports.py test-email            # send a short test message
python scripts/reports.py digest --dry-run      # show the digest that would be sent
python scripts/reports.py digest                # generate today's report and email it
python scripts/reports.py send latest --force   # email the latest report again
python scripts/reports.py list                  # recent reports and delivery status
```

Exit codes: `0` ok (including "skipped: already sent"), `1` failed (generation or delivery),
`2` configuration error (`email-status` when not configured).

## The workbook

Files go to `reports/` (`reports.output_dir`) as `job_report_<local timestamp>.xlsx`. Existing
files are never overwritten: a name collision gets a `_2`, `_3`, … suffix, and the workbook is
written to a temporary file and renamed only when complete. `reports/` is git-ignored.

| Sheet | Contents |
|---|---|
| Summary | Always first: generation time, time zone, profile, high-match threshold, windows, and one line per sheet with its row count. Empty sheets are listed with "(sheet omitted)"; capped sheets say "Truncated: first N of M rows". |
| Top Matches | Latest Claude/rule evaluation per active job for the active profile, excluding `poor_match`, best first (`reports.top_matches_limit`). Adds the explanation, missing required skills and evaluation time. |
| New Jobs | Active, non-duplicate jobs first seen in the last `reports.new_jobs_hours` (default 24). |
| All Jobs | Every active, non-duplicate job (capped at `reports.max_rows_per_sheet`). |
| Companies | Registry with website, careers page, review status, discovery source, career-source count, active jobs. |
| Closed Jobs | Jobs that expired/closed in the last `reports.closed_jobs_days`. |
| Applications | Applications you tracked manually (status, dates, notes, links). |

Job columns: title, company, location, country, remote type, employment type, experience
min/max (years), salary min/max, currency, period, posted, first seen, application URL,
posting URL, source (ATS or "Career page"), plus match score and recommendation when evaluated.
Experience and salary are separate numeric columns so they sort and filter correctly.

Formatting: bold, coloured, frozen header row; auto-filter on every sheet; column widths sized
to the content (capped); dates as `yyyy-mm-dd hh:mm` in `reports.timezone`; scores `0.0`.
Only `http(s)` URLs become clickable links.

### Untrusted content

Job titles, company names, notes and URLs come from external sites. Every text cell is
sanitised: a value starting with `=`, `+`, `-`, `@`, tab or carriage return is stored as text
with a leading apostrophe, so it can never run as a formula (spreadsheet/CSV injection).
XML-illegal control characters are removed and text over Excel's 32,767-character limit is
truncated with a visible marker. The workbook contains no formulas at all.

## Email

### Gmail setup

1. Turn on 2-Step Verification for the Google account that will send.
2. Create an App Password (Google Account → Security → App passwords). Google shows it as
   four groups of four letters; spaces are ignored.
3. Add to `.env` (git-ignored; never commit it):

```dotenv
SMTP_USERNAME=you@gmail.com
SMTP_APP_PASSWORD=abcdefghijklmnop
EMAIL_RECIPIENTS=you@gmail.com
# optional, defaults to SMTP_USERNAME
EMAIL_SENDER=
```

4. Check and test:

```powershell
python scripts/reports.py email-status
python scripts/reports.py test-email
```

Host, port and TLS mode live in `config/settings.yaml` (`email:`): `smtp.gmail.com`, `587` with
STARTTLS (default) or `465` with `security: ssl`. Certificates are verified; there is no
plain-text fallback. The configuration is validated before any connection: missing or
malformed username, app password (Gmail: 16 letters, so a normal password is rejected early),
sender or recipients, and port/TLS mismatches are reported by name.

### Digest content

Subject: `[Job Engine] 2026-12-05: 12 new jobs, 3 high matches`. The plain-text and HTML parts
contain the report time and time zone, the number of new jobs, the number of high-match jobs
(score ≥ `reports.high_match_min_score`, default the `good_match` threshold, 65), the top
matches (title, company, location, score, link), verified sources whose last fetch failed and
discovery runs that failed in the last 24 h, and the workbook as an attachment. All values are
HTML-escaped in the HTML part.

### Reliability

- **No duplicates.** A report that has a `sent` delivery is not sent again unless `--force`
  (API: `"force": true`). `digest` also skips when today's (local date) digest was already sent.
  A PostgreSQL advisory lock serialises generation and sending, so two concurrent runs cannot
  both send.
- **Everything is recorded.** `reports` holds every generation (failed ones with the error);
  `report_deliveries` holds every attempt (`sent`/`failed`, recipients, subject, attachment size,
  error). Both also write `system_execution_logs` rows (`component = reports`).
- **Failure keeps the workbook.** If SMTP fails, the file stays in `reports/`, the failure is
  recorded, and the next `send` is allowed (only a `sent` delivery blocks re-sending).
- **Attachment limit.** Gmail rejects messages over 25 MB after base64 encoding. A workbook
  larger than `email.max_attachment_mb` (default 18) is not attached; the email says so and gives
  the file's location.
- **Dry run.** `--dry-run` (API `"dry_run": true`) prints the exact email (or row counts for
  `generate`) and writes no file, no row and no email.
- **Secrets.** The app password is a `SecretStr` until `SMTP.login`, is scrubbed from every
  error message and never logged, stored or returned. `GET /api/reports/email-status` and the
  delivery records show masked addresses only (`ja***@gmail.com`).

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/reports?limit=&offset=` | Recent reports with deliveries |
| POST | `/api/reports` | `{}` generate; `{"send": true}` generate + email (daily guard); `{"dry_run": true}` preview; `"force": true` overrides the guard |
| GET | `/api/reports/{id}` | One report with its deliveries |
| GET | `/api/reports/{id}/download` | The `.xlsx` file (only from inside `reports/`) |
| POST | `/api/reports/{id}/send` | `{"force": bool, "dry_run": bool}` |
| POST | `/api/reports/test-email` | `{"dry_run": bool}` |
| GET | `/api/reports/email-status` | Configured? problems, masked addresses, never the password |

Sending runs inside the request, bounded by `email.timeout_seconds`.

## Configuration (`config/settings.yaml`)

```yaml
reports:
  output_dir: reports
  timezone: Asia/Kolkata
  top_matches_limit: 100
  new_jobs_hours: 24
  closed_jobs_days: 30
  max_rows_per_sheet: 20000
  high_match_min_score: null   # null = matching.recommendation.good_match
  digest_top_matches: 10
email:
  enabled: true
  smtp_host: smtp.gmail.com
  smtp_port: 587
  security: starttls
  timeout_seconds: 30
  subject_prefix: "[Job Engine]"
  max_attachment_mb: 18
```

## Limitations

- Scheduling (a daily run) is not part of M11; run `digest` yourself or wait for M12.
- Real Gmail delivery needs your App Password in `.env`; the automated tests mock SMTP.
- `pandas` is pinned to 2.3.3: on the development machine Windows Application Control blocks a
  native module in the pandas 3.x wheels.
- Large inventories are capped per sheet (`max_rows_per_sheet`) and the Summary sheet says so.
