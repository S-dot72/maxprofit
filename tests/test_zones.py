"""
Les nouvelles zones clés (recherche isolée) : le gel, la touche respectée,
le profil de temps passé au prix contre un calcul direct, les décisions
contre une relecture brute du protocole, des zones faites à la main, aucune
lecture du futur, les issues aux ticks à chaque échéance contre un recalcul
brut, les cases et les verdicts, l'isolation du module, une passe de bout
en bout en lecture seule, l'essai sans taux, et la commande.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import math
import random
import shutil
from collections import Counter
from pathlib import Path

import pytest

from maxprofit.apprentissage import etude_micro as em
from maxprofit.live import engulfing as en
from maxprofit.live import niveaux as nv
from maxprofit.live import zones as zn
from maxprofit.store.db import open_read_only, open_read_write
from tests.test_engulfing import FIN_DONNEES, Espion, _base, _chemins
from tests.test_imitation import _payout, _ticks_et_bougies

RACINE = Path(__file__).resolve().parents[1]
T0 = (zn.DEBUT + 10 * 86400) // 86400 * 86400
X, V = zn.EXPLORATION, zn.VALIDATION
TOL = zn.TOLERANCE


@pytest.fixture(autouse=True)
def _sans_postgres(monkeypatch):
    for nom in ("DATABASE_URL", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"):
        monkeypatch.delenv(nom, raising=False)


def test_le_gel_tient():
    doc = json.loads((RACINE / "docs" / "preinscription_zones.json")
                     .read_text(encoding="utf-8"))
    assert doc == zn.PARAMETRES
    assert em.empreinte(zn.PARAMETRES) == zn.EMPREINTE
    autre = json.loads(json.dumps(zn.PARAMETRES))
    autre["echeances_sec"] = [60, 300]
    with pytest.raises(ValueError):
        em.exiger_le_gel(autre, zn.EMPREINTE)
    assert zn.DEFINITIONS == ("Z1_4h", "Z1_24h", "Z2_w5", "Z2_w10")
    assert [zn.REGLAGES[d][1] for d in zn.DEFINITIONS] == (
        doc["Z1"]["fenetres_minutes"] + doc["Z2"]["fenetres_pique"])
    assert zn.ECHEANCES == (60, 300, 900) and len(zn.CASES) == 12
    assert TOL == 0.0002 and zn.N_CONTINU == 30
    assert (zn.ESPACEMENT_SEC, zn.PART_PROFIL, zn.VOISINS_NOEUD,
            zn.PART_NOEUD, zn.MEMOIRE_Z2_SEC) == (300, 0.8, 3, 0.05, 86400)
    assert zn.STATUTS[-1] == zn.JUGEE == "jugée"


# --------------------------------------------------------------------------- #
# La touche respectée
# --------------------------------------------------------------------------- #

def _b(k, o, h, l, c, depart=T0):
    return en.Bougie(depart + 60 * k, o, h, l, c)


def test_la_touche_respectee():
    L = 1.1
    t = L * TOL                                       # 0,00022
    # Venant d'en haut : clôture d'avant au-dessus de la bande, la mèche
    # entre dans la bande, la clôture reste au-dessus de son bas.
    s = nv.SerieU([_b(0, 1.1005, 1.1006, 1.1004, 1.1004),
                   _b(1, 1.1004, 1.1004, L + t, L - t)])
    assert zn.touche(s, 1, L) == 1
    s = nv.SerieU([_b(0, 1.1005, 1.1006, 1.1004, 1.1004),
                   _b(1, 1.1004, 1.1004, L, L - t - 1e-6)])
    assert zn.touche(s, 1, L) == 0, "clôture sous la bande : franchie"
    s = nv.SerieU([_b(0, 1.1005, 1.1006, 1.1004, 1.1004),
                   _b(1, 1.1004, 1.1004, L + t + 1e-6, 1.1003)])
    assert zn.touche(s, 1, L) == 0, "la bande n'est pas atteinte"
    s = nv.SerieU([_b(0, 1.1005, 1.1006, L, L + t),
                   _b(1, L + t, L + t, L, L)])
    assert zn.touche(s, 1, L) == 0, "clôture d'avant dans la bande"
    # Venant d'en bas, symétrique.
    s = nv.SerieU([_b(0, 1.0995, 1.0996, 1.0994, 1.0996),
                   _b(1, 1.0996, L - t, 1.0996, L + t)])
    assert zn.touche(s, 1, L) == -1
    # Deux bougies qui ne se suivent pas.
    s = nv.SerieU([_b(0, 1.1005, 1.1006, 1.1004, 1.1004),
                   _b(2, 1.1004, 1.1004, L, L)])
    assert zn.touche(s, 1, L) == 0


# --------------------------------------------------------------------------- #
# Le profil Z1 contre un calcul direct
# --------------------------------------------------------------------------- #

def _bougies(n, graine=3, trous=(500, 501, 502, 1700), depart=T0):
    """Un prix qui revient sur ses pas (une oscillation de 4 h et un bruit
    sur une grille de 1e-5) : des piques au même prix, des égalités, des
    nœuds, et quelques minutes sans bougie."""
    alea = random.Random(graine)
    sortie, prix = [], 1.1
    for k in range(n):
        cible = 1.1 + 0.0006 * math.sin(2 * math.pi * k / 240)
        px = [prix]
        for _ in range(4):
            rappel = 1 if px[-1] < cible else -1
            px.append(round(px[-1] + (alea.choice((-3, -2, -1, 0, 0, 1, 2, 3))
                                      + rappel) * 1e-5, 5))
        prix = px[-1]
        if k not in trous:
            sortie.append(en.Bougie(depart + 60 * k, px[0], max(px), min(px),
                                    px[-1]))
    return sortie


def test_le_profil_contre_un_calcul_direct():
    s = nv.SerieU(_bougies(1800))
    beta = TOL * s.c[0]
    for h in (240, 1440):
        p = zn.ProfilZ1(s, beta, h)
        for i in range(len(s)):
            p.avancer(i)
            if i % 97 and i not in (len(s) - 1, 503, 504):
                continue
            fenetre = [j for j in range(i)
                       if s.ts[i] - 60 * h <= s.ts[j] <= s.ts[i] - 60]
            direct = Counter()
            for j in fenetre:
                for k in range(math.floor(s.l[j] / beta),
                               math.floor(s.h[j] / beta) + 1):
                    direct[k] += 1
            assert p.comptes == dict(direct), (h, i)
            assert p.complet() == (len(fenetre) >= 0.8 * h)
            for k in range(min(direct, default=0) - 4,
                           max(direct, default=0) + 5):
                c = direct.get(k, 0)
                attendu = c >= 0.05 * h and all(
                    c >= direct.get(k + d, 0) for d in range(-3, 4))
                assert p.noeud(k) == attendu, (h, i, k)


# --------------------------------------------------------------------------- #
# Les décisions contre une relecture brute du protocole
# --------------------------------------------------------------------------- #

def _brut(bougies):
    """Les décisions recalculées à la lettre du protocole : profil recompté
    à chaque bougie, piques et grappes relues sur toute la liste."""
    s = nv.SerieU(bougies)
    n = len(s)
    beta = TOL * s.c[0]

    def tau(L):
        return L * TOL

    def touche(i, L):
        if i < 1 or s.ts[i] - s.ts[i - 1] != 60:
            return 0
        t = tau(L)
        if s.c[i - 1] > L + t and s.l[i] <= L + t and s.c[i] >= L - t:
            return 1
        if s.c[i - 1] < L - t and s.h[i] >= L - t and s.c[i] <= L + t:
            return -1
        return 0

    def suite(i, m):
        return i - m + 1 >= 0 and all(s.ts[x] - s.ts[x - 1] == 60
                                      for x in range(i - m + 2, i + 1))

    def cote(close, L):
        t = tau(L)
        return 1 if close > L + t else (-1 if close < L - t else 0)

    z2 = [d for d in zn.DEFINITIONS if zn.REGLAGES[d][0] == "Z2"]
    derniere = dict.fromkeys(zn.DEFINITIONS)
    zones = {d: [] for d in z2}
    piques = {d: [] for d in z2}
    sortie = {}
    for i in range(n):
        for d in z2:
            zones[d] = [z for z in zones[d] if s.ts[i] - z["ts"] < 86400]
        decide = []
        for k, d in enumerate(zn.DEFINITIONS):
            if not suite(i, 30):
                continue
            if derniere[d] is not None and s.ts[i] - derniere[d] < 300:
                continue
            famille, reglage = zn.REGLAGES[d]
            if famille == "Z1":
                fenetre = [j for j in range(max(0, i - reglage - 1), i)
                           if s.ts[i] - 60 * reglage <= s.ts[j]
                           <= s.ts[i] - 60]
                if len(fenetre) < 0.8 * reglage:
                    continue
                compte = Counter()
                for j in fenetre:
                    for kk in range(math.floor(s.l[j] / beta),
                                    math.floor(s.h[j] / beta) + 1):
                        compte[kk] += 1
                candidats = []
                for kk, c in compte.items():
                    if c < 0.05 * reglage or any(
                            compte.get(kk + e, 0) > c for e in range(-3, 4)):
                        continue
                    L = (kk + 0.5) * beta
                    cote_ = touche(i, L)
                    if cote_:
                        candidats.append((abs(s.c[i - 1] - L), L, cote_))
                if not candidats:
                    continue
                decide.append((k, min(candidats)[2]))
            else:
                candidats = [(abs(s.c[i - 1] - z["L"]), z["L"], touche(i, z["L"]),
                              n_z) for n_z, z in enumerate(zones[d])
                             if z["i"] < i and touche(i, z["L"])]
                if not candidats:
                    continue
                meilleur = min(candidats)
                del zones[d][meilleur[3]]
                decide.append((k, meilleur[2]))
            derniere[d] = s.ts[i]
        for d in z2:
            w = zn.REGLAGES[d][1]
            vivantes = []
            for z in zones[d]:
                c = cote(s.c[i], z["L"])
                if c and z["cote"] and c != z["cote"]:
                    continue
                if c:
                    z["cote"] = c
                vivantes.append(z)
            zones[d] = vivantes
            j = i - w
            if j - w < 0 or not suite(i, 2 * w + 1):
                continue
            voisins = [x for x in range(j - w, j + w + 1) if x != j]
            nouvelles = []
            if all(s.l[j] < s.l[x] for x in voisins):
                nouvelles.append(s.l[j])
            if all(s.h[j] > s.h[x] for x in voisins):
                nouvelles.append(s.h[j])
            for prix in nouvelles:
                proches = [p for tq, p in piques[d]
                           if s.ts[j] - 86400 <= tq < s.ts[j]
                           and abs(p - prix) <= tau(prix)]
                if len(proches) >= 2:
                    L = (prix + sum(proches)) / (1 + len(proches))
                    if not any(abs(z["L"] - L) <= tau(L) for z in zones[d]):
                        zones[d].append({"L": L, "ts": s.ts[i], "i": i,
                                         "cote": cote(s.c[i], L)})
                piques[d].append((s.ts[j], prix))
        if decide:
            sortie[i] = decide
    return sortie


def _rapide(bougies):
    return {i: d for i, d in zn.signaux(nv.SerieU(bougies))}


def test_les_decisions_contre_une_relecture_brute():
    for graine, n in ((3, 2200), (11, 1700)):
        bougies = _bougies(n, graine=graine)
        rapide = _rapide(bougies)
        assert rapide == _brut(bougies)
        par_definition = Counter(k for d in rapide.values() for k, _ in d)
        assert all(par_definition[k] >= 5 for k in range(4)), par_definition
        cotes = Counter(c for d in rapide.values() for _, c in d)
        assert cotes[1] > 10 and cotes[-1] > 10


def test_aucune_decision_ne_lit_le_futur():
    bougies = _bougies(2000, graine=5)
    complet = _rapide(bougies)
    for coupe in (700, 1301, 1999):
        assert _rapide(bougies[:coupe]) == {
            i: d for i, d in complet.items() if i < coupe}
        modifiees = bougies[:coupe] + [
            en.Bougie(b.ts_sec, b.open + 0.001, b.high + 0.001,
                      b.low + 0.001, b.close + 0.001)
            for b in bougies[coupe:]]
        assert {i: d for i, d in _rapide(modifiees).items() if i < coupe} \
            == {i: d for i, d in complet.items() if i < coupe}


# --------------------------------------------------------------------------- #
# Des zones faites à la main
# --------------------------------------------------------------------------- #

def _v(bas, haut_avant, haut_apres, largeur=12):
    """Un creux strict au prix `bas`, entre deux pentes de `largeur`
    bougies : bas des voisines à +2e-5 par bougie d'écart."""
    sortie = []
    for k in range(-largeur, largeur + 1):
        if k == 0:
            l = bas
        else:
            sommet = haut_avant if k < 0 else haut_apres
            l = min(sommet, bas + 2e-5 * abs(k) + 1e-5)
        sortie.append((l + 1e-5, l + 3e-5, l, l + 2e-5))
    return sortie


