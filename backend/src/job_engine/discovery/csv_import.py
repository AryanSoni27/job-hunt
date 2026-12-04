"""Parse a user-provided company CSV into candidates.

Header names are matched case-insensitively with common aliases; only ``name``
is required. Example::

    name,website,careers_url,industry,country,headquarters,description
    Acme,https://acme.com,https://acme.com/careers,Fintech,India,Pune,...
"""

from __future__ import annotations

import csv
import io
import re

from pydantic import ValidationError

from job_engine.discovery.base import CandidateBatch, CompanyCandidate

ALIASES: dict[str, tuple[str, ...]] = {
    "name": ("name", "company", "company_name", "company name", "organisation", "organization"),
    "website_url": ("website", "website_url", "url", "homepage", "domain", "site"),
    "careers_url": ("careers_url", "careers", "career_page", "careers page", "jobs_url", "jobs"),
    "description": ("description", "about", "summary"),
    "industry": ("industry", "sector", "category"),
    "company_size": ("company_size", "size", "employees"),
    "headquarters_location": ("headquarters", "headquarters_location", "hq", "location", "city"),
    "country": ("country",),
}


def _header_key(value: str) -> str:
    """"Careers URL", "careers_url" and "Careers-URL" all become "careers url"."""
    return re.sub(r"[\s_-]+", " ", value.strip().casefold())


class CsvFormatError(ValueError):
    """The CSV cannot be used at all (no header / no name column / too large)."""


def parse_company_csv(text: str, *, source_name: str, max_rows: int) -> CandidateBatch:
    text = text.lstrip("﻿")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        raise CsvFormatError("CSV has no header row")
    header = {_header_key(h): h for h in reader.fieldnames if h}
    columns: dict[str, str] = {}
    for field, aliases in ALIASES.items():
        for alias in map(_header_key, aliases):
            if alias in header:
                columns[field] = header[alias]
                break
    if "name" not in columns:
        raise CsvFormatError(f"CSV needs a company name column (one of {ALIASES['name']})")

    batch = CandidateBatch()
    for index, row in enumerate(reader, start=2):  # line 1 is the header
        if index - 1 > max_rows:
            batch.truncated = True
            break
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue  # blank line
        reference = f"{source_name}#row{index}"
        values = {field: (row.get(column) or "") for field, column in columns.items()}
        try:
            batch.candidates.append(CompanyCandidate(
                **values, source_reference=reference,
                raw_data={k: v for k, v in row.items() if k and isinstance(v, str) and v.strip()},
            ))
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            batch.rejected.append({"reference": reference, "reason": problems[:300]})
    return batch
