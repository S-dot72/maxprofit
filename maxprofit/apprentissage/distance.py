"""
L'échéance selon la distance de la nouvelle résistance.

Demandé le 27/12, devant un trade perdu à 15 minutes : « le temps d'expiration
devait être plus court vu la proximité de la résistance par rapport au point
d'entrée du trade ». Le prix faisait le trajet entre les deux niveaux en 3 à 6
minutes ; 15 lui laissaient le temps de revenir.

Chaque trade est rejugé à 5, 10 et 15 minutes, rangé par la distance qui le
sépare du niveau à atteindre (en amplitudes, la hauteur moyenne des 60
dernières bougies). Une échéance plus courte sauve des pertes et gâche des
gains : les deux se comptent, sur les mêmes trades. Les classes et la règle
sont fixées ici, avant de lire le moindre compte.

⚠ Ce module compte. L'échéance d'aucun ordre n'en dépend.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from math import comb, inf

ECHEANCES: tuple[int, ...] = (300, 600, 900)
#: (distance maximale, nom, échéance de la règle « plus court quand c'est
#: proche »).
CLASSES: tuple[tuple[float, str, int], ...] = (
    (1.7, "moins de 1,7", 300), (2.5, "1,7 à 2,5", 600),
    (4.0, "2,5 à 4", 900), (inf, "4 et plus", 900))
#: Pas de nouvelle résistance devant l'entrée.
AUCUNE = "aucune"
REGLE: dict[str, int] = {**{nom: sec for _, nom, sec in CLASSES}, AUCUNE: 900}
REGLE_EN_MOTS = "5 min sous 1,7 ; 10 min jusqu'à 2,5 ; sinon 15"

#: (trades, gagnés à 5 min, à 10, à 15, pertes à 15 min que la règle gagne,
#: gains à 15 min qu'elle perd)
Compte = tuple[int, int, int, int, int, int]
#: En dessous, un taux ne se lit pas.
ASSEZ = 30


def classe(ctx: Mapping[str, float]) -> str | None:
    """Sa classe de distance ; `None` si le contexte n'en dit rien (un ordre
    d'avant le 27/12 dont les bougies manquent)."""
    d = ctx.get("reste_a_atteindre")
    if d is None:
        return AUCUNE if "contact_rang" in ctx else None
    return next((nom for jusqu_a, nom, _ in CLASSES if d < jusqu_a), None)


def compter(trades: Iterable[tuple[Mapping[str, float], Mapping[int, bool]]]
            ) -> dict[str, Compte]:
    """`trades` : (contexte à l'entrée, {échéance: gagné}). Seuls comptent
    ceux jugés aux trois échéances : chaque colonne porte les mêmes."""
    sortie = {nom: [0] * 6 for nom in REGLE}
    for ctx, issues in trades:
        nom = classe(ctx)
        if nom is None or not all(sec in issues for sec in ECHEANCES):
            continue
        gagnes = [bool(issues[sec]) for sec in ECHEANCES]
        regle, quinze = bool(issues[REGLE[nom]]), gagnes[-1]
        for k, v in enumerate((True, *gagnes, regle and not quinze,
                               quinze and not regle)):
            sortie[nom][k] += v
    return {nom: tuple(c) for nom, c in sortie.items() if c[0]}


def hasard(mieux: int, pires: int) -> float:
    """La probabilité d'un partage au moins aussi inégal si chaque trade changé
    avait une chance sur deux d'y gagner."""
    n = mieux + pires
    return min(1.0, 2 * sum(comb(n, k) for k in range(max(mieux, pires), n + 1))
               / 2 ** n)


def tableau(comptes: Mapping[str, Compte], titre: str) -> str:
    """Une ligne par distance : combien de trades, et le % gagné à 5, 10 et 15
    minutes."""
    return "\n".join(
        [f"{titre:<13}{'n':>5}" + "".join(f"{sec // 60:>5}"
                                          for sec in ECHEANCES)]
        + [f"{nom:<13}{c[0]:>5}" + "".join(
            f"{100 * g / c[0]:>5.0f}" for g in c[1:4])
           for nom in REGLE if (c := comptes.get(nom))])


def bilan(comptes: Mapping[str, Compte]) -> str:
    """Ce que la règle aurait donné, face aux 15 minutes jouées."""
    from maxprofit.apprentissage.lecons import SEUIL, wilson
    n, _, _, quinze, mieux, pires = map(sum, zip(*comptes.values()))
    regle = quinze + mieux - pires
    texte = (f"{100 * regle / n:.0f} % gagnés au lieu de "
             f"{100 * quinze / n:.0f} % : {_accord(mieux, 'perte')} "
             f"sauvée{'s' if mieux > 1 else ''}, {_accord(pires, 'gain')} "
             f"gâché{'s' if pires > 1 else ''}. ")
    if mieux + pires < ASSEZ:
        return texte + "Trop peu de cas pour trancher."
    if hasard(mieux, pires) > 0.05:
        return texte + "Écart trop petit pour trancher."
    if mieux < pires:
        return texte + "⚠ Net : elle fait perdre."
    if wilson(regle, n, 1.96)[0] > SEUIL:
        return texte + "✅ Net, et au-dessus du point mort."
    return texte + ("👀 Net, mais le point mort n'est pas encore dépassé à "
                    "coup sûr.")


def _accord(n: int, mot: str) -> str:
    return f"{n} {mot}{'s' if n > 1 else ''}"


def texte(sources: Sequence[tuple[str, Mapping[str, Compte] | None]]) -> str:
    """`sources` : (nom, comptes) ; `None` : pas encore compté."""
    connues = [(nom, c) for nom, c in sources if c]
    lignes = ["<b>Selon la distance de la nouvelle résistance</b> (en "
              "amplitudes), % gagnés à 5, 10 et 15 min :"]
    if connues:
        lignes += ["<pre>" + "\n\n".join(tableau(c, nom.lower())
                                         for nom, c in connues) + "</pre>",
                   f"<b>Plus court quand elle est proche</b> "
                   f"({REGLE_EN_MOTS}) :"]
    for nom, c in sources:
        lignes.append(f"• {nom} : " + (
            bilan(c) if c else "pas encore fini, relancez /echeances plus tard."
            if c is None else "aucun trade jugé aux trois échéances."))
    return "\n".join(lignes)
