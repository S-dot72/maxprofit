"""
Imiter les traders des vidéos TikTok du 29/11 : une étude ISOLÉE, en
LECTURE SEULE.

Protocole figé : `docs/preinscription_imitation.json`, empreinte 704a7d5c…
La passe refuse de tourner si `PARAMETRES` ne donnent plus cette empreinte.

Les trois vidéos viennent d'un même compte et suivent une même méthode :
des trades d'une minute en M1, autour de niveaux horizontaux placés aux
extrêmes récents. Elle est codée en cinq règles, sur des fenêtres de 15, 30
et 60 bougies :
- repli dans la tendance ;
- rejet d'un niveau ;
- cassure d'un niveau ;
- retour sur un niveau cassé ;
- leur combinaison.

Chaque décision se joue aux ticks, de la clôture + 2 s à la clôture + 60 s.
Les 15 cases sont jugées en exploration puis en validation. Les séances de
5 et 8 décisions sont comptées et comparées au hasard d'une pièce.

Une passe par paire, dans l'ordre du temps : les signaux se calculent au
fil des bougies (deques monotones pour les extrêmes, médiane glissante des
étendues), l'issue aux ticks une fois par bougie qui déclenche, et seuls
des comptes sont gardés.

Elle n'importe ni la course, ni l'exécution des ordres, ni la collecte.
Sorties en CSV seulement, aucune écriture en base. Rien n'est ventilé par
heure : la confirmation EURJPY 22 h reste aveugle.
"""

from __future__ import annotations

import html
import json
import logging
import math
import time
from bisect import bisect_left, bisect_right, insort
from collections import Counter, deque
from typing import Any, Callable, Iterator, Mapping, Sequence

from maxprofit.apprentissage import etude_micro as em
from maxprofit.core import memoire
from maxprofit.live import engulfing as en
from maxprofit.live import niveaux as nv
from maxprofit.live.selection3 import PAYOUT_AVANT, PAYOUTS_DU_JOUR

log = logging.getLogger(__name__)

