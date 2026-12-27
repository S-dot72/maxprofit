"""
Tout ce que le passé du marché disait avant une entrée.

Demandé le 27/12 : « pour les trades dans lesquels on perd, là où le marché
part complètement à l'opposé de ce qu'on avait prévu, il faut vérifier s'il
n'y a pas un truc dans le passé du marché qui nous donne un indice […] vérifie
tout ce qui pourrait nous donner un truc à se mettre sous la dent ».

Les mesures que la course prend déjà sont reprises telles quelles. S'y ajoute
ce qu'elles ne lisent pas : le marché jusqu'à trois jours en arrière, la zone
elle-même (son âge, sa naissance, ce qu'il y a derrière elle), le régime du
marché, le flux du broker, et les autres paires. Chaque mesure se lit à la
clôture de la bougie d'entrée, jamais plus tard, et s'oriente dans le sens du
trade : positive, elle va avec lui ; négative, contre lui.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from math import floor, isfinite, log10
from statistics import median

from maxprofit.apprentissage.contacts import (
    VOISINAGE, ancien_niveau, contacts, niveau_a_atteindre)
from maxprofit.apprentissage.contexte import CHAMP_LIBRE, FENETRE, contexte
from maxprofit.apprentissage.indicateurs import indicateurs_a_l_entree
from maxprofit.apprentissage.potentiel import potentiel_a_l_entree
from maxprofit.apprentissage.rejeu_rapide import Contact, Serie
from maxprofit.strategies.criteres import criteres
from maxprofit.strategies.zones_zigzag import rythme_minutes

JOUR = 1440
TROIS_JOURS = 3 * JOUR
#: Une fenêtre se mesure si le bot y a vu au moins huit minutes sur dix.
COUVERTURE = 0.8

#: Chaque mesure, et ce qu'elle dit. « Pour » et « contre » : le trade.
MESURES: dict[str, str] = {
    # L'arrivée du prix sur la zone
    "elan_15m": "élan des 15 dernières minutes",
    "elan_30m": "élan des 30 dernières minutes",
    "mouvement_heure": "mouvement de l'heure en cours",
    "contre_max_15": "plus grosse bougie contre, en 15 min",
    "contre_max_60": "plus grosse bougie contre, en 1 h",
    "bougies_contre": "bougies contre d'affilée",
    "favorables_15": "part de bougies pour, sur 15",
    "alternances_10": "changements de couleur sur 10 bougies",
    "serie_sens": "bougies de même couleur d'affilée",
    "amplitude_serie": "chemin de cette série",
    "efficacite_15": "trajet droit sur 15 min (1 : tout droit)",
    "duree_arrivee": "minutes depuis la nouvelle résistance",
    "pente_arrivee": "vitesse de la descente vers la zone",
    "volatilite_relative": "agitation des 15 min / 5 h",
    "rythme_bougies": "taille des 3 dernières bougies / 3 d'avant",
    "saut_60": "plus grand saut de prix en 1 h",
    "position_bande": "place dans la bande de Bollinger",
    "rsi_sens": "RSI 14", "macd_sens": "MACD", "stoch_sens": "Stochastique",
    # La bougie d'entrée
    "corps_signal": "corps de la bougie d'entrée",
    "meche_rejet": "mèche de rejet de la bougie d'entrée",
    "taille_bougie": "taille de la bougie d'entrée",
    "cassure_m1": "creux d'une minute cassé, à l'entrée",
    # La zone
    "distance_niveau": "distance de l'entrée à la zone",
    "penetration_meche": "profondeur des mèches dans la zone",
    "penetration_cloture": "profondeur des clôtures dans la zone",
    "percees_zone": "percées refermées en 1 h",
    "rebond_15": "dernier rebond sur la zone",
    "depuis_contact": "bougies depuis le dernier contact",
    "touches": "bougies sur la zone",
    "contact_rang": "rang du contact",
    "contact_precedent_min": "minutes depuis le contact précédent",
    "contact_plus_profond": "va plus loin que le contact précédent",
    "rebond_sur_chute": "rebond / chute d'avant",
    "zone_age": "âge de la zone",
    "depart_creation": "force du départ à la création de la zone",
    "chute_creation": "force de l'arrivée à la création de la zone",
    "traversees_3j": "traversées de ce prix en 3 jours",
    "niveau_inverse": "ancien niveau cassé qui a changé de rôle",
    "zigzag_pivot_zone": "zone posée sur un vrai creux du ZigZag",
    "rond_zone": "distance de la zone au prix rond",
    # La place devant, et le vide derrière
    "reste_a_atteindre": "distance à la nouvelle résistance",
    "ancien_reste": "distance à l'ancienne résistance",
    "ancien_fois": "touches de l'ancienne résistance",
    "part_parcourue": "part du chemin déjà faite",
    "espace_obstacle": "place avant le prochain sommet du ZigZag",
    "obstacle_inverse": "distance au niveau cassé qui barre la route",
    "rond_devant": "distance au prix rond devant",
    "support_suivant": "distance au support suivant, derrière la zone",
    "derriere_24h": "distance de la zone au plus bas de 24 h",
    # La tendance, de l'heure à trois jours
    "elan_1h": "élan d'une heure", "tendance_h1": "élan de 3 heures closes",
    "elan_4h": "élan de 4 heures", "elan_24h": "élan de 24 heures",
    "elan_3j": "élan de 3 jours",
    "heures_pour": "heures pour, sur les 6 dernières",
    "place_1h": "place dans l'heure (0 : au plus bas)",
    "place_4h": "place dans les 4 h (0 : au plus bas)",
    "place_24h": "place dans les 24 h (0 : au plus bas)",
    "place_3j": "place dans les 3 jours (0 : au plus bas)",
    "zigzag_structure": "structure du ZigZag",
    "ecart_ema": "écart des moyennes 20 et 50",
    # Le régime : le marché suit-il ses mouvements, ou revient-il ?
    "vr5_300": "mouvements de 5 min qui continuent (1 : hasard)",
    "vr15_300": "mouvements de 15 min qui continuent (1 : hasard)",
    "persistance_60": "bougies de la couleur de la précédente, en 1 h",
    "efficacite_60": "trajet droit sur 1 h (1 : tout droit)",
    "efficacite_300": "trajet droit sur 5 h (1 : tout droit)",
    "amplitude_3j": "agitation de l'heure / 3 jours",
    "atr_pct": "agitation en % du prix",
    "zones_cassees_4h": "zones de la paire cassées en 4 h",
    "vie_zones": "durée de vie des 10 dernières zones",
    "duree_rebond": "durée des rebonds précédents",
    "amplitude_rebond": "taille des rebonds précédents",
    "rythme_zigzag": "durée des vagues du ZigZag",
    # Le flux du broker
    "activite_5": "ticks des 5 min / de l'heure",
    "ticks_60": "ticks par minute",
    "payout": "payout", "payout_remonte": "payout remonté depuis 1 h",
    "payout_stable": "minutes depuis le changement de payout",
    "week_end": "week-end",
}


def _il_y_a(s: Serie, e: int, minutes: int) -> float | None:
    """La clôture d'il y a tant de minutes ; à défaut, la dernière des dix
    minutes d'avant."""
    t = s.ts[e] - 60 * minutes
    k = bisect_right(s.ts, t, 0, e + 1) - 1
    return s.c[k] if k >= 0 and t - s.ts[k] <= 600 else None


