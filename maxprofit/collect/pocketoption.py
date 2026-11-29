"""
Adaptateur Pocket Option, au-dessus de PocketOptionAPI-v2.

    https://github.com/Mastaaa1987/PocketOptionAPI-v2

Il n'existe aucune API officielle Pocket Option. Cette bibliothèque est du
reverse-engineering du WebSocket de l'interface web, maintenue par un tiers.
Elle peut cesser de fonctionner sans préavis, et son usage viole probablement
les conditions d'utilisation du broker : compte DÉMO dédié, jamais le compte
principal.

--- Ce que fait cet adaptateur, et pourquoi -------------------------------

La bibliothèque est écrite dans un style qui s'oppose frontalement au principe
directeur de ce projet : elle avale toutes ses exceptions (`except: return
None`) et signale les pannes par des valeurs de retour nulles. Un collecteur
bâti dessus tel quel tournerait des jours en n'enregistrant rien, sans une
seule erreur dans les logs. Cet adaptateur est donc, pour l'essentiel, une
couche qui RETRADUIT le silence en exceptions :

  bibliothèque                        adaptateur
  ----------------------------------  ------------------------------------
  GetPairs() -> None en cas d'erreur  lève SourceIndisponible
  websocket_is_connected passe à 0    stream() lève, le collecteur reconnecte
  check_websocket_if_error = True     stream() lève avec la raison

C'est le contrat exigé par `MarketDataSource` : « stream() LÈVE une exception
si le socket meurt. Ne jamais retourner silencieusement : le collecteur ne
saurait pas qu'il y a un trou. »

--- L'unité des horodatages, détectée et non supposée ----------------------

Le §5 désigne la confusion secondes/millisecondes comme le bug le plus
fréquent de ce type de projet. La bibliothèque manipule des secondes
(`pd.to_datetime(..., unit='s')`), mais rien ne garantit que ce soit vrai de
chaque champ ni que cela le reste.

Plutôt que de supposer, l'adaptateur DÉTERMINE l'unité à partir de l'ordre de
grandeur : un epoch en secondes vaut ~1,7 × 10⁹ et le même en millisecondes
~1,7 × 10¹², deux plages disjointes. La détection est faite sur le premier tick,
journalisée, puis VÉRIFIÉE sur chacun des suivants — un changement d'unité en
cours de flux signalerait un mélange de sources et lève.

--- Le fuseau du broker : mesuré, pas supposé ------------------------------

Pocket Option n'envoie PAS de l'UTC. Sa dernière mesure donne +2 h. Rien ne le
signale : l'horodatage reste un epoch parfaitement plausible, simplement faux de
deux heures, et `ensure_ms` ne peut pas l'attraper.

Ce n'est pas un problème d'affichage. Le collecteur horodate `payouts` et
`uptime` avec l'horloge SYSTÈME, donc en vrai UTC. Des ticks à l'heure du broker
feraient chercher, pour un trade donné, un payout relevé jusqu'à deux heures
APRÈS — du look-ahead sur les payouts, exactement ce que le §2.3 interdit ; et
les trous d'`uptime` seraient détectés au mauvais endroit.

Le décalage est donc MESURÉ contre l'horloge du poste, arrondi à l'heure
entière, et re-vérifié toutes les cinq minutes — si l'horloge du broker suit
l'heure d'été européenne, elle passera de +2 h à +1 h fin octobre, au milieu
d'une collecte de quatorze jours.

--- Ce qui a été vérifié sur une connexion réelle --------------------------

`outils/diagnostic_pocketoption.py` a tranché les deux questions ouvertes, et
les deux réponses sont favorables :

1. Résolution des horodatages : SOUS LA SECONDE (…358.523). Chaque tick a un
   instant distinct, donc aucun écrasement sur la clé primaire (pair, ts_ms) et
   un `tick_count` exact pour le critère de qualité du §2.4.
2. Diffusion simultanée : les quatre paires observées ont émis en parallèle,
   à ~2 ticks/s chacune. Aucune rotation d'abonnement n'est nécessaire.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import threading
import time
from typing import Iterator, List, Sequence

import json
from pathlib import Path

from maxprofit.collect.observation_flux import OBSERVATION, TramesObservees
from maxprofit.core.errors import BotError
from maxprofit.core.timebase import (
    MAX_PLAUSIBLE_MS,
    MAX_PLAUSIBLE_SEC,
    MIN_PLAUSIBLE_MS,
    MIN_PLAUSIBLE_SEC,
)
from maxprofit.core.types import PairInfo, Tick

log = logging.getLogger("collect.pocketoption")

ENV_SSID = "POCKET_OPTION_SSID"

#: Point d'accès à utiliser, par son nom dans `pocketoptionapi.constants.REGION`
#: (« DEMO », « DEMO_2 », « EUROPA », « UNITED_STATES »...). Vide = celui que la
#: bibliothèque choisit seule, c'est-à-dire « DEMO » pour un compte démo.
#:
#: La bibliothèque n'en essaie qu'UN : `get_regions()` renvoie une liste d'un
#: seul élément. Or le broker publie deux points d'accès démo. Quand la
#: connexion aboutit, l'abonnement est accepté et rien n'arrive, savoir si le
#: silence tient au point d'accès ou à l'adresse d'origine se règle en changeant
#: une variable — pas en réécrivant du code.
ENV_REGION = "POCKET_OPTION_REGION"
ENV_FICHIER_SESSION = "POCKET_OPTION_SESSION_FILE"

#: Fichier où le SSID est persisté après capture, pour ne pas avoir à le
#: recopier. Il est dans `.gitignore` — c'est un jeton de session complet.
NOM_FICHIER_SESSION = "session.json"

#: Au-delà, on considère que le socket ne répondra pas.
DELAI_CONNEXION_SEC = 30

#: Budget de la poignée de main WebSocket (DNS, TCP, TLS, mise à niveau HTTP).
#: Celui de `websockets` vaut 10 s, et la bibliothèque ne le règle pas : depuis
#: l'hébergeur, « timed out during opening handshake » tombait donc à 10 s alors
#: que nous étions prêts à attendre 30. Il reste sous `DELAI_CONNEXION_SEC` pour
#: que l'erreur remonte avant que l'appelant n'abandonne de lui-même.
DELAI_POIGNEE_DE_MAIN_SEC = 25.0

#: Pause entre deux tentatives d'un client vivant qui reconnecte. La
#: bibliothèque en faisait 1 s : une adresse qui refuse vite devenait une
#: rafale continue vers le broker.
PAUSE_ENTRE_TENTATIVES_SEC = 5.0

#: Au-delà, un envoi sur le socket est abandonné plutôt qu'attendu.
DELAI_ENVOI_SEC = 10.0

#: Les en-têtes que la bibliothèque envoie, repris à l'identique.
EN_TETES_WEBSOCKET = {
    "Origin": "https://pocketoption.com",
    "Cache-Control": "no-cache",
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
}

#: Délai d'attente du catalogue des actifs, poussé par le serveur APRÈS
#: l'ouverture du socket. Généreux à dessein : le confondre avec une panne
#: ferait boucler le collecteur sur son propre démarrage.
DELAI_PAYOUTS_SEC = 25

#: Au-delà de ce nombre de ticks accumulés pour une paire, on compacte le
#: tampon de la bibliothèque : elle y empile sans jamais purger.
SEUIL_COMPACTAGE = 5_000

#: Délai laissé au broker pour envoyer le solde du compte, qui est le seul
#: signe observable d'une authentification réussie. Généreux : il vaut mieux
#: attendre que crier à tort.
DELAI_AUTHENTIFICATION_SEC = 20

#: Écart résiduel toléré après retrait des heures entières, lors de la mesure
#: du décalage d'horloge du broker. Couvre la latence réseau et une dérive
#: normale du poste ; au-delà, on ne comprend plus l'horloge et on refuse.
TOLERANCE_HORLOGE_SEC = 90

#: Le décalage est re-vérifié à cet intervalle. Ce n'est pas de la paranoïa :
#: si l'horloge du broker suit l'heure d'été européenne, elle passe de +2 h à
#: +1 h fin octobre. Un décalage mesuré une seule fois au démarrage deviendrait
#: faux d'une heure du jour au lendemain, sur une collecte de quatorze jours.
INTERVALLE_VERIF_HORLOGE_SEC = 300

#: Budget laissé au client EXISTANT pour se rétablir seul après une coupure.
#: Généreux : sa boucle interne réessaie sans qu'on ait rien à faire, et la
#: seule alternative est de tuer le processus. Au-delà, on considère que la
#: session ou le réseau ne reviendront pas d'eux-mêmes.
DELAI_RETABLISSEMENT_SEC = 180

#: Décalage maximal admissible, en heures. Le fuseau le plus extrême de la
#: planète est UTC+14 (Kiribati). Au-delà, ce n'est plus un fuseau : c'est une
#: horloge fausse, un horodatage périmé rejoué, ou un champ mal interprété. Sans
#: cette borne, un arrondi à l'heure entière accepte n'importe quoi — un écart
#: d'un an tombe à 77 secondes de résidu et passerait la seule tolérance.
DECALAGE_MAX_HEURES = 14

#: Nombre de ticks consécutifs rejetés au-delà duquel on considère que le format
#: du flux a changé. Sans ce compteur, un flux devenu illisible ferait tourner le
#: collecteur indéfiniment en ne produisant que des avertissements — vivant aux
#: yeux de la sonde, et sans une ligne en base.
REJETS_AVANT_ALERTE = 100

#: Pause entre deux messages `changeSymbol`. Le navigateur n'en envoie qu'un à
#: la fois, quand l'utilisateur change de graphique ; huit en une milliseconde
#: n'arrive jamais dans l'usage normal, et le serveur ferme le socket dans les
#: deux secondes qui suivent. Mesuré le 7 septembre : abonnement à 10:17:18.158
#: pour les huit paires, socket fermé à 10:17:20.
DELAI_ENTRE_ABONNEMENTS_SEC = 0.4

#: Croissance du nombre de threads au-delà de laquelle on signale une fuite.
#: `PocketOption.connect()` démarre un thread WebSocket à chaque appel sans en
#: garder la référence, et son `disconnect()` échoue à le rejoindre. Le
#: collecteur appelant `connect()` à chaque coupure réseau, les threads
#: s'accumuleraient sur quatorze jours — chacun conservant un socket et écrivant
#: dans les mêmes tampons globaux.
CROISSANCE_THREADS_SUSPECTE = 3


#: Les points d'accès à essayer, dans l'ordre, quand aucun n'est imposé.
#:
#: ⚠ LA BIBLIOTHÈQUE N'EN ESSAIE QU'UN, ET C'EST CE QUI A ARRÊTÉ LA COLLECTE.
#:
#: `get_regions()` rend une liste figée d'un seul élément : pour un compte démo,
#: `demo-api-eu.po.market`. Quand cette adresse ne répond pas, la connexion
#: échoue et rien ne cherche ailleurs — « Erreur WebSocket à la connexion :
#: timed out during opening handshake », cinq fois, puis course abandonnée et
#: couverture 24 h tombée à 55 %.
#:
#: Le broker publie pourtant DEUX adresses démo. Mesuré au même moment :
#: `demo-api-eu` répondait en 3,6 s depuis un poste local et expirait depuis
#: l'hébergeur. Ce n'est donc pas le broker qui est en panne, c'est un chemin
#: réseau — et un second chemin existait, inutilisé.
#:
#: Les adresses réelles ne sont pas écrites ici : elles viennent de la
#: bibliothèque, qui est la source. Les recopier créerait deux vérités.
#: ⚠ UNE SEULE ADRESSE DÉMO, ET C'EST UN RETOUR EN ARRIÈRE ASSUMÉ.
#:
#: J'avais mis `("DEMO", "DEMO_2")`. C'était faux, et cela a coûté une
#: après-midi de course à l'arrêt pour un défaut que j'avais introduit.
#:
#: `try-demo-eu` (DEMO_2) ouvre son socket et sert le catalogue des actifs —
#: qui est public — SANS authentifier la session. Mesuré : aucun solde, donc
#: aucun ordre ne partirait. Un repli qui n'authentifie pas n'est pas un repli :
#: l'essayer ne fait que consommer le délai de connexion, puis rendre une
#: erreur qui accuse le jeton.
#:
#: Avant mon changement, la connexion au broker fonctionnait. La règle qui la
#: faisait fonctionner est celle-ci : une seule adresse démo, celle qui
#: authentifie.
#:
#: `POCKET_OPTION_REGION` reste disponible pour en imposer une autre à la main
#: si le broker en publie une nouvelle un jour — mais aucune n'est essayée
#: d'office sans avoir prouvé qu'elle authentifie.
REPLIS_DEMO = ("DEMO",)
REPLIS_REEL = ("EUROPA", "FRANCE", "FRANCE2", "SERVER2")


def points_d_acces(demo: bool) -> tuple[str, ...]:
    """Les noms de points d'accès à essayer, dans l'ordre.

    Celui qu'impose `POCKET_OPTION_REGION` passe en premier et les replis le
    suivent : forcer une adresse reste un choix, pas une exclusivité. Un
    opérateur qui en désigne une veut y aller d'abord, pas rester bloqué si
    elle tombe.
    """
    try:
        from pocketoptionapi.constants import REGION
    except ImportError:
        # La table des adresses est inaccessible : on ne peut rien forcer, donc
        # on laisse la bibliothèque choisir — un seul essai, comme avant. Ce
        # cas existe sous les doubles de test, qui remplacent la bibliothèque
        # par un module simple, et il ne doit pas faire échouer la connexion.
        impose = os.environ.get(ENV_REGION, "").strip().upper()
        return (impose,) if impose else ("",)

    # La copie d'ORIGINE, pas la table vivante : celle-ci a pu être écrasée par
    # un forçage précédent, et l'on y chercherait des adresses qui n'y sont plus.
    connues = _regions_origine(REGION.REGIONS)
    ordre: list[str] = []
    impose = os.environ.get(ENV_REGION, "").strip().upper()
    if impose:
        if impose not in connues:
            raise BotError(
                f"{ENV_REGION}={impose} inconnu. Points d'accès disponibles : "
                f"{', '.join(sorted(connues))}.")
        ordre.append(impose)
    for nom in (REPLIS_DEMO if demo else REPLIS_REEL):
        if nom in connues and nom not in ordre:
            ordre.append(nom)
    return tuple(ordre)


# --------------------------------------------------------------------------- #
# La boucle de connexion de la bibliothèque, remplacée
# --------------------------------------------------------------------------- #
#
# ⚠ CHAQUE TENTATIVE RATÉE LAISSAIT UN THREAD QUI RAPPELAIT LE BROKER À VIE.
#
# `WebsocketClient.connect()` boucle `while not websocket_is_connected` sans
# condition d'arrêt, et `PocketOption` n'a pas de `close()` : nos
# `client.close()` levaient AttributeError, avalée. Chaque essai raté du
# collecteur ou du courtier ajoutait donc un thread qui refaisait une poignée
# de main toutes les ~11 s, pour toujours, depuis la même adresse IP. Dix refus,
# dix threads : exactement ce qu'un broker traite comme une attaque.
#
# Et leurs erreurs allaient dans un drapeau GLOBAL que toute nouvelle tentative
# lisait : un fantôme qui échouait faisait échouer, à l'instant, l'essai frais
# du courtier — avec un « timed out » qui n'était pas le sien.
#
# La boucle ci-dessous garde le comportement utile (reconnexion d'un client
# vivant) et y ajoute ce qui manquait : un arrêt, un état PAR client, et le
# budget de poignée de main.

_VERROU_ETAT = threading.Lock()

#: Sessions ouvertes dans ce processus, tous clients confondus. L'indicateur
#: `websocket_is_connected` de la bibliothèque est UNIQUE alors que collecteur
#: et courtier ont chacun leur client : la fin de session de l'un le remettait
#: à faux sous les pieds de l'autre.
_sessions_ouvertes = 0


def _compter_session(global_value, delta: int) -> None:
    global _sessions_ouvertes
    with _VERROU_ETAT:
        _sessions_ouvertes = max(0, _sessions_ouvertes + delta)
        global_value.websocket_is_connected = _sessions_ouvertes > 0


def _client_ws(client):
    """Le `WebsocketClient` d'un client de la bibliothèque, ou None (double)."""
    return getattr(getattr(client, "api", None), "websocket_client", None)


