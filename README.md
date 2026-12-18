# chronodrive-mcp

> **Projet non officiel, sans lien avec Chronodrive.** Il utilise l'API interne du site chronodrive.com, comme le
> fait votre navigateur, avec **votre** compte. Chronodrive peut la modifier à tout moment : une vérification
> automatique tourne chaque semaine et ouvre une issue si quelque chose a changé.

Un serveur [MCP](https://modelcontextprotocol.io) qui permet à un agent IA (Claude Desktop, Claude Code, ou tout
client MCP) de **préparer votre panier Chronodrive** :

- il apprend vos **habitudes** à partir de vos commandes passées (ce que vous prenez à chaque fois, à quel rythme,
  en quelle quantité) et **garde l'historique** au-delà des ~6 mois que conserve le site ;
- il transforme une **recette** en produits du catalogue de votre magasin ;
- il remplit votre **vrai panier**, et c'est **vous** qui vérifiez et validez la commande sur le site.

## Ce qu'il ne fera jamais

**Commander, choisir un créneau, payer, utiliser un bon ou un code promo.** Ces appels ne sont pas seulement absents :
le client refuse tout ce qui n'est pas dans une liste fermée (profil, commandes, produits, lecture du panier,
quantités), avant même d'atteindre le réseau, et un test le vérifie (`tests/test_allowlist.py`).

Et pour votre panier :

- les quantités demandées sont des **totaux visés**, jamais des ajouts : rien n'est doublé ;
- quand il remplit le panier (réassort, recettes), l'agent ne **baisse ni ne retire jamais** une ligne que vous avez
  mise ; une ligne qu'il a ajoutée et que vous modifiez devient la vôtre ;
- **vous pouvez gérer tout le panier depuis la conversation** : « enlève les pâtes », « mets un seul lait »… L'agent
  fixe alors la quantité exacte (0 retire la ligne), y compris sur vos propres lignes, mais **seulement sur votre
  demande explicite** (`update_cart_lines`) ;
- son dernier changement peut être **annulé** (`undo_last_cart_change`).

Il ne contourne aucune protection (pas de captcha, pas de navigateur automatisé) et respecte un rythme humain :
**un appel par seconde au plus**, uniquement quand vous le lui demandez.

## Installation

Python 3.11 ou plus récent.

```bash
uv tool install git+https://github.com/Flex97115/chronodrive-mcp
# ou : pipx install git+https://github.com/Flex97115/chronodrive-mcp
```

Configuration de Claude Desktop (`claude_desktop_config.json`) :

```json
{
  "mcpServers": {
    "chronodrive": {
      "command": "chronodrive-mcp",
      "env": {
        "CHRONODRIVE_EMAIL": "vous@exemple.fr",
        "CHRONODRIVE_PASSWORD_CMD": "op read op://Personnel/Chronodrive/password"
      }
    }
  }
}
```

Claude Code : `claude mcp add chronodrive -e CHRONODRIVE_EMAIL=vous@exemple.fr -e CHRONODRIVE_PASSWORD_CMD="…" -- chronodrive-mcp`

| Variable | Rôle |
|---|---|
| `CHRONODRIVE_EMAIL` | e-mail du compte |
| `CHRONODRIVE_PASSWORD_CMD` | **recommandé** : une commande qui affiche le mot de passe (`op read …`, `security find-generic-password -s chronodrive -w`, `pass chronodrive`) |
| `CHRONODRIVE_PASSWORD` | à défaut, le mot de passe en clair (déconseillé) |
| `CHRONODRIVE_SITE_ID`, `CHRONODRIVE_SITE_MODE` | facultatif, pour un usage sans conversation (vérification automatique…) : magasin et mode (`DRIVE`, `HOME_DELIVERY`). Sinon, c'est l'agent qui vous fait choisir votre magasin (`list_stores`, `set_store`) et le retient. Par défaut, le dernier magasin enregistré sur le compte, qui peut être en retard sur votre choix sur le site : l'agent vous le fait confirmer |
| `CHRONODRIVE_STATE_DIR` | historique et session (par défaut `~/.local/state/chronodrive-mcp`, droits 0700) |

Rien n'est envoyé ailleurs que sur chronodrive.com. Votre historique reste sur votre machine (SQLite). Gardez à
l'esprit que l'agent que vous utilisez lit vos achats pour vous aider (chez Anthropic pour Claude, par exemple).

## Outils

