"""Settings and shared enums of the profiling core (SRS section 6).

Every threshold named in the SRS lives here, so it can be changed in one place
(and, later, read from the application settings).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ColumnType(StrEnum):
    """The column types of SRS 6.3."""

    BOOLEAN = "boolean"
    INTEGER = "integer"
    FLOAT = "float"
    DATETIME = "datetime"
    CATEGORICAL = "categorical"
    TEXT = "text"
    IDENTIFIER = "identifier"
    LATITUDE = "latitude"
    LONGITUDE = "longitude"


NUMERIC_TYPES = frozenset(
    {ColumnType.INTEGER, ColumnType.FLOAT, ColumnType.LATITUDE, ColumnType.LONGITUDE}
)
TEXTUAL_TYPES = frozenset({ColumnType.TEXT, ColumnType.CATEGORICAL, ColumnType.IDENTIFIER})


@dataclass(frozen=True)
class ProfilingConfig:
    # --- Type detection (SRS 6.3) -------------------------------------------------
    match_threshold: float = 0.95            # share of values that must match a type
    categorical_max_unique: int = 50         # Categorical: at most this many unique values ...
    categorical_max_unique_ratio: float = 0.05  # ... or unique values <= 5 % of the rows
    text_min_avg_length: float = 30.0        # Text: average length >= 30 ...
    text_min_unique_ratio: float = 0.5       # ... or more than 50 % unique values
    leading_zero_share: float = 0.05         # more than 5 % codes like "01234" -> not an integer
    detection_sample_size: int = 100_000     # detect the type on at most this many values

    # --- Names that hint at a type (matched on whole words) -----------------------
    identifier_name_tokens: frozenset[str] = frozenset({"id", "key", "code", "uuid", "guid"})
    latitude_name_tokens: frozenset[str] = frozenset({"lat", "latitude"})
    longitude_name_tokens: frozenset[str] = frozenset({"lon", "lng", "longitude"})

    # --- Missing values -----------------------------------------------------------
    # Null and blank cells are always missing. Add lower-case tokens here (for example
    # {"n/a", "null"}) to treat them as missing too. "NA" is NOT included by default
    # because it is a legitimate value (the country code of Namibia).
    missing_tokens: frozenset[str] = frozenset()

    # --- Statistics (SRS 6.4) -----------------------------------------------------
    top_values: int = 20                     # categorical / boolean: top N values plus "other"
    sample_seed: int = 0                     # seed used whenever a sample is drawn

    # --- Automatic charts (SRS 6.5) ---------------------------------------------------
    max_histogram_bins: int = 50             # Freedman-Diaconis bins, at most this many
    max_boxplot_outliers: int = 200          # outliers stored per box plot (evenly spread, extremes kept)
    boxplot_whisker_iqr: float = 1.5         # whiskers reach the last value within 1.5 x IQR of the box
    timeline_day_max_days: int = 120         # date range up to this many days: counts per day
    timeline_week_max_days: int = 730        # up to this many days: per week; beyond it: per month
    chart_label_max_length: int = 120        # longer category labels are cut in the chart data

    # --- Correlation matrix (SRS 6.6) --------------------------------------------------
    correlation_min_columns: int = 2         # computed for tables with 2 ...
    correlation_max_columns: int = 50        # ... to 50 numeric columns
    strong_correlation: float = 0.8          # |r| >= 0.8 goes to the "strong correlations" list
    correlation_max_rows: int = 500_000      # more rows: a deterministic sample is used
    # Spearman with missing values ranks every pair of columns separately, so its cost grows with the
    # rows: with missing cells it uses at most this many rows (Pearson is not affected).
    correlation_spearman_nan_max_rows: int = 50_000

    # --- Data quality report (SRS 6.7) ---------------------------------------------------
    quality_missing_pct: float = 20.0        # a column with MORE than this % missing is flagged
    quality_mixed_nonmatching_pct: float = 5.0   # mixed types: more than 5 % of values do not match
    quality_mixed_min_share: float = 0.5     # ... and at least this share does match one type
    quality_outlier_iqr: float = 3.0         # outliers: beyond 3 x IQR from the quartiles
    quality_outlier_min_values: int = 4      # fewer valid values: no outlier check
    quality_possible_id_min_rows: int = 5    # smaller tables: no "possible ID" hint
    # (code, points per warning, maximum points for that code). Appendix C of the project plan:
    # the score starts at 100 and never goes below 0. "possible_id" is informative only.
    quality_weights: tuple[tuple[str, float, float], ...] = (
        ("duplicate_rows", 10.0, 10.0),
        ("constant_column", 3.0, 15.0),
        ("missing_values", 4.0, 20.0),
        ("mixed_types", 5.0, 15.0),
        ("outliers", 2.0, 10.0),
        ("high_cardinality", 1.0, 5.0),
        ("whitespace", 1.0, 5.0),
        ("possible_id", 0.0, 0.0),
    )

    def weight(self, code: str) -> tuple[float, float]:
        """(points per warning, maximum points) of a warning code."""
        for name, points, maximum in self.quality_weights:
            if name == code:
                return points, maximum
        return 0.0, 0.0


DEFAULT_CONFIG = ProfilingConfig()
