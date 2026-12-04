import { ArrowLeft, ExternalLink } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ErrorState, LoadingState, StatusBadge, Unknown, Value } from "@/components/common";
import { MatchExplanation } from "@/components/MatchExplanation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { type ApiError, api } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { experienceLabel, formatDate, formatDateTime, humanize, salaryLabel } from "@/lib/utils";

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="contents">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

export default function JobDetailPage() {
  const { jobId = "" } = useParams();
  const navigate = useNavigate();
  const { data: job, error, loading, reload } = useApi((s) => api.job(jobId, s), [jobId]);
  const [tracking, setTracking] = useState<ApiError | null>(null);

  if (error) return <ErrorState error={error} onRetry={error.kind === "not_found" ? undefined : reload} />;
  if (loading || !job) return <LoadingState rows={8} label="Loading job" />;

  const apply = job.application_url;
  const track = async () => {
    setTracking(null);
    try {
      await api.createApplication({ job_id: job.id, status: "saved" });
      reload();
    } catch (e) {
      setTracking(e as ApiError);
    }
  };

  return (
    <div className="space-y-4">
      <Button variant="ghost" size="sm" onClick={() => navigate(-1)}><ArrowLeft /> Back</Button>
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">{job.title}</h1>
          <p className="text-sm text-muted-foreground">
            <Link to={`/companies?q=${encodeURIComponent(job.company.name)}`} className="hover:underline">{job.company.name}</Link>
            {" · "}{job.location ?? "Location not stated"}
          </p>
          <div className="mt-2 flex flex-wrap gap-1.5">
            <StatusBadge value={job.status} />
            {job.remote_type !== "unknown" && <Badge variant="secondary">{humanize(job.remote_type)}</Badge>}
            {job.employment_type && <Badge variant="secondary">{humanize(job.employment_type)}</Badge>}
            {job.duplicate_of_job_id && <Link to={`/jobs/${job.duplicate_of_job_id}`}><Badge variant="warning">Duplicate of another posting</Badge></Link>}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {apply ? (
            <Button asChild><a href={apply} target="_blank" rel="noopener noreferrer">Apply on employer site <ExternalLink /></a></Button>
          ) : (
            <Button asChild variant="outline"><a href={job.source_url} target="_blank" rel="noopener noreferrer">Open posting <ExternalLink /></a></Button>
          )}
          {job.application ? (
            <Button asChild variant="outline"><Link to="/applications">Tracked: {humanize(job.application.status)}</Link></Button>
          ) : (
            <Button variant="outline" onClick={track}>Track application</Button>
          )}
        </div>
      </div>
      {tracking && <ErrorState error={tracking} />}

      <div className="grid gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Card>
            <CardHeader><CardTitle>Details</CardTitle></CardHeader>
            <CardContent>
              <dl className="grid grid-cols-[minmax(0,10rem)_1fr] gap-x-4 gap-y-1.5 text-sm">
                <Field label="Location"><Value>{[job.city, job.state, job.country].filter(Boolean).join(", ") || job.location}</Value></Field>
                <Field label="Remote type">{job.remote_type === "unknown" ? <Unknown /> : humanize(job.remote_type)}</Field>
                <Field label="Employment type"><Value>{job.employment_type && humanize(job.employment_type)}</Value></Field>
                <Field label="Experience"><Value>{experienceLabel(job.experience_min_years, job.experience_max_years)}</Value></Field>
                <Field label="Seniority"><Value>{job.seniority_level && humanize(job.seniority_level)}</Value></Field>
                <Field label="Salary"><Value>{salaryLabel(job.salary)}</Value></Field>
                <Field label="Posted"><Value>{formatDate(job.posted_at)}</Value></Field>
                <Field label="First seen">{formatDateTime(job.first_seen_at)}</Field>
                <Field label="Last seen">{formatDateTime(job.last_seen_at)}</Field>
                {job.closed_at && <Field label="Closed">{formatDateTime(job.closed_at)}</Field>}
                <Field label="Source">
                  {job.source.provider ?? (job.source.type ? humanize(job.source.type) : <Unknown label="Unknown" />)}
                  {job.career_source && <> · <a className="text-primary hover:underline" href={job.career_source.url} target="_blank" rel="noopener noreferrer">{job.career_source.board_identifier ?? "careers page"}</a></>}
                </Field>
                <Field label="Application URL">{apply ? <a className="break-all text-primary hover:underline" href={apply} target="_blank" rel="noopener noreferrer">{apply}</a> : <Unknown label="Not provided by the source" />}</Field>
                <Field label="Posting URL"><a className="break-all text-primary hover:underline" href={job.source_url} target="_blank" rel="noopener noreferrer">{job.source_url}</a></Field>
                <Field label="External ID"><Value>{job.external_job_id}</Value></Field>
              </dl>
            </CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle>Description</CardTitle></CardHeader>
            <CardContent>
              {job.description_text ? (
                <div className="max-h-[36rem] overflow-y-auto whitespace-pre-wrap text-sm leading-relaxed">{job.description_text}</div>
              ) : <Unknown label="The source provided no description" />}
            </CardContent>
          </Card>
        </div>
        <div className="space-y-4">
          <Card>
            <CardHeader><CardTitle>Match</CardTitle></CardHeader>
            <CardContent><MatchExplanation match={job.match} screening={job.screening} /></CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle>History</CardTitle></CardHeader>
            <CardContent>
              {job.history.length === 0 ? <p className="text-sm text-muted-foreground">No recorded changes.</p> : (
                <ol className="space-y-2 text-sm">
                  {job.history.map((h) => (
                    <li key={h.id} className="flex items-start justify-between gap-2">
                      <Badge variant="secondary">{humanize(h.change_type)}</Badge>
                      <span className="text-xs text-muted-foreground">{formatDateTime(h.discovered_at)}</span>
                    </li>
                  ))}
                </ol>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
