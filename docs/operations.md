# Operations guide (M12)

Everything needed to run the Global Job Discovery Engine every day on one Windows machine.
All commands run from the project root (`E:\Job Hunt\global-job-engine`) in PowerShell with the
virtual environment active (`.\.venv\Scripts\Activate.ps1`), unless stated otherwise.

## 1. Daily pipeline

`scripts/run_pipeline.py` runs these stages in this order. Each stage is recorded in
`pipeline_stage_runs` (status, attempts, timing, counts, message), the run in `pipeline_runs`.

| # | Stage | What it does | Skipped when |
|---|---|---|---|
| 1 | `discovery` | Public company directories (`pipeline.directory_sources`) + careers/ATS detection for up to `detection_limit` companies not probed in the last `detection_recheck_days`. New companies/sources stay `pending_review`. | disabled |
| 2 | `search` | Search-engine discovery (M6). **Off by default** (rate limits). Leads only. | disabled (default) |
| 3 | `ats` | Collect jobs from verified ATS boards of verified companies (`pipeline.ats_providers`, empty = all supported). | no verified boards |
| 4 | `crawl` | Crawl verified custom career pages (M7). | no verified pages |
| 5 | `normalize` | Bounded re-normalization + dedupe sweep (≤ `normalize_max_batches`). | disabled |
| 6 | `lifecycle` | Expire/reopen jobs (only after complete fetches + grace period), source-health summary. | disabled |
| 7 | `screening` | Deterministic stage-1 screening for the active candidate profile. | no active profile |
| 8 | `matching` | Claude Code CLI evaluation of *pending* tasks only; cached results are never recomputed. | Claude disabled / no profile |
| 9 | `report` | Excel workbook in `reports/`. | disabled |
| 10 | `email` | Gmail digest with the workbook; at most once per day (`--force-email` to resend). | already sent today |

Stage outcomes: `succeeded`, `partial` (did useful work but not everything, e.g. Claude CLI
unavailable → tasks stay pending; some sources failed), `failed`, `skipped`.
Run status: `succeeded`, `partially_succeeded`, `failed`.

Behaviour guarantees (all covered by `backend/tests/integration/test_pipeline_e2e.py`):

- **Failure isolation** — a failing stage is recorded and the next stages still run
  (the report is still generated when collection fails; the file is kept when email fails).
- **Bounded retries** — only transient errors (network, timeouts, DB connection, SMTP 4xx/
  disconnects) are retried, at most `pipeline.max_attempts` (2) times with `retry_backoff_seconds`.
- **One run at a time** — a PostgreSQL advisory lock; a second start exits with code 4.
  A run left `running` by a crash/power loss is marked failed ("interrupted") by the next run.
- **Idempotent reruns** — upserts by source/external id, cached Claude results, once-per-day email.
- **Claude unavailable** — matching is `partial`, tasks stay pending for the next run, nothing fails.

### Exact daily command

```powershell
"E:\Job Hunt\global-job-engine\.venv\Scripts\python.exe" "E:\Job Hunt\global-job-engine\scripts\run_pipeline.py" --scheduled --log-file auto
```

The script changes to the project root itself, so it works from any working directory.

### Other useful invocations

```powershell
python scripts/run_pipeline.py --dry-run               # plan only: no network, no writes
python scripts/run_pipeline.py                          # full manual run
python scripts/run_pipeline.py --stages ats,report      # only these stages
python scripts/run_pipeline.py --skip discovery,matching
python scripts/run_pipeline.py --provider greenhouse --source-id <uuid>
python scripts/run_pipeline.py --max-matching-batches 1
python scripts/run_pipeline.py --resume                 # failed/partial stages of the last run + report + email
python scripts/run_pipeline.py status                   # last 5 runs with per-stage results
python scripts/run_pipeline.py status --json --limit 20
```

The dashboard API exposes the same data: `GET /api/pipeline/status`, `/api/pipeline/runs`,
`/api/pipeline/runs/{id}`.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | succeeded (or dry run / status / nothing to resume) |
| 1 | failed (no stage succeeded, or nothing to resume from) |
| 2 | configuration error (unknown stage name, invalid settings) |
| 3 | partially succeeded — some stages failed/partial; the rest ran |
| 4 | another pipeline run is active |

Task Scheduler shows these as "Last Run Result" (`0x0`, `0x1`, `0x3`, …).

## 2. Windows Task Scheduler (08:00 Asia/Kolkata)

Register the task (current user, no administrator rights, no stored password):

```powershell
.\scripts\install_daily_task.ps1 -WhatIf      # preview
.\scripts\install_daily_task.ps1              # register / update
Start-ScheduledTask -TaskName GlobalJobEngine-Daily   # manual test run now
Get-ScheduledTaskInfo -TaskName GlobalJobEngine-Daily # LastRunTime, LastTaskResult, NextRunTime
.\scripts\install_daily_task.ps1 -Uninstall   # remove
```

