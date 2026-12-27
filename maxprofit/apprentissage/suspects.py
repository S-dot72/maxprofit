"""
Les cas soupçonnés de nous faire perdre, comptés avec et sans.

Demandé le 27/12 : « Dans les séries de pertes regarde ce qui nous fait
perdre ». Décrire des pertes ne suffit pas : les mêmes traits se retrouvent
dans des gains. Chaque cas est donc une question à laquelle on répond par deux
taux : combien gagne un ordre quand le cas est là, combien quand il n'y est
pas. La liste et ses seuils sont fixés ici, avant de lire les comptes.

⚠ Ce module compte. Rien d'ici n'écarte un ordre.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from math import erfc, sqrt

from maxprofit.apprentissage.contacts import IMAGE

#: La fenêtre de l'image envoyée avec chaque ordre, en minutes : un contact
#: plus ancien ne s'y voit pas.
CONTACT_VISIBLE_MIN = IMAGE


@dataclass(frozen=True)
class Suspect:
    cle: str
    libelle: str
    #: La mesure qu'il lit dans le contexte d'un ordre ; absente, l'ordre ne
    #: dit rien sur ce cas.
    mesure: str
    test: Callable[[float], bool]

    def present(self, ctx: Mapping[str, float]) -> bool | None:
        valeur = ctx.get(self.mesure)
        return None if valeur is None else bool(self.test(valeur))


SUSPECTS: tuple[Suspect, ...] = (
    Suspect("contact_visible", "Contact précédent visible sur l'image "
            "(moins de 90 min)", "contact_precedent_min",
            lambda x: x <= CONTACT_VISIBLE_MIN),
    Suspect("contact_recent", "Contact précédent à moins de 30 min",
            "contact_precedent_min", lambda x: x < 30),
    Suspect("troisieme_contact", "3e contact ou plus", "contact_rang",
            lambda x: x >= 3),
    Suspect("plus_profond", "Le prix va plus loin dans la zone qu'au contact "
            "précédent", "contact_plus_profond", lambda x: x > 0),
    Suspect("rebond_faible", "Rebond plus faible que la chute d'avant",
            "rebond_sur_chute", lambda x: x < 1),
    Suspect("objectif_proche", "Niveau à atteindre à moins de 2 amplitudes",
            "reste_a_atteindre", lambda x: x < 2),
    Suspect("meche_courte", "La mèche ne traverse pas nettement la zone",
            "penetration_meche", lambda x: x < 0.39),
    Suspect("contre_heure", "Contre l'heure en cours", "mouvement_heure",
            lambda x: x < -3.3),
    Suspect("elan_30m", "Élan 30 min contre le trade", "elan_30m",
            lambda x: x < -3.31),
    Suspect("arrivee_brutale", "Arrivée brutale sur la zone (élan 15 min "
            "sous -4)", "elan_15m", lambda x: x < -4),
    Suspect("deux_heures", "02 h UTC", "heure_utc", lambda x: x == 2),
    Suspect("vagues_longues", "Vagues longues (F3)", "rythme_zigzag",
            lambda x: x >= 31),
)


#: (ordres avec le cas, gagnés parmi eux, ordres sans, gagnés parmi eux)
Compte = tuple[int, int, int, int]


def compter(paires: Iterable[tuple[Mapping[str, float], bool]]
            ) -> dict[str, Compte]:
    """`paires` : (contexte, gagné) de chaque ordre ou signal."""
    liste = list(paires)
    sortie = {}
    for s in SUSPECTS:
        avec = [g for ctx, g in liste if s.present(ctx) is True]
        sans = [g for ctx, g in liste if s.present(ctx) is False]
        if avec or sans:
            sortie[s.cle] = (len(avec), sum(avec), len(sans), sum(sans))
    return sortie


def ecart(compte: Compte | None) -> float | None:
    """Le taux de gain sans le cas moins celui avec : positif, il fait
    perdre. `None` si un des deux côtés est vide."""
    if not compte or not compte[0] or not compte[2]:
        return None
    n1, g1, n2, g2 = compte
    return g2 / n2 - g1 / n1


def hasard(compte: Compte | None) -> float:
    """La probabilité d'un écart au moins aussi grand si le cas n'y était pour
    rien (deux proportions, d'un seul côté). 1 quand on ne peut pas juger."""
    d = ecart(compte)
    if d is None:
        return 1.0
    n1, g1, n2, g2 = compte
    p = (g1 + g2) / (n1 + n2)
    e = sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    return 0.5 * erfc(d / e / sqrt(2)) if e else 1.0
