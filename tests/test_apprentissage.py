"""L'apprentissage : ce que les pertes enseignent, et seulement ce qu'elles
prouvent (SPEC §3.4, §3.5)."""

from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from maxprofit.apprentissage.contexte import contexte
from maxprofit.apprentissage.historique import exemples_historiques
from maxprofit.apprentissage.lecons import (
    COUVERTURE_MAX, SEUIL, Apprentissage, Exemple, Tranche, apprendre,
    autopsie, wilson)
from maxprofit.core.types import Candle, Direction, Signal

T0 = 1_790_000_040


def _bougie(i, o, c, pair="EURUSD_otc"):
    return Candle(pair=pair, tf_sec=60, ts_sec=T0 + 60 * i, open=o,
                  high=max(o, c) + 0.0001, low=min(o, c) - 0.0001, close=c,
                  tick_count=10, complete=True)


def _serie(mouvements, depart=1.1):
    prix, sortie = depart, []
    for i, m in enumerate(mouvements):
        sortie.append(_bougie(i, round(prix, 5), round(prix + m, 5)))
        prix += m
    return sortie


# --- le contexte ------------------------------------------------------------

def test_le_contexte_est_ORIENTE_dans_le_sens_du_trade():
    """Une même règle doit valoir pour un CALL et pour un PUT : un marché qui
    baisse est « contre » un CALL et « avec » un PUT."""
    baisse = _serie([-0.0002] * 300)
    call, put = contexte(baisse, True), contexte(baisse, False)
    assert call["elan_15m"] < 0 < put["elan_15m"]
    assert call["tendance_h1"] < 0 < put["tendance_h1"]
    assert call["elan_15m"] == pytest.approx(-put["elan_15m"])
    assert call["bougies_contre"] == 300 and put["bougies_contre"] == 0


def test_le_contexte_reprend_ce_que_la_strategie_a_vu():
    serie = _serie([0.0001, -0.0001] * 150)
    ctx = contexte(serie, True, {"niveau": 1.1, "touches": 3.0,
                                 "entrees_deja_offertes": 1.0})
    assert ctx["touches"] == 3.0 and ctx["entrees_deja_offertes"] == 1.0
    assert "distance_niveau" in ctx


# --- les leçons -------------------------------------------------------------

def _exemples(n, regle_perdante=True, graine=7):
    """Des signaux où « élan très contraire » perd 30 % du temps et le reste
    gagne 60 % — sur TOUTE la période, étalonnage et validation."""
    alea = random.Random(graine)
    sortie = []
    for i in range(n):
        elan = alea.uniform(-3, 3)
        perdant = regle_perdante and elan < -1.8
        gagne = alea.random() < (0.30 if perdant else 0.60)
        sortie.append(Exemple(T0 + 60 * i, "EURUSD_otc",
                              {"elan_15m": elan,
                               "heure_utc": float(i % 24)}, gagne))
    return sortie


def test_un_contexte_qui_perd_VRAIMENT_devient_une_lecon():
    a = apprendre(_exemples(1500))
    assert a.regles, a.resume()
    regle = a.regles[0]
    assert regle.tranche.caracteristique == "elan_15m"
    assert regle.tranche.haut is not None and regle.tranche.haut < -1
    assert regle.taux < SEUIL and regle.taux_validation < SEUIL
    assert a.taux_validation_apres > a.taux_validation_avant
    assert a.ecarte({"elan_15m": -2.5}) is not None
    assert a.ecarte({"elan_15m": 1.0}) is None


def test_le_HASARD_ne_devient_pas_une_lecon():
    """Aucun contexte ne perd : aucune leçon, et c'est un résultat."""
    a = apprendre(_exemples(1500, regle_perdante=False))
    assert a.regles == ()
    assert "Aucune leçon active" in a.resume()


def test_trop_peu_de_signaux_pour_apprendre():
    a = apprendre(_exemples(80))
    assert a.regles == () and "il en faut" in a.note


