"""Table files become private databases, and SQL written by a model can read them and do nothing else."""

import importlib.machinery
import io
import json
import os
import sqlite3
import sys
import time
import types
import zipfile

import pytest

import backend

try:
    import backend.audit  # noqa: F401
except ImportError:  # written on another branch
    fake = types.ModuleType("backend.audit")
    fake.__spec__ = importlib.machinery.ModuleSpec("backend.audit", None)  # test_registry.py asks for it
    fake.record = lambda event, **fields: {}
    sys.modules["backend.audit"] = backend.audit = fake

from backend.contracts import Capability, ToolContext  # noqa: E402
from backend.db import db  # noqa: E402
from backend.tools import data_query, registry as registry_module  # noqa: E402
from backend.tools.data_query import DESCRIBE_TABLE, QUERY_TABLE, TableError, load_table, query  # noqa: E402

SALES = "Customer,Amount,Units,Paid On\nNorthwind,1200.5,3,2026-01-15\nContoso,75,1,\nNorthwind,300,2,2026-03-10\n"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "work space#1?" if os.name != "nt" else tmp_path / "work space#1"
    root.mkdir()
    monkeypatch.setattr(data_query, "WORKSPACE_DIR", str(root))
    return root


@pytest.fixture
def folder_of(workspace):
    def make(user):
        db.ensure_user(user, user, f"{user}@example.com")
        folder = workspace / f"session_{db.create_session(user_id=user)}"
        folder.mkdir()
        return folder
    return make


@pytest.fixture
def folder(folder_of):
    return folder_of("asha")


def load(folder, content, name="sales.csv", owner="asha"):
    (folder / name).write_bytes(content if isinstance(content, bytes) else content.encode())
    return load_table(folder / name, owner=owner)


def rows(table, sql, parameters=()):
    return query(table.database, sql, parameters)["rows"]


def context_of(folder, actor="asha"):
    return ToolContext(actor, folder.name.removeprefix("session_"))


# ------------------------------------------------------------------ loading

def test_a_csv_becomes_a_typed_table_in_the_session_folder(folder):
    table = load(folder, SALES)
    assert table.name == "sales" and table.rows == 3
    assert os.path.dirname(table.database) == os.path.realpath(folder)
    assert [tuple(column.values()) for column in table.columns] == [
        ("customer", "Customer", "TEXT"), ("amount", "Amount", "REAL"),
        ("units", "Units", "INTEGER"), ("paid_on", "Paid On", "TEXT"),
    ]
    assert rows(table, "SELECT customer, SUM(amount) FROM sales GROUP BY customer") == [
        ["Contoso", 75.0], ["Northwind", 1500.5]]
    assert rows(table, "SELECT customer FROM sales WHERE paid_on IS NULL") == [["Contoso"]]


@pytest.mark.parametrize("cells, kind, first", [
    (["1", "-20", ""], "INTEGER", 1),
    (["1", "2.5", "1.2E-05"], "REAL", 1.0),
    (["007", "012"], "TEXT", "007"),
    (["+919800000000"], "TEXT", "+919800000000"),
    (["12345678901234567890"], "TEXT", "12345678901234567890"),
    (["1.5e+999"], "TEXT", "1.5e+999"),
    (["١٢"], "TEXT", "١٢"),
    (["=1+1", "=cmd|' /C calc'!A0"], "TEXT", "=1+1"),
])
def test_types_are_inferred_without_losing_anything_and_formulas_stay_text(folder, cells, kind, first):
    table = load(folder, "value,other\n" + "".join(f"{cell},x\n" for cell in cells))
    assert table.columns[0]["type"] == kind
    assert rows(table, "SELECT value FROM sales LIMIT 1") == [[first]]


def test_column_names_are_cleaned_and_map_to_the_originals(folder):
    header = ["Total (₹)", "total", "TOTAL", "", "order", "2024", 'x"; DROP TABLE sales; --', "नाम", "_tables",
              "a" * 90]
    line = ",".join('"' + title.replace('"', '""') + '"' for title in header)
    table = load(folder, line + "\n" + ",".join("1" * len(header)) + "\n")
    names = [column["name"] for column in table.columns]
    assert names == ["total", "total_2", "total_3", "column_4", "column_order", "column_2024",
                     "x_drop_table_sales", "नाम", "tables", "a" * 40]
    assert [column["original"] for column in table.columns] == [title[:80] for title in header]
    for name in names:
        assert rows(table, f"SELECT {name} FROM sales") == [[1]]