def _serie(ohlc, depart=T0):
    return [en.Bougie(depart + 60 * k, o, h, l, c)
            for k, (o, h, l, c) in enumerate(ohlc)]


def _plat(prix, n):
    return [(prix, prix + 1e-5, prix - 1e-5, prix)] * n


def _decisions(bougies, definition):
    k = zn.DEFINITIONS.index(definition)
    return {i: c for i, d in zn.signaux(nv.SerieU(bougies))
            for kk, c in d if kk == k}


def test_une_zone_z2_faite_a_la_main():
    """Trois creux à 1,10000, 1,10005 et 1,09998 (à τ près) : la zone naît
    à la confirmation du troisième ; le prix remonte, puis revient la
    toucher par le haut et clôture au-dessus : rebond = achat."""
    ohlc = _plat(1.1006, 40)
    for bas in (1.1, 1.10005, 1.09998):
        ohlc += _v(bas, 1.1006, 1.1006) + _plat(1.1006, 15)
    ohlc += _plat(1.1006, 30)
    i_touche = len(ohlc)
    ohlc += [(1.1006, 1.1006, 1.10015, 1.1003)]       # bas dans la bande
    ohlc += _plat(1.1006, 10)
    decisions = _decisions(_serie(ohlc), "Z2_w5")
    assert decisions == {i_touche: 1}
    # La même descente, mais qui clôture sous la bande : franchie, pas de
    # décision, et la zone meurt ; un retour par le bas ne décide pas.
    franchie = ohlc[:i_touche] + [(1.1006, 1.1006, 1.0995, 1.0996)] \
        + _plat(1.0996, 10) + [(1.0996, 1.10001, 1.0996, 1.0999)] \
        + _plat(1.0996, 5)
    assert _decisions(_serie(franchie), "Z2_w5") == {}
    # La touche 1 440 minutes après la naissance : la zone est morte.
    tard = ohlc[:i_touche] + _plat(1.1006, 1440) + ohlc[i_touche:]
    assert _decisions(_serie(tard), "Z2_w5") == {}
    # Deux creux seulement : pas de zone.
    deux = _plat(1.1006, 40)
    for bas in (1.1, 1.10005):
        deux += _v(bas, 1.1006, 1.1006) + _plat(1.1006, 15)
    deux += _plat(1.1006, 30) + ohlc[i_touche:]
    assert _decisions(_serie(deux), "Z2_w5") == {}


