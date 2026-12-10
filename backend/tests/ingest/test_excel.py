"""Excel workbook ingestion tests (FR-6.6).

Covers one-table-per-sheet behaviour, worksheet metadata, trimming, cell types,
sampling, profiling and malformed workbooks. The tests also verify that opening a
malformed XLSX does not leave its file handle locked on Windows.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import io

import pytest
from file_factory import OLE2, Workspace, xlsx_bytes, zip_bytes

from app.ingest import LoaderConfig, LoadError, load_file, profile_file


def load_workbook_tables(
    sheets: dict[str, list[list[object]]],
    *,
    filename: str = "book.xlsx",
    config: LoaderConfig | None = None,
):
    """Create a temporary XLSX, load it and return the in-memory result."""
    with Workspace() as workspace:
        path = workspace.write(filename, xlsx_bytes(sheets))

        # Omit the keyword when no override is supplied. Passing config=None
        # would override load_file()'s default LoaderConfig.
        if config is None:
            return load_file(path, filename)

        return load_file(path, filename, config=config)


def test_two_sheets_become_two_tables() -> None:
    """F06 acceptance: an XLSX with two sheets is loaded as two tables."""
    result = load_workbook_tables(
        {
            "People": [["id", "name"], [1, "Ana"], [2, "Marko"]],
            "Cities": [
                ["city", "pop"],
                ["Pula", 52_000],
                ["Rijeka", 128_000],
                ["Zagreb", 770_000],
            ],
        }
    )

    assert result.kind == "xlsx"
    assert [table.name for table in result.tables] == ["People", "Cities"]
    assert result.tables[0].frame.shape == (2, 2)
    assert result.tables[1].frame.shape == (3, 2)
    assert list(result.tables[1].frame.columns) == ["city", "pop"]
    assert result.tables[1].frame["pop"].tolist() == [52_000, 128_000, 770_000]


def test_cell_types_are_preserved() -> None:
    table = load_workbook_tables(
        {
            "Data": [
                ["integer", "decimal", "text", "boolean", "date"],
                [1, 1.5, "x", True, dt.datetime(2021, 3, 5)],
                [2, 2.5, "y", False, dt.datetime(2021, 3, 6, 14, 30)],
            ]
        }
    ).tables[0]
    frame = table.frame

    assert str(frame["integer"].dtype) == "int64"
    assert str(frame["decimal"].dtype) == "float64"
    assert frame["boolean"].tolist() == [True, False]
    assert str(frame["date"].dtype).startswith("datetime64")
    assert frame["date"].iloc[1].hour == 14


def test_leading_and_trailing_blank_rows_and_columns_are_trimmed() -> None:
    rows = [
        [None, None, None],
        [None, None, None],
        ["a", "b", None],
        [1, 2, None],
        [3, 4, None],
        [None, None, None],
        [None, None, None],
    ]

    table = load_workbook_tables({"Data": rows}).tables[0]

    assert table.frame.shape == (2, 2)
    assert list(table.frame.columns) == ["a", "b"]
    assert table.total_rows == 2


def test_blank_rows_between_data_are_preserved_as_missing_values() -> None:
    table = load_workbook_tables(
        {"Data": [["a", "b"], [1, 2], [None, None], [None, None], [5, 6]]}
    ).tables[0]

    assert table.total_rows == 4
    assert table.frame["a"].isna().tolist() == [False, True, True, False]


def test_empty_and_non_text_header_cells_receive_column_names() -> None:
    table = load_workbook_tables(
        {"Data": [["a", None, 2021, "a"], [1, 2, 3, 4]]}
    ).tables[0]

    assert list(table.frame.columns) == ["a", "Unnamed: 1", "2021", "a"]


def test_empty_headered_columns_are_kept_and_unheaded_data_columns_are_named() -> None:
    table = load_workbook_tables(
        {"Data": [["a", "b"], [1, None], [2, None]]}
    ).tables[0]
    assert table.frame.shape == (2, 2)
    assert table.frame["b"].isna().all()

    wider_table = load_workbook_tables(
        {"Data": [["a"], [1, 99], [2, 98]]}
    ).tables[0]
    assert list(wider_table.frame.columns) == ["a", "Unnamed: 1"]
    assert wider_table.frame["Unnamed: 1"].tolist() == [99, 98]


def test_empty_sheets_are_skipped_with_warnings() -> None:
    result = load_workbook_tables(
        {
            "Empty": [],
            "Data": [["a"], [1]],
            "Blank": [[None, None]],
        }
    )

    assert [table.name for table in result.tables] == ["Data"]
    assert len(result.warnings) == 2
    assert "Empty" in result.warnings[0]


def test_workbook_without_any_data_is_rejected() -> None:
    with pytest.raises(LoadError) as error:
        load_workbook_tables({"Empty A": [], "Empty B": [[None]]})

    assert error.value.code == "empty_file"


def test_hidden_sheets_are_flagged() -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.active.title = "Visible"
    workbook.active.append(["a"])
    workbook.active.append([1])

    hidden_sheet = workbook.create_sheet("Secret")
    hidden_sheet.append(["b"])
    hidden_sheet.append([2])
    hidden_sheet.sheet_state = "hidden"

    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()

    with Workspace() as workspace:
        path = workspace.write("book.xlsx", buffer.getvalue())
        tables = load_file(path).tables

    assert [(table.name, table.hidden) for table in tables] == [
        ("Visible", False),
        ("Secret", True),
    ]


def test_formula_cells_return_saved_values_or_missing_values() -> None:
    table = load_workbook_tables(
        {"Data": [["a", "b"], [1, "=A2*2"], [2, "=A3*2"]]}
    ).tables[0]

    assert table.frame["a"].tolist() == [1, 2]
    # openpyxl writes formulas without calculated values; data_only=True returns None.
    assert table.frame["b"].isna().all()


def test_large_worksheet_is_sampled_with_stable_row_order() -> None:
    rows = [["id", "value"], *[[index, index * 2] for index in range(1_500)]]
    table = load_workbook_tables(
        {"Big": rows},
        config=LoaderConfig(max_rows=100, chunk_rows=300),
    ).tables[0]

    assert table.sampled
    assert table.total_rows == 1_500
    assert table.sample_rows == 100

    identifiers = table.frame["id"].tolist()
    assert identifiers == sorted(identifiers)
    assert table.frame["value"].tolist() == [value * 2 for value in identifiers]


def test_chunk_size_does_not_change_the_loaded_result() -> None:
    rows = [["id", "value"], *[[index, index % 7] for index in range(800)]]

    small_chunks = load_workbook_tables(
        {"Data": rows}, config=LoaderConfig(chunk_rows=64)
    ).tables[0].frame
    large_chunks = load_workbook_tables(
        {"Data": rows}, config=LoaderConfig(chunk_rows=1_000)
    ).tables[0].frame

    assert small_chunks.equals(large_chunks)


def test_unicode_sheet_names_and_values_are_preserved() -> None:
    table = load_workbook_tables(
        {"Županija": [["grad"], ["Đakovo"], ["Šibenik"]]}
    ).tables[0]

    assert table.name == "Županija"
    assert table.frame["grad"].tolist() == ["Đakovo", "Šibenik"]


def test_too_many_columns_are_rejected() -> None:
    rows = [[f"c{index}" for index in range(60)], list(range(60))]

    with pytest.raises(LoadError) as error:
        load_workbook_tables(
            {"Data": rows},
            config=LoaderConfig(max_columns=50),
        )

    assert error.value.code == "too_many_columns"


def test_malformed_workbook_is_rejected_and_file_handle_is_released() -> None:
    """A damaged XLSX must raise LoadError and must not remain locked on Windows."""
    broken_workbook = zip_bytes(
        {
            "[Content_Types].xml": b"<Types/>",
            "xl/workbook.xml": b"not xml at all",
        }
    )

    with Workspace() as workspace:
        path = workspace.write("broken.xlsx", broken_workbook)

        with pytest.raises(LoadError) as error:
            load_file(path)

        assert error.value.code == "excel_error"
        assert "could not be" in error.value.message.lower()

        # On Windows this raises PermissionError if openpyxl leaked the file handle.
        path.unlink()
        assert not path.exists()


def test_profile_file_profiles_each_sheet_in_a_two_sheet_workbook() -> None:
    with Workspace() as workspace:
        path = workspace.write(
            "book.xlsx",
            xlsx_bytes(
                {
                    "People": [
                        ["id", "name", "joined"],
                        [1, "Ana", dt.datetime(2020, 1, 5)],
                        [2, "Marko", dt.datetime(2021, 6, 7)],
                        [3, "Iva", dt.datetime(2019, 2, 3)],
                    ],
                    "Cities": [
                        ["city", "pop"],
                        ["Pula", 52_000.5],
                        ["Rijeka", 128_000.5],
                        ["Zagreb", 770_000.5],
                    ],
                }
            ),
        )
        loaded, profiled = profile_file(path)

    assert loaded.kind == "xlsx"
    assert [item.table.name for item in profiled] == ["People", "Cities"]

    people_types = {
        column.name: column.detection.type.value
        for column in profiled[0].profile.columns
    }
    city_types = {
        column.name: column.detection.type.value
        for column in profiled[1].profile.columns
    }

    assert people_types["joined"] == "datetime"
    assert people_types["id"] == "identifier"
    assert city_types["pop"] == "float"


def test_xls_without_xlrd_returns_the_documented_error() -> None:
    with Workspace() as workspace:
        path = workspace.write("old.xls", OLE2)

        if importlib.util.find_spec("xlrd") is None:
            with pytest.raises(LoadError) as error:
                load_file(path)

            assert error.value.code == "xls_unsupported"
            assert "xlsx" in error.value.message.lower()
        else:
            # The fixture contains only an OLE2 signature, not a valid XLS workbook.
            with pytest.raises(LoadError) as error:
                load_file(path)

            assert error.value.code == "excel_error"