"""Data quality report (F18, SRS 6.7): every warning, its limits and the score."""
import json

import numpy as np
import pandas as pd
import pytest

from app.profiling import ProfilingConfig, profile_table


def quality(df, config=None, overrides=None):
    kwargs = {} if config is None else {"config": config}
    return profile_table(df, charts=False, correlation=False, overrides=overrides, **kwargs).quality_dict()


def found(report, code, column=None):
    return [w for w in report["warnings"] if w["code"] == code and (column is None or w["column"] == column)]


def ints(n, seed=0, high=1000):
    return [str(v) for v in np.random.default_rng(seed).integers(0, high, n)]


# ---------------------------------------------------------------- missing values (> 20 %)
@pytest.mark.parametrize("missing, flagged", [(0, False), (19, False), (20, False), (21, True), (60, True)])
def test_missing_values_threshold_is_strictly_above_20_percent(missing, flagged):
    values = ints(100)
    for i in range(missing):
        values[i] = ""                                                   # blank cells count as missing
    warnings = found(quality(pd.DataFrame({"x": values})), "missing_values", "x")
    assert bool(warnings) is flagged
    if flagged:
        assert warnings[0]["count"] == missing and warnings[0]["pct"] == pytest.approx(missing)


def test_null_and_blank_cells_both_count_as_missing():
    values = ints(100)
    values[:11], values[11:22] = [None] * 11, [""] * 11
    assert found(quality(pd.DataFrame({"x": values})), "missing_values")[0]["count"] == 22


def test_all_missing_column():
    warnings = found(quality(pd.DataFrame({"x": [None] * 10, "y": ints(10)})), "missing_values", "x")
    assert warnings[0]["count"] == 10 and warnings[0]["pct"] == 100.0


# ---------------------------------------------------------------- duplicate rows
def test_duplicate_rows():
    df = pd.DataFrame({"a": ["x", "y", "x", "x", "z"], "b": ["1", "2", "1", "1", "3"]})
    report = quality(df)
    warning = found(report, "duplicate_rows")[0]
    assert warning["count"] == int(df.duplicated().sum()) == 2
    assert warning["column"] is None and warning["position"] is None
    assert warning["pct"] == pytest.approx(40.0)


def test_no_duplicate_warning_on_unique_rows():
    assert found(quality(pd.DataFrame({"a": ["x", "y", "z"]})), "duplicate_rows") == []


# ---------------------------------------------------------------- constant columns
@pytest.mark.parametrize("values", [["7"] * 20, ["abc"] * 20, ["yes"] * 20, ["7", "7", None, "7", ""]])
def test_constant_column(values):
    assert found(quality(pd.DataFrame({"c": values})), "constant_column", "c")


@pytest.mark.parametrize("values", [["7"], ["7", None, None, ""], ["7", "8", "7", "7"], [None, None, None]])
def test_not_constant(values):
    assert found(quality(pd.DataFrame({"c": values})), "constant_column") == []


def test_constant_count_is_the_number_of_non_missing_values():
    warning = found(quality(pd.DataFrame({"c": ["a"] * 30 + [None] * 10})), "constant_column")[0]
    assert warning["count"] == 30


