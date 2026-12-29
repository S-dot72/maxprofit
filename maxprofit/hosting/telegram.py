"""
Bot Telegram d'EXPLOITATION — surveillance et renouvellement du jeton.

**Ce n'est pas l'étape 8.** Le §4 conditionne le bot de signaux à une étape 7
concluante, et cette règle est intacte : ce bot n'émet aucun signal, ne connaît
aucune stratégie et n'a accès à aucun résultat de backtest. Il surveille un
processus et transporte un jeton de session. Le §0 est respecté à la lettre —
« le module Telegram n'a aucune logique métier : il formate et envoie ».

--- Ce qui est automatisable, et ce qui ne l'est pas -----------------------

La capture d'un SSID passe par une connexion navigateur : identifiants, parfois
un CAPTCHA. Dans un conteneur sans écran, c'est impossible. « Renouvellement
automatique » ne peut donc pas vouloir dire que le serveur se reconnecte seul —
sauf à stocker le mot de passe du broker sur la plateforme d'hébergement, ce qui
échangerait un inconvénient de dix secondes contre une exposition permanente, et
casserait au premier CAPTCHA.

Ce que ce bot automatise, c'est tout le reste :

le serveur détecte l'expiration  -> alerte poussée sur votre téléphone
vous capturez le jeton en local  -> dix secondes, une commande
vous l'envoyez par /ssid         -> le serveur reprend seul la collecte

Plus de redéploiement, plus de variable d'environnement à éditer dans un tableau
de bord, plus de surveillance de terminal.

--- Pas de python-telegram-bot --------------------------------------------

L'API Bot de Telegram est du REST : deux points d'entrée suffisent ici,
`getUpdates` en longue attente et `sendMessage`. `aiohttp` est déjà une
dépendance du projet pour la sonde HTTP. Ajouter `python-telegram-bot` et ses
dépendances transitives pour deux appels irait contre la même logique que le
`requirements.txt` : n'installer que ce qui est réellement importé.

--- Sécurité --------------------------------------------------------------

Deux points, tous deux nécessaires plutôt que prudents.

Le bot accepte PLUSIEURS opérateurs, et aucun identifiant n'est codé dans la
configuration : on s'inscrit avec un code, par `/start <code>`. Mais tous n'ont
pas les mêmes droits, et c'est essentiel — sans rôles, quiconque s'inscrit
pourrait installer un jeton de session, c'est-à-dire détourner la collecte vers
un autre compte de courtier. Voir `hosting/operateurs.py`.

ADMIN         tout, y compris installer un jeton
OBSERVATEUR   consulter l'état et les paires ; rien d'autre

Un message venant d'un inconnu reçoit la marche à suivre pour s'inscrire, et
rien d'autre : ni état, ni paires, ni indice sur ce que fait le bot.

Un SSID envoyé par Telegram transite par les serveurs de Telegram et reste dans
l'historique de la conversation. Le bot EFFACE donc le message dès qu'il l'a
traité. Cela ne l'efface pas des serveurs de Telegram, et il faut le savoir :
c'est une raison de plus pour n'utiliser qu'un compte de démonstration.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Awaitable, Callable

from maxprofit.hosting import version as version_deployee
from maxprofit.hosting.operateurs import Role, TropDAdmins
from maxprofit.hosting.pilotage import REGLAGES

import aiohttp

log = logging.getLogger("hosting.telegram")

API = "https://api.telegram.org/bot{jeton}/{methode}"

#: Durée de la longue attente sur `getUpdates`. Telegram garde la requête
#: ouverte jusqu'à ce qu'un message arrive : c'est du temps réel sans sondage,
#: et sans consommer de CPU.
ATTENTE_LONGUE_SEC = 50

#: Après une erreur réseau, on ne réessaie pas immédiatement — le bot doit
#: survivre à une coupure sans marteler l'API.
BACKOFF_MAX_SEC = 60


#: Telegram refuse un message de plus de 4 096 caractères ; marge gardée.
LONGUEUR_MAX = 4000


def _unites(texte: str) -> list[str]:
    """Les lignes du texte, un bloc `<pre>` comptant pour UNE : coupé en
    deux messages, il laisserait une balise ouverte que Telegram refuse."""
    unites: list[str] = []
    bloc: list[str] | None = None
    for ligne in texte.split("\n"):
        if bloc is not None:
            bloc.append(ligne)
            if "</pre>" in ligne:
                unites.append("\n".join(bloc))
                bloc = None
        elif "<pre>" in ligne and "</pre>" not in ligne:
            bloc = [ligne]
        else:
            unites.append(ligne)
    if bloc is not None:
        unites.append("\n".join(bloc))
    return unites


def _decouper(texte: str, longueur: int) -> list[str]:
    """Des morceaux de `longueur` au plus, coupés entre deux lignes."""
    morceaux, courant = [], ""
    for ligne in _unites(texte):
        while len(ligne) > longueur:
            if courant:
                morceaux.append(courant)
                courant = ""
            morceaux.append(ligne[:longueur])
            ligne = ligne[longueur:]
        essai = f"{courant}\n{ligne}" if courant else ligne
        if len(essai) > longueur:
            morceaux.append(courant)
            courant = ligne
        else:
            courant = essai
    if courant or not morceaux:
        morceaux.append(courant)
    return morceaux


def _sans_balises(texte: str) -> str:
    import html
    import re
    return html.unescape(re.sub(r"</?(b|i|u|s|code|pre)>", "", texte))


class ClientTelegram:
    """Le strict nécessaire de l'API Bot : envoyer, recevoir, effacer."""

    def __init__(self, jeton: str, session: aiohttp.ClientSession):
        self._jeton = jeton
        self._session = session

    async def _appeler(self, methode: str, **params):
        url = API.format(jeton=self._jeton, methode=methode)
        delai = aiohttp.ClientTimeout(total=ATTENTE_LONGUE_SEC + 15)
        async with self._session.post(url, json=params, timeout=delai) as reponse:
            donnees = await reponse.json()
        if not donnees.get("ok"):
            raise RuntimeError(
                f"Telegram a refusé {methode} : "
                f"{donnees.get('description', donnees)}"
            )
        return donnees.get("result")

    async def envoyer(self, chat_id: str, texte: str,
                      clavier: list[list[str]] | None = None) -> None:
        """Envoie `texte`, en HTML, découpé si besoin.

        ⚠ UN MESSAGE REFUSÉ NE S'AFFICHE PAS, ET PERSONNE NE LE VOIT. `/lecons`
        ne répondait plus rien : son tableau écrivait « (< -1.2) », Telegram
        prenait le « < » pour une balise et rejetait tout le message. Deux
        filets : au-delà de `LONGUEUR_MAX` le texte est découpé ligne à
        ligne ; un HTML refusé est renvoyé en texte brut, balises retirées.
        """
        for morceau in _decouper(texte, LONGUEUR_MAX):
            params = {"chat_id": chat_id, "text": morceau,
                      "parse_mode": "HTML"}
            if clavier:
                params["reply_markup"] = {
                    "keyboard": [[{"text": b} for b in ligne]
                                 for ligne in clavier],
                    "resize_keyboard": True,
                }
            try:
                await self._appeler("sendMessage", **params)
            except RuntimeError as erreur:
                if "parse" not in str(erreur).lower():
                    raise
                log.warning("HTML refusé par Telegram (%s) : renvoi en texte "
                            "brut.", erreur)
                params.pop("parse_mode")
                params["text"] = _sans_balises(morceau)
                await self._appeler("sendMessage", **params)

    async def envoyer_photo(self, chat_id: str, png: bytes,
                            legende: str = "") -> None:
        """Envoie une image PNG, avec sa légende en HTML."""
        url = API.format(jeton=self._jeton, methode="sendPhoto")
        formulaire = aiohttp.FormData()
        formulaire.add_field("chat_id", str(chat_id))
        if legende:
            formulaire.add_field("caption", legende[:1024])
            formulaire.add_field("parse_mode", "HTML")
        formulaire.add_field("photo", png, filename="ordre.png",
                             content_type="image/png")
        delai = aiohttp.ClientTimeout(total=60)
        async with self._session.post(url, data=formulaire,
                                      timeout=delai) as reponse:
            donnees = await reponse.json()
        if not donnees.get("ok"):
            raise RuntimeError(f"Telegram a refusé sendPhoto : "
                               f"{donnees.get('description', donnees)}")

    async def envoyer_document(self, chat_id: str, contenu: bytes, nom: str,
                               legende: str = "") -> None:
        """Envoie un fichier (la fiche CSV de /audit)."""
        url = API.format(jeton=self._jeton, methode="sendDocument")
        formulaire = aiohttp.FormData()
        formulaire.add_field("chat_id", str(chat_id))
        if legende:
            formulaire.add_field("caption", legende[:1024])
        formulaire.add_field("document", contenu, filename=nom,
                             content_type="text/csv")
        delai = aiohttp.ClientTimeout(total=120)
        async with self._session.post(url, data=formulaire,
                                      timeout=delai) as reponse:
            donnees = await reponse.json()
        if not donnees.get("ok"):
            raise RuntimeError(f"Telegram a refusé sendDocument : "
                               f"{donnees.get('description', donnees)}")

    async def effacer(self, chat_id: str, message_id: int) -> None:
        """Efface un message. Utilisé sur ceux qui portent un SSID.

Échoue silencieusement : un message trop ancien ou déjà effacé n'est pas
un incident, et le faire remonter interromprait le traitement du jeton
justement en train d'être installé.
"""
        try:
            await self._appeler("deleteMessage", chat_id=chat_id,
                                message_id=message_id)
        except Exception as erreur:                      # noqa: BLE001
            log.debug("Message %s non effacé : %s", message_id, erreur)

    async def declarer_commandes(self, commandes) -> None:
        """Fait apparaître le bouton ☰ Menu dans le client Telegram.

Échoue sans conséquence : un menu absent est un désagrément, pas une
panne, et le bot doit démarrer même si Telegram est momentanément
injoignable — c'est justement quand tout va mal qu'on a besoin de ses
alertes.
"""
        try:
            await self._appeler("setMyCommands", commands=[
                {"command": nom, "description": texte} for nom, texte in commandes
            ])
        except Exception as erreur:                      # noqa: BLE001
            log.warning("Menu non déclaré : %s", erreur)

    async def recevoir(self, depuis: int) -> list[dict]:
        return await self._appeler(
            "getUpdates", offset=depuis, timeout=ATTENTE_LONGUE_SEC,
            allowed_updates=["message"],
        )


