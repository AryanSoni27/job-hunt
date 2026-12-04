"""Stage 1: deterministic screening and rule-based component scores (M9).

A job is excluded only when it is *clearly* incompatible on stated facts. Each
exclusion keeps a rule name and a human-readable reason. Unknown values never
exclude: they become flags and a neutral score. Nothing about the job or the
candidate is guessed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from job_engine.config.settings import MatchingConfig
from job_engine.matching.profile import MatchProfile
from job_engine.matching.scoring import COMPONENTS, weighted_score
from job_engine.matching.text import detect_sponsorship, fold, found_terms, has_term

_ANNUAL = {"yearly": Decimal(1), "monthly": Decimal(12)}


@dataclass
class JobFacts:
    """The job fields the matcher reads (decoupled from the ORM for testing)."""

    title: str
    normalized_title: str | None = None
    description: str | None = None
    location: str | None = None
    city: str | None = None
    country: str | None = None
    remote_type: str = "unknown"
    employment_type: str | None = None
    experience_min: Decimal | None = None
    experience_max: Decimal | None = None
    salary_min: Decimal | None = None
    salary_max: Decimal | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    company: str | None = None

    @classmethod
    def from_job(cls, job: Any, company: str | None = None) -> JobFacts:
        def v(x: Any) -> Any:
            return x.value if hasattr(x, "value") else x
        return cls(
            title=job.title, normalized_title=job.normalized_title,
            description=job.description_text, location=job.location, city=job.city,
            country=job.country, remote_type=v(job.remote_type) or "unknown",
            employment_type=v(job.employment_type), experience_min=job.experience_min_years,
            experience_max=job.experience_max_years, salary_min=job.salary_min,
            salary_max=job.salary_max, salary_currency=job.salary_currency,
            salary_period=v(job.salary_period), company=company,
        )


@dataclass
class Screening:
    eligible: bool = True
    exclusions: list[dict[str, str]] = field(default_factory=list)
    flags: list[dict[str, str]] = field(default_factory=list)
    components: dict[str, dict[str, Any]] = field(default_factory=dict)
    facts: dict[str, Any] = field(default_factory=dict)
    prescore: float = 0.0

    def exclude(self, rule: str, reason: str) -> None:
        self.eligible = False
        self.exclusions.append({"rule": rule, "reason": reason})

    def flag(self, rule: str, note: str) -> None:
        self.flags.append({"rule": rule, "note": note})

    def score(self, name: str, value: float, basis: str) -> None:
        self.components[name] = {"score": round(max(0.0, min(100.0, value)), 1), "basis": basis}

    def as_dict(self) -> dict[str, Any]:
        return {"eligible": self.eligible, "exclusions": self.exclusions, "flags": self.flags,
                "components": self.components, "facts": self.facts, "prescore": self.prescore}


def screen(job: JobFacts, profile: MatchProfile, cfg: MatchingConfig) -> Screening:
    """Screen one job for one profile; always returns component scores and a prescore."""
    out = Screening()
    title = fold(f"{job.title} | {job.normalized_title or ''}")
    text = fold(f"{job.title}\n{job.description or ''}")
    years = profile.experience_years

    _title_rules(out, title, profile, cfg, years)
    _experience(out, job, title, cfg, years)
    _employment_salary(out, job, profile, cfg)
    sponsorship, evidence = detect_sponsorship(job.description)
    out.facts["sponsorship"] = sponsorship
    if evidence:
        out.facts["sponsorship_evidence"] = evidence
    _location(out, job, profile, sponsorship)
    _stack_scores(out, title, text, cfg)

    out.facts["candidate_skills_in_job"] = [s.name for s in profile.skills
                                            if any(has_term(text, a) for a in _aliases(s.key, cfg))]
    out.prescore = weighted_score({k: out.components[k]["score"] for k in COMPONENTS}, cfg.weights)
    return out


def _aliases(key: str, cfg: MatchingConfig) -> list[str]:
    return [key, *cfg.skill_aliases.get(key, [])]


def _title_rules(out: Screening, title: str, profile: MatchProfile, cfg: MatchingConfig,
                 years: Decimal | None) -> None:
    targets = [t for t in profile.target_titles if has_term(title, fold(t))]
    if targets:
        out.facts["target_title_match"] = targets
    relevant = found_terms(title, cfg.relevant_title_terms + cfg.core_stack_terms)
    excluded = found_terms(title, cfg.excluded_title_terms)
    if excluded and not found_terms(title, cfg.core_stack_terms):
        out.exclude("title", f"title is a non-engineering role ({', '.join(excluded)})")
    elif not relevant and not targets:
        out.exclude("title", "title does not name a software engineering role")

    candidate_terms = [a for s in profile.skills for a in _aliases(s.key, cfg)] + cfg.core_stack_terms
    other = [t for t in found_terms(title, cfg.other_stack_terms) if t not in profile.skill_keys]
    if other and not found_terms(title, candidate_terms):
        out.exclude("stack", f"title names another stack the profile does not list ({', '.join(other)})")

    senior = found_terms(title, cfg.senior_title_terms)
    if senior:
        out.facts["senior_title_terms"] = senior
        if years is None:
            out.flag("seniority", f"title says {', '.join(senior)}; candidate experience not stated")
        elif years < Decimal(str(cfg.senior_title_min_years)):
            out.exclude("seniority", f"title says {', '.join(senior)} (usually "
                        f"{cfg.senior_title_min_years:g}+ years); candidate has {years} years")


def _experience(out: Screening, job: JobFacts, title: str, cfg: MatchingConfig,
                years: Decimal | None) -> None:
    lo, hi = job.experience_min, job.experience_max
    if years is None:
        out.flag("experience", "candidate experience not stated")
        out.score("experience", 50, "candidate experience unknown")
        return
    if lo is not None:
        tol = Decimal(str(cfg.experience_tolerance_years))
        if lo > years + tol:
            out.exclude("experience", f"job requires {lo}+ years; candidate has {years}")
        if years >= lo:
            if hi is not None and years > hi + 3:
                out.score("experience", 70, f"over the stated {lo}-{hi} years")
            else:
                out.score("experience", 100, f"within the stated {lo}{'-' + str(hi) if hi is not None else '+'} years")
        else:
            out.score("experience", 100 - float(lo - years) * 30, f"{lo - years} years short of {lo}")
        return
    if found_terms(title, cfg.senior_title_terms):
        out.score("experience", 15, "senior title, no stated range")
    elif found_terms(title, cfg.mid_senior_title_terms):
        out.flag("experience", "senior/lead title without a stated experience range")
        out.score("experience", 40 if years < 4 else 75, "senior/lead title, no stated range")
    elif found_terms(title, cfg.junior_title_terms):
        out.score("experience", 85 if years < 3 else 65, "junior title, no stated range")
    else:
        out.score("experience", 65, "no stated experience range")


def _employment_salary(out: Screening, job: JobFacts, profile: MatchProfile,
                       cfg: MatchingConfig) -> None:
    emp_points, basis = 50.0, ["employment preference not stated"]
    if profile.employment_types:
        if job.employment_type is None:
            emp_points, basis = 40.0, ["employment type not stated"]
        elif job.employment_type in profile.employment_types:
            emp_points, basis = 60.0, [f"{job.employment_type} preferred"]
        else:
            emp_points, basis = 0.0, [f"{job.employment_type} not preferred"]
            out.exclude("employment_type", f"job is {job.employment_type}; candidate wants "
                        f"{', '.join(profile.employment_types)}")

    sal_points = 25.0
    top = job.salary_max if job.salary_max is not None else job.salary_min
    if top is None:
        basis.append("salary not stated")
    elif profile.min_salary is None:
        basis.append("candidate salary not stated")
    elif job.salary_currency != profile.currency or job.salary_period not in _ANNUAL:
        out.flag("salary", f"salary in {job.salary_currency or '?'} per {job.salary_period or '?'} "
                 "is not comparable with the candidate's yearly expectation")
        basis.append("salary not comparable")
    else:
        annual = top * _ANNUAL[job.salary_period]
        floor = profile.min_salary * (1 - Decimal(str(cfg.salary_tolerance)))
        if annual >= profile.min_salary:
            sal_points = 40.0
            basis.append("salary meets the minimum")
        elif annual >= floor:
            sal_points = 20.0
            basis.append("salary slightly below the minimum")
        else:
            sal_points = 0.0
            out.exclude("salary", f"stated salary up to {annual:,.0f} {job.salary_currency}/year is "
                        f"below the minimum {profile.min_salary:,.0f}")
    out.score("employment_salary", emp_points + sal_points, "; ".join(basis))


def _location(out: Screening, job: JobFacts, profile: MatchProfile, sponsorship: str) -> None:
    remote = job.remote_type
    prefs = profile.locations
    authorized = set(profile.authorized_countries)
    country = job.country
    eligibility = "unknown"
    if country and country in authorized:
        eligibility = "authorized"
    elif country and profile.requires_sponsorship is False:
        eligibility = "no sponsorship needed"
    elif country and profile.requires_sponsorship:
        eligibility = {"offered": "sponsorship offered", "not_offered": "sponsorship not offered"}.get(
            sponsorship, "unknown")
    out.facts["eligibility"] = eligibility
    if eligibility == "unknown" and country and country not in authorized:
        out.flag("eligibility", f"work authorization for {country} unknown")

    if profile.remote_preference == "remote" and remote in ("onsite", "hybrid"):
        out.exclude("remote", f"job is {remote}; candidate wants remote only")
        out.score("location", 0, f"{remote} job, remote-only candidate")
        return
    if eligibility == "sponsorship not offered":
        out.exclude("sponsorship", f"job in {country} states no visa sponsorship; candidate needs it")
        out.score("location", 0, "no sponsorship")
        return

    def bonus(rank: int) -> float:
        return -5.0 * rank

    if remote == "remote":
        best: tuple[float, str] | None = None
        for p in prefs:
            if p.kind == "remote" and (p.country is None or p.country == country):
                cand = (100 + bonus(p.rank), f"remote matches '{p.raw}'")
            elif p.kind == "remote" and country is None:
                cand = (75 + bonus(p.rank), f"remote, region not stated ('{p.raw}')")
            elif p.kind == "country" and p.country == country:
                cand = (90 + bonus(p.rank), f"remote within {country}")
            else:
                continue
            best = max(best or cand, cand)
        if best is None:
            if profile.remote_preference in ("remote", "any"):
                best = (65.0 if country in authorized or country is None else 50.0, "remote job")
            else:
                best = (45.0, f"remote job; candidate prefers {profile.remote_preference}")
        out.score("location", best[0], best[1])
        return

    if not prefs:
        out.score("location", 50, "no location preference stated")
        return

    raw = fold(job.location)
    best = None
    for p in prefs:
        cand = None
        if p.kind == "city":
            if job.city and fold(job.city) == fold(p.city) and (p.country is None or job.country in (None, p.country)):
                cand = (100 + bonus(p.rank), f"city matches '{p.raw}'")
            elif not job.city and raw and has_term(raw, fold(p.city)):
                cand = (85 + bonus(p.rank), f"location text mentions {p.city}")
            elif p.country and country == p.country and profile.willing_to_relocate:
                cand = (70 + bonus(p.rank), f"in {country}; willing to relocate")
        elif p.kind == "country" and country == p.country:
            cand = (85 + bonus(p.rank), f"country matches '{p.raw}'")
        elif p.kind == "international" and country and country not in authorized:
            if sponsorship == "offered":
                cand = (70 + bonus(p.rank), "international role offering sponsorship")
            elif profile.requires_sponsorship is False:
                cand = (65 + bonus(p.rank), "international role")
            else:
                cand = (45 + bonus(p.rank), "international role; sponsorship not stated")
        if cand:
            best = max(best or cand, cand)
    if best is None and remote == "unknown" and not country and not job.city:
        out.flag("location", "job location not stated")
        best = (40.0, "location unknown")
    if best is None and country and country in authorized and profile.willing_to_relocate:
        best = (60.0, f"in {country}; willing to relocate")
    if best is None:
        where = job.location or country or "unknown location"
        out.exclude("location", f"{where} is not among the preferred locations")
        best = (0.0, "location not preferred")
    out.score("location", best[0], best[1])


def _stack_scores(out: Screening, title: str, text: str, cfg: MatchingConfig) -> None:
    core_title = found_terms(title, cfg.core_stack_terms)
    core_text = found_terms(text, cfg.core_stack_terms)
    backend_title = found_terms(title, cfg.backend_terms)
    if core_title:
        out.score("core_stack", 100, f"title names {', '.join(core_title)}")
    elif core_text and (backend_title or found_terms(title, ["software", "engineer", "developer"])):
        out.score("core_stack", 80, f"description requires {', '.join(core_text)}")
    elif core_text:
        out.score("core_stack", 60, f"description mentions {', '.join(core_text)}")
    elif backend_title:
        out.score("core_stack", 35, "backend role without Java")
    else:
        out.score("core_stack", 10, "no Java/backend signal")
    out.facts["core_terms"] = core_text

    fw = found_terms(text, cfg.framework_terms)
    spring = [t for t in fw if t.startswith("spring")]
    if spring:
        out.score("framework", 70 + 10 * (len(fw) - 1), f"mentions {', '.join(fw)}")
    elif fw:
        out.score("framework", 45, f"mentions {', '.join(fw)} (no Spring)")
    else:
        out.score("framework", 0, "no Spring ecosystem terms")
    out.facts["framework_terms"] = fw
