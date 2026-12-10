"""Loading speed and memory for tables above the row limit (SRS 6.1).

Run the performance checks with::

    python -m pytest -m slow -s tests/ingest/test_performance_ingest.py

The ``resource`` module is available on Unix-like systems but not on Windows.
On Windows, the tests still verify sampling results and execution time; the
memory assertion is performed where peak-RSS measurements are supported.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

try:
    import resource
except ImportError:  # pragma: no cover - exercised on Windows
    resource = None

import numpy as np
import pytest
from file_factory import Workspace

from app.ingest import load_file, profile_file


TOTAL_ROWS = 1_500_000
EXPECTED_SAMPLE_ROWS = 1_000_000
WRITE_CHUNK_ROWS = 200_000
MAX_LOAD_SECONDS = 30
MAX_PROFILE_SECONDS = 60
MAX_ADDITIONAL_MEMORY_MIB = 1_500


def write_big_csv(path: Path, rows: int) -> None:
    """Write a deterministic CSV large enough to trigger uniform sampling."""
    rng = np.random.default_rng(0)

    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write("id,amount,city,flag\n")

        for start in range(0, rows, WRITE_CHUNK_ROWS):
            chunk_size = min(WRITE_CHUNK_ROWS, rows - start)
            amounts = np.round(rng.lognormal(3, 1, chunk_size), 2)
            cities = rng.choice(["Pula", "Zagreb", "Split", "Rijeka"], chunk_size)

            chunk = "".join(
                f"{start + index},{amount},{city},{'yes' if (start + index) % 3 else 'no'}\n"
                for index, (amount, city) in enumerate(zip(amounts, cities, strict=True))
            )
            handle.write(chunk)


def peak_memory_mib() -> float | None:
    """Return the process peak resident memory in MiB, or None if unsupported.

    ``ru_maxrss`` is reported in KiB on Linux and bytes on macOS.
    Windows does not provide the standard-library ``resource`` module.
    """
    if resource is None:
        return None

    peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return peak_rss / (1024 * 1024)

    return peak_rss / 1024


@pytest.mark.slow
def test_a_table_of_1_5_million_rows_is_sampled_quickly_and_in_bounded_memory() -> None:
    """The loader samples a 1.5M-row CSV to the configured 1M-row limit."""
    with Workspace() as workspace:
        path = workspace.dir / "big.csv"
        write_big_csv(path, TOTAL_ROWS)

        memory_before = peak_memory_mib()
        started = time.perf_counter()
        result = load_file(path)
        elapsed = time.perf_counter() - started
        memory_after = peak_memory_mib()

        assert len(result.tables) == 1
        table = result.tables[0]

        assert table.sampled is True
        assert table.total_rows == TOTAL_ROWS
        assert table.sample_rows == EXPECTED_SAMPLE_ROWS
        assert elapsed < MAX_LOAD_SECONDS

        if memory_before is None or memory_after is None:
            print(
                f"loaded {table.total_rows:,} rows -> {table.sample_rows:,} "
                f"in {elapsed:.1f}s; peak-memory measurement unavailable on this platform"
            )
        else:
            additional_memory_mib = max(0.0, memory_after - memory_before)
            print(
                f"loaded {table.total_rows:,} rows -> {table.sample_rows:,} "
                f"in {elapsed:.1f}s, additional peak memory "
                f"+{additional_memory_mib:.0f} MiB"
            )
            assert additional_memory_mib < MAX_ADDITIONAL_MEMORY_MIB


@pytest.mark.slow
def test_upload_to_profile_of_a_large_csv_fits_the_srs_budget() -> None:
    """Loading and profiling a large CSV completes within the documented budget."""
    with Workspace() as workspace:
        path = workspace.dir / "big.csv"
        write_big_csv(path, TOTAL_ROWS)

        started = time.perf_counter()
        loaded, profiled_tables = profile_file(path)
        elapsed = time.perf_counter() - started

        assert len(loaded.tables) == 1
        assert len(profiled_tables) == 1

        loaded_table = loaded.tables[0]
        profiled_table = profiled_tables[0]
        profile_metadata = profiled_table.profile.table

        assert loaded_table.sampled is True
        assert loaded_table.total_rows == TOTAL_ROWS
        assert loaded_table.sample_rows == EXPECTED_SAMPLE_ROWS
        assert profile_metadata["sampled"] is True
        assert profile_metadata["original_row_count"] == TOTAL_ROWS
        assert profile_metadata["sample_rows"] == EXPECTED_SAMPLE_ROWS

        print(f"load and profile of {TOTAL_ROWS:,} rows: {elapsed:.1f}s")
        assert elapsed < MAX_PROFILE_SECONDS  # FR-P.3: under 60 s