"""
/verifier : rejouer, sur nos ticks réels, une liste de trades OTC — ceux d'un
trader vu en vidéo, d'un canal de signaux, ou les siens. LECTURE SEULE.

Chaque ligne donne une paire, un sens, une date et une heure d'ouverture, une
échéance ; en option, le prix d'entrée lu à l'écran et le résultat annoncé
(gagné, perdu). L'entrée retenue est le dernier tick connu à l'heure
d'ouverture, la sortie le dernier tick connu à l'échéance ; les deux doivent
dater de moins de 10 s. Une égalité est comptée à part, et comme une perte
dans le taux (prudence) ; le taux hors égalités est donné aussi.

L'heure lue sur un écran dépend du fuseau de cet écran. Il se donne par une
ligne « fuseau UTC+3 » (ou un nom IANA comme Europe/Paris) ; sinon il est
retrouvé à partir des prix d'entrée donnés (au moins 3) : c'est le décalage,
par demi-heure de −12 h à +14 h, où nos ticks collent le mieux à ces prix.
Sans l'un ni l'autre, c'est le fuseau d'affichage du projet, et le rapport le
dit en premier.

Une ligne « date inconnue » fait chercher le JOUR : celui, depuis le 06/10,
où nos ticks collent le mieux aux prix d'entrée donnés (au moins 3, à 1,5
pip près en médiane), avec le fuseau s'il n'est pas donné. Pour chaque
trade, le rapport dit aussi quelles règles de /imitation se déclenchaient à
la dernière bougie close avant l'entrée, et si elles jouaient dans son sens.

Les ticks se lisent sur la base active, puis sur l'archive pour un jour que
l'active n'a plus.

Rien n'est écrit en base, aucun ordre ; la course et la collecte ne sont pas
touchées.
"""

from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from statistics import median
from zoneinfo import ZoneInfo

from maxprofit.core import timebase
from maxprofit.live import engulfing as en
from maxprofit.live import imitation as im
from maxprofit.live import niveaux as nv
from maxprofit.live.selection3 import PAYOUT_AVANT

CALL, PUT = 1, -1
FRAICHEUR_MS = 10_000
DUREE_MIN_SEC = 5
DUREE_MAX_SEC = 4 * 3600
MAX_TRADES = 500
MAX_DETAIL = 25
POINT_MORT = en.POINT_MORT
PAYOUT = 0.92
#: Décalages essayés pour retrouver le fuseau : −12 h à +14 h, par demi-heure.
DECALAGES = tuple(h / 2 for h in range(-24, 29))
#: Écart médian maximal, en pips, pour accepter un fuseau retrouvé.
ECART_MAX_PIPS = 3.0
#: « date inconnue » : le jour se cherche depuis le début des ticks étudiés,
#: et n'est accepté qu'à 1,5 pip près en médiane (des milliers de couples
#: jour × fuseau sont essayés : il faut être plus exigeant).
DATE_INCONNUE = frozenset({"inconnue", "inconnu", "?", "cherche",
                           "chercher"})
DEBUT_RECHERCHE = en.DEBUT
ECART_MAX_JOUR_PIPS = 1.5

SENS = {
    "call": CALL, "haut": CALL, "hausse": CALL, "achat": CALL, "buy": CALL,
    "up": CALL, "acheter": CALL, "⬆": CALL, "↑": CALL,
    "put": PUT, "bas": PUT, "baisse": PUT, "vente": PUT, "sell": PUT,
    "down": PUT, "vendre": PUT, "⬇": PUT, "↓": PUT,
}
ANNONCES = {
    "gagné": 1, "gagne": 1, "gagnant": 1, "win": 1, "won": 1, "w": 1,
    "✅": 1, "itm": 1,
    "perdu": -1, "perdant": -1, "loss": -1, "lost": -1, "l": -1, "❌": -1,
    "otm": -1,
    "nul": 0, "égalité": 0, "egalite": 0, "draw": 0, "remboursé": 0,
}
GAGNE, PERDU, EGALITE = "gagné", "perdu", "égalité"

_DATE_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_DATE_FR = re.compile(r"^(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2,4}))?$")
_HEURE = re.compile(r"^(\d{1,2})[:h](\d{2})(?::(\d{2}))?$")
_DUREE = re.compile(r"^(\d+)(s|sec|secs|seconde|secondes|m|mn|min|mins|"
                    r"minute|minutes)?$")
_DUREE_M = re.compile(r"^m(\d+)$")
_PRIX = re.compile(r"^\d+[.,]\d+$")
_FUSEAU = re.compile(r"^(?:utc|gmt)?\s*([+\-−])\s*(\d{1,2})(?::?(\d{2}))?$")


