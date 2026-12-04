"""Country reference data. Canonical form stored in ``jobs.country``: English short name."""

from __future__ import annotations

COUNTRY_BY_CODE: dict[str, str] = {
    "AE": "United Arab Emirates", "AR": "Argentina", "AT": "Austria", "AU": "Australia",
    "BD": "Bangladesh", "BE": "Belgium", "BG": "Bulgaria", "BR": "Brazil", "CA": "Canada",
    "CH": "Switzerland", "CL": "Chile", "CN": "China", "CO": "Colombia", "CR": "Costa Rica",
    "CZ": "Czechia", "DE": "Germany", "DK": "Denmark", "EE": "Estonia", "EG": "Egypt",
    "ES": "Spain", "FI": "Finland", "FR": "France", "GB": "United Kingdom", "GR": "Greece",
    "HK": "Hong Kong", "HR": "Croatia", "HU": "Hungary", "ID": "Indonesia", "IE": "Ireland",
    "IL": "Israel", "IN": "India", "IT": "Italy", "JP": "Japan", "KE": "Kenya",
    "KR": "South Korea", "LK": "Sri Lanka", "LT": "Lithuania", "LU": "Luxembourg",
    "LV": "Latvia", "MA": "Morocco", "MX": "Mexico", "MY": "Malaysia", "NG": "Nigeria",
    "NL": "Netherlands", "NO": "Norway", "NZ": "New Zealand", "PE": "Peru",
    "PH": "Philippines", "PK": "Pakistan", "PL": "Poland", "PT": "Portugal", "QA": "Qatar",
    "RO": "Romania", "RS": "Serbia", "SA": "Saudi Arabia", "SE": "Sweden", "SG": "Singapore",
    "SI": "Slovenia", "SK": "Slovakia", "TH": "Thailand", "TR": "Turkey", "TW": "Taiwan",
    "UA": "Ukraine", "US": "United States", "UY": "Uruguay", "VN": "Vietnam",
    "ZA": "South Africa",
}


def country_from_code(code: str | None) -> str | None:
    """ISO 3166-1 alpha-2 -> name. Unknown codes return ``None`` (never guessed)."""
    if not code:
        return None
    return COUNTRY_BY_CODE.get(code.strip().upper())


_NAME_BY_LOWER: dict[str, str] = {name.casefold(): name for name in COUNTRY_BY_CODE.values()}
# Common written variants -> canonical name (only unambiguous ones).
COUNTRY_ALIASES: dict[str, str] = {
    "usa": "United States", "u.s.a.": "United States", "u.s.": "United States",
    "united states of america": "United States", "america": "United States",
    "uk": "United Kingdom", "u.k.": "United Kingdom", "great britain": "United Kingdom",
    "england": "United Kingdom", "scotland": "United Kingdom", "wales": "United Kingdom",
    "britain": "United Kingdom", "bharat": "India", "republic of india": "India",
    "uae": "United Arab Emirates", "u.a.e.": "United Arab Emirates",
    "the netherlands": "Netherlands", "holland": "Netherlands", "deutschland": "Germany",
    "czech republic": "Czechia", "korea": "South Korea", "republic of korea": "South Korea",
    "türkiye": "Turkey", "turkiye": "Turkey", "españa": "Spain", "brasil": "Brazil",
    "méxico": "Mexico", "polska": "Poland", "österreich": "Austria", "schweiz": "Switzerland",
    "suisse": "Switzerland", "italia": "Italy", "viet nam": "Vietnam",
    "ind": "India", "gbr": "United Kingdom", "deu": "Germany", "aus": "Australia",
    "sgp": "Singapore", "irl": "Ireland", "nld": "Netherlands", "fra": "France", "esp": "Spain",
}


def normalize_country(value: str | None) -> str | None:
    """Canonical country name for a stated country; unrecognized values are only
    cleaned (whitespace), never replaced by a guess."""
    if not value:
        return None
    text = " ".join(str(value).split()).strip(" ,.;")
    return (recognized_country(text) or text) if text else None


def recognized_country(value: str | None) -> str | None:
    """Canonical name only if ``value`` is a known country (else ``None``)."""
    if not value:
        return None
    text = " ".join(str(value).split()).strip(" ,.;")
    key = text.casefold()
    if key in _NAME_BY_LOWER:
        return _NAME_BY_LOWER[key]
    if key in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[key]
    if len(text) == 2 and text.isalpha() and text.isupper():
        return country_from_code(text)
    return None
