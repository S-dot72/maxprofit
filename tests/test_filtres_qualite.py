"""Les filtres de qualité des signaux (`/filtres qualite`, 19/10)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from maxprofit.core.types import Candle, Direction, Signal
from maxprofit.execution.journal import JournalExecution
from maxprofit.hosting.pilotage import signature
from maxprofit.live import plan_demo
from maxprofit.live.configuration import (
    MOUVEMENT_HEURE_MAX, TAILLE_BOUGIE_MAX, Configuration)
from maxprofit.live.plan_demo import CoursePlanDemo
from maxprofit.live.preinscriptions import (
    EXCLUSION_B, EXCLUSION_HEURE, MODELES_R8)

from test_plan_demo import CourtierFactice, LecteurFactice, _plan

T0 = 1_790_000_000 // 60 * 60


def _bougies(n=30):
    return [Candle(pair="EURUSD_otc", tf_sec=60, ts_sec=T0 + 60 * i,
                   open=1.1, high=1.1004, low=1.0996, close=1.1001,
                   tick_count=10, complete=True) for i in range(n)]


@pytest.fixture
def course(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIRMATION_M1", "0")
    c = CoursePlanDemo(LecteurFactice(), CourtierFactice([]),
                       JournalExecution(tmp_path / "q.db", campagne="q"),
                       _plan(), ("EURUSD_otc",))
    c.strategie = SimpleNamespace(on_bar=lambda vue: Signal(
        pair="EURUSD_otc", direction=Direction.CALL,
        decided_at_ms=vue.now_ms, expiry_sec=900,
        features={"niveau": 1.0998}, reason="zone"))
    monkeypatch.setattr(c, "_payout_au_maximum", lambda paire: True)
    return c


def test_la_course_ecarte_la_bougie_excessive_et_l_heure_consommee(
        course, monkeypatch):
    ctx = {"taille_bougie": 1.5, "mouvement_heure": -1.0}
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: dict(ctx))
    bougies = _bougies()
    # Sans filtres (le défaut), le signal part.
    assert course._evaluer_une_bougie("EURUSD_otc", bougies) is not None
    course.taille_bougie_max = TAILLE_BOUGIE_MAX
    course.mouvement_heure_max = MOUVEMENT_HEURE_MAX
    assert course._evaluer_une_bougie("EURUSD_otc", bougies) is None
    ctx.update(taille_bougie=1.0, mouvement_heure=0.4)
    assert course._evaluer_une_bougie("EURUSD_otc", bougies) is None
    ctx.update(mouvement_heure=-0.5)
    assert course._evaluer_une_bougie("EURUSD_otc", bougies) is not None
    activite = course.etat.activite_depuis(48)
    assert activite["bougie_excessive"] == 1
    assert activite["heure_consommee"] == 1


def test_le_reglage_filtres():
    cfg = Configuration()
    assert cfg.filtres == "aucun" and cfg.seuils_de_qualite() == (None, None)
    qualite = cfg.modifiee("filtres", "qualité")
    assert qualite.seuils_de_qualite() == (1.31, 0.0)
    assert qualite.modifiee("filtres", "aucun").filtres == "aucun"
    # Un changement de filtres change le réglage : /demarrer relance.
    assert signature(qualite) != signature(cfg)
    assert "Filtres de qualité : <b>actifs</b>" in qualite.resume()
    assert "/filtres qualite" in cfg.resume()
    # Une configuration enregistrée avant le 19/10 se relit sans filtres.
    assert Configuration.from_dict({"capital": 300}).filtres == "aucun"
    with pytest.raises(Exception):
        cfg.modifiee("filtres", "peut-être")


def test_le_rejeu_juge_les_memes_filtres():
    """Le modèle Q de /reference8 : exactement les seuils de la course."""
    q = next(m for m in MODELES_R8 if m[0] == "Q")
    assert q[2] == (EXCLUSION_B, EXCLUSION_HEURE)
    assert EXCLUSION_B[2] == TAILLE_BOUGIE_MAX
    assert EXCLUSION_HEURE[2] == MOUVEMENT_HEURE_MAX


def test_a_2_h_utc_le_signal_est_marque_et_joue(course, monkeypatch):
    """28/11 : 37,2 % puis 37,5 % à 02 h UTC sur deux périodes ; depuis le
    02/12, le filtre MARQUE au lieu d'écarter (« Fais donc ça »)."""
    monkeypatch.setattr(course, "_niveau_evident", lambda *a: None)
    ctx = {"heure_utc": 2.0}
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: dict(ctx))
    retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert retenu is not None
    assert retenu[1]["marque_heure_evitee"] == 1.0
    assert retenu[1]["marquage"] == 1.0
    activite = course.etat.activite_depuis(48)
    assert activite["heure_evitee_marque"] == 1
    assert "heure_evitee" not in activite
    ctx["heure_utc"] = 3.0
    retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert "marque_heure_evitee" not in retenu[1]
    assert retenu[1]["marquage"] == 1.0
    # Sans marquage, le filtre écarte comme avant.
    monkeypatch.setattr(plan_demo, "FILTRES_MARQUES", frozenset())
    ctx["heure_utc"] = 2.0
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is None
    assert course.etat.activite_depuis(48)["heure_evitee"] == 1