#: Clavier affiché sous la zone de saisie. Des libellés, pas des commandes :
#: on tape rarement « /etat » au téléphone.
CLAVIER = [["📊 État", "🎯 Plan"], ["📈 Paires", "❓ Aide"], ["🔑 Renouveler le jeton"]]

#: Commandes déclarées à Telegram par `setMyCommands`. C'est ce qui fait
#: apparaître le bouton ☰ Menu à gauche de la zone de saisie, et l'autocomplétion
#: quand on tape « / ». Sans cet appel, les commandes fonctionnent mais restent
#: invisibles — il faut les connaître pour s'en servir.
COMMANDES = [
    # `/start` d'abord : c'est la seule commande qu'un inconnu puisse utiliser,
    # et elle manquait au menu. Un bot dont la porte d'entrée n'est pas listée
    # oblige à la deviner.
    ("start", "Demander l'accès"),
    ("etat", "État de la collecte"),
    ("plan", "Résultats du plan seulement : solde, jour, sessions, derniers ordres"),
    ("configuration", "Le réglage du bot et sa projection à 30 jours"),
    ("configurer", "Régler le bot pas à pas"),
    ("mode", "plan ou trading (trading seul) (admin)"),
    ("compte", "demo ou reel (admin)"),
    ("capital", "Capital d'un nouveau plan, ex. /capital 250 (admin)"),
    ("risque", "N gagnants sur M trades, ex. /risque 1/7 (admin)"),
    ("sessions", "Sessions par jour, ex. /sessions 6 (admin)"),
    ("pas", "Pas de martingale par session, ex. /pas 3 (admin)"),
    ("filtres", "Filtres de qualité des signaux : /filtres qualite (admin)"),
    ("entree_englobante", "N'entrer que sur une englobante M1 : gagne plus souvent au rejeu, deux fois moins d'ordres (admin)"),
    ("entree_normale", "Entrer dès le signal : plus d'ordres (admin)"),
    ("demarrer", "Lancer la course, ou reprendre le plan arrêté (admin)"),
    ("demarrer_nouveau", "Nouveau plan au jour 1, sur le même capital (admin)"),
    ("arreter", "Arrêter la course, la collecte continue (admin)"),
    ("paires", "Paires actuellement suivies"),
    ("diag", "Ce que la bibliotheque recoit vraiment (admin)"),
    ("ssid", "Installer un nouveau jeton de session (admin)"),
    ("operateurs", "Qui a accès au bot (admin)"),
    ("revoquer", "Retirer un accès (admin)"),
    ("approuver", "Approuver une demande d'accès (admin)"),
    ("refuser", "Refuser une demande d'accès (admin)"),
    ("rapatrier", "Importer du broker les ordres absents du journal (admin)"),
    ("reprendre", "Remettre en route la session interrompue (admin)"),
    ("lecons", "Ce que le bot a appris de l'historique"),
    ("simulation", "Martingale 3 / 2 pas / sans, simulées sur l'historique"),
    ("bilan", "Taux de réussite réel des ordres, par période et par paire"),
    ("series", "Ce qui nous fait perdre : séries de pertes, pas de martingale, cas par cas"),
    ("strict", "Le mode strict après 2 pertes : ses passages, ses ordres, ses faiblesses"),
    ("recaler", "Aligner le solde du plan sur celui du broker, même campagne (admin)"),
    ("classement", "Les N meilleures paires à coller dans PAIRES_FIXES ; « épinglées » ou une liste de paires : part du temps au payout maximum"),
    ("stockage", "Place occupée, croissance, répétitions des payouts"),
    ("echeances", "5, 10 ou 15 min, selon la distance de la résistance"),
    ("laboratoire", "Variantes de la stratégie jugées sur des jours jamais vus"),
    ("experiences", "La référence jouée face à une variable à la fois"),
    ("audit", "Fiche de chaque signal rejoué, et d'où viennent les pertes"),
    ("stabilite", "La référence semaine par semaine, et le premier pas"),
    ("protocole", "Protocole OTC : qualité des données, RSI/MACD/ATR, gel"),
    ("potentiel", "Potentiel de zone, expiration dynamique, Stochastic"),
    ("reference8", "Mission Reference 8 : confirmation, B/C/E, échéances"),
    ("entrees", "Entrées T0 à T3 : le retard de la confirmation M1"),
    ("simples", "Momentum 7 bougies, croisement de moyennes, Bollinger"),
    ("ticks", "Étape 0 : qualité des ticks, en lecture seule"),
    ("micro_essai", "Étape 3 : contrôles préalables, lecture seule (admin)"),
    ("micro_selection", "Étape 3 : passe de sélection et gel 2 (admin)"),
    ("historique_ticks", "Ticks par paire et par heure, 7 jours (admin)"),
    ("rapprochement", "Signaux du proxy ↔ ordres réels du broker (admin)"),
    ("bougies", "Tendance M1 et 50 bougies avant l'entrée (admin)"),
    ("incluses", "Épreuve gelée de la piste des bougies incluses (admin)"),
    ("graphiques", "Revue de graphiques à l'aveugle, gagnants et perdants (admin)"),
    ("terrain", "Le prix OTC est-il prévisible ? Étude gelée, sans ZoneH1 (admin)"),
    ("engulfing", "Étude Engulfing OTC en lecture seule ; « /engulfing essai » : contrôle d'une minute (admin)"),
    ("engulfing1", "L'engulfing joué tout de suite, une minute, dans son sens ou à l'inverse ; « essai » (admin)"),
    ("classiques", "Six stratégies classiques sur l'OTC, en lecture seule ; « essai », « confirmation » (admin)"),
    ("niveaux", "Niveaux des vendeurs et des acheteurs, continuation après repli ; « essai » (admin)"),
    ("cassure", "Cassure ou retournement au toucher d'une zone : dix signes et deux scores ; « essai » (admin)"),
    ("verifier", "Rejouer des trades OTC (les vôtres, ceux d'un trader ou d'un canal) sur nos ticks réels (admin)"),
    ("motifs", "Recherche automatique de motifs sur chaque minute OTC : 22 familles, 2 scores ; « essai » (admin)"),
    ("echelles", "Le dernier mouvement annonce-t-il le suivant ? De 5 s à 1 h, aux ticks ; « essai » (admin)"),
    ("imitation", "La méthode des traders des vidéos, codée et testée sur toutes les paires ; « essai » (admin)"),
    ("zones", "Nouvelles zones clés (temps passé au prix, zones respectées trois fois), rebond et cassure ; « essai » (admin)"),
    ("indices", "Ce que le passé disait avant nos pertes, l'entrée englobante, et l'échéance (admin)"),
    ("exporter", "Tout l'historique en fichiers, pour chercher ailleurs une stratégie gagnante (admin)"),
    ("transfert", "Transfert sortant de Neon par consommateur (admin)"),
    ("decision", "Décision de production : critères, volumes, dates"),
    ("aide", "Comment ça marche"),
]

AIDE = (
    "<b>Bot d'exploitation</b>\n\n"
    "Il surveille une collecte de données. Il n'envoie aucun signal de trading "
    "et ne connaît aucune stratégie.\n\n"
    "<b>Commandes</b>\n"
    "/etat — état de la collecte\n"
    "/paires — paires actuellement suivies\n"
    "/aide — ce message\n\n"
    "<b>Réglage du bot</b>\n"
    "/configurer — régler pas à pas\n"
    "/configuration — le réglage et sa projection à 30 jours\n"
    "/mode, /compte, /capital, /risque, /sessions — modifier\n"
    "/entree_englobante, /entree_normale — par quoi le bot entre\n"
    "/demarrer — lancer ou reprendre · /arreter — arrêter\n"
    "/demarrer_nouveau — nouveau plan, sur le même capital\n\n"
    "<b>Administration</b>\n"
    "/ssid <i>jeton</i> — installer un nouveau jeton de session\n"
    "/operateurs — qui a accès\n"
    "/revoquer <i>id</i> — retirer un accès\n"
    "/approuver <i>id</i> — approuver une demande\n"
    "/refuser <i>id</i> — refuser une demande"
)

RESERVE_ADMIN = (
    "🔒 <b>Réservé aux administrateurs</b>\n\n"
    "Installer un jeton revient à choisir quel compte de courtier est "
    "collecté : cette commande n'est pas ouverte aux observateurs."
)

#: Ce que voit un inconnu. Il n'y est PAS question de code d'accès.
#:
#: L'ancien texte expliquait la syntaxe `/start <code>` à tout le monde. Or
#: qui possède un code sait déjà quoi en faire : on ne l'apprenait donc qu'à
#: ceux qui n'en ont pas, en leur signalant du même coup qu'un code existe et
#: qu'il ouvre davantage que la file d'attente. C'est une invitation à
#: chercher, pour un bénéfice nul.
#: Durée pendant laquelle une alerte STRICTEMENT identique n'est pas renvoyée.
#: Une demi-heure : assez pour absorber une boucle de redémarrages, assez peu
#: pour qu'une panne qui dure se rappelle au souvenir.
SILENCE_ALERTE_SEC = 1800

