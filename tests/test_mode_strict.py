"""Le mode strict (« après deux pertes avertis qu'on est passé en mode strict,
j'aimerais qu'on analyse ce mode dès son lancement dans le bot pour voir ses
faiblesses »), ses annonces, son analyse, et la lecture du marché. Il n'écarte
plus rien depuis le 28/12 : il attend une englobante (test_confirmation_m1)."""

from __future__ import annotations

import itertools
from types import SimpleNamespace

import pytest

from maxprofit.core.types import Candle, Direction, Signal
from maxprofit.execution.journal import Execution, JournalExecution
from maxprofit.live import mode_strict as M
from maxprofit.live import plan_demo as P
from maxprofit.live.mode_strict import SignalEcarte
from maxprofit.live.plan_demo import CoursePlanDemo
from maxprofit.strategies.zone_h1 import ZoneH1

from test_plan_demo import (PAIRES_TEST, T0_MS, CourtierFactice,
                            LecteurFactice, _plan)

T0 = T0_MS // 1000 // 60 * 60
#: Un signal que rien ne retient.
LIBRE = {"elan_30m": 0.0, "contact_rang": 2.0, "contact_precedent_min": 91.0,
         "marquage": 1.0, "marquage_heure": 1.0}


@pytest.fixture(autouse=True)
def allume(monkeypatch):
    monkeypatch.setenv("MODE_STRICT", "1")
    monkeypatch.setenv("CONFIRMATION_M1", "0")
    monkeypatch.setenv("PAS_MAX", "1")
    monkeypatch.setattr(P, "MODE_STRICT_DEPUIS_UTC", 0)
    monkeypatch.setattr(P, "DELAI_INDEPENDANCE_SEC", 0)


@pytest.fixture
def fabriquer(tmp_path):
    """Une course dont les résultats sont écrits d'avance, et ses messages."""
    numero = itertools.count()

    def faire(resultats=(), campagne=None, strategie=None):
        journal = JournalExecution(tmp_path / "exec.db",
                                   campagne=campagne or f"s-{next(numero)}")
        c = CoursePlanDemo(LecteurFactice(), CourtierFactice(list(resultats)),
                           journal, _plan(sessions=50), PAIRES_TEST,
                           *([strategie] if strategie else []))
        c.peut_ouvrir = lambda: None
        messages = []
        c._alerter = messages.append
        passages = itertools.count(1)

        def signal():
            n = next(passages)
            paire = PAIRES_TEST[n % len(PAIRES_TEST)]
            c._contexte_du_signal = dict(LIBRE)
            return Signal(pair=paire, direction=Direction.CALL,
                          decided_at_ms=T0_MS, expiry_sec=900, reason="s")
        c.chercher_un_signal = signal
        # Le broker scripté date tous ses ordres du même instant : ici, l'ordre
        # des résultats compte.
        placer, clics = c.courtier.placer, itertools.count(1)

        def dater(*args, **kwargs):
            ex = placer(*args, **kwargs)
            ex.clic_ts_ms = T0_MS + 1000 * next(clics)
            return ex
        c.courtier.placer = dater
        return c, messages
    return faire


def _pertes(c, n):
    """Le journal répond `n` pertes d'affilée."""
    c.journal.derniers_resultats = lambda k=10: [
        (100 - i, "loose") for i in range(n)][:k]


def _bougie(paire, ts, close=1.1):
    return Candle(pair=paire, tf_sec=60, ts_sec=ts, open=1.1,
                  high=max(1.1, close) + 0.001, low=min(1.1, close) - 0.001,
                  close=close, tick_count=10, complete=True)


def _retenu(paire="EURUSD_otc", ts=T0, achat=True, **ctx):
    s = Signal(pair=paire,
               direction=Direction.CALL if achat else Direction.PUT,
               decided_at_ms=T0_MS, expiry_sec=900, reason="t")
    return (s, {**LIBRE, **ctx}, ts + 60, [_bougie(paire, ts)])


# --- son déclenchement -------------------------------------------------------

def _doji(points, call=True):
    """Bougies sans corps : clôture aux points donnés, mèches de 2 points."""
    s = 1 if call else -1
    return [Candle(pair="EURUSD_otc", tf_sec=60, ts_sec=T0 + 60 * i,
                   open=1.1 + s * 1e-4 * x, high=1.1 + s * 1e-4 * x + 2e-4,
                   low=1.1 + s * 1e-4 * x - 2e-4, close=1.1 + s * 1e-4 * x,
                   tick_count=9, complete=True) for i, x in enumerate(points)]


#: Un creux d'une minute à 20 (bougie 40), un rebond à 44, puis une rechute.
VAGUE = ([50 - 0.75 * i for i in range(41)] + [20 + i for i in range(1, 25)]
         + [44 - 2 * i for i in range(1, 16)])


