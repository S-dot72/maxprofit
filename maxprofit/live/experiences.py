"""
Les expériences contrôlées : une référence fixe, et UNE variable à la fois.

--- D'où elles viennent ------------------------------------------------------

Demandé le 2026-10-08, après deux pertes que le bot n'a pas su expliquer :

- GBPAUD, CALL à la 3e touche d'un ancien plafond devenu support : « la
  précédente impulsion est faible, celle qui suit sera encore plus faible »,
  « sur les 15 dernières bougies, seulement 4 vertes » ;
- GBPUSD, CALL pris 5 amplitudes au-dessus de son support, le rebond déjà
  consommé — et l'autopsie concluait « aucune cause, c'est la variance ».

Et une méthode : ne plus empiler les filtres, mais garder la référence
(ce que la course joue : ZoneH1 + confirmation M1) comme contrôle permanent,
et lui opposer une variable à la fois.

--- Le protocole ---------------------------------------------------------------

1. La référence : les entrées confirmées, décrites À L'ENTRÉE (comme en
   direct), filtrées par la règle de l'heure en cours comme en direct.
2. Les 70 % les plus anciens servent à l'ÉTALONNAGE, les 30 % récents au
   JUGEMENT, jamais vus pour fixer quoi que ce soit.
3. Chaque variable est coupée en terciles sur l'étalonnage seul. Les
   coupes ne sont pas choisies pour faire joli : ce sont les tiers.
4. Le « pire tiers » est désigné sur l'étalonnage, puis on regarde ce que
   la référence aurait donné sans lui sur la période récente.
5. Verdict « à tester en démo » seulement si c'est mieux sur LES DEUX
   périodes, d'au moins `ECART_MIN_POINTS` sur la récente, avec au moins
   `N_MIN_VALIDATION` signaux récents. Comme au laboratoire.

⚠ Dix-neuf variables, quatre seuils d'élan, sept échéances : des dizaines
de comparaisons. Une sur vingt passe le seuil de 95 % par pur hasard. Un
verdict positif désigne un candidat pour la démo, pas une découverte — le
journal de /protocole tient le compte de toutes les hypothèses examinées.

Les grandeurs : le taux de réussite, et l'ESPÉRANCE par ordre en mises,
p × 0,92 − (1 − p), qui dit ce qu'un ordre rapporte en moyenne. Une
variante qui gagne plus souvent mais trois fois moins souvent peut
rapporter moins par jour : l'espérance par jour le montre.
"""

from __future__ import annotations

import json
import random
from datetime import datetime
from typing import Any, Callable, Mapping, Sequence

from maxprofit.apprentissage import etude_micro as em
from maxprofit.apprentissage.lecons import (  # noqa: F401
    SEUIL, Exemple, situer, wilson)
from maxprofit.live.laboratoire import (
    ECART_MIN_POINTS, N_MIN_VALIDATION, PART_ETALONNAGE, confirmes)
from maxprofit.live.simulation import CAPITAL, simuler

PAYOUT = 0.92

#: (clé du contexte, ce qu'elle mesure). Toutes À L'ENTRÉE, orientées dans
#: le sens du trade, en amplitudes M1 sauf mention.
VARIABLES: tuple[tuple[str, str], ...] = (
    ("distance_niveau", "entrée tardive — distance de l'entrée à la zone"),
    ("rebond_15", "fatigue de la zone — plus fort rebond des 15 bougies "
                  "précédentes"),
    ("favorables_15", "momentum — part des 15 dernières bougies dans le "
                      "sens du trade"),
    ("elan_30m", "élan des 30 dernières minutes"),
    ("mouvement_heure", "mouvement depuis le début de l'heure"),
    ("volatilite_relative", "volatilité des 15 dernières minutes / "
                            "habituelle"),
    ("entrees_deja_offertes", "entrées déjà offertes par la zone"),
    ("rythme_zigzag", "durée des vagues du ZigZag (min)"),
    # Les séquences de bougies à l'entrée (séquence × zone vierge).
    ("serie_sens", "séquence — bougies consécutives de même couleur à "
                   "l'entrée (+ dans le sens du trade)"),
    ("amplitude_serie", "séquence — chemin parcouru par la série"),
    ("rythme_bougies", "séquence — taille des 3 dernières bougies / des 3 "
                       "précédentes (plus de 1 = accélère)"),
    ("alternances_10", "séquence — changements de couleur sur 10 bougies"),
    # EXP-020 : la qualité du prix d'entrée.
    ("taille_bougie", "EXP-020 B — taille de la bougie d'entrée / médiane "
                      "des 15 précédentes"),
    ("part_parcourue", "EXP-020 C — part du chemin zone → prochain "
                       "sommet/creux déjà parcourue"),
    ("espace_obstacle", "EXP-020 D — place jusqu'au prochain sommet/creux "
                        "confirmé (99 = champ libre)"),
    ("depuis_contact", "EXP-020 — bougies depuis le dernier contact avec "
                       "la zone"),
    # Protocole OTC, EXP-002 : les indicateurs classiques à l'entrée.
    # Décrits et jugés comme les autres ; aucune règle n'en découle.
    ("rsi_sens", "EXP-002 — RSI(14) orienté (bas = le prix vient d'aller "
                 "contre le trade)"),
    ("macd_sens", "EXP-002 — histogramme MACD en ATR, orienté (+ = élan "
                  "dans le sens du trade)"),
    ("atr_pct", "EXP-002 — ATR(14) en % du prix"),
)

#: Le filtre combiné d'EXP-020 (variante E) : sans le pire tiers, désigné
#: sur l'étalonnage, de chacune de ces variables.
COMBINE_EXP020: tuple[str, ...] = ("taille_bougie", "part_parcourue",
                                   "espace_obstacle")

#: Les variables dont chaque tiers est aussi jugé à chaque échéance : la
#: « matrice des expirations » (une échéance par contexte ?).
MATRICES: tuple[str, ...] = ("serie_sens", "volatilite_relative", "elan_30m")

#: Les seuils d'élan sur 30 minutes demandés (B1 à B4) : on écarte les
#: entrées dont l'élan va contre le trade de plus de |seuil| amplitudes.
SEUILS_ELAN: tuple[float, ...] = (-3.3, -2.5, -2.0, -1.5)

ECHEANCES: tuple[int, ...] = (60, 120, 180, 240, 300, 600, 900)

#: Effectif minimal d'un tiers, sur l'étalonnage, pour être désigné « pire ».
N_MIN_TIERS = 10

