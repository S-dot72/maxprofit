"""
Le contexte d'un signal : ce qu'un trader regarde avant d'entrer.

Calculé sur la MÊME fenêtre de bougies que celle que la stratégie a vue, au
moment de la décision, et jamais recalculé après coup (SPEC §3.1) : c'est ce
qui rend identiques le contexte d'un signal rejoué et celui d'un signal réel.

Chaque grandeur est ORIENTÉE dans le sens du trade : positive, elle va dans
son sens ; négative, contre lui. Une même règle vaut donc pour un CALL et un
PUT. Les mouvements sont exprimés en AMPLITUDES M1 moyennes, pour qu'une règle
apprise sur EURUSD veuille dire la même chose sur USDJPY.
"""

from __future__ import annotations

import statistics
from typing import Mapping, Sequence

from maxprofit.apprentissage.contacts import mesures_des_contacts
from maxprofit.core.types import Candle

#: `espace_obstacle` quand aucun sommet (achat) ou creux (vente) confirmé ne
#: barre la route : le champ est libre.
CHAMP_LIBRE = 99.0

#: Ce qui est mesuré, et comment le dire à un humain.
LIBELLES: dict[str, str] = {
    "heure_utc": "heure (UTC)",
    "tendance_h1": "tendance des 3 dernières heures dans le sens du trade",
    "elan_15m": "élan des 15 dernières minutes dans le sens du trade",
    "elan_30m": "élan des 30 dernières minutes dans le sens du trade",
    # ⚠ Ce que la stratégie NE VOIT PAS : sa tendance H1 ne lit que des
    # heures closes. Une chute de 1 % en vingt minutes dans l'heure en cours
    # (AUD/CAD, 2026-09-30, 21:16-21:36 UTC-4) lui est invisible, et elle
    # achète le rebond sur zone en la croyant dans le sens de la tendance.
    "mouvement_heure": "mouvement depuis le début de l'heure en cours "
                       "dans le sens du trade",
    "volatilite_relative": "volatilité des 15 dernières minutes / habituelle",
    "bougies_contre": "bougies consécutives contre le trade",
    "corps_signal": "corps de la bougie de signal (part de son amplitude)",
    "meche_rejet": "mèche de rejet de la bougie de signal",
    "position_bande": "position dans la bande de Bollinger (sens du trade)",
    # Mesurée À L'ENTRÉE (en direct, et au rejeu de la confirmation M1) :
    # c'est l'« entrée tardive » — CALL GBPUSD du 08/10 pris 5 amplitudes
    # au-dessus du support, une fois le rebond déjà consommé.
    "distance_niveau": "distance de l'entrée à la zone",
    # La fatigue de la zone, demandée le 08/10 (GBPAUD, 3e touche d'un
    # ancien plafond) : « sur les 15 dernières bougies, seulement 4 vertes,
    # les vendeurs ont le momentum » et « la précédente impulsion est
    # faible, celle qui suit sera encore plus faible ».
    "favorables_15": "part des 15 dernières bougies dans le sens du trade",
    "rebond_15": "plus fort rebond depuis la zone sur les 15 bougies "
                 "précédentes",
    # Les SÉQUENCES de bougies, demandées le 08/10 comme dimension à part
    # entière : la persistance (« après 5 vertes, la 6e ? »), l'amplitude de
    # la série, son rythme (accélère ou s'essouffle), et l'alternance.
    "serie_sens": "bougies consécutives de même couleur jusqu'à l'entrée "
                  "(+ dans le sens du trade, − contre)",
    "amplitude_serie": "chemin parcouru par cette série dans le sens du "
                       "trade",
    "rythme_bougies": "taille des 3 dernières bougies / des 3 précédentes",
    "alternances_10": "changements de couleur sur les 10 dernières bougies",
    # EXP-020, demandée le 10/10 (CALL CADJPY pris à 117,239 sur un
    # support à 117,019, près des sommets précédents) : la QUALITÉ DU PRIX
    # D'ENTRÉE, au-delà de la seule distance à la zone.
    "taille_bougie": "taille de la bougie d'entrée / médiane des 15 "
                     "précédentes",
    "espace_obstacle": "place jusqu'au prochain sommet (achat) ou creux "
                       "(vente) confirmé du ZigZag",
    "part_parcourue": "part du chemin zone → prochain sommet/creux déjà "
                      "parcourue à l'entrée",
    "depuis_contact": "bougies écoulées depuis le dernier contact avec la "
                      "zone",
    "touches": "touches de la zone",
    "entrees_deja_offertes": "entrées déjà offertes par la zone",
    "penetration_meche": "profondeur des mèches au-delà de la zone sur les "
                         "15 dernières bougies (+ = zone traversée)",
    "penetration_cloture": "profondeur des clôtures au-delà de la zone sur "
                           "les 15 dernières bougies (+ = clôture au-delà)",
}

