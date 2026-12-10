"""Reading CSV and TSV files: encodings, delimiters, quotes, bad rows, chunking and sampling."""
import codecs

import pytest
from file_factory import Workspace

from app.ingest import LoaderConfig, LoadError, load_file


def load(content, name="data.csv", **kwargs):
    with Workspace() as ws:
        return load_file(ws.write(name, content), name, **kwargs)


def frame_of(content, name="data.csv", **kwargs):
    return load(content, name, **kwargs).tables[0].frame


# ---------------------------------------------------------------- basics
def test_basic_csv():
    result = load("id,name,age\n1,Ana,30\n2,Marko,25\n")
    table = result.tables[0]
    assert result.kind == "csv" and result.encoding == "utf-8" and result.delimiter == ","
    assert table.name == "data" and table.total_rows == 2 and not table.sampled
    assert list(table.frame.columns) == ["id", "name", "age"]
    assert table.frame.iloc[0].tolist() == ["1", "Ana", "30"]


def test_everything_is_read_as_text_so_nothing_is_lost():
    frame = frame_of("zip,amount,flag\n01234,1.50,TRUE\n00099,007,NA\n,3,\n")
    assert frame["zip"].tolist() == ["01234", "00099", ""]               # leading zeros survive
    assert frame["amount"].tolist() == ["1.50", "007", "3"]
    assert frame["flag"].tolist() == ["TRUE", "NA", ""]                  # "NA" stays a value; blank stays ""
    assert all(dtype == object or str(dtype) in ("str", "string") for dtype in frame.dtypes)


def test_whitespace_in_cells_is_preserved_for_the_quality_report():
    frame = frame_of("a,b\n x ,y \n")
    assert frame.iloc[0].tolist() == [" x ", "y "]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_line_endings(newline):
    frame = frame_of(newline.join(["a,b", "1,2", "3,4", ""]))
    assert frame.shape == (2, 2) and frame.iloc[1].tolist() == ["3", "4"]


def test_blank_lines_are_skipped():
    assert frame_of("a,b\n\n1,2\n\n\n3,4\n\n").shape == (2, 2)


def test_header_only_file():
    table = load("a,b,c\n").tables[0]
    assert table.frame.shape == (0, 3) and table.total_rows == 0
    assert list(table.frame.columns) == ["a", "b", "c"] and "no rows" in table.warnings[0]


def test_file_with_only_blank_lines():
    with pytest.raises(LoadError) as error:
        load("\n\n\n")
    assert error.value.code in ("empty_file", "malformed_csv")


def test_empty_header_cells_and_repeated_names():
    frame = frame_of("a,,a,b\n1,2,3,4\n")
    assert len(frame.columns) == 4 and frame.iloc[0].tolist() == ["1", "2", "3", "4"]
    assert frame.columns[1].startswith("Unnamed")


def test_a_trailing_delimiter_makes_an_unnamed_last_column():
    frame = frame_of("a,b,\n1,2,\n3,4,\n")
    assert frame.shape == (2, 3) and frame.iloc[0].tolist() == ["1", "2", ""]


# ---------------------------------------------------------------- quotes
def test_quoted_fields_with_delimiters_quotes_and_line_breaks():
    content = 'id,note\n1,"Zagreb, Croatia"\n2,"She said ""hi"""\n3,"line one\nline two"\n'
    frame = frame_of(content)
    assert frame["note"].tolist() == ["Zagreb, Croatia", 'She said "hi"', "line one\nline two"]


def test_an_unterminated_quote_is_a_clear_error():
    with pytest.raises(LoadError) as error:
        load('a,b\n1,"never closed\n2,3\n')
    assert error.value.code == "malformed_csv" and "quoted field" in error.value.message


# ---------------------------------------------------------------- encodings
@pytest.mark.parametrize(
    "encoding, name",
    [("utf-8", "utf-8"), ("utf-8-sig", "utf-8-sig"), ("utf-16", "utf-16"), ("cp1250", "cp1250")],
)
def test_croatian_text_in_every_encoding(encoding, name):
    text = "grad;država\nŠibenik;Hrvatska\nČakovec;Hrvatska\nĐakovo;Hrvatska\nŽminj;Hrvatska\n"
    result = load(text.encode(encoding))
    assert result.encoding == name
    assert result.tables[0].frame["grad"].tolist() == ["Šibenik", "Čakovec", "Đakovo", "Žminj"]
    assert list(result.tables[0].frame.columns) == ["grad", "država"]


def test_the_byte_order_mark_does_not_end_up_in_the_first_column_name():
    for encoding in ("utf-8-sig", "utf-16"):
        assert list(frame_of("id,name\n1,Ana\n".encode(encoding)).columns) == ["id", "name"]
    assert list(frame_of(codecs.BOM_UTF8 + b"id,name\n1,Ana\n", encoding="utf-8").columns) == ["id", "name"]


def test_latin_1():
    assert frame_of("name\ncafé\n".encode("latin-1")).iloc[0, 0] == "café"


def test_user_can_override_the_encoding_and_a_wrong_one_is_an_error():
    content = "ime\nĐurđica\n".encode("cp1250")
    assert load(content, encoding="windows-1250").tables[0].frame.iloc[0, 0] == "Đurđica"
    with pytest.raises(LoadError) as error:
        load(content, encoding="utf-8")
    assert error.value.code == "encoding_mismatch"


# ---------------------------------------------------------------- delimiters
@pytest.mark.parametrize("delimiter, text", [(";", "a;b;c\n1;2;3\n"), ("\t", "a\tb\tc\n1\t2\t3\n"), ("|", "a|b|c\n1|2|3\n")])
def test_detected_delimiters(delimiter, text):
    result = load(text)
    assert result.delimiter == delimiter and result.tables[0].frame.shape == (1, 3)