#: Cas minimaux sur CHAQUE période pour qu'une case de persistance soit
#: marquée : le 10/10, « 7 vertes, 2 min » était marquée ✅ avec un seul
#: cas récent (100 %).
N_MIN_PERSISTANCE = 30


def esperance(p: float) -> float:
    """Ce que rapporte un ordre en moyenne, en mises, au payout de 92 %."""
    return p * PAYOUT - (1 - p)


def _compte(liste: Sequence[Exemple], coupure: int,
            issue: Callable[[Exemple], bool] = lambda e: e.gagne
            ) -> list[int]:
    """[anciens, gagnés, récents, gagnés]."""
    c = [0, 0, 0, 0]
    for e in liste:
        k = 0 if e.ts_sec < coupure else 2
        c[k] += 1
        c[k + 1] += int(issue(e))
    return c


def _taux(n: int, g: int) -> float | None:
    return g / n if n else None


def _juger(c: Sequence[int], ref: Sequence[int]) -> str:
    ta, tr = _taux(c[0], c[1]), _taux(c[2], c[3])
    ra, rr = _taux(ref[0], ref[1]), _taux(ref[2], ref[3])
    if ta is None or tr is None or ra is None or rr is None:
        return "indécise — trop peu de signaux"
    ecart_r, ecart_a = 100 * (tr - rr), 100 * (ta - ra)
    if ecart_r <= 0 or ecart_a <= 0:
        return "❌ pas mieux que la référence"
    if c[2] < N_MIN_VALIDATION:
        return (f"indécise — {c[2]} signaux récents, il en faut "
                f"{N_MIN_VALIDATION}")
    if ecart_r >= ECART_MIN_POINTS:
        return "✅ mieux sur les deux périodes : candidate pour la démo"
    return f"≈ devant de {ecart_r:+.1f} pts, dans le bruit"


def _series(liste: Sequence[Exemple]) -> dict:
    """Les pertes d'affilée de la référence, dans l'ordre du temps, face à
    ce que des pertes indépendantes donneraient."""
    n = len(liste)
    perdus = [not e.gagne for e in liste]
    q = sum(perdus) / n if n else 0.0
    series, courante = [], 0
    for x in perdus + [False]:
        if x:
            courante += 1
        elif courante:
            series.append(courante)
            courante = 0

    def attendu(k):
        return 0.0 if n < k else q ** k + (n - k) * (1 - q) * q ** k

    return {"n": n, "max": max(series, default=0),
            # Clés en texte : le résultat est stocké en JSON.
            "vues": {str(k): sum(1 for s in series if s >= k)
                     for k in (2, 3, 4)},
            "attendues": {str(k): round(attendu(k), 1) for k in (2, 3, 4)}}


