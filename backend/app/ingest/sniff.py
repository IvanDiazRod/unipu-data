"""Recognise a file by its CONTENT, not by its name (FR-6.5, FR-6.8).

* `inspect_file`: is this really a CSV, TSV, JSON, JSON Lines, XLSX or XLS file? A renamed program, image,
  PDF, archive or database is rejected with a message that says what it looks like.
* `detect_encoding`: UTF-8, UTF-16 and Latin-1 as in the SRS, plus Windows-1250 (Croatian Windows files).
* `detect_delimiter`: comma, semicolon, tab or pipe, chosen by which one splits every row into the
  same number of fields (quotes respected).
"""
from __future__ import annotations

import codecs
import csv
import io
import json
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .config import DEFAULT_LOADER_CONFIG, LoaderConfig
from .errors import LoadError

SUPPORTED_EXTENSIONS = {".csv": "csv", ".tsv": "tsv", ".xlsx": "xlsx", ".xls": "xls",
                        ".json": "json", ".jsonl": "jsonl"}
SUPPORTED_NAMES = "CSV, TSV, XLSX, XLS, JSON (array of objects) and JSONL"

_ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# (signature, what it is, needs binary bytes in the first 512 bytes to be believed).
# Signatures that could also start a text file ("MZ", "PAR1", "BZh") must be backed by binary content.
_BINARY_SIGNATURES = (
    (b"MZ", "a Windows program (.exe or .dll)", True),
    (b"\x7fELF", "a Linux program", False),
    (b"%PDF", "a PDF document", False),
    (b"\x89PNG\r\n\x1a\n", "a PNG image", False),
    (b"\xff\xd8\xff", "a JPEG image", False),
    (b"GIF87a", "a GIF image", False),
    (b"GIF89a", "a GIF image", False),
    (b"\x1f\x8b", "a gzip archive", False),
    (b"BZh", "a bzip2 archive", True),
    (b"Rar!\x1a\x07", "a RAR archive", False),
    (b"7z\xbc\xaf\x27\x1c", "a 7-Zip archive", False),
    (b"SQLite format 3\x00", "a SQLite database", False),
    (b"PAR1", "a Parquet file", True),
    (b"\xca\xfe\xba\xbe", "a compiled program", False),
    (b"RIFF", "a media file", True),
)

_C1_BYTES = re.compile(rb"[\x80-\x9f]")
_JSON_ARRAY = re.compile(r"^\[\s*(\{|\]|$)")
_JSON_OBJECT_START = re.compile(r'^\{\s*"')


@dataclass(frozen=True)
class EncodingResult:
    name: str          # a Python codec name
    reason: str        # why it was chosen (shown to the user, who may override it)


@dataclass(frozen=True)
class DelimiterResult:
    delimiter: str
    reason: str
    columns: int
    consistency: float             # share of sampled rows with the usual number of fields


@dataclass
class FileInfo:
    kind: str                      # csv, tsv, json, jsonl, xlsx or xls
    extension: str
    encoding: EncodingResult | None = None
    warnings: list[str] = field(default_factory=list)


# ======================================================================================
# Binary content and archives
# ======================================================================================


def _has_binary_bytes(head: bytes) -> bool:
    return b"\x00" in head[:512]


def identify_binary(head: bytes) -> str | None:
    """What a non-dataset binary file is, judged by its first bytes; None if it does not look binary."""
    for signature, label, needs_binary in _BINARY_SIGNATURES:
        if head.startswith(signature) and (not needs_binary or _has_binary_bytes(head)):
            return label
    return None


def inspect_zip(path: Path, config: LoaderConfig) -> tuple[str, int, int]:
    """('xlsx' | what-else-it-is, uncompressed size, entries) of a ZIP container, without extracting it."""
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
    except zipfile.BadZipFile:
        raise LoadError("corrupt_file", "The file looks like a ZIP archive but it is damaged.") from None

    names = {info.filename for info in infos}
    total = sum(info.file_size for info in infos)
    if "[Content_Types].xml" in names and "xl/workbook.xml" in names:
        kind = "xlsx"
    elif "word/document.xml" in names:
        kind = "a Word document (.docx)"
    elif "ppt/presentation.xml" in names:
        kind = "a PowerPoint presentation (.pptx)"
    else:
        kind = "a ZIP archive"
    return kind, total, len(infos)


