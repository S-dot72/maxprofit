"""Le renfort après deux pertes d'affilée (09/12 : « aucune règle ne peut
garantir que l'ordre suivant va gagner mais il peut augmenter ses chances
de gagner »). Après deux pertes réelles, l'ordre suivant ne part que sur un
signal ni contre l'heure en cours ni écarté par une leçon ; le reste du
temps, ces deux filtres ne font que marquer.

En étude depuis le 09/12 au matin (`None`) : la course n'écarte rien, /bilan
compare les ordres qu'il aurait gardés et ceux qu'il aurait écartés. Ces
tests gardent la mécanique prête à être appliquée."""

from __future__ import annotations

import pytest

from maxprofit.core.types import Direction, Signal
from maxprofit.execution.journal import JournalExecution
from maxprofit.live import plan_demo
from maxprofit.live.plan_demo import CoursePlanDemo

from test_plan_demo import (PAIRES_TEST, T0_MS, CourtierFactice,
                            LecteurAvecBougies, LecteurFactice, _plan)

DEUX_PERTES = [(2, "loose"), (1, "loose")]


@pytest.fixture
def course(tmp_path, monkeypatch):
    monkeypatch.setattr(plan_demo, "RENFORT_APRES_PERTES", 2)
    journal = JournalExecution(tmp_path / "exec.db", campagne="r")
    c = CoursePlanDemo(LecteurFactice(), CourtierFactice([]), journal,
                       _plan(sessions=10), PAIRES_TEST)
    yield c
    journal.close()


def _retenu(paire, **marques):
    signal = Signal(pair=paire, direction=Direction.CALL,
                    decided_at_ms=T0_MS, expiry_sec=900, reason="t")
    return (signal, dict(marques), 0, [])


def _resultats(c, monkeypatch, resultats):
    appels = []
    monkeypatch.setattr(c.journal, "derniers_resultats",
                        lambda n=10: appels.append(n) or resultats[:n])
    return appels


def test_sans_deux_pertes_rien_ne_change(course, monkeypatch):
    _resultats(course, monkeypatch, [(2, "loose"), (1, "win")])
    retenus = [_retenu("A_otc", marque_contre_heure=1.0), _retenu("B_otc")]
    assert course._renforcer_apres_pertes(retenus) == retenus
    assert all("renfort" not in r[1] for r in retenus)
    assert course._renfort_actif is False


def test_apres_deux_pertes_seuls_les_signaux_eprouves_partent(course,
                                                                monkeypatch):
    _resultats(course, monkeypatch, DEUX_PERTES)
    heure = _retenu("A_otc", marque_contre_heure=1.0)
    lecon = _retenu("B_otc", marque_lecon=1.0)
    autre = _retenu("C_otc", marque_niveau_evident=1.0)   # en étude : passe
    propre = _retenu("D_otc")
    gardes = course._renforcer_apres_pertes([heure, lecon, autre, propre])
    assert [r[0].pair for r in gardes] == ["C_otc", "D_otc"]
    assert autre[1]["renfort"] == 1.0 and propre[1]["renfort"] == 1.0
    assert "renfort" not in heure[1] and "renfort" not in lecon[1]
    assert course._renfort_actif is True
    assert course.etat.activite_depuis(10 ** 6)["renfort"] == 2
    assert "renfort après 2 pertes : 2 signal(aux) non joué(s)" in \
        plan_demo.texte_activite(course.etat.activite_depuis(10 ** 6), 12)


def test_une_egalite_ne_compte_pas_un_gain_remet_a_zero(course,
                                                        monkeypatch):
    resultats = []
    _resultats(course, monkeypatch, resultats)
    retenus = [_retenu("A_otc", marque_lecon=1.0)]
    resultats[:] = [(3, "loose"), (2, "draw"), (1, "loose")]
    assert course._renforcer_apres_pertes(list(retenus)) == []
    resultats[:] = [(3, "loose"), (2, "win"), (1, "loose")]
    assert course._renforcer_apres_pertes(list(retenus)) == retenus


def test_la_regle_se_coupe(course, monkeypatch):
    monkeypatch.setattr(plan_demo, "RENFORT_APRES_PERTES", None)
    appels = _resultats(course, monkeypatch, DEUX_PERTES)
    retenus = [_retenu("A_otc", marque_contre_heure=1.0)]
    assert course._renforcer_apres_pertes(retenus) == retenus
    assert appels == [], "ni pause ni renfort : le journal n'est pas lu"
    assert course._ligne_renfort() == ""


