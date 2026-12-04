import type { Facets, JobBrief, JobPage, Overview, PublicSettings } from "@/lib/types";

export function job(overrides: Partial<JobBrief> = {}): JobBrief {
  return {
    id: "11111111-1111-1111-1111-111111111111",
    title: "Java Developer",
    company: { id: "c1", name: "Acme" },
    location: "Pune, India",
    city: "Pune",
    country: "India",
    remote_type: "onsite",
    employment_type: "full_time",
    experience_min_years: 1,
    experience_max_years: 3,
    salary: null,
    posted_at: null,
    first_seen_at: "2026-12-01T10:00:00Z",
    last_seen_at: "2026-12-04T10:00:00Z",
    status: "active",
    source: { provider: "Greenhouse", provider_key: "greenhouse", type: "ats_board" },
    application_url: "https://acme.example/apply/1",
    source_url: "https://boards.greenhouse.io/acme/jobs/1",
    duplicate_of_job_id: null,
    match: null,
    ...overrides,
  };
}

export const page = (items: JobBrief[]): JobPage => ({ total: items.length, limit: 25, offset: 0, items, profile_id: null });

export const facets: Facets = {
  countries: [{ value: "India", label: "India", count: 1 }, { value: "unknown", label: "unknown", count: 2 }],
  remote_types: [],
  employment_types: [],
  providers: [{ value: "greenhouse", label: "Greenhouse", count: 3 }],
  statuses: [],
} as unknown as Facets;

export const emptyOverview: Overview = {
  generated_at: "2026-12-05T10:00:00Z",
  jobs: { total: 0, active: 0, expired: 0, new_24h: 0, new_7d: 0, duplicates: 0 },
  companies: { total: 40, verified: 0, pending_review: 40 },
  sources: { verified_active: 0, never_checked: 0, failing: 0, healthy: 0, stale: 0, pending_review: 0, inactive: 0 },
  profile: null,
  matching: {},
  best_matches: [],
  recent_runs: [],
};

export const publicSettings: PublicSettings = {
  app: { name: "Global Job Discovery Engine", version: "0.1.0", environment: "development" },
  matching: {
    weights: { core_stack: 30 }, recommendation: { strong_match: 80 }, missing_required_penalty: 5,
    max_missing_required_penalty: 20, min_prescore_for_ai: 25, experience_tolerance_years: 1, salary_tolerance: 0.1,
  },
  claude: { enabled: true, model: "sonnet", prompt_version: "m9-v1", batch_size: 5, max_batches_per_run: 4, available: false },
  lifecycle: {}, dedupe: {}, crawler: {}, collection: {}, search: {},
} as unknown as PublicSettings;
