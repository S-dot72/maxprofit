"""
Imiter les traders des vidéos (recherche isolée) : le gel, les extrêmes et
la médiane glissants contre un calcul direct, les signaux contre une
relecture brute du protocole, des signaux faits à la main, les issues aux
ticks contre un recalcul brut, les séances et les séries, les cases et les
verdicts, l'isolation du module, une passe de bout en bout en lecture
seule, l'essai sans taux, et la commande.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import math
import random
import shutil
import statistics
from bisect import bisect_right
from collections import Counter
from pathlib import Path

import pytest

from maxprofit.apprentissage import etude_micro as em
from maxprofit.core.types import Tick
from maxprofit.live import engulfing as en
from maxprofit.live import imitation as im
from maxprofit.live import motifs as mf
from maxprofit.live import niveaux as nv
from maxprofit.store.db import open_read_only, open_read_write
from tests.test_engulfing import FIN_DONNEES, Espion, _base, _chemins

RACINE = Path(__file__).resolve().parents[1]
T0 = (im.DEBUT + 10 * 86400) // 86400 * 86400
X, V = im.EXPLORATION, im.VALIDATION


@pytest.fixture(autouse=True)
def _sans_postgres(monkeypatch):
    for nom in ("DATABASE_URL", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"):
        monkeypatch.delenv(nom, raising=False)


def test_le_gel_tient():
    doc = json.loads((RACINE / "docs" / "preinscription_imitation.json")
                     .read_text(encoding="utf-8"))
    assert doc == im.PARAMETRES
    assert em.empreinte(im.PARAMETRES) == im.EMPREINTE
    autre = json.loads(json.dumps(im.PARAMETRES))
    autre["fenetres_bougies"] = [15, 30]
    with pytest.raises(ValueError):
        em.exiger_le_gel(autre, im.EMPREINTE)
    assert im.FENETRES == (15, 30, 60) and len(im.CASES) == 15
    assert im.REGLES == ("repli", "rejet", "cassure", "retest", "combinee")
    assert (im.DELAI_ENTREE_MS, im.DELAI_SORTIE_MS, im.FRAICHEUR_MS) == (
        2000, 60_000, 10_000)
    assert (im.N_MEDIANE, im.N_CONTINU, im.RECUL_RETEST) == (50, 120, 5)
    assert (im.N_EXPLO_MIN, im.N_VALID_MIN) == (300, 100)
    assert im.DEBUT == mf.DEBUT and im.FIN_EXPLORATION == mf.FIN_EXPLORATION
    assert [(t, s) for t, s, _ in im.SEANCES] == [(5, 4), (8, 7)]
    assert im.SEANCES[0][2] == 6 / 32 and im.SEANCES[1][2] == 9 / 256


def test_les_extremes_et_la_mediane_contre_un_calcul_direct():
    alea = random.Random(3)
    hauts = [alea.choice((1.0, 1.1, 1.2, 1.3)) for _ in range(400)]
    bas = [x - alea.choice((0.1, 0.2)) for x in hauts]
    for n in (5, 15):
        x = im.Extremes()
        for i in range(len(hauts)):
            x.ajouter(i, hauts[i], bas[i])
            x.oublier_avant(i - n + 1)
            fen = range(max(0, i - n + 1), i + 1)
            haut = max(hauts[k] for k in fen)
            b = min(bas[k] for k in fen)
            assert x.hauts[0] == (max(k for k in fen if hauts[k] == haut),
                                  haut), (n, i)
            assert x.bas[0] == (max(k for k in fen if bas[k] == b), b)
    med = im.Mediane(50)
    suite = []
    for k in range(300):
        v = round(alea.random(), 2)
        med.ajouter(v)
        suite.append(v)
        assert med.valeur() == statistics.median(suite[-50:])
    med.vider()
    assert len(med) == 0


# --------------------------------------------------------------------------- #
# Les signaux contre une relecture brute du protocole
# --------------------------------------------------------------------------- #

def _bougies(n, graine=7, trous=(400, 401, 402, 1300), depart=T0):
    alea = random.Random(graine)
    prix, sortie, t = 1.1, [], depart
    for k in range(n):
        if k in trous:
            t += 60
            continue
        o = prix
        c = round(o + alea.choice((-3, -2, -1, 0, 1, 2, 3)) * 1e-4, 4)
        h = round(max(o, c) + alea.choice((0, 1, 2)) * 1e-4, 4)
        l = round(min(o, c) - alea.choice((0, 1, 2)) * 1e-4, 4)
        sortie.append(en.Bougie(t, o, h, l, c))
        prix = c
        t += 60
    return sortie


def _brut(bougies):
    """Le protocole relu à la lettre, par tranches de listes."""
    s = nv.SerieU(bougies)
    ts, o, h, l, c = s.ts, s.o, s.h, s.l, s.c
    sortie = {}

    def suite(i, n):                       # les n bougies finissant en i
        return i - n + 1 >= 0 and all(ts[k] == ts[k - 1] + 60
                                      for k in range(i - n + 2, i + 1))

    def cassure(j, n):
        if not suite(j, n + 1):
            return None
        hp, bp = max(h[j - n:j]), min(l[j - n:j])
        return (1, hp) if c[j] > hp else ((-1, bp) if c[j] < bp else None)

    for i in range(len(bougies)):
        if not suite(i, 120):
            continue
        e = statistics.median([h[k] - l[k] for k in range(i - 50, i)])
        for n in im.FENETRES:
            fen = range(i - n + 1, i + 1)
            haut, bas = max(h[k] for k in fen), min(l[k] for k in fen)
            th = max(k for k in fen if h[k] == haut)
            tb = max(k for k in fen if l[k] == bas)
            hp, bp = max(h[i - n:i]), min(l[i - n:i])
            sens = {}
            milieu = (haut + bas) / 2
            if th < tb and c[i] > o[i] and c[i] < milieu:
                sens["repli"] = -1
            if tb < th and c[i] < o[i] and c[i] > milieu:
                sens["repli"] = 1
            haut_t = h[i] >= hp and c[i] <= hp
            bas_t = l[i] <= bp and c[i] >= bp
            if haut_t != bas_t:
                sens["rejet"] = -1 if haut_t else 1
            if c[i] > hp:
                sens["cassure"] = 1
            if c[i] < bp:
                sens["cassure"] = -1
            for j in range(i - 1, i - 6, -1):
                cas = cassure(j, n)
                if cas is not None:
                    if abs(c[i] - cas[1]) <= e / 2:
                        sens["retest"] = cas[0]
                    break
            if len(set(sens.values())) == 1:
                sens["combinee"] = next(iter(sens.values()))
            for regle, d in sens.items():
                sortie[(i, im.case_de(regle, n))] = d
    return sortie


def _rapide(bougies):
    return {(i, case): d
            for i, liste in im.signaux(nv.SerieU(bougies))
            for case, d in liste}


def test_les_signaux_contre_une_relecture_brute():
    bougies = _bougies(2200)
    rapide = _rapide(bougies)
    assert rapide == _brut(bougies)
    vus = Counter(im.CASES[case][0] for (_, case) in rapide)
    assert set(vus) == set(im.REGLES), vus
    assert min(vus.values()) > 20
    # Une cassure plus ancienne que i − 5 ne donne pas de retest, même si
    # la bougie i revient sur son niveau.
    assert any(d != rapide.get((i, im.case_de("cassure", 15)))
               for (i, case), d in rapide.items()
               if case == im.case_de("retest", 15))


def test_aucun_signal_ne_lit_le_futur():
    bougies = _bougies(900, graine=11, trous=())
    avant = _rapide(bougies)
    for coupe in (300, 500, 777):
        tronque = _rapide(bougies[:coupe + 1])
        assert {k: d for k, d in avant.items() if k[0] <= coupe} == tronque


def _serie(cloture_par_minute):
    """Des bougies d'un point d'étendue autour de chaque clôture donnée."""
    sortie, prec = [], cloture_par_minute[0]
    for k, c in enumerate(cloture_par_minute):
        o = prec
        sortie.append(en.Bougie(T0 + 60 * k, o, max(o, c) + 1e-5,
                                min(o, c) - 1e-5, c))
        prec = c
    return sortie


def _cases_a(signaux, i):
    return {im.CASES[case]: d for (j, case), d in signaux.items() if j == i}


def test_des_signaux_faits_a_la_main():
    # 150 bougies plates, puis une baisse, un rebond vert sous le milieu :
    # repli à la vente sur toutes les fenêtres.
    plat = [1.1000] * 150
    baisse = [1.1000 - 0.0005 * k for k in range(1, 11)]
    rebond = baisse + [baisse[-1] + 0.0002]
    s = _rapide(_serie(plat + rebond))
    i = len(plat) + len(rebond) - 1
    vus = _cases_a(s, i)
    assert vus[("repli", 15)] == -1 and vus[("repli", 60)] == -1
    assert ("cassure", 15) not in vus
    # Une grande bougie porte le plus haut ET le plus bas de la fenêtre :
    # aucune tendance, donc aucun repli, même sur une bougie verte sous le
    # milieu.
    b = _serie(plat)
    b.append(en.Bougie(b[-1].ts_sec + 60, 1.1, 1.11, 1.09, 1.0995))
    b.append(en.Bougie(b[-1].ts_sec + 60, 1.0995, 1.09981, 1.09949, 1.0998))
    vus = _cases_a(_rapide(b), len(b) - 1)
    assert ("repli", 15) not in vus and ("repli", 30) not in vus
    # Une clôture au-dessus du plus haut des 15 bougies d'avant : cassure à
    # l'achat ; puis le retour sur le niveau cassé : retest à l'achat.
    montee = plat + [1.1008]
    s = _rapide(_serie(montee))
    assert _cases_a(s, len(plat))[("cassure", 15)] == 1
    # Le niveau cassé est le plus haut d'avant (1,10001) ; l'étendue médiane
    # des bougies plates est de 0,2 pip : la tolérance est de 0,1 pip.
    s = _rapide(_serie(montee + [1.10003]))
    assert ("retest", 15) not in _cases_a(s, len(plat) + 1)
    s = _rapide(_serie(montee + [1.10001]))
    assert _cases_a(s, len(plat) + 1)[("retest", 15)] == 1
    # Une mèche au-dessus du plus haut et une clôture en dessous : rejet.
    # Les bougies plates vont de 1,09999 à 1,10001.
    b = _serie(plat)
    b.append(en.Bougie(b[-1].ts_sec + 60, 1.1, 1.1009, 1.1, 1.1))
    vus = _cases_a(_rapide(b), len(b) - 1)
    assert vus[("rejet", 15)] == -1 and ("cassure", 15) not in vus
    # Une bougie qui touche les deux niveaux : aucun rejet.
    b[-1] = en.Bougie(b[-1].ts_sec, 1.1, 1.1009, 1.0991, 1.1)
    assert ("rejet", 15) not in _cases_a(_rapide(b), len(b) - 1)
    # Une clôture sous le plus bas : une cassure, pas un rejet.
    b[-1] = en.Bougie(b[-1].ts_sec, 1.1, 1.1, 1.0991, 1.0995)
    vus = _cases_a(_rapide(b), len(b) - 1)
    assert vus[("cassure", 15)] == -1 and ("rejet", 15) not in vus


# --------------------------------------------------------------------------- #
# Les issues aux ticks contre un recalcul brut
# --------------------------------------------------------------------------- #

def _ticks_et_bougies(jours=2, graine=5):
    """Des bougies à chaque minute, et des ticks aux secondes 0, 1, 4, 9,
    16, 25, 36, 49. Une minute sur 37 finit à + 52 s et la suivante ne
    commence qu'à + 4 s : une entrée à + 2 s y trouve un tick vieux de 10 s
    tout juste, encore frais ; une sur 43 finit à + 50 s avant une minute
    qui commence à + 4 s : une sortie à + 0 s y trouve elle aussi un tick
    de 10 s tout juste. Une minute sur 41 ne commence qu'à + 50 s :
    périmé. Une minute sur 53 n'a pas de chemin de ticks, mais garde sa
    bougie. Des pas de 0, 1 ou 2 points font des égalités."""
    alea = random.Random(graine)
    prix, ticks, bougies, sans = 1.1, [], [], set()
    for k in range(jours * 1440):
        m = T0 + 60 * k
        if k % 53 == 20:
            sans.add(m)
        secondes = ((0, 16, 52) if k % 37 == 10 else
                    (4, 9, 30) if k % 37 == 11 else
                    (0, 20, 50) if k % 43 == 7 else
                    (4, 30) if k % 43 == 8 else
                    (50, 55) if k % 41 == 5 else
                    (0, 1, 4, 9, 16, 25, 36, 49))
        px = []
        for s in secondes:
            prix = round(prix + alea.choice((-2, -1, 0, 0, 1, 2)) * 1e-5, 5)
            if m not in sans:
                ticks.append(Tick("EURUSD_otc", (m + s) * 1000, prix))
            px.append(prix)
        bougies.append(en.Bougie(m, px[0], max(px), min(px), px[-1]))
    return ticks, bougies, sans


PAYOUTS = [(T0 - 100, 92.0), (T0 + 5 * 3600 + 1, 80.0),
           (T0 + 7 * 3600 + 1, 90.0), (T0 + 30 * 3600 + 1, 84.0),
           (T0 + 31 * 3600 + 1, 83.0), (T0 + 32 * 3600 + 1, 92.0)]


def _payout(t):
    k = bisect_right([c for c, _ in PAYOUTS], t) - 1
    return PAYOUTS[k][1] if k >= 0 else None


def test_les_issues_aux_ticks_contre_un_recalcul_brut():
    ticks, bougies, sans = _ticks_et_bougies()
    # La fin des données une demi-heure avant la dernière bougie : des
    # sorties la dépassent.
    separation, fin = T0 + 86400, T0 + 2 * 86400 - 1800
    cumuls = im.Cumuls(["EURUSD_otc"], T0, T0 + 2 * 86400)
    s = nv.SerieU(bougies)
    n = im.passer_la_paire("EURUSD_otc", s,
                           en.Ticks(_chemins(ticks, sans=sans)), _payout,
                           separation, fin, cumuls, lambda: None)
    par_minute: dict[int, list] = {}
    for t in ticks:
        par_minute.setdefault(t.ts_ms // 60000 * 60, []).append(t)

    def prix(instant_ms):
        m = instant_ms // 60000 * 60
        for minute in (m, m - 60):
            if minute not in par_minute:
                return None
            avant = [t for t in par_minute[minute] if t.ts_ms <= instant_ms]
            if avant:
                t = avant[-1]
                return t.price if instant_ms - t.ts_ms <= 10_000 else None
        return None

    comptes, statuts = Counter(), Counter()
    for i, declenchees in im.signaux(s):
        d = s.ts[i] + 60
        per = X if d + 2 < separation else V
        pct = _payout(d + 2)
        if pct is None or pct < 84:
            statut = "non jouable"
        elif d + 60 > fin:
            statut = "fin des données"
        elif any(m not in par_minute
                 for m in range((d + 2) // 60 * 60, (d + 60) // 60 * 60 + 1,
                                60)):
            statut = "minutes manquantes"
        elif prix((d + 2) * 1000) is None:
            statut = "pas de tick frais à l'entrée"
        elif prix((d + 60) * 1000) is None:
            statut = "pas de tick frais à la sortie"
        else:
            statut = "jugée"
        for case, sens in declenchees:
            statuts[(per, case, statut)] += 1
            if statut != "jugée":
                continue
            mvt = prix((d + 60) * 1000) - prix((d + 2) * 1000)
            issue = 0 if mvt == 0 else (1 if mvt > 0 else -1)
            code = 0 if issue == sens else (1 if issue == -sens else 2)
            comptes[(case, per, (d + 2) // 86400 - T0 // 86400, code)] += 1
    assert dict(cumuls.statuts) == dict(statuts)
    assert {(case, per, b, code): v
            for (case, per), par_bloc in cumuls.comptes.items()
            for b, x in par_bloc.items() for code, v in enumerate(x)
            if v} == dict(comptes)
    assert n == sum(comptes.values()) == cumuls.n_decisions
    assert {st for (_, _, st) in statuts} == set(im.STATUTS)


def test_la_periode_et_le_bloc_sont_ceux_de_l_entree():
    """La bougie de 23 h 59 casse le plus haut : la décision tombe à minuit,
    l'entrée à 0 h 00 min 02 s le lendemain, en validation."""
    minuit = T0 + 86400
    debut = minuit - 130 * 60
    bougies = [en.Bougie(debut + 60 * k, 1.1, 1.10001, 1.09999, 1.1)
               for k in range(129)]
    bougies.append(en.Bougie(minuit - 60, 1.1, 1.101, 1.1, 1.1008))
    ticks = [Tick("EURUSD_otc", t * 1000, 1.1 if t < minuit + 30 else 1.101)
             for t in range(debut, minuit + 180)]
    cumuls = im.Cumuls(["EURUSD_otc"], T0, T0 + 2 * 86400)
    n = im.passer_la_paire("EURUSD_otc", nv.SerieU(bougies),
                           en.Ticks(_chemins(ticks)), lambda t: 92.0, minuit,
                           T0 + 2 * 86400, cumuls, lambda: None)
    vus = {(im.CASES[k], per, b): x for (k, per), d in cumuls.comptes.items()
           for b, x in d.items()}
    assert n == 6 and vus == {
        ((r, f), V, 1): [1, 0, 0] for r in ("cassure", "combinee")
        for f in im.FENETRES}