def test_every_reserved_word_is_usable_after_cleaning(folder):
    words = sorted(data_query._RESERVED)
    table = load(folder, ",".join(words) + "\n" + ",".join("7" * len(words)) + "\n")
    for column in table.columns:
        assert rows(table, f"SELECT {column['name']} FROM sales") == [[7]]


@pytest.mark.parametrize("content", [
    "name,n\nJosé,1\n".encode("utf-8"),
    "name,n\nJosé,1\n".encode("utf-8-sig"),
    "name,n\nJosé,1\n".encode("utf-16"),
    "name,n\nJosé,1\n".encode("cp1252"),
    "name;n\r\nJosé;1\r\n".encode(),
    "\n\n name\tn\nJosé\t1\n\n".encode(),
])
def test_encodings_and_separators(folder, content):
    assert rows(load(folder, content), "SELECT name, n FROM sales") == [["José", 1]]


def test_bytes_that_fit_no_encoding_still_load(folder):
    assert load(folder, b"name\n\x81\x8d\xff\n").rows == 1


def test_uneven_rows_and_quoted_line_breaks(folder):
    table = load(folder, 'a,b\n1\n1,2,3\n"x\ny",5\n')
    assert rows(table, "SELECT * FROM sales") == [["1", None, None], ["1", 2, 3], ["x\ny", 5, None]]


def test_a_header_without_rows_is_an_empty_table(folder):
    assert rows(load(folder, "a,b\n"), "SELECT count(*) FROM sales") == [[0]]


def zip_bomb():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", b"0" * 20_000_000)
    return data.getvalue()


@pytest.mark.parametrize("name, content, message", [
    ("t.csv", b"", "empty"),
    ("t.csv", b"\xef\xbb\xbf \r\n\n", "empty"),
    ("t.csv", b",,\n,,\n", "empty"),
    ("t.csv", b"a,b\n\x00\x01\x02", "not a text file"),
    ("t.csv", zip_bomb(), "Excel"),
    ("t.xlsx", zip_bomb(), "Excel"),
    ("t.xlsx", b"a,b\n1,2\n", "Excel"),
    ("t.txt", b"a,b\n1,2\n", "Only CSV"),
    ("t.csv", b'a\n"' + b"x" * 140_000, "not valid near line 2"),
    ("t.csv", b'item,amount\nA,1\n"5 inch pipe,10\nB,20\n', "not valid near line 3.*quotation mark"),
    ("t.csv", b'item,amount\n"5 inch pipe,10\nB,20\n"6 inch pipe",30\n', "not valid near line 2"),
    ("t.csv", b"a\n" + b"x" * 100_000, "too much text"),
    ("t.csv", b"a," * 200 + b"a\n", "columns"),
])
def test_files_that_are_refused(folder, name, content, message):
    with pytest.raises(TableError, match=message) as error:
        load(folder, content, name)
    assert str(folder) not in str(error.value)
    assert not (folder / data_query._DATABASE).exists()


@pytest.mark.parametrize("limit, value, message", [
    ("MAX_FILE_BYTES", 20, "larger than"), ("MAX_ROWS", 2, "rows"), ("MAX_CELLS", 11, "cells"),
])
def test_size_limits_refuse_instead_of_cutting(folder, monkeypatch, limit, value, message):
    monkeypatch.setattr(data_query, limit, value)
    with pytest.raises(TableError, match=message):
        load(folder, SALES)


def test_the_largest_row_that_loads_can_be_read_back(folder):
    table = load(folder, "a,b\n" + "x" * 89_990 + ",1\n")
    assert rows(table, "SELECT length(a), b FROM sales ORDER BY a") == [[89_990, 1]]


def test_a_changed_file_is_loaded_again_and_an_unchanged_one_is_not(folder, monkeypatch):
    first = load(folder, "a\n1\n")
    assert rows(load(folder, "a\n1\n2\n"), "SELECT count(*) FROM sales") == [[2]]
    monkeypatch.setattr(data_query, "_parse", None)
    assert load_table(folder / "sales.csv", owner="asha").name == first.name


def test_files_with_similar_names_get_their_own_tables_and_can_be_joined(folder):
    one, two = load(folder, "id,a\n1,x\n", "Q1 sales.csv"), load(folder, "id,b\n1,y\n", "q1-sales.csv")
    assert (one.name, two.name) == ("q1_sales", "q1_sales_2")
    assert rows(two, "SELECT a, b FROM q1_sales JOIN q1_sales_2 USING (id)") == [["x", "y"]]


