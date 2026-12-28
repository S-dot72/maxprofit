"""La règle « actif en retard de recalage », pré-inscrite le 2026-12-06, et
son jeu en ordres démo à côté de la course.

LE MÉCANISME. Le broker recale chaque actif OTC sur le vrai cours pendant une
fermeture d'environ 3 h (`payouts.is_open = 0`), à peu près une fois par
semaine. Plus la dernière fermeture est ancienne, plus la suivante est proche
(~17 % de risque dans les 4 h à 13,5-14 jours, avant comme après le 03/11).
Sur le forex, le saut va vers le cours BCE : un pari de 4 h dans ce sens gagne
quand la fermeture tombe dedans, et environ une fois sur deux sinon. Détail des
mesures et critère de jugement : `outils/recalage_retard.py`.

LE JEU EN DÉMO (demandé le 11/12 : « fais donc ça »). Les paris de la règle
partent en vrais ordres démo, à 1 $ sans martingale, pour apprendre ce que le
papier ne dit pas : comment le broker règle un ordre de 4 h dont l'actif ferme
en route, et le payout réellement appliqué à 4 h.

- Même courtier que la course, appelé dans SON fil : une seconde connexion sur
  le même SSID l'invaliderait, et un client partagé entre deux fils se
  corromprait.
- Journal à part (campagne `recalage-demo`) : le solde du plan, ses sessions,
  ses statistiques par paire et sa garde « un ordre en vol » ne lisent que la
  campagne de la course. Ces ordres n'y entrent pas.
- Dénouement SANS ATTENTE : on relit l'historique du broker après l'échéance.
  Attendre 4 h comme `denouer` le fait pour 15 min bloquerait la course.
- `RECALAGE_DEMO=0` l'éteint sans commit.

LE CALENDRIER DES FERMETURES, trouvé le 28/12 sur 1 051 fermetures de 114
actifs OTC (`risque_de_fermeture`) : la suivante tombe entre 3 et 12 jours
après la dernière, au hasard ; un samedi ou un dimanche, à l'heure du broker,
elle est repoussée de 2 jours. Jamais au-delà de 14 jours. Règle figée sur
13/09-25/09 et 10/10-26/11, puis vérifiée sur 25/09-07/10 et 20-24/12 : risque
annoncé 4,6 / 7,3 / 14,0 / 25,5 / 59,4 %, observé 4,6 / 7,4 / 13,2 / 34,2 /
55,6 % ; aucune fermeture sur 25 065 cas annoncés impossibles. (Le week-end à
l'heure du broker a été ajouté après ce contrôle ; en UTC, il passait déjà.)
Paris de la règle au rejeu : 53 gagnés sur 94, 57,7 % attendus. Depuis, le jeu
en démo entre quand ce risque atteint `RISQUE_MIN`, au lieu de la règle
« lundi ou mardi, 10 à 14 jours », que l'outil pré-inscrit garde.
"""

from __future__ import annotations

import bisect
import csv
import io
import logging
import math
import os
import time
import urllib.request
import zipfile
from collections.abc import Iterable

from maxprofit.core.payout import au_plafond

log = logging.getLogger(__name__)

# --- la règle, figée le 06/12 (amendée le 07/12 : payout au plafond) -------

DECLAREE_LE = "2026-12-06"
JOURS_UTC = (0, 1)                      # lundi, mardi
AGE_MIN_J, AGE_MAX_J = 10.0, 14.0
ECART_MIN_PCT = 1.0
ECHEANCE_SEC = 4 * 3600
#: Le saut tombe 11 à 18 min après le début de la fermeture : une fermeture qui
#: commence dans les 20 dernières minutes ne compte pas comme « dans la fenêtre ».
MARGE_SAUT_SEC = 20 * 60
DEVISES_BCE = frozenset(
    "EUR USD JPY BGN CZK DKK GBP HUF PLN RON SEK CHF ISK NOK TRY AUD BRL CAD "
    "CNY HKD IDR ILS INR KRW MXN MYR NZD PHP SGD THB ZAR".split())