# ---------------------------------------------------------------- mixed types (> 5 % not matching)
def mixed_column(numbers, texts, seed=1):
    rng = np.random.default_rng(seed)
    values = [str(v) for v in rng.integers(0, 40, numbers)] + ["n/a", "unknown", "?", "none"] * (texts // 4)
    return pd.Series(rng.permutation(values))


def test_numbers_mixed_with_text_are_flagged():
    report = quality(pd.DataFrame({"x": mixed_column(80, 20)}))
    warning = found(report, "mixed_types", "x")[0]
    assert warning["details"]["dominant"] == "numeric"
    assert warning["count"] == pytest.approx(20, abs=1) and warning["pct"] == pytest.approx(20, abs=1)


@pytest.mark.parametrize("numbers, texts, flagged", [(96, 4, False), (95, 5, False), (94, 6, True)])
def test_the_5_percent_boundary(numbers, texts, flagged):
    values = ints(numbers, high=900) + ["n/a"] * texts
    # 95 numeric + 5 text: still an Integer column (the type rule needs 95 %), 5 % invalid is not "more than 5 %"
    assert bool(found(quality(pd.DataFrame({"x": values})), "mixed_types")) is flagged


def test_a_typed_column_with_a_few_invalid_values_is_not_mixed():
    values = ints(97, high=900) + ["oops"] * 3
    report = quality(pd.DataFrame({"x": values}))
    assert found(report, "mixed_types") == []


def test_forcing_a_type_on_a_text_column_flags_the_values_that_do_not_fit():
    values = ["Ana", "Marko", "Iva", "7", "Petar", "Luka"] * 5
    report = quality(pd.DataFrame({"x": values}), overrides={"x": "integer"})
    warning = found(report, "mixed_types", "x")[0]
    assert warning["count"] == 25 and warning["details"]["type"] == "integer"


def test_dates_mixed_with_text_are_flagged():
    dates = ["%02d.%02d.2021" % (1 + i % 28, 1 + i % 12) for i in range(70)]
    report = quality(pd.DataFrame({"x": dates + ["unknown"] * 30}))
    assert found(report, "mixed_types", "x")[0]["details"]["dominant"] == "datetime"


@pytest.mark.parametrize(
    "values",
    [
        ["Zagreb", "Pula", "Split", "Rijeka"] * 24 + ["12", "7", "3", "5"],       # 4 % numbers in a text column
        ["01234", "10000", "02000", "30000", "01234"] * 10,                       # postcodes keep their zeros
        ["yes", "no", "maybe"] * 30,                                              # a third category, not mixed types
        ["Ana", "Marko", "Iva", "Petar"] * 25,
    ],
)
def test_text_columns_are_not_mixed(values):
    assert found(quality(pd.DataFrame({"x": values})), "mixed_types") == []


# ---------------------------------------------------------------- outliers (3 x IQR)
def test_outliers_beyond_three_iqr():
    rng = np.random.default_rng(0)
    x = rng.normal(0, 1, 500)
    x[:3] = [40.0, -35.0, 25.0]
    q1, q3 = np.percentile(x, [25, 75])
    expected = int(((x < q1 - 3 * (q3 - q1)) | (x > q3 + 3 * (q3 - q1))).sum())
    warning = found(quality(pd.DataFrame({"x": x})), "outliers", "x")[0]
    assert warning["count"] == expected >= 3
    assert warning["details"]["lower_limit"] == pytest.approx(q1 - 3 * (q3 - q1))


def test_values_between_one_and_a_half_and_three_iqr_are_not_flagged():
    x = np.r_[np.arange(1, 101, dtype=float), [180.0]]                  # IQR = 50; 3 x IQR limit = 225 + ...
    q1, q3 = np.percentile(x, [25, 75])
    assert 180.0 > q3 + 1.5 * (q3 - q1) and 180.0 < q3 + 3 * (q3 - q1)
    assert found(quality(pd.DataFrame({"x": x})), "outliers") == []


@pytest.mark.parametrize(
    "values",
    [[1.5] * 50 + [100.0], [1.5, 2.5, 100.0], [4.5] * 30, list(np.linspace(0.5, 9.5, 40))],
)
def test_outliers_not_checked_or_not_present(values):
    # IQR of zero, fewer than 4 values, a constant column, evenly spread values
    assert found(quality(pd.DataFrame({"x": values})), "outliers") == []


def test_outliers_in_integer_columns():
    values = [str(v) for v in list(range(40, 60)) * 5] + ["5000", "-4000"]
    assert found(quality(pd.DataFrame({"x": values})), "outliers", "x")[0]["count"] == 2


def test_latitude_and_text_columns_are_not_checked_for_outliers():
    df = pd.DataFrame({"lat": np.r_[np.random.default_rng(1).uniform(44, 46, 100), [-80.0]],
                       "t": ["a"] * 101})
    assert found(quality(df), "outliers") == []


# ---------------------------------------------------------------- high cardinality
def test_high_cardinality_categorical():
    rng = np.random.default_rng(0)
    cities = [f"City{i}" for i in range(1000)]
    df = pd.DataFrame({"city": rng.choice(cities, 10_000), "few": rng.choice(["a", "b", "c"], 10_000)})
    report = quality(df)
    warning = found(report, "high_cardinality", "city")[0]
    assert warning["count"] == df["city"].nunique()
    assert found(report, "high_cardinality", "few") == []


def test_free_text_is_not_high_cardinality():
    df = pd.DataFrame({"t": [f"a long free text comment number {i} with many words in it" for i in range(200)]})
    assert found(quality(df), "high_cardinality") == []


# ---------------------------------------------------------------- whitespace
def test_leading_and_trailing_whitespace():
    values = [" Pula", "Zagreb ", "  Split  ", "Rijeka", "Pula", "Zagreb"] * 10
    warning = found(quality(pd.DataFrame({"city": values})), "whitespace", "city")[0]
    assert warning["count"] == 30 and warning["pct"] == pytest.approx(50.0)


def test_whitespace_in_numbers_that_arrive_as_text():
    values = [" 12", "7 ", "30", "41", "55", "62", "8", "13"] * 5
    assert found(quality(pd.DataFrame({"n": values})), "whitespace", "n")[0]["count"] == 10


def test_blank_cells_are_missing_not_whitespace():
    values = ["Pula", "   ", "", None, "Zagreb"] * 6
    report = quality(pd.DataFrame({"city": values}))
    assert found(report, "whitespace") == []
    assert found(report, "missing_values", "city")


def test_internal_spaces_and_native_numbers_are_fine():
    df = pd.DataFrame({"name": ["Ana Maria", "Marko Ivan", "Iva Petra"] * 10, "n": range(30)})
    assert found(quality(df), "whitespace") == []


def test_whitespace_in_categorical_dtype():
    series = pd.Series([" a", "b", "a", "b"] * 5, dtype="category")
    assert found(quality(pd.DataFrame({"c": series})), "whitespace", "c")[0]["count"] == 5


# ---------------------------------------------------------------- possible identifier (information only)
def test_possible_id_for_unique_columns_that_are_not_identifiers():
    rng = np.random.default_rng(0)
    n = 40
    df = pd.DataFrame({
        "population": rng.permutation(np.arange(1000, 1000 + n * 37, 37)).astype(str),   # unique integers
        "email": [f"person{i}@example.com" for i in range(n)],                             # unique text
        "id": rng.permutation(n).astype(str),                                              # already an identifier
        "score": rng.normal(size=n),                                                       # unique floats: no
        "city": rng.choice(["Pula", "Zagreb"], n),
    })
    report = quality(df)
    flagged = {w["column"] for w in found(report, "possible_id")}
    assert flagged == {"population", "email"}
    assert all(w["severity"] == "info" for w in found(report, "possible_id"))


@pytest.mark.parametrize(
    "df",
    [
        pd.DataFrame({"x": ["a", "b", "c"]}),                                            # fewer than 5 rows
        pd.DataFrame({"x": [f"v{i}" for i in range(20)] + [None]}),                      # a missing cell
        pd.DataFrame({"x": [f"v{i}" for i in range(20)] + ["v3"]}),                      # a repeated value
    ],
)
def test_possible_id_needs_a_different_value_in_every_row(df):
    assert found(quality(df), "possible_id") == []


def test_possible_id_does_not_change_the_score():
    df = pd.DataFrame({"email": [f"person{i}@example.com" for i in range(30)]})
    report = quality(df)
    assert found(report, "possible_id") and report["score"] == 100.0
    assert report["summary"] == {"warnings": 0, "informative": 1, "columns_with_warnings": 1}


# ---------------------------------------------------------------- score (FR-18.2)
def clean_frame(n=60):
    rng = np.random.default_rng(0)
    return pd.DataFrame({"age": rng.integers(18, 70, n), "city": rng.choice(["Pula", "Zagreb", "Split"], n),
                         "score": np.round(rng.normal(50, 10, n), 1)})


def test_a_clean_table_scores_100():
    report = quality(clean_frame())
    assert report["score"] == 100.0 and report["warnings"] == [] and report["penalties"] == {}


def test_each_warning_subtracts_its_weight():
    df = clean_frame()
    assert quality(pd.concat([df, df.iloc[:3]], ignore_index=True))["score"] == 90.0       # duplicate rows: -10
    constant = df.assign(k="x")
    assert quality(constant)["score"] == 97.0                                              # constant column: -3
    missing = df.copy()
    missing.loc[:20, "city"] = None
    assert quality(missing)["score"] == 96.0                                               # >20 % missing: -4


def test_penalties_add_up_per_column():
    df = clean_frame().assign(k1="x", k2="y")
    report = quality(df)
    assert report["penalties"]["constant_column"] == {"warnings": 2, "points": 6.0}
    assert report["score"] == 94.0


def test_every_code_is_capped():
    df = clean_frame()
    for i in range(7):
        df[f"k{i}"] = "x"                                                                  # 7 constant columns
    report = quality(df)
    assert report["penalties"]["constant_column"] == {"warnings": 7, "points": 15.0}      # 7 x 3 = 21, capped at 15
    assert report["score"] == 85.0

    many_missing = pd.DataFrame({f"m{i}": [None] * 40 + ints(60, seed=i) for i in range(8)})
    assert quality(many_missing)["penalties"]["missing_values"]["points"] == 20.0         # 8 x 4 = 32, capped at 20


def test_the_score_never_goes_below_zero_or_above_100():
    config = ProfilingConfig(quality_weights=(("duplicate_rows", 70.0, 70.0), ("constant_column", 60.0, 60.0)))
    df = pd.concat([clean_frame().assign(k="x")] * 2, ignore_index=True)
    assert quality(df, config)["score"] == 0.0
    assert quality(clean_frame())["score"] == 100.0


def test_default_weights_follow_appendix_c():
    config = ProfilingConfig()
    assert [config.weight(code) for code in ("duplicate_rows", "constant_column", "missing_values", "mixed_types",
                                              "outliers", "high_cardinality", "whitespace", "possible_id")] == [
        (10.0, 10.0), (3.0, 15.0), (4.0, 20.0), (5.0, 15.0), (2.0, 10.0), (1.0, 5.0), (1.0, 5.0), (0.0, 0.0)]
    assert config.weight("unknown_code") == (0.0, 0.0)


def test_weights_are_configurable():
    df = clean_frame().assign(k="x")
    heavier = ProfilingConfig(quality_weights=(("constant_column", 25.0, 50.0),))
    assert quality(df, heavier)["score"] == 75.0


def test_thresholds_are_configurable():
    values = ints(100)
    for i in range(10):
        values[i] = ""
    df = pd.DataFrame({"x": values})
    assert found(quality(df), "missing_values") == []
    assert found(quality(df, ProfilingConfig(quality_missing_pct=5.0)), "missing_values")


# ---------------------------------------------------------------- the report as a whole
def test_warning_fields_and_order():
    df = clean_frame().assign(k="x")
    df.loc[:30, "city"] = None
    df = pd.concat([df, df.iloc[:2]], ignore_index=True)
    report = quality(df)
    for w in report["warnings"]:
        assert set(w) == {"code", "severity", "column", "position", "count", "pct", "message", "details"}
        assert w["message"] and isinstance(w["count"], int) and w["severity"] in ("warning", "info")
    order = [w["code"] for w in report["warnings"]]
    assert order == sorted(order, key=["missing_values", "duplicate_rows", "constant_column", "mixed_types",
                                       "outliers", "high_cardinality", "whitespace", "possible_id"].index)
    assert report["summary"]["warnings"] == len(report["warnings"])


def test_warning_positions_with_repeated_column_names():
    df = pd.DataFrame([["x", "1"], ["x", "2"], ["x", "3"], ["x", "4"]], columns=["a", "a"])
    warnings = found(quality(df), "constant_column")
    assert [(w["column"], w["position"]) for w in warnings] == [("a", 0)]


def test_empty_tables():
    empty = pd.DataFrame({"a": pd.Series([], dtype=object)})
    assert quality(empty) == {"score": 100.0, "warnings": [], "penalties": {},
                              "summary": {"warnings": 0, "informative": 0, "columns_with_warnings": 0}}
    assert quality(pd.DataFrame(index=range(3)))["score"] == 100.0


def test_report_is_json_safe_and_does_not_modify_the_input():
    df = clean_frame().assign(k="x")
    df["wild"] = np.r_[np.random.default_rng(0).lognormal(0, 3, len(df) - 4), [np.inf, -np.inf, np.nan, 1e300]]
    before = df.copy(deep=True)
    report = quality(df)
    json.dumps(report, allow_nan=False)
    pd.testing.assert_frame_equal(df, before)


def test_profile_row_holds_what_the_srs_stores():
    profile = profile_table(clean_frame().assign(k="x"))
    row = profile.to_profile_row()
    assert set(row) == {"stats_json", "charts_json", "quality_score"}
    assert set(row["stats_json"]) == {"table", "columns", "correlation", "quality"}
    assert row["quality_score"] == row["stats_json"]["quality"]["score"] == profile.quality_score == 97.0
    json.dumps(row, allow_nan=False)


def test_quality_and_correlation_can_be_switched_off():
    profile = profile_table(clean_frame(), quality=False, correlation=False)
    assert profile.quality is None and profile.quality_score is None and profile.quality_dict() is None
    row = profile.to_profile_row()
    assert row["quality_score"] is None and row["stats_json"]["quality"] is None
