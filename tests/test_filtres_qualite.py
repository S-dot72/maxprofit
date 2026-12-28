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


def test_f1_marque_la_bougie_d_entree_moyenne(course, monkeypatch):
    """F1 (bougie d'entrée de 1,02 à 1,36 fois la médiane des 15
    précédentes ; 1,02 compris, 1,36 exclu) : depuis le 05/12, il MARQUE et
    le signal est joué ; sans marquage, il écarte comme avant."""
    monkeypatch.setattr(course, "_niveau_evident", lambda *a: None)
    ctx = {"heure_utc": 10.0}
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: dict(ctx))
    for taille, marque in ((1.02, True), (1.3599, True), (1.0199, False),
                           (1.36, False), (None, False)):
        ctx.pop("taille_bougie", None)
        if taille is not None:
            ctx["taille_bougie"] = taille
        retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
        assert retenu is not None, taille
        assert ("marque_bougie_moyenne" in retenu[1]) is marque, taille
        assert retenu[1]["marquage_etendu"] == 1.0
    activite = course.etat.activite_depuis(48)
    assert activite["bougie_moyenne_marque"] == 2
    assert "bougie_moyenne" not in activite
    monkeypatch.setattr(plan_demo, "FILTRES_MARQUES",
                        plan_demo.FILTRES_MARQUES - {"bougie_moyenne"})
    ctx["taille_bougie"] = 1.2
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is None
    assert course.etat.activite_depuis(48)["bougie_moyenne"] == 1
    monkeypatch.setattr(plan_demo, "BOUGIE_ENTREE_EXCLUE", None)
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is not None


def test_f3_marque_les_vagues_trop_longues(course, monkeypatch):
    """F3 (vagues du ZigZag de 31 minutes ou plus) : marqué et joué depuis le
    05/12 ; le rythme part avec l'ordre ; sans marquage, il écarte."""
    import maxprofit.strategies.zones_zigzag as zz
    monkeypatch.setattr(course, "_niveau_evident", lambda *a: None)
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: {"heure_utc": 10.0})
    for rythme, marque in ((31.0, True), (45.0, True), (30.9, False),
                           (None, False)):
        monkeypatch.setattr(zz, "rythme_minutes", lambda b, r=rythme: r)
        retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
        assert retenu is not None, rythme
        assert ("marque_vagues_longues" in retenu[1]) is marque, rythme
        if rythme is not None:
            assert retenu[1]["rythme_zigzag"] == rythme
    assert course.etat.activite_depuis(48)["vagues_longues_marque"] == 2
    monkeypatch.setattr(plan_demo, "FILTRES_MARQUES",
                        plan_demo.FILTRES_MARQUES - {"vagues_longues"})
    monkeypatch.setattr(zz, "rythme_minutes", lambda b: 40.0)
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is None
    assert course.etat.activite_depuis(48)["vagues_longues"] == 1
    monkeypatch.setattr(plan_demo, "VAGUES_MAX_MINUTES", None)
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is not None


def test_la_lecon_marque_au_lieu_d_ecarter(course, monkeypatch):
    """Une leçon active qui écarterait le signal le MARQUE depuis le 05/12 ;
    sans marquage, elle écarte comme avant."""
    monkeypatch.setattr(course, "_niveau_evident", lambda *a: None)
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: {"heure_utc": 10.0})
    monkeypatch.setattr(course, "_ecarte_par_une_lecon",
                        lambda paire, signal, ctx: True)
    retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert retenu is not None and retenu[1]["marque_lecon"] == 1.0
    assert course.etat.activite_depuis(48)["lecon_marque"] == 1
    monkeypatch.setattr(plan_demo, "FILTRES_MARQUES",
                        plan_demo.FILTRES_MARQUES - {"lecon"})
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is None
    assert course.etat.activite_depuis(48)["lecon"] == 1


