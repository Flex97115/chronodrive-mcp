"""Groceries operations for an agent: sync the history, habits, search, cart reads and target-quantity writes.

Every write goes through cart rules (cart.py): filling the cart uses target totals, never lowered and never on the
user's own lines (cart_set); exact quantities and removals only on the user's explicit request (cart_update); the
agent's last batch can be undone (batches named "ui-..." are the user's app gestures: never undone, see cart.py).
Nothing here can order, book a slot or pay.
"""
import datetime as dt
import json
import logging
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from chronodrive_mcp import cart as cartlib
from chronodrive_mcp import habits as habitslib
from chronodrive_mcp import store
from chronodrive_mcp.client import BlockedError, ChronodriveError, Client
from chronodrive_mcp.query import run_query

log = logging.getLogger(__name__)

AVAILABLE = {"HIGH_STOCK", "MEDIUM_STOCK", "LOW_STOCK"}
ROOMS = ("placard", "frigo", "congelateur", "salle_de_bain", "menage", "autre")
ROOM_LABELS = {"placard": "Placard", "frigo": "Frigo", "congelateur": "Congélateur", "salle_de_bain": "Salle de bain",
               "menage": "Ménage", "autre": "Autre"}
MAX_ITEMS = 80
MAX_PHOTO_BACKFILL = 60  # product sheets fetched per sync to fill missing photos (the client throttles each call)
PHOTO_BATCH = 5
STATUS_RANK = {"socle": 0, "rythme_long": 1, "ponctuel": 2, "ecarte": 3}
MAX_QUANTITY = 24
FEEDBACK_KINDS = ("still_have", "quantity", "never", "alt_ok")
MODES = {"DRIVE": "Drive (retrait)", "HOME_DELIVERY": "Livraison à domicile"}
FLAGS = {"isFrench": "français", "isLocal": "local", "isFirstPrice": "premier prix", "isAuchan": "marque distributeur",
         "isSeasonal": "de saison", "isFresh": "frais", "isFrozen": "surgelé"}


class InvalidRequest(ChronodriveError):
    pass


def compact(product: dict) -> dict:
    labels = product.get("labels") or {}
    prices = product.get("prices") or {}
    return {"product_id": str(product.get("id")), "brand": labels.get("brandLabel"),
            "label": labels.get("productLabel"), "pack": labels.get("unitQuantityLabel"),
            "price": prices.get("defaultPrice"), "price_per_unit": prices.get("pricePerUnitMeasure"),
            "available": product.get("stock") in AVAILABLE and product.get("isEligible", True) is not False,
            "image": store.image_url(product)}


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _lines(c: dict) -> list[cartlib.Line]:
    return [cartlib.Line(str((i.get("product") or {}).get("id")), int(i.get("quantity") or 0))
            for i in c.get("items") or [] if int(i.get("quantity") or 0) > 0]


def _product_id(value) -> str:
    text = str(value)
    if not text.isdigit() or len(text) > 12:
        raise InvalidRequest(f"Identifiant de produit invalide : {text[:20]!r}.")
    return text