If script execution is blocked, run it once with `powershell -File .\scripts\install_daily_task.ps1`
from a PowerShell whose policy allows local scripts (the default `RemoteSigned` does); do not
disable the execution policy.

The task:

- runs `.venv\Scripts\python.exe "scripts\run_pipeline.py" --scheduled --log-file auto` with the
  project root as working directory (no PowerShell wrapper, no `-ExecutionPolicy Bypass`);
- triggers daily at 08:00 India Standard Time, converted to the computer's time zone (re-run the
  script if the computer's time zone changes);
- **StartWhenAvailable**: a missed 08:00 run starts as soon as the computer is on again;
- needs a network connection, never runs twice in parallel (`IgnoreNew`), stops after 3 hours,
  runs on battery;
- runs as the current user and **only while that user is logged on** — the Claude Code CLI login
  and project files belong to that user.

**The computer must be on (or wake from sleep) and the user logged on.** Nothing runs while it is
shut down; the next start catches up once.

Manual alternative (Task Scheduler GUI → Create Task): General → "Run only when user is logged on";
Triggers → Daily 08:00; Actions → Program `E:\Job Hunt\global-job-engine\.venv\Scripts\python.exe`,
Arguments `"scripts\run_pipeline.py" --scheduled --log-file auto`, Start in
`E:\Job Hunt\global-job-engine`; Settings → "Run task as soon as possible after a scheduled start is
missed", "Do not start a new instance".

### Manual test

1. `python scripts/run_pipeline.py --dry-run` — shows what would run.
2. `Start-ScheduledTask -TaskName GlobalJobEngine-Daily`.
3. Wait, then `Get-ScheduledTaskInfo -TaskName GlobalJobEngine-Daily` (`LastTaskResult` 0 or 3).
4. Read the newest `logs\pipeline\pipeline_*.log` and `python scripts/run_pipeline.py status`.

## 3. Logs and reports

| What | Where |
|---|---|
| Pipeline run output (one file per run, kept 60 days) | `logs/pipeline/pipeline_<YYYYmmdd_HHMMSS>.log` |
| Application log (rotating, secrets redacted) | `logs/app.log` |
| Run and stage history | tables `pipeline_runs`, `pipeline_stage_runs`; `run_pipeline.py status`; `/api/pipeline/*` |
| Per-component executions | table `system_execution_logs` (component `pipeline`, `collection`, …) |
| Excel reports (never overwritten) | `reports/job_report_<timestamp>.xlsx`; table `reports` |
| Email attempts | table `report_deliveries`; `python scripts/reports.py list` |

## 4. Local setup and starting the services

First-time setup is in the [README](../README.md) (venv, `.env`, PostgreSQL in Docker, migrations,
seed). Day to day:

```powershell
docker start global-job-engine-db                                   # PostgreSQL 17 on 127.0.0.1:15432
python scripts/check_db.py
python -m alembic -c backend/alembic.ini upgrade head               # after pulling new code
uvicorn job_engine.main:app --app-dir backend/src --reload         # API  http://127.0.0.1:8000
cd frontend; npm run dev                                           # UI   http://127.0.0.1:5173
```

Make the Docker container start with Docker Desktop (`docker update --restart unless-stopped
global-job-engine-db`) and let Docker Desktop start at login, otherwise the 08:00 run fails with a
database error (exit 1, recorded only in the log file because the DB is unreachable).

## 5. Backup and restore

Backups contain personal data (profile, applications): `backups/` is git-ignored; keep copies
somewhere private.

```powershell
# Backup (custom format, compressed)
$ts = Get-Date -Format yyyyMMdd_HHmmss
docker exec global-job-engine-db pg_dump -U postgres -d global_job_engine -Fc -f /tmp/backup.dump
docker cp global-job-engine-db:/tmp/backup.dump "backups\global_job_engine_$ts.dump"
docker exec global-job-engine-db rm /tmp/backup.dump

# Verify a backup by restoring it into a scratch database
docker cp backups\global_job_engine_<ts>.dump global-job-engine-db:/tmp/restore.dump
docker exec global-job-engine-db createdb -U postgres global_job_engine_restore_check
docker exec global-job-engine-db pg_restore -U postgres -d global_job_engine_restore_check --no-owner /tmp/restore.dump
docker exec global-job-engine-db psql -U postgres -d global_job_engine_restore_check -c "select count(*) from companies"
docker exec global-job-engine-db dropdb -U postgres global_job_engine_restore_check

# Restore over the live database (stop the API and make sure no pipeline is running first)
docker exec global-job-engine-db pg_restore -U postgres -d global_job_engine --clean --if-exists --no-owner /tmp/restore.dump
docker exec global-job-engine-db rm /tmp/restore.dump
```

Also back up `.env` (secrets — store securely), `config/settings.yaml` and `reports/`.
From Git Bash, prefix the `docker exec` commands with `MSYS_NO_PATHCONV=1` — otherwise `/tmp/...`
is rewritten to a Windows path.