def test_sur_un_niveau_evident_le_signal_est_marque_et_joue(course,
                                                           monkeypatch):
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: {"heure_utc": 10.0})
    monkeypatch.setattr(course, "_niveau_evident",
                        lambda *a: "zone sur un creux M15")
    retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert retenu is not None
    assert retenu[1]["marque_niveau_evident"] == 1.0
    activite = course.etat.activite_depuis(48)
    assert activite["niveau_evident_marque"] == 1
    assert activite["retenus"] == 1 and "niveau_evident" not in activite
    monkeypatch.setattr(plan_demo, "FILTRES_MARQUES", frozenset())
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is None
    assert course.etat.activite_depuis(48)["niveau_evident"] == 1


def test_f1_ecarte_la_bougie_d_entree_moyenne(course, monkeypatch):
    """02/12 : « des filtres qui augmentent nos pourcentages de gain qui
    éliminent des ordres ». F1 écarte une bougie d'entrée de 1,02 à 1,36 fois
    la médiane des 15 précédentes (bornes : 1,02 compris, 1,36 exclu)."""
    monkeypatch.setattr(course, "_niveau_evident", lambda *a: None)
    ctx = {"heure_utc": 10.0}
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: dict(ctx))
    for taille, ecarte in ((1.02, True), (1.3599, True), (1.0199, False),
                           (1.36, False), (None, False)):
        ctx.pop("taille_bougie", None)
        if taille is not None:
            ctx["taille_bougie"] = taille
        retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
        assert (retenu is None) is ecarte, taille
    assert course.etat.activite_depuis(48)["bougie_moyenne"] == 2
    monkeypatch.setattr(plan_demo, "BOUGIE_ENTREE_EXCLUE", None)
    ctx["taille_bougie"] = 1.2
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is not None


def test_f3_ecarte_les_vagues_trop_longues(course, monkeypatch):
    """F3 écarte les vagues du ZigZag de 31 minutes ou plus ; le rythme
    part avec l'ordre dans son contexte."""
    import maxprofit.strategies.zones_zigzag as zz
    monkeypatch.setattr(course, "_niveau_evident", lambda *a: None)
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: {"heure_utc": 10.0})
    for rythme, ecarte in ((31.0, True), (45.0, True), (30.9, False),
                           (None, False)):
        monkeypatch.setattr(zz, "rythme_minutes", lambda b, r=rythme: r)
        retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
        assert (retenu is None) is ecarte, rythme
        if retenu is not None and rythme is not None:
            assert retenu[1]["rythme_zigzag"] == rythme
    assert course.etat.activite_depuis(48)["vagues_longues"] == 2
    monkeypatch.setattr(plan_demo, "VAGUES_MAX_MINUTES", None)
    monkeypatch.setattr(zz, "rythme_minutes", lambda b: 60.0)
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is not None


