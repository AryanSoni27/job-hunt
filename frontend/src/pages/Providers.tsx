import { ExternalLink } from "lucide-react";
import { EmptyState, ErrorState, LoadingState, PageHeader, StatusBadge } from "@/components/common";
import { Card } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { humanize, relativeTime } from "@/lib/utils";

export default function ProvidersPage() {
  const { data, error, reload } = useApi((s) => api.providers(s), []);
  return (
    <>
      <PageHeader title="ATS Providers" description="Support level of each adapter and the health of the sources that use it." />
      {error ? <ErrorState error={error} onRetry={reload} />
        : !data ? <LoadingState rows={8} label="Loading providers" />
        : data.length === 0 ? <EmptyState title="No providers">Seed reference data with <code>python scripts/seed_reference_data.py</code>.</EmptyState>
        : (
          <Card className="overflow-hidden">
            <Table>
              <TableHeader><TableRow className="hover:bg-transparent">
                <TableHead>Provider</TableHead><TableHead>Support</TableHead>
                <TableHead className="text-right">Sources in use</TableHead>
                <TableHead className="text-right">Pending review</TableHead>
                <TableHead className="text-right">Failing</TableHead>
                <TableHead className="text-right">Active jobs</TableHead>
                <TableHead className="hidden md:table-cell">Last success</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {data.map((p) => (
                  <TableRow key={p.id}>
                    <TableCell>
                      <div className="font-medium">{p.name}</div>
                      <div className="text-xs text-muted-foreground">
                        {humanize(p.provider_type)}
                        {p.documentation_url && <> · <a className="inline-flex items-center gap-0.5 hover:underline" href={p.documentation_url} target="_blank" rel="noopener noreferrer">docs <ExternalLink className="size-3" /></a></>}
                      </div>
                    </TableCell>
                    <TableCell><StatusBadge value={p.support_level} /></TableCell>
                    <TableCell className="text-right tabular-nums">{p.sources_verified_active} <span className="text-muted-foreground">/ {p.sources_total}</span></TableCell>
                    <TableCell className="text-right tabular-nums">{p.sources_pending_review}</TableCell>
                    <TableCell className={`text-right tabular-nums ${p.sources_failing ? "text-destructive" : ""}`}>{p.sources_failing}</TableCell>
                    <TableCell className="text-right tabular-nums">{p.active_jobs}</TableCell>
                    <TableCell className="hidden text-sm text-muted-foreground md:table-cell">{relativeTime(p.last_successful_fetch_at) ?? "never"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Card>
        )}
    </>
  );
}
