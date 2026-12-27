"""Les contacts comme l'œil les voit (27/12 : « Le bot dit éliminer les contacts
multiples en mode strict 2 mais prend encore ce genre de trade »), le niveau à
atteindre (« ne trace pas un niveau mais deux ») et /series (« Dans les séries
de pertes regarde ce qui nous fait perdre »)."""

from __future__ import annotations

import random
import struct
import zlib

import pytest

from maxprofit.apprentissage import suspects as S
from maxprofit.apprentissage.contacts import (
    AncienNiveau, ancien_niveau, contacts, creation_de_la_zone,
    mesures_des_contacts, niveau_a_atteindre, sommets)
from maxprofit.apprentissage.contexte import contexte
from maxprofit.core.types import Candle, Direction, Signal
from maxprofit.execution.journal import Execution
from maxprofit.live import graphique as G
from maxprofit.live import plan_demo as P
from maxprofit.live import series as R

T0 = 1_798_300_020
#: Le niveau de la zone, et un point : les chemins se lisent en points.
N, PT = 1.1000, 0.0001
#: Chaque bougie fait 5 points de corps et 2 de chaque mèche.
AMPLITUDE = 9 * PT


def _bougies(clotures, call=True, meches=None):
    """Des bougies M1 qui clôturent aux points donnés, au-dessus du niveau
    pour un achat, en dessous (en miroir) pour une vente."""
    sens, sortie, avant = (1 if call else -1), [], clotures[0] + 5
    for i, c in enumerate(clotures):
        haut, bas = max(avant, c) + 2, min(avant, c) - 2
        bas = (meches or {}).get(i, bas)
        prix = [round(N + sens * PT * x, 6) for x in (avant, haut, bas, c)]
        sortie.append(Candle(
            pair="EURUSD_otc", tf_sec=60, ts_sec=T0 + 60 * i, open=prix[0],
            high=max(prix[1:3]), low=min(prix[1:3]), close=prix[3],
            tick_count=9, complete=True))
        avant = c
    return sortie


#: Une chute de 100 points jusqu'au creux qui crée la zone (bougie 80)…
CHUTE = [100 + 5 * (i % 2) for i in range(60)] + [
    100 - 5 * i for i in range(21)]
CREUX = len(CHUTE) - 1
#: … puis un rebond de 40 points et un retour sur la zone.
MONTE, DESCEND = [5 * i for i in range(1, 9)], [5 * i for i in range(7, 0, -1)]


def _rangs(clotures, call=True, meches=None):
    b = _bougies(clotures, call, meches)
    return [(c.debut - CREUX, c.fin - CREUX)
            for c in contacts(b, call, N, AMPLITUDE)]


# --- compter les contacts ---------------------------------------------------

@pytest.mark.parametrize("call", [True, False])
def test_le_creux_qui_cree_la_zone_est_le_premier_contact(call):
    chemin = CHUTE + MONTE + DESCEND + [1]
    b = _bougies(chemin, call)
    assert creation_de_la_zone(b, call, N, AMPLITUDE) == CREUX
    premier, retour = _rangs(chemin, call)
    # La bougie qui suit le creux le touche encore : le même contact.
    assert premier == (0, 1) and retour == (16, 16)


def test_deux_minutes_sur_la_zone_font_un_seul_contact():
    assert len(_rangs(CHUTE + MONTE + DESCEND + [1, 3, 1, 2])) == 2


def test_une_meche_qui_touche_la_zone_compte():
    """Le corps reste à 20 points, la mèche descend à 2 : l'œil la voit, le
    compteur de la stratégie non."""
    chemin = CHUTE + MONTE + [35, 30, 25, 20, 25, 30, 35, 40] + DESCEND + [1]
    meche = {CREUX + 12: 2}
    assert len(_rangs(chemin)) == 2
    assert [d for d, _ in _rangs(chemin, meches=meche)] == [0, 12, 24]


def test_un_retour_dans_les_douze_minutes_compte():
    """Avant la confirmation de la zone : le trou du compteur d'avant."""
    chemin = CHUTE + [5, 10, 15, 20, 15, 10, 5, 1, 5, 10, 15, 20, 25, 20, 15,
                      10, 5, 1]
    assert len(_rangs(chemin)) == 3


def test_un_petit_rebond_ne_separe_pas_deux_contacts():
    assert len(_rangs(CHUTE + [5, 10] * 7 + [5, 1])) == 1, "12 points au plus"
    assert len(_rangs(CHUTE + [5, 10, 15] + [10, 15] * 6 + [10, 5, 1])) == 2


def test_entrer_dans_la_bande_jaune_de_l_image_est_un_contact():
    """La stratégie tolère 0,02 % du prix (2,2 points ici) sur le corps, et
    l'image dessine cette bande. Sur une paire calme, c'est plus qu'un quart
    d'amplitude : sa bougie touche la zone même si la mèche s'arrête avant."""
    calme, retour = 3 * PT, CREUX + 16
    dedans = _bougies(CHUTE + MONTE + DESCEND + [2, 7, 12, 17, 22],
                      meches={retour: 1.5, retour + 1: 1.8})
    for apres in range(1, 6):
        liste = contacts(dedans[:retour + apres], True, N, calme)
        assert [c.debut - CREUX for c in liste] == [0, 16], apres
    # Hors de la bande, à plus d'un quart d'amplitude : rien.
    dehors = _bougies(CHUTE + MONTE + DESCEND + [3, 8, 13],
                      meches={retour: 2.4, retour + 1: 2.6})
    assert len(contacts(dehors, True, N, calme)) == 1


