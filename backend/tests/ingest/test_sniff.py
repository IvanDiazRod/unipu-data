"""Recognising files by content: types, encodings, delimiters (FR-6.5, FR-6.8)."""
import codecs

import pytest
from file_factory import ELF, EXE, GZIP, OLE2, PDF, PNG, SQLITE, Workspace, xlsx_bytes, zip_bytes

from app.ingest.config import LoaderConfig
from app.ingest.errors import LoadError
from app.ingest.sniff import (
    detect_delimiter, detect_encoding, inspect_file, normalize_delimiter, resolve_encoding,
)

CSV = "id,name\n1,Ana\n2,Marko\n"


def fails(path, code, filename=None, **kwargs):
    with pytest.raises(LoadError) as error:
        inspect_file(path, filename, **kwargs)
    assert error.value.code == code, error.value.message
    return error.value.message


# ---------------------------------------------------------------- binaries renamed as datasets (F06 acceptance)
@pytest.mark.parametrize(
    "content, label",
    [(EXE, "Windows program"), (PNG, "PNG image"), (PDF, "PDF document"), (GZIP, "gzip"),
     (SQLITE, "SQLite database"), (ELF, "Linux program")],
)
@pytest.mark.parametrize("extension", [".csv", ".json", ".xlsx"])
def test_renamed_binaries_are_rejected_with_a_clear_message(content, label, extension):
    with Workspace() as ws:
        message = fails(ws.write("report" + extension, content), "unsupported_content")
        assert label in message and "not a dataset file" in message and "Supported formats" in message


def test_a_renamed_exe_is_rejected():
    """F06 acceptance: a renamed .exe is rejected."""
    with Workspace() as ws:
        message = fails(ws.write("data.csv", EXE), "unsupported_content")
        assert "Windows program" in message


def test_text_that_merely_starts_like_a_signature_is_not_rejected():
    for header in ("MZ,Name\n1,a\n", "PAR1,x\n1,2\n", "BZh,y\n3,4\n", "id,z\n5,6\n"):
        with Workspace() as ws:
            assert inspect_file(ws.write("data.csv", header)).kind == "csv", header


def test_unknown_binary_with_text_extension():
    with Workspace() as ws:
        fails(ws.write("data.csv", b"\x01\x02\x00\x03" * 200), "binary_file")
        fails(ws.write("b.csv", b"abc\x00def\x00" * 100), "binary_file")
        fails(ws.write("c.csv", bytes(range(1, 9)) * 100), "binary_file")             # no NUL bytes at all


# ---------------------------------------------------------------- Excel and zip containers
def test_a_real_xlsx_is_recognised():
    with Workspace() as ws:
        assert inspect_file(ws.write("book.xlsx", xlsx_bytes({"A": [["x"], [1]]}))).kind == "xlsx"


def test_an_xlsx_with_the_wrong_extension():
    with Workspace() as ws:
        message = fails(ws.write("book.csv", xlsx_bytes({"A": [["x"], [1]]})), "extension_mismatch")
        assert "Excel workbook" in message and "Rename it to .xlsx" in message


@pytest.mark.parametrize(
    "entries, label",
    [({"word/document.xml": b"<x/>", "[Content_Types].xml": b"<x/>"}, "Word document"),
     ({"ppt/presentation.xml": b"<x/>"}, "PowerPoint"),
     ({"a.txt": b"hello"}, "ZIP archive")],
)
def test_other_zip_containers_are_rejected_with_what_they_are(entries, label):
    with Workspace() as ws:
        for extension in (".xlsx", ".csv"):
            message = fails(ws.write("file" + extension, zip_bytes(entries)), "unsupported_content")
            assert label in message


def test_a_damaged_zip():
    with Workspace() as ws:
        fails(ws.write("book.xlsx", b"PK\x03\x04" + b"garbage" * 20), "corrupt_file")


def test_text_saved_as_xlsx():
    with Workspace() as ws:
        message = fails(ws.write("book.xlsx", CSV), "extension_mismatch")
        assert "not an Excel workbook" in message


def test_old_excel_files():
    with Workspace() as ws:
        assert inspect_file(ws.write("old.xls", OLE2)).kind == "xls"
        message = fails(ws.write("old.csv", OLE2), "extension_mismatch")
        assert "old Excel" in message


def test_xlsx_zip_bomb_protection():
    with Workspace() as ws:
        path = ws.write("book.xlsx", xlsx_bytes({"A": [["x"]] + [[i] for i in range(200)]}))
        fails(path, "unsafe_file", config=LoaderConfig(max_xlsx_uncompressed_bytes=500))
        fails(path, "unsafe_file", config=LoaderConfig(max_xlsx_entries=2))
        assert inspect_file(path).kind == "xlsx"


# ---------------------------------------------------------------- extensions and sizes
@pytest.mark.parametrize("name", ["data.txt", "data.exe", "data", "data.xlsm", "data.parquet", "data.csv.gz"])
def test_unsupported_extensions(name):
    with Workspace() as ws:
        message = fails(ws.write(name, CSV), "unsupported_extension")
        assert "Supported formats" in message and "XLSX" in message


