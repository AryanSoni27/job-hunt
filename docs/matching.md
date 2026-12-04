# Candidate Profile and AI Job Matching (M9)

```
candidate profile (API / import) --> MatchProfile (no contact data) --> profile_hash
active, non-duplicate jobs --> stage 1: screen (Python) --> job_match_tasks
        excluded (with reasons) | pending (prescore)
pending tasks --> stage 2: Claude Code CLI, batches --> Pydantic + grounding checks
        --> job_match_results (scores, recommendation, explanation, hashes, model, prompt version)
```

Matching is separate from discovery. Collection, crawling and the pipeline never
import the matching package (a test checks this). A missing, logged-out or
rate-limited Claude CLI leaves tasks `pending`, and nothing else waits for them.

## Candidate profile

Stored in `candidate_profiles` and `candidate_skills`, with the M9 columns
`preferred_employment_types`, `work_authorized_countries` and
`requires_visa_sponsorship` (NULL means not stated).

| Field | Validation |
|---|---|
| `full_name` | required, not blank |
| `email`, `phone` | format checks; logged in the history only as "changed" |
| `total_experience_months` | 0–720 (matching uses years = months / 12) |
| `preferred_locations` | Ordered by preference, max 20. Each entry must be understood: `"Pune, India"` (city + country), `"Pune"` (city), `"India"` (country), `"Remote"` / `"Remote (worldwide)"`, `"Remote, India"` (remote within a country), `"International (visa sponsorship)"` (roles abroad). A city with an unknown country is rejected. |
| `remote_preference` | `remote` (remote only), `hybrid`, `onsite`, `any` |
| salary | `preferred_min_salary` ≤ `preferred_max_salary`, both ≥ 0. `currency` (ISO-4217, upper-case) is required with any amount. Treated as **yearly**. |
| `notice_period_days` | 0–365 |
| `preferred_employment_types` | values of `EmploymentType`; empty means no preference |
| `work_authorized_countries` | recognized countries only (`IN`, `India`… → `India`) |
| skills | unique names. New skills are added to `skills` (category `other` unless given). |

Unknown keys are rejected. Nothing missing is filled in.

**Audit trail.** `candidate_profile_changes` is append-only. Each entry records the
action (`created`, `updated`, `skills_updated`, `imported`, `deactivated`,
`reactivated`), the source (`api` / `import` / `script`), the changed fields
(old → new; e-mail and phone as `{"changed": true}`), skill additions, removals
and changes, and the `profile_hash` after the change. Profiles are deactivated,
never deleted.

**Structured-file import** (explicitly supported). JSON or YAML in exactly the
API's create format. See `config/candidate_profile.example.json`, a template
whose name is a placeholder and whose contact fields are empty.

```powershell
python scripts/manage_profile.py import my_profile.json --dry-run   # validate only
python scripts/manage_profile.py import my_profile.json             # create
python scripts/manage_profile.py import my_profile.json --profile-id <id>   # update (audited diff)
python scripts/manage_profile.py show | export <id> | history <id> | deactivate <id>
```

API:

- `GET/POST /api/candidates`
- `GET/PATCH /api/candidates/{id}`
- `PUT /api/candidates/{id}/skills` (replaces the list)
- `POST /api/candidates/{id}/skills` (add or update one skill)
- `DELETE /api/candidates/{id}/skills/{skill_id}`
- `POST /api/candidates/{id}/deactivate|activate`
- `GET /api/candidates/{id}/history`

PATCH validates the merged profile as a whole, so a cross-field error is a 422 and nothing changes.

## Stage 1: deterministic screening (`matching/screening.py`)

Exclusion needs a **stated** fact that clearly conflicts. Unknown values never
exclude: they become `flags` and a neutral score. Each exclusion keeps
`{rule, reason}`.