#: Les caractéristiques apprises. `heure_utc` se découpe en tranches, les
#: autres en quantiles.
CARACTERISTIQUES: tuple[str, ...] = tuple(LIBELLES)

#: Demandées le 20/12 (« Ajouter la pénétration ») : la profondeur de
#: pénétration dans la zone, par les mèches et par les clôtures. Une mèche
#: au-delà et des clôtures restées en deçà, c'est un rejet ; une clôture
#: au-delà puis un retour, une réintégration.
#:
#: ⚠ EN OBSERVATION : mesurées sur chaque signal, rejouées, montrées par
#: tiers dans /lecons et dans les autopsies, mais JAMAIS appliquées. Une
#: tranche qui perdrait de façon établie reste CANDIDATE. La leçon est une
#: marque en étude jusqu'à son regard (100 ordres marqués ou le 31/12) :
#: une nouvelle leçon venue d'ici changerait ce qu'elle mesure en cours de
#: route. À rendre éligibles après le regard, sur décision de l'utilisateur.
EN_OBSERVATION: tuple[str, ...] = ("penetration_meche",
                                   "penetration_cloture")

#: Bougies sur lesquelles le contexte est mesuré, en rejeu comme en direct.
FENETRE = 300


def _moyenne(valeurs: Sequence[float]) -> float:
    return sum(valeurs) / len(valeurs) if valeurs else 0.0


