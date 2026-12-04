"""Stage 2: Claude-assisted evaluation of screened jobs (M9).

Only the minimum is sent: the candidate's experience, titles, skills and summary
(no name, e-mail, phone, salary or location), and per job its title, company,
location, type, stated experience and a truncated plain-text description.

Claude judges what rules cannot read well (Java/backend relevance, Spring depth,
experience fit, required vs preferred skills). Location and employment/salary
stay rule-based, because they are facts, not judgement. Every answer is
validated with Pydantic and checked against the job text before it is stored:
skills that do not occur in the posting are dropped, and skills the candidate
lists are never reported as missing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from job_engine.config.settings import ClaudeCliConfig, MatchingConfig
from job_engine.matching.profile import MatchProfile
from job_engine.matching.screening import JobFacts
from job_engine.matching.text import fold, has_term

SYSTEM_PROMPT = """You evaluate how well job postings fit one software engineering candidate.
Rules:
- Use ONLY the candidate data and the job text provided. Never invent skills, experience,
  salary, visa or eligibility facts. If something is not stated, say it is not stated.
- Scores are integers 0-100:
  core_stack_score: how central Java / JVM backend development is to the role.
  framework_score: how much the role uses the Spring ecosystem (Spring Boot, Spring Security,
  Spring Data/JPA, Hibernate); 0 if not mentioned.
  experience_score: fit between the candidate's experience and the role's stated or clearly
  implied seniority (100 = good fit; low if far more experience is required).
- required_skills: skills the posting states as mandatory ("must", "required", "you have").
  preferred_skills: skills stated as nice-to-have / bonus / plus. Copy skill names as written
  in the posting. Do not list soft skills.
- missing_required_skills / missing_preferred_skills: skills from those lists that the
  candidate's skill list does not contain. Preferred skills are never mandatory.
