"""
Point d'entrée du processus hébergé.

    python -m maxprofit.hosting.service --source sim --min-payout 92

Ce qui tourne 24 h/24 aujourd'hui, c'est le COLLECTEUR — pas un bot Telegram.
L'étape 2 de la spec §4 demande quatorze jours de données continues avec moins
de 5 % de bougies écartées, et c'est le seul travail en cours qui ait besoin
d'un hébergement permanent. Le bot Telegram est l'étape 8, conditionnée par une
étape 7 concluante ; l'héberger maintenant reviendrait à payer un serveur pour
diffuser des signaux dont rien n'établit qu'ils valent mieux que le hasard.

Structure du processus :

    thread principal  ->  boucle asyncio  ->  serveur HTTP (sonde /health)
    thread secondaire ->  collecteur (boucle bloquante, sockets, sqlite)

Le collecteur est synchrone : il dort, il lit un générateur bloquant, il écrit
en base. Le réécrire en asynchrone pour le faire cohabiter avec aiohttp serait
une réécriture profonde d'un code qui marche, au bénéfice d'un serveur HTTP qui
sert trois requêtes par heure. Un thread coûte moins cher et isole mieux : une
exception dans le collecteur ne peut pas emporter le serveur, et la sonde reste
capable de signaler la panne — ce qui est précisément son rôle.

Chaque thread a SA connexion SQLite (le collecteur en écriture, la sonde en
lecture seule) : un objet `sqlite3.Connection` n'est pas partageable entre
threads, et le mode WAL rend la lecture concurrente sans verrou.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import functools
import logging
import os
import signal
import sys
import threading
from pathlib import Path

import aiohttp

from maxprofit.collect.collector import BOUGIES_ECRITES, build_config
from maxprofit.collect.sources import PocketOptionSource, SimulatedSource
from maxprofit.core import memoire
from maxprofit.core.config import charger_env_local
from maxprofit.core.errors import BotError
from maxprofit.hosting.health import EtatCollecte, start_http_server
from maxprofit.hosting.operateurs import Annuaire, DepotBase, chemin_annuaire
from maxprofit.hosting import remplacement
from maxprofit.hosting import version as version_deployee
from maxprofit.store import postgres
from maxprofit.collect.pocketoption import resoudre_ssid
from maxprofit.hosting.course import (
    SuperviseurCourse, course_activee, date_de_depart)
from maxprofit.hosting.superviseur import Superviseur
from maxprofit.live.plan_demo import (
    UNIVERS_PRE_INSCRIT, audit, bilan, decision, demander_reprise, echeances,
    entrees, experiences, fabriquer_course, laboratoire, lecons, potentiel,
    protocole, rapatrier, reference8, series, simples, simulation, stabilite,
    strict, ticks)
from maxprofit.hosting.pilotage import (
    Pilote, alerte_sans_configuration, consigne_de_la_base, gouverne,
    reglage_lance)
from maxprofit.hosting.rotation import ARRET_FORCE_SEC, CODE_BASCULE, Rotation
from maxprofit.hosting.telegram import BotExploitation, ClientTelegram

ENV_TELEGRAM_JETON = "TELEGRAM_BOT_TOKEN"
ENV_TELEGRAM_CHAT = "TELEGRAM_CHAT_ID"     # facultatif, historique
ENV_CODE_ADMIN = "TELEGRAM_ACCESS_CODE"

log = logging.getLogger("hosting.service")

#: Au-delà, le serveur interrompt une requête des diagnostics en lecture
#: seule (passe de sélection, historique des ticks).
DELAI_MAX_REQUETE_SEC = 600


def _verifier_emplacement_base(db: Path) -> None:
    """Avertit si la base vit dans le répertoire de code (§1.1).

    Ce n'est pas une erreur fatale — en développement c'est parfois voulu —
    mais en production c'est le bug de conception que toute la §1 cherche à
    empêcher : le prochain déploiement remplace ce répertoire, et la collecte
    disparaît sans un message."""
    if postgres.configure():
        # Il n'y a pas d'emplacement à vérifier : rien n'est écrit sur le
        # disque. Sans cette sortie, le chemin symbolique « postgresql » était
        # résolu relativement au répertoire de travail et l'on avertissait que
        # la base vivait dans le code — un reproche sans objet, placé juste
        # au-dessus des lignes qu'il faut vraiment lire.
        return
    racine = Path(__file__).resolve().parents[2]
    try:
        db.resolve().relative_to(racine)
    except ValueError:
        return
    log.warning(
        "TRADING_DB_PATH (%s) est DANS le répertoire de code (%s). Un "
        "déploiement écrasera la base. Déplacez-la sur un volume persistant.",
        db, racine,
    )


def _fabriquer_source(nom: str):
    return SimulatedSource() if nom == "sim" else PocketOptionSource(demo=True)


#: Le superviseur de course, partagé avec `/etat`. Un dict plutôt qu'une
#: variable : il est rempli APRÈS la construction du bot, et le capturer par
#: fermeture avant qu'il existe donnerait un `None` figé — la ligne de la
#: course manquerait dans `/etat` sans que rien ne le signale.
_course: dict = {}

#: Les paires COLLECTÉES par défaut, quand `PAIRES_FIXES` n'est pas réglé.
#: L'univers TRADÉ par la course, lui, est `UNIVERS_PRE_INSCRIT` et ne se
#: règle pas — voir le commentaire là-bas. Ce sont
#: celles sur lesquelles l'hypothèse a été mesurée : en changer ferait tourner
#: la course sur un univers différent de celui qui a été pré-inscrit.
PAIRES_PAR_DEFAUT = ("EURUSD_otc", "AUDUSD_otc", "GBPAUD_otc", "AUDCAD_otc")

#: Combien de sessions font UN JOUR DU PLAN.
#:
#: ⚠ EN DUR, ET NON DANS `PLAN_SESSIONS`. Deux nombres différents se sont
#: retrouvés sous le même nom, et c'est ce qui a fait annoncer « Jour 2/30 » à
#: 258,67 $ quand le jour 1 demandait 258,70.
#:
#:   - SIX est la définition d'un jour du plan. Six sessions à 0,5834 % font
#:     l'objectif de 3,50 %, et trente jours de six sessions font les 180
#:     sessions du plan. C'est de la spécification, pas un réglage.
#:   - DIX-HUIT est la CADENCE : le nombre de sessions qu'on joue par journée
#:     calendaire pour boucler les trente jours en dix. C'est trois jours de
#:     plan par journée calendaire.
#:
#: `PLAN_SESSIONS` valait 18 dans le tableau de bord — donc un jour du plan
#: durait dix-huit sessions et son objectif devenait 10,5 %. Mettre 6 dans
#: `render.yaml` n'y aurait rien changé : sur Render, une variable réglée à la
#: main l'emporte sur le fichier. D'où la constante.
#:
#: Aucune cadence n'est plafonnée ici : si les signaux permettent plus de trois
#: jours de plan dans une journée, tant mieux — c'était tout l'objet de la
#: compression.
SESSIONS_PAR_JOUR_DU_PLAN = 6


def univers_trade(cfg) -> tuple[str, ...]:
    """Les paires sur lesquelles la course prend des positions.

    Une fonction, et non une expression noyée dans l'appel à
    `fabriquer_course`, parce que cette décision s'est perdue deux fois :
    une fois en élargissant la collecte sans s'apercevoir qu'on élargissait le
    trading, une fois en figeant le trading sans s'apercevoir qu'on
    l'empêchait d'élargir. Une décision qui compte se teste.

    C'est TOUT CE QUE L'ON COLLECTE. Décidé le 2026-09-24 : quatre paires ne
    sont à 92 % que 2,5 en moyenne, et attendre la fin du test du plan pour
    élargir coûtait des semaines de débit. Le coût est consigné au registre
    sous #71 — voir aussi le commentaire à l'appel de `fabriquer_course`.
    """
    return tuple(cfg.paires_fixes or PAIRES_PAR_DEFAUT)


#: L'adresse publique que Render donne à chaque service.
ENV_ADRESSE_PUBLIQUE = "RENDER_EXTERNAL_URL"

#: Le stockage de la base, en Mio (2²⁰ octets) : l'offre gratuite de Neon
#: donne 1 Go DÉCIMAL par projet (documentation de Neon, lue le 27/10 ; la
#: console compte en Mo décimaux), soit 953 Mio. 0,5 Go était l'ancienne
#: limite.
ENV_QUOTA_STOCKAGE = "QUOTA_STOCKAGE_MO"
QUOTA_STOCKAGE_MO_DEFAUT = 953
NOMS_TABLES = {"tick_paths": "chemins de ticks", "candles": "bougies",
               "payouts": "payouts", "uptime": "battements",
               "executions": "ordres", "ticks": "ticks (v1)"}

#: Sous les quinze minutes au-delà desquelles l'offre gratuite endort le
#: service faute de requête entrante.
INTERVALLE_EVEIL_SEC = 600


async def rester_eveille(http, adresse: str,
                         intervalle_sec: float = INTERVALLE_EVEIL_SEC) -> None:
    """S'appelle soi-même par l'adresse publique, pour ne pas s'endormir.

    ⚠ LE NOUVEAU SERVICE S'ENDORMAIT AU BOUT D'UN QUART D'HEURE. L'offre
    gratuite met en veille un service qui ne reçoit aucune requête pendant
    quinze minutes — collecte et course comprises. Un pingeur EXTERNE le
    gardait éveillé, mais il vise une adresse fixe : en changeant de service,
    l'adresse change, et le nouveau s'endormait. Symptôme : collecte
    « en cours », dernier battement vieux de quatorze minutes.

    La requête passe par l'adresse publique, donc par le frontal de
    l'hébergeur : c'est une requête ENTRANTE, celle qui compte. Une erreur
    ne fait qu'attendre le tour suivant.
    """
    url = adresse.rstrip("/") + "/ping"
    while True:
        await asyncio.sleep(intervalle_sec)
        try:
            async with http.get(url, timeout=aiohttp.ClientTimeout(total=30)):
                pass
        except Exception as erreur:                      # noqa: BLE001
            log.warning("Réveil par %s en échec : %s", url, erreur)


def _alerte_synchrone(bot):
    """Un pont thread -> boucle asyncio pour que la course puisse alerter.

    La course tourne dans un thread ; `bot.alerter` est une coroutine. Appeler
    l'une depuis l'autre sans passer par la boucle ne ferait RIEN et ne
    lèverait pas : la coroutine ne serait jamais attendue, et l'alerte
    disparaîtrait en silence — exactement le mode de panne que ce projet
    passe son temps à éliminer.
    """
    boucle = asyncio.get_running_loop()

    def alerter(message: str) -> None:
        asyncio.run_coroutine_threadsafe(bot.alerter(message), boucle)

    return alerter


def _image_synchrone(bot):
    """Le même pont, pour l'image de chaque ordre (`bot.alerter_photo`)."""
    boucle = asyncio.get_running_loop()

    def envoyer(png: bytes, legende: str) -> None:
        asyncio.run_coroutine_threadsafe(bot.alerter_photo(png, legende),
                                         boucle)

    return envoyer


