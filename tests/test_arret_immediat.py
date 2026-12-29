"""« Si je demande d'arrêter je dois bien pouvoir le faire en confirmant »
(28/12) : /arreter laisse finir la session en cours, /arreter_confirmer ne
laisse plus partir aucun ordre, et /demarrer reprend le même plan."""

from __future__ import annotations

import asyncio
import itertools
import re
import threading
import time

import pytest

from maxprofit.core.types import Direction, Signal
from maxprofit.execution.journal import JournalExecution
from maxprofit.hosting import course as H
from maxprofit.hosting.course import SuperviseurCourse
from maxprofit.hosting.pilotage import Pilote, reglage_lance
from maxprofit.live import plan_demo as P
from maxprofit.live.plan_demo import CoursePlanDemo
from maxprofit.store.db import open_read_write

from test_confirmation_m1 import _b
from test_plan_demo import (PAIRES_TEST, T0_MS, CourtierFactice,
                            LecteurFactice, _plan)


@pytest.fixture(autouse=True)
def _reglage(monkeypatch):
    monkeypatch.setenv("CONFIRMATION_M1", "0")
    monkeypatch.setenv("PAS_MAX", "2")
    monkeypatch.setenv("MODE_STRICT", "0")
    monkeypatch.setenv("RECALAGE_DEMO", "0")
    monkeypatch.setattr(P, "DELAI_INDEPENDANCE_SEC", 0)
    monkeypatch.setattr(P, "PERTES_AVANT_PAUSE", None)


class Courtier(CourtierFactice):
    """Le broker scripté, dont chaque ordre reste en vol jusqu'à ce que le
    test le laisse se dénouer."""

    def __init__(self, resultats, retenir=False):
        super().__init__(resultats)
        self.retenir = retenir
        self.en_vol = threading.Event()
        self.echeance = threading.Event()
        self.fermetures = 0

    def denouer(self, ex):
        self.en_vol.set()
        if self.retenir:
            assert self.echeance.wait(10), "le test n'a jamais dénoué l'ordre"
            self.echeance.clear()
            self.en_vol.clear()
        return super().denouer(ex)

    def fermer(self):
        self.fermetures += 1


@pytest.fixture
def monter(tmp_path):
    """La vraie course, assemblée comme en production sur une vraie base et
    tenue par le vrai superviseur ; seuls le broker et les signaux sont
    scriptés. `chercher(n)` rend le numéro du signal joué à la n-ième
    recherche, ou `None`."""
    superviseurs = []

    def faire(resultats=(), retenir=False, chercher=lambda n: n,
              demarrer=True, configuration=lambda: None):
        chemin = tmp_path / f"base-{len(superviseurs)}.db"
        messages, courses = [], []
        courtier = Courtier(resultats, retenir)
        appels = itertools.count()

        def fabriquer(alerter=None):
            cfg = configuration()
            campagne = cfg.campagne if cfg else "arret"
            base = open_read_write(chemin)
            c = P._assembler(
                courtier, LecteurFactice(), base,
                JournalExecution(base, campagne=campagne),
                cfg.plan_de_course() if cfg else _plan(sessions=50),
                PAIRES_TEST, campagne, P.UNIVERS_EPINGLEES, None,
                messages.append, configuration=cfg)
            c.peut_ouvrir = lambda: None

            def signal():
                n = chercher(next(appels))
                return None if n is None else Signal(
                    pair=PAIRES_TEST[n % 2], direction=Direction.CALL,
                    decided_at_ms=T0_MS, expiry_sec=900, reason="scripté")
            c.chercher_un_signal = signal
            courses.append(c)
            return c

        s = SuperviseurCourse(fabriquer, alerter=messages.append,
                              pause_sec=0.01)
        s.messages, s.courses, s.courtier = messages, courses, courtier
        s.chemin = chemin
        superviseurs.append(s)
        if demarrer:
            s.demarrer()
        return s

    yield faire
    for s in superviseurs:
        s.courtier.retenir = False
        s.courtier.echeance.set()
        s.arreter()


def _resultats(s):
    """Lus d'une autre connexion : celle de la course est à son thread."""
    base = open_read_write(s.chemin)
    try:
        return [e.resultat for e in JournalExecution(
            base, campagne=s.courses[0].journal.campagne).toutes()]
    finally:
        base.close()


#: La fin de « Course arrêtée », quand /demarrer reprendrait le même plan.
NOUVEAU = ("\n🆕 Nouveau plan, au jour 1 : /demarrer_nouveau sur le même "
           "capital, /capital sur un autre montant")


def _attendre(condition, limite=5.0):
    fin = time.monotonic() + limite
    while time.monotonic() < fin:
        if condition():
            return True
        time.sleep(0.005)
    return False


HEURE = re.compile(r" à \d\d:\d\d:\d\d UTC")


def _arretee(s):
    assert _attendre(lambda: not s.tourne()), "la course ne s'arrête pas"
    assert not s.active and s.resume().startswith("⏸ course arrêtée")
    assert s.courtier.fermetures == len(s.courses), "connexion rendue"
    return [HEURE.sub("", m) for m in s.messages
            if "Course arrêtée" in m and HEURE.search(m)]


def _pas_perdu(s):
    """La course a perdu son 1er pas et ne trouve plus de signal."""
    assert _attendre(lambda: s.courses and s.courses[0].etat.session
                     and s.courses[0].etat.session.pas_joues == 1
                     and s.courses[0].etat.trade_en_cours is None)
    return s.courses[0]


# --- une session attend son pas suivant ---------------------------------------

UN_SEUL_SIGNAL = lambda n: 0 if n == 0 else None


def test_arreter_propose_de_confirmer_et_la_confirmation_arrete(monter):
    """Le cas du 28/12 : « la course s'arrêtera dès qu'elle sera terminée »,
    et rien pour arrêter tout de suite."""
    s = monter(["loose"], chercher=UN_SEUL_SIGNAL)
    c = _pas_perdu(s)
    reponse = s.suspendre()
    assert reponse == (
        "Une session est en cours : son pas 2/2 attend un signal, et la "
        "course s'arrêtera après. Pour arrêter tout de suite, sans jouer ce "
        "pas : /arreter_confirmer")
    time.sleep(0.1)
    assert s.tourne(), "sans confirmation, la session se termine d'abord"
    assert s.resume().startswith("⏹ <b>arrêt demandé</b> — ")
    assert s.suspendre(tout_de_suite=True) == "Plus aucun ordre ne part."
    assert _arretee(s) == [
        "⏹ <b>Course arrêtée</b>. La collecte continue. /demarrer reprend le "
        "même plan, au pas 2/2 de la session en cours." + NOUVEAU]
    assert len(s.courtier.places) == 1
    # Rien n'est perdu : la session attend, telle quelle.
    assert c.etat.session.pas_joues == 1 and c.etat.sessions_interrompues == 0