def check_xlsx_is_safe(total_size: int, entries: int, path: Path, config: LoaderConfig) -> None:
    if entries > config.max_xlsx_entries:
        raise LoadError("unsafe_file", f"The workbook contains too many internal files ({entries}).")
    if total_size > config.max_xlsx_uncompressed_bytes:
        raise LoadError("unsafe_file", "The workbook expands to an unreasonable size "
                                       f"({total_size / 1024 ** 3:.1f} GB uncompressed).")


# ======================================================================================
# Encoding
# ======================================================================================


def _decodes_as(path: Path, encoding: str, chunk_size: int = 1 << 20) -> tuple[bool, bool]:
    """(decodes without error, the whole file is plain ASCII)."""
    decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
    ascii_only = True
    try:
        with open(path, "rb") as handle:
            while chunk := handle.read(chunk_size):
                ascii_only = ascii_only and chunk.isascii()
                decoder.decode(chunk)
            decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False, False
    return True, ascii_only


def _mostly_text(text: str) -> bool:
    """At least 95 % printable characters (tabs and line breaks included)."""
    if not text:
        return False
    return sum(1 for ch in text if ch.isprintable() or ch in "\t\r\n\f") / len(text) >= 0.95


def _control_ratio(head: bytes) -> float:
    """Share of control bytes that do not occur in text files."""
    if not head:
        return 0.0
    odd_controls = sum(1 for b in head if b < 0x09 or 0x0E <= b <= 0x1F and b != 0x1B)
    return odd_controls / len(head)


def _has_c1_bytes(path: Path, chunk_size: int = 1 << 20) -> bool:
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            if _C1_BYTES.search(chunk):
                return True
    return False