@pytest.mark.parametrize("call", [True, False])
def test_la_cassure_m1_casse_le_creux_d_une_minute_et_cloture_au_dela(call):
    """27/12 : « un creux nouveau sur timeframe 1 minute »."""
    from maxprofit.apprentissage.contexte import cassure_m1, contexte
    if not call:
        # en miroir : le sommet d'une minute, cassé par le haut
        assert cassure_m1(_doji(VAGUE, call=False), False) == 1.0
        return
    assert cassure_m1(_doji(VAGUE), True) == 1.0
    assert contexte(_doji(VAGUE), True)["cassure_m1"] == 1.0
    # Balayage : passée sous le creux, la dernière bougie clôture au-dessus.
    assert cassure_m1(_doji(VAGUE[:-1] + [25]), True) == 0.0
    # Pas de nouveau creux : la rechute s'arrête au-dessus.
    assert cassure_m1(_doji(VAGUE[:-6] + [30, 30, 30]), True) == 0.0
    # Trop peu de bougies, ou aucun creux confirmé : on ne dit rien.
    assert cassure_m1(_doji(VAGUE[-60:]), True) is None
    assert cassure_m1(_doji([50 - 0.5 * i for i in range(80)]), True) is None


def test_le_recul_depuis_l_extreme_des_4_heures_est_note():
    """27/12, en observation : loin de l'extrême 4 h, pertes franches ?"""
    from maxprofit.apprentissage.contexte import contexte
    serie = [30] * 150 + VAGUE          # finit au plus bas de 4 h : 14
    # Plus bas de 4 h : 12 (mèche de 2 points) ; amplitude : 4 points.
    assert contexte(_doji(serie), True)["recul_extreme_4h"] == 0.5
    # En vente : le plus haut de 4 h (52) est 38 points au-dessus.
    assert contexte(_doji(serie), False)["recul_extreme_4h"] == 9.5
    assert "recul_extreme_4h" not in contexte(_doji(VAGUE), True), \
        "moins de 200 bougies : pas mesuré"


def test_le_marche_coince_alterne_les_couleurs():
    """27/12, vidéos : vendeur, acheteur, vendeur, acheteur."""
    from maxprofit.apprentissage.contexte import marche_coince

    def b(i, c):
        return Candle(pair="EURUSD_otc", tf_sec=60, ts_sec=T0 + 60 * i,
                      open=1.1, high=1.1002, low=1.0998, close=c,
                      tick_count=9, complete=True)
    zigzag = [b(i, 1.1001 if i % 2 else 1.0999) for i in range(6)]
    assert marche_coince(zigzag) == 1.0
    assert marche_coince(zigzag[:-1] + [b(5, 1.0999)]) == 0.0, "deux rouges"
    assert marche_coince(zigzag[:-1] + [b(5, 1.1)]) == 0.0, "un doji"
    assert marche_coince(zigzag[:3] + [b(4, 1.0999)]) is None, \
        "une minute manque"
    assert marche_coince(zigzag[:3]) is None


def test_des_deux_pertes_il_marque_les_signaux_sans_en_ecarter(fabriquer):
    """28/12 : « il nous faut des trucs qui gagnent, pas qui bloquent presque
    tous les signaux »."""
    c, _ = fabriquer()
    signaux = lambda: [
        _retenu("EURUSD_otc", marque_contre_heure=1.0, elan_30m=-4.0),
        _retenu("AUDCAD_otc", contact_precedent_min=6.0, contact_rang=1.0),
        _retenu("USDCHF_otc", marque_niveau_evident=1.0, cassure_m1=1.0,
                marque_heure_evitee=1.0)]
    for pertes, palier in ((1, None), (2, 2.0), (5, 3.0)):
        _pertes(c, pertes)
        gardes = c._renforcer_apres_pertes(signaux())
        assert len(gardes) == 3
        assert {g[1].get("palier_strict") for g in gardes} == {palier}
        assert c._renfort_actif is (pertes >= 2)
    assert "mode strict après 5 pertes d'affilée" in c._ligne_renfort()
    assert c.etat.strict_ecartes == []
    # La lecture du marché, elle, refuse toujours à trois signes contraires.
    assert c._lire_le_marche(c._renforcer_apres_pertes(
        [_retenu("A", **QUATRE)])) == []


