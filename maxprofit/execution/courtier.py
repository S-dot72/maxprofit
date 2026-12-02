"""
Le courtier démo : la seule classe du projet qui appelle `buy()`.

--- ⚠ Pourquoi elle ne vit pas dans `collect` ------------------------------

L'adaptateur de collecte possède déjà un client connecté. Y ajouter une
méthode `passer_ordre()` aurait économisé cent lignes et créé le problème que
tout ce projet essaie d'éviter : le processus qui enregistre les données
serait aussi celui qui trade. Une erreur dans la sonde arrêterait la collecte,
et quatorze jours de série continue ne se rattrapent pas.

Ce sont donc deux clients, deux processus, deux responsabilités. Le coût est
une seconde connexion au broker ; le bénéfice est qu'aucun bug d'exécution ne
peut toucher la collecte.

--- ⚠ Ce qui est verrouillé et ne se configure pas -------------------------

    demo=True                 en dur dans l'appel, pas un paramètre
    exiger_un_compte_demo()   AVANT que le client n'existe

Le second contrôle est le seul qui compte : `demo=True` est une intention,
`isDemo` dans le jeton est un fait. Les deux peuvent diverger — un jeton
capturé sur le compte réel avec `demo=True` connecte au compte réel sans rien
dire. La vérification a lieu avant la construction du client, pour qu'aucun
socket ne s'ouvre sur un compte non démontré démo.
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from types import TracebackType

from maxprofit.core.errors import BotError
# `_forcer_region` est privé et importé quand même, sciemment : sans lui la
# bibliothèque choisit une région au hasard parmi celles qu'elle connaît, et
# un client démo finit sur un point d'accès réel. Le dupliquer ici créerait
# deux vérités sur la même question.
from maxprofit.collect.pocketoption import (
    SessionExpiree,
    SourceIndisponible,
    _forcer_region,
    abandonner_client,
    etat_du_socket,
    installer_boucle_asyncio,
    installer_connexion_maitrisee,
    lire_le_sondage,
    points_d_acces,
    preparer_client,
    sonder_le_chemin,
    verifier_ssid,
)
from maxprofit.core.payout import au_plafond
from maxprofit.core.types import Candle
from maxprofit.execution.garde import Plafonds, exiger_un_compte_demo
from maxprofit.execution.journal import Execution

log = logging.getLogger(__name__)

#: Attente maximale de l'ouverture du socket.
DELAI_CONNEXION_SEC = 30.0
#: Attente maximale d'un premier tick après abonnement. Au-delà, l'actif est
#: muet et l'on préfère le dire que placer un ordre sur un prix inconnu.
DELAI_PREMIER_TICK_SEC = 20.0
#: Marge accordée au dénouement, au-delà de l'échéance elle-même.
MARGE_DENOUEMENT_SEC = 30.0

#: Attente maximale d'une clôture dans l'historique diffusé par le broker,
#: pour un ordre que `check_win` ne connaît pas.
ATTENTE_HISTORIQUE_SEC = 20.0

#: Limite de temps imposée à `get_candles`, qui n'en a aucune.
DELAI_HISTORIQUE_SEC = 15.0


def maintenant_ms() -> int:
    return int(time.time() * 1000)


class CourtierDemo:
    """Un client de trading, sur compte démo, et rien d'autre."""

    def __init__(self, ssid: str, plafonds: Plafonds, period_sec: int = 60):
        # Dans cet ordre : on refuse AVANT de construire quoi que ce soit.
        verifier_ssid(ssid)
        exiger_un_compte_demo(ssid)
        self.ssid = ssid
        self.plafonds = plafonds
        self.period_sec = period_sec
        self._client = None
        self._globals = None
        self._boucle = None
        self.ordres_places = 0
        self._debut_sec = time.monotonic()

    # --- cycle de vie -------------------------------------------------------

    def __enter__(self) -> "CourtierDemo":
        self.connecter()
        return self

    def __exit__(self, *_: object) -> None:
        self.fermer()

    def connecter(self, etape=None) -> None:
        """`etape(texte)`, facultatif, reçoit l'avancement : quelle adresse,
        socket ou authentification. C'est ce que `/etat` affiche pendant la
        connexion."""
        etape = etape or (lambda texte: None)
        from pocketoptionapi import global_value
        from pocketoptionapi.stable_api import PocketOption

        self._globals = global_value
        # ⚠ AVANT de construire le client. La bibliothèque appelle
        # `asyncio.get_event_loop()` dans son constructeur, et un thread
        # secondaire n'en a pas : sans cette ligne, « There is no current
        # event loop in thread 'course-plan' ». En local ça passait, le thread
        # principal en possédant une — c'est le déplacement dans un thread qui
        # l'a révélé, en production.
        self._boucle = installer_boucle_asyncio(getattr(self, "_boucle", None))

        # ⚠ LA CASCADE DE POINTS D'ACCÈS ÉTAIT DANS LE COLLECTEUR SEUL.
        #
        # Le broker publie deux adresses démo, la bibliothèque n'en essaie
        # qu'une, et j'ai posé la cascade dans `PocketOptionSource` — qui sert
        # à COLLECTER. Cette classe-ci a son propre code de connexion : elle
        # est donc restée bloquée sur la première adresse, et la localisation
        # des erreurs ajoutée pour l'occasion l'a désignée du doigt —
        # « courtier.py:115 dans connecter() » — là où le message nu avait
        # laissé chercher ailleurs.
        #
        # Corriger un chemin de connexion sur deux, c'est ne rien corriger :
        # la collecte repartait et la course restait au sol.
        installer_connexion_maitrisee()
        adresses = points_d_acces(demo=True)
        echecs: list[str] = []
        premiere_url: str | None = None
        for rang, nom in enumerate(adresses):
            url = _forcer_region(demo=True, nom=nom)
            premiere_url = premiere_url or url
            try:
                etape(f"broker {nom} ({rang + 1}/{len(adresses)}) : "
                      f"ouverture du socket")
                # `demo=True` en dur : ce n'est pas un paramètre de la classe.
                self._client = PocketOption(demo=True, ssid=self.ssid)
                preparer_client(self._client)
                self._client.connect()
                self._attendre_le_socket()
                etape(f"broker {nom} ({rang + 1}/{len(adresses)}) : "
                      f"authentification")
                # ⚠ L'AUTHENTIFICATION EST DANS LA BOUCLE, ET C'EST TOUT
                # L'ENJEU.
                #
                # Elle était en dehors, et je l'y avais mise en raisonnant
                # qu'« un jeton refusé ne se répare pas en changeant
                # d'adresse ». Vrai pour un jeton périmé. Faux pour une adresse
                # qui n'authentifie pas.
                #
                # Car les deux adresses démo ne sont pas équivalentes :
                # `try-demo-eu` ouvre le socket et sert le catalogue des actifs
                # sans authentifier la session. Quand `demo-api-eu` expirait
                # depuis l'hébergeur, la cascade basculait dessus, le socket
                # s'ouvrait, et l'on levait `SessionExpiree` en accusant le
                # jeton — lequel authentifiait parfaitement depuis un poste
                # local, solde reçu à l'appui.
                #
                # Une adresse qui ouvre sans authentifier est donc un ÉCHEC de
                # cette adresse, pas du jeton. On passe à la suivante.
                self._verifier_authentification()
            except (SourceIndisponible, SessionExpiree) as erreur:
                echecs.append(f"{nom} ({erreur})")
                log.warning("Point d'accès %s injoignable (%d/%d) : %s",
                            nom, rang + 1, len(adresses), erreur)
                self._fermer_client_sans_bruit()
                continue
            if rang:
                log.warning("Courtier connecté par le repli %s après %d "
                            "échec(s).", nom, rang)
            break
        else:
            # Toutes les adresses ont échoué. Si l'une au moins a ouvert son
            # socket sans authentifier, c'est le jeton qu'il faut recapturer ;
            # si aucune n'a ouvert, c'est le réseau. Le message porte les deux
            # cas parce qu'ils appellent des gestes opposés.
            diagnostic = ""
            if premiere_url:
                sondage = sonder_le_chemin(premiere_url)
                diagnostic = (f"\nDiagnostic depuis l'hébergeur : {sondage}.\n"
                              f"{lire_le_sondage(sondage)}")
            raise SessionExpiree(
                "Aucun point d'accès n'a authentifié la session. Tentés : "
                + " | ".join(echecs or ["aucun"])
                + ". Si l'un a ouvert son socket sans donner de solde, "
                  "recapturez le jeton ; si aucun n'a ouvert, c'est le réseau "
                  "vers le broker." + diagnostic)

    def _fermer_client_sans_bruit(self) -> None:
        """Referme un client à moitié ouvert sans lever : on traite déjà un
        échec, et une seconde erreur masquerait la première."""
        client, self._client = self._client, None
        if client is not None:
            abandonner_client(client)

    def _attendre_le_socket(self) -> None:
        """Attend l'ouverture du socket, ou lève.

        Extrait pour que la cascade de points d'accès puisse le rejouer sur
        l'adresse suivante : un socket qui n'ouvre pas est précisément le cas
        où il faut changer de chemin.
        """
        limite = time.monotonic() + DELAI_CONNEXION_SEC
        while time.monotonic() < limite:
            ouvert, erreur = etat_du_socket(self._client, self._globals)
            if erreur:
                raise SourceIndisponible(
                    f"Erreur WebSocket à la connexion : {erreur}")
            if ouvert:
                return
            time.sleep(0.2)
        raise SourceIndisponible(
            f"Socket non ouvert après {DELAI_CONNEXION_SEC:.0f} s.")

    def _verifier_authentification(self) -> None:
        # Le solde est le SEUL signal d'authentification : le catalogue des
        # actifs est diffusé à tout le monde, authentifié ou non. Sans ce
        # contrôle, on placerait des ordres qui ne partent nulle part.
        limite = time.monotonic() + DELAI_CONNEXION_SEC
        while time.monotonic() < limite:
            if getattr(self._globals, "balance_updated", None) or \
                    getattr(self._globals, "balance", None) is not None:
                log.info("Courtier démo authentifié. Solde : %s",
                         self._globals.balance)
                return
            time.sleep(0.2)
        raise SessionExpiree(
            "Aucun solde reçu : le broker n'a pas authentifié la session. "
            "Le catalogue des actifs arrive quand même, donc tout aurait l'air "
            "normal — mais aucun ordre ne partirait. Recapturez le jeton.")

    def fermer(self) -> None:
        if self._client is not None:
            # L'abandon referme le socket et termine le thread. `disconnect()`
            # de la bibliothèque ne faisait ni l'un ni l'autre, et remettait à
            # faux l'indicateur « connecté » partagé avec le collecteur.
            abandonner_client(self._client)
            self._client = None

    # --- lecture du marché --------------------------------------------------

    def suivre(self, pair: str) -> None:
        """S'abonne à un actif. Sans cela, `prix()` n'a rien à lire."""
        self._exiger_connecte()
        self._client.change_symbol(pair, self.period_sec)
        limite = time.monotonic() + DELAI_PREMIER_TICK_SEC
        while time.monotonic() < limite:
            if self._client.GetTicks(pair):
                return
            time.sleep(0.2)
        raise SourceIndisponible(
            f"{pair} n'a envoyé aucun tick en {DELAI_PREMIER_TICK_SEC:.0f} s. "
            f"Placer un ordre sur un prix inconnu fausserait la mesure du "
            f"glissement, qui est tout l'objet de la sonde.")

    def prix(self, pair: str) -> float:
        """Le dernier prix vu. Lève plutôt que de rendre une valeur périmée."""
        self._exiger_connecte()
        tampon = self._client.GetTicks(pair)
        if not tampon:
            raise SourceIndisponible(f"Aucun tick disponible sur {pair}.")
        try:
            return float(tampon[-1]["price"])
        except (KeyError, TypeError, ValueError) as erreur:
            raise SourceIndisponible(
                f"Dernier tick illisible sur {pair} : {tampon[-1]!r}"
            ) from erreur

    def payout(self, pair: str) -> float:
        """Le payout affiché à cet instant. Lève s'il est indisponible.

        Rendre un défaut ici fausserait E1 — la mesure qui compare précisément
        ce payout à celui que le broker applique.
        """
        self._exiger_connecte()
        valeur = self._client.GetPayout(pair)
        if valeur is None:
            raise SourceIndisponible(
                f"Payout indisponible sur {pair}. La bibliothèque avale ses "
                f"erreurs et rend None : impossible de dire si l'actif est "
                f"fermé ou si la trame a échoué.")
        return float(valeur)

    def solde(self) -> float:
        """Le solde du compte, tel que le broker le connaît.

        C'est LA vérité. Tenir un livre parallèle et le comparer ensuite
        revient à entretenir deux comptabilités dont l'une finira par mentir.

        Lève si le solde n'est pas connu : rendre zéro ferait croire à un
        compte vidé, et rendre le dernier connu ferait passer une panne de
        lecture pour un marché immobile.
        """
        self._exiger_connecte()
        valeur = getattr(self._globals, "balance", None)
        if valeur is None:
            raise SourceIndisponible(
                "Solde inconnu : le broker ne l'a pas encore envoyé, ou la "
                "session n'est pas authentifiée.")
        return float(valeur)

    # --- l'univers : TOUTES les paires au plafond ---------------------------

    def ordres_clotures(self) -> list[dict]:
        """Les ordres clôturés que le broker a envoyés (« updateClosedDeals »).

        Diffusés à la connexion : c'est ce qui permet de retrouver, après un
        redémarrage, un ordre parti sans avoir été journalisé.
        """
        self._exiger_connecte()
        deals = self._client.api.GetClosedDeals() or []
        return ramener_en_utc([d for d in deals if isinstance(d, dict)],
                              self._decalage_horaire_sec())

    def paires_au_plafond(self) -> list[str]:
        """Les actifs OUVERTS qui paient le maximum, tous confondus.

        ⚠ Les quatre paires épinglées sont une décision de COLLECTE, pas de
        trading. S'y limiter pour chercher des signaux réduirait le champ à
        une poignée d'actifs alors que la plateforme en cote près de deux
        cents, dont plusieurs dizaines au plafond à tout instant.

        `GetPairs` lit le catalogue des payouts — diffusé à tout le monde, sans
        abonnement. Aucun coût réseau supplémentaire.
        """
        self._exiger_connecte()
        catalogue = self._client.GetPairs()
        if not catalogue:
            raise SourceIndisponible(
                "Catalogue des paires indisponible. La bibliothèque avale ses "
                "erreurs et rend None : impossible de dire si le socket est "
                "muet ou si la trame a échoué.")
        return sorted(
            nom for nom, info in catalogue.items()
            if info.get("active") and au_plafond(float(info.get("payout", 0))))

    def _decalage_horaire_sec(self) -> int:
        """Le décalage du broker, ARRONDI À L'HEURE — même règle que la collecte.

        Arrondir est ce qui rend la mesure robuste : un fuseau est un nombre
        entier d'heures, la latence réseau se compte en secondes. Sans cet
        arrondi, `get_server_timestamp()` traîne de ~3 s et l'on inscrirait ce
        retard dans chaque horodatage de bougie.
        """
        decalage = self._decalage_ms()
        if decalage is None:
            return 0
        return round(decalage / 3_600_000) * 3600

    def bougies(self, pair: str, count: int = 300) -> list[Candle]:
        """L'historique M1 d'un actif, demandé au broker.

        ⚠ Source DIFFÉRENTE de celle du backtest, et il faut le dire. Le
        backtest lit notre base, qui ne contient que les paires collectées ;
        la course doit pouvoir trader n'importe quel actif au plafond, et le
        broker est alors la seule source. Les deux devraient coïncider — même
        flux, même agrégation à la minute — mais ce n'est pas garanti, et une
        divergence rendrait le direct différent du backtest.

        Pour les quatre paires épinglées, la comparaison est possible : notre
        base a les mêmes minutes. C'est le contrôle à faire avant d'accorder
        du crédit à un résultat obtenu en direct.
        """
        self._exiger_connecte()
        if not self._get_candles_borne(pair):
            raise SourceIndisponible(f"Historique refusé sur {pair}.")
        brut = (self._globals.pairs.get(pair) or {}).get("history") or []
        decalage = self._decalage_horaire_sec()
        sortie: list[Candle] = []
        for ligne in brut:
            try:
                sortie.append(Candle(
                    pair=pair, tf_sec=60,
                    ts_sec=int(ligne["time"]) - decalage,
                    open=float(ligne["open"]), high=float(ligne["high"]),
                    low=float(ligne["low"]), close=float(ligne["close"]),
                    # Le broker ne dit pas combien de ticks composent sa
                    # bougie. On met 1 plutôt que 0 : zéro voudrait dire
                    # « bougie vide », ce qui est faux et ferait écarter la
                    # bougie par le critère de qualité du §2.4.
                    tick_count=1, complete=True))
            except (KeyError, TypeError, ValueError):
                continue
        return sorted(sortie, key=lambda c: c.ts_sec)

    def _get_candles_borne(self, pair: str) -> bool:
        """`get_candles` avec une limite de temps, parce qu'elle n'en a pas.

        ⚠ La fonction de la bibliothèque contient un `while True` sans
        condition de sortie : si l'historique n'arrive jamais, elle boucle
        INDÉFINIMENT. Ce n'est pas une exception, c'est un blocage — le thread
        appelant ne rend jamais la main, aucune erreur n'est levée, et un
        superviseur bâti pour rattraper des exceptions ne voit rien du tout.

        C'est arrivé en production : la course est restée verte, sans un seul
        échec au compteur, figée sur son message de démarrage.

        On l'exécute donc dans un thread sacrifiable. S'il ne rend pas la main
        à temps, on abandonne cet actif et on passe au suivant. Le thread
        resté dedans est un coût réel qu'on accepte faute de pouvoir
        l'interrompre — mais il est `daemon`, et le nombre d'actifs est fini.
        """
        fini = threading.Event()
        resultat: dict[str, bool] = {}

        def travailler():
            try:
                resultat["ok"] = bool(
                    self._client.get_candles(pair, 60, count_request=1))
            except Exception as erreur:          # noqa: BLE001
                log.debug("get_candles(%s) : %r", pair, erreur)
                resultat["ok"] = False
            finally:
                fini.set()

        threading.Thread(target=travailler, daemon=True,
                         name=f"historique-{pair}").start()
        if not fini.wait(DELAI_HISTORIQUE_SEC):
            log.warning(
                "Historique de %s non rendu en %.0f s : actif abandonné. La "
                "fonction de la bibliothèque boucle sans limite, on ne peut "
                "que la laisser derrière nous.", pair, DELAI_HISTORIQUE_SEC)
            return False
        return resultat.get("ok", False)

    # --- l'ordre ------------------------------------------------------------

    def placer(self, pair: str, sens: str, expiration_sec: int,
               mise: float | None = None) -> Execution:
        """Passe un ordre et rend son enregistrement, abouti ou refusé.

        Les trois horodatages sont pris ici et nulle part ailleurs : c'est le
        découpage signal -> clic -> acceptation qui est mesuré, et le déporter
        chez l'appelant le rendrait dépendant de ce que fait l'appelant entre
        les deux.
        """
        self._exiger_connecte()
        self._exiger_dans_les_plafonds()
        # ⚠ La mise est un ARGUMENT, et son absence signifie « le plafond ».
        #
        # La première version misait TOUJOURS `plafonds.mise`. La sonde
        # d'exécution, qui mise un montant fixe, n'y voyait rien ; la
        # martingale, elle, plaçait trois fois le même montant et son échelle
        # était purement décorative. Le bogue a abandonné une course en
        # production sans que rien d'autre ne le signale.
        mise = self.plafonds.mise if mise is None else float(mise)
        if not (0 < mise <= self.plafonds.mise):
            raise BotError(
                f"mise hors ]0,{self.plafonds.mise}] : {mise}. Le plafond est "
                f"calculé depuis le plan ; une mise au-dessus veut dire que "
                f"le dimensionnement a dérapé, et mieux vaut refuser l'ordre "
                f"que le placer.")

        signal_ts = maintenant_ms()
        prix_attendu = self.prix(pair)
        payout_flux = self.payout(pair)

        execution = Execution(
            pair=pair, sens=sens, mise=mise,
            signal_ts_ms=signal_ts, prix_attendu=prix_attendu,
            payout_flux_pct=payout_flux, expiration_sec=expiration_sec,
        )

        execution.clic_ts_ms = maintenant_ms()
        try:
            abouti, order_id = self._client.buy(
                mise, pair, sens, expiration_sec)
        except Exception as erreur:          # noqa: BLE001
            # La bibliothèque avale déjà presque tout ; ce qui remonte ici est
            # inattendu. On l'enregistre comme un refus plutôt que de perdre
            # l'ordre : un refus non compté fausse le nombre de trades.
            execution.refus = f"exception : {erreur!r}"
            log.error("Ordre %s %s : %r", pair, sens, erreur)
            return execution

        self.ordres_places += 1
        execution.accepte_ts_ms = maintenant_ms()
        brut = getattr(self._globals, "order_data", None) or {}
        execution.brut = dict(brut) if isinstance(brut, dict) else {"brut": brut}

        if not abouti or order_id is None:
            # ⚠ « REFUS SANS MOTIF » ÉTAIT NOTRE FAUTE, PAS CELLE DU BROKER.
            #
            # 34 ordres refusés d'affilée sur BTCUSD_otc, et le journal n'en
            # disait rien : `order_data` est vide quand la bibliothèque échoue,
            # donc on enregistrait la chaîne « refus sans motif » et l'on
            # jetait tout le reste. Impossible de savoir si la mise était sous
            # le minimum de l'actif, si l'échéance n'était pas acceptée
            # dessus, ou si le socket avait lâché.
            #
            # On garde donc ce que la bibliothèque expose AILLEURS, plus le
            # contexte de l'ordre. Un refus doit pouvoir être expliqué après
            # coup sans avoir à le reproduire.
            execution.brut = {
                **execution.brut,
                "refus_contexte": {
                    "mise": mise,
                    "payout_flux_pct": payout_flux,
                    "expiration_sec": expiration_sec,
                    "prix_attendu": prix_attendu,
                    "erreur_websocket": _texte(
                        getattr(self._globals, "websocket_error_reason", None)),
                    "websocket_en_erreur": bool(
                        getattr(self._globals, "check_websocket_if_error",
                                False)),
                    "resultat_brut": _texte(
                        getattr(self._globals, "result", None)),
                },
            }
            contexte = execution.brut["refus_contexte"]
            execution.refus = str(
                execution.brut.get("error")
                or contexte["erreur_websocket"]
                or contexte["resultat_brut"]
                or f"refus sans motif (mise {mise:.2f} $, flux "
                   f"{payout_flux:.0f} %, {expiration_sec} s)")
            execution.accepte_ts_ms = None
            log.warning("Refus sur %s : %s | contexte %s",
                        pair, execution.refus, contexte)
            return execution

        execution.accepte = True
        execution.order_id = str(order_id)
        execution.prix_entree = _flottant(execution.brut, "openPrice", "open")
        execution.payout_broker_pct = _flottant(
            execution.brut, "percentProfit", "profit_percent")
        ouverture = _flottant(execution.brut, "openTimestamp")
        if ouverture is not None:
            execution.ouverture_ts_ms = int(ouverture * 1000)
        execution.decalage_broker_ms = self._decalage_ms()
        return execution

    def _decalage_ms(self) -> int | None:
        """De combien l'horloge du broker avance sur la nôtre, maintenant.

        Mesuré à chaque ordre, et non une fois pour toutes : c'est la seule
        façon de comparer `openTimestamp` (horloge broker) à notre horodatage
        d'acceptation. Sans lui, le premier ordre passé annonçait « +7202 s
        d'écart d'expiration » sur un contrat de 60 s — l'horloge du broker
        avance de deux heures.

        `None` si la bibliothèque ne le donne pas : une valeur devinée ferait
        passer un décalage d'horloge pour un délai d'exécution.
        """
        try:
            serveur = self._client.get_server_timestamp()
        except Exception as erreur:          # noqa: BLE001
            log.debug("Horodatage serveur indisponible : %r", erreur)
            return None
        if serveur is None:
            return None
        try:
            return int(float(serveur) * 1000) - maintenant_ms()
        except (TypeError, ValueError):
            return None

    def denouer(self, execution: Execution) -> Execution:
        """Attend le dénouement et complète l'enregistrement.

        Bloque jusqu'à l'échéance plus une marge. La bibliothèque rend
        `(None, "unknown")` au bout de soixante secondes sans réponse : on
        enregistre « unknown » tel quel plutôt que de deviner, parce qu'un
        résultat deviné contaminerait exactement la mesure qu'on cherche.
        """
        if not execution.accepte or execution.order_id is None:
            return execution
        self._exiger_connecte()

        # ⚠ ATTENDRE L'ÉCHÉANCE AVANT D'INTERROGER.
        #
        # `check_win` de la bibliothèque abandonne au bout de SOIXANTE
        # SECONDES et rend « unknown ». Sur une option de 15 minutes, elle
        # rendrait donc « unknown » à tous les coups : chaque session serait
        # interrompue dès le premier pas, la martingale ne descendrait jamais
        # son échelle, et chaque mise serait perdue — sans une seule erreur.
        #
        # Les 26 ordres d'essai étaient à 60 s d'échéance : la limite tenait
        # tout juste, et le défaut est resté invisible.
        self._attendre_l_echeance(execution)
        profit, statut = self._client.check_win(execution.order_id)
        execution.resultat = statut
        execution.profit = None if profit is None else float(profit)
        if statut not in ("win", "loose", "draw"):
            # ⚠ `check_win` NE CONNAÎT QUE LES ORDRES DE SON PROPRE CLIENT.
            # Un ordre placé par une autre instance — l'ancienne, pendant le
            # chevauchement d'un déploiement — ou avant un redémarrage lui est
            # inconnu : il rend « unknown » sur-le-champ, et un ordre GAGNÉ
            # aurait été compté pour sa mise perdue. Le broker, lui, diffuse
            # chaque clôture à tous les sockets du compte : on l'y cherche.
            retrouve = self._chercher_dans_l_historique(execution.order_id)
            if retrouve is not None:
                return self._completer_depuis(execution, retrouve)

        deal = None
        # ⚠ `check_win` et le détail de l'ordre ne parlent pas de la même
        # chose. Mesuré au premier ordre perdu : `check_win` a rendu 0, le
        # détail portait -1. Le premier est ce que la position RAPPORTE
        # (rien), le second ce qu'elle a COÛTÉ net (la mise). Le second est
        # celui qu'on veut — il se somme directement en variation de solde —
        # et il écrase le premier quelques lignes plus bas.
        try:
            deal = self._client.get_async_order(execution.order_id)
        except Exception as erreur:          # noqa: BLE001
            log.debug("Détail d'ordre indisponible : %r", erreur)
        if isinstance(deal, dict):
            execution.brut = {**execution.brut, "denouement": deal}
            execution.prix_sortie = _flottant(deal, "closePrice", "close")
            if execution.prix_entree is None:
                execution.prix_entree = _flottant(deal, "openPrice", "open")
            if execution.payout_broker_pct is None:
                execution.payout_broker_pct = _flottant(deal, "percentProfit")
            net = _flottant(deal, "profit")
            if net is not None:
                execution.profit = net
            ferme = _flottant(deal, "closeTimestamp")
            if ferme is not None:
                # La bibliothèque parle en secondes ; on stocke en ms, et le
                # suffixe du champ le dit (§5). Horloge BROKER.
                execution.expiration_ts_ms = int(ferme * 1000)
            ouverture = _flottant(deal, "openTimestamp")
            if ouverture is not None and execution.ouverture_ts_ms is None:
                execution.ouverture_ts_ms = int(ouverture * 1000)

        # ⚠ LE DERNIER RECOURS, et il porte maintenant le solde du plan.
        #
        # Le commentaire ci-dessus note que `check_win` rend 0 sur un ordre
        # perdu là où le détail porte -1. Tant que le détail répond, il écrase
        # le 0 et tout va bien. Mais il peut ne pas répondre — c'est un appel
        # réseau de plus, enveloppé dans un `except` qui le laisse passer.
        #
        # Tant que le solde venait du broker, cela ne coûtait qu'une ligne
        # imprécise au journal. Depuis que le solde est LA SOMME DE CES
        # PROFITS, une perte enregistrée à 0 rend le plan plus riche qu'il
        # n'est — exactement le livre parallèle divergent qu'on a supprimé,
        # revenu par une autre porte.
        #
        # La mise est connue, elle : une option binaire perdue coûte la mise
        # entière, et rien d'autre.
        if execution.resultat == "loose" and not execution.profit:
            execution.profit = -execution.mise
        elif execution.resultat == "draw" and execution.profit is None:
            execution.profit = 0.0
        return execution

    def issue_dans_l_historique(self, execution: Execution) -> Execution | None:
        """L'ordre complété d'après l'historique du broker, sans attendre ;
        `None` si le broker n'en a rien diffusé."""
        self._exiger_connecte()
        deal = self._chercher_dans_l_historique(execution.order_id, 0.0)
        if deal is None:
            return None
        resolu = self._completer_depuis(copy.copy(execution), deal)
        return resolu if resolu.resultat in ("win", "loose", "draw") else None

    def _chercher_dans_l_historique(self, order_id,
                                    attente_sec: float = ATTENTE_HISTORIQUE_SEC):
        """La clôture de `order_id` telle que le broker l'a diffusée, ou None.

        Deux sources, toutes deux alimentées par le socket : les clôtures
        reçues pendant la connexion (« successcloseOrder ») et l'historique
        envoyé à la connexion (« updateClosedDeals »).
        """
        cible = str(order_id)
        limite = time.monotonic() + attente_sec
        while True:
            for deal in self._deals_connus():
                if str(deal.get("id")) == cible:
                    return deal
            if time.monotonic() >= limite:
                return None
            time.sleep(0.5)

    def ordres_jumeaux(self, execution: Execution,
                       fenetre_sec: float = 30.0) -> list[dict]:
        """Les ordres du compte identiques à `execution` — même actif, même
        sens, même mise, ouverts à moins de `fenetre_sec` — sauf lui.

        Le broker diffuse chaque clôture à tous les sockets du compte : un
        ordre passé par un AUTRE programme y apparaît aussi. Horloge du
        broker des deux côtés : sans heure d'ouverture du broker, rien n'est
        comparé."""
        if not execution.accepte or execution.order_id is None:
            return []
        ouverture_ms = execution.ouverture_ts_ms
        if ouverture_ms is None and execution.accepte_ts_ms is not None \
                and execution.decalage_broker_ms is not None:
            ouverture_ms = execution.accepte_ts_ms + execution.decalage_broker_ms
        if ouverture_ms is None:
            return []
        vus = {str(execution.order_id)}
        jumeaux = []
        for deal in self._deals_connus():
            lu = execution_depuis_deal(dict(deal))
            if lu is None or lu.order_id in vus:
                continue
            if (lu.pair != execution.pair or lu.sens != execution.sens
                    or abs(lu.mise - execution.mise) > 0.005
                    or abs(lu.ouverture_ts_ms - ouverture_ms)
                    > fenetre_sec * 1000):
                continue
            vus.add(lu.order_id)
            jumeaux.append(deal)
        return jumeaux

    def _deals_connus(self) -> list[dict]:
        g = self._globals
        deals: list[dict] = []
        for message in list(getattr(g, "closed_orders", None) or []):
            if isinstance(message, dict):
                deals.extend(d for d in message.get("deals") or []
                             if isinstance(d, dict))
        try:
            deals.extend(d for d in (self._client.api.GetClosedDeals() or [])
                         if isinstance(d, dict))
        except Exception as erreur:              # noqa: BLE001
            log.debug("Historique des clôtures illisible : %r", erreur)
        return deals

    def _completer_depuis(self, execution: Execution, deal: dict) -> Execution:
        # Horloge BROKER, comme le reste de `denouer` : on ne mélange pas deux
        # conventions dans la même ligne du journal.
        lu = execution_depuis_deal(dict(deal))
        if lu is None:
            return execution
        profit = lu.profit
        pct = lu.payout_broker_pct
        if lu.resultat == "win" and pct and profit is not None and \
                abs(profit - execution.mise * (1 + pct / 100)) < 0.02:
            # Certaines trames portent le RETOUR (mise comprise), pas le gain
            # net : le solde du plan est la somme des gains nets.
            profit = round(profit - execution.mise, 2)
        execution.resultat, execution.profit = lu.resultat, profit
        execution.prix_sortie = lu.prix_sortie
        execution.prix_entree = execution.prix_entree or lu.prix_entree
        execution.payout_broker_pct = (execution.payout_broker_pct
                                       or lu.payout_broker_pct)
        execution.expiration_ts_ms = lu.expiration_ts_ms
        execution.ouverture_ts_ms = execution.ouverture_ts_ms or lu.ouverture_ts_ms
        execution.brut = {**execution.brut, "denouement": deal}
        log.info("Ordre %s retrouvé dans l'historique du broker : %s (%+.2f $).",
                 execution.order_id, execution.resultat, execution.profit or 0)
        return execution

    def _attendre_l_echeance(self, execution: Execution) -> None:
        """Dort jusqu'à l'expiration, plus une marge, par petits pas.

        Par petits pas et non d'un bloc : le thread doit pouvoir être
        interrompu, et un sommeil de quinze minutes rendrait un arrêt de
        service muet pendant tout ce temps.
        """
        if execution.accepte_ts_ms is None:
            return
        cible = (execution.accepte_ts_ms / 1000
                 + execution.expiration_sec + MARGE_DENOUEMENT_SEC)
        restant = cible - time.time()
        if restant > 0:
            log.info("Attente du dénouement : %.0f s (échéance %d s).",
                     restant, execution.expiration_sec)
        while True:
            restant = cible - time.time()
            if restant <= 0:
                return
            time.sleep(min(5.0, restant))

    # --- gardes -------------------------------------------------------------

    def _exiger_connecte(self) -> None:
        if self._client is None:
            raise BotError(
                "Courtier non connecté : appelez connecter(), ou utilisez-le "
                "comme gestionnaire de contexte.")

    def _exiger_dans_les_plafonds(self) -> None:
        if self.ordres_places >= self.plafonds.ordres_max:
            raise BotError(
                f"Plafond atteint : {self.ordres_places} ordres. Au-delà, le "
                f"broker limite le débit et la sonde mesurerait une latence "
                f"qu'elle a créée elle-même.")
        ecoule = time.monotonic() - self._debut_sec
        if ecoule >= self.plafonds.duree_max_sec:
            raise BotError(
                f"Durée maximale atteinte : {ecoule / 3600:.1f} h.")


