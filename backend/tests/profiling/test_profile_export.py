import csv
import io
import json

import pandas as pd
import pytest

from app.profiling import (
    ColumnType, profile_column, profile_table, round_significant, sanitize_csv_cell,
    summary_csv, summary_frame,
)

T = ColumnType


def sample_table():
    return pd.DataFrame({
        "id": ["1", "2", "3", "4", "5", "6"],
        "name": ["Ana", "Marko", "Ivana", "Petar", "Luka", "Marija"],
        "age": ["34", "29", "41", "", "52", "38"],
        "salary": ["1.234,50", "2.100,00", "1.800,75", "2.500,00", "", "1.950,25"],
        "joined": ["05.03.2021", "11.07.2019", "01.02.2020", "28.12.2018", "15.05.2022", "09.09.2021"],
        "active": ["yes", "no", "yes", "yes", "no", "yes"],
        "lat": ["45,1", "45,2", "44,9", "45,0", "45,3", "45,15"],
        "country": ["HR", "HR", "SI", "HR", "IT", "HR"],
    })


def test_profile_table_detects_every_column():
    profile = profile_table(sample_table())
    types = {c.name: c.detection.type for c in profile.columns}
    assert types == {
        "id": T.IDENTIFIER, "name": T.TEXT, "age": T.INTEGER, "salary": T.FLOAT,
        "joined": T.DATETIME, "active": T.BOOLEAN, "lat": T.LATITUDE, "country": T.CATEGORICAL,
    }
    assert [c.position for c in profile.columns] == list(range(8))
    assert profile.column("salary").stats["max"] == 2500.0


def test_profile_to_dict_is_json_serialisable_and_stable():
    profile = profile_table(sample_table())
    data = profile.to_dict()
    text = json.dumps(data, allow_nan=False)
    assert json.loads(text) == data
    assert data["columns"][2]["detected_type"] == "integer"
    assert data["table"]["row_count"] == 6


def test_overrides_are_applied_and_reported():
    profile = profile_table(sample_table(), overrides={"age": "text", "id": T.INTEGER})
    age, ident = profile.column("age"), profile.column("id")
    assert age.detection.type == T.TEXT and age.detection.overridden
    assert ident.detection.type == T.INTEGER and "mean" in ident.stats


def test_override_for_a_missing_column_is_ignored():
    profile = profile_table(sample_table(), overrides={"does_not_exist": "text"})
    assert len(profile.columns) == 8


def test_repeated_column_names_are_profiled_by_position():
    df = pd.DataFrame([["1", "x"], ["2", "y"], ["3", "x"]], columns=["a", "a"])
    profile = profile_table(df)
    assert len(profile.columns) == 2
    assert [c.position for c in profile.columns] == [0, 1]


def test_non_string_column_names():
    df = pd.DataFrame({0: [1, 2, 4], 1: ["a", "b", "a"]})
    assert [c.name for c in profile_table(df).columns] == ["0", "1"]


def test_profile_column_shortcut():
    column = profile_column(pd.Series(["1", "2", "5"], name="n"))
    assert column.name == "n" and column.detection.type == T.INTEGER


def test_profile_does_not_modify_the_input():
    df = sample_table()
    before = df.copy(deep=True)
    profile_table(df)
    pd.testing.assert_frame_equal(df, before)


# ---------------------------------------------------------------- summary table / CSV
def test_summary_frame_has_one_row_per_column():
    frame = summary_frame(profile_table(sample_table()))
    assert list(frame["column"]) == ["id", "name", "age", "salary", "joined", "active", "lat", "country"]
    assert frame.loc[frame["column"] == "salary", "mean"].iloc[0] == pytest.approx(1917.0, rel=1e-3)


def test_summary_csv_round_trips():
    text = summary_csv(profile_table(sample_table()))
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 8
    by_name = {r["column"]: r for r in rows}
    assert by_name["age"]["type"] == "integer" and by_name["age"]["min"] == "29"       # integers stay integers
    assert by_name["joined"]["min"].startswith("2018-12-28")
    assert by_name["salary"]["std"] != ""                                              # raw values by default


def test_summary_can_use_four_significant_digits():
    rows = list(csv.DictReader(io.StringIO(summary_csv(profile_table(sample_table()), significant_digits=4))))
    salary = {r["column"]: r for r in rows}["salary"]
    assert float(salary["mean"]) == 1917.0 and float(salary["std"]) == 462.0


@pytest.mark.parametrize(
    "value, digits, expected",
    [
        (1234.5678, 4, 1235.0),
        (0.000123456, 4, 0.0001235),
        (123456.0, 4, 123500.0),
        (1234, 4, 1234),                    # short integers are untouched
        (12346, 4, 12350.0),
        (-0.00098765, 3, -0.000988),
        (0.0, 4, 0.0),
        (True, 4, True),
        ("text", 4, "text"),
        (None, 4, None),
    ],
)
def test_round_significant(value, digits, expected):
    result = round_significant(value, digits)
    if isinstance(expected, float):
        assert result == pytest.approx(expected)
    else:
        assert result == expected


@pytest.mark.parametrize("value", ["=SUM(A1:A9)", "+1+1", "-2+3", "@cmd", "\tx", "\rx"])
def test_formula_injection_is_neutralised(value):
    assert sanitize_csv_cell(value) == "'" + value


@pytest.mark.parametrize("value", ["normal", "a=b", "", -5, 3.5, None])
def test_safe_values_are_not_changed(value):
    assert sanitize_csv_cell(value) == value


def test_csv_export_quotes_dangerous_text_but_not_numbers():
    df = pd.DataFrame({
        "=bad": ["=HYPERLINK(1)", "=HYPERLINK(1)", "ok", "ok"] * 3,
        "n": ["-5", "-6", "-7", "-8"] * 3,
    })
    text = summary_csv(profile_table(df))
    rows = {r["column"]: r for r in csv.DictReader(io.StringIO(text))}
    assert "'=bad" in rows                                    # the column name is neutralised
    assert rows["'=bad"]["most_frequent"].startswith("'=HYPERLINK")
    assert rows["n"]["min"] == "-8"                           # negative numbers are NOT prefixed