def test_une_base_muette_ne_leve_pas_le_mode_strict(fabriquer):
    c, messages = fabriquer()
    _pertes(c, 2)
    c._verifier_les_pertes(forcer=True)
    c._annoncer_le_mode_strict()
    assert len(messages) == 1

    def panne(n=10):
        raise OSError("base muette")
    c.journal.derniers_resultats = panne
    c._verifier_les_pertes(forcer=True)
    c._annoncer_le_mode_strict()
    assert c._pertes_vues == 2 and c._renfort_actif is True
    assert len(messages) == 1, "une panne n'est pas un gain"
    # Au démarrage, sans compte connu, elle n'annonce pas de fin non plus.
    relancee, messages = fabriquer()
    relancee.etat.strict_palier = 2
    relancee.journal.derniers_resultats = panne
    relancee._verifier_les_pertes(forcer=True)
    relancee._annoncer_le_mode_strict()
    assert messages == [] and relancee.etat.strict_palier == 2


# --- les annonces -----------------------------------------------------------

def test_le_mode_strict_s_annonce_et_finit(fabriquer):
    c, messages = fabriquer(["loose", "loose", "loose", "loose", "win",
                             "win"])
    annonces = lambda: [m for m in messages if "ode strict" in m]
    c.tour()
    assert annonces() == [], "une perte ne suffit pas"
    c.tour()
    assert len(annonces()) == 1
    assert annonces()[0].startswith(
        "🛡 <b>Mode strict</b> : 2 pertes d'affilée. Il n'entre que sur une "
        "englobante M1, jusqu'à 3 bougies après le signal. Il finit au "
        "prochain gain.")
    assert "/strict" in annonces()[0]
    c.tour(), c.tour()
    assert len(annonces()) == 1, "les pertes suivantes ne changent rien"
    c.tour()
    assert len(annonces()) == 2
    assert annonces()[1].startswith(
        "✅ <b>Fin du mode strict</b> : un gain après 0 min.")
    assert c.etat.strict_palier == 0
    c.tour()
    assert len(annonces()) == 2


def test_il_s_annonce_aussi_sans_ordre_joue(fabriquer):
    """Deux pertes connues au redémarrage, ou rattrapées chez le broker : le
    tour suivant le dit, même sans signal à jouer."""
    c, messages = fabriquer()
    _pertes(c, 2)
    c.chercher_un_signal = lambda: None
    assert c.tour() is False
    assert [m[:22] for m in messages] == ["🛡 <b>Mode strict</b> :"]
    assert c.etat.strict_depuis_ts > 0


@pytest.mark.parametrize("mode", ["0", "meme", "suivante", "3"])
@pytest.mark.parametrize("strategie, joue", [
    (None, True),
    (type("Balayage", (ZoneH1,), {"name": "prise_de_liquidite_v1"})(), False)])
def test_le_message_ne_promet_l_englobante_que_si_elle_joue(
        fabriquer, monkeypatch, mode, strategie, joue):
    """27/12 : réglée sur « 0 », la course entrait dès le signal, et le
    message annonçait quand même l'englobante à chaque mode strict. Depuis le
    28/12 (« Active l'entrée englobante en mode strict »), elle joue à tous
    les réglages — sauf sur une stratégie qui a déjà attendu son
    retournement."""
    monkeypatch.setenv("CONFIRMATION_M1", mode)
    c, messages = fabriquer(strategie=strategie)
    _pertes(c, 2)
    c.chercher_un_signal = lambda: None
    c.tour()
    assert ("englobante M1" in messages[0]) is joue
    assert ("englobante M1" in c._ligne_renfort()) is joue
    signal = _retenu()[0]
    sortie = c._confirmer_en_m1(signal.pair, signal, _doji(VAGUE[:-1] + [25]),
                                SimpleNamespace(now_ms=T0_MS))
    assert c._renfort_actif and (signal.pair in c._en_attente) is joue
    assert (sortie is signal) is not joue
    if joue:
        assert "En attente d'elle : 1 signal(aux)" in c._ligne_renfort()


def test_coupe_le_mode_strict_ne_s_annonce_pas(fabriquer, monkeypatch):
    c, messages = fabriquer(["loose", "loose", "loose"])
    c.tour(), c.tour()
    monkeypatch.setenv("MODE_STRICT", "0")
    c.tour()
    assert sum("ode strict" in m for m in messages) == 1
    assert c.etat.strict_palier == 0


def test_un_redemarrage_ne_le_reannonce_pas_et_garde_l_analyse(fabriquer,
                                                               tmp_path):
    from maxprofit.live.plan_demo import charger_etat, sauver_etat
    from maxprofit.store.db import open_read_write
    c, _ = fabriquer(["loose", "loose"], campagne="reprise")
    c.tour(), c.tour()
    c.etat.strict_ecartes = [SignalEcarte(
        T0, "EURUSD_otc", False, 1.1, T0 + 900, ("contact", "elan_30m"), 3)]
    base = open_read_write(tmp_path / "etat.db")
    sauver_etat(base, "reprise", c.etat, 0)
    etat, _ = charger_etat(base, "reprise", c.etat.plan)
    assert etat.strict_palier == 2
    assert etat.strict_depuis_ts == c.etat.strict_depuis_ts > 0
    assert etat.strict_ecartes == c.etat.strict_ecartes
    relancee, messages = fabriquer(["win"], campagne="reprise")
    relancee.etat = etat
    relancee._verifier_les_pertes(forcer=True)
    relancee._annoncer_le_mode_strict()
    assert messages == [], "déjà annoncé avant le redémarrage"
    base.close()


