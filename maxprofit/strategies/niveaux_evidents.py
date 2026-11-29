"""
Les niveaux ÉVIDENTS : ceux que tout le monde voit sur le graphique.

Mesuré le 29/11 sur deux sources indépendantes : nos trades perdent davantage
quand la zone tombe sur un niveau clé évident.

  - ordres réels, sommet/creux M15 juste sous l'entrée : 39,2 % puis 35,9 % ;
  - rejeu, zone qui coïncide avec un niveau clé : 53,6 % puis 47,6 %, contre
    55,1 % puis 53,1 % pour une zone sans niveau clé.

Un niveau évident (définitions fixées avant la mesure, reprises telles quelles) :
  - sommet ou creux M15 des 24 dernières heures (fractale, 2 bougies de chaque
    côté) ;
  - plus haut et plus bas de la veille (jour UTC) ;
  - niveau rond (pas de 100 pips : 1,10, 1,11… ; 150,00, 151,00… en yen),
    le pas exact de la mesure du 29/11.

Le signal est écarté si sa zone coïncide avec l'un d'eux (à 0,02 % près, la
tolérance de ZoneH1), ou si un sommet/creux M15 se trouve du côté du soutien
à moins d'une demi-amplitude moyenne de l'entrée.
"""

from __future__ import annotations

import math
from typing import Sequence

from maxprofit.core.types import Candle

TOLERANCE_ZONE = 0.0002
SOUTIEN_AMPLITUDES = 0.5


def _m15(bougies: Sequence[Candle]) -> list[tuple[int, float, float]]:
    """(début, haut, bas) des M15 complètes, à partir des M1."""
    seaux: dict[int, list[Candle]] = {}
    for b in bougies:
        seaux.setdefault(b.ts_sec // 900 * 900, []).append(b)
    return [(t, max(x.high for x in bs), min(x.low for x in bs))
            for t, bs in sorted(seaux.items()) if len(bs) == 15]


def niveaux_cles(bougies: Sequence[Candle], prix: float) -> list[tuple[str, float]]:
    """Les niveaux évidents connus à la clôture de la dernière bougie."""
    if not bougies:
        return []
    fin = bougies[-1].ts_sec + 60
    m15 = [x for x in _m15([b for b in bougies if b.ts_sec >= fin - 86400])
           if x[0] + 900 <= fin]
    sortie: list[tuple[str, float]] = []
    for k in range(2, len(m15) - 2):
        voisins = m15[k - 2:k + 3]
        if m15[k][1] == max(v[1] for v in voisins):
            sortie.append(("sommet M15", m15[k][1]))
        if m15[k][2] == min(v[2] for v in voisins):
            sortie.append(("creux M15", m15[k][2]))
    veille = fin // 86400 - 1
    jour = [b for b in bougies if b.ts_sec // 86400 == veille]
    if jour:
        sortie += [("haut de la veille", max(b.high for b in jour)),
                   ("bas de la veille", min(b.low for b in jour))]
    pas = 10 ** (math.floor(math.log10(prix)) - 3) * 10
    sortie += [("niveau rond", math.floor(prix / pas) * pas),
               ("niveau rond", math.ceil(prix / pas) * pas)]
    return sortie


def niveau_evident(bougies: Sequence[Candle], niveau: float | None,
                   call: bool) -> str | None:
    """Le motif d'écart si le signal tombe sur un niveau évident, sinon None.
    `bougies` : M1 complètes jusqu'à la bougie du signal comprise (24 h)."""
    if len(bougies) < 15:
        return None
    prix = bougies[-1].close
    niveaux = niveaux_cles(bougies, prix)
    if niveau:
        for nom, x in niveaux:
            if abs(x - niveau) <= niveau * TOLERANCE_ZONE:
                return f"zone sur un {nom}"
    amplitude = sum(b.high - b.low for b in bougies[-15:-1]) / 14
    if amplitude > 0:
        sens = 1 if call else -1
        for nom, x in niveaux:
            if nom.endswith("M15") and 0 <= sens * (prix - x) / amplitude <= SOUTIEN_AMPLITUDES:
                return f"{nom} juste {'sous' if call else 'au-dessus de'} l'entrée"
    return None