def experiences(exemples: Sequence[Exemple],
                en_direct: Callable[[Exemple], bool],
                fenetre: int = 3, echeance_sec: int = 900,
                jours_collectes: Callable[[int, int], float] | None = None,
                ancienne_confirmation: Mapping | None = None,
                ancienne_inversion: Mapping | None = None) -> dict:
    """La référence et ses expériences. `exemples` : ZoneH1 rejouée ;
    `en_direct` : la règle de l'heure en cours ; `fenetre` : la
    confirmation M1 de la course (1 = bougie suivante, 2 ou 3) ;
    `jours_collectes(debut, fin)` : les jours de collecte réelle, qui
    servent aux débits « par jour » (sinon, des jours de calendrier) ;
    `ancienne_confirmation`, `ancienne_inversion` : les épreuves du rejeu
    précédent, dont le verdict, une fois rendu, ne bouge plus."""
    joues = sorted(confirmes(exemples, fenetre), key=lambda e: e.ts_sec)
    base = [e for e in joues if en_direct(e)]
    nom = "8" if fenetre == 1 else f"8f{fenetre}"
    if len(base) < 2 * N_MIN_VALIDATION:
        return {"note": f"Seulement {len(base)} entrées confirmées rejouées "
                        f"({nom}) : il en faut {2 * N_MIN_VALIDATION}."}
    coupure = base[int(len(base) * PART_ETALONNAGE)].ts_sec
    jours = max(1.0, (jours_collectes and jours_collectes(
        base[0].ts_sec - 60, base[-1].ts_sec)) or
        (base[-1].ts_sec - base[0].ts_sec) / 86400)
    ref = _compte(base, coupure)
    plan = simuler(base, echeance_sec=echeance_sec, pas_max=2)
    sortie: dict = {
        "nom": nom, "fenetre": fenetre, "coupure": coupure,
        "jours": round(jours, 1), "reference": ref,
        "plan": [round(plan.solde - CAPITAL, 2), plan.creux],
        "series": _series(base), "variables": [], "elan": [],
        "periode": [base[0].ts_sec, base[-1].ts_sec],
        "delai": {}, "echeances": {},
    }
    etalonnage = [e for e in base if e.ts_sec < coupure]

    for cle, libelle in VARIABLES:
        valeurs = sorted(e.contexte[cle] for e in etalonnage
                         if cle in e.contexte)
        if len(valeurs) < 3 * N_MIN_TIERS:
            continue
        distinctes = sorted(set(valeurs))
        if len(distinctes) < 2:
            continue                      # rien à comparer
        if len(distinctes) <= 4:
            groupes = [(f"= {x:g}", (lambda x: lambda v: v == x)(x))
                       for x in distinctes]
            coupes = None
            valeurs_tiers = distinctes
        else:
            c1 = valeurs[len(valeurs) // 3]
            c2 = valeurs[2 * len(valeurs) // 3]
            groupes = [(f"moins de {c1:+.2f}", lambda v, c1=c1: v < c1),
                       (f"de {c1:+.2f} à {c2:+.2f}",
                        lambda v, c1=c1, c2=c2: c1 <= v < c2),
                       (f"{c2:+.2f} et plus", lambda v, c2=c2: v >= c2)]
            coupes = [c1, c2]
            valeurs_tiers = None
        avec = [e for e in base if cle in e.contexte]
        tiers = []
        for nom_t, dedans in groupes:
            sous = [e for e in avec if dedans(e.contexte[cle])]
            tiers.append({"libelle": nom_t, "compte": _compte(sous, coupure)})
        eligibles = [i for i, t in enumerate(tiers)
                     if t["compte"][0] >= N_MIN_TIERS]
        if not eligibles:
            continue
        pire = min(eligibles,
                   key=lambda i: tiers[i]["compte"][1] / tiers[i]["compte"][0])
        dedans_pire = groupes[pire][1]
        sans = [e for e in base
                if cle not in e.contexte or not dedans_pire(e.contexte[cle])]
        compte_sans = _compte(sans, coupure)
        # Un gradient qui va dans le même sens sur les deux périodes vaut
        # plus qu'un écart isolé : c'est ce qui distingue un effet du bruit.
        taux_a = [_taux(t["compte"][0], t["compte"][1]) for t in tiers]
        taux_r = [_taux(t["compte"][2], t["compte"][3]) for t in tiers]
        par_echeance = None
        if cle in MATRICES:
            par_echeance = [
                {str(sec): _compte([e for e in avec if dedans(e.contexte[cle])
                                    and sec in e.issues], coupure,
                                   lambda e, sec=sec: e.issues[sec])
                 for sec in ECHEANCES}
                for _nom, dedans in groupes]
        sortie["variables"].append({
            "cle": cle, "libelle": libelle, "coupes": coupes,
            "par_echeance": par_echeance,
            "valeurs": valeurs_tiers,
            "tiers": tiers, "pire": pire, "sans_pire": compte_sans,
            "gradient": coupes is not None and _monotone(taux_a)
            and _monotone(taux_r) and _sens(taux_a) == _sens(taux_r),
            "verdict": _juger(compte_sans, ref)})

    # EXP-020 E : les trois refus réunis, chacun avec SON pire tiers figé à
    # l'étalonnage.
    refus = []
    for v in sortie["variables"]:
        if v["cle"] in COMBINE_EXP020 and v.get("coupes"):
            c1, c2 = v["coupes"]
            refus.append((v["cle"], v["pire"], c1, c2))
    if refus:
        def refuse(e):
            for cle, pire, c1, c2 in refus:
                if cle in e.contexte:
                    x = e.contexte[cle]
                    i = 0 if x < c1 else (1 if x < c2 else 2)
                    if i == pire:
                        return True
            return False
        garde = [e for e in base if not refuse(e)]
        c = _compte(garde, coupure)
        sortie["combine"] = {"cles": [r[0] for r in refus], "compte": c,
                             "verdict": _juger(c, ref)}
    sortie["mouvement"] = _mouvement(base)
    sortie["confirmation"] = confirmation_filtres(base, ancienne_confirmation)
    sortie["inversion"] = confirmation_inversion(base, ancienne_inversion)

    for seuil in SEUILS_ELAN:
        garde = [e for e in base if e.contexte.get("elan_30m", 0.0) >= seuil]
        c = _compte(garde, coupure)
        sortie["elan"].append({"seuil": seuil, "compte": c,
                               "verdict": _juger(c, ref)})

    if fenetre > 1:
        for k in range(1, fenetre + 1):
            sous = [e for e in base
                    if e.contexte.get("attente_confirmation") == k]
            if sous:
                sortie["delai"][str(k)] = _compte(sous, coupure)

    for sec in ECHEANCES:
        sous = [e for e in base if sec in e.issues]
        if sous:
            sortie["echeances"][str(sec)] = _compte(
                sous, coupure, lambda e, sec=sec: e.issues[sec])
    return sortie


# --------------------------------------------------------------------------- #
# La confirmation des filtres, pré-inscrite le 01/12
# --------------------------------------------------------------------------- #

#: Le protocole figé : `docs/preinscription_filtres.json`, poussé avant ce
#: code. Le calcul refuse de tourner si ces paramètres ne donnent plus
#: l'empreinte notée.
PARAMETRES_FILTRES: dict[str, Any] = json.loads(r"""
{
  "objet": "Confirmer, sur des entrées que personne n'a vues, trois filtres de contexte tirés de /experiences du 01/12 (rejeu du 31/10 au 30/11, référence 8f3), et la réunion des deux premiers. Aucun n'est prouvé. Sur les jours récents de ce rapport (depuis le 20/11), le pire tiers désigné sur les anciens jours perdait nettement plus que le reste pour F1 (p unilatérale 0,010) et F2 (p = 0,005) : ils sont retenus par Benjamini-Hochberg à 10 % sur les 19 variables, pas par Bonferroni. F3 est plus douteux (p = 0,078), mais son pire tiers perdait aussi sur les anciens jours (41,7 %).",
  "population": "les entrées confirmées rejouées par /experiences : ZoneH1, confirmation M1 jusqu'à 3 bougies après le signal (8f3), règle de l'heure en cours comprise ; issue à l'échéance de la course (15 minutes), comptée comme dans /experiences",
  "donnees": {
    "debut_utc": "2026-12-01T00:00:00Z",
    "remarque": "le rapport du 01/12 lisait jusqu'au 30/11 06:58 UTC : aucune entrée antérieure au 01/12 00:00 UTC n'entre ici"
  },
  "filtres": {
    "F1": {
      "libelle": "sans bougie d'entrée de 1,02 à 1,36 fois la médiane des 15 précédentes",
      "ecarte": [{"variable": "taille_bougie", "de": 1.02, "a": 1.36}]
    },
    "F2": {
      "libelle": "sans série dans le sens du trade ayant parcouru 1,40 amplitude ou plus",
      "ecarte": [{"variable": "amplitude_serie", "de": 1.40}]
    },
    "F3": {
      "libelle": "sans vagues du ZigZag de 31 minutes ou plus",
      "ecarte": [{"variable": "rythme_zigzag", "de": 31.0}]
    },
    "F4": {
      "libelle": "F1 et F2 réunis",
      "ecarte": [{"variable": "taille_bougie", "de": 1.02, "a": 1.36},
                 {"variable": "amplitude_serie", "de": 1.40}]
    }
  },
  "regle_d_ecart": "une entrée est écartée dès qu'une de ses conditions est remplie : de ≤ valeur < a, ou valeur ≥ de quand il n'y a pas de borne a. Une entrée sans la variable est gardée, comme dans /experiences",
  "unite": "l'entrée confirmée, dans l'ordre chronologique ; incertitude par bootstrap des blocs paire × jour",
  "regard": {
    "entrees": 600,
    "quand": "un seul regard, sur les 600 premières entrées depuis le 01/12 (deux à trois semaines au rythme de 30 à 42 par jour)",
    "date_limite_utc": "2026-12-30T00:00:00Z",
    "entrees_minimum_a_la_limite": 300,
    "a_la_limite": "le rejeu ne garde que 30 jours : si les 600 ne sont pas atteintes à la date limite, le regard porte sur les entrées acquises, s'il y en a au moins 300 ; sinon la confirmation est déclarée non concluante",
    "avant": "la commande dit combien d'entrées sont acquises, et combien chaque filtre en écarte, sans aucun taux",
    "tirages": 10000,
    "graine": 7,
    "test": "pour chaque filtre, p = part des tirages (blocs paire × jour) où le taux des entrées gardées ne dépasse pas celui des entrées écartées ; Benjamini-Hochberg à 10 % sur les quatre filtres",
    "q": 0.10,
    "seuil_de_rentabilite": 0.5208333333333334,
    "confirme": "p retenu par Benjamini-Hochberg ET taux des entrées gardées au-dessus de 52,0833 %. Confirmé veut dire : le filtre aide, sur des entrées jamais vues. Cela ne prouve pas que la stratégie filtrée gagne : il faudrait des milliers d'entrées",
    "sinon": "non confirmé : le filtre est abandonné, et ses coupes ne se rechoisissent pas"
  },
  "puissance": "pour un filtre qui écarte un tiers des entrées, 600 entrées donnent environ 87 à 93 % de chances de confirmer un vrai écart de 13 points entre gardées et écartées (l'écart des jours récents du 01/12), 65 à 75 % pour 10 points, 30 à 40 % pour 6 points ; un vrai écart de 4 points ou moins passerait le plus souvent inaperçu",
  "ecartees_volontairement": {
    "serie_sens": "✅ au rapport du 01/12, mais il mesure presque la même chose que F2, et sans son pire tiers il ne garde que 27 % des entrées",
    "elan_30m": "le plus fort écart sur les anciens jours (pire tiers 40,0 % contre 53,8 %), disparu sur les jours récents (52,6 %) : l'exemple de ce qui attend un écart qu'on ne confirme pas sur des jours neufs",
    "autres": "aucune autre variable n'est retenue par Benjamini-Hochberg sur les jours récents"
  },
  "interdits": [
    "aucune écriture en base",
    "la course, la collecte, la stratégie, les entrées et les échéances ne changent pas",
    "aucun argent réel ; un filtre confirmé n'entre dans la course (en démo) que sur l'accord de l'utilisateur",
    "aucune coupe ne se rechoisit après le gel, et aucun filtre ne s'ajoute à cette épreuve"
  ]
}
""")
EMPREINTE_FILTRES = (
    "c009b27d16e003346a506bad1a8d1e0e191db997f8493e371adef1e72995711c")


def _instant(texte: str) -> int:
    return int(datetime.fromisoformat(texte.replace("Z", "+00:00"))
               .timestamp())


def ecartee(contexte: Mapping[str, float],
            conditions: Sequence[Mapping[str, float]]) -> bool:
    """L'entrée tombe-t-elle sous une des conditions d'un filtre ? Une
    entrée sans la variable est gardée, comme dans /experiences."""
    for c in conditions:
        x = contexte.get(c["variable"])
        if x is None:
            continue
        if x >= c["de"] and ("a" not in c or x < c["a"]):
            return True
    return False


def _p_bootstrap(blocs: Sequence[tuple[int, int, int, int]], tirages: int,
                 graine: int) -> float:
    """Part des tirages de blocs (avec remise) où le taux des gardées ne
    dépasse pas celui des écartées. `blocs` : (gardées, gagnées,
    écartées, gagnées) par paire × jour."""
    rng = random.Random(graine)
    k = len(blocs)
    contre = 0
    for _ in range(tirages):
        ng = gg = ne = ge = 0
        for a, b, c, d in rng.choices(blocs, k=k):
            ng += a
            gg += b
            ne += c
            ge += d
        # gg/ng ≤ ge/ne sans division ; un côté vide donne 0 ≤ 0 : compté
        # contre le filtre.
        if gg * ne <= ge * ng:
            contre += 1
    return contre / tirages


def benjamini_hochberg(ps: Mapping[str, float], q: float) -> set[str]:
    """Les hypothèses retenues par Benjamini-Hochberg au taux `q`."""
    tries = sorted(ps.items(), key=lambda kv: kv[1])
    m = len(tries)
    retenues = 0
    for rang, (_, p) in enumerate(tries, start=1):
        if p <= q * rang / m:
            retenues = rang
    return {nom for nom, _ in tries[:retenues]}


def confirmation_filtres(base: Sequence[Exemple],
                         ancienne: Mapping | None = None) -> dict:
    """Les filtres pré-inscrits le 01/12, sur les entrées confirmées depuis
    le début du gel. Avant le regard : des comptes, aucun taux. Au
    regard : chaque filtre, son p, et le verdict, qui ne bouge plus."""
    try:
        em.exiger_le_gel(PARAMETRES_FILTRES, EMPREINTE_FILTRES)
    except ValueError as erreur:
        return {"erreur": str(erreur)}
    if (isinstance(ancienne, Mapping) and ancienne.get("verdicts")
            and ancienne.get("empreinte") == EMPREINTE_FILTRES):
        return dict(ancienne)
    p = PARAMETRES_FILTRES
    r = p["regard"]
    debut = _instant(p["donnees"]["debut_utc"])
    limite = _instant(r["date_limite_utc"])
    neuves = sorted((e for e in base if e.ts_sec >= debut),
                    key=lambda e: e.ts_sec)
    acquises = neuves[:r["entrees"]]
    filtres = p["filtres"]
    sortie: dict = {
        "empreinte": EMPREINTE_FILTRES, "debut": debut,
        "taille": r["entrees"], "n": len(acquises),
        "ecartees": {nom: sum(ecartee(e.contexte, f["ecarte"])
                              for e in acquises)
                     for nom, f in filtres.items()},
    }
    a_la_limite = bool(neuves) and neuves[-1].ts_sec >= limite
    if len(acquises) < r["entrees"] and not a_la_limite:
        return sortie                       # aucun taux avant le regard
    if len(acquises) < r["entrees_minimum_a_la_limite"]:
        sortie["verdicts"] = {"non_concluante": True}
        return sortie
    sortie["reference"] = [len(acquises), sum(e.gagne for e in acquises)]
    ps, comptes = {}, {}
    for nom, f in filtres.items():
        blocs: dict[tuple[str, int], list[int]] = {}
        for e in acquises:
            b = blocs.setdefault((e.pair, e.ts_sec // 86400), [0, 0, 0, 0])
            k = 2 if ecartee(e.contexte, f["ecarte"]) else 0
            b[k] += 1
            b[k + 1] += int(e.gagne)
        total = [sum(b[i] for b in blocs.values()) for i in range(4)]
        comptes[nom] = total
        ps[nom] = _p_bootstrap([tuple(b) for b in blocs.values()],
                               r["tirages"], r["graine"])
    retenus = benjamini_hochberg(ps, r["q"])
    sortie["verdicts"] = {
        nom: {"gardees": comptes[nom][:2], "ecartees": comptes[nom][2:],
              "p": ps[nom], "retenu": nom in retenus,
              "confirme": nom in retenus and comptes[nom][0] > 0
              and comptes[nom][1] / comptes[nom][0]
              > r["seuil_de_rentabilite"]}
        for nom in filtres}
    return sortie


def texte_confirmation(c: Mapping | None) -> str:
    """La section de /experiences : des comptes avant le regard, les
    verdicts après."""
    if not c:
        return ""
    if c.get("erreur"):
        return f"⚠ <b>Confirmation des filtres</b> fermée : {c['erreur']}."
    import time
    debut = time.strftime("%d/%m", time.gmtime(c["debut"]))
    filtres = PARAMETRES_FILTRES["filtres"]
    tete = (f"<b>Confirmation des filtres</b> (gel {c['empreinte'][:8]}…, "
            f"entrées depuis le {debut}, que personne n'a vues)")
    v = c.get("verdicts")
    if not v:
        ecart = " · ".join(f"{nom} {k}" for nom, k in c["ecartees"].items())
        return (f"{tete} : {c['n']} entrées acquises sur {c['taille']}. "
                f"Écartées jusqu'ici : {ecart}. Aucun taux avant le regard.")
    if v.get("non_concluante"):
        return (f"{tete} : non concluante, {c['n']} entrées seulement à la "
                f"date limite.")
    ref = c["reference"]
    lignes = [f"{tete} : regard sur {ref[0]} entrées, référence "
              f"{_pct(ref[1] / ref[0])}."]
    for nom, x in v.items():
        g, e = x["gardees"], x["ecartees"]
        verdict = ("✅ confirmé : le filtre aide sur des entrées jamais vues "
                   "(ça ne prouve pas que la stratégie filtrée gagne)"
                   if x["confirme"] else
                   "retenu, mais les gardées restent sous le seuil de "
                   "rentabilité" if x["retenu"] else
                   "❌ non confirmé : abandonné")
        lignes.append(
            f"  {nom} {filtres[nom]['libelle']} : gardées "
            f"{_pct(_taux(g[0], g[1]))} sur {g[0]} · écartées "
            f"{_pct(_taux(e[0], e[1]))} sur {e[0]} · p "
            f"{x['p']:.3f} → {verdict}")
    return "\n".join(lignes)


# --------------------------------------------------------------------------- #
# L'inversion des contextes perdants, pré-inscrite le 01/12
# --------------------------------------------------------------------------- #

#: Le protocole figé : `docs/preinscription_inversion.json`, poussé avant ce
#: code.
PARAMETRES_INVERSION: dict[str, Any] = json.loads(r"""
{
  "objet": "L'idée du 01/12 : « convertir ces pertes ». Dans les contextes où la référence perd le plus, c'est-à-dire les entrées que les filtres F1 à F4 (gel c009b27d) écartent, jouer le sens INVERSE de la course. Sur les jours récents du rapport du 01/12, ces entrées gagnaient 43,4 % (F1) et 43,3 % (F2) ; inversées, 56,6 % et 56,7 %, au-dessus du point mort. Mais ces taux viennent de 113 et 127 entrées (± 9 points). L'élan des 30 minutes montre le piège : son pire tiers gagnait 40,0 % sur les anciens jours (60 % inversé) et 52,6 % sur les récents (47,4 % inversé, perdant).",
  "population": "les entrées confirmées rejouées par /experiences : ZoneH1, confirmation M1 jusqu'à 3 bougies après le signal (8f3), règle de l'heure en cours comprise ; issue à l'échéance de la course (15 minutes)",
  "issue_inversee": "l'entrée inversée est prise au même instant, au même prix et à la même échéance, dans le sens opposé : elle gagne quand l'entrée de la course perd. Le rejeu n'a pas d'égalités (une égalité n'y est pas un exemple), donc l'inverse d'un gain est une perte et réciproquement",
  "donnees": {
    "debut_utc": "2026-12-01T00:00:00Z",
    "fin_utc": "2026-12-30T00:00:00Z",
    "remarque": "les mêmes entrées neuves que la confirmation des filtres ; au moment de ce gel, aucun de leurs taux n'avait été affiché ni calculé"
  },
  "inversions": {
    "I1": {
      "libelle": "à l'inverse quand la bougie d'entrée fait de 1,02 à 1,36 fois la médiane des 15 précédentes (les entrées que F1 écarte)",
      "contexte": [{"variable": "taille_bougie", "de": 1.02, "a": 1.36}]
    },
    "I2": {
      "libelle": "à l'inverse quand la série dans le sens du trade a parcouru 1,40 amplitude ou plus (les entrées que F2 écarte)",
      "contexte": [{"variable": "amplitude_serie", "de": 1.40}]
    },
    "I3": {
      "libelle": "à l'inverse quand les vagues du ZigZag durent 31 minutes ou plus (les entrées que F3 écarte)",
      "contexte": [{"variable": "rythme_zigzag", "de": 31.0}]
    },
    "I4": {
      "libelle": "à l'inverse dans l'un ou l'autre des contextes de I1 et I2 (les entrées que F4 écarte)",
      "contexte": [{"variable": "taille_bougie", "de": 1.02, "a": 1.36},
                   {"variable": "amplitude_serie", "de": 1.40}]
    }
  },
  "regle_de_contexte": "une entrée est dans le contexte dès qu'une de ses conditions est remplie : de ≤ valeur < a, ou valeur ≥ de quand il n'y a pas de borne a. Une entrée sans la variable n'y est pas",
  "unite": "l'entrée confirmée, dans l'ordre chronologique ; incertitude par bootstrap des blocs paire × jour",
  "regard": {
    "quand": "un seul regard, au premier rejeu dont les entrées atteignent le 30/12 00:00 UTC, sur toutes les entrées du 01/12 00:00 au 30/12 00:00 UTC présentes au rejeu (environ 870 à 1 100)",
    "entrees_minimum": 300,
    "si_trop_peu": "moins de 300 entrées : l'épreuve est non concluante",
    "avant": "la commande dit combien d'entrées sont acquises, et combien tombent dans chaque contexte, sans aucun taux",
    "tirages": 10000,
    "graine": 7,
    "test": "pour chaque inversion, p = part des tirages (blocs paire × jour) où le taux des entrées inversées ne dépasse pas 52,0833 % ; Benjamini-Hochberg à 10 % sur les quatre inversions",
    "q": 0.10,
    "seuil_de_rentabilite": 0.5208333333333334,
    "confirmee": "p retenu par Benjamini-Hochberg : l'inversion gagne plus que le point mort sur des entrées jamais vues. Elle devient candidate pour la course en démo, sur l'accord de l'utilisateur",
    "sinon": "non confirmée : l'inversion est abandonnée, et ses coupes ne se rechoisissent pas"
  },
  "puissance": "pour un contexte qui réunit un tiers des entrées (I1 à I3), environ 34 à 52 % de chances de confirmer un vrai taux inversé de 56,6 %, et 78 à 92 % pour 60 % ; pour la réunion I4 (environ 55 % des entrées), 50 à 73 % pour 56,6 % et 94 à 99 % pour 60 %. Un vrai taux inversé de 54 % ou moins passerait le plus souvent inaperçu",
  "interdits": [
    "aucune écriture en base",
    "la course, la collecte, la stratégie, les entrées et les échéances ne changent pas",
    "aucun argent réel ; aucune inversion n'entre dans la course avant sa confirmation, et jamais sans l'accord de l'utilisateur",
    "aucune coupe ne se rechoisit après le gel, et aucune inversion ne s'ajoute à cette épreuve"
  ]
}
""")
EMPREINTE_INVERSION = (
    "038f39674423c286fb888c4000b4cbb349135eb43effefbd00878778701b36fe")


def _p_contre_seuil(blocs: Sequence[tuple[int, int]], seuil: float,
                    tirages: int, graine: int) -> float:
    """Part des tirages de blocs (avec remise) où le taux ne dépasse pas
    `seuil`. `blocs` : (entrées, gagnées) par paire × jour ; sans bloc,
    1."""
    if not blocs:
        return 1.0
    rng = random.Random(graine)
    k = len(blocs)
    contre = 0
    for _ in range(tirages):
        n = g = 0
        for a, b in rng.choices(blocs, k=k):
            n += a
            g += b
        if g / n <= seuil:              # chaque bloc compte ≥ 1 entrée
            contre += 1
    return contre / tirages


def confirmation_inversion(base: Sequence[Exemple],
                           ancienne: Mapping | None = None) -> dict:
    """Les inversions pré-inscrites le 01/12 : dans chaque contexte, le sens
    opposé à la course, jugé une seule fois, au rejeu qui atteint la fin de
    la période. Avant : des comptes, aucun taux."""
    try:
        em.exiger_le_gel(PARAMETRES_INVERSION, EMPREINTE_INVERSION)
    except ValueError as erreur:
        return {"erreur": str(erreur)}
    if (isinstance(ancienne, Mapping) and ancienne.get("verdicts")
            and ancienne.get("empreinte") == EMPREINTE_INVERSION):
        return dict(ancienne)
    p = PARAMETRES_INVERSION
    r = p["regard"]
    debut = _instant(p["donnees"]["debut_utc"])
    fin = _instant(p["donnees"]["fin_utc"])
    neuves = [e for e in base if e.ts_sec >= debut]
    acquises = [e for e in neuves if e.ts_sec < fin]
    inversions = p["inversions"]
    sortie: dict = {
        "empreinte": EMPREINTE_INVERSION, "debut": debut, "fin": fin,
        "n": len(acquises),
        "dans_le_contexte": {nom: sum(ecartee(e.contexte, i["contexte"])
                                      for e in acquises)
                             for nom, i in inversions.items()},
    }
    if not neuves or max(e.ts_sec for e in neuves) < fin:
        return sortie                       # aucun taux avant le regard
    if len(acquises) < r["entrees_minimum"]:
        sortie["verdicts"] = {"non_concluante": True}
        return sortie
    ps, comptes = {}, {}
    for nom, i in inversions.items():
        blocs: dict[tuple[str, int], list[int]] = {}
        for e in acquises:
            if ecartee(e.contexte, i["contexte"]):
                b = blocs.setdefault((e.pair, e.ts_sec // 86400), [0, 0])
                b[0] += 1
                b[1] += int(not e.gagne)    # l'inverse gagne quand elle perd
        comptes[nom] = [sum(b[0] for b in blocs.values()),
                        sum(b[1] for b in blocs.values())]
        ps[nom] = _p_contre_seuil([tuple(b) for b in blocs.values()],
                                  r["seuil_de_rentabilite"], r["tirages"],
                                  r["graine"])
    retenues = benjamini_hochberg(ps, r["q"])
    sortie["verdicts"] = {
        nom: {"inversees": comptes[nom], "p": ps[nom],
              "confirmee": nom in retenues and comptes[nom][0] > 0
              and comptes[nom][1] / comptes[nom][0]
              > r["seuil_de_rentabilite"]}
        for nom in inversions}
    return sortie


def texte_inversion(c: Mapping | None) -> str:
    """La section de /experiences : des comptes avant le regard du 30/12,
    les verdicts après."""
    if not c:
        return ""
    if c.get("erreur"):
        return (f"⚠ <b>Inversion des contextes perdants</b> fermée : "
                f"{c['erreur']}.")
    import time
    jour = lambda ts: time.strftime("%d/%m", time.gmtime(ts))  # noqa: E731
    inversions = PARAMETRES_INVERSION["inversions"]
    tete = (f"<b>Inversion des contextes perdants</b> (gel "
            f"{c['empreinte'][:8]}…, entrées du {jour(c['debut'])} au "
            f"{jour(c['fin'])}, que personne n'a vues)")
    v = c.get("verdicts")
    if not v:
        dans = " · ".join(f"{nom} {k}"
                          for nom, k in c["dans_le_contexte"].items())
        return (f"{tete} : {c['n']} entrées acquises. Dans chaque contexte : "
                f"{dans}. Aucun taux avant le regard du {jour(c['fin'])}.")
    if v.get("non_concluante"):
        return f"{tete} : non concluante, {c['n']} entrées seulement."
    lignes = [f"{tete} : regard sur {c['n']} entrées, seuil "
              f"{_pct(PARAMETRES_INVERSION['regard']['seuil_de_rentabilite'])}"
              f"."]
    for nom, x in v.items():
        n, g = x["inversees"]
        verdict = ("✅ confirmée : candidate pour la course en démo, sur "
                   "votre accord" if x["confirmee"] else
                   "❌ non confirmée : abandonnée")
        lignes.append(f"  {nom} {inversions[nom]['libelle']} : inversées "
                      f"{_pct(_taux(n, g))} sur {n} · p {x['p']:.3f} → "
                      f"{verdict}")
    return "\n".join(lignes)


def _mouvement(base: Sequence[Exemple]) -> dict:
    """Le temps du mouvement après l'entrée (MFE/MAE, minute du meilleur
    moment), gagnants et perdants à part. Décrit, ne filtre pas."""
    def mediane(valeurs):
        v = sorted(valeurs)
        return round(v[len(v) // 2], 2) if v else None

    sortie = {}
    for nom, liste in (("tous", base),
                       ("gagnants", [e for e in base if e.gagne]),
                       ("perdants", [e for e in base if not e.gagne])):
        suivis = [e for e in liste if "mfe_15" in e.contexte]
        if not suivis:
            continue
        t = [e.contexte["t_mfe"] for e in suivis]
        sortie[nom] = {
            "n": len(suivis),
            "mfe": mediane(e.contexte["mfe_15"] for e in suivis),
            "mae": mediane(e.contexte["mae_15"] for e in suivis),
            "t_mfe": mediane(t),
            # Quand arrive le meilleur moment : 1-3, 4-6, 7-10, 11-15 min.
            "quand": [sum(1 for x in t if a <= x <= b)
                      for a, b in ((1, 3), (4, 6), (7, 10), (11, 15))],
        }
    return sortie


def _monotone(taux: Sequence[float | None]) -> bool:
    t = [x for x in taux if x is not None]
    return len(t) == len(taux) and (
        all(a <= b for a, b in zip(t, t[1:]))
        or all(a >= b for a, b in zip(t, t[1:])))


def _sens(taux: Sequence[float | None]) -> int:
    t = [x for x in taux if x is not None]
    return 0 if len(t) < 2 else (1 if t[-1] > t[0] else -1)


def _ligne(c: Sequence[int], jours: float) -> str:
    n = c[0] + c[2]
    tr, ta = _taux(c[2], c[3]), _taux(c[0], c[1])
    tout = _taux(n, c[1] + c[3])
    bas = wilson(c[3], c[2], 1.96)[0] if c[2] else 0.0
    par_jour = n / jours
    ev = esperance(tout) if tout is not None else 0.0
    return (f"récents <b>{_pct(tr)}</b> sur {c[2]} (au moins {bas:.0%}) · "
            f"anciens {_pct(ta)} sur {c[0]} · {par_jour:.1f}/jour · "
            f"espérance {ev:+.3f}/ordre, {ev * par_jour:+.2f} mise/jour")


def _cellules(par_sec: Mapping[str, Sequence[int]]) -> str:
    """« 1m 55% · 2m 57% · … » sur les deux périodes réunies."""
    morceaux = []
    for sec, c in par_sec.items():
        n, g = c[0] + c[2], c[1] + c[3]
        if n:
            morceaux.append(f"{int(sec) // 60}m {g / n:.0%}")
    return " · ".join(morceaux) or "—"


def texte_persistance(resultat: Mapping | None) -> str:
    """La persistance des bougies, toutes paires, hors zones."""
    if not resultat:
        return ""
    lignes = ["<b>Persistance des bougies</b> — toutes les bougies M1 "
              "rejouées, hors zones : après N bougies de même couleur, "
              "position dans le sens de la série. ✅ = au-dessus de 52,1 % "
              "sur les DEUX périodes (suivre la série) ; 🔁 = sous 47,9 % sur "
              "les deux (la contrer)."]
    rentables = []
    for nom in ("verte", "rouge"):
        table = resultat.get(nom) or {}
        for n, par_sec in table.items():
            morceaux = []
            for sec, c in par_sec.items():
                if not (c[0] and c[2]):
                    continue
                ta, tr = c[1] / c[0], c[3] / c[2]
                tout = (c[1] + c[3]) / (c[0] + c[2])
                assez = min(c[0], c[2]) >= N_MIN_PERSISTANCE
                marque = ("✅" if assez and min(ta, tr) > SEUIL else
                          "🔁" if assez and max(ta, tr) < 1 - SEUIL else "")
                if marque:
                    rentables.append(f"{n} {nom}s, {int(sec) // 60} min : "
                                     f"{tout:.1%} ({marque}, anciens "
                                     f"{ta:.1%} sur {c[0]}, récents "
                                     f"{tr:.1%} sur {c[2]})")
                morceaux.append(f"{int(sec) // 60}m {tout:.1%}{marque}")
            total = sum(c[0] + c[2] for c in par_sec.values()) // max(
                1, len(par_sec))
            plus = "+" if int(n) == resultat.get("n_max") else ""
            pluriel = "s" if int(n) > 1 else ""
            lignes.append(f"  {n}{plus} {nom}{pluriel} ({total} cas) : "
                          + " · ".join(morceaux))
    if rentables:
        lignes.append("Au-delà du seuil sur les deux périodes :")
        lignes += [f"  • {r}" for r in rentables[:12]]
    else:
        lignes.append("→ Aucune longueur de série ne donne un avantage "
                      "au-delà du seuil sur les deux périodes : la couleur "
                      "des bougies passées ne prédit pas la suite, seule.")
    return "\n".join(lignes)


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v:.1%}"


def texte_donnees(persistance: Mapping | None) -> str:
    """Ce que le rejeu a réellement lu : de quoi voir qu'il manque des
    données avant de croire un résultat."""
    import time
    donnees = (persistance or {}).get("donnees")
    if not donnees:
        return ""
    jour = lambda ts: time.strftime("%d/%m %H:%M", time.gmtime(ts))  # noqa
    lues = sum(d[0] for d in donnees.values())
    closes = sum(d[1] for d in donnees.values())
    recentes = sum(d[4] for d in donnees.values())
    debuts = [d[2] for d in donnees.values() if d[2]]
    fins = [d[3] for d in donnees.values() if d[3]]
    lignes = [f"<b>Données rejouées</b> : {closes} bougies closes sur "
              f"{lues} lues, {len(donnees)} paires"
              + (f", du {jour(min(debuts))} au {jour(max(fins))} UTC"
                 if debuts else "")
              + f" ; depuis le {jour(persistance['coupure'])} : {recentes} "
                f"bougies closes ({recentes / closes:.0%})" if closes else
              "<b>Données rejouées</b> : aucune bougie close."]
    if fins:
        derniere = max(fins)
        fin = persistance.get("fin")
        if fin and fin - derniere > 3 * 3600:
            lignes.append(f"  ⚠ la dernière bougie close lue date de "
                          f"{(fin - derniere) / 3600:.0f} h avant le rejeu : "
                          f"il ne voit pas les données récentes.")
        en_retard = sorted(p.replace("_otc", "") for p, d in donnees.items()
                           if d[3] and derniere - d[3] > 6 * 3600)
        non_closes = lues - closes
        if non_closes > 0.05 * max(1, lues):
            lignes.append(f"  ⚠ {non_closes} bougies lues mais NON closes "
                          f"({non_closes / lues:.0%}) : le rejeu les ignore.")
        if en_retard:
            lignes.append(f"  ⚠ sans bougie close depuis plus de 6 h avant "
                          f"la dernière : {', '.join(en_retard)}")
    return "\n".join(lignes)


def texte(resultat: Mapping | None) -> str:
    """`/experiences`."""
    if not resultat:
        return ("🔬 Expériences pas encore calculées : elles accompagnent le "
                "rejeu quotidien (quelques minutes après un redémarrage).")
    if "note" in resultat:
        donnees = texte_donnees(resultat.get("persistance"))
        return f"🔬 {resultat['note']}" + (f"\n{donnees}" if donnees else "")
    import time
    coupe = time.strftime("%d/%m", time.gmtime(resultat["coupure"]))
    jours = resultat["jours"]
    ref = resultat["reference"]
    gain, creux = resultat["plan"]
    s = resultat["series"]
    periode = resultat.get("periode")
    lignes = [
        f"🔬 <b>Expériences — référence {resultat['nom']}</b> (ce que la "
        f"course joue, décrit à l'entrée)",
        f"Population : <b>entrées confirmées {resultat['nom']}</b> (ZoneH1 "
        f"+ confirmation M1, règle de l'heure comprise). Ce n'est pas la "
        f"population de /laboratoire (ZoneH1 sans confirmation).",
        f"Étalonnage jusqu'au {coupe}, <b>jugement depuis le {coupe}</b>. "
        f"Seuil de rentabilité {SEUIL:.1%}, espérance = p × 0,92 − (1 − p).",
    ]
    if periode:
        jour = lambda ts: time.strftime("%d/%m", time.gmtime(ts))  # noqa
        lignes.append(f"Entrées rejouées du {jour(periode[0])} au "
                      f"{jour(periode[1])} ; débits par jour de collecte "
                      f"réelle ({jours:g} j).")
    donnees = texte_donnees(resultat.get("persistance"))
    if donnees:
        lignes.append(donnees)
    lignes += [
        "",
        f"<b>Référence</b> : {_ligne(ref, jours)}",
        f"  plan 2 pas : {gain:+.2f} $, creux −{creux:.2f} $",
        f"  pertes d'affilée (tous signaux, dans l'ordre) : plus longue "
        f"{s['max']} ; séries de 2+ : {s['vues']['2']} (hasard "
        f"{s['attendues']['2']}), 3+ : {s['vues']['3']} (hasard "
        f"{s['attendues']['3']}), 4+ : {s['vues']['4']} (hasard "
        f"{s['attendues']['4']})",
    ]
    for section in (texte_confirmation(resultat.get("confirmation")),
                    texte_inversion(resultat.get("inversion"))):
        if section:
            lignes += ["", section]
    if resultat.get("echeances"):
        lignes += ["", "<b>Échéance</b> (mêmes entrées, seule la sortie "
                       "change ; ⚠ payout supposé identique) :"]
        for sec, c in resultat["echeances"].items():
            lignes.append(f"  {int(sec) // 60} min : {_ligne(c, jours)}")
    if resultat.get("delai"):
        lignes += ["", "<b>Délai de la confirmation</b> :"]
        for k, c in resultat["delai"].items():
            lignes.append(f"  bougie n°{k} : {_ligne(c, jours)}")
    for v in resultat["variables"]:
        lignes += ["", f"<b>{v['libelle']}</b>"
                   + (" — 📈 gradient constant sur les deux périodes"
                      if v["gradient"] else "")]
        for i, t in enumerate(v["tiers"]):
            marque = " ⬅ pire tiers à l'étalonnage" if i == v["pire"] else ""
            lignes.append(f"  {t['libelle']} : {_ligne(t['compte'], jours)}"
                          f"{marque}")
        lignes.append(f"  sans le pire tiers : {_ligne(v['sans_pire'], jours)}")
        lignes.append(f"  {v['verdict']}")
        for t, par_sec in zip(v["tiers"], v.get("par_echeance") or ()):
            lignes.append(f"  ⏱ {t['libelle']} : {_cellules(par_sec)}")
    if resultat.get("combine"):
        c = resultat["combine"]
        noms = ", ".join(dict(VARIABLES).get(k, k).split(" — ")[0]
                         for k in c["cles"])
        lignes += ["", f"<b>EXP-020 E — filtre combiné</b> (sans le pire "
                       f"tiers de chacune : {noms})",
                   f"  {_ligne(c['compte'], jours)}", f"  {c['verdict']}"]
    if resultat.get("mouvement"):
        lignes += ["", "<b>Temps du mouvement après l'entrée</b> (15 min "
                       "suivies, en amplitudes M1 ; médianes)"]
        for nom, m in resultat["mouvement"].items():
            q = m["quand"]
            total = max(1, sum(q))
            lignes.append(
                f"  {nom} ({m['n']}) : meilleur point +{m['mfe']} à la "
                f"{m['t_mfe']:.0f}e minute, pire −{m['mae']} ; meilleur "
                f"moment à 1-3 min {q[0] / total:.0%}, 4-6 {q[1] / total:.0%}"
                f", 7-10 {q[2] / total:.0%}, 11-15 {q[3] / total:.0%}")
    if resultat.get("elan"):
        lignes += ["", "<b>Seuils d'élan sur 30 min</b> (on écarte les "
                       "entrées dont l'élan va plus loin contre le trade) :"]
        for x in resultat["elan"]:
            lignes.append(f"  élan au moins {x['seuil']:+.1f} : "
                          f"{_ligne(x['compte'], jours)}")
            lignes.append(f"    {x['verdict']}")
    persistance = texte_persistance(resultat.get("persistance"))
    if persistance:
        lignes += ["", persistance]
    lignes.append(
        "\n⚠ Plus de vingt comparaisons : une sur vingt passe par hasard. "
        "Un ✅ désigne une candidate pour la démo, pas une découverte.")
    return "\n".join(lignes)