def _ordre(i, gagne, **ctx):
    from maxprofit.execution.journal import Execution
    return Execution(
        pair="EURUSD_otc", sens="call", mise=1.6,
        signal_ts_ms=1_789_000_000_000 + i, prix_attendu=1.1,
        payout_flux_pct=92.0, expiration_sec=900,
        clic_ts_ms=1_789_000_000_000 + i * 1000, accepte=True,
        accepte_ts_ms=1_789_000_000_000 + i * 1000, order_id=f"o{i}",
        resultat="win" if gagne else "loose",
        profit=1.47 if gagne else -1.6,
        brut={"contexte": {"pas": 1, **ctx}})


def test_le_bilan_des_ordres_marques_attend_son_regard():
    from maxprofit.live.plan_demo import REGARD_MARQUES_UTC, texte_du_bilan
    avant = REGARD_MARQUES_UTC - 86400
    ordres = ([_ordre(i, i % 3 == 0, marquage=1.0, marque_niveau_evident=1.0)
               for i in range(30)]
              + [_ordre(100 + i, i % 3 != 0, marquage=1.0) for i in range(60)]
              + [_ordre(500 + i, True) for i in range(10)])
    texte = texte_du_bilan(ordres, avant)
    assert ("Niveau évident : 30 ordre(s) marqué(s) sur 90 ; aucun taux "
            "avant le regard") in texte
    assert "02 h UTC : 0 ordre(s) marqué(s) sur 90" in texte
    assert "⚑" not in texte
    # Au regard (le 31/12) : les taux, et le verdict.
    texte = texte_du_bilan(ordres, REGARD_MARQUES_UTC)
    assert "Niveau évident ⚑ marqués : 10/30" in texte
    assert "Niveau évident, non marqués : 40/60" in texte
    assert "perdent nettement plus" in texte
    assert "02 h UTC : 0 ordre(s) marqué(s), 90 non marqué(s) : trop peu" \
        in texte
    # À 100 ordres marqués, le regard vient avant la date ; un écart
    # nul ne rétablit rien.
    egal = ([_ordre(i, i % 2 == 0, marquage=1.0, marque_heure_evitee=1.0)
             for i in range(100)]
            + [_ordre(200 + i, i % 2 == 0, marquage=1.0) for i in range(100)])
    texte = texte_du_bilan(egal, avant)
    assert "02 h UTC ⚑ marqués : 50/100" in texte
    assert "pas d'écart établi" in texte
    # Assez d'ordres marqués mais trop peu d'autres : pas de conclusion.
    peu = ([_ordre(i, False, marquage=1.0, marque_niveau_evident=1.0)
            for i in range(25)]
           + [_ordre(100 + i, True, marquage=1.0) for i in range(10)])
    texte = texte_du_bilan(peu, REGARD_MARQUES_UTC)
    assert ("Niveau évident : 25 ordre(s) marqué(s), 10 non marqué(s) : trop "
            "peu pour conclure") in texte
    # Sans ordre de la période de marquage : aucune section.
    assert "Filtres en marquage" not in texte_du_bilan(
        [_ordre(i, True) for i in range(5)], avant)


def test_le_prix_pas_etire_est_marque_et_joue(course, monkeypatch):
    """02/12 : position dans la bande (sens du trade) au-dessus de -0,586 :
    le signal est joué, étiqueté `marque_prix_pas_etire`."""
    ctx = {"position_bande": -0.3}
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: dict(ctx))
    joue = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert joue is not None and joue[1].get("marque_prix_pas_etire") == 1.0
    assert course.etat.activite_depuis(48)["prix_pas_etire_marque"] == 1
    ctx["position_bande"] = -0.7
    joue = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert joue is not None and "marque_prix_pas_etire" not in joue[1]
