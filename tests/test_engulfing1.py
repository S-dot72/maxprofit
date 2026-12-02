"""
L'engulfing joué tout de suite, une minute (recherche isolée) : le gel, le
motif contre celui de /engulfing, les signaux et leurs cases contre une
relecture brute du protocole, aucune lecture du futur, la taille de
l'englobante à ses bornes, la sortie 60 s après l'entrée, les issues aux
ticks contre un recalcul brut, les deux sens, les cases et les verdicts,
l'isolation du module, une passe de bout en bout en lecture seule, l'essai
sans taux, et la commande.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import random
import shutil
from collections import Counter
from pathlib import Path

import pytest

from maxprofit.apprentissage import etude_micro as em
from maxprofit.core.types import Tick
from maxprofit.live import engulfing as en
from maxprofit.live import engulfing1 as e1
from maxprofit.live import niveaux as nv
from maxprofit.store.db import open_read_only, open_read_write
from tests.test_engulfing import FIN_DONNEES, Espion, _base, _chemins
from tests.test_imitation import _payout, _ticks_et_bougies

RACINE = Path(__file__).resolve().parents[1]
T0 = (e1.DEBUT + 10 * 86400) // 86400 * 86400
X, V = e1.EXPLORATION, e1.VALIDATION


@pytest.fixture(autouse=True)
def _sans_postgres(monkeypatch):
    for nom in ("DATABASE_URL", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"):
        monkeypatch.delenv(nom, raising=False)


def test_le_gel_tient(monkeypatch):
    doc = json.loads((RACINE / "docs" / "preinscription_engulfing1.json")
                     .read_text(encoding="utf-8"))
    assert doc == e1.PARAMETRES
    assert em.empreinte(e1.PARAMETRES) == e1.EMPREINTE
    autre = json.loads(json.dumps(e1.PARAMETRES))
    autre["execution"]["sortie"] = "à 5 minutes"
    with pytest.raises(ValueError):
        em.exiger_le_gel(autre, e1.EMPREINTE)
    assert e1.CASES == tuple(k for k in doc["cases"]
                             if k not in ("corps_median", "choix_du_sens"))
    assert set(e1.LIBELLES) == set(e1.CASES)
    assert (e1.DELAI_ENTREE_MS, e1.DUREE_MS, e1.FRAICHEUR_MS) == (
        2_000, 60_000, 10_000)
    assert (e1.N_CORPS, e1.PETIT, e1.GRAND) == (50, 1.5, 3.0)
    assert (e1.N_EXPLO_MIN, e1.N_VALID_MIN) == (300, 100)
    assert e1.STATUTS[-1] == e1.JUGEE == "jugée"
    assert abs(e1.POINT_MORT - 0.520833) < 1e-6
    monkeypatch.setattr(e1, "PARAMETRES", autre)
    with pytest.raises(ValueError):
        e1.etude(None, None, maintenant=FIN_DONNEES + 3600,
                 respirer=lambda: None)


# --------------------------------------------------------------------------- #
# Le motif et les signaux
# --------------------------------------------------------------------------- #

def _bougies(n=4000, graine=3, trous=(120, 121, 700, 1500, 1501, 1502, 2600),
             depart=T0):
    """Des bougies sur une grille de 0,0001 : des ouvertures égales à la
    clôture d'avant, des corps égaux, des corps petits et grands, et des
    trous."""
    alea = random.Random(graine)
    sortie, prix = [], 1.1
    for j in range(n):
        if j in trous:
            continue
        o = prix
        pas = (alea.choice((0, 1, 1, 2, 2, 3, 5, 8, 20))
               * alea.choice((-1, 1)) * 1e-4)
        c = round(o + pas, 4)
        h = round(max(o, c) + alea.choice((0, 1, 2)) * 1e-4, 4)
        l = round(min(o, c) - alea.choice((0, 1, 2)) * 1e-4, 4)
        sortie.append(en.Bougie(depart + 60 * j, o, h, l, c))
        prix = round(c + alea.choice((-1, 0, 0, 1)) * 1e-4, 4)
    return sortie


def _brut(bougies):
    """Le protocole à la lettre, sans le code du module."""
    sortie = []
    for i in range(1, len(bougies)):
        c1, c2 = bougies[i - 1], bougies[i]
        if c2.ts_sec != c1.ts_sec + 60:
            continue
        b1, b2 = abs(c1.close - c1.open), abs(c2.close - c2.open)
        if not b2 > b1:
            continue
        if (c1.close < c1.open and c2.close > c2.open
                and c2.open <= c1.close and c2.close >= c1.open):
            type_ = 1
        elif (c1.close > c1.open and c2.close < c2.open
              and c2.open >= c1.close and c2.close <= c1.open):
            type_ = -1
        else:
            continue
        cases = ["tous", "haussiers" if type_ == 1 else "baissiers"]
        j = i - 1                                     # c1
        if j >= 50 and all(bougies[k + 1].ts_sec == bougies[k].ts_sec + 60
                           for k in range(j - 50, j)):
            corps = sorted(abs(b.close - b.open) for b in bougies[j - 50:j])
            m = (corps[24] + corps[25]) / 2
            cases.append("c2_petit" if b2 < 1.5 * m else
                         "c2_moyen" if b2 < 3 * m else "c2_grand")
        sortie.append((i, type_, cases))
    return sortie


def _rapide(bougies):
    return [(i, t, [e1.CASES[k] for k in cases])
            for i, t, cases in e1.signaux(nv.SerieU(bougies))]


def test_le_motif_est_celui_de_engulfing():
    bougies = _bougies()
    attendu = [(i, en.motif(bougies[i - 1], bougies[i]))
               for i in range(1, len(bougies))
               if en.motif(bougies[i - 1], bougies[i])]
    assert [(i, t) for i, t, _ in _rapide(bougies)] == attendu
    assert {t for _, t in attendu} == {en.HAUSSIER, en.BAISSIER}


def test_les_signaux_contre_une_relecture_brute():
    for graine in (3, 4, 5):
        bougies = _bougies(graine=graine)
        rapide = _rapide(bougies)
        assert rapide == _brut(bougies)
        vus = Counter(c for _, _, cases in rapide for c in cases)
        assert set(vus) == set(e1.CASES), vus
        sans_taille = [cases for _, _, cases in rapide if len(cases) == 2]
        assert sans_taille, "après un trou, le motif compte sans sa taille"
        for _, t, cases in rapide:
            assert cases[0] == "tous"
            assert cases[1] == ("haussiers" if t == 1 else "baissiers")


def test_aucune_decision_ne_lit_le_futur():
    bougies = _bougies(n=1500)
    complet = _rapide(bougies)
    for coupe in (60, 121, 400, 777, 1499):
        assert _rapide(bougies[:coupe]) == [x for x in complet
                                            if x[0] < coupe]


def _b(k, o, c, depart=T0):
    return en.Bougie(depart + 60 * k, o, max(o, c), min(o, c), c)


def _fond(corps):
    """Des bougies vertes consécutives aux corps donnés (grille de 1/64 :
    les calculs y sont exacts), puis c1 rouge de corps 0,125."""
    sortie = [_b(k, 2.0, 2.0 + x) for k, x in enumerate(corps)]
    n = len(corps)
    return sortie + [_b(n, 2.25, 2.125)]


def _englobante(fond, corps_c2):
    """c2 verte, ouverte à la clôture de c1, au corps donné."""
    return fond + [_b(len(fond), 2.125, 2.125 + corps_c2)]


def _cases_de_c2(bougies):
    sortie = _rapide(bougies)
    assert sortie and sortie[-1][0] == len(bougies) - 1
    assert sortie[-1][1] == en.HAUSSIER
    return sortie[-1][2]


def test_la_taille_de_l_englobante_a_ses_bornes():
    assert e1.case_de_taille(2.9999, 2.0) == e1.C2_PETIT
    assert e1.case_de_taille(3.0, 2.0) == e1.C2_MOYEN, "1,5 compris"
    assert e1.case_de_taille(5.9999, 2.0) == e1.C2_MOYEN
    assert e1.case_de_taille(6.0, 2.0) == e1.C2_GRAND, "3 compris"
    assert e1.case_de_taille(1e-9, 0.0) == e1.C2_GRAND
    fond = _fond([0.25] * 50)                     # médiane 0,25
    for corps, case in ((0.3125, "c2_petit"), (0.375, "c2_moyen"),
                        (0.734375, "c2_moyen"), (0.75, "c2_grand")):
        assert _cases_de_c2(_englobante(fond, corps)) == [
            "tous", "haussiers", case], corps


def test_le_corps_median_porte_sur_les_50_bougies_d_avant_c1():
    # La 1re et les 24 dernières grandes (0,5), 25 petites (0,25) :
    # médiane 0,375.
    corps = [0.5] + [0.25] * 25 + [0.5] * 24
    fond = _fond(corps)
    # 0,5625 = 1,5 × 0,375 : moyenne. Avec une 51e bougie (grande), la
    # médiane passerait à 0,5 et l'englobante serait petite.
    assert _cases_de_c2(_englobante(fond, 0.5625))[2] == "c2_moyen"
    # 0,5 < 1,5 × 0,375 : petite. Avec c1 au lieu de la 1re bougie, la
    # médiane passerait à 0,25 et l'englobante serait moyenne.
    assert _cases_de_c2(_englobante(fond, 0.5))[2] == "c2_petit"
    # Une bougie de plus, grande et consécutive, avant les 50 : rien ne
    # change.
    plus = [_b(-1, 2.0, 2.5)] + _englobante(fond, 0.5625)
    assert _cases_de_c2(plus)[2] == "c2_moyen"
    # Un trou avant les 50 : rien ne change ; un trou dedans : pas de taille.
    trou_avant = [_b(-2, 2.0, 2.5)] + _englobante(fond, 0.5625)
    assert _cases_de_c2(trou_avant)[2] == "c2_moyen"
    seuls_49 = _englobante(fond, 0.5625)
    seuls_49[0] = _b(-1, 2.0, 2.5)
    assert _cases_de_c2(seuls_49) == ["tous", "haussiers"]
    assert _cases_de_c2(_englobante(_fond([0.25] * 49), 0.5)) == [
        "tous", "haussiers"]


def test_des_engulfings_faits_a_la_main():
    # Baissier : c1 verte, c2 rouge ouverte à sa clôture, plus grande.
    s = [_b(0, 2.0, 2.125), _b(1, 2.125, 1.9375)]
    assert _rapide(s) == [(1, en.BAISSIER, ["tous", "baissiers"])]
    # Corps égaux : pas d'engulfing.
    assert _rapide([_b(0, 2.25, 2.125), _b(1, 2.125, 2.25)]) == []
    # c2 ouverte au-dessus de la clôture de c1 : pas d'englobement.
    assert _rapide([_b(0, 2.25, 2.125), _b(1, 2.140625, 2.5)]) == []
    # c2 clôturée sous l'ouverture de c1 : pas d'englobement.
    assert _rapide([_b(0, 2.25, 2.125), _b(1, 2.0, 2.234375)]) == []
    # Deux minutes qui ne se suivent pas.
    assert _rapide([_b(0, 2.25, 2.125), _b(2, 2.125, 2.5)]) == []
    # Même couleur : pas d'engulfing.
    assert _rapide([_b(0, 2.0, 2.125), _b(1, 2.0, 2.5)]) == []


# --------------------------------------------------------------------------- #
# Les issues aux ticks
# --------------------------------------------------------------------------- #

def test_la_sortie_est_60_s_apres_l_entree():
    d = T0 + 3600
    ticks = [Tick("EURUSD_otc", (d + 1) * 1000, 1.1000),
             Tick("EURUSD_otc", (d + 55) * 1000, 1.1010),
             Tick("EURUSD_otc", (d + 61) * 1000 + 500, 1.0990)]
    t = en.Ticks(_chemins(ticks))
    # Entrée à + 2 s (1,1000), sortie à + 62 s (1,0990) : baisse. À + 60 s,
    # on aurait lu 1,1010 : hausse.
    assert e1.issue_aux_ticks(t, d * 1000, (d + 62) * 1000) == ("jugée", -1)
    assert e1.issue_aux_ticks(t, d * 1000, (d + 61) * 1000) == (
        "fin des données", None)
    # Sans la minute de sortie : minutes manquantes.
    t = en.Ticks(_chemins(ticks[:2]))
    assert e1.issue_aux_ticks(t, d * 1000, (d + 3600) * 1000) == (
        "minutes manquantes", None)


def test_les_issues_aux_ticks_contre_un_recalcul_brut():
    ticks, bougies, sans = _ticks_et_bougies(graine=8)
    separation, fin = T0 + 86400, T0 + 2 * 86400 - 1800
    cumuls = e1.Cumuls(["EURUSD_otc"], T0, T0 + 2 * 86400)
    s = nv.SerieU(bougies)
    n = e1.passer_la_paire("EURUSD_otc", s,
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
    for i, type_, cases in _brut(bougies):
        d = s.ts[i] + 60
        per = X if d + 2 < separation else V
        pct = _payout(d + 2)
        if pct is None or pct < 84:
            statut = "non jouable"
        elif d + 62 > fin:
            statut = "fin des données"
        elif any(m not in par_minute for m in range(
                (d + 2) // 60 * 60, (d + 62) // 60 * 60 + 1, 60)):
            statut = "minutes manquantes"
        elif prix((d + 2) * 1000) is None:
            statut = "pas de tick frais à l'entrée"
        elif prix((d + 62) * 1000) is None:
            statut = "pas de tick frais à la sortie"
        else:
            statut = "jugée"
        for case in cases:
            k = e1.CASES.index(case)
            statuts[(per, k, statut)] += 1
            if statut != "jugée":
                continue
            mvt = prix((d + 62) * 1000) - prix((d + 2) * 1000)
            issue = 0 if mvt == 0 else (1 if mvt > 0 else -1)
            code = 0 if issue == type_ else (1 if issue == -type_ else 2)
            comptes[(k, per, (d + 2) // 86400 - T0 // 86400, code)] += 1
    assert dict(cumuls.statuts) == dict(statuts)
    assert {(k, per, b, code): v
            for (k, per), par_bloc in cumuls.comptes.items()
            for b, x in par_bloc.items() for code, v in enumerate(x)
            if v} == dict(comptes)
    assert n == sum(comptes.values()) == cumuls.n_decisions > 0
    vus = {st for (_, _, st) in statuts}
    assert {"non jouable", "fin des données", "minutes manquantes",
            "pas de tick frais à la sortie", "jugée"} <= vus
    assert {code for (_, _, _, code) in comptes} == {0, 1, 2}
    assert {per for (_, per, _, _) in comptes} == {X, V}


def test_la_periode_et_le_bloc_sont_ceux_de_l_entree():
    sep = T0 + 86400
    # c1 à 23 h 58, c2 à 23 h 59 : la décision tombe à minuit, l'entrée à
    # 00:00:02, le premier jour de la validation.
    bougies = [_b(0, 2.25, 2.125, depart=sep - 120),
               _b(1, 2.125, 2.5, depart=sep - 120)]
    ticks = [Tick("EURUSD_otc", (sep + 1) * 1000, 1.1),
             Tick("EURUSD_otc", (sep + 61) * 1000, 1.2)]
    cumuls = e1.Cumuls(["EURUSD_otc"], T0, T0 + 2 * 86400)
    n = e1.passer_la_paire("EURUSD_otc", nv.SerieU(bougies),
                           en.Ticks(_chemins(ticks)), lambda t: 92.0, sep,
                           T0 + 2 * 86400, cumuls, lambda: None)
    assert n == 2, "tous et haussiers ; pas d'historique pour la taille"
    assert cumuls.comptes[(e1.TOUS, V)] == {1: [1, 0, 0]}
    assert cumuls.comptes[(e1.HAUSSIERS, V)] == {1: [1, 0, 0]}
    assert cumuls.comptes[(e1.TOUS, X)] == {}
    # Un payout de 84 tout juste à l'entrée : jouable ; 83,9 : non.
    for pct, statut in ((84.0, "jugée"), (83.9, "non jouable")):
        cumuls = e1.Cumuls(["EURUSD_otc"], T0, T0 + 2 * 86400)
        e1.passer_la_paire("EURUSD_otc", nv.SerieU(bougies),
                           en.Ticks(_chemins(ticks)),
                           lambda t, pct=pct: pct if t >= sep + 2 else 92.0,
                           sep, T0 + 2 * 86400, cumuls, lambda: None)
        assert cumuls.statuts[(V, e1.TOUS, statut)] == 1


def test_les_deux_sens_se_comptent_dans_le_bon_sens():
    c = e1.Cumuls(["A"], T0, T0 + 86400)
    for type_, issue in ((1, 1), (1, -1), (1, 0), (-1, -1), (-1, 1)):
        c.compter(0, X, 0, type_, issue)
    assert c.comptes[(0, X)][0] == [2, 2, 1]


# --------------------------------------------------------------------------- #
# Les cases et les verdicts
# --------------------------------------------------------------------------- #

def _cumuls_faits(par_case):
    """`par_case` : {case: {période: (comme indiqué, inverse, égalités)}}
    réparti sur 10 blocs."""
    c = e1.Cumuls(["A", "B"], T0, T0 + 5 * 86400)
    for case, periodes in par_case.items():
        for per, (ci, inv, eg) in periodes.items():
            for b in range(10):
                c.comptes[(case, per)][b] = [ci // 10, inv // 10, eg // 10]
    return c


def test_les_cases_les_verdicts_et_le_hasard():
    c = _cumuls_faits({
        0: {X: (400, 300, 0), V: (240, 160, 0)},     # comme indiqué, validé
        1: {X: (300, 400, 0), V: (150, 250, 0)},     # inverse, validée
        2: {X: (380, 320, 0), V: (200, 200, 0)},     # non reproduite
        3: {X: (100, 90, 0), V: (100, 100, 0)},      # trop peu
        4: {X: (330, 370, 0), V: (40, 50, 0)},       # trop peu en valid.
        5: {X: (350, 350, 0), V: (200, 200, 0)},     # non retenue
    })
    lignes = e1.analyser(c)
    par = {(l["case"], l["periode"]): l for l in lignes}
    case = lambda k, per: par[(e1.CASES[k], per)]        # noqa: E731
    assert case(0, X)["sens_choisi"] == e1.COMME_INDIQUE
    assert case(1, X)["sens_choisi"] == e1.INVERSE
    assert case(5, X)["sens_choisi"] == e1.COMME_INDIQUE, "égalité"
    assert case(1, V)["sens_choisi"] == e1.INVERSE, "gardé en validation"
    assert case(0, V)["verdict"] == "validée (BH 10 %)"
    assert case(1, V)["verdict"] == "validée (BH 10 %)"
    assert abs(case(1, V)["taux"] - 0.625) < 1e-9
    for k in (0, 1):
        v = case(k, V)
        assert v["ic_bas"] <= v["taux"] <= v["ic_haut"], "IC du sens choisi"
    assert abs(case(1, V)["taux_comme_indique"] - 0.375) < 1e-9
    assert case(2, V)["verdict"] == "non reproduite"
    assert case(3, X)["verdict"] == "trop peu en exploration"
    assert case(4, X)["verdict"] == "retenue, trop peu en validation"
    assert case(5, X)["verdict"] == "non retenue en exploration"
    assert 0 < e1.attendues_au_hasard(lignes) < 4
    details = e1._details(c, lignes)
    assert {d["case"] for d in details} == {e1.CASES[k] for k in (0, 1, 2, 4)}
    for k in (0, 1, 2, 4):
        for per in (X, V):
            l = case(k, per)
            g = (l["gains_inverse"] if l["sens_choisi"] == e1.INVERSE
                 else l["gains_comme_indique"])
            lui = [d for d in details
                   if d["case"] == e1.CASES[k] and d["periode"] == per]
            assert {d["paire"] for d in lui} == {"A", "B"}
            assert sum(d["gains"] for d in lui) == g
            assert sum(d["n"] for d in lui) == l["n"]


def test_les_seuils_de_300_et_de_100_decisions():
    c = e1.Cumuls(["A", "B"], T0, T0 + 5 * 86400)
    # Case 0 : 300 décisions en exploration, 100 en validation ; case 1 :
    # 299 et 100 ; case 2 : 300 et 99.
    c.comptes[(0, X)] = {0: [80, 70, 0], 1: [80, 70, 0]}
    c.comptes[(0, V)] = {0: [35, 15, 0], 1: [35, 15, 0]}
    c.comptes[(1, X)] = {0: [80, 70, 0], 1: [80, 69, 0]}
    c.comptes[(1, V)] = {0: [35, 15, 0], 1: [35, 15, 0]}
    c.comptes[(2, X)] = {0: [80, 70, 0], 1: [80, 70, 0]}
    c.comptes[(2, V)] = {0: [35, 15, 0], 1: [35, 14, 0]}
    par = {(l["case"], l["periode"]): l for l in e1.analyser(c)}
    assert par[("tous", X)]["verdict"] == "retenue en exploration"
    assert par[("tous", V)]["verdict"] == "validée (BH 10 %)"
    assert par[("haussiers", X)]["verdict"] == "trop peu en exploration"
    assert par[("haussiers", V)]["p"] is None
    assert par[("baissiers", X)]["verdict"] == (
        "retenue, trop peu en validation")
    assert par[("baissiers", V)]["verdict"] == "trop peu en validation"


def test_un_taux_au_dessus_du_point_mort_mais_bruite_n_est_pas_valide():
    c = e1.Cumuls(["A", "B"], T0, T0 + 5 * 86400)
    c.comptes[(0, X)] = {b: [40, 30, 0] for b in range(10)}
    # 55 % en validation, mais 90 % un jour et 20 % le suivant.
    c.comptes[(0, V)] = {b: ([18, 2, 0] if b % 2 else [4, 16, 0])
                         for b in range(10)}
    v = next(l for l in e1.analyser(c)
             if l["case"] == "tous" and l["periode"] == V)
    assert v["taux"] == 0.55 and v["p"] > 0.2
    assert v["verdict"] == "non reproduite"


def test_le_hasard_attendu():
    from statistics import NormalDist
    c = e1.Cumuls(["A"], T0, T0 + 86400)
    c.comptes[(0, X)] = {0: [500, 400, 100]}       # 1 000, dont 100 égalités
    c.comptes[(1, X)] = {0: [350, 350, 0]}         # 700, aucune égalité
    c.comptes[(2, X)] = {0: [150, 149, 0]}         # 299 : hors compte
    lignes = e1.cases(c, en.Tirages([]))
    attendu = 0.0
    for n, egalites in ((1000, 100), (700, 0)):
        q = (1 - egalites / n) / 2
        sigma = (q * (1 - q) / n) ** 0.5
        attendu += min(1.0, 2 * (1 - NormalDist().cdf(
            (e1.POINT_MORT - q) / sigma)))
    assert abs(e1.attendues_au_hasard(lignes) - attendu) < 1e-12
    assert 0.18 < attendu < 0.3


def test_une_case_juste_au_point_mort_est_retenue_et_l_egalite_perd():
    # 52,0833… % : 625 gains sur 1 200 (exactement le point mort).
    c = _cumuls_faits({0: {X: (6250, 5750, 0), V: (1300, 700, 0)}})
    for b in range(10):
        c.comptes[(0, X)][b] = [62, 53, 5] if b < 5 else [63, 52, 5]
    lignes = e1.analyser(c)
    x = next(l for l in lignes if l["case"] == "tous" and l["periode"] == X)
    assert x["n"] == 1200 and x["egalites"] == 50
    assert x["taux"] == 625 / 1200 and x["taux"] >= e1.POINT_MORT
    assert x["verdict"] == "retenue en exploration"
    c.comptes[(0, X)][0] = [61, 53, 6]
    lignes = e1.analyser(c)
    x = next(l for l in lignes if l["case"] == "tous" and l["periode"] == X)
    assert x["verdict"] == "non retenue en exploration"


def test_le_module_est_isole():
    source = (RACINE / "maxprofit" / "live" / "engulfing1.py").read_text(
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
    dossier = tmp_path_factory.mktemp("engulfing1")
    active = dossier / "active.db"
    _base(active)
    releve = dossier / "releve.db"
    shutil.copy(active, releve)
    empreintes = [hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in (active, releve)]
    a, r = open_read_only(active), open_read_only(releve)
    espion = Espion(r)
    try:
        rapport, fichiers = e1.etude(espion, a, maintenant=FIN_DONNEES + 3600,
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
    assert min(espion.bornes) >= e1.DEBUT
    assert [n for _, n, _ in fichiers] == [
        "engulfing1_cases.csv", "engulfing1_details.csv",
        "engulfing1_statuts.csv", "engulfing1_donnees.csv"]


def test_passe_complete_cases_et_rapport(passe):
    *_, rapport, fichiers = passe
    cases = _lignes(fichiers, "engulfing1_cases.csv")
    assert len(cases) == 12
    for c in cases:
        n = int(c["n"])
        assert n == (int(c["gains_comme_indique"]) + int(c["gains_inverse"])
                     + int(c["egalites"]))
        if n:
            g = int(c["gains_inverse" if c["sens_choisi"] == e1.INVERSE
                      else "gains_comme_indique"])
            assert abs(float(c["taux"]) - g / n) < 1e-6
    par = {(c["case"], c["periode"]): int(c["n"]) for c in cases}
    for per in (X, V):
        assert par[("tous", per)] == (par[("haussiers", per)]
                                      + par[("baissiers", per)]) > 100
        assert par[("tous", per)] >= sum(
            par[(k, per)] for k in ("c2_petit", "c2_moyen", "c2_grand"))
    for case in e1.CASES:
        assert f"• {e1.LIBELLES[case]} : comme indiqué " in rapport
    assert "Bilan" in rapport and "sur 6" in rapport
    import re
    reperes, juges = (int(re.sub(r"\D", "", x)) for x in re.search(
        r"Engulfings</b> : ([\d ]+) repérés, ([\d ]+) jugés",
        rapport).groups())
    statuts = _lignes(fichiers, "engulfing1_statuts.csv")
    tous = [s for s in statuts if s["case"] == "tous"]
    assert reperes == sum(int(s["nombre"]) for s in tous)
    assert juges == sum(int(s["nombre"]) for s in tous
                        if s["statut"] == "jugée")
    assert juges == par[("tous", X)] + par[("tous", V)]
    assert "22 h" not in rapport and "par heure" not in rapport
    statuts = _lignes(fichiers, "engulfing1_statuts.csv")
    assert statuts and all(s["statut"] in e1.STATUTS for s in statuts)
    assert {s["case"] for s in statuts} == set(e1.CASES)


def test_l_essai_ne_montre_aucun_taux(passe):
    active, releve, *_ = passe
    a, r = open_read_only(active), open_read_only(releve)
    try:
        texte, fichiers = e1.etude(r, a, maintenant=FIN_DONNEES + 3600,
                                   respirer=lambda: None, essai=True,
                                   version="abc1234")
    finally:
        a.close()
        r.close()
    assert fichiers == [] and "%" not in texte
    assert texte.startswith("⚡ <b>Essai technique /engulfing1</b>")
    assert "cases, rapport et fichiers : passés" in texte
    assert "engulfings jugés" in texte
    assert e1.avancement() is None


def test_avant_la_fin_de_l_exploration_rien_a_valider(passe):
    active, releve, *_ = passe
    a, r = open_read_only(active), open_read_only(releve)
    try:
        for maintenant in (e1.FIN_EXPLORATION - 60,
                           e1.FIN_EXPLORATION + 3600):
            texte, fichiers = e1.etude(r, a, maintenant=maintenant,
                                       respirer=lambda: None)
            assert fichiers == [] and "rien à valider" in texte
    finally:
        a.close()
        r.close()


def test_l_avancement_suit_la_passe():
    assert e1.avancement() is None
    import time as horloge
    maintenant = horloge.monotonic()
    e1._ETAT.update(debut=maintenant - 600, etape="paire EURUSD_otc",
                    faites=5, total=20, signaux=90000,
                    debut_paires=maintenant - 300, rss_max=250.0)
    try:
        point = e1.avancement()
        assert "5/20 paires" in point and "décisions jugées" in point
        assert "fin des paires dans ~15 min" in point
    finally:
        e1._ETAT.clear()


def test_le_service_et_la_commande(monkeypatch, tmp_path):
    from maxprofit.hosting import service
    from maxprofit.store import pool
    vus = []

    def faux(lue, active, course=None, *, nom_lecture, essai=False,
             version=None):
        vus.append((nom_lecture, essai))
        return "⚡ Engulfing1", []

    monkeypatch.setattr(e1, "etude", faux)
    chemin = tmp_path / "active.db"
    open_read_write(chemin).close()
    texte, _ = service._engulfing1(chemin, None, "")
    assert "Aucune relève" in texte and "/engulfing1 active" in texte
    for argument in ("", "essai"):
        texte, _ = service._engulfing1(
            chemin, None, argument, environ={pool.ENV_RELEVE: str(chemin)},
            ouvrir_url=lambda url: open_read_only(url))
        assert texte == "⚡ Engulfing1"
    assert vus == [("relève", False), ("relève", True)]

    from tests.test_telegram import (CHAT, INTRUS, FauxClient, _annuaire,
                                     _bot, _message)
    from maxprofit.hosting.telegram import COMMANDES
    noms = [nom for nom, _ in COMMANDES]
    assert "engulfing1" in noms and "engulfing" in noms
    client = FauxClient()
    documents = []

    async def envoyer_document(chat_id, contenu, nom, legende=""):
        documents.append(nom)

    client.envoyer_document = envoyer_document
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))
    arguments = {"engulfing": [], "engulfing1": []}

    async def engulfing1(argument):
        arguments["engulfing1"].append(argument)
        await asyncio.sleep(0.2)
        return "rapport", [(b"a;b\n", "engulfing1_cases.csv", "")]

    async def engulfing(argument):
        arguments["engulfing"].append(argument)
        return "rapport", [(b"a;b\n", "engulfing_cases.csv", "")]

    bot._engulfing1 = engulfing1
    bot._engulfing = engulfing
    bot._engulfing1_avancement = lambda: "paire EURUSD_otc ; 3/20 paires"
    bot.premier_avancement_sec = 0.05
    bot.intervalle_avancement_sec = 0.05
    monkeypatch.setattr("maxprofit.hosting.version.commit",
                        lambda: "abc1234")

    async def deroule():
        await bot._traiter(_message("/engulfing1", chat=INTRUS)["message"])
        assert documents == []
        await bot._traiter(_message("/engulfing1 essai")["message"])
        await asyncio.sleep(0.01)
        await bot._traiter(_message("/engulfing1")["message"])
        await bot._engulfing1_en_cours
        await bot._engulfing1_veille
        assert bot._engulfing_en_cours is None, "/engulfing non lancé"
        await bot._traiter(_message("/engulfing essai")["message"])
        await bot._engulfing_en_cours
        await bot._engulfing_veille
        assert bot._en_fond == {}

    asyncio.run(deroule())
    assert arguments == {"engulfing": ["essai"], "engulfing1": ["essai"]}
    assert documents == ["engulfing1_cases.csv", "engulfing_cases.csv"]
    textes = [t for _, t in client.envoyes]
    assert any(t.startswith("⚡ Essai technique lancé (version abc1234")
               for t in textes)
    assert any("déjà en cours" in t and "3/20 paires" in t for t in textes)
