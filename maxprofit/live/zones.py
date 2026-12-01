"""
/zones : de nouvelles zones clés, tracées par des règles écrites d'avance,
et jugées dans les deux sens (rebond, cassure). RECHERCHE ISOLÉE, LECTURE
SEULE.

Protocole figé : `docs/preinscription_zones.json`, empreinte e1ba5bfc…,
poussé avant ce code. La passe refuse de tourner si `PARAMETRES` ne
donnent plus cette empreinte.

Demandé le 01/12 : « comment traces nos nouvelles zones clés ». ZoneH1, la
zone inversée, la prise de liquidité, les chiffres ronds, les douze niveaux
de /niveaux et les niveaux des vidéos n'ont pas battu le point mort sur des
jours jamais vus. Deux autres idées sont jugées ici :

- Z1, la zone d'acceptation : les nœuds du profil de temps passé au prix
  sur les 4 h ou les 24 h précédentes (cases de 0,02 %) ;
- Z2, la zone respectée plusieurs fois : au moins trois piques au même
  prix, à 0,02 % près, sur 24 h (piques à 5 ou 10 bougies).

Une touche respectée (la bougie vient à la zone et clôture sans la
franchir) décide à sa clôture ; le trade se juge aux ticks, à 1, 5 et 15
minutes, dans les deux sens : rebond (la zone tient) et cassure (elle
cède), le sens se choisissant en exploration (octobre) et se jugeant en
validation (novembre).

Rien n'est écrit en base, aucun ordre ; la course, la collecte, ZoneH1, les
échéances et les configurations ne sont pas touchées. Aucune ventilation
par heure : la confirmation EURJPY 22 h reste aveugle.
"""

from __future__ import annotations

import html
import json
import logging
import math
import time
from collections import Counter, deque
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Mapping, Sequence

from maxprofit.apprentissage import etude_micro as em
from maxprofit.core import memoire
from maxprofit.live import engulfing as en
from maxprofit.live import imitation as im
from maxprofit.live import niveaux as nv

log = logging.getLogger(__name__)

PARAMETRES: dict[str, Any] = json.loads(r"""
{
  "objet": "Tracer de nouvelles zones clés par des règles écrites d'avance, et juger chacune dans les deux sens, rebond et cassure : une zone où le marché s'est attardé (Z1), ou une zone respectée au moins trois fois (Z2), annonce-t-elle la suite au-delà du point mort de 52,0833 %, hors échantillon ?",
  "demande": "01/12 : « Il y a la question de comment traces nos nouvelles zones clés comment tu comptes t'y prendre », puis l'accord sur Z1 et Z2 ; et, la veille, « on peut augmenter nos gains en convertissant ces pertes » : une zone qui perd en rebond se joue en cassure, si sa perte se répète",
  "deja_essaye": "ZoneH1 et ses variantes, la zone inversée, la prise de liquidité, les chiffres ronds (/classiques F5), les douze niveaux de /niveaux, les niveaux évidents (en cours sur les ordres réels) et les niveaux des vidéos (/imitation) : aucun n'a battu le point mort sur des jours jamais vus. Z1 et Z2 reposent sur d'autres idées que la pique de deux bougies",
  "donnees": {
    "bougies": "candles M1 complètes, lues sur la relève (ou l'archive) ; un jour divergent est lu sur la base qui en a le plus de lignes",
    "ticks": "tick_paths, mêmes règles ; un jour vide est relu sur l'autre base",
    "payouts": "payouts (points de changement), mêmes règles",
    "paires": "toutes les paires qui ont des bougies M1 dans la période",
    "debut_utc": "2026-10-06T00:00:00Z",
    "fin_exploration_utc": "2026-11-03T00:00:00Z",
    "fin_validation": "début du jour UTC du lancement : seuls des jours complets sont lus"
  },
  "tolerance_pct": 0.02,
  "definitions_communes": {
    "tolerance": "τ(L) = L × 0,02 / 100, la tolérance de ZoneH1 ; la bande d'une zone de niveau L est [L − τ, L + τ]",
    "touche_respectee": "la bougie i touche la zone L en venant d'en haut si la clôture de i − 1 est strictement au-dessus de L + τ, le bas de i au plus à L + τ, et la clôture de i au moins à L − τ ; en venant d'en bas si la clôture de i − 1 est strictement sous L − τ, le haut de i au moins à L − τ, et la clôture de i au plus à L + τ. Les bougies i − 1 et i se suivent",
    "plusieurs_zones": "si i touche plusieurs zones d'une même définition, seule compte la plus proche de la clôture de i − 1 (à égalité, la plus basse) ; seule celle-là est consommée (Z2)",
    "continuite": "les 30 bougies qui finissent en i se suivent",
    "espacement": "par paire et par définition, deux décisions sont séparées d'au moins 5 minutes : après une décision à la clôture de i, les bougies i + 1 à i + 4 ne décident pas. Une bougie qui ne décide pas, faute d'espacement ou de continuité, ne consomme aucune zone ; une décision non jouable (payout) la consomme"
  },
  "Z1": {
    "idee": "la zone d'acceptation : le prix où le marché a passé le plus de temps",
    "fenetres_minutes": [240, 1440],
    "cases_de_prix": "largeur β = 0,02 % de la première clôture de la paire dans la lecture, fixe pour toute la passe ; la case k couvre [k β, (k + 1) β), son niveau est (k + 0,5) β",
    "profil": "pour la bougie i et la fenêtre H : chaque bougie dont l'ouverture est dans les H minutes qui précèdent i (de ts(i) − 60 H à ts(i) − 60) ajoute 1 à chaque case que touche son étendue [bas, haut] ; la bougie i n'y entre pas",
    "profil_complet": "au moins 80 % des H minutes ont leur bougie",
    "noeud": "la case k est un nœud si son compte est au moins celui de chacune des cases k − 3 à k + 3, et au moins 5 % de H (12 pour 4 h, 72 pour 24 h)",
    "zones": "les nœuds du profil de i, au niveau de leur case"
  },
  "Z2": {
    "idee": "la zone respectée plusieurs fois : au moins trois piques au même prix",
    "fenetres_pique": [5, 10],
    "pique": "creux en j : bas de j strictement sous le bas de chacune des w bougies d'avant et des w d'après ; sommet en j : haut strictement au-dessus ; les 2 w + 1 bougies se suivent ; la pique est connue à la clôture de j + w",
    "grappe": "à la confirmation de la pique P (prix π, bougie j), les piques déjà confirmées, creux et sommets, dont la bougie est dans les 1 440 minutes qui précèdent j et dont le prix est à au plus τ(π) de π : s'il y en a au moins 2, une zone naît au niveau L = moyenne des prix de P et de ces piques",
    "doublon": "une zone qui naîtrait à au plus τ(L) d'une zone vivante de la même définition ne naît pas",
    "vie": "la zone est vivante à partir de la bougie j + w + 1 ; elle meurt à sa première décision (une seule par zone), quand le prix la traverse (une clôture hors de sa bande, du côté opposé à la dernière clôture hors de sa bande, en comptant depuis la clôture de j + w), ou quand la bougie a 1 440 minutes de plus que celle de sa naissance (j + w)"
  },
  "definitions": ["Z1_4h", "Z1_24h", "Z2_w5", "Z2_w10"],
  "sens": {
    "rebond": "venant d'en haut : achat ; venant d'en bas : vente (la zone tient)",
    "cassure": "le sens opposé (la zone cède)"
  },
  "echeances_sec": [60, 300, 900],
  "execution": {
    "decision": "à la clôture de la bougie i qui touche la zone",
    "entree": "dernier tick connu 2 s après la décision, daté de 10 s au plus",
    "sortie": "dernier tick connu à l'échéance après la décision (1, 5 ou 15 minutes), daté de 10 s au plus",
    "continuite": "les minutes de l'entrée à la sortie ont leur chemin de ticks",
    "issue": "hausse si la sortie dépasse strictement l'entrée, baisse si elle est strictement en dessous, égalité sinon ; une égalité est une perte",
    "jouable": "dernier payout du flux relevé au plus tard à l'entrée ≥ 84",
    "periode_et_bloc": "ceux du jour UTC de l'entrée ; la dépendance entre décisions voisines est prise en compte par le bootstrap par blocs paire × jour"
  },
  "cases": "4 définitions × 3 échéances = 12 cases ; chaque case choisit en exploration entre « rebond » et « cassure » (cassure si elle gagne strictement plus souvent), et garde ce choix en validation",
  "selection": {
    "exploration": "jours du 06/10 au 02/11 : une case est retenue si son sens choisi atteint 52,0833 % sur au moins 300 décisions jouables",
    "validation": "jours du 03/11 à la veille du lancement : chaque case retenue est jugée dans son sens contre 52,0833 %, avec au moins 100 décisions ; p unilatérale du bootstrap par blocs paire × jour (1 000 tirages, graine 7) ; Benjamini-Hochberg à 10 % sur les cases jugées",
    "verdict": "validée si BH la retient et que son taux dépasse 52,0833 % ; sinon non reproduite",
    "confirmation": "une case validée n'est pas une stratégie : elle est gelée, puis confirmée sur des jours postérieurs au lancement, avant tout essai en démo"
  },
  "rapport": "aucune ventilation par heure ni par paire × heure (la confirmation EURJPY 22 h reste aveugle) ; pour chaque case et chaque période, les taux en rebond et en cassure, le sens choisi, l'IC et le verdict ; combien de cases passeraient l'exploration par pur hasard ; le détail par paire des cases retenues ; les décisions écartées et leur motif ; les données lues",
  "interdits": [
    "lecture seule : aucune écriture en base, sortie en CSV seulement",
    "aucun appel à l'exécution des ordres, aucun changement de la course, de la collecte, de ZoneH1, des échéances ni des configurations",
    "aucune définition, aucune fenêtre ni aucun réglage ne s'ajoute ou ne se rechoisit après le gel",
    "aucun argent réel sur une case validée avant sa confirmation, et pas même après sans un essai en démo"
  ]
}
""")
EMPREINTE = "e1ba5bfc25f82d3b99fc50ab4accd3d47f36e860997a86ae85fd0c7bfb8e309c"