def test_sans_confirmer_la_session_se_termine_et_aucune_autre_ne_s_ouvre(
        monter):
    suite = threading.Event()
    s = monter(["loose", "win"],
               chercher=lambda n: n if n == 0 or suite.is_set() else None)
    _pas_perdu(s)
    s.suspendre()
    suite.set()
    assert _arretee(s) == ["⏹ <b>Course arrêtée</b>. La collecte continue. "
                           "/demarrer reprend le même plan." + NOUVEAU]
    assert len(s.courtier.places) == 2, "le pas 2, puis plus rien"
    assert s.courses[0].etat.session is None


def test_un_arret_confirme_ne_redevient_pas_un_arret_en_douceur(monter):
    s = monter(["loose"], retenir=True)
    assert s.courtier.en_vol.wait(5)
    s.suspendre(tout_de_suite=True)
    assert "Plus aucun ordre ne part. L'ordre EURUSD" in s.suspendre()
    s.courtier.echeance.set()
    _arretee(s)
    assert len(s.courtier.places) == 1


# --- un ordre est en vol ------------------------------------------------------

@pytest.mark.parametrize("resultat, reste", [
    ("loose", ", au pas 2/2 de la session en cours"), ("win", "")])
def test_l_ordre_deja_parti_va_a_son_terme_et_son_resultat_est_note(
        monter, resultat, reste):
    s = monter([resultat], retenir=True)
    assert s.courtier.en_vol.wait(5)
    c = s.courses[0]
    mise = c.etat.trade_en_cours[2]
    ordre = f"L'ordre EURUSD CALL {mise:.2f} $ se termine dans 15 min"
    assert s.suspendre() == (
        f"{ordre}. S'il perd, la course jouera encore le pas 2/2, puis "
        f"s'arrêtera. Pour ne pas jouer ce pas : /arreter_confirmer")
    assert s.suspendre(True) == (
        f"Plus aucun ordre ne part. {ordre} : il sera noté, puis la course "
        f"s'arrêtera.")
    time.sleep(0.05)
    assert s.tourne(), "elle attend le résultat"
    s.courtier.echeance.set()
    assert _arretee(s)[0].endswith(f"le même plan{reste}.{NOUVEAU}")
    assert len(s.courtier.places) == 1
    assert _resultats(s) == [resultat]


def test_au_dernier_pas_il_n_y_a_rien_a_confirmer(monter):
    s = monter(["loose", "loose"], retenir=True)
    assert s.courtier.en_vol.wait(5)
    s.courtier.echeance.set()
    assert _attendre(lambda: len(s.courtier.places) == 2
                     and s.courtier.en_vol.is_set())
    reponse = s.suspendre()
    assert reponse.endswith("se termine dans 15 min, puis la course "
                            "s'arrêtera.")
    s.courtier.echeance.set()
    _arretee(s)
    assert len(s.courtier.places) == 2


def test_un_ordre_echu_ou_rattrape_est_dit_sans_duree(monter):
    c = _course_nue(monter)
    c.etat.trade_en_cours = ("EURUSD_otc", "put", 1.5, int(time.time()) - 5)
    assert c.avant_l_arret(True) == (
        "Plus aucun ordre ne part. L'ordre EURUSD PUT 1.50 $ attend son "
        "résultat : il sera noté, puis la course s'arrêtera.")
    c.etat.trade_en_cours = ("EURUSD_otc", "put", 1.5, int(time.time()) + 61)
    assert "se termine dans 2 min" in c.avant_l_arret(True)
    c.etat.trade_en_cours = None
    c.attente_confirmation = "ordre EURUSD_otc put 1.50 $ en vol"
    assert c.ordre_en_vol() and not c.au_repos()
    assert c.avant_l_arret(False).startswith(
        "Un ordre déjà parti attend son résultat. S'il perd, la course "
        "jouera encore le pas 2/2")


def _course_nue(monter):
    s = monter(demarrer=False)
    return s._fabriquer()


def test_l_arret_confirme_attend_un_ordre_d_avant_le_redemarrage(monter,
                                                                 monkeypatch):
    """Un ordre de l'instance précédente, sans issue connue : on la note
    avant de s'arrêter, sinon elle manquerait au solde."""
    attente = ["ordre EURUSD_otc call 1.50 $ en vol"]

    def reste(course):
        course.attente_confirmation = attente[0]
        return bool(attente[0])
    monkeypatch.setattr(CoursePlanDemo, "_un_ordre_reste_a_confirmer", reste)
    s = monter(["win"])
    assert _attendre(lambda: s.courses and s.courses[0].attente_confirmation)
    assert "Un ordre déjà parti attend" in s.suspendre(True)
    time.sleep(0.1)
    assert s.tourne()
    attente[0] = None
    _arretee(s)
    assert s.courtier.places == []


# --- aucun ordre ne part après la réponse ---------------------------------------

@pytest.mark.parametrize("confirme", [False, True])
def test_un_arret_recu_pendant_la_recherche_du_signal_retient_l_ordre(
        monter, confirme):
    """Trouvé le 28/12 : la course au repos répondait « s'arrête dans un
    instant », puis ouvrait une session avec le signal qu'elle cherchait."""
    dedans, suite = threading.Event(), threading.Event()

    def chercher(n):
        dedans.set()
        suite.wait(5)
        return n
    s = monter(["loose"], chercher=chercher)
    assert dedans.wait(5)
    assert s.suspendre(confirme) == "Plus aucun ordre ne part."
    suite.set()
    _arretee(s)
    assert s.courtier.places == []
    assert s.courses[0].etat.session is None
    assert s.courses[0].etat.activite_depuis(48).get("ordres", 0) == 0


