"""ZoneH1 plus confirmation M1 : la bougie de retournement avant l'entrée."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from maxprofit.core.types import Candle, Direction, Signal
from maxprofit.execution.journal import JournalExecution
from maxprofit.live.graphique import graphique_m1
from maxprofit.live.plan_demo import CoursePlanDemo, retournement_m1

from test_plan_demo import CourtierFactice, LecteurFactice, _plan

T0 = 1_790_000_000 // 60 * 60


def _b(i, o, c, haut=None, bas=None):
    return Candle(pair="EURUSD_otc", tf_sec=60, ts_sec=T0 + 60 * i, open=o,
                  high=haut if haut is not None else max(o, c),
                  low=bas if bas is not None else min(o, c), close=c,
                  tick_count=10, complete=True)


def _signal(i, call=True):
    return Signal(pair="EURUSD_otc",
                  direction=Direction.CALL if call else Direction.PUT,
                  decided_at_ms=(T0 + 60 * i + 60) * 1000, expiry_sec=900,
                  features={"niveau": 1.1000}, reason="zone")


def _vue(i):
    return SimpleNamespace(now_ms=(T0 + 60 * i + 60) * 1000)


@pytest.fixture
def course(tmp_path, monkeypatch):
    def fabriquer(mode):
        monkeypatch.setenv("CONFIRMATION_M1", mode)
        return CoursePlanDemo(LecteurFactice(), CourtierFactice([]),
                              JournalExecution(tmp_path / f"{mode}.db",
                                               campagne=mode),
                              _plan(), ("EURUSD_otc",))
    return fabriquer


def test_le_retournement_casse_l_extreme_de_la_precedente():
    prec = _b(0, 1.1005, 1.1000, haut=1.1006, bas=1.0999)
    assert retournement_m1(True, _b(1, 1.1000, 1.1008), prec)
    assert not retournement_m1(True, _b(1, 1.1000, 1.1004), prec), \
        "haussière mais sous le plus haut précédent"
    assert not retournement_m1(True, _b(1, 1.1009, 1.1007), prec), \
        "au-dessus mais baissière"
    assert retournement_m1(False, _b(1, 1.1000, 1.0995), prec)


def test_suivante_le_signal_attend_sa_bougie_puis_part(course):
    c = course("suivante")
    signal_ = _b(0, 1.1003, 1.1001, haut=1.1004, bas=1.0999)
    assert c._confirmer_en_m1("EURUSD_otc", _signal(0), [signal_], _vue(0)) \
        is None, "pas d'ordre sur la bougie du signal"
    confirmation = _b(1, 1.1001, 1.1007)
    joue = c._confirmer_en_m1("EURUSD_otc", None, [signal_, confirmation],
                              _vue(1))
    assert joue is not None and joue.direction is Direction.CALL
    assert joue.decided_at_ms == _vue(1).now_ms, "daté de la confirmation"
    assert c.etat.activite_depuis(48)["confirmes"] == 1


def test_suivante_sans_retournement_le_signal_est_abandonne(course):
    c = course("suivante")
    signal_ = _b(0, 1.1003, 1.1001, haut=1.1004, bas=1.0999)
    c._confirmer_en_m1("EURUSD_otc", _signal(0), [signal_], _vue(0))
    # Le cas AUD/CHF retourné : on voulait acheter, la bougie suivante baisse.
    suivante = _b(1, 1.1001, 1.0996)
    assert c._confirmer_en_m1("EURUSD_otc", None, [signal_, suivante],
                              _vue(1)) is None
    assert c._en_attente == {}


def test_suivante_une_bougie_manquante_annule_l_attente(course):
    c = course("suivante")
    signal_ = _b(0, 1.1003, 1.1001, haut=1.1004, bas=1.0999)
    c._confirmer_en_m1("EURUSD_otc", _signal(0), [signal_], _vue(0))
    trop_tard = _b(2, 1.1001, 1.1010)
    assert c._confirmer_en_m1("EURUSD_otc", None, [signal_, trop_tard],
                              _vue(2)) is None


def test_meme_bougie(course):
    c = course("meme")
    prec = _b(0, 1.1005, 1.1000, haut=1.1006, bas=1.0999)
    forte = _b(1, 1.1000, 1.1008)
    faible = _b(1, 1.1000, 1.1003)
    assert c._confirmer_en_m1("EURUSD_otc", _signal(1), [prec, forte],
                              _vue(1)) is not None
    assert c._confirmer_en_m1("EURUSD_otc", _signal(1), [prec, faible],
                              _vue(1)) is None


def test_sans_confirmation_rien_ne_change(course):
    c = course("0")
    s = _signal(0)
    assert c._confirmer_en_m1("EURUSD_otc", s, [_b(0, 1.1, 1.1)], _vue(0)) is s


def test_l_image_de_l_ordre_est_un_png():
    bougies = [_b(i, 1.1 + 0.0001 * (i % 7), 1.1 + 0.0001 * ((i + 3) % 7))
               for i in range(90)]
    png = graphique_m1(bougies, 1.1002, 0.0002, call=False)
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 1000


def test_l_image_part_avec_l_ordre(course):
    c = course("0")
    envoyees = []
    c._envoyer_image = lambda png, legende: envoyees.append(legende)
    c._bougies_du_signal = [_b(i, 1.1, 1.1001) for i in range(30)]
    c.chercher_un_signal = lambda: _signal(29)
    c.courtier.resultats = ["win"]
    c.tour()
    assert envoyees and "EURUSD_otc" in envoyees[0] and \
        "🟡 support 1.10000 : la zone" in envoyees[0]
    assert "<" not in envoyees[0].replace("<b>", "").replace("</b>", "")


def test_vagues_min_se_lit_dans_l_environnement(monkeypatch):
    from maxprofit.live.plan_demo import vagues_min_minutes
    monkeypatch.delenv("VAGUES_MIN", raising=False)
    assert vagues_min_minutes() == 0.0
    monkeypatch.setenv("VAGUES_MIN", "15")
    assert vagues_min_minutes() == 15.0
    monkeypatch.setenv("VAGUES_MIN", "n'importe quoi")
    assert vagues_min_minutes() == 0.0


def test_la_confirmation_suivante_est_active_par_defaut(monkeypatch):
    from maxprofit.live.plan_demo import mode_confirmation_m1
    monkeypatch.delenv("CONFIRMATION_M1", raising=False)
    assert mode_confirmation_m1() == "suivante"
    monkeypatch.setenv("CONFIRMATION_M1", "0")
    assert mode_confirmation_m1() == "0"


def test_les_paires_exclues(monkeypatch):
    from maxprofit.live.plan_demo import paires_exclues
    monkeypatch.delenv("PAIRES_EXCLUES", raising=False)
    assert paires_exclues() == {"EURCHF_otc", "EURJPY_otc", "NZDJPY_otc"}
    monkeypatch.setenv("PAIRES_EXCLUES", "aucune")
    assert paires_exclues() == frozenset()
    monkeypatch.setenv("PAIRES_EXCLUES", "gbpjpy, EURCHF_otc")
    assert paires_exclues() == {"GBPJPY_otc", "EURCHF_otc"}


def test_une_paire_exclue_n_est_jamais_examinee(course, monkeypatch):
    monkeypatch.setenv("PAIRES_EXCLUES", "EURUSD")
    c = course("0")
    c.univers = lambda: ["EURUSD_otc"]
    examinees = []
    c._bougies_de = lambda p: examinees.append(p) or []
    assert c.chercher_un_signal() is None
    assert examinees == []


def test_elan_30m_coupe_par_defaut(monkeypatch):
    from maxprofit.live.plan_demo import elan_30m_max
    monkeypatch.delenv("ELAN_30M_MAX", raising=False)
    assert elan_30m_max() is None
    monkeypatch.setenv("ELAN_30M_MAX", "3.3")
    assert elan_30m_max() == 3.3


def test_la_legende_dit_ce_que_le_bot_a_mesure():
    from maxprofit.live.plan_demo import texte_du_contexte
    texte = texte_du_contexte(
        {"mouvement_heure": -2.9, "elan_30m": -6.4, "elan_15m": -4.0,
         "tendance_h1": 3.1, "entrees_deja_offertes": 2.0, "touches": 3.0,
         "contact_rang": 3.0, "contact_precedent_min": 6.0,
         "contact_plus_profond": -0.74, "rebond_sur_chute": 0.44},
        _signal(0, call=False))
    assert "élan 30 min -6.4" in texte and "heure en cours -2.9" in texte
    assert ("🧱 3e contact avec la zone, 6 min après le précédent · va 0.7 "
            "ampl. moins loin que lui · rebond de 44% de la chute "
            "d'avant") in texte
    assert "passage(s)" not in texte and "touche(s)" not in texte
    assert "<" not in texte


def test_fenetre_de_3_la_confirmation_peut_venir_plus_tard(course):
    c = course("3")
    signal_ = _b(0, 1.1003, 1.1001, haut=1.1004, bas=1.0999)
    c._confirmer_en_m1("EURUSD_otc", _signal(0), [signal_], _vue(0))
    hesite = _b(1, 1.1001, 1.1002)          # monte, sous le plus haut
    assert c._confirmer_en_m1("EURUSD_otc", None, [signal_, hesite],
                              _vue(1)) is None
    assert "EURUSD_otc" in c._en_attente, "toujours dans la fenêtre"
    casse = _b(2, 1.1002, 1.1008)
    joue = c._confirmer_en_m1("EURUSD_otc", None, [signal_, hesite, casse],
                              _vue(2))
    assert joue is not None and "n°2" in joue.reason


def test_fenetre_de_2_abandonne_apres_deux_bougies(course):
    c = course("2")
    signal_ = _b(0, 1.1003, 1.1001, haut=1.1004, bas=1.0999)
    c._confirmer_en_m1("EURUSD_otc", _signal(0), [signal_], _vue(0))
    bougies = [signal_]
    for i in (1, 2):
        bougies.append(_b(i, 1.1001, 1.1000))
        assert c._confirmer_en_m1("EURUSD_otc", None, list(bougies),
                                  _vue(i)) is None
    assert c._en_attente == {}
    assert c.etat.activite_depuis(48)["non_confirmes"] == 1


def test_le_rejeu_note_quand_la_confirmation_arrive():
    from maxprofit.apprentissage.historique import _confirmation_m1
    serie = [_b(0, 1.1003, 1.1001, haut=1.1004, bas=1.0999),
             _b(1, 1.1001, 1.1002), _b(2, 1.1002, 1.1008)] + \
        [_b(i, 1.1008, 1.1010) for i in range(3, 20)]
    closes = {b.ts_sec: b.close for b in serie}
    sortie = _confirmation_m1(serie, 0, True, closes, 900)
    assert sortie["retournement_suivant"] == 0.0
    assert sortie["attente_confirmation"] == 2.0
    assert sortie["gagne_confirme"] == 1.0
    plate = [_b(i, 1.1001, 1.1000) for i in range(20)]
    assert _confirmation_m1(plate, 0, True, {b.ts_sec: b.close for b in plate},
                            900)["attente_confirmation"] == 0.0


# --- l'englobante du mode strict (27/12) ------------------------------------

def test_l_englobante_avale_le_corps_de_la_precedente():
    from maxprofit.live.plan_demo import englobante_m1
    rouge = _b(0, 1.1004, 1.1001)
    assert englobante_m1(True, _b(1, 1.1000, 1.1006), rouge)
    assert not englobante_m1(True, _b(1, 1.1002, 1.1006), rouge), \
        "ouvre au-dessus de la clôture rouge : n'avale pas son corps"
    assert not englobante_m1(True, _b(1, 1.1001, 1.1004), rouge), \
        "corps égal : pas strictement plus grand"
    assert not englobante_m1(True, _b(1, 1.1000, 1.1006),
                             _b(0, 1.1001, 1.1004)), "précédente verte"
    assert englobante_m1(False, _b(1, 1.1005, 1.0999),
                         _b(0, 1.1001, 1.1004))


def _strict(c, actif=True):
    c._renfort_actif = actif
    return c


def test_en_mode_strict_le_signal_attend_une_englobante_jusqu_a_3_bougies(
        course):
    c = _strict(course("suivante"))
    descente = [_b(i, 1.1060 - 0.0005 * i, 1.1055 - 0.0005 * i)
                for i in range(80)]
    signal_ = descente[-1]
    assert c._confirmer_en_m1("EURUSD_otc", _signal(79), descente,
                              _vue(79)) is None
    # 1re bougie : un retournement qui suffirait hors du mode strict, mais
    # pas une englobante (la bougie du signal est rouge, corps de 5 points).
    b1 = _b(80, signal_.close, signal_.close + 0.0004,
            haut=signal_.high + 0.0001)
    assert c._confirmer_en_m1("EURUSD_otc", None, descente + [b1],
                              _vue(80)) is None
    assert "EURUSD_otc" in c._en_attente, "toujours dans la fenêtre"
    b2 = _b(81, b1.close, b1.close - 0.0003)        # rouge
    assert c._confirmer_en_m1("EURUSD_otc", None, descente + [b1, b2],
                              _vue(81)) is None
    b3 = _b(82, b2.close - 0.0001, b1.close + 0.0002)   # avale b2
    joue = c._confirmer_en_m1("EURUSD_otc", None, descente + [b1, b2, b3],
                              _vue(82))
    assert joue is not None and "englobante M1 n°3" in joue.reason
    assert c._entree_englobante


def test_en_mode_strict_rien_au_dela_de_3_bougies(course):
    c = _strict(course("suivante"))
    base = [_b(i, 1.1060 - 0.0005 * i, 1.1055 - 0.0005 * i)
            for i in range(80)]
    c._confirmer_en_m1("EURUSD_otc", _signal(79), base, _vue(79))
    serie = list(base)
    for i in range(80, 84):
        serie.append(_b(i, serie[-1].close, serie[-1].close - 0.0002))
        assert c._confirmer_en_m1("EURUSD_otc", None, serie, _vue(i)) is None
    assert c._en_attente == {}, "abandonné après la 3e bougie"


def test_hors_du_mode_strict_le_retournement_reste_la_regle(course):
    c = _strict(course("suivante"), actif=False)
    signal_ = _b(0, 1.1003, 1.1001, haut=1.1004, bas=1.0999)
    c._confirmer_en_m1("EURUSD_otc", _signal(0), [signal_], _vue(0))
    joue = c._confirmer_en_m1("EURUSD_otc", None,
                              [signal_, _b(1, 1.1001, 1.1007)], _vue(1))
    assert joue is not None and "englobante" not in joue.reason
    assert not c._entree_englobante


def test_en_mode_strict_une_cassure_m1_n_attend_meme_pas(course):
    from test_mode_strict import VAGUE, _doji
    c = _strict(course("suivante"))
    assert c._confirmer_en_m1("EURUSD_otc", _signal(0), _doji(VAGUE),
                              _vue(0)) is None
    assert c._en_attente == {}
    assert c.etat.activite_depuis(48)["strict_cassure"] == 1
    # Hors du mode strict, la même cassure attend sa bougie comme avant.
    c._renfort_actif = False
    c._confirmer_en_m1("EURUSD_otc", _signal(0), _doji(VAGUE), _vue(0))
    assert "EURUSD_otc" in c._en_attente


def test_la_bougie_du_signal_initial_est_gardee_a_la_confirmation(course):
    """27/12 : le « marché coincé » se mesure sur la bougie du signal, comme
    au rejeu, pas sur celle qui le confirme."""
    c = course("suivante")
    signal_ = _b(0, 1.1003, 1.1001, haut=1.1004, bas=1.0999)
    c._confirmer_en_m1("EURUSD_otc", _signal(0), [signal_], _vue(0))
    assert c._bougie_du_signal is None
    c._confirmer_en_m1("EURUSD_otc", None, [signal_, _b(1, 1.1001, 1.1007)],
                       _vue(1))
    assert c._bougie_du_signal is signal_


# --- « Active l'entrée englobante en mode strict » (28/12) -------------------

TOUS_LES_REGLAGES = ["0", "meme", "suivante", "2", "3"]
#: Une descente régulière : la bougie du signal est rouge, corps de 5 points,
#: et n'est pas une cassure M1.
DESCENTE = [_b(i, 1.1060 - 0.0005 * i, 1.1055 - 0.0005 * i) for i in range(80)]


def _suite(*corps):
    """Les bougies qui suivent, chacune décrite par son corps en points, en
    partant de la clôture de la précédente (un point sous elle si verte)."""
    serie = list(DESCENTE)
    for i, points in enumerate(corps, 80):
        depart = serie[-1].close - (0.0001 if points > 0 else 0)
        serie.append(_b(i, depart, depart + points / 10_000))
    return serie


@pytest.mark.parametrize("mode", TOUS_LES_REGLAGES)
@pytest.mark.parametrize("corps, entree", [
    ([7], 1), ([-2, 4], 2), ([-1, -3, 6], 3),
    ([-1, -2, -3, 6], None), ([3, -1, -1], None)])
def test_en_mode_strict_l_englobante_joue_a_tous_les_reglages(
        course, mode, corps, entree):
    """À « 0 », le réglage de Render, elle était annoncée et ne jouait
    jamais : `_confirmer_en_m1` rendait le signal avant de la regarder."""
    c = _strict(course(mode))
    serie = _suite(*corps)
    assert c._confirmer_en_m1("EURUSD_otc", _signal(79), serie[:80],
                              _vue(79)) is None, "le signal brut ne part plus"
    joues = {}
    for i in range(80, len(serie)):
        ordre = c._confirmer_en_m1("EURUSD_otc", None, serie[:i + 1], _vue(i))
        if ordre is not None:
            joues[i - 79] = ordre
            assert c._entree_englobante and c._bougie_du_signal is serie[79]
    assert list(joues) == ([entree] if entree else [])
    if entree:
        assert f"englobante M1 n°{entree}" in joues[entree].reason
        assert joues[entree].decided_at_ms == _vue(79 + entree).now_ms
    activite = c.etat.activite_depuis(48)
    assert activite.get("strict_englobante", 0) == (1 if entree else 0)
    assert activite.get("strict_sans_englobante", 0) == (0 if entree else 1)
    assert not activite.get("confirmes") and not activite.get("non_confirmes")


@pytest.mark.parametrize("mode", TOUS_LES_REGLAGES)
def test_le_mode_strict_fini_le_reglage_reprend_ses_droits(course, mode):
    """Après l'entrée stricte, l'ordre suivant ne doit pas porter sa marque ;
    et le signal qui attendait son englobante suit le réglage : abandonné s'il
    n'attend aucune bougie, ou la première seulement."""
    c = _strict(course(mode))
    serie = _suite(7, -2, -2)
    c._confirmer_en_m1("EURUSD_otc", _signal(79), serie[:80], _vue(79))
    assert c._confirmer_en_m1("EURUSD_otc", None, serie[:81], _vue(80))
    assert c._entree_englobante
    c._confirmer_en_m1("EURUSD_otc", _signal(81), serie[:82], _vue(81))
    assert "EURUSD_otc" in c._en_attente
    c._renfort_actif = False                       # un gain
    ordre = c._confirmer_en_m1("EURUSD_otc", None, serie, _vue(82))
    assert ordre is None
    assert ("EURUSD_otc" in c._en_attente) is (mode in ("2", "3"))
    assert not c._entree_englobante
    if mode == "0":
        signal = _signal(82)
        assert c._confirmer_en_m1("EURUSD_otc", signal, serie,
                                  _vue(82)) is signal
        assert not c._entree_englobante


