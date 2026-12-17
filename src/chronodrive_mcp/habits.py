"""Purchase habits computed from the stored history (deterministic, no AI), so an agent can explain every quantity.

socle = bought in most recent orders; rythme_long = bought every few orders; ponctuel = once; ecarte = the user said
never again. `due` = probably used up, from the median interval between purchases.
"""
import datetime as dt
import sqlite3
import statistics
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Literal

SOCLE_MIN_ORDERS = 3
SOCLE_SHARE = 0.6
RECENT_ORDERS = 6
DUE_FACTOR = 0.9

Status = Literal["socle", "rythme_long", "ponctuel", "ecarte"]


@dataclass
class Habit:
    key: str
    product_id: str
    brand: str
    label: str
    pack: str
    orders_seen: int
    last_bought: dt.date
    median_interval_days: int | None
    usual_quantity: int
    quantity_ambiguous: bool
    status: Status
    due: bool
    score: float  # exhaustion: days since last purchase / median interval (1.0 = usually bought again now)


def product_key(brand: str, label: str, pack: str) -> str:
    text = " | ".join(s or "" for s in (brand, label, pack))
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.split())


def _usual_quantity(quantities: list[int]) -> tuple[int, bool]:
    ranked = Counter(quantities).most_common()
    ambiguous = len(ranked) > 1 and ranked[0][1] == ranked[1][1]
    if ambiguous:  # equal counts: keep the most recent of the tied values as the best guess
        tied = {q for q, n in ranked if n == ranked[0][1]}
        return next(q for q in reversed(quantities) if q in tied), True
    return ranked[0][0], False


def compute_habits(db: sqlite3.Connection, today: dt.date) -> list[Habit]:
    orders = db.execute(
        "SELECT id, substr(created_at, 1, 10) FROM orders WHERE status = 'DELIVERED' ORDER BY created_at").fetchall()
    order_date = {oid: dt.date.fromisoformat(day) for oid, day in orders}
    recent = {oid for oid, _ in orders[-RECENT_ORDERS:]}
    products = {pid: (brand or "", label or "", pack or "") for pid, brand, label, pack
                in db.execute("SELECT product_id, brand, label, pack FROM products")}

    # group lines by product key so a re-referenced product keeps its history; fallback to the id
    groups: dict[str, list[tuple[dt.date, str, str, int]]] = defaultdict(list)
    for oid, pid, qty in db.execute("SELECT order_id, product_id, quantity FROM order_lines"):
        if oid not in order_date:
            continue
        key = product_key(*products[pid]) if pid in products else f"id:{pid}"
        groups[key].append((order_date[oid], oid, pid, qty))

    feedback = defaultdict(list)
    for at, pid, kind, value in db.execute("SELECT at, product_id, kind, value FROM feedback ORDER BY at"):
        feedback[pid].append((dt.date.fromisoformat(at[:10]), kind, value))

    result = []
    for key, lines in groups.items():
        lines.sort()
        latest_pid = lines[-1][2]
        days = sorted({d for d, *_ in lines})
        order_ids = {oid for _, oid, _, _ in lines}
        intervals = [(b - a).days for a, b in zip(days, days[1:], strict=False)]
        median = int(statistics.median(intervals)) if intervals else None
        quantity, ambiguous = _usual_quantity([q for *_, q in lines])
        pids = {pid for *_, pid, _ in lines}
        notes = sorted((f for pid in pids for f in feedback.get(pid, [])), key=lambda f: f[0])

        seen = len(order_ids)
        share = len(order_ids & recent) / max(1, min(len(recent), RECENT_ORDERS))
        if seen >= SOCLE_MIN_ORDERS and share >= SOCLE_SHARE:
            status: Status = "socle"
        elif seen >= 2:
            status = "rythme_long"
        else:
            status = "ponctuel"

        last = days[-1]
        due = median is not None and (today - last).days >= DUE_FACTOR * median
        score = (today - last).days / median if median else 0.0
        for at, kind, value in notes:
            if kind == "never" and at >= last:  # buying it again later cancels a "never"
                status = "ecarte"
            elif kind == "still_have" and at > last:
                due, score = False, 0.0
            elif kind == "quantity" and value:
                quantity, ambiguous = int(value), False

        brand, label, pack = products.get(latest_pid, ("", "", ""))
        result.append(Habit(key=key, product_id=latest_pid, brand=brand, label=label, pack=pack, orders_seen=seen,
                            last_bought=last, median_interval_days=median, usual_quantity=quantity,
                            quantity_ambiguous=ambiguous, status=status, due=due, score=score))
    return sorted(result, key=lambda h: (-h.orders_seen, h.key))
