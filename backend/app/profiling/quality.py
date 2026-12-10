"""Data quality report (F18, SRS 6.7).

A score from 0 to 100 and a list of warnings, each with the affected column and a count (FR-18.1).
The score starts at 100 and loses points per warning according to the weights table in the
configuration (FR-18.2, `ProfilingConfig.quality_weights`); each warning code has a maximum, so a
table with fifty constant columns cannot lose more than that code's cap.

Warnings, in this order (SRS FR-18.1):

=================  =========================================================================
missing_values     a column with MORE than 20 % missing cells (null or blank)
duplicate_rows     rows that repeat an earlier row (table level)
constant_column    two or more values, all equal
mixed_types        more than 5 % of the values do not match the column's type: either a typed column
                   whose type was chosen by the owner, or a text column in which at least half of the
                   values are numbers (or dates) but fewer than 95 % are
outliers           values beyond 3 x IQR from the quartiles (Integer / Float; not checked when the
                   IQR is 0 or there are fewer than 4 values)
high_cardinality   a categorical column with many distinct short values (the case that is neither
                   a few categories nor free text)
whitespace         values with leading or trailing spaces
possible_id        a different value in every row, but not detected as an identifier (information
                   only, no penalty by default)
=================  =========================================================================
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ._serialize import to_jsonable
from .config import DEFAULT_CONFIG, ColumnType, ProfilingConfig
from .detection import ColumnAnalysis

CODES = ("missing_values", "duplicate_rows", "constant_column", "mixed_types", "outliers",
         "high_cardinality", "whitespace", "possible_id")
INFORMATIVE = frozenset({"possible_id"})

_TYPED = {ColumnType.INTEGER, ColumnType.FLOAT, ColumnType.LATITUDE, ColumnType.LONGITUDE,
          ColumnType.DATETIME, ColumnType.BOOLEAN}
_TEXTUAL = {ColumnType.TEXT, ColumnType.CATEGORICAL}


def _pct(part: float, whole: float) -> float:
    return float(part) / float(whole) * 100.0 if whole else 0.0


def _warning(code: str, message: str, *, column: str | None = None, position: int | None = None,
             count: int, pct: float | None = None, details: dict | None = None) -> dict:
    return {"code": code, "severity": "info" if code in INFORMATIVE else "warning", "column": column,
            "position": position, "count": int(count), "pct": pct, "message": message,
            "details": details or {}}


# ======================================================================================
# One check per warning
# ======================================================================================


def _missing(a: ColumnAnalysis, stats: dict, config: ProfilingConfig) -> dict | None:
    pct = stats["missing_pct"]
    if pct > config.quality_missing_pct:
        return {"count": stats["missing_count"], "pct": pct,
                "message": f"Column '{a.name}' has {pct:.1f}% missing values "
                           f"({stats['missing_count']} of {a.n_rows} rows)"}
    return None


def _constant(a: ColumnAnalysis, stats: dict, config: ProfilingConfig) -> dict | None:
    valid = a.values.dropna()
    if len(valid) >= 2 and valid.nunique() == 1:
        return {"count": len(valid), "pct": _pct(len(valid), a.n_rows),
                "message": f"Column '{a.name}' has the same value in all {len(valid)} non-missing rows"}
    return None


def _mixed(a: ColumnAnalysis, stats: dict, config: ProfilingConfig) -> dict | None:
    count = stats["count"]
    if count == 0:
        return None
    ctype = a.detection.type

    if ctype in _TYPED:
        invalid = stats.get("invalid_count", 0)
        if _pct(invalid, count) > config.quality_mixed_nonmatching_pct:
            return {"count": invalid, "pct": _pct(invalid, count),
                    "message": f"Column '{a.name}' is {ctype.value}, but {invalid} values "
                               f"({_pct(invalid, count):.1f}%) do not fit that type",
                    "details": {"type": ctype.value}}
        return None

    if ctype in _TEXTUAL and not a.detection.overridden:
        shares = {k: a.detection.shares.get(k, 0.0) for k in ("numeric", "datetime")}
        kind, share = max(shares.items(), key=lambda item: item[1])
        non_matching_pct = (1.0 - share) * 100.0
        if share >= config.quality_mixed_min_share and non_matching_pct > config.quality_mixed_nonmatching_pct:
            non_matching = int(round((1.0 - share) * count))
            label = "numbers" if kind == "numeric" else "dates"
            return {"count": non_matching, "pct": non_matching_pct,
                    "message": f"Column '{a.name}' mixes {label} ({share * 100:.1f}% of values) with other text",
                    "details": {"dominant": kind, "share": share,
                                "approximate": count > DEFAULT_CONFIG.detection_sample_size}}
    return None


def _outliers(a: ColumnAnalysis, stats: dict, config: ProfilingConfig) -> dict | None:
    if a.detection.type not in (ColumnType.INTEGER, ColumnType.FLOAT):
        return None
    q1, q3, iqr = stats.get("q1"), stats.get("q3"), stats.get("iqr")
    if iqr is None or iqr <= 0:
        return None
    x = a.values.dropna().to_numpy(dtype="float64")
    x = x[np.isfinite(x)]
    if x.size < config.quality_outlier_min_values:
        return None
    low = q1 - config.quality_outlier_iqr * iqr
    high = q3 + config.quality_outlier_iqr * iqr
    count = int(((x < low) | (x > high)).sum())
    if count:
        return {"count": count, "pct": _pct(count, x.size),
                "message": f"Column '{a.name}' has {count} values more than "
                           f"{config.quality_outlier_iqr:g} x IQR beyond the quartiles",
                "details": {"lower_limit": low, "upper_limit": high}}
    return None


def _high_cardinality(a: ColumnAnalysis, stats: dict, config: ProfilingConfig) -> dict | None:
    if a.detection.type == ColumnType.CATEGORICAL and a.detection.details.get("high_cardinality"):
        unique = stats["unique_count"]
        return {"count": unique, "pct": _pct(unique, stats["count"]),
                "message": f"Column '{a.name}' is categorical with {unique} distinct values"}
    return None


def _whitespace(raw: pd.Series, a: ColumnAnalysis) -> dict | None:
    if not (pd.api.types.is_object_dtype(raw.dtype) or pd.api.types.is_string_dtype(raw.dtype)
            or isinstance(raw.dtype, pd.CategoricalDtype)):
        return None
    text = raw.astype(object).astype("string") if isinstance(raw.dtype, pd.CategoricalDtype) else raw.astype("string")
    stripped = text.str.strip()
    padded = ((text != stripped) & (stripped != "")).fillna(False)
    count = int(padded.sum())
    if count:
        return {"count": count, "pct": _pct(count, int(text.notna().sum())),
                "message": f"Column '{a.name}' has {count} values with leading or trailing spaces"}
    return None


def _possible_id(a: ColumnAnalysis, stats: dict, config: ProfilingConfig) -> dict | None:
    if a.detection.type not in (ColumnType.INTEGER, ColumnType.TEXT, ColumnType.CATEGORICAL):
        return None
    if a.n_rows < config.quality_possible_id_min_rows:
        return None
    if stats["count"] == a.n_rows and stats["unique_count"] == a.n_rows:
        return {"count": a.n_rows, "pct": 100.0,
                "message": f"Column '{a.name}' has a different value in every row and may be an identifier"}
    return None


# ======================================================================================
# Public API
# ======================================================================================


def quality_report(
    df: pd.DataFrame,
    analyses: list[ColumnAnalysis],
    stats: list[dict],
    table: dict,
    config: ProfilingConfig = DEFAULT_CONFIG,
) -> dict:
    """Quality score and warnings of a table, as a JSON-safe dictionary."""
    warnings: list[dict] = []
    per_column = {
        "missing_values": _missing, "constant_column": _constant, "mixed_types": _mixed,
        "outliers": _outliers, "high_cardinality": _high_cardinality, "possible_id": _possible_id,
    }

    def add_column_warnings(code: str) -> None:
        for position, (analysis, column_stats) in enumerate(zip(analyses, stats)):
            if code == "whitespace":
                found = _whitespace(df.iloc[:, position], analysis)
            else:
                found = per_column[code](analysis, column_stats, config)
            if found:
                warnings.append(_warning(code, found["message"], column=analysis.name, position=position,
                                         count=found["count"], pct=found.get("pct"),
                                         details=found.get("details")))

    for code in CODES:
        if code == "duplicate_rows":
            duplicates = table.get("duplicate_rows", 0)
            if duplicates:
                pct = _pct(duplicates, table["row_count"])
                warnings.append(_warning(code, f"{duplicates} duplicate rows ({pct:.1f}% of the rows)",
                                         count=duplicates, pct=pct))
        else:
            add_column_warnings(code)

    penalties: dict[str, dict] = {}
    for code in CODES:
        occurrences = sum(1 for w in warnings if w["code"] == code)
        if not occurrences:
            continue
        points, maximum = config.weight(code)
        penalties[code] = {"warnings": occurrences, "points": min(points * occurrences, maximum)}

    score = max(0.0, 100.0 - sum(p["points"] for p in penalties.values()))
    return to_jsonable({
        "score": score,
        "warnings": warnings,
        "penalties": penalties,
        "summary": {"warnings": sum(1 for w in warnings if w["severity"] == "warning"),
                    "informative": sum(1 for w in warnings if w["severity"] == "info"),
                    "columns_with_warnings": len({w["position"] for w in warnings if w["position"] is not None})},
    })
