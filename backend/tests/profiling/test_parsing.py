import numpy as np
import pandas as pd
import pytest

from app.profiling.parsing import (
    leading_zero_codes, name_tokens, parse_boolean, parse_datetime, parse_numeric,
)


def s(values):
    return pd.Series(values, dtype="string")


@pytest.mark.parametrize(
    "tokens, expected, locale",
    [
        (["1", "2", "3"], [1, 2, 3], "dot"),
        (["1.5", "2.25", "-3"], [1.5, 2.25, -3], "dot"),
        (["+5", "-7", "0"], [5, -7, 0], "dot"),
        ([".5", "0.25"], [0.5, 0.25], "dot"),
        (["1e3", "2.5E-2"], [1000, 0.025], "dot"),
        (["3,14", "2,5"], [3.14, 2.5], "comma"),                      # decimal comma
        (["1.234,56", "7,5"], [1234.56, 7.5], "comma"),               # European thousands + decimal comma
        (["1,234.56", "7.5"], [1234.56, 7.5], "dot"),                 # US thousands
        (["1.234.567", "2.000"], [1234567, 2000], "comma"),           # only the comma reading matches both
        (["1,234", "5,678"], [1234, 5678], "dot"),                    # ambiguous: tie -> dot decimal
    ],
)
def test_numeric_locales(tokens, expected, locale):
    parsed = parse_numeric(s(tokens))
    assert parsed.share == 1.0
    assert parsed.locale == locale
    assert list(parsed.values) == pytest.approx(expected)


@pytest.mark.parametrize(
    "tokens, share",
    [
        (["1", "abc", "2", "3"], 0.75),
        (["inf", "nan", "Infinity"], 0.0),       # not treated as numbers
        (["١٢٣", "x"], 0.0),                     # non-ASCII digits are not numbers
        (["1 000", "2 000"], 0.0),               # space as thousands separator is not supported
        (["12abc", "5.5.5", "--3"], 0.0),
    ],
)
def test_numeric_share(tokens, share):
    assert parse_numeric(s(tokens)).share == pytest.approx(share)


def test_numeric_invalid_tokens_become_nan():
    values = parse_numeric(s(["1", "oops", "3"])).values
    assert values[0] == 1 and np.isnan(values[1]) and values[2] == 3


def test_numeric_empty_input():
    assert parse_numeric(s([])).share == 0.0


@pytest.mark.parametrize(
    "tokens, expected",
    [
        (["01234", "10000", "02000", "30000"], True),      # postcodes
        (["007", "008", "100"], True),
        (["1", "2", "30"], False),
        (["0", "1", "2"], False),                          # a lone 0 is not a code
        (["01", "1", "10"], False),                        # different lengths and few codes
    ],
)
def test_leading_zero_codes(tokens, expected):
    assert leading_zero_codes(s(tokens), 0.05) is expected


@pytest.mark.parametrize(
    "tokens, pair",
    [
        (["true", "false", "TRUE"], ("true", "false")),
        (["Yes", "no", "YES"], ("yes", "no")),
        (["Y", "N", "n"], ("y", "n")),
        (["t", "f"], ("t", "f")),
        (["Da", "ne", "DA"], ("da", "ne")),                    # yes / no in Croatian
        (["1", "0", "1"], ("1", "0")),
    ],
)
def test_boolean_pairs(tokens, pair):
    parsed = parse_boolean(s(tokens))
    assert parsed.share == 1.0
    assert (parsed.true_token, parsed.false_token) == pair
    assert list(parsed.values) == [t.lower() == pair[0] for t in tokens]


def test_boolean_one_zero_needs_both_values():
    assert parse_boolean(s(["1", "1", "1"])).share == 0.0
    assert parse_boolean(s(["0", "0"])).share == 0.0


def test_boolean_does_not_mix_vocabularies():
    assert parse_boolean(s(["yes", "no", "1", "0"])).share == 0.5


def test_boolean_unknown_words_are_not_boolean():
    assert parse_boolean(s(["maybe", "perhaps"])).share == 0.0


@pytest.mark.parametrize(
    "tokens, family, fmt, iso",
    [
        (["05.03.2021", "31.12.2020"], "dot", "%d.%m.%Y", ["2021-03-05", "2020-12-31"]),
        (["05.03.2021.", "31.12.2020."], "dot", "%d.%m.%Y.", ["2021-03-05", "2020-12-31"]),   # Croatian trailing dot
        (["03/05/2021", "12/25/2021"], "slash", "%m/%d/%Y", ["2021-03-05", "2021-12-25"]),    # month first
        (["25/03/2021", "01/02/2021"], "slash", "%d/%m/%Y", ["2021-03-25", "2021-02-01"]),    # first field > 12
        (["03/05/2021", "01/02/2021"], "slash", "%m/%d/%Y", ["2021-03-05", "2021-01-02"]),    # undecided: month first
        (["25-03-2021", "01-02-2021"], "dash", "%d-%m-%Y", ["2021-03-25", "2021-02-01"]),
        (["2021/03/25", "2020/1/5"], "ymd", "%Y/%m/%d", ["2021-03-25", "2020-01-05"]),
        (["2021-03-05", "2020-12-31"], "iso", "ISO 8601", ["2021-03-05", "2020-12-31"]),
    ],
)
def test_datetime_families(tokens, family, fmt, iso):
    parsed = parse_datetime(s(tokens))
    assert parsed.share == 1.0
    assert parsed.family == family
    assert parsed.format == fmt
    assert [str(v)[:10] for v in parsed.values] == iso


def test_datetime_with_time():
    parsed = parse_datetime(s(["05.03.2021 14:30", "06.03.2021 08:05:09"]))
    assert parsed.has_time
    assert str(parsed.values[0]).startswith("2021-03-05T14:30")
    assert str(parsed.values[1]).startswith("2021-03-06T08:05:09")


def test_datetime_iso_timezones_are_converted_to_utc():
    parsed = parse_datetime(s(["2021-03-05T10:00:00Z", "2021-03-05 10:00:00+01:00"]))
    assert [str(v)[:19] for v in parsed.values] == ["2021-03-05T10:00:00", "2021-03-05T09:00:00"]


@pytest.mark.parametrize("token", ["2021-02-30", "31.02.2021", "13/13/2021", "05.03.2021 25:00", "2021-13-01"])
def test_datetime_impossible_dates_are_not_valid(token):
    parsed = parse_datetime(s([token]))
    assert parsed.share == 0.0 and np.isnat(parsed.values[0])


def test_datetime_not_dates():
    assert parse_datetime(s(["hello", "12345", "1.5"])).share == 0.0


@pytest.mark.parametrize(
    "name, words",
    [
        ("customerId", {"customer", "id"}),
        ("userID", {"user", "id"}),
        ("start_lat", {"start", "lat"}),
        ("Latitude", {"latitude"}),
        ("plate", {"plate"}),
        ("zip-code", {"zip", "code"}),
        ("UUID", {"uuid"}),
    ],
)
def test_name_tokens(name, words):
    assert name_tokens(name) == words
