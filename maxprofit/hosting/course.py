"""
La course du plan, dans un thread du service — et ses pannes CONTENUES.

--- ⚠ Pourquoi ce fichier est presque entièrement du confinement -----------

Un service séparé coûterait une instance payante. La course partage donc le
processus du collecteur, et c'est le seul vrai risque de ce montage : une
panne de la course ne doit JAMAIS arrêter la collecte. Quatorze jours de
série continue ne se rattrapent pas ; dix jours de course, si.

D'où trois règles, et elles vont toutes dans le même sens :

1. **Aucune exception ne remonte.** Le thread avale tout, sans exception —
   y compris `BotError`, y compris une erreur de programmation. Ailleurs dans
   ce projet, avaler une erreur de programmation est interdit ; ici, c'est
   l'inverse, parce que la remonter tuerait le processus qui collecte.

2. **La course s'arrête d'elle-même après trop d'échecs.** Réessayer sans fin
   une course cassée martèlerait le broker et fausserait la mesure
   d'exécution qu'on est en train de faire. `ECHECS_MAX` échecs consécutifs
   et elle rend les armes, définitivement, en le disant.

3. **Le thread est `daemon`.** Il ne peut pas retarder l'arrêt du service.

--- Ce que la course NE fait pas ------------------------------------------

Elle ne touche à aucune table de marché : sa lecture passe par un descripteur
en lecture seule, son écriture par les deux tables de la migration v5. Elle ne
peut donc pas abîmer ce que le collecteur enregistre, même en cas de bogue.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

#: Échecs consécutifs après lesquels la course renonce. Réessayer sans fin
#: martèlerait le broker et fausserait la mesure d'exécution en cours.
ECHECS_MAX = 5
#: Attente après un échec, doublée à chaque fois, plafonnée.
BACKOFF_SEC = 60
BACKOFF_MAX_SEC = 1800

#: Toutes les combien de secondes la course relit, au plus, ce que la base
#: dit de la configuration (`consigne_externe`).
VERIFICATION_CONSIGNE_SEC = 300.0

#: Ce qu'on peut demander à la course vivante. « arreter » laisse finir la
#: session en cours ; « arreter_maintenant » n'attend que l'issue d'un ordre
#: déjà parti (« Si je demande d'arrêter je dois bien pouvoir le faire en
#: confirmant », 28/12).
RELANCER, RELANCER_MAINTENANT, ARRETER, ARRETER_MAINTENANT = (
    "relancer", "relancer_maintenant", "arreter", "arreter_maintenant")
RELANCES = (RELANCER, RELANCER_MAINTENANT)
ARRETS = (ARRETER, ARRETER_MAINTENANT)
#: Celles qui abandonnent la session en cours : plus aucun ordre ne part.
IMMEDIATES = (RELANCER_MAINTENANT, ARRETER_MAINTENANT)

#: Ce que l'opérateur lit quand la base demande ce que /demarrer ou /arreter
#: n'a pas demandé.
MESSAGES_CONSIGNE_EXTERNE = {
    RELANCER: ("🔄 <b>La configuration enregistrée n'est pas celle que "
                 "joue la course</b> (arrivée en base après son démarrage, "
                 "par une fusion de bases par exemple) : la course repart "
                 "dessus dès qu'elle est au repos."),
    ARRETER: ("⏹ <b>La configuration enregistrée dit « arrêtée »</b> : la "
              "course s'arrête dès qu'elle est au repos ; /demarrer pour la "
              "reprendre."),
}


def _ou(erreur: BaseException) -> str:
    """Où l'erreur s'est produite : fichier, ligne, et le code fautif.

    ⚠ SANS ÇA, UNE ERREUR AVALÉE EST INDIAGNOSTICABLE. Ce superviseur attrape
    TOUT — c'est une règle assumée, parce que laisser remonter tuerait la
    collecte, qui vaut plus que la course. Mais `/etat` n'affichait que le type
    et le message, et « TypeError: unsupported operand type(s) for -: 'str' and
    'str' » ne dit ni où ni sur quoi. Il a fallu inspecter la base, les types
    rendus par le pilote et trois modules pour ne rien trouver, faute de savoir
    quelle ligne accusait.

    On ne garde que le CADRE LE PLUS PROFOND, et seulement le code du projet :
    une pile entière dans un message Telegram est illisible, et les cadres de
    bibliothèque désignent presque toujours l'appelant.
    """
    trace = erreur.__traceback__
    dernier = profond = None
    while trace is not None:
        profond = trace
        nom = trace.tb_frame.f_code.co_filename.replace("\\", "/")
        if "/maxprofit/" in nom:
            dernier = trace
        trace = trace.tb_next
    # À défaut d'un cadre du projet, le plus profond quel qu'il soit : une
    # erreur née dans une bibliothèque vaut mieux localisée là que nulle part.
    dernier = dernier or profond
    if dernier is None:
        return "origine inconnue"
    cadre = dernier.tb_frame
    chemin = cadre.f_code.co_filename.replace("\\", "/")
    # Le dépôt s'appelant `maxprofit` et le paquet aussi, préfixer sans
    # retirer donnerait « maxprofit/maxprofit/core/... ».
    reste = chemin.split("/maxprofit/")[-1] if "/maxprofit/" in chemin         else chemin.rsplit("/", 2)[-1]
    fichier = reste if reste.startswith("maxprofit/") else f"maxprofit/{reste}"
    ligne = ""
    try:
        import linecache
        ligne = linecache.getline(
            cadre.f_code.co_filename, dernier.tb_lineno).strip()
    except Exception:                        # noqa: BLE001
        pass
    return (f"{fichier}:{dernier.tb_lineno} dans "
            f"{cadre.f_code.co_name}()"
            + (f" — `{ligne[:120]}`" if ligne else ""))


class SuperviseurCourse:
    """Fait tourner la course du plan à côté de la collecte, sans l'exposer.

    `fabriquer(alerter)` rend un objet possédant `tour()` et `resume()`. Elle
    est passée plutôt qu'importée pour que ce module reste testable sans
    broker ni base.

    L'alerteur lui est transmis parce que c'est la COURSE qui sait quand une
    session se clôt ou qu'un réancrage se déclenche — le superviseur, lui, ne
    voit que des exceptions.
    """

    def __init__(self, fabriquer, *, alerter=None, pause_sec: float = 20.0,
                 debut_ts_sec: int | None = None,
                 reveil: threading.Event | None = None,
                 consigne_externe=None,
                 verification_sec: float = VERIFICATION_CONSIGNE_SEC):
        self._fabriquer = fabriquer
        self._alerter = alerter
        #: `consigne_externe(course)` rend « relancer », « arreter » ou
        #: `None` : ce que la BASE demande à la course vivante.
        #:
        #: Elle existe à cause de la fusion du 2026-10-18. Le service a
        #: démarré sur la nouvelle base pendant que la fusion la remplissait ;
        #: `reglages`, copiée en dernier, n'y était pas encore. La course est
        #: retombée sur l'environnement (`plan-demo-v2`, 250 $, jour 1) et
        #: n'a plus jamais relu sa configuration — elle ne le faisait qu'à sa
        #: construction. Relue ici au repos, la configuration arrivée après
        #: coup reprend la main sans redémarrage.
        self._consigne_externe = consigne_externe
        self.verification_sec = verification_sec
        self._prochaine_verification = 0.0
        #: Attente MAXIMALE entre deux passages sans ordre.
        self.pause_sec = pause_sec
        #: Levé quand des bougies closes arrivent en base. La course se
        #: réveille dessus : une pause fixe de vingt secondes faisait évaluer
        #: chaque bougie en moyenne dix secondes après sa clôture, jusqu'à
        #: vingt-deux, alors qu'elle est en base deux secondes après.
        self._reveil = reveil
        #: Instant avant lequel la course ATTEND, sans rien placer.
        #:
        #: Elle existe parce que la première version obligeait l'opérateur à
        #: venir basculer une variable le bon jour. Faire dépendre le départ
        #: d'un geste humain à une date précise, c'est le manquer — et une
        #: course lancée trop tôt passerait des ordres pendant que la collecte
        #: joue encore son critère de quatorze jours.
        self.debut_ts_sec = debut_ts_sec
        self._thread: threading.Thread | None = None
        self._arret = threading.Event()
        self.active = False
        self.demarrages = 0
        self.echecs_consecutifs = 0
        self.derniere_erreur: str | None = None
        self.abandonnee = False
        self._dernier_resume = "thread lancé, connexion au broker en cours"
        #: L'étape du démarrage en cours, et depuis quand (monotone).
        #:
        #: « connexion au broker en cours » couvrait tout, de l'ouverture de
        #: la base au rattrapage des ordres : impossible de dire ce qui
        #: traînait. La fabrique la nomme au fil de l'eau.
        self._etape: tuple[str, float] | None = None
        self._demarrage_ts: float | None = None
        #: La course elle-même, pour l'interroger PENDANT qu'elle travaille.
        #:
        #: Le résumé en cache ne se rafraîchissait qu'au retour de `tour()`,
        #: or `tour()` bloque un quart d'heure en attendant l'expiration d'une
        #: option. L'affichage restait donc figé pendant presque tout le temps
        #: où quelque chose se passait — des ordres partaient chez le broker et
        #: Telegram montrait encore « connexion en cours ».
        self._course = None
        #: Une des `RELANCES` ou un des `ARRETS`, demandé depuis Telegram et
        #: appliqué par le thread de la course AU REPOS : jamais au milieu
        #: d'une martingale ni pendant qu'un ordre vit. Les `IMMEDIATES`
        #: n'attendent que l'ordre.
        self._consigne: str | None = None
        #: L'entrée choisie sur Telegram depuis le démarrage du service, ou
        #: `None` : la course lit alors la configuration enregistrée.
        self._entree_englobante: bool | None = None
        #: Un nouveau plan attendait quand l'arrêt a été demandé : /demarrer
        #: le lancera, au lieu de reprendre celui qui s'arrête. Vrai jusqu'à
        #: ce qu'une course soit construite dessus.
        self._nouveau_plan_attend = False
        #: Tenu quand la consigne décide de la vie du thread : sans lui, un
        #: /demarrer reçu pendant que la course se ferme n'était lu par
        #: personne.
        self._verrou = threading.Lock()
        #: Levé par une consigne : ni l'attente d'une reprise après un échec
        #: (jusqu'à trente minutes) ni un départ programmé ne la retardent.
        self._appel = threading.Event()

    # --- cycle de vie -------------------------------------------------------

    def demarrer(self) -> None:
        if self._thread is not None:
            return
        self.active = True
        self._thread = threading.Thread(
            target=self._boucle, name="course-plan", daemon=True)
        self._thread.start()
        log.info("Course du plan : thread démarré.")

    def tourne(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def relancer(self, tout_de_suite: bool = False) -> str:
        """Reconstruit la course sur la configuration enregistrée.

        Démarre le thread s'il ne tourne pas ; sinon la relance attend que la
        course soit au repos, ou seulement l'ordre en vol si `tout_de_suite`.
        Rend ce qui va se passer, pour l'utilisateur.
        """
        with self._verrou:
            vivante = self.tourne()
            self._consigne = RELANCER_MAINTENANT if tout_de_suite else RELANCER
            # Un départ programmé ne vaut plus : c'est maintenant.
            self.debut_ts_sec = None
        if not vivante:
            self._thread = None
            self._arret.clear()
            self.abandonnee = False
            self.echecs_consecutifs = 0
            self.demarrer()
            return "La course démarre."
        self._reveiller()
        course = self._course
        if course is None or _au_repos(course) \
                or (tout_de_suite and not _ordre_en_vol(course)):
            return "La course repart avec ce réglage dans un instant."
        if tout_de_suite:
            return ("Un ordre est déjà parti : la course repartira avec ce "
                    "réglage dès que son résultat sera noté.")
        return ("Une session est en cours : la course repartira avec ce "
                "réglage dès qu'elle sera terminée. Pour ne pas l'attendre : "
                "/demarrer_maintenant")

    def suspendre(self, tout_de_suite: bool = False) -> str:
        """Arrête la course ; la collecte continue. Une session entamée se
        termine d'abord, sauf `tout_de_suite` : plus aucun ordre ne part.
        Rend ce qui va se passer, pour l'utilisateur."""
        course = self._course
        with self._verrou:
            if not self.tourne():
                self.active = False
                return "La course est déjà arrêtée."
            # Sans course vivante (démarrage, reprise après un échec), aucune
            # session n'avance : rien à laisser finir. Et une session déjà
            # abandonnée ne se rejoue pas.
            if course is not None and self._consigne in RELANCES:
                self._nouveau_plan_attend = True
            if tout_de_suite or course is None \
                    or self._consigne in IMMEDIATES:
                self._consigne = ARRETER_MAINTENANT
            else:
                self._consigne = ARRETER
            confirme = self._consigne == ARRETER_MAINTENANT
        self._reveiller()
        # Lu APRÈS la consigne : un ordre qui part au même moment est soit
        # retenu par elle (`ordre_permis`), soit vu ici.
        reste = _reste_a_faire(course, confirme)
        return reste or "Plus aucun ordre ne part."

    def continuer(self) -> bool:
        """Annule un arrêt demandé mais pas encore appliqué. Faux s'il n'y a
        rien à annuler."""
        with self._verrou:
            if self._consigne not in ARRETS or not self.tourne():
                return False
            self._consigne = None
            return True

    def regler_l_entree(self, englobante: bool) -> None:
        """L'entrée change au signal suivant, sans relancer la course. Gardée
        pour une course en construction, qui a peut-être déjà lu l'ancienne."""
        with self._verrou:
            self._entree_englobante = englobante
            if self._course is not None:
                self._course.entree_englobante = englobante

    def ordre_permis(self, session_entamee: bool) -> bool:
        """Un ordre peut-il partir ? Sous une consigne, seulement celui qui
        finit une session entamée ; si elle est immédiate, aucun.

        Lue par la course juste avant d'envoyer. Jusqu'au 28/12, elle ne
        l'était qu'entre deux passages : un ordre pouvait ouvrir une session
        après « la course s'arrête dans un instant »."""
        consigne = self._consigne
        return consigne is None or (session_entamee
                                    and consigne not in IMMEDIATES)

    def _reveiller(self) -> None:
        self._appel.set()
        if self._reveil is not None:
            self._reveil.set()

    def arreter(self) -> None:
        self._arret.set()
        self.active = False
        self._reveiller()

    def _attendre_le_prochain_passage(self) -> None:
        if self._reveil is None:
            self._arret.wait(self.pause_sec)
            return
        self._reveil.wait(self.pause_sec)
        # Effacé APRÈS le réveil : des bougies écrites pendant le passage
        # suivant relèveront le drapeau, et ne seront pas manquées.
        self._reveil.clear()

    # --- la boucle, et son confinement --------------------------------------

    def en_attente(self) -> bool:
        return (self.debut_ts_sec is not None
                and time.time() < self.debut_ts_sec)

    def _patienter_jusqu_au_depart(self) -> None:
        """Attend l'heure dite, par petits pas pour rester interruptible."""
        depart = self.debut_ts_sec
        if depart is None:
            return
        restant = depart - time.time()
        if restant <= 0:
            return
        log.info("Course du plan : départ programmé dans %.1f h.",
                 restant / 3600)
        while not self._arret.is_set() and self._consigne is None \
                and time.time() < depart:
            self._appel.wait(max(0.0, min(60.0, depart - time.time())))
            self._appel.clear()
        if not self._arret.is_set() and self._consigne is None:
            log.info("Course du plan : l'heure de départ est atteinte.")
            self._prevenir("🟢 Course du plan : démarrage programmé atteint.")

    def _boucle(self) -> None:
        self._patienter_jusqu_au_depart()
        attente = BACKOFF_SEC
        while not self._arret.is_set() and not self.abandonnee:
            self._appel.clear()
            if self._rendre_la_main():
                return
            try:
                self.demarrages += 1
                self._demarrage_ts = time.monotonic()
                self._etape = None
                # L'alerteur est transmis a la course : c'est elle qui sait
                # quand une session se clot ou qu'un reancrage se declenche.
                # La fabrique lit la configuration du moment : une relance
                # demandée avant ce point est donc déjà servie.
                with self._verrou:
                    if self._consigne in RELANCES:
                        self._consigne = None
                    self._nouveau_plan_attend = False
                course = self._fabriquer(self._alerter)
                course.ordre_permis = self.ordre_permis
                with self._verrou:
                    if self._entree_englobante is not None:
                        course.entree_englobante = self._entree_englobante
                    self._course = course
                self._prochaine_verification = (time.monotonic()
                                                + self.verification_sec)
                self._etape = None
                self.echecs_consecutifs = 0
                attente = BACKOFF_SEC
                while not self._arret.is_set():
                    joue = course.tour()
                    # Le résumé est rafraîchi à CHAQUE passage, pas seulement
                    # quand un ordre part. Ne le mettre à jour qu'après un
                    # trade laissait `/etat` afficher « pas encore démarrée »
                    # pendant des heures sur une course parfaitement vivante
                    # qui attendait simplement un signal.
                    self._dernier_resume = course.resume()
                    self._lire_la_consigne_externe(course)
                    if self._consigne_applicable(course):
                        break
                    if not joue:
                        self._attendre_le_prochain_passage()
                else:
                    return
                en_pause = _session_en_pause(course)
                self._liberer_le_courtier()
                if self._rendre_la_main(en_pause):
                    return
                # Relancée, ou son arrêt annulé pendant qu'elle se fermait.
                log.info("Course du plan : relance sur la configuration "
                         "enregistrée.")
                self._prevenir(f"🔄 <b>Course relancée</b> {_heure()} sur le "
                               + ("nouveau réglage."
                                  if self._consigne in RELANCES
                                  else "même plan."))
                continue
            except BaseException as erreur:      # noqa: BLE001
                # TOUT est avalé, y compris ce qui serait fatal ailleurs.
                # Laisser remonter tuerait le processus qui collecte, et la
                # collecte vaut plus que la course.
                self._liberer_le_courtier()
                self.echecs_consecutifs += 1
                self.derniere_erreur = (
                    f"{type(erreur).__name__}: {erreur} — {_ou(erreur)}")
                log.exception("Course du plan en échec (%d/%d)",
                              self.echecs_consecutifs, ECHECS_MAX)
                self._prevenir(
                    f"Course du plan en échec "
                    f"({self.echecs_consecutifs}/{ECHECS_MAX}) : "
                    f"{self.derniere_erreur}")
                if self.echecs_consecutifs >= ECHECS_MAX:
                    with self._verrou:
                        # Un /demarrer reçu dès maintenant ouvre un autre
                        # thread, au lieu de parler à celui qui s'éteint.
                        self.abandonnee = True
                        self.active = False
                        self._thread = None
                    log.error(
                        "Course du plan ABANDONNÉE après %d échecs. La "
                        "collecte continue.", ECHECS_MAX)
                    self._prevenir(
                        f"Course du plan ABANDONNÉE {_heure()}. La collecte "
                        f"continue normalement. /demarrer reprend le même "
                        f"plan.")
                    return
                self._appel.wait(attente)
                attente = min(attente * 2, BACKOFF_MAX_SEC)

    def _consigne_applicable(self, course) -> bool:
        """La consigne peut-elle s'appliquer maintenant ? Une immédiate
        n'attend que l'ordre en vol ; les autres, la fin de la session."""
        consigne = self._consigne
        if consigne is None:
            return False
        if consigne in IMMEDIATES:
            return not _ordre_en_vol(course)
        return _au_repos(course)

    def _rendre_la_main(self, en_pause: str = "") -> bool:
        """Vrai si un arrêt est demandé : le thread se termine. Décidé sous
        le verrou, avec ce qu'un /demarrer aurait changé entre-temps.
        `en_pause` : la session que la reprise retrouvera, en clair."""
        with self._verrou:
            if self._consigne not in ARRETS:
                return False
            self._consigne = None
            self.active = False
            self._thread = None
            self._dernier_resume = "course arrêtée depuis Telegram"
        log.info("Course du plan : arrêtée à la demande.")
        self._prevenir(
            f"⏹ <b>Course arrêtée</b> {_heure()}. La collecte continue. "
            + ("/demarrer lance le nouveau plan."
               if self._nouveau_plan_attend else
               f"/demarrer reprend le même plan{en_pause}.\n🆕 Nouveau plan, "
               f"au jour 1 : /demarrer_nouveau sur le même capital, /capital "
               f"sur un autre montant"))
        return True

    def _lire_la_consigne_externe(self, course) -> None:
        """Relit, au plus toutes les `verification_sec`, ce que la base
        demande. Une base illisible ne change rien : on réessaiera."""
        if self._consigne_externe is None or self._consigne is not None \
                or time.monotonic() < self._prochaine_verification:
            return
        self._prochaine_verification = time.monotonic() + self.verification_sec
        try:
            consigne = self._consigne_externe(course)
        except Exception:                        # noqa: BLE001
            log.warning("Configuration en base illisible : la course garde "
                        "son réglage.", exc_info=True)
            return
        if consigne not in MESSAGES_CONSIGNE_EXTERNE:
            return
        with self._verrou:
            if self._consigne is not None:
                # Reçue de Telegram pendant la lecture : elle l'emporte.
                return
            self._consigne = consigne
        log.info("Course du plan : la base demande « %s ».", consigne)
        self._prevenir(MESSAGES_CONSIGNE_EXTERNE[consigne])

    def origine(self) -> str | None:
        """La campagne que joue la course vivante, et d'où vient son
        réglage — la ligne qui aurait rendu la fusion du 18/10 évidente."""
        course = self._course
        campagne = getattr(getattr(course, "journal", None), "campagne", None)
        if not campagne:
            return None
        origine = getattr(course, "origine", None)
        return f"{campagne} ({origine})" if origine else campagne

    def noter_etape(self, etape: str) -> None:
        """Rappelée par la fabrique à chaque étape du démarrage."""
        self._etape = (etape, time.monotonic())

    def _resume_du_demarrage(self) -> str:
        if self._etape is None:
            return self._dernier_resume
        etape, depuis = self._etape
        maintenant = time.monotonic()
        total = maintenant - (self._demarrage_ts or depuis)
        return (f"démarrage — {etape} depuis {maintenant - depuis:.0f} s "
                f"(démarrage lancé il y a {total:.0f} s)")

    def _liberer_le_courtier(self) -> None:
        """Rend la connexion d'une course qu'on abandonne.

        ⚠ SANS CELA, CHAQUE ÉCHEC OUVRAIT UNE SESSION DE PLUS CHEZ LE BROKER.
        La course jetée gardait son client, que la bibliothèque reconnecte à
        vie, et la suivante en ouvrait un autre sur le même jeton : cinq échecs
        (le TypeError de 11 h 29), cinq sessions simultanées depuis la même IP.
        """
        course, self._course = self._course, None
        courtier = getattr(course, "courtier", None)
        if courtier is None:
            return
        try:
            courtier.fermer()
        except Exception:                        # noqa: BLE001
            log.debug("Fermeture du courtier en échec", exc_info=True)

    def _prevenir(self, message: str) -> None:
        """Alerter ne doit pas pouvoir faire tomber le confinement."""
        if self._alerter is None:
            return
        try:
            self._alerter(message)
        except Exception:                        # noqa: BLE001
            log.debug("Alerte de course non envoyée", exc_info=True)

    # --- ce que /etat affiche -----------------------------------------------

    def resume(self) -> str:
        if self.abandonnee:
            return (f"🔴 course ABANDONNÉE après {ECHECS_MAX} échecs — "
                    f"{self.derniere_erreur}")
        if not self.active:
            return ("⏸ course arrêtée — /configuration pour la régler, "
                    "/demarrer pour la reprendre")
        if self.en_attente():
            restant = self.debut_ts_sec - time.time()
            return (f"⏳ course armée — départ dans "
                    f"{restant / 3600:.1f} h, aucun ordre d'ici là")
        if self.echecs_consecutifs:
            return (f"🟠 course en reprise ({self.echecs_consecutifs}/"
                    f"{ECHECS_MAX}) — {self.derniere_erreur}")
        # On interroge la course VIVANTE plutôt que le dernier résumé mis en
        # cache : `resume()` ne fait que lire des champs, et c'est le seul
        # moyen de voir ce qui se passe pendant qu'un ordre est en cours.
        if self._course is not None:
            try:
                consigne = self._consigne
                return (("⏹ <b>arrêt demandé</b> — " if consigne in ARRETS
                         else "🔄 <b>nouveau réglage en attente</b> — "
                         if consigne in RELANCES else "🟢 ")
                        + self._course.resume())
            except Exception:                    # noqa: BLE001
                log.debug("Résumé de course illisible", exc_info=True)
        return f"🟢 {self._resume_du_demarrage()}"


