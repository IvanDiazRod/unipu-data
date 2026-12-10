"""From an uploaded file to its profile, including the F06 acceptance criteria."""
import csv
import datetime as dt
import io
import json

import pytest
from file_factory import EXE, Workspace, xlsx_bytes

from app.ingest import LoaderConfig, LoadError, LoadedTable, load_file, profile_file, profile_loaded_table
from app.profiling import ColumnType, summary_csv

T = ColumnType


def profile(content, name, **kwargs):
    with Workspace() as ws:
        path = ws.write(name, content)
        return profile_file(path, name, **kwargs)


def types(profiled):
    return {c.name: c.detection.type for c in profiled.profile.columns}


EMPLOYEES = [("Ana Horvat", 1234.5, "05.03.2021", "da"), ("Marko Kovač", 2100.0, "11.07.2019", "ne"),
             ("Iva Šarić", 1800.75, "01.02.2020", "da"), ("Petar Babić", 2500.25, "28.12.2018", "da"),
             ("Luka Perić", 1950.0, "15.05.2022", "ne"), ("Maja Novak", 2210.8, "09.09.2021", "da"),
             ("Tin Jurić", 1750.0, "30.10.2020", "ne"), ("Ema Vuk", 2050.4, "03.04.2023", "da")]


# ---------------------------------------------------------------- F06 acceptance criteria
def test_csv_with_commas_profiles_correctly():
    text = "name,salary,joined,active\n" + "".join(f"{n},{s},{j},{a}\n" for n, s, j, a in EMPLOYEES)
    loaded, [table] = profile(text, "employees.csv")
    assert loaded.delimiter == "," and types(table) == {
        "name": T.TEXT, "salary": T.FLOAT, "joined": T.DATETIME, "active": T.BOOLEAN}
    assert table.profile.column("salary").stats["max"] == 2500.25


def test_csv_with_semicolons_and_decimal_commas_profiles_correctly():
    text = "name;salary;joined;active\n" + "".join(
        f"{n};{str(s).replace('.', ',')};{j};{a}\n" for n, s, j, a in EMPLOYEES)
    loaded, [table] = profile(text, "employees.csv")
    assert loaded.delimiter == ";"
    assert types(table) == {"name": T.TEXT, "salary": T.FLOAT, "joined": T.DATETIME, "active": T.BOOLEAN}
    assert table.profile.column("salary").stats["max"] == 2500.25            # the decimal comma was understood


def test_xlsx_with_two_sheets_profiles_correctly():
    book = xlsx_bytes({
        "People": [["id", "name", "joined"]] + [[i + 1, n, dt.datetime(2020, 1, 1 + i)] for i, (n, *_) in enumerate(EMPLOYEES)],
        "Salaries": [["name", "salary"]] + [[n, s] for n, s, *_ in EMPLOYEES],
    })
    loaded, profiled = profile(book, "book.xlsx")
    assert [p.table.name for p in profiled] == ["People", "Salaries"]
    assert types(profiled[0]) == {"id": T.IDENTIFIER, "name": T.TEXT, "joined": T.DATETIME}
    assert types(profiled[1])["salary"] == T.FLOAT
    assert profiled[1].profile.table["row_count"] == 8


def test_json_profiles_correctly():
    records = [{"id": i + 1, "name": n, "salary": s, "active": a == "da", "address": {"city": "Pula"}}
               for i, (n, s, _, a) in enumerate(EMPLOYEES)]
    loaded, [table] = profile(json.dumps(records), "employees.json")
    got = types(table)
    assert got["salary"] == T.FLOAT and got["active"] == T.BOOLEAN and got["id"] == T.IDENTIFIER
    assert got["address.city"] == T.CATEGORICAL or got["address.city"] == T.TEXT


def test_a_renamed_exe_is_rejected():
    with Workspace() as ws:
        for name in ("data.csv", "data.xlsx", "data.json"):
            with pytest.raises(LoadError) as error:
                profile_file(ws.write(name, EXE), name)
            assert error.value.code == "unsupported_content" and error.value.status_code == 422
            assert "Windows program" in error.value.message