def test_un_noeud_z1_fait_a_la_main():
    """Quatre heures autour de 1,10500, puis une montée, puis un retour qui
    touche la zone par le haut et clôture au-dessus."""
    ohlc = [(1.105, 1.10504, 1.10496, 1.105)] * 250
    ohlc += [(1.105 + 1e-4 * k, 1.105 + 1e-4 * (k + 1), 1.105 + 1e-4 * k,
              1.105 + 1e-4 * (k + 1)) for k in range(6)]
    i_touche = len(ohlc)
    ohlc += [(1.1056, 1.1056, 1.10510, 1.10530)]
    decisions = _decisions(_serie(ohlc), "Z1_4h")
    assert decisions == {i_touche: 1}
    # Un profil incomplet (moins de 80 % des 4 h) : pas de décision.
    trou = ohlc[:60] + ohlc[120:]
    bougies = _serie(trou[:60]) + _serie(trou[60:], depart=T0 + 120 * 60)
    assert _decisions(bougies, "Z1_4h") == {}


def _a_minutes(minutes, prix=1.1, largeur=0.0):
    """Des bougies plates aux minutes données (depuis T0)."""
    return [en.Bougie(T0 + 60 * m, prix, prix + largeur, prix, prix)
            for m in minutes]


def test_le_profil_complet_et_le_noeud_a_leur_seuil():
    beta = TOL * 1.1
    for presentes, attendu in ((192, True), (191, False)):
        minutes = list(range(240 - presentes, 240)) + [240]
        s = nv.SerieU(_a_minutes(minutes))
        p = zn.ProfilZ1(s, beta, 240)
        p.avancer(len(s) - 1)
        assert len(p.dans) == presentes and p.complet() is attendu
    # Un nœud à 12 (5 % de 240) tout juste ; 180 bougies loin de lui.
    for n, attendu in ((12, True), (11, False)):
        bougies = (_a_minutes(range(180), prix=1.1)
                   + _a_minutes(range(180, 180 + n), prix=1.1 + 12 * beta)
                   + _a_minutes([240], prix=1.1))
        p = zn.ProfilZ1(nv.SerieU(bougies), beta, 240)
        p.avancer(len(bougies) - 1)
        k = p.case(1.1 + 12 * beta)
        assert p.comptes[k] == n and p.noeud(k) is attendu
    # Les voisins comptent jusqu'à trois cases : à trois cases, un compte
    # plus grand empêche le nœud ; à quatre, non.
    k0 = zn.ProfilZ1(nv.SerieU(_a_minutes([0])), beta, 240).case(1.1)
    centre = lambda k: (k + 0.5) * beta                  # noqa: E731
    for ecart, attendu in ((3, False), (4, True)):
        bougies = (_a_minutes(range(50), prix=centre(k0))
                   + _a_minutes(range(50, 200), prix=centre(k0 + ecart))
                   + _a_minutes([240], prix=centre(k0)))
        p = zn.ProfilZ1(nv.SerieU(bougies), beta, 240)
        p.avancer(len(bougies) - 1)
        assert p.comptes[k0] == 50 and p.comptes[k0 + ecart] == 150
        assert p.noeud(k0) is attendu


