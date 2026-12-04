import { type FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState, LoadingState, PageHeader, Pagination } from "@/components/common";
import { NoJobsHint } from "@/components/hints";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, NativeSelect } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import type { HistoryEntry } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { formatDateTime, humanize } from "@/lib/utils";

const TYPES = ["created", "updated", "reopened", "expired", "closed", "duplicate_linked", "duplicate_unlinked", "normalized"];
const VARIANT: Record<string, "success" | "muted" | "warning" | "default" | "secondary"> = {
  created: "success", expired: "muted", closed: "muted", reopened: "default", duplicate_linked: "warning",
};
const PAGE = 50;

function short(v: unknown): string {
  if (v === null || v === undefined) return "∅";
  const s = typeof v === "string" ? v : JSON.stringify(v);
  return s.length > 60 ? `${s.slice(0, 60)}…` : s;
}

export function Changes({ entry }: { entry: HistoryEntry }) {
  const prev = entry.previous_values ?? {};
  const next = entry.new_values ?? {};
  const keys = Array.from(new Set([...Object.keys(prev), ...Object.keys(next)]));
  if (keys.length === 0) return <span className="text-muted-foreground">—</span>;
  return (
    <ul className="space-y-0.5 text-xs">
      {keys.slice(0, 6).map((k) => (
        <li key={k}>
          <span className="font-medium">{humanize(k)}</span>:{" "}
          {k in prev && <><span className="text-muted-foreground line-through">{short(prev[k])}</span> → </>}
          <span>{short(next[k])}</span>
        </li>
      ))}
      {keys.length > 6 && <li className="text-muted-foreground">+{keys.length - 6} more</li>}
    </ul>
  );
}

export default function HistoryPage() {
  const [type, setType] = useState("");
  const [days, setDays] = useState("30");
  const [q, setQ] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const { data, error, reload } = useApi(
    (s) => api.history({ change_type: type, days, q: search, limit: PAGE, offset }, s), [type, days, search, offset]);
  const submit = (e: FormEvent) => { e.preventDefault(); setSearch(q.trim()); setOffset(0); };
  return (
    <>
      <PageHeader title="Job History" description="Every recorded change and lifecycle event (new, updated, expired, reopened, duplicates)." />
      <form onSubmit={submit} className="mb-3 flex flex-wrap items-end gap-2">
        <div className="w-full max-w-xs"><Label htmlFor="h-q">Title or company</Label><Input id="h-q" value={q} onChange={(e) => setQ(e.target.value)} /></div>
        <div className="w-44">
          <Label htmlFor="h-type">Change</Label>
          <NativeSelect id="h-type" value={type} onChange={(e) => { setType(e.target.value); setOffset(0); }}>
            <option value="">Any</option>
            {TYPES.map((t) => <option key={t} value={t}>{humanize(t)}</option>)}
          </NativeSelect>
        </div>
        <div className="w-36">
          <Label htmlFor="h-days">Period</Label>
          <NativeSelect id="h-days" value={days} onChange={(e) => { setDays(e.target.value); setOffset(0); }}>
            {[["1", "24 hours"], ["7", "7 days"], ["30", "30 days"], ["365", "1 year"]].map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </NativeSelect>
        </div>
        <Button type="submit" size="sm" className="h-9">Search</Button>
      </form>
      {error ? <ErrorState error={error} onRetry={reload} />
        : !data ? <LoadingState rows={8} label="Loading history" />
        : data.items.length === 0 ? (
          type || search ? <EmptyState title="No changes match" /> : <EmptyState title="No job changes recorded in this period"><NoJobsHint /></EmptyState>
        ) : (
          <>
            <Card className="overflow-hidden">
              <Table>
                <TableHeader><TableRow className="hover:bg-transparent">
                  <TableHead>When</TableHead><TableHead>Change</TableHead><TableHead>Job</TableHead><TableHead className="hidden md:table-cell">Details</TableHead>
                </TableRow></TableHeader>
                <TableBody>
                  {data.items.map((h) => (
                    <TableRow key={h.id}>
                      <TableCell className="whitespace-nowrap text-sm text-muted-foreground">{formatDateTime(h.discovered_at)}</TableCell>
                      <TableCell><Badge variant={VARIANT[h.change_type] ?? "secondary"}>{humanize(h.change_type)}</Badge></TableCell>
                      <TableCell>
                        <Link to={`/jobs/${h.job_id}`} className="font-medium hover:text-primary hover:underline">{h.job?.title}</Link>
                        <div className="text-xs text-muted-foreground">{h.job?.company}</div>
                      </TableCell>
                      <TableCell className="hidden md:table-cell"><Changes entry={h} /></TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Card>
            <Pagination total={data.total} limit={data.limit} offset={data.offset} onChange={setOffset} />
          </>
        )}
    </>
  );
}