@pytest.mark.parametrize("consigne, pas_joues, part", [
    (H.ARRETER, 0, False), (H.ARRETER, 1, True),
    (H.ARRETER_MAINTENANT, 0, False), (H.ARRETER_MAINTENANT, 1, False)])
def test_un_arret_recu_a_l_instant_de_l_envoi_retient_l_ordre(
        monter, consigne, pas_joues, part):
    """Entre la réservation au journal et l'envoi : l'ordre est annulé et sa
    réservation ne bloque plus la course. Seul part le pas qui finit une
    session, si l'arrêt n'est pas confirmé."""
    s = monter(["loose", "loose"], demarrer=False)
    c = s._fabriquer()                 # tout dans le même thread
    c.ordre_permis = s.ordre_permis
    if pas_joues:
        c.tour()
    reserver = c.journal.reserver

    def reserver_puis_arret(*a):
        jeton = reserver(*a)
        s._consigne = consigne
        return jeton
    c.journal.reserver = reserver_puis_arret
    c.tour()
    assert len(s.courtier.places) == pas_joues + part
    assert c.etat.trade_en_cours is None and c.journal.reservations() == []
    if part:
        assert c.etat.session is None, "la session est finie"
        return
    assert c.journal.conn.execute(
        "SELECT refus FROM executions ORDER BY id DESC LIMIT 1").fetchone()[0] \
        == "non envoyé : arrêt demandé"
    c.tour()                       # la session ouverte pour rien est oubliée
    assert (c.etat.session is None) is (pas_joues == 0)
    assert c.au_repos() is (pas_joues == 0) and not c.ordre_en_vol()


def test_un_ordre_refuse_par_le_broker_ne_retient_pas_l_arret(monter):
    """La session ouverte par un ordre refusé n'a rien engagé : elle faisait
    attendre un signal de plus, et le jouait, avant de s'arrêter."""
    s = monter(["refus"], chercher=UN_SEUL_SIGNAL)
    assert _attendre(lambda: s.courses and s.courses[0].etat.session)
    c = s.courses[0]
    assert _attendre(lambda: c.etat.trade_en_cours is None)
    assert c.etat.session.pas_joues == 0
    assert s.suspendre() == "Plus aucun ordre ne part."
    _arretee(s)
    assert c.etat.session is None and c.etat.solde_ouverture_session is None


def test_ce_qu_une_consigne_laisse_partir():
    s = SuperviseurCourse(lambda a=None: None)
    permis = lambda: (s.ordre_permis(True), s.ordre_permis(False))
    assert permis() == (True, True)
    for consigne, attendu in ((H.RELANCER, (True, False)),
                              (H.RELANCER_MAINTENANT, (False, False)),
                              (H.ARRETER, (True, False)),
                              (H.ARRETER_MAINTENANT, (False, False))):
        s._consigne = consigne
        assert permis() == attendu, consigne


# --- la course ne tourne pas vraiment : démarrage, panne, départ programmé ------

def test_un_arret_pendant_la_connexion_ne_laisse_partir_aucun_ordre(monter):
    """Même le pas 2 d'une session restaurée : la réponse promet qu'aucun
    ordre ne part."""
    s = monter(["loose", "win"], chercher=lambda n: n if n != 1 else None)
    _pas_perdu(s)
    s.suspendre(tout_de_suite=True)
    _arretee(s)
    connexion, suite = threading.Event(), threading.Event()
    fabriquer = s._fabriquer

    def lente(alerter=None):
        connexion.set()
        suite.wait(5)
        return fabriquer(alerter)
    s._fabriquer = lente
    s.relancer()
    assert connexion.wait(5)
    assert s.suspendre() == "Plus aucun ordre ne part."
    suite.set()
    assert _arretee(s)[-1].endswith("au pas 2/2 de la session en cours."
                                    + NOUVEAU)
    assert len(s.courses) == 2 and len(s.courtier.places) == 1


@pytest.mark.parametrize("confirme", [False, True])
def test_un_arret_pendant_une_panne_n_attend_pas_la_reprise(monkeypatch,
                                                           confirme):
    """Jusqu'à trente minutes d'attente, puis une reconnexion au broker pour
    rien."""
    monkeypatch.setattr(H, "BACKOFF_SEC", 60)
    essais, messages = [], []

    def fabriquer(alerter=None):
        essais.append(1)
        raise OSError("broker injoignable")
    s = SuperviseurCourse(fabriquer, alerter=messages.append)
    s.demarrer()
    assert _attendre(lambda: s.echecs_consecutifs == 1)
    assert s.suspendre(confirme) == "Plus aucun ordre ne part."
    assert _attendre(lambda: not s.tourne(), 2)
    assert essais == [1] and "Course arrêtée" in messages[-1]


def test_demarrer_pendant_une_panne_reessaie_tout_de_suite(monkeypatch):
    monkeypatch.setattr(H, "BACKOFF_SEC", 60)
    essais = []

    def fabriquer(alerter=None):
        essais.append(1)
        raise OSError("broker injoignable")
    s = SuperviseurCourse(fabriquer)
    s.demarrer()
    assert _attendre(lambda: s.echecs_consecutifs == 1)
    s.relancer()
    assert _attendre(lambda: len(essais) == 2, 2)
    time.sleep(0.1)
    assert len(essais) == 2, "puis l'attente reprend"
    s.arreter()
    assert _attendre(lambda: not s.tourne(), 2)


def test_un_depart_programme_s_avance(monter):
    s = monter(chercher=lambda n: None, demarrer=False)
    s.debut_ts_sec = int(time.time()) + 3600
    s.demarrer()
    assert _attendre(s.en_attente) and "course armée" in s.resume()
    s.relancer()
    assert _attendre(lambda: s.courses, 2)
    assert s.tourne() and "armée" not in s.resume()


def test_un_demarrer_recu_pendant_l_annonce_de_l_arret_n_est_pas_perdu(
        monter):
    """L'annonce part sur le réseau : pendant ce temps, /demarrer parlait à
    un thread déjà condamné."""
    s = monter(chercher=lambda n: None)
    assert _attendre(lambda: s.courses)
    reponses, noter = [], s._alerter

    def alerter(message):
        noter(message)
        if "Course arrêtée" in message:
            reponses.append(s.relancer())
    s._alerter = alerter
    s.suspendre()
    assert _attendre(lambda: len(s.courses) == 2)
    assert reponses == ["La course démarre."] and s.tourne() and s.active