def test_la_paire_se_lit_dans_les_bornes_de_l_etude():
    lus = []

    class Resultat:
        def __init__(self, lignes):
            self.lignes = lignes

        def fetchall(self):
            return self.lignes

        def fetchone(self):
            return None

    class Base:
        def execute(self, sql, args):
            table = next(t for t in ("candles", "tick_paths", "payouts")
                         if t in sql)
            lus.append((table, args))
            return Resultat([])

    base = Base()
    debut, fin = T0, T0 + 2 * 86400
    s, payout_a, ticks = im._lire_paire("EURUSD_otc", debut, fin,
                                        lambda *_: base, base, Counter(),
                                        lambda: None)
    assert len(s) == 0 and payout_a(T0 + 10) is None
    assert sorted({(t, a[1]) for t, a in lus if len(a) == 3}) == [
        ("candles", T0), ("candles", T0 + 86400), ("payouts", T0),
        ("payouts", T0 + 86400)]
    assert ("payouts", ("EURUSD_otc", T0)) in lus      # le dernier d'avant
    lus.clear()
    assert ticks.prix_a((debut - 30) * 1000) is None
    assert ticks.prix_a((fin + 30) * 1000) is None
    assert lus == []
    assert ticks.prix_a((debut + 30) * 1000) is None
    assert lus == [("tick_paths", ("EURUSD_otc", debut, debut + 86400))]


