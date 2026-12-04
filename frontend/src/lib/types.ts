/** Response models of the FastAPI backend (subset used by the dashboard). */

export type RemoteType = "remote" | "hybrid" | "onsite" | "unknown";
export type JobStatus = "active" | "expired" | "closed" | "archived";
export type Recommendation = "strong_match" | "good_match" | "partial_match" | "poor_match";
export type ApplicationStatus = "saved" | "applied" | "assessment" | "interview" | "offer" | "rejected" | "withdrawn";
export type ChangeType =
  | "created" | "updated" | "reopened" | "expired" | "closed"
  | "duplicate_linked" | "duplicate_unlinked" | "normalized";

export interface Page<T> {
  total: number;
  limit: number;
  offset: number;
  items: T[];
}

export interface Salary {
  min: number | null;
  max: number | null;
  currency: string | null;
  period: string | null;
}

export interface JobBrief {
  id: string;
  title: string;
  company: { id: string; name: string };
  location: string | null;
  city: string | null;
  country: string | null;
  remote_type: RemoteType;
  employment_type: string | null;
  experience_min_years: number | null;
  experience_max_years: number | null;
  salary: Salary | null;
  posted_at: string | null;
  first_seen_at: string;
  last_seen_at: string;
  status: JobStatus;
  source: { provider: string | null; provider_key: string | null; type: string | null };
  application_url: string | null;
  source_url: string;
  duplicate_of_job_id: string | null;
  match: { score: number; recommendation: Recommendation } | null;
}

export interface JobPage extends Page<JobBrief> {
  profile_id: string | null;
}

export interface MatchComponent {
  score: number;
  source?: "claude" | "rules";
  basis?: string | null;
}

export interface MatchResult {
  id: string;
  job_id: string;
  overall_score: number;
  recommendation: Recommendation;
  skill_score: number | null;
  experience_score: number | null;
  location_score: number | null;
  employment_score: number | null;
  explanation: string | null;
  missing_required_skills: string[];
  missing_preferred_skills: string[];
  details: {
    components?: Record<string, MatchComponent>;
    weights?: Record<string, number>;
    missing_required_penalty?: number;
    weighted_score?: number;
    required_skills?: string[];
    preferred_skills?: string[];
    concerns?: string[];
    validation_notes?: string[];
    flags?: { rule: string; note: string }[];
    eligibility?: string | null;
    sponsorship?: string | null;
    resolved_model?: string | null;
  } | null;
  model_name: string;
  prompt_version: string;
  evaluated_at: string;
}

export interface MatchResultWithJob extends MatchResult {
  job: { title: string; company: string | null; location: string | null; remote_type: RemoteType; url: string; status: JobStatus };
}

export interface Screening {
  id: string;
  job_id: string;
  status: "pending" | "excluded" | "completed" | "failed";
  prescore: number | null;
  exclusion_reasons: { rule: string; reason: string }[];
  flags: { rule: string; note: string }[];
  components: Record<string, MatchComponent>;
  facts: Record<string, unknown>;
  attempts: number;
  last_error: string | null;
  next_attempt_at: string | null;
  evaluated_at: string | null;
}

export interface HistoryEntry {
  id: number;
  job_id: string;
  change_type: ChangeType;
  previous_values: Record<string, unknown> | null;
  new_values: Record<string, unknown> | null;
  discovered_at: string;
  job?: { title: string; company: string };
}

export interface Application {
  id: string;
  job_id: string;
  candidate_profile_id: string;
  status: ApplicationStatus;
  applied_at: string | null;
  resume_version: string | null;
  notes: string | null;
  follow_up_at: string | null;
  created_at: string;
  updated_at: string;
  job?: { title: string; company: string; location: string | null; status: JobStatus; url: string };
}

export interface ApplicationPage extends Page<Application> {
  counts: Record<ApplicationStatus, number>;
}

export interface JobDetail extends Omit<JobBrief, "match"> {
  normalized_title: string;
  description_text: string | null;
  state: string | null;
  seniority_level: string | null;
  canonical_url: string | null;
  closed_at: string | null;
  external_job_id: string | null;
  career_source: { id: string; url: string; type: string; board_identifier: string | null; review_status: string } | null;
  match: MatchResult | null;
  screening: Screening | null;
  application: Application | null;
  history: HistoryEntry[];
}

export interface Facet {
  value: string;
  count: number;
  label?: string;
}

