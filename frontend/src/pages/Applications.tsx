import { useState } from "react";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState, LoadingState, PageHeader, Pagination, StatusBadge } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, NativeSelect } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { type ApiError, api } from "@/lib/api";
import type { Application, ApplicationStatus } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { formatDate, humanize } from "@/lib/utils";

const STATUSES: ApplicationStatus[] = ["saved", "applied", "assessment", "interview", "offer", "rejected", "withdrawn"];
const NEEDS_DATE = new Set<ApplicationStatus>(["applied", "assessment", "interview", "offer", "rejected"]);
const PAGE = 50;

function today() {
  return new Date().toISOString().slice(0, 10);
}

function Row({ app, onSaved }: { app: Application; onSaved: () => void }) {
  const [status, setStatus] = useState<ApplicationStatus>(app.status);
  const [applied, setApplied] = useState(app.applied_at?.slice(0, 10) ?? "");
  const [notes, setNotes] = useState(app.notes ?? "");
  const [error, setError] = useState<ApiError | null>(null);
  const [saving, setSaving] = useState(false);
  const dirty = status !== app.status || applied !== (app.applied_at?.slice(0, 10) ?? "") || notes !== (app.notes ?? "");
  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.updateApplication(app.id, {
        status, notes: notes || null, applied_at: applied ? new Date(`${applied}T12:00:00Z`).toISOString() : null,
      });
      onSaved();
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setSaving(false);
    }
  };
  return (
    <TableRow>
      <TableCell className="max-w-xs">
        <Link to={`/jobs/${app.job_id}`} className="font-medium hover:text-primary hover:underline">{app.job?.title}</Link>
        <div className="text-xs text-muted-foreground">{app.job?.company} · {app.job?.location ?? "Location not stated"}</div>
        {app.job && app.job.status !== "active" && <StatusBadge value={app.job.status} />}
      </TableCell>
      <TableCell>
        <NativeSelect aria-label="Application status" value={status} className="h-8 w-36"
          onChange={(e) => {
            const next = e.target.value as ApplicationStatus;
            setStatus(next);
            if (NEEDS_DATE.has(next) && !applied) setApplied(today());
          }}>
          {STATUSES.map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
        </NativeSelect>
      </TableCell>
      <TableCell>
        <Input type="date" aria-label="Applied on" value={applied} onChange={(e) => setApplied(e.target.value)} className="h-8 w-36" />
      </TableCell>
      <TableCell className="hidden md:table-cell">
        <Input aria-label="Notes" value={notes} onChange={(e) => setNotes(e.target.value)} className="h-8" placeholder="Notes" maxLength={5000} />
      </TableCell>
      <TableCell className="text-right">
        <Button size="sm" variant={dirty ? "default" : "outline"} disabled={!dirty || saving} onClick={save}>Save</Button>
        {error && <p role="alert" className="mt-1 text-xs text-destructive">{error.message}</p>}
      </TableCell>
    </TableRow>
  );
}

export default function ApplicationsPage() {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const { data, error, reload } = useApi((s) => api.applications({ status, limit: PAGE, offset }, s), [status, offset]);
  return (
    <>
      <PageHeader title="Applications" description="Applications you track manually. The engine never applies on your behalf." />
      <div className="mb-3 flex flex-wrap gap-1" role="group" aria-label="Filter by status">
        <Button size="sm" variant={status === "" ? "default" : "outline"} onClick={() => { setStatus(""); setOffset(0); }}>All</Button>
        {STATUSES.map((s) => (
          <Button key={s} size="sm" variant={status === s ? "default" : "outline"} onClick={() => { setStatus(s); setOffset(0); }}>
            {humanize(s)}{data ? ` (${data.counts[s] ?? 0})` : ""}
          </Button>
        ))}
      </div>
      {error ? <ErrorState error={error} onRetry={reload} />
        : !data ? <LoadingState rows={5} label="Loading applications" />
        : data.items.length === 0 ? (
          <EmptyState title={status ? `No applications with status "${humanize(status)}"` : "No tracked applications"}>
            Open a job and choose <em>Track application</em> to start tracking it here.
          </EmptyState>
        ) : (
          <>
            <Card className="overflow-hidden">
              <Table>
                <TableHeader><TableRow className="hover:bg-transparent">
                  <TableHead>Job</TableHead><TableHead>Status</TableHead><TableHead>Applied on</TableHead>
                  <TableHead className="hidden md:table-cell">Notes</TableHead><TableHead><span className="sr-only">Save</span></TableHead>
                </TableRow></TableHeader>
                <TableBody>{data.items.map((a) => <Row key={`${a.id}-${a.updated_at}`} app={a} onSaved={reload} />)}</TableBody>
              </Table>
            </Card>
            <Pagination total={data.total} limit={data.limit} offset={data.offset} onChange={setOffset} />
            <p className="mt-2 text-xs text-muted-foreground">Dates are stored as entered; last updated {formatDate(data.items[0]?.updated_at)}.</p>
          </>
        )}
    </>
  );
}