# --------------------------------------------------------------------------- #
# Les séances, les cases, les verdicts
# --------------------------------------------------------------------------- #

def test_les_seances_et_les_series():
    c = im.Cumuls(["A", "B"], T0, T0 + 2 * 86400)
    jour = T0 // 86400

    def jouer(paire, per, issues, case=0):
        for issue in issues:
            c.compter(case, per, c.bloc_de(paire, T0), paire, jour, 1, issue)

    # 5 décisions, 4 gagnées : une séance de 5 réussie ; 8 décisions dont
    # une perdue et une égalité (perdue aussi) : 6 sur 8, séance manquée.
    jouer("A", X, [1, 1, -1, 1, 1, 1, 0, 1])
    assert c.seances[(0, X, 5)] == [1, 1] and c.seances[(0, X, 8)] == [1, 0]
    jouer("A", X, [1, 1])
    # (1, 0, 1) puis (1, 1) : 4 gains sur 5, une deuxième séance réussie.
    assert c.seances[(0, X, 5)] == [2, 2] and c.seances[(0, X, 8)] == [1, 0]
    # Changer de période abandonne les blocs commencés.
    jouer("A", V, [1, 1, 1])
    assert c.seances[(0, V, 5)] == [0, 0] and c.seances[(0, X, 5)] == [2, 2]
    jouer("A", V, [1, 1])
    assert c.seances[(0, V, 5)] == [1, 1]
    assert c.records[0] == (5, "A", jour)
    # Changer de paire aussi, et la série repart de zéro.
    jouer("B", V, [1, 1, 1, 1, 1, -1])
    assert c.records[0] == (5, "A", jour), "à égalité, le premier record"
    jouer("B", V, [1, 1, 1, 1, 1, 1, 1])
    assert c.seances[(0, V, 5)] == [3, 3] and c.seances[(0, V, 8)] == [1, 1]
    assert c.records[0] == (7, "B", jour)
    x = c.comptes[(0, V)][c.bloc_de("B", T0)]
    assert x == [12, 1, 0]


