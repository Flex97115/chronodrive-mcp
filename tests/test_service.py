import datetime as dt
import sqlite3

import pytest

from chronodrive_mcp.client import AuthError
from chronodrive_mcp.service import InvalidRequest, compact
from tests.fakes import fixture
from tests.world import NOW, World


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def db(world):
    return sqlite3.connect(world.service.db_path)


def test_sync_stores_history(world):
    result = world.service.sync()
    assert result["new_orders"] == 5
    pasta = next(h for h in result["habits"] if h["product_id"] == "100001")
    assert pasta["status"] == "socle" and pasta["usual_quantity"] == 2 and pasta["available"] is True
    assert db(world).execute("SELECT count(*) FROM orders").fetchone()[0] == 6
    assert world.service.sync()["new_orders"] == 0


def test_missing_product_reported_introuvable(world):
    world.missing.add("100001")
    world.service.sync()
    pasta = next(h for h in world.service.sync()["habits"] if h["product_id"] == "100001")
    assert pasta["introuvable"] is True


def test_search_empty_returns_message(world):
    world.search_results = {"content": [], "page": {"totalElements": 0}}
    result = world.service.search("zzz", 5)
    assert result["products"] == [] and result["message"] == "Aucun produit trouvé pour « zzz »."


def test_search_returns_compact_products(world):
    first, second = world.service.search("beurre", 5)["products"]
    assert (first["brand"], first["pack"], first["price"], first["available"]) == ("MARQUE L", "250 g", 2.65, True)
    assert second["available"] is True  # LOW_STOCK is still available


@pytest.mark.parametrize("items", [
    [{"product_id": "100001", "quantity": 500, "reason": "x"}],
    [{"product_id": "100001", "quantity": 1, "reason": "x"}] * 300,
    [{"product_id": "../../etc", "quantity": 1, "reason": "x"}],
    [{"product_id": "100001", "quantity": True, "reason": "x"}],
    [],
])
def test_invalid_cart_requests_refused(world, items):
    with pytest.raises(InvalidRequest):
        world.service.cart_set(items)
    assert world.fake.api_calls() == []


def test_cart_set_target_totals(world):
    world.cart_lines = {"100011": 1}  # the user put one pack of milk
    result = world.service.cart_set([
        {"product_id": "100001", "quantity": 2, "reason": "habituel"},
        {"product_id": "100011", "quantity": 2, "reason": "habituel"},
        {"product_id": "100002", "quantity": 1, "reason": "habituel"},
        {"product_id": "100002", "quantity": 1, "reason": "curry pour 4"}], batch="b1")
    assert world.cart_lines == {"100011": 2, "100001": 2, "100002": 2}
    assert "1 → 2" in {a["product_id"]: a for a in result["applied"]}["100011"]["note"]
    assert db(world).execute("SELECT count(*) FROM journal WHERE batch='b1'").fetchone()[0] == 3


def test_cart_set_never_lowers(world):
    world.cart_lines = {"100001": 4}
    result = world.service.cart_set([{"product_id": "100001", "quantity": 2, "reason": "habituel"}])
    assert world.cart_lines == {"100001": 4} and result["applied"] == []
    assert result["unchanged"][0]["product_id"] == "100001"


def test_out_of_stock_flagged(world):
    world.stock["100001"] = 1
    result = world.service.cart_set([{"product_id": "100001", "quantity": 2, "reason": "habituel"}])
    assert result["failed"][0]["rupture"] is True and result["failed"][0]["after"] == 1


def test_undo_restores(world):
    world.cart_lines = {"100011": 1}
    world.service.cart_set([{"product_id": "100001", "quantity": 2, "reason": "habituel"},
                            {"product_id": "100011", "quantity": 2, "reason": "habituel"}])
    world.service.cart_undo()
    assert world.cart_lines == {"100011": 1, "100001": 0}


def test_cart_get_owner_and_stale(world):
    world.cart_lines = {"100011": 1}
    world.service.cart_set([{"product_id": "100001", "quantity": 2, "reason": "habituel"}])
    world.service.now = lambda: NOW + dt.timedelta(days=9)
    result = world.service.cart_get()
    assert {line["product_id"]: line["owner"] for line in result["lines"]} == {"100011": "user", "100001": "agent"}
    assert result["stale_agent_lines"] == ["100001"]


def test_cart_get_clears_journal_after_order(world):
    world.service.cart_set([{"product_id": "100001", "quantity": 2, "reason": "habituel"}])
    world.cart_lines = {}
    world.service.cart_get()
    assert db(world).execute("SELECT count(*) FROM journal").fetchone()[0] == 0


