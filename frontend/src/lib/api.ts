import axios, { AxiosError, type AxiosInstance } from "axios";
import type {
  Analytics, Application, ApplicationPage, ApplicationStatus, CareerSource, Company, Facets, HistoryEntry,
  JobDetail, JobPage, MatchResultWithJob, MatchingStatus, Overview, Page, Profile, Provider, PublicSettings,
} from "./types";

export const API_BASE_URL: string = import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000/api";

export type ApiErrorKind = "network" | "validation" | "not_found" | "conflict" | "server" | "unknown";

/** Normalized error for every API failure. ``messages`` holds field-level validation errors. */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | null;
  readonly messages: string[];

  constructor(kind: ApiErrorKind, message: string, status: number | null = null, messages: string[] = []) {
    super(message);
    this.name = "ApiError";
    this.kind = kind;
    this.status = status;
    this.messages = messages;
  }
}

function detailMessages(detail: unknown): string[] {
  if (typeof detail === "string") return [detail];
  if (Array.isArray(detail)) {
    return detail.map((d) => {
      if (d && typeof d === "object" && "msg" in d) {
        const loc = Array.isArray((d as { loc?: unknown[] }).loc)
          ? (d as { loc: unknown[] }).loc.filter((p) => p !== "body" && p !== "query").join(".")
          : "";
        return loc ? `${loc}: ${(d as { msg: string }).msg}` : (d as { msg: string }).msg;
      }
      return String(d);
    });
  }
  return [];
}

export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  if (axios.isCancel(error)) return new ApiError("unknown", "Request cancelled");
  if (error instanceof AxiosError) {
    if (!error.response) {
      return new ApiError("network", `Cannot reach the API at ${API_BASE_URL}. Is the backend running?`);
    }
    const { status, data } = error.response;
    const messages = detailMessages((data as { detail?: unknown } | undefined)?.detail);
    if (status === 422 || status === 400) return new ApiError("validation", messages[0] ?? "Invalid input", status, messages);
    if (status === 404) return new ApiError("not_found", messages[0] ?? "Not found", status, messages);
    if (status === 409) return new ApiError("conflict", messages[0] ?? "Conflict", status, messages);
    if (status >= 500) return new ApiError("server", "The server failed to handle the request. Check the backend logs.", status, messages);
    return new ApiError("unknown", messages[0] ?? `Request failed (${status})`, status, messages);
  }
  return new ApiError("unknown", error instanceof Error ? error.message : "Unknown error");
}

export const http: AxiosInstance = axios.create({ baseURL: API_BASE_URL, timeout: 30_000 });
http.interceptors.response.use((r) => r, (e) => Promise.reject(toApiError(e)));

type Params = Record<string, string | number | boolean | null | undefined>;

function clean(params: Params = {}): Params {
  return Object.fromEntries(Object.entries(params).filter(([, v]) => v !== "" && v !== null && v !== undefined));
}

async function get<T>(url: string, params?: Params, signal?: AbortSignal): Promise<T> {
  return (await http.get<T>(url, { params: clean(params), signal })).data;
}

export const api = {
  overview: (signal?: AbortSignal) => get<Overview>("/overview", undefined, signal),
  analytics: (days: number, signal?: AbortSignal) => get<Analytics>("/analytics", { days }, signal),
  jobs: (params: Params, signal?: AbortSignal) => get<JobPage>("/jobs", params, signal),
  facets: (signal?: AbortSignal) => get<Facets>("/jobs/facets", undefined, signal),
  job: (id: string, signal?: AbortSignal) => get<JobDetail>(`/jobs/${id}`, undefined, signal),
  history: (params: Params, signal?: AbortSignal) => get<Page<HistoryEntry>>("/history", params, signal),
  companies: (params: Params, signal?: AbortSignal) => get<Page<Company>>("/companies", params, signal),
  companySources: (id: string, signal?: AbortSignal) =>
    get<CareerSource[]>(`/companies/${id}/sources`, undefined, signal),
  providers: (signal?: AbortSignal) => get<Provider[]>("/ats-providers", undefined, signal),
  applications: (params: Params, signal?: AbortSignal) => get<ApplicationPage>("/applications", params, signal),
  createApplication: async (body: { job_id: string; status?: ApplicationStatus; applied_at?: string | null; notes?: string | null }) =>
    (await http.post<Application>("/applications", body)).data,
  updateApplication: async (id: string, body: Partial<Pick<Application, "status" | "applied_at" | "notes" | "follow_up_at" | "resume_version">>) =>
    (await http.patch<Application>(`/applications/${id}`, body)).data,
  profiles: (signal?: AbortSignal) => get<Profile[]>("/candidates", undefined, signal),
  createProfile: async (body: Partial<Profile> & { full_name: string }) => (await http.post<Profile>("/candidates", body)).data,
  updateProfile: async (id: string, body: Partial<Profile>) =>
    (await http.patch<{ changed: string[]; profile: Profile }>(`/candidates/${id}`, body)).data,
  addSkill: async (id: string, body: { name: string; is_primary?: boolean; experience_months?: number | null }) =>
    (await http.post<{ profile: Profile }>(`/candidates/${id}/skills`, body)).data,
  removeSkill: async (id: string, skillId: string) => (await http.delete<Profile>(`/candidates/${id}/skills/${skillId}`)).data,
  matchResults: (id: string, params: Params, signal?: AbortSignal) =>
    get<{ items: MatchResultWithJob[] }>(`/matching/${id}/results`, params, signal),
  matchingStatus: (id: string, signal?: AbortSignal) => get<MatchingStatus>(`/matching/${id}/status`, undefined, signal),
  screen: async (id: string) => (await http.post<Record<string, unknown>>(`/matching/${id}/screen`)).data,
  evaluate: async (id: string) => (await http.post<Record<string, unknown>>(`/matching/${id}/evaluate`, {})).data,
  publicSettings: (signal?: AbortSignal) => get<PublicSettings>("/settings/public", undefined, signal),
};