#: Combien de temps, après « /capital » seul, le message suivant est lu comme
#: la valeur demandée.
ATTENTE_VALEUR_SEC = 600

INSCRIPTION = (
    "🔒 <b>Accès réservé</b>\n\n"
    "Ce bot surveille une installation privée.\n\n"
    "Envoyez <code>/start</code> pour demander l'accès : un administrateur "
    "recevra votre demande."
)

DEMANDE_DEPOSEE = (
    "📨 <b>Demande envoyée</b>\n\n"
    "Un administrateur doit approuver votre accès. Vous serez prévenu ici."
)

ATTENTE_APPROBATION = (
    "⏳ <b>Demande en attente</b>\n\n"
    "Votre accès n'a pas encore été approuvé."
)

INSTRUCTIONS_JETON = (
    "<b>Renouveler le jeton</b>\n\n"
    "Sur votre ordinateur, dans le dossier du projet :\n\n"
    "<code>.\\.venv\\Scripts\\python.exe outils\\capturer_ssid.py --afficher</code>\n\n"
    "Copiez la ligne affichée après <code>POCKET_OPTION_SSID=</code> et "
    "renvoyez-la ici précédée de <code>/ssid</code> :\n\n"
    "<code>/ssid 42[\"auth\",{...}]</code>\n\n"
    "J'effacerai votre message aussitôt et la collecte reprendra seule."
)


#: Les commandes de réglage, servies par `hosting.pilotage`.
COMMANDES_DE_PILOTAGE = ("configuration", "configurer", "mode", "compte",
                         "capital", "risque", "sessions", "pas", "filtres",
                         "entree", "demarrer", "arreter", "recaler")


def _commande(texte: str) -> str:
    """« /Capital@MonBot 300 » -> « capital ». Accents tolérés."""
    if not texte.startswith("/"):
        return ""
    mot = texte[1:].split(maxsplit=1)[0] if texte[1:].strip() else ""
    mot = mot.split("@", 1)[0].lower()
    return mot.replace("é", "e").replace("ê", "e")


def _commande_de_pilotage(texte: str) -> tuple[str, str]:
    """(commande, argument), ou ("", "") si ce n'en est pas une.

    « /arreter_confirmer » vaut « /arreter confirmer » : dans un message,
    Telegram ne rend cliquable qu'un seul mot, et toucher « /demarrer
    reprendre » n'envoyait que /demarrer."""
    mot, _, suite = _commande(texte).partition("_")
    if mot not in COMMANDES_DE_PILOTAGE:
        return "", ""
    morceaux = texte.split(maxsplit=1)
    reste = morceaux[1] if len(morceaux) > 1 else ""
    return mot, f"{suite.replace('_', ' ')} {reste}".strip()