def test_un_etat_d_avant_ou_abime_se_relit():
    assert M.relire(None) == [] and M.relire({}) == []
    bon = SignalEcarte(T0, "A", True, 1.1, T0 + 900, ("contact",), 3, "win")
    assert M.relire({"ecartes": [bon.en_liste(), ["cassé"], None, [1, 2]]}) \
        == [bon]


# --- les signaux non joués --------------------------------------------------

def test_un_signal_ecarte_est_note_une_fois_par_paire_et_par_echeance(
        fabriquer):
    c, _ = fabriquer()
    c._pertes_vues = 3
    c._lire_le_marche([_retenu("A", T0, **QUATRE),
                       _retenu("B", T0, achat=False, **QUATRE)])
    # La même zone signale encore dix minutes plus tard, puis à l'échéance.
    c._lire_le_marche([_retenu("A", T0 + 600, **QUATRE)])
    c._lire_le_marche([_retenu("A", T0 + 900, **QUATRE)])
    assert [(r.paire, r.ts_sec, r.echeance) for r in c.etat.lecture_ecartes] \
        == [("A", T0 + 60, T0 + 960), ("B", T0 + 60, T0 + 960),
            ("A", T0 + 960, T0 + 1860)]
    premier, vente = c.etat.lecture_ecartes[:2]
    assert premier.achat and premier.entree == 1.1 and premier.pertes == 3
    assert len(premier.motifs) == 4 and not vente.achat
    # Ce qui part n'est pas noté.
    c._lire_le_marche([_retenu("C", T0)])
    assert len(c.etat.lecture_ecartes) == 3


def test_les_signaux_ecartes_restent_bornes(fabriquer, monkeypatch):
    c, _ = fabriquer()
    monkeypatch.setattr(P, "STRICT_ECARTES_MAX", 3)
    for k in range(5):
        c._lire_le_marche([_retenu("A", T0 + 900 * k, **QUATRE)])
    assert [r.ts_sec for r in c.etat.lecture_ecartes] == [
        T0 + 900 * k + 60 for k in (2, 3, 4)], "les plus récents"


@pytest.mark.parametrize("achat, sortie, issue", [
    (True, 1.1004, "win"), (True, 1.0996, "loose"), (True, 1.1, "draw"),
    (False, 1.0996, "win"), (False, 1.1004, "loose")])
def test_un_signal_ecarte_est_juge_a_son_echeance(fabriquer, monkeypatch,
                                                  achat, sortie, issue):
    c, _ = fabriquer()
    r = SignalEcarte(T0, "EURUSD_otc", achat, 1.1, T0 + 900, ("contact",), 3)
    c.etat.strict_ecartes = [r]
    # La minute qui FINIT à l'échéance, pas celle qui la suit.
    c.bougies_collectees = lambda paire, n: [
        _bougie(paire, T0 + 840, sortie), _bougie(paire, T0 + 900, 9.0)]
    monkeypatch.setattr(P.time, "time", lambda: T0 + 959)
    c._juger_les_signaux_ecartes()
    assert r.issue == "", "sa dernière bougie peut ne pas être close"
    monkeypatch.setattr(P.time, "time", lambda: T0 + 960)
    c._juger_les_signaux_ecartes()
    assert r.issue == issue


def test_sans_bougie_il_attend_puis_n_est_pas_juge(fabriquer, monkeypatch):
    c, _ = fabriquer()
    r = SignalEcarte(T0, "EURUSD_otc", True, 1.1, T0 + 900, ("contact",), 3)
    c.etat.strict_ecartes = [r]
    c.bougies_collectees = lambda paire, n: []
    monkeypatch.setattr(P.time, "time",
                        lambda: T0 + 900 + P.STRICT_ABANDON_SEC - 1)
    c._juger_les_signaux_ecartes()
    assert r.issue == ""
    monkeypatch.setattr(P.time, "time",
                        lambda: T0 + 900 + P.STRICT_ABANDON_SEC)
    c._juger_les_signaux_ecartes()
    assert r.issue == "inconnu"


def test_le_tour_juge_ce_qui_est_echu(fabriquer):
    c, _ = fabriquer(["win"])
    r = SignalEcarte(T0, "EURUSD_otc", True, 1.1, T0 + 900, ("contact",), 3)
    c.etat.strict_ecartes = [r]
    c.bougies_collectees = lambda paire, n: [_bougie(paire, T0 + 840, 1.2)]
    c.tour()
    assert r.issue == "win"