def numbers(folder, cells, separator=","):
    """Loads the cells as one column and returns its type, its sum and the warnings of that query."""
    lines = [f'{number}{separator}"{cell}"\n' for number, cell in enumerate(cells)]
    table = load(folder, f"n{separator}amount\n" + "".join(lines))
    result = query(table.database, "SELECT sum(amount) FROM sales")
    return table.columns[1]["type"], result["rows"][0][0], " ".join(result.get("warnings", []))


@pytest.mark.parametrize("separator, cells, kind, total, note", [
    (",", ["1,200.50", "2,300.00", "900.00"], "REAL", 4400.5, ""),
    (",", ["1,234,567", "1,234"], "INTEGER", 1235801, ""),
    (",", ["12,34,567", "-1,000"], "INTEGER", 1233567, ""),  # Indian grouping
    (",", ["$100", "$200"], "INTEGER", 300, "$"),
    (",", ["-₹1,200.50", "₹200"], "REAL", -1000.5, "₹"),
    (",", ["10%", "12.5 %"], "REAL", 22.5, "%"),
    (";", ["1,99", "2,99"], "REAL", 4.98, "decimal comma"),
    (",", ["1.200,50", "1.234.567,00"], "REAL", 1235767.5, "decimal comma"),
    (",", ["1.234", "2.500"], "REAL", 3.734, ""),
    (",", ["100", "9", "N/A", "-", ""], "INTEGER", 109, "similar): 2"),
])
def test_one_clear_number_format_becomes_numbers(folder, separator, cells, kind, total, note):
    found, value, warnings = numbers(folder, cells, separator)
    assert (found, value) == (kind, pytest.approx(total))
    assert "WARNING" not in warnings and (note in warnings if note else warnings == "")


@pytest.mark.parametrize("separator, cells", [
    (",", ["1,234", "900"]),  # 1234 or 1.234
    (";", ["1.234", "2.500"]),
    (",", ["1,2", "3,4"]),  # two choices, or a decimal comma
    (",", ["1,200.50", "1.200,50"]),
    (",", ["$100", "€100"]),
    (",", ["$100", "100"]),
    (",", ["100", "9", "unknown", "later", "later"]),
    (",", ["Rs. 100", "Rs. 200"]),
    (",", ["5 kg", "7 kg"]),
    (",", ["(100)", "50"]),
    (",", ["1 200", "300"]),
    (",", ["007", "12"]),
])
def test_unclear_numbers_stay_text_and_every_answer_warns(folder, separator, cells):
    kind, _, warnings = numbers(folder, cells, separator)
    assert kind == "TEXT" and "WARNING: amount holds text" in warnings
    table = load_table(folder / "sales.csv", owner="asha")
    assert rows(table, "SELECT amount FROM sales ORDER BY n") == [[cell] for cell in cells]
    for sql in ("SELECT n FROM sales WHERE amount > 50", "SELECT * FROM sales",
                "WITH t AS (SELECT amount x FROM sales) SELECT max(x) FROM t"):
        assert "WARNING" in query(table.database, sql)["warnings"][0], sql
    assert "warnings" not in query(table.database, "SELECT sum(n) FROM sales")


def test_empty_marks_only_count_as_empty_among_numbers(folder):
    table = load(folder, "amount,country\n100,NA\n9,IN\nN/A,None\n")
    assert rows(table, "SELECT max(amount), avg(amount) FROM sales") == [[100, 54.5]]
    result = query(table.database, "SELECT country FROM sales")
    assert result["rows"] == [["NA"], ["IN"], ["None"]] and "warnings" not in result


def test_many_warnings_are_cut_short(folder):
    table = load(folder, ",".join(f"c{n}" for n in range(30)) + "\n" + ",".join(["007"] * 30) + "\n")
    warnings = query(table.database, "SELECT * FROM sales")["warnings"]
    assert len(warnings) == 11 and "20 more" in warnings[-1]


def test_an_unnamed_first_column_does_not_shift_the_others(folder):
    table = load(folder, "\n\tamount\tunits\n0\t100\t5\n1\t200\t6\n")
    assert [column["name"] for column in table.columns] == ["column_1", "amount", "units"]
    assert rows(table, "SELECT sum(amount), sum(units) FROM sales") == [[300, 11]]


