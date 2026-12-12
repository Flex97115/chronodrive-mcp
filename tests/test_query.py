import sqlite3

import pytest

from chronodrive_mcp import store
from chronodrive_mcp.query import QueryError, run_query
from tests.fakes import fixture


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "history.db"
    db = store.open_db(path)
    history = fixture("history.json")
    for order in history["orders"]:
        store.upsert_order(db, order, order)
    for pid, product in history["products"].items():
        store.upsert_product(db, {"id": pid, **product})
    db.close()
    return path


def test_lignes_view_has_unit_price(db_path):
    result = run_query(db_path, "SELECT date, quantite, prix_unitaire FROM lignes "
                                "WHERE product_id = '100001' AND statut = 'DELIVERED' ORDER BY date")
    assert result["columns"] == ["date", "quantite", "prix_unitaire"]
    assert result["rows"][0] == ["2026-07-18", 2, 2.09]
    assert len(result["rows"]) == 5


def test_most_bought(db_path):
    result = run_query(db_path, "SELECT libelle, count(*) AS commandes FROM lignes WHERE statut = 'DELIVERED' "
                                "GROUP BY product_id ORDER BY commandes DESC, libelle LIMIT 1")
    assert result["rows"] == [["Pâtes farfalle", 5]]


def test_commandes_view(db_path):
    result = run_query(db_path, "SELECT count(*), sum(nb_articles) FROM commandes WHERE statut = 'DELIVERED'")
    assert result["rows"][0][0] == 5


@pytest.mark.parametrize("sql", [
    "INSERT INTO feedback VALUES ('x', '1', 'never', NULL)",
    "DELETE FROM orders",
    "DROP TABLE orders",
    "UPDATE products SET price = 0",
    "ATTACH DATABASE '/etc/passwd' AS x",
    "PRAGMA writable_schema = 1",
    "CREATE TABLE t (x)",
    "SELECT 1; DELETE FROM orders",
    "SELECT readfile('/etc/passwd')",
])
def test_writes_and_escapes_refused(db_path, sql):
    with pytest.raises(QueryError):
        run_query(db_path, sql)
    assert sqlite3.connect(db_path).execute("SELECT count(*) FROM orders").fetchone()[0] == 6


def test_row_cap(db_path):
    result = run_query(db_path, "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 1000) "
                                "SELECT i FROM n", max_rows=200)
    assert len(result["rows"]) == 200 and result["truncated"] is True


def test_timeout(db_path):
    with pytest.raises(QueryError) as err:
        run_query(db_path, "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT max(i) FROM n",
                  timeout_s=0.3)
    assert "trop longue" in str(err.value)


def test_missing_database(tmp_path):
    with pytest.raises(QueryError) as err:
        run_query(tmp_path / "none.db", "SELECT 1")
    assert "sync_history" in str(err.value)
