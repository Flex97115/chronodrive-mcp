import datetime as dt

import pytest

from chronodrive_mcp import habits, store
from tests.fakes import fixture

TODAY = dt.date(2026, 12, 12)


@pytest.fixture
def db(tmp_path):
    db = store.open_db(tmp_path / "history.db")
    history = fixture("history.json")
    for order in history["orders"]:
        store.upsert_order(db, order, order)
    for pid, product in history["products"].items():
        store.upsert_product(db, {"id": pid, **product})
    return db


def by_id(result, product_id):
    return next(h for h in result if h.product_id == product_id)


def test_pasta_is_socle(db):
    pasta = by_id(habits.compute_habits(db, TODAY), "100001")  # bought 2, 1, 2, 2, 3
    assert pasta.status == "socle" and pasta.orders_seen == 5
    assert pasta.usual_quantity == 2 and pasta.quantity_ambiguous is False
    assert (pasta.brand, pasta.label, pasta.pack) == ("MARQUE A", "Pâtes farfalle", "500 g")


def test_seen_three_times_is_socle(db):
    assert by_id(habits.compute_habits(db, TODAY), "100007").status == "socle"


def test_one_off_is_ponctuel(db):
    assert by_id(habits.compute_habits(db, TODAY), "100020").status == "ponctuel"


def test_seen_twice_is_rythme_long(db):
    organic_milk = by_id(habits.compute_habits(db, TODAY), "100011")
    assert organic_milk.status == "rythme_long" and organic_milk.median_interval_days == 77


def test_canceled_order_ignored(db):
    assert by_id(habits.compute_habits(db, TODAY), "100001").orders_seen == 5


def test_tie_marks_quantity_ambiguous(db):
    assert by_id(habits.compute_habits(db, TODAY), "100010").quantity_ambiguous is True  # bought 3 then 1


def test_due_after_usual_interval(db):
    assert by_id(habits.compute_habits(db, TODAY), "100011").due is False
    assert by_id(habits.compute_habits(db, dt.date(2027, 2, 2)), "100011").due is True


def test_still_have_clears_due(db):
    db.execute("INSERT INTO feedback VALUES ('2027-01-15T10:00:00', '100011', 'still_have', NULL)")
    db.commit()
    assert by_id(habits.compute_habits(db, dt.date(2027, 2, 2)), "100011").due is False


def test_quantity_feedback_overrides(db):
    db.execute("INSERT INTO feedback VALUES ('2026-12-01T10:00:00', '100001', 'quantity', 3)")
    db.commit()
    pasta = by_id(habits.compute_habits(db, TODAY), "100001")
    assert pasta.usual_quantity == 3 and pasta.quantity_ambiguous is False


def test_never_marks_ecarte_until_bought_again(db):
    db.execute("INSERT INTO feedback VALUES ('2026-12-01T10:00:00', '100001', 'never', NULL)")
    db.commit()
    assert by_id(habits.compute_habits(db, TODAY), "100001").status == "ecarte"
    store.upsert_order(db, {"id": "92000001", "status": "DELIVERED", "createdAt": "2026-12-10T10:00:00Z"},
                       {"items": [{"productId": "100001", "quantity": 2}]})
    assert by_id(habits.compute_habits(db, TODAY), "100001").status == "socle"


def test_id_change_matched_by_key(db):
    store.upsert_order(db, {"id": "92000000", "status": "DELIVERED", "createdAt": "2026-12-05T10:00:00Z"},
                       {"items": [{"productId": "999001", "quantity": 2, "totalAmount": 4.18}]})
    store.upsert_product(db, {"id": "999001", "labels": {"brandLabel": "Marque A", "productLabel": "Pâtes  farfalle",
                                                         "unitQuantityLabel": "500 g"}})
    result = habits.compute_habits(db, TODAY)
    pasta = next(h for h in result if h.key == habits.product_key("MARQUE A", "Pâtes farfalle", "500 g"))
    assert pasta.orders_seen == 6 and pasta.product_id == "999001"
    assert not any(h.product_id == "100001" for h in result)


def test_product_key_normalizes():
    assert habits.product_key("MARQUE F", "Crème dessert", "4 x 100 g") == \
        habits.product_key("marque f", "Creme  dessert", "4 x 100 g")


def test_score_half_interval(db):
    for oid, day in (("92000010", "2026-11-14"), ("92000011", "2026-11-28")):  # bought every 14 days
        store.upsert_order(db, {"id": oid, "status": "DELIVERED", "createdAt": f"{day}T10:00:00Z"},
                           {"items": [{"productId": "100002", "quantity": 1}]})
    rice = by_id(habits.compute_habits(db, dt.date(2026, 12, 5)), "100002")  # last bought 7 days ago
    assert rice.median_interval_days == 14 and rice.score == 0.5


def test_score_zero_without_interval(db):
    once = by_id(habits.compute_habits(db, TODAY), "100020")
    assert once.median_interval_days is None and once.score == 0.0


def test_score_zero_after_still_have(db):
    later = dt.date(2027, 2, 2)
    assert by_id(habits.compute_habits(db, later), "100011").score > 0.9
    db.execute("INSERT INTO feedback VALUES ('2027-01-15T10:00:00', '100011', 'still_have', NULL)")
    db.commit()
    assert by_id(habits.compute_habits(db, later), "100011").score == 0.0