class BotExploitation:
    """Boucle de réception. Une seule conversation autorisée.

Les actions sont injectées plutôt que codées ici : ce module formate et
envoie, il ne décide de rien. C'est ce qui lui permet d'être testé sans
réseau, et de ne jamais devenir l'endroit où une règle métier se glisse.
"""

    def __init__(self, client: ClientTelegram, annuaire, *,
                 etat: Callable[[], Awaitable[str]],
                 installer_jeton: Callable[[str], Awaitable[str]],
                 paires: Callable[[], Awaitable[str]] | None = None,
                 diagnostic: Callable[[], Awaitable[str]] | None = None):
        self.client = client
        self.annuaire = annuaire
        self._etat = etat
        self._installer_jeton = installer_jeton
        self._paires = paires
        self._diagnostic = diagnostic
        #: `argument -> réponse`, posé par le service quand la course existe.
        self._rapatrier: Callable[[str], Awaitable[str]] | None = None
        self._reprendre: Callable[[str], Awaitable[str]] | None = None
        self._lecons: Callable[[], Awaitable[str]] | None = None
        self._bilan: Callable[[], Awaitable[str]] | None = None
        #: `/series` : ce qui nous fait perdre (27/12).
        self._series: Callable[[], Awaitable[str]] | None = None
        #: `/strict` : l'analyse du mode strict (25/12).
        self._strict: Callable[[], Awaitable[str]] | None = None
        #: `/plan` : le plan et ses ordres, sans la collecte (20/12).
        self._plan: Callable[[], Awaitable[str]] | None = None
        self._simulation: Callable[[], Awaitable[str]] | None = None
        self._classement: Callable[[str], Awaitable[str]] | None = None
        self._stockage: Callable[[], Awaitable[str]] | None = None
        self._echeances: Callable[[], Awaitable[str]] | None = None
        self._laboratoire: Callable[[], Awaitable[str]] | None = None
        self._experiences: Callable[[], Awaitable[str]] | None = None
        self._audit: Callable[[], Awaitable[tuple[str, bytes | None]]] \
            | None = None
        self._stabilite: Callable[[], Awaitable[str]] | None = None
        self._protocole: Callable[[], Awaitable[str]] | None = None
        self._potentiel: Callable[[], Awaitable[str]] | None = None
        self._reference8: Callable[[], Awaitable[str]] | None = None
        self._entrees: Callable[[], Awaitable[str]] | None = None
        self._simples: Callable[[], Awaitable[str]] | None = None
        self._ticks: Callable[[], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._decision: Callable[[], Awaitable[str]] | None = None
        #: `argument -> (rapport, fiches CSV)` : les contrôles préalables de
        #: l'étape 3, en lecture seule.
        self._micro_essai: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        #: `argument -> (rapport, fichiers)` : la passe de sélection de
        #: l'étape 3, en lecture seule, lancée en tâche de fond (une demi-
        #: heure : les autres commandes ne doivent pas attendre).
        self._micro_selection: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._selection_en_cours: asyncio.Task | None = None
        #: `() -> (texte, bloquée) | None` : où en est la passe en cours.
        self._avancement_selection: Callable[[], tuple[str, bool] | None] \
            | None = None
        #: `argument -> (rapport, fichiers)` : l'historique des ticks par
        #: paire et par heure, en lecture seule, en tâche de fond.
        self._historique_ticks: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._historique_en_cours: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : chaque signal du rejeu face à
        #: l'ordre réellement passé, en lecture seule, en tâche de fond.
        self._rapprochement: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._rapprochement_en_cours: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : la tendance M1 et les 50
        #: bougies avant l'entrée, en lecture seule, en tâche de fond.
        self._bougies: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._bougies_en_cours: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : l'épreuve gelée de la piste
        #: H_IB (bougies incluses), en lecture seule, en tâche de fond.
        self._incluses: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._incluses_en_cours: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : les graphiques à l'aveugle,
        #: en lecture seule, en tâche de fond.
        self._graphiques: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._graphiques_en_cours: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : l'étude gelée du terrain OTC,
        #: en lecture seule, en tâche de fond.
        self._terrain: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._terrain_en_cours: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : l'étude Engulfing, recherche
        #: isolée en lecture seule, en tâche de fond.
        self._engulfing: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._engulfing_en_cours: asyncio.Task | None = None
        #: `() -> texte | None` : où en est l'étude Engulfing en cours.
        self._engulfing_avancement: Callable[[], str | None] | None = None
        #: La veille qui envoie ses points d'avancement. Gardée ici : une
        #: tâche asyncio sans référence peut être ramassée en cours de route.
        self._engulfing_veille: asyncio.Task | None = None
        #: Le premier point d'avancement d'une étude longue arrive vite (elle
        #: tourne, et sur quelle version) ; les suivants, toutes les 10 min.
        self.premier_avancement_sec: float = 120
        self.intervalle_avancement_sec: float = 600
        #: `argument -> (rapport, fichiers)` : les six stratégies classiques
        #: sur l'OTC, recherche isolée en lecture seule, en tâche de fond.
        self._classiques: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._classiques_en_cours: asyncio.Task | None = None
        self._classiques_avancement: Callable[[], str | None] | None = None
        self._classiques_veille: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : les deux règles des vidéos
        #: (niveaux, continuation), recherche isolée, en tâche de fond.
        self._niveaux: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._niveaux_en_cours: asyncio.Task | None = None
        self._niveaux_avancement: Callable[[], str | None] | None = None
        self._niveaux_veille: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : cassure ou retournement au
        #: toucher d'une zone, recherche isolée, en tâche de fond.
        self._cassure: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._cassure_en_cours: asyncio.Task | None = None
        self._cassure_avancement: Callable[[], str | None] | None = None
        self._cassure_veille: asyncio.Task | None = None
        #: `texte -> (rapport, fichiers)` : des trades OTC rejoués sur nos
        #: ticks réels, en lecture seule.
        self._verifier: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._verifier_en_cours: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : la recherche automatique de
        #: motifs, en tâche de fond.
        self._motifs: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._motifs_en_cours: asyncio.Task | None = None
        self._motifs_avancement: Callable[[], str | None] | None = None
        self._motifs_veille: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : les échelles de
        #: l'imprévisibilité OTC, en tâche de fond.
        self._echelles: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._echelles_en_cours: asyncio.Task | None = None
        self._echelles_avancement: Callable[[], str | None] | None = None
        self._echelles_veille: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : la méthode des traders des
        #: vidéos, codée et testée, en tâche de fond.
        self._imitation: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._imitation_en_cours: asyncio.Task | None = None
        self._imitation_avancement: Callable[[], str | None] | None = None
        self._imitation_veille: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : les nouvelles zones clés,
        #: jugées dans les deux sens, en tâche de fond.
        self._zones: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._zones_en_cours: asyncio.Task | None = None
        self._zones_avancement: Callable[[], str | None] | None = None
        self._zones_veille: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : l'engulfing joué tout de
        #: suite, une minute, en tâche de fond.
        self._engulfing1: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._engulfing1_en_cours: asyncio.Task | None = None
        self._engulfing1_avancement: Callable[[], str | None] | None = None
        self._engulfing1_veille: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : les indices d'avant les
        #: pertes, l'entrée englobante et l'échéance, en tâche de fond.
        self._indices: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._indices_en_cours: asyncio.Task | None = None
        self._indices_avancement: Callable[[], str | None] | None = None
        self._indices_veille: asyncio.Task | None = None
        #: `argument -> (rapport, fichiers)` : l'historique à emporter (29/12).
        self._exporter: Callable[[str], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        self._exporter_en_cours: asyncio.Task | None = None
        self._exporter_avancement: Callable[[], str | None] | None = None
        self._exporter_veille: asyncio.Task | None = None
        #: Les commandes longues en cours : jeton -> (conversation, libellé),
        #: pour dire à l'arrêt du service lesquelles il interrompt.
        self._en_fond: dict[int, tuple[str, str]] = {}
        #: `() -> (rapport, fiches CSV)` : le transfert mesuré, en mémoire.
        self._transfert: Callable[[], Awaitable[tuple[
            str, list[tuple[bytes, str, str]]]]] | None = None
        #: `(commande, argument) -> réponse` : /configuration, /mode,
        #: /capital… /demarrer, /arreter.
        self._piloter: Callable[[str, str], Awaitable[str]] | None = None
        #: conversation -> (réglage, limite) : touché dans le menu, /capital
        #: part sans montant, et « 250 » seul ne donnait que l'aide.
        self._valeur_attendue: dict[str, tuple[str, float]] = {}
        self._offset = 0
        self.actif = True
        #: Empreinte -> instant du dernier envoi, pour ne pas répéter la même
        #: alerte à chaque redémarrage du collecteur.
        self._alertes_recentes: dict[str, float] = {}

    async def alerter(self, texte: str) -> None:
        """Message poussé à TOUS les opérateurs. Le canal des pannes.

Un destinataire injoignable — bloqué, compte supprimé — ne doit pas
empêcher les autres d'être prévenus : chaque envoi est isolé.
"""
        if self._deja_dit(texte):
            return
        destinataires = self.annuaire.destinataires()
        if not destinataires:
            log.warning(
                "Alerte sans destinataire : personne n'est inscrit. Envoyez "
                "/start <code> au bot pour recevoir les alertes. Message "
                "perdu : %s", texte.replace("\n", " ")[:120],
            )
            return
        for chat in destinataires:
            await self._alerter_un(chat, texte)

    async def alerter_photo(self, png: bytes, legende: str) -> None:
        """L'image d'un ordre, à tous les opérateurs. Jamais bloquante."""
        for chat in self.annuaire.destinataires():
            try:
                await self.client.envoyer_photo(chat, png, legende)
            except Exception as erreur:                  # noqa: BLE001
                log.error("Image non envoyée à %s : %s", chat, erreur)

    def _deja_dit(self, texte: str) -> bool:
        """Taire une alerte identique répétée dans la fenêtre de silence.

        Le collecteur qui meurt, l'hébergeur qui le relance, le collecteur qui
        remeurt de la même cause : chaque tour envoyait « Collecte démarrée »
        puis « Collecte arrêtée » avec le MÊME message. En une nuit, cela fait
        des dizaines de notifications identiques — et une alerte qu'on apprend
        à balayer ne prévient plus de rien.

        La répétition n'ajoute aucune information : le texte porte déjà la
        cause. Ce qui compte est de la voir UNE fois, et de la revoir si elle
        persiste après la fenêtre.
        """
        maintenant = time.monotonic()
        empreinte = texte.strip()
        precedent = self._alertes_recentes.get(empreinte)
        if precedent is not None and maintenant - precedent < SILENCE_ALERTE_SEC:
            log.info("Alerte identique tue (repetee dans les %d s) : %s",
                     SILENCE_ALERTE_SEC, empreinte.replace(chr(10), " ")[:80])
            return True
        # Purge des empreintes expirees : sans cela, un message qui varie a
        # chaque envoi ferait croitre ce dictionnaire indefiniment.
        for cle, instant in list(self._alertes_recentes.items()):
            if maintenant - instant >= SILENCE_ALERTE_SEC:
                del self._alertes_recentes[cle]
        self._alertes_recentes[empreinte] = maintenant
        return False

    async def _alerter_un(self, chat: str, texte: str) -> None:
        try:
            await self.client.envoyer(chat, texte, CLAVIER)
        except Exception as erreur:                      # noqa: BLE001
            # Une alerte qui ne part pas ne doit pas emporter le processus
            # qu'elle signale : ce serait remplacer une panne visible par une
            # panne muette.
            log.error("Alerte non envoyée à %s : %s", chat, erreur)
            if "can't send messages to the bot" in str(erreur):
                # Erreur fréquente et opaque : TELEGRAM_CHAT_ID contient
                # l'identifiant du BOT au lieu de celui de la conversation. Un
                # bot ne s'envoie pas de message à lui-même — donc AUCUNE alerte
                # n'arrivera jamais, y compris celle qui annoncera l'expiration
                # du jeton. La collecte s'arrêterait alors sans que personne ne
                # le sache.
                log.error(
                    "%s est l'identifiant du BOT, pas celui d'une conversation. "
                    "Un bot ne s'envoie pas de message à lui-même : aucune "
                    "alerte ne partira vers cet identifiant. Inscrivez-vous "
                    "plutôt par /start <code>, qui enregistre le bon.", chat,
                )

    async def boucler(self) -> None:
        await self.client.declarer_commandes(COMMANDES)
        delai = 1
        while self.actif:
            try:
                for maj in await self.client.recevoir(self._offset):
                    self._offset = maj["update_id"] + 1
                    await self._traiter(maj.get("message") or {})
                delai = 1
            except asyncio.CancelledError:
                raise
            except Exception as erreur:                  # noqa: BLE001
                if "Conflict" in str(erreur):
                    # Deux processus interrogent le même bot. Telegram n'en
                    # sert qu'un, et ils se coupent la parole : les commandes
                    # arrivent au hasard chez l'un ou l'autre. Fréquent pendant
                    # un déploiement, quand l'ancienne instance survit quelques
                    # secondes ; persistant, cela signifie deux services actifs.
                    log.warning(
                        "Un autre processus interroge le même bot Telegram. "
                        "Normal pendant un déploiement ; si cela dure, deux "
                        "instances tournent et se disputent les commandes.")
                else:
                    log.warning(
                        "Telegram injoignable (%s). Nouvel essai dans %ds",
                        erreur, delai)
                await asyncio.sleep(delai)
                delai = min(delai * 2, BACKOFF_MAX_SEC)

    async def _traiter(self, message: dict) -> None:
        chat = str((message.get("chat") or {}).get("id", ""))
        texte = (message.get("text") or "").strip()
        if not texte:
            return

        expediteur = message.get("from") or {}
        nom = (expediteur.get("username")
               or expediteur.get("first_name") or "").strip()

        # L'inscription est le SEUL geste ouvert à un inconnu.
        if texte.startswith("/start"):
            await self._commande_start(chat, texte, nom,
                                       message.get("message_id"))
            return

        role = self.annuaire.role(chat)
        if role is not None and not role.peut_consulter:
            # Demande déposée, pas encore approuvée. Une demande n'est pas un
            # accès : ni état, ni paires.
            await self.client.envoyer(chat, ATTENTE_APPROBATION)
            return
        if role is None:
            # Ni état, ni paires, ni indice sur ce que fait le bot : un inconnu
            # n'apprend rien d'autre que la façon de demander l'accès.
            log.warning("Message ignoré : %s (%s) n'est pas inscrit.", chat, nom)
            await self.client.envoyer(chat, INSCRIPTION)
            return

        reglage, limite = self._valeur_attendue.pop(chat, ("", 0.0))
        # Ni une commande, ni une touche du clavier : elles commencent par
        # « / » ou par un émoji.
        if reglage and time.monotonic() < limite \
                and re.match(r"[\w$]", texte):
            texte = f"/{reglage} {texte}"

        if texte.startswith("/diag"):
            # Reserve aux administrateurs : il expose l'interieur du client du
            # broker, pas l'etat de la collecte.
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._diagnostic is None:
                await self.client.envoyer(chat, "Diagnostic indisponible.",
                                          CLAVIER)
            else:
                await self.client.envoyer(chat, await self._diagnostic(),
                                          CLAVIER)
        elif texte.startswith("/ssid"):
            await self._commande_ssid(chat, texte, message.get("message_id"),
                                      role)
        elif texte.startswith("/operateurs") or texte.startswith("👥"):
            await self._commande_operateurs(chat, role)
        elif texte.startswith("/revoquer"):
            await self._commande_revoquer(chat, texte, role)
        elif texte.startswith("/approuver"):
            await self._commande_approuver(chat, texte, role)
        elif texte.startswith("/refuser"):
            await self._commande_refuser(chat, texte, role)
        elif texte.startswith("/rapatrier"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._rapatrier is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, await self._rapatrier(
                        texte[len("/rapatrier"):].strip()), CLAVIER)
        elif texte.startswith("/reprendre"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._reprendre is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, await self._reprendre(
                        texte[len("/reprendre"):].strip()), CLAVIER)
        elif texte.startswith("/echeances") or texte.startswith("/échéances"):
            if self._echeances is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "⏱ Je relis les bougies de chaque ordre, une à deux "
                    "minutes…", CLAVIER)
                await self.client.envoyer(chat, await self._echeances(),
                                          CLAVIER)
        elif texte.startswith("/stockage"):
            if self._stockage is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "💾 Mesure en cours (lecture seule, une minute "
                    "environ)…", CLAVIER)
                await self.client.envoyer(chat, await self._stockage(),
                                          CLAVIER)
        elif texte.startswith("/classement"):
            if self._classement is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, await self._classement(
                        texte[len("/classement"):].strip()), CLAVIER)
        elif texte.startswith("/stabilite") or \
                texte.startswith("/stabilité"):
            if self._stabilite is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._stabilite(),
                                          CLAVIER)
        elif texte.startswith("/audit"):
            if self._audit is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                resume, fichier = await self._audit()
                await self.client.envoyer(chat, resume, CLAVIER)
                if fichier:
                    try:
                        await self.client.envoyer_document(
                            chat, fichier, "audit_signaux.csv",
                            "Une ligne par signal rejoué")
                    except Exception as erreur:          # noqa: BLE001
                        log.error("Fiche d'audit non envoyée : %s", erreur)
                        await self.client.envoyer(
                            chat, f"Fiche non envoyée : {erreur}", CLAVIER)
        elif texte.startswith("/decision") or texte.startswith("/décision"):
            if self._decision is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._decision(),
                                          CLAVIER)
        elif texte.startswith("/entrees") or texte.startswith("/entrées"):
            if self._entrees is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._entrees(),
                                          CLAVIER)
        elif texte.startswith("/transfert"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._transfert is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            else:
                resume, fiches = await self._transfert()
                await self.client.envoyer(chat, resume, CLAVIER)
                for contenu, nom, legende in fiches:
                    try:
                        await self.client.envoyer_document(
                            chat, contenu, nom, legende)
                    except Exception as erreur:          # noqa: BLE001
                        log.error("Fiche %s non envoyée : %s", nom, erreur)
        elif texte.startswith("/micro_essai"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._micro_essai is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "🔬 Contrôles en cours (lecture seule, quelques "
                    "minutes)…", CLAVIER)
                resume, fiches = await self._micro_essai(
                    texte[len("/micro_essai"):].strip())
                await self.client.envoyer(chat, resume, CLAVIER)
                for contenu, nom, legende in fiches:
                    try:
                        await self.client.envoyer_document(
                            chat, contenu, nom, legende)
                    except Exception as erreur:          # noqa: BLE001
                        log.error("Fiche %s non envoyée : %s", nom, erreur)
                        await self.client.envoyer(
                            chat, f"Fiche {nom} non envoyée : {erreur}",
                            CLAVIER)
        elif texte.startswith("/micro_selection"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._micro_selection is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            elif (self._selection_en_cours is not None
                  and not self._selection_en_cours.done()
                  and not self._selection_bloquee()):
                etat = (self._avancement_selection()
                        if self._avancement_selection else None)
                await self.client.envoyer(
                    chat, "🧪 La passe de sélection est déjà en cours."
                    + (f"\n{etat[0]}" if etat else ""), CLAVIER)
            else:
                if (self._selection_en_cours is not None
                        and not self._selection_en_cours.done()):
                    await self.client.envoyer(
                        chat, "🧪 La passe précédente ne progresse plus "
                        "depuis plus de 15 min (requête bloquée) : nouvelle "
                        "passe.", CLAVIER)
                await self.client.envoyer(
                    chat, "🧪 Passe de sélection lancée (lecture seule, sur "
                    "la relève ; une demi-heure environ). Le rapport et les "
                    "fichiers arriveront ici ; les autres commandes restent "
                    "disponibles.", CLAVIER)
                self._selection_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(
                        chat, self._micro_selection,
                        texte[len("/micro_selection"):].strip(),
                        "🧪 Passe de sélection"))
        elif texte.startswith("/historique_ticks"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._historique_ticks is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._historique_en_cours is not None
                  and not self._historique_en_cours.done()):
                await self.client.envoyer(
                    chat, "📜 L'historique des ticks est déjà en cours.",
                    CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "📜 Historique des ticks lancé (lecture seule, sur "
                    "la relève ; quelques minutes). Le rapport et les "
                    "fichiers arriveront ici.", CLAVIER)
                self._historique_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(
                        chat, self._historique_ticks,
                        texte[len("/historique_ticks"):].strip(),
                        "📜 Historique des ticks"))
        elif texte.startswith("/rapprochement"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._rapprochement is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._rapprochement_en_cours is not None
                  and not self._rapprochement_en_cours.done()):
                await self.client.envoyer(
                    chat, "🔗 Le rapprochement est déjà en cours.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "🔗 Rapprochement lancé (lecture seule, sur la base "
                    "active ; quelques minutes). Le rapport et les fichiers "
                    "arriveront ici.", CLAVIER)
                self._rapprochement_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(
                        chat, self._rapprochement,
                        texte[len("/rapprochement"):].strip(),
                        "🔗 Rapprochement"))
        elif texte.startswith("/bougies"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._bougies is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._bougies_en_cours is not None
                  and not self._bougies_en_cours.done()):
                await self.client.envoyer(
                    chat, "🕯 L'étude des bougies est déjà en cours.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "🕯 Étude des bougies lancée (lecture seule, sur la "
                    "relève ; quelques minutes). Le rapport et les fichiers "
                    "arriveront ici.", CLAVIER)
                self._bougies_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(
                        chat, self._bougies,
                        texte[len("/bougies"):].strip(),
                        "🕯 Étude des bougies"))
        elif texte.startswith("/incluses"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._incluses is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._incluses_en_cours is not None
                  and not self._incluses_en_cours.done()):
                await self.client.envoyer(
                    chat, "🔬 L'épreuve H_IB est déjà en cours.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "🔬 Épreuve H_IB lancée (lecture seule, sur la "
                    "relève ; quelques minutes). Le rapport et les fichiers "
                    "arriveront ici.", CLAVIER)
                self._incluses_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(
                        chat, self._incluses,
                        texte[len("/incluses"):].strip(),
                        "🔬 Épreuve H_IB"))
        elif texte.startswith("/graphiques"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._graphiques is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._graphiques_en_cours is not None
                  and not self._graphiques_en_cours.done()):
                await self.client.envoyer(
                    chat, "🖼 Les graphiques sont déjà en préparation.",
                    CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "🖼 Graphiques en préparation (lecture seule, sur la "
                    "relève ; quelques minutes). Les fichiers arriveront ici.",
                    CLAVIER)
                self._graphiques_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(
                        chat, self._graphiques,
                        texte[len("/graphiques"):].strip(),
                        "🖼 Revue des graphiques"))
        elif texte.startswith("/indices"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._indices is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._indices_en_cours is not None
                  and not self._indices_en_cours.done()):
                point = (self._indices_avancement()
                         if self._indices_avancement else None)
                await self.client.envoyer(
                    chat, "🔎 L'étude des indices est déjà en cours"
                    + (f" : {point}." if point else "."), CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "🔎 Étude lancée : chaque contact de zone depuis le "
                    "06/10, sur toutes les paires et toutes les bases qui "
                    "répondent, entré comme la course entre. Elle cherche ce "
                    "que le passé disait avant les pertes parties à l'opposé, "
                    "rejoue l'entrée englobante du mode strict, et mesure "
                    "l'échéance qu'il faut pour atteindre la nouvelle "
                    "résistance. Lecture seule, aucun ordre. Compter 30 à 90 "
                    "minutes ; premier point dans 2 minutes, puis toutes les "
                    "10.", CLAVIER)
                self._indices_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._indices,
                                          texte[len("/indices"):].strip(),
                                          "🔎 Indices avant les pertes"))
                self._indices_veille = asyncio.create_task(self._veiller(
                    chat, self._indices_en_cours, self._indices_avancement,
                    "🔎 Indices avant les pertes"))
        elif texte.startswith("/exporter"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._exporter is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._exporter_en_cours is not None
                  and not self._exporter_en_cours.done()):
                point = (self._exporter_avancement()
                         if self._exporter_avancement else None)
                await self.client.envoyer(
                    chat, "📦 L'export est déjà en cours"
                    + (f" : {point}." if point else "."), CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "📦 Export lancé : toutes les bougies, sur toutes "
                    "les bases. Lecture seule, la course continue. Les "
                    "fichiers arriveront ici ; premier point dans 2 minutes.",
                    CLAVIER)
                self._exporter_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._exporter,
                                          texte[len("/exporter"):].strip(),
                                          "📦 Export de l'historique"))
                self._exporter_veille = asyncio.create_task(self._veiller(
                    chat, self._exporter_en_cours, self._exporter_avancement,
                    "📦 Export de l'historique"))
        elif texte.startswith("/engulfing1"):
            # Avant /engulfing, dont le préfixe l'avalerait.
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._engulfing1 is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._engulfing1_en_cours is not None
                  and not self._engulfing1_en_cours.done()):
                point = (self._engulfing1_avancement()
                         if self._engulfing1_avancement else None)
                await self.client.envoyer(
                    chat, "⚡ L'étude de l'engulfing à une minute est déjà "
                    "en cours" + (f" : {point}." if point else "."), CLAVIER)
            else:
                argument = texte[len("/engulfing1"):].strip()
                essai = "essai" in argument.lower().split()
                libelle = ("⚡ Essai /engulfing1" if essai
                           else "⚡ Engulfing à une minute")
                reference = version_deployee.commit() or "inconnue"
                if essai:
                    annonce = (
                        f"⚡ Essai technique lancé (version {reference}) : "
                        "une paire, deux jours, en lecture seule ; aucun "
                        "taux montré. Réponse en une à quelques minutes, "
                        "avec la durée et la mémoire prévues de l'étude "
                        "complète.")
                else:
                    annonce = (
                        f"⚡ Étude de l'engulfing joué tout de suite lancée "
                        f"(version {reference} ; englobante haussière → "
                        "hausse, baissière → baisse, une minute, sur toutes "
                        "les paires, 6 cases, aux ticks ; lecture seule, "
                        "aucun ordre ; compter 10 à 40 minutes). Premier "
                        "point d'avancement dans 2 minutes, puis toutes les "
                        "10 minutes ; ensuite le rapport et les fichiers.")
                await self.client.envoyer(chat, annonce, CLAVIER)
                self._engulfing1_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._engulfing1, argument,
                                          libelle))
                self._engulfing1_veille = asyncio.create_task(self._veiller(
                    chat, self._engulfing1_en_cours,
                    self._engulfing1_avancement, libelle))
        elif texte.startswith("/engulfing"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._engulfing is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._engulfing_en_cours is not None
                  and not self._engulfing_en_cours.done()):
                point = (self._engulfing_avancement()
                         if self._engulfing_avancement else None)
                await self.client.envoyer(
                    chat, "🕯 L'étude Engulfing est déjà en cours"
                    + (f" : {point}." if point else "."), CLAVIER)
            else:
                argument = texte[len("/engulfing"):].strip()
                essai = "essai" in argument.lower().split()
                libelle = ("🕯 Essai Engulfing" if essai
                           else "🕯 Étude Engulfing")
                reference = version_deployee.commit() or "inconnue"
                if essai:
                    annonce = (
                        f"🕯 Essai technique lancé (version {reference}) : "
                        "une paire, deux jours, en lecture seule ; aucun "
                        "taux montré. Réponse en une à quelques minutes, "
                        "avec la durée, la mémoire et la durée prévue de "
                        "l'étude complète.")
                else:
                    annonce = (
                        f"🕯 Étude Engulfing lancée (version {reference} ; "
                        "recherche isolée, lecture seule sur la relève, "
                        "aucun ordre ; compter 10 à 40 minutes). Premier "
                        "point d'avancement dans 2 minutes, puis toutes les "
                        "10 minutes, avec la mémoire ; ensuite le rapport "
                        "et les fichiers. Si le service s'arrête entre-"
                        "temps, un message le dira.")
                await self.client.envoyer(chat, annonce, CLAVIER)
                self._engulfing_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._engulfing, argument,
                                          libelle))
                self._engulfing_veille = asyncio.create_task(self._veiller(
                    chat, self._engulfing_en_cours,
                    self._engulfing_avancement, libelle))
        elif texte.startswith("/classiques"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._classiques is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._classiques_en_cours is not None
                  and not self._classiques_en_cours.done()):
                point = (self._classiques_avancement()
                         if self._classiques_avancement else None)
                await self.client.envoyer(
                    chat, "🧪 L'étude des stratégies classiques est déjà en "
                    "cours" + (f" : {point}." if point else "."), CLAVIER)
            else:
                argument = texte[len("/classiques"):].strip()
                mots = argument.lower().split()
                essai = "essai" in mots
                verification = "confirmation" in mots
                libelle = ("🧪 Confirmation /classiques" if verification
                           else "🧪 Essai /classiques" if essai
                           else "🧪 Stratégies classiques")
                reference = version_deployee.commit() or "inconnue"
                if verification:
                    annonce = (
                        f"🧪 Confirmation de la piste F2 prudente lancée "
                        f"(version {reference} ; lecture seule, quelques "
                        "minutes). Avant ses regards, elle ne dit que le "
                        "nombre de décisions acquises.")
                elif essai:
                    annonce = (
                        f"🧪 Essai technique lancé (version {reference}) : "
                        "une paire, deux jours, en lecture seule ; aucun "
                        "taux montré. Réponse en une à quelques minutes.")
                else:
                    annonce = (
                        f"🧪 Six stratégies classiques lancées sur l'OTC "
                        f"(version {reference} ; recherche isolée, lecture "
                        "seule sur la relève, aucun ordre ; compter 10 à 40 "
                        "minutes). Premier point d'avancement dans 2 "
                        "minutes, puis toutes les 10 minutes ; ensuite le "
                        "rapport et les fichiers.")
                await self.client.envoyer(chat, annonce, CLAVIER)
                self._classiques_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._classiques, argument,
                                          libelle))
                self._classiques_veille = asyncio.create_task(self._veiller(
                    chat, self._classiques_en_cours,
                    self._classiques_avancement, libelle))
        elif texte.startswith("/niveaux"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._niveaux is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._niveaux_en_cours is not None
                  and not self._niveaux_en_cours.done()):
                point = (self._niveaux_avancement()
                         if self._niveaux_avancement else None)
                await self.client.envoyer(
                    chat, "📏 L'étude des niveaux est déjà en cours"
                    + (f" : {point}." if point else "."), CLAVIER)
            else:
                argument = texte[len("/niveaux"):].strip()
                essai = "essai" in argument.lower().split()
                libelle = "📏 Essai /niveaux" if essai else "📏 Niveaux"
                reference = version_deployee.commit() or "inconnue"
                if essai:
                    annonce = (
                        f"📏 Essai technique lancé (version {reference}) : "
                        "une paire, deux jours, en lecture seule ; aucun "
                        "taux montré. Réponse en une à quelques minutes, "
                        "avec la durée et la mémoire prévues de l'étude "
                        "complète.")
                else:
                    annonce = (
                        f"📏 Niveaux des vendeurs et des acheteurs, et "
                        f"continuation après repli : étude lancée (version "
                        f"{reference} ; recherche isolée, lecture seule sur "
                        "la relève, aucun ordre ; compter 10 à 40 minutes). "
                        "Premier point d'avancement dans 2 minutes, puis "
                        "toutes les 10 minutes ; ensuite le rapport et les "
                        "fichiers.")
                await self.client.envoyer(chat, annonce, CLAVIER)
                self._niveaux_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._niveaux, argument,
                                          libelle))
                self._niveaux_veille = asyncio.create_task(self._veiller(
                    chat, self._niveaux_en_cours, self._niveaux_avancement,
                    libelle))
        elif texte.startswith("/motifs"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._motifs is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._motifs_en_cours is not None
                  and not self._motifs_en_cours.done()):
                point = (self._motifs_avancement()
                         if self._motifs_avancement else None)
                await self.client.envoyer(
                    chat, "🔬 La recherche de motifs est déjà en cours"
                    + (f" : {point}." if point else "."), CLAVIER)
            else:
                argument = texte[len("/motifs"):].strip()
                essai = "essai" in argument.lower().split()
                libelle = "🔬 Essai /motifs" if essai else "🔬 Motifs"
                reference = version_deployee.commit() or "inconnue"
                if essai:
                    annonce = (
                        f"🔬 Essai technique lancé (version {reference}) : "
                        "une paire, deux jours, en lecture seule ; aucun "
                        "taux montré. Réponse en une à quelques minutes, "
                        "avec la durée et la mémoire prévues de la "
                        "recherche complète.")
                else:
                    annonce = (
                        f"🔬 Recherche automatique de motifs lancée (version "
                        f"{reference} ; chaque minute de chaque paire, 22 "
                        "familles, 511 états, 2 scores ; lecture seule sur "
                        "la relève, aucun ordre ; compter 20 à 60 minutes). "
                        "Premier point d'avancement dans 2 minutes, puis "
                        "toutes les 10 minutes ; ensuite le rapport et les "
                        "fichiers.")
                await self.client.envoyer(chat, annonce, CLAVIER)
                self._motifs_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._motifs, argument,
                                          libelle))
                self._motifs_veille = asyncio.create_task(self._veiller(
                    chat, self._motifs_en_cours, self._motifs_avancement,
                    libelle))
        elif texte.startswith("/echelles"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._echelles is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._echelles_en_cours is not None
                  and not self._echelles_en_cours.done()):
                point = (self._echelles_avancement()
                         if self._echelles_avancement else None)
                await self.client.envoyer(
                    chat, "⏱ L'étude des échelles est déjà en cours"
                    + (f" : {point}." if point else "."), CLAVIER)
            else:
                argument = texte[len("/echelles"):].strip()
                essai = "essai" in argument.lower().split()
                libelle = "⏱ Essai /echelles" if essai else "⏱ Échelles"
                reference = version_deployee.commit() or "inconnue"
                if essai:
                    annonce = (
                        f"⏱ Essai technique lancé (version {reference}) : "
                        "une paire, deux jours, en lecture seule ; aucun "
                        "taux montré. Réponse en une à quelques minutes, "
                        "avec la durée et la mémoire prévues de l'étude "
                        "complète.")
                else:
                    annonce = (
                        f"⏱ Échelles de l'imprévisibilité lancées (version "
                        f"{reference} ; de 5 secondes à 1 heure, 11 "
                        "échelles × 3 règles, aux ticks ; lecture seule sur "
                        "la relève, aucun ordre ; compter 20 à 60 minutes). "
                        "Premier point d'avancement dans 2 minutes, puis "
                        "toutes les 10 minutes ; ensuite le rapport et les "
                        "fichiers.")
                await self.client.envoyer(chat, annonce, CLAVIER)
                self._echelles_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._echelles, argument,
                                          libelle))
                self._echelles_veille = asyncio.create_task(self._veiller(
                    chat, self._echelles_en_cours,
                    self._echelles_avancement, libelle))
        elif texte.startswith("/imitation"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._imitation is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._imitation_en_cours is not None
                  and not self._imitation_en_cours.done()):
                point = (self._imitation_avancement()
                         if self._imitation_avancement else None)
                await self.client.envoyer(
                    chat, "🎬 L'imitation est déjà en cours"
                    + (f" : {point}." if point else "."), CLAVIER)
            else:
                argument = texte[len("/imitation"):].strip()
                essai = "essai" in argument.lower().split()
                libelle = "🎬 Essai /imitation" if essai else "🎬 Imitation"
                reference = version_deployee.commit() or "inconnue"
                if essai:
                    annonce = (
                        f"🎬 Essai technique lancé (version {reference}) : "
                        "une paire, deux jours, en lecture seule ; aucun "
                        "taux montré. Réponse en une à quelques minutes, "
                        "avec la durée et la mémoire prévues de l'étude "
                        "complète.")
                else:
                    annonce = (
                        f"🎬 Imitation des traders des vidéos lancée "
                        f"(version {reference} ; leurs règles codées sur "
                        "toutes les paires, 15 cases, aux ticks ; lecture "
                        "seule, aucun ordre ; compter 15 à 45 minutes). "
                        "Premier point d'avancement dans 2 minutes, puis "
                        "toutes les 10 minutes ; ensuite le rapport et les "
                        "fichiers.")
                await self.client.envoyer(chat, annonce, CLAVIER)
                self._imitation_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._imitation, argument,
                                          libelle))
                self._imitation_veille = asyncio.create_task(self._veiller(
                    chat, self._imitation_en_cours,
                    self._imitation_avancement, libelle))
        elif texte.startswith("/zones"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._zones is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._zones_en_cours is not None
                  and not self._zones_en_cours.done()):
                point = (self._zones_avancement()
                         if self._zones_avancement else None)
                await self.client.envoyer(
                    chat, "🧭 L'étude des zones est déjà en cours"
                    + (f" : {point}." if point else "."), CLAVIER)
            else:
                argument = texte[len("/zones"):].strip()
                essai = "essai" in argument.lower().split()
                libelle = "🧭 Essai /zones" if essai else "🧭 Zones clés"
                reference = version_deployee.commit() or "inconnue"
                if essai:
                    annonce = (
                        f"🧭 Essai technique lancé (version {reference}) : "
                        "une paire, deux jours, en lecture seule ; aucun "
                        "taux montré. Réponse en une à quelques minutes, "
                        "avec la durée et la mémoire prévues de l'étude "
                        "complète.")
                else:
                    annonce = (
                        f"🧭 Étude des nouvelles zones clés lancée (version "
                        f"{reference} ; Z1 et Z2 sur toutes les paires, 12 "
                        "cases, rebond et cassure, aux ticks ; lecture "
                        "seule, aucun ordre ; compter 15 à 45 minutes). "
                        "Premier point d'avancement dans 2 minutes, puis "
                        "toutes les 10 minutes ; ensuite le rapport et les "
                        "fichiers.")
                await self.client.envoyer(chat, annonce, CLAVIER)
                self._zones_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._zones, argument,
                                          libelle))
                self._zones_veille = asyncio.create_task(self._veiller(
                    chat, self._zones_en_cours, self._zones_avancement,
                    libelle))
        elif texte.startswith("/verifier"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._verifier is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._verifier_en_cours is not None
                  and not self._verifier_en_cours.done()):
                await self.client.envoyer(
                    chat, "🔎 Une vérification est déjà en cours ; "
                    "renvoyez la liste dans un instant.", CLAVIER)
            else:
                self._verifier_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._verifier, texte,
                                          "🔎 Vérification"))
        elif texte.startswith("/cassure"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._cassure is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._cassure_en_cours is not None
                  and not self._cassure_en_cours.done()):
                point = (self._cassure_avancement()
                         if self._cassure_avancement else None)
                await self.client.envoyer(
                    chat, "🧱 L'étude cassure ou retournement est déjà en "
                    "cours" + (f" : {point}." if point else "."), CLAVIER)
            else:
                argument = texte[len("/cassure"):].strip()
                essai = "essai" in argument.lower().split()
                libelle = "🧱 Essai /cassure" if essai else "🧱 Cassure"
                reference = version_deployee.commit() or "inconnue"
                if essai:
                    annonce = (
                        f"🧱 Essai technique lancé (version {reference}) : "
                        "une paire, deux jours, en lecture seule ; aucun "
                        "taux montré. Réponse en une à quelques minutes, "
                        "avec la durée et la mémoire prévues de l'étude "
                        "complète.")
                else:
                    annonce = (
                        f"🧱 Cassure ou retournement au toucher d'une zone : "
                        f"étude lancée (version {reference} ; dix signes et "
                        "deux scores, recherche isolée, lecture seule sur la "
                        "relève, aucun ordre ; compter 15 à 45 minutes). "
                        "Premier point d'avancement dans 2 minutes, puis "
                        "toutes les 10 minutes ; ensuite le rapport et les "
                        "fichiers.")
                await self.client.envoyer(chat, annonce, CLAVIER)
                self._cassure_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(chat, self._cassure, argument,
                                          libelle))
                self._cassure_veille = asyncio.create_task(self._veiller(
                    chat, self._cassure_en_cours, self._cassure_avancement,
                    libelle))
        elif texte.startswith("/terrain"):
            if not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._terrain is None:
                await self.client.envoyer(chat, "Indisponible.", CLAVIER)
            elif (self._terrain_en_cours is not None
                  and not self._terrain_en_cours.done()):
                await self.client.envoyer(
                    chat, "🧭 L'étude du terrain est déjà en cours.", CLAVIER)
            else:
                await self.client.envoyer(
                    chat, "🧭 Étude du terrain lancée (lecture seule, sur la "
                    "relève ; un mois de bougies, quelques minutes). "
                    "Le rapport et les fichiers arriveront ici.", CLAVIER)
                self._terrain_en_cours = asyncio.create_task(
                    self._envoyer_en_fond(
                        chat, self._terrain,
                        texte[len("/terrain"):].strip(),
                        "🧭 Étude du terrain"))
        elif texte.startswith("/ticks"):
            if self._ticks is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                resume, fiches = await self._ticks()
                await self.client.envoyer(chat, resume, CLAVIER)
                for contenu, nom, legende in fiches:
                    try:
                        await self.client.envoyer_document(
                            chat, contenu, nom, legende)
                    except Exception as erreur:          # noqa: BLE001
                        log.error("Fiche %s non envoyée : %s", nom, erreur)
                        await self.client.envoyer(
                            chat, f"Fiche {nom} non envoyée : {erreur}",
                            CLAVIER)
        elif texte.startswith("/simples"):
            if self._simples is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._simples(),
                                          CLAVIER)
        elif texte.startswith("/reference8"):
            if self._reference8 is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._reference8(),
                                          CLAVIER)
        elif texte.startswith("/potentiel"):
            if self._potentiel is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._potentiel(),
                                          CLAVIER)
        elif texte.startswith("/protocole"):
            if self._protocole is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._protocole(),
                                          CLAVIER)
        elif texte.startswith("/experiences") or \
                texte.startswith("/expériences"):
            if self._experiences is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._experiences(),
                                          CLAVIER)
        elif texte.startswith("/laboratoire"):
            if self._laboratoire is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._laboratoire(),
                                          CLAVIER)
        elif texte.startswith("/simulation"):
            if self._simulation is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._simulation(),
                                          CLAVIER)
        elif _commande(texte) == "plan" or texte.startswith("🎯"):
            if self._plan is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._plan(), CLAVIER)
        elif _commande(texte) == "series":
            if self._series is None:
                await self.client.envoyer(chat, "Course indisponible.",
                                          CLAVIER)
            else:
                await self.client.envoyer(chat, await self._series(), CLAVIER)
        elif _commande(texte) == "strict":
            if self._strict is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._strict(), CLAVIER)
        elif texte.startswith("/bilan"):
            if self._bilan is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._bilan(), CLAVIER)
        elif texte.startswith("/lecons") or texte.startswith("/leçons"):
            if self._lecons is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._lecons(), CLAVIER)
        elif _commande_de_pilotage(texte)[0]:
            commande, argument = _commande_de_pilotage(texte)
            if commande not in ("configuration", "configurer") \
                    and not role.peut_installer_jeton:
                await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            elif self._piloter is None:
                await self.client.envoyer(chat, "Course indisponible.", CLAVIER)
            else:
                if commande in REGLAGES and not argument:
                    self._valeur_attendue[chat] = (
                        commande, time.monotonic() + ATTENTE_VALEUR_SEC)
                await self.client.envoyer(
                    chat, await self._piloter(commande, argument), CLAVIER)
        elif texte.startswith("/etat") or texte.startswith("📊"):
            await self.client.envoyer(chat, await self._etat(), CLAVIER)
        elif texte.startswith("/paires") or texte.startswith("📈"):
            if self._paires is None:
                await self.client.envoyer(chat, "Information indisponible.", CLAVIER)
            else:
                await self.client.envoyer(chat, await self._paires(), CLAVIER)
        elif texte.startswith("🔑") or texte.startswith("/renouveler"):
            await self.client.envoyer(chat, INSTRUCTIONS_JETON, CLAVIER)
        else:
            await self.client.envoyer(chat, AIDE, CLAVIER)

    # --- inscription --------------------------------------------------------

    def _selection_bloquee(self) -> bool:
        etat = (self._avancement_selection()
                if self._avancement_selection else None)
        return bool(etat and etat[1])

    async def _veiller(self, chat: str, tache: asyncio.Task, avancement,
                       libelle: str) -> None:
        """Tant qu'une étude longue tourne, un premier point d'avancement
        après `premier_avancement_sec`, puis un toutes les
        `intervalle_avancement_sec` : un silence de deux heures ne dit pas
        si elle calcule encore ou si le processus est tombé. Un point qui
        ne part pas (réseau) n'arrête pas la veille."""
        attente = self.premier_avancement_sec
        while not tache.done():
            try:
                await asyncio.wait_for(asyncio.shield(tache), timeout=attente)
                return
            except asyncio.TimeoutError:
                pass
            except Exception:                            # noqa: BLE001
                return              # l'échec est dit par _envoyer_en_fond
            attente = self.intervalle_avancement_sec
            try:
                point = avancement() if avancement else None
                if point and not tache.done():
                    await self.client.envoyer(
                        chat, f"⏳ {libelle} : {point}.", CLAVIER)
            except Exception as erreur:                  # noqa: BLE001
                log.warning("Point d'avancement non envoyé : %s", erreur)

    async def _envoyer_en_fond(self, chat: str, appel, argument: str,
                               libelle: str) -> None:
        """Une commande longue, lancée à part : son rapport et ses fichiers
        arrivent quand elle a fini, les autres commandes restent servies.
        Un rapport qui ne part pas au premier essai est renvoyé une fois ;
        les fichiers partent quoi qu'il arrive au rapport."""
        jeton = id(asyncio.current_task())
        self._en_fond[jeton] = (chat, libelle)
        try:
            try:
                resume, fiches = await appel(argument)
            except Exception as erreur:                  # noqa: BLE001
                log.exception("%s interrompu(e)", libelle)
                await self.client.envoyer(
                    chat, f"{libelle} : interruption — "
                    + _sans_balises(str(erreur))[:300], CLAVIER)
                return
            self._en_fond.pop(jeton, None)
            for tentative in (1, 2):
                try:
                    await self.client.envoyer(chat, resume, CLAVIER)
                    break
                except Exception as erreur:              # noqa: BLE001
                    log.error("Rapport « %s » non envoyé (essai %d) : %s",
                              libelle, tentative, erreur)
                    if tentative == 1:
                        await asyncio.sleep(5)
            for contenu, nom, legende in fiches:
                try:
                    await self.client.envoyer_document(chat, contenu, nom,
                                                       legende)
                except Exception as erreur:              # noqa: BLE001
                    log.error("Fichier %s non envoyé : %s", nom, erreur)
                    try:
                        await self.client.envoyer(
                            chat, f"Fichier {nom} non envoyé : "
                            f"{_sans_balises(str(erreur))[:200]}", CLAVIER)
                    except Exception:                    # noqa: BLE001
                        log.error("Avis d'échec non envoyé pour %s", nom)
        finally:
            self._en_fond.pop(jeton, None)

    async def prevenir_interruptions(self) -> None:
        """À l'arrêt du service : chaque commande longue encore en cours est
        dite interrompue à qui l'a lancée. Son calcul meurt avec le
        processus ; sans ce message, on attendrait un rapport qui ne viendra
        jamais."""
        for chat, libelle in list(self._en_fond.values()):
            try:
                await self.client.envoyer(
                    chat, f"⚠️ {libelle} : interrompu(e), le service "
                    "s'arrête (déploiement d'une nouvelle version, mise en "
                    "veille ou redémarrage). Rien n'est perdu en base. "
                    "Relancez la commande après le message « 🟢 Collecte "
                    "démarrée ».", CLAVIER)
            except Exception as erreur:                  # noqa: BLE001
                log.warning("Avis d'interruption non envoyé à %s : %s",
                            chat, erreur)

    async def _commande_start(self, chat: str, texte: str, nom: str,
                              message_id: int | None) -> None:
        """`/start <code>` — la seule porte d'entrée.

Le message est effacé comme celui d'un jeton : un code d'accès qui
traîne dans un historique de conversation finit par être transféré.
"""
        code = texte[len("/start"):].strip()
        deja = self.annuaire.role(chat)

        if not code:
            if deja is not None and not deja.peut_consulter:
                await self.client.envoyer(chat, ATTENTE_APPROBATION)
                return
            if deja is None:
                # Sans code : demande d'accès, soumise à approbation.
                self.annuaire.demander_acces(chat, nom)
                log.info("Demande d'accès de %s (%s).", chat, nom)
                await self.client.envoyer(chat, DEMANDE_DEPOSEE)
                await self._prevenir_admins(chat, nom)
                return
            if deja is not None:
                await self.client.envoyer(
                    chat, f"Vous êtes inscrit comme <b>{deja}</b>.\n\n{AIDE}",
                    CLAVIER)
            else:
                await self.client.envoyer(chat, INSCRIPTION)
            return

        if message_id is not None:
            await self.client.effacer(chat, message_id)

        role = self.annuaire.role_pour_code(code)
        if role is None:
            log.warning("Code d'accès refusé pour %s (%s).", chat, nom)
            await self.client.envoyer(chat, "❌ Code invalide.")
            return

        try:
            self.annuaire.inscrire(chat, role, nom)
        except TropDAdmins as erreur:
            await self.client.envoyer(chat, f"❌ {erreur}")
            return
        await self.client.envoyer(
            chat,
            f"✅ Inscrit comme <b>{role}</b>.\n\n"
            f"Vous recevrez les alertes de la collecte ici.\n\n{AIDE}",
            CLAVIER,
        )

    async def _prevenir_admins(self, demandeur: str, nom: str) -> None:
        """Prévient les administrateurs qu'une demande attend.

        Sans cela, une demande resterait invisible jusqu'à ce qu'un
        administrateur pense à taper `/operateurs` — c'est-à-dire, en pratique,
        jamais.
        """
        admins = self.annuaire.administrateurs()
        if not admins:
            log.warning("Demande de %s sans administrateur pour l'approuver.",
                        demandeur)
            return
        texte = (
            f"👤 <b>Demande d'accès</b>\n\n"
            f"<code>{demandeur}</code>{(' — ' + nom) if nom else ''}\n\n"
            f"Approuver : <code>/approuver {demandeur}</code>\n"
            f"Refuser : <code>/refuser {demandeur}</code>"
        )
        for admin in admins:
            await self._alerter_un(admin, texte)

    # --- administration -----------------------------------------------------

    async def _commande_approuver(self, chat: str, texte: str, role) -> None:
        if not role.peut_installer_jeton:
            await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            return
        cible = texte[len("/approuver"):].strip()
        if not cible:
            attente = self.annuaire.en_attente()
            if not attente:
                await self.client.envoyer(chat, "Aucune demande en attente.",
                                          CLAVIER)
                return
            lignes = ["<b>Demandes en attente</b>", ""]
            lignes += [f"• <code>{c}</code>{(' — ' + n) if n else ''}"
                       for c, n in attente]
            lignes.append("")
            lignes.append("<code>/approuver identifiant</code>")
            await self.client.envoyer(chat, "\n".join(lignes), CLAVIER)
            return

        if self.annuaire.role(cible) is None:
            await self.client.envoyer(
                chat, f"<code>{cible}</code> n'a pas déposé de demande.", CLAVIER)
            return

        self.annuaire.inscrire(cible, Role.OBSERVATEUR)
        await self.client.envoyer(
            chat, f"✅ <code>{cible}</code> est désormais observateur.", CLAVIER)
        # Prévenir l'intéressé : sinon il attend sans savoir.
        await self._alerter_un(
            cible,
            "✅ <b>Accès approuvé</b>\n\nVous pouvez consulter l'état de la "
            "collecte et recevrez les alertes.\n\n" + AIDE,
        )

    async def _commande_refuser(self, chat: str, texte: str, role) -> None:
        if not role.peut_installer_jeton:
            await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            return
        cible = texte[len("/refuser"):].strip()
        if not cible:
            await self.client.envoyer(
                chat, "Usage : <code>/refuser identifiant</code>", CLAVIER)
            return
        if self.annuaire.revoquer(cible):
            await self.client.envoyer(chat, f"✅ Demande de <code>{cible}</code> "
                                            f"refusée.", CLAVIER)
        else:
            await self.client.envoyer(chat, f"<code>{cible}</code> n'est pas "
                                            f"inscrit.", CLAVIER)

    async def _commande_operateurs(self, chat: str, role) -> None:
        if not role.peut_installer_jeton:
            await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            return
        inscrits = self.annuaire.lister()
        lignes = [f"<b>{len(inscrits)} opérateur(s)</b>", ""]
        for identifiant, r, nom in inscrits:
            marque = " ← vous" if identifiant == chat else ""
            lignes.append(f"• <code>{identifiant}</code> — {r}"
                          f"{' (' + nom + ')' if nom else ''}{marque}")
        lignes.append("")
        lignes.append("Retirer un accès : <code>/revoquer identifiant</code>")
        await self.client.envoyer(chat, "\n".join(lignes), CLAVIER)

    async def _commande_revoquer(self, chat: str, texte: str, role) -> None:
        if not role.peut_installer_jeton:
            await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            return
        cible = texte[len("/revoquer"):].strip()
        if not cible:
            await self.client.envoyer(
                chat, "Usage : <code>/revoquer identifiant</code>", CLAVIER)
            return
        if cible == chat:
            # Se retirer soi-même laisserait peut-être le bot sans aucun
            # administrateur, donc sans personne pour renouveler le jeton.
            await self.client.envoyer(
                chat, "Vous ne pouvez pas révoquer votre propre accès.", CLAVIER)
            return
        if self.annuaire.revoquer(cible):
            await self.client.envoyer(chat, f"✅ Accès retiré à <code>{cible}</code>.",
                                      CLAVIER)
        else:
            await self.client.envoyer(chat, f"<code>{cible}</code> n'est pas inscrit.",
                                      CLAVIER)

    async def _commande_ssid(self, chat: str, texte: str,
                             message_id: int | None, role) -> None:
        if not role.peut_installer_jeton:
            # Le point qui justifie les rôles : installer un jeton, c'est
            # choisir quel compte de courtier est collecté.
            if message_id is not None:
                await self.client.effacer(chat, message_id)
            await self.client.envoyer(chat, RESERVE_ADMIN, CLAVIER)
            return
        jeton = texte[len("/ssid"):].strip()

        # Effacer AVANT de répondre : le jeton ne doit pas rester affiché plus
        # longtemps que nécessaire dans la conversation.
        if message_id is not None:
            await self.client.effacer(chat, message_id)

        if not jeton:
            await self.client.envoyer(chat, INSTRUCTIONS_JETON, CLAVIER)
            return

        try:
            resultat = await self._installer_jeton(jeton)
        except Exception as erreur:                      # noqa: BLE001
            await self.client.envoyer(
                chat, f"❌ Jeton refusé.\n\n<code>{erreur}</code>", CLAVIER)
            return
        await self.client.envoyer(chat, resultat, CLAVIER)