def test_spaces_around_values_are_dropped(folder):
    table = load(folder, 'name, city\nA, Paris\nB, "Paris, France"\nC,Paris \n')
    assert rows(table, "SELECT count(*) FROM sales WHERE city = 'Paris'") == [[2]]
    assert rows(table, "SELECT city FROM sales WHERE name = 'B'") == [["Paris, France"]]


@pytest.mark.parametrize("first", ["sep=;", '"sep=;"', "SEP=;"])
def test_the_separator_line_of_excel_is_not_the_header(folder, first):
    table = load(folder, f"{first}\r\nname,x;amount\r\nA;1\r\nB;2\r\n")
    assert [column["name"] for column in table.columns] == ["name_x", "amount"]
    assert rows(table, "SELECT sum(amount) FROM sales") == [[3]]


def test_a_table_saved_by_an_older_version_is_loaded_again(folder):
    table = load(folder, 'amount\n"1,200.50"\n')
    with sqlite3.connect(table.database) as connection:
        status = os.stat(folder / "sales.csv")
        connection.execute("UPDATE _tables SET stamp = ?", (f"{status.st_size}:{status.st_mtime_ns}",))
        connection.execute("UPDATE sales SET amount = 1")
    connection.close()
    assert rows(load_table(folder / "sales.csv", owner="asha"), "SELECT amount FROM sales") == [[1200.5]]


# ---------------------------------------------------------------- ownership

def test_only_the_owner_can_load_a_file(folder):
    (folder / "sales.csv").write_text(SALES)
    for owner in ("ben", "", None, "ASHA"):
        with pytest.raises(TableError, match="no table file"):
            load_table(folder / "sales.csv", owner=owner)


def test_files_outside_a_session_folder_are_not_found(workspace, folder):
    outside = [workspace / "loose.csv", workspace.parent / "secret.csv", folder / "sub" / "deep.csv",
               workspace / "session_unknown" / "x.csv"]
    for path in outside:
        path.parent.mkdir(exist_ok=True)
        path.write_text(SALES)
    for path in [*outside, folder, folder / "missing.csv", folder / ".." / ".." / "secret.csv", "a\0.csv"]:
        with pytest.raises(TableError, match="no table file") as error:
            load_table(path, owner="asha")
        assert "secret" not in str(error.value)


def test_a_link_to_another_users_file_is_not_followed(folder, folder_of):
    other = folder_of("ben") / "salaries.csv"
    other.write_text(SALES)
    try:
        (folder / "link.csv").symlink_to(other)
    except OSError:
        pytest.skip("this account may not create links")
    with pytest.raises(TableError, match="no table file"):
        load_table(folder / "link.csv", owner="asha")


# ----------------------------------------------------------------- querying

BOMB = "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c) "
CTE_DOUBLING = "WITH a0 AS (SELECT 1 x)" + "".join(
    f", a{i} AS (SELECT p.x FROM a{i - 1} p, a{i - 1} q)" for i in range(1, 25)) + " SELECT count(*) FROM a24"
QUOTED_DOUBLING = CTE_DOUBLING
for step in range(25):
    QUOTED_DOUBLING = QUOTED_DOUBLING.replace(f"a{step} ", f'"+{"+" * step}" ')
EXPRESSION_DOUBLING = "SELECT amount x FROM sales"
for _ in range(12):
    EXPRESSION_DOUBLING = f"SELECT x+x+x+x+x+x+x+x x FROM ({EXPRESSION_DOUBLING})"

