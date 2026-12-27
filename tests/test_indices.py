"""
/indices (recherche isolée) : le gel, le rejeu rapide contre la stratégie, les
entrées contre celles de la course (à chacun de ses réglages, et sur
l'englobante du mode strict), aucune mesure qui lise le futur, le suivi d'une
entrée, les épreuves sur du hasard et sur un effet caché, l'échéance, une passe
de bout en bout en lecture seule, toutes les bases, et la commande.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import math
import random
import shutil
from array import array
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from maxprofit.apprentissage import etude_micro as em
from maxprofit.apprentissage import passe
from maxprofit.apprentissage import rejeu_rapide as rr
from maxprofit.core.market_view import SequenceMarketView
from maxprofit.core.types import Candle, Direction, Signal
from maxprofit.execution.journal import JournalExecution
from maxprofit.live import indices as ind
from maxprofit.live.plan_demo import (
    CoursePlanDemo, dans_la_plage_de_calibration, englobante_m1)
from maxprofit.store.db import open_read_only, open_read_write
from maxprofit.strategies.zone_h1 import ZoneH1
from tests.test_engulfing import Espion
from tests.test_plan_demo import CourtierFactice, LecteurFactice, _plan

RACINE = Path(__file__).resolve().parents[1]
T0 = ind.DEBUT
PAIRES = ["EURUSD_otc", "GBPUSD_otc", "EURGBP_otc"]


@pytest.fixture(autouse=True)
def _sans_postgres(monkeypatch):
    for nom in ("DATABASE_URL", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"):
        monkeypatch.delenv(nom, raising=False)


def _marche(graine: int, n: int, prix: float = 1.1) -> list[tuple]:
    """Des bougies au hasard autour d'un prix, d'amplitude voisine de la
    tolérance des zones (beaucoup de contacts), avec des minutes absentes et
    des coupures."""
    r = random.Random(graine)
    pas = prix * 2e-5
    p, decalage, lignes = prix, 0, []
    for i in range(n):
        if r.random() < 0.0004:
            decalage += r.choice((1, 1, r.randrange(5, 90)))
        ticks = [round(p := p + r.gauss(0, pas) - (p - prix) * 2e-3, 5)
                 for _ in range(12)]
        lignes.append((T0 + 60 * (i + decalage), ticks[0], max(ticks),
                       min(ticks), ticks[-1], 12))
    return lignes


def _garde(bougies) -> bool:
    return dans_la_plage_de_calibration(0.02, bougies)


# --------------------------------------------------------------------------- #
# Le gel et l'isolation
# --------------------------------------------------------------------------- #

def test_le_gel_tient():
    doc = json.loads((RACINE / "docs" / "preinscription_indices.json")
                     .read_text(encoding="utf-8"))
    assert doc == ind.PARAMETRES
    assert em.empreinte(ind.PARAMETRES) == ind.EMPREINTE
    autre = json.loads(json.dumps(ind.PARAMETRES))
    autre["mesures"]["liste"].pop()
    with pytest.raises(ValueError):
        em.exiger_le_gel(autre, ind.EMPREINTE)
    assert set(ind.CLES) == set(ind.LIBELLES) and len(ind.CLES) == 91
    assert ind.OUI_NON <= set(ind.CLES)
    assert not any("heure_utc" in cle or "paire" == cle for cle in ind.CLES)
    assert ind.ECHEANCES == (5, 10, 15, 20, 30, 45, 60)
    assert ind.ECHEANCES[ind.QUINZE] == 15


def test_le_module_est_isole():
    for fichier in ("live/indices.py", "apprentissage/passe.py",
                    "apprentissage/rejeu_rapide.py"):
        source = (RACINE / "maxprofit" / fichier).read_text(encoding="utf-8")
        importes = {n.module for n in ast.parse(source).body
                    if isinstance(n, ast.ImportFrom)}
        for interdit in ("maxprofit.execution", "maxprofit.collect",
                         "maxprofit.live.plan_demo", "maxprofit.hosting"):
            assert not any(str(m).startswith(interdit) for m in importes)
        for mot in ("INSERT", "UPDATE ", "DELETE", "upsert", "insert_"):
            assert mot not in source, (fichier, mot)


# --------------------------------------------------------------------------- #
# Les entrées sont celles de la course
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("graine, n", [
    (8, 2000),     # une coupure, et deux zones jouables à la même bougie
    (282, 1500)])  # une zone jouée à la 240e et dernière bougie de sa vie
def test_le_rejeu_rapide_trouve_les_contacts_de_la_strategie(graine, n):
    """Bougie par bougie, contre `ZoneH1.evaluer` : chaque contact, dans le
    sens de la tendance H1 ou contre elle, son niveau et ses compteurs."""
    lignes = _marche(graine, n)
    bougies = [Candle("EURUSD_otc", 60, *l, True) for l in lignes]
    strategie, attendus = ZoneH1(), []
    vue = SequenceMarketView("EURUSD_otc", bougies, 0)
    while vue.advance():
        e = strategie.evaluer(vue)
        conditions = {c.nom: c for c in e.conditions}
        fenetre = vue.candles(300)
        ts = fenetre[-1].ts_sec
        if e.direction_envisagee is None or not _garde(fenetre[-60:]) or \
                fenetre[0].ts_sec < ts - 18000:
            continue
        attendus.append((
            ts, e.direction_envisagee is Direction.CALL,
            e.features["niveau"], conditions["zone_vivante_touchee"].valeur,
            conditions["zone_pas_encore_jouee"].valeur,
            conditions["sens_aligne_sur_h1"].validee))
    s = rr.Serie(lignes)
    trouves = [(s.ts[x.i], x.call, x.niveau, x.touches, x.offertes,
                x.dans_la_tendance) for x in rr.contacts_jouables(s, _garde)]
    assert trouves == attendus
    assert len(attendus) > 40
    assert {a[1] for a in attendus} == {a[5] for a in attendus} == {True,
                                                                    False}


def _troue(lignes: list[tuple]) -> list[tuple]:
    """Le même marché, où il manque trois fois la minute d'après un signal,
    alors que la suivante aurait englobé la bougie du signal."""
    s = rr.Serie(lignes)
    otees = [x.i + 1 for x in rr.contacts_jouables(s, _garde)
             if x.dans_la_tendance and englobante_m1(
                 x.call, *s.bougies(x.i + 2, x.i + 3), *s.bougies(x.i, x.i + 1))
             and ind.cassure_au_signal(s, x) == 0.0][:3]
    assert len(otees) == 3
    return [l for k, l in enumerate(lignes) if k not in otees]


@pytest.mark.parametrize("mode", [*ind.ENTREES, ind.STRICT])
def test_les_entrees_sont_celles_de_la_course(mode, tmp_path, monkeypatch):
    """Bougie par bougie, contre `_confirmer_en_m1`, à chacun de ses réglages.
    27/12 : réglée sur « 0 », la course entrait dès le signal, et l'étude
    rejouait l'attente d'une bougie."""
    strict = mode == ind.STRICT
    monkeypatch.setenv("CONFIRMATION_M1", "suivante" if strict else mode)
    c = CoursePlanDemo(LecteurFactice(), CourtierFactice([]),
                       JournalExecution(tmp_path / "x.db", campagne="x"),
                       _plan(), ("EURUSD_otc",))
    c._renfort_actif = strict
    lignes = _troue(_marche(9, 25000))
    s = rr.Serie(lignes)
    signaux = [x for x in rr.contacts_jouables(s, _garde)
               if x.dans_la_tendance]
    par_bougie = {x.i: x for x in signaux}
    bougies = [Candle("EURUSD_otc", 60, *l, True) for l in lignes]
    attendues = []
    for k in range(300, len(bougies)):
        x = par_bougie.get(k)
        maintenant = (bougies[k].ts_sec + 60) * 1000
        signal = x and Signal(
            pair="EURUSD_otc", decided_at_ms=maintenant, expiry_sec=900,
            direction=Direction.CALL if x.call else Direction.PUT,
            features={"niveau": x.niveau}, reason="zone")
        joue = c._confirmer_en_m1("EURUSD_otc", signal, bougies[k - 99:k + 1],
                                  SimpleNamespace(now_ms=maintenant))
        if joue is not None:
            attendues.append((k, joue.direction is Direction.CALL,
                              joue.features["niveau"]))
    entrees = list(ind.entrees(s, signaux, mode))
    assert [(k, x.call, x.niveau) for x, k in entrees] == attendues
    assert len(attendues) > (15 if strict else 60)
    assert {k - x.i for x, k in entrees} == {
        "0": {0}, "meme": {0}, "suivante": {1}, "2": {1, 2}}.get(
            mode, {1, 2, 3})


# --------------------------------------------------------------------------- #
# Rien ne lit le futur
# --------------------------------------------------------------------------- #

def _toutes(marches, mode: str = "0") -> list[ind.Cas]:
    cas, prix = [], []
    for rang, lignes in enumerate(marches):
        s = rr.Serie(lignes)
        payouts = [(T0 - 60, 92.0)] + [
            (T0 + 7200 * k + 100 * rang, 84.0 + 2 * ((k + rang) % 5))
            for k in range(100)]
        cas += ind.cas_de_la_paire(rang, s, payouts, _garde, lambda: None,
                                   mode)
        colonne = array("f", [math.nan]) * 20000
        for ts, c in zip(s.ts, s.c):
            colonne[(ts - T0) // 60] = c
        prix.append(colonne)
    cas.sort(key=lambda c: (c.ts, c.paire))
    ind.croiser(cas, [c for c in cas if not c.strict], PAIRES, prix, T0,
                lambda: None)
    return cas


@pytest.fixture(scope="module")
def marches():
    return [_marche(20 + k, 7000, prix=1.1 + 0.2 * k) for k in range(3)]


@pytest.fixture(scope="module")
def toutes(marches):
    return _toutes(marches)


def test_aucune_mesure_ne_lit_le_futur(marches, toutes):
    """Le marché change du tout au tout après une minute : rien de ce qui a
    été mesuré avant elle ne bouge."""
    coupe = T0 + 60 * 5500
    autres = []
    for k, lignes in enumerate(marches):
        avant = [l for l in lignes if l[0] < coupe]
        suite = _marche(90 + k, 1000, prix=avant[-1][4] * 1.02)
        autres.append(avant + [(coupe + ts - T0, *reste)
                               for ts, *reste in suite])
    refaites = {(c.ts, c.paire, c.joue, c.strict): c for c in _toutes(autres)}
    comparees = 0
    for c in toutes:
        if c.ts > coupe:
            break
        autre = refaites.get((c.ts, c.paire, c.joue, c.strict))
        if autre is None:           # son issue tombe après la coupure
            assert c.ts > coupe - 900
            continue
        assert repr(c.m) == repr(autre.m) and c.avant == autre.avant
        comparees += 1
    assert comparees > 120 and any(c.ts > coupe for c in toutes)
    # Presque toutes les mesures ont été vues, trois jours en arrière compris.
    vues = {cle for c in toutes for cle in ind.CLES
            if c.mesure(cle) == c.mesure(cle)}
    assert set(ind.CLES) - vues <= {"week_end"}


def _brut(lignes, x, e, payouts) -> dict[str, float]:
    """Une partie des mesures nouvelles, relues sans les fonctions de `passe`,
    à la minute exacte."""
    vues = lignes[:e + 1]
    ts, close = vues[-1][0], vues[-1][4]
    sens = 1 if x.call else -1
    a = sum(l[2] - l[3] for l in vues[-60:]) / 60
    prix = {l[0]: l[4] for l in vues}
    b = {"zone_age": (ts - lignes[x.creation][0]) / 60}
    for nom, minutes in (("elan_1h", 60), ("elan_4h", 240),
                         ("elan_24h", 1440), ("elan_3j", 4320)):
        if ts - 60 * minutes in prix:
            b[nom] = (close - prix[ts - 60 * minutes]) * sens / a
    for nom, minutes in (("place_1h", 60), ("place_4h", 240),
                         ("place_24h", 1440), ("place_3j", 4320)):
        fen = [l for l in vues if l[0] > ts - 60 * minutes]
        if len(fen) >= 0.8 * minutes:
            haut, bas = max(l[2] for l in fen), min(l[3] for l in fen)
            place = (close - bas) / (haut - bas)
            b[nom] = place if x.call else 1 - place
            if minutes == 1440:
                b["derriere_24h"] = abs(
                    x.niveau - (bas if x.call else haut)) / a
    apres = lignes[x.creation + 1:x.creation + 13]
    b["depart_creation"] = max((l[2] - x.niveau if x.call
                                else x.niveau - l[3]) for l in apres) / a
    ronds = [0.005 * k for k in range(1000)]
    b["rond_zone"] = min(abs(x.niveau - r) for r in ronds) / a
    b["rond_devant"] = (min(r - close for r in ronds if r > close) if x.call
                        else min(close - r for r in ronds if r < close)) / a
    contre = [max(0.0, (l[1] - l[4]) * sens / a) for l in vues[-60:]]
    b["contre_max_15"], b["contre_max_60"] = max(contre[-15:]), max(contre)
    c = [l[4] for l in vues[-301:]]
    b["vr5_300"] = (sum((c[k] - c[k - 5]) ** 2 for k in range(5, 301)) / 296
                    / 5 / (sum((c[k] - c[k - 1]) ** 2
                               for k in range(1, 301)) / 300))
    b["efficacite_60"] = abs(c[-1] - c[-61]) / sum(
        abs(c[k] - c[k - 1]) for k in range(-60, 0))
    fermetures = {}
    for l in vues:
        fermetures[l[0] // 3600] = l[4]
    if (ts + 60) % 3600:
        del fermetures[ts // 3600]
    f = [fermetures[h] for h in sorted(fermetures)][-7:]
    if len(f) == 7:
        b["heures_pour"] = sum((v - u) * sens > 0 for u, v in zip(f, f[1:]))
    connus = [p for p in payouts if p[0] <= ts + 60]
    b["payout"] = connus[-1][1]
    b["payout_stable"] = min(1440, (ts + 60 - connus[-1][0]) / 60)
    b["payout_remonte"] = connus[-1][1] - min(
        [p for t, p in connus if t > ts + 60 - 3600]
        + [[p for t, p in connus if t <= ts + 60 - 3600][-1]])
    return b


def test_les_mesures_contre_une_relecture_brute_arretee_a_l_entree():
    """Sur un marché coupé juste après la bougie d'entrée, `passe` rend les
    mêmes mesures : aucune ne lit la bougie d'après."""
    lignes = _marche(3, 7000)
    s = rr.Serie(lignes)
    payouts = [(T0 + 3333 * k - 60, 84.0 + k * 7 % 9) for k in range(130)]
    cassees = []
    trouves = rr.contacts_jouables(s, _garde, cassees=cassees)
    cassees.sort()
    jouees = [y for mode, pas in ((ind.STRICT, 1), ("suivante", 3), ("0", 6))
              for y in list(ind.entrees(s, trouves, mode))[::pas]]
    comparees = 0
    for x, e in jouees:
        m, a, nouveau, ancien = passe.mesures(s, x, e, payouts, cassees)
        coupee = rr.Serie(lignes[:e + 1])
        avant = []
        rr.contacts_jouables(coupee, _garde, cassees=avant)
        assert passe.mesures(
            coupee, x, e, [p for p in payouts if p[0] <= s.ts[e] + 60],
            sorted(avant)) == (m, a, nouveau, ancien)
        for cle, v in _brut(lignes, x, e, payouts).items():
            if cle.startswith("place") and v in (0, 1) and cle not in m:
                continue
            assert m[cle] == pytest.approx(v, abs=1e-6), (cle, x)
            comparees += 1
    assert len(jouees) > 25 and comparees > 500


