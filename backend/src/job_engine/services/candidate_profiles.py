"""Candidate profile management with an audit trail (M9).

Every create / update / skills change / import / (de)activation appends a
``candidate_profile_changes`` row with the changed fields (old -> new) and the
profile's matching hash afterwards. Contact details are logged as "changed"
only, never with their values. Profiles are deactivated, never deleted.
Nothing missing is inferred: absent optional fields stay empty.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from job_engine.matching.profile import build_match_profile
from job_engine.models import CandidateProfile, CandidateProfileChange, CandidateSkill, Skill
from job_engine.models.enums import ProfileChangeAction, SkillCategory
from job_engine.schemas.candidate import ProfileCreate, ProfileFields, SkillIn
from job_engine.utils.text import normalize_name

FIELDS = tuple(ProfileFields.model_fields)
CONTACT_FIELDS = frozenset({"email", "phone"})


class ProfileNotFoundError(LookupError):
    pass


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def get_profile(session: Session, profile_id: uuid.UUID) -> CandidateProfile:
    profile = session.scalar(
        select(CandidateProfile).where(CandidateProfile.id == profile_id)
        .options(selectinload(CandidateProfile.skills).selectinload(CandidateSkill.skill)))
    if profile is None:
        raise ProfileNotFoundError(f"candidate profile {profile_id} not found")
    return profile


def default_profile(session: Session) -> CandidateProfile:
    """The single active profile; an error when there are none or several."""
    ids = session.scalars(select(CandidateProfile.id).where(CandidateProfile.is_active)
                          .order_by(CandidateProfile.created_at)).all()
    if not ids:
        raise ProfileNotFoundError("no active candidate profile; create or import one first")
    if len(ids) > 1:
        raise ProfileNotFoundError("several active profiles; pass a profile id")
    return get_profile(session, ids[0])


def profile_fields(profile: CandidateProfile) -> dict[str, Any]:
    return {name: _plain(getattr(profile, name)) for name in FIELDS}


def profile_to_dict(profile: CandidateProfile) -> dict[str, Any]:
    mp = build_match_profile(profile)
    return {
        "id": str(profile.id), **profile_fields(profile), "is_active": profile.is_active,
        "skills": [skill_to_dict(cs) for cs in sorted(profile.skills, key=lambda c: c.skill.name.casefold())],
        "experience_years": str(mp.experience_years) if mp.experience_years is not None else None,
        "profile_hash": mp.hash,
        "created_at": profile.created_at, "updated_at": profile.updated_at,
    }


def skill_to_dict(cs: CandidateSkill) -> dict[str, Any]:
    return {"skill_id": str(cs.skill_id), "name": cs.skill.name,
            "category": cs.skill.category.value,
            "proficiency_level": _plain(cs.proficiency_level),
            "experience_months": cs.experience_months, "is_primary": cs.is_primary}


def _audit(session: Session, profile: CandidateProfile, action: ProfileChangeAction,
           changes: dict[str, Any], source: str) -> CandidateProfileChange:
    session.flush()
    session.refresh(profile, attribute_names=["skills"])
    record = CandidateProfileChange(candidate_profile_id=profile.id, action=action,
                                    changes=changes, source=source,
                                    profile_hash=build_match_profile(profile).hash)
    session.add(record)
    session.flush()
    return record


def _diff(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in FIELDS:
        if old.get(name) != new.get(name):
            out[name] = ({"changed": True} if name in CONTACT_FIELDS
                         else {"old": old.get(name), "new": new.get(name)})
    return out


def _skill(session: Session, item: SkillIn) -> Skill:
    key = normalize_name(item.name)
    skill = session.scalar(select(Skill).where(Skill.normalized_name == key))
    if skill is None:
        skill = Skill(name=item.name, normalized_name=key,
                      category=item.category or SkillCategory.OTHER)
        session.add(skill)
        session.flush()
    return skill


def _skill_state(cs: CandidateSkill) -> dict[str, Any]:
    return {"proficiency_level": _plain(cs.proficiency_level),
            "experience_months": cs.experience_months, "is_primary": cs.is_primary}


def _apply_skills(session: Session, profile: CandidateProfile, items: list[SkillIn], *,
                  replace: bool) -> dict[str, Any]:
    current = {cs.skill.normalized_name: cs for cs in profile.skills}
    changes: dict[str, Any] = {}
    wanted: set[str] = set()
    for item in items:
        skill = _skill(session, item)
        key = skill.normalized_name
        wanted.add(key)
        state = {"proficiency_level": _plain(item.proficiency_level),
                 "experience_months": item.experience_months, "is_primary": item.is_primary}
        cs = current.get(key)
        if cs is None:
            profile.skills.append(CandidateSkill(skill=skill, proficiency_level=item.proficiency_level,
                                                 experience_months=item.experience_months,
                                                 is_primary=item.is_primary))
            changes[skill.name] = {"added": state}
        elif _skill_state(cs) != state:
            changes[skill.name] = {"old": _skill_state(cs), "new": state}
            cs.proficiency_level = item.proficiency_level
            cs.experience_months = item.experience_months
            cs.is_primary = item.is_primary
    if replace:
        for key, cs in current.items():
            if key not in wanted:
                changes[cs.skill.name] = {"removed": _skill_state(cs)}
                profile.skills.remove(cs)
    return changes


def create_profile(session: Session, data: ProfileCreate, *, source: str = "api",
                   action: ProfileChangeAction = ProfileChangeAction.CREATED) -> CandidateProfile:
    values = data.model_dump(exclude={"skills"})
    profile = CandidateProfile(**{k: _store(k, v) for k, v in values.items()})
    session.add(profile)
    session.flush()
    skill_changes = _apply_skills(session, profile, data.skills, replace=True)
    fields = _diff({}, profile_fields(profile))
    _audit(session, profile, action, {"fields": fields, "skills": skill_changes}, source)
    return profile


def _store(name: str, value: Any) -> Any:
    if name == "preferred_employment_types":
        return [_plain(v) for v in value]
    return value


def update_profile(session: Session, profile: CandidateProfile, patch: dict[str, Any], *,
                   source: str = "api",
                   action: ProfileChangeAction = ProfileChangeAction.UPDATED) -> dict[str, Any]:
    """Apply a partial update. The merged result is validated as a whole, so cross-field
    rules (salary range, currency) hold. Raises ``ValidationError``. Returns the diff."""
    old = profile_fields(profile)
    merged = ProfileFields.model_validate({**old, **patch})
    new = {k: _plain(v) for k, v in merged.model_dump().items()}
    diff = _diff(old, new)
    for name in diff:
        setattr(profile, name, _store(name, getattr(merged, name)))
    if diff:
        _audit(session, profile, action, {"fields": diff}, source)
    return diff


def replace_skills(session: Session, profile: CandidateProfile, items: list[SkillIn], *,
                   source: str = "api") -> dict[str, Any]:
    changes = _apply_skills(session, profile, items, replace=True)
    if changes:
        _audit(session, profile, ProfileChangeAction.SKILLS_UPDATED, {"skills": changes}, source)
    return changes


def upsert_skill(session: Session, profile: CandidateProfile, item: SkillIn, *,
                 source: str = "api") -> dict[str, Any]:
    changes = _apply_skills(session, profile, [item], replace=False)
    if changes:
        _audit(session, profile, ProfileChangeAction.SKILLS_UPDATED, {"skills": changes}, source)
    return changes


def remove_skill(session: Session, profile: CandidateProfile, skill_id: uuid.UUID, *,
                 source: str = "api") -> bool:
    for cs in list(profile.skills):
        if cs.skill_id == skill_id:
            changes = {cs.skill.name: {"removed": _skill_state(cs)}}
            profile.skills.remove(cs)
            _audit(session, profile, ProfileChangeAction.SKILLS_UPDATED, {"skills": changes}, source)
            return True
    return False


def set_active(session: Session, profile: CandidateProfile, active: bool, *,
               source: str = "api") -> bool:
    if profile.is_active == active:
        return False
    profile.is_active = active
    _audit(session, profile, ProfileChangeAction.REACTIVATED if active else ProfileChangeAction.DEACTIVATED,
           {"is_active": {"old": not active, "new": active}}, source)
    return True


def import_profile(session: Session, document: dict[str, Any], *,
                   profile_id: uuid.UUID | None = None) -> tuple[CandidateProfile, dict[str, Any]]:
    """Create (or, with ``profile_id``, fully update) a profile from a structured document
    in the ``ProfileCreate`` format. Unknown keys are rejected; nothing is guessed."""
    data = ProfileCreate.model_validate(document)
    if profile_id is None:
        profile = create_profile(session, data, source="import", action=ProfileChangeAction.IMPORTED)
        return profile, {"created": True}
    profile = get_profile(session, profile_id)
    fields = data.model_dump(exclude={"skills"})
    diff = update_profile(session, profile, fields, source="import", action=ProfileChangeAction.IMPORTED)
    skills = _apply_skills(session, profile, data.skills, replace=True)
    if skills:
        _audit(session, profile, ProfileChangeAction.IMPORTED, {"skills": skills}, "import")
    return profile, {"created": False, "fields": diff, "skills": skills}


def history(session: Session, profile_id: uuid.UUID, limit: int = 100) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(CandidateProfileChange).where(CandidateProfileChange.candidate_profile_id == profile_id)
        .order_by(CandidateProfileChange.created_at.desc(), CandidateProfileChange.id).limit(limit))
    return [{"id": str(r.id), "action": r.action.value, "source": r.source, "changes": r.changes,
             "profile_hash": r.profile_hash, "created_at": r.created_at} for r in rows]


__all__ = ["ProfileNotFoundError", "ValidationError", "create_profile", "default_profile",
           "get_profile", "history", "import_profile", "profile_to_dict", "remove_skill",
           "replace_skills", "set_active", "update_profile", "upsert_skill"]
