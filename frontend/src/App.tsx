import { lazy, Suspense } from "react";
import { Link, Route, Routes } from "react-router-dom";
import { EmptyState, LoadingState } from "@/components/common";
import { Layout } from "@/components/Layout";

const OverviewPage = lazy(() => import("@/pages/Overview"));
const AllJobsPage = lazy(() => import("@/pages/Jobs").then((m) => ({ default: m.AllJobsPage })));
const NewJobsPage = lazy(() => import("@/pages/Jobs").then((m) => ({ default: m.NewJobsPage })));
const JobDetailPage = lazy(() => import("@/pages/JobDetail"));
const BestMatchesPage = lazy(() => import("@/pages/BestMatches"));
const CompaniesPage = lazy(() => import("@/pages/Companies"));
const ProvidersPage = lazy(() => import("@/pages/Providers"));
const ApplicationsPage = lazy(() => import("@/pages/Applications"));
const HistoryPage = lazy(() => import("@/pages/History"));
const AnalyticsPage = lazy(() => import("@/pages/Analytics"));
const SettingsPage = lazy(() => import("@/pages/Settings"));

const page = (el: React.ReactNode) => <Suspense fallback={<LoadingState rows={6} label="Loading page" />}>{el}</Suspense>;

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={page(<OverviewPage />)} />
        <Route path="jobs" element={page(<AllJobsPage />)} />
        <Route path="jobs/new" element={page(<NewJobsPage />)} />
        <Route path="jobs/:jobId" element={page(<JobDetailPage />)} />
        <Route path="matches" element={page(<BestMatchesPage />)} />
        <Route path="companies" element={page(<CompaniesPage />)} />
        <Route path="providers" element={page(<ProvidersPage />)} />
        <Route path="applications" element={page(<ApplicationsPage />)} />
        <Route path="history" element={page(<HistoryPage />)} />
        <Route path="analytics" element={page(<AnalyticsPage />)} />
        <Route path="settings" element={page(<SettingsPage />)} />
        <Route path="*" element={<EmptyState title="Page not found"><Link className="text-primary underline" to="/">Back to overview</Link></EmptyState>} />
      </Route>
    </Routes>
  );
}
