"""
Une paire qui ne sert à rien laisse sa place à une devise plus souvent à 92 %.

Demandé le 27/12 : « btcUSD_otc ne sert à rien il faut le changer par une autre
paire plus souvent à 92 % », puis, pour ETHUSD_otc et XAUUSD_otc : « on va les
remplacer, puis donne-moi les trois pour les ajouter sur Render ». Sur une
crypto, le broker refuse l'échéance de 15 minutes, et la tolérance de la
stratégie vaut 36 fois une bougie : aucun des 1 000 signaux rejoués du 20 au
27/12 ne vient de ces trois-là.

La liste suivie est `PAIRES_FIXES`, réglée à la main sur Render : le code ne
peut pas la réécrire. L'échange se fait donc au démarrage, à la même place dans
la liste et sans un abonnement de plus (le broker a bloqué l'adresse à 32
paires, 29 tiennent). La remplaçante est la paire de devises non suivie qui a
passé le plus de TEMPS au payout maximum sur sept jours.

Le choix est gardé en base : refait à chaque déploiement, il suivrait les
payouts de la semaine et les bougies se fragmenteraient (voir
`collect.classement`). Il n'est refait que si les bougies de la remplaçante
montrent que la course l'écarte aussi. À chaque nouveau choix, le bot envoie la
liste entière, à coller dans `PAIRES_FIXES` : les paires retirées n'y sont
plus, et l'échange n'a plus rien à faire.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from itertools import islice
from types import SimpleNamespace

from maxprofit.collect.classement import JOURS_DE_CLASSEMENT, parts_du_temps
from maxprofit.live.diagnostic_paires import hors_echelle
from maxprofit.live.plan_demo import paires_exclues
from maxprofit.store import reglages

log = logging.getLogger("hosting.remplacement")

A_REMPLACER: tuple[str, ...] = ("BTCUSD_otc", "ETHUSD_otc", "XAUUSD_otc")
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
    """La liste à suivre, {remplaçante : paire retirée}, ce qu'il y a à
    annoncer (rien quand le choix d'avant tient toujours), et de quoi mettre
    Render à jour (rien sans échange, ni tant qu'une place reste vide)."""

    paires: tuple[str, ...]
    remplacantes: dict[str, str] = field(default_factory=dict)
    annonces: tuple[str, ...] = ()
    a_coller: str = ""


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
    liste, qui = list(paires), {}
    a_choisir, inutiles, orphelines = [], [], []
    choix = reglages.lire(conn, CLE) or {}
    for vieille in [p for p in paires if p in A_REMPLACER]:
        par = (choix.get(vieille) or {}).get("par")
        if par in paires:
            # Ajoutée à la main sans enlever la vieille : sa place est prise,
            # en choisir une autre ferait un abonnement de plus.
            liste.remove(vieille)
        elif par is None or ne_sert_a_rien(conn, par):
            a_choisir.append(vieille)
            inutiles += [par] if par else []
        else:
            liste[liste.index(vieille)], qui[par] = par, vieille
    if not a_choisir:
        return Echange(tuple(liste), qui, a_coller=a_coller(liste, qui))

    depuis = maintenant - JOURS_DE_CLASSEMENT * 86400
    # Une seule lecture du classement : une semaine de payouts, toutes paires.
    classees = (c for c in candidates(conn, liste, depuis)
                if not ne_sert_a_rien(conn, c[0]))
    parts = {p: part for p, part, *_ in parts_du_temps(
        conn, [*a_choisir, *qui, *qui.values()], depuis)}
    for vieille in a_choisir:
        par, part = next(classees, (None, None))
        if par is None:
            liste.remove(vieille)
            orphelines.append(vieille)
            continue
        liste[liste.index(vieille)], qui[par] = par, vieille
        parts[par] = part
        choix[vieille] = {"par": par, "part": part, "le": maintenant,
                          "part_retiree": parts[vieille]}
    annonce = _annonce(qui, parts, orphelines, inutiles, islice(classees, 3))
    pour_render = "" if orphelines else a_coller(liste, qui)
    # En dernier : une lecture qui échoue avant refait tout, annonce comprise.
    if len(orphelines) < len(a_choisir):
        reglages.ecrire(conn, CLE, choix)
    return Echange(tuple(liste), qui, (
        f"{annonce}\n\n{pour_render}".strip(),), pour_render)


def _court(paire: str) -> str:
    return paire.removesuffix("_otc")


def _pct(part: float | None) -> str:
    return "—" if part is None else f"{100 * part:.0f} %"


def _annonce(qui: dict[str, str], parts: dict[str, float | None],
             orphelines: Sequence[str], inutiles: Sequence[str],
             suite: Iterable[tuple[str, float]]) -> str:
    """Toutes les remplaçantes en service, pas seulement la dernière choisie :
    c'est ce message que l'on recopie sur Render."""
    lignes = []
    if qui:
        s = "s" if len(qui) > 1 else ""
        lignes += [
            f"🔁 <b>{len(qui)} paire{s} remplacée{s}</b> (temps passé à 92 % "
            f"sur {JOURS_DE_CLASSEMENT} jours)",
            *(f"• {_court(vieille)} ({_pct(parts[vieille])}) → "
              f"<b>{_court(par)}</b> ({_pct(parts[par])})"
              for vieille, par in sorted((v, p) for p, v in qui.items()))]
        if inutiles:
            lignes.append(
                f"{', '.join(map(_court, inutiles))} ne servait à rien non "
                "plus : la stratégie ne peut pas lire ses bougies.")
        ensuite = ", ".join(f"{_court(p)} {_pct(x)}" for p, x in suite)
        if ensuite:
            lignes.append(f"Ensuite au classement : {ensuite}.")
        lignes.append("C'est déjà en service ; il faut 5 heures de bougies "
                      "avant un premier signal.")
    if orphelines:
        lignes.append(_sans_remplacante(
            orphelines, "Pas encore assez de relevés de payout pour choisir"))
    return "\n".join(lignes)


def _sans_remplacante(vieilles: Sequence[str], pourquoi: str) -> str:
    return (f"⚠ <b>{', '.join(map(_court, vieilles))} : plus suivie"
            f"{'s' if len(vieilles) > 1 else ''}, sans remplaçante.</b> "
            f"{pourquoi} : nouvel essai au prochain démarrage.")


def a_coller(liste: Sequence[str], qui: dict[str, str]) -> str:
    """La valeur ENTIÈRE de `PAIRES_FIXES` : des noms ajoutés au bout de
    l'ancienne feraient 32 abonnements, le nombre que le broker a bloqué."""
    if not qui:
        return ""
    return (f"Pour Render : remplacez toute la valeur de PAIRES_FIXES par ces "
            f"{len(liste)} paires (touchez pour copier).\n"
            f"<code>{','.join(liste)}</code>")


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
    ne répond pas, les paires inutiles sortent quand même et leur place reste
    vide jusqu'au prochain démarrage."""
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
            _sans_remplacante(retirees, "La base n'a pas répondu à temps pour "
                                        "choisir"),))