def test_les_resultats_passes_n_entrent_que_connus(toutes):
    """Contre une relecture brute, sans cumuls ni bissections."""
    reference = [c for c in toutes if not c.strict]
    for c in toutes[::7]:
        connus = [x for x in reference if x.ts <= c.ts - 900]
        siens = [x for x in connus if x.paire == c.paire]
        jour = [x.net for x in siens if x.ts >= c.ts - 86400]
        attendu = {
            "dernier_net": jour[-1] if jour else math.nan,
            "nets_24h": sum(jour) / len(jour) if len(jour) > 2 else math.nan,
            "nets_paire": (sum(x.net for x in siens) / len(siens)
                           if len(siens) > 19 else math.nan),
            "n_24h": sum(x.paire == c.paire and
                         c.ts - 86400 < x.ts < c.ts for x in reference),
            "meme_moment": sum(x.paire != c.paire and
                               c.ts - 600 < x.ts <= c.ts for x in reference)}
        recents = [x.net for x in connus if x.ts >= c.ts - 900 - 7200]
        attendu["nets_2h_tous"] = (sum(recents) / len(recents)
                                   if len(recents) > 4 else math.nan)
        for cle, v in attendu.items():
            assert c.mesure(cle) == pytest.approx(v, abs=1e-5, nan_ok=True), \
                (cle, c.ts)


