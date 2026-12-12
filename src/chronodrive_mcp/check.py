"""Contract check against the live site, for the weekly workflow: is the API still what this project expects?

Runs with a dedicated TEST account. Each step records ok / failed and, on failure, what changed (missing fields,
HTTP status) — never a secret or a personal value. The optional cart round trip adds one product and removes it, and
refuses to run when the cart is not empty (protection against running it on a real account).
"""
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass

from chronodrive_mcp.client import WEB, BlockedError, ChronodriveError, Client

EXPECTED = {
    "orders": {"content", "page"},
    "order": {"id", "status", "createdAt"},
    "order_detail": {"items"},
    "order_item": {"productId", "quantity"},
    "product": {"id", "labels", "prices", "stock"},
    "labels": {"brandLabel", "productLabel", "unitQuantityLabel"},
    "cart": {"id", "items"},
    "cart_answer": {"productId", "quantity", "returnType"},
}


@dataclass
class Step:
    name: str
    ok: bool
    detail: str = ""
    blocked: bool = False  # refused network (403/429): not a change of the site


def _missing(kind: str, obj) -> str:
    if not isinstance(obj, dict):
        return f"{kind}: réponse inattendue ({type(obj).__name__})"
    gone = sorted(EXPECTED[kind] - set(obj))
    return f"{kind}: champs disparus {gone}" if gone else ""


def run_check(client: Client, roundtrip_query: str | None = None) -> list[Step]:
    steps: list[Step] = []

    def step(name: str, fn: Callable[[], str]) -> bool:
        try:
            problem = fn() or ""
        except BlockedError as e:
            steps.append(Step(name, False, str(e), blocked=True))
            return False
        except ChronodriveError as e:
            problem = str(e)
        except Exception as e:  # noqa: BLE001 — a contract check reports, it does not crash
            problem = f"{type(e).__name__}: {e}"[:300]
        steps.append(Step(name, not problem, problem))
        return not problem

    if not step("configuration du site", lambda: (client._read_config(), "")[1]) or steps[-1].blocked:
        return steps
    if not step("connexion", lambda: (client.login(), "")[1]):
        return steps

    def orders():
        listing = client.orders(1, 5)
        problem = _missing("orders", listing)
        if problem or not listing["content"]:
            return problem
        first = listing["content"][0]
        detail = client.order(str(first["id"]))
        items = detail.get("items") or [{}]
        return _missing("order", first) or _missing("order_detail", detail) or _missing("order_item", items[0])
    step("historique des commandes", orders)

    found: list[dict] = []

    def search():
        found.extend(client.search(roundtrip_query or "eau minérale", 5))
        if not found:
            return "recherche : aucun résultat"
        return _missing("product", found[0]) or _missing("labels", found[0].get("labels"))
    step("recherche produit", search)

    cart: dict = {}

    def read_cart():
        cart.update(client.cart())
        return _missing("cart", cart)
    if not step("lecture du panier", read_cart) or roundtrip_query is None:
        return steps

    def roundtrip():
        if cart.get("items"):
            return "panier non vide : aller-retour refusé (compte de test attendu)"
        product = next((p for p in found if p.get("stock") in ("HIGH_STOCK", "MEDIUM_STOCK")), None)
        if product is None:
            return "aucun produit disponible pour l'aller-retour"
        added = (client.change_quantity(str(cart["id"]), str(product["id"]), 1).get("content") or [{}])[0]
        problem = _missing("cart_answer", added)
        removed = (client.change_quantity(str(cart["id"]), str(product["id"]), -1).get("content") or [{}])[0]
        if problem:
            return problem
        if added.get("quantity") != 1 or removed.get("quantity") not in (0, None):
            return f"aller-retour : quantités inattendues ({added.get('quantity')} puis {removed.get('quantity')})"
        if client.cart().get("items"):
            return "le panier n'est pas revenu vide"
        return ""
    step("panier : ajout puis retrait", roundtrip)
    return steps


def report(steps: list[Step]) -> str:
    lines = ["| Étape | Résultat | Détail |", "|---|---|---|"]
    lines += [f"| {s.name} | {'✅' if s.ok else '❌'} | {s.detail.replace('|', '/')} |" for s in steps]
    return "\n".join(lines) + f"\n\nSite : {WEB}\n"


def as_json(steps: list[Step]) -> str:
    return json.dumps([asdict(s) for s in steps], ensure_ascii=False)