def test_chaque_signal_de_la_strategie_a_ses_contacts():
    """La vraie stratégie sur une marche au hasard : la création de la zone est
    toujours retrouvée, et le dernier contact est bien celui du signal, à sa
    bougie comme à l'entrée confirmée, une à trois minutes plus tard."""
    from maxprofit.apprentissage.contexte import FENETRE
    from maxprofit.apprentissage.historique import exemples_historiques
    from maxprofit.strategies.zone_h1 import ZoneH1
    rng, p, bougies = random.Random(5), 1.1, []
    for i in range(3000):
        chemin = []
        for _ in range(12):
            p += rng.gauss(0, 0.00008) - (p - 1.1) * 1e-5
            chemin.append(round(p, 6))
        bougies.append(Candle(
            pair="EURUSD_otc", tf_sec=60, ts_sec=T0 + 60 * i, open=chemin[0],
            high=max(chemin), low=min(chemin), close=chemin[-1],
            tick_count=12, complete=True))
    signaux = exemples_historiques({"EURUSD_otc": bougies}, ZoneH1(),
                                   echeance_sec=900)
    assert len(signaux) >= 10, "assez de signaux pour que ce soit un test"
    confirmes = 0
    for e in signaux:
        i = (e.ts_sec - 60 - T0) // 60
        call, niveau = bool(e.contexte["sens_call"]), e.contexte["niveau"]
        assert e.contexte["contact_rang"] >= 1
        for retard in range(4):
            vue = bougies[max(0, i + retard + 1 - FENETRE):i + retard + 1]
            amplitude = sum(b.high - b.low for b in vue[-60:]) / 60
            dernier = contacts(vue, call, niveau, amplitude)[-1]
            assert dernier.fin >= len(vue) - 1 - retard
        # Le rejeu juge l'entrée confirmée : les contacts y sont remesurés.
        k = int(e.contexte.get("attente_confirmation", 0))
        if k:
            confirmes += 1
            vue = bougies[max(0, i + k + 1 - FENETRE):i + k + 1]
            attendu = contexte(vue, call, {"niveau": niveau})
            for cle in ("contact_rang", "contact_precedent_min",
                        "contact_plus_profond", "rebond_sur_chute",
                        "hauteur_zones", "reste_a_atteindre"):
                assert e.contexte.get(f"e_{cle}") == attendu.get(cle), cle
    assert confirmes >= 3


def test_sans_la_creation_dans_la_fenetre_rien_n_est_compte():
    b = _bougies(CHUTE + MONTE + DESCEND + [1])
    assert contacts(b, True, N + 3 * PT, AMPLITUDE) == []
    assert mesures_des_contacts(b, True, N + 3 * PT, AMPLITUDE) == {}
    # Un creux dépassé depuis par un corps n'a pas créé la zone.
    plus_bas = _bougies(CHUTE + [5, 3, -2, 5] + MONTE + DESCEND + [1])
    assert creation_de_la_zone(plus_bas, True, N, AMPLITUDE) is None


# --- ce que vaut le contact du signal ---------------------------------------

@pytest.mark.parametrize("call", [True, False])
def test_le_contact_du_signal_se_mesure_au_precedent(call):
    chemin = CHUTE + MONTE + DESCEND + [1]
    b = _bougies(chemin, call, meches={CREUX: -4, CREUX + 16: -13})
    m = mesures_des_contacts(b, call, N, AMPLITUDE)
    assert m["contact_rang"] == 2
    assert m["contact_precedent_min"] == 15, "de la bougie 1 à la bougie 16"
    assert m["contact_plus_profond"] == pytest.approx(9 * PT / AMPLITUDE)
    # Le rebond va à 42 points, la chute partait de 107.
    assert m["rebond_sur_chute"] == pytest.approx(42 / 107, abs=1e-6)
    assert m["hauteur_zones"] == pytest.approx(40 * PT / AMPLITUDE)
    assert m["reste_a_atteindre"] == pytest.approx(39 * PT / AMPLITUDE)


def test_les_contacts_entrent_dans_le_contexte_de_chaque_signal():
    b = _bougies(CHUTE + MONTE + DESCEND + [1])
    ctx = contexte(b, True, {"niveau": N})
    assert ctx["contact_rang"] == 2 and ctx["contact_precedent_min"] == 15
    assert ctx["reste_a_atteindre"] > 0
    assert "contact_rang" not in contexte(b, True)


@pytest.mark.parametrize("call", [True, False])
def test_le_niveau_a_atteindre_est_le_dernier_sommet(call):
    sens = 1 if call else -1
    b = _bougies(CHUTE + MONTE + DESCEND + [1], call)
    liste = contacts(b, call, N, AMPLITUDE)
    assert niveau_a_atteindre(b, call, liste, AMPLITUDE) == pytest.approx(
        N + sens * 40 * PT)


def test_un_petit_rebond_entre_deux_contacts_donne_quand_meme_le_niveau():
    """AUDCHF du 27/12 : le contact précédent s'est fait par la mèche, les
    corps n'ont presque pas rebondi. Le niveau reste le sommet entre les deux."""
    chemin = CHUTE + MONTE + [35, 30, 25, 20, 15, 11, 14, 17, 20, 15, 10, 5, 1]
    meche = CREUX + 14
    b = _bougies(chemin, meches={meche: 1})
    liste = contacts(b, True, N, AMPLITUDE)
    assert [c.debut - CREUX for c in liste] == [0, 14, 21]
    assert niveau_a_atteindre(b, True, liste, AMPLITUDE) == pytest.approx(
        N + 20 * PT)