URL_BCE = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"
#: Les 20 paires dont les recalages ont été vérifiés sur le cours BCE (73 sauts
#: sur 74 à ~0,2 % du fix). Figé le 06/12 pour le jugement ; CHFNOK_otc et
#: EURHUF_otc, vérifiées depuis, sont dans `EXTENSION`.
UNIVERS = frozenset(p + "_otc" for p in (
    "AUDCAD AUDCHF AUDNZD AUDUSD CADCHF CADJPY CHFJPY EURCHF EURGBP EURJPY "
    "EURNZD EURUSD GBPAUD GBPJPY GBPUSD NZDJPY NZDUSD USDCAD USDCHF USDJPY"
).split())
#: Paires dont l'ancrage BCE a été vérifié APRÈS la pré-inscription : jouées en
#: démo, marquées « extension », jamais comptées dans le jugement de la règle.
#: Vérifié le 14/12 sur leurs recalages : CHFNOK_otc +76,5 % → −3,9 % du cours
#: BCE (07/12), EURHUF_otc +30,3 % → −0,6 % (08/12).
EXTENSION = frozenset({"CHFNOK_otc", "EURHUF_otc"})


def est_dans_l_univers(paire: str) -> bool:
    return paire in UNIVERS


def fermetures(points: dict[int, bool]) -> list[tuple[int, int | None]]:
    """Les fermetures (début, fin ou None si en cours) à partir des relevés
    de payouts, stockés en points de changement `ts -> ouvert`."""
    sortie, debut = [], None
    for t in sorted(points):
        if not points[t] and debut is None:
            debut = t
        elif points[t] and debut is not None:
            sortie.append((debut, t))
            debut = None
    if debut is not None:
        sortie.append((debut, None))
    return sortie


def etat_a(ferm: list[tuple[int, int | None]], t: int):
    """(début de la dernière fermeture commencée avant t ou None, fermé à t ?)"""
    derniere = None
    for a, b in ferm:
        if a <= t:
            derniere = (a, b)
    if derniere is None:
        return None, False
    a, b = derniere
    return a, b is None or t < b


def cours_bce(fixes: dict[str, dict[str, float]], paire: str, t: int):
    """Le cours BCE de la paire connu à t : le fix du jour de t - 14 h ou,
    à défaut, le dernier publié avant. None si une devise manque."""
    jour = time.strftime("%Y-%m-%d", time.gmtime(t - 14 * 3600))
    dates = [d for d in fixes if d <= jour]
    if not dates:
        return None
    x = dict(fixes[max(dates)], EUR=1.0)
    a, b = paire[:3], paire[3:6]
    return x[b] / x[a] if a in x and b in x else None


def eligible(t: int, age_j: float | None, ferme: bool,
             ecart_pct: float | None, payout_flux: int | None) -> bool:
    return (time.gmtime(t).tm_wday in JOURS_UTC and not ferme
            and age_j is not None and AGE_MIN_J <= age_j < AGE_MAX_J
            and ecart_pct is not None and abs(ecart_pct) >= ECART_MIN_PCT
            and payout_flux is not None and au_plafond(payout_flux))


def sens(ecart_pct: float) -> str:
    return "PUT" if ecart_pct > 0 else "CALL"


