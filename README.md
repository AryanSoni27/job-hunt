# Global Job Discovery Engine

A **local-first** job discovery engine. It finds companies, collects jobs from public ATS boards
(Greenhouse, Lever, Ashby, Workable, …) and company career pages, normalizes and de-duplicates them,
screens them against your candidate profile, ranks them with the **Claude Code CLI** (your Claude
subscription — no API key), and delivers a daily **Excel report** and **Gmail digest**. A React
dashboard lets you browse jobs, matches, companies and track your applications manually.

Everything runs on your own machine: PostgreSQL in Docker (or native), a FastAPI backend, a Vite
React frontend and a Windows Task Scheduler job that runs the pipeline every morning.

> It never applies to jobs automatically, never bypasses logins/CAPTCHAs/anti-bot protection, and
> respects robots.txt and rate limits.

---

## Contents

1. [Features](#features)
2. [Architecture](#architecture)
3. [Technology stack](#technology-stack)
4. [Prerequisites](#prerequisites)
5. [Quick start](#quick-start)
6. [Detailed setup](#detailed-setup)
7. [First run: from empty database to your first report](#first-run-from-empty-database-to-your-first-report)
8. [Daily pipeline and scheduling](#daily-pipeline-and-scheduling)
9. [Command reference](#command-reference)
10. [Configuration](#configuration)
11. [Testing](#testing)
12. [Project layout](#project-layout)
13. [Backup and restore](#backup-and-restore)
14. [Troubleshooting](#troubleshooting)
15. [Privacy and security](#privacy-and-security)
16. [Documentation index](#documentation-index)
17. [Development history (milestones)](#development-history-milestones)

---

## Features

- **Company discovery** — CSV import, public company directories, careers-page / ATS detection.
  Everything discovered starts as `pending_review`; only companies/sources you verify are collected.
- **Search discovery** (optional) — DuckDuckGo-based lead finding; results are leads, never jobs.
- **ATS collection** — Greenhouse, Lever, Ashby, Workable, Recruitee, Personio, Teamtailor
  (supported), Workday (partial).
- **Career-page crawler** — JSON-LD first, per-site CSS rules, conservative generic HTML, optional
  Playwright rendering for JavaScript-only pages; robots.txt + SSRF protection.
- **Normalization & de-duplication** — titles, locations, remote type, employment type, explicit
  salary/experience; conservative layered dedupe with an audit trail; jobs close only after repeated
  complete fetches.
- **Two-stage matching** — deterministic Python screening (with stored reasons), then Claude Code CLI
  evaluation in validated, cached, resumable batches with transparent scoring.
- **Dashboard** — overview, new/all jobs with filters, job detail with match explanation, best
  matches, companies, ATS providers, application tracking, history, analytics, settings.
- **Reports** — timestamped Excel workbooks (Summary, Top Matches, New/All/Closed Jobs, Companies,
  Applications), formula-injection safe; Gmail SMTP digest with the workbook attached.
- **Daily pipeline** — 10 stages with per-stage records, failure isolation, bounded retries, a
  single-run lock, resume, dry run, and a Task Scheduler job at 08:00 (Asia/Kolkata by default).

## Architecture

```
 company directories / CSV ─┐
 search leads (optional) ───┼─► companies & career sources (pending_review → verified by you)
                            │
 verified ATS boards ───────┼─► collectors ─┐
 verified career pages ─────┘   crawler ────┴─► ingest ─► normalize ─► dedupe ─► lifecycle
                                                                 │
 candidate profile ──► stage 1 screening (rules) ──► stage 2 Claude Code CLI ──► match scores
                                                                 │
                          PostgreSQL ◄───────────────────────────┘
                              │
        ┌─────────────────────┼──────────────────────┐
   FastAPI /api/*       Excel report (reports/)   Gmail digest
        │
   React dashboard (Vite, :5173)
```

## Technology stack

| Area | Tools |
|---|---|
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic v2, Pydantic Settings |
| Database | PostgreSQL 17 (local only), SQLAlchemy 2.x, psycopg 3, Alembic |
| Collection | requests, BeautifulSoup, Playwright (optional, headless Chromium), ddgs |
| Reports / email | pandas 2.3, openpyxl, `smtplib` (Gmail SMTP + App Password) |
| Frontend | Node 20+, React 19, TypeScript, Vite, Tailwind CSS 4, Radix UI, Axios, Recharts, Vitest |
| AI | [Claude Code CLI](https://docs.claude.com/en/docs/claude-code) on a Claude Pro/Max subscription (no API key) |
| Scheduling | Windows Task Scheduler (PowerShell install script) |

## Prerequisites

| Tool | Version | Needed for |
|---|---|---|
| [Git](https://git-scm.com/) | any | cloning |
| [Python](https://www.python.org/downloads/) | **3.12+** | backend, scripts |
| [Docker Desktop](https://www.docker.com/products/docker-desktop/) | recent | PostgreSQL (or install PostgreSQL 15+ natively) |
| [Node.js](https://nodejs.org/) | **20+** (with npm) | dashboard |
| [Claude Code CLI](https://docs.claude.com/en/docs/claude-code) | latest, logged in | AI matching (optional — everything else works without it) |
| Gmail account with 2-Step Verification | — | email digest (optional) |

The project is developed and scheduled on **Windows 11 / PowerShell**. The backend and dashboard
also run on macOS/Linux (use `source .venv/bin/activate` and `cp` instead of the PowerShell
equivalents); only the Task Scheduler script is Windows-specific (use cron elsewhere).

## Quick start

```powershell
git clone https://github.com/AryanSoni27/job-hunt.git
cd job-hunt

# 1. Python environment
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt

# 2. Configuration: copy, then edit .env (set DB_PASSWORD, DB_HOST=127.0.0.1, DB_PORT=15432)
Copy-Item .env.example .env
notepad .env

# 3. PostgreSQL in Docker
docker compose up -d

# 4. Database schema + reference data
python scripts/check_db.py
python -m alembic -c backend/alembic.ini upgrade head
python scripts/seed_reference_data.py

# 5. API (terminal 1)
uvicorn job_engine.main:app --app-dir backend/src --reload

# 6. Dashboard (terminal 2)
cd frontend
Copy-Item .env.example .env
npm install
npm run dev
```

Open <http://127.0.0.1:5173> (dashboard) and <http://127.0.0.1:8000/api/docs> (API docs).

Then continue with [First run](#first-run-from-empty-database-to-your-first-report).

---

## Detailed setup

All commands run from the repository root in PowerShell unless stated otherwise.

### 1. Clone

```powershell
git clone https://github.com/AryanSoni27/job-hunt.git
cd job-hunt
```

### 2. Python virtual environment and dependencies

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

If PowerShell refuses to run `Activate.ps1`, allow local scripts for your user once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` (or call `.venv\Scripts\python.exe` directly).

Optional — headless browser for JavaScript-only career pages:

```powershell
python -m playwright install chromium-headless-shell
```

> pandas is pinned to 2.3.x on purpose: on the original development machine, Windows Application
> Control blocks a native module of pandas 3.x. Keep the pin unless you know your machine allows it.

### 3. Environment file (`.env`)

```powershell
Copy-Item .env.example .env
```

Edit `.env`:

| Variable | Example | Notes |
|---|---|---|
| `DB_HOST` | `127.0.0.1` | Use `127.0.0.1` with Docker (the container binds IPv4 only) |
| `DB_PORT` | `15432` | Docker default in `docker-compose.yml`; `5432` for a native install |
| `DB_NAME` | `global_job_engine` | |
| `DB_USER` | `postgres` | |
| `DB_PASSWORD` | *your choice* | Required — Docker uses it to create the database |
| `DATABASE_URL` | *(empty)* | Optional full `postgresql+psycopg://…` URL; overrides the `DB_*` values |
| `SMTP_USERNAME` | `you@gmail.com` | Optional, for email |
| `SMTP_APP_PASSWORD` | 16-char App Password | Optional — **never** your normal Google password |
| `EMAIL_SENDER` | *(empty)* | Optional, defaults to `SMTP_USERNAME` |
| `EMAIL_RECIPIENTS` | `a@x.com,b@y.com` | Optional, comma-separated |

`.env` is git-ignored. Never commit it.

Non-secret settings live in [`config/settings.yaml`](config/settings.yaml) — see
[Configuration](#configuration). Invalid settings stop the app at startup with a clear
`ConfigurationError`.

### 4. PostgreSQL

**Option A — Docker (recommended):**

```powershell
docker compose up -d
docker compose ps        # STATUS should become "healthy"
```

This starts `postgres:17` as container `global-job-engine-db` on `127.0.0.1:${DB_PORT}` (default
15432) with a persistent volume, and creates the database from `.env`. Port 15432 avoids clashing
with a native PostgreSQL and with Windows' reserved port ranges (check them with
`netsh interface ipv4 show excludedportrange protocol=tcp`).

**Option B — native PostgreSQL 15+:**

```powershell
psql -h localhost -U postgres -c "CREATE DATABASE global_job_engine;"
```

and set `DB_HOST=localhost`, `DB_PORT=5432` in `.env`.

### 5. Check the connection, run migrations, seed reference data

```powershell
python scripts/check_db.py                               # exit 0 = connected
python -m alembic -c backend/alembic.ini upgrade head    # create/upgrade all tables
python scripts/seed_reference_data.py                    # ATS providers etc. (safe to re-run)
```

The seed only loads reference data — it never inserts companies, jobs or candidates.

### 6. Start the API

```powershell
uvicorn job_engine.main:app --app-dir backend/src --reload
```

- Health: <http://127.0.0.1:8000/api/health>
- Database health: <http://127.0.0.1:8000/api/health/db>
- Interactive API docs: <http://127.0.0.1:8000/api/docs>

Logs go to the console and `logs/app.log` (rotating, secrets redacted).

### 7. Start the dashboard

In a second terminal:

```powershell
cd frontend
Copy-Item .env.example .env     # VITE_API_BASE_URL=http://127.0.0.1:8000/api
npm install
npm run dev                     # http://127.0.0.1:5173
```

Production build: `npm run build` (output in `frontend/dist/`), preview with `npm run preview`.

### 8. Claude Code CLI (AI matching, optional)

Install and log in once, in the same Windows user account that runs the pipeline:

```powershell
npm install -g @anthropic-ai/claude-code
claude          # log in with your Claude subscription, then exit
claude -p "hi"  # should print a reply
```

The engine calls `claude -p` non-interactively, strips any API-key environment variables, disables
tools/MCP, and validates every answer. If the CLI is missing, not logged in or rate-limited, matching
tasks simply stay pending until the next run. To turn AI matching off, set `claude.enabled: false` in
`config/settings.yaml`.

### 9. Gmail digest (optional)

1. Turn on 2-Step Verification for your Google account.
2. Create an App Password: Google Account → Security → 2-Step Verification → *App passwords*.
3. Put `SMTP_USERNAME`, `SMTP_APP_PASSWORD` and `EMAIL_RECIPIENTS` in `.env`.
4. Test: `python scripts/reports.py email-status` then `python scripts/reports.py test-email`.

Details: [docs/reporting.md](docs/reporting.md).

---

## First run: from empty database to your first report

A fresh database has no companies, jobs or profile — the engine never invents data. Fill it in this
order:

**1. Create your candidate profile** — dashboard → *Settings*, or from a file:

```powershell
Copy-Item config/candidate_profile.example.json my_profile.json   # edit it (my_profile.* is git-ignored)
python scripts/manage_profile.py import my_profile.json --dry-run
python scripts/manage_profile.py import my_profile.json
python scripts/manage_profile.py list
```

**2. Add companies** — any of:

```powershell
python scripts/discover_companies.py sources                                    # available public directories
python scripts/discover_companies.py run hiring-without-whiteboards --limit 100
python scripts/discover_companies.py import-csv my_companies.csv --mark-verified  # your own list
python scripts/discover_companies.py detect --limit 20                          # find careers pages / ATS boards
```

Or add a company manually on the dashboard *Companies* page.

**3. Verify companies and sources** — on the dashboard *Companies* page, review the discovered
companies and their career sources and mark the ones you want as *verified*. Only verified sources
of verified companies are collected.

**4. Collect, match, report:**

```powershell
python scripts/run_pipeline.py --dry-run     # what would run
python scripts/run_pipeline.py               # everything, in order
python scripts/run_pipeline.py status        # per-stage results
```

or step by step:

```powershell
python scripts/collect_jobs.py               # ATS boards
python scripts/crawl_careers.py run          # custom career pages
python scripts/match_jobs.py screen          # stage 1 rules
python scripts/match_jobs.py evaluate --max-batches 2   # stage 2 Claude
python scripts/reports.py generate           # reports/job_report_<timestamp>.xlsx
```

Want to see what a board returns without touching the database?
`python scripts/collect_jobs.py --preview greenhouse:<board-name>`.

---

## Daily pipeline and scheduling

`scripts/run_pipeline.py` runs these stages in order:

| # | Stage | Does |
|---|---|---|
| 1 | `discovery` | public directories + careers/ATS detection (new items stay `pending_review`) |
| 2 | `search` | search-engine leads — **off by default** |
| 3 | `ats` | collect jobs from verified ATS boards |
| 4 | `crawl` | crawl verified career pages |
| 5 | `normalize` | bounded re-normalization + dedupe sweep |
| 6 | `lifecycle` | expire / reopen jobs, source health |
| 7 | `screening` | deterministic screening for the active profile |
| 8 | `matching` | Claude Code CLI on pending tasks only (results cached) |
| 9 | `report` | Excel workbook |
| 10 | `email` | Gmail digest, at most once per day |

A failing stage is recorded and the rest still run; transient errors are retried a bounded number of
times; only one run can be active at a time; reruns are idempotent. Every run and stage is stored in
`pipeline_runs` / `pipeline_stage_runs` and visible via `run_pipeline.py status` or
`GET /api/pipeline/runs`.

```powershell
python scripts/run_pipeline.py --stages ats,report,email   # only some stages
python scripts/run_pipeline.py --skip discovery,matching
python scripts/run_pipeline.py --resume                     # redo failed/partial stages of the last run
python scripts/run_pipeline.py --force-email                # resend today's digest
```

Exit codes: `0` succeeded · `1` failed · `2` configuration error · `3` partially succeeded ·
`4` another run is active.

### Schedule it daily (Windows Task Scheduler)

```powershell
.\scripts\install_daily_task.ps1 -WhatIf     # preview
.\scripts\install_daily_task.ps1             # register (08:00 India Standard Time, current user)
Start-ScheduledTask -TaskName GlobalJobEngine-Daily      # test now
Get-ScheduledTaskInfo -TaskName GlobalJobEngine-Daily    # LastTaskResult 0 or 3 = OK
.\scripts\install_daily_task.ps1 -Uninstall  # remove
```

Options: `-Time 07:30`, `-TimeZoneId "W. Europe Standard Time"`, `-TaskName MyTask`.
The computer must be on and you logged in; a missed run starts as soon as possible afterwards.
Each run writes `logs/pipeline/pipeline_<timestamp>.log` (kept 60 days).

On macOS/Linux, use cron instead, e.g.
`0 8 * * * cd /path/to/job-hunt && .venv/bin/python scripts/run_pipeline.py --scheduled --log-file auto`.

Full operations guide: [docs/operations.md](docs/operations.md).

---

## Command reference

All scripts accept `--help`. Most writing commands support `--dry-run`.

| Purpose | Command |
|---|---|
| DB connectivity | `python scripts/check_db.py` |
| Migrations | `python -m alembic -c backend/alembic.ini upgrade head` · `current` · `downgrade -1` |
| New migration | `python -m alembic -c backend/alembic.ini revision --autogenerate -m "change"` |
| Reference data | `python scripts/seed_reference_data.py` |
| Company discovery | `python scripts/discover_companies.py {sources\|import-csv FILE\|run SOURCE\|detect}` |
| Search discovery | `python scripts/search_discovery.py {plan\|run\|results}` |
| ATS collection | `python scripts/collect_jobs.py [--provider X] [--source-id ID] [--preview provider:board]` |
| Career-page crawl | `python scripts/crawl_careers.py {sources\|preview URL\|run\|rules}` |
| Job maintenance | `python scripts/maintain_jobs.py {status\|normalize\|dedupe\|duplicates\|resolve} [--apply]` |
| Candidate profile | `python scripts/manage_profile.py {list\|show\|import FILE\|export ID\|history ID\|deactivate ID}` |
| Matching | `python scripts/match_jobs.py {screen\|evaluate\|status\|results\|excluded\|show\|retry-failed\|rescore}` |
| Reports / email | `python scripts/reports.py {generate\|send ID\|send latest\|digest\|test-email\|email-status\|list} [--force]` |
| Daily pipeline | `python scripts/run_pipeline.py [run\|status] [--dry-run] [--stages ..] [--skip ..] [--resume]` |
| Scheduler | `.\scripts\install_daily_task.ps1 [-WhatIf] [-Uninstall]` |
| API | `uvicorn job_engine.main:app --app-dir backend/src --reload` |
| Dashboard | `cd frontend; npm run dev \| build \| lint \| typecheck \| test` |

## Configuration

[`config/settings.yaml`](config/settings.yaml) holds all non-secret settings, grouped by section:

| Section | Controls |
|---|---|
| `app`, `api`, `logging`, `database` | app name, `/api` prefix, CORS origins, log level/rotation, pool sizes |
| `http` | user agent, request delays, retries, timeouts, size limits |
| `collection`, `discovery`, `search`, `crawler` | collection limits, discovery sources, search pacing/limits, crawl depth/page limits, Playwright |
| `lifecycle`, `dedupe` | closure grace period / complete-fetch rules, dedupe thresholds |
| `matching`, `claude` | screening rules, score weights, Claude model/batch size/timeouts, `enabled` |
| `reports`, `email` | output folder, time zone, sheet limits, high-match threshold, SMTP host/port/security |
| `pipeline` | schedule time/zone, stage on/off switches, limits, retry attempts/backoff |

Secrets (database password, Gmail App Password) only ever go in `.env`.

## Testing

```powershell
pytest backend/tests/unit           # no database needed
pytest backend/tests/integration    # needs PostgreSQL from .env
pytest                              # everything (~570 tests)
python -m ruff check --select F,E9 backend/src backend/tests scripts   # optional lint (pip install ruff)

cd frontend
npm run lint; npm run typecheck; npm test; npm run build
```

Integration tests create, migrate and use a separate `<DB_NAME>_test` database automatically — your
real data is never touched. They **fail** (not skip) if PostgreSQL is unreachable. Network, Claude
and SMTP are always mocked: tests never fetch real sites, call Claude or send email.

## Project layout

```
.
├── backend/
│   ├── alembic.ini
│   ├── migrations/                 Alembic environment + revisions
│   ├── src/job_engine/
│   │   ├── main.py                 FastAPI app factory
│   │   ├── api/                    REST routers (/api/...)
│   │   ├── ats/                    one adapter per ATS provider + registry
│   │   ├── config/                 settings.yaml + .env → validated Settings
│   │   ├── crawler/                career-page extraction, Playwright renderer
│   │   ├── database/               engine, sessions, seed
│   │   ├── discovery/              company discovery sources
│   │   ├── matching/               screening, scoring, Claude CLI client, validation
│   │   ├── models/                 SQLAlchemy ORM models
│   │   ├── pipeline/               daily pipeline stages + runner
│   │   ├── reporting/              Excel writer, report data, email
│   │   ├── search/                 search providers + classification
│   │   ├── services/               ingest, normalization, dedupe, lifecycle, matching, reports, …
│   │   └── utils/                  logging (with redaction), URLs, text helpers
│   └── tests/{unit,integration}
├── config/
│   ├── settings.yaml               non-secret configuration
│   └── candidate_profile.example.json
├── docs/                           design and operations documentation
├── frontend/                       React + TypeScript dashboard (src/pages, src/components, src/lib)
├── scripts/                        CLI entry points (see Command reference) + Task Scheduler installer
├── docker-compose.yml              local PostgreSQL 17
├── requirements.txt
├── pytest.ini
├── .env.example
├── logs/  reports/  backups/       runtime output (git-ignored)
└── CLAUDE.md                       conventions for AI-assisted development
```

## Backup and restore

```powershell
$ts = Get-Date -Format yyyyMMdd_HHmmss
New-Item -ItemType Directory -Force backups | Out-Null
docker exec global-job-engine-db pg_dump -U postgres -d global_job_engine -Fc -f /tmp/backup.dump
docker cp global-job-engine-db:/tmp/backup.dump "backups\global_job_engine_$ts.dump"
docker exec global-job-engine-db rm /tmp/backup.dump
```

Restore (stop the API and make sure no pipeline run is active):

```powershell
docker cp backups\global_job_engine_<ts>.dump global-job-engine-db:/tmp/restore.dump
docker exec global-job-engine-db pg_restore -U postgres -d global_job_engine --clean --if-exists --no-owner /tmp/restore.dump
docker exec global-job-engine-db rm /tmp/restore.dump
```

How to verify a backup in a scratch database first: [docs/operations.md](docs/operations.md#5-backup-and-restore).
Backups contain personal data — keep them private (`backups/` is git-ignored).

## Troubleshooting

| Problem | Fix |
|---|---|
| `check_db.py` exit 2 | `.env` missing or invalid — the message names the setting. |
| `check_db.py` exit 1 / connection refused | `docker compose up -d`; use `DB_HOST=127.0.0.1` and the right `DB_PORT`. |
| Docker: "port is already allocated" or access denied | Choose another `DB_PORT` (outside Windows' excluded ranges), recreate with `docker compose up -d`. |
| `docker compose` says `DB_PASSWORD must be set` | Set `DB_PASSWORD` in `.env` (run from the repo root). |
| Alembic errors about missing tables | `python -m alembic -c backend/alembic.ini upgrade head`. |
| Dashboard shows "network error" | API not running on 127.0.0.1:8000, or `frontend/.env` points elsewhere. |
| `ats` / `crawl` stages "skipped: no verified sources" | Verify companies and sources on the dashboard Companies page. |
| `screening`/`matching` skipped "no active candidate profile" | Create a profile (Settings page or `manage_profile.py import`). |
| Matching stays pending | `claude -p "hi"` must work for the same Windows user; check login/usage limits. |
| Email fails | `python scripts/reports.py email-status`; use an App Password; 2-Step Verification on. |
| A site shows as `blocked` | It refuses automated access — deactivate that source; the engine never bypasses it. |
| `Activate.ps1` cannot be loaded | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, or use `.venv\Scripts\python.exe`. |
| pandas DLL load error | Keep `pandas==2.3.3` from `requirements.txt`. |

More (exit codes, scheduler issues, partial-failure recovery): [docs/operations.md](docs/operations.md).

## Privacy and security

- All data stays local: PostgreSQL, reports, logs and backups are on your machine.
- Secrets live only in `.env` (git-ignored); logs redact passwords/tokens; the API never returns
  credentials, database URLs or file paths, and masks email addresses.
- Claude receives job text and your profile's skills, experience, target titles and summary —
  **never** your name, contact details, salary or locations.
- No automatic applications; application tracking is manual.
- The API has no authentication — it is a single-user local tool. Do not expose port 8000/5173
  to a network.
- Collection respects robots.txt, uses polite delays, and records login walls/CAPTCHAs as `blocked`.

## Documentation index

| Doc | Topic |
|---|---|
| [docs/database-design.md](docs/database-design.md) | schema, ER diagram, constraints, status values |
| [docs/ats-integrations.md](docs/ats-integrations.md) | ATS providers and how they are collected |
| [docs/company-discovery.md](docs/company-discovery.md) | discovery sources, review workflow, careers detection |
| [docs/search-discovery.md](docs/search-discovery.md) | search-engine leads |
| [docs/career-crawler.md](docs/career-crawler.md) | career-page crawler and per-site rules |
| [docs/job-pipeline.md](docs/job-pipeline.md) | normalization, dedupe, lifecycle |
| [docs/matching.md](docs/matching.md) | candidate profile, screening, Claude evaluation, scoring |
| [docs/dashboard.md](docs/dashboard.md) | dashboard pages and API |
| [docs/reporting.md](docs/reporting.md) | Excel reports and Gmail digest |
| [docs/operations.md](docs/operations.md) | daily operations, scheduler, backup, troubleshooting, security review |

## Development history (milestones)

- **M1** — backend foundation: FastAPI, PostgreSQL connectivity, configuration, logging, Alembic, tests.
- **M2** — database schema (candidates, skills, companies, ATS sources, jobs, history, matching, applications, execution logs) + reference seed.
- **M3/M4** — ATS collection: Greenhouse, Lever, Ashby, Workable, Recruitee, Personio, Teamtailor; Workday (partial).
- **M5** — company discovery with provenance, review status and careers/ATS detection.
- **M6** — search-engine discovery (cached, paced, stop-on-block).
- **M7** — custom career-page crawler with optional Playwright rendering.
- **M8** — centralized normalization, conservative deduplication, lifecycle/closure rules.
- **M9** — candidate profile with audit trail; two-stage matching (rules + Claude Code CLI).
- **M10** — React dashboard and read/aggregate API; manual application tracking.
- **M11** — Excel reports and Gmail SMTP digests.
- **M12** — daily pipeline, Windows Task Scheduler job, end-to-end tests, operations docs.