class _FauxTirages:
    def __init__(self):
        self.vus = []

    def ratio(self, g, n, taux):
        self.vus.append((dict(g), dict(n)))
        return 0.5, 0.6, 0.001


def test_les_cases_les_verdicts_et_le_hasard():
    c = im.Cumuls(["A", "B"], T0, T0 + 2 * 86400)
    k = im.case_de("rejet", 30)
    c.comptes[(k, X)].update({0: [100, 150, 10], 2: [90, 120, 5]})
    c.comptes[(k, V)].update({1: [40, 70, 2], 3: [20, 35, 1]})
    k2 = im.case_de("repli", 15)
    c.comptes[(k2, X)].update({0: [190, 180, 4]})
    k3 = im.case_de("cassure", 15)
    c.comptes[(k3, X)].update({0: [50, 50, 3]})       # à égalité : eux
    tirages = _FauxTirages()
    lignes = im.cases(c, tirages)
    assert len(lignes) == 30
    par = {(l["regle"], l["fenetre"], l["periode"]): l for l in lignes}
    x, v = par[("rejet", 30, X)], par[("rejet", 30, V)]
    assert x["sens_choisi"] == im.INVERSE and x["n"] == 475
    assert x["taux"] == pytest.approx(270 / 475)
    assert x["taux_comme_eux"] == pytest.approx(190 / 475)
    assert v["taux"] == pytest.approx(105 / 168) and v["p"] == 0.001
    assert tirages.vus == [({1: 70.0, 3: 35.0}, {1: 112.0, 3: 56.0})]
    assert par[("repli", 15, X)]["sens_choisi"] == im.COMME_EUX
    assert par[("cassure", 15, X)]["sens_choisi"] == im.COMME_EUX
    im.verdicts(lignes)
    assert x["verdict"] == "retenue en exploration"
    assert v["verdict"] == "validée (BH 10 %)"
    assert par[("repli", 15, X)]["verdict"] == "non retenue en exploration"
    assert par[("cassure", 60, X)]["verdict"] == "trop peu en exploration"
    details = im._details(c, lignes)
    assert {(d["periode"], d["paire"]): (d["gains"], d["n"])
            for d in details} == {(X, "A"): (150, 260), (X, "B"): (120, 215),
                                  (V, "A"): (70, 112), (V, "B"): (35, 56)}
    lignes2 = im.analyser(c)
    v2 = next(l for l in lignes2 if (l["regle"], l["fenetre"],
                                     l["periode"]) == ("rejet", 30, V))
    assert v2["p"] is not None and v2["ic_bas"] <= v2["taux"] <= v2["ic_haut"]

    def l(n, egalites, per=X):
        return {"periode": per, "n": n, "egalites": egalites}
    q = 0.45
    z = (im.POINT_MORT - q) / math.sqrt(q * (1 - q) / 400)
    assert im.attendues_au_hasard([l(400, 40), l(299, 0), l(400, 0, V)]) == \
        pytest.approx(2 * (1 - statistics.NormalDist().cdf(z)))