def detect_encoding(path: Path, config: LoaderConfig = DEFAULT_LOADER_CONFIG) -> EncodingResult:
    """UTF-8 / UTF-16 / Latin-1 (SRS FR-6.5), plus Windows-1250 for Croatian Windows exports.

    Order: byte-order mark; UTF-16 without BOM (text full of NUL bytes); strict UTF-8 over the WHOLE
    file; then, because the rest cannot be told apart reliably, Windows-1250 if the file has bytes in the
    0x80-0x9F range (control characters in Latin-1, so a Latin-1 file would not have them), otherwise
    Latin-1. The person who uploads can always choose another encoding.
    """
    with open(path, "rb") as handle:
        head = handle.read(config.sniff_bytes)

    if head.startswith(b"\xef\xbb\xbf"):
        return EncodingResult("utf-8-sig", "UTF-8 with a byte-order mark")
    if head.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        raise LoadError("unsupported_encoding", "The file is encoded as UTF-32, which is not supported. "
                                                "Save it as UTF-8 and upload it again.")
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return EncodingResult("utf-16", "UTF-16 with a byte-order mark")

    nulls = head.count(b"\x00")
    if nulls:
        # UTF-16 text without a BOM: about half of the bytes are NUL (ASCII letters), all on the same parity.
        if nulls / len(head) >= 0.3:
            odd, even = head[1::2].count(b"\x00"), head[0::2].count(b"\x00")
            guess = "utf-16-le" if odd > 9 * even else "utf-16-be" if even > 9 * odd else None
            if guess and _mostly_text(head[: len(head) // 2 * 2].decode(guess, errors="replace")):
                side = "little" if guess.endswith("le") else "big"
                return EncodingResult(guess, f"UTF-16 ({side} endian) without a byte-order mark")
        raise LoadError("binary_file", "The file contains binary data, so it is not a text dataset.")
    if _control_ratio(head) > 0.05:
        raise LoadError("binary_file", "The file contains binary data, so it is not a text dataset.")

    ok, ascii_only = _decodes_as(path, "utf-8")
    if ok:
        return EncodingResult("utf-8", "plain ASCII" if ascii_only else "valid UTF-8")
    if _has_c1_bytes(path) and _decodes_as(path, "cp1250")[0]:
        return EncodingResult("cp1250", "not valid UTF-8; looks like Windows-1250 (Central European)")
    return EncodingResult("latin-1", "not valid UTF-8; read as Latin-1 (ISO-8859-1)")


def resolve_encoding(path: Path, override: str | None, config: LoaderConfig = DEFAULT_LOADER_CONFIG) -> EncodingResult:
    """The detected encoding, or the one the person chose (checked against the file)."""
    if not override:
        return detect_encoding(path, config)
    try:
        name = codecs.lookup(override).name
    except LookupError:
        raise LoadError("unknown_encoding", f"'{override}' is not a known text encoding.") from None
    with open(path, "rb") as handle:
        starts_with_bom = handle.read(3) == b"\xef\xbb\xbf"
    if name == "utf-8" and starts_with_bom:
        name = "utf-8-sig"
    if not _decodes_as(path, name)[0]:
        raise LoadError("encoding_mismatch", f"The file is not valid {override}. Choose another encoding.")
    return EncodingResult(name, "chosen by the user")


# ======================================================================================
# What the text looks like
# ======================================================================================


def _read_text_sample(path: Path, encoding: str, size: int) -> tuple[str, bool]:
    """The first `size` characters and whether that is the whole file."""
    with open(path, "r", encoding=encoding, errors="replace", newline="") as handle:
        text = handle.read(size)
        return text, handle.read(1) == ""


def _is_json_array(stripped: str) -> bool:
    """Starts like a JSON array: [{ or [] , or a first element that really parses (so "[x],name" is CSV)."""
    if _JSON_ARRAY.match(stripped):
        return True
    inner = stripped[1:].lstrip()
    try:
        _, end = json.JSONDecoder().raw_decode(inner)
    except ValueError:
        return False
    rest = inner[end:].lstrip()
    return rest[:1] in (",", "]")


def peek_json(text: str, complete: bool = False) -> str | None:
    """'array' for a JSON array, 'lines' for one object per line, 'object' for a single object, else None.

    `complete` says that `text` is the whole file: a single {...} line is then one object, not JSON Lines.
    """
    stripped = text.lstrip("\ufeff \t\r\n")
    if stripped.startswith("["):
        return "array" if _is_json_array(stripped) else None
    if _JSON_OBJECT_START.match(stripped):
        lines = stripped.splitlines()
        first_line = lines[0] if lines else ""
        try:
            if isinstance(json.loads(first_line), dict):
                only_one_line = complete and len([line for line in lines if line.strip()]) == 1
                return "object" if only_one_line else "lines"
        except ValueError:
            pass
        return "object"
    return None


def inspect_file(
    path: Path,
    filename: str | None = None,
    encoding: str | None = None,
    config: LoaderConfig = DEFAULT_LOADER_CONFIG,
) -> FileInfo:
    """Check that the content matches the extension and say what the file is (FR-6.8)."""
    path = Path(path)
    name = filename or path.name
    extension = Path(name).suffix.lower()
    size = path.stat().st_size

    if size == 0:
        raise LoadError("empty_file", f"'{name}' is empty.")
    if size > config.max_file_bytes:
        raise LoadError("file_too_large", f"'{name}' is {size / 1024 ** 2:.0f} MB; the limit per file is "
                                          f"{config.max_file_bytes / 1024 ** 2:.0f} MB.")
    if extension not in SUPPORTED_EXTENSIONS:
        shown = extension or "(none)"
        raise LoadError("unsupported_extension", f"Files of type {shown} are not supported. "
                                                 f"Supported formats: {SUPPORTED_NAMES}.")

    with open(path, "rb") as handle:
        head = handle.read(config.sniff_bytes)

    # ---- containers and binaries first -------------------------------------------
    if head.startswith(_ZIP_SIGNATURES):
        what, total, entries = inspect_zip(path, config)
        if what == "xlsx":
            if extension != ".xlsx":
                raise LoadError("extension_mismatch", f"'{name}' is an Excel workbook (.xlsx) saved with the "
                                                      f"extension {extension}. Rename it to .xlsx.")
            check_xlsx_is_safe(total, entries, path, config)
            return FileInfo("xlsx", extension)
        raise LoadError("unsupported_content", f"'{name}' is {what}, not a dataset file. "
                                               f"Supported formats: {SUPPORTED_NAMES}.")
    if head.startswith(_OLE2):
        if extension == ".xls":
            return FileInfo("xls", extension)
        raise LoadError("extension_mismatch", f"'{name}' looks like an old Excel (.xls) file or a protected "
                                              "Office document, but its extension is " f"{extension}.")
    label = identify_binary(head)
    if label:
        raise LoadError("unsupported_content", f"'{name}' is {label}, not a dataset file. "
                                               f"Supported formats: {SUPPORTED_NAMES}.")
    if extension in (".xlsx", ".xls"):
        raise LoadError("extension_mismatch", f"'{name}' has the extension {extension} but it is not an Excel "
                                              "workbook (its content is text or an unknown format).")

    # ---- text files ---------------------------------------------------------------------------
    found = detect_encoding(path, config) if not encoding else resolve_encoding(path, encoding, config)
    text, complete = _read_text_sample(path, found.name, config.sniff_bytes)
    json_shape = peek_json(text, complete)
    warnings: list[str] = []

    if extension in (".csv", ".tsv"):
        if json_shape:
            raise LoadError("extension_mismatch", f"'{name}' looks like JSON, not {extension[1:].upper()}. "
                                                  "Rename it to .json or .jsonl.")
        return FileInfo(extension[1:], extension, found, warnings)

    # JSON family: .json and .jsonl may be swapped without harm, only a warning
    if json_shape is None:
        raise LoadError("extension_mismatch", f"'{name}' has the extension {extension} but its content is not "
                                              "JSON. Check the file or rename it to .csv.")
    if extension == ".json":
        if json_shape == "lines":
            warnings.append("The file has one JSON object per line, so it is read as JSON Lines.")
            return FileInfo("jsonl", extension, found, warnings)
        return FileInfo("json", extension, found, warnings)          # a lone object is refused by the reader

    # .jsonl
    if json_shape == "array":
        warnings.append("The file is a JSON array, so it is read as JSON, not as JSON Lines.")
        return FileInfo("json", extension, found, warnings)
    first_line = text.lstrip("\ufeff \t\r\n").splitlines()[0]
    if json_shape == "object" and not first_line.rstrip().endswith("}"):          # a pretty-printed object
        warnings.append("The file is a single JSON object, not JSON Lines, so it is read as JSON.")
        return FileInfo("json", extension, found, warnings)
    return FileInfo("jsonl", extension, found, warnings)


# ======================================================================================
# Delimiter
# ======================================================================================


def detect_delimiter(
    path: Path,
    encoding: str,
    extension: str = ".csv",
    config: LoaderConfig = DEFAULT_LOADER_CONFIG,
) -> DelimiterResult:
    """The separator that splits the sampled rows into the same number of fields (quotes respected)."""
    sample, complete = _read_text_sample(path, encoding, config.delimiter_sample_bytes)
    if not complete and "\n" in sample:
        sample = sample[: sample.rfind("\n") + 1]          # drop the last, possibly cut, row

    csv.field_size_limit(1 << 24)
    prefer_tab = extension == ".tsv"
    best = None
    for delimiter in config.delimiters:
        try:
            rows = [r for r in csv.reader(io.StringIO(sample), delimiter=delimiter, quotechar='"') if r]
        except csv.Error:
            continue
        rows = rows[: config.delimiter_sample_rows]
        if not rows:
            continue
        counts = Counter(len(r) for r in rows)
        fields = max(counts, key=lambda n: (counts[n], n))
        if fields < 2:
            continue
        consistency = counts[fields] / len(rows)
        rank = (consistency, delimiter == "\t" and prefer_tab, fields)       # a .tsv prefers tab on a tie
        if best is None or rank > best[0]:
            best = (rank, delimiter, fields, consistency)

    if best is None:
        return DelimiterResult(",", "no separator found: read as a single column", 1, 1.0)
    _, delimiter, fields, consistency = best
    names = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}
    return DelimiterResult(delimiter, f"{names.get(delimiter, repr(delimiter))}: {fields} fields in "
                                      f"{consistency:.0%} of the rows", fields, consistency)


DELIMITER_NAMES = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|", "\\t": "\t"}


def normalize_delimiter(value: str | None) -> str | None:
    """Accepts a character or a name ('semicolon', 'tab'); rejects anything that is not one character."""
    if value is None or value == "":
        return None
    value = DELIMITER_NAMES.get(value.lower(), value) if len(value) > 1 else value
    if len(value) != 1 or value in ('"', "\n", "\r"):
        raise LoadError("invalid_delimiter", "The delimiter must be a single character such as , ; | or a tab.")
    return value