PARAMETRES: dict[str, Any] = json.loads(r"""
{
  "objet": "Imiter, règle par règle, la méthode des traders des trois vidéos TikTok du 29/11 (un même compte : AUD/NZD OTC, USD/BRL OTC et NZD/JPY OTC, bougies M1, trades d'une minute, lignes horizontales aux extrêmes récents), sur toutes les paires et tous les jours collectés : leurs règles battent-elles le point mort de 52,0833 % hors échantillon, et à quelle fréquence produisent-elles des séances comme celles des vidéos ?",
  "demande": "29/11 : « Analyse ce qu'il fait dans la vidéo essaie de faire comme lui … il fait 7/8 essaie d'en faire de même dans les codes », puis deux vidéos de plus : « Je te donne les vidéos de ceux qui gagnent »",
  "videos": {
    "video_1": "AUD/NZD OTC, compte « QT Real », 40 $ par trade, payout 92 %, échéance à la minute suivante (10 h 03 à 10 h 09, UTC−5). Lignes à 1,13299 (plus haut de la demi-heure) et 1,12637 (plus bas récent). 8 trades en 5 décisions : 2 ventes sur un repli dans la baisse (gagnées), 1 achat vers le support cassé juste après la cassure (gagné), 1 vente au retour sous le support cassé (perdue), 2 ventes au retour sur le support cassé (gagnées), 2 ventes après une grande bougie rouge qui casse le plus bas (gagnées).",
    "video_2": "USD/BRL OTC (paire non collectée), 50 $ par trade, payout 92 %, durée fixe d'une minute. Lignes à 4,2341 et 4,2066, les bornes de l'étendue récente ; ventes et achats aux abords de ces lignes et de lignes de tendance tracées.",
    "video_3": "NZD/JPY OTC, 60 $ par trade, payout 92 %, échéance à la minute suivante (9 h 12 à 9 h 17, UTC−5). Lignes à 87,622 (haut de l'étendue) et 87,446. 5 trades en 4 décisions : 1 achat à la cassure de 87,622 (gagné), 1 vente au-dessus du niveau cassé, vers lui (gagnée), 1 vente au-dessus du niveau (perdue), 2 ventes sur le niveau (gagnées).",
    "lecture": "une même méthode : des niveaux horizontaux aux extrêmes des 15 à 60 dernières minutes, la tendance lue sur ces extrêmes, et des trades d'une minute sur quatre situations : le repli dans la tendance, le rejet d'un niveau, la cassure d'un niveau (dans son sens, ou vers le niveau cassé : les deux sens sont dans les vidéos), le retour sur un niveau cassé. Les mises doublées ne changent pas le taux : ce sont des décisions qui se comptent."
  },
  "donnees": {
    "bougies": "candles M1 complètes, lues sur la relève (ou l'archive) ; un jour dont le résumé diffère de l'active est lu sur l'active",
    "ticks": "tick_paths, mêmes règles",
    "payouts": "payouts (points de changement), mêmes règles",
    "paires": "toutes les paires qui ont des bougies M1 dans la période (USD/BRL n'en fait pas partie)",
    "debut_utc": "2026-10-06T00:00:00Z",
    "fin_exploration_utc": "2026-11-03T00:00:00Z",
    "fin_validation": "début du jour UTC du lancement : seuls des jours complets sont lus"
  },
  "fenetres_bougies": [15, 30, 60],
  "definitions": {
    "fenetre": "pour la bougie i et la fenêtre N : le plus haut H et le plus bas B des bougies i − N + 1 à i, et les rangs tH, tB de leurs dernières occurrences",
    "fenetre_precedente": "Hp et Bp : le plus haut et le plus bas des N bougies qui précèdent i (i − N à i − 1)",
    "tendance": "baissière si tH < tB (le plus haut est plus ancien que le plus bas), haussière si tB < tH, aucune si tH = tB",
    "cassure": "la bougie j casse à la baisse si sa clôture est strictement sous Bp(j), au niveau Bp(j) ; à la hausse si sa clôture est strictement au-dessus de Hp(j), au niveau Hp(j)",
    "mediane": "e(i) : médiane des étendues (haut − bas) des 50 bougies qui précèdent i (médiane de 50 valeurs : moyenne des 25e et 26e)",
    "continuite": "les 120 bougies qui finissent en i se suivent, minute après minute"
  },
  "regles": {
    "repli": "tendance baissière, bougie i verte (clôture > ouverture) et clôture sous le milieu (H + B) / 2 : vente ; tendance haussière, bougie i rouge et clôture au-dessus du milieu : achat",
    "rejet": "le haut de i atteint Hp (haut ≥ Hp) et la clôture reste au plus à Hp : vente ; le bas de i atteint Bp et la clôture reste au moins à Bp : achat ; les deux à la fois : rien",
    "cassure": "la bougie i casse à la hausse : achat ; à la baisse : vente",
    "retest": "la dernière cassure des bougies i − 5 à i − 1 (la plus récente, dans un sens ou l'autre) a eu lieu au niveau S, et la clôture de i est à moins d'une demi-étendue médiane de S (|clôture − S| ≤ e(i) / 2) : trade dans le sens de cette cassure",
    "combinee": "les règles repli, rejet, cassure et retest qui se déclenchent sur i, si elles vont toutes dans le même sens : trade dans ce sens ; si elles se contredisent : rien"
  },
  "execution": {
    "decision": "à la clôture de la bougie i",
    "entree": "dernier tick connu 2 s après la décision, daté de 10 s au plus",
    "sortie": "dernier tick connu 60 s après la décision (la fin de la minute suivante, comme dans les vidéos), daté de 10 s au plus",
    "continuite": "les minutes de l'entrée à la sortie ont leur chemin de ticks",
    "issue": "hausse si la sortie dépasse strictement l'entrée, baisse si elle est strictement en dessous, égalité sinon ; une égalité est une perte",
    "jouable": "dernier payout du flux relevé au plus tard à l'entrée ≥ 84",
    "periode_et_bloc": "ceux du jour UTC de l'entrée ; il n'y a pas d'épisodes, la dépendance entre décisions voisines est prise en compte par le bootstrap par blocs paire × jour"
  },
  "cases": "5 règles × 3 fenêtres = 15 cases ; chaque case choisit en exploration entre « comme eux » (le sens donné par la règle) et « à l'inverse » (à l'inverse s'il gagne strictement plus souvent), et garde ce choix en validation",
  "seances": "pour chaque case, dans le sens « comme eux » : par paire et par période, les décisions dans l'ordre du temps, coupées en blocs consécutifs disjoints de 5 décisions puis de 8 décisions ; la part des blocs de 5 avec au moins 4 gains (le hasard d'une pièce : 6/32 = 18,75 %) et des blocs de 8 avec au moins 7 gains (9/256 = 3,52 %), et la plus longue série de gains (paire et jour, sans heure) ; descriptif, sans verdict",
  "selection": {
    "exploration": "jours du 06/10 au 02/11 : une case est retenue si son sens choisi atteint 52,0833 % sur au moins 300 décisions jouables",
    "validation": "jours du 03/11 à la veille du lancement : chaque case retenue est jugée dans son sens contre 52,0833 %, avec au moins 100 décisions ; p unilatérale du bootstrap par blocs paire × jour (1 000 tirages, graine 7) ; Benjamini-Hochberg à 10 % sur les cases jugées",
    "verdict": "validée si BH la retient et que son taux dépasse 52,0833 % ; sinon non reproduite",
    "confirmation": "une case validée n'est pas une stratégie : elle est gelée, puis confirmée sur des jours postérieurs au lancement, avant tout essai en démo"
  },
  "rapport": "aucune ventilation par heure ni par paire × heure (la confirmation EURJPY 22 h reste aveugle) ; pour chaque case, les taux « comme eux » en exploration et en validation, le sens choisi et le verdict ; les séances ; le détail par paire et par sens des cases retenues",
  "interdits": [
    "lecture seule : aucune écriture en base, sortie en CSV seulement",
    "aucun appel à l'exécution des ordres, aucun changement de la course, de la collecte, de ZoneH1, des échéances ni des configurations",
    "aucune règle, aucune fenêtre ni aucun réglage ne s'ajoute ou ne se rechoisit après le gel",
    "aucun argent réel sur une case validée avant sa confirmation, et pas même après sans un essai en démo"
  ]
}
""")
EMPREINTE = "704a7d5cfcdbb7c00e81b466286a0952417affb52d0effb55e1ec83601b21a7a"