def test_les_verdicts_et_benjamini_hochberg():
    def l(n_fen, per, n, taux, p=None):
        return {"regle": "rejet", "fenetre": n_fen, "periode": per, "n": n,
                "taux": taux, "p": p, "verdict": ""}
    lignes = [l(15, X, 299, 0.6), l(15, V, 500, 0.6, 0.01),
              l(30, X, 400, 0.55), l(30, V, 99, 0.6, None),
              l(60, X, 400, 0.55), l(60, V, 500, 0.52, 0.0001)]
    im.verdicts(lignes)
    v = {(x["fenetre"], x["periode"]): x["verdict"] for x in lignes}
    assert v[(15, X)] == "trop peu en exploration"
    assert v[(30, X)] == "retenue, trop peu en validation"
    assert v[(60, V)] == "non reproduite", "52 % ne dépasse pas 52,08 %"


def test_le_module_est_isole():
    source = (RACINE / "maxprofit" / "live" / "imitation.py").read_text(
        encoding="utf-8")
    importes = set()
    for noeud in ast.walk(ast.parse(source)):
        if isinstance(noeud, ast.ImportFrom) and noeud.module:
            importes.add(noeud.module)
        elif isinstance(noeud, ast.Import):
            importes.update(a.name for a in noeud.names)
    for interdit in ("maxprofit.execution", "maxprofit.collect",
                     "maxprofit.plan", "maxprofit.live.plan_demo",
                     "maxprofit.hosting", "maxprofit.strategies"):
        assert not any(m == interdit or m.startswith(interdit + ".")
                       for m in importes), interdit
    for mot in ("INSERT", "UPDATE ", "DELETE", "upsert", "insert_"):
        assert mot not in source, mot