# --- l'analyse --------------------------------------------------------------

def _ordre(i, resultat, ts=None, **ctx):
    ts = T0 + 1800 * i if ts is None else ts
    return Execution(pair="EURUSD_otc", sens="call", mise=1.0,
                     signal_ts_ms=ts * 1000, prix_attendu=1.1,
                     payout_flux_pct=92.0, expiration_sec=900,
                     clic_ts_ms=ts * 1000, accepte=True, order_id=f"o{ts}",
                     resultat=resultat,
                     profit={"win": 0.92, "loose": -1.0}.get(resultat, 0.0),
                     brut={"contexte": {**LIBRE, **ctx}})


def _serie(texte, **ctx):
    """« PPG » : perdu, perdu, gagné ; « = » : à égalité."""
    issues = {"P": "loose", "G": "win", "=": "draw"}
    return [_ordre(i, issues[x], **ctx) for i, x in enumerate(texte)]


def test_un_passage_va_de_la_2e_perte_au_gain_suivant():
    ordres = _serie("GPP=PGPGPPG")
    premier, second = M.declenchements(ordres, 2, 0)
    assert premier.debut == T0 + 1800 * 2 + 900, "la 2e perte dénouée"
    assert [o.resultat for o in premier.ordres] == ["loose", "win"]
    assert premier.fin == T0 + 1800 * 5 + 900
    assert premier.pertes == 3 and premier.pertes_sous_lui == 1
    assert premier.attente == 1800 * 4 - (1800 * 2 + 900)
    assert second.pertes == 2 and second.pertes_sous_lui == 0


def test_un_passage_ouvert_est_en_cours_ou_coupe_par_une_relance():
    en_cours, = M.declenchements(_serie("PPP"), 2, 0)
    assert en_cours.fin is None and not en_cours.coupe
    assert len(en_cours.ordres) == 1 and en_cours.pertes == 3
    coupe, = M.declenchements(_serie("PP"), 2, 0, en_route=False)
    assert coupe.coupe and coupe.attente is None
    apres = T0 + 10 ** 6
    assert M.declenchements(_serie("PP"), 2, apres, en_route=False) == [], \
        "une campagne finie avant le mode strict n'en dit rien"


def test_seuls_les_ordres_d_apres_le_lancement_sont_sous_lui():
    ordres = _serie("PPPPG")
    depuis = T0 + 1800 * 3              # au clic du 4e ordre
    passage, = M.declenchements(ordres, 2, depuis)
    assert passage.debut == depuis
    assert [o.resultat for o in passage.ordres] == ["loose", "win"]
    assert [o.resultat for o in M.apres_des_pertes(ordres, 2, depuis)] == [
        "loose"], "le 3e ordre : la comparaison d'avant lui"
    assert M.declenchements(ordres, 2, T0 + 10 ** 6) == []


def _ecartes(motif, gagnes, perdus):
    return [SignalEcarte(T0, "A", True, 1.1, T0 + 900, (motif,), 3,
                         "win" if i < gagnes else "loose")
            for i in range(gagnes + perdus)]


def test_une_longue_attente_est_une_faiblesse():
    vite = M.Declenchement(T0, [_ordre(0, "win", ts=T0 + 600)], T0 + 1500)
    tard = M.Declenchement(T0, [_ordre(0, "win", ts=T0 + 3 * 3600)], T0 + 1)
    en_cours, coupe = M.Declenchement(T0), M.Declenchement(T0, coupe=True)
    dites = M.faiblesses
    attendu = [(True, "l'attente du premier ordre a dépassé 3 h dans 1 "
                      "passage(s) sur 2")]
    assert dites([vite, tard, coupe], T0) == attendu
    assert dites([vite, en_cours], T0 + 3 * 3600 - 1) == []
    assert dites([vite, en_cours], T0 + 3 * 3600) == attendu


def test_un_premier_ordre_qui_perd_est_une_faiblesse():
    def passages(gagnes, perdus):
        return [M.Declenchement(T0, [_ordre(0, r, ts=T0 + 60)])
                for r in ["win"] * gagnes + ["loose"] * perdus]
    dites = lambda p: M.faiblesses(p, T0)
    assert dites(passages(5, 5)) == [
        (False, "son premier ordre perd au moins une fois sur deux (5 sur "
                "10) : la série continue malgré lui")]
    assert dites(passages(1, 9))[0][0] is True
    assert dites(passages(6, 4)) == [] and dites(passages(4, 5)) == []


