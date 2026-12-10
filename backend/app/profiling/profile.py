"""Profile a whole table: types, statistics, charts, correlation and data quality (F14-F18)."""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from ._serialize import to_jsonable
from .charts import chart_data
from .config import DEFAULT_CONFIG, ColumnType, ProfilingConfig
from .correlation import correlation_report
from .detection import ColumnAnalysis, TypeDetection, analyze_column
from .quality import quality_report
from .stats import column_stats, table_stats


@dataclass
class ColumnProfile:
    position: int
    name: str
    detection: TypeDetection
    stats: dict
    charts: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"position": self.position, "name": self.name,
                "detected_type": self.detection.type.value, "detection": self.detection.to_dict(),
                "stats": self.stats}


@dataclass
class TableProfile:
    table: dict
    columns: list[ColumnProfile]
    correlation: dict | None = None     # F17; None when switched off
    quality: dict | None = None         # F18; None when switched off

    def to_dict(self) -> dict:
        """JSON-safe types and statistics of the table and of every column."""
        return to_jsonable({"table": self.table, "columns": [c.to_dict() for c in self.columns]})

    def charts_dict(self) -> dict:
        """JSON-safe chart data of every column, ready to be stored as `charts_json` (FR-16.2)."""
        return to_jsonable({"columns": [
            {"position": c.position, "name": c.name, "detected_type": c.detection.type.value, "charts": c.charts}
            for c in self.columns
        ]})

    def correlation_dict(self) -> dict | None:
        return to_jsonable(self.correlation)

    def quality_dict(self) -> dict | None:
        return to_jsonable(self.quality)

    @property
    def quality_score(self) -> float | None:
        return None if self.quality is None else self.quality["score"]

    def to_profile_row(self) -> dict:
        """The three pieces stored in the `Profile` row (SRS 10): stats_json, charts_json, quality_score.

        `stats_json` holds the table and column statistics plus the correlation matrix and the quality
        report, which is what `GET /tables/{id}/profile` returns together with the chart data.
        """
        stats_json = self.to_dict()
        stats_json["correlation"] = self.correlation_dict()
        stats_json["quality"] = self.quality_dict()
        return {"stats_json": stats_json, "charts_json": self.charts_dict(), "quality_score": self.quality_score}

    def column(self, name: str) -> ColumnProfile:
        return next(c for c in self.columns if c.name == name)


def profile_column(
    series: pd.Series,
    name: object = None,
    override: ColumnType | str | None = None,
    config: ProfilingConfig = DEFAULT_CONFIG,
    charts: bool = True,
) -> ColumnProfile:
    analysis = analyze_column(series, name, config, override)
    stats = column_stats(analysis, config)
    return ColumnProfile(0, analysis.name, analysis.detection, stats,
                         chart_data(analysis, stats, config) if charts else [])


def profile_table(
    df: pd.DataFrame,
    overrides: dict[str, ColumnType | str] | None = None,
    config: ProfilingConfig = DEFAULT_CONFIG,
    charts: bool = True,
    correlation: bool = True,
    quality: bool = True,
) -> TableProfile:
    """Detect the type of every column and compute its statistics, charts, correlations and quality.

    `overrides` maps a column name to the type chosen by the owner (the data dictionary, F11).
    Columns are read by position, so repeated column names are handled too. Charts (SRS 6.5), the
    correlation matrix (F17) and the quality report (F18) can each be switched off.
    """
    overrides = overrides or {}
    analyses: list[ColumnAnalysis] = []
    columns: list[ColumnProfile] = []

    for position in range(df.shape[1]):
        name = str(df.columns[position])
        analysis = analyze_column(df.iloc[:, position], name, config, overrides.get(name))
        analyses.append(analysis)
        stats = column_stats(analysis, config)
        columns.append(ColumnProfile(position, name, analysis.detection, stats,
                                     chart_data(analysis, stats, config) if charts else []))

    table = table_stats(df, analyses)
    return TableProfile(
        table=table,
        columns=columns,
        correlation=correlation_report(analyses, config) if correlation else None,
        quality=quality_report(df, analyses, [c.stats for c in columns], table, config) if quality else None,
    )
