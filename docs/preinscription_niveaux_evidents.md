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
