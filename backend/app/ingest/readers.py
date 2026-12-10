"""Readers for each format. Each one streams the file in chunks into a `ReservoirSampler`, so memory
stays bounded and tables above the row limit come back as a uniform sample (SRS 6.1)."""
from __future__ import annotations

import csv
import json
import warnings as _warnings
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pandas as pd

from .config import DEFAULT_LOADER_CONFIG, LoaderConfig
from .errors import LoadError
from .models import LoadedTable
from .sampling import ReservoirSampler


@contextmanager
def warnings_as_errors(category):
    """Turn a warning category into an exception inside the block (pandas warns instead of failing)."""
    with _warnings.catch_warnings():
        _warnings.simplefilter("error", category)
        yield


def _clean_names(columns) -> list[str]:
    return [str(c).replace("\ufeff", "") for c in columns]


def _check_width(n_columns: int, config: LoaderConfig) -> None:
    if n_columns > config.max_columns:
        raise LoadError("too_many_columns", f"The table has {n_columns} columns; the limit is {config.max_columns}.")


def _sampler(config: LoaderConfig) -> ReservoirSampler:
    return ReservoirSampler(config.max_rows, config.sample_seed)


def _table(name: str, sampler: ReservoirSampler, columns: list[str] | None = None, **extra) -> LoadedTable:
    frame = sampler.result(columns)
    return LoadedTable(name, frame, total_rows=sampler.total, sampled=sampler.sampled, **extra)


# ======================================================================================
# CSV / TSV
# ======================================================================================

_CSV_OPTIONS = dict(dtype=str, keep_default_na=False, na_values=[], quotechar='"', skip_blank_lines=True)


def _explain(error: Exception) -> LoadError:
    text = str(error)
    if "EOF inside string" in text or "unexpected end of data" in text:
        return LoadError("malformed_csv", "A quoted field is not closed: the file ends inside a quote. "
                                          "Check the quotation marks near the start of the file.")
    return LoadError("malformed_csv", f"The file could not be parsed: {text.strip()}")


def _modal_field_count(path: Path, encoding: str, delimiter: str, config: LoaderConfig) -> tuple[int, float]:
    """(most common number of fields in the first data rows, share of rows that have it); (0, 0) if unknown."""
    counts: dict[int, int] = {}
    try:
        with open(path, "r", encoding=encoding, newline="") as handle:
            reader = csv.reader(handle, delimiter=delimiter, quotechar='"', strict=True)
            header_seen, seen = False, 0
            for row in reader:
                if not row:
                    continue
                if not header_seen:
                    header_seen = True
                    continue
                counts[len(row)] = counts.get(len(row), 0) + 1
                seen += 1
                if seen >= config.delimiter_sample_rows:
                    break
    except (csv.Error, UnicodeDecodeError):
        return 0, 0.0
    if not counts:
        return 0, 0.0
    mode = max(counts, key=lambda n: (counts[n], n))
    return mode, counts[mode] / sum(counts.values())


def _read_with_csv_module(path: Path, encoding: str, delimiter: str, columns: list[str],
                          config: LoaderConfig) -> tuple[ReservoirSampler, list[tuple[int, list[str]]]]:
    """Slower but exact reader for damaged files: rows with too many fields are skipped and recorded
    with their line number, rows with too few are padded with missing values."""
    width = len(columns)
    sampler = _sampler(config)
    skipped: list[tuple[int, list[str]]] = []
    batch: list[list] = []
    try:
        with open(path, "r", encoding=encoding, newline="") as handle:
            reader = csv.reader(handle, delimiter=delimiter, quotechar='"', strict=True)
            header_seen = False
            for row in reader:
                if not row:
                    continue
                if not header_seen:
                    header_seen = True
                    continue
                if len(row) > width:
                    if not config.skip_bad_lines:
                        raise LoadError("malformed_csv", f"Line {reader.line_num} has {len(row)} fields but the "
                                                         f"header has {width}.")
                    skipped.append((reader.line_num, row))
                    continue
                if len(row) < width:
                    row = row + [None] * (width - len(row))
                batch.append(row)
                if len(batch) >= config.chunk_rows:
                    sampler.add(pd.DataFrame(batch, columns=columns, dtype=object))
                    batch = []
    except csv.Error as error:
        raise _explain(error) from None
    except UnicodeDecodeError:
        raise LoadError("encoding_mismatch", f"The file is not valid {encoding}. Choose another encoding.") from None
    if batch:
        sampler.add(pd.DataFrame(batch, columns=columns, dtype=object))
    return sampler, skipped