def _depuis(s: Serie, e: int, minutes: int) -> int | None:
    """La première bougie des `minutes` dernières, si le bot en a assez vu."""
    d = bisect_left(s.ts, s.ts[e] - 60 * (minutes - 1), 0, e + 1)
    return d if e + 1 - d >= COUVERTURE * minutes else None


def _pas_rond(prix: float) -> float:
    """L'écart entre deux prix ronds : 0,005 pour l'euro-dollar, 0,5 pour le
    dollar-yen."""
    return 5 * 10.0 ** (floor(log10(max(prix, 1.0))) - 3)


def _variances(c: Sequence[float], q: int) -> float | None:
    """La variance des mouvements de `q` minutes sur `q` fois celle d'une
    minute : au-dessus de 1, le marché suit ses mouvements ; au-dessous, il
    revient sur ses pas."""
    une = [b - a for a, b in zip(c, c[1:])]
    plusieurs = [b - a for a, b in zip(c, c[q:])]
    v1 = sum(r * r for r in une) / len(une) if une else 0.0
    if not v1 or not plusieurs:
        return None
    return sum(r * r for r in plusieurs) / len(plusieurs) / (q * v1)


def _droite(c: Sequence[float]) -> float | None:
    """Le chemin net sur le chemin parcouru : 1, une ligne droite."""
    total = sum(abs(b - a) for a, b in zip(c, c[1:]))
    return abs(c[-1] - c[0]) / total if total else None


