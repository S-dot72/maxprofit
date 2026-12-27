"""
Les signaux de la course, retrouvés vite sur des mois de bougies.

`exemples_historiques` rejoue la stratégie minute par minute, et chacune relit
ses 300 bougies : trois mois de trente paires prendraient des heures au
serveur. Ici chaque zone se trouve une fois, puis se suit de bougie en bougie
jusqu'à sa mort. Les règles sont celles de `ZoneH1.evaluer` ; les tests
comparent les deux, contact par contact.
"""

from __future__ import annotations

from array import array
from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from typing import NamedTuple

from maxprofit.strategies.zone_h1 import PARAMETRES_PRE_INSCRITS, Parametres


class Bougie:
    """Une bougie M1 complète, sans les contrôles de `core.types.Candle` : les
    mesures du contexte la lisent comme elle."""

    __slots__ = ("ts_sec", "open", "high", "low", "close")
    pair, tf_sec, complete = "", 60, True

    def __init__(self, ts_sec: int, o: float, h: float, l: float, c: float):
        self.ts_sec, self.open, self.high, self.low, self.close = \
            ts_sec, o, h, l, c


class Serie:
    """Les bougies M1 complètes d'une paire, en colonnes : (début en secondes,
    ouverture, haut, bas, clôture, nombre de ticks), dans l'ordre du temps."""

    __slots__ = ("ts", "o", "h", "l", "c", "n", "bas", "haut")

    def __init__(self, lignes: Iterable[tuple]) -> None:
        self.ts, self.n = array("q"), array("l")
        self.o, self.h, self.l, self.c = (array("d") for _ in range(4))
        for ts, o, h, l, c, n in lignes:
            self.ts.append(ts)
            self.o.append(o)
            self.h.append(h)
            self.l.append(l)
            self.c.append(c)
            self.n.append(n)
        #: Les bords du corps : ce que la stratégie compare à la zone.
        self.bas = array("d", map(min, self.o, self.c))
        self.haut = array("d", map(max, self.o, self.c))

    def __len__(self) -> int:
        return len(self.ts)

    def bougies(self, debut: int, fin: int) -> list[Bougie]:
        debut = max(0, debut)
        return list(map(Bougie, self.ts[debut:fin], self.o[debut:fin],
                        self.h[debut:fin], self.l[debut:fin],
                        self.c[debut:fin]))


class Zone(NamedTuple):
    creation: int        # la bougie du creux (ou du sommet)
    prix: float
    sens: int            # +1 support, −1 résistance


class Contact(NamedTuple):
    """Une zone vivante, touchée et tenue : ce que la stratégie appelle un
    signal quand il va, en plus, dans le sens de la tendance H1."""

    i: int               # la bougie du contact ; l'entrée vient après elle
    call: bool
    niveau: float
    creation: int
    touches: int
    offertes: int
    dans_la_tendance: bool = False


def zones(s: Serie, w: int) -> list[Zone]:
    """Toutes les zones de la série (`ZoneH1._zones`), de la plus ancienne à
    la plus récente ; chacune n'est connue que `w` bougies après son creux."""
    o, c, bas, haut = s.o, s.c, s.bas, s.haut
    sortie = []
    for j in range(w, len(s) - w - 1):
        if c[j] < o[j] and c[j + 1] > o[j + 1]:
            m = bas[j]
            if min(bas[j + 1:j + w + 1]) > m and min(bas[j - w:j]) > m:
                sortie.append(Zone(j, m, 1))
        elif c[j] > o[j] and c[j + 1] < o[j + 1]:
            m = haut[j]
            if max(haut[j + 1:j + w + 1]) < m and max(haut[j - w:j]) < m:
                sortie.append(Zone(j, m, -1))
    return sortie


def contacts_jouables(s: Serie, garde: Callable[[Sequence[Bougie]], bool],
                      p: Parametres = PARAMETRES_PRE_INSCRITS, *,
                      respirer: Callable[[], None] = lambda: None,
                      cassees: list[tuple[int, int]] | None = None
                      ) -> list[Contact]:
    """Chaque contact que la stratégie retient, dans l'ordre du temps ; ses
    signaux sont ceux `dans_la_tendance`. `garde` : celle de la course, lue sur
    les 60 dernières bougies. `cassees`, si fourni, reçoit (rupture, création)
    de chaque zone cassée."""
    c, n, w = s.c, len(s), p.fenetre_pique
    #: Par bougie, la première zone jouable : la plus ancienne.
    jouables: dict[int, Contact] = {}
    for rang, (creation, prix, sens) in enumerate(zones(s, w)):
        if rang % 500 == 499:
            respirer()
        marge = prix * p.tolerance_pct / 100
        bord = s.bas if sens > 0 else s.haut
        touches = offertes = 0
        connue = creation + w
        for k in range(connue + 1, min(n, connue + p.memoire + 1)):
            if (c[k] < prix - marge) if sens > 0 else (c[k] > prix + marge):
                if cassees is not None:
                    cassees.append((k, creation))
                break
            if abs(bord[k] - prix) > marge:
                continue
            tenue = c[k] > prix if sens > 0 else c[k] < prix
            if tenue and touches >= p.touches_requises and \
                    offertes < p.entrees_max_par_zone and k not in jouables:
                jouables[k] = Contact(k, sens > 0, prix, creation, touches,
                                      offertes)
            touches += 1
            offertes += tenue
    # La clôture de chaque heure, dans l'ordre : la tendance ne lit que des
    # heures closes.
    debuts = [k for k in range(n)
              if not k or s.ts[k] // 3600 != s.ts[k - 1] // 3600]
    sortie = []
    for k in sorted(jouables):
        if k < p.lookback - 1 or \
                s.ts[k - p.lookback + 1] < s.ts[k] - 60 * p.lookback:
            continue                   # la fenêtre de la stratégie a des trous
        if not garde(s.bougies(k - 59, k + 1)):
            continue
        heure = bisect_right(debuts, k) - 1
        haussiere = c[debuts[heure] - 1] > c[debuts[heure - p.recul_h1] - 1]
        sortie.append(jouables[k]._replace(
            dans_la_tendance=jouables[k].call == haussiere))
    return sortie
