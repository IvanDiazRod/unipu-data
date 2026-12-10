"""Performance check for FR-P.3 (a 50 MB CSV in under 60 s on the reference server).

Marked `slow`: run with `pytest -m slow`. The budget below is the SRS limit; the reference server
is assumed to be at least as fast as a developer laptop.
"""
import time

import numpy as np
import pandas as pd
import pytest

from app.profiling import profile_table


def synthetic_csv_like(rows: int) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    cities = np.array([f"City{i}" for i in range(300)])
    dates = pd.to_datetime("2015-01-01") + pd.to_timedelta(rng.integers(0, 3000, rows), unit="D")
    return pd.DataFrame({
        "id": np.arange(1, rows + 1).astype(str),
        "amount": np.round(rng.lognormal(3, 1, rows), 2).astype(str),
        "quantity": rng.integers(1, 50, rows).astype(str),
        "city": rng.choice(cities, rows),
        "country": rng.choice(["HR", "SI", "IT", "AT", "DE"], rows),
        "active": rng.choice(["yes", "no"], rows),
        "date": dates.strftime("%d.%m.%Y"),
        "price_eu": [f"{v:.2f}".replace(".", ",") for v in rng.uniform(1, 999, rows)],
        "lat": np.round(rng.uniform(42, 46, rows), 5).astype(str),
        "comment": ["customer left a comment number " + str(i) for i in rng.integers(0, rows, rows)],
    })


@pytest.mark.slow
def test_profiling_500k_rows_within_the_srs_budget():
    df = synthetic_csv_like(500_000)                                 # about 50 MB as a CSV
    started = time.perf_counter()
    profile = profile_table(df)
    elapsed = time.perf_counter() - started
    print(f"profiled {len(df):,} rows x {df.shape[1]} columns in {elapsed:.1f} s")
    types = {c.name: c.detection.type.value for c in profile.columns}
    assert types["id"] == "identifier" and types["amount"] == "float" and types["date"] == "datetime"
    assert elapsed < 60