def prix_a(serie: dict[int, float], t: int, tol: int = 900):
    """Clôture de la première bougie M1 qui commence dans [t, t + tol)."""
    for u in range((t // 60) * 60, t + tol, 60):
        if u in serie:
            return serie[u]
    return None


def payout_a(serie: dict[int, int], t: int, cles: list[int] | None = None):
    """Le payout du flux en vigueur à t (relevés en points de changement)."""
    cles = cles if cles is not None else sorted(serie)
    i = bisect.bisect_right(cles, t) - 1
    return serie[cles[i]] if i >= 0 else None


def age_jours(debut_derniere: int | None, couvert_depuis: int | None,
              t: int) -> float | None:
    """Jours depuis la dernière fermeture. Sans fermeture connue, l'âge n'est
    sûr que si l'historique couvre au moins AGE_MAX_J : il vaut alors « plus
    de 14 jours »."""
    if debut_derniere is not None:
        return (t - debut_derniere) / 86400
    if couvert_depuis is not None and t - couvert_depuis >= AGE_MAX_J * 86400:
        return math.inf
    return None


def lire_bce(depuis: int) -> dict[str, dict[str, float]]:
    """Les fix BCE depuis `depuis` - 30 jours (fichier public, lecture seule)."""
    req = urllib.request.Request(URL_BCE, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        brut = r.read()
    with zipfile.ZipFile(io.BytesIO(brut)) as z:
        texte = z.read("eurofxref-hist.csv").decode("utf-8")
    seuil = time.strftime("%Y-%m-%d", time.gmtime(depuis - 30 * 86400))
    fixes = {}
    for ligne in csv.DictReader(io.StringIO(texte)):
        if ligne["Date"] >= seuil:
            fixes[ligne["Date"]] = {
                k.strip(): float(v) for k, v in ligne.items()
                if k and k.strip() in DEVISES_BCE and v not in ("N/A", "")}
    return fixes


# --- le calendrier des fermetures --------------------------------------------

JOUR = 86400
DELAI_MIN_J, DELAI_MAX_J, REPORT_J = 3, 12, 2
#: Le week-end du broker commence le vendredi à 22 h UTC : il est à UTC+2.
HEURE_BROKER_SEC = 2 * 3600
#: Un pari de 4 h gagne à coup sûr si la fermeture tombe dedans, une fois sur
#: deux sinon : à 10 % de risque, 55 % de réussite attendue.
RISQUE_MIN = 0.10


def _week_end(t: int) -> int:
    """Les secondes de week-end écoulées de l'origine à `t`, heure du broker
    (le 3 janvier 1970 est un samedi)."""
    semaines, reste = divmod(t + HEURE_BROKER_SEC - 2 * JOUR, 7 * JOUR)
    return semaines * 2 * JOUR + min(reste, 2 * JOUR)


def _part(derniere: int, a: int, b: int) -> int:
    """La part des délais possibles après `derniere` qui tombe dans [a, b[,
    reports du week-end compris."""
    debut, fin = derniere + DELAI_MIN_J * JOUR, derniere + DELAI_MAX_J * JOUR
    u, v = max(a, debut), min(b, fin)
    part = v - u - (_week_end(v) - _week_end(u)) if v > u else 0
    u, v = max(a - REPORT_J * JOUR, debut), min(b - REPORT_J * JOUR, fin)
    return part + (_week_end(v) - _week_end(u) if v > u else 0)


def risque_de_fermeture(derniere: int | None, couvert_depuis: int | None,
                        t: int, duree: int = ECHEANCE_SEC - MARGE_SAUT_SEC
                        ) -> float | None:
    """La probabilité qu'une fermeture commence dans [t, t + duree[.

    Sans fermeture connue depuis le début des relevés (`couvert_depuis`, une
    base neuve), moyenne sur toutes les dates possibles de la dernière. `None`
    quand le calendrier ne dit rien : plus de 14 jours sans fermeture.
    """
    if derniere is not None:
        possibles: Iterable[int] = (derniere,)
    elif couvert_depuis is not None:
        possibles = (x for x in range(
            t - (DELAI_MAX_J + REPORT_J) * JOUR, couvert_depuis, 3600)
            if _week_end(x + 1) == _week_end(x))
    else:
        return None
    dedans = reste = 0
    for x in possibles:
        dedans += _part(x, t, t + duree)
        reste += _part(x, t, x + (DELAI_MAX_J + REPORT_J) * JOUR + 1)
    return dedans / reste if reste else None


# --- le jeu en ordres démo ---------------------------------------------------

CAMPAGNE = "recalage-demo"
MISE = 1.0
#: Au plus autant d'ordres de 4 h ouverts à la fois : 20 paires éligibles un
#: même lundi engageraient 20 $ d'un coup.
EN_VOL_MAX = 8
#: On entre dans les 20 premières minutes de l'heure : la règle est jugée à
#: l'heure pile, et la course peut tenir le courtier 15 min sur un de ses pas.
FENETRE_ENTREE_SEC = 20 * 60
RELIRE_SEC = 60
BCE_RAFRAICHIR_SEC = 6 * 3600
#: Sans issue un jour après l'échéance, l'ordre est noté « unknown ».
ISSUE_ABANDON_SEC = 86400


def recalage_actif() -> bool:
    return os.environ.get("RECALAGE_DEMO", "1").strip() != "0"


class RecalageDemo:
    """Joue la règle en ordres démo, un passage à la fois, sans jamais lever.

    `lire_points(depuis)` rend ({paire: {ts: ouvert}}, {paire: {ts: payout}})
    pour l'univers ; `dernier_prix(paire, t)` la dernière clôture M1 ;
    `lire_fixes(t)` les fix BCE. Injectables pour les tests ; par défaut,
    lus dans la base de la course et chez la BCE.
    """

    def __init__(self, courtier, journal, prevenir, *, lecteur=None,
                 suivre=None, bail=None, permis=None, lire_points=None,
                 dernier_prix=None, lire_fixes=None):
        self.courtier = courtier
        self.journal = journal
        self._prevenir = prevenir
        self._lecteur = lecteur
        self._suivre = suivre or (lambda paire: True)
        self._bail = bail or (lambda: None)
        #: Faux quand un arrêt de la course est demandé : plus de nouvel
        #: ordre, mais l'issue des précédents continue d'être notée.
        self._permis = permis or (lambda: True)
        self._lire_points = lire_points or self._points_en_base
        self._dernier_prix = dernier_prix or self._prix_en_base
        self._lire_fixes = lire_fixes or lire_bce
        self._fixes: dict = {}
        self._fixes_ts = -math.inf
        self._dernier_tour = -math.inf
        self._tentees: set[tuple[str, int]] = set()
        self._erreur_signalee = ""
        #: Ce que la base a déjà rendu (`_points_en_base`).
        self._lu_depuis: float = math.inf
        self._points: dict[str, dict[int, bool]] = {}
        self._payouts: dict[str, dict[int, int]] = {}

    # ---------------------------------------------------------------- tour

    def tour(self, maintenant: int | None = None) -> None:
        t = int(time.time() if maintenant is None else maintenant)
        if t - self._dernier_tour < RELIRE_SEC:
            return
        self._dernier_tour = t
        try:
            self._denouer(t)
            self._entrer(t)
        except Exception as erreur:              # noqa: BLE001
            log.exception("Recalage démo : passage abandonné")
            texte = f"{type(erreur).__name__}: {erreur}"[:200]
            if texte != self._erreur_signalee:
                self._erreur_signalee = texte
                self._prevenir(f"⚠ Recalage démo : {texte}")

    def _denouer(self, t: int) -> None:
        en_vol = self.journal.en_vol()
        if not en_vol:
            return
        points = None
        for ex in en_vol:
            depart = (ex.accepte_ts_ms or ex.clic_ts_ms) // 1000
            fin = depart + ex.expiration_sec
            if t < fin + 120:
                continue
            resolu = self.courtier.issue_dans_l_historique(ex)
            if resolu is None:
                if t > fin + ISSUE_ABANDON_SEC:
                    ex.resultat = "unknown"
                    self.journal.mettre_a_jour(ex)
                    self._prevenir(
                        f"⚠ Recalage démo : {ex.pair} {ex.sens.upper()} sans "
                        f"issue chez le broker un jour après l'échéance, noté "
                        f"inconnu.")
                continue
            self.journal.mettre_a_jour(resolu)
            if points is None:
                points = self._lire_points(t - 2 * 86400)[0]
            ferm = [(a, b) for a, b in fermetures(points.get(ex.pair, {}))
                    if depart < a < fin]
            icone = {"win": "✅", "loose": "❌"}.get(resolu.resultat, "➖")
            if ferm:
                a, b = ferm[0]
                quand = (f"l'actif a FERMÉ pendant l'ordre "
                         f"({time.strftime('%H:%M', time.gmtime(a))} → "
                         + (time.strftime('%H:%M', time.gmtime(b)) if b
                            else "toujours fermé") + " UTC)")
            else:
                quand = "aucune fermeture pendant l'ordre"
            self._prevenir(
                f"{icone} <b>Recalage démo</b> {ex.pair} {ex.sens.upper()} "
                f"{ex.mise:.2f} $ 4 h → <b>{resolu.resultat}</b> "
                f"{resolu.profit or 0:+.2f} $ ; {quand}. Broker : ouvert "
                f"{resolu.prix_entree} → fermé {resolu.prix_sortie}, payout "
                f"{resolu.payout_broker_pct}.")

    def _entrer(self, t: int) -> None:
        heure = t - t % 3600
        self._tentees = {x for x in self._tentees if x[1] == heure}
        if t - heure > FENETRE_ENTREE_SEC:
            return
        ouverts = len(self.journal.en_vol())
        if ouverts >= EN_VOL_MAX:
            return
        if t - self._fixes_ts > BCE_RAFRAICHIR_SEC or not self._fixes:
            self._fixes = self._lire_fixes(t)
            self._fixes_ts = t
        dernier = {}
        for ex in self.journal.toutes():
            if ex.accepte and ex.clic_ts_ms:
                dernier[ex.pair] = max(dernier.get(ex.pair, 0),
                                       ex.clic_ts_ms // 1000)
        points, payouts = self._lire_points(
            t - (DELAI_MAX_J + REPORT_J + 1) * JOUR)
        for p in sorted(UNIVERS | EXTENSION):
            if (p, heure) in self._tentees or \
                    t - dernier.get(p, 0) < ECHEANCE_SEC:
                continue
            serie = points.get(p, {})
            debut, ferme = etat_a(fermetures(serie), t)
            if ferme:
                continue
            risque = risque_de_fermeture(debut, min(serie, default=None), t)
            if risque is None or risque < RISQUE_MIN:
                continue
            prix = self._dernier_prix(p, t)
            vrai = cours_bce(self._fixes, p, t)
            ecart = 100 * (prix / vrai - 1) if prix and vrai else None
            pay = payout_a(payouts.get(p, {}), t) if payouts.get(p) else None
            if ecart is None or abs(ecart) < ECART_MIN_PCT or \
                    pay is None or not au_plafond(pay):
                continue
            self._tentees.add((p, heure))
            bail = self._bail()
            if bail is not None and not bail.prendre():
                return
            if not self._suivre(p):
                continue
            if not self._permis():
                return
            ex = self.courtier.placer(p, sens(ecart).lower(), ECHEANCE_SEC,
                                      mise=MISE)
            ex.brut = {**(ex.brut or {}), "contexte": {
                "regle": "recalage_risque", "ecart_bce_pct": round(ecart, 3),
                "risque": round(risque, 4), "payout_flux": pay,
                **({"age_jours": round((t - debut) / JOUR, 2)}
                   if debut is not None else {}),
                **({"extension": 1.0} if p in EXTENSION else {})}}
            self.journal.ecrire(ex)
            if ex.accepte:
                ouverts += 1
                self._prevenir(
                    f"🧪 <b>Recalage démo</b> : {p} {sens(ecart)} {MISE:.2f} $ "
                    f"sur 4 h — prix OTC {ecart:+.2f} % du cours BCE, "
                    f"risque de fermeture {risque:.0%}, donc "
                    f"{0.5 + risque / 2:.0%} de réussite attendue ; payout du "
                    f"flux {pay} %.")
            else:
                self._prevenir(
                    f"⛔ Recalage démo : {p} {sens(ecart)} 4 h REFUSÉ par le "
                    f"broker ({ex.refus}).")
            if ouverts >= EN_VOL_MAX:
                return

    # ----------------------------------------------------------- lectures

    def _points_en_base(self, depuis: int):
        """Les changements d'ouverture et le dernier payout de chaque paire.

        ⚠ Appelé chaque minute : tout relire (deux semaines, 22 paires)
        épuiserait en quelques jours le quota de transfert de Neon. Après la
        première fois, seule la dernière heure est relue.
        """
        noms = sorted(UNIVERS | EXTENSION)
        if depuis < self._lu_depuis:
            self._lu_depuis, self._points, self._payouts = depuis, {}, {}
        else:
            depuis = max((t for v in self._payouts.values() for t in v),
                         default=depuis + 3600) - 3600
        lignes = self._lecteur.conn.execute(
            f"SELECT pair, ts_sec, payout_pct, is_open FROM payouts "
            f"WHERE ts_sec >= ? AND pair IN ({', '.join('?' * len(noms))}) "
            f"ORDER BY ts_sec", (depuis, *noms)).fetchall()
        for p, ts, v, o in lignes:
            if int(ts) <= max(self._payouts.get(p, ()), default=-1):
                continue
            etats = self._points.setdefault(p, {})
            if not etats or etats[max(etats)] != bool(o):
                etats[int(ts)] = bool(o)
            self._payouts[p] = {int(ts): int(v)}
        return self._points, self._payouts

    def _prix_en_base(self, paire: str, t: int):
        bougies = self._lecteur.candles(paire, 60, t - 600, t + 60)
        return bougies[-1].close if bougies else None

    # ------------------------------------------------------------ /etat

    def ligne(self) -> str:
        try:
            tous = [e for e in self.journal.toutes() if e.accepte]
        except Exception:                        # noqa: BLE001
            return "Recalage démo : journal illisible"
        soldes = [e for e in tous if e.resultat in ("win", "loose", "draw")]
        gains = sum(e.resultat == "win" for e in soldes)
        return (f"Recalage démo (1 $, 4 h, dès {RISQUE_MIN:.0%} de risque de "
                f"fermeture) : {len(tous)} ordre(s), "
                f"{len(tous) - len(soldes)} en vol, {gains}/{len(soldes)} "
                f"gagné(s)")