def test_strict_analyse_le_mode_depuis_son_lancement(fabriquer, tmp_path):
    from maxprofit.live.plan_demo import sauver_etat, strict
    from maxprofit.store.db import open_read_write
    assert strict(None) == "Course indisponible."
    base = tmp_path / "exec.db"
    # Avant une relance : un passage coupé, et un signal écarté.
    avant, _ = fabriquer(campagne="avant")
    for o in _serie("GPP"):
        avant.journal.ecrire(o)
    avant.etat.strict_ecartes = _ecartes("contre_heure", 1, 0)
    conn = open_read_write(base)
    sauver_etat(conn, "avant", avant.etat, 0)
    conn.close()
    # La campagne en cours : un passage fini au 2e ordre, un signal libre.
    c, _ = fabriquer(campagne="en-cours")
    c.campagnes_precedentes = ("avant", "en-cours")
    for o in (*_serie("PP"), _ordre(2, "loose", palier_strict=2.0),
              _ordre(3, "win", palier_strict=3.0, entree_englobante=1.0),
              _ordre(4, "win", contact_precedent_min=6.0),
              _ordre(5, "loose", renfort=1.0)):
        c.journal.ecrire(o)
    c.etat.strict_ecartes = [*_ecartes("contact_vu", 1, 2),
                             *_ecartes("elan_30m", 0, 1)]
    c.etat.strict_ecartes[0].motifs = ("contact_vu", "elan_30m")
    c._verifier_les_pertes(forcer=True)
    texte = strict(c, ouvrir=lambda: open_read_write(base))
    assert "🛡 <b>Mode strict</b> — pas en vigueur (1 perte(s)" in texte
    assert ("Il commence après 2 pertes d'affilée et finit au premier gain.\n"
            "Il n'entre que sur une englobante M1, jusqu'à 3 bougies après le "
            "signal.\n") in texte
    assert "<b>Ses passages</b> depuis le 01/01 : 2" in texte
    assert "1 après 1 perte de plus · 1 coupé(s) par un nouveau plan" in texte
    assert "• Attente du 1er ordre : 15 min d'habitude, 15 min au plus" \
        in texte
    assert "• Plus longue série : 3 pertes d'affilée" in texte
    assert "• Gagnés : 1/2, <b>50%</b>" in texte
    assert ("• après 2 pertes : 0/1 gagnés\n• après 3 pertes ou plus : 1/1 "
            "gagnés\n• entrés sur une englobante : 1/1 gagnés\n") in texte
    assert "5 signal(aux) écarté(s) : 3 auraient perdu, 2 auraient gagné" \
        in texte
    assert "• Bilan de ne pas les avoir joués : +1.2 fois la mise" in texte
    assert ("• Zone déjà touchée (90 min) : 1/3 auraient gagné (33%)\n"
            "• Élan 30 min contre le trade : 1/2 auraient gagné (50%)\n"
            "• Contre l'heure en cours : 1/1 auraient gagné (100%)") in texte
    assert "Trop tôt pour le juger : 2 ordres pris sous lui, il en faut " \
        "20." in texte


def test_l_analyse_separe_le_prouve_du_reste():
    texte = lambda serie, r=(): M.texte_de_l_analyse(
        [_serie(serie)], r, maintenant=T0, depuis=0, seuil=2, etat="e",
        libelles={})
    perd = "son premier ordre perd au moins une fois sur deux"
    assert "À surveiller (pas encore prouvé) : " + perd in texte(
        "PPG" * 5 + "PPPG" * 5)
    assert "\n⚠ " + perd in texte("PPPG" * 10)
    assert "Trop tôt pour le juger : 10 ordres" in texte("PPG" * 10)
    assert texte("PPG" * 20).endswith(
        "<b>Ses faiblesses</b>\nAucune mesurée pour l'instant.")
    assert "ancien tri" not in texte("PPG")
    assert "ancien tri" in texte("PPG", _ecartes("contact", 1, 2))


def test_strict_dit_quand_il_est_en_vigueur_ou_coupe(fabriquer, tmp_path,
                                                     monkeypatch):
    from maxprofit.live.plan_demo import strict, texte_du_plan
    from maxprofit.store.db import open_read_write
    ouvrir = lambda: open_read_write(tmp_path / "exec.db")
    c, _ = fabriquer(["loose", "loose", "loose"])
    c.tour(), c.tour(), c.tour()
    c.etat.strict_depuis_ts -= 3 * 3600 + 600
    assert "— EN VIGUEUR depuis 3 h 10, 3 pertes d'affilée" in strict(
        c, ouvrir=ouvrir)
    plan = texte_du_plan(c)
    assert ("Mode strict après 2 pertes d'affilée. Il n'entre que sur une "
            "englobante M1 — EN") in plan
    assert "— EN VIGUEUR (3 pertes d'affilée) (/strict l'analyse)" in plan
    monkeypatch.setenv("MODE_STRICT", "0")
    assert "— coupé (MODE_STRICT=0 sur Render)" in strict(c, ouvrir=ouvrir)