def test_une_lecon_qui_ne_se_CONFIRME_pas_reste_candidate():
    """Perdante sur l'étalonnage, gagnante ensuite : du hasard, pas une
    leçon."""
    exemples = _exemples(1500)
    coupure = int(len(exemples) * 0.7)
    retournes = exemples[:coupure] + [
        Exemple(e.ts_sec, e.pair, e.contexte,
                True if e.contexte["elan_15m"] < -1.8 else e.gagne)
        for e in exemples[coupure:]]
    a = apprendre(retournes)
    assert all(r.tranche.caracteristique != "elan_15m" for r in a.regles)
    assert any(r.tranche.caracteristique == "elan_15m" for r in a.candidates)


def test_les_lecons_n_ecartent_jamais_plus_que_le_plafond():
    """Un filtre qui ne laisse rien passer ne perd jamais — et ne fait plus
    aucune session."""
    alea = random.Random(3)
    exemples = [Exemple(T0 + 60 * i, "X", {"elan_15m": alea.uniform(-3, 3)},
                        alea.random() < 0.40) for i in range(2000)]
    a = apprendre(exemples)
    ecartes = sum(a.ecarte(e.contexte) is not None for e in exemples)
    assert ecartes / len(exemples) <= COUVERTURE_MAX + 1e-9


def test_wilson_encadre_la_proportion():
    bas, haut = wilson(30, 100)
    assert bas < 0.30 < haut
    assert wilson(0, 0) == (0.0, 1.0)


def test_l_apprentissage_survit_a_la_serialisation():
    a = apprendre(_exemples(1500))
    relu = Apprentissage.from_dict(a.to_dict())
    assert relu.to_dict() == a.to_dict()
    assert relu.ecarte({"elan_15m": -2.5}) is not None


def test_tranche_libelle_lisible():
    t = Tranche("elan_15m", None, -1.2)
    assert "élan" in t.libelle() and "-1.20" in t.libelle()
    assert "13 h" in Tranche("heure_utc", 12.0, 15.0).libelle().replace(
        "12 h", "13 h")


# --- l'autopsie ---------------------------------------------------------------

def test_l_autopsie_dit_quand_c_est_la_VARIANCE():
    texte = autopsie([("EURUSD_otc", "call", {"elan_15m": 0.5})] * 3, None)
    assert "variance" in texte and "3 pertes d'affilée" in texte


def test_l_autopsie_repere_un_POINT_COMMUN_sans_en_faire_une_regle():
    a = apprendre(_exemples(1500))
    a.regles = ()                        # établi, mais pas encore actif
    pas = [("EURUSD_otc", "call", {"elan_15m": -2.6})] * 3
    texte = autopsie(pas, a)
    assert "point commun" in texte
    assert "seule session" in texte, "une session ne fait pas une règle"


# --- le rejeu de l'historique --------------------------------------------------

class _StrategieToujoursCall:
    p = SimpleNamespace(lookback=25, expiry_sec=120)

    def on_bar(self, vue):
        return Signal(pair=vue.pair, direction=Direction.CALL,
                      decided_at_ms=vue.now_ms, expiry_sec=120,
                      features={"touches": 2.0})


def test_le_rejeu_juge_chaque_signal_a_l_echeance():
    serie = _serie([0.0001] * 40 + [-0.0001] * 40)
    exemples = exemples_historiques({"EURUSD_otc": serie},
                                    _StrategieToujoursCall(), echeance_sec=120)
    assert exemples, "des signaux ont été émis"
    assert exemples[0].gagne is True, "le marché montait à l'échéance"
    assert exemples[-1].gagne is False, "il baissait à la fin"
    assert all(e.contexte.get("touches") == 2.0 for e in exemples)
    # Sans bougie à l'échéance, pas d'exemple : on ne devine pas l'issue.
    assert max(e.ts_sec for e in exemples) <= serie[-1].ts_sec - 120 + 60