# ---------------------------------------------------------------- a Croatian Windows export, end to end
def test_croatian_windows_csv():
    text = "ime;grad;plaća;datum;aktivan\n" + "".join(
        f"{n};{c};{str(s).replace('.', ',')};{j};{a}\n"
        for (n, s, j, a), c in zip(EMPLOYEES, ["Šibenik", "Čakovec", "Đakovo", "Žminj", "Ćuprija", "Pula", "Zadar", "Split"]))
    loaded, [table] = profile(text.encode("cp1250"), "zaposlenici.csv")
    assert loaded.encoding == "cp1250" and loaded.delimiter == ";"
    assert [c.name for c in table.profile.columns] == ["ime", "grad", "plaća", "datum", "aktivan"]
    assert types(table)["plaća"] == T.FLOAT and types(table)["datum"] == T.DATETIME
    assert types(table)["aktivan"] == T.BOOLEAN                                # da / ne
    assert loaded.tables[0].frame["grad"].tolist()[:5] == ["Šibenik", "Čakovec", "Đakovo", "Žminj", "Ćuprija"]
    assert table.profile.column("grad").stats["length_max"] == 7


# ---------------------------------------------------------------- samples are declared (SRS 6.1)
def big_csv(rows):
    return "id,value\n" + "".join(f"{i},{i % 97}\n" for i in range(rows))


def test_a_sample_is_stated_in_the_profile():
    loaded, [table] = profile(big_csv(3000), "big.csv", loader_config=LoaderConfig(max_rows=500, chunk_rows=400))
    info = table.profile.table
    assert info["sampled"] is True and info["original_row_count"] == 3000
    assert info["row_count"] == info["sample_rows"] == 500
    assert loaded.tables[0].info()["sampled"] is True


def test_a_complete_table_says_so():
    loaded, [table] = profile(big_csv(300), "small.csv")
    info = table.profile.table
    assert info["sampled"] is False and info["original_row_count"] == info["row_count"] == 300


def test_the_stored_profile_row_keeps_the_sampling_information():
    _, [table] = profile(big_csv(2000), "big.csv", loader_config=LoaderConfig(max_rows=100))
    row = table.profile.to_profile_row()
    json.dumps(row, allow_nan=False)
    assert row["stats_json"]["table"]["sampled"] is True and row["stats_json"]["table"]["original_row_count"] == 2000
    assert row["quality_score"] is not None and row["charts_json"]["columns"]


def test_statistics_of_a_sample_are_close_to_the_whole():
    _, [table] = profile(big_csv(20000), "big.csv", loader_config=LoaderConfig(max_rows=2000, chunk_rows=1500))
    mean = table.profile.column("value").stats["mean"]
    assert abs(mean - 47.9) < 3                                               # the true mean of i % 97 is about 48


# ---------------------------------------------------------------- overrides and the profile of each table
def test_overrides_are_given_per_table():
    book = xlsx_bytes({"A": [["code"], [1], [2], [1]], "B": [["code"], [1], [2], [1]]})
    _, profiled = profile(book, "book.xlsx", overrides={"B": {"code": "categorical"}})
    assert types(profiled[0])["code"] in (T.INTEGER, T.BOOLEAN, T.IDENTIFIER) and types(profiled[1])["code"] == T.CATEGORICAL


def test_profile_loaded_table_works_on_a_table_built_by_hand():
    import pandas as pd
    table = LoadedTable("custom", pd.DataFrame({"x": ["1", "2", "5", "9"]}), total_rows=4, sampled=False)
    assert profile_loaded_table(table).table["original_row_count"] == 4


# ---------------------------------------------------------------- errors and safety
def test_error_payloads_follow_the_api_format():
    with Workspace() as ws:
        with pytest.raises(LoadError) as error:
            load_file(ws.write("data.txt", "hello"))
    payload = error.value.error_payload()
    assert payload == {"error": {"code": "unsupported_extension", "message": error.value.message}}
    assert error.value.status_code == 422


def test_spreadsheet_formulas_in_cells_stay_text_and_are_neutralised_on_export():
    text = "name,note\n=HYPERLINK(1),a\n=HYPERLINK(1),b\n@cmd,c\n+1+1,d\n-2+3,e\nplain,f\n" * 3
    _, [table] = profile(text, "evil.csv")
    column = table.profile.column("name")
    assert column.detection.type in (T.CATEGORICAL, T.TEXT)
    exported = list(csv.DictReader(io.StringIO(summary_csv(table.profile))))
    row = next(r for r in exported if r["column"] == "name")
    assert row["most_frequent"].startswith("'=")


def test_the_loader_never_modifies_the_file():
    with Workspace() as ws:
        path = ws.write("data.csv", "a,b\n1,2\n3,4,5\n")
        before = path.read_bytes()
        load_file(path)
        assert path.read_bytes() == before


def test_a_file_name_with_odd_characters():
    with Workspace() as ws:
        path = ws.write("upload.bin", "a,b\n1,2\n")
        assert load_file(path, "Moji podaci (č, š, ž) 2026.CSV").kind == "csv"
        assert load_file(path, "../../etc/passwd.csv").kind == "csv"