def test_la_commande_strict_repond():
    from maxprofit.hosting.telegram import COMMANDES

    from test_telegram import FauxClient, _bot, _message, _traiter
    assert "strict" in [nom for nom, _ in COMMANDES]
    client = FauxClient()
    bot = _bot(client)
    _traiter(bot, _message("/strict"))
    assert "indisponible" in client.envoyes[-1][1]

    async def analyse():
        return "🛡 l'analyse"
    bot._strict = analyse
    _traiter(bot, _message("/strict"))
    assert client.envoyes[-1][1] == "🛡 l'analyse"


# --- la lecture du marché, à tout moment ------------------------------------

#: 27/12, l'image USDCAD : support à 70 (minute 30), sommet à 90, support cassé
#: jusqu'à 60, retesté à 69, rejeté par une englobante, puis la chute reprend.
CHUTE = ([100 - i for i in range(31)] + [70 + 2 * i for i in range(1, 11)]
         + [90 - 2 * i for i in range(1, 16)]
         + [60 + 1.8 * i for i in range(1, 6)] + [64]
         + [64 - 1.5 * i for i in range(1, 15)])
QUATRE = {"tendance_contraire": 1.0, "niveau_casse_rejete": 1.0,
          "elan_30m": -4.0, "mouvement_heure": -4.0}


def _corps(points, call=True):
    """Bougies à corps (chaque ouverture est la clôture d'avant), mèche d'un
    point du côté où elle va ; une heure ronde tombe à la 46e minute. En miroir pour une vente."""
    s, debut = 1 if call else -1, T0 // 3600 * 3600 - 46 * 60
    prix = [1.1 + s * 1e-4 * x for x in points]
    return [Candle(pair="EURUSD_otc", tf_sec=60, ts_sec=debut + 60 * i,
                   open=o, high=max(o, c) + (1e-4 if c > o else 5e-5),
                   low=min(o, c) - (1e-4 if c < o else 5e-5),
                   close=c, tick_count=9, complete=True)
            for i, (o, c) in enumerate(zip([prix[0], *prix], prix))]


@pytest.mark.parametrize("call", [True, False])
def test_la_lecture_voit_le_support_casse_reteste_et_rejete(call):
    from maxprofit.apprentissage.contexte import contexte, lecture_du_marche
    chute = _corps(CHUTE, call)
    assert lecture_du_marche(chute, call) == (True, True)
    assert lecture_du_marche(chute, not call) == (False, False), \
        "suivre la chute : rien contre"
    ctx = {**contexte(chute, call), "tendance_contraire": 1.0,
           "niveau_casse_rejete": 1.0}
    assert len(P.signes_contraires(ctx)) == 5
    # Au retest, le prix repasse au-dessus du support : il tient.
    repris = CHUTE[:56] + [60 + 3 * i for i in range(1, 8)] + CHUTE[-13:]
    assert lecture_du_marche(_corps(repris, call), call)[1] is False
    # Même nouveau creux, mais le dernier sommet dépasse le précédent (78) :
    # pas de tendance contraire. En dessous : tendance contraire.
    for pas, contre in ((4, False), (2, True)):
        sommet = 54 + 9 * pas
        points = ([80 - i for i in range(21)] + [60 + 3 * i for i in range(1, 7)]
                  + [78 - 3 * i for i in range(1, 9)]
                  + [54 + pas * i for i in range(1, 10)]
                  + [sommet - 3 * i for i in range(1, 16)])
        assert lecture_du_marche(_corps(points, call), call)[0] is contre
    assert lecture_du_marche(chute[:8], call) == (False, False)


def test_sans_aucune_perte_la_lecture_refuse_a_trois_signes(fabriquer):
    """27/12 : « même si le mode strict n'est pas actif, ça ne veut pas dire
    qu'on doit prendre n'importe quel trade »."""
    c, _ = fabriquer()
    trois = {k: v for k, v in QUATRE.items() if k != "mouvement_heure"}
    deux = {k: v for k, v in trois.items() if k != "elan_30m"}
    joue = _retenu("B", **deux)
    assert c._lire_le_marche([_retenu("A", **trois), joue]) == [joue]
    [note] = c.etat.lecture_ecartes
    assert note.paire == "A" and note.pertes == 0
    assert note.motifs == ("tendance contraire",
                           "niveau cassé puis rejeté",
                           "élan 30 min contraire")
    assert "lecture du marché : 1 signal(aux) refusé(s)" in \
        P.texte_activite(c.etat.activite_depuis(1), 1)
    assert "dès 3 signes contraires sur 5 — 1 signal(aux) écarté(s)" in \
        P.texte_du_plan(c)
    assert "🧠 2 signe(s) contraire(s) sur 5 : tendance contraire" in \
        P.texte_du_contexte(joue[1], joue[0])


