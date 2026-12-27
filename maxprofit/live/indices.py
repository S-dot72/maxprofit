"""
/indices : ce que le passé du marché disait avant les pertes parties à
l'opposé, l'entrée du mode strict (l'englobante) rejouée sur toutes les
données, et l'échéance qu'il faut pour atteindre la nouvelle résistance.
RECHERCHE ISOLÉE, LECTURE SEULE.

Protocole figé : `docs/preinscription_indices.json`. Mesures, seuils et
épreuves datent d'avant la moindre donnée réelle ; l'entrée rejouée et les
bases lues ont été corrigées après une première passe (« amendement »). La
passe refuse de tourner si `PARAMETRES` ne donnent plus son empreinte.

Une seule lecture des bougies M1 et des payouts, une paire à la fois, sur
toutes les bases qui répondent. Chaque contact de zone que la stratégie retient
est retrouvé (`rejeu_rapide`), entré comme la course entre, mesuré à cet
instant (`passe`), puis suivi une heure. La première moitié des jours cherche,
la seconde vérifie. Rien n'est écrit en base, aucun ordre ; la course ne lit
rien d'ici.
"""

from __future__ import annotations

import html
import io
import json
import logging
import math
import time
from array import array
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import (
    Callable, Iterable, Iterator, Mapping, Sequence)
from dataclasses import dataclass
from heapq import nsmallest
from itertools import repeat
from statistics import fmean
from typing import Any

from maxprofit.apprentissage import distance
from maxprofit.apprentissage import etude_micro as em
from maxprofit.apprentissage import passe
from maxprofit.apprentissage.contexte import cassure_m1
from maxprofit.apprentissage.rejeu_rapide import (
    Contact, Serie, contacts_jouables)
from maxprofit.core import memoire
from maxprofit.live import engulfing as en
from maxprofit.live.etude3 import ConnexionTracee, etat_lecture_seule
from maxprofit.live.selection3 import PAYOUT_AVANT, PAYOUTS_DU_JOUR

log = logging.getLogger(__name__)

PARAMETRES: dict[str, Any] = json.loads(r"""
{
  "objet": "Quand un trade part complètement à l'opposé de ce qui était prévu, le passé du marché le disait-il ? L'entrée du mode strict (l'englobante) bat-elle le hasard ? Et quelle échéance faut-il pour atteindre la nouvelle résistance ?",
  "demande": "27/12 : « selon toi pour atteindre la nouvelle résistance quel temps d'échéance choisirais-tu ? pour les trades dans lesquels on perd là où le marché part complètement à l'opposé de ce qu'on avait prévu il faut vérifier s'il n'y a pas un truc dans le passé du marché qui nous donne un indice sur ça, vérifie tout ce qui pourrait nous donner un truc à se mettre sous la dent. Il faut qu'on arrive à battre le hasard de ce marché binaire »",
  "donnees": {
    "bougies": "candles M1 complètes et payouts, sur toutes les bases déclarées qui répondent, les pleines comprises ; chaque jour de chaque paire est lu sur celle qui en a le plus de lignes ; aucun tick",
    "paires": "toutes les paires qui ont des bougies M1 dans la période",
    "debut_utc": "2026-10-06T00:00:00Z",
    "fin": "début du jour UTC du lancement : seuls des jours complets sont lus"
  },
  "population": {
    "contact": "chaque contact de zone que ZoneH1 retient (fenêtre entière, zone vivante déjà touchée une fois, trois entrées au plus, garde de calibration), entré comme la course entre (`plan_demo._confirmer_en_m1`, selon son réglage CONFIRMATION_M1 : à « 0 », dès la clôture de la bougie du signal), avec sa clôture 15 minutes après l'entrée",
    "joue": "ceux qui vont dans le sens de la tendance H1 : les signaux de la course",
    "tous": "les autres comptent aussi : deux fois plus de cas pour chercher"
  },
  "issues": {
    "net": "chemin du prix 15 minutes après l'entrée, orienté dans le sens du trade, en amplitudes (moyenne haut − bas des 60 bougies avant l'entrée), borné à ±4",
    "gagne": "net > 0 ; une égalité n'est ni gagnée ni perdue",
    "oppose": "perte où, en 15 minutes, le prix n'est jamais allé d'une amplitude dans notre sens et est allé d'au moins 3 contre ; sa part des pertes se compare à son miroir : la part des gains où il n'est jamais allé d'une amplitude contre et est allé d'au moins 3 pour"
  },
  "moities": "la seconde moitié commence au jour où tombe le contact médian ; la première cherche, la seconde vérifie",
  "mesures": {
    "liste": [
      "elan_15m", "elan_30m", "mouvement_heure", "contre_max_15", "contre_max_60",
      "bougies_contre", "favorables_15", "alternances_10", "serie_sens",
      "amplitude_serie", "efficacite_15", "duree_arrivee", "pente_arrivee",
      "volatilite_relative", "rythme_bougies", "saut_60", "position_bande", "rsi_sens",
      "macd_sens", "stoch_sens", "corps_signal", "meche_rejet", "taille_bougie",
      "cassure_m1", "distance_niveau", "penetration_meche", "penetration_cloture",
      "percees_zone", "rebond_15", "depuis_contact", "touches", "contact_rang",
      "contact_precedent_min", "contact_plus_profond", "rebond_sur_chute", "zone_age",
      "depart_creation", "chute_creation", "traversees_3j", "niveau_inverse",
      "zigzag_pivot_zone", "rond_zone", "reste_a_atteindre", "ancien_reste",
      "ancien_fois", "part_parcourue", "espace_obstacle", "obstacle_inverse",
      "rond_devant", "support_suivant", "derriere_24h", "elan_1h", "tendance_h1",
      "elan_4h", "elan_24h", "elan_3j", "heures_pour", "place_1h", "place_4h",
      "place_24h", "place_3j", "zigzag_structure", "ecart_ema", "vr5_300", "vr15_300",
      "persistance_60", "efficacite_60", "efficacite_300", "amplitude_3j", "atr_pct",
      "zones_cassees_4h", "vie_zones", "duree_rebond", "amplitude_rebond",
      "rythme_zigzag", "activite_5", "ticks_60", "payout", "payout_remonte",
      "payout_stable", "week_end", "cassure_au_signal", "englobante", "dernier_net",
      "nets_24h", "n_24h", "nets_paire", "nets_2h_tous", "meme_moment", "devises_15",
      "devises_60"
    ],
    "origine": "les mesures que la course prend déjà, celles de `apprentissage/passe.py` (jusqu'à trois jours en arrière), et celles qui croisent toutes les paires",
    "causales": "chacune se lit à la clôture de la bougie d'entrée ; un résultat passé n'entre que 15 minutes après son entrée",
    "sans_heure": "aucune mesure de l'heure du jour, aucune ventilation par heure ni par paire (la confirmation EURJPY 22 h reste aveugle)"
  },
  "epreuves": "partout, erreur type la plus grande des deux, par blocs paire × jour et par jours ; p unilatérale de Student, à autant de degrés de liberté que de jours, moins un",
  "indices": {
    "tranches": "les tiers de la mesure sur la première moitié, ou ses valeurs s'il y en a quatre au plus ; au moins 5 % des contacts chacune",
    "choix": "la tranche au net moyen le plus bas de la première moitié",
    "test": "sur la seconde moitié, net moyen de cette tranche moins celui des autres contacts",
    "retenue": "Benjamini-Hochberg à 10 % sur toutes les mesures testées"
  },
  "ensemble": {
    "note": "régression linéaire pénalisée du net sur toutes les mesures centrées, réduites et bornées à ±3 (absente : 0), apprise sur la première moitié ; pénalité choisie parmi 0,1 ; 0,3 ; 1 ; 3 ; 10 ; 30 fois le nombre de cas par validation croisée sur cinq groupes de jours",
    "ressemblance": "net moyen des 50 graphiques passés les plus proches (90 minutes avant l'entrée, en 18 points, en amplitudes, orientés) parmi les 6 000 derniers contacts au résultat déjà connu",
    "test": "sur la seconde moitié : le tiers le mieux noté joué, et le tiers le moins bien noté joué à l'envers, chacun contre 52,0833 % ; Benjamini-Hochberg à 10 % sur les quatre"
  },
  "mode_strict": {
    "entree": "la règle décidée le 27/12 (`plan_demo._confirmer_en_m1`, sans effet quand la course entre dès le signal) : la bougie du signal n'est pas une cassure M1, puis une englobante M1 dans le sens du trade parmi les trois bougies suivantes ; un nouveau signal prend la place de celui qui attend",
    "annonce": "59,3 %, 58,8 % et 58,4 % au rejeu qui l'a fait adopter (sept.-oct., 14/10-26/11, 06-27/12)",
    "test": "taux de gain à 15 minutes contre 52,0833 % sur toute la période, pour les signaux de la course et, à part, pour les contacts contre la tendance H1 qu'elle ne joue pas ; Benjamini-Hochberg à 10 % sur les deux"
  },
  "echeances": {
    "minutes": [5, 10, 15, 20, 30, 45, 60],
    "classes": "distance de l'entrée à la nouvelle résistance, en amplitudes : moins de 1,7 ; de 1,7 à 2,5 ; de 2,5 à 4 ; 4 et plus ; aucune",
    "mesure": "part des contacts qui touchent la nouvelle résistance avant chaque échéance, et taux de gain à chaque échéance",
    "adaptee": "15 minutes jusqu'à 1,7 amplitude, 30 minutes jusqu'à 2,5, 60 minutes au-delà ou sans résistance : le temps qu'il faut à une marche au hasard pour une chance sur deux de toucher (15, 31 et 77 minutes à 1,7, 2,5 et 4 amplitudes)",
    "courte": "5 minutes jusqu'à 1,7 amplitude, 10 minutes jusqu'à 2,5 ; au-delà ou sans résistance, 15 minutes comme aujourd'hui : ces contacts-là n'entrent pas dans l'épreuve",
    "origine_de_la_courte": "ajoutée le 27/12 devant un trade montré par l'utilisateur, avant d'avoir lu le moindre résultat réel : « le temps d'expiration devait être plus court vu la proximité de la résistance par rapport au point d'entrée du trade » ; le prix y faisait le trajet entre les deux niveaux en 3 à 6 minutes",
    "test": "sur la seconde moitié, contre 52,0833 % : l'échéance qui gagnait le plus dans la première, l'échéance adaptée, et l'échéance courte ; Benjamini-Hochberg à 10 % sur les trois. Les contacts de l'échéance courte sont aussi comptés à 15 minutes, pour comparer"
  },
  "amendement": "27/12, après une première passe sur 507 contacts des 20-26/12, dont les taux ont été lus : elle rejouait la confirmation à la bougie suivante, que la course n'attend pas, et ne lisait que les sept jours recopiés sur les bases neuves. L'entrée rejouée et les bases lues sont corrigées ; aucune mesure, aucun seuil, aucune épreuve n'a changé",
  "interdits": [
    "lecture seule : aucune écriture en base, sortie en CSV seulement",
    "aucun appel à l'exécution des ordres, aucun changement de la course, de la collecte, de ZoneH1, des échéances ni du mode strict",
    "aucune mesure, aucun seuil ni aucun réglage ne se rechoisit après le gel",
    "un indice confirmé n'écarte aucun ordre sans la décision de l'utilisateur, et se revérifie sur des jours postérieurs au lancement"
  ]
}
""")
EMPREINTE = "2190aa991a1152e6ac81ec97b1ce9e3aa11e6b3e366eced43c3393f0b51e8665"

