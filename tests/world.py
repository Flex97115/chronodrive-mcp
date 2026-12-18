"""A small simulated Chronodrive account (orders, catalog, cart with stock limits) on top of FakeChronodrive."""
import datetime as dt

from chronodrive_mcp.client import Client, Credentials
from chronodrive_mcp.service import Service
from tests.fakes import FakeChronodrive, fixture

CART_ID = "00000000-0000-4000-8000-000000000001"
NOW = dt.datetime(2026, 12, 12, 10, 0, tzinfo=dt.UTC)


class World:
    def __init__(self, tmp_path):
        self.fake = FakeChronodrive()
        self.cart_lines: dict[str, int] = {}
        self.stock: dict[str, int] = {}
        self.missing: set[str] = set()
        self.images: dict[str, str] = {}  # product id -> zoom path served by the product details
        self.history = fixture("history.json")
        self.search_results = fixture("search.json")
        f = self.fake
        f.routes[("GET", "/v1/customers/me/orders/")] = self._order
        f.routes[("GET", "/v1/customers/me/orders")] = {
            "content": [{k: o[k] for k in ("id", "status", "createdAt", "mode")} for o in self.history["orders"]],
            "page": {"totalElements": 6}}
        f.routes[("GET", "/v1/customers/me/carts")] = self._cart
        f.routes[("POST", "/v1/carts/")] = self._add
        f.routes[("GET", "/v1/products/")] = self._product
        f.routes[("GET", "/v1/products")] = lambda _: self.search_results
        self.service = Service(client_factory=self.client, db_path=tmp_path / "state" / "history.db",
                               now=lambda: NOW)

    def client(self) -> Client:
        def call(method, url, headers, body):
            status, h, payload = self.fake(method, url, headers, body)
            if isinstance(payload, dict) and payload.get("__status__"):
                return payload["__status__"], h, {"status": payload["__status__"]}
            return status, h, payload
        return Client(call, lambda: Credentials("a@b.fr", "pw"), self.service.db_path.parent,
                      clock=lambda: 0.0, sleep=lambda s: None)

    def _last_id(self) -> str:
        return self.fake.calls[-1][1].split("?")[0].rsplit("/", 1)[1]

    def _order(self, _):
        return next(o for o in self.history["orders"] if o["id"] == self._last_id())

    def _cart(self, _):
        return {"content": [{"id": CART_ID, "items": [{"quantity": q, "product": {"id": p}}
                                                       for p, q in self.cart_lines.items() if q > 0]}]}

    def _add(self, body):
        item = body["content"][0]
        pid, delta = item["productId"], item["quantity"]
        wished = self.cart_lines.get(pid, 0) + delta
        got = min(wished, self.stock.get(pid, 999))
        self.cart_lines[pid] = got
        return {"content": [{"productId": pid, "quantity": got, "wishedQuantity": wished,
                             "returnType": "SUCCESS" if got == wished else "STOCK_LIMITED"}]}

    def _product(self, _):
        pid = self._last_id()
        if pid in self.missing:
            return {"__status__": 404}
        p = self.history["products"].get(pid) or {"labels": {"brandLabel": "X", "productLabel": pid,
                                                             "unitQuantityLabel": "1"}, "stock": "HIGH_STOCK"}
        if pid in self.images:
            p = {**p, "images": {"zooms": [self.images[pid]]}}
        return {"id": pid, **p}