@dataclass
class Service:
    client_factory: Callable[[], Client]
    db_path: Path
    now: Callable[[], dt.datetime] = field(default=lambda: dt.datetime.now(dt.UTC))
    publish_to: Path | None = None
    _client: Client | None = None

    @property
    def client(self) -> Client:
        if self._client is None:
            self._client = self.client_factory()
            saved = self._saved_store()
            if saved:  # the store chosen with set_store wins over configuration and account
                self._client.set_site(saved["store_id"], saved["mode"])
        return self._client

    def _saved_store(self) -> dict | None:
        if not self.db_path.exists():
            return None
        row = self.db().execute("SELECT value FROM meta WHERE key = 'store'").fetchone()
        return json.loads(row[0]) if row else None

    def db(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        return store.open_db(self.db_path)

    def _publish(self, db) -> None:
        if self.publish_to is not None:
            store.publish(db, self.publish_to)

    # --- history and habits -----------------------------------------------------------------------------------

    def sync(self) -> dict:
        db = self.db()
        client = self.client
        new = 0
        had_photo = {pid for pid, image in db.execute("SELECT product_id, image FROM products") if image}
        for order in client.orders(1, 50).get("content") or []:
            if order.get("status") not in ("DELIVERED", "CANCELED"):
                continue
            if db.execute("SELECT 1 FROM orders WHERE id=?", (str(order["id"]),)).fetchone():
                store.upsert_order(db, order, {})
                continue
            store.upsert_order(db, order, client.order(str(order["id"])))
            new += order["status"] == "DELIVERED"
        pids = [r[0] for r in db.execute("SELECT DISTINCT product_id FROM order_lines")]
        looked_up = set()
        for pid in store.missing_products(db, pids):
            looked_up.add(pid)
            try:
                store.upsert_product(db, client.product(pid))
            except ChronodriveError:
                continue
        result = []
        habits = habitslib.compute_habits(db, self.now().date())
        for h in habits:
            if h.status not in ("socle", "rythme_long"):
                continue
            entry = {"product_id": h.product_id, "brand": h.brand, "label": h.label, "pack": h.pack,
                     "status": h.status, "orders_seen": h.orders_seen, "last_bought": h.last_bought.isoformat(),
                     "median_interval_days": h.median_interval_days, "usual_quantity": h.usual_quantity,
                     "quantity_ambiguous": h.quantity_ambiguous, "due": h.due, "introuvable": False,
                     "available": None}
            if h.status == "socle" or h.due:
                looked_up.add(h.product_id)
                try:
                    product = client.product(h.product_id)
                    store.upsert_product(db, product)
                    entry["available"] = compact(product)["available"]
                except ChronodriveError:
                    entry["introuvable"] = True
            result.append(entry)
        photos = self._backfill_photos(db, habits, looked_up, had_photo)
        db.execute("INSERT OR REPLACE INTO meta VALUES ('last_sync', ?)", (self.now().isoformat(timespec="seconds"),))
        db.commit()
        self._publish(db)
        socle = sum(e["status"] == "socle" for e in result)
        message = f"Historique à jour ({new} nouvelle(s) commande(s)) ; {socle} produits habituels."
        if photos["added"] or photos["missing"]:
            message += f" {photos['added']} photo(s) ajoutée(s), {photos['missing']} encore sans photo."
        return {"new_orders": new, "habits": result, "store": self._store_summary(), "photos": photos,
                "message": message}

    def _backfill_photos(self, db, habits: list[habitslib.Habit], looked_up: set[str], had_photo: set[str]) -> dict:
        """Fetch the product sheets of habit products stored without a photo (regular habits first).

        Products stored before the image column, or only seen in order details, have none. At most
        MAX_PHOTO_BACKFILL sheets per sync, by batches of PHOTO_BATCH; a failed lookup is skipped, a refusal
        (HTTP 403/429) ends the backfill until the next sync. Never fails the sync. "added" counts the habit
        photos gained during this sync (live availability checks included).
        """
        images = dict(db.execute("SELECT product_id, image FROM products"))
        ranked = sorted((h for h in habits if not images.get(h.product_id) and h.product_id not in looked_up),
                        key=lambda h: STATUS_RANK.get(h.status, len(STATUS_RANK)))
        todo = [h.product_id for h in ranked][:MAX_PHOTO_BACKFILL]
        try:
            for start in range(0, len(todo), PHOTO_BATCH):
                for pid in todo[start:start + PHOTO_BATCH]:
                    try:
                        store.upsert_product(db, self.client.product(pid))
                    except BlockedError:
                        raise
                    except ChronodriveError:
                        continue
        except BlockedError:
            pass
        images = dict(db.execute("SELECT product_id, image FROM products"))
        with_photo = {h.product_id for h in habits if images.get(h.product_id)}
        return {"added": len(with_photo - had_photo), "missing": len(habits) - len(with_photo)}

    def query(self, sql: str) -> dict:
        """Read-only SQL over the local history (views commandes, lignes, produits, retours)."""
        self.db().close()  # creates the views in a database written by an older version
        return run_query(self.db_path, sql)

    # --- store -------------------------------------------------------------------------------------------------

    @staticmethod
    def _modes(site: dict) -> list[str]:
        services = {s.get("type") for s in site.get("supportedServices") or [] if isinstance(s, dict)}
        return ["DRIVE"] + (["HOME_DELIVERY"] if "HOME_DELIVERY" in services else [])

    def list_stores(self, place: str) -> dict:
        """Stores near a city name or postcode, nearest first, with the modes each offers."""
        place = place.strip()
        if not place or len(place) > 80:
            raise InvalidRequest("Indiquez une ville ou un code postal.")
        cities = self.client.cities(place)
        if not cities:
            return {"stores": [], "message": f"Aucune ville trouvée pour « {place} »."}
        city = cities[0]
        stores = []
        for s in self.client.sites_near(city.get("city", ""), city.get("zipCode", ""))[:10]:
            loc = s.get("location") or {}
            stores.append({"store_id": str(s.get("id")), "name": s.get("name"), "address": loc.get("address"),
                           "zip_code": loc.get("zipCode"), "city": loc.get("city"),
                           "distance_km": round(float(loc.get("distance") or 0), 1), "modes": self._modes(s)})
        return {"stores": stores, "near": f"{city.get('city')} ({city.get('zipCode')})",
                "message": f"{len(stores)} magasin(s) près de {city.get('city')}."}

    def get_store(self) -> dict:
        saved = self._saved_store()
        if saved:
            return {**saved, "source": "choisi",
                    "message": f"Magasin choisi : {saved['name']}, {MODES[saved['mode']]}."}
        source = "configuré" if self.client.site_override else "compte"
        site = self.client.current_site()
        try:
            name = self.client.site(site["id"]).get("name")
        except ChronodriveError:
            name = None
        hint = "" if source == "configuré" else (" (dernier magasin enregistré sur le compte : à confirmer avec "
                                                 "l'utilisateur)")
        return {"store_id": site["id"], "mode": site["mode"], "name": name, "source": source,
                "message": f"Magasin {source} : {name or site['id']}, {MODES.get(site['mode'], site['mode'])}{hint}."}

    def set_store(self, store_id: str, mode: str) -> dict:
        if mode not in MODES:
            raise InvalidRequest(f"Mode inconnu : {mode!r} (attendu : {', '.join(MODES)}).")
        if not str(store_id).isdigit() or len(str(store_id)) > 6:
            raise InvalidRequest("Identifiant de magasin invalide : utilisez list_stores.")
        site = self.client.site(str(store_id))
        if mode not in self._modes(site):
            raise InvalidRequest(f"{site.get('name')} ne propose pas le mode {MODES[mode]}.")
        choice = {"store_id": str(store_id), "mode": mode, "name": site.get("name")}
        db = self.db()
        db.execute("INSERT OR REPLACE INTO meta VALUES ('store', ?)", (json.dumps(choice, ensure_ascii=False),))
        db.commit()
        self.client.set_site(choice["store_id"], mode)
        return {**choice, "message": f"Magasin enregistré : {choice['name']}, {MODES[mode]}. Le panier et le "
                                     "catalogue sont ceux de ce magasin et de ce mode."}

    def _store_summary(self) -> dict:
        saved = self._saved_store()
        if saved:
            return saved
        site = self.client.current_site()
        return {"store_id": site["id"], "mode": site["mode"], "name": None}

    # --- catalog -----------------------------------------------------------------------------------------------

    def search(self, query: str, limit: int = 5) -> dict:
        query = query.strip()
        if not query or len(query) > 120:
            raise InvalidRequest("Recherche vide ou trop longue (120 caractères au plus).")
        limit = max(1, min(int(limit), 10))
        products = self.client.search(query, limit)
        db = self.db()
        for p in products:
            store.upsert_product(db, p)
        if not products:
            return {"products": [], "message": f"Aucun produit trouvé pour « {query} »."}
        return {"products": [compact(p) for p in products], "message": f"{len(products)} produit(s) trouvé(s)."}

    def alternatives(self, product_id: str) -> dict:
        alts = [p for p in self.client.alternatives(_product_id(product_id)) if compact(p)["available"]]
        db = self.db()
        for p in alts:
            store.upsert_product(db, p)
        return {"products": [compact(p) for p in alts],
                "message": f"{len(alts)} alternative(s) disponible(s)." if alts else "Aucune alternative proposée."}

    def details(self, product_ids: list[str]) -> dict:
        """Live product sheets to compare products: ingredients, allergens, origin, prices, a few flags."""
        if not isinstance(product_ids, list) or not 0 < len(product_ids) <= 5:
            raise InvalidRequest("Entre 1 et 5 produits à la fois.")
        out = []
        for pid in product_ids:
            p = self.client.product(_product_id(pid))
            ch = p.get("characteristics") or {}
            desc = p.get("descriptions") or {}
            flags = p.get("flags") or {}
            allergens = [a.get("label") or a.get("name") for a in ch.get("allergens") or [] if isinstance(a, dict)]
            out.append({**compact(p),
                        "ingredients": ch.get("ingredients") or None, "origin": ch.get("origin") or None,
                        "allergens": [a for a in allergens if a and "supprimer" not in a.lower()],
                        "usage": desc.get("usage") or None, "storage": desc.get("conservation") or None,
                        "lowest_recent_price": (p.get("prices") or {}).get("lastPeriodLowestPrice"),
                        "flags": [name for key, name in FLAGS.items() if flags.get(key)]})
        return {"products": out, "message": f"{len(out)} fiche(s) produit."}

    # --- cart --------------------------------------------------------------------------------------------------

    def _current_cart(self, db, cart: dict | None = None):
        c = cart if cart is not None else self.client.cart()
        cart_id, lines = str(c["id"]), _lines(c)
        journal = [cartlib.JournalRow(ci, p, b, a, dt.datetime.fromisoformat(at), batch)
                   for ci, p, b, a, at, batch in db.execute("SELECT * FROM journal")]
        if not cartlib.journal_valid(cart_id, lines, journal):
            db.execute("DELETE FROM journal")
            db.commit()
            journal = []
        return cart_id, lines, journal

    def cart_get(self) -> dict:
        """The cart lines with owner, labels, photo, unit price and line total; "total" when every line has a price.

        Products the cart payload describes (labels) are stored first, so a product never ordered is known too; a
        line whose product is unknown keeps price, line_total and image at None (never an error)."""
        db = self.db()
        cart = self.client.cart()
        for item in cart.get("items") or []:
            product = item.get("product") if isinstance(item, dict) else None
            if isinstance(product, dict) and product.get("id") and isinstance(product.get("labels"), dict):
                try:
                    store.upsert_product(db, product)
                except (TypeError, ValueError, AttributeError, KeyError, sqlite3.Error):  # never fails the read
                    log.warning("cart product %s not stored", str(product.get("id"))[:20], exc_info=True)
        cart = {**cart, "items": [i for i in cart.get("items") or [] if isinstance(i, dict)]}
        cart_id, lines, journal = self._current_cart(db, cart)
        out = []
        for line in lines:
            entry = {"product_id": line.product_id, "quantity": line.quantity, "owner": cartlib.owner(line, journal)}
            row = db.execute("SELECT brand, label, pack, price, image FROM products WHERE product_id=?",
                             (line.product_id,)).fetchone()
            if row:
                entry.update(brand=row[0], label=row[1], pack=row[2])
            price = row[3] if row and isinstance(row[3], int | float) and not isinstance(row[3], bool) else None
            entry.update(price=price, line_total=round(price * line.quantity, 2) if price is not None else None,
                         image=row[4] if row else None)
            out.append(entry)
        result = {"lines": out}
        amount = _dict(cart.get("amounts")).get("totalCartAmount")
        if isinstance(amount, int | float) and not isinstance(amount, bool):
            result["total"] = round(amount, 2)  # Chronodrive's own total (promotions included)
        elif all(e["line_total"] is not None for e in out):
            result["total"] = round(sum(e["line_total"] for e in out), 2)
        stale = cartlib.stale_agent_lines(journal, lines, self.now())
        return {**result, "stale_agent_lines": stale, "store": self._store_summary(),
                "message": f"{len(lines)} produit(s) dans le panier"
                           + (f", dont {len(stale)} ajouté(s) par l'agent il y a plus de 7 jours." if stale else ".")}

    def cart_set(self, items: list[dict], batch: str | None = None) -> dict:
        """items: [{product_id, quantity (target total 1-24), reason}]."""
        if not isinstance(items, list) or not 0 < len(items) <= MAX_ITEMS:
            raise InvalidRequest(f"Entre 1 et {MAX_ITEMS} produits par appel.")
        wants = []
        for i in items:
            if not isinstance(i, dict):
                raise InvalidRequest("Chaque produit doit avoir product_id, quantity et reason.")
            qty = i.get("quantity")
            if not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= MAX_QUANTITY:
                raise InvalidRequest(f"Quantité invalide (1 à {MAX_QUANTITY}) pour {i.get('product_id')}.")
            wants.append(cartlib.Want(_product_id(i.get("product_id")), qty, str(i.get("reason") or "")[:80]))
        batch = batch or uuid.uuid4().hex[:12]
        db = self.db()
        cart_id, lines, journal = self._current_cart(db)
        actions = cartlib.plan_add(cart_id, lines, journal, wants)
        changed = {a.product_id for a in actions}
        current = {line.product_id: line.quantity for line in lines}
        unchanged = [{"product_id": w.product_id, "quantity": current.get(w.product_id, 0),
                      "note": f"déjà {current.get(w.product_id, 0)} dans le panier"}
                     for w in cartlib.merge_wants(wants) if w.product_id not in changed]
        applied, failed = [], []
        at = self.now().isoformat(timespec="seconds")
        for a in actions:
            try:
                answer = (self.client.change_quantity(cart_id, a.product_id, a.delta).get("content") or [{}])[0]
            except ChronodriveError as e:
                failed.append({"product_id": a.product_id, "rupture": False, "message": str(e)})
                continue
            got = int(answer.get("quantity", a.before))
            if got != a.before:
                db.execute("INSERT INTO journal VALUES (?,?,?,?,?,?)",
                           (cart_id, a.product_id, a.before, got, at, batch))
            if got >= a.after and answer.get("returnType", "SUCCESS") == "SUCCESS":
                applied.append({"product_id": a.product_id, "before": a.before, "after": got, "note": a.note})
            else:
                failed.append({"product_id": a.product_id, "rupture": True, "before": a.before, "after": got,
                               "wanted": a.after, "message": f"Stock insuffisant : {got} sur {a.after}."})
        db.commit()
        return {"applied": applied, "unchanged": unchanged, "failed": failed,
                "message": f"{len(applied)} ligne(s) ajoutée(s) ou augmentée(s), {len(failed)} en rupture ou en échec."}

    def cart_update(self, items: list[dict], batch: str | None = None) -> dict:
        """Exact quantities the USER asked for: lower, raise, or 0 to remove, on any line. items: [{product_id,
        quantity (0-24)}]. Undoable with cart_undo, unless the batch is a "ui-..." app gesture."""
        if not isinstance(items, list) or not 0 < len(items) <= MAX_ITEMS:
            raise InvalidRequest(f"Entre 1 et {MAX_ITEMS} produits par appel.")
        targets = []
        for i in items:
            qty = i.get("quantity") if isinstance(i, dict) else None
            if not isinstance(qty, int) or isinstance(qty, bool) or not 0 <= qty <= MAX_QUANTITY:
                raise InvalidRequest(f"Quantité invalide (0 à {MAX_QUANTITY}) pour {i}.")
            targets.append((_product_id(i.get("product_id")), qty))
        batch = batch or uuid.uuid4().hex[:12]
        db = self.db()
        cart_id, lines, _ = self._current_cart(db)
        applied, failed = [], []
        at = self.now().isoformat(timespec="seconds")
        for a in cartlib.plan_exact(lines, targets):
            try:
                answer = (self.client.change_quantity(cart_id, a.product_id, a.delta).get("content") or [{}])[0]
            except ChronodriveError as e:
                failed.append({"product_id": a.product_id, "rupture": False, "message": str(e)})
                continue
            got = int(answer.get("quantity", a.before) or 0)
            if got != a.before:
                db.execute("INSERT INTO journal VALUES (?,?,?,?,?,?)",
                           (cart_id, a.product_id, a.before, got, at, batch))
            if got == a.after:
                applied.append({"product_id": a.product_id, "before": a.before, "after": got, "note": a.note})
            else:
                failed.append({"product_id": a.product_id, "rupture": got < a.after, "before": a.before,
                               "after": got, "wanted": a.after,
                               "message": f"Quantité obtenue : {got} au lieu de {a.after}."})
        db.commit()
        removed = sum(a["after"] == 0 for a in applied)
        return {"applied": applied, "failed": failed,
                "message": f"{len(applied)} ligne(s) modifiée(s) dont {removed} retirée(s), {len(failed)} en échec."}

    def cart_undo(self) -> dict:
        db = self.db()
        cart_id, lines, journal = self._current_cart(db)
        undone = []
        for a in cartlib.plan_undo(cart_id, lines, journal):
            self.client.change_quantity(cart_id, a.product_id, a.delta)
            db.execute("DELETE FROM journal WHERE cart_id=? AND product_id=?", (cart_id, a.product_id))
            undone.append({"product_id": a.product_id, "before": a.before, "after": a.after})
        db.commit()
        return {"undone": undone, "message": f"{len(undone)} ligne(s) remise(s) comme avant."}

    def feedback(self, product_id: str, kind: str, value: int | None = None) -> dict:
        if kind not in FEEDBACK_KINDS:
            raise InvalidRequest(f"Type de retour inconnu : {kind!r} (attendu : {', '.join(FEEDBACK_KINDS)}).")
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)
                                  or not 0 <= value <= MAX_QUANTITY):
            raise InvalidRequest("Valeur invalide.")
        db = self.db()
        db.execute("INSERT INTO feedback VALUES (?,?,?,?)",
                   (self.now().isoformat(timespec="seconds"), _product_id(product_id), kind, value))
        db.commit()
        self._publish(db)
        return {"message": "C'est noté."}

    def feedback_remove(self, product_id: str, kind: str) -> dict:
        """Take back the latest feedback of this kind for this product."""
        if kind not in FEEDBACK_KINDS:
            raise InvalidRequest(f"Type de retour inconnu : {kind!r} (attendu : {', '.join(FEEDBACK_KINDS)}).")
        product_id = _product_id(product_id)
        db = self.db()
        cur = db.execute("DELETE FROM feedback WHERE rowid = (SELECT rowid FROM feedback WHERE product_id=? AND kind=?"
                         " ORDER BY at DESC, rowid DESC LIMIT 1)", (product_id, kind))
        db.commit()
        if not cur.rowcount:
            return {"removed": False, "message": "Rien à annuler."}
        self._publish(db)
        return {"removed": True, "message": "C'est annulé."}

    def set_room(self, product_id: str, room: str) -> dict:
        if room not in ROOMS:
            raise InvalidRequest(f"Pièce inconnue : {room!r} (attendu : {', '.join(ROOMS)}).")
        product_id = _product_id(product_id)
        db = self.db()
        key = self._habit_key(db, product_id)
        db.execute("INSERT INTO rooms VALUES (?,?) ON CONFLICT(key) DO UPDATE SET room=excluded.room", (key, room))
        db.commit()
        self._publish(db)
        return {"message": f"Rangé dans {ROOM_LABELS[room]}."}

    @staticmethod
    def _habit_key(db, product_id: str) -> str:
        """Habit key of a product that appears in an order line (same grouping as compute_habits)."""
        if not db.execute("SELECT 1 FROM order_lines WHERE product_id=?", (product_id,)).fetchone():
            raise InvalidRequest("Ce produit n'a pas d'historique d'achat.")
        row = db.execute("SELECT brand, label, pack FROM products WHERE product_id=?", (product_id,)).fetchone()
        return habitslib.product_key(*row) if row else f"id:{product_id}"

    def habits_view(self) -> dict:
        db = self.db()
        rooms = dict(db.execute("SELECT key, room FROM rooms"))
        stock = dict(db.execute("SELECT product_id, stock FROM products"))
        images = dict(db.execute("SELECT product_id, image FROM products"))
        items = [{"product_id": h.product_id, "brand": h.brand, "label": h.label, "pack": h.pack,
                  "image": images.get(h.product_id), "room": rooms.get(h.key), "score": round(h.score, 2),
                  "usual_quantity": h.usual_quantity, "quantity_ambiguous": h.quantity_ambiguous,
                  "status": h.status, "available": stock.get(h.product_id) is None or stock[h.product_id] in AVAILABLE}
                 for h in habitslib.compute_habits(db, self.now().date()) if h.status in ("socle", "rythme_long")]
        items.sort(key=lambda i: (ROOMS.index(i["room"]) if i["room"] else len(ROOMS), -i["score"]))
        return {"items": items, "rooms": [{"id": r, "label": ROOM_LABELS[r]} for r in ROOMS]}