def _heure() -> str:
    """Dans chaque annonce que l'utilisateur peut provoquer deux fois : le bot
    tait une demi-heure un message identique, et un second arrêt n'était
    jamais confirmé."""
    return f"à {time.strftime('%H:%M:%S', time.gmtime())} UTC"


def _au_repos(course) -> bool:
    """Une course qui ne sait pas le dire est réputée au repos."""
    try:
        return bool(getattr(course, "au_repos", lambda: True)())
    except Exception:                            # noqa: BLE001
        return False


def _ordre_en_vol(course) -> bool:
    """Une course qui ne sait pas le dire n'a pas d'ordre en vol."""
    try:
        return bool(getattr(course, "ordre_en_vol", lambda: False)())
    except Exception:                            # noqa: BLE001
        return True


def _reste_a_faire(course, confirme: bool) -> str:
    """Ce qui sépare la course de son arrêt, en clair ; vide si rien."""
    try:
        dire = getattr(course, "avant_l_arret", None)
        if dire is not None:
            return dire(confirme)
    except Exception:                            # noqa: BLE001
        log.debug("Reste à faire illisible", exc_info=True)
    if course is None or confirme or _au_repos(course):
        return ""
    return ("Une session est en cours : la course s'arrêtera dès qu'elle "
            "sera terminée. Pour arrêter tout de suite : /arreter_confirmer")


