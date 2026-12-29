"""
`/exporter` : tout l'historique, en fichiers assez petits pour Telegram.

Demandé le 29/12 : « Pourquoi tu n'utilises pas toute ta puissance de calcul
pour rendre le bot rentable ». Le serveur n'a qu'un dixième de processeur ; la
recherche se fait ailleurs (`outils/recherche.py`), sur ces fichiers.

    bougies_1_sur_2.csv…   les bougies M1 et les payouts de chaque paire
    ordres.csv             chaque ordre du bot, son issue et son contexte

En lecture seule, chaque jour lu sur la base qui en a le plus de bougies
(`indices.Lecture`). Une ligne par paire : `genre;paire;n;decimales;donnees`,
où `donnees` est en base64 des colonnes d'entiers compressées (`coder`).
"""

from __future__ import annotations

import base64
import json
import time
import zlib
from array import array
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from maxprofit.live.indices import Lecture

#: 2026-09-01 : avant la première bougie collectée.
DEBUT = 1_788_220_800
#: Au-delà, un nouveau fichier : les téléphones et Telegram suivent.
OCTETS_PAR_FICHIER = 8_000_000
DECIMALES_MAX = 8
ENTETE = "genre;paire;n;decimales;donnees\n"
RESPIRATION_SEC = 0.02
SQL_ORDRES = (
    "SELECT campagne, pair, sens, mise, signal_ts_ms, clic_ts_ms, "
    "prix_attendu, prix_entree, prix_sortie, payout_flux_pct, "
    "payout_broker_pct, expiration_sec, accepte, resultat, profit, brut "
    "FROM executions ORDER BY clic_ts_ms")
COLONNES_ORDRES = (
    "campagne", "paire", "sens", "mise", "signal_ts_ms", "clic_ts_ms",
    "prix_attendu", "prix_entree", "prix_sortie", "payout_flux",
    "payout_broker", "expiration_sec", "accepte", "resultat", "profit",
    "contexte")

_ETAT: dict[str, Any] = {}


# --- le format --------------------------------------------------------------

def coder(colonnes: Sequence[Iterable[int]]) -> str:
    """Des colonnes d'entiers relatifs, compressées : les petits nombres sont
    rangés octet de poids par octet de poids, presque tous nuls au-delà du
    premier."""
    morceaux = []
    for colonne in colonnes:
        a = array("I", [2 * x if x >= 0 else -2 * x - 1 for x in colonne])
        if a.itemsize != 4:                      # pragma: no cover
            raise RuntimeError("entiers de 4 octets attendus")
        octets = a.tobytes()
        morceaux += [octets[k::4] for k in range(4)]
    return base64.b64encode(zlib.compress(b"".join(morceaux), 9)).decode()


def decoder(donnees: str, n: int) -> list[list[int]]:
    """L'inverse de `coder` : les colonnes, de `n` entiers chacune."""
    octets = zlib.decompress(base64.b64decode(donnees))
    colonnes = []
    for debut in range(0, len(octets), 4 * n) if n else ():
        melange = bytearray(4 * n)
        for k in range(4):
            melange[k::4] = octets[debut + k * n:debut + (k + 1) * n]
        a = array("I")
        a.frombytes(bytes(melange))
        colonnes.append([x >> 1 if x % 2 == 0 else -((x + 1) >> 1)
                         for x in a])
    return colonnes


def decimales(prix: Iterable[float]) -> int:
    """Le nombre de décimales du cours de la paire."""
    d = 0
    for p in prix:
        while d < DECIMALES_MAX and round(p, d) != p:
            d += 1
    return d


def ligne_des_bougies(paire: str, bougies: Sequence[Sequence]) -> str:
    """`bougies` : les colonnes ts_sec, open, high, low, close, ticks."""
    d = decimales(p for colonne in bougies[1:5] for p in colonne)
    f = 10 ** d
    colonnes: list[array] = [array("i") for _ in range(6)]
    minute = precedent = 0
    for ts, o, h, l, c, ticks in zip(*bougies):
        o, h, l, c = round(o * f), round(h * f), round(l * f), round(c * f)
        for colonne, valeur in zip(colonnes, (
                ts // 60 - minute, o - precedent, c - o, h - max(o, c),
                min(o, c) - l, ticks)):
            colonne.append(valeur)
        minute, precedent = ts // 60, c
    return f"bougies;{paire};{len(bougies[0])};{d};{coder(colonnes)}\n"


def ligne_des_payouts(paire: str, payouts: Iterable[tuple]) -> str:
    """Seulement quand il change."""
    instants, taux = array("i"), array("i")
    vu = avant = None
    for ts, pct in sorted(payouts):
        if pct != vu:
            instants.append(int(ts) - (avant or 0))
            taux.append(round(pct))
            vu, avant = pct, int(ts)
    return (f"payouts;{paire};{len(taux)};0;{coder((instants, taux))}\n")


def lire(contenu: str) -> dict[str, dict[str, Any]]:
    """Un fichier de bougies relu : par paire, `bougies` en colonnes (minute,
    open, high, low, close, ticks) et `payouts` (ts_sec, pct)."""
    paires: dict[str, dict[str, Any]] = {}
    for ligne in contenu.splitlines()[1:]:
        genre, paire, n, d, donnees = ligne.split(";")
        colonnes = decoder(donnees, int(n))
        x = paires.setdefault(paire, {"bougies": ([], [], [], [], [], []),
                                      "payouts": []})
        if genre == "payouts":
            ts = 0
            for ecart, pct in zip(*colonnes) if colonnes else ():
                ts += ecart
                x["payouts"].append((ts, pct))
            continue
        f, minute, cloture, sortie = 10 ** int(d), 0, 0, x["bougies"]
        for ecart, saut, corps, haut, bas, ticks in zip(*colonnes):
            minute += ecart
            o = cloture + saut
            cloture = o + corps
            for colonne, valeur in zip(sortie, (
                    minute, o / f, (max(o, cloture) + haut) / f,
                    (min(o, cloture) - bas) / f, cloture / f, ticks)):
                colonne.append(valeur)
    return paires