def test_les_devises_se_lisent_dans_le_bon_sens():
    # EURUSD monte avec l'euro (EURGBP) et baisse avec le dollar fort ;
    # GBPUSD qui monte affaiblit le dollar : il pousse EURUSD.
    autres = ind.voisines([*PAIRES, "USDJPY_otc", "AUDCAD_otc", "OR_otc"])
    assert autres[0] == [(1, 1), (2, 1), (3, -1)]
    assert autres[2] == [(0, 1), (1, -1)]
    assert autres[4] == autres[5] == []
    monte = array("f", [1 + 1e-4 * k for k in range(100)])
    plat = array("f", [1.0] * 100)
    assert ind.force([plat, monte, plat], [(1, 1)], 80, 15) > 0
    assert ind.force([plat, monte, plat], [(1, -1)], 80, 15) < 0
    assert ind.force([plat, monte, plat], [], 80, 15) is None
    assert ind.force([plat, monte, plat], [(1, 1)], 40, 15) is None
    # GBPUSD monte jusqu'à l'entrée puis s'effondre : une vente d'EURUSD a le
    # dollar contre elle, et rien de ce qui suit l'entrée ne compte.
    monte[81] = 0.5
    for call in (True, False):
        c = _cas(0, 1.0)
        c.ts, c.call = T0 + 60 * 81, call
        ind.croiser([c], [], PAIRES, [plat, monte, plat], T0, lambda: None)
        assert (c.mesure("devises_15") > 0) is call
        assert (c.mesure("devises_60") > 0) is call


