import { Plus, X } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Cmd, ErrorState, LoadingState, PageHeader, Unknown } from "@/components/common";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, NativeSelect, Textarea } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { type ApiError, api } from "@/lib/api";
import type { Profile } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useActiveProfile } from "@/lib/useProfile";
import { formatDateTime, humanize } from "@/lib/utils";

const EMPLOYMENT = ["full_time", "part_time", "contract", "temporary", "internship", "freelance"];
const lines = (v: string) => v.split(/\n|,(?![^()]*\))/).map((s) => s.trim()).filter(Boolean);

interface FormState {
  full_name: string;
  total_experience_months: string;
  current_job_title: string;
  preferred_job_titles: string;
  preferred_locations: string;
  remote_preference: Profile["remote_preference"];
  willing_to_relocate: boolean;
  preferred_employment_types: string[];
  work_authorized_countries: string;
  requires_visa_sponsorship: "" | "true" | "false";
  notice_period_days: string;
  profile_summary: string;
}

function toForm(p: Profile | null): FormState {
  return {
    full_name: p?.full_name ?? "",
    total_experience_months: p?.total_experience_months?.toString() ?? "",
    current_job_title: p?.current_job_title ?? "",
    preferred_job_titles: p?.preferred_job_titles.join("\n") ?? "",
    preferred_locations: p?.preferred_locations.join("\n") ?? "",
    remote_preference: p?.remote_preference ?? "any",
    willing_to_relocate: p?.willing_to_relocate ?? false,
    preferred_employment_types: p?.preferred_employment_types ?? [],
    work_authorized_countries: p?.work_authorized_countries.join(", ") ?? "",
    requires_visa_sponsorship: p?.requires_visa_sponsorship == null ? "" : p.requires_visa_sponsorship ? "true" : "false",
    notice_period_days: p?.notice_period_days?.toString() ?? "",
    profile_summary: p?.profile_summary ?? "",
  };
}

function toBody(f: FormState) {
  const int = (v: string) => (v.trim() === "" ? null : Number(v));
  return {
    full_name: f.full_name.trim(),
    total_experience_months: int(f.total_experience_months),
    current_job_title: f.current_job_title.trim() || null,
    preferred_job_titles: lines(f.preferred_job_titles),
    preferred_locations: lines(f.preferred_locations),
    remote_preference: f.remote_preference,
    willing_to_relocate: f.willing_to_relocate,
    preferred_employment_types: f.preferred_employment_types,
    work_authorized_countries: f.work_authorized_countries.split(",").map((s) => s.trim()).filter(Boolean),
    requires_visa_sponsorship: f.requires_visa_sponsorship === "" ? null : f.requires_visa_sponsorship === "true",
    notice_period_days: int(f.notice_period_days),
    profile_summary: f.profile_summary.trim() || null,
  };
}