def read_delimited(path: Path, encoding: str, delimiter: str,
                   config: LoaderConfig = DEFAULT_LOADER_CONFIG) -> LoadedTable:
    """CSV or TSV. Cells are read as TEXT (nothing is converted: the profiler decides the types).

    The normal case goes through pandas' fast reader. If anything is irregular (rows with more fields
    than the header, a header with fewer names than the rows) the file is read again with an exact
    reader built on the `csv` module, which skips and reports the bad rows instead of guessing.
    """
    csv.field_size_limit(1 << 24)
    options = dict(sep=delimiter, encoding=encoding, **_CSV_OPTIONS)
    warnings: list[str] = []

    try:
        header = pd.read_csv(path, nrows=0, index_col=False, **options)
    except pd.errors.EmptyDataError:
        raise LoadError("empty_file", "The file has no data.") from None
    except UnicodeDecodeError:
        raise LoadError("encoding_mismatch", f"The file is not valid {encoding}. Choose another encoding.") from None
    except (pd.errors.ParserError, csv.Error) as error:
        raise _explain(error) from None
    columns = _clean_names(header.columns)

    modal, share = _modal_field_count(path, encoding, delimiter, config)
    extended = modal > len(columns) and share >= 0.9          # nearly every row is wider than the header
    if extended:
        columns += [f"Unnamed: {i}" for i in range(len(columns), modal)]
        warnings.append(f"The header has fewer names than the rows have fields: the extra columns are "
                        f"called {columns[-1] if modal - len(header.columns) == 1 else 'Unnamed: n'}.")
    _check_width(len(columns), config)

    sampler, skipped = None, []
    if not extended:
        try:
            with warnings_as_errors(pd.errors.ParserWarning):
                sampler = _sampler(config)
                with pd.read_csv(path, engine="c", chunksize=config.chunk_rows, index_col=False, **options) as reader:
                    for chunk in reader:
                        sampler.add(chunk)
        except (pd.errors.ParserError, pd.errors.ParserWarning):
            sampler = None                                   # irregular rows: use the exact reader below
        except UnicodeDecodeError:
            raise LoadError("encoding_mismatch", f"The file is not valid {encoding}. Choose another encoding.") from None
    if sampler is None:
        sampler, skipped = _read_with_csv_module(path, encoding, delimiter, columns, config)

    if skipped:
        line, row = skipped[0]
        warnings.append(f"{len(skipped)} rows with more fields than the header were skipped "
                        f"(first one at line {line}: {','.join(row)[:80]!r}).")
    table = _table("data", sampler, columns, warnings=warnings)
    if len(table.frame.columns) == len(columns):
        table.frame.columns = columns
    if table.total_rows == 0:
        table.warnings.append("The file has a header but no rows.")
    return table


# ======================================================================================
# JSON and JSON Lines
# ======================================================================================


def _flatten(record: dict, prefix: str = "", out: dict | None = None) -> dict:
    """Nested objects become 'a.b' columns; lists are kept as compact JSON text."""
    out = {} if out is None else out
    for key, value in record.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            _flatten(value, name + ".", out)
        elif isinstance(value, (dict, list)):
            out[name] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        else:
            out[name] = value
    return out


def _frames(records: Iterator[dict], config: LoaderConfig) -> Iterator[pd.DataFrame]:
    batch: list[dict] = []
    for record in records:
        batch.append(_flatten(record))
        if len(batch) >= config.chunk_rows:
            yield pd.DataFrame(batch)
            batch = []
    if batch:
        yield pd.DataFrame(batch)


_READ_CHARS = 1 << 20
_WHITESPACE = " \t\r\n"