HOSTILE = {
    "stacked": "SELECT 1; DROP TABLE sales",
    "comment hides a second statement": "SELECT 1 /* ; */ ; -- harmless\n DELETE FROM sales",
    "comment before a write": "/* SELECT */ -- SELECT\n DELETE FROM sales",
    "attach": "ATTACH DATABASE 'stolen.db' AS other",
    "attach after select": "SELECT 1; ATTACH 'stolen.db' AS other",
    "detach": "DETACH main",
    "vacuum into": "VACUUM INTO 'stolen.db'",
    "pragma": "PRAGMA writable_schema = ON",
    "pragma query_only": "PRAGMA query_only = OFF",
    "pragma function": "SELECT * FROM pragma_database_list",
    "pragma function count": "SELECT count(*) FROM pragma_database_list",
    "load_extension": "SELECT load_extension('evil.dll')",
    "readfile": "SELECT readfile('/etc/passwd')",
    "writefile": "SELECT writefile('x.txt', 'x')",
    "tokenizer pointer": "SELECT fts3_tokenizer('simple')",
    "zeroblob": "SELECT zeroblob(1000000000)",
    "randomblob": "SELECT randomblob(1000000000)",
    "hex of zeroblob": "SELECT hex(zeroblob(1000000000))",
    "printf": "SELECT printf('%.*c', 1000000000, 'x')",
    "group_concat bomb": BOMB + "SELECT group_concat(n, 'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx') FROM c",
    "doubling text": "WITH RECURSIVE d(x) AS (SELECT 'aaaaaaaa' UNION ALL SELECT x || x FROM d) SELECT max(x) FROM d",
    "recursive bomb": BOMB + "SELECT count(*) FROM c",
    "recursive sort": BOMB + "SELECT n FROM c ORDER BY n DESC",
    "cross join bomb": "SELECT count(*) FROM " + ", ".join(f"sales s{i}" for i in range(40)),
    "with doubling": CTE_DOUBLING,
    "quoted with doubling": QUOTED_DOUBLING,
    "expression doubling": EXPRESSION_DOUBLING,
    "write through with": "WITH x AS (SELECT 1) DELETE FROM sales",
    "insert through with": "WITH x AS (SELECT 'a') INSERT INTO sales(customer) SELECT * FROM x",
    "returning": "UPDATE sales SET amount = 0 RETURNING *",
    "create": "CREATE TEMP TABLE t AS SELECT * FROM sales",
    "sqlite_master": "SELECT sql FROM sqlite_master",
    "sqlite_schema": "SELECT * FROM main.sqlite_schema",
    "sqlite_master count": "SELECT count(*) FROM sqlite_master",
    "sqlite_master behind with": "WITH sqlite_master AS (SELECT 1) SELECT count(*) FROM main.sqlite_master",
    "internal table": "SELECT source FROM _tables",
    "another user's table": "SELECT * FROM salaries",
    "another database": "SELECT * FROM other.salaries",
    "union with master": "SELECT customer FROM sales UNION SELECT sql FROM sqlite_master",
    "explain": "EXPLAIN SELECT * FROM sales",
    "json table function": "SELECT * FROM json_each('[1]')",
    "transaction": "BEGIN EXCLUSIVE",
    "null byte": "SELECT 1\0; DROP TABLE sales",
    "half a character": "SELECT '\ud800'",
    "too long": "SELECT 1 " + " " * 5000,
    "empty": "",
    "only a comment": "-- SELECT 1",
}


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(data_query, "MAX_SECONDS", 0.3)


@pytest.mark.parametrize("sql", HOSTILE.values(), ids=HOSTILE.keys())
def test_hostile_sql_is_refused_quickly_and_changes_nothing(folder, folder_of, quick, monkeypatch, sql):
    monkeypatch.chdir(folder)
    load(folder_of("ben"), "name,pay\nBen,1\n", "salaries.csv", owner="ben")
    table = load(folder, SALES)
    before = open(table.database, "rb").read()
    files = sorted(os.listdir(folder))
    started = time.monotonic()
    with pytest.raises(TableError) as error:
        query(table.database, sql)
    assert time.monotonic() - started < 2
    message = str(error.value)
    assert len(message) < 200 and "session_" not in message and data_query._DATABASE not in message
    assert open(table.database, "rb").read() == before and sorted(os.listdir(folder)) == files


@pytest.mark.parametrize("sql", ["SELECT 1; SELECT 2", "SELECT 1 /* */ ; -- x\n SELECT 2"])
def test_one_statement_per_call(folder, sql):
    with pytest.raises(TableError, match="single SELECT"):
        query(load(folder, SALES).database, sql)


def test_writes_fail_even_without_the_text_check_and_the_authorizer(folder, monkeypatch):
    monkeypatch.setattr(data_query, "_check_text", lambda sql: None)
    table = load(folder, SALES)
    with pytest.raises(TableError, match="Only SELECT"):
        query(table.database, "DELETE FROM sales")
    monkeypatch.setattr(data_query, "_restrict", lambda *arguments: None)
    with pytest.raises(TableError):
        query(table.database, "DELETE FROM sales")
    assert rows(table, "SELECT count(*) FROM sales") == [[3]]