def test_tsv_files_use_tab():
    result = load("a\tb\n1\t2\n", "data.tsv")
    assert result.kind == "tsv" and result.delimiter == "\t"


def test_a_single_column_tsv_still_uses_tab():
    assert load("name\nAna\n", "data.tsv").delimiter == "\t"


def test_the_delimiter_can_be_overridden_by_character_or_name():
    text = "a;b,c\n1;2,3\n"
    assert frame_of(text, delimiter=",").shape == (1, 2) and list(frame_of(text, delimiter=",").columns) == ["a;b", "c"]
    assert list(frame_of(text, delimiter="semicolon").columns) == ["a", "b,c"]
    assert load(text, delimiter="semicolon").delimiter_reason == "chosen by the user"
    with pytest.raises(LoadError):
        load(text, delimiter="ab")


def test_decimal_comma_files_keep_their_numbers_intact():
    frame = frame_of("name;price\n" + "".join(f"item{i};{i},25\n" for i in range(50)))
    assert frame.shape == (50, 2) and frame["price"].iloc[3] == "3,25"


# ---------------------------------------------------------------- damaged rows
def test_rows_with_too_few_fields_are_padded_with_missing_values():
    frame = frame_of("a,b,c\n1,2,3\n4,5\n6\n")
    assert frame.shape == (3, 3)
    assert frame.iloc[1, 2] in ("", None) or frame.iloc[1, 2] != frame.iloc[1, 2]


def test_rows_with_too_many_fields_are_skipped_and_reported():
    content = "a,b\n1,2\n3,4,5,6\n7,8\n9,10,11\n12,13\n"
    table = load(content).tables[0]
    assert table.frame["a"].tolist() == ["1", "7", "12"]
    assert "2 rows with more fields than the header were skipped" in table.warnings[0]
    assert "3,4,5,6" in table.warnings[0]


def test_a_header_with_fewer_names_than_the_rows_does_not_lose_the_first_column():
    table = load("a,b\n1,2,3\n4,5,6\n").tables[0]
    assert list(table.frame.columns) == ["a", "b", "Unnamed: 2"]
    assert table.frame.values.tolist() == [["1", "2", "3"], ["4", "5", "6"]]
    assert "fewer names" in table.warnings[0]


def test_bad_rows_are_reported_with_their_line_number():
    table = load("a,b\n1,2\n3,4\n5,6,7\n8,9\n").tables[0]
    assert "at line 4" in table.warnings[0] and table.frame["a"].tolist() == ["1", "3", "8"]


def test_bad_rows_can_be_made_an_error():
    with pytest.raises(LoadError) as error:
        load("a,b\n1,2\n3,4,5\n", config=LoaderConfig(skip_bad_lines=False))
    assert error.value.code == "malformed_csv" and "Line 3" in error.value.message


def test_too_many_columns():
    header = ",".join(f"c{i}" for i in range(60))
    with pytest.raises(LoadError) as error:
        load(header + "\n" + ",".join("1" for _ in range(60)) + "\n", config=LoaderConfig(max_columns=50))
    assert error.value.code == "too_many_columns"


# ---------------------------------------------------------------- chunks and sampling
def big_csv(rows):
    return "id,value,label\n" + "".join(f"{i},{i * 3},row{i}\n" for i in range(rows))


def test_reading_in_small_chunks_gives_the_same_table():
    content = big_csv(1000)
    whole = frame_of(content)
    chunked = frame_of(content, config=LoaderConfig(chunk_rows=37))
    assert whole.equals(chunked) and len(whole) == 1000


def test_tables_above_the_row_limit_are_sampled():
    table = load(big_csv(1000), config=LoaderConfig(max_rows=100, chunk_rows=64)).tables[0]
    assert table.sampled and table.total_rows == 1000 and table.sample_rows == 100
    ids = table.frame["id"].astype(int).tolist()
    assert ids == sorted(ids) and len(set(ids)) == 100                   # original order, distinct rows
    assert all(row == f"row{i}" for i, row in zip(ids, table.frame["label"]))
    assert table.frame["value"].astype(int).tolist() == [i * 3 for i in ids]    # rows stay intact


def test_the_sample_is_reproducible_and_does_not_depend_on_the_chunk_size():
    config_a = LoaderConfig(max_rows=100, chunk_rows=64)
    config_b = LoaderConfig(max_rows=100, chunk_rows=500)
    a = frame_of(big_csv(1000), config=config_a)
    assert a.equals(frame_of(big_csv(1000), config=config_a))
    assert a.equals(frame_of(big_csv(1000), config=config_b))
    other_seed = frame_of(big_csv(1000), config=LoaderConfig(max_rows=100, chunk_rows=64, sample_seed=9))
    assert not a.equals(other_seed)


def test_exactly_at_the_limit_is_not_sampled():
    table = load(big_csv(100), config=LoaderConfig(max_rows=100)).tables[0]
    assert not table.sampled and table.total_rows == 100


def test_sampling_also_works_after_skipping_bad_lines():
    content = "a,b\n" + "".join(f"{i},{i}\n" if i % 10 else f"{i},{i},extra\n" for i in range(500))
    table = load(content, config=LoaderConfig(max_rows=50, chunk_rows=100)).tables[0]
    assert table.sampled and table.sample_rows == 50 and table.total_rows == 450
    assert "50 rows with more fields" in table.warnings[0]


def test_load_info_is_json_safe():
    import json
    info = load("a;b\n1;2\n").info()
    json.dumps(info, allow_nan=False)
    assert info["delimiter"] == ";" and info["tables"][0]["rows"] == 1