def test_les_marques_etendues_ne_jugent_que_les_ordres_d_apres():
    """Avant le 05/12, F1, F3 et la leçon écartaient : un ordre d'alors ne
    dit rien sur eux."""
    m = plan_demo.marque
    for nom in ("bougie_moyenne", "vagues_longues", "lecon"):
        assert m(nom, {"marquage": 1.0}) is None, nom
        assert m(nom, {"marquage": 1.0, "marquage_etendu": 1.0}) is False
        assert m(nom, {"marquage_etendu": 1.0, "marque_" + nom: 1.0}) is True
    from maxprofit.live.plan_demo import REGARD_FIXE_UTC, texte_du_bilan
    ordres = ([_ordre(i, True, marquage=1.0) for i in range(30)]
              + [_ordre(100 + i, i % 2 == 0, marquage=1.0,
                        marquage_etendu=1.0, marque_vagues_longues=1.0)
                 for i in range(10)]
              + [_ordre(200 + i, True, marquage=1.0, marquage_etendu=1.0)
                 for i in range(5)])
    texte = texte_du_bilan(ordres, REGARD_FIXE_UTC["bougie_moyenne"] - 86400)
    assert "F3, vagues longues : 10 ordre(s) marqué(s) sur 15" in texte
    assert ("F1, bougie d'entrée moyenne : 0 ordre(s) marqué(s) sur 15 ; "
            "aucun taux avant le regard (le 24/12)") in texte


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


def test_les_trois_pistes_de_experiences_sont_marquees_et_jouees(
        course, monkeypatch):
    """03/12 : série étirée (F2), marché haché, ATR élevé — marqués à leur
    seuil exact, joués, comptés ; une mesure absente ne marque rien."""
    from maxprofit.apprentissage import indicateurs
    assert {"serie_etiree", "marche_hache", "atr_eleve"} <= \
        plan_demo.FILTRES_MARQUES
    ctx = {"amplitude_serie": 1.40, "alternances_10": 5.0}
    atr = {"atr_pct": 0.07}
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: dict(ctx))
    monkeypatch.setattr(indicateurs, "indicateurs_a_l_entree",
                        lambda *a, **k: dict(atr))
    joue = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert joue is not None
    for nom in ("serie_etiree", "marche_hache", "atr_eleve"):
        assert joue[1]["marque_" + nom] == 1.0, nom
    assert joue[1]["atr_pct"] == 0.07
    activite = course.etat.activite_depuis(48)
    assert (activite["serie_etiree_marque"], activite["marche_hache_marque"],
            activite["atr_eleve_marque"]) == (1, 1, 1)
    # Juste sous leur seuil : joué, rien de marqué.
    ctx.update(amplitude_serie=1.39, alternances_10=4.0)
    atr["atr_pct"] = 0.0699
    joue = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert joue is not None
    assert not any(k in joue[1] for k in ("marque_serie_etiree",
                                         "marque_marche_hache",
                                         "marque_atr_eleve"))
    # Sans mesure : joué, rien de marqué, et pas d'ATR inventé.
    ctx.clear()
    atr.clear()
    joue = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert joue is not None and "atr_pct" not in joue[1]
    assert not any(k.startswith("marque_s") or k.startswith("marque_m")
                   or k.startswith("marque_a") for k in joue[1])


def test_la_marque_se_lit_dans_le_contexte_de_l_ordre():
    m = plan_demo.marque
    assert m("serie_etiree", {"amplitude_serie": 1.4}) is True
    assert m("serie_etiree", {"amplitude_serie": 1.39}) is False
    assert m("marche_hache", {"alternances_10": 5.0}) is True
    assert m("marche_hache", {"alternances_10": 4.0}) is False
    assert m("atr_eleve", {"atr_pct": 0.07}) is True
    assert m("atr_eleve", {"atr_pct": 0.0699}) is False
    assert m("prix_pas_etire", {"position_bande": -0.5}) is True
    assert m("prix_pas_etire", {"position_bande": -0.586}) is False
    assert m("essoufflement_adverse", {"essoufflement_adverse": 1.0}) is True
    assert m("essoufflement_adverse", {"essoufflement_adverse": 0.0}) is False
    for nom in ("serie_etiree", "marche_hache", "atr_eleve",
                "prix_pas_etire", "essoufflement_adverse"):
        assert m(nom, {}) is None, "sans sa mesure, l'ordre sort du jugement"
        assert m(nom, {"marque_" + nom: 1.0}) is True, "la marque fait foi"
    assert m("niveau_evident", {}) is False
    assert m("niveau_evident", {"marque_niveau_evident": 1.0}) is True