def test_la_zone_la_plus_proche_decide():
    """Une bougie qui touche deux nœuds (Z1) ou deux zones (Z2) : la plus
    proche de la clôture d'avant décide, et elle seule est consommée."""
    beta = TOL * 1.1
    bas, haut = 1.1, 1.1 + 20 * beta
    milieu = (bas + haut) / 2
    bougies = (_a_minutes(range(0, 100), prix=bas)
               + _a_minutes(range(100, 200), prix=haut)
               + [en.Bougie(T0 + 60 * 200, milieu, milieu, milieu,
                            milieu + 2 * beta),
                  en.Bougie(T0 + 60 * 201, milieu, haut, bas, milieu)])
    p = zn.ProfilZ1(nv.SerieU(bougies), beta, 240)
    p.avancer(201)
    niveau_haut = p.niveau(p.case(haut))
    assert p.noeud(p.case(bas)) and p.noeud(p.case(haut))
    assert zn.touche(p.s, 201, p.niveau(p.case(bas))) == 1
    assert p.touchee(201) == (niveau_haut, -1), "le plus proche : en haut"
    z = zn.ZonesZ2(nv.SerieU(bougies), 5)
    proche = zn.ZoneZ2(niveau_haut, T0, 0)
    loin = zn.ZoneZ2(p.niveau(p.case(bas)), T0, 0)
    z.zones = [loin, proche]
    assert z.touchee(201) == (proche, -1)