def _session_en_pause(course) -> str:
    """« , session au pas 2/2 » si l'arrêt en a laissé une en route."""
    try:
        dire = getattr(course, "session_en_pause", None)
        return dire() if dire is not None else ""
    except Exception:                            # noqa: BLE001
        return ""


def course_activee() -> bool:
    """`PLAN_DEMO=1` et rien d'autre.

    Le défaut est INACTIF, et c'est voulu : le code est déployé avant d'être
    utilisé, pour que son démarrage et ses imports soient éprouvés en
    production sans qu'un seul ordre ne parte. Un défaut actif ferait trader
    le jour où quelqu'un déploie sans y penser.
    """
    import os
    return os.environ.get("PLAN_DEMO", "0").strip() == "1"


def date_de_depart() -> int | None:
    """`PLAN_DEBUT` -> instant epoch, ou `None` pour « tout de suite ».

    Accepte `2026-09-22`, `2026-09-22T14:00`, ou un epoch en secondes. Une
    valeur illisible LÈVE plutôt que d'être ignorée : une date mal tapée
    silencieusement ignorée ferait partir la course le jour même, c'est-à-dire
    exactement ce qu'on cherchait à éviter en la réglant.
    """
    import os
    from datetime import datetime, timezone

    brut = os.environ.get("PLAN_DEBUT", "").strip()
    if not brut:
        return None
    if brut.isdigit():
        return int(brut)
    try:
        quand = datetime.fromisoformat(brut)
    except ValueError as erreur:
        raise ValueError(
            f"PLAN_DEBUT={brut!r} illisible. Attendu : 2026-09-22, "
            f"2026-09-22T14:00, ou un epoch en secondes. Ignorer cette "
            f"valeur ferait partir la course aujourd'hui."
        ) from erreur
    if quand.tzinfo is None:
        quand = quand.replace(tzinfo=timezone.utc)
    return int(quand.timestamp())
