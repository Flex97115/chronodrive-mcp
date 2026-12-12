"""Client for Chronodrive's internal web API (see docs/api-notes.md).

Reads the account (profile, orders, products, cart) and changes cart quantities. Every request goes through
`_request`, which refuses anything outside ALLOWED before touching the network: there is no way to order, book a slot
or pay from this module. Logs in like the website (ReachFive password login + PKCE), at most one re-login per call,
and spaces API calls at least one second apart.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

WEB = "https://www.chronodrive.com/"
API = "https://api.chronodrive.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/158.0 Safari/537.36")
SCOPE = "openid profile email phone"
MIN_INTERVAL = 1.0
TOKEN_MARGIN = 300  # re-login when the token has less than 5 minutes left

CONFIG_KEYS = ("API_AUTH_CLIENT_ID", "API_AUTH_DOMAIN", "DOMAIN", "CHR_API_CUSTOMERS_APIKEY",
               "CHR_API_PRODUCTS_APIKEY", "CHR_API_CARTS_APIKEY")
API_KEYS = {"customers": "CHR_API_CUSTOMERS_APIKEY", "products": "CHR_API_PRODUCTS_APIKEY",
            "carts": "CHR_API_CARTS_APIKEY", "sites": "CHR_API_SITES_APIKEY", "cities": "CHR_API_CITIES_APIKEY"}
OPTIONAL_KEYS = ("CHR_API_SITES_APIKEY", "CHR_API_CITIES_APIKEY")  # only needed to choose a store

# (method, path pattern, api key, needs site headers)
ALLOWED: tuple[tuple[str, re.Pattern, str, bool], ...] = (
    ("GET", re.compile(r"/v1/customers/me"), "customers", False),
    ("GET", re.compile(r"/v1/customers/me/orders"), "customers", False),
    ("GET", re.compile(r"/v1/customers/me/orders/[0-9]{1,15}"), "customers", False),
    ("GET", re.compile(r"/v1/customers/me/carts"), "customers", True),
    ("GET", re.compile(r"/v1/products"), "products", True),
    ("GET", re.compile(r"/v1/products/[0-9]{1,12}"), "products", True),
    ("POST", re.compile(r"/v1/carts/[0-9a-f-]{36}/items"), "carts", True),
    ("GET", re.compile(r"/v1/cities"), "cities", False),
    ("GET", re.compile(r"/v1/sites"), "sites", False),
    ("GET", re.compile(r"/v1/sites/[0-9]{1,6}"), "sites", False),
)

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict, object]]


class Credentials(NamedTuple):
    email: str
    password: str


class ChronodriveError(Exception):
    """Failure shown to the user (French message, never a secret)."""


class AuthError(ChronodriveError):
    pass


class BlockedError(ChronodriveError):
    """Chronodrive (Cloudflare) refuses this network: not a change of the site."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
    """Default transport: no redirects followed; JSON parsed when possible, else text."""
    req = urllib.request.Request(url, data=body, headers={"User-Agent": UA, **headers}, method=method)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=30) as r:
            status, hdrs, raw = r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        status, hdrs, raw = e.code, dict(e.headers), e.read()
    except urllib.error.URLError as e:
        raise ChronodriveError(f"Chronodrive injoignable ({e.reason}).") from e
    text = raw.decode("utf-8", "replace")
    try:
        return status, hdrs, json.loads(text) if text else None
    except ValueError:
        return status, hdrs, text


def _allowed(method: str, path: str) -> tuple[str, bool] | None:
    for m, pattern, api, site in ALLOWED:
        if m == method and pattern.fullmatch(path):
            return api, site
    return None