def test_un_demarrer_recu_pendant_l_abandon_n_est_pas_perdu(monkeypatch):
    monkeypatch.setattr(H, "BACKOFF_SEC", 0.001)
    essais, reponses = [], []

    def fabriquer(alerter=None):
        essais.append(1)
        raise OSError("broker injoignable")

    def alerter(message):
        if "ABANDONNÉE" in message and not reponses:
            reponses.append(s.relancer())
    s = SuperviseurCourse(fabriquer, alerter=alerter)
    s.demarrer()
    assert _attendre(lambda: len(essais) == 2 * H.ECHECS_MAX)
    assert reponses == ["La course démarre."]


def test_un_depart_programme_s_annule(monter):
    s = monter(demarrer=False)
    s.debut_ts_sec = int(time.time()) + 3600
    s.demarrer()
    assert _attendre(s.en_attente)
    s.suspendre()
    assert _attendre(lambda: not s.tourne(), 2)
    assert s.courses == []
    # Annulé avant d'être appliqué, l'arrêt ne fait pas tourner à vide.
    s = monter(demarrer=False)
    s.debut_ts_sec = int(time.time()) + 3600
    attentes = []
    attendre = s._appel.wait
    s._appel.wait = lambda d: attentes.append(d) or attendre(d)
    s._appel.set()
    s.demarrer()
    time.sleep(0.2)
    assert len(attentes) <= 2 and s.tourne()


# --- arrêter puis reprendre -----------------------------------------------------

@pytest.mark.parametrize("annuler", [False, True])
def test_un_demarrer_recu_pendant_la_fermeture_n_est_pas_perdu(monter,
                                                               annuler):
    """La fermeture de la connexion dure : /demarrer répondait « la course
    repart », et elle s'arrêtait."""
    s = monter(chercher=lambda n: None, demarrer=False)
    ferme, suite = threading.Event(), threading.Event()
    fermer = s.courtier.fermer

    def lente():
        ferme.set()
        suite.wait(5)
        fermer()
    s.courtier.fermer = lente
    s.demarrer()
    assert _attendre(lambda: s.courses)
    s.suspendre()
    assert ferme.wait(5)
    if annuler:
        assert s.continuer()
    else:
        s.relancer()
    suite.set()
    assert _attendre(lambda: len(s.courses) == 2)
    assert s.tourne() and s.active
    assert HEURE.search(s.messages[-1])
    assert HEURE.sub("", s.messages[-1]) == (
        "🔄 <b>Course relancée</b> sur le "
        + ("même plan." if annuler else "nouveau réglage."))
    assert not any("Course arrêtée" in m for m in s.messages)


def test_annuler_un_arret_laisse_la_course_continuer(monter):
    suite = threading.Event()
    s = monter(["loose", "win", "win"],
               chercher=lambda n: n if n == 0 or suite.is_set() else None)
    assert s.continuer() is False, "rien à annuler"
    _pas_perdu(s)
    s.suspendre()
    assert s.continuer() is True and s.continuer() is False
    suite.set()
    assert _attendre(lambda: len(s.courtier.places) >= 3)
    assert len(s.courses) == 1, "ni reconstruite ni arrêtée"


def test_la_base_ne_remplace_pas_un_arret_confirme_pendant_sa_lecture(monter):
    """/arreter_confirmer enregistre « arrêtée » : relue au même moment, la
    base ne doit pas en refaire un arrêt en douceur."""
    s = monter(["loose"], chercher=UN_SEUL_SIGNAL, demarrer=False)
    s.verification_sec = 0.0
    lecture, suite = threading.Event(), threading.Event()

    def base(course):
        if course.etat.session is None:
            return None
        lecture.set()
        suite.wait(5)
        return H.ARRETER
    s._consigne_externe = base
    s.demarrer()
    assert lecture.wait(5)
    s.suspendre(tout_de_suite=True)
    suite.set()
    _arretee(s)
    assert len(s.courtier.places) == 1


def test_la_session_en_pause_se_retrouve_apres_l_arret(monter):
    """La course reconstruite relit son état en base : elle joue le pas 2,
    à la mise du pas 2, et finit sa session."""
    suite = threading.Event()
    s = monter(["loose", "win"],
               chercher=lambda n: n if n == 0 or suite.is_set() else None)
    mise = _pas_perdu(s).etat.session.mise_courante()
    s.suspendre(tout_de_suite=True)
    _arretee(s)
    assert s.relancer() == "La course démarre."
    assert _attendre(lambda: len(s.courses) == 2)
    assert s.courses[1].etat.session.pas_joues == 1
    suite.set()
    assert _attendre(lambda: len(s.courtier.mises_recues) >= 2)
    assert s.courtier.mises_recues[1] == pytest.approx(mise)
    assert _attendre(lambda: any("Session gagnée" in m for m in s.messages))


# --- les commandes --------------------------------------------------------------

@pytest.fixture
def pilote(monter):
    """Les commandes de Telegram, branchées comme dans le service."""
    boite = []
    s = monter(["loose"], chercher=UN_SEUL_SIGNAL, demarrer=False,
               configuration=lambda: reglage_lance(boite[0].charger()))
    p = Pilote(lambda: open_read_write(s.chemin), lambda: s, "plan-demo-v2")
    boite.append(p)
    p.sup = s
    return p


def _arreter_au_jour_6(p):
    """La course perd son 1er pas, puis s'arrête ; son plan en est au jour 6."""
    _pas_perdu(p.sup)
    p("arreter", "confirmer")
    _arretee(p.sup)
    conn = open_read_write(p.sup.chemin)
    n = conn.execute("UPDATE plan_etat SET jour = 6, solde = 262.40 "
                     "WHERE campagne = ?", (p.charger().campagne,)).rowcount
    conn.commit()
    conn.close()
    assert n == 1, "la course a enregistré son état"


