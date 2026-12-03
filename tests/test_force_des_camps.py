"""Qui a la main à l'arrivée sur la zone (30/11)."""

from maxprofit.core.types import Candle
from maxprofit.strategies.force_des_camps import faiblesse_adverse, force_a_l_arrivee


def _b(o, h, l, c, k):
    return Candle(pair="X_otc", tf_sec=60, ts_sec=1_790_000_040 + 60 * k, open=o, high=h, low=l,
                  close=c, tick_count=10, complete=True)


def test_vendeurs_faibles_le_corps_rouge_tient_dans_la_meche_haute_de_la_voisine():
    neutres = [_b(1.10, 1.1002, 1.0998, 1.1001, k) for k in range(20)]
    # rouge (corps 1.1010→1.1006), puis rouge à longue mèche haute qui le couvre
    a = _b(1.1010, 1.1011, 1.1005, 1.1006, 20)
    b = _b(1.1004, 1.1012, 1.0999, 1.1000, 21)
    bougies = neutres + [a, b]
    assert faiblesse_adverse(bougies, call=True)
    assert not faiblesse_adverse(bougies, call=False)


def test_les_mesures_partent_avec_l_ordre_sans_rien_exiger():
    bougies = [_b(1.10 + k * 1e-4, 1.10 + k * 1e-4 + 2e-4, 1.10 + k * 1e-4 - 2e-4,
                  1.10 + k * 1e-4 + 1e-4, k) for k in range(30)]
    m = force_a_l_arrivee(bougies, call=False)
    assert set(m) >= {"faiblesse_adverse", "stochastique_k", "stochastique_extreme"}
    assert m["stochastique_extreme"] == 1.0, "hausse continue : surachat"


def test_l_essoufflement_adverse_trois_corps_rouges_qui_retrecissent():
    rouges = [_b(1.1010, 1.1011, 1.1000, 1.1002, 0), _b(1.1004, 1.1005, 1.0998, 1.0999, 1),
              _b(1.1000, 1.1001, 1.0996, 1.0998, 2)]
    from maxprofit.strategies.force_des_camps import essoufflement_adverse
    base = [_b(1.10, 1.1002, 1.0998, 1.1001, k) for k in range(3, 6)]
    assert essoufflement_adverse(base + rouges, call=True)
    assert not essoufflement_adverse(base + rouges[::-1], call=True)
