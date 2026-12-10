"""What the loader returns."""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd


@dataclass
class LoadedTable:
    name: str                         # "data" for single-table files, the sheet name for Excel
    frame: pd.DataFrame
    total_rows: int                   # rows in the file (without the header)
    sampled: bool                     # True when `frame` is a random sample of `total_rows`
    hidden: bool = False              # a hidden Excel sheet
    warnings: list[str] = field(default_factory=list)

    @property
    def sample_rows(self) -> int:
        return len(self.frame)

    def info(self) -> dict:
        return {"name": self.name, "rows": len(self.frame), "columns": self.frame.shape[1],
                "total_rows": self.total_rows, "sampled": self.sampled, "hidden": self.hidden,
                "warnings": list(self.warnings)}


@dataclass
class LoadResult:
    kind: str                         # csv, tsv, json, jsonl, xlsx or xls
    tables: list[LoadedTable]
    encoding: str | None = None       # text files
    encoding_reason: str | None = None
    delimiter: str | None = None      # CSV / TSV
    delimiter_reason: str | None = None
    warnings: list[str] = field(default_factory=list)

    def info(self) -> dict:
        """JSON-safe description of how the file was read (no data)."""
        return {"kind": self.kind, "encoding": self.encoding, "encoding_reason": self.encoding_reason,
                "delimiter": self.delimiter, "delimiter_reason": self.delimiter_reason,
                "warnings": list(self.warnings), "tables": [t.info() for t in self.tables]}
