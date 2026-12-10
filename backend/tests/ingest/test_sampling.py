"""Uniform reservoir sampling for tables above the row limit (SRS 6.1)."""
import numpy as np
import pandas as pd
import pytest

from app.ingest.sampling import ReservoirSampler


def frame(start, stop):
    return pd.DataFrame({"row": np.arange(start, stop), "text": [f"v{i}" for i in range(start, stop)]})


def feed(sampler, total, chunk):
    for start in range(0, total, chunk):
        sampler.add(frame(start, min(start + chunk, total)))
    return sampler.result()


def test_a_small_table_is_returned_whole_and_not_sampled():
    sampler = ReservoirSampler(1000)
    result = feed(sampler, 250, 100)
    assert len(result) == 250 and not sampler.sampled and sampler.total == 250
    assert list(result["row"]) == list(range(250))


def test_exactly_the_limit_is_not_a_sample():
    sampler = ReservoirSampler(300)
    result = feed(sampler, 300, 70)
    assert len(result) == 300 and not sampler.sampled


def test_one_row_over_the_limit_is_a_sample():
    sampler = ReservoirSampler(300)
    result = feed(sampler, 301, 70)
    assert len(result) == 300 and sampler.sampled and sampler.total == 301


@pytest.mark.parametrize("total, k, chunk", [(1000, 100, 64), (5000, 100, 1000), (5000, 1, 333), (777, 776, 50)])
def test_the_sample_has_exactly_k_distinct_rows_in_original_order(total, k, chunk):
    sampler = ReservoirSampler(k, seed=3)
    result = feed(sampler, total, chunk)
    assert len(result) == k and sampler.total == total and sampler.sampled
    rows = list(result["row"])
    assert rows == sorted(rows) and len(set(rows)) == k and min(rows) >= 0 and max(rows) < total
    assert all(t == f"v{r}" for r, t in zip(result["row"], result["text"]))          # rows stay intact


def test_the_same_seed_gives_the_same_sample_whatever_the_chunk_size():
    results = [list(feed(ReservoirSampler(200, seed=7), 5000, chunk)["row"]) for chunk in (1, 13, 200, 999, 5000)]
    assert all(r == results[0] for r in results)


def test_different_seeds_give_different_samples():
    a = list(feed(ReservoirSampler(200, seed=1), 5000, 500)["row"])
    b = list(feed(ReservoirSampler(200, seed=2), 5000, 500)["row"])
    assert a != b


def test_the_sample_is_uniform():
    """Every row must have the same chance k/N of being in the sample."""
    total, k, trials = 60, 12, 3000
    counts = np.zeros(total)
    for seed in range(trials):
        sampler = ReservoirSampler(k, seed=seed)
        for start in range(0, total, 7):                              # chunks that do not divide the total
            sampler.add(frame(start, min(start + 7, total)))
        counts[sampler.result()["row"].to_numpy()] += 1
    expected = trials * k / total                                     # 600 per row
    sigma = np.sqrt(trials * (k / total) * (1 - k / total))           # binomial standard deviation, about 21.9
    assert np.all(np.abs(counts - expected) < 5 * sigma)              # no row is favoured
    assert abs(counts.mean() - expected) < 1e-9
    first_third, last_third = counts[:20].mean(), counts[40:].mean()
    assert abs(first_third - last_third) < 3 * sigma / np.sqrt(20)    # early and late rows are equally likely


def test_late_rows_can_enter_a_full_reservoir():
    sampler = ReservoirSampler(50, seed=11)
    result = feed(sampler, 20_000, 500)
    assert result["row"].max() > 15_000 and result["row"].min() < 5_000


def test_empty_input_and_empty_chunks():
    sampler = ReservoirSampler(10)
    sampler.add(pd.DataFrame({"a": []}))
    assert sampler.total == 0 and list(sampler.result(["a", "b"]).columns) == ["a", "b"]
    sampler.add(frame(0, 3))
    sampler.add(pd.DataFrame({"row": [], "text": []}))
    assert len(sampler.result()) == 3


def test_chunks_with_different_columns_are_combined():
    sampler = ReservoirSampler(100)
    sampler.add(pd.DataFrame({"a": [1, 2]}))
    sampler.add(pd.DataFrame({"a": [3], "b": ["x"]}))
    result = sampler.result()
    assert list(result.columns) == ["a", "b"] and len(result) == 3 and pd.isna(result["b"].iloc[0])


def test_columns_that_appear_after_the_reservoir_started():
    sampler = ReservoirSampler(5, seed=0)
    sampler.add(pd.DataFrame({"a": list(range(10))}))
    sampler.add(pd.DataFrame({"a": list(range(10, 400)), "late": ["x"] * 390}))
    result = sampler.result()
    assert len(result) == 5 and "late" in result.columns


def test_invalid_size():
    with pytest.raises(ValueError):
        ReservoirSampler(0)


def test_memory_stays_bounded_for_a_long_stream():
    sampler = ReservoirSampler(1000, seed=5)
    for start in range(0, 400_000, 20_000):
        sampler.add(frame(start, start + 20_000))
        assert len(sampler._frame) <= 1000 if sampler._frame is not None else True
    assert sampler.total == 400_000 and len(sampler.result()) == 1000