def _abandon(ws_client) -> threading.Event:
    with _VERROU_ETAT:
        drapeau = getattr(ws_client, "_maxprofit_abandon", None)
        if drapeau is None:
            drapeau = ws_client._maxprofit_abandon = threading.Event()
        return drapeau


def preparer_client(client) -> None:
    """Pose l'état propre au client AVANT que son thread ne démarre, pour
    qu'aucune lecture ne retombe sur les drapeaux globaux partagés."""
    ws_client = _client_ws(client)
    if ws_client is None:
        return
    ws_client._maxprofit_ouvert = False
    ws_client._maxprofit_erreur = None
    _abandon(ws_client)


def abandonner_client(client) -> None:
    """Arrête pour de bon la boucle de connexion d'un client : plus aucune
    tentative, socket refermé s'il était ouvert, thread terminé."""
    ws_client = _client_ws(client)
    if ws_client is not None:
        _abandon(ws_client).set()


def etat_du_socket(client, globals_) -> tuple[bool, str | None]:
    """(ouvert, dernière erreur) de CE client.

    Les doubles de test n'ont pas d'état propre : on retombe alors sur les
    drapeaux globaux, comme la bibliothèque d'origine.
    """
    ws_client = _client_ws(client)
    if ws_client is not None and hasattr(ws_client, "_maxprofit_ouvert"):
        return ws_client._maxprofit_ouvert, ws_client._maxprofit_erreur
    erreur = (globals_.websocket_error_reason
              if getattr(globals_, "check_websocket_if_error", False) else None)
    return client.check_connect(), erreur


async def _fermer_si_abandonne(ws, abandon: threading.Event) -> None:
    while not abandon.is_set():
        await asyncio.sleep(0.5)
    await ws.close()


async def _tenir_la_session(ws_client, ws, send_ping,
                            abandon: threading.Event) -> None:
    """Dure tant que le socket est ouvert. L'écoute se termine à sa fermeture,
    quelle qu'en soit la cause ; les tâches annexes sont alors annulées pour ne
    pas s'accumuler d'une reconnexion à l'autre."""
    # Diagnostic du 31/10 : l'écouteur lit le MÊME socket, à travers un relais
    # qui lui remet chaque message inchangé et en compte une copie
    # (`collect/observation_flux.py`).
    ecoute = asyncio.create_task(ws_client.websocket_listener(
        TramesObservees(ws, ws_client, OBSERVATION)))
    annexes = [
        asyncio.create_task(ws_client.send_message(ws_client.message)),
        asyncio.create_task(send_ping(ws)),
        asyncio.create_task(_fermer_si_abandonne(ws, abandon)),
    ]
    try:
        await ecoute
    finally:
        for tache in annexes:
            tache.cancel()


async def boucle_de_connexion(ws_client, ouvrir, global_value,
                              send_ping) -> None:
    """Connecte, tient la session, reconnecte — jusqu'à l'abandon.

    `ouvrir(url)` rend le gestionnaire de contexte du socket : injecté pour que
    la boucle se teste sans réseau ni `websockets`.
    """
    abandon = _abandon(ws_client)
    # Les envois des autres threads passent par CETTE boucle : voir
    # `envoyer_sur_le_socket`.
    ws_client._maxprofit_boucle = asyncio.get_running_loop()
    ws_client._maxprofit_thread = threading.get_ident()
    # `start_websocket` de la bibliothèque vient de remettre l'indicateur
    # global à faux, même si l'autre client a sa session ouverte.
    _compter_session(global_value, 0)
    while not abandon.is_set():
        for url in ws_client.region.get_regions(global_value.DEMO):
            if abandon.is_set():
                break
            ouvert = False
            try:
                async with ouvrir(url) as ws:
                    ws_client.websocket = ws
                    ws_client.url = url
                    ws_client._maxprofit_erreur = None
                    ws_client._maxprofit_ouvert = ouvert = True
                    _compter_session(global_value, +1)
                    await _tenir_la_session(ws_client, ws, send_ping, abandon)
            except Exception as erreur:              # noqa: BLE001
                if not abandon.is_set():
                    ws_client._maxprofit_erreur = (
                        str(erreur) or type(erreur).__name__)
                    global_value.logger(
                        f"Connexion WebSocket ({url}) : "
                        f"{ws_client._maxprofit_erreur}", "WARNING")
            finally:
                if ouvert:
                    ws_client._maxprofit_ouvert = False
                    _compter_session(global_value, -1)
        if not abandon.is_set():
            await asyncio.sleep(PAUSE_ENTRE_TENTATIVES_SEC)


