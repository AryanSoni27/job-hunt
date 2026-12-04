import { PageHeader } from "@/components/common";
import { NoJobsHint } from "@/components/hints";
import { JobsBrowser } from "@/components/JobsBrowser";

export function NewJobsPage() {
  return (
    <>
      <PageHeader title="New Jobs" description="Jobs first discovered in the last 7 days." />
      <JobsBrowser fixed={{ first_seen_days: 7 }} emptyHint={<NoJobsHint />} />
    </>
  );
}

export function AllJobsPage() {
  return (
    <>
      <PageHeader title="All Jobs" description="Searchable inventory. Duplicates linked to another posting are hidden." />
      <JobsBrowser emptyHint={<NoJobsHint />} />
    </>
  );
}