| Rule | Excludes when | Unknown / otherwise |
|---|---|---|
| `title` | The title is a non-engineering role (`excluded_title_terms`, e.g. sales, recruiter) without Java, or it names no engineering term (`relevant_title_terms`) and no target title. | — |
| `stack` | The title names another stack (`other_stack_terms`: python, .net, react…) that the profile lacks, and none of the candidate's skills. | "Full Stack (Java/React)" is kept |
| `seniority` | The title says principal / staff / director / architect / manager… and the candidate has less than `senior_title_min_years` (6). | Experience not stated: flag only. "Senior" / "Lead" only lower the experience score. |
| `experience` | The stated minimum is more than `experience_tolerance_years` (1.0) above the candidate's years. | No stated range: scored from title words. |
| `employment_type` | The job's stated type is not among the preferred types. | Not stated, or no preference: kept |
| `salary` | Same currency and a yearly or monthly period, and the stated maximum is more than `salary_tolerance` (15%) below the candidate's minimum. | Other currency/period: flag "not comparable". Not stated: neutral. Salaries are never parsed from text (M8). |
| `remote` | Remote-only candidate, and the job is explicitly onsite or hybrid. | — |
| `sponsorship` | The job's country is not in `work_authorized_countries`, the candidate `requires_visa_sponsorship`, **and** the posting explicitly says no sponsorship ("unable to offer visa sponsorship", "without sponsorship"…). | Silent or conflicting posting → eligibility `unknown` (flag). Detection is explicit wording only (`matching/text.py::detect_sponsorship`). |
| `location` | The job has a known place that matches no preference (city, country, remote scope, international), and relocation within an authorized country does not apply. | Location not stated: flag, score 40. A place in the location text ("Pune \| Mumbai") counts. |
| `prescore` | An otherwise eligible job scores below `min_prescore_for_ai` (35). This saves Claude usage. | — |

`facts` records sponsorship (with the matched phrase), eligibility
(`authorized`, `sponsorship offered`, `unknown`…), target-title matches and the
candidate skills found in the job.

## Scoring (`matching/scoring.py`)

```
overall = Σ(component × weight) / Σ(weights)
          − min(missing_required × missing_required_penalty, max_missing_required_penalty)
```

| Component | Weight | Stage 2 source | Rule-based prescore |
|---|---|---|---|
| `core_stack` (Java / backend relevance) | 30 | Claude | Title names Java: 100. Description needs Java for an engineering title: 80. Mentioned only: 60. Backend without Java: 35. Else: 10. |
| `framework` (Spring ecosystem) | 25 | Claude | Spring terms: 70, +10 per extra ecosystem term. Only Hibernate/JPA: 45. None: 0. |
| `experience` | 20 | Claude | Within the stated range: 100. Below it: −30 per year. Far above it: 70. No range: from title words. |
| `location` | 15 | **rules** | Preferred city 100, country 85, remote match 90–100, relocation 60–70, international with sponsorship 70 (unknown 45). −5 per preference rank. |
| `employment_salary` | 10 | **rules** | Employment 60 / 40 unknown / 50 no preference, plus salary 40 meets / 20 within tolerance / 25 unknown. |

- Location and employment/salary are facts, so they stay rule-based even after evaluation.
- Defaults: `missing_required_penalty` 10 points per missing **required** skill, capped at 40. Missing *preferred* skills never reduce the score.
- Recommendation: `strong_match` ≥ 80, `good_match` ≥ 65, `partial_match` ≥ 45, otherwise `poor_match`.
- Everything is in `config/settings.yaml` → `matching:` (weights, thresholds, penalty, tolerances, term lists, skill aliases). After changing weights, `match_jobs.py rescore` recomputes overall scores of the latest results from the stored components, without calling Claude.

## Stage 2: Claude Code CLI (`matching/claude_cli.py`, `matching/evaluation.py`)

- Runs `claude -p --output-format json --json-schema <schema> --model <model>`
  with `--tools ""`, `--strict-mcp-config`, `--disable-slash-commands`,
  `--setting-sources ""` and `--no-session-persistence`, in an empty temporary
  directory. The prompt goes in on stdin.
- `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` (and Bedrock/Vertex switches) are
  removed from the child environment, so the CLI always uses the logged-in Pro
  subscription. No API key is needed and no API call is made from Python.
- **Minimal data.**
  - Candidate: experience years, current/target titles, skill names (+ months) and summary. Never name, e-mail, phone, salary or location.
  - Job: title, company, location, remote/employment type, stated experience and the plain-text description, truncated to `max_description_chars` (5000).
- **Batches.** `batch_size` (12, max 25) jobs per call, best prescore first, at most `max_batches_per_run` (5) calls per run.
- **Validation.** The answer must match the JSON schema and the `JobEvaluation` Pydantic model: scores 0–100, lists, an explanation of 10–2000 characters. Then grounding checks (anti-fabrication):
  - a skill that does not occur in the job text is dropped;
  - a skill the candidate lists is never reported as missing;
  - a skill marked only as preferred is never counted as missing-required.
  Every correction is kept in `matching_details.validation_notes`.
- **Failures:**

| Failure | Effect |
|---|---|
| CLI disabled / not installed / not logged in | Run stops with status `unavailable`. Tasks stay pending with attempts unchanged. |
| Usage limit (`… limit reached\|<epoch>` or similar) | Run stops with status `usage_limit`. Every pending task gets `next_attempt_at` = the reset time, or now + `usage_limit_cooldown_minutes` (60). Later runs skip them until then, then resume. |
| Timeout, CLI error, malformed JSON, invalid or missing items | `attempts` + 1, `last_error`, retry after `retry_delay_minutes` (30). After `max_attempts` (3) the task becomes `failed`. `retry-failed` re-queues it. Valid items of a partly bad batch are still stored. Two failed batches in a row stop the run. |
| Concurrent run | One evaluation at a time per process: API 409, script exit 4. |