def test_la_chute_se_lit_sur_les_45_bougies_d_avant():
    """Un plus haut d'il y a deux heures ne dit rien de la chute qui a mené au
    contact précédent."""
    b = _bougies([300 - 5 * i for i in range(40)] + CHUTE + MONTE + DESCEND
                 + [1])
    m = mesures_des_contacts(b, True, N, AMPLITUDE)
    assert m["rebond_sur_chute"] == pytest.approx(42 / 107, abs=1e-6)


def test_un_sommet_trop_proche_laisse_la_place_au_suivant():
    """Rebond de 15 points, entrée à 9 : le prix y est presque déjà."""
    b = _bougies(CHUTE + [5, 10, 15] + [10, 15] * 6 + [5, 1, 9])
    liste = contacts(b, True, N, AMPLITUDE)
    assert len(liste) == 2 and b[-1].close == pytest.approx(N + 9 * PT)
    # Le sommet d'avant la chute n'a que des oscillations de 5 points devant
    # lui : aucun mouvement visible ne le précède, il n'est pas inventé.
    assert niveau_a_atteindre(b, True, liste, AMPLITUDE) is None
    montee = _bougies([20 + 5 * i for i in range(18)] + CHUTE
                      + [5, 10, 15] + [10, 15] * 6 + [5, 1, 9])
    liste = contacts(montee, True, N, AMPLITUDE)
    assert niveau_a_atteindre(montee, True, liste, AMPLITUDE) == pytest.approx(
        N + 105 * PT)
    assert niveau_a_atteindre(montee, True, [], AMPLITUDE) is None


def test_le_niveau_a_atteindre_n_est_pas_le_plus_haut_depuis_des_heures():
    """Le contact précédent est loin, le prix redescend par paliers : le
    niveau est le sommet du dernier palier, pas le plus haut de la journée."""
    paliers = ([5 * i for i in range(1, 31)]             # monte à 150
               + [150 - 5 * i for i in range(1, 21)]     # tombe à 50
               + [55, 60, 65, 70]                        # rebondit à 70
               + [70 - 5 * i for i in range(1, 14)] + [1])
    b = _bougies(CHUTE + paliers)
    liste = contacts(b, True, N, AMPLITUDE)
    assert len(liste) == 2
    assert niveau_a_atteindre(b, True, liste, AMPLITUDE) == pytest.approx(
        N + 70 * PT)


# --- la résistance d'avant --------------------------------------------------

def _jambes(*points):
    """Un chemin de 5 points par bougie, qui tourne aux points donnés."""
    chemin = [points[0]]
    for but in points[1:]:
        pas = 5 if but > chemin[-1] else -5
        chemin += [*range(chemin[-1] + pas, but, pas), but]
    return chemin


@pytest.mark.parametrize("call", [True, False])
def test_un_sommet_existe_quand_le_prix_en_est_reparti(call):
    """Deux amplitudes font 18 points : un recul de 15 ne fait pas un grand
    sommet, un recul de 20 si. Le suivant demande d'abord une remontée."""
    chemin = _jambes(0, 40, 25, 60, 40, 55, 20, 40, 25)
    b = _bougies(chemin, call)
    sens = 1 if call else -1
    lus = lambda seuil: [(chemin[k], round((prix - N) * sens / PT))
                         for k, prix in sommets(b, call, AMPLITUDE, seuil)]
    assert lus(2.0) == [(60, 60)], "de 40 à 55, puis de 40 à 25 : trop court"
    assert lus(1.25) == [(40, 40), (60, 60), (55, 55), (40, 40)]
    assert sommets([], call, AMPLITUDE, 2.0) == []


def test_une_bougie_se_lit_de_l_ouverture_a_la_cloture():
    """Une grande bougie verte part du bas : sa clôture n'est pas un sommet
    d'où le prix serait déjà reparti."""
    b = _bougies([0, 40, 45, 50, 25], call=True)
    assert b[1].close - b[1].open > 2 * AMPLITUDE
    assert [k for k, _ in sommets(b, True, AMPLITUDE, 2.0)] == [3]


@pytest.mark.parametrize("call", [True, False])
def test_l_ancienne_resistance_est_le_dernier_grand_sommet_au_dela(call):
    """105 il y a longtemps, 103 puis 80 plus près : 80 est le premier grand
    niveau que le prix trouve après le nouveau (40)."""
    sens = 1 if call else -1
    b = _bougies(_jambes(0, 105, 60, 103, 53, 80, 0, 40, 0), call)
    a = ancien_niveau(b, call, N + sens * 40 * PT, AMPLITUDE)
    assert a.prix == pytest.approx(N + sens * 80 * PT) and a.fois == 1
    # De 80 à 0, de 0 à 40, de 40 à 0 : 16, 8 et 8 bougies. La première de
    # la descente ouvre encore à 80.
    assert a.minutes == 31
    # Le nouveau niveau à 75 : 80 n'est qu'à 0,6 amplitude, c'est le même.
    a = ancien_niveau(b, call, N + sens * 75 * PT, AMPLITUDE)
    assert a.prix == pytest.approx(N + sens * 103 * PT)
    assert a.fois == 2, "105 et 103 : le même niveau, à une demi-amplitude"
    assert ancien_niveau(b, call, N + sens * 98 * PT, AMPLITUDE) is None