DEBUT = en._instant(PARAMETRES["donnees"]["debut_utc"])
ECHEANCES: tuple[int, ...] = tuple(PARAMETRES["echeances"]["minutes"])
QUINZE = ECHEANCES.index(15)
SUIVI = ECHEANCES[-1]
POINT_MORT = en.POINT_MORT
NET_MAX = 4.0
#: Une perte « à l'opposé » : jamais tant pour nous, au moins tant contre.
OPPOSE_POUR, OPPOSE_CONTRE = 1.0, 3.0
TRANCHE_MIN = 0.05
PLIS, PENALITES = 5, (0.1, 0.3, 1.0, 3.0, 10.0, 30.0)
VOISINS, BIBLIOTHEQUE = 50, 6000
MOITIE_MIN = 300
INDICES_MONTRES = 8
#: (distance maximale à la nouvelle résistance, nom, échéance courte), les
#: mêmes que /echeances ; puis l'échéance adaptée de chaque classe.
CLASSES = distance.CLASSES
ADAPTEES: tuple[int, ...] = (15, 30, 60, 60)
TOUTES, SANS_RESISTANCE = "toutes", distance.AUCUNE

#: Les mesures que `passe` ne lit pas : la bougie du signal et celle d'entrée
#: vues par le mode strict, puis celles qui croisent toutes les paires.
AJOUTEES: dict[str, str] = {
    "cassure_au_signal": "creux d'une minute cassé, au signal",
    "englobante": "bougie d'entrée englobante",
    "dernier_net": "résultat du contact d'avant sur la paire",
    "nets_24h": "résultat moyen de la paire en 24 h",
    "n_24h": "contacts de la paire en 24 h",
    "nets_paire": "résultat moyen de la paire depuis le début",
    "nets_2h_tous": "résultat moyen de toutes les paires en 2 h",
    "meme_moment": "contacts des autres paires dans les 10 min d'avant",
    "devises_15": "force des deux devises ailleurs, 15 min",
    "devises_60": "force des deux devises ailleurs, 1 h",
}
LIBELLES: dict[str, str] = passe.MESURES | AJOUTEES
CLES: tuple[str, ...] = tuple(PARAMETRES["mesures"]["liste"])
RANG = {cle: j for j, cle in enumerate(CLES)}
OUI_NON = frozenset({"cassure_m1", "cassure_au_signal", "englobante",
                     "contact_plus_profond", "niveau_inverse",
                     "zigzag_pivot_zone", "week_end"})

#: L'entrée du mode strict, à côté des réglages de `CONFIRMATION_M1`.
STRICT = "strict"
#: Ce que chaque réglage fait, pour le rapport.
ENTREES: dict[str, str] = {
    "0": "dès le signal",
    "meme": "à la bougie du signal, quand elle retourne la précédente",
    "suivante": "à la bougie suivante, quand elle retourne celle du signal",
    "2": "dans les 2 bougies suivantes, à celle qui retourne le signal",
    "3": "dans les 3 bougies suivantes, à celle qui retourne le signal"}

SQL_DU_JOUR = {
    "candles": (
        "SELECT ts_sec, open, high, low, close, tick_count FROM candles WHERE "
        "pair = ? AND tf_sec = 60 AND ts_sec >= ? AND ts_sec < ? AND "
        "complete = 1 ORDER BY ts_sec"),
    "payouts": PAYOUTS_DU_JOUR}
#: Combien de lignes chaque base a de chaque jour de chaque paire.
SQL_JOURS = {
    "candles": (
        "SELECT pair, ts_sec / 86400, COUNT(*) FROM candles WHERE tf_sec = 60 "
        "AND complete = 1 AND ts_sec >= ? AND ts_sec < ? "
        "GROUP BY pair, ts_sec / 86400"),
    "payouts": (
        "SELECT pair, ts_sec / 86400, COUNT(*) FROM payouts WHERE "
        "ts_sec >= ? AND ts_sec < ? GROUP BY pair, ts_sec / 86400")}
RESPIRATION_SEC = 0.02
_NAN = math.nan


