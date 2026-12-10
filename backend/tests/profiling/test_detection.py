import numpy as np
import pandas as pd
import pytest

from app.profiling import ColumnType, ProfilingConfig, analyze_column

T = ColumnType


def kind(values, name="x", dtype=object, config=None, override=None):
    series = pd.Series(values, dtype=dtype)
    kwargs = {} if config is None else {"config": config}
    return analyze_column(series, name, override=override, **kwargs).detection.type


def analysis(values, name="x", dtype=object, config=None, override=None):
    series = pd.Series(values, dtype=dtype)
    kwargs = {} if config is None else {"config": config}
    return analyze_column(series, name, override=override, **kwargs)


# ---------------------------------------------------------------- booleans
@pytest.mark.parametrize(
    "values",
    [
        ["true", "false", "TRUE", "False"],
        ["yes", "no", "Yes", "NO"],
        ["Y", "N", "y"],
        ["t", "f", "t"],
        ["1", "0", "1", "1", "0"],
        ["yes", "yes", "yes"],                 # constant word column is still Boolean
    ],
)
def test_boolean(values):
    assert kind(values) == T.BOOLEAN


def test_one_zero_column_with_one_value_is_integer_not_boolean():
    assert kind(["1", "1", "1"]) == T.INTEGER
    assert kind(["0", "0", "0", "0"]) == T.INTEGER


def test_boolean_does_not_mix_vocabularies():
    assert kind(["yes", "no", "1", "0"]) != T.BOOLEAN


def test_native_bool_and_zero_one_numbers_are_boolean():
    assert kind([True, False, True], dtype=bool) == T.BOOLEAN
    assert kind([True, False, None], dtype="boolean") == T.BOOLEAN
    assert kind([0, 1, 1, 0, 1], dtype="int64") == T.BOOLEAN
    assert kind([0.0, 1.0, np.nan], dtype="float64") == T.BOOLEAN


def test_boolean_values_and_missing():
    a = analysis(["yes", "no", "", None, "YES"])
    assert a.detection.type == T.BOOLEAN
    assert list(a.values.dropna()) == [True, False, True]
    assert list(a.missing) == [False, False, True, True, False]


# ---------------------------------------------------------------- integers and floats
@pytest.mark.parametrize(
    "values, expected",
    [
        (["1", "2", "3", "40"], T.INTEGER),
        (["-5", "+7", "0", "12"], T.INTEGER),
        (["1", "2.0", "5"], T.INTEGER),               # whole numbers written with .0 are integers
        (["80.0", "75.0", "60.0"], T.INTEGER),
        (["1", "2.5", "3"], T.FLOAT),
        (["1.5", "2.25", "3.125"], T.FLOAT),
        (["1e3", "2e3", "5e3"], T.INTEGER),
        (["1e-3", "2.5e2"], T.FLOAT),
        (["3,14", "2,5", "10,25"], T.FLOAT),            # decimal comma
        (["1.234,56", "2.000,5", "17,25"], T.FLOAT),
        (["1,234.56", "2,000.5", "17.25"], T.FLOAT),
    ],
)
def test_numbers(values, expected):
    assert kind(values) == expected


def test_decimal_comma_is_parsed_correctly():
    a = analysis(["3,14", "2,5", "", "10,25"])
    assert a.detection.type == T.FLOAT
    assert a.detection.details["decimal_separator"] == ","
    assert list(a.values.dropna()) == pytest.approx([3.14, 2.5, 10.25])


def test_padded_numbers_are_still_numbers():
    assert kind([" 12 ", "7  ", "  9"]) == T.INTEGER


def test_95_percent_rule():
    ok = [str(i) for i in range(19)] + ["n/a"]           # exactly 95 %
    assert kind(ok) == T.INTEGER
    a = analysis(ok)
    assert int(a.invalid.sum()) == 1 and not a.missing.any()
    too_many = [str(i) for i in range(18)] + ["n/a", "?"]    # 90 %
    assert kind(too_many) not in (T.INTEGER, T.FLOAT)


def test_non_ascii_digits_are_not_numbers():
    assert kind(["١٢٣", "٤٥٦", "٧٨٩"]) not in (T.INTEGER, T.FLOAT)