def sonder_le_chemin(url: str, delai_sec: float = 10.0) -> str:
    """Refait la connexion à la main, étape par étape, et dit laquelle cède.

    « timed out during opening handshake » couvre DNS, TCP, TLS et la mise à
    niveau HTTP d'un seul bloc : il ne distingue pas un hébergeur dont l'IP est
    bloquée (TCP) d'un serveur qui filtre la négociation (TLS, HTTP), ni d'un
    chemin sain où c'est le client qui fautait. Ce sont trois remèdes opposés.
    """
    import base64
    import ssl
    from urllib.parse import urlsplit

    morceaux = urlsplit(url)
    hote = morceaux.hostname or ""
    securise = morceaux.scheme in ("wss", "https")
    port = morceaux.port or (443 if securise else 80)
    chemin = (morceaux.path or "/") + (
        f"?{morceaux.query}" if morceaux.query else "")
    etapes: list[str] = []
    debut = time.monotonic()

    def ecoule() -> str:
        return f"{time.monotonic() - debut:.2f} s"

    try:
        adresse = socket.getaddrinfo(hote, port, type=socket.SOCK_STREAM)[0][4][0]
        etapes.append(f"DNS {adresse} ({ecoule()})")
        brut = socket.create_connection((adresse, port), timeout=delai_sec)
        etapes.append(f"TCP ok ({ecoule()})")
        with brut:
            flux = brut
            if securise:
                contexte = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                contexte.check_hostname = False
                contexte.verify_mode = ssl.CERT_NONE
                flux = contexte.wrap_socket(brut, server_hostname=hote)
                etapes.append(f"TLS ok ({ecoule()})")
            cle = base64.b64encode(os.urandom(16)).decode()
            requete = (
                f"GET {chemin} HTTP/1.1\r\nHost: {hote}\r\n"
                f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {cle}\r\nSec-WebSocket-Version: 13\r\n"
                + "".join(f"{k}: {v}\r\n" for k, v in EN_TETES_WEBSOCKET.items())
                + "\r\n")
            flux.sendall(requete.encode())
            reponse = b""
            while b"\r\n" not in reponse and len(reponse) < 1024:
                morceau = flux.recv(1024)
                if not morceau:
                    break
                reponse += morceau
            statut = reponse.split(b"\r\n", 1)[0].decode(errors="replace")
            etapes.append(f"réponse « {statut or 'vide'} » ({ecoule()})")
    except Exception as erreur:                      # noqa: BLE001
        prochaine = ("DNS", "TCP", "TLS" if securise else "réponse",
                     "réponse")[len(etapes)]
        etapes.append(f"{prochaine} ✗ {type(erreur).__name__}: "
                      f"{erreur or 'sans message'} ({ecoule()})")
    return " → ".join(etapes)


def lire_le_sondage(sondage: str) -> str:
    """Ce que le résultat de `sonder_le_chemin` impose de faire."""
    if "DNS ✗" in sondage:
        return "Le nom du serveur ne se résout pas depuis l'hébergeur."
    if "TCP ✗" in sondage:
        return ("L'hébergeur n'atteint pas le serveur du broker : blocage "
                "d'adresse IP ou de route. Aucun changement de code n'y fera "
                "rien ; il faut sortir par une autre adresse (autre région, "
                "autre serveur, proxy).")
    if "TLS ✗" in sondage or "réponse ✗" in sondage:
        return ("Le serveur accepte la connexion puis ne répond plus : il "
                "filtre l'adresse de l'hébergeur au niveau applicatif. Même "
                "remède : sortir par une autre adresse.")
    if " 101 " in sondage:
        return ("Le chemin réseau est SAIN : la négociation aboutit à la main. "
                "La panne est dans le client, pas dans le réseau.")
    return "Le serveur répond mais refuse la négociation."


def envoyer_sur_le_socket(ws_client, data: str, global_value) -> bool:
    """Envoie une trame sur le socket de CE client. Rend False si elle n'est
    pas partie.

    ⚠ REMPLACE `send_websocket_request`, QUI POUVAIT FIGER TOUT LE PROCESSUS.

    La version de la bibliothèque attendait en boucle ACTIVE (`while ...:
    pass`) un verrou GLOBAL, commun au collecteur et au courtier ; envoyait
    depuis une boucle asyncio neuve, dans le thread appelant, sur un socket qui
    vit dans un autre ; et attendait SANS LIMITE que l'indicateur « connecté »
    repasse à vrai. Un seul envoi coincé laissait le verrou pris : tous les
    suivants tournaient à vide pour toujours — un coeur entier, sur une
    instance qui en a un dixième — et le collecteur ne revenait jamais de son
    réabonnement. Symptôme : paires souscrites, plus aucun battement.

    Ici : un verrou PAR CLIENT, l'envoi confié à la boucle du socket, un délai,
    et un refus immédiat si le socket est fermé.
    """
    boucle = getattr(ws_client, "_maxprofit_boucle", None)
    ws = getattr(ws_client, "websocket", None)
    if (boucle is None or ws is None or boucle.is_closed()
            or not getattr(ws_client, "_maxprofit_ouvert", False)):
        global_value.logger(f"Trame non envoyée, socket fermé : {data[:80]}",
                            "WARNING")
        return False
    if threading.get_ident() == getattr(ws_client, "_maxprofit_thread", None):
        # Appelé depuis la boucle elle-même : attendre ici l'interblocerait.
        boucle.create_task(ws.send(data))
        return True
    with _VERROU_ETAT:
        verrou = ws_client.__dict__.setdefault(
            "_maxprofit_verrou_envoi", threading.Lock())
    if not verrou.acquire(timeout=DELAI_ENVOI_SEC):
        global_value.logger(f"Trame non envoyée, socket occupé : {data[:80]}",
                            "WARNING")
        return False
    try:
        futur = asyncio.run_coroutine_threadsafe(ws.send(data), boucle)
        try:
            futur.result(timeout=DELAI_ENVOI_SEC)
        except Exception as erreur:                  # noqa: BLE001
            futur.cancel()
            global_value.logger(
                f"Trame non envoyée ({type(erreur).__name__}: {erreur}) : "
                f"{data[:80]}", "WARNING")
            return False
        return True
    finally:
        verrou.release()


