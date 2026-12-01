# Pré-inscription : inverser la course là où elle perd le plus (01/12)

Demandé le 01/12, après les premiers filtres :

> « Maintenant qu'on peut déterminer là où l'on perd le plus on peut
> augmenter nos gains en convertissant ces pertes »

Paramètres figés : `docs/preinscription_inversion.json`, empreinte
`038f39674423c286fb888c4000b4cbb349135eb43effefbd00878778701b36fe`. Le
protocole a été figé et poussé avant le code (commit 4f1beec).

## L'idée, et son piège

Dans un contexte où la course gagne 43 %, le trade inverse gagne 57 %. Ce
taux est au-dessus du point mort de 52,08 %. Le rejeu n'a pas d'égalités :
l'inverse d'un gain y est exactement une perte, et réciproquement.

Sur les jours récents de `/experiences` du 01/12, les contextes que F1 et F2
écartent gagnaient 43,4 % et 43,3 %. Inversés, cela donne 56,6 % et 56,7 %.
Mais ces taux viennent de 113 et 127 entrées, soit environ ± 9 points :
inversés, entre 47 et 65 %.

L'élan des 30 minutes montre le piège :
- sur les anciens jours, son pire tiers gagnait 40,0 %, soit 60 % inversé ;
- sur les jours récents, ce même tiers gagnait 52,6 %, soit 47,4 % inversé.

L'inversion aurait perdu. Inverser un contexte perdant ne rapporte que si sa
perte se répète sur des jours neufs.

## Les inversions figées

Les contextes sont exactement ceux des filtres (gel c009b27d), coupe pour
coupe :

| | Jouer à l'inverse de la course quand… |
|---|---|
| I1 | la bougie d'entrée fait de 1,02 à 1,36 fois la médiane des 15 précédentes |
| I2 | la série dans le sens du trade a parcouru 1,40 amplitude ou plus |
| I3 | les vagues du ZigZag durent 31 minutes ou plus |
| I4 | l'un ou l'autre des contextes de I1 et I2 |

L'entrée inversée est prise au même instant, au même prix et à la même
échéance (15 minutes) que la course.

## L'épreuve

- **Données** : les mêmes entrées neuves que la confirmation des filtres, du
  01/12 00:00 au 30/12 00:00 UTC. Au moment du gel, aucun de leurs taux
  n'avait été affiché ni calculé.
- **Un seul regard**, au premier rejeu qui atteint le 30/12, sur toutes les
  entrées de la période présentes au rejeu (environ 870 à 1 100). S'il y en
  a moins de 300, l'épreuve est non concluante.
  - Le regard est plus tardif que celui des filtres. C'est voulu :
    l'inversion doit battre le point mort, pas seulement l'autre groupe, et
    il lui faut plus d'entrées.
- **Avant le regard** : `/experiences` dit combien d'entrées sont acquises et
  combien tombent dans chaque contexte. Aucun taux n'est affiché ni gardé.
- **Le test** porte sur chaque inversion :
  - p est la part des tirages où le taux inversé ne dépasse pas 52,0833 % ;
  - l'incertitude vient d'un bootstrap de 10 000 tirages par blocs
    paire × jour (graine 7) ;
  - Benjamini-Hochberg est appliqué à 10 % sur les quatre inversions.
- **Confirmée** : l'inversion est retenue, et son taux est au-dessus du point
  mort. Elle devient alors candidate pour la course en démo, sur l'accord de
  l'utilisateur. Sinon, elle est abandonnée.
- **Le verdict**, une fois rendu, ne bouge plus.

## La puissance

| Contexte | Vrai taux inversé | Chances de confirmer |
|---|---|---|
| un tiers des entrées (I1 à I3) | 56,6 % | 34 à 52 % |
| un tiers des entrées (I1 à I3) | 60 % | 78 à 92 % |
| la réunion I4 (environ 55 % des entrées) | 56,6 % | 50 à 73 % |
| la réunion I4 (environ 55 % des entrées) | 60 % | 94 à 99 % |

Un vrai taux inversé de 54 % ou moins passerait le plus souvent inaperçu.

## Ce qui ne change pas

- Aucune écriture en base.
- La course, la collecte, la stratégie, les entrées et les échéances restent
  telles quelles.
- Aucun argent réel. Aucune inversion n'entre dans la course avant sa
  confirmation, et jamais sans l'accord de l'utilisateur.

## Le code

- `maxprofit/live/experiences.py` : `confirmation_inversion`,
  `texte_inversion` et `_p_contre_seuil`. La section s'affiche dans
  `/experiences`, sous la confirmation des filtres.
- `VERSION_EXPERIENCES` passe à 19.

Tests : `tests/test_experiences.py`. Ils vérifient :
- le gel, avec des contextes identiques à ceux des filtres ;
- l'absence de tout taux avant le regard ;
- que les entrées d'avant et d'après la période n'entrent pas ;
- une inversion qui gagne ;
- un contexte qui ne perd pas ;
- une inversion au-dessus du point mort mais non significative ;
- le cas de trop peu d'entrées ;
- le verdict figé ;
- le bootstrap contre le seuil, avec le point mort exact compté contre.

Quinze erreurs injectées dans le code sont toutes détectées.
