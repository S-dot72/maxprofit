"""
Régler et lancer la course depuis Telegram.

    /configuration           le réglage enregistré et sa projection
    /mode plan|trading       plan (capital, risque N/M, sessions) ou trading seul
    /compte demo|reel        l'interrupteur démo / réel
    /capital 250             le capital de départ
    /risque 1/7              N trades gagnants sur M trades
    /sessions 6              sessions par jour (plan)
    /entree_englobante       tous les ordres attendent une englobante M1 ;
                             /entree_normale revient. Effet immédiat, sans
                             nouveau plan
    /demarrer                lance la course sur ce réglage ; reprend le plan
                             arrêté si rien n'a été changé depuis
    /demarrer_nouveau        ouvre un nouveau plan, au jour 1, sur le même
                             capital que l'ancien
    /demarrer_maintenant     l'ouvre sans attendre la fin de la session en
                             cours, qui est abandonnée
    /demarrer_reprendre      garde l'ancien plan et oublie les changements
    /arreter                 arrête la course quand la session en cours est
                             finie ; la collecte continue
    /arreter_confirmer       arrête tout de suite : plus aucun ordre ne part
    /recaler                 aligne le solde du plan sur celui du broker,
                             sans changer de campagne ni de jour du plan

Chaque modification est enregistrée et la projection réaffichée ; rien ne
change dans la course avant `/demarrer`. Une relance attend que la course
soit au repos : jamais au milieu d'une martingale.

--- Qui gouverne la course ---------------------------------------------------

Tant que personne n'a lancé de configuration, la course suit les variables
d'environnement (`PLAN_DEMO`, `PLAN_CAMPAGNE`…), comme avant. Dès le premier
`/demarrer` — ou `/arreter` —, c'est la configuration enregistrée qui décide,
redémarrages compris.
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace

from maxprofit.core.errors import BotError
from maxprofit.live import configuration as config_mod
from maxprofit.live.configuration import Configuration

log = logging.getLogger(__name__)

REGLAGES = ("mode", "compte", "capital", "risque", "sessions", "pas",
            "filtres")
COMMANDES = ("configuration", "configurer", *REGLAGES, "entree", "demarrer",
             "arreter", "recaler")
#: Commandes qui ne modifient rien : ouvertes à tout opérateur approuvé.
LECTURE = ("configuration", "configurer")

GUIDE = (
    "⚙️ <b>Configurer le bot</b>\n"
    "1. /mode plan ou /mode trading (trading seul : le bot fait tout)\n"
    "2. /compte demo ou /compte reel\n"
    "3. /capital 250\n"
    "4. En plan : /risque N/M (N trades gagnants sur M trades, 1/7 par "
    "défaut), /sessions 6 (sessions par jour) et /pas 3 (pas de "
    "martingale par session)\n"
    "5. /filtres qualite (bougie d'entrée excessive et heure déjà dans le "
    "sens du trade écartées) ou /filtres aucun\n"
    "6. /entree_englobante (gagne plus souvent, deux fois moins d'ordres) ou "
    "/entree_normale\n"
    "Chaque changement réaffiche la projection. Quand elle vous convient : "
    "/demarrer.\n\n")


def signature(cfg: Configuration) -> str:
    """Ce qui fait le réglage, sans ce que le lancement y ajoute."""
    return (f"{cfg.mode}|{cfg.compte}|{cfg.capital:.2f}|{cfg.gagnants}/"
            f"{cfg.trades}|{cfg.sessions_par_jour}|{cfg.pas_max}|"
            f"{cfg.filtres}")


def reglage_lance(cfg: Configuration) -> Configuration:
    """Le réglage que joue le plan LANCÉ, sans les changements enregistrés
    depuis : ils attendent /demarrer.

    ⚠ C'est lui qui construit la course. Construite sur le réglage enregistré,
    un simple redémarrage du service appliquait un /capital en attente à
    l'ancien plan : son solde vaut capital + profits, il sautait d'autant.
    """
    if not cfg.lancee_ts:
        return cfg
    lance = replace(cfg, capital=cfg.capital_lance or cfg.capital,
                    capital_demande=False)
    if not cfg.signature_lancee:            # lancé avant le 14/12
        return lance
    mode, compte, _, risque, sessions, pas, filtres = \
        cfg.signature_lancee.split("|")
    gagnants, trades = risque.split("/")
    return replace(lance, mode=mode, compte=compte, gagnants=int(gagnants),
                   trades=int(trades), sessions_par_jour=int(sessions),
                   pas_max=int(pas), filtres=filtres)


class Pilote:
    """Le métier des commandes de configuration, hors de Telegram.

    `ouvrir()` rend une connexion en écriture, fermée après chaque commande :
    les commandes arrivent sur des fils différents. `superviseur()` rend le
    `SuperviseurCourse` du service, ou `None`.
    """

    def __init__(self, ouvrir, superviseur, campagne_env: str):
        self._ouvrir = ouvrir
        self._superviseur = superviseur
        self.campagne_env = campagne_env

    # --- accès à la base ------------------------------------------------------

    def charger(self) -> Configuration | None:
        conn = self._ouvrir()
        try:
            return config_mod.charger(conn)
        finally:
            _fermer(conn)

    def _sauver(self, cfg: Configuration) -> None:
        conn = self._ouvrir()
        try:
            config_mod.sauver(conn, cfg)
        finally:
            _fermer(conn)

    # --- la commande ----------------------------------------------------------

    def __call__(self, commande: str, argument: str = "") -> str:
        try:
            if commande in ("configuration", "configurer"):
                cfg = self.charger() or Configuration()
                return ((GUIDE if commande == "configurer" else "")
                        + self._apercu(cfg))
            if commande in REGLAGES:
                return self._modifier(commande, argument)
            if commande == "entree":
                return self._entree(argument)
            if commande == "demarrer":
                return self._demarrer(argument.strip().lower())
            if commande == "arreter":
                return self._arreter(argument.strip().lower())
            if commande == "recaler":
                return self._recaler()
        except BotError as erreur:
            return f"⛔ {erreur}"
        return f"Commande inconnue : /{commande}"

    def _modifier(self, reglage: str, argument: str) -> str:
        cfg = self.charger() or Configuration()
        if not argument.strip():
            return (f"✏️ Envoyez maintenant {_VALEURS[reglage]}.\n\n"
                    + self._apercu(cfg))
        nouvelle = cfg.modifiee(reglage, argument)
        self._sauver(nouvelle)
        return "✅ Enregistré.\n\n" + self._apercu(nouvelle)

    def _entree(self, argument: str) -> str:
        """Par quoi la course entre : appliqué tout de suite, dans le même
        plan."""
        cfg = self.charger() or Configuration()
        if not argument.strip():
            return cfg.ligne_entree()
        cfg = cfg.modifiee("entree", argument)
        self._sauver(cfg)
        englobante = cfg.entree == "englobante"
        sup = self._superviseur()
        if sup is not None:
            sup.regler_l_entree(englobante)
        quand = (" C'est actif, dans le même plan."
                 if sup is not None and sup.tourne() else "")
        if englobante:
            return (f"🕯 <b>Entrée sur englobante</b> : plus aucun ordre ne "
                    f"part sans une englobante M1 dans les 3 bougies après le "
                    f"signal.{quand}\n"
                    f"• Au rejeu de 85 jours : 59 % de gagnés sur 472 "
                    f"signaux, contre 55 % à l'entrée normale. Rien n'est "
                    f"garanti : /bilan compare les deux sur vos ordres.\n"
                    f"• Attendez-vous à 2 ou 3 ordres par jour, et à des "
                    f"demi-journées sans rien.\n"
                    f"Pour revenir : /entree_normale")
        return (f"✅ <b>Entrée normale</b> : dès le signal, et sur une "
                f"englobante M1 après 2 pertes d'affilée.{quand}\n"
                f"Pour n'entrer que sur une englobante M1 : "
                f"/entree_englobante")

    def _apercu(self, cfg: Configuration) -> str:
        """Le résumé, recalculé sur le solde atteint si un nouveau plan en
        partirait, et ce que fera /demarrer."""
        capital = self._capital_de_relance(cfg)
        texte = replace(cfg, capital=capital).resume()
        if capital != cfg.capital:
            texte += f"\n\n(calculé sur le solde atteint, {capital:.2f} $)"
        return texte + self._ce_que_fera_demarrer(cfg, capital)

    def _ce_que_fera_demarrer(self, cfg: Configuration,
                              capital: float) -> str:
        """Reprendre l'ancien plan, ou en ouvrir un autre ? Rien ne le disait :
        « j'ai fait arrêter mais je ne peux pas configurer un nouveau plan »
        (28/12)."""
        inchange = self._inchange(cfg)
        if not cfg.lancee_ts:
            return ""
        meme = ("" if capital == cfg.capital else
                f"\n🆕 Sur le même capital que l'ancien, {cfg.capital:.2f} $ : "
                f"/demarrer_nouveau")
        if inchange and cfg.lancee:
            return ("" if not self._attend_l_ancien(cfg) else
                    "\n\n⏳ L'ancien plan finit sa session avant de laisser la "
                    "place à celui-ci. Pour ne pas l'attendre : "
                    "/demarrer_maintenant")
        if cfg.lancee:
            return (f"\n\nℹ️ La course en cours garde l'ancien réglage : "
                    f"/demarrer pour appliquer celui-ci, dans un nouveau plan "
                    f"au jour 1, sur {capital:.2f} $.{meme}")
        etat = self._etat_du_plan(cfg.campagne)
        ancien = "" if etat is None else f" (jour {etat[0]}, {etat[1]:.2f} $)"
        if inchange:
            return (f"\n\n▶️ /demarrer reprend le plan arrêté{ancien}.\n"
                    + _nouveau_plan(cfg))
        return (f"\n\n🆕 /demarrer ouvre un <b>nouveau plan</b>, au jour 1, sur "
                f"{capital:.2f} $.{meme}\n▶️ Pour garder l'ancien{ancien} : "
                f"/demarrer_reprendre")

    @staticmethod
    def _inchange(cfg: Configuration) -> bool:
        """Rien n'a été changé depuis le lancement. Comparé au réglage LANCÉ,
        pas à l'enregistré, que /capital ou /risque modifient aussitôt."""
        return bool(cfg.lancee_ts and cfg.campagne and not cfg.capital_demande
                    and signature(cfg) == signature(reglage_lance(cfg)))

    def _capital_de_relance(self, cfg: Configuration) -> float:
        """Le capital d'un nouveau plan : celui que l'utilisateur a demandé
        depuis le lancement, sinon le solde atteint. Course arrêtée, il se lit
        dans la base : jusqu'au 28/12, une relance après /arreter repartait
        du capital de départ et oubliait les gains."""
        if not cfg.lancee_ts or cfg.capital_demande \
                or abs(cfg.capital - cfg.capital_lance) > 1e-9:
            return cfg.capital
        sup = self._superviseur()
        etat = getattr(getattr(sup, "_course", None), "etat", None)
        solde = getattr(etat, "solde", None)
        if not solde or self._campagne_jouee(sup) != cfg.campagne:
            enregistre = self._etat_du_plan(cfg.campagne)
            solde = None if enregistre is None else enregistre[1]
        return round(float(solde), 2) if solde else cfg.capital

    def _attend_l_ancien(self, cfg: Configuration) -> bool:
        """Le plan enregistré attend la fin d'une session de l'ancien, que la
        course joue encore."""
        sup = self._superviseur()
        return (sup is not None and sup.tourne()
                and self._campagne_jouee(sup) not in (None, cfg.campagne))

    @staticmethod
    def _campagne_jouee(sup) -> str | None:
        """La campagne de la course en mémoire, ou `None` sans course."""
        course = getattr(sup, "_course", None)
        return getattr(getattr(course, "journal", None), "campagne", None)

    def _etat_du_plan(self, campagne: str) -> tuple[int, float] | None:
        """(jour, solde) du plan enregistré dans cette base, ou `None`."""
        conn = self._ouvrir()
        try:
            ligne = conn.execute(
                "SELECT jour, solde FROM plan_etat WHERE campagne = ?",
                (campagne,)).fetchone()
        finally:
            _fermer(conn)
        return None if ligne is None else (int(ligne[0]), float(ligne[1]))

    def _reprendre(self, cfg: Configuration, sup, maintenant: bool) -> str:
        """Continue la campagne enregistrée : même jour, même solde, même
        session. Après un arrêt, ou retenue par le garde-fou du plan périmé."""
        cfg = replace(cfg, lancee=True)
        self._sauver(cfg)
        if self._attend_l_ancien(cfg):
            # Annuler l'arrêt continuerait l'ancien.
            return f"▶️ {sup.relancer(maintenant)}\n\n" + cfg.resume()
        if sup.continuer():
            return ("▶️ <b>Arrêt annulé</b> : la course continue le même "
                    "plan.")
        if sup.tourne():
            return "▶️ Déjà lancé avec ce réglage.\n\n" + self._apercu(cfg)
        etat = self._etat_du_plan(cfg.campagne)
        if etat is None:
            # Lancé, mais arrêté avant d'avoir joué.
            return (f"▶️ <b>Départ</b> du plan {cfg.campagne} : jour 1, "
                    f"{cfg.capital:.2f} $. {sup.relancer()}")
        return (f"▶️ <b>Reprise</b> du plan {cfg.campagne} : jour {etat[0]}, "
                f"solde {etat[1]:.2f} $. {sup.relancer()}\n"
                f"{cfg.ligne_entree()}\n" + _nouveau_plan(cfg))

    def _demarrer(self, argument: str) -> str:
        enregistree = self.charger() or Configuration()
        sup = self._superviseur()
        if sup is None:
            return "⛔ La course n'est pas disponible sur ce service."
        mots = argument.split()
        maintenant = "maintenant" in mots
        inchange = self._inchange(enregistree)
        if "reprendre" in mots:
            if not enregistree.lancee_ts:
                return ("⛔ Aucune campagne lancée à reprendre : "
                        "/demarrer pour en lancer une.")
            return (self._reprendre(reglage_lance(enregistree), sup,
                                    maintenant)
                    + ("" if inchange else
                       "\nVos changements de réglage sont annulés."))
        if inchange and "nouveau" not in mots:
            # ⚠ Le même réglage CONTINUE le même plan. Après un arrêt ou un
            # abandon, /demarrer en ouvrait un autre au capital de départ :
            # le jour et les gains étaient perdus de vue.
            return self._reprendre(enregistree, sup, maintenant)
        # « Nouveau » repart du capital de l'ancien plan (« remets la
        # possibilité de créer un nouveau plan avec le même capital que
        # l'ancien », 28/12) ; un réglage changé, du solde atteint.
        cfg = enregistree if "nouveau" in mots else replace(
            enregistree, capital=self._capital_de_relance(enregistree))
        erreur = cfg.erreur()
        if erreur is not None:
            return f"⛔ <b>Lancement refusé</b> : {erreur}"
        if cfg.compte == "reel":
            return ("⛔ <b>Compte réel pas encore branché.</b> Le réglage est "
                    "enregistré, mais la course ne trade pour l'instant "
                    "qu'en démo : /compte demo pour lancer en démo.")
        if cfg.mode == "plan" and cfg.niveau_de_risque() == "élevé" \
                and "confirmer" not in mots:
            return (f"⚠️ <b>Risque élevé</b> — une session ratée coûte "
                    f"{cfg.perte_session_pct():.1f} % du capital, deux "
                    f"d'affilée {2 * cfg.perte_session_pct():.1f} %.\n"
                    f"Pour lancer quand même : /demarrer_"
                    f"{'nouveau_' if 'nouveau' in mots else ''}confirmer\n\n"
                    + cfg.resume())
        precedente = enregistree.campagne or self.campagne_env
        precedentes = list(dict.fromkeys(
            [*enregistree.campagnes_precedentes, precedente]))
        ts = int(time.time())
        cfg = replace(
            cfg, lancee=True, lancee_ts=ts, capital_lance=cfg.capital,
            capital_demande=False, signature_lancee=signature(cfg),
            campagne=(f"{cfg.mode}-"
                      f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime(ts))}"),
            campagnes_precedentes=precedentes)
        self._sauver(cfg)
        log.info("Configuration lancée : %s (campagne %s)", signature(cfg),
                 cfg.campagne)
        return (f"✅ <b>Lancé.</b> Nouveau plan, au jour 1, sur "
                f"{cfg.capital:.2f} $. {sup.relancer(maintenant)}\n\n"
                + cfg.resume())

    def _recaler(self) -> str:
        """Le solde du plan rejoint celui du broker : l'écart (des ordres
        passés hors de notre journal, par exemple ceux d'un autre bot sur le
        même compte) s'ajoute au capital de départ.

        ⚠ PAS DE NOUVELLE CAMPAGNE. Une relance remettrait le plan au jour 1
        avec un objectif atteignable, et la journée s'arrêterait après six
        sessions gagnées. Le capital corrigé est enregistré (un redémarrage
        le retrouve) et appliqué par le thread de la course au passage
        suivant, seul à toucher à son état. `capital_lance` suit, pour
        qu'une relance reparte toujours du solde atteint."""
        cfg = self.charger()
        if cfg is None or not cfg.lancee:
            return ("⛔ Aucune configuration lancée : le capital vient des "
                    "variables d'environnement, rien à recaler ici.")
        sup = self._superviseur()
        course = getattr(sup, "_course", None) if sup is not None else None
        if course is None or getattr(getattr(course, "journal", None),
                                     "campagne", None) != cfg.campagne:
            return ("⛔ La course n'est pas en route sur la campagne "
                    "enregistrée : rien à recaler.")
        etat = course.etat
        if etat.solde_broker is None:
            return ("⛔ Le solde du broker n'a pas encore été lu : réessayez "
                    "dans une minute.")
        if not course.au_repos():
            return ("⏳ Une session ou un ordre est en cours : réessayez quand "
                    "la course sera au repos.")
        ecart = round(etat.solde_broker - etat.solde, 2)
        if abs(ecart) < 0.01:
            return (f"✅ Aucun écart : plan {etat.solde:.2f} $, broker "
                    f"{etat.solde_broker:.2f} $.")
        nouveau = round(etat.plan.capital_initial + ecart, 2)
        # Le capital recalé est celui de la course qui tourne : le réglage
        # lancé le suit, sinon le /demarrer suivant croirait à un changement.
        # Un /capital en attente est celui du prochain plan : il reste.
        en_attente = cfg.capital_demande or cfg.capital != cfg.capital_lance
        self._sauver(replace(
            cfg, capital=cfg.capital if en_attente else nouveau,
            capital_lance=nouveau, signature_lancee=signature(
                replace(reglage_lance(cfg), capital=nouveau))))
        with course._verrou_demandes:
            course.demande_recalage = ecart
        return (f"🔁 <b>Recalage demandé</b> : {ecart:+.2f} $ sur le capital de "
                f"départ ({etat.plan.capital_initial:.2f} → {nouveau:.2f} $), "
                f"pour que le plan ({etat.solde:.2f} $) rejoigne le broker "
                f"({etat.solde_broker:.2f} $). Appliqué au prochain passage "
                f"de la course ; la confirmation suivra ici.")

    def _arreter(self, argument: str) -> str:
        """« Si je demande d'arrêter je dois bien pouvoir le faire en
        confirmant » (28/12) : /arreter laisse finir la session en cours,
        /arreter_confirmer ne laisse plus partir aucun ordre.

        ⚠ L'ARRÊT D'ABORD, L'ENREGISTREMENT ENSUITE. Dans l'ordre inverse, une
        base injoignable empêchait d'arrêter la course."""
        confirme = "confirmer" in argument.split()
        sup = self._superviseur()
        message = sup.suspendre(confirme) if sup is not None else ""
        try:
            # Sans configuration, la course suivait l'environnement : on
            # enregistre qu'elle est arrêtée, sinon le prochain redémarrage
            # la relancerait.
            cfg = self.charger() or Configuration()
            self._sauver(replace(cfg, lancee=False,
                                 campagne=cfg.campagne or self.campagne_env))
        except Exception:                        # noqa: BLE001
            log.exception("Arrêt non enregistré")
            message += ("\n⚠ L'arrêt n'a pas pu être enregistré en base : un "
                        "redémarrage du service relancerait la course. "
                        "Renvoyez /arreter dans quelques minutes.")
        return (f"⏹ <b>Arrêt {'confirmé' if confirme else 'demandé'}.</b> "
                f"{message}")


