"""Automatic chart data (F16, SRS 6.5)."""
import json
import math

import numpy as np
import pandas as pd
import pytest

from app.profiling import ColumnType, ProfilingConfig, analyze_column, chart_data, profile_table
from app.profiling.charts import histogram_edges, timeline_granularity

T = ColumnType


def charts_of(values, name="x", dtype=object, override=None, config=None):
    series = pd.Series(values, dtype=dtype)
    kwargs = {} if config is None else {"config": config}
    analysis = analyze_column(series, name, override=override, **kwargs)
    return chart_data(analysis, **kwargs), analysis


def by_id(charts, chart_id):
    return next(c for c in charts if c["id"] == chart_id)


# ---------------------------------------------------------------- which charts each type gets (SRS 6.5)
@pytest.mark.parametrize(
    "values, name, dtype, expected",
    [
        ([1, 5, 9, 12, 3, 4], "x", "int64", ["histogram", "boxplot"]),
        ([1.5, 5.5, 9.25, 12.0], "x", "float64", ["histogram", "boxplot"]),
        (["a", "b", "a", "a", "b", "a"], "x", object, ["bar"]),
        (["yes", "no", "yes"], "x", object, ["bar"]),
        (pd.to_datetime(["2021-03-05", "2021-03-06"]), "x", "datetime64[ns]", ["timeline"]),
        ([f"text number {i}" * 3 for i in range(10)], "x", object, ["length_histogram"]),
        ([10, 25, 31, 47], "id", "int64", []),                          # Identifier: no chart
        ([45.1, 44.2, 46.0], "lat", "float64", ["histogram", "boxplot"]),  # Latitude is numeric
    ],
)
def test_charts_by_type(values, name, dtype, expected):
    charts, _ = charts_of(values, name=name, dtype=dtype)
    assert [c["id"] for c in charts] == expected


def test_a_column_without_values_has_no_charts():
    assert charts_of([None, None, None])[0] == []
    assert charts_of([], dtype="float64")[0] == []
    assert charts_of(["x", "y"], override="float")[0] == []              # nothing valid to plot


