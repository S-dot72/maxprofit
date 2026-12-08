# Pré-inscription : éviter les niveaux évidents (29/11)

Demandé le 29/11 : « fais ce que tu proposes parce que les niveaux nous causent
problème, il faut qu'on les améliore », avec la barre placée à **55 %**.

## Ce qui a été mesuré avant ce gel

Recherche des combinaisons sur nos ordres réels (526, découpés en deux moitiés
chronologiques) et sur le rejeu ZoneH1 (4 048 signaux joués, avant puis après
le 03/11), définitions fixées avant la mesure :

| Condition à l'entrée | Ordres réels | Rejeu |
|---|---|---|
| sommet/creux M15 juste sous l'entrée (côté soutien, ≤ 0,5 amplitude) | 39,2 % → 35,9 % | 52,3 % → 46,7 % |
| zone qui coïncide avec un niveau clé | — | 53,6 % → 47,6 % |
| zone sans niveau clé | — | 55,1 % → 53,1 % |

Aucune combinaison n'a passé la correction pour tests multiples ET la
confirmation : c'est une **hypothèse**, pas un résultat.

## La règle, figée

`strategies/niveaux_evidents.py`, appliquée par la course
(`NIVEAUX_EVIDENTS_EVITES`) : un signal est écarté si sa zone coïncide (0,02 %)
avec un sommet ou creux M15 des 24 dernières heures, le plus haut ou le plus bas
de la veille, ou un niveau rond (pas de 100 pips), ou si un sommet/creux M15 se
trouve côté soutien à moins de 0,5 amplitude moyenne de l'entrée.

## Le jugement