class Client:
    def __init__(self, transport: Transport, credentials: Callable[[], Credentials], state_dir: Path,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 site: tuple[str, str] | None = None):
        """`site` = (site id, mode such as DRIVE) overrides the store the account last used."""
        self.site_override = site
        self.transport = transport
        self.credentials = credentials
        self.state_dir = Path(state_dir)
        self.clock = clock
        self.sleep = sleep
        self._last_call: float | None = None
        self._session: dict | None = self._load_session()
        if self._session is not None and self.site_override:  # the configured store wins over the cached one
            self._session["site"] = {"id": self.site_override[0], "mode": self.site_override[1]}

    # --- session ---------------------------------------------------------------------------------------------

    @property
    def _session_file(self) -> Path:
        return self.state_dir / "session.json"

    def _load_session(self) -> dict | None:
        try:
            session = json.loads(self._session_file.read_text())
        except (OSError, ValueError):
            return None
        if not set(API_KEYS) <= set(session.get("keys") or {}):  # written by an older version: log in again
            return None
        return session if session.get("expires_at", 0) - TOKEN_MARGIN > self.clock() else None

    def _save_session(self, session: dict) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._session_file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(session, f)
        os.replace(tmp, self._session_file)

    def _read_config(self) -> dict[str, str]:
        status, _, html = self.transport("GET", WEB, {"Accept": "text/html"}, None)
        if status in (403, 429):
            raise BlockedError(f"Accès bloqué par Chronodrive depuis ce réseau (HTTP {status}) ; "
                               "les adresses de datacenter sont souvent refusées.")
        if status != 200 or not isinstance(html, str):
            raise ChronodriveError(f"Page d'accueil Chronodrive illisible (HTTP {status}).")
        config = {}
        for key in OPTIONAL_KEYS:
            m = re.search(r"\b" + key + r"[\"']?\s*:\s*\"([^\"]*)\"", html)
            config[key] = m.group(1) if m else ""
        for key in CONFIG_KEYS:
            m = re.search(r"\b" + key + r"[\"']?\s*:\s*\"([^\"]*)\"", html)
            if not m or not m.group(1):
                raise ChronodriveError(f"Configuration Chronodrive introuvable ({key}) : le site a changé.")
            config[key] = m.group(1)
        return config

    def login(self) -> dict:
        config = self._read_config()
        auth = f"https://{config['API_AUTH_DOMAIN']}"
        creds = self.credentials()
        status, _, body = self.transport(
            "POST", f"{auth}/identity/v1/password/login", {"Content-Type": "application/json"},
            json.dumps({"client_id": config["API_AUTH_CLIENT_ID"], "email": creds.email,
                        "password": creds.password, "scope": SCOPE}).encode())
        del creds
        if status != 200 or not isinstance(body, dict) or "tkn" not in body:
            raise AuthError(f"Connexion à Chronodrive refusée (identifiants, HTTP {status}).")
        if body.get("mfaRequired"):
            raise AuthError("Connexion à Chronodrive refusée : un code de vérification est demandé.")
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {"client_id": config["API_AUTH_CLIENT_ID"], "response_type": "code",
                  "redirect_uri": config["DOMAIN"], "scope": SCOPE, "tkn": body["tkn"],
                  "code_challenge": challenge, "code_challenge_method": "S256",
                  "nonce": secrets.token_hex(8), "persistent": "true"}
        status, headers, _ = self.transport("GET", f"{auth}/oauth/authorize?" + urllib.parse.urlencode(params), {},
                                            None)
        location = next((v for k, v in headers.items() if k.lower() == "location"), "")
        code = urllib.parse.parse_qs(urllib.parse.urlparse(location).query).get("code", [None])[0]
        if status not in (302, 303) or not code:
            raise AuthError(f"Connexion à Chronodrive refusée (autorisation, HTTP {status}).")
        status, _, token = self.transport(
            "POST", f"{auth}/oauth/token", {"Content-Type": "application/json"},
            json.dumps({"client_id": config["API_AUTH_CLIENT_ID"], "code": code, "code_verifier": verifier,
                        "grant_type": "authorization_code", "redirect_uri": config["DOMAIN"]}).encode())
        if status != 200 or not isinstance(token, dict) or not token.get("access_token"):
            raise AuthError(f"Connexion à Chronodrive refusée (jeton, HTTP {status}).")
        session = {"access_token": token["access_token"],
                   "expires_at": self.clock() + int(token.get("expires_in", 3600)),
                   "keys": {name: config.get(key, "") for name, key in API_KEYS.items()}, "site": None}
        self._session = session
        me = self._call("GET", "/v1/customers/me", "customers", False, None, None)
        site = me.get("lastVisitedSite") or {}
        if self.site_override:
            site = {"id": self.site_override[0], "mode": self.site_override[1]}
        if not site.get("id") or not site.get("mode"):
            raise ChronodriveError("Magasin Chronodrive du compte introuvable : choisissez un magasin sur le site, "
                                   "ou réglez CHRONODRIVE_SITE_ID et CHRONODRIVE_SITE_MODE.")
        session["site"] = {"id": str(site["id"]), "mode": str(site["mode"])}
        self._save_session(session)
        return session

    # --- requests --------------------------------------------------------------------------------------------

    def _throttle(self) -> None:
        if self._last_call is not None:
            wait = self._last_call + MIN_INTERVAL - self.clock()
            if wait > 0:
                self.sleep(wait)
        self._last_call = self.clock()

    def _call(self, method, path, api, site, params, body):
        session = self._session
        headers = {"authorization": f"Bearer {session['access_token']}", "x-api-key": session["keys"][api],
                   "x-device-type": "WEB", "accept": "application/json", "content-type": "application/json"}
        if site:
            headers["x-chronodrive-site-id"] = session["site"]["id"]
            headers["x-chronodrive-site-mode"] = session["site"]["mode"]
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        self._throttle()
        status, _, payload = self.transport(method, url, headers, json.dumps(body).encode() if body else None)
        if status == 401:
            raise AuthError("Connexion à Chronodrive refusée (session expirée).")
        if status in (403, 429):
            raise BlockedError(f"Accès bloqué par Chronodrive (HTTP {status}) sur {path}.")
        if status == 400 and path.startswith("/v1/customers/me/carts"):
            mode = self._session["site"]["mode"]
            raise ChronodriveError(
                f"Chronodrive refuse de lire le panier en mode {mode} (HTTP 400) : le magasin ou le mode choisi sur le "
                "site (Drive, Livraison…) ne correspond pas. Réglez CHRONODRIVE_SITE_ID et CHRONODRIVE_SITE_MODE "
                "(par exemple DRIVE ou HOME_DELIVERY) comme sur le site.")
        if status >= 400:
            raise ChronodriveError(f"Chronodrive a répondu {status} sur {path}.")
        return payload if isinstance(payload, dict) else {}

    def _request(self, method: str, path: str, api: str | None = None, params: dict | None = None,
                 body: dict | None = None) -> dict:
        rule = _allowed(method, path)
        if rule is None:
            raise ChronodriveError(f"Appel Chronodrive interdit : {method} {path}.")
        api, site = rule
        if self._session is None:
            self.login()
        try:
            return self._call(method, path, api, site, params, body)
        except AuthError:
            self.login()
            try:
                return self._call(method, path, api, site, params, body)
            except AuthError as e:
                raise AuthError("Connexion à Chronodrive refusée après reconnexion.") from e

    # --- public API ------------------------------------------------------------------------------------------

    def me(self) -> dict:
        return self._request("GET", "/v1/customers/me")

    def orders(self, page: int, size: int) -> dict:
        return self._request("GET", "/v1/customers/me/orders", params={"page": page, "size": size})

    def order(self, order_id: str) -> dict:
        return self._request("GET", f"/v1/customers/me/orders/{order_id}")

    def search(self, query: str, limit: int) -> list[dict]:
        result = self._request("GET", "/v1/products", params={"searchTerm": query, "page": 1, "size": limit})
        return list(result.get("content") or [])[:limit]

    def product(self, product_id: str) -> dict:
        return self._request("GET", f"/v1/products/{product_id}")

    def alternatives(self, product_id: str, limit: int = 4) -> list[dict]:
        ids = [s["id"] for s in self.product(product_id).get("substitutionProducts") or [] if s.get("id")]
        return [self.product(str(i)) for i in ids[:limit]]

    def cart(self) -> dict:
        carts = self._request("GET", "/v1/customers/me/carts", params={"withCoupons": "true"}).get("content") or []
        if not carts:
            raise ChronodriveError("Panier Chronodrive introuvable.")
        return carts[0]

    def set_site(self, site_id: str, mode: str) -> None:
        """Use this store and mode from now on (the account on chronodrive.com is not changed)."""
        self.site_override = (site_id, mode)
        if self._session is not None:
            self._session["site"] = {"id": site_id, "mode": mode}

    def current_site(self) -> dict:
        if self._session is None:
            self.login()
        return dict(self._session["site"])

    def cities(self, term: str) -> list[dict]:
        return list(self._request("GET", "/v1/cities", params={"searchTerm": term}).get("content") or [])

    def sites_near(self, city: str, zip_code: str) -> list[dict]:
        params = {"nearCityName": city, "nearZipCode": zip_code, "filter": "status:OPENING_SOON|OPEN"}
        return list(self._request("GET", "/v1/sites", params=params).get("content") or [])

    def site(self, site_id: str) -> dict:
        return self._request("GET", f"/v1/sites/{site_id}")

    def change_quantity(self, cart_id: str, product_id: str, delta: int) -> dict:
        """Chronodrive takes a DELTA (+n adds n, -n removes n), not a target quantity."""
        body = {"content": [{"clientOrigin": "WEB|SEARCH", "productId": product_id, "quantity": delta}],
                "optimizedMode": True}
        return self._request("POST", f"/v1/carts/{cart_id}/items", body=body)
