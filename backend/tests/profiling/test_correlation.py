"""Correlation matrix (F17, SRS 6.6), validated against NumPy and SciPy pair by pair."""
import json

import numpy as np
import pandas as pd
import pytest
from scipy import stats as sps

from app.profiling import ProfilingConfig, profile_table


def report(df, config=None):
    kwargs = {} if config is None else {"config": config}
    return profile_table(df, charts=False, quality=False, **kwargs).correlation_dict()


def random_frame(n, seed, columns=5):
    rng = np.random.default_rng(seed)
    base = rng.normal(size=n)
    data = {
        "a": base,
        "b": base * 2 + rng.normal(scale=0.5, size=n),
        "c": rng.lognormal(size=n),
        "d": -base + rng.normal(size=n),
        "e": rng.uniform(-5, 5, n),
    }
    return pd.DataFrame({k: data[k] for k in list(data)[:columns]})


# ---------------------------------------------------------------- reference validation
@pytest.mark.parametrize("n", [12, 200, 5000])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_complete_data_matches_numpy_and_scipy(n, seed):
    df = random_frame(n, seed)
    result = report(df)
    names = result["columns"]
    for i, a in enumerate(names):
        for j, b in enumerate(names):
            assert result["pearson"][i][j] == pytest.approx(np.corrcoef(df[a], df[b])[0, 1], rel=1e-9, abs=1e-12)
            assert result["spearman"][i][j] == pytest.approx(sps.spearmanr(df[a], df[b])[0], rel=1e-9, abs=1e-12)


@pytest.mark.parametrize("seed", range(5))
def test_missing_values_are_ignored_pair_by_pair(seed):
    rng = np.random.default_rng(seed)
    df = random_frame(300, seed, columns=4)
    for column in df.columns:                                          # different holes in every column
        df.loc[rng.choice(300, int(rng.integers(10, 90)), replace=False), column] = np.nan
    result = report(df)
    names = result["columns"]
    for i, a in enumerate(names):
        for j, b in enumerate(names):
            both = df[a].notna() & df[b].notna()
            assert result["counts"]["pearson"][i][j] == result["counts"]["spearman"][i][j] == int(both.sum())
            if i != j:
                assert result["pearson"][i][j] == pytest.approx(sps.pearsonr(df.loc[both, a], df.loc[both, b])[0], rel=1e-9)
                assert result["spearman"][i][j] == pytest.approx(sps.spearmanr(df.loc[both, a], df.loc[both, b])[0], rel=1e-9)


def test_numbers_that_arrive_as_text_are_correlated_too():
    rng = np.random.default_rng(0)
    x = np.round(rng.normal(10, 2, 300), 2)
    y = np.round(2 * x + rng.normal(0, 1, 300), 2)
    df = pd.DataFrame({"x": [f"{v:.2f}".replace(".", ",") for v in x], "y": [f"{v:.2f}" for v in y]})
    result = report(df)
    assert result["status"] == "ok"
    assert result["pearson"][0][1] == pytest.approx(np.corrcoef(x, y)[0, 1], rel=1e-9)


# ---------------------------------------------------------------- properties and meaning
def test_matrix_properties():
    df = random_frame(400, 9)
    df.loc[::7, "c"] = np.nan
    result = report(df)
    for method in ("pearson", "spearman"):
        m = np.array(result[method], dtype=float)
        assert np.allclose(m, m.T, atol=1e-12) and np.allclose(np.diag(m), 1.0)
        assert np.all(np.abs(m) <= 1 + 1e-12)
    counts = np.array(result["counts"]["pearson"])
    assert (counts == counts.T).all()
    assert counts[0, 0] == 400 and counts[2, 2] == int(df["c"].notna().sum())


def test_perfect_and_opposite_relationships():
    x = np.arange(1.0, 51.0) + np.random.default_rng(0).normal(0, 0.01, 50)
    result = report(pd.DataFrame({"x": x, "up": 3 * x + 1, "down": -2 * x + 7}))
    p = np.array(result["pearson"])
    assert p[0, 1] == pytest.approx(1.0) and p[0, 2] == pytest.approx(-1.0) and p[1, 2] == pytest.approx(-1.0)


def test_spearman_sees_monotonic_relationships_that_pearson_underrates():
    x = np.linspace(0, 6, 200)
    result = report(pd.DataFrame({"x": x, "y": np.exp(x)}))
    assert result["spearman"][0][1] == pytest.approx(1.0)
    assert result["pearson"][0][1] < 0.9


def test_one_outlier_breaks_pearson_but_not_spearman():
    rng = np.random.default_rng(3)
    height = rng.normal(170, 10, 500)
    weight = np.round(0.9 * height - 80 + rng.normal(0, 6, 500), 1)
    clean = report(pd.DataFrame({"h": height, "w": weight}))
    weight[3] = 900.0
    dirty = report(pd.DataFrame({"h": height, "w": weight}))
    assert clean["pearson"][0][1] > 0.75
    assert dirty["pearson"][0][1] < 0.3 and dirty["spearman"][0][1] > 0.7


