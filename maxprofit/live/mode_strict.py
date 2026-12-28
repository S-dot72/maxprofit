"""
L'analyse du mode strict, dès son lancement.

Demandé le 25/12 : « Après deux pertes avertis qu'on est passé en mode strict,
j'aimerais qu'on analyse ce mode dès son lancement dans le bot pour voir ses
faiblesses ».

Après deux pertes d'affilée, la course écarte des signaux (les règles sont
dans `plan_demo.motifs_du_mode_strict`). Ses ordres ne montrent que ce que le
mode strict laisse partir ; ses faiblesses sont dans ce qu'il écarte. Chaque
signal écarté est donc noté avec ses raisons, puis jugé à son échéance sur nos
bougies, sans ordre : aurait-il gagné ?

Cinq faiblesses sont cherchées :

- un tri trop serré : presque aucun signal ne passe, la course attend ;
- une raison qui écarte des signaux GAGNANTS ;
- un tri qui ne trie pas : ce qu'il écarte gagne autant que ce qu'il laisse ;
- une attente trop longue avant l'ordre suivant ;
- un premier ordre qui perd quand même, et la série qui continue.

Sur vingt signaux, le hasard seul dépasse le seuil presque une fois sur deux :
une faiblesse n'est dite PROUVÉE que si l'écart tient à 95 %. Sinon, elle est
« à surveiller ».

⚠ Ce module compte, il ne décide de rien et ne lit aucune base.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from math import sqrt
from statistics import median

from maxprofit.apprentissage.lecons import SEUIL, wilson

#: En dessous, une proportion ne dit rien : la même barre que /bilan.
ASSEZ_POUR_JUGER = 20
#: Une attente plus longue est une faiblesse (la course prévient aussi à 3 h).
ATTENTE_LONGUE_SEC = 3 * 3600
#: Premiers ordres qu'il faut pour juger s'ils arrêtent la série.
ASSEZ_DE_PREMIERS_ORDRES = 10
#: Un palier qui laisse partir moins d'un ordre sur dix est trop serré.
PASSAGE_MINIMAL = 0.10
#: Ce que rapporte un gain, en mises, au payout maximum.
GAIN_PAR_MISE = 0.92


@dataclass
class SignalEcarte:
    """Un signal que le mode strict n'a pas joué, et ce qu'il aurait donné."""

    #: L'entrée qu'il aurait eue : la fin de sa bougie.
    ts_sec: int
    paire: str
    achat: bool
    entree: float
    echeance: int
    motifs: tuple[str, ...]
    #: Les pertes d'affilée à ce moment-là.
    pertes: int
    #: « » en attente, « win », « loose », « draw », « inconnu » (sans bougie).
    issue: str = ""

    def juger(self, sortie: float) -> None:
        self.issue = ("draw" if sortie == self.entree else
                      "win" if (sortie > self.entree) == self.achat
                      else "loose")

    def en_liste(self) -> list:
        return [self.ts_sec, self.paire, int(self.achat), self.entree,
                self.echeance, ",".join(self.motifs), self.pertes, self.issue]

    @classmethod
    def de_liste(cls, x: Sequence) -> "SignalEcarte":
        return cls(int(x[0]), str(x[1]), bool(x[2]), float(x[3]), int(x[4]),
                   tuple(m for m in str(x[5]).split(",") if m), int(x[6]),
                   str(x[7]))


def relire(sauve: Mapping | None) -> list[SignalEcarte]:
    """Les signaux écartés d'un état sauvé. Une ligne illisible est laissée :
    une mesure perdue vaut mieux qu'une course qui ne redémarre pas."""
    sortie = []
    for x in (sauve or {}).get("ecartes") or ():
        try:
            sortie.append(SignalEcarte.de_liste(x))
        except (TypeError, ValueError, IndexError):
            continue
    return sortie