# ---------------------------------------------------------------- histogram
@pytest.mark.parametrize("name", ["normal", "uniform", "exponential", "bimodal"])
@pytest.mark.parametrize("n", [20, 200, 3000])
def test_histogram_follows_freedman_diaconis_like_numpy(name, n):
    rng = np.random.default_rng(11)
    data = {
        "normal": rng.normal(50, 12, n), "uniform": rng.uniform(-3, 8, n),
        "exponential": rng.exponential(2, n),
        "bimodal": np.r_[rng.normal(0, 1, n // 2), rng.normal(9, 1, n - n // 2)],
    }[name]
    charts, _ = charts_of(data, dtype="float64")
    hist = by_id(charts, "histogram")["data"]
    reference_bins = len(np.histogram_bin_edges(data, "fd")) - 1
    assert len(hist["bins"]) == min(reference_bins, 50)
    assert hist["rule"].startswith("freedman-diaconis")
    # counts equal numpy's histogram on the same edges, and no value is lost
    edges = [hist["bins"][0]["start"]] + [b["end"] for b in hist["bins"]]
    expected, _ = np.histogram(data, bins=edges)
    assert [b["count"] for b in hist["bins"]] == list(expected)
    assert sum(b["count"] for b in hist["bins"]) == n == hist["n_values"]
    assert edges[0] == pytest.approx(data.min()) and edges[-1] == pytest.approx(data.max())


def test_histogram_is_limited_to_50_bins():
    rng = np.random.default_rng(0)
    data = rng.lognormal(0, 1, 100_000)                                 # numpy's fd rule gives ~1,800 bins
    assert len(np.histogram_bin_edges(data, "fd")) - 1 > 50
    hist = by_id(charts_of(data, dtype="float64")[0], "histogram")["data"]
    assert len(hist["bins"]) == 50 and "limited to 50" in hist["rule"]
    assert sum(b["count"] for b in hist["bins"]) == 100_000


def expected_integer_width(data):
    q75, q25 = np.percentile(data, [75, 25])
    return max(1, math.ceil(2 * (q75 - q25) * len(data) ** (-1 / 3)))


def test_integer_histogram_has_one_bin_per_value_when_the_rule_gives_width_one():
    rng = np.random.default_rng(4)
    data = rng.choice([1, 2, 3, 4, 5], size=400, p=[.1, .2, .4, .2, .1])         # ratings: width rounds to 1
    assert expected_integer_width(data) == 1
    hist = by_id(charts_of(data, dtype="int64")[0], "histogram")["data"]
    counts = {int(b["start"]): b["count"] for b in hist["bins"]}
    assert counts == {v: int((data == v).sum()) for v in range(1, 6)}
    assert all(b["end"] - b["start"] == 1 for b in hist["bins"]) and hist["bin_width"] == 1


@pytest.mark.parametrize("seed", range(6))
def test_integer_histogram_width_is_freedman_diaconis_rounded_up(seed):
    rng = np.random.default_rng(seed)
    data = rng.integers(-30, 300, int(rng.integers(8, 2000)))
    hist = by_id(charts_of(data, dtype="int64")[0], "histogram")["data"]
    width = hist["bin_width"]
    expected = expected_integer_width(data)
    if (data.max() - data.min()) // expected + 1 <= 50:                  # not capped by the 50-bin limit
        assert width == expected
    assert width == int(width) and width >= 1
    starts = [b["start"] for b in hist["bins"]]
    assert starts[0] == data.min() and all(b - a == width for a, b in zip(starts, starts[1:]))
    manual = [int(((data >= a) & (data < a + width)).sum()) for a in starts]
    assert [b["count"] for b in hist["bins"]] == manual and sum(manual) == len(data)


def test_small_integer_samples_get_wider_bins_by_the_rule():
    data = [1, 1, 2, 3, 3, 3, 4, 5, 5, 5, 5, 2]                         # n = 12: width = ceil(2*3/12^(1/3)) = 3
    hist = by_id(charts_of(data, dtype="int64")[0], "histogram")["data"]
    assert hist["bin_width"] == 3 and [b["count"] for b in hist["bins"]] == [7, 5]


def test_integer_histogram_keeps_empty_bins_between_clusters():
    data = [-3] * 100 + [-1] * 100 + [3] * 100
    hist = by_id(charts_of(data, dtype="int64")[0], "histogram")["data"]
    assert hist["bin_width"] == 2
    assert [(b["start"], b["count"]) for b in hist["bins"]] == [(-3, 100), (-1, 100), (1, 0), (3, 100)]


def test_when_the_iqr_is_zero_sturges_rule_is_used():
    data = [1.0, 1.0, 1.0, 1.0, 1.0, 5.0]
    hist = by_id(charts_of(data, dtype="float64")[0], "histogram")["data"]
    assert "sturges" in hist["rule"] and len(hist["bins"]) > 1
    assert sum(b["count"] for b in hist["bins"]) == 6 and hist["bins"][0]["count"] >= 5


@pytest.mark.parametrize("values, dtype", [([3.0, 3.0, 3.0], "float64"), ([7, 7, 7, 7], "int64"), ([5], "int64"), ([2.5], "float64")])
def test_single_value_gives_one_bin(values, dtype):
    hist = by_id(charts_of(values, dtype=dtype)[0], "histogram")["data"]
    assert len(hist["bins"]) == 1 and hist["bins"][0]["count"] == len(values)
    assert hist["bins"][0]["start"] == values[0] - 0.5 and hist["bins"][0]["end"] == values[0] + 0.5
    assert hist["rule"] == "single value"


def test_missing_invalid_and_infinite_values_are_left_out():
    charts, analysis = charts_of(["1", "2", "", None, "x", "4", "5", "6", "7", "8", "9", "10", "11", "12",
                                  "13", "14", "15", "16", "17", "18", "19", "20", "21", "22", "23", "24",
                                  "25", "26", "27", "28", "29", "30", "31", "32", "33", "34", "35", "36",
                                  "37", "38", "39", "40", "41"])
    hist = by_id(charts, "histogram")["data"]
    assert hist["n_values"] == int(analysis.values.notna().sum()) == 40
    assert sum(b["count"] for b in hist["bins"]) == 40

    infinite = by_id(charts_of([1.0, 2.0, np.inf, 3.0, -np.inf], dtype="float64")[0], "histogram")["data"]
    assert infinite["excluded_non_finite"] == 2 and infinite["n_values"] == 3


def test_histogram_properties_on_random_data():
    rng = np.random.default_rng(99)
    for i in range(60):
        n = int(rng.integers(2, 4000))
        kind = i % 4
        data = [rng.normal(0, 5, n), rng.lognormal(0, 1.5, n), rng.integers(-20, 20, n).astype(float),
                np.round(rng.exponential(3, n), 1)][kind]
        integer = kind == 2
        edges, width, _ = histogram_edges(data, integer, 50)
        assert np.all(np.diff(edges) > 0) and len(edges) - 1 <= 50
        assert edges[0] <= data.min() and edges[-1] >= data.max()
        counts, _ = np.histogram(data, bins=edges)
        assert counts.sum() == n                                         # every value in exactly one bin
        if integer:
            assert np.all(edges == np.round(edges))


def test_histogram_table_matches_its_data():
    chart = by_id(charts_of(np.arange(1, 200) % 17, dtype="int64")[0], "histogram")
    assert chart["table"]["columns"] == ["From", "To", "Count"]
    assert [r[2] for r in chart["table"]["rows"]] == [b["count"] for b in chart["data"]["bins"]]
    assert sum(r[2] for r in chart["table"]["rows"]) == chart["data"]["n_values"]


# ---------------------------------------------------------------- box plot
def brute_force_box(data):
    x = sorted(float(v) for v in data)
    q1, med, q3 = np.percentile(x, [25, 50, 75])
    lo, hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
    inside = [v for v in x if lo <= v <= hi]
    return q1, med, q3, min(inside), max(inside), [v for v in x if v < lo or v > hi]


@pytest.mark.parametrize("seed", range(8))
def test_boxplot_matches_a_brute_force_computation(seed):
    rng = np.random.default_rng(seed)
    data = np.r_[rng.normal(100, 15, 300), rng.normal(100, 15, 5) * 4]       # a few outliers
    box = by_id(charts_of(data, dtype="float64")[0], "boxplot")["data"]
    q1, med, q3, wl, wh, outliers = brute_force_box(data)
    assert (box["q1"], box["median"], box["q3"]) == pytest.approx((q1, med, q3), rel=1e-12)
    assert box["whisker_low"] == pytest.approx(wl) and box["whisker_high"] == pytest.approx(wh)
    assert box["outliers"] == pytest.approx(outliers) and box["outlier_count"] == len(outliers)
    assert box["mean"] == pytest.approx(float(np.mean(data)))


def test_boxplot_worked_example():
    box = by_id(charts_of(list(range(1, 11)) + [100, 7], dtype="int64")[0], "boxplot")["data"]
    assert box["median"] == 6.5 and box["whisker_high"] == 10 and box["outliers"] == [100.0]
    assert box["outlier_count"] == 1 and not box["outliers_truncated"]


def test_boxplot_agrees_with_the_statistics():
    rng = np.random.default_rng(2)
    series = pd.Series(rng.normal(0, 3, 500))
    charts, analysis = charts_of(series.to_numpy(), dtype="float64")
    from app.profiling import column_stats
    stats = column_stats(analysis)
    box = by_id(charts, "boxplot")["data"]
    assert (box["q1"], box["median"], box["q3"]) == pytest.approx((stats["q1"], stats["median"], stats["q3"]))


def test_boxplot_keeps_at_most_200_outliers_and_both_extremes():
    rng = np.random.default_rng(3)
    data = np.r_[rng.normal(0, 1, 5000), rng.uniform(50, 500, 1000), -rng.uniform(50, 500, 1000)]
    box = by_id(charts_of(data, dtype="float64")[0], "boxplot")["data"]
    assert box["outlier_count"] >= 1000 and box["outliers_truncated"] and len(box["outliers"]) == 200
    assert box["outliers"] == sorted(box["outliers"])
    assert box["outliers"][0] == pytest.approx(data.min()) and box["outliers"][-1] == pytest.approx(data.max())


@pytest.mark.parametrize("values", [[4.0], [4.0, 4.0, 4.0], [1.5, 2.5]])
def test_boxplot_with_few_or_equal_values(values):
    box = by_id(charts_of(values, dtype="float64")[0], "boxplot")["data"]
    assert box["whisker_low"] <= box["q1"] <= box["median"] <= box["q3"] <= box["whisker_high"]
    assert box["outlier_count"] == 0


def test_boxplot_table():
    chart = by_id(charts_of([2, 4, 6, 8, 10, 12], dtype="int64")[0], "boxplot")
    names = [r[0] for r in chart["table"]["rows"]]
    assert names == ["Lower whisker", "Q1", "Median", "Q3", "Upper whisker", "Mean", "Outliers"]


# ---------------------------------------------------------------- bar chart
def test_bar_chart_has_top_20_and_an_other_bucket():
    values = []
    for i in range(30):
        values += [f"cat{i:02d}"] * (31 - i)
    chart = by_id(charts_of(values)[0], "bar")
    items = chart["data"]["items"]
    assert len(items) == 21 and items[-1]["is_other"] and items[-1]["label"] == "Other (10 values)"
    assert [i["label"] for i in items[:3]] == ["cat00", "cat01", "cat02"]
    assert sum(i["count"] for i in items) == len(values) == chart["data"]["total"]
    assert sum(i["pct"] for i in items) == pytest.approx(100)
    assert chart["data"]["unique_values"] == 30
    assert [r[1] for r in chart["table"]["rows"]] == [i["count"] for i in items]


def test_bar_chart_without_other():
    chart = by_id(charts_of(["HR", "SI", "HR", "IT", "HR", "SI"] * 5)[0], "bar")
    assert [i["label"] for i in chart["data"]["items"]] == ["HR", "SI", "IT"]
    assert not any(i["is_other"] for i in chart["data"]["items"])


def test_boolean_bar_chart():
    chart = by_id(charts_of(["yes", "no", "yes", "yes"])[0], "bar")
    assert {i["label"]: i["count"] for i in chart["data"]["items"]} == {"True": 3, "False": 1}


def test_long_labels_are_cut():
    values = ["short"] * 200 + ["x" * 500] * 2                           # average length stays below 30
    charts, analysis = charts_of(values)
    assert analysis.detection.type == T.CATEGORICAL
    items = by_id(charts, "bar")["data"]["items"]
    assert all(len(i["label"]) <= 120 for i in items)
    assert items[1]["label"].endswith("…") and len(items[1]["label"]) == 120


# ---------------------------------------------------------------- timeline
@pytest.mark.parametrize(
    "range_days, expected",
    [(0, "day"), (30, "day"), (120, "day"), (121, "week"), (400, "week"), (730, "week"), (731, "month"), (5000, "month")],
)
def test_timeline_granularity_thresholds(range_days, expected):
    assert timeline_granularity(range_days, ProfilingConfig()) == expected


def dates(*items):
    return pd.to_datetime(list(items), format="mixed")


def timeline(values, **kwargs):
    return by_id(charts_of(values, dtype="datetime64[ns]", **kwargs)[0], "timeline")


def test_daily_timeline_fills_gaps_with_zero():
    chart = timeline(dates("2021-03-01", "2021-03-01 15:30", "2021-03-04", "2021-03-02"))
    data = chart["data"]
    assert data["granularity"] == "day" and data["total"] == 4 and data["range_days"] == 3
    assert [(p["start"], p["count"]) for p in data["points"]] == [
        ("2021-03-01", 2), ("2021-03-02", 1), ("2021-03-03", 0), ("2021-03-04", 1)]


def test_weekly_timeline_starts_on_monday():
    values = pd.date_range("2021-01-01", periods=200, freq="D")                       # 199 days -> weeks
    chart = timeline(values)
    points = chart["data"]["points"]
    assert chart["data"]["granularity"] == "week"
    assert all(pd.Timestamp(p["start"]).day_name() == "Monday" for p in points)
    assert sum(p["count"] for p in points) == 200
    assert points[0]["start"] == "2020-12-28" and points[0]["count"] == 3               # Fri 1 Jan .. Sun 3 Jan
    assert all(p["count"] == 7 for p in points[1:-1])


def test_monthly_timeline():
    values = pd.date_range("2019-01-01", "2021-12-01", freq="MS") + pd.Timedelta(days=14)
    values = values.append(pd.DatetimeIndex(["2020-05-20"]))                              # one extra in May 2020
    chart = timeline(values)
    data = chart["data"]
    assert data["granularity"] == "month" and data["total"] == len(values)
    counts = {p["start"]: p["count"] for p in data["points"]}
    assert counts["2020-05-01"] == 2 and counts["2019-01-01"] == 1
    assert len(data["points"]) == 36 and all(p["start"].endswith("-01") for p in data["points"])


def test_monthly_timeline_has_zero_months_between_gaps():
    chart = timeline(dates("2015-01-10", "2018-06-20"))
    counts = {p["start"]: p["count"] for p in chart["data"]["points"]}
    assert counts["2016-03-01"] == 0 and sum(counts.values()) == 2 and len(counts) == 42


def test_timeline_with_one_date():
    chart = timeline(dates("2021-03-05"))
    assert chart["data"]["points"] == [{"start": "2021-03-05", "count": 1}]


def test_timeline_from_text_dates_and_missing_values():
    charts, analysis = charts_of(["05.03.2021", "06.03.2021", "", None, "05.03.2021"])
    data = by_id(charts, "timeline")["data"]
    assert analysis.detection.type == T.DATETIME
    assert data["total"] == 3 and data["points"][0] == {"start": "2021-03-05", "count": 2}


def test_timeline_table():
    chart = timeline(dates("2021-03-01", "2021-03-03"))
    assert chart["table"]["columns"] == ["Day", "Records"]
    assert chart["table"]["rows"] == [["2021-03-01", 1], ["2021-03-02", 0], ["2021-03-03", 1]]


# ---------------------------------------------------------------- text length histogram
def test_text_length_histogram_counts_lengths():
    values = ["a" * 40, "b" * 40, "c" * 45, "d" * 50, "e" * 41, "f" * 40, "g" * 45, "h" * 60, "i" * 40, "j" * 52]
    charts, analysis = charts_of(values)
    assert analysis.detection.type == T.TEXT
    chart = by_id(charts, "length_histogram")
    lengths = sorted(len(v) for v in values)
    assert chart["data"]["n_values"] == 10
    assert sum(b["count"] for b in chart["data"]["bins"]) == 10
    assert chart["x_label"] == "x (characters)" and "whole numbers" in chart["data"]["rule"]
    assert chart["data"]["bins"][0]["start"] == lengths[0]


# ---------------------------------------------------------------- the whole table
def sample_table(n=300):
    rng = np.random.default_rng(1)
    return pd.DataFrame({
        "id": range(1, n + 1),
        "age": rng.integers(18, 90, n).astype(str),
        "salary": [f"{v:.2f}".replace(".", ",") for v in rng.lognormal(7.5, .5, n)],
        "country": rng.choice(["HR", "SI", "IT", "AT"], n),
        "active": rng.choice(["yes", "no"], n),
        "joined": (pd.to_datetime("2019-01-01") + pd.to_timedelta(rng.integers(0, 1200, n), unit="D")).strftime("%d.%m.%Y"),
        "comment": ["note " + "x" * int(k) for k in rng.integers(5, 60, n)],
    })


def test_profile_table_produces_charts_for_every_column():
    charts = profile_table(sample_table()).charts_dict()
    assert [c["name"] for c in charts["columns"]] == ["id", "age", "salary", "country", "active", "joined", "comment"]
    ids = {c["name"]: [ch["id"] for ch in c["charts"]] for c in charts["columns"]}
    assert ids == {"id": [], "age": ["histogram", "boxplot"], "salary": ["histogram", "boxplot"],
                   "country": ["bar"], "active": ["bar"], "joined": ["timeline"], "comment": ["length_histogram"]}


def test_charts_are_json_safe_and_bounded():
    df = sample_table(2000)
    df["wild"] = np.r_[np.random.default_rng(0).lognormal(0, 3, 1990), [np.inf] * 5, [np.nan] * 5]
    charts = profile_table(df).charts_dict()
    text = json.dumps(charts, allow_nan=False)
    assert len(text) < 100_000
    for column in charts["columns"]:
        for chart in column["charts"]:
            data = chart["data"]
            assert len(data.get("bins", [])) <= 50 and len(data.get("items", [])) <= 21
            assert len(data.get("outliers", [])) <= 200 and len(data.get("points", [])) <= 500
            assert chart["table"]["rows"] and chart["title"] and chart["kind"]


def test_charts_can_be_switched_off_and_do_not_appear_in_the_statistics_json():
    profile = profile_table(sample_table(50), charts=False)
    assert all(c.charts == [] for c in profile.columns)
    assert "charts" not in json.dumps(profile.to_dict())
    with_charts = profile_table(sample_table(50))
    assert "charts" not in json.dumps(with_charts.to_dict())             # statistics and charts are stored apart


def test_charts_do_not_modify_the_input():
    df = sample_table(60)
    before = df.copy(deep=True)
    profile_table(df)
    pd.testing.assert_frame_equal(df, before)


def test_empty_table_has_no_charts():
    empty = pd.DataFrame({"a": pd.Series([], dtype=object)})
    assert profile_table(empty).charts_dict()["columns"][0]["charts"] == []


def test_override_changes_the_charts():
    df = pd.DataFrame({"code": ["1", "2", "1", "2", "3", "1"] * 5})
    as_number = profile_table(df).charts_dict()["columns"][0]
    as_category = profile_table(df, overrides={"code": "categorical"}).charts_dict()["columns"][0]
    assert [c["id"] for c in as_number["charts"]] == ["histogram", "boxplot"]
    assert [c["id"] for c in as_category["charts"]] == ["bar"]
