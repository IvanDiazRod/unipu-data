"""From a loaded table to its profile, saying when a sample was used (SRS 6.1)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.profiling import DEFAULT_CONFIG, ColumnType, ProfilingConfig, TableProfile, profile_table

from .config import DEFAULT_LOADER_CONFIG, LoaderConfig
from .loader import load_file
from .models import LoadedTable, LoadResult


@dataclass
class ProfiledTable:
    table: LoadedTable
    profile: TableProfile


def profile_loaded_table(
    table: LoadedTable,
    overrides: dict[str, ColumnType | str] | None = None,
    config: ProfilingConfig = DEFAULT_CONFIG,
) -> TableProfile:
    """Profile a loaded table. When it is a sample, the profile says so: `table.sampled` is true and
    `table.original_row_count` holds the rows of the file (the page must state that a sample was used)."""
    profile = profile_table(table.frame, overrides=overrides, config=config)
    profile.table["sampled"] = table.sampled
    profile.table["original_row_count"] = table.total_rows
    profile.table["sample_rows"] = table.sample_rows
    return profile


def profile_file(
    path: str | Path,
    filename: str | None = None,
    *,
    encoding: str | None = None,
    delimiter: str | None = None,
    overrides: dict[str, dict[str, ColumnType | str]] | None = None,
    loader_config: LoaderConfig = DEFAULT_LOADER_CONFIG,
    config: ProfilingConfig = DEFAULT_CONFIG,
) -> tuple[LoadResult, list[ProfiledTable]]:
    """Load a file and profile each of its tables. `overrides` maps a table name to its column overrides."""
    loaded = load_file(path, filename, encoding=encoding, delimiter=delimiter, config=loader_config)
    overrides = overrides or {}
    profiled = [ProfiledTable(t, profile_loaded_table(t, overrides.get(t.name), config)) for t in loaded.tables]
    return loaded, profiled
