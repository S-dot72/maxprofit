"""
Les contacts du prix avec la zone, comme l'œil les voit sur le graphique.

Le 27/12, images à l'appui : « Le bot dit éliminer les contacts multiples en
mode strict 2 mais prend encore ce genre de trade […] regarde le précédent
contact sur l'image ». Le compteur en service était celui de la stratégie
(`entrees_deja_offertes`), et il ne compte pas des contacts :

- il commence douze bougies APRÈS le creux qui a créé la zone : ce creux, et
  tout retour dans les douze minutes, lui échappent ;
- il ne voit que les corps : une mèche qui touche la zone ne compte pas ;
- il compte des BOUGIES : deux minutes de suite sur la zone font deux.

Ici, le contact n°1 est le creux (ou le sommet) qui a créé la zone. Chaque
retour du prix en est un nouveau, si un rebond visible les sépare. Tout se lit
dans la fenêtre du signal, sans rien mémoriser : le rejeu et le direct voient
la même chose.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from maxprofit.core.types import Candle

#: Une bougie touche la zone quand sa mèche entre dans la bande jaune de
#: l'image, la tolérance de la stratégie (`tolerance_pct`, en % du prix), ou
#: vient à moins d'un quart d'amplitude du niveau (la mesure de
#: `depuis_contact`). La bougie qui déclenche un signal la touche donc toujours.
TOLERANCE_PCT = 0.02
PROCHE = 0.25
#: Le rebond qui sépare deux contacts, en amplitudes au-delà de ce seuil : en
#: dessous, le prix n'a pas quitté la zone.
REBOND_VISIBLE = 1.25
#: Bougies de chaque côté du creux qui crée une zone (`fenetre_pique`).
VOISINAGE = 12
#: Bougies avant un contact où se mesure la chute qui y a mené.
AVANT_LE_CONTACT = 45
#: Le niveau à atteindre est au moins à une amplitude de l'entrée : plus près,
#: ce n'est pas un objectif, le prix y est déjà.
OBJECTIF_MINIMAL = 1.0
#: Les bougies que montre l'image de l'ordre (une heure et demie).
IMAGE = 90
#: Un GRAND sommet : le prix y est monté, puis en est reparti, d'au moins tant
#: d'amplitudes. C'est de lui que vient l'ancien niveau.
GRAND_SOMMET = 2.0
#: Deux sommets sont au même niveau à moins d'une demi-amplitude.
MEME_NIVEAU = 0.5


@dataclass(frozen=True)
class Contact:
    """Une venue du prix sur la zone : ses bougies, et jusqu'où il est allé."""

    debut: int
    fin: int
    #: L'extrême de la mèche face au niveau, en amplitudes : négatif, le prix
    #: est passé au-delà de la zone.
    ecart: float


@dataclass(frozen=True)
class AncienNiveau:
    """La résistance (ou le support) d'avant : son prix, combien de fois le
    prix s'y est retourné, et depuis combien de minutes il n'y est plus venu."""

    prix: float
    fois: int
    minutes: float


def _corps_proche(c: Candle, call: bool) -> float:
    return min(c.open, c.close) if call else max(c.open, c.close)


def creation_de_la_zone(bougies: Sequence[Candle], call: bool, niveau: float,
                        amplitude: float) -> int | None:
    """L'indice du creux (support) ou du sommet (résistance) qui a créé la
    zone : la dernière bougie dont le corps finit exactement au niveau et que
    ses voisines ne dépassent pas. `None` si elle est hors de la fenêtre.

    Une bougie rouge pour un creux, verte pour un sommet, comme la stratégie :
    la suivante ouvre souvent au même prix, elle n'est pas le creux."""
    for j in range(len(bougies) - 1 - VOISINAGE, -1, -1):
        c = bougies[j]
        if (c.close >= c.open) == call or \
                abs(_corps_proche(c, call) - niveau) > 1e-3 * amplitude:
            continue
        voisins = [_corps_proche(c, call)
                   for c in bougies[max(0, j - VOISINAGE):j + VOISINAGE + 1]]
        if abs((min(voisins) if call else max(voisins)) - niveau) \
                <= 1e-3 * amplitude:
            return j
    return None


def contacts(bougies: Sequence[Candle], call: bool, niveau: float,
             amplitude: float) -> list[Contact]:
    """Les contacts depuis la création de la zone, celui du signal en dernier.

    Vide si la création est hors de la fenêtre : on ne sait pas les compter.
    """
    creation = creation_de_la_zone(bougies, call, niveau, amplitude)
    if creation is None:
        return []

    def pres(c: Candle) -> float:
        return ((c.low - niveau) if call else (niveau - c.high)) / amplitude

    def loin(c: Candle) -> float:
        return ((c.high - niveau) if call else (niveau - c.low)) / amplitude

    seuil = max(PROCHE, niveau * TOLERANCE_PCT / 100 / amplitude)
    trouves = [[creation, creation, pres(bougies[creation])]]
    rebond = 0.0
    for k in range(creation + 1, len(bougies)):
        c = bougies[k]
        if pres(c) > seuil:
            rebond = max(rebond, loin(c))
            continue
        if rebond >= seuil + REBOND_VISIBLE:
            trouves.append([k, k, pres(c)])
        else:
            trouves[-1][1] = k
            trouves[-1][2] = min(trouves[-1][2], pres(c))
        rebond = 0.0
    return [Contact(*t) for t in trouves]


