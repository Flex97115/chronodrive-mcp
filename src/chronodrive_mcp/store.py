"""SQLite store: keeps the order history Chronodrive drops after ~6 months, the product labels, the user's feedback
and the journal of cart lines the agent changed. `publish` writes a copy without the journal."""
import datetime as dt
import json
import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, status TEXT NOT NULL, mode TEXT, site TEXT, total REAL);
CREATE TABLE IF NOT EXISTS order_lines (
    order_id TEXT NOT NULL REFERENCES orders(id), product_id TEXT NOT NULL, quantity INTEGER NOT NULL,
    total_amount REAL, PRIMARY KEY (order_id, product_id));
CREATE TABLE IF NOT EXISTS products (
    product_id TEXT PRIMARY KEY, brand TEXT, label TEXT, pack TEXT, price REAL, stock TEXT,
    substitutions TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS feedback (
    at TEXT NOT NULL, product_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('still_have', 'quantity', 'never', 'alt_ok')), value INTEGER);
CREATE TABLE IF NOT EXISTS journal (
    cart_id TEXT NOT NULL, product_id TEXT NOT NULL, quantity_before INTEGER NOT NULL,
    quantity_after INTEGER NOT NULL, at TEXT NOT NULL, batch TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""
PUBLISHED = ("orders", "order_lines", "products", "feedback", "meta")


def open_db(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def upsert_order(db: sqlite3.Connection, order: dict, detail: dict) -> bool:
    """Store an order and its lines. Returns True when the order was not known yet; status is refreshed."""
    known = db.execute("SELECT 1 FROM orders WHERE id=?", (str(order["id"]),)).fetchone() is not None
    db.execute(
        "INSERT INTO orders VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status",
        (str(order["id"]), order["createdAt"], order["status"], order.get("mode"),
         (order.get("site") or {}).get("id"), (order.get("amounts") or {}).get("totalOrderAmount")))
    if not known:
        db.executemany("INSERT OR REPLACE INTO order_lines VALUES (?,?,?,?)",
                       [(str(order["id"]), str(i["productId"]), int(i["quantity"]), i.get("totalAmount"))
                        for i in detail.get("items") or [] if not i.get("isGift")])
    db.commit()
    return not known


def upsert_product(db: sqlite3.Connection, product: dict) -> None:
    labels = product.get("labels") or {}
    db.execute(
        "INSERT OR REPLACE INTO products VALUES (?,?,?,?,?,?,?,?)",
        (str(product["id"]), labels.get("brandLabel"), labels.get("productLabel"), labels.get("unitQuantityLabel"),
         (product.get("prices") or {}).get("defaultPrice"), product.get("stock"),
         json.dumps([str(s["id"]) for s in product.get("substitutionProducts") or [] if s.get("id")]),
         dt.datetime.now(dt.UTC).isoformat(timespec="seconds")))
    db.commit()


def missing_products(db: sqlite3.Connection, product_ids: list[str]) -> list[str]:
    known = {r[0] for r in db.execute("SELECT product_id FROM products")}
    return [p for p in product_ids if p not in known]


def publish(db: sqlite3.Connection, dest: Path) -> None:
    """Atomic copy of the published tables, readable by the agent's group (0640)."""
    tmp = dest.with_name(f".{dest.name}.tmp")
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    try:
        db.commit()
        db.backup(out)
        for (name,) in out.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            if name not in PUBLISHED:
                out.execute(f'DROP TABLE "{name}"')
        out.commit()
        out.execute("VACUUM")
    finally:
        out.close()
    os.chmod(tmp, 0o640)
    os.replace(tmp, dest)