def test_chaque_filtre_se_juge_sur_les_ordres_qui_ont_sa_mesure():
    from maxprofit.live.plan_demo import REGARD_MARQUES_UTC, texte_du_bilan
    avant = REGARD_MARQUES_UTC - 86400
    ordres = ([_ordre(i, i % 10 < 3, marquage=1.0, amplitude_serie=2.0)
               for i in range(30)]
              + [_ordre(100 + i, i % 10 < 6, marquage=1.0,
                        amplitude_serie=0.5) for i in range(50)]
              # Des ordres d'avant la mesure : ni marqués, ni « non marqués ».
              + [_ordre(300 + i, True, marquage=1.0) for i in range(20)]
              # Le prix pas étiré, relu sur la mesure, sans marque posée.
              + [_ordre(400 + i, False, marquage=1.0, position_bande=-0.3)
                 for i in range(10)])
    texte = texte_du_bilan(ordres, avant)
    assert ("Série étirée (F2) : 30 ordre(s) marqué(s) sur 80 ; aucun taux "
            "avant le regard") in texte
    assert "Prix pas étiré : 10 ordre(s) marqué(s) sur 10" in texte
    assert "Niveau évident : 0 ordre(s) marqué(s) sur 110" in texte
    assert "ATR élevé" not in texte and "Marché haché" not in texte
    texte = texte_du_bilan(ordres, REGARD_MARQUES_UTC)
    assert "Série étirée (F2) ⚑ marqués : 9/30" in texte
    assert "Série étirée (F2), non marqués : 30/50" in texte
    assert texte.count("perdent nettement plus") == 1


