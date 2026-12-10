"""Statistics validation (SRS 14.1): results must match pandas / SciPy to 6 significant digits.

The comparisons below use a relative tolerance of 1e-9, far stricter than the 6 significant
digits (5e-7) required, with the reference computed by NumPy and SciPy rather than by the code
under test.
"""
import json

import numpy as np
import pandas as pd
import pytest
from scipy import stats as sps

from app.profiling import ColumnType, analyze_column, column_stats, profile_table, table_stats

T = ColumnType


def stats_of(values, name="x", dtype=object, override=None):
    series = pd.Series(values, dtype=dtype)
    analysis = analyze_column(series, name, override=override)
    return column_stats(analysis), analysis


def as_text(numbers, decimals=6):
    return [f"{v:.{decimals}f}" for v in numbers]


# ---------------------------------------------------------------- reference validation
def reference_values(x):
    x = np.asarray(x, dtype=float)
    q1, q3 = np.percentile(x, [25, 75])                      # linear interpolation
    return {
        "mean": np.mean(x), "median": np.median(x), "std": np.std(x, ddof=1),
        "min": x.min(), "max": x.max(), "q1": q1, "q3": q3, "iqr": q3 - q1,
        "skewness": sps.skew(x, bias=False), "kurtosis": sps.kurtosis(x, fisher=True, bias=False),
    }


DISTRIBUTIONS = {
    "normal": lambda rng, n: rng.normal(50, 12, n),
    "lognormal": lambda rng, n: rng.lognormal(0, 1, n),
    "uniform": lambda rng, n: rng.uniform(-5, 5, n),
    "exponential": lambda rng, n: rng.exponential(3, n),
    "tiny_scale": lambda rng, n: rng.normal(0, 1e-8, n),
    "huge_scale": lambda rng, n: rng.normal(1e9, 1e7, n),
}


@pytest.mark.parametrize("name", list(DISTRIBUTIONS))
@pytest.mark.parametrize("n", [5, 30, 1000, 20000])
def test_float_statistics_match_scipy_and_numpy(name, n):
    rng = np.random.default_rng(1234)
    data = DISTRIBUTIONS[name](rng, n)
    stats, analysis = stats_of(data, dtype="float64")
    assert analysis.detection.type == T.FLOAT
    reference = reference_values(data)
    for key, expected in reference.items():
        assert stats[key] == pytest.approx(expected, rel=1e-9, abs=0), key


@pytest.mark.parametrize("n", [10, 500, 10000])
def test_float_statistics_from_text_columns_match(n):
    """The same numbers arriving as text (a CSV) give the same statistics."""
    rng = np.random.default_rng(7)
    data = np.round(rng.normal(100, 25, n), 4)
    stats, analysis = stats_of([f"{v:.4f}" for v in data])
    reference = reference_values(data)
    for key, expected in reference.items():
        assert stats[key] == pytest.approx(expected, rel=1e-9), key


def test_integer_statistics_match():
    rng = np.random.default_rng(3)
    data = rng.integers(-50, 500, 777)
    stats, analysis = stats_of(data, dtype="int64")
    assert analysis.detection.type == T.INTEGER
    for key, expected in reference_values(data).items():
        assert stats[key] == pytest.approx(expected, rel=1e-9), key
    assert stats["min"] == int(data.min()) and isinstance(stats["min"], int)
    assert stats["max"] == int(data.max()) and isinstance(stats["max"], int)
    assert stats["zeros_count"] == int((data == 0).sum())
    assert stats["negatives_count"] == int((data < 0).sum())


def test_small_worked_example():
    stats, _ = stats_of([1, 2, 3, 4, 100], dtype="int64")
    assert stats["mean"] == 22 and stats["median"] == 3
    assert stats["q1"] == 2 and stats["q3"] == 4 and stats["iqr"] == 2
    assert stats["std"] == pytest.approx(np.std([1, 2, 3, 4, 100], ddof=1))
    assert stats["skewness"] == pytest.approx(sps.skew([1, 2, 3, 4, 100], bias=False))


def test_decimal_comma_statistics_match():
    data = [1.5, 2.25, 3.125, 10.0, 7.75]
    stats, _ = stats_of([str(v).replace(".", ",") for v in data])
    assert stats["mean"] == pytest.approx(np.mean(data))
    assert stats["median"] == pytest.approx(np.median(data))


def test_displayed_precision_is_the_callers_concern_raw_values_are_kept():
    stats, _ = stats_of([0.123456789, 0.987654321, 0.5555555555], dtype="float64")
    assert stats["mean"] == pytest.approx(np.mean([0.123456789, 0.987654321, 0.5555555555]), rel=1e-12)


