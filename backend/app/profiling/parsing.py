"""Low-level parsers: text -> boolean / number / datetime (SRS 6.3, Appendix A).

All parsers work on a Series of *stripped, non-missing strings* and operate on the
**unique** values (weighted by how often they appear), so a column with a million rows
but a few thousand distinct values is cheap to parse.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import ProfilingConfig

# ======================================================================================
# Missing values and string cleaning
# ======================================================================================


@dataclass(frozen=True)
class CleanStrings:
    raw: pd.Series          # original strings (string dtype); <NA> where the cell is missing
    clean: pd.Series        # stripped strings (string dtype); <NA> where the cell is missing
    missing: np.ndarray     # True where the cell is null, blank, or a configured missing token
    blank_count: int        # cells that are empty or whitespace only (not null)


def to_string_series(series: pd.Series) -> pd.Series:
    """Any Series -> pandas string dtype (nulls become <NA>)."""
    if isinstance(series.dtype, pd.CategoricalDtype):
        series = series.astype(object)
    return series.astype("string")


def clean_strings(series: pd.Series, config: ProfilingConfig) -> CleanStrings:
    raw = to_string_series(series)
    null = raw.isna().to_numpy(dtype=bool)
    stripped = raw.str.strip()
    blank = (stripped == "").fillna(False).to_numpy(dtype=bool)
    missing = null | blank
    if config.missing_tokens:
        tokens = {t.lower() for t in config.missing_tokens}
        by_token = stripped.str.lower().isin(tokens).fillna(False).to_numpy(dtype=bool)
        missing = missing | by_token
    return CleanStrings(
        raw=raw.mask(missing),
        clean=stripped.mask(missing),
        missing=missing,
        blank_count=int(blank.sum()),
    )


_WORDS = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+")


def name_tokens(name: object) -> set[str]:
    """Lower-case words of a column name: 'customerId' -> {'customer', 'id'}."""
    return {w.lower() for w in _WORDS.findall(str(name))}


def _uniques(tokens: pd.Series) -> tuple[pd.Series, np.ndarray, pd.Index]:
    """Unique values (as a string Series), their counts, and the index used to map back."""
    counts = tokens.value_counts(sort=False)
    unique = pd.Series(counts.index.to_numpy(dtype=object), dtype="string")
    return unique, counts.to_numpy(dtype=np.int64), counts.index


# ======================================================================================
# Numbers
# ======================================================================================

# Dot as decimal separator, comma as thousands separator ("1,234.56", "-3.5e-2", ".5").
_NUM_DOT = (
    r"[+-]?(?:[0-9]+|[0-9]*\.[0-9]+"
    r"|(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)[eE][+-]?[0-9]+"
    r"|[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?)"
)
# Comma as decimal separator, dot as thousands separator ("3,14", "1.234,56").
_NUM_COMMA = r"[+-]?(?:[0-9]+|[0-9]*,[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]+)?)"


@dataclass(frozen=True)
class NumericParse:
    values: np.ndarray               # float64, NaN where the token is not a number
    share: float                     # share of tokens that are numbers
    locale: str                      # "dot" or "comma" (decimal separator)
    thousands_separator: str | None


def parse_numeric(tokens: pd.Series, locale: str = "auto") -> NumericParse:
    """Parse strings as numbers; decides between '1,234.56' and '1.234,56' by the column.

    A token like '1,234' (or '1.234') is ambiguous. The locale with MORE matching values
    wins; on a tie the dot-decimal reading is used (so '1,234' is one thousand two hundred
    and thirty-four, and '3,14' is 3.14 because only the comma reading matches it).
    """
    if len(tokens) == 0:
        return NumericParse(np.empty(0), 0.0, "dot", None)

    unique, weights, index = _uniques(tokens)
    match_dot = unique.str.fullmatch(_NUM_DOT).to_numpy(dtype=bool)
    match_comma = unique.str.fullmatch(_NUM_COMMA).to_numpy(dtype=bool)
    total = weights.sum()

    if locale == "auto":
        use_comma = weights[match_comma].sum() > weights[match_dot].sum()
    else:
        use_comma = locale == "comma"

    if use_comma:
        text = unique.where(match_comma).str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
        matched = match_comma
        thousands = "." if unique[matched].str.contains(".", regex=False).any() else None
    else:
        text = unique.where(match_dot).str.replace(",", "", regex=False)
        matched = match_dot
        thousands = "," if unique[matched].str.contains(",", regex=False).any() else None

    numbers = pd.to_numeric(text, errors="coerce").astype("float64").to_numpy()
    valid = matched & ~np.isnan(numbers)
    values = numbers[index.get_indexer(tokens)]
    share = float(weights[valid].sum() / total)
    return NumericParse(values, share, "comma" if use_comma else "dot", thousands)


def leading_zero_codes(tokens: pd.Series, share_threshold: float) -> bool:
    """True if the column looks like codes with leading zeros (e.g. postcodes '01234').

    Such a column must stay text: converting it to integers would drop the zeros.
    """
    if len(tokens) == 0:
        return False
    unique, weights, _ = _uniques(tokens)
    digits = unique.str.fullmatch("[0-9]+").to_numpy(dtype=bool)
    if not digits.any():
        return False
    lengths = unique.str.len().to_numpy(dtype=np.int64)
    with_zero = digits & (lengths > 1) & unique.str.startswith("0").to_numpy(dtype=bool)
    share = weights[with_zero].sum() / weights.sum()
    return bool(share > share_threshold and np.unique(lengths[digits]).size == 1)


# ======================================================================================
# Booleans
# ======================================================================================

# true/false, yes/no, y/n, 1/0 as in the SRS, plus da/ne (yes/no in Croatian).
BOOLEAN_PAIRS: tuple[tuple[str, str], ...] = (
    ("true", "false"), ("t", "f"), ("yes", "no"), ("y", "n"), ("da", "ne"), ("1", "0"),
)


@dataclass(frozen=True)
class BooleanParse:
    values: pd.arrays.BooleanArray   # True / False / <NA> for tokens outside the vocabulary
    share: float
    true_token: str | None
    false_token: str | None


def parse_boolean(tokens: pd.Series, pair: tuple[str, str] | None = None) -> BooleanParse:
    """Match the tokens against one true/false vocabulary (case-insensitive).

    Only one pair is used per column, so a column mixing 'yes' and '1' is not Boolean.
    The pair 1/0 needs both values present, otherwise a column of only 1s or only 0s
    would be called Boolean instead of Integer.
    """
    if len(tokens) == 0:
        return BooleanParse(pd.array([], dtype="boolean"), 0.0, None, None)

    lowered = tokens.str.lower()
    unique, weights, index = _uniques(lowered)
    candidates = [pair] if pair is not None else list(BOOLEAN_PAIRS)

    best, best_share = None, 0.0
    for true_token, false_token in candidates:
        present = np.isin(unique.to_numpy(dtype=object), [true_token, false_token])
        if true_token == "1" and present.sum() < 2:
            continue
        share = weights[present].sum() / weights.sum()
        if share > best_share:
            best, best_share = (true_token, false_token), float(share)

    if best is None:
        return BooleanParse(pd.array([pd.NA] * len(tokens), dtype="boolean"), 0.0, None, None)

    mapped = np.full(len(unique), -1, dtype=np.int8)
    names = unique.to_numpy(dtype=object)
    mapped[names == best[0]] = 1
    mapped[names == best[1]] = 0
    per_token = mapped[index.get_indexer(lowered)]
    values = pd.array(np.where(per_token < 0, pd.NA, per_token == 1), dtype="boolean")
    return BooleanParse(values, best_share, best[0], best[1])


# ======================================================================================
# Dates
# ======================================================================================

_TIME = r"(?:[ T]+(?P<h>[0-9]{1,2}):(?P<mi>[0-9]{2})(?::(?P<s>[0-9]{2}))?)?"
_ISO = (
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?)?"
    r"(?:Z|[+-][0-9]{2}:?[0-9]{2})?"
)
# 'a' and 'b' are the first and second field; for year-first dates 'b' is the month and 'a' the day.
_FAMILY_PATTERNS = {
    "dot":   r"(?P<a>[0-9]{1,2})\.(?P<b>[0-9]{1,2})\.(?P<y>[0-9]{4})\.?" + _TIME,
    "slash": r"(?P<a>[0-9]{1,2})/(?P<b>[0-9]{1,2})/(?P<y>[0-9]{4})" + _TIME,
    "dash":  r"(?P<a>[0-9]{1,2})-(?P<b>[0-9]{1,2})-(?P<y>[0-9]{4})" + _TIME,
    "ymd":   r"(?P<y>[0-9]{4})/(?P<b>[0-9]{1,2})/(?P<a>[0-9]{1,2})" + _TIME,
}
DATE_FAMILIES = ("iso", *_FAMILY_PATTERNS)


@dataclass(frozen=True)
class DatetimeParse:
    values: np.ndarray        # datetime64[ns], NaT where the token is not a valid date
    share: float
    family: str | None        # one of DATE_FAMILIES
    format: str | None        # human readable, e.g. '%d.%m.%Y' or 'ISO 8601'
    has_time: bool


def _extract_family(unique: pd.Series, family: str) -> tuple[np.ndarray, pd.DataFrame | None]:
    if family == "iso":
        return unique.str.fullmatch(_ISO).to_numpy(dtype=bool), None
    frame = unique.str.extract("^" + _FAMILY_PATTERNS[family] + "$")
    return frame["y"].notna().to_numpy(dtype=bool), frame


def parse_datetime(tokens: pd.Series, family: str | None = None) -> DatetimeParse:
    """Parse strings as dates: ISO 8601 first, then DD.MM.YYYY, DD/MM/YYYY, MM/DD/YYYY, ...

    The family (ISO, dot, slash, dash, year-first) with most matching values is used for the
    whole column. For 'a/b/yyyy' and 'a-b-yyyy' the day/month order is taken from the data:
    a first field above 12 means day-first, a second field above 12 means month-first;
    when nothing decides it, slashes are read month-first and dashes and dots day-first.
    Timezone-aware ISO values are converted to UTC and stored without a timezone.
    """
    if len(tokens) == 0:
        return DatetimeParse(np.empty(0, dtype="datetime64[ns]"), 0.0, None, None, False)

    unique, weights, index = _uniques(tokens)
    total = weights.sum()

    if family is None:
        scores = {f: weights[_extract_family(unique, f)[0]].sum() for f in DATE_FAMILIES}
        family = max(scores, key=lambda f: scores[f])
        if scores[family] == 0:
            return DatetimeParse(
                np.full(len(tokens), np.datetime64("NaT"), dtype="datetime64[ns]"), 0.0, None, None, False
            )

    matched, frame = _extract_family(unique, family)

    if family == "iso":
        parsed = pd.to_datetime(unique.where(matched), format="ISO8601", utc=True, errors="coerce")
        values_unique = parsed.dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
        has_time = bool((unique[matched].str.len() > 10).any())
        fmt = "ISO 8601"
    else:
        first = pd.to_numeric(frame["a"]).astype("float64").to_numpy()
        second = pd.to_numeric(frame["b"]).astype("float64").to_numpy()
        year = pd.to_numeric(frame["y"]).astype("float64").to_numpy()

        if family == "ymd":
            day, month, order = first, second, "%Y/%m/%d"
        else:
            first_max = np.nanmax(first[matched]) if matched.any() else 0
            second_max = np.nanmax(second[matched]) if matched.any() else 0
            if first_max > 12:
                day_first = True
            elif second_max > 12:
                day_first = False
            else:
                day_first = family != "slash"
            day, month = (first, second) if day_first else (second, first)
            sep = {"dot": ".", "slash": "/", "dash": "-"}[family]
            order = sep.join(["%d", "%m"] if day_first else ["%m", "%d"]) + sep + "%Y"
            if family == "dot" and unique[matched].str.endswith(".").any():
                order += "."

        date = pd.to_datetime(pd.DataFrame({"year": year, "month": month, "day": day}), errors="coerce")
        hours = pd.to_numeric(frame["h"]).astype("float64").fillna(0).to_numpy()
        minutes = pd.to_numeric(frame["mi"]).astype("float64").fillna(0).to_numpy()
        seconds = pd.to_numeric(frame["s"]).astype("float64").fillna(0).to_numpy()
        valid_time = (hours <= 23) & (minutes <= 59) & (seconds <= 59)
        offset = pd.Series(pd.to_timedelta(hours * 3600 + minutes * 60 + seconds, unit="s"), index=date.index)
        combined = (date + offset).where(valid_time)
        values_unique = combined.to_numpy(dtype="datetime64[ns]")
        has_time = bool(frame["h"][matched].notna().any())
        fmt = order + (" %H:%M:%S" if frame["s"][matched].notna().any() else " %H:%M" if has_time else "")

    valid = matched & ~np.isnat(values_unique)
    values = values_unique[index.get_indexer(tokens)]
    return DatetimeParse(values, float(weights[valid].sum() / total), family, fmt, has_time)