def test_feedback(world):
    world.service.feedback("100001", "quantity", 3)
    assert db(world).execute("SELECT kind, value FROM feedback").fetchone() == ("quantity", 3)
    with pytest.raises(InvalidRequest):
        world.service.feedback("100001", "delete_all")


def test_feedback_remove_latest_only(world, tmp_path):
    world.service.publish_to = tmp_path / "pub" / "history.db"
    world.service.publish_to.parent.mkdir()
    d = world.service.db()
    for at, value in (("2026-01-01T10:00:00", 1), ("2026-01-02T10:00:00", 2), ("2026-01-03T10:00:00", 3)):
        d.execute("INSERT INTO feedback VALUES (?,?,?,?)", (at, "100001", "quantity", value))
    d.execute("INSERT INTO feedback VALUES (?,?,?,?)", ("2026-01-04T10:00:00", "100001", "never", None))
    d.commit()
    assert world.service.feedback_remove("100001", "quantity") == {"removed": True, "message": "C'est annulé."}
    rows = d.execute("SELECT kind, value FROM feedback ORDER BY at").fetchall()
    assert rows == [("quantity", 1), ("quantity", 2), ("never", None)]
    published = sqlite3.connect(world.service.publish_to)
    assert published.execute("SELECT count(*) FROM feedback").fetchone()[0] == 3


def test_feedback_remove_nothing(world):
    assert world.service.feedback_remove("100001", "never") == {"removed": False, "message": "Rien à annuler."}
    world.service.feedback("100001", "never")
    assert world.service.feedback_remove("100002", "never")["removed"] is False  # other product untouched
    assert db(world).execute("SELECT count(*) FROM feedback").fetchone()[0] == 1
    with pytest.raises(InvalidRequest):
        world.service.feedback_remove("100001", "delete_all")
    with pytest.raises(InvalidRequest):
        world.service.feedback_remove("", "never")


def test_feedback_remove_never_brings_product_back_in_habits_view(world):
    world.service.sync()
    world.service.feedback("100002", "never")
    assert "100002" not in {i["product_id"] for i in world.service.habits_view()["items"]}
    assert world.service.feedback_remove("100002", "never")["removed"] is True
    assert "100002" in {i["product_id"] for i in world.service.habits_view()["items"]}


def test_auth_error(world):
    world.fake.always_401 = True
    with pytest.raises(AuthError):
        world.service.search("beurre", 5)


def test_product_details(world):
    world.history["products"]["100001"].update({
        "characteristics": {"origin": "Italie", "ingredients": "Semoule de blé dur",
                            "allergens": [{"label": "Gluten"}]},
        "descriptions": {"usage": "Cuisson 11 min"},
        "flags": {"isFrench": False, "isLocal": False, "isFirstPrice": False, "isAuchan": False, "isSeasonal": False},
        "prices": {"defaultPrice": 2.09, "pricePerUnitMeasure": 4.18, "lastPeriodLowestPrice": 1.99}})
    detail = world.service.details(["100001"])["products"][0]
    assert detail["ingredients"] == "Semoule de blé dur" and detail["origin"] == "Italie"
    assert detail["allergens"] == ["Gluten"] and detail["lowest_recent_price"] == 1.99
    assert detail["flags"] == []
    with pytest.raises(InvalidRequest):
        world.service.details(["1", "2", "3", "4", "5", "6"])


def test_update_cart_lines_sets_exact_quantities(world):
    world.cart_lines = {"100001": 3, "100011": 1}  # both put by the user
    result = world.service.cart_update([{"product_id": "100001", "quantity": 1},
                                        {"product_id": "100011", "quantity": 0}], batch="u1")
    assert world.cart_lines == {"100001": 1, "100011": 0}
    assert {a["product_id"]: (a["before"], a["after"]) for a in result["applied"]} == {"100001": (3, 1),
                                                                                       "100011": (1, 0)}
    world.service.cart_undo()  # the explicit change can be undone like any other
    assert world.cart_lines == {"100001": 3, "100011": 1}


def test_undo_leaves_app_gestures_alone(world):
    world.cart_lines = {"100011": 1}
    world.service.cart_set([{"product_id": "100001", "quantity": 2, "reason": "habituel"}], batch="b1")
    world.service.cart_update([{"product_id": "100011", "quantity": 3}], batch="ui-0123abcd")  # Géry in the app
    owners = {line["product_id"]: line["owner"] for line in world.service.cart_get()["lines"]}
    assert owners == {"100011": "user", "100001": "agent"}
    undone = world.service.cart_undo()["undone"]
    assert [u["product_id"] for u in undone] == ["100001"]  # the agent's batch, not the later app gesture
    assert world.cart_lines == {"100011": 3, "100001": 0}