# --------------------------------------------------------------------------- #
# Ce qui suit l'entrée
# --------------------------------------------------------------------------- #

def _serie(points, trou: int | None = None) -> rr.Serie:
    """Une bougie plate par point (écarts en amplitudes de 0,001) ; celle de
    l'entrée a de longues mèches, qui ne comptent pas dans la suite."""
    return rr.Serie([(T0 + 60 * k, p := 1.1 + 0.001 * x,
                      p + 0.009 * (not k), p - 0.009 * (not k), p, 5)
                     for k, x in enumerate(points) if k != trou])


@pytest.mark.parametrize("call", [True, False])
def test_le_suivi_d_une_entree(call):
    s = 1 if call else -1
    points = [0.0] + [s * p for p in
                      [0.5, -0.4, 1.0, 1.5, 2.0] + [2.5] * 25 + [-4] * 30]
    r = ind.suite(_serie(points), 0, call, 0.001, 1.1 + s * 0.0015,
                  1.1 + s * 0.0030)
    assert list(r["nets"]) == pytest.approx(
        [2.0, 2.5, 2.5, 2.5, 2.5, -4, -4], abs=1e-3)
    assert r["pour"] == pytest.approx(2.5, abs=1e-6)
    assert r["contre"] == pytest.approx(0.4, abs=1e-6)
    assert r["touche"] == 4 and r["touche_ancienne"] == -60
    # Sans nouvelle résistance, rien à toucher ; un trou arrête le suivi.
    r = ind.suite(_serie(points, trou=20), 0, call, 0.001, None,
                  1.1 + s * 0.0030)
    assert math.isnan(r["touche"]) and r["touche_ancienne"] == -19
    assert r["pour"] == pytest.approx(2.5, abs=1e-6)
    r = ind.suite(_serie(points, trou=10), 0, call, 0.001, None, None)
    assert math.isnan(r["pour"]) and r["nets"][2] == pytest.approx(2.5, abs=1e-3)
    assert ind.suite(_serie(points, trou=15), 0, call, 0.001, None, None) \
        is None, "pas de clôture à 15 minutes : pas d'issue"


def _cas(k: int, net: float, *, paire: int = 0, joue=True, strict=False,
         pour: float = 2.0, contre: float = 2.0, touche: float = -60.0,
         **mesures) -> ind.Cas:
    """Le k-ième contact, un toutes les 20 minutes."""
    m = array("f", [math.nan]) * len(ind.CLES)
    for cle, v in mesures.items():
        m[ind.RANG[cle]] = v
    return ind.Cas(
        paire=paire, ts=T0 + 1200 * k, call=True, joue=joue, strict=strict,
        prix=1.1, niveau=1.1, amplitude=0.0004, m=m,
        avant=array("f", [0.0]) * 90, nets=array("f", [net]) * 7,
        apres=array("f", [net]) * 60, pour=pour, contre=contre, touche=touche,
        touche_ancienne=math.nan)


def test_une_perte_a_l_oppose_et_son_miroir():
    assert _cas(0, -3.5, pour=0.9, contre=3.0).oppose
    assert not _cas(0, -3.5, pour=1.0, contre=3.0).oppose
    assert not _cas(0, -2.5, pour=0.9, contre=2.9).oppose
    assert not _cas(0, 1.0, pour=0.9, contre=3.0).oppose
    assert _cas(0, 3.5, contre=0.9, pour=3.0).tout_droit
    assert not _cas(0, -3.5, contre=0.9, pour=3.0).tout_droit
    assert _cas(0, 9.0).net == 4 and _cas(0, -9.0).net == -4


# --------------------------------------------------------------------------- #
# Les épreuves
# --------------------------------------------------------------------------- #

