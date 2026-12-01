"""Entrée tardive, fatigue de zone, et expériences contrôlées autour de la
référence jouée."""

from __future__ import annotations

import re

from maxprofit.apprentissage.contexte import contexte
from maxprofit.apprentissage.lecons import Apprentissage, Exemple, autopsie
from maxprofit.core.types import Candle
from maxprofit.live.experiences import experiences, situer, texte
from maxprofit.live.laboratoire import confirmes

T0 = 1_790_000_000 // 60 * 60


def _b(i, o, c, haut=None, bas=None, pair="EURUSD_otc"):
    return Candle(pair=pair, tf_sec=60, ts_sec=T0 + 60 * i, open=o,
                  high=haut if haut is not None else max(o, c),
                  low=bas if bas is not None else min(o, c), close=c,
                  tick_count=10, complete=True)


def test_la_fatigue_de_zone_se_mesure_a_l_entree():
    # 30 bougies plates autour de 1,1000, puis un rebond timide sur le
    # support 1,0995 et une grande bougie verte d'entrée.
    bougies = [_b(i, 1.1000, 1.1000 + (0.0001 if i % 2 else -0.0001))
               for i in range(30)]
    bougies.append(_b(30, 1.1000, 1.1012))
    ctx = contexte(bougies, True, {"niveau": 1.0995})
    assert ctx["distance_niveau"] > 5, "entrée loin au-dessus du support"
    # Les 15 bougies AVANT l'entrée ne sont pas montées au-delà de 1,1001.
    assert 3 < ctx["rebond_15"] < 6
    assert abs(ctx["favorables_15"] - 8 / 15) < 1e-3


def _ex(i, gagne, **ctx):
    base = {"mouvement_heure": 0.0, "retournement_suivant": 1.0,
            "gagne_suivant": float(gagne), "attente_confirmation": 1.0,
            "gagne_confirme": float(gagne)}
    base.update(ctx)
    return Exemple(ts_sec=T0 + i * 1800, pair=f"P{i % 3}_otc",
                   contexte=base, gagne=gagne)


def test_l_entree_confirmee_remplace_le_contexte_du_signal():
    e = _ex(0, True, distance_niveau=0.2, e_distance_niveau=4.8,
            gagne_confirme_60=0.0, gagne_confirme_900=1.0)
    (entree,) = confirmes([e], 3)
    assert entree.contexte["distance_niveau"] == 4.8
    assert entree.issues == {60: False, 900: True}
    assert entree.ts_sec == e.ts_sec + 60


def test_le_rejeu_mesure_la_distance_sur_la_bougie_qui_confirme():
    from maxprofit.apprentissage.historique import _confirmation_m1
    serie = [_b(i, 1.1000, 1.1000 + (0.0001 if i % 2 else -0.0001))
             for i in range(30)]
    serie += [_b(30, 1.1001, 1.0999, haut=1.1002, bas=1.0996),
              _b(31, 1.0999, 1.1012)]
    serie += [_b(i, 1.1012, 1.1015) for i in range(32, 50)]
    closes = {b.ts_sec: b.close for b in serie}
    sortie = _confirmation_m1(serie, 30, True, closes, 900,
                              {"niveau": 1.0995})
    assert sortie["attente_confirmation"] == 1.0
    assert sortie["e_distance_niveau"] > 5
    assert sortie["gagne_confirme_60"] == 1.0


def _reference(n=300, effet=True):
    """Les entrées lointaines perdent si `effet`, sinon tout est au hasard."""
    exemples = []
    for i in range(n):
        distance = (i % 3) * 2.0 + 0.5 + (i % 7) * 0.01   # ~0,5 / 2,5 / 4,5
        if effet:
            gagne = (i % 10 < 4) if distance > 4 else (i % 10 < 7)
        else:
            gagne = i % 10 < 6
        exemples.append(_ex(i, gagne, e_distance_niveau=distance,
                            attente_confirmation=float(1 + i % 2),
                            gagne_confirme_60=float(i % 2 == 0)))
    return exemples