def iter_json_array(path: Path, encoding: str, config: LoaderConfig = DEFAULT_LOADER_CONFIG) -> Iterator[dict]:
    """Yield the objects of a top-level JSON array one at a time, without loading the whole file."""
    decoder = json.JSONDecoder()
    state = {"buf": "", "pos": 0, "eof": False}

    with open(path, "r", encoding=encoding, newline="") as handle:
        def fill() -> bool:
            if state["eof"]:
                return False
            chunk = handle.read(_READ_CHARS)
            if not chunk:
                state["eof"] = True
                return False
            if state["pos"] > 4 * _READ_CHARS:                      # forget what was already consumed
                state["buf"], state["pos"] = state["buf"][state["pos"]:], 0
            state["buf"] += chunk
            return True

        def skip_whitespace() -> None:
            while True:
                buf, pos = state["buf"], state["pos"]
                while pos < len(buf) and buf[pos] in _WHITESPACE:
                    pos += 1
                state["pos"] = pos
                if pos < len(buf) or not fill():
                    return

        def current() -> str:
            return state["buf"][state["pos"]] if state["pos"] < len(state["buf"]) else ""

        skip_whitespace()
        if current() != "[":
            raise LoadError("not_array_of_objects", "A JSON file must contain an array of objects: "
                                                    "[{...}, {...}]. This file does not start with '['.")
        state["pos"] += 1

        index = 0
        expecting_value = True               # after '[' a value or ']' ; after ',' a value
        after_comma = False
        while True:
            skip_whitespace()
            ch = current()
            if ch == "":
                raise LoadError("malformed_json", "The JSON array is not closed: the file ends too early.")
            if ch == "]" and not after_comma:
                state["pos"] += 1
                break
            if not expecting_value:
                if ch != ",":
                    raise LoadError("malformed_json", f"Expected ',' or ']' after item {index}, found {ch!r}.")
                state["pos"] += 1
                expecting_value, after_comma = True, True
                continue
            if ch != "{":
                raise LoadError("not_array_of_objects",
                                f"Item {index + 1} is not an object: a JSON dataset must be an array of objects.")
            while True:
                try:
                    value, end = decoder.raw_decode(state["buf"], state["pos"])
                    break
                except json.JSONDecodeError as error:
                    if state["eof"] or len(state["buf"]) - state["pos"] > config.max_json_value_chars:
                        raise LoadError("malformed_json", f"Item {index + 1} is not valid JSON: {error.msg}.") from None
                    if not fill():
                        raise LoadError("malformed_json", f"Item {index + 1} is not valid JSON: {error.msg}.") from None
            state["pos"] = end
            index += 1
            yield value
            expecting_value, after_comma = False, False

        skip_whitespace()
        if current() != "":
            raise LoadError("malformed_json", "There is content after the closing ']' of the array.")


def iter_json_lines(path: Path, encoding: str) -> Iterator[dict]:
    with open(path, "r", encoding=encoding, newline="") as handle:
        for number, line in enumerate(handle, start=1):
            text = line.strip().lstrip("\ufeff")
            if not text:
                continue
            try:
                value = json.loads(text)
            except json.JSONDecodeError as error:
                raise LoadError("malformed_json", f"Line {number} is not valid JSON: {error.msg}.") from None
            if not isinstance(value, dict):
                raise LoadError("not_array_of_objects", f"Line {number} is not a JSON object.")
            yield value


def _read_records(records: Iterator[dict], config: LoaderConfig) -> LoadedTable:
    sampler = _sampler(config)
    for frame in _frames(records, config):
        _check_width(frame.shape[1], config)
        sampler.add(frame)
    table = _table("data", sampler)
    _check_width(table.frame.shape[1], config)
    if table.total_rows == 0:
        table.warnings.append("The file contains no records.")
    return table


def read_json(path: Path, encoding: str, config: LoaderConfig = DEFAULT_LOADER_CONFIG) -> LoadedTable:
    return _read_records(iter_json_array(path, encoding, config), config)


def read_jsonl(path: Path, encoding: str, config: LoaderConfig = DEFAULT_LOADER_CONFIG) -> LoadedTable:
    return _read_records(iter_json_lines(path, encoding), config)


# ======================================================================================
# Excel
# ======================================================================================


def _last_used(row: tuple) -> int:
    for index in range(len(row) - 1, -1, -1):
        if row[index] is not None:
            return index + 1
    return 0


