"""Les niveaux évidents (29/11) : la zone posée sur un niveau que tout le
monde voit est écartée."""

from maxprofit.core.types import Candle
from maxprofit.strategies.niveaux_evidents import niveau_evident, niveaux_cles

J = 1_795_000_000 // 86400 * 86400          # minuit UTC


def _serie(prix_de, n=24 * 60, debut=J):
    out = []
    for k in range(n):
        p = prix_de(k)
        out.append(Candle(pair="EURUSD_otc", tf_sec=60, ts_sec=debut + 60 * k,
                          open=p, high=p + 0.0002, low=p - 0.0002, close=p,
                          tick_count=100, complete=True))
    return out


def test_un_creux_M15_net_est_un_niveau_cle():
    # Un V : creux unique vers la 12e heure.
    bougies = _serie(lambda k: 1.1050 + abs(k - 720) * 0.00001)
    noms = [n for n, x in niveaux_cles(bougies, bougies[-1].close)]
    assert "creux M15" in noms and "niveau rond" in noms


def test_une_zone_sur_le_creux_M15_est_ecartee_et_pas_ailleurs():
    bougies = _serie(lambda k: 1.1050 + abs(k - 720) * 0.00001)
    creux = min(x for n, x in niveaux_cles(bougies, bougies[-1].close) if n == "creux M15")
    assert niveau_evident(bougies, creux, call=True).startswith("zone sur un creux M15")
    assert niveau_evident(bougies, 1.1090, call=True) is None


def test_un_niveau_rond_compte():
    bougies = _serie(lambda k: 1.1031 + (k % 7) * 0.00001)
    assert niveau_evident(bougies, 1.1000, call=True) == "zone sur un niveau rond"


def test_trop_peu_de_bougies_n_ecarte_rien():
    assert niveau_evident(_serie(lambda k: 1.1, n=10), 1.1, call=True) is None