# ---------------------------------------------------------------- native dtypes
@pytest.mark.parametrize(
    "values, dtype, expected",
    [
        ([1, 2, 3, 40], "int64", T.INTEGER),
        ([1.0, 2.0, np.nan, 5.0], "float64", T.INTEGER),      # integers made float by a missing cell
        ([1.5, 2.5, np.nan], "float64", T.FLOAT),
        ([1, 2, None, 40], "Int64", T.INTEGER),
        ([1.5, 2.5, None], "Float64", T.FLOAT),
        (["a", "b", "a", "a", "b", "a"], "category", T.CATEGORICAL),
        (["2021-03-05", "2021-04-06"], "datetime64[ns]", T.DATETIME),
    ],
)
def test_native_dtypes(values, dtype, expected):
    series = pd.Series(values)
    series = series.astype(dtype) if dtype != "datetime64[ns]" else pd.to_datetime(series)
    assert analyze_column(series, "x").detection.type == expected


def test_timezone_aware_datetimes_become_naive_utc():
    series = pd.to_datetime(pd.Series(["2021-03-05T10:00:00+01:00"]), utc=True)
    a = analyze_column(series, "when")
    assert a.detection.type == T.DATETIME
    assert str(a.values.iloc[0]) == "2021-03-05 09:00:00"


def test_infinite_values_make_a_float_column():
    assert kind([1.0, np.inf, 3.0], dtype="float64") == T.FLOAT


# ---------------------------------------------------------------- dates
@pytest.mark.parametrize(
    "values",
    [
        ["2021-03-05", "2021-04-06", "2020-01-31"],
        ["2021-03-05T10:00:00", "2021-04-06T11:30:00Z"],
        ["05.03.2021", "06.04.2021", "31.01.2020"],
        ["05.03.2021.", "06.04.2021."],
        ["03/05/2021", "12/25/2021"],
        ["25/03/2021", "01/02/2021"],
        ["25-03-2021", "01-02-2021"],
        ["2021/03/25", "2020/01/05"],
        ["05.03.2021 14:30", "06.04.2021 08:00"],
    ],
)
def test_dates(values):
    assert kind(values) == T.DATETIME


def test_date_format_is_reported_and_values_are_parsed():
    a = analysis(["25/03/2021", "01/02/2021", None])
    assert a.detection.details["format"] == "%d/%m/%Y"
    assert [str(v)[:10] for v in a.values.dropna()] == ["2021-03-25", "2021-02-01"]


def test_integer_years_are_not_dates():
    assert kind(["2019", "2020", "2021", "2019"]) == T.INTEGER


# ---------------------------------------------------------------- identifiers
def test_identifier_by_name():
    assert kind([10, 25, 31, 47], name="id", dtype="int64") == T.IDENTIFIER
    assert kind([10, 25, 31, 47], name="customerId", dtype="int64") == T.IDENTIFIER
    assert kind(["C001", "C002", "C003"], name="code") == T.IDENTIFIER
    assert kind(["a-1", "b-2", "c-3"], name="product_key") == T.IDENTIFIER


def test_small_sequences_are_identifiers_too():
    assert kind(["1", "2", "3"], name="n") == T.IDENTIFIER          # 1..n in order, as the SRS says


def test_identifier_by_sequence():
    assert kind(list(range(1, 11)), name="row", dtype="int64") == T.IDENTIFIER
    assert kind(list(range(0, 10)), name="n", dtype="int64") == T.IDENTIFIER
    assert kind([str(i) for i in range(1, 11)], name="n") == T.IDENTIFIER


@pytest.mark.parametrize(
    "values, name",
    [
        (list(range(2000, 2011)), "year"),            # consecutive but not a row counter
        ([3, 1, 2, 4], "n"),                          # not in order
        ([10, 20, 30, 40], "population"),             # unique numbers, not an id
    ],
)
def test_unique_numbers_that_are_not_identifiers(values, name):
    assert kind(values, name=name, dtype="int64") == T.INTEGER


def test_identifier_needs_to_be_unique_in_every_row():
    assert kind([1, 2, 2, 3], name="id", dtype="int64") == T.INTEGER
    assert kind([1, 2, None, 4], name="id", dtype="Int64") == T.INTEGER      # a missing cell breaks it
    assert kind(["a", "b", "a"], name="id") != T.IDENTIFIER


def test_names_are_matched_on_whole_words():
    assert kind([10, 25, 31, 47], name="paid", dtype="int64") == T.INTEGER
    assert kind([10, 25, 31, 47], name="video", dtype="int64") == T.INTEGER
    assert kind(["Ana", "Marko", "Iva"], name="name") != T.IDENTIFIER


