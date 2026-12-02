"""
/engulfing1 : l'engulfing joué tout de suite, une minute. RECHERCHE ISOLÉE,
LECTURE SEULE.

Protocole figé : `docs/preinscription_engulfing1.json`, empreinte b8061b09…,
poussé avant ce code. La passe refuse de tourner si `PARAMETRES` ne donnent
plus cette empreinte.

Demandé le 02/12 : « bougie englobante haussière trade à la hausse une minute
de même pour baissière ». L'étude /engulfing jouait autre chose : le retour
au niveau d'ouverture de la bougie englobée, dans le sens opposé.

Le motif est exactement celui de /engulfing (`engulfing.motif`, corps
seulement). À la clôture de l'englobante, on entre 2 s plus tard et l'on
sort 60 s après l'entrée, aux ticks. Six cases (tous, haussiers, baissiers,
et trois tailles du corps de l'englobante) choisissent leur sens, « comme
indiqué » ou « à l'inverse », en exploration (octobre) ; il est jugé en
validation (novembre).

Rien n'est écrit en base, aucun ordre ; la course, la collecte, ZoneH1, les
échéances et les configurations ne sont pas touchées. Aucune ventilation par
heure : la confirmation EURJPY 22 h reste aveugle.
"""

from __future__ import annotations

import html
import json
import logging
import math
import time
from collections import Counter
from statistics import median
from typing import Any, Callable, Iterator, Mapping, Sequence

from maxprofit.apprentissage import etude_micro as em
from maxprofit.core import memoire
from maxprofit.live import engulfing as en
from maxprofit.live import imitation as im
from maxprofit.live import niveaux as nv

log = logging.getLogger(__name__)

PARAMETRES: dict[str, Any] = json.loads(r"""
{
  "objet": "L'engulfing joué tout de suite, une minute : une bougie englobante haussière annonce-t-elle la hausse de la minute suivante (et une baissière, la baisse) au-delà du point mort de 52,0833 %, hors échantillon ?",
  "demande": "02/12 : « Essaie une étude à une tout suite après l'engulfing bougie englobante haussière trade à la hausse une minute de même pour baissière ». L'étude /engulfing (gel précédent) jouait autre chose : le retour au niveau d'ouverture de la bougie englobée, dans le sens opposé",
  "donnees": {
    "bougies": "candles M1 complètes, lues sur la relève (ou l'archive) ; un jour divergent est lu sur la base qui en a le plus de lignes",
    "ticks": "tick_paths, mêmes règles ; un jour vide est relu sur l'autre base",
    "payouts": "payouts (points de changement), mêmes règles",
    "paires": "toutes les paires qui ont des bougies M1 dans la période",
    "debut_utc": "2026-10-06T00:00:00Z",
    "fin_exploration_utc": "2026-11-03T00:00:00Z",
    "fin_validation": "début du jour UTC du lancement : seuls des jours complets sont lus"
  },
  "motif": {
    "c1_c2": "c1 est la bougie englobée, c2 la bougie englobante ; minutes consécutives, toutes deux complètes ; exactement la définition de /engulfing (engulfing.motif)",
    "haussier": "c1 rouge (close < open), c2 verte (close > open), open(c2) ≤ close(c1), close(c2) ≥ open(c1), corps de c2 strictement plus grand que celui de c1",
    "baissier": "c1 verte, c2 rouge, open(c2) ≥ close(c1), close(c2) ≤ open(c1), corps de c2 strictement plus grand que celui de c1",
    "corps_seulement": "les mèches n'entrent pas dans l'englobement"
  },
  "sens": {
    "comme_indique": "englobante haussière : achat (hausse) ; englobante baissière : vente (baisse)",
    "inverse": "le sens opposé"
  },
  "execution": {
    "decision": "à la clôture de c2",
    "entree": "dernier tick connu 2 s après la décision, daté de 10 s au plus",
    "sortie": "dernier tick connu 60 s après l'entrée (62 s après la décision), daté de 10 s au plus",
    "continuite": "les minutes de l'entrée à la sortie ont leur chemin de ticks",
    "issue": "hausse si la sortie dépasse strictement l'entrée, baisse si elle est strictement en dessous, égalité sinon ; une égalité est une perte",
    "jouable": "dernier payout du flux relevé au plus tard à l'entrée ≥ 84",
    "periode_et_bloc": "ceux du jour UTC de l'entrée ; la dépendance entre décisions voisines est prise en compte par le bootstrap par blocs paire × jour"
  },
  "cases": {
    "tous": "tous les engulfings",
    "haussiers": "les englobantes haussières seulement",
    "baissiers": "les englobantes baissières seulement",
    "c2_petit": "corps de c2 < 1,5 fois le corps médian des 50 bougies qui précèdent c1",
    "c2_moyen": "corps de c2 de 1,5 à 3 fois ce corps médian (1,5 compris, 3 exclu)",
    "c2_grand": "corps de c2 ≥ 3 fois ce corps médian",
    "corps_median": "médiane des corps |close − open| des 50 bougies qui précèdent c1, consécutives et suivies de c1 ; sans elles, le motif ne compte que dans tous, haussiers et baissiers",
    "choix_du_sens": "chaque case choisit en exploration entre « comme indiqué » et « à l'inverse » (à l'inverse s'il gagne strictement plus souvent), et garde ce choix en validation"
  },
  "selection": {
    "exploration": "jours du 06/10 au 02/11 : une case est retenue si son sens choisi atteint 52,0833 % sur au moins 300 décisions jouables",
    "validation": "jours du 03/11 à la veille du lancement : chaque case retenue est jugée dans son sens contre 52,0833 %, avec au moins 100 décisions ; p unilatérale du bootstrap par blocs paire × jour (1 000 tirages, graine 7) ; Benjamini-Hochberg à 10 % sur les cases jugées",
    "verdict": "validée si BH la retient et que son taux dépasse 52,0833 % ; sinon non reproduite",
    "confirmation": "une case validée n'est pas une stratégie : elle est gelée, puis confirmée sur des jours postérieurs au lancement, avant tout essai en démo"
  },
  "rapport": "aucune ventilation par heure ni par paire × heure (la confirmation EURJPY 22 h reste aveugle) ; pour chaque case et chaque période, les taux « comme indiqué » et « à l'inverse », le sens choisi, l'IC et le verdict ; combien de cases passeraient l'exploration par pur hasard ; le détail par paire des cases retenues ; les décisions écartées et leur motif ; les données lues",
  "interdits": [
    "lecture seule : aucune écriture en base, sortie en CSV seulement",
    "aucun appel à l'exécution des ordres, aucun changement de la course, de la collecte, de ZoneH1, des échéances ni des configurations",
    "aucune case, aucun délai ni aucun réglage ne s'ajoute ou ne se rechoisit après le gel",
    "aucun argent réel sur une case validée avant sa confirmation, et pas même après sans un essai en démo"
  ]
}
""")
EMPREINTE = "b8061b092bc328e9e48efba3cb1569bf9987da5b19b4568f27fe40efd9b47345"