# --------------------------------------------------------------------------- #
# De bout en bout, en lecture seule
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def passe(tmp_path_factory):
    dossier = tmp_path_factory.mktemp("imitation")
    active = dossier / "active.db"
    _base(active)
    releve = dossier / "releve.db"
    shutil.copy(active, releve)
    empreintes = [hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in (active, releve)]
    a, r = open_read_only(active), open_read_only(releve)
    espion = Espion(r)
    try:
        rapport, fichiers = im.etude(espion, a, maintenant=FIN_DONNEES + 3600,
                                     respirer=lambda: None, version="abc1234")
    finally:
        a.close()
        r.close()
    return active, releve, empreintes, espion, rapport, fichiers


def _lignes(fichiers, nom):
    contenu = next(c for c, n, _ in fichiers if n == nom)
    lignes = contenu.decode("utf-8").splitlines()
    tete = lignes[0].split(";")
    return [dict(zip(tete, l.split(";"))) for l in lignes[1:]]


def test_passe_en_lecture_seule_dans_ses_bornes(passe):
    active, releve, empreintes, espion, rapport, fichiers = passe
    assert [hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (active, releve)] == empreintes
    assert "requêtes refusées : 0" in rapport and "Gel vérifié" in rapport
    assert "aucun ordre" in rapport and "Version : abc1234" in rapport
    assert espion.bornes and max(espion.bornes) <= FIN_DONNEES
    assert min(espion.bornes) >= im.DEBUT
    assert [n for _, n, _ in fichiers] == [
        "imitation_cases.csv", "imitation_details.csv",
        "imitation_seances.csv", "imitation_statuts.csv",
        "imitation_donnees.csv"]


