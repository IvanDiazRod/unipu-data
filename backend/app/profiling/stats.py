"""Summary statistics (F15, SRS 6.4).

Definitions (Appendix B of the project plan; they are exactly what pandas computes, so results
can be validated against pandas / SciPy):

* standard deviation: sample standard deviation, ddof = 1
* quartiles: linear interpolation (pandas ``quantile`` default); IQR = Q3 - Q1
* skewness: ``Series.skew()``  (adjusted Fisher-Pearson, equal to ``scipy.stats.skew(bias=False)``)
* kurtosis: ``Series.kurt()``  (excess kurtosis, bias-corrected, equal to
  ``scipy.stats.kurtosis(fisher=True, bias=False)``)
* missing values are excluded; undefined statistics (e.g. the standard deviation of one value) are
  ``None``.

Statistics are computed on the *valid* values of a column: cells that are missing (null, blank)
or invalid for the chosen type (for example the word 'n/a' in a numeric column) are left out and
reported separately.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ._serialize import to_jsonable
from .config import DEFAULT_CONFIG, NUMERIC_TYPES, ColumnType, ProfilingConfig
from .detection import ColumnAnalysis

_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"]
_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _pct(part: float, whole: float) -> float:
    return float(part) / float(whole) * 100.0 if whole else 0.0


def _ranked_counts(values: pd.Series) -> pd.DataFrame:
    """Value counts ordered by count (descending), then by value (ascending): deterministic ties."""
    counts = values.value_counts()
    frame = counts.rename_axis("value").reset_index(name="count")
    return frame.sort_values(["count", "value"], ascending=[False, True], kind="mergesort").reset_index(drop=True)


def _most_frequent(values: pd.Series, whole_numbers: bool = False) -> dict | None:
    if values.empty:
        return None
    top = _ranked_counts(values).iloc[0]
    value = top["value"]
    if whole_numbers and isinstance(value, (float, np.floating)) and np.isfinite(value):
        value = int(value)
    return {"value": to_jsonable(value), "count": int(top["count"]), "pct": _pct(top["count"], len(values))}


# ======================================================================================
# Per-type statistics
# ======================================================================================


def _numeric_stats(values: pd.Series, integer: bool) -> dict:
    x = values.dropna().astype("float64")
    zeros = int((x == 0).sum())
    negatives = int((x < 0).sum())
    if x.empty:
        return {key: None for key in ("mean", "median", "std", "min", "max", "q1", "q3", "iqr",
                                      "skewness", "kurtosis")} | {"zeros_count": 0, "negatives_count": 0}

    # Columns with infinite values give undefined (None) statistics; do not warn about it.
    with np.errstate(invalid="ignore", over="ignore", divide="ignore"):
        q1, q3 = x.quantile(0.25), x.quantile(0.75)
        low, high = x.min(), x.max()
        if integer and np.isfinite(low) and np.isfinite(high):
            low, high = int(low), int(high)
        return {
            "mean": x.mean(),
            "median": x.median(),
            "std": x.std(),
            "min": low,
            "max": high,
            "q1": q1,
            "q3": q3,
            "iqr": q3 - q1,
            "skewness": x.skew(),
            "kurtosis": x.kurt(),
            "zeros_count": zeros,
            "negatives_count": negatives,
        }


def _frequency_stats(values: pd.Series, top_n: int) -> dict:
    """Frequency and percentage of the top N values, plus an 'other' bucket for the rest."""
    total = len(values)
    if total == 0:
        return {"top_values": [], "other": {"count": 0, "pct": 0.0, "unique_values": 0}}
    ranked = _ranked_counts(values)
    top = ranked.head(top_n)
    other_count = int(total - top["count"].sum())
    return {
        "top_values": [
            {"value": to_jsonable(row["value"]), "count": int(row["count"]), "pct": _pct(row["count"], total)}
            for _, row in top.iterrows()
        ],
        "other": {"count": other_count, "pct": _pct(other_count, total),
                  "unique_values": int(len(ranked) - len(top))},
    }


def _text_stats(values: pd.Series, blank_count: int) -> dict:
    lengths = values.dropna().str.len()
    if lengths.empty:
        return {"length_min": None, "length_mean": None, "length_max": None,
                "empty_string_count": blank_count}
    return {"length_min": int(lengths.min()), "length_mean": float(lengths.mean()),
            "length_max": int(lengths.max()), "empty_string_count": blank_count}


def _mode_of(part: pd.Series, names: list[str] | None, offset: int = 0) -> dict | None:
    if part.empty:
        return None
    ranked = _ranked_counts(part)
    top = ranked.iloc[0]
    value = int(top["value"])
    label = names[value - offset] if names is not None else value
    return {"value": value, "label": label, "count": int(top["count"])}


def _datetime_stats(values: pd.Series) -> dict:
    valid = values.dropna()
    if valid.empty:
        return {"min": None, "max": None, "range_days": None, "most_common_year": None,
                "most_common_month": None, "most_common_weekday": None}
    low, high = valid.min(), valid.max()
    return {
        "min": low,
        "max": high,
        "range_days": (high - low).total_seconds() / 86400.0,
        "most_common_year": _mode_of(valid.dt.year, None),
        "most_common_month": _mode_of(valid.dt.month, _MONTHS, offset=1),
        "most_common_weekday": _mode_of(valid.dt.dayofweek, _WEEKDAYS),
    }


# ======================================================================================
# Public API
# ======================================================================================


def column_stats(analysis: ColumnAnalysis, config: ProfilingConfig = DEFAULT_CONFIG) -> dict:
    """All statistics of one column: common ones plus those of its type (SRS 6.4)."""
    ctype = analysis.detection.type
    values = analysis.values
    valid = values.dropna()

    missing_count = int(analysis.missing.sum())
    invalid_count = int(analysis.invalid.sum())
    whole = ctype == ColumnType.INTEGER or (
        ctype == ColumnType.IDENTIFIER and analysis.detection.details.get("numeric", False))
    stats: dict = {
        "count": analysis.n_rows - missing_count,
        "missing_count": missing_count,
        "missing_pct": _pct(missing_count, analysis.n_rows),
        "unique_count": int(valid.nunique()),
        "most_frequent": _most_frequent(valid, whole_numbers=whole),
    }
    if invalid_count:
        stats["invalid_count"] = invalid_count
        stats["invalid_pct"] = _pct(invalid_count, analysis.n_rows)

    if ctype in NUMERIC_TYPES:
        stats.update(_numeric_stats(values, integer=ctype == ColumnType.INTEGER))
    elif ctype == ColumnType.BOOLEAN:
        stats.update(_frequency_stats(valid, config.top_values))
        stats["true_count"] = int(valid.sum()) if len(valid) else 0
        stats["true_pct"] = _pct(stats["true_count"], len(valid))
    elif ctype == ColumnType.CATEGORICAL:
        stats.update(_frequency_stats(valid, config.top_values))
    elif ctype == ColumnType.TEXT:
        stats.update(_text_stats(values, analysis.blank_count))
    elif ctype == ColumnType.DATETIME:
        stats.update(_datetime_stats(values))
    # Identifier: only the common statistics (SRS 6.5: no chart either).

    return to_jsonable(stats)


def table_stats(df: pd.DataFrame, analyses: list[ColumnAnalysis]) -> dict:
    """Whole-table statistics: rows, columns, memory, duplicate rows, share of missing cells."""
    rows, columns = df.shape
    cells = rows * columns
    try:
        duplicate_rows = int(df.duplicated().sum()) if rows and columns else 0
    except TypeError:                      # unhashable cells (lists or dicts from JSON)
        duplicate_rows = int(df.astype(str).duplicated().sum())
    missing_cells = sum(int(a.missing.sum()) for a in analyses)
    return to_jsonable({
        "row_count": rows,
        "column_count": columns,
        "memory_bytes": int(df.memory_usage(deep=True, index=False).sum()),
        "duplicate_rows": duplicate_rows,
        "missing_cells_pct": _pct(missing_cells, cells),
    })
