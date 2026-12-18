"""Pure cart rules: when filling the cart the agent asks for target totals and never lowers or removes the user's
lines (plan_add); exact quantities, removals included, only on the user's explicit request (plan_exact); the last
batch can be undone.

A line belongs to the agent only while its quantity is exactly what the agent last set; any change by the user makes
it the user's. Batches named "ui-..." are the user's own gestures made in an app (journaled so the app can show and
correct them): they never make a line the agent's, and undo never touches them.
"""
import datetime as dt
from dataclasses import dataclass
from typing import Literal

STALE_AFTER = dt.timedelta(days=7)
USER_BATCH_PREFIX = "ui-"  # cart changes the user made in an app, not the agent


def user_batch(batch: str) -> bool:
    return batch.startswith(USER_BATCH_PREFIX)


@dataclass(frozen=True)
class Line:
    product_id: str
    quantity: int


@dataclass(frozen=True)
class Want:
    product_id: str
    quantity: int
    reason: str


@dataclass(frozen=True)
class Action:
    product_id: str
    before: int
    after: int
    note: str

    @property
    def delta(self) -> int:
        return self.after - self.before


@dataclass(frozen=True)
class JournalRow:
    cart_id: str
    product_id: str
    quantity_before: int
    quantity_after: int
    at: dt.datetime
    batch: str


def merge_wants(wants: list[Want]) -> list[Want]:
    """Sum the agent's own needs per product (a usual item that is also a recipe ingredient)."""
    merged: dict[str, Want] = {}
    for w in wants:
        if w.product_id in merged:
            m = merged[w.product_id]
            merged[w.product_id] = Want(w.product_id, m.quantity + w.quantity, f"{m.reason} + {w.reason}")
        else:
            merged[w.product_id] = w
    return list(merged.values())


def _latest(journal: list[JournalRow], product_id: str) -> JournalRow | None:
    rows = [r for r in journal if r.product_id == product_id]
    return max(rows, key=lambda r: r.at) if rows else None


def owner(line: Line, journal: list[JournalRow]) -> Literal["user", "agent"]:
    last = _latest(journal, line.product_id)
    agent = last is not None and not user_batch(last.batch) and last.quantity_after == line.quantity
    return "agent" if agent else "user"


def plan_add(cart_id: str, lines: list[Line], journal: list[JournalRow], wants: list[Want]) -> list[Action]:
    current = {line.product_id: line.quantity for line in lines}
    actions = []
    for w in merge_wants(wants):
        have = current.get(w.product_id, 0)
        if have >= w.quantity:
            continue
        note = f"déjà {have} dans le panier, {have} → {w.quantity}" if have else ""
        actions.append(Action(w.product_id, have, w.quantity, note))
    return actions


def plan_exact(lines: list[Line], targets: list[tuple[str, int]]) -> list[Action]:
    """Exact quantities asked by the user (lower, raise, 0 = remove), whoever put the line."""
    current = {line.product_id: line.quantity for line in lines}
    actions = []
    for product_id, quantity in dict(targets).items():
        have = current.get(product_id, 0)
        if have != quantity:
            note = "retiré du panier" if quantity == 0 else f"{have} → {quantity}"
            actions.append(Action(product_id, have, quantity, note))
    return actions


def plan_undo(cart_id: str, lines: list[Line], journal: list[JournalRow]) -> list[Action]:
    """Undo the agent's latest batch (the user's app gestures are skipped: they are not the agent's to undo)."""
    rows = [r for r in journal if r.cart_id == cart_id and not user_batch(r.batch)]
    if not rows:
        return []
    batch = max(rows, key=lambda r: r.at).batch
    current = {line.product_id: line.quantity for line in lines}
    actions = []
    for r in rows:
        if r.batch != batch:
            continue
        have = current.get(r.product_id, 0)
        if have == r.quantity_after and have != r.quantity_before:
            actions.append(Action(r.product_id, have, r.quantity_before, "annulé"))
    return actions


def journal_valid(cart_id: str, lines: list[Line], journal: list[JournalRow]) -> bool:
    """False when the cart was ordered (new id) or emptied: the journal must then be cleared."""
    if not journal:
        return True
    return bool(lines) and all(r.cart_id == cart_id for r in journal)


def stale_agent_lines(journal: list[JournalRow], lines: list[Line], now: dt.datetime) -> list[str]:
    stale = []
    for line in lines:
        last = _latest(journal, line.product_id)
        if last is not None and owner(line, journal) == "agent" and now - last.at > STALE_AFTER:
            stale.append(line.product_id)
    return stale
