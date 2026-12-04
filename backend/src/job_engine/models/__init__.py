"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from job_engine.models.application import JobApplication
from job_engine.models.ats_provider import AtsProvider
from job_engine.models.candidate import CandidateProfile, CandidateProfileChange, CandidateSkill
from job_engine.models.company import Company, CompanyCareerSource, CompanyDiscoveryRecord
from job_engine.models.execution_log import SystemExecutionLog
from job_engine.models.job import Job, JobDuplicate, JobSkill
from job_engine.models.job_history import JobDiscoveryRun, JobSourceHistory
from job_engine.models.matching import JobMatchResult, JobMatchTask
from job_engine.models.pipeline import PipelineRun, PipelineStageRun
from job_engine.models.report import Report, ReportDelivery
from job_engine.models.search import SearchQuery, SearchResult
from job_engine.models.skill import Skill

__all__ = [
    "AtsProvider",
    "CandidateProfile",
    "CandidateProfileChange",
    "CandidateSkill",
    "Company",
    "CompanyCareerSource",
    "CompanyDiscoveryRecord",
    "Job",
    "JobDuplicate",
    "JobApplication",
    "JobDiscoveryRun",
    "JobMatchResult",
    "JobMatchTask",
    "JobSkill",
    "JobSourceHistory",
    "PipelineRun",
    "PipelineStageRun",
    "Report",
    "ReportDelivery",
    "SearchQuery",
    "SearchResult",
    "Skill",
    "SystemExecutionLog",
]