## Cache and invalidation

- `job_content_hash` is SHA-256 over everything the matcher reads about a job: title, company, description text, location fields, remote/employment type, seniority, experience and salary.
- `profile_hash` is SHA-256 over the contact-free matching payload: experience, titles, skills with months/primary/proficiency, locations, remote, relocation, employment types, salary, authorization, sponsorship, notice period and summary.
- **Screening** skips a pair whose hashes are unchanged (`unchanged`). A changed job or profile is re-screened (`rescreened`).
- **Before queueing for Claude**, a stored result with identical inputs (job hash, profile hash, `claude.model`, `claude.prompt_version`) is reused (`cached`) and made latest again, for example after a profile edit is reverted.
- Changing the model or the prompt version re-queues completed tasks.
- **Before each batch**, tasks whose job or profile changed since screening, or whose job expired or became a duplicate, are re-screened instead of sent.
- `job_match_results` keeps every evaluation (`uq_job_match_results_inputs`). Exactly one per candidate/job is `is_latest`.

## Queue (`job_match_tasks`)

There is one row per (profile, job), with:

- `status`: `pending` / `excluded` / `completed` / `failed`;
- `prescore`, `screening` (components, flags, facts), `exclusion_reasons`;
- `attempts`, `last_error`, `next_attempt_at`;
- `match_result_id`.

CHECK constraints: a completed task always has a result; hashes are SHA-256 hex.

```powershell
python scripts/match_jobs.py screen
python scripts/match_jobs.py evaluate --max-batches 2      # exit 3 if Claude unavailable / limited
python scripts/match_jobs.py status
python scripts/match_jobs.py results --min-score 60
python scripts/match_jobs.py excluded
python scripts/match_jobs.py show <job-id>
python scripts/match_jobs.py retry-failed | rescore
```

API:

- `POST /api/matching/{profile_id}/screen`
- `POST /api/matching/{profile_id}/evaluate`: `{max_batches, batch_size, wait}`; background by default
- `GET /api/matching/{profile_id}/status`
- `GET /api/matching/{profile_id}/results?min_score=&recommendation=`
- `GET /api/matching/{profile_id}/tasks?status=excluded`
- `GET /api/matching/{profile_id}/jobs/{job_id}`
- `POST /api/matching/{profile_id}/retry-failed`
- `POST /api/matching/{profile_id}/rescore`

## Migration `a9e9b185dddd`

- New `candidate_profiles` columns, each with an array CHECK where applicable.
- New table `candidate_profile_changes`, with an index on (profile, created_at).
- New table `job_match_tasks`:
  - unique pair, queue index `(profile, status, prescore DESC)`;
  - FKs: RESTRICT;
  - `updated_at` trigger.

## Manual smoke test with the real CLI (2026-12-04, test database)

Separate from the automated tests, which use a mocked CLI.

- **Input:** 20 live postings from Lever `cred` and Workable `huggingface`, plus a profile imported from the example file.
- **Stage 1:** 19 excluded:
  - title 11, stack 4, experience 4, seniority 3, prescore 4 (a job can hit several rules);
  - none of the postings was a Java role.
- **Stage 2:** 1 sent to Claude (`sonnet` → `claude-sonnet-5-5`), 1 batch, valid on the first try.
  - "Fraud Analytics Engineer": score 28, `poor_match`.
  - Python reported as missing-required (−10).
  - The grounding check dropped "data science/ML concepts" because that phrase is not in the posting.
  - The explanation was specific and accurate.
- The test data was removed afterwards. The dev database has no profile and no jobs yet.

## Known limitations

- Term lists and screening rules are English-only and tuned to the Java/Spring target. Adjust `matching:` in `settings.yaml` for other profiles.
- The salary comparison handles yearly/monthly in the profile's currency only. There is no currency conversion.
- Sponsorship detection catches common explicit phrasings only. Anything else stays `unknown`.
- Location matching uses the M8 location fields, so a job whose place could not be parsed is scored "unknown", never excluded.
- The grounding check compares words literally: a paraphrased skill ("ML concepts") is dropped even if the posting implies it. This is conservative by design.
- An evaluation run holds one database transaction per batch while the CLI runs (up to `timeout_seconds`).
- Claude-assigned scores can vary between runs. The cache prevents re-asking for unchanged inputs.
- Profile import supports JSON/YAML in the API format only (no CV/PDF parsing).