DEBUT = en._instant(PARAMETRES["donnees"]["debut_utc"])
FIN_EXPLORATION = en._instant(PARAMETRES["donnees"]["fin_exploration_utc"])
FENETRES: tuple[int, ...] = tuple(PARAMETRES["fenetres_bougies"])
POINT_MORT = en.POINT_MORT
EXPLORATION, VALIDATION = en.EXPLORATION, en.VALIDATION
PERIODES = (EXPLORATION, VALIDATION)
DELAI_ENTREE_MS = 2_000
DELAI_SORTIE_MS = 60_000
FRAICHEUR_MS = 10_000
N_MEDIANE = 50
N_CONTINU = 120
RECUL_RETEST = 5
N_EXPLO_MIN = 300
N_VALID_MIN = 100
JOURS_ESSAI = 2
RESPIRATION_SEC = 0.02
PAUSE_BOUGIES = 2000

REGLES: tuple[str, ...] = ("repli", "rejet", "cassure", "retest",
                           "combinee")
LIBELLES = {"repli": "repli dans la tendance",
            "rejet": "rejet d'un niveau",
            "cassure": "cassure d'un niveau",
            "retest": "retour sur un niveau cassé",
            "combinee": "les quatre règles d'accord"}
CASES: tuple[tuple[str, int], ...] = tuple(
    (r, n) for r in REGLES for n in FENETRES)
COMME_EUX, INVERSE = "comme eux", "à l'inverse"
#: Les séances : (taille du bloc, gains au moins, hasard d'une pièce).
SEANCES: tuple[tuple[int, int, float], ...] = ((5, 4, 6 / 32),
                                               (8, 7, 9 / 256))

#: Les statuts des décisions, dans l'ordre des contrôles.
STATUTS: tuple[str, ...] = (
    "non jouable", "fin des données", "minutes manquantes",
    "pas de tick frais à l'entrée", "pas de tick frais à la sortie",
    "jugée")
JUGEE = STATUTS[-1]


def case_de(regle: str, n: int) -> int:
    return REGLES.index(regle) * len(FENETRES) + FENETRES.index(n)