def test_un_petit_rebond_dans_la_chute_n_est_pas_une_ancienne_resistance():
    b = _bougies(_jambes(0, 105, 50, 65, 0, 40, 0))
    a = ancien_niveau(b, True, N + 40 * PT, AMPLITUDE)
    assert a.prix == pytest.approx(N + 105 * PT), "65 : 15 points seulement"


def test_l_ancienne_resistance_vaut_hors_de_l_image():
    """Le prix n'y est plus venu depuis deux heures : le niveau tient."""
    b = _bougies(_jambes(0, 60, 0) + [5 * (i % 2) for i in range(120)]
                 + _jambes(0, 30, 0))
    a = ancien_niveau(b, True, N + 30 * PT, AMPLITUDE)
    assert a.prix == pytest.approx(N + 60 * PT) and a.minutes > 120


# --- les cas soupçonnés -----------------------------------------------------

def test_un_cas_se_compte_avec_et_sans():
    paires = ([({"contact_precedent_min": 10.0}, g) for g in (1, 0, 0, 0)]
              + [({"contact_precedent_min": 40.0}, g) for g in (1, 1, 0)]
              + [({"contact_precedent_min": 91.0}, True), ({}, True)])
    c = S.compter((ctx, bool(g)) for ctx, g in paires)
    assert c["contact_recent"] == (4, 1, 4, 3)
    assert c["contact_visible"] == (7, 3, 1, 1), "90 min : celles de l'image"
    assert "elan_30m" not in c, "jamais mesuré"
    assert S.ecart(c["contact_recent"]) == pytest.approx(0.5)
    assert S.ecart((3, 1, 0, 0)) is None and S.ecart(None) is None


def test_le_hasard_d_un_ecart():
    assert S.hasard((100, 40, 100, 60)) == pytest.approx(0.0023, abs=2e-4)
    assert S.hasard((100, 60, 100, 40)) > 0.99, "le cas fait gagner"
    assert S.hasard((10, 5, 10, 5)) == pytest.approx(0.5)
    assert S.hasard(None) == S.hasard((4, 4, 0, 0)) == 1.0
    assert S.hasard((5, 0, 5, 0)) == 1.0


def test_chaque_cas_lit_une_mesure_du_contexte():
    """Une faute de frappe rendrait un cas muet pour toujours."""
    b = _bougies([100 + 5 * (i % 2) for i in range(180)] + CHUTE + MONTE
                 + DESCEND + [1])
    ctx = contexte(b, True, {"niveau": N})
    muets = [s.cle for s in S.SUSPECTS if s.mesure not in ctx]
    assert muets == ["vagues_longues"], "posée par la course et le rejeu"
    assert len({s.cle for s in S.SUSPECTS}) == len(S.SUSPECTS)


# --- relire les contacts des ordres passés ----------------------------------

def _ordre(bougies, resultat="loose", retard=5, call=True, **ctx):
    fin = bougies[-1].ts_sec + 60
    mesure = contexte(bougies, call, {"niveau": N})
    garde = {k: v for k, v in mesure.items()
             if k in ("distance_niveau", "elan_15m", "elan_30m")}
    return Execution(
        pair="EURUSD_otc", sens="call" if call else "put", mise=1.0,
        signal_ts_ms=fin * 1000, prix_attendu=1.1, payout_flux_pct=92.0,
        expiration_sec=900, clic_ts_ms=(fin + retard) * 1000, accepte=True,
        order_id=f"o{fin}{retard}", resultat=resultat,
        profit=0.92 if resultat == "win" else -1.0,
        brut={"contexte": {"pas": 1, **garde, **ctx}})


@pytest.mark.parametrize("call", [True, False])
@pytest.mark.parametrize("retard", [2, 75])
def test_les_contacts_d_un_ordre_passe_se_relisent(call, retard):
    b = _bougies(CHUTE + MONTE + DESCEND + [1, 7, 12, 17], call)
    decision = b[:-3]
    o = _ordre(decision, retard=retard, call=call)
    relus = R.contacts_de_l_ordre(o, b)
    attendu = contexte(decision, call, {"niveau": N})
    assert relus["contact_rang"] == 2
    for k, v in relus.items():
        assert v == pytest.approx(attendu[k], abs=1e-3), k


def test_un_ordre_sans_ses_bougies_ne_dit_rien():
    b = _bougies(CHUTE + MONTE + DESCEND + [1])
    o = _ordre(b)
    assert R.contacts_de_l_ordre(o, []) == {}
    assert R.contacts_de_l_ordre(o, b[-30:]) == {}, "trop peu de recul"
    autres = _bougies([100 + 5 * (i % 2) for i in range(len(b))])
    assert R.contacts_de_l_ordre(o, autres) == {}, "pas les mêmes bougies"
    # Aucune bougie ne finit à ce niveau : pas celui de l'ordre, on se tait.
    distance = o.brut["contexte"]["distance_niveau"]
    o.brut["contexte"]["distance_niveau"] = distance + 0.1
    assert R.contacts_de_l_ordre(o, b) == {}
    o.brut["contexte"]["distance_niveau"] = distance
    assert R.contacts_de_l_ordre(o, b)["contact_rang"] == 2
    o.brut["contexte"].pop("distance_niveau")
    assert R.contacts_de_l_ordre(o, b) == {}