- **Population** : les ordres réels passés APRÈS le déploiement de cette règle.
- **Critère** : au moins **200 ordres** ; réussite **≥ 55 %** (objectif fixé par
  l'utilisateur) ; le point mort reste 52,08 % à 92 % de payout.
- **Verdict** :
  - ≥ 55 % : règle validée ;
  - entre 52,08 % et 55 % : utile, objectif non atteint ;
  - < 52,08 % : règle retirée.
- Le compteur `niveau_evident` de la course dit combien de signaux elle écarte.

## Avenant du 02/12 : marquer au lieu d'écarter

Demandé le 02/12 (« Fais donc ça »), après plus de 10 h sans ordre. Avec
la règle de l'heure en cours et la leçon, les filtres ne laissaient passer que
9 à 16 % des signaux de la stratégie, contre 42 % avant le 27/11. À un ou deux
ordres par jour, les 200 ordres du jugement ci-dessus auraient demandé trois à
six mois. Le filtre bloquait donc sa propre évaluation.

La course est en démo. Depuis cet avenant, ce filtre et celui de 02 h UTC
(28/11 : 37,2 % puis 37,5 % sur deux périodes) **marquent au lieu d'écarter**
(`FILTRES_MARQUES` dans `maxprofit/live/plan_demo.py`) :

- **Étiquettes** : un signal qu'ils auraient écarté est joué. Son ordre porte
  `marque_niveau_evident` ou `marque_heure_evitee` dans son contexte.
- **Délimitation** : tout ordre décidé depuis cet avenant porte `marquage`,
  ce qui délimite la comparaison.
- **`/etat`** : il compte ces signaux comme « marqués et joués », et non
  plus comme écartés.
- **`/bilan`** : il compare les ordres marqués aux ordres non marqués de la
  même période.

Le jugement remplace celui de la section précédente :

- **Population** : les ordres réels dénoués décidés depuis l'avenant
  (`marquage`), pour chaque filtre séparément.
- **Regard** : à 100 ordres marqués par le filtre, ou le 31/12 00:00 UTC au
  plus tard. Avant, `/bilan` ne montre que des comptes, aucun taux.
- **Test** : test unilatéral sur deux proportions, qui demande si les ordres
  marqués gagnent moins souvent que les non marqués.
- **Verdict** :
  - p ≤ 0,05 : les ordres marqués perdent nettement plus, et le protocole
    rétablit le filtre bloquant, sur l'accord de l'utilisateur ;
  - p > 0,05 : pas d'écart établi, le filtre n'est pas rétabli et ses
    signaux restent joués ;
  - moins de 20 ordres marqués ou non marqués au regard : trop peu pour
    conclure.
- **Puissance** : elle est faible. Avec 100 ordres marqués et autant d'autres,
  un vrai écart de 10 points n'est détecté qu'environ quatre fois sur dix. Le
  filtre de 02 h UTC ne touche que 5 % des signaux : au 31/12, il aura trop
  peu d'ordres marqués pour conclure.

La règle de l'heure en cours, la leçon et les autres filtres ne changent pas.

## Avenant du 02/12 (soir) : troisième filtre marqué, la combinaison

Demandé le 02/12 : « essayons de perdre moins ». Rejeu ZoneH1 avec la fonction
de production, filtres empilés : ZoneH1 seule 50,5 % après le 03/11 ; + pas de
02 h 51,1 % ; + pas de niveau évident 54,3 % (790) ; + prix étiré contre le
trade (`position_bande` ≤ −0,586) **56,7 % (439)**, 55,4 % avant le 03/11.
Choisis en regardant ces données : optimiste par construction. La faiblesse
adverse + stochastique, en 4e, faisait tomber à 47,9 % (mesurée, non exigée).

Le prix étiré devient un troisième filtre MARQUÉ (`marque_prix_pas_etire`),
jugé comme les deux autres. La combinaison complète = les ordres sans aucune
des trois marques ; elle sera comparée au reste au même regard (100 ordres
marqués ou 31/12), barre 55 %.

## Avenant du 03/12 : chaque filtre sur les ordres qui ont sa mesure, et la combinaison calculée

**Un défaut corrigé.** `/bilan` comparait les ordres marqués par un filtre à
TOUS les autres ordres de la période de marquage, y compris ceux passés avant
que ce filtre existe. Ces ordres-là comptaient comme « non marqués » alors
qu'ils auraient pu l'être, ce qui tirait le verdict vers « pas d'écart ».
Étaient concernés le prix pas étiré (depuis le 02/12 au soir) et
l'essoufflement adverse (03/12).

Désormais :
- la marque se lit dans la mesure enregistrée avec l'ordre, avec la même
  règle qu'à la décision : `position_bande` > −0,586 pour le prix pas étiré,
  `essoufflement_adverse` = 1 pour l'essoufflement ;
- un ordre sans la mesure sort de la comparaison de ce filtre ;
- le niveau évident et 02 h UTC, marqués dès le début, ne changent pas.

**La combinaison, maintenant calculée.** La combinaison pré-inscrite plus
haut (les ordres sans aucune des trois marques 02 h, niveau évident et prix
pas étiré, contre le reste, barre 55 %) n'était calculée nulle part.
`/bilan` la donne désormais :
- **même regard** : 100 ordres portant au moins une des trois marques, ou le
  31/12 ;
- **avant le regard**, des comptes seulement ;
- **au regard**, les deux taux, puis le verdict : la combinaison atteint la
  barre de 55 % ou reste dessous. S'y ajoute, pour information, la p de son
  taux contre le seuil de rentabilité ;
- **moins de 20 ordres** d'un côté : trop peu pour conclure.

Seuls les ordres qui ont les trois mesures y entrent.

### Avenant du 07/12 : regard de la combinaison repoussé au 24/12

Demandé par l'utilisateur le 07/12, avant tout regard sur les taux :

> « prolonge le 12/12 pour le 24/12 de même pour F1 »

- **Le regard de la combinaison est le 24/12 00:00 UTC**, quel que soit le
  nombre d'ordres marqués (`REGARD_FIXE_UTC`). Au rythme du 07/12 (environ
  10 ordres marqués par jour), les 100 ordres marqués seraient venus vers le
  12/12, avec une trentaine d'ordres sans marque seulement.
- **Ce qui ne change pas** : la barre de 55 %, la règle des 20 ordres de
  chaque côté, les ordres qui entrent dans la comparaison.
- **Au 07/12**, 19 ordres sans marque et 60 marqués ; aucun taux n'avait été
  regardé.