DEBUT = en._instant(PARAMETRES["donnees"]["debut_utc"])
FIN_EXPLORATION = en._instant(PARAMETRES["donnees"]["fin_exploration_utc"])
#: τ(L) = L × TOLERANCE : la tolérance de ZoneH1 (0,02 %).
TOLERANCE = PARAMETRES["tolerance_pct"] / 100
DEFINITIONS: tuple[str, ...] = tuple(PARAMETRES["definitions"])
#: Chaque définition, sa famille et son réglage (fenêtre du profil en
#: minutes pour Z1, demi-largeur des piques en bougies pour Z2).
REGLAGES: dict[str, tuple[str, int]] = {
    "Z1_4h": ("Z1", 240), "Z1_24h": ("Z1", 1440),
    "Z2_w5": ("Z2", 5), "Z2_w10": ("Z2", 10)}
LIBELLES = {"Z1_4h": "Z1 sur 4 h (où le marché s'est attardé)",
            "Z1_24h": "Z1 sur 24 h (où le marché s'est attardé)",
            "Z2_w5": "Z2, piques à 5 bougies (respectée trois fois)",
            "Z2_w10": "Z2, piques à 10 bougies (respectée trois fois)"}
ECHEANCES: tuple[int, ...] = tuple(PARAMETRES["echeances_sec"])
CASES: tuple[tuple[str, int], ...] = tuple(
    (d, e) for d in DEFINITIONS for e in ECHEANCES)
REBOND, CASSURE = "rebond", "cassure"
POINT_MORT = en.POINT_MORT
EXPLORATION, VALIDATION = en.EXPLORATION, en.VALIDATION
PERIODES = (EXPLORATION, VALIDATION)
DELAI_ENTREE_MS = 2_000
FRAICHEUR_MS = 10_000
N_CONTINU = 30
ESPACEMENT_SEC = 300
PART_PROFIL = 0.8
VOISINS_NOEUD = 3
PART_NOEUD = 0.05
MEMOIRE_Z2_SEC = 1440 * 60
N_GRAPPE = 2                # piques proches, en plus de la nouvelle
N_EXPLO_MIN = 300
N_VALID_MIN = 100
JOURS_ESSAI = 2
RESPIRATION_SEC = 0.02
PAUSE_SIGNAUX = 2000