def ramener_en_utc(deals: list[dict], decalage_sec: int) -> list[dict]:
    """Les horodatages du broker, ramenés en UTC vrai.

    ⚠ L'HORLOGE DU BROKER AVANCE DE DEUX HEURES. `/rapatrier` annonçait
    « 00:37 UTC » un ordre ouvert à 22:37 UTC ; surtout, la réservation
    (datée en UTC vrai) ne pouvait jamais retrouver son ordre (daté à l'heure
    du broker) : deux heures d'écart pour trois minutes de tolérance. Même
    arrondi à l'heure que la collecte.
    """
    sortie = []
    for deal in deals:
        copie = dict(deal)
        for champ in ("openTimestamp", "closeTimestamp"):
            valeur = _flottant(deal, champ)
            if valeur is not None:
                copie[champ] = valeur - decalage_sec
        copie["decalage_broker_sec"] = decalage_sec
        sortie.append(copie)
    return sortie


def execution_depuis_deal(deal: dict) -> Execution | None:
    """Un ordre clôturé du broker, au format du journal. `None` s'il est
    illisible.

    Même lecture que `CourtierDemo.denouer` : « profit » est le gain NET ; un
    ordre perdu en rend zéro et coûte sa mise ; prix de sortie égal au prix
    d'entrée, c'est une égalité.
    """
    mise = _flottant(deal, "amount")
    pair = deal.get("asset")
    ouverture = _flottant(deal, "openTimestamp")
    if mise is None or not pair or ouverture is None or deal.get("id") is None:
        return None
    commande = deal.get("command", deal.get("action"))
    sens = "put" if commande in (1, "1", "put") else "call"
    fermeture = _flottant(deal, "closeTimestamp")
    entree = _flottant(deal, "openPrice")
    sortie = _flottant(deal, "closePrice")
    if not entree or entree <= 0 or fermeture is None or fermeture <= ouverture:
        return None
    net = _flottant(deal, "profit") or 0.0
    if entree is not None and sortie is not None and entree == sortie:
        resultat, profit = "draw", 0.0
    elif net > 0:
        resultat, profit = "win", net
    else:
        resultat, profit = "loose", -mise
    ouverture_ms = int(ouverture * 1000)
    return Execution(
        pair=str(pair), sens=sens, mise=mise, signal_ts_ms=ouverture_ms,
        prix_attendu=entree,
        payout_flux_pct=_flottant(deal, "percentProfit") or 0.0,
        expiration_sec=max(1, int(round(fermeture - ouverture))),
        clic_ts_ms=ouverture_ms, accepte_ts_ms=ouverture_ms, accepte=True,
        order_id=str(deal["id"]), prix_entree=entree, prix_sortie=sortie,
        payout_broker_pct=_flottant(deal, "percentProfit"),
        ouverture_ts_ms=ouverture_ms,
        expiration_ts_ms=int(fermeture * 1000),
        resultat=resultat, profit=profit,
        brut={"rapatrie_du_broker": deal})