def test_arreter_confirmer_de_bout_en_bout(pilote):
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    campagne = pilote.charger().campagne
    reponse = pilote("arreter")
    assert reponse.startswith("⏹ <b>Arrêt demandé.</b> Une session est en")
    assert "/arreter_confirmer" in reponse and pilote.sup.tourne()
    reponse = pilote("arreter", "confirmer")
    assert reponse == "⏹ <b>Arrêt confirmé.</b> Plus aucun ordre ne part."
    _arretee(pilote.sup)
    cfg = pilote.charger()
    assert not cfg.lancee and cfg.campagne == campagne
    assert "déjà arrêtée" in pilote("arreter")


def test_la_reprise_annonce_le_solde_d_apres_le_dernier_ordre(pilote):
    """Vu en faisant tourner le service entier : l'état enregistré après un
    pas perdu portait le solde d'avant lui, et la reprise l'annonçait."""
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    pilote("arreter", "confirmer")
    _arretee(pilote.sup)
    solde = 250 - pilote.sup.courtier.mises_recues[0]
    assert f": jour 1, solde {solde:.2f} $." in pilote("demarrer")


def test_deux_arrets_de_suite_sont_tous_deux_confirmes(monter):
    """Le bot tait une demi-heure un message identique : le second « Course
    arrêtée » n'arrivait jamais."""
    from test_telegram import FauxClient, _bot
    client = FauxClient()
    bot = _bot(client)
    s = monter(chercher=lambda n: None, demarrer=False)
    s._alerter = lambda m: asyncio.run(bot.alerter(m))
    for tour in (1, 2):
        s.relancer()
        assert _attendre(lambda: len(s.courses) == tour)
        s.suspendre()
        _arretee(s)
        assert _attendre(lambda: sum(
            "Course arrêtée" in m for _, m in client.envoyes) == tour)
        time.sleep(1.1)


def test_demarrer_apres_un_arret_reprend_le_meme_plan(pilote):
    """/demarrer ouvrait un nouveau plan au capital de départ, jour 1 : les
    gains étaient oubliés, alors que le bot écrivait « /demarrer pour
    reprendre »."""
    pilote("capital", "200")
    pilote("demarrer")
    lancee = pilote.charger()
    _arreter_au_jour_6(pilote)
    reponse = pilote("demarrer")
    assert reponse == (
        f"▶️ <b>Reprise</b> du plan {lancee.campagne} : jour 6, solde "
        f"262.40 $. La course démarre.\n{lancee.ligne_entree()}\n🆕 Nouveau "
        f"plan, au jour 1 : /demarrer_nouveau sur le même capital (200.00 $), "
        f"/capital sur un autre montant")
    assert pilote.charger() == lancee
    assert _attendre(lambda: len(pilote.sup.courses) == 2)
    reprise = pilote.sup.courses[1]
    assert reprise.journal.campagne == lancee.campagne
    assert reprise.etat.session.pas_joues == 1, "au pas 2, comme annoncé"


def test_demarrer_annule_un_arret_en_attente(pilote):
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    lancee = pilote.charger()
    pilote("arreter")
    assert "Arrêt annulé" in pilote("demarrer")
    assert pilote.charger() == lancee and pilote.sup.tourne()
    assert "Déjà lancé" in pilote("demarrer")
    assert len(pilote.sup.courses) == 1


def test_un_nouveau_reglage_en_attente_survit_a_un_arret_annule(pilote):
    """/capital, /demarrer (la relance attend la fin de la session), puis
    /arreter et /demarrer : « la course continue le même plan » aurait
    continué l'ancien."""
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    pilote("capital", "500")
    time.sleep(1.1)                 # la campagne porte la seconde du lancement
    assert pilote("demarrer").startswith(
        "✅ <b>Lancé.</b> Nouveau plan, au jour 1, sur 500.00 $. Une session "
        "est en cours : la course repartira avec ce réglage dès qu'elle sera "
        "terminée. Pour ne pas l'attendre : /demarrer_maintenant\n")
    assert pilote.sup.resume().startswith(
        "🔄 <b>nouveau réglage en attente</b> — "), "une relance, pas un arrêt"
    nouvelle = pilote.charger()
    assert pilote("configuration").endswith(
        "⏳ L'ancien plan finit sa session avant de laisser la place à "
        "celui-ci. Pour ne pas l'attendre : /demarrer_maintenant")
    pilote("arreter")
    assert pilote("demarrer").startswith(
        "▶️ Une session est en cours : la course repartira avec ce réglage")
    assert pilote.charger() == nouvelle
    pilote.sup.courses[0].etat.session = None       # la session se termine
    assert _attendre(lambda: len(pilote.sup.courses) == 2)
    assert pilote.sup.courses[1].journal.campagne == nouvelle.campagne


def test_un_reglage_jamais_joue_garde_son_capital(pilote):
    """Le plan en attente n'a pas de solde : celui de la course en mémoire
    est celui de l'ancien plan."""
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    pilote("capital", "500")
    time.sleep(1.1)
    pilote("demarrer")
    pilote("sessions", "4")
    time.sleep(1.1)
    pilote("demarrer")
    assert pilote.charger().capital == 500


def test_demarrer_nouveau_repart_du_capital_de_l_ancien_plan(pilote):
    """« Remets la possibilité de créer un nouveau plan avec le même capital
    que l'ancien » (28/12) : il partait du solde atteint."""
    pilote("capital", "200")
    pilote("demarrer")
    ancienne = pilote.charger().campagne
    _arreter_au_jour_6(pilote)
    assert "calculé sur le solde atteint, 262.40 $" in pilote("configuration")
    time.sleep(1.1)                 # la campagne porte la seconde du lancement
    assert pilote("demarrer", "nouveau").startswith(
        "✅ <b>Lancé.</b> Nouveau plan, au jour 1, sur 200.00 $. ")
    cfg = pilote.charger()
    assert cfg.capital == 200 and cfg.campagne != ancienne
    assert cfg.campagnes_precedentes == ["plan-demo-v2", ancienne]
    etat = _campagne_en_route(pilote, cfg.campagne).etat
    assert (etat.jour, etat.solde, etat.session) == (1, 200.0, None)


