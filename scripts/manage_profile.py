"""Candidate profile management (M9).

The structured-file import accepts JSON (or YAML) in exactly the API's profile
format; see config/candidate_profile.example.json. Unknown keys are rejected and
nothing missing is filled in. Every change is recorded in the profile history.

Examples (project root, venv active):
    python scripts/manage_profile.py list
    python scripts/manage_profile.py import my_profile.json               # create
    python scripts/manage_profile.py import my_profile.json --profile-id <id>   # update
    python scripts/manage_profile.py show [<id>]
    python scripts/manage_profile.py export <id> > my_profile.json
    python scripts/manage_profile.py history <id>
    python scripts/manage_profile.py deactivate <id>

Exit codes: 0 ok, 1 failed, 2 bad config / invalid file.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

import _bootstrap
import yaml
from _bootstrap import EXIT_CONFIG, EXIT_FAILED, EXIT_OK
from pydantic import ValidationError
from sqlalchemy import select

from job_engine.database.connection import Database
from job_engine.models import CandidateProfile
from job_engine.services import candidate_profiles as svc

MAX_FILE_BYTES = 1_000_000


def _load_document(path: Path) -> dict:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{path} is larger than {MAX_FILE_BYTES} bytes")
    text = path.read_text(encoding="utf-8-sig")
    data = yaml.safe_load(text) if path.suffix.lower() in (".yaml", ".yml") else json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("the file must contain one profile object")
    return data


def _print_profile(data: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, default=str))
        return
    skills = ", ".join(s["name"] + (" *" if s["is_primary"] else "") for s in data["skills"])
    print(f"{data['id']}  {data['full_name']}  active={data['is_active']}")
    print(f"  experience: {data['experience_years'] or 'not stated'} years | titles: {data['preferred_job_titles']}")
    print(f"  locations: {data['preferred_locations']} | remote: {data['remote_preference']} "
          f"| relocate: {data['willing_to_relocate']}")
    print(f"  employment: {data['preferred_employment_types']} | authorized: {data['work_authorized_countries']} "
          f"| needs sponsorship: {data['requires_visa_sponsorship']}")
    print(f"  skills: {skills or '-'}")
    print(f"  profile_hash: {data['profile_hash']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    p_show = sub.add_parser("show")
    p_show.add_argument("profile_id", type=uuid.UUID, nargs="?")
    p_imp = sub.add_parser("import", help="create/update a profile from a JSON or YAML file")
    p_imp.add_argument("file", type=Path)
    p_imp.add_argument("--profile-id", type=uuid.UUID, help="update this profile instead of creating one")
    p_imp.add_argument("--dry-run", action="store_true", help="validate only")
    p_exp = sub.add_parser("export", help="print a profile in the import format")
    p_exp.add_argument("profile_id", type=uuid.UUID)
    p_hist = sub.add_parser("history")
    p_hist.add_argument("profile_id", type=uuid.UUID)
    for name in ("deactivate", "activate"):
        sub.add_parser(name).add_argument("profile_id", type=uuid.UUID)
    args = parser.parse_args()

    settings = _bootstrap.init(console_level="WARNING")
    if args.command == "import":
        try:
            document = _load_document(args.file)
            if args.dry_run:
                from job_engine.schemas.candidate import ProfileCreate
                ProfileCreate.model_validate(document)
                print("valid")
                return EXIT_OK
        except (OSError, ValueError, yaml.YAMLError) as exc:
            if isinstance(exc, ValidationError):
                for e in exc.errors():
                    print(f"  {'.'.join(map(str, e['loc']))}: {e['msg']}", file=sys.stderr)
            print(f"FAILED: invalid profile file: {exc.__class__.__name__}"
                  + ("" if isinstance(exc, ValidationError) else f": {exc}"), file=sys.stderr)
            return EXIT_CONFIG
    db = Database(settings)
    try:
        with db.session() as session:
            if args.command == "list":
                for p in session.scalars(select(CandidateProfile).order_by(CandidateProfile.created_at)):
                    print(f"{p.id}  {p.full_name}  active={p.is_active}")
                return EXIT_OK
            if args.command == "import":
                try:
                    profile, summary = svc.import_profile(session, document, profile_id=args.profile_id)
                except ValidationError as exc:
                    session.rollback()
                    for e in exc.errors():
                        print(f"  {'.'.join(map(str, e['loc']))}: {e['msg']}", file=sys.stderr)
                    print("FAILED: invalid profile file", file=sys.stderr)
                    return EXIT_CONFIG
                session.flush()
                print(f"{'created' if summary['created'] else 'updated'} profile {profile.id}")
                if not summary["created"]:
                    print(f"  fields changed: {sorted(summary['fields'])}; skills changed: {sorted(summary['skills'])}")
                return EXIT_OK
            if args.command == "show":
                profile = (svc.get_profile(session, args.profile_id) if args.profile_id
                           else svc.default_profile(session))
                _print_profile(svc.profile_to_dict(profile), args.json)
                return EXIT_OK
            if args.command == "export":
                data = svc.profile_to_dict(svc.get_profile(session, args.profile_id))
                doc = {k: data[k] for k in svc.FIELDS}
                doc["skills"] = [{k: s[k] for k in ("name", "proficiency_level", "experience_months",
                                                     "is_primary")} for s in data["skills"]]
                print(json.dumps(doc, indent=2, default=str))
                return EXIT_OK
            if args.command == "history":
                print(json.dumps(svc.history(session, args.profile_id), indent=2, default=str))
                return EXIT_OK
            profile = svc.get_profile(session, args.profile_id)
            changed = svc.set_active(session, profile, args.command == "activate", source="script")
            print(f"{profile.id}: is_active={profile.is_active} ({'changed' if changed else 'unchanged'})")
            return EXIT_OK
    except svc.ProfileNotFoundError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return EXIT_FAILED
    finally:
        db.dispose()


if __name__ == "__main__":
    sys.exit(main())