def test_le_fil_reapprend_depuis_la_base_et_le_DIT(tmp_path, monkeypatch):
    import time as _t

    from maxprofit.live import apprenti as mod
    from maxprofit.store.db import open_read_write
    from maxprofit.store.market import MarketWriter

    class Strategie(_StrategieToujoursCall):
        def __init__(self, p=None):
            pass

    maintenant = int(_t.time()) // 60 * 60
    conn = open_read_write(tmp_path / "m.db")
    bougies = [Candle(pair="EURUSD_otc", tf_sec=60,
                      ts_sec=maintenant - 60 * (200 - i), open=1.1,
                      high=1.1003, low=1.0997,
                      close=round(1.1 + 0.0001 * ((i * 7) % 5 - 2), 5),
                      tick_count=10, complete=True) for i in range(200)]
    MarketWriter(conn).upsert_candles(bougies)
    messages = []
    course = SimpleNamespace(
        strategie=Strategie(), etat=SimpleNamespace(apprentissage=None),
        _prevenir=messages.append, seuil_contre_heure=3.3)
    course.strategie.p = SimpleNamespace(lookback=25, expiry_sec=120,
                                         tolerance_pct=0.02)
    monkeypatch.setattr(
        "maxprofit.live.plan_demo.dans_la_plage_de_calibration",
        lambda tol, f: True)
    apprenti = mod.Apprenti(course, lambda: open_read_write(tmp_path / "m.db"),
                            ("EURUSD_otc",))
    apprenti.apprendre_une_fois()
    assert course.etat.apprentissage is not None
    assert course.etat.apprentissage.n > 0
    assert messages and "Apprentissage" in messages[-1]
    # Étape 3 : les signaux sans issue décisive sont relevés au passage,
    # avec leur sens, et chaque signal a son niveau de zone.
    exemples = course.rejeu_en_memoire[0]
    sans_issue = course.sans_issue_en_memoire
    assert isinstance(sans_issue, list)
    assert all(s["issue"] in ("egalite", "manquante") and "call" in s
               for s in sans_issue)
    assert not ({(e.pair, e.ts_sec) for e in exemples}
                & {(s["pair"], s["ts_sec"]) for s in sans_issue})
    assert set(course.niveaux_en_memoire) == (
        {(e.pair, e.ts_sec) for e in exemples}
        | {(s["pair"], s["ts_sec"]) for s in sans_issue})
    simulations = course.etat.apprentissage.simulations
    assert "ZoneH1 (15 min), comme en direct" in simulations
    assert course.etat.apprentissage.laboratoire, "le laboratoire est calculé"
    # Le protocole OTC accompagne le rejeu, sur les mêmes bougies, et se
    # sauve avec l'état : il doit traverser le JSON.
    import json

    from maxprofit.live.protocole import texte
    proto = json.loads(json.dumps(
        course.etat.apprentissage.laboratoire["protocole"]))
    assert proto["exp001"]["paires"]["EURUSD_otc"]["lues"] == 200
    assert proto["exp002"]["observees"] == 200 - 103
    assert "EXP-004" in texte(proto)
    # /potentiel accompagne aussi le rejeu, et se sauve avec l'état.
    from maxprofit.live.potentiel import texte as texte_potentiel
    pot = json.loads(json.dumps(
        course.etat.apprentissage.laboratoire["potentiel"]))
    assert texte_potentiel(pot).startswith("🎯")
    conn.close()


