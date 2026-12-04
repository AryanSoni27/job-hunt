# Global Job Discovery Engine

A local-first engine for discovering jobs worldwide.

- **M1** — backend foundation: FastAPI app, PostgreSQL connectivity, configuration,
  logging, Alembic, DB health-check script, tests.
- **M2** — database schema: 13 tables for candidates, skills, companies, ATS sources,
  jobs, history, matching, applications and execution logs, plus reference-data seed.
  See [docs/database-design.md](docs/database-design.md).
- **M3** — Greenhouse, Lever and Ashby job collection. See [docs/ats-integrations.md](docs/ats-integrations.md).
- **M4** — Workable, Recruitee, Personio, Teamtailor (supported), Workday (partial), SmartRecruiters (unsupported: robots.txt). Same doc.
- **M5** — Company discovery: CSV import, public directory source, de-duplication with provenance, review status, careers/ATS detection. See [docs/company-discovery.md](docs/company-discovery.md).
- **M6** — Search-engine discovery (DuckDuckGo via ddgs / HTML fallback): cached, paced, stop-on-block queries; classified leads resolved into the registry as pending_review. See [docs/search-discovery.md](docs/search-discovery.md).
- **M7** — Custom career-page crawler: JSON-LD / per-site CSS rules / conservative generic HTML extraction, optional Playwright rendering for JS shells, robots.txt + SSRF + size/depth/page limits, blocked pages recorded never bypassed; jobs go through the common ingest pipeline. See [docs/career-crawler.md](docs/career-crawler.md).
- **M8** — Centralized normalization (titles, locations, remote, employment, explicit experience/salary, URLs, dates), layered conservative deduplication with audit (`job_duplicates`), closure only after repeated complete fetches + grace period, bounded idempotent reprocessing. See [docs/job-pipeline.md](docs/job-pipeline.md).
- **M9** — Candidate profile API + JSON/YAML import with an audit trail; two-stage matching: deterministic Python screening (excluded jobs keep their reasons) and Claude Code CLI evaluation (subscription, no API key) in validated, cached, resumable batches with configurable transparent scoring. See [docs/matching.md](docs/matching.md).
- **M10** — React dashboard (overview, new/all jobs with URL filters, job detail with match explanation and history, best matches, companies, ATS providers, manual application tracking, job history, analytics, settings) plus the read/aggregate API behind it. See [docs/dashboard.md](docs/dashboard.md).
- **M11** — Excel reports (Pandas + OpenPyXL: Summary, Top Matches, New/All/Closed Jobs, Companies, Applications; timestamped, never overwritten, formula-injection safe) and Gmail SMTP digests with an App Password (validated config, test email, dry run, duplicate guard, delivery records). See [docs/reporting.md](docs/reporting.md).
- **M12** — Daily pipeline (discovery → ATS + career pages → normalize/dedupe → lifecycle → screening → Claude matching → Excel report → Gmail digest) with per-stage records, failure isolation, bounded retries, a single-run lock, resume, dry run, and a Windows Task Scheduler job at 08:00 Asia/Kolkata. See [docs/operations.md](docs/operations.md).

## Technology stack

| Area | Tools |
|---|---|
| Backend | Python 3.12+, FastAPI, Uvicorn, Pydantic, Pydantic Settings |
| Database | PostgreSQL (local only), SQLAlchemy 2.x, psycopg 3, Alembic |
| Support | PyYAML, python-dotenv, `logging` with rotating files, Pytest |
| Reports / email | Pandas, OpenPyXL, `smtplib` (Gmail SMTP + App Password) |
| Frontend | Node 20+, React 19, TypeScript, Vite, Tailwind CSS 4, shadcn/ui-style Radix components, Axios, Recharts, Vitest |
| AI | Claude Code CLI on an existing Claude Pro subscription (no API key) |

## Prerequisites

- Python 3.12+
- PostgreSQL running locally: a native install **or** Docker Desktop (see below)

All commands below run from the project root (`global-job-engine/`) in PowerShell.

## 1. Virtual environment and dependencies

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## 2. Environment configuration

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`.
Leave `DATABASE_URL` empty to build the URL from those values, or set a full
`postgresql+psycopg://...` URL to override them. `.env` is git-ignored.

Non-secret settings (app name, CORS origins, pool sizes, logging) live in
`config/settings.yaml`. Invalid or missing settings stop the app at startup with a
clear `ConfigurationError`.