DEBUT = en._instant(PARAMETRES["donnees"]["debut_utc"])
FIN_EXPLORATION = en._instant(PARAMETRES["donnees"]["fin_exploration_utc"])
CASES: tuple[str, ...] = ("tous", "haussiers", "baissiers", "c2_petit",
                          "c2_moyen", "c2_grand")
TOUS, HAUSSIERS, BAISSIERS, C2_PETIT, C2_MOYEN, C2_GRAND = range(len(CASES))
LIBELLES = {"tous": "tous les engulfings",
            "haussiers": "englobantes haussières",
            "baissiers": "englobantes baissières",
            "c2_petit": "englobante petite (corps < 1,5 × la médiane)",
            "c2_moyen": "englobante moyenne (1,5 à 3 × la médiane)",
            "c2_grand": "englobante grande (corps ≥ 3 × la médiane)"}
COMME_INDIQUE, INVERSE = "comme indiqué", "à l'inverse"
POINT_MORT = en.POINT_MORT
EXPLORATION, VALIDATION = en.EXPLORATION, en.VALIDATION
PERIODES = (EXPLORATION, VALIDATION)
DELAI_ENTREE_MS = 2_000
#: La sortie : 60 s après l'ENTRÉE, donc 62 s après la décision.
DUREE_MS = 60_000
FRAICHEUR_MS = 10_000
#: Le corps médian : les 50 bougies consécutives qui précèdent c1.
N_CORPS = 50
PETIT, GRAND = 1.5, 3.0
N_EXPLO_MIN = 300
N_VALID_MIN = 100
JOURS_ESSAI = 2
RESPIRATION_SEC = 0.02
PAUSE_SIGNAUX = 2000

#: Les statuts des décisions, dans l'ordre des contrôles.
STATUTS: tuple[str, ...] = im.STATUTS
JUGEE = STATUTS[-1]