def test_la_recherche_choisit_le_signal_que_le_renfort_garde(tmp_path,
                                                             monkeypatch):
    """Dans le même passage : le signal marqué contre l'heure est laissé, un
    autre actif part à sa place, et son contexte (journalisé avec l'ordre)
    porte `renfort`."""
    monkeypatch.setattr(plan_demo, "RENFORT_APRES_PERTES", 2)
    lecteur = LecteurAvecBougies(fin_ts=1_790_000_040)   # minute pleine
    monkeypatch.setattr(plan_demo.time, "time", lambda: lecteur.fin + 70)

    marques = {"A_otc": {"marque_contre_heure": 1.0}, "B_otc": {}}

    def course_sur(resultats):
        journal = JournalExecution(tmp_path / f"e{len(resultats)}.db",
                                   campagne="r")
        c = CoursePlanDemo(lecteur, CourtierFactice([]), journal,
                           _plan(sessions=10), ("A_otc", "B_otc"))
        c.univers = lambda: ["A_otc", "B_otc"]
        c._dans_sa_plage_de_calibration = lambda paire, bougies: True
        c._paire_perdante = lambda paire: False
        c.priorite = lambda paire: 1.0 if paire == "A_otc" else 0.5
        c.journal.derniers_resultats = lambda n=10: resultats[:n]
        def evaluer(paire, bougies):
            s = Signal(pair=paire, direction=Direction.CALL,
                       decided_at_ms=T0_MS, expiry_sec=900, reason="t")
            return (s, dict(marques[paire]), bougies[-1].ts_sec + 60,
                    bougies)
        c._evaluer_une_bougie = evaluer
        return c

    c = course_sur([(1, "win")])
    assert c.chercher_un_signal().pair == "A_otc", "la priorité décide"
    assert "renfort" not in c._contexte_du_signal
    # 27/12 : sans aucune perte, la lecture du marché refuse déjà A.
    c = course_sur([(1, "win")] * 3)
    marques["A_otc"] = {"tendance_contraire": 1.0, "cassure_m1": 1.0,
                        "elan_30m": -4.0}
    assert c.chercher_un_signal().pair == "B_otc"
    assert [r.paire for r in c.etat.lecture_ecartes] == ["A_otc"]
    marques["A_otc"] = {"marque_contre_heure": 1.0}
    c = course_sur(DEUX_PERTES)
    assert c.chercher_un_signal().pair == "B_otc"
    assert c._contexte_du_signal.get("renfort") == 1.0


def test_etat_dit_le_renfort_sans_lire_le_journal(course, monkeypatch):
    """/etat tourne hors du fil de la course : il lit l'état tenu par la
    course, jamais le journal."""
    appels = _resultats(course, monkeypatch, DEUX_PERTES)
    course._verifier_les_pertes(forcer=True)
    assert course._renfort_actif is True and appels
    appels.clear()
    course.etat.bougies_evaluees = 10
    texte = course.resume()
    assert "🛡 renfort après 2 pertes d'affilée : le prochain ordre ne part " \
        "ni contre l'heure en cours ni contre une leçon" in texte
    assert appels == [], "resume() n'a pas touché au journal"
    # Revérifié au plus une fois par minute, sauf après un ordre.
    _resultats(course, monkeypatch, [(3, "win")] + DEUX_PERTES)
    course._verifier_les_pertes()
    assert course._renfort_actif is True
    course._verifier_les_pertes(forcer=True)
    assert course._renfort_actif is False
    assert "renfort" not in course.resume()


def test_le_bilan_dit_ce_que_gagnent_les_ordres_pris_sous_le_renfort(
        monkeypatch):
    import time as _t

    from test_criteres import _ordre

    from maxprofit.live.plan_demo import texte_du_bilan
    monkeypatch.setattr(plan_demo, "RENFORT_APRES_PERTES", 2)
    # P P puis un ordre pris sous le renfort, gagné ; P P puis un perdu.
    issues = [False, False, True, False, False, False]
    ordres = [_ordre(i, g) for i, g in enumerate(issues)]
    for k in (2, 5):
        ordres[k].brut = {"contexte": {"pas": 1, "renfort": 1.0}}
    texte = texte_du_bilan(ordres, int(_t.time()))
    assert ("Pris sous le renfort après 2 pertes (ni contre l'heure ni "
            "contre une leçon) : 1/2 perdus (50%)") in texte
    assert "en étude" not in texte.split("Pertes d'affilée")[1].split(
        "Séries")[0]