## 3. Create the PostgreSQL database

**Option A — native PostgreSQL:**

```powershell
psql -h localhost -U postgres -c "CREATE DATABASE global_job_engine;"
```

**Option B — Docker** (uses the `DB_*` values from `.env`). Set `DB_HOST=127.0.0.1` (the
container binds IPv4 only; `localhost` may try IPv6 first and stall) and `DB_PORT=15432`
(avoids a native PostgreSQL on 5432 and Windows' reserved port ranges — check with
`netsh interface ipv4 show excludedportrange protocol=tcp`). The database is created automatically:

```powershell
docker compose up -d
```

## 4. Check database connectivity

```powershell
python scripts/check_db.py
```

Exit code `0` = connected, `1` = connection/query failed, `2` = invalid configuration.

## 5. Run migrations

```powershell
python -m alembic -c backend/alembic.ini upgrade head
```

Other commands:

```powershell
python -m alembic -c backend/alembic.ini revision --autogenerate -m "describe change"
python -m alembic -c backend/alembic.ini current
python -m alembic -c backend/alembic.ini downgrade -1
```

The database URL comes from the app settings; `alembic.ini` holds no credentials.

Then load reference data (supported ATS providers; safe to re-run):

```powershell
python scripts/seed_reference_data.py
```

Schema details, allowed status values and local reset steps: [docs/database-design.md](docs/database-design.md).

## 6. Start the API

```powershell
uvicorn job_engine.main:app --app-dir backend/src --reload
```

- Health: <http://127.0.0.1:8000/api/health>
- DB health: <http://127.0.0.1:8000/api/health/db> (503 when PostgreSQL is unreachable)
- OpenAPI docs: <http://127.0.0.1:8000/api/docs>

Logs go to the console and `logs/app.log` (rotating). Passwords and tokens are redacted.

## 7. Start the dashboard

```powershell
cd frontend
npm install
npm run dev        # http://127.0.0.1:5173 (API must be running)
```

`npm run lint`, `npm run typecheck`, `npm test` and `npm run build` check the frontend.
Details: [docs/dashboard.md](docs/dashboard.md).

## 8. Reports and email

```powershell
python scripts/reports.py generate        # reports/job_report_<timestamp>.xlsx
python scripts/reports.py test-email      # needs SMTP_USERNAME / SMTP_APP_PASSWORD / EMAIL_RECIPIENTS in .env
python scripts/reports.py digest          # generate + email (once per day unless --force)
```

Details and Gmail App Password setup: [docs/reporting.md](docs/reporting.md).

## 9. Daily pipeline

```powershell
python scripts/run_pipeline.py --dry-run     # what would run
python scripts/run_pipeline.py               # run all enabled stages now
python scripts/run_pipeline.py status        # recent runs
.\scripts\install_daily_task.ps1             # schedule it daily at 08:00 IST (Task Scheduler)
```

Operations (scheduler, logs, backup/restore, troubleshooting, recovery, privacy):
[docs/operations.md](docs/operations.md).

## 10. Tests

```powershell
pytest backend/tests/unit          # no database needed
pytest backend/tests/integration   # needs PostgreSQL from .env and `alembic upgrade head`
pytest                             # everything
```

Integration tests fail (they do not skip) when PostgreSQL is unreachable. Schema tests run in a
separate `<DB_NAME>_test` database that they create, migrate and roll back automatically.

## Project layout

```
config/settings.yaml          non-secret settings
backend/src/job_engine/       application package (api, config, database, models, utils)
backend/migrations/           Alembic environment and revisions
backend/alembic.ini
backend/tests/{unit,integration}
docs/database-design.md       schema, ER diagram, constraints, indexes
backend/src/job_engine/matching/   M9 screening, scoring, Claude CLI client, output validation
config/candidate_profile.example.json   profile import template
scripts/check_db.py  scripts/seed_reference_data.py
scripts/manage_profile.py  scripts/match_jobs.py   (M9)
scripts/reports.py  backend/src/job_engine/reporting/   M11 Excel + email
scripts/run_pipeline.py  scripts/install_daily_task.ps1  backend/src/job_engine/pipeline/   M12 daily pipeline
frontend/                     M10 React dashboard (src/pages, src/components, src/lib)
logs/  reports/  backups/   (git-ignored)
```
