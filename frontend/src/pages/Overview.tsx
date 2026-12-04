import { ArrowRight } from "lucide-react";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState, LoadingState, PageHeader, StatCard, StatusBadge } from "@/components/common";
import { NoJobsHint, NoMatchesHint } from "@/components/hints";
import { JobTable } from "@/components/JobsBrowser";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { formatDateTime, humanize, relativeTime } from "@/lib/utils";

export default function OverviewPage() {
  const { data, error, reload } = useApi((s) => api.overview(s), []);
  if (error) return <><PageHeader title="Overview" /><ErrorState error={error} onRetry={reload} /></>;
  if (!data) return <><PageHeader title="Overview" /><LoadingState rows={6} label="Loading overview" /></>;
  const { jobs, companies, sources } = data;
  return (
    <div className="space-y-5">
      <PageHeader title="Overview" description={`Updated ${formatDateTime(data.generated_at)}`}
        actions={<Button variant="outline" size="sm" onClick={reload}>Refresh</Button>} />
      <section aria-label="Discovery totals" className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <StatCard label="Active jobs" value={jobs.active} hint={`${jobs.total} stored in total`} />
        <StatCard label="New (24 h)" value={jobs.new_24h} hint={`${jobs.new_7d} in the last 7 days`} />
        <StatCard label="Expired" value={jobs.expired} hint={`${jobs.duplicates} linked duplicates`} />
        <StatCard label="Companies" value={companies.total} hint={`${companies.verified} verified · ${companies.pending_review} to review`} tone={companies.pending_review ? "warn" : undefined} />
        <StatCard label="Sources in use" value={sources.verified_active} hint={`${sources.healthy} healthy · ${sources.never_checked} never checked`} />
        <StatCard label="Failing sources" value={sources.failing} tone={sources.failing ? "bad" : "good"} hint={`${sources.stale} stale (> 3 days)`} />
      </section>

      <div className="grid gap-4 xl:grid-cols-3">
        <Card className="xl:col-span-2">
          <CardHeader className="flex-row items-center justify-between">
            <div>
              <CardTitle>Best matches</CardTitle>
              <CardDescription>{data.profile ? `For ${data.profile.full_name}` : "No active candidate profile"}</CardDescription>
            </div>
            <Button asChild variant="ghost" size="sm"><Link to="/matches">All matches <ArrowRight /></Link></Button>
          </CardHeader>
          <CardContent>
            {!data.profile ? (
              <EmptyState title="No candidate profile">Create your profile in <Link className="text-primary underline" to="/settings">Settings</Link> to enable matching.</EmptyState>
            ) : jobs.active === 0 ? (
              <EmptyState title="No jobs collected yet"><NoJobsHint /></EmptyState>
            ) : data.best_matches.length === 0 ? (
              <EmptyState title="No evaluated matches yet"><NoMatchesHint /></EmptyState>
            ) : (
              <JobTable jobs={data.best_matches} />
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Source health</CardTitle>
            <CardDescription>Verified, active career sources</CardDescription>
          </CardHeader>
          <CardContent>
            <dl className="grid grid-cols-2 gap-y-2 text-sm">
              {([["Healthy", sources.healthy], ["Failing", sources.failing], ["Stale", sources.stale], ["Never checked", sources.never_checked],
                ["Pending review", sources.pending_review], ["Inactive", sources.inactive]] as const).map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-muted-foreground">{k}</dt>
                  <dd className="text-right font-medium tabular-nums">{v}</dd>
                </div>
              ))}
            </dl>
            {data.profile && (
              <div className="mt-4 border-t pt-3 text-sm">
                <p className="mb-1 font-medium">Matching queue</p>
                <dl className="grid grid-cols-2 gap-y-1">
                  {Object.entries(data.matching).map(([k, v]) => (
                    <div key={k} className="contents"><dt className="text-muted-foreground">{humanize(k)}</dt><dd className="text-right tabular-nums">{v}</dd></div>
                  ))}
                </dl>
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader><CardTitle>Recent runs</CardTitle><CardDescription>Collection, crawling and discovery</CardDescription></CardHeader>
        <CardContent>
          {data.recent_runs.length === 0 ? (
            <EmptyState title="No runs yet"><NoJobsHint /></EmptyState>
          ) : (
            <Table>
              <TableHeader><TableRow className="hover:bg-transparent">
                <TableHead>Type</TableHead><TableHead>Status</TableHead><TableHead>Started</TableHead>
                <TableHead className="text-right">Sources</TableHead><TableHead className="text-right">Found</TableHead>
                <TableHead className="text-right">New</TableHead><TableHead className="text-right">Failed</TableHead>
                <TableHead className="hidden md:table-cell">Errors</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {data.recent_runs.map((r) => (
                  <TableRow key={r.id}>
                    <TableCell>{humanize(r.run_type)}</TableCell>
                    <TableCell><StatusBadge value={r.status} /></TableCell>
                    <TableCell title={r.started_at}>{relativeTime(r.started_at)}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.sources_processed}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.jobs_discovered}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.jobs_inserted}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.jobs_failed}</TableCell>
                    <TableCell className="hidden max-w-xs truncate text-xs text-muted-foreground md:table-cell" title={r.error_summary ?? ""}>{r.error_summary ?? "—"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
