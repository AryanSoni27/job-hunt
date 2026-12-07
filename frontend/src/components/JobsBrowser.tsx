import { ExternalLink, Search, X } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, NativeSelect } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import type { Facets, JobBrief } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { experienceLabel, humanize, relativeTime } from "@/lib/utils";
import { EmptyState, ErrorState, LoadingState, Pagination, ScoreBadge, StatusBadge, Unknown } from "./common";

const FILTER_KEYS = ["q", "country", "location", "remote_type", "max_experience", "provider", "status", "min_score", "sort", "order"] as const;
const PAGE_SIZE = 25;

export function JobRow({ job }: { job: JobBrief }) {
  const exp = experienceLabel(job.experience_min_years, job.experience_max_years);
  return (
    <TableRow>
      <TableCell className="max-w-[340px]">
        <Link to={`/jobs/${job.id}`} className="font-medium text-foreground hover:text-primary hover:underline">
          {job.title}
        </Link>
        <div className="text-xs text-muted-foreground">{job.company.name}</div>
      </TableCell>
      <TableCell className="text-sm">
        {job.location ?? (job.country ? job.country : <Unknown />)}
        {job.remote_type !== "unknown" && (
          <Badge variant="secondary" className="ml-1.5">{humanize(job.remote_type)}</Badge>
        )}
      </TableCell>
      <TableCell className="hidden text-sm md:table-cell">{exp ?? <Unknown />}</TableCell>
      <TableCell className="hidden text-sm lg:table-cell">
        {job.source.provider ?? (job.source.type === "career_page" ? "Career page" : <Unknown label="Unknown" />)}
      </TableCell>
      <TableCell className="text-sm text-muted-foreground" title={job.first_seen_at}>
        {relativeTime(job.first_seen_at)}
      </TableCell>
      <TableCell>
        {job.match ? <ScoreBadge score={job.match.score} recommendation={job.match.recommendation} /> : <span className="text-xs text-muted-foreground">—</span>}
      </TableCell>
      <TableCell className="hidden sm:table-cell">
        {job.status !== "active" ? <StatusBadge value={job.status} /> : (
          <a
            href={job.application_url ?? job.source_url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-xs text-primary hover:underline"
            aria-label={`Open posting for ${job.title}`}
          >
            Open <ExternalLink className="size-3" />
          </a>
        )}
      </TableCell>
    </TableRow>
  );
}

export function JobTable({ jobs }: { jobs: JobBrief[] }) {
  return (
    <Card className="overflow-hidden">
      <Table>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead>Role</TableHead>
            <TableHead>Location</TableHead>
            <TableHead className="hidden md:table-cell">Experience</TableHead>
            <TableHead className="hidden lg:table-cell">Source</TableHead>
            <TableHead>Found</TableHead>
            <TableHead>Match</TableHead>
            <TableHead className="hidden sm:table-cell"><span className="sr-only">Link</span></TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {jobs.map((j) => <JobRow key={j.id} job={j} />)}
        </TableBody>
      </Table>
    </Card>
  );
}

function FilterBar({ facets, params, setParams }: { facets: Facets | null; params: URLSearchParams; setParams: (p: URLSearchParams) => void }) {
  const [q, setQ] = useState(params.get("q") ?? "");
  const [location, setLocation] = useState(params.get("location") ?? "");
  const update = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value); else next.delete(key);
    next.delete("offset");
    setParams(next);
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const next = new URLSearchParams(params);
    for (const [k, v] of [["q", q], ["location", location]] as const) {
      if (v.trim()) next.set(k, v.trim()); else next.delete(k);
    }
    next.delete("offset");
    setParams(next);
  };
  const active = FILTER_KEYS.some((k) => params.get(k));
  return (
    <form onSubmit={submit} className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6" aria-label="Job filters">
      <div className="col-span-2 sm:col-span-3 lg:col-span-2">
        <Label htmlFor="f-q" title="Matches the title or company, and whole words in the job description">Keyword (title, company, description)</Label>
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-muted-foreground" aria-hidden />
          <Input id="f-q" value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. Java backend" className="pl-8" />
        </div>
      </div>
      <div>
        <Label htmlFor="f-country">Country</Label>
        <NativeSelect id="f-country" value={params.get("country") ?? ""} onChange={(e) => update("country", e.target.value)}>
          <option value="">Any</option>
          {facets?.countries.map((c) => (
            <option key={c.value} value={c.value}>{c.value === "unknown" ? "Not stated" : c.value} ({c.count})</option>
          ))}
        </NativeSelect>
      </div>
      <div>
        <Label htmlFor="f-location">Location contains</Label>
        <Input id="f-location" value={location} onChange={(e) => setLocation(e.target.value)} onBlur={submit} placeholder="Pune" />
      </div>
      <div>
        <Label htmlFor="f-remote">Remote type</Label>
        <NativeSelect id="f-remote" value={params.get("remote_type") ?? ""} onChange={(e) => update("remote_type", e.target.value)}>
          <option value="">Any</option>
          {["remote", "hybrid", "onsite", "unknown"].map((r) => <option key={r} value={r}>{r === "unknown" ? "Not stated" : humanize(r)}</option>)}
        </NativeSelect>
      </div>
      <div>
        <Label htmlFor="f-exp">Max. required experience</Label>
        <NativeSelect id="f-exp" value={params.get("max_experience") ?? ""} onChange={(e) => update("max_experience", e.target.value)}>
          <option value="">Any</option>
          {[1, 2, 3, 5, 8].map((y) => <option key={y} value={y}>≤ {y} yrs (or not stated)</option>)}
        </NativeSelect>
      </div>
      <div>
        <Label htmlFor="f-provider">ATS provider</Label>
        <NativeSelect id="f-provider" value={params.get("provider") ?? ""} onChange={(e) => update("provider", e.target.value)}>
          <option value="">Any</option>
          {facets?.providers.map((p) => <option key={p.value} value={p.value}>{p.label ?? p.value} ({p.count})</option>)}
        </NativeSelect>
      </div>
      <div>
        <Label htmlFor="f-status">Status</Label>
        <NativeSelect id="f-status" value={params.get("status") ?? ""} onChange={(e) => update("status", e.target.value)}>
          <option value="">Active</option>
          {["expired", "closed", "archived", "all"].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
        </NativeSelect>
      </div>
      <div>
        <Label htmlFor="f-score">Min. match score</Label>
        <NativeSelect id="f-score" value={params.get("min_score") ?? ""} onChange={(e) => update("min_score", e.target.value)}>
          <option value="">Any</option>
          {[45, 65, 80].map((s) => <option key={s} value={s}>≥ {s}</option>)}
        </NativeSelect>
      </div>
      <div>
        <Label htmlFor="f-sort">Sort by</Label>
        <NativeSelect id="f-sort" value={`${params.get("sort") ?? "first_seen"}:${params.get("order") ?? "desc"}`}
          onChange={(e) => {
            const [sort, order] = e.target.value.split(":");
            const next = new URLSearchParams(params);
            next.set("sort", sort); next.set("order", order); next.delete("offset");
            setParams(next);
          }}>
          <option value="first_seen:desc">Newest found</option>
          <option value="posted:desc">Posted date</option>
          <option value="score:desc">Match score</option>
          <option value="company:asc">Company A–Z</option>
          <option value="title:asc">Title A–Z</option>
        </NativeSelect>
      </div>
      <div className="flex items-end gap-2">
        <Button type="submit" size="sm" className="h-9">Apply</Button>
        {active && (
          <Button type="button" variant="ghost" size="sm" className="h-9" onClick={() => { setQ(""); setLocation(""); setParams(new URLSearchParams()); }}>
            <X /> Clear
          </Button>
        )}
      </div>
    </form>
  );
}