export function ProfileForm({ profile, onSaved }: { profile: Profile | null; onSaved: () => void }) {
  const [form, setForm] = useState<FormState>(() => toForm(profile));
  const [error, setError] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => setForm((f) => ({ ...f, [k]: v }));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true); setError(null); setSaved(null);
    try {
      if (profile) {
        const res = await api.updateProfile(profile.id, toBody(form));
        setSaved(res.changed.length ? `Saved: ${res.changed.map(humanize).join(", ")}` : "No changes");
      } else {
        await api.createProfile(toBody(form));
        setSaved("Profile created");
      }
      onSaved();
    } catch (err) {
      setError(err as ApiError);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} aria-label="Candidate profile" className="grid gap-3 sm:grid-cols-2">
      <div><Label htmlFor="p-name">Full name *</Label><Input id="p-name" required value={form.full_name} onChange={(e) => set("full_name", e.target.value)} /></div>
      <div><Label htmlFor="p-title">Current job title</Label><Input id="p-title" value={form.current_job_title} onChange={(e) => set("current_job_title", e.target.value)} /></div>
      <div><Label htmlFor="p-exp">Total experience (months)</Label><Input id="p-exp" type="number" min={0} max={720} value={form.total_experience_months} onChange={(e) => set("total_experience_months", e.target.value)} placeholder="Not stated" /></div>
      <div><Label htmlFor="p-notice">Notice period (days)</Label><Input id="p-notice" type="number" min={0} max={365} value={form.notice_period_days} onChange={(e) => set("notice_period_days", e.target.value)} placeholder="Not stated" /></div>
      <div><Label htmlFor="p-titles">Target job titles (one per line)</Label><Textarea id="p-titles" value={form.preferred_job_titles} onChange={(e) => set("preferred_job_titles", e.target.value)} /></div>
      <div>
        <Label htmlFor="p-locs">Preferred locations, in order (one per line)</Label>
        <Textarea id="p-locs" value={form.preferred_locations} onChange={(e) => set("preferred_locations", e.target.value)}
          placeholder={"Pune, India\nIndia\nRemote (worldwide)\nInternational (visa sponsorship)"} />
      </div>
      <div>
        <Label htmlFor="p-remote">Remote preference</Label>
        <NativeSelect id="p-remote" value={form.remote_preference} onChange={(e) => set("remote_preference", e.target.value as FormState["remote_preference"])}>
          {["any", "remote", "hybrid", "onsite"].map((r) => <option key={r} value={r}>{r === "remote" ? "Remote only" : humanize(r)}</option>)}
        </NativeSelect>
      </div>
      <div>
        <Label htmlFor="p-auth">Authorized to work in (comma-separated)</Label>
        <Input id="p-auth" value={form.work_authorized_countries} onChange={(e) => set("work_authorized_countries", e.target.value)} placeholder="India" />
      </div>
      <div>
        <Label htmlFor="p-visa">Needs visa sponsorship abroad</Label>
        <NativeSelect id="p-visa" value={form.requires_visa_sponsorship} onChange={(e) => set("requires_visa_sponsorship", e.target.value as FormState["requires_visa_sponsorship"])}>
          <option value="">Not stated</option><option value="true">Yes</option><option value="false">No</option>
        </NativeSelect>
      </div>
      <div className="flex items-end">
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={form.willing_to_relocate} onChange={(e) => set("willing_to_relocate", e.target.checked)} className="size-4 accent-[var(--primary)]" />
          Willing to relocate
        </label>
      </div>
      <fieldset className="sm:col-span-2">
        <legend className="text-xs font-medium text-muted-foreground">Employment types (none = no preference)</legend>
        <div className="mt-1 flex flex-wrap gap-3">
          {EMPLOYMENT.map((t) => (
            <label key={t} className="flex items-center gap-1.5 text-sm">
              <input type="checkbox" className="size-4 accent-[var(--primary)]" checked={form.preferred_employment_types.includes(t)}
                onChange={(e) => set("preferred_employment_types", e.target.checked ? [...form.preferred_employment_types, t] : form.preferred_employment_types.filter((x) => x !== t))} />
              {humanize(t)}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="sm:col-span-2"><Label htmlFor="p-sum">Professional summary (sent to Claude for matching)</Label><Textarea id="p-sum" value={form.profile_summary} onChange={(e) => set("profile_summary", e.target.value)} maxLength={5000} /></div>
      <div className="flex flex-wrap items-center gap-3 sm:col-span-2">
        <Button type="submit" disabled={busy}>{profile ? "Save profile" : "Create profile"}</Button>
        {saved && <span role="status" className="text-sm text-success">{saved}</span>}
      </div>
      {error && <div className="sm:col-span-2"><ErrorState error={error} /></div>}
    </form>
  );
}

function Skills({ profile, onChange }: { profile: Profile; onChange: () => void }) {
  const [name, setName] = useState("");
  const [primary, setPrimary] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const add = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setError(null);
    try { await api.addSkill(profile.id, { name: name.trim(), is_primary: primary }); setName(""); setPrimary(false); onChange(); }
    catch (err) { setError(err as ApiError); }
  };
  const remove = async (skillId: string) => {
    setError(null);
    try { await api.removeSkill(profile.id, skillId); onChange(); } catch (err) { setError(err as ApiError); }
  };
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1.5" aria-label="Skills">
        {profile.skills.length === 0 && <Unknown label="No skills listed" />}
        {profile.skills.map((s) => (
          <Badge key={s.skill_id} variant={s.is_primary ? "default" : "secondary"} className="py-1">
            {s.name}{s.is_primary && " ★"}
            <button type="button" aria-label={`Remove ${s.name}`} onClick={() => remove(s.skill_id)} className="ml-0.5 rounded hover:bg-black/10"><X className="size-3" /></button>
          </Badge>
        ))}
      </div>
      <form onSubmit={add} className="flex flex-wrap items-center gap-2">
        <Input aria-label="New skill" value={name} onChange={(e) => setName(e.target.value)} placeholder="Add a skill, e.g. Kafka" className="max-w-xs" maxLength={150} />
        <label className="flex items-center gap-1.5 text-sm"><input type="checkbox" className="size-4" checked={primary} onChange={(e) => setPrimary(e.target.checked)} /> Primary</label>
        <Button type="submit" variant="outline" size="sm"><Plus /> Add</Button>
      </form>
      {error && <ErrorState error={error} />}
    </div>
  );
}

