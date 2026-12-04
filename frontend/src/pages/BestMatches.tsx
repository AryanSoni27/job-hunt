import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp, ExternalLink } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState, LoadingState, PageHeader, RecommendationBadge } from "@/components/common";
import { NoMatchesHint } from "@/components/hints";
import { ComponentBars } from "@/components/MatchExplanation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { NativeSelect } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api } from "@/lib/api";
import type { MatchResultWithJob } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useActiveProfile } from "@/lib/useProfile";
import { humanize } from "@/lib/utils";

const PAGE = 20;

function MatchCard({ m }: { m: MatchResultWithJob }) {
  const [open, setOpen] = useState(false);
  return (
    <Card>
      <CardContent className="p-4">
        <div className="flex items-start gap-4">
          <div className="flex w-14 shrink-0 flex-col items-center">
            <span className="text-2xl font-semibold tabular-nums">{Math.round(m.overall_score)}</span>
            <span className="text-[10px] text-muted-foreground">/ 100</span>
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <Link to={`/jobs/${m.job_id}`} className="font-medium hover:text-primary hover:underline">{m.job.title}</Link>
              <RecommendationBadge value={m.recommendation} />
              {m.job.remote_type !== "unknown" && <Badge variant="secondary">{humanize(m.job.remote_type)}</Badge>}
            </div>
            <p className="text-xs text-muted-foreground">{m.job.company ?? "Unknown company"} · {m.job.location ?? "Location not stated"}</p>
            {m.explanation && <p className="mt-2 text-sm leading-relaxed">{m.explanation}</p>}
            {m.missing_required_skills.length > 0 && (
              <div className="mt-2 flex flex-wrap items-center gap-1 text-xs">
                <span className="text-muted-foreground">Missing required:</span>
                {m.missing_required_skills.map((s) => <Badge key={s} variant="destructive">{s}</Badge>)}
              </div>
            )}
            {m.missing_preferred_skills.length > 0 && (
              <div className="mt-1 flex flex-wrap items-center gap-1 text-xs">
                <span className="text-muted-foreground">Missing preferred:</span>
                {m.missing_preferred_skills.map((s) => <Badge key={s} variant="warning">{s}</Badge>)}
              </div>
            )}
            {open && m.details?.components && (
              <div className="mt-3 max-w-md"><ComponentBars components={m.details.components} weights={m.details.weights} /></div>
            )}
          </div>
          <div className="flex shrink-0 flex-col items-end gap-1">
            <Button asChild variant="outline" size="sm">
              <a href={m.job.url} target="_blank" rel="noopener noreferrer" aria-label={`Open ${m.job.title}`}>Open <ExternalLink /></a>
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
              {open ? <ChevronUp /> : <ChevronDown />} Scores
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

export default function BestMatchesPage() {
  const { profile, error: pErr, loading: pLoading, reload: pReload } = useActiveProfile();
  const [minScore, setMinScore] = useState("0");
  const [rec, setRec] = useState("");
  const [offset, setOffset] = useState(0);
  const results = useApi(
    (s) => (profile ? api.matchResults(profile.id, { min_score: minScore, recommendation: rec, limit: PAGE, offset }, s) : Promise.resolve({ items: [] })),
    [profile?.id, minScore, rec, offset],
  );

  const header = <PageHeader title="Best Matches" description="Ranked by overall score. Scores combine Claude's judgement (stack, Spring, experience) with rule-based location and employment checks." />;
  if (pErr) return <>{header}<ErrorState error={pErr} onRetry={pReload} /></>;
  if (pLoading) return <>{header}<LoadingState label="Loading profile" /></>;
  if (!profile) return <>{header}<EmptyState title="No candidate profile">Create your profile in <Link className="text-primary underline" to="/settings">Settings</Link> first.</EmptyState></>;

  return (
    <>
      {header}
      <div className="mb-3 flex flex-wrap items-end gap-3">
        <div className="w-40">
          <Label htmlFor="m-score">Min. score</Label>
          <NativeSelect id="m-score" value={minScore} onChange={(e) => { setMinScore(e.target.value); setOffset(0); }}>
            {["0", "45", "65", "80"].map((v) => <option key={v} value={v}>{v === "0" ? "Any" : `≥ ${v}`}</option>)}
          </NativeSelect>
        </div>
        <div className="w-48">
          <Label htmlFor="m-rec">Recommendation</Label>
          <NativeSelect id="m-rec" value={rec} onChange={(e) => { setRec(e.target.value); setOffset(0); }}>
            <option value="">Any</option>
            {["strong_match", "good_match", "partial_match", "poor_match"].map((r) => <option key={r} value={r}>{humanize(r)}</option>)}
          </NativeSelect>
        </div>
      </div>
      {results.error ? <ErrorState error={results.error} onRetry={results.reload} />
        : results.loading ? <LoadingState rows={5} label="Loading matches" />
        : results.data && results.data.items.length === 0 ? (
          offset > 0 || minScore !== "0" || rec ? <EmptyState title="No matches with these filters" /> : <EmptyState title="No evaluated matches yet"><NoMatchesHint /></EmptyState>
        ) : (
          <div className="space-y-2">
            {results.data?.items.map((m) => <MatchCard key={m.id} m={m} />)}
            <div className="flex justify-end gap-1 pt-2">
              <Button variant="outline" size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} aria-label="Previous page"><ChevronLeft /></Button>
              <Button variant="outline" size="sm" disabled={(results.data?.items.length ?? 0) < PAGE} onClick={() => setOffset(offset + PAGE)} aria-label="Next page"><ChevronRight /></Button>
            </div>
          </div>
        )}
    </>
  );
}