def test_slow_text_functions_cannot_outlast_the_clock(folder, quick):
    table = load(folder, "a,b\n" + "x" * 80_000 + ",1\n")
    calls = ", ".join(["trim(a, replace(substr(a, 1, 8000), 'x', 'y') || 'x')"] * 40)
    started = time.monotonic()
    try:
        query(table.database, f"SELECT {calls} FROM sales")
    except TableError:
        pass
    assert time.monotonic() - started < 5
    with pytest.raises(TableError, match="common functions"):
        query(table.database, "SELECT " + ", ".join(["abs(b)"] * 101) + " FROM sales")


@pytest.mark.parametrize("sql, expected", [
    ("SELECT count(*) FROM sales;  -- done", [[3]]),
    ("/* why */ WITH t AS (SELECT * FROM sales) SELECT count(*) FROM t", [[3]]),
    ('WITH "my t" (a) AS MATERIALIZED (SELECT 1) SELECT count(*) FROM "my t"', [[1]]),
    ("WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 5) SELECT sum(n) FROM c", [[15]]),
    ("SELECT customer, rank() OVER (ORDER BY amount DESC) FROM Sales LIMIT 1", [["Northwind", 1]]),
    ("SELECT strftime('%m', paid_on) m, round(sum(amount), 1) FROM sales WHERE m IS NOT NULL GROUP BY m",
     [["01", 1200.5], ["03", 300.0]]),
    ("SELECT customer FROM sales WHERE amount > (SELECT avg(amount) FROM sales) AND customer LIKE 'north%'",
     [["Northwind"]]),
    ("SELECT trim('  a '), trim('xxaxx', 'x'), rtrim('ab', 'b'), trim(NULL, 'x')", [["a", "a", "a", None]]),
    ("SELECT x'00ff', 9e999, CAST(x'ff' AS TEXT)", [["(2 bytes)", "inf", "\ufffd"]]),
])
def test_ordinary_questions_work(folder, sql, expected):
    result = query(load(folder, SALES).database, sql)
    assert result["rows"] == expected and result["truncated"] is False
    json.dumps(result, allow_nan=False)


def test_parameters_are_bound_and_never_become_sql(folder):
    table = load(folder, SALES)
    assert rows(table, "SELECT units FROM sales WHERE customer = ?", ["Contoso"]) == [[1]]
    assert rows(table, "SELECT units FROM sales WHERE customer = :who", {"who": "Contoso"}) == [[1]]
    assert rows(table, "SELECT units FROM sales WHERE customer = ?", ["x' OR 1=1 --"]) == []
    for parameters in ([], [1, 2], [2 ** 70], [["list"]]):
        with pytest.raises(TableError):
            query(table.database, "SELECT ?", parameters)


def test_rows_cells_and_total_output_are_limited(folder, monkeypatch):
    table = load(folder, "n,text\n" + "".join(f"{n},{'x' * 600}\n" for n in range(150)))
    result = query(table.database, "SELECT n FROM sales")
    assert len(result["rows"]) == data_query.MAX_RESULT_ROWS and result["truncated"]
    result = query(table.database, "SELECT text FROM sales LIMIT 1")
    assert result["rows"] == [["x" * 500 + "…"]] and result["truncated"]
    result = query(table.database, "SELECT text FROM sales")
    assert 0 < len(result["rows"]) and sum(len(row[0]) for row in result["rows"]) <= data_query.MAX_RESULT_CHARS
    assert result["truncated"]
    assert not query(table.database, "SELECT n FROM sales LIMIT 100")["truncated"]


@pytest.mark.skipif(not hasattr(sqlite3.Connection, "setlimit"), reason="Python 3.11 and later")
def test_a_value_cannot_grow_past_the_limit(folder):
    table = load(folder, "a\n" + "x" * 60_000 + "\n")
    with pytest.raises(TableError, match="too large"):
        query(table.database, "SELECT length(a || a) FROM sales")


def test_errors_help_but_hide_paths(folder):
    table = load(folder, SALES)
    with pytest.raises(TableError, match="no such column: amout"):
        query(table.database, "SELECT amout FROM sales")
    with pytest.raises(TableError) as error:
        query(folder / "nothing.sqlite3", "SELECT 1")
    assert str(error.value) == "The query could not be run."
    assert not (folder / "nothing.sqlite3").exists()


# -------------------------------------------------------------------- tools

