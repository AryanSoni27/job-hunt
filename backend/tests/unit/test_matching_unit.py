"""M9 matching: deterministic screening, scoring, output validation and the CLI client."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from job_engine.config.settings import ClaudeCliConfig, MatchingConfig, ScoringWeights
from job_engine.matching.claude_cli import (
    ClaudeCli,
    ClaudeFailed,
    ClaudeMalformed,
    ClaudeTimeout,
    ClaudeUnavailable,
    ClaudeUsageLimit,
)
from job_engine.matching.evaluation import BatchJob, build_prompt, check_batch
from job_engine.matching.profile import MatchProfile, SkillView, parse_location_pref
from job_engine.matching.scoring import combine, recommend
from job_engine.matching.screening import JobFacts, screen
from job_engine.matching.text import detect_sponsorship, fold, found_terms, has_term
from job_engine.models.enums import MatchRecommendation
from job_engine.schemas.candidate import ProfileCreate

CFG = MatchingConfig()
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def profile(**overrides) -> MatchProfile:
    skills = [SkillView(n, fold(n), 18, n in ("Java", "Spring Boot"), None)
              for n in ("Java", "Spring Boot", "Spring Security", "JWT", "Hibernate", "JPA", "SQL")]
    base = dict(
        id=1, experience_years=D("1.5"), current_title="Java Developer",
        target_titles=("Java Developer", "Backend Engineer"), skills=tuple(skills),
        locations=tuple(parse_location_pref(x, i) for i, x in enumerate(
            ["Pune, India", "India", "Remote (worldwide)", "International (visa sponsorship)"])),
        remote_preference="any", willing_to_relocate=True, employment_types=("full_time",),
        min_salary=None, max_salary=None, currency=None, authorized_countries=("India",),
        requires_sponsorship=True, notice_period_days=30, summary=None)
    return MatchProfile(**{**base, **overrides})


def job(title="Java Developer", **kw) -> JobFacts:
    return JobFacts(title=title, **kw)


def rules(sc) -> list[str]:
    return [e["rule"] for e in sc.exclusions]


# ---------------------------------------------------------------- text helpers
def test_terms_match_whole_tokens_only():
    text = fold("Java/JavaScript, C++ and .NET; Spring-Boot")
    assert has_term(text, "java") and has_term(text, "c++") and has_term(text, ".net")
    assert has_term(text, "spring boot")
    assert not has_term(fold("JavaScript developer"), "java")
    assert found_terms(text, ["java", "c#", "spring boot", "java"]) == ["java", "spring boot"]


@pytest.mark.parametrize("text, expected", [
    ("Visa sponsorship is available for this role.", "offered"),
    ("We can sponsor work visas.", "offered"),
    ("We are unable to offer visa sponsorship.", "not_offered"),
    ("Applicants must be able to work without sponsorship.", "not_offered"),
    ("We do not sponsor visas.", "not_offered"),
    ("Great team, Java, Spring.", "unknown"),
    ("Visa sponsorship is available. We do not sponsor visas for interns.", "unknown"),  # conflict
    (None, "unknown"),
])
def test_sponsorship_only_from_explicit_wording(text, expected):
    assert detect_sponsorship(text)[0] == expected


@pytest.mark.parametrize("raw, kind, city, country", [
    ("Pune, India", "city", "Pune", "India"),
    ("Bangalore", "city", "Bengaluru", None),
    ("India", "country", None, "India"),
    ("Remote (worldwide)", "remote", None, None),
    ("Remote, India", "remote", None, "India"),
    ("International (visa sponsorship)", "international", None, None),
])
def test_location_preferences(raw, kind, city, country):
    p = parse_location_pref(raw)
    assert (p.kind, p.city, p.country) == (kind, city, country)


def test_location_preference_needs_a_known_country():
    with pytest.raises(ValueError):
        parse_location_pref("Pune, Narnia")
    with pytest.raises(ValueError):
        parse_location_pref("   ")


# ---------------------------------------------------------------- stage 1 rules
def test_strong_candidate_job_passes_with_high_prescore():
    sc = screen(job("Java Backend Developer", description="Spring Boot, JPA. 1-3 years of experience.",
                    city="Pune", country="India", remote_type="onsite", employment_type="full_time",
                    experience_min=D(1), experience_max=D(3)), profile(), CFG)
    assert sc.eligible and sc.prescore >= 90
    assert sc.components["core_stack"]["score"] == 100 and sc.components["location"]["score"] == 100
    assert sc.facts["eligibility"] == "authorized"
    assert "Java" in sc.facts["candidate_skills_in_job"]


@pytest.mark.parametrize("title, rule", [
    ("Account Executive", "title"),
    ("Office Coordinator", "title"),
    ("Senior Python Engineer", "stack"),
    ("React Frontend Developer", "stack"),
    ("Principal Software Engineer", "seniority"),
    ("Engineering Manager", "seniority"),
])
def test_title_rules(title, rule):
    sc = screen(job(title, country="India"), profile(), CFG)
    assert not sc.eligible and rule in rules(sc)
    assert sc.exclusions[0]["reason"]  # always explained


def test_title_with_candidate_stack_is_not_excluded_for_other_terms():
    sc = screen(job("Full Stack Developer (Java / React)", country="India"), profile(), CFG)
    assert "stack" not in rules(sc)


def test_seniority_unknown_experience_is_only_flagged():
    sc = screen(job("Principal Engineer", country="India"), profile(experience_years=None), CFG)
    assert "seniority" not in rules(sc)
    assert {f["rule"] for f in sc.flags} >= {"seniority", "experience"}


def test_experience_gap_excludes_but_tolerance_applies():
    assert "experience" in rules(screen(job(experience_min=D(5), country="India"), profile(), CFG))
    ok = screen(job(experience_min=D("2.5"), country="India"), profile(), CFG)  # 1.5 + 1.0 tolerance
    assert ok.eligible and ok.components["experience"]["score"] == 70


def test_employment_type_mismatch_and_unknown():
    assert "employment_type" in rules(screen(job(employment_type="internship", country="India"), profile(), CFG))
    unknown = screen(job(country="India"), profile(), CFG)
    assert unknown.eligible  # unknown employment type never excludes


def test_salary_only_when_comparable():
    p = profile(min_salary=D("1000000"), currency="INR")
    low = screen(job(country="India", salary_max=D("50000"), salary_currency="INR", salary_period="monthly"), p, CFG)
    assert "salary" in rules(low)  # 600k/year < 850k
    near = screen(job(country="India", salary_max=D("75000"), salary_currency="INR", salary_period="monthly"), p, CFG)
    assert near.eligible  # 900k/year is within 15%
    other = screen(job(country="India", salary_max=D("10"), salary_currency="USD", salary_period="hourly"), p, CFG)
    assert other.eligible and any(f["rule"] == "salary" for f in other.flags)
    none = screen(job(country="India"), p, CFG)
    assert none.eligible and "salary not stated" in none.components["employment_salary"]["basis"]


def test_remote_only_candidate():
    p = profile(remote_preference="remote")
    assert "remote" in rules(screen(job(city="Pune", country="India", remote_type="onsite"), p, CFG))
    assert screen(job(remote_type="remote"), p, CFG).eligible


def test_sponsorship_unknown_stays_unknown():
    sc = screen(job("Java Engineer", description="Java and Spring.", city="Berlin", country="Germany"),
                profile(), CFG)
    assert sc.eligible and sc.facts["eligibility"] == "unknown"
    assert any(f["rule"] == "eligibility" for f in sc.flags)


def test_explicit_no_sponsorship_excludes_only_when_needed():
    j = job("Java Engineer", description="We are unable to offer visa sponsorship.", city="Berlin",
            country="Germany")
    assert "sponsorship" in rules(screen(j, profile(), CFG))
    assert "sponsorship" not in rules(screen(j, profile(requires_sponsorship=False), CFG))
    assert "sponsorship" not in rules(screen(j, profile(requires_sponsorship=None), CFG))


def test_explicit_sponsorship_offered_scores_international_preference():
    sc = screen(job("Java Engineer", description="Visa sponsorship is available.", city="Berlin",
                    country="Germany"), profile(), CFG)
    assert sc.eligible and sc.facts["eligibility"] == "sponsorship offered"
    assert sc.components["location"]["score"] == 55  # 70 - 5 * rank 3


def test_location_mismatch_and_unknown_location():
    p = profile(locations=(parse_location_pref("Pune, India", 0),), willing_to_relocate=False)
    assert "location" in rules(screen(job(city="Austin", country="United States"), p, CFG))
    unknown = screen(job(), p, CFG)
    assert unknown.eligible and unknown.components["location"]["score"] == 40
    text_match = screen(job(location="Pune | Mumbai"), p, CFG)
    assert text_match.components["location"]["score"] == 85


def test_prescore_uses_configured_weights():
    j = job("Java Developer", country="India")
    default = screen(j, profile(), CFG).prescore
    only_location = MatchingConfig(weights=ScoringWeights(core_stack=0, framework=0, experience=0,
                                                          location=1, employment_salary=0))
    assert screen(j, profile(), only_location).prescore == 80  # country match, rank 1
    assert default != 80


# ---------------------------------------------------------------- scoring
def test_combine_applies_missing_required_penalty_with_cap():
    scores = dict(core_stack=100, framework=100, experience=100, location=100, employment_salary=100)
    assert combine(scores, 0, CFG).overall == 100
    assert combine(scores, 2, CFG).overall == 80
    assert combine(scores, 9, CFG).overall == 60  # capped at 40
    assert combine(scores, 0, CFG).recommendation == MatchRecommendation.STRONG_MATCH


def test_recommendation_thresholds():
    assert recommend(80, CFG) == MatchRecommendation.STRONG_MATCH
    assert recommend(79.9, CFG) == MatchRecommendation.GOOD_MATCH
    assert recommend(45, CFG) == MatchRecommendation.PARTIAL_MATCH
    assert recommend(10, CFG) == MatchRecommendation.POOR_MATCH


def test_weights_must_be_positive():
    with pytest.raises(ValidationError):
        ScoringWeights(core_stack=0, framework=0, experience=0, location=0, employment_salary=0)


# ---------------------------------------------------------------- hashing / prompt
def test_profile_hash_changes_with_matching_fields_only():
    a = profile()
    assert a.hash == profile().hash
    assert a.hash != profile(experience_years=D("2.0")).hash
    assert a.hash != profile(skills=a.skills[:-1]).hash
    assert "email" not in a.payload() and "full_name" not in a.payload()


def test_prompt_contains_minimal_data_and_truncates():
    cli_cfg = ClaudeCliConfig(max_description_chars=500)
    prompt = build_prompt(profile(), [BatchJob("J1", job(description="x" * 2000, company="Acme"))], cli_cfg)
    body = json.loads(prompt.split("\n", 1)[1])
    assert set(body["candidate"]) == {"experience_years", "current_title", "target_titles", "skills", "summary"}
    assert body["jobs"][0]["description"].endswith("[truncated]") and len(body["jobs"][0]["description"]) < 520
    assert "salary" not in prompt


# ---------------------------------------------------------------- output validation
JOBS = [BatchJob("J1", job("Java Developer", description="Must have Java, Spring Boot and Kafka. "
                                                       "Nice to have: Docker.")),
        BatchJob("J2", job("Backend Engineer", description="Go and Kubernetes required."))]


def ev(key="J1", **kw) -> dict:
    base = {"job_key": key, "core_stack_score": 90, "framework_score": 80, "experience_score": 70,
            "required_skills": ["Java", "Spring Boot", "Kafka"], "preferred_skills": ["Docker"],
            "missing_required_skills": ["Kafka"], "missing_preferred_skills": ["Docker"],
            "explanation": "Strong Java and Spring fit; Kafka is missing."}
    return {**base, **kw}


def test_valid_batch_is_accepted():
    out = check_batch({"evaluations": [ev(), ev("J2", required_skills=["Go"], missing_required_skills=["Go"],
                                                 preferred_skills=[], missing_preferred_skills=[])]},
                      JOBS, profile(), CFG)
    assert set(out.accepted) == {"J1", "J2"} and not out.rejected
    assert out.accepted["J1"].evaluation.missing_required_skills == ["Kafka"]


@pytest.mark.parametrize("data", ["not json at all", None, [], {"evaluations": "x"}, {"other": 1}])
def test_malformed_batch_rejects_every_job(data):
    out = check_batch(data, JOBS, profile(), CFG)
    assert not out.accepted and set(out.rejected) == {"J1", "J2"}


def test_invalid_and_missing_items_are_rejected_individually():
    out = check_batch({"evaluations": [ev(core_stack_score=140), ev("J9")]}, JOBS, profile(), CFG)
    assert "core_stack_score" in out.rejected["J1"]
    assert out.rejected["J2"] == "no evaluation returned for this job"
    assert not out.accepted  # unknown key J9 ignored


def test_duplicate_key_keeps_first_and_fixes_earlier_invalid():
    out = check_batch({"evaluations": [ev(explanation="short"), ev(), ev(core_stack_score=5)]},
                      JOBS[:1], profile(), CFG)
    assert out.accepted["J1"].evaluation.core_stack_score == 90


def test_fabricated_and_owned_skills_are_removed():
    out = check_batch({"evaluations": [ev(
        required_skills=["Java", "Kafka", "Rust"],  # Rust not in the posting
        missing_required_skills=["Kafka", "Rust", "Spring Boot"],  # candidate has Spring Boot
    )]}, JOBS[:1], profile(), CFG)
    checked = out.accepted["J1"]
    assert checked.evaluation.required_skills == ["Java", "Kafka"]
    assert checked.evaluation.missing_required_skills == ["Kafka"]
    assert any("Rust" in n for n in checked.notes) and any("Spring Boot" in n for n in checked.notes)


def test_preferred_skill_is_never_counted_as_required():
    out = check_batch({"evaluations": [ev(required_skills=["Java"], missing_required_skills=["Docker"],
                                          missing_preferred_skills=[])]}, JOBS[:1], profile(), CFG)
    e = out.accepted["J1"].evaluation
    assert e.missing_required_skills == [] and e.missing_preferred_skills == ["Docker"]


# ---------------------------------------------------------------- CLI client
def completed(stdout="", rc=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr=stderr)


def envelope(**kw) -> str:
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "",
                       "modelUsage": {"claude-sonnet-x": {"outputTokens": 10}}, **kw})


class Runner:
    def __init__(self, result):
        self.result, self.calls = result, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def cli(result, **cfg) -> tuple[ClaudeCli, Runner]:
    runner = Runner(result)
    return ClaudeCli(ClaudeCliConfig(**cfg), runner=runner, which=lambda c: "/usr/bin/claude",
                     now=lambda: NOW), runner


def test_cli_success_uses_structured_output_and_safe_command(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    client, runner = cli(completed(envelope(structured_output={"evaluations": []})))
    resp = client.run("prompt", system_prompt="sys", schema={"type": "object"})
    assert resp.data == {"evaluations": []} and resp.model == "claude-sonnet-x"
    cmd, kw = runner.calls[0]
    assert cmd[:2] == ["/usr/bin/claude", "-p"] and cmd[-2:] == ["--tools", ""]
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert kw["input"] == "prompt" and "ANTHROPIC_API_KEY" not in kw["env"]


def test_cli_parses_fenced_text_result():
    client, _ = cli(completed(envelope(result='```json\n{"a": 1}\n```')))
    assert client.run("p", system_prompt="s").data == {"a": 1}


def test_cli_malformed_output():
    with pytest.raises(ClaudeMalformed):
        cli(completed(envelope(result="I think the job is great!")))[0].run("p", system_prompt="s")
    with pytest.raises(ClaudeMalformed):
        cli(completed("not an envelope"))[0].run("p", system_prompt="s")


def test_cli_usage_limit_with_reset_time():
    client, _ = cli(completed(envelope(is_error=True, result="Claude AI usage limit reached|1796400000"), rc=1))
    with pytest.raises(ClaudeUsageLimit) as info:
        client.run("p", system_prompt="s")
    assert info.value.retry_at == datetime.fromtimestamp(1796400000, tz=timezone.utc)


def test_cli_usage_limit_without_reset_uses_cooldown():
    client, _ = cli(completed(envelope(is_error=True, result="You've hit your limit"), rc=1),
                    usage_limit_cooldown_minutes=30)
    with pytest.raises(ClaudeUsageLimit) as info:
        client.run("p", system_prompt="s")
    assert (info.value.retry_at - NOW).total_seconds() == 1800


def test_cli_not_logged_in_is_unavailable():
    with pytest.raises(ClaudeUnavailable):
        cli(completed("", rc=1, stderr="Not logged in. Please run /login"))[0].run("p", system_prompt="s")


def test_cli_other_failure_timeout_missing_and_disabled():
    with pytest.raises(ClaudeFailed):
        cli(completed("", rc=2, stderr="boom"))[0].run("p", system_prompt="s")
    with pytest.raises(ClaudeTimeout):
        cli(subprocess.TimeoutExpired("claude", 5))[0].run("p", system_prompt="s")
    missing = ClaudeCli(ClaudeCliConfig(), runner=Runner(completed()), which=lambda c: None)
    assert not missing.available()
    with pytest.raises(ClaudeUnavailable):
        missing.run("p", system_prompt="s")
    disabled, runner = cli(completed(), enabled=False)
    with pytest.raises(ClaudeUnavailable):
        disabled.run("p", system_prompt="s")
    assert runner.calls == []


# ---------------------------------------------------------------- profile schema
VALID = {"full_name": "Test Candidate", "preferred_locations": ["Pune, India", "Remote"],
         "skills": [{"name": "Java"}]}


def test_profile_schema_accepts_and_normalizes():
    p = ProfileCreate.model_validate({**VALID, "work_authorized_countries": ["IN", "india"],
                                      "preferred_job_titles": ["Java Developer", "java developer"]})
    assert p.work_authorized_countries == ["India"] and p.preferred_job_titles == ["Java Developer"]
    assert p.requires_visa_sponsorship is None and p.total_experience_months is None  # nothing inferred


@pytest.mark.parametrize("patch", [
    {"preferred_locations": ["Pune, Narnia"]},
    {"preferred_min_salary": "20", "preferred_max_salary": "10", "currency": "INR"},
    {"preferred_min_salary": "20"},  # currency missing
    {"currency": "inr"},
    {"work_authorized_countries": ["Atlantis"]},
    {"total_experience_months": -1},
    {"notice_period_days": 400},
    {"email": "not-an-email"},
    {"skills": [{"name": "Java"}, {"name": "java"}]},
    {"unknown_field": 1},
    {"full_name": "   "},
])
def test_profile_schema_rejects(patch):
    with pytest.raises(ValidationError):
        ProfileCreate.model_validate({**VALID, **patch})
