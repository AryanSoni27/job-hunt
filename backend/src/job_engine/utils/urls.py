"""URL / domain helpers: parsing, canonical URLs and company-domain extraction.

No public-suffix list is bundled, so ``company_domain`` keeps the full host
(minus ``www.`` and common careers sub-domains such as ``careers.``/``jobs.``).
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
RESERVED_TLDS = frozenset({
    "localhost", "local", "internal", "lan", "home", "corp", "intranet", "invalid",
    "test", "example", "onion", "arpa",
})
TRACKING_PARAMS = re.compile(r"^(utm_[a-z]+|gclid|fbclid|mc_[a-z]+|ref|source|gh_src|lever-source.*)$",
                             re.IGNORECASE)
_SLD = frozenset({"co", "com", "org", "net", "ac", "gov", "edu", "ltd", "plc"})  # co.uk, com.au...
CAREER_SUBDOMAINS = ("careers.", "career.", "jobs.", "job.", "work.", "apply.", "join.", "hiring.")

# Hosts that are never a company's own website (social, aggregators, hosting...).
GENERIC_HOSTS = frozenset({
    "linkedin.com", "github.com", "gitlab.com", "bitbucket.org", "twitter.com", "x.com",
    "facebook.com", "instagram.com", "youtube.com", "medium.com", "substack.com",
    "angel.co", "wellfound.com", "crunchbase.com", "glassdoor.com", "glassdoor.co.in",
    "indeed.com", "naukri.com", "monster.com", "ycombinator.com", "producthunt.com",
    "wikipedia.org", "google.com", "goo.gl", "bit.ly", "t.co", "notion.site", "notion.so",
    "notion.com", "typeform.com", "forms.gle", "airtable.com", "trello.com", "docs.google.com",
    "sites.google.com", "wordpress.com", "blogspot.com", "wixsite.com", "carrd.co",
    "herokuapp.com", "vercel.app", "netlify.app", "github.io", "web.archive.org",
    "stackoverflow.com", "weworkremotely.com", "remoteok.com", "remoteok.io",
})
# ATS / hiring-platform hosts: a link here is a careers source, not the company website.
ATS_HOSTS = frozenset({
    "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "recruitee.com",
    "personio.de", "personio.com", "teamtailor.com", "myworkdayjobs.com", "workday.com",
    "smartrecruiters.com", "rippling.com", "bamboohr.com", "breezy.hr", "jobvite.com",
    "icims.com", "taleo.net", "successfactors.com", "successfactors.eu", "freshteam.com",
    "zohorecruit.com", "zohorecruit.in", "keka.com", "darwinbox.in", "jazzhr.com",
    "applytojob.com", "homerun.co", "recruiterbox.com", "pinpointhq.com", "comeet.com",
    "join.com", "jobs.ch", "hirehive.com", "dover.com", "gem.com", "eightfold.ai",
    "oraclecloud.com", "ultipro.com", "paylocity.com", "adp.com", "hire.trakstar.com",
})


def ensure_scheme(value: str) -> str:
    value = value.strip()
    return value if "://" in value else f"https://{value}"


def _clean_host(host: str | None) -> str | None:
    if not host:
        return None
    host = host.strip().rstrip(".").lower()
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    return host or None


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def is_public_hostname(host: str | None) -> bool:
    """Syntactically a public DNS name (not an IP literal, localhost or reserved TLD)."""
    if not host or len(host) > 253 or is_ip_literal(host):
        return False
    labels = host.split(".")
    if len(labels) < 2 or labels[-1] in RESERVED_TLDS or labels[-1].isdigit():
        return False
    return all(_LABEL.match(label) for label in labels)


def parse_http_url(value: str | None):
    """``urlsplit`` result for an http(s) URL with a public host, else ``None``."""
    if not value or not isinstance(value, str) or len(value) > 2000:
        return None
    try:
        parts = urlsplit(ensure_scheme(value))
        host = _clean_host(parts.hostname)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not is_public_hostname(host):
        return None
    if parts.username or parts.password or (port not in (None, 80, 443)):
        return None
    return parts._replace(scheme=parts.scheme.lower(), netloc=host)


def host_of(value: str | None) -> str | None:
    parts = parse_http_url(value)
    return parts.netloc if parts else None


def host_matches(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def canonical_url(value: str | None, *, keep_query: bool = True) -> str | None:
    """https, lower-case host without ``www.``, no fragment/default port/tracking
    params, sorted query, no trailing slash (except root)."""
    parts = parse_http_url(value)
    if parts is None:
        return None
    host = parts.netloc.removeprefix("www.")
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    query = ""
    if keep_query and parts.query:
        pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if not TRACKING_PARAMS.match(k)]
        query = urlencode(sorted(pairs))
    return urlunsplit(("https", host, path, query, ""))


def normalize_domain(value: str | None) -> str | None:
    """Lower-case public host without ``www.`` from a URL or bare host."""
    host = host_of(value)
    return host.removeprefix("www.") if host else None


def is_ats_host(host: str | None) -> bool:
    return bool(host) and host_matches(host, ATS_HOSTS)


def is_generic_host(host: str | None) -> bool:
    return bool(host) and host_matches(host, GENERIC_HOSTS)


def company_domain(value: str | None) -> str | None:
    """The company's own website domain, or ``None`` when the URL points to a
    social/aggregator/ATS host (those are never treated as a company website)."""
    domain = normalize_domain(value)
    if not domain or is_generic_host(domain) or is_ats_host(domain):
        return None
    for prefix in CAREER_SUBDOMAINS:
        rest = domain.removeprefix(prefix)
        if rest != domain and rest.count(".") >= 1 and rest.split(".")[0] not in _SLD:
            return rest
    return domain