@dataclass
class Trade:
    ligne: int
    texte: str
    paire: str
    sens: int
    local: datetime            # naïf : l'heure lue sur l'écran
    secondes: bool             # l'heure avait-elle ses secondes ?
    duree_sec: int
    prix: float | None = None
    annonce: int | None = None
    utc_ms: int | None = None
    entree: tuple[int, float] | None = None
    sortie: tuple[int, float] | None = None
    issue: int | None = None   # 1 gagné, −1 perdu, 0 égalité
    statut: str = ""
    payout: float | None = None
    regles: list | None = None  # les cases de /imitation à l'entrée
    bougies: bool | None = None  # les 120 bougies d'avant se suivaient-elles ?

    @property
    def pip(self) -> float:
        return 0.01 if "JPY" in self.paire else 0.0001


# --------------------------------------------------------------------------- #
# La lecture du message
# --------------------------------------------------------------------------- #

def lire_fuseau(texte: str) -> tuple[tzinfo, str]:
    """« UTC+3 », « +5:30 », « -5 », « GMT-4 » ou un nom IANA. Lève
    ValueError si illisible."""
    brut = texte.strip()
    m = _FUSEAU.match(brut.lower().replace(" ", ""))
    if m:
        signe = -1 if m.group(1) in "-−" else 1
        heures, minutes = int(m.group(2)), int(m.group(3) or 0)
        if heures > 14 or minutes not in (0, 30, 45):
            raise ValueError(f"décalage impossible : {brut}")
        delta = signe * timedelta(hours=heures, minutes=minutes)
        return timezone(delta), "UTC" + _decalage_texte(delta)
    try:
        return ZoneInfo(brut), brut
    except Exception:                                    # noqa: BLE001
        raise ValueError(f"fuseau illisible : {brut}") from None


