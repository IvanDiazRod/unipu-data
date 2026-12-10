"""`load_file`: from an uploaded file to tables ready to be profiled (SRS 5.1 and 6.1)."""
from __future__ import annotations

from pathlib import Path

from .config import DEFAULT_LOADER_CONFIG, LoaderConfig
from .models import LoadResult
from .readers import read_delimited, read_json, read_jsonl, read_xls, read_xlsx
from .sniff import detect_delimiter, inspect_file, normalize_delimiter


def load_file(
    path: str | Path,
    filename: str | None = None,
    *,
    encoding: str | None = None,
    delimiter: str | None = None,
    config: LoaderConfig = DEFAULT_LOADER_CONFIG,
) -> LoadResult:
    """Check, detect and read a dataset file.

    `filename` is the name the user gave (the storage path may be anonymous). `encoding` and `delimiter`
    are the user's overrides (FR-6.5). Raises `LoadError` with a message for the user when the file
    cannot be used. Tables above `config.max_rows` rows come back as a uniform random sample.
    """
    path = Path(path)
    forced_delimiter = normalize_delimiter(delimiter)
    info = inspect_file(path, filename, encoding, config)
    result = LoadResult(kind=info.kind, tables=[], warnings=list(info.warnings))

    if info.kind in ("csv", "tsv"):
        result.encoding, result.encoding_reason = info.encoding.name, info.encoding.reason
        if forced_delimiter:
            result.delimiter, result.delimiter_reason = forced_delimiter, "chosen by the user"
        else:
            found = detect_delimiter(path, info.encoding.name, info.extension, config)
            single_tsv = info.kind == "tsv" and found.columns == 1
            result.delimiter = "\t" if single_tsv else found.delimiter
            result.delimiter_reason = found.reason
            if found.columns > 1 and found.consistency < 0.9:
                result.warnings.append(f"Only {found.consistency:.0%} of the rows have the usual number of "
                                       "fields: check the delimiter.")
        result.tables = [read_delimited(path, info.encoding.name, result.delimiter, config)]

    elif info.kind in ("json", "jsonl"):
        result.encoding, result.encoding_reason = info.encoding.name, info.encoding.reason
        reader = read_json if info.kind == "json" else read_jsonl
        result.tables = [reader(path, info.encoding.name, config)]

    elif info.kind == "xlsx":
        result.tables, sheet_warnings = read_xlsx(path, config)
        result.warnings += sheet_warnings

    else:                                                          # xls
        result.tables, sheet_warnings = read_xls(path, config)
        result.warnings += sheet_warnings

    return result
