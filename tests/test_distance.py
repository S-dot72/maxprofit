"""
L'échéance selon la distance de la nouvelle résistance (27/12) : « le temps
d'expiration devait être plus court vu la proximité de la résistance ».

Une échéance plus courte sauve des pertes et gâche des gains : les deux se
comptent, sur les mêmes trades.
"""

from __future__ import annotations

import itertools
import random

import pytest

from maxprofit.apprentissage import distance as D
from maxprofit.apprentissage.lecons import Apprentissage, Exemple, apprendre

T0 = 1_790_000_040


def _ctx(d=None, rang=2.0) -> dict:
    return {"contact_rang": rang,
            **({} if d is None else {"reste_a_atteindre": d})}


def _issues(cinq, dix, quinze) -> dict[int, bool]:
    return {60: True, 300: cinq, 600: dix, 900: quinze}


def test_la_classe_de_distance():
    assert [D.classe(_ctx(d)) for d in (0.5, 1.69, 1.7, 2.49, 2.5, 3.99, 4.0,
                                        80.0)] == [
        "moins de 1,7", "moins de 1,7", "1,7 à 2,5", "1,7 à 2,5", "2,5 à 4",
        "2,5 à 4", "4 et plus", "4 et plus"]
    assert D.classe(_ctx()) == D.AUCUNE, "mesuré, et rien devant"
    assert D.classe({"elan_15m": 1.0}) is None, "jamais mesuré : on se tait"
    assert D.REGLE == {"moins de 1,7": 300, "1,7 à 2,5": 600, "2,5 à 4": 900,
                       "4 et plus": 900, "aucune": 900}


def test_chaque_colonne_porte_les_memes_trades():
    incomplet = _issues(True, True, True)
    del incomplet[300]                      # égalité, ou bougie manquante
    comptes = D.compter([
        (_ctx(1.0), _issues(True, False, False)),     # la règle le sauve
        (_ctx(1.0), _issues(False, True, True)),      # la règle le gâche
        (_ctx(1.2), _issues(True, True, True)),
        (_ctx(2.0), _issues(False, True, False)),     # jugé à 10 min
        (_ctx(9.0), _issues(True, True, False)),      # loin : 15 min, inchangé
        (_ctx(), _issues(False, False, True)),
        (_ctx(1.0), incomplet),
        ({"elan_15m": 1.0}, _issues(True, True, True))])
    assert comptes == {"moins de 1,7": (3, 2, 2, 2, 1, 1),
                       "1,7 à 2,5": (1, 0, 1, 0, 1, 0),
                       "4 et plus": (1, 1, 1, 0, 0, 0),
                       "aucune": (1, 0, 0, 1, 0, 0)}
    assert D.compter([]) == {}


@pytest.mark.parametrize("n", [1, 4, 7])
def test_le_hasard_est_la_loi_exacte(n):
    tirages = [sum(t) for t in itertools.product((0, 1), repeat=n)]
    for mieux in range(n + 1):
        extreme = max(mieux, n - mieux)
        attendu = min(1.0, 2 * sum(k >= extreme for k in tirages) / 2 ** n)
        assert D.hasard(mieux, n - mieux) == pytest.approx(attendu)
    assert D.hasard(0, 0) == 1.0


def test_le_bilan_ne_s_emballe_pas():
    def bilan(n, quinze, mieux, pires):
        return D.bilan({"moins de 1,7": (n, 0, 0, quinze, mieux, pires)})
    texte = bilan(100, 48, 20, 14)
    assert texte == ("54 % gagnés au lieu de 48 % : 20 pertes sauvées, "
                     "14 gains gâchés. Écart trop petit pour trancher.")
    assert bilan(40, 20, 1, 0).endswith(
        "1 perte sauvée, 0 gain gâché. Trop peu de cas pour trancher.")
    assert bilan(400, 190, 60, 30).endswith(
        "le point mort n'est pas encore dépassé à coup sûr.")
    assert bilan(400, 190, 90, 20).endswith("au-dessus du point mort.")
    assert bilan(400, 200, 20, 60).endswith("⚠ Net : elle fait perdre.")


def test_au_hasard_la_regle_est_rarement_dite_nette():
    r = random.Random(12)
    nets = 0
    for _ in range(200):
        nets += "Net" in D.bilan(D.compter(
            (_ctx(1.0), _issues(*(r.random() < 0.5 for _ in range(3))))
            for _ in range(200)))
    assert nets <= 18, "une fois sur vingt au plus, au bruit du tirage près"