## 6. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Exit 1, log shows connection refused | Docker/PostgreSQL not running → `docker start global-job-engine-db`, then `--resume`. |
| Exit 4 "another pipeline run is active" | A run is in progress (Task Scheduler + manual). Wait; a crashed run is cleaned up automatically on the next start. |
| `matching` partial: "Claude CLI unavailable" | `claude` not on PATH for the task user, not logged in, or usage limit reached. Run `claude -p "hi"` in a terminal; tasks stay pending and are processed next run. |
| `email` failed: configuration | Set `SMTP_USERNAME`, `SMTP_APP_PASSWORD`, `EMAIL_RECIPIENTS` in `.env`; `python scripts/reports.py test-email`. See [reporting.md](reporting.md). |
| `email` failed: authentication | Gmail App Password revoked/wrong or 2-Step Verification off. Create a new App Password. |
| `ats`/`crawl` skipped "no verified sources" | Review discovered companies/sources in the dashboard (Companies) and verify them. |
| A source keeps failing / `blocked` | The site refuses automated access — disable it (below). Never bypass. |
| Task never ran | Computer off/asleep or user logged off at 08:00; `StartWhenAvailable` runs it at next logon. Check Task Scheduler history. |
| Wrong run time | Computer time zone changed → re-run `install_daily_task.ps1`. |

## 7. Disabling a source or stage

- **One career source / ATS board**: dashboard → Companies → company → source → deactivate/reject, or
  `PATCH /api/career-sources/{id}` with `{"is_active": false}` (or `"review_status": "rejected"`).
- **A whole company**: `PATCH /api/companies/{id}` with `{"is_active": false}`.
- **An ATS provider**: list the providers you want in `pipeline.ats_providers` in
  `config/settings.yaml` (empty = all), or run with `--provider`.
- **A directory source**: remove it from `pipeline.directory_sources`.
- **A pipeline stage**: set `pipeline.stages.<stage>: false` (recorded as skipped), or `--skip` once.

## 8. Recovering from a partial failure

1. `python scripts/run_pipeline.py status` — see which stage failed and why (message/error).
2. Fix the cause (database, network, credentials, Claude login).
3. `python scripts/run_pipeline.py --resume` — reruns the failed/partial stages of the latest run,
   then `report` and `email` (email still sends at most once per day; `--force-email` to resend).
   Or choose stages explicitly: `--stages crawl,normalize,report`.

Reruns are safe: jobs are upserted, closures need repeated complete fetches, Claude results are cached.

## 9. Updating the candidate profile

- Dashboard → Settings (profile fields, skills, matching preferences), or
- `python scripts/manage_profile.py list`, then
  `python scripts/manage_profile.py export <id> > profile.json`, edit, and
  `python scripts/manage_profile.py import profile.json --profile-id <id>` (`--dry-run` validates only).

Every change is audited (`candidate_profile_changes`; `manage_profile.py history <id>`). The profile hash changes, so the next run
re-screens and re-evaluates jobs against the new profile (old results stay in history).

## 10. Privacy and data handling

- Everything stays on this machine: PostgreSQL in local Docker, reports in `reports/`, logs in `logs/`.
- Secrets only in `.env` (git-ignored): DB password, Gmail App Password. Logs redact passwords/tokens;
  the API never returns credentials, the DB URL or file paths; email addresses are masked in API output.
- Claude (via the local Claude Code CLI, your subscription) receives job text and the profile's
  skills, experience, target titles and summary (first 1000 characters — keep personal details out
  of the summary) — **never** name, contact details, salary or locations.
- Email goes only to `EMAIL_RECIPIENTS` via Gmail SMTP (TLS).
- No automatic applications: nothing is ever submitted to an employer; applications are tracked manually.
- Collection respects robots.txt, rate limits and terms; login walls, CAPTCHAs and anti-bot pages are
  recorded as `blocked`, never bypassed.
- Backups contain personal data; `backups/`, `reports/` and `logs/` are git-ignored.

## 11. Security review (M12)

| Area | Result |
|---|---|
| Secrets in git | None tracked; `.env`, `backups/`, `reports/`, `logs/` ignored. |
| Logs | Redaction filter for passwords/tokens/URLs with credentials; config errors name missing variables only. |
| API exposure | Binds to 127.0.0.1; CORS limited to `localhost:5173`/`127.0.0.1:5173`; no auth (single-user local tool — do not expose the port). |
| SSRF | `SafeFetcher` rejects non-global IPs, checks robots.txt, limits size/redirects. |
| Outbound writes | No POST/PUT to employer sites; only GET collection, SMTP to configured recipients. |
| Spreadsheet injection | All cells sanitised, no formulas, only http(s) links. |
| AI | CLI only, API-key env vars stripped, no tools/MCP, outputs validated and grounded. |
| Scheduler | Runs as the user with limited rights; no stored password; no execution-policy bypass. |
| Residual risks | API has no authentication; `.env` is plaintext on disk; backups unencrypted. |