def _read_sheet(sheet, config: LoaderConfig) -> LoadedTable | None:
    rows = sheet.iter_rows(values_only=True)
    header = None
    for row in rows:                                              # leading blank rows are skipped
        if _last_used(row):
            header = row
            break
    if header is None:
        return None

    used = _last_used(header)
    sampler = _sampler(config)
    batch: list[tuple] = []
    pending_blank = 0                                              # blank rows are kept only between data rows
    for row in rows:
        width = _last_used(row)
        if width == 0:
            pending_blank += 1
            continue
        used = max(used, width)
        if pending_blank:
            batch.extend([(None,) * len(row)] * pending_blank)
            pending_blank = 0
        batch.append(row)
        if len(batch) >= config.chunk_rows:
            sampler.add(pd.DataFrame(batch))
            batch = []
    if batch:
        sampler.add(pd.DataFrame(batch))

    _check_width(used, config)
    names = [str(v) if v is not None else f"Unnamed: {i}" for i, v in enumerate(header[:used])]
    names += [f"Unnamed: {i}" for i in range(len(names), used)]
    frame = sampler.result().reindex(columns=range(used))
    frame.columns = names
    hidden = getattr(sheet, "sheet_state", "visible") != "visible"
    return LoadedTable(sheet.title, frame, total_rows=sampler.total, sampled=sampler.sampled, hidden=hidden)


def read_xlsx(
    path: Path,
    config: LoaderConfig = DEFAULT_LOADER_CONFIG,
) -> tuple[list[LoadedTable], list[str]]:
    """
    Every sheet of an .xlsx workbook as its own table (FR-6.6).

    Formula cells give their saved value.

    The source file is opened here so its file handle is always released,
    including when openpyxl fails while opening a malformed workbook.
    """
    from openpyxl import load_workbook

    tables: list[LoadedTable] = []
    warnings: list[str] = []

    try:
        with path.open("rb") as source:
            try:
                workbook = load_workbook(
                    source,
                    read_only=True,
                    data_only=True,
                )
            except Exception as error:
                raise LoadError(
                    "excel_error",
                    f"The workbook could not be opened: {error}",
                ) from None

            try:
                for sheet in workbook.worksheets:
                    table = _read_sheet(sheet, config)

                    if table is None:
                        warnings.append(
                            f"Sheet '{sheet.title}' is empty and was skipped."
                        )
                    else:
                        tables.append(table)

            except LoadError:
                raise

            except Exception as error:
                raise LoadError(
                    "excel_error",
                    f"The workbook could not be read: {error}",
                ) from None

            finally:
                workbook.close()

    except LoadError:
        raise

    except OSError as error:
        raise LoadError(
            "excel_error",
            f"The workbook could not be opened: {error}",
        ) from None

    if not tables:
        raise LoadError(
            "empty_file",
            "The workbook has no data in any sheet.",
        )

    return tables, warnings


def read_xls(path: Path, config: LoaderConfig = DEFAULT_LOADER_CONFIG) -> tuple[list[LoadedTable], list[str]]:
    """Old Excel (.xls, at most 65,536 rows per sheet). Needs the `xlrd` package. NOT TESTED in the
    development environment (xlrd is not installed there): only the error paths are covered."""
    try:
        import xlrd  # noqa: F401
    except ImportError:
        raise LoadError("xls_unsupported", "Reading .xls files needs the 'xlrd' package, which is not installed "
                                           "on the server. Save the workbook as .xlsx and upload it again.") from None
    try:
        sheets = pd.read_excel(path, sheet_name=None, engine="xlrd")
    except Exception as error:
        raise LoadError("excel_error", f"The workbook could not be read: {error}") from None

    tables, warnings = [], []
    for title, frame in sheets.items():
        frame = frame.dropna(axis=1, how="all").dropna(axis=0, how="all") if not frame.empty else frame
        if frame.shape[1] == 0:
            warnings.append(f"Sheet '{title}' is empty and was skipped.")
            continue
        _check_width(frame.shape[1], config)
        tables.append(LoadedTable(str(title), frame.reset_index(drop=True), total_rows=len(frame), sampled=False))
    if not tables:
        raise LoadError("empty_file", "The workbook has no data in any sheet.")
    return tables, warnings
