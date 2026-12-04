import { ChevronDown, ChevronRight, ExternalLink, Search } from "lucide-react";
import { type FormEvent, Fragment, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Cmd, EmptyState, ErrorState, LoadingState, PageHeader, Pagination, StatusBadge, Unknown } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, NativeSelect } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { humanize, relativeTime } from "@/lib/utils";

const PAGE = 50;

function Sources({ companyId }: { companyId: string }) {
  const { data, error, reload } = useApi((s) => api.companySources(companyId, s), [companyId]);
  if (error) return <ErrorState error={error} onRetry={reload} />;
  if (!data) return <LoadingState rows={2} label="Loading sources" />;
  if (data.length === 0) return <p className="text-sm text-muted-foreground">No career sources registered. Detect them with <Cmd>python scripts/discover_companies.py detect</Cmd>.</p>;
  return (
    <ul className="space-y-1.5 text-sm">
      {data.map((s) => (
        <li key={s.id} className="flex flex-wrap items-center gap-2">
          <StatusBadge value={s.review_status} />
          <span className="font-medium">{s.provider ? humanize(s.provider) : humanize(s.source_type)}</span>
          <a href={s.source_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 break-all text-primary hover:underline">
            {s.board_identifier ?? s.source_url} <ExternalLink className="size-3" />
          </a>
          {!s.is_active && <span className="text-xs text-muted-foreground">inactive</span>}
          <span className="text-xs text-muted-foreground">
            {s.last_successful_fetch_at ? `last fetched ${relativeTime(s.last_successful_fetch_at)}` : "never fetched"}
          </span>
          {s.last_error && <span className="text-xs text-destructive" title={s.last_error}>error: {s.last_error.slice(0, 80)}</span>}
        </li>
      ))}
    </ul>
  );
}

export default function CompaniesPage() {
  const [params, setParams] = useSearchParams();
  const [q, setQ] = useState(params.get("q") ?? "");
  const [open, setOpen] = useState<string | null>(null);
  const offset = Number(params.get("offset") ?? 0) || 0;
  const review = params.get("review_status") ?? "";
  const query = { q: params.get("q") ?? "", review_status: review, limit: PAGE, offset };
  const { data, error, reload } = useApi((s) => api.companies(query, s), [JSON.stringify(query)]);
  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value); else next.delete(key);
    if (key !== "offset") next.delete("offset");
    setParams(next);
  };
  const submit = (e: FormEvent) => { e.preventDefault(); set("q", q.trim()); };

  return (
    <>
      <PageHeader title="Companies" description="Company registry and career sources. Only verified companies and sources are collected." />
      <form onSubmit={submit} className="mb-3 flex flex-wrap items-end gap-2">
        <div className="w-full max-w-xs">
          <Label htmlFor="c-q">Name or domain</Label>
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-muted-foreground" aria-hidden />
            <Input id="c-q" value={q} onChange={(e) => setQ(e.target.value)} className="pl-8" />
          </div>
        </div>
        <div className="w-44">
          <Label htmlFor="c-review">Review status</Label>
          <NativeSelect id="c-review" value={review} onChange={(e) => set("review_status", e.target.value)}>
            <option value="">Any</option>
            {["pending_review", "verified", "rejected"].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
          </NativeSelect>
        </div>
        <Button type="submit" size="sm" className="h-9">Search</Button>
      </form>
      {error ? <ErrorState error={error} onRetry={reload} />
        : !data ? <LoadingState rows={8} label="Loading companies" />
        : data.items.length === 0 ? (
          <EmptyState title={params.get("q") || review ? "No companies match" : "No companies yet"}>
            {!params.get("q") && !review && <>Import or discover companies: <Cmd>python scripts/discover_companies.py import-csv companies.csv</Cmd></>}
          </EmptyState>
        ) : (
          <>
            <Card className="overflow-hidden">
              <Table>
                <TableHeader><TableRow className="hover:bg-transparent">
                  <TableHead className="w-8"><span className="sr-only">Expand</span></TableHead>
                  <TableHead>Company</TableHead><TableHead>Review</TableHead>
                  <TableHead className="hidden md:table-cell">Discovered via</TableHead>
                  <TableHead className="text-right">Sources</TableHead><TableHead className="text-right">Active jobs</TableHead>
                </TableRow></TableHeader>
                <TableBody>
                  {data.items.map((c) => (
                    <Fragment key={c.id}>
                      <TableRow>
                        <TableCell>
                          <Button variant="ghost" size="icon" className="size-7" aria-expanded={open === c.id} aria-label={`Show sources of ${c.name}`}
                            onClick={() => setOpen(open === c.id ? null : c.id)}>
                            {open === c.id ? <ChevronDown /> : <ChevronRight />}
                          </Button>
                        </TableCell>
                        <TableCell>
                          <div className="font-medium">{c.name}</div>
                          <div className="text-xs text-muted-foreground">
                            {c.website_url ? <a className="hover:underline" href={c.website_url} target="_blank" rel="noopener noreferrer">{c.website_domain ?? c.website_url}</a> : <Unknown label="No website" />}
                          </div>
                        </TableCell>
                        <TableCell><StatusBadge value={c.review_status} /></TableCell>
                        <TableCell className="hidden text-sm md:table-cell">{humanize(c.discovery_source)}</TableCell>
                        <TableCell className="text-right tabular-nums">{c.source_count ?? "—"}</TableCell>
                        <TableCell className="text-right tabular-nums">{c.active_jobs ?? "—"}</TableCell>
                      </TableRow>
                      {open === c.id && (
                        <TableRow className="bg-muted/20 hover:bg-muted/20">
                          <TableCell /><TableCell colSpan={5}><Sources companyId={c.id} /></TableCell>
                        </TableRow>
                      )}
                    </Fragment>
                  ))}
                </TableBody>
              </Table>
            </Card>
            <Pagination total={data.total} limit={data.limit} offset={data.offset} onChange={(o) => set("offset", String(o))} />
          </>
        )}
    </>
  );
}