def proposer_les_paires(cfg, argument: str = "", ouvrir=None) -> str:
    """`/classement [N]` : les N meilleures paires, PROPOSÉES, jamais imposées.

    ⚠ LE CLASSEMENT NE DÉCIDE RIEN TOUT SEUL. Il était appliqué à chaque
    démarrage : chaque déploiement pouvait faire entrer ou sortir une paire
    au gré des payouts de la semaine, et ses séries de bougies se
    fragmentaient — ce qui rendait les analyses difficiles. La liste qui
    compte est `PAIRES_FIXES`, que l'opérateur colle UNE fois ; ce texte lui
    donne la chaîne prête à coller et dit ce qu'elle ajoute et retire.
    """
    from maxprofit.collect.classement import (
        JOURS_DE_CLASSEMENT, classer, completer)
    from maxprofit.store.db import open_read_only
    import time as _time

    demande = _paires_demandees(cfg, argument)
    if demande:
        return _parts_du_temps_des_paires(cfg, demande, ouvrir)
    try:
        total = int(argument.strip() or 20)
    except ValueError:
        return ("Usage : /classement 20, /classement épinglées, ou "
                "/classement suivi de paires (AEDCNY_otc, CHFNOK…)")
    try:
        conn = ouvrir() if ouvrir else open_read_only(cfg.db)
    except Exception as erreur:                  # noqa: BLE001
        return f"Base illisible : {erreur}"
    try:
        classement = classer(
            conn, int(_time.time() - JOURS_DE_CLASSEMENT * 86400))
    finally:
        try:
            conn.close()
        except Exception:                        # noqa: BLE001
            pass
    if not classement:
        return "Aucun relevé de payout exploitable."
    parts = {p: part for p, part, _ in classement}
    actuelles = tuple(cfg.paires_fixes or PAIRES_PAR_DEFAUT)
    proposees = completer(PAIRES_PAR_DEFAUT, classement, total)
    lignes = [f"🏆 <b>Les {len(proposees)} meilleures paires</b> — part du "
              f"temps au payout maximum sur {JOURS_DE_CLASSEMENT} jours "
              f"(les 4 pré-inscrites restent en tête)"]
    for i, p in enumerate(proposees, start=1):
        marque = "" if p in actuelles else "  🆕"
        lignes.append(f"{i:>2}. {p.replace('_otc', '')} "
                      f"{100 * parts.get(p, 0):.0f} %{marque}")
    retirees = [p for p in actuelles if p not in proposees]
    if retirees:
        lignes.append("\nSortiraient de la liste actuelle : " + ", ".join(
            f"{p.replace('_otc', '')} ({100 * parts.get(p, 0):.0f} %)"
            for p in retirees))
    lignes.append("\nÀ coller UNE fois dans PAIRES_FIXES, puis ne plus y "
                  "toucher — une liste stable garde des séries continues :")
    lignes.append("<code>" + ",".join(proposees) + "</code>")
    return "\n".join(lignes)


def _paires_demandees(cfg, argument: str) -> list[str]:
    """`/classement épinglées` : les paires de `PAIRES_FIXES` ; `/classement`
    suivi de noms : ces paires (« _otc » ajouté s'il manque). Un nombre, ou
    rien : la liste vide, et le classement habituel."""
    texte = argument.strip()
    if not texte or texte.isdigit():
        return []
    if texte.lower().replace("é", "e") in ("epinglees", "epinglee"):
        return list(cfg.paires_fixes or PAIRES_PAR_DEFAUT)
    noms = [n.strip().upper() for n in texte.replace(",", " ").split()]
    return list(dict.fromkeys(
        n if n.endswith("_OTC") else n + "_OTC" for n in noms if n))


def _parts_du_temps_des_paires(cfg, paires, ouvrir=None) -> str:
    """La part du TEMPS au payout maximum de chaque paire demandée, sur 7
    jours, sans le filtre des huit devises : c'est une mesure, pas une
    proposition."""
    import html as _html
    import time as _time

    from maxprofit.collect.classement import (
        JOURS_DE_CLASSEMENT, est_une_paire_flottante, parts_du_temps)
    from maxprofit.store.db import open_read_only

    paires = [p[:-4] + "_otc" if p.endswith("_OTC") else p for p in paires]
    try:
        conn = ouvrir() if ouvrir else open_read_only(cfg.db)
    except Exception as erreur:                  # noqa: BLE001
        return f"Base illisible : {_html.escape(str(erreur))}"
    try:
        parts = parts_du_temps(
            conn, paires, int(_time.time() - JOURS_DE_CLASSEMENT * 86400))
    finally:
        try:
            conn.close()
        except Exception:                        # noqa: BLE001
            pass
    lignes = [f"⏱ <b>Part du temps au payout maximum</b> (92 % affiché) sur "
              f"{JOURS_DE_CLASSEMENT} jours — {len(paires)} paire(s), la "
              f"mieux placée d'abord"]
    exotiques = False
    for rang, (p, au_max, ouverte, heures) in enumerate(parts, start=1):
        nom = _html.escape(p.replace("_otc", ""))
        if au_max is None:
            lignes.append(f"{rang:>2}. {nom} : aucun relevé de payout")
            continue
        drapeau = "" if est_une_paire_flottante(p) else " ⚠"
        exotiques = exotiques or bool(drapeau)
        peu = f" (seulement {heures:.0f} h connues)" if heures < 24 else ""
        lignes.append(f"{rang:>2}. {nom}{drapeau} : {100 * au_max:.0f} % "
                      f"(ouverte {100 * ouverte:.0f} %){peu}")
    if exotiques:
        lignes.append(
            "\n⚠ hors des huit grandes devises (EUR, USD, GBP, JPY, CHF, "
            "CAD, AUD, NZD) : la stratégie n'y a jamais été mesurée, et une "
            "devise arrimée bouge à peine (AEDCNY : 0 signal sur 416 "
            "bougies).")
    lignes.append("Le temps se compte de relevé en relevé : chaque payout "
                  "vaut jusqu'au suivant.")
    return "\n".join(lignes)