def _signe(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


# --------------------------------------------------------------------------- #
# Les signaux
# --------------------------------------------------------------------------- #

def case_de_taille(corps_c2: float, corps_median: float) -> int:
    """La case de taille de l'englobante : petite sous 1,5 fois le corps
    médian, moyenne de 1,5 (compris) à 3 (exclu), grande à 3 et plus."""
    if corps_c2 < PETIT * corps_median:
        return C2_PETIT
    if corps_c2 < GRAND * corps_median:
        return C2_MOYEN
    return C2_GRAND


def signaux(s: nv.SerieU) -> Iterator[tuple[int, int, list[int]]]:
    """(i, type, cases) pour chaque englobante c2 = i, dans l'ordre du
    temps : type +1 haussier (« comme indiqué » achète), −1 baissier ;
    cases : les indices des cases où compte le motif. Rien ne lit au-delà
    de i."""
    corps = [abs(c - o) for o, c in zip(s.o, s.c)]
    for i in range(1, len(s)):
        # Le motif exige un corps de c2 strictement plus grand : sans lui,
        # inutile de bâtir les bougies (c'est le même calcul que `motif`).
        if not corps[i] > corps[i - 1]:
            continue
        c1 = en.Bougie(s.ts[i - 1], s.o[i - 1], s.h[i - 1], s.l[i - 1],
                       s.c[i - 1])
        c2 = en.Bougie(s.ts[i], s.o[i], s.h[i], s.l[i], s.c[i])
        type_ = en.motif(c1, c2)
        if not type_:
            continue
        cases_ = [TOUS, HAUSSIERS if type_ == en.HAUSSIER else BAISSIERS]
        i1 = i - 1
        if s.continue_(i1, N_CORPS + 1):
            cases_.append(case_de_taille(
                corps[i], median(corps[i1 - N_CORPS:i1])))
        yield i, type_, cases_


# --------------------------------------------------------------------------- #
# Les comptes
# --------------------------------------------------------------------------- #

class Cumuls:
    """Les comptes [comme indiqué gagné, à l'inverse gagné, égalité] par
    case × période × bloc paire-jour ; les statuts ; les données lues."""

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

    def compter(self, case: int, periode: str, bloc: int, type_: int,
                issue: int) -> None:
        """« Comme indiqué » gagne si le prix va dans le sens de
        l'englobante, « à l'inverse » s'il va dans l'autre ; une égalité est
        une perte pour les deux."""
        x = self.comptes[(case, periode)].get(bloc)
        if x is None:
            x = self.comptes[(case, periode)][bloc] = [0, 0, 0]
        x[0 if issue == type_ else (1 if issue == -type_ else 2)] += 1


# --------------------------------------------------------------------------- #
# Une paire
# --------------------------------------------------------------------------- #

def issue_aux_ticks(ticks: en.Ticks, decision_ms: int, fin_ms: int
                    ) -> tuple[str, int | None]:
    """(statut, issue) d'une décision : hausse +1, baisse −1, égalité 0.
    Entrée 2 s après la décision, sortie 60 s après l'entrée."""
    entree_ms = decision_ms + DELAI_ENTREE_MS
    sortie_ms = entree_ms + DUREE_MS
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
    """Les engulfings d'une paire, leurs issues aux ticks et leurs comptes.
    Rend le nombre de décisions jugées (une par case)."""
    n = 0
    fin_ms = fin * 1000
    dernier_oubli = 0
    for compteur, (i, type_, cases_) in enumerate(signaux(s)):
        decision = s.ts[i] + 60
        if decision - dernier_oubli >= 3600:
            ticks.oublier_avant(decision - 120)
            dernier_oubli = decision
        if compteur % PAUSE_SIGNAUX == PAUSE_SIGNAUX - 1:
            respirer()
        entree_sec = decision + DELAI_ENTREE_MS // 1000
        periode = EXPLORATION if entree_sec < separation else VALIDATION
        payout = payout_a(entree_sec)
        if payout is not None and payout >= en.FLUX_MIN:
            statut, issue = issue_aux_ticks(ticks, decision * 1000, fin_ms)
        else:
            statut, issue = STATUTS[0], None
        bloc = cumuls.bloc_de(nom, entree_sec)
        for case in cases_:
            cumuls.statuts[(periode, case, statut)] += 1
            if issue is not None:
                cumuls.compter(case, periode, bloc, type_, issue)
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
    for k, case in enumerate(CASES):
        explo = cumuls.comptes[(k, EXPLORATION)].values()
        choisi = 1 if (sum(x[1] for x in explo)
                       > sum(x[0] for x in explo)) else 0
        par_per = {}
        for per in PERIODES:
            par_bloc = cumuls.comptes[(k, per)]
            comme = sum(x[0] for x in par_bloc.values())
            inverse = sum(x[1] for x in par_bloc.values())
            n = sum(sum(x) for x in par_bloc.values())
            gains = inverse if choisi else comme
            bas, haut = en.wilson(gains, n)
            par_per[per] = {
                "case": case, "periode": per, "n": n,
                "gains_comme_indique": comme, "gains_inverse": inverse,
                "egalites": n - comme - inverse,
                "taux_comme_indique": comme / n if n else None,
                "taux_inverse": inverse / n if n else None,
                "sens_choisi": INVERSE if choisi else COMME_INDIQUE,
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
    par_cle = {(l["case"], l["periode"]): l for l in lignes}
    jugees: dict[str, float] = {}
    cles: dict[str, dict] = {}
    for (case, per), l in par_cle.items():
        if per != EXPLORATION:
            continue
        val = par_cle[(case, VALIDATION)]
        if l["n"] < N_EXPLO_MIN:
            l["verdict"] = "trop peu en exploration"
        elif l["taux"] < POINT_MORT:
            l["verdict"] = "non retenue en exploration"
        elif val["n"] < N_VALID_MIN or val["p"] is None:
            l["verdict"] = "retenue, trop peu en validation"
            val["verdict"] = "trop peu en validation"
        else:
            l["verdict"] = "retenue en exploration"
            jugees[case] = val["p"]
            cles[case] = val
    decouvertes = em.benjamini_hochberg(jugees) if jugees else {}
    for case, val in cles.items():
        val["verdict"] = ("validée (BH 10 %)" if decouvertes[case]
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
        return ("⚡ L'exploration court jusqu'au 02/11 : rien à valider "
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
    entete = ("⚡ <b>Essai technique /engulfing1</b> : il ne compte pas, et "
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
        jugees = sum(nb for (_, case, st), nb in cumuls.statuts.items()
                     if st == JUGEE and case == TOUS)
        suite = (f"Bougies lues : {en._entier(im.len_bougies(cumuls))} ; "
                 f"{im.jours_de_ticks(cumuls)} ; "
                 f"engulfings jugés : {en._entier(jugees)} ; "
                 f"cases, rapport et fichiers : passés "
                 f"({tailles // 1024} Kio de fichiers, jetés).")
    except Exception as erreur:                          # noqa: BLE001
        log.exception("Essai /engulfing1 : la suite a échoué")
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
        f"Projection prudente de /engulfing1 complet ({n_paires} "
        f"paire{'s' if n_paires > 1 else ''} × {jours} jours) : environ "
        f"{max(1, round(projection))} min.",
        "➡ Si l'essai est passé, lancez /engulfing1 ; un point "
        "d'avancement arrive après 2 minutes, puis toutes les 10 minutes.",
    ])


# --------------------------------------------------------------------------- #
# Le rapport et les fichiers
# --------------------------------------------------------------------------- #

def _pct(x) -> str:
    return "—" if x is None else f"{100 * x:.1f}".replace(".", ",")


def _ecartees(cumuls: Cumuls) -> str:
    """Les engulfings de la case « tous », jugés et écartés par motif, les
    deux périodes réunies."""
    par_statut: Counter = Counter()
    for (_, case, statut), nb in cumuls.statuts.items():
        if case == TOUS:
            par_statut[statut] += nb
    ecartes = [f"{st} {en._entier(par_statut[st])}" for st in STATUTS[:-1]
               if par_statut[st]]
    return (f"<b>Engulfings</b> : {en._entier(sum(par_statut.values()))} "
            f"repérés, {en._entier(par_statut[JUGEE])} jugés"
            + (" ; écartés : " + ", ".join(ecartes) if ecartes else "")
            + ".")


def texte(cumuls: Cumuls, lignes, meta: Mapping) -> str:
    fin, paires = meta["fin"], meta["paires"]
    par_cle = {(l["case"], l["periode"]): l for l in lignes}
    morceaux = [
        "⚡ <b>L'engulfing joué tout de suite, une minute</b> : englobante "
        "haussière → hausse, baissière → baisse, aux ticks, sur toutes les "
        "paires (recherche isolée, lecture seule)",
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
        "<b>La règle</b> : le motif de /engulfing (corps seulement, celui de "
        "l'englobante strictement plus grand) ; décision à la clôture de "
        "l'englobante, entrée 2 s après, sortie 60 s après l'entrée. "
        "<b>Comme indiqué</b> : l'englobante haussière achète, la baissière "
        "vend ; <b>à l'inverse</b> : le sens opposé. Une égalité est une "
        "perte ; seules les minutes jouables (flux ≥ 84) comptent.",
        _ecartees(cumuls),
        "<b>Taux</b> (égalités perdues), exploration → validation :"]
    for case in CASES:
        x, v = par_cle[(case, EXPLORATION)], par_cle[(case, VALIDATION)]
        morceaux.append(
            f"• {LIBELLES[case]} : comme indiqué "
            f"{_pct(x['taux_comme_indique'])} → "
            f"{_pct(v['taux_comme_indique'])} ; à l'inverse "
            f"{_pct(x['taux_inverse'])} → {_pct(v['taux_inverse'])} ; "
            f"{en._entier(x['n'])} → {en._entier(v['n'])} décisions.")
    retenues = [l for l in lignes if l["periode"] == EXPLORATION
                and l["verdict"].startswith("retenue")]
    validees = [l for l in lignes if l["verdict"] == "validée (BH 10 %)"]
    if retenues:
        morceaux.append("<b>Cases retenues en exploration</b> (leur sens "
                        "atteint 52,08 %), exploration → validation :")
        for l in retenues:
            v = par_cle[(l["case"], VALIDATION)]
            marque = "✅" if v["verdict"].startswith("validée") else "★"
            morceaux.append(
                f"• {marque} {LIBELLES[l['case']]}, {l['sens_choisi']} : "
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
            "Ni dans le sens de l'englobante ni à l'inverse, l'engulfing "
            "joué tout de suite ne bat le point mort de 52,08 % hors "
            "échantillon.")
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


COLONNES_CASES = ("case", "periode", "n", "gains_comme_indique",
                  "gains_inverse", "egalites", "taux_comme_indique",
                  "taux_inverse", "sens_choisi", "taux", "ic_bas", "ic_haut",
                  "p", "verdict")
COLONNES_DETAILS = ("case", "sens_choisi", "periode", "paire", "n", "gains",
                    "taux", "ic_bas", "ic_haut")
COLONNES_STATUTS = ("periode", "case", "statut", "nombre")


def _details(cumuls: Cumuls, lignes) -> list[dict[str, Any]]:
    """Les cases retenues, par période et par paire."""
    sortie = []
    for l in lignes:
        if not (l["periode"] == EXPLORATION
                and l["verdict"].startswith("retenue")):
            continue
        k = CASES.index(l["case"])
        choisi = 1 if l["sens_choisi"] == INVERSE else 0
        for per in PERIODES:
            par_paire: dict[str, list[int]] = {}
            for b, x in cumuls.comptes[(k, per)].items():
                y = par_paire.setdefault(cumuls.paire_du_bloc(b), [0, 0])
                y[0] += x[choisi]
                y[1] += sum(x)
            for p, (g, n) in sorted(par_paire.items()):
                bas, haut = en.wilson(g, n)
                sortie.append({
                    "case": l["case"], "sens_choisi": l["sens_choisi"],
                    "periode": per, "paire": p, "n": n, "gains": g,
                    "taux": g / n if n else None, "ic_bas": bas,
                    "ic_haut": haut})
    return sortie


def fichiers(cumuls: Cumuls, lignes, resume) -> list[tuple[bytes, str, str]]:
    statuts = [{"periode": p, "case": CASES[k], "statut": st, "nombre": nb}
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
        (en._csv(lignes, COLONNES_CASES), "engulfing1_cases.csv",
         "Une ligne par case × période : gains comme indiqué et à "
         "l'inverse, égalités, sens choisi, taux, IC, verdict"),
        (en._csv(_details(cumuls, lignes), COLONNES_DETAILS),
         "engulfing1_details.csv", "Les cases retenues, par paire"),
        (en._csv(statuts, COLONNES_STATUTS), "engulfing1_statuts.csv",
         "Les engulfings jugés et écartés, par motif"),
        (en._csv(donnees, ("paire", "jour", "minutes_bougies",
                           "minutes_ticks", "releves_payout")),
         "engulfing1_donnees.csv", "Les données lues, par paire et par jour"),
    ]