def test_le_message_tient_dans_l_ecran_d_un_telephone():
    comptes = {nom: (1000, 500, 510, 520, 40, 30) for nom in D.REGLE}
    texte = D.texte((("Vos ordres", comptes), ("Rejeu", None)))
    tableau = texte.split("<pre>")[1].split("</pre>")[0]
    assert max(map(len, tableau.splitlines())) <= 34
    assert "moins de 1,7  1000   50   51   52" in tableau
    assert "rejeu" not in tableau
    assert "• Rejeu : pas encore fini" in texte
    vide = D.texte((("Vos ordres", {}), ("Rejeu", None)))
    assert "<pre>" not in vide and "aucun trade jugé" in vide


def test_le_rejeu_compte_par_distance_et_le_garde():
    exemples = [Exemple(T0 + 60 * k, "EURUSD_otc", _ctx(1.0 + k % 3), k % 2 > 0,
                        _issues(k % 5 > 1, k % 2 > 0, k % 2 > 0))
                for k in range(300)]
    a = apprendre(exemples)
    assert {k: v[0] for k, v in a.par_distance.items()} == {
        "moins de 1,7": 100, "1,7 à 2,5": 100, "2,5 à 4": 100}
    assert a.par_distance["moins de 1,7"] == (100, 60, 50, 50, 30, 20)
    assert Apprentissage.from_dict(a.to_dict()).par_distance == a.par_distance
    assert Apprentissage.from_dict({}).par_distance is None
    assert apprendre([]).par_distance == {}


def test_echeances_relit_la_distance_des_ordres_d_avant(tmp_path, monkeypatch):
    """Un ordre d'avant le 27/12 ne porte pas la distance de la résistance :
    elle se relit dans ses bougies, comme pour /series."""
    from maxprofit.execution.journal import JournalExecution
    from maxprofit.live import plan_demo as P
    from maxprofit.store.db import open_read_write
    from test_contacts import CHUTE, DESCEND, MONTE, _bougies, _ordre
    from test_plan_demo import (PAIRES_TEST, CourtierFactice, LecteurFactice,
                                _plan)
    base = tmp_path / "e.db"
    c = P.CoursePlanDemo(LecteurFactice(), CourtierFactice([]),
                         JournalExecution(base, campagne="p"), _plan(),
                         PAIRES_TEST)
    # L'entrée est à 14 points d'une résistance à 40 : 1,6 amplitude. Le prix
    # y va en trois minutes, puis repasse sous l'entrée : le trade du 27/12.
    avant = CHUTE + MONTE + DESCEND + [1, 9, 17, 26]
    b = _bougies(avant + [31, 36, 40, 38, 35, 30, 25, 20, 16, 12, 9, 7, 6, 5,
                          4, 4, 4, 4])
    decision = b[:len(avant)]
    ordre = _ordre(decision)
    ordre.prix_entree = decision[-1].close
    c.journal.ecrire(ordre)
    demandes = []

    class Lecteur:
        def __init__(self, conn):
            pass

        def candles(self, paire, tf, debut, fin):
            demandes.append((debut, fin))
            return [x for x in b if debut <= x.ts_sec <= fin]
    monkeypatch.setattr(P, "MarketReader", Lecteur)
    texte = P.echeances(c, ouvrir=lambda: open_read_write(base))
    [mesures] = c._contacts_relus.values()
    assert mesures["reste_a_atteindre"] == pytest.approx(1.6, abs=0.1)
    assert "moins de 1,7     1  100    0    0" in texte, texte
    assert ("• Vos ordres : 100 % gagnés au lieu de 0 % : 1 perte sauvée, "
            "0 gain gâché. Trop peu de cas") in texte
    assert "• Rejeu : pas encore fini" in texte
    assert "Le bot joue toujours 15 min" in texte
    assert len(demandes) == 2
    P.echeances(c, ouvrir=lambda: open_read_write(base))
    assert len(demandes) == 3, "les contacts ne se relisent pas deux fois"
    assert P.echeances(None) == "Course indisponible."


def test_la_commande_echeances_dit_qu_elle_travaille_puis_repond():
    from maxprofit.hosting.telegram import COMMANDES
    from test_telegram import FauxClient, _bot, _message, _traiter
    assert "echeances" in dict(COMMANDES)
    client = FauxClient()
    bot = _bot(client)
    _traiter(bot, _message("/echeances"))
    assert "indisponible" in client.envoyes[-1][1]

    async def compare():
        return "⏱ la comparaison"
    bot._echeances = compare
    _traiter(bot, _message("/echeances"))
    assert "Je relis les bougies" in client.envoyes[-2][1]
    assert client.envoyes[-1][1] == "⏱ la comparaison"