def test_les_refus_de_la_lecture_sont_juges_et_survivent(fabriquer, tmp_path,
                                                         monkeypatch):
    from maxprofit.live.plan_demo import charger_etat, sauver_etat
    from maxprofit.store.db import open_read_write
    c, _ = fabriquer(campagne="lecture")
    c._lire_le_marche([_retenu("EURUSD_otc", **QUATRE)])
    [note] = c.etat.lecture_ecartes
    c.paires_collectees = ("EURUSD_otc",)
    monkeypatch.setattr(c, "bougies_collectees", lambda p, n: [
        _bougie(p, note.echeance - 60, close=1.05)])
    c._juger_les_signaux_ecartes()
    assert note.issue == "loose", "un achat, et le prix a baissé"
    base = open_read_write(tmp_path / "etat.db")
    sauver_etat(base, "lecture", c.etat, 0)
    etat, _ = charger_etat(base, "lecture", c.etat.plan)
    base.close()
    assert etat.lecture_ecartes == [note] and etat.strict_ecartes == []


# --- /entree_englobante : le mode strict n'a plus rien à ajouter --------------

def test_l_englobante_pour_tous_les_ordres_remplace_le_mode_strict(
        fabriquer, tmp_path):
    from maxprofit.live.plan_demo import strict, texte_du_plan
    from maxprofit.store.db import open_read_write
    c, messages = fabriquer(["loose"] * 3)
    c.entree_englobante = True
    c.tour(), c.tour()
    assert c._renfort_actif and not any("ode strict" in m for m in messages)
    assert "entrée seulement sur une englobante M1 : 0 signal(aux) en " \
        "attendent une" in c._ligne_renfort()
    plan = texte_du_plan(c)
    assert "🕯 Entrée seulement sur une englobante M1" in plan
    assert "Mode strict" not in plan
    assert "— sans objet : tous les ordres attendent déjà" in strict(
        c, ouvrir=lambda: open_read_write(tmp_path / "exec.db"))
    # De retour à l'entrée normale, avec deux pertes : il s'annonce.
    c.entree_englobante = False
    c.chercher_un_signal = lambda: None
    c.tour()
    assert sum("🛡 <b>Mode strict</b>" in m for m in messages) == 1


def test_l_englobante_choisie_pendant_le_mode_strict_ne_l_annonce_pas_fini(
        fabriquer):
    c, messages = fabriquer(["loose"] * 2)
    c.tour(), c.tour()
    c.entree_englobante = True
    c.chercher_un_signal = lambda: None
    c.tour()
    assert c.etat.strict_palier == 0
    assert not any("Fin du mode strict" in m for m in messages)


@pytest.mark.parametrize("toujours, heures, alerte", [
    (False, 4, True), (True, 4, False), (True, 13, True)])
def test_le_silence_ordinaire_depend_de_l_entree(fabriquer, toujours, heures,
                                                 alerte):
    """2 ou 3 ordres par jour : trois heures sans ordre ne sont plus une
    anomalie."""
    c, messages = fabriquer()
    c.entree_englobante = toujours
    c.etat.demarre_ts = int(P.time.time()) - heures * 3600
    c._signaler_un_silence()
    assert any("Aucun ordre depuis" in m for m in messages) is alerte
    assert any("/entree_normale" in m for m in messages) is (
        alerte and toujours)


def test_le_bilan_compare_les_deux_entrees():
    from test_plan_demo import _ordre_du_journal
    t = 2_000_000_000
    ordres = lambda n, gagnes, debut, sur: [
        _ordre_du_journal("EURUSD_otc", "win" if i < gagnes else "loose",
                          debut + i) for i in range(n)] if not sur else [
        _marquer(_ordre_du_journal("EURUSD_otc",
                                   "win" if i < gagnes else "loose",
                                   debut + i)) for i in range(n)]

    def _marquer(e):
        e.brut = {"contexte": {"entree_englobante": 1.0}}
        return e
    avant = ordres(5, 5, t - 9000, False)
    texte = P.texte_du_bilan(avant + ordres(10, 6, t - 5000, True)
                             + ordres(4, 1, t - 1000, False), t)
    bloc = texte[texte.index("<b>Par entrée</b>"):]
    assert "sur une englobante M1 : 6/10 gagnés, <b>60%</b>" in bloc
    assert "entrée normale : 1/4 gagnés" in bloc, "pas les ordres d'avant"
    assert "→ englobante : trop peu d'ordres pour conclure" in bloc
    assert "Par entrée" not in P.texte_du_bilan(avant, t)
    juge = lambda n, g: P.texte_du_bilan(ordres(n, g, t - 5000, True), t)
    assert "→ englobante : gagnante, prouvée" in juge(100, 70)
    assert "prouvée à 95 % : /entree_normale" in juge(100, 35)
