"""
Une paire qui ne sert à rien laisse sa place à une devise plus souvent à 92 %.

Demandé le 27/12 : « btcUSD_otc ne sert à rien il faut le changer par une autre
paire plus souvent à 92 % ». Sur une crypto, le broker refuse l'échéance de 15
minutes, et la tolérance de la stratégie vaut 36 fois une bougie : aucun des 629
signaux rejoués du 20 au 24/12 ne vient d'elle.

La liste suivie est `PAIRES_FIXES`, réglée à la main sur Render : le code ne
peut pas la réécrire. L'échange se fait donc au démarrage, à la même place dans
la liste et sans un abonnement de plus (le broker a bloqué l'adresse à 32
paires, 29 tiennent). La remplaçante est la paire de devises non suivie qui a
passé le plus de TEMPS au payout maximum sur sept jours.

Le choix est gardé en base : refait à chaque déploiement, il suivrait les
payouts de la semaine et les bougies se fragmenteraient (voir
`collect.classement`). Il n'est refait que si les bougies de la remplaçante
montrent que la course l'écarte aussi. Retirer BTCUSD_otc de `PAIRES_FIXES`
l'annule.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace

from maxprofit.collect.classement import JOURS_DE_CLASSEMENT, parts_du_temps
from maxprofit.live.diagnostic_paires import hors_echelle
from maxprofit.live.plan_demo import paires_exclues
from maxprofit.store import reglages

log = logging.getLogger("hosting.remplacement")

A_REMPLACER: tuple[str, ...] = ("BTCUSD_otc",)
#: La clé du choix dans la table `reglages` :
#: {paire retirée : {"par", "part", "part_retiree", "le"}}.
CLE = "paires_remplacees"
#: En dessous, une part du temps ne veut rien dire.
HEURES_MIN = 24
#: Une journée de bougies pour juger une paire, six heures au moins.
BOUGIES, BOUGIES_MIN = 1440, 360
#: Avant de redemander à une base muette ; puis le délai après lequel la
#: collecte démarre sans elle.
PAUSE_SEC, DELAI_SEC = 5, 120

#: Les monnaies, et elles seules : pas d'échéance de 15 minutes sur une crypto,
#: et la stratégie n'a pas été faite pour une action ni pour un métal. Les
#: devises arrimées en sont : BHDCNY_otc est la paire qui a donné le plus de
#: signaux du 20 au 24/12 (80 sur 629).
MONNAIES = frozenset(
    "AED ARS AUD BDT BHD BRL CAD CHF CLP CNH CNY COP CZK DKK DZD EGP EUR GBP "
    "HKD HUF IDR ILS INR IRR JOD JPY KES KRW KWD LBP MAD MXN MYR NGN NOK NZD "
    "OMR PEN PHP PKR PLN QAR RON RUB SAR SEK SGD SYP THB TND TRY TWD UAH USD "
    "VND YER ZAR".split())


@dataclass(frozen=True)
class Echange:
    """La liste à suivre, {remplaçante : paire retirée}, et ce qu'il y a à
    annoncer (rien quand le choix d'avant tient toujours)."""

    paires: tuple[str, ...]
    remplacantes: dict[str, str] = field(default_factory=dict)
    annonces: tuple[str, ...] = ()


def est_une_paire_de_monnaies(nom: str) -> bool:
    base = nom.removesuffix("_otc")
    return (base != nom and len(base) == 6 and base[:3] != base[3:]
            and {base[:3], base[3:]} <= MONNAIES)


def ne_sert_a_rien(conn, paire: str) -> bool:
    """La course écarterait-elle cette paire, d'après ses dernières bougies en
    base ? Sans assez de bougies on ne sait pas encore : non."""
    bougies = [SimpleNamespace(high=float(h), low=float(b), close=float(c))
               for h, b, c in conn.execute(
                   "SELECT high, low, close FROM candles WHERE pair = ? AND "
                   "tf_sec = 60 AND complete = 1 ORDER BY ts_sec DESC LIMIT ?",
                   (paire, BOUGIES)).fetchall()]
    return len(bougies) >= BOUGIES_MIN and hors_echelle(bougies)


def candidates(conn, suivies: Sequence[str], depuis_sec: int
               ) -> list[tuple[str, float]]:
    """(paire, part du temps à 92 %) des paires de devises non suivies, la
    mieux placée d'abord."""
    interdites = {*suivies, *A_REMPLACER, *paires_exclues()}
    noms = [p for (p,) in conn.execute(
        "SELECT DISTINCT pair FROM payouts WHERE ts_sec >= ?",
        (depuis_sec,)).fetchall()
        if p not in interdites and est_une_paire_de_monnaies(p)]
    return [(p, part) for p, part, _, heures in parts_du_temps(
        conn, noms, depuis_sec) if part and heures >= HEURES_MIN]


def remplacer(paires: Sequence[str], conn, maintenant: int) -> Echange:
    liste, qui, annonces = list(paires), {}, []
    choix = reglages.lire(conn, CLE) or {}
    depuis = maintenant - JOURS_DE_CLASSEMENT * 86400
    for vieille in [p for p in paires if p in A_REMPLACER]:
        rang = liste.index(vieille)
        par = (choix.get(vieille) or {}).get("par")
        inutile = par is not None and ne_sert_a_rien(conn, par)
        if par is not None and par not in liste and not inutile:
            liste[rang], qui[par] = par, vieille
            continue
        classees = candidates(conn, liste, depuis)
        bonne = next((c for c in classees if not ne_sert_a_rien(conn, c[0])),
                     None)
        if bonne is None:
            del liste[rang]
            annonces.append(
                f"🔁 <b>{_court(vieille)} n'est plus suivie.</b> Pas encore "
                "assez de relevés de payout pour choisir sa remplaçante : "
                "nouvel essai au prochain démarrage.")
            continue
        liste[rang], qui[bonne[0]] = bonne[0], vieille
        part_retiree = parts_du_temps(conn, [vieille], depuis)[0][1]
        choix[vieille] = {"par": bonne[0], "part": bonne[1],
                          "part_retiree": part_retiree, "le": maintenant}
        reglages.ecrire(conn, CLE, choix)
        annonces.append(_annonce(vieille, part_retiree, bonne, classees,
                                 par if inutile else None))
    return Echange(tuple(liste), qui, tuple(annonces))


def _court(paire: str) -> str:
    return paire.removesuffix("_otc")


def _pct(part: float) -> str:
    return f"{100 * part:.0f} %"


def _annonce(vieille: str, part_retiree: float | None,
             bonne: tuple[str, float], classees: Sequence[tuple[str, float]],
             inutile: str | None) -> str:
    nom, part = _court(bonne[0]), bonne[1]
    suite = [f"{_court(p)} {_pct(x)}" for p, x in classees
             if p not in (bonne[0], inutile)][:3]
    texte = f"🔁 <b>{nom} remplace {_court(vieille)}</b>\n"
    if inutile:
        texte += (f"{_court(inutile)} ne servait à rien non plus : la "
                  "stratégie ne peut pas lire ses bougies.\n")
    texte += (f"Sur {JOURS_DE_CLASSEMENT} jours, {nom} a payé 92 % pendant "
              f"{_pct(part)} du temps")
    if part_retiree is not None:
        texte += f", {_court(vieille)} pendant {_pct(part_retiree)}"
    texte += (". C'est la meilleure des paires de devises que je ne suivais "
              "pas")
    if suite:
        texte += f" (ensuite {', '.join(suite)})"
    return texte + (".\nIl lui faut 5 heures de bougies avant son premier "
                    "signal.")


def _choisir(paires: tuple[str, ...], ouvrir: Callable[[], object]) -> Echange:
    conn = ouvrir()
    try:
        return remplacer(paires, conn, int(time.time()))
    finally:
        conn.close()


def _en_deux_essais(paires: tuple[str, ...], ouvrir: Callable[[], object]
                    ) -> Echange:
    try:
        return _choisir(paires, ouvrir)
    except Exception:                                    # noqa: BLE001
        log.warning("Paire à remplacer : base muette, nouvel essai.",
                    exc_info=True)
        time.sleep(PAUSE_SEC)
        return _choisir(paires, ouvrir)


async def au_demarrage(paires: Sequence[str], ouvrir: Callable[[], object]
                       ) -> Echange:
    """`remplacer`, sans jamais empêcher la collecte de démarrer : si la base
    ne répond pas, la paire inutile sort quand même et sa place reste vide
    jusqu'au prochain démarrage."""
    paires = tuple(paires)
    retirees = [p for p in paires if p in A_REMPLACER]
    if not retirees:
        return Echange(paires)
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_en_deux_essais, paires, ouvrir), DELAI_SEC)
    except Exception:                                    # noqa: BLE001
        log.exception("Paire à remplacer : aucun choix possible, elle sort "
                      "sans remplaçante.")
    return Echange(
        tuple(p for p in paires if p not in retirees), annonces=(
            f"🔁 <b>{', '.join(map(_court, retirees))} n'est plus suivie.</b> "
            "La base n'a pas répondu à temps pour choisir sa remplaçante : "
            "nouvel essai au prochain démarrage.",))