def _signe(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


# --------------------------------------------------------------------------- #
# Les outils glissants
# --------------------------------------------------------------------------- #

class Extremes:
    """Le plus haut et le plus bas des bougies gardées, et le rang de leur
    DERNIÈRE occurrence : deux deques monotones de (rang, valeur)."""

    __slots__ = ("hauts", "bas")

    def __init__(self) -> None:
        self.hauts: deque = deque()
        self.bas: deque = deque()

    def vider(self) -> None:
        self.hauts.clear()
        self.bas.clear()

    def ajouter(self, i: int, haut: float, bas: float) -> None:
        d = self.hauts
        while d and d[-1][1] <= haut:
            d.pop()
        d.append((i, haut))
        d = self.bas
        while d and d[-1][1] >= bas:
            d.pop()
        d.append((i, bas))

    def oublier_avant(self, rang: int) -> None:
        while self.hauts and self.hauts[0][0] < rang:
            self.hauts.popleft()
        while self.bas and self.bas[0][0] < rang:
            self.bas.popleft()


class Mediane:
    """La médiane des `n` dernières valeurs (liste triée et file)."""

    __slots__ = ("n", "file", "triee")

    def __init__(self, n: int) -> None:
        self.n = n
        self.file: deque = deque()
        self.triee: list[float] = []

    def __len__(self) -> int:
        return len(self.file)

    def vider(self) -> None:
        self.file.clear()
        self.triee.clear()

    def ajouter(self, x: float) -> None:
        self.file.append(x)
        insort(self.triee, x)
        if len(self.file) > self.n:
            vieux = self.file.popleft()
            del self.triee[bisect_left(self.triee, vieux)]

    def valeur(self) -> float:
        t, k = self.triee, len(self.triee)
        return t[k // 2] if k % 2 else (t[k // 2 - 1] + t[k // 2]) / 2


# --------------------------------------------------------------------------- #
# Les signaux
# --------------------------------------------------------------------------- #

def regles_de(o: float, h: float, l: float, c: float, haut: float,
              rang_haut: int, bas: float, rang_bas: int, hp: float,
              bp: float, cassure, i: int, e: float) -> dict[str, int]:
    """Le sens « comme eux » de chaque règle qui se déclenche sur la bougie
    i (−1 vente, +1 achat), pour une fenêtre : (haut, bas) et leurs rangs
    sur les N bougies finissant en i, (hp, bp) sur les N qui la précèdent,
    `cassure` la dernière d'avant i (rang, sens, niveau) ou None, `e`
    l'étendue médiane."""
    sens: dict[str, int] = {}
    tendance = (-1 if rang_haut < rang_bas
                else (1 if rang_bas < rang_haut else 0))
    milieu = (haut + bas) / 2
    if tendance == -1 and c > o and c < milieu:
        sens["repli"] = -1
    elif tendance == 1 and c < o and c > milieu:
        sens["repli"] = 1
    touche_haut = h >= hp and c <= hp
    touche_bas = l <= bp and c >= bp
    if touche_haut and not touche_bas:
        sens["rejet"] = -1
    elif touche_bas and not touche_haut:
        sens["rejet"] = 1
    if c > hp:
        sens["cassure"] = 1
    elif c < bp:
        sens["cassure"] = -1
    if (cassure is not None and i - RECUL_RETEST <= cassure[0] <= i - 1
            and abs(c - cassure[2]) <= e / 2):
        sens["retest"] = cassure[1]
    directions = set(sens.values())
    if len(directions) == 1:
        sens["combinee"] = directions.pop()
    return sens


def signaux(s: nv.SerieU) -> Iterator[tuple[int, list[tuple[int, int]]]]:
    """(i, [(case, sens « comme eux »)]) pour chaque bougie i qui déclenche
    au moins une case, dans l'ordre du temps. Rien ne lit au-delà de i."""
    ts, o, h, l, c = s.ts, s.o, s.h, s.l, s.c
    extremes = {n: Extremes() for n in FENETRES}
    cassures: dict[int, tuple | None] = dict.fromkeys(FENETRES)
    mediane = Mediane(N_MEDIANE)
    for i in range(len(s)):
        if i and ts[i] != ts[i - 1] + 60:
            for x in extremes.values():
                x.vider()
            cassures = dict.fromkeys(FENETRES)
            mediane.vider()
        decide = s.continue_(i, N_CONTINU)
        e = mediane.valeur() if len(mediane) == N_MEDIANE else None
        sortie: list[tuple[int, int]] = []
        for n in FENETRES:
            x = extremes[n]
            x.oublier_avant(i - n)
            complete = s.continue_(i, n + 1)
            hp = x.hauts[0][1] if complete else None
            bp = x.bas[0][1] if complete else None
            x.ajouter(i, h[i], l[i])
            x.oublier_avant(i - n + 1)
            if decide:
                (rang_haut, haut), (rang_bas, bas) = x.hauts[0], x.bas[0]
                for regle, sens in regles_de(
                        o[i], h[i], l[i], c[i], haut, rang_haut, bas,
                        rang_bas, hp, bp, cassures[n], i, e).items():
                    sortie.append((case_de(regle, n), sens))
            if complete:
                if c[i] > hp:
                    cassures[n] = (i, 1, hp)
                elif c[i] < bp:
                    cassures[n] = (i, -1, bp)
        mediane.ajouter(h[i] - l[i])
        if sortie:
            yield i, sorted(sortie)


# --------------------------------------------------------------------------- #
# Les cumuls et les séances
# --------------------------------------------------------------------------- #

class Cumuls:
    """Les comptes [comme eux gagné, à l'inverse gagné, égalité] par case ×
    période × bloc paire-jour ; les statuts ; les séances."""

    def __init__(self, paires: Sequence[str], debut: int, fin: int) -> None:
        self.paires = list(paires)
        self.rang = {p: i for i, p in enumerate(self.paires)}
        self.jour0 = debut // 86400
        self.n_jours = max(1, (fin - debut) // 86400)
        self.comptes: dict[tuple[int, str], dict[int, list[int]]] = {
            (k, p): {} for k in range(len(CASES)) for p in PERIODES}
        self.statuts: Counter = Counter()
        self.donnees: Counter = Counter()
        self.seances: dict[tuple[int, str, int], list[int]] = {
            (k, p, t): [0, 0] for k in range(len(CASES)) for p in PERIODES
            for t, _, _ in SEANCES}
        self.records: dict[int, tuple[int, str, int]] = {}
        self.n_decisions = 0
        self._en_cours: dict[tuple[int, int], list[int]] = {}
        self._series: dict[int, int] = {}
        self._contexte: tuple[str, str] | None = None

    def bloc_de(self, paire: str, ts_sec: int) -> int:
        jour = min(self.n_jours - 1, max(0, ts_sec // 86400 - self.jour0))
        return self.rang[paire] * self.n_jours + jour

    def paire_du_bloc(self, bloc: int) -> str:
        return self.paires[bloc // self.n_jours]

    def _changer_de_contexte(self, paire: str, periode: str) -> None:
        """Une nouvelle paire ou une nouvelle période : les blocs de séance
        en cours sont abandonnés, les séries repartent de zéro."""
        if self._contexte != (paire, periode):
            self._contexte = (paire, periode)
            self._en_cours.clear()
            self._series.clear()

    def compter(self, case: int, periode: str, bloc: int, paire: str,
                jour: int, sens: int, issue: int) -> None:
        self._changer_de_contexte(paire, periode)
        par_bloc = self.comptes[(case, periode)]
        x = par_bloc.get(bloc)
        if x is None:
            x = par_bloc[bloc] = [0, 0, 0]
        gain = issue == sens
        x[0 if gain else (1 if issue == -sens else 2)] += 1
        for taille, seuil, _ in SEANCES:
            courant = self._en_cours.setdefault((case, taille), [0, 0])
            courant[0] += gain
            courant[1] += 1
            if courant[1] == taille:
                total = self.seances[(case, periode, taille)]
                total[0] += 1
                total[1] += courant[0] >= seuil
                courant[0] = courant[1] = 0
        serie = self._series.get(case, 0) + 1 if gain else 0
        self._series[case] = serie
        if serie and serie > self.records.get(case, (0, "", 0))[0]:
            self.records[case] = (serie, paire, jour)


# --------------------------------------------------------------------------- #
# Une paire
# --------------------------------------------------------------------------- #

def issue_aux_ticks(ticks: en.Ticks, decision_ms: int, fin_ms: int
                    ) -> tuple[str, int | None]:
    """(statut, issue) d'une décision : hausse +1, baisse −1, égalité 0."""
    entree_ms = decision_ms + DELAI_ENTREE_MS
    sortie_ms = decision_ms + DELAI_SORTIE_MS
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
    """Les signaux d'une paire, leurs issues aux ticks et leurs comptes.
    Rend le nombre de décisions jugées (une par case qui déclenche)."""
    n = 0
    fin_ms = fin * 1000
    dernier_oubli = 0
    for compteur, (i, declenchees) in enumerate(signaux(s)):
        decision = s.ts[i] + 60
        if decision - dernier_oubli >= 3600:
            ticks.oublier_avant(decision - 120)
            dernier_oubli = decision
        if compteur % PAUSE_BOUGIES == PAUSE_BOUGIES - 1:
            respirer()
        entree_sec = decision + DELAI_ENTREE_MS // 1000
        periode = EXPLORATION if entree_sec < separation else VALIDATION
        payout = payout_a(entree_sec)
        if payout is None or payout < en.FLUX_MIN:
            statut, issue = STATUTS[0], None
        else:
            statut, issue = issue_aux_ticks(ticks, decision * 1000, fin_ms)
        for case, _ in declenchees:
            cumuls.statuts[(periode, case, statut)] += 1
        if issue is None:
            continue
        bloc = cumuls.bloc_de(nom, entree_sec)
        jour = entree_sec // 86400
        for case, sens in declenchees:
            cumuls.compter(case, periode, bloc, nom, jour, sens, issue)
            n += 1
    cumuls.n_decisions += n
    return n


# --------------------------------------------------------------------------- #
# Les cases et les verdicts
# --------------------------------------------------------------------------- #

def cases(cumuls: Cumuls, tirages: en.Tirages) -> list[dict[str, Any]]:
    """Une ligne par case × période ; le sens choisi en exploration (à
    l'inverse s'il gagne strictement plus souvent) est gardé en validation,
    où les cases retenues reçoivent l'IC et la p du bootstrap par blocs."""
    lignes = []
    for k, (regle, n_fen) in enumerate(CASES):
        explo = cumuls.comptes[(k, EXPLORATION)].values()
        choisi = 1 if (sum(x[1] for x in explo)
                       > sum(x[0] for x in explo)) else 0
        par_per = {}
        for per in PERIODES:
            par_bloc = cumuls.comptes[(k, per)]
            eux = sum(x[0] for x in par_bloc.values())
            inverse = sum(x[1] for x in par_bloc.values())
            n = sum(sum(x) for x in par_bloc.values())
            gains = inverse if choisi else eux
            bas, haut = en.wilson(gains, n)
            par_per[per] = {
                "regle": regle, "fenetre": n_fen, "periode": per, "n": n,
                "gains_comme_eux": eux, "gains_inverse": inverse,
                "egalites": n - eux - inverse,
                "taux_comme_eux": eux / n if n else None,
                "sens_choisi": INVERSE if choisi else COMME_EUX,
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
    par_cle = {(l["regle"], l["fenetre"], l["periode"]): l for l in lignes}
    jugees: dict[str, float] = {}
    cles: dict[str, dict] = {}
    for (regle, n_fen, per), l in par_cle.items():
        if per != EXPLORATION:
            continue
        val = par_cle[(regle, n_fen, VALIDATION)]
        if l["n"] < N_EXPLO_MIN:
            l["verdict"] = "trop peu en exploration"
        elif l["taux"] < POINT_MORT:
            l["verdict"] = "non retenue en exploration"
        elif val["n"] < N_VALID_MIN or val["p"] is None:
            l["verdict"] = "retenue, trop peu en validation"
            val["verdict"] = "trop peu en validation"
        else:
            l["verdict"] = "retenue en exploration"
            jugees[f"{regle}|{n_fen}"] = val["p"]
            cles[f"{regle}|{n_fen}"] = val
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

def _lire_paire(nom: str, debut: int, fin: int, base_de, lue,
                compte: Counter, respirer: Callable[[], None]):
    """(série M1, payout_a, ticks) d'une paire sur [debut, fin) : bougies
    et payouts lus jour par jour, ticks chargés à la demande."""
    bougies: list[en.Bougie] = []
    changements: list[tuple[int, float]] = []
    ligne = lue.execute(PAYOUT_AVANT, (nom, debut)).fetchone()
    if ligne and ligne[1] is not None:
        changements.append((int(ligne[0]), float(ligne[1])))
    for jour in range(debut // 86400, fin // 86400):
        bougies += en._lire_bougies(base_de("candles", nom, jour), nom, jour,
                                    compte)
        for ts, pct in base_de("payouts", nom, jour).execute(
                PAYOUTS_DU_JOUR, (nom, jour * 86400,
                                  (jour + 1) * 86400)).fetchall():
            if pct is not None:
                changements.append((int(ts), float(pct)))
        respirer()
    instants = [x[0] for x in changements]

    def payout_a(t: float) -> float | None:
        k = bisect_right(instants, t) - 1
        return changements[k][1] if k >= 0 else None

    def charger(jour: int):
        return en.chemins_du_jour(base_de, nom, jour, fin, debut, compte)
    return nv.SerieU(bougies, 60), payout_a, en.Ticks(charger)


def passer(paires: Sequence[str], debut: int, separation: int, fin: int,
           base_de, lue, respirer: Callable[[], None]) -> Cumuls:
    cumuls = Cumuls(paires, debut, fin)
    _ETAT.update(total=len(paires), debut_paires=time.monotonic())
    for rang, nom in enumerate(paires):
        _ETAT.update(etape=f"paire {nom}", faites=rang)
        s, payout_a, ticks = _lire_paire(nom, debut, fin, base_de, lue,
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
        return ("🎬 L'exploration court jusqu'au 02/11 : rien à valider "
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
    entete = ("🎬 <b>Essai technique /imitation</b> : il ne compte pas, et "
              "aucun taux n'y est montré."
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
        suite = (f"Bougies lues : {en._entier(len_bougies(cumuls))} ; "
                 f"{jours_de_ticks(cumuls)} ; "
                 f"décisions jugées (toutes cases) : {en._entier(jugees)} ; "
                 f"cases, séances, rapport et fichiers : passés "
                 f"({tailles // 1024} Kio de fichiers, jetés).")
    except Exception as erreur:                          # noqa: BLE001
        log.exception("Essai /imitation : la suite a échoué")
        t_paire = time.monotonic() - t1
        suite = ("⚠ Signaux ou rapport en échec : "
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
        f"Projection prudente de /imitation complet ({n_paires} "
        f"paire{'s' if n_paires > 1 else ''} × {jours} jours) : environ "
        f"{max(1, round(projection))} min.",
        "➡ Si l'essai est passé, lancez /imitation ; un point d'avancement "
        "arrive après 2 minutes, puis toutes les 10 minutes.",
    ])


def len_bougies(cumuls: Cumuls) -> int:
    return sum(n for (cle, _), n in cumuls.donnees.items()
               if cle == "bougies")


def jours_de_ticks(cumuls: Cumuls) -> str:
    """« jours de ticks lus : N, dont M sans ticks et K relus sur l'autre
    base » : un jour vide se voit dans le rapport."""
    d = cumuls.donnees
    lus = d[("ticks", "jours lus")]
    vides = d[("ticks", "jours sans ticks")]
    relus = d[("ticks", "jours relus sur l'autre base")]
    return (f"jours de ticks lus : {en._entier(lus)}, dont "
            f"{en._entier(vides)} sans ticks et {en._entier(relus)} relus "
            "sur l'autre base")


# --------------------------------------------------------------------------- #
# Le rapport et les fichiers
# --------------------------------------------------------------------------- #

def _pct(x) -> str:
    return "—" if x is None else f"{100 * x:.1f}".replace(".", ",")


def _seances(cumuls: Cumuls, k: int, per: str | None = None
             ) -> dict[int, tuple[int, int]]:
    """Par taille de bloc : (blocs, blocs réussis), sur une période ou les
    deux."""
    sortie = {}
    for taille, _, _ in SEANCES:
        blocs = reussis = 0
        for p in ([per] if per else PERIODES):
            b, r = cumuls.seances[(k, p, taille)]
            blocs += b
            reussis += r
        sortie[taille] = (blocs, reussis)
    return sortie


def texte(cumuls: Cumuls, lignes, meta: Mapping) -> str:
    fin, paires = meta["fin"], meta["paires"]
    par_cle = {(l["regle"], l["fenetre"], l["periode"]): l for l in lignes}
    jugees = {per: par_cle[("combinee", 30, per)]["n"] for per in PERIODES}
    morceaux = [
        "🎬 <b>Imiter les traders des vidéos</b> : leur méthode codée règle "
        "par règle et jouée aux ticks, sur toutes les paires (recherche "
        "isolée, lecture seule)",
        "Bases : " + ", ".join(f"{html.escape(n)} : {html.escape(v)}"
                               for n, v in meta["lecture"].items())
        + f" ; requêtes refusées : {meta['refusees']}. Rien n'a été écrit "
        "en base, aucun ordre.",
        f"Gel vérifié : empreinte {EMPREINTE[:8]}…",
        f"<b>Données</b> : {len(paires)} "
        f"paire{'s' if len(paires) > 1 else ''}, du {en._utc(meta['debut'])}"
        f" au {en._utc(fin - 86400)} ; exploration jusqu'au "
        f"{en._utc(meta['separation'] - 86400)}, validation ensuite ; "
        f"{en._entier(len_bougies(cumuls))} bougies M1 ; "
        f"{jours_de_ticks(cumuls)} ; jours lus sur l'active : "
        f"{meta['divergents']}.",
        "<b>Leur méthode</b> : trades d'une minute (clôture + 2 s → clôture "
        "+ 60 s) autour des plus hauts et plus bas des 15, 30 ou 60 "
        "dernières bougies : repli dans la tendance, rejet d'un niveau, "
        "cassure, retour sur un niveau cassé, et les quatre d'accord. Une "
        "égalité est une perte ; seules les minutes jouables (flux ≥ 84) "
        "comptent.",
        f"Décisions de la règle combinée (30 bougies) jugées : "
        f"{en._entier(jugees[EXPLORATION])} en exploration, "
        f"{en._entier(jugees[VALIDATION])} en validation.",
        "<b>Taux « comme eux »</b>, exploration → validation, fenêtres "
        "15 · 30 · 60 bougies :"]
    for regle in REGLES:
        morceaux.append(
            f"• {LIBELLES[regle]} : " + " · ".join(
                f"{_pct(par_cle[(regle, n, EXPLORATION)]['taux_comme_eux'])}"
                f" → {_pct(par_cle[(regle, n, VALIDATION)]['taux_comme_eux'])}"
                for n in FENETRES))
    retenues = [l for l in lignes if l["periode"] == EXPLORATION
                and l["verdict"].startswith("retenue")]
    validees = [l for l in lignes if l["verdict"] == "validée (BH 10 %)"]
    if retenues:
        morceaux.append("<b>Cases retenues en exploration</b> (leur sens "
                        "atteint 52,08 %), exploration → validation :")
        for l in retenues:
            v = par_cle[(l["regle"], l["fenetre"], VALIDATION)]
            marque = "✅" if v["verdict"].startswith("validée") else "★"
            morceaux.append(
                f"• {marque} {LIBELLES[l['regle']]}, {l['fenetre']} bougies, "
                f"{l['sens_choisi']} : {_pct(l['taux'])} % sur "
                f"{en._entier(l['n'])} → {_pct(v['taux'])} % sur "
                f"{en._entier(v['n'])}"
                + (f" [{_pct(v['ic_bas'])} ; {_pct(v['ic_haut'])}]"
                   if v["p"] is not None else "")
                + f" ; {v['verdict'] or l['verdict']}.")
    k = case_de("combinee", 30)
    seances = _seances(cumuls, k)
    (b5, r5), (b8, r8) = seances[5], seances[8]
    record = cumuls.records.get(k)
    morceaux.append(
        "<b>Des séances comme dans les vidéos</b> (règle combinée, 30 "
        "bougies, comme eux, toutes périodes) : "
        f"{en._entier(r5)} séances de 5 décisions sur {en._entier(b5)} en "
        f"gagnent au moins 4 ({_pct(r5 / b5 if b5 else None)} %, une pièce "
        f"en ferait {_pct(SEANCES[0][2])} %) ; {en._entier(r8)} sur "
        f"{en._entier(b8)} font au moins 7 sur 8 "
        f"({_pct(r8 / b8 if b8 else None)} %, une pièce : "
        f"{_pct(SEANCES[1][2])} %)"
        + (f" ; plus longue série gagnante : {record[0]} d'affilée "
           f"({html.escape(record[1])}, {en._utc(record[2] * 86400)})"
           if record else "") + ".")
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
            "Leur méthode, jouée sur toutes les minutes où elle se "
            "déclenche, ne bat pas le point mort de 52,08 % hors "
            "échantillon. Les séances de 7 sur 8 existent pourtant : elles "
            "sont dans les chiffres ci-dessus.")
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


COLONNES_CASES = ("regle", "fenetre", "periode", "n", "gains_comme_eux",
                  "gains_inverse", "egalites", "taux_comme_eux",
                  "sens_choisi", "taux", "ic_bas", "ic_haut", "p", "verdict")
COLONNES_DETAILS = ("regle", "fenetre", "sens_choisi", "periode", "paire",
                    "n", "gains", "taux", "ic_bas", "ic_haut")
COLONNES_SEANCES = ("regle", "fenetre", "periode", "taille", "seuil",
                    "blocs", "reussis", "part", "hasard_piece",
                    "plus_longue_serie", "serie_paire", "serie_jour")
COLONNES_STATUTS = ("periode", "regle", "fenetre", "statut", "nombre")


def _details(cumuls: Cumuls, lignes) -> list[dict[str, Any]]:
    """Les cases retenues, par période et par paire."""
    sortie = []
    for l in lignes:
        if not (l["periode"] == EXPLORATION
                and l["verdict"].startswith("retenue")):
            continue
        k = case_de(l["regle"], l["fenetre"])
        choisi = 1 if l["sens_choisi"] == INVERSE else 0
        for per in PERIODES:
            par_paire: dict[str, list[int]] = {}
            for b, x in cumuls.comptes[(k, per)].items():
                y = par_paire.setdefault(cumuls.paire_du_bloc(b), [0, 0])
                y[0] += x[choisi]
                y[1] += sum(x)
            for p, (g, n) in sorted(par_paire.items()):
                bas, haut = en.wilson(g, n)
                sortie.append({"regle": l["regle"], "fenetre": l["fenetre"],
                               "sens_choisi": l["sens_choisi"],
                               "periode": per, "paire": p, "n": n,
                               "gains": g, "taux": g / n if n else None,
                               "ic_bas": bas, "ic_haut": haut})
    return sortie


def fichiers(cumuls: Cumuls, lignes, resume) -> list[tuple[bytes, str, str]]:
    seances = []
    for k, (regle, n_fen) in enumerate(CASES):
        record = cumuls.records.get(k)
        for per in PERIODES:
            for taille, seuil, piece in SEANCES:
                b, r = cumuls.seances[(k, per, taille)]
                seances.append({
                    "regle": regle, "fenetre": n_fen, "periode": per,
                    "taille": taille, "seuil": seuil, "blocs": b,
                    "reussis": r, "part": r / b if b else None,
                    "hasard_piece": piece,
                    "plus_longue_serie": record[0] if record else 0,
                    "serie_paire": record[1] if record else "",
                    "serie_jour": (en._utc(record[2] * 86400, "%Y-%m-%d")
                                   if record else "")})
    statuts = [{"periode": p, "regle": CASES[k][0], "fenetre": CASES[k][1],
                "statut": st, "nombre": nb}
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
        (en._csv(lignes, COLONNES_CASES), "imitation_cases.csv",
         "Une ligne par règle × fenêtre × période : gains comme eux et à "
         "l'inverse, égalités, sens choisi, taux, IC, verdict"),
        (en._csv(_details(cumuls, lignes), COLONNES_DETAILS),
         "imitation_details.csv", "Les cases retenues, par paire"),
        (en._csv(seances, COLONNES_SEANCES), "imitation_seances.csv",
         "Les séances de 5 et 8 décisions, comme eux, et la plus longue "
         "série gagnante de chaque case"),
        (en._csv(statuts, COLONNES_STATUTS), "imitation_statuts.csv",
         "Les décisions jugées et écartées, par période et case"),
        (en._csv(donnees, ("paire", "jour", "minutes_bougies",
                           "minutes_ticks", "releves_payout")),
         "imitation_donnees.csv", "Les données lues, par paire et par jour"),
    ]
