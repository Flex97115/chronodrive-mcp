"""A scripted stand-in for Chronodrive: routes (method, url) to canned responses and records every call."""
import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"

HOMEPAGE = (
    '<script>window.__NUXT__={config:{public:{API_AUTH_CLIENT_ID:"client-id-123456789",'
    'API_AUTH_DOMAIN:"connect.chronodrive.com",DOMAIN:"https://www.chronodrive.com",'
    'CHR_API_CUSTOMERS_APIKEY:"key-customers",CHR_API_PRODUCTS_APIKEY:"key-products",'
    'CHR_API_CARTS_APIKEY:"key-carts",CHR_API_SITES_APIKEY:"key-sites",CHR_API_CITIES_APIKEY:"key-cities"}}}</script>'
)
ME = {"id": "CUSTOMER", "lastVisitedSite": {"id": "9999", "mode": "DRIVE"}, "numberOfOrders": 45}


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text())


class FakeChronodrive:
    def __init__(self):
        self.calls: list[tuple[str, str, dict, dict | None]] = []
        self.logins = 0
        self.token_n = 0
        self.unauthorized: list[str] = []  # url substrings answering 401 once each (popped on use)
        self.always_401 = False
        self.routes: dict[tuple[str, str], object] = {}

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None):
        payload = json.loads(body) if body else None
        self.calls.append((method, url, headers, payload))
        if url == "https://www.chronodrive.com/":
            return 200, {}, HOMEPAGE
        if url.endswith("/identity/v1/password/login"):
            self.logins += 1
            return 200, {}, {"tkn": "tkn-x"}
        if "/oauth/authorize?" in url:
            return 303, {"Location": "https://www.chronodrive.com/?code=code-x"}, None
        if url.endswith("/oauth/token"):
            self.token_n += 1
            return 200, {}, {"access_token": f"token-{self.token_n}", "expires_in": 7200, "id_token": "i",
                             "token_type": "Bearer"}
        if self.always_401 and not url.endswith("/v1/customers/me"):
            return 401, {}, {"message": "Unauthorized"}
        for i, part in enumerate(self.unauthorized):
            if part in url:
                self.unauthorized.pop(i)
                return 401, {}, {"message": "Unauthorized"}
        path = url.removeprefix("https://api.chronodrive.com").split("?")[0]
        if path == "/v1/customers/me":
            return 200, {}, ME
        for (m, prefix), answer in self.routes.items():
            if m == method and path.startswith(prefix):
                return 200, {}, answer(payload) if callable(answer) else answer
        return 404, {}, {"status": 404, "title": "NOT_FOUND"}

    def api_calls(self):
        return [(m, u) for m, u, _, _ in self.calls if u.startswith("https://api.chronodrive.com")]


def site(sid, name, city, zip_code, distance, services=("HOME_DELIVERY",)):
    return {"id": sid, "name": name, "type": "SHOP", "status": "OPEN",
            "location": {"zipCode": zip_code, "city": city, "address": f"1 rue de {name}", "distance": distance},
            "supportedServices": [{"type": t} for t in services]}


CITIES = {"content": [{"zipCode": "31000", "city": "Toulouse", "latitude": "43.6", "longitude": "1.44"}]}
SITES = {"content": [site("1034", "Toulouse Lalande", "Toulouse", "31200", 5.2),
                     site("1016", "Toulouse Basso Cambo", "Toulouse", "31100", 5.5),
                     site("1099", "Petit drive", "Muret", "31600", 20.0, services=())]}