def test_les_paires_sont_jugees_sur_les_signaux_confirmes(tmp_path,
                                                         monkeypatch):
    import time as _t

    from maxprofit.live import apprenti as mod
    from maxprofit.store.db import open_read_write
    from maxprofit.store.market import MarketWriter

    class Strategie(_StrategieToujoursCall):
        def __init__(self, p=None):
            pass

    maintenant = int(_t.time()) // 60 * 60
    conn = open_read_write(tmp_path / "m.db")
    MarketWriter(conn).upsert_candles([
        Candle(pair="EURUSD_otc", tf_sec=60, ts_sec=maintenant - 60 * (200 - i),
               open=1.1, high=max(1.1, c), low=min(1.1, c), close=c,
               tick_count=10, complete=True)
        for i, c in ((i, round(1.1 + 0.0004 * ((i * 7) % 5 - 2), 5))
                     for i in range(200))])
    conn.close()
    course = SimpleNamespace(
        strategie=Strategie(), etat=SimpleNamespace(apprentissage=None),
        _prevenir=lambda m: None, seuil_contre_heure=None,
        confirmation_m1="suivante")
    course.strategie.p = SimpleNamespace(lookback=25, expiry_sec=120,
                                         tolerance_pct=0.02)
    monkeypatch.setattr(
        "maxprofit.live.plan_demo.dans_la_plage_de_calibration",
        lambda tol, f: True)
    mod.Apprenti(course, lambda: open_read_write(tmp_path / "m.db"),
                 ("EURUSD_otc",)).apprendre_une_fois()
    a = course.etat.apprentissage
    n_confirmes = a.par_paire.get("EURUSD_otc", (0, 0))[0]
    assert 0 < n_confirmes == a.n, "on apprend sur les entrées confirmées"
    assert a.par_distance is not None
    assert a.laboratoire["paires_jugees_sur"] == "suivante"
    assert "experiences" in a.laboratoire
    assert mod._avec_zone_confirmee(a.laboratoire)
    # Les trois stratégies simples (/simples) : mesurées, sauvables, au
    # journal du protocole.
    import json
    from maxprofit.live.simples import texte as texte_simples
    simples = a.laboratoire["simples"]
    assert "blocs" not in json.dumps(simples)
    assert "Trois stratégies simples" in texte_simples(simples)
    assert any(h[0] == "EXP-030 mom7_vertes"
               for h in a.laboratoire["protocole"]["hypotheses"])
    # L'étape 0 des ticks : mesurée au rejeu, sauvable, en lecture seule.
    assert "controles" in a.laboratoire["ticks"]
    json.dumps(a.laboratoire["ticks"])
    # Sans confirmation, tous les signaux de ZoneH1 comptent : davantage.
    course.confirmation_m1 = "0"
    mod.Apprenti(course, lambda: open_read_write(tmp_path / "m.db"),
                 ("EURUSD_otc",)).apprendre_une_fois()
    assert course.etat.apprentissage.n > n_confirmes


def test_aucune_lecon_ne_se_fait_PAS_passer_pour_une_absence_de_lien():
    """276 signaux : seul un contexte perdant deux fois sur trois pouvait
    être établi, et le message disait « c'est ce qu'il a mesuré »."""
    from maxprofit.apprentissage.lecons import taux_detectable

    a = apprendre(_exemples(276, regle_perdante=False))
    texte = a.resume()
    assert "Ce n'est PAS la preuve que les pertes sont sans lien" in texte
    assert taux_detectable(193) <= 0.31
    assert taux_detectable(2000) > 0.44, "plus d'historique, plus de finesse"


def test_le_rejeu_juge_le_MEME_signal_a_plusieurs_echeances():
    serie = _serie([0.0001] * 40 + [-0.0001] * 40)
    exemples = exemples_historiques({"EURUSD_otc": serie},
                                    _StrategieToujoursCall(), echeance_sec=120,
                                    echeances=(60, 120))
    assert all(set(e.issues) <= {60, 120} for e in exemples)
    assert all(e.issues.get(120) == e.gagne for e in exemples)


def test_la_comparaison_des_echeances_survit_et_s_affiche():
    alea = random.Random(5)
    exemples = [Exemple(T0 + 60 * i, "X", {"elan_15m": 0.0}, g,
                        issues={600: alea.random() < 0.5, 900: g})
                for i, g in enumerate(alea.random() < 0.6
                                      for _ in range(300))]
    a = apprendre(exemples)
    assert set(a.echeances) == {600, 900}
    n, g, nr, gr = a.echeances[900]
    assert n == 300 and nr == 90
    relu = Apprentissage.from_dict(a.to_dict())
    assert relu.echeances == a.echeances
    texte = relu.texte_echeances()
    assert "10 min" in texte and "15 min" in texte


