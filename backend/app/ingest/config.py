"""Settings of the file loader (SRS 6.4 and FR-6.5 to FR-6.8, 6.1)."""
from __future__ import annotations

from dataclasses import dataclass

MB = 1024 * 1024
GB = 1024 * MB


@dataclass(frozen=True)
class LoaderConfig:
    max_rows: int = 1_000_000               # SRS 6.1: more rows -> a uniform random sample of this many
    chunk_rows: int = 200_000               # rows read at a time (memory stays bounded)
    sample_seed: int = 0                    # the sample is reproducible
    max_file_bytes: int = 500 * MB          # FR-6.7: global limit per file (configurable)
    max_columns: int = 5_000                # protection against absurdly wide tables
    max_json_value_chars: int = 64 * MB     # largest single JSON object accepted in an array
    max_xlsx_entries: int = 10_000          # protection against zip bombs inside .xlsx
    max_xlsx_uncompressed_bytes: int = 2 * GB
    sniff_bytes: int = 64 * 1024            # bytes read to recognise the file type
    delimiter_sample_bytes: int = 256 * 1024
    delimiter_sample_rows: int = 500
    delimiters: str = ",;\t|"
    skip_bad_lines: bool = True             # CSV lines with too many fields: skip and report, or fail


DEFAULT_LOADER_CONFIG = LoaderConfig()
