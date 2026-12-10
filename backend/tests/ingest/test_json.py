"""JSON (array of objects) and JSON Lines: streaming parser, flattening, errors, sampling."""
import json

import pytest
from file_factory import Workspace

from app.ingest import LoaderConfig, LoadError, load_file, readers


def load(content, name="data.json", **kwargs):
    with Workspace() as ws:
        return load_file(ws.write(name, content), name, **kwargs)


def table_of(content, name="data.json", **kwargs):
    return load(content, name, **kwargs).tables[0]


def fails(content, code, name="data.json", **kwargs):
    with pytest.raises(LoadError) as error:
        load(content, name, **kwargs)
    assert error.value.code == code, error.value.message
    return error.value.message


RECORDS = [{"id": 1, "name": "Ana", "score": 1.5, "ok": True}, {"id": 2, "name": "Marko", "score": 2.5, "ok": False},
           {"id": 3, "name": "Iva", "score": None, "ok": True}]


# ---------------------------------------------------------------- JSON array
def test_array_of_objects():
    table = table_of(json.dumps(RECORDS))
    assert table.name == "data" and table.total_rows == 3 and not table.sampled
    assert list(table.frame.columns) == ["id", "name", "score", "ok"]
    assert table.frame["id"].tolist() == [1, 2, 3] and table.frame["ok"].tolist() == [True, False, True]
    assert table.frame["name"].tolist() == ["Ana", "Marko", "Iva"]


def test_json_types_are_kept_so_the_profiler_sees_real_numbers():
    frame = table_of(json.dumps(RECORDS)).frame
    assert str(frame["id"].dtype) == "int64" and str(frame["ok"].dtype) == "bool"
    assert frame["score"].isna().tolist() == [False, False, True]


def test_pretty_printed_and_whitespace_variants():
    pretty = json.dumps(RECORDS, indent=4)
    assert table_of(pretty).total_rows == 3
    assert table_of("  \n\t" + json.dumps(RECORDS) + "\n\n  ").total_rows == 3
    assert table_of("[{ \"a\" : 1 } , \n { \"a\" : 2 }]").total_rows == 2


def test_missing_keys_become_missing_values_and_columns_keep_first_seen_order():
    frame = table_of('[{"a": 1}, {"b": "x"}, {"a": 3, "c": true}]').frame
    assert list(frame.columns) == ["a", "b", "c"] and frame["a"].isna().tolist() == [False, True, False]


def test_nested_objects_are_flattened_and_lists_kept_as_text():
    content = json.dumps([{"id": 1, "address": {"city": "Pula", "geo": {"lat": 44.87, "lon": 13.85}},
                           "tags": ["a", "b"], "meta": {}}])
    row = table_of(content).frame.iloc[0].to_dict()
    assert row["address.city"] == "Pula" and row["address.geo.lat"] == 44.87
    assert row["tags"] == '["a","b"]' and row["meta"] == "{}"


def test_unicode_and_escapes():
    frame = table_of(json.dumps([{"grad": "Đakovo", "note": "a\nb\t\"q\"", "emoji": "🙂"}], ensure_ascii=False)).frame
    assert frame.iloc[0].tolist() == ["Đakovo", 'a\nb\t"q"', "🙂"]
    escaped = table_of('[{"grad": "\\u0110akovo"}]').frame
    assert escaped.iloc[0, 0] == "Đakovo"


def test_other_encodings():
    text = json.dumps([{"grad": "Šibenik"}], ensure_ascii=False)
    assert table_of(text.encode("utf-16")).frame.iloc[0, 0] == "Šibenik"
    assert table_of(text.encode("utf-8-sig")).frame.iloc[0, 0] == "Šibenik"


def test_mixed_types_in_a_column_stay_as_they_are():
    frame = table_of('[{"v": 1}, {"v": "two"}, {"v": 3.5}, {"v": null}]').frame
    assert frame["v"].tolist()[:3] == [1, "two", 3.5]


def test_empty_array():
    table = table_of("[]")
    assert table.total_rows == 0 and table.frame.shape == (0, 0) and "no records" in table.warnings[0]


def test_very_large_numbers_and_special_floats():
    frame = table_of('[{"big": 12345678901234567890, "small": 1e-300, "neg": -0.0}]').frame
    assert frame.iloc[0]["big"] == 12345678901234567890 and frame.iloc[0]["small"] == 1e-300


# ---------------------------------------------------------------- the streaming parser at chunk boundaries
def test_objects_that_straddle_the_read_buffer_boundary():
    records = [{"id": i, "text": "x" * (i % 17), "nested": {"k": [i, i + 1]}} for i in range(300)]
    content = json.dumps(records, indent=1)
    reference = table_of(content).frame
    original = readers._READ_CHARS
    try:
        for size in (7, 64, 100, 1000):
            readers._READ_CHARS = size
            frame = table_of(content).frame
            assert frame.equals(reference), size
    finally:
        readers._READ_CHARS = original
    assert len(reference) == 300


def test_a_long_string_longer_than_the_buffer():
    records = [{"id": 1, "blob": "y" * 5000}, {"id": 2, "blob": "z"}]
    original = readers._READ_CHARS
    try:
        readers._READ_CHARS = 100
        frame = table_of(json.dumps(records)).frame
    finally:
        readers._READ_CHARS = original
    assert len(frame.iloc[0]["blob"]) == 5000 and frame["id"].tolist() == [1, 2]