| Outil | Effet |
|---|---|
| `get_store`, `list_stores`, `set_store` | votre magasin et votre mode (Drive, Livraison) : l'agent le confirme avec vous, cherche les magasins près d'une ville et **retient votre choix** — vous n'avez jamais besoin d'un identifiant |
| `sync_history` | récupère les nouvelles commandes et renvoie vos habitudes : `socle` (presque toujours), `rythme_long` (toutes les quelques commandes), quantité habituelle, quantité ambiguë, probablement épuisé, disponibilité ; complète au passage les photos manquantes (60 fiches produit au plus par synchronisation) |
| `search_products` | recherche dans le catalogue de votre magasin |
| `product_alternatives` | remplaçants proposés par Chronodrive pour un produit en rupture |
| `get_cart` | lignes du panier, qui les a mises (`user` / `agent`), ajouts anciens de l'agent ; pour chaque ligne marque, libellé, format, photo (`image`), prix unitaire (`price`) et total de la ligne (`line_total`), et le **total** du panier (celui de Chronodrive, promotions comprises ; sinon la somme quand toutes les lignes ont un prix). Les produits décrits par le panier sont enregistrés dans la base locale (même jamais commandés) ; un produit inconnu ou mal décrit garde `price`, `line_total` et `image` à `null`, sans erreur, et un produit partiel n’efface jamais ce qui est déjà connu |
| `set_cart_quantities` | amène des produits à un **total** visé (jamais à la baisse) : pour remplir le panier |
| `update_cart_lines` | **quantité exacte** demandée par vous : baisser, augmenter, ou 0 pour retirer, sur n'importe quelle ligne |
| `undo_last_cart_change` | annule le dernier changement de l'agent |
| `record_feedback` | retient vos réponses (« j'en ai encore », « prends-en 3 », « plus jamais ») |
| `query_history` | **SQL en lecture seule** sur votre historique local : vues `lignes` (avec le prix unitaire payé), `commandes`, `produits`, `retours` |
| `product_details` | fiches produit en direct (1 à 5) : ingrédients, allergènes, origine, prix au kilo, prix le plus bas récent |

### Pièces et vue des habitudes (usage programmatique)

Trois opérations de `Service` (pas des outils MCP) servent une application qui range vos habitudes par pièce :

- `set_room(product_id, room)` range un produit **avec historique d'achat** dans une pièce : `placard`, `frigo`,
  `congelateur`, `salle_de_bain`, `menage` ou `autre` (sinon `InvalidRequest`). Le rangement suit le produit même si
  Chronodrive change son identifiant ; il est publié avec la base (table `rooms`).
- `feedback_remove(product_id, kind)` annule le **dernier** retour de ce type pour ce produit (par exemple pour
  réafficher un produit écarté) et renvoie `{"removed": bool, "message"}`.
- `habits_view()` renvoie `{"items": [...], "rooms": [{"id", "label"}]}` : les habitudes `socle` et `rythme_long`
  (jamais les achats ponctuels ni les produits écartés), triées par pièce puis par **score d'épuisement** décroissant,
  à partir de la base locale (aucun appel à Chronodrive). Chaque ligne donne `product_id`, `brand`, `label`, `pack`,
  `image`, `room` (ou `null`), `score`, `usual_quantity`, `quantity_ambiguous`, `status` et `available`.
  Le score vaut jours depuis le dernier achat / intervalle médian entre achats : 0,5 à mi-parcours, 1 quand on rachète
  d'habitude, 0 sans intervalle connu ou après « j'en ai encore ».
- Les changements faits par l'utilisateur dans une telle application passent par `cart_update(items, batch=...)` avec
  un lot dont le nom commence par `ui-` : ces lignes restent **les siennes** (`owner` = `user`, jamais signalées comme
  ajouts anciens de l'agent) et `cart_undo` / `undo_last_cart_change` ne les annule jamais (il annule le dernier lot
  de l'agent). Un agent ne doit donc pas nommer ses propres lots `ui-…`.

Le serveur donne à l'agent des consignes : demander avant d'ajouter les produits de base d'une recette (sel, huile,
épices…), demander quand une quantité est ambiguë, proposer une alternative plutôt que l'ajouter en douce, et
rappeler que c'est vous qui commandez.

Exemples :

- « Prépare les courses de la semaine et ajoute de quoi faire ce curry pour 4 : *lien* » ;
- « Quel produit j'achète le plus ? », « Comment a évolué le prix de mes pâtes ? », « Combien je dépense par mois ? »
  (l'agent écrit une requête `query_history`) ;
- « Trouve-moi une bonne sauce d'huître » (plusieurs recherches, puis `product_details` et une comparaison argumentée).

`query_history` ouvre la base **en lecture seule** (SQLite `mode=ro`) et un filtre refuse toute écriture, `ATTACH` et
`PRAGMA` ; une requête par appel, 200 lignes et 5 secondes au plus.

## Vérification hebdomadaire

Chaque lundi, une machine à **connexion résidentielle** se connecte avec un **compte de test dédié** (panier vide,
aucune commande), vérifie que la configuration du site, la connexion, l'historique, la recherche et le panier
répondent toujours avec les champs attendus, puis ajoute et retire un produit. En cas d'échec, l'issue
`site-change` est ouverte (ou complétée) avec l'étape et les champs qui ont changé ; elle est fermée quand tout
repasse au vert. Elle ne tourne pas sur GitHub Actions : Chronodrive refuse les adresses de datacenter (HTTP 403),
et un accès bloqué n'est jamais signalé comme un changement du site.

```bash
chronodrive-mcp check                                   # lecture seule
chronodrive-mcp check --roundtrip "eau minérale" \
    --github-issue Flex97115/chronodrive-mcp            # compte de test au panier vide ; jeton dans GITHUB_TOKEN
```

`--roundtrip` refuse de tourner si le panier n'est pas vide. Pour `--github-issue`, un jeton *fine-grained* limité
au dépôt, avec la seule permission « Issues : lecture et écriture », suffit.

## Développement

```bash
uv run --python 3.11 --with-editable . --with pytest --with ruff pytest -q
uv run --with ruff ruff check .
```

Les tests n'appellent jamais Chronodrive : ils utilisent un faux serveur et des données **inventées**. Les notes sur
l'API sont dans [`docs/api-notes.md`](docs/api-notes.md).

## English summary

Unofficial MCP server (not affiliated with Chronodrive) that lets an AI agent prepare a Chronodrive grocery cart
from your purchase habits and recipes. It **cannot order, book a slot or pay** (closed allow-list, tested); it uses
target quantities when filling the cart (never lowering your own lines), exact quantities or removals only when you
ask, and keeps your history locally. MIT licensed.