def test_le_contexte_VOIT_la_chute_de_l_heure_en_cours():
    """AUD/CAD, 2026-09-30 : la tendance H1 lisait les heures closes, la
    chute de vingt minutes était dans l'heure en cours. Le contexte d'un
    CALL doit la montrer comme CONTRE le trade."""
    montee = [0.0001] * 280                        # heures closes : hausse
    chute = [-0.0005] * 20                         # heure en cours : chute
    serie = _serie(montee + chute)
    ctx = contexte(serie, True)
    assert ctx["tendance_h1"] > 0, "les heures closes montaient"
    assert ctx["mouvement_heure"] < 0 and ctx["elan_30m"] < 0


def test_lecons_montre_le_taux_AVEC_et_CONTRE_le_mouvement_de_l_heure():
    """La question posée, captures à l'appui : la stratégie prend position
    contre le mouvement de l'heure en cours. Le rejeu doit y répondre en
    chiffres, dans un sens comme dans l'autre."""
    alea = random.Random(11)
    exemples = []
    for i in range(900):
        m = alea.uniform(-4, 4)
        exemples.append(Exemple(T0 + 60 * i, "X", {"mouvement_heure": m},
                                alea.random() < (0.35 if m < -1.5 else 0.62)))
    texte = apprendre(exemples).resume()
    assert "Avec ou contre le mouvement" in texte
    assert "le plus contre" in texte and "le plus avec" in texte
    ligne_contre = next(l for l in texte.splitlines() if "le plus contre" in l)
    assert "⚠" in ligne_contre, ligne_contre


def test_l_autopsie_donne_les_mouvements_bruts_de_chaque_pas():
    ctx = {"mouvement_heure": -3.2, "elan_30m": -2.1, "tendance_h1": 1.5}
    texte = autopsie([("USDCAD_otc", "put", ctx)], None)
    assert "heure en cours -3.2" in texte and "3 h closes +1.5" in texte


def test_aucun_texte_de_l_apprentissage_ne_casse_le_HTML_de_Telegram():
    """Un « < » nu fait rejeter le message entier : /lecons ne répondait
    plus rien."""
    import re

    a = apprendre(_exemples(1500))
    for texte in (a.resume(), autopsie([("X", "call", {"elan_15m": -2.6,
                                                       "mouvement_heure": -3})],
                                       a)):
        sans_balises = re.sub(r"</?(b|i|code)>", "", texte)
        assert "<" not in sans_balises and ">" not in sans_balises, texte


def test_lecons_donne_le_taux_de_chaque_PAIRE_sur_le_rejeu():
    """« Les paires qui font perdre » : les ordres réels n'en comptent
    qu'une dizaine par paire, le rejeu dix fois plus."""
    alea = random.Random(2)
    exemples = [Exemple(T0 + 60 * i, p, {"elan_15m": 0.0},
                        alea.random() < (0.30 if p == "USDCAD_otc" else 0.62))
                for i, p in enumerate(["EURUSD_otc", "USDCAD_otc"] * 150)]
    a = apprendre(exemples)
    assert a.par_paire["USDCAD_otc"][0] == 150
    texte = a.resume()
    ligne = next(l for l in texte.splitlines() if "USDCAD" in l)
    assert "⚠" in ligne, ligne
    assert "⚠" not in next(l for l in texte.splitlines() if "EURUSD :" in l)
    assert Apprentissage.from_dict(a.to_dict()).par_paire == a.par_paire


# --- la pénétration dans la zone (20/12) ------------------------------------

def _plate(n, prix=1.1010):
    return [Candle(pair="EURUSD_otc", tf_sec=60, ts_sec=T0 + 60 * i,
                   open=prix, high=prix + 0.0001, low=prix - 0.0001,
                   close=prix, tick_count=10, complete=True)
            for i in range(n)]


def _avec(bougies, k, o, h, l, c):
    b = bougies[k]
    bougies[k] = Candle(pair=b.pair, tf_sec=60, ts_sec=b.ts_sec, open=o,
                        high=h, low=l, close=c, tick_count=10, complete=True)
    return bougies


