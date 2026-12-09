"""La pause après deux pertes d'affilée (08/12 : « trouve un moyen pour
éviter les 3 loss »). Après deux pertes réelles, plus d'ordre réel : les
signaux sont suivis à blanc, jugés à leur échéance sur nos bougies, et la
course reprend au premier qui aurait gagné.

En étude depuis le 09/12 : la course ne l'applique pas (`None`), /bilan la
rejoue sur les ordres réels. Ces tests gardent la mécanique prête."""

from __future__ import annotations

import itertools

import pytest

from maxprofit.core.types import Candle, Direction, Signal
from maxprofit.execution.journal import JournalExecution
from maxprofit.live import plan_demo
from maxprofit.live.plan_demo import CoursePlanDemo

from test_plan_demo import (PAIRES_TEST, T0_MS, CourtierFactice,
                            LecteurFactice, _plan)

T0 = T0_MS // 1000 // 60 * 60


@pytest.fixture
def fabriquer(tmp_path, monkeypatch):
    monkeypatch.setattr(plan_demo, "DELAI_INDEPENDANCE_SEC", 0)
    # En étude depuis le 09/12 (`None`) : ces tests la remettent pour
    # vérifier la mécanique, prête à être appliquée.
    monkeypatch.setattr(plan_demo, "PERTES_AVANT_PAUSE", 2)
    monkeypatch.setenv("CONFIRMATION_M1", "0")
    monkeypatch.setenv("PAS_MAX", "2")
    numero = itertools.count()

    def faire(resultats, campagne=None):
        journal = JournalExecution(tmp_path / "exec.db",
                                   campagne=campagne or f"p-{next(numero)}")
        c = CoursePlanDemo(LecteurFactice(), CourtierFactice(resultats),
                           journal, _plan(sessions=10), PAIRES_TEST)
        # Les arrêts de journée du plan ne sont pas l'objet de ces tests.
        c.peut_ouvrir = lambda: None
        alertes = []
        c._alerter = alertes.append
        compteur = {"n": 0}

        def signal():
            paire = PAIRES_TEST[compteur["n"] % len(PAIRES_TEST)]
            compteur["n"] += 1
            c._bougies_du_signal = [Candle(
                pair=paire, tf_sec=60, ts_sec=T0 + 600 * compteur["n"],
                open=1.1, high=1.1002, low=1.0998, close=1.1000,
                tick_count=10, complete=True)]
            return Signal(pair=paire, direction=Direction.CALL,
                          decided_at_ms=T0_MS, expiry_sec=900,
                          reason="script")

        c.chercher_un_signal = signal
        return c, alertes
    return faire


def _en_pause(c):
    """Joue jusqu'à deux pertes d'affilée, session close."""
    for _ in range(6):
        if c.etat.session is None and c._pertes_daffilee() >= 2:
            return
        c.tour()
    raise AssertionError("pas de pause après les pertes scriptées")


def _bougie(paire, ts, close):
    return Candle(pair=paire, tf_sec=60, ts_sec=ts, open=1.1,
                  high=max(1.1, close), low=min(1.1, close), close=close,
                  tick_count=10, complete=True)


def test_apres_deux_pertes_plus_d_ordre_reel(fabriquer):
    c, alertes = fabriquer(["loose", "loose", "win", "win"])
    _en_pause(c)
    places = len(c.courtier.places)
    assert places == 2, "deux ordres réels, tous deux perdus"
    annonce = "⏸ <b>2 pertes d'affilée</b>"
    assert sum(a.startswith(annonce) for a in alertes) == 1
    c.tour()
    assert len(c.courtier.places) == places, "aucun 3e ordre réel"
    assert len(c._a_blanc) == 1
    paire, achat, entree, echeance = c._a_blanc[0]
    assert achat and entree == 1.1000
    assert echeance == c._bougies_du_signal[-1].ts_sec + 60 + 900
    activite = c.etat.activite_depuis(10 ** 6)
    assert activite["a_blanc"] == 1 and activite["pause_pertes"] == 1
    c.etat.bougies_evaluees = 10
    assert "⏸ pause après 2 pertes d'affilée : 1 signal(aux) suivi(s) à " \
        "blanc" in c.resume()
    assert "pause après 2 pertes : 1 fois, 1 signal(aux) à blanc" in \
        plan_demo.texte_activite(activite, 12)
    # Une seconde annonce ne vient pas pour la même pause.
    c.tour()
    c._annoncer_la_pause_si_besoin()
    assert sum(a.startswith(annonce) for a in alertes) == 1