# ---------------------------------------------------------------- latitude / longitude
@pytest.mark.parametrize(
    "name, values, expected",
    [
        ("lat", [45.1, 44.2, 46.0], T.LATITUDE),
        ("Latitude", [45.1, 44.2, -46.0], T.LATITUDE),
        ("start_lat", [45.1, 44.2], T.LATITUDE),
        ("lon", [13.8, 14.1, -120.5], T.LONGITUDE),
        ("lng", [13.8, 14.1], T.LONGITUDE),
        ("Longitude", [13.8, 179.9], T.LONGITUDE),
        ("lat", [45.1, 944.2], T.FLOAT),                 # out of range: just a float
        ("lon", [13.8, 200.5], T.FLOAT),
        ("plate", [45.1, 44.2], T.FLOAT),                # 'lat' only inside another word
        ("temperature", [45.1, 44.2], T.FLOAT),
        ("latitude", [45, 44, 46], T.LATITUDE),          # whole degrees still count
    ],
)
def test_latitude_longitude(name, values, expected):
    assert analyze_column(pd.Series(values), name).detection.type == expected


def test_latitude_as_text_with_decimal_comma():
    a = analysis(["45,81", "44,12", "46,0"], name="lat")
    assert a.detection.type == T.LATITUDE
    assert list(a.values) == pytest.approx([45.81, 44.12, 46.0])


# ---------------------------------------------------------------- leading zeros
def test_codes_with_leading_zeros_stay_text():
    a = analysis(["01234", "10000", "02000", "30000", "01234"], name="postcode")
    assert a.detection.type in (T.CATEGORICAL, T.TEXT)
    assert a.values.iloc[0] == "01234"                      # the zero is not lost


def test_plain_integers_are_not_confused_with_codes():
    assert kind(["1", "20", "300", "4000"]) == T.INTEGER


# ---------------------------------------------------------------- text and categorical
def test_few_categories_are_categorical():
    assert kind(["HR", "SI", "IT", "HR", "HR", "SI"] * 20) == T.CATEGORICAL


def test_long_text_is_text():
    sentence = "This is a fairly long sentence used as a text value number "
    assert kind([sentence + str(i % 3) for i in range(30)]) == T.TEXT


def test_mostly_unique_values_are_text():
    assert kind([f"name{i}" for i in range(100)]) == T.TEXT
    values = [f"name{i % 60}" for i in range(100)]            # 60 % unique
    assert kind(values) == T.TEXT


def test_exactly_at_the_categorical_limits():
    fifty = [f"c{i % 50}" for i in range(500)]               # 50 unique values
    assert kind(fifty) == T.CATEGORICAL
    a = analysis([f"c{i % 51}" for i in range(1000)])        # 51 unique, 5.1 %
    assert a.detection.type == T.CATEGORICAL
    assert a.detection.details.get("high_cardinality") is True


def test_five_percent_unique_is_categorical():
    values = [f"c{i % 100}" for i in range(2000)]            # 100 unique values, 5 % of the rows
    a = analysis(values)
    assert a.detection.type == T.CATEGORICAL
    assert "high_cardinality" not in a.detection.details


def test_many_short_distinct_values_fall_back_to_high_cardinality_categorical():
    rng = np.random.default_rng(0)
    cities = [f"City{i}" for i in range(1000)]
    values = list(rng.choice(cities, size=10_000))           # 1,000 unique in 10,000 rows
    a = analysis(values)
    assert a.detection.type == T.CATEGORICAL
    assert a.detection.details["high_cardinality"] is True


# ---------------------------------------------------------------- edge cases (SRS 14.1)
def test_empty_column_zero_rows():
    a = analysis([])
    assert a.n_rows == 0 and a.detection.type == T.TEXT
    assert a.detection.details["all_missing"] is True


@pytest.mark.parametrize("values", [[None, None, None], ["", "  ", None], [np.nan, np.nan]])
def test_all_missing_column(values):
    a = analysis(values)
    assert a.detection.type == T.TEXT and a.detection.details["all_missing"] is True
    assert a.missing.all()


def test_all_null_numeric_dtype():
    a = analysis([np.nan, np.nan], dtype="float64")
    assert a.missing.all()


@pytest.mark.parametrize(
    "values, expected",
    [(["5"], T.INTEGER), (["5,5"], T.FLOAT), (["Ana"], T.TEXT), (["2021-03-05"], T.DATETIME), (["yes"], T.BOOLEAN)],
)
def test_one_row_column(values, expected):
    assert kind(values) == expected


def test_one_row_named_id():
    assert kind(["7"], name="id") == T.IDENTIFIER


def test_unicode_values_and_names():
    values = ["Zagreb", "Rijeka", "Đakovo", "Čakovec", "Šibenik", "Žminj", "🙂", "Zagreb"] * 5
    a = analysis(values, name="grad_ćirilica_名前")
    assert a.detection.type == T.CATEGORICAL
    assert "Đakovo" in set(a.values.dropna())


def test_mixed_types_below_95_percent_become_text_or_categorical():
    values = ["1", "2", "three", "4", "5", "six", "7", "8", "9", "10"]
    assert kind(values) in (T.TEXT, T.CATEGORICAL)