def test_la_penetration_mesure_les_meches_puis_les_clotures():
    """Support à 1.1000 : une mèche à 1.0997, une clôture restée à 1.1008.
    La zone est traversée par la mèche, pas par la clôture : un rejet."""
    bougies = _avec(_plate(300), -1, 1.1010, 1.1012, 1.0997, 1.1008)
    amplitude = (59 * 0.0002 + 0.0015) / 60
    ctx = contexte(bougies, True, {"niveau": 1.1000})
    assert ctx["penetration_meche"] == pytest.approx(0.0003 / amplitude,
                                                     abs=1e-3)
    assert ctx["penetration_cloture"] == pytest.approx(-0.0008 / amplitude,
                                                       abs=1e-3)
    # Une clôture passée sous le support, puis revenue : une réintégration.
    bougies = _avec(bougies, -4, 1.1010, 1.1011, 1.0996, 1.0998)
    ctx = contexte(bougies, True, {"niveau": 1.1000})
    assert ctx["penetration_cloture"] > 0 and ctx["penetration_meche"] > 0
    # Hors des 15 dernières bougies, elle ne compte plus.
    loin = _avec(_plate(300), -16, 1.1010, 1.1011, 1.0990, 1.0995)
    ctx = contexte(loin, True, {"niveau": 1.1000})
    assert ctx["penetration_meche"] < 0 and ctx["penetration_cloture"] < 0


def test_la_penetration_est_orientee_pour_une_resistance():
    """Résistance à 1.1020, mèche à 1.1023 : traversée par le haut."""
    bougies = _avec(_plate(300), -1, 1.1010, 1.1023, 1.1008, 1.1012)
    ctx = contexte(bougies, False, {"niveau": 1.1020})
    assert ctx["penetration_meche"] > 0 > ctx["penetration_cloture"]
    assert "penetration_meche" not in contexte(bougies, False)


def test_la_penetration_reste_en_observation_jamais_une_lecon():
    """Une tranche de pénétration qui perd franchement, sur l'étalonnage
    ET la validation, reste candidate : la leçon est une marque en étude
    jusqu'à son regard. Les autres caractéristiques gardent leurs leçons."""
    alea = random.Random(5)
    exemples = []
    for i in range(1500):
        elan, pen = alea.uniform(-3, 3), alea.uniform(-3, 3)
        perdant = elan < -1.8 or pen > 1.8
        exemples.append(Exemple(
            T0 + 60 * i, "EURUSD_otc",
            {"elan_15m": elan, "penetration_meche": pen,
             "heure_utc": float(i % 24)},
            alea.random() < (0.30 if perdant else 0.60)))
    a = apprendre(exemples)
    assert any(r.tranche.caracteristique == "elan_15m" for r in a.regles)
    assert all(r.tranche.caracteristique != "penetration_meche"
               for r in a.regles)
    assert any(r.tranche.caracteristique == "penetration_meche"
               for r in a.candidates)
    assert a.ecarte({"penetration_meche": 2.5}) is None
    texte = a.resume()
    assert "Pénétration dans la zone</b> (en observation, jamais appliquée" \
        in texte
    profond = next(l for l in texte.splitlines() if "le plus profond" in l)
    assert "⚠" in profond, profond
    assert "le moins profond" in texte


def test_l_apprentissage_d_avant_la_penetration_est_refait_au_demarrage():
    from maxprofit.apprentissage.lecons import StatTranche
    from maxprofit.live.apprenti import _mesure_tout

    def avec(*noms):
        return SimpleNamespace(suspects={}, par_distance={}, statistiques=tuple(
            StatTranche(Tranche(n, None, 0.0), 100, 0.5) for n in noms))
    assert not _mesure_tout(avec("elan_30m", "mouvement_heure"))
    assert _mesure_tout(avec("elan_30m", "mouvement_heure",
                             "penetration_meche"))