@dataclass
class Declenchement:
    """Un passage en mode strict : de la perte qui l'ouvre au gain qui le
    ferme."""

    debut: int
    #: Les ordres pris SOUS lui, le gain qui le ferme compris.
    ordres: list = field(default_factory=list)
    fin: int | None = None
    #: La série de pertes, celles d'avant lui comprises.
    pertes: int = 0
    #: Un nouveau plan l'a coupé : le compte des pertes repart à zéro.
    coupe: bool = False

    @property
    def attente(self) -> int | None:
        """Du début au premier ordre, en secondes ; `None` sans ordre."""
        return (max(0, self.ordres[0].clic_ts_ms // 1000 - self.debut)
                if self.ordres else None)

    @property
    def pertes_sous_lui(self) -> int:
        return sum(o.resultat == "loose" for o in self.ordres)


def _denoues(ordres: Iterable) -> list:
    """Les ordres gagnés ou perdus, dans l'ordre des clics. Une égalité ne
    compte ni comme gain ni comme perte, comme dans la course."""
    return sorted((o for o in ordres
                   if o.accepte and o.resultat in ("win", "loose")),
                  key=lambda o: o.clic_ts_ms)


def _denouement(o) -> int:
    return o.clic_ts_ms // 1000 + o.expiration_sec


def declenchements(ordres: Iterable, seuil: int, depuis: int,
                   en_route: bool = True) -> list[Declenchement]:
    """Chaque passage en mode strict d'UNE campagne depuis `depuis`.

    `en_route` : la campagne tourne encore, un passage ouvert est en cours ;
    sinon, un nouveau plan l'a coupé.
    """
    sortie: list[Declenchement] = []
    liste = _denoues(ordres)
    pertes, ouvert = 0, None
    for o in liste:
        if ouvert is not None and o.clic_ts_ms // 1000 >= depuis:
            ouvert.ordres.append(o)
        if o.resultat == "loose":
            pertes += 1
            if pertes == seuil:
                ouvert = Declenchement(max(depuis, _denouement(o)))
            if ouvert is not None:
                ouvert.pertes = pertes
            continue
        if ouvert is not None and ouvert.ordres:
            ouvert.fin = _denouement(o)
            sortie.append(ouvert)
        pertes, ouvert = 0, None
    if ouvert is not None and (en_route or _denouement(liste[-1]) >= depuis):
        ouvert.coupe = not en_route
        sortie.append(ouvert)
    return sortie


def apres_des_pertes(ordres: Iterable, seuil: int, avant: int) -> list:
    """Les ordres pris après `seuil` pertes d'affilée ou plus AVANT le mode
    strict : ce à quoi il se compare."""
    sortie, pertes = [], 0
    for o in _denoues(ordres):
        if pertes >= seuil and o.clic_ts_ms // 1000 < avant:
            sortie.append(o)
        pertes = pertes + 1 if o.resultat == "loose" else 0
    return sortie


def duree(sec: int) -> str:
    minutes = max(0, int(sec)) // 60
    return (f"{minutes} min" if minutes < 60
            else f"{minutes // 60} h {minutes % 60:02d}")


def _gagnes(liste: Iterable, champ: str = "resultat") -> int:
    return sum(getattr(x, champ) == "win" for x in liste)


def _taux(gagnes: int, n: int) -> str:
    bas, haut = wilson(gagnes, n, 1.96)
    return (f"{gagnes}/{n}, <b>{gagnes / n:.0%}</b> (entre {bas:.0%} et "
            f"{haut:.0%} à 95 %)")


def compte_des_ecartes(ecartes: Iterable[SignalEcarte]) -> str:
    """« 7 écartés : 4 auraient perdu, 2 auraient gagné, 1 pas encore jugé »"""
    liste = list(ecartes)
    if not liste:
        return "aucun signal écarté"
    morceaux = [f"{sum(r.issue == issue for r in liste)} {libelle}"
                for issue, libelle in (("loose", "auraient perdu"),
                                       ("win", "auraient gagné"),
                                       ("draw", "à égalité"),
                                       ("", "pas encore jugé(s)"),
                                       ("inconnu", "sans bougie pour juger"))
                if any(r.issue == issue for r in liste)]
    return f"{len(liste)} signal(aux) écarté(s) : " + ", ".join(morceaux)


def faiblesses(passages: Sequence[Declenchement],
               ecartes: Sequence[SignalEcarte], pris: Sequence,
               libelles: Mapping[str, str], maintenant: int,
               passage: Sequence[tuple[int, int, int]] = ()
               ) -> list[tuple[bool, str]]:
    """Ce que les comptes reprochent au mode strict : (prouvé ?, texte). Un
    tri serré et une attente sont des faits ; un taux doit tenir à 95 % pour
    être prouvé. `passage` : (pertes, ordres laissés partir, ordres) de chaque
    palier, sur les ordres pris hors de lui."""
    sortie = []
    for pertes, laisses, n in passage:
        if n >= ASSEZ_POUR_JUGER and laisses < PASSAGE_MINIMAL * n:
            sortie.append((
                True, f"après {pertes} pertes, il ne laisse presque rien "
                f"partir : {laisses} de vos {n} ordres. La course peut "
                f"attendre " + ("des jours" if laisses else
                                "sans fin (MODE_STRICT=0 le coupe)")))
    juges = [r for r in ecartes if r.issue in ("win", "loose")]
    for motif in dict.fromkeys(m for r in juges for m in r.motifs):
        sous = [r for r in juges if motif in r.motifs]
        gagnes = _gagnes(sous, "issue")
        if len(sous) >= ASSEZ_POUR_JUGER and gagnes / len(sous) >= SEUIL:
            sortie.append((
                wilson(gagnes, len(sous), 1.96)[0] >= SEUIL,
                f"« {libelles.get(motif, motif)} » écarte des gagnants : "
                f"{gagnes} de ses {len(sous)} signaux auraient gagné "
                f"({gagnes / len(sous):.0%}, au-dessus du seuil de "
                f"{SEUIL:.1%})"))
    if len(juges) >= ASSEZ_POUR_JUGER and len(pris) >= ASSEZ_POUR_JUGER:
        ecarte = _gagnes(juges, "issue") / len(juges)
        laisse = _gagnes(pris) / len(pris)
        if ecarte >= laisse:
            ensemble = ((_gagnes(juges, "issue") + _gagnes(pris))
                        / (len(juges) + len(pris)))
            ecart = sqrt(ensemble * (1 - ensemble)
                         * (1 / len(juges) + 1 / len(pris)))
            sortie.append((
                ecarte - laisse >= 1.645 * ecart > 0,
                f"il ne trie pas : ce qu'il écarte aurait gagné {ecarte:.0%} "
                f"du temps, ce qu'il laisse partir gagne {laisse:.0%}"))
    attentes = [p.attente if p.attente is not None else maintenant - p.debut
                for p in passages
                if p.attente is not None or (p.fin is None and not p.coupe)]
    longues = sum(a >= ATTENTE_LONGUE_SEC for a in attentes)
    if longues:
        sortie.append((
            True, f"l'attente du premier ordre a dépassé "
            f"{ATTENTE_LONGUE_SEC // 3600} h dans {longues} passage(s) sur "
            f"{len(attentes)}"))
    premiers = [p.ordres[0] for p in passages if p.ordres]
    perdus = len(premiers) - _gagnes(premiers)
    if len(premiers) >= ASSEZ_DE_PREMIERS_ORDRES and \
            2 * perdus >= len(premiers):
        sortie.append((
            wilson(perdus, len(premiers), 1.96)[0] >= 0.5,
            f"son premier ordre perd au moins une fois sur deux ({perdus} "
            f"sur {len(premiers)}) : la série continue malgré lui"))
    return sortie


def texte_de_l_analyse(campagnes: Sequence[Sequence],
                       ecartes: Sequence[SignalEcarte], *, maintenant: int,
                       depuis: int, seuil: int, palier_contacts: int,
                       etat: str, evite: str, evite_ensuite: str,
                       laisse: tuple[int, int, int] | None,
                       libelles: Mapping[str, str], entree: str = "") -> str:
    """Le message de /strict.

    `campagnes` : les ordres de chaque campagne, la plus récente en dernier
    (un nouveau plan remet le compte des pertes à zéro). `laisse` : (ordres
    pris hors de lui, combien seraient partis au 1er palier, au 2e).
    `entree` : ce que l'ordre attend en plus du tri, en clair.
    """
    passages = [p for k, ordres in enumerate(campagnes)
                for p in declenchements(ordres, seuil, depuis,
                                        en_route=k == len(campagnes) - 1)]
    pris = [o for p in passages for o in p.ordres]
    avant = [o for ordres in campagnes
             for o in apres_des_pertes(ordres, seuil, depuis)]
    juges = [r for r in ecartes if r.issue in ("win", "loose")]

    lignes = [f"🛡 <b>Mode strict</b> — {etat}",
              f"Après {seuil} pertes d'affilée, il évite : {evite}.",
              f"Après {palier_contacts} : aussi {evite_ensuite}."]
    if entree:
        lignes.append(entree)
    if laisse and laisse[0]:
        lignes.append(
            f"Sur vos {laisse[0]} ordres pris hors de lui, il en aurait "
            f"laissé partir {laisse[1]} après {seuil} pertes, {laisse[2]} "
            f"après {palier_contacts}"
            + (", sans compter l'attente de l'englobante." if entree
               else "."))

    jour = time.strftime("%d/%m", time.gmtime(depuis))
    lignes.append(f"\n<b>Ses passages</b> depuis le {jour} : {len(passages)}")
    if passages:
        finis = [p for p in passages if p.fin is not None]
        issues = [(sum(p.pertes_sous_lui == 0 for p in finis),
                   "finis par un gain au 1er ordre"),
                  (sum(p.pertes_sous_lui == 1 for p in finis),
                   "après 1 perte de plus"),
                  (sum(p.pertes_sous_lui > 1 for p in finis),
                   "après 2 pertes de plus ou davantage"),
                  (sum(p.fin is None and not p.coupe for p in passages),
                   "en cours"),
                  (sum(p.coupe for p in passages), "coupé(s) par un nouveau plan")]
        lignes.append("• " + " · ".join(f"{n} {quoi}" for n, quoi in issues
                                        if n))
        attentes = [p.attente for p in passages if p.attente is not None]
        if attentes:
            lignes.append(f"• Attente du 1er ordre : "
                          f"{duree(median(attentes))} d'habitude, "
                          f"{duree(max(attentes))} au plus")
        lignes.append(f"• Plus longue série : "
                      f"{max(p.pertes for p in passages)} pertes d'affilée")

    lignes.append("\n<b>Les ordres qu'il a laissés partir</b>")
    if pris:
        lignes.append(f"• Gagnés : {_taux(_gagnes(pris), len(pris))}")
        paliers: dict[int, list] = {}
        englobantes = []
        for o in pris:
            contexte = (o.brut or {}).get("contexte") or {}
            palier = contexte.get("palier_strict")
            if palier:
                paliers.setdefault(int(palier), []).append(o)
            if contexte.get("entree_englobante"):
                englobantes.append(o)
        lignes += [f"• après {k} pertes"
                   + (" ou plus" if k >= palier_contacts else "")
                   + f" : {_gagnes(v)}/{len(v)} gagnés"
                   for k, v in sorted(paliers.items())]
        if englobantes:
            lignes.append(f"• entrés sur une englobante : "
                          f"{_gagnes(englobantes)}/{len(englobantes)} gagnés")
    else:
        lignes.append("• aucun pour l'instant")
    if avant:
        lignes.append(f"• Avant lui, après {seuil} pertes ou plus : "
                      f"{_taux(_gagnes(avant), len(avant))}")

    lignes.append("\n<b>Les signaux qu'il a écartés</b> (notés depuis le "
                  "25/12, un par paire et par quart d'heure, jugés à "
                  "l'échéance sans ordre)")
    lignes.append("• " + compte_des_ecartes(ecartes))
    if juges:
        gagnes = _gagnes(juges, "issue")
        effet = len(juges) - gagnes - GAIN_PAR_MISE * gagnes
        lignes.append(f"• Ils auraient gagné : {_taux(gagnes, len(juges))}")
        lignes.append(f"• Bilan de ne pas les avoir joués : {effet:+.1f} "
                      f"fois la mise")
        lignes.append("Par raison (un signal peut en avoir plusieurs) :")
        comptes = []
        for motif in dict.fromkeys(m for r in juges for m in r.motifs):
            sous = [r for r in juges if motif in r.motifs]
            comptes.append((len(sous), _gagnes(sous, "issue"), motif))
        lignes += [f"• {libelles.get(m, m)} : {g}/{n} auraient gagné "
                   f"({g / n:.0%})"
                   for n, g, m in sorted(comptes, key=lambda x: -x[0])]

    lignes.append("\n<b>Ses faiblesses</b>")
    trouvees = faiblesses(
        passages, ecartes, pris, libelles, maintenant,
        passage=((seuil, laisse[1], laisse[0]),
                 (palier_contacts, laisse[2], laisse[0])) if laisse else ())
    lignes += [f"⚠ {texte}" for prouve, texte in trouvees if prouve]
    lignes += [f"À surveiller (pas encore prouvé) : {texte}"
               for prouve, texte in trouvees if not prouve]
    if len(juges) < ASSEZ_POUR_JUGER or len(pris) < ASSEZ_POUR_JUGER:
        lignes.append(
            f"Trop tôt pour juger son tri : {len(juges)} signaux écartés "
            f"jugés et {len(pris)} ordres pris sous lui, il en faut "
            f"{ASSEZ_POUR_JUGER} de chaque.")
    elif not trouvees:
        lignes.append("Aucune mesurée pour l'instant.")
    return "\n".join(lignes)