def test_demarrer_nouveau_pendant_la_course(pilote):
    """Sans arrêt : même capital, dans un autre plan, dès la fin de la
    session, ou tout de suite."""
    pilote("capital", "200")
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    ancienne = pilote.charger().campagne
    time.sleep(1.1)
    reponse = pilote("demarrer", "nouveau maintenant")
    assert reponse.startswith("✅ <b>Lancé.</b> Nouveau plan, au jour 1, sur "
                              "200.00 $. La course repart avec ce réglage")
    cfg = pilote.charger()
    assert cfg.capital == 200 and cfg.campagne != ancienne
    assert _campagne_en_route(pilote, cfg.campagne).etat.solde == 200


def test_demarrer_nouveau_garde_le_capital_demande(pilote):
    pilote("capital", "200")
    pilote("demarrer")
    _arreter_au_jour_6(pilote)
    pilote("capital", "500")
    pilote("sessions", "4")
    time.sleep(1.1)
    pilote("demarrer", "nouveau")
    cfg = pilote.charger()
    assert (cfg.capital, cfg.sessions_par_jour) == (500, 4)


def test_un_reglage_change_apres_l_arret_ouvre_un_plan_sur_le_solde_atteint(
        pilote):
    pilote("capital", "200")
    pilote("demarrer")
    ancienne = pilote.charger().campagne
    _arreter_au_jour_6(pilote)
    assert pilote("sessions", "4").endswith(
        "\n\n(calculé sur le solde atteint, 262.40 $)\n\n"
        "🆕 /demarrer ouvre un <b>nouveau plan</b>, au jour 1, sur 262.40 $.\n"
        "🆕 Sur le même capital que l'ancien, 200.00 $ : /demarrer_nouveau\n"
        "▶️ Pour garder l'ancien (jour 6, 262.40 $) : /demarrer_reprendre")
    time.sleep(1.1)
    assert "✅ <b>Lancé.</b>" in pilote("demarrer")
    cfg = pilote.charger()
    assert cfg.capital == pytest.approx(262.40) and cfg.campagne != ancienne
    # Un capital retouché l'emporte, comme en cours de route.
    pilote("arreter", "confirmer")
    _arretee(pilote.sup)
    pilote("capital", "500")
    time.sleep(1.1)
    pilote("demarrer")
    assert pilote.charger().capital == 500


def test_une_course_abandonnee_reprend_le_meme_plan(pilote, monkeypatch):
    """Cinq échecs de connexion, puis /demarrer : le plan repartait à zéro."""
    monkeypatch.setattr(H, "BACKOFF_SEC", 0.01)
    fabriquer = pilote.sup._fabriquer
    pannes = [1] * H.ECHECS_MAX

    def capricieux(alerter=None):
        if pannes:
            pannes.pop()
            raise OSError("broker injoignable")
        return fabriquer(alerter)
    pilote.sup._fabriquer = capricieux
    pilote("demarrer")
    lancee = pilote.charger()
    assert _attendre(lambda: pilote.sup.abandonnee and not pilote.sup.tourne())
    assert HEURE.search(pilote.sup.messages[-1])
    assert "/demarrer reprend le même plan" in pilote.sup.messages[-1]
    assert f"Départ</b> du plan {lancee.campagne} : jour 1" in pilote(
        "demarrer"), "elle n'avait encore rien joué"
    assert pilote.charger() == lancee
    assert _attendre(lambda: pilote.sup.courses)


def test_base_injoignable_la_course_s_arrete_quand_meme(pilote, monkeypatch):
    """L'arrêt s'enregistrait d'abord : base en panne, la course continuait
    et l'utilisateur ne recevait aucune réponse."""
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    ouvrir = pilote._ouvrir

    def panne():
        raise OSError("connexion à la base perdue")
    pilote._ouvrir = panne
    reponse = pilote("arreter", "confirmer")
    assert "Arrêt confirmé" in reponse
    assert "L'arrêt n'a pas pu être enregistré" in reponse
    _arretee(pilote.sup)
    pilote._ouvrir = ouvrir
    assert pilote.charger().lancee, "rien d'enregistré : le message le dit"
    assert "pas pu être" not in pilote("arreter")
    assert not pilote.charger().lancee


# --- un nouveau plan ------------------------------------------------------------

def _campagne_en_route(p, campagne):
    assert _attendre(lambda: p.sup.courses
                     and p.sup.courses[-1].journal.campagne == campagne)
    return p.sup.courses[-1]


@pytest.mark.parametrize("montant", ["200", "300"])
def test_le_capital_demande_ouvre_un_nouveau_plan_meme_identique(pilote,
                                                                 montant):
    """« Je n'arrive pas à changer le capital, j'ai fait arrêter mais je ne
    peux pas configurer un nouveau plan » (28/12). Le montant du lancement,
    retapé, était ignoré : le bot affichait le solde atteint et /demarrer
    reprenait l'ancien plan."""
    pilote("capital", "200")
    pilote("demarrer")
    ancienne = pilote.charger().campagne
    _arreter_au_jour_6(pilote)
    reponse = pilote("capital", montant)
    assert f"Capital : <b>{montant}.00 $</b>" in reponse
    assert "solde atteint" not in reponse
    assert reponse.endswith(
        f"🆕 /demarrer ouvre un <b>nouveau plan</b>, au jour 1, sur "
        f"{montant}.00 $.\n▶️ Pour garder l'ancien (jour 6, 262.40 $) : "
        f"/demarrer_reprendre")
    assert pilote("configuration") in reponse, "redit à chaque affichage"
    time.sleep(1.1)                 # la campagne porte la seconde du lancement
    assert pilote("demarrer").startswith(
        f"✅ <b>Lancé.</b> Nouveau plan, au jour 1, sur {montant}.00 $. "
        f"La course démarre.\n")
    cfg = pilote.charger()
    assert cfg.campagne != ancienne and cfg.capital == float(montant)
    etat = _campagne_en_route(pilote, cfg.campagne).etat
    assert (etat.jour, etat.solde, etat.plan.capital_initial, etat.session) \
        == (1, float(montant), float(montant), None)
    # Lancé, il n'est plus « demandé » : /demarrer ne rouvre pas un plan.
    assert "Déjà lancé" in pilote("demarrer")


