"""Correlation matrix (F17, SRS 6.6).

* Columns: Integer and Float columns only (booleans, identifiers, coordinates and text are not
  correlated). The SRS computes the matrix for tables with 2 to 50 numeric columns; outside that range
  the report says why there is no matrix (`status`).
* Both Pearson and Spearman are computed, so the interface can toggle between them (FR-17.1).
* Missing, invalid and infinite values are ignored **pair by pair** (pandas `DataFrame.corr` with
  pairwise-complete observations, which gives the same numbers as `scipy.stats.pearsonr` /
  `spearmanr` on the rows where both columns have a value). `counts` holds that number of rows for
  every pair, so a coefficient computed on a handful of rows can be recognised.
* Constant columns have no correlation (zero variance): they are left out and listed in `excluded`.
* Strong correlations (FR-17.2): every pair with |r| >= 0.8, once per pair, strongest first, with one
  list per method.
* Tables above `correlation_max_rows` rows use a deterministic sample. Spearman with missing values has to
  rank every pair of columns on its own rows, which is slow on big tables, so in that case it uses at most
  `correlation_spearman_nan_max_rows` rows (a deterministic sample). `n_rows_used` and `sampled` say, per
  method, how many rows were used and whether a sample was taken.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ._serialize import to_jsonable
from .config import DEFAULT_CONFIG, ColumnType, ProfilingConfig
from .detection import ColumnAnalysis

CORRELATED_TYPES = frozenset({ColumnType.INTEGER, ColumnType.FLOAT})
METHODS = ("pearson", "spearman")


def _empty(status: str, reason: str, excluded: list[dict] | None = None, n_numeric: int = 0) -> dict:
    return {"status": status, "reason": reason, "n_numeric_columns": n_numeric,
            "columns": [], "excluded": excluded or []}


def _matrix_table(names: list[str], matrix: np.ndarray) -> dict:
    return {"columns": [""] + names,
            "rows": [[names[i]] + [matrix[i, j] for j in range(len(names))] for i in range(len(names))]}


def correlation_report(analyses: list[ColumnAnalysis], config: ProfilingConfig = DEFAULT_CONFIG) -> dict:
    """The correlation matrix of the numeric columns of a table, as a JSON-safe dictionary."""
    numeric = [(i, a) for i, a in enumerate(analyses) if a.detection.type in CORRELATED_TYPES]
    n_numeric = len(numeric)
    if n_numeric < config.correlation_min_columns:
        return _empty("not_applicable",
                      f"needs at least {config.correlation_min_columns} numeric columns, found {n_numeric}",
                      n_numeric=n_numeric)
    if n_numeric > config.correlation_max_columns:
        return _empty("skipped",
                      f"more than {config.correlation_max_columns} numeric columns ({n_numeric})",
                      n_numeric=n_numeric)

    data = {}
    excluded = []
    for position, analysis in numeric:
        values = analysis.values.to_numpy(dtype="float64", copy=True)
        values[~np.isfinite(values)] = np.nan
        valid = values[~np.isnan(values)]
        if valid.size < 2:
            excluded.append({"column": analysis.name, "position": position, "reason": "fewer than 2 values"})
        elif np.ptp(valid) == 0:
            excluded.append({"column": analysis.name, "position": position, "reason": "constant"})
        else:
            data[position] = values

    if len(data) < config.correlation_min_columns:
        return _empty("not_applicable", "fewer than 2 numeric columns that are not constant",
                      excluded, n_numeric)

    frame = pd.DataFrame(data)
    n_rows = len(frame)
    if n_rows > config.correlation_max_rows:
        frame = frame.sample(n=config.correlation_max_rows, random_state=0).sort_index()

    positions = list(frame.columns)
    names = [analyses[p].name for p in positions]

    matrices, counts, rows_used = {}, {}, {}
    for method in METHODS:
        used = frame
        if method == "spearman" and used.isna().any().any() and len(used) > config.correlation_spearman_nan_max_rows:
            used = used.sample(n=config.correlation_spearman_nan_max_rows, random_state=0).sort_index()
        present = used.notna().to_numpy(dtype="int64")
        counts[method] = present.T @ present
        matrices[method] = used.corr(method=method, min_periods=2).to_numpy(dtype="float64")
        rows_used[method] = len(used)

    strong = {m: [] for m in METHODS}
    for method, matrix in matrices.items():
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                r = matrix[i, j]
                if np.isfinite(r) and abs(r) >= config.strong_correlation:
                    strong[method].append({"x": names[i], "y": names[j], "r": float(r),
                                           "n": int(counts[method][i, j])})
        strong[method].sort(key=lambda pair: -abs(pair["r"]))

    return to_jsonable({
        "status": "ok",
        "reason": None,
        "n_numeric_columns": n_numeric,
        "columns": names,
        "positions": positions,
        "pearson": matrices["pearson"].tolist(),
        "spearman": matrices["spearman"].tolist(),
        "counts": {m: counts[m].tolist() for m in METHODS},
        "strong": strong,
        "strong_threshold": config.strong_correlation,
        "excluded": excluded,
        "sampled": {m: rows_used[m] < n_rows for m in METHODS},
        "n_rows_used": rows_used,
        "n_rows": n_rows,
        "tables": {m: _matrix_table(names, matrices[m]) for m in METHODS},
    })