def contexte(bougies: Sequence[Candle], call: bool,
             features_signal: Mapping[str, float] | None = None
             ) -> dict[str, float]:
    """Le contexte du signal pris à la clôture de `bougies[-1]`."""
    # ⚠ UNE FENÊTRE FIXE. Le rejeu passe au plus `lookback` + 1 bougies, la
    # course parfois davantage : sans cette coupe, « volatilité habituelle »
    # ne serait pas mesurée sur la même durée, et une leçon apprise en rejeu
    # ne voudrait plus dire la même chose en direct.
    bougies = bougies[-FENETRE:]
    if len(bougies) < 20:
        return {}
    sens = 1.0 if call else -1.0
    der = bougies[-1]
    amplitude = _moyenne([c.high - c.low for c in bougies[-60:]]) or 1e-12

    # Les heures CLOSES seulement, comme la stratégie : l'heure en cours
    # n'a pas encore de clôture.
    fermetures: dict[int, float] = {}
    for c in bougies:
        fermetures[c.ts_sec // 3600] = c.close
    heures = sorted(fermetures)[:-1]
    tendance = 0.0
    if len(heures) >= 4:
        tendance = (fermetures[heures[-1]] - fermetures[heures[-4]]) * sens
    heure_en_cours = 0.0
    if heures:
        heure_en_cours = (der.close - fermetures[heures[-1]]) * sens
    il_y_a_30 = bougies[-31].close if len(bougies) >= 31 else bougies[0].close

    il_y_a_15 = bougies[-16].close if len(bougies) >= 16 else bougies[0].close
    contre = 0
    for c in reversed(bougies):
        if (c.close - c.open) * sens < 0:
            contre += 1
        else:
            break
    etendue = der.high - der.low
    if etendue > 0:
        corps = abs(der.close - der.open) / etendue
        meche = ((min(der.open, der.close) - der.low) if call
                 else (der.high - max(der.open, der.close))) / etendue
    else:
        corps = meche = 0.0
    closes = [c.close for c in bougies[-20:]]
    ecart = statistics.pstdev(closes)
    bande = ((der.close - _moyenne(closes)) / (2 * ecart) * sens
             if ecart > 0 else 0.0)

    ctx = {
        "heure_utc": float(((der.ts_sec + 60) // 3600) % 24),
        "tendance_h1": tendance / amplitude,
        "elan_15m": (der.close - il_y_a_15) * sens / amplitude,
        "elan_30m": (der.close - il_y_a_30) * sens / amplitude,
        "mouvement_heure": heure_en_cours / amplitude,
        "volatilite_relative": (
            _moyenne([c.high - c.low for c in bougies[-15:]])
            / (_moyenne([c.high - c.low for c in bougies]) or 1e-12)),
        "bougies_contre": float(contre),
        "corps_signal": corps,
        "meche_rejet": meche,
        "position_bande": bande,
    }
    # La série en cours : bougies consécutives de même couleur, la dernière
    # comprise. Une bougie sans corps l'interrompt.
    couleur = (der.close > der.open) - (der.close < der.open)
    serie, debut = 0, der
    if couleur:
        for c in reversed(bougies):
            if (c.close > c.open) - (c.close < c.open) != couleur:
                break
            serie += 1
            debut = c
    ctx["serie_sens"] = float(serie * couleur * (1 if call else -1))
    ctx["amplitude_serie"] = ((der.close - debut.open) * sens / amplitude
                              if serie else 0.0)
    if len(bougies) >= 6:
        recentes = _moyenne([c.high - c.low for c in bougies[-3:]])
        avant = _moyenne([c.high - c.low for c in bougies[-6:-3]])
        ctx["rythme_bougies"] = recentes / avant if avant > 0 else 1.0
    dix = [(c.close > c.open) - (c.close < c.open) for c in bougies[-10:]]
    ctx["alternances_10"] = float(sum(
        1 for a, b in zip(dix, dix[1:]) if a and b and a != b))
    precedentes = sorted(c.high - c.low for c in bougies[-16:-1])
    if precedentes:
        mediane = precedentes[len(precedentes) // 2]
        ctx["taille_bougie"] = ((der.high - der.low) / mediane
                                if mediane > 0 else 1.0)
    obstacle = _prochain_pivot(bougies, call, der.close)
    ctx["espace_obstacle"] = (abs(obstacle - der.close) / amplitude
                              if obstacle is not None else CHAMP_LIBRE)
    quinze = bougies[-15:]
    ctx["favorables_15"] = sum(
        1 for c in quinze if (c.close - c.open) * sens > 0) / len(quinze)
    f = features_signal or {}
    if "niveau" in f:
        niveau = float(f["niveau"])
        ctx["distance_niveau"] = (der.close - niveau) * sens / amplitude
        # Jusqu'où le prix s'est éloigné de la zone, dans le sens du trade,
        # AVANT la bougie d'entrée : un rebond qui ne décolle pas est une
        # zone qui fatigue.
        avant = bougies[-16:-1]
        if avant:
            loin = (max(c.high for c in avant) - niveau if call
                    else niveau - min(c.low for c in avant))
            ctx["rebond_15"] = max(0.0, loin) / amplitude
        if obstacle is not None and (obstacle - niveau) * sens > 0:
            ctx["part_parcourue"] = ((der.close - niveau) * sens
                                     / ((obstacle - niveau) * sens))
        # Le dernier contact : une bougie venue à moins d'un quart
        # d'amplitude de la zone (par le bas pour un support, par le haut
        # pour une résistance). 60 si aucune dans l'heure.
        contact = 60
        for k, c in enumerate(reversed(bougies[-61:])):
            if (call and c.low <= niveau + 0.25 * amplitude) or \
                    (not call and c.high >= niveau - 0.25 * amplitude):
                contact = k
                break
        ctx["depuis_contact"] = float(contact)
        # La profondeur de pénétration : jusqu'où le prix est passé au-delà
        # de la zone (sous un support, au-dessus d'une résistance) sur les
        # 15 dernières bougies, bougie de signal comprise. Positive : la zone
        # a été traversée de tant d'amplitudes ; négative : le prix s'est
        # arrêté avant. D'abord par les mèches, puis par les clôtures.
        if call:
            meches = niveau - min(c.low for c in quinze)
            clotures = niveau - min(c.close for c in quinze)
        else:
            meches = max(c.high for c in quinze) - niveau
            clotures = max(c.close for c in quinze) - niveau
        ctx["penetration_meche"] = meches / amplitude
        ctx["penetration_cloture"] = clotures / amplitude
        # Les contacts vus sur le graphique, et le niveau à atteindre
        # (demandés le 27/12). Hors de `CARACTERISTIQUES` : les leçons ne les
        # voient pas.
        ctx.update(mesures_des_contacts(bougies, call, niveau, amplitude))
    for nom in ("touches", "entrees_deja_offertes"):
        if nom in f:
            ctx[nom] = float(f[nom])
    cassure = cassure_m1(bougies, call)
    if cassure is not None:
        ctx["cassure_m1"] = cassure
    # EN OBSERVATION depuis le 27/12 (« tu peux noter la piste »), jamais
    # appliqué : la distance à l'extrême des 4 dernières heures côté zone (au
    # plus bas pour un achat, au plus haut pour une vente), en amplitudes.
    # Au-delà de 10, 27 % de pertes franches contre 20 % au rejeu d'oct.-nov.
    # et de décembre ; pas en sept.-oct. À trancher sur les ordres à venir.
    quatre_h = bougies[-240:]
    if len(quatre_h) >= 200:
        extreme = (min(c.low for c in quatre_h) if call
                   else max(c.high for c in quatre_h))
        ctx["recul_extreme_4h"] = (der.close - extreme) * sens / amplitude
    return {k: round(v, 4) for k, v in ctx.items()}


def marche_coince(bougies: Sequence[Candle]) -> float | None:
    """Le « marché coincé » des vidéos du 27/12 (vendeur, acheteur, vendeur,
    acheteur : le trader reste dehors). 1.0 si les 4 dernières bougies
    alternent de couleur, 0.0 sinon ; None s'il manque une des 4 minutes.

    EN OBSERVATION, jamais appliqué : au rejeu, piste B (englobante attendue)
    52,7 % quand coincé (74) contre 60,0 % sinon, et nos zones 49,9 % contre
    52,2 %, dans le même sens sur les trois périodes ; pas encore significatif.
    """
    q = list(bougies[-4:])
    if len(q) < 4 or any(b.ts_sec - a.ts_sec != 60 for a, b in zip(q, q[1:])):
        return None
    couleurs = [(c.close > c.open) - (c.close < c.open) for c in q]
    return float(all(a * b == -1 for a, b in zip(couleurs, couleurs[1:])))


def lecture_du_marche(bougies: Sequence[Candle], call: bool
                      ) -> tuple[bool, bool]:
    """Ce qu'un trader lit sur les 100 dernières minutes CONTRE ce trade,
    demandé le 27/12 (« lower high et lower low […] il a cassé l'ancien
    support, il a fait un retest, les vendeurs l'ont rejeté avec une
    englobante »). Pour un achat ; en miroir pour une vente. Rend :

    - la tendance contraire : dernier sommet sous le précédent, et le prix
      passe sous le dernier creux ;
    - le support cassé, retesté par dessous, puis rejeté par une bougie
      baissière plus grande que la haussière d'avant, sans être repris.

    Un sommet ou un creux dépasse les 5 bougies de chaque côté. Hors de
    `CARACTERISTIQUES` : les leçons ne le voient pas.
    """
    # Tout est lu dans le sens d'un achat : une vente se lit prix retournés.
    q = [(b.open, b.high, b.low, b.close) if call
         else (-b.open, -b.low, -b.high, -b.close) for b in bougies[-100:]]
    n, k = len(q), 5
    if n < 2 * k + 1:
        return False, False
    amplitude = _moyenne([h - l for _, h, l, _ in q[-60:]]) or 1e-12

    def autour(i):
        return (q[j] for j in range(i - k, i + k + 1) if j != i)
    sommets = [q[i][1] for i in range(k, n - k)
               if all(q[i][1] > x[1] for x in autour(i))]
    creux = [i for i in range(k, n - k)
             if all(q[i][2] < x[2] for x in autour(i))]
    tendance = (len(sommets) >= 2 and sommets[-1] < sommets[-2]
                and bool(creux)
                and min(x[2] for x in q[-3:]) < q[creux[-1]][2])
    return tendance, any(_casse_puis_rejete(q, i + k + 1, q[i][2], amplitude)
                         for i in creux)


def _casse_puis_rejete(q, debut: int, support: float,
                       amplitude: float) -> bool:
    """Vrai si `support`, cassé en clôture à partir de `debut`, a été retesté
    puis rejeté, et que le prix est encore sous la clôture du rejet."""
    n = len(q)
    casse = next((j for j in range(debut, n) if q[j][3] < support), n)
    for r in range(casse + 1, n):
        if q[r][3] > support + 0.25 * amplitude:
            return False                     # repris : plus un support cassé
        if q[r][1] < support - 0.5 * amplitude:
            continue
        for e in range(max(r, casse + 2), min(r + 3, n)):
            corps, avant = q[e][3] - q[e][0], q[e - 1][3] - q[e - 1][0]
            if corps < 0 < avant < -corps and q[-1][3] <= q[e][3]:
                return True
    return False


def cassure_m1(bougies: Sequence[Candle], call: bool) -> float | None:
    """1.0 si la touche casse le dernier creux d'une minute (sommet pour une
    vente) ET que la bougie de signal clôture au-delà ; 0.0 sinon (pas de
    nouveau creux, ou balayage : clôture revenue). None sans creux confirmé.

    Demandé le 27/12 (« un creux nouveau sur timeframe 1 minute »). Sur les
    zones de la stratégie, à 15 min : 50,3 % contre 54,1 % au rejeu du 14/10
    au 26/11, 46,6 % contre 52,3 % sur nos ordres, et 47,7 % contre 53,7 %
    hors échantillon (20-27/12, hypothèse fixée avant). Hors des zones, le
    même motif reste à 50 %. Hors de `CARACTERISTIQUES` : les leçons ne le
    voient pas ; la lecture du marché la compte (`plan_demo.signes_contraires`).
    """
    n = len(bougies)
    if n < 70:
        return None
    # « bas » dans le sens de la zone : le plus bas pour un achat, le plus
    # haut (en négatif) pour une vente.
    bas = (lambda c: c.low) if call else (lambda c: -c.high)
    creux = None
    # Dernier fractal de 5 bougies confirmé AVANT la touche (3 dernières).
    for i in range(n - 6, n - 60, -1):
        if all(bas(bougies[i]) < bas(bougies[j])
               for j in (i - 2, i - 1, i + 1, i + 2)):
            creux = bas(bougies[i])
            break
    if creux is None:
        return None
    touche = min(bas(c) for c in bougies[-3:])
    cloture = bougies[-1].close if call else -bougies[-1].close
    return 1.0 if touche < creux and cloture <= creux else 0.0


def _prochain_pivot(bougies: Sequence[Candle], call: bool,
                    prix: float) -> float | None:
    """Le sommet (achat) ou le creux (vente) CONFIRMÉ du ZigZag le plus
    proche, au-delà du prix d'entrée : l'obstacle que le trade doit
    franchir. `None` si aucun ne barre la route. Causal : un pivot n'existe
    qu'une fois confirmé par les bougies vues."""
    from maxprofit.strategies.zones_zigzag import pivots
    try:
        liste = pivots(list(bougies))
    except Exception:                             # noqa: BLE001
        return None
    if call:
        devant = [p.price for p in liste
                  if p.kind.name == "HAUT" and p.price > prix]
        return min(devant) if devant else None
    devant = [p.price for p in liste
              if p.kind.name != "HAUT" and p.price < prix]
    return max(devant) if devant else None
