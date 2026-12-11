#!/usr/bin/env python
r"""
Règle « actif en retard de recalage » — PRÉ-INSCRITE le 2026-12-06, jugée sur
les paris à partir du lundi 2026-12-07 00:00 UTC.

    .venv313\Scripts\python.exe outils\recalage_retard.py           # paires éligibles maintenant, et le sens
    .venv313\Scripts\python.exe outils\recalage_retard.py --bilan   # paris de la règle depuis le 07/12, et leur issue

LE MÉCANISME. Le broker recale chaque actif OTC sur le vrai cours pendant une
fermeture d'environ 3 h (`payouts.is_open = 0`), à peu près une fois par
semaine. Plus la dernière fermeture est ancienne, plus la suivante est proche.
Risque d'une fermeture dans les 4 h, sur 183 actifs, avant puis après le 03/11 :
0 % à moins de 3 jours, 4-5 % à 5-9 jours, 10-16 % à 10-12 jours, 17,7 puis
17,4 % à 13,5-14 jours. Sur le forex, le saut va vers le cours BCE : un pari de
4 h dans ce sens gagne 100 % (178 cas) puis 99,5 % (187 cas) quand la fermeture
tombe dedans, et environ 50 % sinon. Attendu : 10 à 16 % de fermetures, donc
55 à 58 % de gains. Rejoué sur l'historique : 50,7 % (71 paris) avant le 03/11,
56,8 % (88) après, 16 gains sur 16 quand la fermeture tombe dedans.

⚠ LE PAYOUT DÉCIDE. Ajouté le 06/12, avant le premier pari jugé : sur ces
paris, le payout du flux à l'entrée est médian à 76 % (un quart sous 59 %).
Payé au payout réel, le rejeu rapporte -8,3 % puis +0,3 % de la mise par pari :
rien. Le payout n'annonce PAS la fermeture (même risque de fermeture à tout
payout), donc exiger le plafond ne coûte que du volume : environ un quart des
paris. Rejoué avec ce filtre : 33/55 (60,0 %) avant le 03/11, 37/66 (56,1 %)
après, 14 % de fermetures, 17 gains sur 17 avec fermeture. Attendu : ~56-58 %
à 92 %, soit +7 à +11 % de la mise par pari.
Ce filtre a été ajouté le 07/12 vers 02 h 15 UTC, après les deux premiers paris
de 00 h 00 (GBPJPY_otc PUT, NZDJPY_otc CALL) : tous deux au plafond, ils sont
pris par les deux versions de la règle et restent comptés.

LA RÈGLE, FIGÉE. La retoucher fait repartir le compteur à zéro.
  - une des 20 paires de `UNIVERS`, celles dont les recalages ont été vérifiés
    sur le cours BCE (73 sauts sur 74 à ~0,2 % du fix). CHFNOK_otc ou
    EURHUF_otc s'en écartent de +30 à +70 % : leur ancrage n'est pas établi ;
  - lundi ou mardi UTC, entrée à l'heure pile, actif ouvert ;
  - payout du flux au plafond (>= 84, soit 92 % appliqué) à l'entrée ;
  - dernière fermeture commencée il y a 10 à 14 jours, aucune depuis ;
  - |prix OTC / cours BCE - 1| >= 1 %, cours BCE = fix du jour ouvré connu à
    t - 14 h, croisé par l'euro ;
  - pari de 4 h vers le cours BCE : PUT si l'OTC est au-dessus, CALL sinon ;
  - au plus un pari toutes les 4 h par paire.

LE CRITÈRE, FIXÉ D'AVANCE. Jugement au 200e pari : réussite si 116 gagnés ou
plus (58 % ; p < 0,05 unilatéral contre le point mort de 52,08 % à 92 % de
payout). Contrôles du mécanisme : une fermeture tombe dans 5 à 25 % des paris,
et 95 % au moins de ceux-là sont gagnés. Si les recalages s'arrêtent (pause du
26/10 au 15/11), le premier contrôle le dira.

HORS DU CALCUL, à vérifier en démo : le règlement d'un ordre de 4 h dont
l'actif ferme en cours de route, et le payout réellement proposé à 4 h.

Lecture seule : toutes les bases `DATABASE_URL*` (l'historique est réparti
entre elles depuis la rotation) et le fichier public de la BCE.
"""

