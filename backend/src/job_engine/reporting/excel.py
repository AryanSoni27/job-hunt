"""Formatted Excel workbooks from plain row dicts (M11).

Pure functions, no database access. Pandas builds each sheet; OpenPyXL applies
the formatting (bold frozen header, auto-filter, column widths, number/date
formats, safe hyperlinks).

Safety rules:
- Every text value from collected data is untrusted. Values that a spreadsheet
  could treat as a formula (leading ``= + - @`` or a control character) are
  prefixed with an apostrophe so they are stored and shown as text.
- XML-illegal control characters are removed; over-long text is truncated to
  Excel's cell limit (with a visible marker).
- Only ``http``/``https`` URLs become clickable hyperlinks.
- Missing values stay empty cells; nothing is filled in.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pandas as pd
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

ColumnKind = Literal["text", "long_text", "url", "datetime", "date", "number", "score", "integer", "auto"]

EXCEL_CELL_LIMIT = 32_767
SHEET_NAME_LIMIT = 31
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")
TRUNCATION_MARK = " …[truncated]"

_HEADER_FONT = Font(bold=True, color="FFFFFF")
_HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
_LINK_FONT = Font(color="0563C1", underline="single")
_NUMBER_FORMATS: dict[str, str] = {
    "datetime": "yyyy-mm-dd hh:mm",
    "date": "yyyy-mm-dd",
    "number": "#,##0.##",
    "score": "0.0",
    "integer": "0",
}
_MAX_WIDTH = {"long_text": 80, "url": 50}
_DEFAULT_MAX_WIDTH = 45


@dataclass(frozen=True)
class Column:
    key: str
    header: str
    kind: ColumnKind = "text"


@dataclass
class SheetData:
    name: str
    columns: Sequence[Column]
    rows: list[dict[str, Any]] = field(default_factory=list)
    truncated_from: int | None = None  # total rows available when ``rows`` was capped
    empty_note: str = "No data"


def safe_text(value: str) -> str:
    """Make an untrusted string safe and valid for a spreadsheet cell."""
    text = ILLEGAL_CHARACTERS_RE.sub("", value)
    if text.startswith(FORMULA_PREFIXES):
        text = "'" + text
    if len(text) > EXCEL_CELL_LIMIT:
        text = text[: EXCEL_CELL_LIMIT - len(TRUNCATION_MARK)] + TRUNCATION_MARK
    return text


def is_web_url(value: Any) -> bool:
    if not isinstance(value, str) or len(value) > 2000:
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def cell_value(value: Any, kind: ColumnKind, tz: ZoneInfo) -> Any:
    """Convert one Python value to what the workbook stores. ``None`` stays ``None``."""
    if value is None:
        return None
    if isinstance(value, Enum):
        value = value.value
    if kind == "auto":  # mixed column (Summary): numbers stay numbers, times become readable text
        if isinstance(value, bool):
            return "yes" if value else "no"
        if isinstance(value, int | float | Decimal):
            return float(value) if isinstance(value, Decimal) else value
        if isinstance(value, datetime):
            return (value.astimezone(tz) if value.tzinfo else value).strftime("%Y-%m-%d %H:%M")
        return safe_text(str(value))
    if kind == "datetime":
        if isinstance(value, datetime):
            # Excel has no time zones: show local report time without tzinfo.
            return value.astimezone(tz).replace(tzinfo=None) if value.tzinfo else value
        return value
    if kind == "date":
        if isinstance(value, datetime):
            return (value.astimezone(tz) if value.tzinfo else value).date()
        return value if isinstance(value, date) else None
    if kind in ("number", "score", "integer"):
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, Decimal):
            return int(value) if kind == "integer" else float(value)
        return value if isinstance(value, int | float) else None
    if isinstance(value, list | tuple | set):
        value = ", ".join(str(v) for v in value if v is not None)
        if not value:
            return None
    return safe_text(str(value))


def _frame(sheet: SheetData, tz: ZoneInfo) -> pd.DataFrame:
    records = [[cell_value(row.get(c.key), c.kind, tz) for c in sheet.columns] for row in sheet.rows]
    frame = pd.DataFrame(records, columns=[c.header for c in sheet.columns], dtype=object)
    return frame.astype(object).where(frame.notna(), None)


def _format(ws: Worksheet, sheet: SheetData, frame: pd.DataFrame) -> None:
    n_rows = len(frame)
    for idx, col in enumerate(sheet.columns, start=1):
        letter = get_column_letter(idx)
        header = ws.cell(row=1, column=idx)
        header.font = _HEADER_FONT
        header.fill = _HEADER_FILL
        header.alignment = Alignment(vertical="center", wrap_text=False)
        values = frame.iloc[:, idx - 1] if n_rows else []
        longest = max([len(col.header)] + [len(str(v)) for v in list(values)[:500] if v is not None])
        if col.kind in ("datetime", "date"):
            longest = max(longest, 16 if col.kind == "datetime" else 10)
        ws.column_dimensions[letter].width = min(longest + 2, _MAX_WIDTH.get(col.kind, _DEFAULT_MAX_WIDTH))
        fmt = _NUMBER_FORMATS.get(col.kind)
        for row in range(2, n_rows + 2):
            cell = ws.cell(row=row, column=idx)
            if cell.value is None:
                continue
            if fmt:
                cell.number_format = fmt
            if col.kind == "url" and is_web_url(cell.value):
                cell.hyperlink = cell.value
                cell.font = _LINK_FONT
            elif col.kind == "long_text":
                cell.alignment = Alignment(wrap_text=False, vertical="top")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(sheet.columns))}{max(n_rows + 1, 1)}"


def _sheet_name(name: str, used: set[str]) -> str:
    base = "".join(ch for ch in name if ch not in '[]:*?/\\')[:SHEET_NAME_LIMIT] or "Sheet"
    candidate, n = base, 2
    while candidate.lower() in used:
        suffix = f" ({n})"
        candidate, n = base[: SHEET_NAME_LIMIT - len(suffix)] + suffix, n + 1
    used.add(candidate.lower())
    return candidate


def summary_sheet(meta: Iterable[tuple[str, Any]], sheets: Sequence[SheetData]) -> SheetData:
    """First sheet: report metadata, then one line per data sheet with its row count."""
    rows: list[dict[str, Any]] = [{"item": k, "value": v, "note": None} for k, v in meta]
    rows.append({"item": None, "value": None, "note": None})
    for s in sheets:
        if not s.rows:
            note = f"{s.empty_note} (sheet omitted)"
        elif s.truncated_from and s.truncated_from > len(s.rows):
            note = f"Truncated: first {len(s.rows)} of {s.truncated_from} rows"
        else:
            note = None
        rows.append({"item": s.name, "value": len(s.rows), "note": note})
    return SheetData("Summary", [Column("item", "Item"), Column("value", "Value", "auto"), Column("note", "Note")], rows)


def write_workbook(path: Path, sheets: Sequence[SheetData], meta: Iterable[tuple[str, Any]],
                   tz: ZoneInfo) -> dict[str, int]:
    """Write ``Summary`` plus every non-empty sheet to ``path`` (must not exist).

    Writes to a temporary file first and renames it, so a crash never leaves a
    half-written workbook under the final name. Returns rows per data sheet.
    """
    if path.exists():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.partial.xlsx")
    used: set[str] = set()
    try:
        with pd.ExcelWriter(tmp, engine="openpyxl") as writer:
            summary = summary_sheet(meta, sheets)
            for sheet in [summary, *[s for s in sheets if s.rows]]:
                name = _sheet_name(sheet.name, used)
                frame = _frame(sheet, tz)
                frame.to_excel(writer, sheet_name=name, index=False)
                _format(writer.sheets[name], sheet, frame)
        if path.exists():  # never overwrite an earlier report
            raise FileExistsError(path)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return {s.name: len(s.rows) for s in sheets}
