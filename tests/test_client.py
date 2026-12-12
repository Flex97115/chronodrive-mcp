import re
import stat
from pathlib import Path

import pytest

from chronodrive_mcp.client import AuthError, ChronodriveError, Client, Credentials
from tests.fakes import FakeChronodrive, fixture

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def time(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s


def make(tmp_path, fake=None, clock=None):
    fake = fake or FakeChronodrive()
    clock = clock or Clock()
    client = Client(fake, lambda: Credentials("a@b.fr", "pw"), tmp_path, clock=clock.time, sleep=clock.sleep)
    return client, fake, clock


def test_login_once_then_reuses_session(tmp_path):
    client, fake, _ = make(tmp_path)
    fake.routes[("GET", "/v1/customers/me/orders")] = fixture("orders.json")
    client.orders(1, 20)
    client.orders(1, 20)
    assert fake.logins == 1
    session = tmp_path / "session.json"
    assert stat.S_IMODE(session.stat().st_mode) == 0o600
    again, _, _ = make(tmp_path, fake)
    again.orders(1, 20)
    assert fake.logins == 1


def test_login_follows_pkce_flow(tmp_path):
    client, fake, _ = make(tmp_path)
    fake.routes[("GET", "/v1/customers/me/orders")] = fixture("orders.json")
    client.orders(1, 20)
    login = next(p for m, u, _, p in fake.calls if u.endswith("/password/login"))
    assert login["client_id"] == "client-id-123456789" and login["email"] == "a@b.fr"
    authorize = next(u for _, u, _, _ in fake.calls if "/oauth/authorize?" in u)
    assert "code_challenge_method=S256" in authorize and "tkn=tkn-x" in authorize
    token = next(p for m, u, _, p in fake.calls if u.endswith("/oauth/token"))
    assert token["grant_type"] == "authorization_code" and token["code"] == "code-x" and token["code_verifier"]


def test_api_keys_per_api(tmp_path):
    client, fake, _ = make(tmp_path)
    fake.routes[("GET", "/v1/customers/me/orders")] = fixture("orders.json")
    fake.routes[("GET", "/v1/products")] = fixture("search.json")
    client.orders(1, 20)
    client.search("beurre", 5)
    keys = {u.split("?")[0]: h["x-api-key"] for _, u, h, _ in fake.calls if "api.chronodrive.com" in u}
    assert keys["https://api.chronodrive.com/v1/customers/me/orders"] == "key-customers"
    assert keys["https://api.chronodrive.com/v1/products"] == "key-products"
    search_headers = next(h for _, u, h, _ in fake.calls if "/v1/products" in u)
    assert search_headers["x-chronodrive-site-id"] == "9999" and search_headers["x-chronodrive-site-mode"] == "DRIVE"


def test_relogin_once_on_401(tmp_path):
    client, fake, _ = make(tmp_path)
    fake.routes[("GET", "/v1/customers/me/orders")] = fixture("orders.json")
    client.orders(1, 20)
    fake.unauthorized.append("/v1/customers/me/orders")
    result = client.orders(1, 20)
    assert result["page"]["totalElements"] == 6
    assert fake.logins == 2


def test_second_401_raises_auth_error(tmp_path):
    client, fake, _ = make(tmp_path)
    fake.always_401 = True
    with pytest.raises(AuthError) as err:
        client.orders(1, 20)
    assert str(err.value).startswith("Connexion à Chronodrive refusée")
    assert fake.logins == 2


def test_rate_limit_one_call_per_second(tmp_path):
    client, fake, clock = make(tmp_path)
    fake.routes[("GET", "/v1/customers/me/orders")] = fixture("orders.json")
    for _ in range(3):
        client.orders(1, 20)
    # the clock never advances by itself: every API call after the first must wait a full second
    assert sum(clock.sleeps) >= 2.0 - 1e-9


def test_change_quantity_sends_delta(tmp_path):
    client, fake, _ = make(tmp_path)
    fake.routes[("POST", "/v1/carts/")] = fixture("cart_add.json")
    client.change_quantity("00000000-0000-4000-8000-000000000001", "100001", 2)
    method, url, headers, body = next(c for c in fake.calls if "/v1/carts/" in c[1])
    assert method == "POST" and url.endswith("/v1/carts/00000000-0000-4000-8000-000000000001/items")
    assert headers["x-api-key"] == "key-carts"
    assert body == {"content": [{"clientOrigin": "WEB|SEARCH", "productId": "100001", "quantity": 2}],
                    "optimizedMode": True}


def test_search_returns_products(tmp_path):
    client, fake, _ = make(tmp_path)
    fake.routes[("GET", "/v1/products")] = fixture("search.json")
    products = client.search("beurre demi-sel", 5)
    assert products[0]["labels"]["brandLabel"] == "MARQUE L"
    url = next(u for _, u, _, _ in fake.calls if "/v1/products" in u)
    assert "searchTerm=beurre+demi-sel" in url or "searchTerm=beurre%20demi-sel" in url


def test_api_key_extracted_not_hardcoded():
    source = (ROOT / "src" / "chronodrive_mcp" / "client.py").read_text()
    assert not re.search(r'["\'][0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}["\']', source)
    assert "API_AUTH_CLIENT_ID" in source


def test_site_override_applies_to_cached_session(tmp_path):
    client, fake, _ = make(tmp_path)
    fake.routes[("GET", "/v1/products")] = fixture("search.json")
    client.search("beurre", 5)  # logs in: the account says 9999 / DRIVE
    again = Client(fake, lambda: Credentials("a@b.fr", "pw"), tmp_path, clock=Clock().time, sleep=lambda s: None,
                   site=("1016", "HOME_DELIVERY"))
    again.search("beurre", 5)  # cached session, override must still win
    headers = [h for _, u, h, _ in fake.calls if "/v1/products" in u][-1]
    assert (headers["x-chronodrive-site-id"], headers["x-chronodrive-site-mode"]) == ("1016", "HOME_DELIVERY")
    assert fake.logins == 1


def test_cart_400_explains_the_store_mode(tmp_path):
    client, fake, _ = make(tmp_path)
    fake.routes[("GET", "/v1/customers/me/carts")] = {"__status__": 400}
    original = fake.__call__

    class Fake400(type(fake)):
        def __call__(self, method, url, headers, body):
            status, h, payload = original(method, url, headers, body)
            if isinstance(payload, dict) and payload.get("__status__"):
                return payload["__status__"], h, {}
            return status, h, payload
    fake.__class__ = Fake400
    with pytest.raises(ChronodriveError) as err:
        client.cart()
    assert "CHRONODRIVE_SITE_MODE" in str(err.value) and "DRIVE" in str(err.value)


def test_session_from_an_older_version_is_discarded(tmp_path):
    import json
    (tmp_path / "session.json").write_text(json.dumps({
        "access_token": "old", "expires_at": 10_000, "site": {"id": "9999", "mode": "DRIVE"},
        "keys": {"customers": "k", "products": "k", "carts": "k"}}))  # no "sites" / "cities" keys
    client, fake, _ = make(tmp_path)
    fake.routes[("GET", "/v1/sites/")] = {"id": "1016", "name": "X"}
    client.site("1016")
    assert fake.logins == 1