def test_une_zone_z2_meurt_a_24_h_tout_juste():
    bougies = _a_minutes([0, 1439, 1440])
    z = zn.ZonesZ2(nv.SerieU(bougies), 5)
    z.zones = [zn.ZoneZ2(1.2, T0, 0)]
    z.vieillir(1)
    assert len(z.zones) == 1, "1 439 minutes : vivante"
    z.vieillir(2)
    assert z.zones == [], "1 440 minutes : morte"


def test_pas_de_pique_a_cheval_sur_un_trou():
    ohlc = _plat(1.1006, 20) + _v(1.1, 1.1006, 1.1006, largeur=6) \
        + _plat(1.1006, 10)
    bougies = _serie(ohlc)
    for trou, attendu in ((None, 1), (23, 0)):
        serie = [b for k, b in enumerate(bougies) if k != trou]
        z = zn.ZonesZ2(nv.SerieU(serie), 5)
        for i in range(len(serie)):
            z.clore(i)
        assert len([p for p in z.piques if p[1] == 1.1]) == attendu


def test_un_creux_et_un_sommet_sur_la_meme_bougie_ne_se_comptent_pas():
    """Une bougie plus haute et plus basse que toutes ses voisines est un
    creux ET un sommet ; à moins de τ l'un de l'autre, le sommet ne compte
    pas le creux de sa propre bougie dans sa grappe."""
    nu = [(1.1, 1.1, 1.1, 1.1)]                      # bougies sans mèche
    ohlc = _plat(1.1006, 20) + _v(1.1, 1.1006, 1.1006) + nu * 8
    ohlc += [(1.1, 1.10001, 1.09999, 1.1)] + nu * 8
    z = zn.ZonesZ2(nv.SerieU(_serie(ohlc)), 5)
    for i in range(len(ohlc)):
        z.clore(i)
    prix = [p for _, p in z.piques]
    assert 1.09999 in prix and 1.10001 in prix
    assert z.zones == []