def test_l_erreur_type_compte_les_blocs():
    r = random.Random(1)
    # Des jours entiers identiques : autant dire un seul tirage par jour.
    jours = [r.gauss(0, 1) for _ in range(40)]
    cas = [_cas(k, jours[k // 72]) for k in range(72 * 40)]
    m, erreur = ind.moyenne([c.net for c in cas], cas)
    assert erreur == pytest.approx(
        (sum((j - m) ** 2 for j in jours)) ** 0.5 / 40, rel=1e-5)
    ecart, erreur = ind.difference([c.net for c in cas],
                                   [k % 2 == 0 for k in range(len(cas))], cas)
    assert ecart == pytest.approx(0) and erreur == pytest.approx(0, abs=1e-9)
    # Les tables de Student, à 40, 10, 3 et 1 degrés de liberté.
    for n, t, p in ((40, 2.021, 0.025), (40, 3.307, 0.001),
                    (10, 2.228, 0.025), (10, -2.228, 0.975),
                    (3, 3.182, 0.025), (1, 12.706, 0.025)):
        assert ind.hasard(t, 1.0, [_cas(72 * k, 1.0) for k in range(n + 1)]) \
            == pytest.approx(p, rel=2e-3)
    assert ind.hasard(1.0, 0.0, cas) == ind.hasard(1.0, 1.0, cas[:3]) == 1.0


def test_les_tranches():
    assert ind.tranches([0.0] * 50 + [1.0] * 50) == [
        (-math.inf, 1.0), (1.0, math.inf)]
    assert ind.tranches([0.0] * 99 + [1.0] * 2) == [(-math.inf, 1.0)], \
        "moins de 5 % des contacts : laissée"
    assert ind.tranches([float(k) for k in range(90)]) == [
        (-math.inf, 30.0), (30.0, 60.0), (60.0, math.inf)]
    assert ind.tranches([0.0] * 60 + [float(k) for k in range(1, 31)]) == [
        (0.0, 1.0), (1.0, math.inf)]


def _echantillon(effet: float, graine: int = 3, n: int = 3000
                 ) -> list[ind.Cas]:
    """Douze mesures au hasard ; quand `elan_30m` est sous −0,5, le prix part
    contre le trade de `effet` amplitudes de plus."""
    r = random.Random(graine)
    cas = []
    for k in range(n):
        m = {cle: r.gauss(0, 1) for cle in ind.CLES[:12]}
        net = r.gauss(0, 2.7) - effet * (m["elan_30m"] < -0.5)
        cas.append(_cas(k, net, paire=k % 3, pour=max(0.0, net),
                        contre=max(0.0, -net), **m))
        cas[-1].avant = array("f", [m["elan_30m"]] * 90)
    return cas


def test_un_effet_cache_est_trouve_et_le_hasard_ne_l_est_pas():
    r = ind.analyser(_echantillon(1.2), [], lambda: None)
    premier = r["indices"][0]
    assert premier["cle"] == "elan_30m" and premier["retenue"]
    assert premier["de"] == -math.inf and premier["a"] < 0
    assert premier["dedans"]["taux"] < 0.42 < 0.47 < premier["dehors"]["taux"]
    assert premier["dedans"]["opposes"] > premier["dehors"]["opposes"]
    assert [l["cle"] for l in r["indices"] if l["retenue"]] == ["elan_30m"]
    assert len(r["indices"]) == 12
    e = r["epreuves"]
    assert e["note", "envers"]["retenue"] and \
        e["note", "envers"]["taux"] > 0.55
    assert e["ressemblance", "envers"]["taux"] > 0.55
    assert not e["note", "haut"]["retenue"]

    r = ind.analyser(_echantillon(0.0), [], lambda: None)
    assert not any(l["retenue"] for l in r["indices"])
    assert not any(e["retenue"] for e in r["epreuves"].values())
    assert not r["echeances"]["choisie"]["retenue"]


def test_la_note_est_la_regression_penalisee():
    """Contre une descente de gradient sur la même erreur, sans matrices."""
    cas = _echantillon(1.2, n=600)
    note = ind.Note(cas, lambda: None)
    x = [note._centrer(c.m)[:12] for c in cas]
    y = [c.net - note.base for c in cas]
    w = [0.0] * 12
    for _ in range(60):
        restes = [sum(map(float.__mul__, w, l)) - v for l, v in zip(x, y)]
        for j in range(12):
            pente = sum(q * l[j] for q, l in zip(restes, x)) / len(x) \
                + note.penalite * w[j]
            w[j] -= pente / (1.5 + note.penalite)
    assert note.poids[:12] == pytest.approx(w, abs=1e-3)
    assert not any(note.poids[12:]), "une mesure absente ne pèse rien"
    # Et sa pénalité est celle qui prédit le mieux chaque cinquième des jours
    # par les quatre autres.
    jours = sorted({c.ts // 86400 for c in cas})
    pli = [5 * jours.index(c.ts // 86400) // len(jours) for c in cas]

    def erreur(penalite: float) -> float:
        total = 0.0
        for q in range(5):
            dehors = [k for k, p in enumerate(pli) if p != q]
            a = [[sum(x[k][i] * x[k][j] for k in dehors)
                  + (i == j) * penalite * len(dehors) for j in range(12)]
                 for i in range(12)]
            w = em._resoudre(a, [sum(x[k][i] * y[k] for k in dehors)
                                 for i in range(12)])
            total += sum((y[k] - sum(map(float.__mul__, w, x[k]))) ** 2
                         for k, p in enumerate(pli) if p == q)
        return total
    assert note.penalite == min(ind.PENALITES, key=erreur) != 30
    assert max(range(12), key=lambda j: note.poids[j]) == \
        ind.RANG["elan_30m"]


def test_la_ressemblance_ne_lit_que_des_graphiques_finis():
    cas = [_cas(k, 1.0 if k % 2 else -1.0) for k in range(400)]
    for k, c in enumerate(cas):
        c.avant = array("f", [5.0 if k % 2 else -5.0] * 90)
    v = ind.ressemblances(cas, 200, lambda: None)
    assert v[0] == -1.0 and v[1] == 1.0, "les 50 plus proches sont du même type"
    # Deux contacts à moins de 15 minutes : l'issue du premier est inconnue.
    voisins = [_cas(0, 4.0), _cas(0, -4.0)]
    voisins[1].ts += 899
    assert ind.ressemblances(voisins, 1, lambda: None) == [0.0]
    voisins[1].ts += 1
    assert ind.ressemblances(voisins, 1, lambda: None) == [4.0]


def test_une_egalite_n_est_ni_gagnee_ni_perdue():
    cas = [_cas(k, (1.0, -1.0, 0.0)[k % 3]) for k in range(600)]
    e = ind.eprouver(cas, lambda c: c.nets[ind.QUINZE])
    assert e["n"] == 400 and e["taux"] == 0.5
    assert ind.eprouver(cas[:200], lambda c: c.nets[0])["n"] == 134
    assert ind.eprouver(cas[:140], lambda c: c.nets[0])["taux"] is None


def test_le_mode_strict_se_juge_a_part():
    r = random.Random(2)
    strictes = [_cas(k, 1.0 if r.random() < p else -1.0, joue=joue,
                     strict=True, paire=k % 3)
                for k in range(600)
                for joue, p in (((True, 0.62), (False, 0.5))[k % 2],)]
    e = ind.mode_strict(strictes)
    assert e["course"]["retenue"] and e["course"]["n"] == 300
    assert not e["contre"]["retenue"]


def test_l_echeance_selon_la_distance():
    def a(d):
        return _cas(0, 1.0, **({} if d is None else
                               {"reste_a_atteindre": d}))
    distances = (0.5, 1.69, 1.7, 2.49, 2.5, 9.0, None)
    assert [ind.adaptee(a(d)) for d in distances] == [15, 15, 30, 30, 60, 60,
                                                      60]
    assert [ind.courte(a(d)) for d in distances] == [5, 5, 10, 10, None, None,
                                                     None]
    assert [ind.classe(a(d)) for d in (1.0, 2.0, 3.0, 4.0, None)] == [
        0, 1, 2, 3, None]
    # Touchée à 10 min ; jamais en 60 min ; suivie 20 min seulement ; sans
    # résistance.
    cas = [_cas(0, 1.0, touche=t) for t in (10.0, -60.0, -20.0, math.nan)]
    assert ind.part_touchee(cas, 5) == 0
    assert ind.part_touchee(cas, 15) == pytest.approx(1 / 3)
    assert ind.part_touchee(cas, 30) == pytest.approx(1 / 2)
    assert ind.part_touchee(cas[3:], 30) is None


def test_l_echeance_choisie_sur_la_premiere_moitie_se_juge_sur_la_seconde():
    r = random.Random(4)

    def moitie(debut: int, bonne: int) -> list[ind.Cas]:
        cas = []
        for k in range(debut, debut + 700):
            c = _cas(k, 0.0, reste_a_atteindre=1.0)
            c.nets = array("f", [
                1.0 if r.random() < (0.65 if q == bonne else 0.5) else -1.0
                for q in range(7)])
            cas.append(c)
        return cas
    e = ind.echeances(moitie(0, 4), moitie(700, 4))
    assert e["minutes"] == 30 and e["choisie"]["retenue"]
    assert not e["adaptee"]["retenue"], "15 min ici, qui ne gagne pas"
    assert not e["courte"]["retenue"], "ni 5 min"
    e = ind.echeances(moitie(0, 4), moitie(700, 2))
    assert e["minutes"] == 30 and not e["choisie"]["retenue"]
    assert e["adaptee"]["retenue"]
    assert len(e["table"]) == 7 * (2 + len(ind.CLASSES))
    # Proche : 5 min gagne, et les mêmes contacts à 15 min non.
    e = ind.echeances(moitie(0, 4), moitie(700, 0))
    assert e["courte"]["retenue"] and e["courte"]["n"] == 700
    assert e["courte_a_15"]["taux"] < 0.55 < e["courte"]["taux"]
    # De 1,7 à 2,5, 10 min ; plus loin, ou sans résistance, hors de l'épreuve.
    apres = moitie(700, 1)
    for k, c in enumerate(apres):
        c.m[ind.RANG["reste_a_atteindre"]] = (2.0, 3.0, math.nan)[k % 3]
    e = ind.echeances(moitie(0, 4), apres)
    assert e["courte"]["n"] == e["courte_a_15"]["n"] == 234
    assert e["courte"]["taux"] > 0.55


def test_le_tableau_des_echeances_tient_dans_l_ecran():
    cas = [_cas(k, 1.0, reste_a_atteindre=d, touche=t) for k, (d, t) in
           enumerate([(1.0, 4.0), (1.0, 12.0), (3.0, -60.0)] * 40)]
    sans = [_cas(k, 1.0, touche=math.nan) for k in range(120)]
    texte = ind._table_des_echeances(ind.echeances(cas, sans)["table"])
    lignes = texte.removeprefix("<pre>").removesuffix("</pre>").splitlines()
    assert max(map(len, lignes)) <= 42
    assert "moins de 1,7   50  50 100 100 100" in lignes
    assert "2,5 à 4         0   0   0   0   0" in lignes
    assert not any(l.startswith("1,7 à 2,5") for l in lignes), "aucun contact"
    vide = lignes.index("")
    assert not any(l.startswith("aucune") for l in lignes[:vide])
    assert any(l.startswith("aucune") for l in lignes[vide:])
    assert lignes[vide + 1] == "gagnés à         5   10   15   30   60 min"


def test_une_tranche_se_dit_en_francais():
    inf = math.inf
    assert ind.decrire("elan_30m", -inf, -3.14159) == \
        "élan des 30 dernières minutes sous −3,14"
    assert ind.decrire("elan_30m", 2, inf) == \
        "élan des 30 dernières minutes à 2 ou plus"
    assert ind.decrire("elan_30m", -1, 0.5) == \
        "élan des 30 dernières minutes de −1 à 0,5"
    assert ind.decrire("week_end", -inf, 1.0) == "week-end : non"
    assert ind.decrire("week_end", 1.0, inf) == "week-end : oui"


# --------------------------------------------------------------------------- #
# De bout en bout, en lecture seule
# --------------------------------------------------------------------------- #

JOURS = 8
FIN = T0 + JOURS * 86400


@pytest.fixture(scope="module")
def bases(tmp_path_factory):
    dossier = tmp_path_factory.mktemp("indices")
    active, releve = dossier / "active.db", dossier / "releve.db"
    conn = open_read_write(active)
    for k, paire in enumerate(PAIRES):
        conn.executemany(
            "INSERT INTO candles VALUES (?,60,?,?,?,?,?,?,1)",
            [(paire, *l) for l in _marche(40 + k, JOURS * 1440 + 600,
                                          prix=1.1 + 0.2 * k)])
        conn.executemany(
            "INSERT INTO payouts (ts_sec, pair, payout_pct, is_open) VALUES "
            "(?,?,?,1)", [(T0 - 60 + 40000 * q, paire, 92 - q % 3)
                          for q in range(18)])
    conn.commit()
    conn.close()
    shutil.copy(active, releve)
    return {"relève": releve, "active": active}


def _passer(bases, mode: str = "0", enveloppe=lambda nom, conn: conn,
            **options):
    """`bases` : les fichiers, par nom."""
    empreintes = [hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in bases.values()]
    ouvertes = {nom: open_read_only(p) for nom, p in bases.items()}
    espions = {nom: Espion(enveloppe(nom, c)) for nom, c in ouvertes.items()}
    try:
        rapport, fichiers = ind.etude(
            espions, SimpleNamespace(confirmation_m1=mode),
            maintenant=FIN + 3600, respirer=lambda: None, version="abc1234",
            **options)
    finally:
        for c in ouvertes.values():
            c.close()
    assert [hashlib.sha256(p.read_bytes()).hexdigest()
            for p in bases.values()] == empreintes, "rien n'est écrit"
    bornes = [b for e in espions.values() for b in e.bornes]
    assert T0 <= min(bornes) and max(bornes) <= FIN
    assert ind.avancement() is None
    return rapport, {n: c.decode("utf-8").splitlines()
                     for c, n, _ in fichiers}


@pytest.mark.parametrize("mode, entree", [("0", "signal"),
                                          ("suivante", "suivante")])
def test_passe_complete(bases, monkeypatch, mode, entree):
    monkeypatch.setattr(ind, "MOITIE_MIN", 40)
    rapport, fichiers = _passer(bases, mode)
    assert f"Entrée comme elle : {ind.ENTREES[mode]}." in rapport
    assert ("votre réglage CONFIRMATION_M1 = 0 la laisse de côté"
            in rapport) is ("la laisse de côté" in rapport) is (mode == "0")
    for morceau in ("Ce que le passé disait avant nos pertes",
                    f"{JOURS} jours de bougies, du 06/10 au 13/10, 3 paires",
                    "1. Les pertes parties à l'opposé", "En miroir",
                    "2. L'entrée du mode strict", "3. L'échéance",
                    "plus court quand elle est proche", "les mêmes à 15 min",
                    "refusées : 0", "Version : abc1234",
                    "Rien n'est appliqué à la course"):
        assert morceau in rapport, morceau
    assert "UTC" not in rapport and len(rapport) < 4000
    assert list(fichiers) == ["indices_signaux.csv", "indices_mesures.csv",
                              "indices_echeances.csv"]
    tete, *lignes = fichiers["indices_signaux.csv"]
    colonnes = tete.split(";")
    lignes = [dict(zip(colonnes, l.split(";"), strict=True)) for l in lignes]
    assert set(ind.CLES) < set(colonnes)
    assert {l["entree"] for l in lignes} == {entree, "englobante"}
    assert {l["joue_par_la_course"] for l in lignes} == {"oui", "non"}
    assert [l["entree_utc"] for l in lignes] == sorted(
        l["entree_utc"] for l in lignes)
    for l in lignes:
        avant, apres = l["avant"].split(), l["apres"].split()
        if l["joue_par_la_course"] == "non":
            assert avant == apres == [], "la moitié du poids du fichier"
            continue
        assert (len(avant), len(apres)) == (90, 60) and avant[-1] == "0"
        assert float(l["net_15"]) == pytest.approx(int(apres[14]) / 10,
                                                   abs=0.051)
    normales = [(l["paire"], l["entree_utc"]) for l in lignes
                if l["entree"] == entree]
    for l in lignes[-40:]:
        veille = (datetime.fromisoformat(l["entree_utc"])
                  - timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
        assert int(l["n_24h"]) == sum(
            p == l["paire"] and veille < t < l["entree_utc"]
            for p, t in normales)
    notees = [l for l in lignes if l["note"]]
    assert notees and all(l["ressemblance"] and l["entree"] == entree
                          for l in notees)
    # Dès le signal, sa cassure est déjà la mesure `cassure_m1`.
    assert any(l["cassure_au_signal"] for l in lignes
               if l["entree"] == entree) is (mode != "0")
    assert len(fichiers["indices_mesures.csv"]) > 60
    assert len(fichiers["indices_echeances.csv"]) == 1 + 7 * 6


def test_trop_peu_de_contacts_le_fichier_part_quand_meme(bases):
    rapport, fichiers = _passer(bases, "suivante")
    assert "Analyse impossible : trop peu de contacts" in rapport
    assert list(fichiers) == ["indices_signaux.csv"]
    assert len(fichiers["indices_signaux.csv"]) > 100


def _extrait(source: Path, cible: Path, otees: str) -> Path:
    """Une copie de la base, sans les lignes que `otees` désigne."""
    shutil.copy(source, cible)
    conn = open_read_write(cible)
    for table in ("candles", "payouts"):
        conn.execute(f"DELETE FROM {table} WHERE {otees}")
    conn.commit()
    conn.close()
    return cible


@pytest.fixture(scope="module")
def eparses(bases, tmp_path_factory):
    """Les jours comme en vrai : une base pleine arrêtée en plein 5e jour, et
    deux neuves où la fin a été recopiée, à partir du milieu du 4e."""
    dossier, tout = tmp_path_factory.mktemp("eparses"), bases["active"]
    neuve = _extrait(tout, dossier / "neuve.db", f"ts_sec < {T0 + 300000}")
    conn = open_read_write(neuve)
    # Un relevé périmé : celui de l'ancienne, plus récent, est le bon.
    conn.executemany(
        "INSERT INTO payouts (ts_sec, pair, payout_pct, is_open) VALUES "
        "(?,?,10,1)", [(T0 - 9000, paire) for paire in PAIRES])
    conn.commit()
    conn.close()
    return {"relève": neuve,
            "active": shutil.copy(neuve, dossier / "active.db"),
            "DATABASE_URL_NOVEMBRE": _extrait(
                tout, dossier / "pleine.db", f"ts_sec >= {T0 + 400000}")}


def test_les_bases_eparses_valent_une_base_entiere(bases, eparses):
    """27/12 : les deux bases neuves n'avaient que leurs sept derniers jours,
    et l'étude ne lisait qu'elles."""
    _, entiere = _passer({"active": bases["active"]})
    rapport, fichiers = _passer(eparses)
    assert fichiers == entiere
    tete, *lignes = entiere["indices_signaux.csv"]
    payout = tete.split(";").index("payout")
    assert {l.split(";")[payout] for l in lignes} == {"90", "91", "92"}
    assert ("relève 12 (lecture seule : SQLite (mode=ro)), active 0 (lecture "
            "seule : SQLite (mode=ro)), DATABASE_URL_NOVEMBRE 12 (") in rapport
    _, neuves = _passer({n: eparses[n] for n in ("relève", "active")})
    assert (len(neuves["indices_signaux.csv"])
            < 0.7 * len(entiere["indices_signaux.csv"]))


class _Lache:
    """Une base qui cesse de répondre après quelques requêtes."""

    def __init__(self, conn, reponses: int) -> None:
        self.conn, self.reponses = conn, reponses

    def execute(self, sql, *args):
        self.reponses -= 1
        if self.reponses < 0:
            raise OSError("connexion coupée")
        return self.conn.execute(sql, *args)


def test_une_base_qui_lache_se_remplace_ou_se_dit(bases, eparses):
    _, entiere = _passer({"active": bases["active"]})
    # Au onzième appel, en pleine lecture : l'active a les mêmes jours.
    laches = {}
    rapport, fichiers = _passer(
        eparses, enveloppe=lambda nom, c: laches.setdefault(
            nom, _Lache(c, 10 if nom == "relève" else 10 ** 9)),
        illisibles={"DATABASE_URL_OCTOBRE": "quota épuisé"})
    assert fichiers == entiere
    assert laches["relève"].reponses == -1, \
        "la redemander coûterait dix minutes à chaque fois"
    pied = rapport.partition("Bases (jours de bougies lus, toutes paires) : ")[2]
    assert pied.startswith("active ") and (
        "DATABASE_URL_OCTOBRE illisible (quota épuisé), relève illisible (a "
        "cessé de répondre). Gel") in pied
    with pytest.raises(OSError):
        _passer(eparses, enveloppe=lambda nom, c: _Lache(c, 5))


def test_l_avancement_suit_la_passe():
    import time as horloge
    maintenant = horloge.monotonic()
    ind._ETAT.update(debut=maintenant - 600, etape="paire EURUSD_otc",
                     faites=5, total=20, contacts=900,
                     debut_paires=maintenant - 300, rss_max=250.0)
    try:
        point = ind.avancement()
        assert "5/20 paires" in point and "900 entrées rejouées" in point
        assert "fin des paires dans ~15 min" in point and "250 Mo" in point
    finally:
        ind._ETAT.clear()
    assert ind.avancement() is None


def test_le_service_ouvre_toutes_les_bases_declarees(monkeypatch, tmp_path):
    from maxprofit.hosting import service
    from maxprofit.store import db, pool, postgres
    vus, ouvertes, fermees = [], [], []

    def faux(bases, course=None, *, illisibles, version=None):
        vus.append((list(bases), illisibles))
        return "🔎 Indices", []

    class Base:
        def __init__(self, url):
            ouvertes.append(url)
            if "bloquee" in url:
                raise postgres.PostgresIndisponible(
                    f"impossible : {postgres.REFUS_DEFINITIFS[0]}")
            if "morte" in url:
                raise OSError("aucune réponse")
            self.url = url

        def close(self):
            fermees.append(self.url)

    monkeypatch.setattr(ind, "etude", faux)
    monkeypatch.setattr(db, "open_read_only", lambda chemin: Base("active"))
    environ = {"DATABASE_URL": "postgres://neuve",
               pool.ENV_RELEVE: "postgres://releve"}
    declarees = [(nom, "postgres://" + url) for nom, url in (
        ("DATABASE_URL", "pleine"), ("DATABASE_URL_A", "neuve"),
        ("DATABASE_URL_B", "releve"), ("DATABASE_URL_C", "bloquee"),
        ("DATABASE_URL_D", "morte"))]

    def lancer(argument="", declarees=declarees, environ=environ):
        for liste in (vus, ouvertes, fermees):
            liste.clear()
        return service._indices("chemin", None, argument, declarees, environ,
                                Base)[0]

    assert lancer() == "🔎 Indices"
    assert vus == [(["relève", "active", "DATABASE_URL"], {
        "DATABASE_URL_C": "quota épuisé", "DATABASE_URL_D": "ne répond pas"})]
    # L'active et la relève ne s'ouvrent pas une seconde fois sous leur nom.
    assert ouvertes == ["postgres://releve", "active", "postgres://pleine",
                        "postgres://bloquee", "postgres://morte"]
    assert fermees == ["postgres://releve", "active", "postgres://pleine"]
    assert lancer("active") == "🔎 Indices" and vus == [(["active"], {})]
    # Sans rotation, les bases encore déclarées dans l'environnement.
    lancer(declarees=(), environ=environ | {
        "DATABASE_URL_VIEILLE": "postgres://pleine"})
    assert vus[0][0] == ["relève", "active", "DATABASE_URL_VIEILLE"]
    monkeypatch.setattr(db, "open_read_only", lambda chemin: Base("morte"))
    assert lancer("active") == ("🔎 Indices avant les pertes impossible : "
                                "aucune base ne répond")


def test_la_commande(tmp_path):
    from tests.test_telegram import (CHAT, INTRUS, FauxClient, _annuaire,
                                     _bot, _message)
    from maxprofit.hosting.telegram import COMMANDES
    assert "indices" in [nom for nom, _ in COMMANDES]
    client = FauxClient()
    documents = []

    async def envoyer_document(chat_id, contenu, nom, legende=""):
        documents.append(nom)

    client.envoyer_document = envoyer_document
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))
    arguments = []

    async def indices(argument):
        arguments.append(argument)
        await asyncio.sleep(0.2)
        return "rapport", [(b"a;b\n", "indices_signaux.csv", "")]

    bot._indices = indices
    bot._indices_avancement = lambda: "paire EURUSD_otc ; 3/20 paires"
    bot.premier_avancement_sec = bot.intervalle_avancement_sec = 0.05

    async def deroule():
        await bot._traiter(_message("/indices", chat=INTRUS)["message"])
        assert documents == []
        await bot._traiter(_message("/indices")["message"])
        await asyncio.sleep(0.01)
        await bot._traiter(_message("/indices")["message"])
        await bot._indices_en_cours
        await bot._indices_veille
        assert bot._en_fond == {}

    asyncio.run(deroule())
    assert arguments == [""] and documents == ["indices_signaux.csv"]
    assert any("déjà en cours" in t and "3/20 paires" in t
               for _, t in client.envoyes)