def _nouveau_plan(cfg: Configuration) -> str:
    return (f"🆕 Nouveau plan, au jour 1 : /demarrer_nouveau sur le même "
            f"capital ({cfg.capital:.2f} $), /capital sur un autre montant")


#: Ce que le bot attend après « /capital » seul, tel que l'envoie le menu de
#: Telegram : le message suivant est la valeur (`telegram.BotExploitation`).
_VALEURS = {
    "mode": "<b>plan</b> ou <b>trading</b>",
    "compte": "<b>demo</b> ou <b>reel</b>",
    "capital": "le montant en dollars, par exemple <b>250</b>",
    "risque": "N trades gagnants sur M trades, par exemple <b>1/7</b>",
    "sessions": "le nombre de sessions par jour, par exemple <b>6</b>",
    "pas": ("le nombre de pas de martingale par session, par exemple <b>3</b> "
            "(1 = sans martingale)"),
    "filtres": "<b>qualite</b> ou <b>aucun</b>",
}


#: Au-delà, l'état du plan trouvé dans la base n'est plus celui de la course
#: qu'on jouait : elle ne repart pas seule.
SEUIL_PLAN_PERIME_SEC = 6 * 3600


def plan_perime(conn, cfg: Configuration, maintenant: int | None = None,
                seuil_sec: int = SEUIL_PLAN_PERIME_SEC) -> str | None:
    """Pourquoi le plan enregistré dans CETTE base ne doit pas repartir seul,
    ou `None`.

    ⚠ L'incident du 20/12. La base active (gentle-night) a épuisé son quota
    Neon sans relève ; au redémarrage, la rotation a pris la base joignable la
    plus à jour, summer-meadow, qui portait le plan d'OCTOBRE. La course l'a
    relancé sans un mot : jour 1, ~54 $, au lieu du jour 6 à 186 $. En réel,
    on aurait tradé un plan périmé sur un capital faux. Un état du plan resté
    figé plus de six heures veut dire que la course jouait ailleurs, ou pas du
    tout : un humain vérifie avant le moindre ordre.
    """
    maintenant = int(time.time() if maintenant is None else maintenant)
    ligne = conn.execute(
        "SELECT jour, solde, maj_ts_sec FROM plan_etat WHERE campagne = ?",
        (cfg.campagne,)).fetchone()
    if ligne is None:
        if cfg.lancee_ts and maintenant - int(cfg.lancee_ts) > seuil_sec:
            return (f"la base ne contient AUCUN état du plan {cfg.campagne}, "
                    f"lancé le {_date(cfg.lancee_ts)}")
        return None
    jour, solde, maj = ligne
    if maintenant - int(maj) <= seuil_sec:
        return None
    return (f"le plan {cfg.campagne} de cette base (jour {jour}, solde "
            f"{float(solde):.2f} $) n'a pas bougé depuis le {_date(maj)}")


