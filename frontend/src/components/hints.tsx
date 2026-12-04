import { Cmd } from "./common";

export function NoJobsHint() {
  return (
    <div className="space-y-1 text-left">
      <p>The database has no collected jobs yet. Jobs come only from real sources: verify companies and their career sources, then collect:</p>
      <ol className="list-decimal space-y-0.5 pl-5">
        <li>Discover companies: <Cmd>python scripts/discover_companies.py run</Cmd></li>
        <li>Review them in <em>Companies</em> (only verified sources are collected)</li>
        <li>Collect ATS boards: <Cmd>python scripts/collect_jobs.py</Cmd></li>
        <li>Crawl career pages: <Cmd>python scripts/crawl_careers.py run</Cmd></li>
      </ol>
    </div>
  );
}

export function NoMatchesHint() {
  return (
    <div className="space-y-1 text-left">
      <p>Matches appear after screening and the Claude evaluation have run for your profile:</p>
      <ol className="list-decimal space-y-0.5 pl-5">
        <li><Cmd>python scripts/match_jobs.py screen</Cmd> (deterministic, fast)</li>
        <li><Cmd>python scripts/match_jobs.py evaluate</Cmd> (Claude Code CLI)</li>
      </ol>
      <p>Both can also be started from <em>Settings</em>.</p>
    </div>
  );
}