def _nombre(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def ajouter_les_ticks_du_lot(liste, pairs) -> tuple[int, int, float | None]:
    """Ajoute au tampon de la bibliothèque CHAQUE tick d'un message de ticks,
    et non le seul premier. Rend (ajoutés, ignorés, instant le plus récent).

    ⚠ LE SERVEUR REGROUPE LES TICKS, ET LA BIBLIOTHÈQUE N'EN GARDAIT QU'UN.
    Mesuré le 31/10 (`/etat`, observation passive) : 99 % des messages
    portent plusieurs paires, environ 20 éléments chacun, chaque paire dans
    15 000 messages par heure ; la bibliothèque n'ajoutait que l'élément de
    tête (`ws/client.py` l. 215-222). GBPAUD : 15 030 reçus, 0 transmis. Seules
    les paires souvent en tête (AUDCAD, EURUSD) avaient encore des bougies.

    Un élément est un tick s'il a exactement trois champs : un actif (texte),
    un instant et un prix (nombres) — la forme que la bibliothèque attend. Le
    reste est ignoré et compté, jamais deviné. Le tampon d'une paire est la
    MÊME liste qu'avant (l'adaptateur y garde sa position de lecture) ; elle
    n'est créée que si elle manque."""
    ajoutes = ignores = 0
    plus_recent = None
    for element in liste:
        if not (isinstance(element, list) and len(element) == 3
                and isinstance(element[0], str) and _nombre(element[1])
                and _nombre(element[2])):
            ignores += 1
            continue
        actif, instant, prix = element
        entree = pairs.get(actif)
        if entree is None:
            entree = pairs[actif] = {"ticks": [], "history": []}
        entree.setdefault("ticks", []).append({"time": instant,
                                               "price": prix})
        ajoutes += 1
        if plus_recent is None or instant > plus_recent:
            plus_recent = instant
    return ajoutes, ignores, plus_recent


def lecture_du_lot_entier(original, global_value):
    """Le `on_message` de la bibliothèque, sauf pour les messages de ticks :
    ceux-là sont lus EN ENTIER (`ajouter_les_ticks_du_lot`).

    Seul change ce que la bibliothèque faisait d'un message de ticks : même
    drapeau (`updateStream`, remis à faux), même priorité des ordres clos
    (`updateClosedDeals`) sur les ticks, même forme des entrées du tampon,
    même horloge du serveur (l'instant le plus récent du lot, au lieu de
    celui de la tête). Tout autre message lui est remis tel quel."""
    async def on_message(self, message):
        if (type(message) is bytes and getattr(self, "updateStream", False)
                and not getattr(self, "updateClosedDeals", False)):
            try:
                contenu = json.loads(message.decode("utf-8"))
            except Exception:                            # noqa: BLE001
                contenu = None
            if (isinstance(contenu, list) and "balance" not in contenu
                    and "requestId" not in contenu):
                self.updateStream = False
                _, ignores, plus_recent = ajouter_les_ticks_du_lot(
                    contenu, global_value.pairs)
                if plus_recent is not None:
                    try:
                        self.api.time_sync.server_timestamp = plus_recent
                    except Exception:                    # noqa: BLE001
                        pass
                if ignores:
                    log.debug("Message de ticks : %d élément(s) ignoré(s) "
                              "(forme inattendue).", ignores)
                return None
        return await original(self, message)

    on_message._maxprofit = True
    return on_message


def installer_connexion_maitrisee() -> None:
    """Remplace `WebsocketClient.connect` de la bibliothèque, et sa lecture
    des messages de ticks (`lecture_du_lot_entier`). Idempotent."""
    try:
        import json
        import ssl

        import websockets
        from pocketoptionapi import global_value
        from pocketoptionapi.api import PocketOptionAPI
        from pocketoptionapi.ws import client as module_ws
    except ImportError:
        return
    if getattr(module_ws.WebsocketClient.connect, "_maxprofit", False):
        return

    # Vérification TLS désactivée comme dans la bibliothèque : on ne change pas
    # ce comportement en même temps que la boucle.
    contexte = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    contexte.check_hostname = False
    contexte.verify_mode = ssl.CERT_NONE

    def ouvrir(url):
        return websockets.connect(
            url, ssl=contexte, open_timeout=DELAI_POIGNEE_DE_MAIN_SEC,
            additional_headers=EN_TETES_WEBSOCKET)

    async def connect(self):
        await boucle_de_connexion(self, ouvrir, global_value,
                                  module_ws.send_ping)
        # Termine le thread de la bibliothèque sans trace : sinon il resterait
        # dans `run_forever()`, ou tomberait dans son attente active.
        raise SystemExit

    def send_websocket_request(self, name, msg, request_id="",
                               no_force_send=True):
        envoyer_sur_le_socket(self.websocket_client, f"42{json.dumps(msg)}",
                              global_value)

    connect._maxprofit = True
    module_ws.WebsocketClient.connect = connect
    PocketOptionAPI.send_websocket_request = send_websocket_request
    # La lecture d'origine des messages, si la bibliothèque en a une : le lot
    # de ticks est lu en entier, tout le reste lui est remis.
    origine = getattr(module_ws.WebsocketClient, "on_message", None)
    if origine is not None and not getattr(origine, "_maxprofit", False):
        module_ws.WebsocketClient.on_message = lecture_du_lot_entier(
            origine, global_value)


#: La table des adresses TELLE QU'ELLE ÉTAIT, avant qu'on y touche.
#:
#: Indispensable parce que forcer une adresse se fait en écrasant une entrée de
#: la table de la bibliothèque — elle n'accepte aucun paramètre — et qu'écraser
#: détruit. Sans cette copie, `REGIONS["DEMO"]` ne désigne plus `demo-api-eu`
#: dès le premier forçage, et aucune cascade ne peut y revenir.
_REGIONS_ORIGINE: dict[str, str] = {}


def _regions_origine(connues: dict) -> dict[str, str]:
    """La copie d'origine, prise au premier appel et jamais réécrite."""
    if not _REGIONS_ORIGINE:
        _REGIONS_ORIGINE.update(connues)
    return _REGIONS_ORIGINE


def _forcer_region(demo: bool, nom: str | None = None) -> str | None:
    """Impose le point d'accès demandé, s'il y en a un. Retourne son URL.

    `demo` est passé par l'appelant et non lu dans la bibliothèque. Première
    version : elle consultait `global_value.DEMO`, qui vaut `None` tant que le
    client n'est pas construit — donc `bool(None)` est faux, et l'on écrasait
    l'entrée « EUROPA » pendant que le client démo lisait « DEMO », intacte. Le
    journal disait « point d'accès forcé », `/diag` affichait le nom demandé, et
    la connexion partait quand même à l'ancienne adresse.

    On modifie la table de la bibliothèque plutôt que de lui passer un
    paramètre : elle n'en accepte aucun. `get_regions()` renvoie une liste
    figée d'un seul élément, et c'est le seul point où l'on puisse intervenir
    sans réécrire sa boucle de connexion.
    """
    nom = (nom or os.environ.get(ENV_REGION, "")).strip().upper()
    if not nom:
        return None

    try:
        from pocketoptionapi.constants import REGION
    except ImportError:
        return None

    connues = REGION.REGIONS
    origine = _regions_origine(connues)
    if nom not in origine:
        raise BotError(
            f"{ENV_REGION}={nom} inconnu. Points d'accès disponibles : "
            f"{', '.join(sorted(origine))}."
        )
    # La bibliothèque lit REGIONS["DEMO"] pour un compte démo et
    # REGIONS["EUROPA"] sinon : on écrase l'entrée qu'elle consultera.
    #
    # ⚠ L'URL EST LUE DANS LA COPIE D'ORIGINE, JAMAIS DANS LA TABLE VIVANTE.
    #
    # Écraser `REGIONS["DEMO"]` DÉTRUIT sa valeur. Tant qu'on ne forçait qu'une
    # adresse au démarrage, cela ne se voyait pas. Avec une cascade qui essaie
    # `DEMO` puis `DEMO_2`, le second appel remplaçait `REGIONS["DEMO"]` par
    # l'URL de `DEMO_2` — définitivement, pour tout le processus. L'adresse qui
    # authentifie devenait donc inatteignable dès le premier échec, et le
    # journal accusait un « timeout sur DEMO » qui ne désignait plus
    # `demo-api-eu`.
    #
    # Le même défaut a faussé un balayage des dix-neuf adresses : arrivé à
    # `DEMO`, sa valeur d'origine était écrasée depuis la première itération.
    # Le balayage n'a jamais testé `demo-api-eu`, et j'en ai conclu à tort
    # qu'un jeton valide était mort.
    cible = "DEMO" if demo else "EUROPA"
    url = origine[nom]
    connues[cible] = url
    log.info("Point d'accès forcé : %s -> %s", nom, url)
    return url


def chemin_session() -> Path:
    """Où vit le SSID capturé.

    Ordre : `POCKET_OPTION_SESSION_FILE`, sinon `session.json` à la racine du
    projet. En hébergement, on passe plutôt par `POCKET_OPTION_SSID` : le
    système de fichiers d'un conteneur est éphémère, un fichier écrit à
    l'exécution disparaît au prochain déploiement.
    """
    brut = os.environ.get(ENV_FICHIER_SESSION, "").strip()
    if brut:
        return Path(brut)
    return Path(__file__).resolve().parents[2] / NOM_FICHIER_SESSION


def lire_session(demo: bool, chemin: Path | None = None) -> str | None:
    """Relit un SSID capturé. `None` si absent, illisible ou pour l'autre type
    de compte.

    Le contrôle du type de compte n'est pas une politesse : un SSID de compte
    réel utilisé en croyant être en démo ferait passer de vrais ordres. Le SSID
    porte lui-même `isDemo`, donc l'erreur est détectable — autant la détecter.
    """
    chemin = chemin or chemin_session()
    if not chemin.is_file():
        return None
    try:
        donnees = json.loads(chemin.read_text(encoding="utf-8"))
        ssid = donnees["ssid"]
        enregistre_demo = bool(donnees["demo"])
    except (OSError, ValueError, KeyError, TypeError) as erreur:
        log.warning("Fichier de session illisible (%s) : %s", chemin, erreur)
        return None
    if enregistre_demo != demo:
        log.warning(
            "Session enregistrée pour un compte %s alors que %s est demandé : "
            "ignorée. Relancez outils/capturer_ssid.py.",
            "démo" if enregistre_demo else "RÉEL",
            "démo" if demo else "RÉEL",
        )
        return None
    return ssid


def ecrire_session(ssid: str, demo: bool, uid: str | None = None,
                   chemin: Path | None = None) -> Path:
    """Persiste le SSID pour que plus personne n'ait à le recopier."""
    chemin = chemin or chemin_session()
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_text(json.dumps({
        "ssid": ssid,
        "demo": demo,
        "uid": uid,
        "capture_ts_sec": int(time.time()),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        chemin.chmod(0o600)     # sans effet utile sur Windows, correct ailleurs
    except OSError:
        pass
    return chemin


def resoudre_ssid(demo: bool, explicite: str | None = None) -> str | None:
    """D'où vient le SSID, une fois pour toutes.

    Ordre : argument explicite, puis `POCKET_OPTION_SSID`, puis le fichier de
    session écrit par `outils/capturer_ssid.py`.

    Cette fonction existe pour qu'il n'y ait qu'UN endroit qui réponde à la
    question. Le diagnostic avait sa propre version, qui ne regardait que
    l'environnement : il annonçait « aucun SSID » alors que l'adaptateur, lui,
    l'aurait trouvé dans le fichier. C'est l'invariant n°1 en miniature — deux
    implémentations de la même règle divergent toujours.

    L'environnement l'emporte sur le fichier : en hébergement, la plateforme
    injecte le jeton et un `session.json` resté dans l'image ne doit pas le
    remplacer par un périmé.
    """
    return (
        (explicite or "").strip()
        or os.environ.get(ENV_SSID, "").strip()
        or lire_session(demo)
        or None
    )


#: Longueur minimale du champ `session` d'un jeton. Un vrai identifiant de
#: session Pocket Option fait plusieurs dizaines de caractères. En dessous,
#: c'est un gabarit laissé en place, un copier-coller tronqué, ou une valeur
#: d'exemple — jamais quelque chose que le broker authentifiera.
LONGUEUR_MIN_SESSION = 10


def installer_boucle_asyncio(boucle=None):
    """Compatibilité Python 3.12+ : une boucle asyncio DANS CE THREAD.

    `PocketOptionAPI.__init__` et `WebsocketClient.__init__` appellent
    `asyncio.get_event_loop()`. Jusqu'à Python 3.10, cet appel CRÉAIT une
    boucle quand le thread n'en avait pas. Depuis, il ne le fait plus, et
    depuis 3.12 il lève `RuntimeError: There is no current event loop`. La
    bibliothèque a été écrite avant ce changement.

    ⚠ Le piège est qu'un thread SECONDAIRE n'en a jamais. Le collecteur
    tourne dans son thread et appelle ceci ; le courtier ne le faisait pas, et
    marchait en local parce que le thread principal en possède une. Déplacé
    dans le thread « course-plan », il a levé au premier ordre — et la course
    s'est abandonnée après cinq tentatives.

    C'est pourquoi cette fonction est au niveau du MODULE et non une méthode :
    deux appelants, une seule vérité. La dupliquer aurait laissé la copie
    diverger le jour où l'une des deux est corrigée.

    Une boucle DÉJÀ EN COURS dans ce thread est refusée plutôt que contournée :
    cela signifierait qu'on appelle un `connect()` bloquant depuis une
    coroutine, et remplacer la boucle en place casserait le serveur HTTP de
    `maxprofit.hosting.service`.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass                      # cas normal : aucun événement en cours
    else:
        raise SourceIndisponible(
            "connect() a été appelé depuis un thread où une boucle asyncio "
            "tourne déjà. Le client bloquant doit tourner dans son propre "
            "thread — c'est ce que fait maxprofit.hosting.service."
        )

    if boucle is None or boucle.is_closed():
        boucle = asyncio.new_event_loop()
    asyncio.set_event_loop(boucle)
    return boucle


def verifier_ssid(jeton: str) -> None:
    """Refuser un jeton qui ne peut pas authentifier. Lève `SessionExpiree`.

    Ce contrôle existe parce que son absence a coûté trois jours. Le jeton
    installé contenait un champ `session` de TROIS caractères et `uid: 0` : un
    gabarit, pas un jeton. Le broker acceptait la trame, diffusait son catalogue
    public — 183 actifs, tout avait l'air normal — et n'authentifiait rien. Zéro
    tick, sans une seule erreur, depuis l'hébergeur comme depuis le poste.

    Aucune de ces vérifications ne prouve que le broker acceptera le jeton :
    seul le broker le dira. Elles écartent ce qui ne peut PAS marcher.
    """
    import re

    if not jeton or not jeton.startswith('42["auth"'):
        raise SessionExpiree(
            f"Jeton mal formé : il doit commencer par 42[\"auth\". "
            f"Recapturez-le avec outils/capturer_ssid.py."
        )

    session = re.search(r'"session"\s*:\s*"([^"]*)"', jeton)
    if session is None:
        raise SessionExpiree("Jeton sans champ « session » : il est tronqué.")
    if len(session.group(1)) < LONGUEUR_MIN_SESSION:
        raise SessionExpiree(
            f"Le champ « session » du jeton fait {len(session.group(1))} "
            f"caractère(s) : c'est un gabarit, pas une session. Le broker "
            f"acceptera la connexion et n'authentifiera rien — vous verrez le "
            f"catalogue des actifs et zéro tick. Recapturez le jeton avec "
            f"outils/capturer_ssid.py."
        )

    uid = re.search(r'"uid"\s*:\s*(\d+)', jeton)
    if uid is not None and uid.group(1) == "0":
        raise SessionExpiree(
            "Le jeton porte « uid: 0 » : il n'est rattaché à aucun compte. "
            "Recapturez-le après vous être connecté avec "
            "outils/capturer_ssid.py."
        )


class HorlogeIncoherente(BotError):
    """L'horloge du broker ne peut pas être rapportée à l'UTC.

    Distincte des autres erreurs parce qu'elle ne doit PAS être traitée comme
    un tick malformé. Un tick illisible isolé se saute ; une horloge
    incompréhensible touche tous les ticks, et les sauter un par un ferait
    tourner le collecteur indéfiniment sans rien enregistrer, en n'écrivant que
    des avertissements. C'est précisément le mode de défaillance que ce projet
    cherche à rendre impossible.
    """


class BrokerInjoignable(BotError):
    """Aucune poignée de main n'aboutit depuis ce processus.

    Volontairement FATALE, et distincte d'une coupure : réessayer ne répare pas
    une adresse bloquée, et la bibliothèque continue de composer toutes les dix
    secondes tant que le processus vit — ce qui ne peut qu'aggraver une
    limitation de débit.

    Le symptôme est caractéristique : « timed out during opening handshake » dès
    la PREMIÈRE tentative d'un processus neuf, sans qu'aucun thread hérité ne
    soit en cause. Mesuré le 6 septembre 2026 : depuis un centre de données, tous
    les essais expiraient ; depuis une connexion résidentielle, quatre minutes
    plus tard, avec le même jeton et le même code, la connexion aboutissait en
    3,5 secondes et les ticks arrivaient.

    Un courtier qui ne souhaite pas être moissonné bloque les plages d'adresses
    des hébergeurs. Aucune quantité de code n'y changera rien.
    """


class RedemarrageRequis(BotError):
    """Une reconnexion exige un processus neuf. Volontairement FATALE.

    `PocketOptionAPI.start_websocket()` se termine par `loop.run_forever()` :
    le thread qu'il occupe ne revient JAMAIS, et il porte sa propre boucle de
    reconnexion. `disconnect()` tente d'arrêter une autre boucle — celle du
    thread principal — donc l'ancienne continue d'appeler le broker
    indéfiniment.

    Chaque reconnexion dans le même processus ajoute donc un thread qui
    n'arrêtera plus jamais de composer. Observé en production : au bout de
    quelques cycles, une dizaine de tentatives simultanées, et le broker ne
    répond plus à personne — « timed out during opening handshake » en boucle.
    Une panne réseau d'une seconde suffisait à condamner la collecte.

    On refuse donc de reconnecter en interne. Le processus meurt, l'hébergeur le
    relance, et l'on repart avec un seul thread. Trente secondes d'arrêt valent
    mieux qu'une spirale dont on ne sort pas.
    """


class SourceIndisponible(BotError):
    """Le broker ou la bibliothèque ne répond pas.

    Le collecteur la traite comme une perte de connexion — à réessayer avec
    backoff — et non comme une erreur de programmation. Elle est donc rattrapée
    AVANT `FATALES` dans la boucle du collecteur : sans cela, héritant de
    `BotError`, elle y serait comprise et tuerait la collecte à la première
    indisponibilité passagère du broker.
    """


class SessionExpiree(SourceIndisponible):
    """Le SSID n'est plus accepté : il faut un humain, pas une nouvelle tentative.

    Distincte d'une coupure réseau, et la distinction est opérationnelle. Une
    coupure se répare toute seule en réessayant ; une session expirée non. Un
    collecteur qui réessaie indéfiniment avec un jeton mort tourne des jours
    sans rien enregistrer, en journalisant « connexion perdue » toutes les
    minutes — vivant aux yeux de l'hébergeur, et inutile.

    Le symptôme observé est particulier : le socket s'ouvre et se déclare
    connecté, mais le catalogue des actifs n'arrive jamais. Le serveur accepte
    la poignée de main et refuse les données.
    """


class PocketOptionSource:
    """Source de ticks réelle. Implémente `MarketDataSource`.

    `period_sec` est le timeframe demandé au broker pour l'abonnement. Il ne
    change pas ce qu'on enregistre — on stocke les TICKS, et les bougies sont
    agrégées chez nous (§2.2 : une option à 60 s se règle sur le prix exact à
    la seconde d'expiration, qu'aucune bougie ne contient).
    """

    def __init__(self, demo: bool = True, ssid: str | None = None,
                 period_sec: int = 60, intervalle_lecture_sec: float = 0.25,
                 delai_payouts_sec: float = DELAI_PAYOUTS_SEC,
                 delai_authentification_sec: float | None = None):
        if not demo:
            log.warning(
                "Compte RÉEL demandé. Cette bibliothèque est non officielle et "
                "son usage viole probablement les conditions du broker : "
                "utilisez un compte démo dédié."
            )
        self.demo = demo
        self._ssid = ssid
        self.period_sec = period_sec
        self.intervalle = intervalle_lecture_sec
        self.delai_payouts_sec = delai_payouts_sec
        #: `None` = le defaut du module, resolu a l'APPEL. Le figer dans la
        #: signature le rendrait impatchable, et les tests attendraient
        #: vingt secondes par connexion.
        self.delai_authentification_sec = delai_authentification_sec
        self._client = None
        self._url_demandee: str | None = None
        self._globals = None
        self._souscrites: List[str] = []
        self._vus: dict[str, int] = {}
        self._unite: str | None = None   # "sec" ou "ms", détectée au 1er tick
        self._decalage_sec: int | None = None    # horloge broker - UTC vrai
        self._rejets_consecutifs = 0
        self._threads_au_repos: int | None = None
        self._prochaine_verif_horloge = 0.0
        self._boucle: asyncio.AbstractEventLoop | None = None

    # --- connexion ----------------------------------------------------------

    def connect(self) -> None:
        # Import différé : `maxprofit` doit rester installable et testable sans
        # pandas ni pywebview, qui n'ont rien à faire dans le noyau ni dans le
        # backtest. Seul ce chemin d'exécution en a besoin.
        try:
            from pocketoptionapi import global_value
            from pocketoptionapi.stable_api import PocketOption
        except ImportError as erreur:
            # Deux causes distinctes, et le message doit permettre de les
            # distinguer : soit la bibliothèque manque, soit elle est là mais
            # une de ses dépendances ne s'importe pas. `stable_api` fait
            # `import webview` au niveau module ; dans un conteneur sans
            # bibliothèques graphiques, c'est CET import qui échoue, alors même
            # que le SSID vient de l'environnement et qu'aucune fenêtre ne
            # serait jamais ouverte.
            raise SourceIndisponible(
                f"Import de PocketOptionAPI-v2 impossible : {erreur}. "
                f"Si la bibliothèque manque : pip install -e '.[pocketoption]'. "
                f"  - si c'est 'webview' ou une autre dépendance qui échoue, "
                f"c'est un problème d'image : elle est importée au niveau "
                f"module même quand le SSID vient de l'environnement."
            ) from None

        self._globals = global_value
        ssid = resoudre_ssid(self.demo, self._ssid)

        if ssid is None:
            # Le SSID est OBLIGATOIRE, y compris en session interactive.
            #
            # La bibliothèque sait ouvrir une fenêtre de connexion quand il
            # manque, mais ce chemin se bloque indéfiniment : son `read_cookies`
            # exige sept cookies simultanés, dont six traceurs tiers (Snapchat,
            # TikTok, Twitter, AppsFlyer). S'il en manque un, la boucle renonce
            # au bout de 250 s SANS fermer la fenêtre, et `webview.start()` ne
            # rend jamais la main. Le processus reste figé, sans un message.
            #
            # Un blocage silencieux est le pire mode de défaillance possible
            # pour un collecteur : on le croit en train de travailler. On refuse
            # donc d'emprunter ce chemin, et la capture du SSID est un geste
            # explicite, fait une fois, par un outil dédié.
            # `SessionExpiree`, pas `SourceIndisponible` : l'absence de jeton
            # est une erreur de CONFIGURATION, pas une panne passagère du
            # broker. Traitée comme passagère, elle faisait boucler le
            # collecteur avec un backoff croissant — et pire, elle inscrivait
            # des « échecs de connexion » au compte du broker, qui se retrouvait
            # mis en pénitence pour un fichier manquant chez nous.
            raise SessionExpiree(
                f"Aucun SSID. Lancez outils/capturer_ssid.py une fois : il "
                f"l'enregistre dans {chemin_session()} et tout le reste le "
                f"relira de là, sans copier-coller. En hébergement, passez "
                f"plutôt par {ENV_SSID}. La connexion par fenêtre intégrée de "
                f"la bibliothèque n'est pas utilisée : elle se bloque sans "
                f"message quand un cookie de traceur manque."
            )

        if self._client is not None:
            # NE PAS créer un second client. Son thread tourne sur une boucle
            # `run_forever()` que `disconnect()` n'arrête pas — il vise une
            # autre boucle — et cette boucle RECONNECTE toute seule. En ouvrir
            # un deuxième n'ajouterait donc pas une connexion : cela ajouterait
            # un concurrent, puis un troisième, jusqu'à ce que le broker cesse
            # de répondre à tout le monde.
            #
            # On attend simplement que le client existant se rétablisse. C'est
            # le contraire de l'intuition — ne rien faire est ici l'action utile.
            self._attendre_retablissement()
            return

        if self._threads_au_repos is None:
            self._threads_au_repos = threading.active_count()

        # AVANT d'ouvrir quoi que ce soit : un jeton qui ne peut pas
        # authentifier ne doit pas donner lieu à une connexion qui aura l'air
        # de marcher.
        verifier_ssid(ssid)

        self._installer_boucle_asyncio()
        self._connecter_en_essayant(ssid)

    def _connecter_en_essayant(self, ssid: str) -> None:
        """Essaie les points d'accès l'un après l'autre, et lève si aucun ne
        répond — en disant lesquels ont été tentés.

        Sans cette boucle, une seule adresse injoignable arrêtait tout : la
        bibliothèque n'en connaît qu'une par type de compte, et rien ne
        cherchait ailleurs.
        """
        from pocketoptionapi.stable_api import PocketOption

        installer_connexion_maitrisee()
        adresses = points_d_acces(self.demo)
        echecs: list[str] = []
        for rang, nom in enumerate(adresses):
            self._url_demandee = _forcer_region(self.demo, nom)
            try:
                self._client = PocketOption(demo=self.demo, ssid=ssid)
                preparer_client(self._client)
                self._client.connect()
                self._verifier_point_d_acces()
                self._attendre_le_socket()
                # ⚠ UNE ADRESSE QUI OUVRE SANS AUTHENTIFIER EST UN ÉCHEC DE
                # CETTE ADRESSE.
                #
                # Les deux adresses démo ne sont pas équivalentes :
                # `try-demo-eu` ouvre le socket et sert le catalogue — qui est
                # public — sans authentifier la session. S'y résigner donnerait
                # une collecte connectée qui ne recevra jamais un tick.
                #
                # On ne lève QUE s'il reste une adresse à essayer. Sur la
                # dernière, on garde le comportement d'origine : avertir sans
                # tuer, parce que le solde peut tarder et qu'arrêter une
                # collecte valide sur un signal indirect serait pire que le mal.
                if rang + 1 < len(adresses) and not self._authentifie_a_temps():
                    raise SourceIndisponible(
                        "socket ouvert mais session non authentifiée — le "
                        "catalogue est public, cette adresse ne sert à rien")
            except (SourceIndisponible, BrokerInjoignable) as erreur:
                echecs.append(f"{nom} ({type(erreur).__name__}: {erreur})")
                log.warning("Point d'accès %s injoignable (%d/%d) : %s",
                            nom, rang + 1, len(adresses), erreur)
                self._fermer_sans_bruit()
                continue
            if rang:
                log.warning(
                    "Connecté par le point d'accès de repli %s après %d "
                    "échec(s). Le premier de la liste ne répondait pas.",
                    nom, rang)
            return
        raise SourceIndisponible(
            "Aucun point d'accès n'a répondu. Tentés : "
            + " | ".join(echecs or ["aucun"]))

    def _fermer_sans_bruit(self) -> None:
        """Referme un client à moitié ouvert. Ne lève jamais : on est déjà en
        train de traiter un échec, et une seconde erreur masquerait la
        première."""
        client, self._client = self._client, None
        if client is not None:
            abandonner_client(client)

    def _attendre_le_socket(self) -> None:
        """Attend que le socket s'ouvre et que le catalogue arrive.

        Extrait de `connect()` pour que `_connecter_en_essayant` puisse le
        rejouer sur un autre point d'accès : un socket qui n'ouvre pas est
        exactement le cas où il faut changer d'adresse, et il ne se
        distinguait pas d'une panne générale tant que tout tenait dans une
        seule méthode.
        """
        limite = time.monotonic() + DELAI_CONNEXION_SEC
        while time.monotonic() < limite:
            ouvert, erreur = etat_du_socket(self._client, self._globals)
            if erreur:
                raise SourceIndisponible(
                    f"Erreur WebSocket à la connexion : {erreur}")
            if ouvert:
                log.info("Socket ouvert (démo=%s). Attente du catalogue des "
                         "actifs...", self.demo)
                self._vus.clear()
                # Le décalage mesuré est CONSERVÉ. Le remettre à zéro obligeait
                # à recalibrer immédiatement, or juste après une reconnexion le
                # seul horodatage disponible vient du tampon rejoué : le plus
                # ancien, vieux de plusieurs minutes. Mesuré en production, un
                # résidu de -136 s a fait lever `HorlogeIncoherente` et tué la
                # collecte alors que rien n'était incohérent.
                #
                # Un changement d'heure côté broker reste détecté : la
                # re-vérification périodique tourne toutes les cinq minutes, et
                # elle, sur un tick récent.
                self._prochaine_verif_horloge = (
                    time.monotonic() + INTERVALLE_VERIF_HORLOGE_SEC)
                # « Connecté » ne suffit pas : sans le catalogue des actifs, la
                # source ne sait rien faire. On attend donc ici plutôt que de
                # laisser le premier appel échouer.
                paires = self._paires_brutes(self.delai_payouts_sec)
                log.info("Connecté (démo=%s), %d actifs au catalogue.",
                         self.demo, len(paires))
                # Le catalogue ne prouve rien : il est public. C'est le solde
                # qui distingue une session authentifiée d'une session qui ne
                # recevra jamais un tick.
                self._signaler_si_non_authentifie()
                self._verifier_fuite_de_threads()
                return
            time.sleep(0.5)

        raise BrokerInjoignable(
            f"Aucune connexion au broker après {DELAI_CONNEXION_SEC} s, dès la "
            f"première tentative de ce processus.\n"
            f"\n"
            f"Si le journal montre « timed out during opening handshake » à "
            f"chaque essai, ce n'est pas le jeton : c'est l'adresse. Les "
            f"courtiers bloquent les plages des hébergeurs, et la même "
            f"configuration fonctionne depuis une connexion résidentielle.\n"
            f"\n"
            f"Pour trancher en une minute, lancez depuis chez vous :\n"
            f"    outils/diagnostic_pocketoption.py --duree 25\n"
            f"Si cela marche là et pas ici, aucun changement de code n'y fera "
            f"rien.\n"
            f"\n"
            f"Autres causes possibles, moins probables : SSID expiré "
            f"(recapturez-le), ou panne du broker."
        )

    def _installer_boucle_asyncio(self) -> None:
        """Délègue à `installer_boucle_asyncio`, qui porte le raisonnement."""
        self._boucle = installer_boucle_asyncio(self._boucle)

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.disconnect()
            except Exception as erreur:      # noqa: BLE001 - fermeture au mieux
                log.debug("Fermeture imparfaite : %s", erreur)
            # `self._client` n'est PAS remis à None : son thread survit de toute
            # façon, et l'oublier ferait croire à `connect()` qu'aucun client
            # n'existe — il en ouvrirait un second, ce que tout ce mécanisme
            # cherche à empêcher.
        if self._boucle is not None and not self._boucle.is_closed():
            # La boucle que NOUS avons installée. Ne pas la fermer laisserait un
            # descripteur ouvert à chaque reconnexion du collecteur, et il y en a
            # une par coupure réseau sur quatorze jours.
            self._boucle.close()
            self._boucle = None

    # --- paires -------------------------------------------------------------

    def _paires_brutes(self, delai_sec: float) -> dict:
        """Attend que le relevé de payouts soit disponible.

        L'ouverture du socket et l'arrivée des données de payout sont deux
        événements DISTINCTS : le serveur pousse le catalogue des actifs peu
        après la poignée de main, de façon asynchrone. Entre les deux,
        `GetPayoutData()` renvoie None, `json.loads(None)` lève, et le bare
        `except` de `GetPairs()` transforme cela en None.

        Sans cette attente, le collecteur interroge trop tôt à chaque démarrage
        et conclut que le broker est en panne. Comme il redémarre avec backoff,
        il ne dépasserait jamais cette étape : une course perdue au démarrage
        deviendrait une panne permanente.
        """
        limite = time.monotonic() + delai_sec
        while True:
            self._verifier_connexion()
            brut = self._client.GetPairs()
            if brut:
                return brut
            if time.monotonic() >= limite:
                raise SessionExpiree(
                    f"Socket connecté mais aucune donnée de payout après "
                    f"{delai_sec:.0f} s. Le serveur accepte la poignée de main "
                    f"et refuse les données : le SSID est expiré. Recapturez-le "
                    f"avec outils/capturer_ssid.py, ou envoyez-en un nouveau au "
                    f"bot Telegram avec /ssid."
                )
            time.sleep(0.5)

    def list_pairs(self) -> List[PairInfo]:
        """TOUTES les paires, ouvertes ou non, avec leur payout brut.

        Le filtrage par payout minimal appartient au collecteur : on veut
        l'historique COMPLET en base pour pouvoir rejouer l'éligibilité telle
        qu'elle était à l'instant T (§2.3).
        """
        self._verifier_connexion()
        brut = self._paires_brutes(self.delai_payouts_sec)

        paires: List[PairInfo] = []
        for nom, info in brut.items():
            try:
                paires.append(PairInfo(
                    name=str(nom),
                    is_open=bool(info["active"]),
                    payout_pct=int(info["payout"]),
                ))
            except (KeyError, TypeError, ValueError, BotError) as erreur:
                # Une paire mal formée n'invalide pas le relevé, mais elle est
                # signalée : si le format change, on veut le voir tout de suite
                # plutôt que de collecter un historique incomplet en silence.
                log.warning("Paire ignorée (%s) : %r", erreur, {nom: info})
        if not paires:
            raise SourceIndisponible(
                f"Aucune paire exploitable dans {len(brut)} entrées : le format "
                f"de la bibliothèque a probablement changé."
            )
        return paires

    def subscribe(self, pairs: Sequence[str]) -> None:
        """Un `changeSymbol` par paire, espacés.

        Les envoyer en rafale ressemble à tout sauf à un navigateur : dans
        l'interface web, ce message signifie « l'utilisateur vient de changer de
        graphique ». Huit en une milliseconde, et le serveur ferme le socket
        deux secondes plus tard — c'est ce qu'on a mesuré en production, et ça
        laissait la collecte connectée, abonnée à rien, et muette.
        """
        self._verifier_connexion()
        self._souscrites = list(pairs)
        for rang, nom in enumerate(self._souscrites):
            if rang:
                time.sleep(DELAI_ENTRE_ABONNEMENTS_SEC)
            # Comme le navigateur (relevé le 29/11) : `subfor` juste avant
            # `changeSymbol`. C'est lui qui fait pousser le sentiment des
            # traders (`chafor`) pour la paire. Sans effet sur les ticks.
            try:
                self._client.api.send_websocket_request(
                    "subfor", ["subfor", nom])
            except Exception:                            # noqa: BLE001
                log.debug("subfor %s non envoyé", nom, exc_info=True)
            self._client.change_symbol(nom, self.period_sec)
        # Contrôler APRÈS : si le socket est tombé pendant l'abonnement, mieux
        # vaut lever ici que se croire abonné et attendre des ticks qui ne
        # viendront jamais.
        self._verifier_connexion()
        log.info("Abonné à %d paire(s).", len(self._souscrites))

    # --- flux ---------------------------------------------------------------

    def stream(self) -> Iterator[Tick | None]:
        """Générateur bloquant. LÈVE en cas de perte de connexion.

        Cède `None` quand aucun tick n'est disponible, pour rendre la main au
        collecteur sans lui faire croire que le flux est terminé.

        La bibliothèque n'offre aucun callback : elle empile les ticks dans
        `global_value.pairs[nom]['ticks']` depuis son propre thread. On draine
        ce tampon à intervalle régulier.
        """
        while True:
            self._verifier_connexion()
            produit = False
            for nom in self._souscrites:
                for tick in self._drainer(nom):
                    produit = True
                    yield tick
            if not produit:
                time.sleep(self.intervalle)
                # `None` = « rien pour l'instant ». Sans ce signal, le
                # collecteur reste bloque ici et ses taches periodiques ne
                # tournent plus : ni battement de coeur, ni synchronisation,
                # ni la moindre requete sur la base -- dont le flux distant
                # finit par etre jete pour inactivite.
                yield None

    def _drainer(self, nom: str) -> Iterator[Tick]:
        tampon = self._client.GetTicks(nom)
        if not tampon:
            return

        # `tampon` est la liste vive de la bibliothèque, alimentée par le thread
        # WebSocket. On en lit la longueur une fois, puis on ne regarde que
        # cette tranche : un `append` concurrent ajoute APRÈS, donc ne peut ni
        # décaler ni faire disparaître ce qu'on lit.
        vus = self._vus.get(nom, 0)
        fin = len(tampon)
        if fin < vus:
            # La bibliotheque ne se contente pas d'empiler : elle REMPLACE la
            # liste par une neuve quand elle recharge l'historique d'un actif
            # (`global_value.pairs[actif] = {'ticks': ...}`). Notre position de
            # lecture pointe alors au-dela de la fin, et `fin <= vus` nous
            # ferait ignorer ce tampon POUR TOUJOURS -- muets sans une erreur.
            # Les ecritures etant idempotentes sur (pair, ts_ms), tout relire
            # depuis le debut ne coute qu'une insertion ignoree.
            log.info("Tampon de %s remplace (%d -> %d) : relecture complete.",
                     nom, vus, fin)
            vus = 0
            OBSERVATION.remplace(nom)
        if fin <= vus:
            return
        # Diagnostic du 31/10 : ce que l'adaptateur lit, compté sans rien
        # retirer du tampon.
        OBSERVATION.lus(nom, fin - vus)

        tranche = tampon[vus:fin]
        self._caler_sur_le_plus_recent(tranche)
        for brut in tranche:
            tick = self._vers_tick(nom, brut)
            if tick is not None:
                yield tick
        self._vus[nom] = fin

        if fin >= SEUIL_COMPACTAGE:
            # La bibliothèque n'purge jamais ce tampon : sans cela, la mémoire
            # croît indéfiniment sur un collecteur qui tourne quatorze jours.
            # `del` d'une tranche s'exécute sans céder le GIL, donc aucun tick
            # ajouté entre-temps n'est perdu — on ne supprime que ce qu'on a lu.
            del tampon[:fin]
            self._vus[nom] = 0

    def authentifie(self) -> bool | None:
        """Le broker a-t-il reconnu le compte ? `None` si on ne sait pas.

        Le solde est le seul signal disponible : il n'arrive qu'après
        authentification, alors que le catalogue des actifs est diffusé à tout
        le monde. C'est ce qui rendait la panne indétectable — 183 actifs
        reçus, tout avait l'air normal, et rien n'était authentifié.

        On distingue « pas authentifié » de « pas encore » : juste après
        l'ouverture du socket, l'absence de solde ne prouve rien.
        """
        if self._client is None:
            return None
        vu = getattr(self._globals, "balance_updated", None)
        solde = getattr(self._globals, "balance", None)
        if vu or solde is not None:
            return True
        return False

    def _authentifie_a_temps(self) -> bool:
        """Le solde arrive-t-il dans le délai imparti ?

        Extrait pour que la cascade de points d'accès puisse s'en servir sans
        dupliquer le délai : deux implémentations de la même attente
        divergeraient, et celle-ci décide si l'on change d'adresse.
        """
        delai = (DELAI_AUTHENTIFICATION_SEC
                 if self.delai_authentification_sec is None
                 else self.delai_authentification_sec)
        limite = time.monotonic() + delai
        while True:
            if self.authentifie():
                return True
            if time.monotonic() >= limite:
                return False
            time.sleep(0.5)

    def _signaler_si_non_authentifie(self) -> None:
        """Le dire fort, une fois, au moment où c'est constatable.

        Pas une exception : le solde peut tarder, et tuer une collecte valide
        sur un signal indirect serait pire que le mal. Mais un avertissement au
        journal et un champ dans `/diag` valent mieux que le silence total qui
        a coûté trois jours.
        """
        delai = (DELAI_AUTHENTIFICATION_SEC
                 if self.delai_authentification_sec is None
                 else self.delai_authentification_sec)
        limite = time.monotonic() + delai
        while True:
            if self.authentifie():
                log.info("Compte authentifié par le broker.")
                return
            if time.monotonic() >= limite:
                break
            time.sleep(0.5)
        log.warning(
            "AUCUN SOLDE reçu après %g s : la session n'est probablement PAS "
            "authentifiée. Le catalogue des actifs est public, il arrive même "
            "sans compte valide — mais aucun tick ne sera diffusé. Recapturez "
            "le jeton avec outils/capturer_ssid.py.",
            delai,
        )

    def _verifier_point_d_acces(self) -> None:
        """Vérifier qu'on parle bien là où on a demandé.

        Sans ce contrôle, une substitution ratée est indiscernable d'une
        substitution réussie : le journal dit « point d'accès forcé », `/diag`
        affiche le nom demandé, et la connexion part quand même à l'ancienne
        adresse. C'est exactement ce qui est arrivé, et ça a coûté un aller-
        retour de plus.
        """
        if self._url_demandee is None:
            return
        try:
            reelle = self._client.api.websocket_client.url
        except Exception:                                # noqa: BLE001
            return
        if reelle and reelle != self._url_demandee:
            log.warning(
                "Point d'accès demandé NON appliqué : connecté à %s au lieu de "
                "%s. La substitution n'a pas pris.", reelle, self._url_demandee,
            )

    def diagnostic(self) -> dict:
        """Ce que la BIBLIOTHEQUE a reellement recu, sans interpretation.

        Quand la collecte est connectee, abonnee et muette, une seule question
        compte : le tampon de la bibliotheque se remplit-il ? S'il se remplit,
        la panne est chez nous, dans le drainage. S'il reste vide, le broker
        n'envoie rien et aucune correction de notre cote n'y changera quoi que
        ce soit.

        Sans cette mesure on ne peut que supposer, et l'on a deja perdu
        plusieurs jours a supposer.
        """
        etat: dict = {
            "souscrites": list(self._souscrites),
            "region": os.environ.get(ENV_REGION, "").strip().upper() or "défaut",
            "url": None,
            "url_demandee": self._url_demandee,
            "connecte": None,
            "authentifie": None,
            "actifs_au_catalogue": None,
            "tampons": {},
            "cles_bibliotheque": None,
        }
        if self._client is None:
            return etat
        etat["authentifie"] = self.authentifie()
        try:
            etat["connecte"] = bool(etat_du_socket(self._client, self._globals)[0])
        except Exception as erreur:                      # noqa: BLE001
            etat["connecte"] = f"illisible : {erreur}"
        try:
            # L'URL réellement retenue par la boucle de connexion : la seule
            # preuve de l'endroit auquel on parle, plutôt que de celui qu'on
            # croit avoir demandé.
            etat["url"] = self._client.api.websocket_client.url
        except Exception:                                # noqa: BLE001
            pass

        from pocketoptionapi import global_value

        paires = getattr(global_value, "pairs", None)
        if isinstance(paires, dict):
            etat["cles_bibliotheque"] = len(paires)
            for nom in self._souscrites:
                entree = paires.get(nom) or {}
                etat["tampons"][nom] = {
                    "ticks": len(entree.get("ticks") or ()),
                    "history": len(entree.get("history") or ()),
                    "lus": self._vus.get(nom, 0),
                }
        return etat

    def _caler_sur_le_plus_recent(self, bruts) -> None:
        """Régler l'horloge sur l'horodatage le plus récent du lot.

        Le calage se faisait sur le premier tick converti. Après une
        reconnexion, on rejoue le tampon depuis le début : ce premier tick a
        plusieurs minutes, et la mesure du décalage s'en trouvait faussée
        d'autant. En production, un résidu de -136 s a tué la collecte.

        On ne duplique pas la conversion : on appelle `_vers_ms` sur la valeur
        la plus récente, ce qui déclenche détection d'unité et calage. Les
        appels suivants du lot rendent la main tout de suite, la re-vérification
        étant planifiée.
        """
        recent = None
        for brut in bruts:
            try:
                valeur = float(brut["time"])
            except (KeyError, TypeError, ValueError):
                continue
            if recent is None or valeur > recent:
                recent = valeur
        if recent is None:
            return
        try:
            self._vers_ms(recent)
        except BotError:
            # Laisser la conversion normale relever l'erreur, avec le tick
            # fautif en main : ici on n'aurait qu'un nombre nu à montrer.
            pass

    def _vers_tick(self, nom: str, brut) -> Tick | None:
        try:
            instant, prix = brut["time"], float(brut["price"])
        except (KeyError, TypeError, ValueError) as erreur:
            log.warning("Tick illisible sur %s (%s) : %r", nom, erreur, brut)
            return None
        try:
            tick = Tick(pair=nom, ts_ms=self._vers_ms(instant), price=prix)
        except HorlogeIncoherente:
            # Ne se rattrape pas : elle concerne TOUS les ticks. La laisser
            # remonter arrête le collecteur bruyamment, au lieu de le laisser
            # tourner à vide en n'écrivant que des avertissements.
            raise
        except BotError as erreur:
            log.warning("Tick rejeté sur %s : %s", nom, erreur)
            self._rejets_consecutifs += 1
            if self._rejets_consecutifs >= REJETS_AVANT_ALERTE:
                raise SourceIndisponible(
                    f"{self._rejets_consecutifs} ticks consécutifs rejetés. "
                    f"Le format du flux a probablement changé : le collecteur "
                    f"tournerait sans rien enregistrer. Dernière erreur : "
                    f"{erreur}"
                ) from None
            return None
        self._rejets_consecutifs = 0
        self._threads_au_repos: int | None = None
        return tick

    def _vers_ms(self, brut) -> int:
        """Horodatage serveur -> millisecondes UTC VRAI.

        Deux corrections, toutes deux mesurées et non supposées :

        1. L'UNITÉ. Les deux plages plausibles sont disjointes d'un facteur
           1000, ce qui rend la détection non ambiguë. Mémorisée au premier
           tick ; si elle change ensuite, deux sources se mélangent et cela lève.

        2. LE FUSEAU. Pocket Option n'envoie pas de l'UTC : son horloge serveur
           est décalée (+2 h à la mesure). Rien ne le signale — l'horodatage
           reste un epoch parfaitement plausible, simplement faux de deux
           heures. `ensure_ms` ne peut pas l'attraper.

        Pourquoi ce n'est pas cosmétique. Le collecteur horodate `payouts` et
        `uptime` avec l'horloge SYSTÈME, donc en vrai UTC. Si les ticks
        portaient l'heure du broker, la jointure du §2.3 irait chercher, pour
        un trade donné, un payout relevé jusqu'à deux heures APRÈS — du
        look-ahead sur les payouts, exactement le biais que ce paragraphe
        interdit. La détection des trous d'`uptime` serait décalée d'autant.
        """
        valeur = float(brut)

        if MIN_PLAUSIBLE_SEC <= valeur <= MAX_PLAUSIBLE_SEC:
            unite = "sec"
        elif MIN_PLAUSIBLE_MS <= valeur <= MAX_PLAUSIBLE_MS:
            unite = "ms"
        else:
            raise BotError(
                f"Horodatage {brut!r} hors de toute plage plausible : ni "
                f"secondes ni millisecondes epoch entre 2000 et 2100."
            )

        if self._unite is None:
            self._unite = unite
            log.info(
                "Horodatages du broker détectés en %s (exemple : %r). "
                "Résolution sous-la-seconde : %s.",
                unite, brut, "oui" if valeur != int(valeur) else "NON",
            )
            if unite == "sec" and valeur == int(valeur):
                log.warning(
                    "Les horodatages sont en secondes ENTIÈRES. Plusieurs ticks "
                    "d'une même seconde partageront la clé (pair, ts_ms) et un "
                    "seul survivra : le tick_count des bougies sera sous-évalué "
                    "et le critère de qualité du §2.4 trop sévère."
                )
        elif self._unite != unite:
            raise BotError(
                f"L'unité des horodatages est passée de {self._unite} à {unite} "
                f"(valeur {brut!r}). Deux sources se mélangent."
            )

        secondes = valeur if unite == "sec" else valeur / 1000
        self._caler_horloge(secondes)
        return round((secondes - self._decalage_sec) * 1000)

    def _caler_horloge(self, secondes_broker: float) -> None:
        """Mesure le décalage entre l'horloge du broker et l'UTC vrai.

        Le décalage est arrondi à l'heure ENTIÈRE. C'est ce qui rend la mesure
        robuste : un fuseau est un nombre entier d'heures (ou de demi-heures,
        qu'on refuserait ici), tandis que la latence réseau et la dérive du
        poste se comptent en secondes. Arrondir évite d'inscrire dans les
        données le hasard du premier tick reçu.

        Si le résidu dépasse la tolérance, on refuse : soit l'horloge du poste
        est fausse, soit le broker fait autre chose que ce qu'on croit. Dans les
        deux cas, écrire quand même produirait un historique décalé dont rien
        ne signalerait l'erreur — quatorze jours plus tard, il serait trop tard.
        """
        maintenant = time.monotonic()
        if self._decalage_sec is not None and maintenant < self._prochaine_verif_horloge:
            return

        ecart = secondes_broker - time.time()
        heures = round(ecart / 3600)
        residu = ecart - heures * 3600

        if abs(heures) > DECALAGE_MAX_HEURES:
            raise HorlogeIncoherente(
                f"Décalage d'horloge de {heures:+d} h : impossible. Le fuseau "
                f"le plus extrême est UTC+14. Un tel écart signifie une horloge "
                f"fausse, un horodatage périmé rejoué, ou un champ mal "
                f"interprété — pas un fuseau. Horodatage reçu : "
                f"{secondes_broker:.3f}."
            )

        # Le SIGNE du résidu compte, et le traiter en valeur absolue a tué la
        # collecte trois fois de suite.
        #
        # Résidu NÉGATIF : l'horodatage est plus ancien que l'instant présent.
        # C'est le cas normal d'un tampon rejoué après reconnexion — les ticks
        # ont plusieurs minutes, et c'est précisément pour ça qu'on les rejoue.
        # Rien n'y est incohérent, et l'arrondi à l'heure entière n'en souffre
        # pas : dix minutes de retard ne pèsent que 0,16 h.
        #
        # Résidu POSITIF : le broker daterait ses ticks du FUTUR. Celui-là ne
        # s'explique par aucun retard, et le laisser passer inscrirait dans la
        # base des données antidatées — du look-ahead que le §2 interdit.
        if residu > TOLERANCE_HORLOGE_SEC:
            raise HorlogeIncoherente(
                f"Horodatage dans le FUTUR : le broker est à {ecart:+.0f} s de "
                f"l'UTC de ce poste, soit {heures:+d} h et {residu:+.0f} s de "
                f"résidu positif. Aucun retard réseau n'explique un tick à "
                f"venir ; écrire cela produirait des données antidatées. "
                f"Vérifiez la synchronisation horaire avant de collecter."
            )
        if residu < -TOLERANCE_HORLOGE_SEC:
            log.info(
                "Horodatage en retard de %.0f s sur l'heure courante : tampon "
                "rejoué après coupure. Décalage retenu : %+d h.",
                -residu, heures,
            )

        nouveau = heures * 3600
        if self._decalage_sec is None:
            self._decalage_sec = nouveau
            if nouveau:
                log.warning(
                    "L'horloge du broker est décalée de %+d h par rapport à "
                    "l'UTC (résidu %+.1f s). Les horodatages sont ramenés en "
                    "UTC vrai avant enregistrement : sans cela, la jointure des "
                    "payouts (§2.3) irait chercher des relevés postérieurs au "
                    "trade.", heures, residu,
                )
            else:
                log.info("Horloge du broker alignée sur l'UTC (résidu %+.1f s).",
                         residu)
        elif nouveau != self._decalage_sec:
            log.warning(
                "Le décalage d'horloge du broker est passé de %+d h à %+d h. "
                "Probable changement d'heure côté serveur. Les ticks suivants "
                "sont corrigés avec la nouvelle valeur.",
                self._decalage_sec // 3600, heures,
            )
            self._decalage_sec = nouveau

        self._prochaine_verif_horloge = maintenant + INTERVALLE_VERIF_HORLOGE_SEC

    def _attendre_retablissement(self) -> None:
        """Attend que le client existant retrouve le broker.

        La bibliothèque reconnecte d'elle-même dans son thread. Notre travail se
        borne donc à patienter et à constater — pas à ouvrir une connexion de
        plus, qui se disputerait le broker avec la précédente.

        Passé le budget, on lève une erreur FATALE plutôt que de boucler : à ce
        stade seul un processus neuf peut repartir sur des bases saines, et
        l'hébergeur sait relancer un processus.
        """
        log.info("Coupure : attente du rétablissement (le client reconnecte "
                 "de lui-même, aucun second client n'est ouvert).")
        limite = time.monotonic() + DELAI_RETABLISSEMENT_SEC

        while time.monotonic() < limite:
            # Le drapeau d'erreur est consommé : il reflète la tentative
            # précédente, pas l'état courant, et le laisser ferait échouer
            # toutes les vérifications suivantes.
            self._globals.check_websocket_if_error = False
            if etat_du_socket(self._client, self._globals)[0]:
                paires = self._paires_brutes(self.delai_payouts_sec)
                log.info("Rétabli (%d actifs au catalogue).", len(paires))
                self._vus.clear()
                self._decalage_sec = None
                self._prochaine_verif_horloge = 0.0
                return
            time.sleep(2.0)

        raise RedemarrageRequis(
            f"Toujours pas de connexion au broker après "
            f"{DELAI_RETABLISSEMENT_SEC} s d'attente. Ouvrir un second client "
            f"n'y changerait rien : la bibliothèque ne sait pas arrêter le "
            f"thread du premier, qui continuerait d'appeler le broker en "
            f"parallèle jusqu'à ce qu'il ne réponde plus à personne. Le "
            f"processus s'arrête ; l'hébergeur le relancera propre."
        )

    def _verifier_fuite_de_threads(self) -> None:
        """Signale l'accumulation de threads WebSocket.

        On ne peut pas l'empêcher depuis l'extérieur : la bibliothèque ne garde
        pas de référence sur le thread qu'elle démarre, et son `disconnect()`
        échoue à le rejoindre (« 'NoneType' object has no attribute 'join' »).
        Fermer avant de rouvrir limite la casse ; ce contrôle rend le reste
        visible plutôt que de le laisser ronger la mémoire en silence.

        Le risque n'est pas seulement la mémoire : `PocketOptionAPI.connect()`
        se termine par une attente active (`while True` avec `except: pass`) du
        premier horodatage serveur. Un thread resté bloqué là consomme un coeur
        entier — sur une petite instance hébergée, deux suffisent à tout figer.
        """
        if self._threads_au_repos is None:
            return
        croissance = threading.active_count() - self._threads_au_repos
        if croissance >= CROISSANCE_THREADS_SUSPECTE:
            log.warning(
                "%d threads de plus qu'au démarrage. La bibliothèque n'arrête "
                "pas ses threads WebSocket à la déconnexion ; certains attendent "
                "activement et consomment du CPU. Si cela continue de croître, "
                "redémarrez le processus — l'hébergeur le fera de toute façon "
                "quand la sonde /health passera au rouge.", croissance,
            )

    @property
    def decalage_horloge_heures(self) -> float | None:
        """Décalage mesuré, en heures. `None` tant qu'aucun tick n'est arrivé."""
        return None if self._decalage_sec is None else self._decalage_sec / 3600

    # --- santé --------------------------------------------------------------

    def _verifier_connexion(self) -> None:
        if self._client is None:
            raise SourceIndisponible("connect() n'a pas été appelé")
        if self._globals.check_websocket_if_error:
            raison = self._globals.websocket_error_reason
            self._globals.check_websocket_if_error = False
            raise SourceIndisponible(f"Erreur WebSocket : {raison}")
        if not etat_du_socket(self._client, self._globals)[0]:
            raise SourceIndisponible("Socket fermé par le broker")