def test_la_photo_de_l_ordre_montre_la_penetration():
    from maxprofit.live.plan_demo import texte_du_contexte
    s = Signal(pair="EURUSD_otc", direction=Direction.CALL,
               decided_at_ms=T0 * 1000, expiry_sec=900)
    texte = texte_du_contexte({"contact_rang": 1.0, "penetration_meche": 1.354,
                               "penetration_cloture": -3.61}, s)
    assert ("1er contact avec la zone · pénétration : mèches +1.4, clôtures "
            "-3.6 ampl.") in texte


# --- le taux par contact avec la zone, compté comme sur l'image (27/12) ------

def _par_rang_exemples():
    """2e contact : 70 gagnés sur 100 ; 3e : 50 ; 4e et 5e : 30 sur 100."""
    sortie = []
    for k, n, gagnes in ((2, 100, 70), (3, 100, 50), (4, 60, 18), (5, 40, 12)):
        for i in range(n):
            sortie.append(Exemple(
                T0 + 60 * (1000 * k + i), "EURUSD_otc",
                {"contact_rang": float(k), "contact_precedent_min": 5.0 * k},
                i < gagnes))
    return sortie


def test_lecons_donne_le_taux_de_chaque_contact():
    a = apprendre(_par_rang_exemples())
    assert a.par_rang == {2: (100, 70), 3: (100, 50), 4: (100, 30)}
    texte = a.resume()
    assert "Contacts avec la zone</b> (comptés comme sur l'image" in texte
    assert "\n  2e contact (1er retour sur la zone) : 70% sur 100" in texte
    lignes = [l for l in texte.splitlines() if "contact" in l and " sur " in l]
    assert "⚠" not in lignes[1] and lignes[1].startswith("  3e contact : 50%")
    assert lignes[2].startswith("  4e contact ou plus : 30% sur 100")
    assert lignes[2].endswith("⚠")
    # Les cas soupçonnés, comptés sur les mêmes signaux.
    assert a.suspects["contact_recent"] == (300, 150, 0, 0)
    assert a.suspects["troisieme_contact"] == (200, 80, 100, 70)
    # Conservés au passage par la base.
    relu = Apprentissage.from_dict(a.to_dict())
    assert relu.par_rang == a.par_rang and relu.suspects == a.suspects
    vieux = Apprentissage.from_dict({"par_contact": {"0": [9, 5]}})
    assert vieux.par_rang is None and vieux.suspects is None


def test_un_apprentissage_d_avant_les_cas_soupconnes_est_refait():
    from maxprofit.apprentissage.lecons import StatTranche
    from maxprofit.live.apprenti import _mesure_tout
    stats = tuple(StatTranche(Tranche(n, None, 0.0), 100, 0.5) for n in
                  ("elan_30m", "mouvement_heure", "penetration_meche"))
    assert not _mesure_tout(SimpleNamespace(statistiques=stats, suspects=None))
    assert not _mesure_tout(SimpleNamespace(statistiques=stats, suspects={}))
    assert _mesure_tout(SimpleNamespace(statistiques=stats, suspects={},
                                        par_distance={}))


def test_le_bilan_donne_le_taux_reel_par_contact():
    import time as _t

    from test_criteres import _ordre

    from maxprofit.live.plan_demo import texte_du_bilan
    ordres = [_ordre(i, g) for i, g in enumerate(
        [True, True, False, True, False, False, True])]
    for e, k in zip(ordres, (2, 2, 2, 3, 3, 6)):
        e.brut = {"contexte": {"pas": 1, "contact_rang": float(k)}}
    # Un ordre d'avant le 27/12 : le compteur de la stratégie n'en dit rien.
    ordres[6].brut = {"contexte": {"pas": 1, "entrees_deja_offertes": 0.0}}
    texte = texte_du_bilan(ordres, int(_t.time()))
    assert ("\n<b>Par contact avec la zone</b> (comptés comme sur l'image, "
            "ordres depuis le 27/12)\n2e contact (1er retour sur la zone) : "
            "2/3 gagnés") in texte
    assert "\n3e contact : 1/2 gagnés" in texte
    assert "\n4e contact ou plus : 0/1 gagnés" in texte