def test_le_capital_demande_en_cours_de_course_attend_demarrer(pilote):
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    ancienne = pilote.charger().campagne
    assert pilote("capital", "250").endswith(
        "ℹ️ La course en cours garde l'ancien réglage : /demarrer pour "
        "appliquer celui-ci, dans un nouveau plan au jour 1, sur 250.00 $.")
    assert pilote.charger().campagne == ancienne
    time.sleep(1.1)
    assert "Nouveau plan, au jour 1, sur 250.00 $" in pilote("demarrer")
    assert pilote.charger().campagne != ancienne


def test_reprendre_garde_l_ancien_plan_et_oublie_le_capital_demande(pilote):
    pilote("demarrer")
    lancee = pilote.charger()
    _arreter_au_jour_6(pilote)
    pilote("capital", "500")
    pilote("sessions", "4")
    reponse = pilote("demarrer", "reprendre")
    assert reponse.startswith(f"▶️ <b>Reprise</b> du plan {lancee.campagne} : "
                              f"jour 6, solde 262.40 $.")
    assert reponse.endswith("\nVos changements de réglage sont annulés.")
    assert pilote.charger() == lancee
    assert _attendre(lambda: len(pilote.sup.courses) == 2)
    assert "annulés" not in pilote("demarrer", "reprendre")


def test_rien_de_change_le_bot_dit_que_demarrer_reprendra(pilote):
    assert "/demarrer reprend" not in pilote("configuration")
    pilote("demarrer")
    assert "/demarrer reprend" not in pilote("configuration")
    _arreter_au_jour_6(pilote)
    assert pilote("configuration").endswith(
        "\n\n▶️ /demarrer reprend le plan arrêté (jour 6, 262.40 $).\n"
        "🆕 Nouveau plan, au jour 1 : /demarrer_nouveau sur le même capital "
        "(250.00 $), /capital sur un autre montant")


def test_un_redemarrage_n_applique_pas_le_capital_en_attente(pilote):
    """Le solde du plan vaut capital + profits : reconstruite sur le réglage
    enregistré, la course ajoutait 250 $ à l'ancien plan."""
    pilote("demarrer")
    solde = _pas_perdu(pilote.sup).etat
    pilote("capital", "500")
    pilote("risque", "2/7")
    pilote("sessions", "4")
    c = pilote.sup._fabriquer()                    # le service redémarre
    c.rafraichir_le_solde()
    perdu = pilote.sup.courtier.mises_recues[0]
    assert c.etat.solde == pytest.approx(250 - perdu)
    assert c.etat.plan == solde.plan
    assert pilote.charger().capital == 500, "il attend toujours /demarrer"


def test_l_entree_change_dans_la_course_qui_tourne_et_y_reste(pilote):
    """Tout de suite, dans le même plan ; et encore après un redémarrage du
    service, une relance ou un nouveau plan."""
    pilote("demarrer")
    course = _pas_perdu(pilote.sup)
    assert not course.entree_englobante
    assert "C'est actif, dans le même plan" in pilote("entree", "englobante")
    assert course.entree_englobante and len(pilote.sup.courses) == 1
    pilote.sup._entree_englobante = None           # le service redémarre
    assert pilote.sup._fabriquer().entree_englobante
    time.sleep(1.1)
    pilote("demarrer", "nouveau maintenant")
    nouvelle = _campagne_en_route(pilote, pilote.charger().campagne)
    assert nouvelle.entree_englobante
    pilote("entree", "normale")
    assert not nouvelle.entree_englobante


def test_l_entree_choisie_pendant_une_relance_n_est_pas_perdue(monter):
    """La course se construit, avec l'ancien réglage déjà lu."""
    s = monter(demarrer=False)
    fabriquer = s._fabriquer

    def lente(alerter):
        course = fabriquer(alerter)
        s.regler_l_entree(True)
        return course
    s._fabriquer = lente
    s.demarrer()
    assert _attendre(lambda: s._course is not None)
    assert s._course.entree_englobante


def test_demarrer_maintenant_n_attend_pas_la_fin_de_la_session(pilote):
    """En mode strict, le pas suivant attend une englobante, parfois des
    heures : le nouveau plan attendait avec lui."""
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    pilote("capital", "500")
    time.sleep(1.1)
    assert "/demarrer_maintenant" in pilote("demarrer")
    nouvelle = pilote.charger()
    time.sleep(0.1)
    assert len(pilote.sup.courses) == 1, "la session d'abord"
    assert pilote("demarrer", "maintenant").startswith(
        "▶️ La course repart avec ce réglage dans un instant.")
    etat = _campagne_en_route(pilote, nouvelle.campagne).etat
    assert etat.solde == 500 and etat.session is None
    assert pilote.charger() == nouvelle
    time.sleep(0.2)
    assert len(pilote.sup.courses) == 2, "la consigne ne sert qu'une fois"
    assert len(pilote.sup.courtier.places) == 1, "le pas 2 n'est pas joué"
    assert any("Course relancée" in m and "sur le nouveau réglage" in m
               for m in pilote.sup.messages)


def test_demarrer_maintenant_attend_l_ordre_deja_parti(pilote):
    pilote.sup.courtier.retenir = True
    pilote("demarrer")
    assert pilote.sup.courtier.en_vol.wait(5)
    pilote("capital", "500")
    time.sleep(1.1)
    assert "Un ordre est déjà parti : la course repartira avec ce réglage " \
           "dès que son résultat sera noté." in pilote("demarrer", "maintenant")
    time.sleep(0.1)
    assert len(pilote.sup.courses) == 1
    # Un arrêt demandé entre-temps ne fait pas rejouer la session abandonnée.
    assert "Plus aucun ordre ne part." in pilote("arreter")
    pilote("demarrer", "maintenant")
    pilote.sup.courtier.echeance.set()
    _campagne_en_route(pilote, pilote.charger().campagne)
    assert len(pilote.sup.courtier.places) == 1
    assert _resultats(pilote.sup) == ["loose"]