def _date(ts) -> str:
    return time.strftime("%d/%m %H:%M UTC", time.gmtime(int(ts)))


def gouverne(cfg: Configuration | None) -> bool:
    """La configuration décide-t-elle de la course ? Oui dès son premier
    lancement ou arrêt : avant, la course suit l'environnement."""
    return cfg is not None and bool(cfg.campagne)


def consigne_de_la_base(cfg: Configuration | None,
                        campagne_en_cours: str | None) -> str | None:
    """Ce que la configuration enregistrée demande à la course vivante.

    - aucune configuration : rien (la course suit l'environnement) ;
    - une configuration arrêtée : « arreter » ;
    - une configuration lancée sur une AUTRE campagne que celle jouée :
      « relancer ».

    Le cas visé est une configuration arrivée en base APRÈS la construction
    de la course — une fusion de bases qui copie `reglages` en dernier. Un
    réglage modifié par /capital ou /risque ne change pas la campagne : la
    course le garde jusqu'au /demarrer, comme promis.
    """
    if not gouverne(cfg):
        return None
    if not cfg.lancee:
        return "arreter"
    if campagne_en_cours and campagne_en_cours != cfg.campagne:
        return "relancer"
    return None


def alerte_sans_configuration(conn, campagne_env: str) -> str | None:
    """L'alerte à donner quand la course retombe sur l'environnement alors
    que la base a connu une autre campagne, plus récente.

    C'est la signature d'une configuration perdue — une fusion de bases qui
    n'a pas (encore) versé `reglages`. Sans elle, la course repart en
    silence sur `plan-demo-v2`, 250 $, jour 1, et seul un œil attentif voit
    que le solde affiché n'est pas celui de la campagne en cours.
    """
    ligne = conn.execute(
        "SELECT campagne, maj_ts_sec, jour, solde FROM plan_etat "
        "ORDER BY maj_ts_sec DESC LIMIT 1").fetchone()
    if ligne is None or ligne[0] == campagne_env:
        return None
    campagne, maj, jour, solde = ligne
    quand = time.strftime("%d/%m %H:%M UTC", time.gmtime(int(maj)))
    return (f"⚠️ <b>Aucune configuration enregistrée en base</b> : la course "
            f"suit l'environnement (campagne {campagne_env}). La base "
            f"contient pourtant la campagne <b>{campagne}</b> (jour {jour}, "
            f"solde {float(solde):.2f} $, mise à jour le {quand}). Si une "
            f"fusion de bases est en cours, la course passera d'elle-même sur "
            f"la configuration dès qu'elle arrivera ; sinon, versez-la : "
            f"outils/fusionner_bases.py --tables reglages,plan_etat. "
            f"Ne lancez pas /demarrer : il ouvrirait une NOUVELLE campagne.")


def _fermer(conn) -> None:
    try:
        conn.close()
    except Exception:                            # noqa: BLE001
        pass