@pytest.mark.parametrize("reglage", [("RENFORT_APRES_PERTES", 2), None])
def test_l_englobante_est_celle_du_mode_strict_seul(course, monkeypatch,
                                                    reglage):
    """Ni le renfort (en étude), ni une stratégie qui porte déjà son
    retournement ne l'attendent."""
    c = _strict(course("0"))
    if reglage:
        monkeypatch.setattr("maxprofit.live.plan_demo." + reglage[0],
                            reglage[1])
    else:
        c.englobante_en_strict = False
    signal = _signal(79)
    assert c._confirmer_en_m1("EURUSD_otc", signal, DESCENTE,
                              _vue(79)) is signal


def test_l_activite_dit_ce_que_l_englobante_retient():
    """« 🔕 Aucun ordre depuis… » cite cette ligne : elle doit dire où sont
    passés les signaux."""
    from maxprofit.live.plan_demo import texte_activite
    texte = lambda **a: texte_activite({"signaux": 9, **a}, 3)
    assert ("englobante M1 : 5 signal(aux) l'ont attendue, 1 l'ont eue, "
            "2 écarté(s) en cassure M1") in texte(
        strict_englobante=1, strict_sans_englobante=4, strict_cassure=2)
    assert "englobante M1 : 4 signal(aux) l'ont attendue, 0 l'ont eue" in \
        texte(strict_sans_englobante=4)
    assert "englobante M1 : 2 écarté(s) en cassure M1" in \
        texte(strict_cassure=2)
    assert "englobante" not in texte()