def test_arreter_pendant_qu_un_nouveau_plan_attend(pilote):
    """« /demarrer reprend le même plan, au pas 2/2 » aurait fait croire que
    le nouveau plan était perdu."""
    pilote("demarrer")
    _pas_perdu(pilote.sup)
    pilote("capital", "500")
    time.sleep(1.1)
    pilote("demarrer")
    nouvelle = pilote.charger().campagne
    pilote("arreter")               # annulé, puis redemandé : il attend encore
    pilote("demarrer")
    pilote("arreter", "confirmer")
    assert _arretee(pilote.sup) == [
        "⏹ <b>Course arrêtée</b>. La collecte continue. /demarrer lance le "
        "nouveau plan."]
    assert pilote("demarrer") == (
        f"▶️ <b>Départ</b> du plan {nouvelle} : jour 1, 500.00 $. La course "
        f"démarre.")
    assert _campagne_en_route(pilote, nouvelle).etat.solde == 500
    # Le plan suivant s'arrête comme les autres.
    pilote("arreter", "confirmer")
    assert _arretee(pilote.sup)[-1].endswith("reprend le même plan." + NOUVEAU)


# --- Telegram -------------------------------------------------------------------

@pytest.mark.parametrize("texte, attendu", [
    ("/arreter", ("arreter", "")),
    ("/arreter confirmer", ("arreter", "confirmer")),
    ("/arreter_confirmer", ("arreter", "confirmer")),
    ("/Arrêter_confirmer@MonBot", ("arreter", "confirmer")),
    ("/demarrer_nouveau_confirmer", ("demarrer", "nouveau confirmer")),
    ("/demarrer_reprendre", ("demarrer", "reprendre")),
    ("/capital 250", ("capital", "250")),
    ("/entree_englobante", ("entree", "englobante")),
    ("/entree_normale", ("entree", "normale")),
    ("/arreterai", None), ("/reprendre", None)])
def test_un_seul_mot_suffit(texte, attendu):
    """Telegram ne rend cliquable qu'un mot : toucher « /demarrer reprendre »
    dans un message n'envoyait que /demarrer."""
    from test_telegram import FauxClient, _bot, _message, _traiter
    client, recus = FauxClient(), []
    bot = _bot(client)

    async def piloter(commande, argument):
        recus.append((commande, argument))
        return "fait"
    bot._piloter = piloter
    _traiter(bot, _message(texte))
    assert recus == ([attendu] if attendu else [])


def test_l_arret_en_un_mot_reste_reserve_a_l_admin(tmp_path):
    from maxprofit.hosting.telegram import RESERVE_ADMIN
    from test_telegram import CHAT, FauxClient, _annuaire, _bot, _message
    from test_telegram import _traiter
    client, recus = FauxClient(), []
    bot = _bot(client, annuaire=_annuaire(tmp_path, ((CHAT, "observateur"),)))

    async def piloter(commande, argument):
        recus.append(commande)
        return "fait"
    bot._piloter = piloter
    _traiter(bot, _message("/arreter_confirmer"))
    assert recus == [] and client.envoyes == [(CHAT, RESERVE_ADMIN)]


def test_aucun_message_ne_propose_une_commande_en_deux_mots():
    """Touchée, elle n'enverrait que son premier mot — /demarrer reprendre
    ouvrait ainsi un nouveau plan."""
    import re
    from pathlib import Path

    import maxprofit
    racine = Path(maxprofit.__file__).parent
    for fichier in ("hosting/course.py", "hosting/pilotage.py",
                    "hosting/service.py", "live/plan_demo.py"):
        code = (racine / fichier).read_text(encoding="utf-8")
        assert not re.search(
            r"/(arreter|demarrer) (confirmer|reprendre|nouveau)", code), fichier


# --- l'image de l'ordre ---------------------------------------------------------

@pytest.mark.parametrize("contexte, reglage, attendu", [
    ({"entree_englobante": 1.0}, "0",
     "\nentrée sur une englobante M1 (mode strict)"),
    ({"entree_englobante": 1.0}, "suivante",
     "\nentrée sur une englobante M1 (mode strict)"),
    ({}, "suivante", "\nconfirmation M1 : suivante"), ({}, "0", ""),
    ({"entree_englobante": 1.0}, "toujours",
     "\nentrée sur une englobante M1")])
def test_l_image_dit_par_quoi_l_ordre_est_entre(monter, contexte, reglage,
                                                attendu):
    c = _course_nue(monter)
    c.confirmation_m1 = reglage
    if reglage == "toujours":                   # /entree_englobante
        c.confirmation_m1, c.entree_englobante = "0", True
    envoyees = []
    c._envoyer_image = lambda png, legende: envoyees.append(legende)
    c._bougies_du_signal = [_b(i, 1.1, 1.1001) for i in range(30)]
    c._envoyer_le_graphique(
        Signal(pair="EURUSD_otc", direction=Direction.CALL,
               decided_at_ms=T0_MS, expiry_sec=900), "call", 1.0, 1, 2,
        contexte)
    (legende,) = envoyees
    assert attendu in legende
    assert ("mode strict" in legende) is ("mode strict" in attendu)
    assert ("englobante" in legende) is bool(contexte)
    assert ("confirmation M1" in legende) is (
        not contexte and reglage != "0")


# --- les ordres du recalage -----------------------------------------------------

def test_le_recalage_de_la_course_suit_l_arret(monter, monkeypatch):
    monkeypatch.setenv("RECALAGE_DEMO", "1")
    s = monter(demarrer=False)
    c = s._fabriquer()
    c.ordre_permis = s.ordre_permis         # ce que fait le superviseur
    assert c.recalage._permis()
    s._consigne = H.ARRETER
    assert not c.recalage._permis(), "il ne finit aucune session"


def test_un_arret_retient_aussi_les_ordres_du_recalage(tmp_path):
    """« Plus aucun ordre ne part » vaut pour ceux du lundi et du mardi ;
    l'issue des précédents continue d'être notée."""
    import copy

    from test_recalage_demo import LUNDI, FauxCourtier, _en_retard, _recalage
    courtier = FauxCourtier()
    rec, journal = _recalage(tmp_path, courtier, _en_retard())
    rec._permis = lambda: False
    rec.tour(LUNDI + 300)
    assert courtier.places == []
    rec._tentees.clear()
    rec._permis = lambda: True
    rec.tour(LUNDI + 600)
    assert len(courtier.places) == 1
    resolu = copy.copy(courtier.places[0])
    resolu.resultat, resolu.profit = "win", 0.92
    courtier.issues["r0"] = resolu
    rec._permis = lambda: False
    rec.tour(LUNDI + 4 * 3600 + 300)
    assert journal.en_vol() == [] and len(courtier.places) == 1