# ---------------------------------------------------------------- which columns, how many
def numeric_frame(n_columns, rows=30):
    rng = np.random.default_rng(0)
    return pd.DataFrame({f"c{i}": rng.normal(size=rows) for i in range(n_columns)})


@pytest.mark.parametrize("n_columns, status", [(0, "not_applicable"), (1, "not_applicable"), (2, "ok"),
                                               (3, "ok"), (50, "ok"), (51, "skipped"), (60, "skipped")])
def test_the_srs_range_of_2_to_50_numeric_columns(n_columns, status):
    df = numeric_frame(n_columns) if n_columns else pd.DataFrame({"t": ["a", "b", "c"] * 10})
    result = report(df)
    assert result["status"] == status
    assert result["n_numeric_columns"] == n_columns
    if status != "ok":
        assert result["columns"] == [] and result["reason"]


def test_only_integer_and_float_columns_are_correlated():
    rng = np.random.default_rng(1)
    n = 60
    df = pd.DataFrame({
        "id": range(1, n + 1),                                          # identifier
        "age": rng.integers(18, 70, n),                                 # integer: yes
        "score": rng.normal(size=n),                                    # float: yes
        "flag": rng.choice(["yes", "no"], n),                           # boolean: no
        "lat": rng.uniform(44, 46, n),                                  # latitude: no
        "city": rng.choice(["Pula", "Zagreb", "Split"], n),             # categorical: no
        "when": pd.date_range("2021-01-01", periods=n).astype(str),     # datetime: no
    })
    result = report(df)
    assert result["columns"] == ["age", "score"] and result["n_numeric_columns"] == 2


def test_constant_columns_are_excluded_and_listed():
    df = pd.DataFrame({"a": [1.5, 2.5, 3.5, 4.5, 9.0], "b": [2.0, 4.1, 5.9, 8.2, 20.0], "k": [7.0] * 5})
    result = report(df)
    assert result["columns"] == ["a", "b"]
    assert result["excluded"] == [{"column": "k", "position": 2, "reason": "constant"}]
    assert result["n_numeric_columns"] == 3


def test_not_enough_columns_left_after_removing_constants():
    df = pd.DataFrame({"a": [1.5, 2.5, 3.5, 4.5], "k": [7.0] * 4, "j": [1.25] * 4})
    result = report(df)
    assert result["status"] == "not_applicable" and len(result["excluded"]) == 2


def test_a_column_with_a_single_value_is_excluded():
    df = pd.DataFrame({"a": [1.5, 2.5, 3.5, 4.5], "b": [np.nan, np.nan, np.nan, 8.5], "c": [1.1, 2.3, 2.9, 4.8]})
    result = report(df)
    assert [e["reason"] for e in result["excluded"]] == ["fewer than 2 values"]
    assert result["columns"] == ["a", "c"]


def test_infinite_values_are_ignored():
    df = pd.DataFrame({"a": [1.5, 2.5, 3.5, 4.5, np.inf, 6.5], "b": [2.0, 4.1, 5.9, 8.2, 3.0, -np.inf]})
    result = report(df)
    assert result["counts"]["pearson"][0][1] == 4
    assert result["pearson"][0][1] == pytest.approx(np.corrcoef([1.5, 2.5, 3.5, 4.5], [2.0, 4.1, 5.9, 8.2])[0, 1])


def test_pairs_without_enough_common_rows_have_no_coefficient():
    df = pd.DataFrame({"a": [1.5, 2.5, 3.5, np.nan, np.nan], "b": [np.nan, np.nan, 9.5, 7.5, 3.5],
                       "c": [1.1, 2.3, 2.9, 4.8, 5.5]})
    result = report(df)
    assert result["counts"]["pearson"][0][1] == 1 and result["pearson"][0][1] is None and result["spearman"][0][1] is None
    assert result["pearson"][0][2] is not None
    json.dumps(result, allow_nan=False)


def test_repeated_column_names_are_kept_apart_by_position():
    df = pd.DataFrame(np.random.default_rng(0).normal(size=(20, 3)), columns=["v", "v", "w"])
    result = report(df)
    assert result["columns"] == ["v", "v", "w"] and result["positions"] == [0, 1, 2]


# ---------------------------------------------------------------- strong correlations (FR-17.2)
def strong_frame():
    rng = np.random.default_rng(5)
    x = rng.normal(size=400)
    return pd.DataFrame({
        "x": x,
        "strong_pos": x + rng.normal(scale=0.3, size=400),          # r about 0.96
        "strong_neg": -x + rng.normal(scale=0.4, size=400),         # r about -0.93
        "medium": x + rng.normal(scale=1.5, size=400),              # r about 0.55
        "noise": rng.normal(size=400),
    })


