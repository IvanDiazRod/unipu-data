"""Automatic chart data (F16, SRS 6.5).

The worker precomputes the data of every chart (FR-16.2) and stores it as JSON, so the browser never
loads the dataset. This module only produces *data*: a small, bounded, JSON-safe description of each
chart. The interface turns it into an ECharts option (tooltips, zoom and PNG/SVG export are the
front end's job, FR-16.1).

Which charts a column gets (SRS 6.5):

    ==========================  ===============================================================
    Integer, Float, Lat / Lon   histogram (Freedman-Diaconis, at most 50 bins) + box plot
    Categorical, Boolean        horizontal bar chart of the top 20 values (+ "other")
    Datetime                    line chart of record counts per day, week or month
    Text                        histogram of the text lengths
    Identifier                  no chart
    ==========================  ===============================================================

Every chart carries a ``table`` (columns + rows) with the same numbers, so the interface can offer
"view as a table" and a screen reader can read the data (NFR-12).

Chart schema (all numbers are raw, unrounded):

* ``histogram``  data: ``bins`` [{start, end, count}], ``bin_width``, ``rule``, ``n_values``,
  ``excluded_non_finite``. A bin is [start, end); the last one also contains its end.
* ``boxplot``    data: ``whisker_low``, ``q1``, ``median``, ``q3``, ``whisker_high``, ``mean``,
  ``outliers`` (at most ``max_boxplot_outliers``), ``outlier_count``, ``outliers_truncated``, ``n_values``.
* ``bar``        data: ``items`` [{label, count, pct, is_other}], ``total``, ``unique_values``.
* ``timeline``   data: ``granularity`` (day / week / month), ``points`` [{start, count}] without gaps
  (periods with no record have count 0), ``total``, ``range_days``.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from ._serialize import to_jsonable
from .config import DEFAULT_CONFIG, NUMERIC_TYPES, ColumnType, ProfilingConfig
from .detection import ColumnAnalysis
from .stats import column_stats


# ======================================================================================
# Histogram
# ======================================================================================


def histogram_edges(x: np.ndarray, integer: bool, max_bins: int) -> tuple[np.ndarray, float, str]:
    """Bin edges by the Freedman-Diaconis rule: width = 2 * IQR / n^(1/3), at most `max_bins` bins.

    * Integer data: the width is rounded up to a whole number and the bins are aligned to integers,
      so with width 1 each bin is exactly one value (no empty bins between whole numbers).
    * If the IQR is 0 (most values equal) the rule gives no width; Sturges' rule is used instead.
    * A single repeated value gives one bin of width 1 around it.
    """
    low, high = float(x.min()), float(x.max())
    if low == high:
        return np.array([low - 0.5, low + 0.5]), 1.0, "single value"

    q75, q25 = np.percentile(x, [75, 25])
    width = 2.0 * (q75 - q25) * x.size ** (-1.0 / 3.0)
    rule = "freedman-diaconis"
    if width <= 0:
        width = (high - low) / (math.ceil(math.log2(x.size)) + 1)
        rule = "sturges (the IQR is zero)"

    if integer:
        width = max(1.0, math.ceil(width))
        n_bins = int((high - low) // width) + 1
        if n_bins > max_bins:
            width = float(math.ceil((high - low + 1) / max_bins))
            n_bins = int((high - low) // width) + 1
        edges = low + width * np.arange(n_bins + 1)
        return edges, width, rule + " (whole numbers)"

    n_bins = max(1, math.ceil((high - low) / width))
    if n_bins > max_bins:
        n_bins = max_bins
        rule += f" (limited to {max_bins} bins)"
    edges = np.linspace(low, high, n_bins + 1)
    return edges, float(edges[1] - edges[0]), rule


def histogram_chart(values: pd.Series, *, integer: bool, title: str, x_label: str,
                    config: ProfilingConfig, chart_id: str = "histogram") -> dict | None:
    x = values.dropna().to_numpy(dtype="float64")
    finite = np.isfinite(x)
    excluded = int((~finite).sum())
    x = x[finite]
    if x.size == 0:
        return None

    edges, width, rule = histogram_edges(x, integer, config.max_histogram_bins)
    counts, _ = np.histogram(x, bins=edges)
    bins = [{"start": float(edges[i]), "end": float(edges[i + 1]), "count": int(counts[i])}
            for i in range(len(counts))]
    return {
        "id": chart_id, "kind": "histogram", "title": title,
        "x_label": x_label, "y_label": "Number of values",
        "data": {"bins": bins, "bin_width": width, "rule": rule, "n_values": int(x.size),
                 "excluded_non_finite": excluded},
        "table": {"columns": ["From", "To", "Count"],
                  "rows": [[b["start"], b["end"], b["count"]] for b in bins]},
    }


# ======================================================================================
# Box plot
# ======================================================================================


def boxplot_chart(values: pd.Series, *, title: str, x_label: str, config: ProfilingConfig) -> dict | None:
    x = values.dropna().to_numpy(dtype="float64")
    x = x[np.isfinite(x)]
    if x.size == 0:
        return None

    q1, median, q3 = np.percentile(x, [25, 50, 75])            # linear interpolation, as in the statistics
    iqr = q3 - q1
    low_fence = q1 - config.boxplot_whisker_iqr * iqr
    high_fence = q3 + config.boxplot_whisker_iqr * iqr
    inside = (x >= low_fence) & (x <= high_fence)
    whisker_low, whisker_high = float(x[inside].min()), float(x[inside].max())

    outliers = np.sort(x[~inside])
    count = int(outliers.size)
    truncated = count > config.max_boxplot_outliers
    if truncated:       # keep both extremes and spread the rest evenly: deterministic, no random sample
        picks = np.linspace(0, count - 1, config.max_boxplot_outliers).round().astype(int)
        outliers = outliers[picks]

    data = {
        "whisker_low": whisker_low, "q1": float(q1), "median": float(median), "q3": float(q3),
        "whisker_high": whisker_high, "mean": float(x.mean()),
        "outliers": [float(v) for v in outliers], "outlier_count": count,
        "outliers_truncated": truncated, "n_values": int(x.size),
    }
    rows = [["Lower whisker", whisker_low], ["Q1", float(q1)], ["Median", float(median)],
            ["Q3", float(q3)], ["Upper whisker", whisker_high], ["Mean", float(x.mean())],
            ["Outliers", count]]
    return {
        "id": "boxplot", "kind": "boxplot", "title": title, "x_label": x_label, "y_label": None,
        "data": data, "table": {"columns": ["Statistic", "Value"], "rows": rows},
    }


# ======================================================================================
# Bar chart (categorical and boolean)
# ======================================================================================


def _short(text: object, limit: int) -> str:
    text = str(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def bar_chart(stats: dict, *, title: str, x_label: str, config: ProfilingConfig) -> dict | None:
    top = stats.get("top_values") or []
    if not top:
        return None
    items = [{"label": _short(t["value"], config.chart_label_max_length), "count": t["count"],
              "pct": t["pct"], "is_other": False} for t in top]
    other = stats.get("other") or {}
    if other.get("count"):
        items.append({"label": f"Other ({other['unique_values']} values)", "count": other["count"],
                      "pct": other["pct"], "is_other": True})
    total = sum(i["count"] for i in items)
    return {
        "id": "bar", "kind": "bar", "title": title, "x_label": "Number of values", "y_label": x_label,
        "data": {"items": items, "total": total, "unique_values": len(top) + int(other.get("unique_values", 0))},
        "table": {"columns": ["Value", "Count", "Percent"],
                  "rows": [[i["label"], i["count"], i["pct"]] for i in items]},
    }


# ======================================================================================
# Timeline (datetime)
# ======================================================================================


def timeline_granularity(range_days: float, config: ProfilingConfig) -> str:
    if range_days <= config.timeline_day_max_days:
        return "day"
    if range_days <= config.timeline_week_max_days:
        return "week"
    return "month"


def timeline_chart(values: pd.Series, *, title: str, x_label: str, config: ProfilingConfig) -> dict | None:
    valid = values.dropna()
    if valid.empty:
        return None

    first, last = valid.min().normalize(), valid.max().normalize()
    range_days = float((last - first).days)
    granularity = timeline_granularity(range_days, config)

    if granularity == "day":
        buckets = valid.dt.normalize().value_counts().sort_index()
        full = pd.date_range(first, last, freq="D")
        counts = buckets.reindex(full, fill_value=0)
        starts = [d.date().isoformat() for d in counts.index]
    else:
        freq = "W" if granularity == "week" else "M"
        periods = valid.dt.to_period(freq)                      # weeks run Monday to Sunday
        full = pd.period_range(periods.min(), periods.max(), freq=freq)
        counts = periods.value_counts().reindex(full, fill_value=0)
        starts = [p.start_time.date().isoformat() for p in counts.index]

    points = [{"start": s, "count": int(c)} for s, c in zip(starts, counts.to_numpy())]
    label = {"day": "Day", "week": "Week starting", "month": "Month"}[granularity]
    return {
        "id": "timeline", "kind": "timeline", "title": title, "x_label": label, "y_label": "Number of records",
        "data": {"granularity": granularity, "points": points, "total": int(counts.sum()),
                 "range_days": range_days},
        "table": {"columns": [label, "Records"], "rows": [[p["start"], p["count"]] for p in points]},
    }


# ======================================================================================
# Public API
# ======================================================================================


def chart_data(
    analysis: ColumnAnalysis,
    stats: dict | None = None,
    config: ProfilingConfig = DEFAULT_CONFIG,
) -> list[dict]:
    """The automatic charts of one column (SRS 6.5), as JSON-safe dictionaries. May be empty."""
    ctype = analysis.detection.type
    name = analysis.name
    charts: list[dict | None] = []

    if ctype in NUMERIC_TYPES:
        integer = ctype == ColumnType.INTEGER
        charts.append(histogram_chart(analysis.values, integer=integer, title=f"Distribution of {name}",
                                      x_label=name, config=config))
        charts.append(boxplot_chart(analysis.values, title=f"Box plot of {name}", x_label=name, config=config))
    elif ctype in (ColumnType.CATEGORICAL, ColumnType.BOOLEAN):
        stats = stats if stats is not None else column_stats(analysis, config)
        charts.append(bar_chart(stats, title=f"Most frequent values of {name}", x_label=name, config=config))
    elif ctype == ColumnType.DATETIME:
        charts.append(timeline_chart(analysis.values, title=f"Records over time by {name}", x_label=name,
                                     config=config))
    elif ctype == ColumnType.TEXT:
        lengths = analysis.values.dropna().str.len()
        charts.append(histogram_chart(lengths, integer=True, title=f"Length of {name}",
                                      x_label=f"{name} (characters)", config=config, chart_id="length_histogram"))
    # Identifier: no chart (SRS 6.5)

    return to_jsonable([c for c in charts if c is not None])
