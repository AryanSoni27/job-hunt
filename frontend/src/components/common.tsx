import { AlertTriangle, ChevronLeft, ChevronRight, Inbox, RefreshCw, WifiOff } from "lucide-react";
import type { ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import type { ApiError } from "@/lib/api";
import type { Recommendation } from "@/lib/types";
import { cn, formatNumber, humanize } from "@/lib/utils";

export function PageHeader({ title, description, actions }: { title: string; description?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        {description && <p className="mt-0.5 text-sm text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

/** Explicit marker for data the source did not provide. Never replaced by a guess. */
export function Unknown({ label = "Not stated" }: { label?: string }) {
  return <span className="text-muted-foreground/80 italic">{label}</span>;
}

export function Value({ children, unknown }: { children: ReactNode; unknown?: string }) {
  return children === null || children === undefined || children === "" ? <Unknown label={unknown} /> : <>{children}</>;
}

export function LoadingState({ rows = 5, label = "Loading" }: { rows?: number; label?: string }) {
  return (
    <div role="status" aria-label={label} className="flex flex-col gap-2">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-9 w-full" />
      ))}
      <span className="sr-only">{label}…</span>
    </div>
  );
}

const ERROR_TITLES: Partial<Record<ApiError["kind"], string>> = {
  network: "Backend unreachable",
  validation: "Invalid request",
  not_found: "Not found",
  conflict: "Conflict",
};

export function ErrorState({ error, onRetry }: { error: ApiError; onRetry?: () => void }) {
  const Icon = error.kind === "network" ? WifiOff : AlertTriangle;
  return (
    <Card role="alert" className="border-destructive/30 bg-destructive/5">
      <CardContent className="flex flex-col gap-2 p-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-start gap-3">
          <Icon className="mt-0.5 size-5 shrink-0 text-destructive" aria-hidden />
          <div>
            <p className="text-sm font-medium">
              {ERROR_TITLES[error.kind] ?? "Something went wrong"}
            </p>
            <p className="text-sm text-muted-foreground">{error.message}</p>
            {error.messages.length > 1 && (
              <ul className="mt-1 list-disc pl-4 text-xs text-muted-foreground">
                {error.messages.map((m) => <li key={m}>{m}</li>)}
              </ul>
            )}
          </div>
        </div>
        {onRetry && (
          <Button variant="outline" size="sm" onClick={onRetry}>
            <RefreshCw /> Retry
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

export function EmptyState({ title, children, icon: Icon = Inbox }: { title: string; children?: ReactNode; icon?: typeof Inbox }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed bg-card px-6 py-10 text-center">
      <Icon className="mb-2 size-8 text-muted-foreground/60" aria-hidden />
      <p className="text-sm font-medium">{title}</p>
      {children && <div className="mt-1 max-w-lg text-sm text-muted-foreground">{children}</div>}
    </div>
  );
}

export function Cmd({ children }: { children: string }) {
  return <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">{children}</code>;
}

export function StatCard({ label, value, hint, tone }: { label: string; value: number | string | null; hint?: ReactNode; tone?: "warn" | "bad" | "good" }) {
  return (
    <Card>
      <CardContent className="p-4">
        <p className="text-xs font-medium text-muted-foreground">{label}</p>
        <p className={cn("mt-1 text-2xl font-semibold tabular-nums",
          tone === "bad" && "text-destructive", tone === "warn" && "text-[oklch(0.55_0.12_70)]", tone === "good" && "text-success")}>
          {typeof value === "number" ? formatNumber(value) : (value ?? "—")}
        </p>
        {hint && <p className="mt-0.5 text-xs text-muted-foreground">{hint}</p>}
      </CardContent>
    </Card>
  );
}

const REC_VARIANT: Record<Recommendation, "success" | "default" | "warning" | "muted"> = {
  strong_match: "success", good_match: "default", partial_match: "warning", poor_match: "muted",
};

export function RecommendationBadge({ value }: { value: Recommendation }) {
  return <Badge variant={REC_VARIANT[value]}>{humanize(value)}</Badge>;
}

export function ScoreBadge({ score, recommendation }: { score: number; recommendation?: Recommendation }) {
  const variant = recommendation ? REC_VARIANT[recommendation] : score >= 65 ? "success" : score >= 45 ? "warning" : "muted";
  return (
    <Badge variant={variant} className="tabular-nums" title={recommendation ? humanize(recommendation) : undefined}>
      {score.toFixed(0)}
    </Badge>
  );
}

const STATUS_VARIANT: Record<string, "success" | "muted" | "destructive" | "warning" | "default" | "secondary"> = {
  active: "success", expired: "muted", closed: "muted", archived: "muted", verified: "success",
  pending_review: "warning", rejected: "destructive", succeeded: "success", failed: "destructive",
  partially_succeeded: "warning", running: "default", cancelled: "muted", supported: "success",
  partial: "warning", unsupported: "destructive", not_implemented: "muted",
};

export function StatusBadge({ value }: { value: string }) {
  return <Badge variant={STATUS_VARIANT[value] ?? "secondary"}>{humanize(value)}</Badge>;
}

export function Pagination({ total, limit, offset, onChange }: { total: number; limit: number; offset: number; onChange: (offset: number) => void }) {
  if (total <= limit && offset === 0) return null;
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil(total / limit));
  return (
    <nav aria-label="Pagination" className="flex items-center justify-between gap-2 pt-3 text-sm text-muted-foreground">
      <span>
        {formatNumber(Math.min(offset + 1, total))}–{formatNumber(Math.min(offset + limit, total))} of {formatNumber(total)}
      </span>
      <div className="flex items-center gap-1">
        <Button variant="outline" size="sm" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))} aria-label="Previous page">
          <ChevronLeft />
        </Button>
        <span className="px-2 tabular-nums">{page} / {pages}</span>
        <Button variant="outline" size="sm" disabled={offset + limit >= total} onClick={() => onChange(offset + limit)} aria-label="Next page">
          <ChevronRight />
        </Button>
      </div>
    </nav>
  );
}