def test_strong_correlation_list():
    result = report(strong_frame())
    pairs = result["strong"]["pearson"]
    assert [(p["x"], p["y"]) for p in pairs][:2] == [("x", "strong_pos"), ("x", "strong_neg")]
    assert all(abs(p["r"]) >= 0.8 for p in pairs)
    assert [abs(p["r"]) for p in pairs] == sorted((abs(p["r"]) for p in pairs), reverse=True)
    assert any(p["r"] < 0 for p in pairs) and all(p["n"] == 400 for p in pairs)
    assert not any("noise" in (p["x"], p["y"]) or "medium" in (p["x"], p["y"]) for p in pairs)


def test_strong_list_is_sorted_even_when_the_natural_order_is_not():
    rng = np.random.default_rng(8)
    z = rng.normal(size=600)
    df = pd.DataFrame({"a": z + rng.normal(scale=0.6, size=600),       # a-b weakest, then a-c, b-c strongest:
                       "b": z + rng.normal(scale=0.1, size=600),       # the natural (i, j) order is ascending
                       "c": z})
    pairs = report(df)["strong"]["pearson"]
    assert [(p["x"], p["y"]) for p in pairs][0] == ("b", "c")
    assert [abs(p["r"]) for p in pairs] == sorted((abs(p["r"]) for p in pairs), reverse=True) and len(pairs) == 3


def test_each_pair_appears_once():
    pairs = report(strong_frame())["strong"]["pearson"]
    keys = [frozenset((p["x"], p["y"])) for p in pairs]
    assert len(keys) == len(set(keys)) and all(p["x"] != p["y"] for p in pairs)


def test_strong_list_has_one_version_per_method():
    x = np.linspace(0, 12, 200)                                         # exp(x): monotonic, strongly non-linear
    result = report(pd.DataFrame({"x": x, "y": np.exp(x), "z": x ** 2 + 1}))
    assert result["pearson"][0][1] < 0.8 and result["spearman"][0][1] == pytest.approx(1.0)
    assert {(p["x"], p["y"]) for p in result["strong"]["spearman"]} >= {("x", "y"), ("x", "z")}
    assert ("x", "y") not in {(p["x"], p["y"]) for p in result["strong"]["pearson"]}


def test_threshold_is_configurable():
    df = strong_frame()
    assert len(report(df, ProfilingConfig(strong_correlation=0.5))["strong"]["pearson"]) > len(report(df)["strong"]["pearson"])
    assert report(df, ProfilingConfig(strong_correlation=0.99))["strong"]["pearson"] == []
    assert report(df)["strong_threshold"] == 0.8


# ---------------------------------------------------------------- big tables, output format
def test_big_tables_use_a_deterministic_sample():
    df = random_frame(1000, 4)
    config = ProfilingConfig(correlation_max_rows=100)
    first, second = report(df, config), report(df, config)
    assert first["sampled"] == {"pearson": True, "spearman": True}
    assert first["n_rows_used"] == {"pearson": 100, "spearman": 100} and first["n_rows"] == 1000
    assert first == second
    assert max(max(row) for row in first["counts"]["pearson"]) == 100
    full = report(df)
    assert full["sampled"] == {"pearson": False, "spearman": False} and full["n_rows_used"]["pearson"] == 1000


def test_spearman_with_missing_values_uses_a_smaller_sample_but_pearson_does_not():
    df = random_frame(2000, 6)
    df.loc[::10, "c"] = np.nan
    result = report(df, ProfilingConfig(correlation_spearman_nan_max_rows=500))
    assert result["n_rows_used"] == {"pearson": 2000, "spearman": 500}
    assert result["sampled"] == {"pearson": False, "spearman": True}
    assert max(max(row) for row in result["counts"]["spearman"]) == 500
    names = result["columns"]
    both = df["a"].notna() & df["b"].notna()                              # Pearson still uses every row
    assert result["pearson"][names.index("a")][names.index("b")] == pytest.approx(
        sps.pearsonr(df.loc[both, "a"], df.loc[both, "b"])[0], rel=1e-9)


def test_spearman_without_missing_values_uses_every_row():
    df = random_frame(2000, 6)
    result = report(df, ProfilingConfig(correlation_spearman_nan_max_rows=500))
    assert result["n_rows_used"]["spearman"] == 2000 and result["sampled"]["spearman"] is False
    assert result["spearman"][0][1] == pytest.approx(sps.spearmanr(df["a"], df["b"])[0], rel=1e-9)


def test_tables_view_matches_the_matrices():
    result = report(random_frame(50, 2, columns=3))
    for method in ("pearson", "spearman"):
        table = result["tables"][method]
        assert table["columns"] == [""] + result["columns"]
        assert [row[1:] for row in table["rows"]] == result[method]
        assert [row[0] for row in table["rows"]] == result["columns"]


def test_the_input_is_not_modified():
    df = random_frame(60, 1)
    before = df.copy(deep=True)
    report(df)
    pd.testing.assert_frame_equal(df, before)


def test_profile_table_switches_correlation_on_and_off():
    df = random_frame(40, 1)
    assert profile_table(df).correlation["status"] == "ok"
    assert profile_table(df, correlation=False).correlation is None
    assert profile_table(df, correlation=False).correlation_dict() is None