def test_un_gain_a_blanc_leve_la_pause(fabriquer):
    c, alertes = fabriquer(["loose", "loose", "win"])
    _en_pause(c)
    c.tour()
    paire, _, _, echeance = c._a_blanc[0]
    c.bougies_collectees = lambda p, n: [
        _bougie(p, echeance - 120, 1.0990),
        _bougie(p, echeance - 60, 1.1004)]       # au-dessus : l'achat gagne
    c.tour()
    assert any("Reprise" in a and "aurait gagné à blanc" in a
               for a in alertes)
    assert c._a_blanc == [] and c._pause_active is False
    assert len(c.courtier.places) == 3, "l'ordre réel repart aussitôt"
    assert c.etat.activite_depuis(10 ** 6)["a_blanc_gagne"] == 1


@pytest.mark.parametrize("sortie", [1.0996, 1.1000])
def test_une_perte_ou_une_egalite_a_blanc_garde_la_pause(fabriquer, sortie):
    c, alertes = fabriquer(["loose", "loose", "win"])
    _en_pause(c)
    c.tour()
    paire, _, _, echeance = c._a_blanc[0]
    c.bougies_collectees = lambda p, n: [_bougie(p, echeance - 60, sortie)]
    c.tour()
    assert not any("Reprise" in a for a in alertes)
    assert len(c.courtier.places) == 2
    assert c.etat.activite_depuis(10 ** 6)["a_blanc_perdu"] == 1
    assert len(c._a_blanc) == 1, "le signal de ce passage est suivi à blanc"


def test_un_signal_a_blanc_sans_bougie_attend_puis_est_abandonne(
        fabriquer, monkeypatch):
    c, _ = fabriquer(["loose", "loose"])
    _en_pause(c)
    maintenant = 1_800_000_000
    monkeypatch.setattr(plan_demo.time, "time", lambda: maintenant)
    c.bougies_collectees = lambda p, n: []
    c._a_blanc = [("EURUSD_otc", True, 1.1, maintenant - 100)]
    c._juger_les_signaux_a_blanc()
    assert len(c._a_blanc) == 1, "trop tôt pour l'abandonner"
    c._a_blanc = [("EURUSD_otc", True, 1.1,
                   maintenant - plan_demo.DELAI_MAX_BLANC_SEC)]
    c._juger_les_signaux_a_blanc()
    assert c._a_blanc == []
    assert c.etat.activite_depuis(10 ** 9)["a_blanc_perdu_de_vue"] == 1
    # Trop tôt pour être jugé : la bougie d'échéance n'est pas close.
    c._a_blanc = [("EURUSD_otc", True, 1.1, maintenant - 30)]
    c.bougies_collectees = lambda p, n: [_bougie(p, maintenant - 90, 1.2)]
    c._juger_les_signaux_a_blanc()
    assert len(c._a_blanc) == 1


def test_le_compte_des_pertes(fabriquer, monkeypatch):
    c, _ = fabriquer([])
    resultats = []
    monkeypatch.setattr(c.journal, "derniers_resultats",
                        lambda n=10: resultats[:n])
    resultats[:] = [(3, "loose"), (2, "draw"), (1, "loose")]
    assert c._pertes_daffilee() == 2, "une égalité ne compte pas"
    resultats[:] = [(3, "loose"), (2, "win"), (1, "loose")]
    assert c._pertes_daffilee() == 1, "un gain remet à zéro"
    resultats[:] = [(3, "loose"), (1, "loose")]
    c._gain_a_blanc_ms = 2
    assert c._pertes_daffilee() == 1, "un gain à blanc remet à zéro"