async def _servir(args) -> int:
    rotation = getattr(args, "rotation", None)
    cfg = build_config(args)
    _verifier_emplacement_base(cfg.db)
    # En premier, avant tout le reste : c'est la ligne qui dit si le journal
    # qu'on est en train de lire correspond au code qu'on vient de corriger.
    log.info("%s", version_deployee.resume())
    log.info("Base : %s", cfg.db)
    log.info("Paires souscrites au maximum : %d", cfg.max_paires)
    if not postgres.configure():
        log.info("Synchronisation Turso : toutes les %d s", cfg.sync_sec)
    log.info("Ticks bruts : %s", "enregistrés" if cfg.stocker_ticks
             else "NON enregistrés (bougies M1 seules)")

    etat_collecte = EtatCollecte(cfg.db)

    def _ouvrir_en_ecriture():
        from maxprofit.store.db import open_read_write
        return open_read_write(cfg.db, reparer=False)

    # Avant que quiconque lise la liste : les paires inutiles y cèdent leur
    # place.
    echange = await remplacement.au_demarrage(cfg.paires_fixes,
                                              _ouvrir_en_ecriture)
    cfg = dataclasses.replace(cfg, paires_fixes=echange.paires)
    if cfg.paires_fixes:
        log.info("Paires épinglées (séries continues) : %s",
                 ", ".join(cfg.paires_fixes))

    campagne_env = os.environ.get("PLAN_CAMPAGNE", "plan-demo-v2")
    pilote = Pilote(_ouvrir_en_ecriture, lambda: _course.get("sup"),
                    campagne_env)

    def _configuration_qui_gouverne():
        """La configuration enregistrée si elle décide de la course."""
        try:
            reglage = pilote.charger()
        except Exception:                        # noqa: BLE001
            log.exception("Configuration illisible : la course suit "
                          "l'environnement.")
            return None
        # Le réglage LANCÉ : un /capital en attente n'est pas appliqué par un
        # redémarrage du service, seulement par /demarrer.
        return reglage_lance(reglage) if gouverne(reglage) else None

    async with aiohttp.ClientSession() as http:
        bot = _fabriquer_bot(http)
        superviseur = Superviseur(
            lambda: _fabriquer_source(args.source), cfg,
            alerter=(bot.alerter if bot else None),
        )
        if bot is not None:
            bot._etat = lambda: _resume(superviseur, etat_collecte,
                                        _course.get("sup"), rotation)
            bot._installer_jeton = superviseur.installer_jeton
            bot._paires = lambda: _paires(superviseur, cfg.db, echange)
            bot._diagnostic = lambda: _diagnostic(superviseur)
            bot._rapatrier = lambda argument: asyncio.to_thread(
                rapatrier, getattr(_course.get("sup"), "_course", None),
                argument)
            bot._classement = lambda argument: asyncio.to_thread(
                proposer_les_paires, cfg, argument)
            # Étape 2 : le diagnostic du stockage, en lecture seule.
            from maxprofit.hosting.stockage import rapport as rapport_stockage
            bot._stockage = lambda: asyncio.to_thread(
                rapport_stockage, cfg.db, None,
                getattr(getattr(rotation, "releve", None), "url", None))
            bot._bilan = lambda: asyncio.to_thread(
                bilan, getattr(_course.get("sup"), "_course", None))
            bot._series = lambda: asyncio.to_thread(
                series, getattr(_course.get("sup"), "_course", None))
            bot._strict = lambda: asyncio.to_thread(
                strict, getattr(_course.get("sup"), "_course", None))
            bot._echeances = lambda: asyncio.to_thread(
                echeances, getattr(_course.get("sup"), "_course", None))
            bot._simulation = lambda: asyncio.to_thread(
                simulation, getattr(_course.get("sup"), "_course", None))
            bot._laboratoire = lambda: asyncio.to_thread(
                laboratoire, getattr(_course.get("sup"), "_course", None))
            bot._experiences = lambda: asyncio.to_thread(
                experiences, getattr(_course.get("sup"), "_course", None))
            bot._audit = lambda: asyncio.to_thread(
                audit, getattr(_course.get("sup"), "_course", None))
            bot._stabilite = lambda: asyncio.to_thread(
                stabilite, getattr(_course.get("sup"), "_course", None))
            bot._protocole = lambda: asyncio.to_thread(
                protocole, getattr(_course.get("sup"), "_course", None))
            bot._potentiel = lambda: asyncio.to_thread(
                potentiel, getattr(_course.get("sup"), "_course", None))
            bot._reference8 = lambda: asyncio.to_thread(
                reference8, getattr(_course.get("sup"), "_course", None))
            bot._entrees = lambda: asyncio.to_thread(
                entrees, getattr(_course.get("sup"), "_course", None))
            bot._simples = lambda: asyncio.to_thread(
                simples, getattr(_course.get("sup"), "_course", None))
            bot._ticks = lambda: asyncio.to_thread(
                ticks, getattr(_course.get("sup"), "_course", None))
            bot._micro_essai = lambda argument: asyncio.to_thread(
                _micro_essai, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._micro_selection = lambda argument: asyncio.to_thread(
                _micro_selection, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._avancement_selection = _avancement_selection
            bot._historique_ticks = lambda argument: asyncio.to_thread(
                _historique_ticks, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._rapprochement = lambda argument: asyncio.to_thread(
                _rapprochement, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._bougies = lambda argument: asyncio.to_thread(
                _bougies, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._incluses = lambda argument: asyncio.to_thread(
                _incluses, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._graphiques = lambda argument: asyncio.to_thread(
                _graphiques, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._terrain = lambda argument: asyncio.to_thread(
                _terrain, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._engulfing = lambda argument: asyncio.to_thread(
                _engulfing, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._engulfing_avancement = _engulfing_avancement
            bot._classiques = lambda argument: asyncio.to_thread(
                _classiques, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._classiques_avancement = _classiques_avancement
            bot._niveaux = lambda argument: asyncio.to_thread(
                _niveaux, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._niveaux_avancement = _niveaux_avancement
            bot._cassure = lambda argument: asyncio.to_thread(
                _cassure, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._cassure_avancement = _cassure_avancement
            bot._motifs = lambda argument: asyncio.to_thread(
                _motifs, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._motifs_avancement = _motifs_avancement
            bot._echelles = lambda argument: asyncio.to_thread(
                _echelles, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._echelles_avancement = _echelles_avancement
            bot._imitation = lambda argument: asyncio.to_thread(
                _imitation, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._imitation_avancement = _imitation_avancement
            bot._zones = lambda argument: asyncio.to_thread(
                _zones, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._zones_avancement = _zones_avancement
            bot._engulfing1 = lambda argument: asyncio.to_thread(
                _engulfing1, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            bot._engulfing1_avancement = _engulfing1_avancement
            bot._indices = lambda argument: asyncio.to_thread(
                _indices, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument,
                [(e.nom, e.url) for e in getattr(rotation, "etats", ())])
            bot._indices_avancement = _indices_avancement
            bot._exporter = lambda argument: asyncio.to_thread(
                _exporter, cfg.db, argument,
                [(e.nom, e.url) for e in getattr(rotation, "etats", ())])
            bot._exporter_avancement = _exporter_avancement
            bot._verifier = lambda argument: asyncio.to_thread(
                _verifier, cfg.db,
                getattr(_course.get("sup"), "_course", None), argument)
            # Le transfert sortant de Neon, mesuré en mémoire (aucune requête).
            from maxprofit.hosting.transfert import rapport as transfert
            bot._transfert = lambda: asyncio.to_thread(
                transfert, getattr(_course.get("sup"), "_course", None))
            bot._decision = lambda: asyncio.to_thread(
                decision, getattr(_course.get("sup"), "_course", None))
            bot._lecons = lambda: asyncio.to_thread(
                lecons, getattr(_course.get("sup"), "_course", None))
            from maxprofit.live.plan_demo import texte_du_plan
            bot._plan = lambda: asyncio.to_thread(
                texte_du_plan, getattr(_course.get("sup"), "_course", None))
            bot._reprendre = lambda argument: asyncio.to_thread(
                demander_reprise, getattr(_course.get("sup"), "_course", None),
                argument)
            bot._piloter = lambda commande, argument: asyncio.to_thread(
                pilote, commande, argument)

        # Le serveur est démarré APRÈS le superviseur, pour lui passer
        # l'installateur à la construction : aiohttp déprécie la modification
        # d'une application déjà démarrée.
        #
        # Deux chemins pour un même geste : Telegram quand on a le jeton sous
        # la main, POST /session quand l'outil de capture l'envoie lui-même.
        runner = await start_http_server(
            cfg.db, installer=superviseur.installer_jeton)

        boucle = asyncio.get_running_loop()

        def _arreter(*_):
            log.info("Signal reçu, arrêt du collecteur...")
            superviseur.arreter()
            if bot is not None:
                bot.actif = False

        code_sortie = [0]
        if rotation is not None:
            def _basculer():
                # Appelé depuis n'importe quel fil. L'arrêt propre d'abord ;
                # s'il pend sur la base morte, la sortie forcée le relaie.
                code_sortie[0] = CODE_BASCULE
                boucle.call_soon_threadsafe(_arreter)
                minuteur = threading.Timer(ARRET_FORCE_SEC, os._exit,
                                           (CODE_BASCULE,))
                minuteur.daemon = True
                minuteur.start()

            rotation.alerter = (None if bot is None
                                else _alerte_synchrone(bot))
            rotation.arreter = _basculer
            rotation.installer()
            rotation.demarrer()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                boucle.add_signal_handler(sig, _arreter)
            except NotImplementedError:
                # Windows : add_signal_handler n'existe pas sur la boucle Proactor.
                signal.signal(sig, lambda *_: _arreter())

        if args.duration:
            boucle.call_later(args.duration, _arreter)

        taches = [asyncio.create_task(superviseur.boucler(), name="superviseur")]
        # Relevés de taille de la base, en mémoire, pour la croissance
        # physique MESURÉE de /stockage. Lecture seule ; rien n'est écrit.
        from maxprofit.hosting.stockage import echantillonner_en_boucle
        taches.append(asyncio.create_task(
            echantillonner_en_boucle(cfg.db), name="taille"))
        adresse = os.environ.get(ENV_ADRESSE_PUBLIQUE, "").strip()
        if adresse:
            taches.append(asyncio.create_task(
                rester_eveille(http, adresse), name="eveil"))
        if bot is not None:
            await bot.alerter("🟢 <b>Collecte démarrée</b>")
            for annonce in echange.annonces:
                await bot.alerter(annonce)
            if rotation is not None and rotation.message_de_demarrage():
                await bot.alerter(rotation.message_de_demarrage())
            if rotation is not None and rotation.releve is None:
                # Incident du 20/12 : sans relève, une base qui épuise son
                # quota garde ses données pour elle. Dit à chaque démarrage,
                # plus seulement dans /etat.
                await bot.alerter(
                    f"⚠️ <b>Aucune base de relève</b> : si "
                    f"{rotation.active.hote} épuise son quota, ses données "
                    f"resteront bloquées et la course repartira sur une autre "
                    f"base. Ajoutez une base vide sur Render "
                    f"(DATABASE_URL_&lt;NOM&gt;).")
            taches.append(asyncio.create_task(bot.boucler(), name="telegram"))

        # La course du plan, dans un thread À PART et INACTIVE par défaut.
        #
        # Elle partage ce processus faute d'instance séparée, qui serait
        # payante. Tout le confinement est dans `SuperviseurCourse` : aucune
        # exception n'en sort, elle renonce après cinq échecs plutôt que de
        # marteler le broker, et son thread est `daemon`. La collecte vaut
        # plus que la course — quatorze jours de série continue ne se
        # rattrapent pas, dix jours de course si.
        envoyer_image = None if bot is None else _image_synchrone(bot)

        # Le bail de la course (02/12 : chaque ordre partait deux fois, un
        # second bot jouait les mêmes signaux) : une seule instance passe des
        # ordres, celle qui tient le bail dans la base partagée.
        from maxprofit.hosting.bail import Bail
        bail = Bail(_ouvrir_en_ecriture)

        def _fabriquer_la_course(alerter):
            course_construite = _construire_la_course(alerter)
            # L'image M1 de chaque ordre, sur Telegram.
            course_construite._envoyer_image = envoyer_image
            course_construite.bail = bail
            bail.demarrer()
            return course_construite

        def _construire_la_course(alerter):
            # Relue à CHAQUE construction : c'est ainsi qu'une relance
            # demandée sur Telegram prend le nouveau réglage.
            reglage = _configuration_qui_gouverne()
            if reglage is None:
                return _fabriquer_depuis_l_environnement(alerter)
            log.info("Course construite sur la configuration enregistrée : "
                     "%s, campagne %s", reglage.mode, reglage.campagne)
            construite = fabriquer_course(
                resoudre_ssid(demo=True),
                campagne=reglage.campagne, capital=reglage.capital,
                sessions_par_jour=reglage.sessions_par_jour,
                jours=30, paires=univers_trade(cfg),
                paires_collectees=cfg.paires_fixes or PAIRES_PAR_DEFAUT,
                mode_univers=os.environ.get(
                    "PLAN_UNIVERS", "epinglees").strip() or "epinglees",
                alerter=alerter,
                etape=lambda texte: course.noter_etape(texte),
                configuration=reglage,
                campagnes_precedentes=tuple(reglage.campagnes_precedentes))
            construite.origine = "configuration enregistrée"
            return construite

        def _fabriquer_depuis_l_environnement(alerter):
            _alerter_si_configuration_perdue(alerter)
            construite = fabriquer_course(
                resoudre_ssid(demo=True),
                # ⚠ LE NOM DE CAMPAGNE EST CE QUI REMET LE TEST À ZÉRO.
                #
                # Le solde du plan vaut `capital_initial + somme des profits des
                # ordres DE CETTE CAMPAGNE`, et l'état du plan est rangé sous la
                # même clé. Changer ce nom repart donc de 250 $, jour 1, zéro
                # session — sans rien effacer : les ordres de `plan-demo-v1`
                # restent en base, et c'est exactement ce qu'on veut pour
                # comparer l'avant et l'après.
                #
                # `v2` parce que la stratégie a changé le 2026-09-27 : elle
                # refuse désormais une zone déjà jouée (registre #76). Mélanger
                # dans une même campagne des ordres pris avant et après ce
                # changement rendrait la mesure illisible — on ne saurait plus
                # ce que le taux décrit.
                campagne=campagne_env,
                capital=float(os.environ.get("PLAN_CAPITAL", "250")),
                sessions_par_jour=SESSIONS_PAR_JOUR_DU_PLAN,
                jours=int(os.environ.get("PLAN_JOURS", "30")),
                # ⚠ ON TRADE TOUT CE QUE L'ON COLLECTE. C'EST UNE DÉCISION,
                # PRISE LE 2026-09-24, ET ELLE A UN COÛT.
                #
                # Cette ligne a passé `UNIVERS_PRE_INSCRIT` pendant une
                # journée, pour que l'univers tradé reste exactement celui
                # déclaré au registre (#58, #59) — condition d'une validation
                # hors échantillon qui vaille quelque chose. L'utilisateur a
                # tranché autrement : quatre paires ne sont à 92 % que 2,5 en
                # moyenne, et attendre la fin du test pour élargir coûtait des
                # semaines de débit.
                #
                # Ce que cela coûte exactement, pour que personne ne le
                # découvre en relisant les résultats : le test au niveau du
                # PLAN — enchaînement des sessions, choix du pas de martingale,
                # séquence des gains — tourne désormais sur un univers de six
                # paires là où cinq en étaient déclarées zéro. Cette partie
                # n'est plus une validation hors échantillon de la
                # configuration déclarée.
                #
                # Ce qui SURVIT, et c'est ce qui justifie de ne pas tout
                # jeter : le journal enregistre la paire de chaque ordre. La
                # précision PAR PAIRE des quatre pré-inscrites reste donc
                # mesurable, non biaisée, et c'est elle que #58/#59 prédisent.
                # `UNIVERS_PRE_INSCRIT` reste en dur pour cette analyse.
                # Consigné au registre sous #71.
                paires=univers_trade(cfg),
                # Les paires dont NOTRE BASE a l'historique. Elles sont lues
                # localement au lieu d'être demandées au broker pour 27
                # secondes chacune — c'est ce qui rend l'élargissement de la
                # collecte utile au direct, sans toucher à l'univers tradé.
                paires_collectees=cfg.paires_fixes or PAIRES_PAR_DEFAUT,
                mode_univers=os.environ.get(
                    "PLAN_UNIVERS", "epinglees").strip() or "epinglees",
                alerter=alerter,
                # `course` est le superviseur en cours de construction :
                # la fabrique n'est appelée qu'une fois qu'il existe.
                etape=lambda texte: course.noter_etape(texte))
            construite.origine = ("variables d'environnement — aucune "
                                  "configuration enregistrée en base")
            return construite

        def _alerter_si_configuration_perdue(alerter):
            try:
                conn = _ouvrir_en_ecriture()
                try:
                    message = alerte_sans_configuration(conn, campagne_env)
                finally:
                    conn.close()
            except Exception:                    # noqa: BLE001
                log.warning("Contrôle de la configuration impossible.",
                            exc_info=True)
                return
            if message:
                log.warning("%s", message)
                if alerter is not None:
                    alerter(message)

        def _consigne_de_la_base(course_vivante):
            reglage = pilote.charger()
            campagne = getattr(getattr(course_vivante, "journal", None),
                               "campagne", None)
            return consigne_de_la_base(reglage, campagne)

        course = SuperviseurCourse(
            _fabriquer_la_course,
            alerter=(lambda m: None) if bot is None else _alerte_synchrone(bot),
            # Le départ est une DATE, pas un geste. Faire dépendre le
            # lancement d'une bascule manuelle le bon jour, c'est le manquer.
            debut_ts_sec=date_de_depart(),
            reveil=BOUGIES_ECRITES,
            # La configuration arrivée en base APRÈS la construction (fusion
            # du 18/10) reprend la main au repos, sans redémarrage.
            consigne_externe=_consigne_de_la_base,
        )
        _course["sup"] = course
        reglage = _configuration_qui_gouverne()
        if reglage is not None:
            # La configuration lancée — ou arrêtée — depuis Telegram décide,
            # redémarrages compris ; `PLAN_DEMO` ne compte plus.
            perime = None
            if reglage.lancee:
                try:
                    from maxprofit.hosting.pilotage import plan_perime
                    conn = _ouvrir_en_ecriture()
                    try:
                        perime = plan_perime(conn, reglage)
                    finally:
                        conn.close()
                except Exception:                # noqa: BLE001
                    log.exception("Fraîcheur du plan non vérifiée")
            if perime is not None:
                # Incident du 20/12 : un vieux plan relancé sur une base de
                # secours. Rien ne part sans un humain.
                message = (
                    f"⏸ <b>Course NON relancée</b> : {perime}. Ce n'est "
                    f"sans doute pas le plan qui tournait (base de secours, "
                    f"ou base active perdue). Rien ne part.\n"
                    f"• /plan pour voir ce que contient cette base ;\n"
                    f"• /demarrer_reprendre pour relancer CE plan ;\n"
                    f"• ou rétablissez la bonne base sur Render.")
                log.warning("%s", message)
                if bot is not None:
                    await bot.alerter(message)
            elif reglage.lancee and rotation is not None                     and rotation.releve is None:
                # 20/12 : « il faut impérativement une relève ». Sans elle,
                # une base qui tombe emporte l'état du plan : pas d'ordre.
                message = (
                    "⏸ <b>Course NON relancée</b> : aucune base de relève. "
                    "Si la base active tombe, l'état du plan sera perdu. "
                    "Ajoutez une base vide sur Render (DATABASE_URL_&lt;NOM&gt;), "
                    "ou /demarrer_reprendre pour jouer quand même.")
                log.warning("%s", message)
                if bot is not None:
                    await bot.alerter(message)
            elif reglage.lancee:
                course.debut_ts_sec = None
                course.demarrer()
            else:
                log.info("Course du plan : arrêtée depuis Telegram "
                         "(/demarrer pour la reprendre).")
        elif course_activee() and rotation is not None                 and rotation.basculee_depuis:
            # Bascule sur une base qui n'a pas reçu la configuration : partir
            # sur l'environnement ouvrirait `plan-demo-v2` à son capital par
            # défaut, en silence. On attend un /demarrer explicite.
            message = (
                "⏸ <b>Course NON relancée</b> : la base de relève n'a pas de "
                "configuration enregistrée. Pour éviter de repartir sur "
                f"{campagne_env} par défaut, rien ne part. Vérifiez "
                "/configuration puis /demarrer.")
            log.warning("%s", message)
            if bot is not None:
                await bot.alerter(message)
        elif course_activee():
            course.demarrer()
        else:
            log.info("Course du plan : INACTIVE (PLAN_DEMO=0). Le code est "
                     "déployé et éprouvé, aucun ordre ne part.")
        if course.en_attente():
            log.info("Course du plan ARMÉE : départ programmé, %s",
                     course.resume())

        # Le superviseur commande : quand il rend la main, le processus s'arrête.
        # Le bot n'est qu'un canal ; le laisser maintenir le processus en vie
        # donnerait une instance verte côté hébergeur qui n'enregistre plus rien.
        try:
            await taches[0]
        except Exception:
            log.exception("Le collecteur s'est arrêté sur une exception")
        finally:
            # Une étude longue meurt avec le processus (déploiement, mise en
            # veille, redémarrage) : le dire à qui l'a lancée, tant que
            # Telegram répond encore. Sans cela, son rapport n'arrive jamais
            # et rien ne distingue l'arrêt d'un calcul qui dure.
            if bot is not None:
                try:
                    await asyncio.wait_for(bot.prevenir_interruptions(),
                                           timeout=10)
                except Exception:                        # noqa: BLE001
                    log.warning("Avis d'interruption non envoyé.",
                                exc_info=True)
            # La course d'abord : son thread est `daemon` et ne retarderait
            # rien, mais lui demander de s'arrêter lui laisse le temps de
            # sauver son état après le pas en cours.
            course.arreter()
            # Libéré tout de suite : l'instance du déploiement suivant n'attend
            # pas son expiration pour passer des ordres.
            bail.arreter()
            await asyncio.to_thread(bail.liberer)
            for tache in taches[1:]:
                tache.cancel()
            await asyncio.gather(*taches[1:], return_exceptions=True)
            await runner.cleanup()

    if rotation is not None:
        rotation.arreter_synchro()
    log.info("Processus terminé.")
    return code_sortie[0]


def _annuaire() -> Annuaire:
    """L'annuaire en base quand il y en a une, dans un fichier sinon.

    Le fichier vit sur le disque du conteneur, effacé à chaque déploiement : le
    journal affichait « 0 opérateur(s) inscrit(s) » après chaque mise à jour, et
    les alertes n'avaient plus de destinataire. On se croyait couvert.

    Le bot ouvre sa PROPRE connexion, distincte de celle du collecteur : un
    objet de connexion n'est pas partageable entre threads, et le bot tourne
    dans la boucle asyncio pendant que le collecteur écrit dans le sien.
    """
    if not postgres.configure():
        return Annuaire(chemin_annuaire())
    try:
        return Annuaire(depot=DepotBase(postgres.ouvrir()))
    except Exception as erreur:                          # noqa: BLE001
        # Un annuaire injoignable ne doit pas empêcher la collecte de démarrer :
        # elle, elle n'a besoin de personne. On perd la persistance des
        # inscriptions, et on le dit.
        log.error("Annuaire en base indisponible (%s) : repli sur le fichier, "
                  "les inscriptions ne survivront pas au déploiement.", erreur)
        return Annuaire(chemin_annuaire())


def _fabriquer_bot(http) -> BotExploitation | None:
    """`None` si Telegram n'est pas configuré : la collecte doit tourner sans.

    Les deux variables vont ensemble. Un jeton sans identifiant de conversation
    donnerait un bot sans liste blanche, donc pilotable par quiconque le
    découvre — on refuse plutôt que de démarrer à moitié.
    """
    jeton = os.environ.get(ENV_TELEGRAM_JETON, "").strip()
    if not jeton:
        log.info("Telegram non configuré : ni alertes ni renouvellement à "
                 "distance.")
        return None

    annuaire = _annuaire()
    if len(annuaire) == 0 and not os.environ.get(ENV_CODE_ADMIN, "").strip():
        # Ni inscrit ni code : le bot répondrait à tout le monde « demandez un
        # code » sans que ce code existe. Personne ne recevrait jamais d'alerte,
        # et l'on ne s'en apercevrait qu'au moment d'en avoir besoin.
        raise BotError(
            f"{ENV_TELEGRAM_JETON} est défini, mais ni {ENV_CODE_ADMIN} ni "
            f"aucun opérateur inscrit. Personne ne pourrait s'inscrire ni "
            f"recevoir d'alerte. Définissez un code d'accès."
        )
    log.info("Telegram actif — %d opérateur(s) inscrit(s).", len(annuaire))
    return BotExploitation(
        ClientTelegram(jeton, http), annuaire,
        etat=None, installer_jeton=None,       # branchés juste après
    )


async def _resume(superviseur: Superviseur, etat: EtatCollecte,
                  course=None, rotation=None) -> str:
    """Ce que raconte /etat. Aucune décision ici : on formate (§0)."""
    sain, details = etat.rapport()
    compteurs = details.get("compteurs") or {}
    lignes = [
        "<b>État de la collecte</b>",
        "",
        superviseur.resume(),
        "",
        f"Sonde : {'🟢' if sain else '🔴'} {details.get('status')}",
    ]
    age = details.get("age_battement_sec")
    if age is not None:
        lignes.append(f"Dernier battement : il y a {age} s")
    if compteurs:
        lignes.append(f"Bougies : {compteurs.get('candles', 0):,}")
        # La sous-minute a sa propre ligne, et elle dit ce qui est RÉGLÉ autant
        # que ce qui est écrit.
        #
        # Elle existe à cause d'un écart qui s'est produit : `STOCKER_TICKS=1`
        # poussé dans `render.yaml`, et la variable du tableau de bord — restée
        # à "0" — l'emporte, parce qu'un blueprint ne se resynchronise pas sur
        # un simple `git push`. Le collecteur tournait, les bougies arrivaient,
        # tout était vert, et pas un tick n'était enregistré. Un réglage qu'on
        # croit actif est pire qu'un réglage absent.
        minutes = compteurs.get("tick_paths", 0)
        if superviseur.cfg.stocker_ticks:
            lignes.append(
                f"Sous-minute : {minutes:,} minute(s) de ticks"
                + ("" if minutes else
                   " — ⚠ activé mais rien d'écrit pour l'instant"))
        else:
            lignes.append(
                "Sous-minute : ⚠ DÉSACTIVÉE (STOCKER_TICKS=0) — bougies M1 "
                "seules, aucune analyse sous la minute possible")
    taille = _ligne_stockage(details.get("tailles") or {})
    if taille:
        lignes.append(taille)
    couv = details.get("couverture")
    if couv and couv.get("fenetre_sec"):
        # Les 24 dernières heures D'ABORD : c'est la seule qui réagit à ce
        # qu'on vient de corriger. Le cumul est tiré vers le bas par des pannes
        # anciennes et ne remonte plus, quoi qu'on fasse.
        lignes.append(
            f"Couverture 24 h : {100 * couv['part']:.1f} % "
            f"({couv['interruptions']} interruption(s))")
        # Immédiatement parlant, là où la moyenne sur 24 h met 24 h à oublier
        # un trou. Sans lui, on lit « 66 % » pendant une journée entière alors
        # que tout va bien depuis une heure.
        if couv.get("en_cours"):
            lignes.append(
                f"Sans interruption depuis : "
                f"{_duree_h(couv.get('continue_depuis_sec', 0))}")
    tot = details.get("couverture_totale")
    if tot and tot.get("fenetre_sec"):
        lignes.append(
            f"Depuis le début : {100 * tot['part']:.1f} % "
            f"({tot['collecte_sec'] / 3600:.0f} h sur "
            f"{tot['fenetre_sec'] / 3600:.0f} h)")
    if rotation is not None:
        lignes.append(rotation.resume())
    lignes.append(f"Démarrages du collecteur : {superviseur.demarrages}")
    lignes.append(
        f"Paires souscrites : {superviseur.paires_souscrites_nommees()}")
    if course is not None:
        lignes.append(f"Course du plan : {course.resume()}")
        # La campagne jouée et d'où vient son réglage : sans cette ligne, une
        # course retombée sur l'environnement après la fusion du 18/10 ne se
        # distinguait de la bonne que par un solde de 250 $.
        origine = getattr(course, "origine", lambda: None)()
        if origine:
            lignes.append(f"Campagne : {origine}")
        diagnostic = _diagnostic_des_paires(course, superviseur)
        if diagnostic:
            lignes.append(diagnostic)
        messages = _observation_des_messages(course)
        if messages:
            lignes.append(messages)
        recensement = _recensement_des_messages()
        if recensement:
            lignes.append(recensement)
    lignes.append(f"Mémoire : {memoire.resume()}")
    lignes.append(f"<code>{version_deployee.resume()}</code>")
    return "\n".join(lignes)


def _recensement_des_messages() -> str | None:
    """Les types de messages reçus du broker, pour trouver ceux qu'on ne lit
    pas (le sentiment des traders ?). Passif, en mémoire."""
    import html
    from maxprofit.collect.observation_flux import OBSERVATION
    try:
        evts = OBSERVATION.evenements()
    except Exception:                                    # noqa: BLE001
        return None
    if not evts:
        return None
    lignes = ["<b>Messages du broker</b> (nom · nombre · exemple) :"]
    for nom, n, ex in evts[:25]:
        lignes.append(f"• {html.escape(nom)} · {n} · "
                      f"<code>{html.escape(ex[:120])}</code>")
    return "\n".join(lignes)


def _diagnostic_des_paires(course, superviseur) -> str | None:
    """Chaque paire collectée, lue dans la mémoire de la course : aucune
    requête, aucun effet. Une panne du diagnostic ne coûte que sa ligne."""
    import time as _time
    from maxprofit.live.diagnostic_paires import depuis_la_course
    vivante = getattr(course, "_course", None)
    if vivante is None:
        return None
    try:
        return depuis_la_course(
            vivante, maintenant=_time.time(),
            demarrage_collecteur=getattr(superviseur, "dernier_demarrage_ts",
                                         None))
    except Exception:                                    # noqa: BLE001
        log.debug("Diagnostic des paires illisible", exc_info=True)
        return None


def _observation_des_messages(course) -> str | None:
    """Reçus → transmis → enregistrés, paire par paire : compteurs en
    mémoire et bougies de la course, aucune requête."""
    import time as _time
    from maxprofit.collect.observation_flux import OBSERVATION
    from maxprofit.live.diagnostic_paires import observation_depuis_la_course
    vivante = getattr(course, "_course", None)
    if vivante is None:
        return None
    try:
        return observation_depuis_la_course(vivante, OBSERVATION,
                                            maintenant=_time.time())
    except Exception:                                    # noqa: BLE001
        log.debug("Observation des messages illisible", exc_info=True)
        return None


def _micro_essai(chemin, course, argument: str
                 ) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/micro_essai` : les contrôles préalables de l'étape 3, sur une
    connexion à part passée en lecture seule."""
    import html
    from maxprofit.live.etude3 import essai
    from maxprofit.store.db import open_read_only
    from maxprofit.store.diagnostic_stockage import lecture_seule
    if course is None:
        return "Course indisponible.", []
    try:
        conn = open_read_only(chemin)
        try:
            lecture_seule(conn)
            return essai(conn, course, argument)
        finally:
            conn.close()
    except Exception as erreur:                          # noqa: BLE001
        log.exception("Contrôles de l'étape 3 impossibles")
        return (f"🔬 Contrôles impossibles : "
                f"{html.escape((str(erreur).splitlines() or [repr(erreur)])[0][:300])}",
                [])


#: L'avancement de la passe de sélection en cours (une à la fois).
_PASSE_EN_COURS: dict = {}


def _avancement_selection() -> tuple[str, bool] | None:
    """(texte, bloquée) de la passe en cours, pour /micro_selection."""
    progres = _PASSE_EN_COURS.get("progres")
    if progres is None or progres.finie:
        return None
    return progres.texte(), progres.bloquee()


def _micro_selection(chemin, course, argument: str, environ=None,
                     ouvrir_url=None
                     ) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/micro_selection` : la passe de sélection de l'étape 3, en lecture
    seule. Elle lit la RELÈVE (son propre quota de transfert), et vérifie la
    copie sur l'active ; `/micro_selection active` lit tout sur l'active."""
    from maxprofit.live.selection3 import Progres, selection
    if course is None:
        return "Course indisponible.", []
    progres = _PASSE_EN_COURS["progres"] = Progres()
    try:
        return _sur_la_releve(
            chemin, argument.strip().lower() == "active", "🧪",
            "micro_selection", "Passe de sélection",
            lambda lue, active, nom: selection(
                lue, active, course, nom_lecture=nom,
                code=version_deployee.commit(), progres=progres),
            environ, ouvrir_url)
    finally:
        progres.finie = True


def _historique_ticks(chemin, course, argument: str, environ=None,
                      ouvrir_url=None
                      ) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/historique_ticks [jours] [active]` : les ticks paire × heure, en
    lecture seule, sur la relève (copie vérifiée sur l'active)."""
    import html
    import time as _time
    from maxprofit.live.historique_ticks import analyser_jours, historique
    mots = argument.lower().split()
    sur_l_active = "active" in mots
    try:
        jours = analyser_jours(" ".join(m for m in mots if m != "active"))
    except ValueError as erreur:
        return f"📜 Jours illisibles : {html.escape(str(erreur))}", []
    paires = tuple(getattr(course, "paires_collectees", ()) or ())
    return _sur_la_releve(
        chemin, sur_l_active, "📜", "historique_ticks",
        "Historique des ticks",
        lambda lue, active, nom: historique(lue, active, paires,
                                            maintenant=_time.time(),
                                            jours=jours, nom_lecture=nom),
        environ, ouvrir_url)


def _rapprochement(chemin, course, argument: str = "", environ=None,
                   ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/rapprochement` : chaque signal du rejeu (le proxy) face à l'ordre
    réellement passé, en lecture seule. Sur la base ACTIVE : le journal des
    ordres y fait foi (la relève ne reprend que les mises à jour récentes),
    et le volume lu est petit (la table des ordres, un payout par signal)."""
    from maxprofit.live.rapprochement import rapprochement
    if course is None:
        return "🔗 Course indisponible : le rejeu n'est pas en mémoire.", []
    return _sur_la_releve(
        chemin, True, "🔗", "rapprochement", "Rapprochement",
        lambda lue, active, nom: rapprochement(lue, course, nom_lecture=nom),
        environ, ouvrir_url)


def _bougies(chemin, course, argument: str = "", environ=None,
             ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/bougies [active]` : la tendance M1 et les 50 bougies avant
    l'entrée, en lecture seule, sur la relève (copie vérifiée sur
    l'active)."""
    from maxprofit.live.bougies_entree import etude
    if course is None:
        return "🕯 Course indisponible : le rejeu n'est pas en mémoire.", []
    return _sur_la_releve(
        chemin, "active" in argument.lower().split(), "🕯", "bougies",
        "Étude des bougies",
        lambda lue, active, nom: etude(lue, active, course, nom_lecture=nom),
        environ, ouvrir_url)


def _incluses(chemin, course, argument: str = "", environ=None,
              ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/incluses [active]` : l'épreuve gelée de la piste H_IB (bougies
    incluses), réplication sur la quarantaine puis regards de la
    confirmation, en lecture seule sur la relève."""
    from maxprofit.live.incluses import epreuves
    if course is None:
        return "🔬 Course indisponible : la stratégie n'est pas chargée.", []
    return _sur_la_releve(
        chemin, "active" in argument.lower().split(), "🔬", "incluses",
        "Épreuve H_IB",
        lambda lue, active, nom: epreuves(lue, active, course,
                                          nom_lecture=nom),
        environ, ouvrir_url)


def _graphiques(chemin, course, argument: str = "", environ=None,
                ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/graphiques [active]` : 40 gagnants et 40 perdants jouables d'avant
    le 03/11, dessinés au moment de l'entrée, pour une revue à l'aveugle,
    en lecture seule sur la relève."""
    import html
    from maxprofit.live.graphiques import analyser_lot, revue
    if course is None:
        return "🖼 Course indisponible : le rejeu n'est pas en mémoire.", []
    mots = argument.lower().split()
    try:
        lot = analyser_lot(" ".join(m for m in mots if m != "active"))
    except ValueError as erreur:
        return f"🖼 Lot illisible : {html.escape(str(erreur))}", []
    return _sur_la_releve(
        chemin, "active" in mots, "🖼", "graphiques",
        "Revue des graphiques",
        lambda lue, active, nom: revue(lue, active, course, nom_lecture=nom,
                                       lot=lot),
        environ, ouvrir_url)


def _terrain(chemin, course, argument: str = "", environ=None,
             ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/terrain [partielle|confirmation] [active]` : le prix M1 des paires
    OTC est-il prévisible par une règle simple ? Étude gelée (60e6ddaf),
    sans ZoneH1, en lecture seule sur la relève ; `confirmation` porte le
    regard unique sur sa seule piste (gel a477b555). Ni l'une ni l'autre ne
    lit le rejeu : la course n'est pas requise."""
    from maxprofit.live import terrain as tr
    mots = argument.lower().split()
    if "confirmation" in mots:
        return _sur_la_releve(
            chemin, "active" in mots, "🧭", "terrain",
            "Confirmation de la piste",
            lambda lue, active, nom: tr.confirmation(
                lue, active, course, nom_lecture=nom),
            environ, ouvrir_url)
    return _sur_la_releve(
        chemin, "active" in mots, "🧭", "terrain", "Étude du terrain",
        lambda lue, active, nom: tr.terrain(
            lue, active, course, nom_lecture=nom,
            partielle="partielle" in mots),
        environ, ouvrir_url)


def _engulfing(chemin, course, argument: str = "", environ=None,
               ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/engulfing [essai] [sans_ticks] [active]` : l'étude historique de
    l'Engulfing OTC (protocole 443c3410), recherche isolée en lecture seule
    sur la relève. Elle n'importe ni la course ni l'exécution des ordres.
    `essai` : le contrôle technique d'une minute, sans aucun taux."""
    from maxprofit.live import engulfing as en
    mots = argument.lower().split()
    return _sur_la_releve(
        chemin, "active" in mots, "🕯", "engulfing",
        "Essai Engulfing" if "essai" in mots else "Étude Engulfing",
        lambda lue, active, nom: en.etude(
            lue, active, course, nom_lecture=nom,
            avec_ticks="sans_ticks" not in mots, essai="essai" in mots,
            version=version_deployee.commit()),
        environ, ouvrir_url)


def _classiques(chemin, course, argument: str = "", environ=None,
                ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/classiques [essai|confirmation] [active]` : six stratégies
    classiques des options binaires sur l'OTC (protocole 1bb555d2), brutes
    et prudentes, recherche isolée en lecture seule sur la relève. `essai` :
    le contrôle technique, sans aucun taux ; `confirmation` : la piste F2
    prudente inverse à 1 min (gel 6c9e22d7), compte sans taux avant ses
    regards."""
    from maxprofit.live import classiques as cl
    mots = argument.lower().split()
    if "confirmation" in mots:
        return _sur_la_releve(
            chemin, "active" in mots, "🧪", "classiques",
            "Confirmation de la piste /classiques",
            lambda lue, active, nom: cl.confirmation(
                lue, active, course, nom_lecture=nom),
            environ, ouvrir_url)
    return _sur_la_releve(
        chemin, "active" in mots, "🧪", "classiques",
        "Essai /classiques" if "essai" in mots else "Stratégies classiques",
        lambda lue, active, nom: cl.etude(
            lue, active, course, nom_lecture=nom, essai="essai" in mots,
            version=version_deployee.commit()),
        environ, ouvrir_url)


def _classiques_avancement() -> str | None:
    """Où en est l'étude /classiques en cours (lu en mémoire)."""
    from maxprofit.live import classiques as cl
    return cl.avancement()


def _niveaux(chemin, course, argument: str = "", environ=None,
             ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/niveaux [essai] [active]` : les deux règles des vidéos du trader
    OTC (protocole afbcb91e) ; R1, l'entrée des vendeurs ou des acheteurs
    sur leur niveau, sous douze définitions objectives des niveaux ; R2, la
    continuation après un repli. Recherche isolée en lecture seule sur la
    relève ; `essai` : le contrôle technique, sans aucun taux."""
    from maxprofit.live import niveaux as nv
    mots = argument.lower().split()
    return _sur_la_releve(
        chemin, "active" in mots, "📏", "niveaux",
        "Essai /niveaux" if "essai" in mots else "Niveaux et continuation",
        lambda lue, active, nom: nv.etude(
            lue, active, course, nom_lecture=nom, essai="essai" in mots,
            version=version_deployee.commit()),
        environ, ouvrir_url)


def _niveaux_avancement() -> str | None:
    """Où en est l'étude /niveaux en cours (lu en mémoire)."""
    from maxprofit.live import niveaux as nv
    return nv.avancement()


def _cassure(chemin, course, argument: str = "", environ=None,
             ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/cassure [essai] [active]` : au toucher d'une zone de /niveaux, un
    signe connu avant le toucher sépare-t-il les cassures des retournements ?
    (protocole 14108d3b). Recherche isolée en lecture seule sur la relève ;
    `essai` : le contrôle technique, sans aucun taux."""
    from maxprofit.live import cassure as cs
    mots = argument.lower().split()
    return _sur_la_releve(
        chemin, "active" in mots, "🧱", "cassure",
        "Essai /cassure" if "essai" in mots else "Cassure ou retournement",
        lambda lue, active, nom: cs.etude(
            lue, active, course, nom_lecture=nom, essai="essai" in mots,
            version=version_deployee.commit()),
        environ, ouvrir_url)


def _cassure_avancement() -> str | None:
    """Où en est l'étude /cassure en cours (lu en mémoire)."""
    from maxprofit.live import cassure as cs
    return cs.avancement()


def _motifs(chemin, course, argument: str = "", environ=None,
            ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/motifs [essai] [active]` : la recherche automatique de motifs sur
    chaque minute des paires OTC (protocole 028f6370), 22 familles et deux
    scores, en lecture seule sur la relève ; `essai` : le contrôle
    technique, sans aucun taux."""
    from maxprofit.live import motifs as mf
    mots = argument.lower().split()
    return _sur_la_releve(
        chemin, "active" in mots, "🔬", "motifs",
        "Essai /motifs" if "essai" in mots else "Recherche de motifs",
        lambda lue, active, nom: mf.etude(
            lue, active, course, nom_lecture=nom, essai="essai" in mots,
            version=version_deployee.commit()),
        environ, ouvrir_url)


def _motifs_avancement() -> str | None:
    """Où en est la recherche /motifs en cours (lu en mémoire)."""
    from maxprofit.live import motifs as mf
    return mf.avancement()


def _echelles(chemin, course, argument: str = "", environ=None,
              ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/echelles [essai] [active]` : les échelles de l'imprévisibilité
    OTC, de 5 secondes à 1 heure (protocole b25ad6eb), en lecture seule sur
    la relève ; `essai` : le contrôle technique, sans aucun taux."""
    from maxprofit.live import echelles as ec
    mots = argument.lower().split()
    return _sur_la_releve(
        chemin, "active" in mots, "⏱", "echelles",
        "Essai /echelles" if "essai" in mots else "Étude des échelles",
        lambda lue, active, nom: ec.etude(
            lue, active, course, nom_lecture=nom, essai="essai" in mots,
            version=version_deployee.commit()),
        environ, ouvrir_url)


def _echelles_avancement() -> str | None:
    """Où en est l'étude /echelles en cours (lu en mémoire)."""
    from maxprofit.live import echelles as ec
    return ec.avancement()


def _imitation(chemin, course, argument: str = "", environ=None,
               ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/imitation [essai] [active]` : la méthode des traders des vidéos du
    29/11, codée règle par règle (protocole 704a7d5c), en lecture seule sur
    la relève ; `essai` : le contrôle technique, sans aucun taux."""
    from maxprofit.live import imitation as im
    mots = argument.lower().split()
    return _sur_la_releve(
        chemin, "active" in mots, "🎬", "imitation",
        "Essai /imitation" if "essai" in mots else "Imitation des vidéos",
        lambda lue, active, nom: im.etude(
            lue, active, course, nom_lecture=nom, essai="essai" in mots,
            version=version_deployee.commit()),
        environ, ouvrir_url)


def _imitation_avancement() -> str | None:
    """Où en est l'étude /imitation en cours (lu en mémoire)."""
    from maxprofit.live import imitation as im
    return im.avancement()


def _zones(chemin, course, argument: str = "", environ=None,
           ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/zones [essai] [active]` : les nouvelles zones clés Z1 et Z2,
    jugées dans les deux sens (protocole e1ba5bfc), en lecture seule sur la
    relève ; `essai` : le contrôle technique, sans aucun taux."""
    from maxprofit.live import zones as zn
    mots = argument.lower().split()
    return _sur_la_releve(
        chemin, "active" in mots, "🧭", "zones",
        "Essai /zones" if "essai" in mots else "Nouvelles zones clés",
        lambda lue, active, nom: zn.etude(
            lue, active, course, nom_lecture=nom, essai="essai" in mots,
            version=version_deployee.commit()),
        environ, ouvrir_url)


def _zones_avancement() -> str | None:
    """Où en est l'étude /zones en cours (lu en mémoire)."""
    from maxprofit.live import zones as zn
    return zn.avancement()


def _engulfing1(chemin, course, argument: str = "", environ=None,
                ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/engulfing1 [essai] [active]` : l'engulfing joué tout de suite, une
    minute, dans le sens de l'englobante ou à l'inverse (protocole
    b8061b09), en lecture seule sur la relève ; `essai` : le contrôle
    technique, sans aucun taux."""
    from maxprofit.live import engulfing1 as e1
    mots = argument.lower().split()
    return _sur_la_releve(
        chemin, "active" in mots, "⚡", "engulfing1",
        "Essai /engulfing1" if "essai" in mots else "Engulfing à une minute",
        lambda lue, active, nom: e1.etude(
            lue, active, course, nom_lecture=nom, essai="essai" in mots,
            version=version_deployee.commit()),
        environ, ouvrir_url)


def _engulfing1_avancement() -> str | None:
    """Où en est l'étude /engulfing1 en cours (lu en mémoire)."""
    from maxprofit.live import engulfing1 as e1
    return e1.avancement()


def _indices(chemin, course, argument: str = "", declarees=None, environ=None,
             ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/indices [active]` : ce que le passé du marché disait avant les pertes
    parties à l'opposé, l'entrée du mode strict rejouée partout, et l'échéance
    qu'il faut pour atteindre la nouvelle résistance.

    En lecture seule, sur toutes les bases qui répondent : les bases neuves
    n'ont que leurs sept derniers jours, le reste est sur les anciennes.
    `declarees` : voir `_sur_toutes_les_bases`."""
    from maxprofit.live import indices as ind
    return _sur_toutes_les_bases(
        chemin, "🔎", "Indices avant les pertes",
        lambda bases, illisibles: ind.etude(
            bases, course, illisibles=illisibles,
            version=version_deployee.commit()),
        argument, declarees, environ, ouvrir_url)


def _exporter(chemin, argument: str = "", declarees=None, environ=None,
              ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/exporter` : l'historique M1, les payouts et les ordres, en fichiers
    (`live.export`). En lecture seule, sur toutes les bases qui répondent."""
    from maxprofit.live import export
    return _sur_toutes_les_bases(
        chemin, "📦", "Export de l'historique",
        lambda bases, illisibles: export.exporter(bases,
                                                  illisibles=illisibles),
        argument, declarees, environ, ouvrir_url)


def _exporter_avancement() -> str | None:
    from maxprofit.live import export
    return export.avancement()


def _sur_toutes_les_bases(chemin, pastille: str, libelle: str, faire,
                          argument: str = "", declarees=None, environ=None,
                          ouvrir_url=None
                          ) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`faire(bases, illisibles)`, toutes les bases ouvertes en LECTURE SEULE.

    `declarees` : les (nom, url) relevés au démarrage, avant que le choix de la
    base active ne réécrive `DATABASE_URL` et n'en fasse oublier une."""
    from maxprofit.store import pool, postgres
    from maxprofit.store.db import open_read_only
    environ = os.environ if environ is None else environ
    ouvrir_url = ouvrir_url or postgres.ouvrir
    # À lignes égales, la première est lue : la relève ménage l'active.
    adresses = {} if "active" in argument.lower().split() else {
        "relève": environ.get(pool.ENV_RELEVE, "")}
    a_ouvrir = {nom: functools.partial(ouvrir_url, url)
                for nom, url in adresses.items() if url}
    a_ouvrir["active"] = functools.partial(open_read_only, chemin)
    if adresses:
        connues = {*adresses.values(),
                   pool.nettoyer_url(environ.get("DATABASE_URL") or "")}
        for nom, url in declarees or pool.bases_du_pool(environ):
            if url not in connues:
                connues.add(url)
                a_ouvrir[nom] = functools.partial(ouvrir_url, url)
    with _en_lecture_seule() as ouvrir:
        bases, illisibles = {}, {}
        for nom, fabrique in a_ouvrir.items():
            try:
                bases[nom] = ouvrir(fabrique)
            except Exception as erreur:                  # noqa: BLE001
                log.warning("%s : la base %s ne s'ouvre pas", libelle, nom,
                            exc_info=True)
                illisibles[nom] = ("quota épuisé"
                                   if pool.est_quota(str(erreur))
                                   else "ne répond pas")
        try:
            if not bases:
                raise BotError("aucune base ne répond")
            return faire(bases, illisibles)
        except Exception as erreur:                      # noqa: BLE001
            return _impossible(pastille, libelle, erreur)


def _indices_avancement() -> str | None:
    """Où en est l'étude /indices en cours (lu en mémoire)."""
    from maxprofit.live import indices as ind
    return ind.avancement()


def _verifier(chemin, course, argument: str = "", environ=None,
              ouvrir_url=None) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/verifier` suivi de trades OTC, un par ligne : les rejoue sur nos
    ticks réels, en LECTURE SEULE sur la base active (les heures récentes
    n'y manquent pas) et sur l'archive ou la relève, pour un jour que
    l'active n'a plus."""
    from maxprofit.live import verification as vf
    environ = os.environ if environ is None else environ
    if not _base_de_lecture(environ)[0]:
        return _sur_la_releve(
            chemin, True, "🔎", "verifier", "Vérification des trades",
            lambda lue, active, nom: vf.verifier(lue, argument),
            environ, ouvrir_url)
    return _sur_la_releve(
        chemin, False, "🔎", "verifier", "Vérification des trades",
        lambda lue, active, nom: vf.verifier(
            active if active is not None else lue, argument,
            secours=lue if active is not None else None),
        environ, ouvrir_url)


def _engulfing_avancement() -> str | None:
    """Où en est l'étude Engulfing en cours (lu en mémoire, sans requête)."""
    from maxprofit.live import engulfing as en
    return en.avancement()


def _base_de_lecture(environ, sonder=None) -> tuple[str, str]:
    """(url, nom) de la base que lisent les études, ou ("", "").

    La relève désignée au démarrage ; sinon, la plus à jour des AUTRES bases
    du pool, même pleine : une base pleine (1 Go Neon) refuse d'écrire, pas
    de se lire, et le pool l'écarte de la bascule, pas de la lecture. C'est
    alors une archive : chaque étude compare ses résumés jour par jour à
    ceux de l'active, et lit sur l'active les jours qui diffèrent."""
    from maxprofit.store import pool
    url = environ.get(pool.ENV_RELEVE, "")
    if url:
        return url, "relève"
    sonder = sonder or pool.sonder
    active = pool.nettoyer_url(environ.get("DATABASE_URL") or "")
    lisibles = []
    for nom, url in pool.bases_du_pool(environ):
        if url == active:
            continue
        etat = sonder(nom, url)
        if etat.joignable or etat.raison.startswith("pleine"):
            lisibles.append(etat)
    if not lisibles:
        return "", ""
    archive = max(lisibles, key=lambda e: (e.derniere_ts is not None,
                                           e.derniere_ts or 0))
    return archive.url, "archive"


def _sur_la_releve(chemin, sur_l_active: bool, pastille: str, commande: str,
                   libelle: str, faire, environ=None, ouvrir_url=None
                   ) -> tuple[str, list[tuple[bytes, str, str]]]:
    """Ouvre la relève (ou, sans relève, l'archive : voir `_base_de_lecture`)
    et l'active en LECTURE SEULE, et rend `faire(lue, active, nom de la base
    lue)`. Sur l'active seule si demandé ; sans active joignable, la copie
    est dite non vérifiée."""
    from maxprofit.store import postgres
    from maxprofit.store.db import open_read_only
    environ = os.environ if environ is None else environ
    ouvrir_url = ouvrir_url or postgres.ouvrir
    url_releve, nom_lu = (("", "") if sur_l_active
                          else _base_de_lecture(environ))
    if not sur_l_active and not url_releve:
        return (f"{pastille} Aucune relève déclarée ou joignable au "
                f"démarrage, ni d'autre base lisible. /{commande} active lit "
                f"tout sur la base active (son quota de transfert)."), []
    try:
        with _en_lecture_seule() as ouvrir:
            try:
                active = ouvrir(lambda: open_read_only(chemin))
            except Exception as erreur:                  # noqa: BLE001
                if sur_l_active:
                    raise
                log.warning("%s : l'active ne répond pas (%s) ; copie non "
                            "vérifiée", libelle, erreur)
                active = None
            if sur_l_active:
                return faire(active, None, "active")
            releve = ouvrir(lambda: ouvrir_url(url_releve))
            return faire(releve, active, nom_lu)
    except Exception as erreur:                          # noqa: BLE001
        return _impossible(pastille, libelle, erreur)


def _impossible(pastille: str, libelle: str, erreur: Exception
                ) -> tuple[str, list[tuple[bytes, str, str]]]:
    import html
    log.error("%s impossible", libelle, exc_info=erreur)
    cause = (str(erreur).splitlines() or [repr(erreur)])[0][:300]
    return f"{pastille} {libelle} impossible : {html.escape(cause)}", []


@contextlib.contextmanager
def _en_lecture_seule():
    """Donne `ouvrir(fabrique)` : la connexion que rend `fabrique`, mise en
    LECTURE SEULE, et fermée à la sortie du bloc."""
    from maxprofit.store import postgres
    from maxprofit.store.diagnostic_stockage import lecture_seule
    ouvertes = []

    def ouvrir(fabrique):
        conn = fabrique()
        ouvertes.append(conn)
        lecture_seule(conn)
        if postgres.est_postgres(conn):
            # Une requête qui ne revient pas ne doit pas figer la passe :
            # le serveur l'interrompt, et l'erreur est rapportée.
            conn.execute(f"SET statement_timeout = "
                         f"'{DELAI_MAX_REQUETE_SEC}s'")
        return conn

    try:
        yield ouvrir
    finally:
        for conn in ouvertes:
            try:
                conn.close()
            except Exception:                            # noqa: BLE001
                pass


def _ligne_stockage(tailles: dict) -> str | None:
    """« Stockage : 312 Mo sur 512 (61 %) — chemins de ticks 190 Mo, … ».
    Chaque relève reçoit tout l'historique : c'est ce chiffre qui dit combien
    de temps une base gratuite peut encore le contenir."""
    total = tailles.get("total")
    if not total:
        return None
    try:
        quota = float(os.environ.get(ENV_QUOTA_STOCKAGE, "")
                      or QUOTA_STOCKAGE_MO_DEFAUT)
    except ValueError:
        quota = QUOTA_STOCKAGE_MO_DEFAUT
    mo = total / 2 ** 20
    alerte = "⚠ " if quota and mo >= 0.8 * quota else ""
    detail = ", ".join(
        f"{NOMS_TABLES.get(t, t)} {v / 2 ** 20:.0f} Mo"
        for t, v in list((tailles.get("tables") or {}).items())[:3])
    return (f"Stockage : {alerte}{mo:.0f} Mo sur {quota:.0f} "
            f"({100 * mo / quota:.0f} %)" if quota else
            f"Stockage : {mo:.0f} Mo") + (f" — {detail}" if detail else "")


def _duree_h(secondes: float) -> str:
    heures = secondes / 3600
    if heures < 1:
        return f"{secondes / 60:.0f} min"
    return f"{heures:.1f} h"


def _oui_non(valeur) -> str:
    """Le champ qui manquait le plus.

    Le catalogue des actifs est public : il arrive même sans compte valide, et
    c'est ce qui rendait la panne invisible. Le solde, lui, n'arrive qu'après
    authentification.
    """
    if valeur is None:
        return "inconnu"
    return "oui" if valeur else "NON — aucun tick ne sera diffusé"


def _verdict_point_d_acces(etat: dict) -> str:
    """Dire si la substitution a pris, plutôt que de laisser deviner.

    Un point d'accès demandé mais non appliqué se lisait exactement comme un
    point d'accès appliqué : `/diag` affichait le nom demandé et l'URL réelle,
    et il fallait connaître la table des adresses par cœur pour voir qu'elles
    ne concordaient pas.
    """
    demandee, reelle = etat.get("url_demandee"), etat.get("url")
    if not demandee:
        return "(point d'accès par défaut)"
    if not reelle:
        return "⏳ Connexion pas encore établie."
    if reelle == demandee:
        return "✅ Substitution appliquée."
    return (f"❌ <b>Substitution NON appliquée</b> — demandé "
            f"<code>{demandee}</code>. L'expérience n'a pas eu lieu.")


async def _diagnostic(superviseur: Superviseur) -> str:
    """Ce que la bibliothèque du broker a reçu, sans interprétation.

    Quand la collecte est connectée, abonnée et muette, une seule question
    tranche : le tampon de la bibliothèque se remplit-il ? S'il se remplit, la
    panne est chez nous, dans le drainage — et ça se répare. S'il reste vide, le
    broker n'envoie rien à cette adresse, et aucune correction de notre côté n'y
    changera quoi que ce soit.

    Cette commande existe parce qu'on a passé plusieurs jours à supposer, faute
    de pouvoir regarder à l'intérieur d'un processus qui tourne ailleurs.
    """
    source = getattr(superviseur.collecteur, "source", None)
    mesurer = getattr(source, "diagnostic", None)
    if mesurer is None:
        return ("<b>Diagnostic indisponible</b>\n\n"
                "La source active ne sait pas se mesurer (source simulée ?).")

    etat = mesurer()
    lignes = [
        "<b>Intérieur du client du broker</b>",
        "",
        f"Socket connecté : {etat.get('connecte')}",
        f"Compte authentifié : {_oui_non(etat.get('authentifie'))}",
        f"Point d'accès demandé : {etat.get('region')}",
        f"Réellement connecté à :\n<code>{etat.get('url') or 'url inconnue'}</code>",
        _verdict_point_d_acces(etat),
        f"Actifs connus de la bibliothèque : {etat.get('cles_bibliotheque')}",
        f"Paires souscrites : {len(etat.get('souscrites') or ())}",
        "",
    ]
    tampons = etat.get("tampons") or {}
    if not tampons:
        lignes.append("Aucun tampon : rien n'est souscrit.")
        return "\n".join(lignes)

    total = 0
    for nom, mesure in tampons.items():
        recus, lus = mesure["ticks"], mesure["lus"]
        total += recus
        lignes.append(f"<code>{nom}</code> — reçus {recus}, lus {lus}, "
                      f"historique {mesure['history']}")

    lignes.append("")
    if total == 0:
        lignes.append(
            "⚠️ <b>Zéro tick reçu par la bibliothèque elle-même.</b>\n"
            "Le problème est en amont de notre code : le broker accepte la "
            "connexion et l'abonnement, mais ne diffuse rien vers cette "
            "adresse."
        )
    else:
        lignes.append(
            "✅ La bibliothèque reçoit des ticks. S'ils n'arrivent pas en base, "
            "la panne est dans notre drainage — donc réparable."
        )
    return "\n".join(lignes)


def _derniers_payouts(chemin, paires) -> dict:
    """Le dernier relevé de payout de chaque paire : (instant, payout,
    ouverte). Lecture seule, une requête indexée par paire."""
    from maxprofit.store.db import open_read_only
    sortie: dict = {}
    try:
        conn = open_read_only(chemin)
    except Exception:                                    # noqa: BLE001
        return sortie
    try:
        for paire in paires:
            ligne = conn.execute(
                "SELECT ts_sec, payout_pct, is_open FROM payouts "
                "WHERE pair = ? ORDER BY ts_sec DESC LIMIT 1",
                (paire,)).fetchone()
            if ligne is not None:
                sortie[paire] = (int(ligne[0]), int(ligne[1]), int(ligne[2]))
    except Exception:                                    # noqa: BLE001
        pass
    finally:
        conn.close()
    return sortie


def _pourquoi_absentes(collecteur, souscrites, etats) -> list[str]:
    """Les paires épinglées non suivies, et ce que le code permet d'en dire
    (`Collector.refresh_pairs`) : fermée au broker, inconnue du catalogue, ou
    coupée par le plafond d'abonnements après un refus du broker."""
    fixes = list(getattr(getattr(collecteur, "cfg", None), "paires_fixes",
                         ()) or ())
    if not fixes:
        return []
    import time as _time
    plafond = getattr(collecteur, "_plafond_abonnements", None)
    lignes = ["", f"Épinglées (PAIRES_FIXES) : {len(fixes)} ; plafond "
                  f"d'abonnements : {plafond if plafond is not None else 'aucun'}"]
    for rang, nom in enumerate(fixes, start=1):
        if nom in souscrites:
            continue
        etat = etats.get(nom)
        if etat is None:
            cause = "aucun relevé de payout : inconnue du catalogue ?"
        elif not etat[2]:
            cause = "FERMÉE au dernier relevé du broker"
        elif plafond is not None and rang > plafond:
            cause = ("coupée par le plafond d'abonnements (refus du broker), "
                     "jusqu'au prochain redémarrage")
        else:
            cause = "ouverte au dernier relevé : cause non établie"
        releve = ("" if etat is None else
                  f" — dernier relevé {_time.strftime('%d/%m %H:%M', _time.gmtime(etat[0]))}"
                  f" UTC, payout {etat[1]} %")
        lignes.append(f"• {nom} (rang {rang}/{len(fixes)}) : {cause}{releve}")
    return lignes


async def _paires(superviseur: Superviseur, chemin=None,
                  echange=None) -> str:
    """Ce à quoi la collecte est réellement abonnée.

    Répond à la question qu'aucun compteur global ne tranche : le collecteur
    tourne peut-être, mais suit-il les bonnes paires ? Le week-end, seules les
    paires OTC cotent, et le seuil de payout peut n'en laisser aucune. Les
    paires épinglées absentes sont listées avec leur dernier relevé.
    `echange` : les paires que le bot a remplacées au démarrage
    (`hosting.remplacement.Echange`).
    """
    remplacantes = echange.remplacantes if echange else {}
    collecteur = superviseur.collecteur
    souscrites = list(getattr(collecteur, "subscribed", []) or [])
    fixes = list(getattr(getattr(collecteur, "cfg", None), "paires_fixes",
                         ()) or ())
    manquantes = [p for p in fixes if p not in souscrites]
    etats = (await asyncio.to_thread(_derniers_payouts, chemin, manquantes)
             if manquantes and chemin is not None else {})
    if not souscrites:
        return ("<b>Aucune paire suivie</b>\n\n"
                "Soit la collecte n'a pas démarré, soit aucune paire n'atteint "
                "le payout minimal à cette heure. Le week-end, seules les "
                "paires OTC cotent.")
    lignes = [f"<b>{len(souscrites)} paire(s) suivie(s)</b>", ""]
    lignes += [f"• {nom}" + (f" (remplace {remplacantes[nom]})"
                              if nom in remplacantes else "")
               for nom in souscrites[:30]]
    if len(souscrites) > 30:
        lignes.append(f"… et {len(souscrites) - 30} autres")
    lignes += _pourquoi_absentes(collecteur, souscrites, etats)
    if echange and echange.a_coller:
        lignes += ["", echange.a_coller]
    return "\n".join(lignes)


def main(argv: list[str] | None = None) -> int:
    # AVANT de construire les arguments, pas après. Plusieurs défauts sont lus
    # dans l'environnement au moment où `add_argument` s'exécute ; les charger
    # ensuite revenait à ignorer le `.env` en silence. Sur un hébergeur les
    # variables sont déjà dans l'environnement, donc rien ne se voyait — c'est
    # exactement le genre de bug qui n'apparaît que sur le poste de quelqu'un.
    charger_env_local()

    ap = argparse.ArgumentParser(
        description="Processus hébergé : collecteur + sonde HTTP",
    )
    ap.add_argument("--source", choices=["sim", "po"], default="sim")
    ap.add_argument("--db", default=None,
                    help="Chemin de la base. Par défaut : $TRADING_DB_PATH.")
    ap.add_argument("--min-payout", type=int,
                    default=_depuis_env("MIN_PAYOUT_PCT"),
                    help="Payout minimal. Obligatoire, via --min-payout ou "
                         "$MIN_PAYOUT_PCT : aucune valeur par défaut sur ce qui "
                         "touche à l'argent (spec §5).")
    ap.add_argument("--max-paires", type=int,
                    default=int(os.environ.get("MAX_PAIRES", "4") or 4),
                    help="Nombre maximal de paires souscrites (défaut : 8, ou "
                         "$MAX_PAIRES).")
    ap.add_argument("--paires", default="",
                    help="Paires à suivre en permanence, séparées par des "
                         "virgules (ou $PAIRES_FIXES).")
    ap.add_argument("--sans-ticks", action="store_true",
                    default=os.environ.get("STOCKER_TICKS", "1").strip() == "0",
                    help="N'écrit pas les ticks bruts (97,6 %% du volume). "
                         "Ou $STOCKER_TICKS=0.")
    ap.add_argument("--sync-sec", type=int,
                    default=int(os.environ.get("TURSO_SYNC_SEC", "0") or 0),
                    help="Intervalle de synchronisation vers Turso, en "
                         "secondes (défaut : 300, ou $TURSO_SYNC_SEC).")
    ap.add_argument("--duration", type=int, default=0,
                    help="Arrêt automatique après N secondes (0 = illimité)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        # stdout et non stderr, le défaut de logging. Deux raisons : c'est la
        # convention des applications en conteneur, et sous PowerShell une
        # redirection `2>&1` sur un exécutable natif enveloppe CHAQUE ligne
        # dans un objet d'erreur, rendant le journal illisible et faisant
        # croire à une avalanche de pannes.
        stream=sys.stdout,
    )

    # Le pool de bases Neon : AVANT que quoi que ce soit n'ouvre
    # `DATABASE_URL`, puisque c'est cette variable que le choix réécrit.
    # Une seule URL déclarée : rien ne change.
    try:
        args.rotation = Rotation.au_demarrage()
    except Exception:                            # noqa: BLE001
        log.exception("Pool de bases : choix impossible, DATABASE_URL "
                      "inchangée.")
        args.rotation = None

    if args.min_payout is None:
        log.error("Payout minimal non fourni : passez --min-payout ou "
                  "définissez MIN_PAYOUT_PCT. Aucune valeur par défaut n'est "
                  "appliquée (spec §5).")
        return 2

    try:
        return asyncio.run(_servir(args))
    except BotError as erreur:
        log.error("%s", erreur)
        return 2
    except KeyboardInterrupt:
        return 0


def _depuis_env(nom: str) -> int | None:
    brut = os.environ.get(nom, "").strip()
    if not brut:
        return None
    try:
        return int(brut)
    except ValueError:
        return None


if __name__ == "__main__":
    sys.exit(main())