def test_le_tiers_des_entrees_tardives_est_designe_et_juge():
    r = experiences(_reference(), lambda e: True, fenetre=3)
    v = next(x for x in r["variables"] if x["cle"] == "distance_niveau")
    assert v["pire"] == 2, "le tiers le plus lointain"
    assert v["verdict"].startswith("✅")
    assert set(r["delai"]) == {"1", "2"}
    assert r["echeances"]["60"][1] + r["echeances"]["60"][3] == 150
    sortie = texte(r)
    assert "entrée tardive" in sortie
    assert not re.search(r"<(?!/?b>)", sortie)


def test_sans_effet_rien_n_est_dit_meilleur():
    r = experiences(_reference(effet=False), lambda e: True, fenetre=3)
    v = next(x for x in r["variables"] if x["cle"] == "distance_niveau")
    assert not v["verdict"].startswith("✅")


def test_l_autopsie_nomme_l_entree_tardive_au_lieu_de_la_variance():
    r = experiences(_reference(), lambda e: True, fenetre=3)
    a = Apprentissage(n=300, taux=0.6, laboratoire={"experiences": r})
    ctx = {"distance_niveau": 5.2, "rebond_15": 1.1, "favorables_15": 0.27,
           "mouvement_heure": 2.8, "elan_30m": -1.9}
    sortie = autopsie([("GBPUSD_otc", "call", ctx)], a)
    assert "à l'entrée : distance à la zone +5.2 ampl." in sortie
    assert "DÉFAVORABLE MESURÉ" in sortie
    assert "c'est la variance" not in sortie
    proche = autopsie([("GBPUSD_otc", "call", {**ctx,
                                               "distance_niveau": 0.4})], a)
    assert "c'est la variance" in proche
    assert situer({"distance_niveau": 5.2}, r)[0][4] is True


def test_la_legende_montre_l_entree():
    from maxprofit.core.types import Direction, Signal
    from maxprofit.live.plan_demo import texte_du_contexte
    s = Signal(pair="X", direction=Direction.CALL,
               decided_at_ms=1_789_000_020_000, expiry_sec=900)
    sortie = texte_du_contexte({"distance_niveau": 5.2, "rebond_15": 1.1,
                                "favorables_15": 4 / 15}, s)
    assert "entrée à +5.2 ampl. de la zone" in sortie
    assert "4/15 bougies dans le sens du trade" in sortie


def test_le_filtre_d_entree_tardive_est_coupe_par_defaut(monkeypatch):
    from maxprofit.live.plan_demo import distance_entree_max
    monkeypatch.delenv("DISTANCE_ENTREE_MAX", raising=False)
    assert distance_entree_max() is None
    monkeypatch.setenv("DISTANCE_ENTREE_MAX", "3.5")
    assert distance_entree_max() == 3.5


def test_la_serie_de_bougies_est_lue_dans_le_sens_du_trade():
    bougies = [_b(i, 1.1000, 1.0999) for i in range(20)]       # rouges
    bougies += [_b(20 + k, 1.1000 + 0.0001 * k, 1.1001 + 0.0001 * k)
                for k in range(5)]                               # 5 vertes
    achat = contexte(bougies, True)
    vente = contexte(bougies, False)
    assert achat["serie_sens"] == 5.0
    assert vente["serie_sens"] == -5.0
    assert achat["amplitude_serie"] > 0 > vente["amplitude_serie"]
    assert achat["alternances_10"] == 1.0, "une seule bascule rouge → verte"