def test_passe_complete_cases_et_rapport(passe):
    *_, rapport, fichiers = passe
    cases = _lignes(fichiers, "imitation_cases.csv")
    assert len(cases) == 30
    for c in cases:
        n = int(c["n"])
        assert n == (int(c["gains_comme_eux"]) + int(c["gains_inverse"])
                     + int(c["egalites"]))
        if n:
            g = int(c["gains_inverse" if c["sens_choisi"] == im.INVERSE
                      else "gains_comme_eux"])
            assert abs(float(c["taux"]) - g / n) < 1e-6
    combinee = [c for c in cases if c["regle"] == "combinee"]
    assert all(int(c["n"]) > 500 for c in combinee)
    seances = _lignes(fichiers, "imitation_seances.csv")
    assert len(seances) == 15 * 2 * 2
    assert all(int(s["reussis"]) <= int(s["blocs"]) for s in seances)
    for regle in im.REGLES:
        assert f"• {im.LIBELLES[regle]} : " in rapport
    assert "Des séances comme dans les vidéos" in rapport
    assert "Bilan" in rapport and "sur 15" in rapport
    assert "22 h" not in rapport and "par heure" not in rapport


def test_l_essai_ne_montre_aucun_taux(passe):
    active, releve, *_ = passe
    a, r = open_read_only(active), open_read_only(releve)
    try:
        texte, fichiers = im.etude(r, a, maintenant=FIN_DONNEES + 3600,
                                   respirer=lambda: None, essai=True,
                                   version="abc1234")
    finally:
        a.close()
        r.close()
    assert fichiers == [] and "%" not in texte
    assert texte.startswith("🎬 <b>Essai technique /imitation</b>")
    assert "cases, séances, rapport et fichiers : passés" in texte
    assert im.avancement() is None


def test_avant_la_fin_de_l_exploration_rien_a_valider(passe):
    active, releve, *_ = passe
    a, r = open_read_only(active), open_read_only(releve)
    try:
        texte, fichiers = im.etude(r, a, maintenant=im.FIN_EXPLORATION - 60,
                                   respirer=lambda: None)
    finally:
        a.close()
        r.close()
    assert fichiers == [] and "rien à valider" in texte