def niveau_a_atteindre(bougies: Sequence[Candle], call: bool,
                       liste: Sequence[Contact], amplitude: float
                       ) -> float | None:
    """La résistance d'un achat, le support d'une vente : le niveau que le
    prix doit rejoindre.

    C'est le sommet (ou le creux) d'où est parti le dernier mouvement vers la
    zone : en remontant le temps depuis le contact du signal, le premier que
    précède un contact, ou un mouvement visible. Lu sur les corps, comme la
    zone elle-même. `None` s'il n'y en a pas dans la fenêtre.
    """
    if not liste:
        return None
    sens = 1 if call else -1
    close = bougies[-1].close
    sommet = None
    precedents = {k for c in liste[:-1] for k in range(c.debut, c.fin + 1)}
    for k in range(liste[-1].debut - 1, -1, -1):
        prix = _corps_proche(bougies[k], not call)
        if sommet is None or (prix - sommet) * sens > 0:
            sommet = prix
        recul = (sommet - _corps_proche(bougies[k], call)) * sens
        if (k in precedents or recul >= REBOND_VISIBLE * amplitude) \
                and (sommet - close) * sens >= OBJECTIF_MINIMAL * amplitude:
            return sommet
    return None


def sommets(bougies: Sequence[Candle], call: bool, amplitude: float,
            seuil: float) -> list[tuple[int, float]]:
    """Les sommets que le prix a formés face à un achat (les creux, face à une
    vente) : (indice, prix), lus sur les corps, du plus ancien au plus récent.

    Un sommet n'existe qu'une fois que le prix en est reparti d'au moins
    `seuil` amplitudes ; le suivant demande d'abord une remontée d'autant.
    """
    sens = 1 if call else -1
    trouves: list[tuple[int, float]] = []
    monte, k0 = True, 0
    sommet = creux = bougies[0].open if bougies else 0.0
    for k, c in enumerate(bougies):
        for prix in (c.open, c.close):       # le chemin du corps, dans l'ordre
            if monte:
                if (prix - sommet) * sens > 0:
                    sommet, k0 = prix, k
                elif (sommet - prix) * sens >= seuil * amplitude:
                    trouves.append((k0, sommet))
                    monte, creux = False, prix
            elif (prix - creux) * sens < 0:
                creux = prix
            elif (prix - creux) * sens >= seuil * amplitude:
                monte, sommet, k0 = True, prix, k
    return trouves


def ancien_niveau(bougies: Sequence[Candle], call: bool, nouveau: float,
                  amplitude: float) -> AncienNiveau | None:
    """La résistance d'en haut (le support d'en bas, pour une vente).

    Demandée le 27/12 : « trace les deux niveaux de résistance, d'en haut
    également, celui d'en bas c'est que le nouveau créé par les mouvements du
    marché ». C'est le dernier grand sommet au-delà du `nouveau` niveau :
    aucun, depuis, n'est monté plus haut que lui. `None` s'il n'y en a pas.
    """
    sens = 1 if call else -1
    prix = next((p for _, p in reversed(
        sommets(bougies, call, amplitude, GRAND_SOMMET))
        if (p - nouveau) * sens >= OBJECTIF_MINIMAL * amplitude), None)
    if prix is None:
        return None
    tolerance = MEME_NIVEAU * amplitude
    fois = sum(abs(p - prix) <= tolerance for _, p in sommets(
        bougies, call, amplitude, REBOND_VISIBLE))
    venue = next(c for c in reversed(bougies)
                 if abs(_corps_proche(c, not call) - prix) <= tolerance)
    return AncienNiveau(prix, fois,
                        (bougies[-1].ts_sec - venue.ts_sec) / 60)


def mesures_des_contacts(bougies: Sequence[Candle], call: bool, niveau: float,
                         amplitude: float) -> dict[str, float]:
    """Ce que le contact du signal vaut face au précédent.

    - `contact_rang` : 1 pour le creux qui crée la zone, 2 au premier retour…
    - `contact_precedent_min` : les minutes depuis la fin du précédent ;
    - `contact_plus_profond` : de combien d'amplitudes le prix est descendu
      sous l'extrême du précédent (positif : le support cède du terrain) ;
    - `rebond_sur_chute` : la hauteur du rebond qui les sépare, rapportée à la
      chute qui avait mené au précédent. Sous 1, le rebond est plus faible :
      pour un achat, les sommets descendent ;
    - `hauteur_zones` : de la zone au niveau à atteindre, en amplitudes ;
      `reste_a_atteindre` : de l'entrée à ce niveau.
    """
    liste = contacts(bougies, call, niveau, amplitude)
    if not liste:
        return {}
    sortie = {"contact_rang": float(len(liste))}
    objectif = niveau_a_atteindre(bougies, call, liste, amplitude)
    if objectif is not None:
        sens = 1 if call else -1
        sortie["hauteur_zones"] = (objectif - niveau) * sens / amplitude
        sortie["reste_a_atteindre"] = \
            (objectif - bougies[-1].close) * sens / amplitude
    if len(liste) < 2:
        return sortie
    avant, actuel = liste[-2], liste[-1]
    sortie["contact_precedent_min"] = (
        bougies[actuel.debut].ts_sec - bougies[avant.fin].ts_sec) / 60
    sortie["contact_plus_profond"] = avant.ecart - actuel.ecart

    def hauteur(tranche: Sequence[Candle]) -> float:
        if not tranche:
            return 0.0
        return ((max(c.high for c in tranche) - niveau) if call
                else (niveau - min(c.low for c in tranche)))
    chute = hauteur(bougies[max(0, avant.debut - AVANT_LE_CONTACT):
                            avant.debut])
    if chute > 0:
        sortie["rebond_sur_chute"] = (
            hauteur(bougies[avant.fin + 1:actuel.debut]) / chute)
    return sortie