def mesures(s: Serie, x: Contact, e: int,
            payouts: Sequence[tuple[int, float]] = (),
            cassees: Sequence[tuple[int, int]] = ()
            ) -> tuple[dict[str, float], float, float | None, float | None]:
    """(mesures, amplitude, nouvelle résistance, ancienne) du contact `x`, à
    la clôture de sa bougie d'entrée `e`. `payouts` : (instant, %) de chaque
    changement ; `cassees` : (rupture, création) des zones, dans l'ordre."""
    call, sens = x.call, 1 if x.call else -1
    fen = s.bougies(e + 1 - FENETRE, e + 1)
    dernier = len(fen) - 1
    m = contexte(fen, call, {"niveau": x.niveau, "touches": x.touches,
                             "entrees_deja_offertes": x.offertes})
    m.update(criteres(fen, call, x.niveau))
    m.update(indicateurs_a_l_entree(fen, dernier, call))
    p = potentiel_a_l_entree(fen, dernier - (e - x.i), dernier, call,
                             x.niveau)
    m.update((k, p[k]) for k in ("percees_zone", "duree_rebond",
                                 "amplitude_rebond") if k in p)
    if "stoch_k" in p:
        m["stoch_sens"] = p["stoch_k"] if call else 100 - p["stoch_k"]
    if "ecart_ema_pct" in p:
        m["ecart_ema"] = p["ecart_ema_pct"] * sens
    rythme = rythme_minutes(fen)
    if rythme is not None:
        m["rythme_zigzag"] = rythme

    a = sum(b.high - b.low for b in fen[-60:]) / len(fen[-60:]) or 1e-12
    close = s.c[e]
    fin = e + 1
    # Le nouveau niveau, l'ancien, et le premier derrière la zone.
    nouveau = niveau_a_atteindre(
        fen, call, contacts(fen, call, x.niveau, a), a)
    ancien = ancien_niveau(fen, call, close if nouveau is None else nouveau, a)
    derriere = ancien_niveau(fen, not call, x.niveau, a)
    m["ancien_reste"] = (abs(ancien.prix - close) / a if ancien
                         else CHAMP_LIBRE)
    m["ancien_fois"] = float(ancien.fois) if ancien else 0.0
    m["support_suivant"] = (abs(derriere.prix - x.niveau) / a if derriere
                            else CHAMP_LIBRE)
    if nouveau is not None:
        loin = s.haut if call else s.bas
        depart = next(k for k in range(e, -1, -1) if loin[k] == nouveau)
        duree = (s.ts[e] - s.ts[depart]) / 60
        m["duree_arrivee"] = duree
        m["pente_arrivee"] = abs(nouveau - x.niveau) / a / max(1.0, duree)

    # La zone : son âge, sa naissance, et ce prix avant elle.
    n0 = x.creation
    m["zone_age"] = (s.ts[e] - s.ts[n0]) / 60
    apres = slice(n0 + 1, n0 + 1 + VOISINAGE)
    avant = slice(max(0, n0 - VOISINAGE), n0)
    if call:
        m["depart_creation"] = (max(s.h[apres]) - x.niveau) / a
        m["chute_creation"] = (max(s.h[avant]) - x.niveau) / a
    else:
        m["depart_creation"] = (x.niveau - min(s.l[apres])) / a
        m["chute_creation"] = (x.niveau - min(s.l[avant])) / a
    pas = _pas_rond(close)
    m["rond_zone"] = abs(x.niveau - round(x.niveau / pas) * pas) / a
    m["rond_devant"] = ((pas - close % pas) if call else close % pas) / a

    # L'arrivée : la plus grosse bougie contre, et les sauts.
    contre = [(o - c) * sens / a for o, c in zip(s.o[max(0, fin - 60):fin],
                                                 s.c[max(0, fin - 60):fin])]
    m["contre_max_15"] = max(0.0, *contre[-15:])
    m["contre_max_60"] = max(0.0, *contre)
    d = max(1, fin - 60)
    m["saut_60"] = max(abs(o - c) for o, c in zip(s.o[d:fin],
                                                  s.c[d - 1:fin - 1])) / a

    # Le passé plus loin que la fenêtre de la stratégie.
    for nom, minutes in (("elan_1h", 60), ("elan_4h", 240),
                         ("elan_24h", JOUR), ("elan_3j", TROIS_JOURS)):
        alors = _il_y_a(s, e, minutes)
        if alors is not None:
            m[nom] = (close - alors) * sens / a
    for nom, minutes in (("1h", 60), ("4h", 240), ("24h", JOUR),
                         ("3j", TROIS_JOURS)):
        d = _depuis(s, e, minutes)
        if d is None:
            continue
        haut, bas = max(s.h[d:fin]), min(s.l[d:fin])
        if haut > bas:
            m[f"place_{nom}"] = ((close - bas) if call else (haut - close)) \
                / (haut - bas)
        if nom == "24h":
            m["derriere_24h"] = ((x.niveau - bas) if call
                                 else (haut - x.niveau)) / a
        if nom == "3j":
            m["amplitude_3j"] = a * (fin - d) / (
                (sum(s.h[d:fin]) - sum(s.l[d:fin])) or 1e-12)
            cotes = [c > x.niveau for c in s.c[d:max(d, n0 - VOISINAGE)]]
            m["traversees_3j"] = float(sum(
                1 for u, v in zip(cotes, cotes[1:]) if u != v))
    heure = (s.ts[e] + 60) // 3600 * 60 - (s.ts[e] + 60) // 60
    fermetures = [_il_y_a(s, e, 3600 * q // 60 - heure) for q in range(7)]
    if None not in fermetures:
        m["heures_pour"] = float(sum(
            (b - v) * sens > 0 for v, b in zip(fermetures[1:], fermetures)))

    # Le régime.
    clotures = s.c[max(0, fin - 301):fin]
    for q in (5, 15):
        v = _variances(clotures, q)
        if v is not None:
            m[f"vr{q}_300"] = v
    for n in (15, 60, 300):
        v = _droite(clotures[-n - 1:])
        if v is not None:
            m[f"efficacite_{n}"] = v
    couleurs = [(c > o) - (c < o) for o, c in zip(s.o[max(0, fin - 60):fin],
                                                  s.c[max(0, fin - 60):fin])]
    suites = [u == v for u, v in zip(couleurs, couleurs[1:]) if u and v]
    if suites:
        m["persistance_60"] = sum(suites) / len(suites)
    vues = bisect_right(cassees, (e, len(s)))
    m["zones_cassees_4h"] = float(sum(
        1 for r, _ in cassees[max(0, vues - 60):vues]
        if s.ts[e] - s.ts[r] < 4 * 3600))
    if vues >= 5:
        m["vie_zones"] = median((s.ts[r] - s.ts[c]) / 60
                                for r, c in cassees[max(0, vues - 10):vues])

    # Le flux.
    ticks = s.n[max(0, fin - 60):fin]
    m["ticks_60"] = sum(ticks) / len(ticks)
    if m["ticks_60"]:
        m["activite_5"] = sum(ticks[-5:]) / len(ticks[-5:]) / m["ticks_60"]
    entree = s.ts[e] + 60
    k = bisect_right(payouts, (entree, 1e9)) - 1
    if k >= 0:
        depuis, m["payout"] = payouts[k]
        m["payout_stable"] = min(JOUR, (entree - depuis) / 60)
        d = max(0, bisect_right(payouts, (entree - 3600, 1e9)) - 1)
        m["payout_remonte"] = m["payout"] - min(
            pct for _, pct in payouts[d:k + 1])
    m["week_end"] = float((entree // 86400 + 3) % 7 >= 5)
    return ({k: float(v) for k, v in m.items()
             if k in MESURES and isfinite(v)}, a, nouveau,
            ancien.prix if ancien else None)