def test_update_cart_lines_validated(world):
    with pytest.raises(InvalidRequest):
        world.service.cart_update([{"product_id": "100001", "quantity": -1}])
    with pytest.raises(InvalidRequest):
        world.service.cart_update([])
    assert world.fake.api_calls() == []


def test_compact_has_image():
    product = fixture("search.json")["content"][0]
    assert compact(product)["image"] == "https://static1.chronodrive.com/img/PM/P/0/00/0P_100030.gif"


def test_compact_prefers_zoom():
    product = {"id": "1", "images": {"thumbnails": ["img/PM/P/0/93/0P_232593.gif"],
                                     "views": ["img/PM/V/0/93/0V_232593.jpg"],
                                     "zooms": ["img/PM/Z/0/93/0Z_232593.jpg"]}}
    assert compact(product)["image"] == "https://static1.chronodrive.com/img/PM/Z/0/93/0Z_232593.jpg"
    del product["images"]["zooms"]
    assert compact(product)["image"] == "https://static1.chronodrive.com/img/PM/V/0/93/0V_232593.jpg"


@pytest.mark.parametrize("images", [None, {}, {"thumbnails": [], "views": [], "zooms": []}])
def test_compact_image_missing_is_none(images):
    assert compact({"id": "1", "images": images})["image"] is None
    assert compact({"id": "1"})["image"] is None


def test_set_room_unknown_room_refused(world):
    world.service.sync()
    with pytest.raises(InvalidRequest, match="Pièce inconnue"):
        world.service.set_room("100001", "garage")


def test_set_room_product_without_history_refused(world):
    world.service.sync()
    with pytest.raises(InvalidRequest, match="historique"):
        world.service.set_room("555555", "frigo")


def test_set_room_persists_and_published(world, tmp_path):
    world.service.publish_to = tmp_path / "pub" / "history.db"
    world.service.publish_to.parent.mkdir()
    world.service.sync()
    assert world.service.set_room("100001", "congelateur") == {"message": "Rangé dans Congélateur."}
    assert world.service.set_room("100001", "placard")["message"] == "Rangé dans Placard."  # re-assigning replaces
    assert db(world).execute("SELECT room FROM rooms").fetchall() == [("placard",)]
    assert sqlite3.connect(world.service.publish_to).execute("SELECT room FROM rooms").fetchall() == [("placard",)]


def test_habits_view_excludes_never_and_once(world):
    world.service.sync()
    world.service.feedback("100002", "never")
    ids = {i["product_id"] for i in world.service.habits_view()["items"]}
    assert "100001" in ids and "100002" not in ids  # ecarte
    assert "100020" not in ids  # ponctuel


def test_habits_view_item_shape_and_rooms(world):
    world.service.sync()
    view = world.service.habits_view()
    pasta = next(i for i in view["items"] if i["product_id"] == "100001")
    assert pasta == {"product_id": "100001", "brand": "MARQUE A", "label": "Pâtes farfalle", "pack": "500 g",
                     "image": None, "room": None, "score": pasta["score"], "usual_quantity": 2,
                     "quantity_ambiguous": False, "status": "socle", "available": True}
    assert isinstance(pasta["score"], float) and pasta["score"] == round(pasta["score"], 2)
    assert view["rooms"][0] == {"id": "placard", "label": "Placard"} and len(view["rooms"]) == 6


def test_habits_view_sorted_by_room_then_score(world):
    world.service.sync()
    for pid, room in (("100001", "frigo"), ("100003", "frigo"), ("100004", "placard")):
        world.service.set_room(pid, room)
    items = world.service.habits_view()["items"]
    order = ["placard", "frigo", None]
    assert [i["room"] for i in items] == sorted((i["room"] for i in items), key=order.index)
    frigo = [i["score"] for i in items if i["room"] == "frigo"]
    assert len(frigo) == 2 and frigo == sorted(frigo, reverse=True)


def test_habits_view_unavailable_flag(world):
    world.service.sync()
    with sqlite3.connect(world.service.db_path) as conn:
        conn.execute("UPDATE products SET stock='OUT_OF_STOCK' WHERE product_id='100001'")
        conn.execute("UPDATE products SET stock=NULL WHERE product_id='100003'")
    items = {i["product_id"]: i for i in world.service.habits_view()["items"]}
    assert items["100001"]["available"] is False
    assert items["100003"]["available"] is True  # unknown stock counts as available
