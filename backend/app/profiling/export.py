"""Downloadable summary table (FR-15.1) and number formatting (FR-15.2)."""
from __future__ import annotations

import csv
import io

import pandas as pd

from .profile import TableProfile

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

COLUMNS = [
    "column", "position", "type", "count", "missing_count", "missing_pct", "unique_count",
    "most_frequent", "most_frequent_count", "mean", "median", "std", "min", "max", "q1", "q3", "iqr",
    "skewness", "kurtosis", "zeros_count", "negatives_count", "length_min", "length_mean",
    "length_max", "empty_string_count", "true_count", "range_days", "invalid_count",
]


def round_significant(value, digits: int = 4):
    """Round a number to `digits` significant digits (FR-15.2); other values pass through."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if isinstance(value, int):
        return value if abs(value) < 10 ** digits else float(f"{value:.{digits}g}")
    return float(f"{value:.{digits}g}")


def sanitize_csv_cell(value):
    """Neutralise spreadsheet formula injection: text starting with = + - @ gets a leading quote.

    Only strings are changed; real numbers (negative ones included) are written as they are.
    """
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def summary_frame(profile: TableProfile, significant_digits: int | None = 4) -> pd.DataFrame:
    """One row per column with its main statistics."""
    rows = []
    for column in profile.to_dict()["columns"]:
        stats = column["stats"]
        most_frequent = stats.get("most_frequent") or {}
        row = {
            "column": column["name"], "position": column["position"], "type": column["detected_type"],
            "most_frequent": most_frequent.get("value"), "most_frequent_count": most_frequent.get("count"),
        }
        for key in COLUMNS:
            if key in stats and key not in row:
                row[key] = stats[key]
        if "min" in stats and isinstance(stats["min"], str):      # dates: keep as text
            row["min"], row["max"] = stats["min"], stats["max"]
        rows.append(row)

    frame = pd.DataFrame(rows, dtype=object).reindex(columns=COLUMNS).astype(object)
    if significant_digits:
        frame = frame.map(lambda v: round_significant(v, significant_digits))
    return frame


def summary_csv(profile: TableProfile, significant_digits: int | None = None) -> str:
    """The summary table as CSV text. By default raw values; pass 4 for 4 significant digits."""
    frame = summary_frame(profile, significant_digits)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS)
    for record in frame.itertuples(index=False):
        writer.writerow(["" if pd.isna(v) else sanitize_csv_cell(v) for v in record])
    return buffer.getvalue()