def trouver_deal(deals: list[dict], pair: str, mise: float, instant_ms: int,
                 tolerance_sec: int = 180) -> Execution | None:
    """L'ordre du broker qui correspond à une réservation : même actif, même
    mise, ouvert à `tolerance_sec` près."""
    for deal in deals:
        ex = execution_depuis_deal(deal)
        if (ex is not None and ex.pair == pair
                and abs(ex.mise - mise) < 0.005
                and abs(ex.clic_ts_ms - instant_ms) <= tolerance_sec * 1000):
            return ex
    return None


def _texte(valeur) -> str | None:
    """Une valeur de bibliothèque rendue journalisable, ou `None`.

    Les globales de la bibliothèque contiennent aussi bien `None` qu'un dict,
    qu'une exception ou qu'une chaîne. Les stocker telles quelles ferait
    échouer la sérialisation JSON du journal — au moment précis où l'on essaie
    d'enregistrer un incident.
    """
    if valeur is None:
        return None
    try:
        texte = str(valeur)
    except Exception:                        # noqa: BLE001
        return "<non convertible>"
    texte = texte.strip()
    return texte[:500] or None


def _flottant(source: dict, *noms: str) -> float | None:
    """Le premier champ présent et convertible, sinon `None`.

    Plusieurs noms parce que cette API n'est pas documentée : mon
    interprétation est une hypothèse. Le champ `brut` du journal garde la
    charge utile entière, donc une lecture ratée ici se répare sans replacer
    un seul ordre.
    """
    for nom in noms:
        if nom in source and source[nom] is not None:
            try:
                return float(source[nom])
            except (TypeError, ValueError):
                continue
    return None