# ---------------------------------------------------------------- undefined statistics
def test_constant_column():
    stats, _ = stats_of([5.5, 5.5, 5.5, 5.5], dtype="float64")
    assert stats["std"] == 0 and stats["iqr"] == 0 and stats["min"] == stats["max"] == 5.5
    assert stats["unique_count"] == 1


@pytest.mark.parametrize(
    "n, undefined",
    [(1, {"std", "skewness", "kurtosis"}), (2, {"skewness", "kurtosis"}), (3, {"kurtosis"}), (4, set())],
)
def test_undefined_statistics_are_none(n, undefined):
    stats, _ = stats_of([1.5, 2.5, 4.5, 9.5][:n], dtype="float64")
    for key in ("std", "skewness", "kurtosis"):
        assert (stats[key] is None) == (key in undefined), key


def test_numeric_column_with_no_valid_values():
    stats, _ = stats_of(["x", "y"], override="float")
    assert stats["mean"] is None and stats["min"] is None and stats["zeros_count"] == 0
    assert stats["count"] == 2 and stats["invalid_count"] == 2


def test_infinite_values_are_reported_as_none_not_nan():
    stats, _ = stats_of([1.0, np.inf, 3.0], dtype="float64")
    assert stats["max"] is None and stats["mean"] is None
    json.dumps(stats, allow_nan=False)


# ---------------------------------------------------------------- common statistics
def test_missing_and_invalid_counts():
    values = ["1", "2", "", None, "x", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14",
              "15", "16", "17", "18", "19", "20", "21", "22", "23", "24", "25", "26", "27", "28",
              "29", "30", "31", "32", "33", "34", "35", "36", "37", "38", "39", "40", "41"]
    stats, analysis = stats_of(values)
    assert analysis.detection.type == T.INTEGER
    assert stats["missing_count"] == 2
    assert stats["missing_pct"] == pytest.approx(2 / len(values) * 100)
    assert stats["count"] == len(values) - 2
    assert stats["invalid_count"] == 1
    assert stats["unique_count"] == len(values) - 3                 # invalid and missing left out
    assert stats["min"] == 1 and stats["max"] == 41


def test_most_frequent_is_deterministic_on_ties():
    stats, _ = stats_of(["b", "a", "a", "b"])                 # a and b appear twice: the smaller wins
    assert stats["most_frequent"]["value"] == "a" and stats["most_frequent"]["count"] == 2


def test_most_frequent_of_integers_is_an_integer():
    stats, _ = stats_of([3, 3, 5, 7, 9, 3], dtype="int64")
    assert stats["most_frequent"] == {"value": 3, "count": 3, "pct": 50.0}
    assert isinstance(stats["most_frequent"]["value"], int)


def test_unique_count_of_numbers_ignores_how_they_were_written():
    stats, _ = stats_of(["1", "1.0", "01", "2", "3", "4", "5", "6", "7", "8", "9", "10"])
    assert stats["unique_count"] == 10


# ---------------------------------------------------------------- categorical and boolean
def test_categorical_top_values_and_other():
    values = []
    for i in range(30):                                   # 30 categories, decreasing frequency
        values += [f"cat{i:02d}"] * (31 - i)
    stats, analysis = stats_of(values)
    assert analysis.detection.type == T.CATEGORICAL
    assert len(stats["top_values"]) == 20
    assert [t["value"] for t in stats["top_values"][:3]] == ["cat00", "cat01", "cat02"]
    assert stats["other"]["unique_values"] == 10
    total = len(values)
    assert sum(t["count"] for t in stats["top_values"]) + stats["other"]["count"] == total
    assert sum(t["pct"] for t in stats["top_values"]) + stats["other"]["pct"] == pytest.approx(100)


def test_categorical_with_few_values_has_empty_other():
    stats, _ = stats_of(["HR", "SI", "HR", "IT", "HR", "SI"] * 5)
    assert [t["value"] for t in stats["top_values"]] == ["HR", "SI", "IT"]
    assert stats["other"] == {"count": 0, "pct": 0.0, "unique_values": 0}


def test_boolean_statistics():
    stats, analysis = stats_of(["yes", "no", "yes", "yes", "", "no", "yes"])
    assert analysis.detection.type == T.BOOLEAN
    assert stats["true_count"] == 4 and stats["true_pct"] == pytest.approx(4 / 6 * 100)
    assert stats["missing_count"] == 1
    assert {t["value"] for t in stats["top_values"]} == {True, False}