export function JobsBrowser({ fixed = {}, emptyHint }: { fixed?: Record<string, string | number>; emptyHint?: React.ReactNode }) {
  const [params, setParams] = useSearchParams();
  const facets = useApi((s) => api.facets(s), []);
  const offset = Number(params.get("offset") ?? 0) || 0;
  const query: Record<string, string | number> = { limit: PAGE_SIZE, offset, ...fixed };
  for (const key of FILTER_KEYS) {
    const v = params.get(key);
    if (v) query[key] = v;
  }
  const key = JSON.stringify(query);
  const jobs = useApi((s) => api.jobs(query, s), [key]);
  const filtered = FILTER_KEYS.some((k) => params.get(k));

  return (
    <div>
      <FilterBar facets={facets.data} params={params} setParams={setParams} />
      {jobs.error ? (
        <ErrorState error={jobs.error} onRetry={jobs.reload} />
      ) : jobs.loading && !jobs.data ? (
        <LoadingState rows={8} label="Loading jobs" />
      ) : jobs.data && jobs.data.items.length === 0 ? (
        filtered ? (
          <EmptyState title="No jobs match these filters">Try removing a filter or widening the search.</EmptyState>
        ) : (
          <EmptyState title="No jobs yet">{emptyHint}</EmptyState>
        )
      ) : jobs.data ? (
        <div aria-busy={jobs.loading}>
          <JobTable jobs={jobs.data.items} />
          <Pagination
            total={jobs.data.total}
            limit={jobs.data.limit}
            offset={jobs.data.offset}
            onChange={(o) => { const next = new URLSearchParams(params); next.set("offset", String(o)); setParams(next); }}
          />
        </div>
      ) : null}
    </div>
  );
}
