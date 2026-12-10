"""Column type detection (F14, SRS 6.3) following the ordered procedure of Appendix A.

Order of decisions for a column of text:

1. Boolean      one true/false vocabulary (true/false, yes/no, y/n, t/f, 1/0), case-insensitive
2. Numeric      at least 95 % of the values are numbers. Then, in this order:
                Identifier (unique in every row and named like id/key/code, or a 1..n or 0..n-1 sequence),
                Latitude / Longitude (name + valid range), Integer (all values whole), Float
3. Datetime     at least 95 % of the values parse as dates
4. Identifier   unique in every row and named like id/key/code (text identifiers such as 'C001')
5. Text         average length >= 30, or more than 50 % unique values
6. Categorical  at most 50 unique values, or unique values <= 5 % of the rows
7. Fallback     short text with many distinct values: Categorical, flagged as high cardinality

Columns that already have a numeric, boolean or datetime dtype (Excel, JSON, Parquet) go through
the same decisions without being converted to text first.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import DEFAULT_CONFIG, NUMERIC_TYPES, ColumnType, ProfilingConfig
from .parsing import (
    CleanStrings,
    clean_strings,
    leading_zero_codes,
    name_tokens,
    parse_boolean,
    parse_datetime,
    parse_numeric,
)


@dataclass
class TypeDetection:
    type: ColumnType
    match_share: float                     # share of non-missing values consistent with the type
    reason: str                            # short explanation for the interface
    shares: dict[str, float] = field(default_factory=dict)   # share of every candidate that was tried
    details: dict = field(default_factory=dict)              # locale, date format, flags, ...
    overridden: bool = False               # True when the owner forced the type (F11)

    def to_dict(self) -> dict:
        return {
            "type": self.type.value,
            "match_share": self.match_share,
            "reason": self.reason,
            "shares": self.shares,
            "details": self.details,
            "overridden": self.overridden,
        }


@dataclass
class ColumnAnalysis:
    """A column after type detection: typed values plus what is missing or invalid."""

    name: str
    n_rows: int
    detection: TypeDetection
    values: pd.Series          # typed values; NaN / NaT / <NA> where missing or invalid
    missing: np.ndarray        # True: null, blank or a configured missing token
    invalid: np.ndarray        # True: present, but not valid for the chosen type
    blank_count: int = 0       # empty or whitespace-only strings (subset of `missing`)


# ======================================================================================
# Helpers
# ======================================================================================


def _native_kind(series: pd.Series) -> str:
    dtype = series.dtype
    if pd.api.types.is_bool_dtype(dtype):
        return "string"      # booleans go through the text path ('True' / 'False')
    if pd.api.types.is_datetime64_any_dtype(dtype):
        return "datetime"
    if pd.api.types.is_numeric_dtype(dtype) and not pd.api.types.is_complex_dtype(dtype):
        return "numeric"
    return "string"


def _is_sequence(valid: np.ndarray) -> bool:
    """1, 2, 3, ... or 0, 1, 2, ... in file order (a row counter)."""
    if valid.size < 2 or valid[0] not in (0.0, 1.0):
        return False
    return bool(np.array_equal(valid, np.arange(valid[0], valid[0] + valid.size)))


def _decide_numeric(
    values: np.ndarray, n_rows: int, name: str, config: ProfilingConfig, *, check_boolean: bool
) -> tuple[ColumnType, str, dict]:
    """Choose Boolean / Identifier / Latitude / Longitude / Integer / Float for numbers."""
    valid = values[~np.isnan(values)]
    tokens = name_tokens(name)

    if check_boolean and valid.size and set(np.unique(valid)) == {0.0, 1.0}:
        return ColumnType.BOOLEAN, "only the values 0 and 1", {"true_value": "1", "false_value": "0"}

    unique_every_row = valid.size == n_rows and np.unique(valid).size == n_rows
    if unique_every_row and tokens & config.identifier_name_tokens:
        return ColumnType.IDENTIFIER, "unique in every row and named like an identifier", {"numeric": True}
    if unique_every_row and _is_sequence(valid):
        return ColumnType.IDENTIFIER, "unique row counter (consecutive numbers from 0 or 1)", {"numeric": True}

    if valid.size:
        if tokens & config.latitude_name_tokens and valid.min() >= -90 and valid.max() <= 90:
            return ColumnType.LATITUDE, "numbers in [-90, 90] with a latitude-like name", {}
        if tokens & config.longitude_name_tokens and valid.min() >= -180 and valid.max() <= 180:
            return ColumnType.LONGITUDE, "numbers in [-180, 180] with a longitude-like name", {}

    whole = valid.size > 0 and bool(np.all(np.isfinite(valid)) and np.all(valid == np.round(valid)))
    if whole:
        return ColumnType.INTEGER, "all values are whole numbers", {}
    return ColumnType.FLOAT, "numbers with decimals", {}


def _text_decision(
    tokens: pd.Series, n_rows: int, config: ProfilingConfig
) -> tuple[ColumnType, str, dict]:
    n = len(tokens)
    unique = int(tokens.nunique())
    ratio = unique / n
    avg_length = float(tokens.str.len().mean())
    details = {"unique_count": unique, "unique_ratio": ratio, "avg_length": avg_length}

    if avg_length >= config.text_min_avg_length or ratio > config.text_min_unique_ratio:
        why = (f"average length {avg_length:.1f} characters" if avg_length >= config.text_min_avg_length
               else f"{ratio:.0%} of the values are unique")
        return ColumnType.TEXT, why, details
    if unique <= config.categorical_max_unique or ratio <= config.categorical_max_unique_ratio:
        return ColumnType.CATEGORICAL, f"{unique} unique values", details
    details["high_cardinality"] = True
    return ColumnType.CATEGORICAL, f"short text with many distinct values ({unique})", details


def _as_row_values(n_rows: int, missing: np.ndarray, parsed: np.ndarray, dtype) -> np.ndarray:
    """Place values parsed from the non-missing cells back at their row positions."""
    row = np.full(n_rows, np.nan if dtype == float else np.datetime64("NaT"), dtype=dtype)
    row[~missing] = parsed
    return row


def _bool_series(n_rows: int, missing: np.ndarray, parsed) -> pd.Series:
    row = pd.Series(pd.array([pd.NA] * n_rows, dtype="boolean"))
    if (~missing).any():
        row[~missing] = parsed
    return row


# ======================================================================================
# Public entry point
# ======================================================================================


def analyze_column(
    series: pd.Series,
    name: object = None,
    config: ProfilingConfig = DEFAULT_CONFIG,
    override: ColumnType | str | None = None,
) -> ColumnAnalysis:
    """Detect the type of a column (or apply the owner's override) and parse its values."""
    series = series.reset_index(drop=True)
    name = str(series.name if name is None else name)
    forced = ColumnType(override) if override is not None else None
    kind = _native_kind(series)

    if kind == "numeric" and (forced is None or forced in NUMERIC_TYPES):
        return _analyze_native_numeric(series, name, config, forced)
    if kind == "datetime" and (forced is None or forced == ColumnType.DATETIME):
        return _analyze_native_datetime(series, name)
    return _analyze_strings(series, name, config, forced)


# ======================================================================================
# Columns with a native dtype
# ======================================================================================


def _analyze_native_numeric(series, name, config, forced) -> ColumnAnalysis:
    values = pd.to_numeric(series, errors="coerce").astype("float64").to_numpy()
    missing = np.isnan(values)
    n_rows = len(series)

    if forced is None:
        ctype, reason, details = _decide_numeric(values, n_rows, name, config, check_boolean=True)
        detection = TypeDetection(ctype, 1.0, reason, {"numeric": 1.0}, details)
    else:
        detection = TypeDetection(forced, 1.0, "type chosen by the owner", {}, {}, overridden=True)

    return _finish_numeric(n_rows, name, detection, values, missing, np.zeros(n_rows, dtype=bool))


def _analyze_native_datetime(series, name) -> ColumnAnalysis:
    values = series
    if getattr(values.dtype, "tz", None) is not None:
        values = values.dt.tz_convert(None)
    missing = values.isna().to_numpy(dtype=bool)
    detection = TypeDetection(ColumnType.DATETIME, 1.0, "date and time column", {"datetime": 1.0},
                              {"format": "native datetime"})
    return ColumnAnalysis(name, len(series), detection, values.reset_index(drop=True), missing,
                          np.zeros(len(series), dtype=bool))


def _finish_numeric(n_rows, name, detection, values, missing, invalid, blank_count=0) -> ColumnAnalysis:
    """Build the analysis for a numeric-like type, honouring the type's own validity rules."""
    ctype = detection.type
    if ctype == ColumnType.BOOLEAN:
        flags = np.where(np.isnan(values), pd.NA, values == 1.0)
        typed = pd.Series(pd.array(flags, dtype="boolean"))
        return ColumnAnalysis(name, n_rows, detection, typed, missing, invalid, blank_count)

    values = values.copy()
    present = ~np.isnan(values)
    if ctype == ColumnType.INTEGER:
        invalid = invalid | (present & ~(np.isfinite(values) & (values == np.round(values))))
    elif ctype == ColumnType.LATITUDE:
        invalid = invalid | (present & (np.abs(values) > 90))
    elif ctype == ColumnType.LONGITUDE:
        invalid = invalid | (present & (np.abs(values) > 180))
    values[invalid] = np.nan
    return ColumnAnalysis(name, n_rows, detection, pd.Series(values), missing, invalid, blank_count)


# ======================================================================================
# Columns of text
# ======================================================================================


def _analyze_strings(series, name, config, forced) -> ColumnAnalysis:
    cs = clean_strings(series, config)
    n_rows = len(series)
    tokens = cs.clean[~cs.missing].reset_index(drop=True)

    if forced is not None:
        return _analyze_forced(name, n_rows, cs, tokens, config, forced)

    if len(tokens) == 0:
        detection = TypeDetection(ColumnType.TEXT, 1.0, "the column has no values", {},
                                  {"all_missing": True})
        return _text_like(name, n_rows, cs, detection)

    n_tokens = len(tokens)
    full_sample = n_tokens <= config.detection_sample_size
    sample = tokens if full_sample else tokens.sample(config.detection_sample_size,
                                                      random_state=config.sample_seed)
    threshold = config.match_threshold
    shares: dict[str, float] = {}

    # 1. Boolean ------------------------------------------------------------------
    boolean = parse_boolean(sample)
    shares["boolean"] = boolean.share
    if boolean.share >= threshold:
        pair = (boolean.true_token, boolean.false_token)
        full = boolean if full_sample else parse_boolean(tokens, pair)
        detection = TypeDetection(
            ColumnType.BOOLEAN, full.share, f"values are {pair[0]} / {pair[1]}", shares,
            {"true_value": pair[0], "false_value": pair[1]})
        typed = _bool_series(n_rows, cs.missing, full.values)
        invalid = np.zeros(n_rows, dtype=bool)
        invalid[~cs.missing] = full.values.isna()
        return ColumnAnalysis(name, n_rows, detection, typed, cs.missing, invalid, cs.blank_count)

    # 2. Numbers ------------------------------------------------------------------
    codes = leading_zero_codes(sample, config.leading_zero_share)
    if codes:
        shares["numeric"] = 0.0
    else:
        numbers = parse_numeric(sample)
        shares["numeric"] = numbers.share
        if numbers.share >= threshold:
            full = numbers if full_sample else parse_numeric(tokens, numbers.locale)
            row_values = _as_row_values(n_rows, cs.missing, full.values, float)
            ctype, reason, details = _decide_numeric(row_values, n_rows, name, config, check_boolean=False)
            details = {**details, "decimal_separator": "," if full.locale == "comma" else ".",
                       "thousands_separator": full.thousands_separator}
            invalid = ~cs.missing & np.isnan(row_values)
            detection = TypeDetection(ctype, full.share, reason, shares, details)
            return _finish_numeric(n_rows, name, detection, row_values, cs.missing, invalid, cs.blank_count)

    # 3. Dates --------------------------------------------------------------------
    dates = parse_datetime(sample)
    shares["datetime"] = dates.share
    if dates.share >= threshold:
        full = dates if full_sample else parse_datetime(tokens, dates.family)
        row_values = _as_row_values(n_rows, cs.missing, full.values, "datetime64[ns]")
        detection = TypeDetection(
            ColumnType.DATETIME, full.share, f"dates written as {full.format}", shares,
            {"format": full.format, "has_time": full.has_time})
        invalid = ~cs.missing & np.isnat(row_values)
        return ColumnAnalysis(name, n_rows, detection, pd.Series(row_values), cs.missing, invalid,
                              cs.blank_count)

    # 4-7. Text-like types --------------------------------------------------------
    unique_every_row = n_tokens == n_rows and int(tokens.nunique()) == n_rows
    if unique_every_row and name_tokens(name) & config.identifier_name_tokens:
        detection = TypeDetection(ColumnType.IDENTIFIER, 1.0,
                                  "unique in every row and named like an identifier", shares, {})
    else:
        ctype, reason, details = _text_decision(tokens, n_rows, config)
        detection = TypeDetection(ctype, 1.0, reason, shares, details)
    return _text_like(name, n_rows, cs, detection)


def _text_like(name, n_rows, cs: CleanStrings, detection) -> ColumnAnalysis:
    return ColumnAnalysis(name, n_rows, detection, cs.raw.reset_index(drop=True), cs.missing,
                          np.zeros(n_rows, dtype=bool), cs.blank_count)


def _analyze_forced(name, n_rows, cs: CleanStrings, tokens, config, forced: ColumnType) -> ColumnAnalysis:
    """Apply the type chosen by the owner; values that do not fit become 'invalid'."""
    detection = TypeDetection(forced, 1.0, "type chosen by the owner", {}, {}, overridden=True)
    invalid = np.zeros(n_rows, dtype=bool)

    if forced in NUMERIC_TYPES:
        numbers = parse_numeric(tokens)
        detection.details = {"decimal_separator": "," if numbers.locale == "comma" else ".",
                             "thousands_separator": numbers.thousands_separator}
        row_values = _as_row_values(n_rows, cs.missing, numbers.values, float)
        invalid = ~cs.missing & np.isnan(row_values)
        return _finish_numeric(n_rows, name, detection, row_values, cs.missing, invalid, cs.blank_count)

    if forced == ColumnType.BOOLEAN:
        parsed = parse_boolean(tokens)
        detection.details = {"true_value": parsed.true_token, "false_value": parsed.false_token}
        invalid[~cs.missing] = parsed.values.isna()
        return ColumnAnalysis(name, n_rows, detection, _bool_series(n_rows, cs.missing, parsed.values),
                              cs.missing, invalid, cs.blank_count)

    if forced == ColumnType.DATETIME:
        parsed = parse_datetime(tokens)
        detection.details = {"format": parsed.format, "has_time": parsed.has_time}
        row_values = _as_row_values(n_rows, cs.missing, parsed.values, "datetime64[ns]")
        invalid = ~cs.missing & np.isnat(row_values)
        return ColumnAnalysis(name, n_rows, detection, pd.Series(row_values), cs.missing, invalid,
                              cs.blank_count)

    return _text_like(name, n_rows, cs, detection)
