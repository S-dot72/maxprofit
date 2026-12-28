"""
Le plan, joué en DÉMO sur les signaux de l'hypothèse pré-inscrite.

--- ⚠ Ce que cette course peut établir, et ce qu'elle ne peut pas ---------

Elle **ne peut pas** établir que l'hypothèse gagne. Il faudrait 2 071 signaux
pour trancher 57,9 % à 3 sigma ; dix jours en produiront ~180. Une course
bénéficiaire ne prouverait rien, et une course perdante non plus.

Elle **peut** établir que la chaîne tient : signal -> dimensionnement ->
ordre -> dénouement -> solde, avec les gardes qui se déclenchent quand il
faut. C'est la phase 18 du protocole, et c'est la seule chose qui manque
entre un backtest et de l'argent réel.

--- Un diagnostic qui arrive AVANT la fin ---------------------------------

La fréquence des sessions perdues est elle-même informative, et elle parle
bien plus vite que le solde :

    précision 57,9 %  ->  session perdue 7,5 %   ->  deux d'affilée ~10 jours
    précision 50,0 %  ->  session perdue 12,5 %  ->  deux d'affilée ~3,5 jours

Si le réancrage se déclenche dans les trois premiers jours, l'hypothèse est
probablement du bruit — et on le saura sans attendre la dixième journée.

--- Les règles, telles qu'elles ont été fixées ----------------------------

    capital 250 $, risque 1/7, échéance 15 min
    trois pas maximum : si le troisième est perdu, la session s'arrête
    deux sessions perdues d'affilée -> on se réancre sur le jour du plan
    le plus proche du solde réel, on ne court pas après le plan

--- ⚠ D'où viennent les bougies, et pourquoi ça a changé -----------------

Elles venaient de NOTRE base. C'était le bon choix tant que la course se
limitait aux quatre paires épinglées — une seule source, celle-là même que
le backtest relit.

Mais les quatre épinglées sont une décision de COLLECTE, pas de trading.
S'y limiter réduisait le champ à une poignée d'actifs, et à la moitié du
temps UNE SEULE des quatre paie le maximum. La plateforme en cote près de
deux cents.

La course demande donc son historique AU BROKER, seule source qui couvre les
actifs qu'on ne collecte pas. Le prix à payer est réel et il faut le dire :
le direct et le backtest ne lisent plus la même source. Elles devraient
coïncider — même flux, même agrégation à la minute — mais ce n'est pas
garanti. `bougies_collectees()` reste là pour le contrôle : sur les quatre
paires épinglées, on peut comparer ce que le broker rend à ce qu'on a
enregistré, et c'est à faire avant d'accorder du crédit à un résultat obtenu
en direct.
"""

from __future__ import annotations

import html
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

from maxprofit.apprentissage.contacts import (
    AncienNiveau, ancien_niveau, contacts, niveau_a_atteindre)
from maxprofit.apprentissage.contexte import (
    FENETRE, cassure_m1, lecture_du_marche, marche_coince)
from maxprofit.apprentissage.contexte import contexte as contexte_du_signal
from maxprofit.apprentissage.lecons import Apprentissage, autopsie
from maxprofit.apprentissage.suspects import CONTACT_VISIBLE_MIN
from maxprofit.live.mode_strict import (
    SignalEcarte, compte_des_ecartes, duree, texte_de_l_analyse)
from maxprofit.live.mode_strict import relire as relire_les_ecartes
from maxprofit.live.series import contextes_relus
from maxprofit.core.errors import BotError
from maxprofit.core.market_view import SequenceMarketView
from maxprofit.core.payout import PLAFOND_PCT, au_plafond
from maxprofit.core.types import Candle, Direction
from maxprofit.execution.courtier import (
    CourtierDemo, execution_depuis_deal, trouver_deal)
from maxprofit.execution.journal import JournalExecution
from maxprofit.live.configuration import MISE_MINIMALE
from maxprofit.plan import (
    Arret,
    Echelle,
    EtatSession,
    Journee,
    PlanCapital,
    Session,
)
from maxprofit.store.db import valider
from maxprofit.store.market import MarketReader
from maxprofit.strategies.zone_h1 import ZoneH1

log = logging.getLogger(__name__)

#: Le signal est daté à la clôture de la bougie. Au-delà de ce retard, on ne
#: le prend plus : la décision reposait sur un prix qui n'est plus le prix.
#: Le débit MESURÉ sur les quatre paires épinglées, en sessions par jour.
#: Affiché à côté du quota pour que l'écart se lise comme ce qu'il est — une
#: limite du marché — et non comme un retard de la course.
#:
#: 276 signaux éligibles sur 12,3 jours calendaires = 22,4 par jour ; une
#: session consomme 1,68 pas en moyenne (1 + q + q² à q = 46,4 %) ; donc
#: 13,4 sessions par jour.
#:
#: ⚠ Valait 16,1, et c'était surestimé : le calcul divisait par les jours
#: OBSERVÉS (10,2, les trous de collecte retirés) au lieu des jours
#: CALENDAIRES (12,3). Un trou de collecte ne produit pas de signaux, mais il
#: ne suspend pas le calendrier pour autant.
#:
#: ⚠⚠ ET LA MOYENNE N'EST PAS LA BONNE GRANDEUR. Écart-type 6,5 sur 11 jours
#: complets : pire jour 2,4 sessions, meilleur 23,8. Le quota de 16 n'est
#: atteignable que 27 % des jours. Sur DOUZE heures — la question qui se pose
#: en pratique — la moyenne tombe à 6,7 sessions et 16 n'est atteint que
#: 4,2 % du temps. Les cinq sessions observées en douze heures de direct sont
#: donc au milieu de la distribution, pas en dessous.
#:
#: Le quota reste à 18 : c'est un PLAFOND, et le rabaisser n'ajouterait
#: aucune session. Ce qui manque n'est pas de l'autorisation, c'est des
#: signaux — et ils dépendent de l'heure, très fortement : 1 pour 56 bougies
#: à 3 h UTC, 1 pour 1 031 à 14 h. Attendre plus longtemps ne rattrape pas
#: une heure creuse.
#:
#: Le seul levier serait d'élargir la collecte. Écarté le 2026-09-23 : les
#: quatre paires sont celles où l'hypothèse est PRÉ-INSCRITE (registre #58,
#: #59), et une validation hors échantillon faite sur un autre univers que
#: celui déclaré ne vaut rien.
SESSIONS_PAR_JOUR_MESUREES = 13.4

#: L'écart-type du débit journalier, en sessions. Affiché avec la moyenne :
#: sans lui, « 13,4 » se lit comme une promesse alors que la moitié des jours
#: en sont à plus de six sessions d'écart.
ECART_DEBIT_PAR_JOUR = 6.5

#: Refus d'affilée sur une paire avant de la mettre de côté.
#:
#: ⚠ MESURÉ EN PRODUCTION, ET IL A COÛTÉ UNE NUIT. BTCUSD_otc a reçu 34 ordres
#: en 34 minutes — un par minute, tous refusés par le broker avec « refus sans
#: motif », tous journalisés, aucun joué. Un refus rendait la main sans rien
#: retenir, donc le passage suivant retrouvait le même signal sur la même paire
#: et retentait. Pendant ce temps la course ne faisait rien d'autre : c'était
#: la seule paire au plafond de payout à ce moment-là.
#:
#: Trois, et non un : un refus isolé arrive (un payout qui bouge entre la
#: décision et le clic), et bannir sur un accident coûterait une paire saine.
#: Heures UTC de décision où l'on ne trade pas. 02 h : 37,2 % de réussite
#: sur 78 signaux (11/09 → 03/11), puis 37,5 % sur 80 signaux jamais vus
#: (03/11 → 26/11) — la seule des 152 cases examinées le 28/11 qui perd sur
#: les deux périodes. Elle retire 5 % des trades et un tiers des pertes.
HEURES_EVITEES_UTC = frozenset({2})

#: Écarter les signaux posés sur un niveau ÉVIDENT (voir
#: `strategies/niveaux_evidents.py`). Mesuré le 29/11 : zone sur un niveau clé
#: 47,6 % en confirmation contre 53,1 % sans ; sommet/creux M15 sous l'entrée,
#: 39,2 % puis 35,9 % sur nos ordres réels. Pré-inscrit : jugé sur les ordres
#: à venir (docs/preinscription_niveaux_evidents.md).
NIVEAUX_EVIDENTS_EVITES = True

#: Depuis le 02/12, à la demande de l'utilisateur (« Fais donc ça ») : ces
#: deux filtres MARQUENT au lieu d'écarter. La course est en démo : leurs
#: signaux sont joués et étiquetés dans le contexte de l'ordre
#: (`marque_heure_evitee`, `marque_niveau_evident`), et /bilan compare leurs
#: résultats à ceux des autres ordres de la même période (`marquage`).
#: Bloquer ne laissait qu'un ou deux ordres par jour, et les 200 ordres du
#: jugement des niveaux évidents auraient demandé trois à six mois. Avenant du
#: 02/12 dans docs/preinscription_niveaux_evidents.md.
FILTRES_MARQUES = frozenset({"heure_evitee", "niveau_evident",
                             "prix_pas_etire", "essoufflement_adverse",
                             "serie_etiree", "marche_hache", "atr_eleve",
                             "bougie_moyenne", "vagues_longues", "lecon",
                             "contre_heure"})

#: Depuis le 05/12 (« fais le nécessaire pour avoir des résultats concluants
#: le plus vite possible ») : F1, F3 et la leçon MARQUENT au lieu d'écarter.
#: Ils retiraient 14 des 20 signaux d'une demi-journée, et les regards des
#: marques (100 ordres marqués) auraient demandé des mois. Leurs ordres
#: portent `marquage_etendu` : ils ne se jugent que sur les ordres passés
#: depuis, où leur marque pouvait exister (`REGIME_DES_MARQUES`).

#: Les marques des filtres qui ÉCARTAIENT, et le repère posé sur les ordres
#: passés depuis qu'ils marquent : un ordre sans ce repère ne pouvait pas
#: porter leur marque, il ne dit rien sur eux. La règle de l'heure en cours
#: marque depuis le 05/12 au soir (« Passe le en marquage puis garde exclue
#: les paires perdantes ») : son repère est à part.
REGIME_DES_MARQUES: dict[str, str] = {
    "bougie_moyenne": "marquage_etendu", "vagues_longues": "marquage_etendu",
    "lecon": "marquage_etendu", "contre_heure": "marquage_heure"}

#: Prix ÉTIRÉ CONTRE le trade : position dans la bande de Bollinger (sens du
#: trade) au plus -0,586 — achat près de la bande basse, vente près de la
#: haute. Rejeu du 02/12, empilé sur 02 h et les niveaux évidents : 55,4 %
#: avant le 03/11, 56,7 % après (439 trades). Marqué comme les deux autres
#: (`marque_prix_pas_etire`) ; une mesure absente ne marque rien.
PRIX_ETIRE_MAX = -0.586

#: Trois pistes de /experiences du 01/12, MARQUÉES depuis le 03/12. Leur pire
#: tiers a été désigné sur les anciens jours du rejeu ; sur les jours récents,
#: jamais vus à ce moment-là, les entrées sans lui gagnaient nettement plus :
#: - série étirée (F2) : la série dans le sens du trade a parcouru 1,40
#:   amplitude ou plus (`amplitude_serie`) — +14,3 points, p = 0,005, retenue
#:   par Benjamini-Hochberg ;
#: - marché haché : 5 changements de couleur ou plus sur les 10 dernières
#:   bougies (`alternances_10`) — +9,6 points, p = 0,036 ;
#: - ATR élevé : ATR(14) d'au moins 0,07 % du prix (`atr_pct`) — +8,5
#:   points, p = 0,075.
#: Sur les anciens jours, l'écart allait déjà dans le même sens (+2,3 à +3,7
#: points). Joués, étiquetés, jugés par /bilan au même regard que les autres
#: (avenant du 03/12 dans docs/preinscription_filtres.md).
SERIE_ETIREE_MIN = 1.40
ALTERNANCES_MIN = 5
ATR_PCT_MIN = 0.07

#: Les filtres en marquage, dans l'ordre de /bilan.
MARQUES: tuple[tuple[str, str], ...] = (
    ("niveau_evident", "Niveau évident"),
    ("heure_evitee", "02 h UTC"),
    ("prix_pas_etire", "Prix pas étiré"),
    ("essoufflement_adverse", "Essoufflement adverse (piège)"),
    ("serie_etiree", "Série étirée (F2)"),
    ("marche_hache", "Marché haché"),
    ("atr_eleve", "ATR élevé"),
    ("bougie_moyenne", "F1, bougie d'entrée moyenne"),
    ("vagues_longues", "F3, vagues longues"),
    ("lecon", "Leçon"),
    ("contre_heure", "Contre l'heure en cours"),
)

#: La combinaison pré-inscrite le 02/12 (avenant du soir,
#: docs/preinscription_niveaux_evidents.md) : les ordres sans aucune de ces
#: trois marques, comparés au reste au même regard, barre 55 %.
COMBINAISON_MARQUES = ("heure_evitee", "niveau_evident", "prix_pas_etire")
BARRE_COMBINAISON = 0.55


def marque(nom: str, ctx) -> bool | None:
    """La marque d'un filtre dans le contexte d'un ordre : vrai, faux, ou
    None si sa mesure manque (l'ordre sort alors de sa comparaison).

    La marque posée à la décision fait foi. Sinon, la mesure enregistrée
    avec l'ordre, lue avec la même règle qu'à la décision : un filtre ajouté
    après le début du marquage se juge ainsi sur tous les ordres qui ont sa
    mesure, sans compter comme « non marqués » ceux qui l'ont précédé."""
    if ctx.get("marque_" + nom):
        return True
    if nom in ("niveau_evident", "heure_evitee"):
        return False              # posées à la décision dès le 02/12
    if nom in REGIME_DES_MARQUES:
        # Avant le 05/12, ces filtres écartaient : un ordre d'alors ne
        # pouvait pas porter leur marque, il ne dit rien sur eux.
        return False if ctx.get(REGIME_DES_MARQUES[nom]) else None
    mesures = {"prix_pas_etire": ("position_bande",
                                  lambda x: x > PRIX_ETIRE_MAX),
               "essoufflement_adverse": ("essoufflement_adverse",
                                         lambda x: x == 1.0),
               "serie_etiree": ("amplitude_serie",
                                lambda x: x >= SERIE_ETIREE_MIN),
               "marche_hache": ("alternances_10",
                                lambda x: x >= ALTERNANCES_MIN),
               "atr_eleve": ("atr_pct", lambda x: x >= ATR_PCT_MIN)}
    cle, regle = mesures[nom]
    valeur = ctx.get(cle)
    return None if valeur is None else bool(regle(valeur))
#: Demandé le 02/12 : « Je veux des filtres qui augmentent nos pourcentages de
#: gain qui éliminent des ordres ». Les deux candidats les plus réguliers de
#: /experiences du 01/12, dont le pire tiers perdait sur les deux périodes du
#: rejeu, ÉCARTENT dans la course AVANT leur confirmation (la course est en
#: démo) :
#: - F1, la bougie d'entrée de 1,02 à 1,36 fois la médiane des 15 précédentes
#:   (45,1 % puis 43,4 % ; sans elle, 51,2 % puis 56,7 %) ;
#: - F3, les vagues du ZigZag de 31 minutes ou plus (41,7 % puis 46,8 % ; sans
#:   elles, 53,3 % puis 55,0 %).
#: Leur épreuve sur des entrées neuves continue dans /experiences (gel
#: c009b27d) : elle juge les entrées rejouées, quoi que fasse la course. S'ils
#: n'y sont pas confirmés, ils sont retirés (avenant du 02/12 dans
#: docs/preinscription_filtres.md). `None` les coupe.
#:
#: ⚠ DEPUIS LE 05/12, ILS MARQUENT au lieu d'écarter (`REGIME_DES_MARQUES`) :
#: leurs signaux sont joués et jugés par /bilan sur les ordres réels.
BOUGIE_ENTREE_EXCLUE: tuple[float, float] | None = (1.02, 1.36)
VAGUES_MAX_MINUTES: float | None = 31.0

#: Demandé le 08/12 : « trouve un moyen pour éviter les 3 loss ». Après
#: `PERTES_AVANT_PAUSE` pertes réelles d'affilée, plus d'ordre réel : les
#: signaux sont suivis À BLANC, jugés à leur échéance sur nos bougies, et la
#: course reprend au premier qui aurait gagné. `None` coupe la règle.
#:
#: - Une égalité ne compte ni comme perte ni comme gain.
#: - La pause vaut aussi AU MILIEU D'UNE SESSION : le pas suivant d'une
#:   martingale attend la reprise, comme il attend déjà un pari indépendant.
#:   La session n'est ni coupée ni soldée (une session ne reste jamais
#:   incomplète : elle attend son pas suivant). Jusqu'au 08/12 la pause ne
#:   s'engageait qu'entre deux sessions, et le 3e pas d'une échelle à trois
#:   pas (/pas 3), ou le 2e pas d'une session ouverte juste après une session
#:   interrompue sur une perte, jouait encore la 3e perte.
#: - Après un redémarrage, deux pertes en tête du journal la remettent : on ne
#:   sait plus si un gain à blanc l'avait levée, et dans le doute on ne joue
#:   pas.
#:
#: ⚠ EN ÉTUDE DEPUIS LE 09/12, PAS APPLIQUÉE (`None`). Décision de
#: l'utilisateur : « laisse-le en étude, ne l'applique pas maintenant, ça va
#: ralentir les ordres pour les autres études dont on attend les résultats
#: ce mois ». La course joue tous ses ordres ; /bilan rejoue la pause après
#: `PAUSE_ETUDIEE_APRES` pertes sur ces ordres (pertes qu'elle aurait
#: évitées, gains qu'elle aurait manqués, effet sur le solde). Pour
#: l'appliquer : `PERTES_AVANT_PAUSE = 2`.
PERTES_AVANT_PAUSE: int | None = None
#: Le seuil de la pause que /bilan rejoue tant qu'elle n'est pas appliquée.
PAUSE_ETUDIEE_APRES = 2

#: Demandé le 09/12, après une perte prise juste à la reprise d'une pause :
#: « aucune règle ne peut garantir que l'ordre suivant va gagner mais il peut
#: augmenter ses chances de gagner ». Après `RENFORT_APRES_PERTES` pertes
#: réelles d'affilée, l'ordre suivant ne part que sur un signal que les deux
#: filtres FONDÉS SUR DES CHIFFRES laissent passer (`MARQUES_EPROUVEES`) :
#:
#: - pas contre l'heure en cours (`SEUIL_CONTRE_HEURE` : sur 488 signaux
#:   rejoués, le tiers le plus contre l'heure gagnait 51 %, les autres 63 et
#:   66 %) ;
#: - pas écarté par une leçon (étalonnée sur les signaux anciens, confirmée
#:   sur des signaux jamais vus).
#:
#: Le reste du temps, ces deux filtres ne font que marquer (les études du
#: mois). Un signal qu'ils auraient écarté n'est pas rejoué plus tard : la
#: course attend le suivant. `None` coupe la règle.
#:
#: ⚠ Les ordres marqués contre l'heure ou par une leçon qui tombent juste
#: après deux pertes ne sont plus joués : leurs études perdent ces ordres.
#: Les ordres pris sous le renfort portent `renfort` dans leur contexte, et
#: /bilan dit combien ils gagnent.
#:
#: ⚠ EN ÉTUDE DEPUIS LE 09/12 AU MATIN, PAS APPLIQUÉ (`None`). Il a été
#: appliqué par erreur quelques heures dans la nuit ; l'utilisateur voulait
#: « laisse les en études pour que les ordres continuent normalement ».
#: La course joue tous ses ordres ; /bilan compare, parmi les ordres pris
#: juste après `RENFORT_ETUDIE_APRES` pertes, ceux que le renfort aurait
#: gardés et ceux qu'il aurait écartés. Pour l'appliquer :
#: `RENFORT_APRES_PERTES = 2`.
RENFORT_APRES_PERTES: int | None = None
#: Le seuil du renfort que /bilan étudie tant qu'il n'est pas appliqué.
RENFORT_ETUDIE_APRES = 2
MARQUES_EPROUVEES: tuple[str, ...] = ("marque_contre_heure", "marque_lecon")

#: LE MODE STRICT, décidé par l'utilisateur le 20/12 : « une fois deux pertes
#: accumulées on doit passer en mode strict, éviter tous les signaux dans
#: lesquels on perd le plus souvent, une fois les résultats du 24 tombés pour
#: les filtres ».
#:
#: À partir de `MODE_STRICT_DEPUIS_UTC` (24/12 00:00 UTC), après
#: `MODE_STRICT_APRES_PERTES` pertes réelles d'affilée, l'ordre suivant ne part
#: que sur un signal qui ne porte AUCUNE des marques « où l'on perd le plus
#: souvent ». Règle fixée AVANT de voir les taux (aveugle du 24/12) : une
#: marque en est si ses ordres marqués gagnent MOINS souvent que ses ordres
#: non marqués, sur au moins `MODE_STRICT_MIN_ORDRES` de chaque côté, sur les
#: ordres réels de la période de marquage (campagne en cours et précédentes).
#: Recalculé chaque heure : les verdicts du 31/12 s'y ajoutent d'eux-mêmes.
#:
#: Un signal écarté n'est pas rejoué : la course attend le suivant. Le mode
#: strict ne change pas la chance du signal suivant si aucune marque ne
#: discrimine vraiment ; il trie ceux qui perdent le plus selon NOS ordres.
MODE_STRICT_APRES_PERTES = 2
MODE_STRICT_DEPUIS_UTC = 1798070400
MODE_STRICT_MIN_ORDRES = 30


def mode_strict_actif(maintenant: float | None = None) -> bool:
    """`MODE_STRICT=0` le coupe sans commit ; sinon, en vigueur dès le 24/12."""
    import os
    if os.environ.get("MODE_STRICT", "1").strip() == "0":
        return False
    return (time.time() if maintenant is None else maintenant)         >= MODE_STRICT_DEPUIS_UTC


#: LES PALIERS, décidés par l'utilisateur le 25/12 : « On va le faire
#: graduellement : après deux pertes on évite les cas de perte liés aux études
#: d'heures, après 3 pertes on évite les cas liés aux contacts également ».
#:
#: - Dès `MODE_STRICT_APRES_PERTES` (2) pertes d'affilée, en plus des marques
#:   ci-dessus et SANS minimum d'ordres : 02 h UTC, contre l'heure en cours,
#:   et l'élan des 30 dernières minutes sous `MODE_STRICT_ELAN_30M` (contre le
#:   trade ; 44 % sur 209 signaux rejoués du 20 au 24/12, le seul tiers de
#:   mouvement prouvé perdant).
#: - Dès `MODE_STRICT_CONTACTS_APRES_PERTES` (3) : aussi toute zone déjà
#:   touchée dans les `CONTACT_VISIBLE_MIN` dernières minutes, celles de
#:   l'image envoyée avec l'ordre.
#:
#: ⚠ CORRIGÉ LE 27/12, images à l'appui : « Le bot dit éliminer les contacts
#: multiples en mode strict 2 mais prend encore ce genre de trade ». Le palier
#: lisait `entrees_deja_offertes`, le compteur de la stratégie : il ignore le
#: creux qui a créé la zone et les douze minutes suivantes. AUDCHF (pas 5, le
#: 27/12) partait donc « au 1er contact » alors que c'était le 3e. Les contacts
#: se comptent maintenant comme sur le graphique (`apprentissage.contacts`).
#:
#: ⚠ Choisis APRÈS avoir vu ces chiffres, « du hasard ou pas » : c'est une
#: décision de l'utilisateur, pas un résultat prouvé. /strict analyse chaque
#: palier (`palier_strict`) et les signaux qu'il écarte.
MODE_STRICT_HEURE: tuple[str, ...] = ("heure_evitee", "contre_heure")
MODE_STRICT_ELAN_30M = -3.31
#: Ajouté au 1er palier le 27/12 (« Fais ce qu'il faut ») : la cassure M1,
#: la touche passe sous le dernier creux d'une minute et clôture au-delà
#: (`apprentissage.contexte.cassure_m1`). Seul critère du 27/12 confirmé hors
#: échantillon : 47,7 % contre 53,7 % (20-27/12) ; après 2 pertes, sur nos
#: ordres, 46,2 % contre 56,0 %. Écarte environ un signal sur deux.
MODE_STRICT_CASSURE_M1 = "cassure_m1"
MODE_STRICT_CONTACTS_APRES_PERTES = 3
#: Les signaux écartés gardés avec l'état de la course, pour /strict.
STRICT_ECARTES_MAX = 400
#: Au-delà, un signal écarté sans bougie d'échéance ne sera jamais jugé.
STRICT_ABANDON_SEC = 3 * 3600


def marques_ou_l_on_perd(ordres) -> tuple[str, ...]:
    """Les marques dont les ordres gagnent moins souvent que les autres, avec
    au moins `MODE_STRICT_MIN_ORDRES` ordres de chaque côté."""
    choisies = []
    for cle, _ in MARQUES:
        lus = [(e, marque(cle, _contexte_de(e))) for e in ordres]
        marques = [e for e, m in lus if m]
        autres = [e for e, m in lus if m is False]
        if len(marques) < MODE_STRICT_MIN_ORDRES or \
                len(autres) < MODE_STRICT_MIN_ORDRES:
            continue
        taux = lambda l: sum(e.resultat == "win" for e in l) / len(l)
        if taux(marques) < taux(autres):
            choisies.append(cle)
    return tuple(choisies)


def motifs_du_mode_strict(ctx, pertes: int,
                          marques: tuple[str, ...] = ()) -> list[str]:
    """Pourquoi le mode strict évite ce signal après `pertes` pertes
    d'affilée ; vide s'il le laisse partir. `marques` : celles qui perdent le
    plus sur nos ordres (`marques_du_mode_strict`)."""
    if pertes < MODE_STRICT_APRES_PERTES:
        return []
    motifs = [m for m in dict.fromkeys((*MODE_STRICT_HEURE, *marques))
              if marque(m, ctx)]
    elan = ctx.get("elan_30m")
    if elan is not None and elan < MODE_STRICT_ELAN_30M:
        motifs.append("elan_30m")
    if ctx.get(MODE_STRICT_CASSURE_M1) == 1.0:
        motifs.append(MODE_STRICT_CASSURE_M1)
    precedent = ctx.get("contact_precedent_min")
    if pertes >= MODE_STRICT_CONTACTS_APRES_PERTES and (
            # Rang 1 : le prix n'a pas quitté la zone depuis qu'elle existe.
            ctx.get("contact_rang") == 1
            or (precedent is not None and precedent <= CONTACT_VISIBLE_MIN)):
        motifs.append("contact_vu")
    return motifs


#: LA LECTURE DU MARCHÉ, HORS DU MODE STRICT, demandée le 27/12 : « même si le
#: mode strict n'est pas actif, ça ne veut pas dire qu'on doit prendre n'importe
#: quel trade ». Dès que tant de signes sur 5 vont contre le trade, il n'est
#: pas joué. À 15 min, jusqu'à 2 signes contre 3 et plus : 53,8 % (4 099) contre
#: 48,4 % (2 565) au rejeu de septembre à décembre, et 52,8 % (417) contre
#: 34,3 % (99) sur nos ordres. ⚠ Des signes ont été choisis en partie sur ces
#: ordres, et l'écart est inversé du 26/11 au 05/12 (158 signaux).
LECTURE_SIGNES_MIN = 3


def signes_contraires(ctx) -> list[str]:
    """Les signes, en clair, que le marché va contre ce trade. Sans virgule :
    `SignalEcarte` les enregistre séparés par des virgules."""
    return [libelle for libelle, vrai in (
        ("tendance contraire", ctx.get("tendance_contraire") == 1.0),
        ("niveau cassé puis rejeté",
         ctx.get("niveau_casse_rejete") == 1.0),
        ("cassure M1", ctx.get(MODE_STRICT_CASSURE_M1) == 1.0),
        ("élan 30 min contraire",
         ctx.get("elan_30m", 0.0) < MODE_STRICT_ELAN_30M),
        ("heure en cours contraire",
         ctx.get("mouvement_heure", 0.0) < -SEUIL_CONTRE_HEURE)) if vrai]


#: Ce que le 2e palier ajoute, en clair.
ZONE_DEJA_TOUCHEE = (f"toute zone déjà touchée dans les {CONTACT_VISIBLE_MIN} "
                     f"dernières minutes")


def texte_de_ce_que_le_mode_strict_evite(marques: tuple[str, ...]) -> str:
    """Ce qu'il évite dès le premier palier, en clair."""
    noms = dict(MARQUES)
    return ", ".join(
        [noms.get(m, m) for m in dict.fromkeys((*MODE_STRICT_HEURE, *marques))]
        + [f"élan 30 min contre le trade (sous {MODE_STRICT_ELAN_30M:.2f})",
           "cassure M1"])


def ordres_que_le_mode_strict_laisse(contextes, marques: tuple[str, ...]
                                     ) -> tuple[int, int, int]:
    """Ce que les paliers coûtent, lu sur nos ordres : (ordres pris hors du
    tri, combien seraient partis après 2 pertes, après 3). `contextes` : ceux
    des ordres, contacts relus (`live.series`) ; sans contacts mesurés, un
    ordre ne dit rien du 2e palier."""
    libres = [c for c in contextes
              if c.get(REGIME_DES_MARQUES["contre_heure"])
              and not c.get("renfort") and "contact_rang" in c]
    passent = [sum(not motifs_du_mode_strict(c, n, marques) for c in libres)
               for n in (MODE_STRICT_APRES_PERTES,
                         MODE_STRICT_CONTACTS_APRES_PERTES)]
    return len(libres), passent[0], passent[1]


#: Un signal à blanc sans bougie d'échéance au-delà de ce délai est abandonné
#: (trou de collecte).
DELAI_MAX_BLANC_SEC = 900
#: La pause se revérifie au plus une fois par minute pour /etat.
VERIFIER_PAUSE_SEC = 60

#: Le regard sur les ordres marqués : 100 ordres marqués par un filtre, ou le
#: 31/12 00:00 UTC au plus tard. Avant, /bilan ne donne que des comptes.
REGARD_MARQUES_ORDRES = 100
REGARD_MARQUES_UTC = 1798675200

#: Regards fixés à une DATE, sans le déclenchement à 100 ordres marqués.
#: Décidé par l'utilisateur le 07/12, avant tout regard sur les taux :
#: « prolonge le 12/12 pour le 24/12 de même pour F1 ». La combinaison (regard
#: attendu vers le 12/12) et F1 (vers le 19/12) gagnent des ordres ; leurs taux
#: restent cachés jusqu'au 24/12 00:00 UTC.
REGARD_FIXE_UTC: dict[str, int] = {"combinaison": 1798070400,
                                   "bougie_moyenne": 1798070400}


def avant_le_regard(cle: str, n_marques: int, maintenant_sec: int) -> bool:
    """Les taux de ce filtre sont-ils encore cachés ?"""
    if cle in REGARD_FIXE_UTC:
        return maintenant_sec < REGARD_FIXE_UTC[cle]
    return (n_marques < REGARD_MARQUES_ORDRES
            and maintenant_sec < REGARD_MARQUES_UTC)


def libelle_du_regard(cle: str) -> str:
    if cle in REGARD_FIXE_UTC:
        return "le " + time.strftime("%d/%m",
                                     time.gmtime(REGARD_FIXE_UTC[cle]))
    return f"{REGARD_MARQUES_ORDRES} ordres marqués ou le 31/12"

REFUS_AVANT_QUARANTAINE = 3

#: Plafond de la quarantaine quand elle double. Vingt-quatre heures : au-delà
#: on ne réessaie plus assez souvent pour rattraper une cause qui a disparu.
QUARANTAINE_MAX_SEC = 86400

#: Combien de temps une paire refusée reste écartée, la PREMIÈRE fois.
#:
#: Une heure, parce que les causes plausibles se résolvent à cette échelle —
#: une mise sous le minimum de l'actif, une échéance que le broker n'accepte
#: pas sur lui, un actif suspendu — et parce qu'une paire définitivement
#: bannie disparaîtrait sans qu'on l'ait décidé. On réessaie, mais pas toutes
#: les minutes.
QUARANTAINE_SEC = 3600

#: Plage du rapport « tolérance de la stratégie / amplitude d'une bougie »
#: dans laquelle la stratégie a été calibrée.
#:
#: ⚠ CE N'EST PAS UN RÉGLAGE DE CONFORT : HORS DE CETTE PLAGE, LA STRATÉGIE
#: NE MESURE PLUS CE QU'ELLE CROIT MESURER.
#:
#: `tolerance_pct` sert à deux choses à la fois — dire qu'une bougie TOUCHE la
#: zone, et dire qu'elle la CASSE. C'est un pourcentage du prix, donc il suit
#: l'échelle des prix ; il ne suit PAS l'amplitude des bougies. Le même 0,02 %
#: est donc un filtre serré sur un actif agité et un filtre inexistant sur un
#: actif immobile.
#:
#: Mesuré sur les quatre paires où la stratégie a été calibrée : le rapport y
#: vaut 0,22 à 0,64, et il prédit le débit de signaux à la perfection
#: (Spearman rho = -1,00). Mesuré sur BTCUSD_otc : **36,01** — une bougie type
#: y fait 0,0006 % quand EURUSD_otc fait 0,0301 %. Résultat, toute bougie
#: touche toute zone proche : 820 signaux sur 1 139 bougies, soit un par
#: minute et demie, contre un pour trente-cinq sur EURUSD_otc.
#:
#: Ces 820 signaux sont aujourd'hui inoffensifs parce que le broker refuse
#: l'échéance de 900 s sur les cryptos. Ils cesseraient de l'être à la première
#: échéance acceptée — c'est exactement le piège d'une « adaptation aux
#: cryptos » qui ne changerait que la durée.
#:
#: La borne haute est large (4,0) : on écarte un actif hors d'échelle, pas un
#: actif un peu plus calme que les paires de calibration.
RAPPORT_TOLERANCE_MIN = 0.05
RAPPORT_TOLERANCE_MAX = 4.0

#: Bougies sur lesquelles l'amplitude typique est estimée.
FENETRE_AMPLITUDE = 60

FRAICHEUR_MAX_SEC = 90

#: Sans ordre depuis ce délai, la course prévient avec le relevé horaire.
SILENCE_SEC = 3 * 3600

#: Minutes relues à chaque rafraîchissement du cache des bougies, en plus des
#: nouvelles : une bougie écrite incomplète lors d'une coupure peut être
#: réécrite ensuite.
RECOUVREMENT_CACHE_SEC = 300

#: Au-delà de l'échéance, délai laissé au broker avant de confronter une
#: réservation restée sans issue à la liste de ses ordres clôturés.
MARGE_CONFIRMATION_SEC = 120

#: Intervalle minimal entre deux relectures des ordres réels par paire.
RELIRE_REELS_SEC = 600

#: Intervalle minimal entre deux relectures des ordres notés « inconnu ».
RELIRE_INCONNUS_SEC = 60