def test_mixed_python_objects_from_json():
    assert kind([10, 25, 3, "40"]) == T.INTEGER
    assert kind([True, False, True]) == T.BOOLEAN
    assert kind([1, 2.5, None]) == T.FLOAT


def test_blank_cells_are_missing_and_not_invalid():
    a = analysis(["1", "", "  ", "4", None])
    assert a.detection.type == T.INTEGER
    assert list(a.missing) == [False, True, True, False, True]
    assert not a.invalid.any() and a.blank_count == 2


def test_na_is_a_value_unless_configured_as_missing():
    countries = ["NA", "HR", "US", "NA", "HR"] * 10             # NA = Namibia
    assert kind(countries) == T.CATEGORICAL
    assert not analysis(countries).missing.any()

    numbers = ["1", "2", "N/A", "4", "5", "6", "7", "8", "9", "10"] * 2
    config = ProfilingConfig(missing_tokens=frozenset({"n/a"}))
    a = analysis(numbers, config=config)
    assert a.detection.type == T.INTEGER and int(a.missing.sum()) == 2 and not a.invalid.any()


def test_duplicate_index_and_non_default_index_are_fine():
    series = pd.Series(["4", "7", "9"], index=[5, 5, 9])
    assert analyze_column(series, "x").detection.type == T.INTEGER


def test_series_name_is_used_when_no_name_is_given():
    series = pd.Series([10, 25, 31, 47], name="user_id")
    assert analyze_column(series).detection.type == T.IDENTIFIER


# ---------------------------------------------------------------- big columns use a sample
def test_detection_on_a_sample_still_parses_every_value():
    config = ProfilingConfig(detection_sample_size=100)
    numbers = [str(i) for i in range(5000)]
    a = analysis(numbers, config=config, name="n")
    assert a.detection.type == T.IDENTIFIER                           # 0..4999 counter
    assert a.values.notna().all()

    prices = [f"{i},5" for i in range(1000)]
    b = analysis(prices, config=config)
    assert b.detection.type == T.FLOAT and b.values.iloc[10] == 10.5

    dates = ["%02d.%02d.2020" % (1 + i % 28, 1 + i % 12) for i in range(1000)]
    c = analysis(dates, config=config)
    assert c.detection.type == T.DATETIME and c.values.notna().all()

    flags = ["yes", "no"] * 500
    d = analysis(flags, config=config)
    assert d.detection.type == T.BOOLEAN and d.values.notna().all()


def test_sampling_is_deterministic():
    config = ProfilingConfig(detection_sample_size=100)
    values = [str(i % 7) for i in range(3000)]
    first = analysis(values, config=config).detection.to_dict()
    second = analysis(values, config=config).detection.to_dict()
    assert first == second


# ---------------------------------------------------------------- owner overrides (F11)
def test_override_text_column_to_integer_marks_bad_values_invalid():
    a = analysis(["1", "2", "x", "4"], override="integer")
    assert a.detection.type == T.INTEGER and a.detection.overridden
    assert list(a.invalid) == [False, False, True, False]
    assert list(a.values.dropna()) == [1, 2, 4]


def test_override_float_to_integer_rejects_decimals():
    a = analysis([1.0, 2.5, 3.0], dtype="float64", override="integer")
    assert list(a.invalid) == [False, True, False]


def test_override_integer_to_text_keeps_original_text():
    a = analysis(["007", "010", "5"], override=T.TEXT)
    assert a.detection.type == T.TEXT
    assert list(a.values) == ["007", "010", "5"]


def test_override_native_numeric_to_categorical():
    a = analyze_column(pd.Series([1, 2, 1, 2]), "x", override="categorical")
    assert a.detection.type == T.CATEGORICAL
    assert set(a.values.dropna()) == {"1", "2"}


def test_override_to_boolean_and_datetime():
    b = analysis(["yes", "no", "perhaps"], override="boolean")
    assert list(b.invalid) == [False, False, True]
    d = analysis(["05.03.2021", "oops"], override="datetime")
    assert list(d.invalid) == [False, True]


def test_override_latitude_flags_out_of_range():
    a = analysis(["45.1", "100.0", "-20"], override="latitude")
    assert list(a.invalid) == [False, True, False]


def test_unknown_override_is_rejected():
    with pytest.raises(ValueError):
        analysis(["1"], override="banana")


def test_shares_and_reason_are_reported():
    a = analysis(["1", "2", "x", "4"] * 10)
    assert a.detection.match_share >= 0.74 and a.detection.reason
    assert set(a.detection.shares) >= {"boolean", "numeric"}