@dataclass(slots=True)
class Cas:
    """Un contact joué : ce qu'on savait à l'entrée, et la suite."""

    paire: int
    ts: int                    # l'entrée, à la clôture de sa bougie
    call: bool
    joue: bool                 # dans le sens de la tendance H1
    strict: bool               # entrée sur l'englobante du mode strict
    prix: float
    niveau: float
    amplitude: float
    m: array                   # les mesures, dans l'ordre de CLES
    avant: array               # les 90 clôtures d'avant l'entrée
    # Après l'entrée : jamais une mesure.
    nets: array                # le chemin net à chaque échéance
    apres: array               # les 60 clôtures suivantes
    pour: float                # excursions des 15 premières minutes
    contre: float
    #: Minutes pour toucher la nouvelle résistance, l'ancienne ; négatif :
    #: pas touchée en tant de minutes suivies ; NaN : pas de résistance.
    touche: float
    touche_ancienne: float
    # Posées par l'analyse, dans la seconde moitié seulement.
    note: float = _NAN
    ressemblance: float = _NAN

    @property
    def net(self) -> float:
        return max(-NET_MAX, min(NET_MAX, self.nets[QUINZE]))

    @property
    def gagne(self) -> bool:
        return self.nets[QUINZE] > 0

    @property
    def oppose(self) -> bool:
        return self.nets[QUINZE] < 0 and self.pour < OPPOSE_POUR \
            and self.contre >= OPPOSE_CONTRE

    @property
    def tout_droit(self) -> bool:
        """Le miroir d'une perte à l'opposé."""
        return self.gagne and self.contre < OPPOSE_POUR \
            and self.pour >= OPPOSE_CONTRE

    def mesure(self, cle: str) -> float:
        return self.m[RANG[cle]]


# --------------------------------------------------------------------------- #
# La lecture, sur toutes les bases
# --------------------------------------------------------------------------- #

class Lecture:
    """Où lire chaque jour de chaque paire : sur la base qui en a le plus de
    lignes, la première nommée à égalité.

    Une base neuve n'a reçu que les sept derniers jours de la précédente ; le
    reste ne se lit que sur les anciennes, même pleines. Une base qui cesse de
    répondre est laissée de côté, et ses jours se lisent ailleurs s'ils y
    sont."""

    def __init__(self, bases: Mapping[str, Any], debut: int, fin: int) -> None:
        self.debut, self.fin = debut, fin
        self.bases = {nom: ConnexionTracee(b) for nom, b in bases.items()}
        #: Ce que la base dit de sa lecture seule, et pourquoi elle est perdue.
        self.etats: dict[str, str] = {}
        self.perdues: dict[str, str] = {}
        #: Les jours de bougies lus sur chaque base, toutes paires confondues.
        self.lus: Counter[str] = Counter()
        ou: dict[tuple[str, str, int], list[tuple[int, str]]] = \
            defaultdict(list)
        for nom, base in self.bases.items():
            self.etats[nom] = self._essayer(
                nom, lambda: etat_lecture_seule(base)) or ""
            for table, sql in SQL_JOURS.items():
                for paire, jour, n in self._demander(nom, sql, debut, fin):
                    ou[table, str(paire), int(jour)].append((int(n), nom))
        self._ou = {
            cle: [nom for _, nom in sorted(rangees, key=lambda r: -r[0])]
            for cle, rangees in ou.items()}

    @property
    def paires(self) -> list[str]:
        return sorted({p for table, p, _ in self._ou if table == "candles"})

    @property
    def jours(self) -> list[int]:
        """Ceux qui ont des bougies d'au moins une paire."""
        return sorted({j for table, _, j in self._ou if table == "candles"})

    def _essayer(self, nom: str, faire: Callable[[], Any]) -> Any:
        if nom in self.perdues:
            return None
        try:
            return faire()
        except Exception:                                # noqa: BLE001
            log.warning("/indices : la base %s ne répond plus", nom,
                        exc_info=True)
            self.perdues[nom] = "a cessé de répondre"
            if len(self.perdues) == len(self.bases):
                raise
            return None

    def _demander(self, nom: str, sql: str, *valeurs) -> list[tuple]:
        return self._essayer(nom, lambda: self.bases[nom].execute(
            sql, valeurs).fetchall()) or []

    def du_jour(self, table: str, paire: str, jour: int) -> list[tuple]:
        for nom in self._ou.get((table, paire, jour), ()):
            lignes = self._demander(nom, SQL_DU_JOUR[table], paire,
                                    jour * 86400, (jour + 1) * 86400)
            if lignes:
                self.lus[nom] += table == "candles"
                return lignes
        return []

    def payout_d_avant(self, paire: str) -> list[tuple[int, float]]:
        """Le dernier payout connu avant le premier jour, s'il y en a un."""
        connus = [(int(ts), float(pct)) for nom in self.bases
                  for ts, pct in self._demander(nom, PAYOUT_AVANT, paire,
                                                self.debut)
                  if pct is not None]
        return [max(connus)] if connus else []


# --------------------------------------------------------------------------- #
# Une paire
# --------------------------------------------------------------------------- #

