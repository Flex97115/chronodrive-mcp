# Chronodrive internal API — observed 2026-12-12

Observed in a browser session (structure only) and reproduced from a terminal.
Unofficial API: anything here can change without notice. Fixtures in `tests/fixtures/` are anonymized captures.

## Public configuration (no secret, re-read at every login)

`GET https://www.chronodrive.com/` (desktop browser User-Agent) embeds the Nuxt public runtime config. Extract with
`re.search(r'\bKEY["\']?\s*:\s*"([^"]*)"', html)`:

| Key | Use |
|---|---|
| `API_AUTH_CLIENT_ID` (20 chars) | OAuth client id |
| `API_AUTH_DOMAIN` | `connect.chronodrive.com` (ReachFive) |
| `DOMAIN` | `https://www.chronodrive.com` = OAuth `redirect_uri` |
| `CHR_API_CUSTOMERS_APIKEY` | `x-api-key` for `/v1/customers/me/**` (profile, **orders**, **carts list**) |
| `CHR_API_PRODUCTS_APIKEY` | `x-api-key` for `/v1/products**` |
| `CHR_API_CARTS_APIKEY` | `x-api-key` for `/v1/carts/{id}/**` (write items) |

Never hard-code these values: they are per-API keys of the web app and may rotate.

## Login (ReachFive, PKCE) — no captcha, no MFA observed

1. `POST https://connect.chronodrive.com/identity/v1/password/login` JSON
   `{client_id, email, password, scope: "openid profile email phone offline_access"}` → `200 {tkn}`
   (`mfaRequired: true` in the body would mean MFA → stop).
2. `GET https://connect.chronodrive.com/oauth/authorize?client_id&response_type=code&redirect_uri=<DOMAIN>&scope&tkn
   &code_challenge&code_challenge_method=S256&nonce&persistent=true` without following redirects → `303`,
   `Location: https://www.chronodrive.com/?code=…`.
3. `POST https://connect.chronodrive.com/oauth/token` JSON
   `{client_id, code, code_verifier, grant_type: "authorization_code", redirect_uri}` →
   `200 {access_token, expires_in: 7200, id_token, token_type}`. **No refresh token** even with `offline_access`.

Session: Bearer token valid **2 h**. A new login elsewhere did **not** end an open browser session.

## Common headers

`authorization: Bearer <access_token>`, `x-api-key: <per API>`, `x-device-type: WEB`, `accept: application/json`,
`content-type: application/json`; for catalog/cart calls also `x-chronodrive-site-id` and `x-chronodrive-site-mode`,
taken from `GET /v1/customers/me` → `lastVisitedSite.{id, mode}` (e.g. a store id and `DRIVE` or `HOME_DELIVERY`;
orders carry their own `mode`). Use what the account says (or the user's override); never change it.

## Endpoints used

| Call | Key | Notes |
|---|---|---|
| `GET /v1/customers/me` | customers | `lastVisitedSite`, `numberOfOrders` (counts all orders, but…) |
| `GET /v1/customers/me/orders?page=1&size=20` | customers | `content[]{id, status DELIVERED/CANCELED, createdAt, mode, site, amounts, itemNumber}`, `page.totalElements` — **the server only returns the last ~6 months** |
| `GET /v1/customers/me/orders/{id}` | customers | `items[]{productId, quantity, totalAmount, origin, recipeIds, isGift}` — **no labels** |
| `GET /v1/products?searchTerm=&page=1&size=N` | products + site headers | `content[]{id, labels{brandLabel, productLabel, unitQuantityLabel}, prices{defaultPrice, pricePerUnitMeasure}, stock (HIGH_STOCK…), remainingStock, maxCartQuantity, substitutionProducts[]{id}, eans[], isEligible}` |
| `GET /v1/products/{id}` | products + site headers | same product shape (labels for order lines; cache in the store) |
| `GET /v1/customers/me/carts?withCoupons=true` | customers + site headers | `content[0]{id (uuid), items[]{quantity, wishedQuantity, product{id…}, clientOrigin}, amounts.totalCartAmount, hasUnavailableProducts, isOrdered}`. `cart_get` stores an item's `product` when it carries `labels` (same shape as `/v1/products`: `labels`, `prices`, `images`), and otherwise falls back to the local products table (fixture `cart_items.json` is a sketch of that shape, not a capture) |
| `POST /v1/carts/{cartId}/items` | carts + site headers | body `{"content":[{"clientOrigin":"WEB|SEARCH","productId":"<id>","quantity":<DELTA>}],"optimizedMode":true}` → `content[]{productId, quantity, wishedQuantity, remainingStock, returnType: "SUCCESS"…}`. **`quantity` is a delta** (+1 adds one, −1 removes one). No slot needed. |

Alternatives for an unavailable product: `substitutionProducts` of the product (ids), then `GET /v1/products/{id}`.

## Never called

`/v1/checkout`, `/v1/slots`, `/deliveries/**`, `POST /v1/orders`, `/v1/orders/_launch-orders`, payment means,
promocodes, coupons, `PUT/PATCH /v1/customers/**`.

## Last verified

2026-12-12, by hand. Since then: see the weekly check (README, « Vérification hebdomadaire »).