# ---------------------------------------------------------------- text
def test_text_statistics():
    values = ["short", "a bit longer text", "", "x", None, "  ", "Zagreb je grad na Savi"]
    stats, analysis = stats_of(values, override="text")
    lengths = [len(v) for v in ["short", "a bit longer text", "x", "Zagreb je grad na Savi"]]
    assert stats["length_min"] == min(lengths) and stats["length_max"] == max(lengths)
    assert stats["length_mean"] == pytest.approx(np.mean(lengths))
    assert stats["empty_string_count"] == 2                 # "" and "  " (None is not an empty string)
    assert stats["missing_count"] == 3


def test_text_lengths_count_unicode_characters():
    stats, _ = stats_of(["čšđžć", "日本語", "🙂"], override="text")
    assert stats["length_min"] == 1 and stats["length_max"] == 5


# ---------------------------------------------------------------- datetime
def test_datetime_statistics():
    values = ["05.03.2021", "06.03.2021", "07.03.2021", "15.07.2022", "01.03.2021", "20.03.2020"]
    stats, analysis = stats_of(values)
    assert analysis.detection.type == T.DATETIME
    assert stats["min"].startswith("2020-03-20") and stats["max"].startswith("2022-07-15")
    assert stats["range_days"] == pytest.approx((pd.Timestamp("2022-07-15") - pd.Timestamp("2020-03-20")).days)
    assert stats["most_common_year"] == {"value": 2021, "label": 2021, "count": 4}
    assert stats["most_common_month"] == {"value": 3, "label": "March", "count": 5}
    assert stats["most_common_weekday"]["label"] in {"Friday", "Saturday", "Sunday", "Monday"}


def test_datetime_weekday_labels():
    stats, _ = stats_of(["2021-03-01", "2021-03-08", "2021-03-15", "2021-03-02"])         # three Mondays
    assert stats["most_common_weekday"] == {"value": 0, "label": "Monday", "count": 3}


# ---------------------------------------------------------------- identifier, lat/lon
def test_identifier_only_has_common_statistics():
    stats, analysis = stats_of([10, 25, 31, 47], name="id", dtype="int64")
    assert analysis.detection.type == T.IDENTIFIER
    assert set(stats) == {"count", "missing_count", "missing_pct", "unique_count", "most_frequent"}


def test_latitude_has_numeric_statistics():
    data = [45.1, 44.2, 46.0, 45.5]
    stats, analysis = stats_of(data, name="lat", dtype="float64")
    assert analysis.detection.type == T.LATITUDE
    assert stats["mean"] == pytest.approx(np.mean(data)) and stats["max"] == 46.0


# ---------------------------------------------------------------- whole table
def test_table_statistics():
    df = pd.DataFrame({"a": ["1", "2", "2", None], "b": ["x", "y", "y", "z"], "c": ["", "", "", ""]})
    df.loc[3] = df.loc[2]                                                    # rows 1, 2 and 3 are now identical
    profile = profile_table(df)
    table = profile.table
    assert table["row_count"] == 4 and table["column_count"] == 3
    assert table["duplicate_rows"] == 2                                      # two repeats of the first copy
    assert table["memory_bytes"] > 0
    expected_missing = (0 + 0 + 4) / 12 * 100                               # only column c is blank
    assert table["missing_cells_pct"] == pytest.approx(expected_missing)


def test_empty_table_and_table_without_columns():
    empty = pd.DataFrame({"a": pd.Series([], dtype=object), "b": pd.Series([], dtype=object)})
    profile = profile_table(empty)
    assert profile.table["row_count"] == 0 and profile.table["missing_cells_pct"] == 0.0
    assert [c.stats["count"] for c in profile.columns] == [0, 0]
    no_columns = profile_table(pd.DataFrame(index=range(3)))
    assert no_columns.table["column_count"] == 0 and no_columns.columns == []


def test_table_with_unhashable_cells():
    df = pd.DataFrame({"a": [[1, 2], [1, 2], [3]], "b": [{"k": 1}, {"k": 1}, {"k": 2}]})
    assert table_stats(df, [])["duplicate_rows"] == 1


def test_profile_is_json_safe_even_with_nan_and_infinity():
    df = pd.DataFrame({"x": [1.0, np.nan, np.inf, -np.inf, 5.0], "y": ["a", None, "b", "", "a"]})
    json.dumps(profile_table(df).to_dict(), allow_nan=False)
