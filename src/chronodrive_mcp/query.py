"""Read-only SQL over the local history, for agents exploring their purchases.

The database is opened read-only by SQLite (mode=ro); an authorizer allows only reading (SELECT, functions,
recursive CTEs) and refuses writes, ATTACH, PRAGMA and schema changes; one statement per call; results are capped in
rows and in time. Views (French names): commandes, lignes, produits, retours — see SCHEMA_HELP.
"""
import sqlite3
import time
from pathlib import Path

SCHEMA_HELP = """\
Views (dates are YYYY-MM-DD; statut is DELIVERED or CANCELED — usually filter statut = 'DELIVERED'):
- lignes(commande, date, statut, product_id, marque, libelle, format, quantite, prix_unitaire, montant)
  one row per product per order; prix_unitaire = price paid per unit (promotions included)
- commandes(commande, date, statut, mode, montant, nb_articles, nb_unites)
- produits(product_id, marque, libelle, format, prix_actuel, stock, vu_le)   last known catalog data
- retours(date, product_id, type, valeur)   the user's answers: still_have, quantity, never, alt_ok
Examples:
  SELECT marque, libelle, count(*) AS fois, sum(quantite) AS unites FROM lignes WHERE statut = 'DELIVERED'
    GROUP BY product_id ORDER BY fois DESC LIMIT 10
  SELECT date, marque, libelle, format, prix_unitaire FROM lignes
    WHERE statut = 'DELIVERED' AND libelle LIKE '%farfalle%' ORDER BY date
  SELECT substr(date, 1, 7) AS mois, round(sum(montant), 2) FROM commandes WHERE statut = 'DELIVERED' GROUP BY mois
"""

_ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
            getattr(sqlite3, "SQLITE_RECURSIVE", 33)}


class QueryError(Exception):
    """Refused or failed query; the message is meant for the agent (French)."""


def _authorizer(action, *_):
    return sqlite3.SQLITE_OK if action in _ALLOWED else sqlite3.SQLITE_DENY


def run_query(db_path: Path, sql: str, max_rows: int = 200, timeout_s: float = 5.0) -> dict:
    if not Path(db_path).is_file():
        raise QueryError("Pas encore d'historique : lancez d'abord sync_history.")
    if not isinstance(sql, str) or not sql.strip() or len(sql) > 4000:
        raise QueryError("Requête SQL vide ou trop longue (4000 caractères au plus).")
    db = sqlite3.connect(f"file:{Path(db_path).resolve()}?mode=ro", uri=True)
    deadline = time.monotonic() + timeout_s
    try:
        db.set_authorizer(_authorizer)
        db.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        try:
            cursor = db.execute(sql)
            rows = cursor.fetchmany(max_rows + 1)
        except sqlite3.OperationalError as e:
            if "interrupted" in str(e):
                raise QueryError(f"Requête trop longue (plus de {timeout_s:g} s) : simplifiez-la.") from e
            raise QueryError(f"Requête refusée ou invalide : {e}. Lecture seule ; vues : commandes, lignes, "
                             "produits, retours.") from e
        except (sqlite3.DatabaseError, sqlite3.ProgrammingError, sqlite3.Warning) as e:
            raise QueryError(f"Requête refusée ou invalide : {e}.") from e
        columns = [d[0] for d in cursor.description or []]
        return {"columns": columns, "rows": [list(r) for r in rows[:max_rows]], "truncated": len(rows) > max_rows}
    finally:
        db.close()