def test_la_persistance_compte_ce_qui_suit_une_serie():
    from maxprofit.apprentissage.persistance import Persistance
    from maxprofit.live.experiences import texte_persistance
    # Motif répété : 3 vertes puis 1 rouge. Après 1 ou 2 vertes, la suivante
    # est verte ; après 3, elle est rouge.
    bougies, prix = [], 1.1
    for i in range(400):
        verte = i % 4 != 3
        o, c = prix, prix + (0.0002 if verte else -0.0001)
        bougies.append(_b(i, o, c))
        prix = c
    p = Persistance(T0 + 280 * 60, echeances=(60,))
    p.ajouter(bougies)
    r = p.resultat()
    deux = r["verte"]["2"]["60"]
    assert deux[1] == deux[0] and deux[3] == deux[2], "toujours continuée"
    trois = r["verte"]["3"]["60"]
    assert trois[1] == 0 and trois[0] > 0, "toujours retournée"
    sortie = texte_persistance(r)
    assert "✅" in sortie and "🔁" in sortie
    assert not re.search(r"<(?!/?b>)", sortie)


def test_un_trou_de_collecte_interrompt_la_serie():
    from maxprofit.apprentissage.persistance import Persistance
    bougies = [_b(0, 1.1, 1.1001), _b(1, 1.1001, 1.1002),
               _b(5, 1.1002, 1.1003), _b(6, 1.1003, 1.1004)]
    p = Persistance(T0 + 10_000, echeances=(60,))
    p.ajouter(bougies)
    r = p.resultat()
    assert "3" not in r["verte"], "la série repart à 1 après le trou"


def test_la_sequence_est_jugee_a_chaque_echeance():
    exemples = _reference()
    for i, e in enumerate(exemples):
        e.contexte["e_serie_sens"] = float(1 + i % 5)
    r = experiences(exemples, lambda e: True, fenetre=3)
    v = next(x for x in r["variables"] if x["cle"] == "serie_sens")
    assert v["par_echeance"] and "60" in v["par_echeance"][0]
    assert "⏱" in texte(r)


def test_une_case_de_persistance_sur_un_seul_cas_recent_n_est_pas_marquee():
    from maxprofit.live.experiences import texte_persistance
    r = {"coupure": T0, "n_max": 8, "verte": {"7": {"120": [317, 169, 1, 1]}},
         "rouge": {}}
    assert "Au-delà du seuil" not in texte_persistance(r)
    r["verte"]["7"]["120"] = [317, 169, 40, 25]
    assert "Au-delà du seuil" in texte_persistance(r)


def test_le_diagnostic_dit_quand_le_rejeu_ne_voit_pas_le_recent():
    from maxprofit.live.experiences import texte_donnees
    persistance = {"coupure": T0 + 20 * 86400, "fin": T0 + 30 * 86400,
                   "donnees": {"EURUSD_otc": [40000, 39000, T0,
                                              T0 + 21 * 86400, 1440],
                               "GBPUSD_otc": [30000, 29000, T0,
                                              T0 + 12 * 86400, 0]}}
    sortie = texte_donnees(persistance)
    assert "68000 bougies closes" in sortie
    assert "il ne voit pas les données récentes" in sortie
    assert "GBPUSD" in sortie and "EURUSD" not in sortie.split("6 h")[-1]
    assert not re.search(r"<(?!/?b>)", sortie)


def _rebond_sous_un_sommet():
    """Plat, montée jusqu'à 1,1015 (sommet), redescente sur le support
    1,0995, puis une grande bougie verte d'entrée à 1,1004."""
    bougies, prix, i = [], 1.1000, 0
    for _ in range(20):
        bougies.append(_b(i, prix, prix + 0.00005)); i += 1
    for _ in range(15):
        bougies.append(_b(i, prix, prix + 0.0001)); prix += 0.0001; i += 1
    for _ in range(20):
        bougies.append(_b(i, prix, prix - 0.0001)); prix -= 0.0001; i += 1
    bougies.append(_b(i, prix, prix + 0.0001, bas=1.0995)); i += 1
    bougies.append(_b(i, prix + 0.0001, 1.1004)); i += 1
    return bougies