- explanation: 2-4 plain sentences, specific to this job and this candidate.
- Return exactly one evaluation per job_key, as JSON matching the schema. No other text."""

OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["evaluations"],
    "properties": {"evaluations": {"type": "array", "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["job_key", "core_stack_score", "framework_score", "experience_score",
                     "required_skills", "preferred_skills", "missing_required_skills",
                     "missing_preferred_skills", "explanation"],
        "properties": {
            "job_key": {"type": "string"},
            "core_stack_score": {"type": "integer", "minimum": 0, "maximum": 100},
            "framework_score": {"type": "integer", "minimum": 0, "maximum": 100},
            "experience_score": {"type": "integer", "minimum": 0, "maximum": 100},
            "required_skills": {"type": "array", "items": {"type": "string"}},
            "preferred_skills": {"type": "array", "items": {"type": "string"}},
            "missing_required_skills": {"type": "array", "items": {"type": "string"}},
            "missing_preferred_skills": {"type": "array", "items": {"type": "string"}},
            "explanation": {"type": "string"},
            "concerns": {"type": "array", "items": {"type": "string"}},
        },
    }}},
}

_SkillList = list[str]


class JobEvaluation(BaseModel):
    """One validated evaluation as returned by the CLI."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    job_key: str = Field(min_length=1, max_length=20)
    core_stack_score: int = Field(ge=0, le=100)
    framework_score: int = Field(ge=0, le=100)
    experience_score: int = Field(ge=0, le=100)
    required_skills: _SkillList = Field(default_factory=list, max_length=40)
    preferred_skills: _SkillList = Field(default_factory=list, max_length=40)
    missing_required_skills: _SkillList = Field(default_factory=list, max_length=40)
    missing_preferred_skills: _SkillList = Field(default_factory=list, max_length=40)
    explanation: str = Field(min_length=10, max_length=2000)
    concerns: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("required_skills", "preferred_skills", "missing_required_skills",
                     "missing_preferred_skills", "concerns")
    @classmethod
    def _clean_list(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for v in values:
            v = " ".join(str(v).split())[:100]
            if v and fold(v) not in {fold(o) for o in out}:
                out.append(v)
        return out


class BatchOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    evaluations: list[dict[str, Any]] = Field(max_length=50)


@dataclass
class BatchJob:
    key: str
    facts: JobFacts


@dataclass
class CheckedEvaluation:
    evaluation: JobEvaluation
    notes: list[str] = field(default_factory=list)


@dataclass
class BatchResult:
    accepted: dict[str, CheckedEvaluation] = field(default_factory=dict)
    rejected: dict[str, str] = field(default_factory=dict)  # job_key -> reason


def candidate_payload(profile: MatchProfile) -> dict[str, Any]:
    return {
        "experience_years": float(profile.experience_years) if profile.experience_years is not None
        else "not stated",
        "current_title": profile.current_title or "not stated",
        "target_titles": list(profile.target_titles),
        "skills": [{"name": s.name, **({"months": s.months} if s.months is not None else {})}
                   for s in profile.skills],
        "summary": (profile.summary or "")[:1000] or "not stated",
    }


def job_payload(job: BatchJob, cfg: ClaudeCliConfig) -> dict[str, Any]:
    f = job.facts
    exp = None
    if f.experience_min is not None or f.experience_max is not None:
        exp = f"{f.experience_min if f.experience_min is not None else '?'}-" \
              f"{f.experience_max if f.experience_max is not None else ''} years"
    desc = (f.description or "").strip()
    if len(desc) > cfg.max_description_chars:
        desc = desc[: cfg.max_description_chars] + " [truncated]"
    return {"job_key": job.key, "title": f.title, "company": f.company or "not stated",
            "location": f.location or "not stated", "remote_type": f.remote_type,
            "employment_type": f.employment_type or "not stated",
            "stated_experience": exp or "not stated", "description": desc or "not provided"}


def build_prompt(profile: MatchProfile, jobs: list[BatchJob], cfg: ClaudeCliConfig) -> str:
    body = {"candidate": candidate_payload(profile), "jobs": [job_payload(j, cfg) for j in jobs]}
    return ("Evaluate each job for the candidate. Input JSON:\n"
            + json.dumps(body, ensure_ascii=False, indent=1))


def _in_text(skill: str, text: str) -> bool:
    key = fold(skill)
    return bool(key) and (has_term(text, key) or key in text)


def _candidate_has(skill: str, profile: MatchProfile, mcfg: MatchingConfig) -> bool:
    key = fold(skill)
    for s in profile.skills:
        aliases = {s.key, *map(fold, mcfg.skill_aliases.get(s.key, []))}
        if key in aliases or any(has_term(key, a) for a in aliases if len(a) > 2):
            return True
    return False


def check_batch(data: Any, jobs: list[BatchJob], profile: MatchProfile,
                mcfg: MatchingConfig) -> BatchResult:
    """Validate a CLI answer for one batch. Never raises for per-job problems:
    invalid or missing items end up in ``rejected``; the rest are accepted."""
    result = BatchResult()
    by_key = {j.key: j for j in jobs}
    try:
        items = BatchOutput.model_validate(data).evaluations
    except ValidationError as exc:
        reason = f"malformed batch output: {exc.error_count()} validation error(s)"
        result.rejected = {k: reason for k in by_key}
        return result
    for raw in items:
        try:
            ev = JobEvaluation.model_validate(raw)
        except ValidationError as exc:
            key = raw.get("job_key") if isinstance(raw, dict) else None
            if isinstance(key, str) and key in by_key and key not in result.accepted:
                first = exc.errors()[0]
                result.rejected[key] = (f"invalid evaluation: {'.'.join(map(str, first['loc']))}: "
                                        f"{first['msg']}")
            continue
        if ev.job_key not in by_key or ev.job_key in result.accepted:
            continue  # unknown or repeated key: ignored
        result.rejected.pop(ev.job_key, None)
        result.accepted[ev.job_key] = _ground(ev, by_key[ev.job_key].facts, profile, mcfg)
    for key in by_key:
        if key not in result.accepted and key not in result.rejected:
            result.rejected[key] = "no evaluation returned for this job"
    return result


def _ground(ev: JobEvaluation, facts: JobFacts, profile: MatchProfile,
            mcfg: MatchingConfig) -> CheckedEvaluation:
    """Remove anything the posting does not support (anti-fabrication)."""
    text = fold(f"{facts.title}\n{facts.description or ''}")
    notes: list[str] = []
    updates: dict[str, list[str]] = {}
    for name in ("required_skills", "preferred_skills", "missing_required_skills",
                 "missing_preferred_skills"):
        kept = []
        for skill in getattr(ev, name):
            if not _in_text(skill, text):
                notes.append(f"dropped '{skill}' from {name}: not in the job text")
            elif name.startswith("missing") and _candidate_has(skill, profile, mcfg):
                notes.append(f"dropped '{skill}' from {name}: listed in the candidate's skills")
            else:
                kept.append(skill)
        updates[name] = kept
    # A skill the posting marks only as preferred is never a missing *required* skill.
    required = {fold(s) for s in updates["required_skills"]}
    preferred_only = {fold(s) for s in updates["preferred_skills"]} - required
    moved = [s for s in updates["missing_required_skills"] if fold(s) in preferred_only]
    if moved:
        updates["missing_required_skills"] = [s for s in updates["missing_required_skills"]
                                              if s not in moved]
        updates["missing_preferred_skills"] += [s for s in moved if fold(s) not in
                                                {fold(x) for x in updates["missing_preferred_skills"]}]
        notes.append(f"treated {', '.join(moved)} as preferred, not required")
    return CheckedEvaluation(ev.model_copy(update=updates), notes)
