import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

const dateFmt = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "short", day: "numeric" });
const dateTimeFmt = new Intl.DateTimeFormat(undefined, {
  year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
});
const numberFmt = new Intl.NumberFormat();

export function formatDate(value: string | null | undefined): string | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : dateFmt.format(d);
}

export function formatDateTime(value: string | null | undefined): string | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : dateTimeFmt.format(d);
}

export function formatNumber(value: number | null | undefined): string {
  return value == null ? "—" : numberFmt.format(value);
}

export function relativeTime(value: string | null | undefined, now: Date = new Date()): string | null {
  if (!value) return null;
  const then = new Date(value).getTime();
  if (Number.isNaN(then)) return null;
  const minutes = Math.round((now.getTime() - then) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days} d ago`;
  return formatDate(value);
}

/** "remote_type" -> "Remote type", "full_time" -> "Full time". */
export function humanize(value: string | null | undefined): string {
  if (!value) return "";
  const text = value.replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function experienceLabel(min: number | null, max: number | null): string | null {
  if (min == null && max == null) return null;
  if (min != null && max != null) return min === max ? `${min} yrs` : `${min}–${max} yrs`;
  if (min != null) return `${min}+ yrs`;
  return `up to ${max} yrs`;
}

export function salaryLabel(s: { min: number | null; max: number | null; currency: string | null; period: string | null } | null): string | null {
  if (!s) return null;
  const fmt = (n: number) => numberFmt.format(n);
  const range = s.min != null && s.max != null ? `${fmt(s.min)}–${fmt(s.max)}` : s.min != null ? `from ${fmt(s.min)}` : `up to ${fmt(s.max as number)}`;
  const per: Record<string, string> = { hourly: "hour", daily: "day", weekly: "week", monthly: "month", yearly: "year" };
  return [s.currency, range, s.period ? `/ ${per[s.period] ?? s.period}` : null].filter(Boolean).join(" ");
}
