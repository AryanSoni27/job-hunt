"""Classify search-result URLs and extract company names from page titles.

Classification looks at the URL first (ATS boards are recognised exactly), then
at known job-board / irrelevant hosts, then at careers-like paths. Snippets are
only used as weak hints for "uncertain"; they are never job descriptions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from job_engine.models.enums import SearchResultClass
from job_engine.services.ats_detection import DetectedBoard, detect_board
from job_engine.utils.text import company_name_problem
from job_engine.utils.urls import host_matches, parse_http_url

# Job boards, aggregators and company directories: leads, never sources of truth.
DIRECTORY_HOSTS = frozenset({
    "linkedin.com", "indeed.com", "indeed.co.in", "naukri.com", "glassdoor.com",
    "glassdoor.co.in", "monster.com", "monsterindia.com", "foundit.in", "instahyre.com",
    "cutshort.io", "wellfound.com", "angel.co", "ziprecruiter.com", "simplyhired.com",
    "timesjobs.com", "shine.com", "hirist.tech", "hirist.com", "iimjobs.com", "remoteok.com",
    "remoteok.io", "weworkremotely.com", "remotive.com", "builtin.com", "dice.com",
    "jooble.org", "adzuna.com", "adzuna.in", "careerbuilder.com", "apna.co",
    "freshersworld.com", "internshala.com", "upwork.com", "workingnomads.com",
    "himalayas.app", "jobgether.com", "otta.com", "levels.fyi", "ambitionbox.com",
    "crunchbase.com", "tracxn.com", "g2.com", "clutch.co", "talent.com", "jobrapido.com",
    "bebee.com", "jora.com", "learn4good.com", "jobsora.com", "whatjobs.com", "remote.co",
    "flexjobs.com", "relocate.me", "arc.dev", "turing.com", "toptal.com", "workatastartup.com",
    "ycombinator.com", "glints.com", "jobstreet.com", "seek.com.au", "stepstone.de",
    "xing.com", "totaljobs.com", "reed.co.uk", "efinancialcareers.com",
})
# Aggregator brands on any country TLD (simplyhired.co.in, indeed.de, jooble.org...).
DIRECTORY_BRANDS = frozenset({
    "linkedin", "indeed", "naukri", "glassdoor", "monster", "monsterindia", "foundit",
    "simplyhired", "jooble", "adzuna", "ziprecruiter", "careerbuilder", "talent", "jobrapido",
    "jora", "jobsora", "whatjobs", "bebee", "weekday", "instahyre", "cutshort", "hirist",
    "iimjobs", "timesjobs", "shine", "apna", "internshala", "wellfound", "glints", "jobstreet",
    "seek", "stepstone", "totaljobs", "reed", "xing", "remoteok", "remotive", "himalayas",
    "jobgether", "builtin", "dice", "efinancialcareers", "freshersworld", "ambitionbox",
})
IRRELEVANT_HOSTS = frozenset({
    "wikipedia.org", "youtube.com", "medium.com", "reddit.com", "quora.com", "github.com",
    "stackoverflow.com", "geeksforgeeks.org", "w3schools.com", "javatpoint.com",
    "baeldung.com", "spring.io", "udemy.com", "coursera.org", "tutorialspoint.com",
    "facebook.com", "twitter.com", "x.com", "instagram.com", "pinterest.com",
    "dev.to", "hashnode.dev", "substack.com", "scribd.com", "slideshare.net",
    "duckduckgo.com", "google.com", "bing.com",
})
_CAREER_SEGMENT = re.compile(
    r"^(careers?|jobs?|join(-us)?|join-our-team|work-with-us|opportunities|openings|"
    r"open-positions|vacancies|hiring|current-openings)$", re.IGNORECASE)
_CAREER_SUBDOMAIN = re.compile(r"^(careers?|jobs?|join|work|hiring)\.", re.IGNORECASE)
_POSTING_HINT = re.compile(r"\d{3,}|[0-9a-f]{8}-[0-9a-f]{4}|(developer|engineer|architect|lead|"
                           r"intern|manager|analyst|consultant|specialist)", re.IGNORECASE)
_CAREER_WORDS = re.compile(r"\b(careers?|jobs?|hiring|vacanc|openings?|join (us|our team))",
                           re.IGNORECASE)
# Path shapes of one posting (vs. the board itself) per ATS.
_ATS_POSTING = {
    "greenhouse": re.compile(r"/jobs/\d+|[?&]gh_jid=\d+"),
    "lever": re.compile(r"^/[^/]+/[0-9a-f-]{20,}"),
    "ashby": re.compile(r"^/[^/]+/[0-9a-f-]{20,}"),
    "workable": re.compile(r"/j/[A-Za-z0-9]+"),
    "recruitee": re.compile(r"^/o/"),
    "personio": re.compile(r"^/job/\d+"),
    "teamtailor": re.compile(r"^/jobs/\d+"),
    "workday": re.compile(r"/job/"),
    "smartrecruiters": re.compile(r"^/[^/]+/\d+"),
}


@dataclass(frozen=True)
class Classification:
    kind: SearchResultClass
    reason: str
    board: DetectedBoard | None = None


def classify_url(url: str, title: str | None = None, snippet: str | None = None) -> Classification:
    parts = parse_http_url(url)
    if parts is None:
        return Classification(SearchResultClass.IRRELEVANT, "not a public http(s) URL")
    host = parts.netloc.removeprefix("www.")
    path = parts.path or "/"

    if board := detect_board(url):
        pattern = _ATS_POSTING.get(board.provider_key)
        target = path + (f"?{parts.query}" if parts.query else "")
        if pattern and pattern.search(target):
            return Classification(SearchResultClass.JOB_LISTING, f"{board.provider_key} posting", board)
        return Classification(SearchResultClass.ATS_BOARD, f"{board.provider_key} board", board)
    labels = host.split(".")
    brand = labels[-3] if len(labels) >= 3 and labels[-2] in ("co", "com", "org", "net") else         labels[-2] if len(labels) >= 2 else host
    if host_matches(host, DIRECTORY_HOSTS) or brand in DIRECTORY_BRANDS:
        return Classification(SearchResultClass.DIRECTORY, f"job board/directory host {host}")
    if host_matches(host, IRRELEVANT_HOSTS):
        return Classification(SearchResultClass.IRRELEVANT, f"non-employer host {host}")

    segments = [s for s in path.split("/") if s]
    career_index = next((i for i, s in enumerate(segments) if _CAREER_SEGMENT.match(s)), None)
    if career_index is not None or _CAREER_SUBDOMAIN.match(host):
        after = segments[career_index + 1:] if career_index is not None else segments
        if after and _POSTING_HINT.search(after[-1]):
            return Classification(SearchResultClass.JOB_LISTING, "posting path on company site")
        return Classification(SearchResultClass.CAREER_PAGE, "careers path on company site")
    text = f"{title or ''} {snippet or ''}"
    if _CAREER_WORDS.search(text):
        return Classification(SearchResultClass.UNCERTAIN, "mentions careers/jobs but URL is not a careers page")
    return Classification(SearchResultClass.IRRELEVANT, "no careers signal")


_TITLE_PATTERNS = (
    re.compile(r"^job application for .+? at (?P<name>.+)$", re.IGNORECASE),  # Greenhouse
    re.compile(r"^(?:jobs|careers|current openings|open positions|job openings|working|"
               r"open roles) (?:at|@) (?P<name>.+?)(?:\s+[|\-–—:]\s.*)?$", re.IGNORECASE),
    re.compile(r"^(?P<name>.+?)\s+[|\-–—:]\s+(?:careers?|jobs|job openings|open positions|"
               r"join us|work with us|current openings)\b.*$", re.IGNORECASE),
    re.compile(r"^(?P<name>.+?) (?:careers|jobs)$", re.IGNORECASE),
)
_PROVIDER_TITLE = {
    "lever": re.compile(r"^(?P<name>[^|\-–—]+?) - .+$"),  # "Acme - Backend Engineer"
    "ashby": re.compile(r"^.+? @ (?P<name>.+)$"),  # "Backend Engineer @ Acme"
}
_NOT_A_COMPANY = re.compile(
    r"\b(developers?|engineers?|engineering|java|spring|backend|remote|hiring|jobs?|careers?|"
    r"india|pune|bengaluru|bangalore|hyderabad|apply|positions?|openings?|vacanc\w*|"
    r"salary|salaries|resume|interview|freshers?|work from home|wfh)\b", re.IGNORECASE)


def company_name_from_title(title: str | None, provider: str | None = None) -> str | None:
    """A company name only when the title has an unambiguous careers-page shape."""
    if not title:
        return None
    text = " ".join(title.split())
    patterns = list(_TITLE_PATTERNS)
    if provider in _PROVIDER_TITLE:
        patterns.insert(0, _PROVIDER_TITLE[provider])
    for pattern in patterns:
        match = pattern.match(text)
        if not match:
            continue
        name = match.group("name").strip(" -–—|:·.")
        if name and not company_name_problem(name) and not _NOT_A_COMPANY.search(name) \
                and len(name.split()) <= 6:
            return name
    return None