def test_les_bougies_ne_sont_lues_qu_une_fois_et_seulement_au_besoin():
    b = _bougies(CHUTE + MONTE + DESCEND + [1])
    mesure = _ordre(b, contact_rang=5.0)
    recent, ancien = _ordre(b, retard=4), _ordre(b, retard=3)
    vieux = _ordre(b, retard=1)
    ancien.clic_ts_ms -= 10 ** 9
    vieux.clic_ts_ms -= 2 * 10 ** 9
    demandes, cache = [], {}

    def lire(paire, debut, fin):
        demandes.append(fin)
        return [x for x in b if debut <= x.ts_sec <= fin]
    ordres = [vieux, ancien, recent, mesure]
    contextes = R.contextes_relus(ordres, lire, cache)
    assert demandes == [recent.clic_ts_ms // 1000, ancien.clic_ts_ms // 1000], \
        "du plus récent au plus ancien, et rien au-delà du premier vide"
    assert [c.get("contact_rang") for c in contextes] == [None, None, 2, 5]
    assert contextes[2]["pas"] == 1, "le contexte de l'ordre est gardé"
    R.contextes_relus([recent], lire, cache)
    assert len(demandes) == 2, "le cache répond"


# --- /series ----------------------------------------------------------------

def _faux(resultat, **ctx):
    o = Execution(pair="X", sens="call", mise=1.0, signal_ts_ms=1,
                  prix_attendu=1.1, payout_flux_pct=92.0, expiration_sec=900,
                  accepte=True, resultat=resultat,
                  profit=0.92 if resultat == "win" else -1.0,
                  brut={"contexte": ctx})
    return o


def _profit(o):
    return o.profit


def test_les_series_de_trois_pertes_ou_plus():
    issues = {"P": "loose", "G": "win"}
    ordres = [_faux(issues[x]) for x in "PPGPPPGPPPPP"]
    assert [len(s) for s in R.series_de_pertes(ordres)] == [3, 5]
    assert R.series_de_pertes([_faux("loose")] * 2) == []


def test_series_dit_ce_que_les_series_et_les_pas_ont_coute():
    ordres = [_faux("loose", pas=1), _faux("loose", pas=2),
              _faux("loose", pas=3), _faux("win", pas=1)]
    ordres[2].profit = -12.5
    t = R.texte(ordres, [o.brut["contexte"] for o in ordres], None, _profit)
    assert ("<b>Séries de 3 pertes ou plus</b> : 1 (le hasard en donnerait 1)"
            "\nElles ont coûté -14.50 $ ; tous les autres ordres : +0.92 $"
            ) in t
    assert "• pas 1 : 1/2 · -0.08 $\n• pas 2 : 0/1 · -1.00 $\n" \
        "• pas 3 : 0/1 · -12.50 $" in t
    assert "Aucun cas ne fait perdre nettement." in t
    assert R.texte([], [], None, _profit).startswith("🔎 Aucun ordre")


def _cas(avec, sans, cle="elan_30m", valeur=-9.0):
    """(gagnés, perdus) avec le cas, puis sans."""
    ordres = []
    for (g, p), x in ((avec, valeur), (sans, 9.0)):
        ordres += [_faux("win", **{cle: x})] * g + [
            _faux("loose", **{cle: x})] * p
    return ordres, [o.brut["contexte"] for o in ordres]


def test_un_cas_qui_perd_nettement_des_deux_cotes_passe_en_tete():
    ordres, contextes = _cas((20, 40), (40, 20))
    t = R.texte(ordres, contextes, {"elan_30m": (200, 90, 200, 110)}, _profit)
    assert ("et sinon\n⚠ <b>Élan 30 min contre le trade</b>\n"
            "   vos ordres : 33% (20/60), sinon 67% (40/60)\n"
            "   rejeu : 45% (90/200), sinon 55% (110/200)\n"
            "   présent dans 67% des pertes en série, 33% des gains") in t
    assert "Aucun cas" not in t


def test_le_verdict_d_un_cas():
    net, faible = (60, 20, 60, 40), (200, 90, 200, 110)
    assert R._verdict(net, faible) == R._verdict(faible, net) == "⚠"
    # 2 chances sur 100 : passe 95 %, pas les douze cas essayés.
    assert 0.05 / 12 < S.hasard(faible) < 0.05
    assert R._verdict(faible, faible) == "👀"
    # Net d'un seul côté, l'autre pas encore mesuré.
    assert R._verdict(net, None) == R._verdict(None, net) == "👀"
    # Contredit par l'autre, ou trop peu d'ordres d'un côté.
    assert R._verdict(net, (200, 110, 200, 90)) == ""
    assert R._verdict((19, 0, 60, 60), (19, 0, 60, 60)) == ""
    assert R._verdict((200, 99, 200, 101), (200, 99, 200, 101)) == ""
    assert R._verdict(None, None) == ""


def test_un_cas_sans_ecart_net_garde_ses_chiffres():
    t = R.texte(*_cas((9, 11), (11, 9)), {"elan_30m": (50, 24, 50, 25)},
                _profit)
    assert "Aucun cas ne fait perdre nettement." in t
    assert ("<b>Sans écart net</b> (avec / sans : vos ordres · rejeu)\n"
            "• Élan 30 min contre le trade : 45% / 55% · 48% / 50%\n") in t
    assert "• 02 h UTC : — · —" in t, "jamais mesuré, et dit"
    assert t.count("\n• ") == len(S.SUSPECTS)
    assert "même en comptant les 12 cas essayés" in t
    # Toujours là, ou jamais : pas de division par zéro.
    toujours = R.texte(*_cas((5, 5), (0, 0)), {"elan_30m": (0, 0, 9, 5)},
                       _profit)
    assert "• Élan 30 min contre le trade : 50% / — · — / 56%" in toujours


# --- l'image ----------------------------------------------------------------

def _pixels(png):
    l, h = struct.unpack(">II", png[16:24])
    i, donnees = 8, b""
    while i < len(png):
        n, nom = struct.unpack(">I4s", png[i:i + 8])
        donnees += png[i + 8:i + 8 + n] if nom == b"IDAT" else b""
        i += 12 + n
    brut = zlib.decompress(donnees)

    def pixel(x, y):
        debut = y * (3 * l + 1) + 1 + 3 * x
        return tuple(brut[debut:debut + 3])
    return pixel, l, h


def _lignes_de(png, couleur, x=14):
    pixel, _, h = _pixels(png)
    return [y for y in range(h) if pixel(x, y) == couleur]


def _chiffre(sans, avec):
    """Le chiffre ajouté entre deux images, dans le format de `POLICE`."""
    avant, l, h = _pixels(sans)
    apres, _, _ = _pixels(avec)
    ecrits = {(x, y) for y in range(h) for x in range(l)
              if avant(x, y) != apres(x, y)}
    gauche, haut = min(x for x, _ in ecrits), min(y for _, y in ecrits)
    return tuple("".join("1" if (gauche + 3 * i, haut + 3 * j) in ecrits
                         else "0" for i in range(3)) for j in range(5))


def test_l_image_trace_la_zone_et_le_niveau_a_atteindre():
    b = _bougies(CHUTE + MONTE + DESCEND + [1])[-60:]
    seule = G.graphique_m1(b, N, 2 * PT, True)
    assert len(_lignes_de(seule, G.ZONE)) == 1
    assert _lignes_de(seule, G.OBJECTIF) == []
    png = G.graphique_m1(b, N, 2 * PT, True, objectif=N + 40 * PT)
    zone, = _lignes_de(png, G.ZONE)
    objectif, = _lignes_de(png, G.OBJECTIF)
    assert objectif < zone, "la résistance est au-dessus du support"


def test_un_niveau_trop_loin_s_ecrit_au_bord_sans_ecraser_l_image():
    b = _bougies(CHUTE + MONTE + DESCEND + [1])[-60:]
    png = G.graphique_m1(b, N, 2 * PT, True, objectif=N + 900 * PT)
    assert _lignes_de(png, G.OBJECTIF) == [], "pas de ligne"
    pixel, l, _ = _pixels(png)
    assert pixel(l - 4, G.HAUT + 7) == G.OBJECTIF, "son étiquette, en haut"
    assert _lignes_de(png, G.ZONE) == _lignes_de(
        G.graphique_m1(b, N, 2 * PT, True), G.ZONE)


def test_l_image_trace_les_deux_resistances():
    """La nouvelle en bleu, l'ancienne en violet, plus haut."""
    b = _bougies(CHUTE + MONTE + DESCEND + [1])[-60:]
    png = G.graphique_m1(b, N, 2 * PT, True, objectif=N + 40 * PT,
                         ancien=N + 105 * PT)
    zone, = _lignes_de(png, G.ZONE)
    nouvelle, = _lignes_de(png, G.OBJECTIF)
    ancienne, = _lignes_de(png, G.ANCIEN)
    assert ancienne < nouvelle < zone
    vente = G.graphique_m1(_bougies(CHUTE + MONTE + DESCEND + [1], False)[-60:],
                           N, 2 * PT, False, objectif=N - 40 * PT,
                           ancien=N - 105 * PT)
    assert _lignes_de(vente, G.ANCIEN) > _lignes_de(vente, G.OBJECTIF) \
        > _lignes_de(vente, G.ZONE)


def test_une_ancienne_resistance_trop_loin_laisse_la_nouvelle_a_sa_place():
    b = _bougies(CHUTE + MONTE + DESCEND + [1])[-60:]
    seule = G.graphique_m1(b, N, 2 * PT, True, objectif=N + 40 * PT)
    png = G.graphique_m1(b, N, 2 * PT, True, objectif=N + 40 * PT,
                         ancien=N + 900 * PT)
    assert _lignes_de(png, G.OBJECTIF) == _lignes_de(seule, G.OBJECTIF)
    assert _lignes_de(png, G.ANCIEN) == [], "pas de ligne"
    pixel, l, _ = _pixels(png)
    assert pixel(l - 4, G.HAUT + 7) == G.ANCIEN, "son prix, au bord"


def test_les_etiquettes_de_prix_ne_se_couvrent_pas():
    """L'entrée colle à la zone, et les deux résistances se suivent : chaque
    prix garde sa case entière, dans l'ordre des niveaux."""
    b = _bougies(CHUTE + MONTE + DESCEND + [1])[-60:]
    png = G.graphique_m1(b, N, 2 * PT, True, objectif=N + 10 * PT,
                         ancien=N + 12 * PT)
    _, l, _ = _pixels(png)
    couleurs = (G.ANCIEN, G.OBJECTIF, G.VERT, G.ZONE)
    cases = [_lignes_de(png, c, x=l - 4) for c in couleurs]
    assert [len(c) for c in cases] == [14] * 4
    assert all(haut[-1] < bas[0] for haut, bas in zip(cases, cases[1:]))


def test_les_etiquettes_s_ecartent_sans_sortir_de_l_image():
    r = random.Random(5)
    for _ in range(300):
        hauteurs = [r.randrange(-50, 600) for _ in range(r.randrange(1, 6))]
        places = G._ecarter(hauteurs, 41, 495)
        ordre = sorted(range(len(places)), key=lambda k: hauteurs[k])
        ecarts = [places[b] - places[a] for a, b in zip(ordre, ordre[1:])]
        assert all(e >= G.ECART_ETIQUETTES for e in ecarts), hauteurs
        assert min(places) >= 41 and max(places) <= 495, hauteurs
    assert G._ecarter([100, 300, 200], 41, 495) == [100, 300, 200]
    assert G._ecarter([300, 300], 41, 495) == [300, 315]


def test_les_contacts_sont_numerotes_sur_l_image():
    b = _bougies(CHUTE + MONTE + DESCEND + [1])[-60:]
    png = lambda c: G.graphique_m1(b, N, 2 * PT, True, contacts=c)
    creux = next(x.ts_sec for x in b if x.ts_sec == T0 + 60 * CREUX)
    un, deux = png([creux]), png([creux, b[-1].ts_sec])
    assert un != png([]) and deux != un
    # Un contact d'avant l'image compte dans la numérotation, sans s'y voir.
    assert png([T0 - 9999]) == png([])
    assert _chiffre(png([]), un) == G.POLICE["1"]
    assert _chiffre(png([]), png([T0 - 9999, creux])) == G.POLICE["2"]


@pytest.mark.parametrize("call", [True, False])
def test_le_numero_est_du_cote_de_la_zone_ou_il_ne_cache_rien(call):
    """Sous un support, au-dessus d'une résistance."""
    b = _bougies(CHUTE + MONTE + DESCEND + [1], call)[-60:]
    n = next(k for k, x in enumerate(b) if x.ts_sec == T0 + 60 * CREUX)
    sans = G.graphique_m1(b, N, 2 * PT, call)
    avec = G.graphique_m1(b, N, 2 * PT, call, contacts=[b[n].ts_sec])
    zone, = _lignes_de(sans, G.ZONE)
    avant, l, h = _pixels(sans)
    apres, _, _ = _pixels(avec)
    x = int(G.GAUCHE + (n + 0.5) * (l - G.GAUCHE - G.DROITE) / len(b))
    change = [y for y in range(h) for dx in range(-6, 14)
              if avant(x + dx, y) != apres(x + dx, y)]
    assert change
    assert (min(change) > zone) if call else (max(change) < zone)


# --- la course --------------------------------------------------------------

def test_la_photo_annonce_ses_niveaux_et_le_contact(tmp_path):
    from maxprofit.execution.journal import JournalExecution
    from test_plan_demo import (PAIRES_TEST, CourtierFactice, LecteurFactice,
                                _plan)
    c = P.CoursePlanDemo(LecteurFactice(), CourtierFactice([]),
                         JournalExecution(tmp_path / "e.db", campagne="p"),
                         _plan(), PAIRES_TEST)
    b = _bougies(CHUTE + MONTE + DESCEND + [1])
    s = Signal(pair="EURUSD_otc", direction=Direction.CALL,
               decided_at_ms=b[-1].ts_sec * 1000, expiry_sec=900,
               features={"niveau": N})
    c._lire_les_niveaux(s, b)
    assert c._contacts_du_signal == [T0 + 60 * CREUX, T0 + 60 * (CREUX + 16)]
    assert c._objectif_du_signal == pytest.approx(N + 40 * PT)
    assert c._ancien_du_signal.prix == pytest.approx(N + 105 * PT)
    envoyees = []
    c._envoyer_image = lambda png, legende: envoyees.append((png, legende))
    c._bougies_du_signal = b[-90:]
    c._envoyer_le_graphique(s, "call", 1.0, 1, 2,
                            contexte(b, True, {"niveau": N}))
    (png, legende), = envoyees
    assert ("\n🟡 support 1.10000 : la zone\n"
            "🔵 nouvelle résistance 1.10400, à 4.3 ampl. de l'entrée\n"
            "🟣 ancienne résistance 1.11050, à 11.6 ampl. de l'entrée, "
            "touchée il y a 36 min\nentrée 1.10010 à ") in legende
    assert "🧱 2e contact avec la zone, 15 min après le précédent" in legende
    assert "rebond de 39% de la chute d'avant" in legende
    assert len(legende) <= 1024, "la limite de Telegram"
    bord = G.LARGEUR - G.DROITE - 1         # à gauche, une bougie la cache
    assert _lignes_de(png, G.OBJECTIF, bord) and _lignes_de(png, G.ANCIEN, bord)
    # Sans zone, l'image part sans niveau d'une paire d'avant.
    c._lire_les_niveaux(Signal(pair="X", direction=Direction.CALL,
                               decided_at_ms=s.decided_at_ms, expiry_sec=900),
                        b)
    assert c._contacts_du_signal == [] and c._objectif_du_signal is None
    assert c._ancien_du_signal is None


def test_la_legende_d_une_vente_dit_les_supports():
    texte = P.texte_des_niveaux(147.25, False, 147.1, AncienNiveau(
        146.9, 3, 71.0), 147.2, 0.05)
    assert texte.split("\n") == [
        "🟡 résistance 147.250 : la zone",
        "🔵 nouveau support 147.100, à 2.0 ampl. de l'entrée",
        "🟣 ancien support 146.900, à 6.0 ampl. de l'entrée, touché 3 fois, "
        "la dernière il y a 71 min"]
    assert P.texte_des_niveaux(1.1, True, None, None, 1.1, 0.0) == \
        "🟡 support 1.10000 : la zone"


def test_le_signal_choisi_apporte_ses_contacts_a_l_image(tmp_path,
                                                         monkeypatch):
    from maxprofit.execution.journal import JournalExecution
    from test_plan_demo import CourtierFactice, LecteurAvecBougies, _plan
    lecteur = LecteurAvecBougies(fin_ts=1_790_000_040)
    monkeypatch.setattr(P.time, "time", lambda: lecteur.fin + 70)
    c = P.CoursePlanDemo(lecteur, CourtierFactice([]),
                         JournalExecution(tmp_path / "e.db", campagne="p"),
                         _plan(sessions=10), ("A_otc",))
    c.univers = lambda: ["A_otc"]
    c._dans_sa_plage_de_calibration = lambda paire, bougies: True
    c._paire_perdante = lambda paire: False
    b = _bougies(CHUTE + MONTE + DESCEND + [1])
    s = Signal(pair="A_otc", direction=Direction.CALL,
               decided_at_ms=b[-1].ts_sec * 1000, expiry_sec=900,
               features={"niveau": N})
    c._evaluer_une_bougie = lambda paire, bougies: (s, {}, 1, b)
    assert c.chercher_un_signal() is s
    assert len(c._contacts_du_signal) == 2
    assert c._objectif_du_signal == pytest.approx(N + 40 * PT)
    assert c._ancien_du_signal.prix == pytest.approx(N + 105 * PT)
    assert c._bougies_du_signal == b[-90:], "90 min, ce que l'œil voit"


def test_series_relit_les_bougies_sur_sa_propre_connexion(tmp_path,
                                                          monkeypatch):
    from maxprofit.execution.journal import JournalExecution
    from maxprofit.store.db import open_read_write
    from test_plan_demo import (PAIRES_TEST, CourtierFactice, LecteurFactice,
                                _plan)
    base = tmp_path / "e.db"
    c = P.CoursePlanDemo(LecteurFactice(), CourtierFactice([]),
                         JournalExecution(base, campagne="p"), _plan(),
                         PAIRES_TEST)
    b = _bougies(CHUTE + MONTE + DESCEND + [1])
    c.journal.ecrire(_ordre(b))

    class Lecteur:
        def __init__(self, conn):
            self.conn = conn

        def candles(self, paire, tf, debut, fin):
            return [x for x in b if debut <= x.ts_sec <= fin]
    monkeypatch.setattr(P, "MarketReader", Lecteur)
    assert P.series(None) == "Course indisponible."
    texte = P.series(c, ouvrir=lambda: open_read_write(base))
    assert "1 ordres, contacts mesurés sur 1" in texte
    # Un seul ordre, perdu : le contact y est relu, le rejeu n'existe pas.
    assert "• Contact précédent à moins de 30 min : 0% / — · —" in texte
    assert len(c._contacts_relus) == 1


def test_strict_relit_aussi_les_contacts_des_ordres_d_avant(tmp_path,
                                                             monkeypatch):
    """« 5 des 95 ordres seraient partis après 3 pertes » : ce compte doit
    voir les contacts d'un ordre passé avant qu'on les mesure."""
    from maxprofit.execution.journal import JournalExecution
    from maxprofit.store.db import open_read_write
    from test_plan_demo import (PAIRES_TEST, CourtierFactice, LecteurFactice,
                                _plan)
    base = tmp_path / "e.db"
    c = P.CoursePlanDemo(LecteurFactice(), CourtierFactice([]),
                         JournalExecution(base, campagne="p"), _plan(),
                         PAIRES_TEST)
    b = _bougies(CHUTE + MONTE + DESCEND + [1])
    # Trois ordres de même mesure ; les bougies du dernier ne sont plus là.
    for retard in (3, 4, 5):
        o = _ordre(b, retard=retard, marquage=1.0, marquage_heure=1.0,
                   elan_30m=0.0)
        o.pair = "EURUSD_otc" if retard < 5 else "GBPUSD_otc"
        c.journal.ecrire(o)

    class Lecteur:
        def __init__(self, conn):
            self.conn = conn

        def candles(self, paire, tf, debut, fin):
            return ([x for x in b if debut <= x.ts_sec <= fin]
                    if paire == "EURUSD_otc" else [])
    monkeypatch.setattr(P, "MarketReader", Lecteur)
    texte = P.strict(c, ouvrir=lambda: open_read_write(base))
    assert "Sur vos 2 ordres pris hors de lui" in texte, texte
    contextes = R.contextes_relus(
        c.journal.toutes(),
        lambda p, a, z: Lecteur(None).candles(p, 60, a, z), {})
    assert P.ordres_que_le_mode_strict_laisse(contextes, ()) == (2, 2, 0)


def test_la_commande_series_repond():
    from maxprofit.hosting.telegram import COMMANDES
    from test_telegram import FauxClient, _bot, _message, _traiter
    assert "series" in [nom for nom, _ in COMMANDES]
    client = FauxClient()
    bot = _bot(client)
    _traiter(bot, _message("/series"))
    assert "indisponible" in client.envoyes[-1][1]

    async def analyse():
        return "🔎 l'analyse"
    bot._series = analyse
    _traiter(bot, _message("/series"))
    assert client.envoyes[-1][1] == "🔎 l'analyse"
