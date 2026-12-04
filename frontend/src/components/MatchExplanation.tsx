import { Badge } from "@/components/ui/badge";
import type { MatchResult, Screening } from "@/lib/types";
import { formatDateTime, humanize } from "@/lib/utils";
import { RecommendationBadge, Unknown } from "./common";

const COMPONENT_LABELS: Record<string, string> = {
  core_stack: "Java / backend", framework: "Spring ecosystem", experience: "Experience",
  location: "Location / remote", employment_salary: "Employment / salary",
};

export function ComponentBars({ components, weights }: { components: Record<string, { score: number; source?: string; basis?: string | null }>; weights?: Record<string, number> }) {
  return (
    <ul className="space-y-2" aria-label="Score components">
      {Object.entries(COMPONENT_LABELS).map(([key, label]) => {
        const c = components[key];
        if (!c) return null;
        return (
          <li key={key}>
            <div className="flex items-baseline justify-between text-xs">
              <span className="font-medium">{label}{weights?.[key] != null && <span className="ml-1 text-muted-foreground">(weight {weights[key]})</span>}</span>
              <span className="tabular-nums">{Math.round(c.score)}{c.source && <span className="ml-1 text-muted-foreground">· {c.source}</span>}</span>
            </div>
            <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-muted" role="meter" aria-valuenow={c.score} aria-valuemin={0} aria-valuemax={100} aria-label={label}>
              <div className="h-full rounded-full bg-primary" style={{ width: `${Math.max(0, Math.min(100, c.score))}%` }} />
            </div>
            {c.basis && <p className="mt-0.5 text-[11px] text-muted-foreground">{c.basis}</p>}
          </li>
        );
      })}
    </ul>
  );
}

function SkillList({ label, skills, variant }: { label: string; skills: string[]; variant: "destructive" | "warning" }) {
  return (
    <div>
      <p className="mb-1 text-xs font-medium">{label}</p>
      {skills.length === 0 ? <p className="text-xs text-muted-foreground">None</p> : (
        <div className="flex flex-wrap gap-1">{skills.map((s) => <Badge key={s} variant={variant}>{s}</Badge>)}</div>
      )}
    </div>
  );
}

export function MatchExplanation({ match, screening }: { match: MatchResult | null; screening: Screening | null }) {
  if (!match) {
    if (screening?.status === "excluded") {
      return (
        <div className="space-y-2 text-sm">
          <p className="font-medium">Excluded by deterministic screening</p>
          <ul className="list-disc space-y-0.5 pl-5 text-muted-foreground">
            {screening.exclusion_reasons.map((r) => <li key={r.rule + r.reason}><span className="font-medium text-foreground">{humanize(r.rule)}:</span> {r.reason}</li>)}
          </ul>
          {screening.prescore != null && <p className="text-xs text-muted-foreground">Rule-based prescore: {screening.prescore}</p>}
        </div>
      );
    }
    if (screening?.status === "pending") return <p className="text-sm text-muted-foreground">Screened (prescore {screening.prescore ?? "—"}); waiting for the Claude evaluation.</p>;
    if (screening?.status === "failed") return <p className="text-sm text-destructive">Evaluation failed: {screening.last_error}</p>;
    return <p className="text-sm text-muted-foreground">Not evaluated for your profile yet.</p>;
  }
  const d = match.details ?? {};
  return (
    <div className="space-y-4 text-sm">
      <div className="flex items-center gap-3">
        <span className="text-3xl font-semibold tabular-nums">{Math.round(match.overall_score)}</span>
        <div>
          <RecommendationBadge value={match.recommendation} />
          {d.missing_required_penalty ? <p className="mt-1 text-xs text-muted-foreground">Includes −{d.missing_required_penalty} for missing required skills</p> : null}
        </div>
      </div>
      {match.explanation && <p className="leading-relaxed">{match.explanation}</p>}
      {d.components && <ComponentBars components={d.components} weights={d.weights} />}
      <div className="grid gap-3 sm:grid-cols-2">
        <SkillList label="Missing required skills" skills={match.missing_required_skills} variant="destructive" />
        <SkillList label="Missing preferred skills" skills={match.missing_preferred_skills} variant="warning" />
      </div>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
        <dt className="text-muted-foreground">Work eligibility</dt><dd>{d.eligibility ? humanize(d.eligibility) : <Unknown label="Unknown" />}</dd>
        <dt className="text-muted-foreground">Visa sponsorship</dt><dd>{d.sponsorship && d.sponsorship !== "unknown" ? humanize(d.sponsorship) : <Unknown label="Not stated in posting" />}</dd>
        <dt className="text-muted-foreground">Evaluated</dt><dd>{formatDateTime(match.evaluated_at)}</dd>
        <dt className="text-muted-foreground">Model / prompt</dt><dd>{d.resolved_model ?? match.model_name} · {match.prompt_version}</dd>
      </dl>
      {(d.concerns?.length || d.flags?.length) ? (
        <div>
          <p className="mb-1 text-xs font-medium">Notes</p>
          <ul className="list-disc space-y-0.5 pl-5 text-xs text-muted-foreground">
            {d.concerns?.map((c) => <li key={c}>{c}</li>)}
            {d.flags?.map((f) => <li key={f.rule + f.note}>{f.note}</li>)}
          </ul>
        </div>
      ) : null}
    </div>
  );
}