def test_extension_is_case_insensitive_and_filename_overrides_the_path():
    with Workspace() as ws:
        path = ws.write("upload-123.bin", CSV)
        assert inspect_file(path, "My Data.CSV").kind == "csv"
        fails(path, "unsupported_extension")                                    # judged by the path name alone


def test_empty_and_oversized_files():
    with Workspace() as ws:
        fails(ws.write("empty.csv", b""), "empty_file")
        message = fails(ws.write("big.csv", "a,b\n" + "1,2\n" * 1000), "file_too_large",
                        config=LoaderConfig(max_file_bytes=100))
        assert "limit per file" in message


# ---------------------------------------------------------------- text families
def test_csv_and_tsv():
    with Workspace() as ws:
        assert inspect_file(ws.write("a.csv", CSV)).kind == "csv"
        assert inspect_file(ws.write("a.tsv", "a\tb\n1\t2\n")).kind == "tsv"


@pytest.mark.parametrize("content", ['[{"a": 1}]', '[\n  {"a": 1}\n]', '{"a": 1}\n{"a": 2}\n', '{\n  "a": 1\n}'])
@pytest.mark.parametrize("extension", [".csv", ".tsv"])
def test_json_saved_as_csv_is_a_mismatch(content, extension):
    with Workspace() as ws:
        message = fails(ws.write("data" + extension, content), "extension_mismatch")
        assert "looks like JSON" in message


def test_csv_headers_that_resemble_json_are_still_csv():
    with Workspace() as ws:
        assert inspect_file(ws.write("a.csv", "{id},name\n1,Ana\n")).kind == "csv"
        assert inspect_file(ws.write("b.csv", "[x],name\n1,Ana\n")).kind == "csv"


def test_json_variants():
    with Workspace() as ws:
        assert inspect_file(ws.write("a.json", '[{"a": 1}, {"a": 2}]')).kind == "json"
        assert inspect_file(ws.write("e.json", "[]")).kind == "json"
        assert inspect_file(ws.write("b.jsonl", '{"a": 1}\n{"a": 2}\n')).kind == "jsonl"
        assert inspect_file(ws.write("o.json", '{\n  "data": [1]\n}')).kind == "json"        # the reader refuses it
        assert inspect_file(ws.write("n.json", "[1, 2, 3]")).kind == "json"                  # JSON, but not objects


def test_json_family_swaps_are_accepted_with_a_warning():
    with Workspace() as ws:
        lines_in_json = inspect_file(ws.write("a.json", '{"a": 1}\n{"a": 2}\n'))
        assert lines_in_json.kind == "jsonl" and "JSON Lines" in lines_in_json.warnings[0]
        array_in_jsonl = inspect_file(ws.write("b.jsonl", '[{"a": 1}]'))
        assert array_in_jsonl.kind == "json" and array_in_jsonl.warnings


@pytest.mark.parametrize("extension", [".json", ".jsonl"])
def test_csv_saved_as_json_is_a_mismatch(extension):
    with Workspace() as ws:
        message = fails(ws.write("data" + extension, CSV), "extension_mismatch")
        assert "not JSON" in message


def test_the_detected_encoding_is_part_of_the_file_info():
    with Workspace() as ws:
        info = inspect_file(ws.write("a.csv", "ime;grad\nAna;Đakovo\n"))
        assert info.encoding.name == "utf-8"


# ---------------------------------------------------------------- encodings
def encoding_of(content: bytes):
    with Workspace() as ws:
        return detect_encoding(ws.write("f.csv", content))


@pytest.mark.parametrize(
    "content, name",
    [
        (b"id,name\n1,Ana\n", "utf-8"),
        ("id,grad\n1,Đakovo\n2,Čakovec\n".encode("utf-8"), "utf-8"),
        (codecs.BOM_UTF8 + b"id,name\n1,Ana\n", "utf-8-sig"),
        (codecs.BOM_UTF16_LE + "id,grad\n1,Đakovo\n".encode("utf-16-le"), "utf-16"),
        (codecs.BOM_UTF16_BE + "id,grad\n1,Đakovo\n".encode("utf-16-be"), "utf-16"),
        ("id,name\n1,Ana\n2,Marko\n".encode("utf-16-le"), "utf-16-le"),
        ("id,name\n1,Ana\n2,Marko\n".encode("utf-16-be"), "utf-16-be"),
        ("id,name\n1,café\n".encode("latin-1"), "latin-1"),
        ("grad\nŠibenik\nČakovec\nĐakovo\nŽminj\nĆuprija\n".encode("cp1250"), "cp1250"),
    ],
)
def test_encoding_detection(content, name):
    assert encoding_of(content).name == name


def test_windows_1250_croatian_text_decodes_correctly():
    original = "grad\nŠibenik\nČakovec\nĐakovo\nŽminj\nĆuprija\n"
    with Workspace() as ws:
        path = ws.write("f.csv", original.encode("cp1250"))
        found = detect_encoding(path)
        assert path.read_bytes().decode(found.name) == original