def test_one_object_larger_than_the_limit_is_an_error():
    """The limit stops the parser from reading on and on to complete one enormous object."""
    huge = json.dumps([{"blob": "q" * 5000}])
    original = readers._READ_CHARS
    try:
        readers._READ_CHARS = 100                                   # force the object to arrive in small pieces
        message = fails(huge, "malformed_json", config=LoaderConfig(max_json_value_chars=1000))
    finally:
        readers._READ_CHARS = original
    assert "Item 1" in message
    assert table_of(huge).total_rows == 1                           # with the default limit it loads fine


# ---------------------------------------------------------------- invalid JSON
@pytest.mark.parametrize(
    "content, code, hint",
    [
        ('{"a": 1}', "not_array_of_objects", "array of objects"),
        ('{\n "data": [{"a": 1}]\n}', "not_array_of_objects", "array of objects"),
        ("[1, 2, 3]", "not_array_of_objects", "Item 1 is not an object"),
        ('[{"a": 1}, 2]', "not_array_of_objects", "Item 2 is not an object"),
        ('[{"a": 1}, "text"]', "not_array_of_objects", "Item 2"),
        ('[{"a": 1} {"a": 2}]', "malformed_json", "Expected ','"),
        ('[{"a": 1},]', "not_array_of_objects", "Item 2"),
        ('[{"a": 1},, {"a": 2}]', "not_array_of_objects", "Item 2"),
        ('[{"a": 1}, {"a": }]', "malformed_json", "Item 2 is not valid JSON"),
        ('[{"a": 1}, {"a": "unclosed}]', "malformed_json", "Item 2"),
        ('[{"a": 1}', "malformed_json", "not closed"),
        ('[{"a": 1}] trailing', "malformed_json", "after the closing"),
        ('[{"a": 1}]]', "malformed_json", "after the closing"),
        ('[{"a": 1}, {"a": 2}', "malformed_json", "not closed"),
    ],
)
def test_invalid_json_gives_a_clear_error(content, code, hint):
    assert hint in fails(content, code)


def test_the_position_of_the_bad_item_is_reported_in_a_long_file():
    records = [json.dumps({"id": i}) for i in range(500)]
    records[321] = '{"id": 321,, }'
    message = fails("[" + ",".join(records) + "]", "malformed_json")
    assert "Item 322" in message


# ---------------------------------------------------------------- JSON Lines
def test_json_lines():
    content = "\n".join(json.dumps(r) for r in RECORDS) + "\n"
    result = load(content, "data.jsonl")
    assert result.kind == "jsonl" and result.tables[0].total_rows == 3
    assert result.tables[0].frame["name"].tolist() == ["Ana", "Marko", "Iva"]


def test_json_lines_blank_lines_bom_and_crlf():
    content = '\ufeff{"a": 1}\r\n\r\n{"a": 2}\r\n   \r\n{"a": 3}\r\n'
    assert table_of(content, "data.jsonl").frame["a"].tolist() == [1, 2, 3]


def test_json_lines_errors_name_the_line():
    assert "Line 3" in fails('{"a": 1}\n{"a": 2}\n{"a": oops}\n', "malformed_json", "data.jsonl")
    assert "Line 2 is not a JSON object" in fails('{"a": 1}\n[1, 2]\n', "not_array_of_objects", "data.jsonl")
    assert "Line 2" in fails('{"a": 1}\n42\n', "not_array_of_objects", "data.jsonl")


def test_a_json_file_with_one_object_per_line_is_read_as_json_lines():
    result = load('{"a": 1}\n{"a": 2}\n', "data.json")
    assert result.kind == "jsonl" and result.tables[0].total_rows == 2 and result.warnings


def test_a_single_object_in_a_json_file_is_not_a_dataset():
    assert "array of objects" in fails('{"a": 1, "b": 2}', "not_array_of_objects")
    assert "array of objects" in fails('{\n  "a": 1\n}', "not_array_of_objects")


def test_a_single_record_is_fine_in_a_jsonl_file():
    result = load('{"a": 1, "b": 2}', "data.jsonl")
    assert result.kind == "jsonl" and result.tables[0].total_rows == 1


def test_a_json_array_saved_as_jsonl():
    result = load(json.dumps(RECORDS), "data.jsonl")
    assert result.kind == "json" and result.tables[0].total_rows == 3 and result.warnings


# ---------------------------------------------------------------- sampling and limits
def many_records(n):
    return [{"id": i, "value": i * 2, "label": f"row{i}"} for i in range(n)]


@pytest.mark.parametrize("name, writer", [("data.json", lambda r: json.dumps(r)),
                                          ("data.jsonl", lambda r: "\n".join(json.dumps(x) for x in r))])
def test_large_json_is_sampled(name, writer):
    config = LoaderConfig(max_rows=200, chunk_rows=128)
    table = table_of(writer(many_records(2000)), name, config=config)
    assert table.sampled and table.total_rows == 2000 and table.sample_rows == 200
    ids = table.frame["id"].tolist()
    assert ids == sorted(ids) and len(set(ids)) == 200
    assert table.frame["value"].tolist() == [i * 2 for i in ids]
    again = table_of(writer(many_records(2000)), name, config=config)
    assert again.frame.equals(table.frame)


def test_chunk_size_does_not_change_the_result():
    content = json.dumps(many_records(900))
    a = table_of(content, config=LoaderConfig(chunk_rows=50)).frame
    b = table_of(content, config=LoaderConfig(chunk_rows=900)).frame
    assert a.equals(b)


def test_too_many_distinct_keys():
    records = [{f"k{i}_{j}": 1 for j in range(30)} for i in range(5)]
    fails(json.dumps(records), "too_many_columns", config=LoaderConfig(max_columns=50))


def test_keys_that_look_like_dotted_paths_do_not_clash_with_flattening():
    frame = table_of('[{"a": {"b": 1}, "c.d": 2}]').frame
    assert sorted(frame.columns) == ["a.b", "c.d"]