#: Les statuts des décisions, dans l'ordre des contrôles.
STATUTS: tuple[str, ...] = im.STATUTS
JUGEE = STATUTS[-1]


def case_de(definition: str, echeance: int) -> int:
    return (DEFINITIONS.index(definition) * len(ECHEANCES)
            + ECHEANCES.index(echeance))


def _signe(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


# --------------------------------------------------------------------------- #
# La touche respectée
# --------------------------------------------------------------------------- #

def touche(s: nv.SerieU, i: int, niveau: float) -> int:
    """+1 si la bougie i touche la zone en venant d'en haut et clôture sans
    la franchir, −1 en venant d'en bas, 0 sinon. Les bougies i − 1 et i se
    suivent."""
    if i < 1 or s.ts[i] != s.ts[i - 1] + 60:
        return 0
    t = niveau * TOLERANCE
    avant, close = s.c[i - 1], s.c[i]
    if avant > niveau + t and s.l[i] <= niveau + t and close >= niveau - t:
        return 1
    if avant < niveau - t and s.h[i] >= niveau - t and close <= niveau + t:
        return -1
    return 0


def _cote(close: float, niveau: float) -> int:
    """+1 au-dessus de la bande, −1 au-dessous, 0 dedans."""
    t = niveau * TOLERANCE
    return 1 if close > niveau + t else (-1 if close < niveau - t else 0)


# --------------------------------------------------------------------------- #
# Z1 : le profil de temps passé au prix
# --------------------------------------------------------------------------- #

class ProfilZ1:
    """Le temps passé au prix sur les H minutes qui précèdent la bougie
    courante : chaque bougie ajoute 1 à chaque case de largeur β que touche
    son étendue."""

    def __init__(self, s: nv.SerieU, beta: float, h: int) -> None:
        self.s, self.beta, self.h = s, beta, h
        self.comptes: dict[int, int] = {}
        self.dans: deque[int] = deque()
        self.prochaine = 0

    def case(self, prix: float) -> int:
        return math.floor(prix / self.beta)

    def _maj(self, j: int, d: int) -> None:
        comptes = self.comptes
        for k in range(self.case(self.s.l[j]), self.case(self.s.h[j]) + 1):
            v = comptes.get(k, 0) + d
            if v:
                comptes[k] = v
            else:
                del comptes[k]

    def avancer(self, i: int) -> None:
        """Le profil des bougies ouvertes de ts(i) − 60 H à ts(i) − 60."""
        while self.prochaine < i:
            self._maj(self.prochaine, 1)
            self.dans.append(self.prochaine)
            self.prochaine += 1
        bas = self.s.ts[i] - 60 * self.h
        while self.dans and self.s.ts[self.dans[0]] < bas:
            self._maj(self.dans.popleft(), -1)

    def complet(self) -> bool:
        return len(self.dans) >= PART_PROFIL * self.h

    def noeud(self, k: int) -> bool:
        c = self.comptes.get(k, 0)
        if c < PART_NOEUD * self.h:
            return False
        return all(c >= self.comptes.get(k + d, 0)
                   for d in range(-VOISINS_NOEUD, VOISINS_NOEUD + 1))

    def niveau(self, k: int) -> float:
        return (k + 0.5) * self.beta

    def touchee(self, i: int) -> tuple[float, int] | None:
        """(niveau, côté) du nœud touché et respecté par i, le plus proche
        de la clôture de i − 1 (à égalité, le plus bas)."""
        s = self.s
        if i < 1 or s.ts[i] != s.ts[i - 1] + 60:
            return None
        avant = s.c[i - 1]
        bas, haut = min(s.l[i], avant), max(s.h[i], avant)
        marge = 2 * TOLERANCE * haut
        meilleure = None
        for k in range(self.case(bas - marge), self.case(haut + marge) + 1):
            if not self.noeud(k):
                continue
            niveau = self.niveau(k)
            cote = touche(s, i, niveau)
            if cote:
                cle = (abs(avant - niveau), niveau)
                if meilleure is None or cle < meilleure[0]:
                    meilleure = (cle, niveau, cote)
        return None if meilleure is None else (meilleure[1], meilleure[2])


# --------------------------------------------------------------------------- #
# Z2 : les zones respectées plusieurs fois
# --------------------------------------------------------------------------- #

@dataclass
class ZoneZ2:
    niveau: float
    ne_ts: int          # ts de la bougie de naissance (j + w)
    cote: int           # côté de la dernière clôture hors de la bande


class ZonesZ2:
    """Les piques (creux et sommets à w bougies), leurs grappes à τ près sur
    24 h, et les zones qui en naissent, vivent et meurent."""

    def __init__(self, s: nv.SerieU, w: int) -> None:
        self.s, self.w = s, w
        self.piques: deque[tuple[int, float]] = deque()
        self.zones: list[ZoneZ2] = []

    def vieillir(self, i: int) -> None:
        """Avant de juger i : les zones nées 1 440 minutes plus tôt
        meurent."""
        ts = self.s.ts[i]
        self.zones = [z for z in self.zones
                      if ts - z.ne_ts < MEMOIRE_Z2_SEC]

    def touchee(self, i: int) -> tuple[ZoneZ2, int] | None:
        """(zone, côté) de la zone vivante touchée et respectée par i, la
        plus proche de la clôture de i − 1 (à égalité, la plus basse). Une
        zone née à la clôture de i n'est ajoutée qu'après : elle décide à
        partir de i + 1."""
        s = self.s
        if i < 1 or s.ts[i] != s.ts[i - 1] + 60:
            return None
        avant = s.c[i - 1]
        meilleure = None
        for z in self.zones:
            cote = touche(s, i, z.niveau)
            if cote:
                cle = (abs(avant - z.niveau), z.niveau)
                if meilleure is None or cle < meilleure[0]:
                    meilleure = (cle, z, cote)
        return None if meilleure is None else (meilleure[1], meilleure[2])

    def consommer(self, zone: ZoneZ2) -> None:
        self.zones.remove(zone)

    def clore(self, i: int) -> None:
        """La clôture de i : les zones traversées meurent ; puis les piques
        confirmées à i (creux d'abord) font naître leurs zones."""
        s = self.s
        close = s.c[i]
        vivantes = []
        for z in self.zones:
            cote = _cote(close, z.niveau)
            if cote:
                if z.cote and cote != z.cote:
                    continue                         # traversée
                z.cote = cote
            vivantes.append(z)
        self.zones = vivantes
        w = self.w
        j = i - w
        if j - w < 0 or not s.continue_(i, 2 * w + 1):
            return
        for prix in self.piques_en(j):
            self._naitre(j, i, prix)
            self.piques.append((s.ts[j], prix))

    def piques_en(self, j: int) -> list[float]:
        s, w = self.s, self.w
        voisins = [x for x in range(j - w, j + w + 1) if x != j]
        sortie = []
        if all(s.l[j] < s.l[x] for x in voisins):
            sortie.append(s.l[j])
        if all(s.h[j] > s.h[x] for x in voisins):
            sortie.append(s.h[j])
        return sortie

    def _naitre(self, j: int, i: int, prix: float) -> None:
        s = self.s
        ts_j = s.ts[j]
        while self.piques and self.piques[0][0] < ts_j - MEMOIRE_Z2_SEC:
            self.piques.popleft()
        t = prix * TOLERANCE
        proches = [p for ts_q, p in self.piques
                   if ts_q < ts_j and abs(p - prix) <= t]
        if len(proches) < N_GRAPPE:
            return
        niveau = (prix + sum(proches)) / (1 + len(proches))
        tn = niveau * TOLERANCE
        if any(abs(z.niveau - niveau) <= tn for z in self.zones):
            return
        self.zones.append(ZoneZ2(niveau, s.ts[i], _cote(s.c[i], niveau)))


# --------------------------------------------------------------------------- #
# Les signaux
# --------------------------------------------------------------------------- #

def signaux(s: nv.SerieU) -> Iterator[tuple[int, list[tuple[int, int]]]]:
    """(i, [(définition, côté d'arrivée)]) pour chaque bougie i qui décide,
    dans l'ordre du temps : +1 venant d'en haut (le rebond achète), −1
    venant d'en bas. Rien ne lit au-delà de i."""
    if not len(s):
        return
    beta = TOLERANCE * s.c[0]
    moteurs: list[Any] = []
    for d in DEFINITIONS:
        famille, reglage = REGLAGES[d]
        moteurs.append(ProfilZ1(s, beta, reglage) if famille == "Z1"
                       else ZonesZ2(s, reglage))
    derniere = [-10 ** 12] * len(DEFINITIONS)
    for i in range(len(s)):
        for m in moteurs:
            if isinstance(m, ZonesZ2):
                m.vieillir(i)
            else:
                m.avancer(i)
        continu = s.continue_(i, N_CONTINU)
        sortie = []
        for k, m in enumerate(moteurs):
            if not continu or s.ts[i] - derniere[k] < ESPACEMENT_SEC:
                continue
            if isinstance(m, ZonesZ2):
                trouve = m.touchee(i)
                if trouve is None:
                    continue
                zone, cote = trouve
                m.consommer(zone)
            else:
                if not m.complet():
                    continue
                trouve = m.touchee(i)
                if trouve is None:
                    continue
                cote = trouve[1]
            derniere[k] = s.ts[i]
            sortie.append((k, cote))
        for m in moteurs:
            if isinstance(m, ZonesZ2):
                m.clore(i)
        if sortie:
            yield i, sortie


# --------------------------------------------------------------------------- #
# Les comptes
# --------------------------------------------------------------------------- #

class Cumuls:
    """Les comptes [rebond gagné, cassure gagnée, égalité] par case ×
    période × bloc paire-jour ; les statuts ; les données lues."""

    def __init__(self, paires: Sequence[str], debut: int, fin: int) -> None:
        self.paires = list(paires)
        self.rang = {p: i for i, p in enumerate(self.paires)}
        self.jour0 = debut // 86400
        self.n_jours = max(1, (fin - debut) // 86400)
        self.comptes: dict[tuple[int, str], dict[int, list[int]]] = {
            (k, p): {} for k in range(len(CASES)) for p in PERIODES}
        self.statuts: Counter = Counter()
        self.donnees: Counter = Counter()
        self.n_decisions = 0

    def bloc_de(self, paire: str, ts_sec: int) -> int:
        jour = min(self.n_jours - 1, max(0, ts_sec // 86400 - self.jour0))
        return self.rang[paire] * self.n_jours + jour

    def paire_du_bloc(self, bloc: int) -> str:
        return self.paires[bloc // self.n_jours]

    def compter(self, case: int, periode: str, bloc: int, cote: int,
                issue: int) -> None:
        """Le rebond gagne si le prix va du côté d'arrivée, la cassure s'il
        va de l'autre ; une égalité est une perte pour les deux."""
        x = self.comptes[(case, periode)].get(bloc)
        if x is None:
            x = self.comptes[(case, periode)][bloc] = [0, 0, 0]
        x[0 if issue == cote else (1 if issue == -cote else 2)] += 1


# --------------------------------------------------------------------------- #
# Une paire
# --------------------------------------------------------------------------- #

def issue_aux_ticks(ticks: en.Ticks, decision_ms: int, echeance_sec: int,
                    fin_ms: int) -> tuple[str, int | None]:
    """(statut, issue) d'une décision : hausse +1, baisse −1, égalité 0."""
    entree_ms = decision_ms + DELAI_ENTREE_MS
    sortie_ms = decision_ms + 1000 * echeance_sec
    if sortie_ms > fin_ms:
        return STATUTS[1], None
    if not ticks.continu(entree_ms, sortie_ms):
        return STATUTS[2], None
    entree = ticks.prix_a(entree_ms)
    if entree is None or entree_ms - entree[0] > FRAICHEUR_MS:
        return STATUTS[3], None
    sortie = ticks.prix_a(sortie_ms)
    if sortie is None or sortie_ms - sortie[0] > FRAICHEUR_MS:
        return STATUTS[4], None
    return JUGEE, _signe(sortie[1] - entree[1])


def passer_la_paire(nom: str, s: nv.SerieU, ticks: en.Ticks,
                    payout_a: Callable[[float], float | None],
                    separation: int, fin: int, cumuls: Cumuls,
                    respirer: Callable[[], None]) -> int:
    """Les décisions d'une paire, leurs issues aux ticks à chaque échéance
    et leurs comptes. Rend le nombre de décisions jugées (une par case)."""
    n = 0
    fin_ms = fin * 1000
    dernier_oubli = 0
    for compteur, (i, declenchees) in enumerate(signaux(s)):
        decision = s.ts[i] + 60
        if decision - dernier_oubli >= 3600:
            ticks.oublier_avant(decision - 120)
            dernier_oubli = decision
        if compteur % PAUSE_SIGNAUX == PAUSE_SIGNAUX - 1:
            respirer()
        entree_sec = decision + DELAI_ENTREE_MS // 1000
        periode = EXPLORATION if entree_sec < separation else VALIDATION
        payout = payout_a(entree_sec)
        jouable = payout is not None and payout >= en.FLUX_MIN
        bloc = cumuls.bloc_de(nom, entree_sec)
        for e, echeance in enumerate(ECHEANCES):
            if jouable:
                statut, issue = issue_aux_ticks(ticks, decision * 1000,
                                                echeance, fin_ms)
            else:
                statut, issue = STATUTS[0], None
            for d, cote in declenchees:
                case = d * len(ECHEANCES) + e
                cumuls.statuts[(periode, case, statut)] += 1
                if issue is not None:
                    cumuls.compter(case, periode, bloc, cote, issue)
                    n += 1
    cumuls.n_decisions += n
    return n


# --------------------------------------------------------------------------- #
# Les cases et les verdicts
# --------------------------------------------------------------------------- #

def cases(cumuls: Cumuls, tirages: en.Tirages) -> list[dict[str, Any]]:
    """Une ligne par case × période ; le sens choisi en exploration (la
    cassure si elle gagne strictement plus souvent) est gardé en
    validation, où les cases retenues reçoivent l'IC et la p du bootstrap
    par blocs."""
    lignes = []
    for k, (definition, echeance) in enumerate(CASES):
        explo = cumuls.comptes[(k, EXPLORATION)].values()
        choisi = 1 if (sum(x[1] for x in explo)
                       > sum(x[0] for x in explo)) else 0
        par_per = {}
        for per in PERIODES:
            par_bloc = cumuls.comptes[(k, per)]
            rebond = sum(x[0] for x in par_bloc.values())
            cassure = sum(x[1] for x in par_bloc.values())
            n = sum(sum(x) for x in par_bloc.values())
            gains = cassure if choisi else rebond
            bas, haut = en.wilson(gains, n)
            par_per[per] = {
                "definition": definition, "echeance_sec": echeance,
                "periode": per, "n": n, "gains_rebond": rebond,
                "gains_cassure": cassure, "egalites": n - rebond - cassure,
                "taux_rebond": rebond / n if n else None,
                "sens_choisi": CASSURE if choisi else REBOND,
                "taux": gains / n if n else None, "ic_bas": bas,
                "ic_haut": haut, "p": None, "verdict": ""}
        x, v = par_per[EXPLORATION], par_per[VALIDATION]
        if (x["n"] >= N_EXPLO_MIN and x["taux"] >= POINT_MORT
                and v["n"] >= N_VALID_MIN):
            par_bloc = cumuls.comptes[(k, VALIDATION)]
            gb = {b: float(y[choisi]) for b, y in par_bloc.items()}
            nb = {b: float(sum(y)) for b, y in par_bloc.items()}
            v["ic_bas"], v["ic_haut"], v["p"] = tirages.ratio(gb, nb,
                                                              v["taux"])
        lignes += [x, v]
    return lignes


def verdicts(lignes: list[dict[str, Any]]) -> None:
    par_cle = {(l["definition"], l["echeance_sec"], l["periode"]): l
               for l in lignes}
    jugees: dict[str, float] = {}
    cles: dict[str, dict] = {}
    for (definition, echeance, per), l in par_cle.items():
        if per != EXPLORATION:
            continue
        val = par_cle[(definition, echeance, VALIDATION)]
        if l["n"] < N_EXPLO_MIN:
            l["verdict"] = "trop peu en exploration"
        elif l["taux"] < POINT_MORT:
            l["verdict"] = "non retenue en exploration"
        elif val["n"] < N_VALID_MIN or val["p"] is None:
            l["verdict"] = "retenue, trop peu en validation"
            val["verdict"] = "trop peu en validation"
        else:
            l["verdict"] = "retenue en exploration"
            jugees[f"{definition}|{echeance}"] = val["p"]
            cles[f"{definition}|{echeance}"] = val
    decouvertes = em.benjamini_hochberg(jugees) if jugees else {}
    for cle, val in cles.items():
        val["verdict"] = ("validée (BH 10 %)" if decouvertes[cle]
                          and val["taux"] > POINT_MORT else "non reproduite")


def attendues_au_hasard(lignes: Sequence[Mapping[str, Any]]) -> float:
    """Combien de cases passeraient l'exploration par pur hasard : sans
    lien, chaque sens gagne (1 − part des égalités) / 2 des décisions, et
    la case prend le meilleur des deux."""
    total = 0.0
    for l in lignes:
        n = l["n"]
        if l["periode"] != EXPLORATION or n < N_EXPLO_MIN:
            continue
        q = (1 - l["egalites"] / n) / 2
        sigma = math.sqrt(q * (1 - q) / n)
        if sigma <= 0:
            continue
        z = (POINT_MORT - q) / sigma
        total += min(1.0, 2 * (1 - 0.5 * (1 + math.erf(z / math.sqrt(2)))))
    return total


def analyser(cumuls: Cumuls) -> list[dict[str, Any]]:
    blocs = sorted({b for (_, p), d in cumuls.comptes.items()
                    if p == VALIDATION for b in d})
    lignes = cases(cumuls, en.Tirages(blocs))
    verdicts(lignes)
    return lignes


# --------------------------------------------------------------------------- #
# L'avancement
# --------------------------------------------------------------------------- #

_ETAT: dict[str, Any] = {}


def avancement() -> str | None:
    etat = dict(_ETAT)
    if not etat:
        return None
    minutes = (time.monotonic() - etat["debut"]) / 60
    faites, total = etat.get("faites", 0), etat.get("total", 0)
    texte_ = (f"{etat['etape']} ; {faites}/{total} paires ; "
              f"{en._entier(etat.get('signaux', 0))} décisions jugées ; "
              f"{minutes:.0f} min")
    debut_paires = etat.get("debut_paires")
    if debut_paires is not None and 0 < faites < total:
        par_paire = (time.monotonic() - debut_paires) / 60 / faites
        texte_ += (f" ; fin des paires dans "
                   f"~{par_paire * (total - faites):.0f} min")
    texte_ += f" ; {memoire.resume()}"
    if etat.get("rss_max"):
        texte_ += f" ; pic de l'étude {etat['rss_max']:.0f} Mo"
    return texte_


def _mesurer_memoire() -> None:
    rss = memoire.residente()
    if rss is not None and rss > _ETAT.get("rss_max", 0):
        _ETAT["rss_max"] = rss


# --------------------------------------------------------------------------- #
# La passe en lecture seule
# --------------------------------------------------------------------------- #

def passer(paires: Sequence[str], debut: int, separation: int, fin: int,
           base_de, lue, respirer: Callable[[], None]) -> Cumuls:
    cumuls = Cumuls(paires, debut, fin)
    _ETAT.update(total=len(paires), debut_paires=time.monotonic())
    for rang, nom in enumerate(paires):
        _ETAT.update(etape=f"paire {nom}", faites=rang)
        s, payout_a, ticks = im._lire_paire(nom, debut, fin, base_de, lue,
                                            cumuls.donnees, respirer)
        cumuls.donnees[("bougies", nom)] += len(s)
        passer_la_paire(nom, s, ticks, payout_a, separation, fin, cumuls,
                        respirer)
        cumuls.donnees[("chemins illisibles", nom)] += ticks.illisibles
        _ETAT.update(signaux=cumuls.n_decisions)
        del s, ticks
        respirer()
    return cumuls


def etude(lue_brute, active_brute, course=None, *,
          nom_lecture: str = "relève", maintenant: float | None = None,
          respirer: Callable[[], None] | None = None,
          essai: bool = False, version: str | None = None
          ) -> tuple[str, list[tuple[bytes, str, str]]]:
    """(rapport, fichiers). Les deux bases sont déjà en lecture seule ;
    `active_brute` peut être None. `essai` : le contrôle technique, sans
    aucun taux."""
    em.exiger_le_gel(PARAMETRES, EMPREINTE)
    pause = respirer or (lambda: time.sleep(RESPIRATION_SEC))

    def respirer() -> None:
        _mesurer_memoire()
        pause()

    maintenant = time.time() if maintenant is None else maintenant
    t0 = time.monotonic()
    fin = int(maintenant) // 86400 * 86400
    if fin <= FIN_EXPLORATION and not essai:
        return ("🧭 L'exploration court jusqu'au 02/11 : rien à valider "
                "encore."), []
    _ETAT.clear()
    _ETAT.update(debut=t0, etape="résumés des bases", faites=0, total=0,
                 signaux=0, rss_depart=memoire.residente())
    try:
        if essai:
            return _essai(lue_brute, active_brute, nom_lecture, fin,
                          respirer, t0, version), []
        return _etude(lue_brute, active_brute, nom_lecture, fin, respirer,
                      t0, version)
    finally:
        _ETAT.clear()


def _etude(lue_brute, active_brute, nom_lecture, fin, respirer, t0,
           version=None):
    lue, active, lecture, resume_lue, divergents, base_de = en._bases(
        lue_brute, active_brute, nom_lecture, DEBUT, fin)
    paires = sorted({p for (table, p, _) in resume_lue if table == "candles"})
    cumuls = passer(paires, DEBUT, FIN_EXPLORATION, fin, base_de, lue,
                    respirer)
    _ETAT.update(etape="cases et rapport", faites=len(paires))
    lignes = analyser(cumuls)
    meta = {"lecture": lecture, "fin": fin, "debut": DEBUT,
            "separation": FIN_EXPLORATION, "paires": paires,
            "divergents": len(divergents),
            "requetes": sum(lue.requetes.values()) + (
                sum(active.requetes.values()) if active is not None else 0),
            "refusees": lue.refusees + (active.refusees if active else 0),
            "temps": time.monotonic() - t0, "version": version,
            "rss_depart": _ETAT.get("rss_depart"),
            "rss_max": _ETAT.get("rss_max")}
    return texte(cumuls, lignes, meta), fichiers(cumuls, lignes, resume_lue)


def _essai(lue_brute, active_brute, nom_lecture, fin, respirer, t0,
           version=None) -> str:
    """Le contrôle technique : la paire la plus fournie en ticks, sur les
    `JOURS_ESSAI` derniers jours complets, le premier jouant l'exploration
    et le second la validation. Aucun taux n'est montré."""
    debut = max(DEBUT, fin - JOURS_ESSAI * 86400)
    lue, active, lecture, resume_lue, divergents, base_de = en._bases(
        lue_brute, active_brute, nom_lecture, debut, fin)
    t_resumes = time.monotonic() - t0
    min_ticks: Counter = Counter()
    for (table, p, _), v in resume_lue.items():
        if table == "tick_paths" and v and v[0]:
            min_ticks[p] += v[0]
    entete = ("🧭 <b>Essai technique /zones</b> : il ne compte pas, et aucun "
              "taux n'y est montré."
              + (f"\nVersion déployée : {html.escape(version)}."
                 if version else ""))
    if not min_ticks:
        return (entete + f"\nAucun tick entre le {en._utc(debut)} et le "
                f"{en._utc(fin - 86400)} : rien à essayer.")
    nom = max(sorted(min_ticks), key=lambda p: min_ticks[p])
    separation = min(fin, debut + 86400)
    jours = max(1, (fin - DEBUT) // 86400)
    n_paires = len({p for (table, p, _) in resume_lue if table == "candles"}
                   | set(min_ticks))
    t1 = time.monotonic()
    try:
        cumuls = passer([nom], debut, separation, fin, base_de, lue,
                        respirer)
        t_paire = time.monotonic() - t1
        lignes = analyser(cumuls)
        texte(cumuls, lignes, {
            "lecture": lecture, "fin": fin, "debut": debut,
            "separation": separation, "paires": [nom],
            "divergents": len(divergents), "requetes": 0, "refusees": 0,
            "temps": 0.0})
        tailles = sum(len(c) for c, _, _ in fichiers(cumuls, lignes,
                                                      resume_lue))
        jugees = sum(nb for (_, _, st), nb in cumuls.statuts.items()
                     if st == JUGEE)
        suite = (f"Bougies lues : {en._entier(im.len_bougies(cumuls))} ; "
                 f"{im.jours_de_ticks(cumuls)} ; "
                 f"décisions jugées (toutes cases) : {en._entier(jugees)} ; "
                 f"cases, rapport et fichiers : passés "
                 f"({tailles // 1024} Kio de fichiers, jetés).")
    except Exception as erreur:                          # noqa: BLE001
        log.exception("Essai /zones : la suite a échoué")
        t_paire = time.monotonic() - t1
        suite = ("⚠ Zones ou rapport en échec : "
                 + html.escape(f"{type(erreur).__name__}: {erreur}")[:300])
    t_total = time.monotonic() - t0
    projection = (t_paire * n_paires * jours / JOURS_ESSAI
                  + t_resumes * jours / JOURS_ESSAI) / 60
    rss_depart, rss_max = _ETAT.get("rss_depart"), _ETAT.get("rss_max")
    if rss_depart is not None and rss_max is not None:
        memoire_txt = (f"Mémoire du processus : {rss_depart:.0f} Mo au "
                       f"départ, pic {rss_max:.0f} Mo pendant l'essai ; "
                       f"{memoire.resume()}. Une paire à la fois : la "
                       "mémoire ne croît pas avec le nombre de paires.")
    else:
        memoire_txt = f"Mémoire : {memoire.resume()}."
    requetes = sum(lue.requetes.values()) + (
        sum(active.requetes.values()) if active is not None else 0)
    refusees = lue.refusees + (active.refusees if active else 0)
    return "\n".join([
        entete,
        "Bases : " + ", ".join(f"{html.escape(n)} : {html.escape(v)}"
                               for n, v in lecture.items())
        + ". Rien n'est écrit en base, aucun ordre.",
        f"Paire essayée : {html.escape(nom)} (la plus fournie en ticks), du "
        f"{en._utc(debut)} au {en._utc(fin - 86400)} ({JOURS_ESSAI} jours, "
        "le premier en exploration, le second en validation).",
        suite,
        f"Durées : résumés des bases {t_resumes:.0f} s, paire {t_paire:.0f} "
        f"s, total {t_total:.0f} s ; requêtes {requetes}, refusées "
        f"{refusees}.",
        memoire_txt,
        f"Projection prudente de /zones complet ({n_paires} "
        f"paire{'s' if n_paires > 1 else ''} × {jours} jours) : environ "
        f"{max(1, round(projection))} min.",
        "➡ Si l'essai est passé, lancez /zones ; un point d'avancement "
        "arrive après 2 minutes, puis toutes les 10 minutes.",
    ])


# --------------------------------------------------------------------------- #
# Le rapport et les fichiers
# --------------------------------------------------------------------------- #

def _pct(x) -> str:
    return "—" if x is None else f"{100 * x:.1f}".replace(".", ",")


def _echeance(sec: int) -> str:
    return f"{sec // 60} min"


def texte(cumuls: Cumuls, lignes, meta: Mapping) -> str:
    fin, paires = meta["fin"], meta["paires"]
    par_cle = {(l["definition"], l["echeance_sec"], l["periode"]): l
               for l in lignes}
    morceaux = [
        "🧭 <b>Nouvelles zones clés</b> : Z1 (où le marché s'est attardé) "
        "et Z2 (respectée trois fois), jouées aux ticks dans les deux sens, "
        "sur toutes les paires (recherche isolée, lecture seule)",
        "Bases : " + ", ".join(f"{html.escape(n)} : {html.escape(v)}"
                               for n, v in meta["lecture"].items())
        + f" ; requêtes refusées : {meta['refusees']}. Rien n'a été écrit "
        "en base, aucun ordre.",
        f"Gel vérifié : empreinte {EMPREINTE[:8]}…",
        f"<b>Données</b> : {len(paires)} "
        f"paire{'s' if len(paires) > 1 else ''}, du {en._utc(meta['debut'])}"
        f" au {en._utc(fin - 86400)} ; exploration jusqu'au "
        f"{en._utc(meta['separation'] - 86400)}, validation ensuite ; "
        f"{en._entier(im.len_bougies(cumuls))} bougies M1 ; "
        f"{im.jours_de_ticks(cumuls)} ; jours lus sur l'active : "
        f"{meta['divergents']}.",
        "<b>La règle</b> : une touche respectée de la zone (la bougie y vient "
        "et clôture sans la franchir) décide à sa clôture ; entrée 2 s après, "
        "sortie à 1, 5 ou 15 minutes. <b>Rebond</b> : la zone tient (venant "
        "d'en haut, on achète) ; <b>cassure</b> : elle cède. Une égalité est "
        "une perte ; seules les minutes jouables (flux ≥ 84) comptent.",
        "<b>Décisions jugées</b> (à 1 min), exploration → validation : "
        + " ; ".join(
            f"{d.replace('_', ' ')} "
            f"{en._entier(par_cle[(d, ECHEANCES[0], EXPLORATION)]['n'])} → "
            f"{en._entier(par_cle[(d, ECHEANCES[0], VALIDATION)]['n'])}"
            for d in DEFINITIONS) + ".",
        "<b>Taux du rebond</b> (la cassure gagne le reste, égalités ôtées), "
        "exploration → validation, à " + " · ".join(
            _echeance(e) for e in ECHEANCES) + " :"]
    for d in DEFINITIONS:
        morceaux.append(
            f"• {LIBELLES[d]} : " + " · ".join(
                f"{_pct(par_cle[(d, e, EXPLORATION)]['taux_rebond'])} → "
                f"{_pct(par_cle[(d, e, VALIDATION)]['taux_rebond'])}"
                for e in ECHEANCES))
    retenues = [l for l in lignes if l["periode"] == EXPLORATION
                and l["verdict"].startswith("retenue")]
    validees = [l for l in lignes if l["verdict"] == "validée (BH 10 %)"]
    if retenues:
        morceaux.append("<b>Cases retenues en exploration</b> (leur sens "
                        "atteint 52,08 %), exploration → validation :")
        for l in retenues:
            v = par_cle[(l["definition"], l["echeance_sec"], VALIDATION)]
            marque = "✅" if v["verdict"].startswith("validée") else "★"
            morceaux.append(
                f"• {marque} {LIBELLES[l['definition']]}, "
                f"{_echeance(l['echeance_sec'])}, {l['sens_choisi']} : "
                f"{_pct(l['taux'])} % sur {en._entier(l['n'])} → "
                f"{_pct(v['taux'])} % sur {en._entier(v['n'])}"
                + (f" [{_pct(v['ic_bas'])} ; {_pct(v['ic_haut'])}]"
                   if v["p"] is not None else "")
                + f" ; {v['verdict'] or l['verdict']}.")
    hasard = f"{attendues_au_hasard(lignes):.1f}".replace(".", ",")
    s_r = "s" if len(retenues) > 1 else ""
    s_v = "s" if len(validees) > 1 else ""
    morceaux.append(
        f"<b>Bilan</b> : {len(retenues)} case{s_r} retenue{s_r} en "
        f"exploration sur {len(CASES)}, quand le hasard en donnerait "
        f"environ {hasard} ; {len(validees)} case{s_v} validée{s_v}.")
    if validees:
        morceaux.append("Une case validée n'est pas une stratégie : elle se "
                        "gèle, puis se confirme sur des jours futurs, sans "
                        "argent réel.")
    else:
        morceaux.append(
            "Ni le rebond ni la cassure de ces zones ne battent le point "
            "mort de 52,08 % hors échantillon.")
    duree = f"{meta['temps'] / 60:.1f}".replace(".", ",")
    pied = f"Requêtes : {meta['requetes']}. Durée : {duree} min."
    if meta.get("rss_max") is not None:
        pied += (f" Mémoire : pic {meta['rss_max']:.0f} Mo pendant l'étude"
                 + (f" (départ {meta['rss_depart']:.0f} Mo)"
                    if meta.get("rss_depart") is not None else "") + ".")
    if meta.get("version"):
        pied += f" Version : {html.escape(meta['version'])}."
    morceaux.append(pied)
    return "\n".join(morceaux)


COLONNES_CASES = ("definition", "echeance_sec", "periode", "n",
                  "gains_rebond", "gains_cassure", "egalites", "taux_rebond",
                  "sens_choisi", "taux", "ic_bas", "ic_haut", "p", "verdict")
COLONNES_DETAILS = ("definition", "echeance_sec", "sens_choisi", "periode",
                    "paire", "n", "gains", "taux", "ic_bas", "ic_haut")
COLONNES_STATUTS = ("periode", "definition", "echeance_sec", "statut",
                    "nombre")


def _details(cumuls: Cumuls, lignes) -> list[dict[str, Any]]:
    """Les cases retenues, par période et par paire."""
    sortie = []
    for l in lignes:
        if not (l["periode"] == EXPLORATION
                and l["verdict"].startswith("retenue")):
            continue
        k = case_de(l["definition"], l["echeance_sec"])
        choisi = 1 if l["sens_choisi"] == CASSURE else 0
        for per in PERIODES:
            par_paire: dict[str, list[int]] = {}
            for b, x in cumuls.comptes[(k, per)].items():
                y = par_paire.setdefault(cumuls.paire_du_bloc(b), [0, 0])
                y[0] += x[choisi]
                y[1] += sum(x)
            for p, (g, n) in sorted(par_paire.items()):
                bas, haut = en.wilson(g, n)
                sortie.append({
                    "definition": l["definition"],
                    "echeance_sec": l["echeance_sec"],
                    "sens_choisi": l["sens_choisi"], "periode": per,
                    "paire": p, "n": n, "gains": g,
                    "taux": g / n if n else None, "ic_bas": bas,
                    "ic_haut": haut})
    return sortie


def fichiers(cumuls: Cumuls, lignes, resume) -> list[tuple[bytes, str, str]]:
    statuts = [{"periode": p, "definition": CASES[k][0],
                "echeance_sec": CASES[k][1], "statut": st, "nombre": nb}
               for (p, k, st), nb in sorted(
                   cumuls.statuts.items(),
                   key=lambda kv: (PERIODES.index(kv[0][0]), kv[0][1],
                                   STATUTS.index(kv[0][2])))]
    jours: dict[tuple[str, int], dict[str, Any]] = {}
    for (table, p, j), v in resume.items():
        d = jours.setdefault((p, j), {"paire": p, "jour": en._utc(
            j * 86400, "%Y-%m-%d")})
        if table == "candles" and v:
            d["minutes_bougies"] = v[0]
        elif table == "tick_paths" and v:
            d["minutes_ticks"] = v[0]
        elif table == "payouts" and v:
            d["releves_payout"] = v[0]
    donnees = [jours[k] for k in sorted(jours)]
    return [
        (en._csv(lignes, COLONNES_CASES), "zones_cases.csv",
         "Une ligne par définition × échéance × période : gains en rebond et "
         "en cassure, égalités, sens choisi, taux, IC, verdict"),
        (en._csv(_details(cumuls, lignes), COLONNES_DETAILS),
         "zones_details.csv", "Les cases retenues, par paire"),
        (en._csv(statuts, COLONNES_STATUTS), "zones_statuts.csv",
         "Les décisions jugées et écartées, par motif"),
        (en._csv(donnees, ("paire", "jour", "minutes_bougies",
                           "minutes_ticks", "releves_payout")),
         "zones_donnees.csv", "Les données lues, par paire et par jour"),
    ]