# --- /entree_englobante : l'englobante pour tous les ordres (28/12) -----------

@pytest.mark.parametrize("mode", TOUS_LES_REGLAGES)
def test_sur_choix_tous_les_ordres_attendent_une_englobante(course, mode):
    """Sans une seule perte, le signal brut ne part plus ; l'englobante joue,
    et l'ordre n'est pas dit « mode strict »."""
    c = course(mode)
    c.entree_englobante = True
    assert not c._renfort_actif
    serie = _suite(-2, 4)
    assert c._confirmer_en_m1("EURUSD_otc", _signal(79), serie[:80],
                              _vue(79)) is None
    assert c._confirmer_en_m1("EURUSD_otc", None, serie[:81], _vue(80)) is None
    ordre = c._confirmer_en_m1("EURUSD_otc", None, serie, _vue(81))
    assert ordre.reason == "zone ; englobante M1 n°2 après le signal"
    assert c._entree_englobante
    if mode == "0":
        c.entree_englobante = False              # /entree_normale
        signal = _signal(81)
        assert c._confirmer_en_m1("EURUSD_otc", signal, serie,
                                  _vue(81)) is signal
        assert not c._entree_englobante


def test_une_strategie_deja_retournee_n_attend_pas_l_englobante(course):
    c = course("0")
    c.entree_englobante, c.englobante_en_strict = True, False
    signal = _signal(79)
    assert c._confirmer_en_m1("EURUSD_otc", signal, DESCENTE,
                              _vue(79)) is signal