def test_la_qualite_du_prix_d_entree_se_mesure():
    from maxprofit.apprentissage.contexte import CHAMP_LIBRE
    bougies = _rebond_sous_un_sommet()
    ctx = contexte(bougies, True, {"niveau": 1.0995})
    assert ctx["taille_bougie"] > 3, "grande bougie d'entrée"
    assert 0 < ctx["espace_obstacle"] < CHAMP_LIBRE, "un sommet barre la route"
    assert 0.2 < ctx["part_parcourue"] < 0.8
    assert ctx["depuis_contact"] <= 1
    # Au sommet d'une montée, aucun sommet confirmé ne barre la route.
    assert contexte(bougies[:35], True)["espace_obstacle"] == CHAMP_LIBRE


def test_le_temps_du_mouvement_apres_l_entree():
    from maxprofit.apprentissage.historique import _excursions
    serie = [_b(i, 1.1000, 1.1001, haut=1.1001, bas=1.1000)
             for i in range(60)]
    # Après l'entrée (bougie 59, clôture 1,1001) : monte 4 minutes, puis
    # redescend sous l'entrée.
    for k in range(1, 16):
        haut = 1.1001 + 0.0001 * min(k, 4)
        serie.append(_b(59 + k, 1.1001, 1.1001, haut=haut,
                        bas=1.0999 if k > 8 else 1.1001))
    sortie = _excursions(serie, 59, True)
    assert sortie["t_mfe"] == 4.0
    assert sortie["mfe_15"] > sortie["mae_15"] > 0
    assert _excursions(serie[:70], 59, True) == {}, "suivi incomplet"


def test_le_filtre_combine_et_le_mouvement_sont_rapportes():
    exemples = _reference()
    for i, e in enumerate(exemples):
        e.contexte.update({"e_taille_bougie": 1.0 + (i % 7) * 0.3,
                           "e_part_parcourue": (i % 3) * 0.3 + 0.01 * (i % 5),
                           "e_espace_obstacle": 1.0 + (i % 11) * 0.5,
                           "mfe_15": 2.0, "mae_15": 1.0,
                           "t_mfe": float(1 + i % 15)})
    r = experiences(exemples, lambda e: True, fenetre=3)
    assert set(r["combine"]["cles"]) == {"taille_bougie", "part_parcourue",
                                         "espace_obstacle"}
    assert r["mouvement"]["tous"]["n"] == 300
    sortie = texte(r)
    assert "EXP-020 E" in sortie and "Temps du mouvement" in sortie
    assert not re.search(r"<(?!/?b>)", sortie)


# --------------------------------------------------------------------------- #
# La confirmation des filtres, pré-inscrite le 01/12
# --------------------------------------------------------------------------- #

import json                                          # noqa: E402
from datetime import datetime, timezone              # noqa: E402
from pathlib import Path                             # noqa: E402

from maxprofit.apprentissage import etude_micro as em  # noqa: E402
from maxprofit.live import experiences as xp         # noqa: E402

RACINE = Path(__file__).resolve().parents[1]
DEBUT_GEL = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
LIMITE_GEL = int(datetime(2026, 12, 30, tzinfo=timezone.utc).timestamp())


def _neuve(i, gagne, pas=1800, debut=DEBUT_GEL, **ctx):
    return Exemple(ts_sec=debut + i * pas, pair=f"P{i % 3}_otc",
                   contexte=ctx, gagne=gagne)


