"""Candidate profile endpoints (M9). Every change is recorded in the profile history."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from job_engine.api.dependencies import DbSessionDep
from job_engine.models import CandidateProfile, CandidateSkill
from job_engine.schemas.candidate import ProfileCreate, ProfileUpdate, SkillIn, SkillsReplace
from job_engine.services import candidate_profiles as svc

router = APIRouter(prefix="/candidates", tags=["candidates"])


def _load(session, profile_id: uuid.UUID) -> CandidateProfile:
    try:
        return svc.get_profile(session, profile_id)
    except svc.ProfileNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Candidate profile not found") from None


def _invalid(exc: ValidationError) -> HTTPException:
    errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, errors)


@router.get("")
def list_profiles(session: DbSessionDep, include_inactive: bool = False) -> list[dict[str, Any]]:
    stmt = (select(CandidateProfile).options(
        selectinload(CandidateProfile.skills).selectinload(CandidateSkill.skill))
        .order_by(CandidateProfile.created_at))
    if not include_inactive:
        stmt = stmt.where(CandidateProfile.is_active)
    return [svc.profile_to_dict(p) for p in session.scalars(stmt)]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_profile(body: ProfileCreate, session: DbSessionDep) -> dict[str, Any]:
    profile = svc.create_profile(session, body)
    session.commit()
    return svc.profile_to_dict(_load(session, profile.id))


@router.get("/{profile_id}")
def get_profile(profile_id: uuid.UUID, session: DbSessionDep) -> dict[str, Any]:
    return svc.profile_to_dict(_load(session, profile_id))


@router.patch("/{profile_id}")
def update_profile(profile_id: uuid.UUID, body: ProfileUpdate, session: DbSessionDep) -> dict[str, Any]:
    profile = _load(session, profile_id)
    try:
        diff = svc.update_profile(session, profile, body.model_dump(exclude_unset=True))
    except ValidationError as exc:
        session.rollback()
        raise _invalid(exc) from None
    session.commit()
    return {"changed": sorted(diff), "profile": svc.profile_to_dict(_load(session, profile_id))}


@router.put("/{profile_id}/skills")
def replace_skills(profile_id: uuid.UUID, body: SkillsReplace, session: DbSessionDep) -> dict[str, Any]:
    profile = _load(session, profile_id)
    changes = svc.replace_skills(session, profile, body.skills)
    session.commit()
    return {"changes": changes, "profile": svc.profile_to_dict(_load(session, profile_id))}


@router.post("/{profile_id}/skills")
def upsert_skill(profile_id: uuid.UUID, body: SkillIn, session: DbSessionDep) -> dict[str, Any]:
    profile = _load(session, profile_id)
    changes = svc.upsert_skill(session, profile, body)
    session.commit()
    return {"changes": changes, "profile": svc.profile_to_dict(_load(session, profile_id))}


@router.delete("/{profile_id}/skills/{skill_id}")
def remove_skill(profile_id: uuid.UUID, skill_id: uuid.UUID, session: DbSessionDep) -> dict[str, Any]:
    profile = _load(session, profile_id)
    if not svc.remove_skill(session, profile, skill_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Skill not on this profile")
    session.commit()
    return svc.profile_to_dict(_load(session, profile_id))


@router.post("/{profile_id}/deactivate")
def deactivate(profile_id: uuid.UUID, session: DbSessionDep) -> dict[str, Any]:
    changed = svc.set_active(session, _load(session, profile_id), False)
    session.commit()
    return {"id": str(profile_id), "is_active": False, "changed": changed}


@router.post("/{profile_id}/activate")
def activate(profile_id: uuid.UUID, session: DbSessionDep) -> dict[str, Any]:
    changed = svc.set_active(session, _load(session, profile_id), True)
    session.commit()
    return {"id": str(profile_id), "is_active": True, "changed": changed}


@router.get("/{profile_id}/history")
def profile_history(profile_id: uuid.UUID, session: DbSessionDep,
                    limit: int = Query(default=100, ge=1, le=500)) -> list[dict[str, Any]]:
    _load(session, profile_id)
    return svc.history(session, profile_id, limit)
