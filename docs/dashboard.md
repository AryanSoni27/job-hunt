# Dashboard (M10)

A local React dashboard over the FastAPI `/api/*` endpoints. It only reads what the engine
has collected and records applications **you** make. It never applies to jobs, never creates
jobs or profiles by itself, and shows explanatory empty states instead of sample data.

## Run it

Two terminals, from the project root (`global-job-engine/`):

```powershell
# 1. API (PostgreSQL must be running; see README)
uvicorn job_engine.main:app --app-dir backend/src --reload

# 2. Dashboard
cd frontend
npm install          # first time only
npm run dev          # http://127.0.0.1:5173
```

The API base URL comes from `VITE_API_BASE_URL` (default `http://127.0.0.1:8000/api`); copy
`frontend/.env.example` to `frontend/.env` to change it. CORS on the API already allows
`http://localhost:5173` and `http://127.0.0.1:5173`.

| Command (in `frontend/`) | Purpose |
|---|---|
| `npm run dev` | Vite dev server on port 5173 |
| `npm run build` | type-check + production build into `frontend/dist` |
| `npm run lint` | ESLint (typescript-eslint, react-hooks, react-refresh) |
| `npm run typecheck` | `tsc -b --noEmit` |
| `npm test` | Vitest + Testing Library (jsdom, mocked API) |

## Pages

| Route | Page | Data |
|---|---|---|
| `/` | Overview | `GET /api/overview`: job / company / source totals, source health, best matches, recent runs |
| `/jobs/new` | New Jobs | `GET /api/jobs?first_seen_days=7` |
| `/jobs` | All Jobs | `GET /api/jobs` + `GET /api/jobs/facets` |
| `/jobs/:id` | Job detail | `GET /api/jobs/{id}`: description, source, match explanation, change history, tracked application |
| `/matches` | Best Matches | `GET /api/matching/{profile}/results` |
| `/companies` | Companies | `GET /api/companies`, `GET /api/companies/{id}/sources` |
| `/providers` | ATS Providers | `GET /api/ats-providers`: support level and source health per adapter |
| `/applications` | Applications | `GET/POST /api/applications`, `PATCH /api/applications/{id}` |
| `/history` | Job History | `GET /api/history` |
| `/analytics` | Analytics | `GET /api/analytics?days=`: discovery series and breakdowns (Recharts) |
| `/settings` | Settings | candidate profile + skills (`/api/candidates`), matching status / screen / evaluate (`/api/matching`), read-only `GET /api/settings/public` |

### Job filters

Filters live in the URL query string, so a filtered view can be bookmarked and the browser back
button works. Supported: `q` (substring of title or company, plus whole words in the description — `java` does not match "JavaScript"; `search_description=false` limits it to title/company; wildcards and regex syntax escaped), `country` (`unknown` = not
stated), `location`, `remote_type`, `max_experience` (jobs with no stated experience are kept
unless `include_unknown_experience=false`), `provider` (ATS key or `career_page`), `status`
(`active` default, `all`), `min_score`, `recommendation`, `first_seen_days`, `sort`
(`first_seen|posted|score|company|title`) and `order`. Pagination is server-side (`limit` ≤ 200).

Unknown values are shown as *Not stated*: the dashboard never guesses a country, salary or
experience requirement.

### Applications

Tracking is manual: choose **Track application** on a job, then update the status
(`saved → applied → assessment → interview → offer / rejected / withdrawn`), the date and notes.
Every status past `saved` (except `withdrawn`) needs the date you applied. One application per
job and profile; a second attempt returns 409.

## API additions in M10

- `backend/src/job_engine/services/dashboard.py`: SQL aggregates and paginated queries
  (`list_jobs`, `job_facets`, `job_detail`, `overview`, `analytics`, `list_history`,
  `ats_providers`).
- `backend/src/job_engine/services/applications.py`: validated application create/update.
- `backend/src/job_engine/api/dashboard.py`: the routers. `/jobs/facets`, `/jobs` and
  `/jobs/{id}` are mounted after the M8 job routes so `/jobs/duplicates` is not shadowed.
- `GET /api/companies` now also returns `source_count` and `active_jobs`.
- `GET /api/settings/public` returns only non-secret settings: no database URL, credentials,
  file paths or the Claude command line.

## Frontend structure

```
frontend/src/
  main.tsx, App.tsx       router (pages are lazy-loaded; Recharts only loads on /analytics)
  lib/api.ts              axios client, ApiError (network/validation/not_found/conflict/server)
  lib/useApi.ts           fetch hook: abort on change, keeps previous data while reloading
  lib/types.ts            response types
  components/ui/          shadcn-style primitives (Radix + Tailwind 4 + cva)
  components/             Layout (sidebar / mobile sheet), JobsBrowser, common states, hints
  pages/                  one file per route
  test/                   Vitest suites and fixtures (used only by tests)
```

## Testing notes

- Frontend tests mock the `api` object; they cover navigation, the 404 route, empty states with
  setup hints, error states with retry, URL-driven filters, the 7-day New Jobs view, profile
  creation without invented values, and API error normalization.
- Backend endpoints are covered by `backend/tests/integration/test_dashboard_api.py` against
  the PostgreSQL test database.