def test_le_cote_de_naissance_compte_pour_la_traversee():
    """La zone naît au-dessus de la bande (pente raide) ; la bougie
    suivante clôture dessous : traversée, la zone meurt, et un retour par
    le bas ne décide pas."""
    def v_raide(bas):
        sortie = []
        for k in range(-12, 13):
            l = bas if k == 0 else bas + 6e-5 * abs(k) + 1e-5
            sortie.append((l + 1e-5, l + 3e-5, l, l + 2e-5))
        return sortie
    ohlc = _plat(1.1008, 40)
    for bas in (1.1, 1.10005, 1.09998):
        ohlc += v_raide(bas)[:13] + v_raide(bas)[13:18]
        if bas != 1.09998:
            ohlc += v_raide(bas)[18:] + _plat(1.1008, 15)
    s = nv.SerieU(_serie(ohlc))
    z = zn.ZonesZ2(s, 5)
    for i in range(len(ohlc)):
        z.clore(i)
    assert len(z.zones) == 1 and z.zones[0].cote == 1
    L = z.zones[0].niveau
    t = L * TOL
    suite = ohlc + [(L + 4 * t, L + 4 * t, L - 3 * t, L - 2 * t)] \
        + _plat(L - 3 * t, 8) + [(L - 3 * t, L - t / 2, L - 3 * t, L - 2 * t)]
    assert _decisions(_serie(suite), "Z2_w5") == {}


def test_l_espacement_et_la_continuite():
    bougies = _bougies(2200, graine=3)
    s = nv.SerieU(bougies)
    dernieres: dict[int, int] = {}
    for i, d in zn.signaux(s):
        assert s.continue_(i, zn.N_CONTINU)
        for k, _ in d:
            if k in dernieres:
                assert s.ts[i] - dernieres[k] >= 300
            dernieres[k] = s.ts[i]


# --------------------------------------------------------------------------- #
# Les issues aux ticks, à chaque échéance
# --------------------------------------------------------------------------- #