def _regard(n=600, pas=1800):
    """F1 écarte un tiers des entrées, qui gagnent 30 % ; les autres
    gagnent 60 %. F2 écarte un quart des entrées, au hasard de l'issue ;
    F3 n'a jamais sa variable."""
    sortie = []
    for i in range(n):
        f1 = i % 3 == 0
        gagne = (i % 10 < 3) if f1 else (i % 10 < 6)
        sortie.append(_neuve(
            i, gagne, pas=pas,
            taille_bougie=1.2 if f1 else (0.8 if i % 2 else 1.5),
            amplitude_serie=1.5 if (i // 10) % 4 == 0 else 1.0))
    return sortie


def test_le_gel_des_filtres_tient(monkeypatch):
    doc = json.loads((RACINE / "docs" / "preinscription_filtres.json")
                     .read_text(encoding="utf-8"))
    assert doc == xp.PARAMETRES_FILTRES
    assert em.empreinte(doc) == xp.EMPREINTE_FILTRES
    assert xp._instant(doc["donnees"]["debut_utc"]) == DEBUT_GEL
    autre = json.loads(json.dumps(doc))
    autre["filtres"]["F1"]["ecarte"][0]["de"] = 1.0
    monkeypatch.setattr(xp, "PARAMETRES_FILTRES", autre)
    assert "erreur" in xp.confirmation_filtres(_regard())
    assert "fermée" in xp.texte_confirmation(xp.confirmation_filtres([]))


def test_les_coupes_des_filtres():
    f = {nom: v["ecarte"] for nom, v in xp.PARAMETRES_FILTRES["filtres"]
         .items()}
    assert xp.ecartee({"taille_bougie": 1.02}, f["F1"])
    assert xp.ecartee({"taille_bougie": 1.3599}, f["F1"])
    assert not xp.ecartee({"taille_bougie": 1.0199}, f["F1"])
    assert not xp.ecartee({"taille_bougie": 1.36}, f["F1"])
    assert xp.ecartee({"amplitude_serie": 1.40}, f["F2"])
    assert not xp.ecartee({"amplitude_serie": 1.3999}, f["F2"])
    assert xp.ecartee({"rythme_zigzag": 31.0}, f["F3"])
    assert not xp.ecartee({"rythme_zigzag": 30.99}, f["F3"])
    assert xp.ecartee({"taille_bougie": 0.5, "amplitude_serie": 2.0},
                      f["F4"])
    assert xp.ecartee({"taille_bougie": 1.1, "amplitude_serie": 0.1},
                      f["F4"])
    # Sans la variable, l'entrée est gardée, comme dans /experiences.
    assert not any(xp.ecartee({}, c) for c in f.values())


def test_avant_le_regard_aucun_taux():
    avant = [_neuve(i, True, debut=DEBUT_GEL - 86400, taille_bougie=1.2)
             for i in range(40)]
    neuves = _regard(100)
    c = xp.confirmation_filtres(avant + neuves)
    assert c["n"] == 100, "les entrées d'avant le gel n'entrent pas"
    assert c["ecartees"]["F1"] == 34 and c["ecartees"]["F3"] == 0
    assert c["ecartees"]["F2"] == 30
    assert "verdicts" not in c and "reference" not in c
    assert not any("gagn" in k for k in c), "aucune issue gardée"
    sortie = xp.texte_confirmation(c)
    assert "100 entrées acquises sur 600" in sortie
    assert "Aucun taux avant le regard" in sortie
    assert "%" not in sortie


def test_au_regard_le_filtre_qui_aide_est_confirme():
    c = xp.confirmation_filtres(_regard())
    v = c["verdicts"]
    assert c["reference"][0] == 600
    assert v["F1"]["confirme"] and v["F1"]["p"] < 0.01
    assert v["F1"]["ecartees"] == [200, 60]
    assert not v["F2"]["retenu"], "F2 écarte au hasard de l'issue"
    assert v["F3"]["p"] == 1.0 and not v["F3"]["retenu"], "rien d'écarté"
    assert v["F4"]["retenu"]
    sortie = xp.texte_confirmation(c)
    assert "F1 sans bougie d'entrée de 1,02 à 1,36" in sortie
    assert "✅ confirmé" in sortie and "❌ non confirmé" in sortie
    assert "ça ne prouve pas que la stratégie filtrée gagne" in sortie


def test_le_regard_porte_sur_les_600_premieres():
    entrees = _regard(600) + [_neuve(600 + i, False, taille_bougie=0.8)
                              for i in range(300)]
    c = xp.confirmation_filtres(entrees)
    assert c["n"] == 600 and c["reference"] == [600, 300]
    assert c["verdicts"]["F1"]["gardees"] == [400, 240]


def test_un_filtre_non_retenu_n_est_jamais_confirme():
    # Tout gagne bien (57 %) : les gardées de F2, qui écarte au hasard de
    # l'issue, passent le seuil sans que F2 aide.
    entrees = []
    for i in range(600):
        f1 = i % 3 == 0
        gagne = (i % 10 < 4) if f1 else (i % 10 < 7)
        entrees.append(_neuve(
            i, gagne, taille_bougie=1.2 if f1 else 0.8,
            amplitude_serie=1.5 if (i // 10) % 4 == 0 else 1.0))
    v = xp.confirmation_filtres(entrees)["verdicts"]["F2"]
    g = v["gardees"]
    assert g[1] / g[0] > 0.5208 and not v["retenu"]
    assert not v["confirme"]


def test_un_filtre_retenu_sous_le_seuil_n_est_pas_confirme():
    # Les gardées gagnent 50 %, les écartées 20 % : le filtre aide, mais la
    # stratégie filtrée reste sous 52,08 %.
    entrees = []
    for i in range(600):
        f1 = i % 3 == 0
        gagne = (i % 10 < 2) if f1 else (i % 10 < 5)
        entrees.append(_neuve(i, gagne, taille_bougie=1.2 if f1 else 0.8))
    v = xp.confirmation_filtres(entrees)["verdicts"]["F1"]
    assert v["retenu"] and not v["confirme"]


def test_le_verdict_rendu_ne_bouge_plus():
    rendu = xp.confirmation_filtres(_regard())
    assert xp.confirmation_filtres(_regard(50), rendu) == rendu
    # Un verdict d'un autre gel ne compte pas.
    autre = {**rendu, "empreinte": "0" * 64}
    assert "verdicts" not in xp.confirmation_filtres(_regard(50), autre)


def test_a_la_date_limite_le_regard_porte_sur_les_acquises():
    pas = (LIMITE_GEL - DEBUT_GEL) // 349 + 1   # la 350e passe la limite
    c = xp.confirmation_filtres(_regard(400, pas=pas))
    assert c["n"] == 400 and c["verdicts"]["F1"]["confirme"]
    pas = (LIMITE_GEL - DEBUT_GEL) // 199 + 1   # 200 entrées à la limite
    c = xp.confirmation_filtres(_regard(250, pas=pas))
    assert c["verdicts"] == {"non_concluante": True}
    assert "non concluante" in xp.texte_confirmation(c)


def test_les_experiences_portent_la_confirmation():
    r = experiences(_reference(), lambda e: True, fenetre=3)
    assert r["confirmation"]["n"] == 0, "toutes ces entrées sont d'avant"
    sortie = texte(r)
    assert "Confirmation des filtres" in sortie
    assert "0 entrées acquises sur 600" in sortie
    assert not re.search(r"<(?!/?b>)", sortie)
    rendu = xp.confirmation_filtres(_regard())
    r = experiences(_reference(), lambda e: True, fenetre=3,
                    ancienne_confirmation=rendu)
    assert r["confirmation"] == rendu


def test_benjamini_hochberg_et_le_bootstrap():
    bh = xp.benjamini_hochberg
    assert bh({"a": 0.01, "b": 0.04, "c": 0.06, "d": 0.5}, 0.10) == {
        "a", "b", "c"}
    assert bh({"a": 0.03, "b": 0.2}, 0.10) == {"a"}
    # Montant : le dernier sous son seuil emporte tous ceux d'avant.
    assert bh({"a": 0.08, "b": 0.09, "c": 0.095, "d": 0.099}, 0.10) == {
        "a", "b", "c", "d"}
    assert bh({"a": 0.03, "b": 0.06, "c": 0.08, "d": 0.2}, 0.10) == set()
    # Un seul bloc : chaque tirage le reprend tel quel.
    assert xp._p_bootstrap([(10, 8, 10, 2)], 200, 7) == 0.0
    assert xp._p_bootstrap([(10, 2, 10, 8)], 200, 7) == 1.0
    assert xp._p_bootstrap([(10, 5, 10, 5)], 200, 7) == 1.0, "égalité contre"
    assert xp._p_bootstrap([(10, 8, 0, 0)], 200, 7) == 1.0, "rien d'écarté"


# --------------------------------------------------------------------------- #
# L'inversion des contextes perdants, pré-inscrite le 01/12
# --------------------------------------------------------------------------- #

FIN_INVERSION = LIMITE_GEL                    # 30/12 00:00 UTC


def _periode(n=600, apres=1):
    """n entrées réparties du 01/12 au 30/12, puis `apres` entrées au-delà.
    Contexte de I1 (un tiers) : la course gagne 35 % (inversée 65 %) ; les
    autres gagnent 60 %. I2 tombe au hasard de l'issue ; I3 n'a jamais sa
    variable."""
    pas = (FIN_INVERSION - DEBUT_GEL) // n
    sortie = []
    for i in range(n + apres):
        f1 = i % 3 == 0
        gagne = (i % 20 < 7) if f1 else (i % 10 < 6)
        ts = (DEBUT_GEL + i * pas if i < n
              else FIN_INVERSION + 60 * (i - n))
        sortie.append(Exemple(
            ts_sec=ts, pair=f"P{i % 3}_otc", gagne=gagne, contexte={
                "taille_bougie": 1.2 if f1 else (0.8 if i % 2 else 1.5),
                "amplitude_serie": 1.5 if (i // 10) % 4 == 0 else 1.0}))
    return sortie


def test_le_gel_de_l_inversion_tient(monkeypatch):
    doc = json.loads((RACINE / "docs" / "preinscription_inversion.json")
                     .read_text(encoding="utf-8"))
    assert doc == xp.PARAMETRES_INVERSION
    assert em.empreinte(doc) == xp.EMPREINTE_INVERSION
    assert xp._instant(doc["donnees"]["fin_utc"]) == FIN_INVERSION
    # Les contextes sont ceux des filtres, coupe pour coupe.
    filtres = xp.PARAMETRES_FILTRES["filtres"]
    for k in "1234":
        assert doc["inversions"][f"I{k}"]["contexte"] == \
            filtres[f"F{k}"]["ecarte"]
    autre = json.loads(json.dumps(doc))
    autre["regard"]["seuil_de_rentabilite"] = 0.5
    monkeypatch.setattr(xp, "PARAMETRES_INVERSION", autre)
    assert "erreur" in xp.confirmation_inversion(_periode())
    assert "fermée" in xp.texte_inversion(xp.confirmation_inversion([]))


def test_l_inversion_ne_montre_aucun_taux_avant_le_regard():
    avant = [_neuve(i, False, debut=DEBUT_GEL - 86400, taille_bougie=1.2)
             for i in range(30)]
    c = xp.confirmation_inversion(avant + _periode(apres=0)[:500])
    assert c["n"] == 500 and "verdicts" not in c
    assert c["dans_le_contexte"]["I1"] == 167
    assert c["dans_le_contexte"]["I3"] == 0
    assert not any("gagn" in k or "invers" in k for k in c)
    sortie = xp.texte_inversion(c)
    assert "500 entrées acquises" in sortie
    assert "Aucun taux avant le regard du 30/12" in sortie
    assert "%" not in sortie


def test_au_regard_du_30_12_l_inversion_qui_gagne_est_confirmee():
    c = xp.confirmation_inversion(_periode(apres=5))
    assert c["n"] == 600, "les entrées d'après le 30/12 n'entrent pas"
    v = c["verdicts"]
    assert v["I1"]["inversees"] == [200, 130] and v["I1"]["confirmee"]
    assert not v["I2"]["confirmee"], "I2 tombe au hasard de l'issue"
    assert v["I3"]["inversees"] == [0, 0] and v["I3"]["p"] == 1.0
    assert not v["I3"]["confirmee"]
    sortie = xp.texte_inversion(c)
    assert "I1 à l'inverse quand la bougie d'entrée" in sortie
    assert "✅ confirmée" in sortie and "❌ non confirmée" in sortie
    assert "inversées 65.0% sur 200" in sortie


def test_l_inversion_d_un_contexte_qui_ne_perd_pas_n_est_pas_confirmee():
    # Le contexte de I1 gagne 50 % : inversé, 50 %, sous le point mort.
    entrees = []
    pas = (FIN_INVERSION - DEBUT_GEL) // 600
    for i in range(600):
        entrees.append(_neuve(i, i % 2 == 0, pas=pas,
                              taille_bougie=1.2 if i % 3 == 0 else 0.8))
    entrees.append(_neuve(0, True, debut=FIN_INVERSION))
    v = xp.confirmation_inversion(entrees)["verdicts"]["I1"]
    assert not v["confirmee"] and v["p"] > 0.5


def test_une_inversion_au_dessus_du_seuil_sans_preuve_n_est_pas_confirmee():
    # Le contexte de I1 gagne 46 % : inversé, 54 %, au-dessus du point mort,
    # mais sur 200 entrées ce n'est pas significatif.
    entrees = []
    pas = (FIN_INVERSION - DEBUT_GEL) // 600
    for i in range(600):
        f1 = i % 3 == 0
        entrees.append(_neuve(i, (i % 50 < 23) if f1 else (i % 2 == 0),
                              pas=pas, taille_bougie=1.2 if f1 else 0.8))
    entrees.append(_neuve(0, True, debut=FIN_INVERSION))
    v = xp.confirmation_inversion(entrees)["verdicts"]["I1"]
    n, g = v["inversees"]
    assert g / n > 0.5208 and v["p"] > 0.1
    assert not v["confirmee"]


def test_trop_peu_d_entrees_au_30_12_l_inversion_est_non_concluante():
    c = xp.confirmation_inversion(_periode(n=250))
    assert c["verdicts"] == {"non_concluante": True}
    assert "non concluante, 250 entrées" in xp.texte_inversion(c)


def test_le_verdict_de_l_inversion_ne_bouge_plus():
    rendu = xp.confirmation_inversion(_periode())
    assert xp.confirmation_inversion(_periode(n=100, apres=0), rendu) == \
        rendu
    autre = {**rendu, "empreinte": "0" * 64}
    assert "verdicts" not in xp.confirmation_inversion(
        _periode(n=100, apres=0), autre)


def test_le_bootstrap_contre_le_seuil():
    s = xp.PARAMETRES_INVERSION["regard"]["seuil_de_rentabilite"]
    assert xp._p_contre_seuil([(10, 8)], s, 200, 7) == 0.0
    assert xp._p_contre_seuil([(10, 5)], s, 200, 7) == 1.0
    assert xp._p_contre_seuil([], s, 200, 7) == 1.0
    assert xp._p_contre_seuil([(48, 25)], s, 200, 7) == 1.0, \
        "25/48, le point mort exact, compte contre"
    # Un bloc sur deux sous le seuil : environ la moitié des tirages.
    p = xp._p_contre_seuil([(10, 9), (10, 1)], s, 2000, 7)
    assert 0.6 < p < 0.9


def test_les_experiences_portent_l_inversion():
    r = experiences(_reference(), lambda e: True, fenetre=3)
    assert r["inversion"]["n"] == 0
    sortie = texte(r)
    assert "Inversion des contextes perdants" in sortie
    assert sortie.index("Confirmation des filtres") < sortie.index(
        "Inversion des contextes perdants")
    assert not re.search(r"<(?!/?b>)", sortie)
    rendu = xp.confirmation_inversion(_periode())
    r = experiences(_reference(), lambda e: True, fenetre=3,
                    ancienne_inversion=rendu)
    assert r["inversion"] == rendu