def test_utf8_is_checked_over_the_whole_file_not_just_the_start():
    content = b"a,b\n" + b"1,2\n" * 600_000 + b"3,caf\xe9\n"                 # > 2 MB of ASCII, then Latin-1
    assert encoding_of(content).name == "latin-1"


def test_utf32_and_binary_data_are_refused():
    with Workspace() as ws:
        with pytest.raises(LoadError) as error:
            detect_encoding(ws.write("f.csv", codecs.BOM_UTF32_LE + b"a\x00\x00\x00"))
        assert error.value.code == "unsupported_encoding"
        with pytest.raises(LoadError) as binary:
            detect_encoding(ws.write("g.csv", b"abc\x00def\x00" * 100))
        assert binary.value.code == "binary_file"


def test_the_user_can_override_the_encoding():
    content = "ime,grad\nAna,Đakovo\n".encode("cp1250")
    with Workspace() as ws:
        path = ws.write("f.csv", content)
        assert resolve_encoding(path, "windows-1250").name == "cp1250"
        assert resolve_encoding(path, "cp1250").reason == "chosen by the user"
        with pytest.raises(LoadError) as wrong:
            resolve_encoding(path, "utf-8")
        assert wrong.value.code == "encoding_mismatch" and "Choose another encoding" in wrong.value.message
        with pytest.raises(LoadError) as unknown:
            resolve_encoding(path, "klingon-9")
        assert unknown.value.code == "unknown_encoding"


def test_utf8_override_on_a_file_with_a_bom_strips_the_bom():
    with Workspace() as ws:
        path = ws.write("f.csv", codecs.BOM_UTF8 + b"id,name\n1,Ana\n")
        assert resolve_encoding(path, "utf-8").name == "utf-8-sig"


# ---------------------------------------------------------------- delimiters
def delimiter_of(text, extension=".csv", encoding="utf-8", **config):
    with Workspace() as ws:
        path = ws.write("f" + extension, text)
        return detect_delimiter(path, encoding, extension, LoaderConfig(**config))


@pytest.mark.parametrize(
    "text, delimiter, columns",
    [
        ("a,b,c\n1,2,3\n4,5,6\n", ",", 3),
        ("a;b;c\n1;2;3\n4;5;6\n", ";", 3),
        ("a\tb\tc\n1\t2\t3\n", "\t", 3),
        ("a|b|c\n1|2|3\n", "|", 3),
        ('name,city\n"Doe, John","Pula, HR"\n"Roe, Jane",Zagreb\n', ",", 2),            # delimiters inside quotes
        ('name;note\nAna;"a;b;c"\nIva;"x;y"\n', ";", 2),
    ],
)
def test_delimiters(text, delimiter, columns):
    found = delimiter_of(text)
    assert found.delimiter == delimiter and found.columns == columns and found.consistency == 1.0


def test_decimal_commas_do_not_fool_the_detection():
    rows = "name;price;qty\n" + "".join(f"item{i};{i},5;{i}\n" for i in range(300))
    found = delimiter_of(rows)
    assert found.delimiter == ";" and found.columns == 3


def test_decimal_commas_in_a_two_column_file():
    rows = "name;price\n" + "".join(f"item{i};{i},25\n" for i in range(2000))
    assert delimiter_of(rows).delimiter == ";"


def test_tsv_prefers_tab_when_it_is_ambiguous():
    text = "a,b\tc,d\n1,2\t3,4\n"
    assert delimiter_of(text, ".tsv").delimiter == "\t"


def test_single_column_file():
    found = delimiter_of("name\nAna\nMarko\n")
    assert found.delimiter == "," and found.columns == 1 and "single column" in found.reason


def test_header_only_and_blank_lines():
    assert delimiter_of("a;b;c\n").delimiter == ";"
    assert delimiter_of("\n\na;b\n\n1;2\n\n").delimiter == ";"


def test_ragged_rows_lower_the_consistency():
    found = delimiter_of("a,b,c\n1,2,3\n4,5\n6,7,8\n9,10,11,12\n")
    assert found.delimiter == "," and 0.5 <= found.consistency < 1.0


def test_multiline_quoted_fields():
    text = 'id,note\n1,"line one\nline two"\n2,"x"\n3,"y\nz"\n'
    found = delimiter_of(text)
    assert found.delimiter == "," and found.columns == 2


def test_a_cut_sample_ignores_the_last_partial_row():
    rows = "a,b,c\n" + "1,2,3\n" * 20000 + "9,9"                      # file ends in a short row; sample is cut
    found = delimiter_of(rows, delimiter_sample_bytes=2000)
    assert found.delimiter == "," and found.consistency == 1.0


@pytest.mark.parametrize("value, expected", [(",", ","), ("semicolon", ";"), ("TAB", "\t"), ("\\t", "\t"),
                                             ("pipe", "|"), (";", ";"), (None, None), ("", None)])
def test_normalize_delimiter(value, expected):
    assert normalize_delimiter(value) == expected


@pytest.mark.parametrize("value", ["ab", '"', "\n", "colon-ish"])
def test_invalid_delimiters(value):
    with pytest.raises(LoadError) as error:
        normalize_delimiter(value)
    assert error.value.code == "invalid_delimiter"
