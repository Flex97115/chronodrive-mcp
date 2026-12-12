import pytest

from chronodrive_mcp.service import InvalidRequest
from tests.fakes import CITIES, SITES
from tests.world import World


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.fake.routes[("GET", "/v1/cities")] = CITIES
    w.fake.routes[("GET", "/v1/sites/")] = lambda _: next(
        (s for s in SITES["content"] if s["id"] == w._last_id()), {"__status__": 404})
    w.fake.routes[("GET", "/v1/sites")] = SITES
    return w


def test_list_stores_by_city(world):
    result = world.service.list_stores("Toulouse")
    names = [(s["store_id"], s["name"], s["modes"]) for s in result["stores"]]
    assert names[0] == ("1034", "Toulouse Lalande", ["DRIVE", "HOME_DELIVERY"])
    assert names[2] == ("1099", "Petit drive", ["DRIVE"])
    url = next(u for _, u, _, _ in world.fake.calls if "/v1/sites?" in u)
    assert "nearZipCode=31000" in url and "status%3AOPENING_SOON%7COPEN" in url


def test_store_defaults_to_account_and_says_so(world):
    store = world.service.get_store()
    assert (store["store_id"], store["mode"], store["source"]) == ("9999", "DRIVE", "compte")


def test_set_store_is_remembered_and_used(world, tmp_path):
    world.service.set_store("1016", "HOME_DELIVERY")
    world.service.search("beurre", 5)
    headers = [h for _, u, h, _ in world.fake.calls if "/v1/products" in u][-1]
    assert (headers["x-chronodrive-site-id"], headers["x-chronodrive-site-mode"]) == ("1016", "HOME_DELIVERY")
    fresh = World(tmp_path)  # a new process: the choice is stored with the history
    store = fresh.service.get_store()
    assert (store["store_id"], store["mode"], store["source"], store["name"]) == \
        ("1016", "HOME_DELIVERY", "choisi", "Toulouse Basso Cambo")


def test_set_store_refuses_unknown_mode_or_unsupported_service(world):
    with pytest.raises(InvalidRequest):
        world.service.set_store("1016", "TELEPORT")
    with pytest.raises(InvalidRequest) as err:
        world.service.set_store("1099", "HOME_DELIVERY")
    assert "Livraison" in str(err.value) or "HOME_DELIVERY" in str(err.value)


def test_cart_and_sync_tell_the_store(world):
    world.service.set_store("1016", "DRIVE")
    assert world.service.cart_get()["store"]["name"] == "Toulouse Basso Cambo"
    assert world.service.sync()["store"]["mode"] == "DRIVE"