def lire_la_paire(nom: str, lecture: Lecture, respirer: Callable[[], None]
                  ) -> tuple[Serie, list[tuple[int, float]]]:
    """(bougies M1, changements de payout) d'une paire, jour par jour."""
    payouts = lecture.payout_d_avant(nom)

    def bougies() -> Iterator[tuple]:
        for jour in range(lecture.debut // 86400, lecture.fin // 86400):
            for ts, *ohlc, ticks in lecture.du_jour("candles", nom, jour):
                try:
                    o, h, l, c = map(float, ohlc)
                except (TypeError, ValueError):
                    continue
                if 0 < l <= min(o, c) and max(o, c) <= h:
                    yield int(ts), o, h, l, c, int(ticks or 0)
            for ts, pct in lecture.du_jour("payouts", nom, jour):
                if pct is not None:
                    payouts.append((int(ts), float(pct)))
            respirer()
    return Serie(bougies()), payouts


def suite(s: Serie, e: int, call: bool, a: float, nouveau: float | None,
          ancien: float | None) -> dict[str, Any] | None:
    """Ce que le prix a fait après l'entrée ; `None` sans la clôture à 15
    minutes."""
    sens, prix, ts = 1 if call else -1, s.c[e], s.ts[e]
    apres = array("f", [_NAN] * SUIVI)
    k = e + 1
    while k < len(s) and s.ts[k] <= ts + 60 * SUIVI:
        apres[(s.ts[k] - ts) // 60 - 1] = (s.c[k] - prix) * sens / a
        k += 1
    nets = array("f", [apres[t - 1] for t in ECHEANCES])
    if nets[QUINZE] != nets[QUINZE]:
        return None
    #: Les minutes suivies sans un trou.
    n = next((q for q in range(SUIVI) if apres[q] != apres[q]), SUIVI)
    loin = s.h if call else s.l
    pres = s.l if call else s.h
    pour = contre = _NAN
    if n >= 15:
        pour = max(0.0, *((v - prix) * sens / a for v in loin[e + 1:e + 16]))
        contre = max(0.0, *((prix - v) * sens / a
                            for v in pres[e + 1:e + 16]))

    def minutes(niveau: float | None) -> float:
        if niveau is None:
            return _NAN
        return float(next((q for q in range(1, n + 1)
                           if (loin[e + q] - niveau) * sens >= 0), -n))
    return {"nets": nets, "apres": apres, "pour": pour, "contre": contre,
            "touche": minutes(nouveau), "touche_ancienne": minutes(ancien)}


def entrees(s: Serie, signaux: Sequence[Contact], mode: str
            ) -> Iterator[tuple[Contact, int]]:
    """(signal, bougie d'entrée), comme `plan_demo._confirmer_en_m1`. `mode` :
    un réglage de `CONFIRMATION_M1` (voir ENTREES), ou STRICT, l'englobante
    dans les trois bougies d'un signal qui n'est pas une cassure M1. Un
    nouveau signal prend la place de celui qui attend."""
    from maxprofit.live.plan_demo import (
        SANS_ATTENTE, STRICT_ENGLOBANTE_BOUGIES, englobante_m1,
        retournement_m1)
    if mode in SANS_ATTENTE:
        for x in signaux:
            precedente, bougie = s.bougies(x.i - 1, x.i + 1)
            if mode == "0" or retournement_m1(x.call, bougie, precedente):
                yield x, x.i
        return
    strict = mode == STRICT
    fenetre = (STRICT_ENGLOBANTE_BOUGIES if strict
               else 1 if mode == "suivante" else int(mode))
    dates = {x.i for x in signaux}
    prises: set[int] = set()
    for x in signaux:
        if x.i in prises or strict and cassure_au_signal(s, x) == 1.0:
            continue
        for k in range(x.i + 1, min(len(s), x.i + 1 + fenetre)):
            if s.ts[k] > s.ts[x.i] + 60 * fenetre:
                break
            precedente, bougie = s.bougies(k - 1, k + 1)
            if (s.ts[k] == s.ts[k - 1] + 60
                    and englobante_m1(x.call, bougie, precedente)
                    if strict else
                    retournement_m1(x.call, bougie, *s.bougies(x.i, x.i + 1))):
                prises.add(k)
                yield x, k
                break
            if k in dates:
                break


def cassure_au_signal(s: Serie, x: Contact) -> float | None:
    return cassure_m1(s.bougies(x.i - 69, x.i + 1), x.call)


def cas_de_la_paire(rang: int, s: Serie, payouts, garde,
                    respirer: Callable[[], None], mode: str) -> list[Cas]:
    """Chaque entrée d'une paire : comme la course, selon son réglage `mode`,
    et sur l'englobante du mode strict."""
    from maxprofit.live.plan_demo import englobante_m1
    cassees: list[tuple[int, int]] = []
    trouves = contacts_jouables(s, garde, respirer=respirer, cassees=cassees)
    cassees.sort()
    a_suivre = [
        (x, e, strict) for strict in (False, True) for joue in (True, False)
        for x, e in entrees(s, [x for x in trouves
                                if x.dans_la_tendance is joue],
                            STRICT if strict else mode)]
    sortie = []
    for q, (x, e, strict) in enumerate(a_suivre):
        if q % 20 == 19:
            respirer()
        m, a, nouveau, ancien = passe.mesures(s, x, e, payouts, cassees)
        apres = suite(s, e, x.call, a, nouveau, ancien)
        if apres is None:
            continue
        precedente, bougie = s.bougies(e - 1, e + 1)
        m["englobante"] = float(englobante_m1(x.call, bougie, precedente))
        # Dès le signal, c'est la mesure `cassure_m1` : pas comptée deux fois.
        cassure = cassure_au_signal(s, x) if e > x.i else None
        if cassure is not None:
            m["cassure_au_signal"] = cassure
        sens, prix = 1 if x.call else -1, s.c[e]
        sortie.append(Cas(
            paire=rang, ts=s.ts[e] + 60, call=x.call, joue=x.dans_la_tendance,
            strict=strict, prix=prix, niveau=x.niveau, amplitude=a,
            m=array("f", [m.get(cle, _NAN) for cle in CLES]),
            avant=array("f", [(c - prix) * sens / a
                              for c in s.c[e - 89:e + 1]]), **apres))
    return sortie


# --------------------------------------------------------------------------- #
# Les mesures croisées
# --------------------------------------------------------------------------- #

def devises(nom: str) -> tuple[str, str] | None:
    lettres = nom.split("_")[0].replace("/", "").upper()
    return ((lettres[:3], lettres[3:])
            if len(lettres) == 6 and lettres.isalpha() else None)


def voisines(noms: Sequence[str]) -> list[list[tuple[int, int]]]:
    """Pour chaque paire, celles qui partagent une devise : (rang, signe).
    Signe +1 : leur hausse renforce la première devise de la paire, ou
    affaiblit la seconde."""
    sortie = []
    for i, nom in enumerate(noms):
        d = devises(nom)
        liste = []
        for j, autre in enumerate(noms):
            f = devises(autre)
            if i == j or d is None or f is None:
                continue
            signe = ((f[0] == d[0]) - (f[1] == d[0]) - (f[0] == d[1])
                     + (f[1] == d[1]))
            if signe:
                liste.append((j, 1 if signe > 0 else -1))
        sortie.append(liste)
    return sortie


def force(prix: Sequence[array], autres: Sequence[tuple[int, int]], m: int,
          minutes: int) -> float | None:
    """Le mouvement moyen des autres paires sur `minutes`, chacune en écarts
    types de ses propres bougies ; positif, il pousse la paire à la hausse."""
    if m < 60:
        return None
    forces = []
    for j, signe in autres:
        p = prix[j]
        net = p[m] - p[m - minutes]
        pas = [abs(b - a) for a, b in zip(p[m - 60:m], p[m - 59:m + 1])
               if b == b and a == a]
        if net != net or len(pas) < 30:
            continue
        ecart_type = 1.2533 * fmean(pas) * math.sqrt(minutes)
        if ecart_type:
            forces.append(signe * net / ecart_type)
    return fmean(forces) if forces else None


def croiser(cas: Sequence[Cas], reference: Sequence[Cas],
            noms: Sequence[str], prix: Sequence[array], debut: int,
            respirer: Callable[[], None]) -> None:
    """Pose les mesures qui demandent toutes les paires. `reference` : les
    contacts entrés comme la course, dans l'ordre du temps ; un résultat
    n'entre que 15 minutes après son entrée, quand il est connu. `prix` : pour
    chaque paire, ses clôtures minute par minute depuis `debut`."""
    autres = voisines(noms)

    def cumuls(liste: Sequence[Cas]) -> tuple[list[int], list[float]]:
        total, sommes = 0.0, [0.0]
        for c in liste:
            total += c.net
            sommes.append(total)
        return [c.ts for c in liste], sommes

    def moyenne_de(ts, sommes, de: int, a: int, minimum: int) -> float:
        i, j = bisect_left(ts, de), bisect_right(ts, a)
        return (sommes[j] - sommes[i]) / (j - i) if j - i >= minimum else _NAN

    def combien(ts, de: int, a: int) -> int:
        """Les contacts après `de`, jusqu'à `a` compris."""
        return bisect_right(ts, a) - bisect_right(ts, de)

    par_paire: list[list[Cas]] = [[] for _ in noms]
    for c in reference:
        par_paire[c.paire].append(c)
    tous = cumuls(reference)
    seules = [cumuls(liste) for liste in par_paire]
    for q, c in enumerate(cas):
        if q % 200 == 199:
            respirer()
        connu = c.ts - 900
        ts, sommes = seules[c.paire]
        k = bisect_right(ts, connu)
        posees = {
            "dernier_net": (par_paire[c.paire][k - 1].net
                            if k and ts[k - 1] >= c.ts - 86400 else _NAN),
            "nets_24h": moyenne_de(ts, sommes, c.ts - 86400, connu, 3),
            "n_24h": combien(ts, c.ts - 86400, c.ts - 1),
            "nets_paire": moyenne_de(ts, sommes, 0, connu, 20),
            "nets_2h_tous": moyenne_de(*tous, connu - 7200, connu, 5),
            "meme_moment": (combien(tous[0], c.ts - 600, c.ts)
                            - combien(ts, c.ts - 600, c.ts))}
        minute = (c.ts - 60 - debut) // 60
        for n in (15, 60):
            f = force(prix, autres[c.paire], minute, n)
            if f is not None:
                posees[f"devises_{n}"] = f if c.call else -f
        for cle, v in posees.items():
            c.m[RANG[cle]] = v


# --------------------------------------------------------------------------- #
# Compter et éprouver
# --------------------------------------------------------------------------- #

def erreur_type(ecarts: Sequence[float], cas: Sequence[Cas]) -> float:
    """L'erreur type d'une somme d'écarts : la plus grande des deux, par blocs
    paire × jour et par jours. Deux contacts voisins se ressemblent, et deux
    paires peuvent bouger ensemble."""
    blocs: dict[tuple[int, int], float] = defaultdict(float)
    jours: dict[int, float] = defaultdict(float)
    for x, c in zip(ecarts, cas):
        blocs[c.paire, c.ts // 86400] += x
        jours[c.ts // 86400] += x
    return math.sqrt(max(sum(v * v for v in blocs.values()),
                         sum(v * v for v in jours.values())))


def moyenne(valeurs: Sequence[float], cas: Sequence[Cas]
            ) -> tuple[float, float]:
    """(moyenne, erreur type)."""
    m = fmean(valeurs)
    return m, erreur_type([(v - m) / len(valeurs) for v in valeurs], cas)


def difference(valeurs: Sequence[float], dedans: Sequence[bool],
               cas: Sequence[Cas]) -> tuple[float, float]:
    """(moyenne dedans − moyenne dehors, erreur type)."""
    n1 = sum(dedans)
    n0 = len(valeurs) - n1
    m1 = sum(v for v, d in zip(valeurs, dedans) if d) / n1
    m0 = sum(v for v, d in zip(valeurs, dedans) if not d) / n0
    return m1 - m0, erreur_type(
        [(v - m1) / n1 if d else (m0 - v) / n0
         for v, d in zip(valeurs, dedans)], cas)


def hasard(ecart: float, erreur: float, cas: Sequence[Cas]) -> float:
    """La chance d'un écart au moins aussi haut sans aucun effet : la loi de
    Student, avec un degré de liberté par jour, moins un (Abramowitz et
    Stegun, 26.7.3 et 26.7.4)."""
    n = len({c.ts // 86400 for c in cas}) - 1
    if erreur <= 0 or n < 1:
        return 1.0
    angle = math.atan(ecart / erreur / math.sqrt(n))
    terme, somme = math.cos(angle) if n % 2 else 1.0, 0.0
    for k in range(2 + n % 2, n + 1, 2):
        somme += terme
        terme *= math.cos(angle) ** 2 * (k - 1) / k
    centre = somme * math.sin(angle)
    if n % 2:
        centre = (centre + angle) * 2 / math.pi
    return (1 - centre) / 2


def compte(cas: Sequence[Cas]) -> dict[str, float | int | None]:
    """Combien, la part gagnée (sans les égalités), et la part partie à
    l'opposé."""
    juges = [c.gagne for c in cas if c.nets[QUINZE]]
    suivis = [c.oppose for c in cas if c.pour == c.pour]
    return {"n": len(cas), "taux": fmean(juges) if juges else None,
            "opposes": fmean(suivis) if suivis else None}


def eprouver(cas: Sequence[Cas], gagne: Callable[[Cas], float],
             seuil: float = POINT_MORT) -> dict[str, Any]:
    """Le taux de gain d'un choix de contacts, face au point mort. `gagne`
    rend le chemin net du choix ; une égalité ne compte pas."""
    jugees = [(v, c) for c in cas if (v := gagne(c)) == v and v != 0]
    if len(jugees) < 100:
        return {"n": len(jugees), "taux": None, "bas": None, "haut": None,
                "p": None}
    retenus = [c for _, c in jugees]
    taux, erreur = moyenne([float(v > 0) for v, _ in jugees], retenus)
    return {"n": len(jugees), "taux": taux, "bas": taux - 1.96 * erreur,
            "haut": taux + 1.96 * erreur,
            "p": hasard(taux - seuil, erreur, retenus)}


def juger(epreuves: Mapping[str, dict[str, Any]]) -> None:
    """Pose `retenue` sur chaque épreuve : Benjamini-Hochberg à 10 %."""
    p = {k: e["p"] for k, e in epreuves.items() if e["p"] is not None}
    garde = em.benjamini_hochberg(p) if p else {}
    for k, e in epreuves.items():
        e["retenue"] = bool(garde.get(k))


# --------------------------------------------------------------------------- #
# Un indice à la fois
# --------------------------------------------------------------------------- #

def tranches(valeurs: Sequence[float]) -> list[tuple[float, float]]:
    """Les bornes [de ; à[ des tiers d'une mesure, ou de ses valeurs s'il y en
    a quatre au plus. Une tranche de moins de 5 % des contacts est laissée."""
    distinctes = sorted(set(valeurs))
    if len(distinctes) <= 4:
        coupes = distinctes[1:]
    else:
        tri = sorted(valeurs)
        coupes = sorted({tri[len(tri) // 3], tri[2 * len(tri) // 3]})
    bornes = [-math.inf, *coupes, math.inf]
    return [(de, a) for de, a in zip(bornes, bornes[1:])
            if sum(de <= v < a for v in valeurs)
            >= TRANCHE_MIN * len(valeurs)]


def chercher(avant: Sequence[Cas], apres: Sequence[Cas],
             respirer: Callable[[], None]) -> list[dict[str, Any]]:
    """Pour chaque mesure, sa pire tranche dans la première moitié, éprouvée
    dans la seconde ; les plus nettes d'abord."""
    lignes = []
    for cle in CLES:
        respirer()
        j = RANG[cle]
        connus = [c for c in avant if c.m[j] == c.m[j]]
        neufs = [c for c in apres if c.m[j] == c.m[j]]
        candidates = tranches([c.m[j] for c in connus])
        if len(candidates) < 2:
            continue
        de, a = min(candidates, key=lambda t: fmean(
            c.net for c in connus if t[0] <= c.m[j] < t[1]))
        dedans = [de <= c.m[j] < a for c in neufs]
        if not 30 <= sum(dedans) <= len(neufs) - 30:
            continue
        ecart, erreur = difference([c.net for c in neufs], dedans, neufs)
        lignes.append({
            "cle": cle, "de": de, "a": a, "p": hasard(-ecart, erreur, neufs),
            "ecart": ecart,
            "avant_dedans": compte([c for c in connus if de <= c.m[j] < a]),
            "avant_dehors": compte([c for c in connus
                                    if not de <= c.m[j] < a]),
            "dedans": compte([c for c, d in zip(neufs, dedans) if d]),
            "dehors": compte([c for c, d in zip(neufs, dedans) if not d])})
    juger({l["cle"]: l for l in lignes})
    return sorted(lignes, key=lambda l: l["p"])


# --------------------------------------------------------------------------- #
# Tous les indices ensemble
# --------------------------------------------------------------------------- #

class Note:
    """Le net attendu d'un contact d'après toutes ses mesures : une régression
    linéaire pénalisée, apprise sur la première moitié."""

    def __init__(self, cas: Sequence[Cas],
                 respirer: Callable[[], None]) -> None:
        self.reperes = []
        for j in range(len(CLES)):
            v = [c.m[j] for c in cas if c.m[j] == c.m[j]]
            m = fmean(v) if v else 0.0
            self.reperes.append((m, math.sqrt(
                fmean((x - m) ** 2 for x in v)) if v else 0.0))
        self.base = fmean(c.net for c in cas)
        jours = sorted({c.ts // 86400 for c in cas})
        pli = {jour: PLIS * q // len(jours) for q, jour in enumerate(jours)}
        blocs = []
        for k in sorted(set(pli.values())):
            respirer()
            sous = [c for c in cas if pli[c.ts // 86400] == k]
            x = [self._centrer(c.m) for c in sous]
            y = [c.net - self.base for c in sous]
            colonnes = [list(col) for col in zip(*x)]
            blocs.append((
                [[en._sumprod(u, v) for v in colonnes[:i + 1]]
                 for i, u in enumerate(colonnes)],
                [en._sumprod(u, y) for u in colonnes], len(sous)))
        self.penalite = min(PENALITES, key=lambda l: self._perte(
            blocs, l, respirer))
        self.poids = self._ajuster(blocs, self.penalite)

    def _centrer(self, m: Sequence[float]) -> list[float]:
        return [max(-3.0, min(3.0, (x - moy) / ec)) if x == x and ec > 0
                else 0.0 for x, (moy, ec) in zip(m, self.reperes)]

    @staticmethod
    def _ajuster(blocs, penalite: float) -> list[float]:
        n = sum(b[2] for b in blocs)
        k = len(CLES)
        a = [[sum(b[0][i][j] for b in blocs) for j in range(i + 1)]
             for i in range(k)]
        for i in range(k):
            a[i][i] += penalite * n
        return em._resoudre(a, [sum(b[1][i] for b in blocs)
                                for i in range(k)])

    @classmethod
    def _perte(cls, blocs, penalite: float, respirer) -> float:
        """L'erreur sur chaque groupe de jours, prédit par les autres (à une
        constante près)."""
        total = 0.0
        for q, (g, xy, _) in enumerate(blocs):
            respirer()
            w = cls._ajuster(blocs[:q] + blocs[q + 1:], penalite)
            total += sum(
                w[i] * (2 * en._sumprod(g[i][:i], w[:i]) + g[i][i] * w[i])
                for i in range(len(w))) - 2 * en._sumprod(w, xy)
        return total

    def __call__(self, c: Cas) -> float:
        return self.base + en._sumprod(self.poids, self._centrer(c.m))


def forme(c: Cas) -> tuple[float, ...]:
    """Les 90 minutes d'avant l'entrée, en 18 points."""
    return tuple(fmean(c.avant[k:k + 5]) for k in range(0, 90, 5))


def ressemblances(cas: Sequence[Cas], premier: int,
                  respirer: Callable[[], None]) -> list[float]:
    """Pour chaque contact à partir de `premier` : le net moyen des graphiques
    passés qui lui ressemblent le plus. `cas` : dans l'ordre du temps."""
    formes = [forme(c) for c in cas]
    nets = [c.net for c in cas]
    ts = [c.ts for c in cas]
    sortie = []
    for i in range(premier, len(cas)):
        if i % 10 == 9:
            respirer()
        fin = bisect_right(ts, ts[i] - 900)
        debut = max(0, fin - BIBLIOTHEQUE)
        proches = nsmallest(VOISINS, zip(
            map(math.dist, repeat(formes[i]), formes[debut:fin]),
            nets[debut:fin]))
        sortie.append(fmean(n for _, n in proches) if proches else 0.0)
    return sortie


def tiers_extremes(cas: Sequence[Cas], notes: Sequence[float]
                   ) -> tuple[list[Cas], list[Cas]]:
    """(le tiers le mieux noté, le tiers le moins bien noté)."""
    ordre = sorted(range(len(cas)), key=lambda k: notes[k])
    n = len(cas) // 3
    return [cas[k] for k in ordre[-n:]], [cas[k] for k in ordre[:n]]


# --------------------------------------------------------------------------- #
# L'échéance
# --------------------------------------------------------------------------- #

def classe(c: Cas) -> int | None:
    """Le rang de sa classe de distance ; `None` sans nouvelle résistance."""
    d = c.mesure("reste_a_atteindre")
    return None if d != d else next(
        k for k, (jusqu_a, *_) in enumerate(CLASSES) if d < jusqu_a)


def adaptee(c: Cas) -> int:
    k = classe(c)
    return ADAPTEES[-1 if k is None else k]


def courte(c: Cas) -> int | None:
    """5 ou 10 minutes quand la nouvelle résistance est proche ; `None` quand
    l'échéance courte laisse les 15 minutes."""
    k = classe(c)
    minutes = 15 if k is None else CLASSES[k][2] // 60
    return minutes if minutes < 15 else None


def part_touchee(cas: Sequence[Cas], minutes: int) -> float | None:
    """La part des contacts qui ont touché la nouvelle résistance avant
    l'échéance, parmi ceux qu'on a suivis jusque-là."""
    suivis = [c.touche for c in cas
              if c.touche > 0 or -c.touche >= minutes]
    return (sum(0 < t <= minutes for t in suivis) / len(suivis)
            if suivis else None)


def echeances(avant: Sequence[Cas], apres: Sequence[Cas]) -> dict[str, Any]:
    tous = [*avant, *apres]
    table = []
    for nom, choix in (
            (TOUTES, tous),
            *((nom, [x for x in tous if classe(x) == k])
              for k, (_, nom, _) in enumerate(CLASSES)),
            (SANS_RESISTANCE, [x for x in tous if classe(x) is None])):
        for q, minutes in enumerate(ECHEANCES):
            table.append({
                "distance": nom, "minutes": minutes, "contacts": len(choix),
                "touchee": part_touchee(choix, minutes),
                **eprouver(choix, lambda c: c.nets[q])})
    premieres = [eprouver(avant, lambda c: c.nets[q])["taux"] or 0.0
                 for q in range(len(ECHEANCES))]
    choisie = premieres.index(max(premieres))
    rangs = {m: q for q, m in enumerate(ECHEANCES)}
    proches = [c for c in apres if courte(c)]
    epreuves = {
        "choisie": eprouver(apres, lambda c: c.nets[choisie]),
        "adaptee": eprouver(apres, lambda c: c.nets[rangs[adaptee(c)]]),
        "courte": eprouver(proches, lambda c: c.nets[rangs[courte(c)]])}
    juger(epreuves)
    return {"table": table, "minutes": ECHEANCES[choisie], **epreuves,
            "courte_a_15": eprouver(proches, lambda c: c.nets[QUINZE])}


def mode_strict(cas: Sequence[Cas]) -> dict[str, dict[str, Any]]:
    """L'entrée sur l'englobante, éprouvée sur les signaux de la course et sur
    les contacts qu'elle ne joue pas."""
    epreuves = {
        nom: eprouver([c for c in cas if c.joue is joue],
                      lambda c: c.nets[QUINZE])
        for nom, joue in (("course", True), ("contre", False))}
    juger(epreuves)
    return epreuves


# --------------------------------------------------------------------------- #
# L'analyse
# --------------------------------------------------------------------------- #

def coupure(cas: Sequence[Cas]) -> int:
    """Le début du jour où tombe le contact médian."""
    return cas[len(cas) // 2].ts // 86400 * 86400


def analyser(cas: Sequence[Cas], strictes: Sequence[Cas],
             respirer: Callable[[], None]) -> dict[str, Any]:
    """`cas` : les contacts entrés comme la course, dans l'ordre du temps ;
    `strictes` : ceux du mode strict."""
    separation = coupure(cas) if cas else 0
    premier = bisect_left([c.ts for c in cas], separation)
    avant, apres = cas[:premier], cas[premier:]
    if min(len(avant), len(apres)) < MOITIE_MIN:
        raise ValueError(f"trop peu de contacts ({len(cas)}) pour chercher "
                         "sur une moitié et vérifier sur l'autre")
    _ETAT.update(etape="un indice à la fois")
    indices = chercher(avant, apres, respirer)
    _ETAT.update(etape="tous les indices ensemble")
    note = Note(avant, respirer)
    for c in apres:
        c.note = note(c)
    _ETAT.update(etape="graphiques ressemblants")
    for c, v in zip(apres, ressemblances(cas, premier, respirer)):
        c.ressemblance = v
    epreuves = {}
    for nom in ("note", "ressemblance"):
        haut, bas = tiers_extremes(apres, [getattr(c, nom) for c in apres])
        epreuves[nom, "haut"] = eprouver(haut, lambda c: c.nets[QUINZE])
        epreuves[nom, "envers"] = eprouver(bas, lambda c: -c.nets[QUINZE])
    juger(epreuves)
    return {"separation": separation, "indices": indices,
            "epreuves": epreuves, "echeances": echeances(avant, apres),
            "strict": mode_strict(strictes),
            "joues": eprouver([c for c in cas if c.joue],
                              lambda c: c.nets[QUINZE])}


# --------------------------------------------------------------------------- #
# La passe en lecture seule
# --------------------------------------------------------------------------- #

_ETAT: dict[str, Any] = {}


def avancement() -> str | None:
    etat = dict(_ETAT)
    if not etat:
        return None
    faites, total = etat["faites"], etat["total"]
    ligne = (f"{etat['etape']} ; {faites}/{total} paires ; "
             f"{en._entier(etat['contacts'])} entrées rejouées ; "
             f"{(time.monotonic() - etat['debut']) / 60:.0f} min")
    if 0 < faites < total:
        par_paire = (time.monotonic() - etat["debut_paires"]) / 60 / faites
        ligne += f" ; fin des paires dans ~{par_paire * (total - faites):.0f} min"
    ligne += f" ; {memoire.resume()}"
    if etat.get("rss_max"):
        ligne += f" ; pic de l'étude {etat['rss_max']:.0f} Mo"
    return ligne


def _mesurer_memoire() -> None:
    rss = memoire.residente()
    if rss is not None and rss > _ETAT.get("rss_max", 0):
        _ETAT["rss_max"] = rss


def passer(lecture: Lecture, mode: str,
           respirer: Callable[[], None]) -> list[Cas]:
    """Toutes les entrées de toutes les paires, dans l'ordre du temps."""
    from maxprofit.live.plan_demo import dans_la_plage_de_calibration
    from maxprofit.strategies.zone_h1 import PARAMETRES_PRE_INSCRITS

    def garde(bougies) -> bool:
        return dans_la_plage_de_calibration(
            PARAMETRES_PRE_INSCRITS.tolerance_pct, bougies)
    cas: list[Cas] = []
    prix: list[array] = []
    paires, debut = lecture.paires, lecture.debut
    _ETAT.update(total=len(paires), debut_paires=time.monotonic())
    for rang, nom in enumerate(paires):
        _ETAT.update(etape=f"paire {nom}", faites=rang)
        s, payouts = lire_la_paire(nom, lecture, respirer)
        cas += cas_de_la_paire(rang, s, payouts, garde, respirer, mode)
        colonne = array("f", [_NAN]) * ((lecture.fin - debut) // 60)
        for ts, c in zip(s.ts, s.c):
            colonne[(ts - debut) // 60] = c
        prix.append(colonne)
        _ETAT.update(contacts=len(cas))
        del s
    _ETAT.update(etape="croisement des paires", faites=len(paires))
    cas.sort(key=lambda c: (c.ts, c.paire))
    croiser(cas, [c for c in cas if not c.strict], paires, prix, debut,
            respirer)
    return cas


def etude(bases: Mapping[str, Any], course=None, *,
          illisibles: Mapping[str, str] | None = None,
          maintenant: float | None = None,
          respirer: Callable[[], None] | None = None,
          version: str | None = None
          ) -> tuple[str, list[tuple[bytes, str, str]]]:
    """(rapport, fichiers). `bases` : les connexions, déjà en lecture seule,
    par nom ; `illisibles` : celles qui n'ont pas pu s'ouvrir, et pourquoi.
    L'entrée rejouée est celle que `course` applique."""
    from maxprofit.live.plan_demo import mode_confirmation_m1
    em.exiger_le_gel(PARAMETRES, EMPREINTE)
    mode = getattr(course, "confirmation_m1", None) or mode_confirmation_m1()
    pause = respirer or (lambda: time.sleep(RESPIRATION_SEC))

    def souffler() -> None:
        _mesurer_memoire()
        pause()

    t0 = time.monotonic()
    fin = int(time.time() if maintenant is None else maintenant) \
        // 86400 * 86400
    _ETAT.clear()
    _ETAT.update(debut=t0, etape="résumés des bases", faites=0, total=0,
                 contacts=0, rss_depart=memoire.residente())
    try:
        lecture = Lecture(bases, DEBUT, fin)
        toutes = passer(lecture, mode, souffler)
        cas = [c for c in toutes if not c.strict]
        strictes = [c for c in toutes if c.strict]
        echec = r = None
        try:
            r = analyser(cas, strictes, souffler)
        except Exception as erreur:              # noqa: BLE001
            # Les entrées rejouées partent quand même : elles suffisent pour
            # refaire l'analyse ailleurs.
            log.warning("Analyse de /indices impossible", exc_info=True)
            echec = str(erreur)
        meta = {"lecture": lecture, "mode": mode, "echec": echec,
                "illisibles": {**(illisibles or {}), **lecture.perdues},
                "temps": time.monotonic() - t0, "version": version,
                "rss_depart": _ETAT.get("rss_depart"),
                "rss_max": _ETAT.get("rss_max")}
        return (texte(r, cas, strictes, meta),
                fichiers(r, toutes, lecture.paires, mode))
    finally:
        _ETAT.clear()


# --------------------------------------------------------------------------- #
# Le rapport
# --------------------------------------------------------------------------- #

def _fr(x: float, chiffres: int = 1) -> str:
    return f"{x:.{chiffres}f}".replace(".", ",")


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{_fr(100 * x)} %"


def decrire(cle: str, de: float, a: float) -> str:
    """« élan des 30 dernières minutes sous −3,1 »."""
    nom = LIBELLES[cle]
    if cle in OUI_NON:
        return f"{nom} : {'non' if de == -math.inf else 'oui'}"

    def nombre(x: float) -> str:
        return f"{x:.3g}".replace(".", ",").replace("-", "−")
    if de == -math.inf:
        return f"{nom} sous {nombre(a)}"
    if a == math.inf:
        return f"{nom} à {nombre(de)} ou plus"
    return f"{nom} de {nombre(de)} à {nombre(a)}"


def _epreuve(e: Mapping[str, Any]) -> str:
    if e["taux"] is None:
        return f"trop peu d'entrées ({e['n']})"
    return (f"<b>{_pct(e['taux'])}</b> sur {en._entier(e['n'])} "
            f"[{_fr(100 * e['bas'])} ; {_fr(100 * e['haut'])}]"
            + (" ✅" if e.get("retenue") else ""))


def _table_des_echeances(table: Sequence[Mapping[str, Any]]) -> str:
    """Par distance de la nouvelle résistance : la part des contacts qui la
    touchent avant chaque échéance, puis la part gagnée à chacune."""
    minutes = (5, 10, 15, 30, 60)
    par_nom: dict[str, dict[int, Mapping[str, Any]]] = defaultdict(dict)
    for l in table:
        par_nom[l["distance"]][l["minutes"]] = l

    def bloc(titre: str, quoi: str, chiffres: int, noms) -> list[str]:
        large = 4 + (chiffres > 0)

        def cent(x: float | None) -> str:
            return ("—" if x is None else _fr(100 * x, chiffres)).rjust(large)
        return [f"{titre:<13}" + "".join(f"{m:>{large}}" for m in minutes)
                + " min"] + [
            f"{nom:<13}" + "".join(cent(l[m][quoi]) for m in minutes)
            for nom, l in par_nom.items() if nom in noms and l[15]["contacts"]]
    return "<pre>" + "\n".join([
        *bloc("touchée en", "touchee", 0, set(par_nom) - {SANS_RESISTANCE}),
        "", *bloc("gagnés à", "taux", 1, par_nom)]) + "</pre>"


def texte(r: Mapping[str, Any] | None, cas: Sequence[Cas],
          strictes: Sequence[Cas], meta: Mapping[str, Any]) -> str:
    lecture = meta["lecture"]
    jours = [en._utc(86400 * j) for j in lecture.jours]
    morceaux = [
        "🔎 <b>Ce que le passé disait avant nos pertes</b> (recherche isolée, "
        "lecture seule)",
        (f"{len(jours)} jours de bougies, du {jours[0]} au {jours[-1]}, "
         if jours else "Aucune bougie, ")
        + f"{len(lecture.paires)} paires : {en._entier(len(cas))} contacts de "
        f"zone rejoués, dont {en._entier(sum(c.joue for c in cas))} signaux de "
        f"la course. Entrée comme elle : {ENTREES[meta['mode']]}."]
    if r is None:
        morceaux.append(f"⚠ Analyse impossible : {html.escape(meta['echec'])}. "
                        "Le fichier des entrées part quand même.")
    else:
        morceaux += _resultats(r, cas, meta["mode"])
    tracees = lecture.bases.values()
    pied = ("Bases (jours de bougies lus, toutes paires) : " + ", ".join([
        *(f"{html.escape(n)} {en._entier(lecture.lus[n])} (lecture seule : "
          f"{html.escape(v)})" for n, v in lecture.etats.items()
          if n not in lecture.perdues),
        *(f"{html.escape(n)} illisible ({html.escape(pourquoi)})"
          for n, pourquoi in meta["illisibles"].items())])
        + f". Gel {EMPREINTE[:8]}…. Requêtes : "
        f"{sum(sum(b.requetes.values()) for b in tracees)}, refusées : "
        f"{sum(b.refusees for b in tracees)}. Durée : "
        f"{_fr(meta['temps'] / 60)} min.")
    if meta["rss_max"] is not None:
        pied += (f" Mémoire : pic {meta['rss_max']:.0f} Mo (départ "
                 f"{meta['rss_depart'] or 0:.0f} Mo).")
    if meta["version"]:
        pied += f" Version : {html.escape(meta['version'])}."
    return "\n".join([*morceaux, "", pied])


def _resultats(r: Mapping[str, Any], cas: Sequence[Cas], mode: str
               ) -> list[str]:
    from maxprofit.live.plan_demo import SANS_ATTENTE
    indices, strict, ech = r["indices"], r["strict"], r["echeances"]
    suivis = [c for c in cas if c.pour == c.pour]
    pertes = [c.oppose for c in suivis if c.nets[QUINZE] < 0]
    gains = [c.tout_droit for c in suivis if c.gagne]
    morceaux = [
        f"La moitié d'avant le {en._utc(r['separation'])} cherche, l'autre "
        "vérifie. ✅ : confirmé, le hasard seul ne l'explique pas.",
        "",
        "<b>1. Les pertes parties à l'opposé</b> (jamais 1 amplitude pour "
        f"nous, au moins 3 contre) : {_pct(fmean(pertes))} de nos pertes. "
        f"En miroir, {_pct(fmean(gains))} de nos gains filent tout droit."]
    confirmes = [l for l in indices if l["retenue"]]
    if confirmes:
        s = "s" if len(confirmes) > 1 else ""
        morceaux.append(f"{len(confirmes)} indice{s} confirmé{s} sur "
                        f"{len(indices)} essayés :")
    else:
        morceaux.append(f"Aucun des {len(indices)} indices essayés ne se "
                        "confirme. Les plus proches :")
    for l in (confirmes or indices)[:INDICES_MONTRES if confirmes else 3]:
        d, h = l["dedans"], l["dehors"]
        morceaux.append(
            f"• {'✅ ' if l['retenue'] else ''}"
            f"{decrire(l['cle'], l['de'], l['a'])} : "
            f"{_pct(d['taux'])} gagnés contre {_pct(h['taux'])} ailleurs ; à "
            f"l'opposé {_pct(d['opposes'])} contre {_pct(h['opposes'])} "
            f"({en._entier(d['n'])} contacts)")
    reste = len(confirmes) - INDICES_MONTRES
    if reste > 0:
        morceaux.append(f"… et {reste} autre{'s' if reste > 1 else ''} dans "
                        "indices_mesures.csv.")
    e = r["epreuves"]
    morceaux += [
        "Tous les indices ensemble, point mort 52,08 % :",
        f"• tiers le mieux noté : {_epreuve(e['note', 'haut'])}",
        f"• tiers le moins bien noté, joué à l'envers : "
        f"{_epreuve(e['note', 'envers'])}",
        f"• graphiques passés ressemblants, meilleur tiers : "
        f"{_epreuve(e['ressemblance', 'haut'])} ; pire tiers à l'envers : "
        f"{_epreuve(e['ressemblance', 'envers'])}",
        "",
        "<b>2. L'entrée du mode strict</b> (englobante dans les 3 bougies, "
        "pas de cassure M1), à 15 min"
        + (" ; votre réglage CONFIRMATION_M1 = "
           f"{mode} la laisse de côté" if mode in SANS_ATTENTE else "") + " :",
        f"• signaux de la course : {_epreuve(strict['course'])}",
        f"• contacts qu'elle ne joue pas (contre la tendance H1) : "
        f"{_epreuve(strict['contre'])}",
        f"• pour comparer, l'entrée normale : {_epreuve(r['joues'])}",
        "",
        "<b>3. L'échéance selon la distance de la nouvelle résistance</b> "
        "(en amplitudes), en % :",
        _table_des_echeances(ech["table"]),
        "• plus court quand elle est proche (5 min sous 1,7 ; 10 min jusqu'à "
        f"2,5) : {_epreuve(ech['courte'])} ; les mêmes à 15 min : "
        f"{_pct(ech['courte_a_15']['taux'])}",
        "• plus long quand elle est loin (15 min sous 1,7 ; 30 min jusqu'à "
        f"2,5 ; 60 au-delà) : {_epreuve(ech['adaptee'])}",
        f"• {ech['minutes']} min pour tous, la meilleure de la première "
        f"moitié : {_epreuve(ech['choisie'])}",
        "",
        "Rien n'est appliqué à la course : ce qui est confirmé (✅) se "
        "revérifie sur les jours qui viennent, et c'est vous qui décidez."]
    return morceaux


# --------------------------------------------------------------------------- #
# Les fichiers
# --------------------------------------------------------------------------- #

COLONNES_MESURES = (
    "mesure", "libelle", "tranche", "confirme", "p", "ecart_net",
    *(f"{quoi}_{ou}_{moitie}" for moitie in ("1re", "2e")
      for ou in ("dedans", "dehors")
      for quoi in ("contacts", "gagnes", "opposes")))
COLONNES_ECHEANCES = ("distance", "minutes", "contacts", "touchee", "n",
                      "taux", "bas", "haut")


def _nombre(x: float) -> str:
    return f"{x:.4g}" if x == x else ""


def _signaux(cas: Sequence[Cas], paires: Sequence[str], mode: str) -> bytes:
    """Une ligne par entrée. `avant` et `apres` : le chemin du prix minute par
    minute, en dixièmes d'amplitude depuis l'entrée, orienté ; « n » : minute
    absente. Vides pour un contact que la course ne joue pas : c'est la moitié
    du poids du fichier."""
    normale = "signal" if mode == "0" else mode

    def chemin(c: Cas, v: Sequence[float]) -> str:
        return " ".join(str(round(10 * x)) if x == x else "n"
                        for x in v) if c.joue else ""
    sortie = io.BytesIO()

    def ecrire(cellules: Iterable[str]) -> None:
        sortie.write((";".join(cellules) + "\n").encode("utf-8"))
    ecrire((
        "paire", "entree_utc", "sens", "joue_par_la_course", "entree", "prix",
        "niveau", "amplitude", *(f"net_{m}" for m in ECHEANCES), "pour_15",
        "contre_15", "touche_min", "touche_ancienne_min", "note",
        "ressemblance", *CLES, "avant", "apres"))
    for c in cas:
        ecrire((
            paires[c.paire], en._utc(c.ts, "%Y-%m-%d %H:%M"),
            "achat" if c.call else "vente", "oui" if c.joue else "non",
            "englobante" if c.strict else normale, f"{c.prix:.7g}",
            f"{c.niveau:.7g}", *map(_nombre, (
                c.amplitude, *c.nets, c.pour, c.contre, c.touche,
                c.touche_ancienne, c.note, c.ressemblance, *c.m)),
            chemin(c, c.avant), chemin(c, c.apres)))
    return sortie.getvalue()


def fichiers(r: Mapping[str, Any] | None, cas: Sequence[Cas],
             paires: Sequence[str], mode: str
             ) -> list[tuple[bytes, str, str]]:
    sortie = [(_signaux(cas, paires, mode), "indices_signaux.csv",
               "Une ligne par entrée rejouée : ses mesures, son résultat, le "
               "chemin du prix. À envoyer à Claude pour creuser")]
    if r is None:
        return sortie
    mesures = [{
        "mesure": l["cle"], "libelle": LIBELLES[l["cle"]],
        "tranche": decrire(l["cle"], l["de"], l["a"]),
        "confirme": "oui" if l["retenue"] else "non", "p": l["p"],
        "ecart_net": l["ecart"],
        **{f"{nom}_{ou}_{moitie}": l[bloc][quoi]
           for moitie, suffixe in (("1re", "avant_"), ("2e", ""))
           for ou in ("dedans", "dehors") for bloc in (suffixe + ou,)
           for nom, quoi in (("contacts", "n"), ("gagnes", "taux"),
                             ("opposes", "opposes"))}}
        for l in r["indices"]]
    return [*sortie,
            (en._csv(mesures, COLONNES_MESURES), "indices_mesures.csv",
             "Chaque indice, sa pire tranche, et son résultat dans les deux "
             "moitiés"),
            (en._csv(r["echeances"]["table"], COLONNES_ECHEANCES),
             "indices_echeances.csv",
             "Résistance touchée et trades gagnés, par distance et par "
             "échéance")]
