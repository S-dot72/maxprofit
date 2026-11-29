"""
Qui a la main à l'arrivée sur la zone ? (demandé le 30/11)

La « faiblesse » de la note de l'utilisateur (« feblès kò ki fèmen nan mèch ») :
le corps d'une bougie tient entier dans la mèche de sa voisine, de même
couleur — « les deux forment une seule bougie ». Pour un ACHAT sur support, on
cherche des VENDEURS faibles : deux rouges dont le corps de l'une tient dans la
mèche haute de l'autre, parmi les 5 dernières bougies. Miroir pour une vente.

Le stochastique lent (14, 3, 3) dit si l'on arrive en survente (≤ 20) ou en
surachat (≥ 80).

Mesuré sur le rejeu ZoneH1 avant d'être branché (30/11) : faiblesse ET
stochastique, 57,3 % puis 46,7 % ; la règle est donc ENREGISTRÉE sur chaque
ordre, pas imposée, jusqu'à ce que nos vrais trades la jugent.
"""

from __future__ import annotations

from typing import Sequence

from maxprofit.core.types import Candle
from maxprofit.indicators.oscillators import stochastique_lente

BOUGIES_APPROCHE = 5


def _corps(c: Candle) -> tuple[float, float]:
    return min(c.open, c.close), max(c.open, c.close)


def faiblesse_adverse(bougies: Sequence[Candle], call: bool) -> bool:
    """Le camp ADVERSE montre-t-il une faiblesse dans les dernières bougies ?"""
    if len(bougies) < BOUGIES_APPROCHE + 1:
        return False
    fin = len(bougies)
    for j in range(fin - BOUGIES_APPROCHE, fin):
        for x, y in ((bougies[j - 1], bougies[j]), (bougies[j], bougies[j - 1])):
            bx, hx = _corps(x)
            by, hy = _corps(y)
            if call and x.close < x.open and y.close < y.open \
                    and hx <= y.high and bx >= hy and y.high > hy:
                return True
            if not call and x.close > x.open and y.close > y.open \
                    and bx >= y.low and hx <= by and by > y.low:
                return True
    return False


def force_a_l_arrivee(bougies: Sequence[Candle], call: bool) -> dict[str, float]:
    """Mesures enregistrées avec l'ordre (jamais un filtre, pour l'instant)."""
    sortie = {"faiblesse_adverse": float(faiblesse_adverse(bougies, call))}
    st = stochastique_lente(bougies[-25:])
    if st is not None:
        sortie["stochastique_k"] = round(st.k, 1)
        sortie["stochastique_extreme"] = float(st.k <= 20 if call else st.k >= 80)
    return sortie