function MatchingPanel({ profile }: { profile: Profile }) {
  const status = useApi((s) => api.matchingStatus(profile.id, s), [profile.id, profile.profile_hash]);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const run = async (kind: "screen" | "evaluate") => {
    setError(null); setMessage(null);
    try {
      const res = kind === "screen" ? await api.screen(profile.id) : await api.evaluate(profile.id);
      setMessage(kind === "screen"
        ? `Screened ${res.examined} jobs: ${res.pending} queued for Claude, ${res.excluded} excluded, ${res.unchanged} unchanged.`
        : "Claude evaluation started in the background. Refresh in a minute.");
      status.reload();
    } catch (err) { setError(err as ApiError); }
  };
  const s = status.data;
  return (
    <div className="space-y-3 text-sm">
      {status.error ? <ErrorState error={status.error} onRetry={status.reload} /> : !s ? <LoadingState rows={2} label="Loading matching status" /> : (
        <dl className="grid grid-cols-2 gap-y-1 sm:grid-cols-4">
          {Object.entries(s.tasks).map(([k, v]) => (
            <div key={k}><dt className="text-xs text-muted-foreground">{humanize(k)}</dt><dd className="font-medium tabular-nums">{v}</dd></div>
          ))}
          <div><dt className="text-xs text-muted-foreground">Claude CLI</dt><dd>{s.claude.available ? <Badge variant="success">available</Badge> : <Badge variant="destructive">unavailable</Badge>}</dd></div>
          <div><dt className="text-xs text-muted-foreground">Model / prompt</dt><dd>{s.claude.model} · {s.claude.prompt_version}</dd></div>
          {s.next_attempt_at && <div className="col-span-2"><dt className="text-xs text-muted-foreground">Paused until</dt><dd>{formatDateTime(s.next_attempt_at)}</dd></div>}
          {s.evaluation_running && <div className="col-span-2"><Badge>Evaluation running</Badge></div>}
        </dl>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" onClick={() => run("screen")}>Screen jobs (rules)</Button>
        <Button size="sm" onClick={() => run("evaluate")} disabled={!s?.claude.available || s?.evaluation_running}>Evaluate with Claude</Button>
      </div>
      {message && <p role="status" className="text-success">{message}</p>}
      {error && <ErrorState error={error} />}
    </div>
  );
}

function SystemSettings() {
  const { data, error, reload } = useApi((s) => api.publicSettings(s), []);
  if (error) return <ErrorState error={error} onRetry={reload} />;
  if (!data) return <LoadingState rows={3} label="Loading settings" />;
  const sections: [string, Record<string, unknown>][] = [
    ["Scoring weights", data.matching.weights],
    ["Recommendation thresholds", data.matching.recommendation],
    ["Matching", { missing_required_penalty: data.matching.missing_required_penalty, max_missing_required_penalty: data.matching.max_missing_required_penalty, min_prescore_for_ai: data.matching.min_prescore_for_ai, experience_tolerance_years: data.matching.experience_tolerance_years, salary_tolerance: data.matching.salary_tolerance }],
    ["Claude CLI", { enabled: data.claude.enabled, model: data.claude.model, batch_size: data.claude.batch_size, max_batches_per_run: data.claude.max_batches_per_run }],
    ["Job lifecycle", data.lifecycle],
    ["Crawler", data.crawler],
  ];
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted-foreground">Read-only. Edit <Cmd>config/settings.yaml</Cmd> and restart the API to change these. {data.app.name} v{data.app.version} ({data.app.environment}).</p>
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {sections.map(([title, values]) => (
          <div key={title} className="rounded-md border p-3">
            <p className="mb-1 text-xs font-semibold">{title}</p>
            <dl className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-0.5 text-xs">
              {Object.entries(values).map(([k, v]) => (
                <div key={k} className="contents"><dt className="text-muted-foreground">{humanize(k)}</dt><dd className="text-right tabular-nums">{String(v)}</dd></div>
              ))}
            </dl>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function SettingsPage() {
  const { profile, data, error, loading, reload } = useActiveProfile();
  return (
    <div className="space-y-4">
      <PageHeader title="Settings" description="Candidate preferences used for matching, and the system configuration that is safe to show." />
      {error ? <ErrorState error={error} onRetry={reload} /> : loading && !data ? <LoadingState rows={6} label="Loading profile" /> : (
        <>
          <Card>
            <CardHeader>
              <CardTitle>Candidate profile</CardTitle>
              <CardDescription>{profile ? "Changes are recorded in the profile history and trigger re-screening." : "No profile yet. Nothing is filled in for you: leave unknown fields empty."}</CardDescription>
            </CardHeader>
            <CardContent><ProfileForm key={profile?.profile_hash ?? "new"} profile={profile} onSaved={reload} /></CardContent>
          </Card>
          {profile && (
            <>
              <Card><CardHeader><CardTitle>Skills</CardTitle><CardDescription>★ = primary skill</CardDescription></CardHeader><CardContent><Skills profile={profile} onChange={reload} /></CardContent></Card>
              <Card><CardHeader><CardTitle>Matching</CardTitle><CardDescription>Screening is deterministic; evaluation uses the Claude Code CLI on your subscription.</CardDescription></CardHeader><CardContent><MatchingPanel profile={profile} /></CardContent></Card>
            </>
          )}
        </>
      )}
      <Card><CardHeader><CardTitle>System configuration</CardTitle></CardHeader><CardContent><SystemSettings /></CardContent></Card>
    </div>
  );
}
