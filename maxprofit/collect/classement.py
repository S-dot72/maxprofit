"""
Les N meilleures paires à collecter et trader, classées sur ce qui est MESURÉ.

La course n'entre que lorsque le broker paie son maximum : une paire qui y est
rarement ne rapporte presque rien, quelle que soit sa qualité. Le critère est
donc la part des relevés de payout au plafond, sur les derniers jours — la
table `payouts` couvre TOUTES les paires du catalogue, collectées ou non.

Seules les paires entre deux des huit grandes devises flottantes concourent.
Le reste a déjà coûté : une crypto n'a pas d'échéance de 900 s (BTCUSD_otc),
une devise arrimée ne bouge pas (AEDCNY_otc : zéro signal sur 416 bougies),
et une action ou une matière première n'est pas ce que la stratégie a vu.

Le classement PROPOSE (`/classement`), il n'impose rien : la liste collectée
est `PAIRES_FIXES`, collée une fois et stable. Appliqué à chaque démarrage, il
faisait entrer et sortir des paires à chaque déploiement, et leurs séries se
fragmentaient.
"""

from __future__ import annotations

from typing import Sequence

from maxprofit.core.payout import FLUX_POUR_LE_PLAFOND

DEVISES_FLOTTANTES = frozenset(
    ("EUR", "USD", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD"))
#: Relevés minimaux pour qu'une part au plafond veuille dire quelque chose.
RELEVES_MIN = 50
JOURS_DE_CLASSEMENT = 7


def est_une_paire_flottante(nom: str) -> bool:
    if not nom.endswith("_otc"):
        return False
    base = nom[:-len("_otc")]
    return (len(base) == 6 and base[:3] in DEVISES_FLOTTANTES
            and base[3:] in DEVISES_FLOTTANTES and base[:3] != base[3:])


def classer(conn, depuis_sec: int) -> list[tuple[str, float, int]]:
    """(paire, part des relevés au plafond, relevés), la meilleure d'abord."""
    lignes = conn.execute(
        "SELECT pair, COUNT(*), SUM(CASE WHEN is_open = 1 AND payout_pct >= ? "
        "THEN 1 ELSE 0 END) FROM payouts WHERE ts_sec >= ? GROUP BY pair",
        (FLUX_POUR_LE_PLAFOND, depuis_sec)).fetchall()
    classees = [(str(p), int(m or 0) / int(n), int(n)) for p, n, m in lignes
                if n and int(n) >= RELEVES_MIN and est_une_paire_flottante(str(p))]
    classees.sort(key=lambda x: (-x[1], x[0]))
    return classees


#: Recul pour trouver l'état en vigueur au début de la fenêtre : le dernier
#: relevé d'avant, s'il date de moins de deux jours.
RECUL_ETAT_INITIAL_SEC = 2 * 86400


def parts_du_temps(conn, paires: Sequence[str], depuis_sec: int,
                   fin_sec: int | None = None
                   ) -> list[tuple[str, float | None, float | None, float]]:
    """(paire, part du TEMPS au payout maximum, part du temps ouverte, heures
    connues), la mieux placée d'abord ; sans relevé, les parts valent None.

    ⚠ LES RELEVÉS SONT DES POINTS DE CHANGEMENT (`insert_payouts` n'écrit que
    ce qui change) : compter les relevés au plafond, comme `classer`, ne mesure
    pas le temps. Ici, chaque état vaut jusqu'au relevé suivant ; celui en
    vigueur au début de la fenêtre est le dernier relevé d'avant. La fenêtre
    s'arrête au DERNIER relevé de la table : une collecte arrêtée ne prolonge
    pas le dernier état jusqu'à maintenant."""
    paires = list(dict.fromkeys(paires))
    if not paires:
        return []
    if fin_sec is None:
        ligne = conn.execute("SELECT MAX(ts_sec) FROM payouts").fetchone()
        fin_sec = int(ligne[0]) if ligne and ligne[0] is not None else 0
    marques = ",".join("?" * len(paires))
    lignes = conn.execute(
        f"SELECT pair, ts_sec, payout_pct, is_open FROM payouts "
        f"WHERE ts_sec >= ? AND ts_sec <= ? AND pair IN ({marques}) "
        f"ORDER BY pair, ts_sec",
        (depuis_sec - RECUL_ETAT_INITIAL_SEC, fin_sec, *paires)).fetchall()
    par_paire: dict[str, list[tuple[int, int, int]]] = {}
    for pair, ts, pct, ouvert in lignes:
        par_paire.setdefault(str(pair), []).append(
            (int(ts), int(pct), int(ouvert)))
    sortie = []
    for paire in paires:
        etats = par_paire.get(paire, [])
        avant = [e for e in etats if e[0] < depuis_sec]
        dedans = [e for e in etats if e[0] >= depuis_sec]
        etats = ([(depuis_sec,) + avant[-1][1:]] if avant else []) + dedans
        au_max = ouverte = connu = 0
        for k, (debut, pct, ouvert) in enumerate(etats):
            fin = etats[k + 1][0] if k + 1 < len(etats) else fin_sec
            duree = max(0, fin - debut)
            connu += duree
            if ouvert:
                ouverte += duree
                if pct >= FLUX_POUR_LE_PLAFOND:
                    au_max += duree
        sortie.append((paire, au_max / connu if connu else None,
                       ouverte / connu if connu else None, connu / 3600))
    sortie.sort(key=lambda x: (x[1] is None, -(x[1] or 0), x[0]))
    return sortie


def completer(tete: Sequence[str], classement: Sequence[tuple[str, float, int]],
              total: int) -> tuple[str, ...]:
    """La tête, puis les mieux classées, jusqu'à `total` paires."""
    sortie = list(dict.fromkeys(tete))
    for pair, part, _ in classement:
        if len(sortie) >= total:
            break
        if pair not in sortie and part > 0:
            sortie.append(pair)
    return tuple(sortie[:max(total, len(tete))])