# --- la lecture ---------------------------------------------------------------

def _bougies_de(lecture: Lecture, paire: str,
                respirer: Callable[[], None]) -> tuple[list[array], list]:
    # En colonnes : des tuples Python prendraient dix fois plus de mémoire.
    bougies = [array(genre) for genre in "iddddi"]
    payouts = lecture.payout_d_avant(paire)
    for jour in range(lecture.debut // 86400, lecture.fin // 86400):
        for ts, o, h, l, c, ticks in lecture.du_jour("candles", paire, jour):
            try:
                o, h, l, c = float(o), float(h), float(l), float(c)
            except (TypeError, ValueError):
                continue
            if 0 < l <= min(o, c) and max(o, c) <= h:
                for colonne, valeur in zip(bougies, (
                        int(ts), o, h, l, c, int(ticks or 0))):
                    colonne.append(valeur)
        payouts += [(int(ts), float(pct)) for ts, pct in lecture.du_jour(
            "payouts", paire, jour) if pct is not None]
        respirer()
    return bougies, payouts


def ordres(lecture: Lecture) -> tuple[int, str]:
    """(nombre, CSV) de tous les ordres du bot, chacun une fois."""
    vus: dict[tuple, tuple] = {}
    for nom in lecture.bases:
        for ligne in lecture._demander(nom, SQL_ORDRES):
            cle = (str(ligne[1]), int(ligne[5]))
            # Une copie d'avant le dénouement n'a pas encore d'issue.
            if cle not in vus or vus[cle][13] is None:
                vus[cle] = tuple(ligne)
    lignes = [";".join(COLONNES_ORDRES)]
    for _, ligne in sorted(vus.items(), key=lambda kv: kv[0][1]):
        try:
            contexte = json.loads(ligne[-1] or "{}").get("contexte") or {}
        except (ValueError, AttributeError):
            contexte = {}
        lignes.append(";".join(
            "" if x is None else str(x) for x in (
                *ligne[:-1], json.dumps(contexte, ensure_ascii=False,
                                        separators=(",", ":")))))
    return len(vus), "\n".join(lignes) + "\n"


def avancement() -> str | None:
    etat = dict(_ETAT)
    if not etat:
        return None
    return (f"{etat['faites']}/{etat['total']} paires ; "
            f"{(time.monotonic() - etat['debut']) / 60:.0f} min")


def exporter(bases: Mapping[str, Any], *,
             illisibles: Mapping[str, str] | None = None,
             maintenant: float | None = None,
             respirer: Callable[[], None] | None = None
             ) -> tuple[str, list[tuple[bytes, str, str]]]:
    """(rapport, fichiers) ; `bases` déjà en lecture seule, par nom."""
    pause = respirer or (lambda: time.sleep(RESPIRATION_SEC))
    # Le jour en cours compris : c'est lui qu'on joue.
    fin = (int(time.time() if maintenant is None else maintenant)
           // 86400 + 1) * 86400
    _ETAT.clear()
    _ETAT.update(debut=time.monotonic(), faites=0, total=0)
    try:
        lecture = Lecture(bases, DEBUT, fin)
        paires = lecture.paires
        _ETAT["total"] = len(paires)
        fichiers: list[bytes] = []
        lignes, taille, total = [ENTETE.encode()], 0, 0
        premier = dernier = None
        for paire in paires:
            bougies, payouts = _bougies_de(lecture, paire, pause)
            _ETAT["faites"] += 1
            instants = bougies[0]
            if not instants:
                continue
            total += len(instants)
            premier = min(premier or instants[0], instants[0])
            dernier = max(dernier or 0, instants[-1])
            texte = (ligne_des_bougies(paire, bougies)
                     + ligne_des_payouts(paire, payouts)).encode()
            if taille and taille + len(texte) > OCTETS_PAR_FICHIER:
                fichiers.append(b"".join(lignes))
                lignes, taille = [ENTETE.encode()], 0
            lignes.append(texte)
            taille += len(texte)
        if taille:
            fichiers.append(b"".join(lignes))
        nombre, journal = ordres(lecture)
        return (_rapport(lecture, illisibles, len(paires), total, nombre,
                         premier, dernier, len(fichiers)),
                [(f, f"bougies_{k}_sur_{len(fichiers)}.csv", "")
                 for k, f in enumerate(fichiers, 1)]
                + [(journal.encode(), "ordres.csv", "")])
    finally:
        _ETAT.clear()


def _rapport(lecture: Lecture, illisibles, paires: int, bougies: int,
             nombre: int, premier, dernier, fichiers: int) -> str:
    if not bougies:
        return "📦 Export : aucune bougie lisible."
    jour = lambda ts: time.strftime("%d/%m %H:%M", time.gmtime(ts))
    manquent = {**(illisibles or {}), **lecture.perdues}
    compte = f"{bougies:,}".replace(",", " ")
    return (f"📦 <b>Export prêt</b> : {compte} bougies M1 de {paires} paires, "
            f"du {jour(premier)} au {jour(dernier)} UTC, et {nombre} ordres.\n"
            f"Les {fichiers + 1} fichiers arrivent : envoyez-les tous à Claude."
            + ("" if not manquent else "\n⚠ Bases non lues : " + ", ".join(
                f"{nom} ({raison})" for nom, raison in manquent.items())))