#: Actifs examinés par passage EN DEMANDANT L'HISTORIQUE AU BROKER. Les
#: paires que nous collectons ne comptent pas : leur historique est dans
#: notre base, et le lire ne coûte rien.
#:
#: ⚠ CE CHIFFRE EST UN BUDGET DE TEMPS, et il a été mesuré, pas choisi.
#:
#: Valait 8, dans l'idée qu'examiner large valait mieux qu'examiner peu.
#: Le direct a dit le contraire : 810 bougies en 401 minutes, soit 101
#: passages de 238 secondes, soit **27 secondes pour l'historique d'une
#: seule paire** (la borne de sécurité de `get_candles` est à 15 s, et
#: elle était atteinte souvent). Huit paires par passage faisaient donc
#: un passage de quatre minutes — alors qu'une bougie doit être traitée
#: dans les 90 secondes qui suivent sa clôture.
#:
#: Chaque bougie était donc marquée « évaluée », puis jetée pour
#: péremption avant d'atteindre la stratégie. Les compteurs montraient
#: une course très active qui n'analysait presque rien : 810 bougies
#: pour 1 signal, là où le taux mesuré sur les données collectées (1
#: pour 95) en promettait 9.
#:
#: Élargir l'univers COÛTAIT donc des signaux au lieu d'en rapporter. À
#: 1, le passage tient dans ~47 s et les paires collectées restent
#: fraîches. Un changement d'actif de plus lui
#: avaient fait fermer le socket. On en prend donc une poignée, en rotation,
#: plutôt que la centaine d'un coup.
PAIRES_MAX_PAR_PASSAGE = 1

#: Pause entre deux demandes d'historique, pour la même raison.
DELAI_ENTRE_ACTIFS_SEC = 0.4

#: Le catalogue des payouts est relu au plus toutes les quinze secondes. Il
#: est déjà en mémoire (`GetPairs`, aucune trame envoyée) : le relire toutes
#: les deux minutes n'économisait rien, et laissait jusqu'à deux minutes hors
#: de la recherche une paire qui venait d'atteindre le maximum.
RAFRAICHIR_UNIVERS_SEC = 15

#: Les deux univers, et ils répondent à deux questions différentes.
#:
#:   EPINGLEES  les quatre paires sur lesquelles l'hypothèse a été
#:              PRÉ-INSCRITE (registre #58, #59). C'est la seule campagne qui
#:              puisse la valider hors échantillon — et une validation brûlée
#:              ne se refait pas.
#:   PLAFOND    tous les actifs au payout maximal, ~39 sur 146 ouverts. Dix
#:              fois plus de signaux, mais sur un univers qui n'est pas celui
#:              de l'hypothèse : des actions, du crypto, des devises
#:              exotiques. Un solde qui monte n'y confirmerait RIEN de #58.
#:
#: Le défaut est EPINGLEES. Le test de la chaîne — signal, mise, ordre,
#: solde, gardes — se fait de toute façon dès les premiers ordres, quel que
#: soit l'univers : c'est un sous-produit, pas une campagne à part.
#: ⚠ LA RÈGLE D'INDÉPENDANCE DES PAS — et elle n'est pas cosmétique.
#:
#: Une martingale suppose que ses pas sont des paris INDÉPENDANTS. Sans cette
#: règle, ils ne le sont pas : la stratégie tire plusieurs signaux d'affilée
#: sur la MÊME zone, à une minute d'intervalle, et le pas 2 rejoue le pari que
#: le pas 1 vient de perdre.
#:
#: Mesuré en rejouant le plan sur les données collectées :
#:
#:     sans la règle   sessions perdues 15,3 %   250 $ -> 189,89 $  (-24,0 %)
#:     avec la règle   sessions perdues  0,0 %   250 $ -> 420,09 $  (+68,0 %)
#:
#: À 56 % de précision, une session à trois pas devrait être perdue 8,5 % du
#: temps. Les 15,3 % observés sont la signature de pas corrélés.
#:
#: ⚠ Le +68 % est MESURÉ EN ÉCHANTILLON, sur la période même où l'hypothèse a
#: été trouvée, avec une règle choisie APRÈS avoir vu que les pertes se
#: regroupent. Il ne vaut rien tant qu'il n'a pas tenu sur des données jamais
#: vues — c'est ce que cette course doit trancher.
DELAI_INDEPENDANCE_SEC = 900
#: ⚠ PLUS D'INTERRUPTION AU BOUT DE DEUX HEURES. Une session qui attendait
#: un pas indépendant était soldée et abandonnée : la perte du pas 1 restait
#: sans rattrapage (« Session interrompue en 1 pas, -1,59 $ »). Décision de
#: l'utilisateur : une session ne reste jamais incomplète. Elle attend son pas
#: suivant, aussi longtemps qu'il le faut.

#: L'univers sur lequel l'hypothèse a été PRÉ-INSCRITE (registre #58, #59).
#:
#: ⚠ EN DUR, ET NON DANS LA CONFIGURATION. Il l'était : la course recevait
#: `cfg.paires_fixes or PAIRES_PAR_DEFAUT`, c'est-à-dire la liste du
#: COLLECTEUR. Les deux coïncidaient, donc rien ne se voyait — mais élargir la
#: collecte d'une seule paire élargissait du même geste l'univers TRADÉ, et une
#: validation hors échantillon faite sur un autre univers que celui déclaré ne
#: vaut rien. Le défaut aurait détruit le test au moment précis où l'on croyait
#: seulement collecter plus.
#:
#: Ce que l'on collecte et ce que l'on trade sont deux décisions distinctes.
#: Celle-ci est figée par une pré-inscription ; l'autre est un réglage.
UNIVERS_PRE_INSCRIT: tuple[str, ...] = (
    "AUDCAD_otc", "AUDUSD_otc", "EURUSD_otc", "GBPAUD_otc")

UNIVERS_EPINGLEES = "epinglees"
UNIVERS_PLAFOND = "plafond"


@dataclass
class Etat:
    """Ce qui avance pendant la course. Sérialisable pour la reprise."""

    plan: PlanCapital
    solde: float
    jour: int = 1
    journee: Journee | None = None
    session: Session | None = None
    sessions_perdues_daffilee: int = 0
    reancrages: list[tuple[int, int, float]] = field(default_factory=list)
    derniere_bougie: dict[str, int] = field(default_factory=dict)
    #: De quoi distinguer « j'attends un signal » de « je suis cassé ».
    #:
    #: Sans ces compteurs, `/etat` affichait « pas encore démarrée » aussi
    #: bien pour une course qui évalue 240 bougies par heure sans rien trouver
    #: que pour une course qui ne lit plus la base du tout. Les deux
    #: ressemblaient à du vert.
    bougies_evaluees: int = 0
    signaux_trouves: int = 0
    #: Paires ÉCARTÉES faute de payout maximal, et le dernier payout vu sur
    #: chacune. Affichés tous les deux : sans eux, une course qui n'analyse
    #: rien parce que rien ne paie 92 % ressemble trait pour trait à une
    #: course qui ne trouve aucun signal — et l'on ne sait pas s'il faut
    #: patienter ou intervenir.
    paires_ecartees_payout: int = 0
    payouts_vus: dict[str, int] = field(default_factory=dict)
    #: Nombre d'actifs au plafond au dernier relevé du catalogue.
    univers_taille: int = 0
    #: Bougies jetées pour PÉREMPTION, c'est-à-dire lues trop tard pour être
    #: jouées. `bougies_evaluees` les compte ; la stratégie ne les voit pas.
    #: L'écart entre les deux est le rendement réel de la boucle.
    bougies_perimees: int = 0
    #: Signaux rendus par la stratégie, AVANT le filtre de payout.
    signaux_bruts: int = 0
    #: Paires lues dans notre base au dernier passage — celles qui ne coûtent
    #: rien, et les seules qu'on puisse suivre bougie par bougie.
    paires_gratuites: int = 0
    #: Paires écartées après des refus répétés, et jusqu'à quand.
    #: Persistées : un redéploiement remettrait sinon la boucle en route.
    quarantaine: dict[str, int] = field(default_factory=dict)
    #: Refus d'affilée par paire, remis à zéro dès qu'un ordre passe.
    refus_daffilee: dict[str, int] = field(default_factory=dict)
    #: Combien de fois une paire a DÉJÀ été écartée. La peine double à chaque
    #: récidive : réessayer toutes les heures une paire dont la cause de refus
    #: est permanente ne mène qu'à trois alertes par matinée.
    quarantaines_subies: dict[str, int] = field(default_factory=dict)
    #: Quand le dernier refus a eu lieu, par paire.
    #:
    #: ⚠ SANS LUI, « D'AFFILÉE » NE VEUT RIEN DIRE. Le compteur ne décroissait
    #: jamais : un refus isolé laissait un 1 permanent, et trois refus isolés
    #: espacés d'une semaine finissaient par écarter une paire parfaitement
    #: saine. La suite n'était consécutive que dans le nom.
    dernier_refus_ts: dict[str, int] = field(default_factory=dict)
    #: Paires écartées parce que la stratégie y est hors de sa calibration.
    paires_hors_calibration: int = 0
    #: Paires de l'univers dont NOTRE BASE n'a pas encore assez d'historique.
    #:
    #: Une paire qu'on vient d'ajouter à la collecte est éligible au payout et
    #: pourtant muette : la stratégie a besoin de 300 bougies de recul, soit
    #: cinq heures après l'abonnement. Sans ce compteur, « 6 actifs au plafond,
    #: 0 signal » ressemble à une panne alors que c'est le temps qui manque.
    paires_sans_historique: int = 0
    #: Les compteurs d'activité, nommés une fois pour que la persistance
    #: et la relecture ne puissent pas diverger.
    COMPTEURS = ("bougies_evaluees", "bougies_perimees", "signaux_bruts",
                 "signaux_trouves", "pas_sautes_independance",
                 "sessions_interrompues", "signaux_ecartes_lecons",
                 "signaux_contre_heure")

    #: Quand la course a démarré. Affiché, parce que « rien ne bouge » et
    #: « ça tourne depuis trois minutes » se ressemblent trait pour trait à
    #: l'écran, et appellent des gestes opposés : chercher une panne, ou
    #: attendre.
    #:
    #: ⚠ PERSISTÉ, et il ne l'était pas. Il était posé sur l'état NEUF à la
    #: construction, puis l'état rechargé de la base l'écrasait avec sa
    #: valeur par défaut, 0. `/etat` annonçait donc « en route depuis 0 min »
    #: en toutes circonstances — y compris sous 2 087 bougies évaluées, ce
    #: qui rendait le débit impossible à calculer au moment précis où l'on
    #: cherchait à savoir pourquoi il était bas.
    demarre_ts: int = 0
    #: Le solde du BROKER au démarrage de la course.
    #:
    #: ⚠ N'ENTRE PLUS DANS LE CALCUL DU SOLDE. Il l'a fait, sous la forme
    #: `solde_plan = capital_initial + (solde_broker - ancre)`, et cette
    #: dérivation avait un défaut qu'on ne voit qu'en la mettant à l'épreuve
    #: du compte réel : elle absorbe TOUT mouvement du compte, y compris ceux
    #: qui ne sont pas de nous. L'ancre a été posée à 259,71 $ ; le compte a
    #: ensuite été vidé à la main puis rechargé à 250 $ ; le plan a affiché
    #: 241,69 $ quand le broker en montrait 251,40. L'écart n'était pas une
    #: erreur de calcul — c'était le calcul qui faisait exactement ce qu'on
    #: lui avait demandé.
    #:
    #: Conservée pour mémoire du point de départ, et pour situer l'écart.
    solde_broker_ancre: float | None = None
    #: Le solde du broker au dernier relevé. AFFICHÉ, jamais utilisé pour
    #: décider : il sert de contre-vérification, pas de source.
    solde_broker: float | None = None
    #: Le solde au moment où la session en cours s'est ouverte. Sert à dire
    #: ce qu'elle a RÉELLEMENT coûté ou rapporté — la différence de deux
    #: soldes venus du broker, et non un montant théorique.
    solde_ouverture_session: float | None = None
    #: (actif, instant) du dernier pas RÉELLEMENT joué. Persisté : sans lui,
    #: un redémarrage rendrait le pas suivant immédiatement éligible et l'on
    #: rejouerait le pari corrélé que la règle existe pour empêcher.
    dernier_trade: tuple[str, int] | None = None
    pas_sautes_independance: int = 0
    sessions_interrompues: int = 0
    #: La dernière session interrompue, telle qu'elle était : `/reprendre`
    #: la remet en route au pas où elle s'était arrêtée.
    session_suspendue: dict | None = None
    #: L'ordre EN COURS, tant qu'il n'est pas dénoué. Affiché : sans lui,
    #: `/etat` reste muet pendant le quart d'heure où l'option vit, c'est-à-dire
    #: pendant presque tout le temps où il se passe quelque chose.
    trade_en_cours: tuple[str, str, float, int] | None = None
    derniere_evaluation_ts: int = 0
    #: Ce que l'apprentissage a tiré de l'historique : leçons actives et
    #: statistiques de contexte. Persisté, pour qu'un redéploiement ne relance
    #: pas un rejeu de plusieurs minutes.
    apprentissage: Apprentissage | None = None
    #: Signaux écartés par une leçon active.
    signaux_ecartes_lecons: int = 0
    #: Signaux écartés parce que l'heure en cours allait fortement contre.
    signaux_contre_heure: int = 0
    #: Paires écartées au dernier passage : taux estimé sous le seuil.
    paires_perdantes: list[str] = field(default_factory=list)
    #: Trading seul : pas de planning, donc pas de cible de solde. La journée
    #: s'arrête sur son objectif (+2 %) ou sa perte maximale (−3 %), mesurés
    #: depuis son ouverture, et reprend le jour UTC suivant.
    sans_cible: bool = False
    #: Le jour UTC où la journée en cours s'est ouverte (trading seul).
    journee_utc: int = 0
    #: {début d'heure : {compteur : valeur}} sur les dernières heures.
    #:
    #: Les compteurs ci-dessus cumulent depuis le début de la campagne : ils
    #: ne disent pas pourquoi AUCUN ordre n'est parti cette nuit. Ceux-ci,
    #: heure par heure, le disent — bougies vues, signaux, et la raison de
    #: chaque signal écarté.
    activite: dict[int, dict[str, int]] = field(default_factory=dict)
    #: Le mode strict : le palier ANNONCÉ (0 : pas en vigueur), depuis quand,
    #: et les signaux qu'il a écartés (`live.mode_strict`). Sauvés avec
    #: l'état : un redémarrage ne réannonce rien et n'efface pas l'analyse.
    strict_palier: int = 0
    strict_depuis_ts: int = 0
    strict_ecartes: list[SignalEcarte] = field(default_factory=list)
    #: Ceux que la lecture du marché a refusés hors du mode strict : à part,
    #: /strict n'analyse que le sien.
    lecture_ecartes: list[SignalEcarte] = field(default_factory=list)

    def noter(self, compteur: str, n: int = 1,
              ts_sec: int | None = None) -> None:
        heure = (int(time.time()) if ts_sec is None else ts_sec) \
            // 3600 * 3600
        seau = self.activite.setdefault(heure, {})
        seau[compteur] = seau.get(compteur, 0) + n
        for vieille in [h for h in self.activite if h < heure - 48 * 3600]:
            del self.activite[vieille]

    def noter_plafond(self, n: int) -> None:
        """Le plus petit nombre d'actifs au plafond vu dans l'heure."""
        heure = int(time.time()) // 3600 * 3600
        seau = self.activite.setdefault(heure, {})
        seau["plafond_min"] = min(seau.get("plafond_min", n), n)
        seau["plafond_max"] = max(seau.get("plafond_max", n), n)

    def activite_depuis(self, heures: int) -> dict[str, int]:
        depuis = int(time.time()) // 3600 * 3600 - (heures - 1) * 3600
        total: dict[str, int] = {}
        for h, seau in self.activite.items():
            if h < depuis:
                continue
            for k, v in seau.items():
                if k == "plafond_min":
                    total[k] = min(total.get(k, v), v)
                elif k == "plafond_max":
                    total[k] = max(total.get(k, v), v)
                else:
                    total[k] = total.get(k, 0) + v
        return total

    def cible_du_jour(self, jour: int | None = None) -> float | None:
        """Le solde que le planning prévoit à la fin du jour `jour`.

        ⚠ C'EST LE SOLDE QUI ACCOMPLIT UN JOUR, PAS LE NOMBRE DE SESSIONS.
        Le jour 1 finit à 250 × 1,035 = 258,75 $ ; le jour 2 à 258,75 × 1,035.
        La cible ne dépend que du numéro du jour : elle ne glisse pas quand
        le solde baisse, et six sessions jouées à 240 $ ne la rapprochent pas.
        """
        objectif = self.plan.objectif_journalier_pct
        if objectif is None or self.sans_cible:
            return None
        jour = self.jour if jour is None else jour
        jour = min(max(jour, 0), self.plan.jours)
        return self.plan.capital_initial * (1 + objectif / 100) ** jour

    def jour_du_solde(self) -> int:
        """Le premier jour du plan dont la cible n'est pas encore atteinte."""
        jour = 1
        while jour < self.plan.jours and \
                self.solde >= (self.cible_du_jour(jour) or float("inf")) - 1e-9:
            jour += 1
        return jour

    def position_du_solde(self) -> tuple[int, int]:
        """(jour, sessions gagnées) du planning qui correspondent au solde.

        Le jour est le premier dont la cible n'est pas atteinte ; le nombre
        de sessions, le plus proche du chemin de ce jour. La feuille fait
        monter un jour par pas égaux : de 258,75 $ à 267,81 $ au jour 2, soit
        1,51 $ par session. Un solde de 261,81 $ est donc le jour 2 après deux
        sessions gagnées — il en manque quatre.
        """
        jour = self.jour_du_solde()
        debut, cible = self.cible_du_jour(jour - 1), self.cible_du_jour(jour)
        if debut is None or cible is None or cible <= debut:
            return jour, 0
        par_session = (cible - debut) / self.plan.sessions_par_jour
        faites = round((self.solde - debut) / par_session)
        return jour, max(0, min(self.plan.sessions_par_jour - 1, faites))

    def caler_la_cible(self) -> None:
        if self.journee is not None:
            self.journee.cible = self.cible_du_jour()

    def ouvrir_la_journee(self) -> None:
        self.journee = Journee(plan=self.plan, solde=self.solde)
        self.caler_la_cible()