def test_la_combinaison_pre_inscrite_est_jugee_au_regard():
    """Avenant du 02/12 (soir) : les ordres sans aucune des trois marques
    (02 h, niveau évident, prix pas étiré) contre le reste, barre 55 %."""
    from maxprofit.live.plan_demo import (
        REGARD_FIXE_UTC, REGARD_MARQUES_UTC, texte_du_bilan)
    avant = REGARD_FIXE_UTC["combinaison"] - 86400
    nom = "Combinaison (ni 02 h, ni niveau évident, prix étiré)"

    def lot(gains_propres, n_reste=60):
        propres = [_ordre(i, i < gains_propres, marquage=1.0,
                          position_bande=-0.7) for i in range(40)]
        # 14 + 13 = 27 gains dans le reste (45 % sur 60).
        reste = ([_ordre(100 + i, i < 14, marquage=1.0,
                         position_bande=-0.7, marque_niveau_evident=1.0)
                  for i in range(n_reste // 2)]
                 + [_ordre(200 + i, i < 13, marquage=1.0,
                           position_bande=-0.3)
                    for i in range(n_reste - n_reste // 2)])
        # Sans les trois mesures, un ordre reste hors de la combinaison,
        # même marqué par l'une d'elles.
        sans_mesure = ([_ordre(900 + i, True, marquage=1.0) for i in range(7)]
                       + [_ordre(950 + i, False, marquage=1.0,
                                 marque_niveau_evident=1.0)
                          for i in range(3)])
        return propres + reste + sans_mesure

    texte = texte_du_bilan(lot(24), avant)
    assert (f"{nom} : 40 ordre(s) sans aucune marque sur 100 ; aucun taux "
            "avant le regard") in texte
    assert "barre" not in texte
    texte = texte_du_bilan(lot(24), REGARD_MARQUES_UTC)
    assert f"{nom} ✓ sans marque : 24/40" in texte
    assert f"{nom}, le reste : 27/60" in texte
    assert "→ la combinaison atteint la barre de 55 %" in texte
    # 24/40 = 60 % contre 52,08 % : z = 1,00, p unilatérale 0,158.
    assert "contre le seuil de rentabilité : p = 0.158" in texte
    texte = texte_du_bilan(lot(22), REGARD_MARQUES_UTC)
    assert "→ la combinaison atteint la barre de 55 %" in texte, "55 % tout juste"
    texte = texte_du_bilan(lot(21), REGARD_MARQUES_UTC)
    assert "→ la combinaison reste sous la barre de 55 %" in texte
    # 20 ordres propres tout juste : on conclut.
    vingt = [o for o in lot(24) if o.order_id not in
             {f"o{i}" for i in range(20, 40)}]
    assert f"{nom} ✓ sans marque : 20/20" in texte_du_bilan(
        vingt, REGARD_MARQUES_UTC)
    # Regard repoussé au 24/12 (07/12) : 100 ordres marqués ne l'avancent plus.
    texte = texte_du_bilan(lot(24, n_reste=100), avant)
    assert (f"{nom} : 40 ordre(s) sans aucune marque sur 140 ; aucun taux "
            "avant le regard (le 24/12)") in texte
    texte = texte_du_bilan(lot(24, n_reste=100), REGARD_FIXE_UTC["combinaison"])
    assert f"{nom} ✓ sans marque : 24/40" in texte
    # Trop peu d'ordres propres : pas de conclusion.
    peu = [o for o in lot(24) if o.order_id not in
           {f"o{i}" for i in range(25)}]
    texte = texte_du_bilan(peu, REGARD_MARQUES_UTC)
    assert f"{nom} : 15 ordre(s) sans marque, 60 marqué(s) : trop peu" \
        in texte


def test_la_ligne_d_activite_montre_toutes_les_marques():
    texte = plan_demo._texte_des_marques({"serie_etiree_marque": 2,
                                          "atr_eleve_marque": 1,
                                          "niveau_evident_marque": 3})
    assert texte == (" ; marqués et joués : 3 sur un niveau évident, 2 "
                     "après une série étirée, 1 à ATR élevé")
    assert plan_demo._texte_des_marques({}) == ""


def test_le_recalage_aligne_le_plan_sur_le_broker(course, monkeypatch):
    """/recaler : l'écart s'ajoute au capital de départ, appliqué par le
    thread de la course au passage suivant ; la campagne, le jour et le
    journal ne bougent pas."""
    alertes = []
    course._alerter = alertes.append
    monkeypatch.setattr(course.courtier, "solde", lambda: 47.25, raising=False)
    course.rafraichir_le_solde()
    capital = course.etat.plan.capital_initial
    jour = course.etat.jour
    ecart = round(47.25 - course.etat.solde, 2)
    assert ecart != 0
    # Le passage s'arrête juste après les demandes : seule compte ici celle
    # du recalage.
    monkeypatch.setattr(course, "_un_ordre_reste_a_confirmer", lambda: True)
    with course._verrou_demandes:
        course.demande_recalage = ecart
    course.tour()
    assert course.demande_recalage is None, "demande consommée"
    assert course.etat.plan.capital_initial == pytest.approx(capital + ecart)
    assert course.etat.journee.plan is course.etat.plan
    assert course.etat.solde == pytest.approx(47.25)
    assert course.etat.jour == jour
    assert any("Plan recalé sur le broker" in a and "47.25 $" in a
               for a in alertes)
    # Sans demande, un passage ne touche pas au capital.
    alertes.clear()
    course.tour()
    assert course.etat.plan.capital_initial == pytest.approx(capital + ecart)
    assert not any("recalé" in a for a in alertes)


def test_la_regle_de_l_heure_marque_au_lieu_d_ecarter(course, monkeypatch):
    """05/12 au soir : « Passe le en marquage puis garde exclue les paires
    perdantes ». Un signal contre l'heure en cours (au-delà de 3,3
    amplitudes) est joué et marqué ; sans marquage, il est écarté."""
    monkeypatch.setattr(course, "_niveau_evident", lambda *a: None)
    ctx = {"heure_utc": 10.0, "mouvement_heure": -4.0}
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: dict(ctx))
    course.seuil_contre_heure = 3.3
    retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert retenu is not None and retenu[1]["marque_contre_heure"] == 1.0
    assert retenu[1]["marquage_heure"] == 1.0
    assert course.etat.activite_depuis(48)["contre_heure_marque"] == 1
    ctx["mouvement_heure"] = -3.0
    retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert retenu is not None and "marque_contre_heure" not in retenu[1]
    assert "contre l'heure en cours" in plan_demo._texte_des_marques(
        {"contre_heure_marque": 1})
    monkeypatch.setattr(plan_demo, "FILTRES_MARQUES",
                        plan_demo.FILTRES_MARQUES - {"contre_heure"})
    ctx["mouvement_heure"] = -4.0
    assert course._evaluer_une_bougie("EURUSD_otc", _bougies()) is None
    assert course.etat.activite_depuis(48)["contre_heure"] == 1


def test_la_marque_de_l_heure_a_son_propre_repere():
    """Les ordres du 05/12 passés avant ce changement portent
    `marquage_etendu` mais pas `marquage_heure` : la règle de l'heure les
    écartait encore, ils ne disent rien sur elle."""
    m = plan_demo.marque
    assert m("contre_heure", {"marquage_etendu": 1.0}) is None
    assert m("contre_heure", {"marquage_heure": 1.0}) is False
    assert m("contre_heure", {"marquage_heure": 1.0,
                              "marque_contre_heure": 1.0}) is True
    assert m("bougie_moyenne", {"marquage_heure": 1.0}) is None
    from maxprofit.live.plan_demo import REGARD_MARQUES_UTC, texte_du_bilan
    ordres = ([_ordre(i, True, marquage=1.0, marquage_etendu=1.0)
               for i in range(20)]
              + [_ordre(100 + i, False, marquage=1.0, marquage_etendu=1.0,
                        marquage_heure=1.0, marque_contre_heure=1.0)
                 for i in range(4)]
              + [_ordre(200 + i, True, marquage=1.0, marquage_etendu=1.0,
                        marquage_heure=1.0) for i in range(6)])
    texte = texte_du_bilan(ordres, REGARD_MARQUES_UTC - 86400)
    assert "Contre l'heure en cours : 4 ordre(s) marqué(s) sur 10" in texte
    assert "F3, vagues longues : 0 ordre(s) marqué(s) sur 30" in texte


def test_f1_attend_le_24_12_meme_a_100_ordres_marques():
    """Décidé le 07/12 : le regard de F1 et de la combinaison est le 24/12,
    quel que soit le nombre d'ordres marqués. Les autres filtres gardent le
    leur (100 ordres marqués ou le 31/12)."""
    from maxprofit.live.plan_demo import REGARD_FIXE_UTC, texte_du_bilan
    le_24 = REGARD_FIXE_UTC["bougie_moyenne"]
    assert le_24 == REGARD_FIXE_UTC["combinaison"] == 1798070400
    ordres = ([_ordre(i, i % 2 == 0, marquage=1.0, marquage_etendu=1.0,
                      marque_bougie_moyenne=1.0, marque_niveau_evident=1.0)
               for i in range(100)]
              + [_ordre(200 + i, True, marquage=1.0, marquage_etendu=1.0)
                 for i in range(30)])
    texte = texte_du_bilan(ordres, le_24 - 1)
    assert ("F1, bougie d'entrée moyenne : 100 ordre(s) marqué(s) sur 130 ; "
            "aucun taux avant le regard (le 24/12)") in texte
    assert "Niveau évident ⚑ marqués : 50/100" in texte, "règle inchangée"
    texte = texte_du_bilan(ordres, le_24)
    assert "F1, bougie d'entrée moyenne ⚑ marqués : 50/100" in texte


def test_le_marche_coince_est_note_sur_l_ordre_sans_l_ecarter(course,
                                                              monkeypatch):
    """27/12, vidéos (« marché coincé ») : en observation, jamais appliqué."""
    monkeypatch.setattr(course, "_niveau_evident", lambda *a: None)
    monkeypatch.setattr(plan_demo, "contexte_du_signal",
                        lambda *a, **k: {"heure_utc": 10.0})
    retenu = course._evaluer_une_bougie("EURUSD_otc", _bougies())
    assert retenu[1]["marche_coince"] == 0.0, "toutes vertes"
    zigzag = [Candle(pair="EURUSD_otc", tf_sec=60, ts_sec=T0 + 60 * i,
                     open=1.1, high=1.1004, low=1.0996,
                     close=1.1001 if i % 2 else 1.0999,
                     tick_count=10, complete=True) for i in range(30)]
    retenu = course._evaluer_une_bougie("EURUSD_otc", zigzag)
    assert retenu is not None, "noté, pas écarté"
    assert retenu[1]["marche_coince"] == 1.0
    # La lecture du marché est mesurée sur chaque signal.
    assert retenu[1]["tendance_contraire"] == 0.0
    assert retenu[1]["niveau_casse_rejete"] == 0.0
