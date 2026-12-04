import { useState } from "react";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { EmptyState, ErrorState, LoadingState, PageHeader } from "@/components/common";
import { NoJobsHint } from "@/components/hints";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { NativeSelect } from "@/components/ui/input";
import { api } from "@/lib/api";
import type { Bucket } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { humanize } from "@/lib/utils";

const AXIS = { fontSize: 11, fill: "var(--muted-foreground)" };

function BarCard({ title, description, data, horizontal = true }: { title: string; description?: string; data: Bucket[]; horizontal?: boolean }) {
  const rows = data.map((d) => ({ ...d, label: humanize(d.label) }));
  return (
    <Card>
      <CardHeader><CardTitle>{title}</CardTitle>{description && <CardDescription>{description}</CardDescription>}</CardHeader>
      <CardContent>
        {rows.length === 0 ? <p className="py-8 text-center text-sm text-muted-foreground">No data yet</p> : (
          <div className="h-64" role="img" aria-label={`${title} chart`}>
            <ResponsiveContainer width="100%" height="100%">
              {horizontal ? (
                <BarChart data={rows} layout="vertical" margin={{ left: 8, right: 16 }}>
                  <CartesianGrid horizontal={false} stroke="var(--border)" />
                  <XAxis type="number" allowDecimals={false} tick={AXIS} />
                  <YAxis type="category" dataKey="label" width={120} tick={AXIS} />
                  <Tooltip />
                  <Bar dataKey="count" name="Jobs" fill="var(--chart-1)" radius={[0, 3, 3, 0]} />
                </BarChart>
              ) : (
                <BarChart data={rows} margin={{ right: 8 }}>
                  <CartesianGrid vertical={false} stroke="var(--border)" />
                  <XAxis dataKey="label" tick={AXIS} />
                  <YAxis allowDecimals={false} tick={AXIS} />
                  <Tooltip />
                  <Bar dataKey="count" name="Count" fill="var(--chart-2)" radius={[3, 3, 0, 0]} />
                </BarChart>
              )}
            </ResponsiveContainer>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

export default function AnalyticsPage() {
  const [days, setDays] = useState(30);
  const { data, error, reload } = useApi((s) => api.analytics(days, s), [days]);
  const header = (
    <PageHeader title="Analytics" description="Discovery trends and breakdowns of active jobs."
      actions={
        <NativeSelect aria-label="Period" value={days} onChange={(e) => setDays(Number(e.target.value))} className="w-36">
          {[7, 30, 90, 180].map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </NativeSelect>
      } />
  );
  if (error) return <>{header}<ErrorState error={error} onRetry={reload} /></>;
  if (!data) return <>{header}<LoadingState rows={6} label="Loading analytics" /></>;
  const empty = data.series.every((p) => p.discovered === 0 && p.expired === 0) && data.by_country.length === 0;
  return (
    <div className="space-y-4">
      {header}
      {empty && <EmptyState title="No job data yet"><NoJobsHint /></EmptyState>}
      <Card>
        <CardHeader><CardTitle>Discovered vs expired per day</CardTitle></CardHeader>
        <CardContent>
          <div className="h-64" role="img" aria-label="Jobs discovered and expired per day">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={data.series} margin={{ right: 8 }}>
                <CartesianGrid vertical={false} stroke="var(--border)" />
                <XAxis dataKey="date" tick={AXIS} tickFormatter={(d: string) => d.slice(5)} minTickGap={20} />
                <YAxis allowDecimals={false} tick={AXIS} />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Area type="monotone" dataKey="discovered" name="Discovered" stroke="var(--chart-1)" fill="var(--chart-1)" fillOpacity={0.15} />
                <Area type="monotone" dataKey="expired" name="Expired" stroke="var(--chart-4)" fill="var(--chart-4)" fillOpacity={0.1} />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </CardContent>
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <BarCard title="By country" description="'Unknown' = not stated by the source" data={data.by_country} />
        <BarCard title="By ATS provider" data={data.by_provider} />
        <BarCard title="Remote type" data={data.by_remote_type} />
        <BarCard title="Employment type" data={data.by_employment_type} />
        <BarCard title="Top companies" data={data.top_companies} />
        <BarCard title="Match score distribution" description="Latest evaluation per job" data={data.score_histogram} horizontal={false} />
      </div>
    </div>
  );
}