from __future__ import annotations

import argparse
import calendar
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from maxprofit.core.config import charger_env_local                # noqa: E402
# La règle vit dans le paquet, où la course la joue en démo : un seul texte.
from maxprofit.live.recalage import (                              # noqa: E402,F401
    AGE_MAX_J, AGE_MIN_J, DECLAREE_LE, DEVISES_BCE, ECART_MIN_PCT,
    ECHEANCE_SEC, JOURS_UTC, MARGE_SAUT_SEC, UNIVERS, URL_BCE, age_jours,
    cours_bce, eligible, est_dans_l_univers, etat_a, fermetures, lire_bce,
    payout_a, prix_a, sens)

DEBUT_JUGEMENT = calendar.timegm((2026, 12, 7, 0, 0, 0))
N_JUGEMENT, GAINS_REUSSITE = 200, 116



def paris(t0: int, t1: int, points, prix, fixes, payouts) -> list[dict]:
    """Les paris que la règle prend sur [t0, t1), avec leur issue quand
    l'échéance est passée et cotée."""
    sortie, dernier = [], {}
    ferm = {p: fermetures(points[p]) for p in points}
    couvert = {p: min(points[p]) for p in points if points[p]}
    cles = {p: sorted(payouts[p]) for p in payouts}
    for t in range((t0 + 3599) // 3600 * 3600, t1, 3600):
        if time.gmtime(t).tm_wday not in JOURS_UTC:
            continue
        for p in sorted(prix):
            if t - dernier.get(p, -ECHEANCE_SEC) < ECHEANCE_SEC:
                continue
            debut, ferme = etat_a(ferm.get(p, []), t)
            age = age_jours(debut, couvert.get(p), t)
            p0, vrai = prix_a(prix[p], t), cours_bce(fixes, p, t)
            ecart = 100 * (p0 / vrai - 1) if p0 and vrai else None
            pay = (payout_a(payouts[p], t, cles[p]) if p in payouts else None)
            if not eligible(t, age, ferme, ecart, pay):
                continue
            dernier[p] = t
            p1 = prix_a(prix[p], t + ECHEANCE_SEC)
            dans = any(t < a <= t + ECHEANCE_SEC - MARGE_SAUT_SEC
                       for a, _ in ferm.get(p, []))
            gagne = None
            if p1 is not None and p1 != p0:
                gagne = (p1 - p0) * (-1 if ecart > 0 else 1) > 0
            sortie.append(dict(t=t, paire=p, sens=sens(ecart), ecart=ecart,
                               age=age, payout=pay, fermeture=dans,
                               gagne=gagne))
    return sortie


# --- lectures --------------------------------------------------------------

def lire_bases(depuis_payouts: int, depuis_prix: int):
    """Relevés de payouts et bougies M1 des paires forex BCE, fusionnés sur
    toutes les bases `DATABASE_URL*`, en lecture seule."""
    from maxprofit.store import postgres
    urls = []
    for nom, url in sorted(os.environ.items()):
        if nom.startswith("DATABASE_URL") and url.strip() and url.strip() not in urls:
            urls.append(url.strip())
    points, payouts, prix, lues = (defaultdict(dict), defaultdict(dict),
                                   defaultdict(dict), 0)
    for url in urls:
        try:
            c = postgres.ouvrir(url)
            c.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        except Exception as erreur:                     # noqa: BLE001
            print(f"  une base ignorée : {erreur.__class__.__name__}")
            continue
        lues += 1
        for p, t, v, o in c.execute(
                "SELECT pair, ts_sec, payout_pct, is_open FROM payouts "
                "WHERE ts_sec >= ? AND length(pair) = 10",
                (depuis_payouts,)).fetchall():
            if est_dans_l_univers(p):
                points[p][int(t)] = bool(o)
                payouts[p][int(t)] = int(v)
        for p, t, cl in c.execute(
                "SELECT pair, ts_sec, close FROM candles WHERE tf_sec = 60 "
                "AND ts_sec >= ? AND length(pair) = 10", (depuis_prix,)).fetchall():
            if est_dans_l_univers(p):
                prix[p][int(t)] = float(cl)
        c.close()
    if not lues:
        raise SystemExit("Aucune base lisible : vérifiez les DATABASE_URL* du .env.")
    return points, payouts, prix


# --- sorties ---------------------------------------------------------------

def heure(t: int) -> str:
    return time.strftime("%a %d/%m %H:%M UTC", time.gmtime(t))


def maintenant(points, payouts, prix, fixes, t: int) -> None:
    print(f"Paires forex à 9 jours ou plus de leur dernière fermeture — {heure(t)}")
    lignes = []
    for p in sorted(prix):
        debut, ferme = etat_a(fermetures(points.get(p, {})), t)
        couvert = min(points[p]) if points.get(p) else None
        age = age_jours(debut, couvert, t)
        if age is None or age < 9:
            continue
        p0 = prix_a(prix[p], t - 900, tol=960)
        vrai = cours_bce(fixes, p, t)
        ecart = 100 * (p0 / vrai - 1) if p0 and vrai else None
        pay = payout_a(payouts[p], t) if payouts.get(p) else None
        ok = eligible(t, age, ferme, ecart, pay)
        fen = ("" if debut is None else
               f"fenêtre 10-14 j : {heure(debut + 10 * 86400)} → {heure(debut + 14 * 86400)}")
        lignes.append((age, f"  {'✅' if ok else '  '} {p:11} {age:5.1f} j  "
                            + (f"écart {ecart:+6.2f} % → {sens(ecart):4}  " if ecart is not None else "écart ?           ")
                            + (f"flux {pay:3} %  " if pay is not None else "flux ?  ")
                            + ("FERMÉE  " if ferme else "") + fen))
    for _, texte in sorted(lignes, reverse=True):
        print(texte)
    print("\n✅ = éligible maintenant : pari de 4 h dans le sens indiqué. La règle "
          "ne joue que le lundi et le mardi (UTC), payout du flux >= 84 ; l'écart "
          "et le payout se revérifient à l'entrée.")


def bilan(liste: list[dict]) -> None:
    soldes = [x for x in liste if x["gagne"] is not None]
    for x in liste:
        issue = "en cours" if x["gagne"] is None else ("gagné" if x["gagne"] else "perdu")
        print(f"  {heure(x['t'])}  {x['paire']:11} {x['sens']:4} écart {x['ecart']:+6.2f} %  "
              f"{x['age']:5.1f} j  flux {x['payout']:3} %  {'fermeture' if x['fermeture'] else '         '}  {issue}")
    n, g = len(soldes), sum(x["gagne"] for x in soldes)
    print(f"\nRègle pré-inscrite le {DECLAREE_LE}, paris depuis {heure(DEBUT_JUGEMENT)}")
    if not n:
        print("  aucun pari soldé pour l'instant.")
        return
    f = [x for x in soldes if x["fermeture"]]
    print(f"  {g}/{n} gagnés = {100 * g / n:.1f} %   (attendu ~56 %, point mort 52,08 %)")
    print(f"  fermeture dans la fenêtre : {len(f)}/{n} = {100 * len(f) / n:.1f} %  (attendu 5-25 %)"
          + (f" ; gagnés quand elle survient : {sum(x['gagne'] for x in f)}/{len(f)}" if f else ""))
    if n >= N_JUGEMENT:
        premiers = soldes[:N_JUGEMENT]
        g200 = sum(x["gagne"] for x in premiers)
        print(f"  JUGEMENT au {N_JUGEMENT}e pari : {g200} gagnés → "
              + ("RÉUSSITE" if g200 >= GAINS_REUSSITE else "ÉCHEC")
              + f" (seuil {GAINS_REUSSITE})")
    else:
        print(f"  jugement au {N_JUGEMENT}e pari : encore {N_JUGEMENT - n} à attendre.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bilan", action="store_true",
                    help="les paris de la règle depuis le 07/12 et leur issue")
    args = ap.parse_args()
    charger_env_local()
    t = int(time.time())
    depuis_prix = DEBUT_JUGEMENT if args.bilan else t - 3600
    depuis_payouts = min(depuis_prix, t) - int((AGE_MAX_J + 6) * 86400)
    fixes = lire_bce(depuis_payouts)
    points, payouts, prix = lire_bases(depuis_payouts, depuis_prix)
    if args.bilan:
        bilan(paris(DEBUT_JUGEMENT, t, points, prix, fixes, payouts))
    else:
        maintenant(points, payouts, prix, fixes, t)
    return 0


if __name__ == "__main__":
    sys.exit(main())