def test_le_pas_suivant_d_une_session_attend_la_reprise(fabriquer,
                                                         monkeypatch):
    """Échelle à trois pas : pas 1 et pas 2 perdus, le pas 3 ne part plus.
    La session n'est pas soldée : son pas 3 part au premier ordre réel
    après un gain à blanc."""
    from maxprofit.plan.session import EtatSession
    monkeypatch.setenv("PAS_MAX", "3")
    c, alertes = fabriquer(["loose", "loose", "win"])
    assert c.pas_max == 3
    c.tour()
    c.tour()
    session = c.etat.session
    assert len(c.courtier.places) == 2
    assert session is not None and session.pas_joues == 2
    annonces = [a for a in alertes
                if a.startswith("⏸ <b>2 pertes d'affilée</b>")]
    assert len(annonces) == 1, "la pause s'annonce au milieu de la session"
    assert annonces[0].endswith(
        "La session en cours garde son pas 3 pour après la reprise.")
    c.tour()
    assert len(c.courtier.places) == 2, "pas de 3e ordre réel, donc pas " \
        "de 3e perte"
    assert len(c._a_blanc) == 1
    assert c.etat.session is session and session.pas_joues == 2, (
        "la session attend son pas, elle n'est ni coupée ni soldée")
    c.etat.bougies_evaluees = 10
    # /etat lit l'état que le fil de la course revérifie (au plus une
    # fois par minute) : jamais le journal lui-même.
    c._pause_active, c._pause_verifiee_ts = False, 0
    assert "; la session en cours attend" not in c.resume()
    c._verifier_les_pertes()
    assert "; la session en cours attend son pas 3" in c.resume()
    _, _, _, echeance = c._a_blanc[0]
    c.bougies_collectees = lambda p, n: [_bougie(p, echeance - 60, 1.1004)]
    for _ in range(3):              # le pas 3 veut aussi un autre actif
        c.tour()
        if len(c.courtier.places) == 3:
            break
    assert any("Reprise" in a for a in alertes)
    assert len(c.courtier.places) == 3, "le pas 3 part après la reprise"
    assert session.pas_joues == 3 and session.etat is EtatSession.GAGNEE
    assert c.etat.session is None


def test_en_etude_la_course_joue_tous_ses_ordres(fabriquer, monkeypatch):
    c, alertes = fabriquer(["loose", "loose", "win"])
    monkeypatch.setattr(plan_demo, "PERTES_AVANT_PAUSE", None)
    for _ in range(3):
        c.tour()
    assert len(c.courtier.places) == 3, "le 3e ordre part après 2 pertes"
    assert c._a_blanc == []
    assert not any(a.startswith("⏸") for a in alertes)
    c.etat.bougies_evaluees = 10
    assert "pause après" not in c.resume()


def test_apres_un_redemarrage_la_pause_reprend(fabriquer):
    c, _ = fabriquer(["loose", "loose"], campagne="reprise")
    _en_pause(c)
    derniers = c.journal.derniers_resultats(5)
    assert [r for _, r in derniers] == ["loose", "loose"]
    assert derniers[0][0] >= derniers[1][0], "le plus récent d'abord"
    relancee, _ = fabriquer(["win"], campagne="reprise")
    assert relancee._en_pause_apres_pertes() is True, (
        "dans le doute, on ne joue pas")
    relancee.tour()
    assert relancee.courtier.places == []


def test_le_journal_rend_les_derniers_resultats_le_plus_recent_d_abord(
        tmp_path):
    from maxprofit.execution.journal import Execution
    journal = JournalExecution(tmp_path / "j.db", campagne="t")

    def ordre(clic, resultat, accepte=True):
        journal.ecrire(Execution(
            pair="A_otc", sens="call", mise=1.0, signal_ts_ms=1,
            prix_attendu=1.0, payout_flux_pct=92, expiration_sec=900,
            clic_ts_ms=clic, accepte=accepte, resultat=resultat,
            profit=0.92 if resultat == "win" else -1.0))

    ordre(1000, "loose")
    ordre(2000, "win")
    ordre(3000, "draw")
    ordre(4000, "loose")
    ordre(5000, None)                       # en vol : pas encore dénoué
    ordre(6000, "loose", accepte=False)     # refusé : rien n'est parti
    assert journal.derniers_resultats(10) == [
        (4000, "loose"), (3000, "draw"), (2000, "win"), (1000, "loose")]
    assert journal.derniers_resultats(2) == [(4000, "loose"),
                                             (3000, "draw")]
    assert JournalExecution(tmp_path / "j.db",
                            campagne="autre").derniers_resultats() == []
    journal.close()