def _marque(e, **ctx):
    """Un ordre pris quand l'heure et les leçons marquaient (depuis le
    05/12), avec ses marques."""
    e.brut = {"contexte": {"pas": 1, "marquage_heure": 1.0,
                           "marquage_etendu": 1.0, **ctx}}
    return e


def test_en_etude_le_bilan_compare_ce_que_le_renfort_aurait_garde():
    from test_criteres import _ordre

    from maxprofit.live.plan_demo import _lignes_renfort
    # P P | G gardé (sans marque) | P P | P écarté (contre l'heure) | G
    # écarté (leçon, après P P P) | G hors étude (après un gain). Le 1er
    # ordre est d'avant le marquage : seul compte celui qui suit 2 pertes.
    issues = [False, False, True, False, False, False, True, True]
    ordres = [_marque(_ordre(i, g)) for i, g in enumerate(issues)]
    _marque(ordres[5], marque_contre_heure=1.0)           # P après P P
    _marque(ordres[6], marque_lecon=1.0)                  # G après P P P
    ordres[0].brut = {"contexte": {"pas": 1}}             # avant le 05/12
    perdus = [not g for g in issues]
    assert _lignes_renfort(ordres, perdus) == [
        "Renfort après 2 pertes (en étude, pas appliqué), sur les ordres "
        "pris juste après 2 pertes : ceux qu'il aurait gardés 1/1 gagnés "
        "(100%), ceux qu'il aurait écartés 1/2 gagnés (50%) ; les écarter "
        "aurait changé le solde de <b>+0.13 $</b>"]
    # Un ordre d'avant le marquage (sans les repères) n'entre pas.
    ordres[2].brut = {"contexte": {"pas": 1}}
    assert "ceux qu'il aurait gardés aucun, ceux qu'il aurait écartés 1/2" \
        in _lignes_renfort(ordres, perdus)[0]
    assert _lignes_renfort(ordres[:2], perdus[:2]) == [
        "Renfort après 2 pertes (en étude, pas appliqué), sur les ordres "
        "pris juste après 2 pertes : aucun ordre encore"]


def test_le_renfort_est_en_etude_et_pas_applique():
    """09/12 : « laisse les en études pour que les ordres continuent
    normalement »."""
    assert plan_demo.RENFORT_APRES_PERTES is None
    assert plan_demo.RENFORT_ETUDIE_APRES == 2
    assert plan_demo.PERTES_AVANT_PAUSE is None


def test_apres_chaque_ordre_la_course_revérifie_le_renfort(tmp_path,
                                                           monkeypatch):
    """Sans attendre la minute : /etat le dit dès la 2e perte."""
    from maxprofit.core.types import Candle
    monkeypatch.setattr(plan_demo, "RENFORT_APRES_PERTES", 2)
    monkeypatch.setattr(plan_demo, "DELAI_INDEPENDANCE_SEC", 0)
    monkeypatch.setenv("CONFIRMATION_M1", "0")
    monkeypatch.setenv("PAS_MAX", "1")
    journal = JournalExecution(tmp_path / "e.db", campagne="t")
    c = CoursePlanDemo(LecteurFactice(), CourtierFactice(["loose", "loose"]),
                       journal, _plan(sessions=10), PAIRES_TEST)
    c.peut_ouvrir = lambda: None
    c._alerter = lambda message: None
    t0 = T0_MS // 1000 // 60 * 60
    passages = iter(range(1, 100))

    def signal():
        n = next(passages)
        paire = PAIRES_TEST[n % len(PAIRES_TEST)]
        c._bougies_du_signal = [Candle(
            pair=paire, tf_sec=60, ts_sec=t0 + 600 * n, open=1.1,
            high=1.1002, low=1.0998, close=1.1, tick_count=10,
            complete=True)]
        return Signal(pair=paire, direction=Direction.CALL,
                      decided_at_ms=T0_MS, expiry_sec=900, reason="script")
    c.chercher_un_signal = signal
    c.tour()
    assert len(c.courtier.places) == 1 and c._renfort_actif is False
    c.tour()
    assert len(c.courtier.places) == 2 and c._renfort_actif is True
    journal.close()