def test_l_avancement_suit_la_passe():
    assert im.avancement() is None
    import time as horloge
    maintenant = horloge.monotonic()
    im._ETAT.update(debut=maintenant - 600, etape="paire EURUSD_otc",
                    faites=5, total=20, signaux=90000,
                    debut_paires=maintenant - 300, rss_max=250.0)
    try:
        point = im.avancement()
        assert "5/20 paires" in point and "décisions jugées" in point
        assert "fin des paires dans ~15 min" in point
    finally:
        im._ETAT.clear()


def test_le_service_et_la_commande(monkeypatch, tmp_path):
    from maxprofit.hosting import service
    from maxprofit.store import pool
    vus = []

    def faux(lue, active, course=None, *, nom_lecture, essai=False,
             version=None):
        vus.append((nom_lecture, essai))
        return "🎬 Imitation", []

    monkeypatch.setattr(im, "etude", faux)
    chemin = tmp_path / "active.db"
    open_read_write(chemin).close()
    texte, _ = service._imitation(chemin, None, "")
    assert "Aucune relève" in texte
    for argument in ("", "essai"):
        texte, _ = service._imitation(
            chemin, None, argument, environ={pool.ENV_RELEVE: str(chemin)},
            ouvrir_url=lambda url: open_read_only(url))
        assert texte == "🎬 Imitation"
    assert vus == [("relève", False), ("relève", True)]

    from tests.test_telegram import (CHAT, INTRUS, FauxClient, _annuaire,
                                     _bot, _message)
    from maxprofit.hosting.telegram import COMMANDES
    assert "imitation" in [nom for nom, _ in COMMANDES]
    client = FauxClient()
    documents = []

    async def envoyer_document(chat_id, contenu, nom, legende=""):
        documents.append(nom)

    client.envoyer_document = envoyer_document
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))

    async def imitation(argument):
        await asyncio.sleep(0.2)
        return "rapport", [(b"a;b\n", "imitation_cases.csv", "")]

    bot._imitation = imitation
    bot._imitation_avancement = lambda: "paire EURUSD_otc ; 3/20 paires"
    bot.premier_avancement_sec = 0.05
    bot.intervalle_avancement_sec = 0.05
    monkeypatch.setattr("maxprofit.hosting.version.commit",
                        lambda: "abc1234")

    async def deroule():
        await bot._traiter(_message("/imitation", chat=INTRUS)["message"])
        assert documents == []
        await bot._traiter(_message("/imitation")["message"])
        await asyncio.sleep(0.01)
        await bot._traiter(_message("/imitation")["message"])
        await bot._imitation_en_cours
        await bot._imitation_veille
        assert bot._en_fond == {}

    asyncio.run(deroule())
    assert documents == ["imitation_cases.csv"]
    textes = [t for _, t in client.envoyes]
    assert any(t.startswith("🎬 Imitation des traders des vidéos lancée "
                            "(version abc1234") for t in textes)
    assert any(t.startswith("🎬 L'imitation est déjà en cours : paire")
               for t in textes)
    assert any(t.startswith("⏳ 🎬 Imitation : paire") for t in textes)


def test_une_active_amputee_ne_vide_pas_l_exploration(tmp_path):
    """Le 30/11 : l'active n'avait plus les ticks des jours d'exploration,
    l'archive si. Tous ces jours étaient lus sur l'active, et l'exploration
    ne jugeait AUCUNE décision. Ils se lisent maintenant sur l'archive."""
    archive = tmp_path / "archive.db"
    _base(archive)
    active = tmp_path / "active.db"
    shutil.copy(archive, active)
    c = open_read_write(active)
    c.execute("DELETE FROM tick_paths WHERE minute_sec < ?",
              (im.FIN_EXPLORATION,))
    c.commit()
    c.close()
    a, r = open_read_only(active), open_read_only(archive)
    try:
        rapport, fichiers = im.etude(r, a, maintenant=FIN_DONNEES + 3600,
                                     respirer=lambda: None)
    finally:
        a.close()
        r.close()
    cases = _lignes(fichiers, "imitation_cases.csv")
    explo = [c for c in cases if c["regle"] == "combinee"
             and c["periode"] == X]
    assert all(int(c["n"]) > 500 for c in explo)
    assert ", dont 0 sans ticks" in rapport
    assert "jours lus sur l'active : 0" in rapport