export interface Facets {
  countries: Facet[];
  remote_types: Facet[];
  employment_types: Facet[];
  providers: Facet[];
  statuses: Facet[];
}

export interface Run {
  id: string;
  run_type: string;
  status: string;
  started_at: string;
  completed_at: string | null;
  sources_processed: number;
  jobs_discovered: number;
  jobs_inserted: number;
  jobs_updated: number;
  jobs_failed: number;
  error_summary: string | null;
}

export interface Overview {
  generated_at: string;
  jobs: { total: number; active: number; expired: number; new_24h: number; new_7d: number; duplicates: number };
  companies: { total: number; verified: number; pending_review: number };
  sources: {
    verified_active: number; never_checked: number; failing: number; healthy: number;
    stale: number; pending_review: number; inactive: number;
  };
  profile: { id: string; full_name: string } | null;
  matching: Partial<Record<Screening["status"], number>>;
  best_matches: JobBrief[];
  recent_runs: Run[];
}

export interface Bucket {
  label: string;
  count: number;
}

export interface Analytics {
  days: number;
  series: { date: string; discovered: number; expired: number }[];
  by_country: Bucket[];
  by_remote_type: Bucket[];
  by_employment_type: Bucket[];
  by_provider: Bucket[];
  top_companies: Bucket[];
  match_recommendations: Bucket[];
  score_histogram: Bucket[];
}

export interface Company {
  id: string;
  name: string;
  website_url: string | null;
  website_domain: string | null;
  careers_url: string | null;
  industry: string | null;
  country: string | null;
  is_active: boolean;
  discovery_source: string;
  review_status: "pending_review" | "verified" | "rejected";
  source_count?: number;
  active_jobs?: number;
  created_at: string;
}

export interface CareerSource {
  id: string;
  source_type: string;
  source_url: string;
  board_identifier: string | null;
  provider: string | null;
  review_status: string;
  is_active: boolean;
  last_checked_at: string | null;
  last_successful_fetch_at: string | null;
  last_error: string | null;
  last_crawl_status?: string | null;
}

export interface Provider {
  id: string;
  name: string;
  key: string;
  provider_type: string;
  is_active: boolean;
  support_level: string;
  base_url: string | null;
  documentation_url: string | null;
  sources_total: number;
  sources_verified_active: number;
  sources_pending_review: number;
  sources_failing: number;
  active_jobs: number;
  last_successful_fetch_at: string | null;
  last_checked_at: string | null;
}

export interface SkillItem {
  skill_id: string;
  name: string;
  category: string;
  proficiency_level: string | null;
  experience_months: number | null;
  is_primary: boolean;
}

export interface Profile {
  id: string;
  full_name: string;
  email: string | null;
  phone: string | null;
  current_location: string | null;
  preferred_locations: string[];
  total_experience_months: number | null;
  current_job_title: string | null;
  preferred_job_titles: string[];
  preferred_min_salary: string | null;
  preferred_max_salary: string | null;
  currency: string | null;
  notice_period_days: number | null;
  willing_to_relocate: boolean;
  remote_preference: "remote" | "hybrid" | "onsite" | "any";
  profile_summary: string | null;
  preferred_employment_types: string[];
  work_authorized_countries: string[];
  requires_visa_sponsorship: boolean | null;
  is_active: boolean;
  skills: SkillItem[];
  experience_years: string | null;
  profile_hash: string;
}

export interface MatchingStatus {
  profile_id: string;
  tasks: Record<Screening["status"], number>;
  pending_due_now: number;
  next_attempt_at: string | null;
  latest_results: Partial<Record<Recommendation, number>>;
  claude: { enabled: boolean; available: boolean; model: string; prompt_version: string };
  evaluation_running?: boolean;
  active_jobs: number;
}

export interface PublicSettings {
  app: { name: string; version: string; environment: string };
  matching: {
    weights: Record<string, number>;
    recommendation: Record<string, number>;
    missing_required_penalty: number;
    max_missing_required_penalty: number;
    min_prescore_for_ai: number;
    experience_tolerance_years: number;
    salary_tolerance: number;
  };
  claude: { enabled: boolean; model: string; prompt_version: string; batch_size: number; max_batches_per_run: number; available: boolean };
  lifecycle: Record<string, number>;
  dedupe: Record<string, number>;
  crawler: Record<string, number | boolean>;
  collection: Record<string, number>;
  search: Record<string, unknown>;
}