def test_les_issues_aux_ticks_contre_un_recalcul_brut():
    ticks, bougies, sans = _ticks_et_bougies(graine=8)
    separation, fin = T0 + 86400, T0 + 2 * 86400 - 1800
    cumuls = zn.Cumuls(["EURUSD_otc"], T0, T0 + 2 * 86400)
    s = nv.SerieU(bougies)
    n = zn.passer_la_paire("EURUSD_otc", s,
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
    for i, declenchees in zn.signaux(s):
        d = s.ts[i] + 60
        per = X if d + 2 < separation else V
        pct = _payout(d + 2)
        for e, echeance in enumerate(zn.ECHEANCES):
            if pct is None or pct < 84:
                statut = "non jouable"
            elif d + echeance > fin:
                statut = "fin des données"
            elif any(m not in par_minute for m in range(
                    (d + 2) // 60 * 60, (d + echeance) // 60 * 60 + 1, 60)):
                statut = "minutes manquantes"
            elif prix((d + 2) * 1000) is None:
                statut = "pas de tick frais à l'entrée"
            elif prix((d + echeance) * 1000) is None:
                statut = "pas de tick frais à la sortie"
            else:
                statut = "jugée"
            for k, cote in declenchees:
                case = k * 3 + e
                statuts[(per, case, statut)] += 1
                if statut != "jugée":
                    continue
                mvt = prix((d + echeance) * 1000) - prix((d + 2) * 1000)
                issue = 0 if mvt == 0 else (1 if mvt > 0 else -1)
                code = 0 if issue == cote else (1 if issue == -cote else 2)
                comptes[(case, per, (d + 2) // 86400 - T0 // 86400,
                         code)] += 1
    assert dict(cumuls.statuts) == dict(statuts)
    assert {(case, per, b, code): v
            for (case, per), par_bloc in cumuls.comptes.items()
            for b, x in par_bloc.items() for code, v in enumerate(x)
            if v} == dict(comptes)
    assert n == sum(comptes.values()) == cumuls.n_decisions > 0
    vus = {st for (_, _, st) in statuts}
    assert {"non jouable", "fin des données", "minutes manquantes",
            "jugée"} <= vus
    assert {code for (_, _, _, code) in comptes} == {0, 1, 2}


def test_le_rebond_et_la_cassure_se_comptent_dans_le_bon_sens():
    c = zn.Cumuls(["A"], T0, T0 + 86400)
    for cote, issue in ((1, 1), (1, -1), (1, 0), (-1, -1), (-1, 1)):
        c.compter(0, X, 0, cote, issue)
    assert c.comptes[(0, X)][0] == [2, 2, 1]


# --------------------------------------------------------------------------- #
# Les cases et les verdicts
# --------------------------------------------------------------------------- #

def _cumuls_faits(par_case):
    """`par_case` : {case: {période: (rebond, cassure, égalités)}} réparti
    sur 10 blocs."""
    c = zn.Cumuls(["A", "B"], T0, T0 + 5 * 86400)
    for case, periodes in par_case.items():
        for per, (r, k, e) in periodes.items():
            for b in range(10):
                c.comptes[(case, per)][b] = [r // 10, k // 10, e // 10]
    return c


def test_les_cases_les_verdicts_et_le_hasard():
    c = _cumuls_faits({
        0: {X: (400, 300, 0), V: (240, 160, 0)},     # rebond, validé
        1: {X: (300, 400, 0), V: (150, 250, 0)},     # cassure, validée
        2: {X: (380, 320, 0), V: (200, 200, 0)},     # non reproduite
        3: {X: (100, 90, 0), V: (100, 100, 0)},      # trop peu
        4: {X: (330, 370, 0), V: (40, 50, 0)},       # trop peu en valid.
        5: {X: (350, 350, 0), V: (200, 200, 0)},     # non retenue
    })
    lignes = zn.analyser(c)
    par = {(l["definition"], l["echeance_sec"], l["periode"]): l
           for l in lignes}
    case = lambda k, per: par[(*zn.CASES[k], per)]       # noqa: E731
    assert case(0, X)["sens_choisi"] == zn.REBOND
    assert case(1, X)["sens_choisi"] == zn.CASSURE
    assert case(5, X)["sens_choisi"] == zn.REBOND, "égalité : rebond"
    assert case(0, V)["verdict"] == "validée (BH 10 %)"
    assert case(1, V)["verdict"] == "validée (BH 10 %)"
    assert abs(case(1, V)["taux"] - 0.625) < 1e-9
    assert case(2, V)["verdict"] == "non reproduite"
    assert case(3, X)["verdict"] == "trop peu en exploration"
    assert case(4, X)["verdict"] == "retenue, trop peu en validation"
    assert case(5, X)["verdict"] == "non retenue en exploration"
    assert 0 < zn.attendues_au_hasard(lignes) < 4
    details = zn._details(c, lignes)
    assert {(d["definition"], d["echeance_sec"]) for d in details} == {
        zn.CASES[k] for k in (0, 1, 2, 4)}


def test_le_module_est_isole():
    source = (RACINE / "maxprofit" / "live" / "zones.py").read_text(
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
    dossier = tmp_path_factory.mktemp("zones")
    active = dossier / "active.db"
    _base(active)
    releve = dossier / "releve.db"
    shutil.copy(active, releve)
    empreintes = [hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in (active, releve)]
    a, r = open_read_only(active), open_read_only(releve)
    espion = Espion(r)
    try:
        rapport, fichiers = zn.etude(espion, a, maintenant=FIN_DONNEES + 3600,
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
    assert min(espion.bornes) >= zn.DEBUT
    assert [n for _, n, _ in fichiers] == [
        "zones_cases.csv", "zones_details.csv", "zones_statuts.csv",
        "zones_donnees.csv"]


def test_passe_complete_cases_et_rapport(passe):
    *_, rapport, fichiers = passe
    cases = _lignes(fichiers, "zones_cases.csv")
    assert len(cases) == 24
    for c in cases:
        n = int(c["n"])
        assert n == (int(c["gains_rebond"]) + int(c["gains_cassure"])
                     + int(c["egalites"]))
        if n:
            g = int(c["gains_cassure" if c["sens_choisi"] == zn.CASSURE
                      else "gains_rebond"])
            assert abs(float(c["taux"]) - g / n) < 1e-6
    assert sum(int(c["n"]) for c in cases) > 100
    for d in zn.DEFINITIONS:
        assert f"• {zn.LIBELLES[d]} : " in rapport
    assert "Bilan" in rapport and "sur 12" in rapport
    assert "22 h" not in rapport and "par heure" not in rapport
    statuts = _lignes(fichiers, "zones_statuts.csv")
    assert statuts and all(s["statut"] in zn.STATUTS for s in statuts)


def test_l_essai_ne_montre_aucun_taux(passe):
    active, releve, *_ = passe
    a, r = open_read_only(active), open_read_only(releve)
    try:
        texte, fichiers = zn.etude(r, a, maintenant=FIN_DONNEES + 3600,
                                   respirer=lambda: None, essai=True,
                                   version="abc1234")
    finally:
        a.close()
        r.close()
    assert fichiers == [] and "%" not in texte
    assert texte.startswith("🧭 <b>Essai technique /zones</b>")
    assert "cases, rapport et fichiers : passés" in texte
    assert zn.avancement() is None


def test_avant_la_fin_de_l_exploration_rien_a_valider(passe):
    active, releve, *_ = passe
    a, r = open_read_only(active), open_read_only(releve)
    try:
        texte, fichiers = zn.etude(r, a, maintenant=zn.FIN_EXPLORATION - 60,
                                   respirer=lambda: None)
    finally:
        a.close()
        r.close()
    assert fichiers == [] and "rien à valider" in texte


def test_l_avancement_suit_la_passe():
    assert zn.avancement() is None
    import time as horloge
    maintenant = horloge.monotonic()
    zn._ETAT.update(debut=maintenant - 600, etape="paire EURUSD_otc",
                    faites=5, total=20, signaux=90000,
                    debut_paires=maintenant - 300, rss_max=250.0)
    try:
        point = zn.avancement()
        assert "5/20 paires" in point and "décisions jugées" in point
        assert "fin des paires dans ~15 min" in point
    finally:
        zn._ETAT.clear()


def test_le_service_et_la_commande(monkeypatch, tmp_path):
    from maxprofit.hosting import service
    from maxprofit.store import pool
    vus = []

    def faux(lue, active, course=None, *, nom_lecture, essai=False,
             version=None):
        vus.append((nom_lecture, essai))
        return "🧭 Zones", []

    monkeypatch.setattr(zn, "etude", faux)
    chemin = tmp_path / "active.db"
    open_read_write(chemin).close()
    texte, _ = service._zones(chemin, None, "")
    assert "Aucune relève" in texte
    for argument in ("", "essai"):
        texte, _ = service._zones(
            chemin, None, argument, environ={pool.ENV_RELEVE: str(chemin)},
            ouvrir_url=lambda url: open_read_only(url))
        assert texte == "🧭 Zones"
    assert vus == [("relève", False), ("relève", True)]

    from tests.test_telegram import (CHAT, INTRUS, FauxClient, _annuaire,
                                     _bot, _message)
    from maxprofit.hosting.telegram import COMMANDES
    assert "zones" in [nom for nom, _ in COMMANDES]
    client = FauxClient()
    documents = []

    async def envoyer_document(chat_id, contenu, nom, legende=""):
        documents.append(nom)

    client.envoyer_document = envoyer_document
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))

    async def zones(argument):
        await asyncio.sleep(0.2)
        return "rapport", [(b"a;b\n", "zones_cases.csv", "")]

    bot._zones = zones
    bot._zones_avancement = lambda: "paire EURUSD_otc ; 3/20 paires"
    bot.premier_avancement_sec = 0.05
    bot.intervalle_avancement_sec = 0.05
    monkeypatch.setattr("maxprofit.hosting.version.commit",
                        lambda: "abc1234")

    async def deroule():
        await bot._traiter(_message("/zones", chat=INTRUS)["message"])
        assert documents == []
        await bot._traiter(_message("/zones")["message"])
        await asyncio.sleep(0.01)
        await bot._traiter(_message("/zones")["message"])
        await bot._zones_en_cours
        await bot._zones_veille
        assert bot._en_fond == {}

    asyncio.run(deroule())
    assert documents == ["zones_cases.csv"]
    textes = [t for _, t in client.envoyes]
    assert any(t.startswith("🧭 Étude des nouvelles zones clés lancée "
                            "(version abc1234") for t in textes)
    assert any("déjà en cours" in t and "3/20 paires" in t for t in textes)