def _decalage_texte(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    signe = "+" if minutes >= 0 else "−"
    h, m = divmod(abs(minutes), 60)
    return f"{signe}{h}" + (f":{m:02d}" if m else "")


def _jetons(ligne: str) -> list[str]:
    if any(s in ligne for s in ";|\t"):
        morceaux = re.split(r"[;|\t]", ligne)
    else:
        morceaux = ligne.split()
    sortie = []
    for m in morceaux:
        m = m.strip()
        if not m:
            continue
        if "T" in m and _DATE_ISO.match(m.split("T")[0]):
            sortie.extend(m.split("T", 1))
        elif "," in m and not _PRIX.match(m):
            sortie.extend(x for x in m.split(",") if x)
        else:
            sortie.extend(m.split())
    return sortie


def _date(jeton: str, maintenant: datetime) -> datetime | None:
    m = _DATE_ISO.match(jeton)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _DATE_FR.match(jeton)
    if m:
        jour, mois = int(m.group(1)), int(m.group(2))
        if m.group(3):
            annee = int(m.group(3))
            annee += 2000 if annee < 100 else 0
            return datetime(annee, mois, jour)
        d = datetime(maintenant.year, mois, jour)
        return d if d <= maintenant + timedelta(days=1) else \
            datetime(maintenant.year - 1, mois, jour)
    return None


def _paire(jeton: str) -> str | None:
    lettres = re.sub(r"[^A-Za-z]", "", jeton).upper()
    if lettres.endswith("OTC"):
        lettres = lettres[:-3]
    if len(lettres) == 6 and lettres.isalpha():
        return f"{lettres}_otc"
    return None


def lire_trade(numero: int, ligne: str, maintenant: datetime,
               date_defaut: datetime | None) -> tuple[Trade | None, str]:
    """(trade, "") ou (None, ce qui manque)."""
    paire = sens = jour = None
    heures: list[tuple[int, int, int | None]] = []
    duree = prix = annonce = None
    for jeton in _jetons(ligne):
        bas = jeton.lower().strip(".:")
        if bas in SENS and sens is None:
            sens = SENS[bas]
            continue
        if bas in ANNONCES and annonce is None:
            annonce = ANNONCES[bas]
            continue
        if bas == "otc":
            continue
        d = _date(jeton, maintenant)
        if d is not None and jour is None:
            jour = d
            continue
        m = _HEURE.match(jeton)
        if m:
            heures.append((int(m.group(1)), int(m.group(2)),
                           int(m.group(3)) if m.group(3) else None))
            continue
        m = _DUREE.match(bas) or _DUREE_M.match(bas)
        if m and duree is None:
            n = int(m.group(1))
            unite = m.group(2) if m.re is _DUREE else "m"
            duree = n if unite and unite.startswith("s") else 60 * n
            continue
        if _PRIX.match(jeton) and prix is None:
            prix = float(jeton.replace(",", "."))
            continue
        p = _paire(jeton)
        if p is not None and paire is None:
            paire = p
    jour = jour or date_defaut
    if duree is None and len(heures) >= 2 and None not in (
            heures[0][2], heures[1][2]):
        a = heures[0][0] * 3600 + heures[0][1] * 60 + heures[0][2]
        b = heures[1][0] * 3600 + heures[1][1] * 60 + heures[1][2]
        duree = (b - a) % 86400            # ouverture → clôture
    manque = [quoi for quoi, v in (("la paire", paire), ("le sens", sens),
                                   ("la date", jour),
                                   ("l'heure", heures or None),
                                   ("l'échéance", duree)) if v is None]
    if manque:
        return None, "manque " + ", ".join(manque)
    if not DUREE_MIN_SEC <= duree <= DUREE_MAX_SEC:
        return None, f"échéance hors limites ({duree} s)"
    h, mi, s = heures[0]
    if h > 23 or mi > 59 or (s or 0) > 59:
        return None, "heure impossible"
    local = jour.replace(hour=h, minute=mi, second=s or 0)
    return Trade(numero, ligne.strip(), paire, sens, local, s is not None,
                 duree, prix, annonce), ""


def lire(texte: str, maintenant: datetime):
    """(trades, erreurs [(ligne, texte, raison)], fuseau donné ou None)."""
    trades: list[Trade] = []
    erreurs: list[tuple[int, str, str]] = []
    fuseau = None
    date_defaut = None
    for numero, ligne in enumerate(texte.splitlines(), start=1):
        brut = ligne.strip()
        if numero == 1 and brut.lower().startswith("/verifier"):
            brut = brut.split(None, 1)[1] if " " in brut else ""
        if not brut:
            continue
        bas = brut.lower()
        if bas.startswith("fuseau") or _FUSEAU.match(bas.replace(" ", "")):
            valeur = brut[6:] if bas.startswith("fuseau") else brut
            try:
                fuseau = lire_fuseau(valeur.strip(" :="))
            except ValueError as erreur:
                erreurs.append((numero, brut, str(erreur)))
            continue
        if bas.startswith("date"):
            if brut[4:].strip(" :=").lower() in DATE_INCONNUE:
                date_defaut = maintenant.replace(hour=0, minute=0, second=0,
                                                 microsecond=0)
                continue
            d = _date(brut[4:].strip(" :="), maintenant)
            if d is None:
                erreurs.append((numero, brut, "date illisible"))
            else:
                date_defaut = d
            continue
        if len(trades) >= MAX_TRADES:
            erreurs.append((numero, brut, f"au-delà de {MAX_TRADES} trades"))
            continue
        trade, raison = lire_trade(numero, brut, maintenant, date_defaut)
        if trade is None:
            erreurs.append((numero, brut, raison))
        else:
            trades.append(trade)
    return trades, erreurs, fuseau


# --------------------------------------------------------------------------- #
# Les ticks
# --------------------------------------------------------------------------- #

class Marche:
    """Les ticks et les payouts lus à la demande sur une base en lecture
    seule. Une seule paire à la fois, et les jours passés s'oublient : les
    trades se lisent paire par paire, dans l'ordre du temps, pour que la
    mémoire ne dépende pas du nombre de jours couverts."""

    def __init__(self, conn, secours=None) -> None:
        self.conn = conn
        self.secours = secours
        self._ticks: dict[str, en.Ticks] = {}
        self.jours_lus: list[tuple[str, int]] = []

        def base_de(table, nom, jour):
            return self.conn
        base_de.autre = lambda table, nom, jour: self.secours
        self._base_de = base_de

    def ticks(self, paire: str) -> en.Ticks:
        if paire not in self._ticks:
            self._ticks.clear()
            def charger(jour: int, paire=paire):
                self.jours_lus.append((paire, jour))
                return en.chemins_du_jour(self._base_de, paire, jour,
                                          2 ** 40)
            self._ticks[paire] = en.Ticks(charger)
        return self._ticks[paire]

    def oublier_avant(self, paire: str, t_sec: int) -> None:
        self.ticks(paire).oublier_avant(t_sec)

    def prix_a(self, paire: str, t_ms: int) -> tuple[int, float] | None:
        """Le dernier tick connu à t, s'il date de moins de 10 s."""
        connu = self.ticks(paire).prix_a(t_ms)
        if connu is None or t_ms - connu[0] > FRAICHEUR_MS:
            return None
        return connu

    def payout(self, paire: str, t_sec: float) -> float | None:
        for conn in (self.conn, self.secours):
            if conn is None:
                continue
            ligne = conn.execute(PAYOUT_AVANT, (paire, int(t_sec) + 1)
                                 ).fetchone()
            if ligne and ligne[1] is not None:
                return float(ligne[1])
        return None


def _utc_ms(local: datetime, fuseau: tzinfo) -> int:
    return int(local.replace(tzinfo=fuseau).astimezone(timezone.utc)
               .timestamp() * 1000)


def retrouver_fuseau(trades: list[Trade], marche: Marche
                     ) -> tuple[float, float, int] | None:
    """(décalage en heures, écart médian en pips, trades comparés) du
    décalage où nos ticks collent le mieux aux prix d'entrée donnés ; None
    s'il y a moins de 3 prix comparables."""
    avec_prix = sorted((t for t in trades if t.prix is not None),
                       key=lambda t: (t.paire, t.local))
    if len(avec_prix) < 3:
        return None
    fuseaux = [(d, timezone(timedelta(hours=d))) for d in DECALAGES]
    ecarts: dict[float, list[float]] = {d: [] for d in DECALAGES}
    for t in avec_prix:
        plus_tot = _utc_ms(t.local, fuseaux[-1][1]) // 1000
        marche.oublier_avant(t.paire, plus_tot - 86400)
        for decalage, fuseau in fuseaux:
            connu = marche.prix_a(t.paire, _utc_ms(t.local, fuseau))
            if connu is not None:
                ecarts[decalage].append(abs(t.prix - connu[1]) / t.pip)
    meilleur = None
    for decalage in DECALAGES:
        if len(ecarts[decalage]) >= 3:
            score = median(ecarts[decalage])
            if meilleur is None or score < meilleur[1]:
                meilleur = (decalage, score, len(ecarts[decalage]))
    return meilleur


def cherche_le_jour(texte: str) -> bool:
    """Le message demande-t-il de chercher le jour (« date inconnue ») ?"""
    for ligne in texte.splitlines():
        bas = ligne.strip().lower()
        if bas.startswith("date") and bas[4:].strip(" :=") in DATE_INCONNUE:
            return True
    return False


def retrouver_le_jour(trades: list[Trade], marche: Marche,
                      fuseaux: list[tuple[float | None, tzinfo]],
                      jours: list) -> list[tuple[float, object, int, int]]:
    """Les couples (jour, fuseau) classés du meilleur au moins bon :
    (écart médian en pips, jour, rang du fuseau, prix comparés), pour ceux
    qui comparent au moins 3 prix. Chaque trade garde son heure ; seul le
    jour change."""
    avec_prix = sorted((t for t in trades if t.prix is not None),
                       key=lambda t: (t.paire, t.local.time()))
    ecarts: dict[tuple[object, int], list[float]] = {}
    for paire in sorted({t.paire for t in avec_prix}):
        de_la_paire = [t for t in avec_prix if t.paire == paire]
        for jour in jours:
            marche.oublier_avant(paire, int(datetime.combine(
                jour, datetime.min.time(), timezone.utc).timestamp())
                - 2 * 86400)
            for t in de_la_paire:
                local = datetime.combine(jour, t.local.time())
                for k, (_, fuseau) in enumerate(fuseaux):
                    connu = marche.prix_a(paire, _utc_ms(local, fuseau))
                    if connu is not None:
                        ecarts.setdefault((jour, k), []).append(
                            abs(t.prix - connu[1]) / t.pip)
    classement = [(median(v), jour, k, len(v))
                  for (jour, k), v in ecarts.items() if len(v) >= 3]
    classement.sort(key=lambda x: (x[0], -x[3]))
    return classement


def regles_du_code(t: Trade, marche: Marche
                   ) -> list[tuple[str, int, int]] | None:
    """Les cases de /imitation (règle, fenêtre, sens) déclenchées à la
    dernière bougie close avant l'entrée du trade, sur les bougies faites
    de nos ticks ; [] si aucune ne se déclenche, None si les 120 bougies
    d'avant ne se suivent pas (le code ne pouvait rien dire)."""
    if t.utc_ms is None:
        return None
    derniere = t.utc_ms // 60000 * 60 - 60
    bougies = []
    for m in range(derniere - 60 * (im.N_CONTINU + 5), derniere + 60, 60):
        d = marche.ticks(t.paire).minute(m)
        if d is not None and d[1]:
            px = d[1]
            bougies.append(en.Bougie(m, px[0], max(px), min(px), px[-1]))
    if not bougies or bougies[-1].ts_sec != derniere:
        return None
    serie = nv.SerieU(bougies)
    if not serie.continue_(len(serie) - 1, im.N_CONTINU):
        return None
    for i, declenchees in im.signaux(serie):
        if i == len(serie) - 1:
            return [(im.CASES[c][0], im.CASES[c][1], sens)
                    for c, sens in declenchees]
    return []


def _regles_texte(regles: list[tuple[str, int, int]], sens: int) -> str:
    """« rejet 15·30 ↓, combinée 15 ↓ — dans son sens » ou « aucune »."""
    if not regles:
        return "aucune règle"
    groupes: dict[tuple[str, int], list[int]] = {}
    for regle, fenetre, s in regles:
        if regle != "combinee":
            groupes.setdefault((regle, s), []).append(fenetre)
    if not groupes:
        return "aucune règle"
    morceaux = [f"{regle} {'·'.join(map(str, sorted(f)))} "
                f"{'↑' if s == CALL else '↓'}"
                for (regle, s), f in sorted(groupes.items())]
    sens_code = {s for (_, s) in groupes}
    accord = ("dans son sens" if sens_code == {sens} else
              "contre lui" if sens_code == {-sens} else "partagé")
    return ", ".join(morceaux) + f" — {accord}"


def _code_texte(t: Trade) -> str:
    """Ce que le code voyait à l'entrée, ou pourquoi il ne voyait rien."""
    if t.bougies is False:
        return "bougies incomplètes avant l'entrée"
    return "" if t.regles is None else _regles_texte(t.regles, t.sens)


def evaluer(t: Trade, marche: Marche, fuseau: tzinfo,
            maintenant_ms: int) -> None:
    t.utc_ms = _utc_ms(t.local, fuseau)
    fin_ms = t.utc_ms + 1000 * t.duree_sec
    if fin_ms > maintenant_ms - 60_000:
        t.statut = "échéance trop récente ou à venir"
        return
    t.entree = marche.prix_a(t.paire, t.utc_ms)
    if t.entree is None:
        t.statut = "pas de tick frais à l'ouverture"
        return
    t.sortie = marche.prix_a(t.paire, fin_ms)
    if t.sortie is None:
        t.statut = "pas de tick frais à l'échéance"
        return
    ecart = (t.sortie[1] - t.entree[1]) * t.sens
    t.issue = 1 if ecart > 0 else (-1 if ecart < 0 else 0)
    t.payout = marche.payout(t.paire, t.utc_ms / 1000)
    t.statut = "jugé"


# --------------------------------------------------------------------------- #
# Le bilan
# --------------------------------------------------------------------------- #

def p_unilaterale(gains: int, n: int) -> float | None:
    """P(au moins `gains` succès sur n, à 50 %) : la chance d'un tel score
    par pur hasard."""
    if n <= 0:
        return None
    return sum(math.comb(n, k) for k in range(gains, n + 1)) / 2 ** n


def bilan(trades: list[Trade]) -> dict:
    juges = [t for t in trades if t.issue is not None]
    g = sum(t.issue == 1 for t in juges)
    l_ = sum(t.issue == -1 for t in juges)
    e = sum(t.issue == 0 for t in juges)
    n = len(juges)
    bas, haut = en.wilson(g, n)
    annonces = [t for t in juges if t.annonce is not None]
    conformes = sum(t.annonce == t.issue for t in annonces)
    ecarts = [abs(t.prix - t.entree[1]) / t.pip for t in juges
              if t.prix is not None and t.entree is not None]
    return {
        "n": n, "gains": g, "pertes": l_, "egalites": e,
        "taux": g / n if n else None,
        "taux_decisifs": g / (g + l_) if g + l_ else None,
        "ic_bas": bas, "ic_haut": haut,
        "p": p_unilaterale(g, g + l_),
        "resultat_mises": g * PAYOUT - l_,
        "annonces": len(annonces), "conformes": conformes,
        "ecart_median_pips": median(ecarts) if ecarts else None,
        "a_la_minute": sum(not t.secondes for t in juges),
    }


def verdict(b: dict) -> str:
    n, taux = b["n"], b["taux"]
    if n == 0:
        return "aucun trade n'a pu être jugé."
    if n < 30:
        return (f"trop peu de trades pour conclure : sur {n}, le hasard seul "
                "fait facilement 60 % ou 40 %. Il en faut au moins 100, idéalement "
                "300, pour départager 52 % de 50 %.")
    if b["ic_bas"] is not None and b["ic_bas"] > POINT_MORT:
        return ("au-dessus du point mort de 52,08 %, nettement : même le bas "
                "de l'intervalle le dépasse. À confirmer sur ses trades "
                "FUTURS, notés avant l'issue.")
    if taux > POINT_MORT:
        return (f"au-dessus du point mort de 52,08 %, mais l'écart reste dans "
                f"ce que le hasard produit (p = {_p(b['p'])}). Il faut plus de "
                "trades, de préférence notés avant l'issue.")
    return ("pas au-dessus du point mort de 52,08 % : à ce taux, la mise "
            "fixe perd de l'argent.")


def _pct(x) -> str:
    return "—" if x is None else f"{100 * x:.1f}".replace(".", ",")


def _p(p) -> str:
    if p is None:
        return "—"
    return f"{p:.3f}".replace(".", ",") if p >= 0.001 else "< 0,001"


def _prix(x: float, pip: float) -> str:
    return f"{x:.{3 if pip >= 0.01 else 5}f}".replace(".", ",")


# --------------------------------------------------------------------------- #
# La commande
# --------------------------------------------------------------------------- #

AIDE = (
    "🔎 <b>/verifier</b> : collez sous la commande des trades OTC, un par "
    "ligne, et je les rejoue sur nos ticks réels. Exemple :\n"
    "<code>/verifier\n"
    "fuseau UTC+3\n"
    "EURUSD CALL 27/11 14:05:30 1min 1.08452 gagné\n"
    "GBPJPY PUT 27/11 14:12:05 5min</code>\n"
    "• Obligatoire : la paire, le sens (CALL/PUT, HAUT/BAS, ACHAT/VENTE), la "
    "date et l'heure d'ouverture (avec les secondes si possible), "
    "l'échéance (30s, 1min, 5min…). Deux heures (ouverture et clôture) "
    "suffisent aussi pour l'échéance.\n"
    "• En option : le prix d'entrée affiché et le résultat annoncé (gagné, "
    "perdu).\n"
    "• « fuseau » : celui de l'écran où l'heure a été lue (UTC+3, -5, "
    "Europe/Paris…). Sans lui, je le retrouve grâce aux prix d'entrée (il en "
    "faut au moins 3) ; sinon je prends l'heure d'Haïti.\n"
    "• « date inconnue » : je cherche le jour dans nos ticks depuis le "
    "06/10, grâce aux prix d'entrée (au moins 3), et je dis pour chaque "
    "trade si le code de /imitation avait un signal à ce moment.\n"
    "• Plus il y a de trades, plus le verdict est solide : 100 au moins, 300 "
    "idéalement.")


def verifier(conn, argument: str, *, maintenant: float | None = None,
             fuseau_defaut: tzinfo | None = None, secours=None
             ) -> tuple[str, list[tuple[bytes, str, str]]]:
    """(rapport, fichiers) pour les trades du message. `conn` (l'active) et
    `secours` (l'archive, lue pour un jour que l'active n'a plus) sont en
    lecture seule."""
    import time
    maintenant = time.time() if maintenant is None else maintenant
    fuseau_defaut = fuseau_defaut or timebase.fuseau_affichage()
    ici = datetime.fromtimestamp(maintenant, timezone.utc).astimezone(
        fuseau_defaut).replace(tzinfo=None)
    trades, erreurs, donne = lire(argument, ici)
    if not trades and not erreurs:
        return AIDE, []
    marche = Marche(conn, secours)
    jour_trouve = True
    if cherche_le_jour(argument):
        fuseau, origine, jour_trouve = _chercher_le_jour(
            trades, marche, donne, ici)
    elif donne is not None:
        fuseau, origine = donne[0], f"{donne[1]} (donné)"
    else:
        trouve = retrouver_fuseau(trades, marche)
        if trouve is not None and trouve[1] <= ECART_MAX_PIPS:
            delta = timedelta(hours=trouve[0])
            fuseau = timezone(delta)
            ecart = f"{trouve[1]:.1f}".replace(".", ",")
            origine = (f"UTC{_decalage_texte(delta)}, retrouvé grâce aux prix "
                       f"d'entrée (écart médian {ecart} pip sur {trouve[2]} "
                       "trades)")
        else:
            fuseau = fuseau_defaut
            nom = getattr(fuseau_defaut, "key", str(fuseau_defaut))
            origine = (f"⚠ {nom} par défaut : précisez « fuseau UTC+X » si "
                       "l'heure vient d'un autre écran")
            if trouve is not None:
                ecart = f"{trouve[1]:.1f}".replace(".", ",")
                origine += (" ; aucun décalage ne colle aux prix donnés "
                            f"(meilleur écart médian {ecart} pip)")
    for t in sorted(trades, key=lambda t: (t.paire, _utc_ms(t.local,
                                                             fuseau))):
        if not jour_trouve:
            t.statut = "jour introuvable"
            continue
        marche.oublier_avant(t.paire, _utc_ms(t.local, fuseau) // 1000
                             - 86400)
        evaluer(t, marche, fuseau, int(maintenant * 1000))
        if t.issue is not None:
            t.regles = regles_du_code(t, marche)
            t.bougies = t.regles is not None
    b = bilan(trades)
    return texte(trades, erreurs, b, origine), fichiers(trades, erreurs)


def _chercher_le_jour(trades: list[Trade], marche: Marche, donne, ici
                      ) -> tuple[tzinfo, str, bool]:
    """(fuseau, texte d'origine, trouvé) ; les trades reçoivent le jour
    retrouvé. Sans fuseau donné, chaque demi-heure de −12 h à +14 h est
    essayée avec chaque jour."""
    fuseaux = ([(None, donne[0])] if donne is not None else
               [(d, timezone(timedelta(hours=d))) for d in DECALAGES])
    premier = datetime.fromtimestamp(DEBUT_RECHERCHE, timezone.utc).date()
    jours = [premier + timedelta(days=k - 1)
             for k in range((ici.date() - premier).days + 2)]
    classement = retrouver_le_jour(trades, marche, fuseaux, jours)
    if not classement:
        return (fuseaux[0][1], "⚠ jour introuvable : il faut au moins 3 "
                "prix d'entrée comparables à nos ticks", False)
    ecart, jour, k, n = classement[0]
    autres = [c for c in classement if c[1] != jour]
    suivant = (f" ; le jour suivant le plus proche, le {autres[0][1]:%d/%m},"
               f" est à {_pips(autres[0][0])} pip" if autres else "")
    decalage, fuseau = fuseaux[k]
    nom = (donne[1] if donne is not None else
           "UTC" + _decalage_texte(timedelta(hours=decalage)))
    if ecart > ECART_MAX_JOUR_PIPS:
        return (fuseau, f"⚠ jour introuvable dans nos ticks depuis le "
                f"{premier:%d/%m} : le meilleur, le {jour:%d/%m} ({nom}), est à "
                f"{_pips(ecart)} pip en médiane sur {n} prix{suivant}. La "
                "scène est sans doute antérieure, ou ses prix ne sont pas "
                "ceux de notre flux", False)
    for t in trades:
        t.local = datetime.combine(jour, t.local.time())
    return (fuseau, f"{nom}{' (donné)' if donne is not None else ''} ; jour "
            f"retrouvé : le {jour:%d/%m/%Y}, à {_pips(ecart)} pip en médiane "
            f"sur {n} prix{suivant}", True)


def _pips(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def texte(trades: list[Trade], erreurs, b: dict, origine: str) -> str:
    morceaux = [
        f"🔎 <b>Vérification de {len(trades)} trade"
        f"{'s' if len(trades) > 1 else ''} OTC</b> sur nos ticks réels "
        "(lecture seule, aucun ordre)",
        f"Fuseau des heures : {html.escape(origine, quote=False)}.",
    ]
    if b["n"]:
        morceaux.append(
            f"<b>Jugés : {b['n']}</b> — gagnés {b['gains']}, perdus "
            f"{b['pertes']}, égalités {b['egalites']} → <b>{_pct(b['taux'])} "
            f"%</b> de réussite [{_pct(b['ic_bas'])} ; {_pct(b['ic_haut'])}] "
            f"(égalités comptées perdues ; {_pct(b['taux_decisifs'])} % hors "
            "égalités).")
        res = f"{b['resultat_mises']:+.1f}".replace(".", ",")
        morceaux.append(
            f"À mise fixe, payout 92 % : {res} mises. Le hasard seul ferait "
            f"un tel score avec une probabilité de {_p(b['p'])}.")
        morceaux.append(f"<b>Verdict</b> : {verdict(b)}")
        if b["annonces"]:
            morceaux.append(
                f"Résultat annoncé : {b['conformes']} conforme"
                f"{'s' if b['conformes'] > 1 else ''} sur {b['annonces']} "
                "aux prix réels."
                + (" ⚠ Des écarts nombreux trahissent une heure fausse, un "
                   "mauvais fuseau ou un historique arrangé."
                   if b["conformes"] < 0.9 * b["annonces"] else ""))
        if b["ecart_median_pips"] is not None:
            ecart = f"{b['ecart_median_pips']:.1f}".replace(".", ",")
            morceaux.append(f"Prix d'entrée annoncés contre nos ticks : "
                            f"écart médian {ecart} pip.")
        if b["a_la_minute"]:
            morceaux.append(
                f"⚠ {b['a_la_minute']} heure(s) sans les secondes : prises "
                "au début de la minute, le résultat est alors approximatif.")
    vus = [t for t in trades if t.regles is not None]
    trous = sum(t.bougies is False for t in trades)
    if vus or trous:
        avec = [t for t in vus if any(r != "combinee"
                                      for r, _, _ in t.regles)]
        dans = [t for t in avec
                if {s for r, _, s in t.regles if r != "combinee"}
                == {t.sens}]
        phrase = (f"le code avait un signal à {len(avec)} de ses {len(vus)} "
                  f"entrées jugées, dans son sens pour {len(dans)}" if vus
                  else "aucune entrée jugée n'a ses 2 h de bougies "
                  "complètes avant elle : rien n'est comparé")
        if vus and trous:
            phrase += (f" ; {trous} autre(s) sans les 2 h de bougies "
                       "complètes avant l'entrée, non comparée(s)")
        morceaux.append(
            f"<b>Ses entrées et le code</b> (/imitation, à la dernière "
            f"bougie close avant l'entrée) : {phrase}.")
    morceaux.append("<b>Détail</b> :" if trades else "")
    for t in trades[:MAX_DETAIL]:
        quand = t.local.strftime("%d/%m %H:%M:%S" if t.secondes
                                 else "%d/%m %H:%M")
        sens = "CALL" if t.sens == CALL else "PUT"
        duree = (f"{t.duree_sec // 60} min" if t.duree_sec % 60 == 0
                 else f"{t.duree_sec} s")
        if t.issue is None:
            fin = f"non jugé : {t.statut}"
        else:
            marque = {1: "✅", -1: "❌", 0: "＝"}[t.issue]
            fin = (f"{_prix(t.entree[1], t.pip)} → "
                   f"{_prix(t.sortie[1], t.pip)} {marque}")
            if t.annonce is not None and t.annonce != t.issue:
                fin += " (annoncé autrement)"
        if t.regles is not None or t.bougies is False:
            fin += f" ; code : {_code_texte(t)}"
        paire = html.escape(t.paire, quote=False)
        morceaux.append(f"• L{t.ligne} {quand} {paire} {sens} {duree} : "
                        f"{fin}")
    if len(trades) > MAX_DETAIL:
        morceaux.append(f"… et {len(trades) - MAX_DETAIL} autres dans "
                        "verification.csv.")
    if erreurs:
        morceaux.append(f"<b>Lignes non lues</b> ({len(erreurs)}) :")
        for numero, brut, raison in erreurs[:10]:
            morceaux.append(
                f"• L{numero} « {html.escape(brut[:60], quote=False)} » : "
                f"{html.escape(raison, quote=False)}")
    return "\n".join(m for m in morceaux if m)


COLONNES = ("ligne", "texte", "paire", "sens", "heure_ecran", "utc",
            "duree_sec", "prix_annonce", "prix_entree", "ecart_pips",
            "prix_sortie", "issue", "resultat_annonce", "conforme",
            "payout_flux", "regles_du_code", "statut")


def fichiers(trades: list[Trade], erreurs) -> list[tuple[bytes, str, str]]:
    lignes = []
    noms = {1: GAGNE, -1: PERDU, 0: EGALITE}
    for t in trades:
        lignes.append({
            "ligne": t.ligne, "texte": t.texte, "paire": t.paire,
            "sens": "CALL" if t.sens == CALL else "PUT",
            "heure_ecran": t.local.strftime("%Y-%m-%d %H:%M:%S"),
            "utc": "" if t.utc_ms is None else en._utc(
                t.utc_ms // 1000, "%Y-%m-%d %H:%M:%S"),
            "duree_sec": t.duree_sec,
            "prix_annonce": "" if t.prix is None else t.prix,
            "prix_entree": "" if t.entree is None else t.entree[1],
            "ecart_pips": "" if t.prix is None or t.entree is None else
            f"{abs(t.prix - t.entree[1]) / t.pip:.2f}",
            "prix_sortie": "" if t.sortie is None else t.sortie[1],
            "issue": noms.get(t.issue, ""),
            "resultat_annonce": noms.get(t.annonce, ""),
            "conforme": "" if t.annonce is None or t.issue is None else
            int(t.annonce == t.issue),
            "payout_flux": "" if t.payout is None else f"{t.payout:.0f}",
            "regles_du_code": _code_texte(t),
            "statut": t.statut})
    for numero, brut, raison in erreurs:
        lignes.append({"ligne": numero, "texte": brut,
                       "statut": f"non lue : {raison}"})
    if not lignes:
        return []
    return [(en._csv(lignes, COLONNES), "verification.csv",
             "Chaque trade rejoué sur nos ticks : prix d'entrée et de sortie, "
             "issue, résultat annoncé")]

