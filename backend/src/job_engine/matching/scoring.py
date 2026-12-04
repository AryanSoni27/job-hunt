"""Transparent, configurable match scoring (M9).

overall = sum(component_score * weight) / sum(weights)
          - min(missing_required_skills * missing_required_penalty, max_missing_required_penalty)

Components (0-100) and their default weights:
core_stack (Java/backend) 30, framework (Spring) 25, experience 20, location 15,
employment_salary 10. Missing *preferred* skills never reduce the score.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from job_engine.config.settings import MatchingConfig, ScoringWeights
from job_engine.models.enums import MatchRecommendation

COMPONENTS = ("core_stack", "framework", "experience", "location", "employment_salary")


def weighted_score(scores: Mapping[str, float], weights: ScoringWeights) -> float:
    w = weights.model_dump()
    total = sum(w[c] for c in COMPONENTS)
    return round(sum(float(scores[c]) * w[c] for c in COMPONENTS) / total, 1)


@dataclass(frozen=True)
class ScoreResult:
    overall: float
    weighted: float
    penalty: float
    recommendation: MatchRecommendation
    skill_score: float  # core_stack + framework, weighted


def recommend(overall: float, cfg: MatchingConfig) -> MatchRecommendation:
    t = cfg.recommendation
    if overall >= t.strong_match:
        return MatchRecommendation.STRONG_MATCH
    if overall >= t.good_match:
        return MatchRecommendation.GOOD_MATCH
    if overall >= t.partial_match:
        return MatchRecommendation.PARTIAL_MATCH
    return MatchRecommendation.POOR_MATCH


def combine(scores: Mapping[str, float], missing_required: int, cfg: MatchingConfig) -> ScoreResult:
    weighted = weighted_score(scores, cfg.weights)
    penalty = min(missing_required * cfg.missing_required_penalty, cfg.max_missing_required_penalty)
    overall = round(max(0.0, min(100.0, weighted - penalty)), 1)
    w = cfg.weights
    skill_w = w.core_stack + w.framework
    skill = (round((scores["core_stack"] * w.core_stack + scores["framework"] * w.framework) / skill_w, 1)
             if skill_w else 0.0)
    return ScoreResult(overall, weighted, penalty, recommend(overall, cfg), skill)