def dans_la_plage_de_calibration(tolerance_pct: float, bougies) -> bool:
    """La tolérance de la stratégie est-elle à l'échelle de cet actif ?

    Une condition de SÉCURITÉ, pas un filtre de stratégie : elle refuse de
    jouer là où le réglage ne veut plus rien dire, au lieu de produire des
    signaux qu'on prendrait pour des signaux. Sans journal : le rejeu de
    l'apprentissage l'appelle à chaque bougie.

    Voir `RAPPORT_TOLERANCE_MIN` / `MAX` pour les chiffres et leur origine.
    """
    recentes = bougies[-FENETRE_AMPLITUDE:]
    if len(recentes) < 10:
        return True             # trop peu pour juger : on ne tranche pas
    amplitudes = sorted(
        100.0 * (b.high - b.low) / b.close
        for b in recentes if b.close)
    if not amplitudes:
        return True
    mediane = amplitudes[len(amplitudes) // 2]
    if mediane <= 0:
        # Un actif dont la bougie médiane n'a AUCUNE amplitude n'est pas un
        # actif calme, c'est un actif dont on ne reçoit pas le prix.
        return False
    return RAPPORT_TOLERANCE_MIN <= tolerance_pct / mediane \
        <= RAPPORT_TOLERANCE_MAX


#: Au-delà de ce mouvement CONTRE le trade depuis le début de l'heure en
#: cours (en amplitudes M1 moyennes), on n'entre pas.
#:
#: ⚠ UNE RÈGLE FERME, DÉCIDÉE PAR L'UTILISATEUR LE 2026-09-30, SUR CHIFFRES.
#: La tendance H1 de la stratégie ne lit que des heures CLOSES : une chute
#: ou une montée dans l'heure en cours lui est invisible (AUD/CAD à 21:40,
#: USD/CAD à 22:44). Sur 488 signaux rejoués (11/09 → 30/09), le tiers le
#: plus contre l'heure en cours (sous −3,27) gagnait 51 % — le seuil de
#: rentabilité —, les deux autres 63 % et 66 % (écart |z| ≈ 2,9). L'élan
#: 30 min disait la même chose (51 / 62 / 67 %).
#:
#: Ce que la règle coûte et rapporte, à ces chiffres : un tiers de trades en
#: moins, un gain total à peu près égal, et environ 30 % de sessions perdues
#: en trois pas en moins — le choix explicite de l'utilisateur. Le rejeu
#: continue de juger ces signaux : /lecons dit si l'écart tient.
#:
#: ⚠ DEPUIS LE 05/12, ELLE MARQUE (« Passe le en marquage ») : ses signaux
#: sont joués, étiquetés `marque_contre_heure`, et jugés par /bilan.
SEUIL_CONTRE_HEURE = 3.3


def seuil_contre_heure() -> float | None:
    """`CONTRE_HEURE_MAX` (amplitudes) ; 0 ou négatif désactive la règle."""
    import os
    try:
        seuil = float(os.environ.get("CONTRE_HEURE_MAX", SEUIL_CONTRE_HEURE))
    except ValueError:
        return SEUIL_CONTRE_HEURE
    return seuil if seuil > 0 else None


#: Pas de la martingale. DEUX depuis le 2026-09-30, choix de l'utilisateur
#: sur la simulation de 30 jours (ZoneH1 comme en direct) : 3 pas +124 $ pour
#: un creux de 31 $ et des sessions perdues à −12 $ ; 2 pas +93 $ pour un
#: creux de 18 $, et plus aucune série de trois pertes ; sans martingale +82 $
#: pour 10 $ de creux. Il voulait « évidemment moins de séries de 3 pertes ».
PAS_MAX_PAR_DEFAUT = 2


def pas_max_de_la_martingale() -> int:
    """`PAS_MAX` : 1 (sans martingale), 2 (défaut) ou 3."""
    import os
    try:
        pas = int(os.environ.get("PAS_MAX", PAS_MAX_PAR_DEFAUT))
    except ValueError:
        return PAS_MAX_PAR_DEFAUT
    return pas if 1 <= pas <= 3 else PAS_MAX_PAR_DEFAUT


def strategie_de_la_course():
    """`STRATEGIE` : « zoneh1 » (défaut), « liquidite » (prise de liquidité
    sur les piques M1), « zigzag » (ZoneH1 sur les sommets/creux du ZigZag)
    ou « liquidite_zigzag ». Chacune est à n'activer qu'après son verdict au
    laboratoire."""
    import os
    from maxprofit.strategies.zone_h1 import ZoneH1
    choix = os.environ.get("STRATEGIE", "").strip().lower().replace("é", "e")
    if choix in ("liquidite", "prise_de_liquidite"):
        from maxprofit.strategies.prise_de_liquidite import PriseDeLiquidite
        return PriseDeLiquidite()
    if choix in ("inversion", "inversee", "zone_inversee"):
        from maxprofit.strategies.zone_inversee import ZoneInversee
        return ZoneInversee()
    if choix == "zigzag":
        from maxprofit.strategies.zones_zigzag import ZoneZigZag
        return ZoneZigZag()
    if choix in ("liquidite_zigzag", "prise_zigzag"):
        from maxprofit.strategies.zones_zigzag import PriseZigZag
        return PriseZigZag()
    return ZoneH1()


def elan_30m_max() -> float | None:
    """`ELAN_30M_MAX` : seuil du filtre d'élan sur 30 minutes, ou `None`.

    Coupé par défaut, en attendant son verdict au laboratoire (variante
    17). Demandé le 2026-10-02 après une vente EUR/CHF prise au bout d'une
    montée de dix minutes : la règle de l'heure en cours ne voit que le
    mouvement depuis le début de l'heure, et une montée partie trois
    minutes avant lui échappe. « 3.3 » écarte les signaux dont l'élan des
    30 dernières minutes va contre le trade de plus de 3,3 amplitudes M1 —
    le tiers qui gagnait 48 % au rejeu.
    """
    import os
    brut = os.environ.get("ELAN_30M_MAX", "").strip()
    try:
        return float(brut) if brut else None
    except ValueError:
        return None


def distance_entree_max() -> float | None:
    """`DISTANCE_ENTREE_MAX` : distance maximale de l'entrée à la zone, en
    amplitudes M1, ou `None` (pas de filtre, par défaut).

    L'« entrée tardive » du 08/10 : un CALL GBPUSD confirmé par une grande
    bougie verte, pris 5 amplitudes au-dessus de son support — le rebond
    déjà consommé, la résistance juste au-dessus. La confirmation M1 attend
    que le marché se retourne ; quand il se retourne d'un coup, l'entrée
    arrive loin de la zone. Coupé par défaut : le seuil se lit dans
    /experiences (« entrée tardive », coupe du tiers le plus lointain), et
    ne s'active que si écarter ce tiers améliore les deux périodes.
    """
    import os
    brut = os.environ.get("DISTANCE_ENTREE_MAX", "").strip()
    try:
        return float(brut) if brut else None
    except ValueError:
        return None


def vagues_min_minutes() -> float:
    """`VAGUES_MIN` : durée minimale des vagues du ZigZag, en minutes.

    0 par défaut : le filtre ne s'active qu'après son verdict au
    laboratoire (variantes 12 à 14). « 15 » : on n'achète un creux que si le
    marché ondule en vagues assez longues pour qu'il tienne jusqu'à
    l'échéance d'une option de 15 minutes.
    """
    import os
    try:
        return max(0.0, float(os.environ.get("VAGUES_MIN", "0") or 0))
    except ValueError:
        return 0.0


#: Les critères de validation qu'on peut exiger, et leur test. Demandés le
#: 2026-10-03 : le ZigZag et les zones cassées ne décident pas des ordres,
#: ils valident ceux de ZoneH1. À n'exiger qu'après leur verdict au
#: laboratoire (variantes 8a à 8e).
CRITERES = {
    "pivot_zigzag": lambda c: c.get("zigzag_pivot_zone") == 1,
    "structure_zigzag": lambda c: c.get("zigzag_structure") == 1,
    "niveau_inverse": lambda c: c.get("niveau_inverse") == 1,
    "sans_obstacle": lambda c: c.get("obstacle_inverse", 99) >= 3,
}


def criteres_exiges() -> tuple[str, ...]:
    """`CRITERES` : « structure_zigzag,sans_obstacle »… ; aucun par défaut."""
    import os
    noms = [n.strip().lower() for n in
            os.environ.get("CRITERES", "").split(",") if n.strip()]
    return tuple(n for n in noms if n in CRITERES)


def criteres_refuses(exiges, mesures) -> str | None:
    """Le premier critère exigé que le signal ne remplit pas, ou `None`."""
    for nom in exiges:
        if not CRITERES[nom](mesures):
            return nom
    return None


#: Paires retirées de la COURSE (pas de la collecte) le 2026-10-03, choix de
#: l'utilisateur : ajoutées le 30/09, elles gagnaient 37,5 % ensemble sur
#: les jours récents (EURCHF 1/4, EURJPY 4/11, NZDJPY 0/2). La collecte
#: continue, pour les réévaluer quand leur historique aura grossi.
PAIRES_EXCLUES_PAR_DEFAUT = ("EURCHF_otc", "EURJPY_otc", "NZDJPY_otc")


def paires_exclues() -> frozenset[str]:
    """`PAIRES_EXCLUES` : « EURCHF,EURJPY » ou « aucune » ; défaut ci-dessus."""
    import os
    brut = os.environ.get("PAIRES_EXCLUES")
    if brut is None:
        return frozenset(PAIRES_EXCLUES_PAR_DEFAUT)
    if brut.strip().lower() in ("", "0", "aucune", "non"):
        return frozenset()
    noms = (n.strip().upper().replace("_OTC", "") for n in brut.split(","))
    return frozenset(f"{n}_otc" for n in noms if n)


def mode_confirmation_m1() -> str:
    """`CONFIRMATION_M1` : « suivante » (défaut), « 2 », « 3 », « meme »
    ou « 0 ».

    « 2 » et « 3 » : la confirmation peut venir jusqu'à 2 ou 3 bougies
    après le signal (variantes 8f2 et 8f3 du laboratoire), pour regagner du
    débit. À n'activer que sur leur verdict.

    ACTIVE PAR DÉFAUT depuis le 2026-10-03 : seule variante jugée
    « prometteuse » au laboratoire — 64,7 % sur les jours jamais vus contre
    55,6 % pour ZoneH1, 67,0 % contre 63,6 % sur les anciens, creux du plan
    simulé −12 $ contre −35 $. Son prix est le débit : environ 8 signaux
    par jour au lieu de 24. Choix de l'utilisateur, qui l'avait coupée la
    veille pour le débit avant d'avoir ce verdict. « 0 » revient à ZoneH1
    seule.
    """
    import os
    mode = os.environ.get("CONFIRMATION_M1", "suivante").strip().lower()
    if mode in ("0", "non", "aucune", "off"):
        return "0"
    if mode in ("meme", "même"):
        return "meme"
    if mode in ("2", "3"):
        return mode
    return "suivante"


#: L'ENTRÉE DU MODE STRICT, décidée le 27/12 (« tu as mon feu vert ») : en
#: mode strict, le signal de zone n'attend plus le retournement de la bougie
#: suivante mais une ENGLOBANTE dans le sens du trade, jusqu'à 3 bougies
#: après lui, et seulement si la bougie du signal n'est pas une cassure M1.
#: Rejeu, 15 min : 59,3 % (sept.-oct., vérification à l'aveugle), 58,8 %
#: (14/10-26/11), 58,4 % (20-27/12) ; le retournement actuel, sur les mêmes
#: signaux : ~50 %, comme nos ordres réels.
#: Quel que soit `CONFIRMATION_M1` depuis le 28/12 (« Active l'entrée
#: englobante en mode strict ») : à « 0 », le réglage de Render, elle était
#: annoncée et ne jouait jamais.
#: ⚠ LE TRI DU MODE STRICT S'Y AJOUTE. Du 20 au 26/12, au payout maximum :
#: 21 englobantes, dont 11 passent le tri après 2 pertes (niveaux évidents non
#: comptés) et UNE après 3 — les vingt autres suivent un contact de moins de
#: 90 minutes, que le 2e palier refuse.
STRICT_ENGLOBANTE_BOUGIES = 3
#: Les réglages de `CONFIRMATION_M1` qui décident sur la bougie du signal.
SANS_ATTENTE = ("0", "meme")
#: En clair, pour Telegram.
ENTREE_DU_MODE_STRICT = (f"Il n'entre que sur une englobante M1, jusqu'à "
                         f"{STRICT_ENGLOBANTE_BOUGIES} bougies après le "
                         f"signal.")


def englobante_m1(call: bool, bougie, precedente) -> bool:
    """La bougie va dans le sens du trade, la précédente à l'opposé, et son
    corps, strictement plus grand, englobe celui de la précédente."""
    s = 1 if call else -1
    corps = (bougie.close - bougie.open) * s
    corps_p = (precedente.open - precedente.close) * s
    return (corps > corps_p > 0
            and min(bougie.open, bougie.close)
            <= min(precedente.open, precedente.close)
            and max(bougie.open, bougie.close)
            >= max(precedente.open, precedente.close))


def retournement_m1(call: bool, bougie, precedente) -> bool:
    """La bougie va dans le sens du trade ET casse l'extrême de la
    précédente : au-dessus de son plus haut pour un achat, sous son plus bas
    pour une vente."""
    if call:
        return bougie.close > bougie.open and bougie.close > precedente.high
    return bougie.close < bougie.open and bougie.close < precedente.low


def mode_apprentissage() -> str:
    """`APPRENTISSAGE` : actif (défaut), observation ou inactif."""
    import os
    mode = os.environ.get("APPRENTISSAGE", "actif").strip().lower() or "actif"
    if mode not in ("actif", "observation", "inactif"):
        log.warning("APPRENTISSAGE=%r inconnu : « actif » retenu.", mode)
        return "actif"
    return mode


class CoursePlanDemo:
    """Fait tourner le plan sur les signaux de `ZoneH1`, en démo."""

    def __init__(self, lecteur: MarketReader, courtier: CourtierDemo,
                 journal: JournalExecution, plan: PlanCapital,
                 paires: tuple[str, ...], strategie: ZoneH1 | None = None,
                 mode_univers: str = UNIVERS_EPINGLEES, alerter=None,
                 paires_collectees: tuple[str, ...] | None = None):
        self.lecteur = lecteur
        self.courtier = courtier
        self.journal = journal
        self.paires = paires
        # Ce que NOTRE BASE contient, qui n'est pas ce que l'on trade. Toute
        # paire d'ici est lue localement — instantanément et toujours fraîche —
        # au lieu d'être demandée au broker pour 27 secondes. Par défaut les
        # deux listes coïncident : c'était le cas jusqu'ici, et c'est ce qui
        # rendait le couplage invisible.
        self.paires_collectees = tuple(
            paires_collectees if paires_collectees is not None else paires)
        self.strategie = strategie or ZoneH1()
        #: Prévenir l'opérateur. Une course qui tourne dix jours sans rien
        #: dire oblige à interroger `/etat` au hasard : on découvre un
        #: réancrage trois jours après, ou jamais.
        self._alerter = alerter
        #: L'alerte « mise relevée au minimum » n'est donnée qu'une fois.
        self._mise_minimale_signalee = False
        #: Le bail de la course (`hosting/bail.py`), posé par le service : sans
        #: lui, aucun ordre ne part. `None` hors production (tests, outils).
        self.bail = None
        #: La règle du recalage jouée en démo à côté (`live/recalage.py`),
        #: posée par `_assembler`. Elle partage le courtier et ce fil, pas le
        #: journal : ses ordres restent hors du plan.
        self.recalage = None
        self._alerte_bail_ts = 0.0
        self._alerte_jumeaux_ts = 0.0
        #: Appelé quand un état doit être figé sans attendre la fin du tour.
        #: Posé par `fabriquer_course`, qui seul connaît la connexion.
        self._sauver = None
        #: `ordre_permis(session_entamee)` : un ordre peut-il partir ? Branché
        #: par le superviseur (`hosting.course`), qui porte l'arrêt demandé.
        self.ordre_permis = lambda session_entamee: True
        if mode_univers not in (UNIVERS_EPINGLEES, UNIVERS_PLAFOND):
            raise BotError(
                f"mode_univers inconnu : {mode_univers!r}. Attendu "
                f"{UNIVERS_EPINGLEES!r} (les paires pré-inscrites) ou "
                f"{UNIVERS_PLAFOND!r} (tous les actifs au maximum).")
        self.mode_univers = mode_univers
        self.etat = Etat(plan=plan, solde=plan.capital_initial)
        self.etat.ouvrir_la_journee()
        # Ne vaut que pour une course NEUVE : `fabriquer_course` remplace
        # l'état par celui de la base juste après, et n'en repose une que si
        # l'état rechargé n'en avait pas.
        self.etat.demarre_ts = int(time.time())
        self._univers: list[str] | None = None
        self._univers_ts = 0
        self._inconnus_ts = float("-inf")
        self._reels: dict[str, tuple[int, int]] = {}
        self._reels_ts = float("-inf")
        #: « actif » : les leçons écartent ; « observation » : elles ne font
        #: que compter ce qu'elles auraient écarté ; « inactif » : rien.
        self.mode_apprentissage = mode_apprentissage()
        self.seuil_contre_heure = seuil_contre_heure()
        self.pas_max = pas_max_de_la_martingale()
        #: Trading seul : une journée par jour UTC, sans planning à suivre.
        self.mode_trading = False
        #: Les campagnes précédentes de la même stratégie, relues pour les
        #: taux de réussite par paire : un nouveau réglage ouvre une campagne
        #: neuve, il ne doit pas effacer ce que les ordres réels ont appris.
        self.campagnes_precedentes: tuple[str, ...] = ()
        import os
        self.ecarter_les_perdantes = (
            os.environ.get("PAIRES_PERDANTES", "1").strip() != "0")
        #: Contexte du signal en main, et (paire, sens, contexte, issue) de
        #: chaque pas de la session : c'est ce que l'autopsie examine.
        self._contexte_du_signal: dict = {}
        self._pas_de_la_session: list[tuple[str, str, dict, str]] = []
        self._rotation = 0
        #: Rotation des paires COLLECTÉES, distincte de celle des payantes.
        #: Les deux files n'avancent pas au même rythme — les payantes d'une
        #: par passage, les gratuites toutes — et un compteur partagé aurait
        #: fait tourner l'une au rythme de l'autre.
        self._rotation_gratuites = 0
        #: La journée UTC que la course croit être en cours. 0 = pas encore
        #: établie ; le premier passage la pose sans rien déclencher.
        self.jour_utc_courant = 0
        #: Les bougies des paires collectées, gardées d'un passage à l'autre :
        #: seul ce qui est nouveau est relu. Voir `_rafraichir_le_cache`.
        self._cache_bougies: dict[str, list[Candle]] = {}
        self._cache_fin: int | None = None
        #: Secondes entre la clôture d'une bougie et son évaluation, puis
        #: entre la clôture et le clic : les deux délais que la vitesse de
        #: la course doit réduire. Les derniers seulement — c'est une jauge.
        self.delais_evaluation: deque[float] = deque(maxlen=200)
        self.delais_clic: deque[float] = deque(maxlen=50)
        self._fin_bougie_du_signal: int | None = None
        #: Posée par `/reprendre` (autre thread), traitée par CE thread au
        #: passage suivant : l'état de la course n'est touché que d'ici.
        #: `0` = reprendre la session suspendue telle qu'elle était.
        self.demande_reprise: int | None = None
        #: L'écart à ajouter au capital de départ, demandé par /recaler et
        #: appliqué par le thread de la course, seul à toucher à son état.
        self.demande_recalage: float | None = None
        self._verrou_demandes = threading.Lock()
        #: La pause après deux pertes : les signaux suivis à blanc (paire,
        #: achat ?, prix d'entrée, échéance en s), l'instant du dernier gain à
        #: blanc (ms), le dernier ordre dont la pause a été annoncée, et
        #: l'état de la pause pour /etat.
        self._a_blanc: list[tuple[str, bool, float, int]] = []
        self._gain_a_blanc_ms = 0
        self._pause_annoncee_ms = 0
        self._pause_active = False
        self._pause_verifiee_ts = 0
        #: Le renfort après deux pertes est-il en vigueur ? Tenu par le fil
        #: de la course, lu par /etat (qui ne touche pas au journal).
        self._renfort_actif = False
        #: (instant, marques) du mode strict, recalculées au plus chaque heure.
        self._marques_strictes: tuple[float, tuple[str, ...]] | None = None
        #: Les pertes d'affilée vues par le fil de la course (le palier du
        #: mode strict), et si la dernière lecture du journal a réussi.
        self._pertes_vues = 0
        self._pertes_lues = True
        #: Pourquoi aucun ordre ne part en ce moment, s'il y a une raison.
        self.attente_confirmation: str | None = None
        #: Le dernier ordre pour lequel un silence a déjà été signalé.
        self._silence_signale_depuis: int | None = None
        #: Confirmation M1 : « suivante », « meme » ou « 0 ». La prise de
        #: liquidité porte déjà son retournement : on ne la confirme pas
        #: deux fois.
        deja_retournee = getattr(self.strategie, "name", "").startswith(
            "prise_de_liquidite")
        self.confirmation_m1 = ("0" if deja_retournee
                                else mode_confirmation_m1())
        #: En mode strict, l'ordre attend-il une englobante M1 ? Pour la même
        #: raison, pas celui d'une prise de liquidité.
        self.englobante_en_strict = not deja_retournee
        #: `CRITERES` : critères de validation exigés (voir `CRITERES`).
        self.criteres_exiges = criteres_exiges()
        #: Paires que l'utilisateur a retirées de la course.
        self.paires_exclues = paires_exclues()
        #: `ELAN_30M_MAX` : pas d'entrée quand l'élan des 30 dernières
        #: minutes va contre le trade au-delà de ce nombre d'amplitudes M1.
        self.elan_30m_max = elan_30m_max()
        #: `DISTANCE_ENTREE_MAX` : pas d'entrée plus loin de la zone que ce
        #: nombre d'amplitudes M1 (entrée tardive).
        self.distance_entree_max = distance_entree_max()
        #: `VAGUES_MIN` : n'entrer que si les dernières vagues du ZigZag
        #: durent au moins ce nombre de minutes (0 = pas de filtre).
        self.vagues_min_minutes = vagues_min_minutes()
        #: Les filtres de qualité (`/filtres qualite`, posés par la
        #: configuration) : pas d'entrée sur une bougie d'au moins ce
        #: multiple de la médiane des 15 précédentes, ni quand le mouvement
        #: de l'heure dans le sens du trade atteint ce seuil. None : coupé.
        self.taille_bougie_max: float | None = None
        self.mouvement_heure_max: float | None = None
        #: Signaux en attente de leur bougie de confirmation, par paire.
        self._en_attente: dict[str, tuple] = {}
        #: Le dernier signal confirmé l'a-t-il été par une englobante du
        #: mode strict (`STRICT_ENGLOBANTE_BOUGIES`) ?
        self._entree_englobante = False
        #: La bougie du signal initial quand une confirmation l'a joué plus
        #: tard (le « marché coincé » se mesure sur elle, comme au rejeu).
        self._bougie_du_signal = None
        #: Les bougies vues au signal joué, pour l'image de l'ordre.
        self._bougies_du_signal: list = []
        #: Pour l'image : le début de chaque contact avec la zone, et le
        #: niveau à atteindre (la résistance d'un achat, le support d'une
        #: vente).
        self._contacts_du_signal: list[int] = []
        self._objectif_du_signal: float | None = None
        self._ancien_du_signal: AncienNiveau | None = None
        self._amplitude_du_signal = 0.0
        #: Les contacts des ordres passés, relus pour /series et /strict.
        self._contacts_relus: dict[int, dict] = {}
        #: `(png, légende) -> None`, posé par le service : l'image de chaque
        #: ordre, envoyée sur Telegram.
        self._envoyer_image = None
        # ⚠ L'ABONNEMENT N'EST PAS FACULTATIF, ET PLUS DANS AUCUN MODE.
        #
        # Les bougies des paires collectées viennent de la base, mais
        # `placer()` a besoin du dernier PRIX, que le broker ne sert que sur
        # un actif souscrit. Sans cet abonnement, l'ordre échoue sur « aucun
        # tick disponible » — au moment de trader, pas avant.
        #
        # La condition portait sur le mode, et c'était juste tant que le mode
        # décidait de la source : en mode plafond, l'abonnement se faisait
        # tout seul puisque demander un historique change déjà d'actif.
        # Depuis que la source dépend de la PAIRE et non du mode, une paire
        # épinglée n'est plus jamais demandée au broker — donc plus jamais
        # souscrite — et c'est précisément celle sur laquelle on tradera le
        # plus souvent.
        #
        # Quatre abonnements tiennent : c'est ce que le mode épinglées faisait
        # déjà. C'est huit changements CONCURRENTS qui avaient fermé le
        # socket, et le budget d'une paire par passage les exclut désormais.
        #
        # ⚠ AU MIEUX, ET SURTOUT PAS EN LEVANT. `suivre()` refuse un actif qui
        # n'envoie aucun tick en 20 s, et ce refus est JUSTE avant un ordre :
        # on ne mise pas sur un prix inconnu. Au démarrage il est destructeur.
        #
        # Une paire FERMÉE n'envoie légitimement aucun tick. AUDCAD_otc était
        # fermée, la construction a levé, le superviseur a reconstruit, la
        # construction a levé encore — cinq fois, puis course ABANDONNÉE. Une
        # paire hors séance a donc arrêté tout le plan, et les cinq autres
        # étaient parfaitement tradables.
        #
        # La garantie reste où elle compte : `placer()` lit le prix et lève si
        # le tampon est vide. Un actif non souscrit fait échouer SON ordre, pas
        # la course — et trois échecs le mettent en quarantaine.
        self._non_souscrites: set[str] = set()
        for p in paires:
            self._suivre_au_mieux(p)

    # --- le signal ---------------------------------------------------------

    def _suivre_au_mieux(self, paire: str) -> bool:
        """S'abonne si possible, note l'échec sinon. Ne lève jamais."""
        try:
            self.courtier.suivre(paire)
        except BotError as erreur:
            self._non_souscrites.add(paire)
            log.warning(
                "Abonnement à %s impossible (%s). La course continue sans "
                "elle et réessaiera avant d'y passer un ordre.", paire, erreur)
            return False
        self._non_souscrites.discard(paire)
        return True

    def bougies_collectees(self, paire: str, n: int) -> list[Candle]:
        """Les bougies de NOTRE base — seulement pour les paires collectées.

        C'est de nouveau la source de décision sur ces paires-là, et pour une
        raison qui se chiffre : la lire coûte une requête locale, quand
        demander la même chose au broker coûte 27 secondes (voir
        `PAIRES_MAX_PAR_PASSAGE`). À ce prix, les paires collectées sont les
        seules qu'on puisse évaluer À CHAQUE bougie.

        C'est aussi la source du backtest : sur ces paires, le direct
        redevient comparable à l'hypothèse pré-inscrite.

        Lues dans le cache que `_rafraichir_le_cache` tient à jour.
        """
        if paire not in self._cache_bougies:
            self._rafraichir_le_cache()
        if self._cache_fin is None:
            return []
        # La même fenêtre que la requête d'origine, [fin - n min, fin] :
        # la stratégie doit voir exactement les bougies qu'elle voyait.
        plancher = self._cache_fin - n * 60
        return [b for b in self._cache_bougies.get(paire, ())
                if b.complete and b.ts_sec >= plancher]

    def _rafraichir_le_cache(self) -> None:
        """Relit les bougies des paires collectées — seulement les nouvelles.

        ⚠ C'ÉTAIT L'ESSENTIEL DU TEMPS D'UN PASSAGE. Chaque paire coûtait deux
        requêtes à la base distante — le dernier horodatage, puis ses 300
        dernières bougies — à chaque passage, même quand rien n'avait changé :
        une vingtaine d'allers-retours et 3 000 lignes pour dix paires. On
        relit désormais toutes les paires en UNE requête, depuis la dernière
        bougie connue.

        Les dernières minutes sont relues quand même (`RECOUVREMENT_CACHE_SEC`)
        : une bougie écrite incomplète à une coupure peut être réécrite.
        """
        paires = self.paires_collectees
        n = self.strategie.p.lookback
        if self._cache_fin is None:
            fin = self.lecteur.last_candle_ts_sec()
            if fin is None:
                return
            depuis = fin - n * 60
        else:
            depuis = self._cache_fin - RECOUVREMENT_CACHE_SEC
        try:
            fraiches = self.lecteur.candles_de(paires, 60, depuis)
        except BotError as erreur:
            # Une ligne illisible écartait autrefois UNE paire ; lue en bloc,
            # elle ne doit pas priver toutes les autres de leurs bougies.
            log.warning("Bougies collectées illisibles, cache conservé : %s",
                        erreur)
            return
        for paire in paires:
            gardees = [b for b in self._cache_bougies.get(paire, ())
                       if b.ts_sec < depuis]
            self._cache_bougies[paire] = gardees + fraiches.get(paire, [])
        fin = max((c[-1].ts_sec for c in self._cache_bougies.values() if c),
                  default=self._cache_fin)
        if fin is None:
            return
        self._cache_fin = fin
        plancher = fin - n * 60
        for paire, bougies in self._cache_bougies.items():
            if bougies and bougies[0].ts_sec < plancher:
                self._cache_bougies[paire] = [
                    b for b in bougies if b.ts_sec >= plancher]

    def _bougies_de(self, paire: str) -> list[Candle]:
        """La source dépend du MODE, et ce n'est pas un détail.

        La source ne dépend plus du MODE mais de la PAIRE, et c'est la
        correction : une paire que nous collectons est lue dans notre base,
        même quand l'univers est ouvert à tous les actifs au plafond.
        Instantané, même source que le backtest, aucun risque de blocage.

        Pour les autres, il n'y a pas le choix : on ne les collecte pas, seul
        le broker a leur historique. On y perd la comparabilité avec le
        backtest, on hérite d'une fonction de bibliothèque qui boucle sans
        limite — bornée dans `CourtierDemo` — et l'on paie 27 secondes. D'où
        le budget strict de `PAIRES_MAX_PAR_PASSAGE`.
        """
        if paire in self.paires_collectees:
            return self.bougies_collectees(paire, self.strategie.p.lookback)
        return self.courtier.bougies(paire, self.strategie.p.lookback)

    def univers(self) -> list[str]:
        """TOUS les actifs ouverts qui paient le maximum, pas seulement les
        paires épinglées.

        ⚠ Les quatre épinglées sont une décision de COLLECTE. S'y limiter pour
        chercher des signaux réduirait le champ à une poignée d'actifs alors
        que la plateforme en cote près de deux cents, dont plusieurs dizaines
        au plafond à tout instant — et à la moitié du temps une seule des
        quatre est éligible.

        Le catalogue est relu périodiquement et non à chaque passage : les
        payouts bougent en minutes, pas en secondes, et le relire vingt fois
        par minute n'apprendrait rien.
        """
        maintenant = int(time.time())
        if (self._univers is None
                or maintenant - self._univers_ts >= RAFRAICHIR_UNIVERS_SEC):
            try:
                au_plafond_ = self.courtier.paires_au_plafond()
            except BotError as erreur:
                log.warning("Catalogue des paires indisponible : %s", erreur)
                return self._univers or []
            if self.mode_univers == UNIVERS_EPINGLEES:
                # L'intersection, et pas les épinglées telles quelles : une
                # paire épinglée qui ne paie pas le maximum reste écartée.
                self._univers = [p for p in self.paires if p in au_plafond_]
            else:
                self._univers = au_plafond_
            self._univers_ts = maintenant
            self.etat.univers_taille = len(self._univers)
            self.etat.noter_plafond(len(self._univers))
        return self._univers

    def chercher_un_signal(self):
        """Le premier signal frais parmi les actifs au plafond, ou `None`.

        Les actifs sont parcourus en ROTATION et non toujours dans le même
        ordre : sans cela, les premiers de la liste monopoliseraient les
        signaux et les derniers ne seraient jamais examinés quand le plafond
        de paires par passage est atteint.
        """
        maintenant = int(time.time())
        candidats = self.univers()
        self._rafraichir_le_cache()
        # Les paires écartées sortent de la course. Filtrer ICI plutôt que
        # dans `univers()` garde le catalogue des payouts intact :
        # `univers_taille` doit continuer à dire combien d'actifs paient le
        # maximum, pas combien on accepte de jouer.
        #
        # Ce filtre ÉCONOMISE le balayage ; ce n'est pas lui qui garantit la
        # règle. La garantie est dans `tour()`, parce qu'une garde posée dans
        # la recherche de signal disparaît dès qu'on remplace cette recherche.
        if self.etat.quarantaine:
            candidats = [p for p in candidats
                         if p not in self.etat.quarantaine]
        if self.paires_exclues:
            candidats = [p for p in candidats if p not in self.paires_exclues]
        # Pendant une session, l'actif du pas précédent ne peut pas porter le
        # pas suivant. L'écarter ICI laisse la recherche trouver un signal sur
        # un autre actif dans le même passage, au lieu de s'arrêter sur un
        # signal que `tour()` refuserait. La garantie, elle, reste dans `tour()`.
        session = self.etat.session
        if (session is not None and session.pas_joues
                and self.etat.dernier_trade is not None):
            candidats = [p for p in candidats
                         if p != self.etat.dernier_trade[0]]
        if not candidats:
            return None

        # ⚠ DEUX FILES, PARCE QUE LES DEUX N'ONT PAS LE MÊME PRIX.
        #
        # Les paires que nous collectons sont lues dans notre base : gratuites
        # et toujours fraîches, on les passe TOUTES à chaque passage. Les
        # autres coûtent 27 secondes de broker chacune, et seul ce qui tient
        # dans le budget est examiné — en rotation, pour que les dernières de
        # la liste ne soient pas condamnées à ne jamais être vues.
        gratuites = [p for p in candidats if p in self.paires_collectees]
        payantes = [p for p in candidats
                    if p not in self.paires_collectees]

        # ⚠ LES GRATUITES TOURNENT AUSSI, ET CE N'EST PAS UN DÉTAIL DE STYLE.
        #
        # Elles étaient parcourues toujours dans le même ordre — celui de
        # `PAIRES_FIXES` — et la recherche rend le PREMIER signal trouvé. La
        # première de la liste emportait donc chaque égalité, et la troisième
        # ne passait que si les deux d'avant n'avaient rien.
        #
        # Mesuré : GBPAUD_otc est troisième et n'a jamais reçu un seul ordre,
        # alors qu'elle est au plafond 35 % du temps. Pire, la première était
        # EURUSD_otc — la plus prolixe (22,3 signaux/jour) ET la moins précise
        # des quatre (44,1 %, sous le seuil de rentabilité). L'ordre fixe
        # maximisait donc la part de la pire paire.
        #
        # Une rotation ne crée aucun signal : elle répartit ceux qui existent.
        # C'est sans effet sur le débit, et c'est tout l'effet sur la précision.
        if gratuites:
            depart = self._rotation_gratuites % len(gratuites)
            gratuites = gratuites[depart:] + gratuites[:depart]
            self._rotation_gratuites += 1
        if payantes:
            depart = self._rotation % len(payantes)
            payantes = payantes[depart:] + payantes[:depart]
        self.etat.paires_gratuites = len(gratuites)

        examinees = 0
        sans_historique = 0
        hors_calibration = 0
        retenus: list[tuple] = []
        ecartees = []
        for paire in gratuites + payantes:
            payante = paire not in self.paires
            if payante and examinees >= PAIRES_MAX_PAR_PASSAGE:
                break
            perdante = self._paire_perdante(paire)
            if perdante:
                ecartees.append(paire)
                if payante:
                    continue          # inutile de payer le broker pour elle
            try:
                bougies = self._bougies_de(paire)
            except BotError as erreur:
                log.debug("Historique indisponible sur %s : %s", paire, erreur)
                continue
            if payante:
                self._rotation += 1
                examinees += 1
                # Le broker n'aime pas qu'on enchaîne les changements
                # d'actif : huit abonnements simultanés lui avaient fait
                # fermer le socket. Une paire lue dans notre base ne lui
                # demande rien, et n'a donc rien à attendre.
                time.sleep(DELAI_ENTRE_ACTIFS_SEC)
            if len(bougies) < 2 * self.strategie.p.fenetre_pique + 2:
                # Trop peu d'historique pour même chercher une zone. C'est le
                # cas normal d'une paire fraîchement ajoutée à la collecte,
                # et il dure des heures : il doit se compter, pas se taire.
                sans_historique += 1
                continue
            precedent = self.etat.derniere_bougie.get(paire, 0)
            derniere = bougies[-1]
            if derniere.ts_sec <= precedent:
                continue          # déjà évaluée
            self.etat.derniere_bougie[paire] = derniere.ts_sec
            # ⚠ TOUTES LES BOUGIES NOUVELLES, PAS SEULEMENT LA DERNIÈRE.
            #
            # Un passage ralenti — redémarrage, rejeu du laboratoire qui
            # occupe le processeur — pouvait laisser passer deux bougies
            # d'une paire : seule la dernière était vue, l'autre jamais, et
            # rien ne le disait. Celles qui sont encore fraîches sont
            # rattrapées ; les autres sont comptées comme MANQUÉES.
            if precedent:
                nouvelles = [b for b in bougies[-10:] if b.ts_sec > precedent]
            else:
                nouvelles = [derniere]
            fraiches = [b for b in nouvelles
                        if maintenant - (b.ts_sec + 60) <= FRAICHEUR_MAX_SEC]
            if precedent and maintenant - precedent < 600 and \
                    len(nouvelles) > len(fraiches):
                self.etat.noter("manquees", len(nouvelles) - len(fraiches))
            if perdante:
                self.etat.noter("paire_perdante", len(fraiches))
                continue
            if not self._dans_sa_plage_de_calibration(paire, bougies):
                hors_calibration += 1
                self.etat.noter("hors_calibration", len(fraiches))
                continue
            self.etat.bougies_evaluees += len(nouvelles)
            self.etat.derniere_evaluation_ts = maintenant
            # La bougie close à ts_sec couvre [ts_sec, ts_sec+60[. Le signal
            # est donc daté de sa FIN, et c'est de là qu'on compte la
            # fraîcheur — pas de son début.
            #
            # ⚠ Une bougie jetée ICI n'a JAMAIS vu la stratégie, alors
            # qu'elle vient d'être comptée « évaluée » juste au-dessus. Le
            # compteur annonçait donc 810 quand la stratégie en avait vu une
            # poignée — et l'on cherchait le défaut dans la stratégie.
            self.etat.bougies_perimees += len(nouvelles) - len(fraiches)
            retenu_de_la_paire = None
            for bougie in fraiches:
                k = len(bougies) - 1
                while bougies[k].ts_sec != bougie.ts_sec:
                    k -= 1
                retenu = self._evaluer_une_bougie(paire, bougies[:k + 1])
                if retenu is not None:
                    retenu_de_la_paire = retenu
            if retenu_de_la_paire is not None:
                retenus.append(retenu_de_la_paire)
        self.etat.paires_sans_historique = sans_historique
        self.etat.paires_hors_calibration = hors_calibration
        self.etat.paires_perdantes = sorted(ecartees)
        if not retenus:
            return None
        retenus = self._lire_le_marche(self._renforcer_apres_pertes(retenus))
        if not retenus:
            return None
        # ⚠ LA MEILLEURE PAIRE D'ABORD, pas la première trouvée.
        #
        # Demandé par l'utilisateur : « les paires en priorité par ordre
        # gagné ». Quand plusieurs paires signalent au même passage, on ne
        # peut en jouer qu'une — un seul ordre à la fois. La première
        # trouvée l'emportait, selon la rotation ; c'est désormais celle
        # qui gagne le plus souvent sur le rejeu. Le tri est STABLE : à
        # priorité égale (pas encore de rejeu), la rotation décide comme
        # avant.
        retenus.sort(key=lambda r: -self.priorite(r[0].pair))
        signal, ctx, fin, bougies = retenus[0]
        self._bougies_du_signal = list(bougies[-CONTACT_VISIBLE_MIN:])
        self._lire_les_niveaux(signal, bougies)
        if len(retenus) > 1:
            log.info("%d signaux au même passage : %s retenue (priorité "
                     "%.0f %%), %s laissée(s).", len(retenus), signal.pair,
                     100 * self.priorite(signal.pair),
                     ", ".join(r[0].pair for r in retenus[1:]))
        self._contexte_du_signal = ctx
        self._fin_bougie_du_signal = fin
        return signal

    def _lire_les_niveaux(self, signal, bougies) -> None:
        """Pour l'image de l'ordre : les contacts avec la zone, le niveau que
        le dernier mouvement vient de créer et celui d'avant. Jamais bloquant :
        sans eux, l'image part quand même."""
        self._contacts_du_signal, self._objectif_du_signal = [], None
        self._ancien_du_signal, self._amplitude_du_signal = None, 0.0
        niveau = (signal.features or {}).get("niveau")
        if not niveau:
            return
        try:
            call = signal.direction is Direction.CALL
            vue = list(bougies[-FENETRE:])
            amplitude = sum(b.high - b.low for b in vue[-60:]) \
                / len(vue[-60:]) or 1e-12
            liste = contacts(vue, call, float(niveau), amplitude)
            self._contacts_du_signal = [vue[c.debut].ts_sec for c in liste]
            objectif = niveau_a_atteindre(vue, call, liste, amplitude)
            self._objectif_du_signal = objectif
            self._ancien_du_signal = ancien_niveau(
                vue, call, vue[-1].close if objectif is None else objectif,
                amplitude)
            self._amplitude_du_signal = amplitude
        except Exception:                        # noqa: BLE001
            log.warning("Niveaux de l'image illisibles", exc_info=True)

    def _evaluer_une_bougie(self, paire: str, bougies):
        """La stratégie et ses filtres sur la fenêtre finissant à
        `bougies[-1]`. Rend (signal, contexte, fin, bougies) ou `None`."""
        derniere = bougies[-1]
        # Après le filtre de fraîcheur : une bougie vieille de deux jours
        # parce que la collecte est arrêtée ne dit rien de la vitesse de la
        # course, et noyait la mesure (« 174 540 s »).
        self.delais_evaluation.append(time.time() - (derniere.ts_sec + 60))
        self.etat.noter("vues")
        vue = SequenceMarketView(paire, bougies)
        signal = self.strategie.on_bar(vue)
        if signal is not None:
            self.etat.noter("signaux")
        signal = self._confirmer_en_m1(paire, signal, bougies, vue)
        if signal is None:
            return None
        # Compté AVANT la revérification du payout : sans cela, un signal
        # écarté pour cause de payout retombé est indiscernable d'un signal
        # jamais produit, et les deux appellent des gestes opposés.
        self.etat.signaux_bruts += 1
        # Le payout est revérifié À L'INSTANT DU SIGNAL. Le catalogue peut
        # dater de quelques minutes, et entrer sur un payout périmé est
        # exactement ce que le filtre existe pour empêcher.
        if not self._payout_au_maximum(paire):
            self.etat.noter("payout")
            return None
        ctx = contexte_du_signal(
            bougies, signal.direction is Direction.CALL, signal.features)
        # L'englobante, mesurée sur chaque ordre (observation, 27/12) ; et
        # l'entrée du mode strict, quand c'est elle qui a confirmé.
        if len(bougies) >= 2:
            ctx["englobante_m1"] = float(englobante_m1(
                signal.direction is Direction.CALL, derniere, bougies[-2]))
        if self._entree_englobante:
            ctx["entree_englobante"] = 1.0
        # En observation (27/12, vidéos) : le « marché coincé » sur les 4
        # bougies finissant à celle du signal initial ; jamais appliqué.
        fin = (self._bougie_du_signal or derniere).ts_sec
        coince = marche_coince([b for b in bougies if b.ts_sec <= fin])
        if coince is not None:
            ctx["marche_coince"] = coince
        tendance, rejet = lecture_du_marche(
            bougies, signal.direction is Direction.CALL)
        ctx["tendance_contraire"] = float(tendance)
        ctx["niveau_casse_rejete"] = float(rejet)
        if self._contre_l_heure_en_cours(paire, signal, ctx):
            if "contre_heure" in FILTRES_MARQUES:
                ctx["marque_contre_heure"] = 1.0
                self.etat.noter("contre_heure_marque")
            else:
                self.etat.noter("contre_heure")
                return None
        if FILTRES_MARQUES:
            ctx["marquage"] = 1.0
        for nom, repere in REGIME_DES_MARQUES.items():
            if nom in FILTRES_MARQUES:
                ctx[repere] = 1.0
        if int(ctx.get("heure_utc", -1)) in HEURES_EVITEES_UTC:
            if "heure_evitee" in FILTRES_MARQUES:
                ctx["marque_heure_evitee"] = 1.0
                self.etat.noter("heure_evitee_marque")
            else:
                self.etat.noter("heure_evitee")
                return None
        if NIVEAUX_EVIDENTS_EVITES:
            motif = self._niveau_evident(paire, signal, bougies[-1])
            if motif:
                if "niveau_evident" in FILTRES_MARQUES:
                    ctx["marque_niveau_evident"] = 1.0
                    self.etat.noter("niveau_evident_marque")
                    log.info("%s %s marqué, joué quand même : %s.", paire,
                             signal.direction.name, motif)
                else:
                    self.etat.noter("niveau_evident")
                    log.info("%s %s écarté : %s.", paire,
                             signal.direction.name, motif)
                    return None
        bande = ctx.get("position_bande")
        if PRIX_ETIRE_MAX is not None and bande is not None                 and bande > PRIX_ETIRE_MAX:
            if "prix_pas_etire" in FILTRES_MARQUES:
                ctx["marque_prix_pas_etire"] = 1.0
                self.etat.noter("prix_pas_etire_marque")
            else:
                self.etat.noter("prix_pas_etire")
                return None
        if self._ecarte_par_une_lecon(paire, signal, ctx):
            if "lecon" in FILTRES_MARQUES:
                ctx["marque_lecon"] = 1.0
                self.etat.noter("lecon_marque")
            else:
                self.etat.noter("lecon")
                return None
        if self.elan_30m_max is not None and \
                ctx.get("elan_30m", 0.0) < -self.elan_30m_max:
            self.etat.noter("elan_contre")
            return None
        if self.distance_entree_max is not None and \
                ctx.get("distance_niveau", 0.0) > self.distance_entree_max:
            self.etat.noter("entree_tardive")
            return None
        if self.taille_bougie_max is not None and \
                ctx.get("taille_bougie", 0.0) >= self.taille_bougie_max:
            self.etat.noter("bougie_excessive")
            log.info("%s %s écarté : bougie d'entrée %.2f fois la médiane "
                     "(seuil %.2f).", paire, signal.direction.name,
                     ctx["taille_bougie"], self.taille_bougie_max)
            return None
        if self.mouvement_heure_max is not None and \
                ctx.get("mouvement_heure") is not None and \
                ctx["mouvement_heure"] >= self.mouvement_heure_max:
            self.etat.noter("heure_consommee")
            log.info("%s %s écarté : l'heure va déjà dans le sens du trade "
                     "(%+.2f amplitudes).", paire, signal.direction.name,
                     ctx["mouvement_heure"])
            return None
        if BOUGIE_ENTREE_EXCLUE is not None:
            taille = ctx.get("taille_bougie")
            if taille is not None and \
                    BOUGIE_ENTREE_EXCLUE[0] <= taille < BOUGIE_ENTREE_EXCLUE[1]:
                if "bougie_moyenne" in FILTRES_MARQUES:
                    ctx["marque_bougie_moyenne"] = 1.0
                    self.etat.noter("bougie_moyenne_marque")
                    log.info("%s %s marqué (F1), joué quand même : bougie "
                             "d'entrée %.2f fois la médiane.", paire,
                             signal.direction.name, taille)
                else:
                    self.etat.noter("bougie_moyenne")
                    log.info("%s %s écarté (F1) : bougie d'entrée %.2f fois "
                             "la médiane.", paire, signal.direction.name,
                             taille)
                    return None
        if VAGUES_MAX_MINUTES is not None:
            from maxprofit.strategies.zones_zigzag import rythme_minutes
            rythme = rythme_minutes(bougies)
            if rythme is not None:
                ctx["rythme_zigzag"] = round(rythme, 1)
                if rythme >= VAGUES_MAX_MINUTES:
                    if "vagues_longues" in FILTRES_MARQUES:
                        ctx["marque_vagues_longues"] = 1.0
                        self.etat.noter("vagues_longues_marque")
                        log.info("%s %s marqué (F3), joué quand même : "
                                 "vagues du ZigZag de %.0f min.", paire,
                                 signal.direction.name, rythme)
                    else:
                        self.etat.noter("vagues_longues")
                        log.info("%s %s écarté (F3) : vagues du ZigZag de "
                                 "%.0f min.", paire, signal.direction.name,
                                 rythme)
                        return None
        # Les critères de validation sont MESURÉS sur chaque signal, exigés
        # ou non : ils partent avec l'ordre dans son contexte, et /bilan
        # compare sur de vrais ordres ceux qui les remplissaient et les
        # autres (demandé le 2026-10-03 : « regarder le 8e de près »).
        try:
            from maxprofit.strategies.criteres import criteres
            ctx.update(criteres(bougies, signal.direction is Direction.CALL,
                                (signal.features or {}).get("niveau")))
        except Exception:                        # noqa: BLE001
            log.debug("Critères non mesurés", exc_info=True)
        # Qui a la main à l'arrivée sur la zone (30/11) : MESURÉ et enregistré
        # avec l'ordre, jamais exigé — voir `strategies/force_des_camps.py`.
        try:
            from maxprofit.strategies.force_des_camps import force_a_l_arrivee
            ctx.update(force_a_l_arrivee(
                bougies, signal.direction is Direction.CALL))
        except Exception:                        # noqa: BLE001
            log.debug("Force des camps non mesurée", exc_info=True)
        # Piège mesuré le 02/12 (44,2 % au rejeu récent) : marqué, joué.
        if ctx.get("essoufflement_adverse") == 1.0                 and "essoufflement_adverse" in FILTRES_MARQUES:
            ctx["marque_essoufflement_adverse"] = 1.0
            self.etat.noter("essoufflement_adverse_marque")
        # L'ATR en % du prix, celui du rejeu (EXP-002) : MESURÉ, jamais exigé.
        try:
            from maxprofit.apprentissage.indicateurs import \
                indicateurs_a_l_entree
            atr = indicateurs_a_l_entree(
                bougies, len(bougies) - 1,
                signal.direction is Direction.CALL).get("atr_pct")
            if atr is not None:
                ctx["atr_pct"] = atr
        except Exception:                        # noqa: BLE001
            log.debug("ATR non mesuré", exc_info=True)
        # Les trois pistes de /experiences (03/12) : marquées, jouées.
        for nom in ("serie_etiree", "marche_hache", "atr_eleve"):
            if nom in FILTRES_MARQUES and marque(nom, ctx):
                ctx["marque_" + nom] = 1.0
                self.etat.noter(nom + "_marque")
        if self.criteres_exiges:
            refuse = criteres_refuses(self.criteres_exiges, ctx)
            if refuse:
                self.etat.noter("critere_" + refuse)
                return None
        if self.vagues_min_minutes:
            from maxprofit.strategies.zones_zigzag import rythme_minutes
            rythme = rythme_minutes(bougies)
            if rythme is None or rythme < self.vagues_min_minutes:
                self.etat.noter("vagues_courtes")
                return None
        self.etat.noter("retenus")
        self.etat.signaux_trouves += 1
        return signal, ctx, derniere.ts_sec + 60, bougies

    def _niveau_evident(self, paire: str, signal, derniere) -> str | None:
        """Le motif d'écart si le signal tombe sur un niveau évident. Une
        lecture impossible n'écarte rien : le filtre ne doit jamais couper la
        course à lui seul."""
        from maxprofit.strategies.niveaux_evidents import niveau_evident
        try:
            fin = derniere.ts_sec + 60
            jour = [b for b in self.lecteur.candles(paire, 60, fin - 86400, fin)
                    if b.complete]
            return niveau_evident(jour, (signal.features or {}).get("niveau"),
                                  signal.direction is Direction.CALL)
        except Exception:                        # noqa: BLE001
            log.debug("Niveaux évidents illisibles pour %s", paire,
                      exc_info=True)
            return None

    def _confirmer_en_m1(self, paire: str, signal, bougies, vue):
        """La confirmation M1 demandée le 2026-10-02 : « la stratégie de
        base, plus une confirmation en M1 ».

        - « suivante » (défaut) : le signal de ZoneH1 est mis EN ATTENTE ;
          il n'est joué qu'à la clôture de la bougie suivante, et seulement
          si elle va dans le sens du trade ET clôture au-delà de l'extrême
          de la bougie du signal (au-dessus de son plus haut pour un achat,
          sous son plus bas pour une vente). Sinon, il est abandonné.
        - « meme » : la bougie du signal doit elle-même aller dans le sens
          du trade et casser l'extrême de la précédente.
        - « 0 » : ZoneH1 seule.

        En mode strict, une englobante M1 remplace le réglage, quel qu'il
        soit (`STRICT_ENGLOBANTE_BOUGIES`).

        Rend le signal à jouer maintenant, ou `None`.
        """
        self._bougie_du_signal = None
        self._entree_englobante = False
        strict = self._attend_une_englobante()
        attente = self._en_attente.pop(paire, None)
        if self.confirmation_m1 == "0" and not strict:
            return signal
        der = bougies[-1]
        if self.confirmation_m1 == "meme" and not strict:
            if signal is None:
                return None
            if len(bougies) >= 2 and retournement_m1(
                    signal.direction is Direction.CALL, der, bougies[-2]):
                self.etat.noter("confirmes")
                return signal
            self.etat.noter("non_confirmes")
            return None
        sortie = None
        if strict:
            fenetre = STRICT_ENGLOBANTE_BOUGIES
        else:
            fenetre = 1 if self.confirmation_m1 == "suivante" \
                else int(self.confirmation_m1)
        if attente is not None:
            initial, bougie_du_signal = attente
            call = initial.direction is Direction.CALL
            ecart = (der.ts_sec - bougie_du_signal.ts_sec) // 60
            if strict:
                confirme = (len(bougies) >= 2
                            and bougies[-2].ts_sec == der.ts_sec - 60
                            and englobante_m1(call, der, bougies[-2]))
            else:
                confirme = retournement_m1(call, der, bougie_du_signal)
            if 1 <= ecart <= fenetre and confirme:
                sortie = replace(initial, decided_at_ms=vue.now_ms,
                                 reason=initial.reason + (
                                     f" ; englobante M1 n°{ecart} après le "
                                     f"signal (mode strict)" if strict else
                                     f" ; confirmé par la bougie M1 n°{ecart}"
                                     f" après le signal"))
                self._entree_englobante = strict
                self._bougie_du_signal = bougie_du_signal
                self.etat.noter("strict_englobante" if strict
                                else "confirmes")
            elif 1 <= ecart < fenetre and signal is None:
                # Encore dans la fenêtre : on attend la bougie suivante.
                self._en_attente[paire] = attente
            else:
                self.etat.noter("strict_sans_englobante" if strict
                                else "non_confirmes")
        if signal is not None and sortie is None:
            if strict and cassure_m1(
                    list(bougies[-FENETRE:]),
                    signal.direction is Direction.CALL) == 1.0:
                self.etat.noter("strict_cassure")
            else:
                self._en_attente[paire] = (signal, der)
        return sortie

    def _attend_une_englobante(self) -> bool:
        """Vrai si l'ordre suivant n'entre que sur une englobante M1 : le mode
        strict est en vigueur, et la stratégie n'a pas déjà attendu son
        retournement."""
        return (self.englobante_en_strict and self._renfort_actif
                and RENFORT_APRES_PERTES is None)

    def _paire_perdante(self, paire: str) -> bool:
        """Vrai si la paire perd de façon PROUVÉE (le ⚠ de /apprentissage).

        Demandé par l'utilisateur, 2026-09-30 : « on perd sur les paires
        qu'on a l'habitude de perdre » — EURGBP_otc, 2 gains sur 7, jouée
        quand même parce que la priorité ne tranchait qu'entre signaux
        simultanés, et qu'elle signalait seule.

        ⚠ PAS SUR L'ESTIMATION PONCTUELLE. Jusqu'au 20/10, une paire était
        écartée dès que sa priorité (rejeu et ordres réels, tempérés vers le
        taux d'ensemble) passait sous 52,1 %. Le taux d'ensemble des entrées
        confirmées étant tombé à 53,7 %, à 1,6 point du seuil, quatre paires
        sur dix y tombaient par le seul hasard, à taux réel identique — dont
        GBPAUD et USDCAD, parmi les plus prolifiques. Mesuré : 2561 bougies
        écartées en 12 h, 0 ordre (« Il ne prend plus de trade »).

        Désormais : borne haute à 95 % sous le seuil, rejeu et ordres réels
        additionnés. Elle revient d'elle-même si le rejeu du lendemain la
        remonte. `PAIRES_PERDANTES=0` désactive.
        """
        if not self.ecarter_les_perdantes:
            return False
        reels = self._ordres_reels_par_paire().get(paire, (0, 0))
        return (self.etat.apprentissage or Apprentissage()).perdante_prouvee(
            paire, reels)

    def priorite(self, paire: str) -> float:
        """Rejeu + ordres réels de la paire (voir `Apprentissage.priorite`).

        Sans aucun des deux, toutes les paires se valent et la rotation
        décide.
        """
        reels = self._ordres_reels_par_paire().get(paire, (0, 0))
        return (self.etat.apprentissage or Apprentissage()).priorite(
            paire, reels)

    def _ordres_reels_par_paire(self) -> dict[str, tuple[int, int]]:
        """(ordres, gagnés) par paire au journal, relu au plus toutes les
        `RELIRE_REELS_SEC` : relire tout le journal à chaque signal coûterait
        pour rien, un ordre ne se dénoue que tous les quarts d'heure."""
        maintenant = time.monotonic()
        if maintenant - self._reels_ts < RELIRE_REELS_SEC:
            return self._reels
        self._reels_ts = maintenant
        try:
            ordres = self.journal.toutes(self.campagnes_precedentes)
        except Exception as erreur:              # noqa: BLE001
            log.debug("Journal illisible pour la priorité : %s", erreur)
            return self._reels
        comptes: dict[str, list[int]] = {}
        for e in ordres:
            if e.accepte and e.resultat in ("win", "loose"):
                c = comptes.setdefault(e.pair, [0, 0])
                c[0] += 1
                c[1] += int(e.resultat == "win")
        self._reels = {p: (n, g) for p, (n, g) in comptes.items()}
        return self._reels

    def _contre_l_heure_en_cours(self, paire: str, signal, ctx) -> bool:
        """Vrai si l'heure en cours va trop fortement contre le trade.

        Voir `SEUIL_CONTRE_HEURE` : ce que la tendance H1 ne voit pas.
        """
        seuil = self.seuil_contre_heure
        mouvement = ctx.get("mouvement_heure")
        if seuil is None or mouvement is None or mouvement >= -seuil:
            return False
        self.etat.signaux_contre_heure += 1
        log.info("%s %s %s : l'heure en cours va contre le trade de %.1f "
                 "amplitudes (au-delà de %.1f).", paire,
                 signal.direction.name,
                 "marqué, joué quand même" if "contre_heure" in
                 FILTRES_MARQUES else "écarté", -mouvement, seuil)
        return True

    def _ecarte_par_une_lecon(self, paire: str, signal, ctx) -> bool:
        """Vrai si une leçon ACTIVE écarte ce signal.

        En mode « observation », la leçon est comptée mais n'écarte rien :
        c'est ainsi qu'on voit ce qu'elle coûterait avant de la laisser
        décider.
        """
        apprentissage = self.etat.apprentissage
        if apprentissage is None or self.mode_apprentissage == "inactif":
            return False
        regle = apprentissage.ecarte(ctx)
        if regle is None:
            return False
        self.etat.signaux_ecartes_lecons += 1
        actif = self.mode_apprentissage == "actif"
        geste = ("(observation)" if not actif else
                 "MARQUÉ" if "lecon" in FILTRES_MARQUES else "ÉCARTÉ")
        log.info("%s %s %s par une leçon : %s", paire,
                 signal.direction.name, geste, regle.tranche.libelle())
        return actif

    def _payout_au_maximum(self, paire: str) -> bool:
        """N'entrer QUE lorsque le broker paie son maximum.

        ⚠ « Payout 92 % » se lit sur le FLUX à 84, pas à 92. Le broker
        applique `min(flux + 8, 92)` — mesuré sur 26 ordres réels et confirmé
        par l'affichage de la plateforme. Filtrer sur `flux >= 92` écarterait
        42 % d'occasions qui paient exactement la même chose.

        Une indisponibilité du payout vaut REFUS. Entrer sans savoir ce qu'on
        sera payé est précisément ce que ce filtre existe pour empêcher.
        """
        try:
            flux = self.courtier.payout(paire)
        except BotError as erreur:
            log.warning("Payout indisponible sur %s : %s", paire, erreur)
            self.etat.payouts_vus[paire] = -1
            return False
        self.etat.payouts_vus[paire] = int(flux)
        if au_plafond(flux):
            return True
        self.etat.paires_ecartees_payout += 1
        log.info("Signal écarté sur %s : payout %d %% (appliqué %d %%), "
                 "le maximum de %d %% demande un flux >= %d %%.",
                 paire, flux, min(flux + 8, PLAFOND_PCT), PLAFOND_PCT,
                 PLAFOND_PCT - 8)
        return False

    # --- la session --------------------------------------------------------

    def rafraichir_le_solde(self) -> None:
        """Le solde du plan vient du JOURNAL DE NOS ORDRES.

        ⚠ Troisième source essayée, et celle-ci est la bonne. Les deux
        précédentes ont échoué pour des raisons opposées :

        - un livre tenu EN MÉMOIRE divergeait du réel dès qu'un ordre se
          perdait — cinq gagnants chez le broker, un solde figé à 250 $ ;
        - le SOLDE BRUT DU BROKER, lui, ne divergeait jamais du compte… mais
          absorbait tout ce qui n'était pas nous. Un trade passé à la main,
          un rechargement, et le plan affichait 241,69 $ quand le compte
          montrait 251,40 $.

        Le journal n'a aucun de ces défauts : il est persisté en base (donc
        il survit aux redémarrages) et il ne contient QUE nos ordres (donc
        rien d'extérieur n'y entre).

            solde = capital_initial + somme des profits journalisés

        Le solde du broker reste lu, mais pour être AFFICHÉ à côté : un écart
        entre les deux signale une activité manuelle sur le compte, et il vaut
        mieux la voir que l'absorber.
        """
        # Une seule ligne demandée à la base, et non tout le journal : relire
        # et décoder chaque ordre (réponse brute du broker comprise) à chaque
        # passage coûtait de plus en plus cher à mesure que la course avance.
        # La règle de calcul est dans `JournalExecution.profits_du_plan`.
        try:
            profits = self.journal.profits_du_plan()
        except Exception as erreur:              # noqa: BLE001
            log.warning("Journal illisible : %s", erreur)
            return
        solde = self.etat.plan.capital_initial + profits
        self.etat.solde = solde
        if self.etat.journee is not None:
            self.etat.journee.solde = solde
        try:
            self.etat.solde_broker = self.courtier.solde()
        except BotError:
            pass
        if self.etat.solde_broker_ancre is None:
            self.etat.solde_broker_ancre = self.etat.solde_broker
            self._sauvegarder()

    def _echelle(self) -> Echelle:
        """L'échelle du moment, dimensionnée sur le SOLDE COURANT.

        Sur le solde et non sur le capital initial : c'est ce qui fait qu'une
        perte réduit les mises suivantes au lieu de les laisser calibrées sur
        un capital qu'on n'a plus.
        """
        gain = self.etat.plan.gain_par_session_pct / 100 * self.etat.solde
        echelle = Echelle(payout_pct=92, gain_vise=gain, pas_max=self.pas_max)
        premiere = echelle.mises()[0]
        if premiere >= MISE_MINIMALE:
            return echelle
        # ⚠ LE BROKER REFUSE TOUTE MISE SOUS 1 $, sans motif. Le 26/10, le
        # solde tombé à ~74 $ a donné une première mise de 0,98 $ : trois
        # refus d'affilée, et USDJPY_otc mise en quarantaine pour une faute
        # qui était la nôtre. La garde de /demarrer ne vérifie que le capital
        # de LANCEMENT ; les mises suivent le solde, qui descend.
        #
        # On relève le gain visé juste assez pour que la première mise vaille
        # le minimum : toute l'échelle grandit dans la même proportion, et la
        # session reste cohérente (ses mises engagées sont celles-ci). Le
        # risque pris dépasse alors un peu le plan — on le dit, une fois.
        relevee = Echelle(payout_pct=92, gain_vise=gain * MISE_MINIMALE / premiere,
                          pas_max=self.pas_max)
        if not self._mise_minimale_signalee:
            self._mise_minimale_signalee = True
            self._prevenir(
                f"⚠️ <b>Mise relevée au minimum du broker</b> : sur le solde "
                f"de {self.etat.solde:.2f} $, la première mise serait de "
                f"{premiere:.2f} $, sous les {MISE_MINIMALE:.0f} $ acceptés. "
                f"Elle passe à {MISE_MINIMALE:.2f} $ : une session ratée coûte "
                f"{sum(relevee.mises()):.2f} $ au lieu de "
                f"{sum(echelle.mises()):.2f} $. Pour rester dans le plan : "
                f"/capital plus élevé ou /risque plus agressif.")
        return relevee

    def _faire_l_autopsie(self, session) -> None:
        """Ce que la session perdue dit, et ce qu'elle ne dit pas.

        ⚠ LES PAS SONT RELUS DANS LE JOURNAL, pas dans la mémoire du
        processus. La mémoire ne survivait pas à un redémarrage : le
        2026-09-30, quatre déploiements en une heure ont coupé une session
        de trois pas, et l'autopsie n'a rendu que « contexte non enregistré »
        — alors que le contexte de chaque ordre était au journal, écrit avec
        lui au moment de la décision.
        """
        perdus = self._pas_perdus_du_journal(session.pas_joues)
        if perdus is None:
            perdus = [(p, s, c) for p, s, c, r in self._pas_de_la_session
                      if r != "win"]
            manquants = max(0, session.pas_joues - len(perdus))
            perdus = [("?", "?", {})] * manquants + perdus
        self._pas_de_la_session = []
        try:
            self._prevenir(autopsie(perdus, self.etat.apprentissage))
        except Exception:                        # noqa: BLE001
            log.exception("Autopsie impossible")

    def _pas_perdus_du_journal(self, n: int):
        """(paire, sens, contexte) des `n` derniers ordres dénoués, ou None.

        Une session est séquentielle et un seul ordre vit à la fois : ses
        pas sont donc les `n` derniers ordres acceptés et dénoués.
        """
        if n <= 0:
            return None
        try:
            ordres = [e for e in self.journal.toutes()
                      if e.accepte and e.resultat is not None][-n:]
        except Exception:                        # noqa: BLE001
            log.warning("Journal illisible pour l'autopsie", exc_info=True)
            return None
        if len(ordres) < n:
            return None
        return [(e.pair, e.sens,
                 {k: v for k, v in ((e.brut or {}).get("contexte") or {}).items()
                  if k != "pas"})
                for e in ordres if e.resultat != "win"]

    def _recaler_sur_le_plan(self, motif: str) -> bool:
        """Replace le plan au (jour, sessions) que le solde RÉEL représente.

        ⚠ APRÈS CHAQUE SESSION PERDUE, ET NON APRÈS DEUX. Le 2026-09-29, une
        session perdue en trois pas a fait tomber le solde de 274,78 $ à
        261,81 $ — sous la cible du jour 2 (267,81 $) — et le plan annonçait
        encore « jour 3, 4/6 gagnées ». Le jour et le compte de sessions
        disaient où l'on AURAIT dû être, pas où l'on est ; « il manque 15,37 $
        pour le jour 3 » cachait qu'il manquait 6 $ pour finir le jour 2.

        On ne rattrape pas en misant plus : les mises restent calculées sur
        le solde réel. On repart du point du planning qu'on a vraiment atteint.
        """
        e = self.etat
        jour, faites = e.position_du_solde()
        ancien = (e.jour, e.journee.sessions_gagnees)
        e.reancrages.append((e.jour, jour, e.solde))
        e.jour = jour
        e.ouvrir_la_journee()
        e.journee.sessions_jouees = e.journee.sessions_gagnees = faites
        e.sessions_perdues_daffilee = 0
        par_session = e.plan.gain_par_session_pct / 100 * e.solde
        restantes = (int(-(-e.journee.manque // par_session))
                     if e.journee.manque and par_session > 0 else 0)
        n = e.plan.sessions_par_jour
        log.warning("Recalage (%s) : jour %d (%d/%d) -> jour %d (%d/%d), "
                    "solde %.2f $.", motif, ancien[0], ancien[1], n, jour,
                    faites, n, e.solde)
        self._prevenir(
            f"↩️ <b>Recalage sur le plan</b> — {motif}\n"
            f"jour {ancien[0]} ({ancien[1]}/{n}) → <b>jour {jour} "
            f"({faites}/{n} gagnées)</b> : c'est ce que vaut le solde de "
            f"{e.solde:.2f} $.\n"
            f"Cible du jour {jour} : {e.journee.cible:.2f} $ — il manque "
            f"<b>{e.journee.manque:.2f} $</b>, soit environ {restantes} "
            f"session(s) gagnée(s).")
        return True

    def jouer_un_pas(self, signal) -> None:
        """Place l'ordre du pas courant et enregistre son dénouement.

        ⚠ UN SEUL ORDRE EN VOL À LA FOIS, et la garde est explicite.

        Le plan est SÉQUENTIEL : une session descend son échelle un pas après
        l'autre, et chaque pas attend de connaître son sort avant que le
        suivant soit décidé. Deux ordres ouverts en même temps voudraient dire
        que le pas 2 a été misé sans savoir si le pas 1 était perdu — la
        martingale n'aurait plus de sens, et l'exposition d'une session ne
        serait plus celle qu'on a calculée.

        Le blocage de `denouer` suffit en théorie. La garde existe parce que
        « en théorie » ne vaut rien ici : un thread relancé, une reprise
        concurrente, et deux ordres partent. Elle rend le cas impossible au
        lieu de le rendre improbable.
        """
        if self.etat.trade_en_cours is not None:
            paire, sens, mise, expire = self.etat.trade_en_cours
            log.error(
                "Ordre déjà en vol (%s %s %.2f $, expire dans %d s) : on ne "
                "superpose pas. Le plan est séquentiel.",
                paire, sens, mise, max(0, expire - int(time.time())))
            return
        # ⚠ UNE SEULE INSTANCE PASSE DES ORDRES (02/12 : chaque ordre partait
        # deux fois, un second bot jouait les mêmes signaux). Sans le bail de
        # la base partagée, rien ne part.
        if self.bail is not None and not self.bail.prendre():
            self._un_autre_bot_tient_la_course()
            return
        if self.etat.session is None:
            self.etat.session = Session(echelle=self._echelle())
            self.etat.solde_ouverture_session = self.etat.solde
            self._pas_de_la_session = []
        session = self.etat.session
        if session.pas_joues >= session.echelle.pas_max:
            # Garde-fou : une session qui a déjà joué — et perdu — tous les
            # pas de son échelle ne demande plus de mise. La clore plutôt
            # que lever : une exception ici faisait tomber la course à
            # chaque relance, sans jamais résoudre la session.
            log.error("Session au pas %d sur %d : close comme perdue au lieu "
                      "de jouer un pas inexistant.", session.pas_joues,
                      session.echelle.pas_max)
            session.etat = EtatSession.PERDUE
            self._cloturer_session()
            self._sauvegarder()
            return
        mise = session.mise_courante()

        # Une paire qu'on n'a pas pu souscrire au démarrage était peut-être
        # simplement hors séance. Elle a pu ouvrir depuis : on réessaie ici,
        # une fois, plutôt que de la perdre pour toute la durée de la course.
        if signal.pair in self._non_souscrites:
            self._suivre_au_mieux(signal.pair)

        sens = "call" if signal.direction is Direction.CALL else "put"
        # ⚠ LA LIGNE D'ABORD, L'ORDRE ENSUITE. Voir `JournalExecution.reserver`.
        try:
            jeton = self.journal.reserver(signal.pair, sens, mise,
                                          self.strategie.p.expiry_sec)
        except Exception as erreur:              # noqa: BLE001
            log.exception("Journal inaccessible : l'ordre n'est PAS envoyé")
            self._prevenir(
                f"⛔ Ordre {signal.pair} {sens} {mise:.2f} $ NON envoyé : le "
                f"journal refuse l'écriture ({erreur}). Aucun ordre ne part "
                f"sans sa ligne.")
            return
        entree = int(time.time())
        self.etat.trade_en_cours = (
            signal.pair, sens, mise, entree + self.strategie.p.expiry_sec)
        # ⚠ APRÈS `trade_en_cours`, JAMAIS AVANT. Un arrêt reçu à cet instant
        # voit l'ordre partir et l'annonce, ou bien il le retient ici : il n'y
        # a pas de cas où l'on répond « plus aucun ordre » et où il part.
        if not self.ordre_permis(session.pas_joues > 0):
            self._ne_pas_envoyer(jeton, "arrêt demandé")
            return
        try:
            execution = self.courtier.placer(
                signal.pair, sens, self.strategie.p.expiry_sec, mise=mise)
        except BaseException as erreur:
            # `placer` ne lève qu'AVANT l'envoi (plafonds, prix, payout) : la
            # bibliothèque avale ce qui arrive après, et le courtier en fait
            # un refus. L'ordre n'est donc pas parti.
            self._ne_pas_envoyer(jeton, f"{type(erreur).__name__}: {erreur}")
            raise
        if self._fin_bougie_du_signal is not None:
            self.delais_clic.append(
                execution.clic_ts_ms / 1000 - self._fin_bougie_du_signal)
            self._fin_bougie_du_signal = None
        if not execution.accepte:
            log.warning("Ordre refusé (%s) : le pas n'est pas joué.",
                        execution.refus)
            self.etat.trade_en_cours = None
            self._journaliser(jeton, execution)
            self._noter_un_refus(signal.pair, execution.refus)
            return
        # ⚠ ÉCRIRE MAINTENANT, avant les quinze minutes d'attente.
        #
        # L'ordre est PARTI. Entre son départ et son dénouement il s'écoule
        # un quart d'heure, et tout peut arriver : un redéploiement, une mise
        # en veille, une coupure. La première version écrivait APRÈS le
        # dénouement — cinq ordres exécutés chez le broker, zéro dans nos
        # livres, et un solde de plan resté à 250 $ pendant que le compte
        # réel bougeait.
        # Le contexte vit AVEC l'ordre : noté au moment de la décision, il
        # ne pourra jamais être recalculé après coup sur du code modifié.
        ctx = dict(self._contexte_du_signal)
        execution.brut = {**(execution.brut or {}),
                          "contexte": {**ctx, "pas": session.pas_joues + 1}}
        journalise = self._journaliser(jeton, execution)
        # ⚠ DATÉ DE L'ENTRÉE, PAS DU DÉNOUEMENT.
        #
        # La règle d'indépendance (#68) veut le pas suivant « au moins quinze
        # minutes plus tard » que celui-ci : c'est ainsi qu'elle a été rejouée
        # et pré-inscrite, et avec une échéance de 900 s cela tombe pile au
        # dénouement. Posé au RETOUR de `jouer_un_pas`, donc après les quinze
        # minutes de l'option, il imposait trente minutes entre deux entrées :
        # une règle deux fois plus stricte que celle qu'on mesure, qui coûtait
        # un quart d'heure à chaque pas de martingale.
        #
        # Seul un ordre ACCEPTÉ compte : un refus n'a engagé aucun pari.
        # Persisté tout de suite avec le reste, pour qu'un redémarrage pendant
        # l'option ne rende pas le pas suivant éligible trop tôt.
        self.etat.dernier_trade = (signal.pair, entree)
        # Accepté : la paire a prouvé qu'elle marche, son ardoise est nette.
        self.etat.refus_daffilee.pop(signal.pair, None)
        self.etat.dernier_refus_ts.pop(signal.pair, None)
        self._sauvegarder()
        self._envoyer_le_graphique(signal, sens, mise, session.pas_joues + 1,
                                   session.echelle.pas_max, ctx, execution)
        execution = self.courtier.denouer(execution)
        self._signaler_les_jumeaux(execution)
        self._pas_de_la_session.append(
            (signal.pair, sens, ctx, execution.resultat or "unknown"))
        if not journalise:
            # Second essai, avec le dénouement : l'ordre entre au journal
            # complet, et le solde du plan en tient compte.
            self._journaliser(jeton, execution)
        else:
            try:
                self.journal.mettre_a_jour(execution)
            except Exception as erreur:          # noqa: BLE001
                # L'ordre reste « en vol » au journal : la reprise suivante
                # le résoudra auprès du broker. Tomber ici ferait perdre la
                # session en cours, qui connaît déjà son résultat.
                log.exception("Dénouement de %s non journalisé",
                              execution.order_id)
                self._prevenir(
                    f"⚠ Dénouement de l'ordre {execution.order_id} non "
                    f"enregistré : {erreur}")

        self.etat.trade_en_cours = None
        if execution.resultat not in ("win", "loose", "draw"):
            log.error("Dénouement inconnu (%s) : mise %.2f $ notée comme "
                      "engagée, session INTERROMPUE plutôt que comptée au "
                      "hasard.", execution.resultat, mise)
            # La mise est PARTIE. Interrompre sans la noter la ferait
            # disparaître du solde : l'argent serait sorti du compte sans
            # laisser de trace dans le plan.
            session.engager_sans_resoudre(mise)
            self._interrompre_la_session(
                f"dénouement inconnu ({execution.resultat}) — /rapatrier "
                f"puis /reprendre une fois le résultat connu")
            return

        gagne = execution.resultat == "win"
        pas = session.pas_joues + 1
        self._prevenir(
            f"{'✅' if gagne else '❌'} <b>{signal.pair}</b> "
            f"{sens.upper()} {mise:.2f} $\n"
            f"{datetime.now(timezone.utc):%H:%M:%S} UTC · "
            f"{'pas ' + str(pas) + '/' + str(session.echelle.pas_max) + ' (MARTINGALE)' if pas > 1 else 'pas 1 (entrée)'}\n"
            f"résultat <b>{'WIN' if gagne else 'LOSS'}</b> "
            f"{execution.profit or 0:+.2f} $ · payout "
            f"{execution.payout_broker_pct or 0:.0f} %"
            + (f"\nbroker : ouvert {execution.prix_entree:.5f} → fermé "
               f"{execution.prix_sortie:.5f}"
               if execution.prix_entree and execution.prix_sortie else ""))
        etat = session.enregistrer(gagne)
        log.info("pas %d/%d  %s %s  mise %.2f $  -> %s",
                 session.pas_joues, session.echelle.pas_max, signal.pair,
                 sens, mise, execution.resultat)
        if etat.terminee:
            self._cloturer_session()
        else:
            # Pour l'état enregistré avec ce pas : il gardait le solde d'avant
            # lui, et la reprise après un arrêt l'annonçait.
            self.rafraichir_le_solde()

    def _ne_pas_envoyer(self, jeton: str, motif: str) -> None:
        """La réservation d'un ordre qui n'est pas parti ne bloque plus."""
        self.etat.trade_en_cours = None
        try:
            self.journal.annuler_reservation(jeton, f"non envoyé : {motif}")
        except Exception:                        # noqa: BLE001
            log.exception("Réservation %s non annulée", jeton)

    def _envoyer_le_graphique(self, signal, sens: str, mise: float, pas: int,
                              pas_max: int, ctx: dict | None = None,
                              execution=None) -> None:
        """L'image M1 de l'ordre : bougies, zone, entrée. Jamais bloquant."""
        if self._envoyer_image is None or not self._bougies_du_signal:
            return
        try:
            from maxprofit.live.graphique import _prix, graphique_m1
            call = signal.direction is Direction.CALL
            niveau = (signal.features or {}).get("niveau") or None
            tolerance = getattr(self.strategie.p, "tolerance_pct", 0.02)
            marge = niveau * tolerance / 100 if niveau else 0.0
            bougies = self._bougies_du_signal
            ancien = self._ancien_du_signal
            png = graphique_m1(bougies, niveau, marge, call,
                               objectif=self._objectif_du_signal,
                               contacts=self._contacts_du_signal,
                               ancien=ancien.prix if ancien else None)
            heure = datetime.fromtimestamp(bougies[-1].ts_sec + 60,
                                           timezone.utc)
            zone = (texte_des_niveaux(
                niveau, call, self._objectif_du_signal, ancien,
                bougies[-1].close, self._amplitude_du_signal) + "\n"
                if niveau else "")
            legende = (
                f"📸 <b>{signal.pair}</b> {sens.upper()} {mise:.2f} $ · pas "
                f"{pas}/{pas_max}\n{zone}entrée {_prix(bougies[-1].close)} à "
                f"{heure:%H:%M} UTC · échéance "
                f"{self.strategie.p.expiry_sec // 60} min"
                + texte_de_l_ouverture(bougies[-1].close, call, execution)
                + ("\nentrée sur une englobante M1 (mode strict)"
                   if (ctx or {}).get("entree_englobante")
                   else f"\nconfirmation M1 : {self.confirmation_m1}"
                   if self.confirmation_m1 != "0" else "")
                + texte_du_contexte(ctx or {}, signal))
            self._envoyer_image(png, legende)
        except Exception:                        # noqa: BLE001
            log.warning("Image de l'ordre non envoyée", exc_info=True)

    def _cloturer_session(self) -> None:
        session = self.etat.session
        if session is None:
            return
        # ⚠ LE SOLDE VIENT DU JOURNAL, PAS DE CE COMPTEUR.
        #
        # `Journee.enregistrer` fait deux choses : il avance les compteurs, et
        # il déplace son propre solde du montant qu'on lui passe. Le second
        # geste est de trop ici — le solde reflète DÉJÀ chaque pas, puisque
        # chaque pas est journalisé. Lui passer le montant de la session le
        # comptait une seconde fois : une session perdue creusait le résultat
        # du jour de 6 % au lieu de 4,7 %, et la garde de perte journalière se
        # déclenchait à tort dès la première.
        #
        # On lui passe donc zéro — les COMPTEURS viennent de nous, le SOLDE de
        # la source — puis on lui réimpose la vérité et l'on recalcule sa
        # garde dessus.
        ouverture = self.etat.solde_ouverture_session
        self.rafraichir_le_solde()
        montant = (self.etat.solde - ouverture if ouverture is not None
                   else session.montant)
        # ⚠ UNE SESSION INTERROMPUE N'EST PAS UNE SESSION JOUÉE.
        #
        # Elle l'était, et cela coûtait deux fois. `Journee.enregistrer`
        # avance `sessions_jouees` — donc une session abandonnée après un seul
        # pas brûlait un créneau sur les dix-huit — ET incrémente
        # `sessions_perdues_daffilee` quand elle n'est pas gagnée, donc deux
        # interruptions auraient déclenché un réancrage.
        #
        # Interrompue veut dire NI gagnée NI perdue : le pas 1 a échoué, aucun
        # pas indépendant n'est venu dans les deux heures, et la session a été
        # soldée sans avoir déroulé son échelle. La compter comme jouée est
        # aussi faux que la compter comme perdue.
        #
        # Elle était comptée pour une raison qui n'existe plus : le solde était
        # alors tenu dans un livre à part, et une session dont les mises
        # disparaissaient des comptes aurait fait croire à un solde qu'on n'a
        # pas. Le solde vient maintenant du JOURNAL DES ORDRES — l'argent est
        # compté qu'on enregistre la session ou non.
        #
        # Repéré en production : sept sessions terminées chez le broker, huit
        # annoncées par le plan. La huitième avait perdu son pas 1 à 08:31 et
        # n'avait jamais trouvé de pas 2 quatorze heures plus tard.
        # Le compteur d'interruptions est tenu par `_interrompre_la_session`,
        # qui est le seul endroit d'où elles viennent. L'incrémenter ici aussi
        # les compterait deux fois.
        if session.etat is not EtatSession.INTERROMPUE:
            self.etat.journee.enregistrer(
                session.etat is EtatSession.GAGNEE, 0.0)
        self.etat.journee.solde = self.etat.solde
        self.etat.journee.arret = self.etat.journee.peut_ouvrir_une_session()
        self.etat.solde_ouverture_session = None
        if session.etat is EtatSession.PERDUE:
            self._faire_l_autopsie(session)
            self.etat.sessions_perdues_daffilee += 1
            log.warning(
                "%s", session.message_protection(
                    self.etat.solde + session.engage,
                    self.etat.plan.pas_avant_liquidation()))
            if self.etat.journee.cible is not None:
                self._recaler_sur_le_plan("session perdue")
        elif session.etat is EtatSession.GAGNEE:
            self.etat.sessions_perdues_daffilee = 0
        self.etat.session = None
        log.info("session %s  montant %+.2f $  solde %.2f $",
                 session.etat, montant, self.etat.solde)
        self._prevenir(
            f"{'🟢' if session.etat is EtatSession.GAGNEE else '🔴'} "
            f"<b>Session {session.etat}</b> en {session.pas_joues} pas\n"
            f"{montant:+.2f} $  →  solde <b>{self.etat.solde:.2f} $</b>\n"
            f"jour {self.etat.jour}/{self.etat.plan.jours}, sessions "
            f"{_sessions_du_jour(self.etat.journee, self.etat.plan.sessions_par_jour)} "
            f"({self.etat.journee.resultat_pct:+.2f} %)"
            f"{self._ligne_cible()}")
        arret = self.etat.journee.arret
        if self.mode_trading and arret is not None:
            self._prevenir(
                f"{'✅' if arret is Arret.OBJECTIF_ATTEINT else '🛑'} "
                f"<b>Journée terminée</b> — {arret}\n"
                f"{self.etat.journee.resultat:+.2f} $ "
                f"({self.etat.journee.resultat_pct:+.2f} %), solde "
                f"<b>{self.etat.solde:.2f} $</b>. Reprise demain (UTC).")

    def _ligne_apprentissage(self) -> str:
        contre = ("" if self.seuil_contre_heure is None else
                  f"  contre l'heure en cours : "
                  f"{self.etat.signaux_contre_heure} "
                  + ("repéré(s), marqués et joués depuis le 05/12"
                     if "contre_heure" in FILTRES_MARQUES else "écarté(s)"))
        perdantes = ("" if not self.etat.paires_perdantes else
                     "  paires écartées (perdantes prouvées) : " + ", ".join(
                         p.replace("_otc", "")
                         for p in self.etat.paires_perdantes))
        return self._ligne_lecons() + contre + perdantes

    def _ligne_lecons(self) -> str:
        a = self.etat.apprentissage
        if self.mode_apprentissage == "inactif":
            return "  apprentissage inactif"
        if a is None:
            return "  apprentissage : premier rejeu en attente"
        mode = "" if self.mode_apprentissage == "actif" else " (observation)"
        return (f"  leçons {len(a.regles)}{mode}, "
                f"{self.etat.signaux_ecartes_lecons} signal(aux) écarté(s)")

    def _ligne_cible(self) -> str:
        """« cible du jour X $, il manque Y $ » — vide sans cible."""
        j = self.etat.journee
        if j is None or j.cible is None:
            return ""
        if j.manque <= 0:
            return f"\ncible du jour {j.cible:.2f} $ ✅ atteinte"
        return (f"\ncible du jour {j.cible:.2f} $ — il manque "
                f"<b>{j.manque:.2f} $</b>")

    # --- la boucle ---------------------------------------------------------

    def peut_ouvrir(self) -> Arret | None:
        return self.etat.journee.peut_ouvrir_une_session()

    def au_repos(self) -> bool:
        """Ni session entamée, ni ordre en vol : on peut changer de réglage.

        Changer de plan au milieu d'une martingale abandonnerait la mise déjà
        perdue sans lui laisser le pas qui la rattrape.
        """
        return self.etat.session is None and not self.ordre_en_vol()

    def ordre_en_vol(self) -> bool:
        """Un ordre parti, ou peut-être parti, dont l'issue n'est pas connue."""
        return (self.etat.trade_en_cours is not None
                or bool(self.attente_confirmation))

    def _session_entamee(self) -> bool:
        """Au moins un pas joué, et perdu : il lui reste une mise à jouer."""
        session = self.etat.session
        return session is not None and session.pas_joues > 0

    def session_en_pause(self) -> str:
        """Le pas que la reprise retrouvera après un arrêt confirmé."""
        if not self._session_entamee():
            return ""
        session = self.etat.session
        return (f", au pas {session.pas_joues + 1}/{session.echelle.pas_max} "
                f"de la session en cours")

    def avant_l_arret(self, confirme: bool) -> str:
        """Ce qu'il reste à faire avant de s'arrêter, pour l'utilisateur ;
        vide si rien ne retient la course. `confirme` : plus aucun ordre ne
        part, même pour finir la session."""
        vol = self.etat.trade_en_cours
        ordre = ("Un ordre déjà parti attend son résultat"
                 if self.attente_confirmation else "")
        if vol is not None:
            paire, sens, mise, expire = vol
            minutes = -(-(expire - int(time.time())) // 60)
            ordre = (f"L'ordre {paire.replace('_otc', '')} {sens.upper()} "
                     f"{mise:.2f} $ "
                     + (f"se termine dans {minutes} min" if minutes > 0
                        else "attend son résultat"))
        if confirme:
            return "" if not ordre else (
                f"Plus aucun ordre ne part. {ordre} : il sera noté, puis la "
                f"course s'arrêtera.")
        session = self.etat.session
        joues = 0 if session is None else session.pas_joues
        pas_max = self.pas_max if session is None else session.echelle.pas_max
        if ordre:
            if joues + 2 > pas_max:
                return f"{ordre}, puis la course s'arrêtera."
            return (f"{ordre}. S'il perd, la course jouera encore le pas "
                    f"{joues + 2}/{pas_max}, puis s'arrêtera. Pour ne pas "
                    f"jouer ce pas : /arreter_confirmer")
        if not joues:
            return ""
        return (f"Une session est en cours : son pas {joues + 1}/{pas_max} "
                f"attend un signal, et la course s'arrêtera après. Pour "
                f"arrêter tout de suite, sans jouer ce pas : "
                f"/arreter_confirmer")

    def tour(self) -> bool:
        """Un passage : cherche un signal, joue un pas si c'est possible.

        Rend `True` si quelque chose a été joué. Une session ENTAMÉE a la
        priorité sur un nouveau signal : la martingale doit finir sa descente
        avant qu'on en ouvre une autre, sinon deux échelles courent en même
        temps et l'exposition n'est plus celle qu'on a calculée.
        """
        self.rafraichir_le_solde()
        if self.recalage is not None:
            # Ici, entre deux pas : jamais pendant un ordre de la course, qui
            # tient le courtier jusqu'à son dénouement. Ne lève jamais.
            self.recalage.tour()
        self._purger_la_quarantaine()
        self._signaler_un_silence()
        with self._verrou_demandes:
            demande, self.demande_reprise = self.demande_reprise, None
            recalage, self.demande_recalage = self.demande_recalage, None
        if demande is not None:
            self._prevenir(self._reprendre(demande or None))
            self._sauvegarder()
        if recalage is not None:
            self._prevenir(self._recaler_le_capital(recalage))
        self._juger_les_signaux_a_blanc()
        self._juger_les_signaux_ecartes()
        self._verifier_les_pertes()
        self._annoncer_le_mode_strict()
        if self._un_ordre_reste_a_confirmer():
            return False
        if not self.ordre_permis(self._session_entamee()):
            if self.etat.session is not None and not self._session_entamee():
                # Ouverte par un ordre que le broker a refusé : rien n'y est
                # engagé, elle ne retient pas l'arrêt.
                self.etat.session = None
                self.etat.solde_ouverture_session = None
                self._sauvegarder()
            return False
        if self.etat.session is None:
            arret = self.peut_ouvrir()
            if arret is not None:
                return False
        signal = self.chercher_un_signal()
        # La recherche dure : un arrêt a pu arriver pendant ce temps.
        if signal is None or not self.ordre_permis(self._session_entamee()):
            return False
        # ⚠ LA GARANTIE EST ICI, et pas dans `chercher_un_signal`.
        #
        # Le filtre y est aussi, pour économiser le balayage. Mais une règle
        # posée dans la recherche de signal disparaît dès que quelqu'un
        # remplace cette recherche — ce que font les tests, et ce que ferait
        # n'importe quelle autre source de signaux. La règle qui empêche 34
        # ordres refusés d'affilée ne peut pas dépendre de ça.
        if signal.pair in self.etat.quarantaine:
            return False
        if not self._pas_independant(signal):
            self.etat.pas_sautes_independance += 1
            self.etat.noter("independance")
            return False
        if self._en_pause_apres_pertes():
            self._suivre_a_blanc(signal)
            return False
        self.etat.noter("ordres")
        self.jouer_un_pas(signal)
        self._verifier_les_pertes(forcer=True)
        self._annoncer_la_pause_si_besoin()
        self._annoncer_le_mode_strict()
        return True

    # --- la pause après deux pertes ----------------------------------------

    def _pertes_daffilee(self) -> int:
        """Les pertes réelles d'affilée depuis le dernier gain, réel ou à
        blanc. Une égalité ne compte pas. Lu pour la pause et le renfort."""
        seuils = [s for s in (PERTES_AVANT_PAUSE, self._seuil_renfort()) if s]
        if not seuils:
            return 0
        try:
            # Assez loin pour compter toute la série, égalités comprises :
            # les annonces la citent.
            derniers = self.journal.derniers_resultats(max(seuils) + 28)
        except Exception as erreur:              # noqa: BLE001
            # Une panne de la base n'est pas un gain : le dernier compte
            # connu tient, et le mode strict ne se lève pas.
            log.warning("Journal illisible pour les pertes d'affilée : %s",
                        erreur)
            self._pertes_lues = False
            return self._pertes_vues
        self._pertes_lues = True
        n = 0
        for ts, resultat in derniers:
            if ts <= self._gain_a_blanc_ms or resultat == "win":
                break
            if resultat == "loose":
                n += 1
        return n

    def _en_pause_apres_pertes(self) -> bool:
        """Vrai si la course ne doit plus passer d'ordre réel, pas suivant
        d'une session en cours compris : assez de pertes d'affilée."""
        if PERTES_AVANT_PAUSE is None:
            return False
        self._pause_active = self._pertes_daffilee() >= PERTES_AVANT_PAUSE
        self._pause_verifiee_ts = int(time.time())
        return self._pause_active

    def _verifier_les_pertes(self, forcer: bool = False) -> None:
        """Remet à jour, depuis le fil de la course, ce que /etat affiche de
        la pause et du renfort : au plus une fois par `VERIFIER_PAUSE_SEC`,
        ou tout de suite après un ordre (`forcer`). /etat tourne dans un
        autre fil et ne lit jamais le journal de la course."""
        maintenant = int(time.time())
        if not forcer and \
                maintenant - self._pause_verifiee_ts < VERIFIER_PAUSE_SEC:
            return
        n = self._pertes_vues = self._pertes_daffilee()
        self._pause_verifiee_ts = maintenant
        self._pause_active = (PERTES_AVANT_PAUSE is not None
                              and n >= PERTES_AVANT_PAUSE)
        seuil = self._seuil_renfort()
        self._renfort_actif = seuil is not None and n >= seuil

    def _seuil_renfort(self) -> int | None:
        """Pertes d'affilée qui déclenchent le tri : le renfort s'il est
        appliqué, sinon le mode strict à partir du 24/12."""
        if RENFORT_APRES_PERTES is not None:
            return RENFORT_APRES_PERTES
        if mode_strict_actif():
            return MODE_STRICT_APRES_PERTES
        return None

    def _motifs_du_tri(self, ctx, pertes: int) -> list[str]:
        """Pourquoi le tri écarte ce signal (renfort, ou palier du mode
        strict) ; vide s'il part."""
        if RENFORT_APRES_PERTES is not None:
            return [m for m in (x.removeprefix("marque_")
                                for x in MARQUES_EPROUVEES)
                    if marque(m, ctx)]
        return motifs_du_mode_strict(ctx, pertes,
                                     self.marques_du_mode_strict())

    def marques_du_mode_strict(self) -> tuple[str, ...]:
        """Les marques « où l'on perd le plus souvent » sur nos ordres réels
        (voir `MODE_STRICT_DEPUIS_UTC`). Au plus un calcul par heure."""
        maintenant = time.time()
        if self._marques_strictes is not None and \
                maintenant - self._marques_strictes[0] < 3600:
            return self._marques_strictes[1]
        try:
            ordres = [e for e in self.journal.toutes(
                          tuple(self.campagnes_precedentes))
                      if e.accepte and e.resultat in ("win", "loose")
                      and _contexte_de(e).get("marquage")]
        except Exception as erreur:              # noqa: BLE001
            log.warning("Mode strict : journal illisible (%s)", erreur)
            return self._marques_strictes[1] if self._marques_strictes else ()
        self._marques_strictes = (maintenant, marques_ou_l_on_perd(ordres))
        return self._marques_strictes[1]

    def _renforcer_apres_pertes(self, retenus: list) -> list:
        """Après assez de pertes d'affilée (renfort, ou mode strict dès le
        24/12), ne garde que les signaux que le tri laisse partir, et
        étiquette `renfort` ceux qu'elle garde. Le mode strict se durcit par
        paliers avec les pertes : le palier est dans `palier_strict`."""
        seuil = self._seuil_renfort()
        if seuil is None or not retenus:
            return retenus
        pertes = self._pertes_vues = self._pertes_daffilee()
        self._renfort_actif = pertes >= seuil
        if not self._renfort_actif:
            return retenus
        gardes = []
        for retenu in retenus:
            signal, ctx = retenu[0], retenu[1]
            motifs = self._motifs_du_tri(ctx, pertes)
            if motifs:
                self.etat.noter("renfort")
                if motifs == ["contact_vu"]:
                    self.etat.noter("renfort_contact")
                if RENFORT_APRES_PERTES is None:
                    self._noter_un_ecarte(retenu, pertes, motifs,
                                          self.etat.strict_ecartes)
                log.info("%s %s non joué : %d pertes d'affilée, et il est "
                         "marqué %s.", signal.pair, signal.direction.name,
                         pertes, ", ".join(motifs))
                continue
            ctx["renfort"] = 1.0
            if RENFORT_APRES_PERTES is None:
                ctx["palier_strict"] = float(
                    min(pertes, MODE_STRICT_CONTACTS_APRES_PERTES))
            gardes.append(retenu)
        return gardes

    def _lire_le_marche(self, retenus: list) -> list:
        """Refuse les signaux que la majorité des signes contredit
        (`LECTURE_SIGNES_MIN`), avant toute perte comme après. Passe APRÈS le
        mode strict, qui écarte déjà ceux-là : il ne change rien pour lui."""
        gardes = []
        for retenu in retenus:
            signal, ctx = retenu[0], retenu[1]
            signes = signes_contraires(ctx)
            if len(signes) < LECTURE_SIGNES_MIN:
                gardes.append(retenu)
                continue
            self.etat.noter("lecture")
            self._noter_un_ecarte(retenu, self._pertes_vues, signes,
                                  self.etat.lecture_ecartes)
            log.info("%s %s non joué, le marché va contre lui : %s.",
                     signal.pair, signal.direction.name, " ; ".join(signes))
        return gardes

    def _noter_un_ecarte(self, candidat, pertes: int, motifs,
                         ecartes: list[SignalEcarte]) -> None:
        """Garde dans `ecartes` un signal non joué, pour savoir ce qu'il
        aurait donné. Un par paire et par échéance : une zone qui reste
        touchée signale à chaque minute, la course n'en aurait joué qu'un."""
        signal = candidat[0]
        bougies = candidat[3] if len(candidat) > 3 else None
        if not bougies:
            return
        derniere = bougies[-1]
        entree_ts = derniere.ts_sec + 60
        if any(r.paire == signal.pair and r.echeance > entree_ts
               for r in ecartes):
            return
        ecartes.append(SignalEcarte(
            entree_ts, signal.pair, signal.direction is Direction.CALL,
            float(derniere.close), entree_ts + int(signal.expiry_sec),
            tuple(motifs), pertes))
        del ecartes[:-STRICT_ECARTES_MAX]

    def _juger_les_signaux_ecartes(self) -> None:
        """Ce que les signaux écartés auraient donné, comme le rejeu : la
        clôture de la minute qui finit à l'échéance contre celle de la bougie
        de signal. Aucun ordre, et rien d'autre ne change."""
        maintenant = int(time.time())
        for r in (*self.etat.strict_ecartes, *self.etat.lecture_ecartes):
            if r.issue or maintenant < r.echeance + 60:
                continue
            sortie = None
            if r.paire in self.paires_collectees:
                try:
                    sortie = next(
                        (b.close for b in self.bougies_collectees(r.paire, 240)
                         if b.ts_sec == r.echeance - 60), None)
                except BotError:
                    sortie = None
            if sortie is not None:
                r.juger(float(sortie))
            elif maintenant - r.echeance >= STRICT_ABANDON_SEC:
                r.issue = "inconnu"

    def _annoncer_le_mode_strict(self) -> None:
        """Dit UNE fois que le mode strict commence, qu'il se durcit, qu'il
        finit (25/12 : « après deux pertes avertis qu'on est passé en mode
        strict »)."""
        if RENFORT_APRES_PERTES is not None or not self._pertes_lues:
            return
        e, n, seuil = self.etat, self._pertes_vues, self._seuil_renfort()
        palier = (0 if seuil is None or n < seuil
                  else min(n, MODE_STRICT_CONTACTS_APRES_PERTES))
        avant, e.strict_palier = e.strict_palier, palier
        if palier == avant:
            return
        maintenant = int(time.time())
        if palier > avant:
            if not avant:
                e.strict_depuis_ts = maintenant
            contacts = palier >= MODE_STRICT_CONTACTS_APRES_PERTES
            self._prevenir(
                f"🛡 <b>Mode strict{', 2e palier' if contacts else ''}</b> : "
                f"{n} pertes d'affilée. Le prochain ordre évite "
                + texte_de_ce_que_le_mode_strict_evite(
                    self.marques_du_mode_strict())
                + (f", et {ZONE_DEJA_TOUCHEE} : le contact précédent se voit "
                   f"sur l'image. L'attente peut durer plusieurs jours."
                   if contacts else
                   f". Après {MODE_STRICT_CONTACTS_APRES_PERTES} pertes, il "
                   f"évitera aussi {ZONE_DEJA_TOUCHEE}.")
                + " Il finit au prochain gain."
                + (f" {ENTREE_DU_MODE_STRICT}" if self.englobante_en_strict
                   else "")
                + self._pas_en_attente(" La session en cours garde son pas "
                                       "{} jusque-là.")
                + "\n/strict montre ce qu'il écarte et ses faiblesses.")
        elif palier == 0 and seuil is not None:
            self._prevenir(
                f"✅ <b>Fin du mode strict</b> : un gain après "
                f"{duree(maintenant - e.strict_depuis_ts)}. "
                + compte_des_ecartes(
                    r for r in e.strict_ecartes
                    if r.ts_sec >= e.strict_depuis_ts).capitalize()
                + ".\n/strict en fait l'analyse.")

    def _annoncer_la_pause_si_besoin(self) -> None:
        """Après un ordre : si la pause commence, le dire UNE fois."""
        if not self._en_pause_apres_pertes():
            return
        try:
            dernier = self.journal.derniers_resultats(1)
        except Exception:                        # noqa: BLE001
            dernier = []
        ts = dernier[0][0] if dernier else 0
        if ts == self._pause_annoncee_ms:
            return
        self._pause_annoncee_ms = ts
        self.etat.noter("pause_pertes")
        self._prevenir(
            f"⏸ <b>{PERTES_AVANT_PAUSE} pertes d'affilée</b> : plus d'ordre "
            f"réel pour l'instant. Les signaux suivants sont suivis à blanc ; "
            f"la course reprend dès que l'un d'eux aurait gagné."
            + self._pas_en_attente(
                " La session en cours garde son pas {} pour après la "
                "reprise."))

    def _pas_en_attente(self, gabarit: str) -> str:
        """`gabarit` rempli du numéro du pas qui attend la reprise, ou « »
        sans session en cours."""
        session = self.etat.session
        if session is None:
            return ""
        return gabarit.format(session.pas_joues + 1)

    def _suivre_a_blanc(self, signal) -> None:
        """Le signal n'est pas joué : il est noté, et jugé à son échéance."""
        bougies = getattr(self, "_bougies_du_signal", None) or []
        if not bougies:
            return
        derniere = bougies[-1]
        echeance = derniere.ts_sec + 60 + int(signal.expiry_sec)
        achat = signal.direction is Direction.CALL
        self._a_blanc.append((signal.pair, achat, float(derniere.close),
                              echeance))
        self.etat.noter("a_blanc")
        log.info("%s %s suivi à blanc (pause après %d pertes) : entrée %s, "
                 "échéance %s.", signal.pair, signal.direction.name,
                 PERTES_AVANT_PAUSE, derniere.close, echeance)

    def _juger_les_signaux_a_blanc(self) -> None:
        """Juge les signaux à blanc échus sur nos bougies : la clôture de la
        minute qui finit à l'échéance contre le prix d'entrée (égalité =
        perte). Le premier gagnant lève la pause."""
        if not self._a_blanc:
            return
        maintenant = int(time.time())
        restants = []
        for k, (paire, achat, entree, echeance) in enumerate(self._a_blanc):
            if maintenant < echeance + 60:
                restants.append((paire, achat, entree, echeance))
                continue
            sortie = None
            if paire in self.paires_collectees:
                try:
                    for b in self.bougies_collectees(paire, 40):
                        if b.ts_sec == echeance - 60:
                            sortie = b.close
                            break
                except BotError:
                    sortie = None
            if sortie is None:
                if maintenant - echeance < DELAI_MAX_BLANC_SEC:
                    restants.append((paire, achat, entree, echeance))
                else:
                    self.etat.noter("a_blanc_perdu_de_vue")
                continue
            gagne = sortie > entree if achat else sortie < entree
            self.etat.noter("a_blanc_gagne" if gagne else "a_blanc_perdu")
            if gagne:
                self._gain_a_blanc_ms = maintenant * 1000
                self._pause_active = False
                self._prevenir(
                    f"▶️ <b>Reprise</b> : {paire.replace('_otc', '')} "
                    f"{'CALL' if achat else 'PUT'} aurait gagné à blanc "
                    f"({entree} → {sortie}) ; les ordres réels reprennent.")
                restants = []
                break
        self._a_blanc = restants

    def _ligne_pause(self) -> str:
        """Pour /etat, qui tourne hors du fil de la course : lit l'état tenu
        par `_verifier_les_pertes`, jamais le journal."""
        if PERTES_AVANT_PAUSE is None or not self._pause_active:
            return ""
        return (f"  ⏸ pause après {PERTES_AVANT_PAUSE} pertes d'affilée : "
                f"{len(self._a_blanc)} signal(aux) suivi(s) à blanc, reprise "
                f"au premier qui aurait gagné"
                + self._pas_en_attente(" ; la session en cours attend son "
                                       "pas {}"))

    def _ligne_renfort(self) -> str:
        """Pour /etat : le tri en vigueur, lu sans toucher au journal."""
        seuil = self._seuil_renfort()
        if seuil is None or not self._renfort_actif:
            return ""
        if RENFORT_APRES_PERTES is not None:
            return (f"  🛡 renfort après {seuil} pertes d'affilée : le "
                    f"prochain ordre ne part ni contre l'heure en cours ni "
                    f"contre une leçon")
        marques = (self._marques_strictes or (0, ()))[1]
        return (f"  🛡 mode strict après {self._pertes_vues} pertes "
                f"d'affilée : le prochain ordre évite "
                + texte_de_ce_que_le_mode_strict_evite(marques)
                + (f", et {ZONE_DEJA_TOUCHEE}"
                   if self._pertes_vues >= MODE_STRICT_CONTACTS_APRES_PERTES
                   else "")
                + (f". {ENTREE_DU_MODE_STRICT} En attente d'elle : "
                   f"{len(self._en_attente)} signal(aux)"
                   if self.englobante_en_strict else ""))

    def _signaler_un_silence(self) -> None:
        """Prévient UNE fois quand aucun ordre n'est parti depuis
        `SILENCE_SEC`, avec ce qui s'est passé pendant ce temps.

        Une nuit entière sans ordre ne se découvrait qu'au matin, et les
        compteurs cumulés depuis le début de la campagne ne disaient pas
        pourquoi.
        """
        maintenant = int(time.time())
        dernier = self.etat.dernier_trade[1] if self.etat.dernier_trade \
            else self.etat.demarre_ts
        if not dernier or maintenant - dernier < SILENCE_SEC \
                or self.etat.session is not None \
                or self._silence_signale_depuis == dernier:
            return
        if self.etat.journee is not None and \
                self.etat.journee.arret is not None and self.mode_trading:
            return                      # journée terminée : silence voulu
        self._silence_signale_depuis = dernier
        heures = SILENCE_SEC // 3600
        self._prevenir(
            f"🔕 <b>Aucun ordre depuis {(maintenant - dernier) / 3600:.1f} h"
            f"</b>\n{texte_activite(self.etat.activite_depuis(heures), heures)}")

    def _journaliser(self, jeton: str, execution) -> bool:
        """Complète la réservation `jeton` avec l'ordre tel qu'il est parti.
        Rend False si l'écriture a échoué.

        ⚠ NE LÈVE PAS, PARCE QUE L'ORDRE EST DÉJÀ PARTI. La réservation, elle,
        est en base : même si ce complément échoue et que le processus meurt,
        la reprise sait qu'un ordre a pu partir et n'en placera aucun avant
        d'en connaître l'issue.
        """
        try:
            self.journal.completer(jeton, execution)
            return True
        except Exception as erreur:              # noqa: BLE001
            log.exception("Ordre %s NON journalisé", execution.order_id)
            self._prevenir(
                f"⚠ Ordre {execution.pair} {execution.sens} "
                f"{execution.mise:.2f} $ (id {execution.order_id}) parti "
                f"chez le broker mais NON enregistré au journal : {erreur}")
            return False

    def _un_ordre_reste_a_confirmer(self) -> bool:
        """Vrai tant qu'une réservation n'a pas d'issue connue.

        ⚠ LE PAS SUIVANT ATTEND LE SORT DU PRÉCÉDENT, TOUJOURS. Deux pas de
        3,31 $ sont partis à une minute d'intervalle, le second avant le
        dénouement du premier : la course relancée ignorait qu'un ordre
        courait. Une réservation sans issue, c'est un ordre PEUT-ÊTRE parti :
        on attend son échéance, puis on le cherche chez le broker.
        """
        # Un ordre ACCEPTÉ sans issue d'abord : placé par l'instance
        # précédente — pendant le chevauchement d'un déploiement, les deux
        # tournent quelques secondes — ou avant un redémarrage. La course, elle,
        # ne revient ici qu'après avoir connu l'issue de ses propres ordres.
        try:
            self._reconcilier_les_inconnus()
            en_vol = _resoudre_les_ordres_en_vol(self, self.courtier,
                                                 self.journal)
            reservations = self.journal.reservations()
        except Exception as erreur:              # noqa: BLE001
            self.attente_confirmation = f"journal illisible ({erreur})"
            return True
        maintenant = time.time() * 1000
        if en_vol:
            ex = en_vol[0]
            depart = ex.accepte_ts_ms or ex.clic_ts_ms
            reste = int((depart + ex.expiration_sec * 1000 - maintenant) / 1000)
            self.attente_confirmation = (
                f"ordre {ex.pair} {ex.sens} {ex.mise:.2f} $ en vol, "
                + (f"dénouement dans {reste} s" if reste > 0
                   else "issue demandée au broker")
                + " : aucun ordre d'ici là")
            return True
        delai = (self.strategie.p.expiry_sec + MARGE_CONFIRMATION_SEC) * 1000
        for jeton, instant, pair, sens, mise in reservations:
            if maintenant - instant < delai:
                reste = int((instant + delai - maintenant) / 1000)
                self.attente_confirmation = (
                    f"ordre {pair} {sens} {mise:.2f} $ peut-être parti, issue "
                    f"inconnue : aucun ordre avant {reste} s")
                return True
            self._eclaircir(jeton, instant, pair, sens, mise)
        self.attente_confirmation = None
        return False

    def _eclaircir(self, jeton: str, instant: int, pair: str, sens: str,
                   mise: float) -> None:
        """Une réservation échue : l'ordre est-il parti ? Le broker le dit."""
        try:
            deals = self.courtier.ordres_clotures()
        except Exception as erreur:              # noqa: BLE001
            log.warning("Ordres clôturés indisponibles : %s", erreur)
            deals = []
        retrouve = trouver_deal(deals, pair, mise, instant)
        if retrouve is not None and retrouve.order_id not in \
                self.journal.order_ids():
            self.journal.completer(jeton, retrouve)
            self._prevenir(
                f"🔎 Ordre retrouvé chez le broker : {pair} {sens} "
                f"{mise:.2f} $ → {retrouve.resultat} "
                f"{retrouve.profit or 0:+.2f} $. Il entre au journal.")
            self._appliquer_a_la_session(retrouve, instant)
            return
        self.journal.annuler_reservation(jeton, "non confirmé par le broker")
        self._prevenir(
            f"⚠ {pair} {sens} {mise:.2f} $ : réservé mais introuvable chez le "
            f"broker, considéré comme non parti. /rapatrier pour vérifier.")

    def _rattraper(self, resolu, quoi: str = "Ordre en vol rattrapé") -> None:
        """Un ordre retrouvé : au journal (fait par l'appelant), puis à la
        session qu'il servait — en cours, ou suspendue faute d'issue."""
        self._prevenir(
            f"🔎 {quoi} : {resolu.pair} {resolu.sens} "
            f"{resolu.mise:.2f} $ → <b>{resolu.resultat}</b> "
            f"{resolu.profit or 0:+.2f} $")
        if self.etat.session is None and \
                resolu.resultat in ("win", "loose", "draw"):
            self._restaurer_la_suspendue(resolu.mise)
        self._appliquer_a_la_session(resolu, resolu.clic_ts_ms)

    def _restaurer_la_suspendue(self, mise: float) -> bool:
        """Remet en cours la session suspendue sur CE pas sans issue.

        Elle a été suspendue parce que l'issue de son dernier pas manquait ;
        l'issue connue, elle reprend là où elle était, et l'issue s'y applique
        comme en direct — gagnée, perdue, ou pas suivant à jouer.
        """
        memo = self.etat.session_suspendue
        if not memo:
            return False
        n, engagees = int(memo["pas_joues"]), list(memo["engagees"])
        if len(engagees) != n + 1 or abs(engagees[-1] - mise) >= 0.005:
            return False
        echelle = Echelle(payout_pct=memo["payout_pct"],
                          gain_vise=memo["gain_vise"], pas_max=memo["pas_max"])
        session = Session(echelle=echelle)
        session.pas_joues = n
        session.engagees = engagees[:n]
        self.etat.session = session
        self.etat.solde_ouverture_session = memo["solde_ouverture"]
        self.etat.session_suspendue = None
        log.warning("Session suspendue restaurée au pas %d : son issue est "
                    "connue.", n + 1)
        return True

    def _reconcilier_les_inconnus(self) -> None:
        """Relit dans l'historique du broker les ordres notés « inconnu ».

        Leur mise est comptée perdue. Le 2026-09-28, l'ordre placé par
        l'ancienne instance pendant un déploiement a été noté « unknown » —
        `check_win` ne connaît que les ordres de son propre client — alors
        qu'il avait GAGNÉ : 2,98 $ d'écart entre le plan et le broker, et une
        session qui attendait encore son pas. Au plus une fois par minute.
        """
        maintenant = time.monotonic()
        if maintenant - self._inconnus_ts < RELIRE_INCONNUS_SEC:
            return
        self._inconnus_ts = maintenant
        lire = getattr(self.courtier, "issue_dans_l_historique", None)
        if lire is None:
            return
        for execution in self.journal.inconnus():
            try:
                resolu = lire(execution)
            except Exception as erreur:          # noqa: BLE001
                log.debug("Historique illisible : %s", erreur)
                return
            if resolu is None:
                continue
            self.journal.mettre_a_jour(resolu)
            log.warning("Ordre %s noté inconnu, retrouvé chez le broker : %s "
                        "(%+.2f $).", resolu.order_id, resolu.resultat,
                        resolu.profit or 0)
            self.rafraichir_le_solde()
            self._rattraper(resolu, "Issue inconnue retrouvée chez le broker")

    def _appliquer_a_la_session(self, retrouve, instant_ms: int) -> None:
        """Un pas retrouvé chez le broker compte pour la session qu'il servait.

        Il la servait si sa mise est celle du pas attendu : la course,
        relancée, en était restée au pas d'avant. On l'enregistre alors comme
        s'il venait de se dénouer — la martingale continue, au lieu de rejouer
        un pas déjà joué ou d'abandonner la session.
        """
        session = self.etat.session
        if (session is None or session.etat.terminee
                or session.pas_joues >= session.echelle.pas_max
                or abs(retrouve.mise - session.mise_courante()) >= 0.005):
            return
        self.etat.dernier_trade = (retrouve.pair, instant_ms // 1000)
        if retrouve.resultat not in ("win", "loose", "draw"):
            # La mise est partie et l'issue reste inconnue : même traitement
            # qu'en direct. Laisser la session attendre ce pas le ferait
            # rejouer.
            session.engager_sans_resoudre(retrouve.mise)
            self._interrompre_la_session(
                f"dénouement inconnu ({retrouve.resultat}) — /rapatrier puis "
                f"/reprendre une fois le résultat connu")
            self._sauvegarder()
            return
        etat = session.enregistrer(retrouve.resultat == "win")
        log.warning("Pas %d rattrapé depuis le broker : %s.",
                    session.pas_joues, retrouve.resultat)
        if etat.terminee:
            self._cloturer_session()
        self._sauvegarder()

    def _recaler_le_capital(self, ecart: float) -> str:
        """Ajoute `ecart` au capital de départ : le solde du plan rejoint celui
        du broker. La campagne, le jour du plan et le journal ne bougent pas.
        Demandé par /recaler, qui a enregistré le même capital dans la
        configuration : un redémarrage le retrouve."""
        from dataclasses import replace
        ancien = self.etat.plan.capital_initial
        self.etat.plan = replace(self.etat.plan,
                                 capital_initial=round(ancien + ecart, 2))
        if self.etat.journee is not None:
            self.etat.journee.plan = self.etat.plan
        self.rafraichir_le_solde()
        broker = self.etat.solde_broker
        return (f"🔁 <b>Plan recalé sur le broker</b> : capital de départ "
                f"{ancien:.2f} → {self.etat.plan.capital_initial:.2f} $ "
                f"({ecart:+.2f} $). Solde du plan "
                f"<b>{self.etat.solde:.2f} $</b>"
                + (f", broker {broker:.2f} $." if broker is not None else ".")
                + " La campagne, le jour du plan et les ordres ne changent "
                  "pas.")

    def _reprendre(self, pas_joues: int | None) -> str:
        """Remet en route la session interrompue, au pas où elle en était.

        Sans session mémorisée — une interruption antérieure à cette
        mémoire —, il faut dire combien de pas elle avait joués : l'échelle
        est alors recalculée sur le solde d'ouverture de la journée, comme
        elle l'avait été à l'ouverture de la session.
        """
        if self.etat.session is not None:
            return "↩️ Reprise refusée : une session est déjà en cours."
        memo = self.etat.session_suspendue
        if memo:
            echelle = Echelle(payout_pct=memo["payout_pct"],
                              gain_vise=memo["gain_vise"],
                              pas_max=memo["pas_max"])
            n = pas_joues if pas_joues is not None else memo["pas_joues"]
            ouverture = memo["solde_ouverture"]
        else:
            if pas_joues is None:
                return ("↩️ Aucune session mémorisée. Précisez combien de pas "
                        "elle avait joués : /reprendre 2")
            ouverture = self.etat.journee.solde_ouverture
            echelle = Echelle(
                payout_pct=92, pas_max=self.pas_max,
                gain_vise=self.etat.plan.gain_par_session_pct / 100 * ouverture)
            n = pas_joues
        if not 1 <= n < echelle.pas_max:
            return (f"↩️ Reprise refusée : {n} pas joué(s), il en faut entre 1 "
                    f"et {echelle.pas_max - 1} pour qu'il reste un pas à jouer.")
        session = Session(echelle=echelle)
        session.pas_joues = n
        session.engagees = list(echelle.mises()[:n])
        self.etat.session = session
        self.etat.solde_ouverture_session = ouverture
        self.etat.session_suspendue = None
        if memo:
            self.etat.sessions_interrompues = max(
                0, self.etat.sessions_interrompues - 1)
        return (f"↩️ Session reprise : {n} pas déjà joué(s) "
                f"({', '.join(f'{m:.2f}' for m in session.engagees)} $). "
                f"Prochain pas {n + 1}/{echelle.pas_max} : "
                f"{session.mise_courante():.2f} $, sur un autre actif que le "
                f"précédent.")

    def _sauvegarder(self) -> None:
        """Fige l'état tout de suite. Ne doit jamais faire tomber la course."""
        if self._sauver is None:
            return
        try:
            self._sauver()
        except Exception:                        # noqa: BLE001
            log.exception("État non sauvegardé")

    def _un_autre_bot_tient_la_course(self) -> None:
        """Le bail est tenu ailleurs : le dire, une fois par heure."""
        log.error("Bail de la course tenu par une autre instance (%s) : "
                  "aucun ordre ne part d'ici.",
                  getattr(self.bail, "autre", None))
        maintenant = time.time()
        if maintenant - self._alerte_bail_ts < 3600:
            return
        self._alerte_bail_ts = maintenant
        autre = getattr(self.bail, "autre", None)
        qui = (f" (instance {html.escape(str(autre[0]), quote=False)}, "
               f"depuis le {time.strftime('%d/%m %H:%M', time.gmtime(autre[1]))}"
               f" UTC)" if autre else "")
        self._prevenir(
            f"⚠️ <b>Deux bots sur le même compte</b> : une autre instance "
            f"tient la course{qui}. Celle-ci ne passe aucun ordre, pour ne "
            f"pas les doubler. Arrêtez l'instance qui ne doit pas tourner : "
            f"autre service Render, ordinateur, autre session.")

    def _signaler_les_jumeaux(self, execution) -> None:
        """Un ordre identique au nôtre, que nous n'avons pas passé : un
        autre programme joue les mêmes signaux sur ce compte. Le bail ne
        retient qu'un bot à jour ; ce constat les voit tous."""
        try:
            jumeaux = self.courtier.ordres_jumeaux(execution)
        except Exception:                        # noqa: BLE001
            log.debug("Ordres jumeaux non cherchés", exc_info=True)
            return
        if not jumeaux:
            return
        log.error("Ordre %s doublé chez le broker : %d jumeau(x) %s.",
                  execution.order_id, len(jumeaux),
                  [d.get("id") for d in jumeaux])
        maintenant = time.time()
        if maintenant - self._alerte_jumeaux_ts < 3600:
            return
        self._alerte_jumeaux_ts = maintenant
        paire = html.escape(execution.pair.replace("_otc", ""), quote=False)
        self._prevenir(
            f"⚠️ <b>Ordre doublé</b> : le compte a reçu {len(jumeaux)} autre(s) "
            f"ordre(s) identique(s) au nôtre ({paire} "
            f"{execution.sens.upper()}, {execution.mise:.2f} $, même minute), "
            f"absent(s) du journal de cette instance. Le plus probable : un "
            f"autre bot tourne avec le même jeton. Tant qu'il tourne, chaque "
            f"ordre part deux fois : arrêtez-le.")

    def _prevenir(self, message: str) -> None:
        """Alerter ne doit jamais pouvoir faire tomber la course."""
        if self._alerter is None:
            return
        try:
            self._alerter(message)
        except Exception:                        # noqa: BLE001
            log.debug("Alerte de course non envoyée", exc_info=True)

    def _pas_independant(self, signal) -> bool:
        """Un pas de martingale se joue-t-il sur un pari VRAIMENT nouveau ?

        Le premier pas d'une session n'a rien à respecter : il ouvre le pari.
        Les suivants, si — sinon ils rejouent celui qui vient d'être perdu.
        """
        session = self.etat.session
        if session is None or session.pas_joues == 0:
            return True
        dernier = self.etat.dernier_trade
        if dernier is None:
            return True
        meme_actif = dernier[0] == signal.pair
        trop_tot = int(time.time()) - dernier[1] < DELAI_INDEPENDANCE_SEC
        if meme_actif or trop_tot:
            log.info("Pas %d sauté sur %s : %s. La martingale a besoin d'un "
                     "pari indépendant, pas du même une minute plus tard.",
                     session.pas_joues + 1, signal.pair,
                     "même actif" if meme_actif else "trop tôt")
            return False
        return True

    def _interrompre_la_session(self, motif: str) -> None:
        """On solde, et l'on garde de quoi reprendre (`/reprendre`).

        Interrompue et non perdue : elle n'a coûté que les pas déjà joués.
        Mais elle EST comptée — une session abandonnée dont les mises
        disparaîtraient des comptes ferait croire à un solde qu'on n'a pas.
        """
        session = self.etat.session
        log.warning(
            "Session interrompue : %s. %d pas joué(s), %.2f $ engagé(s).",
            motif, session.pas_joues, session.engage)
        self.etat.session_suspendue = {
            "payout_pct": session.echelle.payout_pct,
            "gain_vise": session.echelle.gain_vise,
            "pas_max": session.echelle.pas_max,
            "pas_joues": session.pas_joues,
            "engagees": list(session.engagees),
            "solde_ouverture": self.etat.solde_ouverture_session,
        }
        session.interrompre()
        self.etat.sessions_interrompues += 1
        self._cloturer_session()

    def passer_le_jour_si_besoin(self, jour_utc_courant: int = 0) -> bool:
        """Avance d'une journée de plan quand sa CIBLE DE SOLDE est atteinte.

        ⚠ UN JOUR DU PLAN NE DURE PAS VINGT-QUATRE HEURES. Il dure jusqu'à ce
        que le solde atteigne la cible du planning — six sessions gagnées sur
        le chemin nominal — et l'on en enchaîne trois par journée calendaire
        pour finir les trente jours en dix. Toute autre fin de journée (garde
        de perte) rouvre le même jour.

        Le passage était branché sur minuit UTC. Un jour du plan durait donc
        une journée entière quoi qu'il arrive : dix-huit sessions comptées dans
        le même jour, et « Jour 2/30 » annoncé à 258,67 $ quand le jour 1
        demandait 258,70. La détection arrivait en retard parce qu'elle
        attendait l'horloge au lieu de compter les sessions.

        `jour_utc_courant` n'est plus lu. Il reste dans la signature parce que
        l'appelant le persiste, et le retirer demanderait de toucher à la
        table au même moment que la logique.

        Deux défauts ont été corrigés ici l'un après l'autre, et le second est
        né de ma correction du premier.

        D'ABORD, LE PASSAGE N'EXISTAIT PAS. `nouveau_jour()` était écrite,
        testée, et appelée par personne ; la colonne `jour_utc` était écrite à
        chaque pas et relue par personne. Le plan restait sur « jour 1/30 »
        indéfiniment, `sessions_jouees` ne repartait jamais de zéro — donc le
        quota s'appliquait à TOUTE la course — et la garde de perte
        journalière se calculait sur le cumul.

        ENSUITE, JE L'AI BRANCHÉ SUR LA MAUVAISE HORLOGE. Sur minuit UTC, donc
        sur le calendrier, alors qu'un jour du plan se compte en SESSIONS. Le
        symptôme était le même à l'écran — un numéro de jour qui n'avance
        pas quand il faut — mais la cause avait changé de place.

        Rend `True` si la journée a tourné, pour que l'appelant persiste.
        """
        self.jour_utc_courant = jour_utc_courant or self.jour_utc_courant
        if self.mode_trading:
            return self._passer_le_jour_utc(jour_utc_courant or jour_utc())
        if self.etat.session is not None:
            # Une session en cours finit d'abord. La couper laisserait des
            # mises engagées dans une journée qui n'existe plus.
            return False
        arret = self.etat.journee.peut_ouvrir_une_session()
        if arret is None:
            return False                 # la journée a encore des sessions

        # ⚠ UN JOUR DU PLAN S'ACCOMPLIT PAR SON SOLDE, JAMAIS AUTREMENT.
        #
        # Le jour N est fini quand le solde atteint la cible du planning pour
        # ce jour : 258,75 $ pour le jour 1, et ainsi de suite. Six sessions
        # sont le chemin NOMINAL — six gagnées y mènent — pas la condition.
        #
        # Les deux gardes de PERTE faisaient avancer le jour. Deux sessions
        # perdues d'affilée au jour 1 déclenchaient le réancrage (jour 1),
        # puis `SESSIONS_PERDUES` appelait `nouveau_jour` : « Jour 2/30 »
        # annoncé à 238 $ quand le jour 1 en demandait 258,75. Une mauvaise
        # journée PROMOUVAIT le plan.
        #
        # Toute autre fin de journée que la cible atteinte — deux sessions
        # perdues, perte maximale, ou sessions épuisées d'un plan sans cible —
        # rouvre donc le MÊME jour : les gardes de perte repartent du solde
        # réel, la cible ne bouge pas, et les mises restent dimensionnées sur
        # le solde réel. On ne court pas après le plan en misant plus : on
        # joue plus de sessions. Les sessions gagnées du jour restent
        # comptées : elles ont été gagnées pour CE jour.
        if arret is not Arret.OBJECTIF_ATTEINT:
            j = self.etat.journee
            cible, manque = j.cible, j.manque
            j.sessions_perdues_daffilee = 0
            j.solde_ouverture = self.etat.solde
            j.arret = None
            if arret is Arret.SESSIONS_EPUISEES:
                j.sessions_jouees = 0
                # Remis avec les jouées : sinon « jouées moins gagnées »
                # deviendrait négatif, et /etat afficherait des pertes en moins.
                j.sessions_gagnees = 0
            log.info(
                "Jour %d : %s sans atteindre la cible (%s), solde %.2f $. On "
                "continue le MÊME jour.", self.etat.jour, arret,
                "—" if cible is None else f"{cible:.2f} $, il manque "
                f"{manque:.2f} $", self.etat.solde)
            if cible is not None:
                self._prevenir(
                    f"📅 <b>Jour {self.etat.jour}/{self.etat.plan.jours} pas "
                    f"encore accompli</b> — {arret}\n"
                    f"solde <b>{self.etat.solde:.2f} $</b>, cible "
                    f"{cible:.2f} $ : il manque <b>{manque:.2f} $</b>\n"
                    f"On reste au jour {self.etat.jour} et l'on continue, "
                    f"mises calculées sur le solde réel.")
            return True

        if self.etat.jour >= self.etat.plan.jours:
            return False                 # le plan est fini, on ne boucle pas
        ancien = self.etat.jour
        # Un solde peut couvrir plus d'un jour d'un coup (réancrage vers un
        # jour déjà dépassé) : on avance jusqu'au premier jour NON atteint.
        while True:
            nouveau_jour(self.etat)
            if self.etat.jour >= self.etat.plan.jours or \
                    self.etat.journee.peut_ouvrir_une_session() \
                    is not Arret.OBJECTIF_ATTEINT:
                break
        log.info("Journée de plan %d -> %d (%s). Solde %.2f $.",
                 ancien, self.etat.jour, arret, self.etat.solde)
        cible = self.etat.journee.cible
        self._prevenir(
            f"📅 <b>Jour {ancien}/{self.etat.plan.jours} accompli</b> — "
            f"{arret}\n"
            f"solde <b>{self.etat.solde:.2f} $</b>\n"
            f"jour {self.etat.jour} : cible <b>{cible:.2f} $</b>, "
            f"{self.etat.plan.sessions_par_jour} sessions gagnées y mènent")
        return True

    def _passer_le_jour_utc(self, aujourdhui: int) -> bool:
        """Trading seul : une journée par jour UTC, rouverte sur le solde réel.

        Objectif atteint ou perte maximale, la journée s'arrête jusqu'au
        lendemain UTC — c'est tout ce qui la borne. Pas de planning à
        rattraper : la nouvelle journée vise +2 % du solde qu'elle trouve.
        """
        e = self.etat
        if not e.journee_utc:
            e.journee_utc = aujourdhui
            return True
        if aujourdhui <= e.journee_utc or e.session is not None:
            return False
        hier = e.journee
        nouveau_jour(e)
        e.journee_utc = aujourdhui
        e.sessions_perdues_daffilee = 0
        log.info("Trading seul : journée %d ouverte, solde %.2f $.", e.jour,
                 e.solde)
        self._prevenir(
            f"📅 <b>Nouvelle journée</b> (trading seul) — hier "
            f"{hier.resultat:+.2f} $ ({hier.resultat_pct:+.2f} %)\n"
            f"solde <b>{e.solde:.2f} $</b> ; objectif du jour "
            f"+{e.plan.objectif_journalier_pct:.0f} % "
            f"({e.solde * e.plan.objectif_journalier_pct / 100:.2f} $), arrêt "
            f"à −{e.plan.perte_journaliere_max_pct:.0f} %.")
        return True

    def clore_une_session_trop_longue(self) -> bool:
        """Une session restaurée qui a déjà joué tous ses pas est PERDUE.

        Le passage de 3 à 2 pas (2026-09-30) peut trouver une session à son
        deuxième pas perdu : la finir jouerait un pas 3 à ~7 $, exactement ce
        que l'utilisateur vient de choisir de ne plus faire.
        """
        session = self.etat.session
        if session is None or session.etat.terminee:
            return False
        if session.pas_joues < self.pas_max:
            # ⚠ L'ÉCHELLE RESTAURÉE SUIT LE RÉGLAGE DE LA COURSE.
            #
            # L'état sauvé reconstruit la session avec `PAS_MAX` (variable
            # d'environnement), mais la course applique le réglage choisi
            # sur Telegram. Le 11/10, les deux différaient : une session à
            # 1 pas perdu, reconstruite sur une échelle de 1 pas alors que
            # la course en jouait 2, demandait la mise d'un pas qui
            # n'existait pas — IndexError, et la course retombait à chaque
            # relance.
            if session.echelle.pas_max == self.pas_max:
                return False
            session.echelle = replace(session.echelle, pas_max=self.pas_max)
            log.warning("Session restaurée réalignée sur %d pas (réglage de "
                        "la course).", self.pas_max)
            return True
        log.warning("Session restaurée à %d pas perdus, au-delà des %d du "
                    "réglage : close comme perdue.", session.pas_joues,
                    self.pas_max)
        session.etat = EtatSession.PERDUE
        self._cloturer_session()
        return True

    def realigner_le_jour(self) -> bool:
        """Au démarrage : ramène le plan au solde RÉEL s'il l'a dépassé.

        Un état sauvé peut porter un jour dont le solde n'a jamais atteint la
        cible précédente — l'ancien passage faisait avancer le jour sur une
        journée de pertes, et le recalage n'avait lieu qu'après deux sessions
        perdues. On le replace au (jour, sessions) que le solde représente.
        """
        e = self.etat
        precedente = e.cible_du_jour(e.jour - 1)
        if precedente is None or e.jour <= 1 or e.session is not None \
                or e.solde >= precedente - 1e-9:
            return False
        return self._recaler_sur_le_plan(
            f"le solde n'a pas atteint la cible du jour {e.jour - 1} "
            f"({precedente:.2f} $)")

    def _purger_la_quarantaine(self) -> None:
        """Lève les peines arrivées à terme. Appelée à chaque passage."""
        maintenant = int(time.time())
        for paire in [p for p, t in self.etat.quarantaine.items()
                      if t <= maintenant]:
            del self.etat.quarantaine[paire]
            self.etat.refus_daffilee.pop(paire, None)
            self.etat.dernier_refus_ts.pop(paire, None)
            # `quarantaines_subies` n'est PAS effacé : c'est lui qui porte
            # l'escalade. Le remettre à zéro à chaque levée ferait repartir la
            # peine à une heure, indéfiniment.
            log.info("Quarantaine levée sur %s : on réessaie (récidives : %d).",
                     paire, self.etat.quarantaines_subies.get(paire, 0))

    def _noter_un_refus(self, paire: str, motif: str | None) -> None:
        """Compte les refus d'affilée et met la paire de côté au troisième.

        ⚠ Sans ce compteur, un refus ne laissait AUCUNE trace dans l'état : le
        passage suivant retrouvait le même signal sur la même paire, retentait,
        et échouait pareil. Mesuré en production : 34 ordres sur BTCUSD_otc en
        34 minutes, tous refusés, pendant que la course ne faisait rien
        d'autre — c'était la seule paire au plafond à ce moment-là.

        La boucle ne levait aucune erreur et ne consommait aucune mise. Elle
        ne coûtait que du temps, ce qui est exactement ce qui manque quand on
        vise dix-huit sessions par jour.
        """
        maintenant = int(time.time())
        precedent = self.etat.dernier_refus_ts.get(paire, 0)
        # Une série interrompue par une longue accalmie n'est pas une série.
        # On repart de un plutôt que d'additionner des incidents sans rapport.
        n = 1 if maintenant - precedent > QUARANTAINE_SEC else \
            self.etat.refus_daffilee.get(paire, 0) + 1
        self.etat.refus_daffilee[paire] = n
        self.etat.dernier_refus_ts[paire] = maintenant
        if n < REFUS_AVANT_QUARANTAINE:
            return
        # ⚠ LA PEINE DOUBLE À CHAQUE RÉCIDIVE, et la raison est mesurée.
        #
        # À une heure fixe, on réessayait indéfiniment toutes les heures : le
        # journal de production montre trois quarantaines de suite sur
        # BTCUSD_otc, à trois payouts différents. Une cause que le temps ne
        # faisait pas passer.
        #
        # Elle est maintenant connue, et elle est PERMANENTE : l'échéance de
        # 900 s n'existe pas sur cet actif. Mesuré en passant de vrais ordres
        # sur le compte démo — BTCUSD_otc refuse 900 s à 1,66 $, à 5 $ et à
        # 20 $, puis accepte 60 s et 300 s aux mêmes mises, quand EURUSD_otc
        # accepte 900 s. Ce n'était donc ni la mise ni le payout : c'est le
        # contrat de quinze minutes qui n'est pas proposé sur une crypto.
        #
        # On ne bannit pas pour autant. Le broker ne donne pas son motif, et
        # une cause qui disparaît — actif suspendu, incident passager — mérite
        # un réessai. La peine double simplement, jusqu'à un jour.
        rang = self.etat.quarantaines_subies.get(paire, 0)
        duree = min(QUARANTAINE_MAX_SEC, QUARANTAINE_SEC * (2 ** rang))
        self.etat.quarantaines_subies[paire] = rang + 1
        self.etat.quarantaine[paire] = int(time.time()) + duree
        log.warning(
            "%s écartée pour %d min après %d refus d'affilée (%s). "
            "Quarantaine n°%d sur cette paire : la peine double à chaque "
            "récidive plutôt que de réessayer toutes les heures.",
            paire, duree // 60, n, motif, rang + 1)
        self._prevenir(
            f"⏸ <b>{paire}</b> écartée {duree // 60} min "
            f"(récidive n°{rang + 1})\n"
            f"{n} ordres refusés d'affilée par le broker "
            f"({motif or 'sans motif'})")
        self._sauvegarder()

    def _dans_sa_plage_de_calibration(self, paire, bougies) -> bool:
        if dans_la_plage_de_calibration(self.strategie.p.tolerance_pct,
                                        bougies):
            return True
        log.info("%s écartée : tolérance hors de la plage [%.2f, %.2f] "
                 "d'amplitude où la stratégie a été calibrée. Elle y "
                 "produirait des signaux qui n'en sont pas.",
                 paire, RAPPORT_TOLERANCE_MIN, RAPPORT_TOLERANCE_MAX)
        return False

    def _payouts_lisibles(self) -> str:
        return " ".join(
            f"{p.replace('_otc', '')}:{v if v >= 0 else '?'}"
            for p, v in sorted(self.etat.payouts_vus.items())) or "—"

    def resume(self) -> str:
        texte = self._resume_course()
        if self.recalage is not None:
            texte += " | " + self.recalage.ligne()
        return texte

    def _resume_course(self) -> str:
        j = self.etat.journee
        e = self.etat
        if self.attente_confirmation:
            return f"⏸ EN ATTENTE — {self.attente_confirmation}"
        if e.trade_en_cours is not None:
            paire, sens, mise, expire = e.trade_en_cours
            reste = max(0, expire - int(time.time()))
            pas = (e.session.pas_joues + 1) if e.session else 1
            total = e.session.echelle.pas_max if e.session else self.pas_max
            return (f"ORDRE EN COURS — {paire} {sens.upper()} {mise:.2f} $ "
                    f"(pas {pas}/{total}), dénouement dans {reste} s | "
                    f"jour {e.jour}/{e.plan.jours} solde {e.solde:.2f} $ "
                    f"sessions {_sessions_du_jour(j, e.plan.sessions_par_jour)}")
        if e.bougies_evaluees == 0:
            # Deux silences très différents, et il faut les distinguer : une
            # course qui n'analyse rien parce que rien ne paie 92 % attend ;
            # une course qui ne lit plus la base est en panne.
            if e.univers_taille == 0:
                return ("connectée, AUCUN actif au plafond pour l'instant — "
                        "le catalogue des payouts ne rend rien d'éligible")
            if e.paires_sans_historique:
                # Le cas normal après une coupure de collecte : la fenêtre ne
                # contient que les minutes fraîches, trop peu pour une zone.
                return (f"connectée, {e.univers_taille} actif(s) au plafond, "
                        f"{e.paires_sans_historique} en attente de bougies "
                        f"fraîches — il en faut "
                        f"{2 * self.strategie.p.fenetre_pique + 2} minutes "
                        f"avant la première évaluation")
            return (f"connectée, {e.univers_taille} actif(s) au plafond mais "
                    f"aucune bougie évaluée — c'est l'HISTORIQUE demandé au "
                    f"broker qui est en cause, pas la base")
        age = int(time.time()) - e.derniere_evaluation_ts
        if self.mode_trading:
            pause = ("  ⏸ journée terminée, reprise demain (UTC)"
                     if j.arret is not None else "")
            base = (f"trading seul, jour {e.jour}  solde {e.solde:.2f} $  "
                    f"journée {j.resultat:+.2f} $ ({j.resultat_pct:+.2f} %, "
                    f"objectif +{e.plan.objectif_journalier_pct:.0f} %, arrêt "
                    f"à −{e.plan.perte_journaliere_max_pct:.0f} %)  "
                    f"ordres {j.sessions_jouees} dont {j.sessions_gagnees} "
                    f"gagnés{pause}" + self._ligne_apprentissage()
                    + self._ligne_pause() + self._ligne_renfort())
        else:
            base = (f"jour {e.jour}/{e.plan.jours}  solde {e.solde:.2f} $  "
                    f"sessions "
                    f"{_sessions_du_jour(j, e.plan.sessions_par_jour)}  "
                    f"journée {j.resultat_pct:+.2f} %  "
                    + (f"cible {j.cible:.2f} $ (manque {j.manque:.2f} $)  "
                       if j.cible is not None else "")
                    + (f"🎯 fin du plan {self.capital_vise():.2f} $  "
                       if e.plan.objectif_journalier_pct is not None else "")
                    + f"réancrages {len(e.reancrages)}"
                    + self._ligne_apprentissage() + self._ligne_pause()
                    + self._ligne_renfort())
        # Les compteurs d'activité viennent APRÈS le plan mais ils sont le
        # seul moyen de dire qu'une course sans ordre est vivante.
        depuis = (int(time.time()) - e.demarre_ts) // 60 if e.demarre_ts else 0
        # ⚠ Le débit mesuré : 248 signaux éligibles en 10,1 jours sur quatre
        # paires, soit un toutes les ~230 bougies évaluées. Sans ce repère,
        # « 8 bougies, 0 signal » ressemble à une panne alors que c'est
        # exactement ce qu'on attend au bout de trois minutes.
        vues = e.bougies_evaluees - e.bougies_perimees
        reste = max(0, 95 - vues % 95)
        attente = (f"~{reste} bougies avant le prochain signal attendu"
                   if e.signaux_trouves == 0 else "")
        broker = (f" (broker {e.solde_broker:.2f} $)"
                  if e.solde_broker is not None else "")
        ecartees = ""
        if e.quarantaine:
            reste = {p: max(0, (t - int(time.time())) // 60)
                     for p, t in sorted(e.quarantaine.items())}
            ecartees = (" | écartées : "
                        + ", ".join(f"{p} ({m} min)"
                                    for p, m in reste.items()))
        # Le DÉBIT RÉEL, maintenant que les compteurs survivent aux
        # redémarrages. Sans lui, « 6/18 » se lit comme un retard alors que le
        # plafond du marché est à 13,4 — et l'on cherche une panne qui n'existe
        # pas. Avec lui, on voit tout de suite si la course est sous son
        # plafond ou simplement dans une heure creuse.
        #
        # ⚠ LE NUMÉRATEUR ET LE DÉNOMINATEUR DOIVENT COUVRIR LA MÊME FENÊTRE.
        #
        # Ils ne le faisaient pas : `sessions_jouees` compte la JOURNÉE UTC en
        # cours, et l'on divisait par le temps écoulé depuis le DÉMARRAGE de la
        # course. Après un redéploiement en milieu de journée, six sessions de
        # la journée divisées par 1,2 h de course donnaient « 116,9 sessions /
        # jour » — un chiffre qui ne veut rien dire et qui, affiché à côté d'un
        # plafond de 13,4, ferait croire à un débit neuf fois supérieur au
        # maximum du marché.
        #
        # On divise donc par le temps écoulé DANS LA JOURNÉE UTC, qui est la
        # fenêtre que compte `sessions_jouees`.
        ecoule_h = (int(time.time()) % 86400) / 3600
        depuis_h = ((int(time.time()) - e.demarre_ts) / 3600
                    if e.demarre_ts else 0.0)
        debit = ""
        # Deux conditions, et les deux sont nécessaires : une heure de journée
        # écoulée pour que le taux ait un sens, et une heure de course pour ne
        # pas attribuer à la course ce qu'elle n'a pas eu le temps de faire.
        if ecoule_h >= 1 and depuis_h >= 1:
            par_jour = j.sessions_jouees / ecoule_h * 24
            pour = vues / e.signaux_bruts if e.signaux_bruts else 0
            debit = (f" | débit {par_jour:.1f} sessions/jour "
                     f"(mesuré {SESSIONS_PAR_JOUR_MESUREES} "
                     f"± {ECART_DEBIT_PAR_JOUR}), "
                     f"1 signal pour "
                     f"{(f'{pour:.0f}' if pour else '—')} bougies, "
                     f"{j.sessions_jouees} session(s) en {ecoule_h:.1f} h "
                     f"de journée, course en route depuis {depuis_h:.1f} h")
        base += " | " + texte_activite(e.activite_depuis(12), 12)
        return (f"{base}{broker} | en route depuis {depuis} min | "
                f"{e.univers_taille} actif(s) au plafond dont "
                f"{e.paires_gratuites} en base"
                f"{f' ({e.paires_sans_historique} sans historique suffisant)'
                   if e.paires_sans_historique else ''}"
                f"{f' ({e.paires_hors_calibration} hors calibration)'
                   if e.paires_hors_calibration else ''}, "
                f"{vues} bougies vues par la stratégie "
                f"({e.bougies_perimees} périmées sur {e.bougies_evaluees}), "
                f"{e.signaux_bruts} signal(aux) bruts dont "
                f"{e.signaux_trouves} retenu(s), {e.pas_sautes_independance} "
                f"pas sauté(s), {e.sessions_interrompues} interrompue(s), "
                f"{f'lecture il y a {age} s' if e.derniere_evaluation_ts else 'aucune lecture encore'}"
                f"{ecartees}{debit}"
                f"{self._reactivite()}"
                f"{' | ' + attente if attente else ''}")

    def capital_vise(self) -> float:
        """Le solde que le planning prévoit au dernier jour du plan."""
        return self.etat.cible_du_jour(self.etat.plan.jours) or \
            self.etat.plan.capital_initial

    def _reactivite(self) -> str:
        """Délai médian et maximal entre la clôture d'une bougie et son
        évaluation, puis le clic. C'est la mesure de la vitesse de la course."""
        morceaux = []
        for nom, delais in (("évaluation", self.delais_evaluation),
                            ("clic", self.delais_clic)):
            if delais:
                tries = sorted(delais)
                morceaux.append(f"{nom} {tries[len(tries) // 2]:.1f} s "
                                f"(max {tries[-1]:.1f} s)")
        if not morceaux:
            return ""
        return " | après clôture : " + ", ".join(morceaux)


def _sessions_du_jour(journee, cible: int) -> str:
    """« 2/6 gagnées, 1 perdue » : la progression, puis le retard.

    Le numérateur compte les sessions GAGNÉES, parce qu'un jour du plan est
    fait de six sessions gagnées. Compter les jouées faisait lire « 1/6 » pour
    une journée dont l'unique session était perdue, et « 7/6 » après une perte
    et six gains.
    """
    g = min(journee.sessions_gagnees, journee.sessions_jouees)
    p = journee.sessions_jouees - g
    perdues = f", {p} perdue{'s' if p > 1 else ''}" if p else ""
    return f"{g}/{cible} gagnée{'s' if g > 1 else ''}{perdues}"


def texte_des_niveaux(niveau: float, call: bool, objectif: float | None,
                      ancien: AncienNiveau | None, entree: float,
                      amplitude: float) -> str:
    """Les niveaux de l'image, une ligne chacun, à la couleur de leur trait,
    avec le chemin qu'il reste depuis l'entrée."""
    from maxprofit.live.graphique import _prix
    lignes = [f"🟡 {'support' if call else 'résistance'} {_prix(niveau)} : la "
              f"zone"]

    def reste(prix: float) -> str:
        return f"à {abs(prix - entree) / amplitude:.1f} ampl. de l'entrée"
    if objectif is not None:
        lignes.append(f"🔵 {'nouvelle résistance' if call else 'nouveau support'}"
                      f" {_prix(objectif)}, {reste(objectif)}")
    if ancien is not None:
        fois = (f"{'touchée' if call else 'touché'} {ancien.fois} fois, la "
                f"dernière" if ancien.fois > 1 else
                f"{'touchée' if call else 'touché'}")
        lignes.append(f"🟣 {'ancienne résistance' if call else 'ancien support'}"
                      f" {_prix(ancien.prix)}, {reste(ancien.prix)}, {fois} il "
                      f"y a {ancien.minutes:.0f} min")
    return "\n".join(lignes)


def texte_du_contexte(ctx: dict, signal) -> str:
    """Ce que le bot a mesuré au moment d'entrer, pour la légende.

    Chaque mesure est orientée dans le sens du trade et exprimée en
    amplitudes M1 : négative, elle va CONTRE l'ordre.
    """
    if not ctx:
        return ""
    morceaux = []
    for cle, libelle in (("mouvement_heure", "heure en cours"),
                         ("elan_30m", "élan 30 min"),
                         ("elan_15m", "élan 15 min"),
                         ("tendance_h1", "tendance 3 h")):
        if cle in ctx:
            morceaux.append(f"{libelle} {ctx[cle]:+.1f}")
    lignes = ["\n📏 " + " · ".join(morceaux) if morceaux else ""]
    if "tendance_contraire" in ctx:
        signes = signes_contraires(ctx)
        lignes.append("\n🧠 " + (f"{len(signes)} signe(s) contraire(s) sur 5 : "
                                 + ", ".join(signes) if signes else
                                 "aucun signe contraire sur 5"))
    # L'entrée elle-même : à quelle distance de la zone, après quel rebond,
    # dans quel momentum (demandé le 08/10 : entrée tardive, zone qui
    # fatigue, « seulement 4 bougies vertes sur 15 »).
    entree = []
    if "distance_niveau" in ctx:
        entree.append(f"entrée à {ctx['distance_niveau']:+.1f} ampl. de la "
                      f"zone")
    if "rebond_15" in ctx:
        entree.append(f"rebond précédent {ctx['rebond_15']:.1f} ampl.")
    if "favorables_15" in ctx:
        entree.append(f"{round(ctx['favorables_15'] * 15)}/15 bougies dans "
                      f"le sens du trade")
    if "taille_bougie" in ctx:
        entree.append(f"bougie d'entrée ×{ctx['taille_bougie']:.1f}")
    # Avec un niveau bleu sur l'image, sa ligne dit déjà la place restante.
    if "reste_a_atteindre" not in ctx and \
            ctx.get("espace_obstacle", 99.0) < 99.0:
        entree.append(f"place restante {ctx['espace_obstacle']:.1f} ampl.")
    if entree:
        lignes.append("\n🎯 " + " · ".join(entree))
    zone = []
    if "contact_rang" in ctx:
        rang = int(ctx["contact_rang"])
        zone.append(f"{rang}{'er' if rang == 1 else 'e'} contact avec la zone"
                    + (f", {ctx['contact_precedent_min']:.0f} min après le "
                       f"précédent" if "contact_precedent_min" in ctx else ""))
    if "contact_plus_profond" in ctx:
        de_plus = ctx["contact_plus_profond"]
        zone.append(f"va {abs(de_plus):.1f} ampl. "
                    f"{'plus' if de_plus > 0 else 'moins'} loin que lui")
    if "rebond_sur_chute" in ctx:
        zone.append(f"rebond de {ctx['rebond_sur_chute']:.0%} de la chute "
                    f"d'avant")
    if "penetration_meche" in ctx and "penetration_cloture" in ctx:
        zone.append(f"pénétration : mèches {ctx['penetration_meche']:+.1f}, "
                    f"clôtures {ctx['penetration_cloture']:+.1f} ampl.")
    if (signal.features or {}).get("inversee") == 1.0:
        zone.append("niveau inversé")
    if "obstacle_inverse" in ctx:
        obstacle = ctx["obstacle_inverse"]
        zone.append("8e ✅ aucun niveau cassé devant" if obstacle >= 99 else
                    f"8e {'✅' if obstacle >= 3 else '⛔'} niveau cassé à "
                    f"{obstacle:.1f} amplitude(s) devant")
    if zone:
        lignes.append("\n🧱 " + " · ".join(zone))
    return "".join(lignes)


def texte_activite(a: dict[str, int], heures: int) -> str:
    """« ce que la course a vu et écarté » sur les dernières heures."""
    if not a:
        return f"{heures} h : aucune activité relevée."
    plafond = ""
    if "plafond_min" in a:
        plafond = (f"actifs au plafond {a['plafond_min']}"
                   + (f" à {a['plafond_max']}"
                      if a.get("plafond_max", a["plafond_min"])
                      != a["plafond_min"] else "") + " ; ")
    confirmation = ""
    if a.get("confirmes") or a.get("non_confirmes"):
        confirmation = (f"confirmation M1 : {a.get('confirmes', 0)} "
                        f"confirmé(s), {a.get('non_confirmes', 0)} "
                        f"abandonné(s) ; ")
    autres = ""
    for cle, libelle in (("paire_perdante",
                          "sur des paires perdantes prouvées"),
                         ("hors_calibration", "hors calibration"),
                         ("manquees", "MANQUÉES (passage trop lent)")):
        if a.get(cle):
            autres += f", {a[cle]} {libelle}"
    return (f"{heures} h : {plafond}{a.get('vues', 0)} bougies vues"
            f"{autres}, "
            f"{a.get('signaux', 0)} signal(aux) de la stratégie ; "
            f"{confirmation}écartés : "
            f"{a.get('payout', 0)} payout sous le maximum, "
            f"{a.get('contre_heure', 0)} contre l'heure en cours, "
            f"{a.get('lecon', 0)} par une leçon"
            + (f", {a['vagues_courtes']} vagues trop courtes"
               if a.get("vagues_courtes") else "")
            + (f", {a['elan_contre']} élan 30 min contre"
               if a.get("elan_contre") else "")
            + (f", {a['entree_tardive']} entrée(s) trop loin de la zone"
               if a.get("entree_tardive") else "")
            + (f", {a['bougie_excessive']} bougie(s) d'entrée excessive(s)"
               if a.get("bougie_excessive") else "")
            + (f", {a['heure_consommee']} heure déjà dans le sens du trade"
               if a.get("heure_consommee") else "")
            # Le 02/12 : 11 signaux, 4 + 2 écartés, 1 retenu — les 4 autres,
            # écartés sur un niveau évident, à une heure évitée ou par un
            # critère, n'apparaissaient nulle part.
            + (f", {a['bougie_moyenne']} bougie(s) d'entrée moyenne(s) (F1)"
               if a.get("bougie_moyenne") else "")
            + (f", {a['vagues_longues']} vagues trop longues (F3)"
               if a.get("vagues_longues") else "")
            + (f", {a['niveau_evident']} sur un niveau évident"
               if a.get("niveau_evident") else "")
            + (f", {a['heure_evitee']} à une heure évitée"
               if a.get("heure_evitee") else "")
            + "".join(f", {v} par le critère {k[len('critere_'):]}"
                      for k, v in sorted(a.items())
                      if k.startswith("critere_") and v)
            + _texte_des_marques(a)
            + (f" ; pause après {PERTES_AVANT_PAUSE or 2} pertes : "
               f"{a.get('pause_pertes', 0)} fois, {a.get('a_blanc', 0)} "
               f"signal(aux) à blanc ({a.get('a_blanc_gagne', 0)} gagné(s), "
               f"{a.get('a_blanc_perdu', 0)} perdu(s))"
               if a.get("pause_pertes") or a.get("a_blanc") else "")
            + _texte_du_tri(a)
            + (f" ; lecture du marché : {a['lecture']} signal(aux) refusé(s)"
               if a.get("lecture") else "")
            + f" ; {a.get('retenus', 0)} "
            f"retenu(s), {a.get('independance', 0)} pas reporté(s) "
            f"(indépendance), {a.get('ordres', 0)} ordre(s).")


def _texte_du_tri(a: dict[str, int]) -> str:
    """Les signaux que le renfort, ou le mode strict, a écartés."""
    if RENFORT_APRES_PERTES is not None:
        return "" if not a.get("renfort") else (
            f" ; renfort après {RENFORT_APRES_PERTES} pertes : "
            f"{a['renfort']} signal(aux) non joué(s) (contre l'heure ou "
            f"une leçon)")
    morceaux = []
    eues = a.get("strict_englobante", 0)
    attendues = eues + a.get("strict_sans_englobante", 0)
    if attendues:
        morceaux.append(f"{attendues} signal(aux) ont attendu une englobante, "
                        f"{eues} l'ont eue")
    if a.get("strict_cassure"):
        morceaux.append(f"{a['strict_cassure']} écarté(s) en cassure M1")
    if a.get("renfort"):
        morceaux.append(
            f"{a['renfort']} signal(aux) non joué(s)"
            + (f", dont {a['renfort_contact']} pour la seule zone déjà "
               f"touchée" if a.get("renfort_contact") else ""))
    return " ; mode strict : " + ", ".join(morceaux) if morceaux else ""


def _texte_des_marques(a: dict[str, int]) -> str:
    """« ; marqués et joués : 3 sur un niveau évident, 1 à une heure
    évitée » : les signaux que les filtres en marquage auraient écartés."""
    morceaux = [f"{a[cle]} {libelle}" for cle, libelle in (
        ("niveau_evident_marque", "sur un niveau évident"),
        ("heure_evitee_marque", "à une heure évitée"),
        ("prix_pas_etire_marque", "à prix pas étiré"),
        ("essoufflement_adverse_marque", "en essoufflement adverse"),
        ("serie_etiree_marque", "après une série étirée"),
        ("marche_hache_marque", "en marché haché"),
        ("atr_eleve_marque", "à ATR élevé"),
        ("bougie_moyenne_marque", "à bougie d'entrée moyenne (F1)"),
        ("vagues_longues_marque", "à vagues longues (F3)"),
        ("lecon_marque", "contre une leçon"),
        ("contre_heure_marque", "contre l'heure en cours")) if a.get(cle)]
    return " ; marqués et joués : " + ", ".join(morceaux) if morceaux else ""


def nouveau_jour(etat: Etat) -> None:
    """Passe à la journée suivante : nouvelle `Journee`, mêmes soldes."""
    etat.jour += 1
    etat.ouvrir_la_journee()


def jour_utc(ts_sec: int | None = None) -> int:
    ts = int(time.time()) if ts_sec is None else ts_sec
    return int(datetime.fromtimestamp(ts, timezone.utc).timestamp() // 86400)


# --------------------------------------------------------------------------- #
# La persistance — sans elle, un redémarrage efface dix jours
# --------------------------------------------------------------------------- #

def sauver_etat(conn, campagne: str, etat: Etat, jour_utc_courant: int) -> None:
    """Écrit l'état complet de la course, session en cours comprise.

    ⚠ Appelée après CHAQUE pas, pas à la fin. Le processus peut mourir à
    n'importe quel moment — l'hébergeur redéploie, met en veille, redémarre —
    et un état sauvé « de temps en temps » rejouerait des ordres déjà passés
    ou en oublierait.

    La session en cours est incluse, et c'est le point délicat. Sans elle, un
    redémarrage au milieu d'une martingale repartirait au pas 1 : les mises
    déjà engagées auraient quitté le compte sans que le plan les connaisse.
    """
    session = etat.session
    conn.execute(
        """INSERT INTO plan_etat
               (campagne, maj_ts_sec, jour, solde, solde_ouverture,
                sessions_jouees, sessions_perdues_daffilee, jour_utc,
                reancrages, derniere_bougie, session_pas_joues,
                session_engagees, session_gain_vise,
                dernier_trade_pair, dernier_trade_ts_sec,
                solde_broker_ancre, compteurs, demarre_ts)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(campagne) DO UPDATE SET
               maj_ts_sec = excluded.maj_ts_sec,
               jour = excluded.jour,
               solde = excluded.solde,
               solde_ouverture = excluded.solde_ouverture,
               sessions_jouees = excluded.sessions_jouees,
               sessions_perdues_daffilee = excluded.sessions_perdues_daffilee,
               jour_utc = excluded.jour_utc,
               reancrages = excluded.reancrages,
               derniere_bougie = excluded.derniere_bougie,
               session_pas_joues = excluded.session_pas_joues,
               session_engagees = excluded.session_engagees,
               session_gain_vise = excluded.session_gain_vise,
               dernier_trade_pair = excluded.dernier_trade_pair,
               dernier_trade_ts_sec = excluded.dernier_trade_ts_sec,
               solde_broker_ancre = excluded.solde_broker_ancre,
               compteurs = excluded.compteurs,
               demarre_ts = excluded.demarre_ts""",
        (campagne, int(time.time()), etat.jour, etat.solde,
         etat.journee.solde_ouverture, etat.journee.sessions_jouees,
         etat.sessions_perdues_daffilee, jour_utc_courant,
         json.dumps(etat.reancrages), json.dumps(etat.derniere_bougie),
         session.pas_joues if session else 0,
         json.dumps(session.engagees if session else []),
         session.echelle.gain_vise if session else 0.0,
         etat.dernier_trade[0] if etat.dernier_trade else None,
         etat.dernier_trade[1] if etat.dernier_trade else None,
         etat.solde_broker_ancre,
         json.dumps({**{n: getattr(etat, n) for n in Etat.COMPTEURS},
                     # Préfixées, pour que la relecture les distingue des
                     # compteurs entiers sans avoir à les énumérer deux fois.
                     "_quarantaine": etat.quarantaine,
                     "_refus": etat.refus_daffilee,
                     "_refus_ts": etat.dernier_refus_ts,
                     "_quarantaines": etat.quarantaines_subies,
                     "_gagnees_jour": etat.journee.sessions_gagnees,
                     "_journee_utc": etat.journee_utc,
                     "_activite": {str(h): v
                                   for h, v in etat.activite.items()},
                     "_session_suspendue": etat.session_suspendue,
                     "_strict": {
                         "palier": etat.strict_palier,
                         "depuis": etat.strict_depuis_ts,
                         "ecartes": [r.en_liste()
                                     for r in etat.strict_ecartes]},
                     "_lecture": {"ecartes": [r.en_liste() for r
                                              in etat.lecture_ecartes]},
                     "_apprentissage": (etat.apprentissage.to_dict()
                                        if etat.apprentissage else None)}),
         etat.demarre_ts),
    )
    valider(conn)


def charger_etat(conn, campagne: str, plan: PlanCapital) -> tuple[Etat, int] | None:
    """Relit une course interrompue. `None` s'il n'y en a pas.

    Rend aussi le jour UTC de la dernière écriture : c'est lui qui dit si la
    journée doit repartir à zéro ou continuer. Le déduire de l'horloge seule
    ferait repartir une journée entamée avec ses compteurs remis à neuf.
    """
    ligne = conn.execute(
        """SELECT jour, solde, solde_ouverture, sessions_jouees,
                  sessions_perdues_daffilee, jour_utc, reancrages,
                  derniere_bougie, session_pas_joues, session_engagees,
                  session_gain_vise, dernier_trade_pair,
                  dernier_trade_ts_sec, solde_broker_ancre,
                  compteurs, demarre_ts
           FROM plan_etat WHERE campagne = ?""", (campagne,)).fetchone()
    if ligne is None:
        return None
    etat = Etat(plan=plan, solde=float(ligne[1]), jour=int(ligne[0]))
    etat.journee = Journee(plan=plan, solde=float(ligne[2]))
    etat.journee.solde = float(ligne[1])
    etat.journee.sessions_jouees = int(ligne[3])
    etat.caler_la_cible()
    etat.sessions_perdues_daffilee = int(ligne[4])
    etat.reancrages = [tuple(x) for x in json.loads(ligne[6])]
    etat.derniere_bougie = {k: int(v) for k, v
                            in json.loads(ligne[7]).items()}
    if ligne[11] is not None and ligne[12] is not None:
        # Sans cette reprise, un redémarrage rendrait le pas suivant
        # immédiatement éligible et l'on rejouerait le pari corrélé que la
        # règle d'indépendance existe pour empêcher.
        etat.dernier_trade = (str(ligne[11]), int(ligne[12]))
    if ligne[13] is not None:
        etat.solde_broker_ancre = float(ligne[13])
    # Les compteurs d'activité. Absents d'un état écrit avant la migration
    # v9 : on repart de zéro plutôt que d'échouer — perdre une mesure est
    # moins grave que refuser de reprendre un plan en cours.
    sauve = json.loads(ligne[14] or "{}")
    for nom, valeur in sauve.items():
        if nom in Etat.COMPTEURS:
            setattr(etat, nom, int(valeur))
    # ⚠ La quarantaine DOIT survivre au redémarrage. Sans cela, un
    # redéploiement remettrait en route exactement la boucle qu'elle existe
    # pour arrêter — et les redéploiements sont fréquents.
    etat.quarantaine = {str(k): int(v)
                        for k, v in (sauve.get("_quarantaine") or {}).items()}
    etat.refus_daffilee = {str(k): int(v)
                           for k, v in (sauve.get("_refus") or {}).items()}
    etat.dernier_refus_ts = {
        str(k): int(v) for k, v in (sauve.get("_refus_ts") or {}).items()}
    # Le compte des récidives DOIT survivre : sans lui, chaque redéploiement
    # ramènerait la peine à une heure et l'escalade ne servirait à rien.
    etat.quarantaines_subies = {
        str(k): int(v) for k, v in (sauve.get("_quarantaines") or {}).items()}
    etat.session_suspendue = sauve.get("_session_suspendue") or None
    mode_strict = sauve.get("_strict") or {}
    etat.strict_palier = int(mode_strict.get("palier") or 0)
    etat.strict_depuis_ts = int(mode_strict.get("depuis") or 0)
    etat.strict_ecartes = relire_les_ecartes(mode_strict)
    etat.lecture_ecartes = relire_les_ecartes(sauve.get("_lecture"))
    if sauve.get("_apprentissage"):
        try:
            etat.apprentissage = Apprentissage.from_dict(sauve["_apprentissage"])
        except Exception as erreur:              # noqa: BLE001
            # Un format ancien ne doit pas empêcher la reprise : le prochain
            # rejeu le remplacera.
            log.warning("Apprentissage sauvé illisible : %s", erreur)
    # Absent d'un état écrit avant ce compteur : zéro, ce qui est juste pour
    # la journée en cours de v2 (une session jouée, perdue).
    etat.journee.sessions_gagnees = min(
        int(sauve.get("_gagnees_jour") or 0), etat.journee.sessions_jouees)
    etat.demarre_ts = int(ligne[15] or 0)
    etat.journee_utc = int(sauve.get("_journee_utc") or 0)
    etat.activite = {int(h): {str(k): int(n) for k, n in v.items()}
                     for h, v in (sauve.get("_activite") or {}).items()}
    pas, engagees, gain = int(ligne[8]), json.loads(ligne[9]), float(ligne[10])
    if pas or engagees:
        # Une session était en cours. On la reconstruit telle quelle : même
        # échelle, mêmes mises déjà engagées, même profondeur atteinte.
        # Au pas maximal du moment, ou au-delà pour une session commencée
        # sous un réglage plus long : `_assembler` la clôt alors.
        session = Session(echelle=Echelle(
            payout_pct=92, gain_vise=gain,
            pas_max=max(pas_max_de_la_martingale(), pas)))
        session.pas_joues = pas
        session.engagees = [float(x) for x in engagees]
        etat.session = session
    return etat, int(ligne[5])


def _lignes_8e(ordres, ligne) -> list[str]:
    """Les ordres réels que 8e aurait gardés, et ceux qu'il aurait écartés.

    Le critère est mesuré sur chaque ordre (contexte « obstacle_inverse »),
    qu'il soit exigé ou non : c'est ce qui permet de le juger sur de vrais
    ordres avant de l'activer.
    """
    gardes, ecartes = [], []
    for e in ordres:
        obstacle = (e.brut or {}).get("contexte", {}).get("obstacle_inverse")
        if obstacle is None:
            continue
        (gardes if obstacle >= 3 else ecartes).append(e)
    if not gardes and not ecartes:
        return []
    sortie = ["\n<b>Critère 8e</b> — niveau cassé devant le trade, sur les "
              "ordres réels"]
    if gardes:
        sortie.append(ligne("8e ✅ gardés", gardes))
    if ecartes:
        sortie.append(ligne("8e ⛔ qu'il aurait écartés", ecartes))
    return sortie


def _contexte_de(e) -> dict:
    return (e.brut or {}).get("contexte", {}) or {}


def _lignes_marques(ordres, ligne, maintenant_sec: int) -> list[str]:
    """Les filtres en marquage depuis le 02/12 : les ordres qu'ils auraient
    écartés, joués et étiquetés, contre les autres ordres de la même période
    QUI ONT LEUR MESURE. Avant le regard (100 ordres marqués par un filtre,
    ou le 31/12), des comptes seulement ; au regard, les taux et le verdict.
    Puis la combinaison pré-inscrite le 02/12."""
    from math import erfc, sqrt

    periode = [e for e in ordres if _contexte_de(e).get("marquage")]
    if not periode:
        return []
    sortie = ["\n<b>Filtres en marquage</b> (depuis le 02/12 : leurs "
              "signaux sont joués et étiquetés)"]
    for cle, nom in MARQUES:
        lus = [(e, marque(cle, _contexte_de(e))) for e in periode]
        marques = [e for e, m in lus if m]
        autres = [e for e, m in lus if m is False]
        if not marques and not autres:
            continue              # pas encore mesuré sur un ordre
        if avant_le_regard(cle, len(marques), maintenant_sec):
            sortie.append(
                f"{nom} : {len(marques)} ordre(s) marqué(s) sur "
                f"{len(marques) + len(autres)} ; aucun taux avant le regard "
                f"({libelle_du_regard(cle)})")
            continue
        if len(marques) < 20 or len(autres) < 20:
            sortie.append(f"{nom} : {len(marques)} ordre(s) marqué(s), "
                          f"{len(autres)} non marqué(s) : trop peu pour "
                          "conclure")
            continue
        sortie += [ligne(f"{nom} ⚑ marqués", marques),
                   ligne(f"{nom}, non marqués", autres)]
        n1, n2 = len(marques), len(autres)
        p1 = sum(e.resultat == "win" for e in marques) / n1
        p2 = sum(e.resultat == "win" for e in autres) / n2
        p = (p1 * n1 + p2 * n2) / (n1 + n2)
        ecart = sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
        z = (p2 - p1) / ecart if ecart else 0.0
        p_uni = 0.5 * erfc(z / sqrt(2))
        sortie.append(
            f"→ les ordres marqués perdent nettement plus (p = {p_uni:.3f}) : "
            "le protocole rétablit le filtre bloquant, sur votre accord"
            if p_uni <= 0.05 else
            f"→ pas d'écart établi (p = {p_uni:.3f}) : le filtre n'est pas "
            "rétabli, ses signaux restent joués")
    return sortie + _lignes_combinaison(periode, ligne, maintenant_sec)


def _lignes_combinaison(periode, ligne, maintenant_sec: int) -> list[str]:
    """La combinaison pré-inscrite le 02/12 : les ordres sans aucune marque
    de 02 h, de niveau évident ni de prix pas étiré, contre le reste. Regard
    le 24/12 (`REGARD_FIXE_UTC`, avenant du 07/12) ; la barre est 55 %."""
    from math import erfc, sqrt

    from maxprofit.apprentissage.lecons import SEUIL

    lus = [(e, [marque(nom, _contexte_de(e)) for nom in COMBINAISON_MARQUES])
           for e in periode]
    propres = [e for e, m in lus if None not in m and not any(m)]
    reste = [e for e, m in lus if None not in m and any(m)]
    if not propres and not reste:
        return []
    nom = "Combinaison (ni 02 h, ni niveau évident, prix étiré)"
    if avant_le_regard("combinaison", len(reste), maintenant_sec):
        return [f"{nom} : {len(propres)} ordre(s) sans aucune marque sur "
                f"{len(propres) + len(reste)} ; aucun taux avant le regard "
                f"({libelle_du_regard('combinaison')})"]
    if len(propres) < 20 or len(reste) < 20:
        return [f"{nom} : {len(propres)} ordre(s) sans marque, {len(reste)} "
                "marqué(s) : trop peu pour conclure"]
    n = len(propres)
    taux = sum(e.resultat == "win" for e in propres) / n
    z = (taux - SEUIL) / sqrt(SEUIL * (1 - SEUIL) / n)
    p_uni = 0.5 * erfc(z / sqrt(2))
    return [ligne(f"{nom} ✓ sans marque", propres),
            ligne(f"{nom}, le reste", reste),
            (f"→ la combinaison atteint la barre de "
             f"{100 * BARRE_COMBINAISON:.0f} % " if taux >= BARRE_COMBINAISON
             else f"→ la combinaison reste sous la barre de "
             f"{100 * BARRE_COMBINAISON:.0f} % ")
            + f"(contre le seuil de rentabilité : p = {p_uni:.3f})"]


def _lignes_series(ordres) -> list[str]:
    """Les pertes d'affilée : viennent-elles plus souvent que le hasard ?

    Demandé le 2026-10-03 : « je ne veux pas de deux lost consécutives ».
    Deux causes possibles, deux remèdes différents :
    - les pertes sont INDÉPENDANTES : deux d'affilée arrivent avec la
      probabilité q² (q = taux de perte), et seul un meilleur taux de
      réussite les rend plus rares ;
    - les pertes s'ENCHAÎNENT (un marché qui ne respecte plus les zones
      pendant un moment) : la perte qui suit une perte est plus fréquente
      que la moyenne, et une pause après une perte les éviterait.
    Les ordres sont pris dans l'ordre des clics, toutes paires confondues.
    """
    n = len(ordres)
    if n < 2:
        return []
    perdus = [e.resultat == "loose" for e in ordres]
    q = sum(perdus) / n
    apres_perte = [b for a, b in zip(perdus, perdus[1:]) if a]
    apres_gain = [b for a, b in zip(perdus, perdus[1:]) if not a]
    # Les séries maximales de pertes.
    series, courante = [], 0
    for x in perdus + [False]:
        if x:
            courante += 1
        elif courante:
            series.append(courante)
            courante = 0

    def attendu(k):
        # Espérance exacte, pertes indépendantes de taux q, du nombre de
        # séries d'au moins k pertes : une série commence au premier ordre,
        # ou juste après un gain.
        return 0.0 if n < k else q ** k + (n - k) * (1 - q) * q ** k

    sortie = ["\n<b>Pertes d'affilée</b> (ordres dans l'ordre des clics)",
              f"Taux de perte moyen : {q:.0%} sur {n} ordres"]
    if apres_perte:
        sortie.append(f"Juste après une perte : {sum(apres_perte)}/"
                      f"{len(apres_perte)} perdus "
                      f"(<b>{sum(apres_perte) / len(apres_perte):.0%}</b>)")
    if apres_gain:
        sortie.append(f"Juste après un gain : {sum(apres_gain)}/"
                      f"{len(apres_gain)} perdus "
                      f"({sum(apres_gain) / len(apres_gain):.0%})")
    apres_deux = [c for a, b, c in zip(perdus, perdus[1:], perdus[2:])
                  if a and b]
    if apres_deux:
        sortie.append(f"Juste après 2 pertes : {sum(apres_deux)}/"
                      f"{len(apres_deux)} perdus "
                      f"({sum(apres_deux) / len(apres_deux):.0%})")
    sortie += _lignes_renfort(ordres, perdus)
    for k in (2, 3):
        vues = sum(1 for s in series if s >= k)
        sortie.append(f"Séries de {k} pertes ou plus : {vues} "
                      f"(le hasard en donnerait {attendu(k):.1f})")
    sortie.append(f"Plus longue série : {max(series, default=0)} perte(s)")
    sortie += _lignes_pause_rejouee(ordres)
    n1, n2 = len(apres_perte), len(apres_gain)
    if n1 < 10 or n2 < 10:
        sortie.append("→ trop peu d'ordres pour conclure (10 après une "
                      "perte et 10 après un gain au minimum)")
        return sortie
    p1, p2 = sum(apres_perte) / n1, sum(apres_gain) / n2
    p = (p1 * n1 + p2 * n2) / (n1 + n2)
    ecart_type = (p * (1 - p) * (1 / n1 + 1 / n2)) ** 0.5
    z = (p1 - p2) / ecart_type if ecart_type else 0.0
    if z >= 1.96:
        sortie.append(f"→ les pertes S'ENCHAÎNENT au-delà du hasard "
                      f"(z = {z:.1f}) : une pause après une perte est à "
                      f"étudier")
    else:
        sortie.append(f"→ pas d'enchaînement au-delà du hasard "
                      f"(z = {z:.1f}, sous 2) : seules de meilleures "
                      f"entrées rendront les doubles pertes plus rares")
    return sortie


def _profit_de(e) -> float:
    """Ce que l'ordre a rapporté (> 0) ou coûté (< 0), en $."""
    if e.profit is not None:
        return float(e.profit)
    if e.resultat == "win":
        return e.mise * (e.payout_broker_pct or e.payout_flux_pct
                         or 92.0) / 100
    return -e.mise


def _lignes_renfort(ordres, perdus) -> list[str]:
    """Le renfort après deux pertes, vu sur les ordres réels.

    En étude (non appliqué) : parmi les ordres pris juste après
    `RENFORT_ETUDIE_APRES` pertes d'affilée, ceux qu'il aurait gardés (ni
    contre l'heure en cours ni écartés par une leçon) contre ceux qu'il
    aurait écartés, et ce que les écarter aurait changé au solde. Seuls
    comptent les ordres pris quand ces deux filtres marquaient (depuis le
    05/12) : avant, leurs signaux n'étaient pas joués du tout.

    Appliqué : les ordres qu'il écarte ne sont plus joués, et seuls ceux
    qu'il a laissés partir (contexte `renfort`) se mesurent.
    """
    if RENFORT_APRES_PERTES is not None:
        sous = [p for e, p in zip(ordres, perdus)
                if _contexte_de(e).get("renfort")]
        if not sous:
            return []
        return [f"Pris sous le renfort après {RENFORT_APRES_PERTES} pertes "
                f"(ni contre l'heure ni contre une leçon) : {sum(sous)}/"
                f"{len(sous)} perdus ({sum(sous) / len(sous):.0%})"]
    seuil = RENFORT_ETUDIE_APRES
    regimes = (REGIME_DES_MARQUES["contre_heure"], REGIME_DES_MARQUES["lecon"])
    gardes, ecartes = [], []
    pertes = 0
    for e, perdu in zip(ordres, perdus):
        ctx = _contexte_de(e)
        if pertes >= seuil and all(ctx.get(r) for r in regimes):
            marque = any(ctx.get(m) for m in MARQUES_EPROUVEES)
            (ecartes if marque else gardes).append(e)
        pertes = pertes + 1 if perdu else 0
    entete = (f"Renfort après {seuil} pertes (en étude, pas appliqué), sur "
              f"les ordres pris juste après {seuil} pertes : ")
    if not gardes and not ecartes:
        return [entete + "aucun ordre encore"]

    def taux(liste):
        if not liste:
            return "aucun"
        g = sum(e.resultat == "win" for e in liste)
        return f"{g}/{len(liste)} gagnés ({g / len(liste):.0%})"
    effet = -sum(_profit_de(e) for e in ecartes)
    return [entete + f"ceux qu'il aurait gardés {taux(gardes)}, ceux qu'il "
            f"aurait écartés {taux(ecartes)} ; les écarter aurait changé le "
            f"solde de <b>{effet:+.2f} $</b>"]


def _lignes_contacts(ordres, ligne) -> list[str]:
    """Le taux RÉEL selon le rang du contact avec la zone, compté comme sur
    l'image. Jusqu'au 27/12 cette section lisait le compteur de la stratégie,
    qui n'en compte pas (`apprentissage.contacts`) : ces ordres-là n'ont pas la
    mesure, /series la relit dans les bougies."""
    from maxprofit.apprentissage.lecons import RANG_MAX, rang_du_contact
    par_rang: dict[int, list] = {}
    for e in ordres:
        v = _contexte_de(e).get("contact_rang")
        if v is not None:
            par_rang.setdefault(min(RANG_MAX, int(v)), []).append(e)
    if not par_rang:
        return []
    return (["\n<b>Par contact avec la zone</b> (comptés comme sur l'image, "
             "ordres depuis le 27/12)"]
            + [ligne(rang_du_contact(k)
                     + (" ou plus" if k == RANG_MAX else ""), v)
               for k, v in sorted(par_rang.items())])


def _lignes_pause_rejouee(ordres) -> list[str]:
    """La pause après `PAUSE_ETUDIEE_APRES` pertes, rejouée sur les ordres
    réels pris dans l'ordre des clics : c'est son étude, tant que la course
    ne l'applique pas (depuis le 09/12).

    Demandé le 08/12 : « en quoi ça évite une troisième perte ? ». Elle ne
    l'empêche pas à coup sûr : l'ordre pris à la reprise peut perdre. Elle
    écarte les ordres qui suivent deux pertes, jusqu'au premier gagnant
    compris : elle évite les pertes tombées pendant la pause et coûte le
    gain qui la lève. Le solde des deux dit si elle vaut quelque chose ici.

    Non appliquée, la course joue ces ordres : le rejeu dit ce qu'ils ont
    rapporté ou coûté. ⚠ En direct, elle suivrait à blanc TOUS les signaux,
    pas seulement les ordres joués un par un. ⚠ Elle était appliquée du
    08/12 au 09/12 : si elle s'est déclenchée, le premier ordre de la
    reprise est compté à tort comme écarté.

    Appliquée, elle écarte ces ordres pour de bon : le journal ne les
    contient plus, le rejeu n'a plus de sens, et ce sont les compteurs à
    blanc de /etat qui la jugent.
    """
    if PERTES_AVANT_PAUSE is not None:
        return [f"La pause après {PERTES_AVANT_PAUSE} pertes est appliquée : "
                f"les compteurs à blanc de /etat disent ce qu'elle évite"]
    seuil = PAUSE_ETUDIEE_APRES
    pertes, en_pause = 0, False
    evitees = manques = 0
    effet = 0.0
    for e in ordres:
        perdu = e.resultat == "loose"
        if en_pause:
            effet -= _profit_de(e)
            if perdu:
                evitees += 1
            else:
                manques += 1
                en_pause, pertes = False, 0
            continue
        pertes = pertes + 1 if perdu else 0
        en_pause = pertes >= seuil
    entete = (f"La pause après {seuil} pertes (en étude, pas appliquée), "
              f"rejouée sur ces ordres : ")
    if evitees + manques == 0:
        return [entete + "jamais déclenchée"]
    return [entete + f"{evitees} perte(s) évitée(s), {manques} gain(s) "
            f"manqué(s), effet sur le solde <b>{effet:+.2f} $</b>"]


def _pip(prix: float) -> float:
    return 0.01 if prix > 20 else 0.0001


def texte_de_l_ouverture(prix_signal: float, call: bool, execution) -> str:
    """Le prix auquel le broker a RÉELLEMENT ouvert l'ordre, face au signal.

    Le graphique et la légende montrent la clôture de la bougie M1 qui a
    décidé l'ordre. Le broker, lui, ouvre au prix du clic, quelques secondes
    plus tard : c'est ce prix qu'affiche sa ligne d'ordre, et c'est lui qui
    décide du gain. L'écart se lit en pips, dans le sens du trade : une
    vente ouverte plus bas que le signal, ou un achat plus haut, part en
    retard.
    """
    ouvert = getattr(execution, "prix_entree", None)
    if not ouvert or not prix_signal:
        return ""
    ecart = (ouvert - prix_signal) / _pip(prix_signal)
    defaveur = ecart > 0 if call else ecart < 0
    sens = ("en notre défaveur" if defaveur and abs(ecart) >= 0.05
            else "en notre faveur" if abs(ecart) >= 0.05 else "identique")
    return (f"\nouvert par le broker à {ouvert:.5f} ({ecart:+.1f} pip, "
            f"{sens})")


def texte_du_rapprochement(ordres, capital: float, solde_plan: float,
                           solde_broker: float | None,
                           ancre: float | None) -> str:
    """D'où vient l'écart entre le solde du plan et celui du broker.

    Le plan vaut `capital + somme des profits du journal`. Le broker bouge
    de tout ce qui passe sur le compte. Leur écart a donc deux parts :
    - celle du LANCEMENT : le capital choisi n'était pas le solde du compte
      à cet instant. Elle ne bouge jamais et ne signale rien ;
    - la DÉRIVE depuis : de l'argent a bougé sans passer par notre journal
      (trade à la main, ordre non journalisé) ou un profit a été mal relu.
    Seule la dérive est un problème. Les ordres dont le profit noté ne
    correspond pas à la mise et au payout sont listés pour la trouver.
    """
    if solde_broker is None:
        return ""
    ecart = solde_broker - solde_plan
    lignes = ["\n<b>Rapprochement plan ↔ broker</b> (campagne en cours)",
              f"Plan {solde_plan:.2f} $ · broker {solde_broker:.2f} $ · "
              f"écart {ecart:+.2f} $"]
    derive = ecart
    if ancre is not None:
        depart = ancre - capital
        derive = ecart - depart
        lignes.append(f"Au lancement : capital {capital:.2f} $, broker "
                      f"{ancre:.2f} $ → écart de départ {depart:+.2f} $")
    suspects = []
    for e in ordres:
        if not e.accepte:
            continue
        pct = e.payout_broker_pct or e.payout_flux_pct
        quand = datetime.fromtimestamp(e.clic_ts_ms / 1000, timezone.utc)
        nom = f"{e.pair.replace('_otc', '')} {quand:%d/%m %H:%M}"
        if e.resultat not in ("win", "loose", "draw"):
            suspects.append(f"• {nom} : non dénoué, compté {-e.mise:+.2f} $")
        elif e.resultat == "win" and pct and e.profit is not None and \
                abs(e.profit - e.mise * pct / 100) > 0.02:
            suspects.append(f"• {nom} : gain noté {e.profit:+.2f} $ pour "
                            f"{e.mise:.2f} $ misés à {pct:.0f} % (attendu "
                            f"{e.mise * pct / 100:+.2f} $)")
        elif e.resultat == "loose" and e.profit is not None and \
                abs(e.profit + e.mise) > 0.02:
            suspects.append(f"• {nom} : perte notée {e.profit:+.2f} $ pour "
                            f"{e.mise:.2f} $ misés")
    if ancre is not None and abs(derive) <= 0.02 and not suspects:
        lignes.append("→ l'écart date du lancement : aucun ordre n'est mal "
                      "compté, et rien n'a bougé sur le compte en dehors du "
                      "bot")
        return "\n".join(lignes)
    if ancre is not None:
        lignes.append(f"→ dérive depuis le lancement : <b>{derive:+.2f} $"
                      f"</b> (positive : le compte a plus que le plan)")
    if suspects:
        lignes.append("Ordres dont le profit noté ne colle pas :")
        lignes += suspects[-10:]
    elif ancre is not None:
        lignes.append("Aucun ordre du journal n'est mal compté : la dérive "
                      "vient d'un mouvement hors du bot (trade à la main, "
                      "ordre jamais journalisé)")
    return "\n".join(lignes)


def texte_des_ouvertures(ordres) -> list[str]:
    """Le prix d'ouverture du broker face au prix attendu au clic."""
    ecarts = []
    for e in ordres:
        if e.prix_entree and e.prix_attendu:
            d = (e.prix_entree - e.prix_attendu) / _pip(e.prix_attendu)
            ecarts.append(d if e.sens == "call" else -d)
    if not ecarts:
        return []
    ecarts.sort()
    contre = sum(1 for d in ecarts if d > 0.05)
    return ["\n<b>Prix d'ouverture</b> (broker face au prix lu au clic)",
            f"Écart médian {ecarts[len(ecarts) // 2]:+.1f} pip dans le sens "
            f"du trade (positif = ouvert en notre défaveur) ; "
            f"{contre}/{len(ecarts)} ordres ouverts en notre défaveur"]


def texte_du_bilan(executions, maintenant_sec: int,
                   recent_h: int = 48) -> str:
    """Le taux de réussite RÉEL des ordres, et s'il a changé.

    Répond à « on perd plus souvent qu'avant ? » avec des chiffres, et dit
    si l'écart dépasse ce que le hasard produit sur si peu d'ordres — deux
    choses qu'une impression de série ne distingue pas.
    """
    from maxprofit.apprentissage.lecons import SEUIL, wilson

    ordres = sorted((e for e in executions
                     if e.accepte and e.resultat in ("win", "loose")),
                    key=lambda e: e.clic_ts_ms)
    if not ordres:
        return "📒 Aucun ordre dénoué dans la campagne."

    def ligne(nom, liste):
        n = len(liste)
        g = sum(e.resultat == "win" for e in liste)
        bas, haut = wilson(g, n, 1.96)
        return (f"{nom} : {g}/{n} gagnés, <b>{g / n:.0%}</b> "
                f"(entre {bas:.0%} et {haut:.0%} à 95 %)")

    coupure = (maintenant_sec - recent_h * 3600) * 1000
    recents = [e for e in ordres if e.clic_ts_ms >= coupure]
    anciens = [e for e in ordres if e.clic_ts_ms < coupure]
    lignes = [f"📒 <b>Bilan des ordres</b> — seuil de rentabilité "
              f"{SEUIL:.1%} par ordre",
              ligne("Depuis le début", ordres)]
    if recents and anciens:
        lignes += [ligne(f"Dernières {recent_h} h", recents),
                   ligne("Avant", anciens)]
        n1, n2 = len(recents), len(anciens)
        p1 = sum(e.resultat == "win" for e in recents) / n1
        p2 = sum(e.resultat == "win" for e in anciens) / n2
        p = (p1 * n1 + p2 * n2) / (n1 + n2)
        ecart_type = (p * (1 - p) * (1 / n1 + 1 / n2)) ** 0.5
        z = (p1 - p2) / ecart_type if ecart_type else 0.0
        if abs(z) >= 1.96:
            lignes.append(f"→ la {'baisse' if z < 0 else 'hausse'} DÉPASSE "
                          f"ce que le hasard explique (|z| = {abs(z):.1f})")
        else:
            lignes.append(f"→ écart compatible avec le hasard sur {n1} + "
                          f"{n2} ordres (|z| = {abs(z):.1f}, sous 2)")
    par_pas: dict[int, list] = {}
    for e in ordres:
        pas = (e.brut or {}).get("contexte", {}).get("pas")
        if pas:
            par_pas.setdefault(int(pas), []).append(e)
    if par_pas:
        lignes.append("\n<b>Par pas</b> (ordres récents seulement)")
        lignes += [ligne(f"pas {k}", v) for k, v in sorted(par_pas.items())]
    lignes += _lignes_contacts(ordres, ligne)
    lignes += _lignes_8e(ordres, ligne)
    lignes += _lignes_marques(ordres, ligne, maintenant_sec)
    lignes += _lignes_series(ordres)
    lignes += texte_des_ouvertures(ordres)
    par_paire: dict[str, list] = {}
    for e in ordres:
        par_paire.setdefault(e.pair, []).append(e)
    lignes.append("\n<b>Par paire</b> (⚠ = perdante PROUVÉE à 95 %)")
    # La meilleure d'abord (taux, puis nombre d'ordres).
    for paire, liste in sorted(
            par_paire.items(),
            key=lambda kv: (-sum(e.resultat == "win" for e in kv[1])
                            / len(kv[1]), -len(kv[1]))):
        g = sum(e.resultat == "win" for e in liste)
        # ⚠ Seulement une paire PROUVÉE perdante : même le haut de son
        # intervalle à 95 % sous le seuil. Le signal était « sous le seuil
        # sur 5 ordres » : EURUSD à 4/9 était marquée, alors que 4/9 est
        # compatible avec 73 % de réussite — de quoi retirer à tort la paire
        # la mieux validée de la stratégie.
        alerte = " ⚠" if wilson(g, len(liste), 1.96)[1] < SEUIL else ""
        lignes.append(f"{paire.replace('_otc', '')} : {g}/{len(liste)} "
                      f"({g / len(liste):.0%}){alerte}")
    return "\n".join(lignes)


def texte_du_plan(course, maintenant: int | None = None) -> str:
    """`/plan` : le plan et ses ordres, rien d'autre. Demandé le 20/12 :
    « /etat affiche beaucoup trop de choses »."""
    if course is None:
        return ("🎯 <b>Plan</b> : course indisponible (pas lancée, ou en "
                "reprise). /etat dit pourquoi.")
    maintenant = int(time.time() if maintenant is None else maintenant)
    e, plan = course.etat, course.etat.plan
    j = e.journee
    var = 100 * (e.solde / plan.capital_initial - 1) if plan.capital_initial else 0
    lignes = [f"🎯 <b>Plan</b> — campagne {course.journal.campagne}",
              f"Jour <b>{e.jour}/{plan.jours}</b> · solde <b>{e.solde:.2f} $</b> "
              f"(départ {plan.capital_initial:.2f} $, {var:+.1f} %)"]
    if j is not None:
        lignes.append(
            f"Aujourd'hui : sessions "
            f"{_sessions_du_jour(j, plan.sessions_par_jour)} · journée "
            f"{j.resultat_pct:+.2f} %"
            + (f" · cible {j.cible:.2f} $ (manque {j.manque:.2f} $)"
               if j.cible is not None else ""))
    if plan.objectif_journalier_pct is not None:
        lignes.append(f"Fin du plan visée : {course.capital_vise():.2f} $")
    s = e.session
    if e.trade_en_cours is not None:
        paire, sens, mise, expire = e.trade_en_cours
        lignes.append(f"⏳ Ordre en cours : {paire} {sens.upper()} {mise:.2f} $, "
                      f"dénouement dans {max(0, expire - maintenant)} s")
    if s is not None:
        lignes.append(f"Session en cours : pas {s.pas_joues + 1}/"
                      f"{s.echelle.pas_max}, prochaine mise "
                      f"{s.mise_courante():.2f} $")
    else:
        lignes.append(f"Aucune session en cours · martingale à "
                      f"{course.pas_max} pas")
    try:
        ordres = [x for x in course.journal.toutes()
                  if x.accepte and x.resultat in ("win", "loose", "draw")]
    except Exception as erreur:                  # noqa: BLE001
        ordres = []
        lignes.append(f"⚠ journal illisible ({erreur})")
    if ordres:
        g = sum(x.resultat == "win" for x in ordres)
        serie = pire = 0
        for x in ordres:
            serie = serie + 1 if x.resultat == "loose" else 0
            pire = max(pire, serie)
        lignes.append(
            f"Ordres de la campagne : {g}/{len(ordres)} gagnés "
            f"({100 * g / len(ordres):.0f} %) · profit "
            f"{sum(x.profit or 0 for x in ordres):+.2f} $ · pertes "
            f"d'affilée : {serie} en cours, {pire} au plus")
        lignes.append("Derniers ordres :")
        for x in ordres[-8:][::-1]:
            heure = time.strftime("%d/%m %H:%M",
                                  time.gmtime((x.clic_ts_ms or 0) / 1000))
            icone = {"win": "✅", "loose": "❌"}.get(x.resultat, "➖")
            lignes.append(f"  {icone} {heure} {x.pair.replace('_otc', '')} "
                          f"{x.sens.upper()} {x.mise:.2f} $ → "
                          f"{x.profit or 0:+.2f} $")
    else:
        lignes.append("Aucun ordre soldé dans cette campagne.")
    if mode_strict_actif(maintenant) and RENFORT_APRES_PERTES is None:
        try:
            marques = course.marques_du_mode_strict()
        except Exception:                        # noqa: BLE001
            marques = ()
        lignes.append(
            f"🛡 Mode strict après {MODE_STRICT_APRES_PERTES} pertes "
            f"d'affilée : évite "
            + texte_de_ce_que_le_mode_strict_evite(marques)
            + f" ; après {MODE_STRICT_CONTACTS_APRES_PERTES} : aussi "
            f"{ZONE_DEJA_TOUCHEE}"
            + (". Il n'entre que sur une englobante M1"
               if course.englobante_en_strict else "")
            + (f" — EN VIGUEUR ({course._pertes_vues} pertes d'affilée)"
               if course._renfort_actif else "")
            + " (/strict l'analyse)")
    lignes.append(
        f"🧠 Lecture du marché, à tout moment : pas d'ordre dès "
        f"{LECTURE_SIGNES_MIN} signes contraires sur 5 — "
        + compte_des_ecartes(course.etat.lecture_ecartes))
    if course.recalage is not None:
        lignes.append(course.recalage.ligne())
    return "\n".join(lignes)


def series(course, ouvrir=None) -> str:
    """`/series` : ce qui nous fait perdre, sur SA propre connexion (voir
    `live.series`)."""
    if course is None:
        return "Course indisponible."
    from pathlib import Path

    from maxprofit.live.series import texte
    from maxprofit.store.db import open_read_only
    conn = ouvrir() if ouvrir else open_read_only(Path("lecture"))
    try:
        ordres = sorted(
            (e for e in JournalExecution(conn, course.journal.campagne).toutes(
                course.campagnes_precedentes)
             if e.accepte and e.resultat in ("win", "loose")),
            key=lambda e: e.clic_ts_ms)
        contextes = contextes_relus(
            ordres, lambda p, a, b: MarketReader(conn).candles(p, 60, a, b),
            course._contacts_relus)
    finally:
        try:
            conn.close()
        except Exception:                        # noqa: BLE001
            pass
    appris = course.etat.apprentissage
    return texte(ordres, contextes, getattr(appris, "suspects", None),
                 _profit_de)


def strict(course, ouvrir=None) -> str:
    """`/strict` : l'analyse du mode strict dès son lancement, sur SA propre
    connexion comme /bilan (voir `live.mode_strict`)."""
    if course is None:
        return "Course indisponible."
    from pathlib import Path

    from maxprofit.store.db import open_read_only
    maintenant = int(time.time())
    courante = course.journal.campagne
    precedentes = tuple(dict.fromkeys(
        c for c in course.campagnes_precedentes if c and c != courante))
    conn = ouvrir() if ouvrir else open_read_only(Path("lecture"))
    try:
        campagnes = [JournalExecution(conn, c).toutes()
                     for c in (*precedentes, courante)]
        ordres = [e for liste in campagnes for e in liste
                  if e.accepte and e.resultat in ("win", "loose")
                  and _contexte_de(e).get("marquage")]
        contextes = contextes_relus(
            ordres, lambda p, a, b: MarketReader(conn).candles(p, 60, a, b),
            course._contacts_relus)
        # Ceux des campagnes d'avant une relance, dans leur état sauvé ; ceux
        # de la campagne en cours, en mémoire (l'état sauvé a dix minutes).
        ecartes = []
        if precedentes:
            for (compteurs,) in conn.execute(
                    f"""SELECT compteurs FROM plan_etat
                        WHERE campagne IN ({", ".join("?" * len(precedentes))})
                          AND maj_ts_sec >= ?""",
                    (*precedentes, MODE_STRICT_DEPUIS_UTC)).fetchall():
                ecartes += relire_les_ecartes(
                    json.loads(compteurs or "{}").get("_strict"))
    finally:
        try:
            conn.close()
        except Exception:                        # noqa: BLE001
            pass
    ecartes += list(course.etat.strict_ecartes)
    marques = (course._marques_strictes[1] if course._marques_strictes
               else marques_ou_l_on_perd(ordres))
    n = course._pertes_vues
    if course._seuil_renfort() is None:
        etat = "coupé (MODE_STRICT=0 sur Render)"
    elif course.etat.strict_palier:
        etat = (f"EN VIGUEUR depuis "
                f"{duree(maintenant - course.etat.strict_depuis_ts)}, {n} "
                f"pertes d'affilée")
    else:
        etat = f"pas en vigueur ({n} perte(s) d'affilée)"
    return texte_de_l_analyse(
        campagnes, ecartes, maintenant=maintenant,
        depuis=MODE_STRICT_DEPUIS_UTC, seuil=MODE_STRICT_APRES_PERTES,
        palier_contacts=MODE_STRICT_CONTACTS_APRES_PERTES, etat=etat,
        evite=texte_de_ce_que_le_mode_strict_evite(marques),
        evite_ensuite=ZONE_DEJA_TOUCHEE,
        entree=ENTREE_DU_MODE_STRICT if course.englobante_en_strict else "",
        laisse=ordres_que_le_mode_strict_laisse(contextes, marques),
        libelles={**dict(MARQUES), "elan_30m": "Élan 30 min contre le trade",
                  "cassure_m1": "Cassure M1 (creux d'une minute cassé, "
                                "clôture au-delà)",
                  "contact_vu": "Zone déjà touchée (90 min)",
                  "contact": "Ancien compteur de contacts (avant le 27/12)"})


def bilan(course, ouvrir=None) -> str:
    """`/bilan` : les ordres réels du journal, sur SA propre connexion."""
    if course is None:
        return "Course indisponible."
    from pathlib import Path

    from maxprofit.store.db import open_read_only
    conn = ouvrir() if ouvrir else open_read_only(Path("lecture"))
    try:
        journal = JournalExecution(conn, course.journal.campagne)
        texte = texte_du_bilan(
            journal.toutes(getattr(course, "campagnes_precedentes", ())),
            int(time.time()))
        e = getattr(course, "etat", None)
        if e is not None:
            texte += texte_du_rapprochement(
                journal.toutes(), e.plan.capital_initial, e.solde,
                e.solde_broker, e.solde_broker_ancre)
        return texte
    finally:
        try:
            conn.close()
        except Exception:                        # noqa: BLE001
            pass


def issue_reconstituee(execution, bougies, echeance_sec: int) -> bool | None:
    """L'ordre réel, rejugé à une autre échéance, depuis les bougies M1.

    Entrée au prix du broker à l'instant du clic ; sortie à la clôture de la
    dernière bougie finie avant l'échéance — jusqu'à une minute trop tôt, et
    c'est pourquoi la reconstitution est mesurée contre le résultat RÉEL à
    l'échéance jouée avant d'être crue. `None` sans bougie, ou à égalité.
    """
    entree = execution.prix_entree or execution.prix_attendu
    if not entree:
        return None
    t = execution.clic_ts_ms // 1000
    debut_sortie = (t + echeance_sec) // 60 * 60 - 60
    cloture = next((b.close for b in bougies if b.ts_sec == debut_sortie),
                   None)
    if cloture is None or cloture == entree:
        return None
    return (cloture > entree) == (execution.sens == "call")


def texte_des_echeances(executions, lire_bougies, apprentissage,
                        echeances=(300, 600, 900), jouee: int = 900,
                        contextes=None) -> str:
    """Les ordres réels ET le rejeu, jugés à plusieurs échéances, puis selon
    la distance de la nouvelle résistance (`apprentissage.distance`).

    `lire_bougies(paire, debut_sec, fin_sec)` rend les bougies M1 ;
    `contextes`, en regard de `executions`, le contexte de chaque ordre.
    """
    from maxprofit.apprentissage import distance
    from maxprofit.apprentissage.lecons import SEUIL, wilson

    juges = [(e, ctx) for e, ctx in zip(
        executions, contextes or [_contexte_de(e) for e in executions])
        if e.accepte and e.resultat in ("win", "loose")]
    ordres = [e for e, _ in juges]
    trades = []
    lignes = []
    if ordres:
        issues: dict[int, list[bool]] = {sec: [] for sec in echeances}
        accords = []
        for e, ctx in juges:
            t = e.clic_ts_ms // 1000
            bougies = lire_bougies(e.pair, t - 120, t + max(echeances) + 120)
            de_l_ordre = {}
            for sec in echeances:
                issue = issue_reconstituee(e, bougies, sec)
                if issue is not None:
                    de_l_ordre[sec] = issue
                    issues[sec].append(issue)
                    if sec == jouee:
                        accords.append(issue == (e.resultat == "win"))
            trades.append((ctx, de_l_ordre))
        lignes.append(f"\n<b>Ordres réels</b> ({len(ordres)}), issue "
                      f"reconstituée depuis les bougies :")
        for sec in echeances:
            liste = issues[sec]
            if not liste:
                lignes.append(f"{sec // 60:>2} min : bougies manquantes")
                continue
            g, n = sum(liste), len(liste)
            bas, haut = wilson(g, n, 1.96)
            lignes.append(f"{sec // 60:>2} min : <b>{g / n:.0%}</b> "
                          f"({g}/{n}, 95 % : {bas:.0%}–{haut:.0%})")
        reel = sum(e.resultat == "win" for e in ordres)
        if accords:
            lignes.append(
                f"Fidélité : à {jouee // 60} min, la reconstitution est "
                f"d'accord avec le broker sur {sum(accords)}/{len(accords)} "
                f"ordres ({sum(accords) / len(accords):.0%}) — réel "
                f"{reel}/{len(ordres)}.")
    else:
        lignes.append("\nAucun ordre réel dénoué.")
    lignes.append("\n" + (apprentissage.texte_echeances() if apprentissage
                          else "Rejeu : premier apprentissage en attente."))
    lignes.append(
        f"\nLe bot joue toujours {jouee // 60} min : ces chiffres servent à "
        "décider. /indices juge la même règle sur toutes les paires depuis le "
        "06/10. ⚠ À vérifier sur la plateforme : 92 % aussi à 5 et 10 min.")
    return "\n".join([
        f"⏱ <b>Échéances comparées</b> — seuil {SEUIL:.1%}, jouée "
        f"aujourd'hui : {jouee // 60} min", "",
        distance.texte((("Vos ordres", distance.compter(trades)),
                        ("Rejeu", getattr(apprentissage, "par_distance",
                                          None)))), *lignes])


def echeances(course, ouvrir=None) -> str:
    """`/echeances` : 5, 10 et 15 min comparées, sur SA propre connexion. Les
    ordres d'avant le 27/12 ne portent pas la distance de la résistance : elle
    est relue dans leurs bougies (`live.series`)."""
    if course is None:
        return "Course indisponible."
    from pathlib import Path

    from maxprofit.store.db import open_read_only
    conn = ouvrir() if ouvrir else open_read_only(Path("lecture"))
    try:
        lecteur = MarketReader(conn)

        def lire(paire, debut, fin):
            return lecteur.candles(paire, 60, debut, fin)
        journal = JournalExecution(conn, course.journal.campagne)
        ordres = [e for e in journal.toutes(
            getattr(course, "campagnes_precedentes", ()))
            if e.accepte and e.resultat in ("win", "loose")]
        return texte_des_echeances(
            ordres, lire, course.etat.apprentissage,
            jouee=course.strategie.p.expiry_sec,
            contextes=contextes_relus(ordres, lire, course._contacts_relus))
    finally:
        try:
            conn.close()
        except Exception:                        # noqa: BLE001
            pass


def simulation(course) -> str:
    """`/simulation` : le plan simulé, par stratégie et par martingale."""
    from maxprofit.live.simulation import texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte(a.simulations if a else {}, a.jours if a else None)


def laboratoire(course) -> str:
    """`/laboratoire` : les variantes de ZoneH1 jugées hors échantillon."""
    from maxprofit.live.laboratoire import texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte(a.laboratoire if a else None)


def audit(course) -> tuple[str, bytes | None]:
    """`/audit` : le résumé, et la fiche CSV de chaque signal rejoué si le
    rejeu a tourné depuis le démarrage."""
    from maxprofit.live.audit import csv_du_rejeu, texte
    if course is None:
        return "Course indisponible.", None
    a = course.etat.apprentissage
    fichier = None
    memoire = getattr(course, "rejeu_en_memoire", None)
    if memoire:
        exemples, en_direct, fenetre, version = memoire
        fichier = csv_du_rejeu(exemples, en_direct, version, fenetre)
    return texte((a.laboratoire or {}).get("audit") if a else None,
                 fichier is not None), fichier


def stabilite(course) -> str:
    """`/stabilite` : EXP-021 (stabilité dans le temps) et EXP-022 (le
    premier pas)."""
    from maxprofit.live.stabilite import texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte((a.laboratoire or {}).get("stabilite") if a else None)


def potentiel(course) -> str:
    """`/potentiel` : le potentiel de zone, l'expiration dynamique et les
    filtres d'entrée, sur les mêmes entrées confirmées."""
    from maxprofit.live.potentiel import texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte((a.laboratoire or {}).get("potentiel") if a else None)


def decision(course) -> str:
    """`/decision` : où en est la décision de production, et quand chaque
    verdict tombera au débit de collecte actuel."""
    from maxprofit.live.decision import decision as calculer, texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte(calculer(a.laboratoire if a else None))


def entrees(course) -> str:
    """`/entrees` : T0, T1, T2 et T3 sur les mêmes signaux — le retard de
    la confirmation M1."""
    from maxprofit.live.entrees import texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte((a.laboratoire or {}).get("entrees") if a else None)


def ticks(course) -> tuple[str, list[tuple[bytes, str, str]]]:
    """`/ticks` : l'étape 0, l'audit forensique des ticks (lecture seule),
    et ses fiches CSV (anomalies, signaux, ordres) si le rejeu a tourné
    depuis le démarrage."""
    from maxprofit.live.ticks import texte
    if course is None:
        return "Course indisponible.", []
    a = course.etat.apprentissage
    fichiers = list(getattr(course, "fichiers_ticks", None) or [])
    return texte((a.laboratoire or {}).get("ticks") if a else None,
                 bool(fichiers)), fichiers


def simples(course) -> str:
    """`/simples` : momentum de 7 bougies, croisement de moyennes mobiles et
    repli jusqu'à la médiane de Bollinger en tendance, sur toutes les
    bougies M1."""
    from maxprofit.live.simples import texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte((a.laboratoire or {}).get("simples") if a else None)


def reference8(course) -> str:
    """`/reference8` : la mission Reference 8 — entrée immédiate ou
    confirmée, modèles gelés M0 à M3, échéances et couverture."""
    from maxprofit.live.reference8 import texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte((a.laboratoire or {}).get("reference8") if a else None)


def protocole(course) -> str:
    """`/protocole` : le protocole de simulation OTC (EXP-001 à EXP-004)."""
    from maxprofit.live.protocole import texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte((a.laboratoire or {}).get("protocole") if a else None)


def experiences(course) -> str:
    """`/experiences` : la référence jouée face à une variable à la fois."""
    from maxprofit.live.experiences import texte
    if course is None:
        return "Course indisponible."
    a = course.etat.apprentissage
    return texte((a.laboratoire or {}).get("experiences") if a else None)


def lecons(course) -> str:
    """`/lecons` : ce que l'apprentissage a tiré de l'historique."""
    if course is None:
        return "Course indisponible."
    if course.mode_apprentissage == "inactif":
        return "🧠 Apprentissage inactif (APPRENTISSAGE=inactif)."
    a = course.etat.apprentissage
    if a is None:
        return ("🧠 Premier apprentissage en attente : la stratégie est "
                "rejouée sur l'historique quelques minutes après le "
                "démarrage.")
    mode = ("" if course.mode_apprentissage == "actif" else
            "\n\n👁 Mode OBSERVATION : les leçons comptent ce qu'elles "
            "écarteraient, sans rien écarter.")
    return (a.resume() + f"\n\nSignaux écartés en direct : "
            f"{course.etat.signaux_ecartes_lecons}" + mode)


def ordres_absents(courtier, journal, depuis_ms: int) -> list:
    """Les ordres clôturés du broker, depuis `depuis_ms`, absents du journal.

    Le compte démo peut porter aussi des ordres passés à la main : rien
    n'est donc importé sans qu'un opérateur l'ait choisi (`/rapatrier`).
    """
    connus = journal.order_ids()
    absents = [ex for ex in (execution_depuis_deal(d)
                             for d in courtier.ordres_clotures())
               if ex is not None and ex.order_id not in connus
               and ex.clic_ts_ms >= depuis_ms]
    return sorted(absents, key=lambda e: e.clic_ts_ms)


def rapatrier(course, argument: str, ouvrir=None) -> str:
    """`/rapatrier` : liste, puis importe sur choix, les ordres du broker
    absents du journal depuis le départ de la campagne.

    Rien n'est importé d'office : le compte démo peut porter des ordres
    passés à la main, qui n'ont rien à faire dans le plan. Importer ferme la
    session en cours, dont le solde vient de changer sous elle.

    Sa propre connexion à la base : celle de la course sert dans un autre
    thread, et une connexion ne se partage pas entre deux threads.
    """
    from datetime import datetime, timezone

    from pathlib import Path

    from maxprofit.store.db import open_read_write

    if course is None:
        return "La course n'est pas connectée au broker : rien à comparer."
    conn = ouvrir() if ouvrir else open_read_write(Path("ecriture"),
                                                  reparer=False)
    try:
        journal = JournalExecution(conn, course.journal.campagne)
        absents = ordres_absents(course.courtier, journal,
                                 (course.etat.demarre_ts or 0) * 1000)
        if not absents:
            return ("✅ Aucun ordre du broker n'est absent du journal depuis "
                    "le départ de la campagne.")
        if not argument:
            lignes = [
                f"{i}. {datetime.fromtimestamp(e.clic_ts_ms / 1000, timezone.utc):%d/%m %H:%M} "
                f"UTC · {e.pair} {e.sens.upper()} {e.mise:.2f} $ → "
                f"{e.resultat} {e.profit or 0:+.2f} $"
                for i, e in enumerate(absents, 1)]
            return ("<b>Ordres du broker absents du journal</b>\n"
                    + "\n".join(lignes)
                    + "\n\nN'importez que ceux du bot, pas ceux passés à la "
                      "main.\n/rapatrier 1 2 pour choisir, /rapatrier tout "
                      "pour tous.")
        if argument.lower() == "tout":
            choix = list(range(1, len(absents) + 1))
        else:
            try:
                choix = sorted({int(x) for x in argument.replace(",", " ").split()})
            except ValueError:
                return "Numéros illisibles. Exemple : /rapatrier 1 2"
            if not choix or not all(1 <= i <= len(absents) for i in choix):
                return f"Numéros entre 1 et {len(absents)}, s'il vous plaît."
        for i in choix:
            journal.ecrire(absents[i - 1])
        total = sum(absents[i - 1].profit or 0 for i in choix)
        return (f"✅ {len(choix)} ordre(s) importé(s), {total:+.2f} $ au "
                f"total : le solde du plan en tient compte dès le prochain "
                f"passage. Si une session avait été interrompue, /reprendre "
                f"la remet en route.")
    finally:
        conn.close()


def demander_reprise(course, argument: str) -> str:
    """`/reprendre [pas]` : demande à la course de remettre en route la
    session interrompue. Appliquée par le thread de la course au passage
    suivant — c'est lui seul qui touche à son état."""
    if course is None:
        return "La course n'est pas connectée : rien à reprendre."
    argument = argument.strip()
    if argument and not argument.isdigit():
        return "Nombre de pas illisible. Exemple : /reprendre 2"
    with course._verrou_demandes:
        course.demande_reprise = int(argument) if argument else 0
    return ("↩️ Reprise demandée : elle sera appliquée au prochain passage de "
            "la course, et vous recevrez la confirmation ici.")


def _resoudre_les_ordres_en_vol(course, courtier, journal,
                                maintenant_ms: int | None = None) -> list:
    """Rattrape les ordres acceptés dont l'issue n'est pas au journal.

    Un ordre accepté puis laissé sans réponse s'est dénoué CHEZ LE BROKER
    pendant qu'on était mort. Le compte réel a bougé ; le plan l'ignore. Sans
    cette reprise, les deux divergent définitivement — et c'est exactement ce
    qui s'est produit : cinq ordres gagnants chez le broker, un solde de plan
    figé à 250 $.

    ⚠ NE BLOQUE PLUS SUR UN ORDRE QUI VIT ENCORE. Au déploiement du
    2026-09-28, l'ancienne instance a placé un ordre trois secondes avant
    que la nouvelle ne démarre ; celle-ci a attendu ses 900 s DANS son
    démarrage, et `/etat` affichait « connexion au broker en cours » pendant
    un quart d'heure. Un ordre pas encore échu est rendu à l'appelant, qui
    n'en place aucun autre d'ici là (`_un_ordre_reste_a_confirmer`).

    ⚠ ET L'ISSUE COMPTE POUR LA SESSION. Elle n'allait qu'au journal : la
    session, sauvée juste avant le dénouement, attendait encore ce pas, et
    la course l'aurait REJOUÉ.

    Rend les ordres encore en vol : pas échus, ou dont le broker n'a pas
    encore donné l'issue.
    """
    maintenant = time.time() * 1000 if maintenant_ms is None else maintenant_ms
    en_attente = []
    for execution in journal.en_vol():
        depart = execution.accepte_ts_ms or execution.clic_ts_ms
        if maintenant < depart + execution.expiration_sec * 1000:
            en_attente.append(execution)
            continue
        try:
            resolu = courtier.denouer(execution)
        except Exception as erreur:              # noqa: BLE001
            log.error("Sort de l'ordre %s introuvable : %s. Il reste marqué "
                      "en vol plutôt que deviné.", execution.order_id, erreur)
            en_attente.append(execution)
            continue
        journal.mettre_a_jour(resolu)
        log.info("Ordre %s retrouvé : %s (%.2f $).", resolu.order_id,
                 resolu.resultat, resolu.profit or 0.0)
        if course is not None:
            course._rattraper(resolu)
    return en_attente


def fabriquer_course(ssid: str, *, campagne: str, capital: float,
                     sessions_par_jour: int, jours: int,
                     paires: tuple[str, ...], chemin_lecture="lecture",
                     chemin_ecriture="ecriture",
                     mode_univers: str = UNIVERS_EPINGLEES, alerter=None,
                     paires_collectees: tuple[str, ...] | None = None,
                     etape=None, configuration=None,
                     campagnes_precedentes: tuple[str, ...] = ()):
    """Assemble une course prête à tourner, et reprend celle en cours s'il y en a.

    `configuration` : le réglage choisi sur Telegram (`Configuration`). Il
    remplace alors capital, sessions et martingale, et peut demander le
    trading seul. Sans lui, le plan 1/7 des variables d'environnement.

    ⚠ `ssid` est PASSÉ et non résolu ici. Le résoudre demanderait d'importer
    `collect`, droit que `live` n'a pas et ne doit pas avoir : la couche qui
    décide et exécute n'a rien à faire dans celle qui collecte. C'est
    l'appelant — `hosting`, dont c'est le métier d'assembler — qui le fournit.

    Rend un objet à `tour()` / `resume()`, plus la fonction qui sauve son
    état. Le superviseur appelle les deux sans rien savoir du reste.
    """
    from pathlib import Path

    from maxprofit.execution.courtier import CourtierDemo
    from maxprofit.execution.garde import Plafonds
    from maxprofit.execution.journal import JournalExecution
    from maxprofit.plan import Echelle, Risque, solde_projete
    from maxprofit.store.db import open_read_only, open_read_write
    from maxprofit.store.market import MarketReader

    if configuration is not None:
        plan = configuration.plan_de_course()
    else:
        plan = PlanCapital.depuis_risque(
            capital_initial=capital, risque=Risque(1, 7), payout_pct=92,
            sessions_par_jour=sessions_par_jour, jours=jours,
            sessions_perdues_max=2)
    # ⚠ L'OBJECTIF DU JOUR EST CE QUE SES SESSIONS DOIVENT RAPPORTER.
    #
    # Il valait `None` — aucun arrêt au gain — donc une journée ne s'arrêtait
    # que sur SESSIONS_EPUISEES, et rien ne disait qu'elle avait ATTEINT sa
    # cible. Le plan annonçait « Jour 2/30 » avec 258,67 $ quand le jour 1
    # demandait 258,70 : trois centimes manquants, et personne pour le voir.
    #
    # Six sessions à 0,5834 % font 3,50 %. Le chiffre n'est donc pas un réglage
    # de plus : c'est la définition d'un jour du plan, déduite du nombre de
    # sessions qui le composent.
    if configuration is None:
        plan = replace(
            plan,
            objectif_journalier_pct=(
                plan.sessions_par_jour * plan.gain_par_session_pct))
    # Le plafond est le 3e pas AU CAPITAL VISÉ, pas au capital initial.
    #
    # Les mises sont dimensionnées sur le solde COURANT : elles grandissent
    # avec lui. Un plafond calculé sur les 250 $ de départ aurait refusé chaque
    # ordre dès que le solde aurait dépassé ce niveau — silencieusement, en
    # abandonnant la course au bout de cinq refus. C'est exactement ce qui est
    # arrivé, à une nuance près : le plafond absolu de 10 $ a bloqué dès le
    # premier ordre.
    if configuration is not None:
        vise, plafond = configuration.plafond_de_mise()
    else:
        vise = solde_projete(plan, plan.jours)
        pire = Echelle(
            payout_pct=92,
            gain_vise=vise * plan.gain_par_session_pct / 100).mises()[-1]
        plafond = round(pire * 1.1, 2)
    plafonds = Plafonds(mise=plafond, mise_max_absolue=plafond,
                        ordres_max=2000, duree_max_sec=11 * 86400)
    log.info("Plafond de mise : %.2f $ (dernier pas au capital visé de "
             "%.2f $)", plafond, vise)

    # ⚠ CHAQUE ÉTAPE DU DÉMARRAGE EST NOMMÉE ET CHRONOMÉTRÉE. `/etat`
    # affichait « connexion au broker en cours » du lancement du thread
    # jusqu'au premier tour, base et rattrapage compris : on ne savait pas
    # ce qui prenait du temps, ni même si c'était le broker.
    chrono = _Chrono(etape)
    chrono("ouverture de la base")
    lecteur = MarketReader(open_read_only(Path(chemin_lecture)))
    # Sans réparation du schéma : le collecteur, qui partage ce processus,
    # l'a faite à son démarrage. La refaire ici pouvait ATTENDRE le verrou
    # d'une table sur laquelle il écrit.
    ecriture = open_read_write(Path(chemin_ecriture), reparer=False)
    journal = JournalExecution(ecriture, campagne=campagne)
    courtier = CourtierDemo(ssid, plafonds)
    chrono("connexion au broker")
    courtier.connecter(etape=chrono)
    # Une connexion réussie efface la dette d'attente du collecteur, qui lit
    # le même compteur : sinon il se tairait encore une demi-heure.
    from maxprofit.store import etat_broker
    etat_broker.noter_succes(ecriture)
    try:
        course = _assembler(courtier, lecteur, ecriture, journal, plan,
                            paires, campagne, mode_univers, paires_collectees,
                            alerter, chrono,
                            # Le fil d'apprentissage a SA connexion : une
                            # connexion ne se partage pas entre deux fils.
                            lambda: open_read_only(Path(chemin_lecture)),
                            configuration=configuration,
                            campagnes_precedentes=campagnes_precedentes)
        chrono.fin()
        return course
    except BaseException:
        # Connecté mais jamais rendu : personne d'autre ne fermerait ce client,
        # qui reconnecterait à vie à côté du suivant.
        courtier.fermer()
        raise


class _Chrono:
    """Nomme l'étape en cours du démarrage, et mesure chacune."""

    def __init__(self, rapporter=None):
        self._rapporter = rapporter
        self._debut = self._t = time.monotonic()
        self._etape: str | None = None
        self.durees: list[tuple[str, float]] = []

    def __call__(self, etape: str) -> None:
        maintenant = time.monotonic()
        if self._etape is not None:
            self.durees.append((self._etape, maintenant - self._t))
        self._etape, self._t = etape, maintenant
        log.info("Démarrage de la course : %s", etape)
        if self._rapporter is not None:
            try:
                self._rapporter(etape)
            except Exception:                    # noqa: BLE001
                log.debug("Étape non rapportée", exc_info=True)

    def fin(self) -> None:
        self("prête")
        detail = ", ".join(f"{nom} {duree:.1f} s" for nom, duree in self.durees)
        log.info("Course prête en %.1f s (%s)",
                 time.monotonic() - self._debut, detail)


def _assembler(courtier, lecteur, ecriture, journal, plan, paires, campagne,
               mode_univers, paires_collectees, alerter, chrono=None,
               ouvrir_la_base=None, configuration=None,
               campagnes_precedentes=()):
    chrono = chrono or _Chrono()
    course = CoursePlanDemo(lecteur, courtier, journal, plan, paires,
                            strategie_de_la_course(),
                            mode_univers=mode_univers,
                            paires_collectees=paires_collectees,
                            alerter=alerter)
    course.campagnes_precedentes = tuple(campagnes_precedentes)
    if configuration is not None:
        course.pas_max = configuration.pas_de_course()
        course.mode_trading = configuration.mode == "trading"
        course.taille_bougie_max, course.mouvement_heure_max = (
            configuration.seuils_de_qualite())
    log.info("Univers : %s (%s)", mode_univers,
             ", ".join(paires) if mode_univers == UNIVERS_EPINGLEES
             else "tous les actifs au plafond")

    repris = charger_etat(ecriture, campagne, plan)
    if repris is not None:
        course.etat, jour_utc_repris = repris
        # ⚠ Cette seconde valeur était JETÉE. C'est elle qui dit quelle
        # journée UTC était en cours au dernier pas, donc la seule à pouvoir
        # détecter que minuit est passé pendant que le processus était mort.
        course.jour_utc_courant = int(jour_utc_repris or 0)
        log.info("Course REPRISE depuis la base : %s", course.resume())
    else:
        log.info("Nouvelle course : %s", course.resume())
    # ⚠ L'état rechargé ÉCRASE celui que le constructeur vient de bâtir, y
    # compris la date de départ qu'il y avait posée. Une course reprise garde
    # donc la sienne — c'est le but — mais un état écrit avant la migration
    # v9 n'en a aucune, et sans ce garde-fou `/etat` répondait « en route
    # depuis 0 min » indéfiniment, au moment précis où l'on cherchait à
    # mesurer un débit.
    if not course.etat.demarre_ts:
        course.etat.demarre_ts = int(time.time())
    if course.mode_trading:
        # Ni planning ni recalage : la journée se mesure à son ouverture.
        course.etat.sans_cible = True
        course.etat.caler_la_cible()

    def sauver():
        sauver_etat(ecriture, campagne, course.etat, jour_utc())

    course._sauver = sauver
    from maxprofit.execution.journal import JournalExecution
    from maxprofit.live.recalage import CAMPAGNE, RecalageDemo, recalage_actif
    if recalage_actif():
        course.recalage = RecalageDemo(
            courtier, JournalExecution(ecriture, campagne=CAMPAGNE),
            course._prevenir, lecteur=lecteur,
            suivre=course._suivre_au_mieux, bail=lambda: course.bail,
            permis=lambda: course.ordre_permis(False))
    # L'échelle de la session restaurée d'abord, sur le réglage de la
    # course : un pas rattrapé chez le broker doit tomber sur la bonne.
    if course.clore_une_session_trop_longue():
        sauver()
    chrono("rattrapage des ordres en vol")
    # Seulement les ordres ÉCHUS : un ordre qui vit encore est attendu par
    # `tour()`, avec son compte à rebours dans /etat, pas ici.
    _resoudre_les_ordres_en_vol(course, courtier, journal)
    chrono("lecture du solde")
    course.rafraichir_le_solde()
    if course.realigner_le_jour():
        sauver()
    if course.clore_une_session_trop_longue():
        sauver()

    tour_nu = course.tour

    etat_sauve = {"apprentissage": course.etat.apprentissage,
                  "ts": time.monotonic()}

    def tour_persistant() -> bool:
        # L'état est sauvé après CHAQUE pas. Le processus peut mourir à
        # n'importe quel moment — l'hébergeur redéploie, met en veille — et un
        # état sauvé par intermittence rejouerait des ordres déjà passés.
        aujourdhui = jour_utc()
        # AVANT le tour, pas après : ouvrir une session au nom d'hier
        # l'imputerait à des compteurs qui vont être remis à zéro.
        if course.passer_le_jour_si_besoin(aujourdhui):
            sauver_etat(ecriture, campagne, course.etat, aujourdhui)
        joue = tour_nu()
        # Le fil d'apprentissage pose son résultat sur l'état sans pouvoir
        # l'écrire (la connexion est à ce fil-ci) : on le sauve dès qu'il
        # change, sinon un redéploiement relancerait un rejeu de plusieurs
        # minutes.
        appris = course.etat.apprentissage is not etat_sauve["apprentissage"]
        # Et toutes les dix minutes : sans ordre, rien n'était sauvé, et le
        # relevé horaire d'une nuit sans ordre disparaissait au redéploiement.
        perime = time.monotonic() - etat_sauve["ts"] >= 600
        if joue or appris or perime:
            sauver_etat(ecriture, campagne, course.etat, aujourdhui)
            etat_sauve["apprentissage"] = course.etat.apprentissage
            etat_sauve["ts"] = time.monotonic()
        return joue

    course.tour = tour_persistant
    if course.mode_apprentissage != "inactif" and ouvrir_la_base is not None:
        from maxprofit.live.apprenti import Apprenti
        Apprenti.demarrer(course, ouvrir_la_base,
                          paires_collectees or paires)
    return course
