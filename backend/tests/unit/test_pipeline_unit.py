"""M12 unit tests: status aggregation, transient classification, stage selection, config."""

from __future__ import annotations

import pytest
import requests
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from job_engine.config.settings import PipelineConfig
from job_engine.http_client import HttpError
from job_engine.models.enums import RunStatus, StageStatus
from job_engine.pipeline.runner import DailyPipeline, PipelineOptions, StageResult, is_transient, overall_status
from job_engine.pipeline.stages import TransientStageError


def r(stage: str, status: StageStatus) -> StageResult:
    return StageResult(stage, status, 1, 0, None, {})


def test_overall_status():
    S = StageStatus
    assert overall_status([r("a", S.SUCCEEDED), r("b", S.SKIPPED)]) == RunStatus.SUCCEEDED
    assert overall_status([r("a", S.SKIPPED)]) == RunStatus.SUCCEEDED
    assert overall_status([r("a", S.SUCCEEDED), r("b", S.PARTIAL)]) == RunStatus.PARTIALLY_SUCCEEDED
    assert overall_status([r("a", S.SUCCEEDED), r("b", S.FAILED)]) == RunStatus.PARTIALLY_SUCCEEDED
    assert overall_status([r("a", S.FAILED), r("b", S.SKIPPED)]) == RunStatus.FAILED


def test_transient_classification():
    assert is_transient(TimeoutError()) and is_transient(ConnectionResetError())
    assert is_transient(requests.ConnectionError()) and is_transient(TransientStageError("x"))
    assert is_transient(OperationalError("SELECT 1", {}, Exception("server closed the connection")))
    retryable = HttpError("503")
    retryable.retryable = True
    assert is_transient(retryable) and not is_transient(HttpError("404"))
    assert not is_transient(ValueError("bad data")) and not is_transient(RuntimeError("bug"))


class _Settings:
    def __init__(self, **stages):
        from job_engine.config.settings import PipelineStages
        self.pipeline = PipelineConfig(stages=PipelineStages(**stages))


def test_stage_selection():
    p = DailyPipeline.__new__(DailyPipeline)
    p.settings = _Settings(search=False, email=False)
    sel = p.selected(PipelineOptions())
    assert sel["ats"] is None and "disabled" in sel["search"] and "disabled" in sel["email"]
    sel = p.selected(PipelineOptions(stages=["email", "ats"]))  # explicit selection overrides config
    assert sel["email"] is None and sel["ats"] is None and "not selected" in sel["crawl"]
    assert "--skip" in p.selected(PipelineOptions(skip=["crawl"]))["crawl"]
    with pytest.raises(ValueError, match="unknown stage"):
        p.selected(PipelineOptions(skip=["typo"]))


def test_pipeline_config_validation():
    assert PipelineConfig(schedule_time="8:05").schedule_time == "08:05"
    for bad in ("25:00", "08:5", "eight"):
        with pytest.raises(ValidationError):
            PipelineConfig(schedule_time=bad)
    with pytest.raises(ValidationError):
        PipelineConfig(timezone="Mars/Olympus")
    with pytest.raises(ValidationError):
        PipelineConfig(max_attempts=10)