@pytest.fixture
def call(tmp_path, monkeypatch):
    monkeypatch.setattr(registry_module.audit, "record", lambda event, **fields: {})
    tools = registry_module.Registry(tmp_path / "grants.db")
    for spec in (DESCRIBE_TABLE, QUERY_TABLE):
        assert spec.capabilities == {Capability.READ} and spec.output_tainted
        tools.register(spec)
        for user in ("asha", "ben"):
            tools.grant(user, spec.name, Capability.READ, granted_by="owner")
    return lambda name, context, **arguments: tools.call(name, arguments, context)


def test_describe_then_query(folder, call):
    (folder / "sales.csv").write_text(SALES)
    context = context_of(folder)
    assert "describe_table" in call("query_table", context, sql="SELECT 1").error
    described = call("describe_table", context, path="sales.csv")
    assert described.ok and described.tainted
    assert described.value["table"] == "sales" and described.value["row_count"] == 3
    assert described.value["columns"][3] == {"name": "paid_on", "original": "Paid On", "type": "TEXT"}
    assert described.value["sample"][0] == ["Northwind", 1200.5, 3, "2026-01-15"]
    answer = call("query_table", context, sql="SELECT sum(units) FROM sales WHERE customer = ?",
                  parameters=["Northwind"])
    assert answer.value == {"columns": ["sum(units)"], "rows": [[5]], "truncated": False}


def test_answers_follow_the_file(folder, call):
    (folder / "sales.csv").write_text("a\n1\n")
    context = context_of(folder)
    call("describe_table", context, path="sales.csv")
    (folder / "sales.csv").write_text("a\n1\n41\n")
    assert call("query_table", context, sql="SELECT sum(a) FROM sales").value["rows"] == [[42]]
    (folder / "sales.csv").unlink()
    assert "not found" in call("query_table", context, sql="SELECT sum(a) FROM sales").error


def test_tables_of_another_user_or_session_are_not_found(folder, folder_of, call):
    (folder / "sales.csv").write_text(SALES)
    assert call("describe_table", context_of(folder), path="sales.csv").ok
    ben, second = folder_of("ben"), folder_of("asha")
    for context in (context_of(ben, "ben"), context_of(second), context_of(folder, "ben"), ToolContext("asha", "../x")):
        assert not call("describe_table", context, path="sales.csv").ok
        assert "not found" in call("query_table", context, sql="SELECT * FROM sales").error
    (ben / "own.csv").write_text("a\n1\n")
    assert call("describe_table", context_of(ben, "ben"), path="own.csv").ok
    assert "not found" in call("query_table", context_of(ben, "ben"), sql="SELECT * FROM sales").error


def test_a_file_name_cannot_leave_the_session_folder(folder, folder_of, call):
    other = folder_of("asha")
    (other / "sales.csv").write_text(SALES)
    (folder / "sales.csv").write_text(SALES)
    names = [f"../{other.name}/sales.csv", f"..\\{other.name}\\sales.csv", str(other / "sales.csv"), "..", ".",
             "./sales.csv", "sales.csv:hidden.csv", "sales.csv::$DATA", "C:sales.csv", "/etc/passwd", "a\0.csv",
             "//server/share/x.csv", "CON"]
    for name in names:
        result = call("describe_table", context_of(folder), path=name)
        assert not result.ok and "no table file" in result.error, name


def test_schemas_are_strict(folder, call):
    context = context_of(folder)
    for name, arguments in [
        ("describe_table", {}), ("describe_table", {"path": ""}), ("describe_table", {"path": "a.csv", "owner": "ben"}),
        ("query_table", {"sql": "SELECT 1", "session_id": "x"}), ("query_table", {"sql": 1}),
        ("query_table", {"sql": "SELECT ?", "parameters": [{}]}), ("query_table", {"sql": "x" * 5001}),
    ]:
        assert call(name, context, **arguments).error.startswith("Invalid arguments")


def test_the_model_sees_the_warnings_of_both_tools(folder, call):
    (folder / "sales.csv").write_text('name,amount\nA,"1,234"\nB,900\n')
    context = context_of(folder)
    described = call("describe_table", context, path="sales.csv").value
    assert "WARNING" in described["columns"][1]["note"] and "note" not in described["columns"][0]
    answer = call("query_table", context, sql="SELECT sum(amount) FROM sales").value
    assert list(answer)[0] == "warnings" and "WARNING: amount holds text" in answer["warnings"][0]
