import sqlite3
import stat

from chronodrive_mcp import store
from tests.fakes import fixture


def order(i: int, status: str = "DELIVERED"):
    return {"id": f"9{i:07d}", "status": status, "createdAt": f"2026-0{i}-01T10:00:00Z", "mode": "DRIVE",
            "site": {"id": "9999", "name": "Drive Exemple"}, "amounts": {"totalOrderAmount": 100.0 + i}}


def detail(i: int):
    return {"items": [{"productId": "100001", "quantity": 2, "totalAmount": 4.18},
                      {"productId": str(100 + i), "quantity": 1, "totalAmount": 1.0}]}


def test_upsert_idempotent(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    assert store.upsert_order(db, order(1), detail(1)) is True
    assert store.upsert_order(db, order(1), detail(1)) is False
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM order_lines").fetchone()[0] == 2


def test_history_survives_server_window(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    for i in range(1, 7):
        store.upsert_order(db, order(i), detail(i))
    for i in range(4, 7):  # Chronodrive now only returns the latest three
        store.upsert_order(db, order(i), detail(i))
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 6


def test_order_from_api_fixture(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    listing = fixture("orders.json")["content"][0]
    store.upsert_order(db, listing, fixture("order_detail.json"))
    row = db.execute("SELECT status, mode, total FROM orders").fetchone()
    assert row[0] == "DELIVERED" and row[1] == "DRIVE" and row[2] > 0
    assert db.execute("SELECT count(*) FROM order_lines").fetchone()[0] == 7


def test_upsert_product_from_search_fixture(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    product = fixture("search.json")["content"][0]
    store.upsert_product(db, product)
    row = db.execute("SELECT brand, label, pack, price FROM products WHERE product_id=?", (product["id"],)).fetchone()
    assert row == ("MARQUE L", "Beurre demi-sel", "250 g", 2.65)
    assert store.missing_products(db, [product["id"], "999"]) == ["999"]


def test_publish_excludes_journal_and_is_atomic(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    store.upsert_order(db, order(1), detail(1))
    db.execute("INSERT INTO journal VALUES ('c', '100001', 1, 3, '2026-12-12T10:00:00', 'b1')")
    db.commit()
    dest = tmp_path / "pub" / "courses.db"
    dest.parent.mkdir()
    store.publish(db, dest)
    assert stat.S_IMODE(dest.stat().st_mode) == 0o640
    assert not list(dest.parent.glob("*.tmp"))
    pub = sqlite3.connect(dest)
    tables = {r[0] for r in pub.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "journal" not in tables and {"orders", "order_lines", "products", "feedback"} <= tables
    assert pub.execute("SELECT count(*) FROM orders").fetchone()[0] == 1


def test_published_copy_opens_read_only_in_a_read_only_directory(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    store.upsert_order(db, order(1), detail(1))
    pub = tmp_path / "pub"
    pub.mkdir()
    store.publish(db, pub / "courses.db")
    pub.chmod(0o555)  # the agent's sandbox mounts it read-only: no -wal/-shm can be created
    try:
        ro = sqlite3.connect(f"file:{pub / 'courses.db'}?mode=ro", uri=True)
        assert ro.execute("SELECT count(*) FROM lignes").fetchone()[0] == 2
        ro.close()
    finally:
        pub.chmod(0o755)


def stored_image(db, product_id):
    return db.execute("SELECT image FROM products WHERE product_id=?", (product_id,)).fetchone()[0]


def test_upsert_product_stores_image(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    product = fixture("search.json")["content"][0]
    store.upsert_product(db, product)
    assert stored_image(db, product["id"]) == "https://static1.chronodrive.com/img/PM/P/0/00/0P_100030.gif"


def test_upsert_keeps_zoom_over_thumbnail(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    product = fixture("search.json")["content"][0]
    zoom = "https://static1.chronodrive.com/img/PM/Z/0/00/0Z_100030.jpg"
    store.upsert_product(db, {**product, "images": {"zooms": ["img/PM/Z/0/00/0Z_100030.jpg"]}})
    store.upsert_product(db, product)  # search result: thumbnail only
    assert stored_image(db, product["id"]) == zoom
    store.upsert_product(db, {k: v for k, v in product.items() if k != "images"})  # no image at all
    assert stored_image(db, product["id"]) == zoom


def test_upsert_replaces_thumbnail_with_zoom(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    product = fixture("search.json")["content"][0]
    store.upsert_product(db, product)
    store.upsert_product(db, {**product, "images": {"zooms": ["img/PM/Z/0/00/0Z_100030.jpg"]}})
    assert "/Z/" in stored_image(db, product["id"])


def test_open_db_adds_image_column_to_old_db(tmp_path):
    path = tmp_path / "courses.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE products (product_id TEXT PRIMARY KEY, brand TEXT, label TEXT, pack TEXT, price REAL, "
                "stock TEXT, substitutions TEXT, last_seen TEXT)")
    old.execute("INSERT INTO products VALUES ('1','b','l','p',1.0,'HIGH_STOCK','[]','2026-01-01')")
    old.commit()
    old.close()
    db = store.open_db(path)
    assert stored_image(db, "1") is None
    store.upsert_product(db, fixture("search.json")["content"][0])
    assert stored_image(db, "100030") is not None


def test_partial_product_keeps_stored_fields(tmp_path):
    """A cart product with labels only never erases the stored price, stock or substitutions."""
    db = store.open_db(tmp_path / "courses.db")
    store.upsert_product(db, fixture("search.json")["content"][0])
    labels = {"productLabel": "Beurre demi-sel AOP", "brandLabel": "MARQUE L", "unitQuantityLabel": "250 g"}
    store.upsert_product(db, {"id": "100030", "labels": labels})
    row = db.execute("SELECT label, price, stock, substitutions, image FROM products "
                     "WHERE product_id='100030'").fetchone()
    assert row == ("Beurre demi-sel AOP", 2.65, "HIGH_STOCK", '["100099"]',
                   "https://static1.chronodrive.com/img/PM/P/0/00/0P_100030.gif")


def test_malformed_product_fields_are_ignored(tmp_path):
    db = store.open_db(tmp_path / "courses.db")
    store.upsert_product(db, {"id": "7", "labels": {"productLabel": "X"}, "images": ["a"], "prices": "1.2",
                              "substitutionProducts": ["8", {"id": 9}], "stock": 5})
    row = db.execute("SELECT label, price, stock, substitutions, image FROM products WHERE product_id='7'").fetchone()
    assert row == ("X", None, None, '["9"]', None)
    store.upsert_product(db, {"id": "7", "labels": {"productLabel": "X"}, "prices": {"defaultPrice": True},
                              "images": {"thumbnails": [42]}})
    assert db.execute("SELECT price, image FROM products WHERE product_id='7'").fetchone() == (None, None)
